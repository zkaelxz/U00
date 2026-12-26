/// <reference types="node" />
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

const css = readFileSync(new URL('./index.css', import.meta.url), 'utf8').replaceAll('\r\n', '\n')
const frostCss = readFileSync(new URL('./frost.css', import.meta.url), 'utf8')
const softCss = readFileSync(new URL('./soft.css', import.meta.url), 'utf8')
const reviewCss = readFileSync(new URL('./pages/workspace/stages/review/review.css', import.meta.url), 'utf8')

/** Declarations of the first rule in `sheet` whose selector is exactly `selector`, indentation included (a rule in an @media is indented). */
function block(sheet: string, selector: string): Record<string, string> {
  const start = sheet.indexOf(`\n${selector} {`)
  expect(start, selector).toBeGreaterThanOrEqual(0)
  const open = sheet.indexOf('{', start)
  const body = sheet.slice(open + 1, sheet.indexOf('}', open))
  return Object.fromEntries([...body.matchAll(/(--[\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]))
}

const DARK_OR_OLED = ':root:is([data-theme="dark"], [data-theme="oled"])'
const LIGHT = block(css, ':root')
const DARK = block(css, DARK_OR_OLED)
const THEMES: Record<string, Record<string, string>> = {
  light: LIGHT,
  dark: { ...LIGHT, ...DARK },
  oled: { ...LIGHT, ...DARK, ...block(css, ':root[data-theme="oled"]') },
  sepia: { ...LIGHT, ...block(css, ':root[data-theme="sepia"]') },
}

// The Soft style's four palettes, weakest rule first. Its base block names one attribute, so every :root[data-theme] block
// of index.css and frost.css outranks it, and only Soft's own theme blocks outrank those.
const SOFT_DARK = block(softCss, "html[data-style='soft']:is([data-theme='dark'], [data-theme='oled'])")
const softLook = (themeRules: string[], ...softRules: Record<string, string>[]): Record<string, string> =>
  Object.assign({}, LIGHT, block(frostCss, ':root'), block(softCss, "html[data-style='soft']"),
    ...themeRules.flatMap((rule) => [block(css, rule), block(frostCss, rule)]), ...softRules)
const SOFT: Record<string, Record<string, string>> = {
  'soft light': softLook([]),
  'soft dark': softLook([DARK_OR_OLED], SOFT_DARK),
  'soft oled': softLook([DARK_OR_OLED, ':root[data-theme="oled"]'], SOFT_DARK, block(softCss, "html[data-style='soft'][data-theme='oled']")),
  'soft sepia': softLook([':root[data-theme="sepia"]'], block(softCss, "html[data-style='soft'][data-theme='sepia']")),
}
const LOOKS = { ...THEMES, ...SOFT }

function resolve(theme: Record<string, string>, name: string): string {
  let v = theme[name]
  const ref = /^var\((--[\w-]+)\)$/
  while (v && ref.test(v)) v = theme[v.match(ref)![1]]
  expect(v, name).toBeTruthy()
  return v
}

function hslToRgb(h: number, s: number, l: number): [number, number, number] {
  s /= 100
  l /= 100
  const k = (n: number) => (n + h / 30) % 12
  const a = s * Math.min(l, 1 - l)
  const f = (n: number) => l - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)))
  return [f(0) * 255, f(8) * 255, f(4) * 255]
}

function rgb(color: string): [number, number, number] {
  const hex = color.match(/^#([0-9a-f]{6})$/i)
  if (hex) return [0, 2, 4].map((i) => parseInt(hex[1].slice(i, i + 2), 16)) as [number, number, number]
  const hsl = color.match(/^hsl\(\s*(\d+)\s+(\d+)%\s+(\d+)%\s*\)$/)
  if (hsl) return hslToRgb(+hsl[1], +hsl[2], +hsl[3])
  throw new Error(`unsupported colour ${color}`)
}

function luminance(color: string): number {
  const [r, g, b] = rgb(color).map((c) => {
    const x = c / 255
    return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

const PAIRS: [string, string][] = [
  ['--text', '--bg'],
  ['--text', '--surface'],
  ['--muted', '--bg'],
  ['--muted', '--surface'],
  ['--on-accent', '--accent'],
  // The green Looks right, next button (.btn-ok).
  ['--on-accent', '--ok'],
  ['--text', '--highlight'],
  ['--muted', '--highlight'],
  ['--muted', '--surface-2'],
  ['--accent', '--bg'],
  ['--accent', '--surface'],
  ['--warn', '--bg'],
  ['--bad', '--bg'],
  ['--ok', '--bg'],
  ['--info', '--bg'],
  // The Watch page: the marked line's row is --text and --muted on --highlight (above); the "now" card's English box
  // is a field, with "No English yet" muted in it.
  ['--text', '--field-bg'],
  ['--muted', '--field-bg'],
  ['--speaker-1-fg', '--speaker-1-bg'],
  ['--speaker-2-fg', '--speaker-2-bg'],
  ['--speaker-3-fg', '--speaker-3-bg'],
  ['--speaker-4-fg', '--speaker-4-bg'],
]

describe('theme colour contrast (WCAG AA, 4.5:1)', () => {
  for (const [name, theme] of Object.entries(LOOKS)) {
    for (const [fg, bg] of PAIRS) {
      it(`${name}: ${fg} on ${bg}`, () => {
        expect(contrast(resolve(theme, fg), resolve(theme, bg))).toBeGreaterThanOrEqual(4.5)
      })
    }
  }

  it('the system-dark media block carries the same values as data-theme=dark', () => {
    const media = css.slice(css.indexOf('@media (prefers-color-scheme: dark)'))
    const body = media.slice(media.indexOf('{', media.indexOf(':root:not(')) + 1, media.indexOf('\n  }'))
    for (const m of body.matchAll(/(--[\w-]+):\s*([^;]+);/g)) expect(DARK[m[1]], m[1]).toBe(m[2].trim())
  })

  it('the Soft style’s system-dark media block is the same as its data-theme=dark block', () => {
    expect(block(softCss, "  html[data-style='soft']:not([data-theme='light'], [data-theme='sepia'])")).toEqual(SOFT_DARK)
  })
})

// Field edges and the focus ring are UI components, not text: WCAG 1.4.11 and 2.4.7 ask 3:1.
describe('field edge and focus ring (3:1)', () => {
  for (const [name, theme] of Object.entries(LOOKS)) {
    for (const base of ['--bg', '--surface', '--field-bg']) {
      it(`${name}: --field-edge on ${base}`, () => {
        expect(contrast(resolve(theme, '--field-edge'), resolve(theme, base))).toBeGreaterThanOrEqual(3)
      })
    }
    for (const base of ['--bg', '--surface', '--surface-2', '--field-bg']) {
      it(`${name}: the focus ring (--accent) on ${base}`, () => {
        expect(contrast(resolve(theme, '--accent'), resolve(theme, base))).toBeGreaterThanOrEqual(3)
      })
    }
  }

  it('draws focus as a solid accent outline, not only the translucent halo', () => {
    expect(css).toMatch(/\n:focus-visible \{[^}]*outline: 2px solid var\(--accent\);/)
    expect(css).toMatch(/\ninput:focus, select:focus, textarea:focus \{[^}]*outline: 2px solid var\(--accent\);/)
    expect(css).toMatch(/\.drama-card:has\(a\.drama-card-title:focus-visible\) \{[^}]*outline: 2px solid var\(--accent\);/)
    expect(css).toMatch(/@media \(forced-colors: active\) \{\s*:focus-visible \{ outline: 2px solid CanvasText !important; \}/)
  })
})

// The selected-row and tinted-box fill is the accent at 10% over the page; the accent text sits on it.
describe('accent text on the selected fill (--tint-accent)', () => {
  const pct = css.match(/--tint-accent: color-mix\(in srgb, var\(--accent\) (\d+)%, var\(--bg\)\)/)
  it('is the accent mixed into the page colour', () => expect(pct).toBeTruthy())
  for (const [name, theme] of Object.entries(LOOKS)) {
    it(`${name}: --accent-text on --tint-accent`, () => {
      const fill = over(resolve(theme, '--accent'), +pct![1], resolve(theme, '--bg'))
      expect(contrast(resolve(theme, '--accent-text'), fill)).toBeGreaterThanOrEqual(4.5)
    })
  }
})

// The flag note and the check queue's reason boxes: warn text on an opaque warn tint over the surface, whatever row is under it.
const notePct = css.match(/--warn-note-bg: color-mix\(in srgb, var\(--warn\) (\d+)%, var\(--surface\)\)/)
const warnNote = (theme: Record<string, string>) => over(resolve(theme, '--warn'), +notePct![1], resolve(theme, '--surface'))
describe('warn text on the note fill (--warn-note-bg)', () => {
  it('is the warn colour mixed into the surface', () => expect(notePct).toBeTruthy())
  for (const [name, theme] of Object.entries(LOOKS)) {
    it(`${name}: --warn on --warn-note-bg`, () => {
      expect(contrast(resolve(theme, '--warn'), warnNote(theme))).toBeGreaterThanOrEqual(4.5)
    })
  }
  it('is the box behind every warn-coloured note on Review', () => {
    for (const cls of ['review-flag-note', 'review-queue-reason', 'review-queue-why']) {
      expect(reviewCss, cls).toMatch(new RegExp(`\\n\\.${cls} \\{[^}]*background: var\\(--warn-note-bg\\)`))
    }
  })
})

// A pill is the status colour on a 14-16% tint of itself over the page, which is darker than the flat page the pair list above checks.
describe('status text on its own soft tint', () => {
  const TONES: [string, string, string][] = [
    ['--accent-text', '--accent-soft', '--accent'],
    ['--ok', '--ok-soft', '--ok'],
    ['--warn', '--warn-soft', '--warn'],
    ['--info', '--info-soft', '--info'],
    ['--bad', '--bad-soft', '--bad'],
  ]
  const softPct = (soft: string, token: string) => {
    const m = css.match(new RegExp(`${soft}: color-mix\\(in srgb, var\\(${token}\\) (\\d+)%, transparent\\)`))
    expect(m, soft).toBeTruthy()
    return +m![1]
  }
  for (const [name, theme] of Object.entries(THEMES)) {
    for (const [fg, soft, tint] of TONES) {
      for (const base of ['--bg', '--surface']) {
        it(`${name}: ${fg} on ${soft} over ${base}`, () => {
          const under = over(resolve(theme, tint), softPct(soft, tint), resolve(theme, base))
          expect(contrast(resolve(theme, fg), under)).toBeGreaterThanOrEqual(4.5)
        })
      }
    }
  }
})

// The warning bar is an opaque yellow, not the translucent --warn-soft (which went grey-tan over the blue page).
describe('warning bar (--warn-bar-bg)', () => {
  for (const [name, theme] of Object.entries(LOOKS)) {
    it(`${name}: --text on the bar`, () => {
      expect(contrast(resolve(theme, '--text'), resolve(theme, '--warn-bar-bg'))).toBeGreaterThanOrEqual(4.5)
    })
    it(`${name}: the bar is a warm yellow, not a grey`, () => {
      const [r, g, b] = rgb(resolve(theme, '--warn-bar-bg'))
      expect(r).toBeGreaterThan(b + 20)
      expect(g).toBeGreaterThan(b + 10)
    })
  }
  it('the bar uses the token', () => {
    expect(css).toMatch(/\n\.warn-bar \{[^}]*background: var\(--warn-bar-bg\)/)
  })
})

// Glass panels are translucent, so the colour under the text is the glass blended over the wash blob over the page.
// A blob is drawn at 60% (frost.css body rule); the worse of the two blobs is the one that counts.
describe('text on frost glass over the wash', () => {
  const light = block(frostCss, ':root')
  const dark = block(frostCss, DARK_OR_OLED)
  const FROST: Record<string, Record<string, string>> = {
    light,
    dark,
    oled: { ...dark, ...block(frostCss, ':root[data-theme="oled"]') },
    sepia: { ...light, ...block(frostCss, ':root[data-theme="sepia"]') },
  }

  function blend(top: string, base: string): string {
    const m = top.match(/^rgba\(\s*(\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\s*\)$/)
    expect(m, top).toBeTruthy()
    const alpha = +m![4]
    const mixed = rgb(base).map((b, i) => Math.round(+m![i + 1] * alpha + b * (1 - alpha)))
    return `#${mixed.map((c) => c.toString(16).padStart(2, '0')).join('')}`
  }

  for (const [name, theme] of Object.entries(THEMES)) {
    // --active only ever carries the checked segment's --active-text label, and sits on the .segmented control's --glass (frost.css).
    const FILLS: Record<string, string[]> = {
      '--glass': ['--text', '--muted', '--accent-text'],
      '--btn': ['--text', '--muted', '--accent-text'],
      '--active': ['--active-text'],
    }
    const fgColour = (fg: string) => {
      if (fg !== '--active-text') return resolve(theme, fg)
      const ref = FROST[name]['--active-text']?.match(/^var\((--[\w-]+)\)$/)
      expect(ref, `${name} --active-text`).toBeTruthy()
      return resolve(theme, ref![1])
    }
    // The header is transparent over the wash at the top of a page, and "Connected" (14px, --ok) sits directly on it with no glass between;
    // scrolled, the bar's own backing is --bg, which the pair list above already covers.
    for (const wash of ['--wash-1', '--wash-2']) {
      it(`${name}: Connected (--ok) on the page ${wash} at 60%`, () => {
        const page = over(FROST[name][wash], 60, resolve(theme, '--bg'))
        expect(contrast(resolve(theme, '--ok'), page)).toBeGreaterThanOrEqual(4.5)
      })
    }
    for (const [fill, fgs] of Object.entries(FILLS)) {
      for (const fg of fgs) {
        it(`${name}: ${fg} on ${fill} over the wash`, () => {
          const value = FROST[name][fill]
          for (const wash of ['--wash-1', '--wash-2']) {
            const page = over(FROST[name][wash], 60, resolve(theme, '--bg'))
            const base = fill === '--active' ? blend(FROST[name]['--glass'], page) : page
            const under = value.startsWith('rgba') ? blend(value, base) : value
            expect(contrast(fgColour(fg), under), `${wash} ${value}`).toBeGreaterThanOrEqual(4.5)
          }
        })
      }
    }
  }
})

// The page wash is darkest under a link that sits directly on it, with no glass between.
describe('accent text on the page wash', () => {
  const frost = readFileSync(new URL('./frost.css', import.meta.url), 'utf8')
  const washOf = (themeSelector: string) => {
    const open = frost.indexOf('{', frost.indexOf(`\n${themeSelector} {`))
    const body = frost.slice(open + 1, frost.indexOf('\n}', open))
    return Object.fromEntries([...body.matchAll(/(--wash-\d):\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]))
  }
  const light = washOf(':root')
  const sepia = { ...light, ...washOf(':root[data-theme="sepia"]') }
  for (const [name, wash] of [['light', light], ['sepia', sepia]] as const) {
    for (const key of ['--wash-1', '--wash-2']) {
      it(`${name}: --accent-text on ${key} at 60% over the page`, () => {
        const page = over(wash[key], 60, resolve(THEMES[name], '--bg'))
        expect(contrast(resolve(THEMES[name], '--accent-text'), page)).toBeGreaterThanOrEqual(4.5)
      })
    }
  }
  // The kind chip beside a title's name is --muted on --surface-2 (the pair list above); --muted text elsewhere on the title page is straight on the page.
  for (const [name, wash] of [['light', light], ['sepia', sepia]] as const) {
    for (const key of ['--wash-1', '--wash-2']) {
      it(`${name}: --muted on ${key} at 60% over the page`, () => {
        const page = over(wash[key], 60, resolve(THEMES[name], '--bg'))
        expect(contrast(resolve(THEMES[name], '--muted'), page)).toBeGreaterThanOrEqual(4.5)
      })
    }
  }
  // Darkest points sampled from the rendered pages (review of 2026-10-18).
  it.each([['light', '#c8e7fd'], ['sepia', '#eadcb7']])('%s: --accent-text on the sampled wash %s', (name, sampled) => {
    expect(contrast(resolve(THEMES[name], '--accent-text'), sampled)).toBeGreaterThanOrEqual(4.5)
  })
  it.each([['light', '#c8e7fd'], ['sepia', '#eadcb7']])('%s: Connected (--ok) on the sampled wash %s', (name, sampled) => {
    expect(contrast(resolve(THEMES[name], '--ok'), sampled)).toBeGreaterThanOrEqual(4.5)
  })
})

// The split dialog shades the two pieces with a translucent token over the
// surface; text and the cut marker must still read on the blended colour.
function cutShade(cls: string): { token: string; pct: number } {
  const m = reviewCss.match(new RegExp(`\\.${cls} \\{[^}]*color-mix\\(in srgb, var\\((--[\\w-]+)\\) (\\d+)%, transparent\\)`))
  expect(m, cls).toBeTruthy()
  return { token: m![1], pct: +m![2] }
}

function over(top: string, pct: number, base: string): string {
  const [t, b] = [rgb(top), rgb(base)]
  const mix = t.map((c, i) => Math.round(c * (pct / 100) + b[i] * (1 - pct / 100)))
  return `#${mix.map((c) => c.toString(16).padStart(2, '0')).join('')}`
}

// The open line in This line's Around it: its source and English, and a neighbour's muted "Not translated", on the tint.
describe('This line: the open line on its tint', () => {
  const m = reviewCss.match(/\.this-line-near\.is-open \{[^}]*color-mix\(in srgb, var\((--[\w-]+)\) (\d+)%, var\((--[\w-]+)\)\)/)
  for (const [name, theme] of Object.entries(THEMES)) {
    for (const fg of ['--text', '--muted']) {
      it(`${name}: ${fg} on the open line's tint`, () => {
        expect(m).toBeTruthy()
        const tint = over(resolve(theme, m![1]), +m![2], resolve(theme, m![3]))
        expect(contrast(resolve(theme, fg), tint)).toBeGreaterThanOrEqual(4.5)
      })
    }
  }
})

// The outlined step in the Simple step row: its name, a step still to do and the word "Done" on the step's tint over the row.
describe('the outlined step on its tint', () => {
  const titleTopCss = readFileSync(new URL('./pages/workspace/titleTop.css', import.meta.url), 'utf8')
  const fill = titleTopCss.match(/\.title-step\.is-marked \.title-step-link \{[^}]*background: var\((--[\w-]+)\)/)
  const row = titleTopCss.match(/\n\.title-steps \{[^}]*background: var\((--[\w-]+)\)/)
  for (const [name, theme] of Object.entries(THEMES)) {
    for (const fg of ['--text', '--muted', '--ok']) {
      it(`${name}: ${fg} on the outlined step`, () => {
        expect(fill).toBeTruthy()
        expect(row).toBeTruthy()
        const soft = css.match(new RegExp(`${fill![1]}: color-mix\\(in srgb, var\\((--[\\w-]+)\\) (\\d+)%, transparent\\)`))
        expect(soft, fill![1]).toBeTruthy()
        const under = over(resolve(theme, soft![1]), +soft![2], resolve(theme, row![1]))
        expect(contrast(resolve(theme, fg), under)).toBeGreaterThanOrEqual(4.5)
      })
    }
  }
})

// The open title in the Episodes list: its bold name and its muted state on the row's tint.
describe('Episodes: the open title on its tint', () => {
  const chaptersCss = readFileSync(new URL('./pages/workspace/stages/novelChapters.css', import.meta.url), 'utf8')
  const m = chaptersCss.match(/\.episodes-row\[aria-current='page'\] \{[^}]*color-mix\(in srgb, var\((--[\w-]+)\) (\d+)%, var\((--[\w-]+)\)\)/)
  for (const [name, theme] of Object.entries(THEMES)) {
    for (const fg of ['--text', '--muted']) {
      it(`${name}: ${fg} on the open title's tint`, () => {
        expect(m).toBeTruthy()
        const tint = over(resolve(theme, m![1]), +m![2], resolve(theme, m![3]))
        expect(contrast(resolve(theme, fg), tint)).toBeGreaterThanOrEqual(4.5)
      })
    }
  }
})

describe('split dialog cut shading', () => {
  for (const [name, theme] of Object.entries(THEMES)) {
    for (const cls of ['split-cut-a', 'split-cut-b']) {
      for (const base of ['--surface', '--bg']) {
        it(`${name}: ${cls} text and cut marker on ${base}`, () => {
          const { token, pct } = cutShade(cls)
          const shade = over(resolve(theme, token), pct, resolve(theme, base))
          expect(contrast(resolve(theme, '--text'), shade)).toBeGreaterThanOrEqual(4.5)
          expect(contrast(resolve(theme, '--text'), resolve(theme, base))).toBeGreaterThanOrEqual(3)
          expect(contrast(resolve(theme, '--text'), shade)).toBeGreaterThanOrEqual(3)
        })
      }
    }
  }
})

// Frost shape: panels share one radius token, controls use the 8px control radius, and the primary button is a flat accent fill.
describe('frost shape and primary button', () => {
  const frost = readFileSync(new URL('./frost.css', import.meta.url), 'utf8')
  const primary = frost.slice(frost.indexOf('.btn.btn-primary,'), frost.indexOf('.btn.btn-ghost'))

  it('defines the panel radius once and frost.css uses it instead of 22px', () => {
    expect(LIGHT['--radius-panel']).toBe('14px')
    expect(frost).not.toMatch(/border-radius:\s*22px/)
  })

  it('has no pill-shaped controls', () => {
    const controls = frost.slice(frost.indexOf('/* One control shape'), frost.indexOf('/* Fields */'))
    expect(controls).not.toContain('--radius-pill')
    expect(frost.slice(frost.indexOf('/* Tabs:'), frost.indexOf('/* Switches */'))).not.toContain('--radius-pill')
  })

  it('primary is a solid accent with a darker edge, no gradient or glow', () => {
    expect(primary).toContain('background: var(--accent);')
    expect(primary).not.toMatch(/gradient|rgba/)
    expect(primary).toMatch(/border-color:\s*color-mix\(in srgb, var\(--accent\) \d+%, black\)/)
    expect(primary).toContain('box-shadow: none;')
  })

  it('primary keeps the polish fix: no background transition, hover darkens with filter', () => {
    const transition = frost.match(/\n\.btn \{\s*transition:([^;]+);/)?.[1] ?? ''
    expect(transition).not.toMatch(/background/)
    expect(frost).toContain('.btn.btn-primary:hover:not(:disabled) { filter: brightness(0.9); }')
  })
})

describe('frost wash and cards', () => {
  const frost = readFileSync(new URL('./frost.css', import.meta.url), 'utf8')

  it('paints two off-centre blobs at 60%, not four corner ones', () => {
    const body = frost.slice(frost.indexOf('\nbody {'), frost.indexOf('/* Panels'))
    expect(body.match(/radial-gradient/g)).toHaveLength(2)
    expect(body.match(/60%, transparent\)/g)).toHaveLength(2)
    expect(frost).not.toMatch(/--wash-[34]/)
  })

  it('draws a card as a top hairline inside the same 1px border box, without blur', () => {
    // .card shares the rule with the panels that sit on the page, so one block draws them all.
    const [selectors, card] = frost.match(/\n(\.card,[^{]*)\{([^}]*)\}/)?.slice(1) ?? ['', '']
    for (const sel of ['.panel', '.tools-stack']) expect(selectors).toContain(sel)
    expect(card).toContain('border: 1px solid transparent')
    expect(card).toContain('border-top-color: var(--border)')
    expect(card).toContain('background: none')
    expect(frost.slice(frost.indexOf('@supports (backdrop-filter: blur(1px)) {'))).not.toMatch(/^\s*\.card,/m)
  })
})

// Covers: flat hue fills under white text, in every theme (sepia reads the light set, oled the dark set).
describe('cover hues under cover text', () => {
  for (const [name, theme] of Object.entries(THEMES)) {
    for (let i = 0; i < 6; i++) {
      it(`${name}: --on-tile on --tile-h${i}`, () => {
        expect(contrast(resolve(theme, '--on-tile'), resolve(theme, `--tile-h${i}`))).toBeGreaterThanOrEqual(4.5)
      })
    }
  }

  it('dark hues are darker than the light ones', () => {
    for (let i = 0; i < 6; i++) {
      expect(luminance(resolve(THEMES.dark, `--tile-h${i}`))).toBeLessThan(luminance(resolve(THEMES.light, `--tile-h${i}`)))
    }
  })

  it('draws covers as a flat fill, no gradient', () => {
    const frost = readFileSync(new URL('./frost.css', import.meta.url), 'utf8')
    const rule = frost.match(/\.continue-tile\[class\*='tile-h'\] \{([^}]*)\}/)?.[1] ?? ''
    expect(rule).toContain('background: var(--tile);')
    expect(rule).not.toMatch(/gradient/)
    expect(css).not.toMatch(/gradient\(160deg/)
  })
})

describe('mono numbers', () => {
  it('timecodes and line ids use the mono face with tabular figures', () => {
    for (const cls of ['review-time', 'review-idx']) {
      const decl = [...reviewCss.matchAll(new RegExp(`\\.${cls} \\{([^}]*)\\}`, 'g'))].map((m) => m[1]).join(';')
      expect(decl, cls).toContain('font-family: var(--font-mono)')
      expect(decl, cls).toContain('tabular-nums')
    }
  })
})

// Disabled buttons drop opacity (it would fade the label along with the fill) and use a tinted fill with --muted text: 3:1 for
// text that is deliberately de-emphasised but must stay readable.
describe('disabled buttons (3:1)', () => {
  const mixOf = (selector: string) => {
    const m = css.match(new RegExp(`\\n${selector.replaceAll('.', '\\.')} \\{[^}]*?background: color-mix\\(in srgb, var\\((--[\\w-]+)\\) (\\d+)%, var\\((--[\\w-]+)\\)\\)`))
    expect(m, selector).toBeTruthy()
    return { token: m![1], pct: +m![2], base: m![3] }
  }
  const generic = mixOf('.btn.btn-primary:disabled,\n.btn.btn-secondary:disabled,\n.btn.btn-ghost:disabled,\n.btn.btn-danger:disabled,\n.btn.btn-ok:disabled')
  const primary = mixOf('.btn.btn-primary:disabled')

  for (const [name, theme] of Object.entries(THEMES)) {
    for (const [label, fill] of Object.entries({ generic, primary })) {
      it(`${name}: ${label} disabled text on its fill`, () => {
        const under = over(resolve(theme, fill.token), fill.pct, resolve(theme, fill.base))
        expect(contrast(resolve(theme, '--muted'), under)).toBeGreaterThanOrEqual(3)
      })
    }
  }

  it('no disabled button variant fades with opacity', () => {
    expect(css).not.toMatch(/\.btn:disabled \{[^}]*opacity/)
  })
})

// Soft draws cards and buttons in near-identical colours, so a button's edge is all that marks it (WCAG 1.4.11, 3:1).
describe('soft style: button edge', () => {
  for (const [name, theme] of Object.entries(SOFT)) {
    for (const base of ['--bg', '--surface', '--btn']) {
      it(`${name}: --btn-edge on ${base}`, () => {
        expect(contrast(resolve(theme, '--btn-edge'), resolve(theme, base))).toBeGreaterThanOrEqual(3)
      })
    }
  }
  it('buttons draw the edge token', () => {
    expect(softCss).toMatch(/\.theme-menu-btn \{ border-color: var\(--btn-edge\);/)
  })
})

// Review's rows and hidden-input controls take focus on boxes that sit on these fills as well as on the plain surfaces.
describe('Review and Translate focus rings (3:1)', () => {
  const translateCss = readFileSync(new URL('./pages/translate.css', import.meta.url), 'utf8')
  const RINGS: [string, string][] = [
    [reviewCss, '.review-chip input:focus-visible + span'],
    [reviewCss, '.review-seg input:focus-visible + span'],
    [reviewCss, '.review-row-a .row-menu > summary:focus-visible .review-menu-summary'],
    [reviewCss, '.review-line:focus-visible'],
    [reviewCss, '.review-flag-toggle:focus-visible'],
    [css, '.section-flat .section-title:focus-visible'],
    [translateCss, '.translate-add-file input:focus-visible + label'],
    [translateCss, '.translate-file input:focus-visible + label'],
  ]
  it.each(RINGS.map(([sheet, selector]) => [selector, sheet]))('%s draws a solid accent outline', (selector, sheet) => {
    const rule = sheet.replaceAll('\r\n', '\n').split(`\n${selector} {`)[1]?.split('}')[0]
    expect(rule).toContain('outline: 2px solid var(--accent);')
  })

  it('no stylesheet draws a ring from the translucent halo alone', () => {
    for (const sheet of [css, frostCss, softCss, reviewCss, translateCss]) {
      expect(sheet).not.toMatch(/outline: [^;]*var\(--focus\)/)
      expect(sheet).not.toMatch(/focus-visible[^{}]*\{[^}]*outline: [^;]*transparent/)
    }
    expect(reviewCss).not.toMatch(/\.review-line[^{}]*:focus-visible \{[^}]*var\(--focus\)/)
  })

  for (const [name, theme] of Object.entries(LOOKS)) {
    it(`${name}: --accent on the fills a focused row or segment can have`, () => {
      const accent = resolve(theme, '--accent')
      const fills = [resolve(theme, '--highlight'), over(accent, 16, resolve(theme, '--field-bg')), over(accent, 16, resolve(theme, '--surface')),
        over(resolve(theme, '--warn'), 16, resolve(theme, '--surface'))]
      for (const fill of fills) expect(contrast(accent, fill), fill).toBeGreaterThanOrEqual(3)
    })
  }
})

// Soft's card rule outranks review.css's row states, so each state needs a Soft rule of its own or the row looks plain.
describe('soft style: Review line states', () => {
  const rule = (state: string) => {
    const m = softCss.match(new RegExp(`\\nhtml\\[data-style='soft'\\] \\.review-line${state}[^{]*\\{([^}]*)\\}`))
    expect(m, state).toBeTruthy()
    return m![1]
  }
  const fill = (state: string) => {
    const m = rule(state).match(/background: color-mix\(in srgb, var\((--[\w-]+)\) (\d+)%, var\(--surface\)\)/)
    expect(m, state).toBeTruthy()
    return { token: m![1], pct: +m![2] }
  }

  it('keeps the flag stripe', () => {
    expect(rule("\\[data-flagged='true'\\]")).toContain('border-left: 3px solid var(--warn)')
  })

  const STATES = ["\\[data-unsure='soft'\\]", "\\[data-unsure='mid'\\]", "\\[data-unsure='low'\\]", '\\.is-selected']
  for (const [name, theme] of Object.entries(SOFT)) {
    it(`${name}: unsure and selected rows differ from a plain card and keep their text readable`, () => {
      const plain = resolve(theme, '--surface')
      for (const state of STATES) {
        const { token, pct } = fill(state)
        const under = over(resolve(theme, token), pct, plain)
        expect(under, state).not.toBe(plain)
        for (const fg of ['--text', '--muted']) expect(contrast(resolve(theme, fg), under), `${state} ${fg}`).toBeGreaterThanOrEqual(4.5)
      }
      expect(over(resolve(theme, '--accent'), fill('\\.is-selected').pct, plain)).not.toBe(over(resolve(theme, '--warn'), fill("\\[data-unsure='low'\\]").pct, plain))
    })
  }
})
