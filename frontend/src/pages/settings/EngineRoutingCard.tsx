/*
 * Settings > "Which engine does what". Tasks: each kind of AI work picks its
 * engine (saved at once, rolled back on an error). Engines and keys: ONE list,
 * a row per engine with free or paid, key status, status, Test and the key
 * form. Keys are write-only: the page only learns whether one is set. The
 * routing loads on its own, so a failure leaves the key rows working.
 * Choosing, testing and setting keys are PC only; away from the PC those
 * controls are disabled or hidden with one muted line.
 */
import { useEffect, useState } from 'react'

import { getEngineRouting, setCapabilityEngine, testEngine } from '../../api/engineRouting'
import { HelpTip } from '../../components/HelpTip'
import { useDeveloperMode } from '../../hooks/developerMode'
import { Badge } from '../../components/Badge'
import { ButtonLink } from '../../components/Button'
import { Card } from '../../components/Card'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { SettingsKeyForm } from '../SettingsKeyForm'
import { Toggle } from '../../components/Toggle'
import { humanize } from '../../components/labels'
import { summarizeEngineFailure } from '../../components/errorMessages'
import { buttonClass } from '../../components/uiClasses'
import { usePcOnly } from '../../hooks/usePcOnly'
import { useReadiness } from '../../hooks/useReadiness'
import { routeHref } from '../../router'
import { NeedsInstall } from '../readiness/NeedsInstall'
import type { CapabilityRoute, EngineRouting } from '../../types/engineRouting'
import type { EngineKeyResult, SettingsOverview } from '../../types/settings'
import { COMPATIBLE_CARD, COMPATIBLE_ENGINE } from './openaiCompatible'
import { SAVED_ON_PC_NOTE } from './preferences'
import {
  choiceFromSelect,
  engineOrder,
  engineRows,
  keysSetCount,
  replaceCapability,
  replaceEngine,
  selectValue,
  statusBadge,
  taskNeedsOnce,
  tagsText,
  testBlockedReason,
  testedText,
  unsetOptionLabel,
  withChoice,
  workingCount,
  type KeyState,
} from './engineRouting'

const rankOf = (order: string[], engine: string) => (order.includes(engine) ? order.indexOf(engine) : order.length)

const TITLE = 'Which engine does what'
const KEY_BADGE: Record<KeyState, string> = { set: 'Set', missing: 'Missing', none: 'Not needed', server: 'Set up', no_server: 'Not set up' }

interface Props {
  // Bumped by the page after any key, endpoint or preference save: reload.
  refreshToken: number
  // The "Gemini free tier" setting lives with the engines it changes.
  settings: SettingsOverview
  onKey: (r: EngineKeyResult) => void
  geminiFreeTier: boolean
  onGeminiFreeTier: (next: boolean) => void
}

export function EngineRoutingCard({ refreshToken, settings, onKey, geminiFreeTier, onGeminiFreeTier }: Props) {
  const remote = usePcOnly() === 'remote'
  const { readiness } = useReadiness()
  const [routing, setRouting] = useState<EngineRouting | null>(null)
  const [loadError, setLoadError] = useState<unknown>(null)
  const [error, setError] = useState<unknown>(null)
  const [openKey, setOpenKey] = useState<string | null>(null)
  const [testing, setTesting] = useState<ReadonlySet<string>>(new Set())

  useEffect(() => {
    let live = true
    getEngineRouting().then(
      (r) => {
        if (!live) return
        setRouting(r)
        setLoadError(null)
      },
      (e: unknown) => live && setLoadError(e),
    )
    return () => {
      live = false
    }
  }, [refreshToken])

  // Optimistic: the choice shows at once and rolls back if the save fails. Both the update and the rollback
  // replace just this capability by id, never a snapshot of the whole routing, because other rows may have been
  // saved or refreshed while this request was in flight.
  async function choose(cap: CapabilityRoute, engine: string | null) {
    setError(null)
    setRouting((cur) => (cur ? replaceCapability(cur, withChoice(cap, engine)) : cur)) // optimistic
    try {
      const saved = await setCapabilityEngine(cap.id, engine)
      setRouting((cur) => (cur ? replaceCapability(cur, saved) : cur))
    } catch (e) {
      setRouting((cur) => (cur ? replaceCapability(cur, cap) : cur)) // roll back
      setError(e)
    }
  }

  async function runTest(engine: string) {
    setError(null)
    setTesting((cur) => new Set(cur).add(engine))
    try {
      const status = await testEngine(engine)
      setRouting((cur) => (cur ? replaceEngine(cur, status) : cur))
    } catch (e) {
      setError(e)
    } finally {
      setTesting((cur) => {
        const next = new Set(cur)
        next.delete(engine)
        return next
      })
    }
  }

  const developerMode = useDeveloperMode()
  // The offline test engine is a developer tool: out of the list unless Developer Mode is on.
  const allRows = engineRows(routing, settings.engine_keys, settings.openai_compatible_free).filter((r) => developerMode || r.engine !== 'fake')
  // Fixed when the engines first load, so a row doesn't jump away while its key is being set or tested.
  const [order, setOrder] = useState<string[] | null>(null)
  if (routing && !order) setOrder(engineOrder(allRows))
  const rows = order ? [...allRows].sort((a, b) => rankOf(order, a.engine) - rankOf(order, b.engine)) : allRows
  const keys = keysSetCount(rows)
  const needs = routing ? taskNeedsOnce(routing.capabilities, rows, readiness) : new Map()
  // With no key saved yet the list of engines is the first thing to do, so it leads the tasks. Decided once
  // per visit: saving that first key must not swap the blocks under the open form.
  const [keysFirst] = useState(() => keys.set === 0)
  // The key row is opened and focused after the render that shows it; the form's own autofocus does not fire for a row that is already open.
  const [focusKey, setFocusKey] = useState<{ engine: string; n: number } | null>(null)
  useEffect(() => {
    if (!focusKey) return
    const row = document.querySelector<HTMLElement>(`[data-testid="engine-${focusKey.engine}"]`)
    row?.scrollIntoView({ block: 'center' })
    ;(row?.querySelector<HTMLElement>('input') ?? row?.querySelector<HTMLElement>('button[aria-expanded]'))?.focus({ preventScroll: true })
  }, [focusKey])
  const showKey = (engine: string) => {
    setOpenKey(engine)
    setFocusKey((cur) => ({ engine, n: (cur?.n ?? 0) + 1 }))
  }
  const meta = [`${keys.set} of ${keys.total} keys set`, routing ? `${workingCount(routing)} working` : ''].filter(Boolean).join(' · ')

  const tasks = routing && (
    <>
          <h2 className="routing-heading subhead">Tasks</h2>
          <ul className="status-list routing-tasks" aria-label="Tasks">
            {routing.capabilities.map((cap) => {
              const need = needs.get(cap.id) ?? null
              return (
              <li key={cap.id} data-testid={`task-${cap.id}`}>
                <Field label={cap.label} help={cap.help}>
                  <select
                    value={selectValue(cap)}
                    disabled={remote}
                    onChange={(e) => void choose(cap, choiceFromSelect(e.target.value))}
                  >
                    <option value="">{unsetOptionLabel(cap, (e) => humanize('engine', e))}</option>
                    {/* Without its own option a removed engine would show as the default one. */}
                    {!cap.is_default && !cap.engine_supported && (
                      <option value={cap.engine} disabled>{humanize('engine', cap.engine)}</option>
                    )}
                    {cap.choices.map((name) => (
                      <option key={name} value={name}>
                        {humanize('engine', name)}
                      </option>
                    ))}
                  </select>
                </Field>
                {!cap.engine_supported && !(cap.is_default && cap.unset_label) && (
                  <div className="routing-task-meta">
                    <span className="warn">
                      {humanize('engine', cap.engine)} can't do this task. Pick another engine.
                    </span>
                  </div>
                )}
                {need && <NeedsInstall need={need} onSetKey={remote ? undefined : showKey} />}
              </li>
              )
            })}
          </ul>
    </>
  )
  const engines = (
    <>
      <h2 className="routing-heading subhead">Keys</h2>
      <p className="settings-note">
        {SAVED_ON_PC_NOTE} Test makes one short real call and may cost a fraction of a cent on a paid engine.
      </p>
      <ul className="status-list engine-list" aria-label="Engines">
        {rows.map((row) => {
          const { engine, label, status: e, keyState } = row
          const expanded = openKey === engine
          const busy = testing.has(engine)
          const blocked = e ? testBlockedReason(e) : null
          const tested = e?.last_test ? testedText(e.last_test.tested_at) : ''
          const badge = e && e.status !== 'not_configured' ? statusBadge(e.status) : null
          const details = [
            row.cost,
            keyState === 'set' ? 'Key saved on the Baihe PC' : keyState === 'none' ? 'No key needed' : '',
            e ? tagsText(e.tags.filter((t) => t !== 'local')) : '',
            blocked || tested,
          ]
            .filter(Boolean)
            .join(' · ')
          return (
            <li key={engine} data-testid={`engine-${engine}`}>
              <div className="status-row engine-row">
                <span className="status-row-name">
                  {label}{details && <> <HelpTip label={label} id={`engine-note-${engine}`}>{details}</HelpTip></>}
                </span>
                <span data-testid={`key-${engine}`}>
                  <Badge tone={keyState === 'set' || keyState === 'server' ? 'ok' : 'neutral'}>{KEY_BADGE[keyState]}</Badge>
                </span>
                {badge && <Badge tone={badge.tone}>{badge.label}</Badge>}
                {e && (keyState !== 'missing' && keyState !== 'no_server' ? (
                  <button
                    type="button"
                    className={buttonClass('secondary', 'sm')}
                    aria-label={busy ? `Testing ${label}` : `Test ${label}`}
                    disabled={remote || busy || blocked !== null}
                    aria-describedby={blocked ? `engine-note-${engine}` : undefined}
                    onClick={() => void runTest(engine)}
                  >
                    {busy ? 'Testing…' : 'Test'}
                  </button>
                ) : (
                  // Keeps the place of Test so Set key lines up from row to row.
                  <button type="button" className={buttonClass('secondary', 'sm')} style={{ visibility: 'hidden' }} tabIndex={-1} aria-hidden="true" disabled>Test</button>
                ))}
                {engine === COMPATIBLE_ENGINE && !remote && (
                  <ButtonLink size="sm" href={routeHref({ name: 'settings', card: COMPATIBLE_CARD })}
                    aria-label={`${keyState === 'server' ? 'Change' : 'Set up'} the ${label} server`}>
                    {keyState === 'server' ? 'Change' : 'Set up'}
                  </ButtonLink>
                )}
                {row.writable && !remote && (
                  <button
                    type="button"
                    className={buttonClass(expanded ? 'ghost' : 'secondary', 'sm')}
                    aria-expanded={expanded}
                    aria-label={expanded ? `Close ${label} key` : keyState === 'set' ? `Replace ${label} key` : `Set key for ${label}`}
                    onClick={() => setOpenKey(expanded ? null : engine)}
                  >
                    {expanded ? 'Close' : keyState === 'set' ? 'Replace' : 'Set key'}
                  </button>
                )}
              </div>
              {engine === 'gemini' && keyState === 'set' && (
                <div className="setting-list">
                  <Field label="My Gemini key is free-tier" help="Turn on only for a free-tier Gemini key. Baihe then slows Gemini requests to stay inside its rate limits, counts Gemini as $0, leaves it out of the monthly cap, and turns off Bulk and online research on Gemini. With a paid key leave this off: Google would bill you while Baihe shows $0.">
                    <Toggle checked={geminiFreeTier} onChange={onGeminiFreeTier} />
                  </Field>
                </div>
              )}
              {e && e.status === 'failed' && e.last_test?.error && (
                <div className="routing-error-block">
                  <p className="error routing-error">{summarizeEngineFailure(engine, e.last_test.error, label).summary}</p>
                  {engine !== COMPATIBLE_ENGINE && (
                    <details className="routing-error-details">
                      <summary>Details</summary>
                      <p className="settings-note">{e.last_test.error}</p>
                    </details>
                  )}
                </div>
              )}
              {expanded && <SettingsKeyForm engine={engine} label={label} configured={keyState === 'set'} onResult={onKey}
                onTest={() => void runTest(engine)} testing={busy} />}
            </li>
          )
        })}
      </ul>
    </>
  )
  return (
    <Card
      title={TITLE}
      meta={meta}
      aria-label={TITLE}
      className="routing-card"
    >
      <ErrorBanner error={loadError} />
      {!routing && !loadError && <p className="muted">Loading…</p>}
      <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ pcOnly: true }} />
      {remote && <p className="settings-note">Choosing engines, testing and setting keys is PC only.</p>}
      {keysFirst ? engines : tasks}
      {keysFirst ? tasks : engines}
    </Card>
  )
}
