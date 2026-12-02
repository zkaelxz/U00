// Sites only a phone's web view can open (api/routers/phone_sites_routes.py): read for Browse on a phone, saved on the PC.
import { deleteJson, getJson, postJson, putJson, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

export type PhoneSiteRow = { id: number; name: string; url: string; popular_url: string; latest_url: string; lang: string }
export type PhoneSiteInput = { name: string; popular_url: string; latest_url: string; lang: string }
export type PhoneSetupFile = { version: 1; phone_sites: PhoneSiteInput[]; allowed_hosts: string[] }
export type PhoneSetupResult = { sites_added: number; sites_skipped: number; hosts_added: number; extension_sites_added: number }

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`

/** The line shown after an import; extension sites are named only when the file carried some. */
export function setupSummary(r: PhoneSetupResult): string {
  const ext = r.extension_sites_added > 0 ? ` and ${plural(r.extension_sites_added, 'extension site', 'extension sites')}` : ''
  return `Added ${plural(r.sites_added, 'phone site', 'phone sites')} (skipped ${r.sites_skipped} already saved), ${plural(r.hosts_added, 'allowed site', 'allowed sites')}${ext}.`
}

const BASE = '/api/sources/phone-sites'

export const listPhoneSites = (f?: Fetch) => getJson<PhoneSiteRow[]>(BASE, f)
export const addPhoneSite = (body: PhoneSiteInput, f?: Fetch) => postJson<PhoneSiteRow>(BASE, body, pcOnlyFetch(f))
export const changePhoneSite = (id: number, body: PhoneSiteInput, f?: Fetch) => putJson<PhoneSiteRow>(`${BASE}/${id}`, body, pcOnlyFetch(f))
export const removePhoneSite = (id: number, f?: Fetch) => deleteJson<unknown>(`${BASE}/${id}`, pcOnlyFetch(f))

// The one file that carries the phone sites and the sites allowed from away between installs (PC only).
export const exportPhoneSetup = (f?: Fetch) => getJson<PhoneSetupFile>('/api/sources/phone-setup/export', pcOnlyFetch(f))
export const importPhoneSetup = (file: PhoneSetupFile, replace: boolean, f?: Fetch) =>
  postJson<PhoneSetupResult>('/api/sources/phone-setup/import', { file, replace }, pcOnlyFetch(f))
