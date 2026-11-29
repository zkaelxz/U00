import { ErrorBanner } from '../../components/ErrorBanner'

/** The Setup checks did not answer (slow or failed); says so and offers Retry instead of an endless "Loading…". */
export function SetupReadFailed({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  return (
    <div className="diag-stack" data-testid="setup-read-failed">
      <ErrorBanner error={error} />
      <div className="actions"><button type="button" onClick={onRetry}>Retry</button></div>
    </div>
  )
}
