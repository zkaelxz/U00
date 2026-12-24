import { afterEach, describe, expect, it, vi } from 'vitest'

import { addAdminUser, auditQuery, getHouseholdLink, listAdminUsers, listAudit, revokeUserAdmin, revokeUserSessions, setUserActive, setUserPermission } from './adminUsers'
import { ApiError } from './client'
import { getPcMode, resetPcModeForTests } from './pcOnly'

function reply(status: number, body: unknown) {
  const mock = vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status }))
  return { mock, f: mock as unknown as typeof fetch }
}

afterEach(() => {
  resetPcModeForTests()
})

describe('admin users api', () => {
  it('reads are GETs on the admin URLs', async () => {
    const { mock, f } = reply(200, { users: [], events: [], next_before_id: null, actions: [] })
    await listAdminUsers(f)
    await listAudit({}, f)
    expect(mock.mock.calls.map(([u]) => u)).toEqual(['/api/admin/users', '/api/admin/audit?limit=25'])
    for (const [, init] of mock.mock.calls) expect(init.method ?? 'GET').toBe('GET')
  })

  it('the household link is a GET', async () => {
    const { mock, f } = reply(200, { public_url: 'https://baihe-home.example.net', restart_needed: false })
    expect(await getHouseholdLink(f)).toEqual({ public_url: 'https://baihe-home.example.net', restart_needed: false })
    expect(mock.mock.calls[0][0]).toBe('/api/admin/household-link')
    expect(mock.mock.calls[0][1].method ?? 'GET').toBe('GET')
  })

  it('writes are bodyless POSTs to the right action', async () => {
    const { mock, f } = reply(200, {})
    await setUserActive(7, false, f)
    await setUserActive(7, true, f)
    await revokeUserSessions(7, f)
    await revokeUserAdmin(7, f)
    expect(mock.mock.calls.map(([u, init]) => `${init.method} ${u}`)).toEqual([
      'POST /api/admin/users/7/deactivate',
      'POST /api/admin/users/7/activate',
      'POST /api/admin/users/7/revoke-sessions',
      'POST /api/admin/users/7/revoke-admin',
    ])
    for (const [, init] of mock.mock.calls) expect(init.body).toBeUndefined()
  })

  it('a right is given with a POST and taken with a DELETE, bodyless', async () => {
    const { mock, f } = reply(200, {})
    await setUserPermission(7, 'engines.paid', true, f)
    await setUserPermission(7, 'engines.paid', false, f)
    expect(mock.mock.calls.map(([u, init]) => `${init.method} ${u}`)).toEqual([
      'POST /api/admin/users/7/permissions/engines.paid',
      'DELETE /api/admin/users/7/permissions/engines.paid',
    ])
    for (const [, init] of mock.mock.calls) expect(init.body).toBeUndefined()
  })

  it('adding a person is a JSON POST to the users list', async () => {
    const { mock, f } = reply(200, {})
    await addAdminUser({ email: 'kid@example.com', display_name: 'Kid', extension_send: true }, f)
    const [url, init] = mock.mock.calls[0]
    expect(`${init.method} ${url}`).toBe('POST /api/admin/users')
    expect(JSON.parse(init.body)).toEqual({ email: 'kid@example.com', display_name: 'Kid', extension_send: true })
  })

  it('builds the audit query, leaving empty filters out', () => {
    expect(auditQuery()).toBe('?limit=25')
    expect(auditQuery({ before_id: 40, action: 'login.success', user_id: 3, limit: 10 }))
      .toBe('?limit=10&before_id=40&action=login.success&user_id=3')
    expect(auditQuery({ action: '', user_id: null, before_id: null })).toBe('?limit=25')
    expect(auditQuery({ action: 'a&b=c' })).toBe('?limit=25&action=a%26b%3Dc')
  })

  it('a 403 or 409 is an ApiError and does not switch the page to remote mode', async () => {
    const { f } = reply(409, { error: { code: 'conflict', message: "You can't deactivate your own account." } })
    const err = await setUserActive(1, false, f).catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).code).toBe('conflict')
    const denied = reply(403, { error: { code: 'forbidden', message: 'Not allowed.' } })
    await expect(revokeUserSessions(1, denied.f)).rejects.toMatchObject({ status: 403 })
    expect(getPcMode()).not.toBe('remote')
  })

  it('a last-admin refusal keeps the server message for the banner', async () => {
    const msg = "This is the last active admin. Baihe needs at least one, so their admin rights can't be removed."
    const { f } = reply(409, { error: { code: 'conflict', message: msg } })
    const err = await revokeUserAdmin(2, f).catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).message).toBe(msg)
    expect(getPcMode()).not.toBe('remote')
  })
})
