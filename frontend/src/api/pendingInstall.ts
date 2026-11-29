// Installs that wait for the next start (api/routers/pending_install_routes.py).
// All PC only. Only registry package keys are sent; the server derives the pip
// command, so nothing here can carry an argument, a URL or a version.
import type { PendingInstallPlan, PendingInstallQueued, PendingInstallStatus } from '../types/pendingInstall'
import { getJson, postJson, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

const BASE = '/api/diagnostics/pending-install'

export const getPendingInstall = (f?: Fetch) => getJson<PendingInstallStatus>(BASE, f)

// Runs `pip install --dry-run` on the server: can take a while online.
export const planInstall = (packages: string[], f?: Fetch) =>
  postJson<PendingInstallPlan>(`${BASE}/plan`, { packages }, pcOnlyFetch(f))

// acceptRisk: the owner ticked "I understand" for a downgrade of something Baihe needs.
export const queueInstall = (packages: string[], acceptRisk: boolean, f?: Fetch) =>
  postJson<PendingInstallQueued>(`${BASE}/queue`, { packages, confirm: true, accept_risk: acceptRisk }, pcOnlyFetch(f))

// Reinstalls packages a failed install could not put back; always waits for the restart.
export const queueRepair = (packages: string[], f?: Fetch) =>
  postJson<PendingInstallQueued>(`${BASE}/queue`, { packages, confirm: true, accept_risk: false, repair: true }, pcOnlyFetch(f))

export const cancelPendingInstall = (f?: Fetch) =>
  postJson<{ cancelled: boolean }>(`${BASE}/cancel`, {}, pcOnlyFetch(f))

export const dismissInstallResult = (f?: Fetch) =>
  postJson<{ dismissed: boolean }>(`${BASE}/dismiss`, {}, pcOnlyFetch(f))

// The outdated-package update, queued for the restart (the server pins each package to the version its plan shows).
export const queueOutdatedUpdate = (acceptRisk: boolean, f?: Fetch) =>
  postJson<PendingInstallQueued>('/api/diagnostics/dependencies/upgrade-outdated/queue',
    { confirm: true, accept_risk: acceptRisk }, pcOnlyFetch(f))

// Restarts Baihe now so the queued install runs first. stopJobs: the owner agreed to stop the jobs the status listed.
export const restartAndInstall = (stopJobs: boolean, f?: Fetch) =>
  postJson<{ restarting: boolean; stopped_jobs: string[] }>(`${BASE}/restart`,
    { confirm: true, stop_jobs: stopJobs }, pcOnlyFetch(f))
