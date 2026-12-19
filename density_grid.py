"""Density grid: Plan overlay, CSV, and To QGIS layers (Phase 2).

Aggregates the Plan KDE onto a coarser metre grid for an on-screen classic
coloured-cell heatmap (optional Values), CSV export, and publishing to the
QGIS legend as separate fill / reticule / values layers.

Delete this module and the dock/overlay hooks tagged
``Density grid (Phase 2)`` to remove without leftover behaviour.
"""
from __future__ import annotations

import csv
import math
from contextlib import suppress

from qgis.PyQt.QtGui import QColor

from .i18n_ui import t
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
    n = D._class_count(levels or 8)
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


def _bin_xy_counts(find_n, xs, ys, origin_x, origin_y, cell, nx, ny):
    """Increment ``find_n[iy][ix]`` for each finite (x, y) in grid cells."""
    if xs is None or ys is None:
        return
    n = min(len(xs), len(ys))
    if n < 1 or cell <= 0.0 or nx < 1 or ny < 1:
        return
    for i in range(n):
        try:
            x = float(xs[i])
            y = float(ys[i])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(x) or not math.isfinite(y):
            continue
        ix = int((x - origin_x) / cell)
        iy = int((y - origin_y) / cell)
        if ix < 0 or iy < 0 or ix >= nx or iy >= ny:
            continue
        find_n[iy][ix] += 1


def aggregate_plan_grid(
    rlayer,
    cell_m,
    *,
    point_layer=None,
    point_xy=None,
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

    ``point_xy`` is optional ``(xs, ys)`` sequences (e.g. full filter from the
    point store). When set, Count bins those coordinates instead of iterating
    ``point_layer`` (preferred for exact counts on large tables).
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

    if point_xy is not None:
        xs, ys = point_xy if len(point_xy) >= 2 else (None, None)
        _bin_xy_counts(find_n, xs, ys, origin_x, origin_y, cell, nx, ny)
    elif point_layer is not None and point_layer.isValid():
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
                # Optional Count-domain stretch (Count units / Min–Max).
                if clip_min is not None or clip_max is not None:
                    cmin = 0.0 if clip_min is None else max(0.0, float(clip_min))
                    cmax = (
                        float(max(1, max_count))
                        if clip_max is None
                        else max(cmin, float(clip_max))
                    )
                else:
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


# --- To QGIS: fill (colours) + reticule (lines) + values (if Values On) ---

def _cell_fill_rgba(color, opacity=0.7):
    """QColor / hex → 'R,G,B,A' string for QgsFillSymbol."""
    if isinstance(color, QColor) and color.isValid():
        c = QColor(color)
    else:
        c = QColor(str(color or '#50a050'))
        if not c.isValid():
            c = QColor(80, 160, 80)
    alpha = int(max(0.0, min(1.0, float(opacity))) * 255)
    c.setAlpha(alpha)
    return '%d,%d,%d,%d' % (c.red(), c.green(), c.blue(), c.alpha())


def _grid_crs_auth(crs):
    auth = ''
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        if crs is not None and crs.isValid():
            auth = str(crs.authid() or '')
    return auth


def _mark_public_grid_layer(layer, kind):
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        from qgis.core import QgsMapLayer
        flags = layer.flags()
        private = getattr(QgsMapLayer.LayerFlag, 'Private', None)
        if private is not None and (flags & private):
            layer.setFlags(flags & ~private)
    layer.setCustomProperty('arsysplotqgis_export', '1')
    layer.setCustomProperty('arsysplotqgis_export_kind', kind)


def _make_fill_layer(cells, crs, layer_name, opacity):
    """Polygon caselles: colour fill only (no outline, no labels)."""
    from qgis.core import (
        QgsFeature,
        QgsField,
        QgsFillSymbol,
        QgsGeometry,
        QgsProperty,
        QgsRectangle,
        QgsSingleSymbolRenderer,
        QgsSymbolLayer,
        QgsVectorLayer,
    )
    from qgis.PyQt.QtCore import QVariant

    auth = _grid_crs_auth(crs)
    uri = 'Polygon?crs=%s' % auth if auth else 'Polygon'
    layer = QgsVectorLayer(uri, layer_name, 'memory')
    if not layer.isValid():
        raise ValueError(t("density.grid_fill_failed"))
    if crs is not None:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if crs.isValid():
                layer.setCrs(crs)

    provider = layer.dataProvider()
    provider.addAttributes([
        QgsField('value', QVariant.Double),
        QgsField('class', QVariant.Int),
        QgsField('kde', QVariant.Double),
        QgsField('count', QVariant.Int),
        QgsField('fill', QVariant.String),
    ])
    layer.updateFields()

    feats = []
    for c in cells:
        try:
            x0 = float(c['x_min'])
            x1 = float(c['x_max'])
            y0 = float(c['y_min'])
            y1 = float(c['y_max'])
        except (KeyError, TypeError, ValueError):
            continue
        feat = QgsFeature(layer.fields())
        feat.setGeometry(QgsGeometry.fromRect(QgsRectangle(x0, y0, x1, y1)))
        feat.setAttributes([
            float(c.get('value') or 0.0),
            int(c.get('class') or 0),
            float(c.get('kde') or 0.0),
            int(c.get('count') or 0),
            _cell_fill_rgba(c.get('color'), opacity=opacity),
        ])
        feats.append(feat)
    if not feats:
        raise ValueError(t("density.grid_no_cells"))
    provider.addFeatures(feats)
    layer.updateExtents()

    sym = QgsFillSymbol.createSimple({
        'color': '128,128,128,110',
        'style': 'solid',
        'outline_style': 'no',
        'outline_width': '0',
    })
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        prop = QgsProperty.fromField('fill')
        key = getattr(QgsSymbolLayer.Property, 'FillColor', None)
        if key is None:
            key = QgsSymbolLayer.PropertyFillColor
        sym.symbolLayer(0).setDataDefinedProperty(key, prop)
    layer.setRenderer(QgsSingleSymbolRenderer(sym))
    _mark_public_grid_layer(layer, 'density_grid_fill')
    return layer


def _make_reticule_layer(cells, crs, layer_name):
    """Line ring per cell — the classic heatmap reticule."""
    from qgis.core import (
        QgsFeature,
        QgsField,
        QgsGeometry,
        QgsLineSymbol,
        QgsPointXY,
        QgsSingleSymbolRenderer,
        QgsVectorLayer,
    )
    from qgis.PyQt.QtCore import QVariant

    auth = _grid_crs_auth(crs)
    uri = 'LineString?crs=%s' % auth if auth else 'LineString'
    layer = QgsVectorLayer(uri, layer_name, 'memory')
    if not layer.isValid():
        raise ValueError(t("density.grid_reticule_failed"))
    if crs is not None:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if crs.isValid():
                layer.setCrs(crs)

    provider = layer.dataProvider()
    provider.addAttributes([
        QgsField('value', QVariant.Double),
        QgsField('class', QVariant.Int),
    ])
    layer.updateFields()

    feats = []
    for c in cells:
        try:
            x0 = float(c['x_min'])
            x1 = float(c['x_max'])
            y0 = float(c['y_min'])
            y1 = float(c['y_max'])
        except (KeyError, TypeError, ValueError):
            continue
        ring = [
            QgsPointXY(x0, y0),
            QgsPointXY(x1, y0),
            QgsPointXY(x1, y1),
            QgsPointXY(x0, y1),
            QgsPointXY(x0, y0),
        ]
        feat = QgsFeature(layer.fields())
        feat.setGeometry(QgsGeometry.fromPolylineXY(ring))
        feat.setAttributes([
            float(c.get('value') or 0.0),
            int(c.get('class') or 0),
        ])
        feats.append(feat)
    if not feats:
        raise ValueError(t("density.grid_no_reticule"))
    provider.addFeatures(feats)
    layer.updateExtents()

    sym = QgsLineSymbol.createSimple({
        'line_color': '0,0,0,200',
        'line_width': '0.20',
        'line_width_unit': 'MM',
        'line_style': 'solid',
    })
    layer.setRenderer(QgsSingleSymbolRenderer(sym))
    _mark_public_grid_layer(layer, 'density_grid_reticule')
    return layer


def _make_values_layer(cells, crs, layer_name):
    """Point per cell centre — Values labels only (invisible marker)."""
    from qgis.core import (
        QgsFeature,
        QgsField,
        QgsGeometry,
        QgsMarkerSymbol,
        QgsPalLayerSettings,
        QgsPointXY,
        QgsSingleSymbolRenderer,
        QgsTextFormat,
        QgsUnitTypes,
        QgsVectorLayer,
        QgsVectorLayerSimpleLabeling,
    )
    from qgis.PyQt.QtCore import QVariant
    from qgis.PyQt.QtGui import QFont

    auth = _grid_crs_auth(crs)
    uri = 'Point?crs=%s' % auth if auth else 'Point'
    layer = QgsVectorLayer(uri, layer_name, 'memory')
    if not layer.isValid():
        raise ValueError(t("density.grid_values_failed"))
    if crs is not None:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if crs.isValid():
                layer.setCrs(crs)

    provider = layer.dataProvider()
    provider.addAttributes([
        QgsField('value', QVariant.Double),
        QgsField('label', QVariant.String),
        QgsField('class', QVariant.Int),
        QgsField('kde', QVariant.Double),
        QgsField('count', QVariant.Int),
    ])
    layer.updateFields()

    feats = []
    for c in cells:
        try:
            xc = float(c.get('x_c', 0.5 * (float(c['x_min']) + float(c['x_max']))))
            yc = float(c.get('y_c', 0.5 * (float(c['y_min']) + float(c['y_max']))))
        except (KeyError, TypeError, ValueError):
            continue
        feat = QgsFeature(layer.fields())
        feat.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(xc, yc)))
        feat.setAttributes([
            float(c.get('value') or 0.0),
            str(c.get('label') or ''),
            int(c.get('class') or 0),
            float(c.get('kde') or 0.0),
            int(c.get('count') or 0),
        ])
        feats.append(feat)
    if not feats:
        raise ValueError(t("density.grid_no_values"))
    provider.addFeatures(feats)
    layer.updateExtents()

    # Invisible points — only the label text shows.
    sym = QgsMarkerSymbol.createSimple({
        'name': 'circle',
        'size': '0',
        'color': '0,0,0,0',
        'outline_style': 'no',
    })
    layer.setRenderer(QgsSingleSymbolRenderer(sym))

    settings = QgsPalLayerSettings()
    settings.fieldName = 'label'
    settings.isExpression = False
    settings.enabled = True
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        settings.drawLabels = True
    fmt = QgsTextFormat()
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        font = QFont()
        font.setPointSize(8)
        fmt.setFont(font)
        fmt.setSize(8)
        fmt.setSizeUnit(QgsUnitTypes.RenderUnit.RenderPoints)
    settings.setFormat(fmt)
    layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    layer.setLabelsEnabled(True)

    _mark_public_grid_layer(layer, 'density_grid_values')
    return layer


def publish_grid_to_project(
    cells,
    crs=None,
    name=None,
    project=None,
    show_values=False,
    opacity=0.7,
):
    """Publish Density grid to the QGIS legend as separate layers.

    Always adds fill (colours) and reticule (lines). When ``show_values``
    is True, also adds a values labels layer (cell centres).

    Returns ``(fill_layer, reticule_layer, values_layer_or_None)``.
    """
    from qgis.core import QgsProject

    if not cells:
        raise ValueError(t("density.grid_no_cells_qgis"))
    project = project or QgsProject.instance()
    base = (name or 'ARSYSplot').strip() or 'ARSYSplot'

    fill = _make_fill_layer(
        cells, crs, '%s density grid fill (QGIS)' % base, opacity,
    )
    lines = _make_reticule_layer(
        cells, crs, '%s density grid lines (QGIS)' % base,
    )
    values = None
    if show_values:
        values = _make_values_layer(
            cells, crs, '%s density grid values (QGIS)' % base,
        )

    project.addMapLayer(fill, True)
    project.addMapLayer(lines, True)
    if values is not None:
        project.addMapLayer(values, True)
    return fill, lines, values
