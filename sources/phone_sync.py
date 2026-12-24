"""sources/phone_sync.py -- a phone's followed titles and read marks, one row per key per account in sources.db."""

import json
import time

from . import store

MAX_ROWS_PER_USER = 5000
MAX_BYTES_PER_USER = 64 * 1024 * 1024
# What a phone may send in one row; about 3000 read chapters.
MAX_PAYLOAD_BYTES = {"tracked": 32 * 1024, "reads": 256 * 1024}
MAX_MERGED_BYTES = 1024 * 1024
TOMBSTONE_DAYS = 90


def rows_since(user_id: int, since: int, ahead: int = 0) -> tuple[list, int, bool]:
    """Rows changed after `since`, the account's latest sequence, and whether `since` was ahead of it
    (the PC lost data, so every row is returned and the phone must send its own again). Times are by
    a clock that is `ahead` ms ahead of this one."""
    with store.connect() as conn:
        top = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM phone_sync_seq WHERE user_id=?", (user_id,)).fetchone()[0]
        reset = since > top
        if reset:
            since = 0
        found = [{**dict(r), "deleted": bool(r["deleted"])} for r in conn.execute(
            "SELECT key, kind, payload, updated_ms, deleted, seq FROM phone_sync WHERE user_id=? AND seq>? ORDER BY seq",
            (user_id, since))]
    return ([_shifted(r, ahead) for r in found] if ahead else found), top, reset


def _shifted(row: dict, by: int, latest: int = 2**53) -> dict:
    """The row with each of its times moved by `by` ms, and none after `latest`."""
    def move(at):
        # 0 and 1 (`true`) stand for a time that is not known.
        return max(min(at + by, latest), 1) if _time(at) > 1 else at

    marks = json.loads(row["payload"])
    for name in ("read", "unread", "marked", "unmarked"):
        if isinstance(marks.get(name), dict):
            marks[name] = {path: move(at) for path, at in marks[name].items()}
    if "lastAt" in marks:
        marks["lastAt"] = move(marks["lastAt"])
    return {**row, "payload": _dump(marks), "updated_ms": move(row["updated_ms"])}


def _dump(payload: dict) -> str:
    return json.dumps(payload, separators=(",", ":"))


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


def merge_reads(older: dict, newer: dict) -> dict:
    """Two phones' copies of one series' marks as one. A chapter missing from a copy says nothing: that phone
    may never have had it. So each keeps its latest mark, or loses it to a later "marked unread". The rest
    is the newer copy's, and the chapter last opened is the one opened later. mergeReads in phoneSync.ts
    does the same on the phone."""
    out = dict(newer)
    for on, off in (("read", "unread"), ("marked", "unmarked")):
        marks, undone = _latest(older, newer, on), _latest(older, newer, off)
        out[on] = {path: at for path, at in marks.items() if at >= undone.get(path, 0)}
        out[off] = {path: at for path, at in undone.items() if at > marks.get(path, 0)}
        if not out[off]:
            del out[off]
    # An undone move leaves a place without a time, which takes the series out of Recently read.
    reset = newer.get("last") and not newer.get("lastAt")
    if not reset and _time(older.get("lastAt")) > _time(newer.get("lastAt")):
        out.update({name: older[name] for name in ("last", "lastAt", "chapter") if name in older})
    if older.get("title") and not newer.get("title"):
        out["title"] = older["title"]
    return out


def _latest(older: dict, newer: dict, name: str) -> dict:
    out: dict = {}
    for marks in (older.get(name), newer.get(name)):
        for path, at in marks.items() if isinstance(marks, dict) else ():
            out[path] = max(_time(at), out.get(path, 0))
    return out


def _time(value) -> int | float:
    # A bookmark from an older app is `true`: set at some time, so 1.
    return value if isinstance(value, (int, float)) else 0


def apply(user_id: int, rows: list, ahead: int = 0) -> int:
    """Stores what these rows, stamped by a clock `ahead` ms ahead of this one, change for this account;
    returns how many did. The newer followed title or removal wins, and read marks are added to those held.
    A row for a new key is refused once the account holds MAX_ROWS_PER_USER, and any row that would take it
    past MAX_BYTES_PER_USER or a series past MAX_MERGED_BYTES."""
    taken = 0
    with store.connect() as conn:
        # One write transaction so the count, the sequence and the writes agree.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM phone_sync WHERE user_id=? AND deleted=1 AND updated_ms<?",
                     (user_id, int((time.time() - TOMBSTONE_DAYS * 86400) * 1000)))
        count, size = conn.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(payload)), 0) FROM phone_sync WHERE user_id=?",
                                   (user_id,)).fetchone()
        seq = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM phone_sync_seq WHERE user_id=?", (user_id,)).fetchone()[0]
        # A time from a clock that was wrong before would otherwise win over every change made until then.
        latest = int((time.time() + 60) * 1000)
        for r in rows:
            r = _shifted(r, -ahead, latest)
            have = conn.execute("SELECT payload, updated_ms, deleted FROM phone_sync WHERE user_id=? AND key=?",
                                (user_id, r["key"])).fetchone()
            if have is None and count >= MAX_ROWS_PER_USER:
                continue
            marks = r["kind"] == "reads" and not r["deleted"]
            if marks and _untracked_since(conn, user_id, r):
                continue
            if marks and have is not None and not have["deleted"]:
                copies = [json.loads(c["payload"]) for c in sorted((have, r), key=lambda c: c["updated_ms"])]
                merged = merge_reads(*copies)
                if r["updated_ms"] <= have["updated_ms"] and merged == json.loads(have["payload"]):
                    continue
                r = {**r, "payload": _dump(merged), "updated_ms": max(have["updated_ms"], r["updated_ms"])}
                if len(r["payload"]) > MAX_MERGED_BYTES:
                    continue
            elif have is not None and r["updated_ms"] <= have["updated_ms"]:
                continue
            grown = len(r["payload"]) - (len(have["payload"]) if have is not None else 0)
            if size + grown > MAX_BYTES_PER_USER:
                continue
            size += grown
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
