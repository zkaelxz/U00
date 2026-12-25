import type { Page } from '@playwright/test'

import { mockComic, pageIdOf, type ComicMockState } from './comicMocks'
import { json } from './mockHelpers'

// Stubbed backend for the comic editor specs, on top of mockComic (page list and
// images): the page detail with its rev, PATCH of one box, undo, render and the
// render job. It keeps the same compare-and-set rule as the real routes, so a
// spec that sends a wrong rev sees the 409.

export interface EditorRegion {
  id: number
  idx: number
  x: number
  y: number
  w: number
  h: number
  source_text: string
  translated_text: string
  font_size: number
  font_category: string
  kind: string
  skip: boolean
  include_sfx: boolean
  text_color: string | null
  locked: boolean
  align: string | null
  outline: string | null
  line_spacing: number | null
  tilt: number | null
  effects: unknown
}

export interface EditorStub {
  comic: ComicMockState
  rev: number
  regions: EditorRegion[]
  history: EditorRegion[][]
  // The next write is refused as if another writer had moved the page on.
  conflictNext: boolean
  // Writes other than PATCH, in order: the method and the page rev the client sent.
  posts: { method: string; rev: number; region?: Record<string, number> }[]
  patches: { path: string; body: { expected_rev: number; expected?: unknown; changes: Record<string, unknown> } }[]
  undos: { expected_rev: number }[]
  redos: { expected_rev: number; mode: string }[]
  erases: { expected_rev: number; strokes: { r: number; p: number[][]; m?: string }[] }[]
  renders: unknown[]
  pageGets: number
  // Layout previews answered so far; `layoutFails` refuses the next one.
  layouts: number
  layoutFails: boolean
}

const region = (id: number, idx: number, x: number, y: number, text: string, source: string): EditorRegion => ({
  id, idx, x, y, w: 300, h: 100, source_text: source, translated_text: text, font_size: 18, font_category: 'regular',
  kind: 'bubble', skip: false, include_sfx: false, text_color: null, locked: false,
  align: null, outline: null, line_spacing: null, tilt: null, effects: null,
})

export async function mockEditor(page: Page): Promise<EditorStub> {
  const comic = await mockComic(page, { id: 7, pageCount: 4, width: 800, height: 1200, rendered: [0] })
  const stub: EditorStub = {
    comic, rev: 1, history: [], conflictNext: false, posts: [], patches: [], undos: [], redos: [], erases: [], renders: [], pageGets: 0, layouts: 0, layoutFails: false,
    regions: [
      region(11, 0, 100, 100, 'I told you not to open that door.', '我告诉过你别开那扇门。'),
      region(12, 1, 400, 600, 'Then who is standing behind you?', '那你身后站着的是谁？'),
    ],
  }
  const detail = () => ({
    id: pageIdOf(7, 0), drama_id: 7, ordinal: 1, width: 800, height: 1200, rev: stub.rev, undo_depth: stub.history.length,
    has_rendered: true, regions: stub.regions, run_notes: [],
  })
  const refuse = (route: import('@playwright/test').Route, reason: string) =>
    json(route, { error: { code: 'conflict', message: 'The page changed. Reload it and try again.', details: { reason, rev: stub.rev } } }, 409)

  const pid = pageIdOf(7, 0)
  await page.route(new RegExp(`/api/scanlate/dramas/7/pages/${pid}$`), (route) => {
    stub.pageGets += 1
    return json(route, detail())
  })
  await page.route(new RegExp(`/api/scanlate/dramas/7/pages/${pid}/layout-preview$`), (route) => {
    if (stub.layoutFails) {
      stub.layoutFails = false
      return json(route, { error: { code: 'internal', message: 'Something went wrong.' } }, 500)
    }
    stub.layouts += 1
    return json(route, {
      page_id: pid, width: 800, height: 1200,
      regions: stub.regions.filter((r) => r.translated_text).map((r, i) => ({
        id: r.id, size: i ? 9 : 20, tiny: i > 0, angle: i ? -12 : 0,
        lines: [{ text: r.translated_text, x: r.x + 20, y: r.y + 30, w: r.w - 40, h: 24 }],
      })),
    })
  })
  await page.route(new RegExp(`/api/scanlate/dramas/7/pages/${pid}/regions$`), (route) => {
    // The reader's text-box list (a GET) is answered by mockComic.
    if (route.request().method() === 'GET') return route.fallback()
    const body = route.request().postDataJSON()
    stub.posts.push({ method: 'POST', rev: body.expected_rev, region: body.region })
    if (stub.conflictNext) {
      stub.conflictNext = false
      stub.rev += 1
      return refuse(route, 'stale')
    }
    if (body.expected_rev !== stub.rev) return refuse(route, 'stale')
    stub.history.push(structuredClone(stub.regions))
    stub.regions = [...stub.regions, { ...region(30 + stub.regions.length, stub.regions.length, 0, 0, '', ''), ...body.region, source_text: '' }]
    stub.rev += 1
    return json(route, detail())
  })
  await page.route(new RegExp(`/api/scanlate/dramas/7/pages/${pid}/erase$`), (route) => {
    const body = route.request().postDataJSON()
    stub.erases.push(body)
    if (body.expected_rev !== stub.rev) return refuse(route, 'stale')
    stub.history.push(structuredClone(stub.regions))
    stub.rev += 1
    return json(route, detail())
  })
  await page.route(new RegExp(`/api/scanlate/dramas/7/pages/${pid}/regions/\\d+/redo$`), (route) => {
    const body = route.request().postDataJSON()
    stub.redos.push(body)
    if (body.expected_rev !== stub.rev) return refuse(route, 'stale')
    const rid = Number(new URL(route.request().url()).pathname.split('/').at(-2))
    stub.history.push(structuredClone(stub.regions))
    stub.regions = stub.regions.map((r) => (r.id === rid ? { ...r, source_text: '谁？', translated_text: 'Who?' } : r))
    stub.rev += 1
    return json(route, detail())
  })
  await page.route(new RegExp(`/api/scanlate/dramas/7/pages/${pid}/regions/\\d+(\\?.*)?$`), (route) => {
    const req = route.request()
    if (req.method() === 'DELETE') {
      const url = new URL(req.url())
      const rev = Number(url.searchParams.get('expected_rev'))
      stub.posts.push({ method: 'DELETE', rev })
      if (stub.conflictNext) {
        stub.conflictNext = false
        stub.rev += 1
        return refuse(route, 'stale')
      }
      if (rev !== stub.rev) return refuse(route, 'stale')
      const rid = Number(url.pathname.split('/').at(-1))
      stub.history.push(structuredClone(stub.regions))
      stub.regions = stub.regions.filter((r) => r.id !== rid)
      stub.rev += 1
      return json(route, detail())
    }
    const body = req.postDataJSON()
    stub.patches.push({ path: new URL(req.url()).pathname, body })
    if (stub.conflictNext) {
      stub.conflictNext = false
      stub.rev += 1
      return refuse(route, 'stale')
    }
    if (body.expected_rev !== stub.rev) return refuse(route, 'stale')
    const rid = Number(new URL(req.url()).pathname.split('/').at(-1))
    stub.history.push(structuredClone(stub.regions))
    stub.regions = stub.regions.map((r) => (r.id === rid ? { ...r, ...body.changes } : r))
    stub.rev += 1
    return json(route, detail())
  })
  await page.route(new RegExp(`/api/scanlate/dramas/7/pages/${pid}/undo$`), (route) => {
    const body = route.request().postDataJSON()
    stub.undos.push(body)
    if (body.expected_rev !== stub.rev) return refuse(route, 'stale')
    const prev = stub.history.pop()
    if (!prev) return refuse(route, 'nothing_to_undo')
    stub.regions = prev
    stub.rev += 1
    return json(route, detail())
  })
  await page.route(/\/api\/scanlate\/dramas\/7\/render$/, (route) => {
    stub.renders.push(route.request().postDataJSON())
    return json(route, { job_id: 'scanlate_7' })
  })
  await page.route(/\/api\/jobs\/scanlate_7$/, (route) =>
    json(route, {
      job_id: 'scanlate_7', status: 'done', progress: 1, message: '', error: null, description: null, gpu_touching: false,
      started_at: 1, finished_at: 2, updated_at: 2,
    }))
  return stub
}
