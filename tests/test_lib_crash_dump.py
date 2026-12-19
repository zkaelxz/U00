import os
import subprocess
import sys
import textwrap
import time

import pytest

from lib import crash_dump


@pytest.fixture(autouse=True)
def _fresh_crash_dump(monkeypatch):
    # enable() keeps one file per process, so an earlier test (or app start) in this pytest
    # process would otherwise decide what enable() returns here.
    monkeypatch.setattr(crash_dump, "_open_file", None)


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_a_crashing_process_leaves_its_stack_in_the_file(tmp_path):
    script = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {ROOT!r})
        from lib import crash_dump
        crash_dump.enable({str(tmp_path)!r}, "probe")
        import faulthandler; faulthandler._sigsegv()
    """)
    proc = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, timeout=60)
    assert proc.returncode != 0
    files = list(tmp_path.glob("crash-probe-*.log"))
    assert len(files) == 1
    assert "Fatal Python error" in files[0].read_text()


def test_a_clean_exit_leaves_no_file(tmp_path):
    script = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {ROOT!r})
        from lib import crash_dump
        crash_dump.enable({str(tmp_path)!r}, "clean")
    """)
    subprocess.run([sys.executable, "-I", "-c", script], check=True, timeout=60)
    assert list(tmp_path.glob("crash-*.log")) == []


def test_old_files_are_pruned_and_a_fresh_one_kept(tmp_path):
    old_empty = tmp_path / "crash-x-4194901.log"
    old_empty.write_text("")
    old_full = tmp_path / "crash-x-4194902.log"
    old_full.write_text("stack")
    fresh_full = tmp_path / "crash-x-4194903.log"
    fresh_full.write_text("stack")
    day = 24 * 3600
    os.utime(old_empty, (time.time() - 2 * day,) * 2)
    os.utime(old_full, (time.time() - 40 * day,) * 2)
    crash_dump._prune(str(tmp_path))
    assert not old_empty.exists() and not old_full.exists() and fresh_full.exists()


def test_an_empty_file_of_a_running_process_is_kept(tmp_path):
    mine = tmp_path / f"crash-x-{os.getpid()}.log"
    mine.write_text("")
    os.utime(mine, (time.time() - 3 * 24 * 3600,) * 2)
    crash_dump._prune(str(tmp_path))
    assert mine.exists()


def test_an_unwritable_folder_returns_none(tmp_path, monkeypatch):
    # An earlier test in the same worker may have started the app, which enables the dump for the process.
    monkeypatch.setattr(crash_dump, "_open_file", None)
    blocker = tmp_path / "file"
    blocker.write_text("")
    assert crash_dump.enable(str(blocker / "sub"), "x") is None
    assert crash_dump._open_file is None
