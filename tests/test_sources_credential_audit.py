"""Step 110: credential handling in the content sources (audit note:
docs/sources-credential-audit.md).

Static: nothing in the sources layer reads a browser profile's cookies or
storage state, `.cookies` is read only where the audit allows it, and no
store/health/log call is handed request headers or cookies.

Behavioural: a request carrying Cookie / Authorization headers, answered
with Set-Cookie headers and cookies (200, a challenge, 403, 5xx), through
the paced client with a persistent raw cache, the access ladder, the
capability record and a chapter check, leaves none of those values in any
sources.db table, the raw-cache files, the client's attempts/stats or the
log; a signed URL's query reaches no sources.db column either, and rows an
older version wrote are scrubbed once (audit gap G1). Fakes only: no
network, no browser."""
import ast
import re
import dataclasses
import json
import logging
import os
import sqlite3
from pathlib import Path

import pytest

from lib import url_guard
from sources import detect, health, http, ladder, registry, store
from services import chapter_check_service
from sources.base import SourceAdapter
from sources.cache import RawCache
from sources.http_transport import Response
from sources.models import AccessTier, SourceError

from .sources_helpers import make_client

ROOT = Path(__file__).resolve().parent.parent

REQ_COOKIE = "REQCOOKIESENTINEL7f3a"
AUTH = "AUTHSENTINEL91bc"
SET_COOKIE = "SETCOOKIESENTINEL44de"
TICKET = "TICKETSENTINEL0a1b"
SENTINELS = (REQ_COOKIE, AUTH, SET_COOKIE, TICKET)

# Where `.cookies` may be read -- the exact expression, not the whole
# function (so e.g. `session.cookies`, the process-wide jar http_transport.py warns
# against, is never allowed) -- and why (see the audit note).
COOKIE_READS_ALLOWED = {
    ("sources/http_transport.py", "_requests_transport", "hop.cookies"):
        "builds Response.cookies from each redirect hop's own jar; returned, never stored",
}
# Calls that write to sources.db, the capability record or a log.
SINK_CALLS = {"log_attempt", "record_failure", "record_success", "mark_checked",
              "put_extraction", "save_capabilities", "set_setting", "put", "track_series",
              "record_new_chapters", "remember_images", "save_version", "set_result",
              "update_progress", "update_drama", "dump", "dumps", "write",
              "debug", "info", "warning", "error", "exception", "critical", "print"}
# Names that hold (or wrap) request headers, cookies, a cookie-derived value,
# or a yt-dlp info dict (which can carry a `cookies` field).
SECRET_NAMES = {"headers", "hdrs", "cur_headers", "default_headers", "cookies", "cookie",
                "cookies_file", "cookies_browser", "cookiefile", "cookiesfrombrowser",
                "ticket", "sid", "session_cookie", "raw_metadata", "result_info",
                "__dict__"}
# Wrapping a whole object in one of these would carry Response.headers/cookies.
SECRET_WRAPPERS = {"asdict", "vars"}
# Browser-profile APIs that would read or export a signed-in session.
PROFILE_READS = {"storage_state", "add_cookies", "cookies", "get_cookies", "clear_cookies"}
# Names for a browser profile folder: opening or copying one reads the session.
PROFILE_PATHS = {"profile_dir", "browser_profile_dir", "browser_profiles_root"}


# The API/service consumers of the yt-dlp cookie setting, besides the sources
# layer.
YTDLP_COOKIE_FILES = ("video_download.py", "live/live_translate.py", "services/url_media_service.py",
                      "services/live_service.py", "services/settings_service.py",
                      "api/routers/settings_routes.py", "api/routers/live_routes.py",
                      "api/routers/media_routes.py")
# Scripts that would read a signed-in session out of a page or a profile.
SESSION_JS = re.compile(r"document\.cookie|localStorage|sessionStorage", re.I)


def _scanned_files():
    files = sorted((ROOT / "sources").rglob("*.py"))
    files += sorted((ROOT / "services").glob("sources_*.py"))
    files += sorted((ROOT / "api" / "routers").glob("sources_*.py"))
    files += [ROOT / f for f in YTDLP_COOKIE_FILES]
    return [f for f in files if f.exists()]


def _functions(tree):
    """(node, enclosing function name) for every node in the module."""
    out = []

    def walk(node, fn):
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                else fn
            out.append((child, name))
            walk(child, name)
    _mark_docstrings(tree)
    walk(tree, None)
    return out


def _is_docstring(node) -> bool:
    # Marked on the node itself (per tree): an id() set would outlive the
    # tree and CPython reuses ids, so a later file's real string could be
    # taken for an old docstring and skipped.
    return getattr(node, "_is_docstring", False)


def _mark_docstrings(tree):
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                and n.body and isinstance(n.body[0], ast.Expr) \
                and isinstance(n.body[0].value, ast.Constant):
            n.body[0].value._is_docstring = True
    return tree


def _rel(path):
    return path.relative_to(ROOT).as_posix()


def test_no_profile_cookie_or_storage_state_reads():
    bad = []
    for path in _scanned_files():
        for node, fn in _functions(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in PROFILE_READS:
                bad.append(f"{_rel(path)}:{node.lineno} {fn}: .{node.func.attr}(...)")
            if isinstance(node, ast.keyword) and node.arg == "storage_state":
                bad.append(f"{_rel(path)}: storage_state= in {fn}")
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and SESSION_JS.search(node.value) and not _is_docstring(node):
                bad.append(f"{_rel(path)}:{node.lineno} {fn}: script reads page storage")
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(
                    node.func, "id", "")) in ("open", "connect", "copytree", "copy", "copy2") \
                    and any(isinstance(sub, (ast.Name, ast.Attribute)) and
                            getattr(sub, "id", getattr(sub, "attr", "")) in PROFILE_PATHS
                            for a in node.args for sub in ast.walk(a)):
                bad.append(f"{_rel(path)}:{node.lineno} {fn}: opens/copies a browser profile")
    assert bad == [], "A signed-in browser session must stay in its profile:\n" + "\n".join(bad)


def test_cookie_attribute_reads_only_where_allowed():
    found = set()
    bad = []
    for path in _scanned_files():
        for node, fn in _functions(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr == "cookies" \
                    and isinstance(node.ctx, ast.Load):
                key = (_rel(path), fn, ast.unparse(node))
                if key in COOKIE_READS_ALLOWED:
                    found.add(key)
                else:
                    bad.append(f"{_rel(path)}:{node.lineno} {fn}: reads .cookies")
    assert bad == [], ("New `.cookies` read: add it to COOKIE_READS_ALLOWED with the reason "
                       "it is never stored or logged, and to the audit note:\n" + "\n".join(bad))
    assert found == set(COOKIE_READS_ALLOWED), "stale COOKIE_READS_ALLOWED entry"


def test_no_headers_or_cookies_handed_to_a_store_or_log_call():
    bad = []
    for path in _scanned_files():
        for node, fn in _functions(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else \
                getattr(node.func, "id", "")
            if name not in SINK_CALLS:
                continue
            for arg in list(node.args) + [k.value for k in node.keywords]:
                for sub in ast.walk(arg):
                    ident = sub.id if isinstance(sub, ast.Name) else \
                        sub.attr if isinstance(sub, ast.Attribute) else None
                    if isinstance(sub, ast.Subscript) and isinstance(sub.slice, ast.Constant):
                        ident = sub.slice.value   # result["raw_metadata"]
                    if isinstance(sub, ast.Call) and getattr(
                            sub.func, "attr", getattr(sub.func, "id", "")) in SECRET_WRAPPERS:
                        ident = sub.func.attr if isinstance(sub.func, ast.Attribute) \
                            else sub.func.id
                    if ident in SECRET_NAMES or ident in SECRET_WRAPPERS:
                        bad.append(f"{_rel(path)}:{node.lineno} {fn}: {name}(... {ident} ...)")
    assert bad == [], "Headers/cookies must never reach sources.db or a log:\n" + "\n".join(bad)


def test_attempt_evidence_keeps_no_credential_headers():
    ev = detect.evidence(200, {"Set-Cookie": f"sid={SET_COOKIE}", "Cookie": REQ_COOKIE,
                               "Authorization": AUTH, "Server": "nginx"},
                         "<html><title>t</title></html>", "https://a.example/x")
    assert ev["headers"] == {"server": "nginx"}
    assert not any(s in json.dumps(ev) for s in SENTINELS)


# ---------------------------------------------------------------------------
# Behavioural
# ---------------------------------------------------------------------------

BASE = "https://src.example"


def _resp(status, url, body=b"<html><title>Chapter</title><p>text</p></html>"):
    return Response(status, {"content-type": "text/html; charset=utf-8",
                             "Set-Cookie": f"sid={SET_COOKIE}; Path=/; HttpOnly"},
                    body, url, cookies={"sid": SET_COOKIE, "virgo!__ticket": TICKET})


def _transport(method, url, headers, data, timeout):
    assert timeout
    path = url[len(BASE):]
    if path.startswith("/ok"):
        return _resp(200, url)
    if path.startswith("/challenge"):
        return _resp(403, url, b"<html><title>Just a moment...</title>"
                               b"<p>Checking your browser</p><div id='cf-chl-widget'></div></html>")
    if path.startswith("/forbidden"):
        return _resp(403, url, b"<html><title>403</title></html>")
    return _resp(503, url, b"busy")


def _db_dump() -> str:
    with store.connect() as conn:
        tables = [r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        rows = [dict(r) for t in tables for r in conn.execute(f"SELECT * FROM {t}")]
    return json.dumps(rows, ensure_ascii=False, default=str)


def _files_dump(root) -> bytes:
    out = b""
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            with open(os.path.join(dirpath, f), "rb") as fh:
                out += fh.read()
    return out


@pytest.fixture
def world(isolated_db, monkeypatch, caplog):
    monkeypatch.setattr(url_guard.socket, "getaddrinfo",
                        lambda host, port, **kw: [(2, 1, 6, "", ("93.184.216.34", port))])
    caplog.set_level(logging.DEBUG)
    http.reset_pacing_state()
    yield caplog
    http.reset_pacing_state()


def _client():
    client = make_client("credtest", _transport, max_retries=1, backoff_base=0.0)
    client.cache = RawCache("keep_originals")
    client.default_headers.update({"Cookie": f"sid={REQ_COOKIE}",
                                   "Authorization": f"Bearer {AUTH}"})
    return client


def test_credentials_never_land_in_store_cache_attempts_or_logs(world, monkeypatch, capfd):
    caplog = world
    client = _client()

    # the client does see the cookies (the fakes work) ...
    assert client.get(f"{BASE}/ok/0", use_cache=False).cookies["virgo!__ticket"] == TICKET
    # a success (cached), a challenge, a 403 and a 5xx after its retry
    assert client.get(f"{BASE}/ok/1").ok
    assert client.get(f"{BASE}/ok/1").from_cache
    for path in ("/challenge/1", "/forbidden/1", "/busy/1"):
        with pytest.raises(SourceError):
            client.get(f"{BASE}{path}")

    # the access ladder, its log row and the capability record
    for path in ("/ok/2", "/challenge/2"):
        result = ladder.run_ladder(f"{BASE}{path}",
                                   {AccessTier.STATIC_HTTP: ladder.static_tier(client)},
                                   source="credtest")
        ladder.record_ladder_result("credtest", result)

    # a chapter check whose chapter list fails
    health.reset("credtest")
    monkeypatch.setattr(registry, "is_enabled", lambda name: True)

    class Adapter(SourceAdapter):
        name = "credtest"

        def get_chapters(self, series_id):
            self.client.get(f"{BASE}/forbidden/list")

    store.track_series("credtest", "s1", "Series", f"{BASE}/series/s1")
    summary = chapter_check_service.run_check_cycle(adapter_factory=lambda n: Adapter(client=client))
    assert summary["errors"] and store.list_tracked_series()[0]["last_check_error"]

    # ... and none of them was kept anywhere
    stored = _db_dump()
    assert store.recent_attempts("credtest") and "credtest" in stored
    cached = _files_dump(store.cache_dir())
    kept = json.dumps([dataclasses.asdict(a) for a in client.attempts], default=str) + \
        json.dumps(client.snapshot()) + caplog.text + "".join(capfd.readouterr())
    for s in SENTINELS:
        assert s not in stored, f"{s} in sources.db"
        assert s.encode() not in cached, f"{s} in the raw cache"
        assert s not in kept, f"{s} in attempts/stats/log"


def test_profile_folders_are_apart_from_the_cache_and_confined(isolated_db):
    """Profiles live under their own folder, outside the raw cache, so
    clearing the cache or a backup's cache handling never touches them."""
    prof = os.path.realpath(store.browser_profiles_root())
    cache = os.path.realpath(store.cache_dir())
    assert not prof.startswith(cache + os.sep) and not cache.startswith(prof + os.sep)
    assert os.path.realpath(store.browser_profile_dir("../../etc")).startswith(prof + os.sep)


URL_TOKEN = "URLTOKENSENTINEL5e"


def test_url_tokens_are_not_stored(world):
    """Audit gap G1: a signed URL's query (?token=, ?sig=) reaches no sources.db
    column, whichever writer stores it, while the cache still hits by the full
    URL and a chapter key still names its chapter."""
    client = _client()
    with pytest.raises(SourceError):
        client.get(f"{BASE}/challenge/x?token={URL_TOKEN}")
    for path in (f"/forbidden/y?sig={URL_TOKEN}", f"/challenge/z?sig={URL_TOKEN}"):
        result = ladder.run_ladder(f"{BASE}{path}",
                                   {AccessTier.STATIC_HTTP: ladder.static_tier(client)},
                                   source="credtest")
        ladder.record_ladder_result("credtest", result)   # source_capabilities too
    health.reset("credtest")
    cached = f"{BASE}/ok/c?token={URL_TOKEN}"
    client.get(cached)                                       # cache_index
    assert client.get(cached).from_cache
    path_token = f"aB3dEf9012345678gH-{URL_TOKEN}"
    store.track_series("credtest", "s2", "Series", f"{BASE}/series/s2?auth_key={URL_TOKEN}")
    store.track_series("credtest", "s3", "Series", f"{BASE}/priv/{path_token}/series")
    store.mark_checked("credtest", "s2", error=f"HTTP 403 at {BASE}/list?sig={URL_TOKEN}")
    # requests' own wording for a connection failure names a relative path
    store.mark_checked("credtest", "s3", error=f"Max retries exceeded with url: /list?sig={URL_TOKEN} "
                                               f"and {BASE}/priv/{path_token}/p1.jpg")
    health.record_failure("credtest", "BOT_CHALLENGE",
                          f"BOT_CHALLENGE at {BASE}/priv/{path_token} -- automated requests stopped.")
    health.record_failure("credtest", "HTTP_ERROR", f"url: /token/eyJhb.{URL_TOKEN}.sig?x=1 (Caused by)")
    # a chapter that failed, for a title and for the CBZ auto-save
    failed = f"BOT_CHALLENGE at {BASE}/priv/{path_token}/1.jpg -- automated requests stopped."
    store.record_import_retry("credtest", "s2", 5, [("c1", "One", "failed", failed)])
    store.set_tracked_save("credtest", "s2", True)
    with store.connect() as conn:
        store.put_save_pending(conn, "credtest", "s2", ["c1"])
    store.settle_saves("credtest", "s2", None, [], [("c1", failed, "BOT_CHALLENGE")])
    for owner in (5, store.CBZ_SAVES):
        assert [r["error"] for r in store.import_retry_rows("credtest", "s2", owner)] == [
            f"BOT_CHALLENGE at {BASE}/priv/[REDACTED]/1.jpg -- automated requests stopped."]
    store.save_poll_validators("credtest", "s2", (f"{BASE}/list?id=5&token={URL_TOKEN}", '"e1"', ""))
    store.save_poll_validators("credtest", "s3", (f"{BASE}/list?id=6&sig={URL_TOKEN}", '"e2"', ""))
    store.remember_images("src.example", f"{BASE}/read.php?id=5&sign={URL_TOKEN}", ["h1"])
    store.put_extraction("comic", "hash1", f"{BASE}/read.php?id=5&sign={URL_TOKEN}", {
        "picks": [{"id": 1}], "result": {"url": f"{BASE}/read.php?id=5&sign={URL_TOKEN}",
                                         "pages": [{"resource_url": f"{BASE}/img/1.jpg?sig={URL_TOKEN}"}],
                                         "next_url": f"{BASE}/read.php?id=6&sign={URL_TOKEN}"}})
    health.record_failure("credtest", "HTTP_ERROR", f"ConnectionError: url: /x?sig={URL_TOKEN}")
    assert URL_TOKEN not in _db_dump()
    assert store.poll_validators("credtest", "s2")["url"] == f"{BASE}/list?id=5&token=[REDACTED]"
    assert store.poll_validators("credtest", "s3")["url"] == f"{BASE}/list?id=6&sig=[REDACTED]"
    assert store.get_extraction("comic", "hash1")["result"]["next_url"] == f"{BASE}/read.php?id=6&sign=[REDACTED]"
    # the key still tells chapters apart, and the same chapter under a new token is the same key
    assert store.hashes_seen_elsewhere("src.example", f"{BASE}/read.php?id=6", ["h1"]) == {"h1"}
    assert store.hashes_seen_elsewhere("src.example", f"{BASE}/read.php?id=5&sign=OTHER", ["h1"]) == set()


def test_the_proxy_signin_is_in_the_keys_file_not_in_sources_db(isolated_db, tmp_path, monkeypatch):
    """G2 of docs/sources-credential-audit.md: sources.db is backed up and
    copied; .env is left out of every backup."""
    import env_reader
    from services import sources_registry_service
    env = tmp_path / ".env"
    monkeypatch.setattr(env_reader, "default_env_path", lambda: str(env))
    sources_registry_service.set_proxy_url("http://alex:hunter2@proxy.example:8080")
    assert "hunter2" not in _db_dump() and "alex" not in _db_dump()
    assert "hunter2" in env.read_text()
    # Nothing a client can read carries it either.
    assert "hunter2" not in json.dumps(sources_registry_service.get_settings())


def _sources_db_files():
    """The live sources.db, its -wal file and every pre-upgrade copy of it."""
    from db import upgrade_snapshot
    copies = Path(upgrade_snapshot.folder())
    return [p for p in [Path(store.db_path()), Path(store.db_path() + "-wal"),
                        *(copies.glob("*/sources.db") if copies.is_dir() else [])] if p.is_file()]


def test_the_startup_move_leaves_the_old_proxy_signin_nowhere_on_disk(isolated_db, tmp_path, monkeypatch):
    """G2 of docs/sources-credential-audit.md, the rest of it: the whole
    value an older version stored is split at the server's start with
    secure_delete and a VACUUM, so the password stays in no free page or
    -wal frame, and the copy taken before the upgrade keeps the address
    alone. Two values are planted, since a row the old version overwrote
    without secure_delete leaves its earlier text in the page's free block."""
    import env_reader
    from db import upgrade_snapshot
    from services import sources_registry_service
    monkeypatch.setattr(env_reader, "default_env_path", lambda: str(tmp_path / ".env"))
    monkeypatch.setattr(upgrade_snapshot, "_taken", None)
    assert store.get_setting("http_proxy_url") == ""   # the file exists and is current
    with sqlite3.connect(store.db_path()) as conn:   # as the older version wrote it
        conn.execute("PRAGMA secure_delete = OFF")   # SQLite's default; some builds turn it on
        for password in ("first-pw", "hunter2"):
            conn.execute("INSERT INTO settings(key, value) VALUES('http_proxy_url', ?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (json.dumps(f"http://alex:{password}@proxy.example:8080"),))
            conn.commit()
    assert upgrade_snapshot.take("2.0.0", "2.1.0") is True
    assert sources_registry_service.move_proxy_signin_to_env() is True
    assert store.get_setting("http_proxy_url") == "http://proxy.example:8080"
    assert "hunter2" in (tmp_path / ".env").read_text()
    files = _sources_db_files()
    assert len(files) >= 2 and any(p.parent != Path(store.db_path()).parent for p in files)
    for path in files:
        data = path.read_bytes()
        assert b"hunter2" not in data and b"first-pw" not in data, path.name
    with sqlite3.connect(next(p for p in files if p.name == "sources.db" and p.parent.parent.name == "pre-upgrade")) as conn:
        assert conn.execute("SELECT value FROM settings WHERE key='http_proxy_url'").fetchone() == (
            '"http://proxy.example:8080"',)


def test_a_failed_vacuum_after_the_move_does_not_lose_the_signin(isolated_db, tmp_path, monkeypatch):
    """The row is replaced before the checkpoint and VACUUM run; a failure
    there must not count as a failed write, or the .env pair is put back to
    empty and the password is nowhere."""
    import env_reader
    from services import sources_registry_service
    monkeypatch.setattr(env_reader, "default_env_path", lambda: str(tmp_path / ".env"))
    store.set_setting("http_proxy_url", "http://alex:hunter2@proxy.example:8080")

    def broken(conn):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(store, "_vacuum_after_scrub", broken)
    assert sources_registry_service.move_proxy_signin_to_env() is True
    assert store.get_setting("http_proxy_url") == "http://proxy.example:8080"
    assert "hunter2" in (tmp_path / ".env").read_text()


def _user_version():
    with store.connect() as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


def test_rows_older_code_wrote_are_scrubbed_once_at_first_open(isolated_db, monkeypatch):
    """A sources.db from before the stored_* helpers (or a restored backup of
    one) is rewritten through them the first time it is opened, with the cache
    rows re-keyed so they are still hits, and the pass is not repeated."""
    cache = RawCache("keep_originals")
    cached = f"{BASE}/ok/c?token={URL_TOKEN}"
    cache.put(cached, b"page")
    chapter = f"{BASE}/read.php?id=5&sign="
    store.track_series("credtest", "s1", "Series", f"{BASE}/series/s1")
    assert _user_version() == store.SCRUBBED_VERSION
    with sqlite3.connect(store.db_path()) as conn:     # what older code left behind
        conn.execute("PRAGMA user_version = 0")
        conn.execute("UPDATE cache_index SET url=?", (cached,))
        conn.execute("UPDATE tracked_series SET url=?, last_check_error=?",
                     (f"{BASE}/series/s1?auth_key={URL_TOKEN}", f"403 at {BASE}/l?sig={URL_TOKEN}"))
        conn.execute("INSERT INTO source_health(source, consecutive_failures, last_error) "
                     "VALUES('credtest', 1, ?)", (f"Challenge at {BASE}/x?token={URL_TOKEN}",))
        conn.execute("INSERT INTO access_attempts(source, url, data, created_at) VALUES(?, ?, ?, 1)",
                     ("credtest", f"{BASE}/x?token={URL_TOKEN}",
                      json.dumps({"lines": [f"FAILED -- {BASE}/x?token={URL_TOKEN}"]})))
        conn.execute("INSERT INTO source_capabilities(source, data, updated_at) VALUES(?, ?, 1)",
                     ("credtest", json.dumps({"tiers": {"STATIC_HTTP": {
                         "detail": f"CLOUDFLARE_CHALLENGE at {BASE}/x?sig={URL_TOKEN}"}}})))
        conn.execute("INSERT INTO chapter_poll_validators(source, series_id, url, etag, updated_at) "
                     "VALUES('credtest', 's1', ?, '\"e1\"', 1)", (f"{BASE}/list?id=5&token={URL_TOKEN}",))
        conn.execute("INSERT INTO extraction_cache(kind, content_hash, url, data, created_at) "
                     "VALUES('comic', 'h', ?, ?, 1)",
                     (f"{BASE}/read.php?id=5&sign={URL_TOKEN}",
                      json.dumps({"picks": [1], "result": {"next_url": f"{BASE}/r?id=6&sig={URL_TOKEN}"}})))
        conn.execute("INSERT INTO extraction_cache(kind, content_hash, url, data, created_at) "
                     "VALUES('comic', 'broken', ?, ?, 1)", (f"{BASE}/r", f"not json ?sig={URL_TOKEN}"))
        conn.executemany("INSERT INTO seen_images(domain, sha256, chapter_url) VALUES(?, ?, ?)",
                         [("src.example", "img1", f"src.example/read.php?id=5&sign={URL_TOKEN}"),
                          ("src.example", "img1", f"src.example/read.php?id=5&sign={URL_TOKEN}2"),
                          ("src.example", "img1", "src.example/read.php?id=7"),
                          # a row from before the key existed: the raw URL, scheme and all
                          ("src.example", "img2", f"{BASE}/read.php?id=8&sign={URL_TOKEN}")])
    store._initialised.clear()                         # the next start of the app

    dump = _db_dump()
    assert URL_TOKEN not in dump and "[REDACTED]" in dump
    assert _user_version() == store.SCRUBBED_VERSION
    assert RawCache("keep_originals").get(cached) == b"page"
    assert store.list_tracked_series()[0]["url"] == f"{BASE}/series/s1"
    saved = store.poll_validators("credtest", "s1")
    with http.conditional_poll(**saved) as poll:
        assert poll.conditional_headers(f"{BASE}/list?id=5&token={URL_TOKEN}") == {"If-None-Match": '"e1"'}
    with store.connect() as conn:
        keys = sorted(r["chapter_url"] for r in conn.execute("SELECT chapter_url FROM seen_images"))
    assert keys == [f"{BASE}/read.php?id=8&sign=[REDACTED]", "src.example/read.php?id=5&sign=[REDACTED]",
                    "src.example/read.php?id=7"]
    assert store.hashes_seen_elsewhere("src.example", f"{BASE}/read.php?id=9", ["img1"]) == {"img1"}
    # the scrubbed legacy row is still "this chapter", not another one
    assert store.hashes_seen_elsewhere("src.example", f"{BASE}/read.php?id=8&sign=NEWTOKEN", ["img2"]) == set()
    assert store.get_extraction("comic", "h")["result"]["next_url"] == f"{BASE}/r?id=6&sig=[REDACTED]"

    rewrites = []
    monkeypatch.setattr(store, "_rewrite_column", lambda *a: rewrites.append(a))
    store._initialised.clear()
    store.connect().close()
    assert rewrites == []
