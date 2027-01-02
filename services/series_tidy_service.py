"""Tidying one-title series: lists the ones named after their only title and, for the ones the owner ticks, removes the empty ones or turns the rest into that title's own hidden glossary."""

import contextlib
import json
import os
import secrets
import sqlite3
from datetime import datetime, timezone

import db
from lib.errors import InvalidInputError
from services import auth_service, drama_service, ownership_service

COPY_SUBDIR = ("backups", "series-tidy")
COPIES_KEPT = 3
_SAVED_COUNTS = ("glossary_terms", "characters", "translation_memory", "dismissals", "word_replacements",
                 "style_profiles")
_LEFT_OUT = {
    "name": "named something other than their title",
    "in_use": "in use by a shared glossary, auto-run or a streamer name",
    "own_glossary": "their title already keeps a separate glossary",
    "busy": "a job is running on their title",
}


def _same_name(series_name, title: dict) -> bool:
    key = db.glossary_term_key(series_name)
    return bool(key) and key in {db.glossary_term_key(title.get("title_en")), db.glossary_term_key(title.get("title_zh"))}


def _holds_saved_data(counts: dict, row: dict) -> bool:
    return bool(counts["has_instructions"] or any(counts[k] for k in _SAVED_COUNTS)
                or (row.get("default_settings") or "").strip() or (row.get("speaker_colours") or "").strip())


def _auto_run_on(raw) -> bool:
    try:
        state = json.loads(raw) if raw else {}
    except ValueError:
        return False
    return isinstance(state, dict) and state.get("on") is True


def _in_use(row: dict) -> bool:
    return bool(row.get("shared_group_id") or (row.get("streamer") or "").strip()
                or _auto_run_on(row.get("auto_pipeline")))


def _classify(row: dict, hidden: set) -> tuple:
    """(item, left_out_reason): one or the other is None. A series with other than one title, or one
    that is already hidden, is neither: it is a normal series."""
    if row["id"] in hidden:
        return None, None
    titles = db.list_dramas_by_series(row["id"])
    if len(titles) != 1:
        return None, None
    title = titles[0]
    if not _same_name(row.get("name"), title):
        return None, "name"
    if _in_use(row):
        return None, "in_use"
    linked = db.get_title_glossary_series(title["id"])
    if linked is not None and linked != row["id"]:
        return None, "own_glossary"
    if drama_service.job_running_for_drama(title["id"]):
        return None, "busy"
    counts = db.series_content_counts(row["id"]) or {}
    saved = _holds_saved_data(counts, row) if counts else True
    return {"series_id": row["id"], "name": row["name"], "title_id": title["id"],
            "title": (title.get("title_en") or title.get("title_zh") or "").strip(),
            "media_type": title.get("media_type"), "outcome": "keep" if saved else "remove",
            "glossary_terms": counts.get("glossary_terms", 0), "characters": counts.get("characters", 0),
            "_counts": counts}, None


def preview() -> dict:
    """What tidying would offer. `left_out` counts one-title series named after their title that are
    not offered, by reason, so the screen can say how many and why. Only the empty ones come
    pre-ticked."""
    hidden = db.glossary_only_series_ids()
    items, left_out = [], {}
    for row in db.list_series():
        item, why = _classify(row, hidden)
        if item:
            items.append({**{k: v for k, v in item.items() if k != "_counts"}, "pre_ticked": item["outcome"] == "remove"})
        elif why:
            left_out[why] = left_out.get(why, 0) + 1
    return {"items": items, "left_out": [{"reason": _LEFT_OUT[k], "count": n} for k, n in left_out.items()]}


def _save_copy() -> str:
    """A copy of library.db taken before anything is changed. Returns its file name only."""
    folder = os.path.join(db.LIBRARY_DIR, *COPY_SUBDIR)
    os.makedirs(folder, exist_ok=True)
    name = f"library-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{secrets.token_hex(2)}.db"
    path = os.path.join(folder, name)
    try:
        with contextlib.closing(db.get_conn()) as src, contextlib.closing(sqlite3.connect(path)) as dst:
            src.backup(dst)
    except BaseException:
        # A half-written copy would count as one of the kept ones.
        with contextlib.suppress(OSError):
            os.remove(path)
        raise
    old = sorted(n for n in os.listdir(folder) if n.startswith("library-") and n.endswith(".db"))[:-COPIES_KEPT]
    for n in old:
        with contextlib.suppress(OSError):
            os.remove(os.path.join(folder, n))
    return name


def _own_names(item: dict) -> list:
    base = (item["title"] or f"Title {item['title_id']}")[:100]
    name = f"{base} (title {item['title_id']})"
    return [name] + [f"{name} {secrets.token_hex(3)}" for _ in range(4)]


def apply(principal, series_ids) -> dict:
    """Tidies the ticked series that are still offered. Saves a copy of the library first, then one
    series at a time: an empty one is deleted (its title is kept as No series); one holding names, terms or
    characters is renamed into the title's own hidden glossary and keeps its id, so what a run uses is unchanged."""
    if not isinstance(series_ids, list) or not series_ids or len(series_ids) > 2000 \
            or not all(type(i) is int for i in series_ids):
        raise InvalidInputError("Pick the series to tidy.")
    hidden = db.glossary_only_series_ids()
    rows = {r["id"]: r for r in db.list_series()}
    todo, skipped = [], []
    for sid in dict.fromkeys(series_ids):
        item, _why = _classify(rows[sid], hidden) if sid in rows else (None, None)
        (todo if item else skipped).append(item or {"series_id": sid})
    if not todo:
        return {"saved_copy": None, "removed": [], "kept_with_title": [], "skipped": [s["series_id"] for s in skipped]}
    copy = _save_copy()
    removed, kept = [], []
    for item in todo:
        sid = item["series_id"]
        # Decided on what was read above; anything saved since (or a setting the counts don't cover) stops it.
        fresh, _why = _classify(next((r for r in db.list_series() if r["id"] == sid), {"id": sid}), set())
        if not fresh or fresh["outcome"] != item["outcome"]:
            skipped.append({"series_id": sid})
            continue
        if item["outcome"] == "remove":
            result = db.delete_series(sid, expected=item["_counts"])
            done = bool(result and result["deleted"])
            (removed if done else skipped).append(item if done else {"series_id": sid})
        else:
            done = bool(db.adopt_as_title_glossary(sid, item["title_id"], _own_names(item)))
            (kept if done else skipped).append(item if done else {"series_id": sid})
    auth_service.write_audit(ownership_service.user_id(principal), "series.tidy",
                             f"removed={len(removed)} kept_with_title={len(kept)} skipped={len(skipped)}")
    return {"saved_copy": copy,
            "removed": [{"series_id": i["series_id"], "name": i["name"], "title": i["title"]} for i in removed],
            "kept_with_title": [{"series_id": i["series_id"], "name": i["name"], "title": i["title"]} for i in kept],
            "skipped": [s["series_id"] for s in skipped]}
