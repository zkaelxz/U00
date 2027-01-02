"""
services/transcribe_pipeline.py -- the in-process transcription pipeline:
given an audio path and the resolved options, produce segments and lines
(vocal separation, model load, VAD, decode, Qwen pass, realign, split).

It writes nothing to the database: transcribe_service starts the job and
applies the returned outcome. _transcribe_worker is the spawn target of the
transcribe process job, so it stays a top-level function with plain
arguments and starts its own process group first (Windows starts it in a
fresh interpreter that imports only this module).
"""
import contextlib
import contextvars
import dataclasses
import glob
import json
import os
import shutil
import tempfile
import threading
import time
import types
from typing import Optional

import asr_backend
import background_jobs
from jobs import process_worker
import core as core_module
import fuse_retime
import whisper_transcribe
import whisper_models
from whisper_hallucination import filter_hallucinated_segments
import long_line_split
import memory_headroom
import segment
import segment_splitting
import sensitivity_preset as presets
import storage
import whisper_hallucination
from asr_backend import coverage_warning
from core import Line
from image_ocr.ocr import DEFAULT_HARDSUB_INTERVAL_SEC
from line_alignment import align_transcript_to_timing, split_user_transcript
from whisper_transcribe import transcribe_for_timing
from diarization.diarize import select_device
from services import difficult_audio_service as difficult, settings_service, timing_settings_service
from services.qwen3_requirements_service import MISSING_VAD_MESSAGE as _MISSING_VAD_MESSAGE
from services.qwen3_requirements_service import import_failure_message
from services.transcribe_run_config import run_config
from services.transcribe_reporters import _ProcessReporter, _ThreadReporter  # noqa: F401 (re-exported)
from engine_backends.shared import redact_secrets

VAD_BACKENDS = ("qwen3_asr_vad", "qwen3_asr_long", "anime_whisper")


def _audio_duration_seconds(path) -> Optional[float]:
    """Best-effort audio length via ffprobe; None when it can't be read."""
    import media_inspect
    return media_inspect.duration_seconds(path, timeout=30)


# A running job never reports 100%: only completion does. When Qwen3-ASR
# re-transcribes after Whisper, Whisper's stage fills 0..QWEN_SPLIT and
# Qwen3's batches fill QWEN_SPLIT..RUNNING_MAX; otherwise Whisper's stage
# fills 0..RUNNING_MAX.
RUNNING_MAX = 0.99
# Where the long-line split starts within the transcription stage's slice
# (a fraction of that slice's end), so its per-segment progress has room to move.
REALIGN_START = 0.9
QWEN_SPLIT = 0.85
# Carries a segment's mean word probability through the split to each piece cut from it.
_SEGMENT_WORD_PROB = "_segment_word_prob"


# Fixed sentences, never the ImportError text: that names a module and reads
# as a crash. The Diagnostics page is where the install button is.
MISSING_TRANSCRIPTION_MESSAGE = "Transcription isn't installed yet. Open Diagnostics to install it."
# Hard-subtitle reading is OCR, not speech recognition: saying "Transcription isn't installed"
# would send the user to install Whisper while the missing piece is an OCR package.
MISSING_OCR_MESSAGE = "Reading on-screen text needs an OCR package that isn't installed yet. Open Diagnostics to install one."


def _usable_confidence(value) -> Optional[float]:
    """A segment's confidence as stored, or None when a resumed checkpoint holds something else."""
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and 0.0 <= value <= 1.0
    return float(value) if ok else None


def missing_package_outcome(message: str = MISSING_TRANSCRIPTION_MESSAGE) -> dict:
    """The pipeline outcome for a run that could not start for a missing package."""
    return {"failed_reason": "dependency_missing", "detail": message}


def _transcribe_worker(audio_path, transcript_mode, transcript_text, source_language,
                       chinese_script, whisper_size, beam_size, min_silence_ms, vad_threshold,
                       separate_vocals_first, separation_backend, realign_long_segments,
                       whisper_fast_mode, use_groq, initial_prompt, use_gpu, asr_backend_choice,
                       alignment_method, local_model_path, qwen_batch_size, vad_refine_timing,
                       mixed_languages, hallucination_silence_sec, min_pause_sec, repeat_guard,
                       split_by_sentences, sensitivity_preset, voice_detector, qwen_prompt,
                       timing, start_at, checkpoint, scratch_dir, result_queue):
    """Process-job target, started with spawn on every platform (top level
    and plain arguments only, so it pickles; nothing here may depend on
    state set up in the parent process after import): runs the pipeline for
    an audio transcript_mode and
    puts ("ok", outcome) -- the plain dict _apply_transcription takes -- or
    ("error", type name, redacted message). Writes nothing to the database.
    Every temp file goes under scratch_dir, which the parent removes however
    the run ends. The Groq key is read from the environment here, never
    passed in.

    Not covered by scratch_dir: model downloads go to their own caches. A
    cancel during audio-separator's first download of its model leaves a
    truncated file there (the library writes straight to the final path and
    skips a file that exists), and loading it fails on the next run until
    that file is deleted."""
    process_worker.start_own_process_group()
    try:
        os.makedirs(scratch_dir, exist_ok=True)
        tempfile.tempdir = scratch_dir
        groq_api_key = settings_service.resolve_key("groq") if use_groq else None
        rep = _ProcessReporter(result_queue)
        if start_at:
            audio_path = _cut_from_start(audio_path, start_at, scratch_dir)
            if audio_path is None:
                result_queue.put(("ok", {"failed_reason": "no_lines", "stage_summary": ""}))
                return
        lev = difficult.prepare(rep, audio_path, scratch_dir, transcript_mode,
                                asr_backend_choice, use_groq, mixed_languages, timing)
        outcome = _transcribe_pipeline(
            rep, lev.audio_path, transcript_mode, transcript_text,
            source_language, chinese_script, whisper_size, beam_size, min_silence_ms,
            vad_threshold, separate_vocals_first, separation_backend, realign_long_segments,
            whisper_fast_mode, use_groq, groq_api_key, initial_prompt, use_gpu,
            asr_backend_choice, alignment_method, local_model_path=local_model_path,
            qwen_batch_size=qwen_batch_size, vad_refine_timing=vad_refine_timing,
            mixed_languages=mixed_languages, vocals_work_dir=scratch_dir,
            hallucination_silence_sec=hallucination_silence_sec, min_pause_sec=min_pause_sec,
            repeat_guard=repeat_guard, split_by_sentences=split_by_sentences,
            sensitivity_preset=sensitivity_preset, voice_detector=voice_detector,
            qwen_prompt=qwen_prompt, timing=lev.timing, checkpoint=checkpoint)
        outcome = lev.annotate(outcome)
        if start_at:
            _shift_outcome(outcome, start_at)
        result_queue.put(("ok", outcome))
    except memory_headroom.HeadroomError as exc:
        # Its message is written for the user; the type name in front of it is not.
        result_queue.put(("ok", {"failed_reason": "headroom", "detail": redact_secrets(str(exc)),
                                 "vram_need_mb": exc.vram_need_mb}))
    except ImportError as exc:
        # The user sees the fixed sentence; the server log keeps which import
        # failed, since a broken install (a DLL that won't load) reads the same.
        result_queue.put(("ok", {**missing_package_outcome(),
                                 "import_error": whisper_models.short_reason(exc)}))
    except PermissionError:
        # A file made before the background service was switched on can lack
        # the service account's access; the raw traceback names only a path.
        result_queue.put(("ok", {"failed_reason": "media_unreadable"}))
    except Exception as exc:
        result_queue.put(process_worker.error_item(exc))

# A wav with no samples is still this big.
_WAV_HEADER_BYTES = 128


def _cut_from_start(audio_path, start_at, scratch_dir):
    """The audio from `start_at` seconds on, as a wav in scratch_dir, or None when nothing is left.
    The run hears only this cut, so a long intro costs no decoding, voice detection or
    separation time; _shift_outcome puts the times back on the original timeline."""
    import audio_extract
    cut = os.path.join(scratch_dir, "from_start.wav")
    try:
        audio_extract.extract_audio_slice(audio_path, start_at, start_at + 365 * 86400.0, cut,
                                          timeout=audio_extract.EXTRACT_AUDIO_TIMEOUT_SECONDS)
    except audio_extract.FfmpegError:
        return None   # an offset past the end can make ffmpeg fail instead of writing an empty file
    return cut if os.path.getsize(cut) > _WAV_HEADER_BYTES else None


def _shift_word_timings(payload, seconds):
    """A stored word_timings value with every word `seconds` later (it holds milliseconds)."""
    if not isinstance(payload, str):
        return payload
    try:
        data = json.loads(payload)
        for row in data["w"]:
            row[2] += round(seconds * 1000)
            row[3] += round(seconds * 1000)
        return json.dumps(data, separators=(",", ":"))
    except (ValueError, KeyError, TypeError, IndexError):
        return None


def _shift_outcome(outcome, seconds) -> None:
    """Moves the lines and segments of a run made on audio cut `seconds` into the file back to
    the original timeline. The outcome's audio_path stays the cut, which only supplies a length."""
    if outcome.get("failed_reason"):
        return
    for key in ("segments", "dropped_segments"):
        if outcome.get(key) is not None:
            outcome[key] = [_shift_segment(seg, seconds) for seg in outcome[key]]
    if outcome.get("lines") is not None:
        outcome["lines"] = [dataclasses.replace(ln, start=ln.start + seconds, end=ln.end + seconds,
                                                word_timings=_shift_word_timings(ln.word_timings, seconds))
                            for ln in outcome["lines"]]


def _shift_segment(seg, seconds):
    out = {**seg, "start": seg["start"] + seconds, "end": seg["end"] + seconds}
    if "words" in seg:
        out["words"] = [{**w, "start": w["start"] + seconds, "end": w["end"] + seconds} for w in seg["words"]]
    return out


_move_into_place = storage.move_into_place

# Separated vocals this much shorter or longer than the audio are not a finished
# separation of it (a run killed while writing them directly), so they are redone.
_VOCALS_LENGTH_SLACK_SECONDS = 1.0


def _to_speech_format(separated):
    """The separated vocals as the 16 kHz mono wav the audio itself is stored as,
    beside them; the separator's own 44.1 kHz stereo file is removed. Whisper
    resamples to that anyway, and decoding the 5x larger file took about 100 s
    longer on a two-hour stream. A failed conversion keeps the separator's file,
    which every reader still takes, only slower."""
    import audio_extract
    small = os.path.join(os.path.dirname(separated) or ".", ".speech-" + os.path.basename(separated))
    try:
        audio_extract.extract_audio_from_video(separated, small)
    except (audio_extract.FfmpegError, audio_extract.FfmpegTimeout, OSError):
        with contextlib.suppress(OSError):
            os.remove(small)
        return separated
    os.remove(separated)
    return small


def _reusable_vocals(vocals_path, audio_path) -> bool:
    """True when an earlier run's vocals.wav beside the audio is a complete
    separation of this audio, so a re-run need not separate again (minutes on
    a long stream). Newer than the audio by its modified and creation/change
    time, as rehear_audio_path requires, since a copied-in replacement can
    keep its old modified time."""
    try:
        audio = os.stat(audio_path)
        if os.path.getmtime(vocals_path) < max(audio.st_mtime, audio.st_ctime):
            return False
    except OSError:
        return False
    vocals_seconds = _audio_duration_seconds(vocals_path)
    audio_seconds = _audio_duration_seconds(audio_path)
    return (vocals_seconds is not None and audio_seconds is not None
            and abs(vocals_seconds - audio_seconds) <= _VOCALS_LENGTH_SLACK_SECONDS)


def _tuning_for_preset(tuning, backend, preset):
    """The speech-detection backends use their own threshold, not the title's VAD
    threshold, so the Sensitive preset (also set by Difficult audio) must lower theirs
    too: Silero scores quiet or shouted speech below 0.5 and drops it. A threshold
    changed in Settings wins, as the title's own does."""
    if (backend in VAD_BACKENDS and preset == presets.SENSITIVE
            and tuning.vad_threshold == presets.DEFAULT_VAD_THRESHOLD):
        return tuning._replace(vad_threshold=presets.SENSITIVE_VAD_THRESHOLD)
    return tuning


class _PipelineRun:
    """One _transcribe_pipeline call: the options, the state the stages share
    and one method per stage. A stage method returns a failure outcome dict
    to stop the run, or None to carry on."""

    def __init__(self, rep, o):
        self.rep = rep
        self.o = o
        self.audio_path: str = o.audio_path
        self.tuning = (timing_settings_service.asr_tuning(o.timing) if o.timing is not None
                       else asr_backend.DEFAULT_TUNING)
        self.tuning = _tuning_for_preset(self.tuning, o.asr_backend_choice, o.sensitivity_preset)
        self.gpu_fallback_msg = []
        self.whisper_clock = {}
        self.stage_seconds = {}
        self.word_align_error = None
        self.forced_align_error = None
        self.coverage_msg = None
        self.stage_counts = {}
        self.detector_notices = []
        self.coarse_whisper_timing = False
        self.groq_usage = None
        self.units_recorded = 0
        self.device_msg = ""
        self.device_suffix = ""
        # The other backends, and a supplied transcript, bring their own lines.
        self.sentence_lines = (o.split_by_sentences and o.transcript_mode == "whisper"
                               and o.asr_backend_choice in ("whisper", "qwen3_asr"))
        self.vad_run = o.transcript_mode == "whisper" and o.asr_backend_choice in VAD_BACKENDS
        # Where each Qwen3 model actually loaded ("Qwen3-ASR" -> "GPU"|"CPU"), so
        # a busy CPU is told apart from a silent GPU fallback.
        self.qwen_device = {}
        self.fallback_tasks = []
        self.vad_ticker = None
        self.vad_percent = False
        self.anime_run = o.asr_backend_choice == "anime_whisper"
        self.vad_engine_task, self.vad_engine_name = (
            ("Anime-whisper", "anime-whisper") if self.anime_run else ("Qwen3-ASR", "Qwen3-ASR"))
        self.sep_ticker = None
        self.sep_device = ""
        self.segments = None
        self.dropped = []
        self.lines = None
        self.raw_backend = self.raw_model = self.raw_mode = None
        self.transcribe_started = 0.0
        qwen_run = o.transcript_mode == "whisper" and o.asr_backend_choice == "qwen3_asr"
        # Groq and the Qwen3-on-Whisper-segments backend transcribe a whole
        # file in one language, so only the local Whisper path switches.
        self.mixed_whisper_run = (o.mixed_languages and o.transcript_mode == "whisper"
                                  and o.asr_backend_choice == "whisper" and not o.use_groq)
        self.stage_max = QWEN_SPLIT if qwen_run else RUNNING_MAX
        self.step_label = " (step 1 of 2)" if qwen_run else ""

    def run(self) -> dict:
        with whisper_hallucination.recording_drops() as self.dropped:
            if self.o.transcript_mode == "hardsub_ocr":
                failed = self._read_hardsub_captions()
            else:
                failed = self._transcribe_audio()
        if failed:
            return failed
        if self.qwen_device and not self.device_msg:
            self.device_msg = ", ".join(f"{task} on {label}"
                                        for task, label in self.qwen_device.items())
        whisper_models.release_gpu_models()
        return self._outcome()

    def _qwen_on_fallback(self, task, exc):
        self.gpu_fallback_msg.append(whisper_models.short_reason(exc))
        self.fallback_tasks.append(task)

    def _qwen_on_device(self, task, label):
        self.qwen_device[task] = label

    def _read_hardsub_captions(self):
        o, rep = self.o, self.rep
        from image_ocr import hardsub_ocr
        hardsub_info = {}
        self.segments = hardsub_ocr.extract_hardsub_subtitles(
            o.video_path, language=o.source_language, sample_interval=o.hardsub_interval,
            ocr_backend=o.hardsub_ocr_backend, chinese_script=o.chinese_script,
            tesseract_cmd=o.tesseract_cmd, job_id=rep.job_id, info=hardsub_info,
            cancel_check=rep.raise_if_cancelled, claude_reader=o.claude_reader,
            progress_cb=lambda frac: rep.progress(
                frac, f"Reading captions from video... {frac * 100:.0f}%"))
        if not self.segments:
            stopped = hardsub_info.get("stopped")
            return {"failed_reason": "claude_read", "detail": stopped} if stopped else {"failed_reason": "no_text"}
        # OCR already produces real per-cue timing straight from the video --
        # no separate alignment step needed, same reasoning as the Whisper-
        # text-override branch below, just sourced from captions.
        self.lines = [Line(idx=i, start=seg["start"], end=seg["end"], zh=seg["text"])
                      for i, seg in enumerate(self.segments) if seg["text"].strip()]
        self.raw_backend, self.raw_mode = "hardsub_ocr", "hardsub_ocr"
        self.raw_model = hardsub_info.get("model") or hardsub_info.get("backend", o.hardsub_ocr_backend)
        dropped = hardsub_info.get("dropped_frames", 0)
        dropped_msg = (f"{dropped} sampled frame{'s' if dropped != 1 else ''} timed out while "
                       "reading and may be missing captions." if dropped else None)
        self.coverage_msg = " ".join(filter(None, [hardsub_info.get("note"), dropped_msg])) or None
        return None

    def _transcribe_audio(self):
        o, rep = self.o, self.rep
        if o.separate_vocals_first:
            failed = (self._separate_beside_whisper_load() if self._can_load_beside_separation()
                      else self._separate_vocals())
            if failed:
                return failed
        if rep.cancelled():
            return {"failed_reason": "cancelled"}
        if self.vad_run:
            failed = self._transcribe_with_vad_backend()
        elif o.use_groq:
            failed = self._transcribe_with_groq()
        else:
            failed = self._transcribe_with_whisper()
        if failed:
            return failed
        if self.segments is None:
            raise RuntimeError("the ASR stage finished without a segment list")

        self.stage_counts["ASR output (after voice detection and its text filters)"] = len(
            self.segments)
        if not self.segments:
            return {"failed_reason": "no_lines", "stage_summary": _stage_summary(self.stage_counts)}

        # Only a Whisper transcript carries the notice; a supplied one is aligned below.
        if self.coarse_whisper_timing and o.transcript_mode == "whisper" and not rep.cancelled():
            self.segments = _refine_without_word_timestamps(
                self.segments, self.audio_path, o.source_language, o.use_gpu, rep,
                self.qwen_device, self._qwen_on_fallback, self.detector_notices,
                self.mixed_whisper_run, self.stage_max)

        if (o.realign_long_segments and not self.vad_run and not self.mixed_whisper_run
                and not rep.cancelled()):
            failed = self._realign_long_segments()
            if failed:
                return failed

        if o.transcript_mode == "whisper":
            return self._lines_from_whisper()
        return self._lines_from_user_transcript()

    def _sep_message(self, frac):
        where = f" {self.sep_device}" if self.sep_device else ""
        return f"Separating vocals{where}, {frac * 100:.0f}%"

    def _sep_event(self, event, value):
        if self.sep_ticker:
            self.sep_ticker.stop()
            self.sep_ticker = None
        if event == "loading":
            # The model download/load cannot report progress.
            self.sep_ticker = self.rep.stage(
                "Loading the vocal separation model (downloads on first use)").start()
        elif event == "device":
            self.sep_device = _separation_device_label(value)
            self.rep.progress(0.0, self._sep_message(0.0))

    def _can_load_beside_separation(self) -> bool:
        """Whisper can load while the vocals are separated, which takes seconds to minutes
        that the load would otherwise add after it: only a model already on disk (a download
        reports its own progress, in order) and only when memory holds both models."""
        o = self.o
        # Only in a worker process: a force stop kills it, while a side thread in a thread job
        # would skip the job thread's stop and re-run guards and keep writing to the record.
        if self.vad_run or o.use_groq or not isinstance(self.rep, _ProcessReporter):
            return False
        vocals_path = os.path.join(os.path.dirname(self.audio_path), "vocals.wav")
        if _reusable_vocals(vocals_path, self.audio_path):
            return False
        if not (o.local_model_path or whisper_models.is_whisper_model_cached(o.whisper_size)):
            return False
        if not memory_headroom.fits_beside_separation("whisper", o.local_model_path or o.whisper_size,
                                                      bool(o.use_gpu)):
            return False
        if o.use_gpu:
            # The separator brings torch and its own CUDA libraries; loaded first, as before this
            # overlap, so Whisper's CUDA runtime never takes their place (Windows reuses a DLL
            # already loaded under the same name).
            try:
                import torch  # noqa: F401
            except Exception:
                return False
        return True

    def _separate_beside_whisper_load(self):
        """Separates on a side thread while Whisper loads on this one. Not the other way round:
        a CTranslate2 model's CUDA state belongs to the thread that built it, and once that
        thread ends, using or freeing the model crashes the process (an access violation)."""
        o = self.o
        outcome = {}

        def separate():
            try:
                outcome["failed"] = self._separate_vocals()
            except BaseException as exc:
                outcome["error"] = exc

        thread = threading.Thread(target=contextvars.copy_context().run, args=(separate,),
                                  name="vocal-separation", daemon=True)
        thread.start()
        try:
            whisper_models.load_whisper_model(o.whisper_size, use_gpu=o.use_gpu,
                                              local_model_path=o.local_model_path)
        except Exception:
            pass  # the load after the separation tries again and reports the error
        finally:
            thread.join()
        error = outcome.get("error")
        if error is not None and not isinstance(error, memory_headroom.HeadroomError):
            whisper_models.release_gpu_models()
            raise error
        info = whisper_models.get_whisper_device_info(o.whisper_size, use_gpu=o.use_gpu,
                                                      local_model_path=o.local_model_path)
        # A GPU load that fell back to the CPU beside the separation must not stand for the
        # run: alone on the card it would have fit.
        if o.use_gpu and info.get("gpu_error"):
            whisper_models.forget_whisper_model(o.whisper_size, use_gpu=o.use_gpu,
                                                local_model_path=o.local_model_path)
        failed = outcome.get("failed")
        if failed or error is not None:
            whisper_models.release_gpu_models()   # free the early model
        # The memory check rests on estimates: a separation that failed or was refused memory
        # beside the early model gets one more try alone, as it would have run before.
        if error is not None or (failed and failed.get("failed_reason") == "vocal_separation"):
            failed = self._separate_vocals()
        return failed

    def _separate_vocals(self):
        o, rep = self.o, self.rep
        import audio_preprocess
        vocals_path = os.path.join(os.path.dirname(self.audio_path), "vocals.wav")
        if _reusable_vocals(vocals_path, self.audio_path):
            rep.progress(0.0, "Using the vocals separated on an earlier run")
            self.audio_path = vocals_path
            return None
        rep.progress(0.0, "Separating vocals from background music...")
        separate_started = time.monotonic()
        try:
            separated = audio_preprocess.separate_vocals(
                self.audio_path, os.path.join(o.vocals_work_dir, "vocals.wav")
                if o.vocals_work_dir else vocals_path, backend=o.separation_backend,
                progress_cb=lambda frac: rep.progress(frac, self._sep_message(frac)),
                cancel_check_cb=rep.cancelled,
                use_gpu=o.use_gpu, event_cb=self._sep_event)
        except audio_preprocess.VocalSeparationCancelled:
            return {"failed_reason": "cancelled"}
        except audio_preprocess.VocalSeparationError as exc:
            return {"failed_reason": "vocal_separation", "detail": str(exc)}
        finally:
            if self.sep_ticker:
                self.sep_ticker.stop()
        separated = _to_speech_format(separated)
        self.stage_seconds["separate"] = time.monotonic() - separate_started
        if os.path.abspath(separated) != os.path.abspath(vocals_path):
            _move_into_place(separated, vocals_path)
            separated = vocals_path
        self.audio_path = separated
        return None

    def _vad_set_stage(self, text):
        if self.vad_ticker:
            self.vad_ticker.stop()
        self.vad_ticker = self.rep.stage(text).start()

    def _on_vad_device(self, task, label):
        self._qwen_on_device(task, label)
        # The model load ends the loading stage; until the first percent the
        # stage text says where the work runs.
        if task == self.vad_engine_task and self.vad_ticker and not self.vad_percent:
            self._vad_set_stage(f"Transcribing with {self.vad_engine_name} on {label} "
                                "(no percent until the first batch finishes)")

    def _vad_progress(self, frac):
        o = self.o
        self.vad_percent = True
        if self.vad_ticker is None:
            raise RuntimeError("Qwen3-ASR reported progress before its stage started")
        self.vad_ticker.stop()
        frac = min(max(frac, 0.0), 1.0)
        if ((o.vad_refine_timing or o.asr_backend_choice == "qwen3_asr_long")
                and not o.mixed_languages and not self.anime_run and frac > 0.9):
            # The backend gives the last tenth to the forced aligner.
            where = self.qwen_device.get("Qwen3 forced alignment")
            message = ("Aligning timing with the Qwen3 forced aligner"
                       f"{f' on {where}' if where else ''}... {frac * 100:.0f}%")
        else:
            where = self.qwen_device.get(self.vad_engine_task)
            message = (f"Transcribing with {self.vad_engine_name}"
                       f"{f' on {where}' if where else ''}... {frac * 100:.0f}%")
        self.rep.progress(frac * RUNNING_MAX, message)

    def _transcribe_with_vad_backend(self):
        """No Whisper: the speech detector draws the boundaries and Qwen3-ASR
        writes the text."""
        o, rep = self.o, self.rep
        if rep.cancelled():
            return {"failed_reason": "cancelled"}
        self._vad_set_stage("Loading audio (CPU)")
        import vad_segments
        try:
            self.segments = asr_backend.get_backend(o.asr_backend_choice).transcribe(
                self.audio_path, o.source_language, use_gpu=o.use_gpu, batch_size=o.qwen_batch_size,
                progress_cb=self._vad_progress, cancel_check=rep.raise_if_cancelled,
                refine_timing=o.vad_refine_timing, mixed_languages=o.mixed_languages,
                stage_cb=self._vad_set_stage, on_device=self._on_vad_device,
                on_gpu_fallback=self._qwen_on_fallback, detector=o.voice_detector,
                on_notice=self.detector_notices.append, prompt=o.qwen_prompt, tuning=self.tuning,
                **({"fixed_window_s": difficult.FIXED_WINDOW_S}
                   if (o.timing or {}).get(difficult.FIXED_WINDOWS) else {}),
                # Only anime-whisper takes it; the Qwen3 backends have no decode penalties.
                **({"repeat_guard": o.repeat_guard} if self.anime_run else {}))
        except vad_segments.VadNotInstalledError:
            return {"failed_reason": "dependency_missing",
                    "detail": _MISSING_VAD_MESSAGE}
        except ImportError as exc:
            return missing_package_outcome(import_failure_message(exc))
        except whisper_models.ModelDownloadError as exc:
            return {"failed_reason": "model_download", "detail": redact_secrets(str(exc))}
        except ValueError as exc:
            return {"failed_reason": "anime_whisper" if self.anime_run else "qwen3_asr",
                    "detail": redact_secrets(str(exc))}
        except background_jobs.JobCancelled:
            whisper_models.release_gpu_models()
            raise
        finally:
            if self.vad_ticker:
                self.vad_ticker.stop()
        return None

    def _transcribe_with_groq(self):
        o, rep = self.o, self.rep
        rep.progress(0.0, "Transcribing via Groq's cloud API...")
        # Billed by audio length; the parent writes the usage row (a worker
        # process must not read the database).
        self.groq_usage = {"seconds": _audio_duration_seconds(self.audio_path) or 0.0,
                           "failed": True}
        try:
            self.segments = whisper_transcribe.transcribe_with_groq(
                self.audio_path, o.source_language, o.groq_api_key,
                progress_cb=lambda frac: rep.progress(
                    min(frac, 1.0) * self.stage_max,
                    f"Transcribing via Groq's cloud API{self.step_label}... {frac * 100:.0f}%"))
        except whisper_transcribe.GroqTranscriptionError as exc:
            # Raw text stays in the in-memory result (as for vocal
            # separation and model download here); jobs_service.
            # project_result redacts "detail" before it is returned or
            # mirrored to job_records.
            return {"failed_reason": "groq", "detail": str(exc), "groq_usage": self.groq_usage}
        self.groq_usage["failed"] = False
        return None

    def _transcribe_with_whisper(self):
        o = self.o
        try:
            self._load_whisper_model()
            self.transcribe_started = time.monotonic()
            self.segments = (self._decode_mixed_languages() if self.mixed_whisper_run
                             else self._decode_whisper())
            self.coarse_whisper_timing = not whisper_models.supports_word_timestamps(o.whisper_size)
            # Not recorded for the speed estimate: a per-span detection run is slower.
            if "t" in self.whisper_clock and not self.mixed_whisper_run:
                self.whisper_clock["work"] = time.monotonic() - self.whisper_clock["t"]
                self.stage_seconds["transcribe"] = self.whisper_clock["work"]
        except whisper_models.ModelDownloadError as exc:
            return {"failed_reason": "model_download", "detail": str(exc)}
        except background_jobs.JobCancelled:
            whisper_models.release_gpu_models()   # hand the VRAM back on a cancel too
            raise
        return None

    def _load_whisper_model(self):
        o, rep = self.o, self.rep
        model_cached = bool(o.local_model_path) or whisper_models.is_whisper_model_cached(
            o.whisper_size)
        # Loaded here (cached in core, so transcribe_for_timing reuses
        # it) so the download/load phase and the device actually
        # chosen are visible instead of "Starting..." for minutes.
        load_started = time.monotonic()
        with rep.stage(_model_loading_message(o.whisper_size, model_cached)):
            whisper_models.load_whisper_model(o.whisper_size, use_gpu=o.use_gpu,
                                              local_model_path=o.local_model_path)
        self.stage_seconds["load"] = time.monotonic() - load_started
        rep.raise_if_cancelled()
        device_info = whisper_models.get_whisper_device_info(
            o.whisper_size, use_gpu=o.use_gpu, local_model_path=o.local_model_path)
        self.device_msg = whisper_models.describe_whisper_device(device_info)
        # The model fell back to CPU while loading, before any
        # inference could fail: say so in the result too.
        if device_info.get("gpu_error"):
            self.gpu_fallback_msg.append(device_info["gpu_error"])
        self.device_suffix = f" ({self.device_msg})" if self.device_msg else ""
        rep.progress(0.0, f"Transcribing... listening for the first speech, the percent starts then "
                          f"(a long quiet intro can take minutes; Start at skips it){self.device_suffix}")

    def _whisper_progress(self, frac):
        # The clock starts at the first percent: model download and
        # load are not transcription speed.
        if frac > 0 and "t" not in self.whisper_clock:
            self.whisper_clock.update(t=time.monotonic(), p=min(frac, 1.0))
            # faster-whisper decodes and runs VAD lazily before its
            # first segment, so that wait is the best "decode and VAD" reading.
            self.stage_seconds["decode_vad"] = self.whisper_clock["t"] - self.transcribe_started
        self.rep.raise_if_cancelled()
        self.rep.progress(min(frac, 1.0) * self.stage_max,
                          f"Transcribing{self.step_label}... {frac * 100:.0f}%{self.device_suffix}")

    def _on_whisper_gpu_fallback(self, exc):
        self.gpu_fallback_msg.append(whisper_models.short_reason(exc))

    def _decode_mixed_languages(self):
        o = self.o
        import mixed_language
        return mixed_language.transcribe_mixed_whisper(
            self.audio_path, o.source_language, o.whisper_size, use_gpu=o.use_gpu,
            local_model_path=o.local_model_path, initial_prompt=o.initial_prompt,
            beam_size=o.beam_size, on_gpu_fallback=self._on_whisper_gpu_fallback,
            progress_cb=self._whisper_progress, cancel_check=self.rep.raise_if_cancelled,
            repeat_guard=o.repeat_guard, sensitivity_preset=o.sensitivity_preset)

    def _record_unit(self, segments):
        # Unit ids continue after the resumed ones; the loader refuses a set that doubles back.
        cp = self.o.checkpoint
        self.rep.checkpoint_unit(cp["scope"], cp["resumed_units"] + self.units_recorded, segments)
        self.units_recorded += 1

    def _decode_whisper(self):
        o, tuning = self.o, self.tuning
        cp = o.checkpoint
        return transcribe_for_timing(
            self.audio_path, o.whisper_size, language=o.source_language, use_gpu=o.use_gpu,
            local_model_path=o.local_model_path, hf_token=None,
            initial_prompt=o.initial_prompt, chinese_script=o.chinese_script,
            beam_size=o.beam_size,
            min_silence_duration_ms=(tuning.sentence_min_silence_ms
                                     if self.sentence_lines else o.min_silence_ms),
            vad_threshold=o.vad_threshold,
            on_gpu_fallback=self._on_whisper_gpu_fallback,
            progress_cb=self._whisper_progress, on_notice=self.detector_notices.append,
            fast_mode=o.whisper_fast_mode,
            hallucination_silence_sec=o.hallucination_silence_sec,
            repeat_guard=o.repeat_guard, sensitivity_preset=o.sensitivity_preset,
            filter_hallucination_repeats=tuning.repeat_min_repeats,
            stock_isolation_sec=tuning.stock_isolation_sec,
            resume_segments=cp and cp["segments"], on_unit=(cp and cp["record"] and self._record_unit) or None,
            **difficult.whisper_kwargs(o.timing))

    def _realign_long_segments(self):
        o, rep, tuning = self.o, self.rep, self.tuning
        import word_align
        align_started = time.monotonic()
        try:
            # The ticker covers the model load and the first segment, which
            # report nothing; the first finished segment hands over to real progress.
            align_ticker = rep.stage("Splitting long merged lines",
                                     frac=self.stage_max * REALIGN_START).start()

            def _align_progress(done, total):
                align_ticker.stop()
                rep.progress(
                    self.stage_max * (REALIGN_START + (1 - REALIGN_START) * done / total),
                    f"Splitting long merged lines: {done} of {total}")

            try:
                self.segments = word_align.realign_oversized_segments(
                    self.segments, self.audio_path, o.source_language,
                    chinese_script=o.chinese_script,
                    # The job already holds a GPU slot (gpu_touching); use_gpu is the
                    # user's choice, so a CPU-only run never touches CUDA.
                    device=select_device(o.use_gpu),
                    min_duration_to_realign=tuning.realign_min_seconds,
                    min_pause_seconds=tuning.realign_pause_seconds,
                    progress_cb=_align_progress, cancel_check=rep.cancelled)
            finally:
                align_ticker.stop()
        except word_align.WordAlignError as exc:
            self.word_align_error = str(exc)
        self.stage_seconds["align"] = time.monotonic() - align_started
        # The segments already split are kept in `segments`; the job as a
        # whole still ends cancelled, like a cancel in any other stage.
        if rep.cancelled():
            whisper_models.release_gpu_models()
            return {"failed_reason": "cancelled"}
        return None

    def _lines_from_whisper(self):
        o, rep = self.o, self.rep
        self.raw_backend, self.raw_model, self.raw_mode = "whisper", o.whisper_size, "whisper"
        if self.vad_run:
            self.raw_backend, self.raw_model = o.asr_backend_choice, self.vad_engine_task
        elif o.asr_backend_choice == "qwen3_asr":
            if rep.cancelled():
                return {"failed_reason": "cancelled"}
            failed = self._retranscribe_with_qwen()
            if failed:
                return failed
            self.raw_backend, self.raw_model = "qwen3_asr", "Qwen3-ASR"
        self._retime_starts()
        duration = _audio_duration_seconds(self.audio_path)
        self.segments = segment_splitting.sanitize_segment_times(self.segments or [], duration)
        self._convert_to_simplified()
        self.lines = self._split_into_lines()
        self.stage_counts["lines after splitting long segments"] = len(self.lines)
        self.coverage_msg = " ".join(self.detector_notices + [coverage_warning(
            self.segments, duration,
            qwen3_asr=self.raw_backend == "qwen3_asr") or ""]).strip() or None
        return None

    def _retime_starts(self):
        """Chinese and Japanese lines that Whisper wrote (or Qwen3-ASR wrote on Whisper's segments, or Groq) get their
        starts checked against the speech. The detector-driven Qwen3 engines draw their own boundaries
        from the speech, a mixed-language run has spans in other languages, and a supplied transcript
        is aligned elsewhere, so none of those come here."""
        o, rep = self.o, self.rep
        if (not (o.timing or {}).get("fuse_retime") or o.source_language not in fuse_retime.LANGUAGES
                or o.transcript_mode != "whisper" or self.vad_run or self.mixed_whisper_run
                or not self.segments or rep.cancelled()):
            return
        started = time.monotonic()
        # The run's own top slice, not Whisper's: after Qwen3-ASR's step 2 the bar is already there.
        start = RUNNING_MAX * REALIGN_START

        def progress(frac, text):
            rep.progress(start + (RUNNING_MAX - start) * frac, text)

        self.segments, note, stats = fuse_retime.run(
            self.segments, self.audio_path, use_gpu=o.use_gpu, cancel_check=rep.raise_if_cancelled,
            stage=lambda text: rep.stage(text, frac=start).start(),
            progress=progress, on_device=lambda label: self.qwen_device.__setitem__("FuseAlign timing", label),
            on_gpu_fallback=lambda exc: self._qwen_on_fallback("FuseAlign timing", exc),
            release=whisper_models.release_gpu_models)
        self.stage_seconds["retime"] = time.monotonic() - started
        if note:
            self.detector_notices.append(note)
        elif stats:
            self.stage_counts["line starts moved by FuseAlign"] = stats["moved"]

    def _convert_to_simplified(self):
        """Whisper only sees the script hint in its first window and drifts to Traditional
        later, so a Simplified title is converted here whatever the recognizer wrote.
        Traditional is left alone: s2t cannot choose between characters that share a
        Simplified form. Without OpenCC (optional) the lines stay as written; a notice would
        mark every such run partial."""
        o = self.o
        if o.source_language != "zh" or o.chinese_script != "simplified" or not self.segments:
            return
        try:
            convert = segment.opencc_t2s().convert
        except ImportError:
            return
        self.segments = [
            {**seg, "text": convert(seg["text"]),
             **({"words": [{**w, "word": convert(w["word"])} for w in seg["words"]]}
                if seg.get("words") else {})}
            for seg in self.segments]

    def _retranscribe_with_qwen(self):
        """Timing stays Whisper's VAD segments; only the text is replaced
        (asr_backend.py's module docstring explains why)."""
        o, rep = self.o, self.rep
        whisper_models.release_whisper_models()
        qwen_ticker = rep.stage(
            "Re-transcribing with Qwen3-ASR (step 2 of 2; no percent until "
            "the first batch finishes)", frac=QWEN_SPLIT).start()

        def _qwen_progress(frac):
            # The first finished batch ends the no-percent phase; the
            # ticker would otherwise overwrite the message.
            qwen_ticker.stop()
            rep.raise_if_cancelled()
            where = self.qwen_device.get("Qwen3-ASR")
            rep.progress(
                QWEN_SPLIT + min(max(frac, 0.0), 1.0) * (RUNNING_MAX - QWEN_SPLIT),
                f"Re-transcribing with Qwen3-ASR (step 2 of 2)... {frac * 100:.0f}%"
                f"{f' (on {where})' if where else ''}")

        try:
            self.segments = asr_backend.Qwen3ASRBackend().transcribe(
                self.audio_path, o.source_language, whisper_segments=self.segments,
                use_gpu=o.use_gpu, batch_size=o.qwen_batch_size, progress_cb=_qwen_progress,
                on_device=self._qwen_on_device, on_gpu_fallback=self._qwen_on_fallback,
                prompt=o.qwen_prompt)
        except ImportError as exc:
            return missing_package_outcome(import_failure_message(exc))
        except whisper_models.ModelDownloadError as exc:
            return {"failed_reason": "model_download", "detail": redact_secrets(str(exc))}
        except ValueError as exc:
            return {"failed_reason": "qwen3_asr", "detail": redact_secrets(str(exc))}
        finally:
            qwen_ticker.stop()
        # Whisper's text was screened inside transcribe_for_timing; Qwen's replaces it
        # afterwards, so it gets the same loop, stock-phrase and implausible-text checks.
        # A dense list is only flagged here: Qwen writes 、 between short replies
        # ("はい、はい、はい…") at ordinary kana and Hangul speed.
        tuning = self.tuning
        self.segments = filter_hallucinated_segments(
            self.segments, tuning.repeat_min_repeats, tuning.stock_isolation_sec, drop_lists=False)
        return None

    def _split_into_lines(self):
        o, tuning = self.o, self.tuning
        # Each sentence cut from a segment is scored from its own words against the segment's.
        tagged = [{**seg, _SEGMENT_WORD_PROB: segment_splitting.mean_word_probability(seg.get("words"))}
                  for seg in self.segments or ()]
        pieces = [s for s in long_line_split.split_long_segments(
            tagged, min_pause=o.min_pause_sec,
            max_seconds=tuning.max_seconds, max_cjk_chars=tuning.max_cjk_chars,
            floors=tuning.floors,
            rules=asr_backend.sentence_split_rules(tuning) if self.sentence_lines else None)
            if s["text"].strip()]
        # After splitting, so a blocked sentence inside a long segment costs only its own line.
        # Difficult audio is the kind the detector scores as silence (shouted speech), so its
        # "no speech here" cannot be believed on such a title, whichever recognizer ran.
        import vad_segments
        detector = None if (o.timing or {}).get(difficult.DETECTOR_UNTRUSTED) else (
            lambda windows: vad_segments.speech_spans_in_file(self.audio_path, windows))
        pieces = whisper_hallucination.drop_blocked_phrases(
            pieces, tuning.blocked_phrases, speech_spans=detector, isolation_sec=tuning.stock_isolation_sec)
        return [Line(idx=i, start=seg["start"], end=seg["end"], zh=seg["text"],
                     speaker=seg.get("speaker") or None, flag=seg.get("flag"),
                     flag_note=seg.get("flag_note") or "", lang=seg.get("lang"),
                     confidence=segment_splitting.scaled_line_confidence(
                         _usable_confidence(seg.get("confidence")), seg.get("words"),
                         seg.get(_SEGMENT_WORD_PROB)),
                     word_timings=segment_splitting.encode_line_words(seg["text"],
                                                                seg.get("words")))
                for i, seg in enumerate(pieces)]

    def _lines_from_user_transcript(self):
        o, rep = self.o, self.rep
        rep.progress(RUNNING_MAX, "Aligning transcript to audio timing...")
        user_lines = split_user_transcript(o.transcript_text)
        if o.alignment_method == "qwen3_forced_align":
            if rep.cancelled():
                return {"failed_reason": "cancelled"}
            failed = self._force_align(user_lines)
            if failed:
                return failed
        else:
            self.lines = align_transcript_to_timing(user_lines, self.segments)
        self.raw_backend, self.raw_model, self.raw_mode = (
            "whisper", o.whisper_size, "aligned_transcript")
        return None

    def _force_align(self, user_lines):
        o, rep = self.o, self.rep
        whisper_models.release_whisper_models()
        rep.progress(RUNNING_MAX,
                     "Aligning with Qwen3-ForcedAligner (true forced alignment)...")

        def _aligner_on_device(label):
            self.qwen_device["Qwen3 forced alignment"] = label
            rep.progress(RUNNING_MAX, "Aligning with Qwen3-ForcedAligner "
                                      f"(true forced alignment) on {label}...")
        try:
            import forced_align
            self.lines = forced_align.align_with_qwen3(
                self.audio_path, user_lines, self.segments, language=o.source_language,
                use_gpu=o.use_gpu, on_device=_aligner_on_device,
                cancel_check=rep.raise_if_cancelled,
                on_gpu_fallback=lambda exc: self._qwen_on_fallback("Qwen3 forced alignment", exc))
        except background_jobs.JobCancelled:
            whisper_models.release_gpu_models()
            raise
        except ImportError as exc:
            return missing_package_outcome(import_failure_message(exc))
        except whisper_models.ModelDownloadError as exc:
            return {"failed_reason": "model_download", "detail": redact_secrets(str(exc))}
        except ValueError as exc:
            # Fall back to the diff alignment, but say so in the
            # result instead of hiding it.
            self.forced_align_error = redact_secrets(str(exc))
            self.lines = align_transcript_to_timing(user_lines, self.segments)
        return None

    def _outcome(self) -> dict:
        o = self.o
        return {"lines": self.lines, "segments": self.segments, "dropped_segments": self.dropped,
                "raw_backend": self.raw_backend,
                "raw_model": self.raw_model, "raw_mode": self.raw_mode,
                "audio_path": self.audio_path,
                "gpu_fallback_msgs": self.gpu_fallback_msg, "device_msg": self.device_msg,
                "gpu_fallback_task": self.fallback_tasks[0] if self.fallback_tasks else "Transcription",
                "whisper_clock": self.whisper_clock, "stage_seconds": self.stage_seconds,
                "word_align_error": self.word_align_error,
                "forced_align_error": self.forced_align_error,
                "coverage_warning": self.coverage_msg,
                "stage_summary": _stage_summary(self.stage_counts),
                **({"groq_usage": self.groq_usage} if self.groq_usage else {}),
                "run_config": run_config(o, self.vad_run)}


def _transcribe_pipeline(rep, audio_path, transcript_mode, transcript_text, source_language,
                         chinese_script, whisper_size, beam_size, min_silence_ms, vad_threshold,
                         separate_vocals_first, separation_backend, realign_long_segments,
                         whisper_fast_mode, use_groq, groq_api_key, initial_prompt, use_gpu,
                         asr_backend_choice, alignment_method, local_model_path=None,
                         qwen_batch_size=1, video_path=None, hardsub_ocr_backend=None,
                         hardsub_interval=DEFAULT_HARDSUB_INTERVAL_SEC, tesseract_cmd=None, vocals_work_dir=None,
                         vad_refine_timing=False, mixed_languages=False,
                         hallucination_silence_sec=whisper_transcribe.DEFAULT_HALLUCINATION_SILENCE_SEC,
                         min_pause_sec=segment_splitting.MIN_WORD_GAP_SECONDS, repeat_guard=False,
                         split_by_sentences=False, sensitivity_preset="normal",
                         voice_detector="standard", qwen_prompt=None, timing=None,
                         checkpoint=None, claude_reader=None) -> dict:
    """Runs ASR (or hardsub OCR, thread jobs only) and returns a plain dict:
    {"failed_reason", ...} when nothing should be applied, else the lines
    and everything _apply_transcription needs. Touches no database row.
    `rep` is a _ThreadReporter or _ProcessReporter.

    local_model_path is Settings > Offline Whisper model folder (a folder
    holding an already-downloaded faster-whisper model, used instead of a
    Hugging Face download); qwen_batch_size is the saved Qwen3-ASR batch
    size; mixed_languages is the saved per-span language detection option (Whisper and
    "qwen3_asr_vad" backends only: other backends and Groq ignore it); vad_refine_timing is the saved forced-aligner timing option of the
    "qwen3_asr_vad" backend. vocals_work_dir: where vocal separation writes before its result
    is moved next to the audio, so a killed worker leaves no partial file.
    split_by_sentences: see docs/engine-backends.md. qwen_prompt: the
    "Vocabulary: ..." hint (vocabulary_hint_service) for the Qwen3 backends, or None.
    timing: timing_settings_service.values() read by the caller (a worker process must
    not read the database), or None for the built-in thresholds.
    checkpoint: None, or {"scope", "segments", "resumed_units", "record"} (transcribe_checkpoint_service):
    the plain Whisper decode continues after `segments`, those of an earlier run over the same
    input and settings, and when `record` is set reports each finished unit of its own through the
    reporter.

    asr_backend_choice / alignment_method are the drama's stored
    choices: "qwen3_asr" only applies in whisper transcript_mode, and
    "qwen3_forced_align" only in have_transcript mode. Import/download/other Qwen3 failures end the job
    with a failed_reason ("dependency_missing", "model_download",
    "qwen3_asr"); a forced-align ValueError (e.g. an oversized line) falls
    back to the diff alignment and is reported as forced_align_error."""
    # Everything the stages read is an argument; the class gets them by name
    # so adding an option stays a one-line change here.
    return _PipelineRun(rep, types.SimpleNamespace(**locals())).run()


_MODEL_DOWNLOAD_SIZES = {"large-v3": "~3 GB", "large-v3-turbo": "~1.6 GB", "large-v2": "~3 GB", "large-v1": "~3 GB",
                         "large": "~3 GB", "ja-1.5b": "~3.1 GB", "breeze-asr-25": "~3.1 GB",
                         "thonburian-large-v3": "~3.1 GB", "medium": "~1.5 GB", "small": "~500 MB",
                         "base": "~150 MB", "tiny": "~75 MB"}


def _refine_without_word_timestamps(segments, audio_path, language, use_gpu, rep, qwen_device,
                                    on_fallback, notices, mixed, stage_max) -> list:
    """Word timing for a Whisper model that cannot give it: the Qwen3 forced aligner
    refines the segment times. Where it cannot run (not installed, a mixed-language run
    whose spans have different languages, or any error while loading or running it) the segment
    times are kept and the job reports why, so the transcription itself is never lost
    to the optional step. Lines are not flagged: plain Whisper segment times are normal
    timing, and a flag on every line would bury the ones that really need a check."""
    import forced_align
    import qwen3_native
    if mixed:
        problem = "Mixed-language runs are not refined by the forced aligner."
    elif language not in forced_align.ALIGNER_LANGUAGE_NAMES:
        problem = f"the forced aligner does not cover {core_module.LANGUAGE_NAMES.get(language, language)}"
    else:
        problem = (qwen3_native.aligner_language_problem(language)
                   or qwen3_native.transformers_problem("Qwen3 forced alignment"))
    if not problem:
        # Whisper has finished: its VRAM must be free before the aligner loads, or the
        # headroom check refuses the load while the transcription is already done.
        whisper_models.release_gpu_models()
        ticker = rep.stage("Refining line timing with the Qwen3 forced aligner").start()
        try:
            def _on_device(label):
                qwen_device["Qwen3 forced alignment"] = label

            def _progress(frac):
                ticker.stop()
                rep.progress(stage_max * (REALIGN_START + (1 - REALIGN_START) * frac),
                             f"Refining line timing... {frac * 100:.0f}%")

            return forced_align.refine_whisper_segments(
                audio_path, segments, language, use_gpu=use_gpu, cancel_check=rep.raise_if_cancelled,
                progress_cb=_progress, on_device=_on_device,
                on_gpu_fallback=lambda exc: on_fallback("Qwen3 forced alignment", exc))
        except background_jobs.JobCancelled:
            whisper_models.release_gpu_models()
            raise
        except ImportError as exc:
            problem = import_failure_message(exc)
        except Exception as exc:
            # Nothing here may cost the finished transcription.
            problem = forced_align.refine_failure_reason(exc)
        finally:
            ticker.stop()
    notices.append(f"Line timing was not refined ({problem})")
    return segments


def _separation_device_label(kind: str) -> str:
    return {"gpu": "on GPU", "cpu": "on CPU (slow)"}.get(kind, "")


def _stage_summary(stage_counts: dict) -> str:
    return "; ".join(f"{label}: {count}" for label, count in stage_counts.items())


def _model_loading_message(whisper_size: str, cached: bool) -> str:
    if cached:
        return f"Loading Whisper model {whisper_size}..."
    size = _MODEL_DOWNLOAD_SIZES.get(whisper_size)
    hint = f", {size}" if size else ""
    return f"Loading Whisper model {whisper_size} (downloading on first use{hint})"


def _remove_scratch_dir(path, _job_id=None, part_dir=None):
    shutil.rmtree(path, ignore_errors=True)
    if part_dir:
        # A worker killed during _move_into_place's cross-volume copy leaves
        # its .part- file beside vocals.wav, outside the scratch folder.
        for leftover in glob.glob(os.path.join(glob.escape(part_dir), ".part-*.wav")):
            with contextlib.suppress(OSError):
                os.remove(leftover)
