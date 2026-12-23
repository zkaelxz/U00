import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import type { SessionState } from '../../hooks/useSession'
import { SharingCard } from './SharingCard'

let session: SessionState
vi.mock('../../hooks/useSession', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../hooks/useSession')>()),
  useSession: () => session,
}))

const render = (permissions: string[]) => {
  session = { status: 'ready', me: { permissions, auth_enabled: true, signed_in: true } as Extract<SessionState, { status: 'ready' }>['me'] }
  return renderToStaticMarkup(<SharingCard />)
}

describe('SharingCard', () => {
  it('links to the People and access list for an admin and not for a member', () => {
    expect(render(['library.read', 'admin.users.read'])).toContain('href="#/admin?card=sharing"')
    expect(render(['library.read'])).not.toContain('#/admin')
  })
})
