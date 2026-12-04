/*
 * DelayedPlayer: the Live page's own picture of the stream, played from the
 * rolling copy the server records (live_player.py), so the picture can be held
 * back for any stream, including ones the YouTube embed cannot rewind. Chosen
 * with the "Delayed player" option; the embed stays the default. hls.js loads
 * only when this mounts. Everything it starts (player, timer) goes away on unmount.
 */
import { useEffect, useRef, useState, type ReactNode } from 'react'

import { MUTED_NOTE } from './embedLogic'
import { canFullscreenWithCaptions } from './captions'
import { FullscreenWithCaptions } from './LiveCaptions'
import { shellSwitch } from '../../phoneShell'
import {
  LOAD_FAILED_NOTE, MAX_RELOADS, PREPARING_NOTE, RECOVERING_NOTE, SEEK_COOLDOWN_S, UNSUPPORTED_NOTE, errorAction, captionWait, pictureDelayWithoutWindow, placement, playerSrc, shouldResumeOnReturn, stallAction,
} from './playerLogic'

export function DelayedPlayer({ sessionId, ready, delay, captions, onPictureDelay }: {
  sessionId: string
  ready: boolean
  delay: number
  captions?: (effectiveDelay: number) => ReactNode
  /** Reports the picture's real delay so the chat panel can wait as long. */
  onPictureDelay?: (seconds: number) => void
}) {
  const video = useRef<HTMLVideoElement>(null)
  const box = useRef<HTMLDivElement>(null)
  const delayRef = useRef(delay)
  // Where the picture was last placed (seconds behind the newest recording); null = place it again.
  const goalRef = useRef<number | null>(null)
  const [note, setNote] = useState(PREPARING_NOTE)
  const [muted, setMuted] = useState(false)
  // Seconds the picture plays behind real live (behind the newest recorded second, plus the recorder's lag); the captions wait that long.
  const [pictureDelay, setPictureDelay] = useState(0)
  // Bumped to throw the player away and start it again after an error it could not recover from.
  const [attempt, setAttempt] = useState(0)
  const captionNode = captions?.(pictureDelay)
  useEffect(() => onPictureDelay?.(pictureDelay), [pictureDelay, onPictureDelay])
  const ownFullscreen = !!captionNode && canFullscreenWithCaptions()

  // In the phone app's small window the picture can stay black while its sound plays. A seek to where it already is makes the
  // decoder hand the screen a fresh frame; it is tried after the window has settled, as the shell's own repaint is.
  // The readout (frames decoded in the last 5 s, ready state, size) is behind the phone app's diagnostics switch: it tells a screenshot from
  // the phone whether the decoder still works while the picture is black, which nothing else can show from here.
  const [pipStats, setPipStats] = useState<string | null>(null)
  useEffect(() => {
    const root = document.documentElement
    let small = false
    let reading: ReturnType<typeof setInterval> | undefined
    const timers: ReturnType<typeof setTimeout>[] = []
    const frames: number[] = []
    const nudge = () => {
      const v = video.current
      if (!v || v.paused || v.readyState < 2) return
      const at = v.currentTime
      v.currentTime = at
    }
    const read = () => {
      const v = video.current
      if (!v || !shellSwitch('pip_diag_on')) return
      frames.push(v.getVideoPlaybackQuality?.().totalVideoFrames ?? 0)
      if (frames.length > 6) frames.shift()
      setPipStats(`frames +${frames[frames.length - 1] - frames[0]} in ${frames.length - 1} s · ready ${v.readyState} · ${v.videoWidth}x${v.videoHeight} · ${v.paused ? 'paused' : 'playing'}`)
    }
    const sync = () => {
      const now = root.classList.contains('shell-pip')
      if (now === small) return
      small = now
      clearInterval(reading)
      timers.forEach(clearTimeout)
      frames.length = 0
      if (now) {
        read()
        reading = setInterval(read, 1000)
        timers.push(setTimeout(nudge, 900), setTimeout(nudge, 2000))
      } else {
        setPipStats(null)
      }
    }
    sync()
    const watch = new MutationObserver(sync)
    watch.observe(root, { attributes: true, attributeFilter: ['class'] })
    return () => {
      watch.disconnect()
      clearInterval(reading)
      timers.forEach(clearTimeout)
    }
  }, [])

  useEffect(() => {
    delayRef.current = delay
    goalRef.current = null
  }, [delay])

  useEffect(() => {
    const v = video.current
    if (!ready || !v) {
      setNote(PREPARING_NOTE)
      return
    }
    let alive = true
    let timer: ReturnType<typeof setInterval> | undefined
    let hls: { destroy: () => void; startLoad: () => void; recoverMediaError: () => void } | null = null
    let lastSeekAt = -Infinity
    let onVisible: (() => void) | null = null
    let pausedWhileHidden = false
    const onPause = () => { if (document.visibilityState === 'hidden') pausedWhileHidden = true }
    const onPlay = () => { pausedWhileHidden = false }
    v.addEventListener('pause', onPause)
    v.addEventListener('play', onPlay)
    let lastTime = -1
    let stalledS = 0
    // Fatal network errors since the picture last moved; a few are a blip, more mean start over.
    let reloads = 0
    const rebuild = () => alive && setAttempt((n) => n + 1)

    const tick = () => {
      if (!alive) return
      // A native-HLS player (some Android Chrome builds) reports nothing seekable; the captions
      // would then show with no wait, so they follow the wanted delay until it does.
      if (v.seekable.length === 0) {
        setPictureDelay(pictureDelayWithoutWindow(delayRef.current))
        return
      }
      const start = v.seekable.start(0)
      const end = v.seekable.end(v.seekable.length - 1)
      const now = performance.now() / 1000
      const place = placement(start, end, v.currentTime, delayRef.current, goalRef.current)
      goalRef.current = place.goal
      setPictureDelay(captionWait(place.goal, end - v.currentTime))
      if (place.to !== null && now - lastSeekAt >= SEEK_COOLDOWN_S) {
        lastSeekAt = now
        v.currentTime = place.to
      }
      const moving = Math.abs(v.currentTime - lastTime) > 0.05
      lastTime = v.currentTime
      stalledS = moving || v.paused ? 0 : stalledS + 1
      if (moving) reloads = 0
      const action = stallAction(stalledS)
      if (action === 'nudge') {
        setNote(RECOVERING_NOTE)
        hls?.startLoad()
      } else if (action === 'rebuild') {
        rebuild()
      } else if (moving) {
        setNote('')
      }
    }

    void (async () => {
      let Hls: typeof import('hls.js').default
      try {
        Hls = (await import('hls.js')).default
      } catch {
        // The player code could not be fetched (offline, or the app was updated under this page):
        // not the browser's fault, and a reload fetches the current code.
        if (alive) setNote(LOAD_FAILED_NOTE)
        return
      }
      if (!alive) return
      const src = playerSrc(sessionId)
      if (Hls.isSupported()) {
        const player = new Hls({ maxBufferLength: 30, backBufferLength: 90 })
        hls = player
        player.on(Hls.Events.ERROR, (_event, data) => {
          const action = errorAction(data.fatal, data.type)
          // A reload that keeps failing starts the player again instead of looping on the same error.
          if (action === 'reload') {
            reloads += 1
            if (reloads > MAX_RELOADS) rebuild()
            else player.startLoad()
          }
          else if (action === 'recover-media') player.recoverMediaError()
          else if (action === 'rebuild') rebuild()
        })
        player.loadSource(src)
        player.attachMedia(v)
      } else if (v.canPlayType('application/vnd.apple.mpegurl')) {
        v.src = src
      } else {
        setNote(UNSUPPORTED_NOTE)
        return
      }
      // Browsers refuse sound before a click; start muted then and say so.
      v.play().catch(() => {
        v.muted = true
        setMuted(true)
        v.play().catch(() => {})
      })
      timer = setInterval(tick, 1000)
      // A background tab slows the timer and the picture falls behind: on return, place it again at the wanted delay.
      onVisible = () => {
        if (document.visibilityState !== 'visible') return
        goalRef.current = null
        lastSeekAt = -Infinity
        if (shouldResumeOnReturn(pausedWhileHidden, v.paused)) v.play().catch(() => {})
        tick()
      }
      document.addEventListener('visibilitychange', onVisible)
    })()

    return () => {
      alive = false
      v.removeEventListener('pause', onPause)
      v.removeEventListener('play', onPlay)
      if (timer) clearInterval(timer)
      if (onVisible) document.removeEventListener('visibilitychange', onVisible)
      hls?.destroy()
      v.removeAttribute('src')
      v.load()
    }
  }, [sessionId, ready, attempt])

  return (
    <>
      <div className="live-video-frame" ref={box}>
        {/* The video's own full-screen control would leave the captions behind. */}
        <video ref={video} controls controlsList={ownFullscreen ? 'nofullscreen' : undefined} playsInline data-testid="live-delayed-video" />
        {captionNode}
        {pipStats && <p className="live-pip-stats" aria-hidden="true">{pipStats}</p>}
      </div>
      {ownFullscreen && <FullscreenWithCaptions box={box} />}
      <p className="muted live-video-note" data-testid="live-video-note" data-routine={/ behind live/.test(note) || undefined} aria-live="polite">{note}</p>
      {muted && (
        <p className="muted live-video-note" data-testid="live-video-muted">
          {MUTED_NOTE} <button type="button" onClick={() => { if (video.current) video.current.muted = false; setMuted(false) }}>Unmute</button>
        </p>
      )}
    </>
  )
}
