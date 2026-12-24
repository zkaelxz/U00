"""
bulk_apply.py -- applies finished bulk results (translation, flag,
consistency, emotion, translation notes) to a drama's CURRENT lines, by line
id. Reflect's stages are in bulk_reflect.py; which applier runs for a job is
decided in bulk_poll.py.
"""
import json
from typing import NamedTuple

from bulk.bulk_translate import BATCH_PRICE_FACTOR, zh_hash
from core import kept_as_checked
import db
from translate import emotion
from en_cleanup import drop_em_dashes
import source_change
from engine_backends import pricing, shared, flag_reasons
from engine_backends import line_text
from engine_backends.translation_guard import allowed_source_runs, unusable_reply
from glossary import glossary_substitution
from translate import translation_notes
from translate import word_replacements
from lib.errors import NotFoundError
from translate.translation_finish import may_become_translated, mark_translated_if_complete, untranslated_line_count


def require_bulk_job(bulk_job_id: int) -> dict:
    job = db.get_bulk_job(bulk_job_id)
    if job is None:
        raise NotFoundError(f"Bulk job {bulk_job_id} no longer exists.")
    return job


class _ApplyContext(NamedTuple):
    row_by_id: dict
    ids_by_key: dict
    current: list
    cur_by_id: dict


def _load_apply_context(bulk_job_id: int, drama_id: int, with_current: bool = True) -> _ApplyContext:
    """The bulk job's submitted rows indexed by line id and request key,
    and (unless the stage reads lines itself) the drama's CURRENT lines --
    the state every applier compares the submission against."""
    row_by_id, ids_by_key = {}, {}
    for r in db.list_bulk_job_lines(bulk_job_id):
        row_by_id[r["line_id"]] = r
        ids_by_key.setdefault(r["request_key"], []).append(r["line_id"])
    current = db.load_line_objects(drama_id) if with_current else []
    return _ApplyContext(row_by_id, ids_by_key, current, {ln.id: ln for ln in current})


def _log_generic_usage(job: dict, usage: dict, usage_kind: str):
    if usage and usage.get("input_tokens"):
        db.log_usage(
            job["drama_id"], job["engine"], job["model"], usage_kind,
            usage.get("input_tokens", 0), usage.get("output_tokens", 0),
            pricing.estimate_cost(
                job["model"], usage.get("input_tokens", 0), usage.get("output_tokens", 0),
                usage.get("cache_read_tokens", 0), usage.get("cache_write_tokens", 0))
            * BATCH_PRICE_FACTOR,
            cache_read_tokens=usage.get("cache_read_tokens", 0))


def junk_check(job: dict):
    """A function (line, reply) -> why that reply can't be written as the line's
    English, or None: the same per-reply check the live path runs (empty, JSON,
    reasoning text, source script, absurd length). A batch result has no
    re-ask, so a rejected line stays blank and is flagged for the next run.
    The Translate "check replies" setting set to off turns it off here too."""
    args = job.get("translate_args") or {}
    if args.get("check_replies") is False:
        return lambda ln, reply: None
    runs = allowed_source_runs(args.get("glossary_terms"), args.get("style_guidelines", ""))
    return lambda ln, reply: unusable_reply(ln.zh, reply, runs)


def flag_rejected(ln, reply: str, reason: str) -> None:
    """The rejected text stays in the note (as for a source-changed line), so a
    reply the check got wrong can be copied back by hand."""
    if not ln.flag:
        ln.flag = "uncertain_translation"
        ln.flag_note = f"check: the model's reply for this line was unusable ({reason}): {reply[:2000]}"


def _parse_strict(text: str, expected_ids: list) -> dict:
    """Only an id-keyed JSON object is accepted for a bulk result (as on
    the live path). Keys outside this request's own ids are ignored. A reply
    the provider cut off at its output limit keeps its finished pairs, which
    a plain malformed reply must not (a half-written string is not a line)."""
    truncated = isinstance(text, shared.TruncatedReply)
    stripped = (text or "").strip()
    for fence in ("```json", "```"):
        stripped = stripped.replace(fence, "")
    return shared.parse_id_keyed_json(stripped, expected_ids, truncated=truncated)


def _save_flags(job: dict, current: list, counts: dict, guard=()) -> set:
    """Compare-and-set flag save; the ids it left unwritten. A source-changed
    flag that didn't land isn't counted."""
    new = {ln.id for ln in current if ln.flag == "bulk_source_changed" != ln.orig["flag"]}
    left = db.save_lines(job["drama_id"], current, fields=("flag", "flag_note"),
                         only_if_unchanged=True, guard_fields=guard)
    counts["flagged_source_changed"] -= len(new & left)
    return left


def _save_applied_english(job: dict, current: list, counts: dict, label: str):
    did = job["drama_id"]
    keep_checked = (job.get("translate_args") or {}).get("keep_checked")
    # Compare-and-set against the load: an edit saved since then is kept,
    # and nothing lands that was computed from text or timing changed since.
    kept = db.save_lines(did, [ln for ln in current if ln.en != ln.orig["en"]], fields=("en",),
                         only_if_unchanged=True, guard_fields=("zh", "reviewed") if keep_checked else ("zh",))
    _save_flags(job, current, counts, ("zh", "en", "start", "end"))
    counts["applied"] -= len(kept)
    counts["kept_your_edit"] += len(kept)
    if counts["applied"]:
        # From the database, not `current`: restoring the version must not
        # bring stale English back over an edit kept above.
        db.save_translation_version(did, db.load_line_objects(did), label=label,
                                    engine=job["engine"], model=job["model"] or "", make_active=True)
        # Applying SOME lines must not claim the whole drama is translated.
        db.update_drama(job["drama_id"], translation_engine=job["engine"])
        if (untranslated_line_count(job["drama_id"]) == 0
                and may_become_translated(job["drama_id"])):
            db.promote_to_translated(job["drama_id"])
    return kept


def _english_landed(bulk_job_id: int, drama_id: int) -> bool:
    """Whether any submitted line's English differs from what it was at
    submission: an apply that failed after that point must not run again."""
    row_by_id = {r["line_id"]: r for r in db.list_bulk_job_lines(bulk_job_id)}
    return any((ln.en or "") != (row_by_id[ln.id]["en_at_submit"] or "")
               for ln in db.load_line_objects(drama_id) if ln.id in row_by_id)


def apply_bulk_results(bulk_job_id: int, results) -> dict:
    """Applies (request_key, text, usage, error) results to the drama's
    CURRENT lines, by line id. Returns counts of what happened.

    The results are already paid for, so an apply that fails before any
    English was written (a locked database) is run once more from the same
    results in memory; usage already logged is not logged twice. After English
    has landed it is never repeated."""
    results = list(results)
    logged = set()
    try:
        return _apply_bulk_results_once(bulk_job_id, results, logged)
    except Exception:
        if _english_landed(bulk_job_id, require_bulk_job(bulk_job_id)["drama_id"]):
            raise
    return _apply_bulk_results_once(bulk_job_id, results, logged)


def _apply_bulk_results_once(bulk_job_id: int, results: list, logged: set) -> dict:
    job = require_bulk_job(bulk_job_id)
    row_by_id, ids_by_key, current, cur_by_id = _load_apply_context(bulk_job_id, job["drama_id"])
    args = job.get("translate_args") or {}
    enforced = [t for t in (args.get("glossary_terms") or []) if t.get("enforce_exact")]
    substitute_terms, fixes_text = word_replacements.with_replacements(
        glossary_substitution.build_hard_term_substituter(enforced), job["drama_id"], bool(enforced))
    counts = {"applied": 0, "dropped_deleted": 0, "flagged_source_changed": 0,
              "kept_your_edit": 0, "missing": 0, "failed_requests": 0, "unknown_requests": 0,
              "rejected": 0}
    unusable = junk_check(job)

    for key, text, usage, error in results:
        if usage and usage.get("input_tokens") and key not in logged:
            db.log_usage(
                job["drama_id"], job["engine"], job["model"], "translate_bulk",
                usage.get("input_tokens", 0), usage.get("output_tokens", 0),
                pricing.estimate_cost(
                    job["model"], usage.get("input_tokens", 0), usage.get("output_tokens", 0),
                    usage.get("cache_read_tokens", 0), usage.get("cache_write_tokens", 0))
                * BATCH_PRICE_FACTOR,
                cache_read_tokens=usage.get("cache_read_tokens", 0))
            logged.add(key)
        if key not in ids_by_key:
            counts["unknown_requests"] += 1
            continue
        request_ids = ids_by_key[key]
        if error or text is None:
            counts["failed_requests"] += 1
            counts["missing"] += len(request_ids)
            continue
        try:
            parsed = _parse_strict(text, request_ids)
        except Exception:
            # One unreadable reply must not throw away the paid replies beside it.
            counts["failed_requests"] += 1
            counts["missing"] += len(request_ids)
            continue
        for lid in request_ids:
            translation = (parsed.get(str(lid)) or "").strip()
            if not translation:
                counts["missing"] += 1
                continue
            ln = cur_by_id.get(lid)
            if ln is None:
                counts["dropped_deleted"] += 1
                continue
            if zh_hash(ln.zh) != row_by_id[lid]["zh_hash"]:
                counts["flagged_source_changed"] += 1
                if not ln.flag:
                    ln.flag = "bulk_source_changed"
                    ln.flag_note = f"Bulk result not applied: {translation}"
                continue
            if ((ln.en or "") != (row_by_id[lid]["en_at_submit"] or "")
                    or kept_as_checked(ln, args.get("keep_checked", False))):
                counts["kept_your_edit"] += 1
                continue
            if reason := unusable(ln, translation):
                counts["rejected"] += 1
                flag_rejected(ln, translation, reason)
                continue
            if fixes_text:
                translation = substitute_terms(translation, ln.zh)
            ln.en = drop_em_dashes(translation, ln.zh)
            source_change.clear_for_new_english(ln)
            counts["applied"] += 1

    _save_applied_english(job, current, counts, f"{job['engine']} bulk · {args.get('style_preset', '')}")
    # Nothing newly applied can still complete the title (lines typed meanwhile).
    mark_translated_if_complete(job["drama_id"])
    return counts


def _reply_array(text):
    """The JSON array a flag, consistency or notes reply holds, or None when
    the provider cut it off or it isn't one. A request answered with None was
    paid for and applied nothing, so it is counted, not taken as "no findings"."""
    if isinstance(text, shared.TruncatedReply):
        return None
    value = shared.load_json_reply(text, None)
    return value if isinstance(value, list) else None


def _stale_line(ln, expected_hash: str) -> bool:
    """A line whose source has been deleted, or whose text no longer
    hashes to what it was at submission -- the drop-or-flag guard every
    kind below applies before touching anything, same as apply_bulk_results'
    own zh_hash check."""
    return ln is None or zh_hash(ln.zh) != expected_hash


def apply_flag_results(bulk_job_id: int, results) -> dict:
    """Applies review-queue flags (submit_bulk_flag) by line id, with the
    same drop-or-flag-on-source-changed handling as apply_bulk_results,
    plus its own "kept your edit" check: a line whose .flag/.flag_note the
    user already changed since submission (state_at_submit) is left
    alone rather than overwritten."""
    job = require_bulk_job(bulk_job_id)
    row_by_id, ids_by_key, current, cur_by_id = _load_apply_context(bulk_job_id, job["drama_id"])
    counts = {"applied": 0, "dropped_deleted": 0, "flagged_source_changed": 0,
              "kept_your_edit": 0, "failed_requests": 0, "unknown_requests": 0,
              "unparsable_requests": 0, "unparsable_entries": 0}
    mine = set()

    for key, text, usage, error in results:
        _log_generic_usage(job, usage, "flag_review_bulk")
        if key not in ids_by_key:
            counts["unknown_requests"] += 1
            continue
        if error or text is None:
            counts["failed_requests"] += 1
            continue
        flagged = _reply_array(text)
        if flagged is None:
            # Still walk the lines: an edited source must be flagged even when the reply is unreadable.
            counts["unparsable_requests"] += 1
        by_id, bad = line_text.parse_flag_entries(flagged) if flagged is not None else ({}, 0)
        counts["unparsable_entries"] += bad
        for lid in ids_by_key[key]:
            row = row_by_id[lid]
            ln = cur_by_id.get(lid)
            if ln is None or _stale_line(ln, row["zh_hash"]):
                if ln is not None:
                    counts["flagged_source_changed"] += 1
                    if not ln.flag:
                        ln.flag = "bulk_source_changed"
                        ln.flag_note = "Source text changed while bulk flagging was pending -- re-run it"
                else:
                    counts["dropped_deleted"] += 1
                continue
            if flagged is None:
                continue
            state = json.loads(row["state_at_submit"]) if row.get("state_at_submit") else {}
            if (ln.flag, ln.flag_note or "") != (state.get("flag"), state.get("flag_note") or ""):
                counts["kept_your_edit"] += 1
                continue
            f = by_id.get(lid)
            if f is None or ln.flag in flag_reasons.SYSTEM_FLAG_REASONS:
                continue  # the model didn't flag this line -- nothing to apply, not an error
            reason = (f.get("reason") if f.get("reason") in flag_reasons.FLAG_REASONS
                     else "uncertain_translation")
            ln.flag = reason
            ln.flag_note = f.get("note", "")
            counts["applied"] += 1
            mine.add(lid)

    if counts["applied"] or counts["flagged_source_changed"]:
        # A review flag describes the English the model saw.
        kept = mine & _save_flags(job, current, counts, ("zh", "en"))
        counts["applied"] -= len(kept)
        counts["kept_your_edit"] += len(kept)
    return counts


def apply_consistency_results(bulk_job_id: int, results) -> dict:
    """Applies consistency-check issues (submit_bulk_consistency). An
    issue names a TERM, not a line (see build_consistency_prompt's own
    docstring), so there's no single line id to drop a stale issue by --
    instead, a whole WINDOW's issues are dropped together if any line in
    that window was edited or deleted since submission. Replaces the
    drama's consistency issues wholesale, same as a live check already
    does (db.save_consistency_issues) -- but only once at least one
    window's results were actually usable, so a bulk job that turned out
    entirely stale doesn't wipe out a still-valid earlier check."""
    job = require_bulk_job(bulk_job_id)
    row_by_id, ids_by_key, _, cur_by_id = _load_apply_context(bulk_job_id, job["drama_id"])
    counts = {"issues_found": 0, "dropped_windows": 0, "failed_requests": 0, "unknown_requests": 0,
              "unparsable_requests": 0}
    issues = []
    usable_windows = 0

    for key, text, usage, error in results:
        _log_generic_usage(job, usage, "consistency_check_bulk")
        if key not in ids_by_key:
            counts["unknown_requests"] += 1
            continue
        if error or text is None:
            counts["failed_requests"] += 1
            continue
        window_ids = ids_by_key[key]
        if any(_stale_line(cur_by_id.get(lid), row_by_id[lid]["zh_hash"]) for lid in window_ids):
            counts["dropped_windows"] += 1
            continue
        window_issues = _reply_array(text)
        if window_issues is None:
            counts["unparsable_requests"] += 1
            continue
        usable_windows += 1
        issues.extend(i for i in window_issues if isinstance(i, dict) and i.get("term"))

    counts["issues_found"] = len(issues)
    if usable_windows:
        db.save_consistency_issues(job["drama_id"], issues)
    return counts


def apply_emotion_results(bulk_job_id: int, results) -> dict:
    """Applies emotion tags (submit_bulk_emotion) by line id, with the
    same drop-or-flag-on-source-changed handling as apply_bulk_results,
    plus its own "kept your edit" check against whatever tag the line
    already had at submission (db.save_emotions is itself a per-line
    upsert, so applying this incrementally never disturbs any OTHER
    line's tag, live-set or from a different bulk job)."""
    job = require_bulk_job(bulk_job_id)
    row_by_id, ids_by_key, current, cur_by_id = _load_apply_context(bulk_job_id, job["drama_id"])
    existing = db.load_emotions(job["drama_id"])
    existing_by_id = {ln.id: existing.get(ln.idx) for ln in current}
    counts = {"applied": 0, "dropped_deleted": 0, "flagged_source_changed": 0,
              "kept_your_edit": 0, "failed_requests": 0, "unknown_requests": 0}
    to_save = {}
    changed_flag = False

    for key, text, usage, error in results:
        _log_generic_usage(job, usage, "emotion_detect_bulk")
        if key not in ids_by_key:
            counts["unknown_requests"] += 1
            continue
        if error or text is None:
            counts["failed_requests"] += 1
            continue
        tagged = emotion.parse_emotion_tags(text)
        for lid in ids_by_key[key]:
            row = row_by_id[lid]
            ln = cur_by_id.get(lid)
            if _stale_line(ln, row["zh_hash"]):
                if ln is not None:
                    counts["flagged_source_changed"] += 1
                    if not ln.flag:
                        ln.flag = "bulk_source_changed"
                        ln.flag_note = "Source text changed while bulk emotion tagging was pending"
                        changed_flag = True
                else:
                    counts["dropped_deleted"] += 1
                continue
            state = json.loads(row["state_at_submit"]) if row.get("state_at_submit") else None
            if state != existing_by_id.get(lid):
                counts["kept_your_edit"] += 1
                continue
            tag = tagged.get(lid)
            if tag is None:
                continue
            to_save[lid] = tag
            counts["applied"] += 1

    if to_save:
        # db.save_emotions expects its emotion_map keyed by line_idx (with
        # id_by_idx resolving idx -> id), not by line_id directly -- to_save
        # is keyed by line_id, so it's re-keyed by each line's CURRENT idx
        # here rather than passing line ids where idx values are expected.
        by_idx = {cur_by_id[lid].idx: tag for lid, tag in to_save.items()}
        id_by_idx = {cur_by_id[lid].idx: lid for lid in to_save}
        db.save_emotions(job["drama_id"], by_idx, id_by_idx=id_by_idx)
    if changed_flag:
        _save_flags(job, current, counts)
    return counts


def apply_notes_results(bulk_job_id: int, results) -> dict:
    """Applies translation notes (submit_bulk_translation_notes) by line
    id. Notes are additive (db.save_translation_notes upserts per
    drama+line+term, and leaves a person's note on the same line and term
    alone, counted as kept_your_edit). A line whose
    source changed or was deleted since submission is dropped, same
    as every other kind, since a note about since-changed text would be
    about the wrong thing."""
    job = require_bulk_job(bulk_job_id)
    row_by_id, ids_by_key, _, cur_by_id = _load_apply_context(bulk_job_id, job["drama_id"])
    counts = {"applied": 0, "dropped_deleted": 0, "flagged_source_changed": 0, "kept_your_edit": 0,
              "failed_requests": 0, "unknown_requests": 0, "unparsable_requests": 0}
    notes = []

    for key, text, usage, error in results:
        _log_generic_usage(job, usage, "translation_notes_bulk")
        if key not in ids_by_key:
            counts["unknown_requests"] += 1
            continue
        if error or text is None:
            counts["failed_requests"] += 1
            continue
        found = _reply_array(text)
        if found is None:
            # Still walk the lines so a changed source is counted.
            counts["unparsable_requests"] += 1
            found = []
        by_id = {}
        for n in found:
            if isinstance(n, dict) and n.get("note") and n.get("line_idx") is not None:
                try:
                    by_id.setdefault(int(n["line_idx"]), []).append(n)
                except (TypeError, ValueError):
                    continue
        for lid in ids_by_key[key]:
            ln = cur_by_id.get(lid)
            if _stale_line(ln, row_by_id[lid]["zh_hash"]):
                counts["dropped_deleted" if ln is None else "flagged_source_changed"] += 1
                continue
            for n in by_id.get(lid, []):
                n["line_id"] = lid
                n["note_type"] = n.get("note_type") if n.get("note_type") in translation_notes.NOTE_TYPES else "cultural"
                notes.append(n)
                counts["applied"] += 1

    if notes:
        counts["kept_your_edit"] = db.save_translation_notes(job["drama_id"], notes)
        counts["applied"] -= counts["kept_your_edit"]
    return counts
