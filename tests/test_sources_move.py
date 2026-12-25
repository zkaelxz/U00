"""Moving a tracked series to another source: preview matching, history kept, a failed
move changes nothing, permissions, the move record and undo, and which folder a moved series
saves into. Fake adapters; no network."""
import contextlib
import os
import zipfile

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import background_jobs
import db
from api import auth as api_auth
from api.api_config import ApiSettings
from api.server import create_app
from lib.errors import ConflictError, NotFoundError
from services import auth_service, chapter_check_service, ownership_service, sources_list_cache
from services import sources_import_service
from services import sources_move_service as moves
from services import sources_save_service as saves
from services import sources_search_service as search
from services import sources_tracking_service as tracking
from sources import chapter_order, registry, store
from sources.base import SourceAdapter
from sources.http import PacingPolicy
from sources.models import ChapterInfo, PageRef, SeriesInfo
from tests.job_helpers import wait_for_job
from tests.sources_helpers import ScriptedTransport, png

HOST = "https://fake.invalid"
LISTINGS = {}      # (source, series_id) -> [(chapter_id, title)]


def _make(name, comic=True):
    class Fake(SourceAdapter):
        pass

    Fake.name = name
    Fake.display_name = name.title()

    def __init__(self, client=None, **kw):
        kw.setdefault("transport", ScriptedTransport({}))
        kw["policy"] = PacingPolicy(min_delay=0.0, max_delay=0.0, session_break_min_requests=0)
        SourceAdapter.__init__(self, client, **kw)

    def get_series(self, series_id):
        return SeriesInfo(name, series_id, "Series T", f"{HOST}/series/{series_id}?t=secret")

    def get_chapters(self, series_id):
        return [ChapterInfo(name, series_id, cid, title, f"{HOST}/c/{cid}")
                for cid, title in LISTINGS[(name, series_id)]]

    def get_pages(self, ch):
        return []

    Fake.__init__, Fake.get_series, Fake.get_chapters = __init__, get_series, get_chapters
    if comic:
        Fake.get_pages = get_pages
    return Fake


@pytest.fixture
def world(isolated_db, monkeypatch):
    classes = {"old": _make("old"), "new": _make("new"), "text": _make("text", comic=False)}
    monkeypatch.setattr(registry, "adapter_classes", lambda: dict(classes))
    LISTINGS.clear()
    LISTINGS[("old", "o1")] = [("a1", "第1话"), ("a2", "第2话"), ("a3", "第3话"), ("a4", "番外")]
    LISTINGS[("new", "n1")] = [("b1", "Chapter 1"), ("b2", "Chapter 2"), ("b4", "Chapter 4"),
                               ("b5", "Chapter 5")]
    yield
    for jid in list(background_jobs.list_all_jobs()):
        if jid.startswith("sources_"):
            wait_for_job(jid, missing_ok=True)
            background_jobs.clear_job(jid)


@pytest.fixture
def client(world):
    return TestClient(create_app(ApiSettings()), raise_server_exceptions=False,
                      headers={"X-Baihe-Local": "1"})


def _tracked_old(drama_id=None, imported=("a1", "a2")):
    store.track_series("old", "o1", "Old title", "", drama_id, [
        ChapterInfo("old", "o1", cid, title, "") for cid, title in LISTINGS[("old", "o1")]])
    for cid in imported if drama_id is not None else ():
        store.record_imported("old", "o1", cid, drama_id)


def _open_new(client, name="new", series_id="n1"):
    assert client.post(f"/api/sources/{name}/series", json={"series_id": series_id}).status_code == 200
    wait_for_job(search.SERIES_JOB_PREFIX + name, missing_ok=True)


BODY = {"source": "old", "series_id": "o1", "new_source": "new", "new_series_id": "n1"}


def test_matching_pairs_by_number_not_by_title_wording():
    old = ["第1话", "第2话", "第3话", "番外"]
    new = ["Chapter 1", "Chapter 2", "Chapter 4", "番外"]
    pairs, old_only, new_only = chapter_order.match_chapters(old, new)
    assert pairs == [(0, 0), (1, 1), (3, 3)] and old_only == [2] and new_only == [2]


def test_matching_pairs_only_unambiguous_chapters():
    # A key listed twice on either side pairs nothing: the sites list in different orders.
    pairs, old_only, new_only = chapter_order.match_chapters(
        ["Ch 1", "Ch 1", "Ch 2"], ["Chapter 1", "", "Chapter 2"])
    assert pairs == [(2, 2)] and old_only == [0, 1] and new_only == [0, 1]


@pytest.mark.parametrize("old,new", [
    ("Season 2 Episode 1", "Episode 1"), ("第2季 第1话", "第1话"), ("第10话(上)", "第10话(下)"),
    ("新的秩序", "程序员的日常"), ("Season 2 Announcement", "Chapter 2"),
    ("2024 Notice", "Chapter 2024"), ("2nd Anniversary Special", "Special 2"),
])
def test_look_alike_titles_are_never_matched(old, new):
    assert chapter_order.match_chapters([old], [new])[0] == []


@pytest.mark.parametrize("title,key", [
    ("Chapter 10", "n:0:10"), ("10", "n:0:10"), ("第十话", "n:0:10"), ("Ch. 10.0 Name", "n:0:10"),
    ("Chapter 10.5", "n:0:10.5"), ("１０.５", "n:0:10.5"), ("１０．５", "n:0:10.5"),
    ("제3화", "n:0:3"), ("Vol 2 Ch 5", "n:2:5"), ("第2卷 第5话", "n:2:5"),
    ("Chapter 1234567", "n:0:1234567"),
    ("Season 2 Episode 1", "t:season 2 episode 1"), ("第10话(上)", "t:第10话(上)"),
    ("Chapter 3 Part 2", "t:chapter 3 part 2"), ("Prologue", "t:prologue"), ("番外 1", "t:番外 1"),
    ("第10话 下", "t:第10话 下"), ("第3话 上篇", "t:第3话 上篇"), ("番外 第1话", "t:番外 第1话"),
    ("２０２４ Notice", "t:2024 notice"), ("", None), ("  ", None), (None, None),
    ("Side  Story\n5", "t:side story 5"), ("Chapter 1234567890123456", "t:chapter 1234567890123456"),
    ("Chapter 5 " + "x" * 300, "t:chapter 5 " + "x" * 300),
    # Text over the limit is not normalized, and text that is over it once normalized is kept as listed.
    ("\u1100\u1161" * 151, "t:" + "\u1100\u1161" * 151), ("\ufdfa" * 300, "t:" + "\ufdfa" * 300),
])
def test_chapter_key(title, key):
    assert chapter_order.chapter_key(title) == key


def test_season_one_is_not_paired_with_a_newest_first_listing():
    old = [f"第{n}话" for n in range(1, 4)]
    new = [f"第{n}话" for n in (3, 2, 1)] + ["Season 2 Episode 1"]
    pairs, _, new_only = chapter_order.match_chapters(old, new)
    assert sorted(pairs) == [(0, 2), (1, 1), (2, 0)] and new_only == [3]


def test_chapter_owed_a_retry_is_announced_not_marked_done(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    store.record_import_retry("old", "o1", did, [("a3", "第3话", "failed", "x")])
    LISTINGS[("new", "n1")].append(("b3", "Chapter 3"))
    _open_new(client)
    body = client.post("/api/sources/tracked/move/preview", json=BODY).json()
    assert "Chapter 3" in [c["title"] for c in body["new"]]
    assert client.post("/api/sources/tracked/move", json=BODY).status_code == 200
    assert "b3" not in store.known_chapter_ids("new", "n1")


def test_move_refused_when_the_link_changed_or_a_check_holds_the_lease(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    _open_new(client)
    args = ("old", "o1", "new", "n1", "T", "", [("a1", "b1", "x")])
    assert store.move_tracked_series(*args, did + 1, 3600) == "changed"
    assert store.claim_check_cycle(__import__("time").time(), 3600) is not None
    assert store.move_tracked_series(*args, did, 3600) == "busy"
    assert [r["series_id"] for r in store.list_tracked_series()] == ["o1"]


def test_stored_url_has_no_query(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    _open_new(client)
    client.post("/api/sources/tracked/move", json=BODY)
    assert "?" not in store.list_tracked_series()[0]["url"]


def test_preview_lists_matched_old_only_and_new(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    _open_new(client)
    r = client.post("/api/sources/tracked/move/preview", json=BODY)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [(c["title"], c["saved"]) for c in body["matched"]] == [
        ("Chapter 1", True), ("Chapter 2", True)]
    assert [(c["title"], c["saved"]) for c in body["only_old"]] == [("第3话", False), ("番外", False)]
    assert [c["title"] for c in body["new"]] == ["Chapter 4", "Chapter 5"]
    # A preview changes nothing.
    assert [r["series_id"] for r in store.list_tracked_series()] == ["o1"]


def test_move_keeps_history_and_announces_only_new_chapters(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    store.set_tracked_save("old", "o1", True, by_user_id=None)
    _open_new(client)
    r = client.post("/api/sources/tracked/move", json=BODY)
    assert r.status_code == 200, r.text
    (row,) = store.list_tracked_series()
    assert (row["source"], row["series_id"], row["drama_id"], row["save_cbz"]) == ("new", "n1", did, 1)
    assert row["title"] == "Old title"
    # The old import records are history and stay; the new ones stop a re-import.
    assert store.imported_chapter_ids("old", "o1", did) == {"a1", "a2"}
    assert store.imported_chapter_ids("new", "n1", did) == {"b1", "b2"}
    assert store.known_chapter_ids("new", "n1") == {"b1", "b2"}
    assert store.known_chapter_ids("old", "o1") == set()
    assert db.get_drama(did) is not None


def test_new_chapters_are_found_by_the_next_check(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    _open_new(client)
    assert client.post("/api/sources/tracked/move", json=BODY).status_code == 200
    from sources import chapter_check
    new = chapter_check.check_series(registry.get_adapter("new"), store.list_tracked_series()[0])
    assert [c.chapter_id for c in new] == ["b4", "b5"]


def test_failed_move_changes_nothing(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    _open_new(client)
    # The old rows are removed last; failing there must undo the new rows too.
    with store.connect() as conn:
        conn.execute("CREATE TRIGGER stop BEFORE DELETE ON known_chapters "
                     "BEGIN SELECT RAISE(ABORT, 'disk'); END")
    r = client.post("/api/sources/tracked/move", json=BODY)
    assert r.status_code >= 500
    with store.connect() as conn:
        conn.execute("DROP TRIGGER stop")
    assert [(r["source"], r["series_id"]) for r in store.list_tracked_series()] == [("old", "o1")]
    assert store.known_chapter_ids("new", "n1") == set()
    assert store.imported_chapter_ids("new", "n1", did) == set()
    assert store.imported_chapter_ids("old", "o1", did) == {"a1", "a2"}


def test_series_must_be_open_tracked_and_free(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    r = client.post("/api/sources/tracked/move", json=BODY)
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "SERIES_NOT_LOADED"
    _open_new(client)
    assert client.post("/api/sources/tracked/move", json={**BODY, "series_id": "zzz"}).status_code == 404
    assert client.post("/api/sources/tracked/move", json={**BODY, "new_source": "nope"}).status_code == 404
    store.track_series("new", "n1", "Already", "", None)
    r = client.post("/api/sources/tracked/move", json=BODY)
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "ALREADY_TRACKED"
    assert [s["series_id"] for s in store.list_tracked_series() if s["source"] == "old"] == ["o1"]


def test_media_type_must_fit_the_new_source(client):
    did = db.create_drama(title_en="N", media_type="novel")
    _tracked_old(did, imported=())
    LISTINGS[("text", "t1")] = [("t1", "Chapter 1")]
    _open_new(client, "text", "t1")
    body = {**BODY, "new_source": "text", "new_series_id": "t1"}
    assert client.post("/api/sources/tracked/move", json=body).status_code == 200
    comic = db.create_drama(title_en="C", media_type="manhua")
    store.track_series("old", "o2", "Other", "", comic)
    LISTINGS[("text", "t2")] = [("t2", "Chapter 1")]
    _open_new(client, "text", "t2")
    r = client.post("/api/sources/tracked/move",
                    json={**body, "series_id": "o2", "new_series_id": "t2"})
    assert r.status_code == 422


def test_refused_while_a_check_or_the_titles_import_runs(client, monkeypatch):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    _open_new(client)
    real = background_jobs.list_all_jobs
    monkeypatch.setattr(background_jobs, "list_all_jobs",
                        lambda: {**real(), f"sourceimport_{did}": {"status": "running"}})
    assert client.post("/api/sources/tracked/move", json=BODY).status_code == 409
    assert [s["source"] for s in store.list_tracked_series()] == ["old"]


def _series_status():
    return {"status": "done", "result": {
        "kind": "series", "source": "new", "series_id": "n1", "info": {"title": "T", "url": ""},
        "chapters": [{"chapter_id": "b1", "title": "Chapter 1"}]}}


def test_permissions(world):
    c = TestClient(create_app(ApiSettings(auth_mode="on")), base_url="https://baihe.example.com",
                   raise_server_exceptions=False)
    owner = auth_service.add_user("a@example.com")
    other = auth_service.add_user("b@example.com")
    auth_service.revoke_permission(other["id"], "sources.import")   # new members hold it by default
    private = db.create_drama(title_en="Private", media_type="manhua", owner_user_id=owner["id"],
                              is_private=1)
    _tracked_old(private, imported=())

    def hdrs(user):
        s = auth_service.create_session(user["id"])
        return {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}",
                api_auth.CSRF_HEADER: s["csrf_token"]}
    for path in ("/api/sources/tracked/move", "/api/sources/tracked/move/preview"):
        assert c.post(path, json=BODY).status_code == 401
        assert c.post(path, json=BODY, headers=hdrs(other)).status_code == 403
    auth_service.grant_permission(other["id"], "sources.import")
    # A title the person can't edit reads like an untracked series.
    for path in ("/api/sources/tracked/move", "/api/sources/tracked/move/preview"):
        assert c.post(path, json=BODY, headers=hdrs(other)).status_code == 404
    assert [s["series_id"] for s in store.list_tracked_series()] == ["o1"]


def test_series_linked_to_a_deleted_drama_can_still_be_moved(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    db.delete_drama(did)
    _open_new(client)
    r = client.post("/api/sources/tracked/move", json=BODY)
    assert r.status_code == 200, r.text
    (row,) = store.list_tracked_series()
    assert (row["source"], row["drama_id"]) == ("new", None)


def test_move_refused_while_another_process_runs_the_import(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    _open_new(client)
    # A job_records row with no in-process job is what a second server process leaves.
    db.save_job_record(f"{search.IMPORT_JOB_PREFIX}{did}", "running")
    r = client.post("/api/sources/tracked/move", json=BODY)
    assert r.status_code == 409
    assert [x["series_id"] for x in store.list_tracked_series()] == ["o1"]


# ---------------------------------------------------------------------------
# The move record and undo
# ---------------------------------------------------------------------------

def _dump(*tables):
    """Every row of these sources.db tables, to compare before and after."""
    with store.connect() as conn:
        return {t: sorted(tuple(r) for r in conn.execute(f"SELECT * FROM {t}")) for t in tables}


def _move(client, **extra):
    r = client.post("/api/sources/tracked/move", json={**BODY, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def _undo(client, move_id):
    return client.post(f"/api/sources/tracked/migrations/{move_id}/undo")


def _migrations(client):
    r = client.get("/api/sources/tracked/migrations")
    assert r.status_code == 200, r.text
    return r.json()


SERIES_ROWS = ("tracked_series", "tracked_series_followers", "known_chapters", "chapter_notifications",
               "imported_chapters", "import_retry", "series_save_folders")


def test_undo_puts_every_old_row_back_exactly(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    store.follow_series("old", "o1", 7)
    store.set_tracked_save("old", "o1", True, by_user_id=7)
    with store.connect() as conn:
        store.put_save_pending(conn, "old", "o1", ["a3"])
    store.set_tracked_auto_import("old", "o1", False)
    store.record_new_chapters("old", "o1", [ChapterInfo("old", "o1", "a5", "第5话", ""),
                                            ChapterInfo("old", "o1", "a6", "第6话", "")])
    # A notice dismissed for everyone before the move stays dismissed after an undo.
    with store.connect() as conn:
        conn.execute("UPDATE chapter_notifications SET dismissed=1 WHERE chapter_id='a5'")
    store.mark_checked("old", "o1", error="site down", failed=True)
    store.set_next_check("old", "o1", 12345.0, store.list_tracked_series()[0]["last_checked"])
    before = _dump(*SERIES_ROWS)
    _open_new(client)
    done = _move(client)
    assert [(p["old_chapter_id"], p["new_chapter_id"]) for p in done["pairs"]] == [
        ("a1", "b1"), ("a2", "b2"), ("a5", "b5")]
    # a5 matched but was never imported, so the new site must still offer b5 for import.
    assert store.imported_chapter_ids("new", "n1", did) == {"b1", "b2"}
    assert store.list_notifications() == []
    assert [t["series_id"] for t in done["tracked"]] == ["n1"]
    (m,) = _migrations(client)
    assert (m["id"], m["kind"], m["title"], m["can_undo"]) == (done["migration_id"], "tracked", "Old title", True)
    assert (m["old_source"], m["old_series_id"], m["new_source"], m["new_series_id"]) == ("old", "o1", "new", "n1")
    r = _undo(client, m["id"])
    assert r.status_code == 200 and [t["series_id"] for t in r.json()] == ["o1"]
    assert _dump(*SERIES_ROWS) == before
    assert _migrations(client)[0]["can_undo"] is False
    assert _undo(client, m["id"]).status_code == 409


def test_undo_keeps_what_was_imported_from_the_new_site_since(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    store.record_imported("new", "n1", "b1", did)     # before the move: its own record
    _open_new(client)
    done = _move(client)
    store.record_imported("new", "n1", "b4", did)
    store.record_new_chapters("new", "n1", [ChapterInfo("new", "n1", "b4", "Chapter 4", "")])
    store.follow_series("new", "n1", 9)
    assert _undo(client, done["migration_id"]).status_code == 200
    assert store.imported_chapter_ids("new", "n1", did) == {"b1", "b4"}
    assert store.imported_chapter_ids("old", "o1", did) == {"a1", "a2"}
    assert store.list_notifications(include_dismissed=True) == []
    assert store.known_chapter_ids("new", "n1") == set()
    # Whoever joined after the move keeps tracking the series.
    assert store.followers() == {("old", "o1"): {0, 9}}


def _next_check(monkeypatch, source, series_id):
    """Runs a check: (how many chapters it announces, the ids each import is given)."""
    monkeypatch.setattr(registry, "is_enabled", lambda name: True)
    store.set_tracked_auto_import(source, series_id, True)
    imports = []
    monkeypatch.setattr("sources.pipeline.job_launch.start_job",
                        lambda job_id, fn, _job, source, chapters, drama_id, skip_ids, **kw: imports.append(
                            [c.chapter_id for c in chapters if c.chapter_id not in skip_ids]) or True)
    summary = chapter_check_service.run_check_cycle(adapter_factory=lambda n: registry.adapter_classes()[n]())
    return summary["new"], imports


@pytest.mark.parametrize("ids_are_places", [False, True])
def test_after_an_undo_the_old_site_does_not_import_what_the_other_site_already_gave(client, monkeypatch, ids_are_places):
    monkeypatch.setattr(registry.adapter_classes()["old"], "chapter_ids_are_places", ids_are_places, raising=False)
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    _open_new(client)
    done = _move(client)
    store.record_new_chapters("new", "n1", [ChapterInfo("new", "n1", "b4", "Chapter 4", ""),
                                            ChapterInfo("new", "n1", "b5", "Chapter 5", "")])
    store.record_imported("new", "n1", "b4", did)      # chapter 5 was announced but never imported
    assert _undo(client, done["migration_id"]).status_code == 200

    LISTINGS[("old", "o1")] += [("a5", "第4话"), ("a6", "第5话")]
    # Both are still announced, and still saved as files.
    assert _next_check(monkeypatch, "old", "o1") == (2, [["a6"]])


def test_a_chapter_the_new_site_lists_late_is_not_imported_again(client, monkeypatch):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did, imported=("a1", "a2", "a3"))     # the new site has no chapter 3 yet
    _open_new(client)
    _move(client)
    LISTINGS[("new", "n1")].append(("b3", "Chapter 3"))
    assert _next_check(monkeypatch, "new", "n1") == (3, [["b4", "b5"]])


@pytest.mark.parametrize("imported", ["a1", "a1-again"])
def test_a_chapter_the_old_site_uploaded_again_still_matches(client, monkeypatch, imported):
    monkeypatch.setattr(registry.adapter_classes()["old"], "chapter_ids_change", True)
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did, imported=(imported, "a2"))
    store.record_other_copies("old", "o1", [ChapterInfo("old", "o1", "a1-again", "第1话", "")])
    _open_new(client)
    preview = client.post("/api/sources/tracked/move/preview", json=BODY).json()
    assert preview["matched"] == [{"title": "Chapter 1", "saved": True}, {"title": "Chapter 2", "saved": True}]
    assert [c["title"] for c in preview["only_old"]] == ["第3话", "番外"]
    _move(client)
    assert _next_check(monkeypatch, "new", "n1") == (2, [["b4", "b5"]])


@pytest.mark.parametrize("path", ["move/preview", "move"])
def test_a_series_is_not_moved_to_a_list_with_chapters_left_out(client, monkeypatch, path):
    _tracked_old()
    monkeypatch.setattr(registry.adapter_classes()["new"], "chapter_notice", "Some volumes could not be loaded.",
                        raising=False)
    _open_new(client)
    r = client.post(f"/api/sources/tracked/{path}", json=BODY)
    assert r.status_code == 409 and "Some volumes could not be loaded" in r.json()["error"]["message"]
    assert [r["source"] for r in store.list_tracked_series()] == ["old"]


def test_a_column_added_later_survives_a_move_and_an_undo(client):
    _tracked_old()
    with store.connect() as conn:
        conn.execute("ALTER TABLE tracked_series ADD COLUMN later_setting TEXT NOT NULL DEFAULT 'x'")
        conn.execute("UPDATE tracked_series SET later_setting='mine'")
    _open_new(client)
    done = _move(client)
    assert store.list_tracked_series()[0]["later_setting"] == "mine"
    assert _undo(client, done["migration_id"]).status_code == 200
    assert store.list_tracked_series()[0]["later_setting"] == "mine"


def test_the_old_sites_back_off_does_not_delay_the_new_site(client):
    _tracked_old()
    store.mark_checked("old", "o1", error="down", failed=True)
    _open_new(client)
    done = _move(client)
    (row,) = store.list_tracked_series()
    assert (row["check_failures"], row["next_check_at"], row["last_check_error"]) == (0, None, None)
    assert _undo(client, done["migration_id"]).status_code == 200
    assert store.list_tracked_series()[0]["check_failures"] == 1


def test_undo_keeps_a_download_switch_changed_since_the_move(client):
    _tracked_old()
    store.set_tracked_save("old", "o1", True)
    with store.connect() as conn:
        store.put_save_pending(conn, "old", "o1", ["a3"])
    store.set_tracked_auto_import("old", "o1", True)
    _open_new(client)
    done = _move(client)
    store.set_tracked_save("new", "n1", False)
    store.set_tracked_auto_import("new", "n1", False)
    assert _undo(client, done["migration_id"]).status_code == 200
    (row,) = store.list_tracked_series()
    assert (row["save_cbz"], row["auto_import"], row["save_pending"]) == (0, 0, "[]")


@pytest.mark.parametrize("change,reason", [
    (lambda did: store.set_tracked_drama("new", "n1", None), "CHANGED"),
    (lambda did: store.untrack_series("new", "n1"), "GONE"),
    (lambda did: store.unfollow_series("new", "n1", 0), "GONE"),
    (lambda did: store.track_series("old", "o1", "Again"), "TAKEN"),
    (lambda did: store.unlink_all_dramas(), "EXPIRED"),
])
def test_undo_is_refused_once_things_changed(client, change, reason):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    _open_new(client)
    done = _move(client)
    change(did)
    before = _dump(*SERIES_ROWS)
    assert _migrations(client)[0]["can_undo"] is False
    r = _undo(client, done["migration_id"])
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == reason
    assert _dump(*SERIES_ROWS) == before


def test_only_the_latest_move_can_be_undone_until_it_is_undone_itself(client):
    _tracked_old()
    _open_new(client)
    first = _move(client)
    LISTINGS[("old", "o9")] = LISTINGS[("old", "o1")]
    _open_new(client, "old", "o9")
    second = _move(client, source="new", series_id="n1", new_source="old", new_series_id="o9")
    assert [m["can_undo"] for m in _migrations(client)] == [True, False]
    r = _undo(client, first["migration_id"])
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "AGAIN"
    assert _undo(client, second["migration_id"]).status_code == 200
    assert _undo(client, first["migration_id"]).status_code == 200
    assert [r["series_id"] for r in store.list_tracked_series()] == ["o1"]


def test_undo_is_offered_for_thirty_days_and_fifty_moves_are_kept(client, monkeypatch):
    _tracked_old()
    _open_new(client)
    done = _move(client)
    with store.connect() as conn:
        conn.execute("UPDATE series_migrations SET moved_at = moved_at - ?", (31 * 24 * 3600,))
    assert _migrations(client)[0]["can_undo"] is False
    assert _undo(client, done["migration_id"]).status_code == 409
    for i in range(store.MAX_MOVES):
        assert isinstance(store.record_saved_move(("Old", f"S [{i}]"), "new", f"x{i}", "S"), int)
    moves = store.list_moves()
    assert len(moves) == store.MAX_MOVES and done["migration_id"] not in {m["id"] for m in moves}


def test_a_failed_undo_changes_nothing(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    _open_new(client)
    done = _move(client)
    before = _dump(*SERIES_ROWS, "series_migrations")
    with store.connect() as conn:
        conn.execute("CREATE TRIGGER stop BEFORE UPDATE ON series_migrations "
                     "BEGIN SELECT RAISE(ABORT, 'disk'); END")
    assert _undo(client, done["migration_id"]).status_code >= 500
    with store.connect() as conn:
        conn.execute("DROP TRIGGER stop")
    assert _dump(*SERIES_ROWS, "series_migrations") == before


@pytest.mark.parametrize("job", ["sources_save", "sources_chapter_check", "sourceimport_{did}"])
def test_move_and_undo_wait_for_a_running_save_check_or_import(client, job):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    _open_new(client)
    job = job.format(did=did)
    db.save_job_record(job, "running")
    assert client.post("/api/sources/tracked/move", json=BODY).status_code == 409
    db.save_job_record(job, "done")
    done = _move(client)
    db.save_job_record(job, "running")
    r = _undo(client, done["migration_id"])
    assert r.status_code == 409 and "running" in r.json()["error"]["message"]
    db.save_job_record(job, "done")
    assert store.claim_check_cycle(__import__("time").time(), 3600) is not None
    assert store.undo_move(done["migration_id"], 3600) == "busy"
    assert [r["series_id"] for r in store.list_tracked_series()] == ["n1"]


def test_new_chapters_marked_as_seen_are_known_but_not_imported(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    store.record_import_retry("old", "o1", did, [("a3", "第3话", "failed", "x")])
    LISTINGS[("new", "n1")].append(("b3", "Chapter 3"))
    _open_new(client)
    _move(client, mark_new_seen=True)
    # Chapter 3 is still owed to the title, so it stays unknown and is announced.
    assert store.known_chapter_ids("new", "n1") == {"b1", "b2", "b4", "b5"}
    assert store.imported_chapter_ids("new", "n1", did) == {"b1", "b2"}


def test_preview_suggests_announcing_only_a_good_match_with_few_new_chapters(client):
    def preview(old, new):
        LISTINGS[("old", "o1")] = [(f"a{i}", t) for i, t in enumerate(old)]
        LISTINGS[("new", "n1")] = [(f"b{i}", t) for i, t in enumerate(new)]
        store.untrack_series("old", "o1")
        sources_list_cache.clear()
        _tracked_old(imported=())
        _open_new(client)
        r = client.post("/api/sources/tracked/move/preview", json=BODY)
        assert r.status_code == 200, r.text
        return r.json()

    def ch(*numbers):
        return [f"Chapter {n}" for n in numbers]
    p = preview(ch(*range(1, 11)), ch(*range(1, 9), *range(11, 31)))
    assert (p["match_ratio"], p["mark_new_seen_default"], p["ambiguous"], p["warnings"]) == (0.8, False, 0, [])
    p = preview(ch(*range(1, 11)), ch(*range(1, 32)))
    assert (len(p["matched"]), len(p["new"]), p["mark_new_seen_default"]) == (10, 21, True), p
    p = preview(ch(*range(1, 11)), ch(*range(1, 8)))
    assert p["match_ratio"] == 0.7 and p["mark_new_seen_default"] is True and len(p["warnings"]) == 1
    p = preview(ch(1, 2, 3, 4, 5, 6, 7, 8, 9, 10), ch(1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10))
    assert p["ambiguous"] == 2 and "share their number" in p["warnings"][0] and len(p["matched"]) == 9
    assert preview([], ch(1))["mark_new_seen_default"] is True


# ---------------------------------------------------------------------------
# Save folders
# ---------------------------------------------------------------------------

@pytest.fixture
def root(tmp_path, monkeypatch):
    path = str(tmp_path / "saves")
    monkeypatch.setattr(saves, "default_root", lambda: path)
    monkeypatch.setattr(registry, "is_enabled", lambda name: True)
    return path


def _cbz(root, *names):
    path = os.path.join(root, *names) + ".cbz"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("001.png", png(20, 30))


def _save(ids, owner=None):
    cls = registry.adapter_classes()["new"]
    cls.get_pages = lambda self, ch: [PageRef("new", ch.chapter_id, 0, f"{HOST}/p")]
    cls.download_page = lambda self, page: (png(20, 30), ".png")
    rows, _ = saves.save_series_chapters(cls(), "new", "n1", ids, owner_user_id=owner)
    return [r["outcome"] for r in rows]


def _files(root):
    return sorted(os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/")
                  for d, _, names in os.walk(root) for f in names)


def test_a_moved_series_saves_beside_its_old_files(client, root):
    _tracked_old()
    # The site's title when it was saved, which need not be the tracked title.
    _cbz(root, "Old", "Site title [o1]", "0001 第1话")
    _open_new(client)
    assert client.post("/api/sources/tracked/move/preview", json=BODY).json()["save_folder"] == "adopt"
    done = _move(client)
    assert _save(["b1", "b2"]) == ["skipped", "saved"]
    assert _files(root) == ["Old/Site title [o1]/0001 第1话.cbz", "Old/Site title [o1]/0002 Chapter 2.cbz"]
    assert _undo(client, done["migration_id"]).status_code == 200
    assert store.save_folder("new", "n1") is None
    assert len(_files(root)) == 2


def test_a_folder_the_new_series_already_has_is_kept_apart(client, root):
    _tracked_old()
    _cbz(root, "Old", "Series T [o1]", "0001 第1话")
    _cbz(root, "New", "Series T [n1]", "0002 Chapter 2")
    _open_new(client)
    p = client.post("/api/sources/tracked/move/preview", json=BODY).json()
    assert p["save_folder"] == "separate" and "two folders" in p["warnings"][-1]
    _move(client)
    assert store.save_folder("new", "n1") is None
    assert _save(["b1"]) == ["saved"]
    assert "New/Series T [n1]/0001 Chapter 1.cbz" in _files(root)


@pytest.mark.parametrize("names", [
    ("..", "x"), ("Old", ".."), ("Old", "../../etc"), ("/etc", "x"), ("Old", "C:x"), ("Old", ""),
    ("Old", ".hidden"), ("Old", "CON"), ("Old", "a\\b"), ("Old", "dots. "), ("Old", "x" * 256),
])
def test_a_crafted_folder_row_is_never_used(client, root, tmp_path, names):
    with store.connect() as conn:
        conn.execute("INSERT INTO series_save_folders VALUES('new', 'n1', 0, ?, ?)", names)
    assert saves.checked_folder(root, names) is None
    assert _save(["b1"]) == ["saved"]
    assert _files(str(tmp_path)) == ["saves/New/Series T [n1]/0001 Chapter 1.cbz"]


def test_a_folder_link_out_of_the_save_folder_is_never_used(client, root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    os.makedirs(os.path.join(root, "Old"))
    try:
        os.symlink(outside, os.path.join(root, "Old", "Link [o1]"))
    except OSError:
        pytest.skip("this PC can't make links")
    assert saves.checked_folder(root, ("Old", "Link [o1]")) is None


def _saved_body(**extra):
    return {"source_dir": "Gone Site", "series_dir": "Lost Series [z9]", "new_source": "new",
            "new_series_id": "n1", **extra}


def test_a_saved_series_moves_without_downloading(client, root):
    _cbz(root, "Gone Site", "Lost Series [z9]", "0001 第1话")
    _cbz(root, "Gone Site", "Lost Series [z9]", "0002 番外")
    r = client.post("/api/sources/saved/move", json=_saved_body())
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "SERIES_NOT_LOADED"
    _open_new(client)
    r = client.post("/api/sources/saved/move/preview", json=_saved_body())
    assert r.status_code == 200 and root not in r.text
    p = r.json()
    assert [c["title"] for c in p["matched"]] == ["Chapter 1"]
    assert [c["title"] for c in p["only_old"]] == ["番外"]
    assert [c["title"] for c in p["new"]] == ["Chapter 2", "Chapter 4", "Chapter 5"]
    r = client.post("/api/sources/saved/move", json=_saved_body())
    assert r.status_code == 200 and r.json()["pairs"] == []
    assert len(_files(root)) == 2
    assert client.post("/api/sources/saved/move", json=_saved_body()).status_code == 422   # already here
    (m,) = _migrations(client)
    assert (m["kind"], m["old_source"], m["new_source"], m["can_undo"]) == ("saved", "Gone Site", "new", True)
    assert _save(["b1", "b2"]) == ["skipped", "saved"]
    assert "Gone Site/Lost Series [z9]/0002 Chapter 2.cbz" in _files(root)
    assert _undo(client, m["id"]).status_code == 200
    assert store.save_folder("new", "n1") is None and len(_files(root)) == 3


def test_a_series_is_not_moved_while_the_save_drive_is_unplugged(client, root, tmp_path):
    drive, away = tmp_path / "USB", tmp_path / "away"
    drive.mkdir()
    assert client.post("/api/saved-comics/folder", json={"folder": str(drive)}).status_code == 200
    _tracked_old()
    _cbz(str(drive), "Old", "Series T [o1]", "0001 第1话")
    _cbz(root, "Gone Site", "Lost Series [z9]", "0001 第1话")      # in the default folder, from before
    _open_new(client)
    drive.rename(away)
    for path, body in (("tracked", BODY), ("saved", _saved_body())):
        for step in ("move/preview", "move"):
            r = client.post(f"/api/sources/{path}/{step}", json=body)
            assert r.status_code == 409 and "save folder" in r.text and str(drive) not in r.text
    assert _migrations(client) == [] and store.save_folder("new", "n1") is None
    away.rename(drive)
    assert client.post("/api/sources/tracked/move/preview", json=BODY).json()["save_folder"] == "adopt"
    _move(client)
    assert _save(["b1", "b2"]) == ["skipped", "saved"]
    assert _files(str(drive)) == ["Old/Series T [o1]/0001 第1话.cbz", "Old/Series T [o1]/0002 Chapter 2.cbz"]


def test_a_novel_moves_while_the_save_drive_is_unplugged(client, root, tmp_path):
    drive = tmp_path / "USB"
    drive.mkdir()
    client.post("/api/saved-comics/folder", json={"folder": str(drive)})
    drive.rmdir()
    _tracked_old()
    LISTINGS[("text", "t1")] = LISTINGS[("new", "n1")]
    _open_new(client, "text", "t1")
    _move(client, new_source="text", new_series_id="t1")


def test_a_saved_series_never_takes_over_another_folder(client, root):
    _cbz(root, "Gone Site", "Lost Series [z9]", "0001 第1话")
    _cbz(root, "New", "Series T [n1]", "0001 Chapter 1")
    _open_new(client)
    r = client.post("/api/sources/saved/move", json=_saved_body())
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "ALREADY_SAVED"
    for bad in ({"series_dir": "../.."}, {"source_dir": "a/b"}, {"series_dir": ".x"}):
        assert client.post("/api/sources/saved/move", json=_saved_body(**bad)).status_code == 422
    assert client.post("/api/sources/saved/move",
                       json=_saved_body(series_dir="Nothing here")).status_code == 404
    assert _migrations(client) == []


def test_a_member_cannot_move_or_undo_what_is_someone_elses(client, root):
    c = TestClient(create_app(ApiSettings(auth_mode="on")), base_url="https://baihe.example.com",
                   raise_server_exceptions=False)
    mine, other = (auth_service.add_user(f"{n}@example.com") for n in ("a", "b"))
    for user in (mine, other):
        auth_service.grant_permission(user["id"], "sources.import")

    def hdrs(user):
        s = auth_service.create_session(user["id"])
        return {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}",
                api_auth.CSRF_HEADER: s["csrf_token"]}
    a, b = hdrs(mine), hdrs(other)
    _open_new(client)
    store.track_series("old", "o1", "Old title", linked_by_user_id=mine["id"])
    _cbz(root, "Old", "Series T [o1]", "0001 第1话")       # the PC owner's: not a's to adopt
    _cbz(root, "Gone Site", "Lost Series [z9]", "0001 第1话")
    saves.record_saved_by("Gone Site", "Lost Series [z9]", mine["id"])

    assert c.post("/api/sources/saved/move/preview", json=_saved_body(), headers=b).status_code == 404
    assert c.post("/api/sources/saved/move", json=_saved_body(), headers=b).status_code == 404
    assert c.post("/api/sources/tracked/move", json=BODY, headers=b).status_code == 404
    assert c.post("/api/sources/tracked/move/preview", json=BODY,
                  headers=a).json()["save_folder"] == "none"
    done = c.post("/api/sources/tracked/move", json=BODY, headers=a)
    assert done.status_code == 200 and store.save_folder("new", "n1", mine["id"]) is None
    saved = c.post("/api/sources/saved/move", json=_saved_body(), headers=a)
    assert saved.status_code == 200, saved.text

    listed = lambda h: c.get("/api/sources/tracked/migrations", headers=h).json()  # noqa: E731
    assert [(m["kind"], m["can_undo"]) for m in listed(a)] == [("saved", True), ("tracked", True)]
    assert listed(b) == []
    for move in (done.json(), saved.json()):
        path = f"/api/sources/tracked/migrations/{move['migration_id']}/undo"
        assert c.post(path).status_code == 401
        assert c.post(path, headers=b).status_code == 404
    # Once someone else tracks the series too, undoing its move is an admin's call.
    store.follow_series("new", "n1", other["id"])
    assert _undo_as(c, a, done.json()).status_code == 409
    store.unfollow_series("new", "n1", other["id"])
    assert _undo_as(c, a, saved.json()).status_code == 200
    assert _undo_as(c, a, done.json()).status_code == 200


def _member(user_id):
    return {"user_id": user_id, "is_admin": False, "is_local_owner": False}


def test_an_undo_never_pairs_the_pc_owners_link_with_a_members_switch(client):
    """A series no account linked downloads with the PC owner's browser sign-in."""
    did = db.create_drama(title_en="Shared", media_type="manhua")
    member = _member(auth_service.add_user("a@example.com")["id"])
    store.track_series("old", "o1", "Old title", "", did, follower_id=member["user_id"])
    store.set_tracked_auto_import("old", "o1", False)   # or the member could not move it
    _open_new(client)
    done = moves.move_tracked("old", "o1", "new", "n1", member)
    tracking.set_tracked_drama("new", "n1", None, member)
    tracking.set_tracked_drama("new", "n1", did, member)
    tracking.set_tracked_auto_import("new", "n1", True, member)
    moves.undo_move(done["migration_id"], member)
    (row,) = store.list_tracked_series()
    assert (row["series_id"], row["auto_import"], row["linked_by_user_id"]) == ("o1", 1, member["user_id"])


@pytest.mark.parametrize("own_switch,global_switch,save_cbz,refused", [
    (True, False, False, True), (None, True, False, True), (None, False, False, True),
    (False, True, False, False), (False, False, True, True)])
def test_a_member_cannot_move_a_series_that_fetches_with_the_pc_owners_sign_in(
        client, own_switch, global_switch, save_cbz, refused):
    """The member picks the new series, so the next check would fetch it signed in as the PC
    owner. A series following the global switch counts even while that is off: the owner turning
    it on later says nothing about this series."""
    did = db.create_drama(title_en="Shared", media_type="manhua")
    member = _member(auth_service.add_user("a@example.com")["id"])
    store.track_series("old", "o1", "Old title", "", did, follower_id=member["user_id"])
    store.set_tracked_auto_import("old", "o1", own_switch)
    store.set_setting("auto_queue_new_chapters", global_switch)
    if save_cbz:
        store.set_tracked_save("old", "o1", True, by_user_id=None)
    _open_new(client)
    args = ("old", "o1", "new", "n1")
    if refused:
        for call in (moves.preview_move, moves.move_tracked):
            with pytest.raises(ConflictError, match="browser sign-in"):
                call(*args, member)
        assert [r["series_id"] for r in store.list_tracked_series()] == ["o1"]
        admin = {"user_id": None, "is_admin": True, "is_local_owner": True}
        assert moves.preview_move(*args, admin)["series_id"] == "n1"
        moves.move_tracked(*args)
    else:
        moves.preview_move(*args, member)
        moves.move_tracked(*args, member)
    assert [r["series_id"] for r in store.list_tracked_series()] == ["n1"]


def test_the_owners_sign_in_never_imports_a_series_a_member_moved_to(client, monkeypatch):
    did = db.create_drama(title_en="Shared", media_type="manhua")
    member = _member(auth_service.add_user("a@example.com")["id"])
    store.track_series("old", "o1", "Old title", "", did, follower_id=member["user_id"])
    store.set_tracked_auto_import("old", "o1", True)
    _open_new(client)
    imports = []
    monkeypatch.setattr("sources.pipeline.start_import",
                        lambda source, series_id, *a, allow_browser, **kw:
                        imports.append((source, series_id, allow_browser)) or True)
    with contextlib.suppress(ConflictError):
        moves.move_tracked("old", "o1", "new", "n1", member)
    LISTINGS[("old", "o1")].append(("a5", "第5话"))
    chapter_check_service.run_check_cycle()
    assert imports == [("old", "o1", True)]      # still the series the PC owner linked


def test_a_member_cannot_move_an_owner_linked_series_by_saving_it_themselves(client):
    """Saving turned off at the PC later would bring the owner's sign-in back."""
    did = db.create_drama(title_en="Shared", media_type="manhua")
    member = _member(auth_service.add_user("a@example.com")["id"])
    store.track_series("old", "o1", "Old title", "", did, follower_id=member["user_id"])
    store.set_tracked_auto_import("old", "o1", True)
    tracking.set_tracked_save("old", "o1", True, member)
    _open_new(client)
    with pytest.raises(ConflictError, match="browser sign-in"):
        moves.move_tracked("old", "o1", "new", "n1", member)


def test_a_member_cannot_turn_import_back_on_after_a_move_by_saving_the_series(client):
    did = db.create_drama(title_en="Shared", media_type="manhua")
    member = _member(auth_service.add_user("a@example.com")["id"])
    store.track_series("old", "o1", "Old title", "", did, follower_id=member["user_id"])
    tracking.set_tracked_auto_import("old", "o1", False, member)
    _open_new(client)
    moves.move_tracked("old", "o1", "new", "n1", member)
    tracking.set_tracked_save("new", "n1", True, member)
    for choice in (True, None):
        with pytest.raises(ConflictError, match="browser sign-in"):
            tracking.set_tracked_auto_import("new", "n1", choice, member)


def test_a_member_still_moves_a_series_whose_title_was_deleted(client):
    did = db.create_drama(title_en="Gone", media_type="manhua")
    member = _member(auth_service.add_user("a@example.com")["id"])
    store.track_series("old", "o1", "Old title", "", did, follower_id=member["user_id"])
    store.set_tracked_auto_import("old", "o1", True)
    db.delete_drama(did)
    _open_new(client)
    moves.move_tracked("old", "o1", "new", "n1", member)
    (row,) = store.list_tracked_series()
    assert (row["series_id"], row["drama_id"]) == ("n1", None)


@pytest.mark.parametrize("linked", [True, False])
def test_a_member_still_moves_series_the_owners_sign_in_never_fetches(client, linked):
    """One they linked themselves, and one that feeds no title and saves nothing."""
    member = _member(auth_service.add_user("a@example.com")["id"])
    did = db.create_drama(title_en="Mine", media_type="manhua") if linked else None
    store.track_series("old", "o1", "Old title", "", did, follower_id=member["user_id"],
                       linked_by_user_id=member["user_id"] if linked else None)
    store.set_tracked_auto_import("old", "o1", True)
    _open_new(client)
    done = moves.move_tracked("old", "o1", "new", "n1", member)
    moves.undo_move(done["migration_id"], member)
    assert [r["series_id"] for r in store.list_tracked_series()] == ["o1"]


def test_a_member_cannot_undo_onto_a_series_the_owners_sign_in_would_fetch(client):
    """The series going back is one the member may have picked, and the link is the owner's by now."""
    did = db.create_drama(title_en="Shared", media_type="manhua")
    member = _member(auth_service.add_user("a@example.com")["id"])
    store.track_series("old", "o1", "Old title", "", did, follower_id=member["user_id"],
                       linked_by_user_id=member["user_id"])
    _open_new(client)
    move_id = moves.move_tracked("old", "o1", "new", "n1", member)["migration_id"]
    tracking.set_tracked_drama("new", "n1", None)
    tracking.set_tracked_drama("new", "n1", did)
    tracking.set_tracked_auto_import("new", "n1", True)
    assert [m["can_undo"] for m in moves.list_migrations(member)] == [False]
    with pytest.raises(ConflictError, match="browser sign-in"):
        moves.undo_move(move_id, member)
    assert [m["can_undo"] for m in moves.list_migrations()] == [True]
    moves.undo_move(move_id)
    assert [r["series_id"] for r in store.list_tracked_series()] == ["o1"]


def test_one_persons_folder_choice_does_not_redirect_anyone_else(client, root):
    a, b = (auth_service.add_user(f"{n}@example.com")["id"] for n in ("a", "b"))
    _cbz(root, "Gone Site", "Lost Series [z9]", "0001 第1话")
    saves.record_saved_by("Gone Site", "Lost Series [z9]", a)
    _open_new(client)
    lost = ("Gone Site", "Lost Series [z9]")
    moves.move_saved(*lost, "new", "n1", _member(a))
    assert _save(["b2"]) == ["saved"] and _save(["b1"], owner=b) == ["saved"]
    assert "New/Series T [n1]/0002 Chapter 2.cbz" in _files(root)
    assert saves.series_saved_by(b) == {("New", "Series T [n1]")}
    assert _save(["b1"], owner=a) == ["skipped"]


def test_a_folder_chosen_at_the_pc_holds_only_for_members_who_could_read_it(client, root):
    a, b = (auth_service.add_user(f"{n}@example.com")["id"] for n in ("a", "b"))
    _cbz(root, "Gone Site", "Lost Series [z9]", "0001 第1话")
    saves.record_saved_by("Gone Site", "Lost Series [z9]", a)
    _open_new(client)
    moves.move_saved("Gone Site", "Lost Series [z9]", "new", "n1")
    assert _save(["b1"], owner=a) == ["skipped"]
    assert _save(["b1"], owner=b) == ["saved"]
    assert saves.series_saved_by(b) == {("New", "Series T [n1]")}


def test_people_who_share_a_folder_only_see_and_undo_their_own_move_of_it(client, root):
    a, b = (auth_service.add_user(f"{n}@example.com")["id"] for n in ("a", "b"))
    lost = ("Gone Site", "Lost Series [z9]")
    _cbz(root, *lost, "0001 第1话")
    for user in (a, b):
        saves.record_saved_by(*lost, user)
    _open_new(client)
    by_a = moves.move_saved(*lost, "new", "n1", _member(a))["migration_id"]
    by_owner = moves.move_saved(*lost, "new", "n1")["migration_id"]
    assert moves.list_migrations(_member(b)) == []
    for move_id in (by_owner, by_a):
        with pytest.raises(NotFoundError):
            moves.undo_move(move_id, _member(b))
    with pytest.raises(NotFoundError):
        moves.undo_move(by_owner, _member(a))
    # The owner's later move of the folder doesn't stand in the way of a undoing theirs.
    assert [(m["id"], m["can_undo"]) for m in moves.list_migrations(_member(a))] == [(by_a, True)]
    moves.undo_move(by_a, _member(a))
    assert [(m["id"], m["can_undo"]) for m in moves.list_migrations()] == [(by_owner, True), (by_a, False)]
    assert _save(["b1"]) == ["skipped"]


def test_an_undone_move_is_not_shown_to_whoever_tracks_the_series_next(client):
    _tracked_old()
    _open_new(client)
    assert _undo(client, _move(client)["migration_id"]).status_code == 200
    store.untrack_series("old", "o1")
    store.track_series("old", "o1", "Old title", follower_id=9)
    assert store.list_moves() == []


def test_the_guest_profile_neither_sees_nor_makes_saved_moves(client, root, monkeypatch):
    _cbz(root, "Gone Site", "Lost Series [z9]", "0001 第1话")
    _open_new(client)
    done = moves.move_saved("Gone Site", "Lost Series [z9]", "new", "n1")
    monkeypatch.setattr(ownership_service, "guest_view", lambda principal: True)
    assert moves.list_migrations() == []
    with pytest.raises(NotFoundError):
        moves.undo_move(done["migration_id"])
    with pytest.raises(NotFoundError):
        moves.preview_saved_move("Gone Site", "Lost Series [z9]", "new", "n1")


def test_tracking_a_series_afresh_is_not_tied_to_an_earlier_move_there(client):
    _tracked_old()
    _open_new(client)
    first = _move(client)
    LISTINGS[("old", "o9")] = LISTINGS[("old", "o1")]
    _open_new(client, "old", "o9")
    _move(client, source="new", series_id="n1", new_source="old", new_series_id="o9")
    store.untrack_series("old", "o9")
    store.track_series("new", "n1", "Someone else's", follower_id=9)
    assert first["migration_id"] not in {m["id"] for m in store.list_moves()}
    assert _undo(client, first["migration_id"]).status_code == 404
    assert store.followers() == {("new", "n1"): {9}}


def test_one_accounts_moves_do_not_push_out_anothers(client):
    kept = store.record_saved_move(("Old", "S [1]"), "new", "x", "S", 5)
    for i in range(51):
        store.record_saved_move(("Old", "T [1]"), "new", f"y{i}", "T", 6)
    listed = [m["id"] for m in store.list_moves()]
    assert kept in listed and len(listed) == 51


def test_moving_back_and_undoing_both_moves_keeps_the_notices(client):
    _tracked_old()
    store.record_new_chapters("old", "o1", [ChapterInfo("old", "o1", "a5", "第5话", "")])
    before = _dump(*SERIES_ROWS)
    _open_new(client)
    first = _move(client)
    _open_new(client, "old", "o1")
    second = _move(client, source="new", series_id="n1", new_source="old", new_series_id="o1")
    assert _undo(client, second["migration_id"]).status_code == 200
    assert _undo(client, first["migration_id"]).status_code == 200
    assert _dump(*SERIES_ROWS) == before


def test_a_chapter_owed_a_cbz_save_is_announced_without_a_linked_title(client):
    _tracked_old()
    store.set_tracked_save("old", "o1", True)
    with store.connect() as conn:
        store.put_save_pending(conn, "old", "o1", ["a1"])
    _open_new(client)
    p = client.post("/api/sources/tracked/move/preview", json=BODY).json()
    assert "Chapter 1" in [c["title"] for c in p["new"]] and "not imported or saved" in "".join(p["warnings"])
    _move(client)
    assert store.known_chapter_ids("new", "n1") == {"b2"}


def test_a_running_check_is_refused_before_the_chapters_are_compared(client, monkeypatch):
    _tracked_old()
    _open_new(client)
    db.save_job_record("sources_chapter_check", "running")

    def planned(*args):
        raise AssertionError("compared while a check could still change the chapters")
    monkeypatch.setattr(moves, "_move_plan", planned)
    monkeypatch.setattr(moves, "_saved_plan", planned)
    assert client.post("/api/sources/tracked/move", json=BODY).status_code == 409
    assert client.post("/api/sources/saved/move", json=_saved_body()).status_code == 409


def test_someone_who_stopped_tracking_since_the_move_is_not_brought_back(client):
    _tracked_old()
    store.follow_series("old", "o1", 7)
    _open_new(client)
    done = _move(client)
    store.unfollow_series("new", "n1", 7)
    assert _undo(client, done["migration_id"]).status_code == 200
    assert store.followers() == {("old", "o1"): {0}}


def _undo_as(c, headers, move):
    return c.post(f"/api/sources/tracked/migrations/{move['migration_id']}/undo", headers=headers)


def test_a_move_stops_listing_the_old_sites_retry_rows_on_the_title(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    store.record_import_retry("old", "o1", did, [("a3", "第3话", "failed", "x"),
                                                 ("a5", "第5话", "needs_ai", "layout")])

    def listed():
        return [(r["chapter_id"], r["status"]) for r in sources_import_service.get_import_state("old", "o1", did)["retry"]]

    before, rows = listed(), _dump("import_retry")
    _open_new(client)
    done = _move(client)
    assert listed() == []
    # The rows stay as history: an undo, or the old series tracked for the title again, lists them.
    assert len(_dump("import_retry")["import_retry"]) == 2
    assert _undo(client, done["migration_id"]).status_code == 200
    assert listed() == before and _dump("import_retry") == rows


def test_retry_rows_show_again_for_the_old_series_tracked_again_or_retried_since(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    store.record_import_retry("old", "o1", did, [("a3", "第3话", "failed", "x")])
    _open_new(client)
    _move(client)
    _tracked_old(did)
    assert [r["status"] for r in store.import_retry_rows("old", "o1", did)] == ["failed"]
    store.untrack_series("old", "o1")
    assert store.import_retry_rows("old", "o1", did) == []
    store.record_import_retry("old", "o1", did, [("a3", "第3话", "failed", "again")])
    assert [r["error"] for r in store.import_retry_rows("old", "o1", did)] == ["again"]


def test_a_half_written_chapter_stays_listed_after_a_move(client):
    did = db.create_drama(title_en="T", media_type="manhua")
    _tracked_old(did)
    # It still blocks renaming the title's chapters, so the person has to be able to see and finish it.
    store.mark_text_in_flight("old", "o1", did, "a3", "第3话", "stopped", 100)
    _open_new(client)
    _move(client)
    assert [r["chapter_id"] for r in store.import_retry_rows("old", "o1", did)] == ["a3"]
