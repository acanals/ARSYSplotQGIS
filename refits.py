# -*- coding: utf-8 -*-
"""Remuntatges / Refits: parse ``*.refits`` and build overlay polylines.

File format (UTF-8, ``|`` delimiter, required header)::

    id|name|points
    1|Refit1|2.822,8.437,-0.354;2.850,8.410,-0.360

``points`` is one or more ordered 3D chains (x,y,z metres, ``.`` decimal;
vertices ``;``). Separate directed branches with ``/`` (star spokes, nodal Y).
Each branch is drawn as its own polyline so Direction arrows sit at every tip.
Drawn on Plan / Long / Trans / Profile; never fed into KDE.
"""
from __future__ import annotations

from contextlib import suppress
import csv
import math
import os

from qgis.PyQt.QtCore import QVariant
from qgis.PyQt.QtGui import QColor
from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsFeature,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsLineSymbol,
    QgsMarkerLineSymbolLayer,
    QgsPoint,
    QgsPointXY,
    QgsRendererCategory,
    QgsVectorLayer,
)

from . import layers as L
from . import profile as P

REFITS_EXT = '.refits'
MIN_VERTICES = 2


class RefitsError(ValueError):
    """User-facing parse / validation error."""


def _to_float(text):
    if text is None:
        return None
    s = str(text).strip().replace(',', '.')
    if not s:
        return None
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v


def _parse_chain(text, label='chain'):
    """Parse one ``x,y,z;…`` chain → list of (x,y,z)."""
    verts = []
    for i, chunk in enumerate((text or '').split(';')):
        part = chunk.strip()
        if not part:
            continue
        bits = [b.strip() for b in part.split(',')]
        if len(bits) != 3:
            raise RefitsError(
                '%s vertex %d must be x,y,z (got %r)' % (label, i + 1, part)
            )
        x, y, z = _to_float(bits[0]), _to_float(bits[1]), _to_float(bits[2])
        if x is None or y is None or z is None:
            raise RefitsError(
                '%s vertex %d has non-numeric coordinates' % (label, i + 1)
            )
        verts.append((x, y, z))
    if len(verts) < MIN_VERTICES:
        raise RefitsError(
            '%s needs at least %d vertices' % (label, MIN_VERTICES)
        )
    return verts


def _unique_points(parts):
    """First-seen unique vertices across directed branches (for hit-test / n)."""
    out = []
    seen = set()
    for chain in parts or []:
        for pt in chain:
            key = (round(pt[0], 6), round(pt[1], 6), round(pt[2], 6))
            if key in seen:
                continue
            seen.add(key)
            out.append(pt)
    return out


def parse_points_field(raw):
    """Return list of directed branches; each branch is [(x,y,z), …].

    Branches are separated by ``/``. A plain chain (no ``/``) is one branch.
    """
    text = (raw or '').strip()
    if not text:
        raise RefitsError('empty points list')
    chunks = [c.strip() for c in text.split('/')]
    parts = []
    for bi, chunk in enumerate(chunks):
        if not chunk:
            continue
        parts.append(_parse_chain(chunk, label='branch %d' % (bi + 1)))
    if not parts:
        raise RefitsError('empty points list')
    return parts


def parse_refits_file(path):
    """Parse ``*.refits`` → ``(records, skipped)``.

    Each record: ``{id, name, parts:[[(x,y,z),…],…], points:[(x,y,z),…],
    points_text}``. ``points`` is the unique-vertex list (hit-test / element
    count). ``points_text`` is the original ``points`` cell from the file
    (Large Point info). ``skipped`` is a list of ``{line, reason}``.
    """
    if not path or not os.path.isfile(path):
        raise RefitsError('file not found')
    if not str(path).lower().endswith(REFITS_EXT):
        raise RefitsError('file must use the %s extension' % REFITS_EXT)

    raw = None
    for enc in ('utf-8-sig', 'utf-8', 'latin-1'):
        with suppress(UnicodeDecodeError, OSError):
            with open(path, 'r', encoding=enc, newline='') as fh:
                raw = fh.read()
            break
    if raw is None:
        raise RefitsError('could not read file as text')

    reader = csv.reader(raw.splitlines(), delimiter='|')
    try:
        header = next(reader)
    except StopIteration:
        raise RefitsError('empty file') from None
    cols = [c.strip().lower() for c in header]
    need = ('id', 'name', 'points')
    if any(c not in cols for c in need):
        raise RefitsError('header must be id|name|points')
    i_id, i_name, i_pts = cols.index('id'), cols.index('name'), cols.index('points')

    records = []
    skipped = []
    seen = set()
    for lineno, row in enumerate(reader, start=2):
        if not row or all(not str(c).strip() for c in row):
            continue
        while len(row) <= max(i_id, i_name, i_pts):
            row.append('')
        try:
            rid_raw = str(row[i_id]).strip()
            name = str(row[i_name]).strip()
            if not rid_raw or not name:
                raise RefitsError('id and name are required')
            rid = int(float(rid_raw.replace(',', '.')))
            if rid < 1:
                raise RefitsError('id must be ≥ 1')
            if rid in seen:
                raise RefitsError('duplicate id %d' % rid)
            points_text = str(row[i_pts]).strip()
            parts = parse_points_field(points_text)
        except RefitsError as exc:
            skipped.append({'line': lineno, 'reason': str(exc)})
            continue
        except (TypeError, ValueError):
            skipped.append({'line': lineno, 'reason': 'invalid id'})
            continue
        seen.add(rid)
        points = _unique_points(parts)
        records.append({
            'id': rid,
            'name': name,
            'parts': parts,
            'points': points,
            # Original points cell (as in the file) for Large Point info.
            'points_text': points_text,
        })

    if not records:
        raise RefitsError('no valid refit rows')
    return records, skipped


def _fields():
    fields = QgsFields()
    fields.append(QgsField('id', QVariant.Int))
    fields.append(QgsField('name', QVariant.String))
    return fields


def _memory_line_layer(name, crs, with_z=True):
    """Create a memory line layer sharing the excavation-point CRS.

    Site data use a local metre CRS (often without EPSG authid). Falling back
    to EPSG:25831 here made the canvas destination CRS jump when refits were
    loaded first in the layer stack, which clipped / warped the point cloud.
    """
    auth = (crs.authid() or '') if crs is not None and crs.isValid() else ''
    geom = 'LineStringZ' if with_z else 'LineString'
    if auth:
        layer = QgsVectorLayer('%s?crs=%s' % (geom, auth), name, 'memory')
    else:
        layer = QgsVectorLayer(geom, name, 'memory')
    if not layer.isValid():
        layer = QgsVectorLayer(geom, name, 'memory')
    if not layer.isValid() and with_z:
        layer = QgsVectorLayer('LineString', name, 'memory')
    if crs is not None and crs.isValid():
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            layer.setCrs(crs)
    return layer


def make_plan_layer(name, crs):
    layer = _memory_line_layer(name, crs, with_z=True)
    if not layer.isValid():
        layer = QgsVectorLayer('LineString', name, 'memory')
    prov = layer.dataProvider()
    for f in _fields():
        prov.addAttributes([QgsField(f)])
    layer.updateFields()
    layer.setCustomProperty('arsysplotqgis', 'refits')
    return layer


def make_section_layer(name, crs):
    layer = _memory_line_layer(name, crs, with_z=False)
    if not layer.isValid():
        layer = QgsVectorLayer('LineString', name, 'memory')
    prov = layer.dataProvider()
    for f in _fields():
        prov.addAttributes([QgsField(f)])
    layer.updateFields()
    layer.setCustomProperty('arsysplotqgis', 'refits-section')
    return layer


def _polyline_geom(points, with_z=True):
    if with_z:
        pts = [QgsPoint(float(p[0]), float(p[1]), float(p[2])) for p in points]
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            return QgsGeometry.fromPolyline(pts)
    return QgsGeometry.fromPolylineXY([
        QgsPointXY(float(p[0]), float(p[1])) for p in points
    ])


# Pen / overlay styles for Options → Refits line selector.
LINE_STYLE_SOLID = 'solid'
LINE_STYLE_DOT = 'dot'
LINE_STYLE_DASH = 'dash'
LINE_STYLE_DASH_DOT = 'dash dot'
WIDTH_MM_DEFAULT = 0.8
WIDTH_MM_MIN = 0.2
WIDTH_MM_MAX = 4.0
ARROW_MM_DEFAULT = 1.2  # Options → Refits Arrow (mm, free size)
ARROW_MM_MIN = 0.0
ARROW_MM_MAX = 50.0
NODE_MM_DEFAULT = 2.0  # element markers along the chain
NODE_MM_MIN = 0.5
NODE_MM_MAX = 20.0
NODE_SHAPE_DEFAULT = 'circle'  # None → no element markers
NODE_BLACK = QColor('#000000')  # Black switch on Light canvas
NODE_WHITE = QColor('#ffffff')  # Black switch on Dark canvas


def _mono_ink(dark_ui=False):
    """Monochrome ink for the Black switch.

    Screen: white on Dark chrome, black on Light. Paper export always passes
    ``dark_ui=False`` so remountings stay black on the white sheet.
    """
    return QColor(NODE_WHITE if dark_ui else NODE_BLACK)


def _normalize_line_style(line_style):
    key = str(line_style or LINE_STYLE_SOLID).strip().lower().replace('_', ' ')
    key = key.replace('-', ' ')
    if key in ('line', 'lin', 'solid', 'segment', 'segments', ''):
        return LINE_STYLE_SOLID
    if key in ('dot', 'dots'):
        return LINE_STYLE_DOT
    if key in ('dash',):
        return LINE_STYLE_DASH
    if key in ('dashdot', 'dash dot'):
        return LINE_STYLE_DASH_DOT
    return LINE_STYLE_SOLID


def _normalize_node_shape(shape):
    """Return marker id, or None to skip element markers."""
    if shape is None:
        return None
    raw = str(shape).strip()
    if not raw or raw.lower() in ('none', 'off', 'no', '-'):
        return None
    return L.resolve_marker_shape(raw, fallback=NODE_SHAPE_DEFAULT)


def _place_on_vertices(ml):
    """MarkerLine on every vertex — always all elements from the file."""
    placement = None
    with suppress(Exception):
        from qgis.core import Qgis
        placement = Qgis.MarkerLinePlacement.Vertex
    if placement is None:
        placement = getattr(ml, 'Vertex', None)
    if placement is None:
        return
    if hasattr(ml, 'setPlacements'):
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            ml.setPlacements(placement)
            return
    if hasattr(ml, 'setPlacement'):
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            ml.setPlacement(placement)


def _filled_direction_arrow(color, head_mm):
    """Filled arrowhead in the remounting colour (extra tip; nodes stay intact)."""
    from qgis.PyQt.QtCore import Qt
    from qgis.core import QgsMarkerSymbol

    c = QColor(color)
    head = max(0.8, float(head_mm))
    # Build fill explicitly — do not reuse vector _arrow_marker + _apply_symbol_color
    # (that path retunes stroke as if the glyph were a circle and washes the fill).
    sym = QgsMarkerSymbol.createSimple({
        'name': 'filled_arrowhead',
        'color': L.qgis_color(c),
        'outline_style': 'no',
        'outline_width': '0',
        'outline_color': L.qgis_color(c),
        'size': str(head),
        'size_unit': 'MM',
    })
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        sym.setColor(c)
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        for i in range(sym.symbolLayerCount()):
            sl = sym.symbolLayer(i)
            if sl is None:
                continue
            if hasattr(sl, 'setFillColor'):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    sl.setFillColor(c)
            if hasattr(sl, 'setColor'):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    sl.setColor(c)
            if hasattr(sl, 'setStrokeStyle'):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    sl.setStrokeStyle(Qt.PenStyle.NoPen)
            elif hasattr(sl, 'setOutlineStyle'):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    sl.setOutlineStyle(Qt.PenStyle.NoPen)
            if hasattr(sl, 'setStrokeWidth'):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    sl.setStrokeWidth(0.0)
            elif hasattr(sl, 'setOutlineWidth'):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    sl.setOutlineWidth(0.0)
            if hasattr(sl, 'setStrokeColor'):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    sl.setStrokeColor(c)
            if hasattr(sl, 'setOutlineColor'):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    sl.setOutlineColor(c)
    return sym


def _refit_line_sym(color, width_mm=WIDTH_MM_DEFAULT, line_style='solid',
                    direction=True, arrow_mm=ARROW_MM_DEFAULT,
                    node_shape=NODE_SHAPE_DEFAULT, node_mm=NODE_MM_DEFAULT,
                    node_black=False, dark_ui=False):
    """Line + optional nodes (all file elements) + optional Direction tip.

    ``node_black`` (Black switch): paint the whole remounting in a monochrome
    ink — black on Light, white on Dark — line, nodes and Direction arrow.
    """
    c = _mono_ink(dark_ui) if node_black else QColor(color)
    width_mm = max(WIDTH_MM_MIN, min(WIDTH_MM_MAX, float(width_mm)))
    pen = _normalize_line_style(line_style)
    sym = QgsLineSymbol.createSimple({
        'line_color': L.qgis_color(c),
        'line_width': str(width_mm),
        'line_width_unit': 'MM',
        'line_style': pen,
        'capstyle': 'round',
        'joinstyle': 'round',
    })
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        L._apply_symbol_color(sym, c)

    shape = _normalize_node_shape(node_shape)
    if shape is not None:
        try:
            size = max(NODE_MM_MIN, min(NODE_MM_MAX, float(node_mm)))
        except (TypeError, ValueError):
            size = NODE_MM_DEFAULT
        ml_node = QgsMarkerLineSymbolLayer()
        ml_node.setSubSymbol(L._marker(c, size, shape=shape))
        # Always every vertex from the file — Direction must not drop elements.
        _place_on_vertices(ml_node)
        if hasattr(ml_node, 'setRotateSymbols'):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ml_node.setRotateSymbols(False)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            sym.appendSymbolLayer(ml_node)

    try:
        head = float(arrow_mm)
    except (TypeError, ValueError):
        head = ARROW_MM_DEFAULT
    head = max(ARROW_MM_MIN, min(ARROW_MM_MAX, head))
    if direction and head > 0.0:
        ml_arr = QgsMarkerLineSymbolLayer()
        ml_arr.setSubSymbol(_filled_direction_arrow(c, head))
        L._place_marker_at_end(ml_arr)
        if hasattr(ml_arr, 'setRotateSymbols'):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ml_arr.setRotateSymbols(True)
        elif hasattr(ml_arr, 'setRotateMarker'):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ml_arr.setRotateMarker(True)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            sym.appendSymbolLayer(ml_arr)
    return sym


def _simple_line_sym(color, width_mm=WIDTH_MM_DEFAULT):
    return _refit_line_sym(
        color, width_mm=width_mm, direction=False, node_shape=None
    )


def style_by_id(layer, cmap=None, width_mm=WIDTH_MM_DEFAULT, line_style='solid',
                direction=True, arrow_mm=ARROW_MM_DEFAULT,
                node_shape=NODE_SHAPE_DEFAULT, node_mm=NODE_MM_DEFAULT,
                node_black=False, dark_ui=False):
    if layer is None:
        return cmap or {}
    values = []
    names = {}
    for f in layer.getFeatures():
        with suppress(TypeError, ValueError):
            vid = int(f['id'])
            values.append(vid)
            if vid in names:
                continue
            raw = f['name'] if f.fields().lookupField('name') >= 0 else None
            label = str(raw).strip() if raw is not None else ''
            names[vid] = label or str(vid)
    values = sorted(set(values))
    cmap = L.color_map([str(v) for v in values], base=cmap)
    cats = []
    for vid in values:
        color = cmap.get(str(vid), QColor('#888888'))
        cats.append(
            QgsRendererCategory(
                vid,
                _refit_line_sym(
                    color,
                    width_mm=width_mm,
                    line_style=line_style,
                    direction=direction,
                    arrow_mm=arrow_mm,
                    node_shape=node_shape,
                    node_mm=node_mm,
                    node_black=node_black,
                    dark_ui=dark_ui,
                ),
                names.get(vid, str(vid)),
            )
        )
    if not cats:
        return cmap
    layer.setRenderer(QgsCategorizedSymbolRenderer('id', cats))
    layer.triggerRepaint()
    return cmap


def _record_parts(rec):
    """Directed branches for drawing (fallback: single ``points`` chain)."""
    parts = rec.get('parts') if rec else None
    if parts:
        return parts
    pts = (rec or {}).get('points') or []
    return [pts] if len(pts) >= MIN_VERTICES else []


def records_xy_span(records):
    """``(xmin, xmax, ymin, ymax)`` over all remounting vertices, or ``None``."""
    xmin = xmax = ymin = ymax = None
    for rec in records or []:
        for chain in _record_parts(rec):
            for pt in chain:
                try:
                    x, y = float(pt[0]), float(pt[1])
                except (TypeError, ValueError, IndexError):
                    continue
                xmin = x if xmin is None else min(xmin, x)
                xmax = x if xmax is None else max(xmax, x)
                ymin = y if ymin is None else min(ymin, y)
                ymax = y if ymax is None else max(ymax, y)
    if xmin is None:
        return None
    return (xmin, xmax, ymin, ymax)


def count_vertices_in_xy_box(records, xmin, xmax, ymin, ymax):
    """How many remounting vertices fall inside the closed XY box."""
    n = 0
    for rec in records or []:
        for chain in _record_parts(rec):
            for pt in chain:
                try:
                    x, y = float(pt[0]), float(pt[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if xmin <= x <= xmax and ymin <= y <= ymax:
                    n += 1
    return n


def xy_alignment_issue(records, source_xyz):
    """Return a short English warning if remountings sit outside the point cloud.

    ``source_xyz`` is the dict from ``layers.xyz_extent`` / store ``extent``
    (keys ``x``, ``y``). Remountings are assumed to use the **same metres /
    site grid** as the loaded excavation points (not a separate CRS transform).

    Returns ``None`` when XY ranges overlap (with a modest pad), when the
    source extent is unknown, or when it looks like the empty-layer sentinel.
    """
    span = records_xy_span(records)
    if span is None or not source_xyz:
        return None
    sx = source_xyz.get('x')
    sy = source_xyz.get('y')
    if not sx or not sy or len(sx) < 2 or len(sy) < 2:
        return None
    sx0, sx1 = float(sx[0]), float(sx[1])
    sy0, sy1 = float(sy[0]), float(sy[1])
    if sx1 < sx0:
        sx0, sx1 = sx1, sx0
    if sy1 < sy0:
        sy0, sy1 = sy1, sy0
    # Former lean fallback was (0,1)×(0,1) — never reject against that ghost.
    if (
        abs(sx0) < 1e-6
        and abs(sx1 - 1.0) < 1e-6
        and abs(sy0) < 1e-6
        and abs(sy1 - 1.0) < 1e-6
    ):
        return None
    # Tiny bogus box (< 2 m) with origin near 0,0 → treat as unknown.
    if (sx1 - sx0) <= 2.0 and (sy1 - sy0) <= 2.0 and max(abs(sx0), abs(sy0)) < 2.0:
        return None
    # Pad by 25% of each span (min 2 m) so thin clouds still accept nearby tips.
    pad_x = max(2.0, 0.25 * (sx1 - sx0))
    pad_y = max(2.0, 0.25 * (sy1 - sy0))
    box = (sx0 - pad_x, sx1 + pad_x, sy0 - pad_y, sy1 + pad_y)
    inside = count_vertices_in_xy_box(records, *box)
    if inside > 0:
        return None
    return (
        "Refit coordinates do not match the loaded excavation points.\n\n"
        "The `.refits` file must use the same site grid and metric coordinates "
        "as the point cloud, not geographic coordinates (longitude/latitude) "
        "or another site CRS.\n\n"
        "The file was not loaded."
    )


def refit_in_xyz(rec, ranges):
    """True if **every** vertex lies inside the Resources XYZ prism.

    ``ranges`` is ``{x:(lo,hi), y:(lo,hi), z:(lo,hi)}`` (same shape as the
    point-cloud filter). Missing axes are ignored. If any node is outside,
    the whole remounting is excluded (no clipping / fragments).
    """
    if not ranges:
        return True
    points = rec.get('points') or []
    if not points:
        return False
    axes = []
    for key, idx in (('x', 0), ('y', 1), ('z', 2)):
        if key not in ranges:
            continue
        try:
            lo, hi = ranges[key]
            lo, hi = float(lo), float(hi)
        except (TypeError, ValueError, IndexError):
            continue
        if hi < lo:
            lo, hi = hi, lo
        axes.append((idx, lo, hi))
    if not axes:
        return True
    for pt in points:
        try:
            coords = (float(pt[0]), float(pt[1]), float(pt[2]))
        except (TypeError, ValueError, IndexError):
            return False
        for idx, lo, hi in axes:
            v = coords[idx]
            if v < lo or v > hi:
                return False
    return True


def fill_plan_layer(layer, records, visible_ids=None, ranges=None):
    """Replace plan geometries from records (filter by visible id / XYZ).

    One feature per directed branch (same id/name) so Direction arrows mark
    every tip (star spokes, nodal Y, …). XYZ uses all-or-nothing per
    remounting (see ``refit_in_xyz``).
    """
    if layer is None:
        return 0
    vis = None if visible_ids is None else set(visible_ids)
    feats = []
    for rec in records or []:
        rid = rec['id']
        if vis is not None and rid not in vis:
            continue
        if not refit_in_xyz(rec, ranges):
            continue
        for chain in _record_parts(rec):
            feat = QgsFeature(layer.fields())
            feat.setAttributes([rid, rec['name']])
            feat.setGeometry(_polyline_geom(chain, with_z=True))
            feats.append(feat)
    L._replace_features(layer, feats)
    return len(feats)


def _project_vertex(pt, mode, stretch, profile):
    """Map site (x,y,z) → section (h, z*stretch) or None if outside profile."""
    x, y, z = float(pt[0]), float(pt[1]), float(pt[2])
    frame = None
    wide_m = 0.0
    if profile:
        frame = profile.get('frame')
        try:
            wide_m = float(profile.get('wide_m') or 0.0)
        except (TypeError, ValueError):
            wide_m = 0.0
        if frame is None or wide_m <= 0.0:
            return None
        if not P.in_corridor(x, y, frame, wide_m):
            return None
        proj = P.normalize_projection(profile.get('projection'))
        h = P.section_h(mode, x, y, frame, projection=proj)
        if h is None:
            return None
        return (h, z * stretch)
    if mode == 'long':
        return (x, z * stretch)
    return (y, z * stretch)


def refit_in_profile(rec, profile):
    """True if any vertex lies in the profile XY prism."""
    if not profile:
        return True
    frame = profile.get('frame')
    try:
        wide_m = float(profile.get('wide_m') or 0.0)
    except (TypeError, ValueError):
        wide_m = 0.0
    if frame is None or wide_m <= 0.0:
        return False
    for pt in rec.get('points') or []:
        if P.in_corridor(pt[0], pt[1], frame, wide_m):
            return True
    return False


def fill_section_layer(layer, records, mode, z_stretch=1.0, profile=None,
                       visible_ids=None, ranges=None):
    """Project refit polylines onto Long (X|Y × Z) or Trans."""
    if layer is None:
        return 0
    try:
        stretch = max(0.01, float(z_stretch))
    except (TypeError, ValueError):
        stretch = 1.0
    vis = None if visible_ids is None else set(visible_ids)
    feats = []
    for rec in records or []:
        rid = rec['id']
        if vis is not None and rid not in vis:
            continue
        if not refit_in_xyz(rec, ranges):
            continue
        if profile and not refit_in_profile(rec, profile):
            continue
        # One projected feature per directed branch (Direction at each tip).
        for chain in _record_parts(rec):
            proj = []
            for pt in chain:
                if profile:
                    mapped = _project_vertex(pt, mode, stretch, profile)
                    if mapped is None:
                        continue
                else:
                    mapped = _project_vertex(pt, mode, stretch, None)
                if mapped is not None:
                    proj.append(mapped)
            if len(proj) < MIN_VERTICES:
                continue
            feat = QgsFeature(layer.fields())
            feat.setAttributes([rid, rec['name']])
            feat.setGeometry(_polyline_geom(
                [(p[0], p[1], 0.0) for p in proj], with_z=False
            ))
            feats.append(feat)
    L._replace_features(layer, feats)
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        layer.setCustomProperty('arsysplotqgis_z_stretch', '%.6g' % stretch)
        layer.setCustomProperty(
            'arsysplotqgis_profile', '1' if profile else '0',
        )
    return len(feats)
