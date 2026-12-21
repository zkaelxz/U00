"""Temp folders Baihe must not leave behind: the legacy-prefix sweep of the
system temp, Playwright's driver temp folder, and "Clean temp files now"."""

import os
import sys
import time
import types

import pytest

import background_jobs
from jobs import job_launch, job_table
import db
from sources import page_fetch
from sources import page_fetch_profile
from sources import page_fetch_guard
import storage
from jobs import gpu_slots
from services import temp_cleanup_service
from lib.errors import ConflictError

DAY = 86400


def _make(path, age=2 * DAY, size=0):
    os.makedirs(path)
    if size:
        with open(os.path.join(path, "f.bin"), "wb") as fh:
            fh.write(b"x" * size)
    t = time.time() - age
    os.utime(path, (t, t))
    return path


# --- legacy folders in the system temp ------------------------------------

def test_legacy_sweep_removes_only_stale_own_prefix_folders(tmp_path):
    root = tmp_path / "systemtemp"
    root.mkdir()
    stale = _make(str(root / "baihe_live_abc123"))
    fresh = _make(str(root / "baihe_live_fresh"), age=60)
    foreign = [_make(str(root / n)) for n in
               ("playwright_chromiumdev_profile-XyZ", "playwright-artifacts-1", "tmpab12cd", "other_live_x")]
    assert storage.sweep_legacy_system_temp(system_temp=str(root)) == 1
    assert not os.path.exists(stale)
    assert os.path.isdir(fresh)
    assert all(os.path.isdir(p) for p in foreign)


def test_legacy_sweep_leaves_links_and_what_they_point_at(tmp_path):
    root = tmp_path / "systemtemp"
    root.mkdir()
    target = _make(str(tmp_path / "precious"), size=10)
    link = root / "baihe_live_link"
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    t = time.time() - 3 * DAY
    os.utime(link, (t, t), follow_symlinks=False)
    assert storage.sweep_legacy_system_temp(system_temp=str(root)) == 0
    assert os.path.islink(link)
    assert os.path.exists(os.path.join(target, "f.bin"))


def test_legacy_sweep_ignores_plain_files(tmp_path):
    root = tmp_path / "systemtemp"
    root.mkdir()
    f = root / "baihe_live_file"
    f.write_text("x")
    t = time.time() - 3 * DAY
    os.utime(f, (t, t))
    assert storage.sweep_legacy_system_temp(system_temp=str(root)) == 0
    assert f.exists()


def test_legacy_sweep_respects_the_removal_cap(tmp_path, monkeypatch):
    root = tmp_path / "systemtemp"
    root.mkdir()
    for i in range(5):
        _make(str(root / f"baihe_live_{i}"))
    monkeypatch.setattr(storage, "SWEEP_MAX_REMOVED", 2)
    assert storage.sweep_legacy_system_temp(system_temp=str(root)) == 2
    assert len(os.listdir(root)) == 3


def test_legacy_sweep_respects_the_examined_cap(tmp_path, monkeypatch):
    root = tmp_path / "systemtemp"
    root.mkdir()
    for i in range(6):
        _make(str(root / f"baihe_live_{i}"))
    monkeypatch.setattr(storage, "SWEEP_MAX_EXAMINED", 3)
    assert storage.sweep_legacy_system_temp(system_temp=str(root)) == 3


def test_legacy_sweep_stops_at_the_time_budget(tmp_path, monkeypatch):
    root = tmp_path / "systemtemp"
    root.mkdir()
    _make(str(root / "baihe_live_a"))
    monkeypatch.setattr(storage, "SWEEP_MAX_SECONDS", -1.0)
    assert storage.sweep_legacy_system_temp(system_temp=str(root)) == 0


def test_legacy_sweep_is_silent_when_the_folder_is_unreadable(tmp_path):
    assert storage.sweep_legacy_system_temp(system_temp=str(tmp_path / "missing")) == 0


def test_legacy_sweep_survives_a_delete_error(tmp_path, monkeypatch):
    root = tmp_path / "systemtemp"
    root.mkdir()
    _make(str(root / "baihe_live_a"))

    def locked(path):
        raise PermissionError("in use")

    monkeypatch.setattr(storage.shutil, "rmtree", locked)
    assert storage.sweep_legacy_system_temp(system_temp=str(root)) == 0


# --- library temp: held folders and live jobs -----------------------------

def test_held_workdir_is_not_swept(isolated_db):
    with storage.job_workdir("signin") as path:
        os.utime(path, (0, 0))
        assert storage.sweep_library_temp(max_age=0)["removed"] == 0
        assert os.path.isdir(path)
    assert not os.path.exists(path)


def test_held_workdir_survives_a_differently_spelled_library_root(isolated_db, monkeypatch):
    # A hand-edited portable marker can give the root other separators/case
    # than mkdtemp's return value.
    with storage.job_workdir("signin") as path:
        os.utime(path, (0, 0))
        alt = db.LIBRARY_DIR
        monkeypatch.setattr(db, "LIBRARY_DIR", os.path.join(alt, "sub", "..") + os.sep)
        assert storage.sweep_library_temp(max_age=0)["removed"] == 0
        assert os.path.isdir(path)


def test_holding_protects_a_folder_without_removing_it(isolated_db):
    path = _make(os.path.join(storage.temp_root(), "live_x~1"))
    with storage.holding(path):
        assert storage.sweep_library_temp(max_age=0)["removed"] == 0
    assert os.path.isdir(path)
    assert not os.path.exists(os.path.join(path, storage.HOLD_MARKER))
    assert storage.sweep_library_temp(max_age=0)["removed"] == 1


def test_folder_marked_by_a_live_other_process_is_kept(isolated_db, monkeypatch):
    path = _make(os.path.join(storage.temp_root(), "other~1"))
    with open(os.path.join(path, storage.HOLD_MARKER), "w") as fh:
        fh.write("424242")
    alive = {"v": True}
    monkeypatch.setattr(background_jobs, "owner_process_alive", lambda pid: alive["v"])
    assert storage.sweep_library_temp(max_age=0)["removed"] == 0
    alive["v"] = False
    assert storage.sweep_library_temp(max_age=0)["removed"] == 1


def test_scanlate_import_staging_is_held_for_the_whole_import(isolated_db, monkeypatch):
    from services import scanlate_pages_service as sps
    seen = {}

    def commit(drama_id, staged):
        seen["removed"] = storage.sweep_library_temp(max_age=0)["removed"]
        seen["dirs"] = [d for d in os.listdir(storage.temp_root())]
        raise RuntimeError("stop")

    monkeypatch.setattr(sps, "require_drama", lambda _id: None)
    monkeypatch.setattr(sps, "_commit_pages", commit)
    png = (b"\x89PNG\r\n\x1a\n" + b"\0" * 64)

    def stage(raw, staging, tag, slice_strips):
        out = os.path.join(staging, tag + ".png")
        with open(out, "wb") as fh:
            fh.write(b"x")
        return [out]

    monkeypatch.setattr(sps, "_stage_image", stage)
    import io
    with pytest.raises(RuntimeError):
        sps.add_page_images(1, [("a.png", io.BytesIO(png))])
    assert seen["removed"] == 0 and seen["dirs"]
    assert os.listdir(storage.temp_root()) == []


def test_sweep_measures_freed_bytes_on_request(isolated_db):
    _make(os.path.join(storage.temp_root(), "gone~1"), size=2048)
    result = storage.sweep_library_temp(max_age=0, measure=True)
    assert result == {"removed": 1, "freed_bytes": 2048}


# --- Playwright --------------------------------------------------------------

@pytest.fixture
def fake_transport(monkeypatch):
    """A stand-in for playwright._impl._transport so the driver env hook runs."""
    seen = []
    mod = types.ModuleType("playwright._impl._transport")
    mod.get_driver_env = lambda: {"KEEP": "1"}
    pkg = types.ModuleType("playwright")
    impl = types.ModuleType("playwright._impl")
    impl._transport = mod
    pkg._impl = impl
    monkeypatch.setitem(sys.modules, "playwright", pkg)
    monkeypatch.setitem(sys.modules, "playwright._impl", impl)
    monkeypatch.setitem(sys.modules, "playwright._impl._transport", mod)
    return mod, seen


def _fake_sync_playwright(mod, log):
    class _P:
        def __enter__(self):
            log.append(("start", mod.get_driver_env()))
            return self

        def __exit__(self, *a):
            log.append(("stop", None))
            return False

        def start(self):
            log.append(("start", mod.get_driver_env()))
            return self

        def stop(self):
            log.append(("stop", None))

    return lambda: _P()


def test_driver_gets_a_private_temp_and_the_server_environment_is_untouched(isolated_db, fake_transport):
    mod, _ = fake_transport
    original = mod.get_driver_env
    before = dict(os.environ)
    log = []
    with storage.playwright_session(_fake_sync_playwright(mod, log)):
        env = log[0][1]
        work = env["TMPDIR"]
        assert env["TEMP"] == env["TMP"] == work
        assert env["KEEP"] == "1"
        assert os.path.dirname(work) == storage.temp_root()
        assert os.path.isdir(work)
        assert os.environ.get("TMPDIR") != work
    assert not os.path.exists(work)
    assert mod.get_driver_env is original
    assert dict(os.environ) == before


def test_driver_stops_and_folder_goes_when_the_body_raises(isolated_db, fake_transport):
    mod, _ = fake_transport
    log = []
    with pytest.raises(RuntimeError):
        with storage.playwright_session(_fake_sync_playwright(mod, log)):
            work = log[0][1]["TMPDIR"]
            raise RuntimeError("page crashed")
    assert log[-1][0] == "stop"
    assert not os.path.exists(work)
    assert os.listdir(storage.temp_root()) == []


def test_driver_start_failure_removes_the_folder(isolated_db, fake_transport):
    mod, _ = fake_transport

    class _Bad:
        def __enter__(self):
            raise RuntimeError("no driver")

        def __exit__(self, *a):
            return False

    with pytest.raises(RuntimeError):
        with storage.playwright_session(lambda: _Bad()):
            pass
    assert os.listdir(storage.temp_root()) == []
    assert mod.get_driver_env() == {"KEEP": "1"}


def test_without_the_driver_hook_a_launch_still_works(isolated_db, monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright", None)
    ran = []

    class _P:
        def __enter__(self):
            ran.append(1)
            return self

        def __exit__(self, *a):
            return False

    with storage.playwright_session(lambda: _P()):
        pass
    assert ran == [1]


class _Browser:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def test_page_fetch_closes_the_browser_and_driver_when_the_page_fails(isolated_db, fake_transport, monkeypatch):
    mod, _ = fake_transport
    log, browsers = [], []
    class _Chromium:
        def launch(self, **kw):
            b = _Browser()
            browsers.append(b)
            return b

    class _Proxy:
        proxied = 1

        def launch_kwargs(self):
            return {}

        def stop(self):
            pass

    monkeypatch.setattr(page_fetch_guard, "_PinningProxy", _Proxy)
    monkeypatch.setattr(page_fetch, "_guarded_page", lambda b: (_ for _ in ()).throw(RuntimeError("boom")))
    class _Play:
        chromium = _Chromium()

        def __enter__(self):
            log.append(("start", mod.get_driver_env()))
            return self

        def __exit__(self, *a):
            log.append(("stop", None))
            return False

    monkeypatch.setattr(page_fetch, "_require_playwright", lambda: (lambda: _Play()))
    with pytest.raises(RuntimeError):
        page_fetch.fetch_rendered("https://public.example/", wait_ms=0)
    assert browsers and all(b.closed for b in browsers)
    assert log[-1][0] == "stop"
    assert os.listdir(storage.temp_root()) == []


def test_persistent_launch_frees_its_folder_on_close_and_on_failure(isolated_db, fake_transport, monkeypatch):
    mod, _ = fake_transport
    log = []

    class _Ctx:
        closed = False

        def close(self):
            self.closed = True

    ctx = _Ctx()

    class _Play:
        def __init__(self):
            self.chromium = types.SimpleNamespace(launch_persistent_context=lambda *a, **k: ctx)

        def start(self):
            log.append(("start", mod.get_driver_env()))
            return self

        def stop(self):
            log.append(("stop", None))

    class _Proxy:
        def launch_kwargs(self):
            return {}

        def stop(self):
            pass

    monkeypatch.setattr(page_fetch_profile, "_require_playwright", lambda: (lambda: _Play()))
    monkeypatch.setattr(page_fetch_profile, "_PinningProxy", _Proxy)
    pw, context = page_fetch_profile._launch_persistent(str(isolated_db), True)
    work = log[0][1]["TMPDIR"]
    assert os.path.isdir(work)
    page_fetch_profile._shut(pw, context)
    assert ctx.closed and log[-1][0] == "stop" and not os.path.exists(work)

    log.clear()

    def refuse(*a, **k):
        raise RuntimeError("no browser")

    monkeypatch.setattr(page_fetch_profile, "_launch_chromium", refuse)
    with pytest.raises(RuntimeError):
        page_fetch_profile._launch_persistent(str(isolated_db), True)
    assert log[-1][0] == "stop"
    assert os.listdir(storage.temp_root()) == []


# --- Clean temp files now --------------------------------------------------

def test_clean_now_removes_everything_and_reports_counts_only(isolated_db):
    root = storage.temp_root()
    _make(os.path.join(root, "a~1"), age=10, size=1024 * 1024)
    open(os.path.join(root, "b~2.part"), "wb").write(b"y" * 1024 * 1024)
    result = temp_cleanup_service.clean_now()
    assert result == {"removed": 2, "freed_mb": 2.0}
    assert os.listdir(root) == []


def test_clean_now_refuses_while_a_job_runs(isolated_db):
    keep = _make(os.path.join(storage.temp_root(), "job_1~x"), age=10)
    with job_table._lock:
        job_table._jobs["job_1"] = {"status": "running"}
    try:
        with pytest.raises(ConflictError):
            temp_cleanup_service.clean_now()
    finally:
        with job_table._lock:
            job_table._jobs.pop("job_1", None)
    assert os.path.isdir(keep)
    assert job_launch.acquire_exclusive("probe")   # the hold was released
    job_launch.release_exclusive()


def test_clean_now_refuses_while_the_gpu_lock_is_held(isolated_db, monkeypatch):
    monkeypatch.setattr(gpu_slots, "status", lambda: ("cli", 1))
    with pytest.raises(ConflictError):
        temp_cleanup_service.clean_now()


# --- job processes left running by a server that died -----------------------

linux_pidfd = pytest.mark.skipif(not (os.path.isdir("/proc/self") and hasattr(os, "pidfd_open")),
                                 reason="identity checks and race-free kill need /proc and pidfd")


def _sleeper():
    import subprocess
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                            start_new_session=True)


def _dead_pid():
    import subprocess
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _running(proc):
    return proc.poll() is None


def _orphan_folder(job_id, owner_pid, child=None):
    """A work folder as a dead (or live) server leaves it: its hold marker
    names `owner_pid` and, with `child`, a note for that process."""
    path = storage.new_workdir(job_id)
    if child is not None:
        with storage.holding(path):
            assert storage.record_job_child(job_id, child.pid) == 1
    with open(os.path.join(path, storage.HOLD_MARKER), "w") as fh:
        fh.write(str(owner_pid))
    with open(os.path.join(path, "out.mp4"), "wb") as fh:
        fh.write(b"x" * 100)
    return path


@pytest.fixture
def sleepers():
    procs = []
    yield lambda: procs.append(_sleeper()) or procs[-1]
    for proc in procs:
        if _running(proc):
            proc.kill()
        proc.wait()


@linux_pidfd
def test_a_dead_servers_export_child_is_stopped_and_its_folder_removed(isolated_db, sleepers):
    child = sleepers()
    path = _orphan_folder("burned_video_1", _dead_pid(), child)
    assert storage.stop_orphaned_job_children() == {"stopped": 1, "removed": 1}
    assert child.wait(timeout=5) is not None
    assert not os.path.exists(path)


@linux_pidfd
def test_a_reused_child_pid_is_not_killed(isolated_db, sleepers, tmp_path):
    # The noted pid now belongs to another process: its start time differs.
    other = sleepers()
    path = _orphan_folder("burned_video_1", _dead_pid(), other)
    note = os.path.join(path, f"{storage.CHILD_MARKER_PREFIX}{other.pid}")
    with open(note) as fh:
        text = fh.read()
    with open(note, "w") as fh:
        fh.write(text.replace('"start": "', '"start": "0'))
    assert storage.stop_orphaned_job_children() == {"stopped": 0, "removed": 1}
    time.sleep(0.2)
    assert _running(other)


@linux_pidfd
def test_an_owner_pid_alive_as_another_process_leaves_everything(isolated_db, sleepers):
    # The hold marker's pid was reused by an unrelated live process, so the
    # folder can't be shown to be orphaned: nothing is killed or removed.
    unrelated, child = sleepers(), sleepers()
    path = _orphan_folder("burned_video_1", unrelated.pid, child)
    assert storage.stop_orphaned_job_children() == {"stopped": 0, "removed": 0}
    time.sleep(0.2)
    assert _running(unrelated) and _running(child)
    assert os.path.isfile(os.path.join(path, "out.mp4"))


@linux_pidfd
def test_a_live_owner_keeps_its_child_and_folder(isolated_db, sleepers):
    child = sleepers()
    path = _orphan_folder("burned_video_1", os.getppid(), child)
    assert storage.stop_orphaned_job_children() == {"stopped": 0, "removed": 0}
    assert _running(child)
    assert os.path.isdir(path)


def test_our_own_pid_in_a_marker_is_never_treated_as_dead(isolated_db):
    path = _orphan_folder("burned_video_1", os.getpid())
    assert storage.stop_orphaned_job_children() == {"stopped": 0, "removed": 0}
    assert os.path.isdir(path)


def test_a_link_in_tmp_to_an_outside_folder_is_ignored(isolated_db, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / storage.HOLD_MARKER).write_text(str(_dead_pid()))
    (outside / "precious.bin").write_bytes(b"x")
    try:
        os.symlink(outside, os.path.join(storage.temp_root(), "burned_video_1~link"),
                   target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert storage.stop_orphaned_job_children() == {"stopped": 0, "removed": 0}
    assert (outside / "precious.bin").exists()


def test_a_hold_marker_that_is_a_link_is_ignored(isolated_db, tmp_path):
    target = tmp_path / "elsewhere"
    target.write_text(str(_dead_pid()))
    path = storage.new_workdir("burned_video_1")
    try:
        os.symlink(target, os.path.join(path, storage.HOLD_MARKER))
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert storage.stop_orphaned_job_children() == {"stopped": 0, "removed": 0}
    assert os.path.isdir(path) and target.exists()


def test_a_folder_without_a_hold_marker_is_left_to_the_age_sweep(isolated_db):
    path = storage.new_workdir("burned_video_1")
    assert storage.stop_orphaned_job_children() == {"stopped": 0, "removed": 0}
    assert os.path.isdir(path)


def test_an_unreadable_child_note_keeps_the_folder(isolated_db):
    path = _orphan_folder("burned_video_1", _dead_pid())
    with open(os.path.join(path, f"{storage.CHILD_MARKER_PREFIX}123"), "w") as fh:
        fh.write("{not json")
    assert storage.stop_orphaned_job_children() == {"stopped": 0, "removed": 0}
    assert os.path.isdir(path)


def test_a_child_that_cannot_be_checked_keeps_the_folder(isolated_db, monkeypatch):
    from lib import proc_kill
    path = _orphan_folder("burned_video_1", _dead_pid())
    with open(os.path.join(path, f"{storage.CHILD_MARKER_PREFIX}123"), "w") as fh:
        fh.write('{"pid": 123, "identity": {"start": "1", "cmd": "x"}}')
    monkeypatch.setattr(proc_kill, "stop_if_same", lambda pid, identity: "kept")
    assert storage.stop_orphaned_job_children() == {"stopped": 0, "removed": 0}
    assert os.path.isdir(path)


@linux_pidfd
def test_run_cancellable_notes_its_child_in_the_jobs_work_folder(isolated_db):
    import json
    seen = {}
    with storage.job_workdir("burned_video_7") as path:
        background_jobs.run_cancellable(
            "burned_video_7", [sys.executable, "-c", "import time; time.sleep(0.5)"], cwd=path)
        seen["notes"] = [n for n in os.listdir(path)
                         if n.startswith(storage.CHILD_MARKER_PREFIX)]
        with open(os.path.join(path, seen["notes"][0])) as fh:
            seen["note"] = json.load(fh)
    assert len(seen["notes"]) == 1
    assert set(seen["note"]["identity"]) == {"start", "cmd"}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this platform")
@pytest.mark.parametrize("which", ["hold", "note"])
def test_a_fifo_in_place_of_a_marker_does_not_hang_the_sweep(isolated_db, which):
    import threading
    path = _orphan_folder("burned_video_1", _dead_pid())
    if which == "hold":
        os.remove(os.path.join(path, storage.HOLD_MARKER))
        os.mkfifo(os.path.join(path, storage.HOLD_MARKER))
    else:
        os.mkfifo(os.path.join(path, f"{storage.CHILD_MARKER_PREFIX}123"))
    result = {}
    worker = threading.Thread(target=lambda: result.update(storage.stop_orphaned_job_children()),
                              daemon=True)
    worker.start()
    worker.join(10)
    assert not worker.is_alive(), "the sweep blocked on a FIFO"
    assert result == {"stopped": 0, "removed": 0}
    assert os.path.isdir(path)


@pytest.mark.parametrize("note", ['{"pid": Infinity, "identity": {}}',
                                  '{"pid": 1099511627776, "identity": {}}',
                                  '{"pid": -5, "identity": {}}'])
def test_an_out_of_range_note_keeps_its_folder_and_the_sweep_goes_on(isolated_db, note):
    bad = _orphan_folder("burned_video_1", _dead_pid())
    with open(os.path.join(bad, f"{storage.CHILD_MARKER_PREFIX}1"), "w") as fh:
        fh.write(note)
    other = _orphan_folder("burned_video_2", _dead_pid())
    assert storage.stop_orphaned_job_children() == {"stopped": 0, "removed": 1}
    assert os.path.isdir(bad) and not os.path.exists(other)


def test_an_out_of_range_hold_marker_is_ignored(isolated_db):
    path = _orphan_folder("burned_video_1", 2**40)
    assert storage.stop_orphaned_job_children() == {"stopped": 0, "removed": 0}
    assert os.path.isdir(path)


def test_a_live_jobs_folder_is_untouched(isolated_db, monkeypatch):
    path = _orphan_folder("burned_video_1", _dead_pid())
    monkeypatch.setattr(background_jobs, "active_job_ids", lambda: ["burned_video_1"])
    assert storage.stop_orphaned_job_children() == {"stopped": 0, "removed": 0}
    assert os.path.isdir(path)


def test_a_folder_this_process_holds_is_untouched(isolated_db):
    path = storage.new_workdir("burned_video_1")
    with storage.holding(path):
        with open(os.path.join(path, storage.HOLD_MARKER), "w") as fh:
            fh.write(str(_dead_pid()))
        assert storage.stop_orphaned_job_children() == {"stopped": 0, "removed": 0}
        assert os.path.isdir(path)


def test_a_note_is_never_written_through_an_existing_file(isolated_db, tmp_path):
    target = tmp_path / "elsewhere"
    target.write_text("keep")
    with storage.job_workdir("burned_video_1") as path:
        try:
            os.symlink(target, os.path.join(path, f"{storage.CHILD_MARKER_PREFIX}{os.getpid()}"))
        except (OSError, NotImplementedError):
            pytest.skip("symlinks unavailable")
        storage.record_job_child("burned_video_1", os.getpid())
    assert target.read_text() == "keep"


def test_legacy_sweep_removes_stale_own_prefix_files_only(tmp_path):
    root = tmp_path / "systemtemp"
    root.mkdir()
    names = ("baihe_tmp_old.wav", "baihe_page_old.png", "other_old.wav")
    t = time.time() - 2 * DAY
    for name in names:
        (root / name).write_bytes(b"x")
        os.utime(root / name, (t, t))
    (root / "baihe_tmp_fresh.wav").write_bytes(b"x")
    assert storage.sweep_legacy_system_temp(system_temp=str(root)) == 2
    assert sorted(os.listdir(root)) == ["baihe_tmp_fresh.wav", "other_old.wav"]


def test_scratch_env_points_temp_at_a_folder_removed_afterwards():
    with storage.scratch_env("pip-test") as env:
        folder = env["TEMP"]
        assert env["TMP"] == env["TMPDIR"] == folder
        assert os.path.isdir(folder)
    assert not os.path.exists(folder)


def test_test_suite_sweep_removes_only_old_baihe_test_dirs(tmp_path):
    from tests.conftest import sweep_stale_test_dirs
    old_dir = tmp_path / "baihe_test_old"
    fresh_dir = tmp_path / "baihe_test_fresh"
    app_file = tmp_path / "baihe_tmp_old.wav"
    other_dir = tmp_path / "unrelated_old"
    for d in (old_dir, fresh_dir, other_dir):
        d.mkdir()
    (old_dir / "library.db").write_bytes(b"x")
    app_file.write_bytes(b"x")
    stale = time.time() - 3 * 3600
    for p in (old_dir, app_file, other_dir):
        os.utime(p, (stale, stale))

    sweep_stale_test_dirs(str(tmp_path))

    assert sorted(os.listdir(tmp_path)) == ["baihe_test_fresh", "baihe_tmp_old.wav", "unrelated_old"]


def test_rmtree_retrying_removes_read_only_files(tmp_path):
    from tests.conftest import rmtree_retrying
    folder = tmp_path / "ro"
    folder.mkdir()
    f = folder / "model.bin"
    f.write_bytes(b"x")
    os.chmod(f, 0o444)
    rmtree_retrying(str(folder))
    assert not folder.exists()


def test_legacy_sweep_removes_stale_torch_pins_and_assistant_test_folders(tmp_path):
    t = time.time() - 2 * DAY
    (tmp_path / "baihe-torch-pins-abc.txt").write_text("x")
    (tmp_path / "baihe_assistant_tests_abc").mkdir()
    (tmp_path / "other.txt").write_text("x")
    for name in ("baihe-torch-pins-abc.txt", "baihe_assistant_tests_abc"):
        os.utime(tmp_path / name, (t, t))
    assert storage.sweep_legacy_system_temp(system_temp=str(tmp_path)) == 2
    assert os.listdir(tmp_path) == ["other.txt"]
