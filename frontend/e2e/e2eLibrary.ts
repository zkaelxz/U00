import path from 'node:path'

// Every Playwright worker gets its own seeded API and library, so specs never share state
// (playwright.config.ts starts one API per worker). Worker 0 keeps the original folder name.
export function e2eLibraryDir(repoRoot: string): string {
  const worker = Number(process.env.TEST_PARALLEL_INDEX ?? 0)
  return path.join(repoRoot, 'frontend', 'test-results', worker ? `e2e-library-${worker}` : 'e2e-library')
}
