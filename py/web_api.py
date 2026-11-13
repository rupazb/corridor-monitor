"""
Browser entry points for Corridor Monitor (Pyodide). Same ALGEL-C engine as the thesis code:
alignment -> 100 m segments + control lines -> monthly Sentinel-2 table -> ALGEL-C -> result.
"""
import base64, json, uuid

PREPS = {}


def prepare(path, filename, opts_json):
    from engine import alignment, imagery
    opts = json.loads(opts_json)
    parts = alignment.read_alignment_bytes(filename, open(path, "rb").read())
    prep = alignment.prepare(parts, from_km=opts.get("from_km") or 0, to_km=opts.get("to_km") or None,
                             reverse=bool(opts.get("reverse")), ch0=opts.get("ch0"),
                             offset_m=float(opts.get("offset_m") or 1500))
    prep["key"] = imagery.cache_key(prep)
    pid = uuid.uuid4().hex[:10]
    PREPS[pid] = prep
    view = {k: prep[k] for k in ("total_km", "from_km", "to_km", "ch0", "n_bins", "offset_m", "notes", "key", "epsg",
                                 "full_line_ll")}
    view["lines"] = {ln: [[b["ch_km"], b["ll"]] for b in bins] for ln, bins in prep["lines"].items()}
    view["months"] = imagery.months_between(imagery.START, imagery.end_month())
    view["recipe"] = {"start": imagery.START, "corr_half": imagery.CORR_HALF, "bg_inner": imagery.BG_INNER,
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


def table_months(paths):
    """Months present in table files (used to decide what still has to be fetched)."""
    from engine import imagery
    df = imagery.read_export_csvs([(p.rsplit("/", 1)[-1], open(p, "rb").read()) for p in paths])
    return json.dumps(sorted(df["month"].astype(str).unique().tolist()))


def run(prep_id, opts_json, table_paths, reported_path=None, log=print, progress=None):
    from engine import imagery, algelc, report
    prep = PREPS[prep_id]
    opts = json.loads(opts_json)
    say = lambda m: log(str(m))
    step = (lambda f: progress(float(f))) if progress else (lambda f: None)
    df = imagery.read_export_csvs([(p.rsplit("/", 1)[-1], open(p, "rb").read()) for p in table_paths])
    df = df.drop_duplicates(["line", "ch_km", "month", "zone"], keep="last")
    df = _restrict(df, prep)
    if df.empty:
        raise ValueError("the satellite table does not match this alignment")
    road_bins = df[df["line"] == "road"]["ch_km"].nunique()
    if road_bins < 0.5 * prep["n_bins"]:
        raise ValueError("the satellite table covers %d of %d road segments" % (road_bins, prep["n_bins"]))
    step(0.15)
    months = int(df["month"].nunique())
    say("ALGEL-C: %d months x %d segments" % (months, df.groupby(["line", "ch_km"]).ngroups))
    base_end = int(opts.get("base_end_year") or 2021)
    P, bins, fa, info = algelc.analyse(df, base_end, log=say)
    step(0.9)
    rep = None
    if reported_path:
        rep = report.read_reported(reported_path.rsplit("/", 1)[-1], open(reported_path, "rb").read())
    result, files = report.build(prep, P, bins, fa, info, df,
                                 {"name": opts.get("name"), "packages": opts.get("packages"), "reported": rep,
                                  "base_end_year": base_end,
                                  "imagery_meta": {"source": opts.get("data_source") or "", "months": months},
                                  "min_flag_km": float(opts.get("min_flag_km") or 0.5)})
    result["files"] = sorted(files) + ["result.json"]
    files["result.json"] = json.dumps(result, default=report._js).encode()
    step(1.0)
    return json.dumps({"result": json.loads(files["result.json"]),
                       "files": {k: base64.b64encode(v).decode() for k, v in files.items()}}, default=report._js)
