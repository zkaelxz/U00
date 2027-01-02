"""A title's own glossary: kept and used when the title joins a series, copied into it only on request."""
import pytest

import db
from services import glossary_service, ownership_service, workspace_job_service as wjs


class _Line:
    def __init__(self, zh):
        self.zh = zh


def _title(series=None):
    return db.create_drama(title_en="VOD", series_id=series, content_mode="streamer_vod")


def _add(drama_id, original, english, **kw):
    glossary_service.upsert_glossary_term(drama_id, {"term_original": original,
                                                     "term_translation": english, **kw})


def _run_terms(drama_id, text):
    _t, guidelines, _n = wjs.build_run_style_context(
        drama_id, db.get_drama(drama_id), [_Line(text)], "audio_drama",
        engine_name="ollama", model="gemma4:31b-cloud")
    return guidelines


def test_a_title_outside_any_series_translates_with_its_own_terms(isolated_db):
    d = _title()
    _add(d, "達洛赫", "Anvil", aliases=["阿洛"])
    assert "達洛赫 / 阿洛 -> Anvil" in _run_terms(d, "阿洛來了")


def test_joining_a_series_keeps_the_title_terms_and_the_title_wins_a_clash(isolated_db):
    d = _title()
    _add(d, "達洛赫", "Anvil")
    _add(d, "小明", "Xiaoming")
    series = db.create_series("S")
    db.upsert_glossary_term(series, "達洛赫", "Alo")
    db.upsert_glossary_term(series, "大白", "Dabai")
    db.assign_drama_series(d, series)
    text = _run_terms(d, "達洛赫和小明和大白")
    assert "達洛赫 -> Anvil" in text and "小明 -> Xiaoming" in text and "大白 -> Dabai" in text
    assert "Alo" not in text
    # nothing was merged or deleted
    assert [t["term_translation"] for t in db.list_glossary_terms(series)
            if t["term_original"] == "達洛赫"] == ["Alo"]
    origins = {t["term_original"]: t["origin"] for t in glossary_service.effective_glossary_terms(d)}
    assert origins == {"達洛赫": "title", "小明": "title", "大白": "series"}


def test_a_series_without_title_terms_is_unchanged(isolated_db):
    series = db.create_series("S")
    db.upsert_glossary_term(series, "大白", "Dabai")
    d = _title(series)
    assert db.list_run_glossary_terms(db.get_drama(d)) == db.list_effective_glossary_terms(series)


def test_leaving_the_series_gives_the_title_back_its_own_glossary_not_a_second_one(isolated_db):
    d = _title()
    _add(d, "小明", "Xiaoming")
    own = db.get_title_glossary_series(d)
    series = db.create_series("S")
    db.assign_drama_series(d, series)
    db.unassign_drama_series(d)
    assert "小明 -> Xiaoming" in _run_terms(d, "小明")
    _add(d, "大白", "Dabai")
    assert db.get_drama(d)["series_id"] == own
    assert {t["term_original"] for t in db.list_glossary_terms(own)} == {"小明", "大白"}


def test_copy_adds_only_terms_the_series_lacks_and_keeps_the_title_terms(isolated_db):
    d = _title()
    _add(d, "達洛赫", "Anvil")
    _add(d, "小明", "Xiaoming", aliases=["明明"])
    series = db.create_series("S")
    db.upsert_glossary_term(series, "達洛赫", "Alo")
    db.assign_drama_series(d, series)
    report = glossary_service.copy_title_terms_to_series(d)
    assert report == {"copied": ["小明"], "skipped": ["達洛赫"]}
    rows = {t["term_original"]: t for t in db.list_glossary_terms(series)}
    assert rows["達洛赫"]["term_translation"] == "Alo" and rows["小明"]["aliases"] == "明明"
    assert len(db.title_only_terms(db.get_drama(d))) == 2


def test_copy_without_title_terms_is_refused(isolated_db):
    d = _title()
    with pytest.raises(Exception):
        glossary_service.copy_title_terms_to_series(d)


def test_an_existing_private_series_is_linked_on_upgrade(isolated_db):
    d = _title()
    sid = db.create_series(f"VOD (title {d})")
    db.assign_drama_series(d, sid)
    with db.get_conn() as conn:
        db.link_existing_private_series(conn)
    assert db.get_title_glossary_series(d) == sid


def test_title_terms_list_marks_the_ones_a_series_term_shadows(isolated_db):
    d = _title()
    _add(d, "達洛赫", "Anvil")
    _add(d, "小明", "Xiaoming")
    assert glossary_service.list_title_terms(d) == []          # still in its own series
    series = db.create_series("S")
    db.upsert_glossary_term(series, "達洛赫", "Alo")
    db.assign_drama_series(d, series)
    assert {t["term_original"]: t["clashes_with_series"]
            for t in glossary_service.list_title_terms(d)} == {"小明": False, "達洛赫": True}


def test_upgrade_link_runs_twice_and_ignores_other_series_names(isolated_db):
    d, other = _title(), _title()
    own = db.create_series(f"VOD (title {d})")
    db.assign_drama_series(d, own)
    named_for_someone_else = db.create_series(f"VOD (title {d + 99})")
    db.assign_drama_series(other, named_for_someone_else)
    with db.get_conn() as conn:
        db.link_existing_private_series(conn)
        db.link_existing_private_series(conn)
    assert db.get_title_glossary_series(d) == own
    assert db.get_title_glossary_series(other) is None


def test_a_partial_copy_reports_both_lists_and_a_second_copy_adds_nothing(isolated_db):
    d = _title()
    for o, e in (("甲", "A"), ("乙", "B"), ("丙", "C")):
        _add(d, o, e)
    series = db.create_series("S")
    db.upsert_glossary_term(series, "乙", "Bee")
    db.assign_drama_series(d, series)
    first = glossary_service.copy_title_terms_to_series(d)
    assert (sorted(first["copied"]), first["skipped"]) == (["丙", "甲"], ["乙"])
    again = glossary_service.copy_title_terms_to_series(d)
    assert again["copied"] == [] and sorted(again["skipped"]) == ["丙", "乙", "甲"]


def _joined_title_with_own_term():
    """A title that kept 'Anvil' for 達洛赫 after joining a series that has other terms."""
    d = _title()
    _add(d, "達洛赫", "Anvil")
    series = db.create_series("S")
    db.upsert_glossary_term(series, "大白", "Dabai")
    db.assign_drama_series(d, series)
    return d


def test_the_readers_beside_the_run_use_the_title_terms_too(isolated_db):
    from services import scanlate_run_service, vocabulary_hint_service, stronger_engine_service

    d = _joined_title_with_own_term()
    drama = db.get_drama(d)
    wanted = {"達洛赫", "大白"}
    assert {t["term_original"] for t in scanlate_run_service.load_translation_guide(drama)[0]} == wanted
    assert {t["term_original"] for t in stronger_engine_service._glossary(drama)} == wanted
    hint = vocabulary_hint_service.build_vocabulary_hint(d)
    assert "達洛赫" in hint and "大白" in hint


def test_a_title_with_no_series_still_gives_the_comic_its_own_terms(isolated_db):
    from services import scanlate_run_service

    d = _title()
    _add(d, "達洛赫", "Anvil")
    drama = db.get_drama(d)
    drama["series_id"] = None
    terms, notes = scanlate_run_service.load_translation_guide(drama)
    assert [t["term_original"] for t in terms] == ["達洛赫"] and notes == ""
    assert scanlate_run_service.load_translation_guide({"id": 0}) == (None, "")


def test_live_hints_for_a_title_include_its_own_terms(isolated_db):
    from services import live_service

    d = _joined_title_with_own_term()
    hints = live_service._hint_function(db.get_drama(d)["series_id"], None, "zh",
                                        glossary_title=db.get_drama(d))
    assert hints(["達洛赫"])


LOCAL = {"user_id": None, "is_admin": True, "is_local_owner": True}


@pytest.fixture
def household(isolated_db):
    """Alex and Blair: two members, neither an admin."""
    def member(email):
        return {"user_id": db.auth_create_user(email), "is_admin": False,
                "is_local_owner": False, "admin_override": False}
    return member("alex@example.com"), member("blair@example.com")


def _title_of(member, private=0):
    return db.create_drama(title_en="VOD", content_mode="streamer_vod",
                           owner_user_id=member["user_id"], is_private=private)


def test_a_title_made_private_does_not_go_back_to_its_old_shared_series(household):
    alex, blair = household
    d = _title_of(alex)
    _add(d, "小明", "Xiaoming")
    shared = db.get_drama(d)["series_id"]
    ownership_service.unassign_drama_series(alex, d)
    ownership_service.set_private(alex, "drama", d, True)

    _add(d, "大白", "Dabai")

    assert not ownership_service.can_see_drama(blair, d)
    now = db.get_item_ownership("drama", d)
    assert now["series_id"] != shared
    assert (now["series_owner_user_id"], now["series_is_private"]) == (alex["user_id"], 1)


def test_the_new_private_series_keeps_the_titles_own_glossary_and_its_edits_count(household):
    alex, _blair = household
    d = _title_of(alex)
    _add(d, "小明", "Xiaoming", aliases=["明明"], enforce_exact=True)
    shared = db.get_drama(d)["series_id"]
    db.save_word_replacement(shared, "colour", "color")
    db.add_glossary_dismissals(shared, ["路人"])
    ownership_service.unassign_drama_series(alex, d)
    ownership_service.set_private(alex, "drama", d, True)
    _add(d, "大白", "Dabai")

    own = db.get_drama(d)["series_id"]
    rows = {t["term_original"]: t for t in db.list_glossary_terms(own)}
    assert set(rows) == {"小明", "大白"}
    assert (rows["小明"]["aliases"], rows["小明"]["enforce_exact"]) == ("明明", 1)
    assert [(r["find_text"], r["replace_text"]) for r in db.list_word_replacements(own)] == [("colour", "color")]
    assert set(db.list_dismissed_glossary_terms(own, ["路人"])) == {"路人"}
    # The old series' copy no longer stands in for the term edited here.
    _add(d, "小明", "Ming", id=rows["小明"]["id"])
    assert "小明 / 明明 -> Ming" in _run_terms(d, "小明和大白")
    # Leaving again brings it back to this series, not to a third one.
    ownership_service.unassign_drama_series(alex, d)
    _add(d, "师尊", "Shizun")
    assert db.get_drama(d)["series_id"] == own


def test_a_title_shared_after_it_left_does_not_go_back_to_its_old_private_series(household):
    alex, blair = household
    d = _title_of(alex, private=1)
    _add(d, "小明", "Xiaoming")
    private = db.get_drama(d)["series_id"]
    db.save_word_replacement(private, "Real Name", "R.")
    ownership_service.unassign_drama_series(alex, d)
    ownership_service.set_private(alex, "drama", d, False)

    _add(d, "大白", "Dabai")

    assert ownership_service.can_see_drama(blair, d)
    now = db.get_item_ownership("drama", d)
    assert now["series_id"] != private and not now["series_is_private"]
    assert {t["term_original"] for t in db.list_glossary_terms(now["series_id"])} == {"小明", "大白"}
    # The terms were already shown with the title; the private series' replacements never were.
    assert db.list_word_replacements(now["series_id"]) == []


def test_what_only_a_private_series_showed_stays_there_when_its_title_is_shared(household):
    """Outside its series a title shows what its terms are and how they translate. Their notes and
    other spellings were never there for the household to read."""
    alex, _blair = household
    d = _title_of(alex, private=1)
    _add(d, "小明", "Xiaoming", notes="named after a neighbour", aliases=["明明"],
         banned_translations=["Ming"], category="honorific", policy="keep_pinyin", enforce_exact=True)
    private = db.get_drama(d)["series_id"]
    kept = glossary_service.list_glossary_terms(d)
    ownership_service.unassign_drama_series(alex, d)
    ownership_service.set_private(alex, "drama", d, False)

    _add(d, "大白", "Dabai")

    shared = db.get_drama(d)["series_id"]
    copy = next(t for t in db.list_glossary_terms(shared) if t["term_original"] == "小明")
    assert (copy["term_translation"], copy["category"], copy["policy"], copy["enforce_exact"]) \
        == ("Xiaoming", "honorific", "keep_pinyin", 1)
    assert not (copy["notes"] or copy["aliases"] or copy["banned_translations"])
    assert [glossary_service._serialize(t) for t in db.list_glossary_terms(private)] == kept


def test_a_title_given_away_does_not_go_back_to_its_old_owners_series(household):
    alex, blair = household
    d = _title_of(alex, private=1)
    _add(d, "小明", "Xiaoming")
    ownership_service.unassign_drama_series(alex, d)
    ownership_service.set_owner(LOCAL, "drama", d, blair["user_id"])

    _add(d, "大白", "Dabai")

    assert ownership_service.can_see_drama(blair, d) and not ownership_service.can_see_drama(alex, d)
    now = db.get_item_ownership("drama", d)
    assert (now["series_owner_user_id"], now["series_is_private"]) == (blair["user_id"], 1)
    text = _run_terms(d, "小明和大白")
    assert "小明 -> Xiaoming" in text and "大白 -> Dabai" in text


def test_a_job_that_read_the_title_before_it_was_made_private_keeps_it_private(household):
    from services import glossary_common

    alex, blair = household
    d = _title_of(alex)
    read_by_the_job = db.get_drama(d)
    ownership_service.set_private(alex, "drama", d, True)

    sid = glossary_common._series_id(read_by_the_job, required=True)

    assert not ownership_service.can_see_drama(blair, d)
    assert db.get_drama(d)["series_id"] == sid == read_by_the_job["series_id"]
    assert db.get_item_ownership("series", sid)["is_private"] == 1


def test_a_title_joins_a_series_unasked_only_with_the_same_owner_and_privacy(household):
    alex, blair = household
    d = _title_of(alex, private=1)
    for other in (db.create_series("Alex, shared", owner_user_id=alex["user_id"]),
                  db.create_series("Blair, private", owner_user_id=blair["user_id"], is_private=True),
                  db.create_series("PC, private", is_private=True), 10**6):
        assert not db.dramas.assign_series_if_none(d, other)
    row = db.get_item_ownership("drama", d)
    assert (row["series_id"], row["is_private"]) == (None, 1)
    same = db.create_series("Alex, private", owner_user_id=alex["user_id"], is_private=True)
    assert db.dramas.assign_series_if_none(d, same)
    assert db.get_drama(d)["series_id"] == same


def _listed_series_names():
    from services import library_service, series_service
    return ({s["name"] for s in series_service.list_series(None)},
            {s["name"] for s in library_service.list_series_with_dramas(None, include_single=True)})


def test_the_series_made_for_one_titles_terms_is_hidden_from_the_lists(isolated_db):
    d = _title()
    _add(d, "小明", "Xiaoming")
    own = db.get_title_glossary_series(d)
    real = db.create_series("Saga")
    _title(real)
    assert db.glossary_only_series_ids() == {own}
    assert _listed_series_names() == ({"Saga"}, {"Saga"})
    # hiding changes nothing the title uses
    assert db.get_drama(d)["series_id"] == own
    assert "小明 -> Xiaoming" in _run_terms(d, "小明")


def test_a_renamed_or_shared_own_glossary_series_stays_visible(isolated_db):
    renamed, shared = _title(), _title()
    _add(renamed, "小明", "Xiaoming")
    _add(shared, "大白", "Dabai")
    db.rename_series(db.get_title_glossary_series(renamed), "My own name", str.lower)
    second = _title()
    db.assign_drama_series(second, db.get_title_glossary_series(shared))
    assert db.glossary_only_series_ids() == set()
    assert "My own name" in _listed_series_names()[0]


def test_a_hidden_series_is_told_apart_on_the_title_and_the_terms_follow_it_into_a_real_series(isolated_db):
    from api.routers.library_routes import to_detail
    d = _title()
    _add(d, "小明", "Xiaoming")
    assert to_detail(db.get_drama(d)).series_glossary_only is True
    series = db.create_series("Saga")
    db.upsert_glossary_term(series, "大白", "Dabai")
    db.assign_drama_series(d, series)
    assert to_detail(db.get_drama(d)).series_glossary_only is False
    text = _run_terms(d, "小明和大白")
    assert "小明 -> Xiaoming" in text and "大白 -> Dabai" in text
    assert db.glossary_only_series_ids() == {db.get_title_glossary_series(d)}
    assert _listed_series_names()[0] == {"Saga"}
