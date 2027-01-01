import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { YouTubeWatchPlayer } from './YouTubeWatchPlayer'

describe('YouTubeWatchPlayer', () => {
  const html = renderToStaticMarkup(
    <YouTubeWatchPlayer videoId="abcdefghijk" clockRef={{ current: null }} caption="Hello there." onUnplayable={() => undefined} />,
  )

  it('embeds only the validated id from the no-cookie host, without autoplay or YouTube full screen', () => {
    expect(html).toContain('src="https://www.youtube-nocookie.com/embed/abcdefghijk?enablejsapi=1&amp;playsinline=1&amp;rel=0&amp;fs=0"')
    expect(html).not.toContain('autoplay=1')
  })

  it('keeps the line in a strip beside the picture, not inside the frame box', () => {
    const frame = html.slice(html.indexOf('yt-watch-frame'), html.indexOf('</iframe>'))
    expect(frame).not.toContain('Hello there.')
    expect(html).toContain('Hello there.')
  })
})

describe('YouTubeWatchPlayer way out', () => {
  const render = (onUseSound?: () => void) => renderToStaticMarkup(
    <YouTubeWatchPlayer videoId="abcdefghijk" clockRef={{ current: null }} caption="" onUnplayable={() => undefined} onUseSound={onUseSound} />,
  )
  it('offers the sound instead when the title has sound, because a sign-in screen inside the player sends no error', () => {
    expect(render(() => undefined)).toContain('Use the sound instead')
    expect(render()).not.toContain('Use the sound instead')
  })
})
