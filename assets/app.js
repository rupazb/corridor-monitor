// Corridor Monitor: any highway project. Projects and satellite tables are kept in this browser (IndexedDB).
import { eeSetup, eeSignIn, eeState, eeAccount, eeProject, fetchMonths } from "./ee.js";
/* global L */

const APP_VERSION = "2.2.2";
const CFG = Object.assign({ eeClientId: "", eeProject: "", osmStructures: true, radar: true }, window.CM_CONFIG || {});
const PH = ["NO CHANGE", "CLEARED", "EARTHWORK", "SURFACED"];
const PCOL = { "NO CHANGE": "#E6E4DD", RADAR: "#8E7CC3", CLEARED: "#E9C46A", EARTHWORK: "#C27C3E", SURFACED: "#192046" };
const PNAME = { "NO CHANGE": "No change", RADAR: "Works seen by radar", CLEARED: "Cleared", EARTHWORK: "Earthwork", SURFACED: "Surfaced" };
const OVERPASS = "https://overpass-api.de/api/interpreter";
const NA_COL = "#B9BDC2";
const FIRST_DATA_YEAR = 2019;
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmtMonth = (m) => { if (!m) return "-"; const [y, mm] = m.split("-"); return ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][+mm - 1] + " " + y; };
const pct = (v) => (v === null || v === undefined ? "-" : `${v} %`);
const note = (el, kind, html) => { el.innerHTML = `<div class="note ${kind}">${html}</div>`; };
const notes = (items) => items.map(([k, h]) => `<div class="note ${k}">${h}</div>`).join("");
const today = () => new Date().toISOString().slice(0, 10);
const isV2 = (r) => !!(r && r.engine_version && +String(r.engine_version).split(".")[0] >= 2);

// a yes / no question; closing it with Escape means no, like the first button
function ask(title, html, no, yes) {
  $("askTitle").textContent = title; $("askBody").innerHTML = html; $("askNo").textContent = no; $("askYes").textContent = yes;
  $("askDlg").showModal(); $("askNo").focus();
  return new Promise((ok) => {
    const done = (v) => { ok(v); $("askDlg").close(); };
    $("askNo").onclick = () => done(false); $("askYes").onclick = () => done(true);
    $("askDlg").onclose = () => ok(false);
  });
}

// ---------------------------------------------------------------- storage (IndexedDB)
const DB_VERSION = 2;
const DB = new Promise((ok, no) => {
  const r = indexedDB.open("corridor-monitor", DB_VERSION);
  r.onupgradeneeded = (e) => {
    const db = r.result, old = e.oldVersion || 0;
    if (old < 1) { db.createObjectStore("projects", { keyPath: "id" }); db.createObjectStore("tables", { keyPath: "key" }); }
    if (old < 2) { db.createObjectStore("meta", { keyPath: "k" }); }
  };
  r.onsuccess = () => ok(r.result); r.onerror = () => no(r.error);
  r.onblocked = () => no(new Error("close other Corridor Monitor tabs, then reload"));
});
async function idb(store, mode, fn) {
  const db = await DB;
  return new Promise((ok, no) => { const t = db.transaction(store, mode); const q = fn(t.objectStore(store)); t.oncomplete = () => ok(q && q.result); t.onerror = () => no(t.error); t.onabort = () => no(t.error || new Error("storage write failed (is the disk full?)")); });
}
const idbGet = (s, k) => idb(s, "readonly", (o) => o.get(k));
const idbAll = (s) => idb(s, "readonly", (o) => o.getAll());
const idbPut = (s, v) => idb(s, "readwrite", (o) => o.put(v));
const idbDel = (s, k) => idb(s, "readwrite", (o) => o.delete(k));
async function gzip(text) { return new Uint8Array(await new Response(new Blob([text]).stream().pipeThrough(new CompressionStream("gzip"))).arrayBuffer()); }
async function sha1(buf) { const h = await crypto.subtle.digest("SHA-1", buf); return [...new Uint8Array(h)].map((b) => b.toString(16).padStart(2, "0")).join(""); }
function toB64(buf) { const u = new Uint8Array(buf); let s = ""; for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode.apply(null, u.subarray(i, i + 0x8000)); return btoa(s); }
function fromB64(b64) { const bin = atob(b64); const u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); return u; }

async function keepStorage() {
  try {
    if (!navigator.storage) return;
    let kept = navigator.storage.persisted ? await navigator.storage.persisted() : false;
    if (!kept && navigator.storage.persist) kept = await navigator.storage.persist();
    const est = navigator.storage.estimate ? await navigator.storage.estimate() : null;
    $("storeNote").textContent = (kept ? "· kept" : "· may be cleared") + (est && est.usage >= 1e6 ? ` · ${(est.usage / 1e6).toFixed(0)} MB` : "");
    $("storeNote").title = kept ? "The browser has agreed to keep this site's projects." :
      "The browser may clear this site's data when space runs low. Export projects you want to keep.";
  } catch (e) { /* not supported */ }
}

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
worker.onerror = (e) => showEngine({ stage: "error", msg: e.message || "the engine stopped" });
function showEngine(m) {
  const pill = { starting: "p-info", loading: "p-info", ready1: "p-warn", ready2: "p-ok", error: "p-bad" }[m.stage] || "p-info";
  const word = { starting: "loading", loading: "loading", ready1: "loading", ready2: "ready", error: "error" }[m.stage] || m.stage;
  $("engState").innerHTML = `<span class="pill ${pill}" title="${esc(m.msg)}">${word}</span>`;
  if (m.stage === "ready1") call("info", {}).then((i) => { $("engVer").textContent = "· v" + i.engine_version; $("engVer").title = i.method; }).catch(() => {});
  if (m.stage === "error") {
    console.error("Corridor Monitor engine:", m.msg);
    const cdn = /jsdelivr|Pyodide/i.test(m.msg || "");
    $("engBanner").classList.remove("hidden");
    note($("engBanner"), "bad", `<b>The analysis engine could not start.</b> ${esc(m.msg)}.<br>` + (cdn
      ? "The first visit downloads Python (about 40 MB) from cdn.jsdelivr.net. This network may block that site: try another network, or ask IT to allow cdn.jsdelivr.net, then reload."
      : "Reload the page. If it happens again, try another browser (Chrome, Edge or Firefox, recent versions)."));
  }
}

// ---------------------------------------------------------------- Earth Engine (Google sign-in)
let eeProj = "";
try { eeProj = localStorage.getItem("cm_ee_project") || ""; } catch (e) { /* storage blocked */ }
eeProj = eeProj || CFG.eeProject || "";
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
  $("eeWho").innerHTML = s === "ready" ? [eeAccount(), eeProject()].filter(Boolean).map(esc).join("<br>") : (s === "error" && msg ? esc(msg) : "");
  $("eeBtn").textContent = s === "ready" ? "Switch account" : "Sign in with Google";
  if (s !== "checking") eeFirst = eeFirst && !$("eeDlg").open && s !== "ready";
  if ($("eeDlg").open) {
    if (s === "ready") { closeAsk(true); return; }
    $("eeDlgGo").disabled = s === "checking";
    if (msg) note($("eeDlgNote"), { error: "bad", checking: "info" }[s] || "warn", esc(msg)); else $("eeDlgNote").innerHTML = "";
  }
  if (eeFirst && s !== "checking") {                    // first answer after the page opens
    eeFirst = false;
    if (s === "signin" && !later()) askSignIn("open", "", "");
  }
}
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
  if (!p) { note($("eeDlgNote"), "warn", "Enter the ID of your Google Cloud project registered for Earth Engine."); $("eeDlgProj").focus(); return; }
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
eeSetup({ clientId: CFG.eeClientId, project: eeProj, readOnly: !!CFG.eeReadOnlyScope, onState: showEE, onExpired: () => { if (busy) askSignIn("expired"); } });

// ---------------------------------------------------------------- site cache (tables published with the site)
let siteTables = {};
const siteReady = fetch("data/tables.json", { cache: "no-cache" }).then((r) => (r.ok ? r.json() : {})).then((j) => { siteTables = j || {}; }).catch(() => {});

// ---------------------------------------------------------------- state
let cur = null;            // open project record (from IndexedDB) or null for a new one
let aln = null;            // {name, bytes}
let rep = null;            // {name, bytes} reported progress
let exportsLoaded = null;  // [{name, bytes}]
let prepId = null, prep = null, result = null, season = null;
let demoLoaded = false;    // the example: use the published table only, never ask for sign-in

function readOpts() {
  const off = $("offset").value === "" ? 1500 : parseFloat($("offset").value);
  return {
    from_km: parseFloat($("fromKm").value) || 0, to_km: $("toKm").value === "" ? null : parseFloat($("toKm").value),
    ch0: $("ch0").value === "" ? null : parseFloat($("ch0").value), reverse: $("rev").value === "1",
    offset_m: isFinite(off) ? off : 1500, imagery: $("imagery").value === "TOA" ? "TOA" : "SR",
  };
}
function writeOpts(o) {
  $("fromKm").value = o.from_km ?? 0; $("toKm").value = o.to_km ?? ""; $("ch0").value = o.ch0 ?? "";
  $("rev").value = o.reverse ? "1" : "0"; $("offset").value = o.offset_m ?? 1500; $("imagery").value = o.imagery === "TOA" ? "TOA" : "SR";
}
function baseEndProblem(y, imagery) {
  const last = new Date().getFullYear() - 1, first = imagery === "TOA" ? 2016 : FIRST_DATA_YEAR;
  if (!Number.isInteger(y)) return "Enter the last year before works began as 'Baseline ends'.";
  if (y < first + 1) return imagery === "TOA"
    ? `'Baseline ends' must be ${first + 1} or later: the baseline needs two years of images, and top-of-atmosphere images start in ${first}.`
    : `'Baseline ends' must be ${first + 1} or later: the baseline needs two years of images, and surface-reflectance images start in ${first}. For works that began before ${first + 1}, choose Images: top-of-atmosphere (from 2016) under Options.`;
  if (y > last) return `'Baseline ends' must be ${last} or earlier, so that there is a season after it to assess.`;
  return null;
}
$("baseEnd").max = String(new Date().getFullYear() - 1);

// ---------------------------------------------------------------- project list
async function refreshList() {
  const ps = (await idbAll("projects")).sort((a, b) => (b.updated || "").localeCompare(a.updated || ""));
  $("projList").innerHTML = ps.map((p) => `<a href="#" data-id="${esc(p.id)}" class="${cur && cur.id === p.id ? "on" : ""}"><b>${esc(p.name)}</b><span>${p.km ?? ""} km · ${esc(p.updated || "")}${isV2(p.result) ? "" : " · old method"}</span></a>`).join("") ||
    `<span class="small muted" style="padding:0 6px">None yet</span>`;
  $("projList").querySelectorAll("a").forEach((a) => (a.onclick = (e) => { e.preventDefault(); if (!busy) openProject(a.dataset.id); }));
}

function resetView() {
  result = null; $("results").classList.add("hidden"); $("runCard").classList.add("hidden"); $("legacy").classList.add("hidden");
  $("seasonSeg").classList.add("hidden"); $("phaseLegend").classList.add("hidden");
  $("prepNotes").innerHTML = ""; $("prepChips").innerHTML = "";
}
function newProject() {
  cur = null; aln = null; rep = null; exportsLoaded = null; prepId = null; prep = null; demoLoaded = false;
  $("title").textContent = "New project"; $("subTitle").textContent = ""; $("projActions").classList.add("hidden");
  $("pName").value = ""; writeOpts({}); $("baseEnd").value = 2021; $("pkgs").value = ""; $("repFile").value = ""; $("alnFile").value = "";
  $("dropTitle").textContent = "Alignment"; $("dropSub").textContent = "GeoJSON · KML / KMZ · zipped shapefile (the road centreline, longitude / latitude)";
  $("setupCard").classList.remove("hidden"); $("mapCard").classList.add("hidden"); $("demoRow").classList.remove("hidden");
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
  $("setupCard").classList.remove("hidden"); $("demoRow").classList.add("hidden"); document.querySelector("#setupCard details").open = true;
  $("setupCard").scrollIntoView({ behavior: "smooth" });
  prepareAlignment(false);
}
$("newBtn").onclick = newProject;
$("editBtn").onclick = editProject;
let busy = false;
function setBusy(b) {
  busy = b; ["updBtn", "editBtn", "delBtn", "newBtn", "expBtn", "demoBtn"].forEach((i) => ($(i).disabled = b));
  $("impLbl").classList.toggle("disabled", b);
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
  if ($("delBtn").textContent !== "Confirm delete") { $("delBtn").textContent = "Confirm delete"; setTimeout(() => { $("delBtn").textContent = "Delete"; }, 4000); return; }
  const gone = cur;
  await idbDel("projects", gone.id); newProject();
  try { await offerClearTable(gone); } catch (e) { alertNote("The saved satellite data could not be cleared: " + e.message); }
};
// The satellite table is kept apart from the project (another project on the same road can share it), so ask before clearing it
async function offerClearTable(p) {
  const t = p.key ? await idbGet("tables", p.key) : null;
  if (!t || (await idbAll("projects")).some((q) => q.key === p.key)) return;
  if (t.parts.length) {
    const months = new Set(t.parts.flatMap((q) => q.months)).size, mb = t.parts.reduce((a, q) => a + q.gz.length, 0) / 1e6;
    const yes = await ask("Clear its satellite data too?",
      `<p><b>${esc(p.name)}</b> is deleted. The satellite data saved for its road is still in this browser: ${months} month${months === 1 ? "" : "s"}, ${mb < 0.1 ? "under 0.1" : mb.toFixed(1)} MB. No other project uses it.</p>
      <p><b>Keep it</b> if you may analyse this road again: it will not have to be fetched again.</p>
      <p><b>Clear it</b> if you are done with this road, or if a wrong file was loaded. This cannot be undone.</p>`, "Keep it", "Clear it");
    if (!yes) return;
  }   // no satellite data in it, only the OpenStreetMap answer: cleared without asking, it takes seconds to fetch again
  await idbDel("tables", p.key); keepStorage();
}

// ---------------------------------------------------------------- export / import a project (one file)
$("expBtn").onclick = async () => {
  if (!cur || busy) return;
  try {
    const t = await idbGet("tables", cur.key);
    const packBuf = (o) => (o ? { name: o.name, b64: toB64(o.bytes) } : null);
    const out = {
      format: "corridor-monitor-project", format_version: 1, app_version: APP_VERSION, exported: new Date().toISOString(),
      project: Object.assign({}, cur, { alignment: packBuf(cur.alignment), reported: packBuf(cur.reported) }),
      table: t ? { key: t.key, osm: t.osm || null, parts: t.parts.map((p) => ({ name: p.name, months: p.months, source: p.source, date: p.date, radar: !!p.radar, b64: toB64(p.gz) })) } : null,
    };
    const blob = new Blob([JSON.stringify(out)], { type: "application/json" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob);
    a.download = `${cur.name.replace(/[^A-Za-z0-9._-]+/g, "_").slice(0, 60) || "project"}.cmproj.json`;
    document.body.appendChild(a); a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 2000);
  } catch (e) { alertNote("Export failed: " + e.message); }
};
$("impFile").onchange = async () => {
  const f = $("impFile").files[0]; $("impFile").value = ""; if (!f || busy) return;
  try {
    const j = JSON.parse(await f.text());
    if (j.format !== "corridor-monitor-project" || !j.project) throw new Error("this is not a Corridor Monitor project file");
    const p = j.project, unb = (o) => (o ? { name: o.name, bytes: fromB64(o.b64).buffer } : null);
    p.alignment = unb(p.alignment); p.reported = unb(p.reported);
    const existing = await idbGet("projects", p.id);
    if (existing) { p.id = crypto.randomUUID(); p.name = p.name + " (imported)"; }
    if (j.table) {
      const old = (await idbGet("tables", j.table.key)) || { key: j.table.key, parts: [] };
      j.table.parts.forEach((q) => old.parts.push({ name: `part${old.parts.length}.csv.gz`, gz: fromB64(q.b64), months: q.months, source: q.source + " (imported)", date: q.date, radar: !!q.radar }));
      if (j.table.osm && !old.osm) old.osm = j.table.osm;
      await idbPut("tables", old);
    }
    await idbPut("projects", p); keepStorage();
    await openProject(p.id);
  } catch (e) { alertNote("Import failed: " + e.message); }
};
function alertNote(msg) { $("engBanner").classList.remove("hidden"); note($("engBanner"), "bad", esc(msg)); setTimeout(() => { if (engStage !== "error") $("engBanner").classList.add("hidden"); }, 9000); }

// ---------------------------------------------------------------- alignment upload and preparation
const dz = $("dropZone");
dz.onclick = () => $("alnFile").click();
dz.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") $("alnFile").click(); };
["dragover", "dragenter"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("hover"); }));
["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("hover"); }));
dz.addEventListener("drop", (e) => { if (e.dataTransfer.files.length) takeFile(e.dataTransfer.files[0]); });
$("alnFile").onchange = () => { if ($("alnFile").files[0]) takeFile($("alnFile").files[0]); };
["fromKm", "toKm", "ch0", "rev", "offset", "imagery"].forEach((id) => $(id).addEventListener("change", () => { if (aln) prepareAlignment(false); }));
$("repFile").onchange = async () => { const f = $("repFile").files[0]; rep = f ? { name: f.name, bytes: await f.arrayBuffer() } : null; };

async function takeFile(f) {
  aln = { name: f.name, bytes: await f.arrayBuffer() }; demoLoaded = false;
  if (!$("pName").value) $("pName").value = f.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ");
  prepareAlignment(true);
}
$("demoBtn").onclick = async () => {
  if (busy) return;
  newProject();
  try {
    await siteReady;
    const r = await fetch("examples/nh130cd_test/nh130cd_test20km.geojson"); if (!r.ok) throw new Error("example file missing");
    const q = await fetch("examples/nh130cd_test/HYPOTHETICAL_reported_progress_km40-60.csv");
    rep = q.ok ? { name: "HYPOTHETICAL_reported_progress_km40-60.csv", bytes: await q.arrayBuffer() } : null;
    $("pName").value = "NH-130CD km 40-60 (example)"; $("baseEnd").value = 2021; $("pkgs").value = "";
    aln = { name: "nh130cd_test20km.geojson", bytes: await r.arrayBuffer() }; demoLoaded = true;
    await prepareAlignment(true);
    if (rep) $("prepNotes").insertAdjacentHTML("beforeend", `<div class="note warn">A <b>made-up</b> progress report is attached so that you can see the report check. It is not NHAI or contractor data.</div>`);
  } catch (e) { note($("prepNotes"), "bad", esc(e.message)); }
};

async function prepareAlignment(fresh, quiet) {
  if (!aln) return;
  const opts = cur && quiet ? cur.options : readOpts();
  if (fresh) {
    await siteReady;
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
    $("prepChips").innerHTML = [`${(prep.to_km - prep.from_km).toFixed(1)} km`, `${prep.n_bins} segments of 100 m`, `control lines ±${prep.offset_m} m`,
      `chainage ${prep.ch0}-${(prep.ch0 + prep.n_bins / 10).toFixed(1)}`, siteTables[prep.key] ? "satellite table published with the site" : null]
      .filter(Boolean).map((t) => `<span class="pill p-plain">${esc(t)}</span>`).join("");
    $("prepNotes").innerHTML = notes([...(prep.warnings || []).map((w) => ["warn", esc(w)]), ...(prep.notes.length ? [["info", prep.notes.map(esc).join("<br>")]] : [])]);
    ["runBtn", "scriptBtn"].forEach((i) => ($(i).disabled = false)); $("expLbl").classList.remove("disabled");
    if (!quiet) { result = null; $("results").classList.add("hidden"); drawPreview(); }
  } catch (e) {
    $("dropSub").textContent = ""; note($("prepNotes"), "bad", esc(e.message)); prep = null;
    ["runBtn", "scriptBtn"].forEach((i) => ($(i).disabled = true)); $("expLbl").classList.add("disabled");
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
  const form = update ? { name: cur.name, options: cur.options, packages: cur.packages || "", base_end_year: cur.base_end_year || 2021 }
    : { name: ($("pName").value || aln.name).trim(), options: readOpts(), packages: $("pkgs").value, base_end_year: parseInt($("baseEnd").value) };
  const bp = baseEndProblem(form.base_end_year, (form.options || {}).imagery);
  if (bp) { $("runCard").classList.remove("hidden"); $("runTitle").textContent = "Check the options"; $("runLog").textContent = bp; setBusy(false); return; }
  setBusy(true);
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
    const radarTables = [], haveR = new Set(), haveS = new Set();
    let local = await idbGet("tables", prep.key);
    if (local) {
      local.parts.forEach((p) => {
        if (p.radar) { radarTables.push({ name: p.name, bytes: p.gz.buffer.slice(0) }); p.months.forEach((m) => haveR.add(m)); }
        else { tables.push({ name: p.name, bytes: p.gz.buffer.slice(0) }); p.months.forEach((m) => (p.screen ? haveS : have).add(m)); }
      });
      src.push("saved table");
    }
    const addPart = async (gz, months, source, radar = false, screen = false) => {
      local = local || { key: prep.key, parts: [] };
      local.parts.push({ name: `part${local.parts.length}.csv.gz`, gz, months, source, date: today(), radar, screen });
      await idbPut("tables", local);
    };
    if (exportsLoaded) {
      const files = exportsLoaded; exportsLoaded = null;       // a refused file must not come back at the next Analyse
      const info = await call("months", { tables: files.map((t) => ({ name: t.name, bytes: t.bytes.slice(0) })) });
      const keys = info.keys || [];
      if (keys.length && !(keys.length === 1 && keys[0] === prep.key)) throw new Error(`this export was made for a different alignment or options (project key ${keys.join(", ")}; this project ${prep.key}). Load the export made for this project.`);
      const noKey = files.map((t, i) => ({ name: t.name, ...info.files[i] })).filter((f) => !f.has_key);
      if (noKey.length) {
        $("runTitle").textContent = "Waiting for your answer";
        if (!(await confirmNoKey(noKey, name))) throw new Error("The export was not loaded and nothing was saved.");
        $("runTitle").textContent = "Working"; say(`loaded without a project key, confirmed by you: ${noKey.map((f) => f.name).join(", ")}`);
      }
      for (const [i, t] of files.entries()) {
        const gz = t.name.endsWith(".gz") ? new Uint8Array(t.bytes) : await gzip(new TextDecoder().decode(t.bytes));
        const kind = await csvKind(gz);
        (kind === "radar" ? radarTables : tables).push({ name: `export_${kind}.csv.gz`, bytes: gz.buffer.slice(0) });
        await addPart(gz, kind === "radar" ? info.radar_months || [] : kind === "screen" ? info.screen_months || [] : info.months,
          { radar: "Earth Engine export (radar)", screen: "Earth Engine export (SR 2019, water screen)", optical: "Earth Engine export" }[kind] +
            (info.files[i].has_key ? "" : " (no project key, confirmed by the user)"), kind === "radar", kind === "screen");
      }
      info.months.forEach((m) => have.add(m)); (info.radar_months || []).forEach((m) => haveR.add(m)); (info.screen_months || []).forEach((m) => haveS.add(m));
      if (info.months.length) src.push(noKey.length ? "Earth Engine export (no project key, confirmed by the user)" : "Earth Engine export");
    }
    let missing = prep.months.filter((m) => !have.has(m));
    if (missing.length && have.size && (demoLoaded && !update || eeState() === "error" || !CFG.eeClientId)) {
      say(`${missing.length} newer months not fetched (${demoLoaded ? "the example uses the table published with the site; sign in and press Update to add them" : "Earth Engine not available"})`);
      missing = [];
    }
    if (missing.length && CFG.eeClientId && eeState() !== "ready" && (!have.size || !later())) {
      $("runTitle").textContent = "Waiting for sign-in"; say("waiting for Google sign-in");
      const n = missing.length;
      if (await askSignIn("needed", `${n} month${n > 1 ? "s" : ""} of Sentinel-2 data to fetch for this project.`)) say("signed in");
      $("runTitle").textContent = "Working";
    }
    if (missing.length && eeState() === "ready") {
      say(`Sentinel-2: ${missing.length} months to fetch (saved as they arrive, so an interrupted fetch resumes where it stopped)`);
      const got = await fetchMonths(prep, missing, {
        progress: (f) => bar(0.05 + 0.6 * f), log: say,
        onBatch: async (csv, months) => {
          const gz = await gzip(csv);
          tables.push({ name: `ee${tables.length}.csv.gz`, bytes: gz.buffer.slice(0) });
          await addPart(gz, months, "Earth Engine");
          months.forEach((m) => have.add(m));
        },
      });
      if (got.failed.length) say(`Earth Engine stopped (${got.error}). ${got.failed.length} months not fetched; the others are saved. Press Update later to fetch the rest.`);
      if (got.done.length) src.push("Earth Engine");
      if (!have.size) throw new Error("no satellite data could be fetched");
    } else if (missing.length && !have.size) {
      $("runTitle").textContent = "No satellite data";
      say(CFG.eeClientId ? "Sign in to Earth Engine, or use Earth Engine script + Load export." : "Use Earth Engine script + Load export.");
      return;
    } else if (missing.length) {
      say(`${missing.length} newer months not fetched (Earth Engine not connected)`);
    }
    // a top-of-atmosphere project also needs the 2019 surface-reflectance months, to decide its water screen
    const missS = (prep.screen_months || []).filter((m) => !haveS.has(m));
    if (missS.length && eeState() === "ready") {
      const gotS = await fetchMonths(prep, missS, {
        kind: "s2sr", log: say,
        onBatch: async (csv, months) => {
          const gz = await gzip(csv);
          tables.push({ name: `sr${tables.length}.csv.gz`, bytes: gz.buffer.slice(0) });
          await addPart(gz, months, "Earth Engine (SR 2019, water screen)", false, true); months.forEach((m) => haveS.add(m));
        },
      });
      if (gotS.failed.length) say(`surface-reflectance fetch stopped (${gotS.error}); the water screen will use the top-of-atmosphere images`);
    }
    say(`table: ${have.size} months`);
    // bridges, viaducts and tunnels from OpenStreetMap (kept with the saved table), then radar if there are bridges
    let st = null;
    if (CFG.osmStructures) {
      try {
        if (!(local && local.osm)) {
          say("asking OpenStreetMap (overpass-api.de) for bridges and tunnels along the road");
          const text = await overpass(prep);
          local = local || { key: prep.key, parts: [] }; local.osm = { text, date: today() }; await idbPut("tables", local);
        }
        st = await call("structures", { prepId, text: local.osm.text });
        say(`OpenStreetMap: ${st.structure_segments} road segments on a bridge or viaduct, ${st.tunnel_segments} in a tunnel`);
      } catch (e) { say(`OpenStreetMap not reachable (${e.message}): bridges and tunnels not marked this time`); }
    }
    if (st && st.structure_segments && CFG.radar) {
      let missR = prep.months.filter((m) => !haveR.has(m));
      if (missR.length && eeState() === "ready") {
        say(`Sentinel-1 radar for the bridges: ${missR.length} months to fetch`);
        const gotR = await fetchMonths(prep, missR, {
          kind: "s1", progress: (f) => bar(0.65 * f), log: say,
          onBatch: async (csv, months) => {
            const gz = await gzip(csv);
            radarTables.push({ name: `s1_${radarTables.length}.csv.gz`, bytes: gz.buffer.slice(0) });
            await addPart(gz, months, "Earth Engine (radar)", true); months.forEach((m) => haveR.add(m));
          },
        });
        if (gotR.failed.length) say(`radar fetch stopped (${gotR.error}); ${gotR.failed.length} months missing, press Update later`);
      } else if (missR.length && !haveR.size) {
        say("radar not loaded: sign in to Earth Engine, or run the Earth Engine script and load both exports (the _S1 file is the radar)");
      }
    }
    if (engStage !== "ready2") say("waiting for the engine");
    const out = await call("run", {
      prepId,
      opts: { name, packages: form.packages, base_end_year: form.base_end_year, data_source: [...new Set(src)].join(" + "),
              use_structures: !!st },
      tables: [...tables, ...(st && st.structure_segments ? radarTables : [])], reported: rep ? { name: rep.name, bytes: rep.bytes.slice(0) } : null,
    }, (m) => { if (m.msg) say(m.msg); if (m.progress != null) bar(0.65 + 0.35 * m.progress); });
    bar(1); $("runTitle").textContent = "Done";
    const rec = {
      id: cur ? cur.id : crypto.randomUUID(), name, alignment: aln, options: form.options, base_end_year: form.base_end_year,
      packages: form.packages, reported: rep, key: prep.key, km: +(prep.to_km - prep.from_km).toFixed(1),
      created: cur ? cur.created : today(), updated: today(), app_version: APP_VERSION, result: out.result, files: out.files,
    };
    await idbPut("projects", rec); keepStorage();
    await openProject(rec.id);
  } catch (e) {
    $("runTitle").textContent = "Stopped"; say(e.message);
  } finally {
    clearInterval(tick); setBusy(false); $("runPct").textContent = Math.round((Date.now() - t0) / 1000) + " s";
  }
}

// An export without a project key can only be matched by km number, and another road can have the same km numbers.
// So: refuse it when no km number fits, otherwise show what is in it and ask. Nothing is saved before the answer.
async function confirmNoKey(files, project) {
  const here = {}; let n = 0;
  Object.entries(prep.lines).forEach(([ln, b]) => { here[ln] = new Set(b.map(([c]) => c.toFixed(3))); n += b.length; });
  const kms = (a) => `km ${(+Math.min(...a).toFixed(1))}-${(+(Math.max(...a) + 0.1).toFixed(1))}`;
  const mine = kms(prep.lines.road.map(([c]) => c));
  const rows = files.map((f) => {
    const seg = Object.entries(f.segments), fit = seg.reduce((a, [ln, c]) => a + c.filter((x) => here[ln] && here[ln].has(x.toFixed(3))).length, 0);
    const range = seg.length ? kms(seg.flatMap(([, c]) => [c[0], c[c.length - 1]])) : "no segments";
    if (!fit) throw new Error(`${f.name} has no project key, and its km numbers (${range}) do not fit this project (${mine}). It was not loaded and nothing was saved.`);
    return `<p><b>${esc(f.name)}</b>: ${range}. It covers ${fit} of the ${n} segments of this project (road and control lines).</p>`;
  });
  return ask(files.length > 1 ? "Are these files for this road?" : "Is this file for this road?",
    `<p>The app cannot check which road ${files.length > 1 ? "these files were" : "this file was"} made for, because there is no project key inside. Files from older Earth Engine scripts have none.</p>
    ${rows.join("")}
    <p>This project: <b>${esc(project)}</b>, ${mine}.</p>
    <div class="note warn">Matching km numbers do not prove it is the same road. Data from another road would give wrong results. Say yes only if you know the export was made for this alignment, direction, control-line distance and image type.</div>`,
    "Do not load", "Yes, it is for this road");
}

// which table a file is, from its header: Sentinel-1 radar, the 2019 surface-reflectance screen table, or the main optical one
async function csvKind(gz) {
  const head = await new Response(new Blob([gz]).stream().pipeThrough(new DecompressionStream("gzip"))).text().then((t) => t.split("\n")[0]).catch(() => "");
  if (/VV_lin/.test(head) && /VH_lin/.test(head)) return "radar";
  return /(^|,)coll(,|$)/.test(head.trim()) ? "screen" : "optical";
}
// OpenStreetMap ways tagged bridge or tunnel (roads and railways) in the road's bounding box, Overpass JSON with geometry
async function overpass(p) {
  let x0 = 180, y0 = 90, x1 = -180, y1 = -90;
  p.lines.road.forEach(([, ll]) => ll.forEach(([x, y]) => { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }));
  const m = 0.001, bb = `${(y0 - m).toFixed(5)},${(x0 - m).toFixed(5)},${(y1 + m).toFixed(5)},${(x1 + m).toFixed(5)}`;
  const q = `[out:json][timeout:60];(way["bridge"]["highway"](${bb});way["bridge"]["railway"](${bb});way["tunnel"]["highway"](${bb});way["tunnel"]["railway"](${bb}););out geom;`;
  for (let a = 0; a < 2; a++) {
    const r = await fetch(OVERPASS, { method: "POST", body: "data=" + encodeURIComponent(q), headers: { "Content-Type": "application/x-www-form-urlencoded" } });
    if (r.ok) return await r.text();
    if (a === 0 && (r.status === 429 || r.status >= 500)) { await new Promise((ok) => setTimeout(ok, 4000)); continue; }
    throw new Error(`OpenStreetMap answered ${r.status}`);
  }
}

// ---------------------------------------------------------------- map
let map = null, layers = {}, base = {}, fitted = false;
function initMap() {
  if (map || !window.L) return;
  map = L.map("map", { preferCanvas: true });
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
// furthest phase reached by a season; on a bridge or viaduct, works radar saw with no optical stage show as RADAR
const phaseOf = (b, yr) => { const p = (b.s && b.s[yr]) || null; return p === "NO CHANGE" && b.rad && +yr >= b.rad ? "RADAR" : p; };
const hasRadar = () => !!(result && result.quality && result.quality.structures && result.quality.structures.radar === "used");
const structTip = (b) => (b.m === "structure" ? "<br>bridge or viaduct (OpenStreetMap)" + (b.rad ? `; radar sees works from the ${b.rad} season` : "") +
  (b.rs ? "<br>stage read from ALGEL-C's optical flags after radar found the works" : "") : "");
function naWhy(b) {
  if (b.m === "tunnel") return "not observable (tunnel)";
  if (result && result.quality && !result.quality.model_trained) return "not assessed (no model at this site)";
  return b.low ? `too little clear data (${b.clear_base ?? "?"} clear baseline months)` : "no clear view";
}
function drawPhases() {
  if (!result || !window.L) return;
  initMap(); clearLayers();
  const g = L.featureGroup();
  for (const ln of ["ctrlL", "ctrlR", "road"]) {
    (result.geo[ln] || []).forEach((b) => {
      const ph = phaseOf(b, season), ctrl = ln !== "road";
      let col, style = {};
      if (ctrl) { col = b.dropped ? "#9AA0A6" : (ph && ph !== "NO CHANGE" ? "#E5484D" : "#7FD3F0"); if (b.dropped) style.dashArray = "2 6"; }
      else { col = ph ? PCOL[ph] : NA_COL; if (!ph) style.dashArray = "3 5"; }
      const tip = `<b>${ctrl ? "Control " + ln.slice(-1) + ", " : ""}km ${b.ch.toFixed(1)}</b><br>` +
        (ctrl && b.dropped ? "left out: water or river sand before works" : `${season}: ${ph ? PNAME[ph] : naWhy(b)}`) +
        (ctrl ? "" : `<br>works start: ${fmtMonth(b.start)}<br>clear baseline months: ${b.clear_base ?? "-"}` +
          (b.stab != null ? `<br>flag stability: ${Math.round(b.stab * 100)} % of resampled cut-offs count it as changed` : "") +
          (b.water ? "<br>water before works (likely a bridge)" : "") + structTip(b));
      L.polyline(b.ll.map((p) => [p[1], p[0]]), Object.assign({ color: col, weight: ctrl ? 3 : 7, opacity: ctrl ? 0.85 : 1, lineCap: "butt" }, style))
        .bindTooltip(tip, { sticky: true }).addTo(g);
    });
  }
  g.addTo(map); layers.phase = g;
  if (!fitted) { map.fitBounds(g.getBounds(), { padding: [24, 24] }); fitted = true; }
  setTimeout(() => map.invalidateSize(), 50);
}

// ---------------------------------------------------------------- results
let blobUrls = [];
function b64Blob(b64, type) { return new Blob([fromB64(b64)], { type }); }
const DLNAME = {};
function legend(extra) {
  const ph = hasRadar() ? ["NO CHANGE", "RADAR", "CLEARED", "EARTHWORK", "SURFACED"] : PH;
  return ph.map((p) => `<span><i class="sw" style="background:${PCOL[p]}"></i>${PNAME[p]}${p === "RADAR" ? " (bridge or viaduct; stage not read)" : ""}</span>`).join("") +
    `<span><i class="sw na"></i>Not assessed</span>` + (extra || "");
}
function showResult(r, files) {
  result = r; season = String(r.seasons[r.seasons.length - 1]); fitted = false;
  $("results").classList.remove("hidden"); $("mapCard").classList.remove("hidden");
  if (!isV2(r)) {
    $("legacy").classList.remove("hidden");
    note($("legacy"), "warn", "<b>Made with the earlier method (before December 2026).</b> Press <b>Update</b> to re-run it with ALGEL-C v2 (water screen, site cut-off from the control lines, phase rule v2). Until then the report checks below use the old rule, which under-reads finished roads.");
  }
  const seg = $("seasonSeg"); seg.classList.remove("hidden");
  seg.innerHTML = r.seasons.map((y) => `<button data-y="${y}" class="${String(y) === season ? "on" : ""}">${y}</button>`).join("");
  seg.querySelectorAll("button").forEach((b) => (b.onclick = () => { season = b.dataset.y; seg.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b)); drawPhases(); }));
  $("phaseLegend").classList.remove("hidden");
  $("phaseLegend").innerHTML = legend(`<span><i class="sw" style="background:#E5484D"></i>Control flagged</span>`);
  drawPhases();
  drawTiles(); drawTrust(); drawStrip(); drawBars(); drawChecks(); drawPackages(); drawReported();
  blobUrls.forEach((u) => URL.revokeObjectURL(u)); blobUrls = [];
  const types = { csv: "text/csv", json: "application/json", geojson: "application/geo+json" };
  $("dl").innerHTML = Object.keys(files || {}).sort().map((f) => {
    const u = URL.createObjectURL(b64Blob(files[f], types[f.split(".").pop()] || "application/octet-stream")); blobUrls.push(u);
    const nm = DLNAME[f] || f; return `<a class="btn" href="${u}" download="${esc(nm)}">${esc(nm)}</a>`;
  }).join("");
}
function drawTiles() {
  const r = result, h = r.headline, rd = r.summary.road || {}, v2 = isV2(r);
  const trained = v2 ? r.quality.model_trained : true;
  const tiles = [
    [trained ? pct(h["road_flagged_%"]) : "no model", "road segments changed" + (h.fallback_model ? " (weak evidence)" : ""),
      v2 ? (hasRadar() && rd["seen_by_radar_only_%"] ? `${pct(rd["seen_by_radar_only_%"])} seen by radar only (bridges, viaducts)` : `${pct(rd["flagged_before_cutoff_%"])} before the site cut-off`) : `threshold ${pct(rd["threshold_flagged_%"])}`],
    v2 && h["heldout_false_alarm_%"] != null ? [pct(h["heldout_false_alarm_%"]), "control land flagged", "estimated on a control line that did not set the cut-off"]
      : [(h["controls_flagged_%"] || []).map((v) => v + " %").join(" / ") || "-", "control lines flagged", "left / right"],
    [fmtMonth(h.works_start), "works start (median)", `${rd["works_started_%"]} % of segments`],
    [trained && h["latest_surfaced_%"] != null ? `${h["latest_surfaced_%"]} %` : "-", `surfaced, ${h.latest_season}`, `earthwork ${pct(h["latest_earthwork_%"])}`],
  ];
  if (r.reported.length) {
    const n = v2 ? h.not_consistent : h.red_flags, km = v2 ? h.not_consistent_km : h.red_flag_km;
    tiles.push([String(n ?? 0), v2 ? "stretches not consistent with the report" : "red flags (old method)", `${km ?? 0} km` + (v2 && h.phase_behind ? ` · ${h.phase_behind} more to check` : "")]);
  }
  $("tiles").innerHTML = tiles.map((t, i) => `<div class="tile"><span class="v" style="${i === 4 && +t[0] ? "color:#9F2F2D" : ""}">${esc(t[0])}</span><span class="k">${esc(t[1])}</span><span class="k2">${esc(t[2])}</span></div>`).join("");
}
function drawTrust() {
  const r = result;
  if (!isV2(r)) { $("trustCard").classList.add("hidden"); return; }
  $("trustCard").classList.remove("hidden");
  const q = r.quality, cut = q.cutoff || {}, scr = q.screen || {}, lab = q.labels || {};
  const held = q["heldout_false_alarm_%"];
  const level = !q.model_trained || q.fallback_model || (held != null && held > 10) || q.warnings.length > 1 ? "bad" : q.warnings.length ? "warn" : "ok";
  const st = q.structures || {}, rd = r.summary.road || {};
  $("trustPill").innerHTML = `<span class="pill ${{ ok: "p-ok", warn: "p-warn", bad: "p-bad" }[level]}">${{ ok: "solid", warn: "use with care", bad: "weak" }[level]}</span>`;
  const ctl = Object.entries(scr.lines || {}).map(([ln, s]) => `${ln.slice(-1)}: ${s.used ? `${s.segments - s.dropped} of ${s.segments} segments used` : "not used (water)"}`).join("; ");
  const rows = [
    ["Method", `${esc(q.method)} · engine ${esc(q.engine_version)}`],
    ["Baseline", q.base_years ? `${q.base_years[0]}-${q.base_years[q.base_years.length - 1]} · clear baseline months per road segment: median ${q.clear_baseline_months_median ?? "-"}, lowest ${q.clear_baseline_months_min ?? "-"}` : "-"],
    ["Model", !q.model_trained ? "not trained: too few examples of change" : q.fallback_model
      ? `<b>borrowed</b>: this site gave only ${lab.change_labels} examples of change, so the model was trained on the thesis sites instead (weak evidence), and kept only where this site's cut-off allows`
      : `trained on ${lab.change_labels} change and ${lab.no_change_labels} no-change examples found automatically (${lab.uncertain} left out as uncertain)`],
    ["Bridges, tunnels", st.structure_segments == null ? "not checked (OpenStreetMap not used)" :
      `${st.structure_segments} road segments on a bridge or viaduct, ${st.tunnel_segments} in a tunnel (OpenStreetMap)` +
      (st.radar === "used" ? `; radar (Sentinel-1) used on the bridges: control land flagged by optical or radar, held out, <b>${pct(st["heldout_false_alarm_structures_%"])}</b>` +
        (st.stage_after_radar_segments ? `; on ${st.stage_after_radar_segments} segment${st.stage_after_radar_segments === 1 ? "" : "s"}, radar found the works and the stage comes from ALGEL-C's optical flags from that season` : "") : st.structure_segments ? `; radar: ${esc(st.radar)}` : "")],
    ["Control lines", ctl || "-"],
    ["False alarms", held == null ? "unknown (no usable control line, or no model)" :
      `control land flagged ${pct(cut["controls_flagged_before_%"])} before the site cut-off, ${pct(cut["controls_flagged_after_%"])} after; <b>${pct(held)}</b> on a control line that did not set it`],
    ["Phase rule", q.phase_delta != null ? `v2: a segment counts as surfaced once its water index (MNDWI) rises above its own earthwork seasons by more than untouched land varies here (${q.phase_delta.toFixed(3)})` : "-"],
    ["Clear views", q["months_with_clear_view_%"] != null ? `${q["months_with_clear_view_%"]} % of months show most of the road clearly; last clear month ${fmtMonth(r.headline.last_clear_month)}` : "-"],
  ];
  $("trust").innerHTML = `<table class="kv">${rows.map(([k, v]) => `<tr><th>${k}</th><td>${v}</td></tr>`).join("")}</table>` +
    `<div class="stack">${notes([...q.warnings.map((w) => ["bad", esc(w)]), ...q.cautions.map((c) => ["warn", esc(c)])])}</div>`;
}
function hatchDefs() { return `<defs><pattern id="na" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="6" height="6" fill="#fff"/><line x1="0" y1="0" x2="0" y2="6" stroke="#C9CCD0" stroke-width="2"/></pattern></defs>`; }
function drawStrip() {
  const r = result, road = r.geo.road, n = road.length, W = Math.max(760, Math.min(1100, n * 4)), rowH = 22, left = 92, top = 22;
  const last = String(r.seasons[r.seasons.length - 1]);
  const rows = r.seasons.map((y) => ({ lab: String(y), bins: road, y: String(y), ctrl: false }));
  ["ctrlL", "ctrlR"].forEach((c) => { if (r.geo[c]) rows.push({ lab: "Control " + c.slice(-1), bins: r.geo[c], y: last, ctrl: true }); });
  const bw = (W - left - 10) / n, H = top + rows.length * (rowH + 6) + 30;
  let s = `<svg width="${W}" height="${H}" role="img" aria-label="Phase by chainage">${hatchDefs()}`;
  rows.forEach((row, i) => {
    const y0 = top + i * (rowH + 6) + (row.ctrl ? 8 : 0);
    s += `<text x="${left - 8}" y="${y0 + rowH * 0.68}" text-anchor="end" font-size="11.5" fill="${row.ctrl ? "#787774" : "#2F3437"}">${row.lab}</text>`;
    row.bins.forEach((b, k) => {
      const ph = row.ctrl ? b.s[row.y] : phaseOf(b, row.y); let c = ph ? PCOL[ph] : "url(#na)";
      if (row.ctrl) c = b.dropped ? "url(#na)" : ph && ph !== "NO CHANGE" ? "#E5484D" : "#EEF0EA";
      const why = (row.ctrl && b.dropped ? "left out (water or river sand)" : ph ? PNAME[ph] : naWhy(b)) + (!row.ctrl && b.m === "structure" ? " · bridge or viaduct" : "");
      s += `<rect x="${(left + k * bw).toFixed(2)}" y="${y0}" width="${(bw + 0.4).toFixed(2)}" height="${row.ctrl ? rowH - 8 : rowH}" fill="${c}"><title>km ${b.ch.toFixed(1)}: ${why}</title></rect>`;
      if (!row.ctrl && b.m && i === 0) s += `<rect x="${(left + k * bw).toFixed(2)}" y="${y0 - 10}" width="${(bw + 0.4).toFixed(2)}" height="3" fill="${b.m === "tunnel" ? "#2F3437" : "#8E7CC3"}"><title>km ${b.ch.toFixed(1)}: ${b.m === "tunnel" ? "tunnel (not observable)" : "bridge or viaduct (OpenStreetMap)" + (b.rs ? "; radar found the works, stage read from optical flags" : "")}</title></rect>`;
      if (!row.ctrl && b.water && i === 0) s += `<rect x="${(left + k * bw).toFixed(2)}" y="${y0 - 6}" width="${(bw + 0.4).toFixed(2)}" height="3" fill="#1F6C9F"><title>km ${b.ch.toFixed(1)}: water before works (likely a bridge)</title></rect>`;
    });
  });
  const step = n > 300 ? 50 : n > 120 ? 20 : 10;
  for (let k = 0; k <= n; k += step) {
    const x = left + k * bw;
    s += `<text x="${x}" y="${H - 8}" font-size="11" text-anchor="middle" fill="#787774">${(k === n ? road[n - 1].ch + 0.1 : road[k].ch).toFixed(0)}</text><line x1="${x}" x2="${x}" y1="${H - 24}" y2="${H - 20}" stroke="#bbb"/>`;
  }
  s += `<text x="${left}" y="12" font-size="11" fill="#787774">km</text></svg>`;
  const marks = r.geo.road.some((b) => b.m) ? `<span><i class="sw" style="background:#8E7CC3;height:4px"></i>Bridge or viaduct</span><span><i class="sw" style="background:#2F3437;height:4px"></i>Tunnel</span>` : "";
  $("strip").innerHTML = s + `<div class="legend" style="margin-top:8px">${legend(`<span><i class="sw" style="background:#E5484D"></i>Control flagged</span><span><i class="sw" style="background:#1F6C9F"></i>Water before works</span>${marks}`)}</div>`;
}
function drawBars() {
  const r = result, sh = r.summary.road.shares, W = 520, H = 200, l = 36, b = 24, gap = (W - l - 10) / r.seasons.length, bw = Math.min(56, gap * 0.62);
  let s = `<svg viewBox="0 0 ${W} ${H + 10}" width="100%" role="img" aria-label="Road by season">${hatchDefs()}`;
  [0, 25, 50, 75, 100].forEach((v) => { const y = H - b - (H - b - 10) * v / 100; s += `<line x1="${l}" x2="${W}" y1="${y}" y2="${y}" stroke="#EFEEEA"/><text x="${l - 6}" y="${y + 4}" font-size="10" text-anchor="end" fill="#999">${v}</text>`; });
  r.seasons.forEach((y, i) => {
    let acc = 0; const x = l + i * gap + (gap - bw) / 2;
    ["NO CHANGE", "RADAR", "CLEARED", "EARTHWORK", "SURFACED", "NOT ASSESSED"].forEach((p) => {
      const v = (sh[y] || sh[String(y)] || {})[p] || 0; if (v <= 0) return;
      const h = (H - b - 10) * v / 100; const y0 = H - b - (H - b - 10) * (acc + v) / 100;
      s += `<rect x="${x}" y="${y0}" width="${bw}" height="${h}" fill="${p === "NOT ASSESSED" ? "url(#na)" : PCOL[p]}"><title>${y}: ${PNAME[p] || "Not assessed"} ${v} %</title></rect>`; acc += v;
    });
    s += `<text x="${x + bw / 2}" y="${H - 6}" font-size="11" text-anchor="middle" fill="#555">${y}</text>`;
  });
  $("bars").innerHTML = s + "</svg>";
}
function drawChecks() {
  const r = result, S = r.summary, v2 = isV2(r), rows = [["road", "Road"], ["ctrlL", "Control L"], ["ctrlR", "Control R"]].filter((x) => S[x[0]]);
  $("checks").innerHTML = `<table><tr><th></th><th class="num">km</th><th class="num">ALGEL-C</th>${v2 ? '<th class="num">Before cut-off</th>' : ""}<th class="num">Threshold</th><th class="num">Baseline</th></tr>` +
    rows.map(([k, n]) => `<tr><td>${n}</td><td class="num">${S[k].km}</td><td class="num"${k === "road" ? "" : ' style="color:#9F2F2D"'}>${pct(S[k]["flagged_%"])}</td>${v2 ? `<td class="num">${pct(S[k]["flagged_before_cutoff_%"])}</td>` : ""}<td class="num">${pct(S[k]["threshold_flagged_%"])}</td><td class="num">${pct(S[k]["false_alarm_baseline_%"])}</td></tr>`).join("") + "</table>" +
    `<p class="small muted" style="margin:10px 0 0">Share of segments flagged in any season after the baseline. On control lines this should stay near 5 % or below. "Threshold" is the simple reference rule; "Baseline" is how often the rule fires inside the baseline years (leave one year out).</p>`;
}
function drawPackages() {
  const p = result.packages; if (!p.length) { $("pkgCard").classList.add("hidden"); return; }
  $("pkgCard").classList.remove("hidden");
  const cols = [...(hasRadar() ? ["NO CHANGE", "RADAR", "CLEARED", "EARTHWORK", "SURFACED"] : PH), ...(isV2(result) ? ["NOT ASSESSED"] : [])];
  $("pkgTable").innerHTML = `<table><tr><th></th><th class="num">km</th><th>Works start</th>${cols.map((x) => `<th class="num">${PNAME[x] || "Not assessed"}</th>`).join("")}</tr>` +
    p.map((r) => `<tr><td>${esc(r.name)} <span class="muted small">${r.from_km}-${r.to_km}</span></td><td class="num">${r.km}</td><td>${fmtMonth(r.works_start)}</td>${cols.map((x) => `<td class="num">${r.latest[x] ?? 0} %</td>`).join("")}</tr>`).join("") + "</table>";
}
function drawReported() {
  const r = result; if (!r.reported.length && !(r.report_notes || []).length) { $("repCard").classList.add("hidden"); return; }
  $("repCard").classList.remove("hidden");
  const v2 = isV2(r), demo = rep && /HYPOTHETICAL/i.test(rep.name);
  const f = v2 ? r.findings : (r.red_flags || []).map((x) => Object.assign({ grade: "legacy" }, x));
  const nNo = f.filter((x) => x.grade === "no_works_seen").length, nBe = f.filter((x) => x.grade === "phase_behind").length;
  $("repPills").innerHTML = (demo ? `<span class="pill p-warn">made-up example report</span>` : "") +
    (nNo ? `<span class="pill p-bad">${nNo} not consistent</span>` : "") + (nBe ? `<span class="pill p-warn">${nBe} to check</span>` : "") +
    (!v2 && f.length ? `<span class="pill p-warn">${f.length} red flags (old method)</span>` : "");
  $("repNotes").innerHTML = notes((r.report_notes || []).map((t) => ["warn", esc(t)]));
  if (v2) {
    $("repTable").innerHTML = r.reported.length ? `<table><tr><th>km</th><th>Reported</th><th>Read as</th><th>Season</th><th class="num">Consistent</th><th class="num">No works seen</th><th class="num">Phase behind</th><th class="num">Ahead</th></tr>` +
      r.reported.map((x) => `<tr><td>${x.from_km}-${x.to_km}</td><td>${esc(x.stage)}<br><span class="small muted">${esc(x.report_date || "no date")}</span></td><td class="small">${esc(x.read_as)}</td><td>${x.season}</td>` +
        `<td class="num" style="color:${x["consistent_%"] != null && x["consistent_%"] < 90 ? "#9F2F2D" : "#346538"}">${x.consistent_km} / ${x.assessed_km} km</td><td class="num">${x.no_works_seen_km} km</td><td class="num">${x.phase_behind_km} km</td><td class="num">${x.ahead_km} km</td></tr>`).join("") + "</table>" : "";
  } else {
    $("repTable").innerHTML = `<table><tr><th>km</th><th>Reported</th><th>Date</th><th>Season</th><th class="num">Consistent</th></tr>` +
      r.reported.map((x) => `<tr><td>${x.from_km}-${x.to_km}</td><td>${esc(x.stage)}</td><td>${esc(x.report_date)}</td><td>${x.season}</td><td class="num">${x.consistent_km} / ${x.monitored_km} km</td></tr>`).join("") + "</table>";
  }
  const label = { no_works_seen: ["p-bad", "Not consistent: no works seen"], phase_behind: ["p-warn", "Phase behind the report: check"], legacy: ["p-warn", "Old method: re-run"] };
  $("flags").innerHTML = (f.length ? `<p class="small muted" style="margin:0 0 6px"><b>Not consistent</b>: the report says earthwork or more, but the satellite sees no works at all. <b>Check</b>: works are seen, but at an earlier phase than reported; the phase is a fair estimate, so check on site before acting. Neither is proof on its own.</p>` : "") +
    f.map((x, i) => `<div class="flag" data-i="${i}"><span><span class="pill ${label[x.grade][0]}">${label[x.grade][1]}</span><br><b style="color:#111">km ${x.from_km}-${x.to_km}</b> <span class="muted">${x.length_km} km</span><br><span class="small">${esc(x.reported)}, ${esc(x.report_date || "no date")} · seen: ${esc(String(x.observed).toLowerCase())}, ${x.season}</span></span><span class="small">&rarr;</span></div>`).join("");
  document.querySelectorAll(".flag").forEach((el) => (el.onclick = () => zoomTo(f[+el.dataset.i])));
}
function zoomTo(f) {
  if (!map) return;
  season = String(f.season); document.querySelectorAll("#seasonSeg button").forEach((b) => b.classList.toggle("on", b.dataset.y === season)); drawPhases();
  const pts = []; result.geo.road.forEach((b) => { if (b.ch >= f.from_km - 1e-6 && b.ch < f.to_km - 1e-6) b.ll.forEach((p) => pts.push([p[1], p[0]])); });
  if (pts.length) { map.fitBounds(L.latLngBounds(pts), { padding: [60, 60], maxZoom: 16 }); $("mapCard").scrollIntoView({ behavior: "smooth" }); }
}

newProject();
keepStorage();
