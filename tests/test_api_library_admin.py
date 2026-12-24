"""
Route batch 2A: /api/library/admin/* over services/library_admin_service.py.
FastAPI TestClient against an isolated library. Job starters for translate
are faked; export/backup jobs run for real on the temp library (no network,
no models).
"""

import contextlib
import io
import os
import shutil
import time
import types
import zipfile

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import background_jobs
from jobs import job_launch, job_runner, job_table
import db
from api import auth as api_auth
from api.api_config import ApiSettings
from api.routers import library_admin_routes
from api.server import create_app
from services import auth_service
from services import library_admin_service as las
from services import library_backup_restore_service as lbr
from services import library_backup_service as lbs
from services import library_restore_service as lrs
from services import workspace_job_service as wjs
from tests.api_helpers import error_of
from tests.job_helpers import wait_for_job

BASE = "/api/library/admin"
REMOTE = "https://baihe.example.com"


def _new(title="T", status="aligned", translated=False, **fields):
    did = db.create_drama(title_en=title, source_language="zh", **fields)
    db.update_drama(did, status=status)
    if translated:
        from core import Line
        db.save_lines(did, [Line(idx=0, start=0.0, end=1.0, zh="你好", en="Hi")])
    return did


def _clean(resp):
    """No library path in the body or any header."""
    assert db.LIBRARY_DIR not in resp.text
    for k, v in resp.headers.items():
        assert db.LIBRARY_DIR not in v, k
    return resp


def _put_job(job_id, status="running"):
    with job_table._lock:
        job_table._jobs[job_id] = {
            "status": status, "progress": 0.0, "message": "", "result": None,
            "error": None, "started_at": time.time(), "finished_at": None}


def _zip(members: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _fake_running(monkeypatch, drama_id):
    monkeypatch.setattr(las.drama_service, "job_running_for_drama",
                        lambda did: did == drama_id)


# ---- bulk status / tags ----------------------------------------------------

class TestBulkStatusTags:
    def test_status_per_id_results(self, client):
        a, b = _new("A", translated=True), _new("B", translated=True)
        r = _clean(client.post(f"{BASE}/bulk/status",
                               json={"drama_ids": [a, 999, b, a], "status": "translated"}))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["updated"] == 2
        assert [x["drama_id"] for x in body["results"]] == [a, 999, b]
        assert body["results"][1]["error"] == "not_found"
        assert db.get_drama(a)["status"] == db.get_drama(b)["status"] == "translated"

    @pytest.mark.parametrize("body", [
        {"drama_ids": [1], "status": "done"},
        {"drama_ids": [1], "status": "Translated"},
        {"drama_ids": [], "status": "aligned"},
        {"drama_ids": list(range(1, 502)), "status": "aligned"},
        {"drama_ids": ["1"], "status": "aligned"},
        {"drama_ids": [0], "status": "aligned"},
        {"drama_ids": [1], "status": "aligned", "extra": 1},
    ])
    def test_status_validation_422(self, client, body):
        r = client.post(f"{BASE}/bulk/status", json=body)
        assert r.status_code == 422
        assert error_of(r)["code"] == "validation_error"

    def test_tags_add_and_remove(self, client):
        a = _new("A")
        r = client.post(f"{BASE}/bulk/tags",
                        json={"drama_ids": [a, 999], "tag": "Favorite", "present": True})
        assert r.status_code == 200, r.text
        assert r.json()["updated"] == 1
        assert db.has_custom_tag(db.get_drama(a), "Favorite")
        r = client.post(f"{BASE}/bulk/tags",
                        json={"drama_ids": [a], "tag": "Favorite", "present": False})
        assert r.status_code == 200
        assert not db.has_custom_tag(db.get_drama(a), "Favorite")

    def test_series_assigns_all_picked_titles(self, client):
        a, b = _new("A"), _new("B")
        r = client.post(f"{BASE}/bulk/series", json={"drama_ids": [a, b], "new_series_name": "Saga"})
        assert r.status_code == 200, r.text
        assert r.json()["updated"] == 2
        assert db.get_drama(a)["series_id"] == db.get_drama(b)["series_id"] is not None

    def test_series_asks_before_it_shares_a_private_title(self, client):
        private = _new("A")
        db.set_item_private("drama", private, True)
        sid = db.get_or_create_series("Saga")
        body = {"drama_ids": [private], "series_id": sid}
        r = client.post(f"{BASE}/bulk/series", json=body)
        assert r.status_code == 200, r.text
        assert r.json()["results"][0]["error"] == "confirm_share"
        assert client.post(f"{BASE}/bulk/series", json={**body, "confirm_share": "yes"}).status_code == 422
        r = client.post(f"{BASE}/bulk/series", json={**body, "confirm_share": True})
        assert r.json()["updated"] == 1 and db.get_drama(private)["series_id"] == sid

    @pytest.mark.parametrize("body", [
        {"drama_ids": [1]},
        {"drama_ids": [1], "series_id": 1, "new_series_name": "X"},
        {"drama_ids": [1], "series_id": -1},
        {"drama_ids": [], "series_id": 1},
    ])
    def test_series_validation_422(self, client, body):
        assert client.post(f"{BASE}/bulk/series", json=body).status_code == 422

    @pytest.mark.parametrize("body", [
        {"drama_ids": [1], "tag": "Evil", "present": True},
        {"drama_ids": [1], "tag": "favorite", "present": True},
        {"drama_ids": [1], "tag": "Favorite", "present": "true"},
        {"drama_ids": [1], "tag": "Favorite"},
    ])
    def test_tags_validation_422(self, client, body):
        assert client.post(f"{BASE}/bulk/tags", json=body).status_code == 422


# ---- bulk delete -------------------------------------------------------------

class TestBulkDelete:
    @pytest.mark.parametrize("confirm,text", [
        (False, "DELETE"), (True, "delete"), ("true", "DELETE"), (True, ""),
        (True, "RESTORE"), (None, "DELETE")])
    def test_wrong_confirm_422_nothing_changes(self, client, confirm, text):
        a = _new("A")
        body = {"drama_ids": [a], "confirm_text": text}
        if confirm is not None:
            body["confirm"] = confirm
        r = client.post(f"{BASE}/bulk/delete", json=body)
        assert r.status_code == 422
        assert db.get_drama(a) is not None

    def test_per_id_results(self, client, monkeypatch):
        a, b = _new("A"), _new("B")
        _fake_running(monkeypatch, b)
        r = _clean(client.post(f"{BASE}/bulk/delete", json={
            "drama_ids": [a, b, 999], "confirm": True, "confirm_text": "DELETE"}))
        assert r.status_code == 200, r.text
        by_id = {x["drama_id"]: x for x in r.json()["results"]}
        assert by_id[a]["ok"] is True
        assert by_id[b]["error"] == "job_running"
        assert by_id[999]["error"] == "not_found"
        assert r.json()["deleted"] == 1
        assert db.get_drama(a) is None and db.get_drama(b) is not None

    def test_refused_while_backup_runs(self, client):
        a = _new("A")
        _put_job(las.BACKUP_JOB_ID)
        r = client.post(f"{BASE}/bulk/delete", json={
            "drama_ids": [a], "confirm": True, "confirm_text": "DELETE"})
        assert r.status_code == 409
        assert db.get_drama(a) is not None


# ---- bulk translate ----------------------------------------------------------

class TestBulkTranslate:
    def test_starts_with_expected_engines(self, client, monkeypatch):
        a = _new("A", translation_engine="ollama")
        b = _new("B", translation_engine="deepseek")
        c = _new("C", status="translated")
        captured = {}

        def fake_start(job_id, target, *args, **kwargs):
            captured.update(job_id=job_id, args=args, kwargs=kwargs)
            return True
        monkeypatch.setattr(job_launch, "start_job", fake_start)
        monkeypatch.setattr(las.settings_service, "get_monthly_cap_usd", lambda *a, **k: 50.0)
        r = _clean(client.post(f"{BASE}/bulk/translate", json={"drama_ids": [a, b, c]}))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["job_id"] == las.BULK_TRANSLATE_JOB_ID
        assert body["queued"] == [a, b]
        assert body["skipped"] == [{"drama_id": c, "reason": "not_aligned"}]
        assert captured["kwargs"]["expected_engines"] == {a: "ollama", b: "deepseek"}
        assert captured["kwargs"]["default_locale"] == "en-US"
        # keys are resolved server-side and never echoed
        assert "api_key" not in r.text

    def test_route_always_passes_expected_engines(self, client, monkeypatch):
        a = _new("A")
        seen = {}

        def fake(drama_ids, default_locale="en-US", expected_engines=None,
                 allow_paid_summary=True, principal=None, include_genre_notes=True,
                 default_female_pronouns=False):
            seen["expected"] = expected_engines
            seen["allow_paid_summary"] = allow_paid_summary
            return {"job_id": "x", "queued": [a], "skipped": []}
        monkeypatch.setattr(las, "start_bulk_translate", fake)
        r = client.post(f"{BASE}/bulk/translate",
                        json={"drama_ids": [a], "default_locale": "fr-FR"})
        assert r.status_code == 200
        assert seen["expected"] == {a: "claude"}
        assert seen["allow_paid_summary"] is True   # the local owner holds engines.paid

    def test_duplicate_409(self, client, monkeypatch):
        a = _new("A")
        _put_job(las.BULK_TRANSLATE_JOB_ID)
        r = client.post(f"{BASE}/bulk/translate", json={"drama_ids": [a]})
        assert r.status_code == 409

    def test_nothing_to_translate_422(self, client):
        a = _new("A", status="translated")
        r = client.post(f"{BASE}/bulk/translate", json={"drama_ids": [a, 999]})
        assert r.status_code == 422

    @pytest.mark.parametrize("locale", ["english", "en_US", "e1-US"])
    def test_bad_locale_422(self, client, locale):
        a = _new("A")
        r = client.post(f"{BASE}/bulk/translate",
                        json={"drama_ids": [a], "default_locale": locale})
        assert r.status_code == 422


# ---- export / backup / artifacts -------------------------------------------

class TestExportBackupArtifacts:
    @pytest.mark.parametrize("kind", ["backup", "export", "database"])
    def test_no_artifact_is_null_for_info_and_404_for_the_download(self, client, kind):
        info = _clean(client.get(f"{BASE}/artifacts/{kind}/info"))
        assert info.status_code == 200 and info.json() is None
        r = _clean(client.get(f"{BASE}/artifacts/{kind}"))
        assert r.status_code == 404
        assert error_of(r)["message"] == "No artifact available."

    @pytest.mark.parametrize("kind", ["Backup", "../backup", "zip", "exports"])
    def test_unknown_kind_422_or_404(self, client, kind):
        r = client.get(f"{BASE}/artifacts/{kind}/info")
        assert r.status_code in (404, 422)

    def _download(self, client, kind, media_type):
        info = _clean(client.get(f"{BASE}/artifacts/{kind}/info"))
        assert info.status_code == 200, info.text
        meta = info.json()
        assert set(meta) == {"kind", "name", "size"} and meta["kind"] == kind
        r = _clean(client.get(f"{BASE}/artifacts/{kind}"))
        assert r.status_code == 200
        assert r.headers["content-disposition"] == f'attachment; filename="{meta["name"]}"'
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["content-type"] == media_type
        assert len(r.content) == meta["size"]
        return r.content

    def test_an_artifact_baihe_may_not_open_is_not_called_missing(self, client, monkeypatch, tmp_path):
        import errno
        from api.routers import library_admin_routes
        held = tmp_path / "backup.zip"
        held.write_bytes(b"zip")
        monkeypatch.setattr(library_admin_routes.las, "admin_artifact_path",
                            lambda kind: {"path": str(held), "name": "backup.zip"})
        real_open = os.open

        def refuse(path, *a, **k):
            if str(path) == str(held):
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return real_open(path, *a, **k)
        monkeypatch.setattr(os, "open", refuse)
        r = client.get(f"{BASE}/artifacts/backup")
        assert r.status_code == 503 and error_of(r)["code"] == "permission_denied"

    def test_export_job_info_download(self, client):
        from core import Line
        a = _new("Exported", "translated")
        db.save_lines(a, [Line(idx=0, start=0.0, end=1.0, zh="你好", en="Hi")])
        _new("Skip", "aligned")
        r = _clean(client.post(f"{BASE}/export", json={}))
        assert r.status_code == 200, r.text
        assert r.json()["drama_ids"] == [a]
        st = wait_for_job(r.json()["job_id"], timeout=15)
        assert st["status"] == "done", st.get("error")
        data = self._download(client, "export", "application/zip")
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            assert any(n.endswith("(en).srt") for n in zf.namelist())

    def test_export_explicit_ids_and_duplicate(self, client):
        a = _new("A", "translated", translated=True)
        b = _new("B", "aligned")
        _put_job(las.EXPORT_JOB_ID)
        assert client.post(f"{BASE}/export", json={"drama_ids": [a]}).status_code == 409
        background_jobs.clear_all_jobs()
        r = client.post(f"{BASE}/export", json={"drama_ids": [a, b, 999]})
        assert r.status_code == 200, r.text
        errors = {x["drama_id"]: x.get("error") for x in r.json()["results"]}
        assert errors == {a: None, b: "not_translated", 999: "not_found"}
        wait_for_job(las.EXPORT_JOB_ID, timeout=15)
        r = client.post(f"{BASE}/export", json={"drama_ids": [b]})
        assert r.status_code == 422

    def test_backup_job_info_download(self, client):
        _new("Backed up")
        r = _clean(client.post(f"{BASE}/backup", json={}))
        assert r.status_code == 200 and r.json() == {"job_id": las.BACKUP_JOB_ID}
        st = wait_for_job(las.BACKUP_JOB_ID, timeout=15)
        assert st["status"] == "done", st.get("error")
        data = self._download(client, "backup", "application/zip")
        lbr.validate_backup_zip(data)

    @pytest.mark.parametrize("damage", ["crc", "database", "sources"])
    def test_backup_that_fails_its_check_fails_the_job(self, client, monkeypatch, damage):
        """A damaged write must not be offered as a backup, and the backup
        made before it must survive the failed one."""
        _new("Backed up")
        assert client.post(f"{BASE}/backup", json={}).status_code == 200
        assert wait_for_job(las.BACKUP_JOB_ID, timeout=15)["status"] == "done"
        folder = las._artifact_dir("backup", create=False)
        good = {n: open(os.path.join(folder, n), "rb").read() for n in os.listdir(folder)}
        real = lbs.write_backup_zip

        def damaged_write(dest, **kw):
            real(dest, **kw)
            if damage == "crc":
                with zipfile.ZipFile(dest, "a", zipfile.ZIP_STORED) as zf:
                    zf.writestr("filler.bin", b"A" * 4096)
                with open(dest, "rb") as fh:
                    data = fh.read()
                with open(dest, "wb") as fh:
                    fh.write(data.replace(b"A" * 4096, b"B" * 4096, 1))
            elif damage == "sources":
                # A restore refuses a damaged sources.db, so the backup must too.
                with zipfile.ZipFile(dest, "a") as zf:
                    zf.writestr("sources.db", b"SQLite format 3\x00" + b"\xff" * 4096)
            else:
                with zipfile.ZipFile(dest, "w") as zf:
                    zf.writestr("library.db", b"SQLite format 3\x00" + b"\xff" * 4096)
            return []
        monkeypatch.setattr(lbs, "write_backup_zip", damaged_write)
        background_jobs.clear_all_jobs()
        time.sleep(1.1)   # backup names carry the second they were made
        assert client.post(f"{BASE}/backup", json={}).status_code == 200
        st = wait_for_job(las.BACKUP_JOB_ID, timeout=15)
        assert st["status"] == "error" and "failed its check" in st.get("error", "")
        assert {n: open(os.path.join(folder, n), "rb").read() for n in os.listdir(folder)} == good

    def test_database_backup_job_info_download(self, client):
        _new("A")
        r = client.post(f"{BASE}/backup", json={"database_only": True})
        assert r.status_code == 200 and r.json() == {"job_id": las.DATABASE_BACKUP_JOB_ID}
        st = wait_for_job(las.DATABASE_BACKUP_JOB_ID, timeout=15)
        assert st["status"] == "done", st.get("error")
        data = self._download(client, "database", "application/octet-stream")
        assert data.startswith(b"SQLite format 3")
        # a full backup has not been made
        assert client.get(f"{BASE}/artifacts/backup/info").json() is None

    def test_user_backup_job_info_download(self, client):
        uid = auth_service.add_user("owner@example.com")["id"]
        _new("Mine", owner_user_id=uid)
        _new("Not mine")
        r = _clean(client.post(f"{BASE}/backup/user", json={"user_id": uid}))
        assert r.status_code == 200 and r.json() == {"job_id": las.USER_BACKUP_JOB_ID}
        st = wait_for_job(las.USER_BACKUP_JOB_ID, timeout=15)
        assert st["status"] == "done", st.get("error")
        data = self._download(client, "user_backup", "application/zip")
        lbr.validate_backup_zip(data)
        assert "owner" not in client.get(f"{BASE}/artifacts/user_backup/info").json()["name"]
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            raw = zf.read("library.db")
        assert b"Mine" in raw and b"Not mine" not in raw and b"owner@example.com" not in raw
        # the full backup is a separate artifact
        assert client.get(f"{BASE}/artifacts/backup/info").json() is None

    @pytest.mark.parametrize("body,status", [
        ({"user_id": 999}, 404), ({"user_id": 0}, 422), ({"user_id": "1"}, 422),
        ({"user_id": True}, 422), ({"user": 1}, 422)])
    def test_user_backup_bad_user(self, client, body, status):
        r = _clean(client.post(f"{BASE}/backup/user", json=body))
        assert r.status_code == status, r.text
        assert background_jobs.list_all_jobs() == {}

    def test_user_backup_duplicate_409(self, client):
        _put_job(las.USER_BACKUP_JOB_ID)
        assert client.post(f"{BASE}/backup/user", json={}).status_code == 409

    def test_backup_duplicate_409_and_strict_flag(self, client):
        _put_job(las.BACKUP_JOB_ID)
        assert client.post(f"{BASE}/backup", json={}).status_code == 409
        assert client.post(f"{BASE}/backup",
                           json={"database_only": "true"}).status_code == 422


# ---- restore -----------------------------------------------------------------

LOCAL_HDR = {"X-Baihe-Local": "1"}   # batch 1 will require it on multipart local_only POSTs


def _restore(client, data, confirm="true", text="RESTORE", headers=None):
    return client.post(f"{BASE}/restore", files={"file": ("b.zip", data, "application/zip")},
                       data={"confirm": confirm, "confirm_text": text},
                       headers={**LOCAL_HDR, **(headers or {})})


@pytest.fixture
def no_swap(monkeypatch):
    calls = []
    monkeypatch.setattr(lrs, "restore_library_backup", lambda *a, **k: calls.append(a))
    return calls


class TestRestore:
    @pytest.mark.parametrize("confirm,text", [
        ("true", "restore"), ("True", "RESTORE"), ("1", "RESTORE"), ("false", "RESTORE"),
        ("", "RESTORE"), ("true", ""), ("true", "DELETE")])
    def test_wrong_confirm_refused_before_read(self, client, monkeypatch, no_swap,
                                               confirm, text):
        read = []
        monkeypatch.setattr(library_admin_routes, "_backup_in", lambda form: read.append(1))
        r = _restore(client, _zip({"library.db": b"x"}), confirm, text)
        assert r.status_code == 422
        assert read == [] and no_swap == []

    def test_409_while_job_runs(self, client, no_swap):
        _put_job("some_other_job")
        r = _restore(client, _zip({"library.db": b"x"}))
        assert r.status_code == 409
        assert no_swap == []

    @pytest.mark.parametrize("payload", [b"not a zip", b"", "no_db"])
    def test_bad_zip_422_swap_never_called(self, client, no_swap, payload):
        if payload == "no_db":
            payload = _zip({"readme.txt": b"hi"})
        r = _clean(_restore(client, payload))
        assert r.status_code == 422
        assert no_swap == []

    def test_oversize_422(self, client, monkeypatch, no_swap):
        monkeypatch.setenv("BAIHE_MAX_UPLOAD_MB", "0.001")   # ~1 KiB
        validated = []
        monkeypatch.setattr(lbr, "validate_backup_zip", lambda b: validated.append(1))
        r = _restore(client, b"0" * 4096)
        assert r.status_code == 422
        assert error_of(r)["message"].startswith("A restore can load at most")
        assert validated == [] and no_swap == []

    def test_body_over_the_cap_is_refused_before_any_of_it_is_read(self, client, monkeypatch,
                                                                    no_swap):
        """The Content-Length is checked first, so a huge restore never
        reaches the temp folder."""
        monkeypatch.setenv("BAIHE_MAX_UPLOAD_MB", "0.001")
        parsed = []
        monkeypatch.setattr("lib.capped_request.capped", lambda *a, **k: parsed.append("read"))
        r = _restore(client, b"0" * (library_admin_routes._MULTIPART_OVERHEAD + 2000))
        assert r.status_code == 413
        assert error_of(r)["message"].startswith("A restore can load at most")
        assert "read" not in parsed and no_swap == []

    def test_chunked_restore_is_refused(self, client, no_swap):
        def body():
            yield b"--x\r\n"
        r = client.post(f"{BASE}/restore", content=body(),
                        headers={**LOCAL_HDR, "Content-Type": "multipart/form-data; boundary=x"})
        assert r.status_code == 422 and no_swap == []

    @pytest.mark.parametrize("path", ["restore", "restore/check"])
    def test_an_upload_the_disk_has_no_room_for_is_refused_unread(self, client, monkeypatch, path):
        """The form is spooled to the temp folder, on the drive Windows itself needs room on."""
        monkeypatch.setattr(shutil, "disk_usage", lambda _folder: types.SimpleNamespace(free=0))
        monkeypatch.setattr(library_admin_routes, "read_capped_form", lambda *_a, **_k: pytest.fail("the body was read"))
        r = client.post(f"{BASE}/{path}", files={"file": ("b.zip", b"abc")}, headers=LOCAL_HDR)
        assert r.status_code == 422 and "disk space" in error_of(r)["message"]

    @pytest.mark.parametrize("path", ["restore", "restore/check"])
    def test_no_upload_while_a_restore_runs(self, client, path):
        assert job_launch.acquire_exclusive("Library restore")
        try:
            r = client.post(f"{BASE}/{path}", files={"file": ("b.zip", _db_only_zip())}, headers=LOCAL_HDR,
                            data={"confirm": "true", "confirm_text": "RESTORE"} if path == "restore" else {})
        finally:
            job_launch.release_exclusive()
        assert r.status_code == 409

    @pytest.mark.parametrize("path,service", [("restore", "restore_backup"), ("restore/check", "check_backup")])
    def test_the_upload_is_handed_on_as_a_file(self, client, monkeypatch, path, service):
        """Read into memory, a backup larger than this PC's RAM could never be restored."""
        seen = []

        def stop(source, **_kwargs):
            seen.append((isinstance(source, (bytes, bytearray)), source.read(3)))
            raise library_admin_routes.InvalidInputError("far enough")
        monkeypatch.setattr(lbr, service, stop)
        form = {"confirm": "true", "confirm_text": "RESTORE"} if path == "restore" else {}
        assert client.post(f"{BASE}/{path}", files={"file": ("b.zip", b"abc")}, data=form,
                           headers=LOCAL_HDR).status_code == 422
        assert seen == [(False, b"abc")]

    def test_check_tells_what_the_file_holds_and_changes_nothing(self, client):
        _new("Kept")
        data = _db_only_zip()
        _new("Added after backup")
        r = _clean(client.post(f"{BASE}/restore/check", files={"file": ("b.zip", data)}, headers=LOCAL_HDR))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body.pop("made_at") is not None
        assert body == {"kind": "db-only", "titles": 1, "library_titles": 2, "titles_missing": 1, "people_missing": [],
                        "titles_missing_names": ["Added after backup"], "refusal": None}
        assert len(db.list_dramas()) == 2

    def test_check_refuses_what_a_restore_would(self, client, monkeypatch):
        url = f"{BASE}/restore/check"
        assert client.post(url, files={"file": ("b.zip", b"not a zip")}, headers=LOCAL_HDR).status_code == 422
        assert client.post(url, files={"other": ("b.zip", b"x")}, headers=LOCAL_HDR).status_code == 422
        monkeypatch.setenv("BAIHE_MAX_UPLOAD_MB", "0.001")
        r = client.post(url, files={"file": ("b.zip", b"0" * 4096)}, headers=LOCAL_HDR)
        assert r.status_code == 422 and "Settings > Advanced > Uploads" in error_of(r)["message"]

    def test_real_round_trip(self, client):
        a = _new("Kept")
        assert client.post(f"{BASE}/backup", json={}).status_code == 200
        assert wait_for_job(las.BACKUP_JOB_ID, timeout=15)["status"] == "done"
        data = client.get(f"{BASE}/artifacts/backup").content
        _new("Added after backup")
        background_jobs.clear_all_jobs()
        r = _clean(_restore(client, data))
        assert r.status_code == 200, r.text
        assert r.json() == {"restored": True, "sessions_revoked": 0, "media_kept": False,
                            "previous_library_kept": True, "titles_left_behind": 1, "files_left_behind": 0,
                            "source_settings_reset": False, "accounts_restored": 0,
                            "titles_reassigned": 0, "backup_has_accounts": True,
                            "folders_left_behind": []}
        assert [d["id"] for d in db.list_dramas()] == [a]

    def test_restoring_a_database_only_backup_keeps_the_media_and_brings_back_chapters_json(self, client):
        kept = _new("Kept")
        folder = db.drama_dir(kept)
        old = '{"version": 1, "chapters": [{"key": "a"}], "hidden": []}'
        for name, body in (("chapters.json", old), ("page.png", "png"), ("narration.wav", "wav")):
            with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                f.write(body)
        gone = _new("Folder gone later")
        with open(os.path.join(db.drama_dir(gone), "chapters.json"), "w", encoding="utf-8") as f:
            f.write(old)
        data = _db_only_zip()
        shutil.rmtree(db.drama_dir(gone))
        with open(os.path.join(folder, "chapters.json"), "w", encoding="utf-8") as f:
            f.write('{"version": 1, "chapters": [], "hidden": []}')
        background_jobs.clear_all_jobs()
        r = _clean(_restore(client, data))
        assert r.status_code == 200, r.text
        assert r.json()["media_kept"] is True
        for name in ("page.png", "narration.wav"):
            assert os.path.isfile(os.path.join(db.drama_dir(kept), name))
        with open(os.path.join(db.drama_dir(kept), "chapters.json"), encoding="utf-8") as f:
            assert f.read() == old
        with open(os.path.join(db.drama_dir(gone), "chapters.json"), encoding="utf-8") as f:
            assert f.read() == old

    def test_restoring_a_full_backup_brings_back_chapters_json_and_media(self, client):
        import tempfile
        did = _new("Kept")
        folder = db.drama_dir(did)
        body = '{"version": 1, "chapters": [{"key": "a"}], "hidden": []}'
        for name, text in (("chapters.json", body), ("page.png", "png")):
            with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                f.write(text)
        path = os.path.join(tempfile.mkdtemp(), "full.zip")
        lbs.write_backup_zip(path, include_media=True)
        with open(path, "rb") as f:
            data = f.read()
        shutil.rmtree(folder)
        background_jobs.clear_all_jobs()
        r = _clean(_restore(client, data))
        assert r.status_code == 200, r.text
        for name, text in (("chapters.json", body), ("page.png", "png")):
            with open(os.path.join(db.drama_dir(did), name), encoding="utf-8") as f:
                assert f.read() == text

    def test_a_chapters_json_for_a_title_the_restored_database_lacks_is_not_written(self, client):
        from services import library_restore_service as lrs
        did = _new("Kept")
        lrs._put_chapter_manifests(db.LIBRARY_DIR, {str(did): b"{}", str(did + 50): b"{}"})
        assert os.path.isfile(os.path.join(db.drama_dir(did), "chapters.json"))
        assert not os.path.exists(os.path.join(db.DRAMAS_DIR, str(did + 50)))

    def test_a_backup_skips_a_stray_folders_chapters_json_and_a_restore_ignores_one(self, client, tmp_path):
        import zipfile
        did = _new("Kept")
        folder = db.drama_dir(did)
        for name, text in (("chapters.json", "{}"), ("page.png", "png")):
            with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                f.write(text)
        stray = os.path.join(db.DRAMAS_DIR, f"{did}.deleting-abcd1234")
        os.makedirs(stray)
        with open(os.path.join(stray, "chapters.json"), "w", encoding="utf-8") as f:
            f.write("{}")
        data = _db_only_zip()
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            assert [n for n in zf.namelist() if "deleting" in n] == []
        # A zip from elsewhere that does carry one must still count as holding no media.
        forged = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(forged, "w") as out:
            for item in src.namelist():
                out.writestr(item, src.read(item))
            out.writestr(f"dramas/{did}.copy/chapters.json", "{}")
        background_jobs.clear_all_jobs()
        r = _clean(_restore(client, forged.getvalue()))
        assert r.status_code == 200, r.text
        assert r.json()["media_kept"] is True
        assert os.path.isfile(os.path.join(db.drama_dir(did), "page.png"))

    def test_the_response_says_how_many_accounts_came_and_which_folders_stayed(self, client):
        from services import auth_service
        auth_service.add_user("a@example.com")
        auth_service.add_user("b@example.com")
        _new("Kept")
        data = _db_only_zip()
        # Closed, not only committed: Windows can't rename the library folder while it is open.
        with contextlib.closing(db.get_conn()) as conn, conn:
            conn.execute("DELETE FROM user_permissions")
            conn.execute("DELETE FROM users")
        os.makedirs(os.path.join(db.LIBRARY_DIR, "my_notes"))
        background_jobs.clear_all_jobs()
        r = _clean(_restore(client, data))
        assert r.status_code == 200, r.text
        assert r.json()["accounts_restored"] == 2
        assert r.json()["folders_left_behind"] == ["my_notes"]


def _db_only_zip():
    import tempfile
    path = os.path.join(tempfile.mkdtemp(), "db_only.zip")
    lbs.write_backup_zip(path, include_media=False)
    with open(path, "rb") as f:
        return f.read()


# ---- storage -----------------------------------------------------------------

def _clips(did, size=200):
    clips = os.path.join(db.drama_dir(did), "dub_clips")
    os.makedirs(clips, exist_ok=True)
    with open(os.path.join(clips, "c.wav"), "wb") as f:
        f.write(b"0" * size)
    return clips


class TestStorage:
    def test_scan_is_dry_run(self, client):
        a, b = _new("A"), _new("B")
        _clips(a), _clips(b)
        r = _clean(client.get(f"{BASE}/storage"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["preset"] == "balanced" and body["would_free_bytes"] == 400
        assert os.path.isdir(os.path.join(db.drama_dir(a), "dub_clips"))
        assert client.get(f"{BASE}/storage?preset=archival").json()["would_free_bytes"] == 0

    def test_bad_preset_422(self, client):
        assert client.get(f"{BASE}/storage?preset=nope").status_code == 422
        assert client.post(f"{BASE}/storage/clean", json={
            "preset": "nope", "confirm": True, "confirm_text": "CLEAN"}).status_code == 422

    @pytest.mark.parametrize("confirm,text", [(True, "clean"), ("true", "CLEAN"),
                                              (False, "CLEAN"), (True, "")])
    def test_wrong_confirm_nothing_removed(self, client, confirm, text):
        a = _new("A")
        clips = _clips(a)
        r = client.post(f"{BASE}/storage/clean",
                        json={"preset": "balanced", "confirm": confirm, "confirm_text": text})
        assert r.status_code == 422
        assert os.path.exists(os.path.join(clips, "c.wav"))

    def test_clean_skips_running(self, client, monkeypatch):
        a, b = _new("A"), _new("B")
        _clips(a), _clips(b)
        _fake_running(monkeypatch, b)
        r = _clean(client.post(f"{BASE}/storage/clean", json={
            "preset": "balanced", "confirm": True, "confirm_text": "CLEAN"}))
        assert r.status_code == 200, r.text
        assert r.json()["freed_bytes"] == 200
        by_id = {x["drama_id"]: x for x in r.json()["results"]}
        assert by_id[b]["error"] == "job_running" and by_id[a]["freed_bytes"] == 200
        assert not os.path.isdir(os.path.join(db.drama_dir(a), "dub_clips"))
        assert os.path.isdir(os.path.join(db.drama_dir(b), "dub_clips"))


# ---- auth on -----------------------------------------------------------------

def _remote_app():
    return TestClient(create_app(ApiSettings(auth_mode="on")), base_url=REMOTE,
                      raise_server_exceptions=False)


def _local_app():
    return TestClient(create_app(ApiSettings(auth_mode="on")), base_url="http://127.0.0.1:8600",
                      client=("127.0.0.1", 5000), raise_server_exceptions=False)


def _headers(session):
    return {"Cookie": f"{api_auth.COOKIE_NAME}={session['session_token']}",
            api_auth.CSRF_HEADER: session["csrf_token"]}


def _household(*extra, email="kid@example.com"):
    u = auth_service.add_user(email)
    for p in extra:
        auth_service.grant_permission(u["id"], p)
    return _headers(auth_service.create_session(u["id"], "pytest", "203.0.113.9"))


def _admin():
    u = auth_service.grant_admin_local("admin@example.com")
    return _headers(auth_service.create_session(u["id"], "pytest", "203.0.113.9"))


_LOCAL_ONLY = [
    ("post", "/bulk/delete", {"json": {"drama_ids": [1], "confirm": True,
                                        "confirm_text": "DELETE"}}),
    ("post", "/export", {"json": {}}),
    ("post", "/backup", {"json": {"database_only": True}}),
    ("post", "/backup/user", {"json": {}}),
    ("get", "/artifacts/backup", {}),
    ("get", "/artifacts/user_backup", {}),
    ("post", "/restore", {"files": {"file": ("b.zip", b"PK", "application/zip")},
                          "data": {"confirm": "true", "confirm_text": "RESTORE"},
                          "headers": {"X-Baihe-Local": "1"}}),
    ("post", "/storage/clean", {"json": {"preset": "balanced", "confirm": True,
                                          "confirm_text": "CLEAN"}}),
]
_ADMIN_LIBRARY = [
    ("post", "/bulk/status", {"json": {"drama_ids": [1], "status": "aligned"}}),
    ("post", "/bulk/tags", {"json": {"drama_ids": [1], "tag": "Favorite", "present": True}}),
    ("post", "/bulk/series", {"json": {"drama_ids": [1], "series_id": 0}}),
    ("get", "/artifacts/backup/info", {}),
    ("get", "/storage", {}),
]


class TestAuthOn:
    def test_no_session_401(self, isolated_db):
        c = _remote_app()
        for method, path, kw in _ADMIN_LIBRARY + [
                ("post", "/bulk/translate", {"json": {"drama_ids": [1]}})]:
            assert getattr(c, method)(BASE + path, **kw).status_code == 401, path

    @pytest.mark.parametrize("method,path,kw", _LOCAL_ONLY)
    def test_remote_admin_refused_local_only(self, isolated_db, method, path, kw):
        c = _remote_app()
        a = _new("A")
        h = _admin()
        kw = dict(kw)
        r = getattr(c, method)(BASE + path, headers={**h, **kw.pop("headers", {})}, **kw)
        assert r.status_code == 403, path
        assert db.get_drama(a) is not None
        assert background_jobs.list_all_jobs() == {}

    @pytest.mark.parametrize("method,path,kw", _ADMIN_LIBRARY)
    def test_household_refused_admin_library(self, isolated_db, method, path, kw):
        c = _remote_app()
        a = _new("A")
        r = getattr(c, method)(BASE + path, headers=_household(), **kw)
        assert r.status_code == 403, path
        assert db.get_drama(a)["status"] == "aligned"

    def test_remote_admin_allowed_admin_library(self, isolated_db):
        c = _remote_app()
        a = _new("A")
        h = _admin()
        r = _clean(c.post(f"{BASE}/bulk/status", headers=h,
                          json={"drama_ids": [a], "status": "dubbed"}))
        assert r.status_code == 200, r.text
        assert db.get_drama(a)["status"] == "dubbed"
        assert _clean(c.get(f"{BASE}/storage", headers=h)).status_code == 200
        assert c.get(f"{BASE}/artifacts/database/info", headers=h).json() is None

    def test_household_no_paid_engine_403_on_claude(self, isolated_db, monkeypatch):
        started = []
        monkeypatch.setattr(job_launch, "start_job",
                            lambda *a, **k: started.append(a) or True)
        monkeypatch.setattr(las.settings_service, "get_monthly_cap_usd", lambda *a, **k: 0.0)
        c = _remote_app()
        a = _new("A")                                   # default engine: claude
        b = _new("B", translation_engine="ollama")
        h = _household()
        assert c.post(f"{BASE}/bulk/translate", headers=h,
                      json={"drama_ids": [a]}).status_code == 403
        assert c.post(f"{BASE}/bulk/translate", headers=h,
                      json={"drama_ids": [a, b]}).status_code == 403
        assert started == []
        # Ollama is open to a member but billed, so it needs the monthly cap like any paid engine.
        assert c.post(f"{BASE}/bulk/translate", headers=h, json={"drama_ids": [b]}).status_code == 400
        monkeypatch.setattr(las.settings_service, "get_monthly_cap_usd", lambda *a, **k: 50.0)
        r = c.post(f"{BASE}/bulk/translate", headers=h, json={"drama_ids": [b]})
        assert r.status_code == 200, r.text
        assert r.json()["queued"] == [b]
        assert len(started) == 1

    def test_household_with_paid_engine_allowed(self, isolated_db, monkeypatch):
        monkeypatch.setattr(job_launch, "start_job", lambda *a, **k: True)
        monkeypatch.setattr(las.settings_service, "get_monthly_cap_usd", lambda *a, **k: 50.0)
        c = _remote_app()
        a = _new("A")
        r = c.post(f"{BASE}/bulk/translate", headers=_household("engines.paid"),
                   json={"drama_ids": [a]})
        assert r.status_code == 200, r.text

    def test_household_bare_403_on_translate(self, isolated_db):
        c = _remote_app()
        u = auth_service.add_user("bare@example.com")
        for p in auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS:
            auth_service.revoke_permission(u["id"], p)
        h = _headers(auth_service.create_session(u["id"]))
        a = _new("A", translation_engine="ollama")
        assert c.post(f"{BASE}/bulk/translate", headers=h,
                      json={"drama_ids": [a]}).status_code == 403

    def test_household_bulk_translate_queues_only_titles_the_member_may_edit(
            self, isolated_db, monkeypatch):
        started = []
        monkeypatch.setattr(job_launch, "start_job",
                            lambda *a, **k: started.append(a) or True)
        monkeypatch.setattr(las.settings_service, "get_monthly_cap_usd", lambda *a, **k: 50.0)
        c = _remote_app()
        me = auth_service.add_user("kid@example.com")
        other = auth_service.add_user("sib@example.com")
        h = _headers(auth_service.create_session(me["id"], "pytest", "203.0.113.9"))
        mine = _new("Mine", translation_engine="ollama", owner_user_id=me["id"], is_private=1)
        theirs = _new("Theirs", translation_engine="ollama", owner_user_id=other["id"],
                      is_private=1)
        shared = _new("Shared", translation_engine="ollama")
        r = c.post(f"{BASE}/bulk/translate", headers=h, json={"drama_ids": [mine, theirs, shared]})
        assert r.status_code == 200, r.text
        assert r.json()["queued"] == [mine, shared]
        assert r.json()["skipped"] == [{"drama_id": theirs, "reason": "not_found"}]
        assert [a[3] for a in started] == [[mine, shared]]

    def test_household_paid_bulk_translate_needs_the_monthly_cap(self, isolated_db, monkeypatch):
        started = []
        monkeypatch.setattr(job_launch, "start_job",
                            lambda *a, **k: started.append(a) or True)
        monkeypatch.setattr(las.settings_service, "get_monthly_cap_usd", lambda *a, **k: 0.0)
        c = _remote_app()
        a = _new("A", translation_engine="claude")
        r = c.post(f"{BASE}/bulk/translate", headers=_household("engines.paid"),
                   json={"drama_ids": [a]})
        assert r.status_code == 400, r.text
        assert "cap" in error_of(r)["message"].lower()
        assert started == []

    def test_local_owner_allowed_local_only(self, isolated_db):
        c = _local_app()
        a = _new("A")
        _clips(a)
        r = c.post(f"{BASE}/storage/clean", json={
            "preset": "balanced", "confirm": True, "confirm_text": "CLEAN"})
        assert r.status_code == 200, r.text

    def test_remote_multipart_restore_refused_before_body_read(self, isolated_db, monkeypatch,
                                                               no_swap):
        c = _remote_app()
        h = _admin()
        read = []
        import starlette.formparsers as fp
        orig = fp.MultiPartParser.parse

        async def spy(self):
            read.append(1)
            return await orig(self)
        monkeypatch.setattr(fp.MultiPartParser, "parse", spy)
        files = {"file": ("b.zip", b"0" * 4096, "application/zip")}
        data = {"confirm": "true", "confirm_text": "RESTORE"}
        assert c.post(f"{BASE}/restore", files=files, data=data,
                      headers=LOCAL_HDR).status_code == 403
        assert c.post(f"{BASE}/restore", files=files, data=data,
                      headers={**h, **LOCAL_HDR}).status_code == 403
        assert read == [] and no_swap == []


# ---- security review follow-ups (L2, L3) ---------------------------------------

class TestMaintenanceBlocksArchiving:
    @pytest.mark.parametrize("path,body", [("/export", {}), ("/backup", {}),
                                           ("/backup", {"database_only": True}),
                                           ("/backup/user", {})])
    def test_409_during_delete_or_cleanup(self, client, path, body):
        _new("A", "translated", translated=True)
        assert job_launch.enter_maintenance()
        try:
            r = client.post(BASE + path, json=body)
            assert r.status_code == 409, r.text
            assert background_jobs.list_all_jobs() == {}
        finally:
            job_launch.exit_maintenance()
        assert not job_launch.maintenance_active()
        assert client.post(BASE + path, json=body).status_code == 200
        # The job it started writes under the test's library; let it finish first.
        assert job_runner.wait_for_job_threads(10.0)


class TestBulkTranslateDoesNotAdopt:
    def test_start_refused_is_skipped_running(self, isolated_db, monkeypatch):
        from core import Line
        did = _new("A", translation_engine="fake")
        db.save_lines(did, [Line(idx=0, start=0.0, end=1.0, zh="你好", en="")])
        per_job = f"translate_{did}"
        cancels = []

        def racing_start(job_id, *a, **k):
            _put_job(job_id)          # someone else's run started first
            return False
        monkeypatch.setattr(job_launch, "start_job", racing_start)
        monkeypatch.setattr(background_jobs, "request_cancel", lambda j: cancels.append(j))
        monkeypatch.setattr(background_jobs, "cancel_queued", lambda j: cancels.append(j))
        _put_job("bulk_test")
        wjs.run_bulk_series_translate_job("bulk_test", [did], {})
        result = background_jobs.get_status("bulk_test")["result"]
        assert result["skipped_running"] == [did]
        assert result["translated"] == []
        assert cancels == []
        assert background_jobs.get_status(per_job)["status"] == "running"


def test_a_database_only_backup_keeps_each_titles_chapters_json(isolated_db, tmp_path):
    import zipfile
    did = _new("Sample Comic")
    manifest = os.path.join(db.drama_dir(did), "chapters.json")
    with open(manifest, "w", encoding="utf-8") as f:
        f.write('{"version": 1, "chapters": [], "hidden": []}')
    with open(os.path.join(db.drama_dir(did), "page.png"), "wb") as f:
        f.write(b"png")
    path = str(tmp_path / "db_only.zip")
    lbs.write_backup_zip(path, include_media=False)
    with zipfile.ZipFile(path) as zf:
        assert f"dramas/{did}/chapters.json" in [n.replace("\\", "/") for n in zf.namelist()]
        assert not [n for n in zf.namelist() if n.endswith("page.png")]
