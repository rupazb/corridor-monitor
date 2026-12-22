"""
radar.py - Sentinel-1 radar evidence per 100 m segment, used only on bridge and viaduct segments (thesis variant C).

Why only there: optical images cannot tell a deck over a river or a viaduct over farmland from what was there before,
but piers and decks reflect radar strongly. Radar everywhere was tested and rejected (dunes and black-soil farmland change
their radar return from year to year, so control land flags far more often).

Per segment and month (table columns line, ch_km, month, zone, n_obs, VV_lin, VH_lin; linear gamma0 = sigma0 / cos(angle),
monthly mean of all IW scenes, both orbits):
  contrast  corridor minus background ring, in dB, for VV and VH
  z         (contrast - baseline median) / max(1.4826 MAD, 0.5 dB); baseline = months up to the end of the baseline year;
            at least 6 baseline months, otherwise the segment has no radar evidence
  evidence  for VV and VH, up and down: the largest value of the 3-month running minimum of the signed z after the
            baseline (a change that holds for 3 observed months); the segment's evidence is the largest of the four
Cut-off (site cut-off, like the optical one): the smallest value on a fixed grid (3 to 40, step 0.25) that leaves at most
2.5 % of control segments above it. The optical cut-off on these segments also uses 2.5 %, so the two together keep the
5 % budget. A structure segment counts as changed if optical OR radar flags it.
"""
import numpy as np
import pandas as pd

FLOOR_DB = 0.5          # smallest spread for z, dB
PERSIST = 3             # observed months a change must hold
MIN_BASE = 6            # baseline months a segment needs
GRID = np.round(np.arange(3.0, 40.01, 0.25), 2)
BUDGET = 2.5            # % of control segments each sensor may flag on structure segments

S1_COLS = ["line", "ch_km", "month", "zone", "n_obs", "VV_lin", "VH_lin"]


def is_radar_table(df):
    return {"VV_lin", "VH_lin"} <= set(df.columns)


def contrast(s1):
    """corridor minus ring, dB, per (line, ch_km, month)."""
    d = s1[s1["n_obs"] > 0].copy()
    if d.empty:
        return pd.DataFrame(columns=["line", "ch_km", "month", "VV", "VH"])
    for p in ("VV", "VH"):
        d[p] = 10 * np.log10(d[p + "_lin"].astype(float).clip(lower=1e-6))
    piv = d.pivot_table(index=["line", "ch_km", "month"], columns="zone", values=["VV", "VH"])
    if ("VV", "corr") not in piv.columns or ("VV", "bg") not in piv.columns:
        return pd.DataFrame(columns=["line", "ch_km", "month", "VV", "VH"])
    c = pd.DataFrame({p: piv[(p, "corr")] - piv[(p, "bg")] for p in ("VV", "VH")}).dropna().reset_index()
    return c.sort_values(["line", "ch_km", "month"]).reset_index(drop=True)


def evidence(s1, base_end_year, keep=None):
    """Per segment: base_months, evidence, and the running-minimum series (for the onset at a cut-off).
    keep: {line: set of ch_km kept by the water screen} for control lines (None = keep all)."""
    c = contrast(s1)
    be = "%d-12" % int(base_end_year)
    segs, runs = [], []
    for (line, ch), g in c.groupby(["line", "ch_km"], sort=True):
        if keep is not None and line in keep and keep[line] is not None and round(ch, 3) not in keep[line]:
            continue
        b, post = g[g["month"] <= be], g[g["month"] > be]
        if len(b) < MIN_BASE or not len(post):
            segs.append({"line": line, "ch_km": ch, "radar_base_months": len(b), "radar_evidence": np.nan})
            continue
        best = np.full(len(post), -np.inf)
        for p in ("VV", "VH"):
            med = b[p].median()
            sd = max(1.4826 * float((b[p] - med).abs().median()), FLOOR_DB)
            z = ((post[p] - med) / sd).values
            for sgn in (1.0, -1.0):
                r = pd.Series(sgn * z).rolling(PERSIST).min().values      # value at i covers observed months i-2..i
                best = np.fmax(best, np.nan_to_num(r, nan=-np.inf))
        ev = float(best.max()) if np.isfinite(best).any() else np.nan
        segs.append({"line": line, "ch_km": ch, "radar_base_months": len(b), "radar_evidence": ev})
        months = post["month"].values
        start = np.r_[[None] * (PERSIST - 1), months[:len(months) - PERSIST + 1]] if len(months) >= PERSIST else [None] * len(months)
        runs.append(pd.DataFrame({"line": line, "ch_km": ch, "run_start": start, "r3": best}))
    S = pd.DataFrame(segs, columns=["line", "ch_km", "radar_base_months", "radar_evidence"])
    R = pd.concat(runs, ignore_index=True) if runs else pd.DataFrame(columns=["line", "ch_km", "run_start", "r3"])
    return S, R


def cutoff(ctrl_evidence):
    """Smallest grid value leaving <= BUDGET % of control segments above it. None if no control segment has a radar baseline."""
    v = np.asarray(ctrl_evidence, float)
    v = v[np.isfinite(v)]                 # only segments with a radar baseline set the cut-off
    if not len(v):
        return None
    for z in GRID:
        if 100.0 * float((v > z).mean()) <= BUDGET:
            return float(z)
    return float(GRID[-1])


def onset(R, line, ch, zr):
    """First month of the first 3-month run above the cut-off."""
    g = R[(R["line"] == line) & (R["ch_km"] == ch) & (R["r3"] > zr)]
    return str(g["run_start"].iloc[0]) if len(g) else None


def season_of(month):
    """First dry season (Jan-Apr) at or after a month 'YYYY-MM'."""
    y, m = int(month[:4]), int(month[5:7])
    return y if m <= 4 else y + 1
