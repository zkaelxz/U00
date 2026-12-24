/*
 * The header Jobs button: what is running now. A count badge (hidden at zero) and a
 * small panel with the running and waiting jobs, with Cancel for the ones the viewer
 * may stop, an admin's GPU line on top and a link to the jobs that need a look. What
 * finished is the bell's; the record, and permanent delete, are the Jobs page's.
 *
 * The list comes from the shared useJobs hook, the same one the Jobs page
 * reads. A failed read keeps the last list and says so; a refusal
 * (401/403) or a server without the route (404) hides the button.
 */
import { useCallback, useEffect, useId, useRef, useState } from 'react'

import { api } from '../api/client'
import { cancelJob, dropQuickRead, forceStopJob } from '../api/jobs'
import { ConfirmButton } from './ConfirmButton'
import { usePopoverDismiss } from '../hooks/usePopoverDismiss'
import { jobsRefusal, useJobs, useNow } from '../hooks/useJobs'
import { useHolds } from '../hooks/useHolds'
import { useQuickReadRuns } from '../hooks/useQuickReadRuns'
import { runLabel } from '../pages/jobs/quickReadLabel'
import { cancelsAnyJob, useSession } from '../hooks/useSession'
import { jobDetail, jobStatusLabel, jobTitledName, plainJobText } from '../pages/diagnosticsFormat'
import { attentionJobs, jobLinks } from '../pages/jobs/jobsFilter'
import { GpuLine } from '../pages/libraryParity/GpuLine'
import { routeHref, type Route } from '../router'
import { CANCEL_RULE_NOTE, FORCE_STOP_HINT, cancelHint, offersCancel, offersForceStop, shownStatus, type JobRecord } from '../types/jobs'
import { Badge } from './Badge'
import { statusTone } from './labels'
import { attentionLinkText, badgeText, elapsedText, jobsButtonLabel, menuJobs, timeLeftText } from './jobsMenuState'
import { buttonClass } from './uiClasses'
import { iconProps } from './iconProps'
import './jobsMenu.css'

// A job name opens its stage, or its title when the kind has no stage, or the page the server says a title-less job belongs to, or else the Jobs page.
const jobTarget = (j: JobRecord): Route => {
  const links = jobLinks(j)
  return links.stage?.route ?? links.title ?? { name: 'jobs' }
}

const PANEL_REM = 24 // .jobs-panel width in jobsMenu.css
const GUTTER = 16

function panelFitsLeftwards(el: HTMLElement | null): boolean | null {
  if (!el || typeof window === 'undefined') return null
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16
  const width = Math.min(PANEL_REM * rem, window.innerWidth - 2 * GUTTER)
  return el.getBoundingClientRect().right - width >= GUTTER
}

export function JobsMenu() {
  const anyJob = cancelsAnyJob(useSession())
  // GET /api/diagnostics/resources needs admin.diagnostics.read, which an admin keeps away from the PC; members see no GPU line.
  const canSeeGpu = useHolds('admin.diagnostics.read')
  const { jobs: loaded, error, reload } = useJobs()
  const jobs = loaded ?? []
  const { runs: quickRuns, reload: reloadQuick } = useQuickReadRuns()
  const [open, setOpen] = useState(false)
  const [alignStart, setAlignStart] = useState(false)
  const [titles, setTitles] = useState<ReadonlyMap<number, string>>(new Map())
  const wrap = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const panelId = useId()

  const active = menuJobs(jobs)
  const running = active.length + quickRuns.length
  const now = useNow(open)

  // Names of the titles the jobs run on, read once when the panel first opens; a failed read leaves the plain job names.
  const titlesAsked = useRef(false)
  useEffect(() => {
    if (!open || titlesAsked.current) return
    titlesAsked.current = true
    api.listDramas({ progress: 'false' }).then(
      (r) => setTitles(new Map(r.items.map((d) => [d.id, d.title_en || d.title_zh || `#${d.id}`]))),
      () => undefined,
    )
  }, [open])

  // Close on a click elsewhere or Escape, like the bell.
  const closePanel = useCallback(() => setOpen(false), [])
  usePopoverDismiss(open, wrap, button, closePanel)

  if (jobsRefusal(error) !== null) return null
  const attention = open ? attentionJobs(jobs, now).length : 0
  const cancellable = (j: JobRecord) => offersCancel(j, anyJob)

  const toggle = () => {
    if (!open) setAlignStart(panelFitsLeftwards(button.current) === false)
    setOpen(!open)
  }
  const dropQuick = async (runId: string) => {
    try {
      await dropQuickRead(runId)
    } catch {
      // quiet: the list below shows what the PC says
    }
    void reloadQuick()
  }
  const cancel = async (id: string, action: (id: string) => Promise<unknown> = cancelJob) => {
    try {
      await action(id)
    } catch {
      // quiet: the list below shows what the server says
    }
    reload()
  }

  return (
    <div className="jobs-menu" ref={wrap}>
      <button
        ref={button}
        type="button"
        className="jobs-menu-btn hb-box"
        title="Jobs"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={toggle}
      >
        {/* The Jobs list, not the Menu button's three plain bars. */}
        <svg className="hb-icon" {...iconProps(18)}>
          <path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01" />
        </svg>
        {running > 0 && (
          <span className="jobs-count" aria-hidden="true" data-testid="jobs-count">
            <Badge tone="accent">{badgeText(running)}</Badge>
          </span>
        )}
        {/* Named by its content, not aria-label: with the count on show, a name that doesn't hold what is seen fails voice control. */}
        <span className="visually-hidden">{jobsButtonLabel(running)}</span>
      </button>
      {open && (
        <div className={alignStart ? 'jobs-panel align-start' : 'jobs-panel'} id={panelId} role="region" aria-labelledby={`${panelId}-title`}>
          <p className="jobs-panel-title" id={`${panelId}-title`}>
            Jobs
          </p>
          {canSeeGpu && <GpuLine />}
          {quickRuns.length > 0 && (
            <section aria-label="Quick read" data-testid="jobs-quick-reads">
              <p className="jobs-note">Quick read, working on the PC</p>
              <ul className="jobs-list">
                {quickRuns.map((r) => (
                  <li key={r.run_id} className="jobs-item">
                    <p className="jobs-item-name">{runLabel(r)}</p>
                    <div className="jobs-item-meta">
                      <span>{r.pages_left} of {r.pages_received} pages left</span>
                      {anyJob && (
                        <button type="button" className={buttonClass('secondary', 'sm', 'jobs-cancel')} aria-label={`Drop ${runLabel(r)}`} onClick={() => void dropQuick(r.run_id)}>
                          Drop
                        </button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
              <p className="jobs-foot">
                <a href={routeHref({ name: 'jobs', view: 'quick' })} onClick={() => setOpen(false)}>All Quick reads</a>
              </p>
            </section>
          )}
          {active.length === 0 && quickRuns.length > 0 ? null : active.length === 0 ? (
            <p className="muted jobs-empty">{loaded !== null ? 'Nothing running or waiting.' : error ? 'Could not load jobs.' : 'Loading…'}</p>
          ) : (
            <ul className="jobs-list">
              {active.map((j) => {
                const name = jobTitledName(j, titles)
                const detail = jobDetail(j)
                return (
                  <li key={j.job_id} className="jobs-item">
                    <p className="jobs-item-name">
                      <a href={routeHref(jobTarget(j))} onClick={() => setOpen(false)}>{name}</a>
                    </p>
                    <div className="jobs-item-meta">
                      <Badge tone={statusTone(shownStatus(j))}>{jobStatusLabel(j)}</Badge>
                      <span>{elapsedText(j, now)}</span>
                      {timeLeftText(j, now) && <span>{timeLeftText(j, now)}</span>}
                      {cancellable(j) && (
                        <button type="button" className={buttonClass('secondary', 'sm', 'jobs-cancel')} aria-label={`Cancel ${name}`} title={cancelHint(j.job_id)} onClick={() => void cancel(j.job_id)}>
                          Cancel
                        </button>
                      )}
                    </div>
                    {offersForceStop(j, anyJob) && (
                      <div className="jobs-item-meta">
                        <ConfirmButton name={name} label="Force stop…" verb="force stop" confirmLabel="Confirm force stop" onConfirm={() => void cancel(j.job_id, forceStopJob)} />
                        <span className="muted jobs-note">{FORCE_STOP_HINT}</span>
                      </div>
                    )}
                    {detail && <span className="muted jobs-note">{plainJobText(detail)}</span>}
                  </li>
                )
              })}
            </ul>
          )}
          {active.some((j) => !cancellable(j)) && <p className="jobs-note">{CANCEL_RULE_NOTE}</p>}
          {loaded !== null && error != null && <p className="jobs-note" role="status">Couldn't refresh. This list may be out of date.</p>}
          {attention > 0 && (
            <p className="jobs-foot">
              <a href={routeHref({ name: 'jobs', view: 'attention' })} onClick={() => setOpen(false)}>{attentionLinkText(attention)}</a>
            </p>
          )}
          <p className="jobs-foot">
            <a href={routeHref({ name: 'jobs' })} onClick={() => setOpen(false)}>
              All jobs
            </a>
          </p>
        </div>
      )}
    </div>
  )
}
