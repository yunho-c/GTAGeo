// SPDX-License-Identifier: GPL-3.0-or-later
import * as THREE from "three"
import { OrbitControls } from "three/addons/controls/OrbitControls.js"
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js"
import { PLYLoader } from "three/addons/loaders/PLYLoader.js"
import { geometryMesh, authoredMesh, detailMesh, heightMeshes, reliefMesh } from "./inspection.js"

const cards = Array.from(document.querySelectorAll(".photo"))
const dialog = document.querySelector("dialog")
const canvas = dialog.querySelector("canvas")
const message = dialog.querySelector(".message")
const modes = dialog.querySelectorAll("[data-mode]")
const byId = id => document.getElementById(id)
const slider = byId("strength")
const isolate = byId("isolate")
const scene = new THREE.Scene()
const camera = new THREE.PerspectiveCamera(45, 1, 0.035, 1500)
const sun = new THREE.DirectionalLight(0xfff4df, 2.6)
const fill = new THREE.DirectionalLight(0xe9f3ff, 1.55)
const ray = new THREE.Raycaster()
let controls, renderer, current, frame, sliderFrame
let mode = "geometry", wire = false

function status(text = "") {
  message.textContent = text
  message.hidden = !text
}

// Render on demand. There is a single WebGL context for the entire gallery.
function draw() {
  if (frame || !current || !renderer) return
  frame = requestAnimationFrame(() => {
    frame = null
    if (!current) return
    // Raking light follows the camera so relief remains visible in shaded areas.
    fill.position.set(-1, .6, .5).applyQuaternion(camera.quaternion)
    renderer.render(scene, camera)
  })
}

function init() {
  if (renderer) return
  renderer = new THREE.WebGLRenderer({ canvas, antialias: true })
  renderer.setPixelRatio(Math.min(2, window.devicePixelRatio))
  renderer.shadowMap.enabled = true
  renderer.shadowMap.type = THREE.PCFSoftShadowMap
  renderer.shadowMap.autoUpdate = false
  scene.background = new THREE.Color(0xdbe4e6)
  sun.castShadow = true
  sun.shadow.mapSize.set(2048, 2048)
  Object.assign(sun.shadow.camera, { left: -48, right: 48, bottom: -48, top: 48, near: 1, far: 250 })
  sun.shadow.camera.updateProjectionMatrix()
  sun.shadow.normalBias = 0.032
  sun.shadow.bias = -0.00014
  scene.add(new THREE.HemisphereLight(0xecf5ff, 0xd2d2cd, 1), sun, fill)
  controls = new OrbitControls(camera, canvas)
  controls.minDistance = 0.12
  controls.maxDistance = 700
  controls.addEventListener("change", draw)
  new ResizeObserver(resize).observe(canvas)
  canvas.addEventListener("webglcontextlost", () => status("Graphics context lost. Waiting for recovery…"))
  canvas.addEventListener("webglcontextrestored", () => {
    if (current?.mesh) showMode()
  })
}

function resize() {
  if (!current || !canvas.clientHeight) return
  const { clientWidth: width, clientHeight: height } = canvas
  renderer.setSize(width, height, false)
  camera.aspect = width / height
  // The inspection cameras use a 36 mm sensor and a 5:3 render.
  const heightMM = Math.min(36, Math.max(21.6, 36 / camera.aspect))
  camera.fov = THREE.MathUtils.radToDeg(2 * Math.atan(heightMM / (2 * current.lens)))
  camera.updateProjectionMatrix()
  draw()
}

function intersection(point) {
  ray.setFromCamera(point, camera)
  return ray.intersectObjects(current.picking || [current.mesh], false).find(hit => hit.distance > 0.12)
}

// Fit all actual vertices, including long triangles crossing the extraction radius.
// In camera space a point at z needs a horizontal margin of (distance - z) * slope.
function overview(geometry) {
  camera.position.set(0.55, 1, 0.72)
  camera.lookAt(0, 0, 0)
  const inverse = camera.quaternion.clone().invert()
  const sy = 0.91 * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2))
  const sx = sy * camera.aspect
  const vertices = geometry.getAttribute("position")
  const point = new THREE.Vector3()
  let left = Infinity, right = -Infinity, top = -Infinity, bottom = Infinity
  for (let i = 0; i < vertices.count; i++) {
    const { x, y, z } = point.fromBufferAttribute(vertices, i).applyQuaternion(inverse)
    left = Math.min(left, x - z*sx)
    right = Math.max(right, x + z*sx)
    top = Math.max(top, y + z*sy)
    bottom = Math.min(bottom, y - z*sy)
  }
  const distance = Math.max((right-left)/(2*sx), (top-bottom)/(2*sy))
  const targetZ = geometry.boundingBox.getCenter(point).applyQuaternion(inverse).z
  camera.position.set((left+right)/2, (top+bottom)/2, distance)
  controls.target.copy(camera.position).setZ(targetZ).applyQuaternion(camera.quaternion)
  camera.position.applyQuaternion(camera.quaternion)
}

function position(view) {
  if (!current?.mesh) return
  if (view === "patch") return focusPatch(current.patch)
  current.view = view
  current.patch = -1
  if (current.autoIsolate) {
    current.autoIsolate = isolate.checked = false
    paint()
  }
  updateInspection()
  if (view === "overview") {
    overview(current.mesh.geometry)
  } else {
    camera.position.set(0, 0, 0)
    camera.lookAt(current.forward)
    camera.updateMatrixWorld()
    // Orbit around the subject, even when the rest of the scene is behind the camera.
    ray.setFromCamera(new THREE.Vector2(), camera)
    const hit = ray.intersectObject(current.mesh, false).find(hit => hit.distance > .12)
    controls.target.copy(current.forward).multiplyScalar(Math.min(hit?.distance ?? 12, 45))
  }
  controls.update()
  draw()
}

function focusPatch(index) {
  const state = current
  if (!state?.patches) return
  state.patch = index % state.patches.length
  state.view = "patch"
  const p = state.patches[state.patch]
  const { target, direction, distance } = p.frame
  const sight = new THREE.Raycaster(target, direction, .0005, distance)
  // Some mapped groups sit immediately behind opaque trim or foliage cards.
  // Reveal those surfaces temporarily, preserving a manual isolation choice.
  if (usesHeight() && (!isolate.checked || state.autoIsolate)) {
    const obstruction = sight.intersectObject(state.context, false)[0]
    state.autoIsolate = obstruction?.distance < .65
    if (isolate.checked !== state.autoIsolate) {
      isolate.checked = state.autoIsolate
      paint()
    }
  }
  const hit = sight.intersectObject(isolate.checked ? state.flat : state.mesh, false)[0]
  controls.target.copy(target)
  camera.position.copy(target).addScaledVector(direction, hit && hit.distance > .65 ? .85 * hit.distance : distance)
  controls.update()
  updateInspection()
  draw()
}

canvas.addEventListener("dblclick", event => {
  if (!current?.mesh) return
  const box = canvas.getBoundingClientRect()
  const point = new THREE.Vector2(2 * (event.clientX - box.left) / box.width - 1,
    1 - 2 * (event.clientY - box.top) / box.height)
  const hit = intersection(point)
  if (hit) {
    controls.target.copy(hit.point)
    camera.position.lerp(hit.point, 0.22)
    controls.update()
  }
})

// A classic script works from file://. Never fetch the full GLB or read other stations.
async function bytes(url) {
  const script = document.createElement("script")
  script.src = url
  try {
    await new Promise((resolve, reject) => {
      script.onload = resolve
      script.onerror = () => reject(new Error("Could not load " + url))
      document.head.append(script)
    })
    const encoded = atob(script.payload)
    const compressed = new Uint8Array(encoded.length)
    for (let i = 0; i < encoded.length; i++) compressed[i] = encoded.charCodeAt(i)
    const data = new Blob([compressed]).stream().pipeThrough(new DecompressionStream("gzip"))
    return new Response(data).arrayBuffer()
  } finally {
    script.remove()
    delete script.payload
  }
}

function release(root) {
  if (!root) return
  root.removeFromParent()
  const resources = new Set()
  root.traverse(node => {
    if (!node.isMesh) return
    resources.add(node.geometry)
    for (const material of [node.material].flat()) {
      resources.add(material)
      for (const prop of Object.values(material)) if (prop?.isTexture) resources.add(prop)
    }
  })
  for (const item of resources) {
    if (item.isTexture) item.image?.close?.()
    item.dispose()
  }
}

function clear() {
  release(current?.root)
  renderer?.renderLists.dispose()
  current = null
  byId("inspection").hidden = true
  delete dialog.dataset.rendered
}

function install(state, layers) {
  for (const [name, layer] of Object.entries(layers)) {
    layer.visible = false
    state.root.add(layer)
    state[name] = layer
  }
}

async function loadLayer(state, layer) {
  if (layer === "detail") {
    await ensure(state, "textured")
    if (current === state) install(state, { detail: detailMesh(state.textured) })
    return
  }
  if (layer === "height") await ensure(state, "authored")
  if (layer === "displacement") await ensure(state, "height")
  if (current !== state) return
  const buffer = await bytes(state.path + (layer === "authored" ? "normals" : layer) + ".js")
  if (current !== state) return
  if (layer === "authored") {
    install(state, { authored: authoredMesh(state.mesh.geometry, buffer) })
  } else if (layer === "height") {
    const { patches, ...layers } = heightMeshes(state.authored.geometry, buffer)
    state.patches = patches
    install(state, layers)
  } else if (layer === "displacement") {
    state.relief = reliefMesh(buffer)
    install(state, { displacement: state.relief.mesh })
  } else {
    const model = (await new GLTFLoader().parseAsync(buffer, "")).scene
    if (current !== state) return release(model)
    model.traverse(obj => {
      if (obj.isMesh) obj.castShadow = obj.receiveShadow = true
    })
    install(state, { textured: model })
  }
}

// Switching modes during decoding shares work without changing the active mode.
function ensure(state, layer) {
  if (!state.loads.has(layer)) {
    state.loads.set(layer, loadLayer(state, layer).catch(error => {
      state.loads.delete(layer)
      throw error
    }))
  }
  return state.loads.get(layer)
}

function usesHeight() {
  return mode === "height" || mode === "displacement"
}

function updateInspection() {
  const state = current
  const shown = usesHeight() && state?.rendered === mode
  byId("inspection").hidden = !shown
  if (!shown) return
  const available = !!state.patches?.length
  byId("legend").hidden = mode !== "height" || !available
  byId("adjust").hidden = mode !== "displacement"
  byId("inspect-tools").hidden = !available
  byId("unavailable").hidden = available
  for (const id of ["strength", "flat", "unity", "focus", "isolate"]) byId(id).disabled = !available
  const scale = slider.valueAsNumber
  byId("factor").value = available ? scale.toFixed(2) + "×" : "—"
  byId("peak").hidden = mode !== "displacement"
  if (state.relief) byId("peak").textContent = "Scene peak " + Math.round(Math.abs(scale) * state.relief.peak * 1000) + " mm"
  if (!available) return
  const patch = state.patches[state.patch]
  const n = state.patches.length
  byId("focus").querySelector("span").textContent = !patch ? "Find surface" : n > 1 ? "Next surface" : "Recenter"
  byId("patch-info").textContent = patch ? (state.patch + 1) + " / " + n + " · " + patch.sampler :
    n + (n === 1 ? " mapped group" : " mapped groups")
  byId("patch-info").title = patch ? patch.asset + " · " + patch.sampler : ""
}

function paint() {
  const s = current
  if (!s?.mesh || s.rendered !== mode) return
  for (const layer of s.root.children) layer.visible = false
  let active = [mode === "geometry" ? s.mesh : s[mode]]
  if (usesHeight()) {
    if (!s.patches) {
      active = [s.authored]
    } else if (mode === "displacement" && slider.valueAsNumber === 0) {
      active = [isolate.checked ? s.flat : s.authored]
    } else {
      if (mode === "displacement") s.relief.displace(slider.valueAsNumber)
      if (!isolate.checked) active.push(mode === "height" ? s.context : s.rest)
    }
  }
  for (const layer of active) {
    layer.visible = true
    layer.traverse(obj => {
      if (!obj.isMesh) return
      for (const mat of [obj.material].flat()) {
        mat.polygonOffset = wire
        mat.polygonOffsetFactor = mat.polygonOffsetUnits = 1
      }
    })
  }
  // The textured exports retain the exact PLY positions and triangle winding.
  s.picking = active[0].isMesh ? active : [s.mesh]
  if (wire) {
    s.picking.forEach((obj, i) => {
      if (!s.lines[i]) {
        const line = new THREE.Mesh(obj.geometry, new THREE.MeshBasicMaterial({
          wireframe: true, color: 0x0b393a, transparent: true, opacity: .8, depthWrite: false,
        }))
        s.lines.push(line)
        s.root.add(line)
      }
      s.lines[i].geometry = obj.geometry
      s.lines[i].visible = true
    })
  }
  updateInspection()
  renderer.shadowMap.needsUpdate = true
  draw()
}

async function showMode(next = mode) {
  mode = next
  const state = current
  for (const button of modes) button.setAttribute("aria-pressed", button.dataset.mode === mode)
  byId("wire").setAttribute("aria-pressed", wire)
  if (!state?.mesh) return
  const layer = next === "geometry" ? "mesh" : (usesHeight() && !state.hasHeight ? "authored" : next)
  try {
    if (!state[layer]) {
      delete dialog.dataset.rendered
      byId("inspection").hidden = true
      status("Loading " + modesByName(next).textContent.toLowerCase() + "…")
      await ensure(state, layer)
    }
    if (current !== state || mode !== next) return
    state.rendered = mode
    dialog.dataset.rendered = mode
    status()
    paint()
  } catch (error) {
    if (current !== state || mode !== next) return
    console.error(error)
    if (mode !== "geometry") showMode("geometry")
    status("Could not display " + modesByName(next).textContent + ". Try again or download the GLB.")
  }
}

function modesByName(name) {
  return dialog.querySelector('[data-mode="' + name + '"]')
}

async function openScene(index) {
  clear()
  const card = cards[index]
  const data = card.dataset
  const yaw = THREE.MathUtils.degToRad(Number(data.yaw))
  const pitch = THREE.MathUtils.degToRad(Number(data.pitch))
  const state = {
    index, path: "viewer/" + data.model + "/", lens: Number(data.lens),
    root: new THREE.Group(), loads: new Map(), lines: [], patch: -1, hasHeight: Number(data.patches) > 0,
    forward: new THREE.Vector3(Math.sin(yaw)*Math.cos(pitch), Math.sin(pitch), -Math.cos(yaw)*Math.cos(pitch)),
  }
  current = state
  scene.add(state.root)
  isolate.checked = false
  byId("scene-name").textContent = data.road
  byId("count").textContent = Number(data.triangles).toLocaleString("en-US") + " source triangles"
  byId("progress").textContent = (index + 1) + " / " + cards.length
  const link = card.closest("article").querySelector('a[download$=".glb"]')
  byId("download").href = link.href
  byId("download").download = link.download
  if (!dialog.open) dialog.showModal()
  status("Loading mesh…")
  showMode()
  try {
    init()
  } catch (error) {
    console.error(error)
    status("3D requires WebGL 2. Open the GLB or Blender project on this device.")
    return
  }
  try {
    sun.position.set(-Math.sin(yaw + 0.72), 0.95, Math.cos(yaw + 0.72)).setLength(120)
    resize()
    const buffer = await bytes(state.path + "mesh.js")
    if (current !== state) return
    state.mesh = geometryMesh(new PLYLoader().parse(buffer))
    state.root.add(state.mesh)
    position("street")
    showMode()
  } catch (error) {
    if (current !== state) return
    console.error(error)
    status("Mesh unavailable. Reopen this scene to retry or use the GLB download.")
  }
}

function step(delta) {
  if (current) openScene((current.index + delta + cards.length) % cards.length)
}

cards.forEach((card, index) => card.addEventListener("click", () => openScene(index)))
for (const button of modes) button.addEventListener("click", () => showMode(button.dataset.mode))
byId("wire").onclick = () => {
  wire = !wire
  byId("wire").setAttribute("aria-pressed", wire)
  paint()
}
byId("focus").onclick = () => focusPatch(current.patch + 1)
isolate.onchange = () => {
  current.autoIsolate = false
  paint()
}
slider.oninput = () => {
  updateInspection()
  if (!sliderFrame) sliderFrame = requestAnimationFrame(() => {
    sliderFrame = null
    if (mode === "displacement") paint()
  })
}
for (const [id, value] of [["flat", 0], ["unity", 1]]) {
  byId(id).onclick = () => {
    slider.value = value
    paint()
  }
}
byId("previous").onclick = () => step(-1)
byId("next").onclick = () => step(1)
byId("street").onclick = () => position("street")
byId("overview").onclick = () => position("overview")
byId("reset").onclick = () => position(current?.view)
byId("close").onclick = () => dialog.close()
dialog.addEventListener("keydown", event => {
  if (event.ctrlKey || event.altKey || event.metaKey || event.repeat) return
  if (event.target === slider && event.key.startsWith("Arrow")) return
  if (event.key === "ArrowRight") step(1)
  if (event.key === "ArrowLeft") step(-1)
  if (event.key.toLowerCase() === "w") byId("wire").click()
  if (/^[1-6]$/.test(event.key)) {
    const button = modes[Number(event.key)-1]
    button.focus({ preventScroll: true })
    button.click()
  }
  if (event.key.toLowerCase() === "r") position(current?.view)
})
dialog.addEventListener("close", () => {
  clear()
  mode = "geometry"
  slider.value = 1
  wire = false
})
