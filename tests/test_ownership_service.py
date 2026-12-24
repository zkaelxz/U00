"""Auth slice B1: ownership columns, migration and visibility rule."""

import contextlib
import sqlite3

import pytest

import db
from services import ownership_service as own
from lib.errors import (ConflictError, ForbiddenError, InvalidInputError,
                                     NotFoundError)

LOCAL = {"user_id": None, "is_admin": True, "is_local_owner": True}


def _p(uid, admin=False, override=None):
    """Like auth_service.resolve_session: an admin holds the override unless
    `override=False` (api.auth.listener_principal on the household listener)."""
    return {"user_id": uid, "is_admin": admin, "is_local_owner": False,
            "admin_override": admin if override is None else override}


@pytest.fixture
def people(isolated_db):
    a = db.auth_create_user("a@example.com")
    b = db.auth_create_user("b@example.com")
    adm = db.auth_create_user("admin@example.com", is_admin=True)
    return {"a": _p(a), "b": _p(b), "admin": _p(adm, admin=True), "a_id": a, "b_id": b}


def _cols(table):
    with contextlib.closing(db.get_conn()) as conn:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def test_migration_adds_columns_and_is_idempotent(isolated_db):
    legacy_drama = db.create_drama(title_zh="旧")
    legacy_series = db.get_or_create_series("Old")
    db.init_db()
    db.init_db()
    assert {"owner_user_id", "is_private"} <= _cols("dramas")
    assert {"owner_user_id", "is_private"} <= _cols("series")
    assert "share_by_default" in _cols("users")
    assert "user_id" in _cols("translate_history")
    assert "owner_user_id" in _cols("job_records")
    d = db.get_item_ownership("drama", legacy_drama)
    s = db.get_item_ownership("series", legacy_series)
    assert (d["owner_user_id"], d["is_private"]) == (None, 0)
    assert (s["owner_user_id"], s["is_private"]) == (None, 0)


def test_migration_upgrades_a_pre_b1_database(isolated_db):
    # Simulate an old DB: drop to a table lacking the new columns.
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("DROP TABLE series")
        conn.execute("CREATE TABLE series (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                     "name TEXT UNIQUE, created_at TEXT, instructions TEXT)")
        conn.execute("INSERT INTO series (name) VALUES ('legacy')")
        conn.commit()
    db.init_db()
    row = db.list_series()[0]
    assert row["owner_user_id"] is None and row["is_private"] == 0
    assert own.can_see(_p(999), "series", row["id"])


def test_visibility_rule_every_branch(people):
    a, b, admin = people["a"], people["b"], people["admin"]
    shared = db.create_drama(title_zh="s", owner_user_id=people["a_id"], is_private=0)
    private = db.create_drama(title_zh="p", owner_user_id=people["a_id"], is_private=1)
    legacy = db.create_drama(title_zh="l")
    for principal in (None, LOCAL, admin, a):
        assert own.can_see_drama(principal, private)
    assert not own.can_see_drama(b, private)
    assert own.can_see_drama(b, shared) and own.can_see_drama(b, legacy)
    with pytest.raises(NotFoundError):
        own.require_visible(b, "drama", private)
    with pytest.raises(NotFoundError):
        own.require_visible(admin, "drama", 99999)
    own.require_visible(a, "drama", private)
    assert own.filter_visible_drama_ids(b, [private, shared, shared, legacy]) == [shared, legacy]
    assert {d["id"] for d in db.list_dramas(visible_to=own.visible_to_filter(b))} == {shared, legacy}
    assert own.visible_to_filter(admin) is None and own.visible_to_filter(None) is None
    assert len(db.list_dramas()) == 3
    assert own.can_edit_drama(b, shared) and not own.can_edit_drama(b, private)


def test_private_series_hides_its_dramas(people):
    a, b = people["a"], people["b"]
    sid = db.get_or_create_series("Mine", owner_user_id=people["a_id"], is_private=True)
    did = db.create_drama(title_zh="ep1", series_id=sid, owner_user_id=people["a_id"])
    assert not own.can_see(b, "series", sid)
    assert not own.can_see_drama(b, did)
    assert own.can_see_drama(a, did) and own.can_see_drama(people["admin"], did)
    assert sid not in {s["id"] for s in db.list_series(visible_to=people["b_id"])}
    assert did not in {d["id"] for d in db.list_dramas(visible_to=people["b_id"])}
    assert sid in {s["id"] for s in db.list_series(visible_to=people["a_id"])}


def test_set_private_permissions(people):
    a, b, admin = people["a"], people["b"], people["admin"]
    did = db.create_drama(title_zh="x", owner_user_id=people["a_id"])
    with pytest.raises(ForbiddenError):
        own.set_private(b, "drama", did, True)
    own.set_private(a, "drama", did, True)
    assert not own.can_see_drama(b, did)
    with pytest.raises(NotFoundError):
        own.set_private(b, "drama", did, False)
    own.set_private(admin, "drama", did, False)
    assert own.can_see_drama(b, did)
    own.set_private(LOCAL, "drama", did, True)
    assert db.get_item_ownership("drama", did)["is_private"] == 1
    with pytest.raises(InvalidInputError):
        own.set_private(a, "bogus", did, True)


def test_admin_without_override_sees_everything_but_changes_as_a_member(people):
    """An admin on the household listener: views stay, overrides don't."""
    remote = _p(db.auth_get_user_by_email("admin@example.com")["id"], admin=True,
                override=False)
    theirs = db.create_drama(title_zh="p", owner_user_id=people["a_id"])
    own.set_private(people["a"], "drama", theirs, True)
    mine = db.create_drama(title_zh="m", owner_user_id=remote["user_id"])
    shared = db.create_drama(title_zh="s", owner_user_id=people["a_id"])
    pc_private = db.create_drama(title_zh="pc")
    own.set_private(LOCAL, "drama", pc_private, True)
    for did in (theirs, mine, shared, pc_private):
        assert own.can_see_drama(remote, did)
    assert own.visible_to_filter(remote) is None
    assert own.can_edit_drama(remote, mine) and own.can_edit_drama(remote, shared)
    assert not own.can_edit_drama(remote, theirs)
    # A title made at the PC has no account owner and counts as the admin's
    # own work from away (owner decision 2026-10-18), private or not.
    assert own.can_edit_drama(remote, pc_private)
    with pytest.raises(ForbiddenError):
        own.require_editable(remote, "drama", theirs)
    own.require_editable(remote, "drama", shared)
    with pytest.raises(ForbiddenError):
        own.set_private(remote, "drama", theirs, False)
    with pytest.raises(ForbiddenError):
        own.set_private(remote, "drama", shared, True)
    assert db.get_item_ownership("drama", theirs)["is_private"] == 1
    own.set_private(remote, "drama", mine, True)
    # A series holding a PC drama: admins flip it from away too (owner,
    # 2026-11-16); members are still refused (test_series_with_a_pc_drama_only_admins_flip).
    sid = db.get_or_create_series("Mixed", owner_user_id=remote["user_id"])
    db.create_drama(title_zh="pc2", series_id=sid)
    own.set_private(remote, "series", sid, True)
    # Jobs: every job is visible, and every job can be stopped from away
    # too (owner decision 2026-10-12), though only their own is theirs.
    assert own.can_see_job(remote, "other-pc-job", None)
    assert not own.can_see_job(remote, "other-pc-job", None, writing=True)
    assert own.can_see_job(remote, "other-mine", remote["user_id"], writing=True)
    assert own.may_cancel_job(remote, "other-pc-job", None)
    assert not own.owns_job(remote, "other-pc-job", None)
    assert own.owns_job(remote, "other-mine", remote["user_id"])
    # With the override (the PC, or the single-port setup) nothing changes.
    assert own.can_edit_drama(people["admin"], theirs)
    assert own.can_see_job(people["admin"], "other-pc-job", None, writing=True)
    assert own.may_cancel_job(people["admin"], "other-pc-job", None)
    # Default-deny: an admin principal without the flag acts as a member.
    bare = {"user_id": remote["user_id"], "is_admin": True, "is_local_owner": False}
    assert own.can_see_drama(bare, theirs) and not own.can_edit_drama(bare, theirs)


def test_remote_admin_changes_pc_made_items_as_their_own(people):
    """Items made at the PC have no account owner; from away an admin
    changes them as their own work, a member still cannot."""
    remote = _p(db.auth_get_user_by_email("admin@example.com")["id"], admin=True,
                override=False)
    pc_series = db.get_or_create_series("PC", is_private=True)
    in_pc_series = db.create_drama(title_zh="e", series_id=pc_series)
    a_series = db.get_or_create_series("A", owner_user_id=people["a_id"], is_private=True)
    pc_in_a_series = db.create_drama(title_zh="f", series_id=a_series)
    assert own.can_edit(remote, "series", pc_series)
    assert own.can_edit_drama(remote, in_pc_series)
    # A member's title in a PC-made private series stays theirs: the
    # series being PC-made gives the remote admin nothing over it.
    members_in_pc_series = db.create_drama(title_zh="g", owner_user_id=people["a_id"])
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE dramas SET series_id = ? WHERE id = ?",
                     (pc_series, members_in_pc_series))
        conn.commit()
    assert not own.can_edit_drama(remote, members_in_pc_series)
    # Reads are unchanged: owning a title doesn't override a private series.
    assert not own.can_see_drama(people["a"], members_in_pc_series)
    with pytest.raises(ForbiddenError, match="only at the PC"):
        own.require_editable(remote, "drama", members_in_pc_series)
    # A member's title in the admin's own private series: unchanged.
    admin_series = db.get_or_create_series("Adm", owner_user_id=remote["user_id"], is_private=True)
    members_in_admin_series = db.create_drama(title_zh="h", series_id=admin_series,
                                              owner_user_id=people["a_id"])
    assert own.can_edit_drama(remote, members_in_admin_series)
    # Another member's private series governs a PC drama inside it.
    assert not own.can_edit_drama(remote, pc_in_a_series)
    assert not own.can_edit(remote, "series", a_series)
    with pytest.raises(NotFoundError):
        own.require_editable(people["a"], "series", pc_series)
    # From away an admin flips a PC-made series' flag as their own (owner,
    # 2026-11-16); another member's series stays an admin-at-the-PC change.
    own.set_private(remote, "series", pc_series, False)
    assert db.get_item_ownership("series", pc_series)["is_private"] == 0
    with pytest.raises(ForbiddenError):
        own.set_private(remote, "series", a_series, False)


def test_set_private_refused_for_drama_in_series(people):
    a = people["a"]
    sid = db.get_or_create_series("S", owner_user_id=people["a_id"])
    did = db.create_drama(title_zh="e", series_id=sid, owner_user_id=people["a_id"])
    with pytest.raises(ConflictError, match="Make the whole series private instead"):
        own.set_private(a, "drama", did, True)
    assert db.get_item_ownership("drama", did)["is_private"] == 0
    with pytest.raises(ConflictError, match="Make the whole series private instead"):
        own.set_private(a, "drama", did, False)  # it follows the series either way
    own.set_private(a, "series", sid, True)
    assert not own.can_see_drama(people["b"], did)


def test_share_by_default_and_new_item_defaults(people):
    # New items are private unless the creator chooses to share by default.
    a = people["a"]
    assert own.get_share_by_default(a) is False
    assert own.new_item_defaults(a) == {"owner_user_id": people["a_id"], "is_private": 1}
    own.set_share_by_default(a, True)
    assert own.get_share_by_default(a) is True
    assert own.new_item_defaults(a)["is_private"] == 0
    assert own.get_share_by_default(people["b"]) is False
    assert own.get_share_by_default(LOCAL) is False
    assert own.new_item_defaults(None) == {"owner_user_id": None, "is_private": 1}
    own.set_share_by_default(LOCAL, True)
    assert db.get_app_setting(own.HOUSEHOLD_SHARE_KEY) is True
    assert own.new_item_defaults(None) == {"owner_user_id": None, "is_private": 0}
    own.set_share_by_default(LOCAL, False)
    assert db.get_app_setting(own.HOUSEHOLD_SHARE_KEY) is False


def _old_share_column():
    """A database from before the private default: the column has DEFAULT 1,
    so every existing user reads 1 without having chosen it."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("ALTER TABLE users DROP COLUMN share_by_default")
        conn.execute("ALTER TABLE users ADD COLUMN share_by_default INTEGER DEFAULT 1")
        conn.commit()


def test_share_by_default_off_for_everyone_on_an_older_database(people):
    """Existing accounts are switched off once, a new user starts off, and
    existing items are untouched."""
    shared = db.create_drama(title_zh="s", owner_user_id=people["a_id"], is_private=0)
    _old_share_column()
    assert db.auth_get_user(people["a_id"])["share_by_default"] == 1
    db.init_db()
    assert own.get_share_by_default(people["a"]) is False
    assert own.get_share_by_default(people["b"]) is False
    c = db.auth_create_user("c@example.com")
    assert db.auth_get_user(c)["share_by_default"] == 0
    assert own.get_share_by_default(_p(c)) is False
    assert db.get_item_ownership("drama", shared)["is_private"] == 0


def test_share_off_migration_runs_once(people):
    _old_share_column()
    db.init_db()
    own.set_share_by_default(people["a"], True)     # a choice made afterwards
    db.init_db()
    db.init_db()
    assert own.get_share_by_default(people["a"]) is True
    assert own.get_share_by_default(people["b"]) is False
    assert db.get_app_setting("migrations.share_by_default_off") is True


def test_share_off_migration_skips_a_new_database(people):
    own.set_share_by_default(people["a"], True)
    db.init_db()
    assert own.get_share_by_default(people["a"]) is True
    assert db.get_app_setting("migrations.share_by_default_off") is None


def test_series_with_a_pc_drama_only_admins_flip(people):
    a = people["a"]
    sid = db.get_or_create_series("Mixed", owner_user_id=people["a_id"])
    db.create_drama(title_zh="pc", series_id=sid)
    for private in (True, False):
        with pytest.raises(ConflictError, match="owned at the PC; ask an admin"):
            own.set_private(a, "series", sid, private)
    assert db.get_item_ownership("series", sid)["is_private"] == 0
    own.set_private(people["admin"], "series", sid, True)
    own.set_private(LOCAL, "series", sid, False)


def test_every_flip_is_audited_by_id(people):
    a, b = people["a"], people["b"]
    did = db.create_drama(title_zh="Secret title", owner_user_id=people["a_id"])
    sid = db.get_or_create_series("S", owner_user_id=people["a_id"])
    ep = db.create_drama(title_zh="ep", series_id=sid, owner_user_id=people["a_id"])
    own.set_private(a, "drama", did, True)
    own.set_private(LOCAL, "series", sid, True)
    for who, kind, item in ((b, "drama", did), (b, "drama", 10**6), (a, "drama", ep)):
        with pytest.raises((ForbiddenError, NotFoundError, ConflictError)):
            own.set_private(who, kind, item, False)
    rows = [r for r in db.auth_list_audit(50) if r["action"] == "sharing.set_private"]
    assert [(r["user_id"], r["detail_redacted"]) for r in rows] == [
        (None, f"series {sid}: private=True"), (people["a_id"], f"drama {did}: private=True")]
    assert "Secret" not in str(rows)


def test_new_series_refusal_says_what_to_do(people):
    b_drama = db.create_drama(title_zh="b", owner_user_id=people["b_id"])
    with pytest.raises(ConflictError, match="share it in Settings > Sharing"):
        own.check_new_series_assignment(people["a"], "Fresh", people["b_id"])
    assert db.get_drama(b_drama)["series_id"] is None


def test_a_refused_move_of_a_pc_made_title_into_a_new_series_leaves_no_series(people):
    from services import drama_service
    own.set_share_by_default(people["a"], False)
    pc_title = db.create_drama(title_zh="pc")
    with pytest.raises(ConflictError):
        drama_service.update_drama_metadata(pc_title, principal=people["a"], new_series_name="Fresh")
    assert db.get_series_id_by_name("Fresh") is None and db.get_drama(pc_title)["series_id"] is None


def test_series_name_collision_refused(people):
    a, b = people["a"], people["b"]
    own.set_share_by_default(a, False)
    sid = own.get_or_create_series_for(a, "Secret")
    assert db.get_item_ownership("series", sid)["owner_user_id"] == people["a_id"]
    assert own.get_or_create_series_for(a, "Secret") == sid
    with pytest.raises(ConflictError, match="That series name is taken"):
        own.get_or_create_series_for(b, "Secret")
    assert own.get_or_create_series_for(people["admin"], "Secret") == sid
    shared = db.get_or_create_series("Open")
    assert own.get_or_create_series_for(b, "Open") == shared


def test_owner_fields_on_history_and_job_records(people):
    hid = db.save_translate_history("zh", "en", "x", "你好", "hi", user_id=people["a_id"])
    assert [r for r in db.list_translate_history() if r["id"] == hid][0]["user_id"] == people["a_id"]
    db.save_job_record("j1", "queued", owner_user_id=people["a_id"])
    db.save_job_record("j1", "running")   # later writes in the same run keep it
    db.save_job_record("j1", "done")
    assert _job_owner("j1") == people["a_id"]


def _job_owner(job_id):
    with contextlib.closing(db.get_conn()) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT owner_user_id FROM job_records WHERE job_id=?",
                           (job_id,)).fetchone()
    return row["owner_user_id"]


def test_reused_job_id_takes_the_new_runs_owner(people):
    """job_launch.start_job reuses ids like translate_<drama>: a new run
    after a finished one belongs to whoever started it, not the first owner."""
    db.save_job_record("translate_1", "running", owner_user_id=people["a_id"])
    db.save_job_record("translate_1", "done")
    db.save_job_record("translate_1", "queued", owner_user_id=people["b_id"])
    assert _job_owner("translate_1") == people["b_id"]
    db.save_job_record("translate_1", "running")
    assert _job_owner("translate_1") == people["b_id"]
    db.save_job_record("translate_1", "error")
    db.save_job_record("translate_1", "running")   # a new run by auth-off / local owner
    assert _job_owner("translate_1") is None


def _visible_sql(uid):
    return {d["id"] for d in db.list_dramas(visible_to=uid)}


def _visible_py(principal, ids):
    return {i for i in ids if own.can_see_drama(principal, i)}


def test_mixed_owner_series_python_and_sql_agree(people):
    a, b = people["a"], people["b"]
    sid = db.get_or_create_series("A's", owner_user_id=people["a_id"])
    a_ep = db.create_drama(title_zh="a1", series_id=sid, owner_user_id=people["a_id"])
    # A drama in a series can't carry its own private flag (decision 4).
    b_ep = db.create_drama(title_zh="b1", series_id=sid, owner_user_id=people["b_id"],
                           is_private=1)
    assert db.get_item_ownership("drama", b_ep)["is_private"] == 0
    b_solo = db.create_drama(title_zh="b2", owner_user_id=people["b_id"], is_private=1)
    ids = [a_ep, b_ep, b_solo]
    # The series owner sees every drama in their series, even another user's.
    assert _visible_py(a, ids) == _visible_sql(people["a_id"]) == {a_ep, b_ep}
    assert _visible_py(b, ids) == _visible_sql(people["b_id"]) == {a_ep, b_ep, b_solo}
    # Refused while B's drama is inside; B keeps seeing it.
    with pytest.raises(ConflictError, match="Move other people's titles"):
        own.set_private(a, "series", sid, True)
    assert db.get_item_ownership("series", sid)["is_private"] == 0
    # Legacy-owned (NULL) dramas don't block an admin; the series owner
    # must ask one, since the flip would hide the PC's drama too.
    db.create_drama(title_zh="legacy", series_id=sid)
    db.update_drama(b_ep, series_id=None)
    with pytest.raises(ConflictError, match="owned at the PC"):
        own.set_private(a, "series", sid, True)
    own.set_private(people["admin"], "series", sid, True)
    ids = [d["id"] for d in db.list_dramas()]
    assert _visible_py(a, ids) == _visible_sql(people["a_id"])
    assert _visible_py(b, ids) == _visible_sql(people["b_id"]) == {b_ep, b_solo}


def test_drama_ownership_does_not_override_a_private_series(people):
    """If B's drama ends up in A's private series anyway (a raw db write;
    the services refuse it), B loses it too -- the series' privacy wins,
    in both paths."""
    sid = db.get_or_create_series("Hidden", owner_user_id=people["a_id"], is_private=True)
    b_ep = db.create_drama(title_zh="b", series_id=sid, owner_user_id=people["b_id"])
    assert not own.can_see_drama(people["b"], b_ep)
    assert b_ep not in _visible_sql(people["b_id"])
    assert own.can_see_drama(people["a"], b_ep) and b_ep in _visible_sql(people["a_id"])
    assert own.can_see_drama(people["admin"], b_ep)


def test_series_owned_by_local_owner_does_not_match_userless_principal(people):
    sid = db.get_or_create_series("PC", is_private=True)
    did = db.create_drama(title_zh="x", series_id=sid)
    nobody = {"user_id": None, "is_admin": False, "is_local_owner": False}
    assert not own.can_see_drama(nobody, did)
    assert did not in _visible_sql(own.visible_to_filter(nobody))


def test_series_name_race_never_returns_another_users_series(people, monkeypatch):
    theirs = db.get_or_create_series("Raced", owner_user_id=people["a_id"], is_private=True)
    # Simulate the race: the name lookup ran before A's insert landed.
    monkeypatch.setattr(db, "get_series_id_by_name", lambda name: None)
    with pytest.raises(ConflictError, match="That series name is taken"):
        own.get_or_create_series_for(people["b"], "Raced")
    assert db.get_item_ownership("series", theirs)["owner_user_id"] == people["a_id"]


@pytest.mark.parametrize("bad", ["abc", "", None, 2**70, -2**70, float("inf")])
def test_malformed_ids_are_not_found(people, bad):
    with pytest.raises(NotFoundError):
        own.can_see_drama(people["b"], bad)
    with pytest.raises(NotFoundError):
        own.set_private(people["admin"], "series", bad, True)
    with pytest.raises(NotFoundError):
        own.filter_visible_drama_ids(people["b"], [bad])


# --- LOW-1: series assignment guard, LOW-2: no private flag inside a series ---

def test_series_assignment_guard(people):
    a, b, admin = people["a"], people["b"], people["admin"]
    secret = db.get_or_create_series("A secret", owner_user_id=people["a_id"], is_private=True)
    shared = db.get_or_create_series("A shared", owner_user_id=people["a_id"])
    # Invisible series: 404 for B, whatever the drama.
    with pytest.raises(NotFoundError):
        own.check_series_assignment(b, secret, people["b_id"])
    with pytest.raises(NotFoundError):
        own.check_series_assignment(b, 10**6, None)
    with pytest.raises(NotFoundError):
        own.check_series_assignment(b, "x", None)
    # Visible private series: only its owner's dramas. A PC-made (NULL) one is shared with
    # everyone, so a member's private series would hide it.
    assert own.check_series_assignment(a, secret, people["a_id"]) == secret
    for other in (people["b_id"], None):
        with pytest.raises(ConflictError, match="only its owner's titles"):
            own.check_series_assignment(a, secret, other)
    pc_secret = db.get_or_create_series("PC secret", is_private=True)
    assert own.check_series_assignment(LOCAL, pc_secret, None) == pc_secret
    # Admins put anyone's title in it (owner, 2026-11-16).
    for who in (admin, LOCAL, None):
        assert own.check_series_assignment(who, secret, people["b_id"]) == secret
    assert own.check_series_assignment(b, shared, people["b_id"]) == shared


def test_move_into_private_series_refused_service_and_sql_agree(people):
    """The LOW-1 attack: A moves B's shared drama into A's private series."""
    a, b = people["a"], people["b"]
    secret = db.get_or_create_series("A secret", owner_user_id=people["a_id"], is_private=True)
    b_drama = db.create_drama(title_zh="b", owner_user_id=people["b_id"])
    with pytest.raises(ConflictError):
        own.assign_drama_series(a, b_drama, secret)
    assert not db.assign_drama_series(b_drama, secret)          # the SQL guard alone
    assert db.get_drama(b_drama)["series_id"] is None
    assert own.can_see_drama(b, b_drama) and b_drama in _visible_sql(people["b_id"])
    # A's own drama may go in; a PC-made one only by an admin, service and SQL alike.
    a_drama = db.create_drama(title_zh="a", owner_user_id=people["a_id"])
    pc_drama = db.create_drama(title_zh="pc")
    own.assign_drama_series(a, a_drama, secret)
    with pytest.raises(ConflictError):
        own.assign_drama_series(a, pc_drama, secret)
    assert not db.assign_drama_series(pc_drama, secret)
    assert db.get_drama(pc_drama)["series_id"] is None and own.can_see_drama(b, pc_drama)
    own.assign_drama_series(LOCAL, pc_drama, secret)
    with pytest.raises(NotFoundError):
        own.assign_drama_series(a, 10**6, secret)


def test_admin_has_full_rights_on_series_whoever_owns_the_title(people):
    """Owner, 2026-11-16: "an admin should have full rights regardless". The
    live case: titles made from the website belong to the admin's account,
    every series is a private PC-made one, and moving them in was refused."""
    admin_id = people["admin"]["user_id"]
    remote = _p(admin_id, admin=True, override=False)
    pc_series = db.get_or_create_series("U00", is_private=True)
    for who in (people["admin"], remote, LOCAL):
        web_title = db.create_drama(title_zh="web", owner_user_id=admin_id)
        own.assign_drama_series(who, web_title, pc_series)
        assert db.get_drama(web_title)["series_id"] == pc_series
        own.unassign_drama_series(who, web_title)
        assert db.get_drama(web_title)["series_id"] is None
    # A member's shared title too, and the series can then flip either way.
    b_title = db.create_drama(title_zh="b", owner_user_id=people["b_id"])
    own.assign_drama_series(remote, b_title, pc_series)
    own.set_private(remote, "series", pc_series, False)
    own.set_private(people["admin"], "series", pc_series, True)
    own.set_private(remote, "series", pc_series, True)
    assert db.get_item_ownership("series", pc_series)["is_private"] == 1
    # A new private series named on the spot takes someone else's title.
    own.check_new_series_assignment(people["admin"], "Fresh", people["b_id"])
    # Members' rules are unchanged: A can't put B's title in A's private
    # series, and A can't make a series private while B's title is in it.
    a_secret = db.get_or_create_series("A secret", owner_user_id=people["a_id"], is_private=True)
    b_other = db.create_drama(title_zh="b2", owner_user_id=people["b_id"])
    with pytest.raises(ConflictError, match="only its owner's titles"):
        own.assign_drama_series(people["a"], b_other, a_secret)
    a_open = db.create_drama(title_zh="a", owner_user_id=people["a_id"])
    a_shared = db.get_or_create_series("A shared", owner_user_id=people["a_id"])
    own.assign_drama_series(people["a"], a_open, a_shared)
    own.assign_drama_series(people["b"], b_other, a_shared)
    with pytest.raises(ConflictError, match="Move other people's titles"):
        own.set_private(people["a"], "series", a_shared, True)
    # From away an admin still changes only what the 2026-09-30 rule allows:
    # not another member's series, nor a member's title in it.
    with pytest.raises(ForbiddenError):
        own.set_private(remote, "series", a_shared, True)
    with pytest.raises(ForbiddenError):
        own.assign_drama_series(remote, b_title, a_secret)
    # The admin at the PC makes it private with B's title inside.
    own.set_private(people["admin"], "series", a_shared, True)
    assert db.get_item_ownership("series", a_shared)["is_private"] == 1


def test_remote_admin_move_keeps_the_guard_when_a_members_series_goes_private(people, monkeypatch):
    """Away from the PC an admin may file a title in a member's series only
    while it is shared; if it goes private between the check and the write,
    the write's own guard still refuses."""
    remote = _p(people["admin"]["user_id"], admin=True, override=False)
    a_series = db.get_or_create_series("A open", owner_user_id=people["a_id"])
    b_title = db.create_drama(title_zh="b", owner_user_id=people["b_id"])
    real = db.assign_drama_series

    def racing(drama_id, series_id, **kw):
        assert db.set_item_private("series", a_series, True)
        return real(drama_id, series_id, **kw)
    monkeypatch.setattr(db, "assign_drama_series", racing)
    with pytest.raises(ConflictError, match="only its owner's titles"):
        own.assign_drama_series(remote, b_title, a_series)
    assert db.get_drama(b_title)["series_id"] is None
    # The admin at the PC may do it on purpose, so no guard is needed there.
    db.set_item_private("series", a_series, False)
    own.assign_drama_series(people["admin"], b_title, a_series)
    assert db.get_drama(b_title)["series_id"] == a_series


def test_db_private_series_guards_skip_only_when_asked(people):
    secret = db.get_or_create_series("S", owner_user_id=people["a_id"], is_private=True)
    b_title = db.create_drama(title_zh="b", owner_user_id=people["b_id"])
    assert not db.assign_drama_series(b_title, secret)
    assert db.assign_drama_series(b_title, secret, allow_others_dramas=True)
    open_series = db.get_or_create_series("O", owner_user_id=people["a_id"])
    db.update_drama(b_title, series_id=open_series)
    assert not db.set_item_private("series", open_series, True)
    assert db.set_item_private("series", open_series, True, allow_others_dramas=True)


def test_empty_series_made_private_then_move_refused(people):
    a = people["a"]
    sid = own.get_or_create_series_for(a, "Mine")
    own.set_private(a, "series", sid, True)
    b_drama = db.create_drama(title_zh="b", owner_user_id=people["b_id"])
    with pytest.raises(ConflictError):
        own.assign_drama_series(a, b_drama, sid)


def test_private_switch_is_one_conditional_write(people):
    """db.set_item_private itself refuses (0 rows) what the service refuses."""
    sid = db.get_or_create_series("S", owner_user_id=people["a_id"])
    b_ep = db.create_drama(title_zh="b", series_id=sid, owner_user_id=people["b_id"])
    assert not db.set_item_private("series", sid, True)
    assert not db.set_item_private("drama", b_ep, True)
    assert db.get_item_ownership("series", sid)["is_private"] == 0
    db.update_drama(b_ep, owner_user_id=None)                # PC-owned: still blocks, as in the service
    assert not db.set_item_private("series", sid, True)
    db.update_drama(b_ep, owner_user_id=people["a_id"])      # the series owner's own: no longer blocks
    assert db.set_item_private("series", sid, True)
    assert db.set_item_private("series", sid, False)
    solo = db.create_drama(title_zh="solo", owner_user_id=people["b_id"])
    assert db.set_item_private("drama", solo, True)
    assert not db.set_item_private("drama", 10**6, False)


def test_drama_private_flag_cleared_when_it_gets_a_series(people):
    b = people["b"]
    sid = db.get_or_create_series("Open", owner_user_id=people["b_id"])
    solo = db.create_drama(title_zh="x", owner_user_id=people["b_id"])
    own.set_private(b, "drama", solo, True)
    own.assign_drama_series(b, solo, sid, confirm_share=True)
    assert db.get_item_ownership("drama", solo)["is_private"] == 0
    other = db.create_drama(title_zh="y", owner_user_id=people["b_id"], is_private=1)
    db.update_drama(other, series_id=sid)                     # raw path too
    assert db.get_item_ownership("drama", other)["is_private"] == 0
    db.update_drama(other, series_id=None, is_private=1)      # no series: allowed
    assert db.get_item_ownership("drama", other)["is_private"] == 1
    assert own.can_see_drama(b, other) and not own.can_see_drama(people["a"], other)
    assert other not in _visible_sql(people["a_id"])


def _titles_with_linked_speakers(series_id, count=1, **fields):
    """Titles whose speakers are linked to two people of the series, renamed and given pronouns since."""
    lan, wei = db.insert_series_character(series_id, "Lan"), db.insert_series_character(series_id, "Wei")
    titles = [db.create_drama(title_en=f"T{n}", series_id=series_id, **fields) for n in range(count)]
    for d in titles:
        db.upsert_character(d, "S1", character_name="Lan", series_character_id=lan)
        db.upsert_character(d, "S2", character_name="Wei", series_character_id=wei, pronouns="they/them")
    db.update_series_character(lan, character_name="Lan Wei", gender="she/her")
    db.update_series_character(wei, gender="he/him")
    return [lan, wei], titles


def _links(drama_id):
    return [c["series_character_id"] for c in db.list_characters(drama_id)]


@pytest.mark.parametrize("to_another", [True, False])
def test_a_title_that_changes_series_lets_go_of_the_old_series_people(people, to_another):
    linked, (moved, stays) = _titles_with_linked_speakers(db.create_series("Old"), count=2)
    if to_another:
        own.assign_drama_series(LOCAL, moved, db.create_series("New"))
    else:
        own.unassign_drama_series(LOCAL, moved)
    # Still linked, picking a voice here would change the voice of the old series' other titles.
    assert _links(moved) == [None, None] and _links(stays) == linked
    # What the speakers showed through the link stays on them.
    assert [(c["character_name"], c["pronouns"]) for c in db.list_characters_with_series_names(moved)] == [
        ("Lan Wei", "she/her"), ("Wei", "they/them")]


def test_speakers_stay_linked_when_the_series_does_not_change(people):
    private = db.create_series("Mine", owner_user_id=people["a_id"], is_private=True)
    shared = db.create_series("Shared")
    linked, [title] = _titles_with_linked_speakers(private, owner_user_id=people["a_id"])
    with pytest.raises(InvalidInputError):   # asks before sharing a private title
        own.assign_drama_series(people["a"], title, shared)
    assert own.assign_drama_series(people["a"], title, shared, confirm_share=True, was={"series_id": shared}) is False
    db.update_drama(title, summary="New text")
    own.assign_drama_series(people["a"], title, private)
    assert _links(title) == linked


def test_the_job_list_reads_ownership_once_and_agrees_with_the_per_job_rule(people, monkeypatch):
    """The Jobs list used to read each job's drama ownership up to three
    times per job. It now reads every drama's once, and who sees which job
    (and owned_by_me) must not change."""
    from services import jobs_service
    a_id, b_id = people["a_id"], people["b_id"]
    shared = db.create_drama(title_zh="s", owner_user_id=a_id, is_private=0)
    private = db.create_drama(title_zh="p", owner_user_id=a_id, is_private=1)
    pc = db.create_drama(title_zh="pc")
    sid = db.get_or_create_series("Mine", owner_user_id=b_id, is_private=True)
    in_series = db.create_drama(title_zh="e", series_id=sid, owner_user_id=a_id)
    records = {
        f"translate_{shared}": a_id, f"dub_{shared}": b_id, f"flag_{private}": a_id,
        f"transcribe_{pc}": None, f"dub_{in_series}": a_id, "translate_999999": a_id,
        "discover_x": a_id, "sources_y": b_id, "pc_job": None,
    }
    for job_id, owner in records.items():
        db.save_job_record(job_id, "done", owner_user_id=owner)
    # The bulk read returns exactly the fields the one-drama read does.
    assert own.job_drama_ownership(people["a"], records) == {
        d: db.get_item_ownership("drama", d) for d in (shared, private, pc, in_series)}
    assert own.job_drama_ownership(LOCAL, records) == {}
    remote_admin = _p(db.auth_get_user_by_email("admin@example.com")["id"], admin=True,
                      override=False)
    principals = {"none": None, "local": LOCAL, "admin": people["admin"],
                  "remote_admin": remote_admin, "a": people["a"], "b": people["b"],
                  "stranger": _p(424242)}
    expected = {
        who: {job_id: own.owns_job(p, job_id, owner)
              for job_id, owner in records.items() if own.can_see_job(p, job_id, owner)}
        for who, p in principals.items()}
    reads = []
    real = db.get_item_ownership
    monkeypatch.setattr(db, "get_item_ownership", lambda *a: (reads.append(a), real(*a))[1])
    bulk = []
    real_bulk = own.job_drama_ownership
    monkeypatch.setattr(own, "job_drama_ownership",
                        lambda *a, **k: (bulk.append(a), real_bulk(*a, **k))[1])
    for who, p in principals.items():
        bulk.clear()
        listed = {j["job_id"]: j["owned_by_me"] for j in jobs_service.list_jobs(p)}
        assert listed == expected[who], who
        assert len(bulk) <= 1, who
    assert reads == []


def test_require_editable_reads_the_ownership_row_once(people, monkeypatch):
    """A route guard runs on every edit: one ownership read, with the same
    404 / 403 / pass outcomes as before."""
    remote = _p(db.auth_get_user_by_email("admin@example.com")["id"], admin=True,
                override=False)
    theirs = db.create_drama(title_zh="p", owner_user_id=people["a_id"])
    own.set_private(people["a"], "drama", theirs, True)
    shared = db.create_drama(title_zh="s", owner_user_id=people["a_id"])
    reads = []
    real = db.get_item_ownership
    monkeypatch.setattr(db, "get_item_ownership", lambda *a: (reads.append(a), real(*a))[1])
    own.require_editable(remote, "drama", shared)
    assert reads == [("drama", shared)]
    reads.clear()
    with pytest.raises(ForbiddenError):
        own.require_editable(remote, "drama", theirs)
    assert reads == [("drama", theirs)]
    reads.clear()
    with pytest.raises(NotFoundError):
        own.require_editable(people["b"], "drama", theirs)
    with pytest.raises(NotFoundError):
        own.require_editable(people["a"], "drama", 999999)
    with pytest.raises(NotFoundError):
        own.require_editable(people["a"], "drama", "nope")
    with pytest.raises(InvalidInputError):
        own.require_editable(people["a"], "bogus", shared)
    assert reads == [("drama", theirs), ("drama", 999999)]


def test_title_search_lists_only_what_the_viewer_may_see(people):
    """The command palette's Titles group reads this list call with a search term."""
    from services import library_service
    shared = db.create_drama(title_zh="moon", title_en="Moon Shared", owner_user_id=people["a_id"], is_private=0)
    private = db.create_drama(title_zh="moon", title_en="Moon Private", owner_user_id=people["a_id"], is_private=1)
    ids = lambda principal: {d["id"] for d in library_service.list_library_dramas(search="moon", principal=principal)}
    assert ids(people["b"]) == {shared}
    assert ids(people["a"]) == {shared, private}


def test_bulk_series_refuses_a_members_private_title_for_an_admin_away_from_the_pc(people):
    from services import library_admin_service as las
    away = _p(people["admin"]["user_id"], admin=True, override=False)
    private = db.create_drama(title_zh="p", owner_user_id=people["a_id"], is_private=1)
    shared = db.create_drama(title_zh="s", owner_user_id=people["a_id"], is_private=0)
    sid = db.get_or_create_series("Saga")

    r = las.bulk_set_series([private, shared, 10**6], principal=away, series_id=sid)

    assert [x.get("error") for x in r["results"]] == ["not_allowed", None, "not_found"]
    assert r["updated"] == 1
    assert db.get_drama(private)["series_id"] is None and db.get_drama(private)["is_private"] == 1
    assert db.get_drama(shared)["series_id"] == sid


def test_bulk_series_with_every_title_refused_creates_no_new_series(people):
    from services import library_admin_service as las
    away = _p(people["admin"]["user_id"], admin=True, override=False)
    own.set_share_by_default(away, True)   # the pre-check passes; only the edit check refuses
    private = db.create_drama(title_zh="p", owner_user_id=people["a_id"], is_private=1)

    r = las.bulk_set_series([private], principal=away, new_series_name="Brand New")

    assert [x.get("error") for x in r["results"]] == ["not_allowed"]
    assert db.get_series_id_by_name("Brand New") is None


def test_set_owner_admins_only_and_pc_only_for_other_members_items(people):
    """Owner, 2026-11-16: "assign the user" on the Sharing list."""
    admin_id = people["admin"]["user_id"]
    remote = _p(admin_id, admin=True, override=False)
    a_title = db.create_drama(title_zh="a", owner_user_id=people["a_id"], is_private=1)
    pc_series = db.get_or_create_series("PC", is_private=True)
    # Members can't, not even on their own item.
    with pytest.raises(ForbiddenError):
        own.set_owner(people["a"], "drama", a_title, people["b_id"])
    # The admin at the PC gives anything to anyone, or to the PC.
    out = own.set_owner(people["admin"], "drama", a_title, people["b_id"])
    assert out["owner_user_id"] == people["b_id"]
    assert own.can_see_drama(people["b"], a_title) and not own.can_see_drama(people["a"], a_title)
    own.set_owner(LOCAL, "drama", a_title, None)
    assert db.get_item_ownership("drama", a_title)["owner_user_id"] is None
    # Away: PC-made and own items only.
    own.set_owner(remote, "series", pc_series, admin_id)
    own.set_owner(remote, "series", pc_series, None)
    b_title = db.create_drama(title_zh="b", owner_user_id=people["b_id"])
    with pytest.raises(ForbiddenError, match="only at the PC"):
        own.set_owner(remote, "drama", b_title, admin_id)
    # Only an existing, active account.
    for bad in (10**6, 0, -1, 2**70):
        with pytest.raises(InvalidInputError):
            own.set_owner(people["admin"], "drama", a_title, bad)
    db.auth_update_user(people["b_id"], is_active=0)
    with pytest.raises(InvalidInputError):
        own.set_owner(people["admin"], "drama", a_title, people["b_id"])
    with pytest.raises(NotFoundError):
        own.set_owner(people["admin"], "drama", 10**6, None)
    rows = [r for r in db.auth_list_audit(50) if r["action"] == "sharing.set_owner"]
    assert len(rows) == 4


def test_set_owner_refuses_on_guest_what_guest_cannot_see(people, monkeypatch):
    from services import pc_profile_service
    hidden = db.create_drama(title_zh="pc", is_private=1)
    monkeypatch.setattr(pc_profile_service, "guest_active", lambda: True)
    with pytest.raises(NotFoundError):
        own.set_owner(LOCAL, "drama", hidden, people["b_id"])
    assert db.get_item_ownership("drama", hidden)["owner_user_id"] is None


def test_set_owner_refuses_when_the_owner_changed_after_it_was_read(people, monkeypatch):
    """An admin away from the PC may give a PC-made title away; if the PC
    gives it to a member in between, the remote write must not win."""
    remote = _p(people["admin"]["user_id"], admin=True, override=False)
    title = db.create_drama(title_zh="pc")
    real_get_user = db.auth_get_user

    def pc_hands_it_to_a_meanwhile(uid):
        db.set_item_owner("drama", title, people["a_id"], None)
        return real_get_user(uid)

    monkeypatch.setattr(db, "auth_get_user", pc_hands_it_to_a_meanwhile)
    with pytest.raises(ConflictError, match="Someone changed the owner just now"):
        own.set_owner(remote, "drama", title, people["b_id"])
    assert db.get_item_ownership("drama", title)["owner_user_id"] == people["a_id"]
    assert not [r for r in db.auth_list_audit(50) if r["action"] == "sharing.set_owner"]


def test_set_item_owner_writes_only_over_the_expected_owner(people):
    title = db.create_drama(title_zh="t", owner_user_id=people["a_id"])
    assert not db.set_item_owner("drama", title, people["b_id"], None)
    assert db.set_item_owner("drama", title, people["b_id"], people["a_id"])
    assert db.get_item_ownership("drama", title)["owner_user_id"] == people["b_id"]
    assert not db.set_item_owner("drama", 10**6, None, None)


def test_set_owner_refuses_a_title_in_someone_elses_private_series(people):
    series = db.get_or_create_series("A's", owner_user_id=people["a_id"], is_private=True)
    title = db.create_drama(title_zh="t", owner_user_id=people["a_id"], series_id=series)
    with pytest.raises(ConflictError, match="Move it out of the private series first."):
        own.set_owner(people["admin"], "drama", title, people["b_id"])
    assert db.get_item_ownership("drama", title)["owner_user_id"] == people["a_id"]
    # The series owner and the PC can still take it, and a shared series is no bar.
    own.set_owner(people["admin"], "drama", title, None)
    own.set_owner(people["admin"], "drama", title, people["a_id"])
    shared = db.get_or_create_series("Shared", owner_user_id=people["a_id"], is_private=False)
    other = db.create_drama(title_zh="o", owner_user_id=people["a_id"], series_id=shared)
    assert own.set_owner(people["admin"], "drama", other, people["b_id"])["owner_user_id"] == people["b_id"]
    assert own.can_see_drama(people["b"], other)


def test_set_owner_refuses_when_the_series_turned_private_after_it_was_read(people, monkeypatch):
    """The private-series rule is part of the owner write: a series made
    private between the check and the write still refuses the change."""
    series = db.get_or_create_series("A's", owner_user_id=people["a_id"], is_private=False)
    title = db.create_drama(title_zh="t", owner_user_id=people["a_id"], series_id=series)
    real_get_user = db.auth_get_user

    def series_made_private_meanwhile(uid):
        db.set_item_private("series", series, True, allow_others_dramas=True)
        return real_get_user(uid)

    monkeypatch.setattr(db, "auth_get_user", series_made_private_meanwhile)
    with pytest.raises(ConflictError, match="Move it out of the private series first."):
        own.set_owner(people["admin"], "drama", title, people["b_id"])
    assert db.get_item_ownership("drama", title)["owner_user_id"] == people["a_id"]
    assert not db.set_item_owner("drama", title, people["b_id"], people["a_id"])
    assert db.set_item_owner("drama", title, None, people["a_id"])


def _owner(title):
    return db.get_item_ownership("drama", title)["owner_user_id"]


def test_giving_a_private_series_away_gives_its_old_owners_titles_too(people):
    """Only a private series' owner sees what is in it, so a title left behind
    would vanish for the person who still owns it."""
    a_id, b_id = people["a_id"], people["b_id"]
    c_id = db.auth_create_user("c@example.com")
    series = db.create_series("A's", owner_user_id=a_id, is_private=True)
    elsewhere = db.create_series("A's other", owner_user_id=a_id, is_private=True)
    first, second = (db.create_drama(title_zh=t, owner_user_id=a_id, series_id=series) for t in "12")
    other = db.create_drama(title_zh="o", owner_user_id=a_id, series_id=elsewhere)
    solo = db.create_drama(title_zh="s", owner_user_id=a_id, is_private=1)
    at_the_pc = db.create_drama(title_zh="pc", series_id=series)
    c_title = db.create_drama(title_zh="c", owner_user_id=c_id, series_id=series)

    out = own.set_owner(people["admin"], "series", series, b_id)

    assert (out["owner_user_id"], out["titles_moved"]) == (b_id, [first, second])
    assert (_owner(first), _owner(second)) == (b_id, b_id)
    assert own.can_see_drama(people["b"], first)
    # Only the titles that went with it: not the ones of anyone else, nor A's outside it.
    assert (_owner(at_the_pc), _owner(c_title)) == (None, c_id)
    assert (_owner(other), _owner(solo)) == (a_id, a_id)
    assert own.can_see_drama(people["a"], other) and own.can_see_drama(people["a"], solo)
    row = next(r for r in db.auth_list_audit(50) if r["action"] == "sharing.set_owner")
    assert row["detail_redacted"] == f"series {series}: owner={b_id}, was={a_id}, titles={first},{second}"


def test_the_activity_log_names_every_title_a_big_series_took_along(people):
    """A log line is cut at 500 characters: ids lost there, or cut into another title's, could not be undone."""
    a_id, b_id = people["a_id"], people["b_id"]
    series = db.create_series("A's", owner_user_id=a_id, is_private=True)
    first = 2_000_000_000   # as long as an id gets
    with db.get_conn() as conn:
        conn.executemany("INSERT INTO dramas (id, title_zh, owner_user_id, series_id) VALUES (?, 't', ?, ?)",
                         [(first + n, a_id, series) for n in range(120)])
    moved = own.set_owner(people["admin"], "series", series, b_id)["titles_moved"]
    assert len(moved) == 120
    rows = [r["detail_redacted"] for r in db.auth_list_audit(50) if r["action"] == "sharing.set_owner"]
    head = f"series {series}: owner={b_id}, was={a_id}, titles="
    assert all(r.startswith(head) for r in rows)
    assert sorted(int(i) for r in rows for i in r[len(head):].split(",")) == moved


def test_giving_a_private_series_to_the_pc_gives_the_titles_too(people):
    series = db.create_series("A's", owner_user_id=people["a_id"], is_private=True)
    title = db.create_drama(title_zh="t", owner_user_id=people["a_id"], series_id=series)
    assert own.set_owner(LOCAL, "series", series, None)["titles_moved"] == [title]
    assert _owner(title) is None


def test_giving_a_shared_series_or_one_made_at_the_pc_leaves_its_titles_alone(people):
    """Nobody loses sight of a title there: a shared series shows it to everyone, and the PC sees everything."""
    a_id, b_id = people["a_id"], people["b_id"]
    shared = db.create_series("Open", owner_user_id=a_id)
    title = db.create_drama(title_zh="t", owner_user_id=a_id, series_id=shared)
    assert own.set_owner(people["admin"], "series", shared, b_id)["titles_moved"] == []
    assert _owner(title) == a_id and own.can_see_drama(people["a"], title)
    made_at_pc = db.create_series("PC", is_private=True)
    pc_title = db.create_drama(title_zh="p", series_id=made_at_pc)
    assert own.set_owner(people["admin"], "series", made_at_pc, b_id)["titles_moved"] == []
    assert _owner(pc_title) is None and own.can_see_drama(people["b"], pc_title)


def test_titles_go_with_a_series_made_private_after_it_was_read(people, monkeypatch):
    series = db.create_series("A's", owner_user_id=people["a_id"])
    title = db.create_drama(title_zh="t", owner_user_id=people["a_id"], series_id=series)
    real_get_user = db.auth_get_user

    def made_private_meanwhile(uid):
        db.set_item_private("series", series, True)
        return real_get_user(uid)

    monkeypatch.setattr(db, "auth_get_user", made_private_meanwhile)
    own.set_owner(people["admin"], "series", series, people["b_id"])
    assert _owner(title) == people["b_id"]


def test_no_title_moves_when_the_series_was_given_away_meanwhile(people):
    series = db.create_series("A's", owner_user_id=people["a_id"], is_private=True)
    title = db.create_drama(title_zh="t", owner_user_id=people["a_id"], series_id=series)
    assert not db.set_item_owner("series", series, people["b_id"], None)
    assert _owner(title) == people["a_id"]


def test_a_title_that_leaves_a_private_series_by_a_plain_update_stays_private(people):
    series = db.create_series("A's", owner_user_id=people["a_id"], is_private=True)
    title = db.create_drama(title_zh="t", owner_user_id=people["a_id"], series_id=series)
    db.update_drama(title, series_id=None)
    assert not own.can_see_drama(people["b"], title) and own.can_see_drama(people["a"], title)
    shared = db.create_series("Open", owner_user_id=people["a_id"])
    open_title = db.create_drama(title_zh="o", owner_user_id=people["a_id"], series_id=shared)
    db.update_drama(open_title, series_id=None)
    assert own.can_see_drama(people["b"], open_title)


def test_a_private_title_is_not_shared_by_a_move_judged_before_it_was_private(isolated_db):
    # Decided inside the write, so a title or a series that changed after it was read is still asked about.
    a_id = db.auth_create_user("a@example.com")
    shared = db.create_series("Open", owner_user_id=a_id)
    hidden = db.create_series("Hidden", owner_user_id=a_id, is_private=True)
    alone = db.create_drama(title_en="Alone", owner_user_id=a_id, is_private=1)
    inside = db.create_drama(title_en="Inside", owner_user_id=a_id, series_id=hidden)
    for title, was_in in ((alone, None), (inside, hidden)):
        assert not db.assign_drama_series(title, shared)
        assert db.get_drama(title)["series_id"] == was_in
        with pytest.raises(InvalidInputError) as refused:
            own.assign_drama_series(LOCAL, title, shared)
        assert refused.value.details == {"reason": "confirm_share"}
        own.assign_drama_series(LOCAL, title, shared, confirm_share=True)
        assert db.get_drama(title)["series_id"] == shared


def test_a_member_is_told_nothing_about_a_private_title_they_cannot_see(isolated_db):
    a_id = db.auth_create_user("a@example.com")
    b_id = db.auth_create_user("b@example.com")
    shared = db.create_series("Open", owner_user_id=b_id)
    hidden = db.create_drama(title_en="Hidden", owner_user_id=a_id, is_private=1)
    with pytest.raises(NotFoundError):
        own.assign_drama_series({"user_id": b_id, "is_admin": False, "is_local_owner": False}, hidden, shared)
