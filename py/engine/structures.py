"""
structures.py - bridges, viaducts and tunnels on the road line, from OpenStreetMap.

For every 100 m road segment: the share of its length that lies within 25 m of an OpenStreetMap way tagged as a bridge
(bridge=yes/viaduct/...) or a tunnel (tunnel=yes/building_passage/...), running roughly the same way as the road (within
30 degrees, so a flyover crossing the road is not counted). Rules (thesis WP1 and WP7 variant C):
  tunnel on half the segment or more  -> not observable (no phase; satellites cannot see inside a tunnel)
  any bridge or viaduct share          -> structure: radar may flag it as well as optical
"""
import math
import numpy as np
import pandas as pd

NEAR_M = 25.0
STEP_M = 5.0
MAX_ANGLE = 30.0
TUNNEL_SHARE = 0.5

BRIDGE_VALUES = {"yes", "viaduct", "aqueduct", "boardwalk", "cantilever", "covered", "movable", "trestle", "simple_brunnel"}
TUNNEL_VALUES = {"yes", "building_passage", "culvert", "covered", "flooded"}


def kind_of(tags):
    t = {str(k).lower(): str(v).lower() for k, v in (tags or {}).items()}
    if t.get("tunnel") in TUNNEL_VALUES and t.get("tunnel") != "culvert":
        return "tunnel"
    if t.get("bridge") in BRIDGE_VALUES or t.get("man_made") == "bridge" or "bridge:structure" in t:
        return "bridge"
    return None


def _xy(ll, to_xy):
    a = np.asarray(ll, float)
    x, y = to_xy(a[:, 0], a[:, 1])
    return np.c_[np.asarray(x, float), np.asarray(y, float)]


def _samples(P, step=STEP_M):
    """points every `step` m along polyline P, with the direction (unit vector) of the piece each lies on."""
    pts, dirs = [], []
    for a, b in zip(P[:-1], P[1:]):
        L = float(np.hypot(*(b - a)))
        if L <= 0:
            continue
        u = (b - a) / L
        n = max(1, int(math.ceil(L / step)))
        for t in (np.arange(n) + 0.5) / n:
            pts.append(a + t * (b - a)); dirs.append(u)
    return np.array(pts).reshape(-1, 2), np.array(dirs).reshape(-1, 2)


def _near(pts, dirs, way):
    """bool per sample point: within NEAR_M of a piece of `way` whose direction is within MAX_ANGLE (either sense)."""
    out = np.zeros(len(pts), bool)
    cosmax = math.cos(math.radians(MAX_ANGLE))
    for a, b in zip(way[:-1], way[1:]):
        d = b - a
        L2 = float(d @ d)
        if L2 <= 0:
            continue
        u = d / math.sqrt(L2)
        par = np.abs(dirs @ u) >= cosmax
        if not par.any():
            continue
        t = np.clip(((pts - a) @ d) / L2, 0, 1)
        dist = np.hypot(*(pts - (a + t[:, None] * d)).T)
        out |= par & (dist <= NEAR_M)
    return out


def segment_shares(road_bins, ways, to_xy):
    """road_bins: [{"ch_km", "ll"}]; ways: [{"tags": {...}, "ll": [[lon, lat], ...]}]; to_xy: lon, lat -> metres.
    Returns DataFrame ch_km, bridge (share 0-1), tunnel (share 0-1), mask ('tunnel' / 'structure' / '')."""
    W = {"bridge": [], "tunnel": []}
    for w in ways or []:
        k = kind_of(w.get("tags"))
        if k and w.get("ll") and len(w["ll"]) >= 2:
            W[k].append(_xy(w["ll"], to_xy))
    rows = []
    for b in road_bins:
        P = _xy(b["ll"], to_xy)
        pts, dirs = _samples(P)
        r = {"ch_km": round(float(b["ch_km"]), 3)}
        for k in ("bridge", "tunnel"):
            hit = np.zeros(len(pts), bool)
            for w in W[k]:
                hit |= _near(pts, dirs, w)
            r[k] = float(hit.mean()) if len(pts) else 0.0
        r["mask"] = "tunnel" if r["tunnel"] >= TUNNEL_SHARE else ("structure" if r["bridge"] > 0 else "")
        rows.append(r)
    return pd.DataFrame(rows, columns=["ch_km", "bridge", "tunnel", "mask"])


def from_overpass(js):
    """Overpass JSON (out geom) -> ways list."""
    ways = []
    for e in (js or {}).get("elements", []):
        if e.get("type") == "way" and e.get("geometry"):
            ways.append({"tags": e.get("tags", {}), "ll": [[g["lon"], g["lat"]] for g in e["geometry"]]})
    return ways
