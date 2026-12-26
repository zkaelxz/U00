import { expect, test } from '@playwright/test'

import { SCREENS, SID, cue, expectSwitchKeepsItsSize, mockLive, openLive, openMoreOptions, pendingCue } from './liveMocks'
import { mockEmbedHosts } from './liveVideoMocks'
import { runClock } from './mockHelpers'

// Live page (#/live): start a session from a pasted link, watch lines
// arrive by polling, stop it. Every /api call is mocked (liveMocks.ts).

test('a chosen title is sent with Start, and None sends nothing extra', async ({ page }) => {
  const m = await mockLive(page)
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await live.getByLabel('Use glossary and packs from', { exact: true }).selectOption('t:7')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect.poll(() => m.posts.length).toBe(1)
  expect(m.posts[0].body).toMatchObject({ glossary_drama_id: 7 })
  expect(m.unmocked).toEqual([])
})

test('read chat is sent with Start and the chat shows beside the lines', async ({ page }) => {
  const m = await mockLive(page)
  m.state.status = 'running'
  m.state.chat = { state: 'reading', message: 'Reading the chat.', next_id: 2, messages: [
    { id: 1, author: 'Ann', text: '今天好开心', paid: '', sent_at: 0, translation: 'So happy today', state: 'done' },
    { id: 2, author: 'Bo', text: '加油', paid: '$5.00', sent_at: 0, translation: '', state: 'pending' },
  ] }
  const live = await openLive(page)
  await openMoreOptions(live)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=dQw4w9WgXcQ')
  await live.getByText('Advanced').click()
  await live.getByRole('switch', { name: 'Read chat' }).click()
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect.poll(() => m.posts.length).toBe(1)
  expect(m.posts[0].body).toMatchObject({ read_chat: true })
  const chat = live.getByTestId('live-chat')
  await expect(chat).toContainText('So happy today')
  await expect(chat).toContainText('$5.00')
  await expect(chat).toContainText('Translating…')
  expect(m.unmocked).toEqual([])
})

test('a failed check for a running session is shown, not swallowed', async ({ page }) => {
  const m = await mockLive(page)
  m.state.sessionsFail = true
  const live = await openLive(page)
  await expect(live.getByRole('alert')).toContainText('Could not check for a running live session.')
  expect(m.unmocked).toEqual([])
})

test('start, see lines arrive, stop', async ({ page }) => {
  const m = await mockLive(page)
  const live = await openLive(page)
  await openMoreOptions(live)
  await expect(page.getByRole('link', { name: 'Live' })).toHaveAttribute('aria-current', 'page')

  const start = live.getByRole('button', { name: 'Start', exact: true })
  await expect(start).toBeDisabled()
  await expect(live.getByText('Still needed: a stream link.')).toBeVisible()
  await live.getByLabel('Stream link', { exact: true }).fill('youtube.com/live')
  await expect(live.getByText(/full link starting with https/)).toBeVisible()
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await live.getByRole('radio', { name: 'Japanese' }).click()
  // Only engines with a key are offered; the first is picked.
  await expect(live.getByLabel('AI engine', { exact: true }).locator('option')).toHaveText(['DeepSeek (paid)', 'Fake'])
  // A paid engine with no monthly cap gets a per-session limit beside the engine.
  await expect(live.getByLabel('Spend limit', { exact: true })).toHaveValue('2')
  await live.getByLabel('Spend limit', { exact: true }).fill('5')

  await live.getByText('Advanced').click()
  await live.getByLabel('Chunk', { exact: true }).fill('30')
  await live.getByLabel('Stop after', { exact: true }).fill('15')
  await live.getByLabel('Use GPU for Whisper', { exact: true }).check()
  await start.click()

  await expect.poll(() => m.posts.length).toBe(1)
  expect(m.posts[0].body).toEqual({
    url: 'https://www.youtube.com/watch?v=abc', source_language: 'ja', whisper_size: 'small', segment_seconds: 30,
    overlap_seconds: 3, engine: 'deepseek', model: null, max_minutes: 15, spend_limit_usd: 5, use_gpu: true,
    reply_without_thinking: true,
  })
  expect(m.posts[0].headers['x-baihe-local']).toBe('1')

  // Queued: the one action is Cancel, and the form is locked.
  await expect(live.getByTestId('live-status')).toHaveText('Waiting for the GPU')
  await expect(live.getByRole('button', { name: 'Cancel', exact: true })).toBeVisible()
  await expect(live.getByLabel('Stream link', { exact: true })).toBeDisabled()

  m.state.status = 'running'
  m.state.message = 'Listening'
  await expect(live.getByText('Waiting for the first chunk…')).toBeVisible()
  m.state.cues = [cue(0), cue(1)]
  await expect(live.getByTestId('live-status')).toHaveText('Listening · 2 lines')
  m.state.cues = [cue(0), cue(1), cue(2)]
  const items = live.getByRole('list', { name: 'Live lines, newest first' }).getByRole('listitem')
  await expect(items).toHaveCount(3)
  await expect(items.first()).toContainText('0:40')
  await expect(items.first()).toContainText('Line 2')
  // Polls ask only for what's new.
  expect(m.polls).toContain('after=2')
  await page.screenshot({ path: `${SCREENS}/desktop-running.png`, fullPage: true })

  // Near the time limit the stop bar offers more time; once moved, the offer goes.
  await expect(live.getByTestId('live-extend')).toHaveCount(0)
  m.state.figures = { time_left_seconds: 290, can_extend: true }
  m.state.cues = [cue(0), cue(1), cue(2)]
  const extend = live.getByRole('button', { name: 'Add 60 min (5 min left)' })
  await expect(extend).toBeVisible()
  await extend.click()
  await expect.poll(() => m.extends).toBe(1)
  await expect(live.getByTestId('live-extend')).toHaveCount(0)

  await live.getByRole('button', { name: 'Stop', exact: true }).click()
  await expect(live.getByTestId('live-status')).toHaveText('Stopped · 3 lines')
  expect(m.posts[1].url).toContain(`/api/live/sessions/${SID}/stop`)
  await expect(items).toHaveCount(3)
  await expect(live.getByRole('button', { name: 'Start', exact: true })).toBeEnabled()
  expect(m.unmocked).toEqual([])
})

test('reopening the page shows the running session', async ({ page }) => {
  const m = await mockLive(page)
  m.state.sessions = [{ session_id: SID, status: 'running', engine: 'deepseek', cue_count: 1 }]
  m.state.status = 'running'
  m.state.message = 'Listening'
  m.state.cues = [cue(0)]
  const live = await openLive(page)
  await expect(live.getByTestId('live-status')).toHaveText('Listening · 1 line')
  await expect(live.getByRole('button', { name: 'Stop', exact: true })).toBeVisible()
  expect(m.unmocked).toEqual([])
})

const HOUSEHOLD = ['library.read', 'lines.read', 'lines.edit', 'jobs.start', 'jobs.cancel', 'review.use']

test('a refused start is explained', async ({ page }) => {
  const m = await mockLive(page, { remote: true, permissions: HOUSEHOLD })
  m.state.startStatus = 403
  const live = await openLive(page)
  await expect(live.getByText(/owner to allow importing from links/)).toBeVisible()
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(live.getByRole('alert')).toContainText('import from a link')
  expect(m.unmocked).toEqual([])
})

test('away from the PC, an account with the Delayed Live player right may choose it, and it starts off', async ({ page }) => {
  const m = await mockLive(page, { remote: true, permissions: [...HOUSEHOLD, 'media.import_url', 'engines.paid', 'live.delayed_player'] })
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  const option = live.getByLabel('Delayed player', { exact: true })
  await expect(option).not.toBeChecked()
  await option.click()
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect.poll(() => m.posts.length).toBe(1)
  expect(m.posts[0].body).toHaveProperty('delayed_player', true)
  expect(m.unmocked).toEqual([])
})

test('away from the PC, an account that may import links sees no permission hint and no delayed player', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('baihe.pref.live.options', JSON.stringify({ delayed_player: true })))
  const m = await mockLive(page, { remote: true, permissions: [...HOUSEHOLD, 'media.import_url', 'engines.paid'] })
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await expect(live.getByRole('button', { name: 'Start', exact: true })).toBeEnabled()
  await expect(live.getByText(/owner to allow importing from links/)).toHaveCount(0)
  await expect(live.getByText('Delayed player', { exact: true })).toHaveCount(0)
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect.poll(() => m.posts.length).toBe(1)
  expect(m.posts[0].body).not.toHaveProperty('delayed_player')
  expect(m.unmocked).toEqual([])
})

test('a member gets the link, language and glossary only; Start sends the defaults, not this browser\'s old picks', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('baihe.pref.live.options', JSON.stringify({ engine: 'deepseek', segment_seconds: 3, source_language: 'ja' })))
  const m = await mockLive(page, { remote: true, permissions: [...HOUSEHOLD, 'media.import_url'] })
  const live = await openLive(page)
  await expect(live.getByTestId('live-chosen-note')).toHaveText('The engine and the rest of the caption settings are chosen for you. Each session stops after 60 minutes.')
  await expect(live.getByText('Advanced')).toHaveCount(0)
  await expect(live.getByRole('radio', { name: 'Japanese' })).toBeChecked()
  await expect(live.getByTestId('live-glossary-title')).toBeVisible()
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect.poll(() => m.posts.length).toBe(1)
  expect(m.posts[0].body).toMatchObject({ source_language: 'ja', engine: 'ollama' })
  expect(m.posts[0].body).not.toMatchObject({ segment_seconds: 3 })
  expect(m.unmocked).toEqual([])
})

test('a refusal with its own reason shows that reason, not the permission text', async ({ page }) => {
  const m = await mockLive(page, { remote: true, permissions: [...HOUSEHOLD, 'media.import_url', 'engines.paid'] })
  m.state.startStatus = 403
  m.state.startMessage = 'Ollama cloud models send your text off this PC and use the owner\'s Ollama quota, so they need paid-engine permission or your own Ollama key (Settings > Your Ollama key).'
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(live.getByRole('alert')).toContainText('need paid-engine permission or your own Ollama key')
  await expect(live.getByRole('alert')).not.toContainText('import from a link')
  expect(m.unmocked).toEqual([])
})

test('a 403 while polling stops the polling and says why', async ({ page }) => {
  await page.clock.install()
  const m = await mockLive(page)
  m.state.sessions = [{ session_id: SID, status: 'running', engine: 'deepseek', cue_count: 0 }]
  let reads = 0
  await page.route(`**/api/live/sessions/${SID}?*`, (route) => {
    reads += 1
    return route.fulfill({ status: 403, json: { error: { code: 'forbidden', message: 'Not allowed.' } } })
  })
  // The hub needs two failed connects (the retry sits behind a 500 ms timer) before it falls back to polling.
  let streamTries = 0
  await page.route('**/api/events?*', (route) => {
    streamTries += 1
    return route.fulfill({ status: 429, json: { error: { code: 'rate_limited', message: 'No stream in this test.' } } })
  })
  const live = await openLive(page)
  await expect(live.getByRole('alert')).toContainText('owner')
  await expect.poll(async () => {
    await runClock(page, 1000)
    return streamTries
  }).toBeGreaterThanOrEqual(2)
  // Whether the fall-over lands before or after the first read, at most one extra read follows; wait for it to settle.
  let last = -1
  await expect.poll(async () => {
    await runClock(page, 500)
    await page.waitForLoadState('networkidle')
    const settled = reads === last
    last = reads
    return settled
  }).toBe(true)
  const seen = reads
  expect(seen).toBeLessThanOrEqual(2)
  await runClock(page, 5000)
  expect(reads).toBe(seen)
})

test('repeated read failures are surfaced, and clear when the feed returns', async ({ page }) => {
  // A fake clock: five failed reads 2 s apart took about 10 s of real time and flaked on a busy runner.
  await page.clock.install()
  const m = await mockLive(page)
  m.state.sessions = [{ session_id: SID, status: 'running', engine: 'deepseek', cue_count: 0 }]
  let fail = true
  await page.route(`**/api/live/sessions/${SID}?*`, (route) => fail
    ? route.fulfill({ status: 500, json: { error: { code: 'internal', message: 'Boom.' } } })
    : route.fulfill({ json: { session_id: SID, status: 'running', message: 'Listening', model: null, progress: 0, notes: [], cues: [], next_index: 0 } }))
  const live = await openLive(page)
  const alerts = async () => {
    await runClock(page, 2000)
    return live.getByRole('alert').count()
  }
  await expect.poll(alerts, { timeout: 15_000 }).toBe(1)
  fail = false
  await expect.poll(alerts, { timeout: 15_000 }).toBe(0)
})

test('Start stays disabled until the engine list has loaded', async ({ page }) => {
  await mockLive(page)
  let release: () => void = () => {}
  const held = new Promise<void>((r) => { release = r })
  // Hold the engines answer: a filled-in link must not enable Start yet.
  await page.route('**/api/translate/engines', async (route) => {
    await held
    await route.fallback()
  })
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  const start = live.getByRole('button', { name: 'Start', exact: true })
  await expect(live.getByText('Loading engines…')).toBeVisible()
  await expect(start).toBeDisabled()
  release()
  await expect(start).toBeEnabled()
})

test('the status names the stage, flags a long wait on Ollama, and says what a stop is waiting on', async ({ page }) => {
  const m = await mockLive(page)
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(live.getByTestId('live-status')).toHaveText('Waiting for the GPU')

  m.state.status = 'running'
  m.state.message = 'Chunk 1: transcribing with Whisper small (CPU)'
  await expect(live.getByTestId('live-status')).toHaveText('Chunk 1: transcribing with Whisper small (CPU) · 0 lines')
  m.state.message = 'Chunk 1: translating with translategemma:27b (Ollama) Still waiting on Ollama after 75 s: it may be loading the model.'
  await expect(live.getByTestId('live-status')).toContainText('Still waiting on Ollama after 75 s')

  // A stop that can't act at once says why, instead of "finishes the current step first".
  await page.route(`**/api/live/sessions/${SID}/stop`, (route) => {
    m.state.message = 'Cancelling... Whisper is still transcribing chunk 1 and cannot be interrupted mid-chunk; it stops when that finishes (there is no time estimate yet).'
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ session_id: SID, stopping: true }) })
  })
  await live.getByRole('button', { name: 'Stop', exact: true }).click()
  await expect(live.getByRole('button', { name: 'Stopping…' })).toBeDisabled()
  await expect(live.getByTestId('live-status')).toContainText('cannot be interrupted mid-chunk')
  expect(m.unmocked).toEqual([])
})

test('model picker: Ollama and translategemma:27b are the labelled default, and every other choice still works', async ({ page }) => {
  const m = await mockLive(page, { ollama: true })
  const live = await openLive(page)
  await openMoreOptions(live)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  const engine = live.getByLabel('AI engine', { exact: true })
  await expect(engine).toHaveValue('ollama')
  const model = live.getByLabel('Model', { exact: true })
  await expect(model.locator('option')).toHaveText(['llama3.1:8b', 'translategemma:27b (default)'])
  await expect(model).toHaveValue('translategemma:27b')
  // Asked again once the GPU default is known; the model asked about is the same.
  await expect.poll(() => [...new Set(m.ollamaChecks)]).toEqual(['translategemma:27b'])
  await expect(live.getByTestId('live-ollama-note')).toHaveCount(0)
  // Another engine without a model list: no picker, and the thinking switch is still offered for DeepSeek.
  await engine.selectOption('fake')
  await expect(model).toHaveCount(0)
  await engine.selectOption('ollama')
  await model.selectOption('llama3.1:8b')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect.poll(() => m.posts.length).toBe(1)
  expect(m.posts[0].body).toMatchObject({ engine: 'ollama', model: 'llama3.1:8b' })
  m.state.status = 'running'
  m.state.message = 'Listening'
  m.state.model = 'llama3.1:8b'
  await expect(live.getByTestId('live-status')).toHaveText('Listening · 0 lines · llama3.1:8b')
  await expect(model).toBeDisabled()
  expect(m.unmocked).toEqual([])
})

test('model picker: when Ollama offers the hosted 31B, it is the only choice and the default', async ({ page }) => {
  const m = await mockLive(page, { ollama: true })
  await page.route('**/api/translate/engines', (route) => route.fulfill({ json: { items: [{
    name: 'ollama', label: 'Ollama', free: true, key_configured: true,
    models: ['llama3.1:8b', 'translategemma:27b', 'gemma4:31b-cloud'], model_labels: {}, cloud_models: ['gemma4:31b-cloud'],
  }] } }))
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  const model = live.getByLabel('Model', { exact: true })
  await expect(model.locator('option')).toHaveText(['gemma4:31b-cloud (default)'])
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect.poll(() => m.posts.length).toBe(1)
  expect(m.posts[0].body).toMatchObject({ engine: 'ollama', model: 'gemma4:31b-cloud' })
})

test('default start sends Ollama with translategemma:27b and replies without thinking', async ({ page }) => {
  const m = await mockLive(page, { ollama: true })
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect.poll(() => m.posts.length).toBe(1)
  expect(m.posts[0].body).toMatchObject({ engine: 'ollama', model: 'translategemma:27b', reply_without_thinking: true })
})

test('Ollama missing: says so plainly, keeps the engine, and another engine can be picked', async ({ page }) => {
  const m = await mockLive(page, { ollama: true, ollamaMissing: true })
  const live = await openLive(page)
  await openMoreOptions(live)
  const note = live.getByTestId('live-ollama-note')
  await expect(note).toContainText('Ollama doesn\'t have the model translategemma:27b')
  await expect(note).toContainText('Pick another engine or model above')
  await expect(live.getByLabel('AI engine', { exact: true })).toHaveValue('ollama')
  await live.getByLabel('AI engine', { exact: true }).selectOption('deepseek')
  await expect(note).toHaveCount(0)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect.poll(() => m.posts.length).toBe(1)
  expect(m.posts[0].body).toMatchObject({ engine: 'deepseek' })
})

test('Reply without thinking: on by default, can be turned off, disabled with a note where unsupported', async ({ page }) => {
  const m = await mockLive(page, { ollama: true })
  const live = await openLive(page)
  await openMoreOptions(live)
  await live.getByText('Advanced').click()
  const toggle = live.getByRole('switch', { name: 'Reply without thinking' })
  await expect(toggle).toHaveAttribute('aria-checked', 'true')
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-checked', 'false')
  await toggle.click()
  await live.getByLabel('AI engine', { exact: true }).selectOption('fake')
  await expect(toggle).toBeDisabled()
  await expect(live.getByTestId('live-thinking-note')).toContainText("can't switch thinking off")
  await live.getByLabel('AI engine', { exact: true }).selectOption('deepseek')
  await expect(toggle).toBeEnabled()
  await toggle.click()
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect.poll(() => m.posts.length).toBe(1)
  expect(m.posts[0].body).toMatchObject({ engine: 'deepseek', reply_without_thinking: false })
})

test('model picker: a remembered model the engine no longer offers falls back to the default', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('baihe.pref.live.options', JSON.stringify({ engine: 'ollama', model: 'gone:1b' })))
  const m = await mockLive(page, { ollama: true })
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await expect(live.getByLabel('Model', { exact: true })).toHaveValue('translategemma:27b')
  await expect(live.getByTestId('live-model-note')).toContainText("default model will be used")
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect.poll(() => m.posts.length).toBe(1)
  expect(m.posts[0].body).toMatchObject({ engine: 'ollama', model: 'translategemma:27b' })
})

test('model picker: when the engine list fails to load, says the default model is used', async ({ page }) => {
  const m = await mockLive(page, { enginesFail: true })
  const live = await openLive(page)
  await openMoreOptions(live)
  await expect(live.getByTestId('live-model-note')).toHaveText("Couldn't load the model list; the engine's default model will be used.")
  await expect(live.getByTestId('live-echo-note')).toHaveCount(0)
  await expect(live.getByRole('link', { name: 'Add a key in Settings' })).toHaveAttribute('href', '#/settings')
  await expect(live.getByLabel('Model', { exact: true })).toHaveCount(0)
  await expect(live.getByRole('button', { name: 'Start', exact: true })).toBeDisabled()
  expect(m.posts).toEqual([])
})

test('the transcript shows first, then the translation fills the same line', async ({ page }) => {
  const m = await mockLive(page)
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=dQw4w9WgXcQ')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  m.state.status = 'running'
  m.state.message = 'Listening'
  m.state.cues = [cue(0), pendingCue(1)]
  const items = live.getByRole('list', { name: 'Live lines, newest first' }).getByRole('listitem')
  await expect(items).toHaveCount(2)
  await expect(items.first()).toContainText('第1句台词')
  await expect(items.first().getByTestId('live-translating')).toHaveText('translating…')
  await expect(items.last().getByTestId('live-translating')).toHaveCount(0)

  // The translation lands on line 1 only; the reader asks again from that line.
  m.state.cues = [cue(0), cue(1)]
  await expect(items.first()).toContainText('Line 1:')
  await expect(items).toHaveCount(2)
  expect(m.polls).toContain('after=1')
})

test('a stopped session leaves the transcript with a plain note', async ({ page }) => {
  const m = await mockLive(page)
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=dQw4w9WgXcQ')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  m.state.status = 'running'
  m.state.cues = [pendingCue(0)]
  await expect(live.getByTestId('live-translating')).toBeVisible()
  m.state.status = 'cancelled'
  m.state.cues = [{ ...pendingCue(0), translation: 'cancelled' }]
  await expect(live.getByTestId('live-untranslated')).toContainText('Not translated')
  await expect(live.getByText('第0句台词')).toBeVisible()
})

test('a switch inside a field keeps its own size', async ({ page }) => {
  await mockLive(page)
  const live = await openLive(page)
  await openMoreOptions(live)
  await live.getByText('Advanced').click()
  await expectSwitchKeepsItsSize(live)
})

test('the first Stop finishes what was captured, and Stop now ends it at once', async ({ page }) => {
  const m = await mockLive(page)
  m.state.sessions = [{ session_id: SID, status: 'running', engine: 'deepseek', cue_count: 1 }]
  m.state.status = 'running'
  m.state.message = 'Chunk 4: transcribing 20 s of audio with Whisper small (CPU)'
  m.state.cues = [cue(0), { ...cue(1), translated: '', translation: 'skipped' }]
  m.state.finishOnStop = true
  const live = await openLive(page)
  await expect(live.getByText('Not translated: skipped to keep up with the stream.')).toBeVisible()
  await live.getByRole('button', { name: 'Stop', exact: true }).click()
  m.state.notes = ['Stopping: the audio already captured is being captioned. Press Stop now to end at once.']
  const stopNow = live.getByRole('button', { name: 'Stop now', exact: true })
  await expect(stopNow).toBeEnabled()
  await expect(live.getByTestId('live-notes')).toContainText('Press Stop now')
  await stopNow.click()
  await expect(live.getByTestId('live-status')).toHaveText('Stopped · 2 lines')
  expect(m.posts.filter((p) => p.url.endsWith('/stop'))).toHaveLength(2)
  expect(m.unmocked).toEqual([])
})

test('large-v3-turbo is offered with what it costs, small stays the default', async ({ page }) => {
  await mockLive(page)
  const live = await openLive(page)
  await openMoreOptions(live)
  await live.getByText('Advanced').click()
  const select = live.getByLabel('Whisper model', { exact: true })
  await expect(select).toHaveValue('small')
  await expect(select.locator('option')).toHaveText(['tiny', 'base', 'small', 'medium', 'large-v3-turbo', 'large-v3', 'breeze-asr-25', 'ja-1.5b (not for this language)', 'thonburian-large-v3 (not for this language)'])
  await expect(select).toHaveAccessibleDescription(/large-v3-turbo is slower but more accurate/)
  await expect(select).toHaveAccessibleDescription(/about 2\.6 GB of graphics memory/)
  await expect(select).toHaveAccessibleDescription(/medium is slower and less accurate than turbo/)
})

test('no engine has a key: a link to Settings, and the Echo line only in Developer Mode', async ({ page }) => {
  const m = await mockLive(page)
  await page.route('**/api/translate/engines', (route) => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ items: [] }) }))
  const live = await openLive(page)
  await openMoreOptions(live)
  await expect(live.getByRole('link', { name: 'Add a key in Settings' })).toHaveAttribute('href', '#/settings')
  await expect(live.getByText('No engine with a key')).toHaveCount(0)
  await expect(live.getByTestId('live-echo-note')).toHaveCount(0)
  expect(m.unmocked).toEqual([])

  await page.route('**/api/developer-mode', (route) => route.fulfill({
    contentType: 'application/json',
    body: JSON.stringify({ developer_mode: true, engine: null, model: null, engine_choices: [] }),
  }))
  await page.reload()
  await expect(live.getByTestId('live-echo-note')).toHaveText('Echo (testing) is available in Developer Mode')
})

test('a missing Ollama is muted information until Start is pressed, then an alert', async ({ page }) => {
  await mockLive(page, { ollama: true, ollamaMissing: true })
  const live = await openLive(page)
  const note = live.getByTestId('live-ollama-note')
  await expect(note).toBeVisible()
  await expect(note).not.toHaveAttribute('role', 'alert')
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(note).toHaveAttribute('role', 'alert')
})

test('Stop on a session the server no longer has says it is gone and drops the Stop button', async ({ page }) => {
  const m = await mockLive(page)
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  m.state.status = 'running'
  m.state.message = 'Listening'
  await expect(live.getByTestId('live-status')).toHaveText('Listening · 0 lines')
  await page.route(`**/api/live/sessions/${SID}/stop`, (route) =>
    route.fulfill({ status: 404, json: { error: { code: 'not_found', message: 'No such live session.' } } }))
  await live.getByRole('button', { name: 'Stop', exact: true }).click()
  await expect(live.getByRole('alert')).toHaveText('That live session is gone (Baihe was restarted). Start a new one.')
  await expect(live.getByRole('button', { name: 'Stop', exact: true })).toHaveCount(0)
  await expect(live.getByRole('button', { name: 'Start', exact: true })).toBeVisible()
})

test('a Start refused because a session is already running shows that session and its Stop', async ({ page }) => {
  const m = await mockLive(page)
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  // Started elsewhere after this page loaded.
  m.state.startStatus = 409
  m.state.sessions = [{ session_id: SID, status: 'running', engine: 'deepseek', cue_count: 0 }]
  m.state.status = 'running'
  m.state.message = 'Listening'
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(live.getByRole('alert')).toHaveText('A live session is already running. Stop it first.')
  await expect(live.getByTestId('live-status')).toHaveText('Listening · 0 lines')
  await expect(live.getByRole('button', { name: 'Stop', exact: true })).toBeVisible()
})

test('a Start refused while a finished session is shown switches to the running one', async ({ page }) => {
  const m = await mockLive(page)
  m.state.sessions = [{ session_id: SID, status: 'done', engine: 'deepseek', cue_count: 1 }]
  m.state.status = 'done'
  m.state.cues = [cue(0)]
  // The finished session is read once more between the refusal and the list of sessions: the push stream gives up (its
  // second failure) only after the refusal, and the list then waits for the read that follows.
  let tries = 0
  await page.route('**/api/events?*', async (route) => {
    tries += 1
    if (tries === 2) await expect.poll(() => m.posts.length, { timeout: 15_000 }).toBe(1)
    return route.fallback()
  })
  const live = await openLive(page)
  await expect(live.getByTestId('live-status')).toHaveText('Finished · 1 line')
  const other = `live_${'2'.repeat(32)}`
  await page.route(`**/api/live/sessions/${other}?*`, (route) => route.fulfill({ json: {
    session_id: other, status: 'running', message: 'Listening', model: null, progress: 0, notes: [], cues: [], next_index: 0,
  } }))
  m.state.startStatus = 409
  m.state.sessions = [{ session_id: SID, status: 'done', engine: 'deepseek', cue_count: 1 },
    { session_id: other, status: 'running', engine: 'deepseek', cue_count: 0 }]
  let reads: number | null = null
  await page.route(/\/api\/live\/sessions(\?everyone=true)?$/, async (route) => {
    const before = reads
    if (route.request().method() === 'POST') reads = m.polls.length
    else if (before !== null) await expect.poll(() => m.polls.length).toBeGreaterThan(before)
    return route.fallback()
  })
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(live.getByTestId('live-status')).toHaveText('Listening · 0 lines')
  await expect(live.getByRole('alert')).toHaveText('A live session is already running. Stop it first.')
  await expect(live.getByRole('button', { name: 'Stop', exact: true })).toBeVisible()
})

test('the form offers and starts on what the server says, and a remembered choice still wins', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('baihe.pref.live.options', JSON.stringify({ overlap_seconds: 2 })))
  const m = await mockLive(page, {
    ollama: true,
    liveOptions: {
      whisper_sizes: ['small', 'medium'], max_minutes_range: [1, 30], default_model: 'translategemma:27b',
      defaults: { source_language: 'ja', whisper_size: 'medium', segment_seconds: 10, overlap_seconds: 3, max_minutes: 20, player_height: 480, spend_limit_usd: 2 },
    },
  })
  const live = await openLive(page)
  await openMoreOptions(live)
  await expect(live.getByLabel('Model', { exact: true })).toHaveValue('translategemma:27b')
  await expect(live.getByRole('radio', { name: 'Japanese' })).toBeChecked()
  await live.getByText('Advanced').click()
  await expect(live.getByLabel('Whisper model', { exact: true }).locator('option')).toHaveText(['small', 'medium'])
  await expect(live.getByLabel('Stop after', { exact: true })).toHaveAttribute('max', '30')
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=abc')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  await expect.poll(() => m.posts.length).toBe(1)
  expect(m.posts[0].body).toMatchObject({
    model: 'translategemma:27b', source_language: 'ja', whisper_size: 'medium', segment_seconds: 10, overlap_seconds: 2, max_minutes: 20,
  })
  expect(m.unmocked).toEqual([])
})

test('watching: stream chips switch sessions, lines scroll in their own box with a new-lines button, and Chat is a tab', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  const m = await mockLive(page)
  await mockEmbedHosts(page)
  const other = `live_${'2'.repeat(32)}`
  const row = (id: string, language: string) => ({ session_id: id, status: 'running', engine: 'deepseek', cue_count: 0, source_language: language, stream: { kind: 'youtube', id: 'abcdefghijk' } })
  m.state.chat = { state: 'reading', message: 'Reading the chat.', next_id: 1, messages: [
    { id: 1, author: 'Ann', text: '今天好开心', paid: '', sent_at: 0, translation: 'So happy today', state: 'done' },
  ] }
  await page.route(`**/api/live/sessions/${other}?*`, (route) => route.fulfill({ json: {
    session_id: other, status: 'running', message: 'Listening', model: null, progress: 0, notes: [], cues: [], next_index: 0,
  } }))
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=dQw4w9WgXcQ')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  m.state.sessions = [row(SID, 'zh'), row(other, 'ja')]
  m.state.status = 'running'
  m.state.message = 'Listening'
  m.state.cues = Array.from({ length: 30 }, (_, i) => cue(i))
  await expect(live.getByTestId('live-status')).toHaveText('Listening · 30 lines')

  // Two running streams: a chip each, the one watched selected.
  const chips = live.getByRole('tab', { name: /Chinese|Japanese/ })
  // The chips come from the running-sessions poll (every 10 s); the second session was added after its first read.
  await expect(chips).toHaveCount(2, { timeout: 15_000 })
  await expect(live.getByRole('tab', { name: 'Chinese · YouTube' })).toHaveAttribute('aria-selected', 'true')

  // The lines scroll inside their own box; scrolled away from the newest, new lines wait under a button.
  const box = live.getByLabel('Live lines', { exact: true })
  // Until the scroll event is delivered the app still has the reader at the newest line, and lines arriving first are not counted as new.
  await box.evaluate((el) => new Promise<void>((done) => {
    el.addEventListener('scroll', () => done(), { once: true })
    el.scrollTop = 300
  }))
  await expect.poll(() => box.evaluate((el) => el.scrollTop)).toBeGreaterThan(100)
  m.state.cues = Array.from({ length: 33 }, (_, i) => cue(i))
  const fresh = live.getByTestId('live-new-lines')
  await expect(fresh).toHaveText('3 new lines')
  await fresh.click()
  await expect.poll(() => box.evaluate((el) => el.scrollTop)).toBeLessThan(24)
  await expect(fresh).toHaveCount(0)

  // Viewing options: a larger text size grows the translation, and Show original hides the transcript under it.
  const translation = box.locator('.live-en').first()
  const before = await translation.evaluate((el) => parseFloat(getComputedStyle(el).fontSize))
  await live.getByRole('radio', { name: 'Large' }).click()
  await expect(live.getByRole('radio', { name: 'Large' })).toHaveAttribute('aria-checked', 'true')
  expect(await translation.evaluate((el) => parseFloat(getComputedStyle(el).fontSize))).toBeGreaterThan(before)
  const large = await translation.evaluate((el) => parseFloat(getComputedStyle(el).fontSize))
  await live.getByRole('radio', { name: 'XL', exact: true }).click()
  expect(await translation.evaluate((el) => parseFloat(getComputedStyle(el).fontSize))).toBeGreaterThan(large)
  await expect(box.locator('.live-src').first()).toBeVisible()
  await live.getByRole('switch', { name: 'Show original' }).click()
  await expect(box.locator('.live-src').first()).toBeHidden()
  await live.getByRole('switch', { name: 'Show original' }).click()
  await live.getByRole('radio', { name: 'Medium' }).click()

  // TV mode: the session fills the screen with only the lines and a bar with Exit; Esc leaves it and the choice is remembered.
  await page.clock.install()
  await live.getByTestId('live-tv-enter').click()
  const tv = page.locator('.live-watch[data-tv]')
  await expect(tv).toBeVisible()
  expect(await tv.evaluate((el) => getComputedStyle(el).position)).toBe('fixed')
  await expect(page.getByRole('button', { name: 'Exit TV mode' })).toBeVisible()
  await expect(live.getByRole('button', { name: 'Stop', exact: true })).toHaveCount(0)
  // The bar stays while the pointer rests on it, hides after idle time away from it, a mouse click on the picture never hides it, and a touch tap shows and hides it.
  const bar = page.locator('.live-tv-bar')
  await bar.getByRole('radio', { name: 'Large', exact: true }).hover()
  await page.clock.runFor(20_000)
  await expect(bar).toHaveAttribute('data-shown', 'true')
  await page.mouse.move(300, 100)
  await page.clock.runFor(9_000)
  await expect(bar).not.toHaveAttribute('data-shown', 'true')
  await page.mouse.move(310, 110)
  await expect(bar).toHaveAttribute('data-shown', 'true')
  await page.mouse.click(310, 110)
  // Time for a wrong hide to reach the page, so the check after it cannot pass early.
  await page.clock.runFor(1_000)
  await expect(bar).toHaveAttribute('data-shown', 'true')
  await page.clock.runFor(9_000)
  await expect(bar).not.toHaveAttribute('data-shown', 'true')
  // A synthetic press: the desktop project has no touch screen.
  const tap = () => tv.dispatchEvent('pointerdown', { pointerType: 'touch', bubbles: true })
  await tap()
  await expect(bar).toHaveAttribute('data-shown', 'true')
  await tap()
  await expect(bar).not.toHaveAttribute('data-shown', 'true')
  // Quiet after that tap: a pointer move leaves it hidden, a click brings it back.
  await page.mouse.move(320, 120)
  await expect(bar).not.toHaveAttribute('data-shown', 'true')
  await page.mouse.down()
  await page.mouse.up()
  await expect(bar).toHaveAttribute('data-shown', 'true')
  await bar.getByRole('button', { name: 'Hide controls' }).click()
  await page.mouse.move(330, 130)
  await expect(bar).not.toHaveAttribute('data-shown', 'true')
  await page.keyboard.press('ArrowLeft')
  await expect(bar).toHaveAttribute('data-shown', 'true')
  await page.keyboard.press('Escape')
  await expect(tv).toHaveCount(0)
  await expect(live.getByTestId('live-tv-enter')).toBeVisible()

  // Chat is a tab beside Lines: hidden until chosen.
  await expect(live.getByTestId('live-chat')).toBeHidden()
  await live.getByRole('tab', { name: 'Chat', exact: true }).click()
  await expect(live.getByTestId('live-chat')).toContainText('So happy today')

  await live.getByRole('tab', { name: 'Japanese · YouTube' }).click()
  await expect(live.getByTestId('live-status')).toHaveText('Listening · 0 lines')
  await page.screenshot({ path: `${SCREENS}/desktop-watching.png` })
  expect(m.unmocked).toEqual([])
})

test('Hide controls leaves the picture and the lines, is remembered, and Show controls brings the rest back', async ({ page }) => {
  const m = await mockLive(page)
  await mockEmbedHosts(page)
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=dQw4w9WgXcQ')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  m.state.status = 'running'
  m.state.message = 'Listening'
  m.state.cues = [cue(0), cue(1)]
  await expect(live.getByTestId('live-status')).toHaveText('Listening · 2 lines')
  await expect(live.getByText('Viewing options')).toBeVisible()

  await live.getByTestId('live-focus-toggle').click()
  await expect(live.getByText('Viewing options')).toBeHidden()
  await expect(live.getByTestId('live-status')).toBeHidden()
  await expect(page.getByRole('heading', { name: 'Live', level: 1 })).toBeHidden()
  await expect(page.locator('iframe[title="Stream video"]')).toHaveCount(1)
  await expect(live.locator('.live-en').first()).toBeVisible()
  await expect(live.getByRole('button', { name: 'Stop', exact: true })).toBeVisible()
  await expect.poll(() => page.evaluate(() => localStorage.getItem('baihe.pref.live.focus'))).toBe('true')

  // A warning from the stream stays on screen in the focused view.
  m.state.figures = { reconnect_attempt: 1 }
  m.state.notes = ['Lost the stream, trying again']
  await expect(live.getByTestId('live-status')).toBeVisible({ timeout: 15_000 })
  await expect(live.getByTestId('live-notes')).toBeVisible()

  await live.getByTestId('live-focus-toggle').click()
  await expect(live.getByText('Viewing options')).toBeVisible()
  await expect(live.getByTestId('live-status')).toBeVisible()
  expect(m.unmocked).toEqual([])
})

test('a stopped session with many lines keeps them in a scroll box instead of stretching the page', async ({ page }) => {
  const m = await mockLive(page)
  await mockEmbedHosts(page)
  const live = await openLive(page)
  await live.getByLabel('Stream link', { exact: true }).fill('https://www.youtube.com/watch?v=dQw4w9WgXcQ')
  await live.getByRole('button', { name: 'Start', exact: true }).click()
  m.state.status = 'running'
  m.state.cues = Array.from({ length: 60 }, (_, i) => cue(i))
  await expect(live.getByTestId('live-status')).toContainText('60 lines')
  m.state.status = 'done'
  await expect(live.getByRole('button', { name: 'Stop', exact: true })).toHaveCount(0)
  const box = live.locator('.live-cues-box')
  const { client, scroll } = await box.evaluate((el) => ({ client: el.clientHeight, scroll: el.scrollHeight }))
  expect(scroll).toBeGreaterThan(client)
  expect(client).toBeLessThanOrEqual(520)
})

test("Show everyone's sessions is a switch that lists every account's sessions", async ({ page }) => {
  await mockLive(page)
  const live = await openLive(page)
  const everyone = live.getByRole('switch', { name: "Show everyone's sessions" })
  await expect(everyone).toHaveAttribute('aria-checked', 'false')
  const asked = page.waitForRequest((r) => r.url().endsWith('/api/live/sessions?everyone=true'))
  await everyone.click()
  await asked
  await expect(everyone).toHaveAttribute('aria-checked', 'true')
})
