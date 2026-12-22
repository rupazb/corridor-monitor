"""
Browser entry points for Corridor Monitor (Pyodide). Same ALGEL-C engine as the thesis code:
alignment -> 100 m segments + control lines -> monthly Sentinel-2 table -> ALGEL-C -> result.
"""
import base64, io, json, uuid

import pandas as pd

PREPS = {}


def engine_info():
    from engine import algelc
    return json.dumps({"engine_version": algelc.ENGINE_VERSION, "method": algelc.METHOD_NAME, "settings": algelc.settings()})


def prepare(path, filename, opts_json):
    from engine import alignment, imagery
    opts = json.loads(opts_json)
    parts = alignment.read_alignment_bytes(filename, open(path, "rb").read())
    off = opts.get("offset_m")
    prep = alignment.prepare(parts, from_km=opts.get("from_km") or 0, to_km=opts.get("to_km") or None,
                             reverse=bool(opts.get("reverse")), ch0=opts.get("ch0"),
                             offset_m=float(off) if off not in (None, "") else 1500.0)
    prep["imagery"] = "TOA" if str(opts.get("imagery") or "SR").upper() == "TOA" else "SR"
    prep["key"] = imagery.cache_key(prep)
    pid = uuid.uuid4().hex[:10]
    PREPS[pid] = prep
    view = {k: prep[k] for k in ("total_km", "from_km", "to_km", "ch0", "n_bins", "offset_m", "notes", "warnings", "key", "epsg",
                                 "full_line_ll")}
    view["lines"] = {ln: [[b["ch_km"], b["ll"]] for b in bins] for ln, bins in prep["lines"].items()}
    rc = imagery.recipe(prep)
    view["imagery"] = prep["imagery"]
    view["months"] = imagery.months_between(rc["start"], imagery.end_month())
    view["screen_months"] = imagery.screen_months(prep)
    view["recipe"] = {"start": rc["start"], "collection": rc["collection"], "corr_half": imagery.CORR_HALF, "bg_inner": imagery.BG_INNER,
                      "bg_outer": imagery.BG_OUTER, "cloud_cdf": imagery.CLOUD_CDF}
    return json.dumps({"prep_id": pid, "prep": view})


def gee_script(prep_id, name):
    from engine import imagery
    return imagery.gee_script(PREPS[prep_id], name or "project")


def _restrict(df, prep):
    keys = {(ln, round(b["ch_km"], 3)) for ln, bins in prep["lines"].items() for b in bins}
    df = df.copy()
    df["ch_km"] = df["ch_km"].astype(float).round(3)
    return df[[(l, c) in keys for l, c in zip(df["line"], df["ch_km"])]]


def _split(paths):
    """(optical files, radar files) as (name, bytes) lists, told apart by their columns."""
    from engine import imagery
    opt, rad = [], []
    for p in paths:
        item = (p.rsplit("/", 1)[-1], open(p, "rb").read())
        (rad if imagery.is_radar_file(*item) else opt).append(item)
    return opt, rad


def _keys(df):
    return set(df["key"].dropna().astype(str)) - {"", "nan"} if "key" in df.columns else set()


def _file_segments(path):
    """Whether every row of a table file carries a project key, and the segments in it: {line: [km, ...]}. A file without
    keys can only be matched by km number, which another road can share, so the app asks before it saves one."""
    from engine import imagery
    df = pd.read_csv(io.BytesIO(open(path, "rb").read()), compression="gzip" if path.lower().endswith(".gz") else None,
                     usecols=lambda c: c in ("line", "ch_km", "key"))
    has_key = "key" in df.columns and not (df["key"].isna() | df["key"].astype(str).isin(["", "nan"])).any()
    seg = pd.DataFrame({"line": df["line"].astype(str).map(imagery._role), "ch_km": df["ch_km"].astype(float).round(3)}).dropna()
    return {"has_key": bool(has_key), "segments": {ln: sorted(g.unique().tolist()) for ln, g in seg.groupby("line")["ch_km"]}}


def table_months(paths):
    """Months present in table files (used to decide what still has to be fetched), their project keys if any, and per file
    (in the order given) whether it has a key and which segments it covers."""
    from engine import imagery
    opt, rad = _split(paths)
    out = {"months": [], "keys": [], "radar_months": []}
    if opt:
        df = imagery.read_export_csvs(opt)
        sr = df["coll"].astype(str).eq("SR") if "coll" in df.columns else pd.Series(False, index=df.index)
        out["months"] = sorted(df.loc[~sr, "month"].astype(str).unique().tolist()); out["keys"] = sorted(_keys(df))
        out["screen_months"] = sorted(df.loc[sr, "month"].astype(str).unique().tolist())
    if rad:
        r = imagery.read_radar_csvs(rad)
        out["radar_months"] = sorted(r["month"].unique().tolist()); out["keys"] = sorted(set(out["keys"]) | _keys(r))
    out["files"] = [_file_segments(p) for p in paths]              # after the reads above, which explain missing columns
    return json.dumps(out)


def set_structures(prep_id, overpass_text):
    """OpenStreetMap ways (Overpass JSON, 'out geom') -> bridge / tunnel share of every road segment, kept with the project."""
    from engine import structures, alignment
    prep = PREPS[prep_id]
    epsg = int(prep["epsg"]); zone, north = epsg % 100, epsg < 32700
    ways = structures.from_overpass(json.loads(overpass_text) if overpass_text else {})
    st = structures.segment_shares(prep["lines"]["road"], ways, lambda lon, lat: alignment.ll_to_utm(lon, lat, zone, north))
    prep["structures"] = st
    return json.dumps({"ways": len(ways), "structure_segments": int((st["mask"] == "structure").sum()),
                       "tunnel_segments": int((st["mask"] == "tunnel").sum()),
                       "mask": {"%.3f" % c: m for c, m in zip(st["ch_km"], st["mask"]) if m}})


def run(prep_id, opts_json, table_paths, reported_path=None, log=print, progress=None):
    from engine import imagery, algelc, report
    if prep_id not in PREPS:
        raise ValueError("the alignment is no longer loaded in the engine; open the project again")
    prep = PREPS[prep_id]
    opts = json.loads(opts_json)
    say = lambda m: log(str(m))
    step = (lambda f: progress(float(f))) if progress else (lambda f: None)
    opt_files, rad_files = _split(table_paths)
    if not opt_files:
        raise ValueError("no Sentinel-2 table was loaded (only radar); load the optical export too")
    df = imagery.read_export_csvs(opt_files)
    radar_df = None
    if rad_files:
        radar_df = imagery.read_radar_csvs(rad_files)
        rk = _keys(radar_df)
        if rk and rk != {prep["key"]}:
            raise ValueError("the radar table was made for a different alignment or different options (project key %s, this "
                             "project %s). Load the radar export made for this project." % (", ".join(sorted(rk)), prep["key"]))
        radar_df = _restrict(imagery.merge_duplicates(radar_df.drop(columns=["key"], errors="ignore")), prep)
        if radar_df.empty:
            say("radar table does not match this alignment; radar not used")
            radar_df = None
    if "key" in df.columns:
        keys = set(df["key"].dropna().astype(str)) - {"", "nan"}
        if keys and keys != {prep["key"]}:
            raise ValueError("the satellite table was made for a different alignment or different options (project key %s, "
                             "this project %s). Load the export made for this project." % (", ".join(sorted(keys)), prep["key"]))
        df = df.drop(columns=["key"])
    screen_df = None
    if "coll" in df.columns:                       # 2019 surface-reflectance rows of a TOA project: for the water screen only
        sr = df["coll"].astype(str).eq("SR")
        if sr.any() and prep.get("imagery") == "TOA":
            screen_df = _restrict(imagery.merge_duplicates(df[sr].drop(columns=["coll"])), prep)
        df = df[~sr].drop(columns=["coll"])
    df = imagery.merge_duplicates(df)
    df = _restrict(df, prep)
    if df.empty:
        raise ValueError("the satellite table does not match this alignment (different chainage, direction or control-line "
                         "distance from when it was made)")
    road_bins = df[df["line"] == "road"]["ch_km"].nunique()
    if road_bins < 0.5 * prep["n_bins"]:
        raise ValueError("the satellite table covers %d of %d road segments" % (road_bins, prep["n_bins"]))
    step(0.15)
    months = int(df["month"].nunique())
    say("ALGEL-C: %d months x %d segments" % (months, df.groupby(["line", "ch_km"]).ngroups))
    base_end = int(opts.get("base_end_year") or 2021)
    st = prep.get("structures") if opts.get("use_structures", True) else None
    if prep.get("imagery") == "TOA" and (screen_df is None or screen_df.empty):
        say("note: no 2019 surface-reflectance table, so the water screen is made on the top-of-atmosphere images "
            "(these over-flag water; load the _SR2019 export or fetch it to fix this)")
        screen_df = None
    P, bins, fa, info = algelc.analyse(df, base_end, log=say, radar=radar_df, structures=st,
                                       fallback=bool(opts.get("fallback", True)),
                                       screen_table=screen_df, screen_base_end=imagery.SCREEN_YEAR)
    if prep.get("imagery") == "TOA" and screen_df is None:
        info["screen"]["toa_without_sr"] = True
    step(0.9)
    rep = None
    if reported_path:
        rep = report.read_reported(reported_path.rsplit("/", 1)[-1], open(reported_path, "rb").read())
    result, files = report.build(prep, P, bins, fa, info, df,
                                 {"name": opts.get("name"), "packages": opts.get("packages"), "reported": rep,
                                  "base_end_year": base_end,
                                  "imagery_meta": {"source": opts.get("data_source") or "", "months": months, "imagery": prep.get("imagery", "SR"),
                                                   "radar_months": int(radar_df["month"].nunique()) if radar_df is not None else 0,
                                                   "osm_structures": st is not None},
                                  "min_flag_km": float(opts.get("min_flag_km") or 0.5)})
    result["prep"]["warnings"] = prep.get("warnings", [])
    result["files"] = sorted(files)
    files["result.json"] = json.dumps(result, default=report._js).encode()
    step(1.0)
    return json.dumps({"result": json.loads(files["result.json"]),
                       "files": {k: base64.b64encode(v).decode() for k, v in files.items()}}, default=report._js)
