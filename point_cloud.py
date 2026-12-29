"""Point store + filter mask + LOD helpers for ARSYSplotQGIS.

Every load builds a ``PointCloudStore``. Two independent budgets:

- ``CLOUD_THRESHOLD`` (40k) — **lean load** only (shell without cloning every
  attribute into a full memory table).
- ``MAX_DISPLAY_POINTS`` (15k) — **Far count-raster** when filtered points
  exceed the marker budget; otherwise near markers (LOD-capped).
- ``DENSITY_MAX_POINTS`` (50k) — Heatmap / dens-input LOD sample.

**Full fidelity** (dock option, default Off) raises the display and density
caps so the full filter is drawn / fed to Processing — lean load unchanged.
Lean load and Far/Near do not imply each other.
"""

from __future__ import annotations

import math
from contextlib import suppress

try:
    import numpy as np
except ImportError:  # pragma: no cover - QGIS ships NumPy
    np = None

# Lean shell + far-raster policy kick in at/above this many points.
CLOUD_THRESHOLD = 40_000
# Max markers drawn on Plan / LONG / TRANS (LOD sample cap).
MAX_DISPLAY_POINTS = 15_000
# Show markers once either view axis is below this fraction of the filtered
# data span. Full-site / Fit stays on the count raster when far applies.
MARKERS_VIEW_FRAC = 0.75
# Count-raster grid: cap on the long side (cells).
AGG_MAX_SIDE = 512
# Max points fed to QGIS Processing KDE (full mask is LOD-sampled above this).
DENSITY_MAX_POINTS = 50_000
# Practical "no cap" for Full fidelity (still finite for APIs that need int).
_UNCAPPED_POINTS = 10**18
# Find / hit caps.
FIND_MAX_HITS = 500
FIND_INDEX_FIELDS = ("id", "quadre", "numero", "material")


def display_point_cap(full_fidelity=False):
    """Marker / Far / 3D budget: 15k normally, uncapped under Full fidelity."""
    return _UNCAPPED_POINTS if full_fidelity else MAX_DISPLAY_POINTS


def density_point_cap(full_fidelity=False):
    """Heatmap dens-input budget: 50k normally, uncapped under Full fidelity."""
    return _UNCAPPED_POINTS if full_fidelity else DENSITY_MAX_POINTS


class PointCloudStore:
    """Parallel arrays for fast XYZ / group filtering."""

    __slots__ = (
        "_fid_map",
        "code_to_label",
        "fids",
        "find_cols",
        "g_orient",
        "g_pend",
        "group_codes",
        "group_labels",
        "n",
        "p2x",
        "p2y",
        "p2z",
        "p3x",
        "p3y",
        "p3z",
        "search_blob",
        "size_ample",
        "size_gruix",
        "size_llarg",
        "x",
        "y",
        "z",
    )

    def __init__(self):
        self.x = None
        self.y = None
        self.z = None
        self.p2x = self.p2y = self.p2z = None
        self.p3x = self.p3y = self.p3z = None
        self.size_llarg = self.size_ample = self.size_gruix = None
        self.g_orient = None
        self.g_pend = None
        self.fids = None
        self.group_codes = None
        self.group_labels = ()
        self.code_to_label = {}
        self.find_cols = {}  # field name → object array of display strings
        self.search_blob = None  # lowercase joined text per point (Find)
        self._fid_map = None
        self.n = 0

    @classmethod
    def from_layer(cls, layer, group_field="group"):
        """Build from a PointZ (or Point) layer; prefers p1x/p1y/p1z fields.

        Also indexes P2/P3, Size mm dims and G_* angles when those fields exist.
        """
        store = cls()
        if layer is None or not layer.isValid() or np is None:
            return store
        names = {f.name() for f in layer.fields()}
        use_p1 = "p1x" in names and "p1y" in names
        has_p2 = all(k in names for k in ("p2x", "p2y", "p2z"))
        has_p3 = all(k in names for k in ("p3x", "p3y", "p3z"))
        gfield = group_field if group_field in names else None
        size_map = None
        with suppress(Exception):
            from . import layers as L

            size_map = L.resolve_size_fields(layer)
        orient_name = "G_orientacio" if "G_orientacio" in names else None
        pend_name = "G_pendent" if "G_pendent" in names else None
        # Index every layer attribute for Find / Point info (no preferred subset).
        find_keys = [f.name() for f in layer.fields()]
        if gfield and gfield not in find_keys:
            find_keys.append(gfield)
        xs, ys, zs, fids, glabs = [], [], [], [], []
        p2x, p2y, p2z, p3x, p3y, p3z = [], [], [], [], [], []
        s_ll, s_am, s_gr = [], [], []
        g_or, g_pe = [], []
        find_bufs = {k: [] for k in find_keys}
        req = None
        with suppress(Exception):
            from qgis.core import QgsFeatureRequest

            req = QgsFeatureRequest()
            subset = []
            if use_p1:
                subset.extend(["p1x", "p1y"])
                if "p1z" in names:
                    subset.append("p1z")
            if has_p2:
                subset.extend(["p2x", "p2y", "p2z"])
            if has_p3:
                subset.extend(["p3x", "p3y", "p3z"])
            if size_map:
                for nm in size_map.values():
                    if nm and nm not in subset:
                        subset.append(nm)
            for nm in (orient_name, pend_name, gfield):
                if nm and nm not in subset:
                    subset.append(nm)
            for k in find_keys:
                if k not in subset:
                    subset.append(k)
            if subset:
                req.setSubsetOfAttributes(subset, layer.fields())
        it = layer.getFeatures(req) if req is not None else layer.getFeatures()

        def _fnum(feat, key):
            if key not in names:
                return float("nan")
            with suppress(TypeError, ValueError, KeyError):
                raw = feat[key]
                if raw in (None, ""):
                    return float("nan")
                v = float(raw)
                return v if _finite(v) else float("nan")
            return float("nan")

        for feat in it:
            x = y = z = None
            if use_p1:
                with suppress(TypeError, ValueError, KeyError):
                    x = float(feat["p1x"])
                    y = float(feat["p1y"])
                    if "p1z" in names:
                        raw = feat["p1z"]
                        z = float(raw) if raw not in (None, "") else 0.0
                    else:
                        z = 0.0
            if x is None or y is None:
                geom = feat.geometry()
                if geom is None or geom.isEmpty():
                    continue
                pt = geom.constGet()
                with suppress(AttributeError, TypeError, ValueError):
                    x = float(pt.x())
                    y = float(pt.y())
                    z = float(pt.z()) if pt.is3D() else 0.0
            if x is None or y is None:
                continue
            if z is None or not _finite(z):
                z = 0.0
            if not (_finite(x) and _finite(y)):
                continue
            xs.append(x)
            ys.append(y)
            zs.append(z)
            fids.append(int(feat.id()))
            if gfield:
                glabs.append(_group_label(feat[gfield]))
            else:
                glabs.append("")
            for k in find_keys:
                with suppress(TypeError, ValueError, KeyError):
                    find_bufs[k].append(_find_cell_text(feat[k]))
                    continue
                find_bufs[k].append("")
            if has_p2 and has_p3:
                p2x.append(_fnum(feat, "p2x"))
                p2y.append(_fnum(feat, "p2y"))
                p2z.append(_fnum(feat, "p2z"))
                p3x.append(_fnum(feat, "p3x"))
                p3y.append(_fnum(feat, "p3y"))
                p3z.append(_fnum(feat, "p3z"))
            if size_map:
                s_ll.append(_fnum(feat, size_map.get("llarg")))
                s_am.append(_fnum(feat, size_map.get("ample")))
                s_gr.append(_fnum(feat, size_map.get("gruix")))
            if orient_name or pend_name:
                g_or.append(_fnum(feat, orient_name) if orient_name else float("nan"))
                g_pe.append(_fnum(feat, pend_name) if pend_name else float("nan"))
        n = len(xs)
        store.n = n
        if n == 0:
            return store
        store.x = np.asarray(xs, dtype=np.float64)
        store.y = np.asarray(ys, dtype=np.float64)
        store.z = np.asarray(zs, dtype=np.float64)
        store.fids = np.asarray(fids, dtype=np.int64)
        labels, codes = _encode_groups(glabs)
        store.group_labels = labels
        store.group_codes = codes
        store.code_to_label = {i: labels[i] for i in range(len(labels))}
        store._set_find_index(find_bufs)
        if has_p2 and has_p3 and p2x:
            store.set_axis_arrays(p2x, p2y, p2z, p3x, p3y, p3z)
        if size_map and s_ll:
            store.set_size_arrays(s_ll, s_am, s_gr)
        if (orient_name or pend_name) and g_or:
            store.set_angle_arrays(g_or, g_pe)
        return store

    @classmethod
    def from_arrays(
        cls,
        x,
        y,
        z,
        group_labels=None,
        fids=None,
        find_cols=None,
        p2=None,
        p3=None,
        size_mm=None,
        g_orient=None,
        g_pend=None,
    ):
        """Build from parallel sequences (Import lean path — no QgsFeatures).

        ``p2`` / ``p3`` are optional ``(x, y, z)`` array triples.
        ``size_mm`` is optional ``{llarg, ample, gruix}`` mm arrays.
        """
        store = cls()
        if np is None or x is None or y is None:
            return store
        xs = np.asarray(x, dtype=np.float64)
        ys = np.asarray(y, dtype=np.float64)
        n = int(xs.size)
        if n < 1 or ys.size != n:
            return store
        zs = (
            np.asarray(z, dtype=np.float64)
            if z is not None
            else np.zeros(n, dtype=np.float64)
        )
        if zs.size != n:
            zs = np.zeros(n, dtype=np.float64)
        store.n = n
        store.x = xs
        store.y = ys
        store.z = zs
        if fids is None:
            store.fids = np.arange(n, dtype=np.int64)
        else:
            store.fids = np.asarray(fids, dtype=np.int64)
        glabs = list(group_labels) if group_labels is not None else [""] * n
        if len(glabs) != n:
            glabs = (list(glabs) + [""] * n)[:n]
        labels, codes = _encode_groups(glabs)
        store.group_labels = labels
        store.group_codes = codes
        store.code_to_label = {i: labels[i] for i in range(len(labels))}
        if find_cols:
            bufs = {}
            for key, vals in find_cols.items():
                seq = list(vals) if vals is not None else []
                if len(seq) != n:
                    seq = (seq + [""] * n)[:n]
                bufs[str(key)] = [_find_cell_text(v) for v in seq]
            store._set_find_index(bufs)
        else:
            # At least searchable group labels.
            store._set_find_index({"material": list(glabs)})
        if p2 is not None or p3 is not None:
            p2 = p2 or (None, None, None)
            p3 = p3 or (None, None, None)
            store.set_axis_arrays(p2[0], p2[1], p2[2], p3[0], p3[1], p3[2])
        if size_mm:
            store.set_size_arrays(
                size_mm.get("llarg"),
                size_mm.get("ample"),
                size_mm.get("gruix"),
            )
        store.set_angle_arrays(g_orient, g_pend)
        return store

    def _set_find_index(self, find_bufs):
        """Build ``find_cols`` + ``search_blob`` from per-field string lists."""
        if np is None or self.n < 1:
            self.find_cols = {}
            self.search_blob = None
            return
        cols = {}
        for key, vals in (find_bufs or {}).items():
            if not vals or len(vals) != self.n:
                continue
            cols[str(key)] = np.asarray(vals, dtype=object)
        self.find_cols = cols
        if not cols:
            # Fallback: group codes → labels + XYZ text.
            blobs = []
            for i in range(self.n):
                lab = self.code_to_label.get(int(self.group_codes[i]), "")
                blobs.append(
                    f"{lab} {self.x[i]:.4f} {self.y[i]:.4f} {self.z[i]:.4f}".lower()
                )
            self.search_blob = np.asarray(blobs, dtype=object)
            return
        blobs = []
        keys = list(cols.keys())
        for i in range(self.n):
            parts = [str(cols[k][i]) for k in keys if cols[k][i]]
            parts.append(f"{float(self.x[i]):.4f}")
            parts.append(f"{float(self.y[i]):.4f}")
            parts.append(f"{float(self.z[i]):.4f}")
            blobs.append(" ".join(parts).lower())
        self.search_blob = np.asarray(blobs, dtype=object)

    def fid_index(self, fid):
        """Cloud index for ``fid``, or None."""
        if self.fids is None or self.n < 1:
            return None
        if self._fid_map is None:
            self._fid_map = {int(f): i for i, f in enumerate(self.fids)}
        return self._fid_map.get(int(fid))

    def attr_field_names(self, group_field="material"):
        """All store-held field names for Find / Point info (schema order)."""
        names = []
        for key in self.find_cols or {}:
            if key not in names:
                names.append(key)
        gkey = group_field or "material"
        if gkey not in names:
            names.append(gkey)
        if self.p2x is not None and self.p3x is not None:
            for key in ("p2x", "p2y", "p2z", "p3x", "p3y", "p3z"):
                if key not in names:
                    names.append(key)
        if (
            self.size_llarg is not None
            and self.size_ample is not None
            and self.size_gruix is not None
        ):
            for key in ("llarg", "ample", "gruix"):
                if key not in names:
                    names.append(key)
        if self.g_orient is not None and "G_orientacio" not in names:
            names.append("G_orientacio")
        if self.g_pend is not None and "G_pendent" not in names:
            names.append("G_pendent")
        return names

    def attrs_at(self, index, group_field="material"):
        """All store-held attributes for Find / Point info (no preferred subset)."""
        i = int(index)
        if i < 0 or i >= self.n:
            return {}
        attrs = {
            "p1x": float(self.x[i]),
            "p1y": float(self.y[i]),
            "p1z": float(self.z[i]),
        }
        lab = self.code_to_label.get(int(self.group_codes[i]), "")
        gkey = group_field or "material"
        attrs[gkey] = lab
        for key, arr in (self.find_cols or {}).items():
            attrs[key] = arr[i]

        def _num(arr):
            if arr is None:
                return None
            with suppress(TypeError, ValueError, IndexError):
                v = float(arr[i])
                if math.isfinite(v):
                    return v
            return None

        if self.p2x is not None and self.p3x is not None:
            for key, arr in (
                ("p2x", self.p2x),
                ("p2y", self.p2y),
                ("p2z", self.p2z),
                ("p3x", self.p3x),
                ("p3y", self.p3y),
                ("p3z", self.p3z),
            ):
                val = _num(arr)
                if val is not None or key not in attrs:
                    attrs[key] = val
        if (
            self.size_llarg is not None
            and self.size_ample is not None
            and self.size_gruix is not None
        ):
            for key, arr in (
                ("llarg", self.size_llarg),
                ("ample", self.size_ample),
                ("gruix", self.size_gruix),
            ):
                val = _num(arr)
                if val is not None or key not in attrs:
                    attrs[key] = val
        if self.g_orient is not None:
            val = _num(self.g_orient)
            if val is not None or "G_orientacio" not in attrs:
                attrs["G_orientacio"] = val
        if self.g_pend is not None:
            val = _num(self.g_pend)
            if val is not None or "G_pendent" not in attrs:
                attrs["G_pendent"] = val
        return attrs

    def has_axes(self):
        """True when at least one row has a finite P2 and P3."""
        if np is None or self.p2x is None or self.p3x is None or self.n < 1:
            return False
        return bool(
            np.any(
                np.isfinite(self.p2x)
                & np.isfinite(self.p2y)
                & np.isfinite(self.p2z)
                & np.isfinite(self.p3x)
                & np.isfinite(self.p3y)
                & np.isfinite(self.p3z)
            )
        )

    def has_size_dims(self):
        """True when llarg/ample/gruix arrays exist with at least one full row."""
        if np is None or self.n < 1:
            return False
        if self.size_llarg is None or self.size_ample is None or self.size_gruix is None:
            return False
        return bool(
            np.any(
                np.isfinite(self.size_llarg)
                & np.isfinite(self.size_ample)
                & np.isfinite(self.size_gruix)
                & (self.size_llarg > 0)
                & (self.size_ample > 0)
                & (self.size_gruix > 0)
            )
        )

    def set_axis_arrays(self, p2x, p2y, p2z, p3x, p3y, p3z):
        """Attach optional P2/P3 float arrays (NaN = missing)."""
        if np is None or self.n < 1:
            return
        def _arr(a):
            if a is None:
                return np.full(self.n, np.nan, dtype=np.float64)
            out = np.asarray(a, dtype=np.float64)
            if out.size != self.n:
                out = np.full(self.n, np.nan, dtype=np.float64)
            return out
        self.p2x, self.p2y, self.p2z = _arr(p2x), _arr(p2y), _arr(p2z)
        self.p3x, self.p3y, self.p3z = _arr(p3x), _arr(p3y), _arr(p3z)

    def set_size_arrays(self, llarg=None, ample=None, gruix=None):
        """Attach optional Size dims in millimetres (NaN = missing)."""
        if np is None or self.n < 1:
            return
        def _arr(a):
            if a is None:
                return None
            out = np.asarray(a, dtype=np.float64)
            if out.size != self.n:
                return None
            return out
        self.size_llarg = _arr(llarg)
        self.size_ample = _arr(ample)
        self.size_gruix = _arr(gruix)

    def set_angle_arrays(self, orient=None, pend=None):
        """Optional G_orientacio / G_pendent (degrees; NaN = missing)."""
        if np is None or self.n < 1:
            return
        def _arr(a):
            if a is None:
                return None
            out = np.asarray(a, dtype=np.float64)
            if out.size != self.n:
                return None
            return out
        self.g_orient = _arr(orient)
        self.g_pend = _arr(pend)

    def corridor_mask(self, mask, frame, wide_m):
        """Boolean mask: filter mask ∩ profile corridor (vectorised)."""
        if np is None or self.n < 1 or mask is None or frame is None:
            return np.zeros(self.n, dtype=bool) if np is not None else None
        try:
            ax, ay, c, s, length = frame
            half = max(0.0, float(wide_m or 0.0)) * 0.5
            ax, ay, c, s, length = float(ax), float(ay), float(c), float(s), float(length)
        except (TypeError, ValueError):
            return np.zeros(self.n, dtype=bool)
        if half <= 0.0 or length <= 0.0:
            return np.zeros(self.n, dtype=bool)
        dx = self.x - ax
        dy = self.y - ay
        u = dx * c + dy * s
        v = -dx * s + dy * c
        return (
            np.asarray(mask, dtype=bool)
            & (u >= 0.0)
            & (u <= length)
            & (np.abs(v) <= half)
        )

    def corridor_indices(self, mask, frame, wide_m, max_points=None):
        """Indices in filter ∩ corridor; optional LOD cap."""
        cm = self.corridor_mask(mask, frame, wide_m)
        if cm is None or not np.any(cm):
            return np.asarray([], dtype=np.int64)
        if max_points is not None and int(np.count_nonzero(cm)) > int(max_points):
            return self.lod_indices(cm, int(max_points))
        return np.flatnonzero(cm)

    def nearest_hv(self, mask, map_h, map_v, mode="plan", z_stretch=1.0, tol=None):
        """Nearest masked point in projected (h,v). Returns ``(index, d2)`` or None."""
        if self.n < 1 or mask is None or np is None:
            return None
        try:
            mh = float(map_h)
            mv = float(map_v)
        except (TypeError, ValueError):
            return None
        if tol is None or tol <= 0:
            tol = 1.0
        h0, h1 = mh - tol, mh + tol
        v0, v1 = mv - tol, mv + tol
        idxs = self.indices_in_rect(mask, h0, h1, v0, v1, mode=mode, z_stretch=z_stretch)
        if idxs.size < 1:
            return None
        h, v = _project_hv(self, mode, z_stretch)
        if h is None:
            return None
        dh = h[idxs] - mh
        dv = v[idxs] - mv
        d2 = dh * dh + dv * dv
        j = int(np.argmin(d2))
        best = float(d2[j])
        if best > tol * tol:
            return None
        return int(idxs[j]), best

    def find_matches(self, mask, tokens, match_or=False, limit=FIND_MAX_HITS):
        """Indices whose ``search_blob`` matches Find tokens (AND/OR).

        Uses a cheap substring pre-filter before whole-token regex so large
        tables stay responsive (regex-only over 300k rows looked like Find
        was broken).
        """
        if self.n < 1 or mask is None or np is None or not tokens:
            return np.asarray([], dtype=np.int64)
        blob = self.search_blob
        if blob is None:
            return np.asarray([], dtype=np.int64)
        idx = np.flatnonzero(mask)
        toks = [str(t).lower() for t in tokens if t]
        if not toks:
            return np.asarray([], dtype=np.int64)
        lim = int(limit)
        hits = []
        # Single-token exact match on indexed columns first (id / quadre / …).
        if len(toks) == 1:
            t0 = toks[0]
            for _key, arr in (self.find_cols or {}).items():
                for i in idx:
                    cell = str(arr[int(i)] or "").strip().lower()
                    if cell == t0:
                        hits.append(int(i))
                        if len(hits) >= lim:
                            return np.asarray(hits, dtype=np.int64)
            if hits:
                return np.asarray(hits, dtype=np.int64)
        for i in idx:
            text = blob[int(i)]
            if not text:
                continue
            # Substring gate before whole-token regex (major speedup on big N).
            if match_or:
                if not any(t in text for t in toks):
                    continue
                ok = any(_token_in_blob(text, t) for t in toks)
            else:
                if not all(t in text for t in toks):
                    continue
                ok = all(_token_in_blob(text, t) for t in toks)
            if ok:
                hits.append(int(i))
                if len(hits) >= lim:
                    break
        return np.asarray(hits, dtype=np.int64)

    def cell_window_at(
        self, mask, map_h, map_v, mode="plan", z_stretch=1.0, max_side=AGG_MAX_SIDE
    ):
        """Axis-aligned window of the count-grid cell under ``(map_h, map_v)``.

        Same binning as ``aggregate_count_grid`` (no histogram rebuild).
        Returns ``(h0, h1, v0, v1)`` or None if outside / empty.
        """
        if self.n < 1 or mask is None or np is None:
            return None
        idx = np.flatnonzero(mask)
        if idx.size < 1:
            return None
        h, v = _project_hv(self, mode, z_stretch)
        if h is None:
            return None
        hx = h[idx]
        vy = v[idx]
        xmin, xmax = float(hx.min()), float(hx.max())
        ymin, ymax = float(vy.min()), float(vy.max())
        if xmin == xmax:
            xmin -= 0.5
            xmax += 0.5
        if ymin == ymax:
            ymin -= 0.5
            ymax += 0.5
        span_h = xmax - xmin
        span_v = ymax - ymin
        if span_h >= span_v:
            nw = max_side
            nh = max(8, round(max_side * span_v / span_h))
        else:
            nh = max_side
            nw = max(8, round(max_side * span_h / span_v))
        try:
            mh = float(map_h)
            mv = float(map_v)
        except (TypeError, ValueError):
            return None
        if mh < xmin or mh > xmax or mv < ymin or mv > ymax:
            return None
        col = int((mh - xmin) / span_h * nw)
        row_from_south = int((mv - ymin) / span_v * nh)
        col = max(0, min(nw - 1, col))
        row_from_south = max(0, min(nh - 1, row_from_south))
        h0 = xmin + col * span_h / nw
        h1 = xmin + (col + 1) * span_h / nw
        v0 = ymin + row_from_south * span_v / nh
        v1 = ymin + (row_from_south + 1) * span_v / nh
        return h0, h1, v0, v1

    def extent(self):
        """Return ``{x,y,z: (lo, hi)}`` or None if empty."""
        if self.n < 1 or self.x is None:
            return None

        def span(a):
            lo = float(np.min(a))
            hi = float(np.max(a))
            if lo == hi:
                return (lo - 0.5, hi + 0.5)
            return (lo, hi)

        return {"x": span(self.x), "y": span(self.y), "z": span(self.z)}

    def compute_mask(self, ranges, active_groups=None):
        """Boolean mask for XYZ window + optional group set.

        ``active_groups`` None = all groups; empty set = nothing visible.
        """
        if self.n < 1 or self.x is None or np is None:
            return None
        mask = np.ones(self.n, dtype=bool)
        if ranges:
            for key, arr in (("x", self.x), ("y", self.y), ("z", self.z)):
                if key not in ranges:
                    continue
                lo, hi = ranges[key]
                lo = float(lo)
                hi = float(hi)
                if lo > hi:
                    lo, hi = hi, lo
                mask &= (arr >= lo) & (arr <= hi)
        if active_groups is not None:
            if not active_groups:
                mask[:] = False
            else:
                wanted = {str(g) for g in active_groups}
                # Map labels → codes present in this cloud.
                code_ok = [
                    i
                    for i, lab in enumerate(self.group_labels)
                    if lab in wanted
                ]
                if not code_ok:
                    mask[:] = False
                else:
                    mask &= np.isin(self.group_codes, np.asarray(code_ok, dtype=np.int32))
        return mask

    def lod_indices(self, mask, max_points=MAX_DISPLAY_POINTS):
        """Spatially binned sample of ``mask`` (stable-ish: first hit per cell)."""
        if self.n < 1 or mask is None or np is None:
            return np.asarray([], dtype=np.int64)
        idx = np.flatnonzero(mask)
        if idx.size <= max_points:
            return idx
        xs = self.x[idx]
        ys = self.y[idx]
        # ~sqrt(max) × sqrt(max) cells; one representative each.
        side = max(8, int(np.ceil(np.sqrt(float(max_points)))))
        xmin, xmax = float(xs.min()), float(xs.max())
        ymin, ymax = float(ys.min()), float(ys.max())
        dx = (xmax - xmin) or 1.0
        dy = (ymax - ymin) or 1.0
        ix = np.minimum(((xs - xmin) / dx * side).astype(np.int32), side - 1)
        iy = np.minimum(((ys - ymin) / dy * side).astype(np.int32), side - 1)
        cell = ix * side + iy
        # First index per cell (NumPy 1.9+).
        order = np.argsort(cell, kind="mergesort")
        cell_sorted = cell[order]
        first = np.ones(cell_sorted.size, dtype=bool)
        first[1:] = cell_sorted[1:] != cell_sorted[:-1]
        picked = order[first]
        if picked.size > max_points:
            # Uniform stride if still over budget.
            step = int(np.ceil(picked.size / float(max_points)))
            picked = picked[::step][:max_points]
        return idx[picked]

    def visible_count(self, mask):
        if mask is None or np is None:
            return 0
        return int(np.count_nonzero(mask))

    def indices_in_rect(self, mask, h0, h1, v0, v1, mode="plan", z_stretch=1.0):
        """Indices of ``mask`` whose projected (h,v) fall in the rectangle."""
        if self.n < 1 or mask is None or np is None:
            return np.asarray([], dtype=np.int64)
        h, v = _project_hv(self, mode, z_stretch)
        if h is None:
            return np.asarray([], dtype=np.int64)
        lo_h, hi_h = (float(h0), float(h1)) if h0 <= h1 else (float(h1), float(h0))
        lo_v, hi_v = (float(v0), float(v1)) if v0 <= v1 else (float(v1), float(v0))
        local = mask & (h >= lo_h) & (h <= hi_h) & (v >= lo_v) & (v <= hi_v)
        return np.flatnonzero(local)


def wants_lean_load(n, threshold=CLOUD_THRESHOLD):
    """True when import/layer attach should use a lean shell (no full clone)."""
    return bool(np is not None and int(n or 0) >= int(threshold))


def wants_far_raster(visible_count, max_points=MAX_DISPLAY_POINTS):
    """True when filtered points exceed the marker budget (use count raster)."""
    return bool(np is not None and int(visible_count or 0) > int(max_points))


def view_wants_markers(view_rect, data_hv_span, frac=MARKERS_VIEW_FRAC):
    """True when the view is zoomed in enough to prefer markers over count-far.

    ``view_rect`` = (h0, h1, v0, v1); ``data_hv_span`` = ((h_lo, h_hi), (v_lo, v_hi)).
    """
    if view_rect is None or data_hv_span is None:
        return False
    try:
        h0, h1, v0, v1 = view_rect
        (dh0, dh1), (dv0, dv1) = data_hv_span
        vw = abs(float(h1) - float(h0))
        vh = abs(float(v1) - float(v0))
        dw = abs(float(dh1) - float(dh0)) or 1.0
        dh = abs(float(dv1) - float(dv0)) or 1.0
        f = float(frac)
    except (TypeError, ValueError):
        return False
    # Either axis clearly tighter than the data → user has zoomed in.
    return (vw < f * dw) or (vh < f * dh)


def data_hv_span(cloud, mask, mode="plan", z_stretch=1.0, profile=None):
    """Axis-aligned span of masked points in projected (h, v).

    With ``profile`` (corridor frame + wide_m + projection), LONG/TRANS use
    hybrid plan-axis or local U/V metres — same space as
    ``fill_section_layer_profile``.
    """
    if cloud is None or cloud.n < 1 or mask is None or np is None:
        return None
    mode = str(mode or "plan").lower()
    if profile and mode in ("long", "trans"):
        return _profile_hv_span(cloud, mask, mode, z_stretch, profile)
    h, v = _project_hv(cloud, mode, z_stretch)
    if h is None:
        return None
    idx = np.flatnonzero(mask)
    if idx.size < 1:
        return None
    hx = h[idx]
    vy = v[idx]
    return (float(hx.min()), float(hx.max())), (float(vy.min()), float(vy.max()))


def _profile_hv_span(cloud, mask, mode, z_stretch, profile):
    """Corridor span in LONG/TRANS pane metres (hybrid plan-axis or local U/V × Z)."""
    from . import profile as P

    if cloud is None or mask is None or np is None or not profile:
        return None
    frame = profile.get("frame")
    try:
        wide_m = float(profile.get("wide_m") or 0.0)
    except (TypeError, ValueError):
        wide_m = 0.0
    if frame is None or wide_m <= 0.0:
        return None
    proj = P.normalize_projection(profile.get("projection"))
    try:
        stretch = max(1.0, float(z_stretch or 1.0))
    except (TypeError, ValueError):
        stretch = 1.0
    idxs = cloud.corridor_indices(mask, frame, wide_m, max_points=None)
    hs = []
    zs = []
    if idxs is not None and len(idxs) >= 1:
        for i in idxs:
            i = int(i)
            x = float(cloud.x[i])
            y = float(cloud.y[i])
            z = float(cloud.z[i]) * stretch
            h = P.section_h(mode, x, y, frame, projection=proj)
            if h is None:
                continue
            hs.append(float(h))
            zs.append(z)
    ha, hb = P.endpoint_hs_for_mode(frame, mode, projection=proj)
    for v in (ha, hb):
        if v is not None:
            hs.append(float(v))
    # Local: frame the full cut, not only the find cluster.
    # TRANS must read as Wide (V = ±Wide/2); LONG as A→B length (U = 0…L).
    if proj == P.PROJECTION_LOCAL:
        if mode == "trans":
            half = 0.5 * float(wide_m)
            hs.extend((-half, half))
        elif mode == "long" and frame is not None:
            hs.extend((0.0, float(frame[4])))
    if not hs:
        return None
    z0 = min(zs) if zs else 0.0
    z1 = max(zs) if zs else 1.0 * stretch
    if z1 <= z0:
        z1 = z0 + 1.0 * stretch
    return (min(hs), max(hs)), (z0, z1)


def _project_hv(cloud, mode, z_stretch=1.0):
    """Site-frame projection (no Profile remap). LONG=X×Z, TRANS=Y×Z."""
    if cloud is None or cloud.n < 1 or np is None:
        return None, None
    try:
        stretch = max(1.0, float(z_stretch or 1.0))
    except (TypeError, ValueError):
        stretch = 1.0
    mode = str(mode or "plan").lower()
    if mode == "long":
        return cloud.x, cloud.z * stretch
    if mode == "trans":
        return cloud.y, cloud.z * stretch
    return cloud.x, cloud.y


def aggregate_count_grid(cloud, mask, mode="plan", z_stretch=1.0, max_side=AGG_MAX_SIDE):
    """2D histogram of masked points → (grid[row0=north], xmin, ymin, xmax, ymax).

    ``mode``: ``plan`` (x,y), ``long`` (x, z·stretch), ``trans`` (y, z·stretch).
    """
    if cloud is None or cloud.n < 1 or mask is None or np is None:
        return None
    idx = np.flatnonzero(mask)
    if idx.size < 1:
        return None
    h, v = _project_hv(cloud, mode, z_stretch)
    if h is None:
        return None
    hx = h[idx]
    vy = v[idx]
    xmin, xmax = float(hx.min()), float(hx.max())
    ymin, ymax = float(vy.min()), float(vy.max())
    if xmin == xmax:
        xmin -= 0.5
        xmax += 0.5
    if ymin == ymax:
        ymin -= 0.5
        ymax += 0.5
    span_h = xmax - xmin
    span_v = ymax - ymin
    if span_h >= span_v:
        nw = max_side
        nh = max(8, round(max_side * span_v / span_h))
    else:
        nh = max_side
        nw = max(8, round(max_side * span_h / span_v))
    # histogram2d: rows = y bins from ymin→ymax; flip so row0 = north (ymax).
    grid, _xe, _ye = np.histogram2d(
        hx,
        vy,
        bins=(nw, nh),
        range=((xmin, xmax), (ymin, ymax)),
    )
    grid = np.ascontiguousarray(grid.T[::-1], dtype=np.float32)
    return grid, xmin, ymin, xmax, ymax


def build_count_raster_layer(
    cloud,
    mask,
    mode="plan",
    z_stretch=1.0,
    crs=None,
    name="cloud-count",
    path=None,
):
    """Write a temporary GeoTIFF count raster and return a ``QgsRasterLayer``."""
    packed = aggregate_count_grid(cloud, mask, mode=mode, z_stretch=z_stretch)
    if packed is None:
        return None, None
    grid, xmin, ymin, xmax, ymax = packed
    nh, nw = grid.shape
    if nh < 1 or nw < 1:
        return None, None
    import os
    import tempfile

    from qgis.core import QgsRasterLayer

    if not path:
        fd, path = tempfile.mkstemp(prefix="arsys_cloud_", suffix=".tif")
        os.close(fd)
    try:
        from osgeo import gdal, osr
    except ImportError:
        return None, None

    px = (xmax - xmin) / float(nw)
    py = (ymax - ymin) / float(nh)
    driver = gdal.GetDriverByName("GTiff")
    if driver is None:
        return None, None
    ds = driver.Create(path, nw, nh, 1, gdal.GDT_Float32, options=["COMPRESS=LZW"])
    if ds is None:
        return None, None
    # GDAL geotransform: top-left; row0 = north = ymax.
    ds.SetGeoTransform((xmin, px, 0.0, ymax, 0.0, -py))
    if crs is not None:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            wkt = crs.toWkt() if hasattr(crs, "toWkt") else ""
            if wkt:
                srs = osr.SpatialReference()
                srs.ImportFromWkt(wkt)
                ds.SetProjection(srs.ExportToWkt())
    band = ds.GetRasterBand(1)
    band.WriteArray(grid)
    band.SetNoDataValue(0.0)
    band.FlushCache()
    ds.FlushCache()
    ds = None

    rlayer = QgsRasterLayer(path, name)
    if not rlayer.isValid():
        return None, path
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        # Always pin the data CRS — GDAL may leave an invalid/empty CRS.
        if crs is not None and crs.isValid():
            rlayer.setCrs(crs)
    rlayer.setCustomProperty("arsysplotqgis", "cloud-count")
    # Hide empty cells (0 = NoData already); style as a soft count ramp.
    with suppress(Exception):
        from . import density as D

        D.style_heatmap(
            rlayer,
            opacity=0.72,
            scheme="viridis",
            levels=8,
            clip_min=1.0,
            clip_max=None,
            fill="bands",
            invert=False,
        )
    return rlayer, path


def mirror_count_raster_layer(
    src_layer,
    flip_h=False,
    flip_v=False,
    crs=None,
    name=None,
    path=None,
):
    """Copy a count GeoTIFF with axes mirrored about 0 (map / Flip space).

    QGIS often fails to reproject GeoTIFFs through a ``DERIVEDPROJCRS`` affine
    Flip, especially Flip V. Baking the mirror into the geotransform + pixels
    and assigning the canvas destination CRS avoids that path entirely — Flip
    stays a view transform and far mode can keep the count raster.
    """
    if src_layer is None or not (flip_h or flip_v):
        return src_layer, None
    import os
    import tempfile

    from qgis.core import QgsRasterLayer

    try:
        from osgeo import gdal, osr
    except ImportError:
        return None, None

    src_path = ""
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        src_path = str(src_layer.source() or "")
    if not src_path or not os.path.isfile(src_path):
        return None, None

    ds_in = gdal.Open(src_path)
    if ds_in is None:
        return None, None
    band_in = ds_in.GetRasterBand(1)
    arr = band_in.ReadAsArray()
    if arr is None:
        ds_in = None
        return None, None
    gt = ds_in.GetGeoTransform()
    ds_in = None
    # GDAL: (xmin, px, 0, ymax, 0, -py) — row0 = north.
    xmin = float(gt[0])
    px = float(gt[1])
    ymax = float(gt[3])
    py = abs(float(gt[5])) if abs(float(gt[5])) > 0 else 1.0
    nh, nw = int(arr.shape[0]), int(arr.shape[1])
    xmax = xmin + nw * px
    ymin = ymax - nh * py

    if flip_h:
        arr = arr[:, ::-1]
        xmin, xmax = -xmax, -xmin
    if flip_v:
        arr = arr[::-1, :]
        ymin, ymax = -ymax, -ymin

    if not path:
        fd, path = tempfile.mkstemp(prefix="arsys_cloud_flip_", suffix=".tif")
        os.close(fd)
    driver = gdal.GetDriverByName("GTiff")
    if driver is None:
        return None, None
    ds = driver.Create(
        path, nw, nh, 1, gdal.GDT_Float32, options=["COMPRESS=LZW"]
    )
    if ds is None:
        return None, None
    ds.SetGeoTransform((xmin, px, 0.0, ymax, 0.0, -py))
    if crs is not None:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            wkt = crs.toWkt() if hasattr(crs, "toWkt") else ""
            if wkt:
                srs = osr.SpatialReference()
                srs.ImportFromWkt(wkt)
                ds.SetProjection(srs.ExportToWkt())
    band = ds.GetRasterBand(1)
    band.WriteArray(np.ascontiguousarray(arr, dtype=np.float32))
    band.SetNoDataValue(0.0)
    band.FlushCache()
    ds.FlushCache()
    ds = None

    out_name = name or (src_layer.name() + " · flip")
    rlayer = QgsRasterLayer(path, out_name)
    if not rlayer.isValid():
        return None, path
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        if crs is not None and crs.isValid():
            rlayer.setCrs(crs)
    rlayer.setCustomProperty("arsysplotqgis", "cloud-count-flip")
    with suppress(Exception):
        from . import density as D

        D.style_heatmap(
            rlayer,
            opacity=0.72,
            scheme="viridis",
            levels=8,
            clip_min=1.0,
            clip_max=None,
            fill="bands",
            invert=False,
        )
    return rlayer, path


def make_density_input_layer(name, crs=None):
    """Minimal Point memory layer for Processing heatmap (geometry only)."""
    from qgis.core import QgsVectorLayer

    auth = ""
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        if crs is not None and crs.isValid():
            auth = crs.authid() or ""
    uri = f"Point?crs={auth}" if auth else "Point"
    layer = QgsVectorLayer(uri, name, "memory")
    if not layer.isValid():
        layer = QgsVectorLayer("Point", name, "memory")
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        if crs is not None and crs.isValid():
            layer.setCrs(crs)
    layer.setCustomProperty("arsysplotqgis", "cloud-density-input")
    return layer


def fill_density_input_layer(
    layer, cloud, mask, mode="plan", z_stretch=1.0, max_points=DENSITY_MAX_POINTS,
):
    """Load masked points into ``layer`` for Processing KDE / density grid.

    ``mode`` plan → (x,y); long → (x, z·stretch); trans → (y, z·stretch).
    Geometry only (no attributes). Above ``max_points`` the mask is
    LOD-sampled — QGIS heatmapkernel cannot ingest hundreds of thousands
    of memory features reliably.
    """
    if layer is None or cloud is None or cloud.n < 1 or mask is None or np is None:
        return 0
    from qgis.core import QgsFeature, QgsGeometry, QgsPointXY

    _clear_features(layer)
    n_mask = int(np.count_nonzero(mask))
    if n_mask < 1:
        layer.updateExtents()
        layer.triggerRepaint()
        return 0
    try:
        cap = int(max_points) if max_points is not None else int(DENSITY_MAX_POINTS)
    except (TypeError, ValueError):
        cap = int(DENSITY_MAX_POINTS)
    if cap < 1:
        cap = int(DENSITY_MAX_POINTS)
    if n_mask > cap:
        idx = cloud.lod_indices(mask, cap)
    else:
        idx = np.flatnonzero(mask)
    if idx.size < 1:
        layer.updateExtents()
        layer.triggerRepaint()
        return 0
    h, v = _project_hv(cloud, mode, z_stretch)
    if h is None:
        return 0
    prov = layer.dataProvider()
    feats = []
    batch = 8000
    for i in idx:
        i = int(i)
        feat = QgsFeature()
        # 2D Point layer: PointXY avoids silent PointZ reject on addFeatures.
        feat.setGeometry(
            QgsGeometry.fromPointXY(QgsPointXY(float(h[i]), float(v[i])))
        )
        feats.append(feat)
        if len(feats) >= batch:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                prov.addFeatures(feats)
            feats = []
    if feats:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            prov.addFeatures(feats)
    layer.updateExtents()
    layer.triggerRepaint()
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        return int(layer.featureCount() or 0)
    return 0


def fill_plan_layer(layer, cloud, indices, group_field="group"):
    """Replace ``layer`` features with PointZ samples from ``cloud[indices]``."""
    if layer is None or cloud is None or cloud.n < 1:
        return 0
    from qgis.core import QgsFeature, QgsGeometry, QgsPoint

    _clear_features(layer)
    if indices is None or len(indices) < 1:
        layer.updateExtents()
        layer.triggerRepaint()
        return 0
    g_idx = layer.fields().indexOf(group_field)
    feats = []
    for i in indices:
        i = int(i)
        feat = QgsFeature(layer.fields())
        feat.setGeometry(
            QgsGeometry(
                QgsPoint(
                    float(cloud.x[i]),
                    float(cloud.y[i]),
                    float(cloud.z[i]),
                )
            )
        )
        if g_idx >= 0:
            lab = cloud.code_to_label.get(int(cloud.group_codes[i]), "")
            feat.setAttribute(g_idx, lab)
        # Keep p1* in sync when present (exports / tools).
        for name, val in (
            ("p1x", float(cloud.x[i])),
            ("p1y", float(cloud.y[i])),
            ("p1z", float(cloud.z[i])),
        ):
            j = layer.fields().indexOf(name)
            if j >= 0:
                feat.setAttribute(j, val)
        feats.append(feat)
    if feats:
        layer.dataProvider().addFeatures(feats)
    layer.updateExtents()
    layer.triggerRepaint()
    return len(feats)


def fill_section_layer(layer, cloud, indices, mode, z_stretch=1.0, group_field="group"):
    """Project samples to LONG (x,z) or TRANS (y,z) display metres."""
    if layer is None or cloud is None or cloud.n < 1:
        return 0
    from qgis.core import QgsFeature, QgsGeometry, QgsPoint

    _clear_features(layer)
    if indices is None or len(indices) < 1:
        layer.updateExtents()
        layer.triggerRepaint()
        return 0
    try:
        stretch = float(z_stretch or 1.0)
    except (TypeError, ValueError):
        stretch = 1.0
    stretch = max(stretch, 1.0)
    g_idx = layer.fields().indexOf(group_field)
    feats = []
    for i in indices:
        i = int(i)
        h = float(cloud.x[i] if mode == "long" else cloud.y[i])
        z_disp = float(cloud.z[i]) * stretch
        feat = QgsFeature(layer.fields())
        feat.setGeometry(QgsGeometry(QgsPoint(h, z_disp)))
        if g_idx >= 0:
            lab = cloud.code_to_label.get(int(cloud.group_codes[i]), "")
            feat.setAttribute(g_idx, lab)
        feats.append(feat)
    if feats:
        layer.dataProvider().addFeatures(feats)
    with suppress(Exception):
        layer.setCustomProperty("arsysplotqgis_z_stretch", f"{stretch:.6g}")
        layer.setCustomProperty("arsysplotqgis_profile", "0")
    layer.updateExtents()
    layer.triggerRepaint()
    return len(feats)



def fill_section_layer_profile(
    layer, cloud, indices, mode, z_stretch=1.0, profile=None, group_field="group",
):
    """Profile LONG/TRANS markers from store indices (corridor already applied)."""
    if layer is None or cloud is None or cloud.n < 1:
        return 0
    from qgis.core import QgsFeature, QgsGeometry, QgsPoint, QgsRectangle

    from . import profile as P

    _clear_features(layer)
    if indices is None or len(indices) < 1 or not profile:
        layer.updateExtents()
        layer.triggerRepaint()
        return 0
    frame = profile.get("frame")
    if frame is None:
        layer.updateExtents()
        layer.triggerRepaint()
        return 0
    proj = P.normalize_projection(profile.get("projection"))
    try:
        stretch = float(z_stretch or 1.0)
    except (TypeError, ValueError):
        stretch = 1.0
    stretch = max(stretch, 1.0)
    g_idx = layer.fields().indexOf(group_field)
    feats = []
    hs = []
    zs = []
    for i in indices:
        i = int(i)
        x = float(cloud.x[i])
        y = float(cloud.y[i])
        z = float(cloud.z[i])
        h = P.section_h(mode, x, y, frame, projection=proj)
        if h is None:
            continue
        z_disp = z * stretch
        feat = QgsFeature(layer.fields())
        feat.setGeometry(QgsGeometry(QgsPoint(float(h), z_disp)))
        if g_idx >= 0:
            lab = cloud.code_to_label.get(int(cloud.group_codes[i]), "")
            feat.setAttribute(g_idx, lab)
        feats.append(feat)
        hs.append(float(h))
        zs.append(z_disp)
    if feats:
        layer.dataProvider().addFeatures(feats)
    long_ax, _ll, trans_ax, _tl = P.section_axis_labels(frame, projection=proj)
    with suppress(Exception):
        layer.setCustomProperty("arsysplotqgis_z_stretch", f"{stretch:.6g}")
        layer.setCustomProperty("arsysplotqgis_profile", "1")
        layer.setCustomProperty("arsysplotqgis_profile_projection", proj)
        if mode == "long":
            layer.setCustomProperty("arsysplotqgis_profile_long_axis", long_ax)
        else:
            layer.setCustomProperty("arsysplotqgis_profile_trans_axis", trans_ax)
    # Feature bbox first; then force corridor span (Local ±Wide/2 / 0…L).
    # updateExtents() after setExtent would discard that forced frame.
    layer.updateExtents()
    with suppress(Exception):
        ha, hb = P.endpoint_hs_for_mode(frame, mode, projection=proj)
        xs = [float(v) for v in (ha, hb) if v is not None]
        xs.extend(hs)
        if proj == P.PROJECTION_LOCAL:
            try:
                wide_m = float(profile.get("wide_m") or 0.0)
            except (TypeError, ValueError):
                wide_m = 0.0
            if mode == "trans" and wide_m > 0.0:
                half = 0.5 * wide_m
                xs.extend((-half, half))
            elif mode == "long" and frame is not None:
                xs.extend((0.0, float(frame[4])))
        z0 = min(zs) if zs else 0.0
        z1 = max(zs) if zs else 1.0
        if z1 <= z0:
            z0, z1 = 0.0, 1.0
        if xs:
            # Local: nest true U/V corridor inside whole metres (metric ticks).
            span = P.round_axis_bounds(min(xs), max(xs))
            if span is not None:
                layer.setExtent(QgsRectangle(span[0], z0, span[1], z1))
    layer.triggerRepaint()
    return len(feats)



def _clear_features(layer):
    from qgis.core import QgsFeatureRequest

    prov = layer.dataProvider()
    ids = [
        f.id()
        for f in layer.getFeatures(
            QgsFeatureRequest().setFlags(QgsFeatureRequest.Flag.NoGeometry)
        )
    ]
    if ids:
        prov.deleteFeatures(ids)


def _finite(v):
    try:
        f = float(v)
        return math.isfinite(f)
    except (TypeError, ValueError):
        return False


def _group_label(value):
    if value is None:
        return "(empty)"
    if isinstance(value, float) and math.isnan(value):
        return "(empty)"
    s = str(value).strip()
    return s if s else "(empty)"


def _find_cell_text(value):
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    with suppress(Exception):
        from qgis.core import NULL

        if value is not None and (value is NULL or value == NULL):
            return ""
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        if hasattr(value, "isNull") and value.isNull():
            return ""
    return str(value).strip()


def _token_in_blob(blob, token):
    """Whole-token match inside a lowercase search blob (Find parity)."""
    import re

    re_pat = r"(^|[^a-z0-9])" + re.escape(str(token)) + r"(?![a-z0-9])"
    return re.search(re_pat, blob) is not None


def _encode_groups(labels):
    """Return (unique_labels_tuple, int32 codes)."""
    uniq = []
    index = {}
    codes = np.empty(len(labels), dtype=np.int32)
    for i, lab in enumerate(labels):
        if lab not in index:
            index[lab] = len(uniq)
            uniq.append(lab)
        codes[i] = index[lab]
    return tuple(uniq), codes
