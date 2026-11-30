"""The port watchdog's outage reporting and pause flag (installer/port_watchdog.py)."""

import os

from installer import port_watchdog as pw

CFG = pw.Config(failures_needed=3)


def step(state, now, **kw):
    kw = {"api_ok": False, "service_running": True, **kw}
    return pw.decide(state, now, CFG, **kw)


def test_reports_down_only_from_the_third_failure_in_a_row():
    s = pw.State()
    assert [step(s, t) for t in (0, 60, 120, 180)] == ["WAIT", "WAIT", "DOWN", "DOWN"]
    assert s.total_failures == 4


def test_an_answer_resets_the_count():
    s = pw.State()
    step(s, 0)
    step(s, 60)
    assert step(s, 120, api_ok=True) == "OK"
    assert [step(s, t) for t in (180, 240)] == ["WAIT", "WAIT"]


def test_stopped_service_is_not_an_outage():
    s = pw.State()
    step(s, 0)
    assert step(s, 60, service_running=False) == "NOT_RUNNING"
    assert s.failures == 0 and s.outage_started is None


def test_no_report_while_an_update_runs_or_a_start_is_young_or_paused():
    s = pw.State()
    assert [step(s, t, updating=True) for t in (0, 60, 120, 180)] == ["UPDATING"] * 4
    # A 4-minute first start, as a new version compiling its .pyc files.
    assert [step(s, 300 + t, started_ago=60 + t) for t in (0, 60, 120, 180)] == ["STARTING"] * 4
    assert [step(s, 600 + t, paused=True) for t in (0, 60, 120)] == ["PAUSED"] * 3
    # Still dead long after it started: the count begins then.
    assert [step(s, 1000 + t, started_ago=600 + t) for t in (0, 60, 120)] == ["WAIT", "WAIT", "DOWN"]


def test_the_pause_flag_expires_after_thirty_minutes(tmp_path):
    flag = tmp_path / pw.PAUSE_FLAG_NAME
    assert not pw.pause_flag_active(str(tmp_path), now=1000)
    flag.write_text("x")
    os.utime(flag, (1000, 1000))
    assert pw.pause_flag_active(str(tmp_path), now=1000 + 1799)
    assert not pw.pause_flag_active(str(tmp_path), now=1000 + 1800)


def _args(tmp_path):
    return pw.argparse.Namespace(state_dir=str(tmp_path), data_dir=str(tmp_path), api_port=8600, failures=3)


def _down(monkeypatch, api=False):
    monkeypatch.setattr(pw, "port_answers", lambda port: api)
    monkeypatch.setattr(pw, "service_state", lambda name=pw.SERVICE: "RUNNING")
    monkeypatch.setattr(pw, "update_in_progress", lambda: False)
    monkeypatch.setattr(pw, "service_started_ago", lambda now: None)
    monkeypatch.setattr(pw, "_sc", lambda *a: (_ for _ in ()).throw(AssertionError("a service was touched")))


def test_an_outage_is_logged_with_the_service_states_and_nothing_is_restarted(tmp_path, monkeypatch):
    _down(monkeypatch)
    actions = [pw.run_once(_args(tmp_path), now=t) for t in (0, 60, 120)]
    assert actions[-1] == "DOWN"
    log = (tmp_path / pw.LOG_NAME).read_text(encoding="utf-8")
    assert "DOWN: BaiheStudio is RUNNING and BaiheCaddy is RUNNING" in log
    assert not hasattr(pw, "restart_service")


def test_a_pause_flag_keeps_an_outage_from_being_reported(tmp_path, monkeypatch):
    _down(monkeypatch)
    (tmp_path / pw.PAUSE_FLAG_NAME).write_text("x")
    now = os.path.getmtime(tmp_path / pw.PAUSE_FLAG_NAME)
    assert [pw.run_once(_args(tmp_path), now=now + t) for t in (0, 60, 120)] == ["PAUSED"] * 3
    # Expired flag: reporting resumes.
    assert [pw.run_once(_args(tmp_path), now=now + 2000 + t) for t in (0, 60, 120)][-1] == "DOWN"


def test_recovery_logs_the_time_since_the_first_failure(tmp_path, monkeypatch):
    _down(monkeypatch)
    pw.run_once(_args(tmp_path), now=1000)
    monkeypatch.setattr(pw, "port_answers", lambda port: True)
    pw.run_once(_args(tmp_path), now=1090)
    assert "RECOVERED 90s after the first failed check" in (tmp_path / pw.LOG_NAME).read_text(encoding="utf-8")


def test_a_task_registered_by_an_earlier_setup_still_starts(tmp_path, monkeypatch):
    _down(monkeypatch, api=True)
    assert pw.main(["--data-dir", "x", "--state-dir", str(tmp_path), "--api-port", "8600", "--dry-run"]) == 0


def test_update_in_progress_reads_state_words(monkeypatch):
    out = {"v": ""}
    monkeypatch.setattr(pw, "_sc", lambda *a: out["v"])
    for text, expected in (("ZUSTAND : 4  RUNNING", True), ("STATE : 3  STOP_PENDING", True),
                           ("STATE : 1  STOPPED", False), ("FAILED 1060: not installed", False)):
        out["v"] = text
        assert pw.update_in_progress() is expected


URL = "https://discord.com/api/webhooks/123456789012/" + "a" * 30


def _env(tmp_path, line):
    (tmp_path / ".env").write_text(line + "\n", encoding="utf-8")


def test_webhook_url_takes_only_a_discord_webhook_address(tmp_path):
    _env(tmp_path, f'BAIHE_DISCORD_WEBHOOK_URL="{URL}"')
    assert pw.webhook_url(str(tmp_path)) == URL
    for bad in ("https://example.com/api/webhooks/123456789012/" + "a" * 30,
                "http://discord.com/api/webhooks/123456789012/" + "a" * 30,
                URL + "?x=1", "https://[x/api/webhooks/123456789012/" + "a" * 30,
                "https://discord.com:99999/api/webhooks/123456789012/" + "a" * 30, "https://u:p@discord.com/api/webhooks/123456789012/" + "a" * 30):
        _env(tmp_path, f"BAIHE_DISCORD_WEBHOOK_URL={bad}")
        assert pw.webhook_url(str(tmp_path)) is None
    assert pw.webhook_url(str(tmp_path / "missing")) is None


def test_webhook_url_ignores_an_env_file_that_is_a_link(tmp_path):
    real = tmp_path / "real.env"
    real.write_text(f"BAIHE_DISCORD_WEBHOOK_URL={URL}\n")
    (tmp_path / "data").mkdir()
    try:
        (tmp_path / "data" / ".env").symlink_to(real)
    except OSError:
        return
    assert pw.webhook_url(str(tmp_path / "data")) is None


def test_an_outage_posts_one_discord_alert_and_recovery_rearms_it(tmp_path, monkeypatch):
    _down(monkeypatch)
    _env(tmp_path, f"BAIHE_DISCORD_WEBHOOK_URL={URL}")
    sent = []
    monkeypatch.setattr(pw, "send_alert", lambda url, text: sent.append((url, text)) or True)
    for t in (0, 60, 120, 180, 240):
        pw.run_once(_args(tmp_path), now=t)
    assert len(sent) == 1 and sent[0][0] == URL and "Nothing was restarted" in sent[0][1]
    monkeypatch.setattr(pw, "port_answers", lambda port: True)
    pw.run_once(_args(tmp_path), now=300)
    monkeypatch.setattr(pw, "port_answers", lambda port: False)
    for t in (360, 420, 480):
        pw.run_once(_args(tmp_path), now=t)
    assert len(sent) == 2


def test_an_undelivered_alert_is_retried_next_minute(tmp_path, monkeypatch):
    _down(monkeypatch)
    _env(tmp_path, f"BAIHE_DISCORD_WEBHOOK_URL={URL}")
    results = iter([False, True])
    calls = []
    monkeypatch.setattr(pw, "send_alert", lambda url, text: calls.append(1) or next(results))
    for t in (0, 60, 120, 180, 240):
        pw.run_once(_args(tmp_path), now=t)
    assert len(calls) == 2
