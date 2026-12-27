import { useCallback, useEffect, useState, type ReactNode } from 'react'

import { deleteHfRevision, deleteModelFile, getModelDownloads } from '../../api/diagnostics'
import { ConfirmButton } from '../../components/ConfirmButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Section } from '../../components/Section'
import { CardLink } from './CardLink'
import type { DiagnosticsCard } from './diagnosticsTabs'
import type { PcMode } from '../../hooks/usePcOnly'
import type { DiagnosticsHfCacheEntry, DiagnosticsModelCache, DiagnosticsModelDownload, ModelEngineVersion } from '../../types/diagnostics'
import { formatDecimalBytes } from '../libraryAdmin/libraryAdmin'
import { ModelDownload } from './ModelDownload'
import { groupModels, sortModels, type ModelSort } from './modelGroups'
import { usePersistedState } from '../../hooks/usePersistedState'
import { MODEL_DOWNLOAD_IDS, MODEL_FOLDER_LABELS, noDownloadButtonNote, hasModelCache, modelCacheSummary, reconcileModels } from './diagnosticsAdmin'

/**
 * "Models": each model engine with its status and the Hugging Face downloads
 * that belong to it (size, revision, Delete…), then downloads that match no
 * engine and the other model files (PyTorch hub, vocal separation). Installing
 * an engine's package happens on the Packages and installs tab, not here: a
 * not-installed row says what it is for and links there. Deleting is PC only
 * (two-step confirm); a deleted model downloads again the next time a feature
 * needs it. An installed engine whose model is not on disk gets a Download
 * button (PC only) so the first run does not have to fetch it.
 */
export function ModelsList({ engines, cache, pc, onChanged, onGoTo, openSignal }: {
  engines: ModelEngineVersion[]
  cache: DiagnosticsModelCache | null
  pc: PcMode
  onChanged: () => void
  onGoTo: (card: DiagnosticsCard) => void
  openSignal?: number
}) {
  const [busy, setBusy] = useState<string | null>(null)
  const [storedSort, setSort] = usePersistedState<string>('diagnostics.modelSort', 'size')
  const sort: ModelSort = storedSort === 'name' ? 'name' : 'size'
  const [error, setError] = useState<unknown>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [downloads, setDownloads] = useState<DiagnosticsModelDownload[]>([])
  const refreshDownloads = useCallback(() => {
    // An extra: a failed read just leaves the buttons out.
    getModelDownloads().then((d) => setDownloads(d.models), () => undefined)
  }, [])
  useEffect(refreshDownloads, [refreshDownloads, cache])
  const downloadFinished = useCallback(() => {
    refreshDownloads()
    onChanged()
  }, [refreshDownloads, onChanged])
  const hasCache = hasModelCache(cache)
  if (engines.length === 0 && !hasCache) return null

  const run = (key: string, label: string, call: () => Promise<unknown>) => {
    setBusy(key)
    setError(null)
    setNotice(null)
    call().then(
      () => {
        setBusy(null)
        setNotice(`Deleted ${label}.`)
        onChanged()
      },
      (e: unknown) => {
        setBusy(null)
        setError(e)
      },
    )
  }
  const canDelete = pc !== 'remote'
  const del = (key: string, name: string, call: () => Promise<unknown>) =>
    canDelete && (
      <ConfirmButton name={name} busy={busy === key} disabled={busy !== null && busy !== key}
        onConfirm={() => run(key, name, call)} />
    )
  const hfRow = (e: DiagnosticsHfCacheEntry) => {
    const key = `hf:${e.revision}`
    return (
      <li key={`${e.repo_id}@${e.revision}`}>
        <span>
          {e.repo_id} ({e.repo_type}) · {formatDecimalBytes(e.size_bytes)} · <code>{e.revision.slice(0, 12)}</code>
        </span>
        {del(key, e.repo_id, () => deleteHfRevision(e.revision))}
      </li>
    )
  }
  const fileGroup = (items: ReactNode[]) =>
    items.length > 0 && (
      <Section title="Other model files" count={items.length} summary={formatDecimalBytes(totalFileBytes)}
        storageKey="diagnostics.modelgroup.files" keepFold>
        <ul className="diag-rows diag-cache scroll-box" aria-label="Model files">{items}</ul>
      </Section>
    )
  const totalFileBytes = (cache?.model_files ?? []).reduce((n, m) => n + m.size_bytes, 0)

  const { rows, other } = reconcileModels(engines, cache?.hf_cache ?? [])
  const sortControl = (cache?.hf_cache.length ?? 0) > 1 && (
    <div className="bench-sort">
      <span className="muted" aria-hidden="true">Sort downloads by</span>
      <fieldset className="segmented">
        <legend className="visually-hidden">Sort downloaded models by</legend>
        {(['size', 'name'] as const).map((k) => (
          <label key={k}>
            <input type="radio" name="model-sort" value={k} checked={sort === k} onChange={() => setSort(k)} />
            <span>{k === 'size' ? 'Largest first' : 'Name'}</span>
          </label>
        ))}
      </fieldset>
    </div>
  )
  return (
    <Section title="Models" storageKey="diagnostics.models" summary={cache && hasCache ? modelCacheSummary(cache) : 'No downloads yet'} openSignal={openSignal}>
      <div className="model-groups">
      {sortControl}
      {rows.length > 0 && (
        <>
          {cache && hasCache && <p className="muted">Downloaded: {modelCacheSummary(cache)}</p>}
          <ul className="diag-rows model-engines" aria-label="Model engines">
            {rows.map(({ engine, cached, notDownloaded }) => {
              const engineDownloads = pc === 'remote' || !engine.installed ? [] : downloads
                .filter((d) => (MODEL_DOWNLOAD_IDS[engine.name] ?? []).includes(d.id))
              // The per-model list below says which models are missing, so the engine line stays quiet.
              const showNotDownloaded = notDownloaded && engineDownloads.length === 0
              const cachedBytes = cached.reduce((n, e) => n + e.size_bytes, 0)
              const state = engine.installed ? (engine.version ?? 'installed') : 'not installed'
              const summary = [state, cached.length > 0 ? formatDecimalBytes(cachedBytes) : null, showNotDownloaded ? 'not downloaded' : null]
                .filter(Boolean).join(' · ')
              return (
              <li key={engine.name}>
                {/* Every engine folds like the groups below it, so nothing hangs loose above them. */}
                <Section title={engine.name} count={cached.length + engineDownloads.filter((d) => !d.downloaded).length || undefined}
                  summary={summary} storageKey={`diagnostics.modelgroup.engine.${engine.name}`} keepFold>
                  {showNotDownloaded && pc !== 'remote' && <p className="muted" data-testid="no-download-button">{noDownloadButtonNote()}</p>}
                  {!engine.installed && (
                    <p className="muted" data-testid="engine-not-installed">
                      {engine.help}
                      {engine.package && <>{engine.help && ' · '}<CardLink card="packages" onGoTo={onGoTo}>Install it in Packages and installs</CardLink></>}
                    </p>
                  )}
                  {engineDownloads.length > 0 && (
                    <ul className="model-downloads" aria-label={`${engine.name} models`}>
                      {engineDownloads.map((d) => (
                        <li key={d.id}>
                          <span className="model-download-name">{d.label}</span>
                          {d.downloaded
                            ? <span className="muted"> · downloaded</span>
                            : <><span className="muted"> · not downloaded</span><ModelDownload model={d} onFinished={downloadFinished} /></>}
                        </li>
                      ))}
                    </ul>
                  )}
                  {cached.length > 0 && (
                    <ul className="diag-rows diag-cache scroll-box" aria-label={`${engine.name} downloads`}>{sortModels(cached, sort).map(hfRow)}</ul>
                  )}
                </Section>
              </li>
              )
            })}
          </ul>
        </>
      )}
      {other.length > 0 && (
        <>
          <h2 className="subhead">Other downloaded models</h2>
          {groupModels(other, sort).map((g) => (
            <Section key={g.id} title={g.label} count={g.items.length} summary={formatDecimalBytes(g.totalBytes)}
              storageKey={`diagnostics.modelgroup.${g.id}`} keepFold>
              <ul className="diag-rows diag-cache scroll-box" aria-label={`${g.label} downloaded models`}>{g.items.map(hfRow)}</ul>
            </Section>
          ))}
        </>
      )}
      {cache && fileGroup(cache.model_files.map((m) => (
        <li key={`${m.folder}:${m.name}`}>
          <span>{m.name} ({MODEL_FOLDER_LABELS[m.folder]}) · {formatDecimalBytes(m.size_bytes)}</span>
          {del(`file:${m.folder}:${m.name}`, m.name, () => deleteModelFile(m.folder, m.name))}
        </li>
      )))}
      {hasCache && canDelete && (
        <p className="muted">A deleted model downloads again when a feature needs it. Deleting waits for running jobs.</p>
      )}
      </div>
      {notice && <p role="status">{notice}</p>}
      <ErrorBanner error={error} describe={{ pcOnly: true, serverText: true }} onDismiss={() => setError(null)} />
    </Section>
  )
}
