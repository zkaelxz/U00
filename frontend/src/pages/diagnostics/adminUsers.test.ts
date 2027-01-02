import { describe, expect, it } from 'vitest'

import type { AuthMe } from '../../api/auth'
import type { AdminUser } from '../../types/adminUsers'
import {
  activeAdminCount, ADD_PRESETS, addPersonLabel, addPersonRequest, ADMIN_PC_ONLY, adminTargetBlock, auditActionLabel, auditActor,
  auditTime, canChangeUsers, MAX_PAID_LIMIT_USD, paidSpendText, parsePaidLimit, canViewUsers, deactivateBlock, holds, revokeAdminBlock, revokeBlock, rowBlocks,
  showSignInOffNotice, rightAbout, rightName, sessionsText, showDeleteUser, showRevokeAdmin, showRights, userName,
  jobsTodayText, lastSeenText, parseJobLimit, matchesPerson, personShortName, personStatus, readDisplayName, readJobLimit, readPaidLimit,
} from './adminUsers'

const user = (o: Partial<AdminUser> = {}): AdminUser => ({
  id: 1, email: 'a@example.com', display_name: '', is_admin: false, is_active: true,
  has_google_binding: true, created_at: null, permissions: [], active_sessions: 1, is_self: false, ...o,
})

const me = (permissions: string[], auth_enabled = true): AuthMe => ({
  auth_enabled, signed_in: true, sign_in_configured: true, zone: 'internet', permissions,
  user: { id: 1, email: 'a@example.com', display_name: '', is_admin: false, is_local_owner: false },
})

describe('canViewUsers / canChangeUsers', () => {
  it('view needs admin.users.read; hidden while loading and while /me is unavailable', () => {
    expect(canViewUsers({ status: 'loading' })).toBe(false)
    expect(canViewUsers({ status: 'unavailable' })).toBe(false)
    expect(canViewUsers({ status: 'ready', me: me(['library.read', 'admin.diagnostics']) })).toBe(false)
    expect(canViewUsers({ status: 'ready', me: me(['admin.users']) })).toBe(false)
    expect(canViewUsers({ status: 'ready', me: me(['admin.users.read']) })).toBe(true)
  })

  it('while /me is unavailable: non-admin permissions pass, every admin.* is false', () => {
    const u = { status: 'unavailable' } as const
    expect(holds(u, 'lines.edit')).toBe(true)
    expect(holds(u, 'admin.diagnostics')).toBe(false)
    expect(holds(u, 'admin.library')).toBe(false)
  })

  it('changes need admin.users, which an admin on the household address lacks', () => {
    expect(canChangeUsers({ status: 'loading' })).toBe(false)
    expect(canChangeUsers({ status: 'unavailable' })).toBe(false)
    expect(canChangeUsers({ status: 'ready', me: me(['admin.users.read']) })).toBe(false)
    expect(canChangeUsers({ status: 'ready', me: me(['admin.users.read', 'admin.users']) })).toBe(true)
  })
})

describe('guards', () => {
  it('refuses deactivating yourself or the last active admin', () => {
    const self = user({ id: 1, is_admin: true, is_self: true })
    const other = user({ id: 2, is_admin: true })
    const member = user({ id: 3 })
    expect(activeAdminCount([self, other, member])).toBe(2)
    expect(deactivateBlock(self, [self, other])).toMatch(/your own account/)
    expect(deactivateBlock(other, [self, other])).toBeNull()
    expect(deactivateBlock(other, [other, member])).toMatch(/last active admin/)
    expect(deactivateBlock(other, [other, user({ id: 4, is_admin: true, is_active: false })])).toMatch(/last/)
    expect(deactivateBlock(member, [other, member])).toBeNull()
    expect(deactivateBlock(user({ is_active: false, is_self: true }), [])).toBeNull()
  })

  it('refuses ending your own sessions, and has nothing to end without one', () => {
    expect(revokeBlock(user({ is_self: true }))).toMatch(/Sign out/)
    expect(revokeBlock(user({ active_sessions: 0 }))).toMatch(/Not signed in/)
    expect(revokeBlock(user({ active_sessions: 2 }))).toBeNull()
  })
})

describe('admin accounts are PC-only', () => {
  const admin = user({ id: 2, is_admin: true })
  const self = user({ id: 1, is_admin: true, is_self: true })
  const member = user({ id: 3 })
  const users = [self, admin, member]

  it('blocks every button on an admin row off the PC, and waits while unknown', () => {
    for (const pc of ['remote', 'unknown'] as const) {
      expect(adminTargetBlock(admin, pc)).toBe(ADMIN_PC_ONLY)
      expect(rowBlocks(admin, users, pc)).toEqual({ revoke: ADMIN_PC_ONLY, deactivate: ADMIN_PC_ONLY, activate: null, key: ADMIN_PC_ONLY })
      const off = user({ id: 4, is_admin: true, is_active: false })
      expect(rowBlocks(off, [...users, off], pc).activate).toBe(ADMIN_PC_ONLY)
    }
  })

  it('allows admin rows on the PC and non-admin rows anywhere', () => {
    expect(adminTargetBlock(admin, 'local')).toBeNull()
    expect(rowBlocks(admin, users, 'local')).toEqual({ revoke: null, deactivate: null, activate: null, key: null })
    expect(rowBlocks(member, users, 'remote')).toEqual({ revoke: null, deactivate: null, activate: null, key: null })
    expect(rowBlocks(user({ id: 5, is_active: false }), users, 'remote').activate).toBeNull()
  })

  it("keeps the row's own reason first", () => {
    expect(rowBlocks(self, users, 'remote').deactivate).toMatch(/your own account/)
    expect(rowBlocks(self, users, 'remote').revoke).toMatch(/Sign out/)
    expect(rowBlocks(user({ id: 2, is_admin: true, active_sessions: 0 }), users, 'remote').revoke)
      .toMatch(/Not signed in/)
  })
})

describe('remove admin', () => {
  const self = user({ id: 1, is_admin: true, is_self: true })
  const admin = user({ id: 2, is_admin: true })
  const member = user({ id: 3 })

  it('is shown only on admin rows, and only on the PC', () => {
    expect(showRevokeAdmin(admin, 'local')).toBe(true)
    expect(showRevokeAdmin(admin, 'remote')).toBe(false)
    expect(showRevokeAdmin(admin, 'unknown')).toBe(false)
    expect(showRevokeAdmin(member, 'local')).toBe(false)
  })

  it('offers Delete only on a deactivated member row', () => {
    expect(showDeleteUser(user({ id: 5, is_active: false }))).toBe(true)
    expect(showDeleteUser(user({ id: 6 }))).toBe(false)
    expect(showDeleteUser(user({ id: 7, is_active: false, is_admin: true }))).toBe(false)
    expect(showDeleteUser(user({ id: 8, is_active: false, is_self: true }))).toBe(false)
  })

  it('refuses your own account and the last active admin', () => {
    expect(revokeAdminBlock(self, [self, admin])).toMatch(/your own admin rights/)
    expect(revokeAdminBlock(admin, [self, admin])).toBeNull()
    expect(revokeAdminBlock(admin, [admin, member])).toMatch(/last active admin/)
    const off = user({ id: 4, is_admin: true, is_active: false })
    expect(revokeAdminBlock(admin, [admin, off])).toMatch(/last active admin/)
    expect(revokeAdminBlock(off, [admin, off])).toBeNull()   // inactive: not counted, may go
  })

  it('labels the audit action', () => {
    expect(auditActionLabel('user.revoke_admin')).toBe('Admin rights removed')
    expect(auditActionLabel('upload.away')).toBe('Upload from away')
    expect(auditActionLabel('audit.prune')).toBe('Old activity cleared')
    expect(auditActionLabel('device_token.create')).toBe('Remote access key added')
    expect(auditActionLabel('pc_profile.hide_existing')).toBe('Existing titles and series made private')
  })
})

describe('rights toggles', () => {
  it('are shown only on active member rows', () => {
    expect(showRights(user())).toBe(true)
    expect(showRights(user({ is_admin: true }))).toBe(false)
    expect(showRights(user({ is_admin: true, is_self: true }))).toBe(false)
    expect(showRights(user({ is_active: false }))).toBe(false)
  })

  it('name every member permission in plain words, and fall back to the raw name', () => {
    const member = ['library.read', 'lines.read', 'lines.edit', 'jobs.start', 'jobs.cancel', 'review.use',
      'media.import_url', 'sources.import', 'engines.paid', 'extension.send', 'media.stream', 'media.upload_member']
    for (const p of member) {
      expect(rightName(p)).not.toBe(p)
      expect(rightAbout(p)).toMatch(/\.$/)
    }
    expect(new Set(member.map(rightName)).size).toBe(member.length)
    // Phone tokens are device tokens too, so this right is also what Grab needs.
    expect(rightName('extension.send')).toMatch(/Baihe Grab/)
    expect(rightName('some.new')).toBe('some.new')
    expect(rightAbout('some.new')).toBeNull()
  })
})

describe('labels', () => {
  it('names users and actors', () => {
    const u = user({ id: 5, display_name: 'Kid', email: 'kid@example.com' })
    expect(userName(u)).toBe('Kid (kid@example.com)')
    expect(userName(user())).toBe('a@example.com')
    expect(auditActor(5, [u])).toBe('Kid (kid@example.com)')
    expect(auditActor(9, [u])).toBe('User #9')
    expect(auditActor(9, null)).toBe('User #9')
    expect(auditActor(null, [u])).toBe('PC or system')
  })

  it('formats actions, times and session counts', () => {
    expect(auditActionLabel('user.deactivate')).toBe('User deactivated')
    expect(auditActionLabel('something.new')).toBe('something.new')
    expect(auditTime('2026-09-30T12:34:56Z')).toBe('2026-09-30 12:34 UTC')
    expect(auditTime('yesterday')).toBe('yesterday')
    expect([0, 1, 3].map(sessionsText)).toEqual(['Not signed in', 'Signed in on 1 device', 'Signed in on 3 devices'])
  })
})

describe('paid-engine limit', () => {
  it('describes this month\'s spending with and without a limit', () => {
    expect(paidSpendText(user())).toBe('No paid-engine spending this month')
    expect(paidSpendText(user({ month_paid_spend_usd: 1.5 }))).toBe('Paid engines this month: $1.50')
    expect(paidSpendText(user({ month_paid_spend_usd: 1.5, monthly_paid_cap_usd: 5 })))
      .toBe('Paid engines this month: $1.50 of their $5.00 limit')
    expect(paidSpendText(user({ month_paid_spend_usd: 5, monthly_paid_cap_usd: 5 })))
      .toBe('Paid engines this month: $5.00 of their $5.00 limit (limit reached, so paid engines are off for them)')
    expect(paidSpendText(user({ month_unpriced_calls: 5 }))).toBe('Paid engines this month: 5 calls with no known price')
    expect(paidSpendText(user({ month_paid_spend_usd: 1.5, month_unpriced_calls: 1 })))
      .toBe('Paid engines this month: $1.50, plus 1 call with no known price')
    expect(paidSpendText(user({ month_unpriced_calls: 5, monthly_paid_cap_usd: 5 })))
      .toBe('Paid engines this month: $0.00 of their $5.00 limit, plus 5 calls with no known price')
  })

  it('accepts only a positive dollar amount up to the maximum', () => {
    expect(['5', ' 12.50 ', '$3', String(MAX_PAID_LIMIT_USD)].map(parsePaidLimit)).toEqual([5, 12.5, 3, MAX_PAID_LIMIT_USD])
    expect(['', '0', '-1', 'abc', '1.234', '1e3', String(MAX_PAID_LIMIT_USD + 1)].map(parsePaidLimit))
      .toEqual([null, null, null, null, null, null, null])
  })

  it('labels the audit action', () => {
    expect(auditActionLabel('user.paid_limit')).toBe('Paid-engine limit changed')
  })
})

describe('lastSeenText', () => {
  it('says how long ago, or that nothing is on record', () => {
    const now = Date.UTC(2026, 10, 25, 12, 0, 0)
    expect(lastSeenText({ last_seen_at: now / 1000 - 3 * 3600 }, now)).toBe('Last seen 3 hours ago')
    expect(lastSeenText({ last_seen_at: null }, now)).toBe('No sign-in on record')
    expect(lastSeenText({}, now)).toBe('No sign-in on record')
  })
})

describe('daily job limit text', () => {
  it('accepts only whole numbers above zero', () => {
    expect(parseJobLimit(' 12 ')).toBe(12)
    for (const bad of ['', '0', '-1', '2.5', 'ten', '10001']) expect(parseJobLimit(bad)).toBeNull()
  })
  it('says how many were started and whether the limit is used up', () => {
    expect(jobsTodayText({ jobs_today: 3 })).toBe('Jobs started today: 3')
    expect(jobsTodayText({ jobs_today: 3, daily_job_limit: 10 })).toBe('Jobs started today: 3 of their 10 a day')
    expect(jobsTodayText({ jobs_today: 10, daily_job_limit: 10 })).toContain('limit reached until tomorrow')
  })
})

describe('self-saving People fields', () => {
  it('reads a name, collapsing spaces; empty clears it', () => {
    expect(readDisplayName('  Alex   Example ')).toEqual({ value: 'Alex Example' })
    expect(readDisplayName('   ')).toEqual({ value: '' })
  })

  it('reads limits: empty is no limit, a bad number is a problem and never a value', () => {
    expect(readPaidLimit('')).toEqual({ value: null })
    expect(readPaidLimit('$12.50')).toEqual({ value: 12.5 })
    expect(readPaidLimit('0')).toHaveProperty('problem')
    expect(readPaidLimit('abc')).toHaveProperty('problem')
    expect(readJobLimit(' ')).toEqual({ value: null })
    expect(readJobLimit('10')).toEqual({ value: 10 })
    expect(readJobLimit('2.5')).toHaveProperty('problem')
  })
})

describe('People rows', () => {
  it('sum a closed row up: sign-in state, then a member\'s limits', () => {
    expect(personStatus(user({ active_sessions: 0 }))).toBe('Not signed in')
    expect(personStatus(user({ monthly_paid_cap_usd: 5, daily_job_limit: 1 }))).toBe('Signed in on 1 device · $5.00 a month · 1 job a day')
    // An admin holds every right, so limits are not theirs to show.
    expect(personStatus(user({ is_admin: true, monthly_paid_cap_usd: 5 }))).toBe('Signed in on 1 device')
  })

  it('name a grid column and find a person by name or email', () => {
    expect(personShortName(user({ display_name: 'Sam Sample' }))).toBe('Sam Sample')
    expect(personShortName(user())).toBe('a@example.com')
    const sam = user({ email: 'sam@example.com', display_name: 'Sam Sample' })
    expect(matchesPerson(sam, 'SAMPLE')).toBe(true)
    expect(matchesPerson(sam, 'sam@')).toBe(true)
    expect(matchesPerson(sam, 'jordan')).toBe(false)
    expect(matchesPerson(sam, '  ')).toBe(true)
  })
})

describe('add a person', () => {
  const form = { email: ' kim@example.com ', name: ' Kim ', preset: 'member' as const, paidLimit: '', extension: true }

  it('offers the two presets, Household member first', () => {
    expect(ADD_PRESETS.map((p) => p.label)).toEqual(['Household member', 'Member + paid AI'])
  })

  it('a household member gets the extension switch and no limit', () => {
    expect(addPersonRequest(form)).toEqual({ value: { email: 'kim@example.com', display_name: 'Kim', preset: 'member', extension_send: true } })
  })

  it('a paid member needs their own limit, sent as dollars', () => {
    expect(addPersonRequest({ ...form, preset: 'paid', paidLimit: '$12.50' })).toEqual({
      value: { email: 'kim@example.com', display_name: 'Kim', preset: 'paid', extension_send: true, monthly_paid_cap_usd: 12.5 },
    })
    for (const bad of ['', '0', 'five', String(MAX_PAID_LIMIT_USD + 1)]) {
      expect(addPersonRequest({ ...form, preset: 'paid', paidLimit: bad })).toHaveProperty('problem')
    }
  })

  it('the button names the person once a name is typed', () => {
    expect(addPersonLabel('  Kim   Example ')).toBe('Add Kim Example')
    expect(addPersonLabel(' ')).toBe('Add person')
  })
})

describe('showSignInOffNotice', () => {
  it('warns only when sign-in is off here and remote access is off too', () => {
    expect(showSignInOffNotice(true, 'off')).toBe(true)
  })
  it('stays quiet on the PC window while the household address runs', () => {
    for (const state of ['ok', 'warn', 'critical', 'unknown']) expect(showSignInOffNotice(true, state)).toBe(false)
  })
  it('stays quiet until the remote state is known, and when sign-in is on here', () => {
    expect(showSignInOffNotice(true, null)).toBe(false)
    expect(showSignInOffNotice(false, 'off')).toBe(false)
  })
})
