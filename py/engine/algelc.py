"""
algelc.py - ALGEL-C (ALGEL for corridors): the thesis method, packaged for the app.

Method version 2 (December 2026). Steps:

  screen     control lines: drop segments that were permanent water or river / shore sand in the baseline years
             (corridor zone, dry season Jan-Apr: MNDWI > 0 in >= 50 % of clear months, or median NDVI < 0.1 and
             MNDWI > 0 in >= 2 clear months of any season). A control line that keeps < 50 % of its segments is not
             used. Road segments are never dropped; those that read as water before works are listed (likely bridges).
  contrast   c = median(corridor +-30 m) - median(ring 150-400 m), per index, 100 m segment and month
  z-score    z = (c - median of the baseline years) / max(1.4826 MAD of the baseline years, floor)  (segment's own baseline)
  threshold  phase per dry season: SURFACED if MNDWI z > 3 and its rise >= the soil rise; EARTHWORK if UI or BSI
             z > 3; CLEARED if NDVI z < -3  (the independent reference)
  ALGEL-C    features VEG, SOIL_UI, SOIL_BSI, PAVE, PERSIST per segment-season
             -> FCM (c = 3) per feature with the null anchor (top centre must exceed z = 3)
             -> fused automatic labels (change if >= 2 votes, u >= 0.6; no change if all stable)
             -> 1-D Gi* along the chainage (+-2 segments) -> KNN + RF + SVM, majority vote
             fitted once over the road and its control lines together (pooled)
  cut-off    per-index cut-offs from the control lines, applied per segment: a segment counts as changed only if, in
             at least one season after the baseline, ALGEL-C flags it and one index (VEG, SOIL_UI, SOIL_BSI, PAVE) exceeds
             its own cut-off Z_f = max(3, q-quantile of that index on the control lines after the baseline), with q the
             smallest level at which <= 5 % of control segments pass. Within a segment that passes, all ALGEL-C flags are
             kept for the phase. The false-alarm rate is estimated on a control line that did not set the cut-off (2-fold).
  phase v2   a flagged season is SURFACED once its water-index anomaly has risen by at least delta above the
             segment's lowest earlier flagged season (delta = 95th percentile of season-to-season change on the
             control lines), or by the fixed rule above; among flagged seasons the phase never goes backwards.
  low data   a segment with fewer than 20 clear baseline months gets no phase ("too little clear data").
  bridges    on OpenStreetMap bridge and viaduct segments a segment counts as changed if optical (cut-off at 2.5 % of
             control segments) OR radar (Sentinel-1, 2.5 %) flags it. Where radar flags it and optical does not, the
             stage is read from ALGEL-C's own flags from the radar season on (stage rule S2, engine 2.2.0).
"""
import os
import sys
import warnings
import numpy as np
import pandas as pd

warnings.filterwarnings("ignore", category=RuntimeWarning)

ENGINE_VERSION = "2.2.0"
METHOD_NAME = "ALGEL-C v2 (Dec 2026)"

F = ["NDVI", "UI", "BSI", "MNDWI", "VIS", "SWIRB"]
FLOOR = {"NDVI": 0.02, "UI": 0.015, "BSI": 0.01, "MNDWI": 0.015, "VIS": 0.004, "SWIRB": 0.006}
SIGN = {"NDVI": -1, "UI": 1, "BSI": 1, "MNDWI": 1}
ORDER = {"NO CHANGE": 0, "CLEARED": 1, "EARTHWORK": 2, "SURFACED": 3}
PHASES = ["NO CHANGE", "CLEARED", "EARTHWORK", "SURFACED"]
DRY = (1, 2, 3, 4)
FEATS = ["VEG", "SOIL_UI", "SOIL_BSI", "PAVE", "PERSIST"]
EV = ["VEG", "SOIL_UI", "SOIL_BSI", "PAVE"]          # the evidence indices that get a cut-off
Z = 3.0
Z0 = 3.0
MIN_LABELS = 20
ALPHA = 5.0                                          # % of control segments allowed to stay flagged
QS = np.r_[np.arange(0.50, 0.99, 0.01), np.arange(0.99, 0.9999, 0.0005)]
SCREEN = {"wet_share": 0.5, "max_ndvi": 0.1, "sand_wet_months": 2, "min_keep": 0.5}
LOW_CLEAR = 20                                       # clear baseline months below which a segment gets no phase
DELTA_Q = 0.95
MIN_BASE_YEARS = 2


class MethodError(ValueError):
    """A problem with the inputs that the user can fix (shown as a plain message)."""


def settings():
    return {"engine_version": ENGINE_VERSION, "method": METHOD_NAME, "z": Z, "fcm_membership": 0.6,
            "min_labels": MIN_LABELS, "control_false_alarm_budget_%": ALPHA, "screen": dict(SCREEN),
            "low_clear_months": LOW_CLEAR, "phase_delta_quantile": DELTA_Q, "dry_months": list(DRY)}


# --------------------------------------------------------------------------- water screen (control lines)
def screen_controls(df, base_end_year):
    """Round-2 water screen on the baseline years. Returns (df without dropped control segments, info, road_water)."""
    base_end = "%d-12" % base_end_year
    good = (df["zone"] == "corr") & (df["n_obs"] > 0) & df["NDVI"].notna() & df["MNDWI"].notna() & (df["month"] <= base_end)
    g = df.loc[good, ["line", "ch_km", "month", "NDVI", "MNDWI"]].copy()
    g["dry"] = g["month"].str[5:7].astype(int).isin(DRY)
    g["wet"] = g["MNDWI"] > 0
    dry = g[g["dry"]].groupby(["line", "ch_km"]).agg(wet=("wet", "mean"), ndvi=("NDVI", "median"), n=("wet", "size"))
    anym = g.groupby(["line", "ch_km"]).agg(wet_any=("wet", "sum"))
    st = dry.join(anym, how="outer")
    water = (st["wet"] >= SCREEN["wet_share"]).fillna(False)
    sand = ((st["ndvi"] < SCREEN["max_ndvi"]) & (st["wet_any"] >= SCREEN["sand_wet_months"])).fillna(False)
    flag = (water | sand)
    info = {"lines": {}, "dropped_segments": 0}
    keep = np.ones(len(df), bool)
    for ln in ("ctrlL", "ctrlR"):
        segs = np.sort(df.loc[df["line"] == ln, "ch_km"].unique())
        if not len(segs):
            continue
        f = flag[flag.index.get_level_values(0) == ln] if len(flag) else flag
        drop = set(f[f].index.get_level_values(1)) if len(f) else set()
        used = (len(segs) - len(drop)) / len(segs) >= SCREEN["min_keep"]
        m = (df["line"] == ln).values
        if not used:
            keep &= ~m
        elif drop:
            keep &= ~(m & df["ch_km"].isin(drop).values)
        info["lines"][ln] = {"segments": int(len(segs)), "dropped": int(len(drop)), "used": bool(used),
                             "dropped_km": sorted(float(x) for x in drop)[:2000]}
        info["dropped_segments"] += int(len(drop)) if used else int(len(segs))
    rw = flag[flag.index.get_level_values(0) == "road"] if len(flag) else flag
    road_water = sorted(float(x) for x in rw[rw].index.get_level_values(1)) if len(rw) else []
    return df[keep].copy(), info, road_water


# --------------------------------------------------------------------------- time series
def contrasts(df):
    df = df.copy()
    df["ch_km"] = df["ch_km"].astype(float).round(3)
    piv = df.pivot_table(index=["line", "ch_km", "month"], columns="zone", values=F + ["n_obs"], aggfunc="mean")
    if ("NDVI", "corr") not in piv.columns or ("NDVI", "bg") not in piv.columns:
        raise MethodError("the satellite table needs both the corridor and the background zone for every segment")
    c = pd.DataFrame({f: piv[(f, "corr")] - piv[(f, "bg")] for f in F})
    n_c = piv[("n_obs", "corr")].fillna(0) if ("n_obs", "corr") in piv.columns else 0
    n_b = piv[("n_obs", "bg")].fillna(0) if ("n_obs", "bg") in piv.columns else 0
    c["obs"] = (n_c > 0) & (n_b > 0) & c["NDVI"].notna() & c["MNDWI"].notna()
    c = c.reset_index()
    c["year"] = c["month"].str[:4].astype(int)
    c["mm"] = c["month"].str[5:7].astype(int)
    return c


def zscores(c, base_years):
    """Vectorised: anomaly a_f and robust z_f of every index against the segment's own baseline months."""
    c = c.copy()
    base = c[c["year"].isin(base_years) & c["obs"]]
    med = base.groupby(["line", "ch_km"])[F].median()
    dev = (base.set_index(["line", "ch_km"])[F] - med).abs()
    mad = dev.groupby(level=[0, 1]).median() * 1.4826
    idx = pd.MultiIndex.from_frame(c[["line", "ch_km"]])
    m = med.reindex(idx)
    s = mad.reindex(idx)
    for f in F:
        mv = m[f].values
        sv = np.maximum(s[f].values, FLOOR[f])
        sv = np.where(np.isnan(sv), FLOOR[f], sv)
        c["a_" + f] = c[f].values - mv
        c["z_" + f] = (c[f].values - mv) / sv
    return c


def _classify_arrays(dz, da, z=Z):
    """Vectorised classify(): dz, da dicts of arrays -> array of phase names."""
    soil = np.maximum(da["UI"], da["BSI"])
    soil_z = np.maximum(dz["UI"], dz["BSI"])
    out = np.full(len(soil), "NO CHANGE", dtype=object)
    cl = dz["NDVI"] < -z
    ew = soil_z > z
    sf = (dz["MNDWI"] > z) & (da["MNDWI"] >= soil)
    out[cl] = "CLEARED"
    out[ew] = "EARTHWORK"
    out[sf] = "SURFACED"
    return out


def classify(dz, da, z=Z):
    soil = max(da["UI"], da["BSI"])
    soil_z = max(dz["UI"], dz["BSI"])
    if dz["MNDWI"] > z and da["MNDWI"] >= soil:
        return "SURFACED"
    if soil_z > z:
        return "EARTHWORK"
    if dz["NDVI"] < -z:
        return "CLEARED"
    return "NO CHANGE"


def _first_run_start(keys, months, flag, persist):
    """For each group (consecutive equal keys), the month where the first run of `persist` True values starts."""
    out = {}
    run = 0
    prev = None
    done = False
    for k, m, fl in zip(keys, months, flag):
        if k != prev:
            prev, run, done, start = k, 0, False, None
        if done:
            continue
        run = run + 1 if fl else 0
        if run == 1:
            start = m
        if run >= persist:
            out[k] = start
            done = True
    return out


def threshold_run(c, base_end_year, persist=3):
    """Per line: monthly onset, dry-season threshold phase, leave-one-year-out false alarms (vectorised)."""
    base_years = list(range(int(c["year"].min()), base_end_year + 1))
    z = zscores(c, base_years)
    base_end = "%d-12" % base_end_year
    z = z.sort_values(["line", "ch_km", "month"]).reset_index(drop=True)
    keys = list(zip(z["line"], z["ch_km"]))

    # onset and pavement month: first run of `persist` clear months after the baseline
    post = z[(z["month"] > base_end) & z["obs"]]
    flag = np.zeros(len(post), bool)
    for f, s in SIGN.items():
        flag |= (s * post["z_" + f].values) > Z
    pkeys = list(zip(post["line"], post["ch_km"]))
    onset = _first_run_start(pkeys, post["month"].values, flag, persist)
    soil = np.maximum(post["a_UI"].values, post["a_BSI"].values)
    pflag = (post["z_MNDWI"].values > Z) & (post["a_MNDWI"].values >= soil)
    pave = _first_run_start(pkeys, post["month"].values, pflag, persist)

    # dry-season threshold phase per year
    d = z[z["mm"].isin(DRY) & z["obs"]]
    agg = d.groupby(["line", "ch_km", "year"]).agg(
        **{"dz_" + f: ("z_" + f, "median") for f in SIGN}, **{"da_" + f: ("a_" + f, "median") for f in SIGN},
        n_dry_months=("month", "size")).reset_index()
    agg["threshold_phase"] = _classify_arrays({f: agg["dz_" + f].values for f in SIGN},
                                              {f: agg["da_" + f].values for f in SIGN})
    years = agg[["line", "ch_km", "year", "threshold_phase", "n_dry_months"]].copy()
    years["year"] = years["year"].astype(int)

    # leave-one-year-out false alarms in the baseline years
    fa = []
    zo = z[z["obs"]]
    for y in base_years:
        others = zo[zo["year"].isin([o for o in base_years if o != y])]
        cnt = others.groupby(["line", "ch_km"]).size()
        okseg = cnt[cnt >= 6].index
        if not len(okseg):
            continue
        med = others.groupby(["line", "ch_km"])[list(SIGN)].median()
        mad = (others.set_index(["line", "ch_km"])[list(SIGN)] - med).abs().groupby(level=[0, 1]).median() * 1.4826
        gy = zo[(zo["year"] == y) & zo["mm"].isin(DRY)].groupby(["line", "ch_km"])[list(SIGN)].median()
        gy = gy[gy.index.isin(okseg)]
        if not len(gy):
            continue
        m = med.reindex(gy.index); s = mad.reindex(gy.index)
        da = {f: (gy[f] - m[f]).values for f in SIGN}
        dz = {f: da[f] / np.maximum(s[f].values, FLOOR[f]) for f in SIGN}
        st = _classify_arrays(dz, da)
        fa.append(pd.DataFrame({"line": gy.index.get_level_values(0), "ch_km": gy.index.get_level_values(1),
                                "year": y, "state": st}))
    fa = pd.concat(fa, ignore_index=True) if fa else pd.DataFrame(columns=["line", "ch_km", "year", "state"])

    # per segment
    seg = z.groupby(["line", "ch_km"], sort=False).agg(clear_months=("obs", "sum")).reset_index()
    bclear = z[z["year"].isin(base_years) & z["obs"]].groupby(["line", "ch_km"]).size().rename("clear_baseline_months")
    seg = seg.merge(bclear.reset_index(), on=["line", "ch_km"], how="left")
    seg["clear_baseline_months"] = seg["clear_baseline_months"].fillna(0).astype(int)
    seg["clear_months"] = seg["clear_months"].astype(int)
    seg["works_start_month"] = [onset.get(k) for k in zip(seg["line"], seg["ch_km"])]
    seg["pavement_month"] = [pave.get(k) for k in zip(seg["line"], seg["ch_km"])]
    seg = seg[["line", "ch_km", "works_start_month", "pavement_month", "clear_months", "clear_baseline_months"]]
    return seg, years, fa, z


def season_table(z, dry=DRY):
    z = z.copy()
    with warnings.catch_warnings():                      # months with no clear view are all-NaN: expected
        warnings.simplefilter("ignore", RuntimeWarning)
        z["cons"] = np.nanmax(np.stack([-z["z_NDVI"].values, z["z_UI"].values, z["z_BSI"].values, z["z_MNDWI"].values]), 0)
    zo = z[z["obs"]]
    pers = (zo["cons"] > Z0).groupby([zo["line"], zo["ch_km"], zo["year"]]).mean().rename("PERSIST")
    d = zo[zo["mm"].isin(dry)].groupby(["line", "ch_km", "year"]).agg(
        VEG=("z_NDVI", "median"), SOIL_UI=("z_UI", "median"), SOIL_BSI=("z_BSI", "median"),
        PAVE=("z_MNDWI", "median"), a_UI=("a_UI", "median"), a_BSI=("a_BSI", "median"),
        a_MNDWI=("a_MNDWI", "median"), n_dry=("obs", "size"))
    d["VEG"] = -d["VEG"]
    t = d.join(pers).reset_index()
    t = t.dropna(subset=FEATS[:4])
    t["PERSIST"] = t["PERSIST"].fillna(0.0)
    return t


# --------------------------------------------------------------------------- ALGEL-C
def fcm_1d(x, c=3, m=2.0, iters=150, tol=1e-6):
    x = x[np.isfinite(x)].astype(np.float64)
    centers = np.quantile(x, np.linspace(0.05, 0.95, c))
    for _ in range(iters):
        d = np.abs(x[:, None] - centers[None, :]) + 1e-12
        u = 1.0 / np.sum((d[:, :, None] / d[:, None, :]) ** (2 / (m - 1)), axis=2)
        um = u ** m
        new = (um * x[:, None]).sum(0) / um.sum(0)
        if np.max(np.abs(new - centers)) < tol:
            centers = new
            break
        centers = new
    return np.sort(centers)


def fcm_membership(x, centers, m=2.0):
    d = np.abs(x[:, None] - centers[None, :]) + 1e-12
    return 1.0 / np.sum((d[:, :, None] / d[:, None, :]) ** (2 / (m - 1)), axis=-1)


def gi_star_1d(t, feats, half=2):
    """1-D Getis-Ord Gi* along the chainage, per line and year (window +-half segments). Vectorised per group."""
    out = t.copy()
    for _, g in t.groupby(["line", "year"], sort=False):
        g = g.sort_values("ch_km")
        idx = g.index.values
        pos = np.round((g["ch_km"].values - g["ch_km"].values.min()) * 10).astype(int)
        n = len(pos)
        # neighbours within +-half positions (positions can have gaps)
        lo = np.searchsorted(pos, pos - half, side="left")
        hi = np.searchsorted(pos, pos + half, side="right")
        sw = (hi - lo).astype(float)
        for f in feats:
            x = g[f].values.astype(float)
            xb = x.mean(); s = np.sqrt(max((x ** 2).mean() - xb ** 2, 0)) + 1e-9
            cs = np.concatenate([[0.0], np.cumsum(x)])
            num = (cs[hi] - cs[lo]) - xb * sw
            den = s * np.sqrt(np.maximum((n * sw - sw ** 2) / max(n - 1, 1), 1e-9))
            out.loc[idx, "GI_" + f] = num / den
    return out


def auto_labels(t, tau=0.6, anchor=True, c=3):
    mem, cen = {}, {}
    for f in FEATS:
        x = t[f].values.astype(float)
        k = fcm_1d(x, c=c)
        cen[f] = [round(float(v), 2) for v in k]
        u = fcm_membership(x, k)
        uc = u[:, -1]
        us = 1.0 - uc
        if anchor and f != "PERSIST" and k[-1] < Z0:
            uc = np.zeros_like(uc)
        if anchor and f == "PERSIST" and k[-1] < 0.25:
            uc = np.zeros_like(uc)
        mem[f] = (uc, us)
    votes_c = sum((mem[f][0] >= tau).astype(int) for f in FEATS)
    votes_s = sum((mem[f][1] >= tau).astype(int) for f in FEATS)
    lab = np.full(len(t), -1, np.int8)
    lab[votes_s == len(FEATS)] = 0
    lab[votes_c >= 2] = 1
    return lab, cen


def phase_of(row):
    if row.PAVE > Z0 and row.a_MNDWI >= max(row.a_UI, row.a_BSI):
        return "SURFACED"
    if max(row.SOIL_UI, row.SOIL_BSI) > Z0:
        return "EARTHWORK"
    if row.VEG > Z0:
        return "CLEARED"
    return "EARTHWORK"


def train_ensemble(X, y, seed=0):
    from sklearn.neighbors import KNeighborsClassifier
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.svm import SVC
    from sklearn.preprocessing import StandardScaler
    from sklearn.pipeline import make_pipeline
    models = {
        "KNN": make_pipeline(StandardScaler(), KNeighborsClassifier(n_neighbors=7)),
        "RF": RandomForestClassifier(n_estimators=150, min_samples_leaf=2, n_jobs=1 if sys.platform == "emscripten" else 2, random_state=seed),
        "SVM": make_pipeline(StandardScaler(), SVC(C=2.0, gamma="scale", random_state=seed)),
    }
    for mdl in models.values():
        mdl.fit(X, y)
    return models


POOLED_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pooled_training.csv.gz")
POOLED_FEATS = ["VEG", "SOIL_UI", "SOIL_BSI", "PAVE"]
_POOLED = {}


def pooled_model(exclude=None):
    """The fallback ensemble: same three classifiers, trained on the automatic labels of the thesis sites (up to 400 change
    and 400 no-change labels each; the four indices and their Gi* along the road). Cached after the first use.
    exclude: a thesis site code to leave out (leave-site-out checks)."""
    if exclude not in _POOLED:
        import gzip, io
        raw = open(POOLED_FILE, "rb").read()
        if raw[:2] == b"\x1f\x8b":            # still compressed (a server may also have unpacked it on the way)
            raw = gzip.decompress(raw)
        d = pd.read_csv(io.BytesIO(raw))
        if exclude:
            d = d[d["site"] != exclude]
        cols = POOLED_FEATS + ["GI_" + f for f in POOLED_FEATS]
        _POOLED[exclude] = (train_ensemble(np.nan_to_num(d[cols].values.astype(np.float32)), d["label"].values.astype(int), seed=0),
                            sorted(d["site"].unique()), cols)
    return _POOLED[exclude]


def algel_c(t, n_per_class=400, seed=0, tau=0.6, fallback=True):
    t = gi_star_1d(t.reset_index(drop=True), FEATS)
    lab, cen = auto_labels(t, tau=tau)
    t["auto_label"] = lab
    X = t[FEATS + ["GI_" + f for f in FEATS]].values.astype(np.float32)
    X = np.nan_to_num(X)
    info = {"centres": cen, "change_labels": int((lab == 1).sum()), "no_change_labels": int((lab == 0).sum()),
            "uncertain": int((lab == -1).sum()), "trained": False}
    if (lab == 1).sum() < MIN_LABELS or (lab == 0).sum() < MIN_LABELS:
        t["change_raw"] = 0
        t["votes"] = 0
        info["note"] = ("too few clear examples of change (%d, needs %d) to train a model at this site. This does not mean "
                        "nothing was built: works narrower than a 10 m pixel, or a stretch that changed very little, can "
                        "give too few examples. No ALGEL-C result; the threshold reference is shown instead."
                        % (int((lab == 1).sum()), MIN_LABELS)) if (lab == 1).sum() < MIN_LABELS else \
            "too few stable examples to train a model at this site; no ALGEL-C result"
        if fallback and os.path.exists(POOLED_FILE):
            models, sites, cols = pooled_model(fallback if isinstance(fallback, str) else None)
            Xp = np.nan_to_num(t[cols].values.astype(np.float32))
            votes = np.zeros(len(Xp), np.int8)
            for mdl in models.values():
                votes += mdl.predict(Xp).astype(np.int8)
            t["change_raw"] = (votes >= 2).astype(np.int8)
            t["votes"] = votes
            info.update({"trained": True, "fallback": True, "fallback_sites": len(sites),
                         "note": ("WEAK EVIDENCE: too few clear examples of change at this site (%d, needs %d) to train its own "
                                  "model, so the flags come from a model trained on %d other sites, kept only where this "
                                  "site's own control land allows (site cut-off). Tested on the thesis benchmark: it finds "
                                  "some narrow works the own model misses, and does not invent works at a buried pipeline."
                                  % (info["change_labels"], MIN_LABELS, len(sites)))})
        return t, info
    rng = np.random.default_rng(seed)
    pick = np.concatenate([rng.choice(np.flatnonzero(lab == k), min(n_per_class, int((lab == k).sum())), replace=False)
                           for k in (0, 1)])
    models = train_ensemble(X[pick], lab[pick], seed=seed)
    votes = np.zeros(len(X), np.int8)
    for mdl in models.values():
        votes += mdl.predict(X).astype(np.int8)
    t["change_raw"] = (votes >= 2).astype(np.int8)
    t["votes"] = votes
    info["trained"] = True
    info["uncertain_share_%"] = round(100 * float((lab == -1).mean()), 1)
    return t, info


# --------------------------------------------------------------------------- site cut-off (control lines)
def _seg_share(r, zf):
    """% of segments flagged in any season (r: post-baseline rows of one set of segments)."""
    if not len(r):
        return np.nan
    ok = (r["change_raw"].values == 1) & np.any([r[f].values > zf[f] for f in EV], axis=0)
    return 100.0 * float(pd.Series(ok, index=r["seg"].values).groupby(level=0).max().mean())


def _calibrate(cal, budget=ALPHA):
    """Smallest quantile level whose per-index cut-offs leave <= budget % of `cal` segments flagged."""
    for q in QS:
        zf = {f: max(Z, float(np.quantile(cal[f], q))) for f in EV}
        if _seg_share(cal, zf) <= budget:
            return float(q), zf
    return 1.0, {f: np.inf for f in EV}


def site_cutoff(res, after):
    """Per-index cut-offs from the control lines. res: all segment-seasons with change_raw; after: first post year.
    Returns (zf or None, info)."""
    post = res[res["year"] >= after].copy()
    post["seg"] = post["line"] + "|" + post["ch_km"].round(3).astype(str)
    ctrl = {ln: g for ln, g in post.groupby("line") if ln.startswith("ctrl") and g["ch_km"].nunique() > 10}
    info = {"control_lines_used": sorted(ctrl), "set_on": None}
    if not ctrl:
        info["warning"] = ("no usable control line: the cut-off could not be set from control land and the false-alarm "
                           "rate is unknown. Results use the plain ALGEL-C flags.")
        return None, info
    lines = list(ctrl.values())
    if len(lines) >= 2:
        folds = [(lines[0], lines[1]), (lines[1], lines[0])]
        info["set_on"] = "both control lines (checked left on right and right on left)"
    else:
        g = lines[0]; mid = float(np.floor(np.median(g["ch_km"].unique())))
        a, b = g[g["ch_km"] < mid], g[g["ch_km"] >= mid]
        folds = [(a, b), (b, a)]
        info["set_on"] = "one control line (checked half on half)"
    held = []
    for cal, ev in folds:
        if cal["seg"].nunique() < 5 or ev["seg"].nunique() < 5:
            continue
        _, zf_ = _calibrate(cal)
        held.append(_seg_share(ev, zf_))
    allc = pd.concat(lines, ignore_index=True)
    q, zf = _calibrate(allc)
    info.update({"quantile": round(q, 4), "cutoffs": {f: (None if not np.isfinite(v) else round(v, 2)) for f, v in zf.items()},
                 "heldout_false_alarm_%": round(float(np.nanmean(held)), 1) if held else None,
                 "controls_flagged_before_%": round(_seg_share(allc, {f: -np.inf for f in EV}), 1),
                 "controls_flagged_after_%": round(_seg_share(allc, zf), 1)})
    return zf, info


# --------------------------------------------------------------------------- phase rule v2
def phase_delta(res, after):
    """delta: 95th percentile of the season-to-season change of the water-index anomaly on the control lines."""
    c = res[(res["year"] >= after) & res["line"].str.startswith("ctrl")].sort_values(["line", "ch_km", "year"])
    d = c.groupby(["line", "ch_km"])["a_MNDWI"].diff().abs().dropna()
    return float(np.quantile(d, DELTA_Q)) if len(d) else np.nan


def phase_v2(t, delta):
    """t: rows of segment-seasons (line, ch_km, year, change, phase_v1, a_MNDWI). Returns array of phases.
    Unflagged seasons are NO CHANGE; flagged seasons follow the own-earthwork rule and never go backwards."""
    t = t.sort_values(["line", "ch_km", "year"], kind="stable")
    out = np.empty(len(t), dtype=object)
    use_delta = np.isfinite(delta)
    prev = None
    for i, (k1, k2, chg, p, m) in enumerate(zip(t["line"].values, t["ch_km"].values, t["change"].values,
                                                 t["phase_v1"].values, t["a_MNDWI"].values)):
        if (k1, k2) != prev:
            prev, lo, surf, best = (k1, k2), np.inf, False, 0
        if chg != 1:
            out[i] = "NO CHANGE"
            continue
        if use_delta and np.isfinite(lo) and np.isfinite(m) and m - lo >= delta:
            surf = True
        ph = "SURFACED" if (surf or p == "SURFACED") else p
        if not surf and np.isfinite(m):
            lo = min(lo, m)
        best = max(best, ORDER[ph])
        out[i] = PHASES[best]
    return pd.Series(out, index=t.index)          # aligned on the caller's index


# --------------------------------------------------------------------------- baseline checks
def check_baseline(c, base_end_year):
    """Raise MethodError for an unusable baseline; return a list of warnings for a doubtful one."""
    years = sorted(int(y) for y in c.loc[c["obs"], "year"].unique())
    if not years:
        raise MethodError("the satellite table has no clear months at all")
    first, last = years[0], years[-1]
    if base_end_year < first:
        raise MethodError("the baseline must end in %d or later: the satellite table starts in %d" % (first, first))
    base = [y for y in years if y <= base_end_year]
    if len(base) < MIN_BASE_YEARS:
        raise MethodError("the baseline needs at least %d years with clear images before works (the table starts in %d, "
                          "so the baseline can end in %d at the earliest)" % (MIN_BASE_YEARS, first, first + MIN_BASE_YEARS - 1))
    if base_end_year >= last:
        raise MethodError("the baseline must end before the last year in the table (%d), so that there is a season "
                          "after it to assess" % last)
    return []


def baseline_contamination(fa):
    """Warn when the road already differs from its own baseline inside the baseline years (works began earlier)."""
    out = []
    if not len(fa):
        return out
    fa = fa.copy()
    fa["flag"] = fa["state"] != "NO CHANGE"
    by = fa.groupby([fa["line"].str.startswith("ctrl").map({True: "ctrl", False: "road"}), "year"])["flag"].mean() * 100
    for y in sorted(fa["year"].unique()):
        r = by.get(("road", y)); c = by.get(("ctrl", y), 0.0)
        if r is not None and r >= 15 and r >= 3 * max(c, 1.0):
            out.append({"year": int(y), "road_%": round(float(r), 1), "controls_%": round(float(c), 1)})
    return out


# --------------------------------------------------------------------------- whole analysis
def signature(seq):
    seq = [p for p in seq if isinstance(p, str)]
    if not seq or all(p == "NO CHANGE" for p in seq):
        return "UNCHANGED"
    if any(p == "SURFACED" for p in seq):
        return "ROAD-LIKE"
    if len(seq) >= 3 and seq[-1] == "NO CHANGE" and seq[-2] == "NO CHANGE":
        return "RECOVERED"
    return "ACTIVE"


def apply_screen_keep(df, keep):
    """Apply a water-screen decision made elsewhere (e.g. once per physical line on another run of the same segments).
    keep: {'ctrlL': iterable of ch_km to keep, or None if the line is not used, ...}. Returns (df, info, [])."""
    info = {"lines": {}, "dropped_segments": 0, "decided_elsewhere": True}
    ok = np.ones(len(df), bool)
    for ln in ("ctrlL", "ctrlR"):
        m = (df["line"] == ln).values
        segs = np.sort(df.loc[m, "ch_km"].unique())
        if not len(segs) or ln not in keep:
            continue
        k = keep[ln]
        if k is None:
            ok &= ~m; drop = set(segs); used = False
        else:
            kk = set(round(float(x), 3) for x in k)
            drop = set(x for x in segs if round(float(x), 3) not in kk); used = True
            ok &= ~(m & df["ch_km"].isin(drop).values)
        info["lines"][ln] = {"segments": int(len(segs)), "dropped": int(len(drop)), "used": bool(used),
                             "dropped_km": sorted(float(x) for x in drop)[:2000]}
        info["dropped_segments"] += int(len(drop))
    return df[ok].copy(), info, []


def _fold_specs(post):
    """The 2-fold split used for every held-out estimate: (calibration part, evaluation part), each (line, lo, hi)."""
    ctrl = sorted(ln for ln, g in post.groupby("line") if ln.startswith("ctrl") and g["ch_km"].nunique() > 10)
    if len(ctrl) >= 2:
        a, b = (ctrl[0], -np.inf, np.inf), (ctrl[1], -np.inf, np.inf)
    elif len(ctrl) == 1:
        mid = float(np.floor(np.median(post.loc[post["line"] == ctrl[0], "ch_km"].unique())))
        a, b = (ctrl[0], -np.inf, mid), (ctrl[0], mid, np.inf)
    else:
        return ctrl, []
    return ctrl, [(a, b), (b, a)]


def _part(df, spec):
    ln, lo, hi = spec
    return df[(df["line"] == ln) & (df["ch_km"] >= lo) & (df["ch_km"] < hi)]


_RADAR_CACHE = {}


class _Segs:
    """Per-segment arrays of one set of segments (post-baseline rows): all index rows (for quantiles) and, per index, the
    largest value over the seasons ALGEL-C flags (a segment passes cut-offs z if any of these exceeds its z)."""
    def __init__(self, post):
        post = post.sort_values(["ch_km", "year"])
        self.ch = np.sort(post["ch_km"].round(3).unique())
        si = np.searchsorted(self.ch, post["ch_km"].round(3).values)
        self.rows = [post[EV].values[si == i] for i in range(len(self.ch))]
        cr = post["change_raw"].values == 1
        self.M = np.full((len(self.ch), len(EV)), -np.inf)
        for j, f in enumerate(EV):
            np.maximum.at(self.M[:, j], si, np.where(cr, post[f].values, -np.inf))


def _calibrate_fast(parts, budget):
    """_calibrate on resampled segments, vectorised over all quantile levels. parts: [(_Segs, index array)]."""
    vals = np.vstack([s.rows[i] for s, ii in parts for i in ii])
    M = np.vstack([s.M[ii] for s, ii in parts])
    zq = np.maximum(Z, np.quantile(vals, QS, axis=0))
    share = 100.0 * (M[None, :, :] > zq[:, None, :]).any(axis=2).mean(axis=1)
    ok = np.flatnonzero(share <= budget)
    return zq[ok[0]] if len(ok) else np.full(len(EV), np.inf)


def _blocks(n, L, rng):
    if n <= L:
        return rng.integers(0, n, n)
    starts = rng.integers(0, n - L + 1, int(np.ceil(n / L)))
    return np.concatenate([np.arange(a, a + L) for a in starts])[:n]


def flag_stability(res, after, st_seg=None, radar_used=False, B=200, L=10, seed=0):
    """Per road segment: the share of B cut-offs, each set on control lines resampled in 1 km blocks, under which the segment
    still counts as changed (optical, and on bridges optical-or-radar as in structure_rule). Near 1 = a firm flag, near 0 =
    firmly unflagged, in between = depends on which control land set the cut-off."""
    from . import radar as R
    post = res[(res["year"] >= after) & res["change_raw"].notna()]
    ctrl = sorted(ln for ln, g in post.groupby("line") if ln.startswith("ctrl") and g["ch_km"].nunique() > 10)
    if not ctrl or not (post["line"] == "road").any():
        return None
    C = {ln: _Segs(post[post["line"] == ln]) for ln in ctrl}
    road = _Segs(post[post["line"] == "road"])
    is_s = np.zeros(len(road.ch), bool)
    rev, cev = None, None
    if st_seg is not None and len(st_seg):
        m = dict(zip(st_seg["ch_km"].round(3), st_seg["mask"]))
        is_s = np.array([m.get(c, "") == "structure" for c in road.ch])
    if radar_used and is_s.any() and "last" in _RADAR_CACHE:
        S, Rr = _RADAR_CACHE["last"]
        last = int(res["year"].max())
        rr = Rr[(Rr["line"] == "road")].dropna(subset=["run_start"])
        rr = rr[[R.season_of(x) <= last for x in rr["run_start"]]]
        rev = rr.assign(ch=rr["ch_km"].round(3)).groupby("ch")["r3"].max().reindex(road.ch).fillna(-np.inf).values
        cev = {ln: S[S["line"] == ln].assign(ch=lambda d: d["ch_km"].round(3)).set_index("ch")["radar_evidence"].reindex(C[ln].ch).values
               for ln in ctrl}
    rng = np.random.default_rng(seed)
    hits = np.zeros(len(road.ch))
    for _ in range(B):
        idx = {ln: _blocks(len(C[ln].ch), L, rng) for ln in ctrl}
        parts = [(C[ln], idx[ln]) for ln in ctrl]
        z5 = _calibrate_fast(parts, ALPHA)
        f = (road.M > z5[None, :]).any(axis=1)
        if rev is not None:
            z25 = _calibrate_fast(parts, R.BUDGET)
            ev = np.concatenate([cev[ln][idx[ln]] for ln in ctrl])
            zr = R.cutoff(ev)
            f25 = (road.M > z25[None, :]).any(axis=1) | (rev > (zr if zr is not None else np.inf))
            f = np.where(is_s, f25, f)
        hits += f
    return pd.DataFrame({"line": "road", "ch_km": road.ch, "flag_stability": np.round(hits / B, 3)})


def structure_rule(res, after, structures, radar_table, base_end_year, keep, log=print):
    """Thesis variant C on bridge and viaduct segments of the road: flagged if optical (cut-off at 2.5 % of control
    segments) OR radar (cut-off at 2.5 %) flags them. Changes res["change"] on those segments in place.
    Returns (per-segment table for the road, info)."""
    from . import radar as R
    st = structures.copy()
    st["ch_km"] = st["ch_km"].astype(float).round(3)
    smap = dict(zip(st["ch_km"], st["mask"]))
    is_s = (res["line"].values == "road") & (res["ch_km"].round(3).map(smap).values == "structure")
    info = {"structure_segments": int(st["mask"].eq("structure").sum()), "tunnel_segments": int(st["mask"].eq("tunnel").sum()),
            "radar": "not loaded"}
    seg = st[["ch_km", "mask", "bridge", "tunnel"]].copy()
    seg["line"] = "road"
    for c in ("radar_evidence", "radar_flag", "radar_onset", "radar_season", "radar_base_months"):
        seg[c] = None
    if not is_s.any():
        info["radar"] = "not needed (no bridge or viaduct on the road)"
        return seg, info
    post = res[res["year"] >= after].copy()
    post["seg"] = post["line"] + "|" + post["ch_km"].round(3).astype(str)
    ctrl, folds = _fold_specs(post)
    if not ctrl:
        info["note"] = "no usable control line, so structure segments keep the plain flags"
        return seg, info
    # radar first: the false-alarm budget is split between the two sensors only when radar can be used
    alone = "bridge and viaduct segments are judged by optical alone, like the rest of the road"
    if radar_table is None or not len(radar_table):
        info["note"] = "no radar table: " + alone + "; load the Sentinel-1 table to add radar"
        return seg, info
    S, Rr = R.evidence(radar_table, base_end_year, keep)
    if S.empty:
        info["radar"] = "no usable radar months"; info["note"] = alone
        return seg, info
    S["ch_km"] = S["ch_km"].astype(float).round(3)
    cS = S[S["line"].isin(ctrl)]
    zr = R.cutoff(cS["radar_evidence"].values)
    if zr is None or not S.loc[S["line"] == "road", "radar_evidence"].notna().any():
        info["radar"] = "no radar baseline (radar needs at least %d months before the baseline ends)" % R.MIN_BASE
        info["note"] = alone
        return seg, info
    cS = cS.dropna(subset=["radar_evidence"])
    allc = post[post["line"].isin(ctrl)]
    _, z25 = _calibrate(allc, R.BUDGET)
    passes = (res["change_raw"].values == 1) & np.any([res[f].values > z25[f] for f in EV], axis=0) & (res["year"].values >= after)
    gate = pd.Series(passes).groupby([res["line"].values, res["ch_km"].values]).transform("max").values
    res.loc[is_s, "change"] = ((res["change_raw"].values == 1) & gate)[is_s].astype(np.int8)
    info["optical_cutoffs_structures"] = {f: (None if not np.isfinite(v) else round(v, 2)) for f, v in z25.items()}
    info.update({"radar": "used", "radar_cutoff": zr,
                 "radar_control_segments": int(len(cS)), "radar_controls_flagged_%": round(100 * float((cS["radar_evidence"].fillna(-np.inf) > zr).mean()), 1) if len(cS) else None})
    road_S = S[S["line"] == "road"].set_index("ch_km")
    ev = seg["ch_km"].map(road_S["radar_evidence"]) if len(road_S) else pd.Series(np.nan, index=seg.index)
    seg["radar_evidence"] = ev.astype(float).round(2)
    seg["radar_base_months"] = seg["ch_km"].map(road_S["radar_base_months"]) if len(road_S) else None
    flag = (seg["mask"] == "structure") & (seg["radar_evidence"].fillna(-np.inf) > zr)
    seg["radar_flag"] = flag
    seg.loc[flag, "radar_onset"] = [R.onset(Rr, "road", ch, zr) for ch in seg.loc[flag, "ch_km"]]
    seg.loc[flag, "radar_season"] = [R.season_of(m) if m else None for m in seg.loc[flag, "radar_onset"]]
    nos = seg["mask"].eq("structure") & seg["radar_base_months"].fillna(0).lt(R.MIN_BASE)
    if nos.any():
        info["structures_without_radar_baseline"] = int(nos.sum())
    # held-out: set both cut-offs on one control part, count control segments flagged by optical-or-radar on the other
    held = []
    for cal, evp in folds:
        c_o, e_o = _part(post, cal), _part(post, evp)
        if c_o["seg"].nunique() < 5 or e_o["seg"].nunique() < 5:
            continue
        _, z25f = _calibrate(c_o, R.BUDGET)
        zrf = R.cutoff(_part(S, cal)["radar_evidence"].values)
        zrf = np.inf if zrf is None else zrf
        ok = (e_o["change_raw"].values == 1) & np.any([e_o[f].values > z25f[f] for f in EV], axis=0)
        opt = pd.Series(ok, index=e_o["ch_km"].round(3).values).groupby(level=0).max()
        rs = _part(S, evp).set_index("ch_km")["radar_evidence"]
        rad = rs.reindex(opt.index).fillna(-np.inf) > zrf
        held.append(100.0 * float((opt.values.astype(bool) | np.asarray(rad, bool)).mean()))
    info["heldout_false_alarm_structures_%"] = round(float(np.mean(held)), 1) if held else None
    log("  bridges and viaducts: %d segments; radar flags %d of them (radar cut-off %.2f; control segments flagged by "
        "optical-or-radar, held out: %s %%)" % (info["structure_segments"], int(flag.sum()), zr, info["heldout_false_alarm_structures_%"]))
    _RADAR_CACHE["last"] = (S, Rr)
    return seg, info


def stage_flags(res, st_seg, st_info):
    """The segment-seasons the phase is read from. Normally the ALGEL-C flags kept by the cut-off (res["change"]).
    On a bridge or viaduct segment that radar flags but optical does not (no season passes its 2.5 % cut-off), the stage
    is read from ALGEL-C's own flags (change_raw) from the radar season on: radar says there are works, and since when.
    Thesis test (benchmark, radar simulated as perfect): the phase is right 56 % of the time on such segments against 58 %
    where optical passes (difference -8 to +8 points, 95 % range), and a "surfaced" call is right as often as before.
    Detection (works seen), false alarms and works start do not change.
    Returns (int8 array aligned with res, sorted list of road ch_km whose stage comes from optical after radar)."""
    sf = res["change"].values.astype(np.int8).copy()
    if st_seg is None or not st_info or st_info.get("radar") != "used" or "radar_season" not in st_seg:
        return sf, []
    sm = st_seg.drop_duplicates("ch_km").set_index("ch_km")
    chr_ = res["ch_km"].astype(float).round(3)
    rseas = pd.to_numeric(chr_.map(sm["radar_season"]), errors="coerce").values
    rflag = chr_.map(sm["radar_flag"]).eq(True).values & (res["line"].values == "road")
    last = int(res["year"].max())
    any_opt = pd.Series(res["change"].values == 1).groupby([res["line"].values, chr_.values]).transform("max").values.astype(bool)
    fix = rflag & np.isfinite(rseas) & (rseas <= last) & ~any_opt
    take = fix & (res["change_raw"].values == 1) & (res["year"].values >= np.nan_to_num(rseas, nan=9999.0))
    sf[take] = 1
    return sf, sorted(set(np.round(chr_.values[take], 3).tolist()))


def screen_keep_from(table, base_end_year):
    """The water-screen decision made on another table of the same segments (e.g. the 2019 surface-reflectance table of
    a top-of-atmosphere project): {line: set of ch_km kept, or None if the line is not used}, and road water segments."""
    t = table.copy()
    t["ch_km"] = t["ch_km"].astype(float).round(3)
    kept, info, road_water = screen_controls(t, base_end_year)
    keep = {}
    for ln, s in info["lines"].items():
        keep[ln] = set(kept.loc[kept["line"] == ln, "ch_km"].round(3)) if s["used"] else None
    return keep, road_water


def analyse(df, base_end_year=2021, log=print, screen_keep=None, radar=None, structures=None, fallback=True,
            screen_table=None, screen_base_end=2019):
    """df: imagery table (line, ch_km, month, zone, n_obs, indices).
    screen_keep: optional water-screen decision made elsewhere (see apply_screen_keep).
    screen_table: optional other table of the same segments to decide the water screen on (2019 SR for a TOA project).
    radar: optional Sentinel-1 table (line, ch_km, month, zone, n_obs, VV_lin, VH_lin).
    structures: optional per road segment table (ch_km, bridge, tunnel, mask) from structures.segment_shares.
    fallback: use the model from other sites when this site cannot train its own (always with the site cut-off);
              a thesis site code (e.g. "GAIL") leaves that site out of the borrowed model.
    Returns (per_segment_season, per_segment, fa, info)."""
    base_end_year = int(base_end_year)
    df = df.copy()
    df["ch_km"] = df["ch_km"].astype(float).round(3)
    c0 = contrasts(df)
    check_baseline(c0, base_end_year)
    first_year = int(c0.loc[c0["obs"], "year"].min())
    base_years = list(range(first_year, base_end_year + 1))

    if screen_keep is None and screen_table is not None and len(screen_table):
        screen_keep, rw_sr = screen_keep_from(screen_table, screen_base_end)
        dfs, scr, _ = apply_screen_keep(df, screen_keep)
        scr["decided_on"] = "surface reflectance %d (the same segments)" % screen_base_end
        road_water = rw_sr
    elif screen_keep is not None:
        dfs, scr, _ = apply_screen_keep(df, screen_keep)
        _, _, road_water = screen_controls(df, base_end_year)
    else:
        dfs, scr, road_water = screen_controls(df, base_end_year)
    if scr["dropped_segments"]:
        log("water screen: %d control segments dropped (permanent water or river sand before works)" % scr["dropped_segments"])
    c = contrasts(dfs)
    lines = list(dict.fromkeys(c["line"]))
    log("contrast computed for %d segments x %d months" % (c.groupby(["line", "ch_km"]).ngroups, c["month"].nunique()))
    B, Y, FA, T = [], [], [], []
    for ln in lines:
        b, y, fa, z = threshold_run(c[c["line"] == ln], base_end_year)
        B.append(b); Y.append(y); FA.append(fa); T.append(season_table(z))
    bins = pd.concat(B, ignore_index=True)
    years = pd.concat(Y, ignore_index=True)
    fa = pd.concat(FA, ignore_index=True) if any(len(x) for x in FA) else pd.DataFrame(columns=["line", "ch_km", "year", "state"])
    t = pd.concat(T, ignore_index=True)
    log("ALGEL-C: %d segment-seasons, fitting road and control lines together" % len(t))
    res, info = algel_c(t, fallback=fallback)
    log("  automatic labels: %d change, %d no change, %d uncertain%s" % (
        info["change_labels"], info["no_change_labels"], info["uncertain"],
        "" if info["trained"] else " (no model: too few examples)"))

    after = base_end_year + 1
    st_seg, st_info = None, None
    if structures is not None and len(structures):
        st_seg = structures[["ch_km", "mask", "bridge", "tunnel"]].copy()
        st_seg["ch_km"] = st_seg["ch_km"].astype(float).round(3); st_seg["line"] = "road"
        st_info = {"structure_segments": int(st_seg["mask"].eq("structure").sum()),
                   "tunnel_segments": int(st_seg["mask"].eq("tunnel").sum()), "radar": "not used (no model or no cut-off)"}
    if info["trained"]:
        zf, cut = site_cutoff(res, after)
        if zf is None and info.get("fallback"):
            # the borrowed model is safe only with the site's own cut-off (without it, control land flags 19-25 %)
            info.update({"trained": False, "fallback": False,
                         "note": info["note"].split(", so the flags")[0].replace("WEAK EVIDENCE: too", "Too") +
                                 ". A model from other sites could be used, but only with a control line to set the cut-off, "
                                 "and there is none here. No ALGEL-C result."})
            res["change_raw"] = 0
            res["votes"] = 0
    if info["trained"]:
        if zf is not None:
            # The cut-off decides per SEGMENT whether there is construction at all: a segment passes if, in at least one
            # season after the baseline, ALGEL-C flags it and one index exceeds its cut-off. Inside a segment that passes,
            # every season ALGEL-C flags keeps its flag, so the phase rule sees the whole history (including the faint
            # seasons of a finished road). Segments that do not pass get no flags. The false-alarm rate is the same either
            # way, because it is counted per segment.
            passes = (res["change_raw"].values == 1) & np.any([res[f].values > zf[f] for f in EV], axis=0) & (res["year"].values >= after)
            gate = pd.Series(passes).groupby([res["line"].values, res["ch_km"].values]).transform("max").values
            res["change"] = ((res["change_raw"].values == 1) & gate).astype(np.int8)
            log("  site cut-off from the control lines: control segments flagged %s %% -> %s %% (held-out estimate %s %%)" % (
                cut.get("controls_flagged_before_%"), cut.get("controls_flagged_after_%"), cut.get("heldout_false_alarm_%")))
        else:
            res["change"] = res["change_raw"]
            log("  " + cut["warning"])
        _RADAR_CACHE.clear()
        if zf is not None and structures is not None and len(structures):
            keep = {ln: set(dfs.loc[dfs["line"] == ln, "ch_km"].round(3)) for ln in dfs["line"].unique() if ln.startswith("ctrl")}
            st_seg, st_info = structure_rule(res, after, structures, radar, base_end_year, keep, log)
        stab = flag_stability(res, after, st_seg, bool(st_info and st_info.get("radar") == "used")) if zf is not None else None
        # stage: from the cut-off flags; on bridges radar found but optical did not, from ALGEL-C's flags after radar
        res["stage_flag"], radar_stage = stage_flags(res, st_seg, st_info)
        if st_info is not None and st_info.get("radar") == "used":
            st_info["stage_after_radar_segments"] = len(radar_stage)
        res["phase_v1"] = [phase_of(r) if ch else "NO CHANGE" for r, ch in zip(res.itertuples(), res["stage_flag"].values)]
        delta = phase_delta(res, after)
        post_mask = res["year"] >= after
        res["algelc_phase"] = None
        res.loc[post_mask, "algelc_phase"] = phase_v2(res[post_mask].assign(change=res.loc[post_mask, "stage_flag"]), delta)
        res.loc[~post_mask, "algelc_phase"] = res.loc[~post_mask, "phase_v1"]
    else:
        cut = {"warning": "no model, so no cut-off"}
        zf = None
        stab = None
        delta = np.nan
        res["change"] = 0
        res["stage_flag"] = 0
        radar_stage = []
        res["phase_v1"] = None
        res["algelc_phase"] = None

    keep_cols = ["line", "ch_km", "year", "VEG", "SOIL_UI", "SOIL_BSI", "PAVE", "PERSIST", "a_MNDWI", "a_UI", "a_BSI", "auto_label",
                 "change_raw", "change", "stage_flag", "votes", "phase_v1", "algelc_phase", "n_dry"]
    P = res[keep_cols].merge(years, on=["line", "ch_km", "year"], how="outer")
    P = P.merge(bins, on=["line", "ch_km"], how="left")
    P["after_baseline"] = P["year"] > base_end_year
    P["low_clear"] = P["clear_baseline_months"].fillna(0) < LOW_CLEAR
    P = P.sort_values(["line", "ch_km", "year"]).reset_index(drop=True)
    # furthest phase reached so far (progress does not go backwards); none for low-data segments or without a model
    rank = P["algelc_phase"].map(ORDER).fillna(0)
    rank = rank.where(P["after_baseline"], 0)
    P["phase_rank"] = rank
    P["reached_rank"] = P.groupby(["line", "ch_km"])["phase_rank"].cummax()
    P["reached_phase"] = P["reached_rank"].map({v: k for k, v in ORDER.items()})
    if not info["trained"]:
        P["reached_phase"] = None
    P.loc[P["low_clear"], "reached_phase"] = None
    # bridges, viaducts and tunnels (OpenStreetMap) and radar on structures
    P["mask"] = ""
    P["radar_seen"] = False
    if st_seg is not None:
        sm = st_seg.set_index("ch_km")
        isr = P["line"] == "road"
        P.loc[isr, "mask"] = P.loc[isr, "ch_km"].round(3).map(sm["mask"]).fillna("").values
        P.loc[P["mask"] == "tunnel", "reached_phase"] = None          # not observable
        if "radar_season" in sm.columns:
            rs = pd.to_numeric(P.loc[isr, "ch_km"].round(3).map(sm["radar_season"]), errors="coerce")
            P.loc[isr, "radar_seen"] = (rs.notna() & (P.loc[isr, "year"] >= rs.fillna(9999)) & P.loc[isr, "after_baseline"]).values
            P.loc[P["mask"] == "tunnel", "radar_seen"] = False
    opt = P["change"].fillna(0).astype(int) == 1
    P["seen_by"] = np.where(opt & P["radar_seen"], "both", np.where(opt, "optical", np.where(P["radar_seen"], "radar", "")))
    P["works_seen"] = (P["seen_by"] != "").astype(np.int8)
    sfl = P["stage_flag"].fillna(0).astype(int) == 1
    P["stage_from"] = np.where(opt, "optical", np.where(sfl, "optical after radar", ""))
    sig = (P[P["after_baseline"]].groupby(["line", "ch_km"])["algelc_phase"].apply(lambda s: signature(list(s)))
           .rename("signature").reset_index())
    bins = bins.merge(sig, on=["line", "ch_km"], how="left")
    bins["low_clear"] = bins["clear_baseline_months"] < LOW_CLEAR

    info.update({
        "settings": settings(), "base_years": base_years, "screen": scr, "road_water_km": road_water,
        "cutoff": cut, "phase_delta": None if not np.isfinite(delta) else round(float(delta), 4),
        "baseline_warnings": baseline_contamination(fa),
        "low_clear_segments": {ln: int(bins[(bins["line"] == ln) & bins["low_clear"]].shape[0]) for ln in bins["line"].unique()},
        "structures": st_info,
    })
    if st_seg is not None:
        cols = [c for c in ("mask", "bridge", "tunnel", "radar_evidence", "radar_flag", "radar_onset", "radar_season", "radar_base_months") if c in st_seg.columns]
        bins = bins.merge(st_seg[["line", "ch_km"] + cols], on=["line", "ch_km"], how="left")
        rs_set = set(radar_stage)
        bins["stage_after_radar"] = (bins["line"] == "road") & bins["ch_km"].round(3).isin(rs_set)
    if stab is not None:
        bins = bins.merge(stab, on=["line", "ch_km"], how="left")
    _RADAR_CACHE.clear()
    return P, bins, fa, info
