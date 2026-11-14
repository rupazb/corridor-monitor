// Corridor Monitor v2: any highway project. Projects and satellite tables are kept in this browser (IndexedDB).
import { eeSetup, eeSignIn, eeState, eeAccount, eeProject, fetchMonths } from "./ee.js";
/* global L */

const CFG = Object.assign({ eeClientId: "", eeProject: "" }, window.CM_CONFIG || {});
const PH = ["NO CHANGE", "CLEARED", "EARTHWORK", "SURFACED"];
const PCOL = { "NO CHANGE": "#E6E4DD", CLEARED: "#E9C46A", EARTHWORK: "#C27C3E", SURFACED: "#192046" };
const PNAME = { "NO CHANGE": "No change", CLEARED: "Cleared", EARTHWORK: "Earthwork", SURFACED: "Surfaced" };
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmtMonth = (m) => { if (!m) return "-"; const [y, mm] = m.split("-"); return ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][+mm - 1] + " " + y; };
const note = (el, kind, html) => { el.innerHTML = `<div class="note ${kind}">${html}</div>`; };
const today = () => new Date().toISOString().slice(0, 10);

// ---------------------------------------------------------------- storage (IndexedDB)
const DB = new Promise((ok, no) => {
  const r = indexedDB.open("corridor-monitor", 1);
  r.onupgradeneeded = () => { r.result.createObjectStore("projects", { keyPath: "id" }); r.result.createObjectStore("tables", { keyPath: "key" }); };
  r.onsuccess = () => ok(r.result); r.onerror = () => no(r.error);
});
async function idb(store, mode, fn) {
  const db = await DB;
  return new Promise((ok, no) => { const t = db.transaction(store, mode); const q = fn(t.objectStore(store)); t.oncomplete = () => ok(q && q.result); t.onerror = () => no(t.error); });
}
const idbGet = (s, k) => idb(s, "readonly", (o) => o.get(k));
const idbAll = (s) => idb(s, "readonly", (o) => o.getAll());
const idbPut = (s, v) => idb(s, "readwrite", (o) => o.put(v));
const idbDel = (s, k) => idb(s, "readwrite", (o) => o.delete(k));
async function gzip(text) { return new Uint8Array(await new Response(new Blob([text]).stream().pipeThrough(new CompressionStream("gzip"))).arrayBuffer()); }
async function sha1(buf) { const h = await crypto.subtle.digest("SHA-1", buf); return [...new Uint8Array(h)].map((b) => b.toString(16).padStart(2, "0")).join(""); }

// ---------------------------------------------------------------- analysis engine (web worker)
const worker = new Worker("worker.js", { type: "module" });
const pending = {}; let seq = 0, engStage = "starting";
function call(cmd, payload, onLog) {
  const id = ++seq; worker.postMessage({ id, cmd, ...payload });
  return new Promise((ok, no) => { pending[id] = { ok, no, onLog }; });
}
worker.onmessage = (e) => {
  const m = e.data;
  if (m.type === "status") { engStage = m.stage; showEngine(m); return; }
  const p = pending[m.id]; if (!p) return;
  if (m.type === "log") { p.onLog && p.onLog(m); return; }
  delete pending[m.id]; m.ok ? p.ok(m.value) : p.no(new Error(m.error));
};
worker.onerror = (e) => showEngine({ stage: "error", msg: e.message || "worker error" });
function showEngine(m) {
  const pill = { starting: "p-info", loading: "p-info", ready1: "p-warn", ready2: "p-ok", error: "p-bad" }[m.stage] || "p-info";
  const word = { starting: "loading", loading: "loading", ready1: "loading", ready2: "ready", error: "error" }[m.stage] || m.stage;
  $("engState").innerHTML = `<span class="pill ${pill}" title="${esc(m.msg)}">${word}</span>`;
  if (m.stage === "error") { console.error("Corridor Monitor engine:", m.msg); $("engState").title = m.msg; }
}

// ---------------------------------------------------------------- Earth Engine (Google sign-in)
// The app asks for sign-in when the page opens, when an analysis needs satellite data, and when the session expires.
let eeProj = "";
try { eeProj = localStorage.getItem("cm_ee_project") || ""; } catch (e) { /* storage blocked */ }
eeProj = eeProj || CFG.eeProject;
const LATER = "cm_ee_later";
const later = () => { try { return sessionStorage.getItem(LATER) === "1"; } catch (e) { return false; } };
const ASK = {
  open: ["Sign in to Earth Engine", "Satellite data is fetched with your Google account."],
  needed: ["Sign in to fetch satellite data", ""],
  expired: ["Sign in again", "Your Google session has expired."],
  switch: ["Switch account", ""],
};
let askDone = null, askP = null, eeFirst = true;
function showEE(s, msg) {
  const map = { off: ["p-plain", "off"], checking: ["p-info", "connecting"], signin: ["p-warn", "signed out"], ready: ["p-ok", "connected"], error: ["p-bad", "error"] };
  const [cls, word] = map[s] || ["p-info", s];
  $("eeState").innerHTML = `<span class="pill ${cls}" title="${esc(msg)}">${word}</span>`;
  $("eeWho").innerHTML = s === "ready" ? [eeAccount(), eeProject()].filter(Boolean).map(esc).join("<br>") : "";
  $("eeBtn").textContent = s === "ready" ? "Switch account" : "Sign in with Google";
  if (s !== "checking") eeFirst = eeFirst && !$("eeDlg").open && s !== "ready";
  if ($("eeDlg").open) {
    if (s === "ready") { closeAsk(true); return; }
    $("eeDlgGo").disabled = s === "checking";
    if (msg) note($("eeDlgNote"), { error: "bad", checking: "info" }[s] || "warn", esc(msg)); else $("eeDlgNote").innerHTML = "";
  }
  if (eeFirst && s !== "checking") {                    // first answer after the page opens
    eeFirst = false;
    if ((s === "signin" || s === "error") && !later()) askSignIn("open", "", s === "error" ? msg : "");
  }
}
// Opens the sign-in dialog; resolves true once Earth Engine is connected, false if the user chooses "Not now".
function askSignIn(kind, sub, msg) {
  if (!CFG.eeClientId) return Promise.resolve(false);
  const [title, line] = ASK[kind] || ASK.open;
  $("eeDlg").dataset.kind = kind;
  $("eeDlgTitle").textContent = title;
  $("eeDlgSub").textContent = sub || line;
  $("eeDlgProj").value = eeProj;
  $("eeDlgGo").disabled = eeState() === "checking";
  if (msg) note($("eeDlgNote"), "bad", esc(msg)); else $("eeDlgNote").innerHTML = "";
  if (!$("eeDlg").open) $("eeDlg").showModal();
  (eeProj ? $("eeDlgGo") : $("eeDlgProj")).focus();
  if (!askP) askP = new Promise((ok) => { askDone = ok; });
  return askP;
}
function closeAsk(ok) {
  if ($("eeDlg").open) $("eeDlg").close();
  const done = askDone; askP = askDone = null;
  if (done) done(ok);
}
$("eeDlgGo").onclick = () => {
  const p = $("eeDlgProj").value.trim();
  if (!p) { note($("eeDlgNote"), "warn", "Enter the Cloud project ID registered for Earth Engine."); $("eeDlgProj").focus(); return; }
  eeProj = p;
  try { localStorage.setItem("cm_ee_project", p); sessionStorage.removeItem(LATER); } catch (e) { /* ignore */ }
  eeSignIn(p, { switchAccount: $("eeDlg").dataset.kind === "switch" });
};
$("eeDlgProj").onkeydown = (e) => { if (e.key === "Enter") $("eeDlgGo").click(); };
$("eeDlgSkip").onclick = () => {
  try { sessionStorage.setItem(LATER, "1"); } catch (e) { /* ignore */ }
  closeAsk(false);
};
$("eeDlg").addEventListener("cancel", (e) => { e.preventDefault(); $("eeDlgSkip").click(); });
$("eeBtn").onclick = () => askSignIn(eeState() === "ready" ? "switch" : "open");
if (!CFG.eeClientId) $("eeCard").classList.add("hidden");
eeSetup({ clientId: CFG.eeClientId, project: eeProj, onState: showEE, onExpired: () => { if (busy) askSignIn("expired"); } });

// ---------------------------------------------------------------- site cache (tables published with the site)
let siteTables = {};
fetch("data/tables.json", { cache: "no-cache" }).then((r) => (r.ok ? r.json() : {})).then((j) => { siteTables = j || {}; }).catch(() => {});

// ---------------------------------------------------------------- state
let cur = null;            // open project record (from IndexedDB) or null for a new one
let aln = null;            // {name, bytes}
let rep = null;            // {name, bytes} reported progress
let exportsLoaded = null;  // [{name, bytes}]
let prepId = null, prep = null, result = null, season = null;

function readOpts() {
  return {
    from_km: parseFloat($("fromKm").value) || 0, to_km: $("toKm").value === "" ? null : parseFloat($("toKm").value),
    ch0: $("ch0").value === "" ? null : parseFloat($("ch0").value), reverse: $("rev").value === "1",
    offset_m: parseFloat($("offset").value) || 1500,
  };
}
function writeOpts(o) {
  $("fromKm").value = o.from_km ?? 0; $("toKm").value = o.to_km ?? ""; $("ch0").value = o.ch0 ?? "";
  $("rev").value = o.reverse ? "1" : "0"; $("offset").value = o.offset_m ?? 1500;
}

// ---------------------------------------------------------------- project list
async function refreshList() {
  const ps = (await idbAll("projects")).sort((a, b) => (b.updated || "").localeCompare(a.updated || ""));
  $("projList").innerHTML = ps.map((p) => `<a href="#" data-id="${esc(p.id)}" class="${cur && cur.id === p.id ? "on" : ""}"><b>${esc(p.name)}</b><span>${p.km ?? ""} km · ${esc(p.updated || "")}</span></a>`).join("");
  $("projList").querySelectorAll("a").forEach((a) => (a.onclick = (e) => { e.preventDefault(); if (!busy) openProject(a.dataset.id); }));
}

function resetView() {
  result = null; $("results").classList.add("hidden"); $("runCard").classList.add("hidden");
  $("seasonSeg").classList.add("hidden"); $("phaseLegend").classList.add("hidden");
  $("prepNotes").innerHTML = ""; $("prepChips").innerHTML = "";
}
function newProject() {
  cur = null; aln = null; rep = null; exportsLoaded = null; prepId = null; prep = null;
  $("title").textContent = "New project"; $("subTitle").textContent = ""; $("projActions").classList.add("hidden");
  $("pName").value = ""; writeOpts({}); $("baseEnd").value = 2021; $("pkgs").value = ""; $("repFile").value = "";
  $("dropTitle").textContent = "Alignment"; $("dropSub").textContent = "GeoJSON · KML / KMZ · zipped shapefile";
  $("setupCard").classList.remove("hidden"); $("mapCard").classList.add("hidden");
  ["runBtn", "scriptBtn"].forEach((i) => ($(i).disabled = true)); $("expLbl").classList.add("disabled");
  resetView(); refreshList();
}
async function openProject(id) {
  const p = await idbGet("projects", id); if (!p) return;
  cur = p; aln = p.alignment; rep = p.reported || null; exportsLoaded = null; prepId = null; prep = null;
  $("title").textContent = p.name; $("projActions").classList.remove("hidden");
  const pp = p.result.prep, k0 = pp.ch0 ?? pp.from_km, k1 = +(k0 + pp.to_km - pp.from_km).toFixed(1);
  $("subTitle").textContent = `km ${k0}-${k1} · ${fmtMonth(p.result.headline.first_month)} to ${fmtMonth(p.result.headline.last_month)} · ${p.updated}`;
  $("setupCard").classList.add("hidden"); resetView();
  $("delBtn").textContent = "Delete";
  showResult(p.result, p.files); refreshList();
}
function editProject() {
  if (!cur) return;
  $("pName").value = cur.name; writeOpts(cur.options); $("baseEnd").value = cur.base_end_year || 2021; $("pkgs").value = cur.packages || "";
  $("setupCard").classList.remove("hidden"); document.querySelector("#setupCard details").open = true;
  $("setupCard").scrollIntoView({ behavior: "smooth" });
  prepareAlignment(false);
}
$("newBtn").onclick = newProject;
$("editBtn").onclick = editProject;
let busy = false;
function setBusy(b) {
  busy = b; ["updBtn", "editBtn", "delBtn", "newBtn"].forEach((i) => ($(i).disabled = b));
  ["runBtn", "scriptBtn"].forEach((i) => ($(i).disabled = b || !prep)); $("expLbl").classList.toggle("disabled", b || !prep);
}
$("updBtn").onclick = async () => {
  if (!cur || busy) return;
  setBusy(true); $("runCard").classList.remove("hidden"); $("runTitle").textContent = "Working"; $("runLog").textContent = "";
  await prepareAlignment(false, true);
  if (prep) analyse(true); else setBusy(false);
};
$("delBtn").onclick = async () => {
  if (!cur) return;
  if ($("delBtn").textContent !== "Confirm delete") { $("delBtn").textContent = "Confirm delete"; return; }
  await idbDel("projects", cur.id); newProject();
};

// ---------------------------------------------------------------- alignment upload and preparation
const dz = $("dropZone");
dz.onclick = () => $("alnFile").click();
dz.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") $("alnFile").click(); };
["dragover", "dragenter"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("hover"); }));
["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("hover"); }));
dz.addEventListener("drop", (e) => { if (e.dataTransfer.files.length) takeFile(e.dataTransfer.files[0]); });
$("alnFile").onchange = () => { if ($("alnFile").files[0]) takeFile($("alnFile").files[0]); };
["fromKm", "toKm", "ch0", "rev", "offset"].forEach((id) => $(id).addEventListener("change", () => { if (aln) prepareAlignment(false); }));
$("repFile").onchange = async () => { const f = $("repFile").files[0]; rep = f ? { name: f.name, bytes: await f.arrayBuffer() } : null; };

async function takeFile(f) {
  aln = { name: f.name, bytes: await f.arrayBuffer() };
  if (!$("pName").value) $("pName").value = f.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ");
  prepareAlignment(true);
}

async function prepareAlignment(fresh, quiet) {
  if (!aln) return;
  const opts = cur && quiet ? cur.options : readOpts();
  if (fresh) {
    const s = await sha1(aln.bytes);
    const known = Object.values(siteTables).find((t) => t.alignment_sha1 === s);
    if (known && known.options) { writeOpts(known.options); Object.assign(opts, known.options); }
  }
  $("dropTitle").textContent = aln.name; $("dropSub").textContent = "…";
  $("prepNotes").innerHTML = "";
  try {
    const r = await call("prepare", { filename: aln.name, bytes: aln.bytes.slice(0), opts });
    prepId = r.prep_id; prep = r.prep;
    $("dropSub").textContent = `${prep.total_km} km line · km ${prep.from_km}-${prep.to_km}`;
    $("prepChips").innerHTML = [`${(prep.to_km - prep.from_km).toFixed(1)} km`, `${prep.n_bins} segments of 100 m`, `control lines ±${prep.offset_m} m`]
      .map((t) => `<span class="pill p-plain">${t}</span>`).join("");
    if (prep.notes.length) note($("prepNotes"), "info", prep.notes.map(esc).join("<br>"));
    ["runBtn", "scriptBtn"].forEach((i) => ($(i).disabled = false)); $("expLbl").classList.remove("disabled");
    if (!quiet) { result = null; $("results").classList.add("hidden"); drawPreview(); }
  } catch (e) {
    $("dropSub").textContent = ""; note($("prepNotes"), "bad", esc(e.message)); prep = null;
  }
}

$("scriptBtn").onclick = async () => {
  if (!prepId) return;
  const js = await call("script", { prepId, name: $("pName").value });
  const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([js], { type: "text/javascript" }));
  a.download = `corridor_monitor_${prep.key}.js`; document.body.appendChild(a); a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 2000);
};
$("expFile").onchange = async () => {
  const fs = [...$("expFile").files]; if (!fs.length) return;
  exportsLoaded = []; for (const f of fs) exportsLoaded.push({ name: f.name, bytes: await f.arrayBuffer() });
  $("expFile").value = ""; analyse(!!cur && $("setupCard").classList.contains("hidden"));
};
$("runBtn").onclick = () => analyse(false);

// ---------------------------------------------------------------- analyse: gather the satellite table, run ALGEL-C, save
async function analyse(update) {
  if (!prepId || !prep) { setBusy(false); return; }
  setBusy(true);
  const form = update ? { name: cur.name, options: cur.options, packages: cur.packages || "", base_end_year: cur.base_end_year || 2021 }
    : { name: ($("pName").value || aln.name).trim(), options: readOpts(), packages: $("pkgs").value, base_end_year: parseInt($("baseEnd").value) || 2021 };
  const name = form.name;
  $("runCard").classList.remove("hidden"); $("runTitle").textContent = "Working"; $("runLog").textContent = ""; $("runBar").style.width = "2%";
  const lines = [], t0 = Date.now();
  const say = (m) => { lines.push(new Date().toTimeString().slice(0, 8) + "  " + m); $("runLog").textContent = lines.join("\n"); $("runLog").scrollTop = 1e9; };
  const bar = (f) => { $("runBar").style.width = Math.max(2, f * 100) + "%"; };
  const tick = setInterval(() => { $("runPct").textContent = Math.round((Date.now() - t0) / 1000) + " s"; }, 1000);
  try {
    const tables = [], have = new Set(), src = [];
    const site = siteTables[prep.key];
    if (site) {
      const r = await fetch(site.file); if (r.ok) { tables.push({ name: "site.csv.gz", bytes: await r.arrayBuffer() }); site.months.forEach((m) => have.add(m)); src.push(site.source || "site cache"); }
    }
    let local = await idbGet("tables", prep.key);
    if (local) { local.parts.forEach((p) => { tables.push({ name: p.name, bytes: p.gz.buffer.slice(0) }); p.months.forEach((m) => have.add(m)); }); src.push("saved table"); }
    const addPart = async (gz, months, source) => {
      local = local || { key: prep.key, parts: [] };
      local.parts.push({ name: `part${local.parts.length}.csv.gz`, gz, months, source, date: today() });
      await idbPut("tables", local);
    };
    if (exportsLoaded) {
      const months = await call("months", { tables: exportsLoaded.map((t) => ({ name: t.name, bytes: t.bytes.slice(0) })) });
      for (const t of exportsLoaded) {
        const gz = t.name.endsWith(".gz") ? new Uint8Array(t.bytes) : await gzip(new TextDecoder().decode(t.bytes));
        tables.push({ name: "export.csv.gz", bytes: gz.buffer.slice(0) });
        await addPart(gz, months, "Earth Engine export");
      }
      months.forEach((m) => have.add(m)); src.push("Earth Engine export"); exportsLoaded = null;
    }
    const missing = prep.months.filter((m) => !have.has(m));
    if (missing.length && CFG.eeClientId && eeState() !== "ready" && (!have.size || !later())) {
      $("runTitle").textContent = "Waiting for sign-in"; say("waiting for Google sign-in");
      const n = missing.length;
      if (await askSignIn("needed", `${n} month${n > 1 ? "s" : ""} of Sentinel-2 data to fetch for this project.`)) say("signed in");
      $("runTitle").textContent = "Working";
    }
    if (missing.length && eeState() === "ready") {
      say(`Sentinel-2: ${missing.length} months to fetch`);
      const csv = await fetchMonths(prep, missing, { progress: (f) => bar(0.05 + 0.6 * f), log: say });
      const gz = await gzip(csv);
      tables.push({ name: "ee.csv.gz", bytes: gz.buffer.slice(0) });
      await addPart(gz, missing, "Earth Engine");
      missing.forEach((m) => have.add(m)); src.push("Earth Engine");
    } else if (missing.length && !have.size) {
      $("runTitle").textContent = "No satellite data";
      const s1 = await sha1(aln.bytes);
      const known = Object.values(siteTables).find((t) => t.alignment_sha1 === s1);
      if (known) {
        const o = known.options;
        say(`Stored data for this file needs: From km ${o.from_km ?? 0}, To km ${o.to_km ?? "end"}, chainage at start ${o.ch0 ?? o.from_km ?? 0}.`);
      }
      say(CFG.eeClientId ? "Sign in to Earth Engine, or use Earth Engine script + Load export." : "Use Earth Engine script + Load export.");
      return;
    } else if (missing.length) {
      say(`${missing.length} newer months not fetched (Earth Engine not connected)`);
    }
    say(`table: ${have.size} months`);
    if (engStage !== "ready2") say("waiting for the engine");
    const out = await call("run", {
      prepId,
      opts: { name, packages: form.packages, base_end_year: form.base_end_year, data_source: [...new Set(src)].join(" + ") },
      tables, reported: rep ? { name: rep.name, bytes: rep.bytes.slice(0) } : null,
    }, (m) => { if (m.msg) say(m.msg); if (m.progress != null) bar(0.65 + 0.35 * m.progress); });
    bar(1); $("runTitle").textContent = "Done";
    const rec = {
      id: cur ? cur.id : crypto.randomUUID(), name, alignment: aln, options: form.options, base_end_year: form.base_end_year,
      packages: form.packages, reported: rep, key: prep.key, km: +(prep.to_km - prep.from_km).toFixed(1),
      created: cur ? cur.created : today(), updated: today(), result: out.result, files: out.files,
    };
    await idbPut("projects", rec);
    await openProject(rec.id);
  } catch (e) {
    $("runTitle").textContent = "Stopped"; say(e.message);
  } finally {
    clearInterval(tick); setBusy(false); $("runPct").textContent = Math.round((Date.now() - t0) / 1000) + " s";
  }
}

// ---------------------------------------------------------------- map
let map = null, layers = {}, base = {}, fitted = false;
function initMap() {
  if (map || !window.L) return;
  map = L.map("map");
  base.sat = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", { maxZoom: 18, attribution: "Imagery &copy; Esri, Maxar, Earthstar Geographics" });
  base.map = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18, attribution: "&copy; OpenStreetMap contributors" });
  base.sat.addTo(map);
  document.querySelectorAll("#baseSeg button").forEach((b) => (b.onclick = () => {
    document.querySelectorAll("#baseSeg button").forEach((x) => x.classList.remove("on")); b.classList.add("on");
    Object.values(base).forEach((l) => map.removeLayer(l)); base[b.dataset.b].addTo(map);
  }));
}
function clearLayers() { if (!map) return; Object.values(layers).forEach((l) => map.removeLayer(l)); layers = {}; }
function drawPreview() {
  $("mapCard").classList.remove("hidden"); if (!window.L) return;
  initMap(); clearLayers(); fitted = false;
  const g = L.featureGroup();
  L.polyline(prep.full_line_ll.map((p) => [p[1], p[0]]), { color: "#ffffff", weight: 1.5, opacity: 0.6, dashArray: "4 6" }).addTo(g);
  for (const [ln, bins] of Object.entries(prep.lines)) {
    const coords = []; bins.forEach((b, i) => b[1].forEach((p, k) => { if (i === 0 || k > 0) coords.push([p[1], p[0]]); }));
    L.polyline(coords, { color: ln === "road" ? "#F2D24B" : "#7FD3F0", weight: ln === "road" ? 5 : 3, dashArray: ln === "road" ? null : "6 6" }).addTo(g);
  }
  g.addTo(map); layers.preview = g; map.fitBounds(g.getBounds(), { padding: [24, 24] }); setTimeout(() => map.invalidateSize(), 50);
}
const phaseOf = (b, yr) => (b.s && b.s[yr]) || null;
function drawPhases() {
  if (!result || !window.L) return;
  initMap(); clearLayers();
  const g = L.featureGroup();
  for (const ln of ["ctrlL", "ctrlR", "road"]) {
    (result.geo[ln] || []).forEach((b) => {
      const ph = phaseOf(b, season), ctrl = ln !== "road";
      const col = ctrl ? (ph && ph !== "NO CHANGE" ? "#E5484D" : "#7FD3F0") : (ph ? PCOL[ph] : "#9AA0A6");
      L.polyline(b.ll.map((p) => [p[1], p[0]]), { color: col, weight: ctrl ? 3 : 7, opacity: ctrl ? 0.85 : 1, lineCap: "butt" })
        .bindTooltip(`<b>${ctrl ? "Control " + ln.slice(-1) + ", " : ""}km ${b.ch.toFixed(1)}</b><br>${season}: ${ph ? PNAME[ph] : "no clear view"}` +
          (ctrl ? "" : `<br>works start: ${fmtMonth(b.start)}<br>pavement: ${fmtMonth(b.pave)}`), { sticky: true }).addTo(g);
    });
  }
  g.addTo(map); layers.phase = g;
  if (!fitted) { map.fitBounds(g.getBounds(), { padding: [24, 24] }); fitted = true; }
  setTimeout(() => map.invalidateSize(), 50);
}

// ---------------------------------------------------------------- results
let blobUrls = [];
function b64Blob(b64, type) { const bin = atob(b64); const u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); return new Blob([u], { type }); }
const DLNAME = {};
function showResult(r, files) {
  result = r; season = String(r.seasons[r.seasons.length - 1]); fitted = false;
  $("results").classList.remove("hidden"); $("mapCard").classList.remove("hidden");
  const seg = $("seasonSeg"); seg.classList.remove("hidden");
  seg.innerHTML = r.seasons.map((y) => `<button data-y="${y}" class="${String(y) === season ? "on" : ""}">${y}</button>`).join("");
  seg.querySelectorAll("button").forEach((b) => (b.onclick = () => { season = b.dataset.y; seg.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b)); drawPhases(); }));
  $("phaseLegend").classList.remove("hidden");
  $("phaseLegend").innerHTML = PH.map((p) => `<span><i class="sw" style="background:${PCOL[p]}"></i>${PNAME[p]}</span>`).join("") + `<span><i class="sw" style="background:#E5484D"></i>Control flagged</span>`;
  drawPhases();
  const h = r.headline, rd = r.summary.road || {};
  const tiles = [
    [`${h["road_flagged_%"]} %`, "road segments changed", `threshold ${rd["threshold_flagged_%"]} %`],
    [(h["controls_flagged_%"] || []).map((v) => v + " %").join(" / ") || "-", "control lines flagged", "left / right"],
    [fmtMonth(h.works_start), "works start (median)", `${rd["works_started_%"]} % of segments`],
    [`${h["latest_surfaced_%"]} %`, `surfaced, ${h.latest_season}`, `earthwork ${h["latest_earthwork_%"]} %`],
  ];
  if (r.reported.length) tiles.push([String(h.red_flags), "red flags", `${h.red_flag_km} km`]);
  $("tiles").innerHTML = tiles.map((t, i) => `<div class="tile"><span class="v" style="${i === 4 && h.red_flags ? "color:#9F2F2D" : ""}">${esc(t[0])}</span><span class="k">${esc(t[1])}</span><span class="k2">${esc(t[2])}</span></div>`).join("");
  drawStrip(); drawBars(); drawChecks(); drawPackages(); drawReported();
  blobUrls.forEach((u) => URL.revokeObjectURL(u)); blobUrls = [];
  const types = { csv: "text/csv", json: "application/json", geojson: "application/geo+json" };
  $("dl").innerHTML = Object.keys(files || {}).sort().map((f) => {
    const u = URL.createObjectURL(b64Blob(files[f], types[f.split(".").pop()] || "application/octet-stream")); blobUrls.push(u);
    const nm = DLNAME[f] || f; return `<a class="btn" href="${u}" download="${esc(nm)}">${esc(nm)}</a>`;
  }).join("");
}
function drawStrip() {
  const r = result, road = r.geo.road, n = road.length, W = Math.max(760, Math.min(1100, n * 4)), rowH = 22, left = 92, top = 22;
  const last = String(r.seasons[r.seasons.length - 1]);
  const rows = r.seasons.map((y) => ({ lab: String(y), bins: road, y: String(y), ctrl: false }));
  ["ctrlL", "ctrlR"].forEach((c) => { if (r.geo[c]) rows.push({ lab: "Control " + c.slice(-1), bins: r.geo[c], y: last, ctrl: true }); });
  const bw = (W - left - 10) / n, H = top + rows.length * (rowH + 6) + 30;
  let s = `<svg width="${W}" height="${H}" role="img" aria-label="Phase by chainage">`;
  rows.forEach((row, i) => {
    const y0 = top + i * (rowH + 6) + (row.ctrl ? 8 : 0);
    s += `<text x="${left - 8}" y="${y0 + rowH * 0.68}" text-anchor="end" font-size="11.5" fill="${row.ctrl ? "#787774" : "#2F3437"}">${row.lab}</text>`;
    row.bins.forEach((b, k) => {
      const ph = b.s[row.y]; let c = ph ? PCOL[ph] : "#FFFFFF"; if (row.ctrl) c = ph && ph !== "NO CHANGE" ? "#E5484D" : "#EEF0EA";
      s += `<rect x="${(left + k * bw).toFixed(2)}" y="${y0}" width="${(bw + 0.4).toFixed(2)}" height="${row.ctrl ? rowH - 8 : rowH}" fill="${c}"><title>km ${b.ch.toFixed(1)}: ${ph ? PNAME[ph] : "no clear view"}</title></rect>`;
    });
  });
  const step = n > 300 ? 50 : n > 120 ? 20 : 10;
  for (let k = 0; k <= n; k += step) {
    const x = left + k * bw;
    s += `<text x="${x}" y="${H - 8}" font-size="11" text-anchor="middle" fill="#787774">${(k === n ? road[n - 1].ch + 0.1 : road[k].ch).toFixed(0)}</text><line x1="${x}" x2="${x}" y1="${H - 24}" y2="${H - 20}" stroke="#bbb"/>`;
  }
  s += `<text x="${left}" y="12" font-size="11" fill="#787774">km</text></svg>`;
  $("strip").innerHTML = s + `<div class="legend" style="margin-top:8px">${PH.map((p) => `<span><i class="sw" style="background:${PCOL[p]}"></i>${PNAME[p]}</span>`).join("")}<span><i class="sw" style="background:#fff"></i>No clear view</span><span><i class="sw" style="background:#E5484D"></i>Control flagged</span></div>`;
}
function drawBars() {
  const r = result, sh = r.summary.road.shares, W = 520, H = 200, l = 36, b = 24, gap = (W - l - 10) / r.seasons.length, bw = Math.min(56, gap * 0.62);
  let s = `<svg viewBox="0 0 ${W} ${H + 10}" width="100%" role="img" aria-label="Road by season">`;
  [0, 25, 50, 75, 100].forEach((v) => { const y = H - b - (H - b - 10) * v / 100; s += `<line x1="${l}" x2="${W}" y1="${y}" y2="${y}" stroke="#EFEEEA"/><text x="${l - 6}" y="${y + 4}" font-size="10" text-anchor="end" fill="#999">${v}</text>`; });
  r.seasons.forEach((y, i) => {
    let acc = 0; const x = l + i * gap + (gap - bw) / 2;
    PH.forEach((p) => { const v = (sh[y] || sh[String(y)] || {})[p] || 0; const h = (H - b - 10) * v / 100; const y0 = H - b - (H - b - 10) * (acc + v) / 100;
      s += `<rect x="${x}" y="${y0}" width="${bw}" height="${h}" fill="${PCOL[p]}"><title>${y}: ${PNAME[p]} ${v} %</title></rect>`; acc += v; });
    s += `<text x="${x + bw / 2}" y="${H - 6}" font-size="11" text-anchor="middle" fill="#555">${y}</text>`;
  });
  $("bars").innerHTML = s + "</svg>";
}
function drawChecks() {
  const S = result.summary, rows = [["road", "Road"], ["ctrlL", "Control L"], ["ctrlR", "Control R"]].filter((x) => S[x[0]]);
  $("checks").innerHTML = `<table><tr><th></th><th class="num">km</th><th class="num">ALGEL-C</th><th class="num">Threshold</th><th class="num">Baseline</th></tr>` +
    rows.map(([k, n]) => `<tr><td>${n}</td><td class="num">${S[k].km}</td><td class="num"${k === "road" ? "" : ' style="color:#9F2F2D"'}>${S[k]["flagged_%"]} %</td><td class="num">${S[k]["threshold_flagged_%"] ?? "-"} %</td><td class="num">${S[k]["false_alarm_baseline_%"] ?? "-"} %</td></tr>`).join("") + "</table>";
}
function drawPackages() {
  const p = result.packages; if (!p.length) { $("pkgCard").classList.add("hidden"); return; }
  $("pkgCard").classList.remove("hidden");
  $("pkgTable").innerHTML = `<table><tr><th></th><th class="num">km</th><th>Works start</th>${PH.map((x) => `<th class="num">${PNAME[x]}</th>`).join("")}</tr>` +
    p.map((r) => `<tr><td>${esc(r.name)} <span class="muted small">${r.from_km}-${r.to_km}</span></td><td class="num">${r.km}</td><td>${fmtMonth(r.works_start)}</td>${PH.map((x) => `<td class="num">${r.latest[x]} %</td>`).join("")}</tr>`).join("") + "</table>";
}
function drawReported() {
  const r = result; if (!r.reported.length) { $("repCard").classList.add("hidden"); return; }
  $("repCard").classList.remove("hidden");
  $("repTable").innerHTML = `<table><tr><th>km</th><th>Reported</th><th>Date</th><th>Season</th><th class="num">Consistent</th></tr>` +
    r.reported.map((x) => `<tr><td>${x.from_km}-${x.to_km}</td><td>${esc(x.stage)}</td><td>${esc(x.report_date)}</td><td>${x.season}</td><td class="num" style="color:${x["consistent_%"] < 90 ? "#9F2F2D" : "#346538"}">${x.consistent_km} / ${x.monitored_km} km</td></tr>`).join("") + "</table>";
  const fp = $("flagPill"); if (r.red_flags.length) { fp.classList.remove("hidden"); fp.textContent = r.red_flags.length + " red flags"; } else fp.classList.add("hidden");
  $("flags").innerHTML = r.red_flags.map((f, i) => `<div class="flag" data-i="${i}"><span><b style="color:#111">km ${f.from_km}-${f.to_km}</b> <span class="muted">${f.length_km} km</span><br><span class="small">${esc(f.reported)}, ${esc(f.report_date)} · seen: ${esc(f.observed.toLowerCase())}, ${f.season}</span></span><span class="small">&rarr;</span></div>`).join("");
  document.querySelectorAll(".flag").forEach((el) => (el.onclick = () => zoomTo(r.red_flags[+el.dataset.i])));
}
function zoomTo(f) {
  if (!map) return;
  season = String(f.season); document.querySelectorAll("#seasonSeg button").forEach((b) => b.classList.toggle("on", b.dataset.y === season)); drawPhases();
  const pts = []; result.geo.road.forEach((b) => { if (b.ch >= f.from_km - 1e-6 && b.ch < f.to_km - 1e-6) b.ll.forEach((p) => pts.push([p[1], p[0]])); });
  if (pts.length) { map.fitBounds(L.latLngBounds(pts), { padding: [60, 60], maxZoom: 16 }); $("mapCard").scrollIntoView({ behavior: "smooth" }); }
}

newProject();
