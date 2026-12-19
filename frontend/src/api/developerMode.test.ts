import { afterEach, describe, expect, it, vi } from 'vitest'

import { getDeveloperModeSettings, saveDeveloperModeSettings } from './developerMode'
import { getPcMode, resetPcModeForTests } from './pcOnly'

function reply(status: number, body: unknown) {
  const mock = vi.fn().mockImplementation(async () => new Response(JSON.stringify(body), { status }))
  return { mock, f: mock as unknown as typeof fetch }
}

afterEach(() => resetPcModeForTests())

describe('Developer Mode api', () => {
  it('reads the switches from /api/developer-mode', async () => {
    const { mock, f } = reply(200, { developer_mode: true, quick_read_keep_pages: false })
    expect(await getDeveloperModeSettings(f)).toEqual({ developer_mode: true, quick_read_keep_pages: false })
    expect(mock.mock.calls[0][0]).toBe('/api/developer-mode')
  })

  it('sends only what changed, and a 403 marks this device as not the PC', async () => {
    const ok = reply(200, { developer_mode: true })
    await saveDeveloperModeSettings({ developer_mode: true }, ok.f)
    expect(ok.mock.mock.calls[0][0]).toBe('/api/developer-mode')
    expect(JSON.parse(ok.mock.mock.calls[0][1].body)).toEqual({ developer_mode: true })
    const denied = reply(403, { error: { code: 'forbidden', message: 'PC only.' } })
    await expect(saveDeveloperModeSettings({ developer_mode: true }, denied.f)).rejects.toMatchObject({ status: 403 })
    expect(getPcMode()).toBe('remote')
  })
})
