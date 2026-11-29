"""The port watchdog's restart decisions (installer/port_watchdog.py)."""

import pytest

from installer import port_watchdog as pw

CFG = pw.Config(failures_needed=3, max_restarts_per_hour=2, max_defer_seconds=3600)


def step(state, now, **kw):
    kw = {"api_ok": False, "others_ok": True, "service_running": True, "job_running": False, **kw}
    return pw.decide(state, now, CFG, **kw)


def test_restarts_only_on_the_third_failure_in_a_row():
    s = pw.State()
    assert [step(s, t) for t in (0, 60, 120)] == ["WAIT", "WAIT", "RESTART"]
    assert s.total_restarts == 1 and s.total_failures == 3


def test_an_answer_resets_the_count():
    s = pw.State()
    step(s, 0), step(s, 60)
    assert step(s, 120, api_ok=True) == "OK"
    assert [step(s, 180), step(s, 240)] == ["WAIT", "WAIT"]


def test_stopped_service_is_never_restarted():
    s = pw.State()
    assert [step(s, t, service_running=False) for t in (0, 60, 120, 180)] == ["NOT_RUNNING"] * 4
    assert s.total_restarts == 0 and s.outage_started is None


def test_running_job_defers_while_other_ports_answer_then_gives_up():
    s = pw.State()
    for t in (0, 60):
        step(s, t, job_running=True)
    assert step(s, 120, job_running=True) == "DEFER_JOB"
    assert step(s, 3700, job_running=True) == "RESTART"


def test_running_job_does_not_defer_when_every_port_is_dead():
    s = pw.State()
    for t in (0, 60):
        step(s, t, job_running=True, others_ok=False)
    assert step(s, 120, job_running=True, others_ok=False) == "RESTART"


def test_grace_after_a_restart_then_cap_per_hour():
    s = pw.State()
    for t in (0, 60, 120):
        step(s, t)
    assert step(s, 130) == "WAIT" and s.failures == 0
    for t in (300, 360, 420):
        action = step(s, t)
    assert action == "RESTART"
    for t in (600, 660):
        step(s, t)
    assert step(s, 720) == "CAPPED"
    assert step(s, 3700) == "CAPPED"
    assert step(s, 3721) == "RESTART"


def test_no_restart_while_an_update_runs_or_a_start_is_young():
    s = pw.State()
    assert [step(s, t, updating=True) for t in (0, 60, 120, 180)] == ["UPDATING"] * 4
    # A 4-minute first start, as a new version compiling its .pyc files.
    assert [step(s, 300 + t, started_ago=60 + t) for t in (0, 60, 120, 180)] == ["STARTING"] * 4
    assert s.total_restarts == 0 and s.total_skips == 8
    # Still dead long after it started: the count begins then.
    assert [step(s, 1000 + t, started_ago=600 + t) for t in (0, 60, 120)] == ["WAIT", "WAIT", "RESTART"]


def test_dry_run_logs_and_restarts_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(pw, "port_answers", lambda port: False)
    monkeypatch.setattr(pw, "service_state", lambda: "RUNNING")
    monkeypatch.setattr(pw, "update_in_progress", lambda: False)
    monkeypatch.setattr(pw, "service_started_ago", lambda now: None)
    monkeypatch.setattr(pw, "restart_service", lambda: (_ for _ in ()).throw(AssertionError("restarted")))
    args = pw.argparse.Namespace(data_dir=str(tmp_path), state_dir=str(tmp_path), api_port=8600,
                                 other_ports=[8610], failures=3, max_restarts_per_hour=2,
                                 max_defer_minutes=60, dry_run=True)
    actions = [pw.run_once(args, now=t) for t in (0, 60, 120)]
    assert actions[-1] == "RESTART"
    log = (tmp_path / pw.LOG_NAME).read_text(encoding="utf-8")
    assert "DRY-RUN would restart" in log and "restarts_done=1" in log


def test_recovery_logs_the_time_since_the_first_failure(tmp_path, monkeypatch):
    up = {"api": False}
    monkeypatch.setattr(pw, "port_answers", lambda port: up["api"] if port == 8600 else True)
    monkeypatch.setattr(pw, "service_state", lambda: "RUNNING")
    monkeypatch.setattr(pw, "update_in_progress", lambda: False)
    monkeypatch.setattr(pw, "service_started_ago", lambda now: None)
    args = pw.argparse.Namespace(data_dir=str(tmp_path), state_dir=str(tmp_path), api_port=8600,
                                 other_ports=[8610], failures=3, max_restarts_per_hour=2,
                                 max_defer_minutes=60, dry_run=True)
    pw.run_once(args, now=1000)
    up["api"] = True
    pw.run_once(args, now=1090)
    assert "RECOVERED 90s after the first failed check" in (tmp_path / pw.LOG_NAME).read_text(encoding="utf-8")


def test_job_is_running_reads_recent_rows_only(tmp_path):
    import sqlite3
    (tmp_path / "library").mkdir()
    conn = sqlite3.connect(tmp_path / "library" / "library.db")
    conn.execute("CREATE TABLE job_records (job_id TEXT, status TEXT, updated_at REAL)")
    conn.execute("INSERT INTO job_records VALUES ('a', 'running', 100)")
    conn.commit()
    conn.close()
    assert pw.job_is_running(str(tmp_path), now=100 + 60)
    assert not pw.job_is_running(str(tmp_path), now=100 + pw.JOB_FRESH_SECONDS + 1)
    assert not pw.job_is_running(str(tmp_path / "missing"), now=100)


def test_update_in_progress_reads_state_words(monkeypatch):
    out = {"v": ""}
    monkeypatch.setattr(pw, "_sc", lambda *a: out["v"])
    for text, expected in (("ZUSTAND : 4  RUNNING", True), ("STATE : 3  STOP_PENDING", True),
                           ("STATE : 1  STOPPED", False), ("FAILED 1060: not installed", False)):
        out["v"] = text
        assert pw.update_in_progress() is expected


def _watchdog_args(tmp_path, dry_run=False):
    return pw.argparse.Namespace(data_dir=str(tmp_path), state_dir=str(tmp_path), api_port=8600,
                                 other_ports=[8610], failures=3, max_restarts_per_hour=2,
                                 max_defer_minutes=60, dry_run=dry_run)


def _restart_then_recover(tmp_path, monkeypatch, sent, deliver=True, dry_run=False):
    up = {"api": False}
    monkeypatch.setattr(pw, "port_answers", lambda port: up["api"] if port == 8600 else True)
    monkeypatch.setattr(pw, "service_state", lambda: "RUNNING")
    monkeypatch.setattr(pw, "update_in_progress", lambda: False)
    monkeypatch.setattr(pw, "service_started_ago", lambda now: None)
    monkeypatch.setattr(pw, "restart_service", lambda: "RUNNING")

    def tell(port, at):
        sent.append((port, at))
        return deliver
    monkeypatch.setattr(pw, "tell_app_of_restart", tell)
    args = _watchdog_args(tmp_path, dry_run)
    for t in (1000, 1060, 1120):
        pw.run_once(args, now=t)
    up["api"] = True
    return args


def test_a_restart_is_reported_to_the_app_once_the_port_answers(tmp_path, monkeypatch):
    sent = []
    args = _restart_then_recover(tmp_path, monkeypatch, sent)
    assert sent == []
    pw.run_once(args, now=1180)
    pw.run_once(args, now=1240)
    assert sent == [(8600, 1120)]


def test_an_undelivered_notice_is_retried_then_dropped(tmp_path, monkeypatch):
    sent = []
    args = _restart_then_recover(tmp_path, monkeypatch, sent, deliver=False)
    pw.run_once(args, now=1180)
    pw.run_once(args, now=1240)
    assert len(sent) == 2
    pw.run_once(args, now=1120 + pw.NOTICE_GIVE_UP_SECONDS + 1)
    pw.run_once(args, now=1120 + pw.NOTICE_GIVE_UP_SECONDS + 61)
    assert len(sent) == 2
    assert pw.load_state(str(tmp_path / pw.STATE_NAME)).notice_restart_at is None


def test_a_dry_run_reports_nothing(tmp_path, monkeypatch):
    sent = []
    args = _restart_then_recover(tmp_path, monkeypatch, sent, dry_run=True)
    pw.run_once(args, now=1180)
    assert sent == []


def test_job_is_running_does_not_open_a_database_reached_through_a_link(tmp_path):
    import sqlite3
    real = tmp_path / "real"
    real.mkdir()
    conn = sqlite3.connect(real / "library.db")
    conn.execute("CREATE TABLE job_records (job_id TEXT, status TEXT, updated_at REAL)")
    conn.execute("INSERT INTO job_records VALUES ('a', 'running', 100)")
    conn.commit()
    conn.close()
    data = tmp_path / "data"
    (data / "library").mkdir(parents=True)
    (data / "library" / "library.db").symlink_to(real / "library.db")
    assert not pw.job_is_running(str(data), now=160)


def test_job_is_running_does_not_open_a_database_under_a_linked_folder(tmp_path):
    real = tmp_path / "real"
    (real / "library").mkdir(parents=True)
    data = tmp_path / "data"
    data.symlink_to(real, target_is_directory=True)
    assert not pw.job_is_running(str(data), now=160)
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "library").symlink_to(real / "library", target_is_directory=True)
    assert not pw.job_is_running(str(plain), now=160)


def _db_with_running_job(folder):
    import sqlite3
    (folder / "library").mkdir(parents=True)
    conn = sqlite3.connect(folder / "library" / "library.db")
    conn.execute("CREATE TABLE job_records (job_id TEXT, status TEXT, updated_at REAL)")
    conn.execute("INSERT INTO job_records VALUES ('a', 'running', 100)")
    conn.commit()
    conn.close()


def test_job_is_running_does_not_open_a_database_below_a_linked_parent_folder(tmp_path):
    real = tmp_path / "real"
    _db_with_running_job(real / "data")
    (tmp_path / "linked").symlink_to(real, target_is_directory=True)
    assert pw.job_is_running(str(real / "data"), now=160)
    assert not pw.job_is_running(str(tmp_path / "linked" / "data"), now=160)


def test_job_is_running_reads_the_database_only_while_every_folder_above_is_held(tmp_path, monkeypatch):
    _db_with_running_job(tmp_path / "data")
    events = []
    database = str(tmp_path / "data" / "library" / "library.db")

    def hold(path):
        return pw._HeldFolders(path, is_windows=True,
                               open_held=lambda folder: events.append(("hold", folder)) or folder,
                               close_held=lambda handle: events.append(("release", handle)))
    real_count = pw._count_running
    monkeypatch.setattr(pw, "_count_running", lambda path, now: events.append(("read", path)) or real_count(path, now))
    assert pw.job_is_running(str(tmp_path / "data"), now=160, hold=hold)
    held = [folder for kind, folder in events if kind == "hold"]
    assert held == pw._folders_above(database) and held[-1] == database   # the file too
    kinds = [kind for kind, _ in events]
    assert kinds.index("read") > max(i for i, k in enumerate(kinds) if k == "hold")
    assert kinds.index("release") > kinds.index("read")
    assert kinds.count("release") == len(held)


def test_a_folder_that_cannot_be_held_means_no_database_read_and_nothing_left_held(tmp_path):
    _db_with_running_job(tmp_path / "data")
    released = []

    def open_held(folder):
        if folder == str(tmp_path / "data"):
            raise OSError("sharing violation")
        return folder

    def hold(path):
        return pw._HeldFolders(path, is_windows=True, open_held=open_held,
                               close_held=released.append)
    assert not pw.job_is_running(str(tmp_path / "data"), now=160, hold=hold)
    assert released and all(f != str(tmp_path / "data") for f in released)


def test_a_database_query_that_never_ends_gives_up_and_means_no_job(tmp_path, monkeypatch):
    import sqlite3
    (tmp_path / "library").mkdir()
    conn = sqlite3.connect(tmp_path / "library" / "library.db")
    conn.execute("CREATE TABLE seed (n INTEGER)")
    conn.execute("CREATE VIEW job_records AS WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r) "
                 "SELECT n AS status, n AS updated_at FROM r")
    conn.commit()
    conn.close()
    monkeypatch.setattr(pw, "QUERY_SECONDS", 0.2)
    assert not pw.job_is_running(str(tmp_path), now=160)


class _FakeServices:
    """sc.exe stand-in. With `linked`, an install from before Caddy's dependency
    on the app was cleared: `stop` of the app is refused (1051) while Caddy runs."""

    def __init__(self, caddy_running, linked=False):
        self.state = {pw.SERVICE: "RUNNING", pw.CADDY_SERVICE: "RUNNING" if caddy_running else "STOPPED"}
        self.linked = linked
        self.calls = []

    def __call__(self, *args):
        verb, name = args
        self.calls.append((verb, name))
        if verb == "query":
            return f"STATE : 4  {self.state[name]}"
        if verb == "stop":
            if name == pw.SERVICE and self.linked and self.state[pw.CADDY_SERVICE] == "RUNNING":
                return "FAILED 1051"
            self.state[name] = "STOPPED"
        if verb == "start":
            self.state[name] = "RUNNING"
        return ""


def test_restart_leaves_caddy_serving(monkeypatch):
    fake = _FakeServices(caddy_running=True)
    monkeypatch.setattr(pw, "_sc", fake)
    monkeypatch.setattr(pw.time, "sleep", lambda s: None)
    assert pw.restart_service() == "RUNNING"
    assert [c for c in fake.calls if c[0] != "query"] == [("stop", pw.SERVICE), ("start", pw.SERVICE)]


def test_restart_on_an_install_with_the_old_link_stops_caddy_first_and_starts_it_again(monkeypatch):
    fake = _FakeServices(caddy_running=True, linked=True)
    monkeypatch.setattr(pw, "_sc", fake)
    monkeypatch.setattr(pw.time, "sleep", lambda s: None)
    assert pw.restart_service() == "RUNNING (remote access: RUNNING)"
    acts = [c for c in fake.calls if c[0] != "query"]
    assert acts == [("stop", pw.SERVICE), ("stop", pw.CADDY_SERVICE), ("stop", pw.SERVICE),
                    ("start", pw.SERVICE), ("start", pw.CADDY_SERVICE)]


def test_restart_leaves_a_stopped_caddy_alone(monkeypatch):
    fake = _FakeServices(caddy_running=False)
    monkeypatch.setattr(pw, "_sc", fake)
    monkeypatch.setattr(pw.time, "sleep", lambda s: None)
    pw.restart_service()
    assert [c for c in fake.calls if c[0] != "query"] == [("stop", pw.SERVICE), ("start", pw.SERVICE)]


def test_restart_starts_caddy_again_even_when_the_second_app_stop_fails(monkeypatch):
    fake = _FakeServices(caddy_running=True, linked=True)
    real, stops = fake.__call__, []

    def failing(*args):
        if args == ("stop", pw.SERVICE):
            stops.append(1)
            if len(stops) == 2:
                raise OSError("sc timed out")
        return real(*args)

    monkeypatch.setattr(pw, "_sc", failing)
    monkeypatch.setattr(pw.time, "sleep", lambda s: None)
    with pytest.raises(OSError):
        pw.restart_service()
    assert ("start", pw.CADDY_SERVICE) in fake.calls


def test_a_hung_app_on_a_cleared_install_does_not_stop_caddy(monkeypatch):
    fake = _FakeServices(caddy_running=True)
    real = fake.__call__

    def hung(*args):
        if args == ("stop", pw.SERVICE):
            fake.calls.append(args)
            return ""          # accepted, but the app stays in STOP_PENDING
        return real(*args)

    monkeypatch.setattr(pw, "_sc", hung)
    monkeypatch.setattr(pw.time, "sleep", lambda s: None)
    monkeypatch.setattr(pw.time, "time", iter(range(0, 10000, 30)).__next__)
    pw.restart_service()
    assert ("stop", pw.CADDY_SERVICE) not in fake.calls
