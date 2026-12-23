"""
tests/test_sources_workflows.py -- Step 23's user-facing workflows:
scheduled chapter checks, multi-source search, the generic paste-a-URL
importers (comic + novel) and their content filter, the URL front door,
chapter ordering, and multi-chapter import into Scanlate's own pages.
"""

import os
import time

import pytest

from services import chapter_check_service
from sources import (adaptive, chapter_check, chapter_order, extension_marker, front_door, generic_import,
                     query_variants, pipeline, registry, store)
from sources.base import SourceAdapter
from sources.models import ChapterInfo, PageRef, SearchResult, SourceError, FailureReason

from .sources_helpers import FakeClock, FixedRng, ScriptedTransport, html, image, make_client


class FakeComicSource(SourceAdapter):
    """In-memory comic source. Chapters/pages are plain lists the test can
    mutate; downloads go through the real paced client and are recorded."""
    name = "fake_comic"
    display_name = "Fake Comic"
    content_types = ["manhua"]

    def __init__(self, client, chapters=None, fail_search=False, results=None):
        super().__init__(client)
        self.chapters = list(chapters or [])
        self.fail_search = fail_search
        self.results = results or []
        self.pages_requested = []
        self.downloaded = []

    def search(self, query, page=1):
        if self.fail_search:
            raise SourceError("search exploded", FailureReason.HTTP_ERROR)
        return [SearchResult(self.name, sid, title) for sid, title in self.results]

    def get_chapters(self, series_id):
        return [ChapterInfo(self.name, series_id, cid, title) for cid, title in self.chapters]

    def get_pages(self, chapter):
        self.pages_requested.append(chapter.chapter_id)
        return [PageRef(self.name, chapter.chapter_id, i,
                        f"https://img.fake.invalid/{chapter.chapter_id}/{i}.png") for i in range(2)]

    def download_page(self, page):
        self.downloaded.append(page.url)
        return self.client.get(page.url, classify_body=False).content, ".png"


def _named(cls_name, name):
    return type(cls_name, (FakeComicSource,), {"name": name, "display_name": name})


# ---------------------------------------------------------------------------
# Scheduled chapter checks
# ---------------------------------------------------------------------------

class TestChapterCheck:
    def test_new_chapter_is_notified_not_downloaded(self, isolated_db, monkeypatch):
        adapter = FakeComicSource(make_client("fake_comic", ScriptedTransport()),
                                  chapters=[("c1", "第1话"), ("c2", "第2话")])
        monkeypatch.setattr(registry, "is_enabled", lambda name: True)
        store.track_series("fake_comic", "s1", "Series", known_chapters=adapter.get_chapters("s1"))

        first = chapter_check_service.run_check_cycle(adapter_factory=lambda n: adapter)
        assert first["new"] == 0 and store.list_notifications() == []

        adapter.chapters.append(("c3", "第3话"))
        second = chapter_check_service.run_check_cycle(adapter_factory=lambda n: adapter)
        notes = store.list_notifications()
        assert second["new"] == 1
        assert [(n["chapter_id"], n["title"]) for n in notes] == [("c3", "第3话")]
        assert adapter.pages_requested == [] and adapter.downloaded == []
        assert second["queued"] == []

        third = chapter_check_service.run_check_cycle(adapter_factory=lambda n: adapter)
        assert third["new"] == 0                     # already known now

    def test_a_failing_source_is_recorded_not_raised(self, isolated_db, monkeypatch):
        class Broken(FakeComicSource):
            def get_chapters(self, series_id):
                raise SourceError("down", FailureReason.TIMEOUT)
        monkeypatch.setattr(registry, "is_enabled", lambda name: True)
        store.track_series("fake_comic", "s1", "Broken series")
        out = chapter_check_service.run_check_cycle(
            adapter_factory=lambda n: Broken(make_client("b", ScriptedTransport())))
        assert "Broken series" in out["errors"]
        assert store.list_tracked_series()[0]["last_check_error"]

    def test_check_due_is_per_series_and_zero_is_off(self, isolated_db, monkeypatch):
        monkeypatch.setattr(registry, "is_enabled", lambda name: True)
        store.set_setting("check_interval_hours", 2)
        assert not chapter_check_service.check_due()           # nothing tracked
        store.track_series("fake_comic", "s1", "Series")
        now = time.time()
        assert not chapter_check_service.check_due(now=now + 3600)
        assert chapter_check_service.check_due(now=now + 7201)
        store.set_setting("check_interval_hours", 0)
        assert not chapter_check_service.check_due(now=now + 10**9)

    def test_disabled_and_extension_only_series_are_never_due(self, isolated_db, monkeypatch):
        monkeypatch.setattr(registry, "is_enabled", lambda name: name != "off_source")
        monkeypatch.setattr(extension_marker, "marked_sources", lambda: {"ext_source"})
        for source in ("fake_comic", "off_source", "ext_source"):
            store.track_series(source, "s1", source)
        due = chapter_check_service.due_series(time.time() + 30 * 86400)
        assert [r["source"] for r in due] == ["fake_comic"]

    def test_a_scheduled_cycle_checks_only_due_series_and_a_manual_one_all(self, isolated_db, monkeypatch):
        monkeypatch.setattr(registry, "is_enabled", lambda name: True)
        adapter = FakeComicSource(make_client("fake_comic", ScriptedTransport()), chapters=[("c1", "1")])
        store.track_series("fake_comic", "fresh", "Fresh")
        store.track_series("fake_comic", "stale", "Stale")
        with store.connect() as conn:
            conn.execute("UPDATE tracked_series SET last_checked=? WHERE series_id='stale'",
                         (time.time() - 3 * 86400,))
        out = chapter_check_service.run_check_cycle(adapter_factory=lambda n: adapter, scheduled=True)
        assert [row[1] for row in out["by_series"]] == ["stale"]
        # The one just checked is scheduled again, a day (the default interval) out.
        later = {r["series_id"]: r["next_check_at"] - time.time() for r in store.list_tracked_series()}
        assert 86000 < later["stale"] <= 86400 and 86000 < later["fresh"] <= 86400
        out = chapter_check_service.run_check_cycle(adapter_factory=lambda n: adapter)
        assert sorted(row[1] for row in out["by_series"]) == ["fresh", "stale"]

    def test_failures_count_up_and_a_good_check_resets_them(self, isolated_db, monkeypatch):
        class Broken(FakeComicSource):
            def get_chapters(self, series_id):
                raise SourceError("down", FailureReason.TIMEOUT)
        monkeypatch.setattr(registry, "is_enabled", lambda name: True)
        store.track_series("fake_comic", "s1", "Series")
        broken = Broken(make_client("b", ScriptedTransport()))
        for expected in (1, 2):
            chapter_check_service.run_check_cycle(adapter_factory=lambda n: broken)
            row = store.list_tracked_series()[0]
            assert row["check_failures"] == expected
        # Two failures: four intervals out.
        assert row["next_check_at"] - row["last_checked"] == pytest.approx(4 * 86400)
        good = FakeComicSource(make_client("fake_comic", ScriptedTransport()), chapters=[("c1", "1")])
        chapter_check_service.run_check_cycle(adapter_factory=lambda n: good)
        assert store.list_tracked_series()[0]["check_failures"] == 0

    def test_a_cancelled_cycle_does_not_start_again_at_the_next_poll(self, isolated_db, monkeypatch):
        monkeypatch.setattr(registry, "is_enabled", lambda name: True)
        monkeypatch.setattr(chapter_check_service.background_jobs, "is_cancel_requested", lambda job_id: True)
        store.track_series("fake_comic", "s1", "Series")
        with store.connect() as conn:
            conn.execute("UPDATE tracked_series SET last_checked=?", (time.time() - 3 * 86400,))
        assert chapter_check_service.check_due()
        with pytest.raises(chapter_check_service.background_jobs.JobCancelled):
            chapter_check_service.run_check_cycle(job_id="cancelled", scheduled=True,
                                                  adapter_factory=lambda n: pytest.fail("cancelled"))
        assert not chapter_check_service.check_due()

    def test_a_remote_check_of_a_browser_only_site_does_not_back_off(self, isolated_db, monkeypatch):
        class NeedsBrowser(FakeComicSource):
            def get_chapters(self, series_id):
                raise SourceError("needs a browser", FailureReason.JAVASCRIPT_REQUIRED)
        monkeypatch.setattr(registry, "is_enabled", lambda name: True)
        store.track_series("fake_comic", "s1", "Series")
        adapter = NeedsBrowser(make_client("b", ScriptedTransport()))
        chapter_check_service.run_check_cycle(adapter_factory=lambda n: adapter, allow_browser=False)
        assert store.list_tracked_series()[0]["check_failures"] == 0
        chapter_check_service.run_check_cycle(adapter_factory=lambda n: adapter)
        assert store.list_tracked_series()[0]["check_failures"] == 1

    def test_an_interval_change_during_scheduling_leaves_nothing_from_the_old_one(self, isolated_db, monkeypatch):
        store.track_series("fake_comic", "s1", "Series")
        real = store.chapter_arrivals

        def change_then_read(source, series_id):
            store.set_setting("check_interval_hours", 48)
            return real(source, series_id)
        monkeypatch.setattr(store, "chapter_arrivals", change_then_read)
        chapter_check_service.schedule_unscheduled()
        assert store.list_tracked_series()[0]["next_check_at"] is None

    def test_a_skipped_import_is_not_a_failed_check(self, isolated_db, monkeypatch):
        monkeypatch.setattr(registry, "is_enabled", lambda name: True)
        adapter = FakeComicSource(make_client("fake_comic", ScriptedTransport()), chapters=[("c1", "1")])
        store.track_series("fake_comic", "s1", "Series", drama_id=999)
        store.set_setting("auto_queue_new_chapters", True)
        chapter_check_service.run_check_cycle(adapter_factory=lambda n: adapter)
        row = store.list_tracked_series()[0]
        assert row["last_check_error"] == chapter_check_service.LINK_UNAVAILABLE
        assert row["check_failures"] == 0

    def test_arrivals_leave_out_what_was_there_at_tracking(self, isolated_db, monkeypatch):
        clock = [1000.0]
        monkeypatch.setattr(store.time, "time", lambda: clock[0])
        store.track_series("fake_comic", "s1", "Series",
                           known_chapters=[ChapterInfo("fake_comic", "s1", "c0", "0")])
        for clock[0], ids in ((2000.0, ["c1"]), (3000.0, ["c2", "c3", "c4"]), (4000.0, ["c5"])):
            store.record_new_chapters("fake_comic", "s1", [ChapterInfo("fake_comic", "s1", i, i) for i in ids])
        assert store.chapter_arrivals("fake_comic", "s1") == [(2000.0, 1), (3000.0, 3), (4000.0, 1)]
        assert store.chapter_arrivals("fake_comic", "s1", limit=3) == [(2000.0, 1), (3000.0, 2), (4000.0, 1)]
        # A batch bigger than the limit still has a gap to measure.
        assert store.chapter_arrivals("fake_comic", "s1", limit=1) == [(3000.0, 3), (4000.0, 1)]


class TestCheckSchedule:
    DAY = 86400.0

    def _at(self, arrivals, failures=0, floor=DAY, last=None):
        cap = max(floor, chapter_check.CHECK_CAP_SECONDS)
        last = arrivals[-1][0] if last is None else last
        return (chapter_check.next_check_at(last, arrivals, failures, floor, cap) - last) / self.DAY

    def _every(self, days, n=5):
        return [(1_000_000.0 + i * days * self.DAY, 1) for i in range(n)]

    def test_without_history_it_is_the_interval(self):
        assert self._at([], last=1_000_000.0) == 1
        assert self._at(self._every(30, n=3)) == 1        # two gaps say nothing yet

    def test_the_tracking_batch_alone_gives_no_rhythm(self):
        assert self._at([(1_000_000.0, 40)]) == 1

    def test_a_daily_series_stays_on_the_interval(self):
        assert self._at(self._every(1)) == 1

    def test_a_weekly_series_waits_half_the_gap_after_a_release(self):
        weekly = self._every(7)
        assert self._at(weekly) == 3.5
        # Once past that, back to the interval.
        assert self._at(weekly, last=weekly[-1][0] + 5 * self.DAY) == 1

    def test_a_batch_counts_as_that_many_releases(self):
        assert self._at([(1_000_000.0, 1), (1_000_000.0 + 7 * self.DAY, 7)]) == 1
        assert self._at([(1_000_000.0, 1), (1_000_000.0 + 70 * self.DAY, 7)]) == 5

    def test_a_rare_series_is_still_checked_weekly(self):
        assert self._at(self._every(90)) == 7

    def test_failures_back_off_up_to_the_cap(self):
        assert [self._at([], failures=n, last=1_000_000.0) for n in (1, 2, 3, 30)] == [2, 4, 7, 7]

    def test_an_interval_of_a_week_is_never_shortened(self):
        assert self._at(self._every(7), failures=3, floor=7 * self.DAY) == 7


# ---------------------------------------------------------------------------
# Multi-source search
# ---------------------------------------------------------------------------

class TestMultiSearch:
    def test_results_are_tagged_merged_and_a_failure_is_isolated(self, isolated_db):
        A = _named("A", "src_a")
        B = _named("B", "src_b")
        C = _named("C", "src_c")
        a = A(make_client("src_a", ScriptedTransport()), results=[("1", "Demo Comic"),
                                                                  ("2", "Only In A")])
        b = B(make_client("src_b", ScriptedTransport()), results=[("9", "demo  COMIC!")])
        c = C(make_client("src_c", ScriptedTransport()), fail_search=True)
        out = registry.multi_search("demo", adapters=[a, b, c])
        by_key = {r.key: r for r in out.results}
        assert by_key["democomic"].sources == ["src_a", "src_b"]
        assert by_key["onlyina"].sources == ["src_a"]
        assert "src_c" in out.errors and "src_a" not in out.errors
        assert out.per_source_counts == {"src_a": 2, "src_b": 1, "src_c": 0}

    def test_a_source_with_many_hits_is_capped_at_the_per_source_limit(self, isolated_db):
        # Step 85: no result-per-source limit meant a source with a huge
        # catalog could return hundreds of hits for a broad query, with
        # no way to trim them.
        A = _named("A", "src_a")
        a = A(make_client("src_a", ScriptedTransport()),
             results=[(str(i), f"Result {i}") for i in range(50)])
        out = registry.multi_search("result", adapters=[a], limit_per_source=5)
        assert out.per_source_counts["src_a"] == 5
        assert len(out.results) == 5

    def test_default_limit_does_not_truncate_an_ordinary_result_count(self, isolated_db):
        A = _named("A", "src_a")
        a = A(make_client("src_a", ScriptedTransport()),
             results=[(str(i), f"Result {i}") for i in range(3)])
        out = registry.multi_search("result", adapters=[a])
        assert out.per_source_counts["src_a"] == 3

    def test_normalize_title(self):
        assert registry.normalize_title("Ｄｅｍｏ　Comic!") == registry.normalize_title("demo comic")


# ---------------------------------------------------------------------------
# Generic paste-a-URL comic import + content-vs-chrome filter
# ---------------------------------------------------------------------------

def _comic_site(chapter_url, extra_imgs=""):
    base = "https://comic.invalid"
    body = (f'<html><head><title>Some Comic 第5话</title></head><body>'
            f'<img src="{base}/static/logo.png">'
            f'<nav><img src="{base}/static/icon.png"></nav>'
            f'<img data-src="{base}/pages/{chapter_url[-1]}_1.jpg" src="data:image/gif;base64,R0lGOD">'
            f'<img data-original="{base}/pages/{chapter_url[-1]}_2.jpg">'
            f'<img srcset="{base}/pages/{chapter_url[-1]}_3_small.jpg 400w, '
            f'{base}/pages/{chapter_url[-1]}_3.jpg 800w">'
            f'<img src="{base}/promo/banner.jpg">'
            f'<img src="https://ads.elsewhere.invalid/creative.jpg">'
            f'{extra_imgs}</body></html>')
    return body


def _comic_routes(ch, logo_seed=1):
    base = "https://comic.invalid"
    return {
        f"{base}/read/{ch}": html(_comic_site(f"{base}/read/{ch}")),
        f"{base}/static/logo.png": image(500, 500, logo_seed),     # page-tall logo, same every chapter
        f"{base}/static/icon.png": image(48, 48, 2),                 # too small
        f"{base}/pages/{ch}_1.jpg": image(800, 1200, 10 + int(ch)),
        f"{base}/pages/{ch}_2.jpg": image(800, 1200, 20 + int(ch)),
        f"{base}/pages/{ch}_3.jpg": image(800, 1200, 30 + int(ch)),
        f"{base}/promo/banner.jpg": image(1600, 400, 40 + int(ch)),  # wrong shape, too short
        "https://ads.elsewhere.invalid/creative.jpg": image(800, 1200, 50 + int(ch)),
    }


class TestGenericComicImport:
    def test_extracts_page_images_in_reading_order(self, isolated_db):
        routes = _comic_routes("1")
        client = make_client("generic", ScriptedTransport(routes))
        res = generic_import.import_comic_page("https://comic.invalid/read/1", client=client)
        kept = [c.url.rsplit("/", 1)[-1] for c in res.images]
        assert kept == ["1_1.jpg", "1_2.jpg", "1_3.jpg"]            # srcset picked the big one
        assert [c.width for c in res.images] == [800, 800, 800]
        reasons = {c.url.rsplit("/", 1)[-1]: c.reject_reason for c in res.rejected}
        assert "too small" in reasons["icon.png"]
        assert "banner.jpg" in reasons
        assert "third-party" in reasons["creative.jpg"]
        assert "shape" in reasons["logo.png"]

    def test_cross_chapter_duplicate_is_rejected(self, isolated_db):
        routes = {**_comic_routes("1"), **_comic_routes("2")}
        client = make_client("generic", ScriptedTransport(routes))
        generic_import.import_comic_page("https://comic.invalid/read/1", client=client)
        res2 = generic_import.import_comic_page("https://comic.invalid/read/2", client=client)
        kept = [c.url.rsplit("/", 1)[-1] for c in res2.images]
        assert kept == ["2_1.jpg", "2_2.jpg", "2_3.jpg"]
        logo = next(c for c in res2.rejected if c.url.endswith("logo.png"))
        assert "other chapters" in logo.reject_reason

    def test_fails_cleanly_when_there_are_no_images(self, isolated_db):
        u = "https://comic.invalid/text-only"
        client = make_client("generic", ScriptedTransport({u: html("<p>" + "words " * 300 + "</p>")}))
        with pytest.raises(generic_import.NoContentFound) as e:
            generic_import.import_comic_page(u, client=client)
        assert "Couldn't find page images" in str(e.value)

    def test_fails_cleanly_when_every_image_is_furniture(self, isolated_db):
        u = "https://comic.invalid/icons"
        routes = {u: html('<img src="/a.png"><img src="/b.png">'),
                  "https://comic.invalid/a.png": image(40, 40, 1),
                  "https://comic.invalid/b.png": image(64, 64, 2)}
        client = make_client("generic", ScriptedTransport(routes))
        with pytest.raises(generic_import.NoContentFound):
            generic_import.import_comic_page(u, client=client)

    def test_filter_on_its_own(self):
        C = generic_import.ImageCandidate
        page = "https://s.invalid/ch/1"
        cands = [C("https://s.invalid/p1.jpg", 0, width=720, height=1080, sha256="a"),
                 C("https://s.invalid/icon.png", 1, width=32, height=32, sha256="b"),
                 C("https://s.invalid/p2.jpg", 2, width=720, height=1100, sha256="c"),
                 C("https://s.invalid/wide.jpg", 3, width=1500, height=420, sha256="d"),
                 C("https://s.invalid/logo.jpg", 4, width=720, height=1080, sha256="e"),
                 C("https://s.invalid/p3.jpg", 5, width=720, height=1060, sha256="f")]
        kept, rejected = generic_import.filter_page_images(cands, page, seen_elsewhere={"e"})
        assert [c.url.rsplit("/", 1)[-1] for c in kept] == ["p1.jpg", "p2.jpg", "p3.jpg"]
        why = {c.url.rsplit("/", 1)[-1]: c.reject_reason for c in rejected}
        assert "too small" in why["icon.png"]
        assert "shape" in why["wide.jpg"] or "too small" not in why["wide.jpg"]
        assert "other chapters" in why["logo.jpg"]

    def test_off_cluster_aspect_ratio_is_rejected(self):
        C = generic_import.ImageCandidate
        cands = [C(f"https://s.invalid/p{i}.jpg", i, width=700, height=1000, sha256=str(i))
                 for i in range(4)]
        cands.append(C("https://s.invalid/square.jpg", 9, width=1000, height=1000, sha256="sq"))
        kept, rejected = generic_import.filter_page_images(cands, "https://s.invalid/c")
        assert len(kept) == 4
        assert rejected[0].url.endswith("square.jpg") and "shape" in rejected[0].reject_reason


    def test_images_on_another_host_get_only_the_page_origin_as_referer(self, isolated_db):
        page = "https://comic.invalid/read/1?token=secret"
        routes = {"https://comic.invalid/p1.png": image(800, 1200, 1),
                  "https://cdn.other.invalid/p2.png": image(800, 1200, 2)}
        t = ScriptedTransport(routes)
        cands = [generic_import.ImageCandidate("https://comic.invalid/p1.png", 0),
                 generic_import.ImageCandidate("https://cdn.other.invalid/p2.png", 1)]
        generic_import.download_candidates(cands, page, make_client("generic", t))
        referers = {c["url"]: c["headers"]["Referer"] for c in t.calls}
        assert referers["https://comic.invalid/p1.png"] == page
        assert referers["https://cdn.other.invalid/p2.png"] == "https://comic.invalid/"

    def test_referer_origin_keeps_the_port_and_drops_credentials(self):
        assert generic_import.image_referer(
            "https://cdn.invalid/a.png", "http://user:pw@site.invalid:8080/c/1?k=v") \
            == "http://site.invalid:8080/"
        assert generic_import.image_referer("http://site.invalid/a.png",
                                            "https://site.invalid/c/1") == "https://site.invalid/"

    def test_same_origin_referer_drops_credentials_and_fragment(self):
        assert generic_import.image_referer(
            "http://site.invalid:8080/a.png", "http://user:pw@site.invalid:8080/c/1?k=v#top") \
            == "http://site.invalid:8080/c/1?k=v"

    def test_downloads_without_a_budget_use_the_page_upload_caps(self, isolated_db, monkeypatch):
        from comic import page_import_limits as limits
        budget = generic_import.default_budget()
        assert (budget.max_images, budget.max_total_bytes) == (limits.MAX_FILES_PER_IMPORT,
                                                               limits.MAX_IMPORT_BYTES)
        assert (budget.allowed_formats, budget.max_image_pixels) == ((), 0)
        monkeypatch.setattr(generic_import, "default_budget",
                            lambda: generic_import.DownloadBudget(2, 10**9))
        t = ScriptedTransport({f"https://comic.invalid/{i}.png": image(800, 1200, i)
                               for i in range(5)})
        cands = [generic_import.ImageCandidate(f"https://comic.invalid/{i}.png", i)
                 for i in range(5)]
        generic_import.download_candidates(cands, "https://comic.invalid/r/1",
                                           make_client("generic", t))
        assert len(t.calls) == 2
        assert sum("too many images" in c.reject_reason for c in cands) == 3

    def test_manifest_scan_is_linear_on_a_script_of_slashes(self):
        import time
        page = "<script>" + "/" * 120_000 + "</script><script>var u='//cdn.invalid/a/1.jpg'</script>"
        started = time.monotonic()
        found = generic_import.manifest_candidates(page, "https://comic.invalid/r/1")
        assert time.monotonic() - started < 2.0
        assert [c.url for c in found] == ["https://cdn.invalid/a/1.jpg"]

    def test_manifest_scan_reads_every_script(self):
        page = ("<script>" + "x " * 1_100_000 + "</script>"
                "<script>var u='//cdn.invalid/late/1.jpg'</script>")
        found = generic_import.manifest_candidates(page, "https://comic.invalid/r/1")
        assert [c.url for c in found] == ["https://cdn.invalid/late/1.jpg"]

    def test_manifest_path_is_bounded(self):
        far = "//cdn.invalid/" + "a" * (generic_import.MANIFEST_URL_MAX_PATH + 10) + ".png"
        near = "//cdn.invalid/b.png?x=1"
        assert list(generic_import._manifest_urls(f"{far} {near}")) == [near]


# ---------------------------------------------------------------------------
# Generic novel-text import
# ---------------------------------------------------------------------------

NOVEL_PAGE = ("<html><head><title>第12章 雨夜</title></head><body>"
              "<header><a href='/'>首页</a> <a href='/rank'>排行榜</a></header>"
              "<div class='sidebar'><ul><li>推荐一</li><li>推荐二</li></ul></div>"
              "<div id='content'>"
              + "".join(f"<p>这是第{i}段正文，雨下得很大，她站在门口等了很久很久。</p>" for i in range(40))
              + "</div><div class='comments'><p>评论：好看！</p></div>"
              "<footer>Copyright 2026</footer></body></html>")


class TestGenericNovelImport:
    def test_deeply_nested_markup_is_scored_in_linear_time(self):
        import time
        n = 4000                                      # about 92 KB
        page = "<div><p>word " * n + "</p></div>" * n
        started = time.monotonic()
        text = generic_import.extract_main_text_heuristic(page)
        assert time.monotonic() - started < 3.0
        assert text.startswith("word")

    def test_text_after_many_empty_containers_is_still_found(self):
        chapter = "".join(f"<p>第{i}段 很长的一段正文内容。</p>" for i in range(40))
        page = "<div></div>" * 6000 + f"<div class='chapter'>{chapter}</div>"
        text = generic_import.extract_main_text_heuristic(page)
        assert text.startswith("第0段") and "第39段" in text

    def test_a_chapter_inside_txtnav_is_kept_and_real_nav_blocks_still_go(self):
        chapter = "".join(f"<p>第{i}段 很长的一段正文内容。</p>" for i in range(40))
        page = ("<div class='site-nav'><p>首页 书架 排行 分类 完本 全本 更多</p></div>"
                "<div id='navbar'><p>登录 注册 我的书架 阅读记录 最近更新 小说排行</p></div>"
                f"<div class='txtnav'>{chapter}"
                "<div class='bottomnav'><p>上一章 目录 下一章 加入书签 推荐本书 返回书页</p></div>"
                "<div class='chaptercomment'><p>读者评论 写得真好 期待更新 作者加油 催更</p></div></div>")
        text = generic_import.extract_main_text_heuristic(page)
        assert text.startswith("第0段") and "第39段" in text
        assert "首页" not in text and "登录" not in text
        # Navigation and comments held inside the chapter's own box still go.
        assert "上一章" not in text and "读者评论" not in text

    @pytest.mark.parametrize("use_trafilatura", [True, False])
    def test_extracts_main_text_into_the_raw_novel_path(self, isolated_db, monkeypatch,
                                                        use_trafilatura):
        import builtins
        from novel import novel_text
        if use_trafilatura:
            pytest.importorskip("trafilatura")
        else:
            real_import = builtins.__import__

            def no_trafilatura(name, *a, **kw):
                if name == "trafilatura":
                    raise ImportError("not installed")
                return real_import(name, *a, **kw)
            monkeypatch.setattr(builtins, "__import__", no_trafilatura)
        u = "https://novel.invalid/book/1/12.html"
        client = make_client("generic", ScriptedTransport({u: html(NOVEL_PAGE)}))
        res, report = adaptive.import_novel(u, client=client)
        assert report.extraction_tier == "deterministic" and report.llm_calls == 0
        assert res.method == ("trafilatura" if use_trafilatura else "heuristic")
        assert "这是第0段正文" in res.text and "这是第39段正文" in res.text
        assert "排行榜" not in res.text and "Copyright" not in res.text
        assert res.title == "第12章 雨夜"

        drama_id = isolated_db.create_drama(title_zh="雨夜", media_type="novel")
        path = pipeline.save_novel_text(drama_id, res.text)
        assert path == os.path.join(isolated_db.drama_dir(drama_id), "raw_novel_context.txt")
        with open(path, encoding="utf-8") as f:
            saved = f.read()
        assert saved == novel_text.load_novel_text_for_context(res.text.encode("utf-8"), "x.txt")

    def test_fails_cleanly_without_main_content(self, isolated_db):
        u = "https://novel.invalid/empty"
        page = "<html><body><nav>首页 排行</nav><footer>© 2026</footer></body></html>"
        client = make_client("generic", ScriptedTransport({u: html(page)}))
        with pytest.raises(generic_import.NoContentFound):
            adaptive.import_novel(u, client=client)

    def test_append_keeps_earlier_chapters(self, isolated_db):
        drama_id = isolated_db.create_drama(title_zh="x", media_type="novel")
        pipeline.save_novel_text(drama_id, "第一章内容", heading="第1章")
        path = pipeline.save_novel_text(drama_id, "第二章内容", append=True, heading="第2章")
        text = open(path, encoding="utf-8").read()
        assert text.index("第一章内容") < text.index("第二章内容")


# ---------------------------------------------------------------------------
# Front door
# ---------------------------------------------------------------------------

class TestFrontDoor:
    def test_classifies_video_novel_and_comic_urls_with_a_preview(self, isolated_db):
        video = front_door.preview("https://www.youtube.com/watch?v=abc123")
        assert video.content_type == front_door.VIDEO

        novel_url = "https://novel.invalid/book/1/12.html"
        comic_url = "https://comic.invalid/read/1"
        routes = {novel_url: html(NOVEL_PAGE), **_comic_routes("1")}
        client = make_client("generic", ScriptedTransport(routes))
        novel = front_door.preview(novel_url, client=client)
        assert novel.content_type == front_door.NOVEL
        assert novel.language == "zh" and novel.chapter == "第12章"

        comic = front_door.preview(comic_url, client=client)
        assert comic.content_type == front_door.COMIC
        assert comic.image_count >= 3 and "第5话" in comic.title

    def test_preview_imports_nothing(self, isolated_db):
        drama_id = isolated_db.create_drama(title_zh="x", media_type="manhua")
        client = make_client("generic", ScriptedTransport(_comic_routes("1")))
        front_door.preview("https://comic.invalid/read/1", client=client)
        assert isolated_db.list_pages(drama_id) == []

    def test_og_video_page_is_a_video(self):
        page = '<html><head><meta property="og:type" content="video.other"></head></html>'
        assert front_door.classify_html("https://x.invalid/v", page).content_type == front_door.VIDEO

class TestBilibiliRouting:
    """A Bilibili URL routes through BilibiliSource, and its title comes from
    the caller's video_probe (the guarded yt-dlp child), never yt-dlp here."""

    URL = "https://www.bilibili.com/video/BV1xx411c7mD?spm_id_from=333"

    def test_preview_reads_the_title_through_the_probe_with_the_tidied_link(self):
        seen = []
        p = front_door.preview(self.URL, video_probe=lambda u: seen.append(u) or
                               {"title": "A Real Bilibili Video"})
        assert p.content_type == front_door.VIDEO and p.adapter == "bilibili"
        assert p.title == "A Real Bilibili Video"
        assert seen == ["https://www.bilibili.com/video/BV1xx411c7mD"]

    def test_no_probe_reads_no_metadata(self, monkeypatch):
        import sys
        monkeypatch.setitem(sys.modules, "yt_dlp", None)  # any import would raise
        p = front_door.preview(self.URL)
        assert p.adapter == "bilibili" and p.title == ""

    def test_a_failed_read_is_a_note_with_the_fixed_message(self):
        from lib.errors import DependencyUnavailableError

        def probe(url):
            raise DependencyUnavailableError("Reading the link took too long.")
        p = front_door.preview(self.URL, video_probe=probe)
        assert p.notes[-1] == "Couldn't load metadata yet: Reading the link took too long."


# ---------------------------------------------------------------------------
# Chapter ordering
# ---------------------------------------------------------------------------

class TestChapterOrder:
    def test_numeric_not_lexicographic(self):
        titles = ["Chapter 10", "Chapter 2", "Chapter 1"]
        assert sorted(titles, key=lambda t: chapter_order.sort_key(t)) == \
            ["Chapter 1", "Chapter 2", "Chapter 10"]

    def test_mixed_cjk_and_named_sections(self):
        raw = ["第10话", "Epilogue", "第二話", "Prologue", "第1章", "番外 夏日", "第001話",
               "Chapter 3", "第十一话", "Side Story 1"]
        chapters = [ChapterInfo("s", "x", str(i), t) for i, t in enumerate(raw)]
        ordered = chapter_order.sort_chapters(chapters)
        assert [c.title for c in ordered] == ["Prologue", "第1章", "第001話", "第二話", "Chapter 3",
                                             "第10话", "第十一话", "Epilogue", "Side Story 1",
                                             "番外 夏日"]
        assert sorted(c.title for c in ordered) == sorted(raw)      # titles untouched
        assert all(c.sort_key for c in ordered)

    def test_volume_numbers_do_not_masquerade_as_chapters(self):
        assert chapter_order.chapter_number("第2卷 第5话") == 5
        assert chapter_order.sort_key("第2卷 第1话") > chapter_order.sort_key("第1卷 第9话")

    @pytest.mark.parametrize("s,n", [("十", 10), ("二十三", 23), ("一百零五", 105),
                                     ("〇〇七", 7), ("两千", 2000)])
    def test_chinese_numerals(self, s, n):
        assert chapter_order.cn_to_int(s) == n


# ---------------------------------------------------------------------------
# Multi-chapter import into Scanlate's own pipeline
# ---------------------------------------------------------------------------

class TestChapterImport:
    def test_only_selected_chapters_are_fetched_and_pacing_holds(self, isolated_db):
        clock = FakeClock()
        routes = {f"https://img.fake.invalid/{c}/{i}.png": image(600, 900, i + 3 * n)
                  for n, c in enumerate(["c1", "c2", "c3"]) for i in range(2)}
        t = ScriptedTransport(routes, clock)
        client = make_client("fake_comic", t, clock, min_delay=1.0, max_delay=3.0,
                             rng=FixedRng(0.0))
        adapter = FakeComicSource(client, chapters=[("c1", "第1话"), ("c2", "第2话"), ("c3", "第3话")])
        drama_id = isolated_db.create_drama(title_zh="x", media_type="manhua")
        selected = [c for c in adapter.get_chapters("s1") if c.chapter_id in ("c1", "c3")]

        import background_jobs
        from jobs import job_table
        job = "source_import_test"
        background_jobs.clear_job(job)
        job_table._jobs[job] = {"status": "running", "progress": 0.0, "message": "",
                                      "cancel_requested": False, "result": None}
        pipeline.run_import_job(job, "fake_comic", selected, drama_id, adapter=adapter)

        assert adapter.pages_requested == ["c1", "c3"]
        assert all("/c2/" not in u for u in t.urls())
        gaps = [b["t"] - a["t"] for a, b in zip(t.calls, t.calls[1:])]
        assert gaps and all(g >= 1.0 - 1e-9 for g in gaps)
        pages = isolated_db.list_pages(drama_id)
        assert [p["filename"] for p in pages] == [os.path.join("pages", f"page_{i:04d}.png")
                                                   for i in range(4)]
        result = background_jobs.get_status(job)["result"]
        assert [r["ok"] for r in result["chapters"]] == [True, True]
        assert result["stats"]["requests"] == 4
        background_jobs.clear_job(job)

    def test_cancel_stops_between_requests(self, isolated_db):
        import background_jobs
        from jobs import job_table
        routes = {f"https://img.fake.invalid/c1/{i}.png": image(600, 900, i) for i in range(2)}
        clock = FakeClock()
        t = ScriptedTransport(routes, clock)
        client = make_client("fake_comic", t, clock, min_delay=1.0, max_delay=1.0)
        adapter = FakeComicSource(client, chapters=[("c1", "第1话")])
        job = "source_import_cancel"
        job_table._jobs[job] = {"status": "running", "progress": 0.0, "message": "",
                                      "cancel_requested": False, "result": None}
        orig = adapter.download_page

        def download_then_cancel(page):
            out = orig(page)
            background_jobs.request_cancel(job)
            return out
        adapter.download_page = download_then_cancel
        drama_id = isolated_db.create_drama(title_zh="x", media_type="manhua")
        with pytest.raises(background_jobs.JobCancelled):
            pipeline.run_import_job(job, "fake_comic", adapter.get_chapters("s"), drama_id,
                                    adapter=adapter)
        result = background_jobs.get_status(job)["result"]
        assert result["cancelled"] and len(t.calls) == 1
        background_jobs.clear_job(job)

    def _run(self, adapter, drama_id, job="source_import_parse"):
        import background_jobs
        from jobs import job_table
        background_jobs.clear_job(job)
        job_table._jobs[job] = {"status": "running", "progress": 0.0, "message": "",
                                "cancel_requested": False, "result": None}
        pipeline.run_import_job(job, "fake_comic", adapter.get_chapters("s"), drama_id,
                                adapter=adapter)
        result = background_jobs.get_status(job)["result"]
        background_jobs.clear_job(job)
        return result

    def test_a_chapter_with_no_pages_is_a_layout_change_not_an_import(self, isolated_db):
        clock = FakeClock()
        client = make_client("fake_comic", ScriptedTransport({}, clock), clock)
        adapter = FakeComicSource(client, chapters=[("c1", "第1话")])
        adapter.get_pages = lambda chapter: []
        drama_id = isolated_db.create_drama(title_zh="x", media_type="manhua")
        result = self._run(adapter, drama_id)
        assert [r["ok"] for r in result["chapters"]] == [False]
        assert result["chapters"][0]["error"].startswith("LAYOUT_CHANGED")
        assert not store.imported_chapter_ids("fake_comic", "s", drama_id)

    def test_an_adapter_parse_error_fails_one_chapter_as_a_layout_change(
            self, isolated_db, monkeypatch):
        from sources import base
        # This file stands in for an adapter module.
        monkeypatch.setattr(base, "_ADAPTERS_DIR", os.path.dirname(os.path.abspath(__file__))
                            + os.sep)
        clock = FakeClock()
        routes = {f"https://img.fake.invalid/c2/{i}.png": image(600, 900, i) for i in range(2)}
        client = make_client("fake_comic", ScriptedTransport(routes, clock), clock)
        adapter = FakeComicSource(client, chapters=[("c1", "第1话"), ("c2", "第2话")])
        good = adapter.get_pages

        def pages(chapter):
            if chapter.chapter_id == "c1":
                return [].get("items")  # an API answer that is a list, not an object
            return good(chapter)
        adapter.get_pages = pages
        drama_id = isolated_db.create_drama(title_zh="x", media_type="manhua")
        result = self._run(adapter, drama_id)
        assert [r["ok"] for r in result["chapters"]] == [False, True]
        assert result["chapters"][0]["error"].startswith("LAYOUT_CHANGED")

    def test_import_trims_the_cache_after_release(self, isolated_db, monkeypatch):
        """Roadmap 111: the size ceiling runs once the import's own
        temporary rows are released, even when the import is cancelled."""
        import background_jobs
        from jobs import job_table
        from sources import cache as cache_mod
        calls = []
        monkeypatch.setattr(cache_mod.RawCache, "release", lambda self: calls.append("release"))
        monkeypatch.setattr(cache_mod.RawCache, "enforce_ceiling",
                            lambda self: calls.append("ceiling"))
        clock = FakeClock()
        t = ScriptedTransport({"https://img.fake.invalid/c1/0.png": image(600, 900, 0)}, clock)
        adapter = FakeComicSource(make_client("fake_comic", t, clock), chapters=[("c1", "第1话")])
        job = "source_import_ceiling"
        job_table._jobs[job] = {"status": "running", "progress": 0.0, "message": "",
                                      "cancel_requested": True, "result": None}
        drama_id = isolated_db.create_drama(title_zh="x", media_type="manhua")
        with pytest.raises(background_jobs.JobCancelled):
            pipeline.run_import_job(job, "fake_comic", adapter.get_chapters("s"), drama_id,
                                    adapter=adapter)
        assert calls == ["release", "ceiling"]
        background_jobs.clear_job(job)

    def test_an_import_ending_keeps_another_running_imports_cache(self, isolated_db):
        """Import B finishing while import A is mid-chapter releases only
        B's temporary downloads: A's already-cached page stays cached."""
        import threading

        import background_jobs
        from jobs import job_table
        from sources import cache as cache_mod

        def importer(cid, seed):
            clock = FakeClock()
            routes = {f"https://img.fake.invalid/{cid}/{i}.png": image(600, 900, seed + i)
                      for i in range(2)}
            return FakeComicSource(make_client("fake_comic", ScriptedTransport(routes, clock),
                                               clock), chapters=[(cid, cid)])

        a, b = importer("a1", 0), importer("b1", 10)
        a_first = "https://img.fake.invalid/a1/0.png"
        seen = {}
        orig = a.download_page

        def download(page):
            if page.index == 1:   # A has cached page 0; B runs start to finish now
                t = threading.Thread(target=pipeline.run_import_job, args=(
                    "source_import_b", "fake_comic", b.get_chapters("s"), drama_b),
                    kwargs={"adapter": b})
                t.start()
                t.join()
                seen["a_cached"] = cache_mod.RawCache("temporary").get(a_first) is not None
            return orig(page)
        a.download_page = download

        drama_a = isolated_db.create_drama(title_zh="a", media_type="manhua")
        drama_b = isolated_db.create_drama(title_zh="b", media_type="manhua")
        for job in ("source_import_a", "source_import_b"):
            job_table._jobs[job] = {"status": "running", "progress": 0.0, "message": "",
                                          "cancel_requested": False, "result": None}
        pipeline.run_import_job("source_import_a", "fake_comic", a.get_chapters("s"), drama_a,
                                adapter=a)
        assert len(b.downloaded) == 2
        assert seen == {"a_cached": True}
        # Once both have ended, nothing temporary is left behind.
        with store.connect() as conn:
            assert conn.execute("SELECT COUNT(*) FROM cache_index").fetchone()[0] == 0
        for job in ("source_import_a", "source_import_b"):
            background_jobs.clear_job(job)

    def test_a_real_text_source_lands_in_the_novel_import_path_unchanged(self, isolated_db):
        """Step 23e's own manual-check pattern, run as a real automated
        test instead: a text-content adapter's get_chapter_text() output
        reaches Workspace's existing raw-novel file with no pipeline
        changes needed -- the run_import_job "else" branch (as opposed to
        the get_pages() branch every other test in this class exercises)
        had no direct test coverage before this."""
        import importlib
        fifty2shuku = importlib.import_module("sources.adapters.52shuku")

        toc_page = ("<html><head><title>A Novel - 52shuku</title></head><body>"
                   "<ul class='list clearfix'>"
                   "<li class='mulu'><a href='/x/b/1_1.html'>Chapter One</a></li>"
                   "</ul></body></html>")
        chapter_page = ("<html><body><article class='article-content'>"
                       "<div class='book_con fix' id='text'>"
                       "<p>Some imported chapter text.</p></div></article></body></html>")
        base = fifty2shuku.BASE_URL
        clock = FakeClock()
        t = ScriptedTransport({f"{base}/x/b/1.html": html(toc_page),
                              f"{base}/x/b/1_1.html": html(chapter_page)}, clock)
        client = make_client("52shuku", t, clock)
        adapter = fifty2shuku.FiftyTwoShukuSource(client=client)
        chapters = adapter.get_chapters("x/b/1.html")

        drama_id = isolated_db.create_drama(title_en="Imported Novel", media_type="novel",
                                            content_mode="novel_narration")
        import background_jobs
        from jobs import job_table
        job = "source_import_text_test"
        background_jobs.clear_job(job)
        job_table._jobs[job] = {"status": "running", "progress": 0.0, "message": "",
                                      "cancel_requested": False, "result": None}
        pipeline.run_import_job(job, "52shuku", chapters, drama_id, adapter=adapter)

        result = background_jobs.get_status(job)["result"]
        assert result["chapters"] == [{"chapter_id": "1", "title": "Chapter One",
                                       "ok": True, "chars": len("Some imported chapter text.")}]
        saved_path = os.path.join(isolated_db.drama_dir(drama_id), pipeline.RAW_NOVEL_FILENAME)
        assert os.path.exists(saved_path)
        with open(saved_path, encoding="utf-8") as f:
            saved_text = f.read()
        assert "Some imported chapter text." in saved_text
        assert "Chapter One" in saved_text  # the heading save_novel_text prepends
        background_jobs.clear_job(job)

    def test_demo_source_pages_land_as_ordinary_scanlate_pages(self, isolated_db):
        from PIL import Image
        store.set_setting("demo_source_enabled", True)
        clock = FakeClock()
        demo = registry.get_adapter("demo", sleep=clock.sleep, clock=clock.clock)
        chapter = demo.get_chapters("1")[0]
        images = [demo.download_page(p) for p in demo.get_pages(chapter)]
        drama_id = isolated_db.create_drama(title_zh="演示", media_type="manhua")
        assert pipeline.add_page_images(drama_id, images) == 3
        for p in isolated_db.list_pages(drama_id):
            path = os.path.join(isolated_db.drama_dir(drama_id), p["filename"])
            with Image.open(path) as im:
                assert im.size == (p["width"], p["height"])

    def test_demo_challenge_series_hands_off(self, isolated_db):
        from sources.models import ChallengeDetected
        store.set_setting("demo_source_enabled", True)
        clock = FakeClock()
        demo = registry.get_adapter("demo", sleep=clock.sleep, clock=clock.clock)
        page = demo.get_pages(demo.get_chapters("2")[0])[0]
        with pytest.raises(ChallengeDetected):
            demo.download_page(page)

    def test_non_native_formats_are_converted_for_scanlate(self, isolated_db):
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (300, 500), "white").save(buf, "WEBP")
        drama_id = isolated_db.create_drama(title_zh="x", media_type="manhua")
        pipeline.add_page_images(drama_id, [(buf.getvalue(), ".webp")])
        assert isolated_db.list_pages(drama_id)[0]["filename"].endswith(".png")

    def test_demo_source_hidden_until_enabled(self, isolated_db):
        assert not registry.is_enabled("demo")
        store.set_setting("demo_source_enabled", True)
        assert registry.is_enabled("demo")


class _Crash(BaseException):
    """Stands in for the process dying: nothing in the pipeline catches it."""


class FakeTextSource(SourceAdapter):
    name = "fake_text"
    display_name = "Fake Text"
    content_types = ["novel"]

    def get_chapter_text(self, chapter):
        return f"{chapter.chapter_id} 的正文，只有一次。"


class TestChapterCommit:
    """A chapter is either written and recorded in imported_chapters, or
    left in the retry manifest in a state a retry can't duplicate."""

    @pytest.fixture
    def job(self):
        import background_jobs
        from jobs import job_table
        job = "source_import_commit"
        background_jobs.clear_job(job)
        job_table._jobs[job] = {"status": "running", "progress": 0.0, "message": "",
                                      "cancel_requested": False, "result": None}
        yield job
        background_jobs.clear_job(job)

    def _run(self, job, adapter, drama_id, *cids, title="第1章"):
        import background_jobs
        chapters = [ChapterInfo(adapter.name, "s1", c, title) for c in (cids or ("c1",))]
        pipeline.run_import_job(job, adapter.name, chapters, drama_id, adapter=adapter)
        return background_jobs.get_status(job)["result"]["chapters"]

    def _path(self, isolated_db, drama_id):
        return os.path.join(isolated_db.drama_dir(drama_id), pipeline.RAW_NOVEL_FILENAME)

    def _text(self, isolated_db, drama_id):
        with open(self._path(isolated_db, drama_id), encoding="utf-8") as f:
            return f.read()

    def _novel(self, isolated_db):
        return (isolated_db.create_drama(title_zh="x", media_type="novel"),
                FakeTextSource(make_client("fake_text", ScriptedTransport({}))))

    def _retry(self, source, drama_id):
        return [(r["chapter_id"], r["status"])
                for r in store.import_retry_rows(source, "s1", drama_id)]

    def _comic(self):
        clock = FakeClock()
        routes = {f"https://img.fake.invalid/c1/{i}.png": image(600, 900, i) for i in range(2)}
        return FakeComicSource(make_client("fake_comic", ScriptedTransport(routes, clock), clock),
                               chapters=[("c1", "第1话")])

    def _pages_on_disk(self, isolated_db, drama_id):
        pages_dir = os.path.join(isolated_db.drama_dir(drama_id), "pages")
        return sorted(os.listdir(pages_dir)) if os.path.isdir(pages_dir) else []

    def _crash_on(self, monkeypatch, obj, name):
        def crash(*a, **kw):
            raise _Crash()
        monkeypatch.setattr(obj, name, crash)

    def test_text_record_failure_is_retryable_and_reimport_does_not_duplicate(
            self, isolated_db, monkeypatch, job):
        drama_id, adapter = self._novel(isolated_db)
        real = store.record_imported

        def broken(*a, **kw):
            raise RuntimeError("sources.db is locked")
        monkeypatch.setattr(store, "record_imported", broken)
        rows = self._run(job, adapter, drama_id)
        assert rows == [{"chapter_id": "c1", "title": "第1章", "ok": False,
                         "error": pipeline._NOT_RECORDED}]
        assert store.imported_chapter_ids("fake_text", "s1", drama_id) == set()
        assert self._retry("fake_text", drama_id) == [("c1", "failed")]

        monkeypatch.setattr(store, "record_imported", real)
        assert self._run(job, adapter, drama_id)[0]["ok"] is True
        assert self._text(isolated_db, drama_id).count("c1 的正文") == 1
        assert store.imported_chapter_ids("fake_text", "s1", drama_id) == {"c1"}
        assert self._retry("fake_text", drama_id) == []

    def test_text_crash_before_the_record_leaves_a_clean_retry(self, isolated_db, monkeypatch,
                                                               job):
        drama_id, adapter = self._novel(isolated_db)
        pipeline.save_novel_text(drama_id, "前文", heading="序")
        real = store.record_imported
        self._crash_on(monkeypatch, store, "record_imported")
        with pytest.raises(_Crash):
            self._run(job, adapter, drama_id)
        assert self._retry("fake_text", drama_id) == [("c1", "failed")]

        monkeypatch.setattr(store, "record_imported", real)
        assert self._run(job, adapter, drama_id)[0]["ok"] is True
        text = self._text(isolated_db, drama_id)
        assert text.count("c1 的正文") == 1 and text.index("前文") < text.index("c1 的正文")

    def test_a_torn_append_is_cut_off_and_written_once(self, isolated_db, monkeypatch, job):
        drama_id, adapter = self._novel(isolated_db)
        path = pipeline.save_novel_text(drama_id, "前文", heading="序")
        real = pipeline._fsync
        self._crash_on(monkeypatch, pipeline, "_fsync")
        with pytest.raises(_Crash):
            self._run(job, adapter, drama_id)
        whole = open(path, "rb").read()
        with open(path, "r+b") as f:   # the crash cut the write short
            f.truncate(len(whole) - 7)

        monkeypatch.setattr(pipeline, "_fsync", real)
        assert self._run(job, adapter, drama_id)[0]["ok"] is True
        assert open(path, "rb").read() == whole

    def test_a_failed_append_leaves_the_file_unchanged_and_is_retryable(
            self, isolated_db, monkeypatch, job):
        drama_id, adapter = self._novel(isolated_db)
        path = pipeline.save_novel_text(drama_id, "前文", heading="序")
        before = open(path, "rb").read()
        real = pipeline._fsync

        def disk_full(fd):
            raise OSError("disk full")
        monkeypatch.setattr(pipeline, "_fsync", disk_full)
        assert self._run(job, adapter, drama_id) == [
            {"chapter_id": "c1", "title": "第1章", "ok": False, "error": pipeline._NOT_SAVED}]
        assert open(path, "rb").read() == before
        assert self._retry("fake_text", drama_id) == [("c1", "failed")]

        monkeypatch.setattr(pipeline, "_fsync", real)
        assert self._run(job, adapter, drama_id)[0]["ok"] is True
        assert self._text(isolated_db, drama_id).count("c1 的正文") == 1

    def test_a_torn_first_write_to_a_new_file_is_rewritten_without_a_separator(
            self, isolated_db, monkeypatch, job):
        drama_id, adapter = self._novel(isolated_db)
        path = self._path(isolated_db, drama_id)
        real = pipeline._fsync
        self._crash_on(monkeypatch, pipeline, "_fsync")
        with pytest.raises(_Crash):
            self._run(job, adapter, drama_id)
        whole = open(path, "rb").read()
        assert not whole.startswith(os.linesep.encode())
        with open(path, "r+b") as f:
            f.truncate(5)

        monkeypatch.setattr(pipeline, "_fsync", real)
        assert self._run(job, adapter, drama_id)[0]["ok"] is True
        assert open(path, "rb").read() == whole

    def test_a_failed_first_write_removes_the_new_file(self, isolated_db, monkeypatch, job):
        drama_id, adapter = self._novel(isolated_db)

        def disk_full(fd):
            raise OSError("disk full")
        monkeypatch.setattr(pipeline, "_fsync", disk_full)
        assert self._run(job, adapter, drama_id)[0]["error"] == pipeline._NOT_SAVED
        assert not os.path.exists(self._path(isolated_db, drama_id))
        rows = store.import_retry_rows("fake_text", "s1", drama_id)
        assert [(r["status"], r["error"]) for r in rows] == [("failed", pipeline._NOT_SAVED)]

    def test_an_old_sources_db_gains_text_offset(self, isolated_db):
        import sqlite3
        store.connect().close()
        with sqlite3.connect(store.db_path()) as conn:
            conn.execute("DROP TABLE import_retry")
            conn.execute("CREATE TABLE import_retry (source TEXT NOT NULL, series_id TEXT NOT NULL, "
                         "drama_id INTEGER NOT NULL, chapter_id TEXT NOT NULL, title TEXT NOT NULL "
                         "DEFAULT '', status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', "
                         "updated_at REAL NOT NULL, PRIMARY KEY (source, series_id, drama_id, "
                         "chapter_id))")
            conn.execute("INSERT INTO import_retry VALUES ('a', 's1', 1, 'c1', '', 'failed', '', 0)")
        store._initialised.clear()   # the next process start: migrations run again
        for _ in range(2):   # the second connect finds the column already there
            with store.connect() as conn:
                cols = [r["name"] for r in conn.execute("PRAGMA table_info(import_retry)")]
            assert cols.count("text_offset") == 1
        assert store.import_text_offset("a", "s1", 1, "c1") is None

    def test_append_writes_only_the_new_block(self, isolated_db, monkeypatch, job):
        import builtins
        drama_id, adapter = self._novel(isolated_db)
        path = pipeline.save_novel_text(drama_id, "前文", heading="序")
        before = open(path, "rb").read()
        real_open, modes = builtins.open, []

        def spy(file, mode="r", *a, **kw):
            if file == path:
                modes.append(mode)
            return real_open(file, mode, *a, **kw)
        monkeypatch.setattr(builtins, "open", spy)
        assert self._run(job, adapter, drama_id)[0]["ok"] is True
        monkeypatch.setattr(builtins, "open", real_open)
        assert modes == ["ab"]
        assert open(path, "rb").read().startswith(before)

    def test_distinct_chapters_with_identical_text_are_all_appended(self, isolated_db,
                                                                    monkeypatch, job):
        drama_id, adapter = self._novel(isolated_db)
        adapter.get_chapter_text = lambda chapter: "今日请假，明天补更。"
        rows = self._run(job, adapter, drama_id, "c1", "c2", title="请假条")
        assert [r["ok"] for r in rows] == [True, True]
        assert self._text(isolated_db, drama_id).count("今日请假") == 2

        real = store.record_imported
        self._crash_on(monkeypatch, store, "record_imported")
        with pytest.raises(_Crash):
            self._run(job, adapter, drama_id, "c3", title="请假条")
        monkeypatch.setattr(store, "record_imported", real)
        assert self._run(job, adapter, drama_id, "c3", title="请假条")[0]["ok"] is True
        assert self._text(isolated_db, drama_id).count("今日请假") == 3

    def test_comic_record_failure_removes_the_pages_so_a_retry_adds_them_once(
            self, isolated_db, monkeypatch, job):
        drama_id = isolated_db.create_drama(title_zh="x", media_type="manhua")
        real = store.record_imported

        def broken(*a, **kw):
            raise RuntimeError("sources.db is locked")
        monkeypatch.setattr(store, "record_imported", broken)
        rows = self._run(job, self._comic(), drama_id)
        assert rows[0]["ok"] is False and rows[0]["error"] == pipeline._NOT_RECORDED
        assert isolated_db.list_pages(drama_id) == []
        assert self._pages_on_disk(isolated_db, drama_id) == []
        assert self._retry("fake_comic", drama_id) == [("c1", "failed")]

        monkeypatch.setattr(store, "record_imported", real)
        assert self._run(job, self._comic(), drama_id)[0] == {
            "chapter_id": "c1", "title": "第1章", "ok": True, "pages": 2}
        assert len(isolated_db.list_pages(drama_id)) == 2
        assert store.imported_chapter_ids("fake_comic", "s1", drama_id) == {"c1"}
        assert self._retry("fake_comic", drama_id) == []

    def test_comic_crash_before_the_record_is_marked_partial(self, isolated_db, monkeypatch,
                                                            job):
        drama_id = isolated_db.create_drama(title_zh="x", media_type="manhua")
        self._crash_on(monkeypatch, store, "record_imported")
        with pytest.raises(_Crash):
            self._run(job, self._comic(), drama_id)
        # Pages a dead process wrote can't be taken back: never auto-retried.
        assert self._retry("fake_comic", drama_id) == [("c1", "partial")]

    def test_a_page_error_mid_chapter_leaves_no_pages_and_is_retryable(
            self, isolated_db, monkeypatch, job):
        drama_id = isolated_db.create_drama(title_zh="x", media_type="manhua")
        real = isolated_db.create_page
        calls = []

        def second_fails(*a, **kw):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("disk full")
            return real(*a, **kw)
        monkeypatch.setattr(isolated_db, "create_page", second_fails)
        assert self._run(job, self._comic(), drama_id) == [
            {"chapter_id": "c1", "title": "第1章", "ok": False, "error": pipeline._ROLLED_BACK}]
        assert isolated_db.list_pages(drama_id) == []
        assert self._pages_on_disk(isolated_db, drama_id) == []
        assert self._retry("fake_comic", drama_id) == [("c1", "failed")]

    def test_a_failed_rollback_leaves_the_chapter_partial(self, isolated_db, monkeypatch, job):
        drama_id = isolated_db.create_drama(title_zh="x", media_type="manhua")
        real = isolated_db.create_page
        calls = []

        def second_fails(*a, **kw):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("disk full")
            return real(*a, **kw)
        monkeypatch.setattr(isolated_db, "create_page", second_fails)

        def cannot_remove(*a, **kw):
            raise RuntimeError("library.db is locked")
        monkeypatch.setattr(pipeline, "_discard_pages", cannot_remove)
        with pytest.raises(RuntimeError):
            self._run(job, self._comic(), drama_id)
        assert len(isolated_db.list_pages(drama_id)) == 1
        assert self._retry("fake_comic", drama_id) == [("c1", "partial")]

    @pytest.mark.parametrize("comic", [False, True])
    def test_no_content_is_written_when_the_marker_cannot_be(self, isolated_db, monkeypatch,
                                                            job, comic):
        def broken(*a, **kw):
            raise RuntimeError("sources.db is read-only")
        monkeypatch.setattr(store, "mark_text_in_flight", broken)
        monkeypatch.setattr(store, "record_import_retry", broken)
        if comic:
            drama_id, adapter = isolated_db.create_drama(title_zh="x", media_type="manhua"), \
                self._comic()
        else:
            drama_id, adapter = self._novel(isolated_db)
        rows = self._run(job, adapter, drama_id)
        assert rows[0]["ok"] is False and rows[0]["error"] == pipeline._NO_BOOKKEEPING
        assert not os.path.exists(self._path(isolated_db, drama_id))
        assert isolated_db.list_pages(drama_id) == []


class TestTermsOfServiceBlocking:
    """Step 25g item 1: a real import folds its ladder run into the
    source's capability record, and a record whose terms block says the
    ToS prohibits automated access refuses before anything is sent."""

    def _prohibit(self, source):
        from sources import ladder
        caps = ladder.load_capabilities(source)
        caps.terms = {"checked": True, "tos_prohibited": True}
        ladder.save_capabilities(source, caps)

    def test_generic_import_records_the_ladder_run(self, isolated_db):
        from sources import ladder
        client = make_client("generic", ScriptedTransport(_comic_routes("1")))
        generic_import.import_comic_page("https://comic.invalid/read/1", client=client)
        caps = ladder.load_capabilities("generic")
        assert caps.tiers["STATIC_HTTP"].tested and caps.tiers["STATIC_HTTP"].ok
        assert caps.access_method == "STATIC_HTTP"

    @pytest.mark.skip(reason="ToS/robots enforcement intentionally deactivated 2026-09-27 per explicit user decision -- see sources/ladder.py:check_terms")
    def test_prohibited_source_is_refused_before_any_request(self, isolated_db):
        from sources.models import TermsProhibited
        self._prohibit("generic")
        t = ScriptedTransport(_comic_routes("1"))
        with pytest.raises(TermsProhibited) as e:
            generic_import.import_comic_page("https://comic.invalid/read/1",
                                             client=make_client("generic", t))
        assert e.value.reason == FailureReason.TOS_PROHIBITED
        from sources import adaptive
        with pytest.raises(TermsProhibited):
            adaptive.import_novel("https://comic.invalid/read/1", client=make_client("generic", t))
        with pytest.raises(TermsProhibited):
            adaptive.import_comic("https://comic.invalid/read/1", client=make_client("generic", t))
        assert t.calls == []

    @pytest.mark.skip(reason="ToS/robots enforcement intentionally deactivated 2026-09-27 per explicit user decision -- see sources/ladder.py:check_terms")
    def test_a_pasted_link_uses_the_matching_adapters_record(self, isolated_db, monkeypatch):
        from sources.models import TermsProhibited

        class ProhibitedSite(SourceAdapter):
            name = "tos_site"
            url_patterns = [r"tos-site\.invalid/"]

            def capabilities(self):
                caps = super().capabilities()
                caps.terms = {"checked": True, "tos_prohibited": True}
                return caps
        monkeypatch.setitem(registry._ADAPTERS, "tos_site", ProhibitedSite)
        from sources import adaptive
        registry.set_enabled("tos_site", False)   # switched off: its terms still apply
        with pytest.raises(TermsProhibited):
            adaptive.import_comic("https://tos-site.invalid/ch/1")
        with pytest.raises(TermsProhibited):
            adaptive.import_novel("https://tos-site.invalid/ch/1")
        registry.set_enabled("tos_site", True)
        with pytest.raises(TermsProhibited):
            front_door.preview("https://tos-site.invalid/ch/1")

    @pytest.mark.skip(reason="ToS/robots enforcement intentionally deactivated 2026-09-27 per explicit user decision -- see sources/ladder.py:check_terms")
    def test_multi_chapter_import_is_refused(self, isolated_db):
        import background_jobs
        from jobs import job_table
        routes = {f"https://img.fake.invalid/c1/{i}.png": image(600, 900, i) for i in range(2)}
        t = ScriptedTransport(routes)
        adapter = FakeComicSource(make_client("fake_comic", t),
                                  chapters=[("c1", "第1话"), ("c2", "第2话")])
        self._prohibit("fake_comic")
        drama_id = isolated_db.create_drama(title_zh="x", media_type="manhua")
        job = "source_import_tos"
        job_table._jobs[job] = {"status": "running", "progress": 0.0, "message": "",
                                      "cancel_requested": False, "result": None}
        pipeline.run_import_job(job, "fake_comic", adapter.get_chapters("s"), drama_id,
                                adapter=adapter)
        result = background_jobs.get_status(job)["result"]
        assert len(result["chapters"]) == 1 and not result["chapters"][0]["ok"]
        assert "TOS_PROHIBITED" in result["chapters"][0]["error"]
        assert t.calls == [] and isolated_db.list_pages(drama_id) == []
        background_jobs.clear_job(job)

    @pytest.mark.skip(reason="ToS/robots enforcement intentionally deactivated 2026-09-27 per explicit user decision -- see sources/ladder.py:check_terms")
    def test_a_stale_stored_record_cant_clear_a_corrected_built_in_prohibition(self, isolated_db):
        """Step 25q gap 1: an earlier import already stored a clean
        record. The adapter's own built-in default has since been
        corrected to prohibited -- the stale stored `False` must not
        keep overriding it."""
        from sources import ladder
        from sources.models import SourceCapabilities, TermsProhibited
        # A real earlier import recorded a clean, un-prohibited result.
        ladder.record_ladder_result("fake_comic", ladder.LadderResult(
            url="https://comic.invalid/read/1", tier="STATIC_HTTP",
            technical_status="SUPPORTED", capability_status="VERIFIED"))
        assert not ladder.load_capabilities("fake_comic").terms.get("tos_prohibited")
        # The adapter's own built-in default is now corrected to prohibited.
        corrected_default = SourceCapabilities(platform="Fake Comic",
                                               terms={"tos_prohibited": True})
        with pytest.raises(TermsProhibited):
            ladder.check_terms("fake_comic", corrected_default)

    @pytest.mark.skip(reason="ToS/robots enforcement intentionally deactivated 2026-09-27 per explicit user decision -- see sources/ladder.py:check_terms")
    def test_multi_search_skips_a_prohibited_source(self, isolated_db):
        A = _named("A", "src_a")
        B = _named("B", "src_b")
        a = A(make_client("src_a", ScriptedTransport()), results=[("1", "Demo Comic")])
        b = B(make_client("src_b", ScriptedTransport()), results=[("9", "Also Demo")])
        self._prohibit("src_b")
        out = registry.multi_search("demo", adapters=[a, b])
        assert out.per_source_counts.get("src_a") == 1
        assert out.per_source_counts.get("src_b", None) in (0, None)
        assert [r.source for m in out.results for r in m.entries] == ["src_a"]
        assert "src_b" in out.errors and "TOS_PROHIBITED" in out.errors["src_b"]

    @pytest.mark.skip(reason="ToS/robots enforcement intentionally deactivated 2026-09-27 per explicit user decision -- see sources/ladder.py:check_terms")
    def test_tracked_series_checker_skips_a_prohibited_source(self, isolated_db, monkeypatch):
        adapter = FakeComicSource(make_client("fake_comic", ScriptedTransport()),
                                  chapters=[("c1", "第1话"), ("c2", "第2话")])
        monkeypatch.setattr(registry, "is_enabled", lambda name: True)
        store.track_series("fake_comic", "s1", "Series")
        self._prohibit("fake_comic")
        out = chapter_check_service.run_check_cycle(adapter_factory=lambda n: adapter)
        assert out["checked"] == 0 and out["new"] == 0
        assert "Series" in out["errors"] and "TOS_PROHIBITED" in out["errors"]["Series"]
        assert adapter.chapters and store.list_notifications() == []

    @pytest.mark.skip(reason="ToS/robots enforcement intentionally deactivated 2026-09-27 per explicit user decision -- see sources/ladder.py:check_terms")
    def test_test_tier_refuses_a_prohibited_source(self, isolated_db):
        """Step 28 gap 1: the Sources tab's "Test Now" diagnostic buttons
        went straight to the tier function with no check_terms() call --
        the one network-touching action path in the package that didn't
        already have one."""
        from sources import ladder
        from sources.models import AccessTier, TermsProhibited
        self._prohibit("fake_comic")
        t = ScriptedTransport(_comic_routes("1"))
        with pytest.raises(TermsProhibited):
            ladder.test_tier("fake_comic", AccessTier.STATIC_HTTP,
                             "https://comic.invalid/read/1",
                             ladder.static_tier(make_client("fake_comic", t)))
        assert t.calls == []
        caps = ladder.load_capabilities("fake_comic")
        assert not caps.tiers.get("STATIC_HTTP") or not caps.tiers["STATIC_HTTP"].tested



class TestMultiSearchDeadline:
    def test_a_slow_source_does_not_hold_the_others(self, isolated_db):
        import threading
        import time

        release = threading.Event()
        A = _named("A", "src_a")
        S = _named("S", "src_slow")

        class Slow(S):
            def search(self, query, page=1):
                release.wait(10)
                return []

        a = A(make_client("src_a", ScriptedTransport()), results=[("1", "Demo Comic")])
        slow = Slow(make_client("src_slow", ScriptedTransport()))
        t0 = time.perf_counter()
        try:
            out = registry.multi_search("demo", adapters=[a, slow], deadline=0.3)
        finally:
            release.set()
        assert time.perf_counter() - t0 < 5
        assert out.per_source_counts["src_a"] == 1
        assert "No answer within" in out.errors["src_slow"]
        assert [m.key for m in out.results] == ["democomic"]


class TestSearchRanking:
    def test_the_searched_title_comes_first_whatever_source_answers_first(self, isolated_db):
        A = _named("A", "src_a")
        B = _named("B", "src_b")
        a = A(make_client("src_a", ScriptedTransport()),
              results=[("1", "Unrelated One"), ("2", "Demo Comic Side Story"), ("3", "Another Demo Comic Tale")])
        b = B(make_client("src_b", ScriptedTransport()), results=[("9", "Demo Comic")])
        out = registry.multi_search("demo comic", adapters=[a, b])
        assert [m.title for m in out.results] == ["Demo Comic", "Demo Comic Side Story",
                                                  "Another Demo Comic Tale", "Unrelated One"]

    def test_more_sources_win_a_tie_and_equal_ones_keep_their_order(self):
        def merged(title, *sources):
            m = registry.MergedResult(title=title, key=registry.normalize_title(title))
            m.entries = [type("E", (), {"source": s})() for s in sources]
            return m
        ranked = registry.rank_results("x", [merged("First", "a"), merged("Second", "a", "b"), merged("Third", "a")])
        assert [m.title for m in ranked] == ["Second", "First", "Third"]


class _Lang:
    def __init__(self, name, languages, query_script="hans"):
        self.name, self.languages, self.query_script = name, languages, query_script


class TestQueryVariants:
    def test_a_query_only_goes_to_sites_that_can_read_its_script(self):
        sites = [_Lang("zh1", ["zh"]), _Lang("ja1", ["ja"]), _Lang("ko1", ["ko"]), _Lang("en1", ["en"])]
        assert set(query_variants.plan_queries(sites, "나 혼자만 레벨업")) == {"ko1", "en1"}
        assert set(query_variants.plan_queries(sites, "進撃の巨人")) == {"ja1", "en1"}
        assert set(query_variants.plan_queries(sites, "斗罗大陆")) == {"zh1", "ja1", "en1"}
        assert set(query_variants.plan_queries(sites, "Solo Leveling")) == {"zh1", "ja1", "ko1", "en1"}

    def test_each_site_gets_its_own_alias(self):
        sites = [_Lang("zh1", ["zh"]), _Lang("ko1", ["ko"]), _Lang("en1", ["en"])]
        plan = query_variants.plan_queries(sites, "Tomb Raider Notes", ["盗墓笔记", "도굴 노트"])
        assert plan == {"zh1": "盗墓笔记", "ko1": "도굴 노트", "en1": "Tomb Raider Notes"}

    def test_traditional_sites_get_traditional_text_when_opencc_is_there(self, monkeypatch):
        import segment
        pytest.importorskip("opencc")
        plan = query_variants.plan_queries([_Lang("tw", ["zh"], "hant"), _Lang("cn", ["zh"])], "盗墓笔记")
        assert plan == {"tw": "盜墓筆記", "cn": "盗墓笔记"}
        assert segment.opencc_t2s().convert("盜墓筆記") == "盗墓笔记"

    def test_without_opencc_text_is_sent_unchanged(self, monkeypatch):
        import segment

        def missing():
            raise ImportError("opencc")
        monkeypatch.setattr(segment, "opencc_t2s", missing)
        monkeypatch.setattr(segment, "opencc_s2t", missing)
        plan = query_variants.plan_queries([_Lang("tw", ["zh"], "hant")], "盜墓筆記")
        assert plan == {"tw": "盜墓筆記"}

    def test_multi_search_asks_each_source_its_own_text_and_skips_the_rest(self, isolated_db):
        A, B, C = _named("A", "src_a"), _named("B", "src_b"), _named("C", "src_c")
        asked = []

        class Spy:
            def __init__(self, inner):
                self._a, self.name = inner, inner.name

            def supports(self, m):
                return True

            def capabilities(self):
                return self._a.capabilities()

            def search(self, q):
                asked.append((self.name, q))
                return self._a.search(q)
        sources = [Spy(X(make_client(n, ScriptedTransport()), results=[("1", "x")]))
                   for X, n in ((A, "src_a"), (B, "src_b"), (C, "src_c"))]
        registry.multi_search("q", adapters=sources, queries={"src_a": "一", "src_b": "two"})
        assert sorted(asked) == [("src_a", "一"), ("src_b", "two")]

    def test_a_stored_alias_ranks_just_below_the_query_match(self):
        def merged(title):
            m = registry.MergedResult(title=title, key=registry.fold_key(title))
            m.entries = [type("E", (), {"source": "a"})()]
            return m
        ranked = registry.rank_results("tomb notes", [merged("盗墓笔记"), merged("Tomb Notes Side"),
                                                      merged("Tomb Notes")], aliases=["盗墓笔记"])
        assert [m.title for m in ranked] == ["Tomb Notes", "盗墓笔记", "Tomb Notes Side"]

    def test_traditional_and_simplified_listings_are_one_result(self):
        pytest.importorskip("opencc")
        assert registry.fold_key("盜墓筆記") == registry.fold_key("盗墓笔记")


class TestSearchRunsEverySourceAtOnce:
    def test_all_sources_are_asked_together_and_their_times_are_kept(self):
        import threading
        n = 8
        gate = threading.Barrier(n, timeout=5)    # trips only if all n searches are running at the same moment

        class Slow:
            def __init__(self, name):
                self.name = name

            def supports(self, m):
                return True

            def capabilities(self):
                return None

            def search(self, q):
                gate.wait()
                return [SearchResult(self.name, "1", "Same Title")]
        out = registry.multi_search("same title", adapters=[Slow(f"s{i}") for i in range(n)], deadline=10)
        assert out.errors == {} and out.per_source_counts == {f"s{i}": 1 for i in range(n)}
        assert set(out.per_source_seconds) == {f"s{i}" for i in range(n)}


class TestStragglersDoNotHoldTheSearch:
    def _adapter(self, name, delay):
        import time

        class A:
            def supports(self, m):
                return True

            def capabilities(self):
                return None

            def search(self, q):
                time.sleep(delay)
                return [SearchResult(name, "1", f"Title {name}")]
        a = A()
        a.name = name
        return a

    def test_the_search_ends_a_short_grace_after_most_sources_answered(self):
        import time
        adapters = [self._adapter(f"f{i}", 0.0) for i in range(8)] + [self._adapter("stuck", 5.0), self._adapter("late", 5.0)]
        started = time.monotonic()
        out = registry.multi_search("title", adapters=adapters, deadline=30, grace=0.4)
        assert time.monotonic() - started < 2.5
        assert set(out.errors) == {"stuck", "late"} and "No answer within" in out.errors["stuck"]
        assert out.per_source_counts["f0"] == 1

    def test_a_slow_source_that_answers_within_the_grace_is_kept(self):
        adapters = [self._adapter(f"f{i}", 0.0) for i in range(8)] + [self._adapter("slowish", 0.3), self._adapter("x", 0.0)]
        out = registry.multi_search("title", adapters=adapters, deadline=30, grace=2.0)
        assert out.errors == {} and out.per_source_counts["slowish"] == 1

    def test_a_small_search_still_waits_for_everyone_up_to_the_deadline(self):
        out = registry.multi_search("title", adapters=[self._adapter("a", 0.0), self._adapter("b", 0.5)], deadline=30, grace=0.1)
        assert out.errors == {} and out.per_source_counts["b"] == 1
