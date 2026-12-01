import { useCallback, useRef, useState } from 'react'

import { getRawNovel } from '../../../api/novelFiles'
import {
  attachNovelEpub, attachNovelFromSources, attachNovelText, getNovelStatus, startNovelOcr,
} from '../../../api/workspace'
import { ErrorBanner } from '../../../components/ErrorBanner'
import { Field } from '../../../components/Field'
import { humanizeValue } from '../../../components/labels'
import { Section } from '../../../components/Section'
import { buttonClass } from '../../../components/uiClasses'
import { usePcOnly } from '../../../hooks/usePcOnly'
import { useReadiness } from '../../../hooks/useReadiness'
import { NeedsInstall } from '../../readiness/NeedsInstall'
import { ocrBackendNeed } from '../../readiness/needs'
import type { NovelAttachResult, NovelMode, NovelStatus } from '../../../types/workspace'
import { attachNotice, epubRange } from '../preambleForm'
import { checkOcrImages, ocrBackendOptions } from '../sourceForm'
import { routeHref } from '../../../router'
import { useStage } from '../StageContext'
import { LncrawlPanel } from './LncrawlPanel'
import { NovelFilePanel } from './NovelFilePanel'
import { epubSizeProblem } from './novelFile'
import { bumpNovelFiles, useNovelFilesVersion } from './novelFileEvents'
import './preamble.css'
import { useCancellableEffect } from '../../../hooks/useCancellableEffect'

interface Props {
  busy?: boolean
  onOcrStarted?: (jobId: string) => void
  // Bumped by the parent when a job finishes, so the status line reloads.
  reloadKey?: number
  // The drama's media kind: comics lead with image OCR.
  kind?: 'audio' | 'novel' | 'comic'
  // Open by default when this is the first workflow for the drama's media type.
  primary?: boolean
  // Nothing is attached and novel text is not this title's main workflow: one collapsed
  // row, with the raw-novel upload inside it instead of in Transcribe.
  optional?: boolean
}

// OCR backend ids ("manga_ocr") as readable names; the option value stays raw.
const OCR_LABELS: Record<string, string> = { manga_ocr: 'Manga OCR', paddle: 'PaddleOCR', tesseract: 'Tesseract' }
const ocrLabel = (b: string) => OCR_LABELS[b] ?? humanizeValue(b)

export function NovelPanel({ busy = false, onOcrStarted, reloadKey = 0, kind = 'audio', primary = false, optional = false }: Props) {
  const { dramaId, drama, refetchDrama } = useStage()
  const [status, setStatus] = useState<NovelStatus | null>(null)
  const [mode, setMode] = useState<NovelMode>('replace')
  const [text, setText] = useState('')
  const [epub, setEpub] = useState<File | null>(null)
  const epubInput = useRef<HTMLInputElement>(null)
  // The server appends in Append mode, so a second click while the first
  // attach is in flight would store the novel twice.
  const [attaching, setAttaching] = useState(false)
  const inFlight = useRef(false)
  const [fromChapter, setFromChapter] = useState('')
  const [toChapter, setToChapter] = useState('')
  const [error, setError] = useState<unknown>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [reloads, setReloads] = useState(0)
  // Tesseract is a program on the main PC, so a phone or remote browser can't use or configure it.
  const remote = usePcOnly() === 'remote'
  const backends = ocrBackendOptions(drama.source_language).filter((b) => !(remote && b === 'tesseract'))
  const [images, setImages] = useState<File[]>([])
  const [backend, setBackend] = useState('')
  const [tessCmd, setTessCmd] = useState('')
  const imageProblem = checkOcrImages(images.map((f) => f.name))
  const ocrBackend = backends.includes(backend) ? backend : backends[0]
  const { readiness } = useReadiness()
  const ocrNeed = ocrBackendNeed(readiness, ocrBackend)

  useCancellableEffect((cancelled) => {
    getNovelStatus(dramaId).then(
      (s) => !cancelled() && setStatus(s),
      (e: unknown) => !cancelled() && setError(e),
    )
  }, [dramaId, reloads, reloadKey])

  // Whether the original-language novel is saved, for the glossary link.
  // It is uploaded and removed in the Transcribe section (NovelFilePanel),
  // which bumps useNovelFilesVersion so this re-reads.
  const [hasRaw, setHasRaw] = useState(false)
  const filesVersion = useNovelFilesVersion()
  useCancellableEffect((cancelled) => {
    getRawNovel(dramaId).then((s) => !cancelled() && setHasRaw(s.present), () => undefined)
  }, [dramaId, reloads, reloadKey, filesVersion])

  const attached = useCallback(
    (r: NovelAttachResult) => {
      setError(null)
      setNotice(attachNotice(r))
      setReloads((n) => n + 1)
      refetchDrama()
      bumpNovelFiles()
    },
    [refetchDrama],
  )
  const fail = (e: unknown) => {
    setNotice(null)
    setError(e)
  }
  const attach = (send: () => Promise<NovelAttachResult>, done?: () => void) => {
    if (inFlight.current) return
    inFlight.current = true
    setAttaching(true)
    send()
      .then((r) => {
        done?.()
        attached(r)
      }, fail)
      .finally(() => {
        inFlight.current = false
        setAttaching(false)
      })
  }

  const range = epubRange(fromChapter, toChapter)
  const epubProblem = epub ? epubSizeProblem(epub) : null
  const base = status?.has_novel_text
    ? `${status.char_count.toLocaleString()} chars · ${status.chapters} chapters`
    : 'none attached'
  const summary = busy || status?.ocr_running ? `${base} · OCR running` : base

  const comic = kind === 'comic'
  // A comic's pages are translated in Scanlate; this is only the older text-only route, so it never says "novel".
  const heading = comic ? 'Text only, from page images' : optional ? 'Attach novel text (optional)' : 'Novel text'

  const ocrSection = backends.length === 0 ? (
    <Section storageKey="source.novel.ocr" defaultOpen={comic} title="Chapter images (OCR)">
      <p className="muted">Reading text from images for this language runs on the main PC.</p>
    </Section>
  ) : (
    <Section storageKey="source.novel.ocr" defaultOpen={comic} title="Chapter images (OCR)" summary={images.length ? `${images.length} images · ${ocrLabel(ocrBackend)}` : ocrLabel(ocrBackend)}>
          <Field label="Page images" help="PNG or JPG pages in reading order (up to 200). The text is read in the background and added using the Mode above.">
            <input
              type="file"
              accept=".png,.jpg,.jpeg"
              multiple
              onChange={(e) => setImages(Array.from(e.target.files ?? []))}
            />
          </Field>
          {imageProblem && <p className="error" role="alert">{imageProblem}</p>}
          <Field label="OCR engine" help="Manga OCR suits Japanese speech-bubble crops; PaddleOCR is heavier but more accurate for Chinese.">
            <select value={ocrBackend} onChange={(e) => setBackend(e.target.value)}>
              {backends.map((b) => (
                <option key={b} value={b}>{ocrLabel(b)}</option>
              ))}
            </select>
          </Field>
          {ocrNeed && <NeedsInstall need={ocrNeed} />}
          {ocrBackend === 'tesseract' && (
            <Field label="Tesseract path" help="Only needed if Tesseract is installed but not on PATH. Leave blank otherwise.">
              <input type="text" value={tessCmd} onChange={(e) => setTessCmd(e.target.value)} />
            </Field>
          )}
          <button
            type="button"
            disabled={!images.length || !!imageProblem || busy || !!status?.ocr_running || !!ocrNeed}
            onClick={() =>
              startNovelOcr(dramaId, images, ocrBackend, mode, ocrBackend === 'tesseract' ? tessCmd : undefined).then(
                (r) => {
                  setError(null)
                  setNotice(null)
                  setImages([])
                  onOcrStarted?.(r.job_id)
                },
                fail,
              )
            }
          >
            Extract text from images
          </button>
    </Section>
  )

  return (
    <section className="panel" aria-label={heading}>
      <Section storageKey="source.novel" defaultOpen={primary} title={heading} summary={optional && !status?.has_novel_text ? undefined : summary}>
        {/* A novel title has no Transcribe tab, so the raw-novel advice only shows once chapters are saved. */}
        {!comic && !optional && (kind !== 'novel' || hasRaw) && (
          <>
            <h2 className="source-subhead subhead">Raw source novel (original language, used as reference)</h2>
            <p className="muted" data-testid="raw-status">
              {hasRaw
                ? 'Saved. It only primes the Whisper prompt and glossary extraction; it is not translated.'
                : 'None saved. Add one under Transcribe if you want the Whisper prompt to use its names.'}
            </p>
            <h2 className="source-subhead subhead">Text used for translation</h2>
          </>
        )}
        {comic && ocrSection}
        <p className="muted" data-testid="novel-status">
          {status?.has_novel_text
            ? `${comic ? 'Read' : 'Attached'}: ${status.char_count.toLocaleString()} characters, ${status.chapters} chapters.`
            : comic ? 'No text read from images yet.' : 'No novel text attached.'}
        </p>
        {kind === 'novel' && hasRaw && !status?.has_novel_text && (
          <div className="source-needed" data-testid="scraped-not-attached" role="note">
            <span>Scraped chapters are saved as reference only. Use them as the text to translate:</span>
            <button type="button" className={buttonClass('secondary', 'sm')} disabled={attaching} onClick={() => attach(() => attachNovelFromSources(dramaId, mode))}>
              Use scraped chapters
            </button>
          </div>
        )}
        {(status?.has_novel_text || hasRaw) && (
          <p className="muted">
            <a href={routeHref({ name: 'drama', id: dramaId, stage: 'translate', tab: 'glossary' })}>Build glossary in Translate →</a>
          </p>
        )}
        <Field label="Mode" help={comic ? 'Replace overwrites the text read before; Append adds to it.' : 'Replace overwrites any attached novel text; Append adds to it.'}>
          <select value={mode} onChange={(e) => setMode(e.target.value as NovelMode)}>
            <option value="replace">Replace existing</option>
            <option value="append">Append</option>
          </select>
        </Field>
        {!comic && (
          <>
        <Field label="Paste text" help="Paste the novel text, then attach it to this title.">
          <textarea rows={4} value={text} onChange={(e) => setText(e.target.value)} />
        </Field>
        <button
          type="button"
          disabled={!text.trim() || attaching}
          onClick={() => attach(() => attachNovelText(dramaId, text, mode), () => setText(''))}
        >
          Attach text
        </button>
        <Field label="EPUB file" help="Or attach an .epub file instead of pasting." error={epubProblem}>
          <input ref={epubInput} type="file" accept=".epub" onChange={(e) => setEpub(e.target.files?.[0] ?? null)} />
        </Field>
        <div className="epub-range">
          <Field label="From chapter" help="Blank: the first.">
            <input type="number" inputMode="numeric" min={1} value={fromChapter} onChange={(e) => setFromChapter(e.target.value)} />
          </Field>
          <Field label="To chapter" help="Blank: the last.">
            <input type="number" inputMode="numeric" min={1} value={toChapter} onChange={(e) => setToChapter(e.target.value)} />
          </Field>
        </div>
        {'problem' in range && <p className="error" role="alert">{range.problem}</p>}
        <button
          type="button"
          disabled={!epub || !!epubProblem || 'problem' in range || attaching}
          onClick={() =>
            epub && !epubProblem && !('problem' in range) &&
            attach(() => attachNovelEpub(dramaId, epub, mode, undefined, range), () => {
              setEpub(null)
              if (epubInput.current) epubInput.current.value = ''
            })
          }
        >
          Attach EPUB
        </button>
        {hasRaw && (
          <div>
            <button type="button" disabled={attaching} onClick={() => attach(() => attachNovelFromSources(dramaId, mode))}>
              Copy saved raw chapters into the translation text
            </button>
            <p className="muted">Copies the original-language chapters saved for this title (from Sources, or the raw source novel above) into the text used for translation, using the Mode above.</p>
          </div>
        )}
        <LncrawlPanel
          mode={mode}
          onImported={() => {
            setError(null)
            setReloads((n) => n + 1)
            refetchDrama()
          }}
        />
          </>
        )}
        {!comic && ocrSection}
        {optional && <NovelFilePanel kind="raw" busy={busy} />}
        {notice && <p role="status">{notice}</p>}
        <ErrorBanner error={error} onDismiss={() => setError(null)} />
      </Section>
    </section>
  )
}
