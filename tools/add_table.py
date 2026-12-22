"""
Publish a satellite table with the site, so anyone who uploads the same alignment (same options) gets results
without Earth Engine. Writes data/<key>.csv.gz and updates data/tables.json.

    python tools/add_table.py --alignment my_road.geojson --export CM_my_road.csv [more.csv ...] \
        [--from-km 0 --to-km 20 --ch0 40 --reverse --offset-m 1500] [--source "..."]

--export takes the CSV(s) written by the app's Earth Engine script, or a cache file (.csv.gz) from the desktop app.
Needs numpy and pandas.
"""
import argparse, gzip, hashlib, io, json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "py"))
import web_api  # noqa: E402
from engine import imagery  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--alignment", required=True)
    ap.add_argument("--export", nargs="+", required=True)
    ap.add_argument("--from-km", type=float, default=0.0)
    ap.add_argument("--to-km", type=float, default=None)
    ap.add_argument("--ch0", type=float, default=None)
    ap.add_argument("--reverse", action="store_true")
    ap.add_argument("--offset-m", type=float, default=1500.0)
    ap.add_argument("--source", default="Sentinel-2 monthly medians (Google Earth Engine)")
    a = ap.parse_args()
    opts = {"from_km": a.from_km, "to_km": a.to_km, "ch0": a.ch0, "reverse": a.reverse, "offset_m": a.offset_m}
    raw = open(a.alignment, "rb").read()
    r = json.loads(web_api.prepare(os.path.abspath(a.alignment), os.path.basename(a.alignment), json.dumps(opts)))
    key, prep = r["prep"]["key"], web_api.PREPS[r["prep_id"]]
    df = imagery.read_export_csvs([(f, open(f, "rb").read()) for f in a.export])
    if "key" in df.columns:
        keys = set(df["key"].dropna().astype(str)) - {"", "nan"}
        if keys and keys != {key}:
            sys.exit("the export was made for a different alignment or options (key %s, expected %s)" % (", ".join(sorted(keys)), key))
        df = df.drop(columns=["key"])
    else:
        print("note: the export has no project key; make sure it was made for this alignment and these options")
    df = imagery.merge_duplicates(df)
    df = web_api._restrict(df, prep)
    if df.empty:
        sys.exit("the export does not match this alignment and these options")
    os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
    rel = "data/%s.csv.gz" % key
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as g:
        g.write(df.to_csv(index=False).encode())
    open(os.path.join(ROOT, rel), "wb").write(buf.getvalue())
    idx_path = os.path.join(ROOT, "data", "tables.json")
    idx = json.load(open(idx_path)) if os.path.exists(idx_path) else {}
    idx[key] = {"file": rel, "months": sorted(df["month"].astype(str).unique().tolist()), "source": a.source,
                "alignment_sha1": hashlib.sha1(raw).hexdigest(), "options": opts}
    json.dump(idx, open(idx_path, "w"), indent=1)
    print("added", key, len(idx[key]["months"]), "months,", df.groupby(["line", "ch_km"]).ngroups, "segments")


if __name__ == "__main__":
    main()
