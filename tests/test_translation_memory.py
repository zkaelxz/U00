"""
tests/test_translation_memory.py -- Step 24 item 1: translation memory.

A translator's hand-approved translation is remembered per series and
offered back as a suggestion on a later exact or near-identical source
line -- never written to a line until the translator clicks Accept. Also
covers the find-and-replace hook: correcting a translation in bulk must
correct (or drop) the remembered copy too, or memory would keep
suggesting the mistake that was just fixed.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import Line
from translate import translation_memory as tm


def _entry(source, translation, id_=1, use_count=1):
    return {"id": id_, "source_text": source, "translation": translation, "use_count": use_count}


class TestFindMatch:
    def test_exact_match(self):
        m = tm.find_match("师姐，你回来了", [_entry("师姐，你回来了", "Senior sister, you're back")])
        assert m["exact"] is True and m["similarity"] == 1.0
        assert m["entry"]["translation"] == "Senior sister, you're back"

    def test_whitespace_differences_still_count_as_exact(self):
        m = tm.find_match(" 师姐， 你回来了 ", [_entry("师姐，你回来了", "Senior sister, you're back")])
        assert m["exact"] is True

    def test_near_identical_line_matches(self):
        m = tm.find_match("师姐，你终于回来了", [_entry("师姐，你回来了", "Senior sister, you're back")])
        assert m is not None and m["exact"] is False
        assert tm.MIN_SIMILARITY <= m["similarity"] < 1.0

    def test_genuinely_different_line_gets_nothing(self):
        assert tm.find_match("今天天气很好", [_entry("师姐，你回来了", "Senior sister, you're back")]) is None

    def test_exact_match_beats_a_closer_looking_fuzzy_one(self):
        entries = [_entry("师姐，你回来了吗", "Are you back?", id_=1),
                   _entry("师姐，你回来了", "You're back", id_=2)]
        assert tm.find_match("师姐，你回来了", entries)["entry"]["id"] == 2

    def test_best_fuzzy_match_wins(self):
        entries = [_entry("师姐，今天你终于回来了呀", "far", id_=1),
                   _entry("师姐，你终于回来了呀", "near", id_=2)]
        assert tm.find_match("师姐，你终于回来了", entries)["entry"]["id"] == 2

    def test_empty_source_or_memory(self):
        assert tm.find_match("", [_entry("a", "b")]) is None
        assert tm.find_match("你好", []) is None


class TestSuggestForLines:
    def test_repeated_line_suggested_new_line_not(self):
        entries = [_entry("师姐，你回来了", "Senior sister, you're back")]
        lines = [Line(idx=0, start=0, end=1, zh="师姐，你回来了", en=""),
                 Line(idx=1, start=1, end=2, zh="今天天气很好", en="")]
        s = tm.suggest_for_lines(lines, entries)
        assert list(s) == [0]

    def test_line_already_using_the_remembered_translation_needs_no_suggestion(self):
        entries = [_entry("师姐，你回来了", "Senior sister, you're back")]
        lines = [Line(idx=0, start=0, end=1, zh="师姐，你回来了", en="Senior sister, you're back ")]
        assert tm.suggest_for_lines(lines, entries) == {}

    def test_suggesting_never_touches_the_line(self):
        entries = [_entry("师姐，你回来了", "Senior sister, you're back")]
        line = Line(idx=0, start=0, end=1, zh="师姐，你回来了", en="AI draft")
        tm.suggest_for_lines([line], entries)
        assert line.en == "AI draft"


class TestTranslationMemoryStorage:
    def test_record_then_same_pair_counts_another_use(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        isolated_db.record_translation_memory(sid, " 你好 ", "Hello")
        isolated_db.record_translation_memory(sid, "你好", "Hello")
        [row] = isolated_db.list_translation_memory(sid)
        assert (row["source_text"], row["translation"], row["use_count"]) == ("你好", "Hello", 2)

    def test_a_limit_returns_the_most_used_entries_first(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        for source in ("甲", "乙", "丙"):
            isolated_db.record_translation_memory(sid, source, source + "!")
        isolated_db.record_translation_memory(sid, "乙", "乙!")
        rows = isolated_db.list_translation_memory(sid, limit=2)
        assert [r["source_text"] for r in rows] == ["乙", "丙"]

    def test_new_translation_for_same_source_replaces_and_restarts_count(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        isolated_db.record_translation_memory(sid, "你好", "Hello")
        isolated_db.record_translation_memory(sid, "你好", "Hello")
        isolated_db.record_translation_memory(sid, "你好", "Hi")
        [row] = isolated_db.list_translation_memory(sid)
        assert (row["translation"], row["use_count"]) == ("Hi", 1)

    def test_blank_or_seriesless_input_is_ignored(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        isolated_db.record_translation_memory(sid, "你好", "  ")
        isolated_db.record_translation_memory(sid, "", "Hello")
        isolated_db.record_translation_memory(None, "你好", "Hello")
        assert isolated_db.list_translation_memory(sid) == []

    def test_memory_is_scoped_per_series(self, isolated_db):
        a = isolated_db.get_or_create_series("A")
        b = isolated_db.get_or_create_series("B")
        isolated_db.record_translation_memory(a, "你好", "Hello")
        assert isolated_db.list_translation_memory(b) == []

    def test_bump_use(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        isolated_db.record_translation_memory(sid, "你好", "Hello")
        [row] = isolated_db.list_translation_memory(sid)
        isolated_db.bump_translation_memory_use(row["id"])
        assert isolated_db.list_translation_memory(sid)[0]["use_count"] == 2

    def _copy(self, db, sid):
        did = db.create_drama(title_zh="D", series_id=sid)
        return did, db.save_line_history_snapshot(did, [], "before find and replace")

    def test_replace_updates_matching_rows_only_in_that_series(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        other = isolated_db.get_or_create_series("Other")
        _, copy_id = self._copy(isolated_db, sid)
        isolated_db.record_translation_memory(sid, "鲍勃", "Bob")
        isolated_db.record_translation_memory(sid, "你好", "Hello")
        isolated_db.record_translation_memory(other, "鲍勃", "Bob")
        assert isolated_db.replace_in_translation_memory(sid, [("Bob ", "Alice")], copy_id) == 1
        by_src = {r["source_text"]: r["translation"] for r in isolated_db.list_translation_memory(sid)}
        assert by_src == {"鲍勃": "Alice", "你好": "Hello"}
        assert isolated_db.list_translation_memory(other)[0]["translation"] == "Bob"

    def test_replace_that_empties_the_translation_drops_the_row(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        isolated_db.record_translation_memory(sid, "嗯", "Um")
        isolated_db.replace_in_translation_memory(sid, [("Um", "")], self._copy(isolated_db, sid)[1])
        assert isolated_db.list_translation_memory(sid) == []

    def test_one_lines_replacement_is_not_replaced_again_by_the_next_lines(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        isolated_db.record_translation_memory(sid, "一", "he")
        isolated_db.record_translation_memory(sid, "二", "she")
        isolated_db.replace_in_translation_memory(sid, [("he", "she"), ("she", "sshe")], self._copy(isolated_db, sid)[1])
        assert {r["source_text"]: r["translation"] for r in isolated_db.list_translation_memory(sid)} == {
            "一": "she", "二": "sshe"}

    def test_going_back_to_the_copy_puts_the_entries_back(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        for source, en in (("一", "he"), ("二", "Um"), ("三", "his")):
            isolated_db.record_translation_memory(sid, source, en)
        before = {r["source_text"]: (r["translation"], r["use_count"])
                  for r in isolated_db.list_translation_memory(sid)}
        did, copy_id = self._copy(isolated_db, sid)
        # Two parts of one replace; the second one empties an entry.
        isolated_db.replace_in_translation_memory(sid, [("he", "she"), ("his", "her")], copy_id)
        isolated_db.replace_in_translation_memory(sid, [("Um", "")], copy_id)
        isolated_db.put_back_translation_memory(isolated_db.memory_changes_since(did, copy_id))
        assert {r["source_text"]: (r["translation"], r["use_count"])
                for r in isolated_db.list_translation_memory(sid)} == before

    def test_going_back_keeps_an_entry_changed_since(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        isolated_db.record_translation_memory(sid, "一", "he")
        isolated_db.record_translation_memory(sid, "二", "Um")
        did, copy_id = self._copy(isolated_db, sid)
        isolated_db.replace_in_translation_memory(sid, [("he", "she"), ("Um", "")], copy_id)
        isolated_db.record_translation_memory(sid, "一", "The boy")
        isolated_db.record_translation_memory(sid, "二", "Hmm")
        isolated_db.put_back_translation_memory(isolated_db.memory_changes_since(did, copy_id))
        assert {r["source_text"]: r["translation"] for r in isolated_db.list_translation_memory(sid)} == {
            "一": "The boy", "二": "Hmm"}

    def test_going_back_leaves_a_series_the_title_has_left_alone(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        isolated_db.record_translation_memory(sid, "一", "he")
        did, copy_id = self._copy(isolated_db, sid)
        isolated_db.replace_in_translation_memory(sid, [("he", "she")], copy_id)
        isolated_db.update_drama(did, series_id=isolated_db.get_or_create_series("Other"))
        assert isolated_db.memory_changes_since(did, copy_id) == []

    def test_going_back_past_two_replaces_undoes_both(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        isolated_db.record_translation_memory(sid, "一", "he")
        did, first = self._copy(isolated_db, sid)
        isolated_db.replace_in_translation_memory(sid, [("he", "she")], first)
        second = isolated_db.save_line_history_snapshot(did, [], "before find and replace")
        isolated_db.replace_in_translation_memory(sid, [("she", "they")], second)
        isolated_db.put_back_translation_memory(isolated_db.memory_changes_since(did, second))
        assert isolated_db.list_translation_memory(sid)[0]["translation"] == "she"
        isolated_db.replace_in_translation_memory(sid, [("she", "they")], second)
        isolated_db.put_back_translation_memory(isolated_db.memory_changes_since(did, first))
        assert isolated_db.list_translation_memory(sid)[0]["translation"] == "he"




class TestExampleMatches:
    LINE = "师姐你终于回来了我等了你很久"

    def test_the_closest_entries_come_back_best_first_up_to_the_limit(self):
        entries = [_entry(self.LINE + "啊", "near", 1), _entry(self.LINE, "exact", 2),
                   _entry("完全无关的一句话", "far", 3)]
        found = tm.example_matches([self.LINE], entries, [], limit=1)
        assert [e["translation"] for e in found] == ["exact"]
        found = tm.example_matches([self.LINE], entries, [])
        assert [e["translation"] for e in found] == ["exact"]

    def test_an_entry_whose_source_is_excluded_is_never_offered(self):
        entries = [_entry(self.LINE, "own answer", 1), _entry(self.LINE + "啊呀你好", "near", 2)]
        found = tm.example_matches([self.LINE], entries, [f" {self.LINE}"])
        assert [e["translation"] for e in found] == ["near"]

    def test_an_entry_is_offered_once_however_many_lines_match_it(self):
        entries = [_entry(self.LINE + "啊", "near", 1)]
        assert len(tm.example_matches([self.LINE, self.LINE + "呢"], entries, [])) == 1

    def test_a_near_copy_of_a_tested_line_is_never_offered(self):
        entries = [_entry(self.LINE + "！", "near copy", 1), _entry(self.LINE + "啊呀你好", "looser", 2)]
        found = tm.example_matches([self.LINE], entries, [self.LINE + "。"])
        assert [e["translation"] for e in found] == ["looser"]

    def test_an_entry_whose_translation_is_a_reference_is_never_offered(self):
        entries = [_entry(self.LINE + "啊", "The reference", 1)]
        assert tm.example_matches([self.LINE], entries, [], exclude_translations=["The  reference"]) == []


class TestLengthPrefilter:
    def test_a_much_longer_entry_is_never_a_near_match_but_a_close_one_is(self):
        entries = [_entry("你好" * 30, "far", 1), _entry("你好吗朋友今天怎么样", "near", 2)]
        match = tm.find_match("你好吗朋友今天怎么样啊", entries)
        assert match["entry"]["translation"] == "near" and not match["exact"]
