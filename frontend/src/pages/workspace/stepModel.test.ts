import { describe, expect, it } from 'vitest'

import { checkActionLabel, focusStep, linesOpenOnAll, mainInStepsPanel, mainLinksHere, stepLinks, stepPlace, titleSteps, type StepKey, type StepLink } from './stepModel'

const states = (i: Parameters<typeof titleSteps>[0]) => titleSteps(i).map((s) => `${s.key}:${s.state}`)
const base = { audioReady: false, lineCount: 0, translatedCount: 0, exported: false }

describe('titleSteps', () => {
  it('names the steps by what each leaves behind, with Add folded into Words', () => {
    expect(titleSteps(base).map((s) => s.title)).toEqual(['Words', 'English', 'Checked', 'In Jellyfin'])
  })

  it('starts at Words when nothing is there yet, and stays there once there is audio and no lines', () => {
    expect(states(base)).toEqual(['words:current', 'english:todo', 'checked:todo', 'jellyfin:todo'])
    expect(states({ ...base, audioReady: true })).toEqual(['words:current', 'english:todo', 'checked:todo', 'jellyfin:todo'])
    expect(titleSteps(base)[0].note).toBe('Add audio, video or a transcript')
    expect(titleSteps({ ...base, audioReady: true })[0].note).toBe('Turn the speech into lines')
  })

  it('counts imported lines as words, and says how many lines are left to translate', () => {
    const s = titleSteps({ ...base, lineCount: 30 })
    expect(s.map((x) => x.state)).toEqual(['done', 'current', 'todo', 'todo'])
    expect(s[0].note).toBe('30 lines')
    expect(s[1].note).toBe('30 of 30 lines left')
    expect(titleSteps({ ...base, lineCount: 30, translatedCount: 12 })[1].note).toBe('18 of 30 lines left')
  })

  it('moves to Checked once every line has English, and Checked is done once nothing needs a look', () => {
    expect(states({ ...base, lineCount: 30, translatedCount: 30, riskCount: 3 })).toEqual(['words:done', 'english:done', 'checked:current', 'jellyfin:todo'])
    expect(states({ ...base, lineCount: 30, translatedCount: 30, riskCount: 0 })).toEqual(['words:done', 'english:done', 'checked:done', 'jellyfin:current'])
    expect(states({ ...base, lineCount: 30, translatedCount: 30, riskCount: 0, exported: true }).every((x) => x.endsWith(':done'))).toBe(true)
  })

  it('keeps Checked current on an exported title whose lines still need a look, with In Jellyfin done after it', () => {
    expect(states({ ...base, lineCount: 30, translatedCount: 30, riskCount: 9, exported: true })).toEqual(['words:done', 'english:done', 'checked:current', 'jellyfin:done'])
  })

  it('does not call Checked done while the check count is unknown', () => {
    expect(states({ ...base, lineCount: 30, translatedCount: 30, riskCount: null })[2]).toBe('checked:current')
    expect(states({ ...base, lineCount: 30, translatedCount: 30 })[2]).toBe('checked:current')
  })

  it('shows no current step and no notes until the line count is known', () => {
    const s = titleSteps({ ...base, lineCount: null })
    expect(s.every((x) => x.state === 'todo' && x.note === '')).toBe(true)
  })

  it('shows no current step and no notes on a title without lines until it is known whether media is attached', () => {
    const s = titleSteps({ ...base, audioReady: null })
    expect(s.every((x) => x.state === 'todo' && x.note === '')).toBe(true)
  })

  it('does not wait for the media answer once the title has lines', () => {
    expect(states({ ...base, audioReady: null, lineCount: 30 })).toEqual(['words:done', 'english:current', 'checked:todo', 'jellyfin:todo'])
  })

  it('says how many lines the check queue holds once it is known', () => {
    const note = (riskCount: number | null | undefined) => titleSteps({ ...base, lineCount: 30, translatedCount: 30, riskCount })[2].note
    expect(note(undefined)).toBe('Read and fix the lines')
    expect(note(null)).toBe('Read and fix the lines')
    expect(note(0)).toBe('Nothing needs a look')
    expect(note(1)).toBe('1 line needs a look')
    expect(note(3)).toBe('3 lines need a look')
  })

  it('says nothing needs a look only once every line has English; before that a zero count asks to read the lines', () => {
    const note = (lineCount: number, translatedCount: number, riskCount: number) => titleSteps({ ...base, lineCount, translatedCount, riskCount })[2].note
    expect(note(0, 0, 0)).toBe('Read and fix the lines')
    expect(note(24, 23, 0)).toBe('Read and fix the lines')
    expect(note(24, 23, 2)).toBe('2 lines need a look')
    expect(note(24, 24, 0)).toBe('Nothing needs a look')
  })
})

describe('checkActionLabel', () => {
  it('names the lines the button opens, and gives way to Export when nothing needs a look', () => {
    expect(checkActionLabel(null)).toBe('Check the lines')
    expect(checkActionLabel(1)).toBe('Check the line')
    expect(checkActionLabel(3)).toBe('Check the 3 lines')
    expect(checkActionLabel(0)).toBeNull()
  })
})

describe('stepPlace', () => {
  const steps = titleSteps({ audioReady: true, lineCount: 10, translatedCount: 10, exported: false, riskCount: 3 })

  it('numbers the step among however many steps there are', () => {
    expect(stepPlace(steps, 'checked')).toBe('Step 3 of 4 · Checked')
    expect(stepPlace(steps, 'words')).toBe('Step 1 of 4 · Words')
    expect(stepPlace(steps.filter((s) => s.key !== 'english'), 'checked')).toBe('Step 2 of 3 · Checked')
    expect(stepPlace([], 'checked')).toBeNull()
  })
})

describe('stepLinks', () => {
  const text = (l: StepLink) => `${l.word ? `${l.word} · ` : ''}${l.name}${l.note ? `, ${l.note}` : ''}`
  const texts = (i: Parameters<typeof stepLinks>[0], open: Parameters<typeof stepLinks>[1] = null) => stepLinks(i, open).map(text)
  const marked = (i: Parameters<typeof stepLinks>[0], open: Parameters<typeof stepLinks>[1] = null) => stepLinks(i, open).filter((l) => l.marked).map((l) => l.key)

  it('names a new title\'s steps: Now, Next, then the names alone', () => {
    expect(texts(base)).toEqual(['Now · Words', 'Next · English', 'Checked', 'In Jellyfin'])
  })

  it('shows only the four names while the progress is loading', () => {
    expect(texts({ ...base, lineCount: null, riskCount: 3 })).toEqual(['Words', 'English', 'Checked', 'In Jellyfin'])
    expect(marked({ ...base, lineCount: null })).toEqual([])
  })

  it('counts the lines once there are words, and the lines left to translate', () => {
    expect(texts({ ...base, audioReady: true, lineCount: 24, translatedCount: 23, riskCount: 3 })).toEqual([
      'Done · Words, 24 lines', 'Now · English, 1 of 24 left', 'Next · Checked', 'In Jellyfin',
    ])
    expect(texts({ ...base, lineCount: 1, translatedCount: 0 })[0]).toBe('Done · Words, 1 line')
  })

  it('names Checked with how many lines look fine once every line has English, as drawn', () => {
    expect(texts({ ...base, audioReady: true, lineCount: 50, translatedCount: 50, riskCount: 9 })).toEqual([
      'Done · Words, 50 lines', 'Done · English', 'Now · Checked 41 of 50', 'Next · In Jellyfin',
    ])
    expect(texts({ ...base, lineCount: 50, translatedCount: 50, riskCount: 9, exported: true })).toEqual([
      'Done · Words, 50 lines', 'Done · English', 'Now · Checked 41 of 50', 'Done · In Jellyfin',
    ])
  })

  it('counts nothing on Checked while the check count is unknown or some lines have no English', () => {
    expect(texts({ ...base, lineCount: 24, translatedCount: 24, riskCount: null })[2]).toBe('Now · Checked')
    expect(texts({ ...base, lineCount: 24, translatedCount: 24 })[2]).toBe('Now · Checked')
    expect(texts({ ...base, lineCount: 24, translatedCount: 23, riskCount: 2 })[2]).toBe('Next · Checked')
  })

  it('marks every step done once checked and exported, Words still with its line count', () => {
    expect(texts({ ...base, audioReady: true, lineCount: 24, translatedCount: 24, exported: true, riskCount: 0 })).toEqual([
      'Done · Words, 24 lines', 'Done · English', 'Done · Checked 24 of 24', 'Done · In Jellyfin',
    ])
  })

  it('never puts a note on Checked or In Jellyfin', () => {
    for (const i of [base, { ...base, lineCount: 24, translatedCount: 24, riskCount: 2 }, { ...base, lineCount: 24, translatedCount: 24, exported: true }]) {
      const links = stepLinks(i)
      expect(links[2].note).toBeNull()
      expect(links[3].note).toBeNull()
    }
  })

  it('keeps the longer notes as each step\'s tooltip', () => {
    const tips = stepLinks({ ...base, lineCount: 24, translatedCount: 24, riskCount: 3 }).map((l) => l.tip)
    expect(tips).toEqual(['24 lines', 'Every line has English', '3 lines need a look', 'Export for Jellyfin, or as SRT, VTT, ASS or video'])
    expect(stepLinks(base)[0].tip).toBe('Add audio, video or a transcript')
  })

  it('marks the step whose page is open, else the current one, else the last once every step is done', () => {
    const i = { ...base, lineCount: 24, translatedCount: 24, riskCount: 3 }
    expect(marked(i, 'checked')).toEqual(['checked'])
    expect(marked(i, 'english')).toEqual(['english'])
    expect(marked(i)).toEqual(['checked'])
    expect(marked({ ...i, riskCount: 0, exported: true })).toEqual(['jellyfin'])
    expect(focusStep(titleSteps({ ...i, riskCount: 0, exported: true }), null)).toBe('jellyfin')
    expect(focusStep(titleSteps({ ...base, lineCount: null }), null)).toBeNull()
    expect(focusStep(titleSteps({ ...base, lineCount: null }), 'english')).toBe('english')
  })
})

describe('mainInStepsPanel', () => {
  const keys: StepKey[] = ['words', 'english', 'checked', 'jellyfin']
  it('on Review, puts the main button in the steps panel; on the other stage pages, never', () => {
    expect(mainInStepsPanel('checked', 3)).toBe(true)
    expect(keys.filter((open) => mainInStepsPanel(open, 3))).toEqual(['checked'])
    expect(mainInStepsPanel(null, 3)).toBe(false)
  })
  it('keeps it under the header when nothing needs a look, and treats an unknown count as something may', () => {
    expect(mainInStepsPanel('checked', 0)).toBe(false)
    expect(mainInStepsPanel('checked', null)).toBe(true)
  })
})

describe('mainLinksHere', () => {
  it('is true only on the current step\'s own page, except Checked and the one-button run', () => {
    expect(mainLinksHere('english', 'english', false)).toBe(true)
    expect(mainLinksHere('jellyfin', 'english', false)).toBe(false)
    expect(mainLinksHere(null, 'english', false)).toBe(false)
    expect(mainLinksHere('checked', 'checked', false)).toBe(false)
    expect(mainLinksHere('words', 'words', true)).toBe(false)
  })
})

describe('linesOpenOnAll', () => {
  const at = (translated: number, risk: number | null = 3) => ({ audioReady: true, lineCount: 24, translatedCount: translated, exported: false, riskCount: risk })
  it('is true on the title page while some lines have no English (the English step)', () => {
    expect(linesOpenOnAll(true, at(23))).toBe(true)
    expect(linesOpenOnAll(true, at(0))).toBe(true)
  })
  it('is false once every line is translated, while the count is unknown, and on Review', () => {
    expect(linesOpenOnAll(true, at(24))).toBe(false)
    expect(linesOpenOnAll(true, { ...at(0), lineCount: null })).toBe(false)
    expect(linesOpenOnAll(false, at(23))).toBe(false)
  })
})
