/** noticesContext: what the app shell's notices found, read once (NoticesProvider.tsx) for the bars above the page and for the bell. */
import { createContext } from 'react'

import type { Notice } from './noticeModel'

export const NoticesContext = createContext<readonly (Notice | null)[]>([])
