// One tap makes the comic or novel title with its source link and follows it with Download new chapters on; shared by Find & Add results and Browse lists.
// A series on an English site is only followed instead (no title, nothing imported): it is read online and shows on the Following page.
import { useState } from 'react'

import { createDrama } from '../../api/library'
import { setTrackedAutoImport } from '../../api/sources'
import { trackSeries } from '../../api/sourcesImport'
import { ButtonLink } from '../../components/Button'
import { buttonClass } from '../../components/uiClasses'
import { useHolds } from '../../hooks/useHolds'
import { routeHref } from '../../router'
import type { SourceSummary } from '../../types/sources'
import { isEnglishSource } from '../following/followingModel'
import { kindOf } from './sourcesFormat'
import { newDramaRequest } from './urlImportFormat'

interface Entry { source: string; series_id: string; url: string }
/** What the open series page already shows, copied into the title so it is not typed again. */
export interface SeriesAbout { description: string | null; genres: string[] }

export function aboutFields(about: SeriesAbout | undefined) {
  const summary = (about?.description ?? '').trim().slice(0, 5000)
  const tags = (about?.genres ?? []).map((g) => g.trim().replace(/,/g, ' ')).filter(Boolean).join(', ').slice(0, 2000)
  return { ...(summary ? { summary } : {}), ...(tags ? { custom_tags: tags } : {}) }
}

export function useAddToLibrary(sources: SourceSummary[]) {
  const canCreate = useHolds('library.create')
  const [added, setAdded] = useState<Record<string, number>>({})
  const [adding, setAdding] = useState<string | null>(null)
  const [followedOnly, setFollowedOnly] = useState<Record<string, boolean>>({})
  const [addError, setAddError] = useState<unknown>(null)
  // The title shows at once; following reads the site's chapter list, which is slow, and may fail on its own.
  const [following, setFollowing] = useState<Record<string, 'pending' | 'done' | 'failed'>>({})

  function follow(key: string, entry: { source: string; series_id: string }, dramaId: number) {
    setFollowing((cur) => ({ ...cur, [key]: 'pending' }))
    const finish = (state: 'done' | 'failed') => setFollowing((cur) => ({ ...cur, [key]: state }))
    trackSeries(entry.source, entry.series_id, dramaId)
      .then(() => setTrackedAutoImport(entry.source, entry.series_id, true))
      .then(() => finish('done'), () => finish('failed'))
  }

  function addOne(entry: Entry, title: string, about?: SeriesAbout): Promise<void> {
    const key = `${entry.source}:${entry.series_id}`
    const src = sources.find((x) => x.name === entry.source)
    if (!src) return Promise.resolve()
    setAdding(key)
    setAddError(null)
    if (isEnglishSource(src)) {
      return trackSeries(entry.source, entry.series_id).then(
        () => { setAdding(null); setFollowedOnly((cur) => ({ ...cur, [key]: true })) },
        (e: unknown) => { setAdding(null); setAddError(e) },
      ).then(() => undefined)
    }
    return createDrama({ ...newDramaRequest(title, src.languages[0] ?? null, kindOf(src) === 'comics'), source_url: entry.url, translate_title: true, added_via: 'browse', ...aboutFields(about) }).then(
      (d) => {
        setAdding(null)
        setAdded((cur) => ({ ...cur, [key]: d.id }))
        follow(key, entry, d.id)
      },
      (e: unknown) => { setAdding(null); setAddError(e) },
    )
  }

  function add(entry: Entry, title: string, about?: SeriesAbout) {
    void addOne(entry, title, about)
  }

  /** One title after another, so the add state and a failure belong to a single title at a time. */
  async function addMany(items: { entry: Entry; title: string }[]) {
    for (const { entry, title } of items) await addOne(entry, title)
  }

  /** The add button, or the title's link and follow state once it is added; nothing for audio and video series. */
  function action(entry: Entry, title: string) {
    const key = `${entry.source}:${entry.series_id}`
    const src = sources.find((x) => x.name === entry.source)
    if (followedOnly[key]) {
      return <ButtonLink size="sm" variant="secondary" href={routeHref({ name: 'following' })}>In Following: Open</ButtonLink>
    }
    if (added[key] != null) {
      return (
        <>
          <ButtonLink size="sm" variant="secondary" href={routeHref({ name: 'drama', id: added[key], stage: null })}>In your Library: Open</ButtonLink>
          {following[key] === 'pending' && <span className="muted" role="status">Tracking new chapters…</span>}
          {following[key] === 'done' && <span className="muted">Tracked</span>}
          {following[key] === 'failed' && (
            <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => follow(key, entry, added[key])}>
              Follow for new chapters
            </button>
          )}
        </>
      )
    }
    if (canCreate && src && kindOf(src) !== 'media' && entry.url) {
      return (
        <button type="button" className={buttonClass('primary', 'sm')} disabled={adding !== null} onClick={() => add(entry, title)}>
          {adding === key ? 'Adding…' : isEnglishSource(src) ? 'Add to Following' : 'Add to Library'}
        </button>
      )
    }
    return null
  }

  /** What a cover grid shows for one title: the library id once added, and whether its add is running. */
  function stateOf(entry: Entry) {
    const key = `${entry.source}:${entry.series_id}`
    const src = sources.find((x) => x.name === entry.source)
    return {
      dramaId: added[key] ?? null,
      followed: !!followedOnly[key],
      target: isEnglishSource(src) ? 'Following' : 'Library',
      adding: adding === key,
      busy: adding !== null,
      canAdd: canCreate && !!src && kindOf(src) !== 'media' && !!entry.url,
    }
  }

  return { action, add, addMany, stateOf, addError, clearAddError: () => setAddError(null) }
}
