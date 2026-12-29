"use strict";
const $ = id => document.getElementById(id);
const fmt = n => n.toLocaleString("en-US");
const text = (id, value) => { $(id).textContent = value; };
const stamp = (seconds, options) => new Date(seconds * 1000).toLocaleString("en-US", options);
const shortTime = t => stamp(t, {hour:"numeric", minute:"2-digit", second:"2-digit"});
const dayTime = t => stamp(t, {month:"short", day:"numeric", hour:"numeric", minute:"2-digit"});
const link = key => $("planner").href + "&station=" + encodeURIComponent(plan.stations[key][4]);
const phaseNames = {pilot:"Pilot", regional:"Regional", infill:"Road infill"};
const weatherNames = {
  EXTRASUNNY: ["Daylight", "sun"], FOGGY: ["Foggy", "fog"],
  RAIN: ["Rain", "rain"], OVERCAST: ["Overcast", "night"]
};
const selected = new URLSearchParams(location.search).get("weather");
const query = selected ? "?weather=" + encodeURIComponent(selected) : "";
const omissions = {
  recorder_exit: "Recorder exited", crash_prone_tunnel: "Skipped tunnel segment",
  interrupted_before_checkpoint: "Interrupted before checkpoint", stencil_validation: "Stencil check failed"
};
const colors = {planned:"#7894a0", verified:"#63e8b6", retry:"#ff9666", current:"#ffe274",
                crash:"#ff8290", deferred:"#c9a0ff"};
let plan, live, inspecting = null, shown = null, loading = false, fetching = null;
const counts = {};
let mouseBin = -1;
let mapKey = null, markers = [];
let land, roads, planned, frame;
const map = $("map");
const view = {mode:"whole", x:180, y:1780, zoom:1};
const maxZoom = 160;

function duration(seconds) {
  const minutes = Math.round(seconds / 60);
  const hours = Math.floor(minutes / 60);
  if (hours > 23) return Math.floor(hours / 24) + "d " + hours % 24 + "h";
  if (hours) return hours + "h " + minutes % 60 + "m";
  return minutes + "m";
}
function init() {
  for (const [key, name] of Object.entries(phaseNames)) {
    const block = document.createElement("div");
    block.className = "phase";
    const label = document.createElement("span"), progress = document.createElement("progress");
    label.textContent = name;
    counts[key] = Object.values(plan.stations).filter(s => s[1] === key).length;
    progress.max = counts[key];
    progress.value = 0;
    progress.setAttribute("aria-label", name);
    progress.id = key;
    const value = document.createElement("span");
    block.append(label, progress, value);
    $("phases").append(block);
  }
  for (let i = 0; i < 12; i++) {
    const bin = document.createElement("div");
    bin.className = "bin";
    bin.append(document.createElement("progress"));
    bin.addEventListener("pointerenter", () => { mouseBin = i; barInfo(); });
    bin.addEventListener("pointerleave", () => { mouseBin = -1; barInfo(); });
    $("bars").append(bin);
  }
  land = mapPath(plan.land);
  roads = mapPath(plan.roads);
  planned = Object.keys(plan.stations);
  new ResizeObserver(drawMap).observe(map);
}
function weatherStrip(s) {
  for (const run of s.runs) {
    const [key, clock, weather] = run.condition, [label, icon] = weatherNames[weather];
    let el = $("run-" + key);
    if (!el) {
      el = document.createElement("a");
      el.id = "run-" + key;
      el.href = "?weather=" + encodeURIComponent(key);
      el.className = "run " + icon;
      el.innerHTML = '<svg aria-hidden="true"><use/></svg><strong></strong><time></time><small></small><progress></progress>';
      el.querySelector("use").setAttribute("href", "#" + icon);
      el.querySelector("strong").textContent = label;
      el.querySelector("time").textContent = clock;
      el.querySelector("progress").setAttribute("aria-label", label + " expansion");
      if (key === s.condition[0]) el.setAttribute("aria-current", "page");
      $("runs").append(el);
    }
    const bar = el.querySelector("progress");
    bar.max = run.total;
    bar.value = run.done ?? 0;
    const status = run.state === "closed with omissions" ? "Closed" :
      run.state[0].toUpperCase() + run.state.slice(1);
    el.querySelector("small").textContent = (run.done ? fmt(run.done) + " · " : "") + status;
    el.title = run.run || "No expansion installed";
  }
  const [key, clock, weather] = s.condition, [label, icon] = weatherNames[weather];
  document.title = (s.state === "waiting for Rockstar sign-in (code 133)" ? "Sign in required · " : "") +
    label + " capture · GTA Street View";
  $("weather-icon").setAttribute("href", "#" + icon);
  text("weather-label", clock + " · " + (weather === "EXTRASUNNY" ? "Extra sunny" : label));
  text("scope", label + " expansion · " + fmt(s.total) + " stations");
  text("original", s.original ? "Original atlas · " + fmt(s.original.counts[key] || 0) +
    " / " + fmt(s.original.total) + " verified separately" : "");
}
function barInfo() {
  text("bar-info", mouseBin < 0 ? "5 min intervals" : $("bars").children[mouseBin].title);
}
function rollup(s) {
  const percent = 100 * s.done / s.total;
  text("done", fmt(s.done));
  text("total", "/ " + fmt(s.total));
  text("pct", percent === 100 ? "100%" : percent.toFixed(2) + "%");
  $("overall").max = s.total;
  $("overall").value = s.done;
  const closed = s.state === "closed with omissions";
  const excluded = s.regions?.excluded?.length || 0;
  if (closed) {
    text("remaining", fmt(s.total - s.done) + " omitted · All saved files verified");
  } else if (s.state === "verifying all receipts") {
    text("remaining", fmt(s.readback || 0) + " / " + fmt(s.total) + " rechecked in final pass");
  } else if (s.state === "complete") {
    text("remaining", "Final verification complete");
  } else if (excluded) {
    text("remaining", fmt(s.total - s.done - excluded) + " remaining · " + fmt(excluded) + " set aside");
  } else {
    text("remaining", fmt(s.total - s.done) + " remaining");
  }
  const stopped = closed || s.state === "complete" || s.state.includes("paus");
  const elapsed = (stopped ? s.updated : s.now) - s.start;
  text("since", s.start ? "Started " + dayTime(s.start) + " · " + duration(elapsed) + " elapsed" : "Awaiting capture");
  text("rate", !stopped && s.window >= 60 ? fmt(Math.round(s.rate)) : "—");
  text("window", stopped || !s.start ? "Idle" : s.window >= 3600 ? "Last 60 min" : "Since start");
  text("eta", s.eta == null ? "—" : duration(s.eta));
  text("forecast", s.eta != null ? "≈ " + dayTime(s.now + s.eta) : closed ? "Closed" : s.state === "complete" ? "Verified" : "No estimate");
  text("size", (s.size / 2**30).toFixed(2));
  text("space", !s.start ? "No files yet" : s.free == null ? "E: unavailable" : Math.floor(s.free / 2**30) + " GiB free on E:");
  for (const key of Object.keys(phaseNames)) {
    const count = s.phases[key] || 0;
    $(key).value = count;
    const b = document.createElement("strong");
    b.textContent = fmt(count);
    $(key).nextElementSibling.replaceChildren(b, " / " + fmt(counts[key]));
  }
  text("hour", fmt(s.bins.reduce((a,b) => a+b,0)) + " verified");
  const max = Math.max(...s.bins, 1);
  [...$("bars").children].forEach((b,i) => {
    b.title = (60-i*5) + "–" + (55-i*5) + "m ago · " + s.bins[i];
    b.firstChild.max = max;
    b.firstChild.value = s.bins[i];
    b.firstChild.setAttribute("aria-label", b.title);
  });
  barInfo();
  for (const button of document.querySelectorAll("[data-list]")) {
    const list = issueRows(button.dataset.list);
    const n = list?.length;
    button.disabled = !n;
    button.querySelector("b").textContent = n == null ? "—" : fmt(n);
  }
}
function status(label, tone, warning) {
  text("state", label);
  $("state").dataset.tone = tone;
  text("warning", warning);
  $("warning").hidden = !warning;
}
function render(s) {
  live = s;
  weatherStrip(s);
  if (s.done == null) throw new Error("Weather snapshot unavailable");
  const msgs = [];
  const paused = /paus|waiting|retrying|unresolved|error/.test(s.state);
  if (s.stale) msgs.push("Recorder last updated " + dayTime(s.updated) + ". Showing its last snapshot.");
  if (s.stopping) msgs.push("A pause is scheduled after this batch.");
  if (s.state === "waiting for fog closeout") {
    msgs.push("Overcast will start after the fog archive passes final verification. The recorder will keep 2 GiB free on the E: drive.");
  }
  if (s.state === "paused at E: space limit") {
    msgs.push("Capture stopped to keep 2 GiB free on the E: drive. Verified stations are saved. The remaining stations are still pending.");
  }
  if (s.state === "waiting for Rockstar sign-in (code 133)") {
    msgs.push("Rockstar could not verify offline play. Sign in to Rockstar Games Launcher on O16W and leave it open without starting GTA. Capture will retry automatically.");
  }
  if (s.state === "retrying Story Mode startup") {
    msgs.push("Story Mode did not reach the first station. Check the launcher on O16W. No station retry was charged.");
  }
  if (s.start && s.free == null) msgs.push("Archive drive unavailable. Previews may be missing.");
  if (s.start && !s.regions) msgs.push("Crash and recovery data unavailable.");
  else if (s.regions?.previous) msgs.push("Showing crash and recovery data from the previous dispatcher.");
  const closed = Object.keys(s.omitted).length > 0;
  document.querySelector('[data-list="deferred"] span').textContent = closed ? "Omitted stations" : "Queued for recovery";
  if (Math.abs(s.done - s.ids.length) > 1) msgs.push("Phase and map totals are catching up with the recorder.");
  if (s.state === "unresolved pairs need review") msgs.push("The recorder has exhausted retries. Inspect unresolved errors below.");
  status(s.stale ? "Stale" : s.state[0].toUpperCase() + s.state.slice(1),
         s.stale || paused || msgs.length ? "warn" : !s.start ? "idle" : "ok", msgs.join(" "));
  text("sync", "Checked " + shortTime(s.now));
  rollup(s);
  const loc = s.current && plan.stations[s.current];
  text("current-label", loc ? (s.state === "capturing" ? "Recording" : "Current") + " · #" + s.current : "Current station");
  text("current-road", loc ? loc[0] : "—");
  if (loc) $("current-road").href = link(s.current);
  else $("current-road").removeAttribute("href");
  text("batch", s.batch.total ? s.batch.done + " / " + s.batch.total : "—");
  text("batch-label", s.regions?.phase === "recovery" ? "Recovery batch" : "Batch verified");
  const radius = s.regions?.radius_m;
  $("radius-label").hidden = !radius;
  if (radius) text("radius-label", fmt(radius) + " m");
  drawMap();
  showPhoto();
}
function showPhoto() {
  if (!live || !live.recent.length) {
    text("image-message", live?.state === "not started" ? "This weather pass hasn’t started" : "Waiting for a verified station");
    return;
  }
  const item = inspecting || live.recent[0];
  const key = item[0], index = live.recent.findIndex(row => row[0] === key);
  $("older").disabled = index < 0 || index === live.recent.length - 1;
  $("newer").disabled = index === 0;
  $("latest").disabled = !inspecting;
  text("photo-label", inspecting ? "Recent panorama" : "Latest verified panorama");
  if (shown === key) {
    fetching = null;
    return;
  }
  if (fetching === key) return;
  fetching = key;
  const img = new Image();
  if (!shown) text("image-message", "Loading panorama…");
  img.onload = () => {
    if (fetching !== key) return;
    const name = plan.stations[key][0];
    fetching = null;
    shown = key;
    $("panorama").src = img.src;
    $("panorama").hidden = false;
    $("panorama").alt = weatherNames[live.condition[2]][0] + " panorama · " + name;
    $("image-message").hidden = true;
    $("preview").disabled = false;
    text("photo-road", name);
    text("photo-time", "#" + key + "  ·  Verified " + dayTime(item[1]));
    $("photo-link").href = link(key);
  };
  img.onerror = () => {
    if (fetching !== key) return;
    fetching = shown = null;
    $("panorama").hidden = $("preview").disabled = true;
    $("image-message").hidden = false;
    text("image-message", "Panorama preview unavailable");
    text("photo-road", plan.stations[key][0]);
    text("photo-time", "#" + key + "  ·  Verified " + dayTime(item[1]));
    $("photo-link").href = link(key);
  };
  img.src = "/preview/" + key + ".jpg?" + new URLSearchParams({weather:live.condition[0],run:live.run});
}
function step(by) {
  const i = inspecting ? live.recent.findIndex(r => r[0] === inspecting[0]) : 0;
  inspecting = live.recent[i < 0 ? live.recent.length - 1 : i + by] || null;
  showPhoto();
}
$("older").onclick = () => step(1);
$("newer").onclick = () => step(-1);
$("latest").onclick = () => { inspecting = null; showPhoto(); };
$("preview").onclick = () => {
  $("full").src = $("panorama").src;
  text("viewer-title", plan.stations[shown][0] + " · #" + shown);
  $("viewer").showModal();
};
for (const btn of document.querySelectorAll("[data-close]")) btn.onclick = () => btn.closest("dialog").close();
function issueRows(kind) {
  if (kind === "crashes") return live.regions && Object.keys(live.regions.crashes).sort();
  if (kind === "deferred") return Object.keys(live.omitted).length ? Object.keys(live.omitted) : live.regions?.deferred;
  return kind === "errors" ? Object.keys(live.errors) : live[kind];
}
function stationInfo(key, compact = false) {
  const info = [];
  const n = live.regions?.crashes[key];
  if (n) info.push(fmt(n) + (n === 1 ? " crash" : " crashes"));
  if (live.regions?.centers?.includes(key)) info.push(compact ? "Trigger" : "Deferral trigger");
  if (live.ids.includes(key)) info.push("Verified");
  else if (live.omitted[key]) info.push(omissions[live.omitted[key]] || "Omitted");
  else if (live.regions?.deferred.includes(key)) {
    info.push(live.regions.validation.includes(key) ? "Queued after validation" : compact ? "Deferred" : "Queued for recovery");
  } else if (live.regions) info.push("Awaiting verification");
  if (live.current === key) info.push("Current");
  return info.join(" · ");
}
for (const btn of document.querySelectorAll("[data-list]")) {
  btn.onclick = () => {
    const kind = btn.dataset.list;
    const rows = issueRows(kind);
    text("issue-title", btn.querySelector("span").textContent + " · " + fmt(rows.length));
    text("issue-note", {
      crashes: "Recorded crash locations at the last dispatch. Orange circles mark the radius around each deferral trigger. Crash sites stay on this list after a successful retry.",
      deferred: Object.keys(live.omitted).length ? "These stations have no verified archive. Recovery has ended." :
        "The dispatcher revisits these stations after the main pass. Stations leave this list as their captures verify.",
      retries: "The recorder deferred these stations for another attempt after a stencil warning.",
      reviews: "These verified captures have quality flags. The final report also checks spacing, height and duplicate images.",
      errors: "These stations recorded errors and do not yet have a verification event."
    }[kind]);
    const list = $("issue-list");
    list.replaceChildren();
    for (const key of rows) {
      if (!plan.stations[key]) continue;
      const a = document.createElement("a");
      a.target = "_blank";
      a.rel = "noreferrer";
      a.href = link(key);
      a.textContent = "#" + key + " · " + plan.stations[key][0] +
        (kind === "errors" ? " · " + live.errors[key] + " attempts" : "");
      let row = a;
      if (kind === "crashes" || kind === "deferred") {
        row = document.createElement("div");
        row.className = "issue-row";
        const label = document.createElement("span"), note = document.createElement("small");
        label.textContent = a.textContent;
        note.textContent = stationInfo(key);
        label.append(note);
        a.replaceChildren(label);
        const locate = document.createElement("button");
        locate.setAttribute("aria-label", "Show station " + key + " on map");
        locate.append($("zoom").querySelector("svg").cloneNode(true), "Map");
        locate.onclick = () => {
          $("issues").close();
          zoomMap(true, key);
          $("zoom").focus({preventScroll:true});
          $("map").scrollIntoView({block:"nearest"});
        };
        row.append(a, locate);
      }
      a.append($("photo-link").querySelector("svg").cloneNode(true));
      list.append(row);
    }
    $("issues").showModal();
  };
}
// World XY coordinates are in metres. Keep the same camera between live updates.
function mapMetrics() {
  const w = map.clientWidth, h = map.clientHeight;
  const fit = Math.min((w - 20) / 7900, (h - 49) / 11100);
  return {w, h, fit, ox:w/2, oy:(h-30)/2};
}
function requestMap() {
  if (!frame) frame = requestAnimationFrame(() => { frame = null; drawMap(); });
}
function zoomMap(zoomed, key = null) {
  if (!live) return;
  mapKey = key;
  if (!zoomed) {
    Object.assign(view, {mode:"whole", x:180, y:1780, zoom:1});
  } else {
    const station = plan.stations[key || live.current || live.ids[0]];
    if (!station) return;
    const {w, h, fit} = mapMetrics();
    const detail = Math.min(w / 420, (h - 42) / 340) / fit;
    Object.assign(view, {mode:key ? "free" : "follow", x:station[2], y:station[3],
                         zoom:Math.max(view.zoom, detail)});
  }
  drawMap();
}
$("zoom").onclick = () => zoomMap(view.mode === "whole");

// Preserve the world point under the cursor or the midpoint of a pinch.
function moveMap(factor, from, to) {
  if (!live) return;
  const {fit, ox, oy} = mapMetrics();
  const before = fit * view.zoom;
  from ??= {x:ox, y:oy};
  to ??= from;
  view.mode = "free";
  view.zoom = Math.max(1, Math.min(maxZoom, view.zoom * factor));
  const after = fit * view.zoom;
  view.x += (from.x - ox) / before - (to.x - ox) / after;
  view.y += (oy - from.y) / before - (oy - to.y) / after;
  view.x = Math.max(-3900, Math.min(4200, view.x));
  view.y = Math.max(-3800, Math.min(7500, view.y));
  if (from.x !== to.x || from.y !== to.y) mapKey = null;
  if (factor < 1 && view.zoom === 1) return zoomMap(false);
  requestMap();
}
$("zoom-in").onclick = () => moveMap(1.6);
$("zoom-out").onclick = () => moveMap(1/1.6);
map.addEventListener("wheel", e => {
  if (!live || !e.deltaY) return;
  if (e.deltaY > 0 && view.mode === "whole" && !e.ctrlKey) return;
  e.preventDefault();
  const delta = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? map.clientHeight : 1);
  moveMap(Math.exp(Math.max(-1, Math.min(1, -delta * .0035))), {x:e.offsetX, y:e.offsetY});
}, {passive:false});
map.onkeydown = e => {
  const shifts = {ArrowLeft:[60,0], ArrowRight:[-60,0], ArrowUp:[0,60], ArrowDown:[0,-60]};
  if (e.key === "+" || e.key === "=") moveMap(1.6);
  else if (e.key === "-") moveMap(1/1.6);
  else if (e.key === "Home") zoomMap(false);
  else if (Object.hasOwn(shifts, e.key)) {
    const [x,y] = shifts[e.key];
    moveMap(1, {x:0,y:0}, {x,y});
  } else return;
  e.preventDefault();
};
function closestMarker(e) {
  let nearest = null, best = e.pointerType === "touch" ? 16 : 10;
  for (const point of markers) {
    const distance = Math.hypot(point.x - e.offsetX, point.y - e.offsetY);
    if (distance <= best) {
      best = distance;
      nearest = point.key;
    }
  }
  return nearest;
}
const pointers = new Map();
let tap = null;
function gesture() {
  const [a,b] = pointers.values();
  return b ? {x:(a.x+b.x)/2, y:(a.y+b.y)/2, span:Math.max(1, Math.hypot(b.x-a.x,b.y-a.y))}
           : {x:a.x, y:a.y, span:1};
}
map.onpointerdown = e => {
  if (!live || e.button !== 0 || pointers.size >= 2) return;
  map.setPointerCapture(e.pointerId);
  const point = {x:e.offsetX, y:e.offsetY};
  pointers.set(e.pointerId, point);
  tap = pointers.size === 1 ? point : null;
  map.title = "";
};
map.onpointermove = e => {
  if (!pointers.has(e.pointerId)) {
    const key = closestMarker(e);
    map.classList.toggle("pointing", !!key);
    map.title = key ? "#" + key + " · " + plan.stations[key][0] + " · " + stationInfo(key) : "";
    return;
  }
  if (tap && Math.hypot(e.offsetX-tap.x, e.offsetY-tap.y) < 4) return;
  tap = null;
  map.classList.add("dragging");
  const before = gesture();
  pointers.set(e.pointerId, {x:e.offsetX, y:e.offsetY});
  const after = gesture();
  moveMap(after.span / before.span, before, after);
};
map.onpointerup = map.onpointercancel = map.onlostpointercapture = e => {
  if (!pointers.delete(e.pointerId)) return;
  if (!pointers.size) map.classList.remove("dragging");
  if (tap && e.type === "pointerup") {
    const key = closestMarker(e);
    if (key) zoomMap(true, key);
    else if (mapKey) { mapKey = null; requestMap(); }
  }
  tap = null;
};

// Build the static paths once. The canvas transform handles every subsequent pan.
function mapPath(routes) {
  const path = new Path2D();
  for (const line of routes) {
    if (!line.length) continue;
    path.moveTo(line[0][0], line[0][1]);
    for (let i=1;i<line.length;i++) path.lineTo(line[i][0],line[i][1]);
  }
  return path;
}

function drawMap() {
  if (!live || !plan) return;
  const {w, h, fit, ox, oy} = mapMetrics();
  if (!w || !h) return;
  const ctx = map.getContext("2d"), ratio = Math.min(window.devicePixelRatio || 1, 2);
  if (map.width !== Math.round(w * ratio)) map.width = Math.round(w * ratio);
  if (map.height !== Math.round(h * ratio)) map.height = Math.round(h * ratio);
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const station = plan.stations[mapKey || live.current || live.ids[0]];
  if (view.mode === "follow" && station) {
    view.x = station[2];
    view.y = station[3];
  }
  const whole = view.mode === "whole";
  $("zoom").disabled = whole && !station;
  $("zoom").setAttribute("aria-pressed", String(!whole));
  $("zoom").querySelector("span").textContent = whole ? "Follow station" : "Whole map";
  $("zoom-in").disabled = view.zoom >= maxZoom;
  $("zoom-out").disabled = view.zoom <= 1;
  $("map-detail").hidden = !mapKey;
  if (mapKey) {
    $("map-link").href = link(mapKey);
    $("map-link").querySelector("span").textContent = "#" + mapKey + " · " + station[0];
    text("map-info", stationInfo(mapKey, true));
  }
  const scale = fit * view.zoom, zoomed = scale > .32;
  const X = x => ox + (x-view.x)*scale;
  const Y = y => oy - (y-view.y)*scale;
  ctx.save();
  ctx.translate(X(0), Y(0));
  ctx.scale(scale, -scale);
  ctx.fillStyle = "#20464a";
  ctx.fill(land, "evenodd");
  ctx.strokeStyle = "#416269";
  ctx.lineWidth = .9 / scale;
  ctx.stroke(land);
  ctx.strokeStyle = zoomed ? "#638084" : "#526f76";
  ctx.lineWidth = Math.max(.75, Math.min(3, 4 * scale)) / scale;
  ctx.stroke(roads);
  ctx.restore();
  function points(keys,color,r) {
    ctx.fillStyle = color;
    ctx.beginPath();
    for (const key of keys) {
      const s = plan.stations[key];
      if (!s) continue;
      const x = X(s[2]), y = Y(s[3]);
      if (x < -r || y < -r || x > w+r || y > h+r) continue;
      ctx.moveTo(x+r,y);
      ctx.arc(x,y,r,0,2*Math.PI);
    }
    ctx.fill();
  }
  const dot = Math.min(3.8, .55 + 5 * scale);
  points(planned,colors.planned,dot);
  points(live.ids,colors.verified,dot + 1);
  points(live.retries,colors.retry,dot + 1.2);
  const radius = live.regions?.radius_m * scale;
  function drawZones() {
    if (!radius) return;
    const rings = new Path2D();
    for (const key of live.regions.centers) {
      const s = plan.stations[key], x = X(s[2]), y = Y(s[3]);
      rings.moveTo(x+radius, y);
      rings.arc(x, y, radius, 0, 2*Math.PI);
    }
    ctx.save();
    // One fill keeps overlapping circles from obscuring the stations below.
    ctx.fillStyle = "#ffb57522";
    ctx.fill(rings);
    ctx.strokeStyle = "#ffb575cf";
    ctx.lineWidth = radius < 7 ? 1.3 : 1.5;
    ctx.stroke(rings);
    if (mapKey && live.regions.centers.includes(mapKey)) {
      ctx.beginPath();
      ctx.arc(X(station[2]), Y(station[3]), radius, 0, Math.PI*2);
      ctx.strokeStyle = "#ffdb94";
      ctx.lineWidth = 2.5;
      ctx.stroke();
    }
    ctx.restore();
  }
  if (radius > 7) drawZones();
  if (live.current) {
    points([live.current],"#ffda5060",13);
    points([live.current],"#122825",7.2);
    points([live.current],colors.current,5);
  }
  markers = [];
  const queued = new Set(issueRows("deferred"));
  const crashes = live.regions?.crashes || {};
  for (const key of new Set([...queued, ...Object.keys(crashes)])) {
    const s = plan.stations[key], x = X(s[2]), y = Y(s[3]);
    if (x < -9 || x > w+9 || y < -9 || y > h+9) continue;
    markers.push({key, x, y});
  }
  ctx.save();
  ctx.lineJoin = ctx.lineCap = "round";
  // All diamonds go down first, so a nearby queued station cannot hide a crash.
  for (const {key, x, y} of markers) {
    if (!queued.has(key)) continue;
    const r = crashes[key] ? (zoomed ? 8 : 7) : (zoomed ? 6 : 4.5);
    ctx.beginPath();
    ctx.moveTo(x,y-r);
    ctx.lineTo(x+r,y);
    ctx.lineTo(x,y+r);
    ctx.lineTo(x-r,y);
    ctx.closePath();
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = "#171737";
    ctx.stroke();
    ctx.fillStyle = colors.deferred;
    ctx.fill();
  }
  for (const {key, x, y} of markers) {
    if (!crashes[key]) continue;
    const r = zoomed ? 4.3 : 3;
    ctx.beginPath();
    ctx.moveTo(x-r,y-r);
    ctx.lineTo(x+r,y+r);
    ctx.moveTo(x+r,y-r);
    ctx.lineTo(x-r,y+r);
    ctx.strokeStyle = "#231721";
    ctx.lineWidth = zoomed ? 4.5 : 3.8;
    ctx.stroke();
    ctx.strokeStyle = colors.crash;
    ctx.lineWidth = zoomed ? 2.6 : 2;
    ctx.stroke();
  }
  if (mapKey) {
    ctx.beginPath();
    ctx.arc(X(station[2]), Y(station[3]), 10, 0, 2*Math.PI);
    ctx.strokeStyle = "#fff";
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }
  ctx.restore();
  if (radius <= 7) drawZones();
  const units = [5000,2000,1000,500,200,100,50,20,10,5,2,1].find(m => m*scale <= 74);
  ctx.fillStyle = "#0a222cdb";
  ctx.beginPath();
  ctx.roundRect(8, h-72, 12 + Math.max(28, units*scale), 30, 5);
  ctx.fill();
  ctx.lineWidth = 1;
  ctx.strokeStyle = ctx.fillStyle = "#d8eeee";
  ctx.font = "11px Segoe UI, sans-serif";
  ctx.fillText(units >= 1000 ? units/1000 + " km" : units + " m",14,h-57);
  ctx.beginPath();
  ctx.moveTo(14,h-51);
  ctx.lineTo(14,h-47);
  ctx.lineTo(14+units*scale,h-47);
  ctx.lineTo(14+units*scale,h-51);
  ctx.stroke();
}
async function get(path) {
  const response = await fetch(path,{cache:"no-store",signal:AbortSignal.timeout(12000)});
  if (!response.ok) throw new Error("No response");
  return response.json();
}
async function refresh() {
  if (loading) return;
  loading = true;
  $("reload").disabled = true;
  try {
    if (!plan) {
      plan = await get("/api/plan" + query);
      init();
    }
    const snapshot = await get("/api/live" + query);
    if (live && snapshot.run !== live.run) return location.reload();
    render(snapshot);
  } catch {
    status("Offline","error", "Unable to refresh. " + (live ? "Last good snapshot " + dayTime(live.now) + ". " : "") + "Retrying automatically.");
    text("eta","—");
    text("forecast","No estimate");
  } finally {
    loading = false;
    $("reload").disabled = false;
  }
}
$("reload").onclick = refresh;
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
setInterval(() => { if (!document.hidden) refresh(); },10000);
refresh();
