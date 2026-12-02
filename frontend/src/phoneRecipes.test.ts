import { afterEach, describe, expect, it, vi } from 'vitest'

import { resetRecipeSync, syncRecipes } from './phoneRecipes'

afterEach(() => { vi.unstubAllGlobals(); resetRecipeSync() })

describe('syncRecipes', () => {
  it('does nothing in a browser or an app build without setRecipes', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('window', { BaiheShell: {}, __baiheSaveKey: 'k' })
    await syncRecipes()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('hands the PC list to the app with the page key, at most once an hour', async () => {
    const list = [{ name: 'series_page', version: 1, sha256: 'a', body: 'x' }]
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(list), { status: 200, headers: { 'content-type': 'application/json' } }))
    vi.stubGlobal('fetch', fetchMock)
    const setRecipes = vi.fn()
    vi.stubGlobal('window', { BaiheShell: { setRecipes }, __baiheSaveKey: 'key1' })
    await syncRecipes()
    expect(setRecipes).toHaveBeenCalledWith('key1', JSON.stringify(list))
    await syncRecipes()
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('leaves the app alone when the PC cannot be reached', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline') }))
    const setRecipes = vi.fn()
    vi.stubGlobal('window', { BaiheShell: { setRecipes }, __baiheSaveKey: 'key1' })
    await syncRecipes()
    expect(setRecipes).not.toHaveBeenCalled()
  })
})
