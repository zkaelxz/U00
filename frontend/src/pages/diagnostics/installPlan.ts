// Pure decisions about an install plan, kept apart from the components that render it.
import type { PendingInstallPlan, PendingInstallStatus } from '../../types/pendingInstall'

// A plain preview is only worth a click when something is replaced, risky,
// refused or has to wait; a fresh install of new packages goes straight ahead.
export function needsPlanPanel(plan: PendingInstallPlan): boolean {
  return plan.blocked.length > 0 || plan.mode === 'restart' || plan.needs_confirm.length > 0
    || plan.changes.some((c) => c.kind !== 'install')
}

// Only "this server has no plan endpoint" (404) or "no answer at all" may skip the
// preview. Anything else (a 409 while a job runs, a 403, a dry-run timeout, a
// 5xx) means the check itself did not happen, and installing on files that may
// be in use is what the preview exists to prevent.
export function planCheckUnavailable(e: unknown): boolean {
  if (e instanceof TypeError) return true
  const err = e as { status?: number; code?: string } | null
  return err?.status === 404 || (err?.status === 0 && err.code === 'network_error')
}

// A panel for a different set of packages must start unticked: an "I understand"
// given for one downgrade is not consent for another.
export const planPanelKey = (keys: string[]): string => keys.join('\u0000')

export function pendingKeys(status: PendingInstallStatus | null): Set<string> {
  return new Set(status?.packages ?? [])
}

// The one thing the Packages banner says about installs at a time. A newer result replaces an older one:
// the page used to list the queue, the helper's last restart and the last check together, so a failed
// attempt from days ago sat beside today's success.
export type InstallState =
  | { kind: 'idle' | 'queued' | 'installing' }
  | { kind: 'done' | 'failed'; latest: 'restart' | 'check' | 'result' }

export function installState(status: PendingInstallStatus): InstallState {
  if (status.applying || status.result?.status === 'running') return { kind: 'installing' }
  if (status.packages.length > 0) return { kind: 'queued' }
  const seen = [
    { latest: 'restart' as const, at: status.last_restart?.at ?? 0, ok: status.last_restart?.outcome === 'ok', present: !!status.last_restart },
    { latest: 'check' as const, at: status.last_check?.at ?? 0, ok: !!status.last_check?.ok, present: !!status.last_check },
    { latest: 'result' as const, at: status.result?.finished ?? 0, ok: status.result?.status === 'ok', present: !!status.result },
  ].filter((r) => r.present)
  // On a tie the helper's record wins over Baihe's own check, which wins over the raw result: the order they are written in.
  const newest = seen.reduce<(typeof seen)[number] | null>((best, r) => (best === null || r.at > best.at ? r : best), null)
  return newest === null ? { kind: 'idle' } : { kind: newest.ok ? 'done' : 'failed', latest: newest.latest }
}

/** A refused "restart and update" (409) may mean the queue was already installed or cancelled on a page left open:
 * read the status again so the page shows what is true now, and the error goes with the button if nothing is waiting. */
export function rereadAfterRefusal(e: unknown, reread: () => void): void {
  if ((e as { status?: number } | null)?.status === 409) reread()
}
