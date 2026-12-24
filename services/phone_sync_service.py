"""services/phone_sync_service.py -- keeps a phone's followed titles and read marks on the PC, per account.

The account always comes from the session. Keys are a site id plus a path (no full addresses, no covers), and every
size is capped here, so a client cannot fill the database or reach another account's rows.
"""

import json
import re
import time

from lib.errors import InvalidInputError
from sources import phone_sync

MAX_ROWS_PER_CALL = 500
# How far off a phone's clock is counts in whole minutes: a slow connection moves it by seconds, and all
# the calls of one sync should agree on it.
_CLOCK_STEP_MS = 60_000
_KEY = re.compile(r"^([tr]):[0-9]{1,9}:/[^\x00-\x20\x7f]{0,500}$")
_KINDS = {"t": "tracked", "r": "reads"}


def _clean(row: dict) -> dict | None:
    """The row, or None when its key or payload is not acceptable: one bad entry is skipped rather than
    failing the whole sync for the phone every time."""
    match = _KEY.match(row["key"])
    if not match or _KINDS[match.group(1)] != row["kind"]:
        return None
    payload = row["payload"]
    if len(payload.encode("utf-8")) > phone_sync.MAX_PAYLOAD_BYTES[row["kind"]]:
        return None
    try:
        if not isinstance(json.loads(payload), dict):
            return None
    except ValueError:
        return None
    return {"key": row["key"], "kind": row["kind"], "payload": payload,
            "updated_ms": row["updated_ms"], "deleted": bool(row["deleted"])}


def sync(user_id: int, since: int, rows: list, phone_now: int | None = None) -> dict:
    """Takes the newer rows from the phone and answers with everything changed since `since`.
    `phone_now` is the phone's clock: the PC keeps every time by its own."""
    if len(rows) > MAX_ROWS_PER_CALL:
        raise InvalidInputError("Too many entries in one sync.")
    ahead = 0 if phone_now is None else phone_now - int(time.time() * 1000)
    ahead = round(ahead / _CLOCK_STEP_MS) * _CLOCK_STEP_MS
    # Once per key: each row of a series costs a read and a write of all its marks.
    clean = {c["key"]: c for c in (_clean(r) for r in rows) if c}
    phone_sync.apply(user_id, list(clean.values()), ahead)
    found, top, reset = phone_sync.rows_since(user_id, since, ahead)
    return {"rows": found, "seq": top, "reset": reset}
