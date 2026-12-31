/*
 * #/jobs: every job the server lists for this viewer, filterable, with
 * Cancel, PC-only Delete and a link to the stage that started each one.
 * There is no Retry: re-running means opening the stage and pressing its
 * primary, which keeps the cost and engine checks in one place.
 */
import { Fragment, useEffect, useMemo, useRef, useState, type Ref } from 'react'

import { api } from '../api/client'
import { cancelJob, clearFinishedJobs, deleteJob, forceStopJob, getQueueSummary } from '../api/jobs'
import { Badge } from '../components/Badge'
import { ButtonLink } from '../components/Button'
import { Card } from '../components/Card'
import { useDeveloperMode } from '../hooks/developerMode'
import { ConfirmButton } from '../components/ConfirmButton'
import { PageShell } from '../components/PageShell'
import { ErrorBanner } from '../components/ErrorBanner'
import { RetryBanner } from '../components/RetryBanner'
import { EmptyState } from '../components/EmptyState'
import { statusTone } from '../components/labels'
import { buttonClass } from '../components/uiClasses'
import { useJobs, jobsRefusal, useNow } from '../hooks/useJobs'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { usePersistedState } from '../hooks/usePersistedState'
import { usePcOnly } from '../hooks/usePcOnly'
import { cancelsAnyJob, useSession } from '../hooks/useSession'
import { routeHref, useRoute, type Route } from '../router'
import {
  CANCEL_RULE_NOTE, FORCE_STOP_HINT, attentionText, cancelHint, cancelNeedsConfirm, detailBeyondOutcome, jobOutcomeDetail, jobOutcomeText, offersCancel, offersForceStop, queueLine, queuePlace,
  shownStatus, type JobQueueSummary, type JobRecord,
} from '../types/jobs'
import { formatJobDuration, isActive, isFinished, jobBaseName, jobTimeLeftText, jobDetail, jobStatusLabel, jobTitledName, plainJobText } from './diagnosticsFormat'
import { JobStagesPanel } from './diagnostics/JobStagesPanel'
import { ActivityLog } from './jobs/ActivityLog'
import { JobQueue } from './jobs/JobQueue'
import { QuickReadCacheCard } from './jobs/QuickReadCacheCard'
import { QuickReadRuns } from './jobs/QuickReadRuns'
import { Tabs } from '../components/Tabs'
import { Toggle } from '../components/Toggle'
import { tabButtonId, tabPanelId } from '../components/tabIds'
import { RunSettings } from './jobs/RunSettings'
import {
  KIND_OPTIONS, NO_FILTERS, RANGE_OPTIONS, STATUS_CHIPS, attentionJobs, effectiveStatus, filterJobs, hasActiveFilters, jobLinks, withLinkedJob,
  normalizeFilters, normalizeSort, progressPercent, relativeTime, sortJobs, statusCounts,
  type JobFilters, type KindFilter, type RangeFilter, type SortDir, type SortKey,
} from './jobs/jobsFilter'
import { SettingsMentions } from '../components/SettingLink'
import './jobs/jobs.css'
import { useInterval } from '../hooks/useInterval'

// The list is capped until asked for more: the endpoint has no paging yet.
const PAGE = 50
const QUEUE_POLL_MS = 15_000

const REFUSED_TEXT: Record<number, string> = {
  404: "This server doesn't list jobs.",
  403: "You can't see jobs here.",
  401: 'Sign in to see jobs.',
}

const fullTime = (sec: number) => new Date(sec * 1000).toLocaleString()

// A link to an address already shown fires no hashchange, so the address follows the page: the tab picked by hand, and no
// view=attention once it has been gone to.
const rewriteAddress = (to: Route) => window.history.replaceState(window.history.state, '', routeHref(to))

type JobsTab = 'jobs' | 'quick'
const JOB_TABS: { id: JobsTab; label: string }[] = [{ id: 'jobs', label: 'Jobs' }, { id: 'quick', label: 'Quick read' }]

const tabOfRoute = (route: Route): JobsTab => (route.name === 'jobs' && route.view === 'quick' ? 'quick' : 'jobs')

export default function JobsPage() {
  const { jobs, error, reload } = useJobs()
  const session = useSession()
  const anyJob = cancelsAnyJob(session)
  const authOn = session.status === 'ready' && session.me.auth_enabled
  const pc = usePcOnly()
  const phone = useMediaQuery('(max-width: 640px)')
  const [stored, setStored] = usePersistedState<JobFilters>('jobs.filters', NO_FILTERS)
  const filters = useMemo(() => normalizeFilters(stored), [stored])
  const [storedSort, setSort] = usePersistedState<{ key: SortKey; dir: SortDir }>('jobs.sort', { key: 'default', dir: 'desc' })
  const sort = useMemo(() => normalizeSort(storedSort), [storedSort])
  const [limit, setLimit] = useState(PAGE)
  const route = useRoute()
  const [tab, setTab] = useState(() => tabOfRoute(route))
  const [queueShown, setQueueShown] = useState(false)
  const [addSignal, setAddSignal] = useState(0)
  const [titles, setTitles] = useState<ReadonlyMap<number, string>>(new Map())
  const [actionError, setActionError] = useState<unknown>(null)
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set())
  const [queue, setQueue] = useState<JobQueueSummary | null>(null)
  const linked = route.name === 'jobs' ? route.job ?? null : null
  const linkedDone = useRef<string | null>(null)

  // Titles come from the library list; a failed read just leaves the Title column blank.
  useEffect(() => {
    api.listDramas({ progress: 'false' }).then(
      (r) => setTitles(new Map(r.items.map((d) => [d.id, d.title_en || d.title_zh || `#${d.id}`]))),
      () => undefined,
    )
  }, [])

  const all = jobs ?? []
  // Re-read the queue when a job starts, waits or ends here, and every
  // QUEUE_POLL_MS while the page is visible: other people's jobs move the
  // counts without changing this list.
  const statusKey = all.map((j) => `${j.job_id}:${j.status}`).join(',')
  const loaded = jobs !== null
  const [queueTick, setQueueTick] = useState(0)
  const [retries, setRetries] = useState(0)
  useInterval(() => setQueueTick((n) => n + 1), QUEUE_POLL_MS, { pauseWhenHidden: true })
  useEffect(() => {
    if (!loaded) return
    getQueueSummary().then(setQueue, () => setQueue(null))
  }, [statusKey, loaded, queueTick])
  const places = useMemo(() => new Map((queue?.mine ?? []).map((m) => [m.job_id, m.position])), [queue])
  const anyActive = all.some((j) => isActive(j.status))
  const now = useNow(anyActive)
  const refused = jobsRefusal(error)
  const patch = (p: Partial<JobFilters>) => setStored({ ...filters, ...p })

  const status = effectiveStatus(filters, all)
  const counts = statusCounts(all)
  // A remembered chip that matches nothing (Failed 0) would open the page on "No jobs match"; drop it once, when the first list arrives.
  const staleChecked = useRef(false)
  useEffect(() => {
    if (jobs === null || staleChecked.current) return
    staleChecked.current = true
    if (filters.status && counts[filters.status] === 0) setStored({ ...filters, status: '' })
  }, [jobs, filters, counts, setStored])
  const matching = sortJobs(filterJobs(all, filters, titles, now), sort.key, sort.dir, now)
  const shown = withLinkedJob(matching.slice(0, Math.max(limit, matching.filter((j) => isActive(j.status)).length)), all, linked)
  // A link to one job (a title page's "See details") opens its details once and brings them into view.
  const linkedShown = linked !== null && shown.some((j) => j.job_id === linked)
  useEffect(() => {
    if (!linked || !linkedShown || linkedDone.current === linked) return
    linkedDone.current = linked
    setOpen((cur) => new Set(cur).add(linked))
  }, [linked, linkedShown])
  const linkedScrolled = useRef<string | null>(null)
  useEffect(() => {
    if (!linked || linkedScrolled.current === linked || !open.has(linked)) return
    const el = document.querySelector(`[data-testid="job-details-${CSS.escape(linked)}"]`)
    if (!el) return
    linkedScrolled.current = linked
    el.scrollIntoView({ block: 'center' })
  }, [linked, open])
  const cancellable = (j: JobRecord) => isActive(j.status) && offersCancel(j, anyJob)
  const finishedCount = counts.finished + counts.failed + counts.cancelled

  // Deliberately blind to the chips, search, kind and Mine: a filter must not hide a failure.
  const attention = attentionJobs(all, now)

  async function run(action: () => Promise<unknown>) {
    try {
      await action()
      setActionError(null)
    } catch (e) {
      setActionError(e)
    }
    reload()
  }
  const pickTab = (next: JobsTab) => {
    if (next === tab) return
    setTab(next)
    // The queue mounts again with the tab: a signal left above 0 would open its form.
    setAddSignal(0)
  }
  // A link followed while the page is open (the header panel's) picks the tab too.
  const [seenRoute, setSeenRoute] = useState(route)
  if (seenRoute !== route) {
    setSeenRoute(route)
    if (route.name === 'jobs') pickTab(tabOfRoute(route))
  }
  const attentionCard = useRef<HTMLDivElement>(null)
  const wentToAttention = useRef<Route | null>(null)
  useEffect(() => {
    // Spent on the first list even when nothing needs attention, so a job that fails later does not move the page.
    if (route.name !== 'jobs' || route.view !== 'attention' || !loaded || wentToAttention.current === route) return
    wentToAttention.current = route
    rewriteAddress({ name: 'jobs' })
    attentionCard.current?.scrollIntoView({ block: 'start' })
    attentionCard.current?.focus({ preventScroll: true })
  }, [route, loaded])
  const toggle = (id: string) =>
    setOpen((cur) => {
      const next = new Set(cur)
      if (!next.delete(id)) next.add(id)
      return next
    })
  const sortBy = (key: 'started' | 'duration') =>
    setSort(sort.key === key ? { key, dir: sort.dir === 'desc' ? 'asc' : 'desc' } : { key, dir: 'desc' })

  const rowProps = {
    now, titles, authOn, pc, open, places,
    cancellable,
    forceStoppable: (j: JobRecord) => offersForceStop(j, anyJob),
    onToggle: toggle,
    onCancel: (id: string) => void run(() => cancelJob(id)),
    onForceStop: (id: string) => void run(() => forceStopJob(id)),
    onDelete: (id: string) => void run(() => deleteJob(id)),
  }

  const tabs = (
    <Tabs
      label="Jobs"
      idPrefix="jobs"
      tabs={JOB_TABS}
      active={tab}
      onSelect={(t) => {
        pickTab(t)
        rewriteAddress(t === 'quick' ? { name: 'jobs', view: 'quick' } : { name: 'jobs' })
      }}
    />
  )
  if (tab === 'quick') {
    return (
      <PageShell width="wide" title="Jobs" label="Jobs" className="jobs-page" tabs={tabs}>
        <div id={tabPanelId('jobs', 'quick')} role="tabpanel" aria-labelledby={tabButtonId('jobs', 'quick')}>
          <QuickReadRuns />
          {pc !== 'remote' && <QuickReadCacheCard />}
        </div>
      </PageShell>
    )
  }
  return (
    <PageShell
      width="wide"
      title="Jobs"
      label="Jobs"
      className="jobs-page"
      meta={jobs ? `${counts.active} active · ${counts.all} in all` : undefined}
      actions={queueShown && (
        <button type="button" className={buttonClass('primary')} onClick={() => setAddSignal((n) => n + 1)}>+ Add to queue</button>
      )}
      tabs={tabs}
    >
      <div id={tabPanelId('jobs', 'jobs')} role="tabpanel" aria-labelledby={tabButtonId('jobs', 'jobs')} className="page-shell-body">
      {refused !== null ? (
        <EmptyState variant="blocked" testId="jobs-refused" action={<ButtonLink href={routeHref({ name: 'library' })}>Go to Library</ButtonLink>}>
          {REFUSED_TEXT[refused]}
        </EmptyState>
      ) : (
        <>
          <RetryBanner error={error} onRetry={() => { setRetries((n) => n + 1); void reload() }} />
          <ErrorBanner error={actionError} onDismiss={() => setActionError(null)} />
          {attention.length > 0 && <AttentionCard jobs={attention} cardRef={attentionCard} {...rowProps} />}
          {queue && queue.running + queue.waiting > 0 && (
            <div className="jobs-status-lines">
              <p className="muted" data-testid="jobs-queue-line">{queueLine(queue)}</p>
            </div>
          )}

          {jobs === null ? (
            <ul className="jobs-skeleton" aria-label="Loading jobs">
              {[0, 1, 2, 3].map((i) => (
                <li key={i}><span className="skeleton-line" /><span className="skeleton-line short" /></li>
              ))}
            </ul>
          ) : all.length === 0 ? (
            <EmptyState variant="first-run" testId="jobs-empty" action={<ButtonLink href={routeHref({ name: 'library' })}>Go to Library</ButtonLink>}>
              No jobs yet: they appear here when you transcribe, translate or export.
            </EmptyState>
          ) : (
            <>
              <div className="jobs-filters">
                <div className="jobs-chips" role="group" aria-label="Status">
                  {STATUS_CHIPS.map((c) => (
                    <button
                      key={c.id}
                      type="button"
                      className={buttonClass(status === c.id ? 'primary' : 'secondary', 'sm')}
                      aria-pressed={status === c.id}
                      onClick={() => patch({ status: c.id })}
                    >
                      {c.label} <span className="jobs-chip-count">{counts[c.id]}</span>
                    </button>
                  ))}
                </div>
                <label className="jobs-search">
                  <span className="visually-hidden">Search jobs</span>
                  <input type="search" placeholder="Search jobs" value={filters.search} onChange={(e) => patch({ search: e.target.value })} />
                </label>
                <label>
                  <span className="visually-hidden">Kind</span>
                  <select value={filters.kind} onChange={(e) => patch({ kind: e.target.value as KindFilter })}>
                    {KIND_OPTIONS.map((k) => <option key={k.id} value={k.id}>{k.label}</option>)}
                  </select>
                </label>
                <label>
                  <span className="visually-hidden">Time range</span>
                  <select value={filters.range} onChange={(e) => patch({ range: e.target.value as RangeFilter })}>
                    {RANGE_OPTIONS.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
                  </select>
                </label>
                {authOn && (
                  <span className="jobs-mine">
                    <Toggle id="jobs-mine" checked={filters.mine} onChange={(mine) => patch({ mine })} />
                    <label htmlFor="jobs-mine">Mine</label>
                  </span>
                )}
              </div>

              {hasActiveFilters(filters) && matching.length > 0 && (
                <p className="muted">
                  Filters are on.{' '}
                  <button type="button" className="link" onClick={() => setStored({ ...NO_FILTERS, status: filters.status })}>
                    Clear filters
                  </button>
                </p>
              )}

              {shown.length === 0 ? (
                <EmptyState variant="filtered" testId="jobs-no-match" onClear={() => setStored({ ...NO_FILTERS, status: 'all' })}>
                  No jobs match.
                </EmptyState>
              ) : phone ? (
                <>
                  <label className="jobs-sort">
                    <span className="muted">Sort</span>
                    <select
                      value={phoneSortValue(sort)}
                      onChange={(e) => setSort(PHONE_SORTS.find((o) => o.value === e.target.value)?.sort ?? { key: 'default', dir: 'desc' })}
                    >
                      {PHONE_SORTS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                    </select>
                  </label>
                  <JobCards jobs={shown} {...rowProps} />
                </>
              ) : (
                <JobTable jobs={shown} sort={sort} onSort={sortBy} {...rowProps} />
              )}

              {shown.length < matching.length && (
                <p className="actions" data-testid="jobs-more">
                  <span className="muted">Showing {shown.length} of {matching.length}.</span>
                  <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => setLimit(limit + PAGE)}>
                    Show more
                  </button>
                </p>
              )}
              {all.some((j) => isActive(j.status) && !cancellable(j)) && (
                <p className="muted" data-testid="jobs-cancel-note">{CANCEL_RULE_NOTE}</p>
              )}
              {pc === 'remote' && finishedCount > 0 && <p className="muted">Deleting jobs is only available on the PC.</p>}
              {pc !== 'remote' && finishedCount > 0 && (
                <div className="actions" data-testid="jobs-clear">
                  <ConfirmButton
                    name="all finished jobs"
                    label="Delete all finished…"
                    ariaLabel="Delete all finished jobs"
                    confirmLabel="Confirm delete all finished"
                    onConfirm={() => void run(() => clearFinishedJobs())}
                  />
                  <span className="muted">Permanent: removes the finished jobs from the history. Running and queued jobs stay.</span>
                </div>
              )}
            </>
          )}
        </>
      )}
      <JobQueue titles={titles} addSignal={addSignal} onShown={setQueueShown} pageFailed={error != null} retries={retries} />
      <ActivityLog pageFailed={error != null} retries={retries} />
      </div>
    </PageShell>
  )
}

interface RowProps {
  now: number
  titles: ReadonlyMap<number, string>
  authOn: boolean
  pc: ReturnType<typeof usePcOnly>
  open: ReadonlySet<string>
  // The caller's own waiting jobs: place in the GPU queue, 1 = next.
  places: ReadonlyMap<string, number>
  cancellable: (j: JobRecord) => boolean
  forceStoppable: (j: JobRecord) => boolean
  onToggle: (id: string) => void
  onCancel: (id: string) => void
  onForceStop: (id: string) => void
  onDelete: (id: string) => void
}

function ProgressBar({ job, titles, now }: { job: JobRecord; titles: ReadonlyMap<number, string>; now: number }) {
  const pct = progressPercent(job)
  if (pct === null) return null
  const left = jobTimeLeftText(job, now)
  return (
    <span className="jobs-progress">
      <span className="jobs-bar" role="progressbar" aria-label={`Progress of ${jobTitledName(job, titles)}`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}>
        <span style={{ width: `${pct}%` }} />
      </span>
      <span className="jobs-pct">{pct}%</span>
      {left && <span className="muted jobs-eta">{left}</span>}
    </span>
  )
}

function StatusCell({ job, place }: { job: JobRecord; place?: number }) {
  // A failed job's error already shows under its name; say it once.
  const outcome = isFinished(job.status) && jobOutcomeDetail(job) !== jobDetail(job) ? jobOutcomeDetail(job) : null
  return (
    <>
      <Badge tone={statusTone(shownStatus(job))}>{jobStatusLabel(job)}</Badge>
      {job.stale && <Badge tone="warn">Stale</Badge>}
      {job.stalled && !job.stale && <Badge tone="warn">Stalled</Badge>}
      {outcome && <div className="muted jobs-outcome"><SettingsMentions text={plainJobText(outcome)} /></div>}
      {job.status === 'queued' && place != null && <div className="muted jobs-outcome" data-testid={`job-place-${job.job_id}`}>{queuePlace(place)}</div>}
    </>
  )
}

const ATTENTION_SHOWN = 5

function AttentionCard({ jobs, cardRef, ...props }: RowProps & { jobs: JobRecord[]; cardRef: Ref<HTMLDivElement> }) {
  const [showAll, setShowAll] = useState(false)
  const shown = showAll ? jobs : jobs.slice(0, ATTENTION_SHOWN)
  return (
    <div ref={cardRef} tabIndex={-1} role="region" aria-label="Needs attention" className="jobs-attention" data-testid="jobs-attention">
      <Card title={`Needs attention (${jobs.length})`}>
        <ul className="jobs-cards">
          {shown.map((j) => {
            const links = jobLinks(j)
            const title = j.drama_id != null ? props.titles.get(j.drama_id) ?? `#${j.drama_id}` : null
            const text = attentionText(j)
            return (
              <li key={j.job_id} data-testid={`job-attention-${j.job_id}`}>
                {title && links.title ? <a className="jobs-card-title" href={routeHref(links.title)}>{title}</a> : null}
                <strong>{jobBaseName(j)}</strong>
                {text && <p><SettingsMentions text={plainJobText(text)} /></p>}
                <JobActions job={j} props={props} compact />
              </li>
            )
          })}
        </ul>
        {shown.length < jobs.length && (
          <p className="actions">
            <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => setShowAll(true)}>
              Show {jobs.length - shown.length} more
            </button>
          </p>
        )}
      </Card>
    </div>
  )
}

/** `compact` is the "Needs attention" row: the ways out only, with Cancel and Details left to the list below. */
function JobActions({ job, props, expanded = false, hideStage = false, compact = false }: { job: JobRecord; props: RowProps; expanded?: boolean; hideStage?: boolean; compact?: boolean }) {
  const name = jobTitledName(job, props.titles)
  const links = jobLinks(job)
  return (
    <div className="jobs-actions">
      {!compact && props.cancellable(job) && (cancelNeedsConfirm(job) ? (
        <ConfirmButton name={name} label="Cancel…" verb="cancel" confirmLabel="Confirm cancel" size="sm" title={cancelHint(job.job_id)} onConfirm={() => props.onCancel(job.job_id)} />
      ) : (
        <button type="button" className={buttonClass('secondary', 'sm')} aria-label={`Cancel ${name}`} title={cancelHint(job.job_id)} onClick={() => props.onCancel(job.job_id)}>
          Cancel
        </button>
      ))}
      {props.forceStoppable(job) && (
        <>
          <ConfirmButton name={name} label="Force stop…" verb="force stop" confirmLabel="Confirm force stop" size="sm" onConfirm={() => props.onForceStop(job.job_id)} />
          <span className="muted">{FORCE_STOP_HINT}</span>
        </>
      )}
      {links.stage && !hideStage && (
        <ButtonLink href={routeHref(links.stage.route)} variant="secondary" size="sm" aria-label={`Open ${links.stage.label.toLowerCase()} for ${name}`}>
          Open {links.stage.label.toLowerCase()}
        </ButtonLink>
      )}
      {!compact && (
        <button type="button" className={buttonClass('secondary', 'sm')} aria-expanded={expanded} aria-label={`Details for ${name}`} onClick={() => props.onToggle(job.job_id)}>
          Details
        </button>
      )}
      {props.pc !== 'remote' && isFinished(job.status) && <ConfirmButton name={name} confirmLabel="Confirm delete" size="sm" onConfirm={() => props.onDelete(job.job_id)} />}
    </div>
  )
}

function Details({ job, now }: { job: JobRecord; now: number }) {
  const developerMode = useDeveloperMode()
  const outcome = isFinished(job.status) ? jobOutcomeText(job) : null
  const detail = detailBeyondOutcome(outcome, jobDetail(job))
  const fields = Object.entries(job.result ?? {}).filter(([, v]) => ['string', 'number', 'boolean'].includes(typeof v))
  return (
    <div className="jobs-details" data-testid={`job-details-${job.job_id}`}>
      <dl>
        <dt>Started</dt>
        <dd>{job.started_at != null ? fullTime(job.started_at) : 'Not started'}</dd>
        {job.finished_at != null && (<><dt>Finished</dt><dd>{fullTime(job.finished_at)}</dd></>)}
        <dt>Duration</dt>
        <dd>{formatJobDuration(job, now)}</dd>
        {jobTimeLeftText(job, now) && (<><dt>Estimate</dt><dd>{jobTimeLeftText(job, now)}</dd></>)}
      </dl>
      {outcome && <p className={shownStatus(job) === 'error' ? 'error' : undefined}><SettingsMentions text={plainJobText(outcome)} /></p>}
      {detail && <p className={job.status === 'error' ? 'error' : 'muted'}><SettingsMentions text={plainJobText(detail)} /></p>}
      {developerMode && fields.length > 0 && (
        <dl>
          {fields.map(([k, v]) => (<span key={k} className="jobs-field"><dt>{k.replace(/_/g, ' ')}</dt><dd>{String(v)}</dd></span>))}
        </dl>
      )}
      <JobStagesPanel jobId={job.job_id} running={isActive(job.status)} step={detail ? plainJobText(detail) : null} result={job.result} />
      <RunSettings result={job.result} />
    </div>
  )
}

// The phone has no column headers, so the same persisted sort the table sets is picked here.
const PHONE_SORTS: { value: string; label: string; sort: { key: SortKey; dir: SortDir } }[] = [
  { value: 'default', label: 'Active first', sort: { key: 'default', dir: 'desc' } },
  { value: 'started-desc', label: 'Newest first', sort: { key: 'started', dir: 'desc' } },
  { value: 'started-asc', label: 'Oldest first', sort: { key: 'started', dir: 'asc' } },
  { value: 'duration-desc', label: 'Longest first', sort: { key: 'duration', dir: 'desc' } },
  { value: 'duration-asc', label: 'Shortest first', sort: { key: 'duration', dir: 'asc' } },
]

function phoneSortValue(sort: { key: SortKey; dir: SortDir }): string {
  return sort.key === 'default' ? 'default' : `${sort.key}-${sort.dir}`
}

function SortButton({ label, dir, onClick }: { label: string; dir: 'ascending' | 'descending' | undefined; onClick: () => void }) {
  return (
    <button type="button" className={buttonClass('ghost', 'sm')} onClick={onClick}>
      {label}{dir && <span aria-hidden="true"> {dir === 'ascending' ? '▲' : '▼'}</span>}
    </button>
  )
}

type TableProps = RowProps & { jobs: JobRecord[]; sort: { key: SortKey; dir: SortDir }; onSort: (k: 'started' | 'duration') => void }

function JobTable({ jobs, sort, onSort, ...props }: TableProps) {
  const ariaSort = (k: 'started' | 'duration') => (sort.key === k ? (sort.dir === 'asc' ? 'ascending' : 'descending') : undefined)
  const cols = props.authOn ? 9 : 8
  return (
    <div className="table-scroll">
    <table className="jobs-table" data-testid="jobs-table">
      <thead>
        <tr>
          <th>Job</th>
          <th className="jobs-nowrap">Title</th>
          <th className="jobs-nowrap">Stage</th>
          <th className="jobs-nowrap">Status</th>
          <th className="jobs-nowrap">Progress</th>
          <th className="jobs-nowrap" aria-sort={ariaSort('started')}>
            <SortButton label="Started" dir={ariaSort('started')} onClick={() => onSort('started')} />
          </th>
          <th className="jobs-nowrap" aria-sort={ariaSort('duration')}>
            <SortButton label="Duration" dir={ariaSort('duration')} onClick={() => onSort('duration')} />
          </th>
          {props.authOn && <th>Who</th>}
          <th>Actions</th>
        </tr>
      </thead>
      <tbody>
        {jobs.map((j) => {
          const links = jobLinks(j)
          const title = j.drama_id != null ? props.titles.get(j.drama_id) ?? `#${j.drama_id}` : null
          const expanded = props.open.has(j.job_id)
          const note = jobDetail(j)
          return (
            <Fragment key={j.job_id}>
              <tr data-testid={`job-row-${j.job_id}`}>
                <td className="jobs-name">
                  <strong>{jobBaseName(j)}</strong>
                  {note && <div className="muted jobs-note">{plainJobText(note)}</div>}
                </td>
                <td className="jobs-title">{title && links.title ? <a href={routeHref(links.title)}>{title}</a> : ''}</td>
                <td className="jobs-nowrap">{links.stage ? <a href={routeHref(links.stage.route)}>{links.stage.label}</a> : ''}</td>
                <td><StatusCell job={j} place={props.places.get(j.job_id)} /></td>
                <td><ProgressBar job={j} titles={props.titles} now={props.now} /></td>
                <td className="jobs-nowrap">{j.started_at != null && <time dateTime={new Date(j.started_at * 1000).toISOString()}>{relativeTime(j.started_at, props.now)}</time>}</td>
                <td className="jobs-nowrap">{formatJobDuration(j, props.now)}</td>
                {props.authOn && <td>{j.owned_by_me ? 'You' : 'Someone else'}</td>}
                <td><JobActions job={j} props={props} expanded={expanded} /></td>
              </tr>
              {expanded && (
                <tr>
                  <td colSpan={cols}><Details job={j} now={props.now} /></td>
                </tr>
              )}
            </Fragment>
          )
        })}
      </tbody>
    </table>
    </div>
  )
}

// A couple of waiting jobs stay inline; a long queue folds up so the page stays short without a scroll box inside it.
const WAITING_FOLD_FROM = 4
const WAITING_STEP = 10

function JobCards({ jobs, ...props }: RowProps & { jobs: JobRecord[] }) {
  const [waitingShown, setWaitingShown] = useState(WAITING_STEP)
  const [foldOpen, setFoldOpen] = useState(false)
  const waiting = jobs.filter((j) => j.status === 'queued')
  const folds = waiting.length >= WAITING_FOLD_FROM
  // A job opened from a link or its Details must not hide in the closed fold or past the page.
  const lastOpened = waiting.reduce((last, j, i) => (props.open.has(j.job_id) ? i : last), -1)
  const shownCount = Math.max(waitingShown, lastOpened + 1)
  const mustOpen = lastOpened >= 0
  const main = folds ? jobs.filter((j) => j.status !== 'queued') : jobs
  const card = (j: JobRecord, compact = false) => {
    const links = jobLinks(j)
    const title = j.drama_id != null ? props.titles.get(j.drama_id) ?? `#${j.drama_id}` : null
    const expanded = props.open.has(j.job_id)
    const note = jobDetail(j)
    return (
      <li key={j.job_id} data-testid={`job-row-${j.job_id}`}>
        {title && links.title ? <a className="jobs-card-title" href={routeHref(links.title)}>{title}</a> : null}
        <strong>{jobBaseName(j)}</strong>
        <div className="jobs-card-status"><StatusCell job={j} place={props.places.get(j.job_id)} /><span className="muted">{formatJobDuration(j, props.now)}</span></div>
        <ProgressBar job={j} titles={props.titles} now={props.now} />
        {note && <p className="muted jobs-note">{plainJobText(note)}</p>}
        {props.authOn && <p className="muted">{j.owned_by_me ? 'You' : 'Someone else'}</p>}
        <JobActions job={j} props={props} expanded={expanded} hideStage={compact && Boolean(title && links.title)} />
        {expanded && <Details job={j} now={props.now} />}
      </li>
    )
  }
  const fold = folds && (
    <li key="waiting-fold" className="jobs-waiting-item">
      <details className="jobs-waiting" data-testid="jobs-waiting" open={foldOpen || mustOpen} onToggle={(e) => setFoldOpen(e.currentTarget.open)}>
        <summary>Waiting in the queue <span className="muted">{waiting.length}</span></summary>
        <ul className="jobs-cards jobs-cards-compact" data-testid="jobs-waiting-cards" aria-label="Waiting jobs">{waiting.slice(0, shownCount).map((j) => card(j, true))}</ul>
        {shownCount < waiting.length && (
          <p className="actions">
            <span className="muted">Showing {shownCount} of {waiting.length}.</span>
            <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => setWaitingShown(shownCount + WAITING_STEP)}>Show {Math.min(WAITING_STEP, waiting.length - shownCount)} more</button>
          </p>
        )}
      </details>
    </li>
  )
  // Sorted, the running jobs come first, then the waiting ones: the fold sits where they would, above the finished jobs.
  const firstFinished = main.findIndex((j) => isFinished(j.status))
  const at = firstFinished === -1 ? main.length : firstFinished
  return (
    <ul className="jobs-cards" data-testid="jobs-cards" aria-label="Jobs">
      {main.slice(0, at).map((j) => card(j))}
      {fold}
      {main.slice(at).map((j) => card(j))}
    </ul>
  )
}
