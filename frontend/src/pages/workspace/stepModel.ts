/*
 * The steps an audio or video title goes through, named by what each leaves behind (Words, English, Checked, In Jellyfin),
 * with where it stands in each. The first step not yet done is the current one; a later one can already be done (a title
 * exported before every line was checked). Checked is done once nothing in the check queue needs a look, In Jellyfin once
 * the title is exported.
 */
export type StepKey = 'words' | 'english' | 'checked' | 'jellyfin'
export type StepState = 'done' | 'current' | 'todo'

export interface StepInput {
  /** Null until the media answer arrives. */
  audioReady: boolean | null
  /** Null until the progress answer arrives. */
  lineCount: number | null
  translatedCount: number
  exported: boolean
  /** Lines the check queue lists (the Review risk view); null until known or when it can't be read. */
  riskCount?: number | null
}

export interface Step {
  key: StepKey
  title: string
  note: string
  state: StepState
}

export function titleSteps(i: StepInput): Step[] {
  const lines = i.lineCount ?? 0
  // With lines, the media is plainly there, so only a title without lines waits for the media answer.
  const known = i.lineCount !== null && (i.audioReady !== null || lines > 0)
  const allTranslated = lines > 0 && i.translatedCount >= lines
  const left = lines - i.translatedCount
  const risk = i.riskCount ?? null
  const rows: { key: StepKey; title: string; note: string; done: boolean }[] = [
    {
      key: 'words', title: 'Words', done: lines > 0,
      note: lines > 0 ? `${lines} line${lines === 1 ? '' : 's'}` : i.audioReady ? 'Turn the speech into lines' : 'Add audio, video or a transcript',
    },
    {
      key: 'english', title: 'English', done: allTranslated,
      note: lines === 0 ? 'Needs lines first' : allTranslated ? 'Every line has English' : `${left} of ${lines} line${lines === 1 ? '' : 's'} left`,
    },
    // A count of zero says nothing has been looked at until every line has English.
    { key: 'checked', title: 'Checked', done: allTranslated && risk === 0, note: checkNote(risk, allTranslated) },
    { key: 'jellyfin', title: 'In Jellyfin', done: i.exported, note: 'Export for Jellyfin, or as SRT, VTT, ASS or video' },
  ]
  if (!known) return rows.map((r) => ({ key: r.key, title: r.title, note: '', state: 'todo' as const }))
  const current = rows.findIndex((r) => !r.done)
  return rows.map((r, n) => ({ key: r.key, title: r.title, note: r.note, state: r.done ? 'done' : n === current ? 'current' : 'todo' }))
}

function checkNote(risk: number | null, reached: boolean): string {
  if (risk === null || (risk === 0 && !reached)) return 'Read and fix the lines'
  if (risk === 0) return 'Nothing needs a look'
  return risk === 1 ? '1 line needs a look' : `${risk} lines need a look`
}

/** The Check step's main button, which names the lines it opens; null when nothing needs a look and Export comes next. */
export function checkActionLabel(risk: number | null): string | null {
  if (risk === 0) return null
  if (risk === null) return 'Check the lines'
  return risk === 1 ? 'Check the line' : `Check the ${risk} lines`
}

/** "Step 3 of 4 · Checked": where `key` sits among the steps, for the phone's one button that opens the steps. */
export function stepPlace(steps: Step[], key: StepKey): string | null {
  const at = steps.findIndex((s) => s.key === key)
  return at === -1 ? null : `Step ${at + 1} of ${steps.length} · ${steps[at].title}`
}

/**
 * The step to mark: the one whose page is open, else the current one; once every step is done, the last.
 * Null while the progress is loading and no step's page is open, so nothing is marked that may be wrong.
 */
export function focusStep(steps: Step[], open: StepKey | null): StepKey | null {
  if (open) return open
  const current = steps.find((s) => s.state === 'current')
  if (current) return current.key
  return steps.length > 0 && steps.every((s) => s.state === 'done') ? steps[steps.length - 1].key : null
}

/**
 * On a phone, whether the main button sits in the panel the steps button opens rather than under the header: on Review the
 * check card comes first. Only while there may be a card (`riskCount` not 0, unknown included): with none the button is
 * Export, and hidden it would leave a person who has finished checking with nothing on screen saying what comes next.
 */
export function mainInStepsPanel(openStep: StepKey | null, riskCount: number | null): boolean {
  return riskCount !== 0 && openStep === 'checked'
}

/**
 * Whether the main button would only link to the step page already open, which shows that step's own button: two
 * identical primaries, one doing nothing. Checked is the exception, as its button opens the check queue in place, and so is
 * the one-button run (audio attached on Words, or a run under way): it is not a link, and a stopped run's Continue and
 * See details live on it.
 */
export function mainLinksHere(openStep: StepKey | null, current: StepKey | null, mainIsRun: boolean): boolean {
  return !mainIsRun && openStep !== null && openStep === current && current !== 'checked'
}

/** Whether the title page opens the lines on All: on the English step some lines have no English, and the check queue never lists those. */
export const linesOpenOnAll = (titlePage: boolean, i: StepInput): boolean =>
  titlePage && titleSteps(i).find((s) => s.state === 'current')?.key === 'english'

export type StepWord = 'Done' | 'Now' | 'Next'

export interface StepLink {
  key: StepKey
  state: StepState
  /** Null for the steps after Next, and for every step while the progress is loading. */
  word: StepWord | null
  name: string
  /** Read after a comma, so it is shorter than the step's tooltip. */
  note: string | null
  /** The longer guidance the step tiles used to show, kept as the link's tooltip so none of it is lost. */
  tip: string
  marked: boolean
}

/**
 * The one-line step links: "Done · Words, 24 lines", "Now · English, 3 of 24 left", "Now · Checked 21 of 24",
 * "Next · In Jellyfin". Checked carries its count in its name once every line has English, as the check queue counts them.
 */
export function stepLinks(i: StepInput, open: StepKey | null = null): StepLink[] {
  const steps = titleSteps(i)
  const marked = focusStep(steps, open)
  const at = steps.findIndex((s) => s.state === 'current')
  const lines = i.lineCount ?? 0
  const left = lines - i.translatedCount
  const risk = i.riskCount ?? null
  const counted = i.lineCount !== null && lines > 0 && left <= 0 && risk !== null
  const name = (s: Step): string => (s.key === 'checked' && counted ? `Checked ${Math.max(0, lines - (risk ?? 0))} of ${lines}` : s.title)
  const shortNote = (s: Step): string | null => {
    if (i.lineCount === null) return null
    if (s.key === 'words' && s.state === 'done') return `${lines} ${lines === 1 ? 'line' : 'lines'}`
    if (s.key === 'english' && lines > 0 && left > 0) return `${left} of ${lines} left`
    return null
  }
  return steps.map((s, n) => ({
    key: s.key,
    state: s.state,
    word: s.state === 'done' ? 'Done' : s.state === 'current' ? 'Now' : at !== -1 && n === at + 1 ? 'Next' : null,
    name: name(s),
    note: shortNote(s),
    tip: s.note,
    marked: s.key === marked,
  }))
}
