"""sources/phone_sites.py -- the sites only a phone's web view can open: one row each in sources.db."""

import time
from urllib.parse import urlsplit

from . import store

_COLUMNS = "id, name, url, popular_url, latest_url, lang"


def rows(conn=None) -> list:
    """`conn` lets a caller read inside its own transaction."""
    if conn is None:
        with store.connect() as own:
            return rows(own)
    return [dict(r) for r in conn.execute(f"SELECT {_COLUMNS} FROM phone_sites WHERE removed_at IS NULL ORDER BY id")]


def add(name: str, popular_url: str, latest_url: str, lang: str, conn=None) -> dict:
    """A site that was removed gets its id back: the phones' followed titles are synced under it."""
    if conn is None:
        with store.connect() as own:
            return add(name, popular_url, latest_url, lang, own)
    url = popular_url or latest_url
    removed = conn.execute("SELECT id, url FROM phone_sites WHERE removed_at IS NOT NULL ORDER BY id").fetchall()
    before = next((r["id"] for r in removed if _origin(r["url"]) == _origin(url)), None)
    cur = conn.execute(
        "INSERT OR REPLACE INTO phone_sites(id, name, url, popular_url, latest_url, lang, added_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?)", (before, name, url, popular_url, latest_url, lang, time.time()))
    return {"id": cur.lastrowid, "name": name, "url": url, "popular_url": popular_url,
            "latest_url": latest_url, "lang": lang}


def _origin(url: str) -> list:
    return [part.lower() for part in urlsplit(url)[:2]]


def remove(site_id: int) -> bool:
    with store.connect() as conn:
        return conn.execute("UPDATE phone_sites SET removed_at=? WHERE id=? AND removed_at IS NULL",
                            (time.time(), site_id)).rowcount > 0


def remove_all(conn) -> None:
    conn.execute("UPDATE phone_sites SET removed_at=? WHERE removed_at IS NULL", (time.time(),))
