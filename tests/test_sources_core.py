"""
tests/test_sources_core.py -- Step 23: the adapter interface, the paced
client, health/backoff, the cache, the access ladder and diagnostics.

All offline: a scripted transport stands in for the network, and a fake
clock stands in for real waiting.
"""

import importlib
import re
import time
import types

import pytest

from sources import base
from sources import cache as cache_mod
from sources import health, ladder, store
from sources.base import SourceAdapter
from sources.http import PacingPolicy, SourceClient, reset_pacing_state
from sources.http_transport import _requests_transport
from sources.models import (AccessTier, CapabilityStatus, ChallengeDetected, ChapterInfo,
                            ContentAccess, FailureReason, FetchFailed, NotSupportedError,
                            PageRef, SearchResult, SeriesInfo, SourceCapabilities, SourceError,
                            SourceUnavailable, TechnicalStatus, TermsProhibited)

from .sources_helpers import FakeClock, FixedRng, ScriptedTransport, html, make_client
from requests.cookies import CookieConflictError
from sources.models import FetchFailed


# ---------------------------------------------------------------------------
# The interface
# ---------------------------------------------------------------------------

class PartialAdapter(SourceAdapter):
    """Implements only search/get_series/get_chapters/get_pages -- no
    login, no download_page, no chapter text."""
    name = "partial"
    display_name = "Partial"
    content_types = ["manhua"]

    def search(self, query, page=1):
        return [SearchResult(self.name, "s1", f"Result for {query}")]

    def get_series(self, series_id):
        return SeriesInfo(self.name, series_id, "Series One")

    def get_chapters(self, series_id):
        return [ChapterInfo(self.name, series_id, "c1", "第1话")]

    def get_pages(self, chapter):
        return [PageRef(self.name, chapter.chapter_id, 0, "https://x.invalid/1.png")]


class TestAdapterInterface:
    def test_partial_adapter_works_through_the_interface(self, isolated_db):
        a = PartialAdapter(client=make_client("partial", ScriptedTransport()))
        assert a.search("abc")[0].title == "Result for abc"
        assert a.get_series("s1").title == "Series One"
        chapters = a.get_chapters("s1")
        assert [c.chapter_id for c in chapters] == ["c1"]
        assert a.get_pages(chapters[0])[0].url.endswith("1.png")

    def test_unimplemented_optional_methods_fail_cleanly(self, isolated_db):
        a = PartialAdapter(client=make_client("partial", ScriptedTransport()))
        for call in (lambda: a.login(), lambda: a.refresh_session(),
                     lambda: a.download_page(None), lambda: a.get_chapter_text(None)):
            with pytest.raises(NotSupportedError) as e:
                call()
            assert "Partial" in str(e.value)

    def test_supports_reports_what_is_overridden(self, isolated_db):
        a = PartialAdapter(client=make_client("partial", ScriptedTransport()))
        assert a.supports("search") and a.supports("get_pages")
        assert not a.supports("login") and not a.supports("download_page")

    def test_capabilities_start_untested(self, isolated_db):
        caps = PartialAdapter(client=make_client("partial", ScriptedTransport())).capabilities()
        assert caps.status == CapabilityStatus.UNTESTED.value
        assert all(not t.tested for t in caps.tiers.values())
        assert caps.technical == {} and caps.terms == {}


# ---------------------------------------------------------------------------
# Pacing, retries, challenges
# ---------------------------------------------------------------------------

class TestPacing:
    def test_default_pacing_is_applied_to_a_multi_page_fetch(self, isolated_db):
        reset_pacing_state()
        clock = FakeClock()
        urls = [f"https://site.invalid/p{i}.png" for i in range(5)]
        t = ScriptedTransport({u: html("x") for u in urls}, clock)
        policy = PacingPolicy.from_settings()
        assert (policy.min_delay, policy.max_delay, policy.max_concurrent, policy.max_retries) == \
            (3.0, 8.0, 1, 3)
        c = SourceClient("paced", policy=policy, transport=t, sleep=clock.sleep,
                         clock=clock.clock, rng=FixedRng(0.5))
        for u in urls:
            c.get(u)
        times = [call["t"] for call in t.calls]
        gaps = [b - a for a, b in zip(times, times[1:])]
        assert gaps == pytest.approx([5.5] * 4)      # midpoint of the 3-8s default
        assert c.snapshot()["requests"] == 5

    def test_changing_settings_changes_the_pacing(self, isolated_db):
        store.set_setting("pace_min_delay", 5.0)
        store.set_setting("pace_max_delay", 5.0)
        store.set_setting("max_retries", 1)
        reset_pacing_state()
        clock = FakeClock()
        t = ScriptedTransport({"https://a.invalid/1": html("x"), "https://a.invalid/2": html("y")},
                              clock)
        c = SourceClient("paced2", policy=PacingPolicy.from_settings(), transport=t,
                         sleep=clock.sleep, clock=clock.clock, rng=FixedRng(0.0))
        c.get("https://a.invalid/1")
        c.get("https://a.invalid/2")
        assert t.calls[1]["t"] - t.calls[0]["t"] == pytest.approx(5.0)
        assert c.policy.max_retries == 1

    def test_session_break_is_on_by_default(self):
        """Direct construction (bypassing make_client's test-only override
        below) gets the real, human-like default: a longer break every
        8-20 requests, not a constant per-request rate for a whole run."""
        policy = PacingPolicy()
        assert policy.session_break_min_requests == 8
        assert policy.session_break_max_requests == 20
        assert (policy.session_break_min_delay, policy.session_break_max_delay) == (30.0, 90.0)
        assert PacingPolicy.from_settings().session_break_min_requests == 8

    def test_a_long_running_session_takes_a_human_like_break(self, isolated_db):
        """Step 90 follow-up: a session shouldn't be an evenly spaced
        request rate for its whole length -- every so often it pauses
        longer, like a person setting the app down and coming back."""
        clock = FakeClock()
        urls = [f"https://session.invalid/p{i}" for i in range(7)]
        t = ScriptedTransport({u: html("x") for u in urls}, clock)
        c = make_client("session_break", t, clock, rng=FixedRng(0.0),
                        session_break_min_requests=3, session_break_max_requests=3,
                        session_break_min_delay=45.0, session_break_max_delay=45.0)
        for u in urls:
            c.get(u)
        gaps = [b["t"] - a["t"] for a, b in zip(t.calls, t.calls[1:])]
        # Ordinary gap is 0 (min_delay=max_delay=0 from make_client); the
        # break lands before the 4th and 7th requests (every 3 requests).
        assert gaps == pytest.approx([0.0, 0.0, 45.0, 0.0, 0.0, 45.0])

    def test_image_downloads_use_their_own_short_gap_and_skip_the_break(self, isolated_db):
        clock = FakeClock()
        urls = [f"https://img.invalid/p{i}" for i in range(7)]
        t = ScriptedTransport({u: html("x") for u in urls}, clock)
        c = make_client("image_pace", t, clock, rng=FixedRng(1.0), min_delay=3.0, max_delay=8.0,
                        session_break_min_requests=3, session_break_max_requests=3,
                        session_break_min_delay=45.0, session_break_max_delay=45.0)
        for u in urls:
            c.get(u, image_pace=(0.5, 1.5))
        gaps = [b["t"] - a["t"] for a, b in zip(t.calls, t.calls[1:])]
        assert gaps == pytest.approx([1.5] * 6)

    def test_image_pace_is_never_slower_than_the_persons_own_pace(self, isolated_db):
        clock = FakeClock()
        urls = [f"https://img2.invalid/p{i}" for i in range(3)]
        t = ScriptedTransport({u: html("x") for u in urls}, clock)
        c = make_client("image_pace_slow", t, clock, rng=FixedRng(1.0), min_delay=0.2, max_delay=0.4)
        for u in urls:
            c.get(u, image_pace=(0.5, 1.5))
        gaps = [b["t"] - a["t"] for a, b in zip(t.calls, t.calls[1:])]
        assert gaps == pytest.approx([0.4, 0.4])

    def test_zero_disables_the_session_break(self, isolated_db):
        clock = FakeClock()
        urls = [f"https://no_break.invalid/p{i}" for i in range(25)]
        t = ScriptedTransport({u: html("x") for u in urls}, clock)
        c = make_client("no_break", t, clock, rng=FixedRng(0.0))   # make_client's own default
        for u in urls:
            c.get(u)
        assert all(b["t"] == a["t"] for a, b in zip(t.calls, t.calls[1:]))

    def test_adapter_host_minimum_overrides_a_shorter_default(self, isolated_db):
        clock = FakeClock()
        t = ScriptedTransport({"https://slow.invalid/1": html("x"),
                               "https://slow.invalid/2": html("y")}, clock)
        c = make_client("slow", t, clock, min_delay=1.0, max_delay=1.0,
                        host_min_interval={"slow.invalid": 10.0})
        c.get("https://slow.invalid/1")
        c.get("https://slow.invalid/2")
        assert t.calls[1]["t"] - t.calls[0]["t"] == pytest.approx(10.0)

    def test_a_star_interval_is_the_floor_for_a_host_the_adapter_never_named(self, isolated_db):
        clock = FakeClock()
        t = ScriptedTransport({"https://new.invalid/1": html("x"), "https://new.invalid/2": html("y")}, clock)
        c = make_client("star", t, clock, min_delay=1.0, max_delay=1.0, host_min_interval={"*": 10.0})
        c.get("https://new.invalid/1")
        c.get("https://new.invalid/2")
        assert t.calls[1]["t"] - t.calls[0]["t"] == pytest.approx(10.0)

    def test_a_pattern_interval_covers_the_numbered_addresses_and_not_the_picture_server(self, isolated_db):
        clock = FakeClock()
        urls = ["https://site547.invalid/1", "https://site547.invalid/2", "https://img.invalid/1", "https://img.invalid/2"]
        t = ScriptedTransport({u: html("x") for u in urls}, clock)
        c = make_client("pattern", t, clock, min_delay=1.0, max_delay=1.0,
                        host_min_interval={"site[0-9][0-9][0-9].invalid": 10.0})
        for u in urls:
            c.get(u)
        gaps = [b["t"] - a["t"] for a, b in zip(t.calls, t.calls[1:])]
        assert gaps[0] == pytest.approx(10.0) and gaps[2] == pytest.approx(1.0)

    def test_two_addresses_of_one_site_share_one_gap(self, isolated_db):
        clock = FakeClock()
        t = ScriptedTransport({"https://one.invalid/1": html("x"), "https://two.invalid/2": html("y")}, clock)
        c = make_client("alias", t, clock, min_delay=1.0, max_delay=1.0,
                        host_min_interval={"one.invalid": 10.0},
                        host_aliases={"two.invalid": "one.invalid"})
        c.get("https://one.invalid/1")
        c.get("https://two.invalid/2")
        assert t.calls[1]["t"] - t.calls[0]["t"] == pytest.approx(10.0)

    def test_429_and_5xx_retry_with_exponential_backoff_up_to_the_cap(self, isolated_db):
        clock = FakeClock()
        u = "https://busy.invalid/x"
        t = ScriptedTransport({u: [html("slow down", 429), html("oops", 503), html("oops", 502),
                                   html("oops", 500)]}, clock)
        c = make_client("busy", t, clock, max_retries=3, backoff_base=2.0)
        with pytest.raises(FetchFailed):
            c.get(u)
        assert len(t.calls) == 4                     # 1 try + 3 retries, then stop
        gaps = [b["t"] - a["t"] for a, b in zip(t.calls, t.calls[1:])]
        assert gaps == pytest.approx([2.0, 4.0, 8.0])

    def test_retry_then_success(self, isolated_db):
        clock = FakeClock()
        u = "https://busy.invalid/y"
        t = ScriptedTransport({u: [html("slow down", 429), html("<p>ok</p>" * 100)]}, clock)
        c = make_client("busy2", t, clock)
        assert c.get(u).status_code == 200
        assert len(t.calls) == 2

    def test_challenge_stops_immediately_with_no_second_request(self, isolated_db):
        clock = FakeClock()
        u = "https://cf.invalid/chapter/1"
        t = ScriptedTransport({u: html("<title>Just a moment...</title>", 403,
                                       {"cf-mitigated": "challenge"})}, clock)
        c = make_client("cf", t, clock, max_retries=3)
        with pytest.raises(ChallengeDetected) as e:
            c.get(u)
        assert len(t.calls) == 1
        assert e.value.reason == FailureReason.CLOUDFLARE_CHALLENGE
        assert e.value.url == u

    def test_every_request_has_a_timeout(self, isolated_db):
        seen = []

        def transport(method, url, headers, data, timeout):
            seen.append(timeout)
            return html("<p>ok</p>")
        make_client("to", transport).get("https://t.invalid/")
        assert seen and seen[0] > 0


class TestPerHostPacing:
    """The pace clock is shared per host across every source name, so a
    search, an import and the generic client can't together hit a site
    faster than the adapter's minimum interval allows."""

    @staticmethod
    def _client(source, transport, clock, sleep=None, cancel_check=None, **policy_kw):
        # No reset here: these tests need state shared across clients.
        policy = PacingPolicy(**{"min_delay": 0.0, "max_delay": 0.0,
                                 "session_break_min_requests": 0, **policy_kw})
        return SourceClient(source, policy=policy, transport=transport,
                            sleep=sleep or clock.sleep, clock=clock.clock, rng=FixedRng(0.0),
                            cancel_check=cancel_check)

    def test_two_source_names_on_one_host_respect_the_larger_interval(self, isolated_db):
        reset_pacing_state()
        clock = FakeClock()
        urls = [f"https://shared.invalid/{i}" for i in range(4)]
        t = ScriptedTransport({u: html("x") for u in urls}, clock)
        adapter = self._client("syosetu", t, clock, min_delay=1.0, max_delay=1.0,
                               host_min_interval={"shared.invalid": 10.0})
        generic = self._client("generic", t, clock, min_delay=1.0, max_delay=1.0)
        adapter.get(urls[0])
        generic.get(urls[1])     # declares no interval, still waits the adapter's
        generic.get(urls[2])
        adapter.get(urls[3])
        gaps = [b["t"] - a["t"] for a, b in zip(t.calls, t.calls[1:])]
        assert gaps == pytest.approx([10.0, 10.0, 10.0])

    def test_user_delay_above_the_host_interval_still_applies(self, isolated_db):
        reset_pacing_state()
        clock = FakeClock()
        t = ScriptedTransport({"https://h.invalid/1": html("x"),
                               "https://h.invalid/2": html("y")}, clock)
        a = self._client("a", t, clock, host_min_interval={"h.invalid": 2.0})
        b = self._client("b", t, clock, min_delay=5.0, max_delay=5.0)
        a.get("https://h.invalid/1")
        b.get("https://h.invalid/2")
        assert t.calls[1]["t"] - t.calls[0]["t"] == pytest.approx(5.0)

    def test_a_max_concurrent_change_keeps_the_last_request_times(self, isolated_db):
        reset_pacing_state()
        clock = FakeClock()
        t = ScriptedTransport({"https://mc.invalid/1": html("x"),
                               "https://mc.invalid/2": html("y")}, clock)
        interval = {"mc.invalid": 10.0}
        self._client("mc", t, clock, max_concurrent=1,
                     host_min_interval=interval).get("https://mc.invalid/1")
        self._client("mc", t, clock, max_concurrent=2,
                     host_min_interval=interval).get("https://mc.invalid/2")
        assert t.calls[1]["t"] - t.calls[0]["t"] == pytest.approx(10.0)

    def test_different_hosts_do_not_block_each_other(self, isolated_db):
        import threading
        reset_pacing_state()
        clock = FakeClock()
        t = ScriptedTransport({"https://x.invalid/1": html("x"), "https://x.invalid/2": html("x"),
                               "https://y.invalid/1": html("y")}, clock)
        waiting, release = threading.Event(), threading.Event()

        def blocking_sleep(s):
            waiting.set()
            assert release.wait(10)
            clock.sleep(s)
        slow = self._client("slow", t, clock, sleep=blocking_sleep, max_concurrent=2,
                            host_min_interval={"x.invalid": 30.0})
        slow.get("https://x.invalid/1")
        worker = threading.Thread(target=slow.get, args=("https://x.invalid/2",))
        worker.start()
        other = None
        try:
            assert waiting.wait(10)      # holding x.invalid's turn, mid-wait
            done = threading.Event()
            other = threading.Thread(target=lambda: (
                self._client("slow", t, clock, max_concurrent=2).get("https://y.invalid/1"),
                done.set()))
            other.start()
            # Same source, so this also shows the source's other hosts
            # aren't held up by one host's wait.
            assert done.wait(10), "a wait on one host blocked a different host"
        finally:
            release.set()
            worker.join(10)
            if other is not None:
                other.join(10)
        assert t.urls() == ["https://x.invalid/1", "https://y.invalid/1",
                            "https://x.invalid/2"]

    def test_concurrent_threads_on_one_host_are_spaced(self, isolated_db):
        import threading
        from sources import http
        reset_pacing_state()
        clock = FakeClock()
        urls = [f"https://busyhost.invalid/{i}" for i in range(12)]
        t = ScriptedTransport({u: html("x") for u in urls}, clock)
        # The claim time is recorded while the host lock is still held, so
        # a thread switch between claiming and sending can't reorder it.
        hs = http._host("busyhost.invalid", 0.0)
        claims = []
        hs["lock"] = _SpyLock(on_release=lambda: claims.append(hs["last"]))
        clients = [self._client(f"src{i}", t, clock, min_delay=2.0, max_delay=2.0,
                                max_concurrent=3) for i in range(4)]
        threads = [threading.Thread(target=lambda c=c, i=i: [c.get(u) for u in urls[i::4]])
                   for i, c in enumerate(clients)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(10)
        assert len(t.calls) == 12 and len(claims) == 12
        assert all(b - a >= 2.0 - 1e-9 for a, b in zip(claims, claims[1:]))

    def test_cancel_interrupts_a_thread_queued_behind_another_hosts_wait(self, isolated_db):
        import threading
        from sources import http
        from sources.http_transport import Cancelled
        reset_pacing_state()
        clock = FakeClock()
        t = ScriptedTransport({"https://q.invalid/1": html("x"), "https://q.invalid/2": html("x"),
                               "https://q.invalid/3": html("x")}, clock)
        waiting, release, queued_up = threading.Event(), threading.Event(), threading.Event()

        def blocking_sleep(s):
            waiting.set()
            assert release.wait(10)
            clock.sleep(s)
        first = self._client("first", t, clock, sleep=blocking_sleep,
                             host_min_interval={"q.invalid": 30.0})
        first.get("https://q.invalid/1")
        hs = http._host("q.invalid", 0.0)
        queued_got = []

        def on_try(got):
            if threading.current_thread().name == "queued":
                queued_got.append(got)
                if not got:
                    queued_up.set()      # timed out: really blocked behind the holder
        hs["lock"] = _SpyLock(on_try=on_try)
        worker = threading.Thread(target=first.get, args=("https://q.invalid/2",))
        worker.start()
        try:
            assert waiting.wait(10)      # the worker holds q.invalid's turn, mid-wait
            cancel = threading.Event()
            queued = self._client("queued", t, clock, cancel_check=cancel.is_set)
            errors = []
            th = threading.Thread(name="queued", target=lambda: _capture(
                errors, queued.get, "https://q.invalid/3"))
            th.start()
            assert queued_up.wait(10)
            cancel.set()
            th.join(10)
            assert not th.is_alive()
            assert errors and isinstance(errors[0], Cancelled)
            assert queued_got and not any(queued_got)   # cancelled while still waiting
        finally:
            release.set()
            worker.join(10)
        assert "https://q.invalid/3" not in t.urls()

    @pytest.mark.parametrize("cancel_on_call", [1, 2])
    def test_cancel_after_taking_a_free_turn_lock_releases_it(self, isolated_db, cancel_on_call):
        """A cancel noticed right after a lock was taken (session break lock,
        then host lock) raises Cancelled and leaves the lock free."""
        from sources import http
        from sources.http_transport import Cancelled
        reset_pacing_state()
        clock = FakeClock()
        calls = []

        def cancel_check():
            calls.append(1)
            return len(calls) >= cancel_on_call
        client = self._client("freeturn", ScriptedTransport({}, clock), clock,
                              cancel_check=cancel_check)
        st = http._state("freeturn")
        with pytest.raises(Cancelled):
            client._wait_turn("freeturn.invalid", st)
        assert st["break_lock"].acquire(blocking=False)
        st["break_lock"].release()
        hs = http._host("freeturn.invalid", 0.0)
        assert hs["lock"].acquire(blocking=False)
        hs["lock"].release()

    def test_host_spellings_share_one_clock(self, isolated_db):
        reset_pacing_state()
        clock = FakeClock()
        urls = ["https://WWW.Spelled.invalid/1", "https://www.spelled.invalid:443/2",
                "https://www.spelled.invalid/3"]
        t = ScriptedTransport({u: html("x") for u in urls}, clock)
        c = self._client("spelled", t, clock, host_min_interval={"www.spelled.invalid": 10.0})
        for u in urls:
            c.get(u)
        gaps = [b["t"] - a["t"] for a, b in zip(t.calls, t.calls[1:])]
        assert gaps == pytest.approx([10.0, 10.0])

    def test_generic_importer_client_declares_the_owning_adapters_interval(self, isolated_db):
        from sources import generic_import
        reset_pacing_state()
        clock = FakeClock()
        urls = ["https://www.manhuagui.com/comic/1/", "https://www.manhuagui.com/comic/2/"]
        t = ScriptedTransport({u: html("x") for u in urls}, clock)
        # No adapter client has run since the reset: the interval must come
        # from the importer's own client.
        c = generic_import.http_client(url=urls[0])
        assert c.source == "manhuagui"
        c.transport, c.sleep, c.clock, c.rng = t, clock.sleep, clock.clock, FixedRng(0.0)
        for u in urls:
            c.get(u)
        assert t.calls[1]["t"] - t.calls[0]["t"] == pytest.approx(10.0)


class _SpyLock:
    """A Lock that reports each acquire attempt's result and runs a hook
    just before each release (still holding it)."""

    def __init__(self, on_try=None, on_release=None):
        import threading
        self._lock = threading.Lock()
        self.on_try, self.on_release = on_try, on_release

    def acquire(self, blocking=True, timeout=-1):
        got = self._lock.acquire(blocking, timeout)
        if self.on_try:
            self.on_try(got)
        return got

    def release(self):
        if self.on_release:
            self.on_release()
        self._lock.release()


def _capture(errors, fn, *args):
    try:
        fn(*args)
    except Exception as e:
        errors.append(e)


# ---------------------------------------------------------------------------
# get_with_mirrors: the mirror that actually worked is preferred next time
# ---------------------------------------------------------------------------

class TestMirrors:
    def test_a_later_call_tries_the_mirror_that_worked_last_time_first(self, isolated_db):
        import requests
        mirrors = ["https://a.invalid", "https://b.invalid", "https://c.invalid"]
        clock = FakeClock()
        t = ScriptedTransport({
            "https://a.invalid/x": requests.ConnectionError("down"),
            "https://b.invalid/x": html("<p>ok</p>"),
        }, clock)
        c = make_client("mir", t, clock, max_retries=0)
        c.get_with_mirrors("/x", mirrors)
        assert t.urls() == ["https://a.invalid/x", "https://b.invalid/x"]
        # A second call, even against a fresh route set, should try the
        # mirror that won last time (b) before falling back to a or c.
        t.routes["https://b.invalid/x"] = html("<p>ok again</p>")
        c.get_with_mirrors("/x", mirrors)
        assert t.urls()[-1] == "https://b.invalid/x"

    def test_an_oversized_page_is_not_fetched_again_from_every_mirror(self, isolated_db):
        from sources.http_transport import ResponseTooLarge
        clock = FakeClock()
        t = ScriptedTransport({"https://a.invalid/x": ResponseTooLarge(),
                               "https://b.invalid/x": html("<p>ok</p>")}, clock)
        c = make_client("mir3", t, clock, max_retries=0)
        with pytest.raises(ResponseTooLarge):
            c.get_with_mirrors("/x", ["https://a.invalid", "https://b.invalid"])
        assert t.urls() == ["https://a.invalid/x"]

    def test_a_preferred_mirror_no_longer_in_the_list_is_ignored(self, isolated_db):
        import requests
        clock = FakeClock()
        t = ScriptedTransport({
            "https://a.invalid/x": requests.ConnectionError("down"),
            "https://b.invalid/x": html("<p>ok</p>"),
        }, clock)
        c = make_client("mir2", t, clock, max_retries=0)
        c.get_with_mirrors("/x", ["https://a.invalid", "https://b.invalid"])
        # b won and is now preferred; call again with a mirror list that no
        # longer contains b at all -- the preference should be ignored
        # rather than crash or insert a mirror never configured for this call.
        t.routes["https://c.invalid/x"] = html("<p>ok</p>")
        c.get_with_mirrors("/x", ["https://c.invalid"])
        assert t.urls()[-1] == "https://c.invalid/x"

    def test_reset_pacing_state_forgets_the_preferred_mirror(self, isolated_db):
        import requests
        mirrors = ["https://a.invalid", "https://b.invalid"]
        clock = FakeClock()
        t = ScriptedTransport({
            "https://a.invalid/x": requests.ConnectionError("down"),
            "https://b.invalid/x": html("<p>ok</p>"),
        }, clock)
        c = make_client("mir3", t, clock, max_retries=0)
        c.get_with_mirrors("/x", mirrors)
        reset_pacing_state()
        t.routes["https://a.invalid/x"] = html("<p>ok</p>")
        c.get_with_mirrors("/x", mirrors)
        # Back to trying a first, since the preference was forgotten.
        assert t.urls()[-1] == "https://a.invalid/x"


# ---------------------------------------------------------------------------
# Health: 🔴 sources wait out their backoff
# ---------------------------------------------------------------------------

class TestHealth:
    def test_red_source_is_not_retried_faster_than_its_backoff(self, isolated_db, monkeypatch):
        now = {"t": 50_000.0}
        monkeypatch.setattr("sources.health.time.time", lambda: now["t"])
        store.set_setting("unavailable_backoff", 600.0)
        u = "https://down.invalid/"
        t = ScriptedTransport({u: html("down", 500)})
        c = make_client("down", t, max_retries=0)
        for _ in range(health.RED_AFTER):
            with pytest.raises(FetchFailed):
                c.get(u)
        assert health.light("down") == health.RED
        calls_before = len(t.calls)

        now["t"] += 599
        with pytest.raises(SourceUnavailable) as e:
            c.get(u)
        assert len(t.calls) == calls_before           # not contacted at all
        assert e.value.retry_after == pytest.approx(1.0)

        now["t"] += 2
        with pytest.raises(FetchFailed):
            c.get(u)                                   # allowed again, and still failing
        assert len(t.calls) == calls_before + 1
        # the next window is longer (doubling), not the same
        assert health.retry_after("down") == pytest.approx(1200.0)

    def test_success_turns_the_light_green(self, isolated_db):
        health.record_failure("s", "HTTP_ERROR", "x", base_backoff=10)
        assert health.light("s") == health.YELLOW
        health.record_success("s", 0.2)
        assert health.light("s") == health.GREEN


class TestFailureKinds:
    @pytest.mark.parametrize("status,reason", [
        (404, FailureReason.NOT_FOUND), (410, FailureReason.NOT_FOUND),
        (500, FailureReason.SERVER_ERROR), (502, FailureReason.SERVER_ERROR),
        (400, FailureReason.HTTP_ERROR), (418, FailureReason.HTTP_ERROR),
        (401, FailureReason.AUTHENTICATION_REQUIRED), (403, FailureReason.ACCESS_DENIED),
        (429, FailureReason.RATE_LIMIT), (451, FailureReason.GEO_RESTRICTION),
    ])
    def test_classify_separates_status_codes(self, status, reason):
        from sources import detect
        assert detect.classify(status, {}, "<p>x</p>", "https://a.invalid/", "") == [reason]

    _CHAPTER = "<p>" + "这是一章免费的正文。" * 200 + "</p>"

    def test_a_video_embed_is_not_drm(self):
        from sources import detect
        page = ('<html><body>' + self._CHAPTER + '<iframe src="https://www.youtube.com/embed/x" '
                'allow="accelerometer; autoplay; encrypted-media; gyroscope"></iframe></body></html>')
        assert detect.classify(200, {}, page, "https://a.invalid/c/1", "") == []
        player = page.replace("</body>", "<script>navigator.requestMediaKeySystemAccess("
                                         "'com.widevine.alpha', [])</script></body>")
        assert FailureReason.DRM_DETECTED in detect.classify(200, {}, player, "https://a.invalid/", "")

    def test_a_paid_chapters_menu_link_does_not_make_a_free_chapter_paid(self):
        from sources import detect
        page = ('<html><body><nav><a href="/paid">付费章节</a></nav>' + self._CHAPTER
                + '</body></html>')
        assert detect.classify(200, {}, page, "https://a.invalid/c/1", "") == []

    def test_a_purchase_prompt_still_counts_on_a_long_page_and_on_a_short_one(self):
        from sources import detect
        long_page = '<html><body>' + self._CHAPTER + '<button>购买本章</button></body></html>'
        assert FailureReason.PURCHASE_REQUIRED in detect.classify(
            200, {}, long_page, "https://a.invalid/c/9", "")
        short_page = '<html><body><p>试读</p><a href="/buy">购买本章</a></body></html>'
        assert FailureReason.PURCHASE_REQUIRED in detect.classify(
            200, {}, short_page, "https://a.invalid/c/9", "")
        # A long preview whose call to action is a link, a button's value or written by a script.
        for prompt in ('<a class="btn" href="/buy?c=9">购买本章</a>', '<input type="button" value="购买本章">',
                       '<script>btn.textContent = "Unlock this chapter"</script>'):
            page = '<html><body>' + self._CHAPTER + prompt + '</body></html>'
            assert FailureReason.PURCHASE_REQUIRED in detect.classify(
                200, {}, page, "https://a.invalid/c/9", ""), prompt
        # A paid-chapters section named in the page's own text, not a menu link, still counts.
        paid = '<html><body>' + self._CHAPTER + '<p>本章为付费章节</p></body></html>'
        assert FailureReason.PURCHASE_REQUIRED in detect.classify(200, {}, paid, "https://a.invalid/c/9", "")

    def test_challenge_on_a_503_is_still_a_challenge_not_a_server_error(self):
        from sources import detect
        got = detect.classify(503, {"cf-mitigated": "challenge"}, "", "https://a.invalid/", "")
        assert got == [FailureReason.CLOUDFLARE_CHALLENGE]

    def test_404_is_not_retried_and_does_not_count_against_health(self, isolated_db):
        u = "https://gone.invalid/ch/1"
        t = ScriptedTransport({u: html("nope", 404)})
        c = make_client("gone", t, max_retries=3)
        for _ in range(health.RED_AFTER + 1):
            with pytest.raises(FetchFailed) as e:
                c.get(u)
            assert e.value.reason == FailureReason.NOT_FOUND
        assert len(t.calls) == health.RED_AFTER + 1          # one request each, no retries
        assert health.light("gone") == health.GREEN
        assert health.get("gone")["consecutive_failures"] == 0

    def test_500_is_labelled_server_error_retried_and_counts(self, isolated_db):
        u = "https://err.invalid/"
        t = ScriptedTransport({u: html("boom", 500)})
        c = make_client("err", t, max_retries=2)
        with pytest.raises(FetchFailed) as e:
            c.get(u)
        assert e.value.reason == FailureReason.SERVER_ERROR
        assert len(t.calls) == 3
        assert health.get("err")["last_error_type"] == "SERVER_ERROR"
        assert health.get("err")["consecutive_failures"] == 1

    def test_layout_changed_counts_toward_red(self, isolated_db):
        for _ in range(health.RED_AFTER):
            health.record_failure("stale", "LAYOUT_CHANGED", "x", base_backoff=10)
        assert health.light("stale") == health.RED

    def test_categories(self):
        for error_type, cat in [("CLOUDFLARE_CHALLENGE", "blocked"), ("ACCESS_DENIED", "blocked"),
                                ("HTTP_ERROR", "site_down"), ("SERVER_ERROR", "site_down"),
                                ("NOT_FOUND", "page_missing"), ("LAYOUT_CHANGED", "layout_changed"),
                                ("TIMEOUT", "slow"), ("RATE_LIMIT", "slow"),
                                ("AUTHENTICATION_REQUIRED", "needs_sign_in"),
                                ("ConnectError", "other"), (None, None), ("", None)]:
            assert health.category(error_type) == cat


# ---------------------------------------------------------------------------
# Cache modes
# ---------------------------------------------------------------------------

class TestCache:
    URL = "https://c.invalid/page1.png"

    def _cycle(self, mode):
        c = cache_mod.RawCache(mode)
        c.put(self.URL, b"page-bytes")
        during = c.get(self.URL)
        c.release()
        return during, cache_mod.RawCache(mode).get(self.URL)

    def test_none_retains_nothing(self, isolated_db):
        assert self._cycle("none") == (None, None)

    def test_temporary_is_cleared_after_use(self, isolated_db):
        assert self._cycle("temporary") == (b"page-bytes", None)

    def test_keep_translated_clears_originals_after_use(self, isolated_db):
        assert self._cycle("keep_translated") == (b"page-bytes", None)

    @pytest.mark.parametrize("mode", ["keep_originals", "keep_both"])
    def test_keep_modes_keep(self, isolated_db, mode):
        assert self._cycle(mode) == (b"page-bytes", b"page-bytes")

    def test_release_drops_only_the_callers_own_downloads(self, isolated_db):
        a, b = cache_mod.RawCache("temporary"), cache_mod.RawCache("temporary")
        a.put("https://a.invalid/1", b"a-bytes")
        b.put("https://b.invalid/1", b"b-bytes")
        a.release()
        assert cache_mod.RawCache("temporary").get("https://a.invalid/1") is None
        assert b.get("https://b.invalid/1") == b"b-bytes"
        b.release()
        assert cache_mod.RawCache("temporary").get("https://b.invalid/1") is None

    def test_a_url_both_imports_hold_survives_until_the_last_release(self, isolated_db):
        a, b = cache_mod.RawCache("temporary"), cache_mod.RawCache("temporary")
        a.put(self.URL, b"page-bytes")
        b.put(self.URL, b"page-bytes")
        a.release()
        assert b.get(self.URL) == b"page-bytes"
        b.release()
        assert cache_mod.RawCache("temporary").get(self.URL) is None

    def test_release_sweeps_day_old_leftovers_of_a_crashed_import(self, isolated_db, monkeypatch):
        crashed = cache_mod.RawCache("temporary")
        crashed.put("https://old.invalid/1", b"old")
        del crashed   # its import died without releasing: nothing holds the row any more
        mine = cache_mod.RawCache("temporary")
        mine.put("https://new.invalid/1", b"new")
        other = cache_mod.RawCache("temporary")   # a long-running live import
        other.put("https://other.invalid/1", b"other")
        now = cache_mod.time.time()
        monkeypatch.setattr(cache_mod.time, "time", lambda: now + 2 * 86400)
        mine.release()
        with store.connect() as conn:
            keys = [r["url"] for r in conn.execute("SELECT url FROM cache_index")]
        assert keys == [store.cache_key("https://other.invalid/1")]
        assert other.get("https://other.invalid/1") == b"other"
        other.release()

    def test_same_content_stored_once(self, isolated_db):
        import os
        c = cache_mod.RawCache("keep_originals")
        c.put("https://a.invalid/1", b"same")
        c.put("https://b.invalid/1", b"same")
        files = [f for _, _, fs in os.walk(store.cache_dir()) for f in fs]
        assert len(files) == 1
        assert c.stats()["entries"] == 2

    def test_client_serves_cache_hits_without_a_request(self, isolated_db):
        u = "https://c.invalid/p.png"
        t = ScriptedTransport({u: html("<p>x</p>")})
        c = make_client("cached", t)
        c.cache = cache_mod.RawCache("keep_originals")
        c.get(u)
        r = c.get(u)
        assert r.from_cache and len(t.calls) == 1
        assert c.snapshot()["cache_hits"] == 1

    def test_unknown_mode_is_rejected(self, isolated_db):
        with pytest.raises(ValueError):
            cache_mod.RawCache("forever")


class TestCacheCeiling:
    """Roadmap 111: the keep modes' raw cache is trimmed to cache_max_mb,
    least recently used content first."""
    MB = 1024 * 1024

    @pytest.fixture(autouse=True)
    def ticking_clock(self, monkeypatch):
        now = [1000.0]

        def tick():
            now[0] += 1
            return now[0]
        monkeypatch.setattr(cache_mod.time, "time", tick)

    def _mb(self, n_bytes):
        return n_bytes / self.MB

    def _urls(self):
        # The index holds store.cache_key(url); _keys gives the same shape for a URL list.
        with store.connect() as conn:
            return sorted(r["url"] for r in conn.execute("SELECT url FROM cache_index"))

    def _keys(self, *urls):
        return sorted(store.cache_key(u) for u in urls)

    def _files(self):
        import os
        return sorted(f for _, _, fs in os.walk(store.cache_dir()) for f in fs)

    def test_oldest_used_goes_first(self, isolated_db):
        c = cache_mod.RawCache("keep_originals")
        for name in "abc":
            c.put(f"https://c.invalid/{name}", name.encode() * 100)
        assert c.enforce_ceiling(max_mb=self._mb(200)) == 1
        assert self._urls() == self._keys("https://c.invalid/b", "https://c.invalid/c")
        assert len(self._files()) == 2

    def test_a_hit_refreshes_recency(self, isolated_db):
        c = cache_mod.RawCache("keep_both")
        for name in "abc":
            c.put(f"https://c.invalid/{name}", name.encode() * 100)
        assert c.get("https://c.invalid/a") == b"a" * 100
        c.enforce_ceiling(max_mb=self._mb(200))
        assert self._urls() == self._keys("https://c.invalid/a", "https://c.invalid/c")

    def test_shared_content_counted_once_and_removed_with_all_its_urls(self, isolated_db):
        c = cache_mod.RawCache("keep_originals")
        c.put("https://a.invalid/1", b"x" * 100)
        c.put("https://b.invalid/1", b"x" * 100)
        c.put("https://c.invalid/1", b"y" * 100)
        assert c.stats() == {"entries": 3, "bytes": 200, "mode": "keep_originals"}
        assert c.enforce_ceiling(max_mb=self._mb(200)) == 0
        assert len(self._urls()) == 3
        assert c.enforce_ceiling(max_mb=self._mb(100)) == 1
        assert self._urls() == self._keys("https://c.invalid/1")
        assert c.get("https://a.invalid/1") is None

    def test_content_an_import_still_holds_is_kept(self, isolated_db):
        keep = cache_mod.RawCache("keep_originals")
        keep.put("https://a.invalid/1", b"x" * 100)
        cache_mod.RawCache("temporary").put("https://b.invalid/1", b"x" * 100)
        keep.put("https://c.invalid/1", b"y" * 100)
        assert keep.enforce_ceiling(max_mb=self._mb(1)) == 1
        assert self._urls() == self._keys("https://a.invalid/1", "https://b.invalid/1")
        assert keep.get("https://a.invalid/1") == b"x" * 100

    def test_zero_means_no_limit(self, isolated_db):
        c = cache_mod.RawCache("keep_originals")
        for name in "abc":
            c.put(f"https://c.invalid/{name}", name.encode() * 100)
        assert store.get_setting("cache_max_mb") == 0
        assert c.enforce_ceiling() == 0
        assert c.enforce_ceiling(max_mb=0) == 0
        assert len(self._urls()) == 3

    def test_setting_is_read_in_megabytes(self, isolated_db):
        c = cache_mod.RawCache("keep_originals")
        c.put("https://c.invalid/a", b"a" * (600 * 1024))
        c.put("https://c.invalid/b", b"b" * (600 * 1024))
        store.set_setting("cache_max_mb", 1)
        assert c.enforce_ceiling() == 1
        assert self._urls() == self._keys("https://c.invalid/b")

    def test_temporary_mode_is_untouched(self, isolated_db):
        c = cache_mod.RawCache("temporary")
        for name in "abc":
            c.put(f"https://c.invalid/{name}", name.encode() * 100)
        assert c.enforce_ceiling(max_mb=self._mb(1)) == 0
        assert len(self._urls()) == 3
        c.release()
        assert self._urls() == []

    def test_drama_pages_survive(self, isolated_db):
        import os

        import db
        page = os.path.join(db.DRAMAS_DIR, "1", "pages", "0001.png")
        os.makedirs(os.path.dirname(page), exist_ok=True)
        with open(page, "wb") as f:
            f.write(b"p" * 500)
        c = cache_mod.RawCache("keep_originals")
        c.put("https://c.invalid/a", b"a" * 100)
        c.enforce_ceiling(max_mb=self._mb(1))
        assert self._urls() == [] and os.path.exists(page)

    def test_stale_unindexed_files_are_dropped(self, isolated_db, monkeypatch):
        """Crashed put() leftovers (.part) and files an earlier trim couldn't
        remove, once a day old; indexed and fresh files stay."""
        import os
        now = 10 * 86400.0
        monkeypatch.setattr(cache_mod.time, "time", lambda: now)
        c = cache_mod.RawCache("keep_originals")
        c.put("https://c.invalid/a", b"a" * 100)
        root = store.cache_dir()
        os.makedirs(os.path.join(root, "ab"), exist_ok=True)
        old_part = os.path.join(root, "ab", "old.part")
        fresh_part = os.path.join(root, "ab", "fresh.part")
        old_orphan = os.path.join(root, "ab", "ab" + "0" * 62)
        fresh_orphan = os.path.join(root, "ab", "ab" + "1" * 62)
        for p, mtime in ((old_part, now - 86400 - 60), (fresh_part, now - 60),
                         (old_orphan, now - 86400 - 60), (fresh_orphan, now - 60)):
            with open(p, "wb") as f:
                f.write(b"half")
            os.utime(p, (mtime, mtime))
        indexed = c._path(__import__("hashlib").sha256(b"a" * 100).hexdigest())
        os.utime(indexed, (now - 5 * 86400, now - 5 * 86400))
        c.enforce_ceiling()
        assert not os.path.exists(old_part) and not os.path.exists(old_orphan)
        assert os.path.exists(fresh_part) and os.path.exists(fresh_orphan)
        assert os.path.exists(indexed)

    def test_a_file_that_cannot_be_removed_does_not_stop_the_trim(self, isolated_db,
                                                                   monkeypatch):
        c = cache_mod.RawCache("keep_originals")
        for name in "abc":
            c.put(f"https://c.invalid/{name}", name.encode() * 100)
        real_remove = cache_mod.os.remove
        a_path = c._path(__import__("hashlib").sha256(b"a" * 100).hexdigest())

        def remove(path):
            if path == a_path:
                raise PermissionError("in use")
            real_remove(path)
        monkeypatch.setattr(cache_mod.os, "remove", remove)
        assert c.enforce_ceiling(max_mb=self._mb(100)) == 1
        assert self._urls() == self._keys("https://c.invalid/c")

    def test_temporary_bytes_do_not_count_against_the_ceiling(self, isolated_db):
        keep = cache_mod.RawCache("keep_originals")
        keep.put("https://a.invalid/1", b"a" * 100)
        cache_mod.RawCache("temporary").put("https://b.invalid/1", b"t" * 1000)
        assert keep.enforce_ceiling(max_mb=self._mb(100)) == 0
        assert len(self._urls()) == 2

    def test_a_file_removed_under_a_hit_is_a_miss(self, isolated_db):
        import os
        c = cache_mod.RawCache("keep_originals")
        c.put("https://c.invalid/a", b"a" * 100)
        with store.connect() as conn:
            sha = conn.execute("SELECT sha256 FROM cache_index").fetchone()["sha256"]
        os.remove(c._path(sha))
        assert c.get("https://c.invalid/a") is None and self._urls() == []

    def test_lowering_the_setting_trims_now(self, isolated_db, monkeypatch):
        from services import sources_registry_service as svc
        monkeypatch.setattr(svc.src_http, "reset_pacing_state", lambda **kw: None)
        c = cache_mod.RawCache("keep_originals")
        c.put("https://c.invalid/a", b"a" * (600 * 1024))
        c.put("https://c.invalid/b", b"b" * (600 * 1024))
        out = svc.update_settings({"cache_max_mb": 1})
        assert out["cache_max_mb"] == 1
        assert self._urls() == self._keys("https://c.invalid/b")


# ---------------------------------------------------------------------------
# The access ladder and diagnostics
# ---------------------------------------------------------------------------

def _tier(ok, reasons=(), html_text="", log=None, name=None, **kw):
    def run(url):
        if log is not None:
            log.append(name)
        return ladder.TierOutcome(ok, html=html_text, reasons=list(reasons), **kw)
    return run


class TestLadder:

    @pytest.fixture(autouse=True)
    def _public_dns(self, monkeypatch):
        # B-28: an unresolvable start URL drops the browser tiers; these
        # fake `.invalid` hosts stand for public sites, so resolve them.
        monkeypatch.setattr("lib.url_guard.resolve_public", lambda url: "93.184.216.34")

    def test_tries_each_level_in_order_and_stops_at_first_success(self, isolated_db):
        log = []
        tiers = {
            AccessTier.OFFICIAL_API: _tier(True, log=log, name="api"),
            AccessTier.AUTHENTICATED_BROWSER: _tier(True, log=log, name="auth"),
            AccessTier.RENDERED_BROWSER: _tier(True, html_text="<p>ok</p>", log=log, name="render"),
            AccessTier.STATIC_HTTP: _tier(False, [FailureReason.ACCESS_DENIED], log=log,
                                          name="static"),
        }
        r = ladder.run_ladder("https://x.invalid/", tiers)
        assert log == ["static", "render"]
        assert r.tier == AccessTier.RENDERED_BROWSER.value
        assert r.technical_status == TechnicalStatus.BROWSER_ACCESSIBLE.value

    def test_static_failure_automatically_tries_the_browser(self, isolated_db):
        u = "https://blocked.invalid/ch1"
        t = ScriptedTransport({u: html("forbidden", 403)})
        client = make_client("blocked", t, max_retries=0)
        rendered = []

        def fake_render(url):
            rendered.append(url)
            return "<html><body>" + "<p>real text</p>" * 80 + "</body></html>", "real text"
        r = ladder.run_ladder(u, {
            AccessTier.STATIC_HTTP: ladder.static_tier(client),
            AccessTier.RENDERED_BROWSER: ladder.rendered_tier(client, fake_render)})
        assert rendered == [u]
        lines = r.summary_lines()
        assert lines[0].startswith("Static HTTP: FAILED -- ACCESS_DENIED -- HTTP 403")
        assert lines[1].startswith("Browser: SUCCESS")

    def test_a_rate_limit_is_not_handed_to_the_browser(self, isolated_db):
        u = "https://busy.invalid/x"
        client = make_client("busy", ScriptedTransport({u: html("slow down", 429)}),
                             max_retries=0)
        rendered = []
        r = ladder.run_ladder(u, {
            AccessTier.STATIC_HTTP: ladder.static_tier(client),
            AccessTier.RENDERED_BROWSER: ladder.rendered_tier(
                client, lambda url: rendered.append(url) or ("<p>x</p>" * 80, "x"))})
        assert rendered == [] and not r.ok
        assert r.reasons == [FailureReason.RATE_LIMIT]

    def test_challenge_hands_off_and_never_runs_an_automated_browser(self, isolated_db):
        u = "https://cf.invalid/x"
        t = ScriptedTransport({u: html("<title>Just a moment...</title>", 403,
                                       {"cf-mitigated": "challenge"})})
        client = make_client("cf2", t)
        rendered = []
        r = ladder.run_ladder(u, {
            AccessTier.STATIC_HTTP: ladder.static_tier(client),
            AccessTier.RENDERED_BROWSER: ladder.rendered_tier(
                client, lambda url: rendered.append(url) or ("", ""))})
        assert r.handoff == {"tier": "STATIC_HTTP", "reason": "CLOUDFLARE_CHALLENGE", "url": u}
        assert rendered == [] and len(t.calls) == 1
        assert r.capability_status == CapabilityStatus.MANUAL_VERIFICATION_REQUIRED.value

    def test_user_assisted_page_resumes_after_a_handoff(self, isolated_db):
        page = "<html><body>" + "<p>chapter text</p>" * 60 + "</body></html>"
        r = ladder.run_ladder("https://cf.invalid/x",
                              {AccessTier.USER_ASSISTED_BROWSER: ladder.user_assisted_tier(page)})
        assert r.ok and r.tier == AccessTier.USER_ASSISTED_BROWSER.value
        still_challenge = ladder.run_ladder(
            "https://cf.invalid/x", {AccessTier.USER_ASSISTED_BROWSER: ladder.user_assisted_tier(
                '<html><div class="cf-turnstile"></div></html>')})
        assert not still_challenge.ok

    def test_metadata_only_official_api_is_a_partial_result(self, isolated_db):
        r = ladder.run_ladder("https://ncode.invalid/n1", {
            AccessTier.STATIC_HTTP: _tier(False, [FailureReason.JAVASCRIPT_REQUIRED,
                                                  FailureReason.EMPTY_SPA_SHELL]),
            AccessTier.RENDERED_BROWSER: _tier(False, [FailureReason.NOT_INSTALLED]),
            AccessTier.OFFICIAL_API: _tier(True, partial=True,
                                           content_access=ContentAccess.METADATA.value,
                                           detail="metadata only; no chapter text"),
        })
        assert r.ok and r.partial
        assert r.tier == AccessTier.OFFICIAL_API.value
        assert r.technical_status == TechnicalStatus.PARTIALLY_SUPPORTED.value
        assert r.capability_status == CapabilityStatus.PARTIALLY_SUPPORTED.value
        assert r.content_access == ContentAccess.METADATA.value

    def test_diagnostics_name_the_tier_and_reason(self, isolated_db):
        u = "https://two.invalid/c"
        t = ScriptedTransport({u: html("nope", 403)})
        client = make_client("two", t, max_retries=0)
        challenge_page = ('<html><head><title>Just a moment...</title></head>'
                          '<body><div class="cf-turnstile"></div></body></html>')
        r = ladder.run_ladder(u, {
            AccessTier.STATIC_HTTP: ladder.static_tier(client),
            AccessTier.RENDERED_BROWSER: ladder.rendered_tier(
                client, lambda url: (challenge_page, ""))}, source="two")
        assert r.handoff["tier"] == "RENDERED_BROWSER"
        assert r.summary_lines()[-1] == \
            "Stopped: BOT_CHALLENGE detected at Browser -- handed to you."
        logged = store.recent_attempts("two")[0]
        assert "BOT_CHALLENGE" in logged["reasons"] and "blocked" not in " ".join(logged["lines"])

    def test_authenticated_tier_names_a_still_signed_out_session(self, isolated_db):
        """Step 23k's tier: a saved profile that still sees a login form
        fails with that exact reason -- nothing is extracted from it."""
        login = ('<html><body><form><p>Please log in</p><input type="password"></form>'
                 '</body></html>')
        seen = []
        r = ladder.run_ladder("https://x.invalid/", {
            AccessTier.AUTHENTICATED_BROWSER: ladder.authenticated_tier(
                "/profiles/x", fetch_with_profile=lambda u, d: (seen.append(d), (login, ""))[1])})
        assert seen == ["/profiles/x"]
        assert r.attempts[-1].reason == "AUTHENTICATION_REQUIRED" and not r.ok


class TestRealCaseMatrix:

    @pytest.fixture(autouse=True)
    def _public_dns(self, monkeypatch):
        # B-28: an unresolvable start URL drops the browser tiers; these
        # fake `.invalid` hosts stand for public sites, so resolve them.
        monkeypatch.setattr("lib.url_guard.resolve_public", lambda url: "93.184.216.34")

    """Shapes of the real cases the roadmap's vetting actually hit."""

    def _static_only(self, source, routes, url, max_retries=0):
        client = make_client(source, ScriptedTransport(routes), max_retries=max_retries)
        return ladder.run_ladder(url, {AccessTier.STATIC_HTTP: ladder.static_tier(client)})

    def test_baozimh_shaped_gatekeeper_is_blocked_here_not_disqualified(self, isolated_db):
        urls = ["https://www.baozimh.invalid/", "https://www.baozimh.invalid/comic/x"]
        results = [self._static_only("baozimh", {u: html("403 Forbidden", 403)}, u) for u in urls]
        for r in results:
            assert r.technical_status == TechnicalStatus.BLOCKED_IN_CURRENT_ENVIRONMENT.value
            assert r.technical_status != TechnicalStatus.DISQUALIFIED.value
            assert r.reasons == [FailureReason.ACCESS_DENIED]

    def test_aes_encrypted_js_page_routes_to_browser_and_is_never_decoded(self, isolated_db):
        u = "https://reader.invalid/chapter/1"
        page = ('<html><head><script src="/js/crypto-js.min.js"></script>'
                '<script src="/js/vue.min.js"></script></head><body><div id="app">'
                '<img v-for="p in pages" :src="p"></div>'
                '<script>var d=CryptoJS.AES.decrypt(enc,key);</script></body></html>')
        client = make_client("fanjiao", ScriptedTransport({u: html(page)}))
        rendered = []

        def fake_render(url):
            rendered.append(url)
            return "<html><body>" + '<img src="/p1.jpg">' * 3 + "<p>x</p>" * 200 + "</body></html>", ""
        r = ladder.run_ladder(u, {AccessTier.STATIC_HTTP: ladder.static_tier(client),
                                  AccessTier.RENDERED_BROWSER: ladder.rendered_tier(client, fake_render)})
        assert r.reasons[:2] == [FailureReason.ENCRYPTED_RESOURCE, FailureReason.JAVASCRIPT_REQUIRED]
        assert rendered == [u]                       # routed to a real browser...
        assert r.tier == AccessTier.RENDERED_BROWSER.value
        import sources.detect as d                   # ...and nothing here knows how to decrypt
        assert not any(hasattr(d, n) for n in ("decrypt", "aes_decrypt"))

    def test_bilibili_manga_shaped_empty_shell(self, isolated_db):
        u = "https://manga.bilibili.invalid/mc1/1"
        page = ('<html><head>' + '<script src="/a.js"></script>' * 10 + '</head><body>'
                '<div id="app"></div><noscript>We\'re sorry but this site doesn\'t work properly '
                'without JavaScript enabled. Please enable JavaScript to continue.</noscript>'
                + " " * 3000 + '</body></html>')
        r = self._static_only("bilibili_manga", {u: html(page)}, u)
        assert FailureReason.EMPTY_SPA_SHELL in r.reasons
        assert FailureReason.JAVASCRIPT_REQUIRED in r.reasons
        line = r.summary_lines()[0]
        assert "needs JavaScript" in line and "browser tier has not been tested" in line

    def test_newtoki_shaped_geo_restriction(self, isolated_db):
        u = "https://newtoki.invalid/webtoon/1"
        page = "<html><body><h1>해외 IP 차단</h1><p>해외에서는 접속하실 수 없습니다.</p></body></html>"
        r = self._static_only("newtoki", {u: html(page, 403)}, u)
        assert r.reasons[0] == FailureReason.GEO_RESTRICTION
        assert r.technical_status == TechnicalStatus.BLOCKED_IN_CURRENT_ENVIRONMENT.value


class TestCapabilitiesAndTestNow:
    def test_test_now_runs_only_the_chosen_tier(self, isolated_db):
        calls = []
        tiers = {
            AccessTier.STATIC_HTTP: _tier(False, [FailureReason.ACCESS_DENIED], log=calls,
                                          name="static"),
            AccessTier.RENDERED_BROWSER: _tier(True, html_text="<p>x</p>", log=calls,
                                               name="render"),
        }
        caps = ladder.test_tier("src", AccessTier.RENDERED_BROWSER, "https://x.invalid/",
                                tiers[AccessTier.RENDERED_BROWSER])
        assert calls == ["render"]
        assert caps.tiers["RENDERED_BROWSER"].tested and caps.tiers["RENDERED_BROWSER"].ok
        for other in ("STATIC_HTTP", "AUTHENTICATED_BROWSER", "USER_ASSISTED_BROWSER",
                      "OFFICIAL_API"):
            assert not caps.tiers[other].tested

        caps = ladder.test_tier("src", AccessTier.STATIC_HTTP, "https://x.invalid/",
                                tiers[AccessTier.STATIC_HTTP])
        assert calls == ["render", "static"]
        assert caps.tiers["STATIC_HTTP"].reason == "ACCESS_DENIED"
        assert caps.tiers["RENDERED_BROWSER"].ok        # earlier result untouched

    def test_test_now_recomputes_technical_status_on_success(self, isolated_db):
        # Step 86: a successful "Test Now" used to leave technical_status
        # exactly as it was -- "STATIC_HTTP OK but aggregate status still
        # UNRESOLVED".
        caps = ladder.test_tier("src86a", AccessTier.STATIC_HTTP, "https://x.invalid/",
                                _tier(True, html_text="<p>ok</p>"))
        assert caps.technical_status == TechnicalStatus.SUPPORTED.value
        assert caps.status == CapabilityStatus.VERIFIED.value

    def test_test_now_does_not_downgrade_status_on_a_failing_tier(self, isolated_db):
        # A single failing tier must never overwrite/downgrade whatever
        # a fuller, earlier ladder run already established.
        caps = ladder.test_tier("src86b", AccessTier.STATIC_HTTP, "https://x.invalid/",
                                _tier(True, html_text="<p>ok</p>"))
        assert caps.technical_status == TechnicalStatus.SUPPORTED.value
        caps = ladder.test_tier("src86b", AccessTier.AUTHENTICATED_BROWSER, "https://x.invalid/",
                                _tier(False, [FailureReason.AUTHENTICATION_REQUIRED]),
                                default=caps)
        assert caps.technical_status == TechnicalStatus.SUPPORTED.value

    def test_test_now_overwrites_an_untested_preset_access_method(self, isolated_db):
        # Step 86: several adapters preset a non-None access_method as
        # part of their built-in default (a declared expectation, never
        # itself tested) -- a real confirmed result must still be able
        # to overwrite that guess, not be permanently blocked by it.
        default = SourceCapabilities(platform="x", access_method=AccessTier.RENDERED_BROWSER.value)
        caps = ladder.test_tier("src86c", AccessTier.STATIC_HTTP, "https://x.invalid/",
                                _tier(True, html_text="<p>ok</p>"), default=default)
        assert caps.access_method == AccessTier.STATIC_HTTP.value

    def test_test_now_prefers_a_stronger_confirmed_tier_over_a_weaker_confirmed_one(self, isolated_db):
        caps = ladder.test_tier("src86d", AccessTier.RENDERED_BROWSER, "https://x.invalid/",
                                _tier(True, html_text="<p>ok</p>"))
        assert caps.access_method == AccessTier.RENDERED_BROWSER.value
        caps = ladder.test_tier("src86d", AccessTier.STATIC_HTTP, "https://x.invalid/",
                                _tier(True, html_text="<p>ok</p>"), default=caps)
        assert caps.access_method == AccessTier.STATIC_HTTP.value

    def test_test_now_keeps_a_stronger_confirmed_tier_over_a_later_weaker_one(self, isolated_db):
        caps = ladder.test_tier("src86e", AccessTier.STATIC_HTTP, "https://x.invalid/",
                                _tier(True, html_text="<p>ok</p>"))
        assert caps.access_method == AccessTier.STATIC_HTTP.value
        caps = ladder.test_tier("src86e", AccessTier.RENDERED_BROWSER, "https://x.invalid/",
                                _tier(True, html_text="<p>ok</p>"), default=caps)
        assert caps.access_method == AccessTier.STATIC_HTTP.value        # unchanged

    def test_technical_and_terms_stay_separate(self, isolated_db):
        from sources.models import SourceCapabilities
        caps = SourceCapabilities(platform="x", technical={"browser_accessible": True},
                                  terms={"read": "ToS §4", "tos_prohibited": False})
        ladder.apply_terms(caps)
        assert caps.technical_status != TechnicalStatus.DISQUALIFIED.value
        caps.terms["tos_prohibited"] = True
        ladder.apply_terms(caps)
        assert caps.technical_status == TechnicalStatus.DISQUALIFIED.value
        assert caps.technical == {"browser_accessible": True}
        roundtrip = SourceCapabilities.from_dict(caps.to_dict())
        assert roundtrip.terms == caps.terms and roundtrip.tiers.keys() == caps.tiers.keys()

    @pytest.mark.skip(reason="ToS/robots enforcement intentionally deactivated 2026-09-27 per explicit user decision -- see sources/ladder.py:check_terms")
    def test_stale_stored_record_cant_clear_a_corrected_built_in_prohibition(self, isolated_db):
        """Step 25q gap 1: an earlier import saved a stored record saying
        the source was fine. The adapter's own built-in default has since
        been corrected to tos_prohibited=True -- the stale stored `False`
        must not keep overriding it."""
        stored = SourceCapabilities(platform="src", terms={"tos_prohibited": False})
        ladder.save_capabilities("src", stored)
        default = SourceCapabilities(platform="src", terms={"tos_prohibited": True})
        with pytest.raises(TermsProhibited):
            ladder.check_terms("src", default)

    @pytest.mark.skip(reason="ToS/robots enforcement intentionally deactivated 2026-09-27 per explicit user decision -- see sources/ladder.py:check_terms")
    def test_stored_prohibition_survives_even_if_default_lacks_it(self, isolated_db):
        """The reverse must still hold: a stored record that itself
        recorded a prohibition isn't cleared just because the caller's
        `default` (e.g. a generic-import fallback) doesn't carry one."""
        stored = SourceCapabilities(platform="src", terms={"tos_prohibited": True})
        ladder.save_capabilities("src", stored)
        with pytest.raises(TermsProhibited):
            ladder.check_terms("src", None)


class TestStaticChecks:
    def test_every_http_call_in_sources_passes_a_timeout(self):
        """Same rule as tests/test_static_analysis.py's timeout checks,
        extended to the sources package: any .get/.post/.request call on
        requests or a session must carry timeout=."""
        import ast
        import os
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sources")
        problems = []
        for dirpath, _, files in os.walk(root):
            for f in files:
                if not f.endswith(".py"):
                    continue
                path = os.path.join(dirpath, f)
                tree = ast.parse(open(path, encoding="utf-8").read(), path)
                for node in ast.walk(tree):
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                            and node.func.attr in ("get", "post", "request")
                            and isinstance(node.func.value, ast.Name)
                            and node.func.value.id in ("requests", "session")
                            and not any(kw.arg == "timeout" for kw in node.keywords)):
                        problems.append(f"{f}:{node.lineno}")
        assert problems == []


def _cookie_jar(**by_domain):
    """A real `requests.cookies.RequestsCookieJar`, not a plain dict standing
    in for one -- `by_domain` is {domain: {name: value}}. Used so these
    tests exercise the real library's own conflict/merge behavior instead
    of a fake that can't reproduce it."""
    from requests.cookies import RequestsCookieJar
    jar = RequestsCookieJar()
    for domain, cookies in by_domain.items():
        for name, value in cookies.items():
            jar.set(name, value, domain=domain, path="/")
    return jar


class TestRequestsTransport:
    """Step 25v bug 2, corrected after a real review round-trip: `requests`'
    own `Response.cookies` only carries the *final* hop's Set-Cookie
    headers -- a cookie set on an intermediate redirect hop is folded into
    the session's cookiejar but never copied onto the final response
    object. The first fix attempted here read from the shared thread-local
    session's own accumulated jar (`dict(session.cookies)`) instead of the
    per-call response chain -- that session is reused for every request any
    adapter makes on this thread for the app's whole runtime, so flattening
    it with `dict()` throws a real `requests.cookies.CookieConflictError`
    the moment two different hosts have ever set a same-named cookie (mangaz
    itself uses two hosts, `www.mangaz.com`/`vw.mangaz.com`, on one shared
    session). The real fix merges only this one call's own response chain
    (`r.history` + `r.cookies`), never the shared session jar. Tested here
    directly against a fake `requests.Session`/`Response` using **real**
    `RequestsCookieJar` objects (not plain dicts) for `.cookies`, so the
    real conflict/merge semantics are actually exercised, not stood in for."""

    @pytest.fixture(autouse=True)
    def _public_dns(self, monkeypatch):
        # B-25: the transport now validates each hop's host by resolving it;
        # the fake `.invalid` hosts don't resolve, so map them to a public IP.
        # The fake session below still hands back a response with `history`,
        # which the transport keeps merging (the cookie behaviour under test).
        monkeypatch.setattr("lib.url_guard.resolve_public", lambda url: "93.184.216.34")

    class _FakeResp:
        def __init__(self, status_code=200, headers=None, content=b"", url="",
                     cookies=None, history=None):
            self.status_code = status_code
            self.headers = headers or {}
            self.content = content
            self.url = url
            self.cookies = cookies if cookies is not None else _cookie_jar()
            self.history = history or []
            self.raw = self._Raw(content)   # the transport streams (MED-1)

        class _Raw:
            def __init__(self, data):
                self.data = data

            def read1(self, n, decode_content=True):
                out, self.data = self.data[:n], self.data[n:]
                return out

        def close(self):
            pass

    class _FakeSession:
        def __init__(self, response, cookies=None):
            self._response = response
            # The shared session-wide jar `_thread_session()` would really
            # return -- deliberately seeded with a cross-host conflict so a
            # fix that reads from here (instead of the per-call response
            # chain) would blow up exactly like the real regression did.
            self.cookies = cookies if cookies is not None else _cookie_jar()

        def request(self, method, url, headers=None, data=None, timeout=None,
                    allow_redirects=True, proxies=None, stream=False):
            self.last_proxies = proxies
            return self._response

    def test_merges_cookies_from_a_redirect_hop_into_the_final_response(self, monkeypatch):
        hop = self._FakeResp(302, {"location": "/final"}, b"", "https://x.invalid/start",
                             cookies=_cookie_jar(**{"x.invalid": {"virgo!__ticket": "tick-1"}}))
        final = self._FakeResp(200, {}, b"ok", "https://x.invalid/final", history=[hop])
        monkeypatch.setattr("sources.http_transport._thread_session", lambda: self._FakeSession(final))
        resp = _requests_transport("GET", "https://x.invalid/start", {}, None, 20)
        assert dict(resp.cookies) == {"virgo!__ticket": "tick-1"}

    def test_final_response_own_cookie_overrides_a_same_named_earlier_one(self, monkeypatch):
        hop = self._FakeResp(302, {}, b"", "https://x.invalid/start",
                             cookies=_cookie_jar(**{"x.invalid": {"session": "old"}}))
        final = self._FakeResp(200, {}, b"ok", "https://x.invalid/final",
                               cookies=_cookie_jar(**{"x.invalid": {"session": "new"}}),
                               history=[hop])
        monkeypatch.setattr("sources.http_transport._thread_session", lambda: self._FakeSession(final))
        resp = _requests_transport("GET", "https://x.invalid/start", {}, None, 20)
        assert dict(resp.cookies) == {"session": "new"}

    def test_no_redirect_still_returns_the_final_responses_own_cookies(self, monkeypatch):
        final = self._FakeResp(200, {}, b"ok", "https://x.invalid/final",
                               cookies=_cookie_jar(**{"x.invalid": {"a": "b"}}))
        monkeypatch.setattr("sources.http_transport._thread_session", lambda: self._FakeSession(final))
        resp = _requests_transport("GET", "https://x.invalid/final", {}, None, 20)
        assert dict(resp.cookies) == {"a": "b"}

    def test_no_cookie_conflict_error_across_a_cross_host_redirect(self, monkeypatch):
        """The exact shape of mangaz.com's own ticket flow: a redirect hop
        on one host sets a cookie with the same name a *different* host has
        already set on the shared session (e.g. `www.mangaz.com` and
        `vw.mangaz.com` both setting a `session` cookie). Reading from the
        shared session jar would raise CookieConflictError here; reading
        from just this call's own response chain must not."""
        hop = self._FakeResp(302, {}, b"", "https://vw.invalid/ticket",
                             cookies=_cookie_jar(**{"vw.invalid": {"session": "vw-value"}}))
        final = self._FakeResp(200, {}, b"ok", "https://vw.invalid/final", history=[hop])
        # The shared session has already accumulated a same-named cookie
        # from a wholly unrelated earlier request to a different host.
        shared_session_cookies = _cookie_jar(**{"www.invalid": {"session": "www-value"}})
        shared_session_cookies.update(hop.cookies)
        with pytest.raises(CookieConflictError) as exc_info:
            dict(shared_session_cookies)   # proves the rejected approach really does blow up
        assert "CookieConflictError" in type(exc_info.value).__name__

        monkeypatch.setattr("sources.http_transport._thread_session",
                            lambda: self._FakeSession(final, cookies=shared_session_cookies))
        resp = _requests_transport("GET", "https://vw.invalid/ticket", {}, None, 20)
        assert dict(resp.cookies) == {"session": "vw-value"}

    def test_survives_an_empty_value_cookie(self, monkeypatch):
        """A real, live regression: kuaikan's own site sets a real cookie
        (`referer_name`) with an empty string value on every visit.
        `dict.update(jar)` (the merge shape this class replaced) calls the
        jar's own `__getitem__` per key, and some `requests` versions'
        `RequestsCookieJar._find_no_duplicates` treat a falsy cookie value
        as "not found" and raise `KeyError` instead of returning it (a real
        bug hit with `requests` 2.33.1; not reproducible with every
        installed version, so not asserted here -- only this fix's actual
        behavior is). Iterating each jar's own Cookie objects directly
        (this fix) never goes through that lookup path regardless."""
        final = self._FakeResp(200, {}, b"ok", "https://kuaikan.invalid/page",
                               cookies=_cookie_jar(**{"kuaikan.invalid": {"referer_name": ""}}))
        monkeypatch.setattr("sources.http_transport._thread_session", lambda: self._FakeSession(final))
        resp = _requests_transport("GET", "https://kuaikan.invalid/page", {}, None, 20)
        assert dict(resp.cookies) == {"referer_name": ""}

    def test_no_proxy_by_default(self, monkeypatch, isolated_db):
        # Step 98: confirmed zero proxy support anywhere in the codebase
        # before this -- the default setting must keep every existing
        # direct-connection adapter unchanged.
        final = self._FakeResp(200, {}, b"ok", "https://x.invalid/")
        fake = self._FakeSession(final)
        monkeypatch.setattr("sources.http_transport._thread_session", lambda: fake)
        _requests_transport("GET", "https://x.invalid/", {}, None, 20)
        assert fake.last_proxies is None

    def test_configured_proxy_is_applied_to_both_schemes(self, monkeypatch, isolated_db):
        store.set_setting("http_proxy_url", "http://127.0.0.1:8080")
        final = self._FakeResp(200, {}, b"ok", "https://x.invalid/")
        fake = self._FakeSession(final)
        monkeypatch.setattr("sources.http_transport._thread_session", lambda: fake)
        _requests_transport("GET", "https://x.invalid/", {}, None, 20)
        assert fake.last_proxies == {"http": "http://127.0.0.1:8080",
                                     "https": "http://127.0.0.1:8080"}

    def test_the_proxy_signin_comes_from_the_keys_file_for_the_request_only(self, monkeypatch, tmp_path, isolated_db):
        import env_reader
        for name in ("BAIHE_SOURCES_PROXY_USER", "BAIHE_SOURCES_PROXY_PASSWORD"):
            monkeypatch.delenv(name, raising=False)
        env = tmp_path / ".env"
        env.write_text("BAIHE_SOURCES_PROXY_USER=alex\nBAIHE_SOURCES_PROXY_PASSWORD=hunter2\n")
        monkeypatch.setattr(env_reader, "default_env_path", lambda: str(env))
        store.set_setting("http_proxy_url", "https://proxy.example:3128")
        final = self._FakeResp(200, {}, b"ok", "https://x.invalid/")
        fake = self._FakeSession(final)
        monkeypatch.setattr("sources.http_transport._thread_session", lambda: fake)
        _requests_transport("GET", "https://x.invalid/", {}, None, 20)
        assert fake.last_proxies == {"http": "https://alex:hunter2@proxy.example:3128",
                                     "https": "https://alex:hunter2@proxy.example:3128"}
        assert store.get_setting("http_proxy_url") == "https://proxy.example:3128"
        # A user name alone still gets its colon (requests sends nothing for "alex@"),
        # a hand-written value is escaped so it can neither move the host nor leak
        # through a "not a valid host" error, and a setting an older version stored
        # whole is used as it is.
        env.write_text("BAIHE_SOURCES_PROXY_USER=alex\n")
        _requests_transport("GET", "https://x.invalid/", {}, None, 20)
        assert fake.last_proxies["https"] == "https://alex:@proxy.example:3128"
        env.write_text("BAIHE_SOURCES_PROXY_USER=alex\nBAIHE_SOURCES_PROXY_PASSWORD=pa/ss@evil:9?x#y\n")
        _requests_transport("GET", "https://x.invalid/", {}, None, 20)
        assert fake.last_proxies["https"] == "https://alex:pa%2Fss%40evil%3A9%3Fx%23y@proxy.example:3128"
        from requests.utils import get_auth_from_url
        assert get_auth_from_url(fake.last_proxies["https"]) == ("alex", "pa/ss@evil:9?x#y")
        store.set_setting("http_proxy_url", "http://old:pw@127.0.0.1:8080")
        _requests_transport("GET", "https://x.invalid/", {}, None, 20)
        assert fake.last_proxies["https"] == "http://old:pw@127.0.0.1:8080"


def test_client_keeps_the_last_successful_html_get(isolated_db):
    reset_pacing_state()
    clock = FakeClock()
    t = ScriptedTransport({"https://lp.invalid/a": html("<p>page a</p>"),
                           "https://lp.invalid/gone": html("nope", status=404)}, clock)
    c = SourceClient("lp", policy=PacingPolicy(min_delay=0.0, max_delay=0.0,
                                               session_break_min_requests=0, max_retries=0),
                     transport=t, sleep=clock.sleep, clock=clock.clock, rng=FixedRng(0.0))
    assert c.last_page is None
    c.get("https://lp.invalid/a")
    assert c.last_page == ("https://lp.invalid/a", "<p>page a</p>")
    with pytest.raises(FetchFailed):
        c.get("https://lp.invalid/gone")
    assert c.last_page[0] == "https://lp.invalid/a"


# ---------------------------------------------------------------------------
# LayoutChanged: every adapter's message and reason stay as users see them
# ---------------------------------------------------------------------------

_LAYOUT_CHANGED_MESSAGES = {
    "52shuku": "52shuku's page layout has changed",
    "baozimh": "baozimh's page layout has changed",
    "fanjiao": "Fanjiao's share page has changed",
    "fanjiao_comic": "Fanjiao's comic page layout has changed",
    "guazimanhua": "guazimanhua's page layout has changed",
    "kuaikan": "Kuaikan's page layout has changed",
    "lightnovel_fun": "轻之国度's page layout has changed",
    "mangak": "MangaK's page layout has changed",
    "mangaball": "MangaBall's API response has changed",
    "manhuagui": "manhuagui's page layout has changed",
    "mh03": "mh03's page layout has changed",
    "miaoqumh": "miaoqumh's page layout has changed",
    "newxtoon": "NewXToon's page layout has changed",
    "missevan": "MissEvan's API response has changed",
    "nihonkuni": "NihonKuni's page layout has changed",
    "piaotian": "Piaotian's page layout has changed",
    "rawkuma": "Rawkuma's page layout has changed",
    "syosetu": "Syosetu's page layout has changed",
    "twmanga": "twmanga's page layout has changed",
    "weloma": "Weloma's page layout has changed",
    "wfwf": "wfwf's page layout has changed",
    "xbanxia": "xbanxia's page layout has changed",
    "zerosumonline": "zerosumonline's API response has changed",
}


@pytest.mark.parametrize("name,lead", sorted(_LAYOUT_CHANGED_MESSAGES.items()))
def test_adapter_layout_changed_keeps_its_message_and_reason(name, lead):
    import importlib
    from sources.models import SourceError
    exc = importlib.import_module(f"sources.adapters.{name}").LayoutChanged("the title")
    assert isinstance(exc, SourceError)
    assert str(exc) == f"{lead} -- couldn't find the title. The adapter needs updating."
    assert exc.reason is FailureReason.LAYOUT_CHANGED


def test_layout_changed_factory_builds_the_shared_message():
    from sources.base import layout_changed_class
    from sources.models import SourceError
    cls = layout_changed_class("Example")
    assert cls.__name__ == "LayoutChanged" and issubclass(cls, SourceError)
    assert str(cls("a thing")) == ("Example's page layout has changed -- couldn't find a thing. "
                                   "The adapter needs updating.")
    assert str(layout_changed_class("Example", "API response")("x")).startswith(
        "Example's API response has changed")
    assert str(layout_changed_class("Example'")("x")).startswith("Example' page layout")
    assert cls("a thing").reason is FailureReason.LAYOUT_CHANGED
    assert cls is not layout_changed_class("Example")


def test_shared_soup_parses_html_and_tolerates_none():
    from sources.base import soup
    assert soup("<p>hi</p>").p.text == "hi"
    assert soup(None).get_text() == ""


# ---------------------------------------------------------------------------
# The shared plain image download
# ---------------------------------------------------------------------------

_PLAIN_IMAGE_ADAPTERS = ("baozimh", "fanjiao_comic", "guazimanhua", "kuaikan", "mh03", "miaoqumh",
                         "zerosumonline")


class _RecordingClient:
    def __init__(self):
        self.calls = []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        return type("R", (), {"content": b"IMG"})()


@pytest.mark.parametrize("name", _PLAIN_IMAGE_ADAPTERS)
def test_plain_image_adapters_download_the_page_bytes_and_keep_the_extension(name, isolated_db):
    from sources import registry
    cls = registry.adapter_classes()[name]
    client = _RecordingClient()
    adapter = cls(client=client)
    assert adapter.supports("download_page")
    page = PageRef(source=name, chapter_id="c", index=1, url="https://cdn.example/a/b.WEBP?x=1.png",
                   headers={"Referer": "r"})
    assert adapter.download_page(page) == (b"IMG", ".webp")
    url, kw = client.calls[0]
    assert url == page.url and kw["headers"] == {"Referer": "r"} and kw["classify_body"] is False
    assert kw["action"] == "Downloading page 2"
    assert adapter.download_page(PageRef(source=name, chapter_id="c", index=0, url="https://cdn.example/a/b?x=1.png"))[1] == ".jpg"
    assert adapter.download_page(PageRef(source=name, chapter_id="c", index=0, url="https://cdn.example/a/b.png#x"))[1] == ".png"


@pytest.mark.parametrize("name", ["fanjiao_comic", "mh03"])
def test_sites_with_misnamed_pages_name_the_file_by_its_bytes(name, isolated_db):
    from sources import registry
    jpeg, png, webp = b"\xff\xd8\xff\xe0rest", b"\x89PNG\r\n\x1a\nrest", b"RIFF\0\0\0\0WEBPrest"

    class Client(_RecordingClient):
        body = b""

        def get(self, url, **kw):
            return type("R", (), {"content": self.body})()

    client = Client()
    adapter = registry.adapter_classes()[name](client=client)
    for body, ext in ((jpeg, ".jpg"), (png, ".png"), (webp, ".webp"), (b"IMG", ".webp")):
        client.body = body
        assert adapter.download_page(PageRef(source=name, chapter_id="c", index=0,
                                             url="https://cdn.example/a/b.webp")) == (body, ext)


@pytest.mark.parametrize("name,default_ext", [
    ("mangak", ".webp"), ("mangaball", ".webp"), ("newxtoon", ".jpg"), ("nihonkuni", ".jpg"),
    ("rawkuma", ".jpg"), ("weloma", ".jpg"), ("wfwf", ".jpg")])
def test_sites_that_send_block_pages_refuse_non_images_and_keep_their_default_extension(
        name, default_ext, isolated_db):
    from sources import registry
    replies = iter([{"Content-Type": "text/html; charset=utf-8"}, {}, {"content-type": "image/png"}])

    class Client(_RecordingClient):
        def get(self, url, **kw):
            self.calls.append((url, kw))
            return type("R", (), {"content": b"IMG", "headers": next(replies)})()

    adapter = registry.adapter_classes()[name](client=Client())
    with pytest.raises(SourceError, match="Page 1 didn't come back as an image"):
        adapter.download_page(PageRef(source=name, chapter_id="c", index=0, url="https://cdn.example/a/1.png"))
    assert adapter.download_page(PageRef(source=name, chapter_id="c", index=0, url="https://cdn.example/a/1.PNG")) \
        == (b"IMG", ".png")
    assert adapter.download_page(PageRef(source=name, chapter_id="c", index=0, url="https://cdn.example/a/1#x"))[1] \
        == default_ext


def test_text_only_adapters_still_refuse_to_download_page_images(isolated_db):
    a = PartialAdapter(client=make_client("partial", ScriptedTransport()))
    assert not a.supports("download_page")
    with pytest.raises(NotSupportedError):
        a.download_page(None)


class TestIdleCountsAsTheBreak:
    """A source left alone for as long as a break lasts has taken its break, so a lone request after
    that never waits one out (a Find & Add search would pass its deadline and lose the source)."""

    def _client(self, name, clock):
        urls = {f"https://{name}.invalid/{k}{i}": html("x") for i in range(40) for k in "pi"}
        t = ScriptedTransport(urls, clock)
        c = make_client(name, t, clock, rng=FixedRng(0.0),
                        session_break_min_requests=3, session_break_max_requests=3,
                        session_break_min_delay=45.0, session_break_max_delay=45.0)
        return c, t

    def test_requests_spaced_a_break_apart_never_wait_for_one(self, isolated_db):
        clock = FakeClock()
        c, t = self._client("idle_break", clock)
        for i in range(12):
            c.get(f"https://idle_break.invalid/p{i}")
            clock.t += 50.0
        assert all(s < 45.0 for s in clock.sleeps)

    def test_a_steady_run_still_takes_its_break(self, isolated_db):
        clock = FakeClock()
        c, t = self._client("steady_break", clock)
        for i in range(7):
            c.get(f"https://steady_break.invalid/p{i}")
            clock.t += 10.0   # shorter than a break: the source was never left alone
        assert clock.slept == pytest.approx(90.0)   # two 45 s breaks

    def test_image_downloads_count_as_activity(self, isolated_db):
        clock = FakeClock()
        c, t = self._client("busy_images", clock)
        c.get("https://busy_images.invalid/p0")
        c.get("https://busy_images.invalid/p1")
        for i in range(7):
            c.get(f"https://busy_images.invalid/i{i}", image_pace=(0.0, 0.0))
            clock.t += 10.0
        before = clock.slept
        c.get("https://busy_images.invalid/p2")
        c.get("https://busy_images.invalid/p3")
        assert clock.slept - before == pytest.approx(45.0)


# ---------------------------------------------------------------------------
# Reading a page's blocks and image tags
# ---------------------------------------------------------------------------

def test_blocks_pairs_each_opening_with_the_next_closing():
    opening, closing = re.compile(r'<h3 id="(\w)">'), re.compile("</h3>")
    page = '<h3 id="a">one <b>x</b></h3><h3 id="b"></h3><h3 id="c">never closed'
    assert [(m.group(1), body) for m, body in base.blocks(opening, closing, page)] == \
        [("a", "one <b>x</b>"), ("b", "")]
    assert base.first_block(opening, closing, page) == "one <b>x</b>"
    assert base.first_block(opening, closing, '<h3 id="a">open') == ""


def test_image_attributes_keep_a_bare_less_than_sign_and_the_real_src():
    page = '<img alt="1 < 2" data-src="https://x.invalid/ph.gif" src="https://x.invalid/1.jpg"><imgx src="no"><img src="'
    (attrs,) = base.img_attrs(page)
    assert "1 < 2" in attrs
    assert base.last_match(re.compile(r'\bsrc="([^"]+)"'), attrs) == "https://x.invalid/1.jpg"
    assert base.last_match(re.compile(r'\bsrcset="([^"]+)"'), attrs) == ""


@pytest.mark.parametrize("module,cls,chunks", [
    ("nihonkuni", "NihonKuniSource",
     ('<div class="manga-card">', '<img class="chapter-img" ', '<img class="manga-cover-image" title="',
      "href='manga-author-x'>", '<div class="info-field-label">Status</div><div class="info-field-value">',
      '<a href="read-abc-chapter-1.html"><span class="chapter-name">', "-chapter-", "<")),
    ("rawkuma", "RawkumaSource",
     ('<a href="https://rawkuma.net/manga/x/">', "<h3>", "<img ", '<script type="application/ld+json">', "<")),
    ("weloma", "WelomaSource",
     ('<li class="breadcrumb-item active">', "<b><i></i> Author(s)</b>:", '<ul class="list-chapters at-series">',
      "<img class='chapter-img' ", '<img class="thumbnail" ', "<")),
    ("kakuyomu", "KakuyomuSource", ('<script id="__NEXT_DATA__">', "<script ")),
    ("mangak", "MangaKSource", ('<script id="__NEXT_DATA__">', "<script ", "<script" + " x" * 30)),
    ("missevan", None, ("<pre>", "<")),
])
def test_adapters_stay_quick_on_unclosed_markup(module, cls, chunks):
    mod = importlib.import_module(f"sources.adapters.{module}")
    chapter = ChapterInfo(module, "abcd", "abcd", "t", "")
    for chunk in chunks:
        page = chunk * (400_000 // len(chunk))
        if cls is None:
            calls = [lambda: mod._from_rendered(page)]
        else:
            client = types.SimpleNamespace(get=lambda *a, **k: types.SimpleNamespace(text=page))
            adapter = getattr(mod, cls)(client=client)
            calls = [lambda: adapter.get_series("abcd"), lambda: adapter.get_chapters("abcd"),
                     lambda: adapter.get_pages(chapter), lambda: adapter.search("q")]
        start = time.monotonic()
        for call in calls:
            try:
                call()
            except Exception:  # what a broken page raises is the adapter's own tests' business
                pass
        assert time.monotonic() - start < 10, chunk
