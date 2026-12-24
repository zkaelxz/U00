import { useEffect, useId, useRef, useState } from 'react'

import { addSeriesPerson, updateSeriesPerson } from '../../../api/seriesPeople'
import { deleteSeriesCharacter, listSeriesCharacters } from '../../../api/stageDeletes'
import { ErrorBanner } from '../../../components/ErrorBanner'
import { DisabledReason } from '../../../components/DisabledReason'
import { Field } from '../../../components/Field'
import { RetryBanner } from '../../../components/RetryBanner'
import { Section } from '../../../components/Section'
import { describeError } from '../../../components/errorMessages'
import { buttonClass } from '../../../components/uiClasses'
import type { SeriesCharacter } from '../../../types/autotuneGlossary'
import { ConfirmButton } from '../../../components/ConfirmButton'
import { usePcOnly } from '../../../hooks/usePcOnly'
import {
  CLEAR_PRONOUNS,
  CUSTOM,
  PRONOUN_PRESETS,
  buildPersonCreate,
  buildPersonUpdate,
  bulkPronounsProblem,
  bulkPronounsSummary,
  isPersonDirty,
  peopleCount,
  personProblem,
  planBulkPronouns,
  toBulkPronounsForm,
  toPersonForm,
  type BulkPronounsForm,
  type PersonForm,
} from './seriesPeopleForm'
import { CastPicture, CastPictureDialog } from './CastPicture'
import './seriesCast.css'
import { useCancellableEffect } from '../../../hooks/useCancellableEffect'

const PRONOUNS_HELP =
  'Fixes this person\'s pronouns in translation for every title in the series. ' +
  'A title\'s own Characters table can override them for that title.'

// A comic has no Characters table and no Auto QC; its pages are matched to a person by name.
const COMIC_HELP = {
  pronouns: 'Used on every page of every title in the series.',
  aliases: 'Every way the comic writes this person\'s name, separated by |: the name itself first, then nicknames and titles. The text on a page is matched to them by these.',
  notes: 'Speaking style, relationships, anything worth remembering. A page is sent the first 300 characters.',
}

// Name, pronouns (preset or custom), aliases and notes: shared by the
// inline edit and the add form.
function PersonFields({ form, set, comic }: {
  form: PersonForm
  set: <K extends keyof PersonForm>(k: K, v: PersonForm[K]) => void
  comic: boolean
}) {
  return (
    <div className="series-person-grid">
      <Field label="Name">
        <input value={form.character_name} maxLength={200} onChange={(e) => set('character_name', e.target.value)} />
      </Field>
      <Field label="Pronouns" help={comic ? COMIC_HELP.pronouns : PRONOUNS_HELP}>
        <select value={form.pronoun_choice} onChange={(e) => set('pronoun_choice', e.target.value)}>
          <option value="">Unspecified (use the default)</option>
          {PRONOUN_PRESETS.map((p) => <option key={p} value={p}>{p}</option>)}
          <option value={CUSTOM}>Custom…</option>
        </select>
      </Field>
      {form.pronoun_choice === CUSTOM && (
        <Field label="Custom pronouns">
          <input value={form.custom_pronouns} maxLength={40} placeholder="e.g. xe/xem" onChange={(e) => set('custom_pronouns', e.target.value)} />
        </Field>
      )}
      <Field label="Aliases" help={comic ? COMIC_HELP.aliases : 'Nicknames and other spellings, separated by |. A Chinese alias lets Auto QC check this name.'}>
        <input value={form.aliases} maxLength={1000} onChange={(e) => set('aliases', e.target.value)} />
      </Field>
      <div className="series-person-wide">
        <Field label="Notes" help={comic ? COMIC_HELP.notes : 'Speaking style, relationships, anything worth remembering.'}>
          <input value={form.notes} maxLength={2000} onChange={(e) => set('notes', e.target.value)} />
        </Field>
      </div>
    </div>
  )
}

function useForm(initial: () => PersonForm) {
  const [form, setForm] = useState<PersonForm>(initial)
  const set = <K extends keyof PersonForm>(k: K, v: PersonForm[K]) => setForm((f) => ({ ...f, [k]: v }))
  return { form, setForm, set }
}

function EditPerson({ seriesId, person, comic, onSaved, onCancel }: {
  seriesId: number
  person: SeriesCharacter
  comic: boolean
  onSaved: (p: SeriesCharacter) => void
  onCancel: () => void
}) {
  const { form, set } = useForm(() => toPersonForm(person))
  const saveReasonId = useId()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const changes = buildPersonUpdate(person, form)
  const dirty = isPersonDirty(changes)

  const save = () => {
    const p = personProblem(form)
    setProblem(p)
    if (p) return
    setBusy(true)
    setError(null)
    updateSeriesPerson(seriesId, person.id, changes).then(
      (saved) => {
        setBusy(false)
        onSaved(saved)
      },
      (e: unknown) => {
        setBusy(false)
        setError(e)
      },
    )
  }

  return (
    <fieldset className="series-person-edit" aria-label={`Edit ${person.character_name}`}>
      <legend>Editing {person.character_name}</legend>
      <PersonFields form={form} set={set} comic={comic} />
      {problem && <p className="error" role="alert">{problem}</p>}
      <div className="actions">
        <button type="button" className={buttonClass('primary')} disabled={!dirty || busy} aria-describedby={dirty ? undefined : saveReasonId} onClick={save}>
          {busy ? 'Saving…' : 'Save'}
        </button>
        <DisabledReason id={saveReasonId}>{!dirty && 'a change to save.'}</DisabledReason>
        <button type="button" className={buttonClass('secondary')} disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
    </fieldset>
  )
}

function AddPerson({ seriesId, comic, onAdded }: { seriesId: number; comic: boolean; onAdded: (p: SeriesCharacter) => void }) {
  const { form, setForm, set } = useForm(() => toPersonForm())
  const addReasonId = useId()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [problem, setProblem] = useState<string | null>(null)

  const add = () => {
    const p = personProblem(form)
    setProblem(p)
    if (p) return
    setBusy(true)
    setError(null)
    addSeriesPerson(seriesId, buildPersonCreate(form)).then(
      (saved) => {
        setBusy(false)
        setForm(toPersonForm())
        onAdded(saved)
      },
      (e: unknown) => {
        setBusy(false)
        setError(e)
      },
    )
  }

  return (
    <fieldset className="series-person-add" aria-label="Add a person to the series">
      <legend>Add a person</legend>
      <PersonFields form={form} set={set} comic={comic} />
      {problem && <p className="error" role="alert">{problem}</p>}
      <div className="actions">
        <button type="button" disabled={busy || !form.character_name.trim()} aria-describedby={form.character_name.trim() ? undefined : addReasonId} onClick={add}>
          {busy ? 'Adding…' : 'Add person'}
        </button>
        <DisabledReason id={addReasonId}>{!form.character_name.trim() && 'a name.'}</DisabledReason>
      </div>
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
    </fieldset>
  )
}

type BulkFailure = { id: number; name: string; error: unknown }

// "Bulk pronouns" (parity X16): one pronoun choice for every ticked person.
// No bulk route exists, so it edits them one at a time through the
// per-person route, sending only {pronouns} and only to people whose
// pronouns differ. Failed people stay ticked for a retry.
function BulkPronouns({ seriesId, cast, comic, selected, onSelect, onUpdated, onRunning }: {
  seriesId: number
  cast: SeriesCharacter[]
  comic: boolean
  selected: ReadonlySet<number>
  onSelect: (ids: Set<number>) => void
  onUpdated: (p: SeriesCharacter) => void
  onRunning: (running: boolean) => void
}) {
  const [form, setForm] = useState<BulkPronounsForm>(toBulkPronounsForm)
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null)
  const [result, setResult] = useState<{ summary: string; failures: BulkFailure[] } | null>(null)
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  const n = selected.size
  const running = progress !== null
  const reason = bulkPronounsProblem(n, form)

  const run = async () => {
    const plan = planBulkPronouns(cast, selected, form)
    const failures: BulkFailure[] = []
    let updated = 0
    setResult(null)
    onRunning(true)
    for (let i = 0; i < plan.send.length; i++) {
      const p = plan.send[i]
      setProgress({ done: i + 1, total: plan.send.length })
      try {
        const saved = await updateSeriesPerson(seriesId, p.id, plan.body)
        updated++
        if (alive.current) onUpdated(saved)
      } catch (e: unknown) {
        failures.push({ id: p.id, name: p.character_name, error: e })
      }
      if (!alive.current) {
        onRunning(false)
        return
      }
    }
    setProgress(null)
    onRunning(false)
    onSelect(new Set(failures.map((f) => f.id)))
    setResult({
      summary: bulkPronounsSummary({ updated, unchanged: plan.unchanged.length, failed: failures.length }, plan.pronouns),
      failures,
    })
  }

  return (
    <Section
      storageKey="translate.characters.series.bulk"
      title="Bulk pronouns"
      summary={n ? `${peopleCount(n)} selected` : 'tick people in the list to set their pronouns together'}
    >
      <div className="series-bulk">
        <p className="muted">Tick people in the list above, then pick the pronouns to give them all.</p>
        <div className="actions">
          <button type="button" className={buttonClass('ghost', 'sm')} disabled={running || n === cast.length} onClick={() => onSelect(new Set(cast.map((c) => c.id)))}>
            Select all
          </button>
          <button type="button" className={buttonClass('ghost', 'sm')} disabled={running || n === 0} onClick={() => onSelect(new Set())}>
            Clear
          </button>
          <span className="muted">{peopleCount(n)} selected</span>
        </div>
        <div className="series-person-grid">
          <Field label="Set pronouns to" help={comic ? COMIC_HELP.pronouns : PRONOUNS_HELP}>
            <select value={form.choice} disabled={running} onChange={(e) => setForm((f) => ({ ...f, choice: e.target.value }))}>
              <option value="">Choose…</option>
              <option value={CLEAR_PRONOUNS}>Unspecified (clear them)</option>
              {PRONOUN_PRESETS.map((p) => <option key={p} value={p}>{p}</option>)}
              <option value={CUSTOM}>Custom…</option>
            </select>
          </Field>
          {form.choice === CUSTOM && (
            <Field label="Custom pronouns for selected">
              <input value={form.custom} maxLength={40} placeholder="e.g. xe/xem" disabled={running} onChange={(e) => setForm((f) => ({ ...f, custom: e.target.value }))} />
            </Field>
          )}
        </div>
        <div className="actions">
          <button
            type="button"
            className={buttonClass('primary')}
            disabled={running || reason !== null}
            aria-describedby={reason && !running ? `bulk-pronouns-reason-${seriesId}` : undefined}
            onClick={() => void run()}
          >
            {n ? `Set pronouns for ${n} selected` : 'Set pronouns for selected'}
          </button>
          {reason && !running && <span className="muted" id={`bulk-pronouns-reason-${seriesId}`}>{reason}</span>}
        </div>
        {progress && <p role="status">Updating {progress.done} of {progress.total}…</p>}
        {result && <p role="status">{result.summary}</p>}
        {result && result.failures.length > 0 && (
          <div className="series-bulk-failures" role="alert">
            <strong>Not updated (still ticked, so you can try again):</strong>
            <ul>
              {result.failures.map((f) => {
                const { title, detail } = describeError(f.error)
                return (
                  <li key={f.id}>
                    <strong>{f.name}</strong>: {title}
                    {detail && <span className="muted"> {detail}</span>}
                  </li>
                )
              })}
            </ul>
          </div>
        )}
      </div>
    </Section>
  )
}

const byName = (a: SeriesCharacter, b: SeriesCharacter) =>
  a.character_name < b.character_name ? -1 : a.character_name > b.character_name ? 1 : 0

// Characters → "Series cast (n)": the series-level people shared by every
// drama in the series. Adding and editing (name, pronouns, aliases, notes)
// work remotely (lines.edit); removing one is PC-only. On a comic it is the
// whole tab, titled "Cast": a comic has no speakers above it, and its pages are
// where a person's picture is cut from.
export function SeriesCast({ seriesId, refresh = 0, comicId }: {
  seriesId: number
  /** Bumped by the Characters panel after it adds someone (C08). */
  refresh?: number
  /** The open title, when it is a comic. */
  comicId?: number
}) {
  const comic = comicId !== undefined
  const [cast, setCast] = useState<SeriesCharacter[] | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [removeError, setRemoveError] = useState<unknown>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [editing, setEditing] = useState<number | null>(null)
  // Ticked people, kept per series so switching series drops the ticks.
  const [pick, setPick] = useState<{ seriesId: number; ids: Set<number> }>(() => ({ seriesId, ids: new Set() }))
  const [bulkRunning, setBulkRunning] = useState(false)
  // Whose picture is being picked, and the page the picker was last on.
  const [picking, setPicking] = useState<number | null>(null)
  const [pageNumber, setPageNumber] = useState(1)
  const [reloads, setReloads] = useState(0)
  const pc = usePcOnly()

  useCancellableEffect((cancelled) => {
    listSeriesCharacters(seriesId).then(
      (c) => !cancelled() && setCast(c),
      (e: unknown) => !cancelled() && setError(e),
    )
  }, [seriesId, refresh, reloads])

  const remove = (c: SeriesCharacter) => {
    setRemoveError(null)
    setNotice(null)
    deleteSeriesCharacter(seriesId, c.id).then(
      () => {
        setError(null)
        setNotice(`Removed ${c.character_name} from the series.`)
        setCast((cur) => cur && cur.filter((x) => x.id !== c.id))
      },
      setRemoveError,
    )
  }

  // Replace by id, never by position.
  const replace = (p: SeriesCharacter) => setCast((cur) => cur && cur.map((x) => (x.id === p.id ? p : x)))
  const saved = (p: SeriesCharacter) => {
    setEditing(null)
    setNotice(`Saved ${p.character_name}.`)
    setCast((cur) => cur && cur.map((x) => (x.id === p.id ? p : x)).sort(byName))
  }
  const added = (p: SeriesCharacter) => {
    setNotice(`Added ${p.character_name} to the series.`)
    setCast((cur) => [...(cur ?? []).filter((x) => x.id !== p.id), p].sort(byName))
  }

  const pictured = (p: SeriesCharacter) => {
    // Only their own dialog: another person's may be open by the time a slow answer arrives.
    setPicking((cur) => (cur === p.id ? null : cur))
    setNotice(`${p.picture_version ? 'Saved' : 'Removed'} the picture of ${p.character_name}.`)
    replace(p)
  }

  if (!cast && comic) {
    return error
      ? <RetryBanner error={error} what="the cast" onRetry={() => { setError(null); setReloads((n) => n + 1) }} />
      : <div className="skeleton-block series-cast-loading" role="status" aria-busy="true" aria-label="Loading the cast" />
  }
  // Not loaded (or failed to load): only a load error.
  if (!cast) return <ErrorBanner error={error} onDismiss={() => setError(null)} />

  // Only people still in the list count as ticked (a removed one drops out).
  const ticked = pick.seriesId === seriesId ? pick.ids : new Set<number>()
  const selected = new Set(cast.filter((c) => ticked.has(c.id)).map((c) => c.id))
  const select = (ids: Set<number>) => setPick({ seriesId, ids })
  const toggle = (id: number, on: boolean) => {
    const next = new Set(selected)
    if (on) next.add(id)
    else next.delete(id)
    select(next)
  }
  const add = <AddPerson seriesId={seriesId} comic={comic} onAdded={added} />

  return (
    <Section
      storageKey={comic ? 'translate.characters.cast' : 'translate.characters.series'}
      title={comic ? 'Cast' : 'Series cast'}
      defaultOpen={comic}
      count={cast.length}
      summary={cast.length ? 'shared by every title in the series' : 'no one yet'}
    >
      {comic && (
        <p className="muted">
          Every page is translated with everyone's name and pronouns, and the first 20 notes in this list. A picture also helps the translator recognise the person on the page. Pages already translated change only when you translate them again.
        </p>
      )}
      {!comic && add}
      {cast.length === 0 && (
        <p className="muted">
          {comic
            ? "No one yet. Add the series' recurring people below; once someone is listed, you can cut a picture of them out of a page."
            : "No one yet. Add the series' recurring people above."}
        </p>
      )}
      {cast.length > 0 && (
        <ul className="series-cast" data-testid="series-cast">
          {cast.map((c) => (
            <li key={c.id}>
              {editing === c.id ? (
                <EditPerson seriesId={seriesId} person={c} comic={comic} onSaved={saved} onCancel={() => setEditing(null)} />
              ) : (
                <>
                  <label className="series-cast-pick">
                    <input
                      type="checkbox"
                      aria-label={`Select ${c.character_name}`}
                      checked={selected.has(c.id)}
                      disabled={bulkRunning}
                      onChange={(e) => toggle(c.id, e.target.checked)}
                    />
                  </label>
                  {(comic || c.picture_version) && <CastPicture seriesId={seriesId} person={c} />}
                  <span className="series-cast-who">
                    <strong>{c.character_name}</strong>
                    {c.pronouns && <span className="muted"> · {c.pronouns}</span>}
                    {c.aliases && <span className="muted"> · also {c.aliases}</span>}
                    {c.notes && <span className="muted series-cast-notes">{c.notes}</span>}
                  </span>
                  <span className="actions">
                    {comic && (
                      <button type="button" aria-label={`${c.picture_version ? 'Change' : 'Add'} picture of ${c.character_name}`} disabled={bulkRunning} onClick={() => setPicking(c.id)}>
                        {c.picture_version ? 'Change picture' : 'Add picture'}
                      </button>
                    )}
                    <button type="button" aria-label={`Edit ${c.character_name}`} disabled={bulkRunning} onClick={() => setEditing(c.id)}>
                      Edit
                    </button>
                    {pc === 'local' && (
                      <ConfirmButton
                        name={c.character_name}
                        label="Remove…"
                        confirmLabel={`Confirm remove ${c.character_name} from series`}
                        onConfirm={() => remove(c)}
                      />
                    )}
                  </span>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      {comic && add}
      {cast.length > 0 && (
        <BulkPronouns
          seriesId={seriesId}
          cast={cast}
          comic={comic}
          selected={selected}
          onSelect={select}
          onUpdated={replace}
          onRunning={(r) => {
            // An open inline edit would hold pronouns the run is replacing.
            if (r) setEditing(null)
            setBulkRunning(r)
          }}
        />
      )}
      {comicId !== undefined && (
        <CastPictureDialog
          seriesId={seriesId}
          person={cast.find((c) => c.id === picking) ?? null}
          dramaId={comicId}
          pageNumber={pageNumber}
          onPage={setPageNumber}
          onSaved={pictured}
          onClose={() => setPicking(null)}
        />
      )}
      {notice && <p role="status">{notice}</p>}
      <ErrorBanner error={removeError} describe={{ pcOnly: true }} onDismiss={() => setRemoveError(null)} />
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
    </Section>
  )
}
