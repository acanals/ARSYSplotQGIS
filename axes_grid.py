"""Metric axes + grid overlay for the three projection canvases (Lite-style)."""
import math
from contextlib import suppress

from qgis.core import QgsPointXY, QgsRectangle
from qgis.PyQt.QtCore import QPoint, QPointF, QRectF, Qt
from qgis.PyQt.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPolygonF
from qgis.PyQt.QtWidgets import QWidget

from . import quadre_grid as QG
from . import structures as ST
from .export_dialog import is_light_color, mm_to_px, pt_to_px
from .layers import (
    DEFAULT_MARKER,
    _symbol_marker_shape,
    _symbol_paint_color,
    group_label,
    padded_data_extent,
    resolve_marker_shape,
)

INK = QColor(255, 245, 230)
# Screen grid: alpha ~ Lite --plot-ink-faint (0.38); width > 1 so lines read on HiDPI.
GRID = QColor(255, 245, 230, 95)
AXIS = QColor(255, 245, 230, 120)
LABEL = QColor(255, 245, 230, 190)
TITLE = QColor(255, 245, 230, 140)
GRID_LIGHT = QColor(40, 40, 40, 95)
AXIS_LIGHT = QColor(30, 30, 30, 200)
LABEL_LIGHT = QColor(20, 20, 20, 230)
TITLE_LIGHT = QColor(40, 40, 40, 200)
GRID_PEN_W = 1
# Paper colours / mm — keep in sync with Lite CSS --paper-*.
PAPER_BG = QColor('#ffffff')
PAPER_INK = QColor('#1c1916')
PAPER_MUTED = QColor('#6b645c')
PAPER_FAINT = QColor('#9a9288')
PAPER_GRID = QColor('#c8c0b4')
GRID_PAPER = PAPER_GRID
AXIS_PAPER = PAPER_INK
LABEL_PAPER = PAPER_INK
TITLE_PAPER = PAPER_MUTED
PAPER_FRAME_MM = 0.25
PAPER_GRID_MM = 0.30
PAPER_TICK_MM = 0.25
PAPER_SCALE_BAR_MM = 0.22
PAPER_SCALE_BAR_H_MM = 2.0
PAPER_SCALE_BAR_Y_MM = 12.5
PAPER_TICK_LEN_MM = 1.6
PAPER_POINT_DIAM_MM = 2.2

# Axis names sit outside the tick numbers. Legend is export-only (extra strip).
PAD_L, PAD_R, PAD_T, PAD_B = 68, 16, 10, 52
LEGEND_GAP = 32
LEGEND_W = 64
SCREEN_BG = QColor('#161411')


def draw_legend_marker(painter, cx, cy, r, shape, color):
    """Paint a Point-model glyph (colour + shape) for export/screen legends."""
    fill = QColor(color) if color is not None else QColor('#888888')
    if not fill.isValid():
        fill = QColor('#888888')
    rim = QColor(20, 20, 20, 160)
    pen_w = max(0.7, float(r) * 0.18)
    cx, cy, r = float(cx), float(cy), max(1.2, float(r))

    # Remounting polyline swatch (not a Point model).
    if str(shape or '').strip().lower() == 'line':
        stroke = QPen(
            fill, max(1.3, r * 0.5), Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(stroke)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(cx - r * 1.5, cy), QPointF(cx + r * 1.5, cy))
        return

    shape = resolve_marker_shape(shape)

    if shape in ('cross', 'cross2'):
        stroke = QPen(fill, max(1.0, r * 0.38), Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap, Qt.PenJoinStyle.MiterJoin)
        painter.setPen(stroke)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if shape == 'cross':
            painter.drawLine(QPointF(cx - r, cy), QPointF(cx + r, cy))
            painter.drawLine(QPointF(cx, cy - r), QPointF(cx, cy + r))
        else:
            painter.drawLine(QPointF(cx - r, cy - r), QPointF(cx + r, cy + r))
            painter.drawLine(QPointF(cx - r, cy + r), QPointF(cx + r, cy - r))
        return

    painter.setPen(QPen(rim, pen_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap, Qt.PenJoinStyle.MiterJoin))
    painter.setBrush(fill)

    if shape == 'square':
        painter.drawRect(QRectF(cx - r, cy - r, 2.0 * r, 2.0 * r))
        return
    if shape == 'diamond':
        painter.drawPolygon(QPolygonF([
            QPointF(cx, cy - r), QPointF(cx + r, cy),
            QPointF(cx, cy + r), QPointF(cx - r, cy),
        ]))
        return
    if shape in ('triangle', 'equilateral_triangle', 'triangle-inverted'):
        h = r * 1.15
        if shape == 'triangle-inverted':
            painter.drawPolygon(QPolygonF([
                QPointF(cx, cy + h),
                QPointF(cx - h * 0.95, cy - h * 0.65),
                QPointF(cx + h * 0.95, cy - h * 0.65),
            ]))
        else:
            painter.drawPolygon(QPolygonF([
                QPointF(cx, cy - h),
                QPointF(cx + h * 0.95, cy + h * 0.65),
                QPointF(cx - h * 0.95, cy + h * 0.65),
            ]))
        return
    if shape in ('pentagon', 'hexagon', 'octagon'):
        n = 5 if shape == 'pentagon' else (6 if shape == 'hexagon' else 8)
        pts = []
        for i in range(n):
            a = -math.pi / 2.0 + i * (2.0 * math.pi / n)
            pts.append(QPointF(cx + r * math.cos(a), cy + r * math.sin(a)))
        painter.drawPolygon(QPolygonF(pts))
        return
    if shape == 'star':
        pts = []
        for i in range(10):
            a = -math.pi / 2.0 + i * (math.pi / 5.0)
            rad = r if (i % 2 == 0) else r * 0.42
            pts.append(QPointF(cx + rad * math.cos(a), cy + rad * math.sin(a)))
        painter.drawPolygon(QPolygonF(pts))
        return
    # circle (default)
    painter.drawEllipse(QPointF(cx, cy), r, r)


def _unpack_legend_item(item):
    """Support (name, color) and (name, color, shape)."""
    if item is None:
        return '', QColor('#888888'), DEFAULT_MARKER
    if len(item) >= 3:
        shape = item[2]
        if str(shape or '').strip().lower() == 'line':
            return item[0], item[1], 'line'
        return item[0], item[1], resolve_marker_shape(shape)
    if len(item) == 2:
        return item[0], item[1], DEFAULT_MARKER
    return str(item), QColor('#888888'), DEFAULT_MARKER

Z_STEPS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10)
# Section Z frame: real metres beyond data min/max (map units × Stretch Z).
Z_AXIS_PAD_M = 0.30  # 30 cm


def _is_planar(axis):
    """True for site Plan X/Y and Local Profile U/V (metric whole-metre frames).

    Point coordinates on U/V stay at true cut metres; only Fit / ticks / grid
    expand to complete metres so the axis language matches Planta.
    """
    return axis in ('x', 'y', 'u', 'v')


def _floor_m(value):
    return float(math.floor(float(value) + 1e-9))


def _ceil_m(value):
    return float(math.ceil(float(value) - 1e-9))


def _z_pad_map(z_stretch):
    """Real-metre Z margin expressed in map CRS (honours Stretch Z)."""
    try:
        s = float(z_stretch)
    except (TypeError, ValueError):
        s = 1.0
    if s <= 1e-12:
        s = 1.0
    return float(Z_AXIS_PAD_M) * s


def snap_world_rect(
    xmin, xmax, ymin, ymax, h_axis, v_axis, z_stretch=1.0, pad_z=True,
):
    """Frame Plan / LONG / TRANS world bounds for axes and fit.

    Planar axes (X/Y and Local Profile U/V) expand to whole metres. Section Z
    opens by ±``Z_AXIS_PAD_M`` real metres beyond the data hug (map delta
    scaled by ``z_stretch`` so labels stay true metres). Pass ``pad_z=False``
    when the rect was already snapped (avoids stacking the Z margin).

    Local U/V: points remain at true cut metres (e.g. TRANS ±Wide/2); the
    frame nests that band inside complete metres (−1…+1 for a 20 cm Wide).
    """
    xmin, xmax, ymin, ymax = float(xmin), float(xmax), float(ymin), float(ymax)
    z_pad = _z_pad_map(z_stretch) if pad_z else 0.0
    if _is_planar(h_axis):
        xmin = _floor_m(xmin)
        xmax = _ceil_m(xmax)
        if xmax <= xmin:
            xmax = xmin + 1.0
    elif h_axis == 'z' and pad_z:
        xmin -= z_pad
        xmax += z_pad
        if xmax <= xmin:
            xmax = xmin + 2.0 * z_pad
    if _is_planar(v_axis):
        ymin = _floor_m(ymin)
        ymax = _ceil_m(ymax)
        if ymax <= ymin:
            ymax = ymin + 1.0
    elif v_axis == 'z' and pad_z:
        ymin -= z_pad
        ymax += z_pad
        if ymax <= ymin:
            ymax = ymin + 2.0 * z_pad
    return xmin, xmax, ymin, ymax


def _near_metre(value):
    nearest = round(float(value))
    return abs(float(value) - nearest) < 0.05


def snap_inward_rect(xmin, xmax, ymin, ymax, h_axis, v_axis):
    """Keep only complete metre squares inside a visible window."""
    xmin, xmax, ymin, ymax = float(xmin), float(xmax), float(ymin), float(ymax)
    if _is_planar(h_axis):
        x0 = float(round(xmin)) if _near_metre(xmin) else float(math.ceil(xmin - 1e-9))
        x1 = float(round(xmax)) if _near_metre(xmax) else float(math.floor(xmax + 1e-9))
        if x1 < x0:
            x0, x1 = _floor_m(xmin), _ceil_m(xmax)
            if x1 <= x0:
                x1 = x0 + 1.0
        xmin, xmax = x0, x1
    if _is_planar(v_axis):
        y0 = float(round(ymin)) if _near_metre(ymin) else float(math.ceil(ymin - 1e-9))
        y1 = float(round(ymax)) if _near_metre(ymax) else float(math.floor(ymax + 1e-9))
        if y1 < y0:
            y0, y1 = _floor_m(ymin), _ceil_m(ymax)
            if y1 <= y0:
                y1 = y0 + 1.0
        ymin, ymax = y0, y1
    return xmin, xmax, ymin, ymax


def snapped_data_extent(rect, h_axis, v_axis, z_stretch=1.0, pad_z=True):
    if rect is None or rect.isEmpty():
        return rect
    x0, x1, y0, y1 = snap_world_rect(
        rect.xMinimum(), rect.xMaximum(),
        rect.yMinimum(), rect.yMaximum(),
        h_axis, v_axis,
        z_stretch=z_stretch,
        pad_z=pad_z,
    )
    return QgsRectangle(x0, y0, x1, y1)


def _z_tick_limit(minv, maxv, step):
    """Emit enough ticks for the whole Z span (old hard 80 cut fine steps mid-axis)."""
    try:
        need = math.ceil(
            (float(maxv) - float(minv)) / max(abs(float(step)), 1e-12)
        ) + 8
    except (TypeError, ValueError, OverflowError, ZeroDivisionError):
        need = 200
    return max(200, min(need, 8000))


def _ticks(minv, maxv, axis, px_span, z_step=None):
    minv, maxv = float(minv), float(maxv)
    if _is_planar(axis):
        # Inclusive metre lines: floor(min) … ceil(max). Every cell is 1 m,
        # even when points only occupy a corner of the first/last square.
        step = 1.0
        start = int(_floor_m(minv))
        end = int(_ceil_m(maxv))
        if end <= start:
            end = start + 1
        out = []
        v = start
        n = 0
        while v <= end and n < 400:
            out.append(v)
            v += 1
            n += 1
        if not out:
            out = [start, start + 1]
        return step, out
    span = max(maxv - minv, 1e-9)
    px_span = max(float(px_span), 1.0)
    step = None
    if axis == 'z' and z_step is not None:
        with suppress(TypeError, ValueError):
            cand = float(z_step)
            if cand > 0:
                step = cand
    if step is None:
        rough = span / 8.0
        step = Z_STEPS[-1]
        for s in Z_STEPS:
            if s >= rough:
                step = s
                break
    start = math.ceil(minv / step - 1e-9) * step
    out = []
    v = start
    n = 0
    guard = _z_tick_limit(minv, maxv, step)
    while v <= maxv + step * 1e-6 and n < guard:
        t = round(v / step) * step
        # Skip duplicates from float drift (same step slot twice).
        if not out or abs(out[-1] - t) > step * 1e-9:
            out.append(t)
        v += step
        n += 1
    if not out:
        out = [minv, maxv]
    # Do not prepend raw minv: it often formats to the same label as out[0]
    # (e.g. -2.03 and -2.0 → both "-2.0") and doubles the first Z tick.
    return step, out


def _line(painter, x1, y1, x2, y2):
    p1 = QPoint(round(float(x1)), round(float(y1)))
    p2 = QPoint(round(float(x2)), round(float(y2)))
    painter.drawLine(p1, p2)


def _fmt(value, step, axis):
    if axis in ('x', 'y', 'u', 'v') and step >= 1:
        return str(round(value))
    abs_s = abs(step)
    digits = 0
    if 0 < abs_s < 1:
        digits = min(4, math.ceil(-math.log10(abs_s)))
    elif abs_s >= 1 and abs(value - round(value)) > 1e-6:
        digits = 1
    return f'{value:.{digits}f}'


# Preferred scale-bar ground length (Lite parity); may adapt at extreme 1∶N.
SCALE_BAR_M = 0.5  # 50 cm
_SCALE_BAR_CANDIDATES_M = (
    0.5, 1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000,
)


def pick_scale_bar_metres(scale_n):
    """Prefer 50 cm; adapt so the bar stays ~14–52 mm on paper (Lite parity)."""
    try:
        n = max(1.0, float(scale_n))
    except (TypeError, ValueError):
        n = 1.0
    fixed_mm = (SCALE_BAR_M * 1000.0) / n
    if 8.0 <= fixed_mm <= 60.0:
        return float(SCALE_BAR_M)
    target_mm = 32.0
    best = float(SCALE_BAR_M)
    best_diff = float('inf')
    for metres in _SCALE_BAR_CANDIDATES_M:
        mm = (float(metres) * 1000.0) / n
        if mm < 14.0 or mm > 52.0:
            continue
        diff = abs(mm - target_mm)
        if diff < best_diff:
            best_diff = diff
            best = float(metres)
    if best_diff == float('inf'):
        rough = (target_mm * n) / 1000.0
        best = max(0.5, float(f'{rough:.1g}'))
    return best


def _scale_bar_label(metres):
    m = float(metres)
    if abs(m - SCALE_BAR_M) < 1e-9:
        return '50 cm'
    if m >= 1.0:
        if abs(m - round(m)) < 1e-9:
            return f'{round(m):d} m'
        return f'{m:g} m'
    return f'{m * 100.0:g} cm'


def _vertical_axis_ticks(ymin, ymax, v_axis, height_px, z_stretch=1.0, z_step=None):
    """Ticks for the vertical axis.

    When ``v_axis`` is Z and ``z_stretch`` ≠ 1, map coords are stretched but
    labels stay in real metres. Returns ``(step, [(map_y, label_value), …])``.
    ``z_step`` (metres) overrides Auto when set; ``None`` keeps the Z_STEPS ladder.
    """
    try:
        stretch = float(z_stretch)
    except (TypeError, ValueError):
        stretch = 1.0
    if stretch < 1e-12:
        stretch = 1.0
    if v_axis == 'z' and abs(stretch - 1.0) > 1e-9:
        y0 = float(ymin) / stretch
        y1 = float(ymax) / stretch
        step, ticks = _ticks(y0, y1, v_axis, height_px, z_step=z_step)
        pairs = [(t * stretch, t) for t in ticks]
    else:
        step, ticks = _ticks(
            ymin, ymax, v_axis, height_px,
            z_step=z_step if v_axis == 'z' else None,
        )
        pairs = [(t, t) for t in ticks]
    # Drop consecutive ticks that paint as the same label (first-Z double).
    cleaned = []
    prev_lab = None
    for map_y, lab in pairs:
        text = _fmt(lab, step, v_axis)
        if text == prev_lab:
            continue
        cleaned.append((map_y, lab))
        prev_lab = text
    return step, cleaned


def _z_axis_title(v_label, z_stretch=1.0):
    try:
        stretch = float(z_stretch)
    except (TypeError, ValueError):
        stretch = 1.0
    if v_label == 'Z' and stretch > 1.0 + 1e-9:
        text = f'{stretch:.3g}'
        if text.endswith('.00'):
            text = text[:-3]
        elif text.endswith('0') and '.' in text:
            text = text.rstrip('0').rstrip('.')
        return f'{v_label} ×{text} (m)'
    return f'{v_label} (m)'


def paint_paper_axes(
    painter, left, top, right, bottom,
    xmin, xmax, ymin, ymax,
    h_axis, v_axis, h_label, v_label, dpi,
    z_stretch=1.0,
    show_grid=True,
    fmt_h=None,
    fmt_v=None,
    scale_n=None,
    z_step=None,
    stage='all',
):
    """Axes, metre grid and scale bar in output pixels (paper).

    ``stage``:
      - ``'all'`` — grid + chrome (legacy single pass)
      - ``'grid'`` — metre network only (caller chooses over/under map)
      - ``'chrome'`` — frame, ticks, labels, scale bar (draw **over** map)

    Returns ``(bar_metres, bar_px)`` for placing the 1∶N label next to the bar
    when chrome is painted; ``None`` for ``stage='grid'``.
    """
    stage_key = str(stage or 'all').strip().lower()
    if stage_key not in ('all', 'grid', 'chrome'):
        stage_key = 'all'
    dx = max(xmax - xmin, 1e-9)
    dy = max(ymax - ymin, 1e-9)
    pw = max(right - left, 1.0)
    ph = max(bottom - top, 1.0)

    def sx(x):
        return left + (float(x) - xmin) / dx * pw

    def sy(y):
        return bottom - (float(y) - ymin) / dy * ph

    use_h = callable(fmt_h)
    use_v = callable(fmt_v)
    if use_h:
        h_step, h_ticks = 1.0, QG.grid_lines(xmin, xmax)
        h_labels = QG.cell_mids(xmin, xmax)
    else:
        h_step, h_ticks = _ticks(xmin, xmax, h_axis, pw)
        h_labels = h_ticks
    if use_v:
        v_step = 1.0
        v_pairs = [(t, t) for t in QG.grid_lines(ymin, ymax)]
        v_labels = [(t, t) for t in QG.cell_mids(ymin, ymax)]
    else:
        v_step, v_pairs = _vertical_axis_ticks(
            ymin, ymax, v_axis, ph, z_stretch=z_stretch, z_step=z_step,
        )
        v_labels = v_pairs
    v_ticks = [m for m, _lab in v_pairs]
    # Metre / excavation-square network — Lite CSS --paper-*-mm.
    grid_w = max(1.2, mm_to_px(PAPER_GRID_MM, dpi))
    axis_w = max(1.0, mm_to_px(PAPER_FRAME_MM, dpi))
    tick_w = max(1.0, mm_to_px(PAPER_TICK_MM, dpi))
    tick_len = mm_to_px(PAPER_TICK_LEN_MM, dpi)

    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    # Grid under finds / refits / density (export paints stage='grid' first).
    if show_grid and stage_key in ('all', 'grid'):
        painter.save()
        painter.setClipRect(QRectF(left, top, right - left, bottom - top))
        painter.setPen(QPen(GRID_PAPER, grid_w))
        for tick in h_ticks:
            x = sx(tick)
            if x < left - 0.5 or x > right + 0.5:
                continue
            _line(painter, x, top, x, bottom)
        for tick in v_ticks:
            y = sy(tick)
            if y < top - 0.5 or y > bottom + 0.5:
                continue
            _line(painter, left, y, right, y)
        painter.restore()
    if stage_key == 'grid':
        return None

    # Complete data-frame outline (Lite export rect), not only the L-axes.
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(AXIS_PAPER, axis_w))
    painter.drawRect(QRectF(left, top, right - left, bottom - top))
    painter.setPen(QPen(AXIS_PAPER, tick_w))
    for tick in h_ticks:
        x = sx(tick)
        if x < left - 1 or x > right + 1:
            continue
        _line(painter, x, bottom, x, bottom + tick_len)
    for tick in v_ticks:
        y = sy(tick)
        if y < top - 1 or y > bottom + 1:
            continue
        _line(painter, left - tick_len, y, left, y)

    font = QFont()
    font.setPixelSize(pt_to_px(8, dpi))
    painter.setFont(font)
    painter.setPen(LABEL_PAPER)
    lab_h = mm_to_px(4.2, dpi)
    for tick in h_labels:
        x = sx(tick)
        if x < left - 2 or x > right + 2:
            continue
        text = fmt_h(tick) if use_h else _fmt(tick, h_step, h_axis)
        painter.drawText(
            QRectF(x - mm_to_px(10, dpi), bottom + tick_len + mm_to_px(0.4, dpi),
                   mm_to_px(20, dpi), lab_h),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
            text,
        )
    thin_z = (not use_v) and v_axis == 'z'
    last_label_y = None
    n_vlab = len(v_labels)
    min_lab_gap = max(8.0, mm_to_px(2.8, dpi))
    for idx, (map_y, lab_v) in enumerate(v_labels):
        y = sy(map_y)
        if y < top - 2 or y > bottom + 2:
            continue
        is_edge = idx == 0 or idx == n_vlab - 1
        if (
            thin_z and not is_edge and last_label_y is not None
            and abs(y - last_label_y) < min_lab_gap
        ):
            continue
        text = fmt_v(lab_v) if use_v else _fmt(lab_v, v_step, v_axis)
        painter.drawText(
            QRectF(left - mm_to_px(17, dpi), y - lab_h / 2.0,
                   mm_to_px(15.2, dpi), lab_h),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            text,
        )
        last_label_y = y

    font.setPixelSize(pt_to_px(9, dpi))
    painter.setFont(font)
    painter.setPen(TITLE_PAPER)
    h_title = h_label if use_h else f'{h_label} (m)'
    painter.drawText(
        QRectF(left, bottom + mm_to_px(6.2, dpi), pw, mm_to_px(5, dpi)),
        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
        h_title,
    )
    painter.save()
    painter.translate(left - mm_to_px(14.5, dpi), (top + bottom) / 2.0)
    painter.rotate(-90)
    v_title = v_label if use_v else _z_axis_title(v_label, z_stretch)
    painter.drawText(
        QRectF(-mm_to_px(28, dpi), -mm_to_px(4, dpi), mm_to_px(56, dpi), mm_to_px(5, dpi)),
        Qt.AlignmentFlag.AlignCenter,
        v_title,
    )
    painter.restore()

    # Prefer 50 cm; adapt ground length at extreme 1∶N (Lite pickScaleBarMetres).
    bar_m = pick_scale_bar_metres(scale_n if scale_n is not None else 50)
    bar_px = float(bar_m) / dx * pw
    # 5 × 10 cm segments when bar is 50 cm; otherwise 4 equal parts.
    n_seg = 5 if abs(float(bar_m) - SCALE_BAR_M) < 1e-9 else 4
    seg_px = bar_px / float(n_seg)
    bx = left
    by = bottom + mm_to_px(PAPER_SCALE_BAR_Y_MM, dpi)
    bh = mm_to_px(PAPER_SCALE_BAR_H_MM, dpi)
    rim = QPen(AXIS_PAPER, max(1.0, mm_to_px(PAPER_SCALE_BAR_MM, dpi)))
    for i in range(n_seg):
        sx0 = bx + i * seg_px
        fill = AXIS_PAPER if (i % 2 == 0) else PAPER_BG
        painter.setPen(rim)
        painter.setBrush(fill)
        painter.drawRect(QRectF(sx0, by, seg_px, bh))
    painter.setPen(rim)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRect(QRectF(bx, by, bar_px, bh))
    font.setPixelSize(pt_to_px(7, dpi))
    painter.setFont(font)
    painter.setPen(TITLE_PAPER)
    painter.drawText(
        QRectF(bx, by + bh + mm_to_px(0.4, dpi), max(bar_px, mm_to_px(18, dpi)), lab_h),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
        _scale_bar_label(bar_m),
    )
    return bar_m, bar_px


def _legend_col_width_px(items, field, dpi, type_scale=1.0):
    """Natural column width from the longest label (+ glyph)."""
    ts = max(0.85, float(type_scale or 1.0))
    font = QFont()
    font.setPixelSize(pt_to_px(7.0 * ts, dpi))
    metrics = QFontMetrics(font)
    glyph = mm_to_px(1.1 * ts, dpi) * 2.0 + mm_to_px(1.6 * ts, dpi)
    pad = mm_to_px(2.5 * ts, dpi)
    min_col = mm_to_px(18.0 * ts, dpi)
    max_label = 0
    for item in items or ():
        name, _c, _s = _unpack_legend_item(item)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            max_label = max(max_label, metrics.horizontalAdvance(str(name)))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            max_label = max(max_label, metrics.width(str(name)))
    heading = field or 'Legend'
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        font.setBold(True)
        hm = QFontMetrics(font)
        max_label = max(max_label, hm.horizontalAdvance(heading))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            max_label = max(max_label, hm.width(heading))
        font.setBold(False)
    return min(mm_to_px(42.0 * ts, dpi), max(min_col, glyph + max_label + pad))


def prefer_legend_place(
    drawn_w_mm, drawn_h_mm, avail_w_mm, avail_h_mm,
    paper_w_mm, paper_h_mm, n_items, rows_fit_side,
):
    """Pick ``side`` (vertical) or ``below`` (horizontal columns).

    Uses leftover letterbox space after placing the drawing on the sheet, plus
    paper orientation. Falls back to orientation when the frame fills the area.
    """
    n = max(0, int(n_items or 0))
    rows_ok = max(1, int(rows_fit_side or 1))
    if n == 0:
        return 'side'
    if n > rows_ok:
        return 'below'
    free_w = max(0.0, float(avail_w_mm) - float(drawn_w_mm))
    free_h = max(0.0, float(avail_h_mm) - float(drawn_h_mm))
    paper_land = float(paper_w_mm) >= float(paper_h_mm)
    # Not enough side room (typical with custom 1∶N) → under the frame.
    if free_w < 22.0:
        return 'below'
    # Clear leftover preference: more side room → vertical legend.
    if free_w >= free_h + 6.0 and free_w >= 22.0:
        return 'side'
    if free_h >= free_w + 6.0:
        return 'below'
    # Frame fills the plot area — use paper / drawing aspect.
    drawn_land = float(drawn_w_mm) >= float(drawn_h_mm) * 0.95
    if paper_land and drawn_land:
        return 'below'  # wide drawing on landscape: room is under the frame
    if (not paper_land) and (not drawn_land):
        return 'side'  # tall drawing on portrait: room is beside
    if paper_land:
        return 'side'
    return 'below'


def _normalize_legend_blocks(blocks=None, items=None, field=None):
    """Return ``[(heading, items), …]`` from blocks or a single field+items.

    ``heading is None`` means no section title (item row only) — used when
    Refits / Structures → Black collapses to a single swatch.
    """
    out = []
    if blocks is not None:
        for heading, its in blocks or ():
            its = list(its or [])
            if heading is None:
                if its:
                    out.append((None, its))
                continue
            heading = str(heading or '').strip() or 'Legend'
            if its or heading:
                out.append((heading, its))
        return out
    items = list(items or [])
    heading = str(field or '').strip() or 'Legend'
    if items or heading:
        out.append((heading, items))
    return out


def paper_legend_plan(
    items, field, plot_h_px, plot_w_px, dpi,
    prefer_place=None,
    drawn_w_mm=None, drawn_h_mm=None,
    avail_w_mm=None, avail_h_mm=None,
    paper_w_mm=None, paper_h_mm=None,
    type_scale=1.0,
    blocks=None,
):
    """Choose side (1 column) vs below (multi-column) for a complete legend.

    ``blocks`` is optional ``[(heading, items), …]`` (Group + Refits +
    Structures). When omitted, ``items`` + ``field`` form a single block
    (legacy callers).

    Placement prefers leftover letterbox space / paper orientation when the
    sizes are provided; otherwise falls back to “fits in height → side”.
    ``type_scale`` grows row/glyph sizes with paper format (√ vs A4).
    """
    cleaned = _normalize_legend_blocks(blocks=blocks, items=items, field=field)
    ts = max(0.85, float(type_scale or 1.0))
    row_h = mm_to_px(3.6 * ts, dpi)
    head_h = row_h + mm_to_px(0.8 * ts, dpi)
    section_gap = mm_to_px(1.6 * ts, dpi)
    all_items = []
    for _h, its in cleaned:
        all_items.extend(its)
    titled = [h for h, _ in cleaned if h is not None]
    widest_h = max(titled, key=len, default=field or 'Legend')
    # Include untitled item labels (e.g. Black → "Refit") in width.
    for _h, its in cleaned:
        if _h is not None:
            continue
        for it in its or ():
            name, _c, _s = _unpack_legend_item(it)
            if name and len(str(name)) > len(str(widest_h)):
                widest_h = str(name)
    col_w = _legend_col_width_px(all_items, widest_h, dpi, type_scale=ts)
    n = len(all_items)
    n_heads = len(titled)
    plot_h_px = max(1.0, float(plot_h_px))
    plot_w_px = max(1.0, float(plot_w_px))
    # Heads + gaps take vertical room on the side; approximate as extra rows.
    head_rows = max(0, n_heads) + max(0, n_heads - 1) * 0.4
    body_h = max(row_h, plot_h_px - head_h)
    rows_side = max(1, int(body_h / row_h))
    n_eff = n + math.ceil(head_rows)

    if n == 0 and n_heads == 0:
        return {
            'place': 'side', 'n_cols': 1, 'rows_per_col': 1,
            'col_w': col_w, 'total_w': col_w, 'total_h': 0.0,
            'row_h': row_h, 'head_h': head_h, 'section_gap': section_gap,
            'n': 0, 'blocks': [],
        }

    place = prefer_place
    if place not in ('side', 'below'):
        if (
            drawn_w_mm is not None and drawn_h_mm is not None
            and avail_w_mm is not None and avail_h_mm is not None
            and paper_w_mm is not None and paper_h_mm is not None
        ):
            place = prefer_legend_place(
                drawn_w_mm, drawn_h_mm, avail_w_mm, avail_h_mm,
                paper_w_mm, paper_h_mm, n_eff, rows_side,
            )
        else:
            place = 'side' if n_eff <= rows_side else 'below'
    if place == 'side' and n_eff > rows_side:
        place = 'below'

    if place == 'side':
        total_h = (
            n_heads * head_h + n * row_h
            + section_gap * max(0, len(cleaned) - 1)
        )
        return {
            'place': 'side', 'n_cols': 1, 'rows_per_col': rows_side,
            'col_w': col_w, 'total_w': col_w,
            'total_h': total_h,
            'row_h': row_h, 'head_h': head_h, 'section_gap': section_gap,
            'n': n, 'blocks': cleaned,
        }

    # Below: pack each section's items in columns; stack sections vertically.
    natural_w = float(col_w)
    max_cols = max(1, int(plot_w_px / max(natural_w, 1.0)))
    if n <= max_cols and n_heads <= 1:
        n_cols = max(1, n)
        rows = 1 if n else 0
        col_w = natural_w
    else:
        n_cols = max_cols
        # Rows = sum over sections of ceil(n_i / n_cols)
        rows = 0
        for _h, its in cleaned:
            ni = len(its)
            rows += max(1, math.ceil(ni / float(n_cols))) if ni else 0
        max_rows = max(2, math.ceil(max(n, 1) / 3.0))
        while rows > max_rows and n_cols < max(n, 1):
            n_cols += 1
            rows = 0
            for _h, its in cleaned:
                ni = len(its)
                rows += (
                    max(1, math.ceil(ni / float(n_cols))) if ni else 0
                )
        col_w = min(natural_w, plot_w_px / float(max(n_cols, 1)))
    total_w = min(plot_w_px, n_cols * col_w)
    total_h = (
        n_heads * head_h + rows * row_h
        + section_gap * max(0, len(cleaned) - 1)
    )
    return {
        'place': 'below', 'n_cols': n_cols, 'rows_per_col': rows,
        'col_w': col_w, 'total_w': total_w,
        'total_h': total_h,
        'row_h': row_h, 'head_h': head_h, 'section_gap': section_gap,
        'n': n, 'blocks': cleaned,
    }


def paint_paper_profile_corridor(
    painter,
    left,
    top,
    right,
    bottom,
    xmin,
    xmax,
    ymin,
    ymax,
    polygon_xy=None,
    a=None,
    b=None,
    dpi=96,
):
    """Plan profile band + A→B line + endpoint marks on paper (map metres).

    Coordinates must already be in the same map space as ``xmin…ymax``
    (axis flip applied). Drawn over the map layers, under axis chrome.
    """
    dx = max(float(xmax) - float(xmin), 1e-9)
    dy = max(float(ymax) - float(ymin), 1e-9)
    pw = max(float(right) - float(left), 1.0)
    ph = max(float(bottom) - float(top), 1.0)

    def sx(x):
        return float(left) + (float(x) - float(xmin)) / dx * pw

    def sy(y):
        return float(bottom) - (float(y) - float(ymin)) / dy * ph

    has_poly = bool(polygon_xy) and len(polygon_xy) >= 3
    has_a = a is not None and len(a) >= 2
    has_b = b is not None and len(b) >= 2
    if not has_poly and not has_a and not has_b:
        return

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setClipRect(QRectF(left, top, right - left, bottom - top))

    if has_poly:
        pts = []
        for pt in polygon_xy:
            with suppress(TypeError, ValueError, IndexError):
                pts.append(QPointF(sx(pt[0]), sy(pt[1])))
        if len(pts) >= 3:
            # Paper: readable green band (less neon than screen).
            painter.setPen(QPen(QColor(0, 120, 40, 230), max(1.4, mm_to_px(0.25, dpi))))
            painter.setBrush(QColor(40, 170, 70, 90))
            painter.drawPolygon(QPolygonF(pts))

    if has_a and has_b:
        with suppress(TypeError, ValueError, IndexError):
            painter.setPen(QPen(QColor(0, 110, 35, 240), max(1.6, mm_to_px(0.30, dpi))))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(
                QPointF(sx(a[0]), sy(a[1])),
                QPointF(sx(b[0]), sy(b[1])),
            )

    def _endpoint(xy, label, fill):
        if xy is None or len(xy) < 2:
            return
        with suppress(TypeError, ValueError, IndexError):
            cx, cy = sx(xy[0]), sy(xy[1])
            r = max(3.5, mm_to_px(1.1, dpi))
            painter.setBrush(fill)
            painter.setPen(QPen(QColor(255, 255, 255, 240), max(1.0, mm_to_px(0.2, dpi))))
            painter.drawEllipse(QPointF(cx, cy), r, r)
            font = QFont()
            font.setPixelSize(max(9, pt_to_px(8, dpi)))
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QPen(QColor(fill.red(), fill.green(), fill.blue(), 255)))
            painter.drawText(
                QRectF(cx + r + 2, cy - r - 2, mm_to_px(6, dpi), mm_to_px(4.5, dpi)),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                str(label),
            )

    if has_a:
        _endpoint(a, "A", QColor(200, 25, 25, 245))
    if has_b:
        _endpoint(b, "B", QColor(20, 70, 200, 245))
    painter.restore()


def paint_paper_profile_section_marks(
    painter,
    left,
    top,
    right,
    bottom,
    xmin,
    xmax,
    ymin,
    ymax,
    marks=None,
    dpi=96,
):
    """A/B discs + letters above LONG/TRANS; green chord on the top edge."""
    _ = ymin, ymax, bottom
    if not marks:
        return
    dx = max(float(xmax) - float(xmin), 1e-9)
    pw = max(float(right) - float(left), 1.0)

    def sx(x):
        return float(left) + (float(x) - float(xmin)) / dx * pw

    colors = {
        "A": QColor(200, 25, 25, 245),
        "B": QColor(20, 70, 200, 245),
    }
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    # No plot clip — marks sit above the frame (outside the profile).
    font = QFont()
    font.setPixelSize(max(9, pt_to_px(8, dpi)))
    font.setBold(True)
    painter.setFont(font)
    placed = []
    r = max(3.0, mm_to_px(0.95, dpi))
    for item in marks:
        with suppress(TypeError, ValueError, IndexError):
            h = float(item[0])
            lab = str(item[1] or "").strip().upper()
            if lab not in ("A", "B"):
                continue
            cx = sx(h)
            # Keep true h; allow a little past the frame when A/B is outside data.
            if cx < left - mm_to_px(12, dpi) or cx > right + mm_to_px(6, dpi):
                continue
            fill = colors[lab]
            cy = float(top) - r - mm_to_px(0.4, dpi)
            painter.setBrush(fill)
            painter.setPen(
                QPen(QColor(255, 255, 255, 240), max(1.0, mm_to_px(0.2, dpi)))
            )
            painter.drawEllipse(QPointF(cx, cy), r, r)
            painter.setPen(
                QPen(QColor(fill.red(), fill.green(), fill.blue(), 255))
            )
            painter.drawText(
                QRectF(
                    cx + r + mm_to_px(0.5, dpi),
                    cy - mm_to_px(2.2, dpi),
                    mm_to_px(5, dpi),
                    mm_to_px(4.5, dpi),
                ),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                lab,
            )
            placed.append(cx)
    if len(placed) >= 2:
        xs = sorted(placed)
        painter.setPen(QPen(QColor(0, 110, 35, 220), max(1.4, mm_to_px(0.28, dpi))))
        y_chord = float(top) + 1.0
        painter.drawLine(QPointF(xs[0], y_chord), QPointF(xs[-1], y_chord))
    painter.restore()


def paper_legend_side_width_mm(plan, dpi=96.0):
    """Right-margin mm when the legend sits beside the plot."""
    if not plan or plan.get('place') != 'side':
        return 0.0
    px_per_mm = mm_to_px(1.0, dpi)
    if px_per_mm <= 0:
        return 0.0
    return max(18.0, float(plan['total_w']) / px_per_mm)


def paper_legend_below_height_mm(plan, dpi=96.0):
    """Extra bottom mm when the legend sits under the plot."""
    if not plan or plan.get('place') != 'below':
        return 0.0
    px_per_mm = mm_to_px(1.0, dpi)
    if px_per_mm <= 0:
        return 0.0
    return max(8.0, float(plan['total_h']) / px_per_mm) + 2.0


def paint_paper_legend(
    painter, items, field, x, top, bottom, dpi, ink, plan=None,
    type_scale=1.0, blocks=None,
):
    """Full legend (side or below). Supports Group + Refits + Structures via ``blocks``.

    Returns width used (px).
    """
    ts = max(0.85, float(type_scale or 1.0))
    if plan is None:
        avail_h = max(1.0, float(bottom) - float(top))
        plan = paper_legend_plan(
            items, field, avail_h, mm_to_px(22, dpi), dpi, type_scale=ts,
            blocks=blocks,
        )
    cleaned = plan.get('blocks')
    if cleaned is None:
        cleaned = _normalize_legend_blocks(blocks=blocks, items=items, field=field)
    if not cleaned:
        return 0.0

    n_cols = int(plan['n_cols'])
    rows_per_col = int(plan.get('rows_per_col') or 1)
    col_w = float(plan['col_w'])
    total_w = float(plan['total_w'])
    row_h = float(plan['row_h'])
    head_h = float(plan['head_h'])
    section_gap = float(plan.get('section_gap') or 0.0)
    place = plan.get('place') or 'side'

    font = QFont()
    font.setPixelSize(pt_to_px(7.0 * ts, dpi))
    r = max(1.4, mm_to_px(1.1 * ts, dpi))
    text_x0 = r * 2 + mm_to_px(1.6 * ts, dpi)
    text_w = max(4.0, col_w - text_x0 - mm_to_px(1.0 * ts, dpi))

    y = float(top)
    for bi, (heading, section_items) in enumerate(cleaned):
        if bi:
            y += section_gap
        section_items = list(section_items or [])
        if heading is not None:
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(ink)
            painter.drawText(
                QRectF(x, y, total_w, row_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                str(heading or 'Legend'),
            )
            ly0 = y + head_h
        else:
            ly0 = y
        font.setBold(False)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        n_sec = len(section_items)
        sec_rows = (
            max(1, math.ceil(n_sec / float(max(n_cols, 1))))
            if place == 'below' and n_sec
            else n_sec
        )
        for i, item in enumerate(section_items):
            if place == 'below':
                col = i % n_cols
                row = i // n_cols
            else:
                col = 0
                row = i
                if rows_per_col > 0 and i >= rows_per_col * n_cols:
                    # Side column overflow: keep stacking (plan already preferred below).
                    pass
            if col >= n_cols:
                continue
            lx = x + col * col_w
            ly = ly0 + row * row_h
            name, color, shape = _unpack_legend_item(item)
            cy = ly + row_h / 2.0
            draw_legend_marker(painter, lx + r + 1.0, cy, r, shape, color)
            painter.setPen(ink)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            label = name
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                label = metrics.elidedText(
                    str(name), Qt.TextElideMode.ElideRight, int(text_w),
                )
            painter.drawText(
                QRectF(lx + text_x0, ly, text_w, row_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
        if place == 'below':
            y = ly0 + sec_rows * row_h
        else:
            y = ly0 + n_sec * row_h
    return float(total_w)


class AxesGridOverlay(QWidget):
    def __init__(self, canvas, h_axis, v_axis, h_label, v_label, parent=None):
        super().__init__(parent)
        self.canvas = canvas
        self.h_axis = h_axis
        self.v_axis = v_axis
        self.h_label = h_label
        self.v_label = v_label
        # Axis flip (view only): map metres = ± data metres about origin.
        self.flip_h = False
        self.flip_v = False
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setStyleSheet('background: transparent;')
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setMouseTracking(True)
        self._paper = False
        self._paper_bg = QColor('#ffffff')
        self._z_stretch = 1.0
        self._z_step = None  # None = Auto (Z_STEPS ladder); else metres
        self._show_grid = True
        self._square_grid = False
        self._quadre_fmt = None  # (fmt_x, fmt_y) or None
        # Cross-view hover: (map_x, map_y) in this pane's CRS, role 'here'|'other'|None
        self._hover_xy = None
        self._hover_role = None
        self._hover_move = None  # callback(x_px, y_px) from dock
        self._hover_leave = None
        # Find selection mark (map x,y in this pane's CRS), or None.
        self._select_xy = None
        # Profile on Plan: footprint + optional endpoint marks.
        self._profile_poly = None
        self._profile_a = None
        self._profile_b = None
        self._profile_ab = None
        self._profile_click = None  # callback(px, py) while picking A/B
        # Drag existing A/B: callback(which, data_x, data_y, phase) with
        # phase in ('move', 'end'). which is 'A' or 'B'. Data metres =
        # same space as Pick / corridor paint (Flip-aware).
        self._profile_drag = None
        self._profile_drag_which = None
        self._profile_hit_px = 12.0
        # LONG/TRANS: ((h, 'A'|'B'), ...) in pane data metres; drawn at top.
        self._profile_section_marks = None
        # True after a press that placed Profile A/B: skip Find on that release
        # (dock clears _profile_click before mouseRelease).
        self._suppress_point_click = False
        # Distance measure (two clicks in this pane's map CRS).
        self._measure_a = None
        self._measure_b = None
        self._measure_live = None  # rubber-band end while A is set
        self._measure_click = None  # callback(px, py)
        self._measure_stroke = QColor(163, 230, 53, 245)  # default lime
        self._escape_cb = None  # callback() for Esc (measure cancel, …)
        # Click (no pan) on a point → Find fiche (dock callback(px, py)).
        self._point_click = None
        # Density grid (Phase 2, removable): list of cell dicts or None.
        self._density_grid_cells = None
        self._density_grid_values = True
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        canvas.extentsChanged.connect(self.update)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            canvas.scaleChanged.connect(lambda _s: self.update())
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            canvas.mapCanvasRefreshed.connect(self.update)

    def set_show_grid(self, on):
        on = bool(on)
        if on == self._show_grid:
            return
        self._show_grid = on
        self.update()

    def set_density_grid(self, cells, show_values=True):
        """Density grid (Phase 2, removable). ``cells=None`` clears."""
        self._density_grid_cells = list(cells) if cells else None
        self._density_grid_values = bool(show_values)
        self.update()

    def set_square_grid(self, on):
        on = bool(on)
        self._square_grid = on
        self.update()

    def set_quadre_formatters(self, pair):
        """``pair`` is ``(fmt_x, fmt_y)`` from ``quadre_grid.build_formatters``, or None."""
        self._quadre_fmt = pair
        self.update()

    def axis_formatters(self):
        if not self._square_grid or not self._quadre_fmt:
            return None, None
        return QG.for_axes(self.h_axis, self.v_axis, self._quadre_fmt)

    def set_cross_hover(self, map_x, map_y, role=None):
        """Show / clear the cross-view hover mark. ``role``: 'here', 'other', or None."""
        if role is None or map_x is None or map_y is None:
            if self._hover_role is None and self._hover_xy is None:
                return
            self._hover_xy = None
            self._hover_role = None
            self.update()
            return
        xy = (float(map_x), float(map_y))
        if self._hover_role == role and self._hover_xy == xy:
            return
        self._hover_xy = xy
        self._hover_role = role
        self.update()

    def set_selection_mark(self, map_x, map_y):
        """Find selection ring in this pane's map CRS, or ``None`` to clear."""
        if map_x is None or map_y is None:
            if self._select_xy is None:
                return
            self._select_xy = None
            self.update()
            return
        xy = (float(map_x), float(map_y))
        if self._select_xy == xy:
            return
        self._select_xy = xy
        self.update()

    def pixel_in_plot(self, px, py):
        """True when ``(px, py)`` lies inside the data plot frame (not chrome)."""
        canvas = self.canvas
        if canvas is None:
            return False
        try:
            w = float(canvas.width())
            h = float(canvas.height())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return False
        xform = canvas.getCoordinateTransform()
        if xform is None or w < 8 or h < 8:
            return False
        frame = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            frame = self._plot_frame(xform, w, h)
        if frame is None:
            return False
        left, right, top, bottom = frame[0], frame[1], frame[2], frame[3]
        return left <= float(px) <= right and top <= float(py) <= bottom

    def set_profile_corridor(self, polygon_xy=None, a=None, b=None):
        """Plan footprint + endpoint marks.

        ``a`` / ``b`` are optional (x,y). A alone is enough to show a labeled mark
        while picking B. Corridor fill needs both endpoints + ``polygon_xy``.
        """
        poly = None
        if polygon_xy:
            try:
                poly = tuple(
                    (float(p[0]), float(p[1])) for p in polygon_xy if p is not None
                )
            except (TypeError, ValueError, IndexError):
                poly = None
            if poly is not None and len(poly) < 3:
                poly = None
        pa = pb = None
        if a is not None:
            with suppress(TypeError, ValueError, IndexError):
                pa = (float(a[0]), float(a[1]))
        if b is not None:
            with suppress(TypeError, ValueError, IndexError):
                pb = (float(b[0]), float(b[1]))
        if (
            poly == self._profile_poly
            and pa == getattr(self, '_profile_a', None)
            and pb == getattr(self, '_profile_b', None)
        ):
            return
        self._profile_poly = poly
        self._profile_a = pa
        self._profile_b = pb
        # Keep legacy pair for any older callers/tests.
        self._profile_ab = (pa, pb) if (pa is not None and pb is not None) else None
        self.update()

    def set_profile_section_marks(self, marks=None):
        """A/B ticks at the top of LONG/TRANS. ``marks``: ``((h, label), ...)``."""
        parsed = None
        if marks:
            out = []
            for item in marks:
                with suppress(TypeError, ValueError, IndexError):
                    h = float(item[0])
                    lab = str(item[1] or "").strip().upper()
                    if lab in ("A", "B") and math.isfinite(h):
                        out.append((h, lab))
            parsed = tuple(out) if out else None
        if parsed == getattr(self, "_profile_section_marks", None):
            return
        self._profile_section_marks = parsed
        self.update()

    def set_z_stretch(self, stretch):
        try:
            s = float(stretch)
        except (TypeError, ValueError):
            s = 1.0
        s = max(s, 1.0)
        if abs(s - self._z_stretch) < 1e-9:
            return
        self._z_stretch = s
        self.update()

    def z_stretch(self):
        return float(getattr(self, '_z_stretch', 1.0) or 1.0)

    def set_measure(self, a=None, b=None, live=None):
        """Store measure endpoints in this pane's map CRS (may be Z-stretched)."""
        def _xy(v):
            if v is None:
                return None
            try:
                return (float(v[0]), float(v[1]))
            except (TypeError, ValueError, IndexError):
                return None

        pa, pb, pl = _xy(a), _xy(b), _xy(live)
        if (
            pa == getattr(self, '_measure_a', None)
            and pb == getattr(self, '_measure_b', None)
            and pl == getattr(self, '_measure_live', None)
        ):
            return
        self._measure_a = pa
        self._measure_b = pb
        self._measure_live = pl
        self.update()

    def clear_measure(self):
        if (
            self._measure_a is None
            and self._measure_b is None
            and self._measure_live is None
        ):
            return
        self._measure_a = None
        self._measure_b = None
        self._measure_live = None
        self.update()

    def _unstretch_map_xy(self, mx, my):
        """Map CRS → real metres (undo Stretch Z on the vertical axis)."""
        zs = self.z_stretch()
        if zs <= 1e-12:
            zs = 1.0
        if self.v_axis == 'z':
            return float(mx), float(my) / zs
        if self.h_axis == 'z':
            return float(mx) / zs, float(my)
        return float(mx), float(my)

    def measure_distance_m(self, a=None, b=None):
        """Planar distance in **real metres** between two map points."""
        pa = a if a is not None else getattr(self, '_measure_a', None)
        pb = b if b is not None else getattr(self, '_measure_b', None)
        if pa is None or pb is None:
            return None
        ax, ay = self._unstretch_map_xy(pa[0], pa[1])
        bx, by = self._unstretch_map_xy(pb[0], pb[1])
        return math.hypot(bx - ax, by - ay)

    @staticmethod
    def format_distance_m(dist_m):
        if dist_m is None:
            return ''
        d = abs(float(dist_m))
        if d < 0.01:
            return f'{d * 1000.0:.1f} mm'
        if d < 1.0:
            return f'{d * 100.0:.1f} cm'
        if d < 100.0:
            return f'{d:.2f} m'
        return f'{d:.1f} m'

    def set_z_step(self, step):
        """Fixed Z tick spacing in metres, or ``None`` / ≤0 for Auto."""
        resolved = None
        if step is not None:
            with suppress(TypeError, ValueError):
                cand = float(step)
                if cand > 0:
                    resolved = cand
        prev = getattr(self, '_z_step', None)
        if prev is None and resolved is None:
            return
        if (
            prev is not None and resolved is not None
            and abs(prev - resolved) < 1e-12
        ):
            return
        self._z_step = resolved
        self.update()

    def z_step(self):
        return getattr(self, '_z_step', None)

    def wheelEvent(self, event):
        canvas = self.canvas
        delta = event.angleDelta().y()
        if delta == 0:
            delta = event.pixelDelta().y()
        if canvas is not None and delta and hasattr(canvas, 'zoom_by_wheel'):
            canvas.zoom_by_wheel(delta)
            event.accept()
            return
        event.ignore()

    def _profile_map_to_screen(self, xy):
        """Data metres → overlay pixels (same Flip path as corridor paint)."""
        if xy is None or self.canvas is None:
            return None
        try:
            mx, my = self._data_to_map_xy(float(xy[0]), float(xy[1]))
            xform = self.canvas.getCoordinateTransform()
            scr = xform.transform(QgsPointXY(mx, my))
            return float(scr.x()), float(scr.y())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return None

    def _profile_screen_to_map(self, px, py):
        """Overlay pixels → canvas map metres (Measure; no data Flip)."""
        if self.canvas is None:
            return None
        try:
            xform = self.canvas.getCoordinateTransform()
            pt = xform.toMapCoordinates(round(px), round(py))
            return float(pt.x()), float(pt.y())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return None

    def _profile_screen_to_data(self, px, py):
        """Overlay pixels → data metres (same Flip contract as Pick / paint)."""
        xy = self._profile_screen_to_map(px, py)
        if xy is None:
            return None
        # Flip about origin is involutive — same helper as data→map.
        return self._data_to_map_xy(float(xy[0]), float(xy[1]))

    def _hit_profile_endpoint(self, px, py):
        """Return 'A' / 'B' if the cursor is on a profile mark (Plan only)."""
        # Corridor marks only exist on Plan (x/y).
        if self.h_axis != 'x' or self.v_axis != 'y':
            return None
        if getattr(self, '_profile_drag', None) is None:
            return None
        hit_r = float(getattr(self, '_profile_hit_px', 12.0) or 12.0)
        best = None
        best_d = hit_r
        for label, xy in (
            ('A', getattr(self, '_profile_a', None)),
            ('B', getattr(self, '_profile_b', None)),
        ):
            scr = self._profile_map_to_screen(xy)
            if scr is None:
                continue
            d = math.hypot(px - scr[0], py - scr[1])
            if d <= best_d:
                best_d = d
                best = label
        return best

    def _restore_idle_cursor(self, px=None, py=None):
        """Cross while picking/measuring; open-hand near A/B; else arrow."""
        if getattr(self, '_profile_drag_which', None) is not None:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if getattr(self, '_measure_click', None) is not None:
            self.setCursor(Qt.CursorShape.CrossCursor)
            return
        if getattr(self, '_profile_click', None) is not None:
            if px is not None and py is not None and self._hit_profile_endpoint(px, py):
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.setCursor(Qt.CursorShape.CrossCursor)
            return
        if (
            px is not None and py is not None
            and self._hit_profile_endpoint(px, py) is not None
        ):
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            return
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def _finish_profile_drag(self, px, py):
        which = getattr(self, '_profile_drag_which', None)
        if which is None:
            return False
        self._profile_drag_which = None
        xy = self._profile_screen_to_data(px, py)
        cb = getattr(self, '_profile_drag', None)
        if cb is not None and xy is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                cb(which, xy[0], xy[1], 'end')
        self._restore_idle_cursor(px, py)
        return True

    def mousePressEvent(self, event):
        if event.button() not in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            event.ignore()
            return
        pos = event.position() if hasattr(event, 'position') else event.pos()
        px, py = float(pos.x()), float(pos.y())
        # Drag existing A/B (takes priority over pick-to-place and pan).
        if event.button() == Qt.MouseButton.LeftButton:
            which = self._hit_profile_endpoint(px, py)
            if which is not None and getattr(self, '_profile_drag', None) is not None:
                self._profile_drag_which = which
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                xy = self._profile_screen_to_data(px, py)
                cb = self._profile_drag
                if cb is not None and xy is not None:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        cb(which, xy[0], xy[1], 'move')
                event.accept()
                return
        # Distance measure: left-click places A then B (no pan).
        if (
            event.button() == Qt.MouseButton.LeftButton
            and getattr(self, '_measure_click', None) is not None
        ):
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            cb = self._measure_click
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                cb(px, py)
            event.accept()
            return
        # Profile Pick A/B: left-click places a point instead of panning.
        if (
            event.button() == Qt.MouseButton.LeftButton
            and getattr(self, '_profile_click', None) is not None
        ):
            # Dock may clear _profile_click before release (e.g. after B);
            # remember this gesture so Find does not fire on mouseRelease.
            self._suppress_point_click = True
            cb = self._profile_click
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                cb(px, py)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._suppress_point_click = False
        canvas = self.canvas
        if canvas is None or not hasattr(canvas, 'pan_start'):
            event.ignore()
            return
        canvas.pan_start(pos.x(), pos.y())
        self.setCursor(Qt.CursorShape.ClosedHandCursor)  # drag; idle cursor is Arrow
        event.accept()

    def mouseMoveEvent(self, event):
        canvas = self.canvas
        pos = event.position() if hasattr(event, 'position') else event.pos()
        px, py = float(pos.x()), float(pos.y())
        which = getattr(self, '_profile_drag_which', None)
        if which is not None:
            xy = self._profile_screen_to_data(px, py)
            cb = getattr(self, '_profile_drag', None)
            if cb is not None and xy is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    cb(which, xy[0], xy[1], 'move')
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if canvas is not None and getattr(canvas, '_pan_last', None) is not None:
            canvas.pan_move(px, py)
            event.accept()
            return
        # Measure rubber-band while waiting for B.
        if (
            getattr(self, '_measure_click', None) is not None
            and getattr(self, '_measure_a', None) is not None
            and getattr(self, '_measure_b', None) is None
        ):
            xy = self._profile_screen_to_map(px, py)
            if xy is not None:
                self.set_measure(
                    a=self._measure_a, b=None, live=xy,
                )
            self.setCursor(Qt.CursorShape.CrossCursor)
            event.accept()
            return
        # Hover affordance near A/B (even while Pick cue is active).
        if self._hit_profile_endpoint(px, py) is not None:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif (
            getattr(self, '_measure_click', None) is not None
            or getattr(self, '_profile_click', None) is not None
        ):
            self.setCursor(Qt.CursorShape.CrossCursor)
        cb = getattr(self, '_hover_move', None)
        if cb is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                cb(px, py)
            event.accept()
            return
        event.ignore()

    def mouseReleaseEvent(self, event):
        pos = event.position() if hasattr(event, 'position') else event.pos()
        px, py = float(pos.x()), float(pos.y())
        if self._finish_profile_drag(px, py):
            event.accept()
            return
        canvas = self.canvas
        dragged = False
        if canvas is not None and hasattr(canvas, 'pan_end'):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                dragged = bool(canvas.pan_end())
        # Lite parity: click (no pan) on a point opens the Find fiche.
        # Skip if this press already placed a Profile A/B point.
        skip_find = bool(getattr(self, '_suppress_point_click', False))
        if event.button() == Qt.MouseButton.LeftButton:
            self._suppress_point_click = False
        if (
            not dragged
            and not skip_find
            and event.button() == Qt.MouseButton.LeftButton
            and getattr(self, '_measure_click', None) is None
            and getattr(self, '_profile_click', None) is None
            and getattr(self, '_point_click', None) is not None
        ):
            cb = self._point_click
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                cb(px, py)
        self._restore_idle_cursor(px, py)
        event.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            cb = getattr(self, '_escape_cb', None)
            if cb is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    cb()
                event.accept()
                return
        super().keyPressEvent(event)

    def leaveEvent(self, event):
        # If dragging out of the pane, commit at the last known mark position.
        which = getattr(self, '_profile_drag_which', None)
        if which is not None:
            self._profile_drag_which = None
            xy = getattr(self, '_profile_a' if which == 'A' else '_profile_b', None)
            cb = getattr(self, '_profile_drag', None)
            if cb is not None and xy is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    cb(which, float(xy[0]), float(xy[1]), 'end')
            self.setCursor(Qt.CursorShape.ArrowCursor)
        cb = getattr(self, '_hover_leave', None)
        if cb is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                cb()
        super().leaveEvent(event)

    def pads(self):
        return PAD_L, PAD_R, PAD_T, PAD_B

    def export_legend_width(self):
        if self._legend_blocks():
            return LEGEND_GAP + LEGEND_W
        return 0

    def _legend_dock(self):
        """Workspace dock (Black switch, theme), if reachable."""
        w = self.parent()
        while w is not None:
            if hasattr(w, 'ui_theme') and (
                hasattr(w, '_refit_node_black') or hasattr(w, '_structure_black')
            ):
                return w
            if hasattr(w, '_find_dock'):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    dock = w._find_dock()
                    if dock is not None:
                        return dock
            w = w.parent() if hasattr(w, 'parent') else None
        return None

    def _legend_from_layer(self, layer, force_line=False):
        """Categories as ``(label, color, shape)``; filter by class *values*."""
        if layer is None:
            return [], ''
        renderer = layer.renderer()
        if renderer is None or not hasattr(renderer, 'categories'):
            return [], ''
        heading = 'Legend'
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            gf = str(layer.customProperty('arsysplotqgis_group') or '').strip()
            if gf:
                heading = gf
        rows = []  # (label, value_key, color, shape)
        seen_labels = set()
        try:
            cats = renderer.categories()
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return [], heading
        for cat in cats:
            label = (cat.label() or '').strip()
            value_key = group_label(cat.value())
            if not label:
                label = value_key
            if label in seen_labels:
                continue
            seen_labels.add(label)
            color = QColor('#888888')
            shape = 'line' if force_line else DEFAULT_MARKER
            sym = cat.symbol()
            if sym is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    paint = _symbol_paint_color(sym)
                    if paint is not None and paint.isValid():
                        color = QColor(paint)
                    else:
                        color = QColor(sym.color())
                if not force_line:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        shape = resolve_marker_shape(_symbol_marker_shape(sym))
            rows.append((label, value_key, color, shape))
        # Keep only classes that still have features (match on value, not label —
        # remounting labels are names while the class field is id).
        field_name = ''
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            field_name = str(layer.customProperty('arsysplotqgis_group') or '').strip()
        if not field_name and hasattr(renderer, 'classAttribute'):
            raw = (renderer.classAttribute() or '').strip()
            if raw and 'CASE' not in raw.upper() and '"' not in raw:
                field_name = raw
        if field_name:
            idx = layer.fields().lookupField(field_name)
            if idx >= 0:
                try:
                    present = {group_label(v) for v in layer.uniqueValues(idx)}
                except (AttributeError, RuntimeError, TypeError, ValueError):
                    present = None
                if present is not None:
                    rows = [r for r in rows if r[1] in present]
        items = [(lab, col, shp) for lab, _vk, col, shp in rows]
        return items, heading

    def _legend_pane(self):
        """PlotPane that owns this overlay's canvas (parent of the canvas)."""
        canvas = self.canvas
        if canvas is None:
            return None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            return canvas.parent()
        return None

    def _legend_structure_layers(self, dock=None):
        """Plan line+area (or section) layers for this pane.

        Prefer dock-owned layers via ``_structure_layers_for_pane`` so the
        legend always sees both plan halves — canvas.layers() alone can miss
        the area layer depending on stack timing.
        """
        dock = dock if dock is not None else self._legend_dock()
        out = []
        seen = set()

        def _add(lyr):
            if lyr is None or id(lyr) in seen:
                return
            try:
                if int(lyr.featureCount()) <= 0:
                    return
            except (AttributeError, RuntimeError, TypeError, ValueError):
                return
            seen.add(id(lyr))
            out.append(lyr)

        pane = self._legend_pane()
        if dock is not None and pane is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                if dock._structures_projected():
                    st_line, st_area = dock._structure_layers_for_pane(pane)
                    _add(st_line)
                    _add(st_area)
        canvas = self.canvas
        if canvas is not None:
            for lyr in (canvas.layers() or []):
                if lyr is None:
                    continue
                kind = str(lyr.customProperty('arsysplotqgis') or '')
                if kind in ('structures', 'structures-section'):
                    _add(lyr)
        return out

    def _legend_structure_ids_on_layers(self, layers):
        """Feature ``id`` values present on structure layers (int when possible)."""
        ids = set()
        for layer in layers or ():
            if layer is None:
                continue
            idx = -1
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                idx = layer.fields().lookupField('id')
            if idx < 0:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                for v in layer.uniqueValues(idx):
                    try:
                        ids.add(int(v))
                    except (TypeError, ValueError):
                        ids.add(group_label(v))
        return ids

    def _legend_structure_items_from_dock(self, dock, layer_ids=None):
        """Legend rows from records + styles (On / chips / XYZ), not renderers.

        ``layer_ids`` — when set, keep only ids drawn on this pane (section
        cuts). Plan passes both line and area feature ids.
        """
        records = list(getattr(dock, '_structure_records', None) or [])
        if not records:
            return []
        vis = getattr(dock, '_structure_visible', None)
        ranges = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            ranges = dock._xyz_filter_ranges()
        styles = {}
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            styles = dict(dock._effective_structure_styles() or {})
        chip_colors = getattr(dock, '_structure_colors', None) or {}
        rows = []
        for rec in records:
            rid = rec.get('id')
            if rid is None:
                continue
            if vis is not None and rid not in vis:
                continue
            if not ST.structure_in_xyz(rec, ranges):
                continue
            if layer_ids is not None and rid not in layer_ids:
                # Also accept string keys from uniqueValues quirks.
                if str(rid) not in layer_ids and group_label(rid) not in layer_ids:
                    continue
            name = str(rec.get('name') or '').strip() or str(rid)
            st = dict(styles.get(str(rid)) or {})
            color = QColor(
                st.get('color')
                or chip_colors.get(str(rid))
                or '#888888'
            )
            if not color.isValid():
                color = QColor('#888888')
            kind = str(rec.get('kind') or '').strip().lower()
            shape = 'square' if kind == ST.KIND_AREA or kind == 'area' else 'line'
            try:
                sort_key = int(rid)
            except (TypeError, ValueError):
                sort_key = rid
            rows.append((sort_key, name, color, shape))
        rows.sort(key=lambda row: (isinstance(row[0], str), row[0], row[1]))
        return [(lab, col, shp) for _sk, lab, col, shp in rows]

    def _legend_from_structure_layers(self, layers):
        """Merge plan line+area (or section) categories into legend items.

        Fallback when dock records are unavailable. Lines/curves → line
        swatch; areas → filled square. Dedupes by structure ``id``.
        """
        by_id = {}  # value_key -> (sort_key, label, color, shape)
        for layer in layers or ():
            if layer is None:
                continue
            try:
                if int(layer.featureCount()) <= 0:
                    continue
            except (AttributeError, RuntimeError, TypeError, ValueError):
                continue
            renderer = layer.renderer()
            if renderer is None or not hasattr(renderer, 'categories'):
                continue
            is_area = False
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                # QgsWkbTypes.GeometryType: 0=Point, 1=Line, 2=Polygon
                is_area = int(layer.geometryType()) == 2
            present = None
            idx = -1
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                idx = layer.fields().lookupField('id')
            if idx < 0 and hasattr(renderer, 'classAttribute'):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    raw = (renderer.classAttribute() or '').strip()
                    if raw:
                        idx = layer.fields().lookupField(raw)
            if idx >= 0:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    present = {group_label(v) for v in layer.uniqueValues(idx)}
            try:
                cats = renderer.categories()
            except (AttributeError, RuntimeError, TypeError, ValueError):
                continue
            for cat in cats:
                value_key = group_label(cat.value())
                if present is not None and value_key not in present:
                    continue
                if value_key in by_id:
                    continue
                label = (cat.label() or '').strip() or value_key
                color = QColor('#888888')
                sym = cat.symbol()
                if sym is not None:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        paint = _symbol_paint_color(sym)
                        if paint is not None and paint.isValid():
                            color = QColor(paint)
                        else:
                            color = QColor(sym.color())
                shape = 'square' if is_area else 'line'
                try:
                    sort_key = int(cat.value())
                except (TypeError, ValueError):
                    try:
                        sort_key = int(value_key)
                    except (TypeError, ValueError):
                        sort_key = value_key
                by_id[value_key] = (sort_key, label, color, shape)
        ordered = sorted(
            by_id.values(),
            key=lambda row: (isinstance(row[0], str), row[0], row[1]),
        )
        return [(lab, col, shp) for _sk, lab, col, shp in ordered]

    def _legend_mono_ink(self, dock, for_paper=False):
        """Black-switch swatch: paper always dark ink; screen follows chrome."""
        if for_paper:
            return QColor(PAPER_INK)
        dark = True
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            dark = str(getattr(dock, 'ui_theme', 'dark') or '') == 'dark'
        return QColor('#ffffff' if dark else PAPER_INK.name())

    def _legend_structure_block(self, dock, for_paper=False):
        """Structures legend section, or ``None`` when nothing to list."""
        structure_lyrs = self._legend_structure_layers(dock)
        projected = False
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            projected = bool(dock and dock._structures_projected())
        if not structure_lyrs and not projected:
            return None
        black_on = False
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            black_on = bool(dock._structure_black()) if dock else False
        if black_on:
            ink = self._legend_mono_ink(dock, for_paper=for_paper)
            return (None, [('Structure', ink, 'line')])
        # Plan: always list every On/chip/XYZ structure from records (line +
        # area live on sibling layers — canvas alone often exposes only lines).
        # LONG/TRANS: keep ids that actually cut into the section layer.
        layer_ids = None
        pane_key = None
        pane = self._legend_pane()
        if dock is not None and pane is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pane_key, _pts = dock._pane_key_and_points(pane)
        if pane_key in ('long', 'trans'):
            layer_ids = self._legend_structure_ids_on_layers(structure_lyrs) or None
        items = []
        if dock is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                items = self._legend_structure_items_from_dock(
                    dock, layer_ids=layer_ids,
                )
        if not items and structure_lyrs:
            items = self._legend_from_structure_layers(structure_lyrs)
        if not items:
            return None
        return ('Structures', items)

    def _legend_blocks(self, for_paper=False):
        """Legend sections: Group (points), Refits, and/or Structures.

        When Refits / Structures → **Black** is on, that block collapses to a
        single monochrome swatch (``Refit`` / ``Structure``). Paper export
        always uses black ink for those swatches.
        """
        canvas = self.canvas
        if canvas is None:
            return []
        layers = [lyr for lyr in (canvas.layers() or []) if lyr is not None]
        dock = self._legend_dock()
        structure_block = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            structure_block = self._legend_structure_block(dock, for_paper=for_paper)
        if not layers and not structure_block:
            return []
        point_lyr = None
        refit_lyr = None
        for lyr in layers:
            kind = str(lyr.customProperty('arsysplotqgis') or '')
            if kind in ('source', 'section', 'size', 'size-section') and point_lyr is None:
                point_lyr = lyr
            elif kind in ('refits', 'refits-section') and refit_lyr is None:
                refit_lyr = lyr
        if point_lyr is None:
            for lyr in layers:
                kind = str(lyr.customProperty('arsysplotqgis') or '')
                if kind.startswith(('refits', 'density', 'structures')):
                    continue
                rend = lyr.renderer() if hasattr(lyr, 'renderer') else None
                if rend is not None and hasattr(rend, 'categories'):
                    point_lyr = lyr
                    break
        blocks = []
        if point_lyr is not None:
            items, heading = self._legend_from_layer(point_lyr, force_line=False)
            if items:
                blocks.append((heading or 'Group', items))
        if refit_lyr is not None and refit_lyr.featureCount() > 0:
            black_on = False
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                black_on = bool(dock._refit_node_black()) if dock else False
            if black_on:
                ink = self._legend_mono_ink(dock, for_paper=for_paper)
                # No section title: one swatch row "━ Refit".
                blocks.append((None, [('Refit', ink, 'line')]))
            else:
                items, _h = self._legend_from_layer(refit_lyr, force_line=True)
                if items:
                    blocks.append(('Refits', items))
        if structure_block is not None:
            blocks.append(structure_block)
        return blocks

    def _legend_entries(self):
        """Legacy single-block view (first section, or flattened titles)."""
        blocks = self._legend_blocks()
        if not blocks:
            return [], ''
        if len(blocks) == 1:
            return list(blocks[0][1]), blocks[0][0]
        items = []
        for _h, its in blocks:
            items.extend(its)
        return items, 'Legend'

    def paintEvent(self, _event):
        try:
            painter = QPainter(self)
            self._paint_axes(painter)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return

    def paint_onto(self, painter):
        self._paint_axes(painter)

    def _data_to_map_xy(self, x, y):
        mx, my = float(x), float(y)
        if getattr(self, "flip_h", False):
            mx = -mx
        if getattr(self, "flip_v", False):
            my = -my
        return mx, my

    def _data_rect(self):
        """Data footprint for the axis frame — planar whole metres; Z ± pad."""
        canvas = self.canvas
        if canvas is None:
            return None
        ext = getattr(canvas, '_data_ext', None)
        # _data_ext from fit/ensure is already Z-padded; raw layer bbox is not.
        pad_z = False
        if ext is None or ext.isEmpty():
            ext = padded_data_extent(canvas.layers() or [])
            pad_z = True
        if ext is None or ext.isEmpty():
            return None
        # Include Profile A/B on LONG/TRANS even when an endpoint is outside
        # the find cloud (marks are data metres → map via flip).
        marks = getattr(self, "_profile_section_marks", None)
        if marks and self.v_axis == "z":
            with suppress(TypeError, ValueError, AttributeError, RuntimeError):
                xs = [float(ext.xMinimum()), float(ext.xMaximum())]
                for h, _lab in marks:
                    mh, _mz = self._data_to_map_xy(float(h), 0.0)
                    xs.append(float(mh))
                if len(xs) >= 3:
                    ext = QgsRectangle(
                        min(xs),
                        float(ext.yMinimum()),
                        max(xs),
                        float(ext.yMaximum()),
                    )
        # Planar: complete excavation metres. Z: ±Z_AXIS_PAD_M once from raw.
        snapped = snapped_data_extent(
            ext,
            self.h_axis,
            self.v_axis,
            z_stretch=self.z_stretch(),
            pad_z=pad_z,
        )
        if snapped is not None and not snapped.isEmpty():
            return QgsRectangle(snapped)
        return QgsRectangle(ext)

    def _plot_frame(self, xform, w, h):
        """Axis box of the data footprint (small pad), clamped to the pane.

        Fit keeps isotropic metres (letterbox). Planar tick bounds (X/Y on
        Plan; U/V or X/Y on LONG/TRANS) stay on whole metres so end cells are
        complete metres — never a fringe. Local U/V nests the true cut band
        inside that box. Z opens by ±``Z_AXIS_PAD_M`` real metres beyond the data.
        """
        pad_l, pad_r, pad_t, pad_b = self.pads()
        panel_left, panel_right = float(pad_l), float(w - pad_r)
        panel_top, panel_bottom = float(pad_t), float(h - pad_b)
        if panel_right - panel_left < 20 or panel_bottom - panel_top < 20:
            return None
        left, right, top, bottom = panel_left, panel_right, panel_top, panel_bottom
        tick_xmin = tick_xmax = tick_ymin = tick_ymax = None
        data = self._data_rect()
        if data is not None and not data.isEmpty():
            # _data_rect already applied Z pad; only re-assert planar metres.
            x0, x1, y0, y1 = snap_world_rect(
                data.xMinimum(), data.xMaximum(),
                data.yMinimum(), data.yMaximum(),
                self.h_axis, self.v_axis,
                z_stretch=self.z_stretch(),
                pad_z=False,
            )
            tick_xmin, tick_xmax, tick_ymin, tick_ymax = x0, x1, y0, y1
            p_tl = xform.transform(QgsPointXY(x0, y1))
            p_br = xform.transform(QgsPointXY(x1, y0))
            dleft = min(p_tl.x(), p_br.x())
            dright = max(p_tl.x(), p_br.x())
            dtop = min(p_tl.y(), p_br.y())
            dbottom = max(p_tl.y(), p_br.y())
            left = max(dleft, panel_left)
            right = min(dright, panel_right)
            top = max(dtop, panel_top)
            bottom = min(dbottom, panel_bottom)
            # Thin section bands (flat LONG or narrow TRANS) used to fall back to
            # the full pane → enormous empty grid with the profile as a "fly".
            # Pad the thin screen axis around the data; never jump to full panel
            # while we still have a usable tick footprint.
            #
            # Local Profile U/V: H is already a whole-metre metric box; do not
            # widen further in screen space past that frame.
            local_uv = str(self.h_axis or '').strip().lower() in ('u', 'v')
            if self.v_axis == 'z' and (
                right - left < 20 or bottom - top < 20
            ):
                if right - left < 20 and not local_uv:
                    mid = 0.5 * (left + right)
                    half = max(
                        28.0, 0.5 * (right - left),
                        (panel_right - panel_left) * 0.22,
                    )
                    left = max(panel_left, mid - half)
                    right = min(panel_right, mid + half)
                if bottom - top < 20:
                    mid = 0.5 * (top + bottom)
                    half = max(
                        28.0, 0.5 * (bottom - top),
                        (panel_bottom - panel_top) * 0.22,
                    )
                    top = max(panel_top, mid - half)
                    bottom = min(panel_bottom, mid + half)
            elif right - left < 20 or bottom - top < 20:
                left, right, top, bottom = (
                    panel_left, panel_right, panel_top, panel_bottom
                )
        tl = xform.toMapCoordinates(round(left), round(top))
        br = xform.toMapCoordinates(round(right), round(bottom))
        xmin = min(tl.x(), br.x())
        xmax = max(tl.x(), br.x())
        ymin = min(tl.y(), br.y())
        ymax = max(tl.y(), br.y())
        # Fallback tick bounds when no data rect: whole metres on planar axes.
        if tick_xmin is None:
            if _is_planar(self.h_axis):
                tick_xmin, tick_xmax = _floor_m(xmin), _ceil_m(xmax)
                if tick_xmax <= tick_xmin:
                    tick_xmax = tick_xmin + 1.0
            else:
                tick_xmin, tick_xmax = xmin, xmax
            if _is_planar(self.v_axis):
                tick_ymin, tick_ymax = _floor_m(ymin), _ceil_m(ymax)
                if tick_ymax <= tick_ymin:
                    tick_ymax = tick_ymin + 1.0
            else:
                tick_ymin, tick_ymax = ymin, ymax
        return (
            left, right, top, bottom,
            xmin, xmax, ymin, ymax,
            tick_xmin, tick_xmax, tick_ymin, tick_ymax,
        )

    def _paint_axes(self, p):
        canvas = self.canvas
        if canvas is None:
            return
        ext = canvas.extent()
        if ext is None or ext.isEmpty():
            return
        xform = canvas.getCoordinateTransform()
        if xform is None:
            return
        w, h = self.width(), self.height()
        if w < 60 or h < 50:
            return

        frame = self._plot_frame(xform, w, h)
        if frame is None:
            return
        (
            left, right, top, bottom,
            xmin, xmax, ymin, ymax,
            tick_xmin, tick_xmax, tick_ymin, tick_ymax,
        ) = frame
        # Grid / labels use whole-metre tick bounds (not the fractional clamp).
        fmt_h, fmt_v = self.axis_formatters()
        use_h = callable(fmt_h)
        use_v = callable(fmt_v)
        if use_h:
            h_step, h_ticks = 1.0, QG.grid_lines(tick_xmin, tick_xmax)
            h_labels = QG.cell_mids(tick_xmin, tick_xmax)
        else:
            h_step, h_ticks = _ticks(
                tick_xmin, tick_xmax, self.h_axis, right - left,
            )
            h_labels = h_ticks
        if use_v:
            v_step = 1.0
            v_pairs = [(t, t) for t in QG.grid_lines(tick_ymin, tick_ymax)]
            v_labels = [(t, t) for t in QG.cell_mids(tick_ymin, tick_ymax)]
        else:
            v_step, v_pairs = _vertical_axis_ticks(
                tick_ymin, tick_ymax, self.v_axis, bottom - top,
                z_stretch=self.z_stretch(),
                z_step=self.z_step() if self.v_axis == 'z' else None,
            )
            v_labels = v_pairs
        v_ticks = [m for m, _lab in v_pairs]

        def sx(map_x):
            return xform.transform(QgsPointXY(map_x, ymin)).x()

        def sy(map_y):
            return xform.transform(QgsPointXY(xmin, map_y)).y()

        if self._paper:
            grid, axis, label, title = GRID_LIGHT, AXIS_LIGHT, LABEL_LIGHT, TITLE_LIGHT
            margin = self._paper_bg if self._paper_bg is not None else QColor('#ffffff')
        else:
            # Follow the map canvas (dark / light UI theme).
            try:
                margin = QColor(canvas.canvasColor())
            except (AttributeError, RuntimeError, TypeError, ValueError):
                margin = QColor(SCREEN_BG)
            if is_light_color(margin):
                grid, axis, label, title = (
                    GRID_LIGHT, AXIS_LIGHT, LABEL_LIGHT, TITLE_LIGHT,
                )
            else:
                grid, axis, label, title = GRID, AXIS, LABEL, TITLE

        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(margin)
        p.drawRect(QRectF(0, 0, w, top + 1))
        p.drawRect(QRectF(0, bottom - 1, w, h - bottom + 1))
        p.drawRect(QRectF(0, top, left + 1, bottom - top))
        p.drawRect(QRectF(right - 1, top, w - right + 1, bottom - top))

        if self._show_grid:
            p.setClipRect(QRectF(left, top, right - left, bottom - top))
            p.setPen(QPen(grid, GRID_PEN_W))
            for tick in h_ticks:
                x = sx(tick)
                if x < left or x > right:
                    continue
                _line(p, x, top, x, bottom)
            for tick in v_ticks:
                y = sy(tick)
                if y < top or y > bottom:
                    continue
                _line(p, left, y, right, y)
            p.setClipping(False)

        # Complete data-frame outline (Lite), not only the classical L-axes.
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(axis, 1.25))
        p.drawRect(QRectF(left, top, right - left, bottom - top))

        p.setPen(QPen(axis, 1))
        for tick in h_ticks:
            x = sx(tick)
            if x < left - 4 or x > right + 4:
                continue
            _line(p, x, bottom, x, bottom + 5)
        for tick in v_ticks:
            y = sy(tick)
            if y < top - 4 or y > bottom + 4:
                continue
            _line(p, left - 5, y, left, y)

        font = QFont()
        font.setPixelSize(10)
        p.setFont(font)
        p.setPen(label)
        flip_h = bool(getattr(self, "flip_h", False))
        flip_v = bool(getattr(self, "flip_v", False))
        for tick in h_labels:
            x = sx(tick)
            if x < left - 4 or x > right + 4:
                continue
            lab = -tick if flip_h else tick
            text = fmt_h(lab) if use_h else _fmt(lab, h_step, self.h_axis)
            p.drawText(
                QRectF(x - 28, bottom + 7, 56, 16),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                text,
            )
        # Keep every grid line; thin Z labels so fine steps stay readable.
        thin_z = (not use_v) and self.v_axis == 'z'
        last_label_y = None
        n_vlab = len(v_labels)
        for idx, (map_y, lab_v) in enumerate(v_labels):
            y = sy(map_y)
            if y < top - 4 or y > bottom + 4:
                continue
            is_edge = idx == 0 or idx == n_vlab - 1
            if (
                thin_z and not is_edge and last_label_y is not None
                and abs(y - last_label_y) < 11
            ):
                continue
            lab = -lab_v if flip_v else lab_v
            text = fmt_v(lab) if use_v else _fmt(lab, v_step, self.v_axis)
            p.drawText(
                QRectF(28, y - 8, left - 36, 16),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                text,
            )
            last_label_y = y

        p.setPen(title)
        h_title = self.h_label if use_h else f'{self.h_label} (m)'
        p.drawText(
            QRectF(left, bottom + 30, right - left, 18),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
            h_title,
        )
        p.save()
        p.translate(max(12.0, left - 54.0), (top + bottom) / 2.0)
        p.rotate(-90)
        v_title = (
            self.v_label if use_v
            else _z_axis_title(self.v_label, self.z_stretch())
        )
        p.drawText(
            QRectF(-80, -10, 160, 20),
            Qt.AlignmentFlag.AlignCenter,
            v_title,
        )
        p.restore()
        self._paint_profile_corridor(p, xform, left, right, top, bottom)
        self._paint_profile_section_marks(
            p,
            xform,
            left,
            right,
            top,
            bottom,
            xmin,
            xmax,
            ymin,
            ymax,
        )
        self._paint_density_grid(p, xform, left, right, top, bottom)
        self._paint_measure(p, xform, left, right, top, bottom)
        self._paint_cross_hover(p, xform, left, right, top, bottom)
        self._paint_selection_mark(p, xform, left, right, top, bottom)

    def _paint_density_grid(self, p, xform, left, right, top, bottom):
        """Density grid (Phase 2, removable): class fills + optional values."""
        cells = getattr(self, '_density_grid_cells', None)
        if not cells or xform is None:
            return
        show_values = bool(getattr(self, '_density_grid_values', True))
        p.save()
        p.setClipRect(QRectF(left, top, right - left, bottom - top))
        base_font = QFont(p.font())
        for cell in cells:
            try:
                x0 = float(cell['x_min'])
                x1 = float(cell['x_max'])
                y0 = float(cell['y_min'])
                y1 = float(cell['y_max'])
                color = cell.get('color')
                label = str(cell.get('label') or '').strip()
                if not label:
                    val = float(cell.get('value', cell.get('kde') or 0.0))
                    label = f'{val:.0f}' if val >= 10.0 else f'{val:.1f}'
            except (KeyError, TypeError, ValueError):
                continue
            if color is None or not isinstance(color, QColor):
                color = QColor(80, 160, 80, 110)
            try:
                x0, y0 = self._data_to_map_xy(x0, y0)
                x1, y1 = self._data_to_map_xy(x1, y1)
                tl = xform.transform(QgsPointXY(x0, y1))
                br = xform.transform(QgsPointXY(x1, y0))
                rect = QRectF(tl.x(), tl.y(), br.x() - tl.x(), br.y() - tl.y()).normalized()
            except (AttributeError, RuntimeError, TypeError, ValueError):
                continue
            if rect.width() < 1.0 or rect.height() < 1.0:
                continue
            fill = QColor(color)
            if fill.alpha() > 160:
                fill.setAlpha(110)
            p.fillRect(rect, fill)
            p.setPen(QPen(QColor(0, 0, 0, 200), 0.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(rect)
            if not show_values:
                continue
            # Scale type to the cell — Fit zoom must not be required to read Values.
            rw = float(rect.width())
            rh = float(rect.height())
            if rw < 5.0 or rh < 5.0:
                continue
            fs = max(4.0, min(9.0, min(rw * 0.38, rh * 0.52)))
            font = QFont(base_font)
            font.setPointSizeF(fs)
            p.setFont(font)
            fm = QFontMetrics(font)

            def _text_w(metrics, text):
                if hasattr(metrics, "horizontalAdvance"):
                    return float(metrics.horizontalAdvance(text))
                return float(metrics.width(text))

            if _text_w(fm, label) > rw * 0.96 or fm.height() > rh * 0.96:
                fs2 = max(3.5, fs * 0.82)
                font.setPointSizeF(fs2)
                p.setFont(font)
                fm = QFontMetrics(font)
                if _text_w(fm, label) > rw * 0.98 or fm.height() > rh * 0.98:
                    continue
            p.setPen(QPen(QColor(20, 20, 20, 220)))
            p.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), label)
        p.restore()

    def _paint_measure(self, p, xform, left, right, top, bottom):
        """Two-point distance: line + endpoints + real-metre label."""
        pa = getattr(self, '_measure_a', None)
        pb = getattr(self, '_measure_b', None)
        live = getattr(self, '_measure_live', None)
        end = pb if pb is not None else live
        if pa is None or end is None or xform is None:
            if pa is None:
                return
            # A alone: still show a mark.
            end = None
        try:
            s0 = xform.transform(QgsPointXY(pa[0], pa[1]))
            cx0, cy0 = float(s0.x()), float(s0.y())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setClipRect(QRectF(left, top, right - left, bottom - top))
        stroke = getattr(self, '_measure_stroke', None)
        if stroke is None or not isinstance(stroke, QColor) or not stroke.isValid():
            stroke = QColor(163, 230, 53, 245)  # lime fallback
        else:
            stroke = QColor(stroke)
        if end is not None:
            try:
                s1 = xform.transform(QgsPointXY(end[0], end[1]))
                cx1, cy1 = float(s1.x()), float(s1.y())
            except (AttributeError, RuntimeError, TypeError, ValueError):
                cx1 = cy1 = None
            if cx1 is not None:
                lw = 3.2 if pb is not None else 2.4
                dash = pb is None
                # Dark halo under the stroke so Measure never reads as a Group chip.
                halo = QColor(20, 18, 16, 210)
                halo_pen = QPen(halo, lw * 1.85)
                halo_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                if dash:
                    halo_pen.setStyle(Qt.PenStyle.DashLine)
                p.setPen(halo_pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawLine(QPointF(cx0, cy0), QPointF(cx1, cy1))
                pen = QPen(stroke, lw)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                if dash:
                    pen.setStyle(Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.drawLine(QPointF(cx0, cy0), QPointF(cx1, cy1))
                if pb is not None:
                    dist = self.measure_distance_m(pa, pb)
                else:
                    dist = None
                if pb is not None and dist is not None:
                    label = self.format_distance_m(dist)
                    font = QFont()
                    font.setPixelSize(12)
                    font.setBold(True)
                    p.setFont(font)
                    fm = QFontMetrics(font)
                    if hasattr(fm, 'horizontalAdvance'):
                        tw = fm.horizontalAdvance(label) + 10
                    else:
                        tw = fm.width(label) + 10
                    th = fm.height() + 6
                    mx = 0.5 * (cx0 + cx1)
                    my = 0.5 * (cy0 + cy1)
                    box = QRectF(mx - tw * 0.5, my - th - 4, tw, th)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(28, 25, 22, 200))
                    p.drawRoundedRect(box, 3, 3)
                    p.setPen(QPen(QColor(255, 245, 230)))
                    p.drawText(
                        box,
                        int(Qt.AlignmentFlag.AlignCenter),
                        label,
                    )
                # End mark (dark rim + stroke fill + light edge)
                p.setBrush(halo)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QPointF(cx1, cy1), 7.0, 7.0)
                p.setBrush(stroke)
                p.setPen(QPen(QColor(255, 255, 255, 230), 1.4))
                p.drawEllipse(QPointF(cx1, cy1), 5.5, 5.5)
        # Start mark
        halo = QColor(20, 18, 16, 210)
        p.setBrush(halo)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx0, cy0), 7.0, 7.0)
        p.setBrush(stroke)
        p.setPen(QPen(QColor(255, 255, 255, 230), 1.4))
        p.drawEllipse(QPointF(cx0, cy0), 5.5, 5.5)
        p.setClipping(False)

    def _paint_profile_corridor(self, p, xform, left, right, top, bottom):
        """Semi-transparent green XY footprint + labeled A/B marks (Plan)."""
        # Only meaningful on Plan (x/y). Skip section panes.
        if self.h_axis != 'x' or self.v_axis != 'y':
            return
        poly = getattr(self, '_profile_poly', None)
        pa = getattr(self, '_profile_a', None)
        pb = getattr(self, '_profile_b', None)
        if (poly is None or len(poly) < 3) and pa is None and pb is None:
            return
        if xform is None:
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setClipRect(QRectF(left, top, right - left, bottom - top))
        if poly is not None and len(poly) >= 3:
            pts = []
            for mx, my in poly:
                try:
                    mx, my = self._data_to_map_xy(mx, my)
                    scr = xform.transform(QgsPointXY(mx, my))
                    pts.append(QPointF(float(scr.x()), float(scr.y())))
                except (AttributeError, RuntimeError, TypeError, ValueError):
                    pts = []
                    break
            if len(pts) >= 3:
                # Stronger green profile footprint.
                p.setPen(QPen(QColor(0, 150, 35, 245), 2.2))
                p.setBrush(QColor(20, 200, 55, 150))
                p.drawPolygon(QPolygonF(pts))
        if pa is not None and pb is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                a0, a1 = self._data_to_map_xy(pa[0], pa[1])
                b0, b1 = self._data_to_map_xy(pb[0], pb[1])
                s0 = xform.transform(QgsPointXY(a0, a1))
                s1 = xform.transform(QgsPointXY(b0, b1))
                p.setPen(QPen(QColor(0, 140, 40, 240), 2.4))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawLine(
                    QPointF(float(s0.x()), float(s0.y())),
                    QPointF(float(s1.x()), float(s1.y())),
                )
        # A = red, B = blue (matches Pick A / Pick B cues).
        pa_m = (
            self._data_to_map_xy(pa[0], pa[1]) if pa is not None else None
        )
        pb_m = (
            self._data_to_map_xy(pb[0], pb[1]) if pb is not None else None
        )
        self._paint_profile_endpoint(p, xform, pa_m, 'A', QColor(220, 30, 30, 245))
        self._paint_profile_endpoint(p, xform, pb_m, 'B', QColor(30, 90, 230, 245))
        p.setClipping(False)

    def _paint_profile_endpoint(self, p, xform, xy, label, fill=None):
        """Labeled A/B disc on Plan (visible as soon as that endpoint exists)."""
        if xy is None or xform is None:
            return
        try:
            scr = xform.transform(QgsPointXY(xy[0], xy[1]))
            cx, cy = float(scr.x()), float(scr.y())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return
        r = 6.0
        brush = fill if fill is not None else QColor(30, 160, 60, 240)
        p.setBrush(brush)
        p.setPen(QPen(QColor(255, 255, 255, 230), 1.4))
        p.drawEllipse(QPointF(cx, cy), r, r)
        font = QFont()
        font.setPixelSize(11)
        font.setBold(True)
        p.setFont(font)
        ink = QColor(brush.red(), brush.green(), brush.blue(), 255)
        p.setPen(QPen(ink))
        p.drawText(
            QRectF(cx + r + 2, cy - 10, 18, 16),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            str(label),
        )

    def _paint_profile_section_marks(
        self,
        p,
        xform,
        left,
        right,
        top,
        bottom,
        xmin=None,
        xmax=None,
        ymin=None,
        ymax=None,
    ):
        """A/B discs + letters above LONG/TRANS; green chord on the top edge.

        Screen X uses the same canvas ``xform`` as axis ticks (not a linear
        left↔xmin map), so Flip / letterbox stay aligned with section points.
        """
        _ = bottom, xmax
        if self.v_axis != "z":
            return
        marks = getattr(self, "_profile_section_marks", None)
        if not marks or xform is None:
            return
        # Same reference Y as axis ``sx`` in ``_paint_axes``.
        y_ref = float(ymin) if ymin is not None else 0.0

        def screen_x(h_data):
            """Data metres → plot pixel X (identical path to grid ticks)."""
            mh, _mz = self._data_to_map_xy(float(h_data), 0.0)
            return float(xform.transform(QgsPointXY(mh, y_ref)).x())

        colors = {
            "A": QColor(220, 30, 30, 245),
            "B": QColor(30, 90, 230, 245),
        }
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = QFont()
        font.setPixelSize(11)
        font.setBold(True)
        p.setFont(font)
        placed = []
        r = 4.5
        for h, lab in marks:
            cx = None
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                cx = screen_x(h)
            if cx is None:
                continue
            # Keep true h; allow a little past the data frame (side pad) so an
            # endpoint outside the cloud still shows after fit expansion.
            if cx < left - 56 or cx > right + 20:
                continue
            fill = colors.get(lab, QColor(30, 160, 60, 240))
            cy = float(top) - r - 1.0
            if cy < r + 0.5:
                cy = r + 0.5
            p.setBrush(fill)
            p.setPen(QPen(QColor(255, 255, 255, 235), 1.3))
            p.drawEllipse(QPointF(cx, cy), r, r)
            ink = QColor(fill.red(), fill.green(), fill.blue(), 255)
            p.setPen(QPen(ink))
            p.drawText(
                QRectF(cx + r + 2, cy - 8, 16, 16),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                str(lab),
            )
            placed.append(cx)
        if len(placed) >= 2:
            xs = sorted(placed)
            p.setPen(QPen(QColor(0, 140, 40, 220), 2.0))
            y_chord = float(top) + 1.0
            p.drawLine(QPointF(xs[0], y_chord), QPointF(xs[-1], y_chord))

    def _paint_cross_hover(self, p, xform, left, right, top, bottom):
        """Blue ring (other panes) or filled disc (source pane) — Lite-style."""
        role = self._hover_role
        xy = self._hover_xy
        if role is None or xy is None or xform is None:
            return
        try:
            # Stored as data metres; Flip CRS needs map space (same as axes).
            mx, my = self._data_to_map_xy(xy[0], xy[1])
            scr = xform.transform(QgsPointXY(mx, my))
            cx, cy = float(scr.x()), float(scr.y())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return
        if cx < left - 40 or cx > right + 40 or cy < top - 40 or cy > bottom + 40:
            return
        r = 11.0
        stroke = QColor(30, 144, 255)
        fill = QColor(30, 144, 255, 55)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if role == 'here':
            p.setPen(QPen(stroke, 2.0))
            p.setBrush(fill)
            p.drawEllipse(QPointF(cx, cy), r, r)
        else:
            p.setPen(QPen(stroke, 2.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(cx, cy), r, r)
            # Small crosshair inside the ring.
            arm = r * 0.55
            p.drawLine(QPointF(cx - arm, cy), QPointF(cx + arm, cy))
            p.drawLine(QPointF(cx, cy - arm), QPointF(cx, cy + arm))

    def _paint_selection_mark(self, p, xform, left, right, top, bottom):
        """Green Find selection ring — Lite ``drawSelectedMark``."""
        xy = getattr(self, '_select_xy', None)
        if xy is None or xform is None:
            return
        try:
            # Data metres → map (Flip H/V). Without this, Plan/LONG (which
            # inherit Flip X) miss the ring while TRANS often still shows it.
            mx, my = self._data_to_map_xy(xy[0], xy[1])
            scr = xform.transform(QgsPointXY(mx, my))
            cx, cy = float(scr.x()), float(scr.y())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return
        if cx < left - 40 or cx > right + 40 or cy < top - 40 or cy > bottom + 40:
            return
        # Slightly tighter than the old fixed 12 px ring (Lite ≈ pointR+5, min 8).
        r = 8.0
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(34, 140, 64), 2.4))
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.setPen(QPen(QColor(180, 240, 190), 1.2))
        p.drawEllipse(QPointF(cx, cy), r, r)

    def paint_export_legend(self, p, plot_right, top, bottom):
        if self._paper:
            ink, heading = LABEL_LIGHT, TITLE_LIGHT
        else:
            try:
                bg = QColor(self.canvas.canvasColor())
            except (AttributeError, RuntimeError, TypeError, ValueError):
                bg = QColor(SCREEN_BG)
            if is_light_color(bg):
                ink, heading = LABEL_LIGHT, TITLE_LIGHT
            else:
                ink, heading = LABEL, TITLE
        self._paint_legend(p, plot_right, top, bottom, ink, heading)

    def _paint_legend(self, p, plot_right, top, bottom, ink, heading_color):
        blocks = self._legend_blocks()
        if not blocks:
            return
        lx = plot_right + LEGEND_GAP
        ly = float(top)
        max_w = LEGEND_W - 2
        font = QFont()
        font.setPixelSize(7)
        row_h = 10
        head_h = 12
        section_gap = 6
        # Flatten with section headings; trim to available height.
        slots = []
        for bi, (heading, items) in enumerate(blocks):
            if bi:
                slots.append(('gap', None))
            if heading is not None:
                slots.append(('head', heading or 'Legend'))
            for item in items:
                slots.append(('item', item))
        room = max(1, int((bottom - ly) / row_h))
        # Count visual rows (gap ≈ half row).
        shown = []
        used = 0
        for kind, payload in slots:
            cost = 0.5 if kind == 'gap' else 1.0
            if used + cost > room and shown:
                break
            shown.append((kind, payload))
            used += cost
        omitted = 0
        if len(shown) < len(slots):
            omitted = sum(1 for k, _ in slots[len(shown):] if k == 'item')
            # Keep a '+N more' row if we dropped items.
            while shown and shown[-1][0] != 'item' and omitted:
                kind, _payload = shown.pop()
                if kind == 'item':
                    omitted += 1
        metrics = p.fontMetrics()
        for kind, payload in shown:
            if kind == 'gap':
                ly += section_gap
                continue
            if kind == 'head':
                font.setBold(True)
                p.setFont(font)
                p.setPen(heading_color)
                p.drawText(
                    QRectF(lx, ly, max_w, head_h - 2),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    metrics.elidedText(
                        str(payload), Qt.TextElideMode.ElideRight, max_w,
                    ),
                )
                ly += head_h
                font.setBold(False)
                p.setFont(font)
                metrics = p.fontMetrics()
                continue
            name, color, shape = _unpack_legend_item(payload)
            cy = ly + row_h / 2.0
            draw_legend_marker(p, lx + 4.0, cy, 3.0, shape, color)
            p.setPen(ink)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawText(
                QRectF(lx + 10, ly, max_w - 10, row_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                metrics.elidedText(name, Qt.TextElideMode.ElideRight, max_w - 10),
            )
            ly += row_h
        if omitted > 0:
            p.setPen(heading_color)
            p.drawText(
                QRectF(lx, ly, max_w, row_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                f'+{omitted:d} more',
            )
