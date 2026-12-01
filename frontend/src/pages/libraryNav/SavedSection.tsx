// The Library's read-only "Saved" list: comic series saved as CBZ files, each opening in the saved-manga reader.
import { useEffect, useState } from 'react'

import { listSavedSeries } from '../../api/savedComics'
import { Section } from '../../components/Section'
import type { SavedSeries } from '../../types/savedComics'
import { SavedSeriesRows } from '../SavedManga'

export function SavedSection() {
  const [items, setItems] = useState<SavedSeries[]>([])
  useEffect(() => {
    let live = true
    // A refusal or an empty folder just means no section: it is a shortcut, not the place saves are managed.
    listSavedSeries().then((rows) => { if (live) setItems(rows) }, () => undefined)
    return () => { live = false }
  }, [])
  if (items.length === 0) return null
  return (
    <Section storageKey="library.saved" title="Saved" count={items.length} summary="Comics saved as CBZ files, read here">
      <SavedSeriesRows items={items} />
    </Section>
  )
}
