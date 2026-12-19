import { describe, expect, it } from 'vitest'

import type { AuthMe } from '../api/auth'
import type { SessionState } from '../hooks/useSession'
import type { NavContext } from '../nav/navItems'
import { parseRoute, routeHref } from '../router'
import { guideIndex } from './guide'
import { ADVANCED_VIEW_ONLY, ASK_OWNER, HELP_MAP, NEEDS_DEVELOPER_MODE, ONLY_AT_PC, OPEN_TITLE_FIRST, helpAction, helpHidden, targetRoute } from './helpTargets'

const owner = { id: 1, email: 'o@example.com', display_name: 'Owner', is_admin: true, is_local_owner: true }
const meOf = (over: Partial<AuthMe>): SessionState => ({
  status: 'ready',
  me: { auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'internet', user: owner, permissions: [], ...over },
})

const MEMBER = ['library.read', 'lines.read', 'lines.edit', 'review.use', 'jobs.start', 'jobs.cancel']
const ADMIN = [...MEMBER, 'admin.users.read', 'admin.users', 'admin.diagnostics', 'admin.settings', 'admin.library', 'library.create', 'system.update']

const atPc: NavContext = { session: meOf({ auth_enabled: false, zone: 'local', permissions: ADMIN }), pcMode: 'local', developerMode: true }
const member: NavContext = { session: meOf({ user: { ...owner, is_admin: false, is_local_owner: false }, permissions: MEMBER }), pcMode: 'remote', developerMode: false }
// The household listener leaves an admin only the read rights.
const remoteAdmin: NavContext = {
  session: meOf({ user: { ...owner, is_local_owner: false }, permissions: [...MEMBER, 'admin.users.read', 'admin.diagnostics.read', 'admin.users'] }),
  pcMode: 'remote',
  developerMode: false,
}

const JOBS = 'operations/the-job-queue'
const DIAGNOSTICS = 'operations/diagnostics-check-my-setup'
const PACKAGES = 'operations/diagnostics-check-my-setup/packages-and-installs'
const ENGINES = 'subtitles/translation-engines'
const BACKUPS = 'library/library/backup-and-restore'
const BENCHMARK = 'operations/benchmark-lab'
const PEOPLE = 'guide/what-the-app-is/access'
const REVIEW = 'subtitles/review-queue'
const SOURCES = 'library/the-sources-page'
const EXTENSION = 'library/browser-extension'

const open = (href: string, label: string, hiddenFromMenu = false) => ({ kind: 'open', href, label, hiddenFromMenu })
const note = (text: string) => ({ kind: 'note', text })

describe('the screen map', () => {
  it('names only routes the router reads back unchanged', () => {
    for (const [id, entry] of Object.entries(HELP_MAP)) {
      if (!entry.open) continue
      const route = targetRoute(entry.open, 7)
      expect(parseRoute(routeHref(route)), id).toEqual(route)
    }
  })

  it('round-trips the Help route, and drops an id that is not a guide id', () => {
    const route = { name: 'help', s: REVIEW, title: 3 } as const
    expect(routeHref(route)).toBe('#/help?s=subtitles/review-queue&title=3')
    expect(parseRoute(routeHref(route))).toEqual(route)
    expect(parseRoute('#/help')).toEqual({ name: 'help' })
    expect(parseRoute('#/help?s=<script>&title=0')).toEqual({ name: 'help' })
    expect(parseRoute(`#/help?s=${'a'.repeat(201)}`)).toEqual({ name: 'help' })
  })
})

describe('helpAction', () => {
  it('gives the owner at the PC a button for a page, a settings card and a place inside a page', () => {
    expect(helpAction(JOBS, atPc, null)).toEqual(open('#/jobs', 'Jobs'))
    expect(helpAction(ENGINES, atPc, null)).toEqual(open('#/settings?card=engine-routing', 'Settings: Which engine does what'))
    expect(helpAction(PACKAGES, atPc, null)).toEqual(open('#/diagnostics?card=packages', 'Packages'))
    expect(helpAction(BACKUPS, atPc, null)).toEqual(open('#/library-tools?tab=backup', 'Backups'))
    expect(helpAction(BENCHMARK, atPc, null)).toEqual(open('#/benchmark', 'Benchmark Lab'))
  })

  it('offers nothing for an id with no screen', () => {
    expect(helpAction('guide/running-the-app', atPc, null)).toBeNull()
  })

  it('tells a member to ask the owner for admin screens, and still opens what a member may', () => {
    expect(helpAction(JOBS, member, null)).toEqual(open('#/jobs', 'Jobs'))
    expect(helpAction(DIAGNOSTICS, member, null)).toEqual(note(ASK_OWNER))
    expect(helpAction(PEOPLE, member, null)).toEqual(note(ASK_OWNER))
    expect(helpAction(ENGINES, member, null)).toEqual(note(ASK_OWNER))
    expect(helpAction(BACKUPS, member, null)).toEqual(note(ONLY_AT_PC))
  })

  it('sends an admin who is away to the PC for what the household address strips', () => {
    expect(helpAction(PEOPLE, remoteAdmin, null)).toEqual(open('#/admin', 'People and access'))
    expect(helpAction(DIAGNOSTICS, remoteAdmin, null)).toEqual(note(ONLY_AT_PC))
    expect(helpAction(ENGINES, remoteAdmin, null)).toEqual(note(ONLY_AT_PC))
    expect(helpAction(PACKAGES, remoteAdmin, null)).toEqual(note(ONLY_AT_PC))
  })

  it('treats a PC check that has not answered as away', () => {
    const unknown: NavContext = { ...atPc, pcMode: 'unknown' }
    expect(helpAction(BACKUPS, unknown, null)).toEqual(note(ONLY_AT_PC))
    expect(helpAction(PACKAGES, unknown, null)).toEqual(note(ONLY_AT_PC))
    expect(helpAction(JOBS, unknown, null)).toEqual(open('#/jobs', 'Jobs'))
  })

  it('offers nothing until the session is known, and no admin screen when it cannot be read', () => {
    expect(helpAction(JOBS, { ...atPc, session: { status: 'loading' } }, null)).toBeNull()
    const unavailable: NavContext = { ...atPc, session: { status: 'unavailable' } }
    expect(helpAction(DIAGNOSTICS, unavailable, null)).toEqual(note(ASK_OWNER))
    expect(helpAction(ENGINES, unavailable, null)).toEqual(note(ASK_OWNER))
  })

  it('needs Developer Mode for Benchmark Lab and the Advanced view for admin pages', () => {
    expect(helpAction(BENCHMARK, { ...atPc, developerMode: false }, null)).toEqual(note(NEEDS_DEVELOPER_MODE))
    expect(helpAction(DIAGNOSTICS, { ...atPc, simple: true }, null)).toEqual(note(ADVANCED_VIEW_ONLY))
    expect(helpAction(JOBS, { ...atPc, simple: true }, null)).toEqual(open('#/jobs', 'Jobs'))
  })

  it('offers nothing for a switched-off feature', () => {
    const off: NavContext = { ...atPc, features: { sources: false, extension: false } }
    expect(helpAction(SOURCES, off, null)).toBeNull()
    expect(helpAction(EXTENSION, off, null)).toBeNull()
    expect(helpAction(SOURCES, atPc, null)).toEqual(open('#/sources', 'Online'))
  })

  it('marks a page the person hid from their own menu', () => {
    expect(helpAction(JOBS, { ...atPc, hidden: ['jobs'] }, null)).toEqual(open('#/jobs', 'Jobs', true))
    // Settings cannot be hidden, whatever the stored list says.
    expect(helpAction(ENGINES, { ...atPc, hidden: ['settings'] }, null)).toMatchObject({ kind: 'open', hiddenFromMenu: false })
  })

  it('opens a stage only in the title that was open', () => {
    expect(helpAction(REVIEW, atPc, null)).toEqual(note(OPEN_TITLE_FIRST))
    expect(helpAction(REVIEW, member, 4)).toEqual(open('#/drama/4/review', 'Review in your title'))
    expect(helpAction('subtitles/translation-guide-style-terms-and-notes/the-glossary-panel-has-seven-tabs', atPc, 4))
      .toEqual(open('#/drama/4/translate?tab=glossary', 'Translate in your title'))
  })
})

describe('helpHidden', () => {
  const index = guideIndex()

  it('leaves out the PC-only parts, and everything under them, for someone away or not yet known', () => {
    for (const ctx of [member, remoteAdmin, { ...atPc, pcMode: 'unknown' as const }]) {
      expect(helpHidden(index, 'setup/user-guide-setup', ctx)).toBe(true)
      expect(helpHidden(index, 'setup/portable-mode', ctx)).toBe(true)
      expect(helpHidden(index, 'setup/developer-setup-ports-and-the-windows-service/changing-the-port', ctx)).toBe(true)
      expect(helpHidden(index, 'setup/resetting-for-testing', ctx)).toBe(true)
      expect(helpHidden(index, JOBS, ctx)).toBe(false)
    }
    expect(helpHidden(index, 'setup/portable-mode', atPc)).toBe(false)
  })

  it('leaves out a switched-off feature, and an id the guide does not have', () => {
    expect(helpHidden(index, SOURCES, { ...atPc, features: { sources: false } })).toBe(true)
    expect(helpHidden(index, 'library/the-sources-page/browse', { ...atPc, features: { sources: false } })).toBe(true)
    expect(helpHidden(index, EXTENSION, { ...atPc, features: { extension: false } })).toBe(true)
    expect(helpHidden(index, SOURCES, atPc)).toBe(false)
    expect(helpHidden(index, 'no/such-id', atPc)).toBe(true)
  })
})
