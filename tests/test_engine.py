"""Engine tests (run natively; the browser runs the same Python in Pyodide).

    pip install numpy pandas scikit-learn pytest openpyxl
    python -m pytest tests -q
"""
import io, json, os, sys

import numpy as np
import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "py"))
import web_api  # noqa: E402
from engine import algelc, alignment, imagery, report  # noqa: E402

TABLE = os.path.join(ROOT, "data", "2b5039aefcedc60a.csv.gz")
ALN = os.path.join(ROOT, "examples", "nh130cd_test", "nh130cd_test20km.geojson")
OPTS = {"from_km": 0, "to_km": None, "ch0": 40, "reverse": False, "offset_m": 1500}


@pytest.fixture(scope="module")
def table():
    df = imagery.read_export_csvs([("t.csv.gz", open(TABLE, "rb").read())])
    return df.drop_duplicates(["line", "ch_km", "month", "zone"], keep="last")


def _run(tmp_path, rep_text=None, base_end=2021, opts=OPTS):
    r = json.loads(web_api.prepare(ALN, os.path.basename(ALN), json.dumps(opts)))
    rp = None
    if rep_text is not None:
        rp = str(tmp_path / "rep.csv"); open(rp, "w").write(rep_text)
    out = json.loads(web_api.run(r["prep_id"], json.dumps({"name": "t", "base_end_year": base_end}), [TABLE], reported_path=rp,
                                 log=lambda m: None))
    return r, out


# ------------------------------------------------------------------ golden numbers (NH-130CD km 40-60, published table)
def test_golden_nh130cd(tmp_path):
    r, out = _run(tmp_path)
    assert r["prep"]["key"] == "2b5039aefcedc60a"                    # the published table belongs to this alignment
    res = out["result"]; h = res["headline"]; q = res["quality"]
    assert res["engine_version"] == algelc.ENGINE_VERSION
    assert h["road_flagged_%"] == pytest.approx(95.5, abs=0.6)
    assert h["controls_flagged_%"] == pytest.approx([0.0, 1.1], abs=0.6)
    assert q["heldout_false_alarm_%"] <= 6.5
    assert h["works_start"] == "2023-02"
    assert res["summary"]["road"]["shares"]["2025"]["SURFACED"] == pytest.approx(91.5, abs=1.0)
    assert q["phase_delta"] == pytest.approx(0.0235, abs=0.003)     # thesis: NH-130CD delta 0.023
    assert q["model_trained"] and not q["warnings"]
    assert {"method_and_quality.json", "progress_by_chainage.csv", "segments_with_phase.geojson", "summary.csv"} <= set(out["files"])


def test_deterministic(tmp_path):
    _, a = _run(tmp_path)
    _, b = _run(tmp_path)
    assert a["result"]["summary"] == b["result"]["summary"]


# ------------------------------------------------------------------ the faster steps equal straightforward loops
def test_gi_star_matches_loop(table):
    c = algelc.contrasts(table[table["line"] == "road"])
    _, _, _, z = algelc.threshold_run(c, 2021)
    t = algelc.season_table(z).reset_index(drop=True)
    g = algelc.gi_star_1d(t, ["VEG"])
    sub = t[t["year"] == 2024].sort_values("ch_km")
    x = sub["VEG"].values; pos = np.round((sub["ch_km"].values - sub["ch_km"].min()) * 10).astype(int)
    n = len(x); xb = x.mean(); s = np.sqrt(max((x ** 2).mean() - xb ** 2, 0)) + 1e-9
    ref = []
    for i in range(n):
        w = np.abs(pos - pos[i]) <= 2; sw = w.sum()
        ref.append((x[w].sum() - xb * sw) / (s * np.sqrt(max((n * sw - sw ** 2) / max(n - 1, 1), 1e-9))))
    assert np.allclose(g.loc[sub.index, "GI_VEG"].values, ref)


def test_onset_is_first_run_of_three():
    keys = [("a", 1)] * 6 + [("b", 1)] * 4
    months = ["m%d" % i for i in range(10)]
    flags = [1, 1, 0, 1, 1, 1, 1, 1, 0, 1]
    out = algelc._first_run_start(keys, months, flags, 3)
    assert out == {("a", 1): "m3"}                                   # b never has three in a row


# ------------------------------------------------------------------ baseline
def test_baseline_limits(table):
    with pytest.raises(algelc.MethodError, match="2019 or later"):
        algelc.analyse(table, 2018, log=lambda m: None)
    with pytest.raises(algelc.MethodError, match="at least 2 years"):
        algelc.analyse(table, 2019, log=lambda m: None)
    with pytest.raises(algelc.MethodError, match="before the last year"):
        algelc.analyse(table, 2026, log=lambda m: None)


def test_baseline_overlapping_works_is_warned(table):
    _, _, _, ok = algelc.analyse(table, 2021, log=lambda m: None)
    _, _, _, bad = algelc.analyse(table, 2024, log=lambda m: None)
    assert ok["baseline_warnings"] == []
    assert any(w["year"] == 2024 for w in bad["baseline_warnings"])


def test_no_works_means_no_model_not_no_construction(table):
    nw = table[table["line"] == "ctrlL"].copy(); nw["line"] = "road"
    nw = pd.concat([nw, table[table["line"] == "ctrlR"]], ignore_index=True)
    P, bins, fa, info = algelc.analyse(nw, 2021, log=lambda m: None, fallback=False)
    assert not info["trained"] and "does not mean nothing was built" in info["note"]
    assert P.loc[P["after_baseline"] & (P["line"] == "road"), "reached_phase"].isna().all()


def test_fallback_model_from_other_sites_does_not_invent_works(table):
    """No works anywhere: the borrowed model may run (labelled weak evidence) but, with the site cut-off, the 'road' must
    stay at the control level."""
    nw = table[table["line"] == "ctrlL"].copy(); nw["line"] = "road"
    nw = pd.concat([nw, table[table["line"] == "ctrlR"]], ignore_index=True)
    P, bins, fa, info = algelc.analyse(nw, 2021, log=lambda m: None)
    assert info["trained"] and info.get("fallback") and info["note"].startswith("WEAK EVIDENCE")
    post = P[P["after_baseline"] & (P["line"] == "road")]
    assert 100 * post.groupby("ch_km")["change"].max().fillna(0).mean() <= 10
    # without any control line the borrowed model is not used at all
    P2, _, _, info2 = algelc.analyse(nw[nw["line"] == "road"], 2021, log=lambda m: None)
    assert not info2["trained"] and "no algel-c result" in info2["note"].lower()


# ------------------------------------------------------------------ water screen
def test_water_screen_drops_wet_control_segments(table):
    t = table.copy()
    wet = (t["line"] == "ctrlL") & (t["ch_km"] < 45) & (t["zone"] == "corr")
    t.loc[wet, "MNDWI"] = 0.3                                        # make km 40-45 of the left line a river
    out, info, _ = algelc.screen_controls(t, 2021)
    assert info["lines"]["ctrlL"]["dropped"] == 50 and info["lines"]["ctrlL"]["used"]
    assert out[(out["line"] == "ctrlL") & (out["ch_km"] < 45)].empty
    t.loc[(t["line"] == "ctrlR") & (t["zone"] == "corr"), "MNDWI"] = 0.3   # the whole right line is water
    _, info2, _ = algelc.screen_controls(t, 2021)
    assert not info2["lines"]["ctrlR"]["used"]


# ------------------------------------------------------------------ reported progress
@pytest.mark.parametrize("text,rank", [
    ("Earthwork completed", 2), ("GSB completed", 2), ("Embankment complete", 2), ("Land acquisition completed", None),
    ("Site mobilisation", None), ("Surfaced", 3), ("DBM laid", 3), ("Clearing and grubbing", 1), ("Not started", 0),
    ("Work in progress", None), ("Structures (culverts) - concrete", None), ("WMM done", 2), ("70% physical progress", None),
    ("Subgrade 80%", 1), ("BC pending", 2), ("completed", 3), ("Opened to traffic", 3), ("PQC in progress", 2),
    ("Forest clearance obtained", None), ("nil", 0)])
def test_stage_reading(text, rank):
    assert report.stage_rank(text) == rank


def test_report_rows_outside_chainage_are_reported(tmp_path):
    _, out = _run(tmp_path, "from_km,to_km,stage,report_date\n0,10,surfaced,2025-06-30\n45,50,surfaced,2025-06-30\n")
    res = out["result"]
    assert len(res["reported"]) == 1
    assert any("outside the monitored chainage" in n for n in res["report_notes"])


def test_report_older_than_first_season_is_skipped(tmp_path):
    _, out = _run(tmp_path, "from_km,to_km,stage,report_date\n45,50,surfaced,2021-06-30\n")
    assert out["result"]["reported"] == [] and any("before the first season" in n for n in out["result"]["report_notes"])


def test_findings_are_graded(tmp_path):
    _, out = _run(tmp_path, "from_km,to_km,stage,report_date\n40,46,surfaced,2024-06-30\n")
    grades = {f["grade"] for f in out["result"]["findings"]}
    assert grades <= {"no_works_seen", "phase_behind"} and grades


def test_excel_report(tmp_path):
    pytest.importorskip("openpyxl")
    p = tmp_path / "rep.xlsx"
    pd.DataFrame({"from_km": [45], "to_km": [50], "stage": ["surfaced"], "report_date": ["2025-06-30"]}).to_excel(p, index=False)
    rep, unknown = report.read_reported("rep.xlsx", p.read_bytes())
    assert int(rep["rank"].iloc[0]) == 3 and unknown == []


# ------------------------------------------------------------------ alignment
def _fc(geoms):
    return json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": g} for g in geoms]}).encode()


def _line(lon0, lat0, km, n=20):
    return [[lon0 + km * i / n / 108.6, lat0] for i in range(n + 1)]


def test_polygon_and_points_are_explained():
    with pytest.raises(alignment.AlignmentError, match="polygons"):
        alignment.read_alignment_bytes("a.geojson", _fc([{"type": "Polygon", "coordinates": [[[77, 12], [77.1, 12], [77.1, 12.1], [77, 12]]]}]))
    with pytest.raises(alignment.AlignmentError, match="points"):
        alignment.read_alignment_bytes("a.geojson", _fc([{"type": "Point", "coordinates": [77, 12]}]))


def test_swapped_coordinates_are_caught():
    with pytest.raises(alignment.AlignmentError, match="wrong order"):
        alignment.read_alignment_bytes("a.geojson", _fc([{"type": "LineString", "coordinates": [[y, x] for x, y in _line(77.5, 12.9, 10)]}]))


def test_left_out_part_is_warned():
    parts = alignment.read_alignment_bytes("a.geojson", _fc([{"type": "LineString", "coordinates": _line(77.5, 12.9, 10)},
                                                              {"type": "LineString", "coordinates": _line(77.5 + 13 / 108.6, 12.9, 10)}]))
    prep = alignment.prepare(parts)
    assert any("NOT analysed" in w for w in prep["warnings"])


def test_control_line_distance_limits():
    parts = [[tuple(p) for p in _line(77.5, 12.9, 10)]]
    for bad in (0, 200, 9000):
        with pytest.raises(alignment.AlignmentError, match="500-5000"):
            alignment.prepare(parts, offset_m=bad)


# ------------------------------------------------------------------ satellite tables
def test_export_for_another_project_is_refused(tmp_path):
    r = json.loads(web_api.prepare(ALN, os.path.basename(ALN), json.dumps(OPTS)))
    df = pd.read_csv(TABLE); df["key"] = "0000000000000000"
    p = tmp_path / "other.csv"; df.to_csv(p, index=False)
    with pytest.raises(ValueError, match="different alignment"):
        web_api.run(r["prep_id"], json.dumps({"base_end_year": 2021}), [str(p)], log=lambda m: None)


def test_files_without_a_key_are_named(tmp_path):
    """The app asks before it saves a file that has no project key, so the engine must say which files those are."""
    df = pd.read_csv(TABLE); road = df[df["line"] == "road"]
    paths = {n: str(tmp_path / n) for n in ("keyed.csv", "part_keyed.csv", "empty_key.csv", "old_road.csv", "s1.csv")}
    road.assign(key="2b5039aefcedc60a").to_csv(paths["keyed.csv"], index=False)
    road.assign(key=["2b5039aefcedc60a"] + [None] * (len(road) - 1)).to_csv(paths["part_keyed.csv"], index=False)
    road.assign(key=None).to_csv(paths["empty_key.csv"], index=False)
    road.assign(line="NH_ctrl_right").to_csv(paths["old_road.csv"], index=False)         # older exports: one file per line, own names
    pd.DataFrame({"line": "road", "ch_km": [40.0, 40.1], "month": "2020-01", "zone": "corr", "n_obs": 3, "VV_lin": 0.1,
                  "VH_lin": 0.02}).to_csv(paths["s1.csv"], index=False)
    tm = json.loads(web_api.table_months([TABLE, *paths.values()]))
    assert [f["has_key"] for f in tm["files"]] == [False, True, False, False, False, False]
    assert tm["keys"] == ["2b5039aefcedc60a"]                          # one keyed file does not vouch for the others
    assert set(tm["files"][0]["segments"]) == {"road", "ctrlL", "ctrlR"}
    ch = tm["files"][1]["segments"]["road"]
    assert len(ch) == 200 and ch[0] == 40.0 and ch[-1] == 59.9
    assert list(tm["files"][4]["segments"]) == ["ctrlR"] and tm["files"][5]["segments"] == {"road": [40.0, 40.1]}


def test_export_script_carries_the_key():
    r = json.loads(web_api.prepare(ALN, os.path.basename(ALN), json.dumps(OPTS)))
    js = web_api.gee_script(r["prep_id"], "t")
    assert r["prep"]["key"] in js and "'key'" in js and "1500 m either side" in js


def test_merge_duplicates_is_order_independent():
    """Pieces of a split export both report the join segment; the result must not depend on file order."""
    import itertools
    from engine import imagery
    base = dict(line="road", month="2020-01", zone="corr")
    a = pd.DataFrame([dict(base, ch_km=1.0, n_obs=4, NDVI=0.2, UI=0.1, BSI=0.0, MNDWI=-0.3),
                      dict(base, ch_km=1.1, n_obs=4, NDVI=0.5, UI=0.0, BSI=0.0, MNDWI=-0.2)])
    b = pd.DataFrame([dict(base, ch_km=1.1, n_obs=6, NDVI=0.3, UI=0.2, BSI=0.1, MNDWI=-0.4),
                      dict(base, ch_km=1.2, n_obs=5, NDVI=0.4, UI=0.1, BSI=0.0, MNDWI=-0.1)])
    outs = []
    for x, y in itertools.permutations([a, b]):
        m = imagery.merge_duplicates(pd.concat([x, y], ignore_index=True)).sort_values("ch_km").reset_index(drop=True)
        outs.append(m)
    pd.testing.assert_frame_equal(outs[0], outs[1])
    j = outs[0][outs[0].ch_km == 1.1].iloc[0]
    assert len(outs[0]) == 3 and j.n_obs == 6 and abs(j.NDVI - 0.4) < 1e-12 and abs(j.MNDWI + 0.3) < 1e-12


# ------------------------------------------------------------------ bridges, tunnels (OpenStreetMap) and radar
def _straight_bins(n=10):
    """n road segments of 100 m along a line due east at the equator (1 deg lon ~ 111.32 km)."""
    d = 0.1 / 111.32
    return [{"ch_km": round(i / 10, 3), "ll": [[i * d, 0.0], [(i + 1) * d, 0.0]]} for i in range(n)]


def test_osm_structure_shares():
    from engine import structures
    d = 0.1 / 111.32
    to_xy = lambda lon, lat: (np.asarray(lon) * 111320.0, np.asarray(lat) * 110574.0)
    ways = [{"tags": {"highway": "motorway", "bridge": "viaduct"}, "ll": [[2.0 * d, 0.00005], [3.5 * d, 0.00005]]},   # ~5.5 m off
            {"tags": {"highway": "primary", "bridge": "yes"}, "ll": [[6.5 * d, -0.002], [6.5 * d, 0.002]]},           # crosses
            {"tags": {"railway": "rail", "tunnel": "yes"}, "ll": [[8.0 * d, 0.0], [9.0 * d, 0.0]]}]
    st = structures.segment_shares(_straight_bins(), ways, to_xy).set_index("ch_km")
    # the bridge runs km 0.20-0.35; "within 25 m" also reaches 25 m past each end (km 0.175-0.375)
    assert st.loc[0.2, "bridge"] == pytest.approx(1.0) and st.loc[0.3, "bridge"] == pytest.approx(0.75, abs=0.06)
    assert st.loc[0.1, "bridge"] == pytest.approx(0.25, abs=0.06) and st.loc[0.4, "bridge"] == 0.0
    assert st.loc[0.2, "mask"] == "structure" and st.loc[0.3, "mask"] == "structure" and st.loc[0.4, "mask"] == ""
    assert st.loc[0.6, "bridge"] == 0.0                         # a flyover crossing the road is not the road's bridge
    assert st.loc[0.8, "mask"] == "tunnel"
    assert structures.kind_of({"tunnel": "culvert"}) is None    # a culvert under the road is not a tunnel of the road


def _s1_table(step_db=6.0, seed=1):
    """synthetic Sentinel-1 table: 2019-2026, road segments km 0.2-0.4 jump by step_db in VV after 2021."""
    rng = np.random.default_rng(seed)
    rows = []
    months = [f"{y}-{m:02d}" for y in range(2019, 2027) for m in range(1, 13)][:94]
    for line, n in (("road", 10), ("ctrlL", 40), ("ctrlR", 40)):
        for i in range(n):
            ch = round(i / 10, 3)
            for mo in months:
                vv, vh = rng.normal(-8, 0.4), rng.normal(-15, 0.4)
                up = step_db if (line == "road" and 0.2 <= ch <= 0.4 and mo >= "2022-01") else 0.0   # corridor only
                rows.append((line, ch, mo, "corr", 5, 10 ** ((vv + up) / 10), 10 ** ((vh + up) / 10)))
                rows.append((line, ch, mo, "bg", 5, 10 ** ((vv - 1) / 10), 10 ** ((vh - 1) / 10)))
    return pd.DataFrame(rows, columns=["line", "ch_km", "month", "zone", "n_obs", "VV_lin", "VH_lin"])


def test_radar_evidence_and_cutoff():
    from engine import radar
    S, R = radar.evidence(_s1_table(), 2021)
    zr = radar.cutoff(S[S.line.str.startswith("ctrl")]["radar_evidence"])
    road = S[S.line == "road"].set_index("ch_km")["radar_evidence"]
    assert 100 * (S[S.line.str.startswith("ctrl")]["radar_evidence"] > zr).mean() <= radar.BUDGET
    assert (road.loc[[0.2, 0.3, 0.4]] > zr).all() and not (road.drop([0.2, 0.3, 0.4]) > zr).any()
    assert radar.onset(R, "road", 0.3, zr) == "2022-01" and radar.season_of("2022-01") == 2022 and radar.season_of("2022-07") == 2023
    short = _s1_table()[lambda d: d.month >= "2021-08"]                       # 5 baseline months: no radar evidence
    S2, _ = radar.evidence(short, 2021)
    assert S2["radar_evidence"].isna().all() and radar.cutoff(S2["radar_evidence"]) is None


def test_structures_and_radar_end_to_end(tmp_path):
    """Plumbing through web_api: OSM bridge on km 45-47 of the example, radar table with a step there, tunnel on km 50-51."""
    r = json.loads(web_api.prepare(ALN, os.path.basename(ALN), json.dumps(OPTS)))
    pid, prep = r["prep_id"], web_api.PREPS[r["prep_id"]]
    road = {round(b["ch_km"], 3): b["ll"] for b in prep["lines"]["road"]}
    span = lambda a, b: [pt for ch in sorted(road) if a <= ch < b for pt in road[ch]]
    osm = {"elements": [{"type": "way", "tags": {"highway": "trunk", "bridge": "yes"}, "geometry": [{"lon": x, "lat": y} for x, y in span(45.0, 47.0)]},
                        {"type": "way", "tags": {"highway": "trunk", "bridge": "yes"}, "geometry": [{"lon": x, "lat": y} for x, y in span(41.2, 41.4)]},
                        {"type": "way", "tags": {"highway": "trunk", "tunnel": "yes"}, "geometry": [{"lon": x, "lat": y} for x, y in span(50.0, 51.0)]}]}
    s = json.loads(web_api.set_structures(pid, json.dumps(osm)))
    assert s["structure_segments"] >= 19 and s["tunnel_segments"] >= 9
    rng = np.random.default_rng(3); rows = []
    months = [f"{y}-{m:02d}" for y in range(2019, 2027) for m in range(1, 13)][:94]
    for ln, bins in prep["lines"].items():
        for b in bins:
            ch = round(b["ch_km"], 3)
            for mo in months:
                vv = rng.normal(-8, 0.4); bgv = rng.normal(-9, 0.4)
                up = 6.0 if (ln == "road" and (45.0 <= ch < 47.0 or 41.2 <= ch < 41.4) and mo >= "2022-06") else 0.0   # corridor only
                rows.append((ln, ch, mo, "corr", 5, 10 ** ((vv + up) / 10), 10 ** ((vv + up - 7) / 10), prep["key"]))
                rows.append((ln, ch, mo, "bg", 5, 10 ** (bgv / 10), 10 ** ((bgv - 7) / 10), prep["key"]))
    rp = str(tmp_path / "s1.csv")
    pd.DataFrame(rows, columns=["line", "ch_km", "month", "zone", "n_obs", "VV_lin", "VH_lin", "key"]).to_csv(rp, index=False)
    tm = json.loads(web_api.table_months([TABLE, rp]))
    assert tm["radar_months"][0] == "2019-01" and tm["keys"] == [prep["key"]]
    out = json.loads(web_api.run(pid, json.dumps({"name": "t", "base_end_year": 2021}), [TABLE, rp], log=lambda m: None))
    res = out["result"]; q = res["quality"]; rd = res["summary"]["road"]
    assert q["structures"]["radar"] == "used" and rd["structure_segments"] == s["structure_segments"]
    assert rd["not_observable_segments"] == s["tunnel_segments"]
    tun = [b for b in res["geo"]["road"] if b["m"] == "tunnel"]
    assert tun and all(v is None for b in tun for v in b["s"].values())      # tunnel: no phase
    br = [b for b in res["geo"]["road"] if b["m"] == "structure"]
    assert sum(1 for b in br if b["rad"] == 2023) >= 15                       # radar onset Jun 2022 -> dry season 2023
    assert any("bridge or viaduct" in c for c in q["cautions"]) and any("tunnel" in c for c in q["cautions"])
    csv = pd.read_csv(io.BytesIO(__import__("base64").b64decode(out["files"]["progress_by_chainage.csv"])))
    assert {"osm_structure", "works_seen_by", "works_seen", "stage_read_from"} <= set(csv.columns)
    assert set(csv["stage_read_from"].dropna()) <= {"optical", "optical after radar"}
    assert all(isinstance(b["rs"], bool) for b in res["geo"]["road"])
    rs = [b for b in res["geo"]["road"] if b["rs"]]                         # km 41.3: optical misses, radar finds -> stage read
    assert rs and all(b["m"] == "structure" and b["rad"] == 2023 for b in rs)
    assert all(b["s"][max(b["s"])] not in (None, "NO CHANGE") for b in rs)
    assert set(csv.loc[(csv.line == "road") & csv.ch_km.round(3).isin([b["ch"] for b in rs]), "stage_read_from"].dropna()) == {"optical after radar"}
    assert "stage_after_radar_segments" in q["structures"]


def test_bridge_stage_after_radar():
    """Stage rule S2: on a bridge segment radar flags but optical does not, the stage comes from ALGEL-C's own flags from
    the radar season on. Nothing else changes."""
    rows = []
    for ch in (0.2, 0.3, 0.4, 0.5, 0.6):
        for y in range(2019, 2027):
            raw = int(y >= 2022)
            chg = int(ch == 0.3 and y >= 2023)                                  # 0.3: optical passes its cut-off
            rows.append(("road", ch, y, raw, chg))
    rows += [("ctrlL", 0.2, y, 1, 0) for y in range(2019, 2027)]
    res = pd.DataFrame(rows, columns=["line", "ch_km", "year", "change_raw", "change"])
    st = pd.DataFrame({"line": "road", "ch_km": [0.2, 0.3, 0.4, 0.5, 0.6],
                       "mask": ["structure", "structure", "structure", "", "structure"],
                       "radar_flag": [True, True, True, False, False], "radar_season": [2023, 2023, 2027, None, None]})
    sf, segs = algelc.stage_flags(res, st, {"radar": "used"})
    got = res.assign(sf=sf).set_index(["line", "ch_km", "year"])["sf"].sort_index()
    assert [got[("road", 0.2, y)] for y in (2021, 2022, 2023, 2026)] == [0, 0, 1, 1]   # from the radar season on, not before
    assert (got.loc[("road", 0.3)].values == res[res.ch_km.eq(0.3) & res.line.eq("road")]["change"].values).all()  # optical passes: unchanged
    assert got.loc[("road", 0.4)].sum() == 0                                  # radar season after the last season
    assert got.loc[("road", 0.5)].sum() == 0 and got.loc[("road", 0.6)].sum() == 0   # not radar-flagged
    assert got.loc[("ctrlL", 0.2)].sum() == 0 and segs == [0.2]
    sf0, segs0 = algelc.stage_flags(res, st, {"radar": "no radar table"})     # no radar: nothing changes
    assert (sf0 == res["change"].values).all() and segs0 == []


# ------------------------------------------------------------------ top-of-atmosphere projects (works before 2021)
def test_toa_project_screens_water_on_2019_surface_reflectance(tmp_path):
    r = json.loads(web_api.prepare(ALN, os.path.basename(ALN), json.dumps(dict(OPTS, imagery="TOA"))))
    sr = json.loads(web_api.prepare(ALN, os.path.basename(ALN), json.dumps(OPTS)))
    assert r["prep"]["key"] != sr["prep"]["key"] and r["prep"]["months"][0] == "2016-01" and len(r["prep"]["screen_months"]) == 12
    js = web_api.gee_script(r["prep_id"], "toa test")
    assert "COPERNICUS/S2_HARMONIZED" in js and "CM_toa_test_SR2019" in js and "'2016-01-01'" in js
    assert "SR2019" not in web_api.gee_script(sr["prep_id"], "sr test")
    key = r["prep"]["key"]
    t = pd.read_csv(TABLE)
    t["key"] = key
    toa = t.copy()
    toa.loc[(toa["line"].str.contains("ctrlR")) & (toa["zone"] == "corr") & (toa["month"] < "2020"), "MNDWI"] = 0.3   # TOA "sees water"
    scr = t[t["month"].str.startswith("2019")].copy(); scr["coll"] = "SR"
    scr.loc[(scr["line"].str.contains("ctrlL")) & (scr["ch_km"] < 45) & (scr["zone"] == "corr"), "MNDWI"] = 0.3       # real water, km 40-45
    a, b = str(tmp_path / "toa.csv"), str(tmp_path / "sr2019.csv")
    toa.to_csv(a, index=False); scr.to_csv(b, index=False)
    tm = json.loads(web_api.table_months([a, b]))
    assert tm["screen_months"][0] == "2019-01" and "2019-01" in tm["months"]
    out = json.loads(web_api.run(r["prep_id"], json.dumps({"name": "t", "base_end_year": 2021}), [a, b], log=lambda m: None))
    s = out["result"]["quality"]["screen"]
    assert s["decided_on"].startswith("surface reflectance 2019")
    assert s["lines"]["ctrlL"]["dropped"] == 50 and s["lines"]["ctrlR"]["dropped"] == 0


def test_flag_stability_per_segment(tmp_path):
    """Firm road flags are stable under resampled cut-offs; the output carries the stability per segment."""
    _, out = _run(tmp_path)
    road = out["result"]["geo"]["road"]
    st = [b["stab"] for b in road if b["stab"] is not None]
    assert len(st) == len(road) and all(0 <= v <= 1 for v in st)
    flagged = [b["stab"] for b in road if any(v and v != "NO CHANGE" for v in b["s"].values())]
    assert np.median(flagged) >= 0.9
    csv = pd.read_csv(io.BytesIO(__import__("base64").b64decode(out["files"]["progress_by_chainage.csv"])))
    assert "flag_stability" in csv.columns and csv.loc[csv["line"] == "road", "flag_stability"].notna().all()


def test_ganga_example_script_is_current():
    """The Earth Engine script in examples/ exports this project's key, so its file is accepted without a question."""
    d = os.path.join(ROOT, "examples", "ganga_expressway")
    r = json.loads(web_api.prepare(os.path.join(d, "ganga_expressway_km0-20.geojson"), "ganga_expressway_km0-20.geojson", "{}"))
    js = open(os.path.join(d, "earth_engine_script_km0-20.js"), encoding="utf-8").read()
    assert js.count(".set('key', '%s')" % r["prep"]["key"]) == 2       # Sentinel-2 and Sentinel-1 tables
    lines = lambda text: next(x for x in text.splitlines() if x.startswith("var LINES = "))
    assert lines(js) == lines(web_api.gee_script(r["prep_id"], "x"))
