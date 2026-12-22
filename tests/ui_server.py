"""Test server for the UI harness: serves the site and answers the worker's commands with the real engine run natively.
Usage: python tests/ui_server.py PORT   (from the repository root)"""
import base64, json, os, sys, tempfile, traceback
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "py"))
import web_api  # noqa: E402

TMP = tempfile.mkdtemp(prefix="cm_ui_")


def _put(name, b64):
    p = os.path.join(TMP, "%d_%s" % (len(os.listdir(TMP)), "".join(c if c.isalnum() or c in "._-" else "_" for c in name)))
    open(p, "wb").write(base64.b64decode(b64))
    return p


class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=ROOT, **k)

    def log_message(self, *a):
        pass

    def do_POST(self):
        cmd = self.path.rsplit("/", 1)[-1]
        m = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        logs = []
        try:
            if cmd == "prepare":
                v = json.loads(web_api.prepare(_put(m["filename"], m["bytes"]), m["filename"], json.dumps(m.get("opts") or {})))
            elif cmd == "info":
                v = json.loads(web_api.engine_info())
            elif cmd == "script":
                v = web_api.gee_script(m["prepId"], m.get("name") or "")
            elif cmd == "structures":
                v = json.loads(web_api.set_structures(m["prepId"], m.get("text") or ""))
            elif cmd == "fixture_bridges":
                v = bridge_fixture()
            elif cmd == "months":
                v = json.loads(web_api.table_months([_put(t["name"], t["bytes"]) for t in m["tables"]]))
            elif cmd == "run":
                tabs = [_put(t["name"], t["bytes"]) for t in m["tables"]]
                rep = _put(m["reported"]["name"], m["reported"]["bytes"]) if m.get("reported") else None
                v = json.loads(web_api.run(m["prepId"], json.dumps(m.get("opts") or {}), tabs, reported_path=rep, log=logs.append))
            else:
                raise ValueError("unknown command " + cmd)
            body = {"ok": True, "value": v, "logs": logs}
        except Exception as e:
            lines = str(e).strip().split("\n")
            body = {"ok": False, "error": lines[-1] if lines else "error", "logs": logs, "trace": traceback.format_exc()}
        out = json.dumps(body).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out)))
        self.end_headers(); self.wfile.write(out)


def bridge_fixture():
    """For the example (NH-130CD km 40-60): OpenStreetMap answer with bridges on km 45-47 and 41.2-41.4 and a tunnel on
    km 50-51, and a Sentinel-1 export with a radar step on the bridges from Jun 2022 (test data, made up). On km 41.3 optical
    misses its bridge cut-off, so the stage there is read after radar (stage rule S2)."""
    import numpy as np, pandas as pd
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    t = json.load(open(os.path.join(root, "data", "tables.json")))
    key, info = next(iter(t.items()))
    aln = os.path.join(root, "examples", "nh130cd_test", "nh130cd_test20km.geojson")
    r = json.loads(web_api.prepare(aln, "a.geojson", json.dumps(info.get("options") or {})))
    prep = web_api.PREPS[r["prep_id"]]
    road = {round(b["ch_km"], 3): b["ll"] for b in prep["lines"]["road"]}
    span = lambda a, b: [{"lon": x, "lat": y} for ch in sorted(road) if a <= ch < b for x, y in road[ch]]
    osm = {"elements": [{"type": "way", "tags": {"highway": "trunk", "bridge": "yes"}, "geometry": span(45.0, 47.0)},
                        {"type": "way", "tags": {"highway": "trunk", "bridge": "yes"}, "geometry": span(41.2, 41.4)},
                        {"type": "way", "tags": {"highway": "trunk", "tunnel": "yes"}, "geometry": span(50.0, 51.0)}]}
    rng = np.random.default_rng(3); rows = []
    months = [f"{y}-{mm:02d}" for y in range(2019, 2027) for mm in range(1, 13)][:94]
    for ln, bins in prep["lines"].items():
        for b in bins:
            ch = round(b["ch_km"], 3)
            for mo in months:
                vv, bg = rng.normal(-8, 0.4), rng.normal(-9, 0.4)
                up = 6.0 if (ln == "road" and (45.0 <= ch < 47.0 or 41.2 <= ch < 41.4) and mo >= "2022-06") else 0.0
                rows.append((ln, ch, mo, "corr", 5, 10 ** ((vv + up) / 10), 10 ** ((vv + up - 7) / 10), prep["key"]))
                rows.append((ln, ch, mo, "bg", 5, 10 ** (bg / 10), 10 ** ((bg - 7) / 10), prep["key"]))
    csv = pd.DataFrame(rows, columns=["line", "ch_km", "month", "zone", "n_obs", "VV_lin", "VH_lin", "key"]).to_csv(index=False)
    return {"key": prep["key"], "osm": json.dumps(osm), "s1_csv": csv}


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8766), H).serve_forever()
