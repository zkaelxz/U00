import { describe, expect, it } from 'vitest'

import { formatDocumentTitle, pageHeading } from './documentTitle'

describe('formatDocumentTitle', () => {
  it('puts the page first and the app name last', () => {
    expect(formatDocumentTitle('Settings')).toBe('Settings · Baihe Studio')
    expect(formatDocumentTitle('  Signal \n ')).toBe('Signal · Baihe Studio')
  })

  it('is just the app name when there is no page heading', () => {
    expect(formatDocumentTitle(null)).toBe('Baihe Studio')
    expect(formatDocumentTitle('')).toBe('Baihe Studio')
    expect(formatDocumentTitle('Baihe Studio')).toBe('Baihe Studio')
  })
})

describe('pageHeading', () => {
  it('reads the page name back out of the tab title, or nothing when the tab shows only the app', () => {
    expect(pageHeading(formatDocumentTitle('Jobs'))).toBe('Jobs')
    expect(pageHeading(formatDocumentTitle(null))).toBe('')
  })
})
