import { expect, test } from '@playwright/test'

import { SCREENS, SID, cue, mockLive, openLive, openMoreOptions } from './liveMocks'
import { mockEmbedHosts } from './liveVideoMocks'

// Live page: the "Delayed player" option plays the server's rolling copy
// instead of the YouTube embed. The test browser cannot decode H.264, so this
// covers the wiring (the start request, the wait for the recording, the player
// files requested by name, the embed staying away); playback is checked on a PC.

const YT = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
const PLAYLIST = '#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:0\n'
const MASTER = '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="audio",DEFAULT=YES,AUTOSELECT=YES,URI="audio.m3u8"\n'
  + '#EXT-X-STREAM-INF:BANDWIDTH=2000000,AUDIO="a"\nvideo.m3u8\n'

test('the delayed player replaces the embed once the recording is ready', async ({ page }) => {
  await page.addInitScript(() => { (window as unknown as { BaiheShell: unknown }).BaiheShell = { get: (n: string) => n === 'pip_diag_on', set: () => {} } })
  const m = await mockLive(page)
  await mockEmbedHosts(page)
  const asked: string[] = []
  await page.route(`**/api/live/player/${SID}/*`, (route) => {
    const name = new URL(route.request().url()).pathname.split('/').pop() ?? ''
    asked.push(name)
    return route.fulfill({ status: 200, contentType: 'application/vnd.apple.mpegurl', body: name === 'master.m3u8' ? MASTER : PLAYLIST })
  })
  const live = await openLive(page)
  await openMoreOptions(live)
  await live.getByLabel('Stream link', { exact: true }).fill(YT)
  await live.getByText('Advanced').click()
  await live.getByLabel('Delayed player', { exact: true }).click()
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  expect(m.posts[0].body).toMatchObject({ delayed_player: true })

  m.state.status = 'running'
  m.state.message = 'Listening'
  m.state.cues = [cue(0), cue(1)]
  m.state.figures = { delayed_player: true }
  await expect(live.getByTestId('live-status')).toHaveText('Listening · 2 lines')
  // Not ready yet: a note, no player files requested, and the embed is not used at all.
  await expect(live.getByTestId('live-video-note')).toHaveText('Preparing the delayed player…')
  expect(asked).toEqual([])
  await expect(page.locator('iframe[title="Stream video"]')).toHaveCount(0)

  m.state.figures = { delayed_player: true, player_ready: true }
  await expect.poll(() => asked.includes('master.m3u8'), { timeout: 15_000 }).toBe(true)
  await expect(live.getByTestId('live-delayed-video')).toHaveCount(1)
  // Captions are on: the video's own full-screen control, which would leave them behind, is hidden.
  await expect(live.getByTestId('live-delayed-video')).toHaveAttribute('controlslist', 'nofullscreen')
  // The delayed player always sets its own delay: the line says so, with no slider or switch to change it.
  await expect(live.getByTestId('live-delay-mode')).toContainText('Video delay: auto')
  await expect(live.getByLabel('Video delay', { exact: true })).toHaveCount(0)
  await page.screenshot({ path: `${SCREENS}/desktop-delayed-player.png`, fullPage: true })

  // The phone app's small window shows the video's state, for a screenshot from the phone; it is gone after.
  await page.evaluate(() => document.documentElement.classList.add('shell-pip'))
  await expect(page.locator('.live-pip-stats')).toContainText('frames +')
  // The picture must have a height in the small window: the card's auto grid row used to collapse it to 0.
  expect((await page.locator('.live-video-frame').boundingBox())?.height ?? 0).toBeGreaterThan(50)
  await page.evaluate(() => document.documentElement.classList.remove('shell-pip'))
  await expect(page.locator('.live-pip-stats')).toHaveCount(0)

  // A stream break stopped the recorders and they could not start again: the site's embed takes over.
  m.state.figures = { delayed_player: true, player_ready: false, player_stopped: true }
  await expect(page.locator('iframe[title="Stream video"]')).toHaveCount(1)
  await expect(live.getByTestId('live-delayed-video')).toHaveCount(0)
  // Started again after the reconnect: back to the delayed player.
  m.state.figures = { delayed_player: true, player_ready: true }
  await expect(live.getByTestId('live-delayed-video')).toHaveCount(1)

  await live.getByRole('button', { name: 'Stop', exact: true }).click()
  await expect(live.getByTestId('live-status')).toHaveText('Stopped · 2 lines')
  await expect(live.getByTestId('live-delayed-video')).toHaveCount(0)
})

test('without the option the embed is used and the start request does not ask for the player', async ({ page }) => {
  const m = await mockLive(page)
  await mockEmbedHosts(page)
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill(YT)
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  expect(m.posts[0].body).not.toHaveProperty('delayed_player')
  m.state.status = 'running'
  m.state.cues = [cue(0)]
  await expect(page.locator('iframe[title="Stream video"]')).toHaveCount(1)
  await expect(live.getByTestId('live-delayed-video')).toHaveCount(0)
})

test('a session that records no copy keeps the embed even when the form has the option on', async ({ page }) => {
  // Started elsewhere (another tab, a followed channel): the status says so, whatever this form holds.
  const m = await mockLive(page)
  await mockEmbedHosts(page)
  const live = await openLive(page)
  await openMoreOptions(live)
  await live.getByLabel('Stream link', { exact: true }).fill(YT)
  await live.getByText('Advanced').click()
  await live.getByLabel('Delayed player', { exact: true }).click()
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  m.state.status = 'running'
  m.state.cues = [cue(0), cue(1)]
  m.state.figures = { delayed_player: false }
  await expect(page.locator('iframe[title="Stream video"]')).toHaveCount(1)
  await expect(live.getByTestId('live-delayed-video')).toHaveCount(0)
  await expect(live.getByText('Preparing the delayed player…')).toHaveCount(0)
})

test('the picture size shows with the delayed player and is sent at Start', async ({ page }) => {
  const m = await mockLive(page)
  await mockEmbedHosts(page)
  const live = await openLive(page)
  await openMoreOptions(live)
  await live.getByLabel('Stream link', { exact: true }).fill(YT)
  await live.getByText('Advanced').click()
  await expect(live.getByLabel('Delayed player quality', { exact: true })).toHaveCount(0)
  await page.screenshot({ path: `${SCREENS}/desktop-quality-before.png`, fullPage: true })

  await live.getByLabel('Delayed player', { exact: true }).click()
  const size = live.getByLabel('Delayed player quality', { exact: true })
  await expect(size).toHaveValue('480')
  await size.selectOption('720')
  await page.screenshot({ path: `${SCREENS}/desktop-quality-after.png`, fullPage: true })
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  expect(m.posts[0].body).toMatchObject({ delayed_player: true, player_height: 720 })
})

test('when the player code fails to load, the note says to reload, not that the browser cannot play it', async ({ page }) => {
  const m = await mockLive(page)
  await mockEmbedHosts(page)
  // The hls.js chunk is missing: offline, or the app was updated under this page.
  await page.route(/\/assets\/hls[-.][^/]*\.js$/, (route) => route.abort())
  await page.route(`**/api/live/player/${SID}/*`, (route) => route.fulfill({ status: 200, contentType: 'application/vnd.apple.mpegurl', body: MASTER }))
  const live = await openLive(page)
  await openMoreOptions(live)
  await live.getByLabel('Stream link', { exact: true }).fill(YT)
  await live.getByText('Advanced').click()
  await live.getByLabel('Delayed player', { exact: true }).click()
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  m.state.status = 'running'
  m.state.cues = [cue(0)]
  m.state.figures = { delayed_player: true, player_ready: true }
  await expect(live.getByTestId('live-video-note')).toHaveText("The delayed player couldn't load. Reload the page to try again.")
})
