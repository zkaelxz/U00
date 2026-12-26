/* What a tapped title, credit or sound effect says in English. The page itself stays as drawn. */
import { useEffect, useState } from 'react'

import { translateApi } from '../../api/translate'
import { copyText } from '../../components/clipboard'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Sheet } from '../../components/Sheet'
import { buttonClass } from '../../components/uiClasses'
import { useHolds } from '../../hooks/useHolds'
import type { ComicRegion } from '../../types/comic'
import { englishFor } from './leftText'

async function translate(text: string, language: string): Promise<string> {
  const r = await translateApi.translateWithNotice({ text, source_language: language, target_language: 'en' })
  // Stopped by the monthly cap before the first line: the reason is all there is to show.
  if (!r.translated_text) throw new Error(r.message || 'No English came back for this text.')
  return r.translated_text
}

export function LeftTextSheet({ region, language, onClose }: { region: ComicRegion; language: string; onClose: () => void }) {
  const canTranslate = useHolds('jobs.start')
  // A box turned off by hand keeps the English it had.
  const kept = region.translated_text.trim()
  const text = region.source_text
  const [english, setEnglish] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)
  const ask = canTranslate && !kept
  useEffect(() => {
    if (!ask) return undefined
    let live = true
    englishFor(text, language, (t) => translate(t, language)).then(
      (t) => { if (live) setEnglish(t) },
      (e: unknown) => { if (live) setError(e) },
    )
    return () => { live = false }
  }, [ask, text, language])

  return (
    <Sheet open title="Text left as drawn" onClose={onClose}>
      <ErrorBanner error={error} />
      <div>
        {kept || english ? <p className="comic-left-english">{kept || english}</p>
          : ask && !error ? <p className="muted" role="status">Translating…</p>
            : !ask && <p className="muted">Ask the owner for permission to translate.</p>}
        <p lang={language} className="muted">{text}</p>
        <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => copyText(text)}>Copy original</button>
      </div>
    </Sheet>
  )
}
