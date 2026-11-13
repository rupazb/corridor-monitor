// Earth Engine in the browser: sign-in and the monthly Sentinel-2 table for the app's 100 m segments.
// Same recipe as the Code Editor export (py/engine/imagery.py, gee_script) used for the thesis runs.
/* global ee */
const RAW = ["B2", "B3", "B4", "B8", "B11", "B12"];
export const COLS = ["line", "ch_km", "month", "zone", "n_obs", "NDVI", "UI", "BSI", "MNDWI", "VIS", "SWIRB"];
let state = "off", onState = () => {}, project = "";

export function eeState() { return state; }
function set(s, msg) { state = s; onState(s, msg || ""); }

function initialize() {
  ee.initialize(null, null, () => set("ready"), (e) => set("error", String(e)), null, project || null);
}

export function eeSetup(clientId, proj, cb) {
  onState = cb; project = proj;
  if (!clientId || !window.ee) { set("off"); return; }
  set("checking");
  ee.data.authenticateViaOauth(clientId, initialize, (e) => set("error", String(e)), null, () => set("signin"));
}
export function eeSignIn(proj) {
  project = proj;
  if (state === "ready") { set("checking"); ee.reset(); }
  ee.data.authenticateViaPopup(initialize, (e) => set("error", String(e)));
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
// Returns CSV text with COLS, one row per segment, zone and month.
export async function fetchMonths(prep, months, { progress = () => {}, log = () => {}, concurrency = 6, maxBins = 400 } = {}) {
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
  const cs = ee.ImageCollection("GOOGLE/CLOUD_SCORE_PLUS/V1/S2_HARMONIZED");
  const s2 = ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED").filterBounds(aoi)
    .filterDate(months[0] + "-01", nextMonth(months[months.length - 1]) + "-01")
    .linkCollection(cs, ["cs_cdf"])
    .map((img) => ee.Image(img.select(RAW).divide(10000).toFloat().updateMask(img.select("cs_cdf").gte(R.cloud_cdf))
      .copyProperties(img, ["system:time_start"])));
  const empty = ee.Image.constant([0, 0, 0, 0, 0, 0]).rename(RAW).toFloat().updateMask(ee.Image(0));
  const crs = "EPSG:" + prep.epsg;

  const jobs = [];
  for (const m of months) for (let k = 0; k < chunks.length; k++) jobs.push([m, k]);
  log(`Earth Engine: ${months.length} months, ${jobs.length} requests`);
  const rows = [];
  let done = 0, next = 0;
  async function one([m, k]) {
    for (let a = 0; a < 5; a++) {
      try {
        const t0 = ee.Date(m + "-01");
        const col = s2.filterDate(t0, t0.advance(1, "month")).merge(ee.ImageCollection([empty]));
        const nobs = col.map((i) => i.select("B4").mask().rename("n_obs")).sum().unmask(0);
        const img = indices(col.median()).addBands(nobs);
        const fc = img.reduceRegions({ collection: chunks[k], reducer: ee.Reducer.median(), scale: 10, crs, tileScale: 4 })
          .map((f) => f.setGeometry(null));
        const v = await evaluate(fc);
        for (const f of v.features) rows.push(Object.assign({}, f.properties, { month: m }));
        return;
      } catch (e) {
        if (a === 4) throw new Error(`Earth Engine, ${m}: ${e.message}`);
        await new Promise((r) => setTimeout(r, (3000 * (a + 1)) + (/too many|quota|rate/i.test(e.message) ? 10000 : 0)));
      }
    }
  }
  async function lane() {
    while (next < jobs.length) {
      const j = jobs[next++];
      await one(j);
      done++;
      progress(done / jobs.length);
      if (done % Math.max(1, Math.round(jobs.length / 10)) === 0) log(`  ${done} / ${jobs.length}`);
    }
  }
  await Promise.all(Array.from({ length: Math.min(concurrency, jobs.length) }, lane));
  const cell = (v) => (v === null || v === undefined || (typeof v === "number" && !isFinite(v)) ? "" : String(v));
  return COLS.join(",") + "\n" + rows.map((r) => COLS.map((c) => cell(c === "n_obs" ? (r[c] ?? 0) : r[c])).join(",")).join("\n") + "\n";
}
