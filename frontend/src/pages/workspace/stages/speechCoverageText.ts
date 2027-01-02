import { failedWithLogHint } from '../../../components/errorMessages'
import { formatElapsed } from './autotuneGlossary'
import type { RawStatus, SpeechCoverageReport } from '../../../types/speechCoverage'

export const DEFAULT_MIN_GAP_SECONDS = 2

// Where the audio can start playing: a moment before the gap so its first word is heard.
export const PLAY_LEAD_SECONDS = 0.5

const FILTER_NAME: Record<string, string> = {
  repeat: 'the repeat filter (a line looped many times)',
  stock_phrase: 'the credit-phrase filter',
  invented_list: 'the invented-list filter',
}

export const SPARSE_LINES_HELP =
  'Speech is heard, but one line of 6 s or more with under 1.5 characters a second covers it, so it is not a gap. Singing shows up here too.'

export function rawStatusText(status: RawStatus, filterReasons: readonly string[] = []): string {
  if (status === 'lost_after') return 'Whisper produced text here but it was lost afterwards'
  if (status === 'filtered') {
    const names = filterReasons.map((r) => FILTER_NAME[r] ?? 'a filter')
    return `Whisper wrote text here; ${names.length ? names.join(' and ') : 'a filter'} removed it`
  }
  if (status === 'none') return 'Whisper produced nothing here'
  return 'No raw transcript to compare with'
}

export function gapRange(start: number, end: number): string {
  return `${formatElapsed(start)}–${formatElapsed(end)}`
}

export function coverageSummary(report: SpeechCoverageReport): string {
  if (report.failed_reason) return 'check failed'
  if (report.covered_percent === null) return 'no speech found'
  return `${report.covered_percent}% of speech covered · ${report.gaps_total} gap${report.gaps_total === 1 ? '' : 's'}`
}

export function coverageTotals(report: SpeechCoverageReport): string {
  const speech = report.speech_seconds ?? 0
  const covered = report.covered_seconds ?? 0
  if (!speech) return 'No speech was found in the audio.'
  return `${formatElapsed(covered)} of ${formatElapsed(speech)} of speech has a line (${report.covered_percent}%).`
}

export function coverageBlocker(hasAudio: boolean, busy: boolean): string | null {
  if (busy) return 'Wait for the running job to finish.'
  if (!hasAudio) return 'Still needed: audio on this title.'
  return null
}

export function failedText(report: SpeechCoverageReport): string {
  if (report.failed_reason === 'unreadable') return "The audio's length couldn't be read, so it wasn't checked."
  if (report.failed_reason === 'decode') return 'The audio could not be decoded for the check.'
  return failedWithLogHint('The check failed.')
}
