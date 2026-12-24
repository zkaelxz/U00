// The comic editor's proofreading mark: tick a page as checked, and jump to the next page still unchecked.
import { useState } from 'react'

import { scanlateApi } from '../../api/scanlate'
import { buttonClass } from '../../components/uiClasses'
import { useHolds } from '../../hooks/useHolds'
import { nextUnchecked, type PageMark } from './checkedLogic'

export function CheckedControls({ id, pages, ordinal, busy, go, onChanged }: {
  id: number
  pages: PageMark[]
  ordinal: number
  busy: boolean
  go: (ordinal: number) => void
  onChanged: () => void
}) {
  const canEdit = useHolds('lines.edit')
  const [saving, setSaving] = useState(false)
  const [failed, setFailed] = useState(false)
  const page = pages[ordinal - 1]
  const next = nextUnchecked(pages, ordinal)
  const toggle = async () => {
    if (!page) return
    setSaving(true)
    setFailed(false)
    try {
      await scanlateApi.setChecked(id, page.id, !page.checked)
    } catch {
      setFailed(true)
    } finally {
      onChanged()
      setSaving(false)
    }
  }
  const done = pages.filter((p) => p.checked).length
  return (
    <div className="ce-proof">
      {canEdit && (
        <button type="button" className={buttonClass()} aria-pressed={Boolean(page?.checked)} disabled={!page || saving || busy} title={`${done} of ${pages.length} pages checked`} onClick={toggle}>
          {page?.checked ? 'Checked' : 'Mark checked'}
        </button>
      )}
      {next !== null && next !== ordinal && done > 0 && (
        <button type="button" className={buttonClass()} onClick={() => go(next)}>
          Next unchecked
        </button>
      )}
      {failed && <span role="alert">Could not save the mark. Try again.</span>}
    </div>
  )
}
