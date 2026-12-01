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


def _clean(row: dict) -> dict:
    match = _KEY.match(row["key"])
    if not match or _KINDS[match.group(1)] != row["kind"]:
        raise InvalidInputError("That sync key is not valid.")
    payload = row["payload"]
    if len(payload.encode("utf-8")) > phone_sync.MAX_PAYLOAD_BYTES:
        raise InvalidInputError("A sync entry is too big.")
    try:
        if not isinstance(json.loads(payload), dict):
            raise ValueError
    except ValueError:
        raise InvalidInputError("A sync entry is not valid.") from None
    return {"key": row["key"], "kind": row["kind"], "payload": payload,
            "updated_ms": row["updated_ms"], "deleted": bool(row["deleted"])}


def sync(user_id: int, since: int, rows: list) -> dict:
    """Takes the newer rows from the phone and answers with everything changed since `since`."""
    if len(rows) > MAX_ROWS_PER_CALL:
        raise InvalidInputError("Too many entries in one sync.")
    phone_sync.apply(user_id, [_clean(r) for r in rows])
    found, top = phone_sync.rows_since(user_id, since)
    return {"rows": found, "seq": top}
