"""Runs one command in the heavy-job line: `python tools/heavy_wait.py --name run-x --need-gb 8 -- <command>`.

Waits until no other heavy job runs and enough RAM is free, runs the command,
then frees the line. The line is a folder (--line-dir, or BAIHE_HEAVY_LINE_DIR)
that every job and the app point at; it never opens the library. If this
wrapper is killed the line stays taken until the command itself ends. The
command must be the job itself, not a launcher that exits early.
"""
import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

# Run as `python tools/heavy_wait.py` sys.path[0] is tools/, not the repo.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import memory_headroom  # noqa: E402
from lib import heavy_line  # noqa: E402

POLL_SECONDS = 15
LINE_DIR_ENV = "BAIHE_HEAVY_LINE_DIR"
NO_TURN_EXIT = 75


def _free_ram_mb():
    reading = memory_headroom.read_memory_mb("ram")
    return reading[1] if reading else None


def run(folder, name, need_gb, keep_free_gb, max_wait_minutes, command, *, poll=POLL_SECONDS) -> int:
    deadline = time.monotonic() + max_wait_minutes * 60 if max_wait_minutes else None
    last = None
    while True:
        reason = heavy_line.try_take(folder, name, need_gb * 1024, floor_mb=keep_free_gb * 1024,
                                     free_mb=_free_ram_mb(), description=" ".join(command)[:120])
        if reason is None:
            break
        if reason != last:
            print(f"heavy_wait: {reason}", flush=True)
            last = reason
        if deadline is not None and time.monotonic() >= deadline:
            print("heavy_wait: gave up waiting; the command was not run.", flush=True)
            return NO_TURN_EXIT
        time.sleep(poll)
    try:
        child = subprocess.Popen(command)
        try:
            heavy_line.attach_command(folder, name, child.pid)
        except Exception:
            child.kill()  # never leave a command running that the line does not know about
            child.wait()
            raise
        try:
            return child.wait()
        except KeyboardInterrupt:
            child.kill()
            child.wait()
            raise
    finally:
        heavy_line.release(folder, name)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True, help="a label for this job, shown on the status page")
    parser.add_argument("--need-gb", type=float, required=True, help="RAM the command is expected to take")
    parser.add_argument("--keep-free-gb", type=float, default=0.0, help="RAM that must stay free beside it")
    parser.add_argument("--max-wait-minutes", type=float, default=0.0, help="0 = wait as long as it takes")
    parser.add_argument("--line-dir", default=os.environ.get(LINE_DIR_ENV, ""), help=f"shared folder (default: ${LINE_DIR_ENV})")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("give the command after --")
    if not args.line_dir:
        parser.error(f"give --line-dir or set {LINE_DIR_ENV}")
    return run(args.line_dir, args.name, args.need_gb, args.keep_free_gb, args.max_wait_minutes, command)


if __name__ == "__main__":
    sys.exit(main())
