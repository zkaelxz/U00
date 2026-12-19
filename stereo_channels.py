"""stereo_channels.py -- hearing a clip's left and right channels apart: whether they differ enough
to be worth it, which channels to transcribe, and merging the lines heard in each ear into one list."""

import difflib
import unicodedata
from dataclasses import dataclass

import audio_extract
import media_inspect
from segment_splitting import mean_word_probability

MIX, SPLIT, LOUDER = "mix", "split", "louder"
CHANNEL_MODES = (MIX, SPLIT, LOUDER)
CHANNEL_NAMES = ("left", "right")

# The check reads a low-rate copy of at most this much audio: enough to tell a binaural recording
# from a centred one without holding an hour of stereo in memory.
CHECK_RATE = 8000
CHECK_MAX_SECONDS = 600
# Channels at least this correlated carry the same sound, so hearing them apart only doubles the cost.
# A guess to be checked against the owner's clips, not a measured value.
SAME_SOUND_CORRELATION = 0.97
# Two overlapping lines whose normalised text is at least this similar are one voice heard in both ears.
SAME_TEXT_SIMILARITY = 0.6
# Lines from the two ears conflict only when they share at least this much of the shorter one's time:
# a brush at the edges is two lines in turn, not one line heard twice.
OVERLAP_SHARE = 0.5


@dataclass
class ChannelCheck:
    channels: int
    correlation: float | None = None
    levels: tuple = ()


def check(path: str) -> ChannelCheck:
    """How many channels the clip has and, for stereo, how alike the first two are and how loud each is
    (speech band only, so rumble and hiss don't pick the louder side)."""
    import numpy as np

    probe = media_inspect.run_ffprobe(path)
    stream = next((s for s in probe.get("streams") or [] if s.get("codec_type") == "audio"), {})
    channels = int(stream.get("channels") or 1)
    if channels < 2:
        return ChannelCheck(channels)
    raw = audio_extract.read_two_channels_pcm(path, CHECK_RATE, CHECK_MAX_SECONDS)
    pcm = np.frombuffer(raw[:len(raw) // 4 * 4], dtype="<i2").astype(np.float32).reshape(-1, 2)
    left, right = pcm[:, 0], pcm[:, 1]
    levels = (float(np.sqrt(np.mean(left ** 2))) if len(left) else 0.0,
              float(np.sqrt(np.mean(right ** 2))) if len(right) else 0.0)
    if len(left) < 2 or not left.std() or not right.std():
        # A silent side (or no sound at all) has no correlation; it is only "the same" when both are silent.
        same = levels[0] == levels[1]
        return ChannelCheck(channels, 1.0 if same else 0.0, levels)
    return ChannelCheck(channels, float(np.corrcoef(left, right)[0, 1]), levels)


def plan(mode: str, found: ChannelCheck) -> tuple:
    """(channel indexes to transcribe, why the clip is heard as one mix instead). No indexes means
    the usual mono mix."""
    if mode == MIX:
        return [], None
    if found.channels < 2:
        return [], "the clip is mono"
    if found.correlation is not None and found.correlation >= SAME_SOUND_CORRELATION:
        return [], "its two channels carry the same sound"
    if mode == LOUDER:
        return [0 if found.levels[0] >= found.levels[1] else 1], None
    return [0, 1], None


def fallback_note(count: int):
    """The run's note for clips that were heard as one mix although the arm asked for its channels."""
    if not count:
        return None
    clips = "clip was" if count == 1 else "clips were"
    return (f"{count} {clips} mono or had near-identical channels, so the channel setting heard them "
            "as one mix, as the default does.")


# ---------------------------------------------------------------------------
# Merging what each ear heard
# ---------------------------------------------------------------------------

def normalised_text(text: str) -> str:
    """Letters and digits only, width- and case-folded, so punctuation and spacing that differ
    between two hearings don't hide that they are the same words in Chinese, Japanese or Korean."""
    folded = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(ch for ch in folded if unicodedata.category(ch)[0] in ("L", "N"))


def text_similarity(a: str, b: str) -> float:
    a, b = normalised_text(a), normalised_text(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _conflict(a: dict, b: dict) -> bool:
    shared = min(a["end"], b["end"]) - max(a["start"], b["start"])
    shorter = min(a["end"] - a["start"], b["end"] - b["start"])
    return shared > 0 and shared >= OVERLAP_SHARE * max(shorter, 1e-6)


def _measure(seg: dict, key: str):
    return mean_word_probability(seg.get("words")) if key == "words" else seg.get("confidence")


def _better(a: tuple, b: tuple) -> tuple:
    """The one of two conflicting lines (channel, segment, level) to keep. The same words heard in both
    ears are told apart by how sure the recogniser was of each word; different words by the line's own
    confidence; either falls back to the other measure, then to the louder side."""
    duplicate = text_similarity(a[1].get("text"), b[1].get("text")) >= SAME_TEXT_SIMILARITY
    for key in (("words", "confidence") if duplicate else ("confidence", "words")):
        va, vb = _measure(a[1], key), _measure(b[1], key)
        if va is not None and vb is not None and va != vb:
            return a if va > vb else b
    return a if a[2] >= b[2] else b


def merge(heard: dict, levels: tuple = ()) -> list:
    """One time-ordered segment list from {channel index: that channel's segments}. Each kept segment
    is one channel's own, unchanged, so its words always spell its text. A segment is kept unless it
    shares most of its time with a better one from the other ear (_better). Matching is by time only."""
    pool = sorted(((ch, seg, levels[ch] if ch < len(levels) else 0.0)
                   for ch, segs in heard.items() for seg in segs
                   if normalised_text(seg.get("text"))),
                  key=lambda c: (c[1]["start"], c[1]["end"], c[0]))
    kept: list = []
    for cand in pool:
        rivals = [k for k in kept if k[0] != cand[0] and _conflict(k[1], cand[1])]
        if all(_better(k, cand) is cand for k in rivals):
            kept = [k for k in kept if not any(k is r for r in rivals)] + [cand]
    kept.sort(key=lambda c: (c[1]["start"], c[1]["end"], c[0]))
    return [seg for _ch, seg, _lvl in kept]
