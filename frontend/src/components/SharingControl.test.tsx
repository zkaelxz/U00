import { afterAll, describe, expect, it, vi } from 'vitest'

// The suite runs in Node with no DOM library, so this is just what React DOM
// touches to mount one button and its neighbours.
class FakeNode {
  childNodes: FakeNode[] = []
  parentNode: FakeNode | null = null
  nodeValue: string | null = null
  style: Record<string, string> = {}
  namespaceURI = 'http://www.w3.org/1999/xhtml'
  nodeType: number
  nodeName: string
  ownerDocument: unknown
  constructor(nodeType: number, nodeName: string, ownerDocument: unknown) {
    this.nodeType = nodeType
    this.nodeName = nodeName
    this.ownerDocument = ownerDocument
  }
  get tagName() { return this.nodeName }
  get firstChild() { return this.childNodes[0] ?? null }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] ?? null }
  set textContent(_: string) { this.childNodes = [] }
  appendChild(c: FakeNode) { return this.insertBefore(c, null) }
  insertBefore(c: FakeNode, ref: FakeNode | null) {
    const i = ref ? this.childNodes.indexOf(ref) : -1
    if (i < 0) this.childNodes.push(c)
    else this.childNodes.splice(i, 0, c)
    c.parentNode = this
    return c
  }
  removeChild(c: FakeNode) {
    this.childNodes = this.childNodes.filter((n) => n !== c)
    return c
  }
  setAttribute() {}
  removeAttribute() {}
  addEventListener() {}
  removeEventListener() {}
}

const doc = Object.assign(new FakeNode(9, '#document', null), {
  defaultView: null as unknown,
  createElement: (tag: string) => new FakeNode(1, tag.toUpperCase(), doc),
  createTextNode: (text: string) => Object.assign(new FakeNode(3, '#text', doc), { nodeValue: text }),
})
const win = { document: doc, HTMLIFrameElement: class {}, addEventListener() {}, removeEventListener() {} }
doc.defaultView = win
vi.stubGlobal('window', win)
vi.stubGlobal('document', doc)
vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)

const setItemPrivate = vi.hoisted(() => vi.fn(() => new Promise<{ is_private: boolean }>(() => undefined)))
vi.mock('../api/sharing', () => ({ setItemPrivate }))
vi.mock('../hooks/useSession', () => ({
  useSession: () => ({ status: 'ready', me: { auth_enabled: true, signed_in: true, permissions: [] } }),
}))

const { act, createElement } = await import('react')
const { createRoot } = await import('react-dom/client')
const { SharingControl } = await import('./SharingControl')

afterAll(() => vi.unstubAllGlobals())

const findButton = (n: FakeNode): FakeNode | undefined =>
  n.nodeName === 'BUTTON' ? n : n.childNodes.map(findButton).find(Boolean)

describe('SharingControl', () => {
  it('sends one request for a double tap that lands before the button disables', async () => {
    const container = doc.createElement('div')
    const root = createRoot(container as unknown as Element)
    await act(async () => root.render(createElement(SharingControl, { kind: 'drama', id: 4, title: 'Owl Tales', isPrivate: true, ownedByMe: true })))
    const button = findButton(container)!
    const key = Object.keys(button).find((k) => k.startsWith('__reactProps$'))!
    const { onClick } = (button as unknown as Record<string, { onClick: () => void }>)[key]

    await act(async () => {
      onClick()
      onClick()
    })
    expect(setItemPrivate).toHaveBeenCalledTimes(1)
    await act(async () => root.unmount())
  })
})
