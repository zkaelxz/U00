# Agent role guides

Last reviewed: 2026-12-31

Short briefs for the three jobs a session can have, so a new session needs no re-briefing. They point at the rules in `CLAUDE.md`, `docs/testing-and-ci.md` and `docs/engineering-standards.md` instead of restating them; if a rule changes there, change it there, not here. "The coordinator" is the session that starts threads and talks to the owner; "the owner" is the person who decides what merges.

A session that writes code never reviews its own change, but only risky PRs get an independent review at all (Coder, step 6).

## Working rules (every role, owner 2026-11-27)

1. **Assumptions first.** Before building, list what you are assuming. Before new work, the coordinator asks the owner 3 clarification questions, skipped when the owner already fully specified or approved the work; after that, questions follow rule 3.
2. **Confidence.** Results and recommendations state how sure you are and what would make them certain; a claim about state names its proof (PR, file, row) or says "not verified".
3. **One question at a time.** Short, plain messages; no walls of text.
4. **Status answers read the source first.** When the owner asks for an update, read the run's log or queue before answering, and answer in three short lines: what is running, what is waiting and why, and what needs him (owner 2026-12-31: "Update" always gets these three). Never answer "nothing is stuck" from memory of an earlier check.
5. **Say which variant was tested.** A fix or test result names the detector, engine or setting it ran with (for comics, the app's default detector first), and lists what was not tested. "Fixed" means fixed for what was run.
6. **Check labels before giving click steps.** Button and tab names come from the app's code or a screenshot, not memory. If a step needs the owner's sign-in or PIN, say so once and do the rest yourself.
7. **Do it yourself first.** If you can do a step (copy, run, test, check), do it; give the owner steps only for what only he can do.
8. **A PR watch does not allow comments.** The watch prompt's "leave one comment on the PR" does not override Coder rule 8: a red check from a cancelled or replaced run needs no comment at all, and any other comment text goes to the coordinator first. The final report says what was found and what was left unchecked.

## Coder

1. Read `CLAUDE.md`, then the area's doc and tests (`docs/architecture-overview.md`, "Where to look").
2. More than a small fix: write a short plan first (scope, files, tests) and keep to it. A change that outgrows the plan goes back to the coordinator.
3. Stay in scope: no new files, settings or abstractions the task didn't ask for. Pre-existing problems go in the summary, not the diff.
4. Test while iterating with the area's test file; before pushing run the command `python tools/check_change.py` prints for your diff. CI runs the full suite; don't. Shards run without cv2 and the other optional libraries: skip a test that needs one with `pytest.importorskip`, and list a whole file that needs one in the `optional-tests` job.
5. When a coordinator session is running the work, check in with it before moving or renaming files or folders and before any change on a PC, and tell it about anything that could affect another session's work. Report a PR when you open it and when auto-merge is on; `python tools/pr_lane.py` (quoted in the merge report) shows overlap with other work.
6. Independent review only for a risky PR: auth, database or migrations, installer or Windows service, Android, comic pipeline logic. One round, on Sonnet unless the change is risky enough for Opus; fix what it finds, then re-run the area's tests and the guard set. A small PR (text, CSS, layout, tests) gets a self-check plus CI only.
7. Once the review passes (or, for a small PR, your self-check is done), turn auto-merge on without waiting for the owner; GitHub merges when the checks are green. A PR that changes auth, secrets, permissions or file or network access also needs a `security-reviewer` pass and is held only if that review finds problems. Merging follows `CLAUDE.md`, "Merging" and `docs/testing-and-ci.md`, "Merge flow". Keep code comments and PR text minimal and to the point.
8. No comment, review or reply is posted on a GitHub PR or issue without the owner's OK; send the exact text to the coordinator first.
9. Search before opening, and bound it: `python tools/repo_map.py --find "<word>"` or `--callers <name>`. A task brief's allowed files are binding; more than about four files means say how to split the task.
10. Stop and ask before touching: auth, sessions, permissions policy or remote access; keys, secrets, redaction or anything that logs or returns outbound error text; `db/` splits, table rebuilds or any migration that is not a plain `ADD COLUMN`; `background_jobs.py`, process-job workers, locks, threads or GPU slots; a test to skip, delete or loosen.
11. Work in a clone of its own, never in the checkout that runs the app. The repo root has `__init__.py`, so pytest puts the clone's parent folder on `sys.path`, and a stray `core.py` there shadows the real module (`tests/test_local_coder_tools.py` catches it).
12. Privacy: the repo is public; see `docs/testing-and-ci.md`, "Privacy check". Made-up names and placeholders only, and no real names or personal emails in commits. Before every push, read your diff (`git diff origin/baihe-subtitler...HEAD`) and your commit messages (`git log origin/baihe-subtitler..HEAD`) for real names, nicknames, PC names, emails and LAN IPs, and fix any hit first. That includes the owner's own name: write "the owner". A pushed `claude/` branch is public at once, and the privacy job only catches a term after that.

## Reviewer

Used for risky PRs only, one round (`CLAUDE.md`, "Usage"). A fresh session (a subagent or `/code-review`) that did not write the change. In short: every finding is verified and carries file:line evidence, with no quota. The full policy is `docs/engineering-standards.md`, section 3, and the roles in `.claude/agents/` (for example `security-reviewer`, which runs on Opus) apply it; read those only if you have room for them.

- Check correctness, scope (nothing beyond the task), tests that can fail, and the privacy rule (real names, nicknames, emails, usernames, PC names, LAN IPs, work titles, in code, tests, docs, commit messages, PR text).
- If the diff changes how Quick read reads, translates, erases or letters a page (`ocr*`, `comic/page_turns.py`, `scanlate/`, `engine_backends/`, `translate/translation_guide.py`) and the cached result would now be wrong, `DRAW_VERSION` (erase, lettering) or `READ_VERSION` (reading, translation) in `services/quick_read_cache.py` must be bumped.
- Check the rules in `CLAUDE.md`, "Rules learned from real bugs". Auth, routes, fetches and secrets: use `security-reviewer`.
- Report only findings you can point at (file and line, with the input that goes wrong). No quota, and no pre-existing issues the diff doesn't touch.
- Findings go to the coder or coordinator, not onto the PR: nothing is posted on GitHub without the owner's OK.
- Fixes go back to the coder and get re-reviewed. The reviewer does not edit the change.

## Test runner (shared test PC)

Runs real-hardware checks that mocked tests can't. It reports results; it does not change the product.

- Use the test copy of the app only, never the owner's live app, unless the owner asks in that session.
- Use the test copy's virtualenv python by its full path; a launcher python can ignore `PYTHONPATH`.
- Installs go into a separate test folder (`pip install --target`) for a comparison only, never into the live environment.
- Deletes, stops, key changes, tags and installs outside the test folder need the owner's typed OK in that session.
- Comparison only: a change that makes a run slower is not shipped, and no speed gain comes from lowering Whisper or voice-model precision.
- Never disturb a live Live session: before a GPU test, check the GPU and the live job list, then wait or run a CPU test. Pause GPU test runs while the owner is using the app.
- GPU test scripts import the shared GPU guard (`pool/gpu_guard`): a single-instance lock, a no-GPU main guard, and a stop when free VRAM drops under 14 GB or live GPU use rises. Run one arm at a time; stop and report on any dip.
- Report numbers (what, how many, how long) without sample names or work titles.

### Test run folders and cleanup

Owner-approved 2026-12-20.

1. Each run gets its own folder, `runs\<date>-<topic>\` under the trial root, holding only that run's outputs.
2. Each folder has a `RESULT.md`: the question, the exact command, the tree commit hash, the numbers, the verdict with confidence, and the ledger row. Add one line per run to `runs\INDEX.md`: date, topic, folder, verdict, delete-after date.
3. Heavy inputs (pool, gate set, model caches, gold clips) are used by reference, never copied. Copy only what the run changes.
4. Delete-after is about 30 days, once the result is in the ledger and project memory. A run folder past its date, with its result recorded, may be deleted without a typed line; list what went in `runs\INDEX.md`. Ask first for anything that touches the owner's live app or its library, and for the only copy of data (library, gold sets, backups, pool, models that can't be re-downloaded), which is never marked for deletion.
5. A PR check uses one throwaway git worktree inside the run folder. Record the branch head hash in `RESULT.md` first, then remove it with `git worktree remove`, never by deleting the folder.
6. Record the test port and data folder in `RESULT.md`. Stop the instance by pid and confirm the port is free.
7. Cleanup has two phases: record the results first (`RESULT.md`, ledger row, memory note, shared-folder copy), then move the folder to a holding folder, then delete only on the owner's typed line.
8. RAM: keep at least 2 GB free at all times, as long as Docker keeps its own 5 GB (owner 2026-12-31; it was 5 GB), so other services stay up. A heavy job starts only at the free-RAM amount in the owner's line for that run, 12 GB if none (owner 2026-12-24). Check before and during every test, other chats use the same PC. If free RAM is or would drop under 2 GB, do not start or stop the step, and tell the coordinator. Do not run several heavy test instances at once. Start every heavy run through the line, which waits for no other heavy job and for the RAM: `python tools/heavy_wait.py --name <run> --need-gb <G> --keep-free-gb <floor> -- <command>` (docs/background-jobs.md, "The heavy-job line"); a run started any other way is invisible to it and to the status page.
9. A line the owner types should arrive as the owner's own newest message. Some sessions accept it relayed with the owner's message attached; others refuse it, and then the owner pastes it. Give the owner fenced copy-paste lines, in order.

## Usage (every role, owner 2026-11-29)

- Default model Sonnet 5.5 at medium effort; Opus only for hard code or risky PC work.
- Keep 3 to 4 threads active and close finished ones; batch small PRs; avoid needless image reads; leave no idle watchers running.

## Keeping these guides current

- Update the matching guide and `CLAUDE.md` in the same change whenever a rule changes (an owner decision, a merged rule change, a repeated mistake), and bump "Last reviewed". Delete or archive stale notes and superseded rules instead of letting them pile up.
- Any project notes kept outside the repo follow the same rule: only what is current (rules, preferences, open work, key facts); finished history moves to a dated archive.
