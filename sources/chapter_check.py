"""
sources/chapter_check.py -- checks one tracked series for new chapters, the
same simple shape as Mihon's library update: re-fetch the chapter list, diff
by chapter id against what's already known, and record anything new as a
notification. The cycle over every tracked series, its auto-import and CBZ
saving, and the scheduler are services/chapter_check_service.py.

It notifies; it does not download. Every check goes through the adapter's
own paced client, so a check hits a source no harder than a manual
chapter-list fetch would.
"""

import statistics

from . import health, http, ladder, store
from .models import FailureReason, FetchFailed

# Saved chapter-list validators older than this are ignored and the list
# is fetched in full, so a server that wrongly keeps answering 304 can't
# hide new chapters for longer than this.
VALIDATOR_MAX_AGE_SECONDS = 7 * 24 * 3600

# The check schedule. No series waits longer than the cap, so one that goes quiet or keeps
# failing is still looked at (unless the chosen interval is itself longer).
CHECK_CAP_SECONDS = 7 * 24 * 3600
MIN_RELEASE_GAPS = 3        # fewer gaps than this say nothing about a series' rhythm
RELEASE_FRACTION = 0.5      # start looking again this far into the usual gap
MAX_BACKOFF_DOUBLINGS = 8
# How long a chapter that keeps failing to save waits before the first of its slower tries.
FIRST_REST_SECONDS = 24 * 3600


def resting(attempts: int, last_attempt: float | None, now: float) -> bool:
    """Whether the auto-save leaves a chapter alone for now: once the site has failed to give it
    store.KEEPS_FAILING_AFTER times, each wait is double the last, up to the cap."""
    extra = attempts - store.KEEPS_FAILING_AFTER
    # A clock that was ahead when it was written must not hold the chapter back until it catches up.
    if extra < 0 or last_attempt is None or last_attempt > now:
        return False
    return now < last_attempt + min(FIRST_REST_SECONDS * 2 ** min(extra, MAX_BACKOFF_DOUBLINGS), CHECK_CAP_SECONDS)


def next_check_at(last_checked: float, arrivals: list, failures: int, floor_s: float, cap_s: float) -> float:
    """When a series is next worth checking: never sooner than `floor_s` after `last_checked`, later
    for one that releases rarely or keeps failing, and never later than `cap_s` after it.
    `arrivals` is store.chapter_arrivals' [(first_seen, count)]."""
    gaps = []
    for (before, _), (at, count) in zip(arrivals, arrivals[1:]):
        gaps += [(at - before) / count] * count
    due = last_checked + floor_s
    if len(gaps) >= MIN_RELEASE_GAPS:
        due = max(due, arrivals[-1][0] + min(cap_s, RELEASE_FRACTION * statistics.median(gaps)))
    if failures:
        due = max(due, last_checked + min(cap_s, floor_s * 2 ** min(failures, MAX_BACKOFF_DOUBLINGS)))
    return min(due, last_checked + cap_s)


def _bad_list(source: str, message: str, reason: FailureReason) -> FetchFailed:
    """The error for a list only this check can tell is wrong: to the adapter the fetch went well."""
    health.record_stage(source, health.CHAPTERS, reason.value)
    return FetchFailed(message, reason)


def check_series(adapter, row: dict, import_into=None) -> list:
    """Returns the ChapterInfo list of chapters that are new since the last
    check, and records them (known + a notification each, and what is still to
    be done with them: `import_into`, see store.record_new_chapters). None are
    new for a series that stopped being tracked while its list was read.

    The chapter list is fetched as a conditional re-poll. When
    the last poll was one plain GET that returned an ETag or Last-Modified,
    this poll sends them back; a 304 means nothing changed, so the list is
    neither downloaded nor parsed."""
    ladder.check_terms(adapter.name, adapter.capabilities())
    source, series_id = row["source"], row["series_id"]
    saved = store.poll_validators(source, series_id, max_age=VALIDATOR_MAX_AGE_SECONDS)
    with http.conditional_poll(**saved) as poll:
        try:
            chapters = adapter.get_chapters(series_id)
        except http.NotModified:
            chapters = None
        finally:
            if poll.untrusted_304:
                # The validated URL now redirects somewhere that answered
                # 304: forget the validators so the next poll is a full fetch.
                try:
                    store.save_poll_validators(source, series_id, None)
                except Exception:
                    pass
    if poll.not_modified:
        # Even if an adapter swallowed NotModified and returned something,
        # the one request it made said "unchanged".
        store.mark_checked(source, series_id)
        return []
    if chapters is None:
        raise TypeError("NotModified was raised outside this poll's own request")
    partial = getattr(adapter, "chapter_notice", "")
    if partial:
        # Nothing is recorded from a short list: the volumes it left out would
        # later come back as "new" chapters. The validators stay unsaved too,
        # so the next poll is a full fetch.
        raise _bad_list(source, f"Not checked: {partial}", FailureReason.HTTP_ERROR)
    known = store.known_chapter_ids(source, series_id)
    if not chapters and known:
        # A series that listed chapters before does not lose them all: a changed page or an
        # error page parsed to nothing, which must not read as "nothing new".
        raise _bad_list(source, "The site returned no chapters for a series that had some.",
                        FailureReason.LAYOUT_CHANGED)
    if getattr(adapter, "chapter_ids_change", False):
        store.record_other_copies(source, series_id, chapters)
    # Only what this call actually recorded: another process checking
    # the same series at the same moment gets the rest.
    new = store.record_new_chapters(source, series_id, chapters,
                                    # Optional: a passed-in adapter needn't subclass SourceAdapter.
                                    getattr(adapter, "chapter_ids_are_places", False), import_into)
    if new is None:
        return []
    # Saved only after the new chapters are recorded, so a 304 next time
    # can never hide a chapter this poll saw. Best effort: failing here
    # must not stop the auto-import of chapters already recorded (the old
    # validators then just get a 200 next time).
    try:
        store.save_poll_validators(source, series_id, poll.validators())
    except Exception:
        pass
    store.mark_checked(source, series_id)
    return new


def owed_in_list(adapter, source: str, series_id: str, chapter_ids, listed) -> dict:
    """Which listed chapter each of `chapter_ids` (asked for or owed) is now, as {listed id: asked id}.
    On a site whose chapter ids change, an id the list no longer has is found again by the title it was
    recorded with: the check files the copy listed now as known with no notice (record_other_copies), so
    nothing would offer the chapter again if the old id were dropped as no longer on the site.
    A title two listed chapters share ("Extra") matches neither, so an owed chapter is never settled
    as another one; an id with no known title can't be found again either and stays missing."""
    asked = [str(c) for c in chapter_ids]
    listed_ids = {str(c.chapter_id) for c in listed}
    owed = {c: c for c in asked if c in listed_ids}
    missing = [c for c in asked if c not in listed_ids]
    if missing and getattr(adapter, "chapter_ids_change", False):
        title_of = {c["chapter_id"]: c["title"] for c in store.known_chapters(source, series_id) if c["title"]}
        by_title, shared = {}, set()
        for ch in listed:
            if ch.title and by_title.setdefault(ch.title, str(ch.chapter_id)) != str(ch.chapter_id):
                shared.add(ch.title)
        for title in shared:
            del by_title[title]
        for c in missing:
            if (copy := by_title.get(title_of.get(c, ""))) is not None:
                owed.setdefault(copy, c)
    return owed
