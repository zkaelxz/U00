import { describe, expect, it } from 'vitest'

import { safeHref } from './safeHref'

describe('safeHref', () => {
  it('keeps only http(s) addresses', () => {
    expect(safeHref('https://example.com/x')).toBe('https://example.com/x')
    expect(safeHref(' http://example.com/x ')).toBe('http://example.com/x')
    expect(safeHref('javascript:alert(1)')).toBeNull()
    expect(safeHref('')).toBeNull()
    expect(safeHref(null)).toBeNull()
  })
})
