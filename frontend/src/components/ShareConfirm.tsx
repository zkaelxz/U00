import { buttonClass } from './uiClasses'

/** Asked when a save is refused because it would put a private title in a series everyone sees (needsShareConfirm). */
export function ShareConfirm({ busy, onConfirm, onCancel }: { busy: boolean; onConfirm: () => void; onCancel: () => void }) {
  return (
    <div data-testid="share-confirm">
      <p role="alert">This title is private. Adding it to a shared series lets everyone see it.</p>
      <div className="actions">
        <button type="button" className={buttonClass('secondary')} disabled={busy} onClick={onConfirm}>Add and share</button>
        <button type="button" className={buttonClass('ghost')} disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </div>
  )
}
