import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { SessionState } from '../hooks/useSession'
import { JobsContext } from '../hooks/useJobs'
import type { Route } from '../router'
import { MenuButton, NavDrawer } from './NavDrawer'
import { PhoneBar } from './PhoneBar'
import { visibleRailGroups, type NavContext } from './navItems'
import { NavGroups } from './navLinks'

const session: SessionState = {
  status: 'ready',
  me: {
    auth_enabled: false,
    signed_in: true,
    sign_in_configured: false,
    zone: 'local',
    user: { id: 1, email: 'o@example.com', display_name: 'Owner', is_admin: true, is_local_owner: true },
    permissions: ['library.read', 'admin.users.read', 'admin.diagnostics'],
  },
}
const ctx: NavContext = { session, pcMode: 'local', developerMode: false }
const library: Route = { name: 'library' }

const withJobs = (running: number, node: ReturnType<typeof createElement>) =>
  createElement(
    JobsContext.Provider,
    {
      value: {
        jobs: Array.from({ length: running }, (_, i) => ({ id: `j${i}`, status: 'running' })) as never,
        error: null,
        polling: false,
        reload: () => {},
      },
    },
    node,
  )

describe('NavDrawer', () => {
  it('renders a collapsed Menu button that controls the drawer, and the drawer with no links until opened', () => {
    const button = renderToStaticMarkup(createElement(MenuButton, { open: false, onOpen: () => {} }))
    expect(button).toContain('aria-label="Menu"')
    expect(button).toContain('aria-expanded="false"')
    expect(button).toContain('aria-controls="nav-drawer"')
    const html = renderToStaticMarkup(createElement(NavDrawer, { route: library, context: ctx, open: false, onOpenChange: () => {}, viewMode: 'advanced', onViewMode: () => {}, session }))
    expect(html).toContain('<dialog id="nav-drawer"')
    expect(html).not.toContain('<a ')
  })

  it('puts Sign out for a signed-in account in the More menu, which the phone header no longer carries', () => {
    const signedIn: SessionState = { status: 'ready', me: { ...(session as Extract<SessionState, { status: 'ready' }>).me, auth_enabled: true } }
    const open = (s: SessionState) =>
      renderToStaticMarkup(withJobs(0, createElement(NavDrawer, { route: library, context: ctx, open: true, onOpenChange: () => {}, viewMode: 'advanced', onViewMode: () => {}, session: s })))
    expect(open(signedIn)).toContain('Sign out')
    expect(open(session)).not.toContain('Sign out')
  })

  it('puts Settings first in the foot, once, and marks it on its own page', () => {
    const html = renderToStaticMarkup(withJobs(0, createElement(NavDrawer, { route: { name: 'settings' }, context: ctx, open: true, onOpenChange: () => {}, viewMode: 'advanced', onViewMode: () => {}, session })))
    expect(html.match(/href="#\/settings"/g)).toHaveLength(1)
    expect(html).toMatch(/<div class="nav-drawer-foot"><a class="nav-drawer-settings" href="#\/settings" aria-current="page">/)
  })

  it('keeps the phone footer short: icon-only Report and Theme, the name beside Sign out, no email', () => {
    const named: SessionState = {
      status: 'ready',
      me: { ...(session as Extract<SessionState, { status: 'ready' }>).me, auth_enabled: true, user: { id: 2, email: 'sam@example.com', display_name: 'Sam Example', is_admin: false, is_local_owner: false } },
    }
    const html = renderToStaticMarkup(withJobs(0, createElement(NavDrawer, { route: library, context: ctx, open: true, onOpenChange: () => {}, viewMode: 'advanced', onViewMode: () => {}, session: named })))
    expect(html).toMatch(/<button[^>]*aria-label="Report a problem"[^>]*><svg/)
    expect(html).not.toMatch(/>Report a problem</)
    expect(html).not.toMatch(/<span>Theme<\/span>/)
    expect(html).toMatch(/aria-label="Theme: /)
    expect(html).toContain('Sam Example')
    expect(html).not.toContain('sam@example.com')
    expect(html).not.toContain('Signed in as</p>')
    expect(html).toContain('Sign out')
  })
})

describe('PhoneBar', () => {
  const bar = (running: number, route: Route = library, moreOpen = false, context: NavContext = owner) =>
    renderToStaticMarkup(withJobs(running, createElement(PhoneBar, { route, context, moreOpen, onMore: () => {} })))
  // Add needs library.create; the bar leaves out what the person may not use.
  const owner: NavContext = { ...ctx, session: { ...session, me: { ...session.me, permissions: [...session.me.permissions, 'library.create'] } } as SessionState }

  it('has Library, Online, Add, Live in that order and a More button that controls the drawer', () => {
    const html = bar(0)
    const labels = [...html.matchAll(/<span>([^<]+)<\/span>/g)].map((m) => m[1].replace('&amp;', '&'))
    expect(labels).toEqual(['Library', 'Online', 'Add', 'Live', 'More'])
    // Named by its visible word, so voice control's "More" finds it.
    expect(html).not.toContain('aria-label="More"')
    expect(html).toContain('aria-controls="nav-drawer"')
    expect(bar(0, library, true)).toContain('aria-expanded="true"')
  })

  it('leaves out an item the person hid', () => {
    const labels = [...bar(0, library, false, { ...ctx, hidden: ['make-subtitles', 'sources'] }).matchAll(/<span>([^<]+)<\/span>/g)].map((m) => m[1])
    expect(labels).toEqual(['Library', 'Live', 'More'])
  })

  it('marks only the current page and leaves the running-jobs count to the header', () => {
    const html = bar(2, { name: 'live' })
    expect(html.match(/aria-current="page"/g)).toHaveLength(1)
    // More shows its word and nothing else.
    expect(html).toMatch(/<span>More<\/span><\/button>/)
  })
})

describe('NavGroups', () => {
  it('lists every visible registry item under the registry headings, in order', () => {
    const html = renderToStaticMarkup(withJobs(0, createElement(NavGroups, { route: library, context: ctx })))
    const groups = visibleRailGroups(ctx)
    const labels = groups.flatMap((g) => g.items.map((i) => i.item.label))
    const seen = [...html.matchAll(/<span class="rail-label">([^<]+)<\/span>/g)].map((m) => m[1].replace('&amp;', '&'))
    expect(seen).toEqual(labels)
    for (const g of groups) if (g.heading) expect(html).toContain(`>${g.heading}</h2>`)
  })

  it('marks only the current page and shows the Jobs badge while jobs run', () => {
    const html = renderToStaticMarkup(withJobs(2, createElement(NavGroups, { route: { name: 'jobs' }, context: ctx })))
    expect(html.match(/aria-current="page"/g)).toHaveLength(1)
    expect(html).toMatch(/aria-current="page"[^>]*>.*?<span class="rail-label">Jobs<\/span>/)
    expect(html).toContain('data-testid="rail-jobs-count"')
    expect(renderToStaticMarkup(withJobs(0, createElement(NavGroups, { route: { name: 'jobs' }, context: ctx })))).not.toContain('rail-jobs-count')
  })

  it('puts the current mark on the title row, not Library, while a title shows under Library', () => {
    const html = renderToStaticMarkup(withJobs(0, createElement(NavGroups, { route: { name: 'drama', id: 2, stage: null } as Route, context: ctx })))
    expect(html.match(/aria-current="page"/g)).toHaveLength(1)
    expect(html).toMatch(/<a class="rail-title"[^>]*aria-current="page"/)
  })

  it('shows 0 beside Jobs only in the listed menu, never with the running-count test id, and hides it from the name', () => {
    const at = (running: number, listed: boolean) => renderToStaticMarkup(withJobs(running, createElement(NavGroups, { route: library, context: ctx, listed })))
    expect(at(0, true)).toMatch(/<span class="rail-zero" data-testid="rail-jobs-zero" aria-hidden="true">0<\/span>/)
    expect(at(0, true)).not.toContain('rail-jobs-count')
    expect(at(0, false)).not.toContain('rail-zero')
    expect(at(2, true)).not.toContain('rail-zero')
    expect(at(2, true)).toContain('data-testid="rail-jobs-count"')
  })
})
