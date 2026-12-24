/// <reference types="node" />
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { describe, expect, it } from 'vitest'

const read = (path: string) => readFileSync(new URL(path, import.meta.url), 'utf8').replaceAll('\r\n', '\n')
const boot = read('../public/boot.js')
const sheets = { frost: read('./index.css'), soft: read('./soft.css') }

/** --bg in the rule of `sheet` whose selector is exactly `selector`, indentation included (a rule in an @media is indented). */
function bg(sheet: keyof typeof sheets, selector: string): string {
  const [, rule] = sheets[sheet].split(`\n${selector} {`)
  const value = rule?.slice(0, rule.indexOf('}')).match(/--bg:\s*([^;]+);/)?.[1]
  expect(value, `${sheet}: ${selector}`).toMatch(/^#[0-9a-f]{6}$/)
  return value!
}

/** What boot.js leaves in the page's theme-color for these saved choices. */
function bar(saved: { theme?: string; style?: string }, systemDark: boolean, storageBlocked = false): string {
  const attrs = new Map<string, string>()
  let color = ''
  runInNewContext(boot, {
    localStorage: {
      getItem: (key: string) => {
        if (storageBlocked) throw new Error('blocked')
        return { 'baihe.theme': saved.theme, 'baihe.style': saved.style }[key] ?? null
      },
    },
    matchMedia: () => ({ matches: systemDark }),
    document: {
      documentElement: { setAttribute: (k: string, v: string) => attrs.set(k, v), getAttribute: (k: string) => attrs.get(k) ?? null },
      querySelector: (selector: string) => {
        expect(selector).toBe('meta[name="theme-color"]')
        return { setAttribute: (_: string, v: string) => (color = v) }
      },
    },
  })
  return color
}

const LIGHT = bg('frost', ':root')
const SOFT = "html[data-style='soft']"
const RULES = [
  { style: 'frost', light: ':root', dark: ':root:is([data-theme="dark"], [data-theme="oled"])', oled: ':root[data-theme="oled"]', sepia: ':root[data-theme="sepia"]', systemDark: '  :root:not([data-theme="light"], [data-theme="sepia"])' },
  { style: 'soft', light: SOFT, dark: `${SOFT}:is([data-theme='dark'], [data-theme='oled'])`, oled: `${SOFT}[data-theme='oled']`, sepia: `${SOFT}[data-theme='sepia']`, systemDark: `  ${SOFT}:not([data-theme='light'], [data-theme='sepia'])` },
] as const

describe("the browser bars' colour before the first paint", () => {
  for (const { style, systemDark, ...themes } of RULES) {
    it(`is the page background of every ${style} theme`, () => {
      for (const [theme, selector] of Object.entries(themes)) {
        for (const dark of [false, true]) expect(bar({ theme, style }, dark), `${theme}, system dark ${dark}`).toBe(bg(style, selector))
      }
      expect(bar({ style }, false), 'match this device, light').toBe(bg(style, themes.light))
      expect(bar({ style }, true), 'match this device, dark').toBe(bg(style, systemDark))
    })
  }

  it('follows the device when the saved choice cannot be read', () => {
    expect(bar({ theme: 'sepia' }, true, true)).toBe(bg('frost', RULES[0].systemDark))
  })

  it('is the light one in index.html and in the installed app, which start before boot.js', () => {
    expect(read('../index.html')).toContain(`<meta name="theme-color" content="${LIGHT}" />`)
    const manifest = JSON.parse(read('../public/manifest.webmanifest')) as Record<string, unknown>
    expect([manifest.theme_color, manifest.background_color]).toEqual([LIGHT, LIGHT])
  })
})
