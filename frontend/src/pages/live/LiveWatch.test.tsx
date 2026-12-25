import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, it, vi } from 'vitest'

import type { LiveSessionStatus } from '../../types/live'
import { LiveWatch } from './LiveWatch'

afterEach(() => vi.unstubAllGlobals())

function render(status: Partial<LiveSessionStatus>, focus = false) {
  const localStorage = { getItem: () => null, setItem() {}, removeItem() {} }
  vi.stubGlobal('window', { location: { hash: '#/live' }, localStorage, matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }) })
  const full = { status: 'running', message: '', cues: [], lag_seconds: 0, notes: [], ...status } as unknown as LiveSessionStatus
  return renderToStaticMarkup(<LiveWatch session={{ id: 's1', url: null, status: full, cues: [], next: 0 }} stopping={false} joined={false}
    onStop={() => {}} onClear={() => {}} onSwitch={() => {}} focus={focus} onFocus={() => {}} language="zh" segmentSeconds={10} />)
}

it('shows what a paid engine has cost so far, and nothing on a free one', () => {
  expect(render({ spent_usd: 0.3166 })).toMatch(/data-testid="live-spend"[^>]*>\$0\.32 so far</)
  expect(render({ spent_usd: null })).not.toContain('live-spend')
})

it('folds the spend line away in the focused view', () => {
  expect(render({ spent_usd: 0.32 }, true)).not.toContain('live-spend')
})
