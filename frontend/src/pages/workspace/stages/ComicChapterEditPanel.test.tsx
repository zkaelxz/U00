import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it } from 'vitest'

import { resetPcModeForTests } from '../../../api/pcOnly'
import { ComicChapterEditPanel } from './ComicChapterEditPanel'

afterEach(() => resetPcModeForTests())

describe('Reorder or delete chapters', () => {
  it('is left out away from the PC', () => {
    resetPcModeForTests('remote')
    expect(renderToStaticMarkup(<ComicChapterEditPanel />)).toBe('')
  })

  it('starts closed on the PC', () => {
    resetPcModeForTests('local')
    const html = renderToStaticMarkup(<ComicChapterEditPanel />)
    expect(html).toContain('Reorder or delete chapters')
    expect(html).not.toContain('comic-chapter-edit')
  })
})
