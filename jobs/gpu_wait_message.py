"""The text shown for a job waiting on a GPU another program is using."""

import threading
import time

# The Jellyfin answer is read on a background thread and only ever taken from
# this cache: the caller holds gpu_queue's lock, which every job status read
# waits on, so a slow or dead server must never be waited for there.
JELLYFIN_RECHECK_SECONDS = 30
# Older than this (the reads stopped, or the last one hangs) it is not
# trusted, so a transcode that ended can't keep being blamed.
JELLYFIN_TRUST_SECONDS = 90

_jellyfin_lock = threading.Lock()
_jellyfin = {"at": None, "transcoding": False, "reading": False}
# Set by the Jellyfin connector (services/jellyfin_service.py) when it loads:
# jobs sit below services, so the connector hands its check down rather than
# being imported from here. Unset means no Jellyfin wording.
_jellyfin_reader = None


def set_jellyfin_reader(reader) -> None:
    """Register the no-argument check that says whether Jellyfin is
    transcoding video on this PC's GPU."""
    global _jellyfin_reader
    _jellyfin_reader = reader


def _read_jellyfin() -> None:
    transcoding = False
    try:
        reader = _jellyfin_reader
        transcoding = bool(reader()) if reader is not None else False
    except Exception:
        # Off, not set up, unreachable or an odd reply all mean the plain
        # message; the connector's errors are fixed text, but nothing here
        # logs them, so no key or address can reach a log line.
        pass
    with _jellyfin_lock:
        _jellyfin.update(at=time.monotonic(), transcoding=transcoding, reading=False)


def _jellyfin_transcoding() -> bool:
    """The last cached answer, starting a fresh read when it is due. Never
    blocks on the network."""
    now = time.monotonic()
    with _jellyfin_lock:
        age = None if _jellyfin["at"] is None else now - _jellyfin["at"]
        if (age is None or age >= JELLYFIN_RECHECK_SECONDS) and not _jellyfin["reading"]:
            _jellyfin["reading"] = True
            threading.Thread(target=_read_jellyfin, daemon=True, name="gpu-wait-jellyfin").start()
        return age is not None and age < JELLYFIN_TRUST_SECONDS and _jellyfin["transcoding"]


def external_gpu_wait_message(load: dict):
    """The waiting message when a program Baihe did not start is using the
    GPU, or None if the reading shows no such load. Numbers only: nvidia-smi
    is queried for totals, never for process names, paths or command lines.
    Names Jellyfin only when its connector reports a video transcode."""
    import diagnostics_torch
    util = load.get("utilization_percent") or 0
    free_mb = load.get("memory_free_mb")
    total_mb = load.get("memory_total_mb") or 0
    busy_util = util >= diagnostics_torch.EXTERNAL_GPU_BUSY_UTIL_PERCENT
    busy_mem = free_mb is not None and free_mb < diagnostics_torch.external_busy_min_free_mb()
    if not (busy_util or busy_mem):
        return None
    used_gb = (total_mb - (free_mb or 0)) / 1024
    usage = f"about {used_gb:.1f} GB of {total_mb / 1024:.1f} GB in use"
    if busy_util and not busy_mem:
        usage += f", GPU about {util:.0f}% busy"
    if _jellyfin_transcoding():
        # The reason and "starts by itself" come first: the Jobs list clamps
        # the message to three lines, so only the numbers may be cut.
        return ("Waiting for the GPU: the TV (Jellyfin) is using it. "
                "Starts by itself once the GPU is free (" + usage + ").")
    return ("Waiting for the GPU: another program is using it (" + usage + "). "
            "Close GPU-heavy apps such as games, video editors or other AI tools, "
            "or turn off GPU use in Settings.")
