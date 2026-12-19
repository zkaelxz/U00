// Re-align words for the selection bar: why it can't run on the ticked lines, and starting its job.
import { useCallback } from 'react'

import { startRealignWords } from '../../../../api/review'
import { useJobs } from '../../../../hooks/useJobs'
import { useReadiness } from '../../../../hooks/useReadiness'
import type { SetupReadiness } from '../../../../types/setup'
import { realignNeed } from '../../../readiness/needs'

// services/realign_words_service.MAX_LINES
export const REALIGN_WORDS_MAX_LINES = 200

// Why Re-align words can't run with `count` lines ticked, or null.
export function realignWordsReason(count: number, hasAudio: boolean, readiness: SetupReadiness | null): string | null {
  if (!hasAudio) return 'This title has no audio to align against.'
  // The same packages as Realign long segments, in the same words.
  const need = realignNeed(readiness)
  if (need) return `Needs torch, torchaudio and uroman (missing: ${need.packages.join(', ')}). Install them in Diagnostics.`
  if (count < 1) return 'Tick at least one line.'
  return count > REALIGN_WORDS_MAX_LINES
    ? `${count} lines ticked; re-aligning takes up to ${REALIGN_WORDS_MAX_LINES} at a time. Untick some and run it in parts.`
    : null
}

export function realignStartedText(count: number): string {
  return `Re-aligning the words of ${count} line${count === 1 ? '' : 's'}. Jobs shows the progress.`
}

export function useRealignWords(dramaId: number, hasAudio: boolean, notify: (message: string) => void) {
  const { readiness } = useReadiness()
  const { reload } = useJobs()
  const realignWordsProblem = useCallback((count: number) => realignWordsReason(count, hasAudio, readiness), [hasAudio, readiness])
  const realignWords = useCallback(
    async (lineIds: number[]): Promise<boolean> => {
      try {
        await startRealignWords(dramaId, lineIds)
      } catch (e) {
        notify(e instanceof Error ? e.message : 'Couldn’t start re-aligning the words.')
        return false
      }
      notify(realignStartedText(lineIds.length))
      // The job list drives Review's "a job is running" state, whose end reloads the lines and the waveform's words.
      reload()
      return true
    },
    [dramaId, notify, reload],
  )
  return { realignWordsProblem, realignWords }
}
