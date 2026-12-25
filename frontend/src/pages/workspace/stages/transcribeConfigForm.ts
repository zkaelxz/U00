import { humanizeValue } from '../../../components/labels'
import { engineLabel } from '../../../labels'
import { changedKeys } from '../../../hooks/useStageDraft'
import type { TranscribeConfig, TranscribeConfigUpdate } from '../../../types/workspace'

/** The saved transcription options as the form holds them: numbers stay text until they are checked. */
export type ConfigForm = {
  whisper_size: string
  alignment_method: string
  asr_backend_choice: string
  separation_backend: string
  hardsub_ocr_backend: string
  beam_size: string
  min_silence_ms: string
  min_pause_sec: string
  vad_threshold: string
  sensitivity_preset: string
  hallucination_silence_sec: string
  hardsub_interval_sec: string
  separate_vocals_first: boolean
  realign_long_segments: boolean
  whisper_fast_mode: boolean
  whisper_repeat_guard: boolean
  split_by_sentences: boolean
  difficult_audio: boolean
  vocabulary_hint: boolean
  use_groq: boolean
}

export const formFromConfig = (c: TranscribeConfig): ConfigForm => ({
  whisper_size: c.whisper_size,
  alignment_method: c.alignment_method,
  asr_backend_choice: c.asr_backend_choice,
  separation_backend: c.separation_backend,
  hardsub_ocr_backend: c.hardsub_ocr_backend,
  beam_size: String(c.beam_size),
  min_silence_ms: String(c.min_silence_ms),
  min_pause_sec: String(c.min_pause_sec),
  vad_threshold: String(c.vad_threshold),
  sensitivity_preset: c.sensitivity_preset,
  hallucination_silence_sec: String(c.hallucination_silence_sec),
  hardsub_interval_sec: String(c.hardsub_interval_sec),
  separate_vocals_first: c.separate_vocals_first,
  realign_long_segments: c.realign_long_segments,
  whisper_fast_mode: c.whisper_fast_mode,
  whisper_repeat_guard: c.whisper_repeat_guard ?? false,
  split_by_sentences: c.split_by_sentences ?? false,
  difficult_audio: c.difficult_audio ?? false,
  vocabulary_hint: c.vocabulary_hint ?? false,
  use_groq: c.use_groq,
})

export const toUpdate = (f: ConfigForm): TranscribeConfigUpdate => ({
  ...f,
  beam_size: Number(f.beam_size),
  min_silence_ms: Number(f.min_silence_ms),
  min_pause_sec: Number(f.min_pause_sec),
  vad_threshold: Number(f.vad_threshold),
  hallucination_silence_sec: Number(f.hallucination_silence_sec),
  hardsub_interval_sec: Number(f.hardsub_interval_sec),
})

/** What an untouched separate-vocals switch shows for a title that never chose: the default of the
 * model now in the form, so a model change does not leave the previous model's default on screen
 * (the rule is effective_separate_vocals in services/transcribe_options_service.py). */
export const defaultSeparateVocals = (
  c: Pick<TranscribeConfig, 'separates_on_breeze_by_default'>,
  f: Pick<ConfigForm, 'whisper_size' | 'asr_backend_choice' | 'use_groq'>,
): boolean =>
  !!c.separates_on_breeze_by_default && f.whisper_size === 'breeze-asr-25' && f.asr_backend_choice === 'whisper' && !f.use_groq

/** Whether the separate-vocals switch goes in a save: sending an untouched one for a title that never
 * chose would make the default shown a choice the title keeps after a later model change. */
export const sendsSeparateVocals = (c: Pick<TranscribeConfig, 'separate_vocals_chosen'>, touched: boolean): boolean =>
  !!c.separate_vocals_chosen || touched

export function withoutUntouchedSeparateVocals(
  update: TranscribeConfigUpdate,
  c: Pick<TranscribeConfig, 'separate_vocals_chosen'>,
  touched: boolean,
): TranscribeConfigUpdate {
  if (sendsSeparateVocals(c, touched)) return update
  const { separate_vocals_first: _untouched, ...rest } = update
  return rest
}

/** A save says when the user set the switch: from the request alone the server can't tell a deliberate
 * Off sent with a Breeze pick from an untouched one, and it keeps only the deliberate one. */
export const withSeparateTouched = (update: TranscribeConfigUpdate, touched: boolean): TranscribeConfigUpdate =>
  touched ? { ...update, separate_vocals_touched: true } : update

/** The Advanced values a draft keeps: those that differ from the saved options, plus a touched
 * separate-vocals switch even when it equals the saved value (a deliberate Off on a title whose
 * default turns On with the model picked), so a reload still sends it as touched. An untouched
 * switch that follows the default is left out. */
export function advancedDraft(
  shown: ConfigForm,
  c: TranscribeConfig,
  touched: boolean,
): Partial<ConfigForm> {
  const changed = changedKeys(shown, formFromConfig(c))
  if (touched) changed.separate_vocals_first = shown.separate_vocals_first
  else if (!sendsSeparateVocals(c, touched)) delete changed.separate_vocals_first
  return changed
}

// Display names for the Advanced backend choices (the option value stays raw).
const OPTION_LABELS: Record<string, string> = {
  whisper_diff: 'Whisper (diff)',
  qwen3_forced_align: 'Qwen3 forced alignment',
  whisper: 'Whisper',
  qwen3_asr: 'Qwen3 ASR',
  qwen3_asr_vad: 'Qwen3 ASR with speech detection (no Whisper)',
  qwen3_asr_long: 'Qwen3 ASR on long windows (no Whisper)',
  anime_whisper: 'Anime-whisper (experimental, non-commercial use only)',
  auto: 'Automatic',
  claude: 'Claude (paid)',
  normal: 'Normal (default)',
  sensitive: 'More sensitive',
  audio_separator: 'Automatic (older setting)',
  mel_roformer_fv4: 'Mel-Band RoFormer FV4',
  mel_roformer_original: 'Mel-Band RoFormer (original)',
  tesseract: 'Tesseract',
  paddle: 'PaddleOCR',
}
export const optionLabel = (o: string) => OPTION_LABELS[o] ?? humanizeValue(o)

// A stored choice as a settings list shows it, by the setting's key. Model sizes are names and stay as written.
export const choiceValueLabel = (key: string, value: string) =>
  key.includes('engine') ? engineLabel(value) : key === 'whisper_size' ? value : optionLabel(value)

// advancedSummary names changed backends by their raw value; show their labels.
export const readableSummary = (summary: string) =>
  summary
    .split(' · ')
    .map((p) => (p.startsWith('separation ') ? `separation ${optionLabel(p.slice(11))}` : (OPTION_LABELS[p] ?? p)))
    .join(' · ')

// "3 expected", "2-4", or "auto": the Speakers group's one-line summary.
export function speakersSummary(expected: string, min: string, max: string): string {
  if (expected.trim()) return `${expected.trim()} expected`
  if (min.trim() || max.trim()) return `${min.trim() || '?'}-${max.trim() || '?'}`
  return 'auto'
}

// The on/off options, by the label the Switches card shows them under.
const SWITCH_LABELS = {
  separate_vocals_first: 'Separate vocals first',
  realign_long_segments: 'Realign long segments',
  whisper_fast_mode: 'Whisper fast mode',
  split_by_sentences: 'Split lines by sentences',
  difficult_audio: 'Difficult audio',
  vocabulary_hint: 'Name hint for Qwen3 ASR',
  whisper_repeat_guard: 'Whisper repeat guard',
  use_groq: 'Use Groq',
} as const
type SwitchKey = keyof typeof SWITCH_LABELS

/** What is on, for the folded Switches card: "All off", "1 on: Use Groq", "3 on: A, B, C". Hidden switches are not listed. */
export function switchesSummary(cf: Pick<ConfigForm, SwitchKey>, developerMode: boolean): string {
  const on = (Object.keys(SWITCH_LABELS) as SwitchKey[])
    .filter((k) => cf[k] && (developerMode || k !== 'whisper_repeat_guard'))
    .map((k) => SWITCH_LABELS[k])
  return on.length ? `${on.length} on: ${on.join(', ')}` : 'All off'
}

/** The folded prompt card's summary: "Extra names: 2 · custom prompt set", or '' when neither has content. */
export function promptSummary(extraNames: string, override: string): string {
  const names = extraNames.split(/[、,，;；\n]/).filter((n) => n.trim()).length
  return [names ? `Extra names: ${names}` : '', override.trim() ? 'custom prompt set' : ''].filter(Boolean).join(' · ')
}
