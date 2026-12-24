"""
services/diarization_service.py -- Diarize-stage services for one drama,
used by the /api/diarization routes (api/routers/diarization_routes.py).

This re-detects speakers from the drama's already-stored audio -- it never
touches transcript text or timing (see diarize.merge_speakers's own
docstring).

No FastAPI import: plain functions, plain dicts in, plain
values out, so another service could call them too. The HF
token itself is never returned (server-side keys are never
exposed over an API), only whether one is configured.
"""
import functools
from typing import Optional

import background_jobs
from jobs import crash_retry, gpu_guard, job_launch
import db
from services.source_service import drama_audio_path as _drama_audio_path
import diagnostics
from diarization import diarize
import whisper_models
from services import (characters_service, drama_service, ownership_service, run_settings_service, settings_service,
                      transcribe_pipeline)
from lib.errors import (NoAudioError, ConflictError, DependencyUnavailableError, InvalidInputError,
                        MissingKeyError)


HISTORY_LABEL = "before detecting speakers"
RETRANSCRIBE_LABEL = "before re-transcribe"  # The label transcribe_service gives its copy.


def speaker_time_summary(drama_id: int) -> Optional[dict]:
    """Share of speech per speaker from the saved diarization turns, or None
    when none are saved. Per speaker: label, seconds, percent (of the speakers'
    summed seconds, so overlapping speech counts for each speaker and the
    percents add to 100) and turns, biggest first. uncovered_seconds is the
    drama's audio not inside any turn (overlaps merged), None if the audio
    length is unknown. Raises NotFoundError for an unknown drama."""
    drama = ownership_service.require_drama(drama_id)
    turns = diarize.load_turns(db.drama_dir(drama_id))
    if not turns:
        return None
    per, spans = {}, []
    for t in turns:
        try:
            start, end = float(t["start"]), float(t["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if end <= start:
            continue
        entry = per.setdefault(str(t.get("speaker") or "?"), {"seconds": 0.0, "turns": 0})
        entry["seconds"] += end - start
        entry["turns"] += 1
        spans.append((start, end))
    if not per:
        return None
    total = sum(e["seconds"] for e in per.values())
    covered, cur_s, cur_e = 0.0, 0.0, None
    for start, end in sorted(spans):
        if cur_e is None or start > cur_e:
            if cur_e is not None:
                covered += cur_e - cur_s
            cur_s, cur_e = start, end
        else:
            cur_e = max(cur_e, end)
    if cur_e is not None:
        covered += cur_e - cur_s
    uncovered = None
    audio_path = _drama_audio_path(drama_id, drama)
    if audio_path:
        duration = transcribe_pipeline._audio_duration_seconds(audio_path)
        if duration:
            uncovered = round(max(0.0, duration - covered), 1)
    speakers = [{"label": k, "seconds": round(v["seconds"], 1),
                 "percent": round(100 * v["seconds"] / total, 1), "turns": v["turns"]}
                for k, v in sorted(per.items(), key=lambda kv: -kv[1]["seconds"])]
    return {"speakers": speakers, "total_speech_seconds": round(total, 1),
            "uncovered_seconds": uncovered}


NO_TOKEN_NOTICE = diarize.NO_TOKEN_NOTICE
NO_PYANNOTE_NOTICE = diarize.NO_PYANNOTE_NOTICE


def needs_pyannote() -> bool:
    """Whether runs use pyannote (and so its token): only when it is the chosen model.
    Nemotron is public and runs even with a typed speaker count, which it can't take."""
    return settings_service.get("speaker_model") != "nemotron"


def speaker_detection_problem():
    """(code, plain notice) of what stops speaker detection from running, or None.
    Checks the saved token and whether the packages are importable; no network.
    Under Nemotron, missing packages stop the run only when the pyannote fallback
    can't run either (no token, or no pyannote or torch)."""
    if not needs_pyannote():
        from diarization import diarize_nemotron
        problem = diarize_nemotron.packages_problem()
        if problem and not (settings_service.resolve_key("hf_token")
                            and diagnostics.check_dependency("pyannote.audio")
                            and diagnostics.check_dependency("torch")):
            return "no_nemotron", problem
        return None
    if not settings_service.resolve_key("hf_token"):
        return "no_token", NO_TOKEN_NOTICE
    if not diagnostics.check_dependency("pyannote.audio"):
        return "no_pyannote", NO_PYANNOTE_NOTICE
    return None


def get_diarization_config(drama_id: int) -> dict:
    """Read-only Diarize-stage summary for one drama: whether an HF token
    is configured, the expected-speaker-count default from the last real
    detection run (diarize.load_last_speaker_count), and whether audio is
    actually available to diarize. Raises NotFoundError for an unknown
    drama id."""
    drama = ownership_service.require_drama(drama_id)

    ddir = db.drama_dir(drama_id)
    audio_path = _drama_audio_path(drama_id, drama)
    last_run = diarize.load_last_run_info(ddir)

    return {
        "drama_id": drama_id,
        "hf_token_configured": bool(settings_service.resolve_key("hf_token")),
        "speaker_notice": (speaker_detection_problem() or (None, None))[1],
        "expected_speakers": diarize.load_last_speaker_count(ddir),
        "min_speakers": last_run["min_speakers"],
        "max_speakers": last_run["max_speakers"],
        # The device the last run's pyannote pipeline actually
        # ran on ("cuda"/"cpu"), None before any run that recorded it.
        "last_device": last_run["device"],
        "audio_available": audio_path is not None,
        # Parity D06: lines whose speaker was corrected by hand, so the
        # client can ask before a run with overwrite_manual replaces them.
        "manual_speaker_count": sum(1 for r in db.load_lines(drama_id)
                                    if r.get("speaker_manual")),
        "speaker_summary": speaker_time_summary(drama_id),
    }


def _solo_series(drama_id: int):
    """The drama's series id when that series has one speaker, else None."""
    series_id = (db.get_drama(drama_id) or {}).get("series_id")
    return series_id if series_id and db.get_series_speaker_mode(series_id) == "solo" else None


def _limit_to_count(drama_id: int, result: dict, count: int) -> None:
    """Merges Nemotron's extra speakers down to the typed count, in `result`. A solo
    series is left alone: _series_turns needs every cluster's own voice print to tell
    the creator from a guest."""
    if _solo_series(drama_id):
        return
    from diarization import diarize_nemotron
    found = len({t["speaker"] for t in result["segments"]})
    result["segments"], result["embeddings"] = diarize_nemotron.limit_speakers(
        result["segments"], result.get("embeddings") or {}, count)
    speakers = f"{found} speaker{'' if found == 1 else 's'}"
    if found > count:
        result["speaker_count_hint"] = f"Nemotron found {speakers}; merged into {count}, the count you gave."
    elif found < count:
        result["speaker_count_hint"] = (f"Nemotron found {speakers}, not the {count} you gave; "
                                        "it can't split voices.")


def _series_turns(drama_id: int, lines, lines_before: list, turns: list, embeddings: dict):
    """(turns, main_character) as the drama's series wants them: a solo series
    collapses the clusters to its one creator (voice_id.solo_turns). Applied
    when merging, not when saving, so the saved turns stay what pyannote found
    and changing the series' mode can be re-applied without a new run."""
    series_id = _solo_series(drama_id)
    if not series_id:
        return turns, None
    from voice import voice_id
    # One creator talks in a solo series, so a line the model was unsure between two of
    # its clusters still belongs to that person: the confidence cutoff would only blank it.
    turns = [{k: v for k, v in t.items() if k != "confidence"} for t in turns]
    known = {ln.speaker for ln in lines if ln.speaker} or {r["speaker"] for r in lines_before if r.get("speaker")}
    return voice_id.solo_turns(turns, embeddings, db.list_series_characters(series_id),
                               known_labels=frozenset(known))


def _speakers_heard(rows) -> tuple:
    """Two lists of (start, end, speaker) from line dicts: the lines a detection labelled, then the
    ones set by hand. A hand-set line can hold another voice (a merge, a correction), so the first
    list has it without a name: it names nobody there, but a few detected lines don't speak for a
    voice that is mostly set by hand (a rename). The second list has the lines with no speaker too,
    so that one line set by hand doesn't name a whole voice."""
    detected, by_hand = [], []
    for r in rows:
        start, end, label = r["start"], r["end"], r.get("speaker") or ""
        manual = bool(label and r.get("speaker_manual"))
        if label:
            detected.append((start, end, "" if manual else label))
        if manual or not label:
            by_hand.append((start, end, label))
    return detected, by_hand


def _lines_before_transcribing(drama_id: int) -> list:
    """The newest copy a new transcription took, since the last run, of lines that had speakers: it
    carries the renames and swaps made after that run, which the run's own turns don't."""
    last_run_at = diarize.turns_saved_at(db.drama_dir(drama_id))
    for copy in db.list_line_history(drama_id):
        if copy["created_at"] < last_run_at:
            break
        if copy["label"] == RETRANSCRIBE_LABEL:
            rows = db.get_line_history_snapshot(copy["id"]) or []
            if any(r.get("speaker") for r in rows):
                return rows
    return []


def _with_known_labels(drama_id: int, lines, lines_before: list, turns: list, embeddings: dict) -> tuple:
    """(turns, embeddings) of a new run under the labels this title knows its voices by: those on its
    lines, then those its lines had before a new transcription, then the last run's."""
    now = [{"start": ln.start, "end": ln.end, "speaker": ln.speaker, "speaker_manual": ln.speaker_manual}
           for ln in lines]
    last_run = [(t["start"], t["end"], t["speaker"]) for t in diarize.load_turns(db.drama_dir(drama_id)) or []]
    labels = diarize.labels_as_before(
        turns, (*_speakers_heard(now), *_speakers_heard(lines_before), last_run),
        taken={ln.speaker for ln in lines if ln.speaker} | {
            c["speaker_label"] for c in db.list_characters(drama_id)
            if any(c.get(field) for field in db.MERGE_ROW_FIELDS)})
    return ([{**t, "speaker": labels[t["speaker"]]} for t in turns],
            {labels[voice]: vector for voice, vector in embeddings.items() if voice in labels})


def _link_main_voice(drama_id: int, lines, main_character) -> None:
    """Names the kept label after the enrolled main voice. The fingerprint is
    not blended here: only a person accepting a suggestion refines it. A label
    already named by hand keeps its name."""
    if main_character is None:
        return
    named = {c["speaker_label"] for c in db.list_characters(drama_id) if c.get("character_name")}
    for label in {ln.speaker for ln in lines if ln.speaker} - named:
        db.upsert_character(drama_id, label, character_name=main_character["character_name"],
                            series_character_id=main_character["id"])
        characters_service.apply_series_voice(drama_id, label)


def apply_diarization_result(drama_id: int, result: dict,
                             expected_speakers: Optional[int] = None,
                             overwrite_manual: bool = False,
                             min_speakers: Optional[int] = None,
                             max_speakers: Optional[int] = None,
                             speakers_at_start: Optional[dict] = None) -> bool:
    """The process job's on_done hook, so a diarization run persists its
    own result: saves the turns (+model,
    embeddings, the count the job was started with), re-merges speakers
    onto the saved lines (speaker_manual lines are kept), upserts a
    character row per label, and writes ONLY the speaker/speaker_manual
    fields -- never a full sync.

    There is no user to ask when the job finishes, so the merge runs with
    overwrite_manual=False by default -- manual corrections are never undone unless the caller
    started the run with an explicit, confirmed overwrite_manual=True
    (see start_diarization_run).

    Applying the same result twice is harmless: save_turns overwrites
    the same file, and merge_speakers over the same turns is idempotent
    (a second pass changes nothing; manual lines stay manual).

    Returns False, saving and changing nothing, when detection found no
    speech at all (silent or music-only audio): merging no turns would clear
    every speaker the lines already have."""
    turns = (result or {}).get("segments")
    if turns is None:
        return True
    if not turns:
        return False
    from diarization import diarize_nemotron
    if result.get("model") == diarize_nemotron.MODEL_LABEL:
        # Nemotron ignored any typed range; saving it would pre-fill the next run
        # with a range that was never used.
        min_speakers = max_speakers = None
        if expected_speakers:
            _limit_to_count(drama_id, result, expected_speakers)
            turns = result["segments"]
    lines = db.load_line_objects(drama_id)
    lines_before = _lines_before_transcribing(drama_id)
    turns, embeddings = _with_known_labels(drama_id, lines, lines_before, turns, result.get("embeddings") or {})
    diarize.save_turns(db.drama_dir(drama_id), turns, num_speakers=expected_speakers or None,
                       model=result.get("model"), embeddings=embeddings,
                       min_speakers=min_speakers or None, max_speakers=max_speakers or None,
                       device=result.get("device"))
    for ln in lines:
        # Detection takes minutes: the compare-and-set must run against what the
        # user saw when it started, or an edit made meanwhile reads as unchanged.
        then = (speakers_at_start or {}).get(ln.id)
        if then is not None:
            ln.orig = {**(ln.orig or {}), **then}
    merge_turns, main_character = _series_turns(drama_id, lines, lines_before, turns, embeddings)
    diarize.merge_speakers(lines, merge_turns, overwrite_manual=overwrite_manual)
    for label in sorted({ln.speaker for ln in lines if ln.speaker}):
        db.upsert_character(drama_id, label)
    _link_main_voice(drama_id, lines, main_character)
    characters_service.save_detected_speakers(drama_id, lines, HISTORY_LABEL)
    db.prune_unused_speaker_rows(drama_id)
    return True


def reassign_speakers_from_saved_turns(drama_id: int) -> dict:
    """Relabels the drama's lines from the diarization turns already on disk,
    without running detection again. speaker_manual lines are left alone and
    only speaker/speaker_manual are written. Raises NotFoundError for an
    unknown drama, ConflictError if no turns were saved yet or a job is running
    for the drama. The saved turns are tied to whatever audio detection last
    ran on, so this is only ever done on request, never after a transcription."""
    ownership_service.require_drama(drama_id)
    if drama_service.job_running_for_drama(drama_id):
        raise ConflictError("A background job is still running for this title -- wait for it "
                            "to finish or cancel it before re-assigning speakers.")
    return relabel_from_saved_turns(drama_id)


def relabel_from_saved_turns(drama_id: int, only_ids=None) -> dict:
    """reassign_speakers_from_saved_turns without the busy check, for a caller
    that already holds the drama (the re-split action, whose own job is running).
    only_ids: relabel just these lines; every other line keeps its speaker."""
    turns = diarize.load_turns(db.drama_dir(drama_id))
    if turns is None:
        raise ConflictError("No saved speaker detection for this title; run Detect speakers first.")
    lines = db.load_line_objects(drama_id)
    turns, main_character = _series_turns(drama_id, lines, _lines_before_transcribing(drama_id), turns,
                                          diarize.load_embeddings(db.drama_dir(drama_id)))
    if only_ids is not None:
        keep = set(only_ids)
        lines = [ln for ln in lines if ln.id in keep]
    counts = diarize.merge_speakers(lines, turns)
    for label in sorted({ln.speaker for ln in lines if ln.speaker}):
        db.upsert_character(drama_id, label)
    _link_main_voice(drama_id, lines, main_character)
    # A re-split has taken its own copy.
    characters_service.save_detected_speakers(drama_id, lines, HISTORY_LABEL if only_ids is None else None)
    if only_ids is None:
        db.prune_unused_speaker_rows(drama_id)
    return counts


def _record_run_speed(drama_id: int, result) -> None:
    """Feeds the run's duration to the speaker-detection estimate. Never
    raises: a finished detection must not fail over its own bookkeeping."""
    try:
        seconds = (result or {}).get("seconds")
        drama = db.get_drama(drama_id)
        audio_path = _drama_audio_path(drama_id, drama) if drama else None
        if seconds is None or audio_path is None:
            return
        from services import transcribe_speed_service  # imports this module, so not at the top
        transcribe_speed_service.record_diarize_speed(
            result.get("device") == "cuda", transcribe_pipeline._audio_duration_seconds(audio_path),
            seconds)
    except Exception:
        pass


def speakers_snapshot(drama_id: int) -> dict:
    """{line id: speaker fields} as they are now, for apply_diarization_result."""
    return {ln.id: {f: db.line_value(ln, f) for f in ("speaker", "speaker_manual")}
            for ln in db.load_line_objects(drama_id)}


def make_apply_on_done(drama_id: int, expected_speakers: Optional[int] = None,
                       overwrite_manual: bool = False, min_speakers: Optional[int] = None,
                       max_speakers: Optional[int] = None,
                       speakers_at_start: Optional[dict] = None):
    """The on_done hook for a diarize_<drama_id> process job."""
    def _on_done(job_id, result):
        if isinstance(result, dict) and result.get("import_error"):
            import applog
            applog.get_logger().error(f"speaker detection for title {drama_id} could not "
                                      f"import a package: {result.pop('import_error')}")
        if isinstance(result, dict) and result.get("access_error"):
            import applog
            applog.get_logger().error(f"speaker detection for title {drama_id}: Hugging Face "
                                      f"refused the model: {result.pop('access_error')}")
        crash = result.pop(crash_retry.REASON_KEY, None) if isinstance(result, dict) else None
        fell_back = bool(crash or (result or {}).get("fell_back_to_cpu"))
        notice = (whisper_models.gpu_fallback_notice("Speaker detection", crash) if crash
                  else diarize.fallback_done_message((result or {}).get("fallback_kind")))
        background_jobs.update_progress(
            job_id, 0.97, (notice + " " if fell_back else "") + "Matching speakers to lines...")
        applied = apply_diarization_result(drama_id, result, expected_speakers, overwrite_manual,
                                           min_speakers=min_speakers, max_speakers=max_speakers,
                                           speakers_at_start=speakers_at_start)
        _record_run_speed(drama_id, result)
        if applied is False:
            return {"failed_reason": "empty"}
        from services import voice_clone_service
        voice_clone_service.start_auto_clips(drama_id)
        hint = (result or {}).get("speaker_count_hint")
        extras = {"speaker_count_hint": hint} if hint else {}
        backend_reason = (result or {}).get("backend_fallback_reason")
        if backend_reason:
            # Without this the finished job reads as a normal Nemotron run, and only the
            # saved turns' model name shows pyannote did the work.
            extras["backend_fallback"] = (f"Nemotron speaker detection didn't run, so pyannote was "
                                          f"used instead ({backend_reason}).")
        if fell_back:
            # Replaces the stored result so the finished job still says it.
            return {"device": "cpu", "gpu_fallback": notice, "device_notice": notice, **extras}
        if extras:
            return {"device": result.get("device"), **extras}
    return _on_done


def speaker_range(expected_speakers=None, min_speakers=None, max_speakers=None):
    """(min_speakers, max_speakers) for the chained speaker
    detection, each None when unset. Raises InvalidInputError for a bad
    range, or a range combined with an exact count (diarize.validate_speaker_hints)."""
    from diarization import diarize as diarize_module
    try:
        _num, lo, hi = diarize_module.validate_speaker_hints(
            expected_speakers, min_speakers, max_speakers)
    except ValueError as exc:
        raise InvalidInputError(str(exc)) from exc
    return lo, hi


def worker_options(min_speakers: Optional[int] = None,
                   max_speakers: Optional[int] = None) -> dict:
    """The options dict diarize.diarize_subprocess_worker takes: the
    persisted use_gpu setting and the speaker range."""
    return {"use_gpu": settings_service.get("use_gpu"),
            "backend": settings_service.get("speaker_model"),
            "min_speakers": min_speakers or None, "max_speakers": max_speakers or None}


def cpu_retry_args(args: tuple):
    """The worker's args for its CPU run after a native GPU crash, or None
    for a run that is already on the CPU."""
    audio_path, hf_token, num_speakers, options = args
    if not options.get("use_gpu"):
        return None
    return (audio_path, hf_token, num_speakers, {**options, "use_gpu": False})


def start_diarization_run(drama_id: int, expected_speakers: Optional[int] = None,
                          overwrite_manual: bool = False, confirm: bool = False,
                          min_speakers: Optional[int] = None,
                          max_speakers: Optional[int] = None) -> dict:
    """Starts a real background job to re-detect speakers from this
    drama's stored audio. The transcript text/timing are never touched;
    the on_done hook (apply_diarization_result) merges the resulting turns
    back onto the lines' speakers. Raises
    NotFoundError for an unknown drama id or if no audio is available,
    DependencyUnavailableError if no Hugging Face token is configured,
    ConflictError if a diarization job is already running for this drama.
    overwrite_manual=True lets the result replace hand-corrected speakers
    (destructive), so it needs confirm=True too, else InvalidInputError
    (HTTP 422). Default False keeps manual speakers.
    min_speakers/max_speakers: an optional speaker-count range
    for pyannote; InvalidInputError if min > max, either is below 1, or it
    is combined with an exact expected_speakers.
    Returns {"job_id": ...} -- poll it via the existing GET /api/jobs/
    {job_id}."""
    # Taken first, so a restart repeats the call as it was made.
    again = functools.partial(start_diarization_run, **locals())
    drama = ownership_service.require_drama(drama_id)

    if overwrite_manual and confirm is not True:
        raise InvalidInputError("overwrite_manual=true replaces speakers you corrected by hand "
                                "and needs confirm=true as well.")
    if overwrite_manual:
        ownership_service.require_acting_lines_edit()
    try:
        expected_speakers, min_speakers, max_speakers = diarize.validate_speaker_hints(
            expected_speakers, min_speakers, max_speakers)
    except ValueError as exc:
        raise InvalidInputError(str(exc)) from exc

    hf_token = settings_service.resolve_key("hf_token")
    if not hf_token and needs_pyannote():
        raise MissingKeyError("Hugging Face", kind="token")
    problem = speaker_detection_problem()
    if problem and problem[0] == "no_nemotron":
        raise DependencyUnavailableError(problem[1])

    audio_path = _drama_audio_path(drama_id, drama)
    if audio_path is None:
        # The drama itself exists (checked above) -- it just has no audio
        # yet, which is a well-formed request this record can't currently
        # satisfy (HTTP 400), not "the drama doesn't exist" (404).
        raise NoAudioError()

    job_id = f"diarize_{drama_id}"
    # start_process_job returns False without starting anything if this job
    # id is already running/queued: report it instead of silently no-opping.
    args = (audio_path, hf_token, expected_speakers or None,
            worker_options(min_speakers, max_speakers))
    # Speakers are applied only when a run finishes, so a stopped run left
    # nothing behind and a fresh start is clean.
    with gpu_guard.restartable(job_id, again):
        started = job_launch.start_process_job(
            job_id, diarize.diarize_subprocess_worker, args=args,
            cpu_retry_args=cpu_retry_args(args), gpu_touching=True, description=f"Diarization (title #{drama_id})",
            kill_whole_tree=True, start_method="spawn",
            on_done=make_apply_on_done(drama_id, expected_speakers, overwrite_manual,
                                       min_speakers, max_speakers,
                                       speakers_at_start=speakers_snapshot(drama_id)),
            run_settings=run_settings_service.for_diarize(
                expected_speakers, min_speakers, max_speakers, settings_service.get("use_gpu"),
                overwrite_manual=overwrite_manual), line_fields=("speaker", "speaker_manual"))
    if not started:
        raise ConflictError(f"A diarization job is already running for title {drama_id}.")
    return {"job_id": job_id}
