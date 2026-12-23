import { useEffect, useRef } from 'react'

type Entry = { img: HTMLImageElement | null; settled: boolean }

interface PreloaderOptions {
  // A page image is large and the server makes only so many at once: the page being read must not wait behind the ones after it.
  concurrency?: number
  max?: number
  makeImage?: () => HTMLImageElement
}

/** Fetches a window of images in priority order, a few at a time, and drops whatever leaves the window. */
export function createPreloader({ concurrency = 2, max = 6, makeImage = () => new Image() }: PreloaderOptions = {}) {
  // An entry with no image is still queued.
  const entries = new Map<string, Entry>()
  let wanted: string[] = []

  const pump = () => {
    let free = concurrency - [...entries.values()].filter((e) => e.img && !e.settled).length
    for (const url of wanted) {
      if (free <= 0) return
      const entry = entries.get(url)
      if (!entry || entry.img) continue
      const img = makeImage()
      entry.img = img
      img.onload = img.onerror = () => {
        img.onload = img.onerror = null
        // A failed one stays, so the same window doesn't ask for it again.
        entry.settled = true
        pump()
      }
      img.decoding = 'async'
      if ('fetchPriority' in img) img.fetchPriority = 'low'
      img.src = url
      free -= 1
    }
  }

  const drop = (url: string) => {
    const entry = entries.get(url)
    if (entry?.img && !entry.settled) {
      entry.img.onload = entry.img.onerror = null
      // Aborts the request, which frees the server's slot.
      entry.img.removeAttribute('src')
    }
    entries.delete(url)
  }

  return {
    want(urls: string[]) {
      wanted = [...new Set(urls)].slice(0, max)
      for (const url of [...entries.keys()]) if (!wanted.includes(url)) drop(url)
      for (const url of wanted) if (!entries.has(url)) entries.set(url, { img: null, settled: false })
      pump()
    },
    clear() {
      wanted = []
      for (const url of [...entries.keys()]) drop(url)
    },
  }
}

// Keeps the next pages' images warm in the browser cache. `urls` is in the order they matter.
export function usePreloadImages(urls: string[]) {
  const preloader = useRef<ReturnType<typeof createPreloader> | null>(null)
  const key = urls.join('\n')
  useEffect(() => {
    preloader.current ??= createPreloader()
    preloader.current.want(key ? key.split('\n') : [])
  }, [key])
  useEffect(() => () => preloader.current?.clear(), [])
}
