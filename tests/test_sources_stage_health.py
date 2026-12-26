"""Per-stage source health (sources/health.py, sources/base.py) and its "Check now" job
(services/sources_stage_check_service.py): what real use leaves behind for each stage of a fetch,
what the API shows of it, and what a check may send. Fake adapters on a scripted transport."""

import threading

import pytest
import requests

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import background_jobs
import db
from lib.errors import (ConflictError, DependencyUnavailableError, InvalidInputError, NotFoundError,
                        UnsupportedOperationError)
from services import sources_reader_service as reader
from services import sources_registry_service as registry_svc
from services import sources_search_service as search
from services import sources_stage_check_service as stage_check
from sources import base, chapter_check, domains, health, ladder, registry, store
from sources.base import SourceAdapter
from sources.cache import RawCache
from sources.http import NotModified, PacingPolicy, RequestLimitReached, SourceClient, reset_pacing_state
from sources.http_transport import Cancelled, Response
from sources.models import (ChapterInfo, ContentHidden, FailureReason, FetchFailed, PageRef, SearchResult,
                            SeriesInfo, SourceError, SourceUnavailable, TermsProhibited)
from tests.job_helpers import wait_for_job
from tests.sources_helpers import FakeClock, ScriptedTransport, png

SECRET = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
HOST = "https://fake.invalid"
JOB = "sources_stagecheck_alpha"
PNG = png(20, 30)


def text(body: str, status: int = 200) -> Response:
    return Response(status, {"content-type": "text/plain"}, body.encode("utf-8"), "")


def working() -> dict:
    """Every address of a site whose stages all work; a test breaks one."""
    return {f"{HOST}/search": text("s1 s2"), f"{HOST}/series/s1": text("ok"), f"{HOST}/series/s9": text("ok"),
            f"{HOST}/list/s1": text("c1 c2"), f"{HOST}/list/s9": text("c1 c2"),
            f"{HOST}/read/c1": text(f"{HOST}/img/1"),
            f"{HOST}/img/1": Response(200, {"content-type": "image/png"}, PNG, "")}


def make(transport, clock=None, delay=0.0, retries=0, **attrs):
    """A comic site as plain space-separated lists, one request per stage."""
    clock = clock or FakeClock()

    class Alpha(SourceAdapter):
        name = "alpha"
        display_name = "Alpha"
        languages = ["zh"]
        content_types = ["manhua"]

        def __init__(self, client=None, **kw):
            kw["policy"] = PacingPolicy(min_delay=delay, max_delay=delay, session_break_min_requests=0,
                                        max_retries=retries)
            super().__init__(client, transport=transport, clock=clock.clock, sleep=clock.sleep, **kw)

        def _list(self, path):
            return self.client.get(f"{HOST}/{path}").text.split()

        def search(self, query):
            return [SearchResult(self.name, i, f"Title {i}", f"{HOST}/series/{i}?t={SECRET}")
                    for i in self._list("search")]

        def get_series(self, series_id):
            self._list(f"series/{series_id}")
            return SeriesInfo(self.name, series_id, "A private title")

        def get_chapters(self, series_id):
            return [ChapterInfo(self.name, series_id, c, f"第{n}章") for n, c in
                    enumerate(self._list(f"list/{series_id}"), start=1)]

        def get_pages(self, chapter):
            return [PageRef(self.name, chapter.chapter_id, n, u) for n, u in
                    enumerate(self._list(f"read/{chapter.chapter_id}"))]

        def download_page(self, page):
            return self.client.get(page.url, classify_body=False).content, ".png"

    return type("Alpha", (Alpha,), attrs)


@pytest.fixture
def site(isolated_db, monkeypatch):
    """The one source, `site.cls`, on `site.web`'s routes."""
    class Site:
        web = ScriptedTransport(working())

        def use(self, **kw):
            self.cls = make(self.web, **kw)
            return self.cls()

    reset_pacing_state()
    s = Site()
    s.use()
    monkeypatch.setattr(registry, "adapter_classes", lambda: {"alpha": s.cls})
    yield s
    wait_for_job(JOB, missing_ok=True)
    background_jobs.clear_job(JOB)
    # A 429 here slows "alpha" down on the fake clock: the next test to use that name would wait it out for real.
    reset_pacing_state()


def chapter(cid="c1"):
    return ChapterInfo("alpha", "s1", cid, "第1章")


def light(stage):
    return health.stages("alpha").get(stage, {}).get("light")


# ---------------------------------------------------------------- recorded from use

def test_each_stage_is_remembered_on_its_own(site, client):
    site.web.routes[f"{HOST}/read/c1"] = text(f"broken {SECRET}", 500)
    adapter = site.cls()
    adapter.search("x")
    adapter.get_chapters("s1")
    with pytest.raises(FetchFailed):
        adapter.get_pages(chapter())

    r = client.get("/api/sources/alpha")
    detail = r.json()["health_detail"]
    by = {s["stage"]: s for s in detail["stages"]}
    assert [s["stage"] for s in detail["stages"]] == ["search", "series", "chapters", "pages"]
    assert (by["search"]["light"], by["chapters"]["light"]) == ("green", "green")
    assert by["search"]["last_success"] and by["search"]["last_failure"] is None
    assert (by["pages"]["light"], by["pages"]["last_error_category"]) == ("yellow", "site_down")
    assert by["pages"]["last_failure"] and by["pages"]["last_success"] is None
    # Nobody has opened a series page.
    assert by["series"] == {"stage": "series", "light": None, "last_success": None, "last_failure": None,
                            "last_error_category": None}
    assert SECRET not in r.text and "/read/" not in r.text


def test_a_stage_turns_red_once_it_keeps_failing_and_keeps_its_last_failure_after_it_works(site, client):
    adapter = site.cls()
    site.web.routes[f"{HOST}/read/c1"] = text("gone", 404)
    lights = []
    for _ in range(3):
        with pytest.raises(FetchFailed):
            adapter.get_pages(chapter())
        lights.append(light("pages"))
    assert lights == [health.YELLOW, health.YELLOW, health.RED]
    # A missing page is no fault of the site's as a whole.
    assert health.light("alpha") == health.GREEN
    # The site list's one-line status reads the same record as the details, so it names the failing part.
    summary = next(x for x in client.get("/api/sources").json() if x["name"] == "alpha")
    assert (summary["health"], summary["failing_stages"]) == ("green", ["pages"])

    site.web.routes.update(working())
    adapter.get_pages(chapter())
    pages = health.stages("alpha")["pages"]
    assert pages["light"] == health.GREEN and pages["last_success"] >= pages["last_failure"]
    assert pages["last_error_type"] == "NOT_FOUND"
    assert next(x for x in client.get("/api/sources").json() if x["name"] == "alpha")["failing_stages"] == []


@pytest.mark.parametrize("error", [
    Cancelled("Cancelled."),
    SourceUnavailable("paused", retry_after=60.0),
    ContentHidden("sold", FailureReason.PURCHASE_REQUIRED),
    ContentHidden("behind the adult switch", FailureReason.ACCESS_DENIED),
    TermsProhibited("terms"),
    SourceError("needs a browser", FailureReason.JAVASCRIPT_REQUIRED),
    RuntimeError("a fault in the app"),
])
def test_what_says_nothing_about_the_stage_is_not_recorded(site, error):
    def get_pages(self, chapter):
        raise error

    site.use(get_pages=get_pages)
    with pytest.raises(type(error)):
        site.cls().get_pages(chapter())
    assert health.stages("alpha") == {}


def test_a_page_that_no_longer_reads_counts_as_a_changed_layout(site, monkeypatch):
    def get_chapters(self, series_id):
        return {}["chapters"]

    monkeypatch.setattr(base, "_ADAPTERS_DIR", __file__)
    site.use(get_chapters=get_chapters)
    with pytest.raises(KeyError):
        site.cls().get_chapters("s1")
    assert health.stages("alpha")["chapters"]["last_error_type"] == "LAYOUT_CHANGED"


def test_an_empty_answer(site):
    """A chapter always has something in it. A title can be unknown and a series new, so an empty
    search or chapter list neither proves the stage works nor that it fails."""
    for path in ("search", "list/s1", "read/c1"):
        site.web.routes[f"{HOST}/{path}"] = text("")
    adapter = site.cls()
    adapter.search("x"), adapter.get_chapters("s1"), adapter.get_pages(chapter())
    assert set(health.stages("alpha")) == {"pages"}
    assert health.stages("alpha")["pages"]["last_error_type"] == "LAYOUT_CHANGED"


def test_a_chapter_of_only_pictures_is_not_a_text_that_no_longer_reads(site):
    """A novel's chapter can be illustrations alone: its text is empty and nothing is wrong."""
    def get_chapter_text(self, chapter):
        return self.client.get(f"{HOST}/read/{chapter.chapter_id}").text

    site.web.routes[f"{HOST}/read/c1"] = text("")
    site.use(get_chapter_text=get_chapter_text, get_pages=SourceAdapter.get_pages)
    assert site.cls().get_chapter_text(chapter()) == ""
    assert light("pages") is None
    result = run()
    assert lights(result)["pages"] is None and "answer was empty" in result["notes"]["pages"]


def test_pictures_that_fail_show_although_the_page_list_opens(site):
    site.web.routes[f"{HOST}/img/1"] = Response(200, {"content-type": "text/html"}, b" <html>blocked", "")
    adapter = site.cls()
    page = adapter.get_pages(chapter())[0]
    assert light("pages") == health.GREEN
    for _ in range(3):
        adapter.download_page(page)
        adapter.get_pages(chapter())
    assert light("pages") == health.RED

    site.web.routes.update(working())
    adapter.download_page(page)
    assert light("pages") == health.GREEN


def test_the_in_app_reader_tells_the_picture_server_from_the_page_list(site, monkeypatch):
    monkeypatch.setattr(reader, "READER_SOURCES", ("alpha",))
    for name in ("_chapters", "_failed", "_fetch_locks", "_waiting"):
        monkeypatch.setattr(reader, name, type(getattr(reader, name))())
    site.web.routes[f"{HOST}/read/c1"] = text(" ".join(f"{HOST}/img/{n}" for n in (1, 2, 3)))
    site.web.routes[f"{HOST}/img/2"] = Response(200, {"content-type": "text/html"}, b"<html>blocked</html>", "")
    site.web.routes[f"{HOST}/img/3"] = Response(503, {"content-type": "text/html"}, b"", "")

    def last_try():
        view = health.stages("alpha")["pages"]
        return view["light"], view["last_error_type"]

    assert reader.chapter_pages("pc", "alpha", "s1", "c1") == 3
    for page, kind in ((1, "HTTP_ERROR"), (2, "SERVER_ERROR")):
        with pytest.raises(NotFoundError):
            reader.page_file("pc", "alpha", "s1", "c1", page)
        assert last_try() == (health.YELLOW, kind)
    reader.page_file("pc", "alpha", "s1", "c1", 0)
    assert last_try()[0] == health.GREEN


def test_a_stage_that_uses_another_counts_once_for_the_one_asked_for(site):
    def get_series(self, series_id):
        self.search("x")
        self.get_chapters(series_id)
        return SeriesInfo(self.name, series_id, "T")

    site.use(get_series=get_series)
    site.cls().get_series("s1")
    assert set(health.stages("alpha")) == {"series"}


def test_a_kept_copy_says_nothing_about_the_site_now(site):
    client = SourceClient("alpha", policy=PacingPolicy(min_delay=0.0, max_delay=0.0, session_break_min_requests=0),
                          transport=site.web, cache=RawCache("temporary"))
    client.get(f"{HOST}/read/c1")
    adapter = site.cls(client)
    assert adapter.get_pages(chapter()) and client.stats["cache_hits"] == 1
    assert health.stages("alpha") == {}


def test_a_check_that_finds_nothing_changed_worked(site):
    def get_chapters(self, series_id):
        raise NotModified(HOST)

    site.use(get_chapters=get_chapters)
    with pytest.raises(NotModified):
        site.cls().get_chapters("s1")
    assert light("chapters") == health.GREEN


def test_a_series_that_lost_its_chapters_is_a_failed_chapter_list(site):
    store.track_series("alpha", "s1", "T", known_chapters=[chapter()], follower_id=0)
    site.web.routes[f"{HOST}/list/s1"] = text("")
    with pytest.raises(FetchFailed):
        chapter_check.check_series(site.cls(), store.list_tracked_series()[0])
    assert health.stages("alpha")["chapters"]["last_error_type"] == "LAYOUT_CHANGED"


def test_a_list_that_always_misses_a_part_ends_up_red(site):
    """The list itself loads, which must not count as working just before the check says it did not."""
    store.track_series("alpha", "s1", "T", known_chapters=[chapter()], follower_id=0)
    site.use(chapter_notice="Some volumes could not be loaded.")
    for _ in range(health.RED_AFTER):
        with pytest.raises(FetchFailed):
            chapter_check.check_series(site.cls(), store.list_tracked_series()[0])
    assert light("chapters") == health.RED and health.stages("alpha")["chapters"]["last_success"] is None


def test_a_locked_database_drops_the_record_and_not_the_fetch(site, monkeypatch):
    connect = store.connect

    def busy(*a, **k):
        raise store.SourcesDatabaseBusy()

    adapter = site.cls()
    monkeypatch.setattr(health.store, "connect", busy)
    monkeypatch.setattr(health, "retry_after", lambda *a, **k: None)
    assert len(adapter.get_chapters("s1")) == 2
    monkeypatch.setattr(health.store, "connect", connect)
    assert health.stages("alpha") == {}


def test_a_restored_file_with_junk_in_the_stage_rows_still_shows_the_source(site, client):
    with store.connect() as conn:
        conn.executemany("INSERT INTO source_stage_health(source, stage, consecutive_failures, last_success, "
                         "last_failure, last_error_type) VALUES('alpha', ?, ?, ?, ?, ?)", [
                             ("search", "many", "yesterday", b"\x00", 7), ("pages", 1, float("inf"), 5.0, "???"),
                             ("images", 0, "x", None, None), ("no such stage", 1, 1.0, 1.0, "TIMEOUT")])
    r = client.get("/api/sources/alpha")
    assert r.status_code == 200
    by = {s["stage"]: s for s in r.json()["health_detail"]["stages"]}
    assert set(by) == {"search", "series", "chapters", "pages"}
    assert by["search"]["last_success"] is None and by["pages"]["last_error_category"] == "other"


# ---------------------------------------------------------------- Check now

def run(principal=None) -> dict:
    assert stage_check.start_stage_check("alpha", principal=principal) == {"job_id": JOB}
    wait_for_job(JOB)
    return search.get_job_result(JOB, principal=principal)["result"]


def lights(result) -> dict:
    return {s["stage"]: s["light"] for s in result["health"]["stages"]}


def test_a_check_asks_for_one_thing_per_stage_at_the_sites_pace(site, local_client):
    site.web.clock = clock = FakeClock()
    site.use(delay=4.0, clock=clock)
    store.track_series("alpha", "s9", "A private title", follower_id=0)
    r = local_client.post("/api/sources/alpha/health/check")
    assert r.status_code == 200 and r.json() == {"job_id": JOB}
    wait_for_job(JOB)
    r = local_client.get(f"/api/sources/jobs/{JOB}/result")
    result = r.json()["result"]
    assert result["kind"] == "stage_check" and result["notes"] == {}
    assert lights(result) == dict.fromkeys(("search", "series", "chapters", "pages"), "green")
    # The followed series is what it opens, and its first chapter: no pictures, nothing twice.
    assert [u.removeprefix(HOST) for u in site.web.urls()] == ["/search", "/series/s9", "/list/s9", "/read/c1"]
    times = [c["t"] for c in site.web.calls]
    assert all(b - a >= 4.0 for a, b in zip(times, times[1:]))
    # Nothing in the answer says what was opened.
    for word in ("A private title", "s9", "fake.invalid", SECRET, "Title s1"):
        assert word not in r.text


def test_a_check_with_nothing_followed_opens_the_first_search_result(site):
    assert set(lights(run()).values()) == {"green"}
    assert f"{HOST}/list/s1" in site.web.urls()


def test_a_check_never_sends_a_second_request_for_a_stage(site):
    """Neither the next page of a list nor a retry."""
    def get_chapters(self, series_id):
        first = self._list(f"list/{series_id}")
        return [ChapterInfo(self.name, series_id, c, c) for c in first + self._list("list/more")]

    site.use(get_chapters=get_chapters, retries=3)
    site.web.routes[f"{HOST}/series/s1"] = text("down", 500)
    result = run()
    urls = site.web.urls()
    assert urls.count(f"{HOST}/series/s1") == 1 and f"{HOST}/list/more" not in urls
    assert lights(result) == {"search": "green", "series": "yellow", "chapters": None, "pages": None}
    assert set(result["notes"]) == {"chapters", "pages"}
    assert "more than one request" in result["notes"]["chapters"]


class TestALimitedRequestOnASiteThatMoves:
    OLD, NEXT, OTHER = "https://alpha10.example", "https://alpha11.example", "https://alpha.example"

    def _moving(self, site, *addresses):
        """The site behind `addresses`, tried in turn, the first of them down."""
        def init(self, *a, **kw):
            super(site.cls, self).__init__(*a, **kw)
            self.site = domains.SiteDomains(self)

        site.web.routes = {f"{addresses[0]}/series/s1": requests.exceptions.ConnectionError("down")}
        adapter = site.use(base_urls=addresses, __init__=init, verify_site=lambda self, page: page == "Alpha",
                           get_series=lambda self, series_id: self.site.get(f"/series/{series_id}"))
        adapter.client.requests_left = 1
        return adapter

    def test_it_does_not_go_on_to_the_next_address(self, site):
        adapter = self._moving(site, self.OLD, self.OTHER)
        with pytest.raises(RequestLimitReached):
            adapter.get_series("s1")
        assert site.web.urls() == [f"{self.OLD}/series/s1"]
        # One dead address of several says nothing yet about the site.
        assert health.stages("alpha") == {} and health.get("alpha")["consecutive_failures"] == 0

    def test_it_leaves_the_days_look_for_a_new_address_to_the_next_fetch(self, site, monkeypatch):
        adapter = self._moving(site, self.OLD)
        site.web.routes[f"{self.NEXT}/"] = text("Alpha")
        adapter.site._try_next_numbers(now=0.0)   # down since then, and a look is due after a day
        monkeypatch.setattr(domains.time, "time", lambda: 24 * 3600.0)
        with pytest.raises(SourceUnavailable):
            adapter.get_series("s1")
        assert site.web.urls() == [f"{self.OLD}/series/s1"]
        adapter.client.requests_left = None
        with pytest.raises(SourceUnavailable):
            adapter.get_series("s1")
        assert [p["host"] for p in store.domain_proposals()] == ["alpha11.example"]


def test_a_check_opens_no_browser(site):
    opened = []

    def get_pages(self, chapter):
        return self.client.paced(lambda url: opened.append(url), f"{HOST}/read/c1", "Browser")

    def get_series(self, series_id):
        assert self.allow_browser is False
        raise SourceError("needs a browser", FailureReason.JAVASCRIPT_REQUIRED)

    site.use(get_pages=get_pages, get_series=get_series, allow_browser=True)
    result = run()
    assert opened == [] and set(result["notes"]) == {"series", "pages"}
    assert lights(result) == {"search": "green", "series": None, "chapters": "green", "pages": None}

    site.use(needs_browser=True)
    with pytest.raises(UnsupportedOperationError):
        stage_check.start_stage_check("alpha")


def test_a_check_asks_the_terms_hook_before_anything_is_sent(site, client, monkeypatch):
    asked = []

    def refuse(source, *a, **k):
        asked.append(source)
        raise TermsProhibited("The site's terms forbid it.")

    monkeypatch.setattr(ladder, "check_terms", refuse)
    stage_check.start_stage_check("alpha")
    wait_for_job(JOB)
    assert asked == ["alpha"] and site.web.calls == []
    r = client.get(f"/api/sources/jobs/{JOB}/result")
    assert r.status_code == 400 and r.json()["error"]["details"]["reason"] == "TOS_PROHIBITED"


def test_a_check_stops_at_a_browser_check(site):
    site.web.routes[f"{HOST}/search"] = Response(403, {"content-type": "text/html", "cf-mitigated": "challenge"},
                                                 b"<html>Just a moment</html>", "")
    store.track_series("alpha", "s9", "T", follower_id=0)
    result = run()
    assert site.web.urls() == [f"{HOST}/search"]
    assert lights(result) == {"search": "yellow", "series": None, "chapters": None, "pages": None}
    assert set(result["notes"]) == {"series", "chapters", "pages"}


def test_a_browser_check_on_a_members_series_does_not_name_it(site, client):
    """The client records the page it was stopped at, and every member can open the site's details."""
    member = db.auth_create_user("alex@example.com", is_admin=False)
    store.track_series("alpha", "s9", "A private title", follower_id=member)
    site.web.routes[f"{HOST}/series/s9"] = Response(403, {"content-type": "text/html", "cf-mitigated": "challenge"},
                                                    b"<html>Just a moment</html>", "")
    stage_check.start_stage_check("alpha")
    wait_for_job(JOB)
    assert "series/s9" in health.get("alpha")["last_error"]
    for url in (f"/api/sources/jobs/{JOB}/result", "/api/sources/alpha"):
        r = client.get(url)
        assert r.status_code == 200 and "s9" not in r.text and "fake.invalid" not in r.text


def test_one_check_cannot_pause_a_site_that_is_down_for_a_moment(site):
    """Nothing is retried in a check, so every stage of it would be one more failure in a row."""
    store.track_series("alpha", "s9", "T", follower_id=0)
    for path in ("search", "series/s9", "list/s9"):
        site.web.routes[f"{HOST}/{path}"] = text("down", 500)
    result = run()
    assert lights(result) == {"search": "yellow", "series": "yellow", "chapters": "yellow", "pages": None}
    assert health.get("alpha")["consecutive_failures"] == 1 and health.retry_after("alpha") is None
    assert result["health"]["light"] == "yellow"

    # A stage that works in between ends the row, as any request does, so the next failure counts again.
    site.web.routes[f"{HOST}/series/s9"] = text("ok")
    run()
    assert health.get("alpha")["consecutive_failures"] == 1
    # A page the site says is gone is no failure of the site, so it does not stand in for the next one.
    health.reset("alpha")
    site.web.routes.update({f"{HOST}/search": text("s1"), f"{HOST}/series/s9": text("gone", 404)})
    assert lights(run())["chapters"] is not None and health.get("alpha")["consecutive_failures"] == 1
    # Ordinary use still counts every one.
    for _ in range(2):
        with pytest.raises(FetchFailed):
            site.cls().get_chapters("s9")
    assert health.retry_after("alpha") is not None


def test_checks_that_keep_failing_do_pause_the_site(site):
    store.track_series("alpha", "s9", "T", follower_id=0)
    site.web.routes[f"{HOST}/search"] = text("down", 500)
    site.web.routes[f"{HOST}/series/s9"] = text("down", 500)
    site.web.routes[f"{HOST}/list/s9"] = text("down", 500)
    for _ in range(health.RED_AFTER - 1):
        run()
    assert health.retry_after("alpha") is None
    site.web.calls.clear()
    # The third time in a row is no short outage, and the check ends there.
    result = run()
    assert health.retry_after("alpha") is not None and site.web.urls() == [f"{HOST}/search"]
    assert set(result["notes"]) == {"series", "chapters", "pages"}


def test_a_check_goes_on_past_an_ordinary_failure_and_shows_no_error_text(site, client):
    site.web.routes[f"{HOST}/series/s1"] = text(f"gone {SECRET}", 404)
    stage_check.start_stage_check("alpha")
    wait_for_job(JOB)
    r = client.get(f"/api/sources/jobs/{JOB}/result")
    assert lights(r.json()["result"]) == {"search": "green", "series": "yellow", "chapters": "green",
                                          "pages": "green"}
    by = {s["stage"]: s for s in r.json()["result"]["health"]["stages"]}
    assert by["series"]["last_error_category"] == "page_missing"
    assert SECRET not in r.text and "fake.invalid" not in r.text


def test_an_empty_answer_to_a_check_is_said_and_not_counted(site):
    site.web.routes[f"{HOST}/list/s1"] = text("")
    result = run()
    assert lights(result)["chapters"] is None and "answer was empty" in result["notes"]["chapters"]
    assert "nothing to open" in result["notes"]["pages"]


def test_a_check_says_when_it_is_the_pictures_that_fail(site):
    """It loads none, so a good answer leaves the line at failing."""
    def pictures():
        return run()["notes"].get("pages", "")

    for _ in range(health.RED_AFTER):
        health.record_stage("alpha", health.IMAGES, "SERVER_ERROR")
    assert "pictures failed last time" in pictures() and light("pages") == health.RED
    # Not when the page list is what fails now.
    site.web.routes[f"{HOST}/read/c1"] = text("")
    assert pictures() == ""
    site.web.routes[f"{HOST}/read/c1"] = text("p1 p2")
    health.record_stage("alpha", health.IMAGES)
    assert pictures() == "" and light("pages") == health.GREEN


def test_a_work_the_site_keeps_back_is_said_and_not_counted(site):
    def get_pages(self, chapter):
        raise ContentHidden(f"Pay at {HOST}/buy", FailureReason.PURCHASE_REQUIRED)

    site.use(get_pages=get_pages)
    result = run()
    assert lights(result)["pages"] is None and "paid" in result["notes"]["pages"]


def test_a_search_result_that_could_change_the_host_is_not_opened(site):
    site.web.routes[f"{HOST}/search"] = text("//evil.invalid/x s1")
    run()
    assert f"{HOST}/series/s1" in site.web.urls()
    assert not any("evil" in u for u in site.web.urls())


def test_a_followed_series_that_could_change_the_host_is_not_opened(site):
    """A restored backup file can hold any id; some adapters join one to the site's address."""
    store.track_series("alpha", "//evil.invalid:8443/x", "T", follower_id=0)
    run()
    assert f"{HOST}/series/s1" in site.web.urls()
    assert not any("evil" in u for u in site.web.urls())


def test_a_fault_in_the_app_ends_the_check_without_an_address(site, client):
    def get_series(self, series_id):
        raise RuntimeError(f"bug at {HOST}/series/s1?t={SECRET}")

    site.use(get_series=get_series)
    stage_check.start_stage_check("alpha")
    wait_for_job(JOB)
    r = client.get(f"/api/sources/jobs/{JOB}/result")
    assert r.status_code == 500 and "fake.invalid" not in r.text and SECRET not in r.text
    # What it had already learned stays.
    assert light("search") == health.GREEN


def test_when_a_check_is_refused(site):
    with pytest.raises(NotFoundError):
        stage_check.start_stage_check("nope")
    registry.set_enabled("alpha", False)
    with pytest.raises(UnsupportedOperationError):
        stage_check.start_stage_check("alpha")
    registry.set_enabled("alpha", True)

    for _ in range(health.RED_AFTER):
        health.record_failure("alpha", "TIMEOUT", "slow")
    with pytest.raises(DependencyUnavailableError) as paused:
        stage_check.start_stage_check("alpha")
    assert paused.value.details["retry_after"] > 0
    health.reset("alpha")

    site.use(search=SourceAdapter.search)
    with pytest.raises(InvalidInputError):
        stage_check.start_stage_check("alpha")   # nothing followed and no search to find something with
    store.track_series("alpha", "s9", "T", follower_id=0)
    assert set(lights(run())) == {"series", "chapters", "pages"}
    assert site.web.urls() == [f"{HOST}/{p}" for p in ("series/s9", "list/s9", "read/c1")]


def test_one_check_at_a_time(site):
    gate = threading.Event()

    def get_series(self, series_id):
        gate.wait(5)
        return SeriesInfo(self.name, series_id, "T")

    site.use(get_series=get_series)
    stage_check.start_stage_check("alpha")
    try:
        with pytest.raises(ConflictError):
            stage_check.start_stage_check("alpha")
    finally:
        gate.set()
    wait_for_job(JOB)


def test_a_check_opens_only_a_series_the_person_may_see(site):
    """A member's private series is not opened for another account, not even for an admin who acts as a
    member away from the PC."""
    member, other = (db.auth_create_user(f"{n}@example.com", is_admin=False) for n in ("alex", "robin"))
    store.track_series("alpha", "s9", "A private title", follower_id=member)

    def person(uid):
        return {"user_id": uid, "is_admin": False, "is_local_owner": False, "admin_override": False}

    run(person(other))
    assert not any("s9" in u for u in site.web.urls())
    run(person(member))
    assert f"{HOST}/list/s9" in site.web.urls()


def test_the_series_checked_is_the_last_one_that_worked(site):
    for sid, error, at in (("s1", None, 100.0), ("s9", None, 200.0), ("s3", "down", 300.0)):
        store.track_series("alpha", sid, sid, follower_id=0)
        with store.connect() as conn:
            conn.execute("UPDATE tracked_series SET last_checked=?, last_check_error=? WHERE series_id=?",
                         (at, error, sid))
    run()
    assert f"{HOST}/list/s9" in site.web.urls()


def test_only_who_may_change_settings_can_start_a_check(site):
    from fastapi.testclient import TestClient

    from api import auth as api_auth
    from api.api_config import ApiSettings
    from api.server import create_app
    from services import auth_service
    away = TestClient(create_app(ApiSettings(auth_mode="on")), base_url="https://baihe.example.com",
                      raise_server_exceptions=False)
    assert away.post("/api/sources/alpha/health/check").status_code == 401
    session = auth_service.create_session(auth_service.add_user("alex@example.com")["id"])
    headers = {"Cookie": f"{api_auth.COOKIE_NAME}={session['session_token']}",
               api_auth.CSRF_HEADER: session["csrf_token"]}
    assert away.post("/api/sources/alpha/health/check", headers=headers).status_code == 403
    assert site.web.calls == []


def test_the_health_view_covers_every_real_adapter(isolated_db):
    for name, cls in registry.adapter_classes().items():
        if not getattr(cls, "is_demo", False):
            assert [s["stage"] for s in registry_svc.health_view(name)["stages"]] == cls().stages()
