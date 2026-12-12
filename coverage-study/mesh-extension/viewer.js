const $ = (id) => document.getElementById(id);
const num = (n) => n.toLocaleString("en-US");
const pct = (n, d = 1) => ((100 * n) / d).toFixed(1) + "%";
const row = (name, value) =>
  '<div class="row"><span>' + name + "</span><b>" + value + "</b></div>";
const stage = $("stage"),
  canvas = $("mesh"),
  marks = $("marks"),
  ctx = marks.getContext("2d");
let current,
  mode = "both",
  raw,
  sceneNo = 0,
  gl,
  program,
  uniforms = {},
  geometry = [],
  textures = [],
  buffers = [];
let heading,
  pitch,
  zoom = 1,
  offset = [0, 0],
  center,
  span,
  W,
  H,
  scale,
  frame = 0;
const showNotice = (msg) => {
  $("notice").textContent = msg;
  $("notice").hidden = !msg;
};
const presets = {
  "20190126_124517": [81, [-151.112, 215.178, -499.169], 11],
  "20190221_150216": [75, [-1616.52, 232.467, 454.962], 53],
  "20190127_165303": [75, [2197.055, 174.807, -4922.889], 1],
  "20190126_132037": [75, [23.527, 124.923, 436.172], 1],
};
function inspector(s) {
  if (!presets[s.key]) {
    const url = new URL("http://g14w:8771/inspector/");
    url.search = new URLSearchParams({
      scene: s.scene,
      reconstruction:
        s.captured === false ? "mapanything-depth" : "captured-depth",
    });
    url.hash = new URLSearchParams({
      layer: "mesh",
      meshSource: "capture-hull",
      rigs: "1",
      comparison: "split",
      pano: s.stations[0],
    });
    return url.href;
  }
  const [fov, position, n] = presets[s.key],
    heading = s.pose[0],
    pitch = -s.pose[1];
  const url = new URL("http://g14w:8771/inspector/");
  url.search = new URLSearchParams({
    scene: s.scene,
    reconstruction: "captured-depth",
  });
  url.hash = new URLSearchParams({
    layer: "mesh",
    meshSource: "capture-hull",
    rigs: "1",
    comparison: "split",
    pano: s.stations[n - 1],
    fov,
    heading,
    pitch,
    flight: JSON.stringify({ heading, pitch, position, follow: true }),
  });
  return url.href;
}
function poseEnabled() {
  return $("pose").getAttribute("aria-pressed") === "true";
}
function setPose(on) {
  $("pose").setAttribute("aria-pressed", on);
  request();
}
$("pose").onclick = () => {
  if (!geometry.length) return;
  if (poseEnabled()) {
    reset();
    return;
  }
  [heading, pitch] = current.pose;
  setPose(true);
};
const notes = {
  "20190126_132037":
    "All three stations lie outside the old footprint. Switch to Original crop to see the detached fragments.",
  "20190127_165303":
    "Only about half of the exterior cells recover. Turn on Gaps to inspect what remains around the road.",
  "20190126_124517":
    "The Near layer causes most lost matches. Hide it to inspect the bend and buildings.",
  "20190221_150216":
    "Under-coverage control. New geometry fills some road gaps, but the cameras still lack views of hidden façades.",
};
function pathIcon(points) {
  const xs = points.map((p) => p[0]),
    ys = points.map((p) => p[2]);
  const x = Math.min(...xs),
    y = Math.min(...ys);
  const k = Math.min(
    44 / (Math.max(...xs) - x || 1),
    32 / (Math.max(...ys) - y || 1),
  );
  const path = points.map((p) => [
    28 + k * (p[0] - (Math.max(...xs) + x) / 2),
    22 + k * (p[2] - (Math.max(...ys) + y) / 2),
  ]);
  return (
    '<svg viewBox="0 0 56 44" aria-hidden="true"><polyline points="' +
    path.join(" ") +
    '" fill="none" stroke="currentColor" stroke-width="1.3" opacity=".55"/>' +
    path
      .map(
        ([x, y]) =>
          '<circle cx="' +
          x +
          '" cy="' +
          y +
          '" r="' +
          (points.length < 5 ? 3 : 1.65) +
          '" fill="currentColor"/>',
      )
      .join("") +
    "</svg>"
  );
}
scenes.forEach((s, i) => {
  const el = document.createElement("button");
  el.className = "scene";
  el.innerHTML =
    pathIcon(s.cameras) +
    "<span><strong>" +
    s.short +
    "</strong><small>" +
    s.label +
    " · " +
    s.cameras.length +
    " views</small></span>";
  el.onclick = () => loadScene(i);
  $("scenes").appendChild(el);
});
function agreement() {
  const m = current.totals[$("range").value];
  $("agreement").innerHTML =
    '<div class="readout"><strong>' +
    pct(m.before, m.n) +
    "</strong><span>→</span><strong>" +
    pct(m.after, m.n) +
    "</strong><small>" +
    (m.after >= m.before ? "+" : "") +
    (((m.after - m.before) * 100) / m.n).toFixed(1) +
    " pp</small></div>" +
    '<div class="rail"><i style="width:' +
    pct(Math.min(m.after, m.before), m.n) +
    '"></i><i class="new" style="width:' +
    pct(Math.abs(m.after - m.before), m.n) +
    (m.before > m.after ? ";background:#c15e2b" : "") +
    '"></i></div>' +
    '<p class="caption">Original → extended · ' +
    num(m.n) +
    " valid rays</p>" +
    row("Newly correct", num(m.gained)) +
    row("Lost matches", num(m.lost)) +
    row("New foreground", num(m.new_foreground)) +
    "<details><summary>Ray counts</summary>" +
    row("Correct before", num(m.before)) +
    row("Correct after", num(m.after)) +
    row("No hit through 82 m, before", num(m.was_missing)) +
    row("No hit through 82 m, after", num(m.now_missing)) +
    '<p class="caption">New foreground includes lost matches and newly obstructed rays that were already wrong.</p></details>';
}
function panel() {
  const s = current,
    m = s.totals.extra_cells,
    surf = s.surface;
  $("identity").innerHTML =
    '<div class="line"><span class="micro">' +
    s.key +
    " · " +
    (s.eligible === false
      ? "Historical"
      : s.split === "test"
        ? "Test · diagnostic"
        : "Train") +
    '</span><span class="pill">' +
    s.label +
    "</span></div><h2>" +
    s.name +
    "</h2><p>" +
    s.cameras.length +
    " stations · " +
    (s.panos ? s.panos + " with panorama range" : "Recorded depth faces") +
    '</p><div class="line"><span class="link">Original crop</span><a class="link" href="' +
    inspector(s) +
    '" target="_blank" rel="noopener">Open in Inspector ↗</a></div>' +
    row("Extra coverage / under-coverage", pct(s.extra) + " / " + pct(s.gap));
  agreement();
  $("coverage").innerHTML =
    '<div class="line"><h3>Beyond the crop</h3><b class="stat">' +
    pct(m.gained, m.n) +
    "</b></div><p>" +
    num(m.gained) +
    " of " +
    num(m.n) +
    " exterior cells recovered. " +
    num(s.missed.length) +
    ' still lack a majority of correct hits.</p><p class="note">' +
    (notes[s.key] ??
      (s.captured === false
        ? "Inspector offers MapAnything for this scene. This audit uses archived capture depths."
        : s.label === "Both"
          ? "This crop also has under-covered surfaces. The extension leaves the camera positions unchanged."
          : "Switch to Original crop and turn on Gaps to locate the exterior cells. Then compare with Extended.")) +
    "</p>";
  const source = s.totals.added_first_hit;
  $("geometry").innerHTML =
    '<div class="line"><h3>Mesh layers</h3><span class="micro">Triangles</span></div>' +
    row("Original crop", num(s.counts.base)) +
    row("Added HD", "+" + num(s.counts.hd)) +
    row("Added Near", "+" + num(s.counts.near)) +
    row("Added vegetation", "+" + num(s.counts.plants)) +
    row("Full extension", num(s.triangleCount)) +
    '<p class="caption">Layer switches affect the preview only.</p><details><summary>Support and errors by layer</summary>' +
    (source
      ? "<table><thead><tr><th>All rays</th><th>Gained</th><th>Lost</th><th>Too close</th></tr></thead><tbody>" +
        ["hd", "near", "plants"]
          .map(
            (k, i) =>
              "<tr><td>" +
              ["HD", "Near", "Plants"][i] +
              "</td><td>" +
              num(source[k].gained) +
              "</td><td>" +
              num(source[k].lost) +
              "</td><td>" +
              num(source[k].new_foreground) +
              "</td></tr>",
          )
          .join("") +
        "</tbody></table>"
      : "") +
    row("Added solids", num(Math.round(surf.added_solid_area_m2)) + " m²") +
    row("Confirmed by ≥1 station", pct(surf.direct, surf.samples)) +
    row("Confirmed by ≥2 stations", pct(surf.two_views, surf.samples)) +
    '<p class="caption">Based on 50,000 area-weighted samples of added solids. Counts by layer use the first new surface hit, over all ranges.</p></details>';
  $("near").checked = true;
  document.querySelector("aside").scrollTop = 0;
}
if (new URLSearchParams(location.search).get("range") === "all") {
  $("range").value = "all";
}
$("range").onchange = agreement;
$("about").onclick = () => $("method").showModal();
$("save").onclick = () => {
  if (!raw) return;
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([raw], { type: "model/gltf-binary" }));
  a.download = current.key + ".glb";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
};
function setup() {
  gl = canvas.getContext("webgl2", { alpha: true, antialias: true });
  if (!gl) throw Error("WebGL 2 unavailable. You can still download the GLB.");
  const shader = (kind, code) => {
    const s = gl.createShader(kind);
    gl.shaderSource(s, code);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS))
      throw Error(gl.getShaderInfoLog(s));
    return s;
  };
  program = gl.createProgram();
  gl.attachShader(
    program,
    shader(
      gl.VERTEX_SHADER,
      `#version 300 es
 layout(location=0) in vec3 vertex;
 layout(location=1) in vec2 coord;
 uniform vec3 rightAxis,upAxis,viewAxis,origin;
 uniform vec2 shift;
 uniform bool perspective;
 out vec2 uv;
 out vec3 p;
 void main(){
  p=vertex-origin;
  uv=coord;
  vec2 xy=vec2(dot(p,rightAxis),dot(p,upAxis));
  float d=-dot(viewAxis,p);
  if(perspective) gl_Position=vec4(xy+shift*d,1.0010005*d-2.0010005,d);
  else gl_Position=vec4(xy+shift,d,1.);
 }`,
    ),
  );
  gl.attachShader(
    program,
    shader(
      gl.FRAGMENT_SHADER,
      `#version 300 es
 precision highp float;
 uniform sampler2D tex;
 uniform bool masked;
 uniform vec3 tint;
 in vec2 uv;
 in vec3 p;
 out vec4 frag;
 void main(){
  vec3 n=normalize(cross(dFdx(p),dFdy(p)));
  if(masked && texture(tex,uv).a<.33)discard;
  float light=.49+.28*abs(n.y)+.24*dot(n,normalize(vec3(-.54,.77,.4)));
  frag=vec4(tint*light,1.);
 }`,
    ),
  );
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS))
    throw Error(gl.getProgramInfoLog(program));
  gl.useProgram(program);
  for (const name of [
    "rightAxis",
    "upAxis",
    "viewAxis",
    "origin",
    "shift",
    "masked",
    "tint",
    "perspective",
  ])
    uniforms[name] = gl.getUniformLocation(program, name);
  gl.enable(gl.DEPTH_TEST);
  gl.clearColor(0, 0, 0, 0);
}
function release() {
  if (gl) {
    geometry.forEach((g) => gl.deleteVertexArray(g.vao));
    textures.forEach((t) => gl.deleteTexture(t));
    buffers.forEach((b) => gl.deleteBuffer(b));
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
  }
  geometry = [];
  buffers = [];
  textures = [];
  raw = null;
  ctx.clearRect(0, 0, W, H);
}
async function upload(data, token) {
  if (!gl) setup();
  const n = new Uint32Array(data, 12, 1)[0];
  const doc = JSON.parse(new TextDecoder().decode(new Uint8Array(data, 20, n)));
  const offset = (i) => 28 + n + doc.bufferViews[i].byteOffset;
  const images = await Promise.all(
    (doc.images || []).map((image) => {
      const bytes = new Uint8Array(
        data,
        offset(image.bufferView),
        doc.bufferViews[image.bufferView].byteLength,
      );
      return createImageBitmap(new Blob([bytes], { type: "image/png" }), {
        premultiplyAlpha: "none",
        colorSpaceConversion: "none",
      });
    }),
  );
  if (token !== sceneNo) {
    images.forEach((i) => i.close());
    return;
  }
  if (!images.length) {
    const t = gl.createTexture();
    textures.push(t);
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texImage2D(
      gl.TEXTURE_2D,
      0,
      gl.RGBA,
      1,
      1,
      0,
      gl.RGBA,
      gl.UNSIGNED_BYTE,
      new Uint8Array([255, 255, 255, 255]),
    );
  }
  images.forEach((img) => {
    const t = gl.createTexture();
    textures.push(t);
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
    img.close();
  });
  function put(target, arr) {
    const b = gl.createBuffer();
    buffers.push(b);
    gl.bindBuffer(target, b);
    gl.bufferData(target, arr, gl.STATIC_DRAW);
  }
  for (const node of doc.nodes) {
    for (const pr of doc.meshes[node.mesh].primitives) {
      const vao = gl.createVertexArray();
      gl.bindVertexArray(vao);
      function vertex(a, loc, size) {
        const acc = doc.accessors[a];
        const arr = new Float32Array(
          data,
          offset(acc.bufferView),
          acc.count * size,
        );
        put(gl.ARRAY_BUFFER, arr);
        gl.enableVertexAttribArray(loc);
        gl.vertexAttribPointer(loc, size, gl.FLOAT, false, 0, 0);
        return arr;
      }
      const positions = vertex(pr.attributes.POSITION, 0, 3);
      if (node.extras.plant) vertex(pr.attributes.TEXCOORD_0, 1, 2);
      const idx = doc.accessors[pr.indices],
        type = idx.componentType;
      const Index = type === 5123 ? Uint16Array : Uint32Array;
      put(
        gl.ELEMENT_ARRAY_BUFFER,
        new Index(data, offset(idx.bufferView), idx.count),
      );
      const material = doc.materials[pr.material];
      const image =
        material.alphaMode === "MASK"
          ? doc.textures[material.pbrMetallicRoughness.baseColorTexture.index]
              .source
          : -1;
      geometry.push({
        ...node.extras,
        vao,
        positions,
        count: idx.count,
        type,
        image,
      });
    }
  }
  gl.bindVertexArray(null);
  if (geometry.reduce((n, g) => n + g.count / 3, 0) !== current.triangleCount)
    throw Error("Triangle count mismatch");
  reset();
  if (gl.getError() !== gl.NO_ERROR)
    throw Error("The graphics device could not load this scene.");
  showNotice("");
}
async function loadScene(i) {
  const token = ++sceneNo;
  release();
  current = scenes[i];
  $("pose").style.display = presets[current.key] ? "" : "none";
  mode = "both";
  document
    .querySelectorAll(".scene")
    .forEach((el, j) => el.setAttribute("aria-pressed", i === j));
  $("save").disabled = true;
  panel();
  refresh();
  showNotice("Loading " + current.short + "…");
  try {
    const txt = $("glb-" + current.key).textContent;
    const decoded = atob(txt),
      bytes = new Uint8Array(decoded.length);
    for (let k = 0; k < bytes.length; k++) bytes[k] = decoded.charCodeAt(k);
    const blob = new Blob([bytes]);
    const data = await new Response(
      blob.stream().pipeThrough(new DecompressionStream("gzip")),
    ).arrayBuffer();
    if (token !== sceneNo) return;
    raw = data;
    $("save").disabled = false;
    await upload(data, token);
  } catch (error) {
    if (token === sceneNo) {
      console.error(error);
      showNotice(error.message);
    }
  }
}
function axes() {
  const h = (heading * Math.PI) / 180,
    p = (pitch * Math.PI) / 180;
  const a = Math.cos(h),
    b = Math.sin(h),
    c = Math.cos(p),
    d = Math.sin(p);
  return [
    [a, 0, b],
    [b * d, c, -a * d],
    [-b * c, d, a * c],
  ];
}
const dot = (p, v) => p[0] * v[0] + p[1] * v[1] + p[2] * v[2];
function reset(top = false) {
  if (!geometry.length) return;
  setPose(false);
  [heading, pitch] = top ? [0, 90] : current.pose;
  const ax = axes(),
    lo = [Infinity, Infinity, Infinity],
    hi = lo.map((x) => -x);
  function extend(v) {
    for (let j = 0; j < v.length; j += 3) {
      for (let k = 0; k < 3; k++) {
        const a = ax[k],
          d = v[j] * a[0] + v[j + 1] * a[1] + v[j + 2] * a[2];
        lo[k] = Math.min(lo[k], d);
        hi[k] = Math.max(hi[k], d);
      }
    }
  }
  geometry.forEach((g) => extend(g.positions));
  current.cameras.forEach(extend);
  const m = lo.map((x, i) => (x + hi[i]) / 2);
  center = [0, 1, 2].map(
    (i) => m[0] * ax[0][i] + m[1] * ax[1][i] + m[2] * ax[2][i],
  );
  span = hi.map((x, i) => Math.max(1, x - lo[i]));
  offset = [0, 0];
  zoom = 1;
  request();
}
function refresh() {
  document
    .querySelectorAll("[data-mode]")
    .forEach((el) => el.setAttribute("aria-pressed", el.dataset.mode === mode));
  function legend(type, label) {
    return '<span><i class="dot ' + type + '"></i>' + label + "</span>";
  }
  $("legend").innerHTML =
    (mode !== "add" ? legend("", "Original crop") : "") +
    (mode !== "base"
      ? legend($("color").checked ? "add" : "", "Added mesh")
      : "") +
    ($("cams").checked ? legend("cam", "Stations") : "") +
    ($("gaps").checked
      ? legend("warn", mode === "base" ? "Exterior cells" : "Unresolved cells")
      : "");
  request();
}
function request() {
  if (!frame) frame = requestAnimationFrame(draw);
}
function draw() {
  frame = 0;
  if (!geometry.length) return;
  const ratio = Math.min(2, window.devicePixelRatio || 1);
  W = stage.clientWidth;
  H = stage.clientHeight;
  if (
    canvas.width !== Math.round(W * ratio) ||
    canvas.height !== Math.round(H * ratio)
  ) {
    canvas.width = marks.width = Math.round(W * ratio);
    canvas.height = marks.height = Math.round(H * ratio);
  }
  const [r, u, v] = axes(),
    match = poseEnabled();
  const [fov, eye, active] = presets[current.key] || [75, center, 0];
  const height = Math.min(H - (W < 600 ? 138 : 174), ((W - 24) * 937) / 678),
    width = (height * 678) / 937;
  const focal = width / (2 * Math.tan((fov * Math.PI) / 360));
  const origin = match ? eye : center;
  scale =
    zoom *
    0.9 *
    Math.min((W - 15) / span[0], (H - (W < 600 ? 100 : 150)) / span[1]);
  const mid = [W / 2 + offset[0], H / 2 + offset[1] + (W < 600 ? 4 : 14)];
  if (match) {
    mid[0] = W / 2;
    mid[1] = H / 2 + (W < 600 ? 0 : 14);
    scale = focal;
  }
  gl.viewport(0, 0, canvas.width, canvas.height);
  gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
  if (match) {
    gl.enable(gl.SCISSOR_TEST);
    gl.scissor(
      Math.round((mid[0] - width / 2) * ratio),
      Math.round((H - mid[1] - height / 2) * ratio),
      Math.round(width * ratio),
      Math.round(height * ratio),
    );
  }
  gl.uniform1i(uniforms.perspective, match);
  gl.uniform3fv(uniforms.origin, origin);
  gl.uniform3fv(
    uniforms.rightAxis,
    r.map((x) => (2 * x * scale) / W),
  );
  gl.uniform3fv(
    uniforms.upAxis,
    u.map((x) => (2 * x * scale) / H),
  );
  gl.uniform3fv(
    uniforms.viewAxis,
    match ? v : v.map((x) => x / Math.hypot(...span)),
  );
  gl.uniform2f(uniforms.shift, (2 * mid[0]) / W - 1, 1 - (2 * mid[1]) / H);
  const plants = $("plants").checked,
    near = $("near").checked,
    highlight = $("color").checked;
  for (const g of geometry) {
    if (
      (g.plant && !plants) ||
      (g.tier === "near" && !near) ||
      (g.added && mode === "base") ||
      (!g.added && mode === "add")
    )
      continue;
    gl.bindVertexArray(g.vao);
    gl.bindTexture(gl.TEXTURE_2D, textures[Math.max(0, g.image)]);
    gl.uniform1i(uniforms.masked, g.image >= 0);
    gl.uniform3fv(
      uniforms.tint,
      g.added && highlight ? [0.37, 0.93, 0.74] : [0.78, 0.825, 0.86],
    );
    gl.drawElements(gl.TRIANGLES, g.count, g.type, 0);
  }
  gl.disable(gl.SCISSOR_TEST);
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, W, H);
  ctx.save();
  if (match) {
    ctx.beginPath();
    ctx.rect(mid[0] - width / 2, mid[1] - height / 2, width, height);
    ctx.lineWidth = 1;
    ctx.strokeStyle = "#cadfda88";
    ctx.stroke();
    ctx.clip();
  }
  function project(p) {
    const q = p.map((x, i) => x - origin[i]);
    const dist = match ? -dot(q, v) : 1;
    if (dist < 1) return [-100, -100];
    return [
      mid[0] + (dot(q, r) * scale) / dist,
      mid[1] - (dot(q, u) * scale) / dist,
    ];
  }
  if ($("gaps").checked) {
    ctx.fillStyle = "#ff944bce";
    const size = Math.min(10, Math.max(2, match ? 2.2 : scale * 0.75));
    const marker = (p) => {
      const [x, y] = project(p);
      ctx.fillRect(x - size / 2, y - size / 2, size, size);
    };
    current.missed.forEach(marker);
    if (mode === "base") current.recovered.forEach(marker);
  }
  if ($("cams").checked) {
    const positions = current.cameras.map(project);
    const labels = [];
    ctx.font = "bold 10px Menlo, monospace";
    ctx.textAlign = "center";
    for (const [i, [x, y]] of positions.entries()) {
      if (x < 0 || x > W || y < 0 || y > H) continue;
      ctx.beginPath();
      ctx.arc(x, y, 3.6, 0, Math.PI * 2);
      ctx.fillStyle = match && active === i + 1 ? "#38ff76" : "#fff7a2";
      ctx.fill();
      ctx.strokeStyle = "#192327";
      ctx.lineWidth = 1.3;
      ctx.stroke();
      if (
        positions.some(
          ([a, b]) => Math.abs(a - x) < 15 && Math.abs(b - y + 15) < 11,
        ) ||
        labels.some(([a, b]) => Math.abs(a - x) < 31 && Math.abs(b - y) < 17)
      )
        continue;
      labels.push([x, y]);
      ctx.fillStyle = "#12272cf2";
      ctx.fillRect(x - 13, y - 23, 26, 15);
      ctx.fillStyle = "#fffac0";
      ctx.fillText("P" + String(i + 1).padStart(2, "0"), x, y - 12);
    }
  }
  ctx.restore();
}
const pointers = new Map();
canvas.onpointerdown = (e) => {
  canvas.setPointerCapture(e.pointerId);
  pointers.set(e.pointerId, [e.clientX, e.clientY]);
};
canvas.onpointerup =
  canvas.onpointercancel =
  canvas.onlostpointercapture =
    (e) => pointers.delete(e.pointerId);
canvas.oncontextmenu = (e) => e.preventDefault();
canvas.onpointermove = (e) => {
  if (!pointers.has(e.pointerId) || !geometry.length) return;
  if (poseEnabled()) setPose(false);
  const [x, y] = pointers.get(e.pointerId),
    dx = e.clientX - x,
    dy = e.clientY - y;
  if (pointers.size === 2) {
    const [a, b] = Array.from(pointers.entries()).find(
      ([id]) => id !== e.pointerId,
    )[1];
    zoomBy(
      Math.hypot(e.clientX - a, e.clientY - b) /
        Math.max(1, Math.hypot(x - a, y - b)),
    );
  } else if (e.shiftKey || e.buttons > 1) {
    offset[0] += dx;
    offset[1] += dy;
  } else {
    heading -= dx * 0.35;
    pitch = Math.max(-89, Math.min(90, pitch + dy * 0.35));
  }
  pointers.set(e.pointerId, [e.clientX, e.clientY]);
  request();
};
function zoomBy(factor, x = 0, y = 0) {
  if (poseEnabled()) setPose(false);
  const old = zoom;
  zoom = Math.max(0.16, Math.min(60, zoom * factor));
  offset = [
    x + ((offset[0] - x) * zoom) / old,
    y + ((offset[1] - y) * zoom) / old,
  ];
  request();
}
canvas.addEventListener(
  "wheel",
  (e) => {
    e.preventDefault();
    const amount = e.deltaY * (e.deltaMode ? 14 : 1);
    zoomBy(
      Math.exp(Math.max(-0.5, Math.min(0.5, -amount * 0.002))),
      e.offsetX - W / 2,
      e.offsetY - H / 2 - (W < 600 ? 4 : 14),
    );
  },
  { passive: false },
);
$("plus").onclick = () => zoomBy(1.4);
$("minus").onclick = () => zoomBy(1 / 1.4);
$("fit").onclick = () => reset();
$("top").onclick = () => reset(true);
document.querySelectorAll("[data-mode]").forEach(
  (el) =>
    (el.onclick = () => {
      mode = el.dataset.mode;
      refresh();
    }),
);
document
  .querySelectorAll("#options input")
  .forEach((el) => (el.onchange = refresh));
window.addEventListener("keydown", (e) => {
  if (
    e.altKey ||
    e.ctrlKey ||
    e.metaKey ||
    $("method").open ||
    e.target.matches("select")
  )
    return;
  const key = ["1", "2", "3"].indexOf(e.key);
  if (key >= 0) document.querySelectorAll("[data-mode]")[key].click();
});
new ResizeObserver(request).observe(stage);
loadScene(0);
