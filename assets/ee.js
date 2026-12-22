// Earth Engine in the browser: Google sign-in and the monthly Sentinel-2 table for the app's 100 m segments.
// Same recipe as the Code Editor export (py/engine/imagery.py, gee_script) used for the thesis runs.
// Sign-in uses Google Identity Services directly: browsers block a Google window that opens without a click,
// so the app asks first and the click on "Sign in with Google" opens it.
/* global ee, google */
const RAW = ["B2", "B3", "B4", "B8", "B11", "B12"];
export const COLS = ["line", "ch_km", "month", "zone", "n_obs", "NDVI", "UI", "BSI", "MNDWI", "VIS", "SWIRB"];
// Full scopes by default (as tested). Set eeReadOnlyScope: true in config.js to ask only for read-only Earth Engine access
// (Google shows a much milder consent screen; Earth Engine documents that it still allows running computations).
const FULL_SCOPES = ["https://www.googleapis.com/auth/earthengine", "https://www.googleapis.com/auth/cloud-platform"];
const READONLY_SCOPES = ["https://www.googleapis.com/auth/earthengine.readonly"];
let EE_SCOPES = FULL_SCOPES;
const TOKEN = "cm_ee_token", WHO = "cm_ee_account";
let state = "off", onState = () => {}, onExpired = () => {};
let clientId = "", project = "", initedProject = null, tokenClient = null, account = "", waiting = [];

const put = (s, k, v) => { try { v == null ? s.removeItem(k) : s.setItem(k, v); } catch (e) { /* storage blocked */ } };
const get = (s, k) => { try { return s.getItem(k); } catch (e) { return null; } };
export const eeState = () => state;
export const eeAccount = () => account;
export const eeProject = () => project;
function set(s, msg) { state = s; onState(s, msg || ""); }

function loadGis() {
  return new Promise((ok, no) => {
    if (window.google && google.accounts && google.accounts.oauth2) { ok(); return; }
    const el = document.createElement("script");
    el.src = "https://accounts.google.com/gsi/client"; el.async = true;
    el.onload = () => ok();
    el.onerror = () => no(new Error("Google sign-in could not be loaded (is accounts.google.com blocked?)"));
    document.head.appendChild(el);
  });
}

// cfg: {clientId, project, onState(state, msg), onExpired()}
export async function eeSetup(cfg) {
  clientId = cfg.clientId || ""; project = cfg.project || "";
  EE_SCOPES = cfg.readOnly ? READONLY_SCOPES : FULL_SCOPES;
  onState = cfg.onState || onState; onExpired = cfg.onExpired || onExpired;
  account = get(localStorage, WHO) || "";
  if (!clientId || !window.ee) { set("off"); return; }
  set("checking", "Loading Google sign-in");
  try { await loadGis(); } catch (e) { set("error", e.message); return; }
  tokenClient = google.accounts.oauth2.initTokenClient({
    client_id: clientId, scope: EE_SCOPES.concat("email").join(" "), callback: onToken, error_callback: onTokenError,
  });
  // Earth Engine asks for a new token shortly before the old one runs out (about an hour): ask the user again.
  ee.data.setAuthTokenRefresher((params, cb) => {
    waiting.push(cb); put(sessionStorage, TOKEN, null);
    set("signin", "Your Google session has expired.");
    onExpired();
  });
  let saved = null;
  try { saved = JSON.parse(get(sessionStorage, TOKEN) || "null"); } catch (e) { saved = null; }
  if (saved && saved.exp - Date.now() > 5 * 60e3) useToken(saved.t, Math.round((saved.exp - Date.now()) / 1000));
  else set("signin");
}

// Must run inside the click handler, so the browser lets the Google window open.
export function eeSignIn(proj, { switchAccount = false } = {}) {
  project = proj;
  if (!tokenClient) { set("error", "Google sign-in is still loading. Try again in a moment."); return; }
  set("checking", "Waiting for the Google window");
  tokenClient.requestAccessToken(switchAccount ? { prompt: "select_account" }
    : account ? { prompt: "", login_hint: account } : {});
}

function stillSignedIn() { return initedProject !== null && !!ee.data.getAuthToken(); }
function onTokenError(e) {
  const msg = {
    popup_failed_to_open: "The browser blocked the Google window. Allow pop-ups for this site, then try again.",
    popup_closed: "The Google window was closed before sign-in finished.",
  }[e && e.type] || "Google sign-in failed" + (e && e.message ? ": " + e.message : ".");
  set(stillSignedIn() ? "ready" : "signin", msg);
}
function onToken(r) {
  if (!r || r.error) { set(stillSignedIn() ? "ready" : "signin", (r && (r.error_description || r.error)) || "Google sign-in failed."); return; }
  if (!google.accounts.oauth2.hasGrantedAllScopes(r, EE_SCOPES[0])) {
    set("signin", "Earth Engine access was not allowed. Sign in again and allow Earth Engine."); return;
  }
  const secs = Number(r.expires_in) || 3599;
  put(sessionStorage, TOKEN, JSON.stringify({ t: r.access_token, exp: Date.now() + secs * 1000 }));
  useToken(r.access_token, secs);
  fetch("https://www.googleapis.com/oauth2/v3/userinfo", { headers: { Authorization: "Bearer " + r.access_token } })
    .then((x) => (x.ok ? x.json() : null))
    .then((u) => { if (u && u.email) { account = u.email; put(localStorage, WHO, account); onState(state, ""); } })
    .catch(() => {});
}
function useToken(t, secs) {
  const resume = waiting; waiting = [];
  const tok = { access_token: t, token_type: "Bearer", expires_in: secs };
  const give = () => ee.data.setAuthToken(clientId, "Bearer", t, secs, EE_SCOPES, null, false, true);
  if (initedProject !== null && initedProject === project) {        // same session: keep any running work going
    give(); resume.forEach((cb) => cb(tok)); set("ready"); return;
  }
  if (initedProject !== null) ee.reset();                            // other project
  give();
  set("checking", "Connecting to Earth Engine");
  ee.initialize(null, null,
    () => { initedProject = project; set("ready"); resume.forEach((cb) => cb(tok)); },
    (e) => {
      initedProject = null; put(sessionStorage, TOKEN, null);
      const m = String(e && e.message ? e.message : e);
      set("error", /not.*regist|not signed up/i.test(m) ? `Project "${project}" is not registered for Earth Engine.`
        : /permission|denied|403/i.test(m) ? `This account cannot use project "${project}". Check the project ID.` : m);
    },
    null, project || null);
}

function indices(r) {
  const b = (n) => r.select(n);
  const nd = (a, c) => a.subtract(c).divide(a.add(c));
  return ee.Image.cat([
    nd(b("B8"), b("B4")).rename("NDVI"), nd(b("B12"), b("B8")).rename("UI"),
    nd(b("B11").add(b("B4")), b("B8").add(b("B2"))).rename("BSI"), nd(b("B3"), b("B11")).rename("MNDWI"),
    b("B2").add(b("B3")).add(b("B4")).divide(3).rename("VIS"), b("B11").add(b("B12")).divide(2).rename("SWIRB")]);
}
function nextMonth(m) { let [y, mm] = m.split("-").map(Number); mm += 1; if (mm === 13) { y += 1; mm = 1; } return `${y}-${String(mm).padStart(2, "0")}`; }
const evaluate = (obj) => new Promise((ok, no) => obj.evaluate((v, err) => (err ? no(new Error(err)) : ok(v))));

// prep: the app's prepared alignment (lines {name: [[ch_km, [[lon,lat],...]], ...]}, epsg, recipe).
// Months are fetched in parallel; whenever `batch` months are complete their rows go to onBatch(csvText, months), so an
// interrupted fetch keeps what it already has. Resolves {done: [...months], failed: [...months], error: message|null}.
export const S1_COLS = ["line", "ch_km", "month", "zone", "n_obs", "VV_lin", "VH_lin"];
const toCsv = (rows, cols = COLS) => {
  const cell = (v) => (v === null || v === undefined || (typeof v === "number" && !isFinite(v)) ? "" : String(v));
  return cols.join(",") + "\n" + rows.map((r) => cols.map((c) => cell(c === "n_obs" ? (r[c] ?? 0) : r[c])).join(",")).join("\n") + "\n";
};
// kind "s2": Sentinel-2 indices (median of cloud-free scenes); kind "s1": Sentinel-1 VV/VH gamma0 in linear power (mean of
// all IW scenes of the month, both orbits), used only on bridge and viaduct segments.
export async function fetchMonths(prep, months, { progress = () => {}, log = () => {}, onBatch = async () => {}, concurrency = 6, maxBins = 400, batch = 6, kind = "s2" } = {}) {
  const R = prep.recipe, chunks = [], all = [];
  for (const [ln, bins] of Object.entries(prep.lines)) {
    let full = [];
    bins.forEach((b, i) => { full = full.concat(i ? b[1].slice(1) : b[1]); });
    all.push(...full);
    const road = ee.Geometry.LineString(full).buffer(R.bg_inner, 5);
    for (let i = 0; i < bins.length; i += maxBins) {
      const fc = ee.FeatureCollection(bins.slice(i, i + maxBins).map((b) => ee.Feature(ee.Geometry.LineString(b[1]), { line: ln, ch_km: b[0] })));
      const corr = fc.map((f) => f.setGeometry(f.geometry().buffer(R.corr_half, 1)).set("zone", "corr"));
      const bg = fc.map((f) => f.setGeometry(f.geometry().buffer(R.bg_outer, 5).difference(road, 5)).set("zone", "bg"));
      chunks.push(corr.merge(bg));
    }
  }
  const aoi = ee.Geometry.MultiPoint(all).bounds().buffer(R.bg_outer + 200);
  const s1 = ee.ImageCollection("COPERNICUS/S1_GRD").filterBounds(aoi)
    .filterDate(months[0] + "-01", nextMonth(months[months.length - 1]) + "-01")
    .filter(ee.Filter.eq("instrumentMode", "IW"))
    .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VV"))
    .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VH"))
    .map((img) => {
      const cosT = img.select("angle").multiply(Math.PI / 180).cos();      // archive is in dB: back to linear, flatten for angle
      return ee.Image(ee.Image(10).pow(img.select(["VV", "VH"]).divide(10)).divide(cosT).rename(["VV_lin", "VH_lin"])
        .toFloat().copyProperties(img, ["system:time_start"]));
    });
  const empty1 = ee.Image.constant([0, 0]).rename(["VV_lin", "VH_lin"]).toFloat().updateMask(ee.Image(0));
  const cs = ee.ImageCollection("GOOGLE/CLOUD_SCORE_PLUS/V1/S2_HARMONIZED");
  // kind "s2sr": the 2019 surface-reflectance months a top-of-atmosphere project needs for its water screen (rows coll = SR)
  const coll = kind === "s2sr" ? "COPERNICUS/S2_SR_HARMONIZED" : (R.collection || "COPERNICUS/S2_SR_HARMONIZED");
  const s2 = ee.ImageCollection(coll).filterBounds(aoi)
    .filterDate(months[0] + "-01", nextMonth(months[months.length - 1]) + "-01")
    .linkCollection(cs, ["cs_cdf"])
    .filter(ee.Filter.listContains("system:band_names", "cs_cdf"))
    .map((img) => ee.Image(img.select(RAW).divide(10000).toFloat().updateMask(img.select("cs_cdf").gte(R.cloud_cdf))
      .copyProperties(img, ["system:time_start"])));
  const empty = ee.Image.constant([0, 0, 0, 0, 0, 0]).rename(RAW).toFloat().updateMask(ee.Image(0));
  const crs = "EPSG:" + prep.epsg;

  const jobs = [];
  for (const m of months) for (let k = 0; k < chunks.length; k++) jobs.push([m, k]);
  log(`Earth Engine (${kind === "s1" ? "Sentinel-1 radar" : kind === "s2sr" ? "Sentinel-2 surface reflectance for the water screen" : "Sentinel-2"}): ${months.length} months, ${jobs.length} requests`);
  const byMonth = {}, left = {}, ready = [], done = [];
  months.forEach((m) => { byMonth[m] = []; left[m] = chunks.length; });
  let finished = 0, next = 0, stopped = null, flushing = Promise.resolve();
  const flush = (all) => {
    if (!ready.length || (!all && ready.length < batch)) return flushing;
    const ms = ready.splice(0, ready.length), rows = [];
    ms.forEach((m) => { rows.push(...byMonth[m]); delete byMonth[m]; });
    if (kind === "s2sr") rows.forEach((r) => { r.coll = "SR"; });
    flushing = flushing.then(() => onBatch(toCsv(rows, kind === "s1" ? S1_COLS : kind === "s2sr" ? [...COLS, "coll"] : COLS), ms)).then(() => { done.push(...ms); });
    return flushing;
  };
  async function one([m, k]) {
    for (let a = 0; a < 5; a++) {
      try {
        const t0 = ee.Date(m + "-01");
        let img, reducer;
        if (kind === "s1") {
          const col = s1.filterDate(t0, t0.advance(1, "month")).merge(ee.ImageCollection([empty1]));
          const nobs = col.map((i) => i.select("VV_lin").mask().rename("n_obs")).sum().unmask(0).toFloat();
          img = col.mean().addBands(nobs); reducer = ee.Reducer.mean();
        } else {
          const col = s2.filterDate(t0, t0.advance(1, "month")).merge(ee.ImageCollection([empty]));
          const nobs = col.map((i) => i.select("B4").mask().rename("n_obs")).sum().unmask(0);
          img = indices(col.median()).addBands(nobs); reducer = ee.Reducer.median();
        }
        const fc = img.reduceRegions({ collection: chunks[k], reducer, scale: 10, crs, tileScale: 4 })
          .map((f) => f.setGeometry(null));
        const v = await evaluate(fc);
        for (const f of v.features) byMonth[m].push(Object.assign({}, f.properties, { month: m }));
        return;
      } catch (e) {
        if (a === 4 || stopped) throw new Error(`${m}: ${e.message}`);
        await new Promise((r) => setTimeout(r, (3000 * (a + 1)) + (/too many|quota|rate/i.test(e.message) ? 10000 : 0)));
      }
    }
  }
  async function lane() {
    while (next < jobs.length && !stopped) {
      const j = jobs[next++];
      try { await one(j); } catch (e) { stopped = stopped || e.message; return; }
      finished++;
      if (--left[j[0]] === 0) { ready.push(j[0]); flush(false); }
      progress(finished / jobs.length);
      if (finished % Math.max(1, Math.round(jobs.length / 10)) === 0) log(`  ${finished} / ${jobs.length}`);
    }
  }
  await Promise.all(Array.from({ length: Math.min(concurrency, jobs.length) }, lane));
  await flush(true);
  const failed = months.filter((m) => !done.includes(m));
  return { done, failed, error: stopped };
}
