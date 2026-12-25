"""
services/translate_run_service.py -- the per-drama Translate stage.
get_translate_config() (everything the stage
needs to render its form) and estimate_translate_cost() (the pre-run cost
estimate / cap gating).

It also provides start_translate_run(): a normal (non-bulk,
non-reflect) translation as a background job that does everything itself.

The start takes an optional fallback chain (see start_translate_run).

The start also takes reflect=True (three-pass Reflect mode, live)
and bulk=True (Claude/Gemini batch APIs, DeepSeek off-peak, and
bulk Reflect), plus resume_bulk_translations().

The config's style presets carry their guidance text (X04). Applying a tier or
preset and saving one live in services/translate_preset_service.py.

Out of scope here: glossary review, preset rename/delete and characters CRUD.

Every knob (engine, model, context window, batch size, reflect, bulk, caps)
is a request-time parameter with a built-in default as fallback -- none is
stored on the drama. The API reads lines/config from the
DB, not unsaved browser state. D2: keys/secrets, client-supplied URLs and
the novel text are never returned -- booleans only.
"""
import functools
import inspect
import json
import re
import threading
from types import SimpleNamespace
from typing import Optional

import background_jobs
from core import kept_as_checked
from jobs import gpu_guard, job_launch
from bulk import bulk_poll
from bulk import bulk_translate
from translate import translation_finish
import db
import paid_limits
from engine_backends import engine_registry, llm_tasks, paid_calls, pricing
from engine_backends import prompts as engine_prompts
from engine_backends import gemini as engine_gemini
from engine_backends import shared as engine_shared
from engine_backends import local as engine_local
from engine_backends import fallback as engine_fallback
from translate import translation_guide
from engine_backends.engine_registry import legacy_ids
from services import (auth_service, bulk_submit_service, engine_routing_service,
                      novel_files_service, novel_genre_service, ownership_service, paid_job_service,
                      profile_service, run_settings_service, settings_service, translate_service,
                      translate_run_options, workspace_job_service)
from services.translate_run_options import ollama_reachable  # also read as translate_run_service.ollama_reachable
from lib.errors import (
    ConflictError,
    InvalidInputError,
    MissingKeyError,
    MissingPackageError,
    UnsupportedOperationError,
)
from lib import acting

# Every paid engine, so a new one is capped without another list to update.
_CAP_ENGINES = tuple(n for n in engine_registry.ENGINES if n not in engine_registry.FREE_ENGINES)


def month_cap_usd() -> float:
    return settings_service.get_monthly_cap_usd()


def confirm_paid_run_setting() -> float:
    """The Settings amount above which a paid run asks first, 0.0 when unset."""
    saved = settings_service.get("confirm_paid_run_usd")
    return float(saved) if isinstance(saved, (int, float)) else 0.0


def engine_cap_applies(engine_name: str, gemini_free_tier: bool, model) -> bool:
    """`model` has no default so a caller cannot forget it; pass None only where
    the engine runs its default model."""
    return (engine_name in _CAP_ENGINES and not (engine_name == "gemini" and gemini_free_tier)
            and not engine_registry.is_free_engine(engine_name))


def refuse_when_cap_spent(engine_name: str, gemini_free_tier: bool, model) -> None:
    """For a one-off LLM run with no per-run budget (glossary extraction,
    learn my style): UnsupportedOperationError when this month's spending
    cap is already used up and the engine is a capped one."""
    if not engine_cap_applies(engine_name, gemini_free_tier, model):
        return
    monthly = month_cap_usd()
    _cap, refusal = pricing.resolve_cost_cap(
        None, monthly, db.get_month_spend() if monthly else 0.0)
    if refusal:
        raise UnsupportedOperationError(refusal)
    auth_service.refuse_if_paid_limit_reached(db.current_spender())


# Claude replies are capped at 4000 output tokens; past this the JSON reply risks
# being cut off (Claude keeps the finished pairs and retries the rest). Raised from 60 so DeepSeek and
# gemma4:31b-cloud can default to 90; Claude's own default stays 30.
MAX_BATCH_SIZE = 90


# Serialises writes to dramas.last_translate_errors: the dismiss route and a
# retry run's prune both read-modify-write it.
ERRORS_LOCK = threading.Lock()


def _parse_errors(raw) -> Optional[list]:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def get_translate_config_defaults(is_novel: bool, engine=None, model=None, plain_stream=False) -> dict:
    return engine_registry.default_translate_options(engine, model, novel=is_novel,
                                                     plain_stream=plain_stream)


def _plain_stream(drama, engine_name, model=None) -> bool:
    return workspace_job_service.plain_stream_prompt(drama, engine_name, model)


def _without_untouched_defaults(remembered: dict, is_novel: bool, engine, model) -> dict:
    """`remembered` minus the context and batch values that equal what a run gets with no
    plain prompt. Titles translated before the plain prompt existed carry those values
    only because the form echoed its defaults back; keeping them would run the plain
    prompt with neighbouring lines, which made Gemma's captions worse. A value the person
    changed differs from the old default, so it stays."""
    old_defaults = engine_registry.default_translate_options(engine, model, novel=is_novel)
    # A title run before the batch default rose to 90 echoed 30 back as if it were the default.
    old_batch = engine_registry.DEFAULT_BATCH_SIZE
    return {k: v for k, v in remembered.items()
            if old_defaults.get(k, object()) != v and not (k == "batch_size" and v == old_batch)}


def remembered_and_defaults(drama, remembered: dict, is_novel: bool, engine_name, model):
    """(remembered, defaults) for a run of this title on this engine and model. When the
    plain stream prompt applies, the defaults are its sizes and `remembered` loses the
    values that only echo the old defaults. Every run that starts from the title's last
    values goes through this, so its prompt and its batch and context sizes agree."""
    plain = _plain_stream(drama, engine_name, model)
    if plain:
        remembered = _without_untouched_defaults(remembered, is_novel, engine_name, model)
    return remembered, get_translate_config_defaults(is_novel, engine_name, model, plain)


def get_translate_config(drama_id: int) -> dict:
    drama = ownership_service.require_drama(drama_id)
    is_novel = drama.get("content_mode") == "novel_narration"
    has_novel = novel_files_service.has_reference(drama_id, drama)
    lines = db.load_line_objects(drama_id)
    translated = [ln for ln in lines if ln.zh.strip() and ln.en.strip()]
    monthly_cap = month_cap_usd()
    free_tier = bool(settings_service.get("gemini_free_tier"))
    engine_name = (drama.get("translation_engine")
                   or engine_routing_service.resolve_capability("translation.cheap"))
    translate_start = profile_service.translate_start(drama)
    # The form starts on the model the last run used, so that is the model the plain
    # prompt would apply to.
    start_model = translate_start.get("engine_model")
    plain = _plain_stream(drama, engine_name, start_model)
    if plain:
        translate_start = _without_untouched_defaults(translate_start, is_novel, engine_name, start_model)
    return {
        "drama_id": drama_id,
        "translation_engine": engine_name,
        "line_ai_engine": engine_routing_service.line_tool_engine(drama),
        "engines": (engines := translate_service.list_engines()),
        "batch_size_defaults": engine_registry.batch_size_defaults(engines),
        "style_presets": [{"key": k, "label": v["label"], "guidance": v["guidance"]}
                          for k, v in translation_guide.PICKER_STYLE_PRESETS.items()],
        "default_style_preset": "novel" if is_novel else "audio_drama",
        "locales": list(settings_service.LOCALE_CHOICES),
        "workflow_tiers": [
            {"key": k, "label": t["label"], "translation_engine": t["translation_engine"],
             "engine_model": t["engine_model"], "reflect": bool(t["reflect"]),
             "auto_qc": bool(t["auto_qc"])}
            for k in engine_registry.WORKFLOW_TIERS
            for t in [engine_registry.effective_tier(k)] if t is not None],
        "defaults": get_translate_config_defaults(is_novel, engine_name, start_model if plain else None,
                                                   plain_stream=plain),
        "default_locale": settings_service.get("default_locale"),
        "default_style_note": novel_genre_service.default_style_note(
            drama, str(settings_service.get("default_style_note") or "")),
        "project_instructions": drama.get("project_instructions"),
        "series_instructions": drama.get("series_instructions"),
        "has_novel_reference": has_novel,
        "line_count": len(lines),
        "untranslated_count": translation_finish.untranslated_line_count(drama_id),
        "translated_count": len(translated),
        "checked_count": sum(kept_as_checked(ln, True) for ln in translated),
        "last_translate_errors": _parse_errors(drama.get("last_translate_errors")),
        "previous_episode_summary_present": bool(drama.get("previous_episode_summary")),
        "monthly_cap_usd": monthly_cap,
        # The form shows it as "X of $cap" (what the cap counts, since any
        # reset) or, with no cap, as the month's real spend.
        "month_spend": db.get_month_spend(since_reset=monthly_cap > 0),
        "confirm_paid_run_usd": confirm_paid_run_setting(),
        "cap_applies_by_engine": {name: engine_cap_applies(name, free_tier, None)
                                  for name in engine_registry.ENGINES},
        "bulk_supported_engines": [e for e in bulk_translate.BULK_ENGINES
                                   if not (e == "gemini" and free_tier)],
        # Probed only when the drama translates with Ollama; None = not checked.
        "ollama_reachable": ollama_reachable() if engine_name == "ollama" else None,
        "default_female_pronouns": _saved_bool(drama.get("default_female_pronouns")),
        "include_genre_notes": _saved_bool(drama.get("include_genre_notes")),
        "translate_by_sentence": _saved_bool(drama.get("translate_by_sentence")),
        "translate_start": translate_start,
    }


def _saved_bool(value) -> Optional[bool]:
    return None if value is None else bool(value)


def validate_run_options(engine_name: str, model, *, locale: str, style_preset: str,
                         context_window: int, context_window_ahead: int, batch_size: int,
                         job_cost_cap_usd, gemini_free_tier: bool) -> None:
    """The checks on a translate run's own options, shared by
    start_translate_run and the other translate entry points so all refuse
    the same values. Takes resolved values (defaults already applied). InvalidInputError
    / UnsupportedOperationError."""
    if locale not in settings_service.LOCALE_CHOICES:
        raise InvalidInputError("Unknown English variant.")
    if style_preset not in translation_guide.STYLE_PRESETS:
        raise InvalidInputError("Unknown style preset.")
    if job_cost_cap_usd is not None and job_cost_cap_usd < 0:
        raise InvalidInputError("job_cost_cap_usd can't be negative.")
    _require_offered_model(engine_name, model)
    if (gemini_free_tier and engine_name == "gemini"
            and model in engine_gemini.GEMINI_FREE_TIER_UNAVAILABLE_MODELS):
        raise UnsupportedOperationError("That model isn't available on Gemini's free tier.")
    if min(context_window, context_window_ahead) < 0 or batch_size < 1:
        raise InvalidInputError("Context window and batch size are out of range.")
    if batch_size > MAX_BATCH_SIZE:
        raise InvalidInputError(f"Batch size can't be more than {MAX_BATCH_SIZE}: a larger "
                                f"batch's reply can be cut off by the engine's output limit.")


def _estimate_run_calls(drama_id, drama, stand_in, targets, zh_lines, batch_size, reflect,
                        context_lines, *, whole_title, bulk, style_preset) -> float:
    """Dollars for every paid call a translate run makes: its batches (with the
    title's real prompt), the pre-read of the whole episode and the episode summary.
    The summary is priced on its own engine, which Settings can set apart from the run's."""
    ids = {ln["id"] for ln in targets}
    lines = [ln for ln in db.load_line_objects(drama_id) if ln.id in ids]
    glossary_terms, style_guidelines, _ = workspace_job_service.build_run_style_context(
        drama_id, drama, lines, style_preset,
        engine_name=stand_in.name, model=stand_in.model)
    stable_text = engine_prompts.build_stable_system_text({
        "drama_meta": drama, "style_guidelines": style_guidelines, "glossary_terms": glossary_terms})
    inp, out, repeated = pricing.estimate_run_tokens(zh_lines, batch_size, stable_text, context_lines)
    cached = repeated if stand_in.name == "claude" else 0
    total = float(pricing.estimate_cost_for_engine(stand_in, inp, out, cached))
    if reflect:
        total *= 3  # three calls per batch instead of one
    if bulk:
        return total
    if (whole_title and len(zh_lines) >= 2 and settings_service.get("episode_brief")
            and not (drama.get("episode_brief") or "").strip()
            and stand_in.name not in engine_registry.TRANSLATION_ONLY_ENGINES):
        total += pricing.estimate_cost_for_engine(
            stand_in, *pricing.estimate_episode_brief_tokens(zh_lines))
    summary = str(settings_service.get("episode_summary_engine"))
    summary_model = (stand_in.model if summary == stand_in.name
                     else engine_registry.effective_default_model(summary))
    summary_engine = SimpleNamespace(
        name=summary, model=summary_model,
        free_tier=summary == "gemini" and bool(settings_service.get("gemini_free_tier")))
    if paid_calls.is_paid(summary, summary_engine):
        total += pricing.estimate_cost_for_engine(
            summary_engine, *pricing.estimate_episode_summary_tokens(zh_lines))
    return total


def _alignment_check_estimate(engine_name: str, model, targets) -> Optional[float]:
    """Dollars the source-match judge is expected to spend after a Workspace run of these
    lines, or None when it would not run: the setting is off, the engine cannot judge (the
    same test as alignment_judge.judge_for, read from the engine class), or bge-m3 is not
    on the Ollama server, without which the check stops before the judge."""
    from engine_backends import alignment_check, alignment_judge
    if (not settings_service.get("translate_alignment_check")
            or not getattr(engine_registry.ENGINES.get(engine_name), "supports_reference", False)
            or not settings_service.source_match_model_present()):
        return None
    checked = sum(1 for ln in targets
                  if len((ln.get("zh") or "").strip()) >= alignment_check.MIN_SOURCE_CHARS)
    stand_in = SimpleNamespace(name=engine_name, model=model, free_tier=False)
    return float(pricing.estimate_cost_for_engine(stand_in, *alignment_judge.estimate_tokens(checked)))


def estimate_translate_cost(drama_id: int, engine_name: str | None = None, model: str | None = None,
                            reflect: bool = False, force_retranslate: bool = False,
                            bulk: bool = False, gemini_free_tier: bool | None = None,
                            job_cost_cap_usd: float | None = None, line_ids=None,
                            batch_size: int | None = None, chapter_from: int | None = None,
                            chapter_to: int | None = None, style_preset: str | None = None,
                            check_balance: bool = False, keep_checked: bool = False) -> dict:
    """check_balance: ask DeepSeek for the account's balance, only for a caller
    who may spend it (a member could otherwise narrow the balance down by
    estimating line sets of different sizes).
    line_ids (optional): estimate only these lines (of those the run
    would translate). batch_size (optional): the run's own batch size, which
    sets how many times the instructions are sent; omitted, the engine's default.
    style_preset (optional): the Style the form picked; omitted, the title's own.
    keep_checked: translate_run_options.select_lines's.
    price_unknown: the run costs money the engine's server sets, so every dollar
    figure is None."""
    reflect = reflect and engine_registry.REFLECT_RUNS_ENABLED
    gemini_free_tier = settings_service.resolve_gemini_free_tier(gemini_free_tier)
    drama = ownership_service.require_drama(drama_id)
    line_ids = translate_run_options.chapter_line_ids(drama_id, chapter_from, chapter_to, line_ids)
    engine_name = (engine_name or drama.get("translation_engine")
                   or engine_routing_service.resolve_capability("translation.cheap"))
    if engine_name not in engine_registry.ENGINES:
        raise InvalidInputError(engine_registry.unknown_engine_message(engine_name))
    if reflect and engine_name in engine_registry.TRANSLATION_ONLY_ENGINES:
        raise UnsupportedOperationError(f"{engine_name} can't run Reflect mode.")
    _require_offered_model(engine_name, model)
    if (gemini_free_tier and engine_name == "gemini"
            and model in engine_gemini.GEMINI_FREE_TIER_UNAVAILABLE_MODELS):
        raise UnsupportedOperationError(f"{model} isn't available on Gemini's free tier.")
    if bulk and engine_name == "gemini" and gemini_free_tier:
        raise UnsupportedOperationError("Bulk mode needs Claude, Gemini (paid) or DeepSeek.")
    if job_cost_cap_usd is not None and job_cost_cap_usd < 0:
        raise InvalidInputError("job_cost_cap_usd can't be negative.")
    if style_preset and style_preset not in translation_guide.STYLE_PRESETS:
        raise InvalidInputError("Unknown style preset.")

    free_tier = engine_name == "gemini" and gemini_free_tier
    resolved_model = model or engine_registry.effective_default_model(engine_name)
    cap_applies = engine_cap_applies(engine_name, gemini_free_tier, resolved_model)
    free = (engine_registry.is_free_engine(engine_name) and not cap_applies) or free_tier
    price_unknown = engine_registry.price_unknown(engine_name)

    lines = db.load_lines(drama_id)
    targets = [ln for ln in lines if (ln.get("zh") or "").strip()
               and (force_retranslate or not (ln.get("en") or "").strip())
               and (line_ids is None or ln.get("id") in line_ids)]
    if keep_checked:
        kept = {ln.id for ln in db.load_line_objects(drama_id) if kept_as_checked(ln, True)}
        targets = [ln for ln in targets if ln["id"] not in kept]

    estimated = None
    if targets and not price_unknown:
        # The helpers only read name/model/free_tier, so a stand-in avoids
        # constructing a real engine (SDK import, key, network).
        stand_in = SimpleNamespace(name=engine_name, model=resolved_model, free_tier=free_tier)
        is_novel = drama.get("content_mode") == "novel_narration"
        defaults = get_translate_config_defaults(is_novel, engine_name, model,
                                                 _plain_stream(drama, engine_name, model))
        if batch_size is None:
            batch_size = defaults["batch_size"]
        zh_lines = [ln["zh"] for ln in targets]
        estimated = _estimate_run_calls(
            drama_id, drama, stand_in, targets, zh_lines, batch_size, reflect,
            (defaults["context_window"], defaults["context_window_ahead"]),
            whole_title=line_ids is None, bulk=bulk,
            style_preset=style_preset or profile_service.style_preset(drama))
        if bulk and not reflect and cap_applies:
            estimated *= bulk_translate.BATCH_PRICE_FACTOR
    alignment_usd = (_alignment_check_estimate(engine_name, resolved_model, targets)
                     if targets and not bulk and not free and not price_unknown else None)

    monthly_cap = month_cap_usd() if cap_applies else 0.0
    spend = db.get_month_spend() if monthly_cap else 0.0
    effective_cap = None
    monthly_refusal = False
    if cap_applies:
        effective_cap, refusal = pricing.resolve_cost_cap(
            job_cost_cap_usd, monthly_cap, spend)
        monthly_refusal = bool(refusal)
    if price_unknown:
        effective_cap = None  # this run's own cost can never reach it

    return {
        "engine": engine_name,
        "model": resolved_model,
        "estimated_usd": estimated,
        "alignment_check_usd": alignment_usd,
        "target_line_count": len(targets),
        "free": free,
        "price_unknown": price_unknown,
        "cap_applies": cap_applies,
        "effective_cap_usd": effective_cap,
        "monthly_refusal": monthly_refusal,
        "estimate_above_cap": bool(estimated is not None and effective_cap is not None
                                   and estimated > effective_cap),
        "balance_too_low": check_balance and translate_run_options.balance_too_low(engine_name, estimated),
        "confirm_above_usd": None if free else confirm_above_usd(monthly_cap, spend),
    }


CONFIRM_SHARE_OF_LEFT = 0.1


def confirm_above_usd(monthly_cap: float, spend: float) -> Optional[float]:
    """What a paid Translate run may cost above which it asks first: the Settings amount, or 10% of what is
    left of the monthly cap when that is lower, so a nearly spent cap asks about small runs too.
    None when the setting is 0."""
    amount = confirm_paid_run_setting()
    if amount <= 0:
        return None
    if monthly_cap > 0:
        amount = min(amount, CONFIRM_SHARE_OF_LEFT * max(0.0, monthly_cap - spend))
    return round(amount, 2)


def load_novel_reference(drama_id: int, drama: dict) -> Optional[str]:
    return novel_files_service.read_reference_text(drama_id, drama)


def pick_summary_engine(allow_paid: bool = True):
    """The episode-summary engine from Settings (default Claude); (None, None), so the summary is skipped, if it
    can't be built or the pick has no key. Never fails the translation.
    allow_paid=False (an API caller without engines.paid) also skips a pick
    that is not engine_registry.open_to_all_accounts: it would spend the owner's key."""
    choice = str(settings_service.get("episode_summary_engine"))
    if not allow_paid and not engine_registry.open_to_all_accounts(choice):
        return None, None
    try:
        api_key = translate_service.resolve_api_key(choice)
        if not api_key:
            return None, None
        return engine_registry.get_engine(
            choice, api_key, free_tier=choice == "gemini" and bool(settings_service.get("gemini_free_tier"))
        ), choice
    except Exception as exc:
        from applog import get_logger
        get_logger().warning("Episode summary engine %s could not be built: %s", choice,
                             engine_shared.redact_secrets(str(exc)))
        return None, None


_OLLAMA_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")


def _is_safe_ollama_model(model) -> bool:
    """Only hosted Ollama tags (ending in -cloud) are accepted, and of a safe
    shape: no whitespace, no "..", no leading slash. Local models are refused."""
    return (isinstance(model, str) and _OLLAMA_MODEL_RE.fullmatch(model) is not None
            and ".." not in model and engine_local.is_ollama_cloud_model(model))


def _require_offered_model(engine_name: str, model) -> None:
    """InvalidInputError unless `model` is None or one this engine offers
    (translate_service.list_engines, the same list preset saving checks);
    ollama takes any safe-shaped name (_is_safe_ollama_model); an engine
    without a model list allows only its own default. A free-form model
    string would otherwise reach the engine as is."""
    if model is None:
        return
    if engine_name == "ollama":
        if _is_safe_ollama_model(model):
            return
        raise InvalidInputError("That model isn't offered for this engine.")
    models = next((e["models"] for e in translate_service.list_engines()
                   if e["name"] == engine_name), None)
    allowed = models if models is not None else [
        engine_registry.builtin_default_model(engine_name), engine_registry.effective_default_model(engine_name)]
    if not isinstance(model, str) or model not in (*allowed, *legacy_ids(engine_name)):
        raise InvalidInputError("That model isn't offered for this engine.")


def _restartable_when_plain(start):
    """Lets the GPU guard stop a plain run and start it again with the same
    call (jobs/gpu_guard.py). A plain run saves each batch as it goes and a new
    one translates only the lines still empty, so the restart carries on. A
    forced re-translation would redo finished lines, and Reflect, bulk or a
    chosen set of lines would not start the same way, so those don't."""
    signature = inspect.signature(start)

    @functools.wraps(start)
    def run(*args, **kwargs):
        call = signature.bind(*args, **kwargs).arguments
        if any(call.get(k) for k in ("force_retranslate", "reflect", "bulk", "line_ids")):
            return start(*args, **kwargs)
        with gpu_guard.restartable(f"translate_{call['drama_id']}", functools.partial(run, **call)):
            return start(*args, **kwargs)
    return run


@_restartable_when_plain
def start_translate_run(drama_id: int, engine_name: str | None = None, model: str | None = None,
                        style_preset: str | None = None, style_note: str | None = None,
                        locale: str | None = None, force_retranslate: bool = False,
                        context_window: int | None = None, context_window_ahead: int | None = None,
                        batch_size: int | None = None, line_ids: list | None = None,
                        gemini_free_tier: bool | None = None, job_cost_cap_usd: float | None = None,
                        fallback_chain: list | None = None, reflect: bool = False,
                        bulk: bool = False, default_female_pronouns: bool | None = None,
                        include_genre_notes: bool | None = None, allow_paid_summary: bool = True,
                        own_lines_only: bool = False, expected_en: dict | None = None,
                        record_run: bool = True, memory_examples: bool = False, replace_flags: frozenset = frozenset(),
                        chapter_from: int | None = None, chapter_to: int | None = None, keep_checked: bool = False) -> dict:
    """Starts a normal translation (single pass; not bulk, not Reflect) as a
    background job that does everything, DB write included: field-scoped
    `en` writes by permanent line id (run_translate_job), then the shared
    finish_translation_run. Builds the same glossary / style guidelines /
    character names / locale as the Workspace button.
    line_ids (optional) restricts the run to those lines; the rest are only
    context. Only empty-`en` lines are translated unless force_retranslate,
    so hand-edited translations survive. keep_checked: see select_lines.

    fallback_chain: optional ordered [{"engine", "model"}, ...] tried
    in turn -- for the rest of the run -- when the active engine fails with an
    auth error, rate limit, timeout or connection error (never a moderation
    refusal or a generic exception). The whole chain must be one class:
    all instruction-following or all TRANSLATION_ONLY_ENGINES, no duplicates.
    Each engine has its own cost cap and spend; the job result's
    "fallbacks" lists any switch that happened.

    reflect: three-pass Reflect mode through the same
    run_translate_job (critiques saved as notes by line).
    bulk: submits through bulk_translate (Claude/Gemini batch API,
    DeepSeek off-peak schedule; with reflect, the three-stage bulk Reflect
    pipeline) inside job `bulk_translate_{id}`, which also polls the batch
    (each Reflect stage in turn) until applied, failed or cancelled; results
    are applied by line id by bulk_translate itself. Neither mode takes a
    fallback chain (Reflect calls call_llm_json, which FallbackEngine does
    not wrap; a batch is bound to one provider); bulk takes no line_ids.

    default_female_pronouns / include_genre_notes: the "Default ambiguous pronouns to she/her" and
    "Include baihe/GL genre guidance" toggles (a preset's values, which the client holds; nothing links a
    drama to a preset in the DB). None means the title's saved choice, or without one the defaults: she/her
    off, genre guidance on. A value passed, like the run's engine settings, is saved for the title once the
    run starts, except for a redo of picked lines (line_ids; a chapter range is still a normal run).

    own_lines_only (with line_ids): run_translate_job's own_lines_only -- a
    line edited while the job runs keeps the edit. replace_flags: translate_pipeline's, for a redo of flagged lines.
    expected_en (with line_ids): {line id: English} the caller chose the
    lines by; a line whose English differs once loaded here was edited
    since and is dropped (ConflictError if none is left). With line_ids,
    the result's line_ids are the ids the job will actually translate.

    NotFoundError (drama), InvalidInputError, UnsupportedOperationError
    (nothing to translate / cap refusal / mode not available for the
    engine), DependencyUnavailableError (no key), ConflictError (already
    running). gemini_free_tier None means the saved Settings value.
    chapter_from / chapter_to (1-based): line_ids for those chapters' lines, the rest only context."""
    reflect = reflect and engine_registry.REFLECT_RUNS_ENABLED
    gemini_free_tier = settings_service.resolve_gemini_free_tier(gemini_free_tier)
    drama = ownership_service.require_drama(drama_id)
    record_run = record_run and line_ids is None
    line_ids = translate_run_options.chapter_line_ids(drama_id, chapter_from, chapter_to, line_ids)
    opts = _resolve_run_options(
        drama, engine_name, model, style_preset, style_note, locale, context_window,
        context_window_ahead, batch_size, job_cost_cap_usd, gemini_free_tier)
    engine_name, model, locale = opts.engine_name, opts.model, opts.locale
    opts.record_run = record_run
    translate_run_options.check_mode_options(engine_name, gemini_free_tier, reflect, bulk, fallback_chain,
                        own_lines_only, line_ids)

    lines, target_ids, eligible = translate_run_options.select_lines(
        drama_id, line_ids, expected_en, force_retranslate, keep_checked)
    chain, built, caps = _build_engine_chain(
        engine_name, model, fallback_chain, gemini_free_tier, job_cost_cap_usd)

    job_id, bulk_estimate = _job_id_and_bulk_estimate(
        drama_id, bulk, engine_name, model, caps[0], reflect, force_retranslate, gemini_free_tier,
        job_cost_cap_usd, opts.style_preset, keep_checked)

    engines, engine, cost_cap = translate_run_options.instantiate_engines(built, chain, caps, not (reflect or bulk))

    resp, run_settings, novel_reference, glossary_terms, style_guidelines = _prepare_run(
        job_id, drama_id, drama, lines, eligible, engines, chain, opts, reflect, bulk,
        force_retranslate, own_lines_only, include_genre_notes, default_female_pronouns,
        memory_examples, keep_checked)

    if bulk:
        _launch_bulk(job_id, drama_id, drama, engines[0], opts, reflect, novel_reference,
                     glossary_terms, style_guidelines, force_retranslate, job_cost_cap_usd,
                     run_settings, include_genre_notes, default_female_pronouns, bulk_estimate, keep_checked)
        return {**resp, "fallback_engines": []}

    _launch_translate(job_id, drama_id, drama, lines, engine, cost_cap, chain, opts, reflect,
                      novel_reference, glossary_terms, style_guidelines, force_retranslate,
                      target_ids, own_lines_only, allow_paid_summary, run_settings,
                      include_genre_notes, default_female_pronouns, replace_flags, keep_checked)
    if target_ids is not None:
        # expected_en may have dropped some of the caller's ids.
        resp["line_ids"] = sorted(ln.id for ln in eligible)
    return resp


def _job_id_and_bulk_estimate(drama_id, bulk, engine_name, model, cap, reflect, force_retranslate,
                              gemini_free_tier, job_cost_cap_usd, style_preset, keep_checked):
    """(job id, bulk estimate or None); refuses when that job is already busy."""
    job_id, bulk_estimate = f"translate_{drama_id}", None
    if bulk:
        bulk_estimate = translate_run_options.require_bulk_ready(
            drama_id, engine_name, model, cap, reflect, force_retranslate,
            gemini_free_tier, job_cost_cap_usd, estimate_translate_cost, style_preset, keep_checked)
        job_id = bulk_job_id(drama_id)
    _refuse_if_busy(job_id)
    return job_id, bulk_estimate


def _prepare_run(job_id, drama_id, drama, lines, eligible, engines, chain, opts, reflect, bulk,
                 force_retranslate, own_lines_only, include_genre_notes,
                 default_female_pronouns, memory_examples=False, keep_checked=False):
    """(response, run settings, novel reference, glossary terms, style guidelines)."""
    if not bulk:
        translate_run_options.require_no_pending_bulk_overlap(drama_id, eligible)
    glossary_terms, style_guidelines, _names = workspace_job_service.build_run_style_context(
        drama_id, drama, lines, opts.style_preset,
        include_genre_notes=include_genre_notes,
        default_female_pronouns=default_female_pronouns,
        principal=acting.acting_principal(), memory_examples=memory_examples,
        engine_name=opts.engine_name, model=opts.model)
    novel_reference = load_novel_reference(drama_id, drama)
    resp = {"job_id": job_id, "drama_id": drama_id, "engine": opts.engine_name,
            "model": getattr(engines[0], "model", opts.model), "target_line_count": len(eligible),
            "fallback_engines": [c["engine"] for c in chain[1:]], "reflect": reflect, "bulk": bulk}
    run_settings = run_settings_service.for_translate(
        drama, include_genre_notes, default_female_pronouns, glossary_terms, style_guidelines,
        opts.style_note, resp, locale=opts.locale, style_preset=opts.style_preset,
        context_window=opts.context_window, context_window_ahead=opts.context_window_ahead,
        batch_size=opts.batch_size, force_retranslate=force_retranslate,
        own_lines_only=own_lines_only, keep_checked=keep_checked)
    return resp, run_settings, novel_reference, glossary_terms, style_guidelines


def _launch_bulk(job_id, drama_id, drama, engine, opts, reflect, novel_reference,
                 glossary_terms, style_guidelines, force_retranslate, job_cost_cap_usd,
                 run_settings, include_genre_notes, default_female_pronouns,
                 estimate_usd=None, keep_checked=False) -> None:
    submit = bulk_submit_service.bulk_submitter(
        drama_id, drama, engine, opts.engine_name, reflect, novel_reference, glossary_terms,
        style_guidelines, opts.style_note or "", opts.locale, opts.style_preset,
        opts.context_window, opts.context_window_ahead, opts.batch_size, force_retranslate,
        job_cost_cap_usd, drama.get("series_id"), estimate_usd, keep_checked)
    runner = run_bulk_translate_job
    if estimate_usd is not None:
        key = paid_job_service.bulk_hold_key(drama_id, "translate")
        paid_job_service.hold_bulk_spend(key, estimate_usd)
        submit = paid_job_service.holding_bulk_spend(key, submit)
        runner = paid_job_service.holding_bulk_spend(key, run_bulk_translate_job)
    started = False
    try:
        started = job_launch.start_job(
            job_id, runner, job_id, engine, opts.engine_name, submit,
            month_cap_usd() or None,
            description=f"Bulk {'Reflect ' if reflect else ''}translation (title #{drama_id})",
            run_settings=run_settings, line_fields=("en", "flag", "flag_note"))
    finally:
        if estimate_usd is not None and not started:
            paid_job_service.release_bulk_spend(key)
    if not started:
        raise ConflictError("A translation is already running for this title.")
    _record_started_run(drama_id, drama, opts, include_genre_notes, default_female_pronouns)


def _refuse_if_busy(job_id: str) -> None:
    if background_jobs.is_running(job_id):
        raise ConflictError("A translation is already running for this title.")
    # A cancelled run's request can run on at the provider for minutes; a new run now would fail in its first batch.
    if llm_tasks.abandoned_request_alive(job_id):
        raise ConflictError(llm_tasks.PREVIOUS_REQUEST_MESSAGE)


def _launch_translate(job_id, drama_id, drama, lines, engine, cost_cap, chain, opts, reflect,
                      novel_reference, glossary_terms, style_guidelines, force_retranslate,
                      target_ids, own_lines_only, allow_paid_summary, run_settings,
                      include_genre_notes, default_female_pronouns, replace_flags,
                      keep_checked) -> None:
    # Imported here: it needs this module for the drama lookup and Ollama probe.
    from services import episode_summary_service
    summary_engine, summary_choice = pick_summary_engine(allow_paid=allow_paid_summary)
    summary_skip_reason = ("" if summary_engine is not None
                           else episode_summary_service.no_engine_reason(allow_paid_summary))

    started = job_launch.start_job(
        job_id, workspace_job_service.run_translate_job,
        job_id, drama_id, lines, engine, drama, opts.style_note or "",
        novel_reference, force_retranslate, opts.locale, glossary_terms,
        style_guidelines, opts.engine_name, opts.style_preset, opts.context_window,
        settings_service.get("ollama_num_ctx_override") or None, reflect=reflect,
        cost_cap_usd=cost_cap,
        context_window_ahead=opts.context_window_ahead, batch_size=opts.batch_size,
        novel_char_budget=opts.chosen_batch_size is None,
        summary_engine=summary_engine, summary_engine_choice=summary_choice,
        summary_monthly_cap_usd=month_cap_usd() or None, summary_skip_reason=summary_skip_reason,
        target_ids=target_ids, own_lines_only=own_lines_only,
        replace_flags=replace_flags, keep_checked=keep_checked,
        description=f"{'Reflect-mode t' if reflect else 'T'}ranslation (title #{drama_id})",
        run_settings=run_settings, line_fields=("en", "flag", "flag_note"))
    if not started:
        raise ConflictError("A translation is already running for this title.")
    _record_started_run(drama_id, drama, opts, include_genre_notes, default_female_pronouns)


def run_engine_name(drama_id: int) -> str:
    """The engine a run on this title uses when the caller names none."""
    drama = ownership_service.require_drama(drama_id)
    return (drama.get("translation_engine")
            or engine_routing_service.resolve_capability("translation.cheap"))


def run_model_and_batch_size(drama_id: int, engine_name: str) -> tuple:
    """(model, batch size) a run on `engine_name` would use when the caller passes neither:
    the title's last run's choices, else the engine's defaults, so an estimate made before
    the click prices the run that follows it."""
    opts = _resolve_run_options(ownership_service.require_drama(drama_id), engine_name, None, None, None,
                                None, None, None, None, None,
                                settings_service.resolve_gemini_free_tier(None))
    return opts.model, opts.batch_size


def _resolve_run_options(drama, engine_name, model, style_preset, style_note, locale,
                         context_window, context_window_ahead, batch_size,
                         job_cost_cap_usd, gemini_free_tier) -> SimpleNamespace:
    """The run's engine, model and knobs: what the caller passed, else the title's
    last run's, else the defaults -- validated."""
    engine_name = (engine_name or drama.get("translation_engine")
                   or engine_routing_service.resolve_capability("translation.cheap"))
    if engine_name not in engine_registry.ENGINES:
        raise InvalidInputError(engine_registry.unknown_engine_message(engine_name))
    is_novel = drama.get("content_mode") == "novel_narration"
    title_engine = (drama.get("translation_engine")
                    or engine_routing_service.resolve_capability("translation.cheap"))
    last = profile_service.title_run_defaults(drama, engine_name, title_engine)
    style_preset = style_preset or last.get("style_preset") or ("novel" if is_novel else "audio_drama")
    style_note = last.get("style_note", "") if style_note is None else style_note
    locale = locale or last.get("locale") or "en-US"
    if model is None and "model" in last:
        try:
            _require_offered_model(engine_name, last["model"])
            model = last["model"]
        except InvalidInputError:
            pass    # no longer offered: the engine's default
    last, defaults = remembered_and_defaults(drama, last, is_novel, engine_name, model)
    chosen_batch_size = batch_size if batch_size is not None else last.get("batch_size")
    context_window = last.get("context_window", defaults["context_window"]) if context_window is None else context_window
    context_window_ahead = (last.get("context_window_ahead", defaults["context_window_ahead"])
                            if context_window_ahead is None else context_window_ahead)
    batch_size = defaults["batch_size"] if chosen_batch_size is None else chosen_batch_size
    validate_run_options(
        engine_name, model, locale=locale, style_preset=style_preset,
        context_window=context_window, context_window_ahead=context_window_ahead,
        batch_size=batch_size, job_cost_cap_usd=job_cost_cap_usd,
        gemini_free_tier=gemini_free_tier)
    return SimpleNamespace(
        engine_name=engine_name, title_engine=title_engine, model=model,
        style_preset=style_preset, style_note=style_note, locale=locale,
        chosen_batch_size=chosen_batch_size, context_window=context_window,
        context_window_ahead=context_window_ahead, batch_size=batch_size)


def _build_engine_chain(engine_name, model, fallback_chain, gemini_free_tier, job_cost_cap_usd):
    """(chain, built, caps): the main engine then any fallbacks, each with its key
    and its own cost cap. `built` is (name, api_key, model, free_tier) per engine."""
    chain = [{"engine": engine_name, "model": model}] + [
        {"engine": f["engine"], "model": f.get("model")} for f in (fallback_chain or [])]
    chain_error = engine_fallback.fallback_chain_error(c["engine"] for c in chain)
    if chain_error:
        raise InvalidInputError(chain_error)
    for c in chain[1:]:  # the main engine's model is checked by validate_run_options
        _require_offered_model(c["engine"], c["model"])
    monthly_cap = month_cap_usd()
    month_spend = db.get_month_spend() if monthly_cap else 0.0
    member_room = member_room_usd()
    built, caps = [], []
    for c in chain:
        name = c["engine"]
        api_key = translate_service.resolve_api_key(name)
        if api_key is None:
            raise MissingKeyError(name)
        free_tier = name == "gemini" and gemini_free_tier
        if free_tier and c["model"] in engine_gemini.GEMINI_FREE_TIER_UNAVAILABLE_MODELS:
            raise UnsupportedOperationError("That model isn't available on Gemini's free tier.")
        cap = None
        # An omitted model runs the engine's default, which may be a hosted tag every account may use.
        if engine_cap_applies(name, gemini_free_tier, c["model"] or engine_registry.effective_default_model(name)):
            cap, refusal = pricing.resolve_cost_cap(
                job_cost_cap_usd, monthly_cap, month_spend)
            if refusal:
                raise UnsupportedOperationError(refusal)
            if member_room is not None:
                if member_room <= 0:
                    raise UnsupportedOperationError(paid_limits.PAID_LIMIT_MESSAGE)
                cap = member_room if cap is None else min(cap, member_room)
        caps.append(cap)
        built.append((name, api_key, c["model"], free_tier))
    return chain, built, caps


def member_room_usd() -> float | None:
    """What is left of the spending member's own monthly limit, or None when
    none applies. Part of the run's budget, because the limit is otherwise
    enforced only after a spend, and parallel lanes would each land one
    more batch past it."""
    user_id = db.current_spender()
    if user_id is None:
        return None
    limit = paid_limits.paid_limit_usd(user_id)
    if limit is None:
        return None
    return limit - db.get_user_month_spend(user_id)


def _record_started_run(drama_id, drama, opts, include_genre_notes, default_female_pronouns) -> None:
    if not opts.record_run:    # a queued item's own settings are not the title's starting values
        return
    save_style_toggles(drama_id, include_genre_notes, default_female_pronouns)
    profile_service.remember_run(
        drama_id, drama, on_title_engine=opts.engine_name == opts.title_engine,
        model=engine_registry.model_to_save(opts.engine_name, opts.model),
        style_preset=opts.style_preset, style_note=opts.style_note, locale=opts.locale,
        batch_size=opts.chosen_batch_size, context_window=opts.context_window,
        context_window_ahead=opts.context_window_ahead)


def save_style_toggles(drama_id: int, include_genre_notes=None,
                       default_female_pronouns=None,
                       translate_by_sentence=None) -> None:
    """Stores the toggles a run was started with as the title's choice, so
    every later run that is not handed them (retry, glossary re-translate,
    line AI) and the Translate stage use the same values. None leaves
    a stored value as it is."""
    saved = {k: int(bool(v)) for k, v in (
        ("include_genre_notes", include_genre_notes),
        ("default_female_pronouns", default_female_pronouns),
        ("translate_by_sentence", translate_by_sentence)) if v is not None}
    if saved:
        db.update_drama(drama_id, **saved)


def resume_bulk_translations(drama_id: int) -> dict:
    """After a restart: starts a poller for each of this drama's pending
    bulk jobs (bulk_poll.resume_pending), with engines built from server-side keys only."""
    ownership_service.require_drama(drama_id)
    out = bulk_poll.resume_pending(drama_id, _bulk_engine_factory, month_cap_usd() or None)
    return {"drama_id": drama_id,
            "jobs": [{"bulk_job_id": k, "state": v} for k, v in sorted(out.items())]}


def resume_interrupted_at_startup() -> dict:
    """API startup, only while the "bulk.auto_resume" setting is on: resumes
    every drama's pending bulk jobs through resume_pending, the same call as
    the manual resume, but only those on a free or local engine. A job on a
    paid engine (or whose engine has no key) is left pending and one
    notification says so; the person resumes it by hand.
    Nothing starts while a restore or maintenance holds the library. Never
    raises; returns {"enabled", "resumed", "skipped"} counts."""
    out = {"enabled": False, "resumed": 0, "skipped": 0}
    try:
        pending = db.list_bulk_jobs(statuses=bulk_poll.RESUMABLE_STATUSES)
        if not settings_service.get("bulk_auto_resume"):
            for job in pending:
                _log_bulk_resume(job, "left pending: automatic resume is off")
            return out
        out["enabled"] = True
        if not pending:
            return out
        if job_launch.exclusive_active() or job_launch.maintenance_active():
            out["skipped"] = len(pending)
            for job in pending:
                _log_bulk_resume(job, "left pending: a restore or maintenance holds the library")
            _notify_bulk_resume_skipped("the library is busy with a restore or maintenance")
            return out
        why = {}

        def factory(engine_name, model):
            # A restart must never start paid work the person did not just ask for.
            if engine_cap_applies(engine_name, bool(settings_service.get("gemini_free_tier")), model):
                why[engine_name] = "paid engines wait until you press Resume"
                return None
            try:
                engine = _bulk_engine_factory(engine_name, model)
            except MissingPackageError:
                why[engine_name] = "its Python package is not installed"
                return None
            if engine is None:
                why[engine_name] = "no API key is set for the engine"
            return engine
        cap = month_cap_usd() or None
        by_id = {j["id"]: j for j in pending}
        for drama_id in sorted({j["drama_id"] for j in pending}):
            for bulk_id, state in bulk_poll.resume_pending(drama_id, factory, cap).items():
                job = by_id.get(bulk_id) or {"id": bulk_id, "drama_id": drama_id}
                if state == "polling":
                    out["resumed"] += 1
                    _log_bulk_resume(job, "resumed")
                elif state == "needs_key":
                    out["skipped"] += 1
                    _log_bulk_resume(job, "left pending: "
                                     + why.get(job.get("engine"), "it could not be resumed"))
                else:
                    _log_bulk_resume(job, "already being polled")
        if out["skipped"]:
            _notify_bulk_resume_skipped("; ".join(sorted(set(why.values()))) or "not possible")
    except Exception as exc:
        try:
            from applog import get_logger
            get_logger().warning("Resuming bulk batches at startup failed: %s",
                                 engine_shared.redact_secrets(str(exc)))
        except Exception:
            pass
    return out


def _log_bulk_resume(job: dict, what: str) -> None:
    try:
        from applog import get_logger
        get_logger().warning(
            f"Bulk translation batch {job.get('id')} (title #{job.get('drama_id')}, "
            f"{job.get('status') or 'unknown'}) after the restart: {what}.")
    except Exception:
        pass


def _notify_bulk_resume_skipped(reason: str) -> None:
    from services import notification_service
    notification_service.record_event(
        "job_failed", f"Translation batches were not resumed after the restart: {reason}. "
        "Resume them from the title's Translate page.")


# Defined in the modules below; re-exported so `services.translate_run_service.<name>` keeps working.
from services.translate_bulk_run_service import (  # noqa: E402,F401
    bulk_job_id, _NEXT_REFLECT_STAGE, run_bulk_translate_job, _bulk_engine_factory,
    pending_bulk_engines, list_bulk_translations, cancel_bulk_translation,
    dismiss_translate_errors)
