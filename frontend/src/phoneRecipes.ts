/*
 * Hands the PC's reader scripts (api/routers/phone_recipes_routes.py) to the Android app, which keeps them in place of
 * its built-in copies. Quiet in a browser, in an app build without setRecipes, and whenever the PC cannot be reached:
 * the app then keeps what it has.
 */
import { getJson } from './api/client'

type RecipeBridge = { setRecipes?: (key: string, json: string) => void }
type RecipeWindow = Window & { BaiheShell?: RecipeBridge; __baiheSaveKey?: unknown }

const REFRESH_MS = 60 * 60 * 1000
// Nothing waits on the PC for long: a slow answer means the next read runs with what the app already has.
const WAIT_MS = 3000
let last = 0
let pending: Promise<void> | null = null

export function syncRecipes(): Promise<void> {
  if (typeof window === 'undefined') return Promise.resolve()
  const w = window as RecipeWindow
  if (typeof w.BaiheShell?.setRecipes !== 'function' || typeof w.__baiheSaveKey !== 'string') return Promise.resolve()
  if (pending) return pending
  if (Date.now() - last < REFRESH_MS) return Promise.resolve()
  const run = getJson<unknown[]>('/api/sources/phone-recipes')
    .then((list) => {
      last = Date.now()
      // The key is read again: the app hands out a new one on each page load.
      w.BaiheShell?.setRecipes?.(String(w.__baiheSaveKey), JSON.stringify(list))
    })
    // Try again in five minutes rather than on every read while the PC is unreachable.
    .catch(() => { last = Date.now() - REFRESH_MS + 5 * 60 * 1000 })
    .finally(() => { pending = null })
  pending = Promise.race([run, new Promise<void>((resolve) => setTimeout(resolve, WAIT_MS))])
  return pending
}

/** For tests: forget when the last sync was. */
export function resetRecipeSync(): void {
  last = 0
  pending = null
}
