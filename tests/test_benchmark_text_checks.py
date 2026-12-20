"""Pronoun-flip and missed-name counts on translation results in the Benchmark Lab."""
import json

import db
from services import benchmark_lab_service as svc
from services.benchmark_scoring_service import gender_flip, names_missed


def test_gender_flip_needs_one_gender_on_each_side_and_they_differ():
    assert gender_flip("He left.", "She left.")
    assert gender_flip("She said her name.", "He said his name.")
    assert not gender_flip("She left.", "She left early.")
    assert not gender_flip("They left.", "She left.")
    # Two people in one line: the pronouns can't be paired without the source.
    assert not gender_flip("He told her.", "She told him.")
    assert gender_flip("He's gone.", "She's gone.")


def test_names_missed_matches_whole_words_without_case():
    assert names_missed("alex left.", "Alex Example left.", ["Alex"]) == []
    assert names_missed("The boy left.", "Alex left.", ["Alex"]) == ["Alex"]
    assert names_missed("Lily left.", "Li left.", ["Li"]) == ["Li"]
    # A name the reference doesn't hold is not demanded of the output.
    assert names_missed("The boy left.", "He left.", ["Alex"]) == []


def _translation_run(series_id, outputs):
    options = {"series_id": series_id} if series_id else {}
    sid = db.create_benchmark_session({"label": "t", "stage": "translation", "engine": "stub", "model": "m",
                                       "context_settings": json.dumps({"translate_options": options}),
                                       "status": "finished", "case_count": len(outputs)})
    for i, (reference, output) in enumerate(outputs):
        case_id = db.create_benchmark_case(f"c{i}", "translation", "novel", source_text="x", reference_text=reference)
        db.save_benchmark_result(sid, {"id": case_id, "label": f"c{i}"}, {"output_text": output, "score": 0.5})
    return sid


def test_run_counts_flips_and_missed_names(isolated_db):
    series = db.create_series("Sample")
    db.upsert_glossary_term(series, "亚历克斯", "Alex Example", category="person_name")
    sid = _translation_run(series, [("She met Alex Example.", "He met Alex Example."),
                                    ("Alex Example left.", "The boy left."),
                                    ("It rained.", "It rained.")])
    detail = svc.get_run(sid)
    assert [r["gender_flip"] for r in detail["results"]] == [True, False, False]
    assert [r["names_missed"] for r in detail["results"]] == [[], ["Alex Example"], []]
    assert detail["run"]["gender_flips"] == 1 and detail["run"]["names_missed_count"] == 1


def test_run_without_series_checks_pronouns_only(isolated_db):
    sid = _translation_run(None, [("She left.", "He left.")])
    detail = svc.get_run(sid)
    assert detail["results"][0]["gender_flip"] is True and detail["results"][0]["names_missed"] == []


def test_transcription_run_has_no_text_checks(isolated_db):
    sid = db.create_benchmark_session({"label": "t", "stage": "transcription", "engine": "whisper", "model": "m",
                                       "context_settings": "{}", "status": "finished", "case_count": 1})
    case_id = db.create_benchmark_case("c", "transcription", "audio_drama", reference_text="She left.")
    db.save_benchmark_result(sid, {"id": case_id, "label": "c"}, {"output_text": "He left.", "score": 0.5})
    detail = svc.get_run(sid)
    assert detail["results"][0].get("gender_flip") is None and detail["run"]["gender_flips"] is None


def test_arena_carries_checks_per_cell(isolated_db):
    a = _translation_run(None, [("She left.", "She left.")])
    b = _translation_run(None, [("She left.", "He left.")])
    # Both runs scored the same case only when they share its id; point b's result at a's case.
    case_id = db.list_benchmark_cases("translation")[0]["id"]
    import contextlib
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("DELETE FROM benchmark_results WHERE session_id = ?", (b,))
        conn.commit()
    db.save_benchmark_result(b, {"id": case_id, "label": "c0"}, {"output_text": "He left.", "score": 0.4})
    result = svc.arena([a, b])
    assert [c["gender_flip"] for c in result["rows"][0]["results"]] == [False, True]
    assert [r["gender_flips"] for r in result["runs"]] == [0, 1]
