"""Tests for Migration Slices 29-30: audiobook and burned-in video export jobs.
ffmpeg is never run: subprocess.run / shutil.which are patched."""

import copy
import os
import subprocess
import sys
import threading
import time
from urllib.parse import unquote

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


import background_jobs
import media_inspect
from jobs import job_launch, job_table
from services import listen_service
import storage
import video_export
from core import Line
from lib import atomic_write, proc
from services import artifact_service, export_service, media_export_service
from lib.errors import NotFoundError
from tests.api_helpers import error_of
from tests.job_helpers import wait_for_job


_REAL_STREAM_TREE = proc.stream_tree
_PROBE = {"format": {"duration": "4.0"},
          "streams": [{"index": 0, "codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080,
                       "r_frame_rate": "25/1"},
                      {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 2}]}


class FakeFfmpeg:
    def __init__(self):
        self.calls = []
        self.fail = False
        self.probe = copy.deepcopy(_PROBE)
        self.texts = {}     # the text files "Export video" left for ffmpeg, by name
        self.end = {"returncode": 0, "timed_out": False, "cancelled": False}


@pytest.fixture(autouse=True)
def fake_ffmpeg(monkeypatch):
    """ffmpeg 'installed'; subprocess.run records the command and writes the
    output file (the last argument, relative to cwd when cwd is given)."""
    fake = FakeFfmpeg()
    monkeypatch.setattr(media_export_service.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    # The frame-size probe runs ffprobe, which this fake would answer as ffmpeg.
    monkeypatch.setattr(export_service, "video_frame_aspect", lambda path: None)

    def fake_run(cmd, **kwargs):
        fake.calls.append((cmd, kwargs))
        if fake.fail:
            raise subprocess.CalledProcessError(1, cmd, stderr=b"/secret/path")
        out = cmd[-1]
        if kwargs.get("cwd"):
            out = os.path.join(kwargs["cwd"], out)
        with open(out, "wb") as f:
            f.write(b"media")

    def fake_stream(cmd, timeout, **kwargs):
        folder = kwargs["cwd"]
        for name in os.listdir(folder):
            with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as f:
                fake.texts[name] = f.read()
        try:
            fake_run(cmd, timeout=timeout, **kwargs)
        except subprocess.CalledProcessError:
            yield {"line": "/secret/path: Invalid data found\n"}
            fake.end["returncode"] = 1
        yield dict(fake.end)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(background_jobs, "run_cancellable",
                        lambda job_id, cmd, **kw: fake_run(cmd, **kw))
    monkeypatch.setattr(media_export_service.proc, "stream_tree", fake_stream)
    monkeypatch.setattr(media_inspect, "run_ffprobe", lambda path, **kw: fake.probe)
    return fake


@pytest.fixture(autouse=True)
def clean_jobs():
    with job_table._lock:
        job_table._jobs.clear()
    yield
    with job_table._lock:
        job_table._jobs.clear()


@pytest.fixture
def drama(isolated_db):
    did = isolated_db.create_drama(title_en="D")
    isolated_db.save_lines(did, [
        Line(idx=0, start=0.0, end=2.0, zh="你好", en="Hello"),
        Line(idx=1, start=2.0, end=4.0, zh="再见", en="Bye"),
    ])
    return did


def _touch(isolated_db, did, name):
    ddir = isolated_db.drama_dir(did)
    os.makedirs(ddir, exist_ok=True)
    with open(os.path.join(ddir, name), "wb") as f:
        f.write(b"RIFFxxxx")


def _no_artifact(did, kind):
    with pytest.raises(NotFoundError):
        artifact_service.get_artifact(did, kind)


def test_job_prefixes_registered():
    assert "audiobook_" in background_jobs.DRAMA_JOB_PREFIXES
    assert "burned_video_" in background_jobs.DRAMA_JOB_PREFIXES


# ---- Slice 29: audiobook ----------------------------------------------------

def test_audiobook_runs_and_writes_artifact(local_client, drama, isolated_db, fake_ffmpeg):
    _touch(isolated_db, drama, "narration_track.wav")
    r = local_client.post(f"/api/export/dramas/{drama}/audiobook")
    assert r.status_code == 200
    assert r.json() == {"job_id": f"audiobook_{drama}"}
    assert wait_for_job(f"audiobook_{drama}", timeout=6.0)["status"] == "done"
    assert artifact_service.get_artifact(drama, "audio")["name"] == f"audiobook_{drama}.m4b"
    cmd, kwargs = fake_ffmpeg.calls[0]
    assert cmd[0] == "ffmpeg" and "ipod" in cmd
    assert "shell" not in kwargs
    assert local_client.get(f"/api/artifacts/dramas/{drama}/audio").status_code == 200


def test_audiobook_unknown_drama_404(local_client):
    assert local_client.post("/api/export/dramas/999/audiobook").status_code == 404


def test_audiobook_no_lines_422(local_client, isolated_db):
    did = isolated_db.create_drama(title_en="Empty")
    r = local_client.post(f"/api/export/dramas/{did}/audiobook")
    assert r.status_code == 422
    assert error_of(r)["message"] == "This title has no lines to export."


def test_audiobook_no_narration_422(local_client, drama):
    r = local_client.post(f"/api/export/dramas/{drama}/audiobook")
    assert r.status_code == 422
    assert error_of(r)["message"] == "There is no narration yet. Create it with Listen in the Reader first."


def test_audiobook_ffmpeg_missing_503(local_client, drama, isolated_db, monkeypatch):
    _touch(isolated_db, drama, "narration_track.wav")
    monkeypatch.setattr(media_export_service.shutil, "which", lambda name: None)
    r = local_client.post(f"/api/export/dramas/{drama}/audiobook")
    assert r.status_code == 503
    assert "ffmpeg" in error_of(r)["message"]


def test_audiobook_accepts_a_flac_narration_track(local_client, drama, isolated_db, monkeypatch):
    _touch(isolated_db, drama, "narration_track.flac")
    monkeypatch.setattr(media_export_service.shutil, "which", lambda name: None)
    # Past the "no narration yet" check, so the next refusal is the missing ffmpeg.
    assert local_client.post(f"/api/export/dramas/{drama}/audiobook").status_code == 503


def test_audiobook_duplicate_409(local_client, drama, isolated_db):
    _touch(isolated_db, drama, "narration_track.wav")
    with job_table._lock:
        job_table._jobs[f"audiobook_{drama}"] = {"status": "running"}
    assert local_client.post(f"/api/export/dramas/{drama}/audiobook").status_code == 409


def test_audiobook_failure_leaves_no_artifact_and_no_paths(local_client, drama, isolated_db, fake_ffmpeg):
    _touch(isolated_db, drama, "narration_track.wav")
    fake_ffmpeg.fail = True
    local_client.post(f"/api/export/dramas/{drama}/audiobook")
    st = wait_for_job(f"audiobook_{drama}", timeout=6.0)
    assert st["status"] == "error"
    assert "/secret" not in st["error"] and isolated_db.drama_dir(drama) not in st["error"]
    _no_artifact(drama, "audio")


# ---- Slice 30: burned-in video ----------------------------------------------

def _add_video(isolated_db, did, name="source.mp4"):
    _touch(isolated_db, did, name)
    isolated_db.update_drama(did, source_video_filename=name)


def test_burned_video_runs_and_writes_artifact(local_client, drama, isolated_db, fake_ffmpeg):
    _add_video(isolated_db, drama)
    r = local_client.post(f"/api/export/dramas/{drama}/burned-video", json={"style": {"size": 30}})
    assert r.status_code == 200
    assert r.json() == {"job_id": f"burned_video_{drama}"}
    assert wait_for_job(f"burned_video_{drama}", timeout=6.0)["status"] == "done"
    assert artifact_service.get_artifact(drama, "video")["name"] == f"burned_video_{drama}.mp4"
    cmd, kwargs = fake_ffmpeg.calls[0]
    assert cmd[0] == "ffmpeg" and isinstance(cmd, list) and "shell" not in kwargs
    assert cmd[cmd.index("-vf") + 1] == "fps=25.0,subtitles=subs.ass,crop=trunc(iw/2)*2:trunc(ih/2)*2"
    assert kwargs["cwd"]
    assert local_client.get(f"/api/artifacts/dramas/{drama}/video").status_code == 200


@pytest.mark.parametrize("name,codec,faststart", [
    ("source.mp4", "libx264", True), ("source.mov", "libx264", True),
    ("source.mkv", "libx264", False), ("source.webm", "libvpx-vp9", False),
])
def test_burned_video_pins_an_8_bit_encoder_per_container(
        local_client, drama, isolated_db, fake_ffmpeg, name, codec, faststart):
    _add_video(isolated_db, drama, name)
    assert local_client.post(f"/api/export/dramas/{drama}/burned-video").status_code == 200
    assert wait_for_job(f"burned_video_{drama}", timeout=6.0)["status"] == "done"
    cmd, _ = fake_ffmpeg.calls[0]
    assert cmd[cmd.index("-c:v") + 1] == codec
    assert cmd[cmd.index("-pix_fmt") + 1] == "yuv420p"
    assert ("+faststart" in cmd) is faststart
    assert cmd[-1] == f"out{os.path.splitext(name)[1]}"


@pytest.mark.parametrize("named,rate", [("1/1", "25"), ("30/1", "30.0")])
def test_burned_video_has_enough_pictures_for_every_line(
        local_client, drama, isolated_db, fake_ffmpeg, named, rate):
    fake_ffmpeg.probe["streams"][0]["r_frame_rate"] = named
    _add_video(isolated_db, drama)
    assert local_client.post(f"/api/export/dramas/{drama}/burned-video").status_code == 200
    assert wait_for_job(f"burned_video_{drama}", timeout=6.0)["status"] == "done"
    cmd, _ = fake_ffmpeg.calls[0]
    # Before the lines are drawn: one picture a second would leave out every line that falls between two.
    assert _values(cmd, "-vf") == [f"fps={rate},subtitles=subs.ass,crop=trunc(iw/2)*2:trunc(ih/2)*2"]


def test_burned_video_refuses_a_sound_file_with_cover_art(local_client, drama, isolated_db, fake_ffmpeg):
    # ffmpeg never finishes a frame-rate step on cover art, so the run must not start.
    fake_ffmpeg.probe["streams"][0]["disposition"] = {"attached_pic": 1}
    _add_video(isolated_db, drama)
    r = local_client.post(f"/api/export/dramas/{drama}/burned-video")
    assert r.status_code == 422 and error_of(r)["message"] == "The source file has no picture, only sound."
    assert not fake_ffmpeg.calls and background_jobs.get_status(f"burned_video_{drama}") is None


def test_burned_video_keeps_overlapping_cues(local_client, drama, isolated_db, monkeypatch):
    isolated_db.save_lines(drama, [
        Line(idx=0, start=0.0, end=3.0, zh="你好", en="Hello"),
        Line(idx=1, start=2.0, end=4.0, zh="再见", en="Bye"),
    ])
    _add_video(isolated_db, drama)
    seen = {}

    def fake(job_id, cmd, cwd=None, **kw):
        with open(os.path.join(cwd, "subs.ass"), encoding="utf-8") as f:
            seen["ass"] = f.read()
        with open(os.path.join(cwd, cmd[-1]), "wb") as f:
            f.write(b"x")
    monkeypatch.setattr(media_export_service.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(background_jobs, "run_cancellable", fake)
    assert local_client.post(f"/api/export/dramas/{drama}/burned-video").status_code == 200
    assert wait_for_job(f"burned_video_{drama}", timeout=6.0)["status"] == "done"
    assert "0:00:00.00,0:00:03.00" in seen["ass"] and "0:00:02.00,0:00:04.00" in seen["ass"]


@pytest.mark.parametrize("endpoint,body,job", [
    ("burned-video", {"field": "zh"}, "burned_video_"),
    ("softsub-video", {"field": "zh", "subtitle_format": "ass"}, "softsub_video_"),
])
def test_ass_video_exports_fit_long_cjk_rows_to_a_portrait_video(
        local_client, drama, isolated_db, monkeypatch, endpoint, body, job):
    import subtitle_ass
    text = "他说这件事我们明天再谈吧今天太晚了然后转身离开了房间"
    isolated_db.save_lines(drama, [Line(idx=0, start=0.0, end=3.0, zh=text, en="")])
    _add_video(isolated_db, drama, "source.mp4")
    probed = []
    monkeypatch.setattr(export_service, "video_frame_aspect",
                        lambda path: probed.append(path) or 9 / 16)
    seen = {}

    def fake(job_id, cmd, cwd=None, **kw):
        with open(os.path.join(cwd, "subs.ass"), encoding="utf-8") as f:
            seen["ass"] = f.read()
        with open(os.path.join(cwd, cmd[-1]), "wb") as f:
            f.write(b"x")
    monkeypatch.setattr(background_jobs, "run_cancellable", fake)
    assert local_client.post(f"/api/export/dramas/{drama}/{endpoint}", json=body).status_code == 200
    assert wait_for_job(f"{job}{drama}", timeout=6.0)["status"] == "done"
    assert probed and probed[0].endswith("source.mp4")
    rows = next(l for l in seen["ass"].splitlines() if l.startswith("Dialogue:")).split(",", 9)[9]
    limit = subtitle_ass.ass_cjk_row_limit(subtitle_ass.ASS_PRESETS["Clean"], 9 / 16)
    assert "".join(rows.split("\\N")) == text
    assert all(len(r) <= limit for r in rows.split("\\N"))


def test_burned_video_ffmpeg_has_a_timeout(local_client, drama, isolated_db, fake_ffmpeg):
    """B-05 leftover: the burned-video ffmpeg run is bounded like the others."""
    _add_video(isolated_db, drama)
    local_client.post(f"/api/export/dramas/{drama}/burned-video", json={})
    assert wait_for_job(f"burned_video_{drama}", timeout=6.0)["status"] == "done"
    assert fake_ffmpeg.calls[0][1]["timeout"] == media_export_service._VIDEO_TIMEOUT_S


def test_burned_video_body_optional(local_client, drama, isolated_db):
    _add_video(isolated_db, drama)
    assert local_client.post(f"/api/export/dramas/{drama}/burned-video").status_code == 200
    wait_for_job(f"burned_video_{drama}", timeout=6.0)


@pytest.mark.parametrize("body", [
    {"style": {"font": "Ar\nial"}}, {"style": {"font": "A\x07"}}, {"style": {"size": 999}},
    {"preset": "Nope"}, {"style": {"primary": "red"}}])
def test_burned_video_bad_style_422(local_client, drama, isolated_db, body, fake_ffmpeg):
    _add_video(isolated_db, drama)
    assert local_client.post(f"/api/export/dramas/{drama}/burned-video", json=body).status_code == 422
    assert not fake_ffmpeg.calls


def test_burned_video_unknown_drama_404(local_client):
    assert local_client.post("/api/export/dramas/999/burned-video").status_code == 404


def test_burned_video_no_lines_422(local_client, isolated_db):
    did = isolated_db.create_drama(title_en="Empty")
    assert local_client.post(f"/api/export/dramas/{did}/burned-video").status_code == 422


def test_burned_video_no_source_video_422(local_client, drama):
    r = local_client.post(f"/api/export/dramas/{drama}/burned-video")
    assert r.status_code == 422
    assert error_of(r)["message"] == "No source video uploaded for this title."


def test_burned_video_traversal_filename_rejected(local_client, drama, isolated_db):
    isolated_db.update_drama(drama, source_video_filename="../evil.mp4")
    assert local_client.post(f"/api/export/dramas/{drama}/burned-video").status_code == 422


def test_burned_video_ffmpeg_missing_503(local_client, drama, isolated_db, monkeypatch):
    _add_video(isolated_db, drama)
    monkeypatch.setattr(media_export_service.shutil, "which", lambda name: None)
    assert local_client.post(f"/api/export/dramas/{drama}/burned-video").status_code == 503


def test_burned_video_duplicate_409(local_client, drama, isolated_db):
    _add_video(isolated_db, drama)
    with job_table._lock:
        job_table._jobs[f"burned_video_{drama}"] = {"status": "queued"}
    assert local_client.post(f"/api/export/dramas/{drama}/burned-video").status_code == 409


def test_burned_video_failure_no_artifact_no_paths(local_client, drama, isolated_db, fake_ffmpeg):
    _add_video(isolated_db, drama)
    fake_ffmpeg.fail = True
    local_client.post(f"/api/export/dramas/{drama}/burned-video")
    st = wait_for_job(f"burned_video_{drama}", timeout=6.0)
    assert st["status"] == "error"
    assert "/secret" not in st["error"] and isolated_db.drama_dir(drama) not in st["error"]
    _no_artifact(drama, "video")


# ---- B-05: cancel kills the ffmpeg run -------------------------------------

@pytest.fixture
def cancelled_ffmpeg(monkeypatch):
    def fake(job_id, cmd, **kw):
        raise background_jobs.JobCancelled(job_id)
    monkeypatch.setattr(background_jobs, "run_cancellable", fake)


def test_audiobook_cancel_ends_cancelled_no_artifact(local_client, drama, isolated_db,
                                                      fake_ffmpeg, cancelled_ffmpeg):
    _touch(isolated_db, drama, "narration_track.wav")
    local_client.post(f"/api/export/dramas/{drama}/audiobook")
    assert wait_for_job(f"audiobook_{drama}", timeout=6.0)["status"] == "cancelled"
    _no_artifact(drama, "audio")


def test_burned_video_cancel_ends_cancelled_no_artifact(local_client, drama, isolated_db,
                                                         fake_ffmpeg, cancelled_ffmpeg):
    _add_video(isolated_db, drama)
    local_client.post(f"/api/export/dramas/{drama}/burned-video")
    assert wait_for_job(f"burned_video_{drama}", timeout=6.0)["status"] == "cancelled"
    _no_artifact(drama, "video")


# ---- Parity E17: soft-subtitle video ----------------------------------------

def test_new_video_prefixes_registered():
    assert "softsub_video_" in background_jobs.DRAMA_JOB_PREFIXES
    assert "dubbed_video_" in background_jobs.DRAMA_JOB_PREFIXES


def test_softsub_runs_and_writes_artifact(local_client, drama, isolated_db, fake_ffmpeg):
    _add_video(isolated_db, drama, "source.mkv")
    r = local_client.post(f"/api/export/dramas/{drama}/softsub-video", json={"field": "bilingual"})
    assert r.status_code == 200
    assert r.json() == {"job_id": f"softsub_video_{drama}"}
    assert wait_for_job(f"softsub_video_{drama}", timeout=6.0)["status"] == "done"
    assert artifact_service.get_artifact(drama, "softsub_video")["name"] == f"softsub_video_{drama}.mkv"
    cmd, kwargs = fake_ffmpeg.calls[0]
    assert cmd[0] == "ffmpeg" and "shell" not in kwargs and kwargs["cwd"]
    assert "subs.srt" in cmd and cmd[cmd.index("-c:s") + 1] == "srt"
    assert "language=und" in cmd


def test_softsub_other_container_becomes_mkv(local_client, drama, isolated_db, fake_ffmpeg):
    _add_video(isolated_db, drama, "source.webm")
    assert local_client.post(f"/api/export/dramas/{drama}/softsub-video").status_code == 200
    assert wait_for_job(f"softsub_video_{drama}", timeout=6.0)["status"] == "done"
    assert artifact_service.get_artifact(drama, "softsub_video")["name"] == f"softsub_video_{drama}.mkv"
    cmd, _ = fake_ffmpeg.calls[0]
    assert cmd[-1].endswith(".mkv") and cmd[cmd.index("-c:s") + 1] == "srt" and "language=eng" in cmd


def test_softsub_source_track_is_tagged_with_the_title_language(local_client, drama, isolated_db,
                                                                fake_ffmpeg):
    isolated_db.update_drama(drama, source_language="ja")
    _add_video(isolated_db, drama, "source.mkv")
    assert local_client.post(f"/api/export/dramas/{drama}/softsub-video",
                             json={"field": "zh"}).status_code == 200
    assert wait_for_job(f"softsub_video_{drama}", timeout=6.0)["status"] == "done"
    cmd, _ = fake_ffmpeg.calls[0]
    assert "language=jpn" in cmd


def test_ass_exports_refuse_a_title_with_nothing_translated(local_client, isolated_db, fake_ffmpeg):
    raw = isolated_db.create_drama(title_en="Raw")
    isolated_db.save_lines(raw, [Line(idx=0, start=0.0, end=2.0, zh="你好", en="")])
    _add_video(isolated_db, raw)
    r = local_client.post(f"/api/export/dramas/{raw}/ass", json={"field": "en"})
    assert r.status_code == 409 and "no translated lines" in r.json()["error"]["message"]
    r = local_client.post(f"/api/export/dramas/{raw}/burned-video", json={"field": "en"})
    assert r.status_code == 409
    r = local_client.post(f"/api/export/dramas/{raw}/softsub-video",
                          json={"field": "en", "subtitle_format": "ass"})
    assert r.status_code == 409
    assert fake_ffmpeg.calls == []
    assert local_client.post(f"/api/export/dramas/{raw}/ass", json={"field": "zh"}).status_code == 200


def test_softsub_srt_holds_the_lines(local_client, drama, isolated_db, monkeypatch):
    _add_video(isolated_db, drama)
    seen = {}

    def fake(job_id, cmd, cwd=None, **kw):
        with open(os.path.join(cwd, "subs.srt"), encoding="utf-8") as f:
            seen["srt"] = f.read()
        with open(os.path.join(cwd, cmd[-1]), "wb") as f:
            f.write(b"x")
        seen["timeout"] = kw.get("timeout")
    monkeypatch.setattr(background_jobs, "run_cancellable", fake)
    local_client.post(f"/api/export/dramas/{drama}/softsub-video", json={"field": "zh"})
    assert wait_for_job(f"softsub_video_{drama}", timeout=6.0)["status"] == "done"
    assert "你好" in seen["srt"] and "Hello" not in seen["srt"]
    assert seen["timeout"] and seen["timeout"] > 0


def test_softsub_ass_forces_mkv_and_keeps_overlapping_cues(local_client, drama, isolated_db, monkeypatch):
    isolated_db.save_lines(drama, [
        Line(idx=0, start=0.0, end=3.0, zh="你好", en="Hello"),
        Line(idx=1, start=2.0, end=4.0, zh="再见", en="Bye"),
    ])
    _add_video(isolated_db, drama, "source.mp4")
    seen = {}

    def fake(job_id, cmd, cwd=None, **kw):
        with open(os.path.join(cwd, "subs.ass"), encoding="utf-8") as f:
            seen["ass"] = f.read()
        seen["cmd"] = cmd
        with open(os.path.join(cwd, cmd[-1]), "wb") as f:
            f.write(b"x")
    monkeypatch.setattr(background_jobs, "run_cancellable", fake)
    r = local_client.post(f"/api/export/dramas/{drama}/softsub-video", json={"subtitle_format": "ass"})
    assert r.status_code == 200
    assert wait_for_job(f"softsub_video_{drama}", timeout=6.0)["status"] == "done"
    assert artifact_service.get_artifact(drama, "softsub_video")["name"] == f"softsub_video_{drama}.mkv"
    cmd = seen["cmd"]
    assert cmd[-1].endswith(".mkv") and cmd[cmd.index("-c:s") + 1] == "ass"
    # Line 0 still ends at 0:00:03.00, after line 1 starts at 0:00:02.00.
    assert "0:00:00.00,0:00:03.00" in seen["ass"] and "0:00:02.00,0:00:04.00" in seen["ass"]


def test_newer_softsub_export_removes_the_older_one_of_another_container(
        local_client, drama, isolated_db, fake_ffmpeg):
    _add_video(isolated_db, drama)
    assert local_client.post(f"/api/export/dramas/{drama}/softsub-video").status_code == 200
    assert wait_for_job(f"softsub_video_{drama}", timeout=6.0)["status"] == "done"
    kind_dir = os.path.dirname(artifact_service.get_artifact(drama, "softsub_video")["path"])
    assert os.listdir(kind_dir).count(f"softsub_video_{drama}.mp4") == 1
    with job_table._lock:
        job_table._jobs.clear()
    r = local_client.post(f"/api/export/dramas/{drama}/softsub-video", json={"subtitle_format": "ass"})
    assert r.status_code == 200
    assert wait_for_job(f"softsub_video_{drama}", timeout=6.0)["status"] == "done"
    served = artifact_service.get_artifact(drama, "softsub_video")
    assert served["name"] == f"softsub_video_{drama}.mkv"
    assert [n for n in os.listdir(kind_dir) if not n.startswith(".")] == [served["name"]]
    assert served["language"] == "en"


@pytest.mark.parametrize("body", [{"field": "fr"}, {"field": "en", "extra": 1},
                                  {"include_notes": "yes"}, {"subtitle_format": "vtt"}])
def test_softsub_bad_body_422(local_client, drama, isolated_db, body, fake_ffmpeg):
    _add_video(isolated_db, drama)
    assert local_client.post(f"/api/export/dramas/{drama}/softsub-video", json=body).status_code == 422
    assert not fake_ffmpeg.calls


def test_softsub_guards(local_client, drama, isolated_db, monkeypatch):
    assert local_client.post("/api/export/dramas/999/softsub-video").status_code == 404
    r = local_client.post(f"/api/export/dramas/{drama}/softsub-video")
    assert r.status_code == 422 and error_of(r)["message"] == "No source video uploaded for this title."
    empty = isolated_db.create_drama(title_en="Empty")
    _add_video(isolated_db, empty)
    assert local_client.post(f"/api/export/dramas/{empty}/softsub-video").status_code == 422
    _add_video(isolated_db, drama)
    monkeypatch.setattr(media_export_service.shutil, "which", lambda name: None)
    assert local_client.post(f"/api/export/dramas/{drama}/softsub-video").status_code == 503


@pytest.mark.parametrize("running", ["burned_video_", "softsub_video_", "dubbed_video_", "export_video_"])
def test_video_jobs_one_at_a_time(local_client, drama, isolated_db, running):
    _add_video(isolated_db, drama)
    _touch(isolated_db, drama, "dub_track.wav")
    with job_table._lock:
        job_table._jobs[f"{running}{drama}"] = {"status": "running"}
    for path in ("softsub-video", "dubbed-video", "burned-video", "export-video"):
        assert local_client.post(f"/api/export/dramas/{drama}/{path}").status_code == 409, path


def test_softsub_failure_and_timeout_no_artifact_no_paths(local_client, drama, isolated_db, monkeypatch):
    _add_video(isolated_db, drama)

    def hang(job_id, cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    monkeypatch.setattr(background_jobs, "run_cancellable", hang)
    local_client.post(f"/api/export/dramas/{drama}/softsub-video")
    st = wait_for_job(f"softsub_video_{drama}", timeout=6.0)
    assert st["status"] == "error" and "too long" in st["error"]
    assert isolated_db.drama_dir(drama) not in st["error"]
    _no_artifact(drama, "softsub_video")


def test_softsub_cancel(local_client, drama, isolated_db, fake_ffmpeg, cancelled_ffmpeg):
    _add_video(isolated_db, drama)
    local_client.post(f"/api/export/dramas/{drama}/softsub-video")
    assert wait_for_job(f"softsub_video_{drama}", timeout=6.0)["status"] == "cancelled"
    _no_artifact(drama, "softsub_video")


# ---- Parity E19: dubbed video ------------------------------------------------

def test_dubbed_replace_runs_and_writes_artifact(local_client, drama, isolated_db, fake_ffmpeg):
    _add_video(isolated_db, drama)
    _touch(isolated_db, drama, "dub_track.wav")
    r = local_client.post(f"/api/export/dramas/{drama}/dubbed-video")
    assert r.status_code == 200 and r.json() == {"job_id": f"dubbed_video_{drama}"}
    assert wait_for_job(f"dubbed_video_{drama}", timeout=6.0)["status"] == "done"
    assert artifact_service.get_artifact(drama, "dubbed_video")["name"] == f"dubbed_video_{drama}.mp4"
    cmd, kwargs = fake_ffmpeg.calls[0]
    assert "-filter_complex" not in cmd and "-shortest" in cmd and "shell" not in kwargs
    assert os.path.join(isolated_db.drama_dir(drama), "dub_track.wav") in cmd


def test_dubbed_mix_keeps_original_quietly(local_client, drama, isolated_db, fake_ffmpeg):
    _add_video(isolated_db, drama)
    _touch(isolated_db, drama, "dub_track.wav")
    local_client.post(f"/api/export/dramas/{drama}/dubbed-video", json={"keep_original": True})
    assert wait_for_job(f"dubbed_video_{drama}", timeout=6.0)["status"] == "done"
    cmd, _ = fake_ffmpeg.calls[0]
    assert "volume=-20.0dB" in cmd[cmd.index("-filter_complex") + 1]


def test_dubbed_guards(local_client, drama, isolated_db, monkeypatch, fake_ffmpeg):
    assert local_client.post("/api/export/dramas/999/dubbed-video").status_code == 404
    assert local_client.post(f"/api/export/dramas/{drama}/dubbed-video").status_code == 422
    _add_video(isolated_db, drama)
    r = local_client.post(f"/api/export/dramas/{drama}/dubbed-video")
    assert r.status_code == 422 and "dub" in error_of(r)["message"]
    _touch(isolated_db, drama, "dub_track.wav")
    assert local_client.post(f"/api/export/dramas/{drama}/dubbed-video",
                       json={"keep_original": 1}).status_code == 422
    monkeypatch.setattr(media_export_service.shutil, "which", lambda name: None)
    assert local_client.post(f"/api/export/dramas/{drama}/dubbed-video").status_code == 503
    assert not fake_ffmpeg.calls


def test_dubbed_failure_no_artifact_no_paths(local_client, drama, isolated_db, fake_ffmpeg):
    _add_video(isolated_db, drama)
    _touch(isolated_db, drama, "dub_track.wav")
    fake_ffmpeg.fail = True
    local_client.post(f"/api/export/dramas/{drama}/dubbed-video")
    st = wait_for_job(f"dubbed_video_{drama}", timeout=6.0)
    assert st["status"] == "error"
    assert "/secret" not in st["error"] and isolated_db.drama_dir(drama) not in st["error"]
    _no_artifact(drama, "dubbed_video")


# ---- "Export video": subtitles and dub in one MP4 or MKV ---------------------

def _export_video(client, did, **body):
    r = client.post(f"/api/export/dramas/{did}/export-video", json=body)
    assert r.status_code == 200, r.text
    assert r.json() == {"job_id": f"export_video_{did}"}
    return wait_for_job(f"export_video_{did}", timeout=6.0)


def _values(cmd, flag):
    return [cmd[i + 1] for i, arg in enumerate(cmd) if arg == flag]


@pytest.mark.parametrize("body,codec,text", [
    ({}, "mov_text", "subs0.srt"),
    ({"container": "mkv"}, "copy", "subs0.srt"),
    ({"container": "mkv", "subtitle_format": "ass"}, "copy", "subs0.ass"),
])
def test_export_video_adds_a_subtitle_track(local_client, drama, isolated_db, fake_ffmpeg, body, codec, text):
    _add_video(isolated_db, drama, "source.mkv")
    ext = body.get("container", "mp4")
    assert _export_video(local_client, drama, **body)["status"] == "done"
    cmd, kwargs = fake_ffmpeg.calls[0]
    assert cmd[:4] == ["ffmpeg", "-nostats", "-progress", "pipe:1"] and cmd[-1] == f"out.{ext}"
    assert _values(cmd, "-c:s") == [codec] and _values(cmd, "-c:v") == ["copy"]
    assert _values(cmd, "-metadata:s:s:0") == ["language=eng"]
    assert "Hello" in fake_ffmpeg.texts[text] and "你好" not in fake_ffmpeg.texts[text]
    assert "shell" not in kwargs and kwargs["timeout"] == media_export_service._VIDEO_TIMEOUT_S
    assert artifact_service.get_artifact(drama, "export_video")["name"] == f"export_video_{drama}.{ext}"
    r = local_client.get(f"/api/artifacts/dramas/{drama}/export_video")
    assert r.status_code == 200 and f'filename="D - subtitled (en).{ext}"' in r.headers["content-disposition"]


def test_export_video_adds_a_track_per_language(local_client, drama, isolated_db, fake_ffmpeg):
    isolated_db.update_drama(drama, source_language="ja")
    _add_video(isolated_db, drama)
    assert _export_video(local_client, drama, field="both")["status"] == "done"
    cmd, _ = fake_ffmpeg.calls[0]
    assert "Hello" in fake_ffmpeg.texts["subs0.srt"] and "你好" in fake_ffmpeg.texts["subs1.srt"]
    assert _values(cmd, "-metadata:s:s:0") == ["language=eng"]
    assert _values(cmd, "-metadata:s:s:1") == ["language=jpn"]
    r = local_client.get(f"/api/artifacts/dramas/{drama}/export_video")
    assert 'filename="D - subtitled (ja+en).mp4"' in r.headers["content-disposition"]


@pytest.mark.parametrize("container,written", [("mp4", "C:\\\u2060new"), ("mkv", "C:\\new")])
def test_a_backslash_in_a_line_is_kept_from_reading_as_a_line_break(
        local_client, drama, isolated_db, fake_ffmpeg, container, written):
    isolated_db.save_lines(drama, [Line(idx=0, start=0.0, end=2.0, zh="你好", en="It is in C:\\new")])
    _add_video(isolated_db, drama)
    assert _export_video(local_client, drama, container=container)["status"] == "done"
    assert f"It is in {written}\n" in fake_ffmpeg.texts["subs0.srt"]


@pytest.mark.parametrize("named,rate", [("1000/1", "60"), ("25/1", "25.0")])
def test_burning_in_a_browser_recording_gives_it_a_normal_frame_rate(
        local_client, drama, isolated_db, fake_ffmpeg, named, rate):
    fake_ffmpeg.probe["streams"][0]["r_frame_rate"] = named
    _add_video(isolated_db, drama, "source.webm")
    assert _export_video(local_client, drama, subtitles="burned")["status"] == "done"
    assert _values(fake_ffmpeg.calls[0][0], "-vf")[0].startswith(f"fps={rate},")


def test_export_video_burns_in_one_language_with_the_ass_style(local_client, drama, isolated_db, fake_ffmpeg):
    _add_video(isolated_db, drama, "source.webm")
    # The style's own language is ignored: the form has one language choice.
    assert _export_video(local_client, drama, subtitles="burned", field="zh",
                         ass={"field": "en", "style": {"size": 37}})["status"] == "done"
    cmd, _ = fake_ffmpeg.calls[0]
    assert ",subtitles=subs0.ass," in _values(cmd, "-vf")[0] and _values(cmd, "-c:v") == ["libx264"]
    assert "-c:s" not in cmd and cmd[-1] == "out.mp4"
    ass = fake_ffmpeg.texts["subs0.ass"]
    assert "你好" in ass and "Hello" not in ass and ",37," in ass


@pytest.mark.parametrize("body,sound,flags", [
    ({"dub": "add"}, ["0:a:0", "1:a:0"], [[], ["-default"]]),
    ({"dub": "add", "default_audio": "dub"}, ["1:a:0", "0:a:0"], [["default"], ["-default"]]),
    ({"dub": "replace"}, ["1:a:0"], [["default"], []]),
    ({"dub": "none", "default_audio": "dub"}, ["0:a:0"], [[], []]),
])
def test_export_video_puts_the_dub_where_asked(local_client, drama, isolated_db, fake_ffmpeg, body, sound, flags):
    _add_video(isolated_db, drama)
    _touch(isolated_db, drama, "dub_track.wav")
    assert _export_video(local_client, drama, **body)["status"] == "done"
    cmd, _ = fake_ffmpeg.calls[0]
    maps = [m for m in _values(cmd, "-map") if ":a:" in m]
    assert maps == sound
    assert (os.path.join(isolated_db.drama_dir(drama), "dub_track.wav") in cmd) is (body["dub"] != "none")
    assert [_values(cmd, f"-disposition:a:{i}") for i in range(2)] == flags


def test_export_video_carries_the_titles_chapters(local_client, drama, isolated_db, fake_ffmpeg):
    isolated_db.update_drama(drama, topic_chapters='[{"start": 0, "title": "Start"}, {"start": 2, "title": "End"}]')
    _add_video(isolated_db, drama)
    assert _export_video(local_client, drama)["status"] == "done"
    assert "title=End" in fake_ffmpeg.texts["chapters.ffmeta"]
    assert _values(fake_ffmpeg.calls[0][0], "-map_chapters") == ["2"]


def test_export_video_works_for_a_title_and_file_with_awkward_characters(
        local_client, drama, isolated_db, fake_ffmpeg):
    isolated_db.update_drama(drama, title_en="", title_zh="他说'走'[第1集] {100%}; $(x)")
    name = "第1集 [1080p] it's {100%}; $(x).mp4"
    _add_video(isolated_db, drama, name)
    assert _export_video(local_client, drama)["status"] == "done"
    cmd, _ = fake_ffmpeg.calls[0]
    assert isinstance(cmd, list) and os.path.join(isolated_db.drama_dir(drama), name) in cmd
    header = local_client.get(f"/api/artifacts/dramas/{drama}/export_video").headers["content-disposition"]
    assert "他说'走'[第1集] {100%}; $(x) - subtitled (en).mp4" in unquote(header)


@pytest.mark.parametrize("body,message", [
    ({"subtitles": "burned", "field": "both"},
     "Only one language can be burned in here. Pick one, or keep both as subtitle tracks."),
    ({"subtitle_format": "ass"}, "An MP4 can't hold ASS subtitles. Pick SRT, or export an MKV."),
    ({"dub": "add"}, "There is no dub track for this title."),
    ({"dub": "replace"}, "There is no dub track for this title."),
])
def test_export_video_refuses_choices_that_cannot_work(
        local_client, drama, isolated_db, fake_ffmpeg, body, message):
    _add_video(isolated_db, drama)
    r = local_client.post(f"/api/export/dramas/{drama}/export-video", json=body)
    assert r.status_code == 422 and error_of(r)["message"] == message
    assert not fake_ffmpeg.calls and background_jobs.get_status(f"export_video_{drama}") is None


@pytest.mark.parametrize("body", [
    {"container": "avi"}, {"container": "../../x"}, {"subtitles": "none"}, {"field": "bilingual"},
    {"subtitle_format": "vtt"}, {"dub": "mix"}, {"default_audio": "both"}, {"filename": "x.mp4"},
    {"subtitles": "burned", "ass": {"style": {"size": 999}}}, {"subtitles": "burned", "ass": {"preset": "Nope"}}])
def test_export_video_bad_body_422(local_client, drama, isolated_db, body, fake_ffmpeg):
    _add_video(isolated_db, drama)
    assert local_client.post(f"/api/export/dramas/{drama}/export-video", json=body).status_code == 422
    assert not fake_ffmpeg.calls


@pytest.mark.parametrize("codec", ["h264", "hevc", "av1", "vp9", "mpeg4"])
def test_export_video_copies_a_picture_an_mp4_can_hold(local_client, drama, isolated_db, fake_ffmpeg, codec):
    _add_video(isolated_db, drama)
    fake_ffmpeg.probe["streams"][0]["codec_name"] = codec
    assert _export_video(local_client, drama)["status"] == "done"
    assert _values(fake_ffmpeg.calls[0][0], "-c:v") == ["copy"]


def test_export_video_keeps_a_picture_an_mp4_cannot_hold_out_of_a_soft_mp4_only(
        local_client, drama, isolated_db, fake_ffmpeg):
    _add_video(isolated_db, drama, "source.webm")
    fake_ffmpeg.probe["streams"][0]["codec_name"] = "vp8"
    r = local_client.post(f"/api/export/dramas/{drama}/export-video", json={})
    assert r.status_code == 422
    assert error_of(r)["message"] == \
        "This video won't work in an MP4 as it is. Export an MKV, or burn the subtitles in."
    assert _export_video(local_client, drama, container="mkv")["status"] == "done"
    assert _export_video(local_client, drama, subtitles="burned")["status"] == "done"


def test_export_video_guards(local_client, drama, isolated_db, fake_ffmpeg, monkeypatch):
    url = f"/api/export/dramas/{drama}/export-video"
    assert local_client.post("/api/export/dramas/999/export-video").status_code == 404
    r = local_client.post(url)
    assert r.status_code == 422 and error_of(r)["message"] == "No source video uploaded for this title."
    _add_video(isolated_db, drama)
    fake_ffmpeg.probe["streams"] = fake_ffmpeg.probe["streams"][1:]
    r = local_client.post(url)
    assert r.status_code == 422 and error_of(r)["message"] == "The source file has no picture, only sound."

    def broken(reason):
        def run(path, **kw):
            raise media_inspect.ProbeError(f"ffprobe couldn't read this file: {path}", reason)
        return run
    monkeypatch.setattr(media_inspect, "run_ffprobe", broken("unreadable"))
    r = local_client.post(url)
    assert r.status_code == 422 and error_of(r)["message"] == "The source video could not be read."
    monkeypatch.setattr(media_inspect, "run_ffprobe", broken("missing"))
    r = local_client.post(url)
    assert r.status_code == 503 and "ffprobe" in error_of(r)["message"]
    monkeypatch.setattr(media_export_service.shutil, "which", lambda name: None)
    r = local_client.post(url)
    assert r.status_code == 503 and "ffmpeg" in error_of(r)["message"]
    assert not fake_ffmpeg.calls


@pytest.mark.parametrize("body", [{"field": "en"}, {"field": "both"}, {"subtitles": "burned"}])
def test_export_video_refuses_a_language_with_no_text(local_client, isolated_db, fake_ffmpeg, body):
    raw = isolated_db.create_drama(title_en="Raw")
    isolated_db.save_lines(raw, [Line(idx=0, start=0.0, end=2.0, zh="你好", en="")])
    _add_video(isolated_db, raw)
    r = local_client.post(f"/api/export/dramas/{raw}/export-video", json=body)
    assert r.status_code == 409 and "no translated lines" in error_of(r)["message"]
    assert not fake_ffmpeg.calls
    assert _export_video(local_client, raw, field="zh")["status"] == "done"


def test_a_second_export_video_is_refused_before_the_source_is_read(
        local_client, drama, isolated_db, monkeypatch):
    _add_video(isolated_db, drama)
    with job_table._lock:
        job_table._jobs[f"export_video_{drama}"] = {"status": "running"}
    monkeypatch.setattr(media_inspect, "run_ffprobe", lambda path, **kw: pytest.fail("the source was read"))
    r = local_client.post(f"/api/export/dramas/{drama}/export-video")
    assert r.status_code == 409 and "already running" in error_of(r)["message"]


def test_export_video_waits_for_a_running_dub_only_when_it_uses_one(local_client, drama, isolated_db):
    _add_video(isolated_db, drama)
    _touch(isolated_db, drama, "dub_track.wav")
    with job_table._lock:
        job_table._jobs[listen_service.narration_job_id(drama)] = {"status": "running"}
    r = local_client.post(f"/api/export/dramas/{drama}/export-video", json={"dub": "add"})
    assert r.status_code == 409 and "still being generated" in error_of(r)["message"]
    assert _export_video(local_client, drama)["status"] == "done"


@pytest.mark.parametrize("end,message", [
    ({"returncode": 1}, "ffmpeg failed to produce the export."),
    ({"timed_out": True, "returncode": -9}, "ffmpeg took too long and was stopped."),
])
def test_export_video_failure_leaves_no_file_and_names_no_path(
        local_client, drama, isolated_db, fake_ffmpeg, end, message):
    _add_video(isolated_db, drama)
    fake_ffmpeg.end.update(end)
    st = _export_video(local_client, drama)
    assert st["status"] == "error" and st["error"].endswith(message)
    served = local_client.get(f"/api/jobs/export_video_{drama}").text + local_client.get("/api/jobs").text
    assert isolated_db.drama_dir(drama) not in served and "source.mp4" not in served
    _no_artifact(drama, "export_video")


@pytest.fixture
def held_by_windows(monkeypatch):
    """Names of files another program has open, which Windows won't let anything replace or delete."""
    held = set()

    def refusing(real):
        def act(*paths, **kw):
            if os.path.basename(paths[-1]) in held:
                error = PermissionError(13, "Access is denied")
                error.winerror = 5
                raise error
            return real(*paths, **kw)
        return act
    monkeypatch.setattr(os, "replace", refusing(os.replace))
    monkeypatch.setattr(os, "remove", refusing(os.remove))
    monkeypatch.setattr(atomic_write, "_ON_WINDOWS", True)
    monkeypatch.setattr(atomic_write, "_REPLACE_DELAY", 0)
    return held


def test_an_export_finished_while_the_earlier_one_is_open_is_kept_and_offered(
        local_client, drama, isolated_db, fake_ffmpeg, held_by_windows, monkeypatch):
    _add_video(isolated_db, drama)
    assert _export_video(local_client, drama)["status"] == "done"
    first = f"export_video_{drama}.mp4"
    held_by_windows.add(first)
    os.utime(artifact_service.get_artifact(drama, "export_video")["path"], (1, 1))

    assert _export_video(local_client, drama, field="zh")["status"] == "done"
    assert artifact_service.get_artifact(drama, "export_video")["name"] == f"export_video_{drama}_2.mp4"
    r = local_client.get(f"/api/artifacts/dramas/{drama}/export_video")
    assert 'filename="D - subtitled (zh).mp4"' in r.headers["content-disposition"]

    held_by_windows.clear()
    assert _export_video(local_client, drama)["status"] == "done"
    folder = os.path.dirname(artifact_service.get_artifact(drama, "export_video")["path"])
    assert [name for name in os.listdir(folder) if not name.startswith(".")] == [first]


def test_export_video_takes_the_length_from_the_titles_sound_when_the_video_names_none(
        local_client, drama, isolated_db, fake_ffmpeg, monkeypatch):
    """A browser recording states no length, and the progress is a share of it."""
    _add_video(isolated_db, drama, "source.webm")
    _touch(isolated_db, drama, "audio.wav")
    isolated_db.update_drama(drama, audio_filename="audio.wav")
    silent = {"format": {}, "streams": fake_ffmpeg.probe["streams"]}
    monkeypatch.setattr(media_inspect, "run_ffprobe", lambda path, **kw: (
        {"format": {"duration": "8.0"}, "streams": []} if path.endswith("audio.wav") else silent))
    seen = []

    def half_way(cmd, timeout, **kwargs):
        yield {"line": "out_time_us=4000000\n"}
        seen.append(background_jobs.get_status(f"export_video_{drama}")["progress"])
        with open(os.path.join(kwargs["cwd"], cmd[-1]), "wb") as f:
            f.write(b"media")
        yield dict(fake_ffmpeg.end)
    monkeypatch.setattr(proc, "stream_tree", half_way)
    assert _export_video(local_client, drama)["status"] == "done"
    assert seen == [0.5]


def test_a_long_video_gets_the_time_its_burn_in_takes(local_client, drama, isolated_db, fake_ffmpeg):
    _add_video(isolated_db, drama)
    fake_ffmpeg.probe["format"]["duration"] = str(5 * 3600)
    assert _export_video(local_client, drama, subtitles="burned")["status"] == "done"
    assert fake_ffmpeg.calls[0][1]["timeout"] > 24 * 3600


def test_export_video_responses_hold_no_path(local_client, drama, isolated_db):
    _add_video(isolated_db, drama)
    assert _export_video(local_client, drama)["status"] == "done"
    for url in (f"/api/jobs/export_video_{drama}", f"/api/artifacts/dramas/{drama}/export_video/info"):
        r = local_client.get(url)
        assert r.status_code == 200 and isolated_db.LIBRARY_DIR not in r.text, url


def test_a_burned_in_export_takes_no_gpu_slot_and_gives_way_to_live(
        local_client, drama, isolated_db, fake_ffmpeg):
    _add_video(isolated_db, drama)
    release = threading.Event()
    assert job_launch.start_job("gpu_hold", release.wait, 10, gpu_touching=True)
    try:
        assert _export_video(local_client, drama, subtitles="burned")["status"] == "done"
        assert background_jobs.get_status("gpu_hold")["status"] == "running"
    finally:
        release.set()
        wait_for_job("gpu_hold")
    cmd, kwargs = fake_ffmpeg.calls[0]
    assert kwargs["low_priority"] is True
    assert not any(word in " ".join(cmd) for word in ("nvenc", "cuda", "hwaccel"))


@pytest.mark.skipif(os.name == "nt", reason="uses a shebang script as ffmpeg")
def test_export_video_follows_ffmpegs_progress_and_cancel_removes_the_partial_file(
        local_client, drama, isolated_db, monkeypatch, tmp_path):
    marker = tmp_path / "started"
    script = tmp_path / "bin" / "ffmpeg"
    script.parent.mkdir()
    script.write_text(f"#!{sys.executable}\n"
                      "import os, sys, time\n"
                      "open(sys.argv[-1], 'wb').write(b'half a video')\n"
                      f"open({str(marker)!r}, 'w').write(f'{{os.getpid()}} {{os.getcwd()}}')\n"
                      "print('out_time_us=1000000', flush=True)\n"
                      "time.sleep(60)\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(script.parent), os.environ["PATH"]]))
    monkeypatch.setattr(proc, "stream_tree", _REAL_STREAM_TREE)
    _add_video(isolated_db, drama)
    job_id = f"export_video_{drama}"
    assert local_client.post(f"/api/export/dramas/{drama}/export-video").status_code == 200
    deadline = time.monotonic() + 10
    # 1 of the source's 4 seconds.
    while background_jobs.get_status(job_id)["progress"] != 0.25:
        assert time.monotonic() < deadline, background_jobs.get_status(job_id)
        time.sleep(0.02)
    pid, folder = marker.read_text().split(" ", 1)
    assert "out.mp4" in os.listdir(folder)
    assert local_client.post(f"/api/jobs/{job_id}/cancel").status_code == 200
    assert wait_for_job(job_id)["status"] == "cancelled"
    assert not os.path.exists(folder)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid), 0)
    _no_artifact(drama, "export_video")


# ---- Parity E22: mark as exported --------------------------------------------

def test_mark_exported_sets_status_only(local_client, drama, isolated_db):
    isolated_db.update_drama(drama, status="translated", title_en="Keep")
    r = local_client.post(f"/api/export/dramas/{drama}/mark-exported")
    assert r.status_code == 200 and r.json() == {"drama_id": drama, "status": "exported"}
    d = isolated_db.get_drama(drama)
    assert d["status"] == "exported" and d["title_en"] == "Keep"
    assert [ln.en for ln in isolated_db.load_line_objects(drama)] == ["Hello", "Bye"]


SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}


@pytest.mark.parametrize("field", ["en", "bilingual"])
def test_full_subtitle_export_without_blanks_marks_exported(local_client, drama, isolated_db, field):
    isolated_db.update_drama(drama, status="translated")
    r = local_client.get(f"/api/export/dramas/{drama}/subtitle?field={field}", headers=SAME_ORIGIN)
    assert r.status_code == 200
    assert isolated_db.get_drama(drama)["status"] == "exported"


@pytest.mark.parametrize("status", ["aligned", "translated"])
def test_a_source_only_subtitle_export_leaves_the_status_alone(local_client, drama, isolated_db, status):
    """Downloading the Chinese to check it before translating must not mark
    the title finished: nothing moves it back out of Exported later."""
    isolated_db.update_drama(drama, status=status)
    r = local_client.get(f"/api/export/dramas/{drama}/subtitle?field=zh", headers=SAME_ORIGIN)
    assert r.status_code == 200
    assert local_client.post(f"/api/export/dramas/{drama}/ass", json={"field": "zh"},
                             headers=SAME_ORIGIN).status_code == 200
    assert isolated_db.get_drama(drama)["status"] == status


def test_ass_export_without_blanks_marks_exported(local_client, drama, isolated_db):
    isolated_db.update_drama(drama, status="translated")
    assert local_client.post(f"/api/export/dramas/{drama}/ass", json={"field": "en"}, headers=SAME_ORIGIN).status_code == 200
    assert isolated_db.get_drama(drama)["status"] == "exported"


def test_a_readers_export_leaves_the_status_alone(isolated_db):
    """Downloading needs only lines.read; marking Exported is an
    admin.library write, so a reader's full export changes nothing."""
    from fastapi.testclient import TestClient
    from api import auth as api_auth
    from api.api_config import ApiSettings
    from api.server import create_app
    from services import auth_service
    u = auth_service.add_user("reader@example.com")
    auth_service.grant_permission(u["id"], "lines.read")
    s = auth_service.create_session(u["id"])
    headers = {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}", **SAME_ORIGIN}
    did = isolated_db.create_drama(title_en="Shared", owner_user_id=u["id"], is_private=0,
                                   status="translated")
    isolated_db.save_lines(did, [Line(idx=0, start=0.0, end=2.0, zh="你好", en="Hello")])
    c = TestClient(create_app(ApiSettings(auth_mode="on", serve_frontend=False)),
                   base_url="https://baihe.example.com", raise_server_exceptions=False)
    assert c.get(f"/api/export/dramas/{did}/subtitle", headers=headers).status_code == 200
    assert isolated_db.get_drama(did)["status"] == "translated"


@pytest.mark.parametrize("fetch_site", [None, "cross-site", "same-site"])
def test_only_the_apps_own_page_marks_exported(local_client, drama, isolated_db, fetch_site):
    """The subtitle route is a GET, which skips the CSRF check: a cross-site
    <img> or link must not change the status (at the PC it is refused outright)."""
    isolated_db.update_drama(drama, status="translated")
    headers = {"Sec-Fetch-Site": fetch_site} if fetch_site else {}
    expected = 403 if fetch_site == "cross-site" else 200
    assert local_client.get(f"/api/export/dramas/{drama}/subtitle", headers=headers).status_code == expected
    assert isolated_db.get_drama(drama)["status"] == "translated"


@pytest.mark.parametrize("field", ["en", "bilingual"])
def test_subtitle_export_with_a_blank_line_keeps_status(local_client, drama, isolated_db, field):
    isolated_db.update_drama(drama, status="translated")
    isolated_db.save_lines(drama, [
        Line(idx=0, start=0.0, end=2.0, zh="你好", en="Hello"),
        Line(idx=1, start=2.0, end=4.0, zh="再见", en="  "),
    ])
    assert local_client.get(f"/api/export/dramas/{drama}/subtitle?field={field}", headers=SAME_ORIGIN).status_code == 200
    assert isolated_db.get_drama(drama)["status"] == "translated"


def test_blank_source_text_blocks_source_export_only(local_client, drama, isolated_db):
    isolated_db.update_drama(drama, status="translated")
    isolated_db.save_lines(drama, [
        Line(idx=0, start=0.0, end=2.0, zh="", en="Hello"),
        Line(idx=1, start=2.0, end=4.0, zh="再见", en="Bye"),
    ])
    local_client.get(f"/api/export/dramas/{drama}/subtitle?field=zh", headers=SAME_ORIGIN)
    assert isolated_db.get_drama(drama)["status"] == "translated"
    local_client.get(f"/api/export/dramas/{drama}/subtitle?field=en", headers=SAME_ORIGIN)
    assert isolated_db.get_drama(drama)["status"] == "exported"


def test_mark_exported_if_complete_is_a_no_op_when_already_exported(drama, isolated_db):
    isolated_db.update_drama(drama, status="exported")
    assert export_service.mark_exported_if_complete(drama, "en") is False
    assert isolated_db.get_drama(drama)["status"] == "exported"


def test_mark_exported_unknown_drama_404(local_client):
    assert local_client.post("/api/export/dramas/999/mark-exported").status_code == 404


# ---- L2: a failed write or move stores fixed text, never a path --------------

@pytest.mark.parametrize("path,job", [("softsub-video", "softsub_video_"),
                                      ("dubbed-video", "dubbed_video_"),
                                      ("burned-video", "burned_video_"),
                                      ("export-video", "export_video_"),
                                      ("audiobook", "audiobook_")])
def test_video_write_failure_stores_no_paths(local_client, drama, isolated_db, monkeypatch, path, job):
    _add_video(isolated_db, drama)
    _touch(isolated_db, drama, "dub_track.wav")
    _touch(isolated_db, drama, "narration_track.wav")
    ddir = isolated_db.drama_dir(drama)

    def broken_replace(src, dst):
        raise PermissionError(13, "Permission denied", dst)
    monkeypatch.setattr(storage.os, "replace", broken_replace)
    assert local_client.post(f"/api/export/dramas/{drama}/{path}").status_code == 200
    st = wait_for_job(f"{job}{drama}", timeout=6.0)
    assert st["status"] == "error" and "Could not write the export file." in st["error"]
    assert ddir not in st["error"] and "Permission denied" not in st["error"]
    listed = local_client.get("/api/jobs").text
    assert ddir not in listed and "Permission denied" not in listed


def test_softsub_srt_write_failure_stores_no_paths(local_client, drama, isolated_db, monkeypatch):
    _add_video(isolated_db, drama)
    real_open = open

    def broken_open(file, mode="r", *a, **kw):
        if str(file).endswith("subs.srt"):
            raise OSError(28, "No space left on device", str(file))
        return real_open(file, mode, *a, **kw)
    monkeypatch.setattr("builtins.open", broken_open)
    local_client.post(f"/api/export/dramas/{drama}/softsub-video")
    st = wait_for_job(f"softsub_video_{drama}", timeout=6.0)
    monkeypatch.setattr("builtins.open", real_open)
    assert st["status"] == "error" and "No space" not in st["error"]
    assert "subs.srt" not in st["error"] and "tmp" not in st["error"]


# ---- L3: one video job at a time (atomically), each with its own download ---

def test_each_video_job_has_its_own_download(local_client, drama, isolated_db):
    _add_video(isolated_db, drama)
    _touch(isolated_db, drama, "dub_track.wav")
    for path, job in (("burned-video", "burned_video_"), ("softsub-video", "softsub_video_"),
                      ("dubbed-video", "dubbed_video_")):
        assert local_client.post(f"/api/export/dramas/{drama}/{path}").status_code == 200
        assert wait_for_job(f"{job}{drama}", timeout=6.0)["status"] == "done"
    assert local_client.get(f"/api/artifacts/dramas/{drama}/video/info").json()["name"] == \
        f"burned_video_{drama}.mp4"
    assert local_client.get(f"/api/artifacts/dramas/{drama}/softsub_video/info").json()["name"] == \
        f"softsub_video_{drama}.mp4"
    assert local_client.get(f"/api/artifacts/dramas/{drama}/dubbed_video/info").json()["name"] == \
        f"dubbed_video_{drama}.mp4"
    assert local_client.get(f"/api/artifacts/dramas/{drama}/softsub_video").status_code == 200


def test_concurrent_video_starts_only_one_wins(local_client, drama, isolated_db, monkeypatch):
    import threading as _t
    _add_video(isolated_db, drama)
    _touch(isolated_db, drama, "dub_track.wav")
    release = _t.Event()
    real_status = background_jobs.get_status
    in_check = _t.Barrier(2, timeout=2)

    def slow_status(job_id):
        # Both requests reach the check before either starts its job; without the
        # lock both would pass. With it the second waits (Barrier times out).
        try:
            in_check.wait()
        except _t.BrokenBarrierError:
            pass
        return real_status(job_id)
    monkeypatch.setattr(background_jobs, "get_status", slow_status)

    def hold(job_id, cmd, cwd=None, **kw):
        release.wait(5)
        with open(os.path.join(cwd, cmd[-1]), "wb") as f:
            f.write(b"media")
    monkeypatch.setattr(background_jobs, "run_cancellable", hold)
    codes = []
    threads = [_t.Thread(target=lambda p=p: codes.append(
        local_client.post(f"/api/export/dramas/{drama}/{p}").status_code))
        for p in ("softsub-video", "dubbed-video")]
    for th in threads:
        th.start()
    for th in threads:
        th.join(10)
    release.set()
    monkeypatch.setattr(background_jobs, "get_status", real_status)
    assert sorted(codes) == [200, 409], codes
    for job in ("softsub_video_", "dubbed_video_"):
        st = background_jobs.get_status(f"{job}{drama}")
        if st:
            wait_for_job(f"{job}{drama}", timeout=6.0)


# ---- L4: the dubbed video waits for the title's narration job ----------------------

@pytest.mark.parametrize("status", ["running", "queued"])
def test_dubbed_refused_while_narration_job_runs(local_client, drama, isolated_db, fake_ffmpeg, status):
    _add_video(isolated_db, drama)
    _touch(isolated_db, drama, "dub_track.wav")
    with job_table._lock:
        job_table._jobs[listen_service.narration_job_id(drama)] = {"status": status}
    r = local_client.post(f"/api/export/dramas/{drama}/dubbed-video")
    assert r.status_code == 409 and "dub" in error_of(r)["message"]
    assert background_jobs.get_status(f"dubbed_video_{drama}") is None
    with job_table._lock:
        job_table._jobs[listen_service.narration_job_id(drama)] = {"status": "done"}
    assert local_client.post(f"/api/export/dramas/{drama}/dubbed-video").status_code == 200
    assert wait_for_job(f"dubbed_video_{drama}", timeout=6.0)["status"] == "done"


# ---- hardening: ffmpeg may only open local files -----------------------------

@pytest.mark.parametrize("path,body", [("burned-video", None), ("softsub-video", None),
                                       ("softsub-video", {"subtitle_format": "ass"}),
                                       ("dubbed-video", None),
                                       ("dubbed-video", {"keep_original": True}),
                                       ("export-video", {"dub": "add"})])
def test_video_ffmpeg_inputs_are_file_only(local_client, drama, isolated_db, fake_ffmpeg, path, body):
    _add_video(isolated_db, drama)
    _touch(isolated_db, drama, "dub_track.wav")
    assert local_client.post(f"/api/export/dramas/{drama}/{path}", json=body).status_code == 200
    assert wait_for_job(f"{path.replace('-', '_')}_{drama}", timeout=6.0)["status"] == "done"
    cmd, _ = fake_ffmpeg.calls[0]
    inputs = [i for i, a in enumerate(cmd) if a == "-i"]
    assert inputs
    assert cmd[inputs[0] - 4:inputs[0]] == video_export.local_input(), cmd
    for i in inputs:
        assert cmd[i - 4:i - 1] == ["-protocol_whitelist", "file", "-format_whitelist"], cmd


def test_dubbed_video_without_a_dub_says_so_plainly(local_client, isolated_db, drama):
    _add_video(isolated_db, drama)
    r = local_client.post(f"/api/export/dramas/{drama}/dubbed-video")
    assert r.status_code == 422
    assert error_of(r)["message"] == "There is no dub track for this title."


def test_title_dubbed_before_the_stage_was_removed_still_exports_and_plays(
        local_client, drama, isolated_db, fake_ffmpeg):
    from services import reader_service
    _add_video(isolated_db, drama)
    _touch(isolated_db, drama, "dub_track.wav")   # all an old title has: no narration_track.wav
    assert not os.path.exists(os.path.join(isolated_db.drama_dir(drama), "narration_track.wav"))
    assert reader_service.get_media_availability(drama)["narration"] is True
    assert reader_service._media_paths(drama, isolated_db.get_drama(drama))["narration"][1].endswith("dub_track.wav")
    assert local_client.post(f"/api/export/dramas/{drama}/dubbed-video").status_code == 200
    assert wait_for_job(f"dubbed_video_{drama}", timeout=6.0)["status"] == "done"


def test_export_is_moved_with_an_atomic_replace(local_client, drama, isolated_db, fake_ffmpeg,
                                                monkeypatch):
    _touch(isolated_db, drama, "narration_track.wav")
    replaced = []
    real_replace = storage.os.replace

    def spy(src, dst):
        replaced.append(dst)
        return real_replace(src, dst)
    monkeypatch.setattr(storage.os, "replace", spy)
    assert local_client.post(f"/api/export/dramas/{drama}/audiobook").status_code == 200
    assert wait_for_job(f"audiobook_{drama}", timeout=6.0)["status"] == "done"
    assert any(d.endswith(f"audiobook_{drama}.m4b") for d in replaced)


def test_audiobook_timeout_error_names_no_command_or_paths(local_client, drama, isolated_db,
                                                            monkeypatch):
    # TimeoutExpired's own text is the whole ffmpeg command line, absolute paths included.
    def hung(job_id, cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    monkeypatch.setattr(background_jobs, "run_cancellable", hung)
    _touch(isolated_db, drama, "narration_track.wav")
    local_client.post(f"/api/export/dramas/{drama}/audiobook")
    st = wait_for_job(f"audiobook_{drama}", timeout=6.0)
    assert st["status"] == "error"
    assert st["error"].endswith("ffmpeg took too long and was stopped.")
    assert "narration_track" not in st["error"] and isolated_db.drama_dir(drama) not in st["error"]
    _no_artifact(drama, "audio")
