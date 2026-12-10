"""Which CI jobs a green PR run of the identical tree already ran: after a merge to the base branch, and
when auto-merge is turned on.

    python tools/ci_tested_tree.py --write tested.json < outputs      (PR run: record what it tests)
    python tools/ci_tested_tree.py --after-merge < outputs           (push run: drop what was run)
    python tools/ci_tested_tree.py --on-approval < outputs           (auto-merge turned on: drop what was run)

`outputs` is the `name=true|false` lines tools/ci_changes.py printed. A squash merge of a PR whose
last green run tested the same merge tree adds nothing that run did not test, so the push run keeps
only a browser run that run deferred. Every lookup failure prints the push run's outputs unchanged, so a
broken lookup may cost minutes, never skip a job. A merge that changes CI or dependency files
(ci_changes' "everything" files) always runs everything, since the PR run used its own copy of the
workflow; so does a run from a fork, a newer run of the same tree that did not pass, and a merge onto
a base other than the one the run tested (which also covers a rebase merge of several commits). A nightly
scheduled run still runs everything. Turning auto-merge on starts a new run of the same PR; it keeps
only what the newest earlier run of the same head skipped (the browser tests it deferred), and only when
that run is green, from this repo, and tested the same merge tree on the same base.
"""
import argparse
import io
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile

import ci_changes

ARTIFACT = "tested-tree"
BASE_BRANCH = "baihe-subtitler"
_FILE = "tested.json"
_API = "https://api.github.com"
_TIMEOUT = 10
_MAX_ARTIFACT_BYTES = 64 * 1024
# Groups a PR run's outputs say it ran or judged unneeded, and the push output each one lets go.
_SKIPPABLE = ("run_e2e", "run_windows_scripts", "run_caddy", "run_app_checks")


def parse_outputs(text):
    out = {}
    for line in text.splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and name in ci_changes.OUTPUTS and value in ("true", "false"):
            out[name] = value == "true"
    if set(out) != set(ci_changes.OUTPUTS):
        raise ValueError("incomplete outputs")
    return out


def print_outputs(outputs, stream=sys.stdout):
    for name in ci_changes.OUTPUTS:
        stream.write(f"{name}={str(outputs[name]).lower()}\n")


def after_tested(push, tested):
    """The push run's outputs minus what `tested` (a green PR run's outputs) already judged.
    `guards` and the `test` gate always run, and `test-shard` runs at least the tests that
    read frontend files. A group the PR run skipped because the diff does not reach it is also
    dropped: the tree and base are identical, so the push would judge it the same way. Only a
    deferred browser run was never judged, so it stays."""
    out = dict(push)
    if tested["run_full_pytest"] and not tested["run_sources_subset"]:
        out["run_full_pytest"] = False
        out["run_sources_subset"] = False
    for name in _SKIPPABLE:
        deferred = name == "run_e2e" and tested["e2e_deferred"]
        if not deferred:
            out[name] = False
    return out


def _merged_files():
    return subprocess.run(["git", "diff", "--name-only", "--no-renames", "HEAD^1", "HEAD"], check=True,
                          capture_output=True, text=True, encoding="utf-8", timeout=_TIMEOUT).stdout.splitlines()


def _tree(ref="HEAD"):
    return subprocess.run(["git", "rev-parse", f"{ref}^{{tree}}"], check=True, capture_output=True,
                          text=True, encoding="utf-8", timeout=_TIMEOUT).stdout.strip()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _get(url, token, raw=False):
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=_TIMEOUT) as resp:
            body = resp.read(_MAX_ARTIFACT_BYTES + 1 if raw else None)
    except urllib.error.HTTPError as exc:
        # An artifact download answers with a redirect to signed storage, which must not get the token.
        if raw and exc.code in (301, 302, 303, 307) and exc.headers.get("Location"):
            with urllib.request.urlopen(exc.headers["Location"], timeout=_TIMEOUT) as resp:
                body = resp.read(_MAX_ARTIFACT_BYTES + 1)
        else:
            raise
    if raw:
        if len(body) > _MAX_ARTIFACT_BYTES:
            raise ValueError("artifact too large")
        return body
    return json.loads(body)


def _record(repo, run, token, get):
    """The tested.json a run uploaded, or None when it has none (cancelled before `changes` uploaded)."""
    arts = get(f"{_API}/repos/{repo}/actions/runs/{run['id']}/artifacts?name={ARTIFACT}", token)
    for art in arts.get("artifacts", []):
        if art.get("expired"):
            continue
        blob = get(art["archive_download_url"], token, raw=True)
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            return json.loads(z.read(_FILE))
    return None


def find_tested(repo, sha, tree, base_tree, token, get=_get):
    """The outputs of a green Tests run of the PR merged as `sha` that tested `tree` on top of
    `base_tree` (the base the merge landed on), or None.

    The newest run at the PR's head that recorded those trees decides: unless it is a green run from
    this repo (not a later flaky or failed run of the same code, nor a fork's), nothing is skipped.
    Which PR or base branch a run was for is not checked, and need not be: GitHub empties a run's
    `pull_requests` once its PR closes, and a run whose merge tree and base tree both match tested
    exactly this code with this workflow."""
    pulls = get(f"{_API}/repos/{repo}/commits/{sha}/pulls", token)
    merged = [p for p in pulls if p.get("merge_commit_sha") == sha and p.get("merged_at")
              and (p.get("base") or {}).get("ref") == BASE_BRANCH]
    for pr in merged:
        found = find_tested_at_head(repo, pr["head"]["sha"], tree, base_tree, token, get)
        if found is not _NOT_FOUND:
            return found
    return None


_NOT_FOUND = object()


def find_tested_at_head(repo, head_sha, tree, base_tree, token, get=_get, skip_run_id=None, strict=False):
    """The outputs of the newest PR run at `head_sha` that recorded `tree` on `base_tree` when that run
    is green and from this repo; None when it is not; _NOT_FOUND when no run recorded those trees."""
    runs = get(f"{_API}/repos/{repo}/actions/workflows/tests.yml/runs"
               f"?event=pull_request&head_sha={head_sha}&per_page=20", token)
    for run in sorted(runs.get("workflow_runs", []), key=lambda r: r.get("run_number", 0), reverse=True):
        if skip_run_id is not None and str(run.get("id")) == str(skip_run_id):
            continue
        record = _record(repo, run, token, get)
        if record is None and strict and run.get("status") == "completed" and run.get("conclusion") not in ("success", "cancelled", "skipped"):
            # Its record failed to upload, so it may be a failed run of this very tree.
            return None
        if record is None or record.get("tree") != tree or record.get("base_tree") != base_tree:
            continue
        # A fork's record is its own word, so it may stop a skip but never vouch for one.
        if ((run.get("head_repository") or {}).get("full_name") != repo
                or run.get("status") != "completed" or run.get("conclusion") != "success"):
            return None
        print(f"ci_tested_tree: reusing run {run.get('id')} {run.get('html_url', '')}", file=sys.stderr)
        return parse_outputs("\n".join(f"{k}={v}" for k, v in record["outputs"].items()))
    return _NOT_FOUND


def main(argv=None, stdin=None, stdout=None, env=None, tree=_tree, get=_get, merged_files=_merged_files):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", metavar="PATH")
    parser.add_argument("--after-merge", action="store_true")
    parser.add_argument("--on-approval", action="store_true")
    args = parser.parse_args(argv)
    env = os.environ if env is None else env
    stdout = stdout or sys.stdout
    text = (stdin or sys.stdin).read()
    if args.write:
        # Never fails the PR run: without the record the push after it simply runs everything.
        try:
            record = {"tree": tree(), "base_tree": tree("HEAD^1"), "outputs": {k: str(v).lower() for k, v in parse_outputs(text).items()}}
            with open(args.write, "w", encoding="utf-8") as f:
                json.dump(record, f)
        except Exception as exc:
            print(f"ci_tested_tree: not recorded: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0
    try:
        push = parse_outputs(text)
    except ValueError:
        stdout.write(text)
        return 0
    try:
        if any(ci_changes._forces_everything(f.strip()) for f in merged_files() if f.strip()):
            raise ValueError("the merge changes CI or dependency files")
        if args.on_approval:
            tested = find_tested_at_head(env["GITHUB_REPOSITORY"], env["PR_HEAD_SHA"], tree(), tree("HEAD^1"),
                                         env["GITHUB_TOKEN"], get, skip_run_id=env["GITHUB_RUN_ID"], strict=True)
            tested = None if tested is _NOT_FOUND else tested
        else:
            tested = find_tested(env["GITHUB_REPOSITORY"], env["GITHUB_SHA"], tree(), tree("HEAD^1"),
                                 env["GITHUB_TOKEN"], get)
    except Exception as exc:
        print(f"ci_tested_tree: {type(exc).__name__}: {exc}; running everything this run needs", file=sys.stderr)
        tested = None
    if tested is None:
        print("ci_tested_tree: no green PR run of this tree; running everything this run needs", file=sys.stderr)
        print_outputs(push, stdout)
    else:
        print("ci_tested_tree: a green PR run tested this tree; running only what it deferred", file=sys.stderr)
        print_outputs(after_tested(push, tested), stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
