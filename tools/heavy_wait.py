"""Runs one command in the heavy-job line: `python tools/heavy_wait.py --need-gb 8 --name run-x -- <command>`.

Waits until no other heavy job runs and enough RAM is free (jobs/heavy_slots.py),
runs the command, then frees the line. The server's own Keep free RAM setting is
the floor; --keep-free-gb raises it for one run.
"""
import argparse
import subprocess
import sys
import threading
import time
from pathlib import Path

# Run as `python tools/heavy_wait.py` sys.path[0] is tools/, not the repo.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from jobs import heavy_slots  # noqa: E402

POLL_SECONDS = 15


def run(name, need_gb, keep_free_gb, max_wait_minutes, command, *, poll=POLL_SECONDS) -> int:
    deadline = time.monotonic() + max_wait_minutes * 60 if max_wait_minutes else None
    last = None
    while True:
        reason = heavy_slots.try_take(name, need_gb * 1024, floor_mb=keep_free_gb * 1024,
                                      description=" ".join(command)[:120])
        if reason is None:
            break
        if reason != last:
            print(f"heavy_wait: {reason}", flush=True)
            last = reason
        if deadline is not None and time.monotonic() >= deadline:
            print("heavy_wait: gave up waiting; the command was not run.", flush=True)
            return 75
        time.sleep(poll)
    done = threading.Event()

    def beat():
        while not done.wait(heavy_slots.HEARTBEAT_SECONDS):
            try:
                heavy_slots.heartbeat(name)
            except Exception:
                pass  # a locked database must not kill the job; the next beat retries

    threading.Thread(target=beat, daemon=True).start()
    try:
        return subprocess.call(command)
    finally:
        done.set()
        heavy_slots.release(name)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True, help="a label for this job, shown on the status page")
    parser.add_argument("--need-gb", type=float, required=True, help="RAM the command is expected to take")
    parser.add_argument("--keep-free-gb", type=float, default=0.0, help="RAM that must stay free beside it")
    parser.add_argument("--max-wait-minutes", type=float, default=0.0, help="0 = wait as long as it takes")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("give the command after --")
    return run(args.name, args.need_gb, args.keep_free_gb, args.max_wait_minutes, command)


if __name__ == "__main__":
    sys.exit(main())
