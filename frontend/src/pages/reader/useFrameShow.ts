// Tells the reader page's frame which side of each line to show. The page holds both sides, so a change is a message and
// never a reload that would lose the place; a freshly loaded frame is told again.
import { useCallback, useEffect, type RefObject } from 'react'

import type { ReaderShow } from './readerPrefsStore'

export function useFrameShow(frameRef: RefObject<HTMLIFrameElement | null>, show: ReaderShow, afterLoad: () => void) {
  const send = useCallback(() => frameRef.current?.contentWindow?.postMessage({ baiheReader: 'show', mode: show }, '*'), [frameRef, show])
  useEffect(send, [send])
  return useCallback(() => {
    afterLoad()
    send()
  }, [afterLoad, send])
}
