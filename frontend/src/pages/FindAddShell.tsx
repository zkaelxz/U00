/*
 * The Add page's frame: one heading and two tabs, Add and Discover. Each tab keeps its own address
 * (#/make-subtitles, #/discover), so old links and bookmarks open their tab. Searching sites by name is Browse's.
 */
import type { ReactNode } from 'react'

import { PageShell } from '../components/PageShell'
import { PAGE_NAMES } from '../nav/navItems'
import { routeHref } from '../router'
import { useDeveloperMode } from '../hooks/developerMode'
import '../components/tabs.css'

type FindAddTab = 'add' | 'discover'

const FIND_ADD_TABS: { id: FindAddTab; label: string; href: string }[] = [
  { id: 'add', label: 'Add', href: routeHref({ name: 'make-subtitles' }) },
  { id: 'discover', label: 'Discover', href: routeHref({ name: 'discover' }) },
]

// Each tab keeps the line its page had before the tabs, so the header describes the tab that is open.
const TAB_META: Record<FindAddTab, string> = {
  add: `Add a video link, a file or a title by hand. A name opens ${PAGE_NAMES.browse}.`,
  discover: 'Find baihe titles online and add the ones you want.',
}

export function FindAddShell({ current, className, children }: { current: FindAddTab; className?: string; children: ReactNode }) {
  // Discover is a developer-only tab for now; with one tab left the strip would only be noise.
  const developerMode = useDeveloperMode()
  return (
    <PageShell
      width="wide"
      title={PAGE_NAMES.add}
      label={`${PAGE_NAMES.add} page`}
      meta={TAB_META[current]}
      className={className}
      tabs={developerMode && (
        <nav className="ui-tabs" aria-label={PAGE_NAMES.add}>
          {FIND_ADD_TABS.map((t) => (
            <a key={t.id} className="ui-tab" href={t.href} aria-current={t.id === current ? 'page' : undefined}>
              {t.label}
            </a>
          ))}
        </nav>
      )}
    >
      {children}
    </PageShell>
  )
}
