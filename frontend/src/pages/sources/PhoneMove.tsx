/*
 * Moving a series tracked on this phone to another phone-only site (phoneMigrate.ts): how to do it by hand, the
 * comparison on the new site's page, and the way back.
 */
import { useState } from 'react'

import { ConfirmButton } from '../../components/ConfirmButton'
import { Field } from '../../components/Field'
import { RetryBanner } from '../../components/RetryBanner'
import { Sheet } from '../../components/Sheet'
import { buttonClass } from '../../components/uiClasses'
import { useAction } from '../../hooks/useAction'
import { PAGE_NAMES } from '../../nav/navItems'
import type { PhoneChapter } from '../../phoneList'
import { comparePhone, movePhoneSeries, movedFrom, readOfThese, readingOrder, undoPhoneMove, type PhoneReview, type PhoneTarget } from '../../phoneMigrate'
import type { PhoneReads } from '../../phoneReads'
import { isTracked, type TrackedPhoneSeries } from '../../phoneTracked'
import { ReviewLists } from '../moveSeries/MoveReview'
import { focusOnShow, reviewLists } from '../moveSeries/moveModel'
import '../moveSeries/moveSeries.css'

type Props = {
  // The open series; `chapters` is empty while its site has not been read.
  target: PhoneTarget
  chapters: PhoneChapter[]
  tracked: TrackedPhoneSeries[]
  onMoved: () => void
}

/** On a series tracked here, how to move it; on another one, "Move a tracked title here…". */
export function PhoneMoveButton({ target, chapters, tracked, onMoved }: Props) {
  const [open, setOpen] = useState(false)
  const here = isTracked(tracked, target.url)
  const others = tracked.filter((t) => t.url !== target.url)
  if (!here && (others.length === 0 || chapters.length === 0)) return null
  const label = here ? 'Move to another site' : 'Move a tracked title here'
  return (
    <>
      <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => setOpen(true)}>{label}…</button>
      <Sheet open={open} title={label} onClose={() => setOpen(false)}>
        {here ? <ByHand title={target.title} /> : (
          <MoveHere target={target} chapters={chapters} others={others} onMoved={() => { setOpen(false); onMoved() }} />
        )}
      </Sheet>
    </>
  )
}

function ByHand({ title }: { title: string }) {
  return (
    <>
      <p>Baihe can't search the sites only this phone reads, so you open the series there yourself:</p>
      <ol>
        <li>In {PAGE_NAMES.online}, {PAGE_NAMES.browse}, open another phone site and find the series. Don't track it there; the move does that.</li>
        <li>On its page, press “Move a tracked title here…” and pick “{title}”.</li>
        <li>Check which chapters match, then confirm.</li>
      </ol>
      <p className="muted">What you have read and bookmarked comes along. Nothing is deleted, and you can undo it for 30 days.</p>
    </>
  )
}

function MoveHere({ target, chapters, others, onMoved }: Omit<Props, 'tracked'> & { others: TrackedPhoneSeries[] }) {
  const [pick, setPick] = useState('')
  const [review, setReview] = useState<PhoneReview | null>(null)
  const from = others.find((t) => t.url === pick)
  const compare = useAction(async () => {
    setReview(null)
    if (from) setReview(await comparePhone(from.url, chapters))
  })
  return (
    <>
      <p className="muted">Moves a series tracked on this phone to {target.site.name}. What you have read and bookmarked comes along.</p>
      <Field label="Tracked title">
        <select value={pick} disabled={compare.busy} onChange={(e) => { setPick(e.target.value); setReview(null) }}>
          <option value="">Pick a tracked title…</option>
          {others.map((t) => <option key={t.url} value={t.url}>{t.title} · {t.site.name}</option>)}
        </select>
      </Field>
      <div className="actions">
        <button type="button" className={buttonClass('secondary')} disabled={!from || compare.busy} onClick={() => void compare.run()}>
          {compare.busy ? 'Comparing…' : 'Compare chapters'}
        </button>
      </div>
      <RetryBanner error={compare.error} busy={compare.busy} onRetry={compare.retry} describe={{ serverText: true }} />
      <div aria-live="polite">
        {from && review && <Review from={from} target={target} chapters={chapters} review={review} onMoved={onMoved} />}
      </div>
    </>
  )
}

const comesAlong = (what: string, { total, carried }: PhoneReview['read']) => (total > 0 ? <p>{what} that come along: {carried} of {total}.</p> : null)

export function Review({ from, target, chapters, review, onMoved }: Omit<Props, 'tracked'> & { from: TrackedPhoneSeries; review: PhoneReview }) {
  const order = readingOrder(chapters)
  const ask = review.read.total > 0 && review.read.carried === 0
  const [upTo, setUpTo] = useState(readOfThese(review.read.total, chapters, target.known))
  return (
    <div className="move-review" data-testid="phone-move-review">
      {review.lists ? <ReviewLists lists={reviewLists(review.lists, 'phone', from.site.name, target.site.name)} /> : (
        <p>This phone no longer has the chapter list of {from.site.name}, so the chapters can't be matched.</p>
      )}
      {ask ? (
        <Field label="Mark as read up to" help="None of the chapters you read could be matched. This starts at as many chapters as you had read.">
          <select value={upTo} onChange={(e) => setUpTo(Number(e.target.value))}>
            <option value={0}>Nothing</option>
            {order.map((c, i) => <option key={c.url} value={i + 1}>{c.title}</option>)}
          </select>
        </Field>
      ) : comesAlong('Read chapters', review.read)}
      {comesAlong('Bookmarks', review.marked)}
      <p className="muted">Nothing is deleted, and you can undo this for 30 days.</p>
      <ConfirmButton
        label="Move…" verb="move" confirmLabel="Confirm move" name={from.title} tone="primary"
        onConfirm={() => {
          movePhoneSeries(from, target, { pairs: review.pairs, upTo: ask ? order.slice(0, upTo) : undefined })
          onMoved()
        }}
      />
    </div>
  )
}

/** Where the open series was moved from, with the way back. */
export function PhoneMoved({ url, reads, onUndone }: { url: string; reads: PhoneReads; onUndone: () => void }) {
  const [undone, setUndone] = useState(false)
  const from = movedFrom(reads, url)
  return (
    <div className="phone-moved" aria-live="polite">
      {from ? (
        <div className="actions">
          <span>Moved here from {from.site}.</span>
          <ConfirmButton
            label="Undo move…" verb="undo the move of" name={from.title} tone="primary" size="sm"
            onConfirm={() => {
              undoPhoneMove(from.url, url)
              setUndone(true)
              onUndone()
            }}
          />
        </div>
      ) : undone && <p tabIndex={-1} ref={focusOnShow}>The move was undone.</p>}
    </div>
  )
}
