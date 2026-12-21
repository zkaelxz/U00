"""
sensitivity_preset.py -- the per-title "normal" / "sensitive" transcription preset.

"normal" is the app's long-standing behaviour and changes nothing. "sensitive"
trades false text on music or breathing for catching quieter or faster speech:
a lower speech-detector threshold and a decode without the repeat penalties
that can suppress genuinely repeated short dialogue ("好的好的").
whisper_hallucination.filter_hallucinated_segments still runs in both presets as the backstop
against loops.
"""

NORMAL = "normal"
SENSITIVE = "sensitive"
PRESETS = (NORMAL, SENSITIVE)

DEFAULT_VAD_THRESHOLD = 0.5
SENSITIVE_VAD_THRESHOLD = 0.35

# Difficult audio relaxes Whisper's own skip rule, which drops a segment when
# no_speech_prob is above the first number unless avg_logprob is above the second.
# faster-whisper's defaults are 0.6 and -1.0; screamed or whispered speech scores
# as "probably not speech" with a low confidence and is lost under both.
DIFFICULT_NO_SPEECH_THRESHOLD = 0.8
DIFFICULT_LOG_PROB_THRESHOLD = -1.5

# These two are what stop a repeated short phrase from being decoded twice.
_REPEAT_PENALTIES = ("no_repeat_ngram_size", "repetition_penalty")


def normalize(value) -> str:
    """A stored value from before the setting existed (None) or an unknown one is "normal"."""
    return value if value in PRESETS else NORMAL


def effective_vad_threshold(stored, preset,
                            sensitive_threshold: float = SENSITIVE_VAD_THRESHOLD) -> float:
    """The threshold a run uses. The Transcribe form sends the number back on every
    save, so a stored value equal to the default means "never changed it": only a
    different one is the owner's own and wins over the preset."""
    threshold = stored or DEFAULT_VAD_THRESHOLD
    if normalize(preset) == SENSITIVE and threshold == DEFAULT_VAD_THRESHOLD:
        return sensitive_threshold
    return threshold


def stored_vad_threshold(drama, sensitive_threshold: float = SENSITIVE_VAD_THRESHOLD) -> float:
    return effective_vad_threshold(drama.get("vad_threshold"), drama.get("sensitivity_preset"),
                                   sensitive_threshold)


def difficult_audio_view(drama) -> dict:
    """The title's row as a Difficult audio run sees it: the Sensitive preset in place of
    the stored one, so a threshold the owner changed still wins (effective_vad_threshold).
    Min silence is not part of the preset and stays the title's own."""
    if not drama.get("difficult_audio"):
        return drama
    return {**drama, "sensitivity_preset": SENSITIVE}


def decode_kwargs(preset, anti_loop_kwargs: dict, repeat_guard_kwargs: dict | None = None,
                  repeat_guard: bool = False) -> dict:
    """Whisper's anti-loop decode settings for `preset`. The title's own "Whisper repeat
    guard" toggle decides the repeat penalties when it is on; a title that never turned it
    on gets the preset's default, which is none in both presets: the guard is off by
    default and "sensitive" must not suppress genuinely repeated short dialogue. The
    preset therefore never overrides an explicit guard."""
    kwargs = dict(anti_loop_kwargs)
    if repeat_guard:
        kwargs.update(repeat_guard_kwargs or {})
    elif normalize(preset) != NORMAL:
        kwargs = {k: v for k, v in kwargs.items() if k not in _REPEAT_PENALTIES}
    return kwargs


def older_row(drama: dict) -> dict:
    """A copy of a dramas row read from a backup. One from before the repeat-guard column
    still holds the old 2.0 s silence default, so it gets init_db's one-time reset to 0:
    a restore or import copies rows into a schema that is already current."""
    row = dict(drama)
    if "whisper_repeat_guard" not in drama and row.get("hallucination_silence_sec") == 2:
        row["hallucination_silence_sec"] = 0
    return row
