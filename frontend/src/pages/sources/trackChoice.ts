// What Track does for each choice in its sheet. No React here, so it is unit-tested in trackChoice.test.ts.
import { setTrackedAutoImport, setTrackedSave } from '../../api/sources'
import { trackSeries } from '../../api/sourcesImport'
import type { TrackedSeries } from '../../types/sources'

export type TrackChoice = 'tell' | 'save'

/**
 * Each call answers with the whole tracked list, so the last answer is the one that stands. Once the track itself
 * succeeded the series is tracked on the server, so a later step that fails (someone else already saves it as CBZ)
 * comes back as `afterError` beside that list instead of hiding that the track worked.
 */
export async function trackWith(
  source: string, seriesId: string, dramaId: number | null, choice: TrackChoice,
): Promise<{ list: TrackedSeries[]; afterError: unknown }> {
  let list = await trackSeries(source, seriesId, dramaId)
  try {
    // A series tracked into a title downloads its new chapters by default; the switch on its page turns that off.
    if (dramaId) list = await setTrackedAutoImport(source, seriesId, true)
    const row = list.find((t) => t.source === source && t.series_id === seriesId)
    if (choice === 'save' && !row?.save_cbz) list = await setTrackedSave(source, seriesId, true)
  } catch (e) {
    return { list, afterError: e }
  }
  return { list, afterError: null }
}
