# -*- coding: utf-8 -*-
"""Plan / section Flip as a single view-transform contract.

Flip is **orthogonal** to cloud LOD (far = count raster, near = markers) and
to Point → Model styling. Those policies must not branch on Flip flags.

Invariants
----------
1. **State key** = ``(src_crs_id, flip_h, flip_v)``. This — not ``toWkt()`` /
   ``authid()`` — decides whether the canvas destination CRS must change.
   Distinct DERIVEDPROJCRS affines (H vs H+V) often collapse under bare WKT
   comparison in QGIS; trusting that comparison broke Flip V after Flip H.
2. **Canvas destination CRS** is updated iff ``pane._flip_crs_applied_key``
   differs from the current state key. Always record the key after apply.
3. **Data ↔ map** is an involution about the origin when Flip is active
   (``_flip_crs_active``). Overlay labels and Fit use the same mapping.
4. **Count rasters** under Flip are baked into map space and tagged with the
   destination CRS (custom property ``cloud-count-flip``). GeoTIFF reprojection
   through DERIVEDPROJCRS is not relied upon.
5. **Inheritance:** Plan owns Flip X/Y. Section panes inherit the Plan flip of
   the **plan axis currently on H** (LONG/TRANS may swap X↔Y under Profile).
   **Z is never flipped.**
6. **Fit footprints** stay in data CRS (base count raster). Map framing goes
   through ``data_extent_to_map`` / ``fit_extent_for_canvas`` once.
7. **View preservation:** Flip never owns Fit/LOD. Before CRS rebuild, capture
   the canvas view as **data-space** rects (``capture_view``); after layers /
   CRS are live, ``restore_view`` maps them back. Do not clear ``_user_view``
   or call ``fit_data_extent`` as a Flip side effect when the user had zoomed.

Call sites (PlotPane / dock / Zoom) must go through this module for CRS apply,
invalidation, axis inheritance, view capture/restore, and Flip-baked rasters —
not ad-hoc copies.
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass

from qgis.core import QgsCoordinateReferenceSystem, QgsRectangle


FLIP_RASTER_PROP = "cloud-count-flip"


def _src_crs_id(crs):
    """Stable short id for cache keys (authid, else WKT2 head)."""
    if crs is None:
        return ""
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        auth = crs.authid()
        if auth:
            return str(auth)
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        wkt = crs.toWkt(QgsCoordinateReferenceSystem.WKT2_2019) or ""
        if wkt:
            return wkt[:160]
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        return str(crs.toWkt() or "")[:160]
    return ""


def local_metre_crs(name="ARSYs data"):
    """Engineering metre fallback when the excavation layer has no CRS."""
    crs = QgsCoordinateReferenceSystem()
    safe = str(name).replace('"', "")
    wkt = (
        f'ENGCRS["{safe}",EDATUM["Unknown engineering datum"],'
        'CS[Cartesian,2],AXIS["X",east,ORDER[1]],AXIS["Y",north,ORDER[2]],'
        'LENGTHUNIT["metre",1]]'
    )
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        if crs.createFromWkt(wkt) and crs.isValid():
            return crs
    return QgsCoordinateReferenceSystem()


def resolve_src_crs(data_crs=None, crs_layer=None):
    """Excavation data CRS — never a Flip-baked count raster CRS."""
    src = None
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        if data_crs is not None and data_crs.isValid():
            src = data_crs
    if src is None or not src.isValid():
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if crs_layer is not None:
                prop = str(crs_layer.customProperty("arsysplotqgis") or "")
                if prop != FLIP_RASTER_PROP:
                    c = crs_layer.crs()
                    if c is not None and c.isValid():
                        src = c
    if src is None or not src.isValid():
        src = local_metre_crs("ARSYs data")
    return src


def derived_crs(src_crs, flip_h, flip_v, name="ARSYs flip"):
    """Destination CRS mirroring map axes about the origin (EPSG:9624).

    Plain ``+proj=affine`` ops on the project context are ignored by QGIS; a
    WKT2 ``DERIVEDPROJCRS`` with an affine deriving conversion is what
    actually transforms layer coordinates.
    """
    if not flip_h and not flip_v:
        return src_crs
    src = src_crs if src_crs is not None and src_crs.isValid() else None
    if src is None:
        return None
    a1 = -1 if flip_h else 1
    b2 = -1 if flip_v else 1
    base = ""
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        base = str(src.toWkt(QgsCoordinateReferenceSystem.WKT2_2019) or "")
    if not base.upper().startswith("PROJCRS"):
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            base = str(src.toWkt(QgsCoordinateReferenceSystem.WKT2_2018) or "")
    if not base.upper().startswith("PROJCRS"):
        return None
    body = "BASE" + base  # BASEPROJCRS[…]
    safe = str(name).replace('"', "")
    wkt = (
        f'DERIVEDPROJCRS["{safe}",\n{body},\n'
        ' DERIVINGCONVERSION["Affine flip",\n'
        '  METHOD["Affine parametric transformation",ID["EPSG",9624]],\n'
        '  PARAMETER["A0",0,LENGTHUNIT["metre",1],ID["EPSG",8623]],\n'
        f'  PARAMETER["A1",{a1:d},SCALEUNIT["coefficient",1],ID["EPSG",8624]],\n'
        '  PARAMETER["A2",0,SCALEUNIT["coefficient",1],ID["EPSG",8625]],\n'
        '  PARAMETER["B0",0,LENGTHUNIT["metre",1],ID["EPSG",8639]],\n'
        '  PARAMETER["B1",0,SCALEUNIT["coefficient",1],ID["EPSG",8640]],\n'
        f'  PARAMETER["B2",{b2:d},SCALEUNIT["coefficient",1],ID["EPSG",8641]]],\n'
        ' CS[Cartesian,2],\n'
        ' AXIS["(E)",east,ORDER[1]],\n'
        ' AXIS["(N)",north,ORDER[2]],\n'
        ' LENGTHUNIT["metre",1]]'
    )
    out = QgsCoordinateReferenceSystem()
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        if out.createFromWkt(wkt) and out.isValid():
            return out
    return None


def section_flip_axes(plan_flip_h, plan_flip_v, pane_role, h_axis=None):
    """Map Plan Flip X/Y onto a pane's local H/V (Z never flips).

    ``h_axis`` is the plan axis currently drawn on the section horizontal
    (``'x'`` or ``'y'``). Under Profile, LONG may show Y and TRANS X — inherit
    the matching Plan flip, not a fixed LONG=X / TRANS=Y assumption.

    Local Profile projection uses ``'u'`` / ``'v'`` (cut-frame metres): those
    panes do not inherit Plan Flip.
    """
    role = str(pane_role or "plan")
    axis = str(h_axis or "").strip().lower()
    if role in ("long", "trans"):
        if axis in ("u", "v"):
            return False, False
        if axis not in ("x", "y"):
            # Legacy default when the pane has not remapped yet.
            axis = "x" if role == "long" else "y"
        # Section H mirrors Plan Flip of that site axis; V (Z) never flips.
        if axis == "y":
            return bool(plan_flip_v), False
        return bool(plan_flip_h), False
    return bool(plan_flip_h), bool(plan_flip_v)


def pane_display_axes(pane):
    """Effective Flip H/V for *this* pane (Plan keeps V; sections H only)."""
    role = str(getattr(pane, "pane_role", None) or "plan")
    h = bool(getattr(pane, "flip_h", False))
    v = bool(getattr(pane, "flip_v", False))
    if role in ("long", "trans"):
        return h, False
    return h, v


@dataclass(frozen=True)
class FlipResolved:
    """Resolved Flip view for one pane."""

    flip_h: bool
    flip_v: bool
    src_crs: object
    dest_crs: object
    active: bool
    key: tuple

    @property
    def any_flip(self):
        return bool(self.flip_h or self.flip_v)


def resolve(src_crs, flip_h, flip_v, role="pane"):
    """Build destination CRS + state key for the given flags."""
    src = resolve_src_crs(data_crs=src_crs)
    want_h = bool(flip_h)
    want_v = bool(flip_v)
    key = (_src_crs_id(src), want_h, want_v)
    if not want_h and not want_v:
        return FlipResolved(
            flip_h=False,
            flip_v=False,
            src_crs=src,
            dest_crs=src,
            active=False,
            key=key,
        )
    tag = (
        f"ARSYs flip {role} "
        f"H{1 if want_h else 0}V{1 if want_v else 0}"
    )
    dest = derived_crs(src, want_h, want_v, tag)
    if dest is None or not dest.isValid():
        # Cannot build derived CRS (e.g. pure ENGCRS) — keep data CRS; flags
        # still store user intent but transform is inactive.
        return FlipResolved(
            flip_h=want_h,
            flip_v=want_v,
            src_crs=src,
            dest_crs=src,
            active=False,
            key=key,
        )
    return FlipResolved(
        flip_h=want_h,
        flip_v=want_v,
        src_crs=src,
        dest_crs=dest,
        active=True,
        key=key,
    )


def invalidate_pane(pane):
    """Drop CRS caches so the next resolve/apply rebuilds from flags."""
    if pane is None:
        return
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        pane._flip_crs_cache_key = None
        pane._flip_crs_applied_key = None
        pane._flip_crs_active = False


def sync_pane(pane, data_crs=None, crs_layer=None):
    """Resolve Flip for ``pane`` flags and store result on the pane.

    Returns ``FlipResolved``. Does **not** push the CRS to the canvas —
    call ``apply_to_canvas`` for that (or ``show_layer`` which does).
    """
    if pane is None:
        src = resolve_src_crs(data_crs=data_crs, crs_layer=crs_layer)
        return resolve(src, False, False, "pane")
    flip_h, flip_v = pane_display_axes(pane)
    src = resolve_src_crs(data_crs=data_crs, crs_layer=crs_layer)
    role = str(getattr(pane, "pane_role", None) or "pane")
    cached_key = getattr(pane, "_flip_crs_cache_key", None)
    cached_dest = getattr(pane, "_flip_dest_crs", None)
    want_key = (_src_crs_id(src), flip_h, flip_v)
    if (
        cached_key == want_key
        and cached_dest is not None
        and cached_dest.isValid()
    ):
        pane._flip_src_crs = src
        return FlipResolved(
            flip_h=flip_h,
            flip_v=flip_v,
            src_crs=src,
            dest_crs=cached_dest,
            active=bool(getattr(pane, "_flip_crs_active", False)),
            key=want_key,
        )
    resolved = resolve(src, flip_h, flip_v, role)
    pane._flip_src_crs = resolved.src_crs
    pane._flip_dest_crs = resolved.dest_crs
    pane._flip_crs_active = bool(resolved.active)
    pane._flip_crs_cache_key = resolved.key
    return resolved


def apply_to_canvas(pane, canvas=None):
    """Push destination CRS to the canvas iff the Flip state key changed.

    Returns True when ``setDestinationCrs`` ran. Relies on invariant (1)/(2):
    never compare CRS via ``toWkt()`` / ``authid()``.
    """
    if pane is None:
        return False
    canvas = canvas if canvas is not None else getattr(pane, "canvas", None)
    if canvas is None:
        return False
    dest = getattr(pane, "_flip_dest_crs", None)
    want_key = getattr(pane, "_flip_crs_cache_key", None)
    applied = getattr(pane, "_flip_crs_applied_key", None)
    if dest is None or not dest.isValid() or want_key is None:
        return False
    if applied == want_key:
        return False
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        canvas.setDestinationCrs(dest)
        pane._flip_crs_applied_key = want_key
        return True
    return False


def ensure_canvas_crs(pane, data_crs=None, crs_layer=None, canvas=None):
    """sync_pane + apply_to_canvas in one step. Returns FlipResolved."""
    resolved = sync_pane(pane, data_crs=data_crs, crs_layer=crs_layer)
    apply_to_canvas(pane, canvas=canvas)
    return resolved


def data_to_map_xy(x, y, flip_h, flip_v, active):
    """Data / layer metres → canvas map metres."""
    mx, my = float(x), float(y)
    if not active:
        return mx, my
    if flip_h:
        mx = -mx
    if flip_v:
        my = -my
    return mx, my


def map_to_data_xy(x, y, flip_h, flip_v, active):
    """Canvas map metres → data (Flip about origin is involutive)."""
    return data_to_map_xy(x, y, flip_h, flip_v, active)


def data_to_map_rect(xmin, xmax, ymin, ymax, flip_h, flip_v, active):
    x0, y0 = data_to_map_xy(xmin, ymin, flip_h, flip_v, active)
    x1, y1 = data_to_map_xy(xmax, ymax, flip_h, flip_v, active)
    return (min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1))


def fit_extent_for_canvas(ext, flip_h, flip_v, active):
    """Map a data-space ``QgsRectangle`` into canvas / map metres."""
    if ext is None or ext.isEmpty():
        return ext
    if not active:
        return ext
    x0, x1, y0, y1 = data_to_map_rect(
        ext.xMinimum(),
        ext.xMaximum(),
        ext.yMinimum(),
        ext.yMaximum(),
        flip_h,
        flip_v,
        active,
    )
    return QgsRectangle(x0, y0, x1, y1)


def map_extent_to_data(ext, flip_h, flip_v, active):
    """Canvas map ``QgsRectangle`` → data metres (same involution as data→map)."""
    return fit_extent_for_canvas(ext, flip_h, flip_v, active)


@dataclass
class ViewSnapshot:
    """Canvas zoom/pan expressed in **data** metres (Flip-invariant)."""

    user_view: bool = False
    view_data: object = None  # QgsRectangle | None
    frame_data: object = None  # QgsRectangle | None (_data_ext footprint)


def pane_flip_flags(pane):
    """``(flip_h, flip_v, crs_active)`` currently stored on ``pane``."""
    if pane is None:
        return False, False, False
    return (
        bool(getattr(pane, "flip_h", False)),
        bool(getattr(pane, "flip_v", False)),
        bool(getattr(pane, "_flip_crs_active", False)),
    )


def capture_view(pane, flip_h=None, flip_v=None, active=None):
    """Snapshot zoom/pan as data-space rects **before** Flip CRS rebuild.

    Pass ``flip_h`` / ``flip_v`` / ``active`` when they must match the live
    canvas CRS (e.g. Plan toggle already overwrote pane flags).
    """
    if pane is None:
        return None
    canvas = getattr(pane, "canvas", None)
    if canvas is None:
        return None
    cur_h, cur_v, cur_active = pane_flip_flags(pane)
    if flip_h is None:
        flip_h = cur_h
    if flip_v is None:
        flip_v = cur_v
    if active is None:
        active = cur_active
    user_view = bool(getattr(canvas, "_user_view", False))
    view_data = None
    frame_data = None
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        cur = canvas.extent()
        if cur is not None and not cur.isEmpty():
            view_data = map_extent_to_data(
                QgsRectangle(cur), bool(flip_h), bool(flip_v), bool(active)
            )
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        frame = getattr(canvas, "_data_ext", None)
        if frame is not None and not frame.isEmpty():
            frame_data = map_extent_to_data(
                QgsRectangle(frame), bool(flip_h), bool(flip_v), bool(active)
            )
    return ViewSnapshot(
        user_view=user_view, view_data=view_data, frame_data=frame_data
    )


def _pane_data_to_map_extent(pane, data_ext):
    """Data-space rect → map metres using the pane's **current** Flip state."""
    if pane is None or data_ext is None:
        return None
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        if data_ext.isEmpty():
            return None
    if hasattr(pane, "_fit_extent_for_canvas"):
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            return pane._fit_extent_for_canvas(QgsRectangle(data_ext))
    fh, fv, active = pane_flip_flags(pane)
    return fit_extent_for_canvas(QgsRectangle(data_ext), fh, fv, active)


def restore_view(pane, snap):
    """Re-apply a ``ViewSnapshot`` after Flip CRS / layers are live.

    Returns True when a user zoom/pan was restored (caller must not Fit).
    """
    if pane is None or snap is None:
        return False
    canvas = getattr(pane, "canvas", None)
    if canvas is None:
        return False
    frame_data = getattr(snap, "frame_data", None)
    if frame_data is not None:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if not frame_data.isEmpty():
                mapped_frame = _pane_data_to_map_extent(pane, frame_data)
                if mapped_frame is not None and not mapped_frame.isEmpty():
                    canvas._data_ext = QgsRectangle(mapped_frame)
    keep_user = bool(getattr(snap, "user_view", False))
    view_data = getattr(snap, "view_data", None)
    if not keep_user or view_data is None:
        return False
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        if view_data.isEmpty():
            return False
    mapped = _pane_data_to_map_extent(pane, view_data)
    if mapped is None or mapped.isEmpty():
        return False
    blocked = False
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        canvas.blockSignals(True)
        blocked = True
    try:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            canvas.setExtent(QgsRectangle(mapped))
    finally:
        if blocked:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                canvas.blockSignals(False)
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        canvas._user_view = True
        ov = getattr(pane, "overlay", None)
        if ov is not None:
            ov.update()
        canvas.refresh()
    return True


def sync_overlay_flags(pane):
    """Overlay unflips labels only when the canvas CRS really mirrors."""
    if pane is None:
        return
    ov = getattr(pane, "overlay", None)
    if ov is None:
        return
    active = bool(getattr(pane, "_flip_crs_active", False))
    ov.flip_h = bool(getattr(pane, "flip_h", False)) and active
    ov.flip_v = bool(getattr(pane, "flip_v", False)) and active


class FlipRasterCache:
    """Flip-baked count-raster copies keyed by ``(pane_key, flip_h, flip_v)``.

    Base (data-space) aggregates stay elsewhere; this cache only holds display
    copies for active Flip. Cleared on filter rebuild and on every Flip change.
    """

    def __init__(self):
        self._layers = {}
        self._paths = {}

    def clear(self, release_private=None):
        import os

        for key, lyr in list(self._layers.items()):
            if release_private is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    release_private(lyr)
        self._layers = {}
        for key, path in list(self._paths.items()):
            with suppress(OSError, TypeError, ValueError):
                if path and os.path.isfile(path):
                    os.remove(path)
        self._paths = {}

    def display_layer(
        self,
        pane_key,
        base_layer,
        flip_h,
        flip_v,
        dest_crs,
        keep_private=None,
    ):
        """Return base (no flip) or a cached baked mirror for (H, V)."""
        if base_layer is None or not base_layer.isValid():
            return None
        fh, fv = bool(flip_h), bool(flip_v)
        if not fh and not fv:
            return base_layer
        if dest_crs is None or not dest_crs.isValid():
            return base_layer
        cache_key = (pane_key, fh, fv)
        cached = self._layers.get(cache_key)
        if cached is not None and cached.isValid():
            return cached
        from . import point_cloud as PC

        rlayer, path = PC.mirror_count_raster_layer(
            base_layer,
            flip_h=fh,
            flip_v=fv,
            crs=dest_crs,
            name=f"cloud-{pane_key}-flip",
        )
        if rlayer is None or not rlayer.isValid():
            return base_layer
        if keep_private is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                keep_private(rlayer)
        self._layers[cache_key] = rlayer
        if path:
            self._paths[cache_key] = path
        return rlayer
