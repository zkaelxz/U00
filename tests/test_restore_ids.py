"""Ids and accounts after a whole-library restore or a Reset: a new title or person never gets an old one's id, and what a
person saved stays that person's."""
import contextlib
import json
import os
import re
import sqlite3

import pytest

import db
from jobs import user_caps
from services import (account_prefs_service, auth_service, diagnostics_admin_service, library_restore_service,
                      library_restore_sql, queue_service, quick_video_service, series_auto_service)
from services import library_backup_restore_service as lbr
from sources import phone_sync, store as src_store
from tests.test_library_admin_service import _backup_bytes, _db_only_backup, _new, _restore, _write


def _new_pc(*emails):
    """Goes on at another PC: an empty library, with these people added in this order. Returns their account ids."""
    db.close_this_threads_connections()
    db.configure_library_dir(os.path.join(os.path.dirname(db.LIBRARY_DIR), "new pc", "library"))
    db.init_db()
    return [auth_service.add_user(email)["id"] for email in emails]


# ---- an id is given out once ---------------------------------------------------------------

def test_a_title_deleted_before_the_backup_does_not_pass_its_id_on(isolated_db):
    """Seen: the next title was deleted at the next start, because the "Watch once" list still named the id."""
    _new("Stays")
    gone = _new("Watched once")
    db.set_app_setting(quick_video_service.RUNS_KEY, [{"drama_id": gone, "watch_once": True, "created_at": 1.0}])
    db.delete_drama(gone)
    _restore(_backup_bytes())
    new = _new("New")
    quick_video_service.sweep_temporary()
    assert new > gone and db.get_drama(new)


def test_a_title_newer_than_the_backup_does_not_pass_its_id_on(isolated_db):
    _new("In the backup")
    data = _backup_bytes()
    later = _new("Newer than the backup")
    _restore(data)
    assert _new("New") > later


def test_a_person_deleted_on_the_old_pc_leaves_nothing_to_the_next_one(isolated_db):
    """Seen on a rebuilt PC: the next person added got the deleted one's glossary group, spend and job limit."""
    auth_service.add_user("ann@example.com")
    gone = auth_service.add_user("cid@example.com")["id"]
    db.create_shared_glossary_group("Cid's", gone)
    with db.spending_for(gone):
        db.log_usage(None, "claude", "m", "translate", estimated_cost_usd=2.0)
    user_caps.set_jobs_per_day(gone, 3)
    db.auth_update_user(gone, is_active=0)
    assert db.auth_delete_inactive_member(gone)
    data = _backup_bytes()
    _new_pc()
    assert _restore(data)["accounts_restored"] == 1
    new = auth_service.add_user("new@example.com")["id"]
    assert new not in {g["owner_user_id"] for g in db.list_shared_glossary_groups()}
    assert db.get_logged_user_month_spend(new) == 0
    assert user_caps.jobs_per_day(new) is None


def test_a_reset_does_not_start_the_ids_over(isolated_db):
    """sources.db outlives a Reset. Seen: the new account 1 was sent the old account 1's phone sync."""
    title, person = _new("Old"), auth_service.add_user("ann@example.com")["id"]
    assert diagnostics_admin_service.reset_library(confirm=True)["ok"]
    assert db.list_dramas() == [] and db.auth_list_users() == []
    assert _new("New") > title
    assert auth_service.add_user("ben@example.com")["id"] > person


def test_after_a_reset_the_pc_goes_on_following_what_a_person_followed(isolated_db):
    ann = auth_service.add_user("ann@example.com")["id"]
    src_store.track_series("site", "s1", "Hers", follower_id=ann)
    phone_sync.apply(ann, [{"key": "t:1:/s/hers", "kind": "tracked", "payload": "{}", "updated_ms": 1, "deleted": False}])
    assert diagnostics_admin_service.reset_library(confirm=True)["ok"]
    assert src_store.followers() == {("site", "s1"): {0}}
    assert phone_sync.rows_since(ann, 0)[0] == []


# ---- what a person saved stays theirs -------------------------------------------------------------

THEMES = {"ann": "dark", "ben": "sepia", "cid": "oled"}


def _things_of(name, uid):
    did = db.create_drama(title_en=name, owner_user_id=uid)
    db.create_shared_glossary_group(name, uid)
    # The removed Discover catalogue's table stays in old libraries, so a restore still maps its owner column.
    with db.get_conn() as conn:
        conn.execute("INSERT INTO known_titles (title_original, created_by_user_id) VALUES (?, ?)", (name, uid))
    with db.spending_for(uid):
        db.log_usage(did, "claude", "m", "translate", estimated_cost_usd=uid + 0.5)
        db.create_bulk_job(did, "claude", "m", "submitted", [], provider_batch_id=name)
    account_prefs_service.update(uid, {"theme": THEMES[name]})
    quick_video_service.set_profile(db.save_preset(name, options_json="{}"), uid)
    db.set_app_setting(f"glossary.name_marks.{uid}", {name: {"mark": "right"}})
    user_caps.set_jobs_per_day(uid, 10 + uid)
    db.set_series_auto_pipeline(db.create_series(name), json.dumps(
        {"on": True, "ceiling_usd": 2.0, "by": {"user_id": uid}}))
    return {"id": uid, "drama_id": did, "step": "export", "status": "waiting", "user_id": uid}


@pytest.fixture
def three_people(isolated_db):
    """A backup in which Ann is account 1, Ben 2 and Cid 3. On this PC Ben was added first and Ann second, so each has the
    other's old id, and Cid was never added. Returns the backup and the ids here."""
    old = {name: auth_service.add_user(f"{name}@example.com")["id"] for name in THEMES}
    db.set_app_setting(queue_service.QUEUE_KEY, {
        "version": queue_service.QUEUE_VERSION, "state": "running", "next_id": 9,
        "items": [_things_of(name, uid) for name, uid in old.items()]})
    data = _backup_bytes()
    ben, ann = _new_pc("ben@example.com", "ann@example.com")
    assert (ben, ann) == (old["ann"], old["ben"])
    return data, ann, ben


def test_each_person_gets_their_own_rows(three_people):
    data, ann, ben = three_people
    _restore(data)
    for table, column, name in (("dramas", "owner_user_id", "title_en"),
                                ("shared_glossary_groups", "owner_user_id", "name"),
                                ("known_titles", "created_by_user_id", "title_original"),
                                ("bulk_jobs", "user_id", "provider_batch_id")):
        with db.get_conn() as conn:
            owners = dict(conn.execute(f"SELECT {name}, {column} FROM {table}").fetchall())
        assert owners == {"ann": ann, "ben": ben, "cid": None}, table
    assert (db.get_logged_user_month_spend(ann), db.get_logged_user_month_spend(ben)) == (1.5, 2.5)


def test_each_person_gets_their_own_settings(three_people):
    data, ann, ben = three_people
    _restore(data)
    assert [account_prefs_service.get(uid) for uid in (ann, ben)] == [{"theme": "dark"}, {"theme": "sepia"}]
    assert [user_caps.jobs_per_day(uid) for uid in (ann, ben)] == [11, 12]
    assert [list(db.get_app_setting(f"glossary.name_marks.{uid}")) for uid in (ann, ben)] == [["ann"], ["ben"]]
    profiles = {p["id"]: p["name"] for p in db.list_presets()}
    assert [profiles[quick_video_service.chosen_profile_id(uid)] for uid in (ann, ben)] == ["ann", "ben"]


def test_a_job_limit_set_since_the_backup_stays(isolated_db):
    ann, ben = (auth_service.add_user(f"{n}@example.com")["id"] for n in ("ann", "ben"))
    user_caps.set_jobs_per_day(ann, 20)
    user_caps.set_jobs_per_day(ben, 5)
    data = _backup_bytes()
    user_caps.set_jobs_per_day(ann, 3)
    _restore(data)
    assert [user_caps.jobs_per_day(uid) for uid in (ann, ben)] == [3, 5]


def test_auto_run_and_the_queue_go_on_as_the_same_person_or_not_at_all(three_people):
    """Without an account either would go on as the PC's owner, who may run anything."""
    data, ann, ben = three_people
    _restore(data)
    runs = {s["name"]: series_auto_service._read(s["id"]) for s in db.list_series()}
    assert {n: (r["on"], r["by"]["user_id"]) for n, r in runs.items()} == {
        "ann": (True, ann), "ben": (True, ben), "cid": (False, None)}
    titles = {d["id"]: d["title_en"] for d in db.list_dramas()}
    queued = db.get_app_setting(queue_service.QUEUE_KEY)["items"]
    assert {titles[i["drama_id"]]: i["user_id"] for i in queued} == {"ann": ann, "ben": ben}


def test_the_check_names_who_has_no_account_here(three_people):
    data, _ann, _ben = three_people
    assert lbr.check_backup(data)["people_missing"] == ["cid@example.com"]


def test_the_check_names_no_one_where_the_backups_accounts_come_along(isolated_db):
    auth_service.add_user("ann@example.com")
    data = _backup_bytes()
    _new_pc()
    assert lbr.check_backup(data)["people_missing"] == []


def test_every_column_that_names_an_account_is_matched_by_a_restore(isolated_db):
    """A table forgotten in library_restore_sql's lists gives its restored rows to whoever has the old id here. Nothing in
    the schema says what a column refers to, so its name decides: user_id or *_user_id."""
    src_store.list_tracked_series()     # makes sources.db
    # Never a backup's rows: who may sign in and what they may do, and what a restore leaves empty.
    own = {(t, "user_id") for t in (*auth_service.RESTORE_KEPT_TABLES, *library_restore_service._RESTORE_EMPTIED_TABLES)}
    for path, known in ((db.DB_PATH, own | set(library_restore_sql._ACCOUNT_ID_COLUMNS)),
                        (src_store.db_path(), set(library_restore_sql._SOURCES_ACCOUNT_COLUMNS))):
        with contextlib.closing(sqlite3.connect(path)) as conn:
            tables = [t for t, in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
            named = {(t, r[1]) for t in tables for r in conn.execute(f'PRAGMA table_info("{t}")')
                     if re.search(r"(^|_)user_id$", r[1])}
        assert named - known == set()


# ---- a folder that can't be moved ------------------------------------------------------------------

def test_a_title_folder_that_cannot_be_moved_does_not_hold_back_the_others(isolated_db, monkeypatch):
    dids = [_new(f"Title {n}") for n in range(3)]
    for did in dids:
        _write(os.path.join("dramas", str(did), "source.wav"), b"RIFF")
    data = _db_only_backup()
    real, stuck = os.rename, str(dids[1])

    def rename(src, dst, *args, **kwargs):
        if os.path.basename(src) == stuck and os.path.basename(os.path.dirname(src)) == "dramas":
            raise PermissionError(13, "in use")
        return real(src, dst, *args, **kwargs)
    monkeypatch.setattr(os, "rename", rename)
    result = _restore(data)
    back = [os.path.isfile(os.path.join(db.LIBRARY_DIR, "dramas", str(d), "source.wav")) for d in dids]
    assert back == [True, False, True]
    assert result["previous_library_kept"] is True
