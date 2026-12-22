"""
report.py - turn the ALGEL-C tables into what the app shows and the files it lets you download.

Reported progress is compared conservatively: when a report is ambiguous ("in progress", "80 %", "pending"),
it is read at the stage that is certainly finished, so a check can only be "not consistent" when the report
clearly claims more than the satellite sees.
"""
import io, json, re
import numpy as np
import pandas as pd

from .algelc import ORDER, PHASES, ENGINE_VERSION, METHOD_NAME, LOW_CLEAR, MethodError

# activity words, most specific stage first; short tokens are matched as whole words
ACTIVITY = [
    (3, ["surfac", "bitumin", "dbm", r"\bbc\b", r"\bsdbc\b", "asphalt", r"\bpqc\b", r"\bdlc\b", "blacktop", "black top",
         "carpet", "wearing course", "pavement", "paved", "open to traffic", "opened to traffic", r"\bpcod\b", r"\bcod\b",
         "completion certificate", "fit for traffic"]),
    (2, ["earth", "embank", "subgrade", "sub-grade", "sub grade", "sub base", "sub-base", "subbase", r"\bgsb\b", r"\bwmm\b",
         r"\bfill", "formation", "cutting", "excavat", "grading"]),
    (1, ["clearing", "clearance", "grubb", "tree cutting", "tree felling", "felling", "demoli"]),
]
NOT_STARTED = [r"\bnot start", r"\bno work", r"\byet to start", r"\bnil\b", r"\bnone\b", r"\bnot yet\b"]
PARTIAL = [r"\bpending\b", r"\bin progress\b", r"\bongoing\b", r"\bunder progress\b", r"\bunder way\b", r"\bunderway\b",
           r"\bpartial", r"\bpartly\b", r"\bstarted\b", r"\bbalance\b", r"\byet to\b"]
DONE_ALONE = [r"\bcomplete", r"\bfinished\b", r"\bdone\b"]
NOT_A_STAGE = ["land acqui", "acquisition", "mobili", "survey", "design", "utility", "shifting", "approval", "clearance from",
               "structure", "culvert", "bridge", r"\bvup\b", r"\bpup\b", r"\brob\b", "toll plaza", "plantation", "signage"]
APPROVALS = ["forest clearance", "environment clearance", "environmental clearance", "wildlife clearance", "clearance from",
             "clearance obtained", "clearance received", "clearance granted", "approval"]


def _has(s, pats):
    return any(re.search(p, s) if p.startswith(r"\b") or "\\" in p else p in s for p in pats)


def stage_rank(s):
    """Rank of the stage a progress text claims as finished: 0 none, 1 cleared, 2 earthwork, 3 surfaced; None if
    it cannot be read as a road-building stage (e.g. land acquisition, structures, a bare percentage)."""
    return stage_reading(s)[0]


def stage_reading(s):
    """(rank or None, how it was read)"""
    raw = str(s).strip()
    t = " " + re.sub(r"[_/,;()\[\]]+", " ", raw.lower()) + " "
    t = re.sub(r"\s+", " ", t)
    if _has(t, NOT_STARTED):
        return 0, "not started"
    if _has(t, APPROVALS):
        return None, "an approval, not a road-building stage"
    rank = None
    for r, words in ACTIVITY:
        if _has(t, words):
            rank = r
            break
    pct = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%", t)]
    partial = _has(t, PARTIAL) or any(p < 100 for p in pct)
    if rank is None:
        if _has(t, DONE_ALONE) and not _has(t, NOT_A_STAGE) and not partial:
            return 3, "completed"
        return None, "not a road-building stage" if _has(t, NOT_A_STAGE) else "not understood"
    if partial:
        lower = max(rank - 1, 0)
        return lower, "read as %s (%s not finished)" % (PHASES[lower].lower(), PHASES[rank].lower())
    return rank, PHASES[rank].lower()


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
            raise MethodError("could not read package limits '%s' (use e.g. 0-6.5, 6.5-20)" % part)
        name = (m.group(1) or "Package %d" % (len(out) + 1)).strip()
        a, b = float(m.group(2)), float(m.group(3))
        out.append((name, min(a, b), max(a, b)))
    return out


def read_reported(name, data):
    if name.lower().endswith((".xlsx", ".xls")):
        try:
            df = pd.read_excel(io.BytesIO(data))
        except ImportError:
            raise MethodError("Excel files cannot be read here; save the reported progress as CSV and load that")
    else:
        df = pd.read_csv(io.BytesIO(data), comment="#")
    cols = {c: re.sub(r"[^a-z]", "", str(c).lower()) for c in df.columns}
    find = lambda *keys: next((c for c, k in cols.items() if any(k.startswith(x) for x in keys)), None)
    f0, f1, st, dtc = find("fromkm", "from", "start"), find("tokm", "to", "end"), find("stage", "status", "activity"), find("reportdate", "date", "asof")
    if not (f0 and f1 and st):
        raise MethodError("reported progress needs columns from_km, to_km, stage (and report_date)")
    out = pd.DataFrame({"from_km": pd.to_numeric(df[f0], errors="coerce"), "to_km": pd.to_numeric(df[f1], errors="coerce"),
                        "stage": df[st].astype(str), "report_date": pd.to_datetime(df[dtc], errors="coerce") if dtc else pd.NaT})
    rd = [stage_reading(s) for s in out["stage"]]
    out["rank"] = [r for r, _ in rd]
    out["read_as"] = [w for _, w in rd]
    bad = out[out["rank"].isna()]
    out = out.dropna(subset=["from_km", "to_km", "rank"])
    if out.empty:
        raise MethodError("no usable rows in the reported progress file (stages read: %s)" %
                          ", ".join(sorted(set(map(str, bad["stage"])))[:6]))
    return out, (list(bad["stage"].unique()) if len(bad) else [])


def _season_for(date, seasons):
    """Latest dry season (Jan-Apr) observed by `date` (a report from May onwards uses that year's season).
    None if the report is older than the first season after the baseline."""
    if pd.isna(date):
        return seasons[-1]
    y = date.year if date.month >= 5 else date.year - 1
    ok = [s for s in seasons if s <= y]
    return ok[-1] if ok else None


def _month_median(series):
    s = [x for x in series.dropna() if isinstance(x, str) and len(x) >= 7]
    if not s:
        return None
    idx = sorted(int(x[:4]) * 12 + int(x[5:7]) - 1 for x in s)
    m = idx[(len(idx) - 1) // 2]
    return "%04d-%02d" % (m // 12, m % 12 + 1)


def _runs(chs, mask):
    """Contiguous runs (100 m steps) of True in mask along sorted chainages -> list of index lists."""
    runs, cur, prev = [], [], None
    for i, (ch, m) in enumerate(zip(chs, mask)):
        if m and cur and prev is not None and ch - prev > 0.1001:
            runs.append(cur); cur = []
        if m:
            cur.append(i)
        elif cur:
            runs.append(cur); cur = []
        prev = ch
    if cur:
        runs.append(cur)
    return runs


def compare_reported(rep, unknown, road, seasons, k0, k1, min_km=0.5):
    """Graded comparison of reported progress with the furthest phase seen.
    Findings: 'no_works_seen' (report claims earthwork or more, no works seen at all) and 'phase_behind'
    (works seen, but an earlier phase than reported). Returns (rows, findings, notes)."""
    rows, findings, notes = [], [], []
    if unknown:
        notes.append("stages not read as a road-building stage and skipped: " + ", ".join(map(str, unknown[:6])))
    outside, early = [], []
    rb = road[["ch_km", "year", "reached_phase"]].copy()
    rb["radar_only"] = (road["radar_seen"].values if "radar_seen" in road else False) & (rb["reached_phase"] == "NO CHANGE").values
    for r in rep.itertuples():
        a, b = float(min(r.from_km, r.to_km)), float(max(r.from_km, r.to_km))
        if b <= k0 + 1e-6 or a >= k1 - 1e-6:
            outside.append("km %g-%g" % (a, b)); continue
        s = _season_for(r.report_date, seasons)
        if s is None:
            early.append("km %g-%g (%s)" % (a, b, r.report_date.strftime("%Y-%m-%d"))); continue
        g = rb[(rb["year"] == s) & (rb["ch_km"] >= a - 1e-6) & (rb["ch_km"] < b - 1e-6)].sort_values("ch_km")
        if g.empty:
            continue
        assessed = g["reached_phase"].notna().values & ~g["radar_only"].values.astype(bool)   # radar: works seen, stage not read
        obs = g["reached_phase"].map(ORDER).values
        R = int(r.rank)
        none_seen = assessed & (obs == 0) & (R >= 2)
        behind = assessed & (obs >= 1) & (obs < R)
        ahead = assessed & (obs > R)
        n_ass = int(assessed.sum())
        ok = assessed & (obs >= R)
        rd = r.report_date.strftime("%Y-%m-%d") if pd.notna(r.report_date) else ""
        rows.append({"from_km": a, "to_km": b, "stage": r.stage, "read_as": r.read_as, "report_date": rd, "season": int(s),
                     "monitored_km": round(len(g) / 10, 1), "assessed_km": round(n_ass / 10, 1),
                     "consistent_km": round(float(ok.sum()) / 10, 1),
                     "consistent_%": round(100 * float(ok.sum()) / n_ass, 1) if n_ass else None,
                     "no_works_seen_km": round(float(none_seen.sum()) / 10, 1), "phase_behind_km": round(float(behind.sum()) / 10, 1),
                     "ahead_km": round(float(ahead.sum()) / 10, 1), "radar_works_km": round(float(g["radar_only"].sum()) / 10, 1),
                     "partly_outside": bool(a < k0 - 1e-6 or b > k1 + 1e-6),
                     "no_date": not bool(rd)})
        chs = g["ch_km"].values
        for grade, mask in (("no_works_seen", none_seen), ("phase_behind", behind)):
            for run in _runs(chs, mask):
                L = len(run) / 10
                if L + 1e-9 < min_km:
                    continue
                seen = pd.Series([PHASES[int(obs[i])] for i in run]).value_counts()
                findings.append({"grade": grade, "from_km": round(float(chs[run[0]]), 2), "to_km": round(float(chs[run[-1]]) + 0.1, 2),
                                 "length_km": round(L, 1), "reported": r.stage, "read_as": r.read_as, "report_date": rd,
                                 "observed": seen.index[0].title(), "season": int(s)})
    if outside:
        notes.append("%d reported row%s outside the monitored chainage (km %g-%g) and not checked: %s. If the report counts km "
                     "differently, set 'Chainage at start' so that the two match." % (
                         len(outside), "s are" if len(outside) > 1 else " is", k0, k1, ", ".join(outside[:5])))
    if early:
        notes.append("reported rows dated before the first season after the baseline were not checked: " + ", ".join(early[:5]))
    if any(x["no_date"] for x in rows):
        notes.append("rows without a report date were compared with the latest season")
    findings.sort(key=lambda x: (x["grade"] != "no_works_seen", -x["length_km"]))
    return rows, findings, notes


def build(prep, P, bins, fa, info, imagery_df, opts):
    """Return (result dict for the UI, dict of filename -> bytes)."""
    base_end = int(opts.get("base_end_year", 2021))
    trained = bool(info.get("trained"))
    seasons = sorted(int(y) for y in P.loc[P["after_baseline"], "year"].dropna().unique())
    if not seasons:
        raise MethodError("no dry season after the baseline has clear imagery yet")
    latest = seasons[-1]
    lines = [ln for ln in ("road", "ctrlL", "ctrlR") if ln in P["line"].unique()]
    post = P[P["after_baseline"]]

    # ---------------- per line summary
    summ = {}
    for ln in lines:
        g = post[post["line"] == ln]
        nb = g["ch_km"].nunique()
        flagged = g.groupby("ch_km")["works_seen" if "works_seen" in g else "change"].max().fillna(0)
        flagged_opt = g.groupby("ch_km")["change"].max().fillna(0)
        radar_only = g.groupby("ch_km")["seen_by"].apply(lambda x: bool((x == "radar").any()) and not bool(x.isin(["optical", "both"]).any())) if "seen_by" in g else pd.Series(dtype=bool)
        flagged_raw = g.groupby("ch_km")["change_raw"].max().fillna(0)
        thr = g.groupby("ch_km")["threshold_phase"].apply(lambda s: bool((s.fillna("NO CHANGE") != "NO CHANGE").any()))
        shares, assessed = {}, {}
        for y in seasons:
            gy = g[g["year"] == y]
            rp = gy["reached_phase"].copy()
            if "radar_seen" in gy:                     # works seen by radar on a bridge or viaduct, stage not read
                rp[(rp == "NO CHANGE") & gy["radar_seen"].astype(bool)] = "RADAR"
            cnt = rp.value_counts()
            n_ass = int(rp.notna().sum())
            assessed[y] = round(100 * n_ass / max(nb, 1), 1)
            shares[y] = {p: round(100 * float(cnt.get(p, 0)) / max(nb, 1), 1) for p in PHASES + ["RADAR"]}
            shares[y]["NOT ASSESSED"] = round(100 - sum(shares[y].values()), 1)
        f = fa[fa["line"] == ln] if len(fa) else fa
        bl = bins[bins["line"] == ln]
        summ[ln] = {"km": round(nb / 10, 1), "segments": int(nb),
                    "flagged_%": round(100 * float(flagged.mean()), 1) if trained else None,
                    "flagged_before_cutoff_%": round(100 * float(flagged_raw.mean()), 1) if trained else None,
                    "flagged_optical_%": round(100 * float(flagged_opt.mean()), 1) if trained else None,
                    "seen_by_radar_only_%": round(100 * float(radar_only.mean()), 1) if trained and len(radar_only) else 0.0,
                    "structure_segments": int((bl["mask"] == "structure").sum()) if "mask" in bl else 0,
                    "not_observable_segments": int((bl["mask"] == "tunnel").sum()) if "mask" in bl else 0,
                    "threshold_flagged_%": round(100 * float(thr.mean()), 1) if len(thr) else None,
                    "false_alarm_baseline_%": round(100 * float((f["state"] != "NO CHANGE").mean()), 1) if len(f) else None,
                    "works_start_median": _month_median(bl["works_start_month"]),
                    "works_started_%": round(100 * float(bl["works_start_month"].notna().mean()), 1),
                    "low_clear_segments": int(bl["low_clear"].sum()) if "low_clear" in bl else 0,
                    "clear_baseline_months_min": int(bl["clear_baseline_months"].min()) if len(bl) else None,
                    "clear_baseline_months_median": float(bl["clear_baseline_months"].median()) if len(bl) else None,
                    "shares": shares, "assessed_%": assessed,
                    "signature": {k: round(100 * float(v), 1) for k, v in bl["signature"].fillna("UNCHANGED").value_counts(normalize=True).items()}}

    # ---------------- segments for the map / strips
    road_water = set(round(x, 3) for x in info.get("road_water_km", []))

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
            ib = bl.loc[ch] if ch in bl.index else None
            seas = pv.get(ch, {})
            st = lambda k: (ib[k] if ib is not None and isinstance(ib[k], str) else None)
            out.append({"ch": ch, "ll": b["ll"],
                        "s": {str(y): seas.get(y, {}).get("r") for y in seasons},
                        "raw": {str(y): seas.get(y, {}).get("p") for y in seasons},
                        "thr": {str(y): seas.get(y, {}).get("t") for y in seasons},
                        "start": st("works_start_month"), "pave": st("pavement_month"), "sig": st("signature"),
                        "clear": (int(ib["clear_months"]) if ib is not None and pd.notna(ib["clear_months"]) else 0),
                        "clear_base": (int(ib["clear_baseline_months"]) if ib is not None and pd.notna(ib["clear_baseline_months"]) else 0),
                        "low": bool(ib is None or bool(ib["low_clear"])),
                        "m": (ib["mask"] if ib is not None and "mask" in ib and isinstance(ib["mask"], str) else ""),
                        "rad": (int(ib["radar_season"]) if ib is not None and "radar_season" in ib and pd.notna(ib["radar_season"]) else None),
                        "stab": (float(ib["flag_stability"]) if ib is not None and "flag_stability" in ib and pd.notna(ib["flag_stability"]) else None),
                        "rs": bool(ib is not None and "stage_after_radar" in ib and pd.notna(ib["stage_after_radar"]) and bool(ib["stage_after_radar"])),
                        "dropped": ib is None and ln != "road",
                        "water": ln == "road" and ch in road_water})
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
        gy = g[g["year"] == latest]
        rp = gy["reached_phase"].copy()
        if "radar_seen" in gy:
            rp[(rp == "NO CHANGE") & gy["radar_seen"].astype(bool)] = "RADAR"
        gl = rp.value_counts()
        latest_sh = {p: round(100 * float(gl.get(p, 0)) / nb, 1) for p in PHASES + ["RADAR"]}
        latest_sh["NOT ASSESSED"] = round(100 - sum(latest_sh.values()), 1)
        packages.append({"name": name, "from_km": a, "to_km": b, "km": round(nb / 10, 1),
                         "works_start": _month_median(broad[(broad["ch_km"] >= a - 1e-6) & (broad["ch_km"] < b - 1e-6)]["works_start_month"]),
                         "latest": latest_sh})

    # ---------------- reported vs observed
    k0 = float(prep["ch0"]) if prep.get("ch0") is not None else float(prep["from_km"])
    k1 = round(k0 + prep["n_bins"] / 10.0, 3)
    reported, findings, rep_notes = [], [], []
    if opts.get("reported") is not None:
        rep, unknown = opts["reported"]
        reported, findings, rep_notes = compare_reported(rep, unknown, road, seasons, k0, k1, float(opts.get("min_flag_km", 0.5)))

    # ---------------- data quality and trust
    rd = summ.get("road", {})
    cut = info.get("cutoff", {}) or {}
    clear = imagery_df[(imagery_df["line"] == "road") & (imagery_df["zone"] == "corr") & (imagery_df["n_obs"] > 0)]
    months = sorted(imagery_df["month"].unique())
    road_months = imagery_df[(imagery_df["line"] == "road") & (imagery_df["zone"] == "corr")]
    clear_share = road_months.groupby("month")["n_obs"].apply(lambda s: float((s > 0).mean()))
    warnings_, cautions = [], []
    if not trained:
        warnings_.append(info.get("note", "no ALGEL-C model"))
    elif info.get("fallback"):
        warnings_.append(info.get("note"))
    sti = info.get("structures") or {}
    if cut.get("warning") and trained:
        warnings_.append(cut["warning"])
    held = cut.get("heldout_false_alarm_%")
    if held is not None and held > 10:
        warnings_.append("control land is flagged often here (about %s %% of control segments, estimated on a control line that "
                         "did not set the cut-off): treat single flagged segments with caution" % held)
    for w in info.get("baseline_warnings", []):
        warnings_.append("in %d, a baseline year, %s %% of road segments already differ from their other baseline years "
                         "(controls %s %%): works may have begun before the baseline ends. Choose an earlier 'Baseline ends' "
                         "year." % (w["year"], w["road_%"], w["controls_%"]))
    if rd.get("low_clear_segments"):
        cautions.append("%d road segments have fewer than %d clear baseline months and get no phase" % (rd["low_clear_segments"], LOW_CLEAR))
    if rd.get("not_observable_segments"):
        cautions.append("%d road segments run through a tunnel (OpenStreetMap) and are not observable from space: no phase is "
                        "given for them" % rd["not_observable_segments"])
    if rd.get("structure_segments"):
        if sti.get("radar") == "used":
            cautions.append("%d road segments are on a bridge or viaduct (OpenStreetMap): there, a segment counts as changed if "
                            "optical OR radar (Sentinel-1) flags it, each kept to half the false-alarm budget (control land "
                            "flagged by either, held out: %s %%). Radar sees that works happened, not their stage: where radar "
                            "flags a segment and optical does not, the stage is read from ALGEL-C's own optical flags from the "
                            "season radar saw the change (%s)." % (
                                rd["structure_segments"], sti.get("heldout_false_alarm_structures_%"),
                                "1 segment" if sti.get("stage_after_radar_segments", 0) == 1 else "%d segments" % sti.get("stage_after_radar_segments", 0)))
        else:
            cautions.append("%d road segments are on a bridge or viaduct (OpenStreetMap); %s" % (
                rd["structure_segments"], sti.get("note") or ("radar: " + str(sti.get("radar")))))
    if info.get("road_water_km"):
        cautions.append("%d road segments read as water or river sand before works (likely bridges); optical images "
                        "cannot see works over water well" % len(info["road_water_km"]))
    scr = info.get("screen", {})
    for ln, s in (scr.get("lines") or {}).items():
        if not s["used"]:
            cautions.append("control line %s is mostly water or river sand and was not used" % ln[-1])
        elif s["dropped"]:
            cautions.append("control line %s: %d segments of water or river sand were left out" % (ln[-1], s["dropped"]))
    for ln in ("ctrlL", "ctrlR"):
        if ln in summ and ln in prep["lines"]:
            missing = len(prep["lines"][ln]) - summ[ln]["segments"]
            if missing > 0 and not (scr.get("lines", {}).get(ln, {}).get("dropped")):
                cautions.append("control line %s: %d segments have no usable satellite data" % (ln[-1], missing))
    cautions.append("10 m pixels: works narrower than about 20 m (widening, service roads) and works under an existing road "
                    "(metro viaducts) are often missed; the phase is a fair estimate, not a certificate")

    quality = {"engine_version": ENGINE_VERSION, "method": METHOD_NAME, "settings": info.get("settings"),
               "base_years": info.get("base_years"), "model_trained": trained,
               "labels": {k: info.get(k) for k in ("change_labels", "no_change_labels", "uncertain")},
               "cutoff": cut, "phase_delta": info.get("phase_delta"),
               "heldout_false_alarm_%": held,
               "clear_baseline_months_min": rd.get("clear_baseline_months_min"),
               "clear_baseline_months_median": rd.get("clear_baseline_months_median"),
               "months_with_clear_view_%": round(100 * float((clear_share > 0.5).mean()), 1) if len(clear_share) else None,
               "screen": scr, "road_water_km": info.get("road_water_km", []),
               "fallback_model": bool(info.get("fallback")), "structures": sti,
               "warnings": warnings_, "cautions": cautions}

    # ---------------- headline
    ctrl = [summ[c]["flagged_%"] for c in ("ctrlL", "ctrlR") if c in summ]
    sh_latest = rd.get("shares", {}).get(latest, {})
    headline = {"road_flagged_%": rd.get("flagged_%"), "controls_flagged_%": ctrl, "heldout_false_alarm_%": held,
                "road_seen_by_radar_only_%": rd.get("seen_by_radar_only_%"), "fallback_model": bool(info.get("fallback")),
                "works_start": rd.get("works_start_median"),
                "latest_season": latest, "latest_surfaced_%": sh_latest.get("SURFACED") if trained else None,
                "latest_earthwork_%": sh_latest.get("EARTHWORK") if trained else None,
                "not_consistent": sum(1 for f in findings if f["grade"] == "no_works_seen"),
                "not_consistent_km": round(sum(f["length_km"] for f in findings if f["grade"] == "no_works_seen"), 1),
                "phase_behind": sum(1 for f in findings if f["grade"] == "phase_behind"),
                "phase_behind_km": round(sum(f["length_km"] for f in findings if f["grade"] == "phase_behind"), 1),
                "first_month": months[0], "last_month": months[-1],
                "last_clear_month": clear["month"].max() if len(clear) else None}

    result = {"engine_version": ENGINE_VERSION, "method_name": METHOD_NAME,
              "name": opts.get("name"), "prep": {k: prep[k] for k in ("total_km", "from_km", "to_km", "ch0", "n_bins", "offset_m", "notes", "epsg")},
              "seasons": seasons, "base_end_year": base_end, "headline": headline, "summary": summ,
              "geo": geo, "full_line": prep["full_line_ll"], "packages": packages, "reported": reported,
              "findings": findings, "report_notes": rep_notes, "quality": quality,
              "method": {"auto_labels": {k: v for k, v in info.items() if k in ("change_labels", "no_change_labels", "uncertain", "trained", "note", "uncertain_share_%")},
                         "centres": info.get("centres")},
              "imagery": opts.get("imagery_meta", {})}

    # ---------------- files
    files = {}
    out = P[["line", "ch_km", "year", "algelc_phase", "reached_phase", "threshold_phase", "change", "change_raw", "votes", "auto_label",
             "VEG", "SOIL_UI", "SOIL_BSI", "PAVE", "PERSIST", "a_MNDWI", "n_dry", "works_start_month", "pavement_month",
             "clear_baseline_months", "low_clear"] + [c for c in ("mask", "seen_by", "works_seen", "stage_from") if c in P.columns]].copy()
    out = out.rename(columns={"algelc_phase": "phase_this_season", "reached_phase": "furthest_phase_reached",
                              "change": "algelc_change", "change_raw": "algelc_change_before_cutoff", "auto_label": "automatic_label",
                              "mask": "osm_structure", "seen_by": "works_seen_by", "stage_from": "stage_read_from"})
    out = out[out["year"] > base_end]
    if "flag_stability" in bins.columns:
        out = out.merge(bins[["line", "ch_km", "flag_stability"]], on=["line", "ch_km"], how="left")
    files["progress_by_chainage.csv"] = out.round(3).to_csv(index=False).encode()
    rows = []
    for ln, s in summ.items():
        r = {"line": ln, "km": s["km"], "works_seen_%": s["flagged_%"], "algelc_flagged_optical_%": s["flagged_optical_%"],
             "seen_by_radar_only_%": s["seen_by_radar_only_%"], "flagged_before_cutoff_%": s["flagged_before_cutoff_%"],
             "threshold_flagged_%": s["threshold_flagged_%"], "baseline_false_alarm_%": s["false_alarm_baseline_%"],
             "works_start_median": s["works_start_median"], "low_clear_segments": s["low_clear_segments"]}
        for y in seasons:
            r["surfaced_%s_%%" % y] = s["shares"][y]["SURFACED"]
            r["earthwork_%s_%%" % y] = s["shares"][y]["EARTHWORK"]
        rows.append(r)
    files["summary.csv"] = pd.DataFrame(rows).to_csv(index=False).encode()
    if findings:
        files["report_checks.csv"] = pd.DataFrame(findings).to_csv(index=False).encode()
    if reported:
        files["reported_vs_observed.csv"] = pd.DataFrame(reported).to_csv(index=False).encode()
    feats = []
    for ln, bl in geo.items():
        for b in bl:
            props = {"line": ln, "ch_km": b["ch"], "works_start": b["start"], "pavement_month": b["pave"], "signature": b["sig"],
                     "clear_baseline_months": b["clear_base"], "too_little_clear_data": b["low"],
                     "osm_structure": b.get("m") or None, "radar_works_from_season": b.get("rad"),
                     "stage_from_optical_after_radar": bool(b.get("rs")),
                     "flag_stability": b.get("stab")}
            for y in seasons:
                props["phase_%d" % y] = b["s"].get(str(y))
            feats.append({"type": "Feature", "properties": props, "geometry": {"type": "LineString", "coordinates": b["ll"]}})
    files["segments_with_phase.geojson"] = json.dumps({"type": "FeatureCollection", "features": feats}).encode()
    files["method_and_quality.json"] = json.dumps(quality, indent=1, default=_js).encode()
    files["result.json"] = json.dumps(result, default=_js).encode()
    return result, files


def _js(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return None if np.isnan(o) else float(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (pd.Timestamp,)):
        return o.isoformat()
    if isinstance(o, set):
        return sorted(o)
    return str(o)
