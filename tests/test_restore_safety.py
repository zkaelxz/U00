"""What a whole-library restore must never lose: titles and files the backup lacks, media waiting in a kept copy, and the
library folder itself while the restore swaps it."""
import datetime
import errno
import io
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
import types
import zipfile

import pytest

import applog
import background_jobs
import core
import db
from db import library_folder
from jobs import job_launch, job_runner
from lib.errors import ConflictError, InvalidInputError, ServiceError
from services import auth_service, library_copy_media, previous_library_service, series_auto_service
from services import library_admin_service as las
from services import library_backup_restore_service as lbr
from services import library_restore_service as lrs
from services import library_user_backup_service as lub
from sources import store as src_store
from sources.cache import RawCache
from tests.job_helpers import wait_for_job
from tests.test_library_admin_service import (_backup_bytes, _db_only_backup, _leftovers, _new, _restore, _rewrite,
                                              _write, _zip, _zip_db)


def _audio(drama_id, body=b"RIFF", name="source.wav"):
    """Gives a title an audio file the way an upload does: the file and the column naming it."""
    path = _write(os.path.join("dramas", str(drama_id), name), body)
    db.update_drama(drama_id, audio_filename=name)
    return path


def _media(drama_id, name="source.wav"):
    return os.path.join(db.LIBRARY_DIR, "dramas", str(drama_id), name)


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def _kept(marker=".pre_restore_"):
    """The kept copies' full paths, oldest first."""
    parent, base = os.path.split(db.LIBRARY_DIR)
    return [os.path.join(parent, n) for n in sorted(os.listdir(parent)) if n.startswith(base + marker)]


def _restore_refused(data):
    with pytest.raises(ServiceError) as refused:
        _restore(data)
    return refused.value.message


def _one_person_backup(user_id=None):
    st = wait_for_job(lub.start_user_backup(user_id)["job_id"], timeout=20)
    assert st["status"] == "done", st.get("error")
    data = _read(las.admin_artifact_path("user_backup")["path"])
    background_jobs.clear_all_jobs()
    return data


def _delete_previous():
    return previous_library_service.delete("DELETE", previous_library_service.summary()["size_bytes"])


# ---- the wrong zip -------------------------------------------------------------------

class TestABackupThatLacksWhatIsHere:
    def test_one_persons_backup_is_refused_beside_other_titles(self, isolated_db):
        ann = auth_service.add_user("ann@example.com")["id"]
        hers, theirs = _new("Hers"), _new("Theirs")
        db.update_drama(hers, owner_user_id=ann)
        audio = _audio(theirs)
        data = _one_person_backup(ann)
        with pytest.raises(ServiceError) as refused:
            _restore(data)
        assert "one person" in refused.value.message
        assert db.get_drama(hers) and db.get_drama(theirs)
        assert os.path.isfile(audio)
        assert not _leftovers()

    def test_one_persons_backup_still_goes_into_an_empty_library(self, isolated_db):
        ann = auth_service.add_user("ann@example.com")["id"]
        hers = _new("Hers")
        db.update_drama(hers, owner_user_id=ann)
        data = _one_person_backup(ann)
        db.delete_drama(hers)
        assert _restore(data)["restored"] is True
        assert db.get_drama(hers)["title_en"] == "Hers"

    def test_one_persons_backup_keeps_the_library_it_replaces(self, isolated_db):
        """On a PC with one user it holds every title, but no saved voices, shared terms or settings."""
        _new("Mine")
        assert _restore(_one_person_backup())["previous_library_kept"] is True

    def test_a_voice_saved_since_keeps_the_previous_library(self, isolated_db, tmp_path):
        """Its clip comes along with a database-only backup's media, but only the previous database has its entry."""
        _new("A title")
        clip = tmp_path / "clip.wav"
        clip.write_bytes(b"RIFF")
        db.save_voice_bank_entry("In the backup", str(clip))
        data = _db_only_backup()
        db.save_voice_bank_entry("New", str(clip))
        result = _restore(data)
        assert [v["name"] for v in db.list_voice_bank_entries()] == ["In the backup"]
        assert (result["previous_library_kept"], result["files_left_behind"]) == (True, 1)

    def test_titles_made_since_a_full_backup_wait_in_the_previous_library(self, isolated_db):
        _audio(_new("Backed up"))
        data = _backup_bytes()
        later = _new("Made since")
        _audio(later, b"only copy")
        result = _restore(data)
        assert db.get_drama(later) is None
        assert result["previous_library_kept"] is True
        assert (result["titles_left_behind"], result["files_left_behind"]) == (1, 1)
        [kept] = _kept()
        assert _read(os.path.join(kept, "dramas", str(later), "source.wav")) == b"only copy"

    def test_a_title_without_files_also_keeps_the_previous_library(self, isolated_db):
        _new("Backed up")
        data = _backup_bytes()
        _new("Only text")
        assert _restore(data)["previous_library_kept"] is True
        assert len(_kept()) == 1

    def test_a_file_added_since_keeps_the_previous_library(self, isolated_db):
        did = _new("Backed up")
        _audio(did)
        data = _backup_bytes()
        _write(os.path.join("dramas", str(did), "dub_track.wav"), b"a long dub")
        result = _restore(data)
        assert result["previous_library_kept"] is True
        assert (result["titles_left_behind"], result["files_left_behind"]) == (0, 1)
        [kept] = _kept()
        assert _read(os.path.join(kept, "dramas", str(did), "dub_track.wav")) == b"a long dub"

    def test_a_backup_with_everything_in_it_leaves_no_copy(self, isolated_db):
        _audio(_new("Backed up"))
        _write(os.path.join("voice_bank", "clip.wav"), b"clip")
        assert _restore(_backup_bytes())["previous_library_kept"] is False
        assert not _leftovers()

    def test_a_picture_made_by_viewing_a_title_is_no_reason_to_keep_a_copy(self, isolated_db):
        did = _new("Backed up")
        _audio(did)
        data = _backup_bytes()
        _write(os.path.join("dramas", str(did), "reader_cache", "cover_320.webp"), b"thumb")
        _write(os.path.join("dramas", str(did), "desktop.ini"), b"[.ShellClassInfo]")
        assert _restore(data)["previous_library_kept"] is False
        assert not _leftovers()

    def test_a_file_made_again_since_keeps_its_copy(self, isolated_db):
        """A dub made again is as long as the first, so its size says nothing."""
        did = _new("Backed up")
        _audio(did)
        dub = _write(os.path.join("dramas", str(did), "dub_track.wav"), b"first dub")
        os.utime(dub, (time.time() - 3600,) * 2)
        data = _backup_bytes()
        _write(os.path.join("dramas", str(did), "dub_track.wav"), b"other dub")
        result = _restore(data)
        assert _read(_media(did, "dub_track.wav")) == b"first dub"
        assert (result["previous_library_kept"], result["files_left_behind"]) == (True, 1)
        [kept] = _kept()
        assert _read(os.path.join(kept, "dramas", str(did), "dub_track.wav")) == b"other dub"

    def test_the_same_files_with_other_dates_are_no_reason_to_keep_a_copy(self, isolated_db):
        """A restored library's files are as new as the restore, older backups' are not."""
        did = _new("Backed up")
        _audio(did)
        data = _backup_bytes()
        os.utime(_media(did), (time.time() + 86400,) * 2)
        assert _restore(data)["previous_library_kept"] is False
        assert not _leftovers()

    def test_a_title_without_a_date_counts_as_one_the_backup_lacks(self, isolated_db):
        """Its number alone could be another title's."""
        did = _new("From an early version")
        with db.get_conn() as conn:
            conn.execute("UPDATE dramas SET created_at=NULL WHERE id=?", (did,))
        data = _backup_bytes()
        assert lbr.check_backup(data)["titles_missing"] == 1
        result = _restore(data)
        assert (result["previous_library_kept"], result["titles_left_behind"]) == (True, 1)

    def test_two_copies_set_aside_in_one_second_are_both_kept(self, isolated_db):
        _new("Backed up")
        data = _backup_bytes()
        now = int(time.time())
        for stamp in range(now, now + 30):
            os.makedirs(f"{db.LIBRARY_DIR}.pre_restore_{stamp}")
            with open(os.path.join(f"{db.LIBRARY_DIR}.pre_restore_{stamp}", "mine.txt"), "w") as f:
                f.write("an earlier copy")
        _new("Made since")
        assert _restore(data)["previous_library_kept"] is True
        assert len(_kept()) == 31

    def test_a_new_title_never_gets_the_number_of_a_folder_left_in_the_copy(self, isolated_db):
        _new("Backed up")
        data = _backup_bytes()
        later = _new("Made since")
        _audio(later, b"only copy")
        _restore(data)
        assert _new("After the restore") > later

    def test_only_a_backup_without_media_says_the_media_was_kept(self, isolated_db):
        """One without voice clips, beside a library that has some, used to read as "holds only the database"."""
        _audio(_new("Backed up"))
        data = _backup_bytes()
        _write(os.path.join("voice_bank", "clip.wav"), b"clip")
        result = _restore(data)
        assert result["media_kept"] is False


class TestLookingAtABackupFirst:
    """What the confirm shows: the wrong file looks like any other until it has replaced everything."""

    def test_it_says_what_the_backup_and_this_library_hold(self, isolated_db):
        _audio(_new("Backed up"))
        data = _backup_bytes()
        _new("Made since")
        _new("Made last")
        before = sorted(os.listdir(os.path.dirname(db.LIBRARY_DIR)))
        seen = lbr.check_backup(io.BytesIO(data))
        assert (seen["kind"], seen["titles"], seen["library_titles"]) == ("full", 1, 3)
        assert (seen["titles_missing"], seen["titles_missing_names"]) == (2, ["Made last", "Made since"])
        assert seen["refusal"] is None
        made = datetime.datetime.fromisoformat(seen["made_at"])
        assert abs((datetime.datetime.now() - made).total_seconds()) < 600
        assert sorted(os.listdir(os.path.dirname(db.LIBRARY_DIR))) == before
        assert len(db.list_dramas()) == 3

    @pytest.mark.parametrize("bare", [False, True])
    def test_the_database_only_file_is_told_apart(self, isolated_db, bare):
        _audio(_new("Backed up"))
        seen = lbr.check_backup(_database_only_file(bare))
        assert (seen["kind"], seen["titles"], seen["titles_missing"]) == ("db-only", 1, 0)
        made = datetime.datetime.fromisoformat(seen["made_at"]).astimezone()
        assert abs((datetime.datetime.now(datetime.timezone.utc) - made).total_seconds()) < 600

    def test_an_automatic_copy_gives_its_own_date(self, isolated_db):
        _new("Backed up")
        manifest = json.dumps({"created_at": "2026-01-02T03:04:05+00:00"}).encode()
        seen = lbr.check_backup(_rewrite(_db_only_backup(), extra={"manifest.json": manifest}))
        assert (seen["kind"], seen["made_at"]) == ("db-only", "2026-01-02T03:04:05+00:00")

    @pytest.mark.parametrize("manifest", [b"", b"[]", b"{}", b'{"created_at": 5}', b'{"created_at": "soon"}', b"\xff"])
    def test_a_strange_manifest_costs_only_the_date(self, isolated_db, manifest):
        _new("Backed up")
        assert lbr.check_backup(_rewrite(_db_only_backup(), extra={"manifest.json": manifest}))["titles"] == 1

    def test_one_persons_backup_is_refused_before_the_confirm(self, isolated_db):
        ann = auth_service.add_user("ann@example.com")["id"]
        hers = _new("Hers")
        db.update_drama(hers, owner_user_id=ann)
        data = _one_person_backup(ann)
        seen = lbr.check_backup(data)
        assert (seen["kind"], seen["titles"], seen["refusal"]) == ("one-person", 1, None)
        for n in range(3):
            _new(f"Theirs {n}")
        refusal = lbr.check_backup(data)["refusal"]
        assert "“Theirs 2” and 2 more titles" in refusal

    def test_a_file_that_is_no_backup_is_refused(self, isolated_db):
        _new("Still here")
        for junk in (b"", b"hello", b"SQLite format 3\x00" + b"\x00" * 200, _zip({"readme.txt": b"hi"}),
                     _zip({"library.db": b"hi"})):
            with pytest.raises(InvalidInputError):
                lbr.check_backup(io.BytesIO(junk))
        assert not os.path.isdir(os.path.join(db.LIBRARY_DIR, "tmp")) or not os.listdir(os.path.join(db.LIBRARY_DIR, "tmp"))

    def test_it_waits_while_a_restore_holds_the_library(self, isolated_db):
        """Its temp folder is in the library, so it would put the folder back in the middle of the swap."""
        _new("Backed up")
        data = _backup_bytes()
        assert job_launch.acquire_exclusive("Library restore")
        try:
            with pytest.raises(ConflictError):
                lbr.check_backup(data)
        finally:
            job_launch.release_exclusive()
        assert lbr.check_backup(data)["titles"] == 1
        assert _restore(data)["restored"] is True      # nothing is still held

    def test_a_damaged_sources_db_is_refused_as_the_restore_would(self, isolated_db):
        _new("Backed up")
        src_store.connect().close()
        data = _rewrite(_backup_bytes(), replace={"sources.db": b"not a database" * 400})
        with pytest.raises(InvalidInputError) as refused:
            lbr.check_backup(data)
        assert refused.value.message == lrs.BAD_SOURCES_DB == _restore_refused(data)

    def test_titles_it_cannot_match_count_as_missing(self, isolated_db):
        _new("Here")
        data = _backup_bytes()
        path = _zip_db(data)
        conn = sqlite3.connect(path)
        conn.execute("ALTER TABLE dramas RENAME COLUMN created_at TO made")
        conn.commit()
        conn.close()
        seen = lbr.check_backup(_rewrite(data, replace={"library.db": _read(path)}))
        os.remove(path)
        assert (seen["titles"], seen["titles_missing"]) == (1, 1)


# ---- media waiting in a kept copy ------------------------------------------------------

class TestMediaInAKeptCopy:
    def test_media_beside_a_lost_database_comes_back(self, isolated_db):
        """library.db was moved out and an older version made an empty one beside the full title folders."""
        did = _new("Has audio")
        _audio(did)
        data = _db_only_backup()
        db.close_this_threads_connections()
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(db.DB_PATH + suffix):
                os.remove(db.DB_PATH + suffix)
        db.migrate_database_file(db.DB_PATH)
        assert db.list_dramas() == []
        assert _restore(data)["media_kept"] is True
        assert _read(_media(did)) == b"RIFF"

    def test_media_in_the_copy_a_reset_kept_comes_back(self, isolated_db):
        did = _new("Has audio")
        _audio(did)
        data = _db_only_backup()
        dest = previous_library_service.snapshot_before_reset()
        previous_library_service.move_media_before_reset(dest)
        db.reset_library()
        previous_library_service.after_reset(dest, ok=True)
        assert _restore(data)["media_kept"] is True
        assert _read(_media(did)) == b"RIFF"

    def test_media_left_aside_by_a_restore_cut_short_comes_back_with_the_next_one(self, isolated_db):
        """Power lost right after the swap: the restored database is live, all media still in the folder set aside."""
        did = _new("Has audio")
        _audio(did)
        data = _db_only_backup()
        aside = db.LIBRARY_DIR + ".pre_restore_100"
        db.close_this_threads_connections()
        os.rename(db.LIBRARY_DIR, aside)
        os.makedirs(db.LIBRARY_DIR)
        shutil.copyfile(os.path.join(aside, "library.db"), db.DB_PATH)
        assert db.get_drama(did)
        assert not os.path.exists(_media(did))
        _restore(data)
        assert _read(_media(did)) == b"RIFF"

    def test_media_whose_number_a_new_title_took_comes_back(self, isolated_db):
        """An older database was put in a lost one's place, and the next title moved the unknown folder aside."""
        did = _new("Has audio")
        _audio(did)
        data = _db_only_backup()
        with db.get_conn() as conn:
            conn.execute("DELETE FROM dramas")
            conn.execute("UPDATE sqlite_sequence SET seq = 0 WHERE name = 'dramas'")
        assert _new("New") == did
        assert not os.path.exists(_media(did))
        _restore(data)
        assert db.get_drama(did)["title_en"] == "Has audio"
        assert _read(_media(did)) == b"RIFF"

    def test_media_with_another_hash_than_the_title_recorded_stays_put(self, isolated_db):
        """Nothing else tells two libraries apart once the copy's database is lost: every title has a source.wav."""
        did = _new("Has audio")
        _audio(did)
        db.set_media_hash_if_unchanged(did, "0" * 64, "source.wav", None)
        data = _db_only_backup()
        db.close_this_threads_connections()
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(db.DB_PATH + suffix):
                os.remove(db.DB_PATH + suffix)
        db.migrate_database_file(db.DB_PATH)
        assert _restore(data)["media_kept"] is False
        assert not os.path.exists(_media(did))

    def test_the_media_of_another_title_with_the_same_number_stays_put(self, isolated_db):
        did = _new("Has audio")
        _audio(did)
        data = _db_only_backup()
        db.delete_drama(did)
        with db.get_conn() as conn:
            conn.execute("INSERT INTO dramas (id, title_en, created_at) VALUES (?, 'Someone else', '2020-01-01')", (did,))
        _audio(did, b"not this one")
        result = _restore(data)
        assert not os.path.exists(_media(did))
        assert result["previous_library_kept"] is True
        [kept] = _kept()
        assert _read(os.path.join(kept, "dramas", str(did), "source.wav")) == b"not this one"


class TestDeletingTheCopyThatHoldsTheMedia:
    @staticmethod
    def _stranded(marker=".pre_restore_100"):
        """A live title naming an audio file that only a kept copy has."""
        did = _new("Has audio")
        _audio(did)
        aside = db.LIBRARY_DIR + marker
        db.close_this_threads_connections()
        os.makedirs(aside)
        db.snapshot_database(os.path.join(aside, "library.db"))
        os.rename(os.path.join(db.LIBRARY_DIR, "dramas"), os.path.join(aside, "dramas"))
        return did, aside

    @pytest.mark.parametrize("marker", [".pre_restore_100", ".pre_reset_100"])
    def test_delete_is_refused_while_a_title_lacks_a_file_the_copy_has(self, isolated_db, marker):
        did, aside = self._stranded(marker)
        with pytest.raises(ConflictError) as refused:
            _delete_previous()
        assert "“Has audio”" in refused.value.message
        assert db.LIBRARY_DIR not in refused.value.message
        assert _read(os.path.join(aside, "dramas", str(did), "source.wav")) == b"RIFF"

    def test_delete_is_refused_beside_an_empty_database_that_replaced_a_lost_one(self, isolated_db):
        did, aside = self._stranded()
        os.remove(os.path.join(aside, "library.db"))
        db.migrate_database_file(os.path.join(aside, "library.db"))
        with pytest.raises(ConflictError):
            _delete_previous()
        assert os.path.isfile(os.path.join(aside, "dramas", str(did), "source.wav"))

    def test_the_reason_fits_on_the_page_whatever_the_titles_are_called(self, isolated_db):
        """The page shows no server sentence over 300 characters (components/errorMessages.ts)."""
        did, _aside = self._stranded()
        db.update_drama(did, title_en="A very long title " * 20)
        with pytest.raises(ConflictError) as refused:
            _delete_previous()
        assert "“A very long title" in refused.value.message and len(refused.value.message) <= 300
        many = library_copy_media.in_words(["A very long title " * 20] + ["B"] * 12345)
        assert len(lrs.ONE_PERSON_BACKUP.format(missing=many)) <= 300

    def test_delete_goes_through_once_the_title_has_its_file(self, isolated_db):
        did, aside = self._stranded()
        os.makedirs(os.path.dirname(_media(did)))
        shutil.copyfile(os.path.join(aside, "dramas", str(did), "source.wav"), _media(did))
        assert _delete_previous()["deleted"] == 1
        assert not os.path.exists(aside)

    def test_a_copy_with_only_pictures_made_by_viewing_does_not_block_it(self, isolated_db):
        did = _new("Text only")
        aside = db.LIBRARY_DIR + ".pre_restore_100"
        os.makedirs(os.path.join(aside, "dramas", str(did), "reader_cache"))
        db.snapshot_database(os.path.join(aside, "library.db"))
        with open(os.path.join(aside, "dramas", str(did), "reader_cache", "cover_320.webp"), "wb") as f:
            f.write(b"thumb")
        assert _delete_previous()["deleted"] == 1

    def test_what_clean_storage_removed_here_does_not_block_it(self, isolated_db):
        """It removes dub clips and drawn pages, and the rows go on naming them."""
        did = _new("Dubbed")
        _audio(did)
        db.save_lines(did, [core.Line(idx=0, start=0.0, end=1.0, zh="一", en="One", dub_filename="dub_clips/line_0.wav")])
        clip = _write(os.path.join("dramas", str(did), "dub_clips", "line_0.wav"), b"RIFF")
        aside = db.LIBRARY_DIR + ".pre_restore_100"
        shutil.copytree(os.path.join(db.LIBRARY_DIR, "dramas"), os.path.join(aside, "dramas"))
        db.snapshot_database(os.path.join(aside, "library.db"))
        las.storage_cleanup("balanced", confirm=True, confirm_text="CLEAN")
        assert not os.path.exists(clip)
        assert _delete_previous()["deleted"] == 1

    def test_media_of_a_title_deleted_since_does_not_block_it(self, isolated_db):
        did, aside = self._stranded()
        _new("Something else")
        db.delete_drama(did)
        assert _delete_previous()["deleted"] == 1


@pytest.mark.skipif(os.name == "nt", reason="most Windows accounts may not make a symbolic link")
class TestFoldersOnAnotherDrive:
    """A folder moved to another drive with a link in its place. No backup follows links."""

    @staticmethod
    def _move_out(folder, outside):
        shutil.move(folder, outside)
        os.symlink(outside, folder, target_is_directory=True)

    @pytest.fixture
    def other_drive(self, tmp_path):
        """A folder on another filesystem than the library, where a rename fails as it does across drives."""
        if not os.path.isdir("/dev/shm") or os.stat("/dev/shm").st_dev == os.stat(tmp_path).st_dev:
            pytest.skip("no second filesystem")
        folder = tempfile.mkdtemp(dir="/dev/shm")
        yield folder
        shutil.rmtree(folder, ignore_errors=True)

    @pytest.mark.parametrize("backup", [_backup_bytes, _db_only_backup])
    @pytest.mark.parametrize("connected", [True, False])
    def test_a_linked_title_folder_comes_back_as_the_link(self, isolated_db, tmp_path, backup, connected):
        _audio(_new("On this drive"))
        did = _new("On another drive")
        _audio(did)
        outside = str(tmp_path / "other drive")
        self._move_out(os.path.dirname(_media(did)), outside)
        data = backup()
        if not connected:
            os.rename(outside, outside + " unplugged")
        _restore(data)
        assert os.path.islink(os.path.dirname(_media(did)))
        if not connected:
            os.rename(outside + " unplugged", outside)
        assert _read(_media(did)) == b"RIFF"
        assert not _kept()

    def test_an_empty_folder_does_not_keep_the_link_out(self, isolated_db, tmp_path):
        did = _new("On another drive")
        _audio(did)
        self._move_out(os.path.dirname(_media(did)), str(tmp_path / "other drive"))
        data = _rewrite(_db_only_backup(), extra={f"dramas/{did}/reader_cache/cover_320.webp": b"thumb"})
        _restore(data)
        assert os.path.islink(os.path.dirname(_media(did)))
        assert _read(_media(did)) == b"RIFF"

    def test_a_linked_file_no_title_names_keeps_the_previous_library(self, isolated_db, tmp_path):
        did = _new("Has notes")
        _audio(did)
        data = _backup_bytes()
        notes = tmp_path / "notes.txt"
        notes.write_text("mine")
        os.symlink(notes, _media(did, "notes.txt"))
        result = _restore(data)
        assert (result["previous_library_kept"], result["files_left_behind"]) == (True, 1)
        [kept] = _kept()
        assert _read(os.path.join(kept, "dramas", str(did), "notes.txt")) == b"mine"

    @pytest.mark.parametrize("connected", [True, False])
    def test_all_media_behind_one_link_keeps_the_previous_library(self, isolated_db, tmp_path, monkeypatch, connected):
        """The title folders can't be moved, so the link is the only way back to them."""
        did = _new("On another drive")
        _audio(did)
        outside = str(tmp_path / "other drive")
        self._move_out(db.DRAMAS_DIR, outside)
        data = _db_only_backup()
        rename = os.rename

        def refused(src, dst, **kwargs):
            if os.path.realpath(os.path.dirname(src)).startswith(os.path.realpath(outside)):
                raise OSError(errno.EACCES, "Permission denied")
            return rename(src, dst, **kwargs)
        monkeypatch.setattr(os, "rename", refused)
        if not connected:
            rename(outside, outside + " unplugged")
        result = _restore(data)
        if not connected:
            rename(outside + " unplugged", outside)
        assert (result["previous_library_kept"], result["files_left_behind"]) == (True, 1)
        [kept] = _kept()
        assert _read(os.path.join(kept, "dramas", str(did), "source.wav")) == b"RIFF"
        with pytest.raises(ConflictError):
            _delete_previous()

    @pytest.mark.parametrize("backup", [_backup_bytes, _db_only_backup])
    def test_a_linked_media_folder_on_another_drive_stays_the_librarys(self, isolated_db, other_drive, backup):
        """A rename can't cross drives, and title folders are brought back one rename each."""
        did = _new("On another drive")
        _audio(did)
        self._move_out(db.DRAMAS_DIR, os.path.join(other_drive, "media"))
        data = backup()
        result = _restore(data)
        assert os.path.islink(db.DRAMAS_DIR)
        assert os.stat(os.path.realpath(db.DRAMAS_DIR)).st_dev == os.stat(other_drive).st_dev
        assert _read(_media(did)) == b"RIFF"
        if backup is _db_only_backup:
            assert result["media_kept"] and not result["previous_library_kept"] and not _kept()
        else:
            # The old folder is reached only through the previous library's link.
            assert (result["previous_library_kept"], result["files_left_behind"]) == (True, 1)
            [kept] = _kept()
            assert os.path.samefile(os.path.join(kept, "dramas"), os.path.join(other_drive, "media"))
            assert _read(os.path.join(other_drive, "media", str(did), "source.wav")) == b"RIFF"

    def test_media_a_reset_moved_with_the_link_comes_back_across_drives(self, isolated_db, other_drive):
        """The reset renames the link into its copy, and the live library gets a folder on its own drive."""
        did = _new("On another drive")
        _audio(did)
        self._move_out(db.DRAMAS_DIR, os.path.join(other_drive, "media"))
        data = _db_only_backup()
        dest = previous_library_service.snapshot_before_reset()
        previous_library_service.move_media_before_reset(dest)
        db.reset_library()
        previous_library_service.after_reset(dest, ok=True)
        assert not os.path.islink(db.DRAMAS_DIR)
        assert _restore(data)["media_kept"] is True
        assert _read(_media(did)) == b"RIFF"
        assert not os.path.exists(os.path.join(other_drive, "media", str(did)))

    def test_media_a_copy_holds_behind_its_link_comes_back_across_drives(self, isolated_db, other_drive):
        """A restore that left the link in the previous library and a plain folder in the live one."""
        did = _new("On another drive")
        _audio(did)
        self._move_out(db.DRAMAS_DIR, os.path.join(other_drive, "media"))
        data = _db_only_backup()
        aside = db.LIBRARY_DIR + ".pre_restore_100"
        db.close_this_threads_connections()
        os.makedirs(aside)
        db.snapshot_database(os.path.join(aside, "library.db"))
        os.rename(db.DRAMAS_DIR, os.path.join(aside, "dramas"))
        os.makedirs(db.DRAMAS_DIR)
        result = _restore(data)
        assert result["media_kept"] is True
        assert _read(_media(did)) == b"RIFF"
        assert not os.path.islink(db.DRAMAS_DIR)

    def test_without_a_link_the_media_is_copied_to_the_librarys_drive(self, isolated_db, other_drive, monkeypatch):
        did = _new("On another drive")
        _audio(did)
        self._move_out(db.DRAMAS_DIR, os.path.join(other_drive, "media"))
        data = _db_only_backup()

        def no_link(*_args):
            raise OSError(errno.EPERM, "not allowed")
        monkeypatch.setattr(lrs, "_link_dir", no_link)
        result = _restore(data)
        assert result["media_kept"] and not result["previous_library_kept"]
        assert not os.path.islink(db.DRAMAS_DIR)
        assert _read(_media(did)) == b"RIFF"
        assert os.listdir(other_drive) == ["media"]

    def test_a_restore_that_stops_leaves_nothing_on_the_other_drive(self, isolated_db, other_drive):
        _audio(_new("On another drive"))
        self._move_out(db.DRAMAS_DIR, os.path.join(other_drive, "media"))
        data = _backup_bytes()

        def stop():
            raise ConflictError("stopped")
        with pytest.raises(ConflictError):
            lrs.restore_library_backup(data, db.LIBRARY_DIR, before_swap=stop)
        assert os.listdir(other_drive) == ["media"]

    @pytest.mark.parametrize("connected", [True, False])
    def test_delete_is_refused_while_a_title_needs_a_link_in_the_copy(self, isolated_db, tmp_path, connected):
        did = _new("On another drive")
        _audio(did)
        outside = str(tmp_path / "other drive")
        self._move_out(os.path.dirname(_media(did)), outside)
        aside = db.LIBRARY_DIR + ".pre_restore_100"
        db.close_this_threads_connections()
        os.makedirs(aside)
        db.snapshot_database(os.path.join(aside, "library.db"))
        os.rename(db.DRAMAS_DIR, os.path.join(aside, "dramas"))
        if not connected:
            os.rename(outside, outside + " unplugged")
        with pytest.raises(ConflictError):
            _delete_previous()
        assert os.path.islink(os.path.join(aside, "dramas", str(did)))


# ---- a library that isn't there ----------------------------------------------------------

class TestAMissingLibrary:
    @staticmethod
    def _lose_database():
        db.close_this_threads_connections()
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(db.DB_PATH + suffix):
                os.remove(db.DB_PATH + suffix)

    def test_title_folders_without_their_database_refuse_to_open(self, isolated_db, monkeypatch):
        _audio(_new("Has audio"))
        self._lose_database()
        monkeypatch.setattr(db, "_db_ready", False)
        with pytest.raises(ServiceError) as refused:
            db.get_conn()
        assert "library.db" in refused.value.message
        # Left beside a backup's library.db, SQLite would read the lost one's changes into it: "malformed".
        assert "library.db-wal" in refused.value.message
        assert db.LIBRARY_DIR not in refused.value.message
        assert not os.path.exists(db.DB_PATH)

    def test_an_empty_file_in_the_databases_place_counts_as_missing(self, isolated_db, monkeypatch):
        """What a program that only connected leaves behind."""
        _audio(_new("Has audio"))
        self._lose_database()
        open(db.DB_PATH, "wb").close()
        monkeypatch.setattr(db, "_db_ready", False)
        with pytest.raises(ServiceError):
            db.get_conn()

    def test_empty_title_folders_do_not_stop_a_start(self, isolated_db, monkeypatch):
        did = _new("No files")
        os.makedirs(os.path.join(db.DRAMAS_DIR, str(did)), exist_ok=True)
        self._lose_database()
        monkeypatch.setattr(db, "_db_ready", False)
        assert db.list_dramas() == []

    def test_a_data_folder_whose_library_is_gone_refuses_to_open(self, isolated_db, monkeypatch):
        """The extension's folder beside it shows that Baihe ran here before."""
        _new("Moved away")
        db.close_this_threads_connections()
        parent = os.path.dirname(db.LIBRARY_DIR)
        os.makedirs(os.path.join(parent, "browser-extension"))
        os.rename(db.LIBRARY_DIR, os.path.join(parent, "library moved by hand"))
        monkeypatch.setattr(db, "_db_ready", False)
        with pytest.raises(ServiceError) as refused:
            db.get_conn()
        assert "library" in refused.value.message and parent not in refused.value.message
        assert not os.path.exists(db.LIBRARY_DIR)
        # What the message offers for starting over.
        os.mkdir(db.LIBRARY_DIR)
        assert db.list_dramas() == []

    def test_a_data_folder_never_used_starts_empty(self, isolated_db, monkeypatch):
        db.close_this_threads_connections()
        shutil.rmtree(db.LIBRARY_DIR)
        monkeypatch.setattr(db, "_db_ready", False)
        assert db.list_dramas() == []

    def test_the_server_says_so_in_plain_words(self, isolated_db, monkeypatch):
        import api.__main__ as entry
        _audio(_new("Has audio"))
        self._lose_database()
        monkeypatch.setattr(db, "_db_ready", False)
        monkeypatch.setattr(entry, "_open_library", lambda _db: pytest.fail("the library was opened"))
        with pytest.raises(SystemExit) as stopped:
            entry._serve()
        assert "library.db" in str(stopped.value)
        assert not os.path.exists(db.DB_PATH)


# ---- the moment between the two renames ------------------------------------------------------

class TestTheSwapGap:
    @staticmethod
    def _in_the_gap(monkeypatch, act):
        """Runs `act` right after the library folder was renamed aside."""
        real, live = os.rename, db.LIBRARY_DIR
        done = []

        def rename(src, dst, *args, **kwargs):
            real(src, dst, *args, **kwargs)
            if not done and os.path.abspath(src) == os.path.abspath(live) and ".pre_restore_" in os.path.basename(dst):
                done.append(True)
                act()
        monkeypatch.setattr(os, "rename", rename)
        return done

    def test_reading_the_sources_database_does_not_recreate_the_library(self, isolated_db, monkeypatch):
        did = _new("Backed up")
        src_store.set_setting("http_proxy_url", "http://proxy.example:1")
        data = _backup_bytes()
        seen = []

        def read():
            with pytest.raises(src_store.SourcesDatabaseBusy):
                src_store.connect()
            seen.append(os.path.exists(db.LIBRARY_DIR))
        assert self._in_the_gap(monkeypatch, read) == []
        assert _restore(data)["restored"] is True
        assert seen == [False]
        assert db.get_drama(did)
        assert src_store.get_setting("http_proxy_url") == "http://proxy.example:1"

    def test_writing_a_log_line_does_not_recreate_the_library(self, isolated_db, monkeypatch):
        did = _new("Backed up")
        data = _backup_bytes()
        seen = []

        def log():
            applog.get_logger().info("in the gap")
            seen.append(os.path.exists(db.LIBRARY_DIR))
        self._in_the_gap(monkeypatch, log)
        _restore(data)
        assert seen == [False]
        assert db.get_drama(did)
        applog.get_logger().info("after the swap")
        assert b"after the swap" in _read(os.path.join(db.LIBRARY_DIR, "logs", "app.log"))
        applog.release_log_file()

    def test_a_second_process_waits_for_the_swap(self, isolated_db, monkeypatch):
        did = _new("Backed up")
        data = _backup_bytes()
        found = []

        def second_start():
            library_folder.settle_library_folder(db.LIBRARY_DIR)
            found.append(os.path.isfile(db.DB_PATH))
        threads = []

        def start():
            threads.append(threading.Thread(target=second_start))
            threads[0].start()
        self._in_the_gap(monkeypatch, start)
        _restore(data)
        threads[0].join(20)
        assert found == [True]
        assert db.get_drama(did)

    def test_a_folder_someone_makes_in_the_gap_does_not_stop_the_restore(self, isolated_db, monkeypatch):
        """Anything else that writes into the library folder: the restored library still goes in."""
        did = _new("Backed up")
        data = _backup_bytes()

        def make():
            os.makedirs(os.path.join(db.LIBRARY_DIR, "tmp", "upload"))
            os.makedirs(os.path.join(db.LIBRARY_DIR, "dramas", "7"))
            with open(os.path.join(db.LIBRARY_DIR, "dramas", "7", "part.wav"), "wb") as f:
                f.write(b"arrived just now")
        self._in_the_gap(monkeypatch, make)
        assert _restore(data)["restored"] is True
        assert db.get_drama(did)
        parent = os.path.dirname(db.LIBRARY_DIR)
        [stray] = [n for n in os.listdir(parent) if n.startswith(".restore_staging_")]
        assert _read(os.path.join(parent, stray, "dramas", "7", "part.wav")) == b"arrived just now"
        assert previous_library_service.is_previous_library_name(stray)

    def test_the_library_goes_back_even_when_something_took_its_place(self, isolated_db, monkeypatch):
        did = _new("Still here")
        data = _backup_bytes()
        real = os.rename

        def rename(src, dst, *args, **kwargs):
            if ".restore_staging_" in os.path.basename(src) and os.path.abspath(dst) == os.path.abspath(db.LIBRARY_DIR):
                os.makedirs(os.path.join(db.LIBRARY_DIR, "logs"), exist_ok=True)
                _write(os.path.join("logs", "x.log"), b"a line")
                raise PermissionError(5, "Access is denied")
            return real(src, dst, *args, **kwargs)
        monkeypatch.setattr(os, "rename", rename)
        monkeypatch.setattr(lrs.time, "sleep", lambda _s: None)
        with pytest.raises(ServiceError):
            _restore(data)
        monkeypatch.setattr(os, "rename", real)
        assert db.get_drama(did)["title_en"] == "Still here"
        assert not _kept()


# ---- what a restore changes without being asked --------------------------------------------------

class TestWhatComesBack:
    def test_auto_run_waits_for_continue(self, isolated_db):
        series = db.get_or_create_series("Saga")
        db.update_drama(_new("Ep 1"), series_id=series)
        series_auto_service.switch_on(None, series, 5.0, at_pc=True)
        data = _backup_bytes()
        _restore(data)
        state = json.loads(db.get_series_auto_pipeline(series))
        assert state["on"] is True
        assert state["hold"] and state["hold_kind"] == series_auto_service.QUEUE

    def test_kept_originals_survive(self, isolated_db):
        _new("Backed up")
        data = _backup_bytes()
        url = "https://pages.example/1.png"
        RawCache("keep_originals").put(url, b"an original page")
        _restore(data)
        assert RawCache("keep_originals").get(url) == b"an original page"

    def test_a_damaged_sources_db_does_not_stop_a_restore(self, isolated_db):
        did = _new("Backed up")
        src_store.connect().close()
        data = _backup_bytes()
        with open(src_store.db_path(), "wb") as f:
            f.write(b"not a database" * 400)
        result = _restore(data)
        assert db.get_drama(did)
        assert src_store.integrity_problem() is None
        assert result["source_settings_reset"] is True
        # The damaged file is the only copy of this PC's own source settings.
        assert result["previous_library_kept"] is True

    def test_a_damaged_sources_db_does_not_stop_a_backup(self, isolated_db):
        from services import library_backup_service as lbs
        did = _new("Backed up")
        src_store.connect().close()
        with open(src_store.db_path(), "wb") as f:
            f.write(b"not a database" * 400)
        st = wait_for_job(lbs.start_backup()["job_id"], timeout=20)
        assert st["status"] == "done", st.get("error")
        assert st["message"].endswith(lbs.SOURCES_LEFT_OUT)
        data = _read(las.admin_artifact_path("backup")["path"])
        background_jobs.clear_all_jobs()
        assert _restore_refused(data) == lrs.SOURCES_DB_NOT_CARRIED   # neither side has it: the owner decides
        os.remove(src_store.db_path())
        assert _restore(data)["restored"] is True
        assert db.get_drama(did)

    def test_trouble_after_the_swap_is_not_told_as_a_failed_restore(self, isolated_db, monkeypatch):
        did = _new("Backed up")
        _audio(did)
        data = _db_only_backup()
        _new("Made since")

        def locked(*_a, **_k):
            raise PermissionError(13, "in use by another program")
        monkeypatch.setattr(library_copy_media, "bring_back", locked)
        result = _restore(data)
        assert [d["title_en"] for d in db.list_dramas()] == ["Backed up"]
        assert result["previous_library_kept"] is True
        assert _read(os.path.join(_kept()[0], "dramas", str(did), "source.wav")) == b"RIFF"

    def test_a_damaged_library_here_is_not_blamed_on_the_backup(self, isolated_db):
        _new("Backed up")
        data = _backup_bytes()
        assert job_runner.wait_for_job_threads(10.0)    # its last writes would repair part of the damage
        db.close_this_threads_connections()
        with open(db.DB_PATH, "r+b") as f:
            f.seek(4096)
            f.write(b"\xff" * (os.path.getsize(db.DB_PATH) - 4096))
        for suffix in ("-wal", "-shm"):
            if os.path.exists(db.DB_PATH + suffix):
                os.remove(db.DB_PATH + suffix)
        with pytest.raises(ServiceError) as refused:
            lrs.restore_library_backup(data, db.LIBRARY_DIR)
        assert "backup's" not in refused.value.message
        assert "library.db" in refused.value.message

    @pytest.mark.skipif(os.name != "posix", reason="Windows inherits an ACL instead of a mode")
    def test_the_restored_folder_is_not_private_to_whoever_restored(self, isolated_db):
        """A temp folder's own rights would lock the service account out of the library it becomes."""
        _new("Backed up")
        data = _backup_bytes()
        previous = os.umask(0o022)
        try:
            _restore(data)
        finally:
            os.umask(previous)
        assert stat.S_IMODE(os.stat(db.LIBRARY_DIR).st_mode) == 0o755


# ---- what a restore accepts ---------------------------------------------------------------------------

class _NeverWhole(io.BytesIO):
    """A backup too big for memory: reading it in one go is the bug."""

    def read(self, size=-1):
        assert size is not None and 0 <= size <= 64 * 1024 * 1024
        return super().read(size)


def _database_only_file(bare: bool):
    """What "Database only" downloads. `bare`: as older versions made it, the database itself without a zip."""
    from services import library_backup_service as lbs
    assert wait_for_job(lbs.start_database_backup()["job_id"])["status"] == "done"
    path = las.admin_artifact_path("database")["path"]
    background_jobs.clear_all_jobs()
    if bare:
        with zipfile.ZipFile(path) as zf:
            return io.BytesIO(zf.read("library.db"))
    with open(path, "rb") as f:
        return io.BytesIO(f.read())


class TestWhatIsAccepted:
    def test_a_backup_is_read_from_its_file_not_from_memory(self, isolated_db):
        did = _new("Backed up")
        data = _backup_bytes()
        assert _restore(_NeverWhole(data))["restored"] is True
        assert db.get_drama(did)

    @pytest.mark.parametrize("bare", [False, True])
    def test_the_database_only_file_restores_and_keeps_the_media(self, isolated_db, bare):
        did = _new("Backed up")
        _audio(did)
        saved = _database_only_file(bare)
        db.update_drama(did, title_en="Renamed since")
        result = _restore(saved)
        assert result["media_kept"] is True
        assert db.get_drama(did)["title_en"] == "Backed up"
        assert _read(_media(did)) == b"RIFF"

    def test_a_file_that_is_neither_is_refused(self, isolated_db):
        did = _new("Still here")
        for junk in (b"", b"hello", b"SQLite format 3\x00" + b"\x00" * 200, _zip({"readme.txt": b"hi"})):
            with pytest.raises(InvalidInputError):
                _restore(io.BytesIO(junk))
        assert db.get_drama(did)
        assert not _leftovers()

    def test_an_upload_may_hold_as_many_files_as_the_restore_takes(self):
        """The upload had a lower limit, so a large library's own backup was refused."""
        assert lbr.RESTORE_MAX_MEMBERS == lrs.MAX_RESTORE_MEMBERS

    @pytest.mark.parametrize("twin", ["LIBRARY.DB", "Library.db", "SOURCES.DB"])
    def test_two_databases_with_one_name_are_refused(self, isolated_db, twin):
        """Windows keeps the one extracted last, which is not the one the confirm described."""
        did = _new("Still here")
        src_store.connect().close()
        data = _rewrite(_backup_bytes(), extra={twin: b"another one"})
        for use in (lbr.check_backup, _restore):
            with pytest.raises(InvalidInputError):
                use(data)
        assert db.get_drama(did) and not _leftovers()

    @pytest.mark.parametrize("method", ["ZIP_DEFLATED", "ZIP_BZIP2", "ZIP_LZMA"])
    @pytest.mark.parametrize("damage", ["cut short", "changed"])
    def test_a_damaged_file_inside_is_refused_in_plain_words(self, isolated_db, method, damage):
        did = _new("Still here")
        path = _zip_db(_backup_bytes())
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w", getattr(zipfile, method)) as zf:
            zf.write(path, "library.db")
        os.remove(path)
        with zipfile.ZipFile(raw) as zf:
            size = zf.getinfo("library.db").compress_size
        data = bytearray(raw.getvalue())
        start = 30 + len("library.db")
        if damage == "changed":
            data[start + size // 2:start + size // 2 + 400] = b"\xff" * 400
        else:
            # The entry still claims its full length, but the compressed stream ends early.
            data[start + size // 2:start + size] = b"\x00" * (size - size // 2)
        for use in (lbr.check_backup, _restore):
            with pytest.raises(InvalidInputError) as refused:
                use(bytes(data))
            assert "library backup" in refused.value.message or "corrupted" in refused.value.message
        assert db.get_drama(did) and not _leftovers()

    def test_a_bare_database_needs_room_for_its_second_copy(self, isolated_db, monkeypatch):
        did = _new("Still here")
        path = _zip_db(_backup_bytes())
        raw = _read(path)
        os.remove(path)
        monkeypatch.setattr(las.shutil, "disk_usage", lambda _folder: types.SimpleNamespace(free=len(raw)))
        for use in (lbr.check_backup, _restore):
            with pytest.raises(InvalidInputError) as refused:
                use(io.BytesIO(raw))
            assert "disk space" in refused.value.message
        assert db.get_drama(did) and not _leftovers()
