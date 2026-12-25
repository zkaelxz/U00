# Testing, verification and CI

Owner of the project's testing and CI guidance. Shared principles and precedence: `docs/engineering-standards.md`.
Role files (`.claude/agents/*.md`) link here instead of restating it.

## Risk-based verification tiers

1. **While iterating:** run the test file or selection for what you touched (`python run_tests.py <path>` or `-k`; `run_tests.py` forwards arguments to pytest).
2. **When a change crosses a shared module** (database layer, `background_jobs`, `engine_backends`, API schemas, `services/`): also run the relevant subsystem tests.
3. **Before pushing:** the area's tests plus the guard set ("Guard set and lean output" below; `python tools/check_change.py` prints both for your diff); for the frontend also `npx tsc -b` (`tsc --noEmit` checks nothing here: the root tsconfig only has project references), `npm run lint` (it also type-checks `e2e/`) and `npx vitest run` from `frontend/`, and the one Playwright spec for a changed UI flow. CI then runs the jobs the change needs (see "Which jobs a change runs"; the full suite is `python run_tests.py -q -n auto`) on the PR; don't repeat the full suite locally. Run it locally only when CI is not the gate (below) or a reviewer asks for it: `python -m pytest -q -n auto -p no:cacheprovider -o addopts=""`, and for the frontend `npm run lint`, `npm test`, `npm run build` and `npm run e2e` from `frontend/`.
   `npm run e2e` runs three Playwright projects: `desktop` (every spec except files matching `mobile.spec.ts` and the tests tagged `@catalogue`), `catalogue` (only the `@catalogue` tests in `e2e/discover.spec.ts`, against a second build with the Discover Catalogue tab switched on: that flag is compiled into the bundle, so the default build cannot show the tab; `E2E_CATALOGUE_PORT` moves its server off 4175) and `phone` (390x844, touch, every `e2e/*mobile.spec.ts` match, such as `mobile.spec.ts`, `settings.mobile.spec.ts` and `review-results-mobile.spec.ts`: no sideways scroll and 44px nav links, stage tabs and primary buttons on Library, each workspace stage, Settings and Diagnostics). `--project=phone` runs just the phone checks. In CI the e2e job also writes `test-results/results.json` and `tools/check_e2e_skips.py` fails the shard on any skipped test not listed in `e2e/skip-allowlist.json` (Playwright counts a skip as a pass, so a dropped OpenCV install would otherwise go unnoticed); add an entry only for a skip that is meant to stay. With a preinstalled Chromium set `PLAYWRIGHT_CHROMIUM_PATH` (e.g. `/opt/pw-browsers/chromium`); `E2E_API_PORT`/`E2E_WEB_PORT` move the servers off the default 8611/4174. `E2E_WORKERS=N` (needs `E2E_PREBUILT=1`) runs N workers, each with its own API, library (`frontend/test-results/e2e-library-<n>`) and web servers on ports 10 apart; `e2e/support/test.ts` (the `@playwright/test` path alias in `e2e/tsconfig.json`) points each worker's pages at its own servers, and a spec that seeds the library by script takes the folder from `e2eLibraryDir` in `e2e/e2eLibrary.ts`. The CI e2e jobs run 3 workers and retry a failed test once (a pass on the retry is listed as flaky in the job log; two failures fail the shard). With `E2E_PREBUILT=1` the web servers only run `vite preview` on an existing `dist` and `dist-catalogue` (CI builds both in a step of its own, so a slow build can't run out a server's start-up timeout). `E2E_WORKERS=N` (default 1; CI uses 3) runs N workers, each with its own API, library and web servers on ports 10 apart; above 1 it needs `E2E_PREBUILT=1` and a built `dist` and `dist-catalogue`.
   `npm run docs:shots` (`playwright.docs.config.ts`, `e2e/docs/shots.docs.ts`; not part of CI) takes the user guide's pictures from the seeded library into `docs/images/` and refuses a page that shows an IP address or a drive or home path; run `python tools/compress_png.py` afterwards so each file stays under 150 KB.
   `python tools/scanlate_regress.py SAMPLES_DIR [--out DIR] [--detector-judge]` typesets stored comic pages with and without their text and checks each balloon (fill outside the outline, off-centre or tiny text, source lettering left behind); `--detector-judge` also counts lettering the reader's own detector still finds after the erase. The samples are private art: keep them out of the repository. `--save-baseline FILE` keeps each balloon's problems (no text); `--baseline FILE` lists every balloon with a new problem, or more lettering left for the detector, and exits 1 if there is one. Keep that baseline beside the samples, never in the repository.
   `python tools/scanlate_bench.py` runs the same pipeline (detection, reading order, OCR, cleanup, typesetting) on seeded synthetic pages with known answers: plain pages, plus one kind per past comic bug class (`KINDS`: dark and grey balloons, haloed lettering, faint coloured lettering, tilted text, bursts breaking the panel border, narration boxes). It draws them with its own font subset (`tools/scanlate_bench_font/`, OFL), so the numbers are the same on every machine. `--baseline FILE` compares every page, balloon and measure with a saved run and exits 1 when one got worse than its margin; `--set NAME=VALUE` tries a tuning value against it before the change is made. CI's `optional-tests` job compares a small CPU run (`--pages 2 --kind-pages 1 --skip-ocr --detect cv`) with the committed `tools/scanlate_bench_baseline.json`. A PR that changes detection, cleanup or typesetting (`scanlate/`, the comic and Scanlate services) quotes that compare's summary line, plus the `scanlate_regress` compare on the owner's samples when the PR came from a real page. A change that moves the numbers on purpose saves the baseline again in the same PR (same flags, `--save-baseline tools/scanlate_bench_baseline.json`), and the PR says which numbers moved and why. A new page kind is appended to `KINDS` so existing pages keep their numbers.
4. Do not re-run an identical check on an unchanged tree without a reason. Never weaken, skip or narrow a required check to save time or CI minutes.
5. A failure is not "environmental" or "flaky" until the mechanism is confirmed (a real background thread left running by an earlier test was the cause of the "database is locked" errors fixed in PR #259).
6. Tests must not leave real job threads or subprocesses running: wait for them or mock them.

## Current merge gate

CI is the merge gate while the repo is public. Only if the repo becomes private or Actions minutes run out does the gate become the full local suite
(`python -m pytest -q -n auto -p no:cacheprovider -o addopts=""`) plus the frontend commands (tier 3 above). Never skip or weaken a test.

## Merge flow

A squash merge, never a force-push. GitHub's merge queue is not offered to a repo owned by a personal account, so GitHub's
auto-merge stands in for it: when a PR is finished and its independent review passes, the owning thread turns auto-merge (squash) on, and GitHub merges the PR by itself once the required checks, `test` and `browser-tests`, are green. Turning auto-merge on is also what starts
the browser tests ("Browser tests wait for the merge order" below), so a PR's last run before it merges is always a full one.
The owner can also turn it on themselves with the PR's "Enable auto-merge" button.

A red run: `python tools/ci_failures.py [run-id|PR#]` lists the failed tests, how often each failed before on the base and on other branches (and passed only on retry, once `flaky.json` artifacts exist), and the repro commands.

No PR waits for a word from the owner (owner, 2026-11-27). A **risky PR** also needs an independent security review
(`security-reviewer`) that passes before auto-merge, and is held only if it finds problems: a database schema or data change
(as under "Always the overlap lane" below), sign-in or auth (`api/auth.py`, the auth, OIDC and session services, remote
access), and ownership checks. When in doubt, treat a PR as risky. Release tags and Promote stay the owner's.

1. **Finished.** The thread that opened a PR owns it until it is merged or closed. When the work is done, that thread merges the
   base in once, has the change reviewed (`docs/engineering-standards.md`, section 3) and marks the PR ready. That starts the
   full run ("Draft PRs" below). Marking a PR ready is not a merge order. Start the run and turn auto-merge on
   straight away once the review has passed; there is no wait for other PR runs (owner, 2026-11-28).
2. **The order.** Once the independent review passes (and, for a risky PR, the security review), the owning thread checks the lane
   (step 3), merges the base in first if the lane is overlap, and turns auto-merge on; GitHub merges it when the checks are
   green. No typed "Merge NNNN" or other word from the owner is needed, and none is a merge order.
   After a push, wait until its Tests run has started before turning auto-merge on: the two share a concurrency group,
   so a push's run that arrives second cancels the one with the browser tests (turning auto-merge off and on restarts them).
3. **The lane**, decided when the merge is about to happen:
   - **Clear lane.** The PR shares no changed file with anything merged into `baihe-subtitler` since the PR last merged the
     base (the user guide files don't count, below), and changes none of the files under "Always the overlap lane" below.
     Turn auto-merge on as it stands: don't merge the base in again, and don't wait for the base's push run.
   - **Overlap lane.** Anything else. Merge the base in, then turn auto-merge on; GitHub waits for the new run.
   GitHub does not check the lane itself: a base change that lands while the PR's last run is going does not stop the merge.
   The push run after the merge ("After a merge" below) and the nightly run test the result whole.
4. **After the merge** the owner reads the push run that covers the merge commit ("After a merge" below: its own, or a
   later one when another merge landed while it waited) and reports its result with the merge.
5. **A red push run or nightly run stops merging** until the base is green again. The owner of the PR merged last looks first;
   a red run that covers several merges is narrowed down as "After a merge" says.

Always the overlap lane (owner, 2026-11-14): a database schema change, which is any diff that adds or edits a `CREATE TABLE` or
`ALTER TABLE` statement or a migration list (today in `db/migrations.py`, `db/schema.py`, `db/schema_system.py`,
`db/__init__.py` and `sources/store.py`); the API models (`api/schemas/`, the `api/*_schemas.py` modules,
`frontend/src/api/generated/`); the CI and dependency files that make `tools/ci_changes.py` run every job
(`EVERYTHING_PREFIXES`, `EVERYTHING_FILES`, `EVERYTHING_PATTERNS`); and any other dependency manifest or lock file
(`installer/wheels.lock.txt`, `installer/caddy/go.mod` and `go.sum`, the Gradle files under `android/`,
`frontend/openapi-gen/package*.json`).

The user guide files (`docs/user-guide*.md`) don't count as shared (owner, 2026-11-15). Almost every change a person can see edits
one of them, so counting them sent nearly every PR to the overlap lane, and a new run says nothing about a file no test reads:
only `tests/test_installer_runtime.py` reads two of them, for the port number, and it runs on the base after every merge. Two
PRs that change the same lines of a guide still conflict. GitHub refuses that merge, and the owner merges the base in as for
any conflict.

To check the lane, run this on the PR's branch:

    python tools/pr_lane.py

It fetches `baihe-subtitler` first, so a stale clone cannot clear a PR. Its first line is `clear` or `overlap`; under it come the
head commit it read, to hold against the commit of the green run, and the reason: which changed files are under "Always the
overlap lane", and which files the PR shares with what the base has merged since. The merge report quotes its output. Exit
status 0 is clear, 1 is overlap and 2 is "could not decide" (for example, a shallow clone that does not reach the last base
commit the branch merged: deepen it, as the message says); the first line then still reads `overlap`, because a failure never
clears a PR. It does not read the run: the owner still checks for a full green run at the exact head (after a reuse on approval, that run plus the earlier green run of the same tree it names in its `changes` log). It reads a database schema
change as any edit to `db/__init__.py`, `db/migrations.py`, `db/schema.py`, `db/schema_system.py` or `sources/store.py`, or to
any other Python file outside `tests/` that holds a `CREATE`, `ALTER` or `DROP` of a table, index, view or trigger, whichever
line changed (a column added inside a multi-line statement changes no line that names it); and a dependency file by its name
wherever it sits (`package.json`, `package-lock.json`, `go.mod`, `go.sum`, `*.lock`, `*.lock.txt`, `requirements*.txt`,
`constraints*.txt`, and the Gradle files under `android/`). Where it cannot tell, it errs towards the overlap lane.

By hand, from the PR's branch (bash), the same check is:

    git fetch origin baihe-subtitler
    base=$(git merge-base origin/baihe-subtitler HEAD)
    git diff --name-only --no-renames "$base" HEAD
    comm -12 <(git diff --name-only --no-renames "$base" HEAD | sort) \
             <(git diff --name-only --no-renames "$base" origin/baihe-subtitler | sort)

The first `git diff` lists the PR's files, to hold against "Always the overlap lane". `comm` prints the files the PR shares with
what the base has merged since, less the user guide files; no output means none. `$base` is the last base commit the branch
merged, which is never newer than the base its green run tested, so a mistake here can only send a PR to the overlap lane. A
shallow clone must reach that commit: deepen it until `git merge-base` prints one.

Two PRs that share no file can still break each other, and the clear lane finds that out after the merge, not before it. When
the base has moved since the PR's run, a clear-lane merge lands a tree no PR run tested, so it is tested whole only after the
merge ("After a merge" below), and the nightly run is the second net. The clear lane is routine (owner, 2026-12-20; it was on trial
from 2026-11-14): a thread that merges by it quotes the output of `python tools/pr_lane.py` in its merge report and gives the result
of the push run that covers the merge.

## CI layout

`.github/workflows/tests.yml` runs these jobs on every PR, and on `merge_group` (the merge queue's temporary branch, which
`changes` treats like a push to the base: everything runs): `changes` (decides which of the others are needed), `guards`
(the five quick guard files, about a minute, so a broken rule is red first), `test-shard` (the mocked suite with xdist, minus
the five guard files that `guards` already runs, in four parallel shards; tests that failed on the shard's previous run go first
through `--ff` and a restored `.pytest_cache`), `optional-tests` (installs jieba, pypinyin, opencc, ebooklib, genanki, soundfile, pypdf, headless OpenCV, PyYAML and pydub (with audioop-lts, since Python 3.13 has no audioop), which the shards leave out, and runs only the files that skip without them; torch, paddleocr and Tesseract tests still skip, and `tests/test_diarize.py` needs torch so it is not in the list; `tools/check_pytest_skips.py` then fails the job on any skip whose file and reason are not in its `ALLOWED` list, so a library the job stops installing can't turn its tests into green skips), `test` (the one required check: it passes when every shard passed or the
matrix was skipped, and fails if any shard failed or `changes` did; it exists so branch protection keeps its `test` name),
`frontend` (build, vitest, lint), `e2e` (Playwright in seven jobs: six for the desktop and Catalogue projects, one for the phone project, which `E2E_PROJECT_GROUP` in `frontend/playwright.config.ts` picks; Playwright shards by test count and a phone test takes longer; CI records a trace only on the retry of a failed test), `smoke` (see "Real-app smoke test" below; `test` fails if it failed), `windows-scripts` (see "Windows script checks" below; `test`
also fails if it failed, and passes when it was skipped) and `caddy` (see "Caddy check" below; the same rule). `windows-bootstrap.yml` (its own workflow with one job,
`bootstrap`, path-filtered to `start.bat`, `requirements-core.txt`, `constraints.txt`, `check_setup.py`, `api/**`, `frontend/**` and itself; on a PR it waits, as the browser tests do, until auto-merge is on or the `full-ci` label is added)
and `windows-installer.yml` (job `installer`, plus `release` for a tag, which publishes a pre-release) cover the installer; `promote-release.yml` (run by hand, behind the `release-main` environment) makes a tested pre-release the full release. `installer-e2e.yml` installs, updates and uninstalls the installer end to end on a clean Windows runner; `main-red-alert.yml` opens an issue when a push or nightly Tests run on the base is red and closes it when one passes; `release-notes.yml` (run by hand) replaces a published release's text from `release/v<version>-notes.md`. `dependency-canary.yml` and
`dependency-audit.yml` are weekly scheduled runs, never a PR gate (see "Testing a dependency upgrade" below). The five guard files are left out only of the workflow's `test-shard` command lines;
`python run_tests.py` and the local commands above still run everything.

Each shard prints its slowest 25 tests and its wall time in the job summary (information only, never a gate). A frontend/docs-only
change runs a single shard of the few frontend-reading tests instead of four.

### Test durations (shard balance)

`tools/ci_shard.py` assigns whole test files to shards from `.test_durations`, so shards finish together. It reads the files from
disk, so a new one always runs; without a recorded time it is costed at the average, which only makes the split a little less even.
Whole files, not tests, because each xdist worker collects everything its shard is given: when the split was by test, every worker
collected the whole suite first, about a minute a shard.
Refresh the file when the shard wall times in the job summaries drift apart by more than a couple of minutes, or after a large
batch of new tests:

    gh api repos/zkaelxz/U00/actions/runs/<run-id>/artifacts   # a green full run from the last 7 days: durations-1 to durations-4
    python tools/ci_shard.py --merge <folder with the four unzipped artifacts>

`pytest-split` (pinned in `requirements-ci.txt`) records the times; it no longer splits. Commit the regenerated `.test_durations` in its own small PR. Do not edit it by hand.

### Caches

`actions/setup-python` caches pip (keyed on `requirements-core.txt` and `constraints.txt`), `actions/setup-node` caches npm (keyed on
`frontend/package-lock.json`), and the `e2e` job caches the Playwright browser (keyed on the Playwright version, which the lockfile
fixes). A cache miss only costs the download. `.github/actions/install-ffmpeg` caches ffmpeg's packages per runner image, because the Ubuntu mirror sometimes takes minutes to serve them.

### Browser tests wait for the merge order

The seven `e2e` jobs are the largest share of a run's runner time, and a ready PR is often pushed several times before it is
ordered to merge. On a pull request without auto-merge on, `changes` holds them back (`e2e_deferred=true`), and the
`browser-gate` job sets the required commit status `browser-tests` to pending ("Waiting for the merge order"), so the PR
cannot merge without them but nothing turns red and no failure email goes out. Turning auto-merge on (the
`auto_merge_enabled` trigger) starts a new run that includes them, and so does every push while auto-merge stays on; the
status turns green when they pass, or at once when the change needs none. That run skips what the newest earlier run of the same PR head already passed, by the same tree match as "After a merge" below (`tools/ci_tested_tree.py --on-approval`): only a green run from this repo that tested the identical merge tree on the identical base counts, never the run itself, and anything else (no such run, a newer run that failed or is still running, an API error, a PR that changes an "everything" file, the `full-ci` label) runs everything the PR needs. Its record lists what the tree needed, so the push after the merge can still shorten its run. The `full-ci` label runs them at once. Pushes to the
base, the merge queue and the nightly run never hold them back. A pending `browser-tests` is expected on a PR that has no merge
order yet. The status is set by the workflow's token. A Dependabot PR's own runs have a read-only one and set none, but the run
that a person starts by turning auto-merge on can set it. A fork's PR never can: run its tests on a branch of this repo instead. Re-running an older run that held
the tests back sets the status back to pending; push or add `full-ci` to start a fresh one. Turn auto-merge on with a person's
or an app's token, never a workflow's `GITHUB_TOKEN`: GitHub starts no run for an event that token causes.

### Draft PRs

A draft PR runs no jobs, `test` included. Marking it ready for review (the `ready_for_review` trigger) starts the full run. Open a
PR as a draft, merge the base once when the work is done, then mark it ready. A push to a ready PR runs as before. Marking it
ready is the owner's step once the work is finished; it is not a merge order ("Merge flow" above).

### After a merge

A squash merge of a PR whose last green run tested the same tree adds nothing that run did not test, so the push to
`baihe-subtitler` runs only the groups that run did not judge: a group it ran, or skipped because the diff does not reach it, is switched off, and only a browser run it deferred still runs (`tools/ci_tested_tree.py`, tested by `tests/test_ci_tested_tree.py`).
Each PR run's `changes` job records the tree it tests (the PR merged into the base), the base tree under it and its outputs as
the `tested-tree` artifact (kept 14 days). The push run asks the API for the PR merged into `baihe-subtitler` as that commit, its
Tests runs at the PR's head, and their records. The newest run whose recorded tree is the pushed tree and whose recorded base
tree is the pushed commit's parent's decides: if it is a green run from this repo (not a fork), a group it ran or judged unneeded is switched off;
if it failed, is still running or came from a fork, nothing is. Which PR a run names does not matter (GitHub empties that list
once the PR closes): matching trees mean the same code and the same workflow, so a run of the same head into another branch
can only count if that branch held exactly the base the merge landed on. The lookup
has 90 seconds; a timeout runs everything. `guards` and `test` always run, and `test-shard` runs at least the tests that read frontend files. The full suite counts as run
only when the PR ran it whole (not the sources subset). Anything else runs everything: no PR, a different tree (the base moved
after the PR's last run), an expired or unreadable record, any API error, or a merge that changes an "everything" file (CI,
`tools/ci_changes.py`, `tools/ci_tested_tree.py`, dependency files), since that PR's run used its own copy of the workflow. A
nightly `schedule` run (03:23 UTC) runs everything on the newest commit, as the net for a skip that missed something. A dev copy
still moves only to a commit whose push run passed (`lib/github_checks.py`); a shortened push run passes because the PR run of the
same tree did.

Merges that land back to back share a push run (owner, 2026-11-15: a full run for every merge had left the base's results 67 to
123 minutes behind a burst of merges). Pushes to `baihe-subtitler` are one concurrency group that never cancels a run in
progress, so one push run is going and at most one waits behind it. A merge that lands while a run already waits takes that
run's place, and GitHub cancels the run it replaced before any of its jobs start. The run that waits therefore tests the
newest tree, which holds every merge before it, and it is shortened only by a green PR run of that same tree on that same
base, so the merges it stands in for lose no job. The push run that **covers** a merge is the first one, at its commit or a
later one, that ran to the end, green or red: a cancelled push run at a merge commit means a later run covers it, not that
something failed. `windows-bootstrap.yml` shares its pushes the same way, so a burst of merges costs it one run going and one
waiting instead of one per merge (it only validates the launcher, and the `test` check does not depend on it).

The newest commit is the exception, because nothing later can cover it. GitHub does not promise the order in which runs reach
the group, so when two merges land seconds apart the newer one's run can be the one that is cancelled. A cancelled push run
at the newest commit of the base is re-run by the owner of that merge.

What sharing costs:

- A red run names every merge it covers, not one: its own commit and the ones just before it whose runs were cancelled. Read
  the failure against what each of them changed. If that does not settle it, run the failed test at those commits
  (`git bisect` between the last green commit and the red one); only a job that cannot run off CI needs the cancelled runs
  re-run.
- A dev copy and a release tag still need a push run that passed at the exact commit, so a commit whose run was cancelled is
  passed over by the dev copy and refused for a tag (`docs/runbook.md`, section 1, step 5).
- Re-run an older commit's push run (a cancelled one, or the failed jobs of a red one) only when no push run is waiting.
  GitHub's docs do not say that a re-run stays out of the group, and inside it a re-run would take the waiting run's place,
  which leaves the newest merge with no run. Re-running the newest commit's own run is always safe.

### Which jobs a change runs

`tools/ci_changes.py` (tested by `tests/test_ci_changes.py`) classifies the changed files of a PR. A job that is skipped
counts as passed for branch protection. `guards` runs on every PR.

The table has two columns; a third output, `run_windows_scripts` (the `windows-scripts` job), is true for every row that says
"everything" (a non-PR event, the `full-ci` label, a change under `.github/` or to the dependency files, an empty file list, a
classifier error), and otherwise only when a changed file is under `installer/`, is a `*.bat` or `*.ps1` file, is `check_setup.py`,
is `tools/windows_script_checks.py` or is the backup and restore code (`services/library_backup_service.py`, `services/library_restore_service.py`, `services/library_restore_sql.py`,
`services/library_copy_media.py`, `db/library_folder.py`, `db/upgrade_snapshot.py`).

| Rule | `run_e2e` (7 `e2e` jobs) | `run_full_pytest` (`test-shard`) |
|---|---|---|
| Push to `baihe-subtitler` (but see "After a merge" above), or any event that is not a pull request (a `merge_group` and the nightly `schedule` run included) | true | true |
| PR labelled `full-ci` | true | true |
| PR without auto-merge on (applied after every other row) | false, with `e2e_deferred` true when another row said true | unchanged |
| PR touches `.github/`, `tools/ci_changes.py`, `tests/conftest.py`, `run_tests.py`, `requirements*.txt` (top level), `constraints.txt`, `pytest.ini`, `frontend/package.json`, `frontend/package-lock.json`, `frontend/playwright.config.ts` or `frontend/vite.config.ts` | true | true |
| No changed file under `frontend/`, `api/`, `services/` or `db/` (adapters, root modules, installer, scripts, tools, tests, docs..., and the backup and restore code the Windows script checks run) | false | true |
| Every changed file is under `frontend/` or `docs/` | true if any is under `frontend/` | false: `test-shard` runs only the tests that mention `frontend` (found by `ci_changes.py --frontend-tests`) or read `docs/` (`--docs-tests`) plus `TestHostedCloningRemoved` |
| Anything else | true | true |
| The file list is empty or the classifier errors | true | true |

Rows combine by "any rule that says true wins". A rename counts as touching both paths. To force everything on a PR, add the
label `full-ci` (the workflow also listens for `labeled`, so adding it starts a new full run). Anything that makes you doubt a
skipped job: add the label, or push a trivial change under `.github/`.

A sixth output, `run_app_checks` (the `smoke` and `frontend` jobs), is true unless every changed file on a pull request is under
`sources/` or `tests/` (and it is true for the "everything" rows). Such a diff still runs `guards`, all four pytest shards and
`optional-tests`; `test` passes with the two jobs skipped.

A seventh output, `run_sources_subset`, is true when every changed file on a pull request is under `sources/adapters/` or is a
`tests/test_sources_*.py` / `tests/test_api_sources_*.py` file. `test-shard` then runs one shard with only the adapter tests and the
tests of rules every adapter must obey (`tools/ci_changes.py --sources-tests`; the lists are `SOURCES_TEST_GLOBS` and
`SOURCES_TEST_FILES`) instead of four shards of the whole suite. `guards` still runs, and the whole suite runs after the merge,
in the push run that covers it or in the green PR run of that same tree that shortened it (a sources subset does not count as
having run it), so a break outside the subset shows there. Add a test to `SOURCES_TEST_FILES` when it checks a rule every adapter must obey.

A fifth output, `run_caddy` (the `caddy` job), is true for every row that says "everything", and otherwise only when a changed
file is under `deploy/caddy/` or `installer/caddy/`, or is `installer/service_config.py` or `tools/caddy_check.py`.

### Caddy check

The `caddy` job builds the Caddy the installer bundles (`installer/caddy`, with Go `build_installer.CADDY_GO_VERSION`; every
module is checked against `go.sum`) on Linux. Then `tools/caddy_check.py` renders `deploy/caddy/Caddyfile.template` the way
Setup does (`installer/service_config.render_caddyfile`) and runs `caddy validate` on it. It then serves the same file over
plain HTTP on 127.0.0.1 and sends raw paths: dot segments, doubled slashes and a backslash (decoded or `%5c`) must get the
template's 400, and a clean path must get past every refusal to the proxy. `tests/test_caddyfile_template.py` checks the template's meaning with a small reader;
this proves a real Caddy reads it the same way. It does not cover certificates, the rate limit or the Windows service.
Locally, with a built Caddy: `python tools/caddy_check.py --caddy PATH`.

### Privacy check

The repository is public. The `privacy` job fails when a tracked file or file name, the PR title or description (the
squash commit carries them), or the message, author or committer of a commit the PR or push adds contains one of the
owner's private terms (real names, family nicknames, PC names, personal emails, the LAN IP). Tests calls it from `.github/workflows/privacy.yml`, which also runs by itself on every push to a `claude/` branch, since such a branch is public as soon as it is pushed, PR or not. The terms live only in the
`PRIVATE_TERMS` repository secret, one per line, matched as whole words in any case; the job prints the file and line,
the commit or which PR field, never the term. Fix a hit by using a made-up value (`Alex Example`, `DESKTOP-EXAMPLE`,
`C:\Users\alex`) and, for a commit, by rewording it or committing with the GitHub no-reply email. A public VTuber stage name in the
language packs that holds a term (owner's choice, 2026-11-28) is allowed by listing that exact phrase in the
`PRIVATE_ALLOW` secret, one per line, matched in any case and honoured only under `language_pack_data/`: a line still
fails when any term is left once the listed phrases are taken out. Dependabot runs get
no secrets and skip it; any other run without the secret fails, which includes fork PRs. The secret is only as private
as push access, since a branch of this repository can change the workflow. Keep very short or common words out of the
list: the runner masks each term in the log. To change the list, update the secret (`gh secret set PRIVATE_TERMS <
terms.txt` from a private copy), never a file in the repository.

## Windows script checks

`tools/windows_script_checks.py` runs the real `setup.bat`, `start.bat` and `uninstall.bat` on a `windows-latest` runner, from a
copy of the checkout in a folder with a space in its name, with each prompt answered through stdin. Three subcommands, one
workflow step each:

- `setup`: `setup.bat` with winget taken off PATH, so it can only report. Checks Git and Python are reported found, nothing is
  installed, and it reaches its summary.
- `install`: `start.bat --ci` in a fresh folder creates the venv, installs `requirements-core.txt` and runs `check_setup.py`.
  Another listener holds the port, so the script stops at its "port already in use" exit, before it would launch the server (no
  server is ever started; the run is killed with `taskkill /T` after a timeout). Then the app's own `init_db` creates the library
  and a drama with a line is saved. Upgrade: the files are copied over the install, `start.bat --ci` runs again (it keeps the venv
  and installs nothing) and again with `BAIHE_FORCE_DEPS=1` (it reinstalls over the venv); after each the drama and line are read back.
  Last, a restore round trip in the installed copy: a full backup zip of that library, then the app's own
  restore (`library_backup_restore_service.restore_backup`), which on Windows takes the `msvcrt` restore lock, fsyncs the staged databases
  opened `r+b` and renames the folders. The drama, line and a media file are back, and no
  `.pre_restore_*`, staging folder or `.restore-lock` file is left. Then again with a title added since: the title is gone and the
  library that has it is kept. `icacls` shows the restored folder inherits its permissions, as the service account needs.
- `uninstall`: in a throwaway user profile, so the runner's own shortcuts and caches are never touched. Answering `n` to the first
  prompt removes nothing. Otherwise the venv, `model_cache\` and both shortcuts go, and the library prompt follows the typed-DELETE
  rule: `DELETE` removes `library\`; `y`, `yes`, `delete` and Enter keep it. Each with and without `BAIHE_DATA_DIR` set (its library
  is never touched, also when `DELETE` is typed and there is no library next to the script). The "Left on this PC" list must name the
  Hugging Face, PyTorch, Ollama and pip caches and the Python on PATH, and delete none of them. Every run also checks that
  `vtuber_names.json` and `vtuber_names.json.part` are removed (another `.part` file in the folder is not), and the DELETE rule extends to what a restore leaves beside the library: `DELETE` also removes
  `library.restore-lock`, `library.pre_restore_*` and `.restore_staging_*`, while `y`, `yes` and Enter keep them and the "Left on this
  PC" list names them. A reset copy (`library.pre_reset_*`) is kept and listed. With `BAIHE_DATA_DIR` set, that folder's
  library, lock, copies and `vtuber_names.json` are untouched and the list names the folder. A junction standing in for `library` or a
  copy is removed as a link and what it points to survives. Restore copies with no library folder are never deleted, and a `!` in the
  folder path works.

The job's last step runs `tests/test_windows_real.py`: Setup's real named mutexes, a real job object ended by name, the reset and removal of the service's private folders on a real disk (their exact rights, links, files in use), a library backup through a junction, a directory symlink, a locked file and a file dated before 1970, and the real process-identity and file-lock calls, which the rest of the suite fakes. It also restores a library whose title folder is a junction.

Needs the network only for the pip install that `windows-bootstrap.yml` already does. Not covered, still for a person on a real PC:
a real GPU or driver, winget actually installing Git, Python, ffmpeg or Node.js (the `y` path of `setup.bat`), the desktop window and
shortcut icon from `make_shortcut.bat` / `start.bat` without `--ci`, `uninstall_path_cleanup.ps1` (the PATH editing is not run),
and the Inno Setup installer and its uninstaller (`installer/baihe.iss`, which needs ISCC): `windows-installer.yml` builds and
smoke-tests that on demand, so it is not repeated here. Add a case to the script when one of these scripts gets a new prompt or branch.

## Phone smoke test

The Android APK workflow (`android-apk.yml`) has a "Phone smoke test" job: it installs the APK the build job made on an emulator (Google APIs, API 34) and runs `android/smoke/run_smoke.py` against a mock server (`android/smoke/mock_server.py`) standing in for the PC. It checks that the app launches without a crash, asks for the address and loads the server's page in Studio, switches to Grab, opens a test page there, opens the Quick read reader, and opens the Live route in Studio; any crash in the Android crash log fails it. It runs on a PR that changes `android/`, on a merge to `baihe-subtitler` that changes `android/` (which also signs and publishes the rolling phone build), on every `v*` tag push (build and smoke test only, never signed or published) and on every manual run. The sign job waits for it, then re-signs that same APK with the phone update key (`ANDROID_DEBUG_KEYSTORE_BASE64`; no other job reads it, and it belongs in the `android-publish` environment limited to `baihe-subtitler`, `docs/runbook.md` section 1b), so a build that fails it never reaches phones, and Promote Release refuses a tag whose commit has no green run of it (`docs/runbook.md`, section 1). It does not sign in, read a real chapter or play a stream: `release/CHECKLIST.md` flow 12 is what a real phone adds. To run it locally, start an emulator with a Google APIs image and run `python android/smoke/run_smoke.py --apk path/to/app-release.apk`.

## Real-app smoke test

`python -m tools.smoke_test` (the `smoke` job in `tests.yml`) starts the real server (`python -m api`, no mocks) on a throwaway data
folder and drives it over HTTP, so a failure that only a running app shows (an import that breaks at startup, a job stuck in
"running", a restore that loses data, a route left open) is red on the PR. Steps, in order: create a title (Developer Mode on, which is
what lists the Echo engine); transcribe `assets/smoke/speech-zh.wav` with the tiny Whisper model on the CPU; translate with Echo
(a free engine that returns `[EN] <text>`, no key or model); edit a line and export SRT; back up the library, change the line, restore
and check the edit came back; start a second transcription and cancel it; then stop the server, add a member to the library, restart
with `BAIHE_API_AUTH=on` and check a signed-out request gets 401, the member can read jobs, is refused two `admin.library` routes
(403) and is refused a write without the CSRF token. It asserts that transcription produced lines, not what they say: tiny Whisper on
a synthetic voice is not a quality check. The only download is `Systran/faster-whisper-tiny` (about 75 MB), cached in CI by the hash
of `model_pins.py` and fetched before the server starts; it needs `faster-whisper` and ffmpeg. The server and every Python
process it starts load `tests/network_guard_site` (on `PYTHONPATH`, test launchers only), which refuses every lookup and connection
that is not loopback, as pytest's `_no_real_network` and the browser tests' `frontend/e2e/python-site` hook do; any refusal in the
server logs fails the run. About 25 s on a warm machine; the CI step is limited to 5 minutes. A red
smoke blocks a release
tag (owner decision 2026-10-13). `--keep` leaves the data folder and server logs for a look. On failure
it prints the last 40 lines of the server log.

`assets/smoke/speech-zh.wav` (10 s, mono, 16 kHz) was made with
`espeak-ng -v cmn -s 130 "你好，今天天气很好。我们一起去公园散步吧。"` and converted with `ffmpeg -ac 1 -ar 16000 -c:a pcm_s16le`;
it is synthetic and carries no third-party content. `python -m tools.self_test` also runs a "Library round trip" check
(save a line and export SRT in a throwaway library; the real one is not opened).

Any PR that changes a route or a response model reruns `cd frontend && npm run gen:api` (after `npm ci` in `frontend/openapi-gen`) and commits `frontend/src/api/generated/schema.d.ts`; CI regenerates it and fails on a diff. A merge conflict in that file is resolved by regenerating, never by hand-merging.

## Guard set and lean output

The guard set is what to run before pushing, next to the area's tests. CI's `guards` job runs the first four; the rest are
tests that CI's shards run and that a short list tends to miss (`tests/test_diagnostics_and_export.py` is the only test of
`expected_files.py`, so a new top-level `.py` fails there; `tests/test_db.py` holds `_INIT_DB_MIGRATED_COLUMNS`):

    tests/test_static_analysis.py tests/test_api_permissions.py tests/test_split_guards.py
    tests/test_repo_map.py tests/test_ci_shard.py tests/test_settings_schema.py tests/test_settings_parity.py tests/test_frontend_limit_parity.py
    tests/test_db.py tests/test_diagnostics_and_export.py

The `guards` job also runs `basedpyright` (pinned to 1.40.2) over every app folder and root file: `pyrightconfig.json` includes `.` and its `exclude` lists the tooling, tests and vendored folders, so a new or moved file is checked by default.
It fails on any type error not in `.basedpyright/baseline.json`, the errors that predate the checker. A run drops fixed
errors from the baseline file, and the job then fails until that smaller file is committed, so the baseline only
shrinks; growing it takes a deliberate `basedpyright --writebaseline` that shows in the diff. Results depend on the
installed packages and the platform, so the config pins `pythonPlatform` to Linux and the job installs
`requirements-core.txt` plus, for the type check only, `opencv-contrib-python-headless` and `pypinyin` (pinned in
`requirements-typecheck.txt`). Install those two locally (any OpenCV package provides `cv2`) or a type error in a call to them shows
only in CI.
A per-line ignore must name its rule (`# pyright: ignore[reportOptionalMemberAccess]`); a bare one is an error.
`python tools/check_change.py` prints the command when a changed `.py` file is in scope.

The `guards` job also runs `lint-imports` (import-linter, pinned to 2.15) on the contract in `.importlinter`: the
packages import only downward (`api`, `services`, `jobs | sources`, `engine_backends`, `db`, `lib`). Its
`ignore_imports` are the wrong-way imports that existed when the check was added; one that no longer matches fails the
run, so the list only shrinks. import-linter can't treat single-file root modules as packages, so
`tests/test_static_analysis.py` (`TestLayering`) checks their two directions (root modules don't import `services`
or `api`, `db` doesn't import root modules) against frozen lists of the same kind. `python tools/check_change.py`
prints the command when a changed `.py` file is in one of the contract's packages.

`pytest.ini` sets `-v`, so a passing run prints hundreds of lines. The lean form prints a few hundred bytes and is what
`tools/check_change.py` prints:

    python -m pytest -q -o addopts= -W ignore::DeprecationWarning -W ignore::SyntaxWarning --no-header -x --tb=short <files>

Keep a single `-q` (`-q -q` drops the "N passed" line). Never use a blanket `-W ignore` or `-p no:warnings`: they also switch off
`pytest.ini`'s `error::PytestUnhandledThreadExceptionWarning`, and a test with a crashing thread then passes
(`tests/test_local_coder_tools.py` shows both). `-v` stays in `pytest.ini` so CI logs show each test name.

Output flooding to avoid: `python tools/route_table.py` with no flag prints the whole 36 KB table (use `--write`, then
`git diff`), bare `npx oxlint` prints about 32 KB (pass one file), and `.test_durations` is marked `-diff` in `.gitattributes`
so `git grep` shows one "Binary file" line for it.

## Focused checks per area

Area names match the "Where to look" table in `docs/architecture-overview.md`. Run the pytest line while iterating, the vitest line for a
frontend change, and the Playwright spec only for a UI flow. Run from the repo root for pytest and from `frontend/` for the
other two (`npx vitest run <paths>`, `npx playwright test <spec>`; Playwright needs `PLAYWRIGHT_CHROMIUM_PATH`, see tier 3).
A folder path runs every test under it. Add `tests/test_api_permissions.py` whenever you add or change a route.

| Area | pytest (`python -m pytest -q ...`) | vitest (`npx vitest run ...`) | Playwright (`npx playwright test ...`) |
|---|---|---|---|
| Library / titles | `tests/test_library_service.py tests/test_drama_service.py tests/test_api_dramas.py tests/test_title_library.py` | `src/api/library.test.ts src/pages/libraryForm.test.ts src/pages/libraryParity` | `e2e/library.spec.ts` |
| Transcription (ASR) | `tests/test_transcribe_service.py tests/test_transcribe_backends.py tests/test_transcribe_hardsub.py tests/test_asr_backend.py tests/test_diarize.py tests/test_segment.py tests/test_compare_transcription.py` | `src/api/asrOptions.test.ts` | `e2e/transcribe-card.spec.ts` |
| Translation + engines | `tests/test_translate_engines.py tests/test_engine_providers.py tests/test_engine_llm_tasks.py tests/test_engine_costs.py tests/test_translate_run_service.py tests/test_bulk_translate.py tests/test_bulk_tasks.py tests/test_bulk_paid_results.py tests/test_engine_routing.py` | `src/api/translate.test.ts src/pages/translateFile.test.ts src/pages/workspace/translateForm.test.ts` | `e2e/translate.spec.ts` |
| Review / lines | `tests/test_lines_service.py tests/test_review_lines_service.py tests/test_api_lines.py` | `src/api/review.test.ts src/pages/workspace/stages/review` | `e2e/review-stage.spec.ts` |
| Characters / glossary | `tests/test_characters_service.py tests/test_glossary_service.py tests/test_api_glossary.py` | `src/api/characters.test.ts src/pages/workspace/stages/glossaryExtract.test.ts` | `e2e/characters-rename.spec.ts` |
| Live translate | `tests/test_live_service.py tests/test_live_translate.py tests/test_live_fetch.py tests/test_api_live.py` | `src/api/live.test.ts src/pages/live` | `e2e/live.spec.ts` |
| Dubbing | `tests/test_dub.py tests/test_listen_service.py tests/test_api_listen.py tests/test_voice_id.py` | `src/api/dub.test.ts src/pages/workspace/stages/voiceClone.test.ts` | `e2e/voice-clone.spec.ts` |
| Scanlate / OCR | `tests/test_scanlate.py tests/test_ocr.py tests/test_hardsub_ocr.py tests/test_api_comic_viewer.py` | `src/api/scanlate.test.ts src/pages/comic` | `e2e/scanlate.spec.ts` |
| Sources / adapters | `tests/test_sources_core.py tests/test_api_sources_search.py tests/test_source_service.py` (an adapter: `tests/test_sources_<site>.py`) | `src/api/sources.test.ts src/pages/sources` | `e2e/sources.spec.ts` |
| Benchmark lab | `tests/test_benchmark_lab.py tests/test_benchmark.py tests/test_model_reeval.py tests/test_api_benchmark.py` | `src/api/benchmark.test.ts src/pages/benchmark` | `e2e/lab-benchmark.spec.ts` |
| Diagnostics / installs | `tests/test_diagnostics_service.py tests/test_api_diagnostics_installs.py tests/test_install_presets.py tests/test_install_plan.py tests/test_pending_install.py tests/test_api_pending_install.py tests/test_upgrade_check.py` | `src/api/diagnostics.test.ts src/pages/diagnostics` | `e2e/diagnostics.spec.ts` |
| Jobs | `tests/test_background_jobs.py tests/test_process_jobs.py tests/test_job_limits.py tests/test_jobs_service.py tests/test_api_job_cancel.py tests/test_gpu_process_job.py tests/test_job_process_result.py tests/test_cancellable_lock.py tests/test_ytdlp_child.py` | `src/api/jobs.test.ts src/pages/jobs` | `e2e/jobs.spec.ts` |
| Settings / backups | `tests/test_settings_service.py tests/test_settings_schema.py tests/test_auto_backup_*.py tests/test_api_backups.py tests/test_user_backup.py` | `src/api/settings.test.ts src/pages/settings` | `e2e/settings.spec.ts e2e/backups.spec.ts` |
| Auth / permissions | `tests/test_api_permissions.py tests/test_auth_service.py tests/test_auth_login.py tests/test_api_admin_users.py` | `src/api/auth.test.ts src/hooks/useSession.test.ts` | `e2e/signin.spec.ts` |
| Installer / updates | `tests/test_installer_service.py tests/test_installer_remote.py tests/test_installer_iss.py tests/test_update_service.py` | `src/pages/settings/updateModel.test.ts` | `e2e/app-updates.spec.ts` |
| Database / migrations | `tests/test_db.py tests/test_db_*.py tests/test_save_lines_write_race.py` | n/a | n/a |
| Shared helpers (`lib/`) | `tests/test_lib_http.py tests/test_lib_proc.py tests/test_cancellable_lock.py tests/test_settings_schema.py` | n/a | n/a |
| Repo guards | `tests/test_static_analysis.py tests/test_api_permissions.py tests/test_split_guards.py tests/test_repo_map.py tests/test_ci_shard.py` (the five, listed in `tests/ci_guards.txt`, are the CI `guards` job; the workflow and `tools/check_change.py` both read that file) | n/a | n/a |

## Tests

- Run with `python run_tests.py` (wraps `pytest`).
- **Fresh environment:** `pytest` itself isn't preinstalled — `pip install
  -r requirements.txt` covers it (it's listed there), or install it plus
  `requirements-core.txt` directly if you're skipping the heavy optional
  extras.
- Tests are mocked throughout: fake model classes, no GPU, no real models,
  no network calls to AI services. Follow that pattern for new tests —
  don't add a test that needs a real API key, a GPU, or a downloaded
  model.
- Use the `isolated_db` fixture (`tests/conftest.py`) for anything that
  touches the database or `db.LIBRARY_DIR`, so each test gets a fresh
  library (a copy of a schema-only template built once per xdist worker; a test
  that needs a database from before the current schema builds its own folder, as
  `TestInitDbSchema` in `tests/test_db.py` does). Underneath that, `tests/conftest.py` points the whole run at a
  temp library before any test module loads, and fails a test that opens
  an absolute path in the real `library/` folder
  (`tests/test_library_isolation_guard.py`). The guard is a backstop, not a
  sandbox: it can't see sqlite `file:` URI connects, relative paths or
  writes from a subprocess, and a hit in a module- or class-scoped fixture
  is cleared by the next test's setup. A repo-wide `os.walk` must skip
  `library`. The failure message names the thread and `PYTEST_CURRENT_TEST`:
  a background job thread that outlives its test shows up in the next test.
- `./library/` is the real library (the default `db.LIBRARY_DIR`) and may hold
  real data; never delete it to make a test pass. Repo-wide file walks in the
  tests skip `library` (`_SKIP_DIRS` in `tests/test_split_guards.py`), because
  the isolation guard fails any test that scans it.
- Test-first runs (`upgrade_check.py`) give the pytest child a private `TMP`
  inside the throwaway work folder, so the suite's `baihe_test_*` folders go
  with it; `tests/conftest.py` also retries its own temp cleanup on Windows (POSIX gets one pass).
- A test that needs an optional library (`jieba`, `pytesseract`, `cv2`,
  `paddleocr`, ...) should `pytest.importorskip` it, not hard-import it,
  so a core-only install still gets a clean run.
  Shards leave these libraries out, so a file that needs one at import is listed in the `optional-tests`
  command in `.github/workflows/tests.yml` (a guard test checks), and a single test that needs it skips on its own:
  list that file there too, or the test runs in no CI job (the guard test sees only a skip at import).
- **Diarization (pyannote) needs a real, gated-access-accepted Hugging
  Face token to run outside the mocked test suite.**
  `pyannote/speaker-diarization-community-1` is a gated model — an
  `HF_TOKEN` alone isn't enough; the account it belongs to also has to
  have accepted that specific model's license on huggingface.co first
  (`diagnostics_report.check_pyannote_gated_access` is what checks this in-app;
  the `HF_TOKEN`/`BAIHE_HF_TOKEN` environment variables
  and the app's saved Hugging Face token setting both need the same accepted token). If
  a step touches diarization and needs a real (not mocked) run to verify
  — a real audio file, not `tests/`'s fake model classes — **ask the user
  for a real, gated-access-accepted token up front** rather than
  discovering the gap from a failed run.

### Testing a dependency upgrade (canary)

Diagnostics' "Test first" checks an upgrade from inside the app (it has no
rollback: it only reports). The same idea from a source checkout, for any
package, is `scripts/dependency_canary.py` (standard library only):

    python scripts/dependency_canary.py <package> [<version>|latest] [--quick] [--with-optional] [--write-pin]

It installs `requirements-core.txt` (plus `requirements-optional.txt` with
`--with-optional`) under `constraints.txt` into a throwaway venv, upgrades only
that package, and runs the offline suite (`--quick`: `tests/test_static_analysis.py`
plus tests whose file name or imports mention the package). No API keys are
passed to it and it uses a temp data folder. Verdicts: PASS (exit 0), FAIL (1),
ERROR (2), PREEXISTING (3, the same tests fail on the known-good version).

Manual steps that stay with you:

- After a PASS, run the smoke pack on your PC before upgrading for real (next section).
- On FAIL, `--write-pin` appends `pkg<failing-version` to `constraints.txt`
  (only when the failing version is newer than the known-good one). Review and
  commit it yourself.
- The installer lock `installer/wheels.lock.txt` is never edited; refresh it
  separately (docs/windows-installer-design.md).
- If you already upgraded your real environment, pin it back with the printed
  command, e.g. `pip install "pkg==<last good>"`. The script never touches it.

### Bumping constraints and the installer lock

Dependabot raises the `>=` floors in `requirements-*.txt` but never edits `constraints.txt` or
`installer/wheels.lock.txt`. `scripts/check_constraints.py` (a step in `tests.yml`, so it gates every PR)
fails when a pin in either file is older than a requirements floor, or a cap in `constraints.txt` leaves
no version a floor allows. Its output lists each package to bump. By hand:

1. Edit the `==` pin (or loosen the cap) in `constraints.txt` to a version the requirements allow.
2. Regenerate the installer lock (`python installer/build_installer.py --update-lock`, see
   `docs/windows-installer-design.md`) so `tests/test_constraints_lock_parity.py` still passes.
3. Run `python scripts/check_constraints.py` and `tests/test_constraints_lock_parity.py`; CI runs the full suite on the PR.

`scripts/check_install_wheels.py` (another `tests.yml` step) asks PyPI whether each exact pin the app installs by name
(`install_registry`) has a win_amd64 wheel for the shipped CPython; a pin that doesn't fails the PR.

The weekly `dependency-canary.yml` workflow installs the newest versions the requirements and the caps in
`constraints.txt` allow (exact pins dropped) into a clean venv, runs the mocked suite and
`smoke_pack.py versions`, and reports only as a failing run: it opens no PRs, pushes nothing and has no
secrets. A failure means a new release broke something; reproduce with `scripts/dependency_canary.py <package>`.

Scheduled and manually dispatched workflows (`dependency-canary.yml`, `dependency-audit.yml`) and Dependabot
only run from the repository's default branch, which is `baihe-subtitler` (the old `main` branch no longer exists). Promote Release also runs the code half of the audit (`dependency-audit-code.yml`) on the tag before it promotes.

### Before and after an upgrade on your PC (smoke pack)

The canary above runs mocked tests. It cannot tell whether transcription still
works on your GPU with your real models, and neither can CI. The smoke pack
does that on your PC with a 2-5 minute clip of your own content (the clip and
the results stay local; `smoke_pack/` is gitignored):

    python scripts/smoke_pack.py init --audio clip.wav --language zh [--profile NAME] [--separate-vocals] [--diarization] [--forced-align]
    python scripts/smoke_pack.py run [--name NAME] [--update-baseline]
    python scripts/smoke_pack.py versions

1. Before upgrading: `init`, read `smoke_pack/<name>/expected.json`, fix anything
   wrong and set `"approved": true`.
2. Upgrade, then `run`. It prints PASS/WARN/FAIL per check and the key packages
   whose version changed, so a failure points at the upgrade. Exit code 0 PASS,
   1 FAIL, 2 ERROR (clip or baseline missing), 3 WARN only.
3. Happy with the new behaviour? `run --update-baseline`.

Checks (tolerances live in `profile.json`): text within 8% character error rate
of the baseline; line count within 15%; no line over 8 s or 40 characters beyond
the baseline's own plus 2; times in order, none empty, no overlap over 0.2 s;
speaker count equal when speaker detection is on; the same device per stage (a
GPU stage that fell back to CPU is a hard FAIL); each stage no more than 40%
slower (WARN, timings are noisy).

The real-model check in Diagnostics ships two samples in `assets/smoke/`: `clip.wav` (5 s, mono, 16 kHz, a plain tone) and `bubble.png` (260x100, the three characters 你好吗 in a system font). No generation script was recorded; by inspection both are synthetic and carry no third-party content. Because the clip is a tone, the Qwen3-ASR check reports "Tone only ... model was not loaded" (skipped) rather than a pass.

## GitHub Actions minutes

- Iterate locally; push once per PR for the merge-required checks, and batch related commits into one push.
- Workflows cancel superseded runs (`concurrency:` with `cancel-in-progress: true`, grouped by workflow and ref). In `tests.yml` and `windows-bootstrap.yml` pushes to the base branch share one group that never cancels a run in progress; a newer merge only takes the place of a run that is still waiting ("After a merge" above). Don't rely on cancelling for a run something else depends on (a release).
- Never weaken a check to save minutes.
- Set each job's `timeout-minutes` from observed run durations (roughly 2-3x the slowest), not a guess.
- Before changing triggers, matrices, concurrency or caching, check the billing usage page's per-job breakdown and state the trade-off.

## Background tasks: avoid stuck monitor loops

A `while pgrep -f "<pattern>"; do sleep N; done` loop matches its own command line and never ends.

- Save the PID (`$!`) and poll that exact PID: `while kill -0 "$PID" 2>/dev/null; do sleep N; done`.
  PowerShell: `$p = Start-Process ... -PassThru`, then `while (Get-Process -Id $p.Id -ErrorAction SilentlyContinue) { Start-Sleep N }`.
- Don't stack a second monitor for the same wait, and stop (`TaskStop`) any background task running far longer than its work should take.
