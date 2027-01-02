"""Quick read's temporary results cache and per-title memory on disk: size- and age-limited,
never a saved series or title."""

import functools
import hashlib
import json
import logging
import os
import re
import threading
import time
from urllib.parse import urlsplit

import db
from lib import atomic_write

MAX_BYTES = 400 * 1024 * 1024
MAX_AGE_SECONDS = 14 * 24 * 3600
# Names and he/she cost a read of the whole series to relearn, and hold no pages.
MEMORY_MAX_AGE_SECONDS = 180 * 24 * 3600
DIRNAME = "quick_read_cache"
_lock = threading.Lock()
log = logging.getLogger(__name__)


def _dir() -> str:
    # Beside the library, not in its tmp folder: the temp sweep removes anything older than a day.
    path = os.path.join(db.LIBRARY_DIR, DIRNAME)
    os.makedirs(path, exist_ok=True)
    return path


# Two hand-set versions, so a drawing fix does not make every chapter already paid for be read again.
# Bump when a change makes a cached page or translation wrong to serve again (code under PIPELINE_PATHS);
# an app update that leaves those results alone keeps every chapter already paid for.
# READ_VERSION: the reading, OCR or translating is now different or wrong for a cached page. Costs a re-read.
# DRAW_VERSION: only the erasing or lettering is. A cached read is redrawn from its kept regions, no paid call.
# "2": caption, erase and lettering fixes that landed after "1" was set; a page cached before them kept the old look.
# "3": a sign on a dark band is erased inside the band and lettered along it.
# "4": lettering ringed by a thin white halo on a tone glow over black is erased.
# "5" (DRAW_VERSION only): near-black balloons the outline check missed are erased to their own tone, not painted white.
# "6" (READ_VERSION only): Korean balloons with word spaces are read as lines, not columns.
# "6" (DRAW_VERSION only): haloed lettering on a narrow dark patch is erased to the patch's tone, not inpainted pale.
# "7" (DRAW_VERSION only): a white balloon on a black panel is no longer painted black, and tiny lettering the text mask missed is erased.
# "8" (DRAW_VERSION only): a shout balloon's spike ring is left alone, only the paper inside it is erased.
# "9" (DRAW_VERSION only): a stroke the text mask covers most of is erased whole, not redrawn from its cut end.
# "10" (DRAW_VERSION only): censor bars and mosaic are left as drawn, not painted over.
# "11" (DRAW_VERSION only): art near erased lettering, stamps and captions is kept, and a sign without lettering is not painted over.
# "12" (DRAW_VERSION only): pale coloured captions and letters touching art are erased, and notes and hearts are no empty boxes.
# "13" (DRAW_VERSION only): the texts of two balloons drawn into each other keep apart.
# "13" (DRAW_VERSION only): plain paper under erased lettering gets its own colour, no smudges, and a small drawing in a balloon stays whole.
# "13" (DRAW_VERSION only): English sits in the middle of its balloon, off the drawings in it, and tiny text outside balloons is larger.
# "13" (DRAW_VERSION only): the art between the letters of a kana sound effect is kept.
# "13" (DRAW_VERSION only): see-through grey and brown balloons are cleaned to their own tone and lettered in white or black, whichever reads.
# "14" (DRAW_VERSION only): boxes drawn tight round the letters are cleaned and lettered like loose ones, and a line that fits is not shortened.
# "15" (DRAW_VERSION only): long lines stay inside their balloon or off the frame beside them, and speech on blank paper is set larger.
# "7" (READ_VERSION only): text on the edge of a joined picture is read and lettered, and a caption boxed twice is lettered once.
# "16" (DRAW_VERSION only): the glow of lettering on a pale speckled ground is sampled from the text mask and erased.
# "8" (READ_VERSION only): small and medium Korean sound words the finder scores under its bar are read and lettered.
# "32" (DRAW_VERSION only): CC Wild Words is lettered in capitals for every source language.
# "33" (DRAW_VERSION only): the lettering of a see-through balloon that fades to pale is found against each row's own ground, so the pale end is no longer painted over.
# "9" (READ_VERSION only): a balloon the detector boxed twice, the second box over part of it, is read once.
# "10" (READ_VERSION only): a story caption on a guessed cover page is translated; titles and logos stay as drawn.
# "17" (DRAW_VERSION only): the faded rim of a wide glow past the grown mask is erased, so no blurred ghost of the lettering stays.
# "18" (DRAW_VERSION only): light lettering with a glow gets a thin edge in the glow colour, and a tiny caption may use the blank ground round its box.
# "19" (DRAW_VERSION only): sound words lose the asterisks the translator put round them.
# "20" (DRAW_VERSION only): a sign whose lettering has a dark edge is erased by the mask, and its light English keeps an edge.
# "21" (DRAW_VERSION only): a dark-edged sign's glow is erased out to where it fades, and one the picture cuts off is painted over whole.
# "22" (DRAW_VERSION only): black lettering in a white rim on dark or toned art is erased with its rim, and its English uses the whole box.
# "23" (DRAW_VERSION only): a faint tinted glow on flat pale ground is erased out to where it fades.
# "11" (READ_VERSION only): a short Korean word floating on the art starts its English near its own lettering, not at the balloon scale.
# "24" (DRAW_VERSION only): Korean balloon lettering that the dark-ink threshold measures far too small starts its English from the text mask's size.
# "25" (DRAW_VERSION only): a text whose start is already at the normal size step is not put on the small step by a page of big balloons.
# "26" (DRAW_VERSION only): a pale glow of one hue round light lettering on art that is not flat is erased, hair beside it kept.
# "28" (DRAW_VERSION only): a caption or sign on the art larger than the big size step starts at it, not at the balloons' step; a sign blended into the art is lettered across its whole box.
# "29" (DRAW_VERSION only): a column of letters on the art whose English has chopped words gets more room at any size.
# "30" (DRAW_VERSION only): a balloon cut between two pictures of a request is read once across the seam and lettered whole in both.
# "31" (DRAW_VERSION only): loose speech with chopped words gets more room, and lettering across two flat grounds leaves no specks.
# "12" (READ_VERSION only): Korean balloons are read by Hayai OCR beside RapidOCR, and Japanese ones by weights tuned on Korean and Chinese too, so cached reads are wrong to serve.
# "13" (READ_VERSION only): a lone syllable only Hayai OCR sees in a box RapidOCR finds empty is no longer kept as a line.
READ_VERSION = "13"
DRAW_VERSION = "33"
# Path prefixes of that code; tools/check_change.py reads this tuple (by AST) to hint at a bump.
# One tuple: scanlate/ holds both the read and the draw code, so splitting it would only mislead.
PIPELINE_PATHS = ("image_ocr/", "comic/page_turns.py", "scanlate/", "engine_backends/", "translate/translation_guide.py")
# Entries of the read step alone, kept apart from the finished pages so a new Look or width can redraw them.
READ_PREFIX = "read-"


def read_version() -> str:
    return READ_VERSION


def draw_version() -> str:
    return DRAW_VERSION


def pipeline_version() -> str:
    """The version of a finished page. Equal pairs give the one-value string the cache used before the
    split, so existing entries stay valid; an unequal pair has a slash and never matches it."""
    return READ_VERSION if READ_VERSION == DRAW_VERSION else f"{READ_VERSION}/{DRAW_VERSION}"


def make_key(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, default=str, sort_keys=True).encode()).hexdigest()


def _path(key: str) -> str:
    return os.path.join(_dir(), key + ".json")


def get(key: str | None) -> dict | None:
    if not key:
        return None
    path = _path(key)
    try:
        with open(path, "r", encoding="utf-8") as f:
            stored = json.load(f)
        # Age counts from the first save: the touch below only orders the size sweep, so an entry
        # that keeps being read still expires and its page is read again with current code.
        if time.time() - float(stored["saved_at"]) > float(stored.get("max_age", MAX_AGE_SECONDS)):
            return None
        os.utime(path)   # the sweep drops the least recently used first
        return stored["result"]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # A missing entry is the normal miss; anything else means a damaged file the page is re-read over.
        log.warning("Quick read cache entry %s unreadable: %s", key[:12], type(exc).__name__)
        return None


def chapter_label(url: str) -> str:
    """What a chapter link is called inside the cache: host and path only, so the same chapter opened
    with another query string or a trailing slash is still the one cleared."""
    split = urlsplit(str(url or "").strip())
    path = split.path.rstrip("/")
    host = (split.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]   # the phone's done list drops it too, so both name one chapter the same way
    return hashlib.sha256(f"{host}{path}".encode()).hexdigest()[:16]


def series_label(url: str) -> str:
    return hashlib.sha256(("series:" + title_key(url)).encode()).hexdigest()[:16]


def labels_for(url: str) -> list:
    """Hashes, not links, so the cache folder never holds a reading history."""
    return [chapter_label(url), series_label(url)] if url else []


def reader_label(user_id) -> str:
    """Tags the pages an account was given, so a member clears and counts only those. Not a secret: account ids
    are small numbers, so anyone who can open the cache folder can tell whose pages are whose."""
    return hashlib.sha256(f"reader:{user_id}".encode()).hexdigest()[:16]


def put(key: str | None, result: dict, max_age: int = MAX_AGE_SECONDS, labels=()) -> None:
    if not key:
        return
    path = _path(key)
    try:
        with _lock:
            # The same bytes can be the page of two chapters (a shared credit page): both stay clearable.
            _write(path, [*_labels_of(path), *labels], time.time(), max_age, result)
            _sweep()
    except OSError:
        return   # a cache that cannot write only costs the next read its speed


def _write(path: str, labels, saved_at: float, max_age, result) -> None:
    tmp = path + ".part"
    merged = list(dict.fromkeys(labels))[-MAX_LABELS:]
    with open(tmp, "w", encoding="utf-8") as f:
        # Labels come first: clear() reads only the head of each entry to find its chapter.
        json.dump({"labels": merged, "saved_at": saved_at, "max_age": max_age, "result": result}, f)
    atomic_write.replace_file(tmp, path)


def add_labels(key: str | None, labels) -> None:
    """Adds labels to a kept entry, and to the entry an address entry points at; the page's age is kept, so
    serving it from the cache never makes it last longer."""
    labels = [label for label in labels if label]
    if not key or not labels:
        return
    path = _path(key)
    # Most hits are by someone already recorded; the head answers that without loading the redrawn page.
    # An address entry and its page are labelled together, so the page needs no look either.
    if set(labels) <= set(_labels_of(path)):
        return
    try:
        with _lock:
            with open(path, "r", encoding="utf-8") as f:
                stored = json.load(f)
            if not set(labels) <= set(stored.get("labels") or ()):
                _write(path, [*(stored.get("labels") or ()), *labels], float(stored["saved_at"]),
                       stored.get("max_age", MAX_AGE_SECONDS), stored["result"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return   # gone or damaged: there is no page to record a reader on
    result = stored.get("result")
    alias = result.get("alias") if isinstance(result, dict) else None
    if isinstance(alias, str) and alias != key:
        add_labels(alias, labels)


_LABELS_HEAD = re.compile(r'^\{"labels": \[((?:"[0-9a-f]{16}"(?:, )?)*)\]')
MAX_LABELS = 40
_HEAD_BYTES = 40 * 20 + 16   # room for MAX_LABELS labels ahead of the result


def _head_labels(head: str) -> list:
    found = _LABELS_HEAD.match(head)
    return re.findall(r"[0-9a-f]{16}", found.group(1)) if found else []


def _labels_of(path: str) -> list:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return _head_labels(f.read(_HEAD_BYTES))
    except (OSError, ValueError):
        return []


def clear(chapter_urls=(), series_urls=(), reader: str | None = None) -> set:
    """Removes every cached page of the given chapters and of every chapter of the given series' titles (only
    those given to reader, when named); the keys removed, so the in-memory copies can go too. An entry cached
    before labels existed has none and stays until it expires: its chapter is not known."""
    wanted = {chapter_label(u) for u in chapter_urls if u} | {series_label(u) for u in series_urls if u}
    removed = set()
    if not wanted:
        return removed
    with _lock:
        folder = _dir()
        for name in os.listdir(folder):
            if not name.endswith(".json"):
                continue
            full = os.path.join(folder, name)
            try:
                with open(full, "r", encoding="utf-8") as f:
                    head = f.read(_HEAD_BYTES)
                labels = set(_head_labels(head))
                if wanted & labels and (reader is None or reader in labels):
                    os.remove(full)
                    if not name.startswith(READ_PREFIX):
                        removed.add(name[:-len(".json")])   # counted as pages; the read goes with them unseen
            except (OSError, ValueError):
                continue
    return removed


_HEAD_TIMES = re.compile(r'"saved_at": ([0-9.]+), "max_age": ([0-9.]+)')
_STATS_HEAD_BYTES = _HEAD_BYTES + 160   # the times follow up to MAX_LABELS labels


def _page_entries(include_reads: bool = False, reader: str | None = None) -> list:
    """(path, size, saved_at) of every page entry, or of those given to reader. Title memory is left out: it
    holds no pages, is tiny and costs a whole series to relearn. Read entries are left out unless asked for:
    they are not pages the person sees, so Settings does not count them. saved_at falls back to the file time
    when the head has no times."""
    folder = _dir()
    entries = []
    for name in os.listdir(folder):
        if not name.endswith(".json") or (name.startswith(READ_PREFIX) and not include_reads):
            continue
        full = os.path.join(folder, name)
        try:
            stat = os.stat(full)
            with open(full, "r", encoding="utf-8") as f:
                head = f.read(_STATS_HEAD_BYTES)
        except (OSError, ValueError):
            continue
        if reader is not None and reader not in _head_labels(head):
            continue
        times = _HEAD_TIMES.search(head)
        saved_at, max_age = (float(times.group(1)), float(times.group(2))) if times else (stat.st_mtime, MAX_AGE_SECONDS)
        if max_age < MEMORY_MAX_AGE_SECONDS:
            entries.append((full, stat.st_size, saved_at))
    return entries


def stats(reader: str | None = None) -> dict:
    """What the page entries (those given to reader, when named) take on disk and how long the oldest has been kept."""
    with _lock:
        entries = _page_entries(reader=reader)
        # Kept reads take disk under the same cap, so they count toward the bytes but not the pages.
        reads = sum(size for _, size, _ in _page_entries(include_reads=True, reader=reader)) - sum(
            size for _, size, _ in entries)
    oldest = min((saved for _, _, saved in entries), default=None)
    return {"bytes": sum(size for _, size, _ in entries) + reads, "pages": len(entries),
            "oldest_days": 0 if oldest is None else max(0, int((time.time() - oldest) // 86400))}


def clear_pages(older_than_days: int | None = None, reader: str | None = None) -> set:
    """Removes every page entry, or only those first saved more than older_than_days ago, of everyone or only
    those given to reader; the keys removed, so the in-memory copies can go too."""
    cutoff = None if older_than_days is None else time.time() - older_than_days * 86400
    removed = set()
    with _lock:
        for full, _, saved_at in _page_entries(include_reads=True, reader=reader):
            if cutoff is not None and saved_at > cutoff:
                continue
            try:
                os.remove(full)
                name = os.path.basename(full)[:-len(".json")]
                if not name.startswith(READ_PREFIX):
                    removed.add(name)   # the count is of pages; a read entry goes with them unseen
            except OSError:
                continue
    return removed


def _expired(path: str, now: float) -> bool:
    try:
        with open(path, "r", encoding="utf-8") as f:
            stored = json.load(f)
        return now - float(stored["saved_at"]) > float(stored.get("max_age", MAX_AGE_SECONDS))
    except OSError:
        return False   # in use or gone: the next sweep looks again
    except (ValueError, KeyError, TypeError):
        return True    # get() could never serve it


def _sweep() -> None:
    folder = _dir()
    now = time.time()
    entries = []
    for name in os.listdir(folder):
        full = os.path.join(folder, name)
        try:
            stat = os.stat(full)
        except OSError:
            continue
        # Serving an entry touches it, and an entry is never served past its own limit, so a file
        # is opened only once untouched for the shortest limit: an expired page entry goes at the
        # first write at most that long after it expired, instead of lasting as long as a
        # title's memory.
        untouched = now - stat.st_mtime
        if (name.endswith(".part") or untouched > MEMORY_MAX_AGE_SECONDS
                or (untouched > MAX_AGE_SECONDS and _expired(full, now))):
            try:
                os.remove(full)
            except OSError:
                pass
            continue
        entries.append((stat.st_mtime, stat.st_size, full))
    total = sum(size for _, size, _ in entries)
    if total <= MAX_BYTES:
        return
    # Title memory is tiny and costs a whole series to relearn: only page entries make room.
    pages = {path for path, _, _ in _page_entries(include_reads=True)}
    # A read entry is what saves a paid read, so the finished pictures (cheap to redraw from it) go first.
    for _, size, full in sorted(entries, key=lambda e: (os.path.basename(e[2]).startswith(READ_PREFIX), e[0])):
        if total <= MAX_BYTES:
            break
        if full not in pages:
            continue
        try:
            os.remove(full)
            total -= size
        except OSError:
            pass


# A chapter slug such as "psycho-eyes-chapter-1", "ep12" or "第3话"; what precedes it names the title.
_CHAPTER_PART = re.compile(r"(?i)(?:^|[-_.])(?:chapter|chap|ch|episode|ep|capitulo|raw)[-_.]?\d.*$"
                           r"|^第?\d+(?:[.-]\d+)*(?:话|話|回|화|章)?$|^(?:chapter|ch|ep|episode)$")


@functools.lru_cache(maxsize=256)
def title_key(url: str) -> str:
    """The title a chapter link belongs to, so Quick read's memory of names, pronouns and
    language carries from one chapter to the next: the source adapter's series id when one
    serves the link, else the link with its chapter part cut. A link with no chapter part to
    cut stays as it is, so it is never merged with another title's."""
    url = str(url or "")
    try:
        from sources import registry
        cls = registry.adapter_class_for_url(url)
        # Parsing a link needs no client; a stand-in keeps the adapter from building one.
        parsed = cls(client=object(), allow_adult=False).parse_url(url) if cls else None
    except Exception:
        cls, parsed = None, None
    if cls is not None and parsed and parsed[0] == "series":
        return f"{cls.name}:{parsed[1]}"
    if cls is not None and parsed and parsed[0] == "chapter" and getattr(parsed[1], "series_id", None):
        return f"{cls.name}:{parsed[1].series_id}"
    split = urlsplit(url)
    parts = [p for p in split.path.split("/") if p]
    cut = _CHAPTER_PART.sub("", parts[-1]) if parts else ""
    if not parts or cut == parts[-1]:
        return url
    parts = [*parts[:-1], cut] if cut else parts[:-1]
    if not parts:
        return url
    return f"{(split.hostname or '').lower()}/{'/'.join(parts)}"


def source_language(url: str) -> str:
    """The comic language a link's source adapter serves ("" when none, or several)."""
    try:
        from sources import registry
        cls = registry.adapter_class_for_url(str(url or ""))
    except Exception:
        return ""
    languages = list(getattr(cls, "languages", None) or [])
    return languages[0] if len(languages) == 1 and languages[0] in ("zh", "ja", "ko") else ""


def _memory_key(title: str) -> str:
    return make_key("title-memory", title)


def title_memory(title: str) -> dict:
    """{"names", "cast", "language"} Quick read kept for a title, or {}."""
    hit = get(_memory_key(title)) if title else None
    return hit if isinstance(hit, dict) else {}


def remember_title(title: str, memory: dict) -> None:
    if title:
        put(_memory_key(title), memory, MEMORY_MAX_AGE_SECONDS)
