import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { resetPcModeForTests } from '../../../api/pcOnly'
import { NovelPanel } from './NovelPanel'

let language = 'zh'
vi.mock('../StageContext', () => ({
  useStage: () => ({ dramaId: 7, drama: { source_language: language }, refetchDrama: () => {} }),
}))
vi.mock('../../../api/workspace', async (orig) => ({
  ...(await orig<object>()),
  getNovelStatus: vi.fn(() => new Promise(() => {})),
}))
vi.mock('../../../api/novelFiles', async (orig) => ({
  ...(await orig<object>()),
  getRawNovel: vi.fn(() => new Promise(() => {})),
}))

const render = () => renderToStaticMarkup(<NovelPanel kind="comic" />)

afterEach(() => resetPcModeForTests())

describe('the OCR engine picker away from the PC', () => {
  it('offers Tesseract and its path on the PC', () => {
    resetPcModeForTests('local')
    language = 'zh'
    const html = render()
    expect(html).toContain('Tesseract')
    expect(html).toContain('Tesseract path')
  })

  it('drops Tesseract and its path on a phone', () => {
    resetPcModeForTests('remote')
    language = 'zh'
    const html = render()
    expect(html).toContain('PaddleOCR')
    expect(html).not.toContain('Tesseract')
  })

  it('says it runs on the PC when Tesseract was the only engine', () => {
    resetPcModeForTests('remote')
    language = 'ko'
    const html = render()
    expect(html).toContain('runs on the main PC')
    expect(html).not.toContain('Extract text from images')
  })
})
