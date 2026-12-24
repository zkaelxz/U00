import { routeHref } from '../../router'
import type { SetupReadiness } from '../../types/setup'

export const GET_STARTED_PREF = 'library.getStarted.dismissed'

/** The card is for a library with no dramas, until the user dismisses it. The
 *  count is unknown (null) while stats load or when they fail: show nothing. */
export function showGetStarted(totalDramas: number | null | undefined, dismissed: boolean): boolean {
  return totalDramas === 0 && !dismissed
}

interface FirstRunStep {
  id: 'key' | 'transcription' | 'model' | 'ffmpeg' | 'subtitles'
  label: string
  done: boolean
  /** Where the step goes; null for a step this person can only ask someone else to do. */
  href: string | null
}

type WhisperCachedFlag = Extract<keyof SetupReadiness, `whisper_cached_${string}`>

interface FirstRunFacts {
  canSetUp: boolean
  canCreate: boolean
  readiness: Pick<SetupReadiness, 'faster_whisper' | 'ffmpeg' | 'ollama_reachable' | 'ollama_model_pulled' | 'key_claude' | 'key_deepseek' | 'key_gemini' | 'key_openai' | 'key_groq' | 'openai_compatible_set_up'> & Partial<Pick<SetupReadiness, WhisperCachedFlag>> | null
  totalDramas: number
}

// A running Ollama without its model fails the first translation, so it does not count.
const hasTranslationEngine = (r: NonNullable<FirstRunFacts['readiness']>): boolean =>
  (r.ollama_reachable && r.ollama_model_pulled) || r.key_claude || r.key_deepseek || r.key_gemini || r.key_openai || r.key_groq || r.openai_compatible_set_up

function noWhisperModelCached(r: Partial<Pick<SetupReadiness, WhisperCachedFlag>>): boolean {
  const flags = Object.entries(r).filter(([k]) => k.startsWith('whisper_cached_'))
  return flags.length > 0 && flags.every(([, v]) => v === false)
}

/** The steps this person can act on. The key step goes away once an engine can run (and
 *  while readiness is unknown, so it never flashes up for someone who already has one);
 *  an unknown readiness is not a reason to call transcription installed. */
export function firstRunSteps({ canSetUp, canCreate, readiness, totalDramas }: FirstRunFacts): FirstRunStep[] {
  const steps: FirstRunStep[] = []
  if (canSetUp && readiness && !hasTranslationEngine(readiness)) {
    steps.push({ id: 'key', label: 'Add a translation key', done: false, href: routeHref({ name: 'settings' }) })
  }
  steps.push({
    id: 'transcription',
    label: 'Install transcription',
    done: !!readiness?.faster_whisper,
    href: canSetUp ? routeHref({ name: 'diagnostics', card: 'recommended' }) : null,
  })
  // Whisper installed is not Whisper ready: the first transcription would otherwise start a large download
  // inside the job. Only when every size is known to be absent, so a PC with any model never sees it.
  if (readiness?.faster_whisper && noWhisperModelCached(readiness)) {
    steps.push({ id: 'model', label: 'Download a transcription model', done: false, href: canSetUp ? routeHref({ name: 'diagnostics', card: 'models' }) : null })
  }
  // Only when known to be missing: most installs have it, and a first audio or video title needs it.
  if (readiness && !readiness.ffmpeg) {
    steps.push({ id: 'ffmpeg', label: 'Install FFmpeg', done: false, href: canSetUp ? routeHref({ name: 'diagnostics', card: 'ffmpeg' }) : null })
  }
  if (canCreate) steps.push({ id: 'subtitles', label: 'Add your first title', done: totalDramas > 0, href: routeHref({ name: 'make-subtitles' }) })
  return steps
}
