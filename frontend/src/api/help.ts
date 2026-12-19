// Help API (/api/help). Ask needs jobs.start plus the engine check, like the Reader's AI tools, and
// answers 429 when busy. Only the question and earlier turns are sent: the server holds the guide.

import type { components } from './generated/schema'
import { postJson, type Fetch } from './client'

export type HelpAnswer = components['schemas']['HelpAnswer']
export type HelpAskRequest = components['schemas']['HelpAskRequest']

export const askHelp = (question: string, f?: Fetch) =>
  postJson<HelpAnswer>('/api/help/ask', { question, chat_history: [] } satisfies HelpAskRequest, f)
