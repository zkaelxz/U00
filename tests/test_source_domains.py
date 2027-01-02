"""
tests/test_source_domains.py -- domain lists for sources that move
(sources/domains.py, services/source_domains_service.py and the PC-only
/api/source-domains routes). Scripted transport and a fake clock; no
request reaches the network.
"""
import json

import pytest
import requests

from services import developer_mode_service as settings_svc
from services import source_domains_service as svc
from sources import domains, health, store
from sources import http as src_http
from sources.adapters import xbanxia
from sources.cache import RawCache
from sources.models import ChallengeDetected, FailureReason, FetchFailed, SourceUnavailable

from .sources_helpers import FakeClock, ScriptedTransport, html, make_client

SECRET = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
XB = xbanxia.BASE_URL
XB_BARE = "https://xbanxia.cc"
XB_NEW = "https://xbanxia1.org"
XB_PATH = "/books/2001.html"
SEARCH = "/modules/article/search_t.php"

XB_HOME = ("<html><head><title>半夏小說 - 網路小說線上免費看</title></head><body>"
           "<form action='/modules/article/search_t.php' method='post'>"
           "<input name='searchkey'><button name='Submit'>搜索</button></form>"
           + "".join(f"<a href='/books/{i}.html'>Book {i}</a>" for i in (11, 12, 13)) +
           "</body></html>")
XB_SERIES = ("<html><body><div class='book-describe'><h1>Novel</h1></div>"
             "<div class='book-list'><ul><li><a href='/books/2001/1.html'>第一章</a></li>"
             "</ul></div></body></html>")
XB_RESULTS = ("<html><body><ol><li class='pop-book2'><a href='/books/310978.html' title='T'>"
              "<h2 class='pop-tit'>T</h2></a></li></ol></body></html>")
CHALLENGE = html("<title>Just a moment...</title>", 403, {"cf-mitigated": "challenge"})


def _down():
    return requests.exceptions.ConnectionError(f"could not connect: {XB}/x?token={SECRET}")


def _moved(to, body=XB_HOME):
    """What the transport hands back after following a redirect to `to`."""
    return html(body, url=to)


@pytest.fixture
def world(isolated_db):
    src_http.reset_pacing_state()
    yield
    src_http.reset_pacing_state()


def _xbanxia(routes):
    clock = FakeClock()
    t = ScriptedTransport(routes, clock)
    return xbanxia.XbanxiaSource(client=make_client("xbanxia", t, clock, max_retries=0)), t


def _single(routes, cache=False):
    """xbanxia with a one-domain list, the shape a site with a single address has."""
    if store.domain_list("xbanxia") is None:
        store.set_domain_list("xbanxia", [XB])
    a, t = _xbanxia(routes)
    if cache:
        a.client.cache = RawCache("keep_originals")
    return a, t


def _hosts():
    return [p["host"] for p in store.domain_proposals()]


# ---------------------------------------------------------------------------
# Failover and the persisted last good domain
# ---------------------------------------------------------------------------

class TestFailover:
    def test_tries_the_list_in_order_and_remembers_the_domain_that_worked(self, world):
        a, t = _xbanxia({f"{XB}/books/2001.html": _down(),
                         f"{XB_BARE}/books/2001.html": html(XB_SERIES)})
        info = a.get_series("2001")
        assert t.urls() == [f"{XB}/books/2001.html", f"{XB_BARE}/books/2001.html"]
        assert info.url == f"{XB_BARE}/books/2001.html"
        assert store.last_good_domain("xbanxia") == XB_BARE
        assert health.get("xbanxia")["consecutive_failures"] == 0

    def test_last_good_survives_a_new_client_and_process_state(self, world):
        store.set_last_good_domain("xbanxia", XB_BARE)
        src_http.reset_pacing_state()      # what a restart forgets
        a, t = _xbanxia({f"{XB_BARE}/books/2001.html": html(XB_SERIES)})
        assert a.base_url == XB_BARE
        a.get_series("2001")
        assert t.urls() == [f"{XB_BARE}/books/2001.html"]

    def test_a_saved_list_replaces_the_adapters_own(self, world):
        store.set_domain_list("xbanxia", [XB_NEW, XB])
        a, t = _single({f"{XB_NEW}{XB_PATH}": html(XB_SERIES)})
        a.get_series("2001")
        assert t.urls() == [f"{XB_NEW}{XB_PATH}"]

    def test_a_search_that_ends_on_another_host_counts_as_failed(self, world):
        store.set_domain_list("xbanxia", [XB_BARE, XB])
        # The bare domain's 301 turned the POST into a GET of the www page.
        a, t = _xbanxia({f"{XB_BARE}{SEARCH}": html("<html></html>", url=f"{XB}{SEARCH}"),
                         f"{XB}{SEARCH}": html(XB_RESULTS)})
        results = a.search("测试")
        assert t.urls() == [f"{XB_BARE}{SEARCH}", f"{XB}{SEARCH}"]
        assert t.calls[1]["method"] == "POST" and t.calls[1]["data"]["searchkey"] == "测试"
        assert [r.series_id for r in results] == ["310978"]
        assert store.last_good_domain("xbanxia") == XB

    def test_an_absolute_url_on_another_host_is_fetched_as_given(self, world):
        a, t = _single({"https://elsewhere.example/c_1.html": html("<p>x</p>")})
        a._get("https://elsewhere.example/c_1.html", "x")
        assert t.urls() == ["https://elsewhere.example/c_1.html"]

    def test_a_404_does_not_fail_over(self, world):
        a, t = _xbanxia({})
        with pytest.raises(FetchFailed):
            a.get_series("2001")
        assert t.urls() == [f"{XB}/books/2001.html"]

    def test_a_challenge_hands_off_and_proposes_nothing(self, world):
        store.set_domain_list("xbanxia", [XB, XB_NEW])
        a, t = _single({f"{XB}{XB_PATH}": CHALLENGE})
        with pytest.raises(ChallengeDetected):
            a.get_series("2001")
        assert t.urls() == [f"{XB}{XB_PATH}"] and _hosts() == []


# ---------------------------------------------------------------------------
# Proposals from redirects
# ---------------------------------------------------------------------------

class TestProposals:
    def test_a_redirect_to_the_same_site_elsewhere_becomes_a_pending_proposal(self, world):
        a, t = _single({f"{XB}{XB_PATH}": _moved(f"{XB_NEW}/")})
        with pytest.raises(SourceUnavailable) as e:
            a.get_series("2001")
        assert e.value.reason == FailureReason.ALL_DOMAINS_UNREACHABLE
        assert "possible new address" in str(e.value)
        assert _hosts() == ["xbanxia1.org"]
        assert store.domain_list("xbanxia") == [XB]       # pending only
        assert t.urls() == [f"{XB}{XB_PATH}"]            # no extra request
        assert health.category(health.get("xbanxia")["last_error_type"]) == "domains_unreachable"

    def test_the_off_list_page_is_neither_used_nor_cached(self, world):
        a, t = _single({f"{XB}{XB_PATH}": _moved(f"{XB_NEW}{XB_PATH}", XB_SERIES)},
                        cache=True)
        with pytest.raises(SourceUnavailable):
            a.get_series("2001")
        assert a.client.cache.get(f"{XB}{XB_PATH}") is None
        health.reset("xbanxia")
        a2, t2 = _single({f"{XB}{XB_PATH}": _down()}, cache=True)
        with pytest.raises(SourceUnavailable):
            a2.get_series("2001")
        assert t2.urls() == [f"{XB}{XB_PATH}"]

    def test_a_listed_page_is_still_cached(self, world):
        a, _ = _single({f"{XB}{XB_PATH}": html(XB_SERIES)}, cache=True)
        a.get_series("2001")
        a2, t2 = _single({}, cache=True)
        assert a2.get_series("2001").title == "Novel" and t2.urls() == []

    @pytest.mark.parametrize("final", ["https://xbanxia-free.example/", "http://xbanxia2.org/",
                                       "http://www.xbanxia.cc/books/2001.html"])
    def test_a_lookalike_or_plain_http_result_is_not_proposed_or_used(self, world, final):
        body = XB_HOME.replace("半夏小說", "筆趣閣") if "free" in final else XB_HOME
        a, t = _single({f"{XB}{XB_PATH}": _moved(final, body)}, cache=True)
        with pytest.raises(SourceUnavailable):
            a.get_series("2001")
        assert _hosts() == [] and a.client.cache.get(f"{XB}{XB_PATH}") is None

    def test_host_forms_are_normalised(self, world):
        for final in ("https://Xbanxia1.ORG./", "https://xbanxia2.org:443/",
                      "https://xbanxia3.org:8443/"):
            a, _ = _single({f"{XB}{XB_PATH}": _moved(final)})
            with pytest.raises(SourceUnavailable):
                a.get_series("2001")
        assert sorted(_hosts()) == ["xbanxia1.org", "xbanxia2.org", "xbanxia3.org:8443"]

    def test_at_most_five_pending_and_dismissed_never_return(self, world):
        assert [store.propose_domain("xbanxia", f"t{i}.example") for i in range(7)] == \
            [True] * 5 + [False] * 2
        assert store.dismiss_domain_proposal("xbanxia", "t0.example")
        assert store.propose_domain("xbanxia", "t0.example") is False
        assert store.propose_domain("xbanxia", "t9.example") is True
        assert store.propose_domain("baozimh", "x.example") is True   # per source


class TestVerifySite:
    def test_xbanxia(self):
        assert xbanxia.XbanxiaSource.verify_site(XB_HOME)
        assert not xbanxia.XbanxiaSource.verify_site(XB_HOME.replace("半夏小說", "筆趣閣"))
        assert not xbanxia.XbanxiaSource.verify_site(XB_HOME.replace("search_t.php", "search.php"))
        assert not xbanxia.XbanxiaSource.verify_site("<title>半夏小說</title>")


class TestNormalizeHost:
    def test_forms(self):
        n = domains.normalize_host
        assert n("Xbanxia1.ORG.") == "xbanxia1.org"
        assert n(" xbanxia1.org:443 ") == "xbanxia1.org"
        assert n("xbanxia1.org:8443") == "xbanxia1.org:8443"
        for bad in ("xbanxia1.org:", "xbanxia1.org:0", "xbanxia1.org:65536", "xbanxia1.org:x",
                    "xbanxia1.org:８４４３", "example.com\n:8443", "exa mple.com", "example.com\t",
                    "10.0.0.1", "[::1]", "::ffff:10.0.0.1", "https://a.org", "a.org/x",
                    "localhost", ""):
            assert n(bad) == "", bad


# ---------------------------------------------------------------------------
# When nothing works: health
# ---------------------------------------------------------------------------

class TestUnreachable:
    def _fail(self):
        a, _ = _single({f"{XB}{XB_PATH}": _down()})
        with pytest.raises(SourceUnavailable):
            a.get_series("2001")
        health.reset("xbanxia")

    def test_nothing_stored_carries_a_secret_or_a_url_query(self, world):
        settings_svc.set_settings({"developer_mode": True})
        self._fail()
        with store.connect() as conn:
            tables = [r["name"] for r in
                      conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            dump = json.dumps([dict(r) for t in tables for r in conn.execute(f"SELECT * FROM {t}")],
                              ensure_ascii=False, default=str)
        assert SECRET not in dump and "token=" not in dump


class TestNextNumbers:
    """A numbered domain is probed ahead only after a whole day of every domain failing."""
    DAY = 24 * 3600
    OLD = "https://xbanxia10.org"

    def _site(self, routes):
        store.set_domain_list("xbanxia", [self.OLD])
        a, t = _xbanxia({f"{self.OLD}/": _down(), **routes})
        return a.site, t

    def _probed(self, t):
        return [c["url"] for c in t.calls]

    def test_waits_a_day_then_proposes_the_number_that_serves_the_site(self, world):
        site, t = self._site({"https://xbanxia13.org/": _moved("https://xbanxia13.org/")})
        assert site._try_next_numbers(now=1000.0) is False
        assert self._probed(t) == []
        assert site._try_next_numbers(now=1000.0 + self.DAY - 1) is False
        assert self._probed(t) == []
        assert site._try_next_numbers(now=1000.0 + self.DAY) is True
        assert _hosts() == ["xbanxia13.org"]
        assert self._probed(t)[:3] == ["https://xbanxia11.org/", "https://xbanxia12.org/", "https://xbanxia13.org/"]

    def test_once_a_day(self, world):
        site, t = self._site({})
        site._try_next_numbers(now=0.0)
        assert site._try_next_numbers(now=self.DAY) is False
        first = len(self._probed(t))
        assert first == domains.NEXT_NUMBERS
        site._try_next_numbers(now=self.DAY + 60)
        assert len(self._probed(t)) == first
        site._try_next_numbers(now=2 * self.DAY + 1)
        assert len(self._probed(t)) == 2 * first

    def test_a_working_domain_restarts_the_wait(self, world):
        site, t = self._site({})
        site._try_next_numbers(now=0.0)
        site._worked(self.OLD)
        assert site._try_next_numbers(now=self.DAY + 5) is False
        assert self._probed(t) == []

    def test_nine_dead_numbers_do_not_stop_the_tenth(self, world):
        dead = {f"https://xbanxia{n}.org/": _down() for n in range(11, 20)}
        site, t = self._site({**dead, "https://xbanxia20.org/": _moved("https://xbanxia20.org/")})
        site._try_next_numbers(now=0.0)
        assert site._try_next_numbers(now=self.DAY) is True
        assert _hosts() == ["xbanxia20.org"]
        assert health.get("xbanxia") is None or health.get("xbanxia").get("state") != "backoff"

    def test_the_probes_stop_at_their_time_budget(self, world, monkeypatch):
        site, t = self._site({})
        clock = iter(range(0, 1000, 12))   # each look at the clock is 12 s later
        monkeypatch.setattr(domains.time, "monotonic", lambda: next(clock))
        site._try_next_numbers(now=0.0)
        site._try_next_numbers(now=self.DAY)
        assert 0 < len(self._probed(t)) < domains.NEXT_NUMBERS

    def test_a_host_that_redirects_elsewhere_is_not_proposed(self, world):
        site, t = self._site({"https://xbanxia11.org/": _moved("https://other.example/")})
        site._try_next_numbers(now=0.0)
        assert site._try_next_numbers(now=self.DAY) is False
        assert _hosts() == []

    def test_a_name_without_a_number_is_not_probed(self, world):
        store.set_domain_list("xbanxia", [XB_BARE])
        a, t = _xbanxia({})
        a.site._try_next_numbers(now=0.0)
        a.site._try_next_numbers(now=self.DAY)
        assert self._probed(t) == []


# ---------------------------------------------------------------------------
# PC-only routes
# ---------------------------------------------------------------------------

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


@pytest.fixture
def local(world):
    from fastapi.testclient import TestClient

    from api.api_config import ApiSettings
    from api.server import create_app
    return TestClient(create_app(ApiSettings()), raise_server_exceptions=False,
                      headers={"X-Baihe-Local": "1"})


class TestRoutes:
    def test_list_shows_host_names_only(self, local):
        store.set_last_good_domain("xbanxia", XB_BARE)
        r = local.get("/api/source-domains")
        rows = {d["source"]: d for d in r.json()}
        assert set(rows) == {"miaoqumh", "newxtoon", "wfwf", "xbanxia"}
        assert rows["xbanxia"] == {"source": "xbanxia", "display_name": "xbanxia.cc",
                                   "domains": ["www.xbanxia.cc", "xbanxia.cc"],
                                   "default_domains": ["www.xbanxia.cc", "xbanxia.cc"],
                                   "customized": False, "last_good": "xbanxia.cc",
                                   "pending_proposals": 0, "auto_applied": None}
        assert "://" not in r.text

    def test_confirm_puts_the_host_first_and_the_next_request_uses_it(self, local):
        store.propose_domain("xbanxia", "xbanxia1.org:8443", now=123.0)
        health.record_failure("xbanxia", "ALL_DOMAINS_UNREACHABLE", "x", base_backoff=10)
        assert local.get("/api/source-domains/proposals").json() == [
            {"source": "xbanxia", "display_name": "xbanxia.cc", "host": "xbanxia1.org:8443",
             "found_at": 123.0}]
        r = local.post("/api/source-domains/proposals/confirm",
                       json={"source": "xbanxia", "host": "xbanxia1.org:8443"})
        assert r.status_code == 200, r.text
        assert r.json()["domains"] == ["xbanxia1.org:8443", "www.xbanxia.cc", "xbanxia.cc"]
        assert r.json()["last_good"] == "xbanxia1.org:8443" and r.json()["customized"] is True
        assert local.get("/api/source-domains/proposals").json() == []
        assert health.get("xbanxia")["consecutive_failures"] == 0
        a, t = _single({"https://xbanxia1.org:8443/books/2001.html": html(XB_SERIES)})
        a.get_series("2001")
        assert t.urls() == ["https://xbanxia1.org:8443/books/2001.html"]
        assert local.post("/api/source-domains/proposals/confirm",
                          json={"source": "xbanxia", "host": "xbanxia1.org:8443"}).status_code == 404

    def test_trailing_dot_confirm_and_dismiss(self, local):
        store.propose_domain("xbanxia", "xbanxia1.org")
        store.propose_domain("xbanxia", "xbanxia3.org.")    # a row stored with the dot
        r = local.post("/api/source-domains/proposals/confirm",
                       json={"source": "xbanxia", "host": "xbanxia1.org."})
        assert r.status_code == 200 and r.json()["domains"][0] == "xbanxia1.org"
        r = local.post("/api/source-domains/proposals/dismiss",
                       json={"source": "xbanxia", "host": "xbanxia3.org"})
        assert r.status_code == 200 and r.json() == {"dismissed": True}
        assert store.domain_proposals() == []

    def test_errors(self, local):
        ok = {"source": "xbanxia", "host": "xbanxia9.org"}
        assert local.post("/api/source-domains/proposals/confirm", json=ok).status_code == 404
        assert local.post("/api/source-domains/proposals/dismiss", json=ok).status_code == 404
        assert local.post("/api/source-domains/proposals/confirm",
                          json={"source": "baozimh", "host": "x.org"}).status_code == 404
        assert local.post("/api/source-domains/nosuch", json={"domains": ["a.org"]}).status_code == 404
        for bad in (["https://a.org/x?k=1"], ["10.0.0.1"], ["localhost"], ["[::1]"],
                    ["a.org:"], ["a.org:0"], ["a.org:65536"], ["a.org:abc"], ["a.org\n:1"], []):
            r = local.post("/api/source-domains/xbanxia", json={"domains": bad})
            assert r.status_code == 422, bad
        assert store.domain_list("xbanxia") is None

    def test_set_and_reset_a_list(self, local):
        r = local.post("/api/source-domains/xbanxia",
                       json={"domains": [" Mirror.Example. ", "www.xbanxia.cc", "mirror.example",
                                         "b.example:8443"]})
        assert r.status_code == 200, r.text
        assert r.json()["domains"] == ["mirror.example", "www.xbanxia.cc", "b.example:8443"]
        r = local.post("/api/source-domains/xbanxia/reset")
        assert r.json()["domains"] == ["www.xbanxia.cc", "xbanxia.cc"]
        assert r.json()["customized"] is False

    def test_another_device_gets_nothing(self, world):
        from fastapi.testclient import TestClient

        from api import auth as api_auth
        from api.api_config import ApiSettings
        from api.server import create_app
        from services import auth_service
        store.propose_domain("xbanxia", "xbanxia1.org")
        user = auth_service.grant_admin_local("owner@example.com")
        s = auth_service.create_session(user["id"], "pytest", "203.0.113.9")
        h = {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}",
             api_auth.CSRF_HEADER: s["csrf_token"]}
        c = TestClient(create_app(ApiSettings(auth_mode="on")), base_url="https://baihe.example.com",
                       raise_server_exceptions=False)
        assert c.get("/api/source-domains/proposals", headers=h).status_code == 403
        assert c.get("/api/source-domains", headers=h).status_code == 403
        assert c.post("/api/source-domains/proposals/confirm", headers=h,
                      json={"source": "xbanxia", "host": "xbanxia1.org"}).status_code == 403
        assert c.post("/api/source-domains/xbanxia", headers=h,
                      json={"domains": ["a.org"]}).status_code == 403
        assert _hosts() == ["xbanxia1.org"]
        assert svc.list_proposals()[0]["host"] == "xbanxia1.org"


# ---------------------------------------------------------------------------
# Automatic move (host_pattern): a redirect that fits the site and parses as it
# ---------------------------------------------------------------------------
from sources.adapters import miaoqumh, wfwf  # noqa: E402

MQ = miaoqumh.BASE_URL
MQ_NEW = "https://www.miaoqumh7.com"
MQ_LIST = ("<html><body><div id='mangawrap'><ul>"
           + "".join(f"<li><a class='manga-img' href='/{i}/' style=\"background:url('https://i.example/{i}.jpg')\"></a>"
                     f"<span class='manga-name'>Title {i}</span></li>" for i in (11, 12, 13))
           + "</ul></div></body></html>")
MQ_POPULAR = "/category/order/hits/page/1"


def _miaoqumh(routes):
    clock = FakeClock()
    t = ScriptedTransport(routes, clock)
    return miaoqumh.MiaoqumhSource(client=make_client("miaoqumh", t, clock, max_retries=0)), t


class TestAutomaticMove:
    def test_a_fitting_redirect_that_parses_as_the_site_is_applied_at_once(self, world):
        a, t = _miaoqumh({f"{MQ}{MQ_POPULAR}": _moved(f"{MQ_NEW}{MQ_POPULAR}", MQ_LIST)})
        assert [r.title for r in a.popular()] == ["Title 11", "Title 12", "Title 13"]
        assert store.domain_list("miaoqumh") == [MQ_NEW, MQ]
        assert store.auto_applied("miaoqumh")["host"] == "www.miaoqumh7.com"
        assert store.auto_applied("miaoqumh")["previous"] is None
        assert _hosts() == []

    def test_the_next_request_goes_to_the_new_address_and_the_old_link_still_matches(self, world):
        store.set_domain_list("miaoqumh", [MQ_NEW, MQ])
        assert miaoqumh.MiaoqumhSource.matches_url(f"{MQ_NEW}/123/456.html")
        assert miaoqumh.MiaoqumhSource.matches_url(f"{MQ}/123/456.html")
        assert not miaoqumh.MiaoqumhSource.matches_url("https://www.other-site.example/123/456.html")
        a, t = _miaoqumh({f"{MQ_NEW}{MQ_POPULAR}": html(MQ_LIST)})
        a.popular()
        assert t.urls() == [f"{MQ_NEW}{MQ_POPULAR}"]
        assert a.parse_url(f"{MQ_NEW}/123/456.html")[0] == "chapter"

    def test_a_host_that_does_not_fit_the_name_is_only_proposed(self, world):
        other = "https://www.other-site.example"
        a, _ = _miaoqumh({f"{MQ}{MQ_POPULAR}": _moved(f"{other}{MQ_POPULAR}", MQ_LIST)})
        with pytest.raises(SourceUnavailable):
            a.popular()
        assert store.domain_list("miaoqumh") is None and store.auto_applied("miaoqumh") is None
        assert _hosts() == ["www.other-site.example"]

    def test_a_fitting_host_whose_page_is_not_the_site_is_only_proposed_if_at_all(self, world):
        a, _ = _miaoqumh({f"{MQ}{MQ_POPULAR}": _moved(f"{MQ_NEW}{MQ_POPULAR}", "<html>parked domain</html>")})
        with pytest.raises(SourceUnavailable):
            a.popular()
        assert store.domain_list("miaoqumh") is None and store.auto_applied("miaoqumh") is None
        assert _hosts() == []

    def test_plain_http_is_never_applied(self, world):
        a, _ = _miaoqumh({f"{MQ}{MQ_POPULAR}": _moved("http://www.miaoqumh7.com" + MQ_POPULAR, MQ_LIST)})
        with pytest.raises(SourceUnavailable):
            a.popular()
        assert store.auto_applied("miaoqumh") is None

    def test_a_dismissed_host_is_not_applied_again(self, world):
        store.propose_domain("miaoqumh", "www.miaoqumh7.com")
        store.dismiss_domain_proposal("miaoqumh", "www.miaoqumh7.com")
        a, _ = _miaoqumh({f"{MQ}{MQ_POPULAR}": _moved(f"{MQ_NEW}{MQ_POPULAR}", MQ_LIST)})
        with pytest.raises(SourceUnavailable):
            a.popular()
        assert store.auto_applied("miaoqumh") is None

    def test_a_source_with_a_sign_in_is_never_applied(self, world, monkeypatch):
        monkeypatch.setattr(miaoqumh.MiaoqumhSource, "login_url", "https://www.miaoqumh.org/login")
        a, _ = _miaoqumh({f"{MQ}{MQ_POPULAR}": _moved(f"{MQ_NEW}{MQ_POPULAR}", MQ_LIST)})
        with pytest.raises(SourceUnavailable):
            a.popular()
        assert store.auto_applied("miaoqumh") is None and _hosts() == ["www.miaoqumh7.com"]

    def test_a_source_without_a_pattern_keeps_the_confirm_step(self, world):
        a, _ = _single({f"{XB}{XB_PATH}": _moved(f"{XB_NEW}{XB_PATH}", XB_SERIES.replace(
            "<div class='book-list'>", "<div class='book-list'>"))})
        with pytest.raises(SourceUnavailable):
            a.get_series("2001")
        assert store.auto_applied("xbanxia") is None

    def test_the_phone_site_follows_the_main_address(self, world):
        store.set_domain_list("miaoqumh", [MQ_NEW, MQ])
        a, _ = _miaoqumh({})
        assert a.mobile_base_url == "https://m.miaoqumh7.com"

    def test_undo_restores_the_list_and_keeps_the_host_out(self, world):
        a, _ = _miaoqumh({f"{MQ}{MQ_POPULAR}": _moved(f"{MQ_NEW}{MQ_POPULAR}", MQ_LIST)})
        a.popular()
        out = svc.undo_auto_applied("miaoqumh")
        assert out["domains"] == ["www.miaoqumh.org"] and out["auto_applied"] is None
        assert store.domain_list("miaoqumh") is None
        assert store.domain_dismissed("miaoqumh", "www.miaoqumh7.com")

    def test_keep_only_clears_the_notice(self, world):
        a, _ = _miaoqumh({f"{MQ}{MQ_POPULAR}": _moved(f"{MQ_NEW}{MQ_POPULAR}", MQ_LIST)})
        a.popular()
        out = svc.keep_auto_applied("miaoqumh")
        assert out["auto_applied"] is None and out["domains"][0] == "www.miaoqumh7.com"

    def test_undo_without_a_change_is_not_found(self, world):
        from lib.errors import NotFoundError
        with pytest.raises(NotFoundError):
            svc.undo_auto_applied("miaoqumh")


WF = wfwf.BASE_URL
WF_NEW = "https://wfwf599.com"
WF_NOTICE = ("<html><head><title>address guide</title></head><body><div class='desc'>"
             "The address changed.<br>https://wfwf599.com press the button</div>"
             "<a href='https://wfwf599.com'>go</a></body></html>")
WF_HOME = ("<html><body>" + "".join(f'<a href="/list?toon={i}">T{i}</a>' for i in (101, 102, 103))
           + "</body></html>")


def _wfwf(routes):
    clock = FakeClock()
    t = ScriptedTransport(routes, clock)
    return wfwf.WfwfSource(client=make_client("wfwf", t, clock, max_retries=0)), t


class TestAddressNotice:
    def test_a_200_notice_is_not_alive_and_its_fitting_address_is_applied(self, world):
        a, t = _wfwf({f"{WF}/": html(WF_NOTICE), f"{WF}/list?toon=101": html(WF_NOTICE),
                      f"{WF_NEW}/": html(WF_HOME), f"{WF_NEW}/list?toon=101": html(WF_HOME)})
        assert a._page("/list?toon=101", "x") == WF_HOME
        assert store.domain_list("wfwf")[0] == WF_NEW
        assert store.auto_applied("wfwf")["host"] == "wfwf599.com"
        assert store.last_good_domain("wfwf") == WF_NEW

    def test_the_next_request_skips_the_old_address(self, world):
        store.set_domain_list("wfwf", [WF_NEW, WF])
        store.set_last_good_domain("wfwf", WF_NEW)
        a, t = _wfwf({f"{WF_NEW}/list?toon=101": html(WF_HOME)})
        a._page("/list?toon=101", "x")
        assert t.urls() == [f"{WF_NEW}/list?toon=101"]

    def test_a_notice_naming_a_host_that_is_not_the_site_changes_nothing(self, world):
        a, _ = _wfwf({f"{WF}/list?toon=101": html(WF_NOTICE), f"{WF_NEW}/": html("<html>parked</html>")})
        with pytest.raises(SourceUnavailable):
            a._page("/list?toon=101", "x")
        assert store.auto_applied("wfwf") is None and store.domain_list("wfwf") is None

    def test_a_notice_naming_a_host_that_redirects_elsewhere_is_ignored(self, world):
        a, _ = _wfwf({f"{WF}/list?toon=101": html(WF_NOTICE),
                      f"{WF_NEW}/": html(WF_HOME, url="https://elsewhere.example/")})
        with pytest.raises(SourceUnavailable):
            a._page("/list?toon=101", "x")
        assert store.auto_applied("wfwf") is None

    def test_a_normal_page_is_never_taken_for_a_notice(self, world):
        a, t = _wfwf({f"{WF}/list?toon=101": html(WF_HOME)})
        assert a._page("/list?toon=101", "x") == WF_HOME
        assert t.urls() == [f"{WF}/list?toon=101"]


class TestRotatingExtensionHost:
    def test_a_page_from_the_new_address_updates_the_saved_one(self, world):
        from services import sources_extension_service as ext
        ext.remember_rotating_host("https://001.blacktoon999.com/webtoon/1/2")
        assert store.get_setting("blacktoon_host") == "001.blacktoon999.com"

    def test_other_hosts_change_nothing(self, world):
        from services import sources_extension_service as ext
        ext.remember_rotating_host("https://blacktoon999.com.evil.example/x")
        ext.remember_rotating_host("https://evilblacktoon9.com/x")
        assert not store.get_setting("blacktoon_host")


class TestAutoRoutes:
    def test_keep_and_undo_routes(self, local):
        store.set_auto_applied("miaoqumh", {"host": "www.miaoqumh7.com", "previous": None, "at": 5.0})
        store.set_domain_list("miaoqumh", [MQ_NEW, MQ])
        row = [d for d in local.get("/api/source-domains").json() if d["source"] == "miaoqumh"][0]
        assert row["auto_applied"] == {"host": "www.miaoqumh7.com", "at": 5.0}
        r = local.post("/api/source-domains/miaoqumh/undo-auto", json={})
        assert r.status_code == 200 and r.json()["domains"] == ["www.miaoqumh.org"]
        assert local.post("/api/source-domains/miaoqumh/undo-auto", json={}).status_code == 404
        store.set_auto_applied("miaoqumh", {"host": "www.miaoqumh7.com", "previous": None, "at": 5.0})
        r = local.post("/api/source-domains/miaoqumh/keep-auto", json={})
        assert r.status_code == 200 and r.json()["auto_applied"] is None


class TestAutoMoveHardening:
    def test_a_second_hop_waits_until_the_first_change_is_kept_or_undone(self, world):
        a, _ = _miaoqumh({f"{MQ}{MQ_POPULAR}": _moved(f"{MQ_NEW}{MQ_POPULAR}", MQ_LIST)})
        a.popular()
        a2, _ = _miaoqumh({f"{MQ_NEW}{MQ_POPULAR}": _moved(f"https://www.miaoqumh8.com{MQ_POPULAR}", MQ_LIST),
                           f"{MQ}{MQ_POPULAR}": _down()})
        with pytest.raises(SourceUnavailable):
            a2.popular()
        assert store.auto_applied("miaoqumh")["host"] == "www.miaoqumh7.com"
        assert store.domain_list("miaoqumh") == [MQ_NEW, MQ]

    def test_undo_still_blocks_the_host_when_five_proposals_are_waiting(self, world):
        for i in range(5):
            store.propose_domain("miaoqumh", f"miaoqumh{i}.org")
        store.set_auto_applied("miaoqumh", {"host": "www.miaoqumh7.com", "previous": None, "at": 1.0})
        store.set_domain_list("miaoqumh", [MQ_NEW, MQ])
        svc.undo_auto_applied("miaoqumh")
        assert store.domain_dismissed("miaoqumh", "www.miaoqumh7.com")

    def test_removing_the_applied_host_by_hand_keeps_it_from_coming_back(self, world):
        store.set_auto_applied("miaoqumh", {"host": "www.miaoqumh7.com", "previous": None, "at": 1.0})
        store.set_domain_list("miaoqumh", [MQ_NEW, MQ])
        svc.set_domains("miaoqumh", ["www.miaoqumh.org"])
        assert store.domain_dismissed("miaoqumh", "www.miaoqumh7.com")
        assert store.auto_applied("miaoqumh") is None

    def test_a_challenge_while_checking_a_notice_stops_the_request(self, world):
        a, _ = _wfwf({f"{WF}/list?toon=101": html(WF_NOTICE), f"{WF_NEW}/": CHALLENGE})
        with pytest.raises(ChallengeDetected):
            a._page("/list?toon=101", "x")


class TestSiteLinkFollowsAddress:
    def test_the_listed_homepage_follows_the_saved_address(self, world):
        from services import sources_registry_service as reg
        from sources.adapters.wfwf import WfwfSource
        assert WfwfSource.homepage == "https://wfwf571.com"
        store.set_domain_list("wfwf", ["https://wfwf599.com", "https://wfwf571.com"])
        row = next(s for s in reg.list_sources() if s["name"] == "wfwf")
        assert row["homepage"] == "https://wfwf599.com"
