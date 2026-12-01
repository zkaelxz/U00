// Sign-in (Google, household allowlist). The server does the whole OAuth
// dance; the browser only reads /api/auth/me, navigates to /api/auth/login
// and posts /api/auth/logout. No token, client id or secret reaches here.

import { apiUrl, getJson, postJson, putJson, type Fetch } from './client'

export interface AuthUser {
  id: number | null
  email: string | null
  display_name: string | null
  is_admin: boolean
  is_local_owner: boolean
}

export interface AuthMe {
  auth_enabled: boolean
  signed_in: boolean
  // False when auth is on but the PC has no Google client configured yet.
  sign_in_configured: boolean
  zone: string | null
  user: AuthUser | null
  permissions: string[]
  // A usable Ollama key of the signed-in person's own (Settings > Your Ollama key).
  own_ollama_key?: boolean
  // Their own monthly limit for paid engines is used up, so engines.paid is left out of permissions.
  paid_limit_reached?: boolean
  // What the account saved on any device; absent until it has saved something.
  preferences?: AccountPreferences
  // A signed-in member's own limits; absent for an admin and the PC owner.
  limits?: MemberLimits
}

/** A limit is null when the PC owner set none. */
export interface MemberLimits {
  daily_job_limit: number | null
  jobs_today: number
  monthly_paid_cap_usd: number | null
  month_paid_spend_usd: number
  title_limit: number
  titles_owned: number
}

export const me = (f?: Fetch) => getJson<AuthMe>('/api/auth/me', f)

/** What an account keeps on the server so it follows the person to any device (absent until chosen). */
export interface AccountPreferences {
  theme?: 'system' | 'light' | 'dark' | 'sepia' | 'oled'
  live_focus?: boolean
  reader_look?: ReaderLookWire
}

/** The comic reader's look as the server keeps it (`background` is "app" where the reader follows the theme). */
export interface ReaderLookWire {
  tap_zones?: 'thirds' | 'sides' | 'off'
  background?: 'app' | 'white' | 'grey' | 'black'
  page_number?: boolean
  keep_awake?: boolean
  brightness?: number
  colour?: 'none' | 'grayscale' | 'invert'
  invert_taps?: boolean
  crop_borders?: boolean
  trim_ads?: boolean
}

export const putPreferences = (prefs: AccountPreferences, f?: Fetch) =>
  putJson<AccountPreferences>('/api/auth/preferences', prefs, f)

export const logout = (f?: Fetch) => postJson<unknown>('/api/auth/logout', undefined, f)

/**
 * Where to come back to after Google: a same-site relative path. Anything
 * that isn't "/..." (or is "//host", "/\\host", or has a control character
 * or space, which browsers strip or rewrite: "/\t/host" becomes "//host")
 * falls back to "/"; the server checks this again.
 */
// eslint-disable-next-line no-control-regex -- matching them is the point
const UNSAFE_CHARS = /[\\\s\u0000-\u001f\u007f]/

export function safeReturnTo(path: string | null | undefined): string {
  if (!path || !path.startsWith('/') || path.startsWith('//') || UNSAFE_CHARS.test(path)) return '/'
  return path
}

/** The top-level navigation that starts sign-in (the server redirects to Google). */
export function loginHref(returnTo: string): string {
  return apiUrl(`/api/auth/login?return_to=${encodeURIComponent(safeReturnTo(returnTo))}`)
}

type LoginErrorCode = 'denied' | 'not_allowed' | 'expired' | 'provider_error'

const LOGIN_ERRORS: Record<LoginErrorCode, string> = {
  denied: 'Sign-in was cancelled. You can try again.',
  not_allowed: "That Google account isn't on this household's list. Ask the PC owner to add it.",
  expired: 'The sign-in took too long and expired. Please try again.',
  provider_error: "Google sign-in didn't work just now. Please try again in a moment.",
}

const GENERIC_LOGIN_ERROR = "Sign-in didn't work. Please try again."

/** The `login_error` code from a query string ("?login_error=denied"), or null. */
export function readLoginError(search: string): string | null {
  const code = new URLSearchParams(search).get('login_error')
  return code ? code : null
}

/** A plain message for a `login_error` code; unknown codes get a generic one. */
export function loginErrorMessage(code: string): string {
  return Object.prototype.hasOwnProperty.call(LOGIN_ERRORS, code)
    ? LOGIN_ERRORS[code as LoginErrorCode]
    : GENERIC_LOGIN_ERROR
}
