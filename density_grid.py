"""Density grid overlay + CSV (Phase 2 — removable as a unit).

Aggregates the Plan KDE raster onto a coarser metre grid for an on-screen
“classic” coloured-cell heatmap with optional value labels, and for CSV
export. Metric can be mean KDE or find/record count per cell.

Delete this module and the dock/overlay hooks tagged
``Density grid (Phase 2)`` to remove without leftover behaviour.
"""
from __future__ import annotations

import csv
import math
from contextlib import suppress

from qgis.PyQt.QtGui import QColor

from . import density as D

METRICS = ('kde', 'count')


def clamp_cell_m(value, fallback=0.5):
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = float(fallback)
    if not math.isfinite(v) or v <= 0.0:
        v = float(fallback)
    return max(0.1, min(20.0, v))


def normalize_metric(metric):
    m = str(metric or 'kde').strip().lower()
    return m if m in METRICS else 'kde'


def suggest_cell_m(rlayer, fallback=0.5):
    """Default grid ≈ 4× KDE pixel, snapped to a readable step."""
    pix = fallback
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        provider = rlayer.dataProvider()
        if provider is not None:
            w = float(provider.xSize() or 0)
            ext = rlayer.extent()
            if w > 0 and ext is not None and not ext.isEmpty():
                pix = abs(float(ext.xMaximum() - ext.xMinimum()) / w)
    target = max(0.25, float(pix) * 4.0)
    for step in (0.25, 0.5, 1.0, 2.0, 2.5, 5.0, 10.0):
        if target <= step * 1.15:
            return clamp_cell_m(step, fallback)
    return clamp_cell_m(target, fallback)


def _class_color(value, vmin, vmax, levels, scheme, invert):
    vmin = max(0.0, float(vmin))
    vmax = max(vmin, float(vmax))
    n = max(3, min(16, int(levels or 8)))
    if vmax <= vmin:
        t = 0.5
        idx = 0
    else:
        span = vmax - vmin
        pos = max(0.0, min(span, float(value) - vmin))
        idx = min(n - 1, int(pos / span * n)) if span > 0 else 0
        if idx >= n:
            idx = n - 1
        t = idx / float(n - 1) if n > 1 else 0.5
    hex_col = D.color_at(t, scheme=scheme, invert=bool(invert))
    color = QColor(hex_col)
    if not color.isValid():
        color = QColor(80, 160, 80)
    color.setAlpha(110)
    return idx, color


def _format_label(value, metric):
    metric = normalize_metric(metric)
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ''
    if metric == 'count':
        return f'{round(v):d}'
    if v >= 10.0:
        return f'{v:.0f}'
    return f'{v:.1f}'


def aggregate_plan_grid(
    rlayer,
    cell_m,
    *,
    point_layer=None,
    metric='kde',
    clip_min=None,
    clip_max=None,
    levels=8,
    scheme='viridis',
    invert=False,
):
    """Return list of cell dicts for Plan overlay / CSV.

    Each item includes ``kde``, ``pct``, ``count``, plus ``value`` / ``label`` /
    ``class`` / ``color`` for the selected ``metric`` (``kde`` | ``count``).
    """
    metric = normalize_metric(metric)
    if rlayer is None or not rlayer.isValid():
        return []
    provider = rlayer.dataProvider()
    if provider is None:
        return []
    cell = clamp_cell_m(cell_m)
    extent = rlayer.extent()
    if extent is None or extent.isEmpty():
        return []
    xmin = float(extent.xMinimum())
    xmax = float(extent.xMaximum())
    ymin = float(extent.yMinimum())
    ymax = float(extent.yMaximum())
    if xmax <= xmin or ymax <= ymin:
        return []

    limits = D.raster_limits(rlayer)
    if limits is None:
        return []
    peak = float(limits['max'])
    if not math.isfinite(peak) or peak <= 0.0:
        return []
    vmin = 0.0 if clip_min is None else max(0.0, float(clip_min))
    vmax = peak if clip_max is None else float(clip_max)
    vmax = max(vmin, min(peak, vmax))
    scheme = D.resolve_scheme(scheme)

    if abs(cell - round(cell)) < 1e-9:
        origin_x = math.floor(xmin / cell) * cell
        origin_y = math.floor(ymin / cell) * cell
    else:
        origin_x = xmin
        origin_y = ymin

    nx = max(1, math.ceil((xmax - origin_x) / cell))
    ny = max(1, math.ceil((ymax - origin_y) / cell))
    if nx * ny > 20000:
        scale = math.sqrt(20000.0 / float(nx * ny))
        cell = clamp_cell_m(cell / scale)
        nx = max(1, math.ceil((xmax - origin_x) / cell))
        ny = max(1, math.ceil((ymax - origin_y) / cell))

    kde_sums = [[0.0] * nx for _ in range(ny)]
    kde_n = [[0] * nx for _ in range(ny)]
    find_n = [[0] * nx for _ in range(ny)]

    rw = int(provider.xSize() or 0)
    rh = int(provider.ySize() or 0)
    if rw < 1 or rh < 1:
        return []
    ncells = rw * rh
    if ncells > 800000:
        scale = math.sqrt(800000.0 / float(ncells))
        rw = max(64, int(rw * scale))
        rh = max(64, int(rh * scale))
    try:
        block = provider.block(1, extent, rw, rh)
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return []
    if block is None:
        return []

    dx = (xmax - xmin) / float(rw)
    dy = (ymax - ymin) / float(rh)
    for row in range(rh):
        y = ymax - (row + 0.5) * dy
        for col in range(rw):
            x = xmin + (col + 0.5) * dx
            try:
                val = float(block.value(row, col))
            except (AttributeError, RuntimeError, TypeError, ValueError):
                continue
            if not math.isfinite(val) or val <= 0.0:
                continue
            ix = int((x - origin_x) / cell)
            iy = int((y - origin_y) / cell)
            if ix < 0 or iy < 0 or ix >= nx or iy >= ny:
                continue
            kde_sums[iy][ix] += val
            kde_n[iy][ix] += 1

    if point_layer is not None and point_layer.isValid():
        for feat in point_layer.getFeatures():
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue
            x = y = None
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pt = geom.constGet()
                x = float(pt.x())
                y = float(pt.y())
            if x is None or y is None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    pxy = geom.asPoint()
                    x = float(pxy.x())
                    y = float(pxy.y())
            if x is None or y is None:
                continue
            if not math.isfinite(x) or not math.isfinite(y):
                continue
            ix = int((x - origin_x) / cell)
            iy = int((y - origin_y) / cell)
            if ix < 0 or iy < 0 or ix >= nx or iy >= ny:
                continue
            find_n[iy][ix] += 1

    # Colour stretch for count mode = 1 … max count (or 0…max).
    max_count = 0
    for iy in range(ny):
        for ix in range(nx):
            max_count = max(max_count, find_n[iy][ix])

    out = []
    for iy in range(ny):
        y0 = origin_y + iy * cell
        y1 = y0 + cell
        if y1 < ymin or y0 > ymax:
            continue
        for ix in range(nx):
            kn = kde_n[iy][ix]
            kde = (kde_sums[iy][ix] / float(kn)) if kn > 0 else 0.0
            count = int(find_n[iy][ix])
            if metric == 'count':
                if count < 1:
                    continue
                value = float(count)
                cmin, cmax = 0.0, float(max(1, max_count))
            else:
                if kn < 1 or kde <= 0.0:
                    continue
                value = kde
                cmin, cmax = vmin, vmax
            x0 = origin_x + ix * cell
            x1 = x0 + cell
            if x1 < xmin or x0 > xmax:
                continue
            pct = 100.0 * kde / peak if peak > 0 and kde > 0 else 0.0
            cls, color = _class_color(
                value, cmin, cmax, levels, scheme, invert,
            )
            out.append({
                'x_min': x0,
                'x_max': x1,
                'y_min': y0,
                'y_max': y1,
                'x_c': 0.5 * (x0 + x1),
                'y_c': 0.5 * (y0 + y1),
                'kde': kde,
                'pct': pct,
                'count': count,
                'metric': metric,
                'value': value,
                'label': _format_label(value, metric),
                'class': cls,
                'color': color,
            })
    return out


def write_csv(path, cells):
    """Write aggregated cells to CSV (kde, pct, count, extents)."""
    fields = (
        'x_min', 'x_max', 'y_min', 'y_max', 'x_c', 'y_c',
        'kde', 'pct', 'count', 'class',
    )
    # Metres: fixed decimals so x_c/y_c do not show binary float noise
    # (e.g. 3 vs 15 digits) from 0.5 * (min + max).
    coord_nd = 6
    kde_nd = 6
    pct_nd = 4

    def _round(val, nd):
        try:
            return round(float(val), nd)
        except (TypeError, ValueError):
            return val

    with open(path, 'w', newline='', encoding='utf-8') as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        for cell in cells or []:
            row = {k: cell.get(k) for k in fields}
            for key in ('x_min', 'x_max', 'y_min', 'y_max', 'x_c', 'y_c'):
                row[key] = _round(row.get(key), coord_nd)
            row['kde'] = _round(row.get('kde'), kde_nd)
            row['pct'] = _round(row.get('pct'), pct_nd)
            with suppress(TypeError, ValueError):
                row['count'] = int(row.get('count') or 0)
            writer.writerow(row)
    return path
