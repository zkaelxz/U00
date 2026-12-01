// Sites only a phone's web view can open (api/routers/phone_sites_routes.py): read for Browse on a phone, saved on the PC.
import { deleteJson, getJson, postJson, putJson, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

export type PhoneSiteRow = { id: number; name: string; url: string; lang: string }
export type PhoneSiteInput = { name: string; url: string; lang: string }

const BASE = '/api/sources/phone-sites'

export const listPhoneSites = (f?: Fetch) => getJson<PhoneSiteRow[]>(BASE, f)
export const addPhoneSite = (body: PhoneSiteInput, f?: Fetch) => postJson<PhoneSiteRow>(BASE, body, pcOnlyFetch(f))
export const changePhoneSite = (id: number, body: PhoneSiteInput, f?: Fetch) => putJson<PhoneSiteRow>(`${BASE}/${id}`, body, pcOnlyFetch(f))
export const removePhoneSite = (id: number, f?: Fetch) => deleteJson<unknown>(`${BASE}/${id}`, pcOnlyFetch(f))
