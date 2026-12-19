import type { Request } from '@playwright/test'

// The feature-use counter's page ping (POST /api/usage/page) fires after any page has stayed open a moment; a spec's
// write guard lets it through so it is never reported as an unmocked write.
export const isUsagePing = (req: Request): boolean => req.method() === 'POST' && new URL(req.url()).pathname === '/api/usage/page'
