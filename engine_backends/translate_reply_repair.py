"""Owns what happens to a translate reply that came back empty, merged, shifted or leaking script."""

from typing import TYPE_CHECKING, Any

from translate import sentence_groups
import source_change
from . import medium_prompts
from .shared import TranslationCancelled, redact_secrets, stops_translate_run
from .line_text import keep_first_alternative, strip_echoed_label
from .translation_guard import FLAG_NOTE as MERGE_SHIFT_FLAG_NOTE
from .translation_guard import (HEADER_NOTE, IMPERIAL_NOTE, LOOP_REASON, NUMBER_NOTE, SCRIPT_LEAK_NOTE,
                                RejectedReason, added_chapter_header, changed_number, converted_to_imperial,
                                flag_unusable_replies, guard_batch, novel_script_leak, runaway_loop,
                                strip_invented_speaker_tag)
from en_cleanup import drop_em_dashes


class ReplyRepair:
    """Mixin for _TranslateRun: reads the run's fields (args, engine, translated, errors...) set there."""

    if TYPE_CHECKING:
        # The type checker can't see the fields and methods _TranslateRun supplies to this mixin.
        args: Any
        engine: Any
        translated: Any
        errors: Any
        groups: Any
        bi: Any
        character_names: Any
        guard_enabled: Any
        allowed_runs: Any
        split_by_length: Any
        looped: Any

        def _add_error(self, lines, error) -> Any: ...
        def _should_stop(self) -> Any: ...
        def _call_engine(self, chunk, chunk_context) -> Any: ...
        def _context_for(self, chunk, own_neighbours=False) -> Any: ...
        def _translate_chunk(self, chunk, own_neighbours=False) -> Any: ...

    def _apply_translations(self, chunk, translations, critiques, allow_bisect):
        if self.args.notes_cb and critiques is not None:
            notes = [{"line_idx": ln.idx, "term": "", "note_type": "reflection", "note": c}
                     for ln, c in zip(chunk, critiques) if c]
            if notes:
                self.args.notes_cb(notes)
        if len(translations) != len(chunk):
            self._add_error(chunk, f"engine returned {len(translations)} translation(s) for "
                                   f"{len(chunk)} line(s) -- left untranslated rather than "
                                   f"risk assigning a translation to the wrong line")
            return
        # request_translations_with_retry and the Reflect fallback pad
        # ids missing from the reply with "", so a cut-off reply still
        # matches in length; an empty result must not overwrite
        # anything or look like a success.
        fresh = []
        empty = self._keep_replies(chunk, translations, fresh)
        # Before the retry: a re-asked line is shown its neighbours' English, which must
        # already be the guarded reply, not a shifted one the guard would replace.
        self._check_replies(fresh, allow_bisect)
        # A forced rerun keeps the old English on a line the reply omitted (it may be the
        # user's own edit), so re-asking it would be the only path that rewrites it; a line
        # with no English yet would stay blank, so it is still asked again.
        keep = [ln for ln in empty if self.args.force_retranslate and (ln.en or "").strip()]
        reask = [ln for ln in empty if not any(ln is k for k in keep)]
        # A looping reply was answered, so unlike a lone missing id it has had no retry yet.
        looped = any(id(ln) in self.looped for ln in reask)
        if reask and (len(chunk) > 1 or len(reask) < len(chunk) or looped):
            retried = []
            left = {id(ln) for ln in keep + self._retry_smaller(reask, retried, depth=0)}
            empty = [ln for ln in chunk if id(ln) in left]  # in line order, for the error list
            self._check_replies(retried, allow_bisect)
        for ln in empty:
            if id(ln) in self.looped:
                flag_unusable_replies([ln], {ln.id: self.looped[id(ln)]})
        flag_unusable_replies(empty, getattr(self.engine, "last_rejected", None))
        if empty:
            self._add_error(empty, f"{len(empty)} of {len(chunk)} lines got no "
                                   f"translation (the reply left them out or its English failed "
                                   f"the reply check)")

    def _keep_replies(self, chunk, translations, fresh):
        """Writes each non-empty reply to its line, appending those lines to fresh;
        returns the lines whose reply was empty."""
        empty = []
        for ln, tr in zip(chunk, translations):
            self.looped.pop(id(ln), None)
            if (tr or "").strip():
                text = drop_em_dashes(keep_first_alternative(
                    strip_echoed_label(self.character_names.get(ln.speaker), tr)), ln.zh)
                if self._is_loop(ln, text):
                    self.looped[id(ln)] = RejectedReason(LOOP_REASON, text)
                    empty.append(ln)
                    continue
                ln.en = text
                source_change.clear_for_new_english(ln, self.args.replace_flags)
                self._flag_if_split(ln)
                self.translated.append(ln)
                fresh.append(ln)
            else:
                empty.append(ln)
        return empty

    def _is_loop(self, ln, reply) -> bool:
        # Runs on every engine, those the merged-or-shifted guard skips on Auto included.
        return self.args.check_replies is not False and runaway_loop(ln.zh, reply)

    def _check_replies(self, fresh, allow_bisect):
        # Sentence mode redistributes one sentence over its fragments, so
        # fragment lengths say nothing there.
        if (allow_bisect and not self.args.reflect and not self.groups
                and getattr(self.engine, "checks_replies", True) and self.guard_enabled):
            # Only this attempt's replies: a line it left out still holds its
            # old English (maybe the user's edit), which must not be re-asked or flagged.
            self._guard_merged_or_shifted(fresh)
        elif (allow_bisect and not self.groups and getattr(self.engine, "checks_replies", True)
                and medium_prompts.kind_for(self.args.drama_meta) == "novel"):
            # Source script in a novel is wrong whichever engine wrote it, so this
            # one check does not follow the engines the general guard is off for.
            self._guard_novel_script_leaks(fresh)

    def _flag_if_split(self, ln):
        """Baihe, not the model, chose where this part's English breaks, so it goes to review.
        A flagged line never joins a group (sentence_groups), so no flag is replaced."""
        if id(ln) in self.split_by_length:
            self.split_by_length.discard(id(ln))
            ln.flag = "uncertain_translation"
            ln.flag_note = sentence_groups.SPLIT_BY_LENGTH_NOTE

    _EMPTY_RETRY_DEPTH = 2
    # Gemma leaves the same ids out of a reply again when they are re-asked in a group (on a
    # 5,131-line novel, 83 of 132 empty lines after both halving rounds), so the lines still
    # empty then are asked one at a time, at most this many per batch, so a model refusing a
    # whole batch costs at most this many extra requests.
    _ONE_BY_ONE_MAX = 12

    def _retry_smaller(self, empty, fresh, depth):
        """Re-asks lines a reply left empty in halves, so a cut-off reply on a
        big batch doesn't leave a hole until the user reruns by hand, then the
        lines still empty one at a time. Bounded by depth; returns the lines
        that are still empty."""
        if not empty:
            return empty
        still = []
        if depth >= self._EMPTY_RETRY_DEPTH:
            # One budget for the whole batch: up to four quarters reach this depth.
            asked = empty[:max(0, self._one_by_one_left)]
            self._one_by_one_left -= len(asked)
            parts = [[ln] for ln in asked]
            still = empty[len(asked):]
        else:
            parts = [empty] if len(empty) == 1 else [empty[:len(empty) // 2], empty[len(empty) // 2:]]
        for part in parts:
            if self._should_stop():
                self._log_reask(part, depth, "not asked: the run is stopping")
                still.extend(part)
                continue
            try:
                # The batch's context is the lines before its first line; a line left out
                # near its end needs its own, now translated, neighbours.
                translations, _ = self._translate_chunk(part, own_neighbours=True)
            except Exception as e:
                # The first attempt's gap is what gets reported; a failed retry adds
                # nothing, unless it must end the run (a timed-out request may still
                # be running, a daily limit won't clear), and then the reason is shown.
                if stops_translate_run(e):
                    self.stop_run = True
                    self.errors.append({"batch_index": self.bi, "lines": [],
                                        "error": redact_secrets(str(e))})
                self._log_reask(part, depth, f"failed: {type(e).__name__}: {redact_secrets(str(e))[:200]}")
                still.extend(part)
                continue
            if len(translations) != len(part):
                self._log_reask(part, depth, f"got {len(translations)} answers")
                still.extend(part)
                continue
            missed = self._keep_replies(part, translations, fresh)
            if missed:
                self._log_reask(part, depth, f"{len(missed)} still empty")
            still.extend(self._retry_smaller(missed, fresh, depth + 1) if len(part) > 1 else missed)
        return still

    def _log_reask(self, part, depth, outcome):
        # Blank lines carry no note, so this is the only record of why a re-ask didn't fill them.
        import applog
        applog.get_logger().warning(
            f"translate batch {self.bi}: re-asking {len(part)} empty line(s) (round {depth + 1}): {outcome}")

    def _guard_novel_script_leaks(self, chunk):
        leaking = [ln for ln in chunk if novel_script_leak(ln.en)]
        if leaking:
            guard_batch(leaking, self._reask(), self._should_stop, novel=True)

    def _reask(self):
        def redo(lines_to_redo):
            context = self._context_for(lines_to_redo)
            if any(novel_script_leak(ln.en) for ln in lines_to_redo):
                # The style profile can ask for a character to stay as written; the
                # retry has to say that never applies to the English prose.
                context = dict(context, script_correction=True)
            try:
                redone = self._call_engine(lines_to_redo, context)
                # A short source gives the guard no length limit, so a loop could pass as the better reply.
                return (["" if self._is_loop(ln, tr or "") else tr for ln, tr in zip(lines_to_redo, redone)]
                        if len(redone) == len(lines_to_redo) else redone)
            except TranslationCancelled:
                return None
            except Exception as e:
                redacted = redact_secrets(str(e))
                if stops_translate_run(e):
                    # The run ends here, so the reason must reach the job's errors.
                    self.stop_run = True
                    self._add_error(lines_to_redo, redacted)
                import applog
                applog.get_logger().warning(f"merge/shift re-ask skipped for batch {self.bi}: {redacted}")
                return None
        return redo

    def _guard_merged_or_shifted(self, chunk):
        redo = self._reask()
        novel = medium_prompts.kind_for(self.args.drama_meta) == "novel"
        for ln, reason in guard_batch(chunk, redo, self._should_stop, self.allowed_runs, novel):
            # The merged-or-shifted note would be wrong for a lost quote, so that is retried only.
            if reason != "dialogue" and not ln.flag:
                ln.flag = "uncertain_translation"
                ln.flag_note = MERGE_SHIFT_FLAG_NOTE

    @staticmethod
    def _clean_novel_replies(chunk):
        for ln in chunk:
            ln.en = strip_invented_speaker_tag(ln.zh, ln.en)
            # Leaked script is certain, so it replaces the guard's softer "merged or shifted" note.
            if novel_script_leak(ln.en) and (not ln.flag or ln.flag == "uncertain_translation"):
                ln.flag = "uncertain_translation"
                ln.flag_note = SCRIPT_LEAK_NOTE
            for note, found in ((IMPERIAL_NOTE, converted_to_imperial), (NUMBER_NOTE, changed_number),
                                (HEADER_NOTE, added_chapter_header)):
                if not ln.flag and found(ln.zh, ln.en):
                    ln.flag = "uncertain_translation"
                    ln.flag_note = note
