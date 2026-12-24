import { useEffect, useState } from 'react'

import { SAVE_JOB_ID, startChapterSave } from '../../api/sourcesImport'
import { useLatest } from '../../hooks/useLatest'
import type { ChapterSaveResult } from '../../types/sourcesImport'
import { useSourcesJob } from './useSourcesJob'

// The two blocks of ChapterSave.tsx: the ticked chapters, and the ones that keep failing.
type Block = 'chosen' | 'failing'

/** One series' saves as CBZ, shared by both blocks as only one save runs at a time.
 * `onEnded`: a save started here has finished or failed. */
export function useSaveRun(source: string, seriesId: string, enabled: boolean, onEnded: () => void) {
  const job = useSourcesJob<ChapterSaveResult>(enabled ? SAVE_JOB_ID : null, { reattachOn409: false })
  const [block, setBlock] = useState<Block>('chosen')
  const result = job.startedHere && job.status === 'done' && job.result?.kind === 'chapter_save' ? job.result : null
  const failed = job.startedHere && job.status === 'error' ? job.error : null
  const ended = !!result || !!failed
  const tellEnded = useLatest(onEnded)
  useEffect(() => {
    if (ended) tellEnded.current()
  }, [ended, tellEnded])
  const save = (by: Block, ids: string[]) => {
    setBlock(by)
    job.start(() => startChapterSave(source, { series_id: seriesId, chapter_ids: ids }))
  }
  const running = job.startedHere && job.status === 'running'
  // Whether a block has a run of its own to show, which it does also with nothing left to save or retry.
  const shows = (by: Block) => block === by && (running || ended)
  return { job, block, running, result, failed, save, shows }
}

export type SaveRun = ReturnType<typeof useSaveRun>
