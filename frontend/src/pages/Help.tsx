/*
 * Help: the user guide inside the app. With no section it lists the guide and searches it; with one
 * it shows that section, and where the guide is about a screen this person may open here, a button to it.
 */
import { useEffect, useMemo, useState } from 'react'

import { askHelp, type HelpAnswer } from '../api/help'
import { describeError } from '../components/errorMessages'
import { PageShell } from '../components/PageShell'
import { buttonClass } from '../components/uiClasses'
import { GuideText } from '../help/GuideText'
import { guideIndex } from '../help/guide'
import { ancestors, fileKey, HELP_QUERY_MAX, searchGuide, slug, type GuideIndex, type GuideSection } from '../help/guideParse'
import { helpAction, helpHidden, type HelpAction } from '../help/helpTargets'
import { Breadcrumbs } from '../nav/BreadcrumbNav'
import type { NavContext } from '../nav/navItems'
import { holds } from './diagnostics/adminUsers'
import { routeHref } from '../router'
import './help.css'

const SEARCH_RESULT_LIMIT = 30
const topicAnchor = (id: string) => `help-${id.replace(/\//g, '--')}`

function Action({ action }: { action: HelpAction | null }) {
  if (!action) return null
  if (action.kind === 'note') return <p className="muted help-action">{action.text}</p>
  return (
    <p className="help-action">
      <a className={buttonClass('primary', 'sm')} href={action.href}>Open {action.label}</a>
      {action.hiddenFromMenu && <span className="muted">Hidden from your menu</span>}
    </p>
  )
}

/** A guide link's target as an in-app address: another guide file (and heading), or nothing. */
function guideLink(index: GuideIndex, from: GuideSection, title: number | undefined) {
  return (target: string): string | null => {
    const [path, anchor] = target.split('#')
    if (path !== '' && !/^user-guide[a-z-]*\.md$/.test(path)) return null
    const file = path === '' ? from.file : fileKey(path)
    const section = anchor ? index.byId.get(`${file}/${slug(anchor)}`)?.section : index.sections.find((s) => s.file === file)
    return section ? routeHref({ name: 'help', s: section.id, title }) : null
  }
}

type Asked = { question: string; answer?: HelpAnswer; error?: unknown }

/**
 * Ask: the typed question answered by an engine from the guide. The answer is the engine's words, so
 * it is drawn as plain text; the parts it cites become links and buttons through the same map and
 * rules as the rest of Help.
 */
function Ask({ index, question, context, title }: { index: GuideIndex; question: string; context: NavContext; title: number | undefined }) {
  const [asked, setAsked] = useState<Asked | null>(null)
  const [busy, setBusy] = useState(false)
  // Strict, like the buttons: nothing is offered until the session is known to hold the right.
  if (!holds(context.session, 'jobs.start')) {
    return <p className="muted">AI answers need the right to start jobs. Search still works.</p>
  }
  const ask = () => {
    setBusy(true)
    askHelp(question).then(
      (answer) => setAsked({ question, answer }),
      (error: unknown) => setAsked({ question, error }),
    ).finally(() => setBusy(false))
  }
  const shown = asked?.question === question ? asked : null
  const cited = (shown?.answer?.section_ids ?? []).filter((id) => !helpHidden(index, id, context))
  return (
    <div className="help-ask">
      <p className="help-action">
        <button type="button" className={buttonClass('secondary', 'sm')} onClick={ask} disabled={busy}>{busy ? 'Asking…' : 'Ask AI'}</button>
        <span className="muted">Sends your question and parts of this guide to the AI engine, which may cost money.</span>
      </p>
      <div role="status">
        {shown?.error !== undefined && <p className="muted">AI help is not available right now ({describeError(shown.error).title}). Search still works.</p>}
        {shown?.answer && (
          <>
            {shown.answer.covered ? <p className="help-answer">{shown.answer.answer}</p> : <p><strong>Not in the guide.</strong> The closest matches are below.</p>}
            {cited.length > 0 && (
              <ul className="help-list">
                {cited.map((id) => {
                  const found = index.byId.get(id)!
                  return (
                    <li key={id}>
                      <a href={routeHref({ name: 'help', s: id, title })}>{found.topic?.label ?? found.section.title}</a>
                      <Action action={helpAction(id, context, title ?? null)} />
                    </li>
                  )
                })}
              </ul>
            )}
          </>
        )}
      </div>
    </div>
  )
}

function Contents({ index, context, title, asked }: { index: GuideIndex; context: NavContext; title: number | undefined; asked: string }) {
  const [query, setQuery] = useState(asked)
  const visible = useMemo(() => (id: string) => !helpHidden(index, id, context), [index, context])
  const found = useMemo(() => searchGuide(index, query, visible), [index, query, visible])
  const hits = found.slice(0, SEARCH_RESULT_LIMIT)
  const count = found.length > hits.length ? `First ${hits.length} matches` : `${hits.length} ${hits.length === 1 ? 'match' : 'matches'}`
  const searching = query.trim() !== ''
  // The file's own heading names the file; its chapters are what a person picks from.
  const chapters = index.sections.filter((s) => s.level === 2 && visible(s.id))
  return (
    <PageShell
      width="narrow"
      title="Help"
      label="Help"
      className="help-page"
      meta="The user guide, kept on this device with the app."
      tabs={<input type="search" className="help-search" aria-label="Search the guide" placeholder="Search the guide" value={query} maxLength={HELP_QUERY_MAX} onChange={(e) => setQuery(e.target.value)} />}
    >
      {searching ? (
        <section className="panel" aria-label="Search results">
          <Ask index={index} question={query.trim()} context={context} title={title} />
          <p role="status" className="muted">{hits.length === 0 ? `Nothing in the guide matches “${query.trim()}”` : count}</p>
          <ul className="help-list">
            {hits.map((h) => (
              <li key={h.id}>
                <a href={routeHref({ name: 'help', s: h.id, title })}>{h.label}</a>
                {h.within && <span className="muted">{h.within}</span>}
              </li>
            ))}
          </ul>
        </section>
      ) : (
        <section className="panel" aria-label="Contents">
          <ul className="help-list">
            {chapters.map((chapter) => {
              const parts = index.sections.filter((s) => s.parent === chapter.id && visible(s.id))
              return (
                <li key={chapter.id}>
                  <a href={routeHref({ name: 'help', s: chapter.id, title })}>{chapter.title}</a>
                  {parts.length > 0 && (
                    <ul className="help-list">
                      {parts.map((s) => <li key={s.id}><a href={routeHref({ name: 'help', s: s.id, title })}>{s.title}</a></li>)}
                    </ul>
                  )}
                </li>
              )
            })}
          </ul>
        </section>
      )}
    </PageShell>
  )
}

function SectionPage({ index, id, context, title }: { index: GuideIndex; id: string; context: NavContext; title: number | undefined }) {
  const found = index.byId.get(id)
  const hidden = !found || helpHidden(index, id, context)
  const topicId = found?.topic?.id ?? null
  useEffect(() => {
    if (hidden) return
    const el = topicId ? document.getElementById(topicAnchor(topicId)) : null
    if (el) el.scrollIntoView({ block: 'start' })
    else window.scrollTo(0, 0)
  }, [topicId, id, hidden])
  const back = <Breadcrumbs crumbs={[{ label: 'Help', href: routeHref({ name: 'help', title }) }, { label: found?.section.title ?? 'Not found' }]} />
  if (!found || hidden) {
    return (
      <PageShell width="narrow" title="Help" label="Help" className="help-page" back={back}>
        <p className="muted">{found ? 'This part of the guide is about the main PC or a feature that is switched off.' : 'That part of the guide was not found. It may have been renamed.'}</p>
      </PageShell>
    )
  }
  const { section } = found
  const link = guideLink(index, section, title)
  const trail = ancestors(index, section).filter((s) => s.level > 1).reverse()
  const parts = index.sections.filter((s) => s.parent === section.id && !helpHidden(index, s.id, context))
  const titleId = title ?? null
  // The text before the first topic, then each topic as its own block so it can carry an anchor and a button.
  const intro = section.lines.slice(0, section.topics[0]?.start ?? section.lines.length)
  return (
    <PageShell
      width="narrow"
      title={section.title}
      label="Help"
      className="help-page"
      back={back}
      meta={trail.length > 0 ? trail.map((s) => s.title).join(' · ') : undefined}
      headExtra={<Action action={helpAction(section.id, context, titleId)} />}
    >
      <article className="panel help-text">
        <GuideText lines={intro} link={link} />
        {section.topics.map((t, at) => {
          if (helpHidden(index, t.id, context)) return null
          const end = section.topics[at + 1]?.start ?? section.lines.length
          return (
            <div key={t.id} id={topicAnchor(t.id)} className={t.id === topicId ? 'help-topic is-target' : 'help-topic'}>
              <GuideText lines={section.lines.slice(t.start, end)} link={link} />
              <Action action={helpAction(t.id, context, titleId)} />
            </div>
          )
        })}
        {parts.length > 0 && (
          <ul className="help-list">
            {parts.map((s) => <li key={s.id}><a href={routeHref({ name: 'help', s: s.id, title })}>{s.title}</a></li>)}
          </ul>
        )}
      </article>
    </PageShell>
  )
}

export default function HelpPage({ section, title, query, context }: { section: string | undefined; title: number | undefined; query: string | undefined; context: NavContext }) {
  const index = guideIndex()
  return section ? <SectionPage index={index} id={section} context={context} title={title} /> : <Contents key={query} index={index} context={context} title={title} asked={query ?? ''} />
}
