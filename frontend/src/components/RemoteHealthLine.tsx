/** RemoteHealthLine: the neutral "Remote access: OK / Off" line on Diagnostics (useRemoteHealthNotice.tsx has the shell's notice). */
import { routeHref } from '../router'
import { Badge } from './Badge'
import { checkedLine, diagnosticsText, remoteHealthLabel, remoteHealthTone } from './remoteHealthModel'
import { useRemoteHealth } from './useRemoteHealthNotice'

export function RemoteHealthLine({ inline = false }: { inline?: boolean } = {}) {
  const health = useRemoteHealth(true)
  if (!health) return null
  const body = (
    <>
      Remote access: <Badge tone={remoteHealthTone(health.state)}>{remoteHealthLabel(health.state)}</Badge>{' '}
      {diagnosticsText(health)}
      {health.state !== 'off' && <span className="muted"> {checkedLine(health)}</span>}
    </>
  )
  // `inline` is for Diagnostics, which joins its header lines into one; when remote access is off the long sentence moves
  // into a tooltip and the short words link to where it is set up.
  if (inline && health.state === 'off') {
    return (
      <span data-testid="remote-health-line">
        {' · '}
        <a href={routeHref({ name: 'admin', card: 'remote' })} title={diagnosticsText(health)}>Remote access off ›</a>
      </span>
    )
  }
  return inline ? <span data-testid="remote-health-line">{' · '}{body}</span> : <p className="page-meta" data-testid="remote-health-line">{body}</p>
}
