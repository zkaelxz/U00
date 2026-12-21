"""mixed_language.py -- transcription of a title whose speakers use several languages.

Language is decided per VAD speech span, not per file: one file-wide guess
misreads the opening of a mixed clip (a real Korean/Chinese/Japanese clip came
back as Russian with Cyrillic text), and a fixed language forces the others
into its script. After each span is transcribed, the text's script is checked
against the language it was transcribed as; a span that disagrees is retried
once with the title's source language.
"""
import re

from sensitivity_preset import decode_kwargs
from core import CJK_LANGUAGES, LANGUAGE_NAMES, LINE_LANGUAGES
from whisper_transcribe import WHISPER_ANTI_LOOP_KWARGS, WHISPER_REPEAT_GUARD_KWARGS
from whisper_hallucination import filter_hallucinated_segments
from whisper_models import forget_gpu_model, is_gpu_error, load_whisper_model, supports_word_timestamps
from segment_splitting import _word_dicts, settle_overlaps, tighten_to_words

LANGUAGE_UNCERTAIN_FLAG = "language_uncertain"
LANGUAGE_UNCERTAIN_NOTE = ("The spoken language of this line couldn't be confirmed: the text "
                           "doesn't match the language detected, and a retry in the title's "
                           "language didn't match either -- check the text and the language.")

_SCRIPTS = {
    "hangul": re.compile(r"[ᄀ-ᇿ㄰-㆏가-힯]"),
    "kana": re.compile(r"[぀-ヿㇰ-ㇿｦ-ﾟ]"),
    "han": re.compile(r"[㐀-䶿一-鿿豈-﫿]"),
    "latin": re.compile(r"[A-Za-zÀ-ɏ]"),
    "thai": re.compile(r"[\u0e00-\u0e7f]"),
}
# Han and Latin are allowed everywhere: names, loanwords and quoted English
# are normal inside Korean and Japanese speech.
_EXPECTED_SCRIPTS = {
    "ko": ("hangul", "han", "latin"),
    "ja": ("kana", "han", "latin"),
    "zh": ("han", "latin"),
    "en": ("latin",),
    "id": ("latin",),
    "th": ("thai", "latin"),
}
# Share of letters outside the expected scripts above which the text is taken
# to be in another language (or hallucinated Cyrillic and the like).
_DISAGREE_SHARE = 0.5

# Qwen3-ASR names the language it heard in English. The one place its names
# and this app's codes are paired.
QWEN_LANGUAGE_NAMES = {**{c: LANGUAGE_NAMES[c] for c in CJK_LANGUAGES}, "en": "English"}
_QWEN_NAME_TO_CODE = {name.lower(): code for code, name in QWEN_LANGUAGE_NAMES.items()}
# What a run_span returns for a language it heard but the app doesn't allow
# (Qwen3-ASR knows 30), so the span is retried instead of kept as it came.
UNSUPPORTED_LANGUAGE = "unsupported"


def text_matches_language(text: str, lang: str) -> bool:
    """False when most of the text's letters are in a script `lang` doesn't
    use. Text with no letters matches (nothing to disagree with)."""
    expected = _EXPECTED_SCRIPTS.get(lang)
    if expected is None:
        return False
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return True
    inside = sum(1 for ch in letters if any(_SCRIPTS[s].match(ch) for s in expected))
    return (len(letters) - inside) / len(letters) <= _DISAGREE_SHARE


def transcribe_spans(spans, source_language, run_span, retry_span, cancel_check=None,
                     progress_cb=None) -> list:
    """Segments ({"start", "end", "text"}, plus "lang" and "flag"/"flag_note"
    where they apply) for the speech spans, in order.

    run_span(span) -> (segments, detected language code, None, or
    UNSUPPORTED_LANGUAGE) transcribes with the detected language;
    retry_span(span, lang) -> segments transcribes in a given one. "lang" is
    set only where the span's language is not source_language, so a
    single-language title comes out as it always did.
    source_language None means the language is not known up front: every line
    gets its detected "lang", and a span that can't be trusted is retried in
    the language most spans so far were (kept as it came, flagged, when no
    span has been trusted yet). A span whose text still disagrees after the
    retry keeps that text with no lang and a language_uncertain flag.
    cancel_check() should raise to stop."""
    out = []
    trusted: dict[str, int] = {}

    def fallback():
        return source_language or max(trusted, key=trusted.__getitem__, default=None)

    for n, span in enumerate(spans):
        if cancel_check:
            cancel_check()
        segments, detected = run_span(span)
        lang = detected if detected in LINE_LANGUAGES else fallback()
        uncertain = False
        if segments and (detected == UNSUPPORTED_LANGUAGE or lang is None
                         or not all(text_matches_language(s["text"], lang) for s in segments)):
            lang = fallback()
            if lang is None:
                uncertain = True
            else:
                segments = retry_span(span, lang)
                uncertain = not all(text_matches_language(s["text"], lang) for s in segments)
        if segments and not uncertain and lang is not None:
            trusted[lang] = trusted.get(lang, 0) + 1
        for seg in segments:
            seg = dict(seg)
            if uncertain:
                seg["flag"], seg["flag_note"] = LANGUAGE_UNCERTAIN_FLAG, LANGUAGE_UNCERTAIN_NOTE
            elif lang != source_language:
                seg["lang"] = lang
            out.append(seg)
        if progress_cb:
            progress_cb((n + 1) / len(spans))
    return out


def detectable_languages(source_language) -> frozenset:
    """The codes a span may be detected as. Indonesian and Thai count only on a title
    in that language: offering them to every Chinese, Japanese or Korean title would
    let a misheard span switch language where it never could before."""
    return frozenset(CJK_LANGUAGES) | {"en"} | ({source_language} if source_language in LINE_LANGUAGES else set())


def pick_allowed_language(probabilities, fallback, allowed=None):
    """The most probable code in `probabilities` ((code, probability) pairs)
    that is in `allowed` (detectable_languages(fallback) when None); `fallback` when none is."""
    allowed = detectable_languages(fallback) if allowed is None else allowed
    best = max(((p, c) for c, p in probabilities or [] if c in allowed),
               default=None)
    return best[1] if best else fallback


def _span_runners(model, audio, sr, source_language, beam_size, initial_prompt,
                  repeat_guard=False, sensitivity_preset="normal", word_timestamps=True):
    def transcribe(span, language):
        wave = audio[int(span.start_s * sr):int(span.end_s * sr)]
        kwargs = {"language": language, "vad_filter": False, "beam_size": beam_size,
                  "word_timestamps": word_timestamps,
                  **decode_kwargs(sensitivity_preset, WHISPER_ANTI_LOOP_KWARGS,
                                  WHISPER_REPEAT_GUARD_KWARGS, repeat_guard)}
        if initial_prompt.strip():
            kwargs["initial_prompt"] = initial_prompt.strip()
        segments, _info = model.transcribe(wave, **kwargs)
        out = []
        for s in segments:
            text = s.text.strip()
            if any(ch.isalnum() for ch in text):
                start, end = tighten_to_words(s.start, s.end, getattr(s, "words", None))
                seg = {"start": span.start_s + start, "end": span.start_s + end, "text": text}
                # Splitting a long line later cuts at word times; they are relative to the span, as the segment's were.
                words = _word_dicts(getattr(s, "words", None))
                if words:
                    seg["words"] = [{**w, "start": w["start"] + span.start_s, "end": w["end"] + span.start_s}
                                    for w in words]
                out.append(seg)
        return settle_overlaps(out)

    def run_span(span):
        wave = audio[int(span.start_s * sr):int(span.end_s * sr)]
        # Detection is limited to the allowed languages: the unrestricted
        # best guess is what called a Korean opening Russian.
        _best, _prob, probabilities = model.detect_language(wave)
        lang = pick_allowed_language(probabilities, source_language)
        return transcribe(span, lang), lang

    return run_span, lambda span, lang: transcribe(span, lang)


def transcribe_mixed_whisper(audio_path, source_language, whisper_size, use_gpu=False,
                             local_model_path=None, initial_prompt="", beam_size=5,
                             on_gpu_fallback=None, progress_cb=None, cancel_check=None,
                             vad_fn=None, repeat_guard=False, sensitivity_preset="normal") -> list:
    """The Whisper backend's mixed-language run: speech spans from the Silero
    VAD, the language detected on each, then the same segment list shape
    whisper_transcribe.transcribe_for_timing returns (plus "lang"/"flag" per transcribe_spans).
    Uses vad_segments' defaults, not the drama's saved VAD tuning, as the
    Qwen3 speech-detection backend does."""
    import vad_segments
    from asr_backend import load_audio_16k
    sr = 16000
    audio = load_audio_16k(audio_path)
    spans = vad_segments.cap_spans(
        vad_segments.merge_close(vad_segments.speech_spans(audio, sr, vad_fn=vad_fn)), audio, sr)
    if not spans:
        return []

    def run(use_gpu_now):
        model = load_whisper_model(whisper_size, use_gpu=use_gpu_now,
                                   local_model_path=local_model_path)
        run_span, retry_span = _span_runners(model, audio, sr, source_language, beam_size,
                                             initial_prompt, repeat_guard, sensitivity_preset,
                                             supports_word_timestamps(whisper_size))
        return transcribe_spans(spans, source_language, run_span, retry_span,
                                cancel_check=cancel_check, progress_cb=progress_cb)

    try:
        segments = run(use_gpu)
    except Exception as exc:
        # ctranslate2 only fails on a broken CUDA install at inference, as in
        # whisper_transcribe.transcribe_for_timing.
        if not (use_gpu and is_gpu_error(exc)):
            raise
        if on_gpu_fallback:
            on_gpu_fallback(exc)
        segments = None
    if segments is None:
        # Outside the except block, as in whisper_transcribe: its traceback would
        # keep the GPU model alive through the CPU run. The broken GPU copy is
        # dropped so the next run loads afresh instead of failing on it again.
        forget_gpu_model(whisper_size, local_model_path)
        segments = run(False)
    return filter_hallucinated_segments(segments)


def qwen_language_code(name):
    """A LINE_LANGUAGES code for the language name Qwen3-ASR reports; None for
    a missing or unknown name (including one outside the app's languages)."""
    return _QWEN_NAME_TO_CODE.get(str(name or "").strip().lower())
