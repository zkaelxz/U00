/*
 * ConfirmButton: a two-step destructive action with no typed word.
 *
 *   <ConfirmButton name="Preset A" busy={busy} onConfirm={() => deletePreset(id)} />
 *
 * First press: "Delete…" becomes "Confirm delete ‹name›" (danger) plus a
 * Cancel link, and "Press again to delete ‹name›" is announced (aria-live).
 * Second press runs onConfirm (the caller sends {confirm: true}). It reverts
 * after 10 s idle, on blur (leaving the pair), on Esc, on Cancel, and whenever
 * it becomes busy or disabled (re-enabling starts again from the first step).
 * After Cancel/Esc or a finished action (e.g. one that failed), focus goes
 * back to the first-step button.
 *
 * Props
 *   name          what is deleted, used in the labels
 *   onConfirm     the action; the caller shows its own result/error
 *   label         first-step text (default "Delete…")
 *   confirmLabel  second-step text (default "Confirm delete ‹name›")
 *   busy          the action is running: disabled, "Working…", aria-busy
 *   verb          what the action does, in the default confirm label and the
 *                 announcement (default "delete": "Confirm delete ‹name›")
 *   tone          second-step style: 'danger' (default), 'primary' for a
 *                 non-destructive but overwriting action, or 'secondary' for
 *                 one that only resets a counter
 *   size          'sm' renders the first step as a small secondary button so it
 *                 matches its neighbours in a row of buttons (default: plain)
 *   firstClass    a class for the first-step button in place of the one `size` gives it, for a caller that draws it as a link
 *   disabled      cannot run now (show the reason next to it)
 *   ariaLabel     first-step accessible name when "‹label› ‹name›" would repeat
 *                 itself (e.g. label "Show token…", name "extension token")
 *   describedBy   id of the line that says why it is disabled
 *   title         tooltip on the first-step button
 *
 * Layout: inline on desktop; on phones (.confirm-button, index.css) it takes
 * its own line, right-aligned, with 44 px targets. Hide it entirely in
 * remote mode (usePcOnly) and show a muted note instead.
 */
import { useEffect, useRef, useState } from 'react'

import { CONFIRM_REVERT_MS, armedAnnouncement, confirmLabelFor, confirmStep, type ConfirmEvent } from './confirmButtonState'
import { buttonClass } from './uiClasses'

type Props = {
  name: string
  onConfirm: () => void
  label?: string
  confirmLabel?: string
  busy?: boolean
  disabled?: boolean
  verb?: string
  tone?: 'danger' | 'primary' | 'secondary'
  ariaLabel?: string
  describedBy?: string
  size?: 'sm'
  firstClass?: string
  title?: string
}

export function ConfirmButton({ name, onConfirm, label = 'Delete…', confirmLabel, busy, disabled, verb = 'delete', tone = 'danger', ariaLabel, describedBy, size, firstClass, title }: Props) {
  const blocked = !!(busy || disabled)
  const [armed, setArmed] = useState(false)
  // Becoming busy/disabled disarms (state adjusted during render, no effect).
  if (armed && blocked) setArmed(false)
  const live = armed && !blocked
  const wrapRef = useRef<HTMLSpanElement>(null)
  const firstRef = useRef<HTMLButtonElement>(null)
  const confirmRef = useRef<HTMLButtonElement>(null)
  const refocus = useRef(false)

  const on = (event: ConfirmEvent) => {
    const next = confirmStep(live, event, blocked)
    // Refocus only after a disarm the user made; after a blur focus has moved on and must not be pulled back. The timeout below decides for itself.
    if (live && !next.armed && event !== 'blur' && event !== 'timeout') refocus.current = true
    setArmed(next.armed)
    if (next.run) onConfirm()
  }

  useEffect(() => {
    if (!live) return
    confirmRef.current?.focus()
    const timer = setTimeout(() => {
      // Focus still on the pair would fall to the page as it goes, so it moves to the first step.
      refocus.current = !!wrapRef.current?.contains(document.activeElement)
      setArmed(false)
    }, CONFIRM_REVERT_MS)
    return () => clearTimeout(timer)
  }, [live])

  // Back to the first-step button once it can take focus again (not while busy).
  useEffect(() => {
    if (live || blocked || !refocus.current) return
    refocus.current = false
    firstRef.current?.focus()
  }, [live, blocked])

  return (
    <span
      ref={wrapRef}
      className="confirm-button"
      aria-busy={busy || undefined}
      onKeyDown={(e) => {
        if (live && e.key === 'Escape') {
          e.stopPropagation()
          // A Sheet closes on the browser's own cancel, which is this key's default action.
          e.preventDefault()
          on('escape')
        }
      }}
      onBlur={(e) => {
        if (live && !wrapRef.current?.contains(e.relatedTarget as Node | null)) on('blur')
      }}
    >
      {live ? (
        <>
          <button ref={confirmRef} type="button" className={buttonClass(tone, size)} onClick={() => on('press')}>
            {confirmLabel ?? confirmLabelFor(name, verb)}
          </button>
          <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => on('cancel')}>
            Cancel
          </button>
        </>
      ) : (
        <button
          ref={firstRef}
          type="button"
          className={firstClass ?? (size ? buttonClass('secondary', size) : undefined)}
          disabled={blocked}
          aria-label={ariaLabel ?? `${label.replace(/…$/, '')} ${name}`}
          aria-describedby={describedBy}
          title={title}
          onClick={() => on('press')}
        >
          {busy ? 'Working…' : label}
        </button>
      )}
      <span className="visually-hidden" aria-live="polite">
        {live ? armedAnnouncement(name, verb) : ''}
      </span>
    </span>
  )
}
