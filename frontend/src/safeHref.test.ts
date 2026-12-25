import { describe, expect, it } from 'vitest'

import { safeHref } from './safeHref'

describe('safeHref', () => {
  it('keeps only http(s) addresses', () => {
    expect(safeHref('https://a.cn/x')).toBe('https://a.cn/x')
    expect(safeHref(' http://a.cn/x ')).toBe('http://a.cn/x')
    expect(safeHref('javascript:alert(1)')).toBeNull()
    expect(safeHref('')).toBeNull()
    expect(safeHref(null)).toBeNull()
  })
})
