/* Which pages of a title the comic editor has changed since their typeset image was last rendered, and the background render that follows when they are left. */
import { useCallback, useEffect, useRef, useState } from 'react'

import { scanlateApi } from '../../api/scanlate'
import type { ScanlateJobStarted } from '../../types/scanlate'
import { renderWhenFree } from './editorState'

interface Opts {
  id: number
  pageId: number | null
  // The shown page's rev, and whether its selected box holds text not applied yet.
  rev: number | null
  dirty: boolean
  // The editor's own render job being watched: a leave-render waits until it is done.
  jobId: string | null
  onStarted: (jobId: string) => void
  onError: (e: unknown) => void
}

export function useLeaveRender({ id, pageId, rev, dirty, jobId, onStarted, onError }: Opts) {
  // A page's rev when first loaded or when this editor last got it rendered; a moved-on rev means
  // English the typeset image does not show yet.
  const [drawn, setDrawn] = useState<ReadonlyMap<number, number>>(new Map())
  // Pages whose render job failed (page id -> rev). Not retried by themselves, which would loop on a
  // lasting failure; Save page and leaving the editor take them again.
  const [failed, setFailed] = useState<ReadonlyMap<number, number>>(new Map())
  // Pages the watched job is drawing, so a failure can take their mark back.
  const inJob = useRef(new Map<number, number>())
  // Pages left while changed (page id -> rev then), waiting for one batched render: the render job is
  // exclusive per title, so one render per Next press would be refused while the last still runs.
  const pending = useRef(new Map<number, number>())
  // The first rev seen for a page is what its typeset image was rendered from.
  if (pageId !== null && rev !== null && !drawn.has(pageId)) setDrawn(new Map(drawn).set(pageId, rev))

  const markRendered = useCallback((pid: number, at: number) => {
    inJob.current.set(pid, at)
    setDrawn((m) => new Map(m).set(pid, at))
    setFailed((m) => new Map([...m].filter(([p]) => p !== pid)))
  }, [])
  const jobEnded = (ok: boolean) => {
    const batch = [...inJob.current]
    inJob.current.clear()
    if (!ok) setFailed((m) => new Map([...m, ...batch]))
  }

  const differs = (pid: number, at: number) => failed.has(pid) || (drawn.has(pid) && drawn.get(pid) !== at)
  const unrendered = pageId !== null && rev !== null && differs(pageId, rev)

  // Read at unmount and by the unload warning, not captured at mount.
  const latest = useRef({ dirty, pageId, unrendered, failed })
  useEffect(() => {
    latest.current = { dirty, pageId, unrendered, failed }
  })

  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      const l = latest.current
      if (!l.dirty && !l.unrendered && l.failed.size === 0 && pending.current.size === 0) return
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [])

  // Leaving the editor: render what changed. The editor's own render may still be running, so retry on 409.
  useEffect(
    () => () => {
      const l = latest.current
      const pages = new Set([...pending.current.keys(), ...l.failed.keys()])
      if (l.unrendered && l.pageId !== null) pages.add(l.pageId)
      if (pages.size > 0) void renderWhenFree(() => scanlateApi.render(id, null, undefined, [...pages]))
    },
    [id],
  )

  useEffect(() => {
    if (pending.current.size === 0 || jobId !== null) return
    const batch = new Map(pending.current)
    pending.current.clear()
    void renderWhenFree(() => scanlateApi.render(id, null, undefined, [...batch.keys()])).then((r) => {
      if ('job_id' in r) {
        for (const [pid, at] of batch) markRendered(pid, at)
        onStarted(r.job_id)
      } else {
        // Kept for the next Save page, which renders them too.
        for (const [pid, at] of batch) pending.current.set(pid, at)
        onError(r.error)
      }
    })
    // onStarted and onError only set state.
    // oxlint-disable-next-line react-hooks/exhaustive-deps
  }, [pageId, jobId, id])

  // Called as the editor leaves the shown page at `at`.
  const queueLeave = (at: number | null) => {
    if (pageId !== null && at !== null && differs(pageId, at)) pending.current.set(pageId, at)
  }
  // Save page: renders the shown page together with any pages left earlier.
  const renderNow = async (): Promise<ScanlateJobStarted> => {
    if (pageId === null) throw new Error('No page')
    const waiting = new Map([...failed, ...pending.current])
    waiting.delete(pageId)
    const started =
      waiting.size > 0 ? await scanlateApi.render(id, null, undefined, [...waiting.keys(), pageId]) : await scanlateApi.render(id, pageId)
    for (const [pid, at] of waiting) {
      markRendered(pid, at)
      pending.current.delete(pid)
    }
    pending.current.delete(pageId)
    if (rev !== null) markRendered(pageId, rev)
    return started
  }

  return { unrendered, markRendered, jobEnded, queueLeave, renderNow }
}
