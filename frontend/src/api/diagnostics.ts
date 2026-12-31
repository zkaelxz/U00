// Diagnostics: the read-only overview plus the API batch 1 gaps
// (api/routers/diagnostics_gaps_routes.py). Install, upgrade, reset and the
// model-cache deletes are PC only and go through pcOnlyFetch (X-Baihe-Local; a 403 marks the tab remote).
import type {
  DiagnosticsCacheDeleteResult,
  DiagnosticsGpuTorchStatus,
  DiagnosticsInstallPresets,
  DiagnosticsLogTail,
  DiagnosticsModelCache,
  DiagnosticsModelDownloads,
  DiagnosticsModelFolder,
  DiagnosticsPackageUpdates,
  DiagnosticsOverview,
  DiagnosticsPyannoteReadiness,
  DiagnosticsResetResult,
  DiagnosticsSetupChecks,
  DiagnosticsSupportReport,
  PortsOverview,
  HomeServiceEntry,
  QualityCheck,
  QualityHistory,
  ResourceReadings,
  RemoteHealth,
  RemoteIpCheckStatus,
  RemoteIpCheckTestResult,
  RemoteSetup,
  RemoteSignInDraft,
} from '../types/diagnostics'
import type { DiagnosticsJobStarted } from '../types/diagnosticsInstalls'
import type { PendingInstallPlan } from '../types/pendingInstall'
import { fetchBody, getJson, postJson, putJson, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

const BASE = '/api/diagnostics'

// The word the server checks for a library reset (diagnostics_gaps_service.RESET_CONFIRM_TEXT).
export const RESET_WORD = 'RESET'
// Server caps (diagnostics_gaps_routes.get_log).
const LOG_MAX_LINES = 200
export const LOG_KEYWORD_MAX = 100

export const getDiagnostics = (f?: Fetch) => getJson<DiagnosticsOverview>(BASE, f)

export const getSetupChecks = (f?: Fetch) => getJson<DiagnosticsSetupChecks>(`${BASE}/setup-checks`, f)

// Packages grouped by task, approx. sizes, PyPI links and install caveats.
export const getInstallPresets = (f?: Fetch) => getJson<DiagnosticsInstallPresets>(`${BASE}/install-presets`, f)

// PC only (local_only on the server): a remote tab gets a 403.
// PC only: where the remote-access setup stands, one state per step.
export const getRemoteSetup = (f?: Fetch) => getJson<RemoteSetup>(`${BASE}/remote-setup`, pcOnlyFetch(f))

// Write-only: the Google secret goes in the body and never comes back. Plain fetch, like the
// public address check: a 403 on the PC means key writes are off, not "away from the PC".
export const saveRemoteSignIn = (body: RemoteSignInDraft, f?: Fetch) =>
  postJson<RemoteSetup>(`${BASE}/remote-setup/sign-in`, { ...body, confirm: true }, f)

export const getPorts = (f?: Fetch) => getJson<PortsOverview>(`${BASE}/ports`, f)

export const getResources = (f?: Fetch) => getJson<ResourceReadings>(`${BASE}/resources`, f)
export const getHomeServices = (f?: Fetch) =>
  getJson<{ services: HomeServiceEntry[] }>(`${BASE}/home-services`, pcOnlyFetch(f))
export const setHomeServices = (services: HomeServiceEntry[], f?: Fetch) =>
  putJson<{ services: HomeServiceEntry[] }>(`${BASE}/home-services`, { services }, pcOnlyFetch(f))
export const getQuality = (f?: Fetch) => getJson<QualityCheck>(`${BASE}/quality`, f)
export const getQualityHistory = (f?: Fetch) => getJson<QualityHistory>(`${BASE}/quality/history`, f)

export const getModelCache = (f?: Fetch) => getJson<DiagnosticsModelCache>(`${BASE}/model-cache`, f)

// Which models the Download button can fetch, and whether each is on disk.
export const getModelDownloads = (f?: Fetch) => getJson<DiagnosticsModelDownloads>(`${BASE}/model-downloads`, f)

// PC only. Starts the download as a background job (answers at once; 409 if the model is already
// on disk or another download runs); follow it with probeJob(job_id).
export const startModelDownload = (id: string, f?: Fetch) =>
  postJson<DiagnosticsJobStarted>(`${BASE}/model-downloads/${encodeURIComponent(id)}/start`, undefined, pcOnlyFetch(f))

// checkAccess: the server asks Hugging Face with its saved token (booleans back only).
export const getPyannote = (checkAccess = false, f?: Fetch) =>
  getJson<DiagnosticsPyannoteReadiness>(`${BASE}/pyannote${checkAccess ? '?check_access=true' : ''}`, f)

export function getLog(n: number, keyword = '', f?: Fetch) {
  const lines = Math.max(0, Math.min(LOG_MAX_LINES, Math.round(n)))
  const params = new URLSearchParams({ n: String(lines) })
  const k = keyword.trim().slice(0, LOG_KEYWORD_MAX)
  if (k) params.set('keyword', k)
  return getJson<DiagnosticsLogTail>(`${BASE}/log?${params}`, f)
}

export const getSupportReport = (f?: Fetch) => getJson<DiagnosticsSupportReport>(`${BASE}/support-report`, f)

// Send logs: the scrubbed zip, named by the server (its Content-Disposition).
export const getSupportBundle = (f?: Fetch) =>
  fetchBody(`${BASE}/support-bundle`, {}, async (r) => ({
    blob: await r.blob(),
    filename: /filename="([^"]+)"/.exec(r.headers.get('content-disposition') ?? '')?.[1] ?? 'baihe-logs.zip',
  }), f)

// Starts a background job (answers at once); follow it with getDependencyInstall
// (api/diagnosticsInstalls.ts) and stop it with cancelDependencyInstall.
// acceptedRisks: the plan's needs_confirm sentences the owner ticked "I
// understand" for. The server re-plans and answers 409 unless every risk it
// finds is in this list, so a plan that changed since the preview asks again.
export const installDependency = (name: string, f?: Fetch, acceptedRisks: string[] = []) =>
  postJson<DiagnosticsJobStarted>(
    `${BASE}/dependencies/${encodeURIComponent(name)}/install`,
    acceptedRisks.length ? { confirm: true, accept_risk: true, accepted_risks: acceptedRisks } : { confirm: true },
    pcOnlyFetch(f),
  )

// target: the version the user confirmed (the last update check's); 409 if that check changed.
// The same job, re-plan and acceptedRisks rule as installDependency, for the
// target the last update check offered (409 once that check says otherwise).
export const upgradeDependency = (name: string, target: string, f?: Fetch, acceptedRisks: string[] = []) =>
  postJson<DiagnosticsJobStarted>(
    `${BASE}/dependencies/${encodeURIComponent(name)}/upgrade`,
    acceptedRisks.length ? { confirm: true, target, accept_risk: true, accepted_risks: acceptedRisks } : { confirm: true, target },
    pcOnlyFetch(f),
  )

// What that update would change (pip --dry-run of exactly its command), as planInstall.
export const planUpgrade = (name: string, target: string, f?: Fetch) =>
  postJson<PendingInstallPlan>(`${BASE}/dependencies/${encodeURIComponent(name)}/upgrade/plan`, { target }, pcOnlyFetch(f))

// Every installed package below the app's minimum, one job; the server reads the
// set itself. The same re-plan and acceptedRisks rule as upgradeDependency.
export const upgradeOutdated = (f?: Fetch, acceptedRisks: string[] = []) =>
  postJson<DiagnosticsJobStarted>(
    `${BASE}/dependencies/upgrade-outdated`,
    acceptedRisks.length ? { confirm: true, accept_risk: true, accepted_risks: acceptedRisks } : { confirm: true },
    pcOnlyFetch(f),
  )

export const planUpgradeOutdated = (f?: Fetch) =>
  postJson<PendingInstallPlan>(`${BASE}/dependencies/upgrade-outdated/plan`, {}, pcOnlyFetch(f))

// Asks PyPI on the server (only when called; cached there, and Update installs
// exactly the target it reports).
export const checkPackageUpdates = (f?: Fetch) =>
  postJson<DiagnosticsPackageUpdates>(`${BASE}/package-updates/check`, {}, f)

export const getGpuTorch = (f?: Fetch) => getJson<DiagnosticsGpuTorchStatus>(`${BASE}/gpu-torch`, f)

// The same status plus a CUDA check: the server imports torch in a fresh Python
// (a few seconds; 409 while a job or another check runs).
export const checkGpuTorch = (f?: Fetch) => postJson<DiagnosticsGpuTorchStatus>(`${BASE}/gpu-torch/check`, {}, f)

// A job like installDependency: ~2.5 GB for the CUDA build.
export const setupGpuTorch = (variant?: 'cu128' | 'cu126' | 'cpu', f?: Fetch) =>
  postJson<DiagnosticsJobStarted>(`${BASE}/gpu-torch/setup`, { confirm: true, ...(variant ? { variant } : {}) }, pcOnlyFetch(f))

export const resetLibrary = (f?: Fetch) =>
  postJson<DiagnosticsResetResult>(
    `${BASE}/reset-library`, { confirm: true, confirm_text: RESET_WORD }, pcOnlyFetch(f),
  )

// Model cache (Q14): only names the cache listing returned are accepted.
export const deleteHfRevision = (revision: string, f?: Fetch) =>
  postJson<DiagnosticsCacheDeleteResult>(
    `${BASE}/model-cache/hf/${encodeURIComponent(revision)}/delete`, { confirm: true }, pcOnlyFetch(f),
  )

export const deleteModelFile = (folder: DiagnosticsModelFolder, name: string, f?: Fetch) =>
  postJson<DiagnosticsCacheDeleteResult>(
    `${BASE}/model-cache/files/${encodeURIComponent(folder)}/${encodeURIComponent(name)}/delete`,
    { confirm: true }, pcOnlyFetch(f),
  )

// The last scheduled remote-access check; reading it starts no check.
export const getRemoteHealth = (f?: Fetch) => getJson<RemoteHealth>(`${BASE}/remote-health`, f)

// People and access > Public address check (PC only). Set and clear sit behind the key-write
// gate like the notification addresses, so they use a plain fetch (a 403 on
// the PC means key writes are off, not "away from the PC"); Test goes through
// pcOnlyFetch. The address goes in the body only and never comes back.
const IP_CHECK = `${BASE}/remote-health/ip-check`

export const getIpCheckStatus = (f?: Fetch) => getJson<RemoteIpCheckStatus>(IP_CHECK, f)

export const setIpCheck = (value: string, f?: Fetch) =>
  postJson<RemoteIpCheckStatus>(IP_CHECK, { value, confirm: true }, f)

export const clearIpCheck = (f?: Fetch) => postJson<RemoteIpCheckStatus>(`${IP_CHECK}/clear`, { confirm: true }, f)

export const testIpCheck = (f?: Fetch) => postJson<RemoteIpCheckTestResult>(`${IP_CHECK}/test`, {}, pcOnlyFetch(f))
