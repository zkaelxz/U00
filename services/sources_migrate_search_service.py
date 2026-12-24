"""services/sources_migrate_search_service.py -- Finding a series on the other sources before a move: who is asked, which matches are opened and how they rank.

Names, author and chapters of the series being moved come from storage, and its own source is
left out unless it is asked for by name, so a dead site is never contacted. Only the best few
matches are opened, through their adapters' paced clients, within a request and a time limit and
never with a browser. The move itself is in sources_move_service.
"""
import time
from dataclasses import dataclass

import background_jobs
import db
from lib.errors import InvalidInputError, UnsupportedOperationError
from services import ownership_service, sources_cover_service, title_alias_service
from services import sources_move_service as moves
from services import sources_save_service as saves
from services import sources_search_service as search
from services.sources_registry_service import import_supported, list_tracked
from services.sources_tracking_service import check_media
from sources import extension_marker, health, registry, series_match, store
from sources.http_transport import Cancelled
from sources.models import ChallengeDetected, ContentHidden, SearchResult, SourceError

_LIGHT_ORDER = {health.GREEN: 0, health.YELLOW: 1, health.RED: 2}
_READS = ("get_pages", "get_chapter_text", "get_audio_url")


@dataclass(frozen=True)
class _Moving:
    """The series to move, as it is stored here."""
    source: str                 # "" for a folder that belongs to no source here any more
    series_id: str
    names: tuple                # most trusted first
    authors: tuple = ()
    chapters: tuple = ()        # titles
    drama: dict | None = None
    folder: tuple | None = None     # set for a saved series
    taken: frozenset = frozenset()  # (source, series_id) it can't be moved to


@dataclass
class _Match:
    entry: SearchResult
    verdict: series_match.Verdict
    tracked: bool
    light: int
    opened: dict | None = None      # read_series' answer
    needs_open: bool = False        # the person can get further than this search
    error: dict | None = None

    @property
    def rank(self) -> tuple:
        # Every match that isn't proven has the same highest score, so the closer name goes first there.
        return -round(self.verdict.score, 4), -round(self.verdict.title, 4), self.light


# ---------------------------------------------------------------------------
# The series to move
# ---------------------------------------------------------------------------

def _tracked(source: str, series_id: str, principal) -> _Moving:
    series_id = search.clean_series_id(series_id)
    row = moves.movable_row(source, series_id, principal)
    drama = db.get_drama(row["drama_id"]) if row["drama_id"] is not None else None
    shown = drama if drama is not None and ownership_service.can_see_drama(principal, drama["id"]) else {}
    return _Moving(source, series_id,
                   (row["title"] if row["title"] != series_id else "", shown.get("title_zh"), shown.get("title_en")),
                   (shown.get("author"), shown.get("author_romanized")),
                   tuple(c["title"] for c in moves.one_per_chapter(source, store.known_chapters(source, series_id))), drama,
                   # Only those the principal may see: that someone else tracks a series is not theirs to learn.
                   taken=frozenset((r["source"], r["series_id"]) for r in list_tracked(principal)))


def _saved(source_dir: str, series_dir: str, principal) -> _Moving:
    folder, chapters = moves.saved_series(source_dir, series_dir, principal)
    # A series folder is named "Title [id]", in a folder named after its source.
    title, _, series_id = series_dir.rpartition(" [")
    source = next((name for name, cls in registry.adapter_classes().items()
                   if saves.safe_name(cls.display_name or name, "source") == source_dir), "")
    return _Moving(source, series_id.removesuffix("]"), (title or series_dir,),
                   chapters=tuple(c["title"] for c in chapters), folder=folder)


def _with_other_names(titles, user_id) -> tuple:
    """`titles` and what the Library calls the same series in other languages."""
    titles = [t for t in titles if (t or "").strip()]
    return tuple(dict.fromkeys(titles + [
        other for title in titles for name in series_match.translations_in(title)
        for other in title_alias_service.stored_aliases(series_match.search_text(name), user_id, exact=True)]))


# ---------------------------------------------------------------------------
# Which sources are asked
# ---------------------------------------------------------------------------

def _reads(adapter) -> str | None:
    return next((m for m in _READS if adapter.supports(m)), None)


def _fits(adapter, moving: _Moving, reads: str | None) -> bool:
    """Whether the source holds the same kind of work: the linked title's by the rule an import
    follows, else the old source's."""
    if moving.drama is None:
        return reads in (None, _reads(adapter))
    try:
        check_media(adapter.name, moving.drama)
    except InvalidInputError:
        return False
    return import_supported(adapter)


def _sources_to_ask(moving: _Moving, names) -> frozenset:
    for name in names or ():
        search.enabled_source(name)
    skipped = extension_marker.marked_sources()
    old = registry.adapter_classes().get(moving.source)
    reads = "get_pages" if moving.folder else _reads(old()) if old else None
    asked = frozenset(
        a.name for a in registry.enabled_adapters()
        if a.name not in skipped and (a.name in names if names else a.name != moving.source)
        and a.supports("search") and a.supports("get_chapters") and _fits(a, moving, reads))
    if not asked:
        raise UnsupportedOperationError("None of your sources can be searched for this series.",
                                        details={"reason": "NOT_SUPPORTED"})
    return asked


# ---------------------------------------------------------------------------
# The matches
# ---------------------------------------------------------------------------

def _is_itself(entry, moving: _Moving, user_id) -> bool:
    """A match that is the series being moved."""
    if moving.folder is None:
        return (entry.source, str(entry.series_id)) == (moving.source, moving.series_id)
    # The folder name holds the id as a file name can spell it.
    return ((entry.source, saves.safe_name(entry.series_id, "id")) == (moving.source, moving.series_id)
            or store.save_folder(entry.source, entry.series_id, user_id) == moving.folder)


def _matches(results, wanted: series_match.Wanted, moving: _Moving, user_id) -> list:
    """The listings close enough to show, best first."""
    entries = {(e.source, str(e.series_id)): e for m in results for e in m.entries}
    lights = {source: _LIGHT_ORDER[health.light(source)] for source, _ in entries}
    found = [_Match(e, series_match.judge(wanted, [e.title]), key in moving.taken, lights[key[0]])
             for key, e in entries.items()]
    found = [m for m in found if m.verdict.tier and not _is_itself(m.entry, moving, user_id)]
    return sorted(found, key=lambda m: m.rank)[:series_match.MAX_SHOWN]


class _EnoughRequests(Cancelled):
    """A match used up the requests it may cost."""


def _open(match: _Match, requests_left: int, cancelled) -> int:
    """Reads a match's page and chapter list; returns how many requests it sent."""
    source, series_id = match.entry.source, str(match.entry.series_id)
    give_up_at = time.monotonic() + series_match.VERIFY_SECONDS_EACH
    adapter = registry.get_adapter(source, cancel_check=lambda: cancelled() or time.monotonic() > give_up_at)
    adapter.allow_browser = False
    allowed, sent = min(requests_left, series_match.VERIFY_REQUESTS_EACH), []
    send = adapter.client.transport

    # Counted at the transport, where retries and the pages of a long list are requests like any other.
    def limited(*args, **kwargs):
        if len(sent) >= allowed:
            raise _EnoughRequests("This match needs too many requests to compare.")
        sent.append(1)
        return send(*args, **kwargs)

    adapter.client.transport = limited
    try:
        opened = search.read_series(adapter, search.clean_series_id(series_id))
        match.needs_open = len(opened["chapters"]) > series_match.MAX_CHAPTERS
        match.opened = None if match.needs_open else opened
    except Cancelled:
        # Opened by the person, the same page has no such limit.
        match.needs_open = not cancelled()
    except Exception as e:
        match.error = search.error_view(e, source)
        match.needs_open = isinstance(e, (ChallengeDetected, ContentHidden)) or (
            isinstance(e, SourceError) and health.category(e.reason.value) == "needs_sign_in")
    return len(sent)


def _verify(matches: list, wanted: series_match.Wanted, moving: _Moving, cancelled, on_progress) -> None:
    """Opens the best matches and judges them again by author and chapters."""
    best = [m for m in matches if m.verdict.title >= series_match.VERIFY_MIN_TITLE
            and not m.tracked][:series_match.VERIFY_TOP]
    if len(moving.chapters) > series_match.MAX_CHAPTERS:
        for match in best:
            match.needs_open = True
        return
    left = series_match.VERIFY_MAX_REQUESTS
    for n, match in enumerate(best, 1):
        if cancelled() or left <= 0:
            return
        on_progress(n, len(best))
        left -= _open(match, left, cancelled)
        if match.opened is None:
            continue
        info, chapters = match.opened["info"] or {}, match.opened["chapters"]
        titles = moves.as_saved_titles(chapters) if moving.folder else [c["title"] for c in chapters]
        match.verdict = series_match.judge(
            wanted, [match.entry.title, info.get("title"), *info.get("alt_titles", ())], info.get("authors", ()), titles)


def _view(match: _Match) -> dict:
    notice = (match.opened or {}).get("notice")     # why the chapter list is not complete
    return {**search.entry_view(match.entry), "tier": match.verdict.tier, "verified": match.opened is not None,
            "needs_open": match.needs_open, "error": match.error, "already_tracked": match.tracked,
            "reasons": list(match.verdict.reasons), "flags": [*match.verdict.flags, *([notice] if notice else [])]}


# ---------------------------------------------------------------------------
# The job
# ---------------------------------------------------------------------------

def _search_job(job_id: str, moving: _Moving, wanted: series_match.Wanted, query: str, aliases: list,
                sources: frozenset, user_id) -> None:
    def cancelled():
        return background_jobs.is_cancel_requested(job_id)

    def progress(frac, text):
        background_jobs.update_progress(job_id, frac, text)

    res, errors, _ = search.ask_sources(
        job_id, sources.__contains__, query, aliases,
        lambda answered, asked: progress(0.6 * answered / max(asked, 1), f"Asked {answered} of {asked} sites"))
    matches = _matches(res.results, wanted, moving, user_id)
    _verify(matches, wanted, moving, cancelled,
            lambda n, of: progress(0.6 + 0.4 * (n - 1) / of, f"Checking match {n} of {of}"))
    matches = sorted((m for m in matches if m.verdict.tier), key=lambda m: m.rank)
    owner = sources_cover_service.owner_key(user_id)
    for m in matches:
        sources_cover_service.remember(owner, m.entry.source, m.entry.series_id, m.entry.cover_url, m.entry.url)
    background_jobs.set_result(job_id, {
        "kind": "migrate", "query": query, "cancelled": bool(cancelled()), "asked": len(res.per_source_counts),
        "candidates": [_view(m) for m in matches], "errors": errors,
        # For the move alone: get_job_result leaves it out.
        "opened": [m.opened for m in matches if m.opened]})


def start_migrate_search(kind: str, source: str, series_id: str, query=None, sources=None, principal=None) -> dict:
    """Starts the fixed-id search for a series on the other sources; 409 while one runs. `kind`
    "saved": `source` and `series_id` are the names of its folders. `query`: another name to look
    for. `sources`: ask only these. A series the principal may not move is refused like the move."""
    moving = (_saved if kind == "saved" else _tracked)(source, series_id, principal)
    user_id = ownership_service.user_id(principal)
    typed = search.plain_text(query, "The name", search.MAX_QUERY_LEN) if (query or "").strip() else ""
    names, typed_names = _with_other_names(moving.names, user_id), _with_other_names((typed,), user_id)
    if not names and not typed_names:
        raise InvalidInputError("This series has no stored name. Type one to search for it.")
    asked = _sources_to_ask(moving, sources)
    wanted = series_match.Wanted(names, tuple(a for a in moving.authors if a), moving.chapters, typed_names)
    # A typed name goes out as typed.
    ask_for, *aliases = ([n for t in typed_names for n in series_match.names_in(t)]
                         or [series_match.search_text(n) for t in names for n in series_match.names_in(t)])
    return search.start_job(search.MIGRATE_SEARCH_JOB_ID, _search_job, search.MIGRATE_SEARCH_JOB_ID, moving,
                            wanted, ask_for, aliases, asked, user_id, description="Search for a series on other sites",
                            run_settings={"source": source, "series_id": series_id})
