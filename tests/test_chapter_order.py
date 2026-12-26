"""sources/chapter_order.py on its own: telling chapters apart by their titles."""

import time
from types import SimpleNamespace

import pytest

from sources.chapter_order import (ambiguous_count, chapter_key, cn_to_int, follow_renumbering, match_chapters,
                                   number_value, other_part, reading_order, sort_chapters, sort_chapters_grouped)

BEFORE = ["Prologue", "序章", "序幕", "楔子", "序", "프롤로그", "プロローグ", "前日谭", "前日談"]
AFTER = ["Epilogue", "终章", "終章", "尾声", "尾聲", "完结", "完結", "에필로그", "エピローグ"]
EXTRA = ["Side Story", "Extra", "Special", "Bonus", "Interlude", "Omake", "番外", "特别篇", "特別篇", "外传", "外傳", "외전",
         "특별편", "おまけ", "幕間", "间章", "間章"]


def _sorted(*titles):
    return sort_chapters(titles, key=str)


@pytest.mark.parametrize("word", BEFORE + AFTER + EXTRA)
def test_a_named_section_sorts_around_the_numbered_chapters(word):
    order = ["Chapter 1", "Chapter 2"]
    order.insert(0 if word in BEFORE else 2, word)
    if word in EXTRA:
        order.insert(2, "Epilogue")
    assert _sorted(*reversed(order)) == order
    # Its number may be its own: the third extra is not chapter 3.
    assert chapter_key(f"第3話 {word}") == f"t:第3話 {word.casefold()}"


def test_sorting_keeps_a_chapter_with_a_number_in_its_place():
    assert _sorted("第10話", "第9話 完結", "第1話 序章", "第0話") == ["第0話", "第1話 序章", "第9話 完結", "第10話"]
    assert _sorted("Special 2", "Special 1", "Special", "Chapter 3") == ["Chapter 3", "Special 1", "Special 2", "Special"]
    # Without a number, where it was listed is all there is.
    assert _sorted("Epilogue", "Notice", "Afterword", "Chapter 1") == ["Chapter 1", "Notice", "Afterword", "Epilogue"]
    assert _sorted("第2卷 第1话", "第1卷 尾声", "第2卷 序章", "第1卷 第9话", "第10话") == [
        "第2卷 序章", "第10话", "第1卷 第9话", "第2卷 第1话", "第1卷 尾声"]
    assert _sorted("第1卷 番外1", "第2卷 尾声") == ["第2卷 尾声", "第1卷 番外1"]


def test_only_a_site_that_lists_out_of_order_is_sorted():
    chapters = [SimpleNamespace(title=t, group=g) for g, t in
                [("Volumes", "Volume 2"), ("Chapters", "Chapter 10"), ("Volumes", "Volume 1"), ("Chapters", "Chapter 9")]]
    in_order, sections = SimpleNamespace(), SimpleNamespace(chapters_in_site_order=False)
    assert reading_order(in_order, iter(chapters)) == chapters
    assert [c.title for c in reading_order(sections, iter(chapters))] == ["Volume 1", "Volume 2", "Chapter 9", "Chapter 10"]
    assert sort_chapters_grouped([]) == []


@pytest.mark.parametrize("text, number", [
    ("一二三", 123), ("四五六", 456), ("七八九", 789), ("二〇二四", 2024), ("零两兩", 22), ("三万五千", 35000), ("十万", 100000),
    ("一万零三", 10003), ("二拾", 20), ("三佰", 300), ("四仟", 4000), ("五萬", 50000), ("", None), ("十x", None)])
def test_chinese_numerals(text, number):
    assert cn_to_int(text) == number
    assert number_value(text) == number


def test_a_text_that_is_no_number_has_no_value():
    assert number_value(None) is None and number_value("ten") is None and number_value("10.5") == 10.5


@pytest.mark.parametrize("title, key", [
    ("Chap. 5 Rain", "n:0:5"), ("Episode 5 Rain", "n:0:5"), ("Ep 5 Rain", "n:0:5"), ("第二卷 第5话", "n:2:5"),
    ("第5卷", "t:第5卷"), ("Chapter 5①", "n:0:5"), ("Chapter 5½", "n:0:5"), ("第①话", "n:0:1"),
    # A season or one part of a chapter that says so is only ever its own text.
    ("S2E5 Episode 5", "t:s2e5 episode 5"), ("第5話 上篇", "t:第5話 上篇"), ("第5話 夜 下", "t:第5話 夜 下"),
    ("第5話 前編 旅立ち", "t:第5話 前編 旅立ち"), ("5화 후편 눈", "t:5화 후편 눈"),
])
def test_chapter_key(title, key):
    assert chapter_key(title) == key


PARTS = [("第5話①", "第5話②"), ("第5話Ⅰ", "第5話Ⅱ"), ("第5話❶", "第5話❷"), ("第5話 弐", "第5話 参"), ("第5話㊤ 夜", "第5話㊦ 夜"),
         ("第5話 旅①", "第5話 旅②"), ("第5話 その1", "第5話 その2"), ("第5话（一）", "第5话（十二）"),
         ("第5话 上 夜雨", "第5话 下 夜雨"), ("5화 상", "5화 하"), ("Chapter 5a", "Chapter 5b"),
         ("Chapter 5 Rain, First Half", "Chapter 5 Rain, Second Half"), ("Chapter 5 First Half", "Chapter 5 Latter Half"),
         ("Chapter 5: Rain (1/2)", "Chapter 5: Rain (2/2)"), ("Chapter 5 Part Three", "Chapter 5 Part Four"),
         # the whole chapter, or one that was put out between two
         ("第5話", "第5話②"), ("第5話 旅", "第5話 旅②"), ("Chapter 5", "Chapter 5½"),
         # a second marker's number is the part's
         ("Chapter 5 Episode 2", "Chapter 5 Episode 3")]


@pytest.mark.parametrize("a, b", PARTS)
def test_the_parts_of_a_chapter_are_told_apart(a, b):
    assert chapter_key(a) == chapter_key(b) == "n:0:5"
    assert other_part(a, b) and other_part(b, a)
    assert match_chapters([a], [b]) == ([], [0], [0])
    assert match_chapters([a, b], [b, a]) == ([], [0, 1], [0, 1])


@pytest.mark.parametrize("a, b", [
    ("第5話", "第5話"), ("5", "第5話"), ("第5話", "第5話 旅"), ("第5話 旅", "第5話 旅立ち"), ("Chapter 5", "Chapter 5 v2"),
    ("Chapter 5: Rain (12)", "第5章 雨（十二）"), ("第5話(後)", "第5話(后)"), ("Chapter 5: Room 101", "Chapter 5"),
    ("Chapter 5", "Chapter 5 the half of it"),
    # An arc's number, left out along with its name by a site that lists none.
    ("第5章 大战（一）", "Chapter 5"), ("第5章 大战（一）", "Chapter 5: The Great War (1)"),
])
def test_one_chapter_worded_differently_is_no_other_part(a, b):
    assert not other_part(a, b) and not other_part(b, a)


def test_chapters_listed_twice_are_counted_as_ambiguous():
    old, new = ["Ch 1", "Ch 1", "Ch 2", "Ch 3", "Ch 4"], ["第1話", "第2話", "第2話 旅", "第3話", "第9話", "第9話", "", ""]
    assert match_chapters(old, new)[0] == [(3, 3)]
    # Chapters 1 and 2; the site's own two copies of a chapter 9 the other one has not are simply new.
    assert ambiguous_count(old, new) == 3 and ambiguous_count(["Ch 1"], ["第1話"]) == 0
    assert ambiguous_count(["", ""], ["", ""]) == 0


@pytest.mark.parametrize("old, new, was, unsure", [
    # added at the end, added before it, removed, both
    (["Dawn", "Noon"], ["Dawn", "Noon", "Dusk"], [0, 1, None], set()),
    (["Dawn", "Noon", "Dusk"], ["Dawn", "A letter", "Noon", "Dusk"], [0, None, 1, 2], {1}),
    (["Dawn", "Noon", "Dusk"], ["Dawn", "Dusk"], [0, 2], set()),
    (["Dawn", "Noon", "Dusk", "Night"], ["Dawn", "Dusk", "Night", "Morning"], [0, 2, 3, None], set()),
    ([], ["Dawn"], [None], set()),
    (["Dawn"], [], [], set()),
    # what earlier versions recorded after a chapter was added in the middle: it is found now
    (["Dawn", "Noon", "Dusk", "Dusk"], ["Dawn", "A letter", "Noon", "Dusk"], [0, None, 1, 3], {1}),
    # put somewhere else in the list
    (["Dawn", "Noon", "Dusk"], ["Dusk", "Noon", "Dawn"], [2, 1, 0], set()),
    (["Dawn", "Noon", "Dusk", "Night"], ["Dawn", "Dusk", "Night", "Noon"], [0, 2, 3, 1], set()),
    # the same title more than once, changed in two places at once
    (["1", "2", "1"], ["1", "2", "3", "1", "2"], [0, 1, None, 2, None], {2}),
    (["Part", "Part", "Dusk"], ["Part", "Part", "Part", "Dusk"], [0, 1, None, 2], {2}),
    # numbered titles, renumbered along with the list
    (["第1話 朝", "第2話 昼", "第3話 夜"], ["第1話 朝", "第2話 手紙", "第3話 昼", "第4話 夜"], [0, None, 1, 2], {1}),
    (["第1話 朝", "第2話 昼", "第3話 夜"], ["第1話 朝", "第2話 夜", "第3話 雨"], [0, 2, None], set()),
    (["1. Dawn", "2. Noon", "3. Dusk"], ["1. Dawn", "2. A letter", "3. Noon", "4. Dusk", "5. Night"],
     [0, None, 1, 2, None], {1}),
    (["第1話 朝", "第2話 旅", "第3話 旅"], ["第1話 朝", "第2話 手紙", "第3話 旅", "第4話 旅"], [0, None, 1, 2], {1}),
    (["第1話 朝", "第2話 番外編"], ["第1話 朝", "第2話 昼", "第3話 番外編", "第4話 夜"], [0, None, 1, None], {1}),
    (["第1話 朝", "第2話 旅", "第3話 旅"], ["第1話 朝", "第2話 旅", "第3話 旅", "第4話 旅"], [0, 1, 2, None], set()),
    (["1章 朝", "2章 昼", "3章 夜"], ["1章 朝", "2章 手紙", "3章 昼", "4章 夜"], [0, None, 1, 2], {1}),
    (["Vol. 1 Dawn", "Vol. 2 Noon"], ["Vol. 1 A letter", "Vol. 2 Dawn", "Vol. 3 Noon"], [None, 0, 1], {0}),
    # another title in the same place
    (["Dawn", "Noon", "Dusk"], ["Dawn", "Something else", "Dusk"], [0, 1, 2], set()),
    (["Dawn", "Noon", "Dusk"], ["Dawn", "Something else", "Dusk (revised)"], [0, 1, 2], set()),
    (["Dawn", "Noon", "Dusk"], ["Dawn", "A letter", "The Noon", "Dusk"], [0, None, 1, 2], {1}),
    (["第1話", "第2話"], ["第1話", "第2話 帰り道"], [0, 1], set()),
    (["第1話", "第2話 旅"], ["第1話", "第2話 帰り道"], [0, 1], set()),
    (["Dawn", "Noon"], ["Dawn", ""], [0, 1], set()),
    # its second part was written since
    (["第1話", "第2話 旅"], ["第1話", "第2話 旅①", "第3話 旅②"], [0, 1, None], set()),
    (["Dawn", "  noon "], ["Dawn", "Noon"], [0, 1], set()),
    # no titles were recorded: places are all there is
    (["", None], ["Dawn", "Noon", "Dusk"], [0, 1, None], set()),
    # may be the old chapter renamed, may be another one
    (["Dawn", "Noon", "On a break"], ["Dawn", "Noon", "Dusk"], [0, 1, None], {2}),
    (["第1話", "第2話"], ["第1話", "第3話"], [0, None], {1}),
    (["第9話", "第10話"], ["第9話", "第10話(上)", "第10話(下)"], [0, None, None], {1, 2}),
    (["Dawn", "1"], ["Dawn", "10 years later"], [0, None], {1}),
    (["Dawn", "Go"], ["Dawn", "Going home"], [0, None], {1}),
    (["Dawn", "Sea"], ["Dawn", "The sea at night"], [0, 1], set()),
    (["Dawn", "Tea"], ["Dawn", "The sea at night"], [0, None], {1}),
    (["Dawn", "第2話 昼", "Noon"], ["Dawn", "第2話 夜明", "Dusk"], [0, 1, None], {2}),
    (["Dawn", "Rain", "Noon", "Night"], ["Dawn", "Rain", "A letter", "Dusk"], [0, 1, None, None], {2, 3}),
    (["Dawn", "Chapter 5"], ["Dawn", "The 10:55 train"], [0, None], {1}),
    (["Dawn", "0:12"], ["Dawn", "Chapter 1234"], [0, None], {1}),
    (["第9話", "第10話"], ["第9話", "第100話"], [0, None], {1}),
    (["第1話 番外", "第2話 昼"], ["第1話 朝", "第2話 番外", "第3話 昼"], [None, 0, 1], {0}),
    (["第1話", "第2話 前編"], ["第1話", "第2話 後編"], [0, None], {1}),
    (["第1話", "第2話 前編"], ["第1話", "第2話"], [0, None], {1}),
    (["第1話", "第2話 前編"], ["第1話", "第3話 前編"], [0, None], {1}),
    (["第1話", "第2話 旅①"], ["第1話", "第2話 旅②"], [0, None], {1}),
    (["Dawn", "Noon", "Dusk"], ["Dawn", "A letter", "A reply", "Dusk"], [0, None, None, 2], {1, 2}),
])
def test_follow_renumbering(old, new, was, unsure):
    assert follow_renumbering(old, new) == (was, unsure)


def test_a_list_that_reads_differently_throughout_is_not_followed():
    assert follow_renumbering(["Dawn", "Noon", "Dusk"], ["Aube", "Midi", "Crépuscule"]) is None
    # A few changes in a long list say nothing about the rest of it.
    assert follow_renumbering(["Dawn", "Noon", "Dusk"], ["Aube", "Noon", "Dusk"]) == ([0, 1, 2], set())
    kept, old, new = ["Dawn", "Noon", "Dusk", "Night", "Rain"], [f"Old {n}" for n in range(5)], [f"New {n}" for n in range(5)]
    assert follow_renumbering(kept + old, kept + new) == ([0, 1, 2, 3, 4] + [None] * 5, {5, 6, 7, 8, 9})
    assert follow_renumbering(kept[1:] + old, kept[1:] + new) is None


def test_a_list_that_lost_most_of_its_chapters_is_still_followed():
    old = [f"Night {n}" for n in range(100)]
    assert follow_renumbering(old, [*old[:3], *old[90:], "Morning"]) == ([0, 1, 2, *range(90, 100), None], set())


def test_long_lists_take_no_time():
    many = [f"Night {n}" for n in range(20_000)]
    started = time.monotonic()
    was, unsure = follow_renumbering(many, ["Dawn", *many, "Morning"])
    assert (was[0], was[1], was[-1], unsure) == (None, 0, None, {0})
    # One title thousands of times over is left alone rather than compared pair by pair.
    assert follow_renumbering(["Dawn"] + ["Part"] * 5000, ["Part"] * 5000 + ["Dusk"]) is None
    digits = [f"{n} " + "7" * 290 for n in range(1500)]
    assert follow_renumbering(digits, ["Dawn", *digits, "Dusk"])[0] == [None, *range(1500), None]
    assert time.monotonic() - started < 5
