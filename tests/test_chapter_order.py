"""sources/chapter_order.py on its own: telling chapters apart by their titles."""

import time

import pytest

from sources.chapter_order import follow_renumbering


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
    # another title in the same place
    (["Dawn", "Noon", "Dusk"], ["Dawn", "Something else", "Dusk"], [0, 1, 2], set()),
    (["Dawn", "Noon", "Dusk"], ["Dawn", "Something else", "Dusk (revised)"], [0, 1, 2], set()),
    (["Dawn", "Noon", "Dusk"], ["Dawn", "A letter", "The Noon", "Dusk"], [0, None, 1, 2], {1}),
    (["第1話", "第2話"], ["第1話", "第2話 帰り道"], [0, 1], set()),
    (["Dawn", "  noon "], ["Dawn", "Noon"], [0, 1], set()),
    # no titles were recorded: places are all there is
    (["", None], ["Dawn", "Noon", "Dusk"], [0, 1, None], set()),
    # may be the old chapter renamed, may be another one
    (["Dawn", "Noon", "On a break"], ["Dawn", "Noon", "Dusk"], [0, 1, None], {2}),
    (["第1話", "第2話"], ["第1話", "第3話"], [0, None], {1}),
    (["第9話", "第10話"], ["第9話", "第10話(上)", "第10話(下)"], [0, None, None], {1, 2}),
    (["Dawn", "1"], ["Dawn", "10 years later"], [0, None], {1}),
    (["Dawn", "夜"], ["Dawn", "夜明けの手紙"], [0, None], {1}),
    (["Dawn", "Noon", "Dusk"], ["Dawn", "A letter", "A reply", "Dusk"], [0, None, None, 2], {1, 2}),
])
def test_follow_renumbering(old, new, was, unsure):
    assert follow_renumbering(old, new) == (was, unsure)


def test_a_list_that_reads_differently_throughout_is_not_followed():
    assert follow_renumbering(["Dawn", "Noon", "Dusk"], ["Aube", "Midi", "Crépuscule"]) is None
    # A few changes in a long list say nothing about the rest of it.
    assert follow_renumbering(["Dawn", "Noon", "Dusk"], ["Aube", "Noon", "Dusk"]) == ([0, 1, 2], set())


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
    assert time.monotonic() - started < 5
