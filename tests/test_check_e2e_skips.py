"""tools/check_e2e_skips.py: a skipped e2e test that is not on the allowlist fails CI."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))

import check_e2e_skips  # noqa: E402


def report(*specs):
    return {"suites": [{"file": "a.spec.ts", "specs": [], "suites": [
        {"title": "group", "specs": [{"title": t, "file": f, "tests": [{"status": s}]} for f, t, s in specs]}]}]}


def test_unlisted_skip_is_reported_and_listed_or_passing_ones_are_not():
    r = report(("a.spec.ts", "needs video", "skipped"), ("a.spec.ts", "shots", "skipped"), ("a.spec.ts", "ok", "expected"))
    assert check_e2e_skips.unexpected_skips(r, ["a.spec.ts :: shots"]) == ["a.spec.ts :: needs video"]


def test_main_exit_code(tmp_path, capsys):
    path = tmp_path / "results.json"
    path.write_text(json.dumps(report(("a.spec.ts", "needs video", "skipped"))))
    assert check_e2e_skips.main(["x", str(path)]) == 1
    assert "needs video" in capsys.readouterr().out
    path.write_text(json.dumps(report(("a.spec.ts", "ok", "expected"))))
    assert check_e2e_skips.main(["x", str(path)]) == 0


def test_allowlist_entries_name_real_specs():
    with open(check_e2e_skips.ALLOWLIST, encoding="utf-8") as f:
        entries = json.load(f)
    e2e = os.path.join(os.path.dirname(check_e2e_skips.ALLOWLIST))
    for entry in entries:
        file, title = entry.split(" :: ", 1)
        with open(os.path.join(e2e, file), encoding="utf-8") as spec:
            assert title in spec.read(), entry


def mixed_report():
    def spec(title, line, status):
        return {"title": title, "file": "a.spec.ts", "line": line, "tests": [{"projectName": "chromium", "status": status}]}
    return {"suites": [{"file": "a.spec.ts", "suites": [{"title": "group", "specs": [
        spec("passes", 1, "expected"), spec("retry-pass", 20, "flaky"), spec("skips", 30, "skipped"), spec("fails", 40, "unexpected")]}]}]}


def test_only_flaky_tests_are_recorded():
    assert check_e2e_skips.flaky_tests(mixed_report(), "2") == [
        {"project": "chromium", "location": "a.spec.ts:20", "title": "retry-pass", "run_attempt": "2"}]


def test_flaky_is_written_even_when_a_skip_fails_the_job(tmp_path, monkeypatch):
    path = tmp_path / "results.json"
    path.write_text(json.dumps(mixed_report()))
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert check_e2e_skips.main(["x", str(path)]) == 1
    assert json.loads((tmp_path / "flaky.json").read_text())[0]["title"] == "retry-pass"
    assert "[chromium] a.spec.ts:20" in summary.read_text()


def test_flaky_alone_does_not_fail_and_no_file_without_flaky(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    path = tmp_path / "results.json"
    r = mixed_report()
    r["suites"][0]["suites"][0]["specs"] = [s for s in r["suites"][0]["suites"][0]["specs"] if s["title"] == "retry-pass"]
    path.write_text(json.dumps(r))
    assert check_e2e_skips.main(["x", str(path)]) == 0
    assert (tmp_path / "flaky.json").exists()
    (tmp_path / "flaky.json").unlink()
    path.write_text(json.dumps(report(("a.spec.ts", "ok", "expected"))))
    assert check_e2e_skips.main(["x", str(path)]) == 0
    assert not (tmp_path / "flaky.json").exists()
