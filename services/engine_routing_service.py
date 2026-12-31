"""
services/engine_routing_service.py -- capability-based AI task
routing ("which engine does what").

A task asks for a capability (`resolve_capability("translation.cheap")`)
instead of naming an engine. Each capability maps to the engine the user
chose for it in Settings; unset, it falls back to a fixed default (usually
Settings' default engine, so nothing changes until the user picks one).
This is an additive layer over engine_registry.ENGINES/get_engine, not a
second engine registry, and it never switches engines on its own: resolving
returns the configured choice, whether or not its key works (settled
decision: no automatic model switching).

Two capabilities are views of settings that already existed, so there is one
source of truth for each: `translation.cheap` IS the "default engine for new
dramas" preference and `summary.episode` IS the episode-summary engine
preference. The others are stored in db.app_settings under
"capability.<id>".

Also here: the per-engine status for Settings
(not configured / untested / working / failed) and the "Test" action, which
makes one short real call through diagnostics_report.check_engine_reachable with
the key resolved on the PC. Keys are never accepted or returned; a failure
message goes through shared.redact_secrets.
"""
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timezone

import db
import diagnostics_report
from engine_backends import compatible_server, engine_registry, local
from lib import http, settings_schema
from services import settings_service, translate_service
from lib.errors import (ConflictError, DependencyUnavailableError,
                                      InvalidInputError, MissingKeyError, NotFoundError,
                                      UnsupportedOperationError)

_STORE_PREFIX = "capability."
_DEFAULT_ENGINE = "default_engine"  # sentinel: Settings' default engine

# id -> definition. "requires": the engine tag an engine must carry to be
# offered; "pref": an existing settings_service preference this capability
# reads and writes instead of its own app setting; "default": the engine used
# while unset (_DEFAULT_ENGINE = Settings' default engine); "choices": an
# extra allow-list (or a function returning one) on top of "requires";
# "unset_label": the capability is OFF while unset (its unset option is labelled with this, and only an explicit
# choice counts as set, even one equal to the default).
CAPABILITIES = {
    "translation.cheap": {
        "label": "Everyday translation",
        "help": "Used for each new title, and for a title that has no engine of its own.",
        "requires": engine_registry.CAP_TRANSLATE,
        "pref": "default_engine",
        "choices": settings_service.engine_preference_choices,
    },
    "translation.high_quality": {
        "label": "Stronger translation for hard lines",
        "help": ("Suggested in Review for a line with a QC flag or a glossary conflict. "
                 "Off until you pick an engine here. Only a suggestion: nothing runs until "
                 "you choose it."),
        "requires": engine_registry.CAP_TRANSLATE,
        "default": _DEFAULT_ENGINE,
        "unset_label": "Off (no suggestions)",  # no suggestions are offered while unset
    },
    "llm.instructions": {
        "label": "Line helpers when a title has no engine",
        "help": ("Improve, Why this?, Alternatives and Grammar use the title's own engine. "
                 "A title with no engine saved, or one that was removed from Baihe, "
                 "uses this engine instead."),
        "requires": engine_registry.CAP_INSTRUCTIONS,
        "default": _DEFAULT_ENGINE,
    },
    "summary.episode": {
        "label": "Episode summaries",
        "help": "Writes the short summary that gives the next episode its context.",
        "requires": engine_registry.CAP_INSTRUCTIONS,
        "pref": "episode_summary_engine",
        "choices": lambda: settings_service.SUMMARY_ENGINE_CHOICES,
    },
}

ENGINE_TEST_PREFIX = settings_service.ENGINE_TEST_PREFIX
MAX_TEST_ERROR = 300
# The request waits this long for a Test; a slower engine is reported as a
# failure (its call finishes in the background and is ignored). SDK clients
# can otherwise wait minutes.
TEST_TIMEOUT_S = 45


def _test_timeout(engine: str, model: str | None) -> float:
    # A first Ollama request loads the model into memory, which takes minutes on a
    # large model; real jobs allow for that, so the Test must too.
    if engine == "ollama":
        return max(TEST_TIMEOUT_S, local.ollama_max_request_seconds(model or local.OLLAMA_DEFAULT_MODEL))
    if engine == compatible_server.NAME:
        server = compatible_server.saved_server()
        if server is not None and server.at_home:   # its first request can load a model too
            return compatible_server.CHAT_TIMEOUT[1]
    return TEST_TIMEOUT_S
_testing = set()
_testing_lock = threading.Lock()
# Engine id -> why its Test isn't offered (e.g. a large first-use download).
# Empty while every engine is quick to test; the API and Settings still show a reason.
_NO_TEST: dict = {}


def _definition(capability: str) -> dict:
    if capability not in CAPABILITIES:
        raise NotFoundError("Unknown capability.")
    return CAPABILITIES[capability]


def engine_choices(capability: str) -> list:
    """Engines that may back `capability`, in ENGINES order."""
    d = _definition(capability)
    names = engine_registry.engines_with_capability(d["requires"])
    if d.get("choices"):
        allowed = d["choices"]()
        names = [n for n in names if n in allowed]
    return names


def _stored(capability: str):
    """The user's saved engine for `capability`, or None when unset or no
    longer valid (it lost the capability or, unless it is a preference, was removed)."""
    d = _definition(capability)
    if d.get("pref"):
        raw = settings_service.get(d["pref"])
        if raw in engine_registry.REMOVED_ENGINES:
            return raw   # its default is a paid engine, so the run is refused by name instead
    else:
        raw = db.get_app_setting(_STORE_PREFIX + capability, None)
    return raw if isinstance(raw, str) and raw in engine_choices(capability) else None


def _pref_default(name: str):
    return settings_schema.default_of(settings_schema.BY_KEY[name])


def default_engine_for(capability: str) -> str:
    d = _definition(capability)
    if d.get("pref"):
        return str(_pref_default(d["pref"]))
    default = d.get("default", _DEFAULT_ENGINE)
    return str(settings_service.get("default_engine")) if default == _DEFAULT_ENGINE else default


def is_configured(capability: str) -> bool:
    """True once the user picked an engine for `capability` in Settings."""
    return _stored(capability) is not None


def resolve_capability(capability: str) -> str:
    """The engine name configured for `capability`, else its default. Pure
    configuration lookup: never checks keys, never tries another engine."""
    return _stored(capability) or default_engine_for(capability)


def title_translation_engine(drama: dict) -> str:
    """The engine a run of this title uses when the caller names none: the title's
    own, else the one its genre was tested best on, else Settings' everyday engine.
    Every title is stamped with the everyday engine when it is made, so only an
    engine the owner chose counts as the title's own: one set on purpose wins even
    when it equals the everyday engine, and the creation stamp never does."""
    from services import novel_genre_service  # it reads settings, as this module does
    own = drama.get("translation_engine")
    chosen = drama.get("translation_engine_chosen")
    if chosen is None:
        # Made before the choice was recorded: only an engine that differs from the
        # everyday one can be told apart from the stamp.
        chosen = own != resolve_capability("translation.cheap")
    if not (own and chosen):
        genre = novel_genre_service.default_engine(drama)
        if genre:
            return genre
    return own or resolve_capability("translation.cheap")


def line_tool_engine(drama: dict) -> str:
    """The engine the per-line AI helpers use on this drama when the caller names
    none: the drama's own translation engine when it can follow instructions;
    otherwise (none saved, a translation-only engine, or one that was removed) the
    engine Settings picks for "llm.instructions". Configuration only: never a
    switch on failure. The Review picker labels its default with this."""
    own = drama.get("translation_engine")
    if (own in engine_registry.ENGINES
            and own not in engine_registry.TRANSLATION_ONLY_ENGINES):
        return own
    return resolve_capability("llm.instructions")


def set_capability_engine(capability: str, engine) -> dict:
    """Saves the engine for `capability`; None clears it back to the
    default. Returns the capability's refreshed entry."""
    d = _definition(capability)
    if engine is not None and engine not in engine_choices(capability):
        raise InvalidInputError("That engine can't do this task.")
    if d.get("pref"):
        value = engine if engine is not None else _pref_default(d["pref"])
        settings_service.set_settings({d["pref"]: value})
    else:
        db.set_app_setting(_STORE_PREFIX + capability, engine)
    return _capability_entry(capability)


def _capability_entry(capability: str) -> dict:
    d = _definition(capability)
    stored = _stored(capability)
    default = default_engine_for(capability)
    engine = stored or default
    return {
        "id": capability,
        "label": d["label"],
        "help": d["help"],
        "requires": d["requires"],
        "engine": engine,
        "default_engine": default,
        # A pref-backed capability always has a saved value's worth of
        # meaning: it equals the preference, set or not.
        "is_default": (stored is None if d.get("unset_label")
                       else stored is None or stored == default),
        "unset_label": d.get("unset_label"),
        "engine_supported": engine in engine_choices(capability),
        "choices": engine_choices(capability),
    }


def _needs_key(engine: str) -> bool:
    # A compatible server may run without one; it can't without its address and model.
    return engine in settings_service.KEY_WRITE_ENGINES and engine != compatible_server.NAME


def _last_test(engine: str):
    raw = db.get_app_setting(ENGINE_TEST_PREFIX + engine, None)
    if not isinstance(raw, dict) or not isinstance(raw.get("ok"), bool):
        return None
    return {"ok": raw["ok"], "tested_at": str(raw.get("tested_at") or ""),
            "error": raw.get("error") if not raw["ok"] else None}


def engine_status(engine: str, key_status: dict | None = None) -> dict:
    """{engine, tags, needs_key, key_configured, status, last_test} for one
    engine. key_configured is whether it has what it needs to run: a key, or
    for the OpenAI-compatible engine an address and a model. status:
    "not_configured" (it does not), "untested",
    "working" or "failed" (the last Test). Booleans and short redacted text
    only; never the key or a URL."""
    if engine not in engine_registry.ENGINES:
        raise NotFoundError(engine_registry.unknown_engine_message(engine))
    keys = key_status if key_status is not None else settings_service.key_status()
    needs_key = _needs_key(engine)
    configured = (compatible_server.is_set_up() if engine == compatible_server.NAME
                  else bool(keys.get(engine)) if needs_key else True)
    last = _last_test(engine)
    if not configured:
        status = "not_configured"
    elif last is None:
        status = "untested"
    else:
        status = "working" if last["ok"] else "failed"
    return {"engine": engine,
            "tags": sorted(engine_registry.engine_capabilities(engine)),
            "test_blocked": _NO_TEST.get(engine),
            "needs_key": needs_key, "key_configured": configured,
            "status": status, "last_test": last}


def get_routing() -> dict:
    """What the Settings "Which engine does what" section shows."""
    keys = settings_service.key_status()
    return {"capabilities": [_capability_entry(c) for c in CAPABILITIES],
            "engines": [engine_status(e, keys) for e in engine_registry.ENGINES]}


def test_engine(engine: str, model: str | None = None) -> dict:
    """One short real translate call with the key saved on
    this PC. Spends a tiny amount of quota on a paid engine, so it runs only
    from an explicit button. Records the outcome for the status badge and
    returns the engine's refreshed status."""
    if engine not in engine_registry.ENGINES:
        raise NotFoundError(engine_registry.unknown_engine_message(engine))
    api_key = translate_service.resolve_api_key(engine)
    if api_key is None and engine == compatible_server.NAME:
        raise MissingKeyError(engine)
    if api_key is None and _needs_key(engine):
        raise DependencyUnavailableError(f"No {engine} key is configured. Add one first.")
    if engine in _NO_TEST:
        raise UnsupportedOperationError(_NO_TEST[engine])
    base_url = settings_service.ollama_url() if engine == "ollama" else None
    generation = settings_service.engine_test_generation(engine)
    with _testing_lock:
        if engine in _testing:
            raise ConflictError("A test of this engine is already running.")
        _testing.add(engine)

    def _release(_future=None):
        with _testing_lock:
            _testing.discard(engine)

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        future = pool.submit(diagnostics_report.check_engine_reachable, engine, api_key, model,
                             base_url=base_url)
    except Exception:
        _release()
        raise
    # The engine stays "being tested" until its call really ends, so a click
    # after a timeout can't stack a second real call on a hung one.
    future.add_done_callback(_release)
    pool.shutdown(wait=False)
    timeout = _test_timeout(engine, model)
    try:
        result = future.result(timeout=timeout)
    except FutureTimeout:
        result = {"ok": False, "error": f"No answer within {timeout:g} seconds."}
    error = None
    if not result.get("ok"):
        # Keys, then paths and URLs-with-paths (a local server's address)
        # come out: this text is shown later by an admin.settings read.
        error = diagnostics_report.redact_for_support(str(result.get("error") or "The test failed."))
        error = error[:MAX_TEST_ERROR]
    # A key or endpoint saved while the test ran makes this result stale:
    # it tested the old one, so it isn't recorded.
    if settings_service.engine_test_generation(engine) == generation:
        record_test(engine, bool(result.get("ok")), error)
    return engine_status(engine)


def record_test(engine: str, ok: bool, error: str | None) -> None:
    """The engine's Test badge; `error` must already be redacted."""
    db.set_app_setting(ENGINE_TEST_PREFIX + engine, {
        "ok": ok, "tested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "error": error})


def list_compatible_models() -> dict:
    """{models, hidden}: the model names the saved OpenAI-compatible server lists, and how many
    more it has whose names can't be used here. One request to that server, billed nothing."""
    import requests
    server = compatible_server.saved_server()
    if server is None:
        raise InvalidInputError("Save the server's address first.")
    try:
        models, hidden = compatible_server.list_models(server)
    except (requests.HTTPError, http.FetchError, InvalidInputError) as exc:
        raise DependencyUnavailableError(str(exc)) from None
    return {"models": models, "hidden": hidden}
