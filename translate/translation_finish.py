"""
translation_finish.py -- what happens after a translation run writes its lines:
the untranslated count, the "aligned" -> "translated" status, and the shared
finish step shared by the translate jobs.
"""
import contextlib
import json
import logging
import time

import applog
from core import kept_as_checked
import db
from translate import sentence_groups
import source_change
from engine_backends import engine_registry, pricing, llm_tasks, paid_calls
from glossary import glossary_substitution
from translate import word_replacements


def untranslated_line_count(drama_id: int) -> int:
    """Lines with source text but no translation yet, as saved right now."""
    return sum(1 for r in db.load_line_texts(drama_id)
               if (r.zh or "").strip() and not (r.en or "").strip())


def may_become_translated(drama_id: int) -> bool:
    """Whether a finished translation may set the status to "translated": a dubbed or exported
    title was built from the lines as they were, and a re-translation must not move it back."""
    return (db.get_drama(drama_id) or {}).get("status") not in db.LATER_THAN_TRANSLATED


def mark_translated_if_complete(drama_id: int) -> bool:
    """Moves a title from "aligned" to "translated" once every line with
    source text has a translation. Called after any write that can fill the
    last blank, so the status follows the lines whichever path wrote them.
    Only an exact "aligned" is promoted: "dubbed" and "exported" are later
    stages and must never go back, and a title with no source text has
    nothing translated."""
    drama = db.get_drama(drama_id)
    if not drama or drama.get("status") != "aligned":
        return False
    rows = db.load_line_texts(drama_id)
    if not any((r.zh or "").strip() for r in rows):
        return False
    if untranslated_line_count(drama_id) != 0:
        return False
    return db.promote_to_translated(drama_id, expected="aligned")


def repair_stale_aligned_statuses() -> int:
    """One-time, idempotent startup repair for titles left at "aligned" with
    every line already translated; touches no other status. Returns how
    many were corrected. The candidates come from one grouped query rather
    than loading each title's lines, which made app start wait on every
    backlog title."""
    with contextlib.closing(db.get_conn()) as conn:
        ids = [r[0] for r in conn.execute(
            "SELECT d.id FROM dramas d JOIN lines l ON l.drama_id = d.id "
            "WHERE d.status = 'aligned' GROUP BY d.id "
            "HAVING SUM(TRIM(COALESCE(l.zh, '')) != '') > 0 "
            "AND SUM(TRIM(COALESCE(l.zh, '')) != '' AND TRIM(COALESCE(l.en, '')) = '') = 0"
        ).fetchall()]
    fixed = sum(1 for drama_id in ids if mark_translated_if_complete(drama_id))
    if fixed:
        logging.getLogger(__name__).info(
            "Corrected %d title(s) stuck at 'aligned' with every line translated.", fixed)
    return fixed


def _summary_engine_is_paid(summary_engine, summary_engine_choice) -> bool:
    name = summary_engine_choice or getattr(summary_engine, "name", "")
    # paid_calls.is_paid, not FREE_ENGINES: a hosted Ollama tag is billed too.
    return (paid_calls.is_paid(name, summary_engine)
            and not getattr(summary_engine, "free_tier", False))


def own_lines_callbacks(drama_id: int, lines, on_saved, keep_checked: bool = False):
    """(save_cb, notes_cb, skipped ids) for translate_lines_with_engine:
    `en` is written only where the database still holds the English and
    the source text the run loaded, so an edit saved mid-run is kept and
    English for a source that has since changed never lands. A Reflect
    critique arrives before its batch is saved, so it is held until that
    save and dropped for a line whose write was skipped: it describes text
    that never landed. on_saved(lines written) runs after each save (provenance).
    keep_checked: a line ticked Checked since the load is kept like an edit."""
    id_by_idx = {ln.idx: ln.id for ln in lines if getattr(ln, "id", None) is not None}
    skipped, pending = set(), []
    guard = ("zh", "reviewed") if keep_checked else ("zh",)

    def save_cb(ls):
        skipped.update(db.save_lines(drama_id, ls, fields=("en",), only_if_unchanged=True,
                                     guard_fields=guard) or ())
        notes = [n for n in pending if id_by_idx.get(n.get("line_idx")) not in skipped]
        pending.clear()
        if notes:
            db.save_translation_notes(drama_id, notes, id_by_idx=id_by_idx)
        on_saved([ln for ln in ls if getattr(ln, "id", None) not in skipped])

    return save_cb, pending.extend, skipped


def _log_finish_step(drama_id: int, step: str, started: float, n_lines: int,
                     engine: str = "", outcome: str = "") -> None:
    """One log line per slow finish step. The job's "Finish" stage is a single
    number, so this is the only record of which step (the summary call runs on
    an engine that can differ from the translation's) made it long."""
    applog.get_logger().info(
        "finish step %s for title %s: %.1fs, %d lines%s%s", step, drama_id,
        time.monotonic() - started, n_lines, f", engine {engine}" if engine else "",
        f", {outcome}" if outcome else "")


def _save_version_logged(drama_id: int, lines, label: str, engine_choice: str, engine) -> None:
    started = time.monotonic()
    db.save_translation_version(drama_id, lines, label=label, engine=engine_choice,
                                model=getattr(engine, "model", ""), make_active=True)
    _log_finish_step(drama_id, "translation version", started, len(lines))


def _store_episode_summary(drama_id: int, summary_engine, summary_engine_choice, stage_cb=None,
                           character_names=None) -> None:
    drama = db.get_drama(drama_id) or {}
    stored = drama.get("episode_summary")
    if (stored or "").strip() and stored != drama.get("episode_summary_by_run"):
        return  # the person's text: it stays, so a new one would be paid for and dropped
    engine_name = summary_engine_choice or getattr(summary_engine, "name", "")
    model = getattr(summary_engine, "model", "")
    fresh = db.load_line_objects(drama_id)
    # Its own timing stage: a local summary model has to load after a cloud run, which
    # the single Finish stage hid.
    if stage_cb is not None:
        stage_cb("Episode summary")
    started = time.monotonic()
    summary = llm_tasks.generate_episode_summary(
        fresh, summary_engine, character_names=character_names,
        usage_cb=lambda inp, out, cache_read=0, cache_write=0: db.log_usage(
            drama_id, engine_name, model, "episode_summary", inp, out,
            pricing.estimate_cost_for_engine(summary_engine, inp, out, cache_read, cache_write),
            cache_read_tokens=cache_read))
    _log_finish_step(drama_id, "episode summary", started, len(fresh), f"{engine_name}/{model}",
                     "ok" if summary else "no summary")
    if summary:
        db.save_run_summary(drama_id, summary, replacing=stored)


def _flag_for_review(drama_id: int, lines, landed: set, embed_texts, judge=None, stage_cb=None) -> None:
    """Review flags computed from the run's English: the optional source-match check
    (embed_texts, None skips it) on the lines this run's English landed on. `judge`
    confirms the lines that check doubts. Reading speed is not flagged here: the owner
    does not want lines in Review for it; the Export action still checks on request."""
    started = time.monotonic()
    if embed_texts is not None:
        from engine_backends import alignment_check
        # Its own timing stage: on a CPU Ollama the embedding and the judge can take
        # minutes, which the Finish stage around it would hide.
        if stage_cb is not None:
            stage_cb("Source match check")
        try:
            unchecked = []
            alignment_check.flag_mismatches([ln for ln in lines if ln.id in landed], embed_texts,
                                            unchecked=unchecked, judge=judge)
            if unchecked:
                # Quietly skipping them would read as "checked and fine".
                logging.getLogger(__name__).warning(
                    "source-match check could not score %d of this run's lines (embedding "
                    "failed for them); they were left unchecked", len(unchecked))
        except Exception:
            # An optional extra check must not fail a finished translation.
            logging.getLogger(__name__).exception("source-match check failed")
        if stage_cb is not None:
            stage_cb("Finish (version)")
    _log_finish_step(drama_id, "review flags", started, len(lines),
                     "with source-match" if embed_texts is not None else "")


def _still_the_runs(fresh, lines, enforce_ids) -> list:
    """The freshly loaded lines among enforce_ids whose source and English
    are still the ones the run translated and wrote."""
    run_text = {ln.id: (ln.zh or "", ln.en or "") for ln in lines
                if getattr(ln, "id", None) is not None}
    return [ln for ln in fresh if ln.id in enforce_ids
            and run_text.get(ln.id) == (ln.zh or "", ln.en or "")]


def _substitute(own_fresh, substitute_terms, sentence_source) -> dict:
    """Applies the exact terms to each line's English in place; line id ->
    (English before, after) for the lines it changed."""
    substituted = {}
    for ln in own_fresh:
        if ln.en:
            before = ln.en
            ln.en = substitute_terms(ln.en, sentence_source.get(ln.id, ln.zh))
            if ln.en != before:
                substituted[ln.id] = (before, ln.en)
    return substituted


def _sentence_sources(fresh, groups) -> dict:
    """Line id -> the source of the whole sentence the run translated the line
    in. Translate by sentence splits one sentence's English across its parts,
    so a term in part 1's source can land in part 2's English."""
    zh = {ln.id: ln.zh or "" for ln in fresh}
    out = {}
    for ids in groups:
        joined = sentence_groups.join_fragments([zh.get(i, "") for i in ids])
        out.update((i, joined) for i in ids)
    return out


def _correct_exact_terms(drama_id, lines, own_fresh, substitute_terms, sentence_source,
                         spare_checked: bool, replace_checked_ids) -> None:
    """Saves the exact-term substitution and mirrors it onto the run's own `lines`."""
    correctable = [ln for ln in own_fresh if not kept_as_checked(
        ln, spare_checked or (replace_checked_ids is not None and ln.id not in replace_checked_ids))]
    substituted = _substitute(correctable, substitute_terms, sentence_source)
    # Compare-and-set: an edit saved since the run's load is kept too.
    guard = ("zh", "reviewed") if spare_checked or replace_checked_ids is not None else ("zh",)
    for lid in db.save_lines(drama_id, correctable, fields=("en",), only_if_unchanged=True,
                             guard_fields=guard):
        substituted.pop(lid, None)
    # The density check reads the run's own copies: give them
    # the substituted English that is now in the database.
    for ln in lines:
        if ln.id in substituted:
            ln.en = substituted[ln.id][1]
    # The substitution is part of the machine translation: a line whose
    # provenance matched before still matches, so it isn't mistaken for
    # a hand-edited one.
    db.carry_line_provenance(drama_id, substituted)


def finish_translation_run(drama_id: int, lines, engine, engine_choice: str, style_preset: str,
                           glossary_terms, errors, cancelled: bool = False,
                           summary_engine=None, summary_engine_choice: str | None = None,
                           line_scoped: bool = False,
                           summary_monthly_cap_usd: float | None = None,
                           flags_needing_recheck: set | None = None, *, enforce_ids, embed_texts=None,
                           sentence_parts=(), stage_cb=None, judge=None, cancel_check=None,
                           character_names=None, keep_checked: bool = False,
                           force_retranslate: bool = True, replace_checked_ids=None) -> bool:
    """What happens after translate_pipeline.translate_lines_with_engine
    returns, shared by the translate jobs so they can't drift: applies
    enforce_exact glossary terms, flags reading-speed-dense lines, saves
    the run as the active translation version, and persists its batch
    failures (dramas.last_translate_errors).

    The drama is marked "translated" only once no line is left
    untranslated. A run stopped short -- batch failures, the cost cap, a
    cancel -- leaves the status as it was, so the drama stays in Library's
    untranslated selection. A cancelled run saves no version: it isn't a
    finished translation to compare against.

    summary_engine, if given, generates this episode's running
    summary ONCE, here -- only once the drama actually reaches "translated"
    and only for a non-cancelled run -- and stores it on the drama row for
    the next episode of the same series to read forward. A summary the person
    typed or changed is kept instead, with no call made. None (the
    default) skips this entirely, e.g. when no engine could be built for
    it; a missing/unreachable summary engine must never fail the
    translation run itself. summary_monthly_cap_usd: Settings' monthly
    spending cap; a paid summary engine is skipped once it's used up
    (checked right before the call). None or 0 means no cap.

    line_scoped marks a run restricted to some lines (e.g. a retry
    of one content-blocked line on another engine): it must not replace
    the drama's recorded translation_engine, which describes the whole-
    drama run, nor its last_translate_errors, nor save a new active
    translation version.

    Returns False, recording nothing, if every line this run translated
    has since been replaced (e.g. a new transcription finished meanwhile)
    -- its writes were no-ops, and a version or status would describe
    lines that no longer exist.

    enforce_ids: the run's own line ids, the only English it may write:
    the exact-term substitution touches only those line ids, and
    only where the database still holds the English this run wrote. A
    line whose English or source differs (its write was skipped because
    it was edited mid-run, or it was edited since) is the user's: no
    substitution, and no flag computed from this run's text. A flag is
    saved only while the line's source, English, timing and flag in the
    database are still what it was computed from (the flag can be a
    reading-speed or a content-blocked one); the ids of lines that changed
    during the run are added to flags_needing_recheck (a set, if given).

    sentence_parts: the line ids of each sentence the run translated as one.

    keep_checked: a line ticked Checked while the run worked is the user's too, even
    when the English they ticked is this run's: a substitution would untick it.

    force_retranslate: False for a run that sends only untranslated lines. Its
    substitution leaves Checked lines alone whatever keep_checked says: nobody asked
    that run to replace them. They are still checked for review flags.

    replace_checked_ids: for a run of some lines only (a chapter range), the lines whose
    Checked English may be replaced; Checked lines outside it are left alone. None = any.

    cancel_check, if given, is asked after the review flags: a cancel that arrived
    during them (the source-match check) skips the episode summary, though the
    finished translation is still saved as a version."""
    # First: the exact-term substitution below changes `en` in the database,
    # which the compare-and-set on this run's English would then refuse.
    source_change.save_cleared_flags(drama_id, lines)
    enforced = [t for t in (glossary_terms or []) if t.get("enforce_exact")]
    substitute_terms, fixes_text = word_replacements.with_replacements(
        glossary_substitution.build_hard_term_substituter(enforced), drama_id, bool(enforced))
    # One load only: the substitution's compare-and-set guards against
    # edits after this read, so deciding which lines are still the run's
    # from a second, earlier read would let an edit in between through.
    fresh = db.load_line_objects(drama_id)
    own_fresh = [ln for ln in _still_the_runs(fresh, lines, enforce_ids)
                 if not kept_as_checked(ln, keep_checked)]
    landed = {ln.id for ln in own_fresh}
    # The version saved below must hold an edit the run kept, or restoring
    # it later would bring this run's English back over the edit.
    kept = {ln.id: ln.en for ln in fresh if ln.id not in landed}
    for ln in lines:
        ln.en = kept.get(ln.id, ln.en)
    if fixes_text:
        _correct_exact_terms(drama_id, lines, own_fresh, substitute_terms,
                             _sentence_sources(fresh, sentence_parts),
                             keep_checked or not force_retranslate, replace_checked_ids)

    # Saved unconditionally: translate_lines_with_engine may already have set a content_blocked flag
    # on some lines, and that has to reach the database too, or it
    # only ever exists on this run's in-memory copies.
    _flag_for_review(drama_id, lines, landed, embed_texts, judge, stage_cb)
    if cancel_check is not None and cancel_check():
        summary_engine = None
    # Compare-and-set on the analysed text too: an edit saved after the
    # read above must not get a flag computed from this run's English.
    stale = db.save_lines(drama_id, [ln for ln in lines if ln.id in landed],
                          fields=("flag", "flag_note"), only_if_unchanged=True,
                          guard_fields=("zh", "en", "start", "end"))
    if flags_needing_recheck is not None:
        flags_needing_recheck.update(stale)

    line_ids = [ln.id for ln in lines if getattr(ln, "id", None) is not None]
    if line_ids and not db.line_ids_exist(drama_id, line_ids):
        return False

    # A line-scoped run (e.g. a one-line retry) touches only its own
    # lines, so it neither saves a new active version (which would be
    # labelled with the retry engine) nor replaces the drama's persisted
    # record of a whole run's failures.
    if not cancelled and not line_scoped:
        label = f"{engine_choice} · {style_preset}"
        if engine_choice in engine_registry.FREE_ENGINES or getattr(engine, "free_tier", False):
            label = f"[testing: {engine_choice}] {label}"
        _save_version_logged(drama_id, lines, label, engine_choice, engine)
    # Persisted, not just shown once: if the app restarts, the record of
    # what failed (and why some lines are untranslated) must not vanish.
    fields = {}
    if not line_scoped:
        fields["last_translate_errors"] = (json.dumps(errors, ensure_ascii=False)
                                           if errors else None)
        # Only an engine that differs from the stored one: writing marks it chosen, and
        # a run that used the stored engine (the creation stamp included) chose nothing.
        if engine_choice != (db.get_drama(drama_id) or {}).get("translation_engine"):
            fields["translation_engine"] = engine_choice
    db.update_drama(drama_id, **fields)
    promoted = (untranslated_line_count(drama_id) == 0 and may_become_translated(drama_id)
                and db.promote_to_translated(drama_id))

    if (summary_engine is not None and summary_monthly_cap_usd
            and _summary_engine_is_paid(summary_engine, summary_engine_choice)):
        _cap, refusal = pricing.resolve_cost_cap(
            None, summary_monthly_cap_usd, db.get_month_spend())
        if refusal:
            summary_engine = None
    if promoted and not cancelled and summary_engine is not None:
        _store_episode_summary(drama_id, summary_engine, summary_engine_choice, stage_cb, character_names)
    return True
