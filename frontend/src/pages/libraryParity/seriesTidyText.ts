import type { SeriesTidyItem } from '../../api/series'
import { plural } from '../../labels'

export const outcomeText = (i: SeriesTidyItem) =>
  i.outcome === 'remove'
    ? 'Nothing saved, series removed'
    : `Names and characters stay with the title${i.glossary_terms || i.characters
      ? ` (${[i.glossary_terms > 0 && plural(i.glossary_terms, 'term'), i.characters > 0 && plural(i.characters, 'character')].filter(Boolean).join(', ')})`
      : ''}`
