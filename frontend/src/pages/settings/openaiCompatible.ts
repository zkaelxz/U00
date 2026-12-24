// Pure text and state helpers for Settings > OpenAI-compatible server (OpenAICompatibleCard.tsx).
import { ApiError } from '../../api/client'
import { couldNotReachBaihe, keyWritesRefused, safeDetail, SESSION_ENDED } from '../../components/errorMessages'
import type { CompatibleModelList } from '../../types/engineRouting'
import type { SettingsOverview } from '../../types/settings'
import { checkEndpointUrl } from './preferences'

export const COMPATIBLE_ENGINE = 'openai_compatible'
export const COMPATIBLE_ADDRESS = 'openai_compatible_url'
export const COMPATIBLE_CARD = 'openai-compatible'

export interface CompatibleServer {
  address: string | null
  /** An address is set in .env that Baihe can't use, so it is not shown. */
  unusable: boolean
  hasKey: boolean
  model: string
  /** null: no server saved. */
  free: boolean | null
  /** On this PC or the home network, even if it passes text on to a paid cloud. */
  atHome: boolean
}

export function compatibleServer(s: SettingsOverview): CompatibleServer {
  const address = s.endpoints[COMPATIBLE_ADDRESS] ?? null
  return {
    address,
    unusable: !address && Boolean(s.engine_keys[COMPATIBLE_ADDRESS]),
    hasKey: Boolean(s.engine_keys[COMPATIBLE_ENGINE]),
    model: s.preferences[`${COMPATIBLE_ENGINE}_model`] ?? '',
    free: address ? s.openai_compatible_free : null,
    atHome: s.openai_compatible_at_home,
  }
}

export function serverSummary(s: CompatibleServer): string {
  if (!s.address) return 'Not set up'
  if (!s.model) return 'No model chosen yet'
  return `${s.free ? 'Free' : 'Paid'} · ${s.model}`
}

export function checkAddress(raw: string): string | null {
  const typed = raw.trim()
  if (typed && !/^https?:\/\//i.test(typed)) return 'Start the address with http:// or https://, such as http://localhost:1234/v1.'
  return typed ? checkEndpointUrl(typed) : 'Enter an address, or use Remove.'
}

export function costNote(free: boolean): string {
  return free
    ? "Free: this server is on your PC or home network. If it passes text on to a paid service, Baihe can't tell."
    : "Paid: the provider bills you, at prices Baihe doesn't know. Baihe counts tokens here, not dollars, so the monthly cap can't stop this engine's own spending: set a limit with the provider. The queue and other unattended work won't use it."
}

export const isUnencrypted = (s: CompatibleServer): boolean => !s.atHome && /^http:/i.test(s.address ?? '')

export function addressSavedNote(keyRemoved: boolean): string {
  return keyRemoved ? "Saved. The old server's key was removed, so add this server's key if it needs one." : 'Saved.'
}

/** What the list says, with the names Baihe had to leave out. */
export function modelListNote(list: CompatibleModelList): string {
  const left = list.hidden ? ` ${list.hidden} more ${list.hidden === 1 ? 'has a name' : 'have names'} Baihe can't use.` : ''
  if (!list.models.length) return `The server lists no models${list.hidden ? ' Baihe can use' : ''}. Type the model's name instead.${left}`
  return `The server lists ${list.models.length} model${list.models.length === 1 ? '' : 's'}.${left}`
}

/** The saved model is missing from the server's own list: most likely a typo, or another server's model. */
export const isUnlisted = (list: CompatibleModelList | null, model: string): boolean =>
  !!list && list.models.length > 0 && model !== '' && !list.models.includes(model)

// The sentences these calls fail with are the app's own, or a server's with the key, address and
// paths taken out, so they can be shown; safeDetail still drops anything key- or path-like.
export function compatibleError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.code === 'csrf_failed') return SESSION_ENDED
    if (err.status === 403) return keyWritesRefused()
    if (err.code === 'timeout') return "No answer yet. A server that is loading a large model can take a few minutes: wait a little, then try again."
    if (err.status === 0) return couldNotReachBaihe()
    const said = [400, 409, 422, 503].includes(err.status) ? safeDetail(err.message) : null
    if (said) return said
  }
  return "That didn't work. Check the address, key and model, then try again."
}
