import { ConfirmButton } from '../../components/ConfirmButton'
import { Sheet } from '../../components/Sheet'
import { buttonClass } from '../../components/uiClasses'
import { FollowCard, FollowGroup } from '../following/FollowGroup'
import type { FollowView } from '../following/followView'
import { PhoneSeries, RESUME } from './PhoneSeries'
import type { PhoneRow, usePhoneRows } from './usePhoneRows'

const KEPT = 'Kept on this phone'

/** The Tracked series group of this phone's own series: they open the phone's own series page and reader. */
export function PhoneTracked({ phone, shown, view, query, optionsFor, onOptions, onUntracked }: {
  phone: ReturnType<typeof usePhoneRows>
  // The rows left by the search and the filter.
  shown: PhoneRow[]
  view: FollowView
  query: string
  optionsFor: PhoneRow | null
  onOptions: (key: string | null) => void
  onUntracked: (row: PhoneRow) => void
}) {
  const { open } = phone
  if (open) return <PhoneSeries url={open.series.url} name={open.series.title} site={open.series.site} openChapter={open.resume ? RESUME : undefined} onBack={phone.closeSeries} />
  return (
    <>
      <FollowGroup title="On this phone only" items={shown} view={view} query={query} testId="phone-tracked" card={(r) => (
        <FollowCard
          key={r.key} row={r} view={view} onOptions={() => onOptions(r.key)}
          link={{ href: '#/following', onClick: (e) => { e.preventDefault(); phone.openSeries(r.series, false) } }}
          cover={r.series.cover ? <img className="source-cover" src={r.series.cover} alt="" loading="lazy" decoding="async" referrerPolicy="no-referrer" /> : null}
          resume={<button type="button" className="following-continue" aria-label={`Continue ${r.title}`} onClick={() => phone.openSeries(r.series, true)}>▶</button>}
        >
          <span className="muted following-place">{r.series.site.name}</span>
          <span className="muted following-place">{KEPT}</span>
        </FollowCard>
      )}>
        <div className="actions">
          <button type="button" className={buttonClass('secondary')} disabled={phone.checking} onClick={() => void phone.check()}>{phone.checking ? 'Checking…' : 'Check for new chapters'}</button>
        </div>
      </FollowGroup>
      <Sheet open={optionsFor !== null} title={optionsFor?.title ?? ''} onClose={() => onOptions(null)}>
        {optionsFor && (
          <>
            <p className="following-note muted">{optionsFor.series.site.name} · {KEPT}</p>
            <div className="actions">
              <ConfirmButton label="Untrack on this phone…" verb="untrack" name={optionsFor.title} onConfirm={() => { phone.remove(optionsFor.series); onUntracked(optionsFor) }} />
            </div>
          </>
        )}
      </Sheet>
    </>
  )
}
