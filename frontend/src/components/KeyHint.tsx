/** KeyHint: the keyboard shortcut drawn inside a control, on fine pointers only (index.css hides it on touch). */

// aria-hidden because the control carries the same key in aria-keyshortcuts, which screen readers announce. The key is
// drawn from data-key by CSS, so the control's text (what a reader or a test reads) stays its label alone.
export function KeyHint({ keys }: { keys: string }) {
  return <kbd className="key-hint" data-key={keys} aria-hidden="true" />
}
