"use strict";
const $ = id => document.getElementById(id);
const fmt = n => n.toLocaleString("en-US");
const text = (id, value) => { $(id).textContent = value; };
const stamp = (seconds, options) => new Date(seconds * 1000).toLocaleString("en-US", options);
const shortTime = t => stamp(t, {hour:"numeric", minute:"2-digit", second:"2-digit"});
const dayTime = t => stamp(t, {month:"short", day:"numeric", hour:"numeric", minute:"2-digit"});
const link = key => $("planner").href + "&station=" + encodeURIComponent(plan.stations[key][4]);
const phaseNames = {pilot:"Pilot", regional:"Regional", infill:"Road infill"};
const colors = {planned:"#7894a0", verified:"#63e8b6", retry:"#ff9666", current:"#ffe274",
                crash:"#ff8290", deferred:"#c9a0ff"};
let plan, live, inspecting = null, shown = null, loading = false, focus = false, fetching = null;
const counts = {};
let mouseBin = -1;
let mapKey = null, markers = [];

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
  new ResizeObserver(drawMap).observe($("map"));
}
function barInfo() {
  text("bar-info", mouseBin < 0 ? "5 min intervals" : $("bars").children[mouseBin].title);
}
function rollup(s) {
  const percent = 100 * s.done / s.total;
  text("done", fmt(s.done));
  text("total", "/ " + fmt(s.total));
  text("pct", percent === 100 ? "100%" : (Math.floor(percent * 100) / 100).toFixed(2) + "%");
  $("overall").max = s.total;
  $("overall").value = s.done;
  if (s.state === "verifying all receipts") {
    text("remaining", fmt(s.readback || 0) + " / " + fmt(s.total) + " rechecked in final pass");
  } else if (s.state === "complete") {
    text("remaining", "Final verification complete");
  } else {
    text("remaining", fmt(s.total - s.done) + " remaining");
  }
  const elapsed = s.state === "complete" ? s.updated - s.start : s.now - s.start;
  text("since", "Started " + dayTime(s.start) + " · " + duration(elapsed) + " elapsed");
  text("rate", s.window >= 60 ? fmt(Math.round(s.rate)) : "—");
  text("window", s.window >= 3600 ? "Last 60 min" : "Since start");
  text("eta", s.eta == null ? "—" : duration(s.eta));
  text("forecast", s.eta != null ? "≈ " + dayTime(s.now + s.eta) : s.state === "complete" ? "Verified" : "No estimate");
  text("size", (s.size / 2**30).toFixed(2));
  text("space", s.free == null ? "E: unavailable" : Math.floor(s.free / 2**30) + " GiB free on E:");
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
  const msgs = [];
  const paused = /paus|waiting|retrying|unresolved|error/.test(s.state);
  if (s.stale) msgs.push("Recorder last updated " + dayTime(s.updated) + ". Showing its last snapshot.");
  if (s.stopping) msgs.push("A pause is scheduled after this batch.");
  if (s.free == null) msgs.push("Archive drive unavailable. Previews may be missing.");
  if (!s.regions) msgs.push("Crash and recovery data unavailable.");
  else if (s.regions.previous) msgs.push("Showing crash and recovery data from the previous dispatcher.");
  if (Math.abs(s.done - s.ids.length) > 1) msgs.push("Phase and map totals are catching up with the recorder.");
  if (s.state === "unresolved pairs need review") msgs.push("The recorder has exhausted retries. Inspect unresolved errors below.");
  status(s.stale ? "Stale" : s.state[0].toUpperCase() + s.state.slice(1),
         s.stale || paused || msgs.length ? "warn" : "ok", msgs.join(" "));
  text("sync", "Checked " + shortTime(s.now));
  rollup(s);
  const loc = s.current && plan.stations[s.current];
  text("current-label", loc ? (s.state === "capturing" ? "Recording" : "Current") + " · #" + s.current : "Current station");
  text("current-road", loc ? loc[0] : "—");
  if (loc) $("current-road").href = link(s.current);
  else $("current-road").removeAttribute("href");
  text("batch", s.batch.total ? s.batch.done + " / " + s.batch.total : "—");
  text("batch-label", s.regions?.phase === "recovery" ? "Recovery batch" : "Batch verified");
  $("zoom").disabled = !focus && !s.current && !s.ids.length;
  drawMap();
  showPhoto();
}
function showPhoto() {
  if (!live || !live.recent.length) return;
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
    $("panorama").alt = "Daylight panorama · " + name;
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
  img.src = "/preview/" + key + ".jpg";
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
  if (kind === "deferred") return live.regions?.deferred;
  return kind === "errors" ? Object.keys(live.errors) : live[kind];
}
function stationInfo(key) {
  const info = [];
  const n = live.regions?.crashes[key];
  if (n) info.push(fmt(n) + (n === 1 ? " crash" : " crashes"));
  if (live.ids.includes(key)) info.push("Verified");
  else if (live.regions?.deferred.includes(key)) {
    info.push(live.regions.validation.includes(key) ? "Queued after validation" : "Queued for recovery");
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
      crashes: "Recorded crash locations at the last dispatch. A station stays on this list after a successful retry.",
      deferred: "The dispatcher revisits these stations after the main pass. Stations leave this list as their captures verify.",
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
function zoomMap(zoomed, key = null) {
  focus = zoomed;
  mapKey = key;
  $("zoom").setAttribute("aria-pressed", String(focus));
  $("zoom").querySelector("span").textContent = focus ? "Whole map" : "Follow station";
  drawMap();
}
$("zoom").onclick = () => zoomMap(!focus);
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
$("map").onpointermove = e => {
  const key = closestMarker(e);
  $("map").classList.toggle("pointing", !!key);
  $("map").title = key ? "#" + key + " · " + plan.stations[key][0] + " · " + stationInfo(key) : "";
};
$("map").onclick = e => {
  const key = closestMarker(e);
  if (key) zoomMap(true, key);
};

function drawMap() {
  if (!live || !plan) return;
  const canvas = $("map"), ctx = canvas.getContext("2d");
  const w = canvas.clientWidth, h = canvas.clientHeight, ratio = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.round(w * ratio);
  canvas.height = Math.round(h * ratio);
  ctx.scale(ratio, ratio);
  const station = plan.stations[mapKey || live.current || live.ids[0]];
  $("map-detail").hidden = !mapKey;
  if (mapKey) {
    $("map-link").href = link(mapKey);
    $("map-link").querySelector("span").textContent = "#" + mapKey + " · " + station[0];
    text("map-info", stationInfo(mapKey));
  }
  const zoomed = focus && station;
  const scale = zoomed ? Math.min(w / 440, (h - 42) / 280) : Math.min((w - 20) / 7900, (h - 49) / 11100);
  const center = zoomed ? [station[2],station[3]] : [180,1780];
  const X = x => w / 2 + (x-center[0]) * scale;
  const Y = y => (h-30) / 2 - (y-center[1]) * scale;
  function paths(routes) {
    ctx.beginPath();
    for (const line of routes) {
      if (!line.length) continue;
      ctx.moveTo(X(line[0][0]),Y(line[0][1]));
      for (let i=1;i<line.length;i++) ctx.lineTo(X(line[i][0]), Y(line[i][1]));
    }
  }
  paths(plan.land);
  ctx.fillStyle = "#20464a";
  ctx.fill("evenodd");
  ctx.strokeStyle = "#416269";
  ctx.lineWidth = .9;
  ctx.stroke();
  paths(plan.roads);
  ctx.strokeStyle = zoomed ? "#638084" : "#526f76";
  ctx.lineWidth = zoomed ? 2.6 : .75;
  ctx.stroke();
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
  points(Object.keys(plan.stations),colors.planned,zoomed ? 3.8 : .62);
  points(live.ids,colors.verified,zoomed ? 4.8 : 1.7);
  points(live.retries,colors.retry,zoomed ? 4.8 : 1.9);
  if (live.current) {
    points([live.current],"#ffda5060",13);
    points([live.current],"#122825",7.2);
    points([live.current],colors.current,5);
  }
  markers = [];
  const queued = new Set(live.regions?.deferred);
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
  const units = zoomed ? 50 : 2000;
  ctx.lineWidth = 1;
  ctx.strokeStyle = ctx.fillStyle = "#bad6da";
  ctx.font = "11px Segoe UI, sans-serif";
  ctx.fillText(zoomed ? "50 m" : "2 km",14,h-57);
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
      plan = await get("/api/plan");
      init();
    }
    render(await get("/api/live"));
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
