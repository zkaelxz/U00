import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { InboxState } from '../../api/inbox'
import { Form } from './InboxCard'

describe('Watch folder form', () => {
  it('shows its two on/off settings as switches, not checkboxes', () => {
    const state = { on: true, move: false, source_language: 'ja', series_id: null, folder_set: false, imported: 0 } as unknown as InboxState
    const html = renderToStaticMarkup(<Form state={state} series={[]} onSaved={() => {}} />)
    expect(html.match(/role="switch"/g)).toHaveLength(2)
    expect(html).not.toContain('type="checkbox"')
  })
})
