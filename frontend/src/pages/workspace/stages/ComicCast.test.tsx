import { renderToStaticMarkup } from 'react-dom/server'
import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest'

import type { DramaDetail } from '../../../api/types'
import type { SeriesCharacter } from '../../../types/autotuneGlossary'
import { StageContext } from '../StageContext'

const state = { pc: 'local' as 'local' | 'remote' | 'unknown' }
vi.mock('../../../hooks/usePcOnly', () => ({ usePcOnly: () => state.pc }))

import { CastPicture, CastPictureDialog } from './CastPicture'
import { CharactersPanel } from './CharactersPanel'

const tab = (drama: Partial<DramaDetail>) => renderToStaticMarkup(
  <StageContext.Provider value={{ dramaId: 4, drama: { title_en: 'Harbour Lights', ...drama } as DramaDetail, refetchDrama: () => {}, onJobDone: () => {}, simple: false }}>
    <CharactersPanel defaultOpen />
  </StageContext.Provider>,
)
beforeAll(() => {
  // The panel reads the address for a ?focus= link.
  vi.stubGlobal('window', { location: { hash: '#/drama/4/translate?tab=characters', pathname: '/', search: '' } })
})
afterAll(() => vi.unstubAllGlobals())

const mira: SeriesCharacter = { id: 11, character_name: 'Mira', aliases: '米拉', notes: '', pronouns: 'she/her', picture_version: '' }

describe('the Characters tab of a comic', () => {
  it('asks for a series first when the comic has none', () => {
    const html = tab({ media_type: 'manhua', series_id: null })
    expect(html).toContain('A cast belongs to a series')
    expect(html).toContain('Create series “Harbour Lights”')
    expect(html).not.toContain('Terms belong to a series')
  })

  it('is the cast alone, with no table of speakers', () => {
    const html = tab({ media_type: 'manga', series_id: 7 })
    expect(html).toContain('aria-label="Loading the cast"')
    expect(html).not.toContain('Characters')
  })

  it('leaves other titles as they were', () => {
    const html = tab({ media_type: 'audio_drama', series_id: null })
    expect(html).toContain('Characters')
    expect(html).not.toContain('A cast belongs to a series')
  })
})

describe('a cast person\'s picture', () => {
  it('names the person and loads again when it is replaced', () => {
    const html = renderToStaticMarkup(<CastPicture seriesId={7} person={{ ...mira, picture_version: 'ab12' }} />)
    expect(html).toContain('alt="Picture of Mira"')
    expect(html).toContain('/api/characters/series/7/characters/11/picture?v=ab12')
  })

  it('shows an empty tile when there is none', () => {
    const html = renderToStaticMarkup(<CastPicture seriesId={7} person={mira} />)
    expect(html).toContain('No picture')
    expect(html).not.toContain('<img')
  })

  it('can be removed on the PC only, and changed from anywhere', () => {
    const dialog = (pc: typeof state.pc, version = 'ab12') => {
      state.pc = pc
      return renderToStaticMarkup(
        <CastPictureDialog seriesId={7} person={{ ...mira, picture_version: version }} dramaId={4} pageNumber={1} onPage={() => {}} onSaved={() => {}} onClose={() => {}} />,
      )
    }
    expect(dialog('local')).toContain('Remove picture…')
    expect(dialog('remote')).not.toContain('Remove picture…')
    expect(dialog('remote')).toContain('Used now')
    expect(dialog('local', '')).not.toContain('Remove picture…')
  })
})
