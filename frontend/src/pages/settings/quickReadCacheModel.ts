import type { QuickReadCacheStats } from '../../api/quickReadCache'
import { formatSizeMb, plural } from '../../labels'

export const cacheLine = (s: QuickReadCacheStats): string =>
  s.pages === 0 ? 'Nothing kept.'
    : `${formatSizeMb(Math.max(1, Math.round(s.bytes / (1024 * 1024))))} in ${plural(s.pages, 'page')}, the oldest ${plural(s.oldest_days, 'day')} old.`
