/*
 * The PC window's Owner/Guest profile (POST /api/pc-profile*, PC-only; the state arrives in GET /api/meta).
 * With a PIN set the PC opens on Guest, which leaves private titles out of
 * every list; the Owner profile needs the PIN. This hides titles from view;
 * it is not a lock on the data.
 */
import { postJson } from './client'
import { pcOnlyFetch } from './pcOnly'
import { browserSession } from './sessionStore'

export type PcProfileStatus = { pin_set: boolean; guest: boolean }

const PICKED_KEY = 'baihe.pcProfilePicked'

export const unlockPcProfile = (pin: string) =>
  postJson<PcProfileStatus>('/api/pc-profile/unlock', { pin }, pcOnlyFetch())
export const lockPcProfile = () => postJson<PcProfileStatus>('/api/pc-profile/lock', undefined, pcOnlyFetch())
export const clearPcProfilePin = (pin: string) =>
  postJson<PcProfileStatus>('/api/pc-profile/clear', { pin }, pcOnlyFetch())
export const setPcProfilePin = (newPin: string, currentPin?: string, hideExisting = false) =>
  postJson<PcProfileStatus & { hidden: number }>(
    '/api/pc-profile/pin',
    { new_pin: newPin, current_pin: currentPin ?? null, hide_existing: hideExisting },
    pcOnlyFetch(),
  )

function pickedValue(): string | null {
  try {
    return browserSession()?.getItem(PICKED_KEY) ?? null
  } catch {
    return null
  }
}

/** Whether this tab already chose a profile; a new tab asks again. */
export function profilePicked(): boolean {
  const v = pickedValue()
  return v === '1' || v === 'owner'
}

/** The server holds Owner in memory only, so a tab that unlocked Owner must notice when the server is back on Guest. */
export function pickedOwner(): boolean {
  return pickedValue() === 'owner'
}

/** True when the picker must show: nothing picked yet, or Owner was picked here but the server is on Guest again.
 * Guest lists only shared titles, so carrying on would show an empty Library with no error. */
export function needsProfilePick(status: PcProfileStatus | null, picked: boolean, owner: boolean): boolean {
  if (!status?.pin_set) return false
  return !picked || (owner && status.guest)
}

export function rememberProfilePicked(picked: boolean, owner = false): void {
  try {
    if (picked) browserSession()?.setItem(PICKED_KEY, owner ? 'owner' : '1')
    else browserSession()?.removeItem(PICKED_KEY)
  } catch {
    // Storage blocked: the picker just shows again on reload.
  }
}

export function validPin(pin: string): boolean {
  return /^[0-9]{6,12}$/.test(pin)
}
export const PIN_HINT = 'Use 6 to 12 digits.'
