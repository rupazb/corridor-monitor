"""
imagery.py - monthly Sentinel-2 summaries for every 100 m segment, from Google Earth Engine.

Same recipe as gee/01_chainage_timeseries.js used for NH-130CD:
  * COPERNICUS/S2_SR_HARMONIZED, Jan 2019 onwards, cloud-masked with Cloud Score+ (cs_cdf >= 0.60)
  * a median composite per calendar month
  * per segment: median of each index in the corridor (centreline +-30 m) and in a background ring
    150-400 m away with the whole road corridor removed
  * n_obs = number of clear looks per pixel that month (0 = no clear view, e.g. monsoon cloud)

Three ways to get the table, tried in this order by the app:
  1. cache     a table fetched earlier for exactly these segments (cache/<key>.csv.gz)
  2. live      the Earth Engine Python API (pip install earthengine-api, one-time sign-in)
  3. export    a CSV produced by the Code Editor script the app writes (gee_script), loaded by the user
"""
import datetime as dt
import gzip, hashlib, io, json, os, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import pandas as pd

START = "2019-01-01"
CORR_HALF = 30
BG_INNER, BG_OUTER = 150, 400
CLOUD_CDF = 0.60
COLS = ["line", "ch_km", "month", "zone", "n_obs", "NDVI", "UI", "BSI", "MNDWI", "VIS", "SWIRB"]
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(HERE, "cache")


def end_month(today=None):
    """First day of the current month: the last complete month is included."""
    t = today or dt.date.today()
    return dt.date(t.year, t.month, 1).isoformat()


def months_between(start, end):
    s = dt.date.fromisoformat(start); e = dt.date.fromisoformat(end)
    out = []
    y, m = s.year, s.month
    while (y, m) < (e.year, e.month):
        out.append("%04d-%02d" % (y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def cache_key(prep):
    h = hashlib.sha1()
    for name in sorted(prep["lines"]):
        for b in prep["lines"][name]:
            h.update(("%s|%.3f|" % (name, b["ch_km"])).encode())
            h.update(json.dumps([[round(x, 5), round(y, 5)] for x, y in b["ll"]]).encode())
    h.update(("%d|%d|%d|%.2f" % (CORR_HALF, BG_INNER, BG_OUTER, CLOUD_CDF)).encode())
    return h.hexdigest()[:16]


def cache_path(key):
    return os.path.join(CACHE, key + ".csv.gz")


def load_cache(key):
    p = cache_path(key)
    if not os.path.exists(p):
        return None
    return pd.read_csv(p)


def save_cache(key, df, meta=None):
    os.makedirs(CACHE, exist_ok=True)
    df = df[COLS].sort_values(["line", "ch_km", "month", "zone"])
    with gzip.open(cache_path(key), "wt", encoding="utf-8", newline="") as f:
        df.to_csv(f, index=False)
    if meta is not None:
        json.dump(meta, open(os.path.join(CACHE, key + ".json"), "w"), indent=1)


# --------------------------------------------------------------------------- Earth Engine (live)
def ee_status(project):
    """(installed, ready, message)"""
    try:
        import ee  # noqa
    except Exception:
        return False, False, "Earth Engine Python API is not installed (pip install earthengine-api)"
    try:
        ee.Initialize(project=project) if project else ee.Initialize()
        ee.Number(1).getInfo()
        return True, True, "connected to Earth Engine" + (" (project %s)" % project if project else "")
    except Exception as e:
        msg = str(e).splitlines()[0][:300]
        return True, False, "Earth Engine is installed but not signed in / no access: " + msg


def _index_image(img, ee):
    b = lambda n: img.select(n)
    nd = lambda a, c: a.subtract(c).divide(a.add(c))
    return ee.Image.cat([
        nd(b("B8"), b("B4")).rename("NDVI"),
        nd(b("B12"), b("B8")).rename("UI"),
        nd(b("B11").add(b("B4")), b("B8").add(b("B2"))).rename("BSI"),
        nd(b("B3"), b("B11")).rename("MNDWI"),
        b("B2").add(b("B3")).add(b("B4")).divide(3).rename("VIS"),
        b("B11").add(b("B12")).divide(2).rename("SWIRB"),
    ])


def _zones(prep, ee):
    """FeatureCollection of corridor + background zones for every segment of every line."""
    fcs = []
    for name, bins in prep["lines"].items():
        full = []
        for b in bins:
            full += b["ll"] if not full else b["ll"][1:]
        road = ee.Geometry.LineString(full).buffer(BG_INNER, 5)
        feats = [ee.Feature(ee.Geometry.LineString(b["ll"]), {"line": name, "ch_km": b["ch_km"]}) for b in bins]
        fc = ee.FeatureCollection(feats)
        corr = fc.map(lambda f: f.setGeometry(f.geometry().buffer(CORR_HALF, 1)).set("zone", "corr"))
        bg = fc.map(lambda f: f.setGeometry(f.geometry().buffer(BG_OUTER, 5).difference(road, 5)).set("zone", "bg"))
        fcs += [corr, bg]
    out = fcs[0]
    for f in fcs[1:]:
        out = out.merge(f)
    return out


def fetch_ee(prep, project, months=None, log=print, progress=None, threads=8, chunk=700):
    """Return a DataFrame with COLS for the requested months (default: Jan 2019 to last month)."""
    import ee
    ee.Initialize(project=project) if project else ee.Initialize()
    months = months or months_between(START, end_month())
    crs = "EPSG:%d" % prep["epsg"]
    zones_all = _zones(prep, ee)
    n_zones = sum(len(v) for v in prep["lines"].values()) * 2
    # zone chunks: split by line and segment ranges so each request stays small
    chunks = []
    for name, bins in prep["lines"].items():
        per = max(1, chunk // 2)
        for i in range(0, len(bins), per):
            lo, hi = bins[i]["ch_km"], bins[min(i + per, len(bins)) - 1]["ch_km"]
            chunks.append(zones_all.filter(ee.Filter.And(ee.Filter.eq("line", name),
                                                         ee.Filter.gte("ch_km", lo - 1e-6),
                                                         ee.Filter.lte("ch_km", hi + 1e-6))))
    allb = []
    for v in prep["lines"].values():
        for b in v:
            allb += b["ll"]
    allb = np.array(allb)
    pad = 0.006
    aoi = ee.Geometry.Rectangle([float(allb[:, 0].min() - pad), float(allb[:, 1].min() - pad),
                                 float(allb[:, 0].max() + pad), float(allb[:, 1].max() + pad)])
    raw = ["B2", "B3", "B4", "B8", "B11", "B12"]
    cs = ee.ImageCollection("GOOGLE/CLOUD_SCORE_PLUS/V1/S2_HARMONIZED")
    s2 = (ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED").filterBounds(aoi)
          .filterDate(months[0] + "-01", _next_month(months[-1]) + "-01")
          .linkCollection(cs, ["cs_cdf"])
          .map(lambda img: ee.Image(img.select(raw).divide(10000).toFloat()
                                    .updateMask(img.select("cs_cdf").gte(CLOUD_CDF))
                                    .copyProperties(img, ["system:time_start"]))))
    empty = ee.Image.constant([0, 0, 0, 0, 0, 0]).rename(raw).toFloat().updateMask(ee.Image(0))

    def month_image(m):
        t0 = ee.Date(m + "-01")
        col = s2.filterDate(t0, t0.advance(1, "month")).merge(ee.ImageCollection([empty]))
        nobs = col.map(lambda i: i.select("B4").mask().rename("n_obs")).sum().unmask(0)
        return _index_image(col.median(), ee).addBands(nobs).clip(aoi)

    jobs = [(m, k) for m in months for k in range(len(chunks))]
    done = [0]
    lock = threading.Lock()
    rows = []
    log("Earth Engine: %d months x %d zone groups (%d zones) = %d requests" % (len(months), len(chunks), n_zones, len(jobs)))

    def one(m, k, tries=4):
        for a in range(tries):
            try:
                fc = month_image(m).reduceRegions(collection=chunks[k], reducer=ee.Reducer.median(),
                                                  scale=10, crs=crs, tileScale=4)
                fc = fc.map(lambda f: f.setGeometry(None))
                info = fc.getInfo()
                out = []
                for f in info["features"]:
                    p = f["properties"]; p["month"] = m
                    out.append(p)
                return out
            except Exception as e:
                msg = str(e)
                if a == tries - 1:
                    raise RuntimeError("Earth Engine failed for %s: %s" % (m, msg[:300]))
                time.sleep(3 * (a + 1) + (10 if "Too many" in msg or "quota" in msg.lower() else 0))

    with ThreadPoolExecutor(max_workers=threads) as ex:
        futs = {ex.submit(one, m, k): (m, k) for m, k in jobs}
        for fu in as_completed(futs):
            rows += fu.result()
            with lock:
                done[0] += 1
                if progress:
                    progress(done[0] / len(jobs))
                if done[0] % max(1, len(jobs) // 20) == 0 or done[0] == len(jobs):
                    log("  imagery %d / %d requests" % (done[0], len(jobs)))
    df = pd.DataFrame(rows)
    for c in COLS:
        if c not in df.columns:
            df[c] = np.nan
    df["n_obs"] = df["n_obs"].fillna(0)
    return df[COLS]


def _next_month(m):
    y, mm = int(m[:4]), int(m[5:7])
    mm += 1
    if mm == 13:
        y, mm = y + 1, 1
    return "%04d-%02d" % (y, mm)


def thumbnails(prep, project, years, out_dir, log=print):
    """True-colour dry-season composites (Jan-Apr) of the road stretch for two years -> PNG files."""
    import urllib.request
    import ee
    ee.Initialize(project=project) if project else ee.Initialize()
    road = []
    for b in prep["lines"]["road"]:
        road += b["ll"] if not road else b["ll"][1:]
    region = ee.Geometry.LineString(road).buffer(900).bounds()
    cs = ee.ImageCollection("GOOGLE/CLOUD_SCORE_PLUS/V1/S2_HARMONIZED")
    files = {}
    for y in years:
        col = (ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED").filterBounds(region)
               .filterDate("%d-01-01" % y, "%d-05-01" % y).linkCollection(cs, ["cs_cdf"])
               .map(lambda i: i.updateMask(i.select("cs_cdf").gte(CLOUD_CDF))))
        img = col.median().select(["B4", "B3", "B2"]).divide(10000)
        url = img.getThumbURL({"region": region, "dimensions": 1400, "min": 0.02, "max": 0.28, "gamma": 1.1,
                               "format": "png"})
        p = os.path.join(out_dir, "dry_season_%d.png" % y)
        urllib.request.urlretrieve(url, p)
        files[y] = os.path.basename(p)
        log("  saved true-colour image, dry season %d" % y)
    bounds = region.coordinates().getInfo()[0]
    lo = [c[0] for c in bounds]; la = [c[1] for c in bounds]
    return files, [[min(la), min(lo)], [max(la), max(lo)]]


# --------------------------------------------------------------------------- export route (Code Editor)
def read_export_csvs(files):
    """files: list of (name, bytes). Accepts the app's own export or older per-line exports."""
    frames = []
    for name, data in files:
        if name.lower().endswith(".gz"):
            data = gzip.decompress(data)
        frames.append(pd.read_csv(io.BytesIO(data)))
    df = pd.concat(frames, ignore_index=True)
    missing = [c for c in ["line", "ch_km", "month", "zone", "n_obs", "NDVI", "UI", "BSI", "MNDWI"] if c not in df.columns]
    if missing:
        raise ValueError("the export is missing columns: " + ", ".join(missing))
    for c in ("VIS", "SWIRB"):
        if c not in df.columns:
            df[c] = np.nan
    df["line"] = df["line"].astype(str).map(_role)
    df["ch_km"] = df["ch_km"].astype(float).round(3)
    return df[COLS]


def _role(name):
    """Map line names from any export to road / ctrlL / ctrlR."""
    n = name.lower()
    if "ctrl" not in n and "control" not in n:
        return "road"
    if "ctrlr" in n or "offset_r" in n or "right" in n or n.endswith("_r") or "ctrl_r" in n:
        return "ctrlR"
    return "ctrlL"


def gee_script(prep, name):
    """Code Editor script (JavaScript) that exports the same table for these exact segments to Google Drive."""
    lines = {}
    for ln, bins in prep["lines"].items():
        lines[ln] = [[b["ch_km"], b["ll"]] for b in bins]
    data = json.dumps(lines, separators=(",", ":"))
    end = end_month()
    safe = "".join(ch if ch.isalnum() else "_" for ch in name)[:40] or "project"
    return """/**
 * Corridor Monitor - Earth Engine export for: %(name)s
 * Generated by the Corridor Monitor app on %(today)s for exactly the segments the app drew
 * (road + control lines 1.5 km either side, 100 m segments). Same recipe as the NH-130CD runs.
 *
 * HOW TO RUN (Earth Engine Code Editor, code.earthengine.google.com):
 *   1. Paste this whole script, click Run.
 *   2. Tasks tab -> RUN the task 'CM_%(safe)s' (about 30-90 min for 20 km).
 *   3. Download Google Drive / CorridorMonitor / CM_%(safe)s.csv
 *   4. In the app: 'Load an Earth Engine export' and pick that CSV. It is kept, so next time
 *      uploading the same alignment gives the results straight away.
 */
var START = '%(start)s', END = '%(end)s';
var CORR_HALF = %(corr)d, BG_INNER = %(bgi)d, BG_OUTER = %(bgo)d, CLOUD_CDF = %(cdf).2f;
var CRS = 'EPSG:%(epsg)d';
var LINES = %(data)s;

var RAW = ['B2', 'B3', 'B4', 'B8', 'B11', 'B12'];
function indices(r) {
  var b = function (n) { return r.select(n); };
  var nd = function (a, c) { return a.subtract(c).divide(a.add(c)); };
  return ee.Image.cat([
    nd(b('B8'), b('B4')).rename('NDVI'), nd(b('B12'), b('B8')).rename('UI'),
    nd(b('B11').add(b('B4')), b('B8').add(b('B2'))).rename('BSI'), nd(b('B3'), b('B11')).rename('MNDWI'),
    b('B2').add(b('B3')).add(b('B4')).divide(3).rename('VIS'), b('B11').add(b('B12')).divide(2).rename('SWIRB')]);
}
var zones = ee.FeatureCollection([]);
var all = [];
Object.keys(LINES).forEach(function (ln) {
  var full = [];
  LINES[ln].forEach(function (b, i) { full = full.concat(i ? b[1].slice(1) : b[1]); });
  var road = ee.Geometry.LineString(full).buffer(BG_INNER, 5);
  var fc = ee.FeatureCollection(LINES[ln].map(function (b) {
    return ee.Feature(ee.Geometry.LineString(b[1]), {line: ln, ch_km: b[0]});
  }));
  zones = zones.merge(fc.map(function (f) { return f.setGeometry(f.geometry().buffer(CORR_HALF, 1)).set('zone', 'corr'); }))
               .merge(fc.map(function (f) { return f.setGeometry(f.geometry().buffer(BG_OUTER, 5).difference(road, 5)).set('zone', 'bg'); }));
  all = all.concat(full);
  Map.addLayer(ee.Geometry.LineString(full), {color: ln === 'road' ? 'yellow' : 'cyan'}, ln);
});
var aoi = ee.Geometry.MultiPoint(all).bounds().buffer(BG_OUTER + 200);
var cs = ee.ImageCollection('GOOGLE/CLOUD_SCORE_PLUS/V1/S2_HARMONIZED');
var s2 = ee.ImageCollection('COPERNICUS/S2_SR_HARMONIZED').filterBounds(aoi).filterDate(START, END)
  .linkCollection(cs, ['cs_cdf'])
  .map(function (img) {
    return ee.Image(img.select(RAW).divide(10000).toFloat().updateMask(img.select('cs_cdf').gte(CLOUD_CDF))
      .copyProperties(img, ['system:time_start']));
  });
var empty = ee.Image.constant([0, 0, 0, 0, 0, 0]).rename(RAW).toFloat().updateMask(ee.Image(0));
var n = ee.Date(END).difference(ee.Date(START), 'month').round();
var table = ee.FeatureCollection(ee.List.sequence(0, n.subtract(1)).map(function (m) {
  var t0 = ee.Date(START).advance(m, 'month');
  var col = s2.filterDate(t0, t0.advance(1, 'month')).merge(ee.ImageCollection([empty]));
  var nobs = col.map(function (i) { return i.select('B4').mask().rename('n_obs'); }).sum().unmask(0);
  var img = indices(col.median()).addBands(nobs);
  return img.reduceRegions({collection: zones, reducer: ee.Reducer.median(), scale: 10, crs: CRS, tileScale: 4})
    .map(function (f) { return f.set('month', t0.format('YYYY-MM')).setGeometry(null); });
})).flatten();
Export.table.toDrive({collection: table, description: 'CM_%(safe)s', fileNamePrefix: 'CM_%(safe)s',
  folder: 'CorridorMonitor', fileFormat: 'CSV',
  selectors: ['line', 'ch_km', 'month', 'zone', 'n_obs', 'NDVI', 'UI', 'BSI', 'MNDWI', 'VIS', 'SWIRB']});
Map.centerObject(aoi, 12);
""" % {"name": name, "safe": safe, "today": dt.date.today().isoformat(), "start": START, "end": end,
       "corr": CORR_HALF, "bgi": BG_INNER, "bgo": BG_OUTER, "cdf": CLOUD_CDF, "epsg": prep["epsg"], "data": data}
