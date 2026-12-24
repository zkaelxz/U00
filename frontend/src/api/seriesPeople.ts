import type { SeriesCharacter, SeriesPersonPicture } from '../types/autotuneGlossary'
import { apiUrl, deleteJson, postJson, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

// Add and edit a series' people (api/routers/series_people_routes.py,
// lines.edit). A person is addressed by id; deleting one stays in stageDeletes.
export interface SeriesPersonCreate {
  character_name: string
  pronouns?: string
  aliases?: string
  notes?: string
}

/** Omitted = leave alone, "" = clear (the name can't be blank). */
export type SeriesPersonUpdate = Partial<SeriesPersonCreate>

export const addSeriesPerson = (seriesId: number, body: SeriesPersonCreate, f?: Fetch) =>
  postJson<SeriesCharacter>(`/api/characters/series/${seriesId}/characters`, body, f)

export const updateSeriesPerson = (seriesId: number, characterId: number, body: SeriesPersonUpdate, f?: Fetch) =>
  postJson<SeriesCharacter>(`/api/characters/series/${seriesId}/characters/${characterId}`, body, f)

const picturePath = (seriesId: number, characterId: number) => `/api/characters/series/${seriesId}/characters/${characterId}/picture`

/** The <img> src of a person's reference picture. `version` is their picture_version: a replaced picture has another one, so it loads again. */
export const seriesPersonPictureUrl = (seriesId: number, characterId: number, version: string) =>
  apiUrl(`${picturePath(seriesId, characterId)}?v=${encodeURIComponent(version)}`)

/** Cuts the box (in the page's own pixels) out of a comic page as the person's picture; the page itself is not changed. */
export const setSeriesPersonPicture = (seriesId: number, characterId: number, body: SeriesPersonPicture, f?: Fetch) =>
  postJson<SeriesCharacter>(picturePath(seriesId, characterId), body, f)

/** Only the PC may (local_only), like deleting the person. */
export const removeSeriesPersonPicture = (seriesId: number, characterId: number, f?: Fetch) =>
  deleteJson<SeriesCharacter>(picturePath(seriesId, characterId), pcOnlyFetch(f))
