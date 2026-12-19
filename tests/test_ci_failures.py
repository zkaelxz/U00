"""tools/ci_failures.py: log parsing, history counts, the per-run cache and the default run lookup, with no network."""
import io
import json
import os
import sys
import zipfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))

import ci_failures  # noqa: E402

SHA = "a" * 40
LOG = """2026-12-18T10:00:00.1234567Z \x1b[31mFAILED\x1b[0m tests/test_alpha.py::test_one - assert 1 == 2
2026-12-18T10:00:00.1234567Z ERROR tests/test_beta.py::TestB::test_two
2026-12-18T10:00:01.0000000Z   1) [chromium] › engine-gate.spec.ts:55:5 › Gate › blocks ──────
2026-12-18T10:00:02.0000000Z   1 failed
2026-12-18T10:00:02.0000000Z     [chromium] › engine-gate.spec.ts:55:5 › Gate › blocks
2026-12-18T10:00:02.0000000Z   1 flaky
2026-12-18T10:00:02.0000000Z     [chromium] › other.spec.ts:9:5 › Other › retried
"""


def make_run(rid, branch="feature", event="pull_request", conclusion="failure", sha=SHA, status="completed", day="2026-12-18"):
    return {"id": rid, "head_branch": branch, "event": event, "conclusion": conclusion, "head_sha": sha,
            "status": status, "created_at": day + "T10:00:00Z"}


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_failures, "CACHE_DIR", tmp_path / "cache")


def test_log_parsing_takes_failed_lines_and_ignores_flaky_and_timestamps():
    ids, titles = ci_failures.parse_log(LOG)
    assert ids == ["tests/test_alpha.py::test_one", "tests/test_beta.py::TestB::test_two", "[chromium] engine-gate.spec.ts:55"]
    assert titles["[chromium] engine-gate.spec.ts:55"] == "Gate › blocks"


def test_repro_commands():
    assert ci_failures.repro("[phone] a.spec.ts:7", "e2e (phone, 1, 2)") == "npx playwright test a.spec.ts:7 --project=phone"
    assert ci_failures.repro("tests/t.py::x", "test-shard (3)") == "python -m pytest tests/t.py::x --splits 4 --group 3 -p no:xdist"


def test_counts_split_base_from_other_branches_and_count_retry_passes():
    base = {"branch": "baihe-subtitler", "event": "push", "at": "2026-12-10", "failed": {"t": "j"}, "flaky": []}
    other = {"branch": "feature", "event": "pull_request", "at": "2026-12-15", "failed": {}, "flaky": ["t"]}
    clean = {"branch": "feature", "event": "pull_request", "at": "2026-12-16", "failed": {}, "flaky": []}
    c = ci_failures.count_history([base, other, clean], "t")
    assert c == {"base": ["2026-12-10"], "other": ["2026-12-15"]}
    assert ci_failures.fmt_counts(c) == "baihe-subtitler 1x (2026-12-10..2026-12-10), other 1x (2026-12-15..2026-12-15)"


def fake_gh(calls, run_by_sha=None):
    def gh(path, params=None, raw=False):
        calls.append(path)
        if path.endswith("/jobs"):
            return {"jobs": [{"id": 5, "name": "test-shard (2)", "conclusion": "failure"},
                             {"id": 6, "name": "guards", "conclusion": "success"}]}
        if path.endswith("/logs"):
            return LOG.encode()
        if path.endswith("/artifacts"):
            return {"artifacts": []}
        if "/runs" in path and path.endswith(ci_failures.WORKFLOW + "/runs"):
            return {"workflow_runs": run_by_sha or []}
        raise AssertionError(path)
    return gh


def test_run_record_fetches_logs_for_failed_jobs_only_and_caches(monkeypatch):
    calls = []
    monkeypatch.setattr(ci_failures, "gh", fake_gh(calls))
    rec = ci_failures.run_record("o/r", make_run(11))
    assert rec["failed"]["tests/test_alpha.py::test_one"] == "test-shard (2)"
    assert [c for c in calls if c.endswith("/logs")] == ["repos/o/r/actions/jobs/5/logs"]
    n = len(calls)
    assert ci_failures.run_record("o/r", make_run(11)) == rec
    assert len(calls) == n


def test_green_run_reads_no_logs(monkeypatch):
    calls = []
    monkeypatch.setattr(ci_failures, "gh", fake_gh(calls))
    rec = ci_failures.run_record("o/r", make_run(12, conclusion="success"))
    assert rec["failed"] == {} and not any(c.endswith(("/logs", "/jobs")) for c in calls)


def test_flaky_json_artifact_counts(monkeypatch):
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as z:
        z.writestr("flaky.json", json.dumps([{"project": "phone", "location": "x.spec.ts:20", "title": "t", "run_attempt": "1"}]))

    def gh(path, params=None, raw=False):
        if path.endswith("/artifacts"):
            return {"artifacts": [{"id": 9, "name": "flaky-e2e-phone-1", "expired": False}, {"id": 8, "name": "tested-tree"}]}
        assert path.endswith("/9/zip") and raw
        return blob.getvalue()
    monkeypatch.setattr(ci_failures, "gh", gh)
    assert ci_failures.flaky_ids("o/r", 1) == ["[phone] x.spec.ts:20"]


def test_default_lookup_uses_head_sha_and_picks_newest_run(monkeypatch):
    calls = []
    runs = [make_run(20), make_run(30)]
    monkeypatch.setattr(ci_failures, "gh", fake_gh(calls, runs))
    monkeypatch.setattr(ci_failures.subprocess, "run", lambda *a, **k: type("P", (), {"stdout": SHA + "\n"})())
    assert ci_failures.resolve_run("o/r", None)["id"] == 30


def test_pr_number_and_run_id_are_told_apart(monkeypatch):
    seen = []

    def gh(path, params=None, raw=False):
        seen.append(path)
        if "/pulls/" in path:
            return {"head": {"sha": SHA}}
        if path.endswith("/runs"):
            return {"workflow_runs": [make_run(7)]}
        return make_run(int(path.rsplit("/", 1)[1]))
    monkeypatch.setattr(ci_failures, "gh", gh)
    assert ci_failures.resolve_run("o/r", "4099")["id"] == 7 and "repos/o/r/pulls/4099" in seen
    assert ci_failures.resolve_run("o/r", "29876543210")["id"] == 29876543210


def test_report_is_under_two_kb_lists_repro_and_merges(monkeypatch):
    calls = []
    base_fail = make_run(100, branch="baihe-subtitler", event="push", sha="b" * 40, day="2026-12-17")
    green = make_run(90, branch="baihe-subtitler", event="push", conclusion="success", sha="c" * 40, day="2026-12-16")
    gh = fake_gh(calls)

    def routed(path, params=None, raw=False):
        if path.endswith(ci_failures.WORKFLOW + "/runs"):
            return {"workflow_runs": [base_fail, green]}
        if "/compare/" in path:
            return {"commits": [{"commit": {"message": "Fix x (#4001)\n\nbody"}}, {"commit": {"message": "No pr number"}}]}
        return gh(path, params, raw)
    monkeypatch.setattr(ci_failures, "gh", routed)
    out = ci_failures.report("o/r", base_fail, 50)
    assert "merged since green push ccccccc: #4001" in out
    assert "FAIL [chromium] engine-gate.spec.ts:55 Gate › blocks" in out
    assert "python -m pytest tests/test_alpha.py::test_one --splits 4 --group 2 -p no:xdist" in out
    assert len(out.encode()) <= ci_failures.MAX_BYTES


def test_clip_cuts_long_output():
    out = ci_failures.clip("\n".join(f"line {i} " + "x" * 50 for i in range(100)))
    assert len(out.encode()) <= ci_failures.MAX_BYTES and "cut at" in out


def test_rate_limit_stops_with_a_message_and_exit_2(monkeypatch, capsys):
    def limited(*a, **k):
        raise ci_failures.RateLimited("API rate limit exceeded")
    monkeypatch.setattr(ci_failures, "gh", limited)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    assert ci_failures.main(["x", "4099"]) == 2
    assert "rate limit hit" in capsys.readouterr().out
