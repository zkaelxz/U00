"""tools/scanlate_regress.py's baseline: what it keeps, and the compare that decides its exit code."""
import json

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

from tools import scanlate_regress as regress  # noqa: E402


def _row(balloon, problems=(), left=None):
    row = {"balloon": balloon, "text": "Private line", "problems": list(problems)}
    if left is not None:
        row["detector_left"] = left
    return row


def test_balloons_are_named_by_stored_id_else_by_place():
    assert regress._balloon_key({"id": 41}, 0) == "id 41"
    assert regress._balloon_key({}, 2) == "region 3"


def test_the_baseline_keeps_problems_but_no_text():
    record = regress.baseline_record({"page01": [_row("id 1", ["tiny-text", "off-centre"], left=0)]}, True)
    assert record["pages"] == {"page01": {"id 1": {"problems": ["off-centre", "tiny-text"], "detector_left": 0}}}
    assert "Private" not in json.dumps(record)


def test_a_new_problem_or_more_lettering_left_is_worse_and_a_lost_one_better():
    old = regress.baseline_record({"page01": [_row("id 1", ["off-centre"], 0), _row("id 2", [], 0)]}, True)
    new = regress.baseline_record({"page01": [_row("id 1", ["source-left"], 0), _row("id 2", [], 2)]}, True)
    result = regress.compare(old, new)
    assert result["worse"] == ["page01 id 1: new source-left",
                               "page01 id 2: detector finds 2 lettering boxes after the erase, was 0"]
    assert result["better"] == ["page01 id 1: no longer off-centre"]


def test_pages_and_balloons_on_one_side_only_are_not_compared():
    old = regress.baseline_record({"page01": [_row("id 1")], "page02": [_row("id 1")]}, False)
    new = regress.baseline_record({"page01": [_row("id 9")], "page03": [_row("id 1")]}, False)
    result = regress.compare(old, new)
    assert result["worse"] == [] and result["unmatched"] == [
        "page01 id 1: only in the baseline", "page01 id 9: only in the run",
        "page02: only in the baseline", "page03: only in the run"]


def test_the_exit_code_says_whether_a_balloon_got_worse(tmp_path, monkeypatch, capsys):
    samples = tmp_path / "samples"
    samples.mkdir()
    cv2.imwrite(str(samples / "page01.png"), np.full((20, 20, 3), 255, np.uint8))
    (samples / "page01.json").write_text('{"regions": []}', encoding="utf-8")
    problems = []
    monkeypatch.setattr(regress, "check_page",
                        lambda image, regions, out_dir, stem, judge=False: ([_row("id 1", problems)], image))
    base = tmp_path / "base.json"
    out = ["--out", str(tmp_path / "out")]
    assert regress.main([str(samples), *out, "--save-baseline", str(base)]) == 0
    assert regress.main([str(samples), *out, "--baseline", str(base)]) == 0
    problems.append("fill-outside-balloon")
    capsys.readouterr()
    assert regress.main([str(samples), *out, "--baseline", str(base)]) == 1
    assert "WORSE: page01 id 1: new fill-outside-balloon" in capsys.readouterr().out
    assert regress.main([str(samples), *out, "--baseline", str(base), "--detector-judge"]) == 2
