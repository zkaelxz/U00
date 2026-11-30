"""live/live_language.py -- follows the spoken language of a Live stream chunk by chunk when it is set to auto."""
import threading

AUTO = "auto"
# Chunks in a row that must hear the same new language before captions follow it:
# one short or noisy chunk guessing wrong must not flip the transcription language.
SWITCH_AFTER = 2
# Whisper's own detection window; a longer chunk gains nothing from more audio.
DETECT_SECONDS = 30
SAMPLE_RATE = 16000


class LanguageFollower:
    """Holds the language a stream is being transcribed in and moves it only on steady evidence."""

    def __init__(self, allowed, switch_after: int = SWITCH_AFTER):
        self.allowed = tuple(allowed)
        self.switch_after = switch_after
        self.current: str | None = None
        self._pending: str | None = None
        self._votes = 0
        self._lock = threading.Lock()

    def language_for(self, detected: str) -> str:
        """What to transcribe this chunk in: the followed language, or the detected one before there is any."""
        with self._lock:
            return self.current or detected

    def observe(self, detected: str) -> None:
        """Counts one chunk's detection. Call it only for a chunk that had speech: silence detects as noise."""
        with self._lock:
            if self.current is None:
                self.current = detected
            elif detected == self.current:
                self._pending, self._votes = None, 0
            else:
                self._votes = self._votes + 1 if detected == self._pending else 1
                self._pending = detected
                if self._votes >= self.switch_after:
                    self.current, self._pending, self._votes = detected, None, 0


def detect_chunk_language(chunk_path: str, whisper_size: str, use_gpu: bool, allowed, fallback: str) -> str:
    """The most probable of `allowed` for the chunk's audio, `fallback` when none is."""
    import asr_backend
    import mixed_language
    import whisper_models
    audio = asr_backend.load_audio_16k(chunk_path)
    model = whisper_models.load_whisper_model(whisper_size, use_gpu=use_gpu)
    _best, _probability, probabilities = model.detect_language(audio[:DETECT_SECONDS * SAMPLE_RATE])
    return mixed_language.pick_allowed_language(probabilities, fallback, frozenset(allowed))
