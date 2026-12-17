// SPDX-License-Identifier: GPL-3.0-or-later
// Exercise the generated local gallery using the real meshes, with networking disabled.
const assert = require("node:assert/strict")
const path = require("node:path")
const { pathToFileURL } = require("node:url")
const { chromium } = require("playwright")

async function check(browser, root) {
  const page = await browser.newPage({ offline: true, viewport: { width: 960, height: 680 } })
  const errors = []
  const requests = []
  page.on("pageerror", e => errors.push(e.message))
  page.on("console", m => { if (m.type() === "error") errors.push(m.text()) })
  page.on("request", r => requests.push(r.url()))
  await page.goto(pathToFileURL(path.join(root, "index.html")).href)
  const cards = page.locator(".photo")
  const canvas = page.locator("canvas")
  const ready = async () => {
    await page.locator(".message").waitFor({ state: "hidden", timeout: 45000 })
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
  }
  const image = async () => {
    await ready()
    const bytes = await canvas.screenshot()
    assert(bytes.length > 5000, "Blank or missing mesh")
    return bytes
  }
  const button = id => page.locator("#" + id).click()
  const mode = name => page.locator('[data-mode="' + name + '"]').click()
  const count = await cards.count()
  assert(count > 0)
  assert(!requests.some(r => /\/(mesh|textured)\.js$/.test(r)))
  for (let i = 0; i < count; i++) {
    const card = cards.nth(i)
    const road = await card.getAttribute("data-road")
    const prior = requests.length
    await card.click()
    const mesh = await image()
    assert.equal(await page.locator("#scene-name").textContent(), road)
    await mode("wire")
    assert(!(await image()).equals(mesh), "Wireframe must change the image")
    assert(!requests.slice(prior).some(r => r.endsWith("/textured.js")))
    await mode("textured")
    assert(!(await image()).equals(mesh), "Textured must change the image")
    assert.equal(await page.locator('[data-mode="textured"]').getAttribute("aria-pressed"), "true")
    await mode("mesh")
    assert((await image()).equals(mesh), "Switching materials moved the camera")
    await button("overview")
    assert(!(await image()).equals(mesh), "Overview must change framing")
    if (i === 0) {
      await button("street")
      const box = await canvas.boundingBox()
      await page.mouse.move(box.x + 200, box.y + 200)
      await page.mouse.down()
      await page.mouse.move(box.x + 295, box.y + 230, { steps: 4 })
      await page.mouse.up()
      assert(!(await image()).equals(mesh), "Drag must orbit")
      await button("reset")
      assert((await image()).equals(mesh), "Reset must return to the street camera")
    }
    await page.keyboard.press("Escape")
    await page.locator("dialog").waitFor({ state: "hidden" })
    console.log(road, "OK")
  }
  await page.setViewportSize({ width: 360, height: 740 })
  await cards.first().click()
  await ready()
  await mode("textured")
  await button("next")
  await mode("mesh")
  await ready()
  assert.equal(await page.locator("#scene-name").textContent(), await cards.nth(1 % count).getAttribute("data-road"))
  await button("previous")
  await ready()
  assert(await page.locator("dialog").evaluate(d =>
    d.scrollWidth <= d.clientWidth && d.getBoundingClientRect().right <= innerWidth))
  await button("close")
  assert(!requests.some(r => /^https?:/.test(r)), "Gallery must work locally")
  assert.deepEqual(errors, [])
}

async function main() {
  const browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader"] })
  try {
    await check(browser, path.resolve(process.argv[2] || "../../data/streetview-10"))
  } finally {
    await browser.close()
  }
}
main().catch(error => {
  console.error(error)
  process.exitCode = 1
})
