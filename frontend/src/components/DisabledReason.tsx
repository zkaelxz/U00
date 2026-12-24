/** The visible reason a button is off; a title= tooltip never shows on a phone. */
type Fix = { label: string } & ({ href: string } | { onClick: () => void })

/**
 * Render only while the button is disabled for it. `children` completes "Still needed: …", so it names the missing
 * thing; `fix` takes the person to it. Pass a React useId() as id: free text such as a speaker label breaks
 * aria-describedby.
 */
export function DisabledReason({ id, children, fix }: { id: string; children: string | null | undefined | false; fix?: Fix }) {
  if (!children) return null
  return (
    <p className="muted disabled-reason" id={id}>
      Still needed: {children}
      {fix && ' '}
      {fix && ('href' in fix ? <a href={fix.href}>{fix.label}</a> : <button type="button" className="link" onClick={fix.onClick}>{fix.label}</button>)}
    </p>
  )
}
