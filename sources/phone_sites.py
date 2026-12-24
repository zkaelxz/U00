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
    # A host can have had two: the phones went by the first one listed, so by the one that stayed longest.
    before = conn.execute("SELECT id FROM phone_sites WHERE removed_at IS NOT NULL AND url=? "
                          "ORDER BY removed_at DESC, id LIMIT 1", (_origin(url),)).fetchone()
    cur = conn.execute(
        "INSERT OR REPLACE INTO phone_sites(id, name, url, popular_url, latest_url, lang, added_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?)",
        (before["id"] if before else None, name, url, popular_url, latest_url, lang, time.time()))
    return {"id": cur.lastrowid, "name": name, "url": url, "popular_url": popular_url,
            "latest_url": latest_url, "lang": lang}


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def _hide(conn, sites: list) -> bool:
    """Leaves only a site's id, name and host for add() to go by: the rest of an address can hold a key."""
    now = time.time()
    conn.executemany("UPDATE phone_sites SET removed_at=?, url=?, popular_url='', latest_url='' WHERE id=?",
                     [(now, _origin(s["url"]), s["id"]) for s in sites])
    return bool(sites)


def remove(site_id: int) -> bool:
    with store.connect() as conn:
        return _hide(conn, [s for s in rows(conn) if s["id"] == site_id])


def remove_all(conn) -> None:
    _hide(conn, rows(conn))
