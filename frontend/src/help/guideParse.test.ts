import { describe, expect, it } from 'vitest'

import { guideIndex } from './guide'
import { GUIDE_ID, GUIDE_ID_MAX, parseGuide, questionWords, searchGuide } from './guideParse'
import { parseBlocks, parseInline } from './guideBlocks'
import { HELP_MAP } from './helpTargets'

const SAMPLE = [
  '# User guide: sample',
  '',
  'Intro.',
  '',
  '## Install',
  '',
  '```bash',
  '# Windows: not a heading',
  '```',
  '',
  '- **Portable mode.** Keeps data beside the app.',
  '  More about it.',
  '- **Updates** arrive by themselves.',
  '',
  'A wrapped paragraph that mentions',
  '**Finish** at the start of a line.',
  '',
  '**Open folder** shows the files.',
  '',
  '- a list under the paragraph label',
  '',
  'Plain paragraph.',
  '',
  '### Install',
].join('\n')

describe('parseGuide', () => {
  const index = parseGuide({ 'docs/user-guide-sample.md': SAMPLE })

  it('does not read a # inside a code fence as a heading', () => {
    expect(index.sections.map((s) => s.title)).toEqual(['User guide: sample', 'Install', 'Install'])
  })

  it('gives each section a file-plus-slug id, numbering a repeated heading', () => {
    expect(index.sections.map((s) => s.id)).toEqual(['sample/user-guide-sample', 'sample/install', 'sample/install-2'])
    expect(index.sections.map((s) => s.parent)).toEqual([null, 'sample/user-guide-sample', 'sample/install'])
  })

  it('makes a topic of each paragraph or list item that opens with a bold label, not of a wrapped line', () => {
    const install = index.byId.get('sample/install')!.section
    expect(install.topics.map((t) => t.id)).toEqual(['sample/install/portable-mode', 'sample/install/updates', 'sample/install/open-folder'])
    const [portable, , folder] = install.topics
    expect(install.lines.slice(portable.start, portable.end)).toEqual(['- **Portable mode.** Keeps data beside the app.', '  More about it.'])
    // A paragraph label keeps the list under it and stops at the next paragraph.
    expect(install.lines.slice(folder.start, folder.end)).toEqual(['**Open folder** shows the files.', '', '- a list under the paragraph label'])
  })

  it('puts the hub page first whatever the file names sort to', () => {
    const two = parseGuide({ 'user-guide-library.md': '# Library', 'user-guide.md': '# Hub' })
    expect(two.sections.map((s) => s.id)).toEqual(['guide/hub', 'library/library'])
  })
})

describe('the shipped guide', () => {
  const index = guideIndex()

  it('has all five files, with ids a link can carry', () => {
    expect(new Set(index.sections.map((s) => s.file))).toEqual(new Set(['guide', 'library', 'operations', 'setup', 'subtitles']))
    for (const id of index.byId.keys()) {
      expect(id, id).toMatch(GUIDE_ID)
      expect(id.length, id).toBeLessThanOrEqual(GUIDE_ID_MAX)
    }
  })

  it('skips the bash comment in the setup file', () => {
    expect(index.sections.filter((s) => s.title.startsWith('Windows:'))).toEqual([])
  })

  // A renamed heading or label changes its id: rename it back, or move the map entry to the new id.
  it('still has every id the screen map names', () => {
    expect(Object.keys(HELP_MAP).filter((id) => !index.byId.has(id))).toEqual([])
  })

  it('answers a question by its subject words', () => {
    expect(questionWords('How do I back up the library?')).toEqual(['back', 'up', 'library'])
    expect(searchGuide(index, 'where is the job queue')[0].id).toBe('operations/the-job-queue')
    expect(searchGuide(index, 'how do I')).toEqual([])
    expect(searchGuide(index, 'zzzz no such words')).toEqual([])
  })

  it('finds a singular label from a plural word, and leaves out what the caller hides', () => {
    expect(searchGuide(index, 'blocked phrase').map((h) => h.id)).toContain('subtitles/transcription-accuracy/blocked-phrases')
    const hits = searchGuide(index, 'portable mode', (id) => !id.startsWith('setup/'))
    expect(hits.filter((h) => h.id.startsWith('setup/'))).toEqual([])
  })
})

describe('guide text', () => {
  it('parses paragraphs, nested lists, code and tables, and drops pictures', () => {
    const blocks = parseBlocks([
      'One line', 'wrapped.', '', '![A picture](images/x.png)', '',
      '1. First', '   - nested **item**', '     continued', '2. Second', '',
      '```', 'code <b>', '```', '', '| A | B |', '|---|---|', '| 1 | 2 |',
    ])
    expect(blocks).toEqual([
      { kind: 'paragraph', text: 'One line wrapped.' },
      { kind: 'list', ordered: true, start: 1, items: [
        [{ kind: 'paragraph', text: 'First' }, { kind: 'list', ordered: false, start: 1, items: [[{ kind: 'paragraph', text: 'nested **item** continued' }]] }],
        [{ kind: 'paragraph', text: 'Second' }],
      ] },
      { kind: 'code', text: 'code <b>' },
      { kind: 'table', head: ['A', 'B'], rows: [['1', '2']] },
    ])
  })

  it('keeps only links the caller allows, as text otherwise', () => {
    const link = (target: string) => (target === 'user-guide.md' ? '#/help' : null)
    expect(parseInline('See **the `x` key**, [hub](user-guide.md), [other](https://example.com/a) and <https://example.com/b>.', link)).toEqual([
      { kind: 'text', text: 'See ' },
      { kind: 'bold', children: [{ kind: 'text', text: 'the ' }, { kind: 'code', text: 'x' }, { kind: 'text', text: ' key' }] },
      { kind: 'text', text: ', ' },
      { kind: 'link', href: '#/help', children: [{ kind: 'text', text: 'hub' }] },
      { kind: 'text', text: ', ' },
      { kind: 'text', text: 'other' },
      { kind: 'text', text: ' and ' },
      { kind: 'text', text: 'https://example.com/b' },
      { kind: 'text', text: '.' },
    ])
  })
})
