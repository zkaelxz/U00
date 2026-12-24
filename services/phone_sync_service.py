"""services/phone_sync_service.py -- keeps a phone's followed titles and read marks on the PC, per account.

The account always comes from the session. Keys are a site id plus a path (no full addresses, no covers), and every
size is capped here, so a client cannot fill the database or reach another account's rows.
"""

import json
import re

from lib.errors import InvalidInputError
from sources import phone_sync

MAX_ROWS_PER_CALL = 500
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


def sync(user_id: int, since: int, rows: list) -> dict:
    """Takes the newer rows from the phone and answers with everything changed since `since`."""
    if len(rows) > MAX_ROWS_PER_CALL:
        raise InvalidInputError("Too many entries in one sync.")
    phone_sync.apply(user_id, [c for c in (_clean(r) for r in rows) if c])
    found, top, reset = phone_sync.rows_since(user_id, since)
    return {"rows": found, "seq": top, "reset": reset}
