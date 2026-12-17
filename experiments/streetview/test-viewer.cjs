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
  const ready = async name => {
    await page.locator('dialog[data-rendered="' + name + '"]').waitFor({ timeout: 45000 })
    assert.equal(await page.locator('[data-mode][aria-pressed="true"]').getAttribute("data-mode"), name)
    assert(await page.locator(".message").isHidden())
  }
  const image = async () => {
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
    // Exclude the inspector so its labels cannot make identical WebGL frames look different.
    const clip = await canvas.boundingBox()
    clip.height -= 145
    return page.screenshot({ clip })
  }
  const button = id => page.locator("#" + id).click()
  const select = name => page.locator('[data-mode="' + name + '"]').click()
  const mode = async name => {
    await select(name)
    await ready(name)
  }
  const count = await cards.count()
  assert(count > 0)
  assert.equal(await page.locator("[data-mode]").count(), 6)
  assert(!requests.some(r => /\/(mesh|textured|normals|height|displacement)\.js$/.test(r)))
  for (let i = 0; i < count; i++) {
    const card = cards.nth(i)
    const road = await card.getAttribute("data-road")
    const patches = Number(await card.getAttribute("data-patches"))
    const prior = requests.length
    const fetched = name => requests.slice(prior).filter(r => r.endsWith("/" + name + ".js")).length
    await card.click()
    await ready("geometry")
    const mesh = await image()
    // Entire street views have edges and shadows. A close-up can be a single flat plane.
    assert(mesh.length > 5000, "Blank or missing street view")
    assert.equal(await page.locator("#scene-name").textContent(), road)
    assert.equal(fetched("normals"), 0)
    await button("wire")
    assert(!(await image()).equals(mesh), "Wireframe must change the image")
    await page.keyboard.press("w")
    assert.equal(await page.locator("#wire").getAttribute("aria-pressed"), "false")
    await mode("authored")
    const authored = await image()
    assert(!authored.equals(mesh), "Authored normals must change shading")
    assert.equal(fetched("height") + fetched("displacement") + fetched("textured"), 0)
    await mode("height")
    assert.equal(fetched("displacement"), 0)
    if (patches) {
      assert(await page.locator("#legend").isVisible())
      await button("focus")
      assert((await page.locator("#patch-info").textContent()).startsWith("1 / " + patches + " · "))
      const height = await image()
      await mode("displacement")
      const isolate = page.locator("#isolate")
      const isolated = await isolate.isChecked()
      const relief = await image()
      assert(!height.equals(relief), "Height and displacement are distinct")
      await button("flat")
      const flat = await image()
      assert(!flat.equals(relief), "Displacement must change the visible surface")
      if (isolated) await isolate.uncheck()
      const original = isolated ? await image() : flat
      await mode("authored")
      assert((await image()).equals(original), "Flat must restore the exact original mesh and camera")
      await mode("displacement")
      if (isolated) await isolate.check()
      await page.locator("#strength").press("ArrowRight")
      assert.equal(await page.locator("#factor").textContent(), "0.05×")
      assert.equal(await page.locator("#scene-name").textContent(), road)
      await page.locator("#strength").press("Home")
      assert.equal(await page.locator("#factor").textContent(), "-2.00×")
      assert(!(await image()).equals(relief), "Negative strength must reverse displacement")
      if (i === 0) {
        await page.keyboard.press("4")
        await ready("height")
        await page.keyboard.press("5")
        await ready("displacement")
        assert.equal(await page.locator("#factor").textContent(), "-2.00×")
      }
      await button("unity")
      assert((await image()).equals(relief), "Strength changes must not accumulate")
      await isolate.check()
      await button("wire")
      assert(!(await image()).equals(relief), "Isolated displaced wireframe must be visible")
      await button("wire")
      await isolate.uncheck()
      await button("street")
    } else {
      assert(await page.locator("#unavailable").isVisible())
      await mode("displacement")
      assert(await page.locator("#unavailable").isVisible())
      assert(await page.locator("#strength").isDisabled())
      assert((await image()).equals(authored), "Missing heights must leave the mesh unchanged")
    }
    assert.equal(fetched("height"), patches ? 1 : 0)
    assert.equal(fetched("displacement"), patches ? 1 : 0)
    assert.equal(fetched("textured"), 0)
    await mode("detail")
    const detail = await image()
    assert(!detail.equals(authored), "Surface detail must change shading")
    await mode("textured")
    assert(!(await image()).equals(detail), "Textured must restore color")
    assert.equal(fetched("textured"), 1, "Surface detail and textured must share the GLB")
    await mode("geometry")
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
    console.log(road, "OK,", patches, "mapped groups")
  }
  await page.setViewportSize({ width: 360, height: 740 })
  await cards.first().click()
  await ready("geometry")
  // Switch stations while the previous scene's images are still decoding.
  await select("textured")
  await button("next")
  await page.keyboard.press("1")
  await ready("geometry")
  assert.equal(await page.locator("#scene-name").textContent(), await cards.nth(1 % count).getAttribute("data-road"))
  await button("previous")
  await ready("geometry")
  await page.keyboard.press("5")
  await ready("displacement")
  assert(await page.locator("dialog").evaluate(d =>
    d.scrollWidth <= d.clientWidth && d.getBoundingClientRect().right <= innerWidth &&
    d.querySelector("#inspection").scrollWidth <= d.querySelector("#inspection").clientWidth))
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
