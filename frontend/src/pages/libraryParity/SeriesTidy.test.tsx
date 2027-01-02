import { describe, expect, it } from 'vitest'

import type { SeriesTidyItem } from '../../api/series'
import { outcomeText } from './seriesTidyText'

const item = (over: Partial<SeriesTidyItem>): SeriesTidyItem => ({
  series_id: 1, name: 'Sample Work', title_id: 2, title: 'Sample Work', media_type: 'manhua',
  outcome: 'remove', glossary_terms: 0, characters: 0, pre_ticked: true, ...over,
})

describe('SeriesTidy outcomes', () => {
  it('says plainly that an empty series is removed', () => {
    expect(outcomeText(item({}))).toBe('Nothing saved, series removed')
  })

  it('says names and characters stay with the title, with what is saved', () => {
    expect(outcomeText(item({ outcome: 'keep', glossary_terms: 1, characters: 3 })))
      .toBe('Names and characters stay with the title (1 term, 3 characters)')
    expect(outcomeText(item({ outcome: 'keep' }))).toBe('Names and characters stay with the title')
  })
})
