import { expect, test, type Page } from '@playwright/test'

import { expectTargetsAtLeast44, installHitArea } from './hitArea'
import { expectNoSidewaysScroll, guardWrites, json } from './mockHelpers'
import { openSettingsGroups } from './settingsNav'

// Settings > OpenAI-compatible server. The settings the page reads are the seeded API's own with this
// server's fields replaced, because that API never reads an address from .env. Every write, and every
// call that would reach the server, is answered here and recorded.
const HOME = 'http://192.168.1.20:1234/v1'
const PUBLIC = 'http://llm.example.com/v1'
const UNREACHABLE = 'The OpenAI-compatible server did not answer. Check that it is running and that its address in Settings is right.'

const card = (page: Page) => page.getByRole('region', { name: 'OpenAI-compatible server', exact: true })

async function mockServer(page: Page, start: { address?: string; model?: string } = {}) {
  const server = { address: start.address ?? null, key: false, model: start.model ?? '', up: true }
  const sent: { path: string; body: Record<string, unknown> }[] = []
  const unmocked = await guardWrites(page)
  const overview = async () => {
    const real = await (await page.request.get('/api/settings')).json()
    return {
      ...real,
      engine_keys: { ...real.engine_keys, openai_compatible: server.key, openai_compatible_url: server.address !== null },
      endpoints: { ...real.endpoints, openai_compatible_url: server.address },
      preferences: { ...real.preferences, openai_compatible_model: server.model },
      openai_compatible_free: server.address === null ? null : server.address === HOME,
      openai_compatible_at_home: server.address === HOME,
    }
  }
  const answer = (path: string | RegExp, reply: (path: string, body: Record<string, unknown>) => unknown) =>
    page.route(path, async (route) => {
      const r = route.request()
      if (r.method() === 'GET') return route.fallback()
      const at = new URL(r.url()).pathname
      const body = r.postDataJSON() as Record<string, unknown>
      sent.push({ path: at, body })
      return json(route, await reply(at, body))
    })

  await page.route('**/api/settings', async (route) => (route.request().method() === 'GET' ? json(route, await overview()) : route.fallback()))
  await answer('**/api/settings', (_, body) => {
    server.model = String(body.openai_compatible_model)
    return overview()
  })
  await answer('**/api/settings/endpoints/openai_compatible_url**', (at, body) => {
    const next = at.endsWith('/clear') ? null : String(body.url)
    const key_removed = server.key && next !== server.address
    Object.assign(server, { address: next, key: server.key && !key_removed })
    return { name: 'openai_compatible_url', url: next, configured: next !== null, key_removed }
  })
  await answer('**/api/settings/keys/openai_compatible', () => {
    server.key = true
    return { engine: 'openai_compatible', configured: true }
  })
  await answer('**/api/settings/engine-routing/engines/openai_compatible/test', async () => {
    const routing = await (await page.request.get('/api/settings/engine-routing')).json()
    const row = routing.engines.find((e: { engine: string }) => e.engine === 'openai_compatible')
    const last_test = { ok: server.up, tested_at: new Date().toISOString(), error: server.up ? null : UNREACHABLE }
    return { ...row, key_configured: true, status: server.up ? 'working' : 'failed', last_test }
  })
  await page.route('**/api/settings/engine-routing/compatible-models', (route) =>
    server.up
      ? json(route, { models: ['qwen/qwen3-8b', 'gemma-3-12b'], hidden: 1 })
      : json(route, { error: { code: 'dependency_unavailable', message: UNREACHABLE } }, 503))
  return { server, sent, unmocked }
}

const open = async (page: Page) => {
  await page.goto('/#/settings')
  await openSettingsGroups(page, 'Engines and keys')
  await expect(card(page)).toBeVisible()
}

test('set up a server at home, test it, then move to one on the internet', async ({ page }) => {
  const { sent, unmocked } = await mockServer(page)
  await open(page)
  const c = card(page)

  // Nothing but the address is asked for until there is a server to ask about.
  await expect(c.getByText('Not set', { exact: true })).toBeVisible()
  await expect(c.getByRole('button', { name: 'Test connection' })).toHaveCount(0)
  const address = c.getByRole('textbox', { name: 'Server address' })
  await address.fill('192.168.1.20:1234/v1')
  await address.press('Enter')
  await expect(c.getByRole('alert')).toContainText('Start the address with http:// or https://')
  expect(sent).toEqual([])

  await address.fill(HOME)
  await address.press('Enter')
  await expect(c.getByTestId('compatible-cost')).toContainText('Free: this server is on your PC or home network.')
  await expect(c.getByRole('button', { name: 'Test connection' })).toBeDisabled()

  await c.getByRole('button', { name: 'List models' }).click()
  await expect(c.getByText("The server lists 2 models. 1 more has a name Baihe can't use.")).toBeVisible()
  await c.getByLabel('Models on this server').selectOption('qwen/qwen3-8b')
  await expect(c.getByRole('textbox', { name: 'Model name' })).toHaveValue('qwen/qwen3-8b')
  await c.getByRole('button', { name: 'Test connection' }).click()
  await expect(c.getByText('Connected: the model answered.')).toBeVisible()

  // What the server said to the last key says nothing about this one; a half-typed name is the person's own.
  await c.getByRole('textbox', { name: 'Model name' }).fill('gemma')
  await c.getByRole('button', { name: 'Set a key' }).click()
  await c.getByLabel('OpenAI-compatible server key', { exact: true }).fill('not-a-real-key')
  await c.getByRole('button', { name: 'Save key' }).click()
  await expect(c.getByTestId('compatible-key')).toHaveText('Set')
  await expect(c.getByText('Connected: the model answered.')).toHaveCount(0)
  await expect(c.getByLabel('Models on this server')).toHaveCount(0)
  await expect(c.getByText('The server lists 2 models.')).toHaveCount(0)
  await expect(c.getByRole('textbox', { name: 'Model name' })).toHaveValue('gemma')

  // The key belongs to the server it was typed for, and a public one is paid.
  await address.fill(PUBLIC)
  await address.press('Enter')
  await expect(c.getByText("The old server's key was removed")).toBeVisible()
  await expect(c.getByTestId('compatible-key')).toHaveText('None')
  await expect(c.getByTestId('compatible-cost')).toContainText("the monthly cap can't stop this engine's own spending")
  await expect(c.getByText('your text and key travel unencrypted')).toBeVisible()

  expect(sent).toEqual([
    { path: '/api/settings/endpoints/openai_compatible_url', body: { url: HOME, confirm: true } },
    { path: '/api/settings', body: { openai_compatible_model: 'qwen/qwen3-8b' } },
    { path: '/api/settings/engine-routing/engines/openai_compatible/test', body: {} },
    { path: '/api/settings/keys/openai_compatible', body: { value: 'not-a-real-key', confirm: true } },
    { path: '/api/settings/endpoints/openai_compatible_url', body: { url: PUBLIC, confirm: true } },
  ])
  expect(unmocked).toEqual([])
})

test('a server that does not answer says so in plain words, and the engine list leads to its card', async ({ page }) => {
  const { server, unmocked } = await mockServer(page, { address: HOME, model: 'qwen/qwen3-8b' })
  server.up = false
  await open(page)
  const c = card(page)
  await c.getByRole('button', { name: 'Test connection' }).click()
  await expect(c.getByRole('alert')).toHaveText(UNREACHABLE)
  await c.getByRole('button', { name: 'List models' }).click()
  await expect(c.getByRole('alert')).toHaveText([UNREACHABLE, UNREACHABLE])

  await c.locator('summary').first().click()
  await expect(c.getByRole('textbox', { name: 'Server address' })).toBeHidden()
  await page.getByTestId('engine-openai_compatible').getByRole('link', { name: /the OpenAI-compatible server$/ }).click()
  await expect(c.getByRole('textbox', { name: 'Server address' })).toBeVisible()
  expect(unmocked).toEqual([])
})

test('the card fits a phone with 44px controls', async ({ page }) => {
  await installHitArea(page)
  await page.setViewportSize({ width: 390, height: 844 })
  await mockServer(page, { address: PUBLIC, model: 'a-provider/a-model-with-a-long-name-of-the-kind-hosts-like:free' })
  await open(page)
  await card(page).getByRole('button', { name: 'List models' }).click()
  await expect(card(page).getByText("isn't in the server's list")).toBeVisible()
  await card(page).getByRole('button', { name: 'Set a key' }).click()
  await expectNoSidewaysScroll(page)
  await expectTargetsAtLeast44(card(page), 'button, input, select', { nonEmpty: true })
})
