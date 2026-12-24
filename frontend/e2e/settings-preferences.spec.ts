import { expect, test, type Page } from '@playwright/test'
import { openSettingsGroups } from './settingsNav'
import { guardWrites } from './mockHelpers'

// Settings > the persisted preferences (defaults for new dramas, spending,
// OCR, offline, downloads, server addresses). GET/POST
// /api/settings and the endpoint routes are mocked with a small stateful
// fixture; a catch-all aborts (and records) any other non-GET /api call,
// so nothing is written to the seeded library or its .env.

const PREFS = {
  default_engine: 'claude',
  default_locale: 'en-US',
  default_style_note: '',
  scene_aware_batches: true,
  scanlate_chapter_brief: true,
  scanlate_page_image: true,
  scanlate_cast_pictures: true,
  scanlate_sfx_gloss: true,
  quick_read_cover_pages: "",
  scanlate_match_text_color: false,
  scanlate_rect_layout: false,
  scanlate_hisam_erase: true,
  scanlate_ja_reader: 'auto',
  scanlate_detector: 'auto',
  episode_brief: true,
  stream_plain_prompt: true,
  ollama_cloud_default: false,
  translate_reply_guard: 'auto',
  novel_parallel_chapters: 3,
  claude_reasoning: 'default',
  openai_reasoning: 'default',
  openai_compatible_model: '',
  translate_alignment_check: true,
  episode_summary_engine: 'claude',
  monthly_cap_usd: null as number | null,
  spend_warning_usd: 20,
  confirm_paid_run_usd: 0,
  narration_pace: 0.9,
  max_upload_mb: 20480,
  member_upload_mb: 1024,
  ollama_num_ctx_override: 0,
  keep_free_vram_gb: 0,
  keep_free_ram_gb: 0,
  gpu_guard: true,
  second_hearing: false,
  gpu_guard_temp_c: 85,
  gpu_guard_stop_minutes: 2,
  whisper_model_path: '',
  ocr_backend: 'auto',
  speaker_model: 'pyannote',
  tesseract_cmd: '',
  cookies_browser: null as string | null,
  cookies_file: '',
  lncrawl_cmd: '',
  whisper_model_path_configured: false,
  tesseract_cmd_configured: false,
  cookies_file_configured: false,
  lncrawl_cmd_configured: false,
}

function overview() {
  return {
    engine_keys: { claude: false, ollama_url: false },
    gpu_limit_enabled: true,
    gpu_max_parallel: 1,
    notify_on_completion: false,
    use_gpu: false,
    gemini_free_tier: false,
    openai_compatible_free: null as boolean | null,
    openai_compatible_at_home: false,
    bulk_auto_resume: false,
    preferences: { ...PREFS },
    endpoints: { ollama_url: null as string | null, openai_compatible_url: null as string | null },
    upload_max_mb_from_env: false,
    effective_upload_max_mb: 20480,
    monthly_cap_env_usd: 0,
    effective_monthly_cap_usd: 0,
    month_spend_usd: 0,
    month_spend_counted_usd: 0,
    month_spend_reset_at: null as string | null,
    choices: {
      engines: ['claude', 'deepseek', 'gemini', 'ollama'],
      locales: ['en-US', 'en-GB', 'en-AU'],
      summary_engines: ['claude', 'deepseek', 'gemini'],
      ocr_backends: ['auto', 'manga_ocr', 'paddle', 'paddle_vl_manga', 'tesseract'],
      cookie_browsers: ['chrome', 'firefox', 'edge'],
    },
  }
}

async function mockSettings(page: Page) {
  const state = overview()
  const posts: { path: string; body: Record<string, unknown> }[] = []
  const unmocked = await guardWrites(page)
  await page.route('**/api/settings', (route) => {
    const r = route.request()
    if (r.method() === 'GET') return route.fulfill({ json: state })
    const body = r.postDataJSON() as Record<string, unknown>
    posts.push({ path: '/api/settings', body })
    Object.assign(state.preferences, body)
    if ('monthly_cap_usd' in body) state.effective_monthly_cap_usd = Number(body.monthly_cap_usd ?? 0)
    return route.fulfill({ json: state })
  })
  await page.route('**/api/settings/endpoints/**', (route) => {
    const path = new URL(route.request().url()).pathname
    const body = route.request().postDataJSON() as Record<string, unknown>
    posts.push({ path, body })
    const name = path.split('/')[4] as 'ollama_url'
    const url = path.endsWith('/clear') ? null : String(body.url)
    state.endpoints[name] = url
    state.engine_keys[name] = url !== null
    return route.fulfill({ json: { name, url, configured: url !== null } })
  })
  return { state, posts, unmocked }
}

// Defaults and Spending are Cards (the helper opens them); the rest are
// Sections (folds) inside the Offline, paths and limits Card or the Jobs and GPU Card.
const CARDS = ['Translation style', 'Spending', 'Server addresses']
const block = (page: Page, title: string) =>
  CARDS.includes(title)
    ? page.getByRole('region', { name: title, exact: true })
    : page.locator(`details.section:has(> summary > .section-title:text-is("${title}"))`)

async function open(page: Page, title: string) {
  if (CARDS.includes(title)) {
    const card = block(page, title)
    await expect(card).toBeVisible()
    return card
  }
  const section = page.locator(`details.section:has(> summary > .section-title:text-is("${title}"))`)
  await section.locator('summary').click()
  await expect(section).toHaveAttribute('open', '')
  return section
}

test('defaults for new titles save only what changed', async ({ page }) => {
  const { posts, unmocked } = await mockSettings(page)
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'Engines and keys')
  const s = await open(page, 'Translation style')
  await expect(s.getByRole('heading', { level: 3 })).toHaveText(['Style', 'Comics', 'Checks', 'Speed', 'Model reasoning'])
  await s.getByLabel('English variant', { exact: true }).selectOption('en-GB')
  await s.getByLabel('Style note', { exact: true }).fill('Keep it short.')
  await page.keyboard.press('Tab')
  await expect(s.getByRole('status')).toHaveText('✓ Saved')
  expect(posts).toEqual([
    { path: '/api/settings', body: { default_locale: 'en-GB' } },
    { path: '/api/settings', body: { default_style_note: 'Keep it short.' } },
  ])
  await expect(s.locator('.card-meta')).toHaveText('English (UK) · style note')
  expect(unmocked).toEqual([])
})

test('a tab left open never saves over text another tab saved', async ({ page }) => {
  const { state, posts, unmocked } = await mockSettings(page)
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'Engines and keys')
  const s = await open(page, 'Translation style')
  const note = s.getByLabel('Style note', { exact: true })
  const chapters = s.getByLabel('Chapters or scenes translated at once', { exact: true })

  // A field that could not be saved keeps its text while the page takes in what the other tab saved.
  await chapters.fill('lots')
  await page.keyboard.press('Tab')
  await expect(s.getByRole('alert')).toContainText('whole number')
  state.preferences.default_style_note = 'Keep it short.'
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(note).toHaveValue('Keep it short.')
  await expect(chapters).toHaveValue('lots')

  await chapters.fill('2')
  await page.keyboard.press('Tab')
  await expect(s.getByRole('status')).toHaveText('✓ Saved')
  expect(posts).toEqual([{ path: '/api/settings', body: { novel_parallel_chapters: 2 } }])

  // Text typed and taken back is not a change either.
  await note.fill('x')
  await note.fill('Keep it short.')
  await page.keyboard.press('Tab')
  state.preferences.default_style_note = 'Keep it formal.'
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(note).toHaveValue('Keep it formal.')
  expect(posts).toHaveLength(1)
  expect(unmocked).toEqual([])
})

test('spending, offline and OCR fields check input before saving', async ({ page }) => {
  const { posts, unmocked } = await mockSettings(page)
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'Costs')

  const spend = await open(page, 'Spending')
  await spend.getByLabel('Monthly cap', { exact: true }).fill('lots')
  await page.keyboard.press('Tab')
  await expect(spend.getByRole('alert')).toContainText('Enter an amount')
  expect(posts).toEqual([])
  await spend.getByLabel('Monthly cap', { exact: true }).fill('12.50')
  await page.keyboard.press('Tab')
  await expect(spend.getByTestId('cap-effective')).toHaveText('Cap in effect: $12.50 a month.')

  await openSettingsGroups(page, 'Advanced')
  const offline = await open(page, 'Offline models')
  await offline.getByLabel('Ollama context window', { exact: true }).fill('1.5')
  await page.keyboard.press('Tab')
  await expect(offline.getByRole('alert')).toContainText('whole number')
  await offline.getByLabel('Ollama context window', { exact: true }).fill('16384')
  await page.keyboard.press('Tab')
  await expect(offline.getByRole('status')).toHaveText('✓ Saved')
  await offline.getByLabel('Offline Whisper model folder', { exact: true }).fill('D:\\models\\whisper-small')
  await page.keyboard.press('Tab')
  await expect(offline.getByRole('status')).toHaveText('✓ Saved')

  // The keep-free-memory limits live in the Jobs and GPU card, in this one place.
  await openSettingsGroups(page, 'Transcription and jobs')
  const keepFree = await open(page, 'Keep free memory')
  await keepFree.getByLabel('Keep free graphics memory', { exact: true }).fill('4')
  await page.keyboard.press('Tab')
  await expect(keepFree.getByRole('status')).toHaveText('✓ Saved')
  await expect(page.getByLabel('Keep free graphics memory', { exact: true })).toHaveCount(1)
  // So do the pause-when-short-or-hot rows.
  await keepFree.getByLabel('Stop a running job after', { exact: true }).fill('5')
  await page.keyboard.press('Tab')
  await expect(keepFree.getByRole('status')).toHaveText('✓ Saved')
  await expect(keepFree.getByRole('switch', { name: 'Pause GPU jobs when the GPU is short of memory or hot' })).toBeChecked()

  await openSettingsGroups(page, 'Advanced')
  const ocr = await open(page, 'OCR')
  await ocr.getByLabel('Default backend', { exact: true }).selectOption('manga_ocr')
  await expect(ocr.getByRole('status')).toHaveText('✓ Saved')

  const locations = await open(page, 'Program locations')
  await locations.getByLabel('Tesseract program', { exact: true }).fill('  C:\\Tess\\tesseract.exe ')
  await page.keyboard.press('Tab')
  await expect(locations.getByRole('status')).toHaveText('✓ Saved')

  const dl = await open(page, 'Downloads')
  await dl.getByLabel('Cookies from browser', { exact: true }).selectOption('firefox')
  await page.keyboard.press('Tab')
  await expect(dl.getByRole('status')).toHaveText('✓ Saved')

  expect(posts.map((p) => p.body)).toEqual([
    { monthly_cap_usd: 12.5 },
    { ollama_num_ctx_override: 16384 },
    { whisper_model_path: 'D:\\models\\whisper-small' },
    { keep_free_vram_gb: 4 },
    { gpu_guard_stop_minutes: 5 },
    { ocr_backend: 'manga_ocr' },
    { tesseract_cmd: 'C:\\Tess\\tesseract.exe' },
    { cookies_browser: 'firefox' },
  ])
  expect(unmocked).toEqual([])
})

test('server addresses: a URL with a password is refused client-side; save and clear', async ({ page }) => {
  const { posts, unmocked } = await mockSettings(page)
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'Engines and keys')
  const s = await open(page, 'Server addresses')
  const ollama = s.getByTestId('endpoint-ollama_url')
  await ollama.getByLabel('Ollama URL', { exact: true }).fill('http://me:hunter2@192.168.1.5:11434')
  await page.keyboard.press('Enter')
  await expect(ollama.getByRole('alert')).toContainText('user name or password')
  expect(posts).toEqual([])
  await ollama.getByLabel('Ollama URL', { exact: true }).fill('http://192.168.1.5:11434')
  await page.keyboard.press('Enter')
  await expect(ollama.getByRole('status')).toHaveText('✓ Saved')
  await ollama.getByRole('button', { name: 'Clear' }).click()
  await ollama.getByRole('button', { name: 'Confirm clear' }).click()
  await expect(ollama.getByRole('status')).toHaveText('✓ Cleared')
  await expect(ollama.getByLabel('Ollama URL', { exact: true })).toHaveValue('')
  expect(posts).toEqual([
    { path: '/api/settings/endpoints/ollama_url', body: { url: 'http://192.168.1.5:11434', confirm: true } },
    { path: '/api/settings/endpoints/ollama_url/clear', body: { confirm: true } },
  ])
  expect(unmocked).toEqual([])
})

test('the theme is changed from the You menu, not from Settings', async ({ page }) => {
  await mockSettings(page)
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'Engines and keys')
  await expect(block(page, 'Translation style')).toBeVisible()
  await expect(page.getByRole('region', { name: 'Appearance', exact: true })).toHaveCount(0)
  await expect(page.locator('[aria-label="Display"]').getByLabel('Theme', { exact: true })).toHaveCount(0)
  await page.locator('details.you-menu > summary').click()
  await expect(page.locator('details.you-menu').getByRole('group', { name: 'Theme' })).toBeVisible()
})

test('away from the PC the PC-only preference blocks and their tabs are left out', async ({ page }) => {
  const { unmocked } = await mockSettings(page)
  await page.route('**/api/meta', (route) =>
    route.fulfill({ json: { app: 'baihe', api_version: '1', environment: 'development', local: false } }),
  )
  await page.goto('/#/settings')
  // The tab row is drawn once the settings arrive; checking for missing tabs before that proves nothing.
  await openSettingsGroups(page, 'Engines and keys')
  for (const name of ['Costs', 'Transcription and jobs', 'Alerts and connections', 'Advanced']) {
    await expect(page.getByRole('tab', { name })).toHaveCount(0)
  }
  // Updates stays: someone who may update Baihe can do it from away.
  await expect(page.getByRole('tab', { name: 'Updates' })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Translation style' })).toHaveCount(0)
  for (const name of ['Jobs and GPU', 'Offline, paths and limits', 'Developer Mode']) {
    await expect(page.getByRole('region', { name })).toHaveCount(0)
  }
  expect(unmocked).toEqual([])
})

test('a switch saves even while another field in the card holds a value that is not valid yet', async ({ page }) => {
  const { posts, unmocked } = await mockSettings(page)
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'Transcription and jobs')
  const keepFree = await open(page, 'Keep free memory')
  await keepFree.getByLabel('Keep free graphics memory', { exact: true }).fill('lots')
  const guard = keepFree.getByRole('switch', { name: 'Pause GPU jobs when the GPU is short of memory or hot' })
  await guard.click()
  await expect(keepFree.getByRole('status')).toHaveText('✓ Saved')
  expect(posts.map((p) => p.body)).toEqual([{ gpu_guard: false }])
  expect(unmocked).toEqual([])
})
