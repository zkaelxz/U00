// Writes dist/api-schema.sha: the hash of the API types these screens were built against, so a
// content-pack web bundle can be refused when it was built for a different API.
import { createHash } from 'node:crypto'
import { readFileSync, writeFileSync } from 'node:fs'

// Line endings normalised so a Windows checkout hashes the same as the one the bundle was built on.
const schema = readFileSync(new URL('../src/api/generated/schema.d.ts', import.meta.url), 'utf8').replace(/\r\n/g, '\n')
writeFileSync(new URL('../dist/api-schema.sha', import.meta.url), createHash('sha256').update(schema).digest('hex') + '\n')
