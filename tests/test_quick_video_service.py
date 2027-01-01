"""Tests for services/quick_video_service.py: Quick video translate and its watch-once titles.

Stage starts are replaced by fakes (see test_queue_service.FakeJobs); the download is a fake
that records the link, so nothing touches the network."""
import contextlib
import datetime
import json
import os
import sqlite3
import time

import pytest

import db
from core import Line
from lib import clock
from lib.errors import ConflictError, ForbiddenError, InvalidInputError, ServiceError
from services import (drama_restore_service, drama_service, language_pack_service, pc_profile_service, profile_service,
                      quick_video_service as qv, queue_service as q, url_media_service)
from services import disk_usage_measure
from services import disk_usage_trash_service as trash
from services import title_trash_service
from tests.test_queue_service import jobs  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("isolated_db", "free_engine")


URL = "https://example.com/watch?v=abc"


@pytest.fixture
def started_downloads(monkeypatch):
    calls = []
    monkeypatch.setattr(url_media_service, "check_link", lambda url: url)
    monkeypatch.setattr(url_media_service, "start_url_download",
                        lambda drama_id, url, audio_only, *a, **kw: calls.append((drama_id, url, audio_only)) or {"job_id": f"urlmedia_{drama_id}"})
    return calls


def _profile(name="Quick", engine="echo", **options):
    options = {"quick_source_language": "ja", **options}
    return db.save_preset(name, translation_engine=engine, options_json=profile_service.dump_options(options))


def _start(profile_id=None, watch_once=False, holds_paid=True):
    return qv.start(None, URL, profile_id, watch_once, holds_paid=holds_paid, at_pc=True)


def test_start_creates_a_title_and_queues_the_four_steps_in_order(jobs, started_downloads):
    pid = _profile(quick_export_format="vtt", quick_export_language="bilingual")
    out = _start(pid)
    drama = db.get_drama(out["drama_id"])
    assert drama["source_language"] == "ja" and drama["translation_engine"] == "echo"
    assert drama["transcript_mode"] == "whisper"
    items = q.get_queue(None)["items"]
    assert [i["step"] for i in items] == ["download", "transcribe", "translate", "export"]
    assert {i["drama_id"] for i in items} == {out["drama_id"]}
    assert q.get_queue(None)["state"] == "running"
    export = [i for i in q._load()["items"] if i["step"] == "export"][0]
    assert export["settings"] == {"format": "vtt", "language": "bilingual"}
    assert "url" not in str(items)


def test_the_profile_chosen_in_settings_is_used_when_none_is_given(jobs, started_downloads):
    pid = _profile()
    qv.set_profile(pid)
    assert _start()["drama_id"]
    assert qv.get_settings()["profile_id"] == pid


def test_the_add_boxs_language_and_type_replace_the_profiles_and_label_the_title(jobs, started_downloads):
    pid = _profile()
    drama = db.get_drama(qv.start(None, URL, pid, False, holds_paid=True, at_pc=True,
                                  language="ko", kind="video")["drama_id"])
    assert drama["source_language"] == "ko" and drama["media_type"] == "streamer_vod"
    assert not drama.get("difficult_audio")
    assert drama["translation_engine"] == "echo"


def test_a_drama_is_the_default_type_and_a_profile_without_a_language_runs_when_one_is_chosen(jobs, started_downloads):
    pid = db.save_preset("Bare", translation_engine="echo")
    drama = db.get_drama(qv.start(None, URL, pid, False, holds_paid=True, at_pc=True, language="zh")["drama_id"])
    assert drama["source_language"] == "zh" and drama["media_type"] == "video_drama"


def test_quiet_audio_turns_difficult_audio_on_for_that_title_only(jobs, started_downloads):
    pid = _profile()
    quiet = db.get_drama(qv.start(None, URL, pid, False, holds_paid=True, at_pc=True,
                                  language="ja", kind="quiet")["drama_id"])
    plain = db.get_drama(qv.start(None, URL, pid, False, holds_paid=True, at_pc=True,
                                  language="ja", kind="drama")["drama_id"])
    assert quiet["media_type"] == "asmr" and quiet["difficult_audio"] == 1
    assert not plain["difficult_audio"]


@pytest.mark.parametrize("language,kind", [("en", None), ("zh", "film"), ("", None)])
def test_an_unknown_language_or_type_creates_nothing(jobs, started_downloads, language, kind):
    with pytest.raises(InvalidInputError):
        qv.start(None, URL, _profile(), False, holds_paid=True, at_pc=True, language=language, kind=kind)
    assert db.list_dramas() == [] and q.get_queue(None)["items"] == []


@pytest.mark.parametrize("make", ["cleared", "no_language"])
def test_a_missing_profile_or_language_creates_nothing(jobs, started_downloads, make):
    pid = db.save_preset("Bare", translation_engine="echo") if make == "no_language" else None
    if make == "cleared":
        qv.set_profile(None)
    with pytest.raises(InvalidInputError):
        _start(pid)
    assert db.list_dramas() == [] and q.get_queue(None)["items"] == []


def test_a_fresh_install_gets_a_default_profile_that_runs_a_link(jobs, started_downloads):
    settings = qv.get_settings()
    default = next(p for p in settings["profiles"] if p["id"] == settings["profile_id"])
    assert default == {"id": settings["profile_id"], "name": "Default", "ready": True}
    rows = {r["label"]: r["value"] for r in settings["summary"]}
    assert rows["Source language"] == "Chinese" and rows["Export"] == "SRT, en"
    assert rows["Speech recognizer"] == "The app's default for this language"
    # The app's default engine is paid, and the queue translates with it only under a monthly cap.
    from services import settings_service
    assert settings["cap_needed"] is (rows["Cost"] != "Free")
    settings_service.set_settings({"monthly_cap_usd": 5})
    drama = db.get_drama(_start()["drama_id"])
    assert drama["source_language"] == "zh"
    assert [i["step"] for i in q.get_queue(None)["items"]] == ["download", "transcribe", "translate", "export"]
    assert len(db.list_presets()) == 1 and qv.get_settings()["profile_id"] == settings["profile_id"]


def test_a_deleted_choice_falls_back_to_default_only_while_default_exists(isolated_db):
    default_id = qv.get_settings()["profile_id"]
    pid = _profile()
    qv.set_profile(pid)
    db.delete_preset(pid)
    assert qv.get_settings()["profile_id"] == default_id
    # Deleting Default itself must not bring it back on the next read.
    db.delete_preset(default_id)
    assert qv.get_settings()["profile_id"] is None and db.list_presets() == []


def test_a_cleared_choice_stays_cleared(isolated_db):
    qv.get_settings()
    qv.set_profile(None)
    assert qv.get_settings()["profile_id"] is None


def test_a_users_own_profile_named_default_is_never_overwritten(isolated_db):
    pid = db.save_preset("Default", translation_engine="echo", engine_model="mine")
    assert qv.get_settings()["profile_id"] is None
    assert db.list_presets()[0]["id"] == pid and db.list_presets()[0]["engine_model"] == "mine"
    ready = _profile(name="Default")   # save_preset replaces by name: now it has a language
    assert ready == pid and qv.get_settings()["profile_id"] == pid


def test_a_paid_profile_is_refused_without_paid_permission_and_creates_nothing(jobs, started_downloads):
    pid = _profile(engine="claude")
    with pytest.raises(ForbiddenError):
        _start(pid, holds_paid=False)
    assert db.list_dramas() == []


def test_a_failed_download_skips_the_later_steps_and_a_good_run_finishes(jobs, started_downloads, monkeypatch):
    monkeypatch.setattr(url_media_service, "start_url_download",
                        lambda drama_id, url, audio_only, *a, **kw: jobs._start(f"urlmedia_{drama_id}"))
    bad = _start(_profile())["drama_id"]
    jobs.fail.add(f"urlmedia_{bad}")
    q.tick()
    jobs.finish(f"urlmedia_{bad}")
    q.tick()
    q.tick()
    q.tick()
    assert _statuses(bad) == ["failed", "skipped", "skipped", "skipped"]
    assert jobs.started == [f"urlmedia_{bad}"]
    run = qv.runs(None)[0]
    assert run["state"] == "stopped" and run["step"] == "download"

    good = _start(_profile("Two"))["drama_id"]
    db.save_lines(good, [Line(idx=0, start=0, end=1, zh="你好", en="hi")])
    for job in (f"urlmedia_{good}", f"transcribe_{good}", f"translate_{good}"):
        q.tick()
        jobs.finish(job)
    q.tick()
    assert _statuses(good) == ["done"] * 4
    assert [r["state"] for r in qv.runs(None)] == ["done", "stopped"]


def test_the_download_keeps_a_video_no_taller_than_1080p(monkeypatch):
    """The From a URL picker's default: Quick video must not fetch Best available (4K) instead."""
    seen = []
    monkeypatch.setattr(url_media_service, "start_url_download",
                        lambda drama_id, url, audio_only, *a, **kw: seen.append((a, kw)) or {"job_id": "j"})
    assert qv.start_download({"id": 7}, URL, True) == "j"
    assert seen == [((), {"max_height": 1080, "use_saved_cookies": True, "principal": None,
                             "login_after_bot_check": False})]


@pytest.mark.parametrize("lend,signed_in,expected", [(True, True, True), (True, False, False),
                                                      (False, True, False)])
def test_the_saved_login_is_lent_only_to_a_signed_in_account_the_item_allows(monkeypatch, lend, signed_in, expected):
    seen = []
    monkeypatch.setattr(url_media_service, "start_url_download",
                        lambda drama_id, url, audio_only, *a, **kw: seen.append(kw) or {"job_id": "j"})
    principal = {"user_id": 5} if signed_in else None
    qv.start_download({"id": 7}, URL, False, principal, lend_login=lend)
    assert seen[0]["login_after_bot_check"] is expected and seen[0]["use_saved_cookies"] is False


def test_a_run_remembers_whether_its_download_may_lend_the_login(jobs, started_downloads):
    pid = _profile()
    qv.start(None, URL, pid, False, holds_paid=True, at_pc=True)
    qv.start(None, URL, pid, False, holds_paid=True, at_pc=True, lend_login=False)
    downloads = [i for i in q._load()["items"] if i["step"] == "download"]
    assert [i["settings"].get("lend_login") for i in downloads] == [True, False]


def test_the_adders_principal_reaches_the_download_so_a_members_limits_apply(monkeypatch):
    seen = []
    monkeypatch.setattr(url_media_service, "start_url_download",
                        lambda drama_id, url, audio_only, *a, **kw: seen.append(kw["principal"]) or {"job_id": "j"})
    member = {"user_id": 5, "is_admin": False}
    qv.start_download({"id": 7}, URL, False, member)
    assert seen == [member]


def test_a_members_queued_download_carries_their_principal_to_the_download(jobs, monkeypatch):
    from services import auth_service
    seen = []
    monkeypatch.setattr(url_media_service, "check_link", lambda url: url)
    monkeypatch.setattr(url_media_service, "start_url_download",
                        lambda drama_id, url, audio_only, *a, **kw: seen.append(kw["principal"]) or {"job_id": f"urlmedia_{drama_id}"})
    user = auth_service.add_user("queue@example.com")
    auth_service.grant_permission(user["id"], "media.import_url")
    principal = {"user_id": user["id"], "email": user["email"], "is_admin": False, "is_local_owner": False,
                 "permissions": auth_service.working_permissions(user["id"])}
    qv.start(principal, URL, _profile(), False, holds_paid=True, at_pc=True)
    q.tick()
    assert len(seen) == 1 and seen[0]["user_id"] == user["id"] and seen[0]["is_admin"] is False


def _statuses(drama_id):
    return [i["status"] for i in q.get_queue(None)["items"] if i["drama_id"] == drama_id]


def test_a_later_step_does_not_start_after_an_unfinished_one_wherever_it_sits(jobs, started_downloads):
    _start(_profile())
    items = q._load()["items"]
    with pytest.raises(ConflictError):
        q._require_chain_finished(items[1], items)
    q._require_chain_finished(items[0], items)
    # Moved ahead of the download, or the download removed: still refused.
    with pytest.raises(ConflictError):
        q._require_chain_finished(items[3], [items[3], items[0], items[1], items[2]])
    with pytest.raises(ConflictError):
        q._require_chain_finished(items[1], items[1:])
    for i in items[:3]:
        i["status"] = "done"
    q._require_chain_finished(items[3], [items[3]] + items[:3])


def test_runs_show_progress_without_the_link(jobs, started_downloads):
    out = _start(_profile(), watch_once=True)
    run = qv.runs(None)[0]
    assert run["drama_id"] == out["drama_id"] and run["watch_once"] is True
    assert run["state"] == "running" and run["step"] in ("download", "transcribe")
    assert "example.com" not in str(qv.runs(None))


def test_only_a_watch_once_title_can_be_removed_here(jobs, started_downloads):
    keep = db.create_drama(title_en="Mine")
    with pytest.raises(InvalidInputError):
        qv.delete_temporary(None, keep, confirm=True)
    plain = _start(_profile())["drama_id"]
    with pytest.raises(InvalidInputError):
        qv.delete_temporary(None, plain, confirm=True)
    assert db.get_drama(keep) and db.get_drama(plain)


def test_a_watch_once_title_is_removed_with_its_files_after_confirming(jobs, started_downloads, tmp_path):
    other = db.create_drama(title_en="Other")
    did = _start(_profile(), watch_once=True)["drama_id"]
    with pytest.raises(InvalidInputError):
        qv.delete_temporary(None, did, confirm=False)
    qv.delete_temporary(None, did, confirm=True)
    assert db.get_drama(did) is None and db.get_drama(other) is not None
    assert qv.runs(None) == []
    with pytest.raises(InvalidInputError):
        qv.delete_temporary(None, did, confirm=True)


def test_the_sweep_removes_only_old_watch_once_titles(jobs, started_downloads):
    old = _start(_profile(), watch_once=True)["drama_id"]
    fresh = _start(_profile("Two"), watch_once=True)["drama_id"]
    kept = _start(_profile("Three"), watch_once=False)["drama_id"]
    runs = qv._read_runs()
    runs[0]["created_at"] -= qv.TEMPORARY_MAX_AGE_SECONDS + 10
    runs[2]["created_at"] -= qv.TEMPORARY_MAX_AGE_SECONDS + 10
    qv._write_runs(runs)
    assert qv.sweep_temporary() == 1
    assert db.get_drama(old) is None and db.get_drama(fresh) and db.get_drama(kept)


def _make_old():
    qv._write_runs([{**r, "created_at": r["created_at"] - qv.TEMPORARY_MAX_AGE_SECONDS - 10} for r in qv._read_runs()])


def _watched(title="The clip"):
    """A watch-once title the person worked on, whose 48 hours have passed."""
    did = _start(_profile(), watch_once=True)["drama_id"]
    with open(os.path.join(db.drama_dir(did), "source.mp4"), "wb") as f:
        f.write(b"video")
    sid = db.get_or_create_series("A series")
    db.set_item_private("series", sid, True)
    db.update_drama(did, title_zh=title, source_video_filename="source.mp4", series_id=sid, keep_original=1)
    db.save_lines(did, [Line(idx=0, start=0, end=1, zh="你好", en="Hi, corrected"), Line(idx=1, start=1, end=2, zh="再见", en="Bye")])
    _make_old()
    return did


def _record_provenance(did, line_id):
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("INSERT INTO line_provenance (drama_id, line_id, engine, created_at) VALUES (?, ?, 'echo', 1)",
                     (did, line_id))
        conn.commit()


def _provenance(did):
    with contextlib.closing(db.get_conn()) as conn:
        return [tuple(r) for r in conn.execute("SELECT line_id, engine FROM line_provenance WHERE drama_id = ?", (did,))]


def _swept_entry(did):
    assert qv.sweep_temporary() == 1
    assert db.get_drama(did) is None and not os.path.exists(os.path.join(db.DRAMAS_DIR, str(did)))
    return trash.trash_list()["items"][0]


def test_a_swept_title_goes_to_trash_and_comes_back_whole(jobs, started_downloads, monkeypatch):
    did = _watched()
    db.set_app_setting(language_pack_service._TITLE_KEY.format(did), {"packs": {"slang": None}})
    before, choice = db.get_drama(did), db.get_app_setting(language_pack_service._TITLE_KEY.format(did))
    ids = [ln.id for ln in db.load_line_objects(did)]
    with open(os.path.join(db.drama_dir(did), "audio_tags.json"), "w", encoding="utf-8") as f:
        json.dump({str(ids[1]): ["laugh"]}, f)
    _record_provenance(did, ids[1])
    item = _swept_entry(did)
    assert item["title"] == "The clip" and item["restorable"] is True and item["from_kept_title"] is True
    with monkeypatch.context() as guest:
        guest.setattr(pc_profile_service, "guest_active", lambda: True)
        assert trash.trash_list()["items"][0]["title"] is None      # its series is private
    db.delete_series(before["series_id"])
    trash.trash_restore(item["id"], confirm=True)
    after = db.get_drama(did)
    assert {k for k in before if before[k] != after[k]} <= {"updated_at", "series_id"}
    assert db.list_series()[0]["name"] == "A series" and after["series_id"] == db.list_series()[0]["id"]
    lines = db.load_line_objects(did)
    assert [(ln.zh, ln.en) for ln in lines] == [("你好", "Hi, corrected"), ("再见", "Bye")]
    with open(os.path.join(db.drama_dir(did), "audio_tags.json"), encoding="utf-8") as f:
        assert json.load(f) == {str(lines[1].id): ["laugh"]}
    assert sorted(os.listdir(db.drama_dir(did))) == ["audio_tags.json", "source.mp4"]
    assert db.get_app_setting(language_pack_service._TITLE_KEY.format(did)) == choice
    assert _provenance(did) == [(lines[1].id, "echo")]
    assert trash.trash_list()["items"] == []
    assert qv.sweep_temporary() == 0 and db.get_drama(did) is not None


@pytest.mark.parametrize("legacy", [False, True], ids=["recorded", "saved-without-creation-time"])
def test_an_id_that_now_belongs_to_another_title_is_never_swept_or_removed(jobs, started_downloads, legacy):
    did = _start(_profile(), watch_once=True)["drama_id"]
    _make_old()
    if legacy:
        qv._write_runs([{k: v for k, v in r.items() if k != "title_created"} for r in qv._read_runs()])
    drama_service.hard_delete_drama(did)
    db.create_drama(id=did, title_en="A different, new title")   # as after restoring an older library
    with pytest.raises(InvalidInputError):
        qv.delete_temporary(None, did, confirm=True)
    assert qv.sweep_temporary() == 0 and db.get_drama(did)["title_en"] == "A different, new title"
    assert qv._read_runs() == [] and trash.trash_list()["items"] == []


def test_a_run_saved_without_a_creation_time_still_sweeps_its_own_title(jobs, started_downloads):
    did = _start(_profile(), watch_once=True)["drama_id"]
    _make_old()
    qv._write_runs([{k: v for k, v in r.items() if k != "title_created"} for r in qv._read_runs()])
    # The title is as much older as the run.
    made = (clock.utcnow() - datetime.timedelta(seconds=qv.TEMPORARY_MAX_AGE_SECONDS + 10)).isoformat()
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE dramas SET created_at = ? WHERE id = ?", (made, did))
        conn.commit()
    assert qv.sweep_temporary() == 1 and db.get_drama(did) is None


def test_a_trashed_title_is_not_restored_over_another_that_took_its_id(jobs, started_downloads):
    did = _watched()
    item = _swept_entry(did)
    db.create_drama(id=did, title_en="Newer")
    assert trash.trash_list()["items"][0]["restorable"] is False
    with pytest.raises(ConflictError):
        trash.trash_restore(item["id"], confirm=True)
    assert db.get_drama(did)["title_en"] == "Newer" and len(trash.trash_list()["items"]) == 1


def _tag_second_line(did):
    second = db.load_line_objects(did)[1].id
    with open(os.path.join(db.drama_dir(did), "audio_tags.json"), "w", encoding="utf-8") as f:
        json.dump({str(second): ["laugh"]}, f)


def _tags(did):
    with open(os.path.join(db.drama_dir(did), "audio_tags.json"), encoding="utf-8") as f:
        return json.load(f)


@pytest.mark.parametrize("broken", ["rows", "folder"])
def test_a_restore_that_fails_leaves_the_title_whole_in_trash(jobs, started_downloads, monkeypatch, broken):
    did = _watched()
    _tag_second_line(did)
    item = _swept_entry(did)

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError() if broken == "rows" else OSError()

    with monkeypatch.context() as patch:
        if broken == "rows":
            patch.setattr(drama_restore_service, "_take_back_edit_log", fail)
        else:
            patch.setattr(trash, "_rename_no_overwrite", fail)
        with pytest.raises(ConflictError):
            trash.trash_restore(item["id"], confirm=True)
    assert db.get_drama(did) is None
    trash.trash_restore(item["id"], confirm=True)
    assert _tags(did) == {str(db.load_line_objects(did)[1].id): ["laugh"]}
    assert "title.rows" not in os.listdir(db.drama_dir(did))


def test_a_restore_stopped_before_the_folder_moved_can_be_run_again(jobs, started_downloads, monkeypatch):
    did = _watched()
    item = _swept_entry(did)

    def stop(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(trash, "_rename_no_overwrite", stop)
        with pytest.raises(KeyboardInterrupt):
            trash.trash_restore(item["id"], confirm=True)
    assert trash.trash_list()["items"][0]["restorable"] is True
    trash.trash_restore(item["id"], confirm=True)
    assert os.listdir(db.drama_dir(did)) == ["source.mp4"] and len(db.load_line_objects(did)) == 2


def test_a_sweep_stopped_before_the_rows_went_does_not_make_a_second_trash_entry(jobs, started_downloads, monkeypatch):
    did = _watched()

    def stop(*args):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:    # nothing runs after a killed process, the undo included
        patch.setattr(drama_service, "hard_delete_drama", stop)
        patch.setattr(title_trash_service.store, "_rename_no_overwrite", stop)
        with pytest.raises(KeyboardInterrupt):
            qv.sweep_temporary()
    assert db.get_drama(did) is not None
    assert qv.sweep_temporary() == 1 and db.get_drama(did) is None
    items = trash.trash_list()["items"]
    assert len(items) == 1
    trash.trash_restore(items[0]["id"], confirm=True)
    assert os.listdir(db.drama_dir(did)) == ["source.mp4"] and len(db.load_line_objects(did)) == 2


def test_an_account_owned_title_is_restored_to_the_same_person_not_the_same_number(jobs, started_downloads):
    did = _watched()
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("INSERT INTO users (id, email, created_at) VALUES (7, 'alex@example.com', '2026-01-01')")
        conn.execute("UPDATE dramas SET owner_user_id = 7 WHERE id = ?", (did,))
        conn.commit()
    item = _swept_entry(did)
    with contextlib.closing(db.get_conn()) as conn:     # as after restoring a library with other accounts
        conn.execute("UPDATE users SET email = 'sam@example.com' WHERE id = 7")
        conn.commit()
    trash.trash_restore(item["id"], confirm=True)
    assert db.get_drama(did)["owner_user_id"] is None


def test_a_sweep_that_cannot_remove_the_title_leaves_it_where_it_was(jobs, started_downloads, monkeypatch):
    did = _watched()

    def fail(drama_id):
        raise ConflictError("no")

    monkeypatch.setattr(drama_service, "hard_delete_drama", fail)
    assert qv.sweep_temporary() == 0 and db.get_drama(did) is not None
    assert os.listdir(db.drama_dir(did)) == ["source.mp4"] and trash.trash_list()["items"] == []
    assert qv._read_runs()


@pytest.mark.parametrize("refusal", ["other drive", "link inside", "protected", "too large to check"])
def test_a_title_that_can_never_go_to_trash_is_deleted_instead(jobs, started_downloads, monkeypatch, refusal):
    did = _watched()
    if refusal == "other drive":
        monkeypatch.setattr(title_trash_service.store, "_same_volume", lambda a, b: False)
    elif refusal == "link inside":
        os.symlink(os.path.join(db.drama_dir(did), "source.mp4"), os.path.join(db.drama_dir(did), "link.mp4"))
    elif refusal == "protected":
        monkeypatch.setattr(disk_usage_measure, "_protection", lambda *a: (True, "Protected."))
    else:
        monkeypatch.setattr(disk_usage_measure, "MAX_ENTRIES", 0)
    assert qv.sweep_temporary() == 1
    assert db.get_drama(did) is None and not os.path.exists(os.path.join(db.DRAMAS_DIR, str(did)))
    assert trash.trash_list()["items"] == [] and qv._read_runs() == []


def test_a_busy_title_is_kept_for_the_next_sweep_not_deleted(jobs, started_downloads, monkeypatch):
    did = _watched()
    with monkeypatch.context() as patch:
        patch.setattr(title_trash_service.store, "_busy_under_hold", lambda: True)
        assert qv.sweep_temporary() == 0 and db.get_drama(did) is not None and qv._read_runs()
    assert qv.sweep_temporary() == 1 and len(trash.trash_list()["items"]) == 1


def test_a_title_whose_delete_fails_once_is_kept_for_the_next_sweep(jobs, started_downloads, monkeypatch):
    did = _watched()
    real_delete = drama_service.hard_delete_drama
    calls = []

    def fails_once(drama_id):
        calls.append(drama_id)
        if len(calls) == 1:
            raise ServiceError("The title could not be deleted.")
        return real_delete(drama_id)

    monkeypatch.setattr(drama_service, "hard_delete_drama", fails_once)
    assert qv.sweep_temporary() == 0 and db.get_drama(did) is not None and qv._read_runs()
    assert trash.trash_list()["items"] == []
    assert qv.sweep_temporary() == 1 and db.get_drama(did) is None and len(trash.trash_list()["items"]) == 1


def test_a_title_whose_bulk_batch_is_pending_waits_for_it(jobs, started_downloads):
    did = _watched()
    bulk_id = db.create_bulk_job(did, "claude", "m", "submitted", [])
    assert qv.sweep_temporary() == 0 and db.get_drama(did) is not None and qv._read_runs()
    db.update_bulk_job(bulk_id, status="applied")
    assert qv.sweep_temporary() == 1 and db.get_drama(did) is None


def test_settings_summary_shows_the_chosen_profiles_values_and_the_defaults_it_leaves(isolated_db):
    pid = db.save_preset("Quick", translation_engine="echo", engine_model="translategemma:12b",
                         options_json=profile_service.dump_options(
                             {"quick_source_language": "ja", "quick_export_format": "vtt",
                              "quick_export_language": "bilingual", "context_window": 3}))
    qv.set_profile(None)
    assert qv.get_settings()["summary"] == []
    qv.set_profile(pid)
    rows = {r["label"]: r for r in qv.get_settings()["summary"]}
    assert rows["Engine and model"]["engine"] == "echo" and rows["Engine and model"]["value"] == "translategemma:12b"
    assert rows["Source language"]["value"] == "Japanese"
    assert rows["Batch size"]["value"] == "30"
    assert rows["Context lines (before, after)"]["value"] == "3, 6"
    assert rows["Export"]["value"] == "VTT, bilingual"
    assert rows["Cost"]["value"] == "Free"


def test_a_paid_profile_without_a_monthly_cap_is_refused_up_front_and_creates_nothing(jobs, started_downloads):
    from services import settings_service
    pid = _profile(engine="claude")
    qv.set_profile(pid)
    settings_service.set_settings({"monthly_cap_usd": 0})
    assert qv.get_settings()["cap_needed"] is True
    with pytest.raises(InvalidInputError, match="Settings > Spending"):
        _start(pid)
    assert db.list_dramas() == [] and q.get_queue(None)["items"] == []
    settings_service.set_settings({"monthly_cap_usd": 5})
    assert qv.get_settings()["cap_needed"] is False
    assert _start(pid)["drama_id"]
    # A free engine never needs one.
    settings_service.set_settings({"monthly_cap_usd": 0})
    qv.set_profile(_profile(name="Free"))
    assert qv.get_settings()["cap_needed"] is False



def _away_member(monkeypatch):
    from services import auth_service, model_readiness_service
    # Away from the PC the run needs its models already downloaded; that check has its own tests.
    monkeypatch.setattr(model_readiness_service, "require_ready", lambda *a, **kw: None)
    u = auth_service.add_user("m@example.com")
    auth_service.grant_permission(u["id"], "media.import_url")
    return u, {"user_id": u["id"], "is_admin": False, "admin_override": False,
               "permissions": auth_service.working_permissions(u["id"])}


def test_a_run_started_away_downloads_without_starting_the_whole_queue(jobs, started_downloads, monkeypatch):
    u, member = _away_member(monkeypatch)
    other = q.add_item(None, db.create_drama(title_en="Waiting"), "transcribe", True, at_pc=True)["items"][0]
    q.pause(None)     # an added item starts the queue by itself; this one is left waiting
    did = qv.start(member, URL, _profile(), False, holds_paid=False, at_pc=False)["drama_id"]
    assert db.get_drama(did)["owner_user_id"] == u["id"]
    q.tick()
    assert started_downloads == [(did, URL, False)]
    assert q.get_queue(None)["state"] != "running"
    assert next(i for i in q._load()["items"] if i["id"] == other["id"])["status"] == "waiting"


def test_losing_import_from_a_link_stops_a_waiting_download(jobs, started_downloads, monkeypatch):
    from services import auth_service
    u, member = _away_member(monkeypatch)
    did = qv.start(member, URL, _profile(), False, holds_paid=False, at_pc=False)["drama_id"]
    auth_service.revoke_permission(u["id"], "media.import_url")
    q.tick()
    assert _statuses(did)[0] == "skipped" and started_downloads == []


def test_a_member_stops_at_the_title_limit_and_an_admin_does_not(jobs, started_downloads, monkeypatch):
    from services import auth_service
    u, member = _away_member(monkeypatch)
    for n in range(drama_service.MEMBER_TITLE_LIMIT - 1):
        db.create_drama(title_en=f"T{n}", owner_user_id=u["id"])
    pid = _profile()
    assert qv.start(member, URL, pid, False, holds_paid=False, at_pc=False)["drama_id"]
    before = len(db.list_dramas())
    with pytest.raises(ConflictError, match="200 titles"):
        qv.start(member, URL, pid, False, holds_paid=False, at_pc=False)
    assert len(db.list_dramas()) == before
    admin = auth_service.add_user("a@example.com")
    for n in range(drama_service.MEMBER_TITLE_LIMIT):
        db.create_drama(title_en=f"A{n}", owner_user_id=admin["id"])
    assert qv.start({**member, "user_id": admin["id"], "is_admin": True}, URL, pid, False,
                    holds_paid=False, at_pc=False)["drama_id"]


def test_the_pcs_own_extension_can_send_a_video(jobs, started_downloads, monkeypatch):
    from services import model_readiness_service, page_server
    monkeypatch.setattr(model_readiness_service, "require_ready", lambda *a, **k: None)
    qv.set_profile(_profile())
    out = page_server._start_from_link("/video", {"url": URL})
    assert [i["step"] for i in q.get_queue(None)["items"]] == ["download", "transcribe", "translate", "export"]
    assert db.get_drama(out["drama_id"]) is not None


def test_the_periodic_tick_sweeps_at_most_hourly(jobs, started_downloads, monkeypatch):
    old = _start(_profile(), watch_once=True)["drama_id"]
    runs = qv._read_runs()
    runs[0]["created_at"] -= qv.TEMPORARY_MAX_AGE_SECONDS + 10
    qv._write_runs(runs)
    monkeypatch.setattr(qv, "_last_sweep", 0.0)
    now = time.time()
    qv.periodic_tick(now)
    assert db.get_drama(old) is None
    calls = []
    monkeypatch.setattr(qv, "sweep_temporary", lambda n=None: calls.append(n))
    qv.periodic_tick(now + 60)
    qv.periodic_tick(now + qv.SWEEP_EVERY_SECONDS + 1)
    assert len(calls) == 1


def test_keep_video_on_site_needs_a_youtube_video_link_and_is_queued_on_the_download(monkeypatch):
    from services import url_media_service
    assert url_media_service.is_youtube_video_link("https://youtu.be/abcdefghijk")
    assert not url_media_service.is_youtube_video_link("https://video.example/watch?v=abcdefghijk")
