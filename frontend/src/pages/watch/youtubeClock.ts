// The Watch page's clock for a picture that plays in YouTube's own player: it looks like the media element the page
// already reads (time, paused, play, pause, seeks), fed by the player's messages, so the lines follow it unchanged.
import { parseYouTubeInfo, ytCommand, type PlayerInfo } from '../live/embedLogic'

/** YouTube's player states that mean the picture is, or is about to be, running. */
const PLAYING = 1
const BUFFERING = 3
const ENDED = 0
/** How long after a seek a report far from the target is taken as left over from before it. */
const SEEK_SETTLE_MS = 1500
const SEEK_NEAR_S = 3

/** The error code from a player message, or null for anything else (codes: 2, 5, 100, 101, 150, 153). */
export function parseYouTubeError(data: unknown): number | null {
  let msg: unknown = data
  if (typeof data === 'string') {
    try {
      msg = JSON.parse(data)
    } catch {
      return null
    }
  }
  if (!msg || typeof msg !== 'object') return null
  const m = msg as { event?: unknown; info?: unknown }
  return m.event === 'onError' && typeof m.info === 'number' ? m.info : null
}

/** Whether the code means the video can't play embedded at all (removed, private, embedding off, members only, age limit). */
export const isUnplayableCode = (code: number) => code === 100 || code === 101 || code === 150 || code === 153 || code === 5 || code === 2

export class YouTubeClock extends EventTarget {
  duration = NaN
  readyState = 0
  ended = false
  volume = 1
  private base = 0
  private at: number
  private state = -1
  private speed = 1
  // A report already on its way when a seek is sent still carries the old time; it must not pull the page back.
  private seekUntil = -Infinity
  // The embedded player starts when told to seek before it has ever played, so opening a title at its saved place would
  // start it, sound and all. Until the first play a seek is only held here, and sent when playing starts.
  private started = false
  private heldSeek: number | null = null

  private readonly send: (message: string) => void
  private readonly now: () => number

  constructor(send: (message: string) => void, now: () => number = () => performance.now()) {
    super()
    this.send = send
    this.now = now
    this.at = now()
  }

  get paused(): boolean {
    return this.state !== PLAYING && this.state !== BUFFERING
  }

  /** The player reports its time about twice a second; between reports the time is carried forward. */
  get currentTime(): number {
    return this.state === PLAYING ? this.base + ((this.now() - this.at) / 1000) * this.speed : this.base
  }

  set currentTime(seconds: number) {
    this.base = Math.max(0, seconds)
    this.at = this.now()
    this.ended = false
    if (this.started) this.seekNow(this.base)
    else this.heldSeek = this.base
    queueMicrotask(() => this.dispatchEvent(new Event('seeked')))
  }

  private seekNow(seconds: number): void {
    this.seekUntil = this.now() + SEEK_SETTLE_MS
    this.send(ytCommand('seekTo', [seconds, true]))
  }

  private sendHeldSeek(): void {
    if (this.heldSeek === null) return
    const at = this.heldSeek
    this.heldSeek = null
    this.seekNow(at)
  }

  get playbackRate(): number {
    return this.speed
  }

  set playbackRate(rate: number) {
    this.base = this.currentTime
    this.at = this.now()
    this.speed = rate
    this.send(ytCommand('setPlaybackRate', [rate]))
  }

  play(): Promise<void> {
    this.sendHeldSeek()
    this.send(ytCommand('playVideo'))
    return Promise.resolve()
  }

  pause(): void {
    this.send(ytCommand('pauseVideo'))
  }

  /** Takes one message the player posted. */
  take(data: unknown): void {
    const info = parseYouTubeInfo(data)
    if (info) this.apply(info)
  }

  apply(info: PlayerInfo): void {
    if (info.duration !== undefined && info.duration > 0) {
      this.duration = info.duration
      if (this.readyState < 1) {
        this.readyState = 1
        this.dispatchEvent(new Event('loadedmetadata'))
      }
    }
    // While a seek is held the player still sits at its start; the page keeps the held place.
    const stale = info.currentTime !== undefined && (this.heldSeek !== null ||
      (this.now() < this.seekUntil && Math.abs(info.currentTime - this.base) > SEEK_NEAR_S))
    if (info.currentTime !== undefined && !stale) {
      this.base = info.currentTime
      this.at = this.now()
    }
    if (info.playerState === undefined || info.playerState === this.state) return
    const wasPaused = this.paused
    this.state = info.playerState
    if (!this.started && !this.paused) {
      // Played from the player's own button: the held place is sent now, as play() would have.
      this.started = true
      this.sendHeldSeek()
    }
    if (this.state === ENDED) {
      this.ended = true
      this.dispatchEvent(new Event('ended'))
    } else if (wasPaused && !this.paused) this.dispatchEvent(new Event('play'))
    else if (!wasPaused && this.paused) this.dispatchEvent(new Event('pause'))
  }
}
