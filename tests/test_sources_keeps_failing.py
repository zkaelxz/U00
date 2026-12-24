"""Chapters that keep failing: how many times in a row the site failed to give one (sources/store_tracking.py),
the import list that then holds it back, the CBZ auto-save that tries it less and less often, and the Retry
that starts its count again. Fake adapters, no network."""

import os

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import db
from services import chapter_check_service, sources_registry_service, sources_save_service
from services import sources_import_service as imports
from sources import chapter_check, pipeline, registry, store
from sources.models import ChallengeDetected, ContentHidden, FailureReason, FetchFailed, SourceError, SourceUnavailable
from tests.job_helpers import wait_for_job
from tests.test_api_sources_import import HOST, SECRET, _chapters, _make, _novel, _result, client, fakes  # noqa: F401

DAY = 24 * 3600
DOWN = FetchFailed(f"STATIC_HTTP: SERVER_ERROR at {HOST}/c/2?key={SECRET}", FailureReason.SERVER_ERROR)


def _import(client, did, ids, name="alpha"):
    r = client.post(f"/api/sources/{name}/import", json={"series_id": "s1", "chapter_ids": ids, "drama_id": did})
    assert r.status_code == 200, r.text
    return _result(client, f"sourceimport_{did}")[1]["result"]


def _state(client, did, name="alpha"):
    return client.get(f"/api/sources/{name}/import-state", params={"series_id": "s1", "drama_id": did})


def _by_id(state):
    return {r["chapter_id"]: r for r in state["retry"]}


# ---------------------------------------------------------------- imports

def test_a_chapter_the_site_keeps_failing_to_give_leaves_the_common_retry(client, fakes):
    fail = {"c2": DOWN}
    fakes["alpha"] = _make("alpha", fail=fail)
    did = _novel()
    counts = []
    for _ in range(store.KEEPS_FAILING_AFTER):
        _import(client, did, ["c1", "c2"])
        r = _state(client, did)
        counts.append((_by_id(r.json())["c2"]["attempts"], _by_id(r.json())["c2"]["keeps_failing"],
                       r.json()["retry_count"]))
    assert counts == [(1, False, 1), (2, False, 1), (3, True, 0)]
    row = _by_id(r.json())["c2"]
    assert row["error_category"] == "site_down" and row["last_attempt"] and SECRET not in r.text

    # Its own Retry is an ordinary import of that chapter, and starts the count again.
    _import(client, did, ["c2"])
    row = _by_id(_state(client, did).json())["c2"]
    assert (row["attempts"], row["keeps_failing"]) == (1, False)
    fail.clear()
    _import(client, did, ["c2"])
    assert _state(client, did).json()["retry"] == []
    # A later failure of the same chapter would count from one: nothing is left of the old record.
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM import_retry").fetchone()[0] == 0


@pytest.mark.parametrize("error, kind", [
    (SourceUnavailable("alpha is paused", retry_after=60.0), None),     # refused here, not asked
    (SourceError("needs the browser", FailureReason.JAVASCRIPT_REQUIRED), None),
    (ContentHidden("sold", FailureReason.PURCHASE_REQUIRED), "needs_sign_in"),
    (FetchFailed("gone", FailureReason.NOT_FOUND), "page_missing"),
])
def test_only_what_the_site_answered_counts_as_a_try(client, fakes, monkeypatch, error, kind):
    fakes["alpha"] = _make("alpha", fail={"c2": error})
    monkeypatch.setattr(imports, "start_chapter_import",
                        lambda *a, _start=imports.start_chapter_import, **kw: _start(*a, **{**kw, "local": False}))
    did = _novel()
    _import(client, did, ["c2"])
    row = _by_id(_state(client, did).json())["c2"]
    assert row["status"] == "failed" and row["error_category"] == kind
    assert (row["attempts"], row["last_attempt"] is None) == ((1, False) if kind else (0, True))


def test_a_chapter_that_was_not_tried_or_not_saved_here_is_not_counted(client, fakes, monkeypatch):
    fakes["alpha"] = _make("alpha", fail={"c1": ChallengeDetected("check", f"{HOST}/v", FailureReason.BOT_CHALLENGE)})
    did = _novel()
    _import(client, did, ["c1", "c2"])
    rows = _by_id(_state(client, did).json())
    assert (rows["c1"]["attempts"], rows["c1"]["error_category"]) == (1, "blocked")
    assert (rows["c2"]["status"], rows["c2"]["attempts"]) == ("not_attempted", 0)

    monkeypatch.setattr(pipeline, "_append_chapter_text", lambda *a, **k: "The disk is full.")
    _import(client, did, ["c2"])
    row = _by_id(_state(client, did).json())["c2"]
    assert (row["status"], row["attempts"], row["error_category"]) == ("failed", 0, None)


def test_a_failure_here_after_the_sites_shows_its_own_reason(client, fakes, monkeypatch):
    fail = {"c2": DOWN}
    fakes["alpha"] = _make("alpha", fail=fail)
    did = _novel()
    _import(client, did, ["c2"])
    fail.clear()
    monkeypatch.setattr(pipeline, "_append_chapter_text", lambda *a, **k: "The disk is full.")
    _import(client, did, ["c2"])
    row = _by_id(_state(client, did).json())["c2"]
    assert row["error"] == "The disk is full." and row["error_category"] is None


def test_an_automatic_import_counts_its_failures_too(fakes):
    fakes["alpha"] = _make("alpha", fail={"c2": DOWN})
    did = _novel()
    assert pipeline.start_import("alpha", "s1", _chapters("alpha", "s1")[:2], did)
    wait_for_job(pipeline.import_job_id(did), missing_ok=True)
    [row] = store.import_retry_rows("alpha", "s1", did)
    assert (row["chapter_id"], row["attempts"], row["error_kind"]) == ("c2", 1, "SERVER_ERROR")


def test_another_accounts_failed_chapters_are_not_shown(client, fakes):
    """An import's record belongs to its title, so whoever can't open the title can't read it."""
    from lib.errors import NotFoundError
    member, other = (db.auth_create_user(f"{n}@example.com", is_admin=False) for n in ("alex", "robin"))
    did = db.create_drama(title_en="N", media_type="novel", content_mode="novel_narration",
                          owner_user_id=member, is_private=1)
    store.record_import_retry("alpha", "s1", did, [("c2", "A private chapter", "failed", "down")],
                              failures={"c2": "TIMEOUT"})
    fakes["alpha"] = _make("alpha")
    assert imports.get_import_state("alpha", "s1", did, principal=_person(member))["retry"][0]["attempts"] == 1
    with pytest.raises(NotFoundError):
        imports.get_import_state("alpha", "s1", did, principal=_person(other))


# ---------------------------------------------------------------- the CBZ auto-save

def _person(uid):
    return {"user_id": uid, "is_admin": False, "is_local_owner": False, "admin_override": False}


@pytest.fixture
def saver(fakes, tmp_path, monkeypatch):
    """comicx's series, followed with only c1 known and saved as CBZ: a check owes c2 and c10. `fail` is
    what the site fails to give, `calls` the chapters it was asked for."""
    class Saver:
        fail: dict = {}
        calls: list = []

        def follow(self, user=None):
            store.track_series("comicx", "s1", "Series T", "", None, follower_id=user or 0,
                               known_chapters=[c for c in _chapters("comicx", "s1") if c.chapter_id == "c1"])
            store.set_tracked_save("comicx", "s1", True, by_user_id=user)

        def check(self):
            self.calls.clear()
            return chapter_check_service.run_check_cycle(adapter_factory=lambda n: fakes["comicx"]())

        def later(self, seconds):
            with store.connect() as conn:
                conn.execute("UPDATE import_retry SET last_attempt = last_attempt - ?", (seconds,))

        def row(self):
            return next(iter(store.import_retry_rows("comicx", "s1", store.CBZ_SAVES)), None)

        def owed(self):
            return store.save_pending_ids(store.list_tracked_series()[0])

        def shown(self, user=None):
            rows = sources_registry_service.list_tracked(_person(user) if user else None)
            return rows[0]["failing_saves"] if rows else None

        def retry(self, client, ids):
            assert client.post("/api/sources/comicx/save",
                               json={"series_id": "s1", "chapter_ids": ids}).status_code == 200
            return _result(client, "sources_save")[1]

    monkeypatch.setattr(sources_save_service, "default_root", lambda: str(tmp_path / "saved"))
    monkeypatch.setattr(registry, "is_enabled", lambda name: True)
    s = Saver()
    s.fail, s.calls = {}, []
    fakes["comicx"] = _make("comicx", comic=True, fail=s.fail, calls=s.calls)
    s.saved = lambda: sorted(f for _, _, names in os.walk(str(tmp_path / "saved")) for f in names)
    return s


def test_the_auto_save_leaves_a_chapter_alone_once_it_keeps_failing(saver):
    saver.follow()
    saver.fail["c2"] = DOWN
    for n in range(1, store.KEEPS_FAILING_AFTER + 1):
        summary = saver.check()
        assert "c2" in saver.calls and saver.row()["attempts"] == n
        assert "not saved" in summary["errors"]["Series T"]
        assert bool(saver.shown()) == (n == store.KEEPS_FAILING_AFTER)
    assert saver.saved() == ["0003 第10章.cbz"]

    # At rest: nothing is asked for it and the check reports no failure, but it is still owed.
    summary = saver.check()
    assert saver.calls == [] and summary["errors"] == {} and saver.owed() == ["c2"]
    [shown] = saver.shown()
    assert (shown["chapter_id"], shown["title"], shown["attempts"]) == ("c2", "第2章", 3)
    assert shown["error_category"] == "site_down" and HOST not in str(shown) and SECRET not in str(shown)
    assert sources_registry_service.list_tracked()[0]["last_check_error"] is None

    # Each wait is longer than the last.
    saver.later(DAY)
    saver.check()
    assert saver.calls == ["c2"] and saver.row()["attempts"] == 4
    saver.later(DAY)
    saver.check()
    assert saver.calls == []
    saver.later(DAY)
    saver.fail.clear()
    assert saver.check()["saved"] == ["Series T"]
    assert saver.row() is None and saver.owed() == [] and saver.shown() == []


def test_a_resting_chapter_does_not_hold_back_a_new_one(saver):
    saver.follow()
    saver.fail.update(c2=DOWN, c10=DOWN)
    for _ in range(store.KEEPS_FAILING_AFTER):
        saver.check()
    with store.connect() as conn:   # c10 is new again
        conn.execute("DELETE FROM known_chapters WHERE chapter_id='c10'")
        conn.execute("DELETE FROM import_retry WHERE chapter_id='c10'")
        conn.execute("UPDATE tracked_series SET save_pending='[\"c2\"]'")
    saver.fail.clear()
    saver.check()
    assert saver.calls == ["c10"] and saver.owed() == ["c2"]


@pytest.mark.parametrize("attempts, waited, rests", [
    (0, 0, False), (2, 0, False),
    (3, DAY - 1, True), (3, DAY, False),
    (4, 2 * DAY - 1, True), (4, 2 * DAY, False),
    (6, 7 * DAY - 1, True), (6, 7 * DAY, False),    # the cap
    (10 ** 9, 7 * DAY, False),                      # a count no real use reaches
    (3, -60, False),                                # written while the clock was ahead
])
def test_how_long_a_chapter_rests(attempts, waited, rests):
    now = 1_800_000_000.0
    assert chapter_check.resting(attempts, now - waited, now) is rests
    assert chapter_check.resting(attempts, None, now) is False


def test_retry_by_the_person_starts_the_count_again(saver, client):
    saver.follow()
    saver.fail["c2"] = DOWN
    for _ in range(store.KEEPS_FAILING_AFTER):
        saver.check()
    result = saver.retry(client, ["c2"])["result"]
    assert result["failed_count"] == 1
    assert saver.row()["attempts"] == 1 and saver.shown() == [] and saver.owed() == ["c2"]
    # Trying it again is the next check's business, not a day's.
    saver.check()
    assert saver.calls == ["c2"]
    saver.fail.clear()
    saver.retry(client, ["c2"])
    assert saver.owed() == [] and saver.row() is None
    saver.check()
    assert saver.calls == []


def test_a_run_that_fails_before_any_chapter_counts_against_none_of_them(saver, fakes, client):
    """The chapters may be fine: they are tried at every check, and saved as soon as the series page is back."""
    saver.follow()
    saver.fail["c2"] = DOWN
    for _ in range(store.KEEPS_FAILING_AFTER):
        saver.check()
    real = fakes["comicx"].get_series

    def broken(self, series_id):
        saver.calls.append("series page")
        raise SourceError("The site's page has changed.", FailureReason.LAYOUT_CHANGED)

    fakes["comicx"].get_series = broken
    saver.later(DAY)
    for _ in range(store.KEEPS_FAILING_AFTER + 1):
        summary = saver.check()
        assert saver.calls == ["series page"] and "page has changed" in summary["errors"]["Series T"]
    assert saver.retry(client, ["c2"])["error"]
    # A Retry that never got to it does not take it off the list either.
    [shown] = saver.shown()
    assert (shown["attempts"], shown["error_category"]) == (store.KEEPS_FAILING_AFTER, "site_down")
    fakes["comicx"].get_series = real
    saver.fail.clear()
    saver.check()
    assert saver.owed() == [] and saver.shown() == []


def test_a_full_list_drops_the_oldest_chapter_and_not_the_resting_one(saver, monkeypatch):
    saver.follow()
    saver.fail["c10"] = DOWN
    for _ in range(store.KEEPS_FAILING_AFTER):
        saver.check()
    with store.connect() as conn:
        store.put_save_pending(conn, "comicx", "s1", ["c1", "c10"])
    saver.fail["c1"] = DOWN
    monkeypatch.setattr("sources.store_tracking.MAX_SAVE_PENDING", 1)
    saver.check()
    assert saver.calls == ["c1"] and saver.owed() == ["c10"]


def test_a_failed_connections_own_words_are_not_shown(saver):
    """They name the host and the page without an address anything here would recognise."""
    saver.follow()
    saver.fail["c2"] = FetchFailed("ConnectionError: HTTPSConnectionPool(host='fake.invalid', port=443): Max retries "
                                   "exceeded with url: /c2.html", FailureReason.HTTP_ERROR)
    saver.fail["c10"] = SourceError("This chapter is only in the site's app.", FailureReason.UNKNOWN)
    for _ in range(store.KEEPS_FAILING_AFTER):
        saver.check()
    shown = {c["chapter_id"]: c for c in saver.shown()}
    assert (shown["c2"]["error"], shown["c2"]["error_category"]) == ("", "site_down")
    assert "fake.invalid" not in str(shown) and "c2.html" not in str(shown)
    # A reason without a category of its own is told in its own words.
    assert (shown["c10"]["error"], shown["c10"]["error_category"]) == ("This chapter is only in the site's app.", "other")


def test_a_fault_on_this_pc_is_not_the_sites(saver, monkeypatch):
    saver.follow()

    def full(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sources_save_service, "write_cbz", full)
    for _ in range(store.KEEPS_FAILING_AFTER + 1):
        saver.check()
        assert set(saver.calls) == {"c2", "c10"}
    assert saver.row() is None and saver.owed() == ["c2", "c10"]


def test_only_the_account_the_series_is_saved_for_sees_what_fails(saver):
    member, friend, other = (db.auth_create_user(f"{n}@example.com", is_admin=False)
                             for n in ("alex", "robin", "sam"))
    saver.follow(member)
    store.follow_series("comicx", "s1", friend)
    saver.fail["c2"] = DOWN
    for _ in range(store.KEEPS_FAILING_AFTER):
        saver.check()
    assert [c["chapter_id"] for c in saver.shown(member)] == ["c2"]
    # Someone who follows it too, the PC owner (whose Retry would save it for themselves), and a stranger.
    assert saver.shown(friend) == [] and saver.shown() == [] and saver.shown(other) is None


def test_someone_elses_save_or_one_nobody_owes_leaves_the_record_alone(saver, client):
    member = db.auth_create_user("alex@example.com", is_admin=False)
    saver.follow(member)
    saver.fail.update(c1=DOWN, c2=DOWN)
    for _ in range(store.KEEPS_FAILING_AFTER):
        saver.check()
    saver.retry(client, ["c1", "c2"])       # the PC owner's own save
    assert saver.row()["attempts"] == 3 and saver.owed() == ["c2"]
    store.settle_saves("comicx", "s1", member, [], [("c1", "down", "TIMEOUT")])
    assert [r["chapter_id"] for r in store.import_retry_rows("comicx", "s1", store.CBZ_SAVES)] == ["c2"]


def test_a_chapter_someone_else_got_is_found_saved_at_the_next_check(saver, client):
    member = db.auth_create_user("alex@example.com", is_admin=False)
    saver.follow(member)
    saver.fail["c2"] = DOWN
    for _ in range(store.KEEPS_FAILING_AFTER):
        saver.check()
    saver.fail.clear()
    saver.retry(client, ["c2"])     # the PC owner's own save
    assert saver.owed() == ["c2"] and saver.shown(member) == []
    saver.check()
    assert saver.owed() == [] and saver.calls == []


@pytest.mark.parametrize("stop", [
    lambda: store.set_tracked_save("comicx", "s1", False),
    lambda: store.untrack_series("comicx", "s1"),
    lambda: store.unfollow_series("comicx", "s1", 0),
])
def test_the_record_goes_when_the_series_is_no_longer_saved(saver, stop):
    saver.follow()
    saver.fail["c2"] = DOWN
    saver.check()
    assert saver.row() is not None
    stop()
    assert saver.row() is None


def test_junk_in_a_restored_file_does_not_break_the_lists(client, saver, fakes):
    saver.follow()
    with store.connect() as conn:
        store.put_save_pending(conn, "comicx", "s1", ["c2", "c10"])
    fakes["alpha"] = _make("alpha")
    did = _novel()
    with store.connect() as conn:
        conn.executemany(
            "INSERT INTO import_retry(source, series_id, drama_id, chapter_id, title, status, error, updated_at, "
            "attempts, error_kind, last_attempt) VALUES(?, 's1', ?, ?, ?, 'failed', ?, ?, ?, ?, ?)", [
                ("comicx", 0, "c2", "", "", 1.0, "many", 5, "yesterday"),
                ("comicx", 0, "c10", "", "", 1.0, 3, "???", float("inf")),
                ("alpha", did, "c2", "", "", 4_000_000_000.0, "many", b"\x00", float("-inf"))])
    tracked = client.get("/api/sources/tracked")
    assert tracked.status_code == 200
    [shown] = tracked.json()[0]["failing_saves"]
    assert (shown["chapter_id"], shown["error_category"], shown["last_attempt"]) == ("c10", "other", None)
    state = _state(client, did)
    assert state.status_code == 200 and state.json()["retry"][0]["attempts"] == 0
    saver.check()
    assert saver.owed() == []
