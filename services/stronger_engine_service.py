"""
services/stronger_engine_service.py -- tiered translation
cost/quality. A drama is translated with its everyday (often cheap or local)
engine; on a line that looks hard, Review SUGGESTS the stronger engine the
user picked in Settings (capability "translation.high_quality") for
that one line. User decision 2026-09-29: suggest only, never switch
automatically -- nothing here runs on its own or writes a line.

- get_suggestions(): which lines to suggest it for, and why:
  "qc_flag" (the line carries a review flag), "glossary_conflict" (a glossary
  term is in the source but its translation is not in the English) or
  "ambiguous_term" (the review flag is an ambiguous reference or an uncertain
  name). Plus the per-line cost estimate (whole prompt included). No engine
  call. Offered only once the user picked a stronger engine in Settings.
- try_line(): one single-line translate with the stronger engine, with the
  same glossary, style guidelines, character hints, speaker name and novel
  reference a translate run sends, plus the lines before it.
  Returns the text for the user to accept (the client applies it through
  the compare-and-set line patch) -- it never writes the line.
  Refused once the monthly cap is used up or when the estimate would pass
  it; the spend is logged against the drama, also when the call fails or
  its answer is rejected (it may still have been billed).

The line is addressed by permanent `Line.id` and the engine is told that id;
the answer is taken only when exactly one comes back (never by position).
Keys are resolved server-side, never accepted or returned; an engine failure
is a fixed message with the redacted detail in the app log.
"""
import re

import db
from en_cleanup import drop_em_dashes
from engine_backends import engine_registry, translate_pipeline, prompts, pricing, shared
from engine_backends import line_text
from engine_backends import llm_tasks as engine_llm_tasks
from engine_backends import llm_tasks
from services import (
    engine_failure_service,
    engine_routing_service,
    ownership_service,
    profile_service,
    settings_service,
    translate_run_service,
    translate_service,
    workspace_job_service,
)
from lib.errors import (
    ConflictError,
    DependencyUnavailableError,
    MissingKeyError,
    NotFoundError,
    ServiceError,
    UnsupportedOperationError,
)
from lib import acting

CAPABILITY = "translation.high_quality"
OPERATION = "stronger_line"
CONTEXT_LINES = 3
MAX_LOG_CHARS = 300
_CJK_RE = re.compile(r"[぀-ヿ㐀-鿿가-힯]")
REASONS = {
    "qc_flag": "Flagged in review",
    "glossary_conflict": "A glossary term isn't used",
    "ambiguous_term": "Flagged as an ambiguous name or reference",
}
# The review flags that mean "ambiguous": an unresolved pronoun/reference, or
# a name that may be misspelled or inconsistently romanized.
AMBIGUOUS_FLAGS = {"ambiguous_reference", "name_uncertain"}


def _glossary(drama: dict) -> list:
    return db.list_run_glossary_terms(drama)


def _current_engine(drama: dict) -> str:
    return (drama.get("translation_engine")
            or engine_routing_service.resolve_capability("translation.cheap"))


def _stronger(drama: dict):
    """The engine to suggest, or None: only one the user picked explicitly in
    Settings (the unset default could be weaker than the drama's own engine)
    and not the one the drama already uses."""
    if not engine_routing_service.is_configured(CAPABILITY):
        return None
    stronger = engine_routing_service.resolve_capability(CAPABILITY)
    return stronger if stronger != _current_engine(drama) else None


def _targets(term: dict) -> list:
    aliases = [a.strip() for a in re.split(r"[|,，、]", term.get("aliases") or "") if a.strip()]
    trans = (term.get("term_translation") or "").strip()
    return [t for t in [trans] + [a for a in aliases if not _CJK_RE.search(a)] if t]


def line_reasons(line, glossary_terms) -> list:
    """Why a stronger engine may help this line ([] = no suggestion)."""
    zh, en = (line.zh or "").strip(), (line.en or "").strip()
    if not zh or not en:
        return []
    reasons = []
    if line.flag in AMBIGUOUS_FLAGS:
        reasons.append("ambiguous_term")
    elif line.flag and line.flag != "content_blocked":  # blocked lines have their own retry
        reasons.append("qc_flag")
    matched = engine_llm_tasks.matching_glossary_terms(zh, glossary_terms)
    en_low = en.lower()
    if any(_targets(t) and not any(x.lower() in en_low for x in _targets(t)) for t in matched):
        reasons.append("glossary_conflict")
    return reasons


class _Probe:
    """Stands in for an engine where only name/model/free_tier/
    supports_reference are read (estimates, the prompt context)."""
    def __init__(self, engine_name: str):
        self.name = engine_name
        self.model = engine_registry.effective_default_model(engine_name)
        self.free_tier = engine_name == "gemini" and bool(settings_service.get("gemini_free_tier"))
        self.supports_reference = engine_name not in engine_registry.TRANSLATION_ONLY_ENGINES


def _run_context(drama_id: int, drama: dict, lines: list, engine) -> tuple:
    """(context, character_names): the same glossary, style guidelines
    (learned style, character gender hints), locale and novel reference a
    translate run sends (workspace_job_service.build_run_style_context)."""
    glossary, style, character_names = workspace_job_service.build_run_style_context(
        drama_id, drama, lines, profile_service.style_preset(drama), with_emotions=False,
        principal=acting.acting_principal())
    num_ctx = settings_service.get("ollama_num_ctx_override")
    locale, style_note = profile_service.locale_and_note(
        drama, str(settings_service.get("default_locale")),
        str(settings_service.get("default_style_note") or ""))
    context = translate_pipeline.build_translation_context(
        engine, drama, locale=locale, style_note=style_note,
        novel_reference=translate_run_service.load_novel_reference(drama_id, drama),
        glossary_terms=glossary, style_guidelines=style,
        ollama_num_ctx_override=num_ctx if isinstance(num_ctx, int) and num_ctx else None)
    return context, character_names


def _prompt_tokens(context: dict) -> float:
    try:
        return pricing.estimate_text_tokens(prompts.build_stable_system_text(dict(context)))
    except Exception:
        return 0


def _context_tokens(recent: list) -> float:
    return sum(pricing.estimate_text_tokens(z) + pricing.estimate_text_tokens(e) for z, e in recent)


def _estimate(engine_name: str, zh: str, prompt_tokens: float, context_tokens: float = 0) -> float | None:
    """Cost of one single-line call: the whole fixed prompt (instructions,
    glossary, style guide, novel excerpt) plus the line and its context,
    with the same CJK-aware token estimate as the run estimate. No key needed.
    None for an engine whose price is not known."""
    if engine_registry.price_unknown(engine_name):
        return None
    probe = _Probe(engine_name)
    input_tokens = int(prompt_tokens + context_tokens + pricing.estimate_text_tokens(zh)) + 100
    output_tokens = int(len(zh) / 2.5) + 20
    return round(pricing.estimate_cost_for_engine(probe, input_tokens, output_tokens), 6)


def _recent(lines: list, pos: int) -> list:
    return [(ln.zh, ln.en) for ln in lines[max(0, pos - CONTEXT_LINES):pos] if (ln.en or "").strip()]


def get_suggestions(drama_id: int) -> dict:
    """{drama_id, engine, current_engine, available, reason_labels, lines:
    [{line_id, reasons, estimate_usd}]}. available is False (and lines is
    empty) until a stronger engine is picked in Settings, or when it is the
    one the drama already uses."""
    drama = ownership_service.require_drama(drama_id)
    stronger = _stronger(drama)
    current = _current_engine(drama)
    out = {"drama_id": drama_id,
           "engine": stronger or engine_routing_service.resolve_capability(CAPABILITY),
           "current_engine": current, "available": stronger is not None,
           "reason_labels": dict(REASONS), "lines": []}
    if stronger is None:
        return out
    lines = db.load_line_objects(drama_id)
    glossary = _glossary(drama)
    prompt_tokens = None
    for pos, ln in enumerate(lines):
        reasons = line_reasons(ln, glossary)
        if not reasons:
            continue
        if prompt_tokens is None:  # built once, only when something is suggested
            prompt_tokens = _prompt_tokens(_run_context(drama_id, drama, lines, _Probe(stronger))[0])
        ctx_tokens = _context_tokens(_recent(lines, pos))
        out["lines"].append({"line_id": ln.id, "reasons": reasons,
                             "estimate_usd": _estimate(stronger, ln.zh, prompt_tokens, ctx_tokens)})
    return out


def stronger_engine_or_none(drama_id: int):
    """The Settings pick when it differs from the title's own engine, else None."""
    return _stronger(ownership_service.require_drama(drama_id))


def stronger_engine_name(drama_id: int) -> str:
    """The engine try_line will call, for the router's engines.paid gate;
    the router passes it on so the call can't use another one."""
    return _stronger(ownership_service.require_drama(drama_id)) or engine_routing_service.resolve_capability(CAPABILITY)


def _log_failure(exc: Exception):
    try:
        import applog
        applog.get_logger().error("stronger-engine line: "
                                  + shared.redact_secrets(str(exc))[:MAX_LOG_CHARS])
    except Exception:
        pass


def _refuse_over_cap(engine_name: str, free_tier: bool, estimate: float | None):
    # The engine is built with its default model, which is never a hosted tag.
    if not translate_run_service.engine_cap_applies(engine_name, free_tier, None):
        return
    monthly = translate_run_service.month_cap_usd()
    if not monthly:
        return
    spent = db.get_month_spend()
    _, refusal = pricing.resolve_cost_cap(None, monthly, spent)
    if refusal:
        raise UnsupportedOperationError(refusal)
    if estimate is not None and spent + estimate > monthly:
        raise UnsupportedOperationError(
            "This would go over your monthly spending cap. Raise the cap in Settings to try it.")


def _log_spend(drama_id: int, engine_name: str, engine) -> float:
    """Logs whatever the engine reports it used (a failed or rejected call
    can still be billed) and returns its cost, 0 when its price is not known."""
    usage = getattr(engine, "last_usage", None) or {}
    if not usage:
        return 0.0
    cost = pricing.estimate_cost_for_engine(
        engine, usage.get("input_tokens", 0), usage.get("output_tokens", 0),
        usage.get("cache_read_tokens", 0), usage.get("cache_write_tokens", 0))
    db.log_usage(drama_id, engine_name, getattr(engine, "model", "") or "", OPERATION,
                 usage.get("input_tokens", 0), usage.get("output_tokens", 0), cost,
                 usage.get("cache_read_tokens", 0))
    return cost


def try_line(drama_id: int, line_id: int, engine_name: str) -> dict:
    """Translates one line with the stronger engine. `engine_name` is the
    one the router's paid-engine check saw; if Settings changed since, the
    call is refused (409) rather than run on an engine nobody checked.
    Returns {drama_id, line_id, engine, model, text, based_on_en, cost_usd};
    writes nothing to the line (based_on_en is the English it was compared
    against, so the client's compare-and-set patch can refuse a stale
    apply)."""
    drama = ownership_service.require_drama(drama_id)
    lines = db.load_line_objects(drama_id)
    pos = next((i for i, ln in enumerate(lines) if ln.id == line_id), None)
    if pos is None:
        raise NotFoundError(f"No line with id {line_id} in this title.")
    line = lines[pos]
    if not (line.zh or "").strip():
        raise UnsupportedOperationError("This line has no source text.")
    stronger = _stronger(drama)
    if stronger is None:
        raise UnsupportedOperationError(
            "Pick a stronger engine than this title's own in Settings > Which engine does "
            "what first.")
    if stronger != engine_name:
        raise ConflictError("The stronger engine was changed in Settings; try again.")
    if line_text.is_english_line(line):
        # Already English: the "translation" is the line itself, with no call or cost.
        return {"drama_id": drama_id, "line_id": line.id, "engine": engine_name,
                "model": None, "text": line.zh.strip(), "based_on_en": line.en or "",
                "cost_usd": 0.0}
    api_key = translate_service.resolve_api_key(engine_name)
    if api_key is None:
        raise MissingKeyError(engine_name)
    free_tier = engine_name == "gemini" and bool(settings_service.get("gemini_free_tier"))
    context, character_names = _run_context(drama_id, drama, lines, _Probe(engine_name))
    recent = _recent(lines, pos)
    _refuse_over_cap(engine_name, free_tier, _estimate(
        engine_name, line.zh, _prompt_tokens(context), _context_tokens(recent)))
    try:
        engine = engine_registry.get_engine(
            engine_name, api_key, None, free_tier=free_tier,
            base_url=settings_service.ollama_url()
            if engine_name == "ollama" else None)
    except DependencyUnavailableError:
        raise  # a missing package is its own cause, not "could not be started"
    except Exception as e:
        _log_failure(e)
        raise ServiceError("The engine could not be started.") from None

    context["novel_reference"] = (context.get("novel_reference")
                                  if getattr(engine, "supports_reference", False) else None)
    context["line_ids"] = [line.id]
    context["line_languages"] = line_text.tagged_line_languages(
        [line], context["source_language"])
    context["speaker_labels"] = [character_names.get(line.speaker)]
    context["recent_context"] = recent

    def log_spend():
        return _log_spend(drama_id, engine_name, engine)

    try:
        try:
            results = list(llm_tasks.call_batch_bounded(
                engine, lambda: engine.translate_batch([line.zh], context),
                on_late_result=lambda _failed: log_spend()) or [])
        except (shared.LLMTaskTimeout, shared.TranslationCancelled):
            raise  # still running: on_late_result logs it when it ends
        except Exception:
            log_spend()
            raise
        cost = log_spend()
    except shared.ContentModerationBlocked:
        raise UnsupportedOperationError(
            f"{engine_name} refused this line on content grounds.") from None
    except Exception as e:
        _log_failure(e)
        raise engine_failure_service.engine_failure(
            e, engine_name, engine_failure_service.ENGINE_FAILED) from None
    # One id sent: exactly one answer is accepted, never guessed by position.
    text = results[0] if len(results) == 1 else None
    if not isinstance(text, str) or not text.strip():
        raise ServiceError("The engine returned no translation for this line.")
    return {"drama_id": drama_id, "line_id": line.id, "engine": engine_name,
            "model": getattr(engine, "model", None), "text": drop_em_dashes(text.strip(), line.zh),
            "based_on_en": line.en or "",
            "cost_usd": None if engine_registry.price_unknown(engine_name) else round(cost, 6)}
