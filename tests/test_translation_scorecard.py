import json

from tools import translation_scorecard as sc


def _gold():
    return [{"id": "a", "ref": "He smiled at her.", "edited": True},
            {"id": "b", "ref": "Night fell over the town."},
            {"id": "c", "ref": "She left without a word."}]


def test_missing_id_is_blank_not_shifted():
    row = sc.score_set(_gold(), {"a": "He smiled at her.", "c": "She left without a word."})
    assert row["blank"] == 1 and row["exact"] == 2
    assert row["units"]["b"] == 0.0 and row["units"]["c"] == 100.0
    assert row["chrf_edited"] == 100.0 and row["n_edited"] == 1


def test_verdict_needs_gap_beyond_noise():
    good = sc.score_set(_gold(), {"a": "He smiled at her.", "b": "Night fell over the town.", "c": "She left without a word."})
    bad = sc.score_set(_gold(), {"a": "He grinned.", "b": "It got dark.", "c": "She went."})
    p = sc.paired(good, bad)
    assert sc.verdict(p) == "worse" and sc.verdict(sc.paired(good, good)) == "same"
    assert sc.verdict(p, noise=abs(p["diff"]) + 1) == "same"


def test_cli_score_then_compare(tmp_path, capsys):
    (tmp_path / "g.json").write_text(json.dumps(_gold()))
    (tmp_path / "m.json").write_text(json.dumps({"sets": [{"id": "s", "gold": "g.json"}]}))
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "s.json").write_text(json.dumps({"a": "He smiled at her.", "b": "Night fell.", "c": "She left."}))
    out = tmp_path / "row.json"
    assert sc.main(["score", str(tmp_path / "m.json"), str(runs), "--out", str(out)]) == 0
    assert sc.main(["compare", str(out), str(out)]) == 0
    assert "s: same" in capsys.readouterr().out


def test_flips_and_missed_names_are_counted_and_blanks_are_not():
    gold = [{"id": "a", "ref": "She left.", "names": []},
            {"id": "b", "ref": "Alex Example left.", "names": ["Alex Example"]},
            {"id": "c", "ref": "She sat.", "names": []}]
    row = sc.score_set(gold, {"a": "He left.", "b": "The boy left."})
    assert (row["gender_flips"], row["names_missed"], row["blank"]) == (1, 1, 1)
    better = sc.score_set(gold, {"a": "She left.", "b": "Alex Example left.", "c": "She sat."})
    assert (better["gender_flips"], better["names_missed"]) == (0, 0)
    assert "pronoun flips 1 -> 0" in sc.compare({"s": row}, {"s": better})[0]


def test_compare_reads_scores_saved_before_the_counts_existed():
    old = {k: v for k, v in sc.score_set(_gold(), {"a": "x"}).items() if k not in ("gender_flips", "names_missed")}
    assert "pronoun flips 0 -> 0" in sc.compare({"s": old}, {"s": old})[0]
