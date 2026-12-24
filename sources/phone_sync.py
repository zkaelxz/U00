"""sources/phone_sync.py -- a phone's followed titles and read marks, one row per key per account in sources.db."""

import time

from . import store

MAX_ROWS_PER_USER = 5000
MAX_PAYLOAD_BYTES = 32 * 1024
TOMBSTONE_DAYS = 90


def rows_since(user_id: int, since: int) -> tuple[list, int, bool]:
    """Rows changed after `since`, the account's latest sequence, and whether `since` was ahead of it
    (the PC lost data, so every row is returned and the phone must send its own again)."""
    with store.connect() as conn:
        top = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM phone_sync_seq WHERE user_id=?", (user_id,)).fetchone()[0]
        reset = since > top
        if reset:
            since = 0
        found = [{**dict(r), "deleted": bool(r["deleted"])} for r in conn.execute(
            "SELECT key, kind, payload, updated_ms, deleted, seq FROM phone_sync WHERE user_id=? AND seq>? ORDER BY seq",
            (user_id, since))]
    return found, top, reset


def _untracked_since(conn, user_id: int, reads: dict) -> bool:
    """Whether the series was untracked at or after these marks changed: a phone sends both in one sync, and
    another phone can send its old marks much later."""
    return conn.execute("SELECT 1 FROM phone_sync WHERE user_id=? AND key=? AND deleted=1 AND updated_ms>=?",
                        (user_id, "t" + reads["key"][1:], reads["updated_ms"])).fetchone() is not None


def _drop_reads(conn, user_id: int, gone: dict, seq: int) -> int:
    """Turns an untracked series' read marks into a tombstone, so they age out like the removal itself.
    Marks changed after the untrack stay. Returns the last sequence number used."""
    cur = conn.execute("UPDATE phone_sync SET payload='{}', deleted=1, updated_ms=?, seq=? "
                       "WHERE user_id=? AND key=? AND deleted=0 AND updated_ms<=?",
                       (gone["updated_ms"], seq + 1, user_id, "r" + gone["key"][1:], gone["updated_ms"]))
    return seq + cur.rowcount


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
        seq = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM phone_sync_seq WHERE user_id=?", (user_id,)).fetchone()[0]
        # A phone's clock can be wrong; a far-future stamp would otherwise win every later change.
        latest = int((time.time() + 86400) * 1000)
        for r in rows:
            r = {**r, "updated_ms": min(r["updated_ms"], latest)}
            have = conn.execute("SELECT updated_ms FROM phone_sync WHERE user_id=? AND key=?", (user_id, r["key"])).fetchone()
            if have is None and count >= MAX_ROWS_PER_USER:
                continue
            if have is not None and r["updated_ms"] <= have["updated_ms"]:
                continue
            if r["kind"] == "reads" and not r["deleted"] and _untracked_since(conn, user_id, r):
                continue
            seq += 1
            conn.execute("INSERT OR REPLACE INTO phone_sync(user_id, key, kind, payload, updated_ms, deleted, seq) "
                         "VALUES(?, ?, ?, ?, ?, ?, ?)",
                         (user_id, r["key"], r["kind"], r["payload"], r["updated_ms"], 1 if r["deleted"] else 0, seq))
            count += have is None
            taken += 1
            if r["kind"] == "tracked" and r["deleted"]:
                seq = _drop_reads(conn, user_id, r, seq)
        if taken:
            conn.execute("INSERT INTO phone_sync_seq(user_id, seq) VALUES(?, ?) ON CONFLICT(user_id) DO UPDATE SET seq=excluded.seq",
                         (user_id, seq))
    return taken


def forget(user_id: int) -> None:
    """Removes everything held for a deleted account (sources.db is a separate file, so no foreign key does)."""
    with store.connect() as conn:
        conn.execute("DELETE FROM phone_sync WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM phone_sync_seq WHERE user_id=?", (user_id,))
