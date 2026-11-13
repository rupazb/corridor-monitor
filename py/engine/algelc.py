"""
algelc.py - ALGEL-C (ALGEL for corridors): the thesis method, packaged for the app.

Same code path as algel_v2 (phase_timeline.py + algel_ts.py + core.py), gathered in one module:

  contrast   c = median(corridor +-30 m) - median(ring 150-400 m), per index, 100 m segment and month
  z-score    z = (c - median_2019-21) / max(1.4826 MAD_2019-21, floor)      (segment's own baseline)
  threshold  phase per dry season (Jan-Apr): SURFACED if MNDWI z > 3 and its rise >= the soil rise;
             EARTHWORK if UI or BSI z > 3; CLEARED if NDVI z < -3        (the independent reference)
  ALGEL-C    features VEG, SOIL_UI, SOIL_BSI, PAVE, PERSIST per segment-season
             -> FCM (c = 3) per feature with the null anchor (top centre must exceed z = 3)
             -> fused automatic labels (change if >= 2 votes, u >= 0.6; no change if all stable)
             -> 1-D Gi* along the chainage (+-2 segments) -> KNN + RF + SVM, majority vote
             fitted once over the road and its two control lines together (pooled)
"""
import sys
import warnings
import numpy as np
import pandas as pd

warnings.filterwarnings("ignore", category=RuntimeWarning)

F = ["NDVI", "UI", "BSI", "MNDWI", "VIS", "SWIRB"]
FLOOR = {"NDVI": 0.02, "UI": 0.015, "BSI": 0.01, "MNDWI": 0.015, "VIS": 0.004, "SWIRB": 0.006}
SIGN = {"NDVI": -1, "UI": 1, "BSI": 1, "MNDWI": 1}
ORDER = {"NO CHANGE": 0, "CLEARED": 1, "EARTHWORK": 2, "SURFACED": 3}
PHASES = ["NO CHANGE", "CLEARED", "EARTHWORK", "SURFACED"]
DRY = (1, 2, 3, 4)
FEATS = ["VEG", "SOIL_UI", "SOIL_BSI", "PAVE", "PERSIST"]
Z = 3.0
Z0 = 3.0
MIN_LABELS = 20


# --------------------------------------------------------------------------- time series
def contrasts(df):
    df = df.copy()
    df["ch_km"] = df["ch_km"].astype(float).round(3)
    piv = df.pivot_table(index=["line", "ch_km", "month"], columns="zone", values=F + ["n_obs"], aggfunc="mean")
    c = pd.DataFrame({f: piv[(f, "corr")] - piv[(f, "bg")] for f in F})
    n_c = piv[("n_obs", "corr")].fillna(0) if ("n_obs", "corr") in piv.columns else 0
    n_b = piv[("n_obs", "bg")].fillna(0) if ("n_obs", "bg") in piv.columns else 0
    c["obs"] = (n_c > 0) & (n_b > 0) & c["NDVI"].notna() & c["MNDWI"].notna()
    c = c.reset_index()
    c["year"] = c["month"].str[:4].astype(int)
    c["mm"] = c["month"].str[5:7].astype(int)
    return c


def zscores(c, base_years):
    out = []
    for _, g in c.groupby(["line", "ch_km"], sort=False):
        g = g.copy()
        b = g[g["year"].isin(base_years) & g["obs"]]
        for f in F:
            if len(b):
                med = float(b[f].median())
                sd = max(1.4826 * float((b[f] - med).abs().median()), FLOOR[f])
            else:
                med, sd = np.nan, FLOOR[f]
            g["a_" + f] = g[f] - med
            g["z_" + f] = (g[f] - med) / sd
        out.append(g)
    return pd.concat(out, ignore_index=True)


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


def threshold_run(c, base_end_year, persist=3):
    """Per line: monthly onset, dry-season threshold phase, leave-one-year-out false alarms."""
    base_years = list(range(int(c["year"].min()), base_end_year + 1))
    z = zscores(c, base_years)
    base_end = "%d-12" % base_end_year
    bins, years, fa = [], [], []
    for (line, ch), g in z.groupby(["line", "ch_km"], sort=False):
        g = g.sort_values("month")
        post = g[(g["month"] > base_end) & g["obs"]]
        flag = np.zeros(len(post), bool)
        for f, s in SIGN.items():
            flag |= (s * post["z_" + f].values) > Z
        onset, run_ = None, 0
        for i, fl in enumerate(flag):
            run_ = run_ + 1 if fl else 0
            if run_ >= persist:
                onset = post["month"].values[i - persist + 1]
                break
        # month the pavement signal began (MNDWI up and dominant, 3 clear months in a row)
        soil = np.maximum(post["a_UI"].values, post["a_BSI"].values)
        pflag = (post["z_MNDWI"].values > Z) & (post["a_MNDWI"].values >= soil)
        pave, run_ = None, 0
        for i, fl in enumerate(pflag):
            run_ = run_ + 1 if fl else 0
            if run_ >= persist:
                pave = post["month"].values[i - persist + 1]
                break
        for y, gy in g[g["mm"].isin(DRY) & g["obs"]].groupby("year"):
            dz = {f: float(gy["z_" + f].median()) for f in SIGN}
            da = {f: float(gy["a_" + f].median()) for f in SIGN}
            years.append({"line": line, "ch_km": ch, "year": int(y), "threshold_phase": classify(dz, da),
                          "n_dry_months": int(len(gy))})
        for y in base_years:
            others = [o for o in base_years if o != y]
            b = g[g["year"].isin(others) & g["obs"]]
            gy = g[(g["year"] == y) & g["mm"].isin(DRY) & g["obs"]]
            if len(b) < 6 or len(gy) == 0:
                continue
            dz, da = {}, {}
            for f in SIGN:
                med = float(b[f].median())
                sd = max(1.4826 * float((b[f] - med).abs().median()), FLOOR[f])
                da[f] = float(gy[f].median()) - med
                dz[f] = da[f] / sd
            fa.append({"line": line, "ch_km": ch, "year": y, "state": classify(dz, da)})
        bins.append({"line": line, "ch_km": ch, "works_start_month": onset, "pavement_month": pave,
                     "clear_months": int(g["obs"].sum())})
    return pd.DataFrame(bins), pd.DataFrame(years), pd.DataFrame(fa), z


def season_table(z, dry=DRY):
    z = z.copy()
    z["cons"] = np.nanmax(np.stack([-z["z_NDVI"].values, z["z_UI"].values, z["z_BSI"].values, z["z_MNDWI"].values]), 0)
    zo = z[z["obs"]]
    pers = zo.groupby(["line", "ch_km", "year"])["cons"].apply(lambda s: float((s > Z0).mean())).rename("PERSIST")
    d = zo[zo["mm"].isin(dry)].groupby(["line", "ch_km", "year"]).agg(
        VEG=("z_NDVI", lambda s: -s.median()), SOIL_UI=("z_UI", "median"), SOIL_BSI=("z_BSI", "median"),
        PAVE=("z_MNDWI", "median"), a_UI=("a_UI", "median"), a_BSI=("a_BSI", "median"),
        a_MNDWI=("a_MNDWI", "median"), n_dry=("obs", "size"))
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
    out = t.copy()
    for _, g in t.groupby(["line", "year"], sort=False):
        g = g.sort_values("ch_km")
        idx = g.index.values
        ch = g["ch_km"].values
        pos = np.round((ch - ch.min()) * 10).astype(int)
        for f in feats:
            x = g[f].values.astype(float)
            n = len(x); xb = x.mean(); s = np.sqrt(max((x ** 2).mean() - xb ** 2, 0)) + 1e-9
            gi = np.empty(n)
            for i in range(n):
                w = np.abs(pos - pos[i]) <= half
                sw = w.sum()
                num = x[w].sum() - xb * sw
                den = s * np.sqrt(max((n * sw - sw ** 2) / max(n - 1, 1), 1e-9))
                gi[i] = num / den
            out.loc[idx, "GI_" + f] = gi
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


def algel_c(t, n_per_class=400, seed=0, tau=0.6):
    t = gi_star_1d(t.reset_index(drop=True), FEATS)
    lab, cen = auto_labels(t, tau=tau)
    t["auto_label"] = lab
    X = t[FEATS + ["GI_" + f for f in FEATS]].values.astype(np.float32)
    X = np.nan_to_num(X)
    info = {"centres": cen, "change_labels": int((lab == 1).sum()), "no_change_labels": int((lab == 0).sum()),
            "uncertain": int((lab == -1).sum()), "trained": False}
    if (lab == 1).sum() < MIN_LABELS or (lab == 0).sum() < MIN_LABELS:
        t["change"] = 0
        t["votes"] = 0
        t["algelc_phase"] = "NO CHANGE"
        info["note"] = ("fewer than %d change labels: no construction evidence on any line" % MIN_LABELS
                        if (lab == 1).sum() < MIN_LABELS else "too few stable samples to train")
        return t, info
    rng = np.random.default_rng(seed)
    pick = np.concatenate([rng.choice(np.flatnonzero(lab == k), min(n_per_class, int((lab == k).sum())), replace=False)
                           for k in (0, 1)])
    models = train_ensemble(X[pick], lab[pick], seed=seed)
    votes = np.zeros(len(X), np.int8)
    for mdl in models.values():
        votes += mdl.predict(X).astype(np.int8)
    pred = (votes >= 2).astype(np.int8)
    t["change"] = pred
    t["votes"] = votes
    t["algelc_phase"] = [phase_of(r) if p else "NO CHANGE" for r, p in zip(t.itertuples(), pred)]
    info["trained"] = True
    unc = lab == -1
    info["uncertain_share_%"] = round(100 * float(unc.mean()), 1)
    return t, info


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


def analyse(df, base_end_year=2021, log=print):
    """df: imagery table (line, ch_km, month, zone, n_obs, indices). Returns (per_segment_season, per_segment, fa, info)."""
    c = contrasts(df)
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
    res, info = algel_c(t)
    log("  automatic labels: %d change, %d no change, %d uncertain%s" % (
        info["change_labels"], info["no_change_labels"], info["uncertain"],
        "" if info["trained"] else " (" + info.get("note", "") + ")"))
    keep = ["line", "ch_km", "year", "VEG", "SOIL_UI", "SOIL_BSI", "PAVE", "PERSIST", "auto_label", "change", "votes",
            "algelc_phase", "n_dry"]
    P = res[keep].merge(years, on=["line", "ch_km", "year"], how="outer")
    P = P.merge(bins, on=["line", "ch_km"], how="left")
    P["after_baseline"] = P["year"] > base_end_year
    # furthest phase reached so far (progress does not go backwards)
    P = P.sort_values(["line", "ch_km", "year"]).reset_index(drop=True)
    P["phase_rank"] = P["algelc_phase"].map(ORDER).fillna(0)
    P.loc[~P["after_baseline"], "phase_rank"] = 0
    P["reached_rank"] = P.groupby(["line", "ch_km"])["phase_rank"].cummax()
    P["reached_phase"] = P["reached_rank"].map({v: k for k, v in ORDER.items()})
    sig = (P[P["after_baseline"]].groupby(["line", "ch_km"])["algelc_phase"].apply(lambda s: signature(list(s)))
           .rename("signature").reset_index())
    bins = bins.merge(sig, on=["line", "ch_km"], how="left")
    return P, bins, fa, info
