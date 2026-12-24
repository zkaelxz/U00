// Pure form logic for the Export stage (no React): turns the ASS and Export
// video forms into API requests, honouring the caps the API enforces.
import type {
  AssExportRequest,
  AssStyleOptions,
  AssStyleOverrides,
  ExportVideoRequest,
  SubtitleField,
} from '../../types/export'

export const MAX_SPEAKER_COLORS = 200
const MAX_LABEL_CHARS = 100
const MAX_WRAP = 200

export interface AssForm {
  field: SubtitleField
  preset: string
  font: string
  size: string
  outlineWidth: string
  shadow: string
  primary: string
  outline: string
  bold: '' | 'yes' | 'no'
  italic: '' | 'yes' | 'no'
  alignment: string
  sfxAlignment: string
  notesAlignment: string
  speakerColors: string
  perSpeakerColors: boolean
  includeNotes: boolean
  tidyTiming: boolean
  speakerNames: boolean
  soundCaptions: boolean
  notesAsSeparateLine: boolean
  readingLine: boolean
  karaoke: boolean
  earPlacement: boolean
  wrapEn: string
  wrapSource: string
  baseName: string
}

export const emptyAssForm = (preset: string): AssForm => ({
  field: 'en', preset, font: '', size: '', outlineWidth: '', shadow: '', primary: '', outline: '',
  bold: '', italic: '', alignment: '', sfxAlignment: '', notesAlignment: '', speakerColors: '',
  perSpeakerColors: true, includeNotes: false, tidyTiming: false, speakerNames: false, soundCaptions: false, notesAsSeparateLine: false,
  earPlacement: false, readingLine: false, karaoke: false, wrapEn: '', wrapSource: '', baseName: '',
})

const HEX = /^#[0-9A-Fa-f]{6}$/

// The Export stage's draft (hooks/useStageDraft, stage "export") holds the
// format and the style form, which the Review burn preview renders with too.
export const EXPORT_DRAFT_STAGE = 'export'

/** The style form kept in the Export draft, or null when the draft has none; wrong-typed values fall back. */
export function assFormFromDraft(raw: Record<string, unknown> | null): AssForm | null {
  const parsed = raw?.form
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null
  const stored = parsed as Record<string, unknown>
  const out: Record<string, unknown> = { ...emptyAssForm('') }
  for (const [k, v] of Object.entries(out)) {
    if (typeof stored[k] === typeof v) out[k] = stored[k]
  }
  return out as unknown as AssForm
}

// Blank means "not set"; otherwise an integer from min to max.
export function parseWrap(text: string): { value?: number; error?: string } {
  const t = text.trim()
  if (!t) return {}
  const n = Number(t)
  if (!Number.isInteger(n) || n < 1 || n > MAX_WRAP) {
    return { error: `Line wrapping must be a whole number from 1 to ${MAX_WRAP}, or blank.` }
  }
  return { value: n }
}

// One "Speaker name = #RRGGBB" per line.
export function parseSpeakerColors(text: string): { colors?: Record<string, string>; error?: string } {
  const colors: Record<string, string> = {}
  for (const raw of text.split('\n')) {
    const row = raw.trim()
    if (!row) continue
    const at = row.lastIndexOf('=')
    const name = at < 0 ? '' : row.slice(0, at).trim()
    const color = at < 0 ? '' : row.slice(at + 1).trim()
    if (!name || !HEX.test(color)) {
      return { error: `Speaker colours need one "Name = #RRGGBB" per line (problem: "${row.slice(0, 40)}").` }
    }
    if (name.length > MAX_LABEL_CHARS) {
      return { error: `A speaker name is longer than ${MAX_LABEL_CHARS} characters.` }
    }
    colors[name] = color
  }
  const n = Object.keys(colors).length
  if (n > MAX_SPEAKER_COLORS) return { error: `At most ${MAX_SPEAKER_COLORS} speaker colours (you have ${n}).` }
  return n ? { colors } : {}
}

function intField(text: string, label: string, range: number[]): { value?: number; error?: string } {
  const t = text.trim()
  if (!t) return {}
  const n = Number(t)
  if (!Number.isInteger(n) || n < range[0] || n > range[1]) {
    return { error: `${label} must be a whole number from ${range[0]} to ${range[1]}.` }
  }
  return { value: n }
}

export function buildAssRequest(
  form: AssForm,
  opts: AssStyleOptions,
): { request: AssExportRequest; error?: undefined } | { request?: undefined; error: string } {
  const style: AssStyleOverrides = {}
  for (const [key, text, label, range] of [
    ['size', form.size, 'Font size', opts.size_range],
    ['outline_width', form.outlineWidth, 'Outline width', opts.outline_width_range],
    ['shadow', form.shadow, 'Shadow', opts.shadow_range],
  ] as const) {
    const r = intField(text, label, range)
    if (r.error) return { error: r.error }
    if (r.value !== undefined) style[key] = r.value
  }
  for (const [key, text, label] of [
    ['primary', form.primary, 'Text colour'],
    ['outline', form.outline, 'Outline colour'],
  ] as const) {
    const t = text.trim()
    if (!t) continue
    if (!HEX.test(t)) return { error: `${label} must look like #RRGGBB.` }
    style[key] = t
  }
  if (form.font.trim()) {
    if (form.font.length > 100 || [...form.font].some((c) => c < ' ' || c === '\x7f')) {
      return { error: 'The font name is not valid.' }
    }
    style.font = form.font.trim()
  }
  if (form.bold) style.bold = form.bold === 'yes'
  if (form.italic) style.italic = form.italic === 'yes'
  for (const [key, value] of [
    ['alignment', form.alignment],
    ['sfx_alignment', form.sfxAlignment],
    ['notes_alignment', form.notesAlignment],
  ] as const) {
    if (value) style[key] = value
  }

  // With Colour each speaker off the export uses one style, so typed colours would be dropped: neither check nor send them.
  const colors = form.perSpeakerColors ? parseSpeakerColors(form.speakerColors) : {}
  if (colors.error) return { error: colors.error }
  const wrapEn = parseWrap(form.wrapEn)
  const wrapSource = parseWrap(form.wrapSource)
  if (wrapEn.error || wrapSource.error) return { error: (wrapEn.error ?? wrapSource.error) as string }

  const request: AssExportRequest = {
    field: form.field,
    preset: form.preset,
    per_speaker_colors: form.perSpeakerColors,
    include_notes: form.includeNotes,
    notes_as_separate_line: form.includeNotes && form.notesAsSeparateLine,
  }
  if (Object.keys(style).length) request.style = style
  if (colors.colors) request.speaker_colors = colors.colors
  if (wrapEn.value !== undefined) request.wrap_chars_en = wrapEn.value
  if (wrapSource.value !== undefined) request.wrap_chars_source = wrapSource.value
  if (form.soundCaptions) request.sound_captions = true
  if (form.earPlacement) request.ear_placement = true
  if (form.field !== 'en') {
    if (form.readingLine) request.reading_line = true
    if (form.karaoke) request.karaoke = true
  }
  return { request }
}

/** The Export video form: everything it sends but the ASS style. */
export type VideoChoices = Required<Omit<ExportVideoRequest, 'ass'>>

export const DEFAULT_VIDEO_CHOICES: VideoChoices = {
  container: 'mp4', subtitles: 'soft', field: 'en', subtitle_format: 'srt', dub: 'none', default_audio: 'original',
}

const VIDEO_OPTIONS: { [K in keyof VideoChoices]: readonly VideoChoices[K][] } = {
  container: ['mp4', 'mkv'],
  subtitles: ['soft', 'burned'],
  field: ['en', 'zh', 'both'],
  subtitle_format: ['srt', 'ass'],
  dub: ['none', 'add', 'replace'],
  default_audio: ['original', 'dub'],
}

/** The remembered choices, or null when nothing usable was kept; a value that is not an option falls back to its default. */
export function parseVideoChoices(raw: unknown): VideoChoices | null {
  if (!raw || typeof raw !== 'object') return null
  const kept = raw as Record<string, unknown>
  return Object.fromEntries(
    Object.entries(VIDEO_OPTIONS).map(([key, options]) => [
      key, (options as readonly unknown[]).includes(kept[key]) ? kept[key] : DEFAULT_VIDEO_CHOICES[key as keyof VideoChoices],
    ]),
  ) as unknown as VideoChoices
}

/**
 * What the form shows and sends. A choice another one rules out falls back here rather than in what is
 * remembered, so it is back once it is possible again.
 */
export function usableVideoChoices(kept: VideoChoices, hasDub: boolean): VideoChoices {
  const burned = kept.subtitles === 'burned'
  const dub = hasDub ? kept.dub : 'none'
  return {
    ...kept,
    field: burned && kept.field === 'both' ? 'en' : kept.field,
    subtitle_format: burned || kept.container === 'mp4' ? 'srt' : kept.subtitle_format,
    dub,
    default_audio: dub === 'add' ? kept.default_audio : 'original',
  }
}

export const videoUsesAssStyle = (v: VideoChoices) => v.subtitles === 'burned' || v.subtitle_format === 'ass'

/** The language the ASS style options are for. With both, the source: a reading line and karaoke are left off the English track. */
export const videoAssField = (v: VideoChoices): SubtitleField => (v.field === 'en' ? 'en' : 'zh')

export function buildVideoRequest(
  v: VideoChoices,
  assRequest: (field: SubtitleField) => ReturnType<typeof buildAssRequest>,
): { request: ExportVideoRequest; error?: undefined } | { request?: undefined; error: string } {
  if (!videoUsesAssStyle(v)) return { request: v }
  const ass = assRequest(videoAssField(v))
  return ass.request ? { request: { ...v, ass: ass.request } } : { error: ass.error }
}

/** The language a reading line is written for (pinyin or kana), or null: Korean is written in Hangul, which already
 * spells the sound. A title saved without a language is Chinese, as the server treats it. */
export function readingLanguage(sourceLanguage: string | null | undefined): 'zh' | 'ja' | null {
  const lang = sourceLanguage || 'zh'
  return lang === 'zh' || lang === 'ja' ? lang : null
}

export const MAX_BASE_NAME = 100

// What the File name field shows when blank: the title the server names the download after.
export function fileNameHint(title: string | null, field: SubtitleField): string {
  return `${title?.trim() || 'Title'} - subtitles (${field})`
}

// Download name for a generated subtitle file, saved client-side (Blob +
// <a download>). A name the user typed wins; blank means the server's
// Content-Disposition name (title, episode, language), and only when the
// response carried none, drama_<id>_<field>.
export function exportFilename(
  base: string, dramaId: number, field: SubtitleField, ext: string, serverName: string | null = null,
): string {
  const clean = [...base.trim()]
    .map((c) => (c < ' ' || c === '\x7f' || '<>:"/\\|?*'.includes(c) ? '_' : c))
    .join('')
    .slice(0, MAX_BASE_NAME)
    .replace(/[.\s]+$/, '')
  if (!clean && serverName) return serverName
  return `${clean || `drama_${dramaId}_${field}`}.${ext}`
}

// SRT can't name its encoding, and some TVs read a file without a BOM as
// their local code page, garbling CJK. An all-ASCII file reads the same in
// every encoding, so it is saved unchanged. Mirrors subtitle_formats.srt_file_text.
export function srtFileText(text: string): string {
  return /[\u0080-\uffff]/.test(text) && !text.startsWith('\ufeff') ? `\ufeff${text}` : text
}

interface ResolvedAssStyle {
  font: string
  size: number
  bold: boolean
  italic: boolean
  primary: string
  outline: string
  outlineWidth: number
  shadow: number
  alignment: string
}

// Preset values with the form's valid overrides applied, for the local preview
// only (the server applies the real style). Invalid overrides fall back to the preset.
export function resolveAssStyle(form: AssForm, opts: AssStyleOptions): ResolvedAssStyle {
  const p = (opts.presets[form.preset] ?? opts.presets[opts.default_preset] ?? {}) as Record<string, unknown>
  const str = (v: unknown, d: string) => (typeof v === 'string' && v ? v : d)
  const num = (v: unknown, d: number) => (typeof v === 'number' ? v : d)
  const int = (text: string, range: number[], d: number) => intField(text, '', range).value ?? d
  const hex = (text: string, d: string) => (HEX.test(text.trim()) ? text.trim() : d)
  return {
    font: form.font.trim() || str(p.font, 'Arial'),
    size: int(form.size, opts.size_range, num(p.size, 24)),
    bold: form.bold ? form.bold === 'yes' : p.bold === true,
    italic: form.italic ? form.italic === 'yes' : p.italic === true,
    primary: hex(form.primary, str(p.primary, '#FFFFFF')),
    outline: hex(form.outline, str(p.outline, '#000000')),
    outlineWidth: int(form.outlineWidth, opts.outline_width_range, num(p.outline_width, 2)),
    shadow: int(form.shadow, opts.shadow_range, num(p.shadow, 0)),
    alignment: form.alignment || str(p.alignment, 'bottom-center'),
  }
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / (1024 * 1024)).toFixed(1)} MB`
}
