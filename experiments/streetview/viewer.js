// SPDX-License-Identifier: GPL-3.0-or-later
import * as THREE from "three"
import { OrbitControls } from "three/addons/controls/OrbitControls.js"
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js"
import { PLYLoader } from "three/addons/loaders/PLYLoader.js"

const cards = Array.from(document.querySelectorAll(".photo"))
const dialog = document.querySelector("dialog")
const canvas = dialog.querySelector("canvas")
const message = dialog.querySelector(".message")
const modes = dialog.querySelectorAll("[data-mode]")
const byId = id => document.getElementById(id)
const scene = new THREE.Scene()
const camera = new THREE.PerspectiveCamera(45, 1, 0.035, 1500)
const sun = new THREE.DirectionalLight(0xfff4df, 2.6)
const fill = new THREE.DirectionalLight(0xddeaff, 0.95)
const ray = new THREE.Raycaster()
let controls, renderer, current, frame
let mode = "mesh"

function status(text = "") {
  message.textContent = text
  message.hidden = !text
}

// Render on demand. There is a single WebGL context for the entire gallery.
function draw() {
  if (frame || !current || !renderer) return
  frame = requestAnimationFrame(() => {
    frame = null
    if (current) renderer.render(scene, camera)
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
  scene.add(new THREE.HemisphereLight(0xecf5ff, 0xd2d2cd, 1.23), sun, fill)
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
  return ray.intersectObject(current.mesh.children[0], false).find(hit => hit.distance > 0.12)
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
  current.view = view
  if (view === "overview") {
    overview(current.mesh.children[0].geometry)
  } else {
    camera.position.set(0, 0, 0)
    camera.lookAt(current.forward)
    camera.updateMatrixWorld()
    // Orbit around the subject, even when the rest of the scene is behind the camera.
    const hit = intersection(new THREE.Vector2())
    controls.target.copy(current.forward).multiplyScalar(Math.min(hit?.distance ?? 12, 45))
  }
  controls.update()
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

function clay(buffer) {
  const geometry = new PLYLoader().parse(buffer)
  geometry.rotateX(-Math.PI / 2) // GTA Z up → glTF Y up
  geometry.computeVertexNormals()
  geometry.computeBoundingBox()
  const solid = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({
    color: 0xc9cdce, roughness: 0.89, side: THREE.DoubleSide,
    polygonOffsetFactor: 1, polygonOffsetUnits: 1,
  }))
  solid.castShadow = solid.receiveShadow = true
  const edges = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({
    wireframe: true, color: 0x0b393a, transparent: true, opacity: 0.78, depthWrite: false,
  }))
  return new THREE.Group().add(solid, edges)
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
  release(current?.mesh)
  release(current?.textured)
  renderer?.renderLists.dispose()
  current = null
}

async function loadTextures(state) {
  state.loading = true
  try {
    const buffer = await bytes(state.path + "textured.js")
    if (current !== state) return
    const model = (await new GLTFLoader().parseAsync(buffer, "")).scene
    if (current !== state) return release(model)
    model.traverse(obj => {
      if (obj.isMesh) obj.castShadow = obj.receiveShadow = true
    })
    state.textured = model
    scene.add(model)
    showMode()
  } catch (error) {
    if (current !== state) return
    console.error(error)
    if (mode === "textured") {
      showMode("mesh")
      status("Texture preview unavailable. Showing the mesh. Try Textured again or open the GLB.")
    }
  } finally {
    state.loading = false
  }
}

function showMode(next = mode) {
  mode = next
  for (const button of modes) button.setAttribute("aria-pressed", button.dataset.mode === mode)
  if (!current?.mesh) return
  const wire = mode === "wire"
  const textured = mode === "textured"
  current.mesh.visible = !(textured && current.textured)
  current.mesh.children[0].material.polygonOffset = wire
  current.mesh.children[1].visible = wire
  if (current.textured) current.textured.visible = textured
  const waiting = textured && !current.textured
  status(waiting ? "Loading textures…" : "")
  if (waiting && !current.loading) loadTextures(current)
  renderer.shadowMap.needsUpdate = true
  draw()
}

async function openScene(index) {
  clear()
  const card = cards[index]
  const data = card.dataset
  const yaw = THREE.MathUtils.degToRad(Number(data.yaw))
  const pitch = THREE.MathUtils.degToRad(Number(data.pitch))
  const state = {
    index, path: "viewer/" + data.model + "/", lens: Number(data.lens),
    forward: new THREE.Vector3(Math.sin(yaw)*Math.cos(pitch), Math.sin(pitch), -Math.cos(yaw)*Math.cos(pitch)),
  }
  current = state
  byId("scene-name").textContent = data.road
  byId("count").textContent = Number(data.triangles).toLocaleString("en-US") + " triangles"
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
    fill.position.set(-Math.sin(yaw - 1.15), 0.28, Math.cos(yaw - 1.15))
    resize()
    const buffer = await bytes(state.path + "mesh.js")
    if (current !== state) return
    state.mesh = clay(buffer)
    scene.add(state.mesh)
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
byId("previous").onclick = () => step(-1)
byId("next").onclick = () => step(1)
byId("street").onclick = () => position("street")
byId("overview").onclick = () => position("overview")
byId("reset").onclick = () => position(current?.view)
byId("close").onclick = () => dialog.close()
dialog.addEventListener("keydown", event => {
  if (event.ctrlKey || event.altKey || event.metaKey || event.repeat) return
  if (event.key === "ArrowRight") step(1)
  if (event.key === "ArrowLeft") step(-1)
  if (event.key.toLowerCase() === "r") position(current?.view)
})
dialog.addEventListener("close", () => {
  clear()
  mode = "mesh"
})
