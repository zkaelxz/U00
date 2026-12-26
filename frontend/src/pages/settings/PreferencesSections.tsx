/*
 * Settings > the persisted PC-side preferences. The theme is the header
 * button, not a setting here. They live on the Baihe PC (db app_settings,
 * endpoint URLs in .env) and are used by the server's translate, transcribe,
 * OCR and download jobs, so changing them is PC only; away
 * from the PC each block shows "PC only".
 *
 * Defaults and Spending are used on most visits, so they are Cards. OCR,
 * offline, downloads, program locations and server addresses are rare, so
 * they are Sections inside one "Offline, paths and limits" Card. Their fields
 * are generated from the declared settings (SchemaCard); the server addresses
 * are .env values and stay hand-written.
 */
import { useState } from 'react'

import { listAdminUsers } from '../../api/adminUsers'
import { installDependency } from '../../api/diagnostics'
import { clearEndpointUrl, getSettings, resetMonthCounter, setEndpointUrl, undoMonthCounterReset } from '../../api/settings'
import { Card } from '../../components/Card'
import { ConfirmButton } from '../../components/ConfirmButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { RowMenu } from '../../components/RowMenu'
import { humanize, humanizeValue } from '../../components/labels'
import { spendLevel } from '../../components/spendBannerLevel'
import { buttonClass } from '../../components/uiClasses'
import { useCancellableEffect } from '../../hooks/useCancellableEffect'
import { plusUnpriced } from '../../helpText'
import { usePcOnly } from '../../hooks/usePcOnly'
import type { AdminUserList } from '../../types/adminUsers'
import type { EndpointName, SettingsOverview, SettingsSchemaRow } from '../../types/settings'
import {
  capSummary,
  checkEndpointUrl,
  cookiesSummary,
  ENDPOINTS,
  OCR_LABELS,
  ocrChoiceReasons,
  ocrInstallPackages,
  SAVED_ON_PC_NOTE,
} from './preferences'
import { routeHref } from '../../router'
import { runInstallJob } from '../diagnostics/installJob'
import { useInstallPlan } from '../diagnostics/useInstallPlan'
import { formatSizeMb } from '../../labels'
import { SchemaCard } from './SchemaCard'
import { useCardAttention } from './settingsAttention'
import { SourceMatchModel } from './SourceMatchModel'
import { byPersonText, nextResetLabel, personLimits, spendBar } from './spendingModel'

const grid = { display: 'grid', gap: 'var(--space-3)' } as const

// A function form lets a save that finishes late build on the latest settings, not the ones its render saw.
type OnSettings = (s: SettingsOverview | ((cur: SettingsOverview) => SettingsOverview)) => void

type Props = {
  settings: SettingsOverview
  onSettings: OnSettings
  schema: SettingsSchemaRow[] | null
}
// `forceOpen` holds all the Sections open while a search hits the card; bumping `uploadsSignal` opens only Uploads
// (the Source stage's link). Section reacts to any change of its number.
type AdvancedProps = Props & { forceOpen?: boolean; uploadsSignal?: number }

const TRANSLATION_STYLE_GROUPS = [
  { title: 'Style', keys: ['default_locale', 'default_style_note'] },
  { title: 'Comics', keys: ['scanlate_chapter_brief', 'scanlate_page_image', 'scanlate_cast_pictures', 'scanlate_sfx_gloss', 'scanlate_match_text_color', 'scanlate_rect_layout', 'scanlate_hisam_erase', 'scanlate_ja_reader', 'scanlate_detector'] },
  { title: 'Checks', keys: ['translate_alignment_check', 'translate_reply_guard'] },
  { title: 'Speed', keys: ['scene_aware_batches', 'episode_brief', 'stream_plain_prompt', 'novel_parallel_chapters'] },
  { title: 'Model reasoning', keys: ['ollama_cloud_default', 'claude_reasoning', 'openai_reasoning'] },
]

export function DefaultsCard({ schema, settings, onSettings }: Props) {
  const p = settings.preferences
  return (
    <>
      <SchemaCard
        schema={schema}
        settings={settings}
        onSettings={onSettings}
        section="Translation style"
        groups={TRANSLATION_STYLE_GROUPS}
        as="card"
        title="Translation style"
        summary={`${humanize('locale', p.default_locale)}${p.default_style_note ? ' · style note' : ''}`}
      />
      <SchemaCard
        schema={schema}
        settings={settings}
        onSettings={onSettings}
        section="Comic glossary"
        as="card"
        title="Comic glossary"
        summary={p.comic_glossary_custom ? 'Built in, with your lines' : 'Built in'}
      />
      <SourceMatchModel />
    </>
  )
}

export function SpendingCard(props: Props) {
  const { schema, settings, onSettings } = props
  const remote = usePcOnly() === 'remote'
  useCardAttention('spending', spendLevel(settings.month_spend_counted_usd, settings.preferences.spend_warning_usd) ? 1 : 0)
  return (
    <SchemaCard
      schema={schema}
      settings={settings}
      onSettings={onSettings}
      section="Spending"
      as="card"
      title="Spending"
      sideBySide
      summary={capSummary(settings.preferences.monthly_cap_usd, settings.monthly_cap_env_usd)}
      placeholderOverride={{ monthly_cap_usd: settings.monthly_cap_env_usd ? String(settings.monthly_cap_env_usd) : 'None' }}
      before={<MonthCounter {...props} remote={remote} />}
      after={(
        <>
          {/* With no cap the month line already says "no cap". */}
          {settings.effective_monthly_cap_usd > 0 ? (
            <p className="muted" data-testid="cap-effective">Cap in effect: ${settings.effective_monthly_cap_usd.toFixed(2)} a month.</p>
          ) : null}
          <PeopleSpend />
        </>
      )}
    />
  )
}

// Outside the preferences form: the reset is its own PC-only action, not a saved field.
function MonthCounter({ settings, onSettings, remote }: Props & { remote: boolean }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const cap = settings.effective_monthly_cap_usd
  const run = (work: typeof resetMonthCounter) => {
    setBusy(true)
    setError(null)
    work().then(
      (r) => {
        onSettings((cur) => ({ ...cur, ...r.after }))
        setBusy(false)
      },
      (e: unknown) => {
        setError(e)
        setBusy(false)
      },
    )
  }
  // Fixed at first render: the clock is impure, and the reset date needs no live tick.
  const [now] = useState(() => new Date())
  const resetAt = settings.month_spend_reset_at
  const imported = settings.month_spend_imported_usd ?? 0
  return (
    <div data-testid="month-counter">
      <p data-testid="month-spend">
        This month: ${settings.month_spend_usd.toFixed(2)}
        {imported > 0 ? ` (includes $${imported.toFixed(2)} imported)` : ''}
        {plusUnpriced(settings.month_unpriced_calls)}
        {resetAt ? `, counted toward the cap since reset: $${settings.month_spend_counted_usd.toFixed(2)}` : ''}
        {cap > 0 ? ` · cap $${cap.toFixed(2)}` : ' · no cap'}
        {` · resets ${nextResetLabel(now)}`}
      </p>
      <SpendMeter counted={settings.month_spend_counted_usd} cap={cap} warn={settings.preferences.spend_warning_usd} />
      {resetAt ? (
        <p className="muted" data-testid="month-reset-at">
          Counter reset on {new Date(resetAt + 'Z').toLocaleString()}.
        </p>
      ) : null}
      {error ? <ErrorBanner error={error} /> : null}
      {remote ? null : (
        <RowMenu label="Month counter actions">
          <ConfirmButton
            name="this month's counter"
            label="Reset this month's counter…"
            verb="reset"
            tone="secondary"
            busy={busy}
            onConfirm={() => run(resetMonthCounter)}
          />
          {resetAt ? (
            <button type="button" className={buttonClass('secondary')} disabled={busy} onClick={() => run(undoMonthCounterReset)}>
              Undo reset
            </button>
          ) : null}
          <p className="muted">Keeps your history, starts counting from now.</p>
        </RowMenu>
      )}
    </div>
  )
}

function SpendMeter({ counted, cap, warn }: { counted: number; cap: number; warn: number }) {
  const bar = spendBar(counted, cap, warn)
  if (!bar) return null
  return (
    <div className={`spend-meter spend-meter-${bar.tone}`} role="img" aria-label={bar.label} data-testid="spend-meter">
      <span className="spend-meter-track"><span style={{ width: `${bar.usedPct}%` }} /></span>
      {bar.warnPct !== null && <WarnMark pct={bar.warnPct} />}
      <span className="spend-meter-mark spend-meter-end" aria-hidden="true" data-testid="spend-meter-cap">cap ▴</span>
    </div>
  )
}

// The ▴ points at the warning amount (0.4em: half the ▴). The word sits on the side with more room, so it stays
// on the card; past the middle it also keeps 3.5em from the right end, clear of "cap ▴" on a phone-width card.
function WarnMark({ pct }: { pct: number }) {
  const right = pct > 50
  const style = right
    ? { right: `max(calc(${100 - pct}% - 0.4em), 3.5em)` }
    : { left: `max(0px, calc(${pct}% - 0.4em))` }
  return (
    <span className="spend-meter-mark" style={style} aria-hidden="true" data-testid="spend-meter-warn">
      {right ? 'warning ▴' : '▴ warning'}
    </span>
  )
}

// Each person's spend and own limit, from People and access. That list needs admin.users.read, so a
// refusal leaves these lines out rather than showing an error on the household's spending card.
function PeopleSpend() {
  const [list, setList] = useState<AdminUserList | null>(null)
  useCancellableEffect((cancelled) => {
    listAdminUsers().then((r) => { if (!cancelled()) setList(r) }, () => undefined)
  }, [])
  if (!list) return null
  const spend = byPersonText(list.users, list.at_pc_month_paid_spend_usd ?? 0)
  const limits = personLimits(list.users)
  return (
    <div className="spend-people" data-testid="spend-people">
      {spend && <p><span className="muted">By person:</span> {spend}</p>}
      {limits.map((l) => (
        <p key={l.id} className="spend-limit">
          <span>{l.label}</span> <span>{l.usd}</span> <a href={routeHref({ name: 'admin', card: 'people', user: l.id })}>Change</a>
        </p>
      ))}
    </div>
  )
}

// How the "Offline, paths and limits" card's rows fold. A row of the section that no fold names lands in
// "Other", so a newly declared setting shows up without touching this list.
const ADVANCED_FOLDS: { title: string; keys: string[] }[] = [
  { title: 'OCR', keys: ['ocr_backend'] },
  { title: 'Offline models', keys: ['whisper_model_path', 'ollama_num_ctx_override'] },
  { title: 'Downloads', keys: ['cookies_browser'] },
  { title: 'Program locations', keys: ['cookies_file', 'tesseract_cmd', 'lncrawl_cmd'] },
  { title: 'Uploads', keys: ['max_upload_mb', 'member_upload_mb'] },
]

// These live in the Jobs and GPU card, so the generic "Other" fold must not pick them up here.
const KEEP_FREE_KEYS = ['keep_free_vram_gb', 'keep_free_ram_gb', 'gpu_guard', 'gpu_guard_temp_c', 'gpu_guard_stop_minutes']

export function KeepFreeMemory({ schema, settings, onSettings }: Props) {
  const p = settings.preferences
  return (
    <SchemaCard
      schema={schema}
      settings={settings}
      onSettings={onSettings}
      section="Advanced"
      keys={KEEP_FREE_KEYS}
      title="Keep free memory"
      summary={[p.keep_free_vram_gb || p.keep_free_ram_gb ? 'Memory kept free' : 'No memory reserve', p.gpu_guard ? 'pauses when the GPU is short or hot' : 'never pauses'].join(' · ')}
    />
  )
}

const ADVANCED_TITLE = 'Offline, paths and limits'

export function AdvancedCard(props: AdvancedProps) {
  const { schema, settings, onSettings, forceOpen = false, uploadsSignal = 0 } = props
  const p = settings.preferences
  const pc = usePcOnly()
  const named = new Set([...ADVANCED_FOLDS.flatMap((f) => f.keys), ...KEEP_FREE_KEYS])
  const other = (schema ?? []).filter((r) => r.section === 'Advanced' && !r.custom && !r.dev_only && !named.has(r.key)).map((r) => r.key)
  const common = { schema, settings, onSettings, section: 'Advanced' }
  const locations = [p.cookies_file_configured, p.tesseract_cmd_configured, p.lncrawl_cmd_configured].filter(Boolean).length
  const otherSummary = other.length === 1 && other[0] === 'narration_pace' ? `Pace ${p.narration_pace}x` : `${other.length} settings`
  const summaries: Record<string, string> = {
    OCR: OCR_LABELS[p.ocr_backend] ?? humanizeValue(p.ocr_backend),
    'Offline models': [
      p.whisper_model_path_configured ? 'Whisper folder set' : 'Whisper downloads',
      p.ollama_num_ctx_override ? `num_ctx ${p.ollama_num_ctx_override}` : 'num_ctx auto',
    ].join(' · '),
    Downloads: `Cookies: ${cookiesSummary(p.cookies_browser && humanizeValue(p.cookies_browser), p.cookies_file_configured ? 'file' : '')}`,
    'Program locations': `${locations} of 3 set`,
    Uploads: `Limit ${formatSizeMb(settings.effective_upload_max_mb)}${settings.upload_max_mb_from_env ? ' · set by the environment' : ''}`,
  }
  return (
    <Card aria-label={ADVANCED_TITLE}>
      <h2 className="settings-subhead subhead settings-group-head">{ADVANCED_TITLE}</h2>
      {ADVANCED_FOLDS.map((fold) => (
        <SchemaCard
          key={fold.title}
          {...common}
          keys={fold.keys}
          title={fold.title}
          summary={summaries[fold.title]}
          openSignal={fold.title === 'Uploads' ? uploadsSignal : undefined}
          forceOpen={forceOpen}
          {...(fold.title === 'Downloads' ? { before: DOWNLOADS_NOTE } : {})}
          {...(fold.title === 'OCR' ? ocrAvailability(settings, onSettings) : {})}
          {...(fold.title === 'Uploads' ? uploadsEnv(settings) : {})}
          {...(fold.title === 'Uploads' && pc === 'local' ? { after: <UploadsFromAway on={settings.remote_uploads} /> } : {})}
        />
      ))}
      {other.length > 0 && (
        <SchemaCard {...common} keys={other} title="Narration" summary={otherSummary} forceOpen={forceOpen} />
      )}
    </Card>
  )
}

// The switch lives in People and access; this keeps the limit's neighbours in one place without a second switch.
function UploadsFromAway({ on }: { on: boolean }) {
  return (
    <p className="muted" data-testid="uploads-from-away">
      Uploads from away: {on ? 'On' : 'Off'} · <a href={routeHref({ name: 'admin', card: 'remote' })}>change in People and access</a>
    </p>
  )
}

// Backends that can't run here are disabled in the picker; the reason and an Install action sit above it.
function ocrAvailability(settings: SettingsOverview, onSettings: (s: SettingsOverview) => void) {
  const status = settings.choices.ocr_backend_status
  const reasons = ocrChoiceReasons(status)
  if (!Object.keys(reasons).length) return {}
  return {
    choiceReasons: { ocr_backend: reasons },
    before: <OcrAvailabilityNote reasons={reasons} packages={ocrInstallPackages(status)} onSettings={onSettings} />,
  }
}

function OcrAvailabilityNote({ reasons, packages, onSettings }: { reasons: Record<string, string>; packages: string[]; onSettings: (s: SettingsOverview) => void }) {
  const [busy, setBusy] = useState('')
  const [error, setError] = useState<unknown>(null)
  const [note, setNote] = useState<string | null>(null)
  // The install goes through the preview first: a risky or replacing plan needs its panel, not a raw 409.
  const { planned, withPlan, view: planView } = useInstallPlan({
    onChecking: (label) => {
      setError(null)
      setBusy(label)
    },
    onChecked: () => setBusy(''),
    onQueued: (label) => {
      setBusy('')
      setNote(`${label} is queued. It installs when you restart Baihe.`)
    },
    onQueueFailed: (_label, e) => {
      setBusy('')
      setError(e)
    },
  })
  const install = (name: string) =>
    withPlan(name, [name], async (acceptedRisks) => {
      setBusy(name)
      setError(null)
      try {
        const r = await runInstallJob(() => installDependency(name, undefined, acceptedRisks), undefined, name)
        if (!r.ok) setError(new Error(r.hint || `Couldn't install ${name}.`))
        else onSettings(await getSettings())
      } catch (e) {
        setError(e)
      } finally {
        setBusy('')
      }
    })
  return (
    <div className="settings-note">
      <ul>
        {Object.entries(reasons).map(([backend, why]) => (
          <li key={backend}>{OCR_LABELS[backend] ?? humanizeValue(backend)}: {why}</li>
        ))}
      </ul>
      {packages.map((name) => (
        <button key={name} type="button" className={buttonClass('secondary', 'sm')} disabled={!!busy || !!planned} aria-busy={busy === name || undefined} onClick={() => void install(name)}>
          {busy === name ? `Installing ${name}…` : `Install ${name}`}
        </button>
      ))}
      {note && <p role="status">{note}</p>}
      <ErrorBanner error={error} />
      {planView}
    </div>
  )
}

const DOWNLOADS_NOTE = (
  <p className="settings-note">
    Some sites block downloads unless you are signed in. yt-dlp can use your browser login
    for video URL downloads and Live capture started on this PC. Other devices never get
    these cookies.
  </p>
)

// BAIHE_MAX_UPLOAD_MB wins over the saved limit, so the field shows it and cannot be edited.
function uploadsEnv(settings: SettingsOverview) {
  if (!settings.upload_max_mb_from_env) return {}
  const mb = settings.effective_upload_max_mb
  return {
    before: <p className="settings-note">Set by the environment, so it can't be changed here.</p>,
    locked: { max_upload_mb: String(mb) },
    helpOverride: {
      max_upload_mb: `Set by BAIHE_MAX_UPLOAD_MB (${mb.toLocaleString('en-US')} MB), so it can't be changed here. Remove the variable to use a saved limit.`,
    },
  }
}

const ENDPOINTS_TITLE = 'Server addresses'

/** Beside the engine keys: an engine's address is set with its key, not among the rarely used paths. */
export function EndpointsCard({ settings, onSettings }: { settings: SettingsOverview; onSettings: OnSettings }) {
  const set = ENDPOINTS.filter((e) => settings.endpoints[e.name]).length
  return (
    <Card title={ENDPOINTS_TITLE} meta={`${set} of ${ENDPOINTS.length} set`} aria-label={ENDPOINTS_TITLE}>
      <div style={grid}>
        <p className="settings-note">
          Addresses of local servers Baihe talks to. {SAVED_ON_PC_NOTE}
        </p>
        {ENDPOINTS.map((e) => (
          <EndpointForm
            key={e.name}
            name={e.name}
            label={e.label}
            help={e.help}
            placeholder={e.placeholder}
            current={settings.endpoints[e.name]}
            configured={Boolean(settings.engine_keys[e.name])}
            onResult={(name, url, configured) =>
              onSettings((cur) => ({
                ...cur,
                endpoints: { ...cur.endpoints, [name]: url },
                engine_keys: { ...cur.engine_keys, [name]: configured },
              }))
            }
          />
        ))}
      </div>
    </Card>
  )
}

type EndpointFormProps = {
  name: EndpointName
  label: string
  help: string
  placeholder: string
  current: string | null
  configured: boolean
  onResult: (name: EndpointName, url: string | null, configured: boolean) => void
}

function EndpointForm({ name, label, help, placeholder, current, configured, onResult }: EndpointFormProps) {
  const [draft, setDraft] = useState(current ?? '')
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const [fieldError, setFieldError] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)

  const run = (call: () => Promise<{ url: string | null; configured: boolean }>, done: string) => {
    setBusy(true)
    setError(null)
    setNote(null)
    call().then(
      (r) => {
        setBusy(false)
        setDraft(r.url ?? '')
        setNote(done)
        onResult(name, r.url, r.configured)
      },
      (e: unknown) => {
        setBusy(false)
        setError(e)
      },
    )
  }
  // Saves on Enter only: an address decides where Baihe talks, so a half-typed one must not be kept by clicking away; an unchanged or empty box sends nothing.
  const save = () => {
    if (busy || !draft.trim() || draft.trim() === current) return
    const problem = checkEndpointUrl(draft)
    setFieldError(problem)
    if (!problem) run(() => setEndpointUrl(name, draft.trim()), '✓ Saved')
  }
  const clearNote = configured && !current ? 'Set in .env in a form not shown here.' : null

  return (
    <div style={{ display: 'grid', gap: 'var(--space-2)' }} data-testid={`endpoint-${name}`}>
      <Field label={label} help={`${help} Press Enter to save.`} error={fieldError}>
        <input
          type="url"
          inputMode="url"
          spellCheck={false}
          value={draft}
          placeholder={placeholder}
          onChange={(e) => {
            setDraft(e.target.value)
            setFieldError(null)
            setNote(null)
          }}
          onKeyDown={(e) => { if (e.key === 'Enter') save() }}
        />
      </Field>
      <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ pcOnly: true }} />
      <div className="settings-actions">
        <ConfirmButton name={label} label="Clear…" verb="clear" confirmLabel="Confirm clear" size="sm"
          disabled={busy || !configured} onConfirm={() => run(() => clearEndpointUrl(name), '✓ Cleared')} />
        <span className="muted" role="status">{note ?? clearNote ?? ''}</span>
      </div>
    </div>
  )
}
