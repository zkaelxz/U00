/*
 * The watching view of a Live session: the stream chips when two run, the
 * picture, the lines (or the chat) in a box that fills the height, and Stop.
 * Kept apart from the form in pages/Live.tsx, which hides itself while a
 * session runs.
 */
import { useEffect, useRef, useState } from 'react'

import { EXTEND_OFFER_SECONDS, describeLiveError, extendLabel, extendLive, feedCues, isActive, lagLine, spendLine, statusLine, statusTone } from '../../api/live'
import { buttonClass } from '../../components/uiClasses'
import { cancelsAnyJob, useSession } from '../../hooks/useSession'
import { useHolds } from '../../hooks/useHolds'
import { usePersistedState } from '../../hooks/usePersistedState'
import { canPopOut, popOut, setLiveWatching } from '../../phoneShell'
import { DelayedPlayer } from './DelayedPlayer'
import { DEFAULT_DELAY, autoDelay, canDelay, sessionStream, steadyDelay } from './embedLogic'
import { LinesPane } from './LinesPane'
import { LiveCaptions } from './LiveCaptions'
import { LiveChatSection } from './LiveChat'
import { canSpeak } from './newestLine'
import { NameFix } from './NameFix'
import { SaveSession } from './SaveSession'
import { StreamEmbed } from './StreamEmbed'
import { isMetered, videoHeldBack } from '../comic/lowData'
import { TvBar } from './TvBar'
import type { TvSplit, TvTextSize } from './tvSize'
import { useTvMode } from './useTvMode'
import { ViewingOptions, type TextSize } from './ViewingOptions'
import { chipLabels, useRunningSessions } from './useRunningSessions'
import type { Session } from './useLiveSession'

type Props = {
  session: Session
  stopping: false | 'finishing' | 'now'
  joined: boolean
  onStop: () => void
  onClear: () => void
  onSwitch: (id: string) => void
  /** Player-and-lines-only view: the status, options and save controls are folded away while the session runs. */
  focus: boolean
  onFocus: (v: boolean) => void
  /** The form's language and chunk length, for a session whose status has not arrived yet. */
  language: string
  segmentSeconds: number
}

export function LiveWatch({ session, stopping, joined, onStop, onClear, onSwitch, focus, onFocus, language, segmentSeconds }: Props) {
  const holdsPlayer = useHolds('live.delayed_player')
  const status = session.status?.status ?? 'queued'
  const active = isActive(status)
  const running = useRunningSessions(session.id, cancelsAnyJob(useSession()))
  const [storedShowVideo, setShowVideo] = usePersistedState<boolean>('live.showVideo', true)
  const [dataSaver, setDataSaver] = usePersistedState<boolean>('live.dataSaver', true)
  // Asking for the picture while it is held back lasts until the page is reloaded, so the saved choice stays as it was.
  const [forced, setForced] = useState(false)
  const held = videoHeldBack(dataSaver, isMetered(), forced)
  const root = useRef<HTMLDivElement>(null)
  const tv = useTvMode(root, !active)
  // TV mode's own "No video" leaves the saved Show video choice alone, so normal viewing comes back as it was.
  const showVideo = storedShowVideo && !held && !(tv.on && tv.video === 'off')
  const [captionsOn, setCaptionsOn] = usePersistedState<boolean>('live.captions', true)
  const [videoDelay, setVideoDelay] = usePersistedState<number>('live.videoDelay', DEFAULT_DELAY)
  const [captionHold, setCaptionHold] = usePersistedState<number>('live.captionHold', 0)
  const [delayAuto, setDelayAuto] = usePersistedState<boolean>('live.videoDelayAuto', true)
  const [textSize, setTextSize] = usePersistedState<TextSize>('live.textSize', 'm')
  const [tvSplit, setTvSplit] = usePersistedState<TvSplit>('live.tvSplit', 'wide')
  const [tvTextSize, setTvTextSize] = usePersistedState<TvTextSize>('live.tvTextSize', 'l')
  const [showOriginal, setShowOriginal] = usePersistedState<boolean>('live.showOriginal', true)
  const [speak, setSpeak] = usePersistedState<boolean>('live.speak', false)
  const [tab, setTab] = useState<'lines' | 'chat'>('lines')
  const [extending, setExtending] = useState(false)
  const [extendError, setExtendError] = useState<string | null>(null)
  // The status after a press arrives with the next push; until then the press's own answer hides the offer.
  const [extendedFor, setExtendedFor] = useState<string | null>(null)

  // The picture exists only while the session runs and Stop has not been
  // pressed: leaving it mounted would keep the stream's audio playing.
  // What the running session records, not the form. Its files are served to accounts with the Delayed Live player right.
  // A player that stopped with a stream break and could not start again gives way to the site's embed.
  const ownPlayer = session.status?.delayed_player === true && session.status.player_stopped !== true && holdsPlayer
  const videoLive = status === 'running' && !stopping && (!!session.url || !!session.status?.stream || ownPlayer)
  const streamRef = videoLive ? sessionStream(session.url, session.status?.stream) : null
  const [feed, total] = [feedCues(session.cues), session.next ?? 0]
  const lag = session.status ? lagLine(session.status) : null
  const spend = session.status ? spendLine(session.status) : null

  // Held steady between small changes of the estimate: each change seeks the picture.
  const estimate = autoDelay(session.status?.segment_seconds || segmentSeconds,
    session.status?.processing_seconds ?? 0, (session.status?.chunks_measured ?? 0) > 0)
  const [autoValue, setAutoValue] = useState<number | null>(null)
  // A new session's estimate starts from its own chunks, not the last session's.
  const [valueFor, setValueFor] = useState(session.id)
  if (valueFor !== session.id) {
    setValueFor(session.id)
    setAutoValue(null)
  }
  const steadyValue = steadyDelay(valueFor === session.id ? autoValue : null, estimate)
  if (steadyValue !== autoValue) setAutoValue(steadyValue)
  // What the player reports it really runs behind live; the chat panel waits that long.
  const [pictureDelay, setPictureDelay] = useState(0)
  // The embedded player said the stream has no rewind buffer, so a delay setting would do nothing.
  const [cannotDelay, setCannotDelay] = useState(false)
  // The delayed player always sets its own delay: a hand-set one that is too short puts captions ahead of the picture.
  const autoOn = delayAuto || ownPlayer
  const delay = autoOn ? (autoValue ?? estimate) : videoDelay
  const lang = session.status?.source_language ?? language
  const hasChat = session.status?.chat === true
  const captions = captionsOn
    ? (d: number) => <LiveCaptions key={session.id} cues={session.cues} delay={d} chunkSeconds={session.status?.segment_seconds} />
    : undefined
  const labels = chipLabels(running)
  const pictureShown = videoLive && (!!streamRef || ownPlayer) && showVideo
  // Whether TV mode has a picture to place: the choice stays offered while it is off, but not when none could ever show.
  const tvPicture = videoLive && (!!streamRef || ownPlayer) && storedShowVideo && !held
  // The phone app floats the picture (with its captions) when you leave it, so Live keeps playing over other apps.
  useEffect(() => {
    setLiveWatching(pictureShown)
    return () => setLiveWatching(false)
  }, [pictureShown])

  const delayable = (streamRef || ownPlayer) && showVideo && (ownPlayer || (streamRef && canDelay(streamRef)))
  // Beside the picture when there is one; above the lines otherwise, so the text options never depend on a video.
  const options = (
    <ViewingOptions textSize={textSize} onTextSize={setTextSize} showOriginal={showOriginal} onShowOriginal={setShowOriginal}
      speak={canSpeak() ? { on: speak, onChange: setSpeak } : null}
      captionsOn={captionsOn} onCaptions={setCaptionsOn} showVideo={showVideo} onShowVideo={(v) => (v && held ? setForced(true) : setShowVideo(v))} dataSaver={dataSaver} onDataSaver={setDataSaver} hasPicture={videoLive} onTv={tv.enter}
      onFloat={pictureShown && canPopOut() ? popOut : null}
      delay={delayable ? {
        blocked: cannotDelay && !ownPlayer, hold: captionHold, onHold: setCaptionHold, seconds: delay, auto: autoOn, always: ownPlayer, manual: videoDelay,
        onSlide: (v) => { setDelayAuto(false); setVideoDelay(v) }, onAuto: setDelayAuto,
      } : null} />
  )

  // Under the picture when there is one, else above the lines: a bar pinned to the bottom covered the last lines.
  // Focus only applies while the session runs; a stopped session shows everything again (Save, Clear lines).
  // A warning (reconnecting, lines left untranslated) keeps the status, lag and notes on screen; routine ones fold away.
  const calm = !session.status || (statusTone(session.status) === 'muted' && !/untranslated/.test(lag ?? ''))
  const focused = focus && active && !tv.on && calm
  if (extendedFor === session.id && (session.status?.time_left_seconds ?? 0) >= EXTEND_OFFER_SECONDS) setExtendedFor(null)
  const extend = !stopping && extendedFor !== session.id && session.status ? extendLabel(session.status) : null
  const addTime = () => {
    setExtending(true)
    setExtendError(null)
    extendLive(session.id).then(() => setExtendedFor(session.id), (err: unknown) => setExtendError(describeLiveError(err)))
      .finally(() => setExtending(false))
  }
  const stopBar = active && !tv.on && (
    <div className="live-stopbar">
      <button type="button" className={buttonClass('secondary')} onClick={onStop} disabled={stopping === 'now'} aria-busy={stopping === 'now' || undefined}>
        {stopping === 'finishing' ? 'Stop now' : stopping ? 'Stopping…' : joined ? 'Leave' : status === 'queued' ? 'Cancel' : 'Stop'}
      </button>
      <button type="button" className={buttonClass('secondary')} data-testid="live-focus-toggle" onClick={() => onFocus(!focus)}>
        {focus ? 'Show controls' : 'Hide controls'}
      </button>
      {extend && (
        <button type="button" className={buttonClass('secondary')} data-testid="live-extend" onClick={addTime} disabled={extending} aria-busy={extending || undefined}>
          {extend}
        </button>
      )}
    </div>
  )

  return (
    <div ref={root} className={videoLive ? 'live-watch has-video' : 'live-watch'} data-running={active || undefined}
      data-tv={tv.on ? (tvPicture ? tv.video : 'off') : undefined} data-tv-bar={tv.on && tv.barShown ? '' : undefined} data-tv-split={tv.on ? tvSplit : undefined}>
      {tv.on && <TvBar shown={tv.barShown} hasPicture={tvPicture} video={tv.video} onVideo={tv.setVideo} showOriginal={showOriginal} onShowOriginal={setShowOriginal} split={tvSplit} onSplit={setTvSplit} textSize={tvTextSize} onTextSize={setTvTextSize} onExit={tv.exit} onHide={active ? tv.hideBar : undefined} />}
      {tv.on && !tv.barShown && <button type="button" className="live-tv-menu" aria-label="TV mode menu" onClick={tv.showBar}>Menu</button>}
      {running.length > 1 && !tv.on && !focused && (
        <div className="live-chips" role="tablist" aria-label="Running streams">
          {running.map((s, i) => (
            <button key={s.session_id} type="button" role="tab" aria-selected={s.session_id === session.id}
              onClick={() => s.session_id !== session.id && onSwitch(s.session_id)}>
              <span className="live-chip-dot" aria-hidden="true" />{labels[i]}
            </button>
          ))}
        </div>
      )}
      {videoLive && !(tv.on && !pictureShown) && (
        <div className="card live-video" role="group" aria-label="Stream video">
          {!streamRef && !ownPlayer && <p className="muted">This site can't be shown here; the lines still work.</p>}
          {(streamRef || ownPlayer) && showVideo && (
            ownPlayer
              ? <DelayedPlayer sessionId={session.id} ready={session.status?.player_ready === true} delay={delay} onPictureDelay={setPictureDelay} captions={captions} />
              : streamRef && <StreamEmbed stream={streamRef} delay={delay} onPictureDelay={setPictureDelay} onCannotDelay={setCannotDelay} captionHold={captionHold} captions={captions} />
          )}
          {stopBar}
          {!tv.on && !focused && options}
        </div>
      )}
      {!(videoLive && !(tv.on && !pictureShown)) && stopBar}
      <div className="live-feed">
        {/* The status line is announced, and LinesPane announces the newest English only: the list changes every chunk. */}
        <p className={session.status ? statusTone(session.status) : 'muted'} data-testid="live-status" role="status" hidden={focused}>
          {session.status ? statusLine(session.status, total) : 'Connecting…'}
        </p>
        {extendError && <p className="error" role="alert">{extendError}</p>}
        {lag && !focused && <p className="muted" data-testid="live-lag">{lag}</p>}
        {spend && !focused && <p className="muted" data-testid="live-spend">{spend}</p>}
        {!focused && !!session.status?.notes?.length && (
          <ul className="muted live-notes" data-testid="live-notes" aria-label="Live events">
            {session.status.notes.map((n, i) => <li key={`${i}-${n}`}>{n}</li>)}
          </ul>
        )}
        {!videoLive && !tv.on && !focused && options}
        {active && status === 'running' && !feed.length && <p className="muted">Waiting for the first chunk…</p>}
        {status === 'running' && !stopping && !tv.on && session.status?.can_fix_names && (
          <NameFix sessionId={session.id} fixes={session.status.name_fixes ?? []} hasGlossary={session.status.has_glossary === true} lang={lang} />
        )}
        {hasChat && !tv.on && (
          <div className="live-tabs" role="tablist" aria-label="Show">
            {(['lines', 'chat'] as const).map((t) => (
              <button key={t} type="button" role="tab" aria-selected={tab === t} onClick={() => setTab(t)}>{t === 'lines' ? 'Lines' : 'Chat'}</button>
            ))}
          </div>
        )}
        <div className="live-pane" hidden={hasChat && tab === 'chat' && !tv.on}>
          {feed.length > 0 && <LinesPane cues={feed} total={total} lang={lang} waiting={active} size={tv.on ? 'xl' : textSize} tvSize={tv.on ? tvTextSize : undefined} showOriginal={showOriginal} speak={speak && canSpeak()} />}
          {total > feed.length && <p className="muted">Showing the newest {feed.length} of {total} lines.</p>}
        </div>
        {/* Mounted while hidden: the chat keeps reading, and its messages keep their timing. */}
        {hasChat && (
          <div className="live-pane" hidden={tab !== 'chat' || tv.on}>
            <LiveChatSection sessionId={session.id} running={active} language={lang} delay={showVideo && (streamRef || ownPlayer) ? pictureDelay : 0} />
          </div>
        )}
        {total > 0 && !tv.on && !focused && <SaveSession cues={session.cues} />}
        {!active && total > 0 && !tv.on && <button type="button" className={buttonClass('secondary')} data-testid="live-clear-lines" onClick={onClear}>Clear lines</button>}
      </div>
    </div>
  )
}
