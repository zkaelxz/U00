"""Tests for the paid Claude read of burned-in captions. Fully mocked: no network, no real key."""
import json
import threading
from types import SimpleNamespace

import pytest

pytest.importorskip("cv2")
import cv2
import numpy as np

import db
from image_ocr import claude_read, hardsub_ocr
from lib.errors import ForbiddenError, UnsupportedOperationError
from services import (hardsub_claude_read_service as service, picture_subtitle_service, queue_service,
                      settings_service, transcribe_service)
from tests.test_transcribe_service import _drama_with_video


def _frames(tmp_path, shades):
    """One flat picture per shade, a second apart; equal shades are identical pictures."""
    out = []
    for i, shade in enumerate(shades):
        path = str(tmp_path / f"frame_{i:06d}.jpg")
        cv2.imwrite(path, np.full((36, 64, 3), shade, np.uint8))
        out.append((float(i), path))
    return out


class _FakeEngine:
    name = "claude"
    model = "claude-sonnet-5-5"

    def __init__(self, reply=None, fail=None):
        self.requests = []
        self._lock = threading.Lock()
        self._fail = fail
        self._reply = reply or (lambda numbers: {
            str(n): [{"text": f"line {n}", "place": "bottom", "kind": "dialogue"}] for n in numbers})
        self.client = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        with self._lock:
            self.requests.append(kwargs)
        if self._fail:
            raise self._fail
        numbers = [int(b["text"][6:-1]) for b in kwargs["messages"][0]["content"]
                   if b["type"] == "text" and b["text"].startswith("Frame ")]
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(self._reply(numbers)))],
            usage=SimpleNamespace(input_tokens=5000, output_tokens=400))


class _Gate:
    def __init__(self, allow=1000):
        self.allow, self.settled = allow, []

    def reserve(self, input_tokens, output_tokens):
        if self.allow <= 0:
            return None, "cap reached"
        self.allow -= 1
        return 1.0, None

    def settle(self, hold, tokens):
        self.settled.append(tokens)


@pytest.fixture
def no_detector(monkeypatch):
    monkeypatch.setattr(claude_read.ocr_module, "backend_problem", lambda b: "missing")


class TestPickFrames:
    def test_only_changed_pictures_are_sent_without_a_detector(self, tmp_path, no_detector):
        rep, note = claude_read.pick_frames(_frames(tmp_path, [10, 10, 200, 200, 10]), "zh")
        assert rep == [0, 0, 2, 2, 4]
        assert note == claude_read.NO_DETECTOR_NOTE

    def test_changed_picture_with_the_same_text_is_not_sent_until_the_refresh(self, tmp_path, monkeypatch):
        monkeypatch.setattr(claude_read.ocr_module, "backend_problem", lambda b: None)
        frames = _frames(tmp_path, [10 + 15 * i for i in range(13)])
        monkeypatch.setattr(claude_read, "_detected_texts", lambda image, language: ["同一句话"])
        rep, note = claude_read.pick_frames(frames, "zh")
        assert rep == [0] * 10 + [10] * 3 and note is None

    def test_changed_text_is_sent(self, tmp_path, monkeypatch):
        monkeypatch.setattr(claude_read.ocr_module, "backend_problem", lambda b: None)
        texts = iter([["甲说的话"], ["甲说的话"], ["完全不同的字幕"]])
        monkeypatch.setattr(claude_read, "_detected_texts", lambda image, language: next(texts))
        rep, _note = claude_read.pick_frames(_frames(tmp_path, [10, 60, 120]), "zh")
        assert rep == [0, 0, 2]


class TestReplyAndCues:
    def test_frames_are_matched_by_number_not_order(self):
        reply = '```json\n{"2": [{"text": "second"}], "1": [{"text": "first"}], "9": [{"text": "x"}]}\n```'
        got = claude_read.parse_reply(reply, [1, 2, 3])
        assert {n: [i["text"] for i in items] for n, items in got.items()} == {1: ["first"], 2: ["second"]}

    def test_top_and_bottom_captions_keep_their_own_times(self):
        top = {"text": "顶部说明", "place": "top", "kind": "note"}
        low = lambda t: {"text": t, "place": "bottom", "kind": "dialogue"}
        cues = claude_read.build_cues(
            [[top, low("第一句")], [top, low("第一句")], [top, low("第二句")]], [0.0, 1.0, 2.0], 1.0)
        assert cues == [{"start": 0.0, "end": 3.0, "text": "顶部说明"},
                        {"start": 0.0, "end": 2.0, "text": "第一句"},
                        {"start": 2.0, "end": 3.0, "text": "第二句"}]

    def test_long_standing_text_is_dropped_and_brief_repeats_are_kept(self):
        card = {"text": "提问卡片", "place": "top", "kind": "title"}
        word = {"text": "好的", "place": "bottom", "kind": "dialogue"}
        samples = [[card] + ([word] if i % 8 == 0 else []) for i in range(25)]
        cues = claude_read.build_cues(samples, [float(i) for i in range(25)], 1.0)
        assert [c["text"] for c in cues] == ["好的"] * 4


class TestRead:
    def test_sends_whole_frames_four_to_a_request_at_low_effort(self, tmp_path, no_detector):
        engine, gate, info = _FakeEngine(), _Gate(), {}
        cues = claude_read.read(_frames(tmp_path, [10, 50, 90, 130, 170, 210]), "ja", 1.0, engine, gate,
                                info=info)
        images = sorted(sum(b["type"] == "image" for b in r["messages"][0]["content"]) for r in engine.requests)
        assert images == [2, 4]
        assert all(r["output_config"] == {"effort": "low"} for r in engine.requests)
        assert info["frames_sent"] == 6 and info["stopped"] is None
        assert len(cues) >= 1 and len(gate.settled) == 2

    def test_a_model_without_effort_gets_no_effort(self):
        assert claude_read.request_extras("claude-haiku-4-5-20251001") == {}

    def test_cap_refusal_stops_cleanly_and_says_what_was_not_read(self, tmp_path, no_detector):
        engine, info = _FakeEngine(), {}
        claude_read.read(_frames(tmp_path, [10 + 25 * i for i in range(9)]), "zh", 1.0, engine,
                         _Gate(allow=1), info=info)
        assert len(engine.requests) == 1
        assert info["stopped"].startswith("cap reached") and "5 of 9 frames" in info["stopped"]

    def test_a_missing_frame_is_asked_for_once_more(self, tmp_path, no_detector):
        engine, info = _FakeEngine(reply=lambda numbers: {}), {}
        assert claude_read.read(_frames(tmp_path, [10, 200]), "zh", 1.0, engine, _Gate(), info=info) == []
        assert len(engine.requests) == 2 and "2 of 2 frames" in info["stopped"]

    def test_provider_error_is_redacted_and_billable_failures_counted(self, tmp_path, no_detector):
        engine = _FakeEngine(fail=RuntimeError("boom sk-ant-abcdefghijklmnopqrstuvwxyz0123456789"))
        gate, info = _Gate(), {}
        claude_read.read(_frames(tmp_path, [10, 200]), "zh", 1.0, engine, gate, info=info)
        assert "boom" in info["stopped"] and "abcdefghijklmnop" not in info["stopped"]
        assert gate.settled and gate.settled[0][1] == claude_read.MAX_REPLY_TOKENS


def test_extract_returns_the_usual_cue_shape_in_the_titles_script(tmp_path, monkeypatch):
    monkeypatch.setattr(hardsub_ocr, "extract_frames", lambda *a, **k: [(0.0, "f.jpg")])
    reader = lambda frames, language, interval, **kw: [{"start": 0.0, "end": 1.0, "text": "hello"}]
    cues = hardsub_ocr.extract_hardsub_subtitles("v.mp4", ocr_backend="claude", claude_reader=reader,
                                                 tmp_dir=str(tmp_path))
    assert cues == [{"start": 0.0, "end": 1.0, "text": "hello"}]


@pytest.fixture
def claude_key(isolated_db, monkeypatch):
    monkeypatch.setattr(service.translate_service, "resolve_api_key", lambda name, *a: "test-key")
    monkeypatch.setattr(service.engine_registry, "get_engine", lambda name, key, *a, **k: _FakeEngine())


class TestMoney:
    def test_gate_logs_usage_and_refuses_past_the_monthly_cap(self, claude_key, monkeypatch):
        monkeypatch.setattr(settings_service, "get_monthly_cap_usd", lambda *a: 0.05)
        did, _ = _drama_with_video(db)
        gate = service._Gate(_FakeEngine(), did)
        hold, refusal = gate.reserve(6000, 1000)
        assert refusal is None
        # What is in flight counts: a second request of the same size would pass the cap.
        assert gate.reserve(6000, 3000)[0] is None
        gate.settle(hold, (5000, 400, 0, 0))
        assert db.get_month_spend() == pytest.approx(0.014)
        assert "spending cap" in gate.reserve(6000, 3000)[1]

    def test_run_is_refused_when_the_cap_is_used_up(self, claude_key, monkeypatch):
        monkeypatch.setattr(settings_service, "get_monthly_cap_usd", lambda *a: 0.01)
        db.log_usage(None, "claude", "claude-sonnet-5-5", "translate", 0, 0, 0.02)
        with pytest.raises(UnsupportedOperationError):
            service.reader_for_run(1)

    def test_estimate_counts_every_sample(self, claude_key, monkeypatch):
        did, _ = _drama_with_video(db, hardsub_interval_sec=2.0)
        monkeypatch.setattr(service.media_inspect, "duration_seconds", lambda path: 420.0)
        got = transcribe_service.claude_read_estimate(did)
        assert got["frames_at_most"] == 210
        assert got["estimated_usd"] == pytest.approx((210 * 1665 * 2 + 210 * 200 * 10) / 1e6, abs=1e-4)
        assert got["cap_left_usd"] is None and got["fits_cap"] is True

    def test_estimate_of_a_title_without_an_interval_uses_the_half_second_default(self, claude_key, monkeypatch):
        did, _ = _drama_with_video(db)
        assert db.get_drama(did)["hardsub_interval_sec"] is None
        monkeypatch.setattr(service.media_inspect, "duration_seconds", lambda path: 226.0)
        assert transcribe_service.claude_read_estimate(did)["frames_at_most"] == 452


class TestWhoMayStartIt:
    def test_queued_item_needs_paid_engines(self, isolated_db):
        did, _ = _drama_with_video(isolated_db, hardsub_ocr_backend="claude")
        member = {"permissions": ["jobs.start", "lines.edit"]}
        with pytest.raises(ForbiddenError, match="Claude"):
            queue_service._start_transcribe(member, isolated_db.get_drama(did), {})
        assert queue_service._may_use_paid({"step": "transcribe", "drama_id": did, "settings": {}})

    def test_run_route_needs_paid_engines(self, isolated_db, monkeypatch):
        pytest.importorskip("fastapi")
        from api.routers import transcribe_routes
        did, _ = _drama_with_video(isolated_db, hardsub_ocr_backend="claude")

        def refuse(request):
            raise ForbiddenError("paid")
        monkeypatch.setattr(transcribe_routes, "require_paid_engines", refuse)
        with pytest.raises(ForbiddenError):
            transcribe_routes.check_run_allowed(None, did, SimpleNamespace(tesseract_cmd=None))

    def test_reading_a_subtitle_track_never_uses_claude(self, isolated_db, monkeypatch):
        did, _ = _drama_with_video(isolated_db, hardsub_ocr_backend="claude")
        monkeypatch.setattr(picture_subtitle_service.metadata_service, "stored_media_path",
                            lambda *a: "v.mp4")
        monkeypatch.setattr(picture_subtitle_service.media_inspect, "picture_track_info",
                            lambda *a: {"index": 2})
        started = []
        monkeypatch.setattr(picture_subtitle_service.job_launch, "start_job",
                            lambda *a, **k: started.append(a) or True)
        picture_subtitle_service.start_read(did, 2)
        assert "claude" not in started[0]


class TestSpenderAndRestart:
    def test_the_gate_charges_who_built_it_even_on_a_thread_with_no_starter(self, isolated_db, monkeypatch):
        monkeypatch.setattr(service.paid_limits, "paid_limit_usd", lambda user_id: 0.0 if user_id == 7 else None)
        with db.spending_for(7):
            gate = service._Gate(_FakeEngine(), 1)
        assert gate.reserve(1000, 100) == (None, service.MEMBER_LIMIT_NOTE)

    def test_usage_is_logged_for_who_built_the_gate(self, isolated_db):
        with db.spending_for(7):
            gate = service._Gate(_FakeEngine(), db.create_drama(title_en="Example"))
        hold, _refusal = gate.reserve(1000, 100)
        gate.settle(hold, (100000, 10000, 0, 0))
        assert db.get_user_month_spend(7) > 0

    def test_a_member_without_paid_engines_gets_no_reader(self, isolated_db, monkeypatch):
        monkeypatch.setattr(service, "_engine", _FakeEngine)
        monkeypatch.setattr(service.auth_service, "refuse_if_paid_limit_reached", lambda user_id: None)
        monkeypatch.setattr(service.auth_service, "working_permissions", lambda user_id: ["jobs.start"])
        with db.spending_for(7), pytest.raises(ForbiddenError):
            service.reader_for_run(1)

    def test_a_guard_restart_never_starts_a_paid_read(self, isolated_db, monkeypatch):
        monkeypatch.setattr(transcribe_service.gpu_guard, "is_restart", lambda: True)
        drama = {"hardsub_ocr_backend": "claude"}
        with pytest.raises(UnsupportedOperationError):
            transcribe_service._start_hardsub_job("transcribe_1", 1, drama, SimpleNamespace(source_language="zh"), None)

    def test_reply_text_that_cannot_be_stored_is_dropped(self):
        reply = '{"1": [{"text": "ab\\ud800\\u0000c"}]}'
        assert claude_read.parse_reply(reply, [1])[1][0]["text"] == "abc"

    def test_a_tall_frame_is_shrunk_before_it_is_sent(self, tmp_path):
        path = str(tmp_path / "tall.jpg")
        cv2.imwrite(path, np.zeros((1920, 1080, 3), np.uint8))
        sent = cv2.imdecode(np.frombuffer(claude_read._picture_bytes(path), np.uint8), 1)
        assert max(sent.shape[:2]) == hardsub_ocr.FRAME_MAX_WIDTH
