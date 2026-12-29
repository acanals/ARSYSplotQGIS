# -*- coding: utf-8 -*-
"""Structures overlay: parse ``*.structures`` and draw lines / areas.

File format (UTF-8, ``|`` delimiter, required header)::

    id|name|kind|points|color|fill
    1|Wall North|line|10.0,20.0,-1.2;12.5,20.1,-1.3|#c45c26|
    2|Gully|curve|10.0,18.0,-1.5;12.0,19.5,-1.4;14.0,18.2,-1.3|#6a1b9a|
    3|Pit A|area|8.0,14.0,-2.0;…|#2e7d32|1

Required columns: ``id``, ``name``, ``kind``, ``points``.
Points vertices are ``x,y,z`` or ``x,y`` (missing Z → ``0``).
Optional style columns (empty = default): ``color`` (#RRGGBB), ``fill`` (0/1),
``fill_opacity`` (0…1), ``width`` (mm), ``line_style`` (solid/dot/dash/…).
Optional vertical thickness: ``zmin``, ``zmax`` (metres). Plan stays a
footprint / stroke; sections and 3D extrude — ``area`` as a prism (or a
basin / bowl when ``basin=1``), ``line`` / ``curve`` as a vertical curtain
(ribbon) along the path.

``kind`` is ``line`` (≥ 2 vertices), ``curve`` (≥ 3 control vertices, drawn
as a Catmull-Rom spline through the points), or ``area`` (≥ 3; dense rings
are Catmull-Rom densified on draw, with hairpin tips softened). For a thick
continuous wall as one ``area``, write outer ring (closed), then inner ring
(hole). No branch ``/`` (unlike ``.refits``).

Plan: lines/curves + areas (footprint only). LONG/TRANS: lines/curves + area
cuts; optional ``zmin``/``zmax`` extrude in section and 3D. Never KDE.
Distant structures on the same site metres are allowed; when Structures
are On, the site frame (Fit / XYZ bars) unions them with the point cloud.

Style architecture: file seeds → session overrides → globals; ``Black`` is a
view toggle applied at paint time, not stored in the file seed. Explicit
``write_structures_file`` bakes effective styles into the file (never automatic).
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
    QgsFillSymbol,
    QgsGeometry,
    QgsLineSymbol,
    QgsPoint,
    QgsPointXY,
    QgsRendererCategory,
    QgsVectorLayer,
)

from . import layers as L
from . import profile as P

STRUCTURES_EXT = '.structures'
KIND_LINE = 'line'
KIND_CURVE = 'curve'
KIND_AREA = 'area'
MIN_LINE_VERTICES = 2
MIN_CURVE_VERTICES = 3
MIN_AREA_VERTICES = 3
# Samples per control segment when densifying ``curve`` / dense ``area`` rings.
CURVE_SAMPLES_PER_SEG = 10
# Closed-ring Catmull-Rom only when the open core has at least this many verts
# (keeps simple rectangles / pits sharp; smooths sinuous walls / stains).
AREA_SMOOTH_MIN_CORE = 8
# Basin flat bottom: scale rim toward centroid (0 = point, 1 = same as rim).
BASIN_BOTTOM_SCALE = 0.55


def is_linear_kind(kind):
    """True for stroke kinds drawn on the line overlay (line + curve)."""
    return kind in (KIND_LINE, KIND_CURVE)

WIDTH_MM_DEFAULT = 0.9
WIDTH_MM_MIN = 0.2
WIDTH_MM_MAX = 4.0
FILL_OPACITY_DEFAULT = 0.35
LINE_STYLE_SOLID = 'solid'
LINE_STYLE_DOT = 'dot'
LINE_STYLE_DASH = 'dash'
LINE_STYLE_DASH_DOT = 'dash dot'
NODE_BLACK = QColor('#000000')
NODE_WHITE = QColor('#ffffff')


class StructuresError(ValueError):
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


def _parse_chain(text, label='chain', minimum=MIN_LINE_VERTICES):
    """Parse one ``x,y[,z];…`` chain → list of (x,y,z).

    ``z`` may be omitted; missing Z defaults to ``0.0`` (Plan/zenith is fine;
    sections / 3D then sit on Z=0 — the user's responsibility).
    """
    verts = []
    for i, chunk in enumerate((text or '').split(';')):
        part = chunk.strip()
        if not part:
            continue
        bits = [b.strip() for b in part.split(',')]
        if len(bits) not in (2, 3):
            raise StructuresError(
                '%s vertex %d must be x,y or x,y,z (got %r)' % (label, i + 1, part)
            )
        x, y = _to_float(bits[0]), _to_float(bits[1])
        if len(bits) == 3:
            z = _to_float(bits[2])
        else:
            z = 0.0
        if x is None or y is None or z is None:
            raise StructuresError(
                '%s vertex %d has non-numeric coordinates' % (label, i + 1)
            )
        verts.append((x, y, z))
    if len(verts) < minimum:
        raise StructuresError(
            '%s needs at least %d vertices' % (label, minimum)
        )
    return verts


def _same_vertex(a, b, tol=1e-3):
    try:
        return (
            abs(float(a[0]) - float(b[0])) <= tol
            and abs(float(a[1]) - float(b[1])) <= tol
            and abs(float(a[2]) - float(b[2])) <= tol
        )
    except (TypeError, ValueError, IndexError):
        return False


def _close_ring(verts):
    """Ensure first == last for polygon rings (in metres, 1 mm tolerance)."""
    if len(verts) < MIN_AREA_VERTICES:
        return verts
    if _same_vertex(verts[0], verts[-1]):
        return list(verts)
    return list(verts) + [verts[0]]


def _rings_from_points(points, smooth=False):
    """Split an area vertex list into rings (exterior first, then holes).

    A ring ends when a vertex repeats the ring start and more vertices follow
    (or the list ends). That lets a thick continuous wall be one ``area``::

        outer SW;SE;NE;NW;SW;  inner SW;NW;NE;SE;SW

    When ``smooth`` is True, dense rings (≥ ``AREA_SMOOTH_MIN_CORE``) are
    Catmull-Rom densified so sinuous walls lose raw polyline tips/angles.
    """
    pts = list(points or [])
    if not pts:
        return []
    rings = []
    cur = []
    start = None
    for pt in pts:
        if start is None:
            start = pt
            cur = [pt]
            continue
        cur.append(pt)
        # Closed ring (≥ 4 verts including the repeated start) → commit and
        # begin the next ring (hole) if anything remains after this vertex.
        if _same_vertex(pt, start) and len(cur) >= MIN_AREA_VERTICES + 1:
            rings.append(_close_ring(cur))
            cur = []
            start = None
    if cur:
        rings.append(_close_ring(cur))
    if smooth:
        rings = [densify_closed_ring_points(r) for r in rings]
    return rings


def _normalize_kind(raw):
    key = str(raw or '').strip().lower()
    if key in ('line', 'lines', 'wall', 'polyline'):
        return KIND_LINE
    if key in ('curve', 'curves', 'spline', 'smooth', 'gully'):
        return KIND_CURVE
    if key in ('area', 'areas', 'polygon', 'poly', 'pit', 'cut'):
        return KIND_AREA
    raise StructuresError(
        "kind must be 'line', 'curve' or 'area' (got %r)" % raw
    )


def _crm_component(p0, p1, p2, p3, t):
    """Uniform Catmull-Rom for one scalar (passes through p1 at t=0, p2 at t=1)."""
    t2 = t * t
    t3 = t2 * t
    return 0.5 * (
        (2.0 * p1)
        + (-p0 + p2) * t
        + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
        + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3
    )


def _curve_control_xyz(points):
    """Parse control vertices → list of (x, y, z)."""
    pts = []
    for p in points or []:
        try:
            pts.append((float(p[0]), float(p[1]), float(p[2])))
        except (TypeError, ValueError, IndexError):
            continue
    return pts


def densify_curve_points(points, samples_per_seg=CURVE_SAMPLES_PER_SEG):
    """Control vertices → densified XYZ polyline (Catmull-Rom through points).

    Endpoints are exact. With fewer than 3 points, returns the input unchanged.
    """
    pts = _curve_control_xyz(points)
    if len(pts) < MIN_CURVE_VERTICES:
        return pts
    try:
        steps = max(1, int(samples_per_seg))
    except (TypeError, ValueError):
        steps = CURVE_SAMPLES_PER_SEG
    n = len(pts)
    out = []
    for i in range(n - 1):
        p0 = pts[i - 1] if i > 0 else pts[i]
        p1 = pts[i]
        p2 = pts[i + 1]
        p3 = pts[i + 2] if i + 2 < n else pts[i + 1]
        for s in range(steps):
            t = s / float(steps)
            out.append((
                _crm_component(p0[0], p1[0], p2[0], p3[0], t),
                _crm_component(p0[1], p1[1], p2[1], p3[1], t),
                _crm_component(p0[2], p1[2], p2[2], p3[2], t),
            ))
    out.append(pts[-1])
    return out


def _drop_spike_corners(core, cos_lim=0.20):
    """Drop open-ring vertices with a tight tip fold (ribbon tips / angles).

    ``cos_lim`` is the cosine of angle ABC (vectors BA·BC). Higher cos means
    a sharper tip; those verts are removed so Catmull-Rom does not lock onto
    the spike. Near -1 is a gentle along-path bend and is kept.
    """
    pts = list(core or [])
    if len(pts) < AREA_SMOOTH_MIN_CORE:
        return pts
    changed = True
    while changed and len(pts) >= AREA_SMOOTH_MIN_CORE:
        changed = False
        n = len(pts)
        keep = []
        for i in range(n):
            a = pts[(i - 1) % n]
            b = pts[i]
            c = pts[(i + 1) % n]
            ux, uy = a[0] - b[0], a[1] - b[1]
            vx, vy = c[0] - b[0], c[1] - b[1]
            nu = math.hypot(ux, uy)
            nv = math.hypot(vx, vy)
            if nu < 1e-9 or nv < 1e-9:
                changed = True
                continue
            cos_a = (ux * vx + uy * vy) / (nu * nv)
            if cos_a >= cos_lim:
                changed = True
                continue
            keep.append(b)
        if len(keep) < AREA_SMOOTH_MIN_CORE:
            break
        pts = keep
    return pts


def densify_closed_ring_points(ring, samples_per_seg=CURVE_SAMPLES_PER_SEG):
    """Closed XYZ ring → Catmull-Rom densified ring (wraps around).

    Sparse rings (open core &lt; ``AREA_SMOOTH_MIN_CORE``) are left unchanged
    so rectangular walls / pits keep sharp corners. Dense rings first drop
    hairpin tip vertices, then densify.
    """
    pts = _curve_control_xyz(ring)
    if not pts:
        return []
    if len(pts) >= 2 and _same_vertex(pts[0], pts[-1]):
        core = pts[:-1]
    else:
        core = list(pts)
    if len(core) < AREA_SMOOTH_MIN_CORE:
        return _close_ring(pts)
    core = _drop_spike_corners(core)
    if len(core) < AREA_SMOOTH_MIN_CORE:
        return _close_ring(pts)
    try:
        steps = max(1, int(samples_per_seg))
    except (TypeError, ValueError):
        steps = CURVE_SAMPLES_PER_SEG
    n = len(core)
    out = []
    for i in range(n):
        p0 = core[(i - 1) % n]
        p1 = core[i]
        p2 = core[(i + 1) % n]
        p3 = core[(i + 2) % n]
        for s in range(steps):
            t = s / float(steps)
            out.append((
                _crm_component(p0[0], p1[0], p2[0], p3[0], t),
                _crm_component(p0[1], p1[1], p2[1], p3[1], t),
                _crm_component(p0[2], p1[2], p2[2], p3[2], t),
            ))
    if out:
        out.append(out[0])
    return out


def draw_points_for_record(rec):
    """Vertices used for painting: densified when ``kind=curve``."""
    pts = list(rec.get('points') or [])
    if rec.get('kind') == KIND_CURVE:
        return densify_curve_points(pts)
    return pts


def parse_color_hex(raw):
    """Return ``#rrggbb`` or None if empty/invalid (does not raise)."""
    s = str(raw or '').strip()
    if not s:
        return None
    if s.startswith('#'):
        s = s[1:]
    if len(s) == 3 and all(c in '0123456789abcdefABCDEF' for c in s):
        s = ''.join(c * 2 for c in s)
    if len(s) != 6 or any(c not in '0123456789abcdefABCDEF' for c in s):
        return None
    return '#%s' % s.lower()


def parse_fill_flag(raw):
    """Return True/False or None if empty (does not raise)."""
    s = str(raw or '').strip().lower()
    if not s:
        return None
    if s in ('1', 'true', 'yes', 'y', 'on', 'fill'):
        return True
    if s in ('0', 'false', 'no', 'n', 'off', 'none', 'outline'):
        return False
    return None


def parse_basin_flag(raw):
    """Return True/False or None if empty (basin / bowl extrusion)."""
    s = str(raw or '').strip().lower()
    if not s:
        return None
    if s in ('1', 'true', 'yes', 'y', 'on', 'basin', 'bowl', 'cubeta'):
        return True
    if s in ('0', 'false', 'no', 'n', 'off', 'prism', 'none'):
        return False
    return None


def is_basin_area(rec):
    """True when an ``area`` uses bowl extrusion (``basin`` + ``zmin``/``zmax``)."""
    if not rec or rec.get('kind') != KIND_AREA:
        return False
    if not bool(rec.get('basin')):
        return False
    return extrusion_z_extent(rec) is not None


def parse_fill_opacity(raw):
    """Return 0…1 or None if empty/invalid."""
    s = str(raw or '').strip().replace(',', '.')
    if not s:
        return None
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return max(0.0, min(1.0, v))


def parse_width_mm(raw):
    s = str(raw or '').strip().replace(',', '.')
    if not s:
        return None
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return max(WIDTH_MM_MIN, min(WIDTH_MM_MAX, v))


def parse_z_value(raw):
    """Return a finite float Z or None if empty/invalid."""
    s = str(raw or '').strip().replace(',', '.')
    if not s:
        return None
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return v


def extrusion_z_extent(rec):
    """Optional vertical thickness ``(z_lo, z_hi)``, or None.

    From record ``zmin``/``zmax`` (order-independent) for ``area``, ``line``
    or ``curve``. Degenerate spans (|Δz| < 1 mm) are treated as flat
    (no extrusion).
    """
    if not rec:
        return None
    kind = rec.get('kind')
    if kind not in (KIND_AREA, KIND_LINE, KIND_CURVE):
        return None
    z0 = parse_z_value(rec.get('zmin'))
    z1 = parse_z_value(rec.get('zmax'))
    if z0 is None or z1 is None:
        return None
    lo, hi = (z0, z1) if z0 <= z1 else (z1, z0)
    if hi - lo < 1e-3:
        return None
    return lo, hi


def _optional_cell(row, cols, name):
    if name not in cols:
        return ''
    idx = cols.index(name)
    if idx >= len(row):
        return ''
    return row[idx]


def style_seed_from_row(row, cols, kind):
    """Optional style columns → sparse seed dict (only set keys)."""
    seed = {}
    color = parse_color_hex(_optional_cell(row, cols, 'color'))
    if color:
        seed['color'] = color
    fill = parse_fill_flag(_optional_cell(row, cols, 'fill'))
    if fill is not None:
        seed['fill'] = bool(fill)
    elif is_linear_kind(kind):
        seed['fill'] = False
    opac = parse_fill_opacity(
        _optional_cell(row, cols, 'fill_opacity')
        or _optional_cell(row, cols, 'opacity')
    )
    if opac is not None:
        seed['fill_opacity'] = opac
    width = parse_width_mm(
        _optional_cell(row, cols, 'width')
        or _optional_cell(row, cols, 'width_mm')
    )
    if width is not None:
        seed['width_mm'] = width
    ls_raw = str(
        _optional_cell(row, cols, 'line_style')
        or _optional_cell(row, cols, 'linestyle')
        or ''
    ).strip()
    if ls_raw:
        seed['line_style'] = _normalize_line_style(ls_raw)
    return seed


def seeds_from_records(records):
    """``{str(id): seed_dict}`` from parsed records."""
    out = {}
    for rec in records or []:
        rid = rec.get('id')
        if rid is None:
            continue
        seed = dict(rec.get('style') or {})
        if seed:
            out[str(int(rid))] = seed
    return out


def merge_structure_styles(records, seeds=None, overrides=None, globals_=None):
    """Resolve effective style per id: globals ← file seed ← session override.

    Returns ``{str(id): {color, fill, fill_opacity, width_mm, line_style, kind}}``.
    ``color`` is ``#rrggbb`` (auto-assigned when missing).
    """
    globals_ = dict(globals_ or {})
    seeds = dict(seeds or {})
    overrides = dict(overrides or {})
    g_width = float(globals_.get('width_mm', WIDTH_MM_DEFAULT))
    g_line = _normalize_line_style(globals_.get('line_style', LINE_STYLE_SOLID))
    g_opac = float(globals_.get('fill_opacity', FILL_OPACITY_DEFAULT))

    ids = []
    kinds = {}
    basins = {}
    for rec in records or []:
        with suppress(TypeError, ValueError):
            rid = int(rec['id'])
            key = str(rid)
            ids.append(rid)
            kinds[key] = rec.get('kind') or KIND_LINE
            basins[key] = bool(is_basin_area(rec) or rec.get('basin'))
    ids = sorted(set(ids))

    # Auto palette for ids without a seed/override colour.
    need_auto = []
    for rid in ids:
        key = str(rid)
        seed = seeds.get(key) or {}
        over = overrides.get(key) or {}
        if over.get('color') or seed.get('color'):
            continue
        need_auto.append(key)
    auto = L.color_map(need_auto) if need_auto else {}

    out = {}
    for rid in ids:
        key = str(rid)
        kind = kinds.get(key, KIND_LINE)
        seed = dict(seeds.get(key) or {})
        over = dict(overrides.get(key) or {})
        color = over.get('color') or seed.get('color')
        if not color:
            c = auto.get(key, QColor('#888888'))
            color = '#%02x%02x%02x' % (c.red(), c.green(), c.blue())
        if 'fill' in over:
            fill = bool(over['fill'])
        elif 'fill' in seed:
            fill = bool(seed['fill'])
        else:
            fill = kind == KIND_AREA
        if is_linear_kind(kind):
            fill = False
        if not fill:
            opac = 0.0
        elif 'fill_opacity' in over:
            opac = max(0.0, min(1.0, float(over['fill_opacity'])))
        elif 'fill_opacity' in seed:
            opac = max(0.0, min(1.0, float(seed['fill_opacity'])))
        else:
            opac = g_opac
        if 'width_mm' in over:
            width = float(over['width_mm'])
        elif 'width_mm' in seed:
            width = float(seed['width_mm'])
        else:
            width = g_width
        width = max(WIDTH_MM_MIN, min(WIDTH_MM_MAX, width))
        if 'line_style' in over:
            line_style = _normalize_line_style(over['line_style'])
        elif 'line_style' in seed:
            line_style = _normalize_line_style(seed['line_style'])
        else:
            line_style = g_line
        out[key] = {
            'color': color,
            'fill': fill,
            'fill_opacity': opac,
            'width_mm': width,
            'line_style': line_style,
            'kind': kind,
            'basin': bool(basins.get(key)),
        }
    return out


def parse_structures_file(path):
    """Parse ``*.structures`` → ``(records, skipped)``.

    Each record: ``{id, name, kind, points, points_text, style}``.
    ``style`` is a sparse seed from optional columns.
    """
    if not path or not os.path.isfile(path):
        raise StructuresError('file not found')
    if not str(path).lower().endswith(STRUCTURES_EXT):
        raise StructuresError('file must use the %s extension' % STRUCTURES_EXT)

    raw = None
    for enc in ('utf-8-sig', 'utf-8', 'latin-1'):
        with suppress(UnicodeDecodeError, OSError):
            with open(path, 'r', encoding=enc, newline='') as fh:
                raw = fh.read()
            break
    if raw is None:
        raise StructuresError('could not read file as text')

    reader = csv.reader(raw.splitlines(), delimiter='|')
    try:
        header = next(reader)
    except StopIteration:
        raise StructuresError('empty file') from None
    cols = [c.strip().lower() for c in header]
    need = ('id', 'name', 'kind', 'points')
    if any(c not in cols for c in need):
        raise StructuresError('header must include id|name|kind|points')
    i_id = cols.index('id')
    i_name = cols.index('name')
    i_kind = cols.index('kind')
    i_pts = cols.index('points')
    max_i = max(i_id, i_name, i_kind, i_pts)
    for opt in ('color', 'fill', 'fill_opacity', 'opacity', 'width', 'width_mm',
                'line_style', 'linestyle', 'zmin', 'zmax', 'z_bottom', 'z_top',
                'basin', 'bowl'):
        if opt in cols:
            max_i = max(max_i, cols.index(opt))

    records = []
    skipped = []
    seen = set()
    for lineno, row in enumerate(reader, start=2):
        if not row or all(not str(c).strip() for c in row):
            continue
        while len(row) <= max_i:
            row.append('')
        try:
            rid_raw = str(row[i_id]).strip()
            name = str(row[i_name]).strip()
            if not rid_raw or not name:
                raise StructuresError('id and name are required')
            rid = int(float(rid_raw.replace(',', '.')))
            if rid < 1:
                raise StructuresError('id must be ≥ 1')
            if rid in seen:
                raise StructuresError('duplicate id %d' % rid)
            kind = _normalize_kind(row[i_kind])
            points_text = str(row[i_pts]).strip()
            if kind == KIND_AREA:
                minimum = MIN_AREA_VERTICES
            elif kind == KIND_CURVE:
                minimum = MIN_CURVE_VERTICES
            else:
                minimum = MIN_LINE_VERTICES
            points = _parse_chain(points_text, label='id %d' % rid, minimum=minimum)
            # Areas: do not close the flat list (multi-ring wall = outer;inner).
            # Ring closure happens in ``_rings_from_points`` / ``_polygon_geom``.
            style = style_seed_from_row(row, cols, kind)
            zmin = parse_z_value(
                _optional_cell(row, cols, 'zmin')
                or _optional_cell(row, cols, 'z_bottom')
            )
            zmax = parse_z_value(
                _optional_cell(row, cols, 'zmax')
                or _optional_cell(row, cols, 'z_top')
            )
            basin = parse_basin_flag(
                _optional_cell(row, cols, 'basin')
                or _optional_cell(row, cols, 'bowl')
            )
        except StructuresError as exc:
            skipped.append({'line': lineno, 'reason': str(exc)})
            continue
        except (TypeError, ValueError):
            skipped.append({'line': lineno, 'reason': 'invalid id'})
            continue
        seen.add(rid)
        rec = {
            'id': rid,
            'name': name,
            'kind': kind,
            'points': points,
            'points_text': points_text,
            'style': style,
        }
        if zmin is not None:
            rec['zmin'] = zmin
        if zmax is not None:
            rec['zmax'] = zmax
        if basin:
            rec['basin'] = True
        records.append(rec)

    if not records:
        raise StructuresError('no valid structure rows')
    return records, skipped


def _points_text_from_record(rec):
    """Prefer original ``points_text``; else rebuild from vertices."""
    text = str(rec.get('points_text') or '').strip()
    if text:
        return text
    bits = []
    for pt in rec.get('points') or []:
        try:
            x, y, z = float(pt[0]), float(pt[1]), float(pt[2])
        except (TypeError, ValueError, IndexError):
            continue
        bits.append('%.3f,%.3f,%.3f' % (x, y, z))
    return ';'.join(bits)


def _style_cells(kind, style):
    """Effective style → CSV cells (color, fill, fill_opacity, width, line_style)."""
    st = dict(style or {})
    color = parse_color_hex(st.get('color')) or ''
    if is_linear_kind(kind):
        fill = '0'
        opac = ''
    else:
        fill_on = bool(st.get('fill', True))
        fill = '1' if fill_on else '0'
        if fill_on:
            try:
                opac = '%.2f' % max(0.0, min(1.0, float(st.get('fill_opacity', FILL_OPACITY_DEFAULT))))
            except (TypeError, ValueError):
                opac = '%.2f' % FILL_OPACITY_DEFAULT
        else:
            opac = '0'
    try:
        width = '%.2f' % max(
            WIDTH_MM_MIN,
            min(WIDTH_MM_MAX, float(st.get('width_mm', WIDTH_MM_DEFAULT))),
        )
    except (TypeError, ValueError):
        width = '%.2f' % WIDTH_MM_DEFAULT
    line_style = _normalize_line_style(st.get('line_style', LINE_STYLE_SOLID))
    return color, fill, opac, width, line_style


def write_structures_file(path, records, styles=None):
    """Write ``*.structures`` with geometry + effective style columns.

    Header always includes optional style columns so a round-trip keeps colour /
    fill / width. ``styles`` is ``{str(id): effective style}`` from
    ``merge_structure_styles``; missing ids fall back to ``record['style']``.
    """
    if not path:
        raise StructuresError('path required')
    if not str(path).lower().endswith(STRUCTURES_EXT):
        raise StructuresError('file must use the %s extension' % STRUCTURES_EXT)
    if not records:
        raise StructuresError('no structures to save')
    styles = dict(styles or {})
    rows = [['id', 'name', 'kind', 'points', 'color', 'fill', 'fill_opacity',
             'width', 'line_style', 'zmin', 'zmax', 'basin']]
    for rec in records:
        rid = rec.get('id')
        name = str(rec.get('name') or '').strip()
        kind = rec.get('kind') or KIND_LINE
        if rid is None or not name:
            raise StructuresError('id and name are required')
        pts = _points_text_from_record(rec)
        if not pts:
            raise StructuresError('id %s has no points' % rid)
        st = styles.get(str(int(rid))) or styles.get(str(rid)) or rec.get('style') or {}
        color, fill, opac, width, line_style = _style_cells(kind, st)
        extent = extrusion_z_extent(rec)
        if extent:
            zmin_s, zmax_s = '%.3f' % extent[0], '%.3f' % extent[1]
        else:
            zmin_s = '' if rec.get('zmin') is None else '%.3f' % float(rec['zmin'])
            zmax_s = '' if rec.get('zmax') is None else '%.3f' % float(rec['zmax'])
        basin_s = '1' if is_basin_area(rec) or bool(rec.get('basin')) else ''
        rows.append([
            str(int(rid)),
            name,
            kind,
            pts,
            color,
            fill,
            opac,
            width,
            line_style,
            zmin_s,
            zmax_s,
            basin_s,
        ])
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        raise StructuresError('directory not found: %s' % parent)
    try:
        with open(path, 'w', encoding='utf-8', newline='') as fh:
            writer = csv.writer(fh, delimiter='|', lineterminator='\n')
            writer.writerows(rows)
    except OSError as exc:
        raise StructuresError('could not write file: %s' % exc) from exc
    return len(rows) - 1


def _fields():
    fields = QgsFields()
    fields.append(QgsField('id', QVariant.Int))
    fields.append(QgsField('name', QVariant.String))
    fields.append(QgsField('kind', QVariant.String))
    return fields


def _memory_layer(name, crs, geom):
    """Memory layer sharing the excavation CRS (avoid EPSG:25831 fallback)."""
    auth = (crs.authid() or '') if crs is not None and crs.isValid() else ''
    if auth:
        layer = QgsVectorLayer('%s?crs=%s' % (geom, auth), name, 'memory')
    else:
        layer = QgsVectorLayer(geom, name, 'memory')
    if not layer.isValid():
        layer = QgsVectorLayer(geom, name, 'memory')
    if crs is not None and crs.isValid():
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            layer.setCrs(crs)
    return layer


def make_plan_line_layer(name, crs):
    layer = _memory_layer(name, crs, 'LineStringZ')
    if not layer.isValid():
        layer = QgsVectorLayer('LineString', name, 'memory')
    prov = layer.dataProvider()
    for f in _fields():
        prov.addAttributes([QgsField(f)])
    layer.updateFields()
    layer.setCustomProperty('arsysplotqgis', 'structures')
    return layer


def make_plan_area_layer(name, crs):
    layer = _memory_layer(name, crs, 'PolygonZ')
    if not layer.isValid():
        layer = QgsVectorLayer('Polygon', name, 'memory')
    prov = layer.dataProvider()
    for f in _fields():
        prov.addAttributes([QgsField(f)])
    layer.updateFields()
    layer.setCustomProperty('arsysplotqgis', 'structures')
    return layer


def make_section_layer(name, crs):
    layer = _memory_layer(name, crs, 'LineString')
    if not layer.isValid():
        layer = QgsVectorLayer('LineString', name, 'memory')
    prov = layer.dataProvider()
    for f in _fields():
        prov.addAttributes([QgsField(f)])
    layer.updateFields()
    layer.setCustomProperty('arsysplotqgis', 'structures-section')
    return layer


def _polyline_geom(points, with_z=True):
    if with_z:
        pts = [QgsPoint(float(p[0]), float(p[1]), float(p[2])) for p in points]
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            return QgsGeometry.fromPolyline(pts)
    return QgsGeometry.fromPolylineXY([
        QgsPointXY(float(p[0]), float(p[1])) for p in points
    ])


def _polygon_geom(points):
    """Plan polygon from ring vertices; further closed rings become holes.

    First ring = exterior. Extra rings = interior rings (e.g. continuous wall
    band: outer perimeter then inner perimeter). XY only — memory PolygonZ
    still accepts 2D rings.
    """
    rings = _rings_from_points(points, smooth=True)
    if not rings:
        return QgsGeometry()
    xy_rings = []
    for ring in rings:
        xy = [QgsPointXY(float(p[0]), float(p[1])) for p in ring]
        if len(xy) >= MIN_AREA_VERTICES + 1:
            xy_rings.append(xy)
    if not xy_rings:
        return QgsGeometry()
    return QgsGeometry.fromPolygonXY(xy_rings)


def _mono_ink(dark_ui=False):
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


def _line_sym(color, width_mm=WIDTH_MM_DEFAULT, line_style='solid',
              mono=False, dark_ui=False):
    c = _mono_ink(dark_ui) if mono else QColor(color)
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
    return sym


def _area_sym(color, width_mm=WIDTH_MM_DEFAULT, fill_opacity=FILL_OPACITY_DEFAULT,
              line_style='solid', mono=False, dark_ui=False, outline=True):
    c = _mono_ink(dark_ui) if mono else QColor(color)
    width_mm = max(WIDTH_MM_MIN, min(WIDTH_MM_MAX, float(width_mm)))
    pen = _normalize_line_style(line_style)
    try:
        opac = max(0.0, min(1.0, float(fill_opacity)))
    except (TypeError, ValueError):
        opac = FILL_OPACITY_DEFAULT
    fill = QColor(c)
    fill.setAlphaF(opac)
    stroke = QColor(c)
    stroke.setAlpha(255)
    # Basin footprints: fill only — no rim contour (the area that seeds the bowl).
    if not outline:
        stroke.setAlpha(0)
        width_mm = 0.0
        pen = 'no'
    # outline_style uses the same Line combo as polylines (solid/dot/dash…).
    sym = QgsFillSymbol.createSimple({
        'color': L.qgis_color(fill),
        'outline_color': L.qgis_color(stroke),
        'outline_width': str(width_mm),
        'outline_width_unit': 'MM',
        'outline_style': pen,
        'style': 'solid',
    })
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        sym.setColor(fill)
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        for i in range(sym.symbolLayerCount()):
            sl = sym.symbolLayer(i)
            if sl is None:
                continue
            if hasattr(sl, 'setFillColor'):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    sl.setFillColor(fill)
            if hasattr(sl, 'setStrokeColor'):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    sl.setStrokeColor(stroke)
            if hasattr(sl, 'setStrokeWidth'):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    sl.setStrokeWidth(width_mm)
            if hasattr(sl, 'setStrokeStyle'):
                # Map QGIS simple-style names onto Qt pen when possible.
                from qgis.PyQt.QtCore import Qt as _Qt
                if not outline:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        sl.setStrokeStyle(_Qt.PenStyle.NoPen)
                    continue
                style_map = {
                    LINE_STYLE_SOLID: _Qt.PenStyle.SolidLine,
                    LINE_STYLE_DOT: _Qt.PenStyle.DotLine,
                    LINE_STYLE_DASH: _Qt.PenStyle.DashLine,
                    LINE_STYLE_DASH_DOT: _Qt.PenStyle.DashDotLine,
                }
                qt_pen = style_map.get(pen)
                if qt_pen is not None:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        sl.setStrokeStyle(qt_pen)
    return sym


def style_line_layer(layer, styles=None, mono=False, dark_ui=False):
    """Paint line structures from effective ``styles`` map (see merge_structure_styles)."""
    return _style_by_id(
        layer, styles=styles, mono=mono, dark_ui=dark_ui, area=False,
    )


def style_area_layer(layer, styles=None, mono=False, dark_ui=False):
    """Paint area structures from effective ``styles`` map."""
    return _style_by_id(
        layer, styles=styles, mono=mono, dark_ui=dark_ui, area=True,
    )


def style_section_layer(layer, styles=None, mono=False, dark_ui=False):
    """Stroke styles for LONG/TRANS (lines, curves, and area cut outlines)."""
    return _style_by_id(
        layer, styles=styles, mono=mono, dark_ui=dark_ui, area=False,
    )


def _style_by_id(layer, styles=None, mono=False, dark_ui=False, area=False):
    if layer is None:
        return {}
    styles = dict(styles or {})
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
    cmap = {}
    cats = []
    for vid in values:
        key = str(vid)
        st = dict(styles.get(key) or {})
        color = QColor(st.get('color') or '#888888')
        if not color.isValid():
            color = QColor('#888888')
        cmap[key] = QColor(color)
        width_mm = float(st.get('width_mm', WIDTH_MM_DEFAULT))
        line_style = st.get('line_style', LINE_STYLE_SOLID)
        if area:
            opac = float(st.get('fill_opacity', FILL_OPACITY_DEFAULT))
            if not bool(st.get('fill', True)):
                opac = 0.0
            sym = _area_sym(
                color, width_mm=width_mm, fill_opacity=opac,
                line_style=line_style, mono=mono, dark_ui=dark_ui,
            )
        else:
            sym = _line_sym(
                color, width_mm=width_mm, line_style=line_style,
                mono=mono, dark_ui=dark_ui,
            )
        cats.append(
            QgsRendererCategory(vid, sym, names.get(vid, str(vid)))
        )
    if not cats:
        return cmap
    layer.setRenderer(QgsCategorizedSymbolRenderer('id', cats))
    layer.triggerRepaint()
    return cmap


def records_xy_span(records):
    xmin = xmax = ymin = ymax = None
    for rec in records or []:
        for pt in rec.get('points') or []:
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


def records_xyz_extent(records):
    """XYZ bounds of structure vertices, including optional ``zmin``/``zmax``."""
    xmin = xmax = ymin = ymax = zmin = zmax = None
    for rec in records or []:
        for pt in rec.get('points') or []:
            try:
                x, y = float(pt[0]), float(pt[1])
                z = float(pt[2]) if len(pt) > 2 else 0.0
            except (TypeError, ValueError, IndexError):
                continue
            xmin = x if xmin is None else min(xmin, x)
            xmax = x if xmax is None else max(xmax, x)
            ymin = y if ymin is None else min(ymin, y)
            ymax = y if ymax is None else max(ymax, y)
            zmin = z if zmin is None else min(zmin, z)
            zmax = z if zmax is None else max(zmax, z)
        extruded = extrusion_z_extent(rec)
        if extruded is not None:
            zmin = extruded[0] if zmin is None else min(zmin, extruded[0])
            zmax = extruded[1] if zmax is None else max(zmax, extruded[1])
    if xmin is None:
        return None
    return {
        'x': (xmin, xmax),
        'y': (ymin, ymax),
        'z': (zmin, zmax),
    }


def union_xyz_extent(first, second):
    """Union of two ``{x,y,z: (lo, hi)}`` dicts. Missing side is ignored."""
    if not first:
        return dict(second) if second else None
    if not second:
        return dict(first)
    out = {}
    for axis in ('x', 'y', 'z'):
        a = first.get(axis)
        b = second.get(axis)
        if a and b:
            out[axis] = (min(float(a[0]), float(b[0])), max(float(a[1]), float(b[1])))
        elif a:
            out[axis] = (float(a[0]), float(a[1]))
        elif b:
            out[axis] = (float(b[0]), float(b[1]))
    return out or None


def count_vertices_in_xy_box(records, xmin, xmax, ymin, ymax):
    n = 0
    for rec in records or []:
        for pt in rec.get('points') or []:
            try:
                x, y = float(pt[0]), float(pt[1])
            except (TypeError, ValueError, IndexError):
                continue
            if xmin <= x <= xmax and ymin <= y <= ymax:
                n += 1
    return n


def _xy_looks_local(x0, x1, y0, y1):
    return max(abs(x0), abs(x1), abs(y0), abs(y1)) < 10000.0


def _xy_looks_projected(x0, x1, y0, y1):
    return max(abs(x0), abs(x1), abs(y0), abs(y1)) > 100000.0


def grid_mismatch_issue(records, source_xyz):
    """Reject a file whose XY magnitudes cannot belong to the point grid.

    Distant structures on the same site metres are allowed. A local cloud
    paired with projected easting/northing (or the reverse) is not.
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
    tx0, tx1, ty0, ty1 = span
    pts_local = _xy_looks_local(sx0, sx1, sy0, sy1)
    pts_proj = _xy_looks_projected(sx0, sx1, sy0, sy1)
    st_local = _xy_looks_local(tx0, tx1, ty0, ty1)
    st_proj = _xy_looks_projected(tx0, tx1, ty0, ty1)
    if (pts_local and st_proj) or (pts_proj and st_local):
        return (
            "Structure coordinates do not match the loaded excavation points.\n\n"
            "The `.structures` file must use the same site grid and metric "
            "coordinates as the point cloud.\n\n"
            "The file was not loaded."
        )
    return None


def xy_alignment_issue(records, source_xyz):
    """Warn when no structure vertex overlaps the point-cloud neighbourhood.

    Distant structures on the same metric grid are allowed; this is no longer
    a load rejection.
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
    if (
        abs(sx0) < 1e-6
        and abs(sx1 - 1.0) < 1e-6
        and abs(sy0) < 1e-6
        and abs(sy1 - 1.0) < 1e-6
    ):
        return None
    if (sx1 - sx0) <= 2.0 and (sy1 - sy0) <= 2.0 and max(abs(sx0), abs(sy0)) < 2.0:
        return None
    pad_x = max(2.0, 0.25 * (sx1 - sx0))
    pad_y = max(2.0, 0.25 * (sy1 - sy0))
    box = (sx0 - pad_x, sx1 + pad_x, sy0 - pad_y, sy1 + pad_y)
    inside = count_vertices_in_xy_box(records, *box)
    total = 0
    for rec in records or []:
        total += len(rec.get('points') or [])
    if total <= 0 or inside >= total:
        return None
    return (
        "Some structures lie outside the excavation point cloud. "
        "They are loaded because they use the same metric grid; "
        "the drawing frame will include them."
    )


def structure_in_xyz(rec, ranges):
    """True if the structure lies inside the Resources XYZ prism.

    Footprint XY: every vertex must be inside. Z: with ``zmin``/``zmax``
    extrusion the vertical span must **overlap** the Z filter; otherwise every
    vertex Z must lie inside (flat structures).
    """
    if not ranges:
        return True
    points = rec.get('points') or []
    if not points:
        return False
    xy_axes = []
    z_lo = z_hi = None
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
        if key == 'z':
            z_lo, z_hi = lo, hi
        else:
            xy_axes.append((idx, lo, hi))
    for pt in points:
        try:
            coords = (float(pt[0]), float(pt[1]), float(pt[2]))
        except (TypeError, ValueError, IndexError):
            return False
        for idx, lo, hi in xy_axes:
            if coords[idx] < lo or coords[idx] > hi:
                return False
    if z_lo is None:
        return True
    extent = extrusion_z_extent(rec)
    if extent is not None:
        # Overlap between extrusion [z0,z1] and filter [z_lo,z_hi].
        return not (extent[1] < z_lo or extent[0] > z_hi)
    for pt in points:
        try:
            z = float(pt[2])
        except (TypeError, ValueError, IndexError):
            return False
        if z < z_lo or z > z_hi:
            return False
    return True


def fill_plan_line_layer(layer, records, visible_ids=None, ranges=None):
    if layer is None:
        return 0
    vis = None if visible_ids is None else set(visible_ids)
    feats = []
    for rec in records or []:
        kind = rec.get('kind')
        if not is_linear_kind(kind):
            continue
        rid = rec['id']
        if vis is not None and rid not in vis:
            continue
        if not structure_in_xyz(rec, ranges):
            continue
        pts = draw_points_for_record(rec)
        if len(pts) < MIN_LINE_VERTICES:
            continue
        feat = QgsFeature(layer.fields())
        feat.setAttributes([rid, rec['name'], kind or KIND_LINE])
        feat.setGeometry(_polyline_geom(pts, with_z=True))
        feats.append(feat)
    L._replace_features(layer, feats)
    return len(feats)


def fill_plan_area_layer(layer, records, visible_ids=None, ranges=None):
    if layer is None:
        return 0
    vis = None if visible_ids is None else set(visible_ids)
    feats = []
    for rec in records or []:
        if rec.get('kind') != KIND_AREA:
            continue
        rid = rec['id']
        if vis is not None and rid not in vis:
            continue
        if not structure_in_xyz(rec, ranges):
            continue
        pts = rec.get('points') or []
        if len(pts) < MIN_AREA_VERTICES:
            continue
        feat = QgsFeature(layer.fields())
        feat.setAttributes([rid, rec['name'], KIND_AREA])
        feat.setGeometry(_polygon_geom(pts))
        feats.append(feat)
    L._replace_features(layer, feats)
    return len(feats)


def _project_vertex(pt, mode, stretch, profile):
    x, y, z = float(pt[0]), float(pt[1]), float(pt[2])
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


def _clip_edge_rect(u0, v0, z0, u1, v1, z1, u_min, u_max, v_min, v_max):
    """Liang–Barsky clip of one UVZ edge against an axis-aligned UV rectangle.

    Returns ``((u,v,z), (u,v,z))`` or ``None`` if the edge misses the rect.
    Z is interpolated along the edge.
    """
    dx, dy, dz = u1 - u0, v1 - v0, z1 - z0
    p = (-dx, dx, -dy, dy)
    q = (u0 - u_min, u_max - u0, v0 - v_min, v_max - v0)
    t0, t1 = 0.0, 1.0
    for pi, qi in zip(p, q):
        if abs(pi) < 1e-15:
            if qi < 0.0:
                return None
            continue
        t = qi / pi
        if pi < 0.0:
            if t > t1:
                return None
            if t > t0:
                t0 = t
        else:
            if t < t0:
                return None
            if t < t1:
                t1 = t
    if t0 > t1:
        return None
    return (
        (u0 + t0 * dx, v0 + t0 * dy, z0 + t0 * dz),
        (u0 + t1 * dx, v0 + t1 * dy, z0 + t1 * dz),
    )


def _uvz_from_ring(ring, frame):
    """Ring of site XYZ → list of (u, v, z) in the profile frame."""
    out = []
    for pt in ring or []:
        try:
            x, y, z = float(pt[0]), float(pt[1]), float(pt[2])
        except (TypeError, ValueError, IndexError):
            continue
        uv = P.to_uv(x, y, frame)
        if uv is None:
            continue
        out.append((uv[0], uv[1], z))
    return out


def _merge_uvz_segments(segments, tol=1e-6):
    """Join clipped edge pieces into polylines when endpoints meet."""
    segs = [list(s) for s in segments if s and len(s) >= 2]
    if not segs:
        return []
    chains = [segs[0]]
    for seg in segs[1:]:
        last = chains[-1]
        a0, a1 = last[0], last[-1]
        b0, b1 = seg[0], seg[-1]

        def _near(p, q):
            return (
                abs(p[0] - q[0]) <= tol
                and abs(p[1] - q[1]) <= tol
                and abs(p[2] - q[2]) <= tol
            )

        if _near(a1, b0):
            last.extend(seg[1:])
        elif _near(a1, b1):
            last.extend(list(reversed(seg[:-1])))
        elif _near(a0, b1):
            chains[-1] = list(seg[:-1]) + last
        elif _near(a0, b0):
            chains[-1] = list(reversed(seg[1:])) + last
        else:
            chains.append(seg)
    return [c for c in chains if len(c) >= 2]


def _hz_from_uv(u, v, z, mode, stretch, frame, proj):
    xy = P.xy_from_uv(u, v, frame)
    if xy is None:
        return None
    h = P.section_h(mode, xy[0], xy[1], frame, projection=proj)
    if h is None:
        return None
    return (h, z * stretch)


def _prism_rect_hz(h0, h1, z_lo, z_hi, stretch):
    """Closed rectangle in section space for one footprint cut segment."""
    za, zb = z_lo * stretch, z_hi * stretch
    return [(h0, za), (h0, zb), (h1, zb), (h1, za), (h0, za)]


def _basin_u_hz(h_rim0, h_rim1, h_bot0, h_bot1, z_lo, z_hi, stretch):
    """Open U in section space: rim → flat bottom → rim (basin cut)."""
    za, zb = z_hi * stretch, z_lo * stretch
    return [(h_rim0, za), (h_bot0, zb), (h_bot1, zb), (h_rim1, za)]


def _area_cut_hz_chains(rec, mode, stretch, profile):
    """Area → list of (h, z*stretch) polylines for LONG/TRANS.

    Flat areas: clipped ring edges (Profile) or full ring projection.
    Prism extrusions (``zmin``/``zmax``): vertical rectangles per cut segment.
    Basin extrusions: a U silhouette (rim → flat bottom → rim). Plan stays
    the footprint.
    """
    rings = _rings_from_points(rec.get('points') or [], smooth=True)
    if not rings:
        return []
    extent = extrusion_z_extent(rec)
    basin = bool(extent) and is_basin_area(rec)
    chains_hz = []
    if profile:
        frame = profile.get('frame')
        try:
            wide_m = float(profile.get('wide_m') or 0.0)
        except (TypeError, ValueError):
            wide_m = 0.0
        if frame is None or wide_m <= 0.0:
            return []
        half = wide_m * 0.5
        _ax, _ay, _c, _s, length = frame
        if length <= 0.0 or half <= 0.0:
            return []
        proj = P.normalize_projection(profile.get('projection'))
        clipped = []
        for ring in rings:
            uvz = _uvz_from_ring(ring, frame)
            if len(uvz) < 2:
                continue
            for i in range(len(uvz) - 1):
                a, b = uvz[i], uvz[i + 1]
                hit = _clip_edge_rect(
                    a[0], a[1], a[2], b[0], b[1], b[2],
                    0.0, length, -half, half,
                )
                if hit is None:
                    continue
                clipped.append([hit[0], hit[1]])
        if extent is not None:
            z_lo, z_hi = extent
            if basin:
                hs = []
                for seg in clipped:
                    if len(seg) < 2:
                        continue
                    (u0, v0, _z0), (u1, v1, _z1) = seg[0], seg[1]
                    p0 = _hz_from_uv(u0, v0, z_hi, mode, 1.0, frame, proj)
                    p1 = _hz_from_uv(u1, v1, z_hi, mode, 1.0, frame, proj)
                    if p0 is not None:
                        hs.append(p0[0])
                    if p1 is not None:
                        hs.append(p1[0])
                if len(hs) >= 2:
                    h0, h1 = min(hs), max(hs)
                    mid = 0.5 * (h0 + h1)
                    half_span = 0.5 * (h1 - h0) * BASIN_BOTTOM_SCALE
                    chains_hz.append(
                        _basin_u_hz(
                            h0, h1, mid - half_span, mid + half_span,
                            z_lo, z_hi, stretch,
                        )
                    )
                return chains_hz
            for seg in clipped:
                if len(seg) < 2:
                    continue
                (u0, v0, _z0), (u1, v1, _z1) = seg[0], seg[1]
                p0 = _hz_from_uv(u0, v0, z_lo, mode, 1.0, frame, proj)
                p1 = _hz_from_uv(u1, v1, z_lo, mode, 1.0, frame, proj)
                if p0 is None or p1 is None:
                    continue
                chains_hz.append(
                    _prism_rect_hz(p0[0], p1[0], z_lo, z_hi, stretch)
                )
            return chains_hz
        for chain in _merge_uvz_segments(clipped):
            hz = []
            for u, v, z in chain:
                mapped = _hz_from_uv(u, v, z, mode, stretch, frame, proj)
                if mapped is not None:
                    hz.append(mapped)
            if len(hz) >= 2:
                chains_hz.append(hz)
        return chains_hz

    # No Profile.
    if extent is not None:
        z_lo, z_hi = extent
        if basin:
            core = _ring_xy_core(rings[0])
            bot = _basin_bottom_xy(core)
            if len(core) >= 3 and len(bot) >= 3:
                hs_rim = [
                    (p[0] if mode == 'long' else p[1]) for p in core
                ]
                hs_bot = [
                    (p[0] if mode == 'long' else p[1]) for p in bot
                ]
                # U uses the fictitious floor span (no stroke of that ring in 3D).
                chains_hz.append(
                    _basin_u_hz(
                        min(hs_rim), max(hs_rim),
                        min(hs_bot), max(hs_bot),
                        z_lo, z_hi, stretch,
                    )
                )
            return chains_hz
        for ring in rings:
            pts = []
            for pt in ring:
                try:
                    pts.append((float(pt[0]), float(pt[1])))
                except (TypeError, ValueError, IndexError):
                    continue
            if len(pts) < 2:
                continue
            for i in range(len(pts) - 1):
                x0, y0 = pts[i]
                x1, y1 = pts[i + 1]
                h0 = x0 if mode == 'long' else y0
                h1 = x1 if mode == 'long' else y1
                chains_hz.append(_prism_rect_hz(h0, h1, z_lo, z_hi, stretch))
        return chains_hz

    for ring in rings:
        hz = []
        for pt in ring:
            try:
                x, y, z = float(pt[0]), float(pt[1]), float(pt[2])
            except (TypeError, ValueError, IndexError):
                continue
            if mode == 'long':
                hz.append((x, z * stretch))
            else:
                hz.append((y, z * stretch))
        if len(hz) >= 2:
            chains_hz.append(hz)
    return chains_hz


def _ring_xy_core(ring):
    """Ring XYZ/XY → open XY core (no duplicate close)."""
    xy = []
    for pt in ring or []:
        try:
            xy.append((float(pt[0]), float(pt[1])))
        except (TypeError, ValueError, IndexError):
            return []
    if (
        len(xy) >= 2
        and abs(xy[0][0] - xy[-1][0]) <= 1e-9
        and abs(xy[0][1] - xy[-1][1]) <= 1e-9
    ):
        xy = xy[:-1]
    return xy if len(xy) >= 2 else []


def _ring_at_z(core_xy, z):
    """Closed XYZ ring from open XY core."""
    pts = [(x, y, z) for x, y in core_xy]
    pts.append((core_xy[0][0], core_xy[0][1], z))
    return pts


def _ring_centroid_xy(core_xy):
    """Area-weighted centroid of an open XY ring, or vertex mean."""
    if not core_xy:
        return None
    n = len(core_xy)
    if n == 1:
        return core_xy[0]
    area = 0.0
    cx = cy = 0.0
    for i in range(n):
        x0, y0 = core_xy[i]
        x1, y1 = core_xy[(i + 1) % n]
        cross = x0 * y1 - x1 * y0
        area += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    if abs(area) < 1e-12:
        return (
            sum(p[0] for p in core_xy) / n,
            sum(p[1] for p in core_xy) / n,
        )
    area *= 0.5
    return (cx / (6.0 * area), cy / (6.0 * area))


def _basin_center_xy(core_xy):
    """Stable interior reference for basin inset (vertex mean).

    Prefer mean over shoelace centroid: irregular / densified rings can put the
    area centroid near an edge; scaling toward it then warps the fictitious
    floor so it no longer tracks the rim under camera motion.
    """
    if not core_xy:
        return None
    n = len(core_xy)
    return (
        sum(p[0] for p in core_xy) / n,
        sum(p[1] for p in core_xy) / n,
    )


def _basin_bottom_xy(core_xy, scale=None):
    """Flat-bottom ring: rim scaled toward a stable centre (open XY)."""
    if not core_xy or len(core_xy) < 3:
        return []
    try:
        s = float(BASIN_BOTTOM_SCALE if scale is None else scale)
    except (TypeError, ValueError):
        s = BASIN_BOTTOM_SCALE
    s = max(0.05, min(0.95, s))
    cxy = _basin_center_xy(core_xy)
    if cxy is None:
        return []
    cx, cy = cxy
    return [(cx + s * (x - cx), cy + s * (y - cy)) for x, y in core_xy]


def _orient2d(a, b, c):
    """Signed parallelogram area of triangle ABC (>0 = CCW)."""
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _point_in_tri_xy(p, a, b, c, eps=1e-12):
    """True if ``p`` lies inside or on triangle ABC."""
    d1 = _orient2d(p, a, b)
    d2 = _orient2d(p, b, c)
    d3 = _orient2d(p, c, a)
    has_neg = (d1 < -eps) or (d2 < -eps) or (d3 < -eps)
    has_pos = (d1 > eps) or (d2 > eps) or (d3 > eps)
    return not (has_neg and has_pos)


def _triangulate_xy_ring(core_xy):
    """Ear-clip a simple open XY ring → triangles as ``((x,y),…)×3``.

    Fan-from-vertex / fan-from-centroid is wrong for concave bowls (e.g. an
    irregular hearth): exterior triangles make the fill look tilted and, under
    camera motion, as if it orbited apart from the rim. Returns ``[]`` if the
    ring is degenerate or ear-clip fails (caller may fall back).
    """
    pts = []
    for p in core_xy or ():
        try:
            pts.append((float(p[0]), float(p[1])))
        except (TypeError, ValueError, IndexError):
            return []
    if len(pts) < 3:
        return []
    # Drop consecutive duplicates.
    cleaned = [pts[0]]
    for p in pts[1:]:
        if abs(p[0] - cleaned[-1][0]) > 1e-12 or abs(p[1] - cleaned[-1][1]) > 1e-12:
            cleaned.append(p)
    if len(cleaned) >= 2 and (
        abs(cleaned[0][0] - cleaned[-1][0]) <= 1e-12
        and abs(cleaned[0][1] - cleaned[-1][1]) <= 1e-12
    ):
        cleaned = cleaned[:-1]
    pts = cleaned
    n0 = len(pts)
    if n0 < 3:
        return []
    # Work in CCW order (positive area).
    if _ring_signed_area_xy(pts) < 0.0:
        pts = list(reversed(pts))
    idxs = list(range(len(pts)))
    tris = []
    guard = 0
    limit = max(64, len(idxs) * len(idxs))
    while len(idxs) > 3 and guard < limit:
        guard += 1
        m = len(idxs)
        ear = None
        for i in range(m):
            i0 = idxs[(i - 1) % m]
            i1 = idxs[i]
            i2 = idxs[(i + 1) % m]
            a, b, c = pts[i0], pts[i1], pts[i2]
            if _orient2d(a, b, c) <= 1e-14:
                continue
            blocked = False
            for j in idxs:
                if j in (i0, i1, i2):
                    continue
                if _point_in_tri_xy(pts[j], a, b, c):
                    blocked = True
                    break
            if blocked:
                continue
            ear = i
            tris.append((a, b, c))
            break
        if ear is None:
            return []
        del idxs[ear]
    if len(idxs) == 3:
        a, b, c = pts[idxs[0]], pts[idxs[1]], pts[idxs[2]]
        if abs(_orient2d(a, b, c)) > 1e-14:
            tris.append((a, b, c))
    return tris


def _ring_signed_area_xy(core_xy):
    """Signed area of an open XY ring (shoelace; >0 = CCW)."""
    n = len(core_xy or ())
    if n < 3:
        return 0.0
    area = 0.0
    for i in range(n):
        x0, y0 = core_xy[i]
        x1, y1 = core_xy[(i + 1) % n]
        area += x0 * y1 - x1 * y0
    return 0.5 * area


def area_chains_for_3d(rec):
    """XYZ chains for 3D: flat rings or extruded outline.

    Prism wireframe: top + bottom rings only (no vertical posts).
    Basin (``basin=1``): only the **real** rim at ``zmax`` (the area that
    defines the structure). The fictitious flat-bottom ring is not stroked —
    it exists only as filled faces. Basin rings stay undensified so the rim
    matches the ear-clipped floor (Catmull on concave hearths self-crosses).
    Each item is ``(points, closed)``.
    """
    basin = is_basin_area(rec)
    rings = _rings_from_points(
        rec.get('points') or [], smooth=not basin,
    )
    if not rings:
        return []
    extent = extrusion_z_extent(rec)
    out = []
    if extent is None:
        for ring in rings:
            pts = []
            for pt in ring:
                try:
                    pts.append((float(pt[0]), float(pt[1]), float(pt[2])))
                except (TypeError, ValueError, IndexError):
                    pts = []
                    break
            if len(pts) >= 2:
                out.append((pts, True))
        return out
    z_lo, z_hi = extent
    for ring in rings:
        core = _ring_xy_core(ring)
        if not core:
            continue
        # Real footprint rim (always).
        out.append((_ring_at_z(core, z_hi), True))
        if basin:
            # Skip fictitious bottom-ring stroke (faces carry the cubeta).
            continue
        out.append((_ring_at_z(core, z_lo), True))
    return out


def _linear_xy_path(rec):
    """Open XY path for a line/curve (densified when curve)."""
    xy = []
    for pt in draw_points_for_record(rec):
        try:
            xy.append((float(pt[0]), float(pt[1])))
        except (TypeError, ValueError, IndexError):
            return []
    return xy if len(xy) >= 2 else []


def _linear_cut_hz_chains(rec, mode, stretch, profile):
    """Line/curve → section polylines; with ``zmin``/``zmax`` → vertical rects."""
    path = draw_points_for_record(rec)
    if len(path) < 2:
        return []
    extent = extrusion_z_extent(rec)
    chains_hz = []
    if profile:
        frame = profile.get('frame')
        try:
            wide_m = float(profile.get('wide_m') or 0.0)
        except (TypeError, ValueError):
            wide_m = 0.0
        if frame is None or wide_m <= 0.0:
            return []
        half = wide_m * 0.5
        _ax, _ay, _c, _s, length = frame
        if length <= 0.0 or half <= 0.0:
            return []
        proj = P.normalize_projection(profile.get('projection'))
        uvz = _uvz_from_ring(path, frame)
        if len(uvz) < 2:
            return []
        clipped = []
        for i in range(len(uvz) - 1):
            a, b = uvz[i], uvz[i + 1]
            hit = _clip_edge_rect(
                a[0], a[1], a[2], b[0], b[1], b[2],
                0.0, length, -half, half,
            )
            if hit is None:
                continue
            clipped.append([hit[0], hit[1]])
        if extent is not None:
            z_lo, z_hi = extent
            for seg in clipped:
                if len(seg) < 2:
                    continue
                (u0, v0, _z0), (u1, v1, _z1) = seg[0], seg[1]
                p0 = _hz_from_uv(u0, v0, z_lo, mode, 1.0, frame, proj)
                p1 = _hz_from_uv(u1, v1, z_lo, mode, 1.0, frame, proj)
                if p0 is None or p1 is None:
                    continue
                chains_hz.append(
                    _prism_rect_hz(p0[0], p1[0], z_lo, z_hi, stretch)
                )
            return chains_hz
        for chain in _merge_uvz_segments(clipped):
            hz = []
            for u, v, z in chain:
                mapped = _hz_from_uv(u, v, z, mode, stretch, frame, proj)
                if mapped is not None:
                    hz.append(mapped)
            if len(hz) >= 2:
                chains_hz.append(hz)
        return chains_hz

    if extent is not None:
        z_lo, z_hi = extent
        xy = _linear_xy_path(rec)
        for i in range(len(xy) - 1):
            x0, y0 = xy[i]
            x1, y1 = xy[i + 1]
            h0 = x0 if mode == 'long' else y0
            h1 = x1 if mode == 'long' else y1
            chains_hz.append(_prism_rect_hz(h0, h1, z_lo, z_hi, stretch))
        return chains_hz

    hz = []
    for pt in path:
        mapped = _project_vertex(pt, mode, stretch, None)
        if mapped is not None:
            hz.append(mapped)
    return [hz] if len(hz) >= 2 else []


def linear_chains_for_3d(rec):
    """XYZ chains for 3D line/curve: path, or extruded curtain (top + bottom).

    Extruded wireframe is outline only — no vertical posts along the path.
    Each item is ``(points, closed)``.
    """
    path = draw_points_for_record(rec)
    if len(path) < 2:
        return []
    extent = extrusion_z_extent(rec)
    if extent is None:
        pts = []
        for pt in path:
            try:
                pts.append((float(pt[0]), float(pt[1]), float(pt[2])))
            except (TypeError, ValueError, IndexError):
                return []
        return [(pts, False)] if len(pts) >= 2 else []
    z_lo, z_hi = extent
    xy = _linear_xy_path(rec)
    if len(xy) < 2:
        return []
    top = [(x, y, z_hi) for x, y in xy]
    bot = [(x, y, z_lo) for x, y in xy]
    return [(top, False), (bot, False)]


def linear_faces_for_3d(rec):
    """Vertical ribbon quads along an extruded line/curve (for Fill in 3D)."""
    extent = extrusion_z_extent(rec)
    if extent is None:
        return []
    z_lo, z_hi = extent
    xy = _linear_xy_path(rec)
    if len(xy) < 2:
        return []
    faces = []
    for i in range(len(xy) - 1):
        x0, y0 = xy[i]
        x1, y1 = xy[i + 1]
        faces.append((
            [
                (x0, y0, z_lo),
                (x1, y1, z_lo),
                (x1, y1, z_hi),
                (x0, y0, z_hi),
                (x0, y0, z_lo),
            ],
            [],
        ))
    return faces


def area_faces_for_3d(rec):
    """Fillable faces for 3D when style ``fill`` is on.

    Each item: ``(outer_pts, hole_pts_list)`` — closed XYZ rings. Flat areas
    yield one horizontal face (exterior + holes). Prism extrusions yield top +
    bottom horizontals and vertical quads. Basin extrusions yield a flat
    bottom (scaled rim at ``zmin``) plus sloping side quads up to the rim
    (``zmax``) — a cubeta, not a cone to a point. Basin rings are not
    Catmull-densified (concave hearths self-cross under densify).
    """
    basin = is_basin_area(rec)
    rings = _rings_from_points(
        rec.get('points') or [], smooth=not basin,
    )
    if not rings:
        return []
    cores = []
    for ring in rings:
        core = _ring_xy_core(ring)
        if core:
            cores.append(core)
    if not cores:
        return []
    extent = extrusion_z_extent(rec)
    faces = []
    if extent is None:
        # Mean Z of exterior vertices.
        zs = []
        for pt in rings[0]:
            with suppress(TypeError, ValueError, IndexError):
                zs.append(float(pt[2]))
        z = sum(zs) / len(zs) if zs else 0.0
        outer = _ring_at_z(cores[0], z)
        holes = [_ring_at_z(c, z) for c in cores[1:]]
        faces.append((outer, holes))
        return faces
    z_lo, z_hi = extent
    if basin:
        # Cubeta: one planar floor polygon + one quad per rim edge.
        # Do not emit dozens of independently depth-sorted triangles — in the
        # software painter that makes a translucent bowl look like it spins on
        # itself while the camera orbits. The 3D view paints all faces of one
        # structure as a single depth unit.
        core = cores[0]
        bot = _basin_bottom_xy(core)
        if len(bot) < 3:
            return []
        n = min(len(core), len(bot))
        core = core[:n]
        bot = bot[:n]
        faces.append((_ring_at_z(bot, z_lo), []))
        for i in range(n):
            bx0, by0 = bot[i]
            bx1, by1 = bot[(i + 1) % n]
            x0, y0 = core[i]
            x1, y1 = core[(i + 1) % n]
            faces.append((
                [
                    (x0, y0, z_hi),
                    (x1, y1, z_hi),
                    (bx1, by1, z_lo),
                    (bx0, by0, z_lo),
                    (x0, y0, z_hi),
                ],
                [],
            ))
        return faces
    faces.append((
        _ring_at_z(cores[0], z_hi),
        [_ring_at_z(c, z_hi) for c in cores[1:]],
    ))
    faces.append((
        _ring_at_z(cores[0], z_lo),
        [_ring_at_z(c, z_lo) for c in cores[1:]],
    ))
    for core in cores:
        n = len(core)
        for i in range(n):
            x0, y0 = core[i]
            x1, y1 = core[(i + 1) % n]
            faces.append((
                [
                    (x0, y0, z_lo),
                    (x1, y1, z_lo),
                    (x1, y1, z_hi),
                    (x0, y0, z_hi),
                    (x0, y0, z_lo),
                ],
                [],
            ))
    return faces


def structure_in_profile(rec, profile):
    if not profile:
        return True
    frame = profile.get('frame')
    try:
        wide_m = float(profile.get('wide_m') or 0.0)
    except (TypeError, ValueError):
        wide_m = 0.0
    if frame is None or wide_m <= 0.0:
        return False
    kind = rec.get('kind')
    if kind == KIND_AREA:
        # Vertex-in-corridor OR any ring edge clipped by the UV rectangle.
        for pt in rec.get('points') or []:
            if P.in_corridor(pt[0], pt[1], frame, wide_m):
                return True
        return bool(_area_cut_hz_chains(rec, 'long', 1.0, profile))
    for pt in rec.get('points') or []:
        if P.in_corridor(pt[0], pt[1], frame, wide_m):
            return True
    return False


def fill_section_layer(layer, records, mode, z_stretch=1.0, profile=None,
                       visible_ids=None, ranges=None):
    """Project line/curve/area structures onto Long / Trans.

    Areas become cut outlines (clipped ring edges with Profile; full rings
    without). Still LineString features so Export / To QGIS stay unchanged.
    """
    if layer is None:
        return 0
    try:
        stretch = max(0.01, float(z_stretch))
    except (TypeError, ValueError):
        stretch = 1.0
    vis = None if visible_ids is None else set(visible_ids)
    feats = []
    for rec in records or []:
        kind = rec.get('kind')
        rid = rec['id']
        if vis is not None and rid not in vis:
            continue
        if not structure_in_xyz(rec, ranges):
            continue
        if profile and not structure_in_profile(rec, profile):
            continue
        if kind == KIND_AREA:
            chains = _area_cut_hz_chains(
                rec, mode, stretch, profile if profile else None
            )
            for hz in chains:
                if len(hz) < MIN_LINE_VERTICES:
                    continue
                feat = QgsFeature(layer.fields())
                feat.setAttributes([rid, rec['name'], KIND_AREA])
                feat.setGeometry(_polyline_geom(
                    [(p[0], p[1], 0.0) for p in hz], with_z=False
                ))
                feats.append(feat)
            continue
        if not is_linear_kind(kind):
            continue
        # Densify curves in site XYZ first; with zmin/zmax → vertical curtain cuts.
        chains = _linear_cut_hz_chains(
            rec, mode, stretch, profile if profile else None
        )
        for hz in chains:
            if len(hz) < MIN_LINE_VERTICES:
                continue
            feat = QgsFeature(layer.fields())
            feat.setAttributes([rid, rec['name'], kind or KIND_LINE])
            feat.setGeometry(_polyline_geom(
                [(p[0], p[1], 0.0) for p in hz], with_z=False
            ))
            feats.append(feat)
    L._replace_features(layer, feats)
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        layer.setCustomProperty('arsysplotqgis_z_stretch', '%.6g' % stretch)
        layer.setCustomProperty(
            'arsysplotqgis_profile', '1' if profile else '0',
        )
    return len(feats)
