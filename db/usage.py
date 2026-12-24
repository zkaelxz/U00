"""Usage and cost logging: the usage log, monthly spend and its reset,
re-costing, the per-drama and library totals, and the standalone translate
tool's history. The tables are created by db.init_db."""

import contextlib
import contextvars
import datetime
import logging
import sqlite3
import threading
from lib import clock
from typing import List

import db


# ---------------------------------------------------------------------------
# Usage/cost logging
# ---------------------------------------------------------------------------

# Called with each logged cost. A higher layer registers here because db
# cannot import it (job_timing counts spend toward a job's stage).
_spend_listeners = []
# Called with (user_id, job_id or None) after a costed row is logged for an
# account, so the per-member monthly limit can stop the job that crossed it.
_member_spend_listeners = []
# Who the spending is for. A background job sets it for its run (it is copied
# into the worker threads that run engine calls); outside a job the API
# request's signed-in user is asked for through _spender_lookup.
_spender = contextvars.ContextVar("baihe_spender", default=(None, None))
_spender_lookup = None
_price_unknown_lookup = None


def on_spend(listener):
    _spend_listeners.append(listener)


def on_member_spend(listener):
    _member_spend_listeners.append(listener)


def set_spender_lookup(lookup) -> None:
    """Registers the request-time lookup (lib.acting.acting_user_id)."""
    global _spender_lookup
    _spender_lookup = lookup


def set_price_unknown_lookup(lookup) -> None:
    """Registers whether an engine's price is unknown right now (engine_registry.price_unknown)."""
    global _price_unknown_lookup
    _price_unknown_lookup = lookup


def _price_unknown(engine) -> bool:
    try:
        return bool(_price_unknown_lookup and _price_unknown_lookup(engine))
    except Exception:
        return False


@contextlib.contextmanager
def spending_for(user_id, job_id=None):
    """Rows logged inside the block are this user's (None: the PC owner),
    spent by job `job_id` when it is one."""
    token = _spender.set((user_id, job_id))
    try:
        yield
    finally:
        _spender.reset(token)


def run_spending_for(user_id, target, *args, **kwargs):
    """target(*args, **kwargs) inside spending_for(user_id); top-level so a
    functools.partial of it crosses into a process job."""
    with db.spending_for(user_id):
        return target(*args, **kwargs)


def current_spender():
    user_id = _spender.get()[0]
    if user_id is None and _spender_lookup is not None:
        try:
            user_id = _spender_lookup()
        except Exception:
            user_id = None
    return user_id if isinstance(user_id, int) and not isinstance(user_id, bool) else None


# Rows the database could not take (locked past the busy timeout, disk full), as
# (library file, row). The money is spent either way, so they count toward the caps
# and are written with the next row; only closing the app first loses them.
_unsaved = []
_unsaved_lock = threading.Lock()
# One writer at a time, so no waiting row is inserted twice. Not _unsaved_lock: a cap
# check must not wait for a busy database.
_flush_lock = threading.Lock()


def _save_rows(rows: list) -> None:
    with contextlib.closing(db.get_conn()) as conn:
        # A title deleted while its request was running: keep the spend, without the
        # title, as ON DELETE SET NULL does for the rows it already had.
        conn.executemany("""
            INSERT INTO usage_log (drama_id, engine, model, operation, input_tokens,
                                    output_tokens, estimated_cost_usd, created_at, cache_read_tokens,
                                    user_id)
            VALUES ((SELECT id FROM dramas WHERE id = :drama_id), :engine, :model, :operation,
                    :input_tokens, :output_tokens, :estimated_cost_usd, :created_at,
                    :cache_read_tokens, :user_id)
        """, rows)
        conn.commit()


def _forget_unsaved(entries: list) -> None:
    done = {id(entry) for entry in entries}
    with _unsaved_lock:
        _unsaved[:] = [entry for entry in _unsaved if id(entry) not in done]


def _flush_unsaved(path: str) -> None:
    with _flush_lock:
        with _unsaved_lock:
            entries = [entry for entry in _unsaved if entry[0] == path]
        if entries:
            _save_rows([row for _path, row in entries])
            # Only once committed: a cap check during a slow write must still see them.
            _forget_unsaved(entries)


def _unsaved_rows(since: str) -> list:
    with _unsaved_lock:
        return [row for path, row in _unsaved if path == db.DB_PATH and row["created_at"] >= since]


def log_usage(drama_id: int | None, engine: str, model: str, operation: str,
              input_tokens: int = 0, output_tokens: int = 0, estimated_cost_usd: float = 0.0,
              cache_read_tokens: int = 0):
    """input_tokens is the whole prompt; cache_read_tokens is the part of
    it a provider served from its prompt cache. The row records who the
    spending is for (current_spender), None for the PC owner or unknown.
    A call whose price is unknown is stored without a cost (NULL): $0 would
    pass it off as free wherever spend is shown.

    Never raises for a busy or full database: the request is already paid for, and an
    error here would fail its result, or make a retrying caller pay for it again."""
    user_id, job_id = db.current_spender(), _spender.get()[1]
    cost = None if _price_unknown(engine) else estimated_cost_usd
    entry = (db.DB_PATH, {"drama_id": drama_id, "engine": engine, "model": model, "operation": operation,
                 "input_tokens": input_tokens, "output_tokens": output_tokens,
                 "estimated_cost_usd": cost, "created_at": clock.utcnow().isoformat(),
                 "cache_read_tokens": cache_read_tokens or 0, "user_id": user_id})
    with _unsaved_lock:
        _unsaved.append(entry)
    try:
        _flush_unsaved(entry[0])
    except sqlite3.OperationalError as exc:
        logging.getLogger(__name__).warning("usage row not saved yet, kept for the next one: %s", exc)
    except Exception:
        # Not a passing problem: a row the table refuses must not block every later one.
        _forget_unsaved([entry])
        raise
    for listener in _spend_listeners:
        try:
            listener(cost or 0.0)
        except Exception:
            pass
    if user_id is not None and cost:
        for listener in _member_spend_listeners:
            try:
                listener(user_id, job_id)
            except Exception:
                pass


MONTHLY_SPEND_RESET_KEY = "monthly_spend_reset_at"


def get_month_spend_reset_at(now: datetime.datetime | None = None):
    """The saved reset time (UTC ISO) while it applies to this month, else None.
    A reset from an earlier month is ignored so the new month starts at its
    own first day without anyone having to undo it. A marker that is not a
    datetime or lies after `now` (clock was ahead when Reset was pressed, or a
    restored library.db) is ignored too: honouring it would count ~nothing and
    silently switch the monthly cap off."""
    now = now or clock.utcnow()
    saved = db.get_app_setting(db.MONTHLY_SPEND_RESET_KEY)
    if not isinstance(saved, str):
        return None
    try:
        when = datetime.datetime.fromisoformat(saved)
    except ValueError:
        return None
    if when.tzinfo is not None:
        when = when.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return when.isoformat() if month_start <= when <= now else None


def _month_start(now, since_reset: bool) -> str:
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
    if since_reset:
        start = db.get_month_spend_reset_at(now) or start
    return start


def get_logged_month_spend(now: datetime.datetime | None = None, since_reset: bool = True) -> float:
    """Estimated spend logged so far in the current calendar month (UTC),
    across the whole library: only rows at or after an active reset unless
    `since_reset=False` (the full month, for stats and display)."""
    since = _month_start(now or clock.utcnow(), since_reset)
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(estimated_cost_usd), 0) AS spent FROM usage_log WHERE created_at >= ?",
            (since,)).fetchone()
    return float(row["spent"]) + sum(r["estimated_cost_usd"] or 0 for r in _unsaved_rows(since))


def get_imported_month_spend(now: datetime.datetime | None = None) -> float:
    """The part of the full month's logged spend that a backup import brought
    in (rows from another library dated this month). It still counts toward
    the cap: it is the same person's money."""
    now = now or clock.utcnow()
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(estimated_cost_usd), 0) AS spent FROM usage_log "
            "WHERE created_at >= ? AND imported_at IS NOT NULL",
            (_month_start(now, False),)).fetchone()
    return float(row["spent"])


def get_month_spend(now: datetime.datetime | None = None, since_reset: bool = True) -> float:
    """What the monthly cap is checked against: the logged spend since an
    active reset plus the estimates of bulk batches not billed yet (a batch's
    usage is logged only when its results land, hours later).
    `since_reset=False` is the full month's logged spend, for stats and display."""
    if not since_reset:
        return db.get_logged_month_spend(now, since_reset=False)
    return db.get_logged_month_spend(now) + sum(db.unbilled_bulk_usd_by_user().values())


def get_month_spend_by_user(now: datetime.datetime | None = None) -> dict:
    """{user_id: spend} this month, counted like get_user_month_spend, for
    every member with logged or pending spend."""
    since = _month_start(now or clock.utcnow(), True)
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(
            "SELECT user_id, COALESCE(SUM(estimated_cost_usd), 0) AS spent FROM usage_log "
            "WHERE created_at >= ? AND user_id IS NOT NULL GROUP BY user_id",
            (since,)).fetchall()
    spend = {r["user_id"]: float(r["spent"]) for r in rows}
    for row in _unsaved_rows(since):
        if row["user_id"] is not None:
            spend[row["user_id"]] = spend.get(row["user_id"], 0.0) + (row["estimated_cost_usd"] or 0)
    for user_id, usd in db.unbilled_bulk_usd_by_user().items():
        if user_id is not None:
            spend[user_id] = spend.get(user_id, 0.0) + usd
    return spend


def get_month_unpriced_calls(now: datetime.datetime | None = None, since_reset: bool = True) -> dict:
    """{user_id: calls} this month whose price is unknown, which every spend figure
    leaves out; None is the PC owner. `since_reset` as in get_month_spend."""
    since = _month_start(now or clock.utcnow(), since_reset)
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(
            "SELECT user_id, COUNT(*) AS calls FROM usage_log "
            "WHERE created_at >= ? AND estimated_cost_usd IS NULL GROUP BY user_id", (since,)).fetchall()
    calls = {r["user_id"]: int(r["calls"]) for r in rows}
    for row in _unsaved_rows(since):
        if row["estimated_cost_usd"] is None:
            calls[row["user_id"]] = calls.get(row["user_id"], 0) + 1
    return calls


def get_logged_user_month_spend(user_id: int, now: datetime.datetime | None = None) -> float:
    since = _month_start(now or clock.utcnow(), True)
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(estimated_cost_usd), 0) AS spent FROM usage_log "
            "WHERE created_at >= ? AND user_id = ?", (since, user_id)).fetchone()
    return float(row["spent"]) + sum(r["estimated_cost_usd"] or 0 for r in _unsaved_rows(since)
                                     if r["user_id"] == user_id)


def get_user_month_spend(user_id: int, now: datetime.datetime | None = None) -> float:
    """What a member's own monthly limit is checked against: their logged
    spend since an active reset plus their bulk batches not billed yet."""
    return db.get_logged_user_month_spend(user_id, now) + db.unbilled_bulk_usd_for_user(user_id)


def usage_recost_candidates(models) -> list:
    """Usage rows of exactly `models` with a real stored cost. Rows already
    re-costed are included: a later price correction may lower them again,
    and the apply step skips any whose figure already matches."""
    marks = ",".join("?" * len(models))
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(
            "SELECT id, model, operation, input_tokens, output_tokens, cache_read_tokens, "
            "estimated_cost_usd, created_at FROM usage_log "
            f"WHERE estimated_cost_usd > 0 AND model IN ({marks})",
            tuple(models)).fetchall()
    return [dict(r) for r in rows]


def apply_usage_recost(updates) -> int:
    """`updates` is [(row_id, expected_old_cost, new_cost), ...]. A row's
    first original is kept in estimated_cost_usd_before_recost (never
    overwritten by a later re-cost, so Undo returns the logged figure), and
    a row that changed since it was read is skipped. All in one transaction;
    returns how many rows were written."""
    written = 0
    conn = db.get_conn()
    try:
        # IMMEDIATE, not a deferred BEGIN: see the WAL note in get_conn.
        conn.execute("BEGIN IMMEDIATE")
        for row_id, old, new in updates:
            written += conn.execute(
                "UPDATE usage_log SET estimated_cost_usd_before_recost = "
                "COALESCE(estimated_cost_usd_before_recost, estimated_cost_usd), "
                "estimated_cost_usd = ? WHERE id = ? AND estimated_cost_usd = ?",
                (new, row_id, old)).rowcount
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return written


def undo_usage_recost() -> int:
    """Puts every re-costed row's saved cost back; returns how many rows."""
    with contextlib.closing(db.get_conn()) as conn:
        n = conn.execute(
            "UPDATE usage_log SET estimated_cost_usd = estimated_cost_usd_before_recost, "
            "estimated_cost_usd_before_recost = NULL "
            "WHERE estimated_cost_usd_before_recost IS NOT NULL").rowcount
        conn.commit()
    return n


def get_usage_summary(drama_id: int | None = None, visible_to: int | None = None):
    """Returns {"input_tokens", "output_tokens", "estimated_cost_usd", "call_count"} --
    totals for one drama, or the whole library if drama_id is None.
    `visible_to` (auth B2, library totals only): only calls logged against
    a drama that user may see (calls with no drama are left out)."""
    with contextlib.closing(db.get_conn()) as conn:
        if not drama_id and visible_to is not None:
            clause, params = db.drama_visible_sql("d", visible_to)
            row = conn.execute(f"""
                SELECT COALESCE(SUM(input_tokens),0) as input_tokens,
                       COALESCE(SUM(output_tokens),0) as output_tokens,
                       COALESCE(SUM(cache_read_tokens),0) as cache_read_tokens,
                       COALESCE(SUM(estimated_cost_usd),0) as estimated_cost_usd,
                       COUNT(*) as call_count,
                       COUNT(*) - COUNT(estimated_cost_usd) as unpriced_calls
                FROM usage_log u JOIN dramas d ON d.id = u.drama_id WHERE {clause}
            """, params).fetchone()
        elif drama_id:
            row = conn.execute("""
                SELECT COALESCE(SUM(input_tokens),0) as input_tokens,
                       COALESCE(SUM(output_tokens),0) as output_tokens,
                       COALESCE(SUM(cache_read_tokens),0) as cache_read_tokens,
                       COALESCE(SUM(estimated_cost_usd),0) as estimated_cost_usd,
                       COUNT(*) as call_count,
                       COUNT(*) - COUNT(estimated_cost_usd) as unpriced_calls
                FROM usage_log WHERE drama_id = ?
            """, (drama_id,)).fetchone()
        else:
            row = conn.execute("""
                SELECT COALESCE(SUM(input_tokens),0) as input_tokens,
                       COALESCE(SUM(output_tokens),0) as output_tokens,
                       COALESCE(SUM(cache_read_tokens),0) as cache_read_tokens,
                       COALESCE(SUM(estimated_cost_usd),0) as estimated_cost_usd,
                       COUNT(*) as call_count,
                       COUNT(*) - COUNT(estimated_cost_usd) as unpriced_calls
                FROM usage_log
            """).fetchone()
    return dict(row)


def get_spend_for_dramas(drama_ids) -> float:
    """Everything logged against these titles, ever (chunked under SQLite's variable limit)."""
    ids = list(dict.fromkeys(int(i) for i in drama_ids))
    total = 0.0
    with contextlib.closing(db.get_conn()) as conn:
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            total += float(conn.execute(
                f"SELECT COALESCE(SUM(estimated_cost_usd), 0) FROM usage_log WHERE drama_id IN ({marks})",
                chunk).fetchone()[0] or 0.0)
    return total


def get_drama_spend_by_operation(drama_id: int) -> dict:
    """{operation: estimated USD} for everything logged against one title, ever."""
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(
            "SELECT COALESCE(operation, ''), COALESCE(SUM(estimated_cost_usd), 0) FROM usage_log "
            "WHERE drama_id = ? GROUP BY operation", (drama_id,)).fetchall()
    return {op: float(total or 0.0) for op, total in rows}


def get_usage_by_drama(visible_to: int | None = None):
    """Per-drama cost breakdown, joined with drama titles, for the dashboard.
    Includes translation_engine so the dashboard can show "$0.00 (free)"
    for a free engine instead of a bare, ambiguous-looking $0.00.
    `visible_to` (auth B2): only dramas that user may see."""
    where, params = "", []
    if visible_to is not None:
        clause, params = db.drama_visible_sql("d", visible_to)
        where = "WHERE " + clause
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(f"""
            SELECT d.id, d.title_en, d.title_zh, d.translation_engine,
                   COALESCE(SUM(u.input_tokens),0) as input_tokens,
                   COALESCE(SUM(u.output_tokens),0) as output_tokens,
                   COALESCE(SUM(u.cache_read_tokens),0) as cache_read_tokens,
                   COALESCE(SUM(u.estimated_cost_usd),0) as estimated_cost_usd,
                   COUNT(u.id) as call_count,
                   COUNT(u.id) - COUNT(u.estimated_cost_usd) as unpriced_calls,
                   COALESCE(SUM(lower(u.model) LIKE '%-cloud' OR lower(u.model) LIKE '%:cloud'), 0)
                       as cloud_call_count
            FROM dramas d LEFT JOIN usage_log u ON u.drama_id = d.id
            {where}
            GROUP BY d.id ORDER BY estimated_cost_usd DESC
        """, params).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Standalone translate tool history
# ---------------------------------------------------------------------------

def save_translate_history(source_language: str, target_language: str, engine: str,
                           source_text: str, translated_text: str, user_id: int | None = None) -> int:
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("""
            INSERT INTO translate_history (source_language, target_language, engine,
                                            source_text, translated_text, created_at, user_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (source_language, target_language, engine, source_text, translated_text,
              clock.utcnow().isoformat(), user_id))
        conn.commit()
        new_id = db.inserted_id(cur)
    return new_id


def list_translate_history(limit: int = 50, visible_to: int | None = None) -> List[dict]:
    """Most recent first. `visible_to` (auth B2): only that user's own rows
    (rows with no user -- the PC, the extension -- are for admins and the
    local owner, who pass None)."""
    # owner_found and owner_display_name name each row's account (ownership_service.owner_name).
    select = ("SELECT h.*, u.id AS owner_found, u.display_name AS owner_display_name "
              "FROM translate_history h LEFT JOIN users u ON u.id = h.user_id ")
    with contextlib.closing(db.get_conn()) as conn:
        if visible_to is None:
            rows = conn.execute(
                select + "ORDER BY h.created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        else:
            rows = conn.execute(
                select + "WHERE h.user_id = ? "
                "ORDER BY h.created_at DESC LIMIT ?", (visible_to, limit)).fetchall()
    return [dict(r) for r in rows]


def clear_translate_history():
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("DELETE FROM translate_history")
        conn.commit()
