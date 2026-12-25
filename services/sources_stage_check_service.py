"""services/sources_stage_check_service.py -- "Check now" for one source: at most one paced request per stage of a fetch, so its health says which stages work without waiting for someone to use them."""

import time

import background_jobs
from lib.errors import DependencyUnavailableError, InvalidInputError, UnsupportedOperationError
from services import sources_registry_service as registry_svc
from services import sources_search_service as search
from services.sources_url_service import fail_job
from sources import base, chapter_order, health, ladder, registry
from sources.http import RequestLimitReached
from sources.models import ChallengeDetected, FailureReason, SourceError

# A word some title on nearly any site has, by the site's language.
_COMMON_WORDS = {"zh": "世界", "ja": "世界", "ko": "사랑"}

# Why a stage's line did not change. Fixed texts: an adapter's own can name the work or its address.
_ONE_IS_NOT_ENOUGH = "Not checked: this site needs more than one request here."
_NOTHING_TO_OPEN = "Not checked: there was nothing to open."
_EMPTY = "The site's answer was empty, which doesn't tell whether this works."
_PICTURES = "The page list opens, but pictures failed last time and this check loads none."
_KEPT_BACK = "Not checked: the work it opened is paid, hidden or needs the browser."
_STOPPED = "Not checked: the site is paused or turning requests away, so the check stopped."


def _openable(series_ids) -> str | None:
    """The first of the ids that passes the check a client's id gets: a site's results and a restored
    backup can hold anything."""
    for series_id in series_ids:
        try:
            return search.clean_series_id(series_id)
        except InvalidInputError:
            continue
    return None


def _ask(adapter, stage: str, opened: dict) -> str | None:
    """One small fetch of `stage`. `opened` holds the series and chapter to open, filled in from the
    results. Returns what the stage's line leaves untold."""
    if stage == health.SEARCH:
        found = adapter.search(_COMMON_WORDS.get(adapter.languages[0], "love"))
        if not opened.get(health.SERIES):
            opened[health.SERIES] = _openable(r.series_id for r in found)
        return None if found else _EMPTY
    if stage == health.SERIES:
        adapter.get_series(opened[health.SERIES])
        return None
    if stage == health.CHAPTERS:
        chapters = chapter_order.reading_order(adapter, adapter.get_chapters(opened[health.SERIES]))
        # A later chapter is the likelier one to be sold.
        opened[health.CHAPTERS] = chapters[0] if chapters else None
        return None if chapters else _EMPTY
    read = adapter.get_pages if adapter.supports("get_pages") else adapter.get_chapter_text
    chapter = read(opened[health.CHAPTERS])
    if chapter and health.stages(adapter.name).get(stage, {}).get("consecutive_failures"):
        return _PICTURES
    return _EMPTY if chapter == "" else None


_NEEDS = {health.SERIES: health.SERIES, health.CHAPTERS: health.SERIES, health.PAGES: health.CHAPTERS}


def _check_stages(job_id: str, adapter, series_id: str | None) -> dict:
    """{stage: note} for what the stages' lines in the source's health leave untold."""
    notes: dict = {}
    opened = {health.SERIES: series_id}
    turned_away = False
    began = time.time()
    stages = adapter.stages()
    for n, stage in enumerate(stages):
        if turned_away or (stage in _NEEDS and not opened.get(_NEEDS[stage])):
            notes[stage] = _STOPPED if turned_away else _NOTHING_TO_OPEN
            continue
        background_jobs.update_progress(job_id, n / len(stages), "Checking the site...")
        adapter.client.requests_left = 1
        # Nothing is retried here, so a site that is down for a moment fails every stage: counted each
        # time, one check would pause it for everyone.
        site = health.get(adapter.name)
        adapter.client.counts_failures = not (site["consecutive_failures"] and (site["last_failure"] or 0) >= began)
        try:
            with base.parse_errors_as_layout_change():
                note = _ask(adapter, stage, opened)
            if note:
                notes[stage] = note
        except RequestLimitReached:
            notes[stage] = _ONE_IS_NOT_ENOUGH
        except SourceError as e:
            turned_away = (isinstance(e, ChallengeDetected) or e.reason == FailureReason.RATE_LIMIT
                           or health.retry_after(adapter.name) is not None)
            if health.stage_error(e, adapter.allow_browser) is None:
                notes[stage] = _STOPPED if turned_away else _KEPT_BACK
    return notes


def _check_job(job_id: str, name: str, series_id: str | None):
    adapter = registry.get_adapter(name, cancel_check=lambda: background_jobs.is_cancel_requested(job_id))
    adapter.allow_browser = False
    try:
        ladder.check_terms(name, adapter.capabilities())
        notes = _check_stages(job_id, adapter, series_id)
    except Exception as e:
        fail_job(job_id, "stage_check", search.error_view(e, name))
    background_jobs.set_result(job_id, {"kind": "stage_check", "source": name, "notes": notes,
                                        "health": registry_svc.health_view(name)})


def _tracked_series(name: str, principal) -> str | None:
    """The tracked series likeliest to open: the last one checked without an error."""
    rows = [r for r in registry_svc.list_tracked(principal) if r["source"] == name]
    rows.sort(key=lambda r: (not r["last_check_error"], r["last_checked"] or 0), reverse=True)
    return _openable(r["series_id"] for r in rows)


def start_stage_check(name: str, principal=None) -> dict:
    """{job_id}. 400 for a source that is off or only opens in the browser, 409 while one runs, 422
    with no series to open, 503 while the source is paused."""
    cls = search.enabled_source(name)
    if cls.needs_browser:
        raise UnsupportedOperationError("This site only opens in the browser, which this check never uses.")
    wait = health.retry_after(name)
    if wait is not None:
        raise DependencyUnavailableError("This site is paused after repeated failures. Choose Try again now first.",
                                         details={"retry_after": wait})
    series_id = _tracked_series(name, principal)
    if series_id is None and not cls().supports("search"):
        raise InvalidInputError("This site has no search, so follow one of its series first: the check opens that.")
    job_id = search.STAGE_CHECK_JOB_PREFIX + name
    return search.start_job(job_id, _check_job, job_id, name, series_id, description=f"Site check ({name})")
