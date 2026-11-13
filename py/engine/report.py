"""
report.py - turn the ALGEL-C tables into what the app shows and the files it lets you download.
"""
import io, json, os, re
import numpy as np
import pandas as pd

from .algelc import ORDER, PHASES

STAGE_WORDS = [
    (3, ["surfac", "bitumin", "dbm", "bc ", "asphalt", "concrete", "pqc", "complete", "blacktop", "carriageway", "pavement"]),
    (2, ["earth", "embank", "subgrade", "sub-grade", "sub base", "sub-base", "subbase", "gsb", "wmm", "fill", "formation"]),
    (1, ["clear", "grubb", "site", "land"]),
    (0, ["not start", "none", "no work", "pending"]),
]


def stage_rank(s):
    s = str(s).strip().lower() + " "
    for rank, words in STAGE_WORDS:
        if any(w in s for w in words):
            return rank
    return None


def parse_packages(text, k0, k1):
    """'0-6.5, 6.5-20' or 'Pkg A: 0-6.5; Pkg B: 6.5-20' -> list of (name, from, to)."""
    out = []
    if not text or not str(text).strip():
        return out
    for i, part in enumerate(re.split(r"[;,\n]+", str(text))):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(?:(.+?)\s*[:=]\s*)?(-?\d+(?:\.\d+)?)\s*(?:-|to|–)\s*(-?\d+(?:\.\d+)?)$", part)
        if not m:
            raise ValueError("could not read package limits '%s' (use e.g. 0-6.5, 6.5-20)" % part)
        name = (m.group(1) or "Package %d" % (len(out) + 1)).strip()
        a, b = float(m.group(2)), float(m.group(3))
        out.append((name, min(a, b), max(a, b)))
    return out


def read_reported(name, data):
    if name.lower().endswith((".xlsx", ".xls")):
        df = pd.read_excel(io.BytesIO(data))
    else:
        df = pd.read_csv(io.BytesIO(data), comment="#")
    cols = {c: re.sub(r"[^a-z]", "", c.lower()) for c in df.columns}
    find = lambda *keys: next((c for c, k in cols.items() if any(k.startswith(x) for x in keys)), None)
    f0, f1, st, dtc = find("fromkm", "from", "start"), find("tokm", "to", "end"), find("stage", "status", "activity"), find("reportdate", "date", "asof")
    if not (f0 and f1 and st):
        raise ValueError("reported progress needs columns from_km, to_km, stage (and report_date)")
    out = pd.DataFrame({"from_km": pd.to_numeric(df[f0], errors="coerce"), "to_km": pd.to_numeric(df[f1], errors="coerce"),
                        "stage": df[st].astype(str), "report_date": pd.to_datetime(df[dtc], errors="coerce") if dtc else pd.NaT})
    out["rank"] = out["stage"].map(stage_rank)
    bad = out[out["rank"].isna()]
    out = out.dropna(subset=["from_km", "to_km", "rank"])
    if out.empty:
        raise ValueError("no usable rows in the reported progress file")
    return out, (list(bad["stage"].unique()) if len(bad) else [])


def _season_for(date, seasons):
    """Latest dry season (Jan-Apr) observed by `date` (a report from April onwards uses that year's season)."""
    if pd.isna(date):
        return seasons[-1]
    y = date.year if date.month >= 4 else date.year - 1
    ok = [s for s in seasons if s <= y]
    return ok[-1] if ok else seasons[0]


def _month_median(series):
    s = [x for x in series.dropna() if isinstance(x, str) and len(x) >= 7]
    if not s:
        return None
    idx = sorted(int(x[:4]) * 12 + int(x[5:7]) - 1 for x in s)
    m = idx[(len(idx) - 1) // 2]
    return "%04d-%02d" % (m // 12, m % 12 + 1)


def build(prep, P, bins, fa, info, imagery_df, opts):
    """Return (result dict for the UI, dict of filename -> bytes)."""
    base_end = int(opts.get("base_end_year", 2021))
    seasons = sorted(int(y) for y in P.loc[P["after_baseline"], "year"].dropna().unique())
    if not seasons:
        raise ValueError("no dry season after the baseline has clear imagery yet")
    latest = seasons[-1]
    lines = [ln for ln in ("road", "ctrlL", "ctrlR") if ln in P["line"].unique()]
    post = P[P["after_baseline"]]

    # ---------------- per line summary
    summ = {}
    for ln in lines:
        g = post[post["line"] == ln]
        nb = g["ch_km"].nunique()
        flagged = g.groupby("ch_km")["change"].max().fillna(0)
        thr = g.groupby("ch_km")["threshold_phase"].apply(lambda s: bool((s.fillna("NO CHANGE") != "NO CHANGE").any()))
        shares = {}
        for y in seasons:
            gy = g[g["year"] == y]
            cnt = gy["reached_phase"].value_counts()
            shares[y] = {p: round(100 * float(cnt.get(p, 0)) / max(nb, 1), 1) for p in PHASES}
        f = fa[fa["line"] == ln] if len(fa) else fa
        bl = bins[bins["line"] == ln]
        summ[ln] = {"km": round(nb / 10, 1), "segments": int(nb),
                    "flagged_%": round(100 * float(flagged.mean()), 1),
                    "threshold_flagged_%": round(100 * float(thr.mean()), 1) if len(thr) else None,
                    "false_alarm_baseline_%": round(100 * float((f["state"] != "NO CHANGE").mean()), 1) if len(f) else None,
                    "works_start_median": _month_median(bl["works_start_month"]),
                    "works_started_%": round(100 * float(bl["works_start_month"].notna().mean()), 1),
                    "shares": shares,
                    "signature": {k: round(100 * float(v), 1) for k, v in bl["signature"].fillna("UNCHANGED").value_counts(normalize=True).items()}}

    # ---------------- segments for the map / strips
    def bins_of(ln):
        g = P[P["line"] == ln]
        pv = {}
        for r in g.itertuples():
            d = pv.setdefault(r.ch_km, {})
            d[int(r.year)] = {"p": r.algelc_phase if isinstance(r.algelc_phase, str) else None,
                              "r": r.reached_phase if isinstance(r.reached_phase, str) else None,
                              "t": r.threshold_phase if isinstance(r.threshold_phase, str) else None}
        bl = bins[bins["line"] == ln].set_index("ch_km")
        out = []
        for b in prep["lines"][ln]:
            ch = round(b["ch_km"], 3)
            info_b = bl.loc[ch] if ch in bl.index else None
            seas = pv.get(ch, {})
            out.append({"ch": ch, "ll": b["ll"],
                        "s": {str(y): seas.get(y, {}).get("r") for y in seasons},
                        "raw": {str(y): seas.get(y, {}).get("p") for y in seasons},
                        "thr": {str(y): seas.get(y, {}).get("t") for y in seasons},
                        "start": (info_b["works_start_month"] if info_b is not None and isinstance(info_b["works_start_month"], str) else None),
                        "pave": (info_b["pavement_month"] if info_b is not None and isinstance(info_b["pavement_month"], str) else None),
                        "sig": (info_b["signature"] if info_b is not None and isinstance(info_b["signature"], str) else None),
                        "clear": (int(info_b["clear_months"]) if info_b is not None and pd.notna(info_b["clear_months"]) else 0)})
        return out

    geo = {ln: bins_of(ln) for ln in lines}

    # ---------------- packages
    packages = []
    road = post[post["line"] == "road"]
    broad = bins[bins["line"] == "road"]
    for name, a, b in parse_packages(opts.get("packages"), prep["from_km"], prep["to_km"]):
        g = road[(road["ch_km"] >= a - 1e-6) & (road["ch_km"] < b - 1e-6)]
        nb = g["ch_km"].nunique()
        if not nb:
            continue
        gl = g[g["year"] == latest]["reached_phase"].value_counts()
        packages.append({"name": name, "from_km": a, "to_km": b, "km": round(nb / 10, 1),
                         "works_start": _month_median(broad[(broad["ch_km"] >= a - 1e-6) & (broad["ch_km"] < b - 1e-6)]["works_start_month"]),
                         "latest": {p: round(100 * float(gl.get(p, 0)) / nb, 1) for p in PHASES}})

    # ---------------- reported vs observed
    reported, red_flags, rep_notes = [], [], []
    if opts.get("reported") is not None:
        rep, unknown = opts["reported"]
        if unknown:
            rep_notes.append("stages not understood and skipped: " + ", ".join(map(str, unknown[:6])))
        rb = road[["ch_km", "year", "reached_phase"]]
        for i, r in enumerate(rep.itertuples()):
            s = _season_for(r.report_date, seasons)
            g = rb[(rb["year"] == s) & (rb["ch_km"] >= r.from_km - 1e-6) & (rb["ch_km"] < r.to_km - 1e-6)].sort_values("ch_km")
            if g.empty:
                continue
            obs_rank = g["reached_phase"].map(ORDER).fillna(0).astype(int).values
            ahead = obs_rank < int(r.rank)
            km_rep = round(len(g) / 10, 1)
            km_ok = round(float((~ahead).sum()) / 10, 1)
            reported.append({"from_km": float(r.from_km), "to_km": float(r.to_km), "stage": r.stage,
                             "report_date": r.report_date.strftime("%Y-%m-%d") if pd.notna(r.report_date) else "",
                             "season": int(s), "monitored_km": km_rep, "consistent_km": km_ok,
                             "consistent_%": round(100 * km_ok / km_rep, 1) if km_rep else None})
            # contiguous runs where the report is ahead of what is seen
            chs = g["ch_km"].values
            run = []
            for ch, a_, o in list(zip(chs, ahead, obs_rank)) + [(None, False, None)]:
                if a_:
                    run.append((ch, o))
                elif run:
                    L = len(run) / 10
                    if L >= float(opts.get("min_flag_km", 0.5)):
                        obs = pd.Series([PHASES[x] for _, x in run]).value_counts()
                        red_flags.append({"from_km": round(float(run[0][0]), 2), "to_km": round(float(run[-1][0]) + 0.1, 2),
                                          "length_km": round(L, 1), "reported": r.stage,
                                          "report_date": r.report_date.strftime("%Y-%m-%d") if pd.notna(r.report_date) else "",
                                          "observed": obs.index[0].title(), "season": int(s)})
                    run = []
        red_flags.sort(key=lambda x: -x["length_km"])

    # ---------------- headline
    rd = summ.get("road", {})
    ctrl = [summ[c]["flagged_%"] for c in ("ctrlL", "ctrlR") if c in summ]
    clear = imagery_df[(imagery_df["line"] == "road") & (imagery_df["zone"] == "corr") & (imagery_df["n_obs"] > 0)]
    months = sorted(imagery_df["month"].unique())
    headline = {"road_flagged_%": rd.get("flagged_%"), "controls_flagged_%": ctrl,
                "works_start": rd.get("works_start_median"),
                "latest_season": latest, "latest_surfaced_%": rd.get("shares", {}).get(latest, {}).get("SURFACED"),
                "latest_earthwork_%": rd.get("shares", {}).get(latest, {}).get("EARTHWORK"),
                "red_flags": len(red_flags), "red_flag_km": round(sum(r["length_km"] for r in red_flags), 1),
                "first_month": months[0], "last_month": months[-1],
                "last_clear_month": clear["month"].max() if len(clear) else None}

    result = {"name": opts.get("name"), "prep": {k: prep[k] for k in ("total_km", "from_km", "to_km", "ch0", "n_bins", "offset_m", "notes", "epsg")},
              "seasons": seasons, "base_end_year": base_end, "headline": headline, "summary": summ,
              "geo": geo, "full_line": prep["full_line_ll"], "packages": packages, "reported": reported,
              "red_flags": red_flags, "report_notes": rep_notes,
              "method": {"auto_labels": {k: v for k, v in info.items() if k != "centres"}, "centres": info.get("centres")},
              "imagery": opts.get("imagery_meta", {})}

    # ---------------- files
    files = {}
    out = P[["line", "ch_km", "year", "algelc_phase", "reached_phase", "threshold_phase", "change", "votes", "auto_label",
             "VEG", "SOIL_UI", "SOIL_BSI", "PAVE", "PERSIST", "n_dry", "works_start_month", "pavement_month"]].copy()
    out = out.rename(columns={"algelc_phase": "phase_this_season", "reached_phase": "furthest_phase_reached",
                              "change": "algelc_change", "auto_label": "automatic_label"})
    out = out[out["year"] > base_end]
    files["progress_by_chainage.csv"] = out.round(3).to_csv(index=False).encode()
    rows = []
    for ln, s in summ.items():
        r = {"line": ln, "km": s["km"], "algelc_flagged_%": s["flagged_%"], "threshold_flagged_%": s["threshold_flagged_%"],
             "baseline_false_alarm_%": s["false_alarm_baseline_%"], "works_start_median": s["works_start_median"]}
        for y in seasons:
            r["surfaced_%s_%%" % y] = s["shares"][y]["SURFACED"]
            r["earthwork_%s_%%" % y] = s["shares"][y]["EARTHWORK"]
        rows.append(r)
    files["summary.csv"] = pd.DataFrame(rows).to_csv(index=False).encode()
    if red_flags:
        files["red_flags.csv"] = pd.DataFrame(red_flags).to_csv(index=False).encode()
    if reported:
        files["reported_vs_observed.csv"] = pd.DataFrame(reported).to_csv(index=False).encode()
    feats = []
    for ln, bl in geo.items():
        for b in bl:
            props = {"line": ln, "ch_km": b["ch"], "works_start": b["start"], "pavement_month": b["pave"], "signature": b["sig"]}
            for y in seasons:
                props["phase_%d" % y] = b["s"].get(str(y))
            feats.append({"type": "Feature", "properties": props, "geometry": {"type": "LineString", "coordinates": b["ll"]}})
    files["segments_with_phase.geojson"] = json.dumps({"type": "FeatureCollection", "features": feats}).encode()
    files["result.json"] = json.dumps(result, default=_js).encode()
    return result, files


def _js(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return None if np.isnan(o) else float(o)
    if isinstance(o, (pd.Timestamp,)):
        return o.isoformat()
    return str(o)
