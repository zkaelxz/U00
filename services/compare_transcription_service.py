"""
services/compare_transcription_service.py -- "Compare transcription" in Review:
re-transcribe a chosen set of lines with a model / ASR backend other than the
title's saved one, optionally translate the current text and each candidate,
and show both side by side as PROPOSALS.

The job (`comparetx_<drama_id>`) writes nothing to the lines. Proposals live in
its in-process result (not in GET /api/jobs, which only shows counts) and are
read back with get_compare_result. apply_compare writes only `zh` (and `en`
when the owner chose that candidate's English) per line, as a compare-and-set
against what the preview was built from, after a history snapshot.
"""
import difflib
import threading
import unicodedata
from typing import Optional, TypeGuard

import asr_backend
import background_jobs
from jobs import job_launch
import whisper_hallucination
import whisper_models
import db
from en_cleanup import drop_em_dashes
import sensitivity_preset as presets
import source_change
from engine_backends import engine_registry, line_text, pricing, translate_pipeline
from engine_backends import gemini as engine_gemini
from jobs import job_results
from services import (
    asr_options_service,
    compare_hear_worker,
    difficult_audio_service,
    edit_log_service,
    gpu_process_job,
    ownership_service,
    profile_service,
    qwen3_requirements_service,
    retranscribe_line_service,
    retranscribe_worker,
    settings_service,
    timing_settings_service,
    transcribe_options_service,
    transcribe_pipeline,
    transcribe_service,
    translate_run_service,
    translate_service,
    workspace_job_service,
)
from services.export_service import save_flags
from services.transcribe_options_service import ensure_no_active_jobs, require_audio_pipeline
from lib.errors import (
    ConflictError,
    DependencyUnavailableError,
    InvalidInputError,
    MissingKeyError,
    NotFoundError,
    UnsupportedOperationError,
)
from lib import acting

MAX_LINES = 200
DISAGREE_FLAG = "engines_disagree"
# Below this character similarity two hearings of the same window count as
# different. Punctuation and spacing are ignored first, since engines punctuate
# differently; 0.6 leaves room for a swapped name or homophone but flags a
# rewritten sentence.
DISAGREE_BELOW = 0.6
# A shorter text than this says too little to call a disagreement.
_DISAGREE_MIN_CHARS = 2
_MAX_TEXT_CHARS = 2000
_MAX_APPLY_ITEMS = MAX_LINES

SELECTION_KINDS = ("line_ids", "range", "flagged", "speaker", "time")
BACKEND_CHOICES = asr_options_service.ASR_BACKEND_CHOICES
# The Qwen3 backends that find speech themselves instead of hearing Whisper's segments.
_VAD_BACKENDS = compare_hear_worker.VAD_BACKENDS
_BACKEND_LABELS = {
    "whisper": "Whisper", "qwen3_asr": "Qwen3 ASR",
    "qwen3_asr_vad": "Qwen3 ASR with speech detection",
    "qwen3_asr_long": "Qwen3 ASR on long windows",
    "anime_whisper": "anime-whisper (Japanese, experimental, non-commercial)",
}


def compare_job_id(drama_id: int) -> str:
    return f"comparetx_{drama_id}"


def _drama_or_404(drama_id: int) -> dict:
    drama = ownership_service.require_drama(drama_id)
    return drama


def _backend_problem(choice: str, language: str):
    """Why this backend can't run here, or None. Same checks a full
    transcribe run makes, as a reason instead of an error."""
    problem = asr_options_service.asr_backend_language_problem(choice, language)
    if problem:
        return problem
    try:
        if choice == "qwen3_asr":
            qwen3_requirements_service.require_qwen3_packages("Qwen3-ASR")
        elif choice == "anime_whisper":
            transcribe_options_service._require_vad_packages()
            problem = transcribe_options_service.anime_whisper_package_problem()
            if problem:
                return problem
        elif choice in _VAD_BACKENDS:
            qwen3_requirements_service.require_vad_backend_packages(choice, language)
            transcribe_options_service._require_vad_packages()
    except (DependencyUnavailableError, InvalidInputError) as exc:
        return str(exc)
    # Whisper hears the audio first on every other backend too.
    if (choice in ("whisper", "qwen3_asr")
            and not transcribe_service.diagnostics.check_dependency("faster_whisper")):
        return transcribe_pipeline.MISSING_TRANSCRIPTION_MESSAGE
    if ((choice == "qwen3_asr" or choice in _VAD_BACKENDS and choice != "anime_whisper")
            and language not in asr_backend.LANGUAGE_NAMES):
        return "Qwen3-ASR doesn't cover this title's language."
    return None


def get_options(drama_id: int) -> dict:
    """What the Compare panel offers: the title's saved model/backend/alignment
    as defaults, the Whisper sizes the picker offers, each backend with whether it can run
    (reason when not), and the line cap. Alignment is shown, not choosable:
    it decides timing, never the heard text, so it can't change a candidate."""
    drama = _drama_or_404(drama_id)
    language = drama.get("source_language") or "zh"
    has_audio = (drama.get("content_mode") or "audio_drama") in ("audio_drama", "streamer_vod") \
        and transcribe_service._drama_audio_path(drama_id, drama) is not None
    saved_size = transcribe_options_service.stored_whisper_size(drama)
    selectable = transcribe_options_service.selectable_whisper_sizes("compare")
    sizes = selectable
    # A saved size the picker hides stays listed, so the select can show what the title uses.
    if saved_size not in sizes:
        sizes = [saved_size, *sizes]
    backends = []
    for choice in BACKEND_CHOICES:
        problem = _backend_problem(choice, language)
        backends.append({"id": choice, "label": _BACKEND_LABELS[choice],
                         "available": problem is None, "reason": problem})
    try:
        qwen3_requirements_service.require_qwen3_packages("The Qwen3 forced aligner", language)
        aligner_reason = None
    except DependencyUnavailableError as exc:
        aligner_reason = exc.message
    return {
        "aligner_reason": aligner_reason,
        "has_audio": has_audio,
        "no_audio_reason": None if has_audio else "This title has no stored audio to re-transcribe.",
        "max_lines": MAX_LINES,
        "saved_whisper_size": saved_size,
        "saved_asr_backend": asr_options_service.stored_asr_backend(drama),
        "saved_alignment_method": drama.get("alignment_method") or "whisper_diff",
        "whisper_sizes": sizes,
        "selectable_whisper_sizes": selectable,
        "downloaded_whisper_sizes": [x for x in sizes if whisper_models.is_whisper_model_cached(x)],
        "source_language": language,
        "whisper_exclusions": whisper_models.whisper_language_exclusions(),
        "backends": backends,
        "translation_engine": drama.get("translation_engine") or settings_service.get("default_engine"),
    }


def _is_line_number(n) -> TypeGuard[int]:
    return isinstance(n, int) and not isinstance(n, bool) and n >= 1


def _is_seconds(n) -> TypeGuard[int | float]:
    return isinstance(n, (int, float)) and not isinstance(n, bool) and n >= 0


def select_lines(drama_id: int, selection: dict) -> list:
    """The Line objects a selection names, in title order, each with a timing
    window. selection: {"kind": one of SELECTION_KINDS, ...}. InvalidInputError
    for a malformed selection, no matching lines, or more than MAX_LINES."""
    if not isinstance(selection, dict) or selection.get("kind") not in SELECTION_KINDS:
        raise InvalidInputError("Choose which lines to compare.")
    kind = selection["kind"]
    lines = db.load_line_objects(drama_id)
    if kind == "line_ids":
        wanted = selection.get("line_ids")
        if not isinstance(wanted, list) or not wanted or not all(
                isinstance(i, int) and not isinstance(i, bool) for i in wanted):
            raise InvalidInputError("line_ids must be a list of line ids.")
        wanted = set(wanted)
        picked = [ln for ln in lines if ln.id in wanted]
    elif kind == "range":
        first, last = selection.get("from_number"), selection.get("to_number")
        if not (_is_line_number(first) and _is_line_number(last)) or first > last:
            raise InvalidInputError("The line range must be 'from #N to #M' with N <= M.")
        picked = [ln for ln in lines if first <= ln.idx + 1 <= last]
    elif kind == "flagged":
        picked = [ln for ln in lines if ln.flag]
    elif kind == "speaker":
        speaker = selection.get("speaker")
        if not isinstance(speaker, str) or not speaker.strip():
            raise InvalidInputError("Choose a speaker.")
        picked = [ln for ln in lines if (ln.speaker or "") == speaker]
    else:
        begin, finish = selection.get("start_seconds"), selection.get("end_seconds")
        if not (_is_seconds(begin) and _is_seconds(finish)) or begin >= finish:
            raise InvalidInputError("The time range needs a start before its end.")
        picked = [ln for ln in lines if float(ln.start) < finish and float(ln.end) > begin]
    picked = [ln for ln in picked if float(ln.end) > float(ln.start)]
    if not picked:
        raise InvalidInputError("No lines with a timing window match that choice.")
    if len(picked) > MAX_LINES:
        raise InvalidInputError(
            f"That is {len(picked)} lines; one compare run is limited to {MAX_LINES}. "
            "Narrow the selection and run it in parts.")
    return picked


def _named_candidate(drama: dict, whisper_size, backend_choice):
    """(whisper_size, backend) falling back to the title's saved ones; refuses
    a size or backend that does not exist, without checking what is installed."""
    size = whisper_size or transcribe_options_service.stored_whisper_size(drama)
    if size not in transcribe_options_service._allowed_whisper_sizes():
        raise InvalidInputError(f"Unknown Whisper model size {size!r}.")
    transcribe_options_service.check_whisper_size_for_language(size, drama.get("source_language") or "zh")
    backend = backend_choice or asr_options_service.stored_asr_backend(drama)
    if backend not in BACKEND_CHOICES:
        raise InvalidInputError(f"Unknown ASR backend {backend!r}.")
    return size, backend


def check_candidate(drama_id: int, whisper_size=None, backend_choice=None) -> None:
    """Refuses a candidate size or backend that does not exist, for a caller
    that checks the model is on disk before start_compare: a made-up size is
    not a model waiting to be downloaded."""
    _named_candidate(_drama_or_404(drama_id), whisper_size, backend_choice)


def _validate_candidate(drama: dict, whisper_size, backend_choice):
    """(whisper_size, backend) falling back to the title's saved ones."""
    size, backend = _named_candidate(drama, whisper_size, backend_choice)
    problem = _backend_problem(backend, drama.get("source_language") or "zh")
    if problem:
        raise DependencyUnavailableError(problem)
    return size, backend


def _translation_setup(drama: dict, engine_name, model, gemini_free_tier, job_cost_cap_usd):
    """(engine, engine_name, cap) the way start_fix_flagged resolves them, with
    the same refusals; the cap is the tighter of the per-job and monthly caps."""
    gemini_free_tier = settings_service.resolve_gemini_free_tier(gemini_free_tier)
    if job_cost_cap_usd is not None and job_cost_cap_usd < 0:
        raise InvalidInputError("job_cost_cap_usd can't be negative.")
    engine_name = engine_name or drama.get("translation_engine") or settings_service.get("default_engine")
    if engine_name not in engine_registry.ENGINES:
        raise InvalidInputError(engine_registry.unknown_engine_message(engine_name))
    if (gemini_free_tier and engine_name == "gemini"
            and model in engine_gemini.GEMINI_FREE_TIER_UNAVAILABLE_MODELS):
        raise UnsupportedOperationError("That model isn't available on Gemini's free tier.")
    api_key = translate_service.resolve_api_key(engine_name)
    if api_key is None:
        raise MissingKeyError(engine_name)
    cap = None
    if translate_run_service.engine_cap_applies(engine_name, gemini_free_tier, model):
        monthly = translate_run_service.month_cap_usd()
        cap, refusal = pricing.resolve_cost_cap(
            job_cost_cap_usd, monthly, db.get_month_spend() if monthly else 0.0)
        if refusal:
            raise UnsupportedOperationError(refusal)
    engine = engine_registry.get_engine(
        engine_name, api_key, model,
        free_tier=engine_name == "gemini" and gemini_free_tier,
        base_url=settings_service.ollama_url()
        if engine_name == "ollama" else None)
    return engine, engine_name, cap


def estimate_compare(drama_id: int, selection: dict, translate: bool = False,
                     retranslate_current: bool = False, engine: str | None = None, model: str | None = None,
                     gemini_free_tier: bool | None = None, job_cost_cap_usd: float | None = None) -> dict:
    """Pre-run summary: how many lines the selection names and, with
    translation on, the advisory cost of translating the current text where
    needed plus one candidate per line (estimated at the current text's
    length). Reads only; builds no engine and spends nothing."""
    drama = _drama_or_404(drama_id)
    picked = select_lines(drama_id, selection)
    out = {"line_count": len(picked), "max_lines": MAX_LINES, "translate": bool(translate),
           "estimated_usd": None, "free": True, "cap_applies": False,
           "effective_cap_usd": None, "monthly_refusal": False, "estimate_above_cap": False,
           "price_unknown": False}
    if not translate:
        return out
    gemini_free_tier = settings_service.resolve_gemini_free_tier(gemini_free_tier)
    engine_name = engine or drama.get("translation_engine") or settings_service.get("default_engine")
    if engine_name not in engine_registry.ENGINES:
        raise InvalidInputError(engine_registry.unknown_engine_message(engine_name))
    free_tier = engine_name == "gemini" and gemini_free_tier
    texts = []
    for ln in picked:
        texts.append(ln.zh or "")
        if retranslate_current or not (ln.en or "").strip():
            texts.append(ln.zh or "")
    stand_in = type("E", (), {"name": engine_name, "model": model, "free_tier": free_tier})()
    out["price_unknown"] = engine_registry.price_unknown(engine_name)
    if not out["price_unknown"]:
        out["estimated_usd"] = float(pricing.estimate_translation_cost(stand_in, texts))
    out["cap_applies"] = translate_run_service.engine_cap_applies(engine_name, gemini_free_tier, model)
    out["free"] = (engine_registry.is_free_engine(engine_name) and not out["cap_applies"]) or free_tier
    if out["cap_applies"]:
        monthly = translate_run_service.month_cap_usd()
        cap, refusal = pricing.resolve_cost_cap(
            job_cost_cap_usd, monthly, db.get_month_spend() if monthly else 0.0)
        out["monthly_refusal"] = bool(refusal)
        if not out["price_unknown"]:
            out["effective_cap_usd"] = cap
            out["estimate_above_cap"] = bool(cap is not None and out["estimated_usd"] > cap)
    return out


def start_compare(drama_id: int, selection: dict, whisper_size: str | None = None,
                  asr_backend_choice: str | None = None, translate: bool = False,
                  retranslate_current: bool = False, engine_name: str | None = None,
                  model: str | None = None, gemini_free_tier: bool | None = None,
                  job_cost_cap_usd: float | None = None, initial_prompt: str = "",
                  extra_names: str = "", after_transcription: bool = False) -> dict:
    """Starts the GPU-queued compare job for the selected lines. With
    `after_transcription` (the second hearing the transcription itself asks for)
    the title's own, still-ending transcription job does not block the start, and
    the finished run flags the lines that were heard differently. Returns
    {job_id, drama_id, line_count}; poll GET /api/jobs/{job_id}, then read
    the proposals with get_compare_result. One candidate setting per run.

    NotFoundError for an unknown drama; UnsupportedOperationError with no
    audio pipeline / stored audio, or when the monthly cap is spent;
    InvalidInputError for a bad selection (including over MAX_LINES) or
    setting; DependencyUnavailableError for a backend or engine that isn't
    installed/configured; ConflictError while a compare run is active, or
    while a full transcription, fix-flagged, a re-segment or a narration run
    is running or queued for this drama."""
    drama = _drama_or_404(drama_id)
    require_audio_pipeline(drama_id, drama)
    audio_path = transcribe_service._drama_audio_path(drama_id, drama)
    if audio_path is None:
        raise UnsupportedOperationError("This title has no stored audio to re-transcribe.")
    picked = select_lines(drama_id, selection)
    size, backend = _validate_candidate(drama, whisper_size, asr_backend_choice)
    prompt = transcribe_service._resolve_initial_prompt(drama_id, initial_prompt or "",
                                                        extra_names or "")
    blocking = retranscribe_line_service._RETRANSCRIBE_BLOCKING_PREFIXES
    if after_transcription:
        # Its lines are already saved; the GPU queue starts this when that job lets go of the GPU.
        blocking = tuple(p for p in blocking if p != "transcribe_")
    ensure_no_active_jobs(drama_id, blocking,
                          "Another job is changing this title's lines. Try again when it finishes.")
    job_id = compare_job_id(drama_id)
    if background_jobs.is_running(job_id):
        raise ConflictError("A transcription comparison is already running for this title.")
    translation = None
    if translate:
        engine, name, cap = _translation_setup(drama, engine_name, model, gemini_free_tier,
                                               job_cost_cap_usd)
        locale, style_note = profile_service.locale_and_note(
            drama, str(settings_service.get("default_locale")),
            str(settings_service.get("default_style_note") or ""))
        translation = {"engine": engine, "engine_choice": name, "cost_cap_usd": cap,
                       "retranslate_current": bool(retranslate_current),
                       "locale": locale, "style_note": style_note,
                       "principal": acting.acting_principal()}
    tuning = transcribe_options_service._DEFAULT_TUNING
    started = job_launch.start_job(
        job_id, run_second_hearing_job if after_transcription else run_compare_job, job_id, drama_id, [ln.id for ln in picked], audio_path,
        {"whisper_size": size, "backend": backend, "prompt": prompt,
         "language": drama.get("source_language") or "zh",
         "beam_size": drama.get("beam_size") or tuning["beam_size"],
         "min_silence_ms": drama.get("min_silence_ms") or tuning["min_silence_ms"],
         "vad_threshold": timing_settings_service.vad_threshold_for(drama),
         "sensitivity_preset": presets.normalize(drama.get("sensitivity_preset")),
         "hallucination_silence_sec": transcribe_options_service.stored_hallucination_silence_sec(drama),
         "fast_mode": bool(drama.get("whisper_fast_mode")),
         "repeat_guard": bool(drama.get("whisper_repeat_guard")),
         "blocked_phrases": whisper_hallucination.parse_blocked_phrases(settings_service.get("blocked_phrases")),
         # Judged under the hearing the title's own lines got: a Difficult audio
         # title's lines were heard with the speech detector off.
         "difficult_kwargs": difficult_audio_service.rehear_kwargs(drama),
         "use_gpu": settings_service.get("use_gpu")},
        translation, gpu_touching=True,
        description=f"Comparing transcription of {len(picked)} line(s) (title #{drama_id})",
        line_fields=("flag", "flag_note") if after_transcription else ())
    if not started:
        raise ConflictError("A transcription comparison is already running for this title.")
    return {"job_id": job_id, "drama_id": drama_id, "line_count": len(picked)}


def _line_language(ln, cfg: dict, line_number: int):
    """(language to hear this line in, reason to skip it or None). A line's own
    language wins over the title's so a mixed-language line isn't re-heard in
    the wrong one. Whisper takes any language; the
    VAD+Qwen3 backend hears an out-of-set language (English) by its own
    detection. Plain Qwen3 re-hears Whisper's spans in a fixed language and
    refuses one outside zh/ja/ko, so that line is skipped, not mis-heard."""
    language = ln.lang or cfg["language"]
    if asr_options_service.asr_backend_language_problem(cfg["backend"], language):
        return language, (f"line {line_number}: anime-whisper only hears Japanese "
                          f"({language}), skipped")
    if language in asr_backend.LANGUAGE_NAMES:
        return language, None
    if cfg["backend"] in _VAD_BACKENDS:
        return None, None
    if cfg["backend"] == "qwen3_asr":
        return language, (f"line {line_number}: Qwen3-ASR doesn't cover this line's "
                          f"language ({language}), skipped")
    return language, None


def run_compare_job(job_id, drama_id, line_ids, audio_path, cfg, translation):
    """Job body. Per selected line: cut its window, hear it with the candidate
    settings, optionally translate (current text where needed, and the
    candidate). Cancel and the cost cap end the run cleanly, keeping the
    proposals made so far. Result: {proposals, line_count, candidate_count,
    errors, cap_reached, partial, ...}; GET /api/jobs shows only the counts."""
    wanted = set(line_ids)
    lines = [ln for ln in db.load_line_objects(drama_id) if ln.id in wanted]
    proposals, errors = [], []
    gpu_fallback = []
    spent, cap_reached, cancelled, timed_out = 0.0, None, False, False
    engine = translation["engine"] if translation else None
    context, character_names = (_translation_context(drama_id, cfg, translation)
                                if translation else (None, None))
    windows = []
    for ln in lines:
        language, skip_reason = _line_language(ln, cfg, ln.idx + 1)
        if not skip_reason:
            windows.append((ln.id, ln.idx + 1, float(ln.start), float(ln.end), language))
    heard_by_id, failed_reason, detail = {}, None, None
    if windows:
        heard_by_id, heard, cancelled, timed_out = _hear(job_id, audio_path, windows, cfg, errors)
        failed_reason = heard.get("failed_reason")
        detail = job_results.scrub_text(heard.get("detail") or "") or None
        if heard.get("gpu_fallback"):
            gpu_fallback.append(heard["gpu_fallback"])
    try:
        for n, ln in enumerate(lines):
            # Already cancelled while hearing: the lines heard still become
            # proposals, so the flag is not re-read here.
            if not cancelled and background_jobs.is_cancel_requested(job_id):
                cancelled = True
                break
            background_jobs.update_progress(
                job_id, n / max(len(lines), 1), f"Line {n + 1} of {len(lines)}")
            language, skip_reason = _line_language(ln, cfg, ln.idx + 1)
            if skip_reason:
                errors.append(skip_reason)
                continue
            entry = heard_by_id.get(ln.id)
            if entry is None:
                break
            if entry.get("error"):
                errors.append(job_results.scrub_text(entry["error"]))
                continue
            heard = entry["text"]
            if not heard:
                errors.append(f"line {ln.idx + 1}: nothing was heard")
                continue
            proposal = _proposal(ln, heard)
            proposals.append(proposal)
            if translation and not (cancelled or timed_out):
                if cap_reached is None and translation["cost_cap_usd"] is not None \
                        and spent >= translation["cost_cap_usd"]:
                    cap_reached = spent
                if cap_reached is None:
                    spent += _translate_into(proposal, ln, engine, context, character_names,
                                             translation, drama_id, cfg["language"], errors)
    finally:
        whisper_models.release_gpu_models()
    result = {"proposals": proposals, "line_count": len(lines), "candidate_count": len(proposals),
              "errors": errors[:20], "cap_reached": cap_reached,
              "asr_backend": cfg["backend"],
              # The VAD backends never load Whisper, so a size would mislabel the run.
              "whisper_size": None if cfg["backend"] in _VAD_BACKENDS else cfg["whisper_size"],
              "translated": bool(translation),
              "partial": bool(cancelled or timed_out or cap_reached)}
    if gpu_fallback:
        result["gpu_fallback"] = gpu_fallback[0]
        result["device_notice"] = whisper_models.gpu_fallback_notice(
            "Comparing transcription", gpu_fallback[0])
    if failed_reason and not proposals:
        result = {"failed_reason": failed_reason, "detail": detail}
    elif failed_reason:
        result["errors"] = [detail] + result["errors"]
    if cancelled and not proposals:
        result = {"failed_reason": "cancelled"}
    background_jobs.set_result(job_id, result)
    return result


def run_second_hearing_job(job_id, drama_id, line_ids, audio_path, cfg, translation):
    """A compare run that also flags what the other engine heard differently. Flags only:
    two engines' text is never merged."""
    result = run_compare_job(job_id, drama_id, line_ids, audio_path, cfg, translation)
    if isinstance(result.get("proposals"), list):
        _flag_from_result(drama_id, result)


def _translation_context(drama_id, cfg, translation) -> tuple:
    """(translation context, speaker names) for translating the candidates."""
    drama = db.get_drama(drama_id) or {}
    all_lines = db.load_line_objects(drama_id)
    glossary_terms, style_guidelines, character_names = \
        workspace_job_service.build_run_style_context(
            drama_id, drama, all_lines, profile_service.style_preset(drama), with_emotions=False,
            principal=translation.get("principal"))
    context = translate_pipeline.build_translation_context(
        translation["engine"], drama, style_note=translation["style_note"],
        locale=translation["locale"], glossary_terms=glossary_terms,
        style_guidelines=style_guidelines)
    context["source_language"] = cfg["language"]
    return context, character_names


def _hear(job_id, audio_path, windows, cfg, errors) -> tuple:
    """Hears every window with the candidate settings. Returns ({line id: entry}, the child's
    summary, cancelled, timed out)."""
    # The GPU work runs in its own process so Cancel kills it instead of
    # waiting for a model call; translation needs this process.
    entries = []
    cancelled = timed_out = False
    try:
        heard, crash = gpu_process_job.run_with_cpu_retry(
            job_id, compare_hear_worker.hear_lines_worker, windows,
            lambda wins, use_gpu: (audio_path, wins, {**cfg, "use_gpu": use_gpu}),
            lambda wins: retranscribe_worker.retranscribe_timeout_s(
                sum(w[3] - w[2] for w in wins), len(wins)),
            use_gpu=bool(cfg.get("use_gpu")), entry_key="line_id", on_item=entries.append)
        if crash and not heard.get("gpu_fallback"):
            heard = {**heard, "gpu_fallback": crash}
    except background_jobs.JobCancelled:
        cancelled = True
        heard = {}
    except gpu_process_job.ChildFailed as exc:
        # What was heard before the child ended stays usable.
        if not entries:
            raise
        errors.append(str(exc))
        timed_out = True
        heard = {}
    return {entry["line_id"]: entry for entry in entries}, heard, cancelled, timed_out


def _proposal(ln, heard: str) -> dict:
    return {"line_id": ln.id, "number": ln.idx + 1, "start": float(ln.start),
            "end": float(ln.end), "base_zh": ln.zh or "", "base_en": ln.en or "",
            "candidate_zh": heard[:_MAX_TEXT_CHARS], "current_en": ln.en or "",
            "candidate_en": "", "translated": False}


def _cancel_check(job_id):
    """Also used by retime_service's aligner call."""
    if background_jobs.is_cancel_requested(job_id):
        raise background_jobs.JobCancelled(job_id)


def _log_spend(drama_id, engine, engine_name) -> float:
    """Logs the last request, a failed one included (it may have been billed); returns its cost."""
    usage = getattr(engine, "last_usage", None) or {}
    inp, out, cache_read, cache_write = (usage.get(k, 0) or 0 for k in (
        "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"))
    cost = pricing.estimate_cost_for_engine(engine, inp, out, cache_read, cache_write)
    db.log_usage(drama_id, engine_name, getattr(engine, "model", engine_name), "compare_transcription",
                 inp, out, cost, cache_read_tokens=cache_read)
    return cost


def _translate_into(proposal, ln, engine, context, character_names, translation, drama_id,
                    language, errors) -> float:
    """Translates the candidate (and the current text when it has no English
    or the owner asked) in one call; fills proposal's English fields. Returns
    the logged cost. A failure is recorded (redacted) and leaves them empty."""
    if line_text.is_english_line(ln):
        proposal["candidate_en"] = proposal["candidate_zh"]
        proposal["translated"] = True
        return 0.0
    current_needed = bool((ln.zh or "").strip()) and (
        translation["retranslate_current"] or not (ln.en or "").strip())
    texts = ([ln.zh] if current_needed else []) + [proposal["candidate_zh"]]
    try:
        out = engine.translate_batch(texts, {
            **context, "speaker_labels": [character_names.get(ln.speaker)] * len(texts),
            "line_languages": line_text.tagged_line_languages([ln] * len(texts), language)})
    except Exception as exc:
        errors.append(job_results.scrub_text(f"line {ln.idx + 1} translation: {exc}"))
        return _log_spend(drama_id, engine, translation["engine_choice"])
    cost = _log_spend(drama_id, engine, translation["engine_choice"])
    if len(out) != len(texts):
        errors.append(f"line {ln.idx + 1} translation: the engine returned the wrong number of lines")
        return cost
    if current_needed:
        proposal["current_en"] = drop_em_dashes((out[0] or "").strip(), ln.zh)[:_MAX_TEXT_CHARS]
    proposal["candidate_en"] = drop_em_dashes((out[-1] or "").strip(), proposal["candidate_zh"])[:_MAX_TEXT_CHARS]
    proposal["translated"] = True
    return cost


def _finished_job(drama_id: int) -> dict:
    _drama_or_404(drama_id)
    job = background_jobs.get_status(compare_job_id(drama_id)) or {}
    result = job.get("result") if job.get("status") == "done" else None
    if not isinstance(result, dict) or not isinstance(result.get("proposals"), list):
        raise NotFoundError("No finished transcription comparison for this title.")
    return job


def get_compare_result_or_none(drama_id: int) -> Optional[dict]:
    """get_compare_result, or None when the title has no finished comparison: opening Review asks
    every time, and "nothing yet" is an ordinary answer, not an error for the console."""
    _drama_or_404(drama_id)
    try:
        return get_compare_result(drama_id)
    except NotFoundError:
        return None


def get_compare_result(drama_id: int) -> dict:
    """The finished run's proposals not yet applied, raw (the same line text
    lines.read returns). NotFoundError when there is none (not run, running, failed, or
    the API restarted since)."""
    job = _finished_job(drama_id)
    result = job["result"]
    with _apply_lock:
        applied = _applied_ids_locked(drama_id, job.get("finished_at"))
        proposals = [p for p in result["proposals"] if p.get("line_id") not in applied]
    return {"job_id": compare_job_id(drama_id),
            "proposals": proposals, "line_count": result.get("line_count", 0),
            "asr_backend": result.get("asr_backend"), "whisper_size": result.get("whisper_size"),
            "translated": bool(result.get("translated")), "partial": bool(result.get("partial")),
            "cap_reached": result.get("cap_reached") is not None,
            "errors": [job_results.scrub_text(str(e)) for e in result.get("errors") or []]}


# Serialises applies so two at once can't both decide a fresh snapshot is needed.
_apply_lock = threading.Lock()
# drama_id -> (run finished_at, history id) of the snapshot that run's first
# apply took. The per-row "Use this" sends one item per apply, and the DB keeps
# only the last 20 snapshots, so a snapshot per click would evict every older
# undo point.
_run_snapshots = {}
# drama_id -> (run finished_at, {line id}) of the proposals that run already
# wrote. The stored job result keeps them, so without this a reload would offer
# them again against the line text they replaced.
_run_applied = {}


def _applied_ids_locked(drama_id: int, run_token) -> set:
    taken = _run_applied.get(drama_id)
    return taken[1] if taken and taken[0] == run_token else set()


def _still_matches(ln, expected: dict) -> bool:
    """Python mirror of db.update_lines_fields_if_many's compare-and-set."""
    if ln is None:
        return False
    for col, val in expected.items():
        if col in ("start", "end"):
            if abs(float(getattr(ln, col)) - float(val)) >= 1e-6:
                return False
        elif (getattr(ln, col) or "") != val:
            return False
    return True


def _snapshot_once_per_run(drama_id: int, run_token, lines,
                           label: str = "before compare-transcription apply"):
    """Takes the 'before' snapshot, unless this run already took one and no
    other snapshot has been taken since (undo to it still restores the state
    before this run's first apply)."""
    taken = _run_snapshots.get(drama_id)
    if taken and taken[0] == run_token:
        latest = db.list_line_history(drama_id)
        if latest and latest[0]["id"] == taken[1]:
            return
    history_id = db.save_line_history_snapshot(drama_id, lines, label)
    _run_snapshots[drama_id] = (run_token, history_id)


def apply_compare(drama_id: int, job_id, items) -> dict:
    """Writes the chosen proposals. Each item is {line_id, expected_base_zh,
    expected_candidate_zh, use_english, expected_candidate_en}: it must equal
    what this run proposed, and the line must still hold its zh, en, start and
    end from when the run read it (one compare-and-set per line inside one
    transaction), so a line edited since is skipped and reported, never
    overwritten. Writes `zh`, plus `en` only for use_english items whose
    proposal has an English (which clears a `source_changed` flag); without
    it a translated line keeps its English and is flagged `source_changed`. A history snapshot ('before compare-transcription
    apply') is taken first when at least one item still matches, unless this
    run's earlier apply already took the latest snapshot. Returns {applied:
    [line_id], skipped: [line_id]}.

    InvalidInputError for malformed items or another drama's job id;
    NotFoundError with no finished run; ConflictError when an item isn't a
    proposal of this run (nothing written)."""
    if not isinstance(job_id, str) or job_id != compare_job_id(drama_id):
        raise InvalidInputError("job_id is not this title's transcription comparison.")
    if not isinstance(items, list) or not items or len(items) > _MAX_APPLY_ITEMS:
        raise InvalidInputError(f"Choose between 1 and {_MAX_APPLY_ITEMS} lines to use.")
    job = _finished_job(drama_id)
    result = job["result"]
    by_id = {p["line_id"]: p for p in result["proposals"]}
    writes, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or item.get("line_id") in seen:
            raise InvalidInputError("Each line can be applied once.")
        seen.add(item.get("line_id"))
        p = by_id.get(item.get("line_id"))
        if (p is None or item.get("expected_base_zh") != p["base_zh"]
                or item.get("expected_candidate_zh") != p["candidate_zh"]):
            raise ConflictError("These aren't the proposals you were shown. Compare again.")
        values = {"zh": p["candidate_zh"]}
        expected = {"zh": p["base_zh"], "start": p["start"], "end": p["end"]}
        if item.get("use_english"):
            if not p.get("candidate_en") or item.get("expected_candidate_en") != p["candidate_en"]:
                raise ConflictError("These aren't the proposals you were shown. Compare again.")
            values["en"] = p["candidate_en"]
        else:
            values.update(source_change.flag_values(p["base_zh"], p["candidate_zh"], p["base_en"]))
        # Always checked: the kept English and the flag were decided from it.
        expected["en"] = p["base_en"]
        writes.append((p["line_id"], values, expected))
    with _apply_lock:
        lines = db.load_line_objects(drama_id)
        current = {ln.id: ln for ln in lines}
        for lid, values, expected in writes:
            ln = current.get(lid)
            if "en" in values and ln is not None and _still_matches(ln, expected) \
                    and ln.flag == source_change.SOURCE_CHANGED_FLAG:
                values.update(flag=None, flag_note="")
                expected["flag"] = ln.flag
        if not any(_still_matches(current.get(lid), expected) for lid, _v, expected in writes):
            return {"applied": [], "skipped": [lid for lid, _v, _e in writes]}
        _snapshot_once_per_run(drama_id, job.get("finished_at"), lines)
        skipped = db.update_lines_fields_if_many(drama_id, writes)
        applied = [lid for lid, _v, _e in writes if lid not in set(skipped)]
        run_token = job.get("finished_at")
        _run_applied[drama_id] = (run_token, _applied_ids_locked(drama_id, run_token) | set(applied))
    new_zh = {lid: values["zh"] for lid, values, _e in writes}
    edit_log_service.record_source_edits(
        drama_id, [(current[lid], new_zh[lid]) for lid in applied], edit_log_service.COMPARE)
    return {"applied": applied, "skipped": list(skipped)}


def _core(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text or "").casefold() if c.isalnum())


def agreement(a: str, b: str) -> float | None:
    """Character similarity 0..1 of two hearings of one window, or None when
    either has too little text to compare."""
    a, b = _core(a), _core(b)
    if len(a) < _DISAGREE_MIN_CHARS or len(b) < _DISAGREE_MIN_CHARS:
        return None
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _disagreement_note(p: dict, score: float, backend: str) -> str:
    candidate = _BACKEND_LABELS.get(backend, backend)
    return (f"Heard differently ({round(score * 100)}% alike). Saved: {p['base_zh'][:60]} / "
            f"{candidate}: {p['candidate_zh'][:60]}")


def flag_disagreements(drama_id: int, job_id) -> dict:
    """Flags lines where the finished compare run heard something different
    from the saved text, so Review can start with them. Each proposal is the
    other engine's hearing of that line's own window, so no time matching is
    needed even though Qwen3 merges lines when run over a whole title.

    Writes flag/flag_note only (compare-and-set on zh, start and end): a line
    edited since the run, or already carrying another flag, is left alone. A
    line this check flagged earlier and that now agrees loses its flag.
    Returns {compared_count, flagged_count, cleared_count}.

    InvalidInputError for another drama's job id; NotFoundError with no
    finished run."""
    if not isinstance(job_id, str) or job_id != compare_job_id(drama_id):
        raise InvalidInputError("job_id is not this title's transcription comparison.")
    return _flag_from_result(drama_id, _finished_job(drama_id)["result"])


def _flag_from_result(drama_id: int, result: dict) -> dict:
    backend = result.get("asr_backend") or ""
    by_id = {p["line_id"]: p for p in result["proposals"]}
    with _apply_lock:
        lines = db.load_line_objects(drama_id)
        compared, flagged, cleared = 0, [], []
        for ln in lines:
            p = by_id.get(ln.id)
            # Text changed since the run: the comparison no longer describes it.
            if p is None or (ln.zh or "") != p["base_zh"]:
                continue
            score = agreement(p["base_zh"], p["candidate_zh"])
            if score is None:
                continue
            compared += 1
            if score < DISAGREE_BELOW:
                if not ln.flag:
                    ln.flag, ln.flag_note = DISAGREE_FLAG, _disagreement_note(p, score, backend)
                    flagged.append(ln.id)
            elif ln.flag == DISAGREE_FLAG:
                ln.flag, ln.flag_note = None, ""
                cleared.append(ln.id)
        kept = save_flags(drama_id, lines, ("zh", "start", "end")) if flagged or cleared else set()
    return {"compared_count": compared,
            "flagged_count": sum(1 for i in flagged if i not in kept),
            "cleared_count": sum(1 for i in cleared if i not in kept)}
