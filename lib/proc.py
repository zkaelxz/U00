"""
lib/proc.py -- the one way to run a long external command whose
output is read (pip, pytest, venv creation, winget).

The child gets its own process group, so a timeout or a cancel kills the
whole tree (job_process_kill.kill_tree), not just the parent. Output is read
on helper threads, so a grandchild that survives the kill and keeps a pipe
open can hold the caller for at most `drain_seconds`, never forever; the
plain subprocess.run(capture_output=True) can, because on Windows it waits
for the pipe again after the kill with no limit.

`cancel` is an optional callable polled about twice a second, so a cancel
lands even while the child prints nothing.

tests/test_static_analysis.py bans capturing subprocess calls elsewhere
except an explicit allow-list of short probes.
"""

import os
import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass

from lib.no_window import NO_WINDOW
from lib.proc_kill import kill_tree

KILL_DRAIN_SECONDS = 5.0
LOW_PRIORITY_NICE = 10
_POLL_SECONDS = 0.5
_EXIT_GRACE_SECONDS = 1.0
# A runaway child must not fill memory: run_captured keeps the newest output.
_CAPTURE_LIMIT_CHARS = 4_000_000
_EOF = object()


_SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|COOKIE|SESSION|AUTH|WEBHOOK|NTFY", re.IGNORECASE)


def secretless_env(drop_prefixes: tuple = ("BAIHE_",), keep: tuple = ()) -> dict:
    """The parent's environment minus anything secret-looking and Baihe's own
    settings, for a child that runs third-party code: API keys set as
    environment variables must not reach it. `keep` names variables that look
    secret by name but carry none (a desktop session address)."""
    return {k: v for k, v in os.environ.items()
            if (k in keep or not _SECRET_ENV.search(k)) and not k.upper().startswith(drop_prefixes)}


def group_kwargs(own_group: bool = True, low_priority: bool = False) -> dict:
    """Popen kwargs that start the child in a process group of its own, so
    kill_tree reaches everything it starts. Windows children never get a
    console window, even without a group of their own. `low_priority` only has
    an effect on Windows, where it is a creation flag (see _lower_priority)."""
    if os.name == "nt":
        return {"creationflags": NO_WINDOW | (subprocess.CREATE_NEW_PROCESS_GROUP if own_group else 0)
                | (subprocess.BELOW_NORMAL_PRIORITY_CLASS if low_priority else 0)}
    return {"start_new_session": True} if own_group else {}


def _lower_priority(pid: int) -> None:
    """POSIX: set from outside, because preexec_fn is not safe in a process
    with threads. The child has only just started, so the threads it makes
    later inherit it."""
    try:
        os.setpriority(os.PRIO_PROCESS, pid, LOW_PRIORITY_NICE)
    except OSError:
        pass     # it already exited


def _child_env(env: dict, utf8_env: bool) -> dict:
    """The output is always decoded as UTF-8, but a child Python on Windows
    writes piped text in the ANSI code page unless told otherwise, which
    corrupts non-ASCII paths (a user name like 张三) the parent parses."""
    base = dict(os.environ if env is None else env)
    if utf8_env:
        base.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    return base


def _events(cmd: list, timeout: float, drain_seconds: float, cancel, merge_stderr: bool,
            cwd, env, warn=None, utf8_env: bool = True, own_group: bool = True,
            on_start=None, poll_seconds: float = _POLL_SECONDS, low_priority: bool = False):
    """Yields ("out" | "err", line) per output line, then
    ("end", {"returncode", "timed_out", "cancelled"}). returncode is None if
    the child could not be reaped."""
    proc = subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE, text=True,
        encoding="utf-8", errors="replace", bufsize=1, cwd=cwd, env=_child_env(env, utf8_env),
        **group_kwargs(own_group, low_priority))
    if low_priority and os.name != "nt":
        _lower_priority(proc.pid)
    if on_start is not None:
        on_start(proc.pid)
    items = queue.Queue()

    def kill():
        # Without a group of its own the child is killed alone on POSIX: killpg on its
        # pid would name no group, and the caller's group kill is what reaches it.
        # Windows' kill_tree walks the tree by parent pid, needing no group, and a
        # venv's python.exe is a launcher that runs the real interpreter as its child.
        kill_tree(proc, warn) if own_group or os.name == "nt" else proc.kill()

    def reader(stream, tag):
        try:
            for line in stream:
                items.put((tag, line))
        except (OSError, ValueError):
            pass
        finally:
            items.put((tag, _EOF))

    streams = [(proc.stdout, "out")] + ([] if merge_stderr else [(proc.stderr, "err")])
    for stream, tag in streams:
        threading.Thread(target=reader, args=(stream, tag), daemon=True,
                         name=f"proc-{tag}").start()
    open_streams = len(streams)

    deadline = time.monotonic() + timeout
    timed_out = cancelled = False
    stop_by = None
    try:
        while open_streams:
            now = time.monotonic()
            if stop_by is None:
                if cancel is not None and cancel():
                    cancelled = True
                elif now >= deadline:
                    timed_out = True
                if cancelled or timed_out:
                    kill()
                    stop_by = now + drain_seconds
                elif proc.poll() is not None:
                    stop_by = now + drain_seconds     # exited; finish reading
            if stop_by is not None and now >= stop_by:
                break
            limit = deadline if stop_by is None else stop_by
            try:
                tag, line = items.get(timeout=max(0.01, min(poll_seconds, limit - now)))
            except queue.Empty:
                continue
            if line is _EOF:
                open_streams -= 1
                continue
            yield tag, line
    finally:
        # Also reached when the caller stops iterating early.
        # A same-group grandchild can outlive the parent and still hold a pipe
        # open; killpg reaches it after the parent is reaped, so callers that
        # clean up afterwards (browser install) don't race with it.
        if open_streams == 0 and proc.poll() is None:
            # Both pipes closed because the child is exiting; the exit may
            # just not be visible yet. Killing it here ran taskkill (a
            # console flash) after a quick probe such as nvidia-smi.
            try:
                proc.wait(timeout=_EXIT_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                pass
        if proc.poll() is None or open_streams:
            kill()
        try:
            returncode = proc.wait(timeout=drain_seconds)
        except subprocess.TimeoutExpired:
            returncode = None
    yield "end", {"returncode": returncode, "timed_out": timed_out, "cancelled": cancelled}


def stream_tree(cmd: list, timeout: float, drain_seconds: float = KILL_DRAIN_SECONDS,
                cwd: str | None = None, env: dict | None = None, cancel=None, warn=None, on_start=None,
                own_group: bool = True, low_priority: bool = False):
    """Yields {"line"} per line of combined stdout/stderr, then
    {"returncode", "timed_out", "cancelled"}. The tree is killed when
    `timeout` passes, when `cancel()` turns true, or when the caller stops
    iterating. `warn(what, exc)` reports a swallowed kill failure (see
    lib.proc_kill.kill_tree). `on_start(pid)` runs once the child has
    started, and must not raise. `own_group=False` is for a caller that is
    itself a kill_whole_tree job worker, as for run_captured; on POSIX only the
    child itself is then killed. `low_priority=True` is for a long run on every
    core (a video encode), so that Live and the page keep the CPU they need."""
    events = _events(cmd, timeout, drain_seconds, cancel, True, cwd, env, warn,
                     on_start=on_start, own_group=own_group, low_priority=low_priority)
    try:
        for tag, payload in events:
            if isinstance(payload, dict):
                yield payload
            else:
                yield {"line": payload.rstrip("\n")}
    finally:
        events.close()      # kills the tree now, not whenever the generator is collected


@dataclass
class CapturedRun:
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool
    cancelled: bool


def run_captured(cmd: list, timeout: float, drain_seconds: float = KILL_DRAIN_SECONDS,
                 cwd: str | None = None, env: dict | None = None, cancel=None, warn=None,
                 utf8_env: bool = True, own_group: bool = True, on_start=None,
                 poll_seconds: float = _POLL_SECONDS) -> CapturedRun:
    """subprocess.run(capture_output=True, text=True) with the tree-kill and
    bounded drain of stream_tree. Does not raise on timeout; check
    `timed_out`. Each stream keeps its newest _CAPTURE_LIMIT_CHARS.
    `utf8_env=False` leaves the child's Python I/O encoding alone.
    `own_group=False` keeps the child in the caller's process group, for a caller that is
    itself a kill_whole_tree job worker: the worker's group is what every kill path signals
    (a child in a group of its own would survive a cancel), and on POSIX it must start
    no grandchildren, since only the child is killed on a timeout there.
    `on_start(pid)` runs once the child has started, and must not raise.
    `poll_seconds` is how often `cancel` is polled while the child is silent."""
    chunks = {"out": [], "err": []}
    sizes = {"out": 0, "err": 0}
    end = None
    for tag, payload in _events(cmd, timeout, drain_seconds, cancel, False, cwd, env, warn,
                                utf8_env, own_group, on_start, poll_seconds):
        if tag == "end":
            end = payload
            continue
        chunks[tag].append(payload)
        sizes[tag] += len(payload)
        while sizes[tag] > _CAPTURE_LIMIT_CHARS and len(chunks[tag]) > 1:
            sizes[tag] -= len(chunks[tag].pop(0))
    if end is None:
        raise RuntimeError("the child's event stream stopped without an end event")
    return CapturedRun(end["returncode"], "".join(chunks["out"]), "".join(chunks["err"]),
                       end["timed_out"], end["cancelled"])
