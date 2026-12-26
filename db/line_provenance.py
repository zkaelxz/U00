"""The line_provenance text hash and its carry-forward, shared by the provenance service
and a translate run's finish (translate/ cannot call services/)."""

import contextlib
import hashlib

import db


def provenance_hash(text) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:16]


def carry_line_provenance(drama_id, changes: dict) -> None:
    """changes: {line id: (English before, English after)} for a mechanical
    rewrite of machine output (the glossary's exact-term substitution).
    A line whose record matched the English before now matches the
    English after; a line with no matching record (possibly hand-edited)
    stays without one."""
    rows = [(db.provenance_hash(after), drama_id, int(line_id), db.provenance_hash(before))
            for line_id, (before, after) in (changes or {}).items()
            if line_id is not None and before != after]
    if not rows:
        return
    with contextlib.closing(db.get_conn()) as conn:
        with conn:
            conn.executemany("UPDATE line_provenance SET output_hash = ? WHERE drama_id = ? "
                             "AND line_id = ? AND output_hash = ?", rows)


def has_line_provenance_prompt(drama_id, prompt_version: str) -> bool:
    with contextlib.closing(db.get_conn()) as conn:
        return conn.execute("SELECT 1 FROM line_provenance WHERE drama_id = ? AND prompt_version = ? "
                            "LIMIT 1", (drama_id, prompt_version)).fetchone() is not None


def latest_line_provenance(drama_id) -> dict | None:
    """The engine, model and time (epoch seconds) of the title's most recently recorded translated line."""
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT engine, model, created_at FROM line_provenance WHERE drama_id = ? "
                           "ORDER BY created_at DESC LIMIT 1", (drama_id,)).fetchone()
    return None if row is None else {"engine": row[0], "model": row[1], "created_at": row[2]}
