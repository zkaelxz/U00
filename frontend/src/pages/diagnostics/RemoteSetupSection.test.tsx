import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { RemoteSetup, RemoteSetupStep } from '../../types/diagnostics'
import { StepList } from './RemoteSetupSection'

const step = (id: string, state: RemoteSetupStep['state']): RemoteSetupStep => ({ id, title: `Title ${id}`, state, message: `Sentence ${id}`, who: 'you' })
const setup = (steps: RemoteSetupStep[], next: string | null): RemoteSetup => ({
  steps, next, fields: { public_url: false, google_client_id: false, google_client_secret: false }, restart_needed: false,
})

describe('StepList', () => {
  it('keeps done steps to one line and shows the sentence of the next step', () => {
    const html = renderToStaticMarkup(<StepList setup={setup([step('a', 'done'), step('b', 'todo')], 'b')} />)
    expect(html).not.toContain('Sentence a')
    expect(html).toContain('Sentence b')
    expect(html).not.toContain('remote-setup-all-done')
  })

  it('puts a "Yours to check" step that is not next behind a click', () => {
    const html = renderToStaticMarkup(<StepList setup={setup([step('a', 'manual'), step('b', 'todo')], 'b')} />)
    expect(html).toMatch(/<details><summary>.*Title a.*<\/summary>.*Sentence a/)
  })

  it('starts closed as "N of N done" when every step is done', () => {
    const html = renderToStaticMarkup(<StepList setup={setup([step('a', 'done'), step('b', 'done')], null)} />)
    expect(html).toContain('2 of 2 done')
    expect(html).toMatch(/<details data-testid="remote-setup-all-done"><summary/)
    expect(html).not.toContain('open=""')
  })

  it('shows the list in the open as soon as a step is a problem', () => {
    const html = renderToStaticMarkup(<StepList setup={setup([step('a', 'done'), step('b', 'problem')], 'b')} />)
    expect(html).not.toContain('remote-setup-all-done')
    expect(html).toContain('Sentence b')
  })

  it('puts a step\'s own inputs inside it: open while to do, folded once done', () => {
    const fields = { b: <input data-testid="own-input" /> }
    const todo = renderToStaticMarkup(<StepList setup={setup([step('a', 'done'), step('b', 'todo')], 'b')} fields={fields} />)
    expect(todo).toMatch(/<details open=""><summary>.*Title b.*<\/summary>.*Sentence b.*own-input/)
    const done = renderToStaticMarkup(<StepList setup={setup([step('a', 'todo'), step('b', 'done')], 'a')} fields={fields} />)
    expect(done).toMatch(/<details><summary>.*Title b.*<\/summary>.*own-input/)
    expect(done).not.toContain('Sentence b')
  })
})
