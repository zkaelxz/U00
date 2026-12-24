"""What the scheduled chapter check does with a tracked series whose drama
link went stale after it was made.

A tracked series' drama link is checked (ownership_service.can_edit_drama)
when it is set (sources_tracking_service.set_tracked_drama,
sources_registry_service.set_tracked), which also records who set it
(`linked_by_user_id`). The chapter check runs with no request principal;
with `auto_queue_new_chapters` on it imports into `row["drama_id"]` only
while the link owner, as an ordinary member, can still edit that drama.
These tests cover what happens when, between link time and the next cycle,
(A) the drama's owner makes it private (or the link owner is deactivated),
or (B) the drama is deleted. Fake adapters only, no network."""

import os

import pytest

import background_jobs
import db
from services import auth_service, drama_service, sources_registry_service
from services import ownership_service as own
from services import sources_move_service as moves
from services import sources_tracking_service as tracking
from sources import pipeline, registry, store
from services import chapter_check_service
from sources.base import SourceAdapter
from sources.http import PacingPolicy
from sources.models import ChapterInfo, PageRef, SourceError
from tests.sources_helpers import ScriptedTransport, png
from tests.job_helpers import wait_for_job

HOST = "https://fake.invalid"
SERIES = "s1"


def _chapters(name):
    return [ChapterInfo(name, SERIES, cid, f"Chapter {cid}", f"{HOST}/c/{cid}")
            for cid in ("c1", "c2", "c3")]


def _make(name, comic=False):
    """A fake novel (or comic) adapter: three chapters, no network. `calls`
    records every chapter it fetched."""
    calls = []

    class Fake(SourceAdapter):
        pass

    Fake.name = name
    Fake.display_name = name.title()

    def __init__(self, client=None, **kw):
        kw.setdefault("transport", ScriptedTransport({}))
        kw["policy"] = PacingPolicy(min_delay=0.0, max_delay=0.0, session_break_min_requests=0)
        SourceAdapter.__init__(self, client, **kw)

    def get_chapters(self, series_id):
        return _chapters(name)

    def get_chapter_text(self, ch):
        calls.append(ch.chapter_id)
        return f"imported text of {ch.chapter_id} " * 10

    def get_pages(self, ch):
        calls.append(ch.chapter_id)
        return [PageRef(name, ch.chapter_id, i, f"{HOST}/p/{i}") for i in range(2)]

    def download_page(self, page):
        return png(20, 30, seed=page.index), ".png"

    Fake.__init__ = __init__
    Fake.get_chapters = get_chapters
    if comic:
        Fake.get_pages = get_pages
        Fake.download_page = download_page
    else:
        Fake.get_chapter_text = get_chapter_text
    Fake.calls = calls
    return Fake


def _p(uid):
    return {"user_id": uid, "is_admin": False, "is_local_owner": False,
            "admin_override": False}


def _user(email, is_admin=False):
    """A user holding sources.import, the permission a tracked link needs."""
    uid = db.auth_create_user(email, is_admin=is_admin)
    db.auth_grant_permission(uid, "sources.import")
    return uid


@pytest.fixture
def env(isolated_db, monkeypatch):
    classes = {}
    monkeypatch.setattr(registry, "adapter_classes", lambda: dict(classes))
    store.set_setting("auto_queue_new_chapters", True)
    yield classes
    for jid in list(background_jobs.list_all_jobs()):
        if str(jid).startswith(("sources_", "sourceimport_")):
            wait_for_job(jid, missing_ok=True)
            background_jobs.clear_job(jid)


def _track(source, drama_id=None, follower=0):
    """Tracks the series with only c1 known, so a check finds c2 and c3."""
    store.track_series(source, SERIES, "Series T", "", drama_id,
                       known_chapters=[c for c in _chapters(source) if c.chapter_id == "c1"],
                       follower_id=follower)


def _row(source):
    return next(r for r in store.list_tracked_series()
                if r["source"] == source and r["series_id"] == SERIES)


def _drama_folder(did):
    # Built by hand: db.drama_dir() would create the folder being checked for.
    return os.path.join(db.DRAMAS_DIR, str(did))


def _raw_path(did):
    return os.path.join(_drama_folder(did), pipeline.RAW_NOVEL_FILENAME)


def _cycle_then_wait(did):
    summary = chapter_check_service.run_check_cycle()
    st = wait_for_job(pipeline.import_job_id(did), missing_ok=True)
    return summary, st


# ---------------------------------------------------------------------------
# (A) B links a tracked series to A's shared drama; A then makes it private
# ---------------------------------------------------------------------------

@pytest.fixture
def made_private(env):
    """A owns a shared novel drama; B (who may edit it while it is shared)
    links a tracked series to it; A then makes the drama private."""
    env["alpha"] = _make("alpha")
    a = _user("a@example.com")
    b = _user("b@example.com")
    did = db.create_drama(title_en="A's novel", media_type="novel",
                          content_mode="novel_narration", owner_user_id=a, is_private=0)
    _track("alpha", follower=b)
    assert own.can_edit_drama(_p(b), did)
    tracking.set_tracked_drama("alpha", SERIES, did, principal=_p(b))
    assert _row("alpha")["drama_id"] == did
    own.set_private(_p(a), "drama", did, True)
    assert not own.can_edit_drama(_p(b), did)   # B could not make this link now
    return did


def _denied(did, env, name="alpha"):
    summary = chapter_check_service.run_check_cycle()
    wait_for_job(pipeline.import_job_id(did), missing_ok=True)
    assert summary["new"] == 2 and summary["queued"] == []
    assert summary["errors"] == {"Series T": chapter_check_service.LINK_UNAVAILABLE}
    assert env[name].calls == []
    assert not os.path.exists(_raw_path(did))
    assert store.imported_chapter_ids(name, SERIES, did) == set()
    row = _row(name)
    assert row["drama_id"] == did          # the link is kept, not cleared
    assert row["last_check_error"] == "Auto-import skipped: the linked drama is not available."


def _imports(did, env, name="alpha"):
    summary, st = _cycle_then_wait(did)
    assert summary["queued"] == ["Series T"] and summary["errors"] == {}
    assert st["status"] == "done"
    assert env[name].calls == ["c2", "c3"]
    with open(_raw_path(did), encoding="utf-8") as f:
        text = f.read()
    assert "imported text of c2" in text and "imported text of c3" in text
    assert store.imported_chapter_ids(name, SERIES, did) == {"c2", "c3"}
    assert not _row(name)["last_check_error"]


def test_desired_private_drama_gets_no_auto_import_from_another_users_link(made_private, env):
    did = made_private
    assert db.auth_get_user_by_email("b@example.com")["id"] == _row("alpha")["linked_by_user_id"]
    _denied(did, env)
    assert db.get_item_ownership("drama", did)["is_private"] == 1


@pytest.fixture
def shared_link(env):
    """A owns a shared novel drama that B links a tracked series to."""
    env["alpha"] = _make("alpha")
    a = _user("a@example.com")
    b = _user("b@example.com")
    did = db.create_drama(title_en="A's novel", media_type="novel",
                          content_mode="novel_narration", owner_user_id=a, is_private=0)
    _track("alpha", follower=b)
    tracking.set_tracked_drama("alpha", SERIES, did, principal=_p(b))
    return a, b, did


def test_link_owner_still_imports_while_the_drama_stays_shared(shared_link, env):
    _a, b, did = shared_link
    assert _row("alpha")["linked_by_user_id"] == b
    assert "sources.import" in auth_service.member_principal(b)["permissions"]
    _imports(did, env)


def test_link_owner_without_sources_import_gets_no_import(shared_link, env):
    _a, b, did = shared_link
    auth_service.revoke_permission(b, "sources.import")
    assert own.can_edit_drama(_p(b), did)     # still sees and could edit the drama
    _denied(did, env)


def test_drama_moved_into_another_users_private_series_is_denied(shared_link, env):
    a, _b, did = shared_link
    sid = db.create_series("A's private series", owner_user_id=a, is_private=True)
    own.assign_drama_series(_p(a), did, sid)
    _denied(did, env)


def test_series_made_private_is_denied(env):
    env["alpha"] = _make("alpha")
    a = _user("a@example.com")
    b = _user("b@example.com")
    sid = db.create_series("A's series", owner_user_id=a, is_private=False)
    did = db.create_drama(title_en="A's novel", media_type="novel",
                          content_mode="novel_narration", owner_user_id=a, is_private=0)
    own.assign_drama_series(_p(a), did, sid)
    _track("alpha", follower=b)
    tracking.set_tracked_drama("alpha", SERIES, did, principal=_p(b))
    own.set_private(_p(a), "series", sid, True)
    _denied(did, env)


def test_member_principal_is_least_privilege(isolated_db):
    admin = db.auth_create_user("admin@example.com", is_admin=True)
    member = _user("m@example.com")
    for uid in (admin, member):
        p = auth_service.member_principal(uid)
        assert p["user_id"] == uid
        assert p["is_admin"] is False and p["is_local_owner"] is False
        assert p["admin_override"] is False
        assert not set(p["permissions"]) & set(auth_service.ADMIN_PERMISSIONS)
    assert auth_service.member_principal(admin)["permissions"] == []
    assert auth_service.member_principal(member)["permissions"] == ["sources.import"]
    assert auth_service.member_principal(987654) is None
    auth_service.deactivate_user(member)
    assert auth_service.member_principal(member) is None


def test_set_tracked_records_the_actor_as_link_owner(env, monkeypatch):
    from services import sources_search_service as search
    b = _user("b@example.com")
    did = db.create_drama(title_en="Shared", media_type="novel",
                          content_mode="novel_narration", is_private=0)
    monkeypatch.setattr(sources_registry_service, "require_source", lambda name: None)
    result = {"kind": "series", "series_id": SERIES, "info": {"title": "Series T"},
              "chapters": [{"chapter_id": "c1", "title": "Chapter c1"}]}
    real_status = background_jobs.get_status
    monkeypatch.setattr(background_jobs, "get_status", lambda jid: (
        {"status": "done", "result": result} if jid == search.SERIES_JOB_PREFIX + "alpha"
        else real_status(jid)))
    sources_registry_service.set_tracked("alpha", SERIES, True, drama_id=did, principal=_p(b))
    assert _row("alpha")["linked_by_user_id"] == b


def test_deactivated_link_owner_gets_no_import(shared_link, env):
    _a, b, did = shared_link
    auth_service.deactivate_user(b)
    _denied(did, env)


def test_missing_link_owner_gets_no_import(shared_link, env):
    _a, _b, did = shared_link
    store.set_tracked_drama("alpha", SERIES, None)
    store.set_tracked_drama("alpha", SERIES, did, linked_by_user_id=987654)
    assert db.auth_get_user(987654) is None
    _denied(did, env)


def test_admin_link_is_checked_as_a_member(env):
    """An admin at the PC may link another user's private drama (the admin
    override); the scheduled check acts for them only as a member."""
    env["alpha"] = _make("alpha")
    a = _user("a@example.com")
    admin = _user("admin@example.com", is_admin=True)
    did = db.create_drama(title_en="A's novel", media_type="novel",
                          content_mode="novel_narration", owner_user_id=a, is_private=1)
    _track("alpha")
    pc_admin = dict(_p(admin), is_admin=True, admin_override=True)
    tracking.set_tracked_drama("alpha", SERIES, did, principal=pc_admin)
    assert _row("alpha")["linked_by_user_id"] == admin
    _denied(did, env)


def test_null_link_owner_keeps_importing(env):
    """Auth off / the PC owner made the link: no owner is stored and the
    cycle imports as before, even into a private drama."""
    env["alpha"] = _make("alpha")
    a = _user("a@example.com")
    did = db.create_drama(title_en="A's novel", media_type="novel",
                          content_mode="novel_narration", owner_user_id=a, is_private=1)
    _track("alpha")
    tracking.set_tracked_drama("alpha", SERIES, did)
    assert _row("alpha")["linked_by_user_id"] is None
    _imports(did, env)


def test_owner_linking_their_own_drama_then_making_it_private_still_imports(env):
    env["alpha"] = _make("alpha")
    a = _user("a@example.com")
    did = db.create_drama(title_en="A's novel", media_type="novel",
                          content_mode="novel_narration", owner_user_id=a, is_private=0)
    _track("alpha", follower=a)
    tracking.set_tracked_drama("alpha", SERIES, did, principal=_p(a))
    own.set_private(_p(a), "drama", did, True)
    _imports(did, env)


def test_relinking_the_same_drama_keeps_the_link_owner(shared_link, env):
    a, b, did = shared_link
    store.follow_series("alpha", SERIES, a)
    tracking.set_tracked_drama("alpha", SERIES, did, principal=_p(a))
    assert _row("alpha")["linked_by_user_id"] == b
    store.track_series("alpha", SERIES, "Series T", "", did, linked_by_user_id=a)
    assert _row("alpha")["linked_by_user_id"] == b
    other = db.create_drama(title_en="A's other", media_type="novel",
                            content_mode="novel_narration", owner_user_id=a, is_private=0)
    tracking.set_tracked_drama("alpha", SERIES, other, principal=_p(a))
    assert _row("alpha")["linked_by_user_id"] == a
    store.track_series("alpha", SERIES, "Series T", "", did, linked_by_user_id=b)
    assert _row("alpha")["linked_by_user_id"] == b


def test_link_owner_is_not_in_the_tracked_list(shared_link):
    _a, b, _did = shared_link
    for principal in (None, _p(b)):
        rows = sources_registry_service.list_tracked(principal)
        assert rows and all("linked_by_user_id" not in r for r in rows)


def test_old_sources_db_gains_the_link_owner_column(isolated_db):
    import sqlite3
    path = store.db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE tracked_series (source TEXT NOT NULL, series_id TEXT NOT "
                     "NULL, title TEXT NOT NULL, url TEXT, drama_id INTEGER, last_checked "
                     "REAL, last_check_error TEXT, PRIMARY KEY (source, series_id))")
        conn.execute("INSERT INTO tracked_series(source, series_id, title) VALUES('x', 's', 'T')")
    [row] = store.list_tracked_series()
    assert row["title"] == "T" and row["linked_by_user_id"] is None


# ---------------------------------------------------------------------------
# (B) the linked drama is deleted
# ---------------------------------------------------------------------------

def _link_then_delete(env, comic):
    name = "comic" if comic else "alpha"
    env[name] = _make(name, comic=comic)
    if comic:
        did = db.create_drama(title_en="D", media_type="manhua")
    else:
        did = db.create_drama(title_en="D", media_type="novel", content_mode="novel_narration")
    _track(name)
    tracking.set_tracked_drama(name, SERIES, did)
    db.drama_dir(did)       # the folder a real drama has, so the delete removes one
    drama_service.delete_drama(did, confirm=True, confirm_text="DELETE")
    assert db.get_drama(did) is None
    assert not os.path.exists(_drama_folder(did))
    assert _row(name)["drama_id"] == did     # deleting the drama leaves the link
    return name, did


@pytest.mark.parametrize("comic", [False, True], ids=["novel", "comic"])
def test_desired_deleted_drama_gets_no_import_and_row_reports_it(env, comic):
    name, did = _link_then_delete(env, comic=comic)
    summary = chapter_check_service.run_check_cycle()
    wait_for_job(pipeline.import_job_id(did), missing_ok=True)
    assert summary["queued"] == []
    assert env[name].calls == []
    assert not os.path.exists(_drama_folder(did))
    row = _row(name)
    assert row["drama_id"] == did          # the link is kept, not cleared
    assert row["last_check_error"] == "Auto-import skipped: the linked drama is not available."
    assert summary["errors"] == {"Series T": chapter_check_service.LINK_UNAVAILABLE}
    assert store.imported_chapter_ids(name, SERIES, did) == set()


def test_start_import_refuses_missing_drama(env):
    name, did = _link_then_delete(env, comic=False)
    assert pipeline.start_import(name, SERIES, _chapters(name), did) is False
    assert not os.path.exists(_drama_folder(did))


def test_run_import_job_refuses_missing_drama(env):
    name, did = _link_then_delete(env, comic=False)
    with pytest.raises(SourceError):
        pipeline.run_import_job(pipeline.import_job_id(did), name, _chapters(name), did)
    assert not os.path.exists(_drama_folder(did))


# ---------------------------------------------------------------------------
# A linked drama that is being deleted or cleaned up while the cycle runs
# ---------------------------------------------------------------------------

def test_a_held_drama_keeps_its_new_chapters_for_retry_and_the_cycle_goes_on(env):
    from jobs import job_launch
    env["alpha"] = _make("alpha")
    env["beta"] = _make("beta")
    held = db.create_drama(title_en="Held", media_type="novel", content_mode="novel_narration")
    free = db.create_drama(title_en="Free", media_type="novel", content_mode="novel_narration")
    for name, did, title in (("alpha", held, "Held series"), ("beta", free, "Free series")):
        store.track_series(name, SERIES, title, "", did,
                           known_chapters=[c for c in _chapters(name) if c.chapter_id == "c1"])
    with job_launch.hold_title(held, "busy"):
        summary = chapter_check_service.run_check_cycle()
    wait_for_job(pipeline.import_job_id(free), missing_ok=True)
    assert summary["queued"] == ["Free series"]
    assert "being deleted" in summary["errors"]["Held series"]
    assert env["beta"].calls == ["c2", "c3"] and env["alpha"].calls == []
    # Already announced, so a later check will not find them new: they wait
    # in the retry list instead of being lost.
    waiting = store.import_retry_rows("alpha", SERIES, held)
    assert [(r["chapter_id"], r["status"]) for r in waiting] == [("c2", "not_attempted"),
                                                                  ("c3", "not_attempted")]
    assert "being deleted" in _row("alpha")["last_check_error"]


# ---------------------------------------------------------------------------
# The browser's signed-in profile is the PC owner's: work for a member's
# series never gets the browser, even in a cycle that allows it
# ---------------------------------------------------------------------------

def _recording(name, comic=False):
    """_make's adapter, also recording `allow_browser` at each chapter fetch."""
    Base = _make(name, comic)
    seen = []

    class Rec(Base):
        if comic:
            def get_pages(self, ch):
                seen.append(self.allow_browser)
                return Base.get_pages(self, ch)
        else:
            def get_chapter_text(self, ch):
                seen.append(self.allow_browser)
                return Base.get_chapter_text(self, ch)
    Rec.seen = seen
    return Rec


def test_member_linked_series_imports_without_the_browser(shared_link, env):
    env["alpha"] = _recording("alpha")
    _a, b, did = shared_link
    assert _row("alpha")["linked_by_user_id"] == b
    summary = chapter_check_service.run_check_cycle(allow_browser=True)
    wait_for_job(pipeline.import_job_id(did), missing_ok=True)
    assert summary["queued"] == ["Series T"]
    assert env["alpha"].seen and set(env["alpha"].seen) == {False}


def test_owner_linked_series_keeps_the_browser(env):
    env["alpha"] = _recording("alpha")
    did = db.create_drama(title_en="Owner's novel", media_type="novel",
                          content_mode="novel_narration")
    _track("alpha")
    tracking.set_tracked_drama("alpha", SERIES, did, principal=None)
    assert _row("alpha")["linked_by_user_id"] is None
    summary = chapter_check_service.run_check_cycle(allow_browser=True)
    wait_for_job(pipeline.import_job_id(did), missing_ok=True)
    assert summary["queued"] == ["Series T"]
    assert env["alpha"].seen and set(env["alpha"].seen) == {True}


@pytest.mark.parametrize("saver", ["member", "owner"])
def test_cbz_save_uses_the_browser_only_for_the_pc_owner(env, saver, tmp_path):
    db.set_app_setting("comic_save", {"folder": str(tmp_path)})
    env["alpha"] = _recording("alpha", comic=True)
    b = _user("b@example.com")
    _track("alpha")
    store.set_tracked_save("alpha", SERIES, True, by_user_id=b if saver == "member" else None)
    summary = chapter_check_service.run_check_cycle(allow_browser=True)
    assert summary["saved"] == ["Series T"]
    assert env["alpha"].seen and set(env["alpha"].seen) == {saver == "owner"}


def test_member_tracked_series_saved_by_the_owner_gets_no_browser(env, tmp_path):
    db.set_app_setting("comic_save", {"folder": str(tmp_path)})
    env["alpha"] = _recording("alpha", comic=True)
    b = _user("b@example.com")
    store.track_series("alpha", SERIES, "Series T", "", None,
                       known_chapters=[c for c in _chapters("alpha") if c.chapter_id == "c1"],
                       linked_by_user_id=b)
    store.set_tracked_save("alpha", SERIES, True, by_user_id=None)
    chapter_check_service.run_check_cycle(allow_browser=True)
    assert env["alpha"].seen and set(env["alpha"].seen) == {False}


def _browser_only(name, comic=False):
    """_recording's adapter for a source that reads nothing without the browser (Fanjiao,
    Bilibili Manga)."""
    cls = _recording(name, comic)
    cls.needs_browser = True
    return cls


def test_a_browser_only_member_series_says_why_it_was_not_imported(shared_link, env):
    env["alpha"] = _browser_only("alpha")
    _a, _b, did = shared_link
    summary = chapter_check_service.run_check_cycle(allow_browser=True)
    assert summary["queued"] == [] and env["alpha"].seen == []
    error = summary["errors"]["Series T"]
    assert error.startswith("Auto-import skipped: Alpha needs the PC owner's browser")
    assert "a member linked or saves" in error
    waiting = store.import_retry_rows("alpha", SERIES, did)
    assert [(r["chapter_id"], r["status"]) for r in waiting] == [("c2", "not_attempted"),
                                                                  ("c3", "not_attempted")]
    assert "PC owner's browser" in waiting[0]["error"]


def test_a_browser_only_member_cbz_save_says_why_and_stays_pending(env, tmp_path):
    db.set_app_setting("comic_save", {"folder": str(tmp_path)})
    env["alpha"] = _browser_only("alpha", comic=True)
    b = _user("b@example.com")
    _track("alpha")
    store.set_tracked_save("alpha", SERIES, True, by_user_id=b)
    summary = chapter_check_service.run_check_cycle(allow_browser=True)
    assert summary["saved"] == [] and env["alpha"].seen == []
    assert summary["errors"]["Series T"].startswith("Saving as CBZ: Alpha needs the PC owner's browser")
    assert store.save_pending_ids(_row("alpha")) == ["c2", "c3"]


def test_a_member_cannot_track_more_series_than_the_limit_but_the_owner_can(env, monkeypatch):
    from lib.errors import ConflictError
    env["alpha"] = _make("alpha")
    b = _user("b@example.com")
    monkeypatch.setattr(sources_registry_service, "MEMBER_TRACKED_LIMIT", 2)
    for n in range(2):
        store.track_series("alpha", f"own{n}", "Series", "", None, linked_by_user_id=b)
    with pytest.raises(ConflictError) as err:
        sources_registry_service.set_tracked("alpha", "one-too-many", True, principal=_p(b))
    assert "already tracking 2 series" in err.value.message
    # The owner (no account) is never counted, so the cap is not what refuses them.
    with pytest.raises(ConflictError) as owner_err:
        sources_registry_service.set_tracked("alpha", "one-too-many", True, principal=None)
    assert "already tracking" not in owner_err.value.message


def test_tracking_an_already_tracked_series_keeps_its_link_and_new_chapters(env, monkeypatch):
    from services import sources_search_service as search
    did = db.create_drama(title_en="Linked", media_type="novel",
                          content_mode="novel_narration", is_private=0)
    _track("alpha", drama_id=did)
    monkeypatch.setattr(sources_registry_service, "require_source", lambda name: None)
    result = {"kind": "series", "series_id": SERIES, "info": {"title": "Series T"},
              "chapters": [{"chapter_id": c, "title": c} for c in ("c1", "c2", "c3")]}
    real_status = background_jobs.get_status
    monkeypatch.setattr(background_jobs, "get_status", lambda jid: (
        {"status": "done", "result": result} if jid == search.SERIES_JOB_PREFIX + "alpha"
        else real_status(jid)))
    sources_registry_service.set_tracked("alpha", SERIES, True, principal=None)
    assert _row("alpha")["drama_id"] == did
    # c2 and c3 came out after the last check: still new, so the next check announces them.
    assert {c["chapter_id"] for c in store.known_chapters("alpha", SERIES)} == {"c1"}


# ---------------------------------------------------------------------------
# Each person's tracked series stay theirs
# ---------------------------------------------------------------------------

@pytest.fixture
def two_members(env, monkeypatch):
    env["alpha"] = _make("alpha")
    monkeypatch.setattr(sources_registry_service, "require_source", lambda name: env["alpha"])
    monkeypatch.setattr(tracking, "require_source", lambda name: env["alpha"])
    a, b = _user("a@example.com"), _user("b@example.com")
    store.track_series("alpha", "a1", "A's series", "", None, linked_by_user_id=a)
    store.track_series("alpha", "b1", "B's series", "", None, linked_by_user_id=b)
    store.track_series("alpha", "pc1", "PC series", "", None)
    return a, b


def _seen(principal):
    return {r["series_id"] for r in sources_registry_service.list_tracked(principal)}


def test_a_member_sees_only_the_series_they_track(two_members):
    a, b = two_members
    admin = _user("admin@example.com", is_admin=True)
    assert _seen(_p(a)) == {"a1"} and _seen(_p(b)) == {"b1"}
    assert _seen(None) == _seen({**_p(admin), "is_admin": True}) == {"a1", "b1", "pc1"}


def test_new_chapter_notices_and_badges_go_only_to_the_series_followers(two_members):
    a, b = two_members
    did = db.create_drama(title_en="Shared", media_type="novel", content_mode="novel_narration",
                          owner_user_id=a, is_private=0)
    store.set_tracked_drama("alpha", "a1", did, linked_by_user_id=a)
    for sid in ("a1", "b1", "pc1"):
        store.record_new_chapters("alpha", sid, [_chapters("alpha")[1]])

    def notices(principal):
        return {n["series_id"] for n in sources_registry_service.list_notifications(
            False, (principal or {}).get("user_id") or 0, principal)}
    assert notices(_p(a)) == {"a1"} and notices(_p(b)) == {"b1"}
    assert notices(None) == {"a1", "b1", "pc1"}
    from lib.errors import NotFoundError
    a_notice = next(n["id"] for n in store.list_notifications() if n["series_id"] == "a1")
    with pytest.raises(NotFoundError):
        sources_registry_service.dismiss_notification(a_notice, b, _p(b))
    # The Library badge on a shared title counts only for the series' followers.
    from services import library_service
    assert library_service._new_chapter_counts(_p(b)) == {}
    assert library_service._new_chapter_counts(_p(a)) == {did: 1}


def test_relinking_or_a_library_reset_keeps_the_series_with_its_member(two_members):
    a, _b = two_members
    did = db.create_drama(title_en="Admin's", media_type="novel", content_mode="novel_narration")
    tracking.set_tracked_drama("alpha", "a1", did, principal=None)     # the owner relinks
    assert _row_of("a1")["linked_by_user_id"] is None
    store.unlink_all_dramas()                                          # library reset/restore
    assert _seen(_p(a)) == {"a1"}


def _row_of(series_id):
    return next(r for r in store.list_tracked_series() if r["series_id"] == series_id)


def test_another_members_series_cannot_be_changed(two_members, monkeypatch):
    from lib.errors import NotFoundError
    a, b = two_members
    calls = [
        lambda: sources_registry_service.set_tracked("alpha", "a1", False, principal=_p(b)),
        lambda: tracking.set_tracked_drama("alpha", "a1", None, principal=_p(b)),
        lambda: tracking.set_tracked_save("alpha", "a1", True, principal=_p(b)),
        lambda: moves.preview_move("alpha", "a1", "alpha", "new", principal=_p(b)),
        lambda: moves.move_tracked("alpha", "a1", "alpha", "new", principal=_p(b)),
    ]
    for call in calls:
        with pytest.raises(NotFoundError, match="isn't tracked"):
            call()
    # An admin away from the PC (no override) sees every series but changes only their own.
    away_admin = {**_p(_user("admin@example.com", is_admin=True)), "is_admin": True}
    assert "a1" in _seen(away_admin)
    with pytest.raises(NotFoundError, match="isn't tracked"):
        sources_registry_service.set_tracked("alpha", "a1", False, principal=away_admin)
    assert _seen(_p(a)) == {"a1"} and not _row_of("a1")["save_cbz"]


def _opened(monkeypatch, series_id):
    from services import sources_search_service as search
    result = {"kind": "series", "series_id": series_id, "info": {"title": "T"}, "chapters": []}
    real_status = background_jobs.get_status
    monkeypatch.setattr(background_jobs, "get_status", lambda jid: (
        {"status": "done", "result": result} if jid == search.SERIES_JOB_PREFIX + "alpha"
        else real_status(jid)))


def test_tracking_a_series_someone_else_tracks_follows_it_and_stopping_leaves_theirs(
        two_members, monkeypatch):
    from lib.errors import ConflictError
    a, b = two_members
    # Unopened, it answers like an untracked series: nothing says someone else tracks it.
    with pytest.raises(ConflictError, match="Open the series first"):
        sources_registry_service.set_tracked("alpha", "a1", True, principal=_p(b))
    _opened(monkeypatch, "a1")
    sources_registry_service.set_tracked("alpha", "a1", True, principal=_p(b))
    assert _seen(_p(b)) == {"a1", "b1"}
    from lib.errors import ConflictError
    with pytest.raises(ConflictError, match="Other people track"):
        moves.preview_move("alpha", "a1", "alpha", "new", principal=_p(b))
    sources_registry_service.set_tracked("alpha", "a1", False, principal=_p(b))
    assert _seen(_p(b)) == {"b1"} and _seen(_p(a)) == {"a1"}
    sources_registry_service.set_tracked("alpha", "a1", False, principal=_p(a))
    assert "a1" not in _seen(None)          # gone with its last follower


def test_someone_elses_cbz_save_stays_on(two_members):
    from lib.errors import ConflictError
    a, b = two_members
    store.follow_series("alpha", "a1", b)
    env_cls = registry.adapter_classes()["alpha"]
    env_cls.supports = lambda self, what: True
    tracking.set_tracked_save("alpha", "a1", True, principal=_p(a))
    with pytest.raises(ConflictError, match="Someone else saves"):
        tracking.set_tracked_save("alpha", "a1", False, principal=_p(b))
    assert _row_of("a1")["save_cbz"]


def test_check_now_shows_a_member_only_their_series(two_members, monkeypatch):
    from services import sources_search_service as search
    a, _b = two_members
    summary = chapter_check_service.run_check_cycle()
    assert summary["checked"] == 3
    status = {"status": "done", "result": {**summary, "errors": {"B's series": "x", "A's series": "y"}},
              "owner_user_id": a, "progress": 1.0, "message": ""}
    monkeypatch.setattr(background_jobs, "get_status", lambda jid: status)
    out = search.get_job_result(chapter_check_service.CHECK_JOB_ID, principal=_p(a))["result"]
    assert out["checked"] == 1 and out["errors"] == {"A's series": "y"} and "by_series" not in out
    with pytest.raises(Exception, match="tracked"):
        tracking.start_check_now(principal=_p(_user("c@example.com")))


def test_series_tracked_before_followers_existed_go_to_their_linker_saver_or_the_pc(tmp_path):
    import sqlite3
    path = str(tmp_path / "old_sources.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tracked_series (source TEXT NOT NULL, series_id TEXT NOT NULL, "
                 "title TEXT NOT NULL, url TEXT, drama_id INTEGER, last_checked REAL, "
                 "last_check_error TEXT, linked_by_user_id INTEGER, save_cbz_by_user_id INTEGER, "
                 "PRIMARY KEY (source, series_id))")
    conn.executemany("INSERT INTO tracked_series(source, series_id, title, linked_by_user_id, "
                     "save_cbz_by_user_id) VALUES('s', ?, 't', ?, ?)",
                     [("linked", 5, None), ("saved", None, 6), ("both", 5, 6), ("pc", None, None)])
    conn.commit()
    conn.close()
    store.migrate_file(path)
    store.migrate_file(path)          # runs on every start: changes nothing the second time
    conn = sqlite3.connect(path)
    got = {}
    for sid, uid in conn.execute("SELECT series_id, user_id FROM tracked_series_followers"):
        got.setdefault(sid, set()).add(uid)
    conn.close()
    assert got == {"linked": {5}, "saved": {0, 6}, "both": {5, 6}, "pc": {0}}
