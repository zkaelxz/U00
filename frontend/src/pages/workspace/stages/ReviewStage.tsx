import { useCallback, useEffect, useRef, useState } from 'react'

import type { PlayerMediaKind } from '../../../api/media'
import { getMediaStatus } from '../../../api/workspace'
import { readSectionOpen, writeSectionOpen } from '../../../components/sectionStorage'
import { useRoute } from '../../../router'
import { useStage } from '../StageContext'
import { AiExtrasBurnPreview } from './review/AiExtrasBurnPreview'
import { AiExtrasCleanup } from './review/AiExtrasCleanup'
import { AiExtrasMerge } from './review/AiExtrasMerge'
import { AiExtrasSenseVoice } from './review/AiExtrasSenseVoice'
import { AiExtrasStyle } from './review/AiExtrasStyle'
import { CompareTranscription } from './review/CompareTranscription'
import { FindReplaceCard } from './review/FindReplacePanel'
import { RetimeLines } from './review/RetimeLines'
import { RetranslateSelected } from './review/RetranslateSelected'
import { ThreeRunReview } from './review/ThreeRunReview'
import { RetranscribeLines, type RetranscribeRequest } from './review/RetranscribeLines'
import { LinesPanel } from './review/LinesPanel'
import { LineSelectionProvider } from './review/LineSelectionContext'
import { RecordsPanel } from './review/RecordsPanel'
import { ReviewChecks } from './review/ReviewChecks'
import { MarkEpisodeReviewed } from './review/MarkEpisodeReviewed'
import { ReviewFlags } from './review/ReviewFlags'
import { ReviewJobsPanel } from './review/ReviewJobsPanel'
import { ReviewTools } from './review/ReviewTools'
import { VoiceClonePanel } from './VoiceClonePanel'
import type { ReviewTool } from './review/reviewToolsTabs'
import { ResplitLines } from './review/ResplitLines'
import { StructureSection } from './review/StructureSection'
import type { LineTarget } from './review/reviewResults'
import { useDramaJobRunning } from './review/useDramaJobRunning'
import { useFitToScreen } from './review/useLinesChrome'
import './review/review.css'
import { useCancellableEffect } from '../../../hooks/useCancellableEffect'
import { useMediaQuery } from '../../../hooks/useMediaQuery'
import { browserStorage } from '../../../hooks/usePersistedState'

const REPLACE_KEY = 'review.findreplace'

export default function ReviewStage() {
  const { dramaId, drama, refetchDrama, episodes } = useStage()
  // Bumped after any write or finished job; every panel refetches on it.
  const [reloads, setReloads] = useState(0)
  // The header and tab counts come from the shell's workflow progress, which only
  // reloads with the drama; the filter chips come from the lines list. Refreshing
  // both here keeps the three in step after every write.
  const changed = useCallback(() => {
    setReloads((n) => n + 1)
    refetchDrama()
  }, [refetchDrama])
  // A write that splits, merges or replaces lines: ticked ids may no longer be
  // the lines they were, so the selection is dropped.
  const [reshapes, setReshapes] = useState(0)
  const reshaped = useCallback(() => {
    setReshapes((n) => n + 1)
    changed()
  }, [changed])
  const jobRunning = useDramaJobRunning(dramaId, reloads)
  // A job that finished (translation, re-transcribe) rewrote lines the list has not seen yet.
  const wasRunning = useRef(false)
  useEffect(() => {
    if (wasRunning.current && !jobRunning) changed()
    wasRunning.current = jobRunning
  }, [jobRunning, changed])
  // Those three buttons open tools in the panel below, so each also switches to the tool's group.
  const [toolsRequest, setToolsRequest] = useState<{ tool: ReviewTool; seq: number } | null>(null)
  const showTool = useCallback((tool: ReviewTool) => setToolsRequest((r) => ({ tool, seq: (r?.seq ?? 0) + 1 })), [])
  // Bumped by the selection bar's "Compare transcription…": opens the fold and
  // the section and shows the ticked lines there.
  const [compareSignal, setCompareSignal] = useState(0)
  const openCompare = useCallback(() => {
    setCompareSignal((n) => n + 1)
    showTool('compareTranscription')
  }, [showTool])
  // Same for "Re-time with Qwen3 aligner…".
  const [retimeSignal, setRetimeSignal] = useState(0)
  const openRetime = useCallback(() => {
    setRetimeSignal((n) => n + 1)
    showTool('retime')
  }, [showTool])
  // Same for "Re-transcribe selected", the waveform's "Transcribe this gap" and
  // "Add and transcribe": ids start a run on exactly those lines; the last two
  // fill their new blank lines with what was heard.
  const [retranscribeRequest, setRetranscribeRequest] = useState<RetranscribeRequest | null>(null)
  const [handledRetranscribeSeq, setHandledRetranscribeSeq] = useState(0)
  const pendingRetranscribe = retranscribeRequest && retranscribeRequest.seq !== handledRetranscribeSeq ? retranscribeRequest : null
  const openRetranscribe = useCallback(
    (lineIds: number[] | null, fill = false) => {
      setRetranscribeRequest((r) => ({ seq: (r?.seq ?? 0) + 1, lineIds, fill }))
      showTool('retranscribe')
    },
    [showTool],
  )
  // A finished comparison's link (the Jobs page's Review) names Compare transcription, which Simple leaves out of
  // the tools; asking for it like the selection bar does brings it in, so the link does not land without it.
  const route = useRoute()
  const linkedCompare = route.name === 'drama' && route.id === dramaId && route.focus === 'compare'
  // After mount on purpose: ReviewTools ignores a request that already exists when it mounts, so one made during
  // this render would never open the tool.
  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect
    if (linkedCompare) showTool('compareTranscription')
  }, [linkedCompare, showTool])
  // Review's messages point to Records → Line history; their button opens it, also in Simple, which leaves Records out.
  const [historySignal, setHistorySignal] = useState(0)
  const openHistory = useCallback(() => {
    setHistorySignal((n) => n + 1)
    showTool('records')
  }, [showTool])
  // Find and replace over the lines, opened from their toolbar, by H or from its card in the tools.
  const [replace, setReplace] = useState(() => ({ open: readSectionOpen(browserStorage(), REPLACE_KEY, false), ask: 0 }))
  const showReplace = useCallback((open: boolean) => {
    writeSectionOpen(browserStorage(), REPLACE_KEY, open)
    setReplace((r) => ({ open, ask: open ? r.ask + 1 : r.ask }))
  }, [])
  const [lineCount, setLineCount] = useState<number | null>(null)
  // A finding's line link: the editor opens that line (by id where known).
  const [goTo, setGoTo] = useState<{ target: LineTarget; seq: number; resolve: (m: string | null) => void } | null>(null)
  const goToLine = useCallback(
    (target: LineTarget) =>
      new Promise<string | null>((resolve) => setGoTo((g) => ({ target, seq: (g?.seq ?? 0) + 1, resolve }))),
    [],
  )
  const [flaggedCount, setFlaggedCount] = useState<number | null>(null)
  // Whether the check queue has a card open, reported by the line list. Only this flag lives here (not the open line), so
  // moving between cards never redraws the tools: the list fills the This line panel through the dock element.
  const [lineTab, setLineTab] = useState(false)
  const [lineDock, setLineDock] = useState<HTMLDivElement | null>(null)
  // The panel is drawn only while its tab is the one showing; under another tab the card carries what it would say.
  const [lineShown, setLineShown] = useState(false)
  const phone = useMediaQuery('(max-width: 640px)')
  // Not loaded yet counts as no lines: showing the panel first would flash it on a title that has none.
  // A ?tools= link or a running job still opens the panel with no lines.
  const hideTools = !lineCount && !jobRunning && !(route.name === 'drama' && route.id === dramaId && route.tools)
  // A phone's tools are folded at the end of its page of lines: More's first row opens them.
  const [toolsAsk, setToolsAsk] = useState(0)

  // Play from the source video when there is one (its sound plays even while
  // the picture is folded away), else from the audio; no media, no player.
  const [mediaKind, setMediaKind] = useState<PlayerMediaKind | null>(null)
  const [hasAudio, setHasAudio] = useState(false)
  useCancellableEffect((cancelled) => {
    getMediaStatus(dramaId).then(
      (s) => {
        if (cancelled()) return
        setMediaKind(s.has_source_video ? 'video' : s.has_audio ? 'audio' : null)
        setHasAudio(s.has_audio)
      },
      () => !cancelled() && setMediaKind(drama.has_audio ? 'audio' : null),
    )
  }, [dramaId, drama.has_audio])

  const stageRef = useRef<HTMLDivElement>(null)
  const fits = useFitToScreen(stageRef)
  // Wide screens: the source video's card sits at the top of the side column, so the lines keep the whole height beside it.
  const [watchDock, setWatchDock] = useState<HTMLDivElement | null>(null)
  const backToLines = () => {
    const line = stageRef.current?.querySelector<HTMLElement>('.review-line[aria-current="true"]')
    // No line is open while a filter, a search or the finished queue shows none.
    if (!line) return window.scrollTo(0, 0)
    line.scrollIntoView({ block: 'center' })
    line.focus({ preventScroll: true })
  }

  return (
    <LineSelectionProvider titleId={dramaId} reshapes={reshapes}>
    <div className="stage-review" role="region" aria-label="Review" ref={stageRef}>
      <LinesPanel
        dramaId={dramaId}
        reloads={reloads}
        onChanged={changed}
        jobRunning={jobRunning}
        mediaKind={mediaKind}
        hasAudio={hasAudio}
        sourceLanguage={drama.source_language}
        prose={drama.content_mode === 'novel_narration'}
        translationEngine={drama.translation_engine}
        onLineCount={setLineCount}
        onFlaggedCount={setFlaggedCount}
        onCompareSelected={openCompare}
        onRetimeSelected={openRetime}
        onRetranscribeLines={openRetranscribe}
        onOpenHistory={openHistory}
        replace={replace}
        onReplace={showReplace}
        goTo={goTo}
        onOpenTools={phone && !hideTools ? () => setToolsAsk((n) => n + 1) : undefined}
        onLineTab={setLineTab}
        lineDock={lineTab && lineShown ? lineDock : null}
        watchDock={fits ? watchDock ?? false : null}
      />
      <div className="review-watch-slot" ref={setWatchDock} />
      <ReviewChecks
        enabled={!!lineCount}
        dramaId={dramaId}
        reloads={reloads}
        onGoTo={goToLine}
        onChanged={changed}
        jobRunning={jobRunning}
        render={(parts) => (
          <ReviewJobsPanel dramaId={dramaId} reloads={reloads} onChanged={changed} onGoTo={goToLine} flaggedCount={flaggedCount}
            render={(jobs) => hideTools ? null : (
              <ReviewTools
                dramaId={dramaId}
                status={jobs.status}
                request={toolsRequest}
                lineDock={lineTab ? setLineDock : null}
                onLineShown={setLineShown}
                folded={phone}
                openSeq={toolsAsk}
                onBackToLines={backToLines}
                episodes={episodes}
                coverageNotes={parts.coverageCount}
                tools={{
                  checks: jobs.check,
                  flags: !!lineCount && <ReviewFlags onDone={changed} onOpenHistory={openHistory} />,
                  coverage: parts.coverage,
                  compareTranscription: !!lineCount && <CompareTranscription dramaId={dramaId} jobRunning={jobRunning} onChanged={changed} openSignal={compareSignal || undefined} />,
                  audioTags: !!lineCount && <AiExtrasSenseVoice dramaId={dramaId} reloads={reloads} />,
                  findReplace: !!lineCount && <FindReplaceCard onOpen={() => showReplace(true)} />,
                  fixFlagged: jobs.fix,
                  retranslate: !!lineCount && <RetranslateSelected dramaId={dramaId} jobRunning={jobRunning} onChanged={changed} />,
                  threeRun: !!lineCount && <ThreeRunReview dramaId={dramaId} jobRunning={jobRunning} onChanged={changed} />,
                  structure: !!lineCount && <StructureSection dramaId={dramaId} jobRunning={jobRunning} onChanged={reshaped} />,
                  resplit: !!lineCount && <ResplitLines dramaId={dramaId} jobRunning={jobRunning} onChanged={reshaped} />,
                  merge: !!lineCount && <AiExtrasMerge dramaId={dramaId} jobRunning={jobRunning} onChanged={reshaped} />,
                  shorten: !!lineCount && parts.shorten,
                  cleanup: !!lineCount && <AiExtrasCleanup dramaId={dramaId} jobRunning={jobRunning} onChanged={changed} />,
                  retime: !!lineCount && <RetimeLines dramaId={dramaId} jobRunning={jobRunning} onChanged={changed} openSignal={retimeSignal || undefined} />,
                  retranscribe: !!lineCount && <RetranscribeLines dramaId={dramaId} jobRunning={jobRunning} onChanged={changed} request={pendingRetranscribe} onRequestHandled={setHandledRetranscribeSeq} />,
                  voices: <VoiceClonePanel />,
                  records: <RecordsPanel dramaId={dramaId} reloads={reloads} onChanged={changed} onReshaped={reshaped} jobRunning={jobRunning} onGoTo={goToLine} historySignal={historySignal || undefined} />,
                  versionsAndNotes: parts.history,
                  style: !!lineCount && <AiExtrasStyle dramaId={dramaId} reloads={reloads} />,
                  burnPreview: !!lineCount && <AiExtrasBurnPreview dramaId={dramaId} />,
                  markReviewed: !!lineCount && <MarkEpisodeReviewed dramaId={dramaId} jobRunning={jobRunning} onChanged={changed} />,
                }}
              />
            )}
          />
        )}
      />
    </div>
    </LineSelectionProvider>
  )
}
