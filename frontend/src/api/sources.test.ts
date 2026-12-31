import { afterEach, describe, expect, it, vi } from 'vitest'

import { getPcMode, resetPcModeForTests } from './pcOnly'
import {
  checkSourceStages,
  clearSourcesCache,
  dismissNotification,
  getSourcesJobResult,
  listAttempts,
  moveSeries,
  previewMove,
  resetSourceHealth,
  rollbackProfile,
  setAdultEnabled,
  setSourceEnabled,
  setSourcePace,
  seriesJobId,
  stageCheckJobId,
  startMigrateSearch,
  startSearch,
  startSeries,
  undoMigration,
  untrackSeries,
  updateSourcesSettings,
} from './sources'

function reply(status: number, body: unknown) {
  const mock = vi.fn().mockImplementation(async () => new Response(JSON.stringify(body), { status }))
  return { mock, f: mock as unknown as typeof fetch }
}

const localHeader = (init: RequestInit) => new Headers(init.headers).get('X-Baihe-Local')

afterEach(() => resetPcModeForTests())

describe('moving a series to another source', () => {
  const tracked = { kind: 'tracked', source: 'old', series_id: 'o1' } as const
  const saved = { kind: 'saved', source: 'Old Site', series_id: 'Owl Tales' } as const
  const sent = (mock: ReturnType<typeof reply>['mock']) => mock.mock.calls.map(([url, init]) => [url, init.body && JSON.parse(init.body)])

  it('names both series in the preview and the move, a saved one by its folders', async () => {
    const { mock, f } = reply(200, {})
    await previewMove(tracked, 'new', 'n1', f)
    await moveSeries(tracked, 'new', 'n1', true, f)
    await previewMove(saved, 'new', 'n1', f)
    await moveSeries(saved, 'new', 'n1', true, f)
    const byId = { source: 'old', series_id: 'o1', new_source: 'new', new_series_id: 'n1' }
    const byFolder = { source_dir: 'Old Site', series_dir: 'Owl Tales', new_source: 'new', new_series_id: 'n1' }
    expect(sent(mock)).toEqual([
      ['/api/sources/tracked/move/preview', byId],
      ['/api/sources/tracked/move', { ...byId, mark_new_seen: true }],
      ['/api/sources/saved/move/preview', byFolder],
      // The server refuses a field it does not know, and a folder announces nothing.
      ['/api/sources/saved/move', byFolder],
    ])
  })

  it('searches by the stored names unless another one is given, and undoes a move by its id', async () => {
    const { mock, f } = reply(200, {})
    await startMigrateSearch(tracked, undefined, f)
    await startMigrateSearch(saved, 'Another name', f)
    await undoMigration(7, f)
    expect(sent(mock)).toEqual([
      ['/api/sources/tracked/migrate/search', { kind: 'tracked', source: 'old', series_id: 'o1' }],
      ['/api/sources/tracked/migrate/search', { kind: 'saved', source: 'Old Site', series_id: 'Owl Tales', query: 'Another name' }],
      ['/api/sources/tracked/migrations/7/undo', undefined],
    ])
  })
})

describe('sources api', () => {
  it('search leaves sources out unless limited', async () => {
    const { mock, f } = reply(200, { job_id: 'sources_search' })
    await startSearch('abc', undefined, f)
    await startSearch('abc', ['a'], f)
    expect(mock.mock.calls[0][0]).toBe('/api/sources/search')
    expect(JSON.parse(mock.mock.calls[0][1].body)).toEqual({ query: 'abc' })
    expect(JSON.parse(mock.mock.calls[1][1].body)).toEqual({ query: 'abc', sources: ['a'] })
  })

  it('series posts only the id; the job id is per source', async () => {
    const { mock, f } = reply(200, { job_id: 'sources_series_a b' })
    await startSeries('a b', '123', f)
    expect(mock.mock.calls[0][0]).toBe('/api/sources/a%20b/series')
    expect(JSON.parse(mock.mock.calls[0][1].body)).toEqual({ series_id: '123' })
    expect(seriesJobId('x')).toBe('sources_series_x')
  })

  it('reads a job result and attempts', async () => {
    const { mock, f } = reply(200, [])
    await getSourcesJobResult('sources_search', f)
    await listAttempts('foo', 20, f)
    expect(mock.mock.calls.map((c) => c[0])).toEqual([
      '/api/sources/jobs/sources_search/result',
      '/api/sources/foo/attempts?limit=20',
    ])
  })

  it('dismiss and untrack are plain posts', async () => {
    const { mock, f } = reply(200, [])
    await dismissNotification(7, f)
    await untrackSeries('foo', 's1', f)
    expect(mock.mock.calls[0][0]).toBe('/api/sources/notifications/7/dismiss')
    expect(mock.mock.calls[1][0]).toBe('/api/sources/tracked')
    expect(JSON.parse(mock.mock.calls[1][1].body)).toEqual({ source: 'foo', series_id: 's1', tracked: false })
  })

  it('settings calls are PC-only with the local header', async () => {
    const { mock, f } = reply(200, {})
    await setSourceEnabled('foo', false, f)
    await setAdultEnabled('foo', true, f)
    await setSourcePace('foo', 'careful', f)
    await resetSourceHealth('foo', f)
    await checkSourceStages('foo', f)
    await updateSourcesSettings({ pace_max_delay: 10 }, f)
    await clearSourcesCache(f)
    await rollbackProfile('site.example', 'novel', 2, f)
    expect(mock.mock.calls.map((c) => c[0])).toEqual([
      '/api/sources/foo/enabled',
      '/api/sources/foo/adult',
      '/api/sources/foo/pace',
      '/api/sources/foo/health/reset',
      '/api/sources/foo/health/check',
      '/api/sources/settings',
      '/api/sources/cache/clear',
      '/api/sources/profiles/site.example/novel/rollback',
    ])
    const bodies = mock.mock.calls.map(([, i]) => (i.body ? JSON.parse(i.body) : undefined))
    expect(bodies).toEqual([
      { enabled: false }, { enabled: true }, { pace: 'careful' }, undefined, undefined, { pace_max_delay: 10 }, { confirm: true }, { version: 2 },
    ])
    for (const [, init] of mock.mock.calls) expect(localHeader(init)).toBe('1')
    expect(stageCheckJobId('foo')).toBe('sources_stagecheck_foo')
  })

  it('a 403 on a settings call marks the tab remote', async () => {
    const { f } = reply(403, { error: { code: 'forbidden', message: 'no' } })
    await expect(updateSourcesSettings({ max_retries: 2 }, f)).rejects.toMatchObject({ status: 403 })
    expect(getPcMode()).toBe('remote')
  })
})
