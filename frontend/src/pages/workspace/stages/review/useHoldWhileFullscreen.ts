import { useEffect, useState } from 'react'

type FsDoc = Document & { webkitFullscreenElement?: Element | null }
const isFullscreen = () => !!((document as FsDoc).fullscreenElement ?? (document as FsDoc).webkitFullscreenElement)

/** `value` as it was when full screen began, until it ends. A phone turned sideways for full screen flips the
 *  layout, which swaps the player's dock; removing the dock with the full-screen player inside ends full screen,
 *  and the app turns the screen back to portrait. */
export function useHoldWhileFullscreen<T>(value: T): T {
  const [full, setFull] = useState(isFullscreen)
  const [held, setHeld] = useState(value)
  useEffect(() => {
    const sync = () => setFull(isFullscreen())
    document.addEventListener('fullscreenchange', sync)
    document.addEventListener('webkitfullscreenchange', sync)
    return () => {
      document.removeEventListener('fullscreenchange', sync)
      document.removeEventListener('webkitfullscreenchange', sync)
    }
  }, [])
  if (!full && held !== value) setHeld(value)
  return full ? held : value
}
