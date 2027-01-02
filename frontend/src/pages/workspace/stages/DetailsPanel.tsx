import { useEffect, useRef, useState, type ReactNode } from 'react'

import { api, hasStatus } from '../../../api/client'
import { refreshCoverFromSite, refreshSourceProgress } from '../../../api/metadata'
import { setDramaSeries, updateDramaMetadata } from '../../../api/library'
import { listAllSeries, type SeriesListItem } from '../../../api/series'
import { updateSourceConfig } from '../../../api/source'
import { AddedViaIcon } from '../../../components/AddedViaIcon'
import { ErrorBanner } from '../../../components/ErrorBanner'
import { Field } from '../../../components/Field'
import { humanize, humanizeValue } from '../../../components/labels'
import { Section } from '../../../components/Section'
import { ShareConfirm } from '../../../components/ShareConfirm'
import type { DramaMetadataUpdate } from '../../../types/library'
import { SOURCE_LANGUAGES } from '../../libraryForm'
import {
  buildDetailsPayload,
  expectedValues,
  FIELD_LABELS,
  formFromDrama,
  isEmptyPayload,
  needsShareConfirm,
  reseedForm,
  mediaKind,
  mediaTypeOptions,
  modeLabel,
  NEW_SERIES,
  PUBLICATION_STATUSES,
  serverFieldErrors,
  staleFields,
  startingValues,
  unsavedTabs,
  validateDetails,
  valueText,
  type DetailsErrors,
  type DetailsForm,
  type DetailsPayload,
} from '../detailsForm'
import type { MediaTab } from '../mediaTabs'
import { ADD_SOURCE_LINK_EVENT, SOURCE_URL_FIELD_ID } from '../AddSourceLink'
import { useStage, useStageFocus } from '../StageContext'
import { CreditsCover } from './CreditsCoverPanel'
import { EpisodeSummaryGenerate } from './EpisodeSummaryGenerate'
import { TopicChaptersPanel } from './TopicChaptersPanel'
import { FillFromLink } from './FillFromLink'
import { MediaTabPanel } from './MediaTabPanel'
import { ComicChapterEditPanel } from './ComicChapterEditPanel'
import { TitleRestructurePanel } from './TitleRestructurePanel'
import { ContentModeField } from './SourceModes'
import { SERIES_HELP } from '../../../helpText'
import { useCancellableEffect } from '../../../hooks/useCancellableEffect'
import { useFullSourceLink } from '../../../hooks/useFullSourceLink'
import { useHolds } from '../../../hooks/useHolds'
import { browserStorage, readPref, writePref } from '../../../hooks/usePersistedState'
import { changedKeys, isRecord, pickDraft, useStageDraft } from '../../../hooks/useStageDraft'
import { buttonClass } from '../../../components/uiClasses'

interface Props {
  tab: MediaTab
  // Which forms hold unsaved edits, for the dot on the Details tab.
  onUnsaved: (u: { details: boolean; credits: boolean }) => void
  // The lookup that fills credits (Fill in details), shown under Credits.
  fillIn: ReactNode
}

// One draft for the Details and Credits sub-tabs: a Save on either saves the whole form, and switching tabs keeps it.
const PROGRESS_TYPES = ['manga', 'manhwa', 'manhua', 'novel']
const PROGRESS_RECHECK_MS = 24 * 60 * 60 * 1000
const PROGRESS_NOTICE: Record<string, string> = {
  updated: 'Chapter count and status updated from the site.',
  unchanged: 'Already matches the site.',
  unsupported: "This site doesn't show them, so nothing changed.",
  unreachable: "The site couldn't be reached.",
}
const DETAILS_READ_ONLY = 'You can look at these details but not change them. Ask an admin for edit rights.'
const CHANGED_TEXT = 'These details changed after you started editing. What they say now is below; yours are still in the form. Save again if you still want yours.'
const CHANGED_UNREAD_TEXT = 'These details changed after you started editing, and the newer details could not load. Yours are still in the form. Try Save again soon.'

// Everything but the source language goes in one request, and goes first, so a refused save changes nothing.
async function saveDetails(
  dramaId: number, { metadata, sourceLanguage }: DetailsPayload, guards: Pick<DramaMetadataUpdate, 'expected' | 'confirm_share'>,
) {
  const keys = Object.keys(metadata)
  // The series alone goes to its own route so a phone can still change it.
  const write = keys.every((k) => k === 'series_id' || k === 'new_series_name') ? setDramaSeries : updateDramaMetadata
  if (keys.length) await write(dramaId, { ...metadata, ...guards })
  if (sourceLanguage) await updateSourceConfig(dramaId, { source_language: sourceLanguage })
}

export function DetailsPanel({ tab, onUnsaved, fillIn }: Props) {
  const { dramaId, drama, refetchDrama } = useStage()
  const ro = !useHolds('lines.edit')
  const [loaded] = useState<DetailsForm>(() => formFromDrama(drama))
  // Edits not yet saved survive a stage switch or reload, like the Translate form's, with the values they started from.
  const { draft, raw, save: saveDraft, clear: clearDraft } = useStageDraft(dramaId, 'details', loaded)
  const [form, setForm] = useState<DetailsForm>(() => ({ ...loaded, ...draft }))
  // What the title holds, except for an edited field: that keeps what it held when the edit began.
  const [initial, setInitial] = useState<DetailsForm>(() =>
    startingValues(form, { ...loaded, ...pickDraft(isRecord(raw?.startedFrom) ? raw.startedFrom : null, loaded) }, loaded))
  const [errors, setErrors] = useState<DetailsErrors>({})
  const [series, setSeries] = useState<Pick<SeriesListItem, 'id' | 'name'>[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [notice, setNotice] = useState<string | null>(null)
  // The fields the last save was refused for; `read` once `initial` holds what they say now. `from` is what they held
  // when the edits began.
  const [changed, setChanged] = useState<{ fields: (keyof DetailsForm)[]; read: boolean; from: Partial<DetailsForm> } | null>(null)
  const [askShare, setAskShare] = useState(false)
  const [pressed, setPressed] = useState<'details' | 'credits'>('details')
  const [seriesReloads, setSeriesReloads] = useState(0)
  const [moreSignal, setMoreSignal] = useState(0)
  const [creditsSignal, setCreditsSignal] = useState(0)
  // "Add a source link" in the title header: by its address when Details was not open, by this event when it already is.
  const linkedSignal = useStageFocus('sourceLink', SOURCE_URL_FIELD_ID)
  const [pressedSignal, setPressedSignal] = useState(0)
  useEffect(() => {
    const press = () => setPressedSignal((n) => n + 1)
    window.addEventListener(ADD_SOURCE_LINK_EVENT, press)
    return () => window.removeEventListener(ADD_SOURCE_LINK_EVENT, press)
  }, [])
  const linkSignal = linkedSignal + pressedSignal
  // The press can come before the tab switch it asks for has rendered, so the request waits for Details to show.
  const answeredSignal = useRef(0)
  useEffect(() => {
    if (linkSignal === answeredSignal.current || tab !== 'details') return
    answeredSignal.current = linkSignal
    // Field gives its control the id, so the wrapper carries this one.
    const input = document.querySelector<HTMLInputElement>(`#${SOURCE_URL_FIELD_ID} input`)
    input?.focus({ preventScroll: true })
    input?.scrollIntoView({ block: 'center' })
  }, [linkSignal, tab])

  // Re-seed from the drama when it changes elsewhere (Auto-fill apply, Use
  // this content type, a URL download finishing): only the fields the user
  // has edited keep their value, so a save never sends a stale one back.
  const [seededFrom, setSeededFrom] = useState(drama)
  if (seededFrom !== drama) {
    setSeededFrom(drama)
    const next = formFromDrama(drama)
    setForm(reseedForm(form, initial, next))
    setInitial(startingValues(form, initial, next))
  }

  // On the main PC the field shows the link as saved, video id and all; an edited field is left alone. Both the
  // form and its starting value change, so it never counts as an edit.
  const fullLink = useFullSourceLink(dramaId, drama.source_url)
  useEffect(() => {
    const cleaned = drama.source_url ?? ''
    if (fullLink === cleaned) return
    setForm((f) => (f.source_url === cleaned ? { ...f, source_url: fullLink } : f))
    setInitial((i) => (i.source_url === cleaned ? { ...i, source_url: fullLink } : i))
  }, [fullLink, drama.source_url])

  useCancellableEffect((cancelled) => {
    listAllSeries().then(
      (r) => !cancelled() && setSeries(r.items),
      () => undefined, // the current series still shows by id
    )
  }, [seriesReloads])

  const payload = buildDetailsPayload(form, initial)
  const dirty = !isEmptyPayload(payload)
  const unsaved = unsavedTabs(form, initial)
  useEffect(() => {
    // With `from`, a form left after a refusal is refused again when it comes back, since the newer text shown then is gone.
    if (dirty) saveDraft({ ...changedKeys(form, initial), startedFrom: { ...changedKeys(initial, form), ...changed?.from } })
    else clearDraft()
  }, [dirty, form, initial, changed, saveDraft, clearDraft])
  useEffect(() => {
    onUnsaved({ details: unsaved.details, credits: unsaved.credits })
  }, [onUnsaved, unsaved.details, unsaved.credits])

  const set = (k: keyof DetailsForm) => (e: { target: { value: string } }) => {
    setNotice(null)
    setAskShare(false) // it asked about the form as it was
    setErrors((x) => ({ ...x, [k]: undefined }))
    setForm((f) => ({ ...f, [k]: e.target.value }))
  }

  const holdsImport = useHolds('sources.import')
  const canReadProgress = !ro && holdsImport && !!drama.source_url && PROGRESS_TYPES.includes(drama.media_type ?? '')
  const [readingProgress, setReadingProgress] = useState(false)
  const readProgress = (manual: boolean) => {
    setReadingProgress(true)
    if (manual) setPressed('details')
    refreshSourceProgress(dramaId).then(
      (r) => {
        setReadingProgress(false)
        if (r.outcome === 'updated') refetchDrama()
        if (manual) setNotice(PROGRESS_NOTICE[r.outcome] ?? 'Done.')
      },
      (e: unknown) => {
        setReadingProgress(false)
        if (manual) setError(e)
      },
    )
  }
  // Opening an unfinished title re-checks it at most once a day; a finished one is never re-read on its own.
  useEffect(() => {
    if (!canReadProgress || drama.publication_status === 'completed') return
    const key = `progress-checked-${dramaId}`
    const last = readPref<number>(browserStorage(), key, 0)
    if (Date.now() - last < PROGRESS_RECHECK_MS) return
    writePref(browserStorage(), key, Date.now())
    refreshSourceProgress(dramaId).then((r) => { if (r.outcome === 'updated') refetchDrama() }, () => undefined)
  }, [dramaId, canReadProgress, drama.publication_status, refetchDrama])

  // From here on the edits count as started from what the form shows as the newer details, so Save again replaces them.
  const showNewer = async (fields: (keyof DetailsForm)[]) => {
    const now = await api.getDrama(dramaId).then(formFromDrama, () => null)
    if (now) setInitial((i) => ({ ...i, ...Object.fromEntries(fields.map((k) => [k, now[k]])) }))
    setChanged((c) => ({ fields, read: now !== null, from: { ...Object.fromEntries(fields.map((k) => [k, initial[k]])), ...c?.from } }))
  }

  const save = (confirmShare = false) => {
    const bad = validateDetails(form, initial)
    setErrors(bad)
    // An error on a field inside "More details" must not stay hidden.
    if (bad.custom_tags || bad.episode_summary || bad.episode_brief) setMoreSignal((n) => n + 1)
    if (Object.keys(bad).length || !dirty) return
    const sent = form
    setBusy(true)
    setAskShare(false)
    const guards = { expected: expectedValues(payload.metadata, initial), ...(confirmShare && { confirm_share: true }) }
    saveDetails(dramaId, payload, guards).then(
      () => {
        setBusy(false)
        setError(null)
        setChanged(null)
        setNotice('Details saved.')
        if (payload.metadata.new_series_name) setSeriesReloads((n) => n + 1)
        // What was sent is now saved: the next drama read replaces those
        // fields (a new series only gets its id then).
        setInitial(sent)
        refetchDrama()
        // A new link on a title with no cover takes the site's series picture straight away;
        // a miss is silent because Refresh cover from site reports it on demand.
        const link = payload.metadata.source_url
        const type = payload.metadata.media_type ?? drama.media_type
        if (link && type !== 'novel' && !drama.has_cover_art) {
          refreshCoverFromSite(dramaId).then(() => refetchDrama(), () => undefined)
        }
      },
      async (e: unknown) => {
        const fields = hasStatus(e, 422) ? serverFieldErrors(e.details, e.message) : {}
        const stale = staleFields(e)
        setError(null)
        if (stale.length) await showNewer(stale)
        else if (needsShareConfirm(e)) setAskShare(true)
        else if (Object.keys(fields).length) setErrors(fields)
        else setError(e)
        setBusy(false)
        refetchDrama() // one of two writes may have landed
      },
    )
  }

  const seriesOptions = series.some((s) => String(s.id) === form.series_id) || form.series_id === '' || form.series_id === NEW_SERIES
    ? series
    : [{ id: Number(form.series_id), name: `Series #${form.series_id}` }, ...series]
  // Hidden fields keep their value; only edited fields are ever sent.
  const kind = mediaKind(form.media_type)
  const reason = !dirty ? 'Still needed: a change to save.' : null
  const title = drama.title_en || drama.title_zh || `#${dramaId}`

  const text = (k: keyof DetailsForm, help?: string, type = 'text') => (
    <Field label={FIELD_LABELS[k]} help={help} error={errors[k]}>
      <input type={type} name={k} value={form[k]} onChange={set(k)} disabled={ro} />
    </Field>
  )
  const count = (k: 'chapter_count' | 'episode_number', help: string) => (
    <Field label={FIELD_LABELS[k]} help={help} error={errors[k]}>
      {/* Text, not type=number: a malformed entry must reach the whole-number check, not read as "" (clear). */}
      <input type="text" inputMode="numeric" value={form[k]} onChange={set(k)} disabled={ro} />
    </Field>
  )

  // Add credits (shown beside the romanized credits when there are none) opens the Credits card at its first field.
  const addCredits = () => {
    setCreditsSignal((n) => n + 1)
    setTimeout(() => document.querySelector<HTMLElement>('[aria-label="Credits"] input[name="author"]')?.focus(), 50)
  }

  const stillChanged = changed?.fields.filter((k) => form[k] !== initial[k]) ?? []
  // Both forms start with the same Save. The answer shows under the one that was pressed only: it is not said twice, and the
  // other form may be folded away.
  const saveBar = (which: 'details' | 'credits') => (
    <>
      <div className="actions">
        <button type="submit" className={buttonClass('primary')} disabled={!dirty || busy}>
          Save {which}
        </button>
        {reason && <span className="muted">{reason}</span>}
      </div>
      {ro && <p className="muted">{DETAILS_READ_ONLY}</p>}
      {pressed === which && (
        <>
          <p role="status" hidden={!notice}>{notice}</p>
          {askShare && <ShareConfirm busy={busy} onConfirm={() => save(true)} onCancel={() => setAskShare(false)} />}
          {stillChanged.length > 0 && <p className="error" role="alert">{changed?.read ? CHANGED_TEXT : CHANGED_UNREAD_TEXT}</p>}
          {changed?.read && stillChanged.map((k) => (
            <div key={k} data-testid={`details-changed-${k}`}>
              <strong>{FIELD_LABELS[k]}</strong>
              <p className="result">{valueText(k, initial[k], series)}</p>
              <button type="button" className={buttonClass('ghost', 'sm')} aria-label={`Use this instead: ${FIELD_LABELS[k]}`}
                onClick={() => set(k)({ target: { value: initial[k] } })}>
                Use this instead
              </button>
            </div>
          ))}
          <ErrorBanner error={error} onDismiss={() => setError(null)} />
        </>
      )}
    </>
  )
  const formProps = (which: 'details' | 'credits') => ({
    className: 'source-panel',
    noValidate: true,
    onSubmit: (e: { preventDefault: () => void }) => {
      e.preventDefault()
      setPressed(which)
      save()
    },
  })
  const creditsSummary = [form.author, form.studio].filter(Boolean).join(' · ') || 'none yet'

  return (
    <>
      <MediaTabPanel id="details" active={tab}>
        <section className="panel" aria-label="Edit details">
          <Section storageKey="source.details" defaultOpen openSignal={moreSignal + linkSignal} title="Edit details" summary={`${title} · ${modeLabel(form.media_type)} · ${humanize('language', form.source_language)}`}>
            <form {...formProps('details')}>
              {saveBar('details')}
              <div className="source-grid">
                {text('title_en')}
                {text('title_zh')}
                <Field label="Source language" error={errors.source_language}>
                  <select value={form.source_language} onChange={set('source_language')}>
                    {SOURCE_LANGUAGES.map((l) => <option key={l} value={l}>{humanize('language', l)}</option>)}
                  </select>
                </Field>
                <Field label="Media type" error={errors.media_type}>
                  <select value={form.media_type} onChange={set('media_type')} disabled={ro}>
                    {mediaTypeOptions(initial.media_type).map((m) => (
                      <option key={m} value={m}>{modeLabel(m)}</option>
                    ))}
                  </select>
                </Field>
                {kind === 'audio' && <ContentModeField />}
                <Field
                  label="Series"
                  help={`${SERIES_HELP} A title taken out of a private series stays private.`}
                  error={errors.series_id}
                >
                  <select value={form.series_id} onChange={set('series_id')}>
                    <option value="">No series</option>
                    {seriesOptions.map((s) => (
                      <option key={s.id} value={String(s.id)}>{s.name}</option>
                    ))}
                    <option value={NEW_SERIES}>+ New series…</option>
                  </select>
                </Field>
                {form.series_id === NEW_SERIES && (
                  <Field
                    label={FIELD_LABELS.new_series_name}
                    help="Created when you save. If a series with this name already exists, the title joins it."
                    error={errors.new_series_name}
                  >
                    <input value={form.new_series_name} maxLength={300} onChange={set('new_series_name')} />
                  </Field>
                )}
                <Field label={FIELD_LABELS.publication_status} help="Whether the original is still coming out." error={errors.publication_status}>
                  <select value={form.publication_status} onChange={set('publication_status')} disabled={ro}>
                    {initial.publication_status === '' && <option value="">Not set</option>}
                    {PUBLICATION_STATUSES.map((p) => <option key={p} value={p}>{humanizeValue(p)}</option>)}
                  </select>
                </Field>
                {kind !== 'audio' && count('chapter_count', 'How many chapters the original has. Leave empty if unknown.')}
                {canReadProgress && (
                  <div>
                    <button type="button" className={buttonClass('ghost', 'sm')} disabled={readingProgress} onClick={() => readProgress(true)}>
                      {readingProgress ? 'Asking the site…' : 'Refresh chapters and status from site'}
                    </button>
                  </div>
                )}
                <Field label={FIELD_LABELS.release_date} help="When the stream aired or the title came out. Lets the Library list titles in the order to watch them. Leave empty if unknown." error={errors.release_date}>
                  <input type="date" name="release_date" value={form.release_date} onChange={set('release_date')} disabled={ro} />
                </Field>
                {count('episode_number', 'Orders this title within its series, so the next episode gets this one\'s running summary. Leave empty to use the date added.')}
              </div>
              <div className="details-pair">
                <Field label="Summary" error={errors.summary}>
                  <textarea rows={2} value={form.summary} onChange={set('summary')} disabled={ro} />
                </Field>
                <div className="source-panel">
                  <div id={SOURCE_URL_FIELD_ID}>
                    {text('source_url', 'The page this title came from. The full link is kept for the PC owner; everyone else sees it without any ?query part, which can hold a download token.', 'url')}
                  </div>
                  <AddedViaIcon via={drama?.added_via} withText />
                  {!ro && <FillFromLink
                    dramaId={dramaId}
                    link={form.source_url}
                    savedLink={initial.source_url}
                    current={form}
                    onUse={(values) => {
                      setNotice(null)
                      setForm((f) => ({ ...f, ...values }))
                    }}
                  />}
                </div>
              </div>
              <Section
                storageKey="source.details.more"
                openSignal={moreSignal}
                title="More details"
                summary="Tags, episode summary, chapters"
              >
                {text('custom_tags', 'Comma-separated, e.g. bl, favorite.')}
                <Field
                  label={FIELD_LABELS.episode_summary}
                  help="Key events, open threads and character state. Given to the next episode's translation as context. Filled in after a translation run; edit it freely, a run never replaces your text."
                  error={errors.episode_summary}
                >
                  <textarea rows={3} value={form.episode_summary} onChange={set('episode_summary')} disabled={ro} />
                </Field>
                {!ro && <EpisodeSummaryGenerate
                  dramaId={dramaId}
                  onGenerated={(text) => set('episode_summary')({ target: { value: text } })}
                />}
                <strong>Topic chapters</strong>
                <p className="muted">Timed chapters for a long stream, made with the summary engine. Shown on the Watch page; the timestamp list and the subtitled-video export use them too.</p>
                <TopicChaptersPanel dramaId={dramaId} />
                <Field
                  label={FIELD_LABELS.episode_brief}
                  help="Written by one extra request that reads the whole episode before translating (Settings > Translation style: Read the whole episode before translating) and given to every batch. Edit it freely; it is used as written. Empty means the next run writes a new one. A wrong brief colours every line."
                  error={errors.episode_brief}
                >
                  <textarea rows={4} value={form.episode_brief} onChange={set('episode_brief')} disabled={ro} />
                </Field>
              </Section>
            </form>
          </Section>
        </section>
        {mediaKind(drama.media_type) === 'comic' && <ComicChapterEditPanel />}
        {mediaKind(drama.media_type) !== 'audio' && <TitleRestructurePanel />}
      </MediaTabPanel>
      <MediaTabPanel id="credits" shownOn="details" active={tab}>
        <section className="panel" aria-label="Credits">
          <Section storageKey="source.credits" openSignal={creditsSignal} title="Credits" summary={creditsSummary}>
            <form {...formProps('credits')}>
              {ro ? <p className="muted">You can look at the credits but not change them.</p> : saveBar('credits')}
              <div className="source-grid">
                {text('author')}
                {kind !== 'novel' && text('studio')}
                {kind === 'audio' && text('director')}
                {kind === 'audio' && text('voice_actors', 'Comma-separated.')}
                {text('genre', 'For example, xianxia, romance, mystery.')}
              </div>
            </form>
          </Section>
        </section>
        <section className="panel" aria-label="Cover and romanized credits">
          <Section storageKey="source.cover" title="Cover and romanized credits" summary="Cover image, readable names">
            <CreditsCover onAddCredits={addCredits} />
          </Section>
        </section>
        {fillIn}
      </MediaTabPanel>
    </>
  )
}
