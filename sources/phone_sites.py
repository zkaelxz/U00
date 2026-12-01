"""sources/phone_sites.py -- the sites only a phone's web view can open: one row each in sources.db."""

import time

from . import store

_COLUMNS = "id, name, url, popular_url, latest_url, lang"


def rows(conn=None) -> list:
    """`conn` lets a caller read inside its own transaction."""
    if conn is None:
        with store.connect() as own:
            return rows(own)
    return [dict(r) for r in conn.execute(f"SELECT {_COLUMNS} FROM phone_sites ORDER BY id")]


def count() -> int:
    with store.connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM phone_sites").fetchone()[0]


def add(name: str, popular_url: str, latest_url: str, lang: str, conn=None) -> dict:
    if conn is None:
        with store.connect() as own:
            return add(name, popular_url, latest_url, lang, own)
    url = popular_url or latest_url
    cur = conn.execute(
        "INSERT INTO phone_sites(name, url, popular_url, latest_url, lang, added_at) VALUES(?, ?, ?, ?, ?, ?)",
        (name, url, popular_url, latest_url, lang, time.time()))
    return {"id": cur.lastrowid, "name": name, "url": url, "popular_url": popular_url,
            "latest_url": latest_url, "lang": lang}


def update(site_id: int, name: str, popular_url: str, latest_url: str, lang: str) -> bool:
    with store.connect() as conn:
        return conn.execute("UPDATE phone_sites SET name=?, url=?, popular_url=?, latest_url=?, lang=? WHERE id=?",
                            (name, popular_url or latest_url, popular_url, latest_url, lang, site_id)).rowcount > 0


def remove(site_id: int) -> bool:
    with store.connect() as conn:
        return conn.execute("DELETE FROM phone_sites WHERE id=?", (site_id,)).rowcount > 0


def remove_all(conn) -> None:
    conn.execute("DELETE FROM phone_sites")
