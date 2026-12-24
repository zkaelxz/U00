/*
 * "Story tools": who is, explain, recap, relationship map, the universe
 * wiki and Q&A. Each AI call is synchronous on the server and may answer
 * 429 (busy) or 403 (paid engine); each shows its own error line. With
 * Spoiler-free on, calls send up_to_line_idx = the last line of this page.
 */
import { useEffect, useRef, useState, type FormEvent } from 'react'

import { readerApi, wikiMarkdownUrl } from '../../api/reader'
import { ConfirmButton } from '../../components/ConfirmButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { tidy } from '../../components/labels'
import { Section } from '../../components/Section'
import type {
  ReaderChatTurn,
  ReaderRecap,
  ReaderRelationshipMap,
  ReaderWikiList,
} from '../../types/reader'
import type { TranslateEngine } from '../../types/translate'
import { ActionError, EditInTranslate } from './ReaderAction'
import { useStoredState } from '../../hooks/useStoredRun'
import { useAction } from '../../hooks/useAction'
import { ENGINE_PICKER_ID, EngineLine, EnginePicker } from './ReaderEngine'
import { trimHistory } from './readerPrefsStore'
import type { ChosenForYou } from '../../hooks/useChosenForYou'
import { Paged } from '../../components/ShowMore'

type Common = {
  dramaId: number
  page: number
  chapterSize: number
  boundary: number | undefined
  engines: TranslateEngine[]
  enginesOff?: TranslateEngine[]
  engine: string | null
  chosen: ChosenForYou
  onEngine: (name: string) => void
}

const scope = (boundary: number | undefined) => (boundary === undefined ? {} : { up_to_line_idx: boundary })

function Answer({ text }: { text: string | null | undefined }) {
  if (text === undefined) return null
  return (
    <p className="result reader-answer" role="status">
      {text || 'No answer came back. Try rewording it.'}
    </p>
  )
}

/** Says when an answer rests on the start of a long title only. */
function FirstLinesOnly({ lines }: { lines: number | null | undefined }) {
  return lines ? <p className="muted">Read only the first {lines} lines, so later parts are missing.</p> : null
}

const isAnswer = (v: unknown): v is string | undefined => v === undefined || typeof v === 'string'
const isObject = <T extends object>(v: unknown): v is T => typeof v === 'object' && v !== null && !Array.isArray(v)

function WhoExplain({ dramaId, boundary, engine, paid }: { dramaId: number; boundary: number | undefined; engine: string | null; paid: boolean }) {
  const [name, setName] = useState('')
  const [phrase, setPhrase] = useState('')
  // The last answers are kept per story (cleared at sign-out): they are paid AI calls.
  const [who, setWho] = useStoredState<string | undefined>(`reader.who.${dramaId}`, undefined, isAnswer)
  const [explained, setExplained] = useStoredState<string | undefined>(`reader.explain.${dramaId}`, undefined, isAnswer)
  const whoAct = useAction(async () => {
    setWho((await readerApi.who(dramaId, { name: name.trim(), engine: engine ?? undefined, ...scope(boundary) })).answer ?? '')
  })
  const explainAct = useAction(async () => {
    setExplained((await readerApi.explain(dramaId, { phrase: phrase.trim(), engine: engine ?? undefined, ...scope(boundary) })).answer ?? '')
  })
  const submit = (fn: () => void) => (e: FormEvent) => {
    e.preventDefault()
    fn()
  }
  return (
    <>
      <form className="reader-ask-row" onSubmit={submit(() => void whoAct.run())}>
        <Field label="Who is…">
          <input value={name} maxLength={200} placeholder="A character's name" onChange={(e) => setName(e.target.value)} />
        </Field>
        <button type="submit" disabled={!name.trim() || engine === '' || whoAct.busy}>
          {whoAct.busy ? 'Asking…' : 'Ask'}
        </button>
      </form>
      <ActionError action={whoAct} paidEngine={paid} />
      <Answer text={who} />
      <form className="reader-ask-row" onSubmit={submit(() => void explainAct.run())}>
        <Field label="Explain">
          <input value={phrase} maxLength={200} placeholder="A phrase or reference" onChange={(e) => setPhrase(e.target.value)} />
        </Field>
        <button type="submit" disabled={!phrase.trim() || engine === '' || explainAct.busy}>
          {explainAct.busy ? 'Explaining…' : 'Explain'}
        </button>
      </form>
      <ActionError action={explainAct} paidEngine={paid} />
      <Answer text={explained} />
    </>
  )
}

function RecapAndMap({ dramaId, page, chapterSize, boundary, engine, paid }: Omit<Common, 'engines' | 'enginesOff' | 'onEngine' | 'chosen'> & { paid: boolean }) {
  const [recap, setRecap] = useStoredState<ReaderRecap | null>(`reader.recap.${dramaId}`, null, isObject)
  const [map, setMap] = useStoredState<ReaderRelationshipMap | null>(`reader.map.${dramaId}`, null, isObject)
  const recapAct = useAction(async () => {
    setRecap(await readerApi.recap(dramaId, { page, chapter_size: chapterSize, engine: engine ?? undefined }))
  })
  const mapAct = useAction(async () => {
    setMap(await readerApi.relationships(dramaId, { engine: engine ?? undefined, ...scope(boundary) }))
  })
  return (
    <>
      <div className="actions">
        <button type="button" disabled={engine === '' || recapAct.busy || page <= 1} onClick={() => void recapAct.run()}>
          {recapAct.busy ? 'Summarising…' : 'Recap before this page'}
        </button>
        <button type="button" disabled={engine === '' || mapAct.busy} onClick={() => void mapAct.run()}>
          {mapAct.busy ? 'Mapping…' : 'Map relationships'}
        </button>
      </div>
      {page <= 1 && <p className="muted">Recap needs a page before this one.</p>}
      <ActionError action={recapAct} paidEngine={paid} />
      {recap && (
        <>
          <Answer text={recap.summary} />
          {recap.truncated && <p className="muted">Summary covers the last 400 lines.</p>}
        </>
      )}
      <ActionError action={mapAct} paidEngine={paid} />
      {map && (
        <div className="reader-map">
          <FirstLinesOnly lines={map.first_lines_only} />
          {map.characters.length === 0 ? (
            <p className="muted">No characters found yet.</p>
          ) : (
            <>
              <h2 className="subhead">Characters</h2>
              <EditInTranslate dramaId={dramaId} focus="characters" />
              <Paged items={map.characters} testId="characters-more">
                {(visible) => (
                  <ul>
                    {visible.map((c, i) => (
                      <li key={`${String(c.name)}-${i}`}>
                        <strong>{String(c.name ?? '')}</strong>
                        {c.role ? <span className="muted"> · {String(c.role)}</span> : null}
                        {c.description ? <div>{String(c.description)}</div> : null}
                      </li>
                    ))}
                  </ul>
                )}
              </Paged>
              {map.relationships.length > 0 && (
                <>
                  <h2 className="subhead">Relationships</h2>
                  <Paged items={map.relationships} testId="relationships-more">
                    {(visible) => (
                      <ul>
                        {visible.map((r, i) => (
                          <li key={i}>
                            {String(r.from ?? '')} → {String(r.to ?? '')}: {String(r.relation ?? '')}
                            {r.note ? <span className="muted"> ({String(r.note)})</span> : null}
                          </li>
                        ))}
                      </ul>
                    )}
                  </Paged>
                </>
              )}
              {map.mermaid && (
                <details className="reader-mermaid">
                  <summary>Diagram text (Mermaid)</summary>
                  <pre>{map.mermaid}</pre>
                </details>
              )}
            </>
          )}
        </div>
      )}
    </>
  )
}

function WikiSection({ dramaId, boundary, engines, engine, paid }: {
  dramaId: number
  boundary: number | undefined
  engines: TranslateEngine[]
  engine: string | null
  paid: boolean
}) {
  const [wiki, setWiki] = useState<ReaderWikiList | null>(null)
  const [loadError, setLoadError] = useState<unknown>(null)
  const [type, setType] = useState('')
  const [progress, setProgress] = useState<string | null>(null)
  const stop = useRef(false)
  // Leaving the page stops the update loop after its current batch.
  useEffect(() => () => {
    stop.current = true
  }, [])

  const params = { ...scope(boundary), ...(type ? { entry_type: type } : {}) }
  const key = JSON.stringify(params)
  const [reloadTick, setReloadTick] = useState(0)
  useEffect(() => {
    let live = true
    readerApi.wiki(dramaId, JSON.parse(key)).then(
      (w) => {
        if (!live) return
        setWiki(w)
        setLoadError(null)
      },
      (e: unknown) => {
        if (live) setLoadError(e)
      },
    )
    return () => {
      live = false
    }
  }, [dramaId, key, reloadTick])

  // Resumable: each call does one bounded batch; call again from
  // next_line_idx while lines remain. resumeAt holds where to continue
  // after a failure (e.g. 429) or Stop.
  const [resumeAt, setResumeAt] = useState<number | null>(null)
  const update = useAction(async (from: number) => {
    stop.current = false
    let next: number | null = from
    let total = 0
    try {
      while (next !== null) {
        setResumeAt(next)
        const r = await readerApi.updateWiki(dramaId, { engine: engine ?? undefined, from_line_idx: next, ...scope(boundary) })
        total += r.updated
        next = r.remaining > 0 ? r.next_line_idx : null
        if (next === null) {
          setResumeAt(null)
          setProgress(`Done. Updated ${total} entries.`)
        } else if (stop.current) {
          setResumeAt(next)
          setProgress(`Stopped. Updated ${total} entries; ${r.remaining} lines left.`)
          break
        } else {
          setProgress(`Updated ${total} so far · ${r.remaining} lines left…`)
        }
      }
    } finally {
      setReloadTick((n) => n + 1)
    }
  })
  const clear = useAction(async () => {
    await readerApi.clearWiki(dramaId)
    setProgress(null)
    setReloadTick((n) => n + 1)
  })

  const entries = wiki?.entries ?? []
  return (
    <Section
      title="Universe wiki"
      storageKey="reader.wiki"
      count={entries.length > 0 ? entries.length : undefined}
      summary="People, places and things so far"
    >
      <ErrorBanner error={loadError} />
      <EngineLine engines={engines} engine={engine} />
      <div className="actions">
        <button type="button" disabled={engine === '' || update.busy} onClick={() => void update.run(0)}>
          {update.busy ? 'Updating…' : 'Update wiki'}
        </button>
        {update.busy && (
          <button type="button" className="link" onClick={() => (stop.current = true)}>
            Stop
          </button>
        )}
        {!update.busy && resumeAt !== null && (
          <button type="button" onClick={() => void update.run(resumeAt ?? 0)}>
            Continue updating
          </button>
        )}
      </div>
      {progress && <p className="muted" role="status">{progress}</p>}
      {/* After a 429 part-way through, "Try again" continues from where it stopped. */}
      <ActionError action={{ ...update, retry: () => void update.run(resumeAt ?? 0) }} paidEngine={paid} />
      {wiki && wiki.entry_types.length > 1 && (entries.length > 0 || type !== '') && (
        <Field label="Show">
          <select value={type} onChange={(e) => setType(e.target.value)}>
            <option value="">Everything</option>
            {wiki.entry_types.map((t) => <option key={t} value={t}>{tidy(t)}</option>)}
          </select>
        </Field>
      )}
      {wiki && entries.length === 0 && <p className="muted">No wiki entries yet. Update the wiki to build it.</p>}
      {entries.length > 0 && (
        <Paged items={entries} resetKey={type} testId="wiki-more">
          {(visible) => (
            <ul className="reader-wiki">
              {visible.map((e, i) => (
                <li key={e.id ?? i}>
                  <strong>{e.name}</strong>
                  {e.entry_type && <span className="badge">{tidy(e.entry_type)}</span>}
                  {e.description && <div>{e.description}</div>}
                </li>
              ))}
            </ul>
          )}
        </Paged>
      )}
      {entries.length > 0 && (
        <div className="actions">
          <a href={wikiMarkdownUrl(dramaId, params)} download>Export .md</a>
          <ConfirmButton
            name="wiki"
            label="Clear…"
            confirmLabel="Confirm clear wiki"
            busy={clear.busy}
            disabled={update.busy}
            onConfirm={() => void clear.run()}
          />
        </div>
      )}
      <ActionError action={clear} />
    </Section>
  )
}

const NO_TURNS: ReaderChatTurn[] = []

function AskSection({ dramaId, engines, engine, paid }: { dramaId: number; engines: TranslateEngine[]; engine: string | null; paid: boolean }) {
  const [history, setHistory] = useStoredState<ReaderChatTurn[]>(`reader.ask.${dramaId}`, NO_TURNS, Array.isArray as (v: unknown) => v is ReaderChatTurn[])
  const [question, setQuestion] = useState('')
  const [firstLines, setFirstLines] = useState<number | null>(null)
  const ask = useAction(async (q: string) => {
    const r = await readerApi.ask(dramaId, { question: q, chat_history: trimHistory(history), engine: engine ?? undefined })
    setHistory((h) => trimHistory([...h, { role: 'user', content: q }, { role: 'assistant', content: r.answer ?? '' }]))
    setFirstLines(r.first_lines_only ?? null)
    setQuestion('')
  })
  const latest = [...history].reverse().find((t) => t.role === 'assistant')
  return (
    <Section title="Ask about the story" storageKey="reader.ask" summary="Questions answered from the title's own lines">
      <p className="muted">Q&amp;A can use lines after this page. In a title over 300 lines it reads only the first 300.</p>
      <EngineLine engines={engines} engine={engine} />
      {history.length > 0 && (
        <ol className="reader-chat" aria-label="Conversation">
          {history.map((t, i) => (
            <li key={i} className={t.role === 'user' ? 'reader-chat-user' : 'reader-chat-ai'}>
              <span className="muted">{t.role === 'user' ? 'You' : 'AI'}</span>
              <div>{t.content || 'No answer came back.'}</div>
            </li>
          ))}
        </ol>
      )}
      <FirstLinesOnly lines={history.length > 0 ? firstLines : null} />
      <p className="sr-only" aria-live="polite">{latest ? latest.content || 'No answer came back.' : ''}</p>
      <form
        className="stack"
        onSubmit={(e) => {
          e.preventDefault()
          if (question.trim()) void ask.run(question.trim())
        }}
      >
        <Field label="Question">
          <textarea rows={2} maxLength={2000} value={question} onChange={(e) => setQuestion(e.target.value)} />
        </Field>
        <div className="actions">
          <button type="submit" disabled={!question.trim() || engine === '' || ask.busy}>
            {ask.busy ? 'Asking…' : 'Ask'}
          </button>
          {history.length > 0 && (
            <button type="button" className="link" onClick={() => setHistory([])}>Clear conversation</button>
          )}
        </div>
      </form>
      <ActionError action={ask} paidEngine={paid} />
    </Section>
  )
}

export function StorySection(p: Common & { spoilerFree: boolean }) {
  const paid = p.engine !== null && !p.engines.find((e) => e.name === p.engine)?.free
  return (
    <>
      <Section title="Story tools" storageKey="reader.story" summary={p.spoilerFree ? 'Spoiler-free' : 'Spoiler-free off'}>
        <div id={ENGINE_PICKER_ID}>
          <EnginePicker engines={p.engines} off={p.enginesOff} engine={p.engine} chosen={p.chosen} onChange={p.onEngine} />
        </div>
        {!p.spoilerFree && (
          <p className="muted">Spoiler-free is off: Who is, Explain, relationships and the wiki may use later lines.</p>
        )}
        <WhoExplain dramaId={p.dramaId} boundary={p.boundary} engine={p.engine} paid={paid} />
        <RecapAndMap
          dramaId={p.dramaId}
          page={p.page}
          chapterSize={p.chapterSize}
          boundary={p.boundary}
          engine={p.engine}
          paid={paid}
        />
      </Section>
      <WikiSection dramaId={p.dramaId} boundary={p.boundary} engines={p.engines} engine={p.engine} paid={paid} />
      <AskSection dramaId={p.dramaId} engines={p.engines} engine={p.engine} paid={paid} />
    </>
  )
}
