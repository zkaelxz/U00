/*
 * YouTubeWatchPlayer: the Watch page's picture for a title whose video stays on YouTube (only its sound was
 * downloaded). YouTube's own player plays in an iframe and the page reads its clock through youtubeClock.ts; the
 * lines sit beside or below it, never over it (YouTube's embed rules). Full screen is this box's own, so the lines
 * stay in a strip under a slightly smaller picture.
 */
import { useEffect, useImperativeHandle, useLayoutEffect, useRef, useState, type MutableRefObject, type Ref } from 'react'

import { YT_ORIGIN, ytListenMessage } from '../live/embedLogic'
import type { PlayerHandle } from '../workspace/stages/review/Player'
import { YouTubeClock, isUnplayableCode, parseYouTubeError } from './youtubeClock'

/** Built only from the validated 11-character id; no autoplay, and YouTube's own full-screen button is off. */
const watchEmbedSrc = (id: string) => `${YT_ORIGIN}/embed/${id}?enablejsapi=1&playsinline=1&rel=0&fs=0`

const STOP_CHECK_MS = 100

export function YouTubeWatchPlayer({ videoId, clockRef, caption, onUnplayable, onUseSound, ref }: {
  videoId: string
  /** Set to the clock while this is mounted, for the page's own reading of time, pause and seeks. */
  clockRef: MutableRefObject<HTMLMediaElement | null>
  /** The line to show in the strip under the picture in full screen. */
  caption: string
  /** The player said the video can't play here (removed, private, embedding off). */
  onUnplayable: () => void
  /** Switches to the downloaded sound; given only when the title has sound. YouTube's sign-in screen inside the player sends no error, so the person needs this way out. */
  onUseSound?: () => void
  ref?: Ref<PlayerHandle>
}) {
  const frame = useRef<HTMLIFrameElement>(null)
  const box = useRef<HTMLDivElement>(null)
  const clock = useRef<YouTubeClock | null>(null)
  const stopAt = useRef<{ id: number; end: number } | null>(null)
  const unplayable = useRef(onUnplayable)
  unplayable.current = onUnplayable
  const [canFullscreen] = useState(() => typeof document !== 'undefined' && document.fullscreenEnabled === true)

  useLayoutEffect(() => {
    const c = new YouTubeClock((message) => frame.current?.contentWindow?.postMessage(message, YT_ORIGIN))
    clock.current = c
    // A child's layout effect runs before the page's own effects, which read this when they start.
    clockRef.current = c as unknown as HTMLMediaElement
    return () => {
      clock.current = null
      clockRef.current = null
    }
  }, [clockRef, videoId])

  useEffect(() => {
    const onMessage = (e: MessageEvent) => {
      if (e.origin !== YT_ORIGIN || e.source !== frame.current?.contentWindow) return
      const code = parseYouTubeError(e.data)
      if (code !== null) {
        if (isUnplayableCode(code)) unplayable.current()
        return
      }
      clock.current?.take(e.data)
    }
    window.addEventListener('message', onMessage)
    // The player only starts reporting once it is told someone listens, and then it keeps reporting.
    const timer = window.setInterval(() => {
      const c = clock.current
      if (c && stopAt.current && c.currentTime >= stopAt.current.end) {
        stopAt.current = null
        c.pause()
      }
    }, STOP_CHECK_MS)
    return () => {
      window.removeEventListener('message', onMessage)
      window.clearInterval(timer)
    }
  }, [])

  useImperativeHandle(ref, () => {
    const c = () => clock.current
    const seek = (seconds: number) => {
      stopAt.current = null
      if (c()) c()!.currentTime = seconds
    }
    const playLine: PlayerHandle['playLine'] = (line) => {
      if (!c()) return
      c()!.currentTime = line.start
      stopAt.current = { id: line.id, end: line.end }
      void c()!.play()
    }
    return {
      playLine,
      toggleLine: (line) => {
        if (c() && !c()!.paused && stopAt.current?.id === line.id) {
          stopAt.current = null
          c()!.pause()
        } else playLine(line)
      },
      togglePlay: () => {
        stopAt.current = null
        if (!c()) return
        if (c()!.paused) void c()!.play()
        else c()!.pause()
      },
      getCurrentTime: () => c()?.currentTime ?? 0,
      setRate: (rate) => {
        if (c()) c()!.playbackRate = rate
      },
      // Repeating a line needs the player's own loop; the picture here is YouTube's, so the page leaves it.
      toggleLoop: () => undefined,
      getTime: () => c()?.currentTime ?? 0,
      getDuration: () => c()?.duration ?? NaN,
      seek,
      captureFrame: () => Promise.resolve(null),
      isPlaying: () => (c() ? !c()!.paused : false),
      onPlayChange: (listener) => {
        const events = ['play', 'pause', 'ended']
        const target = c()
        for (const name of events) target?.addEventListener(name, listener)
        return () => {
          for (const name of events) target?.removeEventListener(name, listener)
        }
      },
    }
  }, [])

  const enterFullscreen = async () => {
    try {
      await box.current?.requestFullscreen()
    } catch {
      return
    }
    // The picture is wide: a phone held upright would leave it a thin band above the strip.
    const orientation = screen.orientation as (ScreenOrientation & { lock?: (o: string) => Promise<void> }) | undefined
    if (window.innerHeight > window.innerWidth) orientation?.lock?.('landscape').catch(() => undefined)
  }

  return (
    <div className="yt-watch" ref={box} data-testid="yt-watch">
      <div className="yt-watch-frame">
        <iframe
          ref={frame}
          src={watchEmbedSrc(videoId)}
          title="Video from YouTube"
          sandbox="allow-scripts allow-same-origin allow-presentation"
          allow="encrypted-media; picture-in-picture; fullscreen"
          referrerPolicy="strict-origin-when-cross-origin"
          onLoad={() => frame.current?.contentWindow?.postMessage(ytListenMessage(), YT_ORIGIN)}
        />
      </div>
      <p className="yt-watch-strip" data-testid="yt-watch-strip">{caption}</p>
      <p className="muted yt-watch-note">
        {canFullscreen && <button type="button" onClick={() => void enterFullscreen()}>Full screen with lines</button>}
        {onUseSound && <button type="button" onClick={onUseSound} data-testid="yt-use-sound">Use the sound instead</button>}
      </p>
    </div>
  )
}
