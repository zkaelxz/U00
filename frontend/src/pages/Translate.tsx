import { useCallback, useEffect, useId, useState } from 'react'

import { engineGate } from './workspace/stages/engineReady'
import { packagesHref } from './readiness/packagesHref'
import { ApiError } from '../api/client'
import { modelOptionLabel } from '../api/translate'
import {
  NON_ENGLISH_LANGUAGES,
  engineShortName,
  engineSummary,
  languagePair,
  MAX_TRANSLATE_TEXT_CHARS,
  translateApi,
  validateTranslateInput,
} from '../api/translate'
import { PageShell } from '../components/PageShell'
import { Card } from '../components/Card'
import { ChosenForYouNote } from '../components/ChosenForYou'
import { ConfirmButton } from '../components/ConfirmButton'
import { ErrorBanner } from '../components/ErrorBanner'
import { RetryBanner } from '../components/RetryBanner'
import { copyText } from '../components/clipboard'
import { humanize } from '../components/labels'
import { buttonClass } from '../components/uiClasses'
import { useChosenForYou } from '../hooks/useChosenForYou'
import { useHolds } from '../hooks/useHolds'
import { usePcOnly } from '../hooks/usePcOnly'
import { usePersistedState } from '../hooks/usePersistedState'
import { useStoredState } from '../hooks/useStoredRun'
import { routeHref } from '../router'
import { DownloadResultButton, FileOrScreenshotMenu, FileStatus } from './TranslateFileControls'
import { appendRead } from './readImage'
import { TranslateReadImage } from './TranslateReadImage'
import {
  HISTORY_LIMIT,
  HISTORY_PREVIEW,
  engineOptionLabel,
  historyCount,
  historyLabel,
  historyTime,
  severalAccounts,
  isDirection,
  orderEngines,
  shownEngine,
  pickLanguage,
  pickModel,
  swapDirection,
  visibleHistory,
} from './translatePage'
import './translate.css'
import type { TranslateEngine, TranslateEstimate, TranslateHistoryEntry } from '../types/translate'

const TEXT_KEEP_CHARS = 60_000
const isText = (v: unknown): v is string => typeof v === 'string'

function EstimateNote({ estimate }: { estimate: TranslateEstimate }) {
  const { estimated_usd: usd, cap_left_usd: left, fits_cap: fits } = estimate
  if (!usd && !estimate.price_unknown) return null
  return (
    <p data-testid="translate-estimate" className={fits ? 'muted' : 'translate-warning'} role="status">
      {usd
        ? `About $${usd.toFixed(2)}${left !== null ? `; cap left $${left.toFixed(2)}${fits ? '' : ': it will stop before the end'}` : ''}.`
        : fits ? 'Price not known: the provider sets it.' : 'The monthly cap is used up, so this will not run.'}
    </p>
  )
}

export default function TranslatePage() {
  const [engines, setEngines] = useState<TranslateEngine[]>([])
  const [enginesLoaded, setEnginesLoaded] = useState(false)
  const [defaultEngine, setDefaultEngine] = useState<string | null>(null)
  const [history, setHistory] = useState<TranslateHistoryEntry[]>([])
  // Remembered per viewer (react-ui-guidelines rule 12); validated on read.
  const [enginePref, setEnginePref] = usePersistedState('translate.engine', '')
  const [modelPref, setModelPref] = usePersistedState('translate.model', '')
  const [directionPref, setDirectionPref] = usePersistedState('translate.direction', 'to_english')
  const [otherPref, setOtherPref] = usePersistedState('translate.language', 'zh')
  // The text typed or loaded is kept in this browser (cleared at sign-out): a long paste is easy to lose.
  // Finished translations are already in the history list.
  const [text, setText] = useStoredState('translate.text', '', isText, { maxChars: TEXT_KEEP_CHARS })
  const [result, setResult] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [loading, setLoading] = useState(false)
  const [sourceName, setSourceName] = useState<string | null>(null)
  const [fileMessage, setFileMessage] = useState<string | null>(null)
  const [resultTarget, setResultTarget] = useState('en')
  const [stopNotice, setStopNotice] = useState<string | null>(null)
  const [estimate, setEstimate] = useState<TranslateEstimate | null>(null)
  const [copied, setCopied] = useState<'ok' | 'failed' | null>(null)
  const [showAll, setShowAll] = useState(false)
  const [readOpen, setReadOpen] = useState(false)
  const [clearing, setClearing] = useState(false)
  const [clearError, setClearError] = useState<unknown>(null)
  const pc = usePcOnly()
  const fileId = useId()
  const fileStatusId = `${fileId}-status`
  // The server holds a named paid engine to engines.paid and runs an omitted one on what the account may use.
  const canTranslate = useHolds('jobs.start')
  const chosen = useChosenForYou()
  const auto = chosen.auto
  // Keys are written on the main PC only, so a remote viewer has no key UI to be sent to.
  const canAddKey = pc !== 'remote'

  const refreshHistory = useCallback(() => translateApi.history(HISTORY_LIMIT).then(setHistory, setError), [])

  // The page's own reads, apart from `error` so their banner can offer to run them again.
  const [loadError, setLoadError] = useState<unknown>(null)
  const load = useCallback(() => {
    setLoadError(null)
    translateApi.engineList().then((r) => {
      setEngines(r.items)
      setDefaultEngine(r.default_engine)
      setEnginesLoaded(true)
    }, (e: unknown) => { setLoadError(e); setEnginesLoaded(true) })
    translateApi.history(HISTORY_LIMIT).then(setHistory, setLoadError)
  }, [])
  useEffect(load, [load])

  const clearHistory = () => {
    setClearing(true)
    setClearError(null)
    translateApi
      .clearHistory()
      .then(() => refreshHistory(), setClearError)
      .finally(() => setClearing(false))
  }

  const engine = shownEngine(engines, enginePref, defaultEngine)
  const selected = engines.find((e) => e.name === engine)
  const model = pickModel(selected, modelPref)
  const direction = isDirection(directionPref) ? directionPref : 'to_english'
  const other = pickLanguage(otherPref)
  const pair = languagePair(direction, other)
  const sourceLabel = humanize('language', pair.source_language)
  const noKey = !auto && selected !== undefined && !selected.key_configured
  // The reason follows the cause: a stopped Ollama or a missing SDK is not a missing key. The engine list is
  // probed for Ollama, so key_configured false there means it did not answer.
  const offGate = noKey ? engineGate(engines, engine, selected.name === 'ollama' ? false : null) : null

  // Read-only price check, so a long file shows its cost before it is sent.
  const paidEngine = !auto && selected !== undefined && !selected.free
  useEffect(() => {
    setEstimate(null)
    if (!canTranslate || !paidEngine || !engine || !text.trim() || text.length > MAX_TRANSLATE_TEXT_CHARS) return
    let current = true
    const timer = setTimeout(() => {
      translateApi
        .estimate({ text, engine, ...pair, model: model || null })
        .then((r) => current && setEstimate(r), () => undefined)
    }, 600)
    return () => {
      current = false
      clearTimeout(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- pair is rebuilt each render; its two languages are listed
  }, [text, engine, model, pair.source_language, pair.target_language, canTranslate, paidEngine])

  const setResultText = (value: string | null) => {
    setResult(value)
    setCopied(null)
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    const invalid = validateTranslateInput(text, auto ? null : engine)
    if (invalid) {
      setError(new ApiError(422, { code: 'validation_error', message: invalid }))
      return
    }
    setError(null)
    setResultText(null)
    setStopNotice(null)
    setLoading(true)
    try {
      const done = await translateApi.translateWithNotice(auto ? { text, ...pair } : {
        text,
        engine,
        ...pair,
        model: model || null,
      })
      setResultText(done.translated_text)
      setStopNotice(done.message ?? null)
      setResultTarget(pair.target_language)
      refreshHistory()
    } catch (err) {
      setError(err)
    } finally {
      setLoading(false)
    }
  }

  const clearInput = () => {
    setStopNotice(null)
    setText('')
    setResultText(null)
    setSourceName(null)
    setFileMessage(null)
    setError(null)
  }

  const copyResult = () => {
    if (result === null) return
    void copyText(result).then((ok) => setCopied(ok ? 'ok' : 'failed'))
  }

  const languageSelect = (label: string) => (
    <select aria-label={label} value={other} onChange={(e) => setOtherPref(e.target.value)}>
      {NON_ENGLISH_LANGUAGES.map((l) => (
        <option key={l.code} value={l.code}>
          {l.label}
        </option>
      ))}
    </select>
  )
  const english = <span className="translate-lang-fixed">English</span>

  const shown = visibleHistory(history, showAll)
  const namedRows = severalAccounts(history)

  return (
    <PageShell
      width="standard"
      title="Text"
      label="Text"
      className="translate-page"
      meta="Quick text translation, outside any title. One side is always English."
      actions={
        <FileOrScreenshotMenu
          fileId={fileId}
          fileStatusId={fileStatusId}
          target={{ setText, setSourceName, setFileMessage }}
          canRead={canTranslate}
          readOpen={readOpen}
          onRead={() => setReadOpen(!readOpen)}
        />
      }
    >
      <RetryBanner error={loadError} onRetry={load} />
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
      <Card className="translate-card" as="div">
        <form onSubmit={submit} className="translate-form">
          <div className={!auto && selected?.models ? 'translate-toolbar has-model' : 'translate-toolbar'}>
            {!auto && <label className="field translate-engine">
              <span>Engine</span>
              <select
                aria-label="Engine"
                value={engine}
                onChange={(e) => {
                  setEnginePref(e.target.value)
                  setModelPref('')
                }}
              >
                {orderEngines(engines).map((en) => (
                  <option key={en.name} value={en.name}>
                    {engineOptionLabel(en)}
                  </option>
                ))}
              </select>
            </label>}
            {!auto && selected?.models && (
              <label className="field translate-model">
                <span>Model</span>
                <select value={model} onChange={(e) => setModelPref(e.target.value)}>
                  <option value="">Default</option>
                  {selected.models.map((m) => (
                    <option key={m} value={m}>
                      {modelOptionLabel(selected, m)}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <div className="field translate-langs" role="group" aria-labelledby="translate-langs-label">
              <span id="translate-langs-label">Languages</span>
              <div className="translate-lang-row">
                {direction === 'to_english' ? languageSelect('Source language') : english}
                <button
                  type="button"
                  className={buttonClass('secondary', 'md', 'translate-swap')}
                  aria-label="Swap languages"
                  onClick={() => setDirectionPref(swapDirection(direction))}
                >
                  <span aria-hidden="true">⇄</span>
                </button>
                {direction === 'to_english' ? english : languageSelect('Target language')}
              </div>
            </div>
          </div>
          {auto ? (
            <ChosenForYouNote text="The engine is chosen for you." chosen={chosen} testId="engine-note" />
          ) : selected && (
            <p className="muted translate-engine-note" data-testid="engine-note">
              {engineShortName(selected)}: {engineSummary(selected.label)}
            </p>
          )}

          {readOpen && canTranslate && (
            <TranslateReadImage
              engines={engines}
              pageEngine={engine}
              language={direction === 'to_english' ? pair.source_language : ''}
              allowed={canTranslate}
              auto={auto}
              onText={(read) => setText((current) => appendRead(current, read))}
              onClose={() => setReadOpen(false)}
            />
          )}
          <div className="translate-panes">
            <div className="translate-pane translate-source">
              <div className="translate-pane-head">
                <label htmlFor="translate-text" className="translate-pane-title">
                  Text to translate <span className="muted">· {sourceLabel}</span>
                </label>
                <FileStatus id={fileStatusId} sourceName={sourceName} message={fileMessage} />
              </div>
              <textarea
                id="translate-text"
                rows={8}
                value={text}
                onChange={(e) => setText(e.target.value)}
              />
            </div>
            <div className="translate-run">
              <div className="actions translate-actions">
                <button
                  type="submit"
                  className={buttonClass('primary')}
                  disabled={loading || (!auto && !enginesLoaded) || noKey || !canTranslate}
                  aria-describedby={!canTranslate ? 'translate-needs-permission' : noKey ? 'translate-needs-key' : undefined}
                >
                  {loading ? 'Translating…' : 'Translate'}
                </button>
                <button
                  type="button"
                  className={buttonClass('ghost')}
                  onClick={clearInput}
                  disabled={loading || (!text && result === null && !sourceName && !fileMessage)}
                >
                  Clear
                </button>
                {estimate && <EstimateNote estimate={estimate} />}
              </div>
              {!canTranslate && (
                <p id="translate-needs-permission" className="translate-warning">
                  Text translation isn't allowed for this account. Ask the PC owner to allow it.
                </p>
              )}
              {canTranslate && noKey && selected && (
                <p id="translate-needs-key" className="translate-warning">
                  {offGate && offGate.id !== 'engine_key' ? (
                    <>
                      {offGate.reason}{' '}
                      {offGate.id === 'engine_package' && <a href={packagesHref(offGate)}>Open Diagnostics</a>}
                      {offGate.card && (canAddKey
                        ? <a href={routeHref({ name: 'settings', card: offGate.card })}>Set it up in Settings</a>
                        : 'Ask the PC owner to set it up.')}
                      {offGate.link && <a href={offGate.link.href} target="_blank" rel="noopener noreferrer">{offGate.link.label} ↗</a>}
                    </>
                  ) : (
                    <>
                      Still needed: an API key for {engineShortName(selected)}.{' '}
                      {canAddKey ? <a href="#/settings">Add a key in Settings</a> : 'Ask the PC owner to add a key.'}
                    </>
                  )}
                </p>
              )}
            </div>
            <div
              className="translate-pane translate-result-pane"
              role="region"
              aria-label="Result"
              aria-busy={loading || undefined}
            >
              <div className="translate-pane-head">
                <h2 className="translate-pane-title">{humanize('language', result !== null ? resultTarget : pair.target_language)}</h2>
                {result !== null && (
                  <div className="translate-result-actions">
                    <button type="button" className={buttonClass('ghost', 'sm')} onClick={copyResult}>
                      {copied === 'ok' ? 'Copied' : 'Copy'}
                    </button>
                    <DownloadResultButton result={result} sourceName={sourceName} targetLanguage={resultTarget} />
                  </div>
                )}
              </div>
              {stopNotice && (
                <p data-testid="translate-stopped" className="translate-warning" role="status">
                  {stopNotice}
                </p>
              )}
              {result !== null ? (
                <pre data-testid="translate-result" className="translate-result" tabIndex={0}>
                  {result}
                </pre>
              ) : (
                <p className="muted translate-placeholder">
                  {loading ? 'Translating…' : 'The translation appears here.'}
                </p>
              )}
              <p className={copied === 'failed' ? 'translate-warning' : 'visually-hidden'} role="status">
                {copied === 'ok' ? 'Copied to the clipboard.' : copied === 'failed' ? "Couldn't copy. Select the text and copy it instead." : ''}
              </p>
            </div>
          </div>
        </form>
      </Card>

      <Card
        className="translate-history-card"
        title="History"
        meta={history.length > 0 ? historyCount(history.length, HISTORY_LIMIT) : undefined}
        actions={
          history.length > 0 &&
          pc !== 'remote' && (
            <ConfirmButton
              name="translation history"
              confirmLabel="Clear everyone's Text history on this PC?"
              label="Clear history…"
              ariaLabel="Clear history"
              verb="clear"
              busy={clearing}
              onConfirm={clearHistory}
            />
          )
        }
      >
        <ErrorBanner error={clearError} describe={{ pcOnly: true }} onDismiss={() => setClearError(null)} />
        {history.length === 0 ? (
          <p className="muted">No translations yet.</p>
        ) : (
          <>
            <ul data-testid="translate-history" className="translate-history">
              {shown.map((h, i) => (
                <li key={`${h.created_at}-${i}`}>
                  <div className="translate-history-meta">
                    {namedRows && h.account && <span>{h.account}</span>}
                    <span>{historyLabel(h)}</span>
                    {h.created_at && <span className="muted">{historyTime(h.created_at)}</span>}
                  </div>
                  <div className="translate-history-pair">
                    <p>{h.source_text}</p>
                    <p>{h.translated_text}</p>
                  </div>
                </li>
              ))}
            </ul>
            {history.length > HISTORY_PREVIEW && (
              <div className="actions">
                <button
                  type="button"
                  className={buttonClass('ghost')}
                  aria-expanded={showAll}
                  onClick={() => setShowAll(!showAll)}
                >
                  {showAll ? 'Show fewer' : `Show ${history.length >= HISTORY_LIMIT ? 'last' : 'all'} ${history.length}`}
                </button>
              </div>
            )}
          </>
        )}
      </Card>
    </PageShell>
  )
}
