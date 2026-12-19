# Review screen UX spec: room for lines, fewer controls in the way

Status: design spec, docs only. On 2026-12-19 the owner queued all ten items below as separate build tasks. Reviewed at `7c1bb0e` and re-measured at `2830ca9`, after the Nunito font for Soft (#4090), word timings on the Review waveform (#4088) and the Assistant removal (#4081) merged. Rules cited as "§2.N" are in `docs/react-ui-guidelines.md`.

## How this was checked

- **Setup.** A real browser drove the seeded e2e server (`frontend/e2e/serve_seeded_api.py`). Title 3 held 120 lines with flags, untranslated lines, marks, speakers and low confidence, plus a generated 7½-minute WAV so the player and waveform render. The seed `seedLines()` uses has three lines and no audio, which hides the problem in item 1.
- **Coverage.** A checklist covered:
  - every file under `frontend/src/pages/workspace/stages/review/` (71 components), `ReviewStage.tsx`, the workspace header and stage strip, and the navigation files;
  - 29 states;
  - every view: Frost and Soft; light, dark, sepia and oled; 1280×800, 1440×900, 1920×1080 and 390×844; text Default, Large and Larger; Comfortable and Compact; side rail and floating nav; Guided and All tools.
  - 142 of 144 items were checked. The "Check source" chip (no source-suspect lines in the seed) and the single-line Re-transcribe panel were not.
- **Measurements:**
  - 112 layout views (header rows, first line's position, lines on screen, sideways overflow, wrapped buttons, targets under 44 px);
  - about 110 state captures with axe;
  - 120 contrast scans using `scan()` from `frontend/e2e/theme-contrast.spec.ts`, because axe gives up on contrast over the frosted background.
- **Passes.** Seven: every view; a fast keyboard reviewer; a phone user; a first-time user; a screen-reader user; large text; edge states (all reviewed, reduced motion, oled). The seventh found nothing new.
- **Claims dropped** because the evidence did not support them:
  - "a remote user sees Open folder": the capture was taken before `/api/meta` answered;
  - "empty headings in the tools": they are headings inside a closed fold, which a script reads as empty;
  - "Loop and (i) buttons are under 44 px": both get a 44 px `::after` hit area.
- **Confidence.** High that each problem is real: each was measured or seen and traced to code. Medium on the line counts after the build, which need measuring then. A real review session by the owner would settle what is still a guess.

## Measured today (`2830ca9`)

| View (16 combinations each: style × text × density × nav; phone 8) | First line at | Lines fully on screen |
|---|---|---|
| All tools, 1280×800 | y=708–1121 | 0–1 (0 in 14 of 16) |
| All tools, 1440×900 | y=691–1099 | 0–1 (0 in 9 of 16) |
| All tools, 1920×1080 | y=699–801 | 1–3 |
| All tools, 390×844 | y=747–859 | 0–1 |
| Guided, 1280×800 | y=230–403 | 1–5 |
| Guided, 1920×1080 | y=230–261 | 5–8 |
| Guided, 390×844 | y=199 | the one check card |

## Ranked problems and changes

Items are in order of how much each slows a reviewer. Each item names files, keyboard and phone behaviour, accessibility and size. Everything uses existing components (`Section`, `Sheet`, `RowMenu`, `Tabs`, `buttonClass`) and tokens.

### 1. All tools buries the lines under about 600 px of controls (large)

**Today.** Above line #1 at 1280×800 sit:
- the toolbar, 240 px: the chips wrap to 2 rows, then a "Gaps · search · pager" row, then a "Replace… / Compact rows / Go to # / Shortcuts" row, then a player strip;
- a second player box, 113 px (seek bar, Jump, Go to line, Speed, Subtitles). `looseMedia` in `LinesPanel.tsx` docks it when the window is under 900 px tall;
- the waveform, 168 px, open by default, with a tool row that now also holds "Split at word";
- the flag step buttons, 32 px;
- "Select all shown", 40 px.

At 900 px and taller the whole block is sticky (469–523 px). While working at 1920×1080, the header and that block cover the top ~711 px, so 2–3 lines are visible. On a phone the chip row scrolls sideways and cuts a chip.

**Change.**
- **Row A, the only sticky part at any height (~44 px):**
  - chips All / Flagged / Untranslated / Unreviewed, plus "More filters ▾" holding Unsure first, Need a look, Marked and Check source. The active filter always shows;
  - the search box (`/` focuses it);
  - the pager;
  - "More ▾".
  - It never wraps and never scrolls sideways.
- **Banners** sit directly under Row A (see item 5).
- **Row B, transport, scrolls away:**
  - ▶, time, seek bar, Loop, Speed;
  - a "Jump to" control: kind Flagged / To check / No speaker / Gap with ‹ ›, the last kind remembered. Kinds with no lines are disabled, with the reason in the label;
  - a Waveform toggle.
  - There is no second player box for audio. Video keeps its side card.
- **More ▾** holds Compact rows, Replace…, Go to line #, Shortcuts, Select all shown, Pop out, Hide player, Jump to time and Subtitles. Extend `RowMenu` so Escape closes it from inside and returns focus to its button.
- **Waveform:**
  - closed by default under 900 px tall and on phones, with the choice remembered (`review.waveform`);
  - one tool row: icon buttons ‹ › − +, then "Split at word", "Centre on line" and "Find shot changes" behind a ⋯;
  - a lane above the canvas for the word marks.
- **New keys** (both free in `useReviewShortcuts.ts`): U / Shift+U for the next or previous line to check, G / Shift+G for gaps. List both in `reviewKeys.ts`.
- **Phone:**
  - one sticky 44 px row: an "All 120 ▾" button opening a `Sheet` with the filters as a radio list; a Search icon that expands in place; the pager, only with more than one page; More (a `Sheet`: Player / Jump to / Tools, 44 px rows);
  - `PhoneEditBar` is unchanged.

**Files.** `ReviewToolbar.tsx`, `Player.tsx`, `ReviewWaveform.tsx`, `Waveform.tsx`, `LinesPanel.tsx`, `LineStepButtons.tsx`, `useLinesChrome.ts`, `useReviewShortcuts.ts`, `reviewKeys.ts`, `review.css`, `components/RowMenu.tsx`.

**Accept when:**
- 1280×800 All tools shows at least 6 lines (at least 8 together with item 2);
- the chips sit on one row with no sideways scroll, including Larger text;
- there is one player strip;
- every old control is within 2 clicks;
- every jump kind has a key;
- phone targets are at least 44 px (§2.11).

### 2. The All tools header wraps to two rows at 1280 with the rail (small to medium)

**Today.** `WorkspaceShell.tsx` wraps back, title, badges, JobPill, the Guided/All switch and five actions. At 1280 with the rail it takes 2 rows in Frost and in Soft (147 px; 153 px with Larger text). Soft with Nunito also wraps at 1440. A phone in All tools on Review cannot reach the title actions or the view switch, because `WorkspaceShell.tsx` hides ⋯ when `active === 'review'`.

**Change.**
- Keep one row. Only the title flexes, truncating with an ellipsis; the full title goes in its tooltip and accessible name.
- As space runs out, drop "120 lines" first, then the media badge. Never drop the status badge or JobPill.
- A labelled "More" menu, built on the `<details>` menu pattern in `nav/HeaderEnd.tsx`, holds Read, Follow along, Open folder (PC only), the source link or Add a source link, and Open in new window.
  - Each row shows its hint as text, not a hover-only `title` (§2.6).
  - Esc closes the menu and returns focus to More.
  - Rows are 44 px on touch.
- The stage tabs stay on their own row.
- On a phone, show ⋯ on Review too.
- The layout must not depend on a few px, so a wider font only truncates the title sooner.

**Accept when:**
- the strip is at most ~110 px at 1280 with the rail, in both styles and Larger text;
- a remote user sees no Open folder, and the menu is never empty;
- at 390 on Review, ⋯ is reachable and nothing scrolls sideways.

### 3. "Save & next" opens the next editor partly off-screen (small)

**Today.** Press Enter, type, Enter. The next editor's bottom lands at y=939 in an 800 px window and y=1197 in a 1080 px window, so its Save buttons are hidden. Focus does land in the new Translation box.

**Change.**
- When an editor opens, scroll so the whole row and its buttons sit between the bottom of the sticky chrome and the bottom of the viewport. If the row is taller, align its top under the chrome.
- Use the measured chrome height from `useLinesChrome.ts`, not a fixed number.
- No smooth scroll under reduced motion.
- Account for `--editbar-h` on phones.

**Accept when** the editor and its buttons are fully visible at 1280×800, 1920×1080 and 390×844.

### 4. The tools column is hard to scan (medium)

**Today.** At 307–381 px wide:
- the four tabs wrap 1 + 3 at every desktop width, so the active tab jumps rows (`frost.css` `flex-wrap: wrap`);
- "Change many lines" is 3,972 px tall: 11 stacked folds, with Voices open by default (`VoiceClonePanel.tsx`, `defaultOpen`);
- the 2×2 check buttons wrap: "Flag lines for a second look" takes 2 lines in Frost and 3 in Soft;
- the fold marker ▸ wraps onto its own line for long titles. The cause is `details.section > summary { flex-wrap: wrap }` in `index.css`, which every Section shares.

**Change.**
- **Tabs:** short visible labels "Problems 49 / Change / Records / Finish" on one row, 44 px tall. The full names stay as accessible names, and `?tools=` links and the old aliases keep working.
- **One tool open at a time,** using Section's `group` prop:
  - closed headings show title, count and a one-line summary;
  - Change is ordered by use, with Fix flagged lines staying first.
- **Voices** is closed on Review and stays open by default on the dub stage.
- **Checks** become 4 rows of "button | Bulk switch | (i)", each 44 px. When Bulk can't apply, its reason shows once above the list.
- **Fold marker:** keep it on the title's line. Check Settings and Diagnostics before and after, because the rule is shared.
- **Optional, owner to decide:** a "Hide tools" button that gives the lines the full width.

**Accept when:**
- the tabs sit on one row in both styles at all desktop widths;
- one tool is open at a time and every tool still opens;
- the check labels sit on one line at 307 px with Larger text.

### 5. A load error is off-screen (small)

**Today.** When the lines return a 500, `RetryBanner` / `ErrorBanner` render after the player and waveform (`LinesPanel.tsx`). At 1280×800 the user sees chips and an empty area.

**Change.** Render the banners directly under the toolbar, in this order: error, hidden-edit, status. Keep `role=alert` and don't move focus.

**Accept when** the banner is visible without scrolling at 1280×800 and 390×844.

### 6. The line row repeats its menu, and the menu is a modal (medium)

**Today.** The active row shows about 11 controls (Play, Edit details, Re-write, Why this?, Split…, Merge ↓, Wrong, Partly, Mark checked, Dismiss flag), and most also appear in the ⋯ sheet. On desktop, ⋯ opens a centred modal with about 15 items and Delete above Mark checked. Shortcut keys live only in `title=` tooltips.

**Change.**
- The row toolbar shows Play, Edit, Re-write, Mark checked and More. The rest move into More and keep their keys. "Split at word" sits beside Split….
- **⋯ on desktop:** an anchored menu (`role=menu`, arrow keys, Esc returns focus to ⋯) grouped Listen / Fix / Structure / Mark / Advanced, with Delete last behind its two-step confirm. Forms still open in the Sheet.
- **⋯ on phone:** the bottom sheet, ordered Mark checked, Mark wrong and Play first, Delete last.
- **Key hints** show as `<kbd>` on fine pointers, with `aria-keyshortcuts`. Don't add plain X; it already nudges the start.

This replaces a dialog with a menu, which counts as a structural change, so the owner approves it in the PR.

### 7. The Guided card's reason chip breaks per letter with Larger text (small)

**Today.** "Uncertain" stacks one letter per line at 1280 with the rail and Larger text, in Frost (3 lines) and Soft (4 lines). `.review-line-meta` is `nowrap` while `.review-queue-reason` may shrink to nothing (`review.css`).

**Change.** The chip doesn't shrink below its word width, or the meta row wraps at spaces.

**Accept when** the chip uses at most 2 lines in every text size, width and style, and no pill overlaps another.

### 8. Accessibility fixes (small)

- **Flag note contrast.** `.review-flag-note` measures 3.59–4.36:1 in Frost light, dark and sepia; Soft was fixed in #4083. Fix it at token level to at least 4.5:1, and check `.review-queue-reason` and `.review-queue-why` too.
- **Speaker-guess names.** axe flags `label-content-name-mismatch` on these buttons (`SpeakerGuesses.tsx`): the accessible name must start with the visible text. The same rule fires on `.jobs-menu-btn` and on Guided phone's More.
- **Phone targets.** In All tools at 390×844 about 14 targets are 32 px (`btn-sm`), plus the gap arrows (32 px wide) and the page input. Give them 44 px under `(pointer: coarse), (max-width: 640px)`.
- **Contrast test.** `frontend/e2e/theme-contrast.spec.ts` never opens Review; add Review with a flagged line on screen.

### 9. Four counts that sound alike (small; wording is the owner's)

One screen shows "Review · 14 flagged", "Need a look 38", "Look for problems 49" and "Unreviewed 88". Name each by what it counts, with help reachable by tap and keyboard, and update the user guide to match.

### 10. Phone Guided has no plain way to all lines (small)

On a phone the check queue shows one card. The only way to the full list is More → Search. Add "All lines (n)", and "Back to the check" when on All, as a 44 px row in the "Step 4 of 5 · Review" fold, without opening search.

## Overlaps between items

- Items 1, 3, 5 and 8 touch `LinesPanel.tsx`, the toolbar or its height. Whichever merges first, the others merge the base before auto-merge.
- Item 1's More menu and item 2's header menu should share one menu pattern.

## Finding things: Ctrl+K and a "How do I…" helper

- **Review tools in the palette.**
  - Add a group built from `REVIEW_TOOLS` (`reviewToolsTabs.ts`), plus a few fixed actions: Find and replace, Show flagged, Show waveform, Keyboard shortcuts.
  - Each entry links to `#/drama/<id>/review?tool=<id>`. A new `tool` route parameter, checked against `REVIEW_TOOLS`, calls the existing `showTool()` after mount, as `linkedCompare` does in `ReviewStage.tsx`. "Second look" then opens the flags tool.
  - In Guided, list only the `simple` tools.
  - Entries open and focus; they never start a job.
  - Small to medium.
- **"How do I…" as a palette mode, not a new page.**
  - Typing a question ranks tool and page entries first, then user-guide sections.
  - It needs an index of `docs/user-guide*.md` headings (file, anchor, one-line summary, keywords) built at compile time, plus a guard that every heading has an anchor. Matching uses the existing `filterEntries`; no language model.
  - The guide is not served in the app today, so it also needs a route or endpoint for the guide pages.
  - It never runs actions, never calls an engine with the user's keys, never sends titles, lines or paths anywhere, never shows PC-only entries to remote users, and answers only from the guide.
  - Don't reuse the removed Assistant's route or entry.
  - Medium to large.
