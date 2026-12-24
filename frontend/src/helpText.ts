/*
 * Labels and help text that appear on more than one screen. Keep one wording
 * here so a screen can't drift from the others.
 */
import { pluralLocale } from './labels'

// Any picker that chooses an AI (LLM) engine.
export const AI_ENGINE_LABEL = 'AI engine'

// Pickers that may also list translation-only engines, so they are not
// "AI" engines.
export const TRANSLATION_ENGINE_LABEL = 'Translation engine'

export const NO_KEY_ENGINES_HELP = 'Engines marked (no key) or (not set up) cannot run.'

// Instead of a dollar figure, for an engine whose server sets prices Baihe is not told.
export const PRICE_NOT_KNOWN = 'price not known'

/** Finished calls to such an engine. No spend figure includes them, so they are named beside it. */
export const unpricedCalls = (calls: number) => `${pluralLocale(calls, 'call')} with no known price`
export const plusUnpriced = (calls: number | undefined) => (calls ? `, plus ${unpricedCalls(calls)}` : '')

export const SERIES_HELP = 'Titles in one series share characters and glossary.'

export const NOTHING_STARTS_HELP = 'Nothing starts until you press Translate.'
