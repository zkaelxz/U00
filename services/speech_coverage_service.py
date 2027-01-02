"""
services/speech_coverage_service.py -- "which stretches of the audio have
speech but no subtitle line?" for one title's stored audio. Read-only.

The speech regions come from the same Silero detector faster-whisper runs
before decoding, at a low threshold so quiet speech counts. They are
compared with the saved lines, and each gap is checked against the newest
raw transcript (written before splitting): text there means Whisper heard it
and it was lost afterwards (splitting, alignment); text in its "dropped" list
means a hallucination filter (repeat, credit phrase, invented list) removed
what Whisper wrote before the transcript was saved; neither means Whisper
never produced anything for that stretch. A raw transcript from before the
dropped list existed has none, so a filtered stretch there reads as nothing.

Runs as a thread job without the GPU slot: Silero here is a CPU model, so it
may run while a GPU transcription of another title holds the GPU. It
decodes and scans the file in chunks so a multi-hour file never sits in
memory whole and progress and cancel keep moving. Writes nothing to the
lines or to disk; the result lives in the job record only.
"""
import subprocess
from typing import Optional

import numpy as np

import applog
import background_jobs
from jobs import job_launch
import db
from services.source_service import drama_audio_path
import raw_transcript
import vad_segments
import video_export
from services import ownership_service, timing_settings_service
from jobs import job_results
from lib.errors import (NoAudioError, ConflictError, InvalidInputError, UnsupportedOperationError)
from engine_backends.shared import redact_secrets
from lib.no_window import NO_WINDOW

# Low on purpose: the transcription default (0.5) is what may be dropping quiet speech.
VAD_THRESHOLD = 0.3
DEFAULT_MIN_GAP_SECONDS = 2.0
MIN_GAP_SECONDS_MIN = 0.5
MIN_GAP_SECONDS_MAX = 30.0
# A subtitle line's time range is a little tighter than its audio (word-timing
# trimming), so speech right beside a line is that line's, not a gap.
LINE_TOLERANCE_SECONDS = 0.3
# Leftover slivers beside a line, and speech pieces split by a short dip, are one stretch.
MIN_PIECE_SECONDS = 0.25
MERGE_PIECES_SECONDS = 1.0
# A raw segment has to overlap the gap by this much to count as "Whisper wrote something here".
RAW_OVERLAP_SECONDS = 0.2
RAW_TEXT_PREVIEW_CHARS = 80
MAX_GAPS = 500
# A line this long with this little text is usually one line stretched over speech it
# missed (a loop or a dropped stretch); the gap check counts it as covered.
SPARSE_LINE_SECONDS = 6.0
SPARSE_LINE_MAX_CHARS_PER_SECOND = 1.5
# Under this share of the line over detected speech it is a pause, not missed speech.
SPARSE_LINE_MIN_SPEECH_SHARE = 0.5

_SAMPLE_RATE = 16000
_CHUNK_SECONDS = 600.0
_DECODE_TIMEOUT_SECONDS = 180
_PROBE_TIMEOUT_SECONDS = 30
_RUNNING_MAX = 0.99


def speech_coverage_job_id(drama_id: int) -> str:
    return f"speechcov_{drama_id}"


def _merge(spans, gap: float = 0.0) -> list:
    out = []
    for start, end in sorted(spans):
        if out and start - out[-1][1] <= gap:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def _subtract(spans, cover) -> list:
    """The parts of `spans` outside `cover`; both sorted and non-overlapping."""
    out, j = [], 0
    for start, end in spans:
        cur = start
        while j < len(cover) and cover[j][1] <= cur:
            j += 1
        k = j
        while k < len(cover) and cover[k][0] < end:
            if cover[k][0] > cur:
                out.append((cur, cover[k][0]))
            cur = max(cur, cover[k][1])
            k += 1
        if cur < end:
            out.append((cur, end))
    return out


def _seconds(spans) -> float:
    return sum(end - start for start, end in spans)


def _raw_text_in(segments, start: float, end: float) -> str:
    texts = []
    for seg in segments:
        text = (seg.get("text") or "").strip()
        overlap = min(end, float(seg["end"])) - max(start, float(seg["start"]))
        if text and overlap > RAW_OVERLAP_SECONDS:
            texts.append(text)
    return " ".join(texts)


def _is_drop(d) -> bool:
    return (isinstance(d, dict) and isinstance(d.get("text"), str)
            and isinstance(d.get("reason", ""), (str, type(None))) and all(
        isinstance(d.get(k), (int, float)) and not isinstance(d.get(k), bool) for k in ("start", "end")))


def _drop_reasons_in(dropped, start: float, end: float) -> list:
    reasons = []
    for d in dropped:
        overlap = min(end, float(d["end"])) - max(start, float(d["start"]))
        reason = d.get("reason") or ""
        if overlap > RAW_OVERLAP_SECONDS and reason not in reasons:
            reasons.append(reason)
    return reasons


def find_sparse_lines(speech, lines) -> list:
    """Lines of SPARSE_LINE_SECONDS or more with under SPARSE_LINE_MAX_CHARS_PER_SECOND,
    where the detector hears speech over at least SPARSE_LINE_MIN_SPEECH_SHARE of the line.
    Singing is not told apart: the detector does not mark it."""
    rows = []
    for ln in sorted(lines, key=lambda ln: ln.start):
        text = (ln.zh or "").strip()
        seconds = ln.end - ln.start
        chars = len("".join(text.split()))
        if not text or seconds < SPARSE_LINE_SECONDS or chars / seconds >= SPARSE_LINE_MAX_CHARS_PER_SECOND:
            continue
        heard = seconds - _seconds(_subtract([(ln.start, ln.end)], speech))
        if heard / seconds < SPARSE_LINE_MIN_SPEECH_SHARE:
            continue
        rows.append({"start": round(ln.start, 2), "end": round(ln.end, 2), "seconds": round(seconds, 2),
                     "chars": chars, "text": text[:RAW_TEXT_PREVIEW_CHARS], "line_id": ln.id})
    return rows


def find_gaps(speech_spans, lines, raw_segments, min_gap_seconds: float, dropped=()) -> dict:
    """Speech with no line over it. `lines`: Line objects (only the ones with
    text count as covering). `raw_segments`: the newest raw transcript's
    segments, or None when there is none; `dropped`: its "dropped" list.
    Returns the report dict the job stores (everything but audio_seconds)."""
    speech = _merge(speech_spans)
    covering = _merge(((max(0.0, ln.start - LINE_TOLERANCE_SECONDS), ln.end + LINE_TOLERANCE_SECONDS)
                       for ln in lines if (ln.zh or "").strip()))
    uncovered = [p for p in _subtract(speech, covering) if p[1] - p[0] >= MIN_PIECE_SECONDS]
    speech_total = _seconds(speech)
    covered_total = max(0.0, speech_total - _seconds(_subtract(speech, covering)))

    gaps = []
    group = []
    for piece in uncovered + [None]:
        if piece is not None and group and piece[0] - group[-1][1] <= MERGE_PIECES_SECONDS:
            group.append(piece)
            continue
        if group:
            start, end = group[0][0], group[-1][1]
            if end - start >= min_gap_seconds:
                gaps.append((start, end, _seconds(group)))
        group = [piece] if piece is not None else []

    sparse = find_sparse_lines(speech, lines)
    ordered = sorted((ln for ln in lines if (ln.zh or "").strip()), key=lambda ln: ln.start)
    rows = []
    for start, end, speech_seconds in gaps:
        before = [ln for ln in ordered if ln.end <= start + LINE_TOLERANCE_SECONDS]
        after = [ln for ln in ordered if ln.start >= end - LINE_TOLERANCE_SECONDS]
        filter_reasons = []
        if raw_segments is None:
            raw_status, raw_text = "unknown", ""
        else:
            raw_text = _raw_text_in(raw_segments, start, end)
            raw_status = "lost_after" if raw_text else "none"
            if not raw_text:
                filter_reasons = _drop_reasons_in(dropped, start, end)
                if filter_reasons:
                    raw_status, raw_text = "filtered", _raw_text_in(dropped, start, end)
        rows.append({
            "start": round(start, 2), "end": round(end, 2), "seconds": round(end - start, 2),
            "speech_seconds": round(speech_seconds, 2),
            "raw_status": raw_status, "raw_text": raw_text[:RAW_TEXT_PREVIEW_CHARS],
            "filter_reasons": filter_reasons,
            "after_line_id": before[-1].id if before else None,
            "before_line_id": after[0].id if after else None,
        })
    return {
        "speech_seconds": round(speech_total, 1), "covered_seconds": round(covered_total, 1),
        "covered_percent": round(100.0 * covered_total / speech_total, 1) if speech_total else None,
        "gaps_total": len(rows), "gaps": rows[:MAX_GAPS],
        "raw_available": raw_segments is not None,
        "sparse_lines_total": len(sparse), "sparse_lines": sparse[:MAX_GAPS],
    }


def _audio_seconds(path) -> Optional[float]:
    import media_inspect
    return media_inspect.duration_seconds(path, timeout=_PROBE_TIMEOUT_SECONDS)


def _decode_chunk(path: str, start: float, seconds: float):
    """16 kHz mono float samples of [start, start + seconds) via ffmpeg."""
    cmd = ["ffmpeg", "-v", "error", "-ss", str(start), "-t", str(seconds),
           *video_export.local_input(), "-i", path,
           "-f", "f32le", "-ac", "1", "-ar", str(_SAMPLE_RATE), "-"]
    out = subprocess.run(cmd, check=True, capture_output=True, timeout=_DECODE_TIMEOUT_SECONDS, creationflags=NO_WINDOW)
    return np.frombuffer(out.stdout, dtype=np.float32)


def _vad_threshold() -> float:
    return timing_settings_service.value("speech_coverage_vad_threshold")


def _detect_speech(chunk) -> list:
    return [tuple(s) for s in vad_segments.speech_spans(
        chunk, _SAMPLE_RATE, threshold=_vad_threshold(), pad_ms=0)]


def _scan_speech(job_id: str, path: str, total_seconds: float) -> list:
    spans = []
    start = 0.0
    while start < total_seconds:
        if background_jobs.is_cancel_requested(job_id):
            raise background_jobs.JobCancelled(job_id)
        background_jobs.update_progress(
            job_id, min(start / total_seconds, 1.0) * _RUNNING_MAX,
            f"Finding speech... {min(start / total_seconds, 1.0) * 100:.0f}%")
        chunk = _decode_chunk(path, start, _CHUNK_SECONDS)
        spans.extend((start + s, start + e) for s, e in _detect_speech(chunk))
        start += _CHUNK_SECONDS
    # A span cut at a chunk edge arrives as two touching pieces.
    return _merge(spans, gap=0.05)


def scan_for_job(job_id: str, drama_id: int, audio_path: str, check_name: str):
    """(speech spans, audio seconds) for a job, or None once the reason it
    could not scan is stored as the job's result."""
    total = _audio_seconds(audio_path)
    if not total:
        background_jobs.set_result(job_id, {"failed_reason": "unreadable"})
        return None
    try:
        return _scan_speech(job_id, audio_path, total), total
    except background_jobs.JobCancelled:
        raise
    except ImportError:
        # The job runner turns this reason into an error status with this sentence.
        background_jobs.set_result(job_id, {
            "failed_reason": "dependency_missing",
            "detail": f"The {check_name} needs faster-whisper, which isn't installed."})
    except (subprocess.SubprocessError, OSError) as exc:
        # str(exc) of a failed ffmpeg run holds the command line, so the stored
        # detail is fixed text and the cause goes only to the server log.
        applog.get_logger().warning(
            f"{check_name} decode failed for drama {drama_id}: {redact_secrets(str(exc))[:200]}")
        background_jobs.set_result(job_id, {"failed_reason": "decode",
                                            "detail": "The audio could not be decoded."})
    return None


def _run_job(job_id: str, drama_id: int, audio_path: str, min_gap_seconds: float):
    scanned = scan_for_job(job_id, drama_id, audio_path, "speech coverage check")
    if scanned is None:
        return
    spans, total = scanned
    raw = raw_transcript.load_latest(db.drama_dir(drama_id))
    segments = raw.get("segments") or [] if raw else None
    listed = raw.get("dropped") if raw else None
    dropped = [d for d in listed if _is_drop(d)] if isinstance(listed, list) else []
    report = find_gaps(spans, db.load_line_objects(drama_id), segments, min_gap_seconds, dropped)
    report.update({"audio_seconds": round(total, 1), "vad_threshold": _vad_threshold(),
                   "min_gap_seconds": min_gap_seconds})
    background_jobs.set_result(job_id, report)


def start_speech_coverage(drama_id: int, min_gap_seconds: float = DEFAULT_MIN_GAP_SECONDS,
                          after_transcription: bool = False) -> dict:
    """Starts the check over this title's stored audio. NotFoundError,
    UnsupportedOperationError (no stored audio), InvalidInputError (gap
    length out of range), ConflictError (a transcription of this title is
    running, so its lines are about to change, or a check is already running;
    `after_transcription` is the transcription's own hook, which runs after
    its lines are saved but while its job still counts as running)."""
    drama = ownership_service.require_drama(drama_id)
    if (isinstance(min_gap_seconds, bool) or not isinstance(min_gap_seconds, (int, float))
            or not MIN_GAP_SECONDS_MIN <= min_gap_seconds <= MIN_GAP_SECONDS_MAX):
        raise InvalidInputError(
            f"min_gap_seconds must be between {MIN_GAP_SECONDS_MIN:g} and {MIN_GAP_SECONDS_MAX:g}.")
    audio_path = drama_audio_path(drama_id, drama)
    if audio_path is None:
        raise NoAudioError()
    if not after_transcription and background_jobs.is_running(f"transcribe_{drama_id}"):
        raise ConflictError("A transcription is running for this title. "
                            "Check the coverage when it finishes.")
    # A title with no lines has nothing to compare against. A different error class than the
    # "already running" conflict, so the panel can show this one as text.
    if not db.load_line_ids(drama_id):
        raise UnsupportedOperationError("This title has no lines yet, so there is nothing to check.")
    job_id = speech_coverage_job_id(drama_id)
    if not job_launch.start_job(
            job_id, _run_job, job_id, drama_id, audio_path, float(min_gap_seconds),
            description=f"Speech coverage check (title #{drama_id})", line_fields=()):
        raise ConflictError("A coverage check is already running for this title.")
    return {"job_id": job_id}


def after_run(drama_id: int) -> bool:
    """Called after every saved transcription, so a run from the queue or a closed screen is
    checked too. Never raises: the transcription already succeeded and this is an extra. The
    check only reads (CPU, no GPU slot), and the stretches it finds are never filled by itself:
    gap-filling has invented lines before."""
    try:
        start_speech_coverage(drama_id, after_transcription=True)
        return True
    except (UnsupportedOperationError, ConflictError):
        return False
    except Exception as exc:
        applog.get_logger().warning(
            f"speech coverage check not started for drama {drama_id}: {redact_secrets(str(exc))}")
        return False


def get_speech_coverage(drama_id: int) -> dict:
    """{job_id, status, progress, message, result}; status "idle" (job_id "")
    when no check is held in this app session. result is the report only when
    the job is done; a failed run is {"failed_reason": ...}."""
    ownership_service.require_drama(drama_id)
    job_id = speech_coverage_job_id(drama_id)
    job = background_jobs.get_status(job_id)
    if not job:
        return {"job_id": "", "status": "idle", "progress": 0.0, "message": "", "result": None}
    status = job.get("status")
    result = job.get("result") if status == "done" and isinstance(job.get("result"), dict) else None
    message = job.get("error") if status == "error" else job.get("message")
    return {"job_id": job_id, "status": status, "progress": job.get("progress"),
            "message": job_results.scrub_text(str(message)) if message else "", "result": result}
