import { afterAll, afterEach, describe, expect, it, vi } from 'vitest'

import { installFakeDom, propsOf, type FakeElement } from '../testDom'

const { doc } = installFakeDom()
const { act, createElement } = await import('react')
const { createRoot } = await import('react-dom/client')
const { ConfirmButton } = await import('./ConfirmButton')

afterAll(() => vi.unstubAllGlobals())

let unmount = async () => {}
afterEach(() => unmount())

// The class of the button that runs the action, once a first press has shown it.
const secondStepClass = async (props: Pick<Parameters<typeof ConfirmButton>[0], 'tone' | 'size'>) => {
  const container = doc.body.appendChild(doc.createElement('div')) as FakeElement
  const root = createRoot(container as unknown as Element)
  unmount = async () => { await act(async () => root.unmount()) }
  await act(async () => root.render(createElement(ConfirmButton, { name: 'Preset A', onConfirm: () => {}, ...props })))
  const button = (text: string) => container.find((e) => e.tagName === 'BUTTON' && e.textContent === text)
  await act(async () => propsOf(button('Delete…')).onClick())
  return button('Confirm delete Preset A')?.getAttribute('class')
}

describe('ConfirmButton second step', () => {
  it.each([
    [{}, 'btn btn-danger'],
    [{ size: 'sm' }, 'btn btn-danger btn-sm'],
    [{ tone: 'primary' }, 'btn btn-primary'],
    [{ tone: 'primary', size: 'sm' }, 'btn btn-primary btn-sm'],
    [{ tone: 'secondary' }, 'btn btn-secondary'],
    [{ tone: 'secondary', size: 'sm' }, 'btn btn-secondary btn-sm'],
  ] as const)('%o is drawn as "%s"', async (props, expected) => {
    expect(await secondStepClass(props)).toBe(expected)
  })
})
