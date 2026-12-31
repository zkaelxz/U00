import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  deleteModelFile, getDiagnostics, getLog, getModelCache, getPyannote, getPorts, getSetupChecks,
  getSupportBundle, getSupportReport, installDependency, planUpgrade, resetLibrary, upgradeDependency,
} from './diagnostics'
import { getPcMode, resetPcModeForTests } from './pcOnly'

function reply(status: number, body: unknown) {
  const mock = vi.fn().mockImplementation(async () => new Response(JSON.stringify(body), { status }))
  return { mock, f: mock as unknown as typeof fetch }
}

const localHeader = (init: RequestInit) => new Headers(init.headers).get('X-Baihe-Local')

afterEach(() => resetPcModeForTests())

describe('diagnostics api', () => {
  it('GETs /api/diagnostics', async () => {
    const { mock, f } = reply(200, { dependencies: {} })
    const out = await getDiagnostics(f)
    expect(mock.mock.calls[0][0]).toBe('/api/diagnostics')
    expect(out.dependencies).toEqual({})
  })

  it('GETs /api/diagnostics/ports', async () => {
    const { mock, f } = reply(200, { ports: [] })
    expect((await getPorts(f)).ports).toEqual([])
    expect(mock.mock.calls[0][0]).toBe('/api/diagnostics/ports')
  })

  it('reads the admin sections from their own paths', async () => {
    const { mock, f } = reply(200, {})
    await getSetupChecks(f)
    await getModelCache(f)
    await getSupportReport(f)
    await getPyannote(false, f)
    await getPyannote(true, f)
    expect(mock.mock.calls.map((c) => c[0])).toEqual([
      '/api/diagnostics/setup-checks',
      '/api/diagnostics/model-cache',
      '/api/diagnostics/support-report',
      '/api/diagnostics/pyannote',
      '/api/diagnostics/pyannote?check_access=true',
    ])
  })

  it('support bundle saves under the name the server gives, with a fallback', async () => {
    const zip = (headers: Record<string, string>) => new Response(new Blob(['PK']), { status: 200, headers })
    const mock = vi.fn()
      .mockResolvedValueOnce(zip({ 'Content-Disposition': 'attachment; filename="baihe-logs-20261128-101500.zip"' }))
      .mockResolvedValueOnce(zip({}))
    const f = mock as unknown as typeof fetch
    expect((await getSupportBundle(f)).filename).toBe('baihe-logs-20261128-101500.zip')
    expect((await getSupportBundle(f)).filename).toBe('baihe-logs.zip')
    expect(mock.mock.calls[0][0]).toBe('/api/diagnostics/support-bundle')
  })

  it('log sends n and a trimmed keyword only when set, within the server caps', async () => {
    const { mock, f } = reply(200, { lines: [] })
    await getLog(50, '', f)
    await getLog(100, '  ERROR ', f)
    await getLog(999, 'x'.repeat(150), f)
    const [u1, u2, u3] = mock.mock.calls.map((c) => c[0] as string)
    expect(u1).toBe('/api/diagnostics/log?n=50')
    expect(u2).toBe('/api/diagnostics/log?n=100&keyword=ERROR')
    expect(u3).toBe(`/api/diagnostics/log?n=200&keyword=${'x'.repeat(100)}`)
  })

  it('install and upgrade post confirm with the PC-only header, name encoded', async () => {
    const { mock, f } = reply(200, { package: 'pyannote.audio', ok: true, output_tail: [] })
    await installDependency('pyannote.audio', f)
    await upgradeDependency('yt-dlp', '2026.9.1', f)
    const [[u1, i1], [u2, i2]] = mock.mock.calls
    expect(u1).toBe('/api/diagnostics/dependencies/pyannote.audio/install')
    expect(u2).toBe('/api/diagnostics/dependencies/yt-dlp/upgrade')
    expect(JSON.parse(i1.body)).toEqual({ confirm: true })
    expect(JSON.parse(i2.body)).toEqual({ confirm: true, target: '2026.9.1' })
    expect(i1.method).toBe('POST')
    expect(localHeader(i1)).toBe('1')
  })

  it('upgrade previews its own plan and sends the accepted risks with the target', async () => {
    const { mock, f } = reply(200, { job_id: 'dependency_install', started: true })
    const risk = 'numpy 2.5.3 -> 2.3.5 is a downgrade of a package Baihe itself needs.'
    await planUpgrade('yt-dlp', '2026.9.1', f)
    await upgradeDependency('yt-dlp', '2026.9.1', f, [risk])
    const [[u1, plan], [, accepted]] = mock.mock.calls
    expect(u1).toBe('/api/diagnostics/dependencies/yt-dlp/upgrade/plan')
    expect(JSON.parse(plan.body)).toEqual({ target: '2026.9.1' })
    expect(localHeader(plan)).toBe('1')
    expect(JSON.parse(accepted.body)).toEqual({ confirm: true, target: '2026.9.1', accept_risk: true, accepted_risks: [risk] })
  })

  it('install sends accept_risk only with the risks the owner accepted', async () => {
    const { mock, f } = reply(200, { job_id: 'dependency_install', started: true })
    const risk = 'numpy 2.5.3 -> 2.3.5 is a downgrade of a package Baihe itself needs.'
    await installDependency('paddleocr', f, [])
    await installDependency('paddleocr', f, [risk])
    const [[, plain], [, accepted]] = mock.mock.calls
    expect(JSON.parse(plain.body)).toEqual({ confirm: true })
    expect(JSON.parse(accepted.body)).toEqual({ confirm: true, accept_risk: true, accepted_risks: [risk] })
  })

  it('model file delete names the folder and file, PC only', async () => {
    const { mock, f } = reply(200, { deleted: true, name: 'model.pt' })
    await deleteModelFile('torch', 'model.pt', f)
    const [url, init] = mock.mock.calls[0]
    expect(url).toBe('/api/diagnostics/model-cache/files/torch/model.pt/delete')
    expect(JSON.parse(init.body)).toEqual({ confirm: true })
    expect(localHeader(init)).toBe('1')
  })

  it('reset sends RESET and a 403 marks the tab remote', async () => {
    const { mock, f } = reply(403, { error: { code: 'forbidden', message: 'PC only.' } })
    await expect(resetLibrary(f)).rejects.toMatchObject({ status: 403 })
    const [url, init] = mock.mock.calls[0]
    expect(url).toBe('/api/diagnostics/reset-library')
    expect(JSON.parse(init.body)).toEqual({ confirm: true, confirm_text: 'RESET' })
    expect(localHeader(init)).toBe('1')
    expect(getPcMode()).toBe('remote')
  })
})
