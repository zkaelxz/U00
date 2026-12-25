// Runs before the first paint, from index.html's <head>, so the page never
// flashes the wrong theme, width, text size or spacing. A file rather than
// an inline script so the household listener's Content-Security-Policy can
// limit scripts to the app's own files (api/security_headers.py). Keys and
// values match src/theme.ts and src/display.ts; keep them in step.
try {
  var t = localStorage.getItem('baihe.theme')
  if (t === 'light' || t === 'dark' || t === 'sepia' || t === 'oled') document.documentElement.setAttribute('data-theme', t)
  var w = localStorage.getItem('baihe.width')
  if (w === 'wide' || w === 'full') document.documentElement.setAttribute('data-width', w)
  var z = localStorage.getItem('baihe.textSize')
  if (z === 'small' || z === 'large' || z === 'larger') document.documentElement.setAttribute('data-text', z)
  if (localStorage.getItem('baihe.density') === 'compact') document.documentElement.setAttribute('data-density', 'compact')
  if (localStorage.getItem('baihe.style') === 'soft') document.documentElement.setAttribute('data-style', 'soft')
} catch {}

// The browser's own bars take the page's background. The stylesheets are still loading here, so this repeats each
// theme's --bg, [Frost, Soft], from src/index.css and src/soft.css; src/bootThemeColor.test.ts fails when they differ.
{
  const bars = {
    light: ['#f3f6fc', '#f7f5f1'],
    dark: ['#0d1220', '#14102b'],
    oled: ['#000000', '#000000'],
    sepia: ['#efe4cb', '#f1e4c8'],
  }
  const root = document.documentElement
  const theme = root.getAttribute('data-theme') || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')
  const style = root.getAttribute('data-style') === 'soft' ? 1 : 0
  document.querySelector('meta[name="theme-color"]').setAttribute('content', bars[theme][style])
}
