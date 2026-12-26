import { expect, test } from './support/test'

// The exclusion list is written once per style sheet, so every entry is checked in both styles to catch the two drifting.
const OWN_LOOK = ['sheet-menu', 'phone-bar', 'rail-brand', 'translate-add-panel', 'live-tabs', 'snapshot-dramas', 'watch-chapters',
  'read-along', 'reader-chapter-list', 'browse-segment', 'library-segment', 'sheet-reader']

for (const style of ['frost', 'soft'] as const) {
  test(`${style}: plain buttons and button links look like .btn`, async ({ page }) => {
    await page.addInitScript((chosen) => localStorage.setItem('baihe.style', chosen), style)
    await page.goto('/#/library')
    await page.locator('#root button').first().waitFor()
    // Without this the Soft case would pass on Frost values if the choice were not applied.
    if (style === 'soft') await expect(page.locator('html')).toHaveAttribute('data-style', 'soft')
    const looks = await page.evaluate((containers) => {
      const box = document.createElement('div')
      box.innerHTML = '<button class="btn" id="ref">Ref</button><button id="plain">Plain</button><a class="button-link" id="link" href="#/">Link</a>'
        + '<span class="comic-zoom"><button id="zoomOut">-</button><button class="comic-zoom-level" id="zoomLevel">100%</button></span>'
        + containers.map((c) => `<div class="${c}"><button id="in-${c}">Row</button></div>`).join('')
      document.body.append(box)
      const read = (id: string) => {
        const s = getComputedStyle(document.getElementById(id)!)
        return { edge: s.borderTopColor, fill: s.backgroundColor, shadow: s.boxShadow, radius: s.borderTopLeftRadius, weight: s.fontWeight }
      }
      return {
        ref: read('ref'), plain: read('plain'), link: read('link'), zoomOut: read('zoomOut'), zoomLevel: read('zoomLevel'),
        rows: containers.map((c) => ({ container: c, ...read(`in-${c}`) })),
      }
    }, OWN_LOOK)
    const paint = { edge: looks.ref.edge, fill: looks.ref.fill, shadow: looks.ref.shadow, radius: looks.ref.radius }
    // Frost leaves the weight to index.css; only Soft makes .btn bold.
    const expected = style === 'soft' ? looks.ref : paint
    expect(looks.plain).toMatchObject(expected)
    expect(looks.link).toMatchObject(expected)
    expect(looks.zoomOut).toMatchObject(expected)
    expect(looks.zoomLevel).toMatchObject(expected)
    for (const row of looks.rows) {
      expect(row.shadow, row.container).not.toBe(looks.ref.shadow)
      // The Library's segments are pills by their own rule.
      if (style === 'soft' && row.container !== 'library-segment') expect(row.radius, row.container).not.toBe(looks.ref.radius)
    }
  })
}
