// The player's volume, kept between visits, and mute, which is not.
import { useEffect, useState, type RefObject } from 'react'

import { usePersistedState } from '../../../../hooks/usePersistedState'

/** `apply` is also for a media element that has just loaded: a new source or element starts at full volume. */
export function useVolume(media: RefObject<HTMLMediaElement | null>) {
  const [stored, setVolume] = usePersistedState('player.volume', 1)
  const volume = Number.isFinite(stored) ? Math.min(1, Math.max(0, stored)) : 1
  const [muted, setMuted] = useState(false)
  const apply = (el: HTMLMediaElement | null) => {
    if (!el) return
    el.volume = volume
    el.muted = muted
  }
  useEffect(() => apply(media.current))
  return { volume, muted, setMuted, setVolume, apply }
}
