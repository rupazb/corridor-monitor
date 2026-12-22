"""
alignment.py - read a road alignment, turn it into 100 m chainage segments plus two control lines.

Pure Python + numpy (no shapely / pyproj needed), so the app runs on a plain scientific Python.

Accepted files
  .geojson / .json   LineString or MultiLineString (Feature, FeatureCollection or bare geometry)
  .kml / .kmz        every <LineString> in the file
  .zip               a zipped shapefile (polyline), or a zip holding a .geojson / .kml
  .shp               a polyline shapefile on its own
Coordinates must be longitude / latitude (WGS84, EPSG:4326), which is what OSM, Google Earth and
most GIS exports give.

Several parts (OSM ways, both carriageways, slip roads) are stitched into one continuous line by
following the longest chain of parts whose ends meet and keep the same direction. The result follows
one carriageway, about 10-20 m from the true centre, which the +-30 m corridor covers.
"""
import io, json, math, struct, zipfile
import xml.etree.ElementTree as ET
import numpy as np

# --------------------------------------------------------------------------- UTM (WGS84)
_A = 6378137.0
_F = 1 / 298.257223563
_E2 = _F * (2 - _F)
_EP2 = _E2 / (1 - _E2)
_K0 = 0.9996


def utm_zone(lon, lat):
    return int((lon + 180) // 6) + 1, lat >= 0


def utm_epsg(lon, lat):
    z, north = utm_zone(lon, lat)
    return (32600 if north else 32700) + z


def ll_to_utm(lon, lat, zone, north=True):
    lon = np.asarray(lon, float); lat = np.asarray(lat, float)
    lon0 = math.radians((zone - 1) * 6 - 180 + 3)
    phi = np.radians(lat); lam = np.radians(lon)
    n = _A / np.sqrt(1 - _E2 * np.sin(phi) ** 2)
    t = np.tan(phi) ** 2
    c = _EP2 * np.cos(phi) ** 2
    a = np.cos(phi) * (lam - lon0)
    e4, e6 = _E2 ** 2, _E2 ** 3
    m = _A * ((1 - _E2 / 4 - 3 * e4 / 64 - 5 * e6 / 256) * phi
              - (3 * _E2 / 8 + 3 * e4 / 32 + 45 * e6 / 1024) * np.sin(2 * phi)
              + (15 * e4 / 256 + 45 * e6 / 1024) * np.sin(4 * phi)
              - (35 * e6 / 3072) * np.sin(6 * phi))
    x = _K0 * n * (a + (1 - t + c) * a ** 3 / 6 + (5 - 18 * t + t ** 2 + 72 * c - 58 * _EP2) * a ** 5 / 120) + 500000.0
    y = _K0 * (m + n * np.tan(phi) * (a ** 2 / 2 + (5 - t + 9 * c + 4 * c ** 2) * a ** 4 / 24
                                     + (61 - 58 * t + t ** 2 + 600 * c - 330 * _EP2) * a ** 6 / 720))
    if not north:
        y = y + 10000000.0
    return x, y


def utm_to_ll(x, y, zone, north=True):
    x = np.asarray(x, float) - 500000.0
    y = np.asarray(y, float)
    if not north:
        y = y - 10000000.0
    lon0 = math.radians((zone - 1) * 6 - 180 + 3)
    e4, e6 = _E2 ** 2, _E2 ** 3
    m = y / _K0
    mu = m / (_A * (1 - _E2 / 4 - 3 * e4 / 64 - 5 * e6 / 256))
    e1 = (1 - math.sqrt(1 - _E2)) / (1 + math.sqrt(1 - _E2))
    phi1 = (mu + (3 * e1 / 2 - 27 * e1 ** 3 / 32) * np.sin(2 * mu) + (21 * e1 ** 2 / 16 - 55 * e1 ** 4 / 32) * np.sin(4 * mu)
            + (151 * e1 ** 3 / 96) * np.sin(6 * mu) + (1097 * e1 ** 4 / 512) * np.sin(8 * mu))
    n1 = _A / np.sqrt(1 - _E2 * np.sin(phi1) ** 2)
    t1 = np.tan(phi1) ** 2
    c1 = _EP2 * np.cos(phi1) ** 2
    r1 = _A * (1 - _E2) / (1 - _E2 * np.sin(phi1) ** 2) ** 1.5
    d = x / (n1 * _K0)
    lat = phi1 - (n1 * np.tan(phi1) / r1) * (d ** 2 / 2 - (5 + 3 * t1 + 10 * c1 - 4 * c1 ** 2 - 9 * _EP2) * d ** 4 / 24
                                           + (61 + 90 * t1 + 298 * c1 + 45 * t1 ** 2 - 252 * _EP2 - 3 * c1 ** 2) * d ** 6 / 720)
    lon = lon0 + (d - (1 + 2 * t1 + c1) * d ** 3 / 6
                  + (5 - 2 * c1 + 28 * t1 - 3 * c1 ** 2 + 8 * _EP2 + 24 * t1 ** 2) * d ** 5 / 120) / np.cos(phi1)
    return np.degrees(lon), np.degrees(lat)


# --------------------------------------------------------------------------- reading
class AlignmentError(Exception):
    pass


_SEEN_TYPES = set()


def _geojson_parts(obj):
    parts = []
    if isinstance(obj, dict) and obj.get("type"):
        _SEEN_TYPES.add(obj.get("type"))
    if isinstance(obj, dict):
        t = obj.get("type")
        if t == "FeatureCollection":
            for f in obj.get("features", []):
                parts += _geojson_parts(f)
        elif t == "Feature":
            parts += _geojson_parts(obj.get("geometry") or {})
        elif t == "GeometryCollection":
            for g in obj.get("geometries", []):
                parts += _geojson_parts(g)
        elif t == "LineString":
            parts.append(obj["coordinates"])
        elif t == "MultiLineString":
            parts += obj["coordinates"]
    return parts


def _kml_parts(data):
    parts = []
    root = ET.fromstring(data)
    for el in root.iter():
        if el.tag.endswith("LineString"):
            for c in el:
                if c.tag.endswith("coordinates") and c.text:
                    pts = []
                    for p in c.text.replace("\n", " ").split():
                        v = p.split(",")
                        if len(v) >= 2:
                            pts.append((float(v[0]), float(v[1])))
                    parts.append(pts)
    return parts


def _shp_parts(data):
    """Minimal reader for polyline shapefiles (types 3, 13, 23)."""
    parts = []
    if len(data) < 100:
        raise AlignmentError("the .shp file is empty or damaged")
    shape_type = struct.unpack("<i", data[32:36])[0]
    if shape_type not in (3, 13, 23):
        raise AlignmentError("the shapefile does not hold lines (shape type %d); export the alignment as a polyline" % shape_type)
    pos = 100
    while pos + 8 <= len(data):
        _, clen = struct.unpack(">ii", data[pos:pos + 8])
        rec = data[pos + 8: pos + 8 + clen * 2]
        pos += 8 + clen * 2
        if len(rec) < 44:
            continue
        st = struct.unpack("<i", rec[0:4])[0]
        if st == 0:
            continue
        nparts, npts = struct.unpack("<ii", rec[36:44])
        idx = list(struct.unpack("<%di" % nparts, rec[44:44 + 4 * nparts])) + [npts]
        off = 44 + 4 * nparts
        xy = np.frombuffer(rec[off: off + 16 * npts], dtype="<f8").reshape(npts, 2)
        for a, b in zip(idx[:-1], idx[1:]):
            parts.append([tuple(p) for p in xy[a:b]])
    return parts


def read_alignment_bytes(filename, data):
    """Return a list of line parts, each a list of (lon, lat)."""
    _SEEN_TYPES.clear()
    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if ext in ("geojson", "json"):
        parts = _geojson_parts(json.loads(data.decode("utf-8-sig")))
    elif ext == "kml":
        parts = _kml_parts(data)
    elif ext in ("kmz", "zip"):
        z = zipfile.ZipFile(io.BytesIO(data))
        names = z.namelist()
        shp = [n for n in names if n.lower().endswith(".shp")]
        kml = [n for n in names if n.lower().endswith(".kml")]
        gj = [n for n in names if n.lower().endswith((".geojson", ".json"))]
        prj = [n for n in names if n.lower().endswith(".prj")]
        if prj:
            txt = z.read(prj[0]).decode("latin-1")
            if txt.strip().upper().startswith("PROJCS"):
                raise AlignmentError("the shapefile is in a projected system (%s). Re-export it in WGS84 (EPSG:4326)."
                                     % txt.split('"')[1] if '"' in txt else "projected")
        if shp:
            parts = []
            for n in shp:
                parts += _shp_parts(z.read(n))
        elif kml:
            parts = _kml_parts(z.read(kml[0]))
        elif gj:
            parts = _geojson_parts(json.loads(z.read(gj[0]).decode("utf-8-sig")))
        else:
            raise AlignmentError("the zip holds no .shp, .kml or .geojson file")
    elif ext == "shp":
        parts = _shp_parts(data)
    else:
        raise AlignmentError("unsupported file type '.%s'. Use GeoJSON, KML/KMZ or a zipped shapefile." % ext)
    parts = [[(float(p[0]), float(p[1])) for p in part] for part in parts if len(part) >= 2]
    if not parts:
        if _SEEN_TYPES & {"Polygon", "MultiPolygon"}:
            raise AlignmentError("the file holds polygons (for example a right-of-way outline), not a line. Upload the road "
                                 "centreline as a line.")
        if _SEEN_TYPES & {"Point", "MultiPoint"}:
            raise AlignmentError("the file holds points, not a line. Upload the road centreline as a line.")
        raise AlignmentError("no line geometry found in the file")
    allp = np.array([p for part in parts for p in part])
    if np.abs(allp[:, 0]).max() > 180 or np.abs(allp[:, 1]).max() > 90:
        raise AlignmentError("coordinates are not longitude/latitude. Re-export the alignment in WGS84 (EPSG:4326).")
    if _looks_swapped(allp):
        raise AlignmentError("the coordinates look like latitude/longitude in the wrong order (the line falls outside India, "
                             "and swapping the two puts it inside). Re-export it as longitude, latitude.")
    return parts


# rough box around India, only used to spot swapped coordinates
_INDIA = (68.0, 6.0, 98.5, 37.5)


def _in_box(lon, lat, box=_INDIA):
    return (lon >= box[0]) & (lon <= box[2]) & (lat >= box[1]) & (lat <= box[3])


def _looks_swapped(allp):
    lon, lat = allp[:, 0], allp[:, 1]
    return (not _in_box(lon, lat).any()) and bool(_in_box(lat, lon).all())


# --------------------------------------------------------------------------- geometry helpers
def _cum(xy):
    d = np.hypot(np.diff(xy[:, 0]), np.diff(xy[:, 1]))
    return np.concatenate([[0.0], np.cumsum(d)])


def _dedupe(xy):
    keep = np.concatenate([[True], np.hypot(np.diff(xy[:, 0]), np.diff(xy[:, 1])) > 0.01])
    return xy[keep]


def _interp(xy, s, cum=None):
    cum = _cum(xy) if cum is None else cum
    x = np.interp(s, cum, xy[:, 0]); y = np.interp(s, cum, xy[:, 1])
    return np.column_stack([x, y])


def substring(xy, s0, s1):
    cum = _cum(xy)
    s0 = max(0.0, s0); s1 = min(cum[-1], s1)
    inner = xy[(cum > s0) & (cum < s1)]
    a = _interp(xy, [s0], cum); b = _interp(xy, [s1], cum)
    return np.vstack([a, inner, b])


def simplify(xy, tol):
    """Douglas-Peucker."""
    if len(xy) < 3:
        return xy
    keep = np.zeros(len(xy), bool); keep[0] = keep[-1] = True
    stack = [(0, len(xy) - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        a, b = xy[i], xy[j]
        ab = b - a; L = np.hypot(*ab)
        seg = xy[i + 1:j]
        if L == 0:
            d = np.hypot(seg[:, 0] - a[0], seg[:, 1] - a[1])
        else:
            d = np.abs(ab[0] * (seg[:, 1] - a[1]) - ab[1] * (seg[:, 0] - a[0])) / L
        k = int(np.argmax(d))
        if d[k] > tol:
            keep[i + 1 + k] = True
            stack += [(i, i + 1 + k), (i + 1 + k, j)]
    return xy[keep]


def _dir_at(xy, end):
    """Unit direction pointing OUT of the line at its 'head' or 'tail' (using ~200 m of line)."""
    cum = _cum(xy); L = cum[-1]
    if end == "tail":
        a = _interp(xy, [max(0, L - 200)], cum)[0]; b = xy[-1]
    else:
        a = _interp(xy, [min(L, 200)], cum)[0]; b = xy[0]
    v = b - a; n = np.hypot(*v)
    return v / n if n > 0 else v


def stitch(parts_xy, join_m=150.0, gap_m=2500.0, max_turn_deg=60.0):
    """Join line parts into one chain. Returns (xy, info)."""
    parts = [_dedupe(np.asarray(p, float)) for p in parts_xy if len(p) >= 2]
    parts = [p for p in parts if _cum(p)[-1] > 1.0]
    if len(parts) == 1:
        return parts[0], {"parts": 1, "used": 1, "gaps_bridged": 0, "left_out_km": 0.0, "left_out_parts": 0,
                          "longest_left_out_km": 0.0}
    lens = [_cum(p)[-1] for p in parts]
    order = np.argsort(lens)[::-1]
    used = np.zeros(len(parts), bool)
    chain = parts[order[0]].copy(); used[order[0]] = True
    gaps = 0
    cos_lim = math.cos(math.radians(max_turn_deg))
    for limit in (join_m, gap_m):
        grew = True
        while grew:
            grew = False
            for end in ("tail", "head"):
                p_end = chain[-1] if end == "tail" else chain[0]
                d_out = _dir_at(chain, end)
                best = None
                for i, p in enumerate(parts):
                    if used[i]:
                        continue
                    for which, q in (("start", p[0]), ("end", p[-1])):
                        dist = float(np.hypot(*(q - p_end)))
                        if dist > limit:
                            continue
                        cand = p if which == "start" else p[::-1]        # oriented to leave p_end
                        if end == "head":
                            cand = cand                                    # still leaves head outward
                        d_in = _dir_at(cand, "head") * -1                  # direction the candidate continues in
                        if np.dot(d_in, d_out) < cos_lim:
                            continue
                        if dist > join_m:
                            jump = (q - p_end) / max(dist, 1e-9)
                            if np.dot(jump, d_out) < cos_lim:
                                continue
                        score = dist
                        if best is None or score < best[0]:
                            best = (score, i, cand)
                if best is not None:
                    _, i, cand = best
                    used[i] = True
                    if best[0] > join_m:
                        gaps += 1
                    if end == "tail":
                        chain = np.vstack([chain, cand])
                    else:
                        chain = np.vstack([cand[::-1], chain])
                    grew = True
    left = [float(lens[i]) / 1000 for i in range(len(parts)) if not used[i]]
    return _dedupe(chain), {"parts": len(parts), "used": int(used.sum()), "gaps_bridged": gaps,
                            "left_out_km": round(sum(left), 2), "left_out_parts": len(left),
                            "longest_left_out_km": round(max(left), 2) if left else 0.0}


def offset_line(xy, d, smooth_tol=150.0):
    """Parallel line at signed distance d (left positive), built from a smoothed copy of the line."""
    s = simplify(xy, smooth_tol)
    if len(s) < 2:
        s = xy[[0, -1]]
    seg = np.diff(s, axis=0)
    seg = seg / np.hypot(seg[:, 0], seg[:, 1])[:, None]
    nrm = np.column_stack([-seg[:, 1], seg[:, 0]])                      # left normal per segment
    pts = [s[0] + d * nrm[0]]
    for k in range(1, len(s) - 1):
        n = nrm[k - 1] + nrm[k]
        nn = np.hypot(*n)
        if nn < 1e-6:
            n = nrm[k]
        else:
            n = n / nn
        cosh = max(np.dot(n, nrm[k]), 0.5)                               # mitre, limited to 2x
        pts.append(s[k] + d * n / cosh)
    pts.append(s[-1] + d * nrm[-1])
    out = np.array(pts)
    # drop back-tracking vertices (inner side of tight bends)
    keep = [0]
    for k in range(1, len(out)):
        if np.dot(out[k] - out[keep[-1]], s[min(k, len(s) - 1)] - s[max(k - 1, 0)]) > 0 or k == len(out) - 1:
            keep.append(k)
    return out[keep]


def min_distance(a, b_xy, step=50.0):
    """Smallest distance from points sampled along line a to polyline b."""
    cum = _cum(a)
    pts = _interp(a, np.arange(0, cum[-1] + 1e-6, step), cum)
    best = np.full(len(pts), np.inf)
    for p0, p1 in zip(b_xy[:-1], b_xy[1:]):
        v = p1 - p0; L2 = float(v @ v)
        if L2 == 0:
            continue
        t = np.clip(((pts - p0) @ v) / L2, 0, 1)
        proj = p0 + t[:, None] * v
        best = np.minimum(best, np.hypot(pts[:, 0] - proj[:, 0], pts[:, 1] - proj[:, 1]))
    return float(best.min())


# --------------------------------------------------------------------------- 100 m segments
def cut_bins(xy, n_bins, ch0, bin_km=0.1):
    """Cut a line into n_bins equal pieces labelled ch0, ch0+0.1, ..."""
    cum = _cum(xy); L = cum[-1]
    edges = np.linspace(0, L, n_bins + 1)
    out = []
    for i in range(n_bins):
        piece = substring(xy, edges[i], edges[i + 1])
        out.append({"bin": i, "ch_km": round(ch0 + i * bin_km, 3), "xy": piece})
    return out


def prepare(parts_ll, from_km=0.0, to_km=None, reverse=False, ch0=None, offset_m=1500.0, bin_m=100.0, max_km=150.0):
    """Alignment parts (lon/lat) -> dict with road / control segments in lon/lat and UTM details."""
    lon0 = float(np.mean([p[0] for part in parts_ll for p in part]))
    lat0 = float(np.mean([p[1] for part in parts_ll for p in part]))
    zone, north = utm_zone(lon0, lat0)
    parts_xy = [np.column_stack(ll_to_utm([p[0] for p in part], [p[1] for p in part], zone, north)) for part in parts_ll]
    line, sinfo = stitch(parts_xy)
    if reverse:
        line = line[::-1].copy()
    total_km = _cum(line)[-1] / 1000.0
    k0 = max(0.0, float(from_km or 0.0))
    k1 = total_km if to_km in (None, "", 0) else min(float(to_km), total_km)
    if offset_m is None or not (500 <= float(offset_m) <= 5000):
        raise AlignmentError("control lines must be 500-5000 m from the road (they measure false alarms on land where "
                             "nothing was built); 1500 m is the default")
    if k1 - k0 < 1.0:
        raise AlignmentError("the selected stretch is shorter than 1 km (line is %.1f km long)" % total_km)
    if k1 - k0 > max_km:
        raise AlignmentError("the selected stretch is %.0f km; the demo app handles up to %.0f km at a time. "
                             "Set 'From km' / 'To km' to a shorter window." % (k1 - k0, max_km))
    road = substring(line, k0 * 1000, k1 * 1000)
    n = int(round((k1 - k0) * 1000 / bin_m))
    n = max(n, 1)
    ch0 = k0 if ch0 in (None, "") else float(ch0)
    lines = {"road": cut_bins(road, n, ch0, bin_m / 1000)}
    notes, warnings = [], []
    if sinfo["parts"] > 1:
        notes.append("stitched %d of %d line parts into one line%s" % (
            sinfo["used"], sinfo["parts"], (", bridging %d gap(s)" % sinfo["gaps_bridged"]) if sinfo["gaps_bridged"] else ""))
    if sinfo.get("longest_left_out_km", 0) >= 1.0:
        warnings.append("%d part(s) of the file, %.1f km in all (the longest %.1f km), do not join the main line and are "
                        "NOT analysed (a gap over 2.5 km or a sharp turn). Check the map; analyse them as a separate project."
                        % (sinfo["left_out_parts"], sinfo["left_out_km"], sinfo["longest_left_out_km"]))
    if offset_m and offset_m > 0:
        for name, d in (("ctrlL", offset_m), ("ctrlR", -offset_m)):
            c = offset_line(road, d)
            dmin = min_distance(c, road)
            if dmin < 0.6 * offset_m:
                notes.append("control line %s comes within %.0f m of the road on a bend" % (name[-1], dmin))
            lines[name] = cut_bins(c, n, ch0, bin_m / 1000)
    # lon/lat for every segment
    for name, bins in lines.items():
        for b in bins:
            lo, la = utm_to_ll(b["xy"][:, 0], b["xy"][:, 1], zone, north)
            b["ll"] = [[round(float(x), 6), round(float(y), 6)] for x, y in zip(lo, la)]
    return {"zone": zone, "north": north, "epsg": (32600 if north else 32700) + zone,
            "total_km": round(total_km, 2), "from_km": round(k0, 2), "to_km": round(k1, 2),
            "ch0": ch0, "n_bins": n, "offset_m": offset_m, "lines": lines, "notes": notes, "warnings": warnings,
            "full_line_ll": [[round(float(x), 6), round(float(y), 6)] for x, y in
                             zip(*utm_to_ll(*simplify(line, 10).T, zone, north))]}
