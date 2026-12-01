"""sources/phone_recipes.py -- reader scripts phones use instead of their built-in ones: one row per name in sources.db."""

import hashlib
import time

from . import store

NAMES = ("series_page", "chapter_pages", "browse_cards")
MAX_BODY_BYTES = 64 * 1024


def sha256_of(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def put_recipe(name: str, version: int, body: str, sha256: str, source: str) -> bool:
    """Stores a recipe; False when it was refused (unknown name, too big, wrong hash, not newer, or a pack row over an admin one)."""
    if name not in NAMES or source not in ("admin", "pack") or not isinstance(version, int) or isinstance(version, bool) or version < 1:
        return False
    if len(body.encode("utf-8")) > MAX_BODY_BYTES or sha256_of(body) != sha256:
        return False
    with store.connect() as conn:
        # One write transaction, so an admin save landing between the read and the write cannot be overwritten by a pack.
        conn.execute("BEGIN IMMEDIATE")
        have = conn.execute("SELECT version, source FROM phone_recipes WHERE name=?", (name,)).fetchone()
        # A pack must not undo what the owner put there by hand.
        if have and (version <= have["version"] or (source == "pack" and have["source"] == "admin")):
            return False
        conn.execute("INSERT OR REPLACE INTO phone_recipes(name, version, body, sha256, source, updated_at) VALUES(?, ?, ?, ?, ?, ?)",
                     (name, version, body, sha256, source, time.time()))
    return True


def rows(include_pack: bool = True) -> list:
    with store.connect() as conn:
        found = [dict(r) for r in conn.execute("SELECT name, version, body, sha256, source FROM phone_recipes ORDER BY name")]
    return found if include_pack else [r for r in found if r["source"] != "pack"]


def next_version(name: str) -> int:
    with store.connect() as conn:
        have = conn.execute("SELECT version FROM phone_recipes WHERE name=?", (name,)).fetchone()
    return (have["version"] if have else 0) + 1


def remove(name: str) -> bool:
    with store.connect() as conn:
        return conn.execute("DELETE FROM phone_recipes WHERE name=?", (name,)).rowcount > 0
