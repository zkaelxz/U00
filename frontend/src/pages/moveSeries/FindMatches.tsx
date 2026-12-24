import { useState } from 'react'

import { MIGRATE_JOB_ID, startMigrateSearch } from '../../api/sources'
import { Badge } from '../../components/Badge'
import { ButtonLink } from '../../components/Button'
import { Card } from '../../components/Card'
import { EmptyState } from '../../components/EmptyState'
import { RetryBanner } from '../../components/RetryBanner'
import { buttonClass } from '../../components/uiClasses'
import { PAGE_NAMES } from '../../nav/navItems'
import { routeHref } from '../../router'
import type { MigrateCandidate, MigrateResult, MovingSeries } from '../../types/sources'
import { SearchCover } from '../sources/SearchCover'
import { SourceErrorLine } from '../sources/SearchPanel'
import { describeSourceError, openerKey, sourceProgressPercent } from '../sources/sourcesFormat'
import { seriesSafeHref } from '../sources/sourcesSeries'
import { useSourcesJob } from '../sources/useSourcesJob'
import { TIERS, matchesLine, sameSeries, splitMatches, typedName } from './moveModel'

type Props = {
  moving: MovingSeries
  // The stored title, '' when there is none.
  own: string
  display: (source: string) => string
  remote: boolean
  // Out of sight while a match is compared: the typed name, the list and the open folds stay.
  hidden: boolean
  onPick: (c: MigrateCandidate) => void
}

/** Finds the series on the other sites and lists the matches to pick from. */
export function FindMatches({ moving, own, display, remote, hidden, onPick }: Props) {
  const [name, setName] = useState(own)
  // The id is one for the whole PC, so the run found here can be a search for another series.
  const job = useSourcesJob<MigrateResult>(MIGRATE_JOB_ID, { reattachOn409: false })
  const other = job.runningFor !== null && !sameSeries(job.runningFor, moving)
  const running = job.status === 'running' && !other
  const result = job.status === 'done' && !other ? job.result : null
  const lost = job.startedHere ? job.error : null
  const search = () => job.start(() => startMigrateSearch(moving, typedName(name, own)))

  return (
    <div className="move-find" hidden={hidden}>
      <Card>
        <form role="search" aria-label="Search your other sites" className="sources-search" onSubmit={(e) => { e.preventDefault(); if (!running) search() }}>
          <p className="muted">
            Baihe looks for this series on your other sites and compares its chapters with the closest matches. Nothing moves until you confirm.
          </p>
          <div className="sources-search-row">
            <input
              type="search" enterKeyHint="search" maxLength={200} autoComplete="off"
              aria-label="Name to search for" placeholder="Name to search for"
              value={name} onChange={(e) => setName(e.target.value)}
            />
            <button type="submit" className={buttonClass('primary')} disabled={running}>Search</button>
          </div>
        </form>
        {job.status === 'running' && other && (
          <p className="warn" role="status">
            Baihe is still searching for another series.{' '}
            <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => void job.cancel()}>Cancel it</button>
          </p>
        )}
        <RetryBanner error={job.startError} onRetry={search} describe={{ serverText: true, conflictAsTitle: true }} />
        <RetryBanner error={lost} text={lost?.status === 404 ? 'Baihe restarted, so the search was lost.' : undefined} onRetry={search} describe={{ serverText: true }} />
        <div aria-live="polite" className="sources-running">
          {running && (
            <p>
              {job.message || 'Asking your sites…'}{sourceProgressPercent(job.progress)} ·{' '}
              <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => void job.cancel()}>Cancel</button>
            </p>
          )}
        </div>
        {running && <p className="muted">Each site is paced, so this can take a minute or two.</p>}
      </Card>
      {result && <Matches result={result} moving={moving} display={display} remote={remote} onPick={onPick} />}
    </div>
  )
}

function Matches({ result, moving, display, remote, onPick }: Pick<Props, 'moving' | 'display' | 'remote' | 'onPick'> & { result: MigrateResult }) {
  const { close, weaker } = splitMatches(result.candidates)
  const unanswered = Object.entries(result.errors)
  const list = (items: MigrateCandidate[]) => (
    <ul className="source-results">
      {items.map((c) => <Match key={openerKey(c.source, c.series_id)} c={c} site={display(c.source)} remote={remote} onPick={onPick} />)}
    </ul>
  )
  return (
    <Card aria-label="Matches">
      <p role="status"><strong>{matchesLine(close.length, unanswered.length, result.cancelled)}</strong></p>
      {close.length > 0 ? list(close) : (
        <EmptyState variant="blocked" testId="move-no-match" action={<ButtonLink href={routeHref({ name: 'sources' })}>Open {PAGE_NAMES.browse}</ButtonLink>}>
          {moving.kind === 'saved'
            ? 'Try another name, for example the original title.'
            : <>Try another name, or open the series yourself in {PAGE_NAMES.browse} and use “Move a tracked title here”.</>}
        </EmptyState>
      )}
      {weaker.length > 0 && (
        <details open={close.length === 0}>
          <summary>Show weaker matches ({weaker.length})</summary>
          {list(weaker)}
        </details>
      )}
      {unanswered.length > 0 && (
        <details>
          <summary>{unanswered.length === 1 ? "1 site didn't answer" : `${unanswered.length} sites didn't answer`}</summary>
          <ul>
            {unanswered.map(([source, why]) => <li key={source}><strong>{display(source)}</strong>: {describeSourceError(why, display(source), remote).text}</li>)}
          </ul>
        </details>
      )}
    </Card>
  )
}

function Match({ c, site, remote, onPick }: { c: MigrateCandidate; site: string; remote: boolean; onPick: (c: MigrateCandidate) => void }) {
  const href = seriesSafeHref(c.url)
  const compare = c.verified ? 'Compare' : 'Open it to compare'
  return (
    <li>
      <SearchCover entry={c} />
      <span className="source-result-text">
        <strong>{c.title}</strong>
        <span className="muted">{site}</span>
        <span><Badge tone={TIERS[c.tier].tone}>{TIERS[c.tier].label}</Badge> {c.reasons.join(' · ')}</span>
        {c.flags.map((f) => <span key={f} className="warn">{f}</span>)}
        {c.error && <SourceErrorLine copy={{ text: describeSourceError(c.error, site, remote).text }} />}
      </span>
      <div className="actions">
        {href && <ButtonLink size="sm" variant="ghost" href={href} target="_blank" rel="noopener noreferrer" aria-label={`Open on site: ${c.title}, ${site}`}>Open on site ↗</ButtonLink>}
        {c.already_tracked ? <span className="muted">You already track this one.</span> : (
          <button type="button" className={buttonClass(c.verified ? 'primary' : 'secondary', 'sm')} data-pick={openerKey(c.source, c.series_id)} aria-label={`${compare}: ${c.title}, ${site}`} onClick={() => onPick(c)}>
            {compare}
          </button>
        )}
      </div>
    </li>
  )
}
