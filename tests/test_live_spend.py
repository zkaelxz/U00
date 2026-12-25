"""Live with a paid engine: refused at start once the monthly cap is spent,
stopped mid-session when it is crossed, every translation request logged, and
stopped after repeated failures."""
import contextlib
import time

import pytest

import background_jobs
import db
from live import live_translate
from live.live_cue_translation import CueTranslator
from services import live_service, translate_run_service, translate_service
from lib.errors import UnsupportedOperationError
from tests.test_live_service import _start, _terminal, live  # noqa: F401  (the live fixture)


pytestmark = pytest.mark.usefixtures("isolated_db")


class _PaidEngine:
    name = "claude"
    model = "claude-sonnet-4-5"
    supports_reference = True
    free_tier = False

    def __init__(self, script=("ok",), tokens=(1000, 200)):
        self.script = list(script)
        self.calls = 0
        self.tokens = tokens
        self.last_usage = {"input_tokens": 0, "output_tokens": 0}

    def translate_batch(self, texts, context):
        step = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        if step == "fail":
            raise RuntimeError("provider down https://api.example.com/v1?key=sk-ant-api03-abcdefghijklmnop12")
        self.last_usage = {"input_tokens": self.tokens[0], "output_tokens": self.tokens[1]}
        return [f"en {t}" for t in texts]


def _usage_rows():
    with contextlib.closing(db.get_conn()) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT engine, model, operation, input_tokens, output_tokens, estimated_cost_usd "
            "FROM usage_log ORDER BY id")]


@pytest.fixture
def guard_env(isolated_db, monkeypatch):
    stops = []
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 1.0)
    return stops


def _guard(engine, stops):
    from services import live_spend_service
    return live_spend_service.LiveSpendGuard(engine, "claude", lambda reason, label: stops.append(reason))


def _spend(usd):
    db.log_usage(None, "claude", "claude-sonnet-4-5", "other", 1, 1, usd)


class TestStartRefusal:
    def test_a_paid_engine_is_refused_when_the_cap_is_spent(self, live, monkeypatch):
        monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 1.0)
        _spend(1.5)
        with pytest.raises(UnsupportedOperationError):
            _start(engine="claude", model=next(iter(translate_service.ENGINE_MODEL_DICTS["claude"])))
        assert live_service._sessions == {}


    def test_the_session_folder_is_reaped_as_before(self, live, monkeypatch):
        import os
        seen = {}

        def run(job_id, url, out_dir, *a, spend_guard=None, **k):
            seen["dir"] = out_dir
            seen["guard"] = spend_guard
        monkeypatch.setattr(live_translate, "run_live_job", run)
        sid = _start(engine="claude", model=next(iter(translate_service.ENGINE_MODEL_DICTS["claude"])))
        assert _terminal(sid)
        assert seen["guard"] is not None
        assert _wait_gone(seen["dir"]) and not os.path.exists(seen["dir"])


def _wait_gone(path, timeout=5.0):
    import os
    end = time.time() + timeout
    while time.time() < end and os.path.exists(path):
        time.sleep(0.02)
    return not os.path.exists(path)


class TestDuringTheSession:
    def test_every_request_is_logged_failed_or_not(self, guard_env):
        engine = _PaidEngine(["ok", "fail", "ok"])
        t = CueTranslator(engine, "zh", spend_guard=_guard(engine, guard_env))
        t.translate("a")
        t.translate("b")
        t.translate_chunk(["c", "d"])
        rows = _usage_rows()
        assert [r["operation"] for r in rows] == ["live_translate"] * 3
        assert [r["input_tokens"] for r in rows] == [1000, 0, 1000]
        assert rows[0]["estimated_cost_usd"] > 0 and rows[1]["estimated_cost_usd"] == 0


    def test_the_session_stops_when_the_cap_is_crossed_between_chunks(self, guard_env):
        engine = _PaidEngine()
        t = CueTranslator(engine, "zh", spend_guard=_guard(engine, guard_env))
        t.translate("a")
        _spend(2.0)
        with pytest.raises(background_jobs.JobCancelled):
            t.translate_chunk(["b", "c"])
        assert engine.calls == 1
        assert len(guard_env) == 1 and "cap" in guard_env[0].lower()
        with pytest.raises(background_jobs.JobCancelled):
            t.translate("d")
        assert engine.calls == 1 and len(guard_env) == 1

    def test_three_failed_requests_in_a_row_stop_the_session(self, guard_env):
        engine = _PaidEngine(["fail"])
        t = CueTranslator(engine, "zh", spend_guard=_guard(engine, guard_env))
        for text in "abc":
            t.translate(text)
        assert len(guard_env) == 1
        reason = guard_env[0]
        assert "3" in reason and "provider down" in reason
        for leak in ("https://", "api.example.com", "sk-ant"):
            assert leak not in reason
        with pytest.raises(background_jobs.JobCancelled):
            t.translate("d")
        assert engine.calls == 3

    def test_a_success_resets_the_failure_count(self, guard_env):
        engine = _PaidEngine(["fail", "fail", "ok"])
        t = CueTranslator(engine, "zh", spend_guard=_guard(engine, guard_env))
        for text in "abcdef":
            t.translate(text)
        assert guard_env == [] and engine.calls == 6

    def test_a_service_session_stops_with_the_reason_in_its_notes(self, live, monkeypatch):
        engine = _PaidEngine(["fail"])
        from engine_backends import engine_registry
        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: engine)

        def run(job_id, url, out_dir, *a, spend_guard=None, **k):
            t = CueTranslator(engine, "zh", spend_guard=spend_guard)
            for text in "abcd":
                if background_jobs.is_cancel_requested(job_id):
                    break
                t.translate(text)
        monkeypatch.setattr(live_translate, "run_live_job", run)
        sid = _start(engine="claude", model=next(iter(translate_service.ENGINE_MODEL_DICTS["claude"])))
        assert _terminal(sid)
        notes = live_service.get_session(sid)["notes"]
        assert any("in a row" in n for n in notes)
        assert engine.calls == 3


class TestStopReasonOnTheStatusLine:
    def _run_failing_session(self, live, monkeypatch):
        engine = _PaidEngine(["fail"])
        from engine_backends import engine_registry
        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: engine)

        def run(job_id, url, out_dir, *a, spend_guard=None, **k):
            t = CueTranslator(engine, "zh", spend_guard=spend_guard)
            for text in "abcd":
                if background_jobs.is_cancel_requested(job_id):
                    break
                t.translate(text)
            background_jobs.update_progress(job_id, 1.0, "Stopped.")
        monkeypatch.setattr(live_translate, "run_live_job", run)
        sid = _start(engine="claude", model=next(iter(translate_service.ENGINE_MODEL_DICTS["claude"])))
        assert _terminal(sid)
        return sid

    def test_a_failure_stop_is_the_status_message_and_stop_reason(self, live, monkeypatch):
        sid = self._run_failing_session(live, monkeypatch)
        status = live_service.get_session(sid)
        assert status["stop_reason"] == "Stopped: 3 translation requests failed in a row"
        assert status["message"] == status["stop_reason"]

    def test_a_cap_stop_says_the_monthly_cap_was_reached(self, guard_env):
        engine = _PaidEngine()
        labels = []
        from services import live_spend_service
        guard = live_spend_service.LiveSpendGuard(engine, "claude", lambda r, label: labels.append(label))
        _spend(2.0)
        with pytest.raises(background_jobs.JobCancelled):
            CueTranslator(engine, "zh", spend_guard=guard).translate("a")
        assert labels == ["Stopped: monthly cap reached"]

    def test_a_plain_session_has_no_stop_reason(self, live, monkeypatch):
        monkeypatch.setattr(live_translate, "run_live_job", lambda *a, **k: None)
        sid = _start()
        assert _terminal(sid)
        assert live_service.get_session(sid)["stop_reason"] is None


class TestUnusableRepliesAreNotSuccesses:
    def test_a_reply_of_the_wrong_length_does_not_reset_the_streak(self, guard_env):
        class Mismatch(_PaidEngine):
            def translate_batch(self, texts, context):
                self.calls += 1
                self.last_usage = {"input_tokens": 100, "output_tokens": 10}
                if len(texts) > 1:
                    return ["only one"]   # a reply that cannot be matched back to its cues
                raise RuntimeError("down")
        engine = Mismatch()
        t = CueTranslator(engine, "zh", spend_guard=_guard(engine, guard_env))
        t.translate("a")
        t.translate("b")
        assert t.translate_chunk(["c", "d"]) == {}
        t.translate("e")
        assert len(guard_env) == 1 and "3" in guard_env[0]

    def test_an_unusable_reply_is_still_logged(self, guard_env):
        engine = _PaidEngine()
        engine.translate_batch = lambda texts, context: ["one"]
        t = CueTranslator(engine, "zh", spend_guard=_guard(engine, guard_env))
        assert t.translate_chunk(["c", "d"]) == {}
        assert len(_usage_rows()) == 1


class TestSessionSpendLimit:
    """Without a monthly cap a paid session had no ceiling at all; it now stops
    once its own translations cost the limit set on the Live screen."""

    @pytest.fixture
    def no_cap(self, isolated_db, monkeypatch):
        monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 0.0)
        return []

    def _guard(self, engine, stops, limit):
        from services import live_spend_service
        budget = live_spend_service.session_budget(engine, "claude", limit)
        return live_spend_service.LiveSpendGuard(
            engine, "claude", lambda reason, label: stops.append((reason, label)), budget)

    def test_requests_stop_once_the_session_has_spent_its_limit(self, no_cap):
        from services import live_spend_service
        engine = _PaidEngine()
        t = CueTranslator(engine, "zh", spend_guard=self._guard(engine, no_cap, 0.02))
        t.translate("a")
        cost = _usage_rows()[0]["estimated_cost_usd"]
        assert 0 < cost < 0.02
        with pytest.raises(background_jobs.JobCancelled):
            for text in "bcdefghijklmnopqrstuvwxyz":
                t.translate(text)
        # The request that crossed the limit was the last one sent.
        assert (engine.calls - 1) * cost < 0.02 <= engine.calls * cost
        assert len(no_cap) == 1
        reason, label = no_cap[0]
        assert label == live_spend_service.SESSION_LIMIT_LABEL and "$0.02" in reason

    def test_the_retry_for_a_kept_name_counts_toward_the_limit(self, no_cap):
        from engine_backends.translation_guard import LEFTOVER_SOURCE
        from services import live_spend_service

        class KeepsTheName(_PaidEngine):
            def translate_batch(self, texts, context):
                out = super().translate_batch(texts, context)
                if context.get("check_replies", True):
                    self.last_rejected = {context["line_ids"][0]: LEFTOVER_SOURCE}
                    return [""]
                self.last_rejected = {}
                return out
        engine = KeepsTheName()
        budget = live_spend_service.session_budget(engine, "claude", 1.0)
        guard = live_spend_service.LiveSpendGuard(engine, "claude", lambda *a: None, budget)
        CueTranslator(engine, "zh", spend_guard=guard).translate("a")
        assert engine.calls == 2
        rows = _usage_rows()
        assert len(rows) == 2 and rows[1]["estimated_cost_usd"] > 0
        assert budget._spent == pytest.approx(sum(r["estimated_cost_usd"] for r in rows))


    def test_start_hands_the_limit_to_the_guard(self, live, monkeypatch):
        from engine_backends import engine_registry
        monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 0.0)
        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: _PaidEngine())
        seen = {}
        monkeypatch.setattr(live_translate, "run_live_job",
                            lambda *a, spend_guard=None, **k: seen.update(guard=spend_guard))
        model = next(iter(translate_service.ENGINE_MODEL_DICTS["claude"]))
        assert _terminal(_start(engine="claude", model=model, spend_limit_usd=0.5))
        assert seen["guard"]._budget.limit_usd == 0.5
        assert _terminal(_start(engine="claude", model=model))
        assert seen["guard"]._budget.limit_usd == 2.0
        assert _terminal(_start(engine="claude", model=model, spend_limit_usd=10 ** 6))
        assert seen["guard"]._budget.limit_usd == 100.0
        options = live_service.form_options()
        assert options["defaults"]["spend_limit_usd"] == 2.0 and options["monthly_cap_set"] is False


class TestSpentSoFar:
    """The Live screen's "$X so far" line: counted with or without a session budget, since a monthly
    cap leaves a session without one."""

    def test_a_guard_counts_its_spend_under_a_monthly_cap(self, guard_env):
        engine = _PaidEngine(["ok", "fail", "ok"])
        guard = _guard(engine, guard_env)
        assert guard.session_spend() is None and guard.spent_usd() == 0.0
        t = CueTranslator(engine, "zh", spend_guard=guard)
        t.translate("a")
        t.translate("b")
        t.translate("c")
        costs = [r["estimated_cost_usd"] for r in _usage_rows()]
        assert guard.spent_usd() == pytest.approx(sum(costs)) and guard.spent_usd() > 0

    def test_a_guard_with_a_budget_counts_the_same_figure(self, isolated_db, monkeypatch):
        from services import live_spend_service
        monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 0.0)
        engine = _PaidEngine()
        budget = live_spend_service.session_budget(engine, "claude", 1.0)
        guard = live_spend_service.LiveSpendGuard(engine, "claude", lambda *a: None, budget)
        CueTranslator(engine, "zh", spend_guard=guard).translate("a")
        assert guard.spent_usd() == pytest.approx(guard.session_spend()[0]) and guard.spent_usd() > 0

    @pytest.mark.parametrize("name, model, counted", [
        ("echo", None, False), ("ollama", "qwen3:8b", False), ("ollama", "gemma4:31b-cloud", True)])
    def test_only_a_billed_engine_has_a_figure(self, guard_env, name, model, counted):
        from services import live_spend_service
        engine = _PaidEngine()
        engine.model = model
        guard = live_spend_service.LiveSpendGuard(engine, name, lambda *a: None)
        CueTranslator(engine, "zh", spend_guard=guard).translate("a")
        assert (guard.spent_usd() is not None) is counted

    def test_the_status_sums_cue_and_chat_spend_for_the_starter_only(self, live, monkeypatch):
        from engine_backends import engine_registry
        monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 5.0)
        engine = _PaidEngine()
        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: engine)
        monkeypatch.setattr(live_translate, "run_live_job", lambda job_id, *a, spend_guard=None, **k:
                            CueTranslator(engine, "zh", spend_guard=spend_guard).translate("a"))
        sid = _start(engine="claude", model=next(iter(translate_service.ENGINE_MODEL_DICTS["claude"])))
        assert _terminal(sid)
        cue_cost = _usage_rows()[0]["estimated_cost_usd"]
        assert live_service.get_session(sid)["spent_usd"] == pytest.approx(cue_cost, abs=1e-4)

        class ChatGuard:
            def spent_usd(self):
                return 0.25
        entry = live_service._sessions[sid]
        entry["spend_guards"] = (*entry["spend_guards"], ChatGuard())
        assert live_service.get_session(sid)["spent_usd"] == pytest.approx(cue_cost + 0.25, abs=1e-4)
        entry["owner_user_id"] = 1
        assert live_service.get_session(sid, principal={"user_id": 1})["spent_usd"] is not None
        admin = {"user_id": 3, "is_admin": True, "admin_override": True}
        assert live_service.get_session(sid, principal=admin)["spent_usd"] is None

    def test_a_free_engine_session_has_no_figure(self, live, monkeypatch):
        monkeypatch.setattr(live_translate, "run_live_job", lambda *a, **k: None)
        sid = _start()
        assert _terminal(sid)
        assert live_service.get_session(sid)["spent_usd"] is None
