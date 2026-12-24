import { afterEach, describe, expect, it } from 'vitest'

import type { AuthMe } from '../api/auth'
import { ApiError } from '../api/client'
import { resetSessionForTests } from '../hooks/useSession'
import { errorAction } from './errorActions'
import { describeError, MISSING_PACKAGE_TITLE } from './errorMessages'

const dep = (details: Record<string, unknown>, message = 'x') => new ApiError(503, { code: 'dependency_unavailable', message, details })

describe('the error heading follows the cause', () => {
  it('a missing Hugging Face token is a token heading with a Settings action, not "not installed"', () => {
    const err = dep({ reason: 'no_token', engine: 'Hugging Face' }, 'No Hugging Face token is configured. Add it in Settings.')
    const { title, detail } = describeError(err)
    expect(title).toBe('No Hugging Face token is set. Add it in Settings.')
    expect(title).not.toMatch(/not installed/)
    expect(detail).toBeNull()
    expect(errorAction(err)).toEqual({ label: 'Open Settings', href: '#/settings' })
  })

  it('a missing key keeps its heading and action', () => {
    const err = dep({ reason: 'no_key', engine: 'groq' })
    expect(describeError(err).title).toBe('No key is set for Groq. Add it in Settings.')
    expect(errorAction(err)?.href).toBe('#/settings')
  })

  it("an OpenAI-compatible server that isn't set up is a server heading, and its action opens its card", () => {
    const err = dep({ reason: 'no_key', engine: 'openai_compatible' })
    expect(describeError(err).title).toBe('The OpenAI-compatible server is not set up. Add its address and model in Settings.')
    expect(errorAction(err)).toEqual({ label: 'Open Settings', href: '#/settings?card=openai-compatible' })
  })

  it('a missing package says install, with the package picked in Diagnostics', () => {
    const err = dep({ reason: 'missing_package', package: 'paddleocr' }, 'The paddle OCR backend needs paddleocr. Install it in Diagnostics.')
    expect(describeError(err).title).toBe(MISSING_PACKAGE_TITLE)
    expect(errorAction(err)).toEqual({ label: 'Open Diagnostics', href: '#/diagnostics?card=packages&package=paddleocr' })
  })

  it('never builds a link from odd text', () => {
    expect(errorAction(dep({ reason: 'missing_package', package: '../../etc' }))?.href).toBe('#/diagnostics?card=packages')
    expect(errorAction(dep({ reason: 'missing_package', package: { x: 1 } }))?.href).toBe('#/diagnostics?card=packages')
  })

  it('has no action for an error without a known cause', () => {
    expect(errorAction(dep({}))).toBeNull()
    expect(errorAction(new ApiError(500, { code: 'unsupported_operation', message: 'x' }))).toBeNull()
  })

  it('links an internal error to the log', () => {
    expect(errorAction(new ApiError(500, { code: 'internal_error', message: 'x' }))).toEqual({ label: 'Open the log', href: '#/diagnostics?card=log' })
  })
})

describe('no link to a page the viewer cannot open', () => {
  afterEach(() => resetSessionForTests())
  const member = (permissions: string[]): AuthMe => ({
    auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'internet', permissions,
    user: { id: 2, email: 'member@example.com', display_name: 'Member', is_admin: false, is_local_owner: false },
  } as AuthMe)

  it('a member gets no Open Settings or Open Diagnostics button', () => {
    resetSessionForTests({ status: 'ready', me: member(['lines.edit']) })
    expect(errorAction(dep({ reason: 'no_key', engine: 'groq' }))).toBeNull()
    expect(errorAction(dep({ reason: 'missing_package', package: 'paddleocr' }))).toBeNull()
  })

  it('an account with the rights keeps them', () => {
    resetSessionForTests({ status: 'ready', me: member(['admin.settings', 'admin.diagnostics']) })
    expect(errorAction(dep({ reason: 'no_key', engine: 'groq' }))?.label).toBe('Open Settings')
    expect(errorAction(dep({ reason: 'missing_package', package: 'paddleocr' }))?.label).toBe('Open Diagnostics')
  })
})
