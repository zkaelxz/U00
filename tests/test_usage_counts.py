"""Tests for the private feature-use counter: storage, buffering, aggregation, routes, and that nothing leaves the PC."""

import contextlib
import json
import os
import re
import sqlite3
import time

import pytest

import db
from services import library_backup_service as lbs
from services import library_restore_service as lrs
from services import library_user_backup_service as lubs
from services import settings_service, usage_counts_service as ucs
from services import diagnostics_gaps_service as gaps
from tests.test_library_admin_service import _backup_bytes, _new
from tests.test_restore_hardening import _tampered

ROOT = os.path.dirname(os.path.dirname(__file__))


@pytest.fixture(autouse=True)
def _empty_buffer():
    ucs.discard_pending()
    yield
    ucs.discard_pending()


def _rows():
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as c:
        return c.execute("SELECT day, kind, name, n FROM usage_counts ORDER BY kind, name").fetchall()


def _exec(sql, args=()):
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as c:
        c.execute(sql, args)
        c.commit()


# ---- storage ----------------------------------------------------------------

def test_table_has_no_person_columns_and_init_is_repeatable(isolated_db):
    db.init_db()
    db.init_db()
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as c:
        cols = [r[1] for r in c.execute("PRAGMA table_info(usage_counts)")]
    assert cols == ["day", "kind", "name", "n"]


def test_flush_adds_to_the_day_total_and_unknown_pages_are_dropped(isolated_db):
    assert ucs.record_page("library") and ucs.record_page("drama:review")
    assert not ucs.record_page("not-a-page") and not ucs.record_page(None) and not ucs.record_page("drama:x")
    ucs.record_page("library")
    ucs.flush()
    ucs.record_page("library")
    ucs.flush()
    got = {(k, n): c for _, k, n, c in _rows()}
    assert got == {("page", "library"): 3, ("page", "drama:review"): 1}
    assert ucs._pending == {}


def test_failed_flush_keeps_counts_and_never_raises(isolated_db, monkeypatch):
    ucs.record_page("jobs")
    monkeypatch.setattr(db, "add_usage_counts", lambda counts: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    ucs.flush()
    monkeypatch.undo()
    ucs.flush()
    assert [(k, n, c) for _, k, n, c in _rows()] == [("page", "jobs", 1)]


def test_prune_drops_rows_past_retention(isolated_db):
    old = time.strftime("%Y-%m-%d", time.localtime(time.time() - 401 * 86400))
    _exec("INSERT INTO usage_counts VALUES (?, 'page', 'library', 5)", (old,))
    ucs.record_page("jobs")
    ucs.flush()
    ucs.prune()
    assert [r[2] for r in _rows()] == ["jobs"]


def test_settings_changes_count_the_key_not_the_value(isolated_db):
    settings_service.set_settings({"default_locale": "en-GB", "bulk_auto_resume": False})
    ucs.flush()
    rows = [r for r in _rows() if r[1] == "setting"]
    assert sorted(r[2] for r in rows) == ["bulk_auto_resume", "default_locale"]
    assert "en-GB" not in json.dumps(rows)


def test_reset_discards_counts_made_before_it(isolated_db):
    ucs.record_page("library")
    ucs.discard_pending()
    ucs.flush()
    assert _rows() == []


# ---- job ids reduce to an allowlisted name ---------------------------------------

@pytest.mark.parametrize("job_id, expected", [
    ("transcribe_42", ("transcribe", False)),
    ("translate_7", ("translate", False)),
    ("voiceclips_12", ("voiceclips", True)),
    ("voicetest_12", ("voicetest", False)),
    ("model_download_Org-model-7b", ("model_download", False)),
    ("bulkpoll_99", ("bulkpoll", False)),
    ("glossary_name_report_5", ("glossary_name_report", False)),
    ("earmarks_3", ("earmarks", True)),
    ("library_auto_backup", ("library_auto_backup", True)),
    ("nightly_check", ("nightly_check", True)),
    ("sources_chapter_check", ("sources_chapter_check", True)),
    ("library_backup", ("library_backup", False)),
    ("sources_series_abc123", ("sources_series", False)),
    ("totally_unknown_9", ("other", False)),
    ("", ("other", False)),
])
def test_job_kind_keeps_no_ids(job_id, expected):
    name, automatic = ucs.job_kind(job_id)
    assert (name, automatic) == expected
    assert not re.search(r"\d", name)


# ---- the read aggregation ---------------------------------------------------------

def test_overview_aggregates_without_labels_owners_or_users(isolated_db):
    now = time.time()
    db.add_activity("transcribe_5", "Secret Title Chapter 1", 77, "done", now - 5, now, True)
    db.add_activity("earmarks_5", "Secret Title", None, "done", now - 5, now, False)
    db.add_activity("mystery_88", "x", 77, "done", now - 5, now, False)
    db.log_usage(None, "claude", "m", "translate", 1, 1, 0.1)
    db.log_usage(None, "claude", "m", "bad operation!", 1, 1, 0.1)
    _exec("UPDATE usage_log SET user_id = 4242")
    _exec("INSERT INTO usage_log (operation, created_at, imported_at) VALUES ('imported_op', ?, 'x')",
          (time.strftime("%Y-%m-%d"),))
    ucs.record_page("library")
    out = ucs.overview()
    text = json.dumps(out)
    for leak in ("Secret Title", "77", "4242", "imported_op", "bad operation", "transcribe_5", "mystery_88"):
        assert leak not in text, leak
    assert [r["name"] for r in out["jobs_manual"]] == ["other", "transcribe"] or \
        sorted(r["name"] for r in out["jobs_manual"]) == ["other", "transcribe"]
    assert [r["name"] for r in out["jobs_automatic"]] == ["earmarks"]
    assert sorted(r["name"] for r in out["ai"]) == ["other", "translate"]
    assert out["pages"] == [{"name": "library", "last30": 1, "total": 1}]
    assert out["since"] == time.strftime("%Y-%m-%d")
    assert "library" in out["known_pages"]


# ---- routes -------------------------------------------------------------------------

def test_page_route_counts_valid_names_only(local_client):
    assert local_client.post("/api/usage/page", json={"page": "settings"}).status_code == 204
    assert local_client.post("/api/usage/page", json={"page": "../etc"}).status_code == 204
    assert local_client.post("/api/usage/page", json={}).status_code == 204
    ucs.flush()
    assert [(k, n) for _, k, n, _ in _rows()] == [("page", "settings")]


def test_usage_read_is_for_the_pc_only_but_members_open_counts(isolated_db):
    from fastapi.testclient import TestClient
    from api.server import create_app
    from api.api_config import ApiSettings
    from tests.test_api_review_extras import REMOTE, _session
    member = TestClient(create_app(ApiSettings(auth_mode="on")), base_url=REMOTE, raise_server_exceptions=False)
    headers = _session("kid@example.com", "library.read")
    assert member.get("/api/diagnostics/usage", headers=headers).status_code in (401, 403)
    assert member.post("/api/usage/page", json={"page": "library"}, headers=headers).status_code == 204
    assert ucs.overview()["pages"][0]["name"] == "library"


def test_usage_read_works_on_the_pc(local_client):
    ucs.record_page("jobs")
    ok = local_client.get("/api/diagnostics/usage")
    assert ok.status_code == 200 and ok.json()["pages"][0]["name"] == "jobs"


def test_page_allowlist_covers_every_router_route_name():
    src = open(os.path.join(ROOT, "frontend", "src", "router.ts"), encoding="utf-8").read()
    start = src.index("export type Route =")
    block = src[start:src.index("\n\n", start)]
    names = set(re.findall(r"\{\s*name:\s*'([a-z-]+)'", block))
    assert names and names <= set(ucs.PAGE_NAMES), names - set(ucs.PAGE_NAMES)
    assert set(ucs.PAGE_NAMES) <= names, "a name left the router; drop it from PAGE_NAMES"


# ---- kept out of backups, kept across a restore -------------------------------------

def test_user_backup_classifies_the_table_empty():
    assert lubs.USER_BACKUP_TABLES["usage_counts"][0] == "empty"


def test_snapshot_for_every_backup_has_no_usage_counts(isolated_db, tmp_path):
    _exec("INSERT INTO usage_counts VALUES ('2026-01-01', 'page', 'library', 3)")
    dest = str(tmp_path / "snap.db")
    lbs._sanitized_snapshot(dest)
    with contextlib.closing(sqlite3.connect(dest)) as c:
        assert c.execute("SELECT COUNT(*) FROM usage_counts").fetchone()[0] == 0
    assert _rows()       # the live table is untouched


def test_restore_keeps_this_pcs_counts_not_the_backups(isolated_db):
    _new("A")
    _exec("INSERT INTO usage_counts VALUES ('2026-01-01', 'page', 'library', 3)")
    data = _tampered(_backup_bytes(), ["INSERT INTO usage_counts VALUES ('2020-01-01', 'page', 'watch', 99)"])
    lrs.restore_library_backup(data, db.LIBRARY_DIR)
    assert [(r[0], r[2], r[3]) for r in _rows()] == [("2026-01-01", "library", 3)]


# ---- nothing reaches reports --------------------------------------------------------

def test_support_report_and_bundle_carry_no_counts(isolated_db, monkeypatch):
    import io
    import zipfile
    marker_page, marker_setting = "online-history", "zz_marker_setting"
    ucs.record_page(marker_page)
    ucs.record_setting(marker_setting)
    ucs.flush()
    monkeypatch.setattr(gaps.diagnostics, "scan_hf_cache", lambda d=None: [])
    report = gaps.build_support_report()
    with zipfile.ZipFile(io.BytesIO(gaps.build_support_bundle())) as zf:
        everything = "\n".join([report] + [zf.read(n).decode("utf-8", "replace") for n in zf.namelist()])
    assert marker_setting not in everything and marker_page not in everything
    assert "usage_counts" not in everything


class TestUsageLoggerMeter:
    """usage_logger prices cache tokens like record_call and counts a run's paid calls on its meter."""

    @staticmethod
    def _engine():
        import types
        return types.SimpleNamespace(model="claude-sonnet-4-5")

    def test_four_numbers_are_priced_with_the_cache_tokens(self, isolated_db, monkeypatch):
        from engine_backends import paid_calls
        from engine_backends.pricing import estimate_cost_for_engine
        rows = []
        monkeypatch.setattr(db, "log_usage", lambda *a, **kw: rows.append((a, kw)))
        engine = self._engine()
        paid_calls.usage_logger(None, "claude", engine, "extension_translate")(1000, 500, 4000, 2000)
        (args, kwargs), = rows
        assert args[6] == pytest.approx(estimate_cost_for_engine(engine, 1000, 500, 4000, 2000))
        assert args[6] > estimate_cost_for_engine(engine, 1000, 500)
        assert kwargs["cache_read_tokens"] == 4000
        paid_calls.usage_logger(None, "claude", engine, "extension_translate")(10, 5)
        assert rows[1][1] == {}   # a two-number call is written as it always was

    def test_a_meter_set_at_creation_counts_paid_calls_only(self, isolated_db, monkeypatch):
        from engine_backends import paid_calls
        monkeypatch.setattr(db, "log_usage", lambda *a, **kw: None)
        monkeypatch.setattr(paid_calls, "FREE_ENGINES", {"free-local"})
        meter = paid_calls.RunMeter()
        with paid_calls.metering(meter):
            paid = paid_calls.usage_logger(None, "claude", self._engine(), "extension_translate")
            free = paid_calls.usage_logger(None, "free-local", self._engine(), "extension_translate")
        outside = paid_calls.usage_logger(None, "claude", self._engine(), "extension_translate")
        paid(1000, 500)
        paid(1000, 500)
        free(1000, 500)
        outside(1000, 500)
        assert meter.calls == 2 and meter.cost_usd > 0
