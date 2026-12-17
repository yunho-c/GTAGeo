// SPDX-License-Identifier: GPL-3.0-or-later
import * as THREE from "three"

const neutral = { color: 0xc9cdce, roughness: 0.89, side: THREE.DoubleSide }
const quarterTurn = -Math.PI / 2

function shaded(geometry, material = new THREE.MeshStandardMaterial(neutral)) {
  const mesh = new THREE.Mesh(geometry, material)
  mesh.castShadow = mesh.receiveShadow = true
  return mesh
}

export function geometryMesh(geometry) {
  geometry.rotateX(quarterTurn) // GTA Z up → glTF Y up
  geometry.computeVertexNormals()
  geometry.computeBoundingBox()
  return shaded(geometry)
}

// All modes share the same local origin. Keep the PLY's recomputed normals intact.
function surface(base, index, normal) {
  const geometry = new THREE.BufferGeometry()
  geometry.setAttribute("position", base.getAttribute("position"))
  geometry.setAttribute("normal", normal)
  return geometry.setIndex(index)
}

export function authoredMesh(base, buffer) {
  const normal = new THREE.BufferAttribute(new Float32Array(buffer), 3)
  const fallback = base.getAttribute("normal")
  if (normal.count !== fallback.count) throw new Error("Mismatched source normals")
  const vector = new THREE.Vector3()
  for (let i = 0; i < normal.count; i++) {
    const { x, y, z } = vector.fromBufferAttribute(normal, i)
    const length = vector.length()
    if (Number.isFinite(length) && length > 1e-6) {
      normal.setXYZ(i, x / length, z / length, -y / length)
    } else {
      normal.copyAt(i, fallback, i)
    }
  }
  return shaded(surface(base, base.index, normal))
}

export function detailMesh(model) {
  // Share positions, UVs, tangents and normal textures with the textured scene.
  const clone = model.clone()
  const materials = new Map()
  clone.traverse(obj => {
    if (!obj.isMesh) return
    const source = obj.material
    if (!materials.has(source)) {
      const material = new THREE.MeshStandardMaterial({
        ...neutral, normalMap: source.normalMap, normalScale: source.normalScale.clone(),
        alphaTest: source.alphaTest,
      })
      if (source.alphaTest && source.map) {
        // The foliage cutout lives in the diffuse alpha channel. Discard its RGB.
        material.map = source.map
        material.onBeforeCompile = shader => {
          shader.fragmentShader = shader.fragmentShader.replace("#include <map_fragment>",
            "#include <map_fragment>\n diffuseColor.rgb = diffuse;")
        }
      }
      materials.set(source, material)
    }
    obj.material = materials.get(source)
  })
  return clone
}

function grayscale(pixels, width, height) {
  const rgba = new Uint8Array(4 * pixels.length)
  for (let i = 0; i < pixels.length; i++) {
    rgba[4*i] = rgba[4*i+1] = rgba[4*i+2] = pixels[i]
    rgba[4*i+3] = 255
  }
  const map = new THREE.DataTexture(rgba, width, height)
  map.wrapS = map.wrapT = THREE.RepeatWrapping
  map.colorSpace = THREE.SRGBColorSpace
  map.generateMipmaps = true
  map.minFilter = THREE.LinearMipmapLinearFilter
  map.magFilter = THREE.LinearFilter
  map.needsUpdate = true
  return new THREE.MeshBasicMaterial({ map, side: THREE.DoubleSide, toneMapped: false })
}

export function heightMeshes(base, buffer) {
  const length = new DataView(buffer).getUint32(0, true)
  const header = new TextDecoder().decode(new Uint8Array(buffer, 4, length))
  const { patches, textures } = JSON.parse(header)
  const offset = 4 + length
  const materials = textures.map(({width, height, offset: start}) =>
    grayscale(new Uint8Array(buffer, offset + start, width * height), width, height))
  const uv = new Float32Array(2 * base.getAttribute("position").count)
  const indices = base.index.array
  const size = patches.reduce((sum, p) => sum + 3 * p.count, 0)
  const region = new indices.constructor(size)
  const rest = new indices.constructor(indices.length - size)
  const geometry = surface(base, new THREE.BufferAttribute(region, 1), base.getAttribute("normal"))
  let cursor = 0, mapped = 0
  for (const p of patches) {
    uv.set(new Float32Array(buffer, offset + p.uv, 2 * p.vertices), 2 * p.start)
    const start = p.first * 3, n = p.count * 3
    rest.set(indices.subarray(cursor, start), cursor - mapped)
    region.set(indices.subarray(start, start + n), mapped)
    geometry.addGroup(mapped, n, p.texture)
    cursor = start + n
    mapped += n
  }
  rest.set(indices.subarray(cursor), cursor - mapped)
  geometry.setAttribute("uv", new THREE.BufferAttribute(uv, 2))
  const backdrop = surface(base, new THREE.BufferAttribute(rest, 1), base.getAttribute("normal"))
  const context = shaded(backdrop, new THREE.MeshStandardMaterial({ ...neutral, color: 0x52858a }))
  // Visit nearby, substantial surfaces first, showing each distinct map before repeats.
  for (const p of patches) p.frame = closeup(base, p)
  patches.sort((a, b) => b.frame.priority - a.frame.priority)
  const seen = new Set()
  for (const p of patches) {
    p.repeat = seen.has(p.texture)
    seen.add(p.texture)
  }
  patches.sort((a, b) => a.repeat - b.repeat)
  return { height: new THREE.Mesh(geometry, materials), flat: shaded(geometry),
    context, rest: shaded(backdrop), patches }
}

export function reliefMesh(buffer) {
  const count = new DataView(buffer).getUint32(0, true)
  const geometry = new THREE.BufferGeometry()
  geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(buffer, 4, 3*count), 3))
  geometry.setAttribute("normal", new THREE.BufferAttribute(new Float32Array(buffer, 4+12*count, 3*count), 3))
  const amount = new Float32Array(buffer, 4+24*count, count)
  geometry.setIndex(new THREE.BufferAttribute(new Uint32Array(buffer, 4+28*count), 1))
  geometry.rotateX(quarterTurn)
  const position = geometry.getAttribute("position").setUsage(THREE.DynamicDrawUsage)
  const normal = geometry.getAttribute("normal").setUsage(THREE.DynamicDrawUsage)
  const original = position.array.slice()
  const authored = normal.array.slice()
  geometry.computeVertexNormals()
  const unshifted = normal.array.slice()
  const mesh = shaded(geometry)
  let peak = 0
  for (const d of amount) peak = Math.max(peak, Math.abs(d))

  // Absolute offsets prevent drift after repeated slider changes. Updating the
  // positions on the CPU also updates picking, shadows and the wireframe.
  function displace(scale) {
    if (mesh.userData.scale === scale) return
    mesh.userData.scale = scale
    for (let i = 0; i < count; i++) {
      const d = amount[i] * scale
      for (let j = 3*i; j < 3*i+3; j++) position.array[j] = original[j] + d * authored[j]
    }
    position.needsUpdate = true
    geometry.computeVertexNormals()
    // Apply the change in geometric normals on top of the authored shading.
    for (let j = 0; j < normal.array.length; j++) {
      normal.array[j] = authored[j] + (normal.array[j] - unshifted[j])
    }
    geometry.normalizeNormals()
    geometry.computeBoundingSphere()
  }
  return { mesh, displace, peak }
}

// The preview builder budgets extra triangles around this original face.
function closeup(geometry, p) {
  const pos = geometry.getAttribute("position")
  const idx = geometry.index.array
  const tri = new THREE.Triangle().setFromAttributeAndIndices(pos, ...idx.subarray(3*p.focus, 3*p.focus+3))
  const target = tri.getMidpoint(new THREE.Vector3())
  const direction = tri.getNormal(new THREE.Vector3())
  const { a, b, c } = tri
  const width = Math.min(a.distanceTo(b), b.distanceTo(c), c.distanceTo(a))
  const distance = THREE.MathUtils.clamp(1.3 * Math.sqrt(2 * tri.getArea()), Math.min(1.6, 20 * width), 3)
  // A mildly oblique angle makes the displaced silhouette easier to see.
  if (Math.abs(direction.y) > .9) {
    direction.y = Math.abs(direction.y)
    direction.x += .65
  } else direction.applyAxisAngle(new THREE.Vector3(0, 1, 0), .35)
  direction.normalize()
  const priority = Math.sqrt(Math.min(p.count, 2000)) / (1 + target.length())
  return { target, direction, distance, priority }
}
