import { describe, expect, it } from 'vitest'

import { GLOSSARY_TABS, emptyTabText, glossaryTabFrom, instructionsSummary, isGlossaryTab, replacementsSummary } from './glossaryTabs'

describe('glossary tabs', () => {
  it('has one level of four tabs in the agreed order', () => {
    expect(GLOSSARY_TABS.map((t) => t.label)).toEqual(['Terms', 'Find terms', 'Names', 'Re-translate'])
  })

  it('opens a tab that became a fold where its folds went', () => {
    expect(glossaryTabFrom('packs')).toBe('find')
    expect(glossaryTabFrom('instructions')).toBe('terms')
    expect(glossaryTabFrom('replacements')).toBe('terms')
    expect(glossaryTabFrom('names')).toBe('names')
    expect(glossaryTabFrom('nope')).toBeNull()
    expect(glossaryTabFrom('toString')).toBeNull()
    expect(glossaryTabFrom(null)).toBeNull()
  })

  it('counts word replacements for the closed fold', () => {
    expect(replacementsSummary(null)).toBeUndefined()
    expect(replacementsSummary(0)).toBe('None yet')
    expect(replacementsSummary(1)).toBe('1 replacement')
    expect(replacementsSummary(3)).toBe('3 replacements')
  })

  it('knows its own ids', () => {
    expect(isGlossaryTab('names')).toBe(true)
    expect(isGlossaryTab('settings')).toBe(false)
    expect(isGlossaryTab(null)).toBe(false)
  })

  it('says whether instructions are set, with a character count', () => {
    expect(instructionsSummary('')).toBe('not set')
    expect(instructionsSummary('   \n')).toBe('not set')
    expect(instructionsSummary('Keep honorifics')).toBe('set, 15 characters')
    expect(instructionsSummary('x')).toBe('set, 1 character')
  })

  it('gives an empty-state message only where a tab has nothing to show', () => {
    expect(emptyTabText('retranslate', { hasSeries: false })).toMatch(/series/)
    expect(emptyTabText('retranslate', { hasSeries: true })).toBeNull()
    for (const tab of ['terms', 'find', 'names'] as const) expect(emptyTabText(tab, { hasSeries: false })).toBeNull()
  })
})
