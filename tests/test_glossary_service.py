"""Tests for services/glossary_service.py (fully mocked/isolated)."""
import pytest

from glossary import glossary_io
from translate import translation_guide as tguide
from engine_backends.engine_registry import WORKFLOW_TIERS
from services import glossary_service as gs
from lib.errors import (
    ConflictError, InvalidInputError, NotFoundError,
)


def _drama(db, name="A", series=True):
    sid = db.get_or_create_series(name) if series else None
    did = db.create_drama(title_en=f"D-{name}", series_id=sid)
    return did, sid


FULL = {"term_original": "沈清疑", "term_translation": "Shen Qingyi", "notes": "hero",
        "category": "person_name", "policy": "keep_pinyin", "enforce_exact": True,
        "aliases": ["清疑", "Qing Yi"], "banned_translations": ["Shen Clear Doubt"]}


class TestNoSeries:
    def test_reads_empty_and_the_first_write_creates_the_titles_own_series(self, isolated_db):
        did, _ = _drama(isolated_db, series=False)
        assert gs.list_glossary_terms(did) == []
        assert gs.get_instructions(did) == {"project_instructions": "", "series_instructions": ""}
        assert gs.bulk_delete_glossary_terms(did, [1], confirm=True) == {"deleted": [], "not_found": [1]}
        assert gs.set_project_instructions(did, "hi")["project_instructions"] == "hi"
        # Reads never create a series; the first write does.
        assert not isolated_db.get_drama(did)["series_id"]
        gs.upsert_glossary_term(did, FULL)
        assert isolated_db.get_drama(did)["series_id"]
        assert [t["term_original"] for t in gs.list_glossary_terms(did)] == [FULL["term_original"]]

    def test_unknown_drama(self, isolated_db):
        with pytest.raises(NotFoundError):
            gs.list_glossary_terms(999)


class TestCrud:
    def test_round_trip_all_fields(self, isolated_db):
        did, _ = _drama(isolated_db)
        saved = gs.upsert_glossary_term(did, FULL)
        for k, v in FULL.items():
            assert saved[k] == v
        assert gs.list_glossary_terms(did) == [saved]

    def test_upsert_by_original_updates(self, isolated_db):
        did, _ = _drama(isolated_db)
        a = gs.upsert_glossary_term(did, FULL)
        b = gs.upsert_glossary_term(did, {**FULL, "term_translation": "Shen Q."})
        assert a["id"] == b["id"] and b["term_translation"] == "Shen Q."
        assert len(gs.list_glossary_terms(did)) == 1

    def test_create_path_preserves_omitted_fields(self, isolated_db):
        did, _ = _drama(isolated_db)
        gs.upsert_glossary_term(did, FULL)
        b = gs.upsert_glossary_term(did, {"term_original": FULL["term_original"],
                                          "term_translation": "Shen Q."})
        assert b["term_translation"] == "Shen Q."
        for k in ("notes", "aliases", "banned_translations", "enforce_exact",
                  "category", "policy"):
            assert b[k] == FULL[k]
        c = gs.upsert_glossary_term(did, {"term_original": FULL["term_original"],
                                          "term_translation": "Shen Q.", "notes": ""})
        assert c["notes"] == "" and c["aliases"] == FULL["aliases"]
        new = gs.upsert_glossary_term(did, {"term_original": "别人", "term_translation": "X"})
        assert new["aliases"] == [] and new["enforce_exact"] is False and new["notes"] == ""

    def test_update_by_id_renames_and_keeps_omitted(self, isolated_db):
        did, _ = _drama(isolated_db)
        a = gs.upsert_glossary_term(did, FULL)
        b = gs.upsert_glossary_term(did, {"id": a["id"], "term_original": "沈清"})
        assert b["id"] == a["id"] and b["term_original"] == "沈清"
        assert b["aliases"] == FULL["aliases"] and b["term_translation"] == "Shen Qingyi"
        assert len(gs.list_glossary_terms(did)) == 1

    def test_rename_onto_existing_conflicts(self, isolated_db):
        did, _ = _drama(isolated_db)
        a = gs.upsert_glossary_term(did, FULL)
        gs.upsert_glossary_term(did, {"term_original": "X", "term_translation": "Y"})
        with pytest.raises(ConflictError):
            gs.upsert_glossary_term(did, {"id": a["id"], "term_original": "X"})

    def test_clear_lists(self, isolated_db):
        did, _ = _drama(isolated_db)
        gs.upsert_glossary_term(did, FULL)
        out = gs.upsert_glossary_term(did, {**FULL, "aliases": [], "banned_translations": []})
        assert out["aliases"] == [] and out["banned_translations"] == []

    def test_delete_requires_confirm(self, isolated_db):
        did, _ = _drama(isolated_db)
        t = gs.upsert_glossary_term(did, FULL)
        with pytest.raises(InvalidInputError):
            gs.bulk_delete_glossary_terms(did, [t["id"]])
        assert len(gs.list_glossary_terms(did)) == 1
        out = gs.bulk_delete_glossary_terms(did, [t["id"]], confirm=True)
        assert out == {"deleted": [t["id"]], "not_found": []}
        assert gs.list_glossary_terms(did) == []
        out = gs.bulk_delete_glossary_terms(did, [t["id"]], confirm=True)
        assert out == {"deleted": [], "not_found": [t["id"]]}


class TestValidation:
    @pytest.mark.parametrize("patch", [
        {"category": "nope"}, {"policy": "nope"}, {"enforce_exact": "yes"},
        {"aliases": "a|b"}, {"aliases": [""]}, {"aliases": ["a|b"]}, {"aliases": [1]},
        {"banned_translations": ["  "]}, {"term_original": ""}, {"term_translation": None},
        {"aliases": ["x"] * (gs.MAX_LIST_ITEMS + 1)},
        {"term_original": "x" * (gs.MAX_TERM_LEN + 1)},
        {"notes": "x" * (gs.MAX_NOTES_LEN + 1)},
        {"aliases": ["x" * (gs.MAX_ITEM_LEN + 1)]},
    ])
    def test_rejected(self, isolated_db, patch):
        did, _ = _drama(isolated_db)
        with pytest.raises(InvalidInputError):
            gs.upsert_glossary_term(did, {**FULL, **patch})
        assert gs.list_glossary_terms(did) == []

    def test_error_does_not_echo_user_text(self, isolated_db):
        did, _ = _drama(isolated_db)
        with pytest.raises(InvalidInputError) as e:
            gs.upsert_glossary_term(did, {**FULL, "category": "SECRETVALUE"})
        assert "SECRETVALUE" not in str(e.value)


class TestIsolation:
    def test_cross_series(self, isolated_db):
        da, _ = _drama(isolated_db, "A")
        db_, _ = _drama(isolated_db, "B")
        t = gs.upsert_glossary_term(da, FULL)
        assert gs.list_glossary_terms(db_) == []
        out = gs.bulk_delete_glossary_terms(db_, [t["id"]], confirm=True)
        assert out == {"deleted": [], "not_found": [t["id"]]}
        with pytest.raises(NotFoundError):
            gs.upsert_glossary_term(db_, {"id": t["id"], "term_translation": "hacked"})
        assert gs.list_glossary_terms(da)[0]["term_translation"] == "Shen Qingyi"

    def test_same_series_dramas_share(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        d1 = isolated_db.create_drama(title_en="1", series_id=sid)
        d2 = isolated_db.create_drama(title_en="2", series_id=sid)
        gs.upsert_glossary_term(d1, FULL)
        assert len(gs.list_glossary_terms(d2)) == 1


class TestInstructions:
    def test_independent_round_trip(self, isolated_db):
        did, _ = _drama(isolated_db)
        gs.set_project_instructions(did, "proj")
        out = gs.set_series_instructions(did, "ser")
        assert out == {"project_instructions": "proj", "series_instructions": "ser"}
        assert gs.set_project_instructions(did, "proj2") == {
            "project_instructions": "proj2", "series_instructions": "ser"}
        assert gs.set_series_instructions(did, "") == {
            "project_instructions": "proj2", "series_instructions": ""}

    def test_series_instructions_shared_project_not(self, isolated_db):
        sid = isolated_db.get_or_create_series("S")
        d1 = isolated_db.create_drama(title_en="1", series_id=sid)
        d2 = isolated_db.create_drama(title_en="2", series_id=sid)
        gs.set_series_instructions(d1, "shared")
        gs.set_project_instructions(d1, "mine")
        assert gs.get_instructions(d2) == {"project_instructions": "", "series_instructions": "shared"}

    def test_caps_and_types(self, isolated_db):
        did, _ = _drama(isolated_db)
        big = "x" * (gs.MAX_INSTRUCTIONS_LEN + 1)
        with pytest.raises(InvalidInputError):
            gs.set_project_instructions(did, big)
        with pytest.raises(InvalidInputError):
            gs.set_series_instructions(did, big)
        with pytest.raises(InvalidInputError):
            gs.set_project_instructions(did, 5)


class TestCatalogues:
    def test_match_real_constants(self):
        c = gs.get_catalogues()
        assert [p["key"] for p in c["style_presets"]] == list(tguide.PICKER_STYLE_PRESETS)
        assert {p["key"]: p["label"] for p in c["style_presets"]} == {
            k: v["label"] for k, v in tguide.PICKER_STYLE_PRESETS.items()}
        assert {x["key"]: x["label"] for x in c["term_categories"]} == glossary_io.TERM_CATEGORIES
        assert {x["key"]: x["label"] for x in c["term_policies"]} == {
            k: v["label"] for k, v in glossary_io.TERM_POLICIES.items()}
        assert [t["key"] for t in c["workflow_tiers"]] == list(WORKFLOW_TIERS)

    def test_no_secrets_or_paths(self, isolated_db):
        did, _ = _drama(isolated_db)
        gs.upsert_glossary_term(did, FULL)
        blob = repr(gs.get_catalogues()) + repr(gs.list_glossary_terms(did))
        for bad in ("api_key", "token", "secret", str(isolated_db.LIBRARY_DIR)):
            assert bad not in blob.lower() or bad == ""
        assert set(gs.get_catalogues()["workflow_tiers"][0]) == {
            "key", "label", "translation_engine", "engine_model", "reflect", "auto_qc"}


class TestOwnSeries:
    def test_carries_the_titles_owner_and_privacy_and_clears_its_own_flag(self, isolated_db):
        did = isolated_db.create_drama(title_en="Solo", owner_user_id=7, is_private=1)
        gs.upsert_glossary_term(did, FULL)
        drama = isolated_db.get_drama(did)
        series = next(s for s in isolated_db.list_series() if s["id"] == drama["series_id"])
        assert series["owner_user_id"] == 7 and series["is_private"] == 1
        assert not drama["is_private"]

    def test_never_joins_a_series_someone_else_already_named_the_same(self, isolated_db):
        did = isolated_db.create_drama(title_en="Solo")
        taken = isolated_db.create_series(f"Solo (title {did})", owner_user_id=99, is_private=True)
        gs.upsert_glossary_term(did, FULL)
        assert isolated_db.get_drama(did)["series_id"] not in (None, taken)

    def test_a_second_write_reuses_the_same_series(self, isolated_db):
        did = isolated_db.create_drama(title_en="Solo")
        gs.upsert_glossary_term(did, FULL)
        first = isolated_db.get_drama(did)["series_id"]
        gs.upsert_glossary_term(did, {**FULL, "term_original": "另一个", "term_translation": "Another"})
        assert isolated_db.get_drama(did)["series_id"] == first
        assert len(gs.list_glossary_terms(did)) == 2

    def test_a_refused_write_makes_no_series(self, isolated_db):
        did = isolated_db.create_drama(title_en="Solo")
        with pytest.raises(InvalidInputError):
            gs.upsert_glossary_term(did, {"term_original": "x"})
        with pytest.raises(InvalidInputError):
            gs.set_series_instructions(did, "x" * 100000)
        with pytest.raises(InvalidInputError):
            gs.import_glossary_text(did, "")
        assert not isolated_db.get_drama(did)["series_id"]

    def test_restoring_proposals_reads_only(self, isolated_db):
        from services import glossary_extract_service as ge
        did = isolated_db.create_drama(title_en="Solo")
        assert ge.restore_glossary_proposals(did, ["a"]) == {"changed": 0}
        assert not isolated_db.get_drama(did)["series_id"]


class TestCsvRoundTrip:
    def test_aliases_and_banned_translations_survive_export_and_import(self, isolated_db):
        did, _ = _drama(isolated_db)
        gs.upsert_glossary_term(did, {"term_original": "沈清仪", "term_translation": "Shen Qingyi",
                                      "aliases": ["清仪", "小沈"], "banned_translations": ["Chen"]})
        csv_text = gs.glossary_csv(did)
        other, _ = _drama(isolated_db, name="B")
        gs.import_glossary_text(other, csv_text, "g.csv")
        [term] = gs.list_glossary_terms(other)
        assert term["aliases"] == ["清仪", "小沈"] and term["banned_translations"] == ["Chen"]

    def test_the_import_limit_covers_what_the_export_can_hold(self):
        assert gs.MAX_IMPORT_TERMS >= 10_000


class TestCsvIncludesSharedTerms:
    def test_export_carries_shared_terms_and_the_series_wins_on_a_clash(self, isolated_db):
        did, sid = _drama(isolated_db)
        gid = isolated_db.create_shared_glossary_group("Streamer", None)
        isolated_db.save_shared_glossary_term(gid, None, "ヤソ", "Yaso", "", None, None, 0, "", "")
        isolated_db.save_shared_glossary_term(gid, None, "共通", "Shared word", "", None, None, 0, "", "")
        isolated_db.set_series_shared_group(sid, gid)
        gs.upsert_glossary_term(did, {"term_original": "ヤソ", "term_translation": "Own Yaso"})
        other, _ = _drama(isolated_db, name="B")
        gs.import_glossary_text(other, gs.glossary_csv(did), "g.csv")
        got = {t["term_original"]: t["term_translation"] for t in gs.list_glossary_terms(other)}
        assert got == {"ヤソ": "Own Yaso", "共通": "Shared word"}
