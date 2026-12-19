"""Triage a red Tests run: failed tests, how often each failed before, and the command to reproduce it.

    python tools/ci_failures.py              # latest Tests run at the current HEAD
    python tools/ci_failures.py 4099         # a PR number (below 10 million) or a run id
    python tools/ci_failures.py 29876543210 --history 50

Reads this repo's own Actions data through `gh api` (REST only: GraphQL, `gh run` and `gh pr checks`
are refused in cloud sessions), paged with per_page=100&page=N. A finished run is cached once under
~/.cache/baihe-ci/ (test ids only, never log text), so a repeat run costs no requests, and a run
that hits the rate limit stops with a message and resumes from the cache. Output stays under 2 KB.
A failure id is the pytest node id or "[project] file:line" of a Playwright test (the line, not the
title, because flaky.json from check_e2e_skips.py carries only the spec title). Stdlib only.
"""
import argparse
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

BASE_BRANCH = "baihe-subtitler"
WORKFLOW = "tests.yml"
HISTORY = 50
MAX_BYTES = 2000
MAX_LISTED = 6
CACHE_DIR = Path(os.environ.get("BAIHE_CI_CACHE", Path.home() / ".cache" / "baihe-ci"))
# Run ids are above 10**9; every PR number is far below.
_PR_LIMIT = 10_000_000
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")
_PYTEST = re.compile(r"^(?:FAILED|ERROR) (\S+?)(?: - .*)?$")
_PW_TEST = re.compile(r"^\s*\[([\w-]+)\] › ([\w./-]+\.ts):(\d+)(?::\d+)? › (.+?)(?: ─+)?$")
_PW_FAILED_HEADER = re.compile(r"^\s*\d+ failed\s*$")
_SHA = re.compile(r"^[0-9a-f]{40}$")


class RateLimited(Exception):
    pass


class GhError(Exception):
    pass


def gh(path, params=None, raw=False):
    cmd = ["gh", "api", "-X", "GET", path]
    for k, v in (params or {}).items():
        cmd += ["-f", f"{k}={v}"]
    proc = subprocess.run(cmd, capture_output=True, timeout=120)
    if proc.returncode:
        err = proc.stderr.decode("utf-8", "replace")
        if "rate limit" in err.lower():
            raise RateLimited(err.strip().splitlines()[0][:120])
        raise GhError(f"{path}: {err.strip().splitlines()[0][:120] if err.strip() else 'failed'}")
    return proc.stdout if raw else json.loads(proc.stdout or b"null")


def repo_slug():
    url = subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True, text=True, encoding="utf-8", timeout=10).stdout.strip()
    m = re.search(r"([^/:]+)/([^/]+?)(?:\.git)?/?$", url)
    return f"{m.group(1)}/{m.group(2)}" if m else ""


def clean_log(text):
    return [_STAMP.sub("", _ANSI.sub("", line)).rstrip() for line in text.splitlines()]


def playwright_id(project, file, line):
    return f"[{project}] {file}:{line}"


def parse_log(text):
    """(ids, titles) of the failed tests a job log names: pytest FAILED/ERROR lines and the Playwright
    summary block under "N failed". Flaky tests are not here: they pass, and flaky.json records them."""
    ids, titles = [], {}
    in_failed = False
    for line in clean_log(text):
        m = _PYTEST.match(line)
        if m:
            ids.append(m.group(1))
            continue
        if _PW_FAILED_HEADER.match(line):
            in_failed = True
            continue
        m = _PW_TEST.match(line)
        if in_failed and m:
            tid = playwright_id(m.group(1), m.group(2), m.group(3))
            if tid not in titles:
                ids.append(tid)
                titles[tid] = m.group(4)
        elif in_failed and line.strip():
            in_failed = False
    return list(dict.fromkeys(ids)), titles


def repro(test_id, job_name):
    if test_id.startswith("["):
        project, rest = test_id[1:].split("] ", 1)
        return f"npx playwright test {rest} --project={project}"
    m = re.search(r"\((\d+)\)", job_name)
    group = f" --splits 4 --group {m.group(1)}" if m else ""
    return f"python -m pytest {test_id}{group} -p no:xdist"


def _cache_file(run_id):
    return CACHE_DIR / f"{run_id}.json"


def _read_cache(run_id):
    try:
        return json.loads(_cache_file(run_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_cache(run_id, record):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _cache_file(run_id).write_text(json.dumps(record), encoding="utf-8")


def list_pages(path, key, params=None, limit=100):
    """Items under `key` from per_page=100&page=N pages (not --paginate, which can stop early)."""
    items, page = [], 1
    while len(items) < limit:
        data = gh(path, {**(params or {}), "per_page": 100, "page": page})
        batch = data.get(key, []) if isinstance(data, dict) else []
        items += batch
        if len(batch) < 100:
            break
        page += 1
    return items[:limit]


def flaky_ids(repo, run_id):
    ids = []
    for art in list_pages(f"repos/{repo}/actions/runs/{run_id}/artifacts", "artifacts", limit=200):
        if not art["name"].startswith("flaky-e2e-") or art.get("expired"):
            continue
        blob = gh(f"repos/{repo}/actions/artifacts/{art['id']}/zip", raw=True)
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            for name in z.namelist():
                for t in json.loads(z.read(name)):
                    file, _, line = t["location"].rpartition(":")
                    ids.append(playwright_id(t["project"], file, line))
    return ids


def run_record(repo, run):
    """What one finished run holds: failed test ids (with the job that ran each) and retry-passes."""
    cached = _read_cache(run["id"])
    if cached:
        return cached
    failed = {}
    titles = {}
    if run["conclusion"] == "failure":
        jobs = list_pages(f"repos/{repo}/actions/runs/{run['id']}/jobs", "jobs")
        for job in jobs:
            if job["conclusion"] != "failure":
                continue
            ids, job_titles = parse_log(gh(f"repos/{repo}/actions/jobs/{job['id']}/logs", raw=True).decode("utf-8", "replace"))
            titles.update(job_titles)
            for tid in ids:
                failed.setdefault(tid, job["name"])
            if not ids:
                failed.setdefault(f"job: {job['name']}", job["name"])
    rec = {"id": run["id"], "branch": run["head_branch"], "event": run["event"], "conclusion": run["conclusion"],
           "sha": run["head_sha"], "at": run["created_at"][:10], "failed": failed, "titles": titles,
           "flaky": flaky_ids(repo, run["id"])}
    _write_cache(run["id"], rec)
    return rec


def count_history(records, test_id):
    """How often `test_id` failed or passed only on retry in `records`, split into the base branch and others."""
    out = {"base": [], "other": []}
    for r in records:
        if test_id in r["failed"] or test_id in r["flaky"]:
            out["base" if r["branch"] == BASE_BRANCH and r["event"] == "push" else "other"].append(r["at"])
    return out


def fmt_counts(c):
    def part(label, dates):
        return f"{label} {len(dates)}x ({min(dates)}..{max(dates)})" if dates else f"{label} 0x"
    return f"{part(BASE_BRANCH, c['base'])}, {part('other', c['other'])}"


def merges_since_green(repo, run, history):
    """The PRs merged into the base since the last green push before `run`, as one line."""
    if run["conclusion"] != "failure" or run["head_branch"] != BASE_BRANCH or run["event"] != "push":
        return ""
    green = next((r for r in history if r["id"] < run["id"] and r["event"] == "push"
                  and r["branch"] == BASE_BRANCH and r["conclusion"] == "success"), None)
    if not green:
        return "no green push in the history window"
    cmp = gh(f"repos/{repo}/compare/{green['sha']}...{run['head_sha']}")
    prs = [m.group(1) for c in cmp.get("commits", []) if (m := re.search(r"\(#(\d+)\)", c["commit"]["message"].splitlines()[0]))]
    return f"merged since green push {green['sha'][:7]}: " + (" ".join(f"#{p}" for p in prs) or "none")


def resolve_run(repo, target):
    if target and target.isdigit() and int(target) >= _PR_LIMIT:
        return gh(f"repos/{repo}/actions/runs/{target}")
    if target:
        sha = gh(f"repos/{repo}/pulls/{target.lstrip('#')}")["head"]["sha"]
    else:
        sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, encoding="utf-8", timeout=10).stdout.strip()
    if not _SHA.match(sha):
        raise GhError("no commit to look up")
    runs = [r for r in gh(f"repos/{repo}/actions/workflows/{WORKFLOW}/runs", {"head_sha": sha, "per_page": 100}).get("workflow_runs", [])]
    if not runs:
        raise GhError(f"no Tests run at {sha[:7]} (is the branch pushed?)")
    return max(runs, key=lambda r: r["id"])


def report(repo, run, history_n):
    lines = [f"run {run['id']} {run['event']} {run['head_branch']} @{run['head_sha'][:7]}: {run['status']}/{run['conclusion']}"]
    if run["status"] != "completed":
        return "\n".join(lines + ["still running; try again when it finishes"])
    hist_runs = [r for r in list_pages(f"repos/{repo}/actions/workflows/{WORKFLOW}/runs", "workflow_runs",
                                        {"status": "completed"}, limit=history_n)]
    records = [run_record(repo, r) for r in hist_runs if r["conclusion"] in ("success", "failure") and r["id"] != run["id"]]
    this = run_record(repo, run)
    records_with_this = [this] + records
    merged = merges_since_green(repo, run, records_with_this)
    if merged:
        lines.append(merged)
    if not this["failed"]:
        lines.append("no failed test or job found" + (" (green run)" if run["conclusion"] == "success" else ""))
    for tid, job in list(this["failed"].items())[:MAX_LISTED]:
        title = this["titles"].get(tid, "")[:40]
        lines.append(f"FAIL {tid}" + (f" {title}" if title else "") + f" [{job}] " + fmt_counts(count_history(records, tid)))
    if len(this["failed"]) > MAX_LISTED:
        lines.append(f"... and {len(this['failed']) - MAX_LISTED} more failed")
    for tid in sorted(set(this["flaky"]) - set(this["failed"]))[:MAX_LISTED]:
        lines.append(f"FLAKY {tid} " + fmt_counts(count_history(records, tid)))
    repros = [repro(t, j) for t, j in this["failed"].items() if not t.startswith("job: ")][:3]
    if repros:
        lines.append("repro (first 3):")
        lines += [f"  {r}" for r in repros]
    return clip("\n".join(lines))


def clip(text, limit=MAX_BYTES):
    if len(text.encode("utf-8")) <= limit:
        return text
    out, size = [], 0
    for line in text.splitlines():
        size += len(line.encode("utf-8")) + 1
        if size > limit - 40:
            break
        out.append(line)
    return "\n".join(out) + f"\n... cut at {limit} bytes ({len(text.splitlines()) - len(out)} lines)"


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("target", nargs="?", help="run id or PR number; default: latest run at HEAD")
    ap.add_argument("--history", type=int, default=HISTORY, help="completed runs to count over (default 50)")
    args = ap.parse_args(argv[1:])
    repo = os.environ.get("GITHUB_REPOSITORY") or repo_slug()
    try:
        print(report(repo, resolve_run(repo, args.target), args.history))
    except RateLimited as exc:
        print(f"GitHub rate limit hit ({exc}). Runs read so far are cached in {CACHE_DIR}; run again after the reset.")
        return 2
    except (GhError, subprocess.SubprocessError, OSError) as exc:
        print(f"ci_failures: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
