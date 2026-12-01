import { describe, expect, it } from 'vitest'

import { aboutFields } from './useAddToLibrary'

describe('aboutFields', () => {
  it('sends the summary and the genres as comma-separated tags', () => {
    expect(aboutFields({ description: ' A long walk. ', genres: ['Action', ' Drama '] })).toEqual({
      summary: 'A long walk.',
      custom_tags: 'Action, Drama',
    })
  })

  it('leaves out what the site did not give, and keeps a comma inside a genre from splitting it', () => {
    expect(aboutFields(undefined)).toEqual({})
    expect(aboutFields({ description: null, genres: ['Sci-fi, Space'] })).toEqual({ custom_tags: 'Sci-fi  Space' })
  })

  it('stays under the server limits', () => {
    const out = aboutFields({ description: 'x'.repeat(6000), genres: ['g'.repeat(3000)] })
    expect(out.summary).toHaveLength(5000)
    expect(out.custom_tags).toHaveLength(2000)
  })
})
