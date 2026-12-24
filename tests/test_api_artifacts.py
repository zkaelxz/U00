"""Tests for Migration Slice 28: artifact convention + download endpoint."""

import json
import os

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


import storage

from services import artifact_service
from lib.errors import InvalidInputError


@pytest.fixture
def did(isolated_db):
    return isolated_db.create_drama(title_en="D")


def _write(did, kind, name, data=b"hello"):
    path = artifact_service.output_path(did, kind, name)
    with open(path, "wb") as f:
        f.write(data)
    return path


def test_download_and_info(client, did):
    _write(did, "subtitle", "a b.srt", b"12345")
    r = client.get(f"/api/artifacts/dramas/{did}/subtitle")
    assert r.status_code == 200 and r.content == b"12345"
    assert r.headers["content-disposition"] == 'attachment; filename="a_b.srt"'
    info = client.get(f"/api/artifacts/dramas/{did}/subtitle/info").json()
    assert info == {"name": "a b.srt", "size": 5, "kind": "subtitle"}


def test_info_for_an_artifact_never_made_is_null_but_an_unknown_title_is_404(client, did):
    r = client.get(f"/api/artifacts/dramas/{did}/video/info")
    assert r.status_code == 200 and r.json() is None
    assert client.get("/api/artifacts/dramas/9999/video/info").status_code == 404


def test_newest_file_wins(client, did):
    old = _write(did, "epub", "old.epub", b"old")
    os.utime(old, (1, 1))
    _write(did, "epub", "new.epub", b"new")
    assert client.get(f"/api/artifacts/dramas/{did}/epub").content == b"new"


def test_missing_and_unknown(client, did):
    assert client.get(f"/api/artifacts/dramas/{did}/video").status_code == 404
    assert client.get("/api/artifacts/dramas/9999/video").status_code == 404
    assert client.get(f"/api/artifacts/dramas/{did}/secrets").status_code == 422


@pytest.mark.parametrize("bad", ["../x", "a/b", "/etc/passwd", "..", "", "a\\b", "x\x00y"])
def test_output_path_rejects_bad_names(did, bad):
    with pytest.raises(InvalidInputError):
        artifact_service.output_path(did, "subtitle", bad)


def test_traversal_kind_rejected(client, did):
    r = client.get(f"/api/artifacts/dramas/{did}/..%2F..%2Fx")
    assert r.status_code in (404, 422)


@pytest.mark.symlinks
def test_symlink_escape_ignored(client, did, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP")
    folder = os.path.dirname(artifact_service.output_path(did, "audio", "keep.txt"))
    os.symlink(secret, os.path.join(folder, "link.txt"))
    r = client.get(f"/api/artifacts/dramas/{did}/audio")
    assert r.status_code == 404
    assert "TOP" not in r.text and str(tmp_path) not in r.text


@pytest.mark.symlinks
def test_symlink_dir_escape_ignored(client, did, tmp_path, isolated_db):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "f.txt").write_text("TOP")
    exports = os.path.join(isolated_db.drama_dir(did), "exports")
    os.makedirs(exports)
    os.symlink(tmp_path / "out", os.path.join(exports, "video"))
    r = client.get(f"/api/artifacts/dramas/{did}/video")
    assert r.status_code == 404


def test_errors_and_info_leak_no_path(client, did, isolated_db):
    _write(did, "archive", "z.zip")
    body = client.get(f"/api/artifacts/dramas/{did}/archive/info").text
    assert isolated_db.LIBRARY_DIR not in body
    err = client.get(f"/api/artifacts/dramas/{did}/video").text
    assert isolated_db.LIBRARY_DIR not in err


# --- friendly download names -------------------------------------------------

from services import export_service


def _drama(isolated_db, **fields):
    fields.setdefault("title_en", "Healing spell copies everything")
    return isolated_db.create_drama(**fields)


def _disposition(resp):
    return resp.headers["content-disposition"]


def test_softsub_download_uses_title_episode_and_language(client, isolated_db):
    did = _drama(isolated_db, episode_number=12)
    path = _write(did, "softsub_video", f"softsub_video_{did}.mkv")
    artifact_service.set_download_language(did, "softsub_video", os.path.basename(path), "en")
    r = client.get(f"/api/artifacts/dramas/{did}/softsub_video")
    cd = _disposition(r)
    assert 'filename="Healing spell copies everything - Ep 12 - soft sub (en).mkv"' in cd
    assert "filename*=UTF-8''Healing%20spell%20copies%20everything%20-%20Ep%2012%20-%20soft%20sub%20%28en%29.mkv" in cd
    # The stored name and the info route keep the ID-only name.
    assert artifact_service.get_artifact(did, "softsub_video")["name"] == f"softsub_video_{did}.mkv"
    info = client.get(f"/api/artifacts/dramas/{did}/softsub_video/info").json()
    assert info["name"] == f"softsub_video_{did}.mkv"


@pytest.mark.parametrize("kind,stored,language,expected", [
    ("video", "burned_video_{d}.mp4", "en", "Ep 3 - burned-in (en).mp4"),
    ("dubbed_video", "dubbed_video_{d}.mp4", "en", "Ep 3 - dubbed (en).mp4"),
    ("export_video", "export_video_{d}.mkv", "ja+en", "Ep 3 - subtitled (ja+en).mkv"),
    ("audio", "audiobook_{d}.m4b", "ja", "Ep 3 - audiobook (ja).m4b"),
    ("scanlate_zip", "typeset_pages.zip", "translated en", "Ep 3 - pages (translated en).zip"),
    ("scanlate_pdf", "typeset_pages.pdf", "translated en", "Ep 3 - pages (translated en).pdf"),
    ("scanlate_cbz", "typeset_pages.cbz", "translated en", "Ep 3 - pages (translated en).cbz"),
])
def test_each_media_kind_names_its_language(client, isolated_db, kind, stored, language, expected):
    did = _drama(isolated_db, title_en="Show", episode_number=3)
    name = stored.format(d=did)
    _write(did, kind, name)
    artifact_service.set_download_language(did, kind, name, language)
    r = client.get(f"/api/artifacts/dramas/{did}/{kind}")
    assert f'filename="Show - {expected}"' in _disposition(r)


def test_no_language_or_episode_drops_those_parts(client, isolated_db):
    did = _drama(isolated_db, title_en="Show")
    _write(did, "dubbed_video", f"dubbed_video_{did}.mp4")
    r = client.get(f"/api/artifacts/dramas/{did}/dubbed_video")
    assert 'filename="Show - dubbed.mp4"' in _disposition(r)


def test_stale_language_label_is_ignored(isolated_db):
    did = _drama(isolated_db, title_en="Show")
    old = _write(did, "video", "old.mp4")
    artifact_service.set_download_language(did, "video", "old.mp4", "zh")
    new = _write(did, "video", "new.mp4")
    os.utime(old, (1, 1))
    os.utime(new, (2_000_000_000, 2_000_000_000))
    art = artifact_service.get_artifact(did, "video")
    assert art["name"] == "new.mp4" and art["language"] == ""


@pytest.mark.symlinks
def test_label_write_refuses_a_planted_symlink(isolated_db, did, tmp_path):
    _write(did, "video", "v.mp4")
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    base = os.path.dirname(artifact_service.output_path(did, "video", "v.mp4"))
    os.symlink(victim, os.path.join(base, ".download.json"))
    artifact_service.set_download_language(did, "video", "v.mp4", "en")
    assert victim.read_text() == "keep"
    assert artifact_service.get_artifact(did, "video")["language"] == ""


def test_label_write_leaves_no_temp_file_and_survives_a_deleted_drama(isolated_db, did):
    _write(did, "video", "v.mp4")
    artifact_service.set_download_language(did, "video", "v.mp4", "en")
    base = os.path.dirname(artifact_service.output_path(did, "video", "v.mp4"))
    assert sorted(os.listdir(base)) == [".download.json", "v.mp4"]
    isolated_db.delete_drama(did)
    artifact_service.set_download_language(did, "video", "v.mp4", "en")  # must not raise


def test_source_title_is_the_fallback_and_cjk_survives(client, isolated_db):
    did = isolated_db.create_drama(title_en="", title_zh="治愈魔法什么都能复制", episode_number=1)
    _write(did, "dubbed_video", f"dubbed_video_{did}.mp4")
    cd = _disposition(client.get(f"/api/artifacts/dramas/{did}/dubbed_video"))
    assert 'filename="Ep 1 - dubbed.mp4"' in cd
    assert "filename*=UTF-8''%E6%B2%BB%E6%84%88" in cd
    cd.encode("ascii")


@pytest.mark.parametrize("title,expected_stem", [
    ("a/b\\c:d*e?f\"g<h>i|j", "a b c d e f g h i j"),
    ("Name. . .", "Name"),
    ("CON", "CON"),
    ("NUL", "NUL"),
    ("   spaced    out   ", "spaced out"),
    ("emoji 🎬 time", "emoji 🎬 time"),
    ("CON.x", "_CON.x"),
    ("nul.txt", "_nul.txt"),
    ("COM1.foo", "_COM1.foo"),
    ("COM\u00b9.foo", "_COM\u00b9.foo"),
    ("CONOUT$.foo", "_CONOUT$.foo"),
    ("LPT\u00b3 .foo", "_LPT\u00b3 .foo"),
    ("Mr. Smith", "Mr. Smith"),
    ("evil\u202etxt.exe", "eviltxt.exe"),
    ("zero\u200bwidth\u2066x\u2069", "zerowidthx"),
    ("\ufeffBOM title", "BOM title"),
    ("c1\x85ctl", "c1ctl"),
])
def test_download_filename_sanitises(isolated_db, title, expected_stem):
    did = isolated_db.create_drama(title_en=title)
    name = export_service.download_filename(did, "soft sub", "en", ".mkv")
    assert name == f"{expected_stem} - soft sub (en).mkv"
    assert not name.split(".")[0].strip().upper() in {"CON", "NUL", "PRN", "AUX"}


def test_download_filename_only_symbols_falls_back_to_drama_id(isolated_db):
    did = isolated_db.create_drama(title_en="???***")
    assert export_service.download_filename(did, "dubbed", "", "mp4") == f"drama {did} - dubbed.mp4"


def test_download_filename_is_capped_without_cutting_extension_or_pairs(isolated_db):
    did = isolated_db.create_drama(title_en="🎬" * 400, episode_number=5)
    name = export_service.download_filename(did, "bilingual subtitles", "zh+en", "srt")
    assert len(name.encode("utf-8")) <= 255
    assert name.endswith(" - Ep 5 - bilingual subtitles (zh+en).srt")
    name.encode("utf-8")  # a split surrogate pair would raise here
    assert set(name.split(" - ")[0]) == {"🎬"}


def test_download_filename_stem_fits_the_filesystem_limit_for_cjk(isolated_db):
    did = isolated_db.create_drama(title_en="治" * 300, episode_number=2 ** 63 - 1)
    name = export_service.download_filename(did, "bilingual subtitles", "愈" * 80, "srt")
    assert len(name.encode("utf-8")) <= 255
    assert name.endswith(".srt") and name.startswith("治" * 10)
    name.encode("utf-8")


def test_content_disposition_cannot_be_injected():
    cd = export_service.content_disposition('evil"\r\nSet-Cookie: x=1\\.mkv')
    assert "\r" not in cd and "\n" not in cd
    assert cd.count('"') == 2
    assert cd.startswith('attachment; filename="evil_')
    assert "filename*=UTF-8''" in cd
    cd.encode("ascii")


def test_content_disposition_has_ascii_fallback_and_utf8_name():
    cd = export_service.content_disposition("治愈 - Ep 1.srt")
    assert 'filename="Ep 1.srt"' in cd
    assert "filename*=UTF-8''%E6%B2%BB%E6%84%88%20-%20Ep%201.srt" in cd


def test_subtitle_downloads_name_the_field_language(client, isolated_db):
    from core import Line
    did = _drama(isolated_db, source_language="ja", episode_number=12)
    isolated_db.save_lines(did, [Line(idx=0, start=0.0, end=1.0, zh="こんにちは", en="Hello")])
    cases = {"en": "subtitles (en)", "zh": "subtitles (ja)", "bilingual": "bilingual subtitles (ja+en)"}
    for field, label in cases.items():
        r = client.get(f"/api/export/dramas/{did}/subtitle", params={"fmt": "srt", "field": field})
        cd = _disposition(r)
        assert f'filename="Healing spell copies everything - Ep 12 - {label}.srt"' in cd
        assert "filename*=UTF-8''" in cd


def _label_dir(did):
    return os.path.dirname(artifact_service.output_path(did, "softsub_video", "x.mkv"))


def test_symlinked_download_label_is_ignored(did, tmp_path):
    name = f"softsub_video_{did}.mkv"
    st = os.stat(_write(did, "softsub_video", name))
    real = tmp_path / "label.json"
    real.write_text(json.dumps({"file": name, "language": "en",
                                "size": st.st_size, "mtime_ns": st.st_mtime_ns}))
    try:
        os.symlink(real, os.path.join(_label_dir(did), ".download.json"))
    except (OSError, NotImplementedError):
        pytest.skip("no symlinks here")
    assert artifact_service.get_artifact(did, "softsub_video")["language"] == ""


def test_oversized_download_label_is_ignored(did):
    name = f"softsub_video_{did}.mkv"
    st = os.stat(_write(did, "softsub_video", name))
    pad = "x" * 8192
    with open(os.path.join(_label_dir(did), ".download.json"), "w") as f:
        json.dump({"file": name, "language": "en", "size": st.st_size,
                   "mtime_ns": st.st_mtime_ns, "pad": pad}, f)
    assert artifact_service.get_artifact(did, "softsub_video")["language"] == ""


def test_label_of_a_replaced_file_is_not_applied_when_the_new_label_write_failed(isolated_db):
    did = _drama(isolated_db, title_en="Show")
    path = _write(did, "video", "burned_video.mp4", b"english export")
    artifact_service.set_download_language(did, "video", "burned_video.mp4", "en")
    assert artifact_service.get_artifact(did, "video")["language"] == "en"
    # A zh re-export reuses the name; its label write failed, so the "en" one stays.
    with open(path, "wb") as f:
        f.write(b"chinese export, different size")
    assert artifact_service.get_artifact(did, "video")["language"] == ""


def test_label_is_written_before_the_move_and_a_download_in_between_gets_no_language(
        isolated_db, tmp_path):
    from services import media_export_service
    did = _drama(isolated_db, title_en="Show")
    _write(did, "video", "burned_video.mp4", b"english export")
    final = artifact_service.output_path(did, "video", "burned_video.mp4")
    artifact_service.set_download_language(did, "video", "burned_video.mp4", "en")
    src = tmp_path / "out.mp4"
    src.write_bytes(b"chinese export, different size")
    seen = []
    real_replace = os.replace

    def spying_replace(a, b):
        if str(b) == final:   # the label store replaces its own files too
            seen.append(artifact_service.get_artifact(did, "video")["language"])  # the old file mid-swap
        return real_replace(a, b)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(storage.os, "replace", spying_replace)
        media_export_service._move_labelled(did, "video", str(src), final, "zh")
    assert seen == [""]
    assert artifact_service.get_artifact(did, "video")["language"] == "zh"


def test_a_failed_move_removes_the_label_written_ahead(isolated_db, tmp_path):
    from services import media_export_service
    did = _drama(isolated_db, title_en="Show")
    final = artifact_service.output_path(did, "video", "burned_video.mp4")
    src = tmp_path / "out.mp4"
    src.write_bytes(b"x")
    real_replace = os.replace

    def failing_replace(a, b):
        if str(b) == final:
            raise OSError("disk full")
        return real_replace(a, b)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(storage.os, "replace", failing_replace)
        with pytest.raises(OSError):
            media_export_service._move_labelled(did, "video", str(src), final, "zh")
    assert ".download.json" not in os.listdir(os.path.dirname(final))


def test_a_failed_move_over_an_existing_export_restores_its_language(isolated_db, tmp_path):
    from services import media_export_service
    did = _drama(isolated_db, title_en="Show")
    _write(did, "video", "burned_video.mp4", b"english export")
    final = artifact_service.output_path(did, "video", "burned_video.mp4")
    artifact_service.set_download_language(did, "video", "burned_video.mp4", "en")
    src = tmp_path / "out.mp4"
    src.write_bytes(b"chinese export, different size")
    real_replace = os.replace

    def locked_replace(a, b):
        if str(b) == final:
            raise PermissionError("being downloaded")
        return real_replace(a, b)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(storage.os, "replace", locked_replace)
        with pytest.raises(OSError):
            media_export_service._move_labelled(did, "video", str(src), final, "zh")
    assert artifact_service.get_artifact(did, "video")["language"] == "en"


class TestRemoveOtherFiles:
    def _write(self, did, kind, name):
        path = artifact_service.output_path(did, kind, name)
        with open(path, "wb") as f:
            f.write(b"x")
        return path

    def test_keeps_only_the_named_file(self, did):
        keep = self._write(did, "softsub_video", "a.mkv")
        old = self._write(did, "softsub_video", "a.mp4")
        artifact_service.remove_other_files(did, "softsub_video", "a.mkv")
        assert os.path.exists(keep) and not os.path.exists(old)

    def test_a_linked_kind_folder_is_never_followed(self, did, isolated_db):
        exports = os.path.join(isolated_db.drama_dir(did), "exports")
        os.makedirs(exports, exist_ok=True)
        elsewhere = os.path.join(isolated_db.drama_dir(did), "dub_clips")
        os.makedirs(elsewhere)
        victim = os.path.join(elsewhere, "keep_me.wav")
        with open(victim, "wb") as f:
            f.write(b"x")
        try:
            os.symlink(elsewhere, os.path.join(exports, "softsub_video"), target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("this platform cannot create symlinks")
        artifact_service.remove_other_files(did, "softsub_video", "new.mkv")
        assert os.path.exists(victim)

    def test_a_linked_exports_folder_is_never_followed(self, did, isolated_db):
        ddir = isolated_db.drama_dir(did)
        elsewhere = os.path.join(ddir, "other")
        os.makedirs(os.path.join(elsewhere, "softsub_video"))
        victim = os.path.join(elsewhere, "softsub_video", "keep_me.wav")
        with open(victim, "wb") as f:
            f.write(b"x")
        try:
            os.symlink(elsewhere, os.path.join(ddir, "exports"), target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("this platform cannot create symlinks")
        artifact_service.remove_other_files(did, "softsub_video", "new.mkv")
        assert os.path.exists(victim)

    def test_a_failing_lookup_does_not_raise(self, did, monkeypatch):
        old = self._write(did, "softsub_video", "a.mp4")

        def locked(*a, **k):
            raise RuntimeError("database is locked")
        monkeypatch.setattr(artifact_service.db, "get_drama", locked)
        artifact_service.remove_other_files(did, "softsub_video", "a.mkv")
        assert os.path.exists(old)


@pytest.mark.parametrize("kind", ["subtitle", "epub", "softsub_video", "export_video"])
def test_text_artifact_needs_lines_read(isolated_db, kind):
    """A member who may stream media but not read line text (lines.read
    revoked) can't download a text export, the same rule as
    GET /api/export/dramas/{id}/subtitle; media kinds stay media.stream."""
    from fastapi.testclient import TestClient
    from api import auth as api_auth
    from api.api_config import ApiSettings
    from api.server import create_app
    from services import auth_service
    u = auth_service.add_user("listener@example.com")
    auth_service.grant_permission(u["id"], "media.stream")
    s = auth_service.create_session(u["id"])
    headers = {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}"}
    did = isolated_db.create_drama(title_en="Shared", source_language="zh",
                                   owner_user_id=u["id"], is_private=0)
    _write(did, kind, "t." + {"subtitle": "srt", "epub": "epub"}.get(kind, "mkv"), b"Hello there")
    _write(did, "audio", "a.mp3", b"ID3")
    c = TestClient(create_app(ApiSettings(auth_mode="on", serve_frontend=False)),
                   base_url="https://baihe.example.com", raise_server_exceptions=False)
    assert c.get(f"/api/artifacts/dramas/{did}/{kind}", headers=headers).status_code == 200
    auth_service.revoke_permission(u["id"], "lines.read")
    r = c.get(f"/api/artifacts/dramas/{did}/{kind}", headers=headers)
    assert r.status_code == 403 and b"Hello" not in r.content
    assert c.get(f"/api/artifacts/dramas/{did}/audio", headers=headers).status_code == 200
