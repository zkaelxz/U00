"""Fails when a Playwright test is skipped that frontend/e2e/skip-allowlist.json does not list.

    python tools/check_e2e_skips.py frontend/test-results/results.json

Several specs skip themselves when a prerequisite is missing (the review specs without OpenCV), and
Playwright counts a skip as a pass, so dropping that prerequisite from CI would remove the coverage
without a red check. The allowlist holds the skips CI is expected to have (the screenshot specs
that only run with a directory set); anything else skipped is a failure. Each shard sees only its own
slice, so the check is "skipped is a subset of the allowlist", not equality.

The same pass records tests that failed and then passed on CI's one retry (status "flaky"): they go
to $GITHUB_STEP_SUMMARY and to flaky.json beside results.json. A retry-pass never fails the job; it
is recorded because nothing else keeps it once the job log expires.
"""
import json
import os
import sys

ALLOWLIST = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "frontend", "e2e", "skip-allowlist.json")


def skipped_titles(report: dict) -> set[str]:
    found: set[str] = set()

    def walk(suite: dict) -> None:
        for spec in suite.get("specs", []):
            if any(t.get("status") == "skipped" for t in spec.get("tests", [])):
                found.add(f"{spec.get('file', suite.get('file', ''))} :: {spec['title']}")
        for child in suite.get("suites", []):
            walk(child)

    for top in report.get("suites", []):
        walk(top)
    return found


def flaky_tests(report: dict, run_attempt: str = "") -> list[dict]:
    found: list[dict] = []

    def walk(suite: dict) -> None:
        for spec in suite.get("specs", []):
            for t in spec.get("tests", []):
                if t.get("status") == "flaky":
                    found.append({"project": t.get("projectName", ""),
                                  "location": f"{spec.get('file', suite.get('file', ''))}:{spec.get('line', 0)}",
                                  "title": spec["title"], "run_attempt": run_attempt})
        for child in suite.get("suites", []):
            walk(child)

    for top in report.get("suites", []):
        walk(top)
    return sorted(found, key=lambda f: (f["location"], f["project"]))


def record_flaky(flaky: list[dict], json_path: str, summary_path: str = "") -> None:
    if not flaky:
        return
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(flaky, f, indent=1)
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write("### E2E tests that passed only on retry\n\n")
            for t in flaky:
                f.write(f"- `[{t['project']}] {t['location']}` {t['title']}\n")


def unexpected_skips(report: dict, allowed: list[str]) -> list[str]:
    return sorted(skipped_titles(report) - set(allowed))


def main(argv: list[str]) -> int:
    with open(argv[1], encoding="utf-8") as f:
        report = json.load(f)
    with open(ALLOWLIST, encoding="utf-8") as f:
        allowed = json.load(f)
    record_flaky(flaky_tests(report, os.environ.get("GITHUB_RUN_ATTEMPT", "")),
                 os.path.join(os.path.dirname(os.path.abspath(argv[1])), "flaky.json"),
                 os.environ.get("GITHUB_STEP_SUMMARY", ""))
    extra = unexpected_skips(report, allowed)
    for title in extra:
        print(f"unexpected skipped e2e test: {title}")
    if extra:
        print("Fix the prerequisite that made it skip, or (if the skip is intended) add it to "
              "frontend/e2e/skip-allowlist.json.")
    return 1 if extra else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
