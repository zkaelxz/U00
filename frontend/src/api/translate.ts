import type {
  EngineList,
  ReadImageEstimate,
  ReadImageResult,
  TranslateDirection,
  TranslateEngine,
  TranslateEstimate,
  TranslateHistoryEntry,
  TranslateRequest,
  TranslateResult,
} from '../types/translate'
import { deleteJson, getJson, postJson, postMultipart, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

// The API accepts any text, language code and engine (no length caps in its
// schema); the app's own rule is that one side is always English.
export const NON_ENGLISH_LANGUAGES = [
  { code: 'zh', label: 'Chinese' },
  { code: 'ja', label: 'Japanese' },
  { code: 'ko', label: 'Korean' },
]

export function languagePair(
  direction: TranslateDirection,
  other: string,
): { source_language: string; target_language: string } {
  return direction === 'to_english'
    ? { source_language: other, target_language: 'en' }
    : { source_language: 'en', target_language: other }
}

/** What a model picker shows for `model`: its server label when it has one (a model
 *  offered from the provider's list), else the id. */
export function modelOptionLabel(
  engine: { model_labels?: Record<string, string> } | null | undefined,
  model: string,
): string {
  return engine?.model_labels?.[model] || model
}

// Engines that can run now (key configured). The Translate page lists these
// first and marks the rest "(no key)"; the server answers 503 for those.
export function usableEngines(engines: TranslateEngine[]): TranslateEngine[] {
  return engines.filter((e) => e.key_configured)
}

const ENGINE_DISPLAY_NAMES: Record<string, string> = {
  claude: 'Claude',
  deepseek: 'DeepSeek',
  gemini: 'Gemini',
  openai: 'OpenAI',
  openai_compatible: 'OpenAI-compatible',
  ollama: 'Ollama',
  nllb: 'NLLB (removed)', // still shown for old history rows
}

// The API's `label` is a long description, not a name, so the picker shows
// a short display name derived from the engine id (unknown ids are title-cased).
export function engineShortName(engine: Pick<TranslateEngine, 'name'>): string {
  const known = ENGINE_DISPLAY_NAMES[engine.name]
  if (known) return known
  const words = engine.name.replace(/[_-]+/g, ' ').trim()
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : engine.name
}

// Closed <select> text for an engine: its short name, never the note. The
// selects sit in narrow grid cells, so the note goes in the field's help
// (engineNotesHelp) instead of being cut off mid-word.
export function engineOptionLabel(engine: Pick<TranslateEngine, 'name' | 'key_configured'> & { package_installed?: boolean }): string {
  if (engine.key_configured) return engineShortName(engine)
  return `${engineShortName(engine)} (${engineOffReason(engine)})`
}

// Say which fix applies: a missing SDK is installed, a local server is started, a compatible server is
// given an address and a model, anything else needs a key.
export function engineOffReason(engine: Pick<TranslateEngine, 'name'> & { package_installed?: boolean }): string {
  if (engine.package_installed === false) return 'not installed'
  if (engine.name === 'openai_compatible') return 'not set up'
  return engine.name === 'ollama' ? 'not running' : 'no key'
}

export function engineNotesHelp(engines: Pick<TranslateEngine, 'name' | 'label'>[]): string {
  return engines.map((e) => `${engineShortName(e)}: ${e.label}`).join(' ')
}

// One-line description of the chosen engine: the first sentence of the text
// before the first " -- ", capped so a long note can't blow up the layout.
export function engineSummary(label: string): string {
  const first = label.split(' -- ')[0].trim()
  const sentence = first.match(/^.*?[.!?](\s|$)/)?.[0].trim() ?? first
  return sentence.length > 140 ? `${sentence.slice(0, 137)}…` : sentence
}

// TranslateRequest.text max_length in api/schemas/translate.py (the API answers 422 past it).
export const MAX_TRANSLATE_TEXT_CHARS = 2_000_000

// engine null: picked by the server, so there is nothing to choose.
export function validateTranslateInput(text: string, engine: string | null): string | null {
  if (!text.trim()) return 'Enter some text to translate.'
  if (text.length > MAX_TRANSLATE_TEXT_CHARS) {
    return `The text is too long: the limit is ${MAX_TRANSLATE_TEXT_CHARS.toLocaleString('en-US')} characters.`
  }
  if (engine === '') return 'Pick an engine.'
  return null
}

export const translateApi = {
  engineList: (f?: Fetch) => getJson<EngineList>('/api/translate/engines', f),
  engines: (f?: Fetch) => translateApi.engineList(f).then((r) => r.items),
  history: (limit = 50, f?: Fetch) =>
    getJson<{ items: TranslateHistoryEntry[] }>(`/api/translate/history?limit=${limit}`, f).then(
      (r) => r.items,
    ),
  translate: (req: TranslateRequest, f?: Fetch) =>
    translateApi.translateWithNotice(req, f).then((r) => r.translated_text),
  translateWithNotice: (req: TranslateRequest, f?: Fetch) =>
    postJson<TranslateResult>('/api/translate', req, f),
  estimate: (req: TranslateRequest, f?: Fetch) =>
    postJson<TranslateEstimate>('/api/translate/estimate', req, f),
  readImage: (
    image: Blob,
    // No engine: the server picks one this account may use.
    opts: { engine?: string; model?: string | null; language?: string },
    f?: Fetch,
  ) => {
    const form = new FormData()
    form.append('image', image, 'screenshot.png')
    if (opts.engine) form.append('engine', opts.engine)
    if (opts.model) form.append('model', opts.model)
    if (opts.language) form.append('language', opts.language)
    return postMultipart<ReadImageResult>('/api/translate/read-image', form, f)
  },
  readImageEstimate: (req: { engine: string; model?: string | null; width: number; height: number }, f?: Fetch) =>
    postJson<ReadImageEstimate>('/api/translate/read-image/estimate', req, f),
  // PC only (local_only route); the server refuses without confirm=true.
  clearHistory: (f?: Fetch) =>
    deleteJson<{ cleared: boolean }>('/api/translate/history?confirm=true', pcOnlyFetch(f)),
}
