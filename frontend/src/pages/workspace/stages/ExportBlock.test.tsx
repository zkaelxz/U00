import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ExportBlock } from './ExportBlock'
import { ExportChoices } from './ShownExportBlocks'

vi.mock('../StageContext', () => ({
  useStage: () => ({ drama: { media_type: 'video', content_mode: null } }),
}))

function viewport(phone: boolean) {
  vi.stubGlobal('window', { matchMedia: () => ({ matches: phone }) })
}
afterEach(() => vi.unstubAllGlobals())

const guided = () =>
  renderToStaticMarkup(
    <ExportChoices.Provider value={{ main: 'softsub_video' }}>
      <ExportBlock id="softsub_video" opening>main body</ExportBlock>
      <ExportBlock id="subtitles" opening={false} hint="SRT, VTT, LRC or ASS">other body</ExportBlock>
    </ExportChoices.Provider>,
  )

describe('Guided Export on a phone', () => {
  it('folds the second choice under a row instead of stacking a second full card', () => {
    viewport(true)
    const html = guided()
    expect(html).toContain('export-choice-main')
    expect(html.match(/export-choice"/g) ?? []).toHaveLength(0)
    expect(html).toContain('<details')
    expect(html).toContain('SRT, VTT, LRC or ASS')
  })

  it('keeps both choices as open cards on a wide screen', () => {
    viewport(false)
    const html = guided()
    expect(html).not.toContain('<details')
    expect(html.match(/export-choice/g)!.length).toBeGreaterThan(2)
  })
})
