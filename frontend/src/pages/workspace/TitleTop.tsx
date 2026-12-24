/** The top of the step pages an audio or video title's own page links to: the header with the title's controls, the step links and the one main button. */
// The title's other controls sit behind More, and on a phone the steps also fold behind one "Step N of 4" button, so the page's own content starts high.
import { useId, useRef, useState, type ReactNode } from 'react'

import { nameLang } from '../../hanScript'
import { openDramaFolder } from '../../api/library'
import type { DramaDetail } from '../../api/types'
import { ButtonLink } from '../../components/Button'
import { OpenFolderButton } from '../../components/OpenFolderButton'
import { buttonClass } from '../../components/uiClasses'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { routeHref } from '../../router'
import { safeHref } from '../discover/discoverFormat'
import { AddSourceLink } from './AddSourceLink'
import { SourceLink } from '../discover/ExternalLink'
import { JobPill } from './JobPill'
import { kindBadgeText } from './titleKind'
import { TitleFlowStart } from './TitleFlowStart'
import { TitleViewSwitch } from './TitleViewSwitch'
import { placeText, queueViewText, type QueuePlace, type QueueView } from './stages/review/checkQueueModel'
import { checkActionLabel, focusStep, mainInStepsPanel, mainLinksHere, stepLinks, stepPlace, titleSteps, type StepInput, type StepKey } from './stepModel'
import type { TitleView } from './titleView'
import './titleTop.css'

// The same width as Review's phone layout, so the header and the check queue change together.
export const TITLE_TOP_PHONE = '(max-width: 640px)'

export interface TitleProgressInput extends StepInput {
  /** Once the one-button flow has started it keeps its button, so its progress text stays. */
  flowOn: boolean
  onFlowProgress: () => void
  /** The first line count failed to load, so none will arrive and no button place is held for it. */
  countFailed?: boolean
}

// Words opens the Media stage's Transcribe tab once there is something to transcribe, its Add tab before.
export const stepHrefs = (id: number, input: StepInput): Record<StepKey, string> => {
  const href = (stage: string, tab?: 'add' | 'transcribe') => routeHref({ name: 'drama', id, stage, ...(tab ? { tab } : {}) })
  const words = input.audioReady || (input.lineCount ?? 0) > 0 ? href('source', 'transcribe') : href('source', 'add')
  return { words, english: href('translate'), checked: href('review'), jellyfin: href('export') }
}

/**
 * The current step's action. Where the lines are on the page, the Check button opens the queue there instead of linking to
 * Review. `secondary` draws it as a plain button, for the title page's head, which leads with Watch with English once there
 * is English.
 */
export function TitleMainAction({ id, progress, onCheck, secondary = false }: {
  id: number
  progress: TitleProgressInput
  onCheck?: () => void
  secondary?: boolean
}) {
  const { flowOn, onFlowProgress, ...input } = progress
  // The run writes the lines it then goes on from, so it keeps its button and progress text while the steps move on.
  if (flowOn) return <TitleFlowStart id={id} onProgress={onFlowProgress} />
  const current = titleSteps(input).find((s) => s.state === 'current')
  const variant = secondary ? 'secondary' : 'primary'
  if (!current) return null
  const to = stepHrefs(id, input)
  const left = (input.lineCount ?? 0) - input.translatedCount
  switch (current.key) {
    case 'words':
      // With audio attached one button transcribes, finds glossary names and stops at the glossary review.
      return input.audioReady
        ? <TitleFlowStart id={id} onProgress={onFlowProgress} />
        : <ButtonLink variant={variant} href={to.words}>Add media</ButtonLink>
    case 'english':
      return <ButtonLink variant={variant} href={to.english}>{left > 0 ? `Translate ${left} ${left === 1 ? 'line' : 'lines'}` : 'Translate'}</ButtonLink>
    case 'checked': {
      const label = checkActionLabel(input.riskCount ?? null) ?? 'Check the lines'
      return onCheck
        ? <button type="button" className={buttonClass(variant)} onClick={onCheck}>{label}</button>
        : <ButtonLink variant={variant} href={to.checked}>{label}</ButtonLink>
    }
    case 'jellyfin':
      return <ButtonLink variant={variant} href={to.jellyfin}>Export</ButtonLink>
  }
}

/** The title's own sound or video with its English following it (the Watch page, where its share link also lives). */
export function WatchButton({ id }: { id: number }) {
  return (
    <ButtonLink variant="primary" href={routeHref({ name: 'watch', id })} data-testid="watch-english">
      <span aria-hidden="true">▶ </span>Watch with English
    </ButtonLink>
  )
}

export function StepRow({ id, input, openStep }: { id: number; input: StepInput; openStep: StepKey | null }) {
  const to = stepHrefs(id, input)
  return (
    <ol className="title-steps" aria-label="Steps">
      {stepLinks(input, openStep).map((s) => (
        <li key={s.key} className={`title-step is-${s.state}${s.marked ? ' is-marked' : ''}`} aria-current={s.state === 'current' ? 'step' : undefined}>
          <a className="title-step-link" href={to[s.key]} title={s.tip || undefined}>
            <span>
              {s.word && <><span className="title-step-word">{s.word}</span>{' · '}</>}
              {s.name}
              {s.note && `, ${s.note}`}
            </span>
          </a>
        </li>
      ))}
    </ol>
  )
}

interface Props {
  id: number
  drama: DramaDetail
  title: string
  back: { href: string; label: string; text: string }
  /** Review shows the kind of title beside its name; the other stage pages leave it out. */
  badge?: boolean
  onJobFinished: () => void
  onView: (v: TitleView) => void
  progress: TitleProgressInput
  /** The step whose page is open; null when none of the steps' pages is. */
  openStep?: StepKey | null
  onCheck?: () => void
  /** Search pressed: the lines show All and their search box, from this page or from Review. Absent, no Search button. */
  onSearch?: () => void
  /** Where the lines draw the Player button of an audio title, in More's row (More's panel on a phone). */
  playerSlot?: (el: HTMLElement | null) => void
  /** A phone's open card in the check queue, which the steps button says and its progress bar shows; null when there is none. */
  position?: QueuePlace | null
  /** The lines' Need a look row shows the main button instead, so it is never drawn twice. */
  mainElsewhere?: boolean
  /** A phone's lines: the queue or another view, for the steps panel's All lines | Back to the check row; null without the row. */
  queueView?: QueueView | null
  onQueueView?: (to: 'queue' | 'all') => void
}

export function TitleTop({ id, drama, title, back, badge = false, onJobFinished, onView, progress, openStep = null, onCheck, onSearch, playerSlot, position = null, mainElsewhere = false, queueView = null, onQueueView }: Props) {
  const phone = useMediaQuery(TITLE_TOP_PHONE)
  const [moreOpen, setMoreOpen] = useState(false)
  const [foldOpen, setFoldOpen] = useState(false)
  const moreId = useId()
  const moreButton = useRef<HTMLButtonElement>(null)
  const foldButton = useRef<HTMLButtonElement>(null)
  const foldId = useId()
  const steps = titleSteps(progress)
  const current = steps.find((s) => s.state === 'current')
  const hasLines = (progress.lineCount ?? 0) > 0
  const to = stepHrefs(id, progress)

  const main = <TitleMainAction id={id} progress={progress} onCheck={onCheck} />
  const secondary = (
    <>
      {(progress.audioReady || hasLines) && <ButtonLink href={routeHref({ name: 'drama', id, stage: 'source', tab: 'add' })}>Add media</ButtonLink>}
      {hasLines && <ButtonLink href={routeHref({ name: 'drama', id, stage: 'source', tab: 'transcribe' })}>Redo transcription</ButtonLink>}
      <ButtonLink href={routeHref({ name: 'drama', id, stage: 'translate', tab: 'glossary' })}>Glossary</ButtonLink>
      {hasLines && onSearch && (
        <button type="button" className={buttonClass('secondary')} onClick={() => {
          setFoldOpen(false)
          setMoreOpen(false)
          // Search is inside More's panel, which this press closes. The lines move the focus to their search box once they are on All; until then, and if a draft they cannot save refuses the change, it stays on the button that opened the panel.
          moreButton.current?.focus()
          onSearch()
        }}>Search</button>
      )}
    </>
  )
  const switchView = <TitleViewSwitch view="simple" onChange={onView} />
  // Drawn by the lines (a portal), so it is only there on a page that shows an audio title's lines; display: contents keeps an empty slot from taking a gap.
  const playerButton = <span className="title-top-player" ref={playerSlot} />
  const source = (
    <>
      <OpenFolderButton open={() => openDramaFolder(id)} className="ws-folder" title="Show this title's files on the PC" />
      <SourceLink href={drama.source_url} dramaId={id} className={buttonClass('secondary', 'md', 'ws-source')} />
      {!safeHref(drama.source_url) && (
        <AddSourceLink id={id} />
      )}
    </>
  )
  const focus = focusStep(steps, openStep)
  // On the Check step the phone keeps the main button inside the panel, so the check card stays near the top.
  const mainInPanel = mainInStepsPanel(openStep, progress.riskCount ?? null)
  const mainIsRun = progress.flowOn || (current?.key === 'words' && !!progress.audioReady && progress.lineCount !== null)
  const showMain = !!current && !mainLinksHere(openStep, current.key, mainIsRun)
  // Off the queue the panel's Back to the check already goes there, to the card left open, so the Check button that would open it at its first card is left out.
  const checkBesideBack = !!queueView && !queueView.on && current?.key === 'checked' && !!onCheck && checkActionLabel(progress.riskCount ?? null) !== null
  // Until the line count arrives no step is current, so the main button is missing and would push the page down when it appears. A step's own page shows that button itself, so only a page with no open step holds a place.
  const mainPending = !current && openStep === null && progress.lineCount === null && !progress.countFailed && !progress.flowOn

  return (
    <>
      <header className={phone ? 'workspace-header title-top-header is-phone' : 'workspace-header title-top-header'}>
        <ButtonLink href={back.href} variant="ghost" size="sm" className="ws-back" aria-label={back.label}>
          <span aria-hidden="true">‹</span>
          {/* Not aria-hidden: the visible words must sit inside the accessible name, or voice control and screen readers hear two names. */}
          <span className="ws-back-text">{back.text}</span>
        </ButtonLink>
        <div className="title-top-name">
          <h1 data-testid="drama-title" title={title} lang={nameLang(title, drama)}>{title}</h1>
          {/* A phone's header leaves the kind out: its row is the back arrow, the name and the steps button. */}
          {badge && !phone && <span className="title-top-kind" data-testid="title-kind">{kindBadgeText(drama.media_type, drama.source_language)}</span>}
        </div>
        <JobPill dramaId={id} onFinished={onJobFinished} />
        {phone ? (
          <>
            <button type="button" ref={moreButton} className={buttonClass('secondary', undefined, 'title-top-more')} aria-expanded={moreOpen} aria-controls={moreId} onClick={() => { setFoldOpen(false); setMoreOpen((o) => !o) }}>
              More
            </button>
            <button type="button" ref={foldButton} className={buttonClass('secondary', undefined, 'steps-fold-toggle')} aria-expanded={foldOpen} aria-controls={foldId} onClick={() => { setMoreOpen(false); setFoldOpen((o) => !o) }}>
              <span>{(focus && stepPlace(steps, focus)) ?? 'Steps'}</span>
              {/* A space between them, so the button's name reads "Step 3 of 4 · Checked 1 of 3 to look at" and not "Checked1". */}
              {position && ' '}
              {position && <span className="steps-fold-position" data-testid="queue-position">{placeText(position)}</span>}
            </button>
            {position && (
              <div className="title-top-progress" aria-hidden="true">
                <div className="title-top-progress-fill" style={{ width: `${(position.at / position.total) * 100}%` }} />
              </div>
            )}
          </>
        ) : (
          <div className="title-top-actions">
            {switchView}
            <button type="button" ref={moreButton} className={buttonClass('secondary', undefined, 'title-top-more')} aria-expanded={moreOpen} aria-controls={moreId} onClick={() => setMoreOpen((o) => !o)}>
              More
            </button>
          </div>
        )}
      </header>
      {phone ? (
        <>
          <div id={moreId} className="steps-fold-body" hidden={!moreOpen}>
            <div className="steps-fold-controls">{secondary}</div>
            <div className="steps-fold-controls">
              {source}
              {playerButton}
            </div>
          </div>
          <div id={foldId} className="steps-fold-body" hidden={!foldOpen}>
            <StepRow id={id} input={progress} openStep={openStep} />
            {queueView && onQueueView && (
              <button type="button" className={buttonClass('secondary', undefined, 'steps-fold-view')} onClick={() => {
                setFoldOpen(false)
                // The panel this press closes held the focus; it goes back to the button that opened it, not to the lines' search box.
                foldButton.current?.focus()
                onQueueView(queueView.on ? 'all' : 'queue')
              }}>{queueViewText(queueView)}</button>
            )}
            {showMain && mainInPanel && !checkBesideBack && <TitleMainRow>{main}</TitleMainRow>}
            <div className="steps-fold-controls">{switchView}</div>
          </div>
          {showMain && !mainInPanel && <TitleMainRow>{main}</TitleMainRow>}
          {mainPending && !mainInPanel && <TitleMainRow pending />}
        </>
      ) : (
        <>
          <div id={moreId} className="title-top-more-row" hidden={!moreOpen}>
            {secondary}
            {source}
            {playerButton}
          </div>
          <StepRow id={id} input={progress} openStep={openStep} />
          {showMain && !mainElsewhere && <TitleMainRow>{main}</TitleMainRow>}
          {mainPending && !mainElsewhere && <TitleMainRow pending />}
        </>
      )}
    </>
  )
}

function TitleMainRow({ children, pending = false }: { children?: ReactNode; pending?: boolean }) {
  return <div className={pending ? 'title-main-row is-pending' : 'title-main-row'} aria-hidden={pending || undefined} data-testid={pending ? 'title-main-pending' : undefined}>{children}</div>
}
