"""
asr_backend.py -- pluggable transcription backends for the
"I don't have a transcript, let Whisper transcribe it" workflow in
services/transcribe_service.py (Whisper-text mode).

Backends are registered in BACKENDS / get_backend() at the bottom (a
seam). Each backend's transcribe() returns the same
shape
whisper_transcribe.transcribe_for_timing() already produces: a list of
{"start": float, "end": float, "text": str} segments -- a drop-in replacement at that
one call site.

WHY Qwen3ASRBackend REUSES WHISPER FOR SEGMENTATION: Qwen3-ASR has no VAD/
segmentation of its own in this project's usage -- Whisper's vad_filter is
the only thing that provides segment boundaries here. So Qwen3ASRBackend
takes Whisper's segments as input and re-transcribes each segment's audio
slice with Qwen3-ASR, REPLACING ONLY THE TEXT, not the timing.

This is deliberate, not a shortcut: it isolates the one thing actually in
question -- transcription accuracy, the open question from the original
Qwen3-ASR-vs-Whisper comparison, unverified specifically for Japanese --
from segmentation/timing, which Whisper still provides identically either
way. If Qwen3ASRBackend also changed segment boundaries, a quality
difference you saw in a side-by-side benchmark could come from either
change and you couldn't tell which one actually helped.

One consequence: whatever VAD-merge timing problems Whisper's segmentation
already has (see line_alignment.diagnose_line_coverage's long_lines check) carry over
unchanged into Qwen3ASRBackend's output too -- swapping the transcriber
doesn't fix mis-drawn segment boundaries, only what's written inside them.
If timing itself is the problem, that's forced_align.py's job, not this
module's -- and note forced_align.py needs a real reference transcript to
align against, which this whisper-text-only mode by definition doesn't have.

SETUP:
    pip install "transformers>=5.15" torch
(see qwen3_native.py for why 5.15). Same Python 3.14/CUDA-wheel caveat as
forced_align.py -- see that module's docstring.
"""

import os
import tempfile
from typing import NamedTuple, Optional

import memory_headroom
import model_activity
import word_align
from whisper_hallucination import (BLOCKED_PHRASES_DEFAULT, STOCK_PHRASE_ISOLATION_SEC, collapse_phrase_loop,
                                   parse_blocked_phrases)
from audio_extract import extract_audio_slice
from whisper_transcribe import transcribe_for_timing
from whisper_models import ModelDownloadError, is_gpu_error, is_network_error, diagnose_hostname
import qwen3_native
from segment_splitting import (DEFAULT_FLOORS, SPLIT_MAX_CJK_CHARS, SPLIT_MAX_SECONDS,
                               PieceFloors, SplitRules)
from forced_align import LANGUAGE_NAMES

# Not a documented Qwen3-ASR limit (the model card states no maximum
# duration for the base model) -- this is a defensive fallback for the
# same failure signature forced_align.py guards against with its own
# (aligner-documented) HARD_CAP_SECONDS: an abnormally long "segment" is
# almost always a VAD-merge artifact regardless of which model transcribes
# it, and re-transcribing several real minutes of merged dialogue as one
# blob would produce a similarly-merged, similarly-wrong result. Skipping
# it (falling back to Whisper's own text for just that one segment) is
# safer than guessing at an undocumented cap and failing the whole run.
SEGMENT_DURATION_WARNING_SECONDS = 300.0

# Speech-detection backend: how much silence around a span the model also
# hears, and how long a pause may be before a sentence is cut there. Both are
# set from the FLEURS comparison in docs/asr-experiments.md.
CONTEXT_PAD_S = 2.0
MERGE_GAP_S = 1.0
MERGE_GAP_MIXED_S = 0.3

# Long-window backend. Silero's 0.5 threshold, dropping spans under 250 ms and
# 100 ms of padding lost quiet speech, short interjections and word edges; the
# whole file in one call was the best Qwen3-ASR score in every language tried
# (docs/asr-experiments.md), so spans are packed into windows as long as the
# forced aligner keeps in sync (forced_align.MAX_CHUNK_SECONDS notes drift
# past ~30 s). A pause up to LONG_MERGE_GAP_S stays inside a window; a longer
# one is mostly music or silence, which is where Qwen3-ASR invents text.
LONG_VAD_KWARGS = {"threshold": 0.35, "min_speech_ms": 0, "pad_ms": 300}
LONG_MERGE_GAP_S = 3.0
LONG_WINDOW_S = 30.0
LONG_CUT_SEARCH_S = 8.0

# The "Split lines by sentences" option and the long-window backend: a line
# ends at every sentence end; one still too long is cut at commas, then at the
# longest pauses between words.
SENTENCE_SPLIT_RULES = SplitRules(max_seconds=SPLIT_MAX_SECONDS, max_chars=SPLIT_MAX_CJK_CHARS,
                                  per_sentence=True, count_latin=False)
# Whisper's speech-detection pause in that mode (faster-whisper's own default):
# shorter pauses feed it sentence fragments; lines are cut afterwards instead.
SENTENCE_SPLIT_MIN_SILENCE_MS = 2000



class AsrTuning(NamedTuple):
    """Every threshold a transcription run takes from Settings > Timing and splitting.
    The defaults are the module constants, so a run handed nothing behaves as it always
    has; services/timing_settings_service builds one from the saved settings."""
    sentence_min_silence_ms: int = SENTENCE_SPLIT_MIN_SILENCE_MS
    max_seconds: float = SPLIT_MAX_SECONDS
    max_cjk_chars: int = SPLIT_MAX_CJK_CHARS
    floors: PieceFloors = DEFAULT_FLOORS
    repeat_min_repeats: int = 4
    stock_isolation_sec: float = STOCK_PHRASE_ISOLATION_SEC
    # Keys from whisper_hallucination.parse_blocked_phrases; lines containing one are dropped.
    blocked_phrases: tuple = parse_blocked_phrases(BLOCKED_PHRASES_DEFAULT)
    realign_min_seconds: float = word_align.REALIGN_MIN_SECONDS
    realign_pause_seconds: float = word_align.REALIGN_PAUSE_SECONDS
    # Qwen3 speech detection (the short-window backend and language detection). Literals,
    # not vad_segments' constants, so importing this module does not import numpy;
    # tests/test_timing_settings.py checks they match.
    vad_threshold: float = 0.5
    vad_min_silence_ms: int = 300
    vad_min_speech_ms: int = 250
    vad_pad_ms: int = 100
    merge_gap_s: float = MERGE_GAP_S
    merge_gap_mixed_s: float = MERGE_GAP_MIXED_S
    span_cap_s: float = 15.0
    span_cap_search_s: float = 3.0
    context_pad_s: float = CONTEXT_PAD_S
    # The long-window backend
    long_vad_threshold: float = LONG_VAD_KWARGS["threshold"]
    long_vad_min_speech_ms: int = LONG_VAD_KWARGS["min_speech_ms"]
    long_vad_pad_ms: int = LONG_VAD_KWARGS["pad_ms"]
    long_merge_gap_s: float = LONG_MERGE_GAP_S
    long_window_s: float = LONG_WINDOW_S
    long_cut_search_s: float = LONG_CUT_SEARCH_S
    # The ASMR voice detector's on and off thresholds (asmr_vad.START_THRESHOLD and
    # STOP_THRESHOLD; literals for the same reason as the VAD ones above).
    asmr_start: float = 0.5
    asmr_stop: float = 0.35


DEFAULT_TUNING = AsrTuning()


def _changed(**pairs) -> dict:
    """{name: value} for each (value, default) pair whose value differs from its default."""
    return {name: value for name, (value, default) in pairs.items() if value != default}


def sentence_split_rules(tuning: AsrTuning = DEFAULT_TUNING) -> SplitRules:
    """SENTENCE_SPLIT_RULES with the run's line limits."""
    return SplitRules(max_seconds=tuning.max_seconds, max_chars=tuning.max_cjk_chars,
                      per_sentence=True, count_latin=False)


# Below this much audio a low figure says little (a short clip can be one line).
COVERAGE_MIN_AUDIO_SECONDS = 30.0
COVERAGE_WARN_FRACTION = 0.15


def audio_coverage_fraction(segments, audio_seconds) -> Optional[float]:
    """Share (0-1) of the audio covered by segments that have text, overlaps
    counted once; None when the audio length is unknown."""
    if not audio_seconds or audio_seconds <= 0:
        return None
    spans = sorted((max(0.0, float(s["start"])), min(float(s["end"]), audio_seconds))
                   for s in segments if (s.get("text") or "").strip())
    covered, cur_end = 0.0, 0.0
    for start, end in spans:
        start = max(start, cur_end)
        if end > start:
            covered += end - start
            cur_end = end
    return min(covered / audio_seconds, 1.0)


def coverage_warning(segments, audio_seconds, qwen3_asr: bool = False) -> Optional[str]:
    """A sentence when transcribed lines cover very little of a long enough
    audio file (speech missed, e.g. singing or music the speech detector
    skipped), else None."""
    fraction = audio_coverage_fraction(segments, audio_seconds)
    if fraction is None or audio_seconds < COVERAGE_MIN_AUDIO_SECONDS \
            or fraction >= COVERAGE_WARN_FRACTION:
        return None
    msg = (f"Only {fraction * 100:.0f}% of the audio has text: try another engine, "
           "turn vocal separation on, or check the language.")
    if qwen3_asr:
        msg += (" Qwen3-ASR only re-transcribes the speech Whisper found, "
                "so it cannot add lines Whisper missed.")
    return msg


# The task a mid-run GPU failure reports, so its notice says only part of the run moved.
GPU_FAILED_MID_RUN_TASK = "Part of Qwen3-ASR"

# Loaded models stay cached across calls; whisper_models.release_gpu_models() clears
# this dict by name (it never imports this module), so keep the name.
_asr_model_cache = {}

# Results come back in input order (qwen3_native checks the count), so batching
# only changes throughput. It stays off by default until a real before/after run
# on a GPU confirms that padding a batch of varied-length clips doesn't change
# the text (docs/asr-experiments.md). The 1-16 range lives in
# services/asr_options_service.


def effective_qwen_batch_size(requested) -> int:
    return max(1, int(requested or 1))


class WhisperBackend:
    """Wraps the existing Whisper transcription path unchanged -- a pure
    refactor behind a common interface, not a behavior change. Existing
    callers of whisper_transcribe.transcribe_for_timing() are unaffected; this exists
    so a caller can pick a backend without an if/else on
    which model to call directly."""
    name = "whisper"

    def transcribe(self, audio_path, language, whisper_size="medium", use_gpu=False,
                    local_model_path=None, hf_token=None, initial_prompt="",
                    beam_size=5, min_silence_duration_ms=2000, on_gpu_fallback=None):
        return transcribe_for_timing(
            audio_path, whisper_size, language=language, use_gpu=use_gpu,
            local_model_path=local_model_path, hf_token=hf_token,
            initial_prompt=initial_prompt, beam_size=beam_size,
            min_silence_duration_ms=min_silence_duration_ms,
            on_gpu_fallback=on_gpu_fallback,
        )


def load_qwen3_asr(use_gpu: bool = False, model_size: str = "1.7B", on_device=None,
                   on_gpu_fallback=None):
    """Loads (and caches) the Qwen3-ASR model. Same GPU-fallback/network-
    error handling pattern as forced_align.load_qwen3_aligner() and
    whisper_models.load_whisper_model() -- see forced_align.py's docstring for why a
    transformers/torch model's CUDA failure surfaces here, at load time,
    rather than deferred to first inference like ctranslate2/faster-whisper.

    on_device("GPU"|"CPU") is called with where the model actually runs, cached
    or not; on_gpu_fallback(exc) first when a requested GPU load fell back to
    the CPU. A fallback is not cached under the GPU key, so every call retries
    the GPU and reports it again.
    """
    cache_key = f"{model_size}_{'gpu' if use_gpu else 'cpu'}"
    memory_headroom.before_load("qwen_asr", model_size, use_gpu, cache_key in _asr_model_cache)
    if cache_key in _asr_model_cache:
        if on_device:
            on_device("GPU" if use_gpu else "CPU")
        model_activity.used(_asr_model_cache[cache_key])
        return _asr_model_cache[cache_key]

    qwen3_native.require_transformers("Qwen3-ASR")
    import torch

    device = "cuda:0" if use_gpu else "cpu"
    model_id = qwen3_native.asr_repo_id(model_size)
    try:
        model = qwen3_native.NativeQwen3ASR.from_pretrained(
            model_id, device=device, dtype=qwen3_native.pick_dtype(torch, use_gpu))
    except Exception as exc:
        if use_gpu and is_gpu_error(exc):
            model = qwen3_native.NativeQwen3ASR.from_pretrained(
                model_id, device="cpu", dtype=qwen3_native.pick_dtype(torch, False))
            cache_key = f"{model_size}_cpu"
            use_gpu = False
            if on_gpu_fallback:
                on_gpu_fallback(exc)
        elif is_network_error(exc):
            diag = diagnose_hostname("huggingface.co")
            if diag["status"] == "blocked":
                raise ModelDownloadError(
                    f"Couldn't download {model_id} -- huggingface.co is being blocked by "
                    f"a DNS blocker on your network.\n\n{diag['detail']}"
                ) from exc
            raise ModelDownloadError(
                f"Couldn't download the {model_id} model.\n\nThis is a network problem, not "
                "a problem with your audio. The model is fetched from Hugging Face the first "
                "time you use it."
            ) from exc
        else:
            raise

    _asr_model_cache[cache_key] = model
    model_activity.loaded(model)
    if on_device:
        on_device("GPU" if use_gpu else "CPU")
    return model


def _device_callbacks(task, on_device, on_gpu_fallback) -> dict:
    """Loader keyword arguments that tag a model load's device reports with the
    task that loaded it, so one job can tell the ASR model from the aligner.
    Empty when nobody listens, which keeps callers that don't care unchanged."""
    out = {}
    if on_device:
        out["on_device"] = lambda label: on_device(task, label)
    if on_gpu_fallback:
        out["on_gpu_fallback"] = lambda exc: on_gpu_fallback(task, exc)
    return out


class _QwenRun:
    """The Qwen3-ASR model one run uses. A load can fit and a long segment
    still run the card out of memory mid-run; the rest of the run then
    moves to the CPU instead of failing."""

    def __init__(self, model_size, use_gpu, on_device, on_gpu_fallback):
        self.model_size = model_size
        self.on_device = on_device
        self.on_gpu_fallback = on_gpu_fallback
        self.model = load_qwen3_asr(use_gpu=use_gpu, model_size=model_size,
                                    **_device_callbacks("Qwen3-ASR", on_device, on_gpu_fallback))
        # Where it actually loaded: a load that already fell back is cached as
        # the CPU model, and a CPU error must not read as a second fallback.
        self.on_gpu = use_gpu and _asr_model_cache.get(f"{model_size}_cpu") is not self.model
        # A GPU that refused the model at load would refuse the aligner too.
        self.fell_back = use_gpu and not self.on_gpu

    def call(self, work):
        """work(model)'s result, retried once on the CPU if the GPU fails."""
        try:
            return work(self.model)
        except Exception as exc:
            if not (self.on_gpu and is_gpu_error(exc)):
                raise
            if self.on_gpu_fallback:
                self.on_gpu_fallback(GPU_FAILED_MID_RUN_TASK, exc)
        # Out of the except block, so the traceback (whose frames hold the GPU
        # model) is gone before the GPU memory is released.
        self._move_to_cpu()
        return work(self.model)

    def _move_to_cpu(self):
        import gc
        self.model = None
        _asr_model_cache.pop(f"{self.model_size}_gpu", None)
        gc.collect()
        try:
            import torch
            torch.cuda.empty_cache()
        except Exception:
            pass   # no torch or no CUDA: nothing to free
        self.on_gpu, self.fell_back = False, True
        self.model = load_qwen3_asr(use_gpu=False, model_size=self.model_size,
                                    **_device_callbacks("Qwen3-ASR", self.on_device, None))


class Qwen3ASRBackend:
    name = "qwen3_asr"

    def __init__(self, model_size: str = "1.7B"):
        self.model_size = model_size
        self.fell_back_to_cpu = False

    def transcribe(self, audio_path, language, whisper_segments, use_gpu=False, batch_size=1,
                   progress_cb=None, on_device=None, on_gpu_fallback=None, prompt=None):
        """whisper_segments: the segmentation from WhisperBackend.transcribe()
        (or whisper_transcribe.transcribe_for_timing() directly) -- see module docstring
        for why this backend needs Whisper's boundaries rather than
        producing its own.

        batch_size (experimental): how many segments go to Qwen3-ASR
        in one call. 1 (the default) is the original one-segment-at-a-time
        behaviour. Timing is Whisper's either way; only throughput changes.
        Not yet validated on real audio -- see docs/asr-experiments.md.

        prompt: an optional "Vocabulary: ..." hint (vocabulary_hint_service); None or
        empty sends the request exactly as without it.

        progress_cb(fraction): called after each batch, 0..1 of the segments
        to re-transcribe. on_device(task, "GPU"|"CPU") and on_gpu_fallback(task, exc)
        report where the model loaded (task names it: "Qwen3-ASR")."""
        if language not in LANGUAGE_NAMES:
            raise ValueError(
                f"Qwen3-ASR doesn't cover language={language!r} in this project's usage "
                f"(supported: {sorted(LANGUAGE_NAMES)}) -- use WhisperBackend instead."
            )
        if not whisper_segments:
            raise ValueError(
                "Qwen3ASRBackend re-transcribes Whisper's VAD segments (see module docstring) "
                "-- run WhisperBackend.transcribe() first to get segment boundaries."
            )

        run = _QwenRun(self.model_size, use_gpu, on_device, on_gpu_fallback)
        language_name = LANGUAGE_NAMES[language]
        batch_size = effective_qwen_batch_size(batch_size)
        out = list(whisper_segments)
        with tempfile.TemporaryDirectory(prefix="baihe_qwen3_asr_") as tmp_dir:
            # See SEGMENT_DURATION_WARNING_SECONDS -- an oversized segment is
            # almost certainly a VAD-merge artifact; it keeps Whisper's own
            # text (already in `out`) rather than failing the whole run.
            todo = [i for i, seg in enumerate(whisper_segments)
                    if seg["end"] - seg["start"] <= SEGMENT_DURATION_WARNING_SECONDS]
            for pos in range(0, len(todo), batch_size):
                batch = todo[pos:pos + batch_size]
                texts = run.call(lambda model: self._transcribe_batch(
                    model, audio_path, whisper_segments, batch, language_name, tmp_dir, prompt))
                for i, text in texts.items():
                    seg = whisper_segments[i]
                    # An empty result for a span Whisper did hear would delete the line.
                    if not (text or "").strip() and (seg.get("text") or "").strip():
                        out[i] = {**seg, "flag": "source_suspect",
                                  "flag_note": "Qwen3-ASR returned no text here; Whisper's text was kept"}
                        continue
                    # Qwen loops on a phrase like Whisper does; its text gets
                    # the same in-segment collapse Whisper's text had.
                    out[i] = {"start": seg["start"], "end": seg["end"],
                              "text": collapse_phrase_loop(text)}
                if progress_cb:
                    progress_cb(min(pos + len(batch), len(todo)) / len(todo))
        self.fell_back_to_cpu = run.fell_back
        return out

    def _transcribe_batch(self, model, audio_path, segments, indices, language_name, tmp_dir,
                          prompt=None):
        """{segment index: text} for one batch. With more than one
        index, transcribe() gets a list of slices and returns one result per
        input in input order (qwen3_native checks the count); results are
        keyed back by segment index, and a batch that raises or whose result
        count doesn't match falls back to one call per segment rather than
        guessing which text belongs to which line."""
        extra = {"prompt": prompt} if prompt else {}
        paths = {}
        try:
            for i in list(indices):
                path = os.path.join(tmp_dir, f"seg_{i}.wav")
                try:
                    extract_audio_slice(audio_path, segments[i]["start"], segments[i]["end"], path)
                except Exception as exc:
                    # A segment that can't be cut keeps Whisper's text, as an oversized one does.
                    import applog
                    applog.get_logger().warning(
                        f"Qwen3-ASR skipped segment {i}: its audio could not be cut ({exc})")
                    continue
                paths[i] = path
            indices = [i for i in indices if i in paths]
            if len(indices) > 1:
                try:
                    results = model.transcribe(audio=[paths[i] for i in indices],
                                               language=language_name, **extra)
                except Exception as exc:
                    # e.g. CUDA out of memory on a large batch: retry this
                    # batch one segment at a time rather than failing the run.
                    import applog
                    applog.get_logger().error(
                        f"Qwen3-ASR batch of {len(indices)} failed, retrying one by one: {exc}")
                    results = None
                if results is not None and len(results) == len(indices):
                    return {i: (r.text if r is not None else "")
                            for i, r in zip(indices, results)}
            texts = {}
            for i in indices:
                results = model.transcribe(audio=paths[i], language=language_name, **extra)
                texts[i] = results[0].text if results else ""
            return texts
        finally:
            for path in paths.values():
                if os.path.exists(path):
                    os.unlink(path)


def load_audio_16k(audio_path):
    """The file as a 16 kHz mono float32 waveform (what the Silero VAD takes).
    Raises VadNotInstalledError when faster-whisper (which decodes it) is missing,
    and HeadroomError when the file is too long for the RAM free now."""
    from vad_segments import VadNotInstalledError
    import media_inspect
    try:
        from faster_whisper.audio import decode_audio
    except ImportError as exc:
        raise VadNotInstalledError(str(exc)) from exc
    memory_headroom.check_whole_audio(lambda: media_inspect.duration_seconds(audio_path))
    return decode_audio(audio_path, sampling_rate=16000)


def _span_groups(transcribed, tuning, flag_estimated) -> dict:
    """{span index: its lines}: each span's text split into lines, then the
    hallucination filter, which runs after splitting because a loop shows up
    as identical consecutive pieces."""
    from whisper_hallucination import filter_hallucinated_segments
    from segment_splitting import split_long_segments
    pieces = []
    for n, seg in enumerate(transcribed):
        text = (seg["text"] or "").strip()
        if text:
            pieces.extend({**p, "span": n} for p in split_long_segments(
                [{**seg, "text": text}], flag_estimated=flag_estimated,
                max_seconds=tuning.max_seconds, max_cjk_chars=tuning.max_cjk_chars,
                floors=tuning.floors,
                rules=sentence_split_rules(tuning)))
    pieces = filter_hallucinated_segments(pieces, tuning.repeat_min_repeats,
                                          tuning.stock_isolation_sec)
    groups = {}
    for p in pieces:
        groups.setdefault(p.pop("span"), []).append(p)
    return groups


def _refine_span_groups(audio_path, groups, language, use_gpu, cancel_check, stage_cb,
                        progress_cb, **device_callbacks):
    """The forced aligner's times for the span groups. Qwen3-ASR's VRAM is freed
    first, or the aligner's headroom check refuses it after the transcription
    is already done; freed again when the aligner fails."""
    import forced_align
    import whisper_models
    whisper_models.release_gpu_models()
    if stage_cb:
        stage_cb("Loading the Qwen3 forced aligner")
    try:
        return forced_align.refine_segment_timing(
            audio_path, list(groups.values()), language, use_gpu=use_gpu,
            cancel_check=cancel_check, **device_callbacks,
            progress_cb=(lambda f: progress_cb(0.9 + 0.1 * f)) if progress_cb else None)
    except Exception:
        whisper_models.release_gpu_models()
        raise


class Qwen3ASRVadBackend:
    """Qwen3-ASR with its own segment boundaries: speech spans from the Silero
    VAD (vad_segments), capped at ~15 s, each transcribed by Qwen3ASRBackend.
    Unlike Qwen3ASRBackend it does not need Whisper at all. A line's start and
    end are its span's bounds (a long span's text is split into several lines
    with estimated times), or, with refine_timing, the forced aligner's times.
    Opt-in only (asr_backend_choice "qwen3_asr_vad")."""
    name = "qwen3_asr_vad"
    long_windows = False

    def __init__(self, model_size: str = "1.7B"):
        self.model_size = model_size

    def transcribe(self, audio_path, language, use_gpu=False, batch_size=1, progress_cb=None,
                   cancel_check=None, refine_timing=False, vad_fn=None,
                   mixed_languages=False, stage_cb=None, on_device=None,
                   on_gpu_fallback=None, detector="standard", on_notice=None, prompt=None,
                   tuning: AsrTuning = DEFAULT_TUNING, fixed_window_s=None):
        """Segments as {"start", "end", "text"} (plus "flag"/"flag_note" where
        refined timing is uncertain). cancel_check() is called between batches
        and between aligned spans and should raise to stop; nothing is written
        here, so a cancel leaves the caller's lines untouched.
        progress_cb(fraction) is as for Qwen3ASRBackend.transcribe, scaled to
        the transcription part (the last 10% when refine_timing is on).

        mixed_languages: each span is transcribed with Qwen3-ASR's own
        language detection (one span per call, no batching) and a line's
        "lang" is set where it differs from `language` (mixed_language.py).
        language=None is the same detection with no title language to compare
        with: every line gets its detected "lang" (zh, ja, ko or en; a
        span heard as anything else is retried in the language most spans
        had). refine_timing is ignored then: the aligner takes one language per run.

        stage_cb(text) is called as each stage starts, naming the processor
        for the CPU-only ones (decoding, speech detection) so a busy CPU while
        the GPU waits is explained. on_device(task, "GPU"|"CPU") and
        on_gpu_fallback(task, exc) report where Qwen3-ASR and the aligner loaded.

        detector "asmr" uses the ASMR-trained detector (asmr_vad.py); when it
        can't run, Silero is used and on_notice(text) says why. "auto_asmr" is
        the same but falls back without a notice. An explicit
        vad_fn wins.
        prompt: see Qwen3ASRBackend.transcribe. tuning: the run's thresholds (AsrTuning).

        fixed_window_s: cut the audio into back-to-back windows of this length instead of
        finding speech, and always refine the times with the forced aligner (a window's
        edges say nothing about where the words are). Ignored with mixed_languages, whose
        per-span language detection needs real spans."""
        import vad_segments
        if language is None:
            mixed_languages = True
        elif language not in LANGUAGE_NAMES:
            raise ValueError(
                f"Qwen3-ASR doesn't cover language={language!r} in this project's usage "
                f"(supported: {sorted(LANGUAGE_NAMES)}) -- use WhisperBackend instead."
            )
        # Uses this class's VAD settings, not the drama's saved vad_threshold/min_silence_ms,
        # which are tuned for Whisper's own VAD.
        if stage_cb:
            stage_cb("Loading audio (CPU)")
        audio = load_audio_16k(audio_path)
        sr = 16000
        fixed_window = None if mixed_languages else fixed_window_s
        fixed = fixed_window is not None
        if not fixed and vad_fn is None and detector in ("asmr", "auto_asmr"):
            import asmr_vad
            # Chosen by Auto, the user never asked for it: fall back quietly.
            vad_fn = asmr_vad.vad_fn_or_fallback(
                on_notice if detector == "asmr" else None,
                **_changed(start=(tuning.asmr_start, 0.5), stop=(tuning.asmr_stop, 0.35)))
        if stage_cb:
            stage_cb("Cutting the audio into windows (CPU)" if fixed else "Finding speech (CPU)")
        # A short pause inside a sentence is not a place to cut: Qwen3-ASR does
        # worse on the halves. Language detection keeps the finer spans so a
        # quick change of speaker and language is not merged into one.
        long_windows = self.long_windows and not mixed_languages
        if fixed_window is not None:
            spans = vad_segments.fixed_spans(len(audio) / sr, fixed_window)
        else:
            # A default run calls the helpers exactly as it always has: only what differs is passed.
            if long_windows:
                detect = {"threshold": tuning.long_vad_threshold,
                          "min_speech_ms": tuning.long_vad_min_speech_ms,
                          "pad_ms": tuning.long_vad_pad_ms,
                          **_changed(min_silence_ms=(tuning.vad_min_silence_ms, 300))}
                merge_gap, cap = tuning.long_merge_gap_s, {
                    "max_s": tuning.long_window_s, "search_window_s": tuning.long_cut_search_s}
            else:
                detect = _changed(threshold=(tuning.vad_threshold, 0.5),
                                  min_silence_ms=(tuning.vad_min_silence_ms, 300),
                                  min_speech_ms=(tuning.vad_min_speech_ms, 250),
                                  pad_ms=(tuning.vad_pad_ms, 100))
                merge_gap = tuning.merge_gap_mixed_s if mixed_languages else tuning.merge_gap_s
                cap = _changed(max_s=(tuning.span_cap_s, 15.0),
                               search_window_s=(tuning.span_cap_search_s, 3.0))
            spans = vad_segments.cap_spans(
                vad_segments.merge_close(
                    vad_segments.speech_spans(audio, sr, vad_fn=vad_fn, **detect), gap_s=merge_gap),
                audio, sr, **cap)
        windows = vad_segments.context_windows(spans, len(audio) / sr, tuning.context_pad_s)
        # Frees the ONNX session before Qwen loads.
        del audio, vad_fn
        if not spans:
            return []
        if cancel_check:
            cancel_check()
        if stage_cb:
            stage_cb("Loading the Qwen3-ASR model")
        span_segments = [{"start": w.start_s, "end": w.end_s, "text": ""} for w in windows]
        # A long window holds many lines whose split times are only estimates
        # until the aligner places them.
        refine_timing = (refine_timing or long_windows or fixed) and not mixed_languages
        scale = 0.9 if refine_timing else 1.0

        def _progress(frac):
            if cancel_check:
                cancel_check()
            if progress_cb:
                progress_cb(frac * scale)

        if mixed_languages:
            transcribed = self._transcribe_mixed(audio_path, language, spans, windows, use_gpu,
                                                 _progress, cancel_check, on_device,
                                                 on_gpu_fallback, prompt)
        else:
            backend = Qwen3ASRBackend(model_size=self.model_size)
            transcribed = backend.transcribe(
                audio_path, language, span_segments, use_gpu=use_gpu, batch_size=batch_size,
                progress_cb=_progress, on_device=on_device, on_gpu_fallback=on_gpu_fallback,
                prompt=prompt)
            # A GPU that ran out of memory mid-run would only fail again for the aligner.
            use_gpu = use_gpu and not backend.fell_back_to_cpu
            # The model heard the padded windows; a line is timed by its span.
            transcribed = [{**seg, "start": span.start_s, "end": span.end_s}
                           for seg, span in zip(transcribed, spans)]

        # The aligner replaces the estimated times, so only an unrefined run
        # needs them marked as guesses.
        groups = _span_groups(transcribed, tuning, flag_estimated=not refine_timing)
        if refine_timing and groups:
            try:
                return _refine_span_groups(
                    audio_path, groups, language, use_gpu, cancel_check, stage_cb, progress_cb,
                    **_device_callbacks("Qwen3 forced alignment", on_device, on_gpu_fallback))
            except Exception as exc:
                from background_jobs import JobCancelled
                if isinstance(exc, JobCancelled):
                    raise
                import forced_align
                # The finished transcription must not be lost to the optional
                # timing step: keep the estimated times, flagged, and say why.
                if on_notice:
                    on_notice(f"Line timing was not refined "
                              f"({forced_align.refine_failure_reason(exc)})")
                groups = _span_groups(transcribed, tuning, flag_estimated=True)
        return [p for group in groups.values() for p in group]

    def _transcribe_mixed(self, audio_path, language, spans, windows, use_gpu, progress_cb,
                          cancel_check, on_device=None, on_gpu_fallback=None, prompt=None):
        """Up to one segment per span (none when it has no text), with
        "lang"/"flag" set per mixed_language.transcribe_spans."""
        import mixed_language
        run = _QwenRun(self.model_size, use_gpu, on_device, on_gpu_fallback)
        extra = {"prompt": prompt} if prompt else {}
        # Keyed by identity: equal spans can have different windows, and
        # spans.index() would hand the second one the first one's window.
        window_of = {id(span): window for span, window in zip(spans, windows)}
        with tempfile.TemporaryDirectory(prefix="baihe_qwen3_asr_") as tmp_dir:
            def transcribe(span, language_name):
                window = window_of[id(span)]
                path = os.path.join(tmp_dir, "span.wav")
                extract_audio_slice(audio_path, window.start_s, window.end_s, path)
                try:
                    results = run.call(lambda model: model.transcribe(
                        audio=path, language=language_name, **extra))
                finally:
                    if os.path.exists(path):
                        os.unlink(path)
                first = results[0] if results else None
                text = (getattr(first, "text", "") or "").strip()
                seg = {"start": span.start_s, "end": span.end_s, "text": text}
                return ([seg] if text else []), getattr(first, "language", None)

            def run_span(span):
                # language=None: Qwen3-ASR detects this span's language itself.
                segments, name = transcribe(span, None)
                code = mixed_language.qwen_language_code(name)
                if code is None and name:
                    code = mixed_language.UNSUPPORTED_LANGUAGE
                return segments, code

            return mixed_language.transcribe_spans(
                spans, language, run_span,
                lambda span, lang: transcribe(span, mixed_language.QWEN_LANGUAGE_NAMES[lang])[0],
                cancel_check=cancel_check, progress_cb=progress_cb)


class Qwen3ASRLongBackend(Qwen3ASRVadBackend):
    """Qwen3-ASR on long windows: gentle speech detection that keeps short and
    quiet speech, neighbouring spans packed into windows of up to
    LONG_WINDOW_S, every window cut into sentence lines and timed by the
    forced aligner. Subtitle line length comes from the text and the aligned
    timings, not from where the speech detector found a pause, so the model
    always hears whole sentences with their context. With mixed_languages it
    runs exactly as the "qwen3_asr_vad" backend (per-span language detection
    needs the short spans)."""
    name = "qwen3_asr_long"
    long_windows = True


# Its own module (asr_backend would pass the size ceiling); it imports this one only inside
# functions, so importing either first works.
from anime_whisper import AnimeWhisperBackend, place_words_in_spans  # noqa: E402,F401


# The seam: every selectable transcription backend by its stored
# asr_backend_choice value.
BACKENDS = {
    WhisperBackend.name: WhisperBackend,
    Qwen3ASRBackend.name: Qwen3ASRBackend,
    Qwen3ASRVadBackend.name: Qwen3ASRVadBackend,
    Qwen3ASRLongBackend.name: Qwen3ASRLongBackend,
    AnimeWhisperBackend.name: AnimeWhisperBackend,
}


def get_backend(name: str):
    """A new backend instance for a stored asr_backend_choice. Raises
    ValueError for an unknown name."""
    try:
        return BACKENDS[name]()
    except KeyError:
        raise ValueError(f"Unknown transcription backend {name!r}.") from None
