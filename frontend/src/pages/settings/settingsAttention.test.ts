import { describe, expect, it } from 'vitest'

import { attentionByTab } from './settingsAttention'

describe('attentionByTab', () => {
  it('counts each card on the section that holds it, and adds up two on one section', () => {
    expect(attentionByTab({ spending: 1, updates: 1, limits: 1, 'ollama-key': 1, performance: 1 })).toEqual({
      costs: 1, updates: 1, account: 2, transcription: 1,
    })
  })

  it('leaves out a section with nothing to look at, and a card that is on none', () => {
    expect(attentionByTab({ spending: 0, updates: 1, 'not-a-card': 3 })).toEqual({ updates: 1 })
    expect(attentionByTab({})).toEqual({})
  })
})
