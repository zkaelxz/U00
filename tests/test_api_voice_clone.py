"""
Voice-clone setup (parity blocker #7; inventory C01, C03, C05, C09, C13):
/api/characters/... routes in api/routers/voice_clone_routes.py over
services/voice_clone_service.py, plus the Dub config clone warning.
TestClient against an isolated library; ffprobe/ffmpeg are faked (no
binaries, no models, no network).
"""

import json
import os
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import background_jobs
from jobs import job_launch, job_table
import db
import media_inspect
import video_export
from api import auth as api_auth
from api.api_config import ApiSettings
from api.server import create_app
from core import Line
from services import auth_service
from services import voice_clone_service as vcs
from tests.api_helpers import error_of
from tests.job_helpers import wait_for_job

BASE = "/api/characters/dramas"
REMOTE = "https://baihe.example.com"
LOCAL_HDR = {"X-Baihe-Local": "1"}


@pytest.fixture
def tools(monkeypatch):
    """ffprobe/ffmpeg on PATH; ffprobe reports `probe["duration"]` seconds
    of audio; ffmpeg 'cuts' by writing a small file to its output path."""
    probe = {"duration": 5.0, "streams": [{"codec_type": "audio"}], "calls": [], "cuts": []}
    monkeypatch.setattr(vcs.shutil, "which", lambda name: f"/usr/bin/{name}")

    def fake_probe(path, timeout=30):
        probe["calls"].append(timeout)
        return {"format": {"duration": str(probe["duration"])}, "streams": probe["streams"]}

    def fake_run(job_id, cmd, cwd=None, timeout=None, **kw):
        assert timeout, "every ffmpeg run needs a timeout"
        probe["cuts"].append(cmd)
        with open(cmd[-1], "wb") as f:
            f.write(b"RIFFcut")

    monkeypatch.setattr(media_inspect, "run_ffprobe", fake_probe)
    monkeypatch.setattr(background_jobs, "run_cancellable", fake_run)
    return probe


def _drama(speakers=("A", "B"), durations=None, audio=True, **fields):
    did = db.create_drama(title_en="Drama", **fields)
    durations = durations or [5.0] * len(speakers)
    t = 0.0
    lines = []
    for i, (s, d) in enumerate(zip(speakers, durations)):
        lines.append(Line(idx=i, start=t, end=t + d, zh=f"台词{i}", speaker=s))
        t += d + 1
    db.save_lines(did, lines)
    if audio:
        with open(os.path.join(db.drama_dir(did), "audio.wav"), "wb") as f:
            f.write(b"RIFFaudio")
        db.update_drama(did, audio_filename="audio.wav")
    return did


def _upload(client, did, label="A", name="clip.wav", data=b"RIFFclip", **form):
    return client.post(f"{BASE}/{did}/reference-clip", headers=LOCAL_HDR,
                       files={"file": (name, data, "audio/wav")},
                       data={"speaker_label": label, **form})


def _char(did, label):
    return next(c for c in db.list_characters(did) if c["speaker_label"] == label)


def _no_leak(text, did):
    assert db.DRAMAS_DIR not in text and "voice_refs" not in text
    assert "clone_ref_" not in text and "clone_pick_" not in text
    assert ".wav" not in text.replace("candidate_", "")


# ---- C09 upload / remove ---------------------------------------------------------

class TestUpload:
    def test_upload_sets_clip_and_transcript(self, client, isolated_db, tools):
        did = _drama()
        r = _upload(client, did, ref_text=" 你好 ")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["has_ref_audio"] is True and body["ref_text_present"] is True
        _no_leak(r.text, did)
        row = _char(did, "A")
        assert row["ref_text"] == "你好"
        assert row["ref_audio_filename"].startswith("voice_refs/clone_ref_")
        assert os.path.isfile(os.path.join(db.drama_dir(did), row["ref_audio_filename"]))
        assert tools["calls"] == [vcs.FFPROBE_TIMEOUT_SECONDS]

    def test_replace_deletes_old_owned_clip(self, client, isolated_db, tools):
        did = _drama()
        _upload(client, did)
        first = _char(did, "A")["ref_audio_filename"]
        assert _upload(client, did, name="b.mp3").status_code == 200
        second = _char(did, "A")["ref_audio_filename"]
        assert second != first and second.endswith(".mp3")
        assert not os.path.exists(os.path.join(db.drama_dir(did), first))

    def test_replace_keeps_a_clip_not_written_here(self, client, isolated_db, tools):
        did = _drama()
        legacy = os.path.join(db.drama_dir(did), "clone_ref_A.wav")
        open(legacy, "wb").write(b"RIFF")
        db.upsert_character(did, "A", ref_audio_filename="clone_ref_A.wav")
        assert _upload(client, did).status_code == 200
        assert os.path.exists(legacy)

    @pytest.mark.parametrize("name", ["x.exe", "clip", "../../x.wav\x00.txt", "a.mp4"])
    def test_bad_type_422(self, client, isolated_db, tools, name):
        did = _drama()
        r = _upload(client, did, name=name)
        assert r.status_code == 422
        assert _char_missing_or_no_clip(did, "A")

    def test_empty_and_too_large_422(self, client, isolated_db, tools, monkeypatch):
        did = _drama()
        assert _upload(client, did, data=b"").status_code == 422
        monkeypatch.setattr(vcs, "MAX_CLIP_BYTES", 10)
        r = _upload(client, did, data=b"x" * 11)
        assert r.status_code == 422 and "too large" in error_of(r)["message"]
        refs = os.path.join(db.drama_dir(did), "voice_refs")
        assert [f for f in os.listdir(refs)] == []   # temp file removed

    @pytest.mark.parametrize("duration", [0.2, 45.0])
    def test_duration_cap_422(self, client, isolated_db, tools, duration):
        did = _drama()
        tools["duration"] = duration
        r = _upload(client, did)
        assert r.status_code == 422 and "seconds" in error_of(r)["message"]
        assert _char_missing_or_no_clip(did, "A")

    def test_not_audio_or_video_422_without_path(self, client, isolated_db, tools, monkeypatch):
        did = _drama()
        tools["streams"] = [{"codec_type": "video"}, {"codec_type": "audio"}]
        assert _upload(client, did).status_code == 422

        def boom(path, timeout=30):
            raise media_inspect.ProbeError(f"ffprobe couldn't read this file: {path}")
        monkeypatch.setattr(media_inspect, "run_ffprobe", boom)
        r = _upload(client, did)
        assert r.status_code == 422
        _no_leak(r.text, did)

    def test_no_ffprobe_503(self, client, isolated_db, tools, monkeypatch):
        did = _drama()
        monkeypatch.setattr(vcs.shutil, "which", lambda name: None)
        assert _upload(client, did).status_code == 503

    def test_unknown_drama_or_speaker_404(self, client, isolated_db, tools):
        did = _drama()
        assert _upload(client, 999).status_code == 404
        assert _upload(client, did, label="Nobody").status_code == 404

    def test_remove_needs_confirm_and_deletes_owned_file(self, client, isolated_db, tools):
        did = _drama()
        _upload(client, did)
        rel = _char(did, "A")["ref_audio_filename"]
        url = f"{BASE}/{did}/reference-clip/remove"
        assert client.post(url, json={"speaker_label": "A"}).status_code == 422
        r = client.post(url, json={"speaker_label": "A", "confirm": True})
        assert r.status_code == 200 and r.json()["has_ref_audio"] is False
        assert not os.path.exists(os.path.join(db.drama_dir(did), rel))
        assert client.post(url, json={"speaker_label": "Z", "confirm": True}).status_code == 404

    def test_shared_clip_not_deleted(self, client, isolated_db, tools):
        did = _drama()
        _upload(client, did)
        rel = _char(did, "A")["ref_audio_filename"]
        db.upsert_character(did, "B", ref_audio_filename=rel)
        client.post(f"{BASE}/{did}/reference-clip/remove", json={"speaker_label": "A", "confirm": True})
        assert os.path.exists(os.path.join(db.drama_dir(did), rel))


class TestClipInUseByJob:
    """Upload (replace) and remove delete a clip, so both refuse while a
    job that reads clips by absolute path is running or queued."""

    @pytest.mark.parametrize("prefix", ["dub_", "narration_", "audiobook_"])
    @pytest.mark.parametrize("status", ["running", "queued"])
    def test_upload_and_remove_409_while_clip_job_active(self, client, isolated_db, tools,
                                                        prefix, status):
        did = _drama()
        _upload(client, did)
        rel = _char(did, "A")["ref_audio_filename"]
        job_table._jobs[f"{prefix}{did}"] = {"status": status}
        r = _upload(client, did, name="new.wav")
        assert r.status_code == 409, r.text
        assert "job is running" in error_of(r)["message"]
        _no_leak(r.text, did)
        r = client.post(f"{BASE}/{did}/reference-clip/remove",
                        json={"speaker_label": "A", "confirm": True})
        assert r.status_code == 409, r.text
        assert _char(did, "A")["ref_audio_filename"] == rel
        assert os.path.isfile(os.path.join(db.drama_dir(did), rel))
        # nothing half-written: only the original clip is in voice_refs/
        assert os.listdir(os.path.join(db.drama_dir(did), "voice_refs")) == [rel.split("/")[1]]

    def test_409_from_another_process_job_record(self, client, isolated_db, tools):
        did = _drama()
        _upload(client, did)
        db.save_job_record(f"dub_{did}", "running")
        assert _upload(client, did, name="new.wav").status_code == 409
        assert client.post(f"{BASE}/{did}/reference-clip/remove",
                           json={"speaker_label": "A", "confirm": True}).status_code == 409
        db.save_job_record(f"dub_{did}", "done")
        assert _upload(client, did, name="new.wav").status_code == 200

    def test_a_stale_job_record_does_not_block(self, isolated_db, monkeypatch):
        """A dub row nobody has heartbeated for STALE_JOB_SECONDS was left by a
        dead process: it no longer counts, while one inside the window does."""
        did = _drama()
        db.save_job_record(f"narration_{did}", "running")
        real = time.time()
        monkeypatch.setattr(time, "time",
                            lambda: real + job_table.STALE_JOB_SECONDS - 60)
        assert vcs._clip_reading_job_active(did) is True
        monkeypatch.setattr(time, "time",
                            lambda: real + job_table.STALE_JOB_SECONDS + 60)
        assert vcs._clip_reading_job_active(did) is False

    def test_other_drama_or_unrelated_job_does_not_block(self, client, isolated_db, tools):
        did = _drama()
        other = _drama()
        job_table._jobs[f"dub_{other}"] = {"status": "running"}
        job_table._jobs[f"voiceref_{did}"] = {"status": "running"}
        job_table._jobs[f"translate_{did}"] = {"status": "running"}
        assert _upload(client, did).status_code == 200
        assert client.post(f"{BASE}/{did}/reference-clip/remove",
                           json={"speaker_label": "A", "confirm": True}).status_code == 200


def _char_missing_or_no_clip(did, label):
    rows = [c for c in db.list_characters(did) if c["speaker_label"] == label]
    return not rows or not rows[0].get("ref_audio_filename")


# ---- C01 extract candidates --------------------------------------------------------

class TestExtract:
    def _run(self, client, did, label="A", **body):
        r = client.post(f"{BASE}/{did}/reference-clips/extract", json={"speaker_label": label, **body})
        assert r.status_code == 200, r.text
        return wait_for_job(r.json()["job_id"], timeout=120)

    def test_extract_from_lines_list_preview_choose(self, client, isolated_db, tools):
        did = _drama(speakers=("A", "A", "A", "B"), durations=[6.0, 2.0, 10.0, 5.0])
        job = self._run(client, did)
        assert job["status"] == "done", job
        assert job["result"] == {"candidate_count": 2}
        assert len(tools["cuts"]) == 2
        for cmd in tools["cuts"]:   # the title's audio is read only as local media
            i = cmd.index("-i")
            assert cmd[i - 4:i] == video_export.local_input(), cmd
        r = client.get(f"{BASE}/{did}/reference-clips/candidates")
        assert r.status_code == 200
        _no_leak(r.text, did)
        sp = r.json()["speakers"]
        assert [s["speaker_label"] for s in sp] == ["A"]
        cands = sp[0]["candidates"]
        assert [c["duration"] for c in cands] == [6.0, 10.0]   # closest to 6 s first
        assert cands[0]["ref_text"] == "台词0"
        audio = client.get(f"{BASE}/{did}/reference-clips/candidates/{cands[0]['id']}/audio")
        assert audio.status_code == 200 and audio.content == b"RIFFcut"
        assert audio.headers["x-content-type-options"] == "nosniff"
        assert "voice_refs" not in audio.headers.get("content-disposition", "")
        chosen = client.post(f"{BASE}/{did}/reference-clips/candidates/{cands[0]['id']}/choose",
                             headers=LOCAL_HDR)
        assert chosen.status_code == 200, chosen.text
        assert chosen.json()["has_ref_audio"] and chosen.json()["ref_text_present"]
        row = _char(did, "A")
        assert row["ref_text"] == "台词0"
        assert row["ref_audio_filename"] == f"voice_refs/clone_pick_{cands[0]['id']}.wav"
        # B untouched: characters are matched by label, never by position.
        assert _char_missing_or_no_clip(did, "B")

    def test_uses_diarization_turns_when_present(self, client, isolated_db, tools):
        did = _drama(speakers=("A",), durations=[1.0])
        from diarization import diarize
        diarize.save_turns(db.drama_dir(did), [{"speaker": "A", "start": 0.0, "end": 7.0},
                                                {"speaker": "B", "start": 8.0, "end": 14.0}])
        job = self._run(client, did)
        assert job["result"] == {"candidate_count": 1}
        cmd = tools["cuts"][0]
        assert cmd[cmd.index("-t") + 1] == "7.000"

    def test_nothing_usable_reports_skip_reason(self, client, isolated_db, tools):
        did = _drama(speakers=("A", "A"), durations=[1.0, 2.0])
        job = self._run(client, did)
        assert job["status"] == "done" and job["result"] == {"candidate_count": 0}
        sp = client.get(f"{BASE}/{did}/reference-clips/candidates").json()["speakers"][0]
        assert sp["candidates"] == [] and sp["skip_reason"] == "too_short"
        assert sp["closest_duration"] == 2.0

    def test_rerun_replaces_old_candidates(self, client, isolated_db, tools):
        did = _drama(speakers=("A",), durations=[6.0])
        self._run(client, did)
        old = client.get(f"{BASE}/{did}/reference-clips/candidates").json()["speakers"][0]["candidates"]
        self._run(client, did)
        new = client.get(f"{BASE}/{did}/reference-clips/candidates").json()["speakers"][0]["candidates"]
        assert old[0]["id"] != new[0]["id"]
        assert client.get(f"{BASE}/{did}/reference-clips/candidates/{old[0]['id']}/audio").status_code == 404

    def test_cancel_leaves_no_files(self, client, isolated_db, tools, monkeypatch):
        did = _drama(speakers=("A", "A"), durations=[6.0, 7.0])
        monkeypatch.setattr(background_jobs, "is_cancel_requested", lambda jid: True)
        job = self._run(client, did)
        assert job["status"] == "cancelled"
        cdir = os.path.join(db.drama_dir(did), "voice_refs", "candidates")
        assert not [f for f in os.listdir(cdir) if f.endswith(".wav")]

    def test_cancel_during_a_cut_removes_the_partial_clip(self, client, isolated_db, tools,
                                                          monkeypatch):
        did = _drama(speakers=("A", "A"), durations=[6.0, 7.0])
        calls = []

        def cut_then_cancel(job_id, cmd, cwd=None, timeout=None, **kw):
            with open(cmd[-1], "wb") as f:
                f.write(b"partial")
            calls.append(cmd)
            if len(calls) == 2:
                raise background_jobs.JobCancelled(job_id)
        monkeypatch.setattr(background_jobs, "run_cancellable", cut_then_cancel)
        job = self._run(client, did)
        assert job["status"] == "cancelled"
        cdir = os.path.join(db.drama_dir(did), "voice_refs", "candidates")
        assert not [f for f in os.listdir(cdir) if f.endswith(".wav")]

    def test_ffmpeg_failure_is_generic_job_error(self, client, isolated_db, tools, monkeypatch):
        import subprocess
        did = _drama(speakers=("A",), durations=[6.0])

        def fail(job_id, cmd, cwd=None, timeout=None, **kw):
            raise subprocess.CalledProcessError(1, cmd, stderr=b"/secret/path/audio.wav: bad")
        monkeypatch.setattr(background_jobs, "run_cancellable", fail)
        job = self._run(client, did)
        assert job["status"] == "error" and "/secret" not in job["error"]

    def test_errors(self, client, isolated_db, tools, monkeypatch):
        did = _drama()
        url = f"{BASE}/{did}/reference-clips/extract"
        assert client.post(f"{BASE}/999/reference-clips/extract", json={"speaker_label": "A"}).status_code == 404
        assert client.post(url, json={"speaker_label": "Z"}).status_code == 404
        assert client.post(url, json={"speaker_label": "A", "max_candidates": 9}).status_code == 422
        assert client.post(url, json={"speaker_label": "A", "extra": 1}).status_code == 422
        noaudio = _drama(audio=False)
        assert client.post(f"{BASE}/{noaudio}/reference-clips/extract",
                           json={"speaker_label": "A"}).status_code == 422
        monkeypatch.setattr(job_launch, "start_job", lambda *a, **k: False)
        assert client.post(url, json={"speaker_label": "A"}).status_code == 409
        monkeypatch.setattr(vcs.shutil, "which", lambda name: None)
        assert client.post(url, json={"speaker_label": "A"}).status_code == 503

    def _clips(self, client, did):
        sp = client.get(f"{BASE}/{did}/reference-clips/candidates").json()["speakers"]
        return {s["speaker_label"]: [c["duration"] for c in s["candidates"]] for s in sp}

    def test_clips_follow_their_lines_through_a_swap_and_its_undo(self, client, isolated_db, tools):
        # A clip is that speaker's voice only while the line it was cut from
        # is theirs: a swap that trades the lines must trade the clips too.
        did = _drama(speakers=("A", "B"), durations=[6.0, 7.0])
        self._run(client, did, "A")
        self._run(client, did, "B")
        assert self._clips(client, did) == {"A": [6.0], "B": [7.0]}
        r = client.post(f"{BASE}/{did}/swap-speakers", json={"first": "A", "second": "B"})
        assert r.status_code == 200, r.text
        assert self._clips(client, did) == {"A": [7.0], "B": [6.0]}
        # Choosing A's clip now gives A the voice of the line A has now.
        a_clip = next(s for s in client.get(f"{BASE}/{did}/reference-clips/candidates").json()["speakers"]
                      if s["speaker_label"] == "A")["candidates"][0]
        chosen = client.post(f"{BASE}/{did}/reference-clips/candidates/{a_clip['id']}/choose", headers=LOCAL_HDR)
        assert chosen.status_code == 200 and chosen.json()["speaker_label"] == "A"
        assert _char(did, "A")["ref_text"] == "台词1"
        assert _char_missing_or_no_clip(did, "B")
        undo = client.post(f"{BASE}/{did}/speaker-change/undo", json={"undo": r.json()["undo"]})
        assert undo.status_code == 200, undo.text
        assert self._clips(client, did) == {"A": [6.0], "B": [7.0]}

    def test_finding_clips_after_a_swap_replaces_only_that_speakers_clips(self, client, isolated_db, tools):
        did = _drama(speakers=("A", "B"), durations=[6.0, 7.0])
        self._run(client, did, "A")
        self._run(client, did, "B")
        client.post(f"{BASE}/{did}/swap-speakers", json={"first": "A", "second": "B"})
        before = client.get(f"{BASE}/{did}/reference-clips/candidates").json()["speakers"]
        b_id = next(s for s in before if s["speaker_label"] == "B")["candidates"][0]["id"]
        self._run(client, did, "A")
        after = client.get(f"{BASE}/{did}/reference-clips/candidates").json()["speakers"]
        assert {s["speaker_label"]: [c["id"] for c in s["candidates"]] for s in after}["B"] == [b_id]
        assert self._clips(client, did) == {"A": [7.0], "B": [6.0]}
        assert client.get(f"{BASE}/{did}/reference-clips/candidates/{b_id}/audio").status_code == 200

    def _turns(self, did):
        # Turns start a little after their line, so no line start falls in a turn:
        # the clips match no line and are placed by overlap alone.
        from diarization import diarize
        diarize.save_turns(db.drama_dir(did), [{"speaker": "A", "start": 0.5, "end": 6.0},
                                                {"speaker": "B", "start": 7.5, "end": 14.0}])

    def test_a_clip_with_no_matched_line_follows_the_line_it_overlaps(self, client, isolated_db, tools):
        did = _drama(speakers=("A", "B"), durations=[6.0, 7.0])
        self._turns(did)
        self._run(client, did, "A")
        assert self._clips(client, did) == {"A": [5.5]}
        assert client.post(f"{BASE}/{did}/swap-speakers", json={"first": "A", "second": "B"}).status_code == 200
        # A keeps its (now empty) entry from the search it ran.
        assert self._clips(client, did) == {"A": [], "B": [5.5]}

    def test_finding_clips_after_a_swap_cuts_the_turns_of_the_lines_the_speaker_has_now(
            self, client, isolated_db, tools):
        # The stored turns keep their old labels; the lines say whose voice is whose.
        did = _drama(speakers=("A", "B"), durations=[6.0, 7.0])
        self._turns(did)
        assert client.post(f"{BASE}/{did}/swap-speakers", json={"first": "A", "second": "B"}).status_code == 200
        self._run(client, did, "A")
        cmd = tools["cuts"][-1]
        assert cmd[cmd.index("-ss") + 1] == "7.500"
        assert self._clips(client, did) == {"A": [6.5]}

    def test_clips_follow_a_rename(self, client, isolated_db, tools):
        did = _drama(speakers=("A", "B"), durations=[6.0, 7.0])
        self._run(client, did, "A")
        r = client.post(f"{BASE}/{did}/rename-speaker", json={"speaker_label": "A", "new_name": "Wei Ying"})
        assert r.status_code == 200, r.text
        assert self._clips(client, did) == {"Wei Ying": [6.0]}

    def test_bad_candidate_ids_404_or_422(self, client, isolated_db):
        did = _drama()
        good_shape = "a" * 32
        assert client.get(f"{BASE}/{did}/reference-clips/candidates/{good_shape}/audio").status_code == 404
        assert client.post(f"{BASE}/{did}/reference-clips/candidates/{good_shape}/choose",
                           headers=LOCAL_HDR).status_code == 404
        assert client.get(f"{BASE}/{did}/reference-clips/candidates/..%2F..%2Fx/audio").status_code in (404, 422)
        assert client.get(f"{BASE}/999/reference-clips/candidates").status_code == 404

    def test_manifest_tampering_cannot_escape(self, client, isolated_db, tools):
        did = _drama()
        cdir = os.path.join(db.drama_dir(did), "voice_refs", "candidates")
        os.makedirs(cdir)
        with open(os.path.join(cdir, "manifest.json"), "w") as f:
            json.dump({"A": {"candidates": [{"id": "../../../etc/passwd", "start": 0, "end": 5}]}}, f)
        body = client.get(f"{BASE}/{did}/reference-clips/candidates").json()
        assert body["speakers"][0]["candidates"] == []


# ---- C13 voice bank, C03 series link, C05 voice actor --------------------------

class TestBankLinkActor:
    def test_save_to_bank_then_apply_elsewhere(self, client, isolated_db, tools):
        did = _drama(source_language="ja")
        _upload(client, did, ref_text="こんにちは")
        db.upsert_character(did, "A", character_name="Aki", clone_engine="omnivoice")
        r = client.post(f"{BASE}/{did}/voice-bank/save",
                        json={"speaker_label": "A", "name": " Aki voice ", "notes": "calm"})
        assert r.status_code == 200, r.text
        _no_leak(r.text, did)
        e = r.json()
        assert e["name"] == "Aki voice" and e["clone_engine"] == "omnivoice"
        assert e["language"] == "ja" and e["ref_text_present"] is True
        stored = db.get_voice_bank_entry(e["id"])
        assert stored["source_drama"] == "Drama" and stored["source_speaker"] == "Aki"
        other = _drama(source_language="ja")
        applied = client.post(f"{BASE}/{other}/voice-bank/apply",
                              json={"speaker_label": "B", "voice_bank_id": e["id"]})
        assert applied.status_code == 200 and applied.json()["has_ref_audio"] is True

    def test_save_errors(self, client, isolated_db, tools):
        did = _drama()
        url = f"{BASE}/{did}/voice-bank/save"
        r = client.post(url, json={"speaker_label": "A", "name": "X"})
        assert r.status_code == 422 and "reference clip" in error_of(r)["message"]
        assert client.post(url, json={"speaker_label": "A", "name": ""}).status_code == 422
        assert client.post(url, json={"speaker_label": "Z", "name": "X"}).status_code == 404
        assert client.post(f"{BASE}/999/voice-bank/save",
                           json={"speaker_label": "A", "name": "X"}).status_code == 404

    def test_series_link_and_unlink(self, client, isolated_db):
        sid = db.get_or_create_series("S")
        did = _drama(series_id=sid)
        db.upsert_series_character(sid, "Mei")
        mei = db.list_series_characters(sid)[0]["id"]
        url = f"{BASE}/{did}/series-link"
        r = client.post(url, json={"speaker_label": "A", "series_character_id": mei})
        assert r.status_code == 200, r.text
        assert r.json()["series_character_id"] == mei and r.json()["character_name"] == "Mei"
        r = client.post(url, json={"speaker_label": "A", "series_character_id": None})
        assert r.status_code == 200 and r.json()["series_character_id"] is None
        assert r.json()["character_name"] == "Mei"      # keeps its own copy of the name
        assert client.post(url, json={"speaker_label": "A"}).status_code == 422   # field required
        other_sid = db.get_or_create_series("T")
        db.upsert_series_character(other_sid, "Zed")
        zed = db.list_series_characters(other_sid)[0]["id"]
        assert client.post(url, json={"speaker_label": "A", "series_character_id": zed}).status_code == 404
        assert client.post(url, json={"speaker_label": "Z", "series_character_id": None}).status_code == 404

    def test_voice_actor_set_and_clear(self, client, isolated_db):
        did = _drama()
        url = f"{BASE}/{did}/character"
        r = client.post(url, json={"speaker_label": "A", "voice_actor": " 阿杰 "})
        assert r.status_code == 200 and r.json()["voice_actor"] == "阿杰"
        assert client.post(url, json={"speaker_label": "A", "voice_actor": ""}).json()["voice_actor"] == ""
        assert client.post(url, json={"speaker_label": "A", "voice_actor": "x" * 201}).status_code == 422
        listed = client.get(f"{BASE}/{did}").json()
        assert all("voice_actor" in c for c in listed)


# ---- clone warning ----------------------------------------------------------------

class TestCloneWarning:
    def test_warns_about_a_removed_engine_or_a_missing_clip(self, client, isolated_db, tools):
        did = _drama(speakers=("A", "B", "C", "D"))
        db.upsert_character(did, "A", clone_engine="gpt_sovits")            # removed engine
        db.upsert_character(did, "B", clone_engine="omnivoice", voice_design="low, calm")
        db.upsert_character(did, "C", clone_engine="omnivoice")             # no clip: designed voice, fine
        db.upsert_character(did, "D", clone_engine="omnivoice", ref_audio_filename="gone.wav")
        body = client.get(f"{BASE}/{did}").json()
        by = {c["speaker_label"]: c for c in body}
        assert by["A"]["clone_warning"] == "The GPT-SoVITS engine was removed. Pick another voice engine."
        assert by["B"]["clone_warning"] == "" and by["C"]["clone_warning"] == ""
        assert "missing" in by["D"]["clone_warning"] and "gone.wav" not in json.dumps(body)

    def test_a_clip_name_outside_the_title_folder_reads_as_missing(self, client, isolated_db, tools, tmp_path):
        did = _drama()
        outside = tmp_path / "outside.wav"
        outside.write_bytes(b"RIFF")
        db.upsert_character(did, "A", clone_engine="omnivoice", ref_audio_filename=str(outside))
        by = {c["speaker_label"]: c for c in client.get(f"{BASE}/{did}").json()}
        assert "missing" in by["A"]["clone_warning"]

    def test_no_warning_after_upload(self, client, isolated_db, tools):
        did = _drama()
        db.upsert_character(did, "A", clone_engine="omnivoice")
        _upload(client, did)
        by = {c["speaker_label"]: c for c in client.get(f"{BASE}/{did}").json()}
        assert by["A"]["clone_warning"] == "" and by["A"]["has_ref_audio"] is True


# ---- auth on ----------------------------------------------------------------------

def _remote():
    return TestClient(create_app(ApiSettings(auth_mode="on")), base_url=REMOTE,
                      raise_server_exceptions=False)


def _local():
    return TestClient(create_app(ApiSettings(auth_mode="on")), base_url="http://127.0.0.1:8600",
                      client=("127.0.0.1", 5000), raise_server_exceptions=False)


def _headers(session):
    return {"Cookie": f"{api_auth.COOKIE_NAME}={session['session_token']}",
            api_auth.CSRF_HEADER: session["csrf_token"]}


def _household(*extra, email="kid@example.com", without=()):
    u = auth_service.add_user(email)
    for p in extra:
        auth_service.grant_permission(u["id"], p)
    for p in without:
        auth_service.revoke_permission(u["id"], p)
    return _headers(auth_service.create_session(u["id"], "pytest", "203.0.113.9"))


def _admin():
    u = auth_service.grant_admin_local("admin@example.com")
    return _headers(auth_service.create_session(u["id"], "pytest", "203.0.113.9"))


class TestAuthOn:
    def test_no_session_401(self, isolated_db):
        c = _remote()
        did = _drama()
        cid = "a" * 32
        for method, path, kw in [
                ("post", f"{BASE}/{did}/reference-clips/extract", {"json": {"speaker_label": "A"}}),
                ("get", f"{BASE}/{did}/reference-clips/candidates", {}),
                ("get", f"{BASE}/{did}/reference-clips/candidates/{cid}/audio", {}),
                ("post", f"{BASE}/{did}/reference-clips/candidates/{cid}/choose", {}),
                ("post", f"{BASE}/{did}/voice-bank/save", {"json": {"speaker_label": "A", "name": "x"}}),
                ("post", f"{BASE}/{did}/series-link",
                 {"json": {"speaker_label": "A", "series_character_id": None}})]:
            assert getattr(c, method)(path, **kw).status_code == 401, path

    def test_household_flow_and_limits(self, isolated_db, tools):
        c = _remote()
        did = _drama(speakers=("A",), durations=[6.0])
        h = _household(without=("media.stream",))
        r = c.post(f"{BASE}/{did}/reference-clips/extract", headers=h, json={"speaker_label": "A"})
        assert r.status_code == 200, r.text
        wait_for_job(r.json()["job_id"], timeout=120)
        cands = c.get(f"{BASE}/{did}/reference-clips/candidates", headers=h).json()["speakers"][0]["candidates"]
        cid = cands[0]["id"]
        # preview needs media.stream
        assert c.get(f"{BASE}/{did}/reference-clips/candidates/{cid}/audio", headers=h).status_code == 403
        assert c.post(f"{BASE}/{did}/reference-clips/candidates/{cid}/choose", headers=h).status_code == 200
        assert c.post(f"{BASE}/{did}/series-link", headers=h,
                      json={"speaker_label": "A", "series_character_id": None}).status_code == 200
        # saving to the voice bank is admin.library
        assert c.post(f"{BASE}/{did}/voice-bank/save", headers=h,
                      json={"speaker_label": "A", "name": "x"}).status_code == 403
        assert db.list_voice_bank_entries() == []

    def test_remote_choose_never_deletes_a_pc_upload(self, isolated_db, tools):
        did = _drama(speakers=("A",), durations=[6.0])
        r = _local().post(f"{BASE}/{did}/reference-clip", headers=LOCAL_HDR,
                          files={"file": ("a.wav", b"RIFFpc", "audio/wav")},
                          data={"speaker_label": "A"})
        assert r.status_code == 200, r.text
        uploaded = _char(did, "A")["ref_audio_filename"]
        c = _remote()
        h = _household()
        wait_for_job(c.post(f"{BASE}/{did}/reference-clips/extract", headers=h,
                     json={"speaker_label": "A"}).json()["job_id"], timeout=120)
        cid = c.get(f"{BASE}/{did}/reference-clips/candidates",
                    headers=h).json()["speakers"][0]["candidates"][0]["id"]
        assert c.post(f"{BASE}/{did}/reference-clips/candidates/{cid}/choose",
                      headers=h).status_code == 200
        chosen = _char(did, "A")["ref_audio_filename"]
        assert chosen != uploaded
        path = os.path.join(db.drama_dir(did), uploaded)
        assert os.path.isfile(path)
        with open(path, "rb") as f:
            assert f.read() == b"RIFFpc"

    def test_repeated_remote_choose_keeps_one_pick(self, isolated_db, tools):
        # Security re-review L1: a remote lines.edit user looping choose
        # must not grow the disk; only the speaker's own last pick is kept.
        did = _drama(speakers=("A", "A", "A"), durations=[6.0, 5.0, 7.0])
        c = _remote()
        h = _household()
        wait_for_job(c.post(f"{BASE}/{did}/reference-clips/extract", headers=h,
                     json={"speaker_label": "A"}).json()["job_id"], timeout=120)
        cids = [x["id"] for x in c.get(f"{BASE}/{did}/reference-clips/candidates",
                                       headers=h).json()["speakers"][0]["candidates"]]
        assert len(cids) == 3
        refs = os.path.join(db.drama_dir(did), "voice_refs")
        for _ in range(3):
            for cid in cids + [cids[0]]:
                assert c.post(f"{BASE}/{did}/reference-clips/candidates/{cid}/choose",
                              headers=h).status_code == 200
                picks = [n for n in os.listdir(refs) if n.startswith("clone_pick_")]
                assert picks == [f"clone_pick_{cid}.wav"]
                assert _char(did, "A")["ref_audio_filename"] == f"voice_refs/clone_pick_{cid}.wav"
        assert not [n for n in os.listdir(refs) if n.startswith((".pick_", "clone_ref_"))]

    def test_choose_keeps_a_pick_shared_with_another_speaker(self, client, isolated_db, tools):
        did = _drama(speakers=("A", "A", "B"), durations=[6.0, 5.0, 5.0])
        wait_for_job(client.post(f"{BASE}/{did}/reference-clips/extract",
                          json={"speaker_label": "A"}).json()["job_id"], timeout=120)
        first, second = [x["id"] for x in client.get(f"{BASE}/{did}/reference-clips/candidates")
                         .json()["speakers"][0]["candidates"]]
        url = f"{BASE}/{did}/reference-clips/candidates/{{}}/choose"
        assert client.post(url.format(first), headers=LOCAL_HDR).status_code == 200
        shared = _char(did, "A")["ref_audio_filename"]
        db.upsert_character(did, "B", ref_audio_filename=shared)
        assert client.post(url.format(second), headers=LOCAL_HDR).status_code == 200
        assert os.path.isfile(os.path.join(db.drama_dir(did), shared))
        assert _char(did, "B")["ref_audio_filename"] == shared

    @pytest.mark.parametrize("prefix", ["dub_", "narration_", "audiobook_"])
    def test_choose_keeps_old_pick_while_clip_job_active(self, client, isolated_db, tools, prefix):
        did = _drama(speakers=("A", "A"), durations=[6.0, 5.0])
        wait_for_job(client.post(f"{BASE}/{did}/reference-clips/extract",
                          json={"speaker_label": "A"}).json()["job_id"], timeout=120)
        first, second = [x["id"] for x in client.get(f"{BASE}/{did}/reference-clips/candidates")
                         .json()["speakers"][0]["candidates"]]
        url = f"{BASE}/{did}/reference-clips/candidates/{{}}/choose"
        assert client.post(url.format(first), headers=LOCAL_HDR).status_code == 200
        old = os.path.join(db.drama_dir(did), _char(did, "A")["ref_audio_filename"])
        job_table._jobs[f"{prefix}{did}"] = {"status": "running"}
        assert client.post(url.format(second), headers=LOCAL_HDR).status_code == 200
        assert os.path.isfile(old)
        assert _char(did, "A")["ref_audio_filename"] == f"voice_refs/clone_pick_{second}.wav"

    def test_media_stream_and_admin_grants(self, isolated_db, tools):
        c = _remote()
        did = _drama(speakers=("A",), durations=[6.0])
        h = _household("media.stream")
        wait_for_job(c.post(f"{BASE}/{did}/reference-clips/extract", headers=h,
                     json={"speaker_label": "A"}).json()["job_id"], timeout=120)
        cid = c.get(f"{BASE}/{did}/reference-clips/candidates", headers=h).json()["speakers"][0]["candidates"][0]["id"]
        assert c.get(f"{BASE}/{did}/reference-clips/candidates/{cid}/audio", headers=h).status_code == 200
        c.post(f"{BASE}/{did}/reference-clips/candidates/{cid}/choose", headers=h)
        r = c.post(f"{BASE}/{did}/voice-bank/save", headers=_admin(),
                   json={"speaker_label": "A", "name": "Keep"})
        assert r.status_code == 200, r.text

    def test_household_bare_403_on_extract(self, isolated_db, tools):
        c = _remote()
        did = _drama()
        u = auth_service.add_user("bare@example.com")
        for p in auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS:
            auth_service.revoke_permission(u["id"], p)
        h = _headers(auth_service.create_session(u["id"]))
        assert c.post(f"{BASE}/{did}/reference-clips/extract", headers=h,
                      json={"speaker_label": "A"}).status_code == 403
        assert background_jobs.list_all_jobs() == {}

    def test_upload_and_remove_are_pc_only(self, isolated_db, tools):
        did = _drama()
        c = _remote()
        h = {**_admin(), **LOCAL_HDR}
        r = c.post(f"{BASE}/{did}/reference-clip", headers=h,
                   files={"file": ("a.wav", b"RIFF", "audio/wav")}, data={"speaker_label": "A"})
        assert r.status_code == 403
        assert c.post(f"{BASE}/{did}/reference-clip/remove", headers=h,
                      json={"speaker_label": "A", "confirm": True}).status_code == 403
        assert _char_missing_or_no_clip(did, "A")
        local = _local()
        r = local.post(f"{BASE}/{did}/reference-clip", headers=LOCAL_HDR,
                       files={"file": ("a.wav", b"RIFF", "audio/wav")}, data={"speaker_label": "A"})
        assert r.status_code == 200, r.text
        # multipart without the local header is refused even at the PC
        r = local.post(f"{BASE}/{did}/reference-clip",
                       files={"file": ("a.wav", b"RIFF", "audio/wav")}, data={"speaker_label": "A"})
        assert r.status_code == 403


class TestUploadToBank:
    URL = "/api/library/voice-bank"

    def _post(self, client, name="Narrator", filename="v.wav", body=b"RIFFdata", **extra):
        return client.post(self.URL, data={"name": name, **extra},
                           files={"file": (filename, body, "audio/wav")}, headers=LOCAL_HDR)

    def test_upload_adds_usable_entry_without_a_title(self, client, isolated_db, tools):
        r = self._post(client, name=" Narrator ", ref_text=" hi ", language="ja",
                       clone_engine="qwen3_tts", notes="warm")
        assert r.status_code == 200, r.text
        e = r.json()
        assert e["name"] == "Narrator" and e["language"] == "ja" and e["clone_engine"] == "qwen3_tts"
        assert e["clip_available"] is True and "clip_filename" not in e
        stored = db.get_voice_bank_entry(e["id"])
        assert stored["ref_text"] == "hi" and stored["notes"] == "warm"
        assert stored["source_drama"] is None
        # Applying it to a speaker works like any bank entry.
        did = _drama()
        applied = client.post(f"{BASE}/{did}/voice-bank/apply",
                              json={"speaker_label": "A", "voice_bank_id": e["id"]})
        assert applied.status_code == 200 and applied.json()["has_ref_audio"] is True
        assert os.listdir(db.VOICE_BANK_DIR) == [stored["clip_filename"]]

    def test_an_english_clip_can_be_added_and_set(self, client, isolated_db, tools):
        """Narration speaks the English translation by default, so an English voice is common."""
        e = self._post(client, language="en").json()
        assert e["language"] == "en"
        r = client.post(f"{self.URL}/{e['id']}/details", json={"notes": "", "ref_text": "", "language": "ja"})
        assert r.status_code == 200 and r.json()["language"] == "ja"
        r = client.post(f"{self.URL}/{e['id']}/details", json={"notes": "", "ref_text": "", "language": "en"})
        assert r.status_code == 200 and r.json()["language"] == "en"

    @pytest.mark.parametrize("extra,name", [
        ({}, "x.exe"), ({"clone_engine": "nope"}, "v.wav"), ({"language": "xx"}, "v.wav")])
    def test_bad_input_422_and_nothing_stored(self, client, isolated_db, tools, extra, name):
        assert self._post(client, filename=name, **extra).status_code == 422
        assert db.list_voice_bank_entries() == []

    def test_too_short_clip_422_leaves_bank_folder_empty(self, client, isolated_db, tools):
        tools["duration"] = 0.2
        assert self._post(client).status_code == 422
        assert db.list_voice_bank_entries() == []
        assert not os.path.isdir(db.VOICE_BANK_DIR) or os.listdir(db.VOICE_BANK_DIR) == []


class TestAutoClips:
    def test_cuts_clips_for_every_speaker_without_any_and_keeps_existing(self, client, isolated_db, tools):
        did = _drama(speakers=("A", "B", "B"), durations=[6.0, 6.0, 7.0])
        # B already has clips from its own Find clips run: they must survive.
        job = wait_for_job(client.post(f"{BASE}/{did}/reference-clips/extract",
                                       json={"speaker_label": "B"}).json()["job_id"], timeout=120)
        assert job["status"] == "done"
        before = {s["speaker_label"]: [c["id"] for c in s["candidates"]]
                  for s in client.get(f"{BASE}/{did}/reference-clips/candidates").json()["speakers"]}
        assert vcs.start_auto_clips(did) is True
        wait_for_job(f"{vcs.AUTO_JOB_PREFIX}{did}", timeout=120)
        after = {s["speaker_label"]: [c["id"] for c in s["candidates"]]
                 for s in client.get(f"{BASE}/{did}/reference-clips/candidates").json()["speakers"]}
        assert after["B"] == before["B"] and after["A"]
        assert vcs.start_auto_clips(did) is False   # nothing left to cut

    def test_no_audio_or_no_ffmpeg_starts_nothing_and_never_raises(self, client, isolated_db, tools, monkeypatch):
        assert vcs.start_auto_clips(_drama(audio=False)) is False
        did = _drama()
        monkeypatch.setattr(vcs.shutil, "which", lambda name: None)
        assert vcs.start_auto_clips(did) is False
        assert vcs.start_auto_clips(99999) is False

    def test_speaker_detection_finishing_starts_it(self, isolated_db, tools, monkeypatch):
        from services import diarization_service
        did = _drama()
        calls = []
        monkeypatch.setattr(diarization_service, "apply_diarization_result", lambda *a, **k: True)
        monkeypatch.setattr(diarization_service, "_record_run_speed", lambda *a, **k: None)
        monkeypatch.setattr(vcs, "start_auto_clips", lambda d: calls.append(d))
        diarization_service.make_apply_on_done(did)(f"diarize_{did}", {"segments": [{"start": 0, "end": 1}]})
        assert calls == [did]
        calls.clear()
        monkeypatch.setattr(diarization_service, "apply_diarization_result", lambda *a, **k: False)
        diarization_service.make_apply_on_done(did)(f"diarize_{did}", {"segments": []})
        assert calls == []


class TestSeriesRemembersBankVoice:
    def _setup(self, client, tools):
        sid = db.get_or_create_series("S")
        db.upsert_series_character(sid, "Mei")
        mei = db.list_series_characters(sid)[0]["id"]
        first = _drama(series_id=sid, source_language="zh")
        _upload(client, first)
        entry = client.post(f"{BASE}/{first}/voice-bank/save",
                            json={"speaker_label": "A", "name": "Mei voice"}).json()["id"]
        return sid, mei, first, entry

    def test_apply_remembers_and_a_new_title_link_uses_it(self, client, isolated_db, tools):
        sid, mei, first, entry = self._setup(client, tools)
        client.post(f"{BASE}/{first}/series-link", json={"speaker_label": "B", "series_character_id": mei})
        assert db.get_series_character_voice(mei) is None   # linking alone remembers nothing
        r = client.post(f"{BASE}/{first}/voice-bank/apply", json={"speaker_label": "B", "voice_bank_id": entry})
        assert r.status_code == 200
        assert db.get_series_character_voice(mei) == entry
        second = _drama(series_id=sid, source_language="zh")
        r = client.post(f"{BASE}/{second}/series-link", json={"speaker_label": "A", "series_character_id": mei})
        assert r.status_code == 200 and r.json()["has_ref_audio"] is True
        assert _char(second, "A")["ref_audio_filename"].startswith(f"voicebank_{entry}_")

    def test_remember_series_character_also_brings_the_voice(self, client, isolated_db, tools):
        sid, mei, first, entry = self._setup(client, tools)
        db.set_series_character_voice(mei, entry)
        second = _drama(series_id=sid, source_language="zh")
        db.upsert_character(second, "A", character_name="Mei")
        r = client.post(f"/api/characters/dramas/{second}/remember-series-character",
                        json={"speaker_label": "A"})
        assert r.status_code == 200, r.text
        assert r.json()["series_character"]["id"] == mei
        assert r.json()["character"]["has_ref_audio"] is True

    def test_own_clip_is_not_replaced(self, client, isolated_db, tools):
        sid, mei, first, entry = self._setup(client, tools)
        db.set_series_character_voice(mei, entry)
        second = _drama(series_id=sid, source_language="zh")
        _upload(client, second, label="A")
        own = _char(second, "A")["ref_audio_filename"]
        client.post(f"{BASE}/{second}/series-link", json={"speaker_label": "A", "series_character_id": mei})
        assert _char(second, "A")["ref_audio_filename"] == own

    def test_deleted_entry_is_forgotten_and_link_still_works(self, client, isolated_db, tools):
        sid, mei, first, entry = self._setup(client, tools)
        db.set_series_character_voice(mei, entry)
        db.delete_voice_bank_entry(entry)
        assert db.get_series_character_voice(mei) is None
        second = _drama(series_id=sid, source_language="zh")
        r = client.post(f"{BASE}/{second}/series-link", json={"speaker_label": "A", "series_character_id": mei})
        assert r.status_code == 200 and r.json()["has_ref_audio"] is False

    def test_unsupported_language_leaves_speaker_alone(self, client, isolated_db, tools, monkeypatch):
        from services import characters_service
        sid, mei, first, entry = self._setup(client, tools)
        db.set_series_character_voice(mei, entry)
        monkeypatch.setattr(characters_service.dub, "clone_engine_supports_language", lambda e, l: False)
        second = _drama(series_id=sid, source_language="zh")
        r = client.post(f"{BASE}/{second}/series-link", json={"speaker_label": "A", "series_character_id": mei})
        assert r.status_code == 200 and r.json()["has_ref_audio"] is False


class TestEditBankEntry:
    def _entry(self, client):
        r = client.post("/api/library/voice-bank", data={"name": "V", "ref_text": "old"},
                        files={"file": ("v.wav", b"RIFFdata", "audio/wav")}, headers=LOCAL_HDR)
        assert r.status_code == 200, r.text
        return r.json()["id"]

    def test_list_shows_notes_and_transcript_and_details_edit(self, client, isolated_db, tools):
        eid = self._entry(client)
        r = client.post(f"/api/library/voice-bank/{eid}/details",
                        json={"notes": " calm ", "ref_text": " new text ", "language": "ko"})
        assert r.status_code == 200, r.text
        item = next(i for i in client.get("/api/library/voice-bank").json()["items"] if i["id"] == eid)
        assert item["notes"] == "calm" and item["ref_text"] == "new text" and item["language"] == "ko"
        assert "clip_filename" not in item
        assert client.post(f"/api/library/voice-bank/{eid}/details", json={"language": "xx"}).status_code == 422
        assert client.post("/api/library/voice-bank/999/details", json={}).status_code == 404

    def test_replace_clip_keeps_entry_and_removes_old_file(self, client, isolated_db, tools):
        eid = self._entry(client)
        old = db.get_voice_bank_entry(eid)["clip_filename"]
        r = client.post(f"/api/library/voice-bank/{eid}/clip",
                        files={"file": ("n.mp3", b"ID3new", "audio/mpeg")}, headers=LOCAL_HDR)
        assert r.status_code == 200, r.text
        row = db.get_voice_bank_entry(eid)
        assert row["clip_filename"] != old and row["clip_filename"].endswith(".mp3")
        assert os.listdir(db.VOICE_BANK_DIR) == [row["clip_filename"]]
        assert row["name"] == "V" and row["ref_text"] == "old"

    def test_a_change_is_not_an_error_when_the_old_clip_is_still_playing(self, client, isolated_db, tools,
                                                                         monkeypatch):
        eid = self._entry(client)
        old = db.get_voice_bank_entry(eid)["clip_filename"]
        remove = os.remove

        def held(path, *a, **kw):
            if os.path.basename(path) in held.names:
                raise PermissionError(13, "in use")
            return remove(path, *a, **kw)
        held.names = {old}
        monkeypatch.setattr(os, "remove", held)
        r = client.post(f"/api/library/voice-bank/{eid}/clip",
                        files={"file": ("n.mp3", b"ID3new", "audio/mpeg")}, headers=LOCAL_HDR)
        assert r.status_code == 200, r.text
        new = db.get_voice_bank_entry(eid)["clip_filename"]
        assert new != old and os.path.exists(os.path.join(db.VOICE_BANK_DIR, new))
        held.names = {new}
        r = client.post(f"/api/library/voice-bank/{eid}/delete", json={"confirm": True}, headers=LOCAL_HDR)
        assert r.status_code == 200, r.text
        assert db.get_voice_bank_entry(eid) is None

    def test_replace_clip_rejects_bad_input_and_keeps_old_voice(self, client, isolated_db, tools):
        eid = self._entry(client)
        old = db.get_voice_bank_entry(eid)["clip_filename"]
        tools["duration"] = 0.2
        r = client.post(f"/api/library/voice-bank/{eid}/clip",
                        files={"file": ("n.wav", b"RIFFx", "audio/wav")}, headers=LOCAL_HDR)
        assert r.status_code == 422
        assert db.get_voice_bank_entry(eid)["clip_filename"] == old
        assert client.post("/api/library/voice-bank/999/clip",
                           files={"file": ("n.wav", b"RIFFx", "audio/wav")}, headers=LOCAL_HDR).status_code == 404


def test_auto_clips_do_not_lock_speaker_edits_or_block_find_clips(client, isolated_db, tools):
    from services import drama_service
    did = _drama(speakers=("A", "B"), durations=[6.0, 6.0])
    assert vcs.start_auto_clips(did) is True
    assert not drama_service.job_running_for_drama(did)   # speaker edits stay allowed meanwhile
    r = client.post(f"{BASE}/{did}/reference-clips/extract", json={"speaker_label": "A"})
    assert r.status_code == 200, r.text   # not "already running"
    wait_for_job(r.json()["job_id"], timeout=120)
    wait_for_job(f"{vcs.AUTO_JOB_PREFIX}{did}", timeout=120)
    sp = client.get(f"{BASE}/{did}/reference-clips/candidates").json()["speakers"]
    assert {s["speaker_label"] for s in sp if s["candidates"]} == {"A", "B"}
