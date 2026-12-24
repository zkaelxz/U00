"""sources/series_match.py: names, authors and chapters of two listings compared. Made-up titles
only. The tests pin which match beats which, never the numbers behind it."""

import pytest

from glossary import glossary_phonetic
from sources import series_match
from sources.series_match import Wanted, judge, search_text, title_score

EN, JA, KANA, ROMAJI = "Paper Lantern Street", "紙灯籠通り", "かみどうろうどおり", "Kamidōrō-dōri"
KO, KO_ROMAN = "종이등 거리", "Jongideung Geori"
ZH, ZH_HANT, PINYIN = "纸灯笼街", "紙燈籠街", "Zhi Denglong Jie"
AUTHOR = "Alex Example"


def _chapters(last, first=1, name="Chapter {}"):
    return [name.format(n) for n in range(first, last + 1)]


@pytest.mark.parametrize("a,b", [
    (EN, "paper lantern street!"), (EN, "ＰＡＰＥＲ　ＬＡＮＴＥＲＮ　ＳＴＲＥＥＴ"),
    (EN, "[Raw] Paper Lantern Street (Official)"), (EN, "Paper Lantern Street - Webtoon"),
    (JA, "「紙灯籠通り」"), (JA, "紙灯籠通り Raw"), (JA, "コミック 紙灯籠通り"),
    (ZH, "【完结】纸灯笼街"), (ZH, "纸灯笼街漫画（无删减）"), (KO, "웹툰: 종이등 거리 [완결]"),
    (ROMAJI, "Kamidoro Dori"),
    (EN, "Paper Lantern Street Season 1"), (EN + " S2", EN + " II"), (EN + " 2nd Season", EN + " 2"),
    (ZH + " 第二季", ZH + "2"), (JA + " 2期", JA + " 第2期"), (KO + " 시즌 2", KO + " 2부"), (KO + " 2기", KO + " 시즌 2"),
    (EN + " Season Two", EN + " Second Season"), (EN + " 3rd", EN + " Season 3"),
    ("Lantern No.7", "Lantern No. 7"), ("Lantern 1/2", "Lantern ½"), ("Relit", "(Re)Lit"),
    (ZH, f"{EN} / {ZH}"), (ZH, f"{ZH}/{EN}"), (EN, f"{ZH} | {EN}"), (ZH, f"{ZH}／{EN}"), ("灯 1/2", "灯 ½"),
    (EN, "Raw | " + EN), (ZH, ZH + " / 漫画"), (EN + " / Side Story", "Side Story | " + EN),
    (EN + " / Season 2", EN + " S2"), (ZH + " 第二季", f"{ZH} / {EN} Season 2"),
])
def test_two_spellings_of_one_name_are_the_same_title(a, b):
    assert title_score([a], [b]) == title_score([b], [a]) == 1.0


def test_traditional_and_simplified_are_the_same_title():
    pytest.importorskip("opencc")
    assert title_score([ZH], [ZH_HANT]) == title_score([ZH], ["【完結】紙燈籠街漫畫"]) == 1.0


@pytest.mark.parametrize("a,b", [
    (EN, EN + " Season 2"), (EN, EN + " 2"), (EN, EN + " II"), (EN + " S2", EN + " S3"),
    (EN, EN + " 2: Dawn"), (EN, EN + " Season Two"), (EN, EN + " 3rd"),
    (ZH, ZH + "（第二季）"), (ZH + " 第二季", ZH + " 第三季"), (JA, JA + " 2期"), (KO, KO + " 2부"), (KO, KO + " 2기"),
    (KANA + " 2期", ROMAJI), (ZH, f"{ZH} / {EN} Season 2"), (ZH, ZH + " / Season 2"),
])
def test_another_season_is_another_series(a, b):
    assert title_score([a], [b]) == title_score([b], [a]) == 0.0


@pytest.mark.parametrize("name", [
    "Room 404", "Lantern 2077", "86", "四季花灯", "Manga", "Part of the Street", "Lantern No. 7", "Lantern 1/2",
    "漫画家", "少女漫画", "만화방", "웹툰 작가", "Comic Lanterns", "第七部队", "Counterpart",
    "The 7:05 Lantern", "Lanterns at 7:05", "Lantern the 3rd"])
def test_a_number_or_noise_word_that_is_the_name_stays(name):
    assert title_score([name], [name]) == 1.0 and search_text(name) == search_text(name + " 2") == name
    assert title_score([name + " 2"], [name]) == 0.0


def test_a_closer_name_scores_higher():
    scores = [title_score([EN], [n]) for n in (EN, EN + ": The Night Market", "Paper Lantern Alley", "Glass Harbor")]
    assert scores == sorted(set(scores), reverse=True) and len(scores) == 4
    scores = [title_score([ZH], [n]) for n in (ZH, ZH + "之夜市奇谈录", "纸灯笼巷", "玻璃海港")]
    assert scores == sorted(set(scores), reverse=True) and len(scores) == 4


@pytest.mark.parametrize("wanted,listed,close", [
    ("Lam", "Lamplight Harbor", False), ("Lamp", "Lamplight Harbor", True),
    ("灯", "灯火夜市奇谈录", False), ("灯火", "灯火夜市奇谈录", True)])
def test_the_start_of_a_name_is_a_likely_match_only_when_it_says_something(wanted, listed, close):
    assert (judge(Wanted((wanted,)), [listed]).tier == "possible") is close


@pytest.mark.parametrize("name,romanised,package", [
    (KANA, ROMAJI, None), (KO, KO_ROMAN, None), (JA, ROMAJI, "pykakasi"), (ZH, PINYIN, "pypinyin")])
def test_a_name_sounds_like_its_romanisation(name, romanised, package):
    if package:
        pytest.importorskip(package)
    sounds, same, other = (title_score([name], [n]) for n in (romanised, name, "Glass Harbor"))
    assert other < sounds < same


def test_names_a_missing_library_cannot_read_are_skipped_not_scored_as_different(monkeypatch):
    def unavailable(text, language):
        raise glossary_phonetic.PhoneticUnavailable("ja" if language == "ja" else "zh")

    wanted, listed = Wanted((ZH,), ("张三",), tuple(_chapters(5))), _chapters(5)
    without_author = judge(wanted, [ZH], [], listed)
    series_match._sound.cache_clear()
    monkeypatch.setattr(glossary_phonetic, "phonetic_key", unavailable)
    assert judge(wanted, [ZH], ["Zhang San"], listed) == without_author
    # Another name of the same listing can still be compared.
    assert judge(wanted, [PINYIN, ZH]).title == 1.0
    series_match._sound.cache_clear()


def test_the_tracked_titles_season_holds_for_names_that_leave_it_out():
    wanted = Wanted((ZH + " 第二季", EN))
    assert judge(wanted, [EN]).title == 0.0
    assert judge(wanted, [EN + " Season 2"]).title == judge(wanted, ["第二季", EN]).title == 1.0
    # A name the person typed says what it says.
    assert judge(Wanted(wanted.names, typed=(EN,)), [EN]).title == 1.0
    # The Library's name never overrules the tracked title.
    assert judge(Wanted((ZH, EN + " Season 2")), [ZH]).title == 1.0


def test_the_same_author_decides_between_two_series_of_one_name():
    wanted, listed = Wanted((EN,), (AUTHOR,), tuple(_chapters(20))), _chapters(20)
    name = EN + ": The Night Market"
    same, unnamed, other = (judge(wanted, [name], a, listed) for a in (["Sam Sample", "Example, Alex"], [], ["Kim Placeholder"]))
    assert same.score > unnamed.score > other.score
    assert "same author" in same.reasons and "same author" not in unnamed.reasons + other.reasons
    assert other.flags == ("Lists the author as Kim Placeholder, not Alex Example",) and same.flags == unnamed.flags == ()


@pytest.mark.parametrize("author,listed,same", [
    (AUTHOR, "EXAMPLE Alex", True), ("Li Wei", "Wei Li", True), ("김민수", "Minsu Kim", True),
    ("张三", "作者：张三", True), ("张三", "李四，张三", True), ("张三", "原作：李四／作画：张三", True),
    (AUTHOR, "Alex Sample", False), ("张三", "张三丰", False)])
def test_an_author_with_a_similar_name_is_pointed_out(author, listed, same):
    verdict = judge(Wanted((EN,), (author,), tuple(_chapters(30))), [EN], [listed], _chapters(30))
    assert (verdict.tier, verdict.flags) == (
        ("strong", ()) if same else ("possible", (f"Lists the author as {listed}, not {author}",)))


@pytest.mark.parametrize("author,listed,other", [("张三", "Zhang San", "Li Wei"), ("王小明", "Xiaoming Wang", "Alex Example")])
def test_an_author_written_in_pinyin_is_the_same_author(author, listed, other):
    pytest.importorskip("pypinyin")
    same, different = (judge(Wanted((EN,), (author,)), [EN], [name], []) for name in (listed, other))
    assert (same.tier, same.flags) == ("strong", ()) and different.tier == "possible"


def test_a_name_alone_is_never_a_strong_match_but_chapters_make_it_one():
    wanted = Wanted((EN,), (AUTHOR,), tuple(_chapters(52)))
    unopened, opened = judge(wanted, [EN]), judge(wanted, [EN], [AUTHOR], _chapters(60))
    nothing_to_compare = judge(Wanted((EN,), (AUTHOR,)), [EN], [], _chapters(60))
    assert (unopened.tier, nothing_to_compare.tier, opened.tier) == ("possible", "possible", "strong")
    assert opened.reasons == ("Same title", "same author", "52 of 52 chapters match")
    assert judge(wanted, ["Glass Harbor"]).tier is None


@pytest.mark.parametrize("a,b", [
    (EN, EN + " Zero"), (EN, EN + " Gaiden"), (EN, EN + " V"), (EN, EN + " Final Season"), (EN, EN + ": The Night Market"),
    (ZH, ZH + " 续"), (ZH, ZH + "记"), (JA, "続・" + JA), (KO, KO + " 외전"),
    (EN, EN + " / Side Story"), (ZH, ZH + " / 外传"), ("Lantern", "Lantern | Lantern Zero"),
    ("Lantern / Zero", "Lantern / Gaiden"), (ZH + " / Official", "玻璃海港 / Official"),
    # Neither a translation of the name nor a decoration.
    (ZH, ZH + " / Side Story"), (EN, EN + " / 番外篇"), (EN, EN + " (Side Story)"), (ZH, "【外传】" + ZH), (KO, KO + " [외전]")])
def test_a_name_with_something_added_may_be_a_sequel_so_it_is_never_strong(a, b):
    # A sequel by the same author restarts at chapter 1, so the author and the chapters fit too.
    for wanted, listed in ((a, b), (b, a)):
        assert judge(Wanted((wanted,), (AUTHOR,), tuple(_chapters(30))), [listed], [AUTHOR], _chapters(100)).tier == "possible"


@pytest.mark.parametrize("name,authors,listed,tier", [
    (EN, [], _chapters(30), "strong"),
    (EN, [AUTHOR], [], "strong"),
    ("Paper Lantern Sreet", [AUTHOR], _chapters(30), "strong"),
    (EN, [], [], "possible"), (EN, [], ["Oneshot"], "possible"), (EN, [], _chapters(2), "possible"),
    (EN, ["Kim Placeholder"], _chapters(30), "possible"),
    ("Paper Lantern Sreet", [], _chapters(30), "possible"),
])
def test_a_strong_match_needs_two_signs_and_none_against_it(name, authors, listed, tier):
    assert judge(Wanted((EN,), (AUTHOR,), tuple(_chapters(30))), [name], authors, listed).tier == tier


def test_more_matching_chapters_rank_higher():
    wanted = Wanted((EN,), chapters=tuple(_chapters(52)))
    scores = [judge(wanted, ["Paper Lantern Alley"], [], _chapters(n)).score for n in (60, 38, 5)]
    assert scores == sorted(set(scores), reverse=True) and len(scores) == 3


@pytest.mark.parametrize("known,listed,flags", [
    (_chapters(52), _chapters(60, name="第{}话"), ()),
    (_chapters(52), _chapters(50), ("Stops before the last chapter you have",)),
    (_chapters(52), _chapters(38), ("Only 38 of your 52 chapters match", "Stops before the last chapter you have")),
    (_chapters(52), _chapters(60, first=20), ("Only 33 of your 52 chapters match",)),
    (_chapters(52), [f"Vol.{v} Ch.{c}" for v in range(1, 7) for c in range(1, 11)],
     ("Only 0 of your 52 chapters match", "The chapters are numbered differently")),
    ([], _chapters(60), ()), (["", ""], _chapters(60), ()),
])
def test_what_to_look_at_before_moving_is_said(known, listed, flags):
    assert judge(Wanted((EN,), chapters=tuple(known)), [EN], [], listed).flags == flags


@pytest.mark.parametrize("stored,asked", [
    ("【完结】纸灯笼街 第二季", ZH), ("Paper Lantern Street 2 [Raw]", EN), ("Raw 「紙灯籠通り」", JA), (KO + " 시즌2", KO),
    (EN + " - Webtoon", EN), (EN + "/Raw", EN)])
def test_a_site_is_asked_for_the_bare_name(stored, asked):
    assert search_text(stored) == asked


def test_very_long_or_empty_names_are_harmless():
    assert title_score(["", None], [EN]) == title_score([EN], ["", None]) == title_score(["!!!"], ["???"]) == 0.0
    assert title_score(["灯" * 5000], ["灯" * 5000]) == 1.0 and len(search_text("灯" * 5000)) < 500
    assert judge(Wanted((ZH * 1000,)), [PINYIN * 1000]).title < 1.0


def test_a_page_that_lists_names_without_end_is_read_only_so_far():
    many = ["Sam Sample"] * 5000
    for authors in (many + [AUTHOR], [",".join(many + [AUTHOR])]):
        assert series_match.author_score([AUTHOR], authors) < 0.5
    assert title_score([EN], ["Glass Harbor"] * 5000 + [EN]) < 0.5
    assert title_score([EN], [" / ".join(["Glass Harbor"] * 5000 + [EN])]) < 0.5
    assert len(series_match.names_in(" / ".join(["灯"] * 50))) < 10
