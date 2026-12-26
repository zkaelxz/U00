"""
services/review_jobs_service.py -- the Review stage's
AI checks as background jobs that do everything themselves (DB write
included): consistency check, emotion tagging, translation notes, the
"needs a second look" flag pass, and bulk fix-flagged-lines.

Each start function validates, builds the engine from settings-resolved keys
(never a client-supplied key or URL; D2), copies the drama's lines from the
DB (with their permanent ids and `orig` baseline) and hands them to the same
runner the Workspace buttons use (services/workspace_review_job_service.py), so the
writes stay field-scoped: flag/flag_note (flag), the consistency-issues /
emotions / translation-notes tables (keyed by permanent line id), and
zh/en/flag/flag_note for fix-flagged. Never `fields=None`, and a field the
user changed in the meantime is not overwritten (db.save_lines diffs
against `orig`). AI results are matched by id inside the engine helpers,
never by list position.

bulk=True (parity R49) submits consistency / emotion / notes / flag through
Claude's or Gemini's batch API at half price instead (bulk_translate's
submit_bulk_* functions; submit_bulk_review below is the glue). The job
`bulk_<kind>_<drama_id>` submits, then polls until the batch is applied
(translate_run_service.run_bulk_translate_job). Results are applied by
bulk_translate itself, matched to lines by the request's custom_id and the
permanent line ids recorded with it, never by position, with field-scoped
writes (flag/flag_note; the emotions/notes/consistency tables). The batch
shows up in the drama's bulk job list and is cancelled like any other one.

Out of scope: Auto QC and the pacing auto-shorten (not jobs), and the
restructure tools.
"""
from typing import Optional

import background_jobs
from jobs import job_launch
from bulk import bulk_providers
from bulk import bulk_translate
import db
from lib.safe_paths import plain_file_in
from engine_backends import engine_registry, pricing
from engine_backends import gemini as engine_gemini
from services import (engine_routing_service, fixflag_translate, translate_run_options, ownership_service,
                      paid_job_service, profile_service, settings_service,
                      translate_run_service, translate_service, workspace_review_job_service,
                      transcribe_options_service)
from lib.errors import (
    ConflictError,
    InvalidInputError,
    MissingKeyError,
    UnsupportedOperationError,
)
from lib import acting

# kind -> (job id prefix, human label)
_KINDS = {
    "consistency": ("consistency_", "consistency check"),
    "emotion": ("emotion_", "emotion tagging"),
    "notes": ("notes_", "translation notes"),
    "flag": ("flag_", "review flagging"),
    "fix-flagged": ("fixflag_", "fix flagged lines"),
}

# The line columns each kind's job writes; issues, emotions and notes live
# in their own tables. A bulk emotion apply flags lines whose source
# changed while the batch was pending (bulk_apply.apply_emotion_results).
_LINE_FIELDS = {
    "consistency": (),
    "emotion": ("flag", "flag_note"),
    "notes": (),
    "flag": ("flag", "flag_note"),
    "fix-flagged": ("zh", "en", "flag", "flag_note"),
}

# bulk_translate kind -> its submit function. The API's "notes" is the
# batch kind "translation_notes".
_BULK_SUBMIT = {
    "flag": bulk_translate.submit_bulk_flag,
    "consistency": bulk_translate.submit_bulk_consistency,
    "emotion": bulk_translate.submit_bulk_emotion,
    "translation_notes": bulk_translate.submit_bulk_translation_notes,
}
_BULK_KIND = {"consistency": "consistency", "emotion": "emotion",
              "notes": "translation_notes", "flag": "flag"}


def bulk_job_id(kind: str, drama_id: int) -> str:
    return f"bulk_{kind}_{drama_id}"


def submit_bulk_review(kind: str, drama_id: int, engine, engine_choice: str,
                       **submit_kwargs):
    """Submits a flag/consistency/emotion/translation_notes batch (kind is
    the bulk_translate kind) with the drama's lines fresh from the database,
    so each carries its permanent id. Returns (bulk_job_id, provider)."""
    lines = db.load_line_objects(drama_id)
    provider = bulk_providers.make_provider(engine_choice, engine)
    bulk_id = _BULK_SUBMIT[kind](drama_id, lines, engine, engine_choice,
                                 provider=provider, **submit_kwargs)
    return bulk_id, provider


def _start_bulk(kind: str, drama_id: int, engine, engine_name: str, lines: list,
                submit_kwargs: dict) -> dict:
    """The bulk half of _start: one background job that submits the batch
    and polls it until bulk_translate has applied the results. The batch
    can't be stopped part-way once sent, so its estimate must fit in what
    the monthly cap has left, other unbilled batches included."""
    bulk_kind = _BULK_KIND[kind]
    job_id = bulk_job_id(kind, drama_id)
    pending = db.BULK_PENDING_STATUSES + ("submitting", "running")
    if background_jobs.is_running(job_id) or any(
            (j.get("kind") or "translate") == bulk_kind
            for j in db.list_bulk_jobs(drama_id, statuses=pending)):
        raise ConflictError(f"A bulk {_KINDS[kind][1]} is already pending for this title.")

    estimate = bulk_translate.estimate_generic_bulk_usd(bulk_kind, lines, engine, **submit_kwargs)
    key = paid_job_service.bulk_hold_key(drama_id, bulk_kind)
    paid_job_service.hold_bulk_spend(key, estimate)

    def submit():
        return submit_bulk_review(bulk_kind, drama_id, engine, engine_name,
                                  estimated_usd=estimate, **submit_kwargs)[0]
    started = False
    try:
        started = job_launch.start_job(
            job_id, paid_job_service.holding_bulk_spend(
                key, translate_run_service.run_bulk_translate_job),
            job_id, engine, engine_name, paid_job_service.holding_bulk_spend(key, submit),
            translate_run_service.month_cap_usd() or None,
            description=f"Bulk {_KINDS[kind][1]} (title #{drama_id})", line_fields=_LINE_FIELDS[kind])
    finally:
        if not started:
            paid_job_service.release_bulk_spend(key)
    if not started:
        raise ConflictError(f"A bulk {_KINDS[kind][1]} is already pending for this title.")
    return {"job_id": job_id, "drama_id": drama_id, "kind": kind, "engine": engine_name,
            "model": getattr(engine, "model", None), "line_count": len(lines), "bulk": True}


def _require_no_pending_bulk_of_kind(kind: str, drama_id: int) -> None:
    """A live pass beside a paid batch of the same kind pays for the work twice,
    and the batch's answers then land on lines this pass already changed.
    Consistency is included: it only writes the issues table, but the live
    pass and the batch each replace what the other saved."""
    bulk_kind = _BULK_KIND.get(kind)
    if bulk_kind is None:
        return
    pending = translate_run_options.BULK_IN_FLIGHT_STATUSES
    if any(j.get("kind") == bulk_kind for j in db.list_bulk_jobs(drama_id, statuses=pending)):
        raise ConflictError("A bulk translation is still pending for some of these lines. "
                            "Wait for it to finish, or cancel it first.")


def _start(kind: str, drama_id: int, engine_name: Optional[str], model: Optional[str],
           gemini_free_tier: bool | None, runner, make_args, allow_translation_only: bool = False,
           precheck=None, bulk: bool = False, bulk_kwargs=None) -> dict:
    """make_args(drama, lines, engine, engine_name) -> (args, extra kwargs)
    for start_job after the job id. bulk_kwargs(drama) -> extra kwargs for
    the kind's bulk_translate submit function."""
    prefix, label = _KINDS[kind]
    gemini_free_tier = settings_service.resolve_gemini_free_tier(gemini_free_tier)
    drama = ownership_service.require_drama(drama_id)
    lines = db.load_line_objects(drama_id)
    if not lines:
        raise UnsupportedOperationError("This title has no lines yet.")
    if precheck:
        precheck(lines)
    engine_name = engine_name or engine_routing_service.title_translation_engine(drama)
    if engine_name not in engine_registry.ENGINES:
        raise InvalidInputError(engine_registry.unknown_engine_message(engine_name))
    if not allow_translation_only and engine_name in engine_registry.TRANSLATION_ONLY_ENGINES:
        raise UnsupportedOperationError(
            f"{engine_name} is a translation-only engine and can't run this check.")
    if (gemini_free_tier and engine_name == "gemini"
            and model in engine_gemini.GEMINI_FREE_TIER_UNAVAILABLE_MODELS):
        raise UnsupportedOperationError("That model isn't available on Gemini's free tier.")
    if bulk and (engine_name not in ("claude", "gemini")
                 or (engine_name == "gemini" and gemini_free_tier)):
        raise UnsupportedOperationError("Bulk mode needs Claude or Gemini (paid) batch APIs.")
    api_key = translate_service.resolve_api_key(engine_name)
    if api_key is None:
        raise MissingKeyError(engine_name)
    # Every paid run, live or bulk, is refused once the month's cap is used up.
    translate_run_service.refuse_when_cap_spent(engine_name, gemini_free_tier, model)
    if bulk:
        paid_job_service.require_cap_for_unattended(engine_name, gemini_free_tier, model)
        engine = engine_registry.get_engine(engine_name, api_key, model)
        return _start_bulk(kind, drama_id, engine, engine_name, lines,
                           bulk_kwargs(drama) if bulk_kwargs else {})
    _require_no_pending_bulk_of_kind(kind, drama_id)
    job_id = f"{prefix}{drama_id}"
    if background_jobs.is_running(job_id):
        raise ConflictError(f"A {label} is already running for this title.")
    engine = engine_registry.get_engine(
        engine_name, api_key, model,
        free_tier=engine_name == "gemini" and gemini_free_tier,
        base_url=settings_service.ollama_url()
        if engine_name == "ollama" else None)
    args, kwargs = make_args(drama, lines, engine, engine_name)
    started = job_launch.start_job(
        job_id, runner, job_id, drama_id, *args,
        description=f"{label.capitalize()} (title #{drama_id})", **kwargs,
        line_fields=_LINE_FIELDS[kind])
    if not started:
        raise ConflictError(f"A {label} is already running for this title.")
    return {"job_id": job_id, "drama_id": drama_id, "kind": kind, "engine": engine_name,
            "model": getattr(engine, "model", model), "line_count": len(lines), "bulk": False}


def _language_kwargs(drama) -> dict:
    return {"source_language": drama.get("source_language")}


def _job_language(drama) -> dict:
    return {"lang": drama.get("source_language")}


def start_consistency_check(drama_id: int, engine_name: str | None = None, model: str | None = None,
                            gemini_free_tier: bool | None = None, bulk: bool = False) -> dict:
    """Same-term-translated-differently check; saves the consistency issues."""
    return _start("consistency", drama_id, engine_name, model, gemini_free_tier,
                  workspace_review_job_service.run_consistency_job,
                  lambda d, lines, eng, name: ((lines, eng, name), _job_language(d)), bulk=bulk,
                  bulk_kwargs=_language_kwargs)


def start_emotion_tagging(drama_id: int, engine_name: str | None = None, model: str | None = None,
                          gemini_free_tier: bool | None = None,
                          use_audio_cues: bool | None = None, bulk: bool = False) -> dict:
    """Emotional register per line, saved by permanent line id. use_audio_cues
    defaults on when the drama has audio."""
    def cues(drama):
        return bool(drama.get("audio_filename")) if use_audio_cues is None else use_audio_cues

    def make_args(drama, lines, eng, name):
        return (lines, eng, cues(drama), name), {}
    return _start("emotion", drama_id, engine_name, model, gemini_free_tier,
                  workspace_review_job_service.run_emotion_job, make_args, bulk=bulk,
                  bulk_kwargs=lambda drama: {"use_audio_cues": cues(drama)})


def start_translation_notes(drama_id: int, engine_name: str | None = None, model: str | None = None,
                            gemini_free_tier: bool | None = None, bulk: bool = False) -> dict:
    """Notes for readers, saved to the notes table by permanent line id."""
    return _start("notes", drama_id, engine_name, model, gemini_free_tier,
                  workspace_review_job_service.run_translation_notes_job,
                  lambda d, lines, eng, name: ((lines, eng, name), {}), bulk=bulk)


def start_flag_review(drama_id: int, engine_name: str | None = None, model: str | None = None,
                      gemini_free_tier: bool | None = None, bulk: bool = False) -> dict:
    """LLM 'needs a second look' pass; writes only flag/flag_note by line id."""
    def precheck(lines):
        if not any((ln.en or "").strip() for ln in lines):
            raise UnsupportedOperationError("There are no translated lines to review yet.")
    return _start("flag", drama_id, engine_name, model, gemini_free_tier,
                  workspace_review_job_service.run_flag_job,
                  lambda d, lines, eng, name: ((lines, eng, name), _job_language(d)),
                  precheck=precheck, bulk=bulk, bulk_kwargs=_language_kwargs)


def start_fix_flagged(drama_id: int, engine_name: str | None = None, model: str | None = None,
                      gemini_free_tier: bool | None = None,
                      job_cost_cap_usd: float | None = None, include_genre_notes: bool | None = None,
                      default_female_pronouns: bool | None = None) -> dict:
    """Re-transcribes (when the drama has audio) and re-translates every
    currently flagged line not marked Checked, clearing the flag on lines it changed. Stops at
    the spending cap, keeping what was fixed."""
    # Fixing a flagged line rewrites its zh/en in place.
    ownership_service.require_acting_lines_edit()
    gemini_free_tier = settings_service.resolve_gemini_free_tier(gemini_free_tier)
    if job_cost_cap_usd is not None and job_cost_cap_usd < 0:
        raise InvalidInputError("job_cost_cap_usd can't be negative.")

    def precheck(lines):
        flagged = [ln for ln in lines if ln.flag]
        if not flagged:
            raise UnsupportedOperationError("No lines are flagged.")
        unchecked, _ = fixflag_translate.split_checked(flagged)
        if not unchecked:
            raise UnsupportedOperationError(
                "Every flagged line is Checked, so it stays as it is. Untick Checked on the ones to redo.")
        if not fixflag_translate.split_timing_flags(unchecked)[0]:
            raise UnsupportedOperationError(
                "Only timing flags are set, and rewording can't fix those. "
                "Use the timing tools instead.")

    def make_args(drama, lines, eng, name):
        cap = None
        if translate_run_service.engine_cap_applies(
                name, gemini_free_tier, getattr(eng, "model", None)):
            monthly = translate_run_service.month_cap_usd()
            cap, refusal = pricing.resolve_cost_cap(
                job_cost_cap_usd, monthly, db.get_month_spend() if monthly else 0.0)
            if refusal:
                raise UnsupportedOperationError(refusal)
        audio = drama.get("audio_filename")
        audio_path = plain_file_in(db.drama_dir(drama["id"]), audio)
        args = (lines, audio_path, transcribe_options_service.stored_whisper_size(drama),
                settings_service.get("use_gpu"), drama.get("source_language") or "zh", eng, name)
        locale, style_note = profile_service.locale_and_note(
            drama, str(settings_service.get("default_locale")),
            str(settings_service.get("default_style_note") or ""))
        return args, {"cost_cap_usd": cap,
                      "locale": locale,
                      "style_note": style_note,
                      "include_genre_notes": include_genre_notes,
                      "default_female_pronouns": default_female_pronouns,
                      "principal": acting.acting_principal(),
                      "gpu_touching": bool(audio_path)}
    started = _start("fix-flagged", drama_id, engine_name, model, gemini_free_tier,
                     workspace_review_job_service.run_fix_flagged_lines_job, make_args,
                     allow_translation_only=True, precheck=precheck)
    translate_run_service.save_style_toggles(drama_id, include_genre_notes,
                                             default_female_pronouns)
    return started
