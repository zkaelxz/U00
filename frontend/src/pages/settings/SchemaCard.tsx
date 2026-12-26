/*
 * A Settings card or fold whose fields come from the declared settings
 * (GET /api/settings/schema): one field per row of a `section`, with the
 * label, help, unit, limits and choices the row declares. Values are read from
 * and saved through the overview (GET/POST /api/settings), so declaring a row
 * is all it takes to add a field here.
 *
 * Away from the PC the block shows "PC only", like every preference.
 */
import { Fragment, useState, type ReactNode } from 'react'

import { updatePreferences } from '../../api/settings'
import { Card } from '../../components/Card'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { humanize, humanizeValue } from '../../components/labels'
import { Section } from '../../components/Section'
import { Toggle } from '../../components/Toggle'
import type { SettingsOverview, SettingsPreferences, SettingsSchemaRow } from '../../types/settings'
import { useDeveloperMode } from '../../hooks/developerMode'
import { changedPreferences, OCR_LABELS } from './preferences'
import { groupRows, toDraftValue, toSavedValue } from './schemaValues'

const grid = { display: 'grid', gap: 'var(--space-3)' } as const

type Draft = Record<string, string | boolean>

type SchemaCardProps = {
  schema: SettingsSchemaRow[] | null
  settings: SettingsOverview
  onSettings: (s: SettingsOverview) => void
  section: string
  // Limits the block to these rows, in this order; default: every row of the section, as declared.
  keys?: string[]
  // Thin headings over runs of rows; rows no group names follow, without a heading.
  groups?: { title: string; keys: string[] }[]
  as?: 'card' | 'section'
  title: string
  summary: string
  openSignal?: number
  forceOpen?: boolean
  sideBySide?: boolean // short fields (caps) sit two to a row on wide screens
  // Shown above / below the fields, inside the form.
  before?: ReactNode
  after?: ReactNode
  // A row the environment decides: shown as this text, not editable.
  locked?: Record<string, string>
  helpOverride?: Record<string, string>
  // Row key -> choice value -> why it can't be picked. The saved value stays selectable so the row still shows it.
  choiceReasons?: Record<string, Record<string, string>>
  placeholderOverride?: Record<string, string>
}

function rowsFor(schema: SettingsSchemaRow[] | null, section: string, keys: string[] | undefined, developerMode: boolean) {
  const inSection = (schema ?? []).filter(
    (r) => r.section === section && !r.custom && (developerMode || !r.dev_only),
  )
  if (!keys) return inSection
  return keys.flatMap((k) => inSection.filter((r) => r.key === k))
}

function savedValue(settings: SettingsOverview, key: string): unknown {
  const prefs = settings.preferences as unknown as Record<string, unknown>
  return key in prefs ? prefs[key] : (settings as unknown as Record<string, unknown>)[key]
}

// The server sends the stored value as the label; the page words it.
function choiceLabel(row: SettingsSchemaRow, value: string): string {
  if (row.key === 'ocr_backend') return OCR_LABELS[value] ?? humanizeValue(value)
  if (row.key === 'default_locale') return humanize('locale', value)
  return humanizeValue(value)
}

export function SchemaCard(props: SchemaCardProps) {
  const { schema, settings, onSettings, section, keys, as = 'section', title, summary, openSignal, forceOpen } = props
  const developerMode = useDeveloperMode()
  const rows = rowsFor(schema, section, keys, developerMode)
  const fromSettings = (s: SettingsOverview): Draft =>
    Object.fromEntries(rows.map((r) => [r.key, toDraftValue(r, savedValue(s, r.key))]))

  // Only the fields the person changed: a copy of the others would be saved over newer text from another tab.
  const [draft, setDraft] = useState<Draft | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)

  const base = fromSettings(settings)
  // The schema arrives after the page; edits start from the saved values until the first change.
  const current: Draft = { ...base, ...draft }
  const dirty = rows.some((r) => base[r.key] !== current[r.key])
  // Nothing waits for a Save button: a switch or choice saves as it changes, a text field when Enter is
  // pressed or focus leaves it. Only what the PC confirmed shows as saved.
  const commit = (next: Draft, immediate: string | null) => {
    const patch: Record<string, unknown> = {}
    for (const r of rows) {
      if (props.locked && r.key in props.locked) continue
      // A switch flipped while another field holds a bad value must not be blocked by that value.
      if (next[r.key] === base[r.key] || (immediate && r.key !== immediate)) continue
      const parsed = toSavedValue(r, next[r.key])
      if (!parsed.ok) {
        setProblem(parsed.error)
        return
      }
      patch[r.key] = parsed.value
    }
    const changed = changedPreferences(settings.preferences, patch as Partial<SettingsPreferences>)
    if (Object.keys(changed).length === 0) {
      setDraft(null)
      return
    }
    setBusy(true)
    setError(null)
    updatePreferences(changed).then(
      (s) => {
        setBusy(false)
        // Keep what was typed into other fields while this request was in flight.
        setDraft((cur) => {
          if (!cur) return null
          const left = Object.entries(cur).filter(([k, v]) => v !== next[k])
          return left.length ? Object.fromEntries(left) : null
        })
        setNote('Saved')
        onSettings(s)
      },
      (e: unknown) => {
        setBusy(false)
        // A switch or choice springs back; typed text stays so it can be fixed.
        if (immediate) setDraft((cur) => (cur ? Object.fromEntries(Object.entries(cur).filter(([k]) => k !== immediate)) : null))
        setError(e)
      },
    )
  }
  const set = (key: string, value: string | boolean, now = false) => {
    setDraft((cur) => ({ ...cur, [key]: value }))
    setNote(null)
    setProblem(null)
    if (now) commit({ ...current, [key]: value }, key)
  }
  // Not held back while another save is in flight: a field left meanwhile is saved too, never dropped.
  const leave = () => {
    if (dirty) commit(current, null)
    else setDraft(null)
  }

  return (
    <Block as={as} openSignal={openSignal} forceOpen={forceOpen} title={title} summary={summary}>
      <div style={grid} className={props.sideBySide ? 'schema-side-by-side' : undefined}>
        <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ pcOnly: true }} />
        {props.before}
        {groupRows(rows, props.groups).map((g, n) => (
          <Fragment key={g.title ?? n}>
            {g.title && <h3 className="schema-group-title">{g.title}</h3>}
            {g.rows.map((row) => (
              <SchemaField key={row.key} row={row} props={props} value={current[row.key]} onChange={(v, now) => set(row.key, v, now)} onLeave={leave} />
            ))}
          </Fragment>
        ))}
        {props.after}
        {problem && <p className="error" role="alert">{problem}</p>}
        <p className="muted settings-saved" role="status">{busy ? 'Saving…' : note ? `✓ ${note}` : ''}</p>
      </div>
    </Block>
  )
}

function SchemaField({ row, props, value, onChange, onLeave }: { row: SettingsSchemaRow; props: SchemaCardProps; value: string | boolean; onChange: (v: string | boolean, now?: boolean) => void; onLeave: () => void }) {
  const locked = props.locked?.[row.key]
  const help = props.helpOverride?.[row.key] ?? row.help
  const placeholder = props.placeholderOverride?.[row.key] ?? row.placeholder
  const text = String(value)
  const common = { value: locked ?? text, disabled: locked !== undefined, placeholder: placeholder || undefined }
  let control: ReactNode
  if (row.type === 'bool') {
    control = <Toggle checked={value === true} onChange={(v) => onChange(v, true)} />
    return (
      <div className="setting-list">
        <Field label={row.label} help={help || undefined}>{control}</Field>
      </div>
    )
  }
  if (row.type === 'choice') {
    control = (
      <select value={text} title={help || undefined} onChange={(e) => onChange(e.target.value, true)}>
        {row.default == null && <option value="">None</option>}
        {(row.choices ?? []).map((c) => {
          const why = c.value === text ? undefined : props.choiceReasons?.[row.key]?.[c.value]
          return (
            <option key={c.value} value={c.value} disabled={!!why} title={why}>
              {choiceLabel(row, c.value)}{why ? ' (not installed)' : ''}
            </option>
          )
        })}
      </select>
    )
  } else if (row.type === 'json' || row.multiline) {
    control = (
      <textarea
        rows={row.type === 'json' ? 6 : 2}
        maxLength={row.max_len ?? undefined}
        spellCheck={row.type !== 'json'}
        {...common}
        onChange={(e) => onChange(e.target.value)}
        onBlur={onLeave}
      />
    )
  } else {
    const numeric = row.type === 'int' || row.type === 'float'
    // type="text": a number input would swallow a typo and send nothing, so the
    // message under the field could never say what was wrong.
    control = (
      <input
        type="text"
        inputMode={row.type === 'int' ? 'numeric' : row.type === 'float' ? 'decimal' : undefined}
        spellCheck={numeric || row.type === 'path' ? false : undefined}
        {...common}
        onChange={(e) => onChange(e.target.value)}
        onBlur={onLeave}
        onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur() }}
      />
    )
  }
  return (
    <Field label={row.label} unit={row.unit || undefined} help={help || undefined}>
      {control}
    </Field>
  )
}

// A Card (always open; the summary is its meta line) or a Section fold.
function Block({ as, openSignal, forceOpen, title, summary, children }: { as: 'card' | 'section'; openSignal?: number; forceOpen?: boolean; title: string; summary: string; children: ReactNode }) {
  if (as === 'card')
    return (
      <Card title={title} meta={summary} aria-label={title}>
        {children}
      </Card>
    )
  return (
    <Section title={title} summary={summary} openSignal={openSignal} forceOpen={forceOpen}>
      {children}
    </Section>
  )
}
