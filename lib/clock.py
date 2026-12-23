"""lib/clock.py -- the app's one source of "now" in UTC.

Timestamps are stored as naive UTC ISO strings (no offset), so the helper
returns a naive datetime: datetime.utcnow() did the same and is deprecated
since Python 3.12; datetime.now(timezone.utc) would add "+00:00" to every
stored value and break comparisons with the rows already written."""
import datetime
import time


def utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


# A save sent this long ago or less may just have been slow to arrive.
SLOW_REQUEST_MS = 30_000


def device_time_ms(at_ms: int | None, sent_at_ms: int | None) -> int | None:
    """A device's time (ms since 1970) on this machine's clock, given what the device's clock
    read when it sent it. A gap no slow request explains is a wrong clock and is taken off:
    otherwise a device running slow would look older than every save made here. A smaller gap
    is left in, so a request that was held up still counts from when it was made."""
    if at_ms is None or sent_at_ms is None:
        return at_ms
    gap = int(time.time() * 1000) - sent_at_ms
    return at_ms if 0 <= gap <= SLOW_REQUEST_MS else max(0, at_ms + gap)
