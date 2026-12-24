"""
api/routers/transcribe_routes.py -- Transcript-stage endpoints for one
drama.

One config read/write and one job-starting action -- see
services/transcribe_service.py's own docstring for the job-does-everything
scope decision and the deliberately-out-of-scope list (audio upload;
hardsub_ocr was added later). Job status/cancel for the transcribe
run is not duplicated here: poll it through the existing
GET /api/jobs/{job_id}.

Auto-tune (start, status with the candidate scores,
apply a measured candidate), whose results are only readable here.

Re-transcribing one line: a GPU-queued job that
proposes new source text (poll GET /api/jobs/{job_id} for status), a read of
the proposal (the line text is only readable here, not in the job record),
and an apply route that writes it only if the line is unchanged since the
job started.
"""

from typing import Annotated, Optional

from fastapi import APIRouter, Path, Query, Request
from api.auth import (holds, is_at_pc, is_local_request, require_engines_allowed, require_paid_engines,
                      require_permission)
from api.schemas import (AsrAdvice, AsrAdviceRequest, AutotuneApplyRequest, AutotuneRunRequest, AutotuneRunResult,
                         AutotuneStatus, ClaudeReadEstimate, CompareApplyRequest, CompareApplyResult, CompareFlagRequest, CompareFlagResult,
                         CompareEstimate, CompareEstimateRequest, CompareOptions,
                         CompareResult, CompareRunRequest, CompareRunResult, GapAddLinesRequest, GapAddLinesResult, TalkOverAddResult, RetimeApplyRequest, RetimeApplyResult,
                         RetimeResult, RetimeRunRequest, RetranscribeApplyRequest,
                         RetranscribeApplyResult, RetranscribeLineRequest,
                         RetranscribeLineResult, RetranscribeResult, SpeechCoverageRunRequest,
                         RetranscribeManyApplyRequest, RetranscribeManyApplyResult,
                         RetranscribeManyRequest, RetranscribeManyResult, RetranscribeManyStarted,
                         SpeechCoverageRunResult, SpeechCoverageStatus, TranscribeConfig, TranscribeConfigUpdate,
                         TranscribeGaps, TranscribeRunRequest, TranscribeRunResult, error_responses)
from services import (autotune_service, transcribe_options_service, compare_transcription_service, model_readiness_service,
                      retime_service, retranscribe_many_service, speech_coverage_service,
                      settings_service, speaker_overlap_service, transcribe_gap_service, transcribe_service,
                      retranscribe_line_service)
from lib.errors import ForbiddenError

router = APIRouter(prefix="/api/transcribe", tags=["transcribe"])


def _for_caller(request: Request, drama_id: int, config: dict) -> dict:
    """The config as this caller may see it: the automatic prompt's novel or caption excerpt is
    title text, so a caller without lines.read gets the prompt's names only."""
    if holds(request, "lines.read"):
        return config
    return {**config, "auto_initial_prompt": transcribe_service.auto_prompt_without_excerpt(drama_id)}


@router.get("/dramas/{drama_id}/config", dependencies=[require_permission("library.read")], response_model=TranscribeConfig,
            summary="Read-only Transcript-stage config for one drama",
            responses=error_responses(404))
def get_transcribe_config(request: Request, drama_id: int = Path(ge=1)):
    with settings_service.read_once():
        return _for_caller(request, drama_id, transcribe_service.get_transcribe_config(drama_id))


@router.post("/dramas/{drama_id}/config", dependencies=[require_permission("lines.edit")], response_model=TranscribeConfig,
            summary="Update Transcript-stage tuning knobs for one drama (partial update)",
            responses=error_responses(404, 422))
def post_transcribe_config(payload: TranscribeConfigUpdate, request: Request,
                           drama_id: int = Path(ge=1)):
    if payload.use_groq:
        require_paid_engines(request)   # Groq cloud on the owner's key
    # Only the switch to it: the form re-sends the stored value with every save.
    if (payload.hardsub_ocr_backend == "claude"
            and transcribe_service.get_transcribe_config(drama_id).get("hardsub_ocr_backend") != "claude"):
        require_paid_engines(request)
    return _for_caller(request, drama_id,
                       transcribe_service.update_transcribe_config(drama_id, **payload.model_dump()))


@router.get("/dramas/{drama_id}/claude-read-estimate", dependencies=[require_permission("jobs.start")],
            response_model=ClaudeReadEstimate,
            summary="The most reading this title's captions with Claude would cost",
            responses=error_responses(400, 404, 409, 422, 503))
def get_claude_read_estimate(request: Request, drama_id: int = Path(ge=1)):
    require_paid_engines(request)
    return transcribe_service.claude_read_estimate(drama_id)


@router.get("/asr-advice", dependencies=[require_permission("library.read")], response_model=AsrAdvice,
             summary="Which models and settings not to combine, for the choices sent")
def get_asr_advice(payload: Annotated[AsrAdviceRequest, Query()]):
    return {"notes": transcribe_options_service.asr_advice_for_form(
        payload.language, payload.media_type, payload.asr_backend, payload.whisper_size,
        {"separate_vocals_first": payload.separate_vocals_first, "whisper_fast_mode": payload.whisper_fast_mode,
         "use_groq": payload.use_groq, "has_transcript": payload.has_transcript,
         "alignment_method": payload.alignment_method},
        payload.use_gpu, payload.check_environment)}


def check_run_allowed(request: Request, drama_id: int, payload: TranscribeRunRequest) -> None:
    """The caller-dependent checks for a transcribe run, shared with the
    upload that starts one (POST /api/media/dramas/{id}/upload-and-transcribe)."""
    config = transcribe_service.get_transcribe_config(drama_id)
    if config.get("use_groq") or (config.get("transcript_mode") == "hardsub_ocr"
                                  and config.get("hardsub_ocr_backend") == "claude"):
        require_paid_engines(request)   # the stored config sends audio to Groq, or frames to Claude
    if payload.tesseract_cmd and not is_local_request(request):
        # The server executes this path: only the PC may pick it. Remote runs
        # use the Tesseract path saved in Settings.
        raise ForbiddenError("A Tesseract path can only be set at the PC; leave it empty "
                             "to use the one saved in Settings.")
    model_readiness_service.require_ready(
        is_at_pc(request), model_readiness_service.for_transcribe, drama_id,
        run_diarize=payload.run_diarize,
        # Auto language runs on large-v3 whatever the language turns out to be, so that is the model to have ready.
        **({"overrides": {"whisper_size": "large-v3", "asr_backend_choice": "whisper"}} if payload.detect_language
           else {"source_language": payload.source_language}))


@router.post("/dramas/{drama_id}/run", dependencies=[require_permission("jobs.start")], response_model=TranscribeRunResult,
            summary="Start the background transcribe-and-apply job for one drama",
            responses=error_responses(400, 404, 409, 422, 503))
def post_start_transcribe(payload: TranscribeRunRequest, request: Request,
                          drama_id: int = Path(ge=1)):
    check_run_allowed(request, drama_id, payload)
    return transcribe_service.start_transcribe_run(
        drama_id, source_language=payload.source_language, chinese_script=payload.chinese_script,
        transcript_text=payload.transcript_text, run_diarize=payload.run_diarize,
        expected_speakers=payload.expected_speakers,
        min_speakers=payload.min_speakers, max_speakers=payload.max_speakers,
        initial_prompt=payload.initial_prompt, tesseract_cmd=payload.tesseract_cmd,
        extra_names=payload.extra_names, detect_language=payload.detect_language,
        start_at_seconds=payload.start_at_seconds)


# --- Speech coverage: speech the lines don't cover (read-only, CPU) ----------

@router.post("/dramas/{drama_id}/speech-coverage", dependencies=[require_permission("jobs.start")],
             response_model=SpeechCoverageRunResult,
             summary="Start the speech coverage check: speech in the audio that has no subtitle line",
             responses=error_responses(400, 404, 409, 422))
def post_start_speech_coverage(payload: SpeechCoverageRunRequest, drama_id: int = Path(ge=1)):
    return speech_coverage_service.start_speech_coverage(
        drama_id, min_gap_seconds=payload.min_gap_seconds)


@router.get("/dramas/{drama_id}/speech-coverage", dependencies=[require_permission("library.read", "lines.read")],
            response_model=SpeechCoverageStatus,
            summary="Status and (when done) the gaps of this title's speech coverage check",
            responses=error_responses(404))
def get_speech_coverage(drama_id: int = Path(ge=1)):
    return speech_coverage_service.get_speech_coverage(drama_id)


# --- Auto-tune speech-splitting sensitivity -----------------
# Local ASR only (autotune_service.PAID_ENGINE_FUNCTIONS is empty), so no
# engine gate. Results live in this process's job memory: the GET reads them
# back and the apply only accepts a value that run measured.

@router.post("/dramas/{drama_id}/autotune", dependencies=[require_permission("jobs.start")], response_model=AutotuneRunResult,
             summary="Start auto-tuning speech-splitting sensitivity (min_silence_ms) for one drama",
             responses=error_responses(400, 404, 409, 422))
def post_start_autotune(payload: AutotuneRunRequest, request: Request, drama_id: int = Path(ge=1)):
    model_readiness_service.require_ready(
        is_at_pc(request), model_readiness_service.for_title_whisper, drama_id)
    return autotune_service.start_autotune_run(
        drama_id, candidates=payload.candidates, initial_prompt=payload.initial_prompt,
        extra_names=payload.extra_names)


@router.get("/dramas/{drama_id}/autotune", dependencies=[require_permission("library.read")], response_model=AutotuneStatus,
            summary="Status and (when done) per-candidate scores of this drama's auto-tune run",
            responses=error_responses(404))
def get_autotune(drama_id: int = Path(ge=1)):
    s = autotune_service.get_autotune_status(drama_id)
    result = s.get("result") or {}
    return {"job_id": s["job_id"], "status": s["status"], "progress": s.get("progress"),
            "message": s.get("message") or "", "results": result.get("results"),
            "best_candidate_ms": result.get("best_candidate_ms"),
            "scored_by": result.get("scored_by") or "long_lines",
            "reference_lines": result.get("reference_lines") or 0,
            "reference_minimum": result.get("reference_minimum") or 0,
            "device_notice": result.get("device_notice")}


@router.post("/dramas/{drama_id}/autotune/apply", dependencies=[require_permission("lines.edit")], response_model=TranscribeConfig,
             summary="Store a measured auto-tune candidate as this drama's min_silence_ms",
             responses=error_responses(400, 404, 422))
def post_apply_autotune(payload: AutotuneApplyRequest, request: Request, drama_id: int = Path(ge=1)):
    return _for_caller(request, drama_id,
                       autotune_service.apply_autotune_candidate(drama_id, payload.candidate_ms))


# --- Re-transcribe one line ----------------------------
# Local Whisper only (no Groq, no LLM), so no engine gate.

@router.post("/dramas/{drama_id}/lines/{line_id}/retranscribe",
             dependencies=[require_permission("jobs.start")], response_model=RetranscribeLineResult,
             summary="Re-transcribe one line's audio window and propose new source text (job)",
             responses=error_responses(400, 404, 409, 422))
def post_retranscribe_line(request: Request, payload: Optional[RetranscribeLineRequest] = None,
                           drama_id: int = Path(ge=1), line_id: int = Path(ge=1)):
    model_readiness_service.require_ready(
        is_at_pc(request), model_readiness_service.for_title_whisper, drama_id)
    payload = payload or RetranscribeLineRequest()
    return retranscribe_line_service.start_retranscribe_line(
        drama_id, line_id, initial_prompt=payload.initial_prompt,
        extra_names=payload.extra_names)


@router.post("/dramas/{drama_id}/lines/{line_id}/retranscribe/apply",
             dependencies=[require_permission("lines.edit", "lines.read")], response_model=RetranscribeApplyResult,
             summary="Use a finished re-transcription's text for this line (compare-and-set)",
             responses=error_responses(404, 409, 422))
def post_apply_retranscribe_line(payload: RetranscribeApplyRequest, drama_id: int = Path(ge=1),
                                 line_id: int = Path(ge=1)):
    return retranscribe_line_service.apply_retranscribe_line(
        drama_id, line_id, payload.job_id, payload.expected_zh, payload.expected_proposed)


@router.get("/dramas/{drama_id}/lines/{line_id}/retranscribe",
            dependencies=[require_permission("lines.read")], response_model=RetranscribeResult,
            summary="The finished re-transcription's proposal for this line (raw line text)",
            responses=error_responses(404))
def get_retranscribe_line(drama_id: int = Path(ge=1), line_id: int = Path(ge=1)):
    return retranscribe_line_service.get_retranscribe_result(drama_id, line_id)


_COMPARE_ERRORS = error_responses(400, 404, 409, 422, 503)

# --- Re-transcribe selected lines (Review): one process job, proposals read back here --
# Local Whisper only, like the one-line job; the job shares its id, so the two exclude each other.

@router.post("/dramas/{drama_id}/retranscribe-lines",
             dependencies=[require_permission("jobs.start")], response_model=RetranscribeManyStarted,
             summary="Re-transcribe the ticked lines' audio windows in one job and propose new source text",
             responses=_COMPARE_ERRORS)
def post_retranscribe_lines(payload: RetranscribeManyRequest, request: Request,
                            drama_id: int = Path(ge=1)):
    if payload.engine == "second":
        model_readiness_service.require_ready(is_at_pc(request), model_readiness_service.for_second_engine)
    elif payload.whisper_size:
        model_readiness_service.require_ready(
            is_at_pc(request), model_readiness_service.for_whisper_size, payload.whisper_size)
    else:
        model_readiness_service.require_ready(
            is_at_pc(request), model_readiness_service.for_title_whisper, drama_id)
    return retranscribe_many_service.start_retranscribe_many(
        drama_id, payload.line_ids, initial_prompt=payload.initial_prompt,
        extra_names=payload.extra_names, whisper_size=payload.whisper_size, language=payload.language,
        engine=payload.engine)


@router.get("/dramas/{drama_id}/retranscribe-lines",
            dependencies=[require_permission("lines.read")], response_model=RetranscribeManyResult,
            summary="The finished many-line re-transcription's proposals (raw line text)",
            responses=error_responses(404))
def get_retranscribe_lines(drama_id: int = Path(ge=1)):
    return retranscribe_many_service.get_retranscribe_many_result(drama_id)


@router.post("/dramas/{drama_id}/retranscribe-lines/apply",
             dependencies=[require_permission("lines.edit")], response_model=RetranscribeManyApplyResult,
             summary="Use chosen proposals: new source text, English cleared (compare-and-set per line)",
             responses=_COMPARE_ERRORS)
def post_apply_retranscribe_lines(payload: RetranscribeManyApplyRequest, drama_id: int = Path(ge=1)):
    return retranscribe_many_service.apply_retranscribe_many(
        drama_id, payload.job_id, [i.model_dump() for i in payload.items])


# --- Untranscribed gaps (Review waveform) ------------------------------------

@router.get("/dramas/{drama_id}/gaps",
            dependencies=[require_permission("lines.read")], response_model=TranscribeGaps,
            summary="Stretches longer than ~2 s that no subtitle line covers",
            responses=error_responses(404))
def get_transcribe_gaps(drama_id: int = Path(ge=1)):
    return transcribe_gap_service.list_gaps(drama_id)


@router.post("/dramas/{drama_id}/gaps/add-lines",
             dependencies=[require_permission("lines.edit")], response_model=GapAddLinesResult,
             summary="Add blank, flagged lines tiling an untranscribed stretch (30 s pieces)",
             responses=_COMPARE_ERRORS)
def post_add_gap_lines(payload: GapAddLinesRequest, drama_id: int = Path(ge=1)):
    return transcribe_gap_service.add_gap_lines(
        drama_id, payload.expected_line_ids, start=payload.start, end=payload.end,
        after_line_id=payload.after_line_id)


@router.post("/dramas/{drama_id}/talk-over/add-lines",
             dependencies=[require_permission("lines.edit")], response_model=TalkOverAddResult,
             summary="Add blank, flagged lines where a second speaker talks over a line",
             responses=_COMPARE_ERRORS)
def post_add_talk_over_lines(drama_id: int = Path(ge=1)):
    return speaker_overlap_service.add_talk_over_lines(drama_id)


# --- Compare transcription (Review): proposals for a set of lines -------------
# Local models only for the hearing; the optional translation uses the
# title's engine, so it needs the same paid-engine permission as other jobs.


@router.get("/dramas/{drama_id}/compare-transcription/options",
            dependencies=[require_permission("library.read")], response_model=CompareOptions,
            summary="Compare transcription: saved settings and which backends can run",
            responses=error_responses(404))
def get_compare_options(drama_id: int = Path(ge=1)):
    return compare_transcription_service.get_options(drama_id)


@router.post("/dramas/{drama_id}/compare-transcription/estimate",
             dependencies=[require_permission("library.read")], response_model=CompareEstimate,
             summary="Compare transcription: line count and advisory translation cost",
             responses=_COMPARE_ERRORS)
def post_compare_estimate(payload: CompareEstimateRequest, drama_id: int = Path(ge=1)):
    return compare_transcription_service.estimate_compare(
        drama_id, payload.selection.model_dump(exclude_none=True), payload.translate,
        payload.retranslate_current, payload.engine, payload.model, payload.gemini_free_tier,
        payload.job_cost_cap_usd)


@router.post("/dramas/{drama_id}/compare-transcription/run",
             dependencies=[require_permission("jobs.start")], response_model=CompareRunResult,
             summary="Start the compare-transcription job for the selected lines",
             responses=_COMPARE_ERRORS)
def post_compare_run(payload: CompareRunRequest, request: Request, drama_id: int = Path(ge=1)):
    if payload.translate:
        require_engines_allowed(request, payload.engine, model=payload.model)
    compare_transcription_service.check_candidate(drama_id, payload.whisper_size, payload.asr_backend)
    model_readiness_service.require_ready(
        is_at_pc(request), model_readiness_service.for_compare, drama_id,
        payload.whisper_size, payload.asr_backend)
    return compare_transcription_service.start_compare(
        drama_id, payload.selection.model_dump(exclude_none=True), payload.whisper_size,
        payload.asr_backend, payload.translate, payload.retranslate_current, payload.engine,
        payload.model, payload.gemini_free_tier, payload.job_cost_cap_usd,
        payload.initial_prompt, payload.extra_names)


@router.get("/dramas/{drama_id}/compare-transcription/result",
            dependencies=[require_permission("lines.read")], response_model=Optional[CompareResult],
            summary="The finished comparison's proposals (raw line text), or null when there is none",
            responses=error_responses(404))
def get_compare_result(drama_id: int = Path(ge=1)):
    return compare_transcription_service.get_compare_result_or_none(drama_id)


@router.post("/dramas/{drama_id}/compare-transcription/apply",
             dependencies=[require_permission("lines.edit")], response_model=CompareApplyResult,
             summary="Use chosen proposals (compare-and-set per line, history snapshot first)",
             responses=_COMPARE_ERRORS)
def post_compare_apply(payload: CompareApplyRequest, drama_id: int = Path(ge=1)):
    return compare_transcription_service.apply_compare(
        drama_id, payload.job_id, [i.model_dump() for i in payload.items])


@router.post("/dramas/{drama_id}/compare-transcription/flag-disagreements",
             dependencies=[require_permission("lines.edit")], response_model=CompareFlagResult,
             summary="Flag lines the finished comparison heard differently from the saved text",
             responses=_COMPARE_ERRORS)
def post_compare_flag_disagreements(payload: CompareFlagRequest, drama_id: int = Path(ge=1)):
    return compare_transcription_service.flag_disagreements(drama_id, payload.job_id)


# --- Re-time with the Qwen3 aligner (Review): new start/end for existing lines --
# A local model and the title's own stored audio, so no paid-engine check.

@router.post("/dramas/{drama_id}/retime/run",
             dependencies=[require_permission("jobs.start")], response_model=CompareRunResult,
             summary="Start the Qwen3 aligner job that proposes new times for the ticked lines",
             responses=_COMPARE_ERRORS)
def post_retime_run(payload: RetimeRunRequest, request: Request, drama_id: int = Path(ge=1)):
    model_readiness_service.require_ready(is_at_pc(request), model_readiness_service.for_aligner)
    return retime_service.start_retime(drama_id, payload.line_ids)


@router.get("/dramas/{drama_id}/retime/result",
            dependencies=[require_permission("lines.read")], response_model=RetimeResult,
            summary="The finished re-time run's proposals (before and after times)",
            responses=error_responses(404))
def get_retime_result(drama_id: int = Path(ge=1)):
    return retime_service.get_retime_result(drama_id)


@router.post("/dramas/{drama_id}/retime/apply",
             dependencies=[require_permission("lines.edit")], response_model=RetimeApplyResult,
             summary="Use chosen new times (compare-and-set per line, history snapshot first)",
             responses=_COMPARE_ERRORS)
def post_retime_apply(payload: RetimeApplyRequest, drama_id: int = Path(ge=1)):
    return retime_service.apply_retime(
        drama_id, payload.job_id, [i.model_dump() for i in payload.items])
