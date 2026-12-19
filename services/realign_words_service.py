"""services/realign_words_service.py -- "Re-align words" in Review: hear the ticked
lines' own audio again with the MMS forced aligner and store their word timings.

The job (`realignwords_<drama_id>`) writes only `word_timings`, through
db.save_lines' guarded word save: a line whose text, start or end changed while
it ran, or that was deleted, is left exactly as it is and counted as changed.
A line the aligner can't place keeps its old words and is counted as failed.
"""
import os
import tempfile

import background_jobs
import db
import segment_splitting
import word_align
from jobs import job_launch, job_results
from lib.errors import (ConflictError, DependencyUnavailableError, InvalidInputError,
                        UnsupportedOperationError)
from services import ownership_service, settings_service
from services.source_service import drama_audio_path
from services.transcribe_options_service import require_audio_pipeline

MAX_LINES = 200
# Lines saved per transaction: a long run keeps what it finished if it fails or is
# cancelled, without one write per line.
_BATCH = 20
# The words were heard in [start, end] of the line, so a retime as well as a text edit
# means they no longer describe what the line covers.
_GUARD = ("zh", "start", "end")
# MMS reads the whole slice and attends over all of it, so memory grows with the square of
# its length; the same cap as the Qwen3 re-time (forced_align.MAX_CHUNK_SECONDS).
MAX_LINE_SECONDS = 60.0
MISSING_DEPENDENCY = ("Re-align words needs torch, torchaudio and uroman. "
                      "Open Diagnostics to install them.")


def realign_job_id(drama_id: int) -> str:
    return f"realignwords_{drama_id}"


def _clean_ids(line_ids) -> list:
    if (not isinstance(line_ids, list) or not line_ids
            or any(type(i) is not int or i < 1 for i in line_ids)):
        raise InvalidInputError("Choose at least one line.")
    ids = list(dict.fromkeys(line_ids))
    if len(ids) > MAX_LINES:
        raise InvalidInputError(f"Re-align the words of at most {MAX_LINES} lines at a time.")
    return ids


def start_realign_words(drama_id: int, line_ids) -> dict:
    """Starts the GPU-queued job for these lines of the title. Returns
    {job_id, drama_id, line_count}; progress and the outcome are on /api/jobs.

    NotFoundError for an unknown title; InvalidInputError for an empty or
    over-cap selection or a line that isn't this title's; UnsupportedOperationError
    without stored audio; DependencyUnavailableError without torch, torchaudio and
    uroman; ConflictError while a re-align run is active for the title."""
    drama = ownership_service.require_drama(drama_id)
    ids = _clean_ids(line_ids)
    if db.line_ids_exist(drama_id, ids) != len(ids):
        raise InvalidInputError("Some of these lines aren't in this title. Reload and try again.")
    require_audio_pipeline(drama_id, drama)
    audio_path = drama_audio_path(drama_id, drama)
    if audio_path is None:
        raise UnsupportedOperationError("This title has no stored audio to align against.")
    try:
        word_align._check_dependencies()
    except word_align.WordAlignError:
        raise DependencyUnavailableError(MISSING_DEPENDENCY) from None
    job_id = realign_job_id(drama_id)
    started = job_launch.start_job(
        job_id, run_realign_words_job, job_id, drama_id, ids, audio_path,
        drama.get("source_language") or "zh", settings_service.get("use_gpu"),
        gpu_touching=True,
        description=f"Re-aligning the words of {len(ids)} line(s) (title #{drama_id})",
        line_fields=("word_timings",))
    if not started:
        raise ConflictError("Words are already being re-aligned for this title.")
    return {"job_id": job_id, "drama_id": drama_id, "line_count": len(ids)}


def _tokens(text: str, language: str) -> list:
    """The line's words as written, in order. Chinese and Japanese go through the
    Reader's segmenter; without it (an optional package), each character is a word."""
    if language in ("zh", "ja"):
        try:
            import segment
            return [w for w, _ in segment.segment_and_annotate(text, language) if w.strip()]
        except Exception:
            return [c for c in text if not c.isspace()]
    return text.split()


def word_units(text: str, language: str):
    """[(spoken, first char, end char)]: the words to align, each spanning its
    punctuation up to the next word, so the stored words spell the whole text
    (encode_line_words). None when the text has nothing to say or a word isn't
    found in it as written."""
    spans, pos = [], 0
    for token in _tokens(text, language):
        at = text.find(token, pos)
        if at < 0:
            return None
        spans.append((token, at, at + len(token)))
        pos = at + len(token)
    spoken = [(t, a, b) for t, a, b in spans if any(c.isalnum() for c in t)]
    if not spoken:
        return None
    units = []
    for n, (token, a, _b) in enumerate(spoken):
        first = 0 if n == 0 else a
        last = spoken[n + 1][1] if n + 1 < len(spoken) else len(text)
        units.append((token, first, last))
    return units


def words_payload(ln, language: str, aligned) -> str | None:
    """The stored form of `aligned` ([(word, start, end)] in seconds from the line's
    start) for this line, or None when it doesn't fit the line's text and time."""
    units = word_units(ln.zh or "", language)
    if not units or len(aligned) != len(units):
        return None
    start, end = float(ln.start), float(ln.end)
    words = []
    for (_token, a, b), (_w, t0, t1) in zip(units, aligned):
        t0 = min(max(start + float(t0), start), end)
        words.append({"word": ln.zh[a:b].strip(), "start": t0,
                      "end": min(max(start + float(t1), t0), end)})
    payload = segment_splitting.encode_line_words(ln.zh, words)
    probe = type(ln)(idx=ln.idx, start=start, end=end, zh=ln.zh, word_timings=payload)
    return payload if payload and segment_splitting.line_word_spans(probe) else None


def _align_line(ln, language: str, audio_path: str, aligner, device: str, tmp_dir: str):
    if float(ln.end) - float(ln.start) > MAX_LINE_SECONDS:
        raise ValueError(f"longer than {MAX_LINE_SECONDS:.0f} s, too long to align in one go")
    units = word_units(ln.zh or "", language)
    if not units:
        return None
    path = os.path.join(tmp_dir, f"line_{ln.id}.wav")
    try:
        import audio_extract
        audio_extract.extract_audio_slice(audio_path, float(ln.start), float(ln.end), path)
        # MMS's dictionary has no punctuation; a space-split word can still carry some ("요?").
        spoken = ["".join(c for c in t if c.isalnum()) for t, _a, _b in units]
        aligned = word_align.align_words(path, spoken, device=device, aligner=aligner)
    finally:
        if os.path.exists(path):
            os.remove(path)
    return words_payload(ln, language, aligned)


def _save(drama_id: int, batch: list) -> set:
    """Saves a batch; returns the ids left unwritten because the line changed or is gone."""
    if not batch:
        return set()
    kept = set(db.save_lines(drama_id, batch, fields=("word_timings",),
                             only_if_unchanged=True, guard_fields=_GUARD))
    # A field-scoped save skips a deleted row without reporting it.
    now = db.load_line_ids(drama_id)
    return kept | {ln.id for ln in batch if ln.id not in now}


def run_realign_words_job(job_id, drama_id, line_ids, audio_path, language, use_gpu):
    """Job body. Result: {aligned, skipped_changed, failed_count, line_count,
    errors, partial}; a missing dependency is failed_reason dependency_missing."""
    lines = db.load_line_objects(drama_id, with_words=True, ids=line_ids)
    aligned = failed = 0
    skipped, errors, batch = set(), [], []
    cancelled = False
    device = "cuda" if use_gpu else "cpu"
    aligner = None
    try:
        try:
            word_align._check_dependencies()
            aligner, device = word_align._load_aligner_with_fallback(device)
        except word_align.WordAlignError:
            background_jobs.set_result(job_id, {"failed_reason": "dependency_missing",
                                                "detail": MISSING_DEPENDENCY})
            return
        with tempfile.TemporaryDirectory(prefix="baihe_realign_words_") as tmp_dir:
            for n, ln in enumerate(lines):
                if background_jobs.is_cancel_requested(job_id):
                    cancelled = True
                    break
                background_jobs.update_progress(job_id, n / max(len(lines), 1),
                                                f"Line {n + 1} of {len(lines)}")
                try:
                    payload = _align_line(ln, ln.lang or language, audio_path, aligner, device,
                                          tmp_dir)
                except Exception as exc:
                    payload = None
                    errors.append(job_results.scrub_text(f"line {ln.idx + 1}: {exc}"))
                if payload is None:
                    # Never written with guessed times: the line keeps whatever it had.
                    failed += 1
                    continue
                ln.word_timings = payload
                batch.append(ln)
                if len(batch) >= _BATCH:
                    skipped |= _save(drama_id, batch)
                    aligned += len(batch)
                    batch = []
            skipped |= _save(drama_id, batch)
            aligned += len(batch)
    finally:
        # The model must be unreferenced before the cache is emptied, or its memory stays held.
        aligner = None
        if device != "cpu":
            word_align._release_gpu()
    # Lines deleted since the job read them are never in `lines`; ids asked for but gone
    # were changed too.
    gone = set(line_ids) - {ln.id for ln in lines}
    background_jobs.set_result(job_id, {
        "aligned": aligned - len(skipped), "skipped_changed": len(skipped) + len(gone),
        "failed_count": failed, "line_count": len(line_ids), "errors": errors[:20],
        "partial": cancelled})
