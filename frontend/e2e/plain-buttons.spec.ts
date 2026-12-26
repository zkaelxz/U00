import { expect, test } from './support/test'

// A classless <button> and a.button-link share .btn's treatment in both styles; rows that draw their own look do not.
for (const style of ['frost', 'soft'] as const) {
  test(`${style}: plain buttons and button links look like .btn`, async ({ page }) => {
    await page.addInitScript((chosen) => localStorage.setItem('baihe.style', chosen), style)
    await page.goto('/#/library')
    await page.locator('#root button').first().waitFor()
    const looks = await page.evaluate(() => {
      const box = document.createElement('div')
      box.innerHTML = '<button class="btn" id="ref">Ref</button><button id="plain">Plain</button><a class="button-link" id="link" href="#/">Link</a>'
        + '<ul class="sheet-menu"><li><button id="row">Row</button></li></ul>'
      document.body.append(box)
      const read = (id: string) => {
        const s = getComputedStyle(document.getElementById(id)!)
        return { edge: s.borderTopColor, fill: s.backgroundColor, shadow: s.boxShadow, radius: s.borderTopLeftRadius, weight: s.fontWeight }
      }
      return { ref: read('ref'), plain: read('plain'), link: read('link'), row: read('row') }
    })
    const paint = { edge: looks.ref.edge, fill: looks.ref.fill, shadow: looks.ref.shadow, radius: looks.ref.radius }
    // Frost leaves the weight to index.css; only Soft makes .btn bold.
    const expected = style === 'soft' ? looks.ref : paint
    expect(looks.plain).toMatchObject(expected)
    expect(looks.link).toMatchObject(expected)
    expect(looks.row.shadow).toBe('none')
  })
}
