import type { Page } from '@playwright/test'

import { mockAuth, type AuthMockState, type MeBody } from './authMocks'

// Library sharing control: /api/auth/me, the Library lists, /api/series and /api/sharing/*
// flips are mocked (everything else is authMocks' fixtures or aborted).

const base = {
  title_zh: null, author: null, studio: null, director: null, voice_actors: null, status: 'translated',
  source_language: 'zh', media_type: 'audio_drama', content_mode: 'audio_drama', translation_engine: 'claude',
  custom_tags: [], created_at: '2026-09-29T12:00:00', updated_at: '2026-09-29T12:00:00',
}

const DRAMAS = [
  { ...base, id: 1, title_en: 'Hidden Letters', series_id: null, is_private: true, owned_by_me: true },
  { ...base, id: 2, title_en: 'Neighbour Tale', series_id: null, is_private: false, owned_by_me: false },
  { ...base, id: 3, title_en: 'Saga Ep 1', series_id: 9, is_private: false, owned_by_me: true },
  { ...base, id: 4, title_en: 'Saga Ep 2', series_id: 9, is_private: false, owned_by_me: true },
]

const SERIES = [
  {
    id: 9, name: 'Saga', is_private: false, owned_by_me: true, character_count: 2, glossary_term_count: 1,
    dramas: [3, 4].map((id) => ({ id, title_en: `Saga Ep ${id - 2}`, title_zh: null, status: 'translated', media_type: 'audio_drama' })),
  },
]

export const CONFLICT = "Move other people's titles out of this series first."

interface SharingMock extends AuthMockState {
  posts: { path: string; body: unknown }[]
}

export async function mockLibrarySharing(page: Page, me: MeBody): Promise<SharingMock> {
  const s = (await mockAuth(page, me)) as SharingMock
  s.posts = []
  await page.route((u) => u.pathname === '/api/library/dramas', (route) => route.fulfill({ json: { items: DRAMAS, count: DRAMAS.length } }))
  await page.route((u) => u.pathname === '/api/library/series', (route) => route.fulfill({ json: { items: SERIES } }))
  await page.route('**/api/series', (route) => route.fulfill({
    json: { items: SERIES.map(({ id, name, is_private, owned_by_me, glossary_term_count, dramas }) => ({ id, name, is_private, owned_by_me, glossary_term_count, title_count: dramas.length })) },
  }))
  // Library tools opens on Organize, whose duplicate card reads these on mount.
  // The Series rows ask for cover thumbnails; these titles have none.
  await page.route(/\/api\/dramas\/\d+\/cover/, (route) => route.fulfill({ status: 404, json: { error: { code: 'not_found', message: 'No cover.' } } }))
  await page.route('**/api/dramas/duplicates', (route) => route.fulfill({ json: { groups: [], unhashed: 0 } }))
  await page.route('**/api/jobs/duplicate_scan', (route) => route.fulfill({ status: 404, json: { error: { code: 'not_found', message: 'No such job.' } } }))
  await page.route('**/api/sharing/**', (route) => {
    const r = route.request()
    const m = new URL(r.url()).pathname.match(/^\/api\/sharing\/(dramas|series)\/(\d+)\/private$/)
    if (!m || r.method() !== 'POST') {
      s.unmocked.push(`${r.method()} ${r.url()}`)
      return route.abort()
    }
    const body = r.postDataJSON() as { private: boolean }
    s.posts.push({ path: new URL(r.url()).pathname, body })
    if (m[1] === 'series') {
      return route.fulfill({ status: 409, json: { error: { code: 'conflict', message: CONFLICT } } })
    }
    return route.fulfill({ json: { kind: 'drama', id: Number(m[2]), is_private: body.private } })
  })
  return s
}
