import { Field } from '../../components/Field'
import { usePersistedState } from '../../hooks/usePersistedState'
import type { EnglishAsIRead } from '../comic/useReadAhead'

/**
 * "English as I read" on a comic's series page. A three-way choice rather than a switch: Automatic
 * follows whether the title already has typeset pages, which this page cannot know, so a switch would
 * show a state that may be wrong. The key is the one the reader's Translate panel uses.
 */
export function EnglishAsIReadSelect({ dramaId }: { dramaId: number }) {
  const [choice, setChoice] = usePersistedState<EnglishAsIRead>(`comic.englishAsIRead.${dramaId}`, 'auto')
  return (
    <div className="series-download">
      <Field label="English as I read" help="Translates the page you are on and the next few while you read. Automatic starts once a page has English.">
        <select value={choice} onChange={(e) => setChoice(e.target.value as EnglishAsIRead)}>
          <option value="auto">Automatic</option>
          <option value="on">On</option>
          <option value="off">Off</option>
        </select>
      </Field>
    </div>
  )
}
