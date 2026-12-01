"""sources/phone_sites.py -- the sites only a phone's web view can open: one row each in sources.db."""

import time

from . import store


def rows() -> list:
    with store.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT id, name, url, lang FROM phone_sites ORDER BY id")]


def count() -> int:
    with store.connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM phone_sites").fetchone()[0]


def add(name: str, url: str, lang: str) -> dict:
    with store.connect() as conn:
        cur = conn.execute("INSERT INTO phone_sites(name, url, lang, added_at) VALUES(?, ?, ?, ?)",
                           (name, url, lang, time.time()))
        return {"id": cur.lastrowid, "name": name, "url": url, "lang": lang}


def update(site_id: int, name: str, url: str, lang: str) -> bool:
    with store.connect() as conn:
        return conn.execute("UPDATE phone_sites SET name=?, url=?, lang=? WHERE id=?",
                            (name, url, lang, site_id)).rowcount > 0


def remove(site_id: int) -> bool:
    with store.connect() as conn:
        return conn.execute("DELETE FROM phone_sites WHERE id=?", (site_id,)).rowcount > 0
