// POST /api/media/dramas/{id}/translate-area: English for a dragged box of the title's own video at one moment.
import type { Fetch } from './client'
import { postJson } from './client'

export interface AreaBox { x: number; y: number; w: number; h: number }
export interface AreaRegion extends AreaBox { english: string }
export interface AreaAnswer { regions: AreaRegion[]; read: boolean; stopped?: string }

export const translateArea = (dramaId: number, time: number, box: AreaBox, f?: Fetch) =>
  postJson<AreaAnswer>(`/api/media/dramas/${dramaId}/translate-area`, { time, box }, f)

export interface FollowAnswer { changed: boolean; text?: string; english?: string }

/** One step of keep-translating: the English only comes back when the box's text differs from `lastText`. */
export const followArea = (dramaId: number, time: number, box: AreaBox, lastText: string, f?: Fetch) =>
  postJson<FollowAnswer>(`/api/media/dramas/${dramaId}/follow-area`, { time, box, last_text: lastText }, f)
