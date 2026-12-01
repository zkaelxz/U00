"""sources/phone_sync.py -- a phone's followed titles and read marks, one row per key per account in sources.db."""

import time

from . import store

MAX_ROWS_PER_USER = 5000
MAX_PAYLOAD_BYTES = 32 * 1024
TOMBSTONE_DAYS = 90


def rows_since(user_id: int, since: int) -> tuple[list, int]:
    with store.connect() as conn:
        found = [{**dict(r), "deleted": bool(r["deleted"])} for r in conn.execute(
            "SELECT key, kind, payload, updated_ms, deleted, seq FROM phone_sync WHERE user_id=? AND seq>? ORDER BY seq",
            (user_id, since))]
        top = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM phone_sync WHERE user_id=?", (user_id,)).fetchone()[0]
    return found, top


def apply(user_id: int, rows: list) -> int:
    """Stores the rows that are newer than what is held for this account; returns how many were taken.
    A row for a new key is refused once the account holds MAX_ROWS_PER_USER."""
    taken = 0
    with store.connect() as conn:
        # One write transaction so the count, the sequence and the writes agree.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM phone_sync WHERE user_id=? AND deleted=1 AND updated_ms<?",
                     (user_id, int((time.time() - TOMBSTONE_DAYS * 86400) * 1000)))
        count = conn.execute("SELECT COUNT(*) FROM phone_sync WHERE user_id=?", (user_id,)).fetchone()[0]
        seq = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM phone_sync WHERE user_id=?", (user_id,)).fetchone()[0]
        for r in rows:
            have = conn.execute("SELECT updated_ms FROM phone_sync WHERE user_id=? AND key=?", (user_id, r["key"])).fetchone()
            if have is None and count >= MAX_ROWS_PER_USER:
                continue
            if have is not None and r["updated_ms"] <= have["updated_ms"]:
                continue
            seq += 1
            conn.execute("INSERT OR REPLACE INTO phone_sync(user_id, key, kind, payload, updated_ms, deleted, seq) "
                         "VALUES(?, ?, ?, ?, ?, ?, ?)",
                         (user_id, r["key"], r["kind"], r["payload"], r["updated_ms"], 1 if r["deleted"] else 0, seq))
            count += have is None
            taken += 1
    return taken
