"""The red-main alert workflow and the Android APK workflow's PR build. The alert's step runs for real with a
fake `gh` on PATH; the Android checks read the YAML."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"


def _load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _on(wf):
    return wf.get("on", wf.get(True))   # PyYAML reads a bare `on:` key as True


# --- red-main alert -----------------------------------------------------------------

FAKE_GH = """#!/usr/bin/env bash
set -eu
printf '%s\\n' "$*" >> "$GH_LOG"
case "$1 $2" in
  "issue list") printf '%s\\n' "$GH_OPEN" ;;
  "issue create"|"issue comment"|"issue close") ;;
  *) exit 1 ;;
esac
"""


def _alert(tmp_path, conclusion, open_issue="", event="push"):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("needs bash")
    wf = _load("main-red-alert.yml")
    assert _on(wf)["workflow_run"] == {"workflows": ["Tests"], "types": ["completed"], "branches": ["baihe-subtitler"]}
    assert wf["permissions"] == {"issues": "write"}
    job = wf["jobs"]["report"]
    assert not any("uses" in s for s in job["steps"])   # nothing from the repository runs with the issues token
    (step,) = job["steps"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH, encoding="utf-8")
    gh.chmod(0o755)
    log = tmp_path / "gh.log"
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "GH_LOG": str(log),
           "GH_OPEN": open_issue, "GITHUB_REPOSITORY": "o/r", "CONCLUSION": conclusion,
           "RUN_URL": "https://github.com/o/r/actions/runs/1", "SHA": "abcdef1234567890", "EVENT": event}
    proc = subprocess.run([bash, "-c", step["run"]], env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return [line for line in log.read_text(encoding="utf-8").splitlines() if not line.startswith("issue list")]


def test_a_red_run_opens_the_issue_with_its_link(tmp_path):
    (call,) = _alert(tmp_path, "failure")
    assert call.startswith("issue create --repo o/r --title Tests are red on baihe-subtitler")
    assert "abcdef1" in call and "https://github.com/o/r/actions/runs/1" in call


def test_a_later_red_run_comments_on_the_open_issue(tmp_path):
    (call,) = _alert(tmp_path, "timed_out", open_issue="42", event="schedule")
    assert call.startswith("issue comment 42 --repo o/r") and "schedule run" in call


def test_a_green_run_closes_the_open_issue(tmp_path):
    (call,) = _alert(tmp_path, "success", open_issue="42")
    assert call.startswith("issue close 42 --repo o/r") and "Green again" in call


@pytest.mark.parametrize("conclusion,open_issue", [("success", ""), ("cancelled", ""), ("cancelled", "42")])
def test_nothing_is_written_otherwise(tmp_path, conclusion, open_issue):
    assert _alert(tmp_path, conclusion, open_issue) == []


def test_only_push_and_nightly_runs_are_reported():
    cond = _load("main-red-alert.yml")["jobs"]["report"]["if"]
    assert "'push'" in cond and "'schedule'" in cond and "pull_request" not in cond


# --- Android APK on PRs ----------------------------------------------------------------

def test_an_android_change_builds_the_apk_on_its_pr():
    wf = _load("android-apk.yml")
    assert "android/**" in _on(wf)["pull_request"]["paths"]
    assert "if" not in wf["jobs"]["apk"]


def test_only_a_manual_run_or_a_push_of_the_base_branch_reads_the_signing_key_or_publishes():
    wf = _load("android-apk.yml")
    jobs = wf["jobs"]
    assert "ANDROID_DEBUG_KEYSTORE_BASE64" not in str({k: v for k, v in wf.items() if k != "jobs"})
    readers = [name for name, job in jobs.items() if "ANDROID_DEBUG_KEYSTORE_BASE64" in str(job)]
    assert readers == ["sign"]
    sign = jobs["sign"]
    assert sign["if"] == ("(github.event_name == 'workflow_dispatch' || github.event_name == 'push')"
                          " && github.ref == 'refs/heads/baihe-subtitler'")
    assert sign["environment"] == "android-publish"
    assert set(sign["needs"]) == {"apk", "smoke"}
    # The key never meets the repository's code: the only actions are the artifact hand-offs.
    actions = {s["uses"].split("@")[0] for s in sign["steps"] if "uses" in s}
    assert actions == {"actions/download-artifact", "actions/upload-artifact"}
    assert "baihe-android-publish" not in str(jobs["apk"])
    publish = jobs["publish"]
    assert "sign" in publish["needs"]
    assert publish["if"] == ("(github.event_name == 'workflow_dispatch' || github.event_name == 'push')"
                             " && needs.sign.outputs.publish == 'true'")


def test_a_tag_push_or_a_pull_request_can_never_reach_the_signing_key_or_the_release():
    """A v* tag run exists to smoke-test the tag's commit for Promote Release; the key and the release
    upload are for the branch only. The sign job's condition must name the branch ref (a tag's ref is
    refs/tags/...), must not name a pull request event, and publish may only follow sign."""
    wf = _load("android-apk.yml")
    triggers = _on(wf)
    assert "pull_request_target" not in triggers and "workflow_run" not in triggers
    assert triggers["push"]["branches"] == ["baihe-subtitler"]
    assert triggers["push"]["tags"] == ["v*"]
    sign, publish = wf["jobs"]["sign"], wf["jobs"]["publish"]
    assert "github.ref == 'refs/heads/baihe-subtitler'" in sign["if"]
    assert "pull_request" not in sign["if"] and "tags" not in sign["if"]
    assert "pull_request" not in publish["if"]
    assert "sign" in publish["needs"]
    # No other job may be given the key, the release write permission or a ref-free condition.
    for name, job in wf["jobs"].items():
        if name not in ("sign", "publish"):
            assert "secrets." not in str(job) and "contents': 'write'" not in str(job), name


FAKE_COMPARE_GH = """#!/usr/bin/env bash
set -eu
if [ "${GH_FAIL:-}" = 1 ]; then exit 1; fi
printf '%s\\n' $GH_FILES
"""


def _gate(tmp_path, event, ref, files="", fail=False):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("needs bash")
    step = _load("android-apk.yml")["jobs"]["gate"]["steps"][0]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(FAKE_COMPARE_GH, encoding="utf-8")
    gh.chmod(0o755)
    out = tmp_path / "out"
    out.unlink(missing_ok=True)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "GH_FILES": files, "GH_FAIL": "1" if fail else "",
           "GITHUB_REPOSITORY": "o/r", "EVENT": event, "REF": ref, "BEFORE": "a" * 40, "SHA": "b" * 40,
           "GITHUB_OUTPUT": str(out), "GH_TOKEN": "x"}
    proc = subprocess.run([bash, "-c", step["run"]], env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return out.read_text(encoding="utf-8").strip()


def test_a_merge_builds_the_phone_app_only_when_it_changed_the_phone_app(tmp_path):
    branch = "refs/heads/baihe-subtitler"
    assert _gate(tmp_path, "push", branch, "services/x.py docs/a.md") == "run=false"
    assert _gate(tmp_path, "push", branch, "services/x.py android/app/src/main/java/A.java") == "run=true"
    assert _gate(tmp_path, "push", branch, ".github/workflows/android-apk.yml") == "run=true"
    assert _gate(tmp_path, "push", branch, "android-notes.md") == "run=false"


def test_a_tag_a_manual_run_and_an_unreadable_comparison_always_build(tmp_path):
    assert _gate(tmp_path, "push", "refs/tags/v0.2.3", "docs/a.md") == "run=true"
    assert _gate(tmp_path, "workflow_dispatch", "refs/heads/baihe-subtitler") == "run=true"
    assert _gate(tmp_path, "push", "refs/heads/baihe-subtitler", fail=True) == "run=true"


def test_a_comparison_that_may_be_cut_at_300_files_builds(tmp_path):
    many = " ".join(f"docs/f{i}.md" for i in range(300))
    assert _gate(tmp_path, "push", "refs/heads/baihe-subtitler", many) == "run=true"


def test_the_gate_reads_nothing_from_the_repository_and_gates_the_whole_build():
    wf = _load("android-apk.yml")
    gate = wf["jobs"]["gate"]
    assert all("uses" not in s for s in gate["steps"])
    assert gate["permissions"] == {"contents": "read"}
    assert "push" in _on(wf) and "paths" not in _on(wf)["push"]
    assert wf["jobs"]["wrapper"]["needs"] == "gate"
    assert wf["jobs"]["apk"]["needs"] == "wrapper"  # a skipped wrapper skips the build, smoke test, sign and publish


FAKE_PUBLISH_GH = """#!/usr/bin/env bash
set -eu
# The release is the directory $REL. $NEWER lists newer runs (ids), $SIGNED the one whose sign job succeeded;
# the run id is the build number it made.
case "$1 $2" in
  "api repos/o/r/actions/workflows/android-apk.yml/runs?branch=baihe-subtitler&per_page=30") printf '%s\n' $NEWER ;;
  "api repos/o/r/actions/runs/"*) [ "${2##*/runs/}" = "${SIGNED:-none}/jobs?per_page=100" ] && echo success || echo failure ;;
  "run download")
    mkdir -p out; echo "$3" > out/baihe-shell.version; echo "h  a" > out/baihe-shell.apk.sha256; echo apk > out/baihe-shell.apk ;;
  "release view") exit 0 ;;
  "release download")
    out=""; while [ $# -gt 0 ]; do [ "$1" = --output ] && out="$2"; shift; done
    [ -f "$REL/baihe-shell.version" ] && cp "$REL/baihe-shell.version" "$out" || exit 1 ;;
  "release upload") cp out/baihe-shell.version "$REL/baihe-shell.version"; echo x >> "$REL/uploads" ;;
esac
"""


def _publish(tmp_path, mine, on_release=None, newer="", signed=""):
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("needs bash")
    step = _load("android-apk.yml")["jobs"]["publish"]["steps"][0]
    (tmp_path / "gh").write_text(FAKE_PUBLISH_GH)
    (tmp_path / "gh").chmod(0o755)
    rel = tmp_path / "rel"
    rel.mkdir()
    if on_release:
        (rel / "baihe-shell.version").write_text(str(on_release))
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "REL": str(rel), "NEWER": newer, "SIGNED": signed,
           "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": str(mine), "GITHUB_RUN_NUMBER": "5", "GITHUB_SHA": "abc",
           "GH_TOKEN": "t"}
    done = subprocess.run([bash, "-c", step["run"]], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    version = (rel / "baihe-shell.version").read_text().strip()
    uploads = (rel / "uploads").read_text().count("x") if (rel / "uploads").exists() else 0
    return done.returncode, version, uploads


def test_an_older_run_cannot_put_its_build_over_a_newer_one_on_the_release(tmp_path):
    assert _publish(tmp_path, 1352, on_release=1354) == (0, "1354", 0)


def test_a_newer_build_replaces_an_older_one_on_the_release(tmp_path):
    assert _publish(tmp_path, 1354, on_release=1352) == (0, "1354", 1)


def test_a_run_that_displaced_a_newer_signed_run_publishes_the_newer_build(tmp_path):
    # Run 1353 holds the publish slot but 1354 (newer, signed) was dropped from the queue by it.
    assert _publish(tmp_path, 1353, on_release=1352, newer="1355 1354", signed="1354") == (0, "1354", 1)


def test_a_newer_run_that_was_not_signed_is_not_published(tmp_path):
    assert _publish(tmp_path, 1353, on_release=1352, newer="1354", signed="") == (0, "1353", 1)


def test_the_publish_lookup_finds_the_sign_job_by_the_name_it_has():
    # The fake gh ignores jq, so pin what the real filters rely on: the job's display name and the event filter.
    jobs = _load("android-apk.yml")["jobs"]
    assert "name" not in jobs["sign"]  # a display name would make `.name == "sign"` miss it
    run = jobs["publish"]["steps"][0]["run"]
    assert 'select(.name == "sign")' in run
    assert '.event == "push" or .event == "workflow_dispatch"' in run and ".run_number >" in run


def test_publishing_is_serialised_so_two_uploads_never_mix_their_files():
    assert _load("android-apk.yml")["jobs"]["publish"]["concurrency"] == {"group": "android-publish"}


# --- phone smoke test before a phone build is published or a release promoted ----------

def test_the_apk_is_published_only_after_the_emulator_smoke_test_passes():
    jobs = _load("android-apk.yml")["jobs"]
    smoke = jobs["smoke"]
    assert smoke["name"] == "Phone smoke test"  # Promote Release looks the job up by this name
    assert smoke["needs"] == "apk"
    assert "if" not in smoke  # a PR that changes android/ gets it too
    assert {"apk", "smoke"} <= set(jobs["publish"]["needs"])
    steps = [str(s) for s in smoke["steps"]]
    assert any("name': 'baihe-android-release-apk'" in s for s in steps)
    assert any("android/smoke/run_smoke.py --apk apk/app-release.apk" in s for s in steps)
    assert not any("secrets." in s for s in steps)


def test_promoting_needs_a_passing_phone_smoke_test_at_the_tags_commit():
    jobs = _load("promote-release.yml")["jobs"]
    assert "phone-check" in jobs["promote"]["needs"]
    check = jobs["phone-check"]
    assert all("uses" not in s for s in check["steps"])  # nothing from the repository runs
    assert check["permissions"] == {"contents": "read", "actions": "read"}
    (step,) = check["steps"]
    for needle in ("android-apk.yml/runs", "baihe-subtitler", "Phone smoke test", "Nothing was promoted"):
        assert needle in step["run"], needle


def test_promote_accepts_the_tags_own_phone_run_but_only_for_the_tags_commit():
    (step,) = _load("promote-release.yml")["jobs"]["phone-check"]["steps"]
    run = step["run"]
    assert "head_sha=$commit" in run
    # The tag goes to jq as data (env.TAG), never spliced into the filter text.
    assert '.event == "push"' in run and ".head_branch == env.TAG" in run
    # A manual run still has to be of the base branch; the tag name is checked against the strict version pattern first.
    assert '.event == "workflow_dispatch" and .head_branch == "baihe-subtitler"' in run
    assert run.index("is not a release tag") < run.index("android-apk.yml/runs")


def test_the_promote_filter_takes_only_the_tags_commit_from_the_base_branch_or_the_tags_own_push():
    import json
    import re
    run = _load("promote-release.yml")["jobs"]["phone-check"]["steps"][0]["run"]
    filt = re.search(r"--jq '(\[\.workflow_runs.*?\| \.\[\])'\)\"", run, re.S).group(1)
    filt = filt.replace("'\"'\"'$commit'\"'\"'", "c1").replace("'\"$commit\"'", "c1")
    base = "baihe-subtitler"

    def r(i, sha, event, branch):
        return {"id": i, "head_sha": sha, "event": event, "head_branch": branch}
    runs = [r(1, "c1", "push", base), r(2, "c1", "push", "v0.2.3"), r(3, "c1", "workflow_dispatch", base),
            r(4, "c1", "pull_request", base), r(5, "c1", "workflow_dispatch", "other"), r(6, "c1", "push", "v9.9.9"),
            r(7, "c2", "push", base)]
    out = subprocess.run(["jq", "-r", filt], input=json.dumps({"workflow_runs": runs}), capture_output=True,
                         text=True, env={**os.environ, "TAG": "v0.2.3"}, check=True).stdout.split()
    assert out == ["1", "2", "3"]


# --- dependency audit before a release is promoted ----------------------------------

def test_promoting_a_release_waits_for_an_audit_of_the_tags_code():
    promote = _load("promote-release.yml")["jobs"]
    assert "audit" in promote["promote"]["needs"]
    audit = promote["audit"]
    assert audit["uses"] == "./.github/workflows/dependency-audit-code.yml"
    assert audit["with"]["ref"] == "refs/tags/${{ inputs.tag }}"


# --- a recent release check before a release is promoted ---------------------------

def _release_check_step():
    wf = _load("promote-release.yml")
    assert _on(wf)["workflow_dispatch"]["inputs"]["release_check"]["required"] is True
    jobs = wf["jobs"]
    assert "release-check" in jobs["promote"]["needs"]
    (step,) = jobs["release-check"]["steps"]
    assert "uses" not in step  # nothing from the repository runs
    return step


def _run_release_check(stamp):
    if os.name == "nt" or not shutil.which("bash"):
        pytest.skip("needs bash and GNU date (the job runs on ubuntu)")
    step = _release_check_step()
    env = {**os.environ, **{k: v for k, v in step["env"].items() if k != "STAMP"}, "STAMP": stamp}
    return subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True, timeout=30)


def test_promoting_needs_a_release_check_from_the_last_seven_days():
    import datetime

    today = datetime.datetime.now(datetime.timezone.utc).date()
    for days, ok in ((0, True), (7, True), (-1, True), (8, False), (-2, False)):
        stamp = (today - datetime.timedelta(days=days)).strftime("%Y%m%d") + "-101500"
        proc = _run_release_check(stamp)
        assert (proc.returncode == 0) is ok, (days, proc.stdout)
    for bad in ("", "20261124", "20261340-101500", "20261124-101500; echo hi"):
        proc = _run_release_check(bad)
        assert proc.returncode != 0 and "Nothing was promoted" in proc.stdout, bad


def test_the_audit_checks_out_the_given_commit_with_a_read_only_token():
    code = _load("dependency-audit-code.yml")
    assert "workflow_call" in _on(code)
    assert code["permissions"] == {"contents": "read"}
    for name, job in code["jobs"].items():
        assert "permissions" not in job, name
        checkouts = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")]
        assert [c["with"]["ref"] for c in checkouts] == ["${{ inputs.ref }}"], name
    assert set(code["jobs"]) == {"python", "npm", "go"}


PILLOW_SKIP = {"id": "CVE-2026-137940", "fix_versions": []}


@pytest.mark.parametrize("vulns,code,says", [
    ([PILLOW_SKIP], 0, "none"),
    ([], 0, "::warning::CVE-2026-137940 is no longer skipped"),
    ([{**PILLOW_SKIP, "fix_versions": ["13.0.1"]}], 1, "fixed in 13.0.1"),
    ([PILLOW_SKIP, {"id": "CVE-0000-1", "fix_versions": []}], 1, "CVE-0000-1"),
    (None, 1, ""),
])
def test_the_audit_skips_only_the_unfixed_pillow_advisory(tmp_path, vulns, code, says):
    if os.name == "nt" or not shutil.which("bash"):
        pytest.skip("needs bash (the job runs on ubuntu)")
    (step,) = [s for s in _load("dependency-audit-code.yml")["jobs"]["python"]["steps"]
               if s.get("name", "").startswith("Audit requirements")]
    # Stands in for pip-audit: writes the report to the path after -o, or crashes before writing one.
    fake = tmp_path / "pip-audit"
    if vulns is None:
        fake.write_text("#!/bin/bash\nexit 1\n")
    else:
        report = json.dumps({"dependencies": [{"name": "pillow", "version": "13.0.0", "vulns": vulns}]})
        fake.write_text(f"#!/bin/bash\necho '{report}' > \"${{@: -1}}\"\nexit {1 if vulns else 0}\n")
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path)}
    # GitHub runs a step with bash -e.
    done = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, cwd=ROOT, capture_output=True,
                          text=True, timeout=60)
    assert done.returncode == code, done.stdout + done.stderr
    assert says in done.stdout


def test_the_weekly_audit_still_runs_the_same_checks():
    weekly = _load("dependency-audit.yml")
    assert weekly["jobs"]["code"]["uses"] == "./.github/workflows/dependency-audit-code.yml"
    assert "schedule" in _on(weekly)
