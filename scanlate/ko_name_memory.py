"""Keeps a run's RapidOCR Korean reads so a name Hayai spells like a common word can be put back."""
import difflib
import re
import threading
import unicodedata

_HANGUL_ONLY = re.compile(r"[^\uac00-\ud7af]")
_MAX_READS = 4000


def _syllables(text: str) -> str:
    return _HANGUL_ONLY.sub("", unicodedata.normalize("NFC", text))


class KoreanNameMemory:
    """Hayai reads a made-up name as the nearest common word (서을이 as 서음이) and RapidOCR does not. When the
    two reads differ in exactly one syllable and RapidOCR's three syllables around it already stood in an
    earlier box of the same run, that spelling is the name, so RapidOCR's syllable wins. A name first met in
    a box is not known yet and keeps Hayai's read; one repeated sighting is enough because a misread that
    lands on the same three syllables twice is unlikely."""

    def __init__(self, known_names=()):
        # The title's glossary names count as already seen, so a name's first mention can be put right too.
        self._reads: list[str] = [n for n in map(_syllables, known_names) if n]
        self._lock = threading.Lock()

    def correct(self, hayai: str, rapid: str) -> str:
        """Hayai's text with RapidOCR's syllable put back where an earlier box backs it; the reads are then remembered."""
        rs = _syllables(rapid)
        with self._lock:
            known = list(self._reads)
            if rs:
                self._reads.append(rs)
                del self._reads[:-_MAX_READS]
        return _put_back(hayai, rs, known) if rs else hayai


def _put_back(hayai: str, rs: str, known: list[str]) -> str:
    hs = _syllables(hayai)
    if not hs:
        return hayai
    swaps = {}
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, hs, rs, autojunk=False).get_opcodes():
        # Three syllables of context, so the edge of a line (no neighbour) is never trusted.
        if tag == "replace" and i2 - i1 == 1 and j2 - j1 == 1 and j1 >= 1 and j2 < len(rs):
            if any(rs[j1 - 1:j2 + 1] in earlier for earlier in known):
                swaps[i1] = rs[j1]
    if not swaps:
        return hayai
    out, n = [], 0
    for ch in hayai:
        if "\uac00" <= ch <= "\ud7af":
            ch = swaps.get(n, ch)
            n += 1
        out.append(ch)
    return "".join(out)
