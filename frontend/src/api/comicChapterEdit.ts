import type { ComicChapterDeleteResult, ComicChapterOrderResult } from '../types/titleRestructure'
import { postJson, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

// api/routers/drama_routes.py: both PC only. `order` is every chapter id of the title in the new order.
export const reorderComicChapters = (dramaId: number, order: string[], f?: Fetch) =>
  postJson<ComicChapterOrderResult>(`/api/dramas/${dramaId}/chapters/reorder`, { order }, pcOnlyFetch(f))

export const deleteComicChapters = (dramaId: number, chapterIds: string[], f?: Fetch) =>
  postJson<ComicChapterDeleteResult>(
    `/api/dramas/${dramaId}/chapters/delete`,
    { chapter_ids: chapterIds, confirm: true },
    pcOnlyFetch(f),
  )
