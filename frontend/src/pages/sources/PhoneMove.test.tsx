import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { PhoneChapter } from '../../phoneList'
import type { PhoneReview, PhoneTarget } from '../../phoneMigrate'
import type { TrackedPhoneSeries } from '../../phoneTracked'
import { PhoneMoveButton, PhoneMoved, Review } from './PhoneMove'

const site = (name: string) => ({ name: `Site ${name.toUpperCase()}`, url: `https://${name}.example/list`, lang: 'en' })
const chapters = (...numbers: number[]): PhoneChapter[] => numbers.map((n) => ({ url: `https://b.example/t/owl/${n}`, title: `Ch. ${n}`, badge: '' }))
const owl: TrackedPhoneSeries = { url: 'https://a.example/s/owl', title: 'Owl Tales', cover: '', site: site('a'), known: 4, lastRead: '' }
const target: PhoneTarget = { url: 'https://b.example/t/owl', title: 'The Owl Tales', cover: '', site: site('b'), known: 4 }

describe('the move button of a series on a phone site', () => {
  const button = (tracked: TrackedPhoneSeries[], list = chapters(1, 2)) =>
    renderToStaticMarkup(<PhoneMoveButton target={target} chapters={list} tracked={tracked} onMoved={() => {}} />)

  it('moves a tracked title here, once there are chapters to compare with', () => {
    expect(button([owl])).toContain('Move a tracked title here…')
    expect(button([owl], [])).toBe('')
    expect(button([])).toBe('')
  })

  it('says how to move the series away when it is the tracked one, though its site gives no chapters', () => {
    expect(button([{ ...owl, url: target.url }], [])).toContain('Move to another site…')
  })
})

describe('the review', () => {
  const show = (over: Partial<PhoneReview> = {}, list = chapters(4, 3, 2, 1), known = list.length) =>
    renderToStaticMarkup(
      <Review
        from={owl} target={{ ...target, known }} chapters={list} onMoved={() => {}}
        review={{
          lists: { matched: chapters(1, 2, 3), only_old: chapters(9), new: chapters(4) }, pairs: new Map(),
          read: { total: 3, carried: 2 }, marked: { total: 1, carried: 1 }, ...over,
        }}
      />,
    )

  it('lists what matches and says how much of what was read comes along', () => {
    const html = show()
    expect(html).toContain('3 chapters match.')
    expect(html).toContain('1 is only on Site A.')
    expect(html).toContain('1 is new on Site B.')
    expect(html).toContain('Read chapters that come along: 2 of 3.')
    expect(html).toContain('Bookmarks that come along: 1 of 1.')
    expect(html).not.toContain('Mark as read up to')
    expect(html).toContain('aria-label="Move Owl Tales"')
  })

  it('asks how far the person got when nothing they read could be matched, starting at as many chapters', () => {
    const html = show({ read: { total: 3, carried: 0 }, marked: { total: 0, carried: 0 } })
    expect(html).toContain('Mark as read up to')
    // Listed newest first by the site, offered in reading order.
    expect(html).toContain('<option value="3" selected="">Ch. 3</option><option value="4">Ch. 4</option>')
    expect(html).not.toContain('come along:')
    // Three read, but of these 100 chapters only the newest two are loaded.
    expect(show({ read: { total: 3, carried: 0 } }, chapters(100, 99), 100)).toContain('<option value="0" selected="">Nothing</option>')
  })

  it('says why nothing is compared once the old chapter list is gone, and asks nothing when nothing was read', () => {
    const html = show({ lists: null, read: { total: 0, carried: 0 }, marked: { total: 0, carried: 0 } })
    expect(html).toContain('no longer has the chapter list of Site A')
    expect(html).not.toContain('Mark as read up to')
  })
})

describe('after a move', () => {
  const reads = (at: number) => ({
    [owl.url]: { read: {}, last: '', lastAt: 0, at, movedTo: target.url, info: { title: 'Owl Tales', cover: '', site: owl.site, chapter: '' } },
  })

  it('says where the series came from and takes it back', () => {
    const html = renderToStaticMarkup(<PhoneMoved url={target.url} reads={reads(Date.now())} onUndone={() => {}} />)
    expect(html).toContain('Moved here from Site A.')
    expect(html).toContain('aria-label="Undo move Owl Tales"')
    expect(renderToStaticMarkup(<PhoneMoved url={owl.url} reads={reads(Date.now())} onUndone={() => {}} />)).not.toContain('Undo')
  })
})
