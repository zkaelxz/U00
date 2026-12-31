import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent, type RefObject } from 'react'

import { hasStatus } from '../../../../api/client'
import { getPeaks } from '../../../../api/media'
import { getLineWords } from '../../../../api/review'
import { useShortcut } from '../../../../hooks/useShortcut'
import { RowMenu } from '../../../../components/RowMenu'
import { buttonClass } from '../../../../components/uiClasses'
import { lineNumber } from '../../../../lineNumber'
import type { LineWord, ReviewLine } from '../../../../types/review'
import type { TranscribeGap } from '../../../../types/workspace'
import type { PlayerHandle } from './Player'
import { gapText } from './gapModel'
import { gapLabel, gapsInView } from './retranscribeLinesLogic'
import { formatTime } from './reviewLogic'
import { labelFits } from './waveLabel'
import {
  bucketsFor, clampEdge, clampSpan, DEFAULT_SPAN, edgeBounds, nearestWordCut, neighbourCut, NUDGE_SECONDS, panView, peakColumns, round3, snapEdge, timeToX,
  viewAround, viewForLine, visibleLines, wordAt, xToTime, zoomView, type View,
} from './waveformLogic'
import { useTitleTextLang } from '../../StageContext'
import { FrameTimingButton } from './FrameTiming'
import { useShotChanges } from './useShotChanges'

export type Edge = 'start' | 'end'

interface Props {
  dramaId: number
  lines: ReviewLine[]
  active: ReviewLine | null
  player: RefObject<PlayerHandle | null>
  // The title has a video: the frame timing view needs its pictures.
  hasVideo?: boolean
  // Save one edge through the Review edit path; true when saved.
  onRetime: (lineId: number, edge: Edge, value: number) => Promise<boolean>
  // The active line is open in the row editor: its draft would go stale.
  editingActive: boolean
  // Stretches no line covers, each with a "Transcribe this gap" button. gapBlocked
  // is the plain-words reason the buttons are off, or null.
  gaps?: TranscribeGap[]
  gapBlocked?: string | null
  onTranscribeGap?: (gap: TranscribeGap) => void
  // A gap the viewer asked to see (the Gaps chip): the window moves to it; seq makes a repeat count.
  focusGap?: { gap: TranscribeGap; seq: number } | null
  // Every line in the title, so the last one can be stretched into the audio after it.
  lineCount?: number | null
  // Opens Split for a line at a word: its first character and start time (null when not inside the line).
  onSplitAtWord?: (lineId: number, atChar: number, atTime: number | null) => void
  // Changes when the lines may have been rewritten (a re-align job ended), so the words are fetched again.
  wordsVersion?: number
}

const HEIGHT = 96
// The word marks' own lane over the loudness, so their labels never cover a quiet stretch or a gap's button.
const WORD_LANE = 24
const PEAK_CACHE = 24
// A gap narrower than this on screen shows a compact button.
const GAP_WIDE_PX = 150
const BUSY_RETRY_MS = 400
const BUSY_RETRIES = 5
const UNAVAILABLE = 'The waveform isn’t available for this audio.'
const EDITING = 'Save or cancel the open edit to drag this line’s edges.'
const RETIME_FAILED = 'Couldn’t move that edge. The line may have changed: reload and try again.'
const NO_WORDS: LineWord[] = []

// The active line's words. The server sends none unless they were heard for the
// line's current text and time, so they are fetched again when either changes, and
// when a job (Re-align words) may have stored new ones.
function useLineWords(dramaId: number, active: ReviewLine | null, version: number): LineWord[] {
  const [got, setGot] = useState<{ id: number; zh: string; words: LineWord[] } | null>(null)
  const key = active ? `${active.id}\n${active.start}\n${active.end}\n${active.zh}\n${version}` : ''
  useEffect(() => {
    if (!active) return
    const { id, zh } = active
    let live = true
    // Words only add marks to the waveform; without them it works as before, so a failed fetch shows none.
    getLineWords(dramaId, id).then((r) => {
      if (live && r.line_id === id && r.zh === zh) setGot({ id, zh, words: r.words })
    }, () => undefined)
    return () => {
      live = false
    }
    // Keyed on the fields the server checks the words against, not on the line object, which changes on every save.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dramaId, key])
  // A retime keeps the old words on screen until the new answer comes; other text never shows them.
  return got && active && got.id === active.id && got.zh === active.zh ? got.words : NO_WORDS
}

// The loudness of a window around the active line, with its neighbours as
// cues. Dragging the active line's edges (or arrow keys on a focused edge)
// saves start/end through the same line-edit route as the row editor, and an
// edge stops at its neighbour instead of overlapping it.
export default function Waveform({ dramaId, lines, active, player, hasVideo = false, onRetime, editingActive, gaps = [], gapBlocked = null, onTranscribeGap, focusGap = null, lineCount = null, onSplitAtWord, wordsVersion = 0 }: Props) {
  const box = useRef<HTMLDivElement | null>(null)
  const canvas = useRef<HTMLCanvasElement | null>(null)
  const head = useRef<HTMLDivElement | null>(null)
  const [width, setWidth] = useState(0)
  const [view, setView] = useState<View>(() => viewAround(player.current?.getTime() ?? 0, DEFAULT_SPAN, NaN))
  const [peaks, setPeaks] = useState<number[] | null>(null)
  const [unavailable, setUnavailable] = useState(false)
  // grab: how far from the edge the pointer went down, in seconds. A phone's handle reaches well past the edge, and
  // without it the edge would jump to the finger on the first move.
  const [drag, setDrag] = useState<{ edge: Edge; t: number; grab: number } | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const cache = useRef(new Map<string, number[]>())
  const busy = useRef(false)
  const shots = useShotChanges(dramaId)
  const duration = () => player.current?.getDuration() ?? NaN
  const words = useLineWords(dramaId, active, wordsVersion)
  const textLang = useTitleTextLang()
  const wordEls = useRef<(HTMLDivElement | null)[]>([])

  // Re-centre when another line becomes active, not when its times change.
  const activeId = active?.id ?? null
  const centred = useRef<number | null>(null)
  useEffect(() => {
    if (!active || centred.current === active.id) return
    centred.current = active.id
    setView((v) => viewForLine(active, v.span, duration()))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeId])

  const seenFocus = useRef(focusGap?.seq ?? 0)
  useEffect(() => {
    if (!focusGap || focusGap.seq === seenFocus.current) return
    seenFocus.current = focusGap.seq
    const { start, end } = focusGap.gap
    setView((v) => viewAround((start + end) / 2, Math.max(v.span, (end - start) * 1.5), duration()))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusGap])

  useEffect(() => {
    const el = box.current
    if (!el) return
    setWidth(Math.round(el.clientWidth))
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => setWidth(Math.round(el.clientWidth)))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  // Peaks for the window; a quick pan or zoom only fetches where it comes to rest.
  useEffect(() => {
    if (width <= 0) return
    const buckets = bucketsFor(width)
    const start = round3(view.start)
    const end = round3(view.start + view.span)
    const key = `${start}:${end}:${buckets}`
    const hit = cache.current.get(key)
    if (hit) {
      setPeaks(hit)
      setUnavailable(false)
      return
    }
    const ctl = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    // A 429 means the server is still on an earlier window: keep what is
    // drawn and ask again shortly instead of showing an error.
    const fetchWindow = (retries: number) => {
      getPeaks(dramaId, start, end, buckets, ctl.signal).then(
        (r) => {
          if (ctl.signal.aborted) return
          if (cache.current.size >= PEAK_CACHE) cache.current.delete(cache.current.keys().next().value as string)
          cache.current.set(key, r.peaks)
          setPeaks(r.peaks)
          setUnavailable(false)
        },
        (e) => {
          if (ctl.signal.aborted) return
          if (hasStatus(e, 429) && retries > 0) {
            timer = setTimeout(() => fetchWindow(retries - 1), BUSY_RETRY_MS)
            return
          }
          // A decode can outlive the retry budget (aborting a request doesn't
          // stop it on the server), so a spent 429 budget is not a failure.
          if (hasStatus(e, 429)) return
          setPeaks(null)
          setUnavailable(true)
        },
      )
    }
    timer = setTimeout(() => fetchWindow(BUSY_RETRIES), 150)
    return () => {
      ctl.abort()
      clearTimeout(timer)
    }
  }, [dramaId, view, width])

  useEffect(() => {
    const c = canvas.current
    if (!c || width <= 0) return
    const dpr = window.devicePixelRatio || 1
    c.width = Math.round(width * dpr)
    c.height = Math.round(HEIGHT * dpr)
    const ctx = c.getContext('2d')
    if (!ctx) return
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx.clearRect(0, 0, width, HEIGHT)
    const style = getComputedStyle(c)
    ctx.fillStyle = style.getPropertyValue('--muted').trim() || '#888'
    const cols = peakColumns(peaks ?? [], width)
    for (let x = 0; x < width; x += 1) {
      const h = Math.max(1, cols[x] * (HEIGHT - 4))
      ctx.fillRect(x, (HEIGHT - h) / 2, 1, h)
    }
  }, [peaks, width])

  // The playhead is moved straight on its element every frame: re-rendering
  // the lines panel four times a second just to slide a line would be heavy.
  // The spoken word is lit the same way.
  useEffect(() => {
    const els = wordEls.current
    let raf = 0
    let lit = -1
    // The element, not its index: a refetch can move a kept word to another index.
    let litEl: HTMLElement | null = null
    const tick = () => {
      const el = head.current
      const t = player.current?.getTime()
      if (el && t !== undefined && width > 0) {
        const x = timeToX(t, view, width)
        el.style.display = x >= 0 && x <= width ? 'block' : 'none'
        el.style.transform = `translateX(${x}px)`
      }
      const now = t === undefined ? -1 : wordAt(words, t)
      if (now !== lit) {
        litEl?.classList.remove('is-current')
        litEl = els[now] ?? null
        litEl?.classList.add('is-current')
        lit = now
      }
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => {
      cancelAnimationFrame(raf)
      litEl?.classList.remove('is-current')
    }
  }, [player, view, width, words])

  const dur = duration()
  const bounds = useMemo(() => (active ? edgeBounds(lines, active, lineCount, dur) : null), [lines, active, lineCount, dur])
  const shown = visibleLines(lines, view)
  const timeAt = (clientX: number) => {
    const r = box.current?.getBoundingClientRect()
    return r && r.width > 0 ? xToTime(clientX - r.left, view, r.width) : 0
  }

  // Held-down arrow keys outrun the save round trip: the newest value waits
  // for the one in flight, and `held` is where the next press builds on.
  const wanted = useRef<{ id: number; edge: Edge; value: number } | null>(null)
  const held = useRef<Partial<Record<Edge, number>>>({})
  // A save queued for the previous line would go out under its id and be refused.
  useEffect(() => {
    wanted.current = null
    held.current = {}
  }, [activeId])
  const commit = async (edge: Edge, value: number) => {
    if (!active) return
    held.current[edge] = value
    wanted.current = { id: active.id, edge, value }
    if (busy.current) return
    busy.current = true
    setMessage(null)
    let ok = true
    while (wanted.current && ok) {
      const w = wanted.current
      wanted.current = null
      // The id is captured with the edit: `active` here is from the render that started the loop.
      ok = await onRetime(w.id, w.edge, w.value)
    }
    busy.current = false
    held.current = {}
    setDrag(null)
    if (!ok) setMessage(RETIME_FAILED)
  }

  const onDown = (edge: Edge) => (e: PointerEvent<HTMLDivElement>) => {
    if (!active || editingActive) {
      if (editingActive) setMessage(EDITING)
      return
    }
    e.stopPropagation()
    e.currentTarget.setPointerCapture?.(e.pointerId)
    setMessage(null)
    setDrag({ edge, t: active[edge], grab: timeAt(e.clientX) - active[edge] })
  }
  const onMove = (edge: Edge) => (e: PointerEvent<HTMLDivElement>) => {
    if (!drag || drag.edge !== edge || !bounds) return
    setDrag({ ...drag, t: clampEdge(snapEdge(timeAt(e.clientX) - drag.grab, shots.cuts, words, view, width, e.altKey), bounds[edge]) })
  }
  const onUp = (edge: Edge) => (e: PointerEvent<HTMLDivElement>) => {
    if (!drag || drag.edge !== edge || !active || !bounds) return
    e.currentTarget.releasePointerCapture?.(e.pointerId)
    const t = clampEdge(snapEdge(timeAt(e.clientX) - drag.grab, shots.cuts, words, view, width, e.altKey), bounds[edge])
    if (Math.abs(t - active[edge]) < 0.005) setDrag(null)
    else {
      setDrag({ ...drag, t })
      void commit(edge, t)
    }
  }
  const onKey = (edge: Edge) => (e: KeyboardEvent<HTMLDivElement>) => {
    if (!active || !bounds) return
    if (e.key === 'Escape' && drag) {
      setDrag(null)
      return
    }
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return
    e.preventDefault()
    if (editingActive) {
      setMessage(EDITING)
      return
    }
    const step = (e.shiftKey ? 10 : 1) * NUDGE_SECONDS * (e.key === 'ArrowLeft' ? -1 : 1)
    const base = held.current[edge] ?? active[edge]
    const t = clampEdge(base + step, bounds[edge])
    if (t !== base) void commit(edge, t)
  }

  // "," and "." step the playhead to the previous and next found cut; the
  // window follows when the cut is off screen.
  useShortcut((combo, { inText, event }) => {
    if ((combo !== ',' && combo !== '.') || inText || shots.cuts.length === 0 || document.querySelector('dialog[open]')) return false
    const target = event.target as HTMLElement
    if (target !== document.body && !target.closest?.('.review-line, .review-wave')) return false
    const cut = neighbourCut(shots.cuts, player.current?.getTime() ?? 0, combo === '.' ? 1 : -1)
    if (cut === null) return false
    player.current?.seek(cut)
    setView((v) => (cut >= v.start && cut <= v.start + v.span ? v : viewAround(cut, v.span, duration())))
    return true
  })

  const seek = (e: PointerEvent<HTMLDivElement>) => player.current?.seek(timeAt(e.clientX))
  const splitAtWord = () => {
    if (!active || !onSplitAtWord) return
    const k = nearestWordCut(words, player.current?.getTime() ?? active.start)
    if (k === null) return
    const at = words[k].start
    onSplitAtWord(active.id, words[k].char_start, at > active.start && at < active.end ? at : null)
  }
  const zoom = (f: number) => setView((v) => zoomView(v, f, duration()))
  const pan = (dir: number) => setView((v) => panView(v, (dir * v.span) / 2, duration()))

  const edgeTime = (edge: Edge) => (drag?.edge === edge ? drag.t : active ? active[edge] : 0)
  const shownStart = active ? edgeTime('start') : 0
  const shownEnd = active ? edgeTime('end') : 0

  return (
    <div className="review-wave" role="group" aria-label="Waveform">
      <div className="review-wave-tools">
        <button type="button" className={buttonClass('ghost', 'sm', 'review-wave-icon')} aria-label="Earlier" title="Earlier" onClick={() => pan(-1)}>‹</button>
        <button type="button" className={buttonClass('ghost', 'sm', 'review-wave-icon')} aria-label="Later" title="Later" onClick={() => pan(1)}>›</button>
        <button type="button" className={buttonClass('ghost', 'sm', 'review-wave-icon')} aria-label="Zoom out" title="Zoom out" disabled={view.span >= clampSpan(Infinity)} onClick={() => zoom(2)}>−</button>
        <button type="button" className={buttonClass('ghost', 'sm', 'review-wave-icon')} aria-label="Zoom in" title="Zoom in" disabled={view.span <= clampSpan(0)} onClick={() => zoom(0.5)}>+</button>
        {hasVideo && (active && bounds ? (
          <FrameTimingButton dramaId={dramaId} active={active} bounds={bounds} cuts={shots.cuts} onCommit={(edge, v) => void commit(edge, v)} error={message} />
        ) : (
          <button type="button" className={buttonClass('ghost', 'sm')} disabled>Frame timing</button>
        ))}
        <span className="muted review-wave-range" data-testid="wave-range">
          {formatTime(view.start)} – {formatTime(view.start + view.span)}
        </span>
        <RowMenu label="Waveform tools" className="review-wave-more">
          {(close) => (
            <>
              <button type="button" className={buttonClass('ghost', 'sm')} disabled={!active}
                      onClick={() => {
                        if (active) setView(viewForLine(active, view.span, dur))
                        close()
                      }}>
                Centre on line{active ? ` #${lineNumber(active.idx)}` : ''}
              </button>
              <button type="button" className={buttonClass('ghost', 'sm')} disabled={shots.busy}
                      onClick={() => {
                        void shots.find(view)
                        close()
                      }} data-testid="wave-find-shots">
                Find shot changes
              </button>
              {onSplitAtWord && (
                <button
                  type="button"
                  className={buttonClass('ghost', 'sm')}
                  disabled={words.length < 2}
                  title={words.length < 2 ? 'This line has no word timings for its current text.' : 'Split the line before the word nearest the playhead'}
                  onClick={() => {
                    splitAtWord()
                    close()
                  }}
                  data-testid="wave-split-word"
                >
                  Split at word
                </button>
              )}
            </>
          )}
        </RowMenu>
      </div>
      <WordLane words={words} view={view} width={width} lang={textLang} els={wordEls} onPointerDown={seek} />
      <div className="review-wave-box" ref={box} style={{ height: HEIGHT }} onPointerDown={seek} data-testid="wave-box">
        <canvas ref={canvas} className="review-wave-canvas" style={{ width: '100%', height: HEIGHT }} aria-hidden="true" />
        {shown.map((l) => {
          const isActive = l.id === activeId
          const s = isActive ? shownStart : l.start
          const e = isActive ? shownEnd : l.end
          const cueWidth = Math.max(1, timeToX(e, view, width) - timeToX(s, view, width))
          const name = `#${lineNumber(l.idx)}`
          return (
            <div
              key={l.id}
              className={isActive ? 'review-wave-cue is-active' : 'review-wave-cue'}
              data-testid={isActive ? 'wave-cue-active' : 'wave-cue'}
              title={`Line ${name}: ${formatTime(s)} – ${formatTime(e)}`}
              style={{ left: timeToX(s, view, width), width: cueWidth }}
            >
              {labelFits(name, cueWidth) && <span className="review-wave-cue-label">{name}</span>}
            </div>
          )
        })}
        {shots.cuts.filter((c) => c >= view.start && c <= view.start + view.span).map((c) => (
          <div key={c} className="review-wave-cut" data-testid="wave-cut" style={{ left: timeToX(c, view, width) }} />
        ))}
        {gapsInView(gaps, view).map((g) => {
          const left = timeToX(Math.max(g.start, view.start), view, width)
          const right = timeToX(Math.min(g.end, view.start + view.span), view, width)
          const wide = right - left >= GAP_WIDE_PX
          const text = gapText(g)
          return (
            <div key={`${g.start}-${g.end}`} className="review-wave-gap" data-testid="wave-gap" title={`${text}: ${gapLabel(g)}`} style={{ left, width: Math.max(1, right - left) }}>
              {labelFits(text, right - left) && <span className="review-wave-gap-text" data-testid="wave-gap-text">{text}</span>}
              <button
                type="button"
                className="review-wave-gap-btn"
                data-testid="wave-gap-button"
                disabled={!!gapBlocked || !onTranscribeGap}
                title={gapBlocked ?? `Add lines for this stretch and transcribe them: ${gapLabel(g)}`}
                aria-label={`Transcribe this gap ${gapLabel(g)}`}
                onPointerDown={(e) => e.stopPropagation()}
                onClick={() => onTranscribeGap?.(g)}
              >
                {wide ? 'Transcribe this gap' : '＋'}
              </button>
            </div>
          )
        })}
        {active && bounds && (['start', 'end'] as const).map((edge) => {
          const t = edgeTime(edge)
          return (
            <div
              key={edge}
              role="slider"
              tabIndex={0}
              className={drag?.edge === edge ? 'review-wave-handle is-dragging' : 'review-wave-handle'}
              data-testid={`wave-handle-${edge}`}
              data-edge={edge}
              aria-label={`Line #${lineNumber(active.idx)} ${edge}`}
              aria-orientation="horizontal"
              aria-valuemin={round3(bounds[edge].min)}
              aria-valuemax={round3(bounds[edge].max)}
              aria-valuenow={t}
              aria-valuetext={formatTime(t)}
              style={{ left: timeToX(t, view, width) }}
              onPointerDown={onDown(edge)}
              onPointerMove={onMove(edge)}
              onPointerUp={onUp(edge)}
              onPointerCancel={() => setDrag(null)}
              onKeyDown={onKey(edge)}
            />
          )
        })}
        <div className="review-wave-head" ref={head} data-testid="wave-playhead" />
        {unavailable && <p className="review-wave-note muted">{UNAVAILABLE}</p>}
      </div>
      {gapBlocked && gapsInView(gaps, view).length > 0 && (
        <p className="muted" data-testid="wave-gap-note">{gapBlocked}</p>
      )}
      {(message ?? shots.error) && (
        <p className="error" role="alert">
          {message ?? shots.error}
        </p>
      )}
    </div>
  )
}

// The active line's words over the loudness, lit as they are spoken (the playhead loop in Waveform sets is-current).
function WordLane({ words, view, width, lang, els, onPointerDown }: {
  words: LineWord[]
  view: View
  width: number
  lang: string | undefined
  els: RefObject<(HTMLDivElement | null)[]>
  onPointerDown: (e: PointerEvent<HTMLDivElement>) => void
}) {
  return (
    <div className="review-wave-words" style={{ height: WORD_LANE }} onPointerDown={onPointerDown} data-testid="wave-words">
      {words.map((w, i) => {
        const left = timeToX(w.start, view, width)
        const wordWidth = Math.max(1, timeToX(w.end, view, width) - left)
        return (
          <div
            key={`${w.char_start}-${w.start}`}
            ref={(el) => {
              els.current[i] = el
            }}
            className="review-wave-word"
            lang={lang}
            data-testid="wave-word"
            title={`${w.text}: ${formatTime(w.start)} – ${formatTime(w.end)}`}
            style={{ left, width: wordWidth }}
          >
            {labelFits(w.text, wordWidth) && <span className="review-wave-word-label">{w.text}</span>}
          </div>
        )
      })}
    </div>
  )
}
