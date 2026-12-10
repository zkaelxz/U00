"""services/sources_search_service.py (spec S-3): search and series jobs,
error mapping, redaction and the known-chapters helper. Adapters are fakes
served by a scripted transport through the real SourceClient; no network."""

import json

import pytest

import background_jobs
from services import sources_search_service as svc
from lib.errors import (ConflictError, DependencyUnavailableError,
                                     InvalidInputError, NotFoundError,
                                     UnsupportedOperationError)
from sources import generic_import, registry
from sources.base import SourceAdapter
from sources.http import PacingPolicy
from sources.http_transport import (ResponseRefused, ResponseTooLarge, ResponseTooSlow,
                                    UnsupportedEncoding)
from sources.models import (ChallengeDetected, ChapterInfo, ContentHidden, FailureReason,
                            FetchFailed, NotSupportedError, SearchResult, SeriesInfo,
                            SourceError, SourceUnavailable, TermsProhibited)
from tests.sources_helpers import ScriptedTransport, html
from tests.job_helpers import wait_for_job

SECRET = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
HOST = "https://fake.invalid"


def _make(name, routes=None, search_exc=None, series_exc=None, on_request=None):
    transport = ScriptedTransport(routes or {})
    if on_request:
        inner = transport

        def transport(method, url, headers, data, timeout):  # noqa: F811
            on_request(url)
            return inner(method, url, headers, data, timeout)

    class Fake(SourceAdapter):
        pass

    Fake.name = name
    Fake.display_name = name.title()

    def __init__(self, client=None, **kw):
        kw.setdefault("transport", transport)
        kw["policy"] = PacingPolicy(min_delay=0.0, max_delay=0.0, session_break_min_requests=0)
        SourceAdapter.__init__(self, client, **kw)

    def search(self, query, page=1):
        if search_exc:
            raise search_exc
        out = []
        for i in (1, 2):
            self.client.get(f"{HOST}/{name}/search/{i}?q={query}&token={SECRET}")
            out.append(SearchResult(name, f"s{i}", f"{name} title {i}",
                                    f"{HOST}/{name}/series/{i}?sig={SECRET}#frag"))
        return out

    def get_series(self, series_id):
        if series_exc:
            raise series_exc
        return SeriesInfo(name, series_id, "Series T", f"{HOST}/series/{series_id}?t={SECRET}",
                          description=f"see C:\\Users\\alex\\lib and key {SECRET}")

    def get_chapters(self, series_id):
        return [ChapterInfo(name, series_id, "c1", "第1话", f"{HOST}/c/1?x=1"),
                ChapterInfo(name, series_id, "c2", "第2话", f"{HOST}/c/2?x=1"),
                ChapterInfo(name, series_id, "c10", "第10话", f"{HOST}/c/10?x=1")]

    Fake.__init__ = __init__
    Fake.search = search
    Fake.get_series = get_series
    Fake.get_chapters = get_chapters
    return Fake


@pytest.fixture
def fakes(isolated_db, monkeypatch):
    classes = {}
    monkeypatch.setattr(registry, "adapter_classes", lambda: dict(classes))
    for jid in (svc.SEARCH_JOB_ID, *[svc.SERIES_JOB_PREFIX + n for n in ("alpha", "beta")]):
        background_jobs.clear_job(jid)
    yield classes
    for jid in list(background_jobs.list_all_jobs()):
        if jid.startswith("sources_"):
            background_jobs.clear_job(jid)


def _ok_routes(name):
    return {f"{HOST}/{name}/search/{i}?q=abc&token={SECRET}": html("<html>ok</html>")
            for i in (1, 2)}


def test_partial_results_when_one_source_fails(fakes):
    fakes["alpha"] = _make("alpha", _ok_routes("alpha"))
    fakes["beta"] = _make("beta", search_exc=SourceUnavailable("down", retry_after=42.0))
    assert svc.start_search("abc") == {"job_id": "sources_search"}
    wait_for_job("sources_search")
    out = svc.get_job_result("sources_search")
    r = out["result"]
    assert out["status"] == "done" and r["per_source_counts"] == {"alpha": 2, "beta": 0}
    assert {e["source"] for m in r["results"] for e in m["entries"]} == {"alpha"}
    assert r["errors"]["beta"]["status"] == 503
    assert r["errors"]["beta"]["details"]["retry_after"] == 42.0


def test_sources_filter_and_validation(fakes):
    fakes["alpha"] = _make("alpha", _ok_routes("alpha"))
    fakes["beta"] = _make("beta", search_exc=RuntimeError("never called"))
    svc.start_search("abc", sources=["alpha"])
    wait_for_job("sources_search")
    assert svc.get_job_result("sources_search")["result"]["errors"] == {}
    with pytest.raises(NotFoundError):
        svc.start_search("abc", sources=["nope"])
    with pytest.raises(InvalidInputError):
        svc.start_search("https://fake.invalid/x")
    with pytest.raises(InvalidInputError):
        svc.start_series("alpha", "http://evil/x")
    registry.set_enabled("beta", False)
    with pytest.raises(UnsupportedOperationError):
        svc.start_search("abc", sources=["beta"])


@pytest.mark.parametrize("bad", ["//169.254.169.254/x", "/abs/path", "\\\\evil\\x",
                                 "a\\b", "user@evil.invalid", "http:evil", "a/../../x",
                                 "a b", "a\nb", "a\x00b"])
def test_series_id_that_could_change_the_host_is_refused(fakes, bad):
    fakes["alpha"] = _make("alpha")
    with pytest.raises(InvalidInputError):
        svc.start_series("alpha", bad)
    assert background_jobs.get_status(svc.SERIES_JOB_PREFIX + "alpha") is None


def test_series_id_with_a_relative_path_is_allowed(fakes):
    fakes["alpha"] = _make("alpha")
    assert svc.start_series("alpha", "KeHuan/20_b/bkceK.html") == {
        "job_id": svc.SERIES_JOB_PREFIX + "alpha"}
    wait_for_job(svc.SERIES_JOB_PREFIX + "alpha")


def test_cancel_mid_search(fakes):
    def cancel_on_first(url):
        background_jobs.request_cancel("sources_search")

    fakes["alpha"] = _make("alpha", _ok_routes("alpha"), on_request=cancel_on_first)
    svc.start_search("abc")
    wait_for_job("sources_search")
    r = svc.get_job_result("sources_search")["result"]
    assert r["cancelled"] is True
    assert r["results"] == [] and r["errors"] == {}


def test_second_start_conflicts_and_finished_is_cleared(fakes, monkeypatch):
    import threading
    gate = threading.Event()
    fakes["alpha"] = _make("alpha", _ok_routes("alpha"), on_request=lambda u: gate.wait(5))
    svc.start_search("abc")
    with pytest.raises(ConflictError):
        svc.start_search("abc")
    gate.set()
    wait_for_job("sources_search")
    assert svc.start_search("abc") == {"job_id": "sources_search"}
    wait_for_job("sources_search")


def test_concurrent_starts_give_one_run_and_one_conflict(fakes, monkeypatch):
    import threading
    gate, runs, outcomes = threading.Event(), [], []
    monkeypatch.setattr(svc, "_search_job", lambda *a: runs.append(a) or gate.wait(5))
    # A finished entry under the id: the case where a start used to clear it.
    svc.start_search("first")
    gate.set()
    wait_for_job("sources_search")
    runs.clear()
    gate.clear()
    barrier = threading.Barrier(2)

    def start():
        barrier.wait(5)
        try:
            outcomes.append(svc.start_search("abc"))
        except ConflictError:
            outcomes.append("409")

    threads = [threading.Thread(target=start) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    gate.set()
    wait_for_job("sources_search")
    assert sorted(map(str, outcomes)) == ["409", str({"job_id": "sources_search"})]
    assert len(runs) == 1


def test_starting_over_a_finished_search_never_clears_the_entry(fakes, monkeypatch):
    # Clearing the old entry before start_job left a window where a second
    # request's running job could be dropped; the interleaving is forced by
    # making any clear fail rather than by racing two threads.
    fakes["alpha"] = _make("alpha", _ok_routes("alpha"))
    svc.start_search("first")
    wait_for_job("sources_search")

    def no_clear(*a, **k):
        raise AssertionError("start_search must not clear the job entry")

    with monkeypatch.context() as m:
        m.setattr(background_jobs, "clear_job", no_clear)
        assert svc.start_search("second") == {"job_id": "sources_search"}
    wait_for_job("sources_search")


def test_result_idle_after_clear_and_404_for_foreign_ids(fakes):
    fakes["alpha"] = _make("alpha", _ok_routes("alpha"))
    svc.start_search("abc")
    wait_for_job("sources_search")
    background_jobs.clear_job("sources_search")
    assert svc.get_job_result("sources_search") == {
        "job_id": "", "status": "idle", "progress": 0.0, "message": "", "result": None}
    with pytest.raises(NotFoundError):
        svc.get_job_result("translate_1")


@pytest.mark.parametrize("exc,cls,status,check", [
    (SourceUnavailable("down", retry_after=30.0), DependencyUnavailableError, 503,
     lambda d: d["retry_after"] == 30.0),
    (ChallengeDetected("challenge", f"{HOST}/p?cf_token={SECRET}",
                       FailureReason.CLOUDFLARE_CHALLENGE), ConflictError, 409,
     lambda d: d["handoff"] is True and d["open_url"] == f"{HOST}/p"
     and d["reason"] == FailureReason.CLOUDFLARE_CHALLENGE.value),
    (NotSupportedError("no series"), UnsupportedOperationError, 400,
     lambda d: d["reason"] == "NOT_SUPPORTED"),
    (TermsProhibited("terms"), UnsupportedOperationError, 400,
     lambda d: d["reason"] == "TOS_PROHIBITED"),
    (ContentHidden("hidden"), UnsupportedOperationError, 400,
     lambda d: d["hint"] == "adult_toggle" and d["source"] == "alpha"),
    (ResponseTooLarge(), InvalidInputError, 422, lambda d: d["reason"] == "RESPONSE_REFUSED"),
    (UnsupportedEncoding(), InvalidInputError, 422, lambda d: d["reason"] == "RESPONSE_REFUSED"),
    (ResponseTooSlow(), DependencyUnavailableError, 503,
     lambda d: d["reason"] == "RESPONSE_REFUSED"),
])
def test_series_exception_mapping(fakes, exc, cls, status, check):
    fakes["alpha"] = _make("alpha", series_exc=exc)
    svc.start_series("alpha", "s1")
    st = wait_for_job("sources_series_alpha")
    assert st["status"] == "error" and SECRET not in (st["error"] or "")
    with pytest.raises(cls) as ei:
        svc.get_job_result("sources_series_alpha")
    assert check(ei.value.details)
    assert status == svc.error_view(exc, "alpha")["status"]
    assert SECRET not in json.dumps(ei.value.details) + ei.value.message


class _Layout(SourceError):
    def __init__(self):
        super().__init__("alpha's page layout has changed", FailureReason.LAYOUT_CHANGED)


@pytest.mark.parametrize("exc,cls,status,reason", [
    (_Layout(), DependencyUnavailableError, 503, "LAYOUT_CHANGED"),
    (generic_import.NoContentFound("nothing"), InvalidInputError, 422, "NO_CONTENT"),
    (FetchFailed("gone", FailureReason.NOT_FOUND), NotFoundError, 404, "NOT_FOUND"),
    (FetchFailed("boom", FailureReason.SERVER_ERROR), DependencyUnavailableError, 503,
     "SERVER_ERROR"),
])
def test_failure_kinds_map_to_reason_codes(fakes, exc, cls, status, reason):
    fakes["alpha"] = _make("alpha", series_exc=exc)
    svc.start_series("alpha", "s1")
    wait_for_job("sources_series_alpha")
    with pytest.raises(cls) as ei:
        svc.get_job_result("sources_series_alpha")
    assert ei.value.details["reason"] == reason
    assert svc.error_view(exc, None)["status"] == status


def test_layout_change_is_recorded_in_health_but_not_a_missing_page(fakes):
    from sources import health
    svc.error_view(_Layout(), "alpha")
    assert health.get("alpha")["last_error_type"] == "LAYOUT_CHANGED"
    assert health.get("alpha")["consecutive_failures"] == 1
    svc.error_view(FetchFailed("gone", FailureReason.NOT_FOUND), "beta")
    assert health.get("beta")["consecutive_failures"] == 0


def test_search_exception_mapping_per_source(fakes):
    fakes["alpha"] = _make("alpha", search_exc=TermsProhibited("terms"))
    fakes["beta"] = _make("beta", search_exc=ChallengeDetected(
        "c", f"{HOST}/x?a={SECRET}", FailureReason.BOT_CHALLENGE))
    svc.start_search("abc")
    wait_for_job("sources_search")
    errs = svc.get_job_result("sources_search")["result"]["errors"]
    assert errs["alpha"]["status"] == 400 and errs["alpha"]["details"]["reason"] == "TOS_PROHIBITED"
    assert errs["beta"]["status"] == 409 and errs["beta"]["details"]["open_url"] == f"{HOST}/x"


def test_series_result_in_site_order_and_redacted(fakes):
    fakes["alpha"] = _make("alpha")
    svc.start_series("alpha", "s1")
    wait_for_job("sources_series_alpha")
    out = svc.get_job_result("sources_series_alpha")
    r = out["result"]
    assert [c["chapter_id"] for c in r["chapters"]] == ["c1", "c2", "c10"]
    assert r["info"]["url"] == f"{HOST}/series/s1"
    dumped = json.dumps(out, ensure_ascii=False)
    assert SECRET not in dumped and "?" not in dumped and "#frag" not in dumped
    assert "C:\\" not in dumped and "Users" not in dumped
    assert svc.known_chapter_ids(out) == ["c1", "c2", "c10"]
    assert svc.known_chapter_ids(r) == ["c1", "c2", "c10"]


def test_series_download_links_are_listed_without_their_query(fakes):
    fake = _make("alpha")
    base_series = fake.get_series

    def get_series(self, series_id):
        info = base_series(self, series_id)
        info.links = [{"label": "百度网盘 (Baidu Pan)", "url": f"https://pan.baidu.com/s/1abc?pwd=roh1&t={SECRET}",
                       "password": "roh1"},
                      {"label": "bad", "url": "javascript:alert(1)", "password": ""},
                      {"label": "bad2", "url": "javascript://pan.baidu.com/%0aalert(1)", "password": ""},
                      "not a dict"]
        return info

    fake.get_series = get_series
    fakes["alpha"] = fake
    svc.start_series("alpha", "s1")
    wait_for_job("sources_series_alpha")
    out = svc.get_job_result("sources_series_alpha")
    assert out["result"]["info"]["links"] == [
        {"label": "百度网盘 (Baidu Pan)", "url": "https://pan.baidu.com/s/1abc", "password": "roh1"}]
    assert SECRET not in json.dumps(out, ensure_ascii=False)


def test_search_result_has_no_query_strings_or_secrets(fakes):
    fakes["alpha"] = _make("alpha", _ok_routes("alpha"))
    svc.start_search("abc")
    wait_for_job("sources_search")
    dumped = json.dumps(svc.get_job_result("sources_search"), ensure_ascii=False)
    assert SECRET not in dumped and "?" not in dumped and "#frag" not in dumped
    assert f"{HOST}/alpha/series/1" in dumped


def test_known_chapter_ids_rejects_non_series(fakes):
    with pytest.raises(InvalidInputError):
        svc.known_chapter_ids({"kind": "search", "results": []})
    with pytest.raises(InvalidInputError):
        svc.known_chapter_ids({"kind": "series", "error": {"status": 503}})
    assert svc.known_chapter_ids({"kind": "series", "chapters": [
        {"chapter_id": "a"}, {"chapter_id": "a"}, {"chapter_id": ""}, {"chapter_id": "b"}]}) == ["a", "b"]


def test_running_series_job_names_its_series(fakes):
    """The series job id is per source, so a poll while it runs must say
    which series it is for (ids only; no line text in the payload)."""
    import threading
    gate = threading.Event()
    fakes["alpha"] = cls = _make("alpha")
    orig = cls.get_series

    def slow(self, series_id):
        gate.wait(5)
        return orig(self, series_id)

    cls.get_series = slow
    svc.start_series("alpha", "A")
    try:
        r = svc.get_job_result("sources_series_alpha")
        assert r["status"] in ("running", "queued")
        assert (r["source"], r["series_id"]) == ("alpha", "A")
        assert r["result"] is None
    finally:
        gate.set()
    wait_for_job("sources_series_alpha")
    done = svc.get_job_result("sources_series_alpha")
    assert (done["source"], done["series_id"]) == ("alpha", "A")


def test_search_job_has_no_series_identity(fakes):
    fakes["alpha"] = _make("alpha", _ok_routes("alpha"))
    svc.start_search("abc")
    wait_for_job("sources_search")
    r = svc.get_job_result("sources_search")
    assert "source" not in r and "series_id" not in r


def test_refused_response_with_an_unmapped_status_is_a_500_not_a_keyerror():
    exc = ResponseRefused("Refused.")
    exc.status = 418
    view = svc.error_view(exc, "alpha")
    assert view["status"] == 500 and view["code"] == svc.ServiceError.code


@pytest.mark.parametrize("local", [True, False])
def test_series_job_passes_local_as_allow_browser(fakes, local):
    """Step 113: a request not from this PC must not open a browser, so the
    series job tells the adapter (docs/remote-access-decision.md)."""
    seen = []
    Fake = _make("alpha")
    real = Fake.get_series

    def get_series(self, series_id):
        seen.append(self.allow_browser)
        return real(self, series_id)

    Fake.get_series = get_series
    fakes["alpha"] = Fake
    svc.start_series("alpha", "s1", local=local)
    assert wait_for_job("sources_series_alpha")["status"] == "done"
    assert seen == [local]


def test_purchase_hidden_is_not_the_adult_toggle():
    view = svc.error_view(ContentHidden("paid, open it in the app",
                                         FailureReason.PURCHASE_REQUIRED), "fanjiao")
    assert view["status"] == 400
    assert view["details"] == {"reason": "PURCHASE_REQUIRED"}
    assert "open it in the app" in view["message"]


def test_series_chapters_keep_the_adapters_order(fakes):
    Fake = _make("alpha")
    titles = [("p", "序章"), ("c1", "第1话"), ("sp", "特别篇 温泉"), ("c2", "第2话"), ("af", "后记")]
    Fake.get_chapters = lambda self, series_id: [
        ChapterInfo("alpha", series_id, cid, t, f"{HOST}/c/{cid}", group="第1卷")
        for cid, t in titles]
    fakes["alpha"] = Fake
    svc.start_series("alpha", "s1")
    wait_for_job("sources_series_alpha")
    r = svc.get_job_result("sources_series_alpha")["result"]
    assert [c["chapter_id"] for c in r["chapters"]] == ["p", "c1", "sp", "c2", "af"]


@pytest.mark.parametrize("reason,status", [
    (FailureReason.RATE_LIMIT, 429),
    (FailureReason.TIMEOUT, 503),
    (FailureReason.HTTP_ERROR, 503),
    (FailureReason.ACCESS_DENIED, 503),
    (FailureReason.AUTHENTICATION_REQUIRED, 503),
])
def test_fetch_failures_give_a_plain_reason_without_the_url(reason, status):
    from sources.models import AttemptRecord
    attempt = AttemptRecord(tier="STATIC_HTTP", ok=False, reason=reason.value,
                            final_url=f"{HOST}/book/7")
    exc = FetchFailed(f"STATIC_HTTP: FAILED -- {reason.value} -- {HOST}/book/7", reason,
                      attempt)
    view = svc.error_view(exc, "alpha")
    assert view["status"] == status and view["details"]["reason"] == reason.value
    assert HOST not in view["message"] and "FAILED" not in view["message"]


def test_an_adapters_own_message_is_kept():
    exc = SourceError("Piaotian is asking for a login; this source doesn't sign in.",
                      FailureReason.AUTHENTICATION_REQUIRED)
    view = svc.error_view(exc, "alpha")
    assert view["status"] == 503 and "doesn't sign in" in view["message"]


def test_every_mirror_failing_does_not_list_the_mirrors():
    exc = SourceUnavailable(f"Every configured mirror failed:\n{HOST}: STATIC_HTTP: FAILED",
                            FailureReason.HTTP_ERROR)
    view = svc.error_view(exc, "alpha")
    assert view["status"] == 503 and HOST not in view["message"]
    domains = SourceError("x", FailureReason.ALL_DOMAINS_UNREACHABLE)
    assert svc.error_view(domains, "alpha")["status"] == 503


def test_a_rate_limited_job_result_is_a_429(fakes):
    from lib.errors import RateLimitedError
    fakes["alpha"] = _make("alpha", series_exc=FetchFailed("x", FailureReason.RATE_LIMIT))
    svc.start_series("alpha", "s1")
    wait_for_job("sources_series_alpha")
    with pytest.raises(RateLimitedError):
        svc.get_job_result("sources_series_alpha")


def test_a_parse_error_inside_an_adapter_reads_as_a_layout_change(monkeypatch):
    import os
    from sources import base
    monkeypatch.setattr(base, "_ADAPTERS_DIR", os.path.dirname(os.path.abspath(__file__))
                        + os.sep)
    try:
        [].get("chapters")
    except AttributeError as e:
        view = svc.error_view(e, "alpha")
    assert view["status"] == 503 and view["details"]["reason"] == "LAYOUT_CHANGED"
    assert "AttributeError" not in view["message"]


def test_a_bug_in_shared_code_an_adapter_called_stays_an_internal_error(monkeypatch):
    import os
    from sources import base
    # This file stands in for an adapter; the code it calls is "shared".
    monkeypatch.setattr(base, "_ADAPTERS_DIR", os.path.dirname(os.path.abspath(__file__))
                        + os.sep)
    shared = {}
    exec(compile("def lookup(d):\n    return d['chapters']\n",
                 os.path.join(base._APP_DIR, "sources", "shared_helper.py"), "exec"), shared)
    try:
        shared["lookup"]({})
    except KeyError as e:
        assert base.as_layout_change(e) is None
        assert svc.error_view(e, "alpha")["status"] == 500


def test_a_parse_error_outside_the_adapters_stays_an_internal_error():
    try:
        {}["chapters"]
    except KeyError as e:
        view = svc.error_view(e, "alpha")
    assert view["status"] == 500


@pytest.mark.parametrize("local", [True, False])
def test_opening_a_series_twice_asks_the_site_once_per_local_flag(fakes, local):
    calls = []
    Fake = _make("alpha")
    real = Fake.get_series

    def get_series(self, series_id):
        calls.append(local)
        return real(self, series_id)

    Fake.get_series = get_series
    fakes["alpha"] = Fake
    for _ in range(2):
        svc.start_series("alpha", "s1", local=local)
        assert wait_for_job("sources_series_alpha")["status"] == "done"
    assert calls == [local]
    svc.start_series("alpha", "s1", local=not local)
    assert wait_for_job("sources_series_alpha")["status"] == "done"
    assert len(calls) == 2


def test_chapter_progress_ticks_reach_the_series_job(fakes, monkeypatch):
    seen = []
    real = background_jobs.update_progress
    monkeypatch.setattr(background_jobs, "update_progress",
                        lambda job_id, frac, message="": (seen.append((frac, message)), real(job_id, frac, message)))
    Fake = _make("alpha")

    def get_chapters(self, series_id):
        self.progress_cb(0.5, "half")
        return []

    Fake.get_chapters = get_chapters
    fakes["alpha"] = Fake
    svc.start_series("alpha", "s1")
    wait_for_job("sources_series_alpha")
    assert any(abs(f - 0.775) < 1e-6 and m == "half" for f, m in seen)


def test_results_say_which_covers_the_phone_loads_itself(fakes):
    Phone = _make("alpha", _ok_routes("alpha"))
    Phone.phone_covers = True
    fakes["alpha"] = Phone
    fakes["beta"] = _make("beta", _ok_routes("beta"))
    svc.start_search("abc")
    wait_for_job("sources_search")
    flags = {e["source"]: e["phone_cover"] for m in svc.get_job_result("sources_search")["result"]["results"]
             for e in m["entries"]}
    assert flags == {"alpha": True, "beta": False}


def test_stored_names_of_a_title_become_aliases_and_private_ones_stay_private(isolated_db):
    import db
    from services import title_alias_service
    db.create_drama(title_en="Sample Quest", title_zh="样例任务", source_language="zh", media_type="audio")
    db.create_drama(title_en="Hidden Quest", title_zh="隐藏任务", source_language="zh",
                              media_type="audio", owner_user_id=7, is_private=1)
    db.create_known_title(title_original="サンプル探索", title_en="Sample Quest", language="ja", media_type="audio")
    assert title_alias_service.stored_aliases("sample quest") == ["样例任务", "サンプル探索"]
    assert title_alias_service.stored_aliases("hidden quest") == ["隐藏任务"]
    assert title_alias_service.stored_aliases("hidden quest", owner_user_id=8) == []
    assert title_alias_service.stored_aliases("hidden quest", owner_user_id=7) == ["隐藏任务"]
    assert title_alias_service.stored_aliases("x") == []
