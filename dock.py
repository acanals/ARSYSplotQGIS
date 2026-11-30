# -*- coding: utf-8 -*-
"""Lite-style workspace: plan / longitudinal / transversal + filters."""

from contextlib import contextmanager, suppress
import csv
import math
import os

from qgis.core import (
    QgsMapRendererCustomPainterJob,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsScopedProxyProgressTask,
    QgsWkbTypes,
)
from qgis.gui import QgsColorButton, QgsMapCanvas
from qgis.PyQt.QtCore import QByteArray, QPoint, QRect, QSize, Qt, QTimer
from qgis.PyQt.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
)
from qgis.PyQt.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSpinBox,
    QAction,
    QApplication,
    QButtonGroup,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHeaderView,
    QLayout,
    QLineEdit,
    QMainWindow,
    QMenu,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QShortcut,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
import re

from . import density as D
from . import export_dialog as E
from . import importer
from . import layers as L
from . import profile as P
from . import quadre_grid as QG
from . import refits as R
from . import settings_store as SStore
from . import style_file as SF
from . import view3d
from .colors_util import css_hex, pick_measure_stroke

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
ICONS_DIR = os.path.join(PLUGIN_DIR, "icons")
DATA_DIR = os.path.join(PLUGIN_DIR, "data")

from .axes_grid import (
    PAD_B,
    PAD_L,
    PAD_R,
    PAD_T,
    PAPER_BG,
    PAPER_FAINT,
    PAPER_INK,
    PAPER_MUTED,
    AxesGridOverlay,
    paint_paper_axes,
    paint_paper_legend,
    paper_legend_below_height_mm,
    paper_legend_plan,
    paper_legend_side_width_mm,
    snap_world_rect,
)

# Active UI theme (dark by default). Widgets that paint by hand read UI_THEME.
THEMES = {
    "dark": {
        "name": "dark",
        "bg": "#1c1916",
        "canvas": "#000000",
        "panel": "#161411",
        "ink": "#fff5e6",
        "muted": "rgba(255,245,230,0.55)",
        "btn": "#2a2520",
        "btn_border": "#3a342e",
        "btn_hover": "#3a342e",
        "disabled": "#6b645c",
        "groove": "#2a2520",
        "track_off": "#3a342e",
        "track_off_border": "#8a8178",
        "handle_rim": "#1c1916",
        "handle_fill": "#fff5e6",
        "spin_btn": "#4a443c",
        "group_border": "#3a342e",
        "accent": "#d97726",
        "accent_border": "#f0a15a",
    },
    "light": {
        "name": "light",
        "bg": "#f3f0ea",
        "canvas": "#ffffff",
        "panel": "#efebe3",
        "ink": "#1a1816",
        "muted": "rgba(26,24,22,0.55)",
        "btn": "#e8e2d8",
        "btn_border": "#c8c0b4",
        "btn_hover": "#ddd5c8",
        "disabled": "#9a9288",
        "groove": "#ddd5c8",
        "track_off": "#c8c0b4",
        "track_off_border": "#9a9288",
        "handle_rim": "#c8c0b4",
        "handle_fill": "#fffdf8",
        "spin_btn": "#5a554e",
        "group_border": "#c8c0b4",
        "accent": "#d97726",
        "accent_border": "#f0a15a",
    },
}
UI_THEME = dict(THEMES["dark"])
DARK = UI_THEME["canvas"]
INK = UI_THEME["ink"]


# Tip chrome matches the UI theme (same contrast as the dock). Never touch
# QApplication palette/stylesheet — that fights QGIS and can flip light/dark.
TOOLTIP_DARK = {"bg": "#1c1916", "ink": "#fff5e6", "border": "#3a342e"}
TOOLTIP_LIGHT = {"bg": "#fff8ee", "ink": "#1a1816", "border": "#c8c0b4"}


def tooltip_palette():
    """QToolTip colours matching the active UI theme."""
    if UI_THEME.get("name") == "light":
        return dict(TOOLTIP_LIGHT)
    return dict(TOOLTIP_DARK)


def tooltip_css():
    """High-contrast QToolTip chrome (must be included in local widget sheets)."""
    tip = tooltip_palette()
    return (
        "QToolTip { background-color:%(bg)s; color:%(ink)s; border:1px solid %(border)s;"
        "  padding:6px 9px; font-size:11px; }" % tip
    )


TOOLTIP_CSS = tooltip_css()
L.set_tooltip_chrome(tooltip_palette()["bg"], tooltip_palette()["ink"])


def _retint_html_tooltips(root, ink=None, bg=None):
    """Rewrite baked inline tip colours after a theme switch."""
    if root is None:
        return
    tip = tooltip_palette()
    ink = ink or tip["ink"]
    bg = bg or tip["bg"]
    known_ink = ("#fff5e6", "#FFF5E6", "#1a1816", "#1A1816")
    known_bg = (
        "#fff8ee",
        "#FFF8EE",
        "#1c1916",
        "#1C1916",
        "#fff5e6",
        "#FFF5E6",
        "#f3f0ea",
        "#F3F0EA",
    )
    for widget in root.findChildren(QWidget):
        tip_html = widget.toolTip()
        if not tip_html or ("color:" not in tip_html and "background" not in tip_html):
            continue
        updated = tip_html
        for old in known_ink:
            if old.lower() == ink.lower():
                continue
            updated = updated.replace("color:%s" % old, "color:%s" % ink)
            updated = updated.replace("color: %s" % old, "color:%s" % ink)
        for old in known_bg:
            if old.lower() == bg.lower():
                continue
            updated = updated.replace(
                "background-color:%s" % old, "background-color:%s" % bg
            )
            updated = updated.replace(
                "background-color: %s" % old, "background-color:%s" % bg
            )
        if updated != tip_html:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                widget.setToolTip(updated)


def _set_ui_theme(name):
    """Swap the active palette used by stylesheets and hand-painted chrome."""
    global UI_THEME, DARK, INK, TOOLTIP_CSS
    UI_THEME = dict(THEMES["light" if name == "light" else "dark"])
    DARK = UI_THEME["canvas"]
    INK = UI_THEME["ink"]
    TOOLTIP_CSS = tooltip_css()
    tip = tooltip_palette()
    L.set_tooltip_chrome(tip["bg"], tip["ink"])


def compact_btn_css():
    t = UI_THEME
    return (
        "QPushButton { background:%(btn)s; color:%(ink)s; border:1px solid %(btn_border)s;"
        "  border-radius:6px; font-size:10px; padding:2px 4px; }"
        "QPushButton:hover { background:%(btn_hover)s; }"
        "QPushButton:disabled { color:%(disabled)s; background:%(btn)s;"
        "  border-color:%(btn_border)s; }"
        "QPushButton:checked { background:%(accent)s; border-color:%(accent_border)s; }"
        "QPushButton:checked:disabled { background:%(btn)s; border-color:%(btn_border)s;"
        "  color:%(disabled)s; }" + TOOLTIP_CSS
    ) % t


COMPACT_BTN_CSS = compact_btn_css()


class FlowLayout(QLayout):
    """Left-to-right wrap: each item keeps its sizeHint width (word-sized chips)."""

    def __init__(self, parent=None, margin=0, h_spacing=-1, v_spacing=-1):
        super().__init__(parent)
        self._items = []
        self._hspace = h_spacing
        self._vspace = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _horizontal_spacing(self):
        if self._hspace >= 0:
            return self._hspace
        return self._smart_spacing(QStyle.PixelMetric.PM_LayoutHorizontalSpacing)

    def _vertical_spacing(self):
        if self._vspace >= 0:
            return self._vspace
        return self._smart_spacing(QStyle.PixelMetric.PM_LayoutVerticalSpacing)

    def _smart_spacing(self, metric):
        parent = self.parent()
        if parent is None:
            return 3
        if isinstance(parent, QWidget):
            return parent.style().pixelMetric(metric, None, parent)
        return parent.spacing()

    def _do_layout(self, rect, test_only):
        m = self.contentsMargins()
        effective = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = effective.x()
        y = effective.y()
        line_h = 0
        space_x = self._horizontal_spacing()
        space_y = self._vertical_spacing()
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + space_x
            if (
                item is not self._items[0]
                and next_x - space_x > effective.right()
                and line_h > 0
            ):
                x = effective.x()
                y = y + line_h + space_y
                next_x = x + hint.width() + space_x
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y() + m.bottom()


class FlowHost(QWidget):
    """Host for FlowLayout inside a QScrollArea (height follows wrapped rows)."""

    def hasHeightForWidth(self):
        lay = self.layout()
        return bool(lay and lay.hasHeightForWidth())

    def heightForWidth(self, width):
        lay = self.layout()
        if lay and lay.hasHeightForWidth():
            return lay.heightForWidth(width)
        return super().heightForWidth(width)

    def sizeHint(self):
        return self.minimumSizeHint()

    def minimumSizeHint(self):
        lay = self.layout()
        if lay is not None:
            return lay.minimumSize()
        return super().minimumSizeHint()


class MosaicScroll(QScrollArea):
    """Resources cell host: scroll content without inflating 2×2 mosaic minima.

    A plain QScrollArea forwards the inner widget sizeHint, which lets Filter +
    Orientation/Coordinates steal column/row space from Plan/Long/Trans.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        self.setMinimumSize(0, 0)

    def sizeHint(self):
        return QSize(240, 200)

    def minimumSizeHint(self):
        return QSize(0, 0)


@contextmanager
def _qgis_busy(text="ARSYSplotQGIS working"):
    """QGIS wait cursor and the status-bar task spinner. No extra libraries."""
    from qgis.utils import OverrideCursor

    task = None
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        task = QgsScopedProxyProgressTask(text)
    try:
        with OverrideCursor(Qt.CursorShape.WaitCursor):
            QApplication.processEvents()
            yield
    finally:
        task = None
        QApplication.processEvents()


def _tune_auto_btn(btn):
    """Indicator + action. Must not be the window default (Enter in a spinbox)."""
    btn.setCheckable(True)
    btn.setChecked(True)
    btn.setAutoDefault(False)
    btn.setDefault(False)
    btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    btn.setStyleSheet(compact_btn_css())
    btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)


def _spin_line_css():
    return (
        "QLineEdit { font-size:11px; padding:0px; border:none;"
        "  background:%(btn)s; color:%(ink)s; selection-background-color:%(accent)s; }"
    ) % UI_THEME


_CLIP_SPIN_BTN = 14  # px; must match #arsysClipSpin::up/down-button width


def _clip_spin_css():
    """Min/Max only: digits flush to arrows — no spare padding strip."""
    t = UI_THEME
    spin_up = os.path.join(ICONS_DIR, "spin_up.svg").replace("\\", "/")
    spin_down = os.path.join(ICONS_DIR, "spin_down.svg").replace("\\", "/")
    return (
        "QDoubleSpinBox#arsysClipSpin {"
        "  background:%(btn)s; color:%(ink)s;"
        "  border:1px solid %(btn_border)s;"
        "  padding:1px %(btn_w)dpx 1px 3px;"
        "  min-height:24px; }"
        "QDoubleSpinBox#arsysClipSpin QLineEdit {"
        "  border:none; padding:0px; margin:0px;"
        "  background:%(btn)s; color:%(ink)s;"
        "  selection-background-color:%(accent)s; }"
        "QDoubleSpinBox#arsysClipSpin::up-button,"
        "QDoubleSpinBox#arsysClipSpin::down-button {"
        "  subcontrol-origin: border; width:%(btn_w)dpx;"
        "  background:%(spin_btn)s; border:none; }"
        "QDoubleSpinBox#arsysClipSpin::up-button {"
        "  subcontrol-position: top right; }"
        "QDoubleSpinBox#arsysClipSpin::down-button {"
        "  subcontrol-position: bottom right; }"
        "QDoubleSpinBox#arsysClipSpin::up-button:hover,"
        "QDoubleSpinBox#arsysClipSpin::down-button:hover {"
        "  background:%(accent)s; }"
        "QDoubleSpinBox#arsysClipSpin::up-arrow {"
        '  image: url("%(spin_up)s"); width:8px; height:5px; }'
        "QDoubleSpinBox#arsysClipSpin::down-arrow {"
        '  image: url("%(spin_down)s"); width:8px; height:5px; }'
    ) % dict(
        t,
        btn_w=_CLIP_SPIN_BTN,
        spin_up=spin_up,
        spin_down=spin_down,
    )


def _fit_clip_spin_width(spn):
    """Width = text for 2 decimals + arrow column only (no dead field)."""
    fm = spn.fontMetrics()
    sample = "8888.88"
    if hasattr(fm, "horizontalAdvance"):
        text_w = int(fm.horizontalAdvance(sample))
    else:
        text_w = int(fm.width(sample))
    # text + arrow column + border/chrome
    spn.setFixedWidth(text_w + _CLIP_SPIN_BTN + 6)


def _tune_clip_spin(spn):
    """Hug content: only digits + +/- . Free row space stays outside the control."""
    spn.setObjectName("arsysClipSpin")
    spn.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
    spn.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    spn.setDecimals(2)
    spn.setRange(0.0, 1.0e9)
    spn.setKeyboardTracking(False)
    spn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    spn.setStyleSheet(_clip_spin_css())
    line = spn.lineEdit()
    if line is not None:
        line.setMaxLength(10)
        line.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    _fit_clip_spin_width(spn)


def _theme_palette():
    """Force editable controls off the QGIS/system Base (often white)."""
    t = UI_THEME
    bg = QColor(t["bg"])
    base = QColor(t["btn"])
    ink = QColor(t["ink"])
    accent = QColor(t["accent"])
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, bg)
    pal.setColor(QPalette.ColorRole.WindowText, ink)
    pal.setColor(QPalette.ColorRole.Base, base)
    pal.setColor(QPalette.ColorRole.AlternateBase, bg)
    pal.setColor(QPalette.ColorRole.Text, ink)
    pal.setColor(QPalette.ColorRole.Button, base)
    pal.setColor(QPalette.ColorRole.ButtonText, ink)
    pal.setColor(QPalette.ColorRole.Highlight, accent)
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#fff8ee"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(t["disabled"]))
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        tip = tooltip_palette()
        pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(tip["bg"]))
        pal.setColor(QPalette.ColorRole.ToolTipText, QColor(tip["ink"]))
    return pal


class ToggleSwitch(QAbstractButton):
    """On/off switch visible on the dark plugin chrome.

    With a label: text on the left, track on the right.
    With empty text: compact track only (pair with an external QLabel).
    """

    TRACK_W = 42
    TRACK_H = 22

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setText(text)
        if str(text or "").strip():
            self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def sizeHint(self):
        fm = self.fontMetrics()
        label = str(self.text() or "")
        try:
            tw = fm.horizontalAdvance(label) if label else 0
        except AttributeError:
            tw = fm.width(label) if label else 0
        pad = 16 if label else 0
        return QSize(tw + self.TRACK_W + pad, max(28, self.TRACK_H + 6))

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = self.contentsRect()
        tw, th = self.TRACK_W, self.TRACK_H
        label = str(self.text() or "")
        if label:
            track = QRect(r.right() - tw, r.y() + (r.height() - th) // 2, tw, th)
            text_w = max(0, track.x() - r.x() - 10)
            t = UI_THEME
            p.setPen(QColor(t["ink"] if self.isEnabled() else t["disabled"]))
            p.drawText(
                QRect(r.x(), r.y(), text_w, r.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                label,
            )
        else:
            track = QRect(r.x(), r.y() + (r.height() - th) // 2, tw, th)
            t = UI_THEME
        on = self.isChecked()
        if on:
            p.setBrush(QBrush(QColor(t["accent"])))
            p.setPen(QPen(QColor(t["accent_border"]), 1))
        else:
            p.setBrush(QBrush(QColor(t["track_off"])))
            p.setPen(QPen(QColor(t["track_off_border"]), 1))
        p.drawRoundedRect(track, th / 2.0, th / 2.0)
        kd = th - 6
        kx = track.right() - 3 - kd if on else track.x() + 3
        ky = track.y() + 3
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(t["handle_fill"])))
        p.drawEllipse(kx, ky, kd, kd)


# Preferred attribute names for the compact Point info card (Lite-compatible).
POINT_INFO_SMALL_FIELDS = (
    "id",
    "ID2",
    "quadre",
    "numero",
    "material",
    "lliure1",
    "lliure2",
    "lliure3",
    "p1x",
    "p1y",
    "p1z",
)

# One-line caption in the Find hit list (Lite FIND_LIST_FIELDS).
FIND_LIST_FIELDS = ("id", "quadre", "numero", "material")


def _point_info_cell_text(value):
    if value is None:
        return "—"
    if isinstance(value, float):
        if math.isnan(value):
            return "—"
        if abs(value) >= 1000 or (abs(value) > 0 and abs(value) < 0.001):
            return "%.4g" % value
        text = ("%.4f" % value).rstrip("0").rstrip(".")
        return text or "0"
    text = str(value).strip()
    return text if text else "—"


def _point_info_escape(text):
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


class PointInfoCard(QFrame):
    """Floating attribute tip over the plot stage (Lite hover-card).

    Compact = one key/value column. Large = two field-pairs per row
    (aligned labels + values), no scrollbars.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("arsysPointInfo")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.hide()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(0)
        self._lab = QLabel(self)
        self._lab.setObjectName("arsysPiBody")
        self._lab.setTextFormat(Qt.TextFormat.RichText)
        self._lab.setWordWrap(False)
        self._lab.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._lab.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._lab)
        self._pairs = ()
        self._two_columns = False
        self._refit_summary = None
        self.apply_theme()

    def _tip_colors(self, variant="point"):
        # Refits: green glass + white text in both Dark and Light UI themes.
        if variant == "refit":
            return (
                "rgba(46, 125, 50, 0.78)",
                "#ffffff",
                "rgba(165, 214, 167, 0.95)",
                "#c8e6c9",
            )
        tip = tooltip_palette()
        ink = tip["ink"]
        muted = "#8a8178" if ink.lower().startswith("#fff") else "#6b645c"
        return tip["bg"], ink, tip["border"], muted

    def apply_theme(self, variant="point"):
        self._variant = variant if variant in ("point", "refit") else "point"
        bg, ink, border, _muted = self._tip_colors(self._variant)
        pal = QPalette(self.palette())
        # Palette roles need opaque QColor; sheet carries the translucent fill.
        pal_bg = QColor("#2e7d32") if self._variant == "refit" else QColor(bg)
        for role in (
            QPalette.ColorRole.Window,
            QPalette.ColorRole.Base,
            QPalette.ColorRole.Button,
            QPalette.ColorRole.ToolTipBase,
        ):
            pal.setColor(role, pal_bg)
        for role in (
            QPalette.ColorRole.WindowText,
            QPalette.ColorRole.Text,
            QPalette.ColorRole.ButtonText,
            QPalette.ColorRole.ToolTipText,
        ):
            pal.setColor(role, QColor(ink))
        self.setPalette(pal)
        self._lab.setPalette(pal)
        # Local sheet beats the dock-wide `QWidget { color/background }` rule.
        self.setStyleSheet(
            "QFrame#arsysPointInfo {"
            "  background-color:%(bg)s; color:%(ink)s;"
            "  border:1px solid %(border)s; border-radius:8px;"
            "}" % {"bg": bg, "ink": ink, "border": border}
        )
        self._lab.setStyleSheet(
            "QLabel#arsysPiBody {"
            "  background-color:transparent; color:%(ink)s; border:none;"
            "  font-size:12px; padding:0;"
            "}" % {"ink": ink}
        )
        if getattr(self, "_refit_summary", None):
            name, n_nodes, points_text = self._refit_summary
            self.set_refit_summary(name, n_nodes, points_text)
        elif self._pairs:
            self.set_rows(self._pairs, two_columns=self._two_columns)

    def clear(self):
        self._pairs = ()
        self._two_columns = False
        self._refit_summary = None
        self._lab.clear()
        self.hide()

    @staticmethod
    def _kv_cells(key, value, muted, ink, *, key_w=72, gap=10, after=0):
        """Label (right) + value (left), fixed key width so columns line up."""
        return (
            '<td style="color:%(muted)s;padding:4px %(gap)dpx 4px 0;'
            "text-align:right;vertical-align:top;white-space:nowrap;"
            'width:%(key_w)dpx;min-width:%(key_w)dpx;">%(key)s</td>'
            '<td style="color:%(ink)s;padding:4px %(after)dpx 4px 0;'
            'vertical-align:top;font-family:monospace;white-space:nowrap;">'
            "%(val)s</td>"
            % {
                "muted": muted,
                "ink": ink,
                "gap": gap,
                "after": after,
                "key_w": key_w,
                "key": _point_info_escape(key),
                "val": _point_info_escape(_point_info_cell_text(value)),
            }
        )

    def set_rows(self, pairs, two_columns=False):
        """``pairs``: iterable of ``(label, value)``.

        ``two_columns`` (Large): two aligned field-pairs per row.
        """
        self._pairs = tuple(pairs or ())
        self._two_columns = bool(two_columns) and len(self._pairs) > 1
        self._refit_summary = None
        _bg, ink, _border, muted = self._tip_colors(
            getattr(self, "_variant", "point")
        )
        self._lab.setWordWrap(False)
        # Key column width from longest label so all labels align.
        keys = [str(k) for k, _v in self._pairs if k]
        key_w = max(64, min(110, max((len(k) * 8 for k in keys), default=64)))
        rows = []
        if self._two_columns:
            items = list(self._pairs)
            if len(items) % 2:
                items.append(("", ""))
            for i in range(0, len(items), 2):
                k1, v1 = items[i]
                k2, v2 = items[i + 1]
                left = self._kv_cells(k1, v1, muted, ink, key_w=key_w, gap=8, after=18)
                if k2 == "" and v2 == "":
                    right = "<td></td><td></td>"
                else:
                    right = self._kv_cells(
                        k2, v2, muted, ink, key_w=key_w, gap=8, after=0
                    )
                rows.append("<tr>%s%s</tr>" % (left, right))
            max_w = 560
        else:
            for key, value in self._pairs:
                rows.append(
                    "<tr>%s</tr>"
                    % self._kv_cells(key, value, muted, ink, key_w=key_w, gap=8)
                )
            max_w = 320
        self._lab.setText(
            '<table cellspacing="0" cellpadding="0" style="background:transparent;'
            'color:%s;border-collapse:collapse;font-size:12px;line-height:1.35;">'
            "%s</table>" % (ink, "".join(rows))
        )
        self.setMaximumWidth(max_w)
        self.setMaximumHeight(16777215)
        self._lab.setMaximumWidth(max_w - 20)
        self._lab.adjustSize()
        self.adjustSize()

    @staticmethod
    def _refit_points_brackets(points_text):
        """File ``points`` cell → ``[x,y,z] [x,y,z] / …`` (branches keep ``/``)."""
        text = str(points_text or "").strip()
        if not text:
            return "—"
        branches = []
        for chunk in text.split("/"):
            chunk = chunk.strip()
            if not chunk:
                continue
            pts = []
            for tok in chunk.split(";"):
                tok = tok.strip()
                if tok:
                    pts.append("[%s]" % tok)
            if pts:
                branches.append(" ".join(pts))
        return " / ".join(branches) if branches else "—"

    def set_refit_summary(self, name, n_nodes, points_text):
        """Large-info pill for a whole remounting (not one vertex).

        Shows name, element count ``n``, and each vertex as ``[x,y,z]``.
        """
        self._pairs = ()
        self._two_columns = False
        self._refit_summary = (name, n_nodes, points_text)
        _bg, ink, _border, muted = self._tip_colors(
            getattr(self, "_variant", "refit")
        )
        title = _point_info_escape(_point_info_cell_text(name))
        n_txt = _point_info_escape(_point_info_cell_text(n_nodes))
        pts = _point_info_escape(self._refit_points_brackets(points_text))
        max_w = 420
        self._lab.setWordWrap(True)
        self._lab.setText(
            '<div style="color:%(ink)s;font-size:12px;line-height:1.4;">'
            '<div style="font-weight:700;font-size:13px;margin:0 0 6px 0;">'
            "%(title)s</div>"
            '<div style="color:%(muted)s;margin:0 0 6px 0;">'
            "n&nbsp;=&nbsp;"
            '<span style="color:%(ink)s;font-family:monospace;">%(n)s</span>'
            "</div>"
            '<div style="color:%(muted)s;margin:0 0 2px 0;">points</div>'
            '<div style="color:%(ink)s;font-family:monospace;font-size:11px;'
            'white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;">'
            "%(pts)s</div>"
            "</div>"
            % {
                "ink": ink,
                "muted": muted,
                "title": title,
                "n": n_txt,
                "pts": pts,
            }
        )
        self.setMaximumWidth(max_w)
        self.setMaximumHeight(16777215)
        self._lab.setMaximumWidth(max_w - 20)
        self._lab.adjustSize()
        self.adjustSize()

    def place_on(self, stage, local_x, local_y):
        if stage is None:
            return
        pad = 10
        self.adjustSize()
        w = max(self.width(), self.sizeHint().width())
        h = max(self.height(), self.sizeHint().height())
        self.resize(w, h)
        sw = max(1, stage.width())
        sh = max(1, stage.height())
        x = float(local_x) + 16.0
        y = float(local_y) + 16.0
        if x + w + pad > sw:
            x = float(local_x) - w - 16.0
        if y + h + pad > sh:
            y = float(local_y) - h - 16.0
        x = max(pad, min(x, sw - w - pad))
        y = max(pad, min(y, sh - h - pad))
        self.move(int(round(x)), int(round(y)))
        self.raise_()
        self.show()


class DensityScaleBar(QWidget):
    """Horizontal density scale: one label at each colour-class boundary."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._colors = []
        self._bounds = []
        self.setMinimumHeight(56)
        self.setMaximumHeight(64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip(
            L.html_tooltip(
                "**Density** colour scale. Each colour step is labelled with its value.",
            )
        )
        self.setStyleSheet(TOOLTIP_CSS)
        self.hide()

    def clear(self):
        self._colors = []
        self._bounds = []
        self.hide()
        self.update()

    def set_legend(self, legend):
        """legend is (vmin, vmax, colors, bounds) from density.heatmap_legend."""
        if not legend:
            self.clear()
            return
        if len(legend) >= 4:
            _vmin, _vmax, colors, bounds = legend[:4]
        else:
            _vmin, _vmax, colors = legend[:3]
            bounds = None
        if colors is None or len(colors) < 2:
            self.clear()
            return
        n = len(colors)
        if bounds is None or len(bounds) != n + 1:
            try:
                vmin = float(_vmin)
                vmax = float(_vmax)
            except (TypeError, ValueError):
                self.clear()
                return
            if not (math.isfinite(vmin) and math.isfinite(vmax)) or vmax <= vmin:
                self.clear()
                return
            bounds = D._equal_bounds(vmin, vmax, n)
        clean = []
        for b in bounds:
            try:
                bv = float(b)
            except (TypeError, ValueError):
                self.clear()
                return
            if not math.isfinite(bv):
                self.clear()
                return
            clean.append(bv)
        self._colors = list(colors)
        self._bounds = clean
        self.show()
        self.update()

    def paintEvent(self, _event):
        if len(self._colors) < 2 or len(self._bounds) != len(self._colors) + 1:
            return
        t = UI_THEME
        ink = QColor(t["ink"])
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        r = self.contentsRect().adjusted(4, 4, -4, -2)
        lab_h = 18
        gap = 3
        bar_h = 14
        if r.height() < bar_h + gap + lab_h:
            bar_h = max(8, r.height() - gap - lab_h)
        bar = QRect(r.x(), r.y(), r.width(), bar_h)
        n = len(self._colors)
        sw = bar.width() / float(max(n, 1))
        p.setPen(Qt.PenStyle.NoPen)
        for i, c in enumerate(self._colors):
            x0 = bar.x() + int(round(i * sw))
            x1 = bar.x() + int(round((i + 1) * sw))
            col = QColor(c)
            col.setAlpha(255)
            p.setBrush(QBrush(col))
            p.drawRect(x0, bar.y(), max(1, x1 - x0), bar.height())
        p.setPen(QPen(ink, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(bar)
        font = QFont(self.font())
        font.setPixelSize(10 if n <= 8 else 9)
        p.setFont(font)
        p.setPen(ink)
        y_lab = bar.bottom() + gap
        for i, val in enumerate(self._bounds):
            lab = D._legend_fmt(val)
            if not lab:
                continue
            cx = bar.x() + int(round(i * sw))
            if i == 0:
                align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                rect = QRect(cx, y_lab, max(36, int(sw)), lab_h)
            elif i == n:
                align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                rect = QRect(cx - max(36, int(sw)), y_lab, max(36, int(sw)), lab_h)
            else:
                align = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
                half = max(20, int(sw))
                rect = QRect(cx - half, y_lab, half * 2, lab_h)
            p.drawText(rect, align, lab)


def _themed_icon(filename, ink, size=14):
    """SVG icon with cream strokes remapped to the theme ink colour."""
    path = os.path.join(ICONS_DIR, filename)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except OSError:
        return QIcon(path)
    ink = str(ink or "#fff5e6")
    raw = raw.replace("#fff5e6", ink).replace("#FFF5E6", ink)
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    rendered = False
    with suppress(Exception):
        from qgis.PyQt.QtSvg import QSvgRenderer

        renderer = QSvgRenderer(QByteArray(raw.encode("utf-8")))
        if renderer.isValid():
            p = QPainter(pm)
            renderer.render(p)
            p.end()
            rendered = True
    if not rendered:
        return QIcon(path)
    return QIcon(pm)


def _pane_icon_btn_css(light):
    """Zoom / Export: black edge in light mode so they stay visible."""
    # Local button sheets must include QToolTip or tips become unreadable.
    if light:
        return (
            "QPushButton { background:#ffffff; border:1px solid #000000;"
            "  border-radius:4px; padding:0; }"
            "QPushButton:hover { background:#f0f0f0; }"
            "QPushButton:disabled { background:#f5f5f5; border-color:#666666; }"
            + TOOLTIP_CSS
        )
    t = UI_THEME
    return (
        "QPushButton { background:%(btn)s; border:1px solid %(btn_border)s;"
        "  border-radius:4px; padding:0; }"
        "QPushButton:hover { background:%(btn_hover)s; }"
        "QPushButton:disabled { background:%(btn)s; border-color:%(btn_border)s; }"
        + TOOLTIP_CSS
    ) % t


def _icon_button(filename, tooltip):
    btn = QPushButton()
    btn._arsys_icon = filename
    btn.setIcon(_themed_icon(filename, UI_THEME.get("ink", "#fff5e6"), 14))
    btn.setIconSize(QSize(14, 14))
    btn.setFixedSize(24, 22)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setToolTip(L.html_tooltip(tooltip))
    btn.setStyleSheet(_pane_icon_btn_css(UI_THEME.get("name") == "light"))
    return btn


def _source_icon_button(filename, tooltip, height):
    """Icon-only source action; tooltip carries the full name.

    SVGs are authored in cream (#fff5e6) for dark chrome. Remap that ink
    through ``_themed_icon`` so light mode gets dark strokes (same as Zoom /
    Export). Terracotta accents stay.
    """
    btn = QPushButton()
    btn._arsys_icon = filename
    # Larger than pane chrome icons (14): Load Data is the primary entry.
    icon = max(18, min(22, int(height) - 4))
    ink = UI_THEME.get("ink", "#fff5e6")
    btn.setIcon(_themed_icon(filename, ink, icon))
    btn.setIconSize(QSize(icon, icon))
    btn.setFixedHeight(int(height))
    btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setToolTip(L.html_tooltip(tooltip))
    btn.setStyleSheet(compact_btn_css())
    btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    return btn


def _suggest_export(title, ext="png"):
    base = title.split("·")[0].strip().replace(" ", "_")
    keep = []
    for ch in base:
        keep.append(ch if ch.isalnum() or ch in "-_" else "_")
    name = "".join(keep).strip("_") or "view"
    ext = str(ext or "png").lstrip(".").lower() or "png"
    return "%s.%s" % (name, ext)


def _suggest_png(title):
    return _suggest_export(title, "png")


def _mouse_x(event):
    if hasattr(event, "position"):
        return event.position().x()
    return event.pos().x()


class DualRangeBar(QWidget):
    """One track, two handles (min / max), Lite-style XYZ filter."""

    PAD = 8

    def __init__(self, callback):
        super().__init__()
        self._cb = callback
        self._a = 0
        self._b = 1000
        self._drag = None
        self.setMinimumHeight(22)
        self.setMinimumWidth(80)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def span(self):
        return self._a, self._b

    def set_span(self, a, b):
        self._a = max(0, min(1000, int(a)))
        self._b = max(self._a, min(1000, int(b)))
        self.update()

    def _t_to_x(self, t):
        w = max(self.width() - 2 * self.PAD, 1)
        return self.PAD + (t / 1000.0) * w

    def _x_to_t(self, x):
        w = max(self.width() - 2 * self.PAD, 1)
        t = (float(x) - self.PAD) / w * 1000.0
        return max(0, min(1000, int(round(t))))

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cy = self.height() // 2
        x0 = self.PAD
        x1 = self.width() - self.PAD
        gy = cy - 3
        t = UI_THEME
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t["groove"]))
        p.drawRoundedRect(QRect(x0, gy, max(x1 - x0, 1), 6), 3, 3)
        xa = int(round(self._t_to_x(self._a)))
        xb = int(round(self._t_to_x(self._b)))
        p.setBrush(QColor(t["accent"]))
        p.drawRoundedRect(QRect(xa, gy, max(xb - xa, 2), 6), 3, 3)
        p.setPen(QPen(QColor(t["handle_rim"]), 1))
        p.setBrush(QColor(t["handle_fill"]))
        p.drawEllipse(QPoint(xa, cy), 6, 6)
        p.drawEllipse(QPoint(xb, cy), 6, 6)

    def mousePressEvent(self, event):
        x = _mouse_x(event)
        xa = self._t_to_x(self._a)
        xb = self._t_to_x(self._b)
        self._drag = "a" if abs(x - xa) <= abs(x - xb) else "b"
        self._move(x)

    def mouseMoveEvent(self, event):
        if self._drag:
            self._move(_mouse_x(event))

    def mouseReleaseEvent(self, _event):
        self._drag = None

    def _move(self, x):
        t = self._x_to_t(x)
        if self._drag == "a":
            self._a = min(t, self._b)
        elif self._drag == "b":
            self._b = max(t, self._a)
        self.update()
        self._cb()


class RangeSliders(QWidget):
    def __init__(self, axis, callback):
        super().__init__()
        self.axis = axis
        self._cb = callback
        self._lo = 0.0
        self._hi = 1.0
        self._block = False
        self._axis_lab = QLabel(axis.upper())
        self._axis_lab.setFixedWidth(16)
        self.v0 = QLabel("—")
        self.v1 = QLabel("—")
        self.v0.setMinimumWidth(64)
        self.v1.setMinimumWidth(64)
        self.bar = DualRangeBar(self._changed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(self._axis_lab)
        row.addWidget(self.v0)
        row.addWidget(self.bar, 1)
        row.addWidget(self.v1)
        self.apply_theme()
        self.setToolTip(
            L.html_tooltip(
                "Keep objects on **%s** in this range." % axis.upper(),
                "Unit: **metres (m)**, layer coordinates.",
            )
        )

    def apply_theme(self):
        ink = UI_THEME["ink"]
        self.setStyleSheet(TOOLTIP_CSS)
        self._axis_lab.setStyleSheet("color:%s;font-weight:700;" % ink)
        self.v0.setStyleSheet("color:%s;" % ink)
        self.v1.setStyleSheet("color:%s;" % ink)
        self.bar.update()

    def set_bounds(self, lo, hi):
        self._block = True
        self._lo, self._hi = float(lo), float(hi)
        self.bar.set_span(0, 1000)
        self._block = False
        self._sync_labels()

    def values(self):
        t0, t1 = self.bar.span()
        span = self._hi - self._lo
        a = self._lo + (t0 / 1000.0) * span
        b = self._lo + (t1 / 1000.0) * span
        return (a, b) if a <= b else (b, a)

    def set_values(self, a, b, notify=False):
        """Set the active filter window within the current full bounds."""
        span = self._hi - self._lo
        if span <= 0:
            return
        a = max(self._lo, min(self._hi, float(a)))
        b = max(self._lo, min(self._hi, float(b)))
        if a > b:
            a, b = b, a
        t0 = int(round((a - self._lo) / span * 1000.0))
        t1 = int(round((b - self._lo) / span * 1000.0))
        t0 = max(0, min(1000, t0))
        t1 = max(0, min(1000, t1))
        self._block = True
        self.bar.set_span(t0, t1)
        self._block = False
        self._sync_labels()
        if notify:
            self._cb()

    def reset(self, notify=True):
        self._block = True
        self.bar.set_span(0, 1000)
        self._block = False
        self._sync_labels()
        if notify:
            self._cb()

    def _changed(self):
        self._sync_labels()
        if not self._block:
            self._cb()

    def _sync_labels(self):
        a, b = self.values()
        self.v0.setText("%.3f m" % a)
        self.v1.setText("%.3f m" % b)


class PlotCanvas(QgsMapCanvas):
    """Wheel-zoom around the axis-frame centre; fit keeps the cloud in that frame."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._data_ext = None
        self._user_view = False
        self._fitting = False
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.timeout.connect(self._refit_if_needed)
        self.extentsChanged.connect(self._on_extents)
        self._pan_last = None
        if hasattr(self, "setLabelsVisible"):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self.setLabelsVisible(True)
        nothing = getattr(QgsMapCanvas, "WheelNothing", None)
        if nothing is not None and hasattr(self, "setWheelAction"):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self.setWheelAction(nothing)

    def fit_data_extent(self, ext):
        if ext is None or ext.isEmpty():
            return
        # Expand planar sides to whole metres so every excavation square is 1 m.
        overlay = getattr(self, "_overlay", None)
        if overlay is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                x0, x1, y0, y1 = snap_world_rect(
                    ext.xMinimum(),
                    ext.xMaximum(),
                    ext.yMinimum(),
                    ext.yMaximum(),
                    overlay.h_axis,
                    overlay.v_axis,
                )
                ext = QgsRectangle(x0, y0, x1, y1)
        self._data_ext = QgsRectangle(ext)
        self._user_view = False
        # setExtent/refresh can emit extentsChanged after _fitting clears and
        # would flip _user_view back without undoing the zoom — block it.
        blocked = False
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.blockSignals(True)
            blocked = True
        try:
            self._apply_fit()
        finally:
            if blocked:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self.blockSignals(False)
            self._user_view = False
        overlay = getattr(self, "_overlay", None)
        if overlay is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                overlay.update()

    def _on_extents(self):
        if self._fitting:
            return
        self._user_view = True

    def _refit_if_needed(self):
        if not self._user_view and self._data_ext is not None:
            self._apply_fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._user_view and self._data_ext is not None:
            self._resize_timer.start(40)

    def _axis_frame_px(self):
        overlay = getattr(self, "_overlay", None)
        if overlay is not None and hasattr(overlay, "pads"):
            pad_l, pad_r, pad_t, pad_b = overlay.pads()
        else:
            pad_l, pad_r, pad_t, pad_b = PAD_L, PAD_R, PAD_T, PAD_B
        w = max(self.width(), 1)
        h = max(self.height(), 1)
        inner_w = max(w - pad_l - pad_r, 1)
        inner_h = max(h - pad_t - pad_b, 1)
        return pad_l + inner_w / 2.0, pad_t + inner_h / 2.0, w, h, inner_w, inner_h

    def zoom_by_wheel(self, delta):
        """Scale around the axis-frame centre. Axes stay pinned to the pane."""
        if not delta:
            return
        steps = max(-3.0, min(3.0, float(delta) / 120.0))
        factor = 0.88**steps
        ext = QgsRectangle(self.extent())
        if ext.isEmpty():
            return
        icx, icy, w, h, inner_w, inner_h = self._axis_frame_px()
        try:
            mupp = float(self.mapUnitsPerPixel())
        except Exception:
            mupp = 0.0
        if mupp <= 0:
            mupp = ext.width() / float(max(w, 1))
        new_mupp = mupp * factor
        if self._data_ext is not None and not self._data_ext.isEmpty():
            ref = max(
                self._data_ext.width() / float(inner_w),
                self._data_ext.height() / float(inner_h),
                1e-9,
            )
            new_mupp = max(ref * 0.04, min(ref * 25.0, new_mupp))
        else:
            new_mupp = max(1e-6, min(1.0e4, new_mupp))
        factor = new_mupp / mupp if mupp > 0 else factor
        xform = self.getCoordinateTransform()
        if xform is None:
            return
        anchor = xform.toMapCoordinates(int(round(icx)), int(round(icy)))
        self._user_view = True
        self._fitting = True
        try:
            center = QgsPointXY(anchor.x(), anchor.y())
            if hasattr(self, "zoomByFactor"):
                self.zoomByFactor(factor, center)
            else:
                self.setExtent(
                    QgsRectangle(
                        anchor.x() - icx * new_mupp,
                        anchor.y() - (h - icy) * new_mupp,
                        anchor.x() + (w - icx) * new_mupp,
                        anchor.y() + icy * new_mupp,
                    )
                )
            xform2 = self.getCoordinateTransform()
            if xform2 is not None:
                now = xform2.toMapCoordinates(int(round(icx)), int(round(icy)))
                dx = now.x() - anchor.x()
                dy = now.y() - anchor.y()
                if abs(dx) > 1e-9 or abs(dy) > 1e-9:
                    cur = QgsRectangle(self.extent())
                    self.setExtent(
                        QgsRectangle(
                            cur.xMinimum() - dx,
                            cur.yMinimum() - dy,
                            cur.xMaximum() - dx,
                            cur.yMaximum() - dy,
                        )
                    )
            self.refresh()
        finally:
            self._fitting = False

    def pan_start(self, x, y):
        self._pan_last = (float(x), float(y))
        self._pan_origin = (float(x), float(y))
        self._pan_dragged = False
        self._user_view = True

    def pan_move(self, x, y):
        if self._pan_last is None:
            return
        dx = float(x) - self._pan_last[0]
        dy = float(y) - self._pan_last[1]
        self._pan_last = (float(x), float(y))
        origin = getattr(self, "_pan_origin", None)
        if origin is not None:
            ox = float(x) - origin[0]
            oy = float(y) - origin[1]
            if (ox * ox + oy * oy) >= 16.0:  # ≥4 px → real pan, not a click
                self._pan_dragged = True
        self._pan_by(dx, dy)

    def pan_end(self):
        dragged = bool(getattr(self, "_pan_dragged", False))
        self._pan_last = None
        self._pan_origin = None
        self._pan_dragged = False
        return dragged

    def _pan_by(self, dx, dy):
        if dx == 0 and dy == 0:
            return
        try:
            mupp = float(self.mapUnitsPerPixel())
        except Exception:
            mupp = 0.0
        if mupp <= 0:
            return
        ext = QgsRectangle(self.extent())
        if ext.isEmpty():
            return
        self._fitting = True
        try:
            self.setExtent(
                QgsRectangle(
                    ext.xMinimum() - dx * mupp,
                    ext.yMinimum() + dy * mupp,
                    ext.xMaximum() - dx * mupp,
                    ext.yMaximum() + dy * mupp,
                )
            )
            self.refresh()
        finally:
            self._fitting = False

    def _apply_fit(self):
        # Keep _data_ext as the tight content footprint (axis ticks). Only the
        # visible canvas extent may grow for letterboxing.
        content = QgsRectangle(self._data_ext)
        data = QgsRectangle(content)
        overlay = getattr(self, "_overlay", None)
        if data.width() <= 0 or data.height() <= 0:
            data.grow(0.5)
        w = self.width()
        h = self.height()
        if overlay is not None and hasattr(overlay, "pads"):
            pad_l, pad_r, pad_t, pad_b = overlay.pads()
        else:
            pad_l, pad_r, pad_t, pad_b = PAD_L, PAD_R, PAD_T, PAD_B
        inner_w = w - pad_l - pad_r
        inner_h = h - pad_t - pad_b
        # Section panes: pad the *view* on the short axis (thin Z on LONG, or
        # narrow plan span on TRANS ≈ profile Wide). Axis ticks still use the
        # tight _data_ext from the overlay.
        v_axis = getattr(overlay, "v_axis", None) if overlay is not None else None
        if (
            v_axis == "z"
            and inner_w >= 20
            and inner_h >= 20
            and data.width() > 1e-9
            and data.height() > 1e-9
        ):
            aspect = float(inner_h) / float(inner_w)
            dw = float(data.width())
            dh = float(data.height())
            min_h = max(dh, dw * aspect * 0.45, 0.5)
            min_w = max(dw, dh / aspect * 0.45, 0.5)
            cx = data.center().x()
            cy = data.center().y()
            x0, x1 = data.xMinimum(), data.xMaximum()
            y0, y1 = data.yMinimum(), data.yMaximum()
            if dh + 1e-12 < min_h:
                y0, y1 = cy - min_h * 0.5, cy + min_h * 0.5
            if dw + 1e-12 < min_w:
                x0, x1 = cx - min_w * 0.5, cx + min_w * 0.5
            data = QgsRectangle(x0, y0, x1, y1)
        self._fitting = True
        try:
            if inner_w < 20 or inner_h < 20:
                self.setExtent(data)
            else:
                mupp = max(
                    data.width() / float(inner_w),
                    data.height() / float(inner_h),
                    1e-9,
                )
                full_w = mupp * w
                full_h = mupp * h
                dc = data.center()
                icx = pad_l + inner_w / 2.0
                icy = pad_t + inner_h / 2.0
                mcx = dc.x() - (icx - w / 2.0) * mupp
                mcy = dc.y() + (icy - h / 2.0) * mupp
                rect = QgsRectangle(
                    mcx - full_w / 2.0,
                    mcy - full_h / 2.0,
                    mcx + full_w / 2.0,
                    mcy + full_h / 2.0,
                )
                try:
                    self.setExtent(rect, False)
                except TypeError:
                    self.setExtent(rect)
            self.refresh()
        finally:
            self._fitting = False
            self._user_view = False

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta == 0:
            delta = event.pixelDelta().y()
        if delta:
            self.zoom_by_wheel(delta)
        event.accept()


class PlotPane(QWidget):
    def __init__(self, title, h_axis, v_axis, h_label, v_label, on_zoom=None):
        super().__init__()
        self.title = title
        self.h_axis = h_axis
        self.v_axis = v_axis
        self.h_label = h_label
        self.v_label = v_label
        # Stable pane identity (Profile may temporarily change h_axis on LONG).
        if h_axis == "x" and v_axis == "y":
            self.pane_role = "plan"
        elif v_axis == "z" and h_axis == "y":
            self.pane_role = "trans"
        elif v_axis == "z":
            self.pane_role = "long"
        else:
            self.pane_role = None
        self._on_zoom = on_zoom
        # Mosaic 2×2: compete equally with Resources (no Preferred width bias).
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        self.setMinimumSize(0, 0)
        self.canvas = PlotCanvas(self)
        self.canvas.enableAntiAliasing(True)
        # Soft floor so empty panes stay usable; grid stretch still owns proportions.
        self.canvas.setMinimumHeight(80)
        self.wrap = QWidget()
        stack = QGridLayout(self.wrap)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(0)
        stack.addWidget(self.canvas, 0, 0)
        self.overlay = AxesGridOverlay(
            self.canvas, h_axis, v_axis, h_label, v_label, self.wrap
        )
        self.canvas._overlay = self.overlay
        stack.addWidget(self.overlay, 0, 0)
        self._title_lab = QLabel(title)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(4)
        head.addWidget(self._title_lab, 0)
        head.addStretch(1)
        # Profile pick cue (Plan only; dock shows/hides + blinks).
        self._cue_lab = QLabel("")
        self._cue_lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cue_lab.setVisible(False)
        self._cue_lab.setStyleSheet(
            "color:#ff2a2a; font-weight:700; font-size:12px;"
            " letter-spacing:0.04em; background:transparent; border:none;"
        )
        head.addWidget(self._cue_lab, 0)
        head.addStretch(1)
        self.btn_export = _icon_button(
            "export.svg",
            "Export **PNG / SVG** at true paper scale (1∶N).",
        )
        self.btn_export.setEnabled(False)
        self.btn_export.clicked.connect(self.export_image)
        head.addWidget(self.btn_export)
        self.btn_fit = _icon_button(
            "fit.svg",
            "**Fit** the view to the data frame (after zoom or pan).",
        )
        self.btn_fit.setEnabled(False)
        self.btn_fit.clicked.connect(self._fit_view)
        head.addWidget(self.btn_fit)
        self.btn_zoom = _icon_button(
            "zoom.svg",
            "**Zoom** this view. Wheel, drag, Esc closes.",
        )
        self.btn_zoom.setEnabled(False)
        self.btn_zoom.clicked.connect(self._emit_zoom)
        if on_zoom is None:
            # Zoom window: title is on the OS window chrome only.
            self._title_lab.hide()
            self.btn_export.hide()
            self.btn_fit.hide()
            self.btn_zoom.hide()
        head.addWidget(self.btn_zoom)
        box = QVBoxLayout(self)
        box.setContentsMargins(6, 4, 6, 6)
        box.setSpacing(2)
        if on_zoom is not None:
            box.addLayout(head)
        box.addWidget(self.wrap, 1)
        self.apply_theme()

    def apply_theme(self):
        t = UI_THEME
        light = t.get("name") == "light"
        ink = t.get("ink", "#1a1816" if light else "#fff5e6")
        self.canvas.setCanvasColor(QColor(t["canvas"]))
        self._title_lab.setStyleSheet(
            "color:%s;font-size:11px;letter-spacing:0.04em;" % t["muted"]
        )
        self.setStyleSheet("background:%s; %s" % (t["panel"], TOOLTIP_CSS))
        css = _pane_icon_btn_css(light)
        for btn in (
            getattr(self, "btn_export", None),
            getattr(self, "btn_fit", None),
            getattr(self, "btn_zoom", None),
        ):
            if btn is None:
                continue
            btn.setStyleSheet(css)
            name = getattr(btn, "_arsys_icon", None)
            if name:
                btn.setIcon(_themed_icon(name, ink, 14))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.overlay.update()
        self.canvas.refresh()

    def _emit_zoom(self):
        if self._on_zoom:
            self._on_zoom(self)

    def _fit_view(self):
        """Re-frame to the current data extent (quick fit after zoom/pan)."""
        # Profile LONG/TRANS use U/V metres — never reuse a stale site XZ/YZ frame.
        dock = self._find_dock()
        profile_uv = bool(
            dock is not None
            and callable(getattr(dock, "_profile_is_ready", None))
            and dock._profile_is_ready()
            and self
            in (
                getattr(dock, "longp", None),
                getattr(dock, "transp", None),
            )
        )
        ext = None if profile_uv else getattr(self.canvas, "_data_ext", None)
        if ext is None or ext.isEmpty():
            fit_from = None
            if dock is not None and hasattr(dock, "_pane_fit_layers"):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    fit_from = dock._pane_fit_layers(self)
            srcs = fit_from if fit_from else (self.canvas.layers() or [])
            ext = L.padded_data_extent(srcs)
        if ext is None or ext.isEmpty():
            ext = L.union_extent(self.canvas.layers() or [])
        if ext is not None and not ext.isEmpty():
            self.canvas.fit_data_extent(ext)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self.overlay.update()

    def export_image(self):
        if self.wrap.width() < 20 or self.wrap.height() < 20:
            QMessageBox.warning(self, "Export", "The view is too small to export.")
            return
        layer_name = ""
        layers = self.canvas.layers()
        if layers:
            layer_name = layers[0].name()
        dock = self._find_dock()
        density_on = bool(dock is not None and getattr(dock, "density_on", False))
        data_w_m = data_h_m = 0.0
        world = self._export_world_rect()
        if world is not None:
            data_w_m = max(0.0, float(world[1] - world[0]))
            data_h_m = max(0.0, float(world[3] - world[2]))
        reserve_legend = False
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            reserve_legend = bool(self.overlay._legend_blocks())
        dlg = E.ExportImageDialog(
            self,
            title=self.title,
            subtitle=layer_name,
            bg=QColor("#ffffff"),
            label_size_pt=E.DEFAULT_LEVEL_LABEL_PT,
            density_on=density_on,
            data_w_m=data_w_m,
            data_h_m=data_h_m,
            theme=UI_THEME,
            reserve_legend=reserve_legend,
        )
        exec_fn = getattr(dlg, "exec", None) or dlg.exec_
        if exec_fn() != dlg.Accepted:
            return
        opts = dlg.values()
        fmt = str(opts.get("format") or "png").lower()
        if fmt == "svg":
            path, _flt = QFileDialog.getSaveFileName(
                self,
                "Export SVG",
                _suggest_export(opts["title"] or self.title, "svg"),
                "SVG (*.svg)",
            )
            if not path:
                return
            if not path.lower().endswith(".svg"):
                path += ".svg"
            ok = self._render_export_svg(opts, path)
        else:
            path, _flt = QFileDialog.getSaveFileName(
                self,
                "Export PNG",
                _suggest_export(opts["title"] or self.title, "png"),
                "PNG (*.png)",
            )
            if not path:
                return
            if not path.lower().endswith(".png"):
                path += ".png"
            img = self._render_export(opts)
            ok = bool(img is not None and not img.isNull() and img.save(path, "PNG"))
        if not ok:
            QMessageBox.warning(self, "Export", "Could not write %s" % path)
            return
        win = self.window()
        iface = getattr(win, "iface", None)
        if iface is None and win is not None:
            iface = getattr(win.parent(), "iface", None) if win.parent() else None
        if iface is not None:
            iface.messageBar().pushInfo(
                "ARSYSplotQGIS", "Saved %s" % os.path.basename(path)
            )

    def _export_world_rect(self):
        """World box of the labelled plot (data hug), not the letterboxed pane."""
        overlay = self.overlay
        canvas = self.canvas
        data = overlay._data_rect() if overlay is not None else None
        h_axis = getattr(overlay, "h_axis", "x")
        v_axis = getattr(overlay, "v_axis", "y")
        if data is not None and not data.isEmpty():
            return snap_world_rect(
                data.xMinimum(),
                data.xMaximum(),
                data.yMinimum(),
                data.yMaximum(),
                h_axis,
                v_axis,
            )
        xform = canvas.getCoordinateTransform()
        if overlay is not None and xform is not None:
            frame = overlay._plot_frame(xform, overlay.width(), overlay.height())
            if frame is not None:
                # Prefer whole-metre tick bounds when present (12-tuple).
                if len(frame) >= 12:
                    return frame[8], frame[9], frame[10], frame[11]
                _l, _r, _t, _b, xmin, xmax, ymin, ymax = frame[:8]
                return xmin, xmax, ymin, ymax
        ext = canvas.extent()
        if ext is None or ext.isEmpty():
            return None
        return ext.xMinimum(), ext.xMaximum(), ext.yMinimum(), ext.yMaximum()

    def _find_dock(self):
        """Walk parents to the workspace (main pane or zoom window)."""
        w = self
        while w is not None:
            if hasattr(w, "build_paper_density") and hasattr(w, "_pane_draw_layers"):
                return w
            w = w.parent()
        return None

    def _export_layout(self, opts):
        """Paper geometry at true 1∶N (Lite parity). Returns None if no world."""
        # Sheet is always white; optional colour fills the data frame only.
        paper_bg = QColor(PAPER_BG)
        use_bg = bool(opts.get("use_background", False))
        plot_bg = QColor(opts.get("bg") or PAPER_BG)
        if not plot_bg.isValid():
            plot_bg = QColor(PAPER_BG)
        if not use_bg:
            plot_bg = QColor(PAPER_BG)
        dpi = max(72, int(opts.get("dpi") or 300))
        world = self._export_world_rect()
        if world is None:
            return None
        xmin, xmax, ymin, ymax = world
        data_w = max(xmax - xmin, 1e-6)
        data_h = max(ymax - ymin, 1e-6)
        title = (opts.get("title") or "").strip()
        subtitle = (opts.get("subtitle") or "").strip()
        try:
            label_pt = int(opts.get("label_size_pt", E.DEFAULT_LEVEL_LABEL_PT))
        except (TypeError, ValueError):
            label_pt = E.DEFAULT_LEVEL_LABEL_PT
        label_pt = max(6, min(36, label_pt))
        # Paper chrome is always dark-on-white (independent of plot fill).
        ink = QColor(PAPER_INK)

        dock = self._find_dock()
        legend_blocks = []
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            # for_paper: Black→one black "Refit" swatch (not per-name colours).
            legend_blocks = list(
                self.overlay._legend_blocks(for_paper=True) or []
            )
        want_legend = bool(opts.get("show_legend", True))
        show_groups = bool(legend_blocks) and want_legend
        # Flatten for callers that still expect a single item list.
        groups = []
        group_field = "Legend"
        for heading, items in legend_blocks:
            groups.extend(items)
            if len(legend_blocks) == 1:
                group_field = heading
        want_colorbar = bool(
            dock is not None
            and dock.density_on
            and dock.density_mode in ("heatmap", "both")
        )

        paper_w_mm, paper_h_mm = E.paper_size_mm(
            opts.get("paper") or "A4",
            opts.get("orientation") or "landscape",
        )
        # Lite layoutPlot margins (shared via E.plot_avail_mm).
        margin = E.LAYOUT_MARGIN
        pad_b = E.LAYOUT_AXIS_LABEL + E.LAYOUT_TICK_PAD + E.LAYOUT_SCALE_BAR_H
        side_gap_mm = E.LAYOUT_LEGEND_GAP

        # First pass: full width (legend place decided after the drawing size).
        side_reserve = 0.0
        if want_colorbar:
            side_reserve += 26.0 + max(0.0, 18.0 - side_gap_mm)

        avail_w, avail_h, lay = E.plot_avail_mm(
            paper_w_mm,
            paper_h_mm,
            title,
            subtitle,
            side_reserve_mm=side_reserve,
        )
        scale_n = E.resolve_scale_n(
            opts.get("scale_mode") or "auto",
            opts.get("scale_n") or E.DEFAULT_SCALE_N,
            data_w,
            data_h,
            avail_w,
            avail_h,
        )
        mm_per_m = 1000.0 / float(scale_n)
        drawn_w = data_w * mm_per_m
        drawn_h = data_h * mm_per_m
        # True map scale: data frame size on paper (may exceed avail → clip).
        inner_w_mm = drawn_w
        inner_h_mm = drawn_h

        plot_w = max(1, int(round(E.mm_to_px(inner_w_mm, dpi))))
        plot_h = max(1, int(round(E.mm_to_px(inner_h_mm, dpi))))
        legend_plan = None
        if show_groups:
            legend_plan = paper_legend_plan(
                groups,
                group_field,
                plot_h,
                plot_w,
                dpi,
                drawn_w_mm=drawn_w,
                drawn_h_mm=drawn_h,
                avail_w_mm=avail_w,
                avail_h_mm=avail_h,
                paper_w_mm=paper_w_mm,
                paper_h_mm=paper_h_mm,
                blocks=legend_blocks,
            )
        extra_r = 0.0
        extra_b = 0.0
        if want_colorbar:
            extra_r += 26.0
        if legend_plan and legend_plan.get("place") == "side":
            extra_r += paper_legend_side_width_mm(legend_plan, dpi)
            if want_colorbar:
                extra_r += 3.0
        elif legend_plan and legend_plan.get("place") == "below":
            extra_b += paper_legend_below_height_mm(legend_plan, dpi)
        if want_colorbar or (legend_plan and legend_plan.get("place") == "side"):
            extra_r += max(side_gap_mm, 6.0)

        # Recompute available area with legend reservation, then re-center.
        avail_w, avail_h, lay = E.plot_avail_mm(
            paper_w_mm,
            paper_h_mm,
            title,
            subtitle,
            side_reserve_mm=extra_r,
            below_reserve_mm=extra_b,
        )
        # Re-resolve scale if auto (legend ate space).
        if str(opts.get("scale_mode") or "auto").lower() != "custom":
            scale_n = E.resolve_scale_n(
                "auto",
                E.DEFAULT_SCALE_N,
                data_w,
                data_h,
                avail_w,
                avail_h,
            )
            mm_per_m = 1000.0 / float(scale_n)
            drawn_w = data_w * mm_per_m
            drawn_h = data_h * mm_per_m
            inner_w_mm = drawn_w
            inner_h_mm = drawn_h
            plot_w = max(1, int(round(E.mm_to_px(inner_w_mm, dpi))))
            plot_h = max(1, int(round(E.mm_to_px(inner_h_mm, dpi))))
            if show_groups:
                legend_plan = paper_legend_plan(
                    groups,
                    group_field,
                    plot_h,
                    plot_w,
                    dpi,
                    prefer_place=(legend_plan.get("place") if legend_plan else None),
                    drawn_w_mm=drawn_w,
                    drawn_h_mm=drawn_h,
                    avail_w_mm=avail_w,
                    avail_h_mm=avail_h,
                    paper_w_mm=paper_w_mm,
                    paper_h_mm=paper_h_mm,
                    blocks=legend_blocks,
                )

        # Origin of the plot frame on the paper (centred in remaining area).
        free_w = max(0.0, avail_w - inner_w_mm)
        free_h = max(0.0, avail_h - inner_h_mm)
        left_mm = lay["left"] + free_w * 0.5
        top_mm = lay["top"] + free_h * 0.5
        left = int(round(E.mm_to_px(left_mm, dpi)))
        top = int(round(E.mm_to_px(top_mm, dpi)))
        right = left + plot_w
        bottom = top + plot_h
        out_w = max(1, int(round(E.mm_to_px(paper_w_mm, dpi))))
        out_h = max(1, int(round(E.mm_to_px(paper_h_mm, dpi))))

        return {
            "paper_bg": paper_bg,
            "plot_bg": plot_bg,
            "dpi": dpi,
            "ink": ink,
            "title": title,
            "subtitle": subtitle,
            "label_pt": label_pt,
            "margin": margin,
            "pad_b": pad_b,
            "side_gap_mm": side_gap_mm,
            "xmin": xmin,
            "xmax": xmax,
            "ymin": ymin,
            "ymax": ymax,
            "plot_w": plot_w,
            "plot_h": plot_h,
            "left": left,
            "top": top,
            "right": right,
            "bottom": bottom,
            "out_w": out_w,
            "out_h": out_h,
            "dock": dock,
            "groups": groups,
            "group_field": group_field,
            "show_groups": show_groups,
            "legend_plan": legend_plan,
            "scale_n": int(scale_n),
        }

    def _paint_export(self, painter, layout, opts):
        """Paint a prepared export layout onto ``painter`` (PNG or SVG)."""
        paper_bg = layout["paper_bg"]
        plot_bg = layout["plot_bg"]
        dpi = layout["dpi"]
        ink = layout["ink"]
        title = layout["title"]
        subtitle = layout["subtitle"]
        label_pt = layout["label_pt"]
        margin = layout["margin"]
        pad_b = layout["pad_b"]
        side_gap_mm = layout["side_gap_mm"]
        xmin, xmax = layout["xmin"], layout["xmax"]
        ymin, ymax = layout["ymin"], layout["ymax"]
        plot_w, plot_h = layout["plot_w"], layout["plot_h"]
        left, top = layout["left"], layout["top"]
        right, bottom = layout["right"], layout["bottom"]
        out_w, out_h = layout["out_w"], layout["out_h"]
        dock = layout["dock"]
        groups = layout["groups"]
        group_field = layout["group_field"]
        show_groups = layout["show_groups"]
        legend_plan = layout["legend_plan"]
        scale_n = layout["scale_n"]

        paper_rst = paper_ctr = None
        layers = []
        bar = None
        refit_paper_styled = False
        try:
            if dock is not None:
                # Paper uses full slider mm; screen uses a softer factor.
                dock._apply_point_sizes(for_paper=True)
                # Black+Dark paints white on canvas; force black ink on paper.
                if getattr(dock, "refit_layer", None) is not None:
                    with suppress(
                        AttributeError, RuntimeError, TypeError, ValueError
                    ):
                        dock._apply_refit_style(refresh=False, for_paper=True)
                        refit_paper_styled = True
                # Size boxes keep the live Transparent setting on paper too.
                layers.extend(dock._pane_draw_layers(self))
                ref = dock._refit_layer_for_pane(self)
                if ref is not None and ref.featureCount() > 0:
                    layers.insert(0, ref)
                if dock.density_on:
                    with _qgis_busy("ARSYSplotQGIS: paper density"):
                        paper_rst, paper_ctr = dock.build_paper_density(
                            self,
                            (xmin, xmax, ymin, ymax),
                            plot_w,
                            plot_h,
                            label_size_pt=label_pt,
                        )
                    if paper_ctr is not None:
                        layers.append(paper_ctr)
                    show_heat = dock.density_mode in ("heatmap", "both")
                    if show_heat and paper_rst is not None:
                        layers.append(paper_rst)
                    # Colour bar only when the heatmap fill is on the figure.
                    bar = (
                        D.heatmap_legend(paper_rst)
                        if show_heat and paper_rst is not None
                        else None
                    )
            if not layers:
                layers = [
                    lyr for lyr in (self.canvas.layers() or []) if lyr is not None
                ]
                allow_bar = dock is None or dock.density_mode in ("heatmap", "both")
                if bar is None and allow_bar:
                    for lyr in layers:
                        if lyr.customProperty("arsysplotqgis") == "density-raster":
                            bar = D.heatmap_legend(lyr)
                            break

            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            # Sheet always white; plot fill is only the data frame.
            painter.fillRect(0, 0, out_w, out_h, paper_bg)
            painter.fillRect(left, top, plot_w, plot_h, plot_bg)

            # Metre grid under map layers so points / vectors / refits stay on top
            # (PNG and SVG share this path). Axes chrome is painted after the map.
            z_stretch = 1.0
            z_step = None
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                if self.v_axis == "z" and self.overlay is not None:
                    z_stretch = float(self.overlay.z_stretch())
                    z_step = self.overlay.z_step()
            fmt_h = fmt_v = None
            show_grid = True
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                if self.overlay is not None:
                    show_grid = bool(self.overlay._show_grid)
                    fmt_h, fmt_v = self.overlay.axis_formatters()
            if show_grid:
                paint_paper_axes(
                    painter,
                    left,
                    top,
                    right,
                    bottom,
                    xmin,
                    xmax,
                    ymin,
                    ymax,
                    self.h_axis,
                    self.v_axis,
                    self.h_label,
                    self.v_label,
                    dpi,
                    z_stretch=z_stretch,
                    show_grid=True,
                    fmt_h=fmt_h,
                    fmt_v=fmt_v,
                    scale_n=scale_n,
                    z_step=z_step,
                    stage="grid",
                )

            y = E.mm_to_px(margin, dpi)
            if title:
                font = QFont()
                font.setPixelSize(E.pt_to_px(13, dpi))
                font.setBold(True)
                painter.setFont(font)
                painter.setPen(ink)
                painter.drawText(
                    QRect(
                        int(E.mm_to_px(margin, dpi)),
                        int(y),
                        out_w - int(E.mm_to_px(margin * 2, dpi)),
                        int(E.mm_to_px(7.5, dpi)),
                    ),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    title,
                )
                y += E.mm_to_px(8.0, dpi)
            if subtitle:
                font = QFont()
                font.setPixelSize(E.pt_to_px(9, dpi))
                painter.setFont(font)
                painter.setPen(QColor(PAPER_MUTED))
                painter.drawText(
                    QRect(
                        int(E.mm_to_px(margin, dpi)),
                        int(y),
                        out_w - int(E.mm_to_px(margin * 2, dpi)),
                        int(E.mm_to_px(5.2, dpi)),
                    ),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    subtitle,
                )

            settings = self.canvas.mapSettings()
            settings.setOutputSize(QSize(plot_w, plot_h))
            settings.setOutputDpi(float(dpi))
            # Transparent map clear so the metre grid painted under the layers
            # is not wiped by an opaque plot_bg fill from the renderer.
            settings.setBackgroundColor(QColor(0, 0, 0, 0))
            settings.setExtent(QgsRectangle(xmin, ymin, xmax, ymax))
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                settings.setLayers(list(layers))
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                from qgis.core import Qgis

                flags = getattr(Qgis, "MapSettingsFlag", None)
                if flags is not None:
                    for name in (
                        "Antialiasing",
                        "HighQualityImageTransforms",
                        "DrawLabeling",
                        "UseAdvancedEffects",
                    ):
                        flag = getattr(flags, name, None)
                        if flag is not None:
                            settings.setFlag(flag, True)
            painter.save()
            painter.translate(left, top)
            painter.setClipRect(QRect(0, 0, plot_w, plot_h))
            try:
                job = QgsMapRendererCustomPainterJob(settings, painter)
                job.start()
                job.waitForFinished()
            except Exception:
                self.canvas.render(painter)
            painter.restore()

            bar_info = paint_paper_axes(
                painter,
                left,
                top,
                right,
                bottom,
                xmin,
                xmax,
                ymin,
                ymax,
                self.h_axis,
                self.v_axis,
                self.h_label,
                self.v_label,
                dpi,
                z_stretch=z_stretch,
                show_grid=False,
                fmt_h=fmt_h,
                fmt_v=fmt_v,
                scale_n=scale_n,
                z_step=z_step,
                stage="chrome",
            )
            # 1∶N immediately after the scale bar (complementary to the graphic).
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                bar_px = float(bar_info[1]) if bar_info else 0.0
                if bar_px <= 0:
                    from .axes_grid import pick_scale_bar_metres

                    dx_m = max(float(xmax) - float(xmin), 1e-9)
                    bar_px = (pick_scale_bar_metres(scale_n) / dx_m) * float(plot_w)
                font = QFont()
                font.setPixelSize(E.pt_to_px(7, dpi))
                painter.setFont(font)
                painter.setPen(QColor(PAPER_MUTED))
                painter.drawText(
                    QRect(
                        int(left + bar_px + E.mm_to_px(2.5, dpi)),
                        int(bottom + E.mm_to_px(12.5, dpi)),
                        int(E.mm_to_px(24, dpi)),
                        int(E.mm_to_px(5, dpi)),
                    ),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    "1∶%d" % int(scale_n),
                )
            # Page footer (Lite parity).
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                view = (self.title or "Plot").strip()
                paper = str(opts.get("paper") or "A4")
                orient = str(opts.get("orientation") or "landscape")
                n_pts = 0
                if dock is not None:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        n_pts = int(getattr(dock, "point_count", 0) or 0)
                    if not n_pts and getattr(dock, "source", None) is not None:
                        with suppress(
                            AttributeError, RuntimeError, TypeError, ValueError
                        ):
                            n_pts = int(dock.source.featureCount())
                foot = "Made by ArcheSystem — ARSYSplotQGIS · %s · %s %s · 1∶%d" % (
                    view,
                    paper,
                    orient,
                    int(scale_n),
                )
                if n_pts:
                    foot += " · %d pts" % n_pts
                font = QFont()
                font.setPixelSize(E.pt_to_px(6, dpi))
                painter.setFont(font)
                painter.setPen(QColor(PAPER_FAINT))
                painter.drawText(
                    QRect(
                        int(E.mm_to_px(margin, dpi)),
                        int(out_h - E.mm_to_px(5.5, dpi)),
                        out_w - int(E.mm_to_px(margin * 2, dpi)),
                        int(E.mm_to_px(4, dpi)),
                    ),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    foot,
                )
            side_x = right + E.mm_to_px(side_gap_mm, dpi)
            if bar is not None:
                if len(bar) >= 4:
                    vmin, vmax, colors, bounds = bar[:4]
                else:
                    vmin, vmax, colors = bar[:3]
                    bounds = None
                used = D.paint_colorbar(
                    painter,
                    side_x,
                    top,
                    bottom,
                    vmin,
                    vmax,
                    colors,
                    dpi,
                    ink,
                    bounds=bounds,
                )
                side_x += used + E.mm_to_px(3.0, dpi)
            if show_groups and legend_plan is not None:
                if legend_plan.get("place") == "below":
                    leg_top = bottom + E.mm_to_px(pad_b, dpi)
                    leg_bottom = leg_top + float(legend_plan["total_h"])
                    paint_paper_legend(
                        painter,
                        groups,
                        group_field,
                        left,
                        leg_top,
                        leg_bottom,
                        dpi,
                        ink,
                        plan=legend_plan,
                    )
                else:
                    paint_paper_legend(
                        painter,
                        groups,
                        group_field,
                        side_x,
                        top,
                        bottom,
                        dpi,
                        ink,
                        plan=legend_plan,
                    )
        finally:
            if dock is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    dock._apply_point_sizes(for_paper=False)
                if refit_paper_styled:
                    with suppress(
                        AttributeError, RuntimeError, TypeError, ValueError
                    ):
                        dock._apply_refit_style(refresh=True, for_paper=False)
            if paper_rst is not None or paper_ctr is not None:
                D.release_pair(paper_rst, paper_ctr)

    def _render_export(self, opts):
        layout = self._export_layout(opts)
        if layout is None:
            return None
        img = QImage(layout["out_w"], layout["out_h"], QImage.Format.Format_ARGB32)
        E.apply_png_dpi(img, layout["dpi"])
        img.fill(layout["paper_bg"])
        painter = QPainter(img)
        try:
            self._paint_export(painter, layout, opts)
        finally:
            painter.end()
        return img

    def _render_export_svg(self, opts, path):
        layout = self._export_layout(opts)
        if layout is None:
            return False
        try:
            from qgis.PyQt.QtSvg import QSvgGenerator
        except ImportError:
            return False
        gen = QSvgGenerator()
        gen.setFileName(path)
        gen.setSize(QSize(layout["out_w"], layout["out_h"]))
        gen.setViewBox(QRect(0, 0, layout["out_w"], layout["out_h"]))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            gen.setResolution(int(layout["dpi"]))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            gen.setTitle((opts.get("title") or self.title or "ARSYSplotQGIS"))
        painter = QPainter(gen)
        try:
            self._paint_export(painter, layout, opts)
        finally:
            painter.end()
        return os.path.isfile(path) and os.path.getsize(path) > 0

    def show_layer(self, layer, adaptive=False, fit_from=None):
        if isinstance(layer, (list, tuple)):
            layers = [lyr for lyr in layer if lyr is not None]
        else:
            layers = [layer] if layer is not None else []
        enabled = bool(layers)
        if hasattr(self, "btn_zoom"):
            self.btn_zoom.setEnabled(enabled)
        if hasattr(self, "btn_fit"):
            self.btn_fit.setEnabled(enabled)
        if hasattr(self, "btn_export"):
            self.btn_export.setEnabled(enabled)
        if not layers:
            self.canvas.setLayers([])
            self.canvas.refresh()
            self.overlay.update()
            return
        # Destination CRS must follow excavation points/vectors — never
        # refits overlays (paint-order can put them first).
        crs_layer = None
        for lyr in layers:
            prop = str(lyr.customProperty("arsysplotqgis") or "")
            if prop.startswith("refits") or prop.startswith("size"):
                continue
            crs_layer = lyr
            break
        if crs_layer is None:
            crs_layer = layers[0]
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.canvas.setDestinationCrs(crs_layer.crs())
        self.canvas.setLayers(list(layers))
        if adaptive or self.canvas.extent().isEmpty():
            srcs = fit_from
            if srcs is None:
                srcs = layers
            elif not isinstance(srcs, (list, tuple)):
                srcs = [srcs]
            ext = L.padded_data_extent(srcs)
            if ext is None or ext.isEmpty():
                ext = L.union_extent(layers)
            if ext is not None and not ext.isEmpty():
                self.canvas.fit_data_extent(ext)
        self.canvas.refresh()
        self.overlay.update()


class ZoomWindow(QMainWindow):
    def __init__(self, pane, layer, parent=None):
        super().__init__(parent)
        self._force_close = False
        self._layer = layer
        self._dock = parent
        self._group_btns = {}
        self._syncing = False
        self.setWindowTitle("ARSYSplotQGIS · Zoom · %s" % pane.title)
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.resize(1100, 800)
        self.setMinimumSize(560, 480)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self._lbl_size_title = QLabel("Point size")
        bar.addWidget(self._lbl_size_title)
        self.sld_size = QSlider(Qt.Orientation.Horizontal)
        self.sld_size.setRange(0, 1000)
        self.sld_size.setSingleStep(1)
        self.sld_size.setPageStep(10)
        self.sld_size.setTracking(True)
        self.sld_size.setTickPosition(QSlider.TickPosition.NoTicks)
        self.sld_size.setMinimumWidth(100)
        self.sld_size.setMaximumWidth(180)
        self.sld_size.setToolTip(
            L.html_tooltip(
                "Point diameter in **mm** on paper (range **0–10**).",
                "Same control as the main Point size — changes all views.",
            )
        )
        self.sld_size.valueChanged.connect(self._on_size)
        bar.addWidget(self.sld_size, 1)
        self.lbl_size = QLabel("2.20 mm")
        self.lbl_size.setMinimumWidth(52)
        bar.addWidget(self.lbl_size)
        self._lbl_model = QLabel("Model")
        bar.addWidget(self._lbl_model)
        self.cmb_point_shape = QComboBox()
        for sid, label in L.MARKER_SHAPES:
            self.cmb_point_shape.addItem(label, sid)
        self.cmb_point_shape.setMinimumWidth(100)
        self.cmb_point_shape.setMaximumWidth(160)
        self.cmb_point_shape.setToolTip(
            L.html_tooltip(
                "**Point model** — same as the main dock.",
            )
        )
        self.cmb_point_shape.currentIndexChanged.connect(self._on_shape)
        bar.addWidget(self.cmb_point_shape)
        bar.addStretch(1)
        # Cursor XYZ (this Zoom canvas only) — centred in the free bar space.
        self.lbl_coords = QLabel("Coordinates: --")
        self.lbl_coords.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_coords.setMinimumWidth(220)
        self.lbl_coords.setToolTip(
            L.html_tooltip(
                "**Cursor position** on this Zoom view.",
                "Three values in **X Y Z** order (real metres). ",
            )
        )
        bar.addWidget(self.lbl_coords, 1)
        bar.addStretch(1)
        self.btn_measure = _icon_button(
            "measure.svg",
            "Measure **distance** between two clicks on this zoom view "
            "(real metres; Stretch Z does not change the value). "
            "**Esc** or click again to stop.",
        )
        self.btn_measure.setCheckable(True)
        self.btn_measure.toggled.connect(self._on_measure_toggled)
        bar.addWidget(self.btn_measure)
        # Inherit clash-free stroke from dock Group colours.
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if parent is not None and hasattr(parent, "_sync_measure_stroke"):
                parent._sync_measure_stroke()
        self._measure_blink_bright = True
        self._measure_blink_timer = QTimer(self)
        self._measure_blink_timer.setInterval(450)
        self._measure_blink_timer.timeout.connect(self._blink_measure_btn)
        self.btn_fit = _icon_button(
            "fit.svg",
            "**Fit** the view to the data frame (after zoom or pan).",
        )
        self.btn_fit.clicked.connect(self._fit)
        bar.addWidget(self.btn_fit)
        self.btn_export = _icon_button(
            "export.svg",
            "Export **PNG / SVG** at true paper scale (1∶N).",
        )
        self.btn_export.clicked.connect(lambda: self.pane.export_image())
        bar.addWidget(self.btn_export)
        self.btn_close = _icon_button(
            "close.svg",
            "**Close** this zoom window (Esc).",
        )
        self.btn_close.clicked.connect(self.close)
        bar.addWidget(self.btn_close)
        self._measure_on = False

        self.pane = PlotPane(
            pane.title, pane.h_axis, pane.v_axis, pane.h_label, pane.v_label
        )
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.pane.pane_role = getattr(pane, "pane_role", None)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            src = getattr(pane, "overlay", None)
            dst = self.pane.overlay
            if src is not None and dst is not None:
                dst.set_show_grid(bool(getattr(src, "_show_grid", True)))
                dst.set_square_grid(bool(getattr(src, "_square_grid", False)))
                dst.set_quadre_formatters(getattr(src, "_quadre_fmt", None))
                if pane.v_axis == "z":
                    dst.set_z_stretch(src.z_stretch())
                    dst.set_z_step(src.z_step())

        self._refit_btns = {}
        # Bottom filter strip: one column (groups) or two (groups | refits).
        self._chips_host = QWidget()
        chips_host = QHBoxLayout(self._chips_host)
        chips_host.setContentsMargins(0, 0, 0, 0)
        chips_host.setSpacing(10)

        self._points_col = QWidget()
        points_col = QVBoxLayout(self._points_col)
        points_col.setContentsMargins(0, 0, 0, 0)
        points_col.setSpacing(4)
        chip_bar = QHBoxLayout()
        chip_bar.setSpacing(6)
        self.chk_group_none = ToggleSwitch("None")
        self.chk_group_none.setChecked(False)
        self.chk_group_none.setToolTip(
            L.html_tooltip(
                "**None** On — hide every group.",
                "**None** Off — show every group.",
            )
        )
        self.chk_group_none.toggled.connect(self._on_group_none_toggled)
        chip_bar.addWidget(self.chk_group_none)
        chip_bar.addStretch(1)
        points_col.addLayout(chip_bar)
        self.group_wrap = FlowHost()
        self.group_layout = FlowLayout(
            self.group_wrap, margin=0, h_spacing=3, v_spacing=2
        )
        self._group_scroll = QScrollArea()
        self._group_scroll.setObjectName("arsysZoomGroupScroll")
        self._group_scroll.setWidgetResizable(True)
        self._group_scroll.setWidget(self.group_wrap)
        self._group_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )
        self._group_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded,
        )
        self._group_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._group_scroll.setMinimumHeight(28)
        self._group_scroll.setMaximumHeight(160)
        points_col.addWidget(self._group_scroll, 0)
        chips_host.addWidget(self._points_col, 1)

        self._refits_col = QWidget()
        refits_col = QVBoxLayout(self._refits_col)
        refits_col.setContentsMargins(0, 0, 0, 0)
        refits_col.setSpacing(4)
        ref_bar = QHBoxLayout()
        ref_bar.setSpacing(6)
        self.btn_zoom_refits_all = QPushButton("All")
        self.btn_zoom_refits_none = QPushButton("None")
        self.btn_zoom_refits_all.setToolTip(
            L.html_tooltip("Show **every** refit.")
        )
        self.btn_zoom_refits_none.setToolTip(
            L.html_tooltip("Hide **every** refit.")
        )
        self.btn_zoom_refits_all.clicked.connect(
            lambda: self._set_all_refits(True)
        )
        self.btn_zoom_refits_none.clicked.connect(
            lambda: self._set_all_refits(False)
        )
        ref_bar.addWidget(self.btn_zoom_refits_all)
        ref_bar.addWidget(self.btn_zoom_refits_none)
        ref_bar.addStretch(1)
        refits_col.addLayout(ref_bar)
        self.refit_wrap = FlowHost()
        self.refit_layout = FlowLayout(
            self.refit_wrap, margin=0, h_spacing=3, v_spacing=2
        )
        self._refit_scroll = QScrollArea()
        self._refit_scroll.setObjectName("arsysZoomRefitScroll")
        self._refit_scroll.setWidgetResizable(True)
        self._refit_scroll.setWidget(self.refit_wrap)
        self._refit_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )
        self._refit_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded,
        )
        self._refit_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._refit_scroll.setMinimumHeight(28)
        self._refit_scroll.setMaximumHeight(160)
        refits_col.addWidget(self._refit_scroll, 0)
        chips_host.addWidget(self._refits_col, 1)
        self._refits_col.hide()

        root = QWidget()
        col = QVBoxLayout(root)
        col.setContentsMargins(8, 8, 8, 8)
        col.setSpacing(6)
        col.addLayout(bar)
        col.addWidget(self.pane, 1)
        col.addWidget(self._chips_host, 0)
        self.setCentralWidget(root)
        self.apply_theme()
        self.sync_from_dock(rebuild_chips=True)
        self.reload(layer, pane.canvas)

    def apply_theme(self):
        t = UI_THEME
        light = t.get("name") == "light"
        ink = t.get("ink", "#1a1816" if light else "#fff5e6")
        self.setStyleSheet(
            "QMainWindow { background:%(bg)s; }"
            "QWidget { background:%(bg)s; color:%(ink)s; }" % t + TOOLTIP_CSS
        )
        for lab in (
            getattr(self, "_lbl_size_title", None),
            getattr(self, "lbl_size", None),
            getattr(self, "_lbl_model", None),
        ):
            if lab is not None:
                lab.setStyleSheet("color:%s;" % ink)
        lab_c = getattr(self, "lbl_coords", None)
        if lab_c is not None:
            muted = t.get("muted") or ink
            lab_c.setStyleSheet(
                "color:%s; font-family:monospace; font-size:11px;" % muted
            )
        css = _pane_icon_btn_css(light)
        for btn in (
            getattr(self, "btn_measure", None),
            getattr(self, "btn_fit", None),
            getattr(self, "btn_export", None),
            getattr(self, "btn_close", None),
        ):
            if btn is None:
                continue
            btn.setStyleSheet(css)
            name = getattr(btn, "_arsys_icon", None)
            if name:
                btn.setIcon(_themed_icon(name, ink, 14))
        self.pane.apply_theme()

    def _on_measure_toggled(self, on):
        self._measure_on = bool(on)
        ov = getattr(self.pane, "overlay", None)
        if ov is None:
            self._set_measure_blink(False)
            return
        ov.clear_measure()
        if self._measure_on:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                dock = self._dock
                if dock is not None and hasattr(dock, "_sync_measure_stroke"):
                    dock._sync_measure_stroke()
            ov._measure_click = self._on_measure_click
            ov._escape_cb = self._clear_measure
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ov._restore_idle_cursor()
            self._set_measure_blink(True)
        else:
            ov._measure_click = None
            ov._escape_cb = None
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ov._restore_idle_cursor()
            self._set_measure_blink(False)

    def _on_measure_click(self, px, py):
        if not self._measure_on:
            return
        ov = getattr(self.pane, "overlay", None)
        if ov is None:
            return
        xy = ov._profile_screen_to_map(px, py)
        if xy is None:
            return
        if ov._measure_a is None or ov._measure_b is not None:
            ov.set_measure(a=xy, b=None, live=None)
            return
        ov.set_measure(a=ov._measure_a, b=xy, live=None)

    def _set_measure_blink(self, on):
        timer = getattr(self, "_measure_blink_timer", None)
        if timer is None:
            return
        if on:
            self._measure_blink_bright = True
            self._apply_measure_btn_blink(True)
            timer.start()
        else:
            timer.stop()
            self._restore_measure_btn_style()

    def _blink_measure_btn(self):
        if not self._measure_on:
            self._set_measure_blink(False)
            return
        self._measure_blink_bright = not bool(
            getattr(self, "_measure_blink_bright", True)
        )
        self._apply_measure_btn_blink(self._measure_blink_bright)

    def _apply_measure_btn_blink(self, bright):
        btn = getattr(self, "btn_measure", None)
        if btn is None:
            return
        if bright:
            btn.setStyleSheet(
                "QPushButton { background:#d97726; border:1px solid #f0a050;"
                "  border-radius:4px; padding:0; }" + TOOLTIP_CSS
            )
        else:
            btn.setStyleSheet(
                "QPushButton { background:#5a3a18; border:1px solid #d97726;"
                "  border-radius:4px; padding:0; }" + TOOLTIP_CSS
            )

    def _restore_measure_btn_style(self):
        btn = getattr(self, "btn_measure", None)
        if btn is None:
            return
        light = UI_THEME.get("name") == "light"
        ink = UI_THEME.get("ink", "#fff5e6")
        btn.setStyleSheet(_pane_icon_btn_css(light))
        name = getattr(btn, "_arsys_icon", None)
        if name:
            btn.setIcon(_themed_icon(name, ink, 14))

    def _clear_measure(self):
        btn = getattr(self, "btn_measure", None)
        if btn is not None and btn.isChecked():
            btn.setChecked(False)
            return
        self._measure_on = False
        self._set_measure_blink(False)
        ov = getattr(getattr(self, "pane", None), "overlay", None)
        if ov is not None:
            ov._measure_click = None
            ov._escape_cb = None
            ov.clear_measure()
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ov._restore_idle_cursor()

    def sync_from_dock(self, rebuild_chips=False):
        dock = self._dock
        if dock is None:
            return
        self._syncing = True
        try:
            size = getattr(dock, "point_size", None)
            if size is not None:
                slider = int(round(float(size) * 100.0))
                slider = max(0, min(1000, slider))
                self.sld_size.blockSignals(True)
                self.sld_size.setValue(slider)
                self.sld_size.blockSignals(False)
                self.lbl_size.setText("%.2f mm" % float(size))
            shape = getattr(dock, "point_shape", None)
            if shape is not None:
                idx = self.cmb_point_shape.findData(shape)
                if idx < 0:
                    cmb = getattr(dock, "cmb_point_shape", None)
                    if cmb is not None:
                        idx = self.cmb_point_shape.findData(cmb.currentData())
                if idx >= 0:
                    self.cmb_point_shape.blockSignals(True)
                    self.cmb_point_shape.setCurrentIndex(idx)
                    self.cmb_point_shape.blockSignals(False)
            if rebuild_chips or not self._group_btns:
                self._rebuild_chips()
            else:
                self._sync_chip_checked()
            self._sync_group_none_switch()
            self._update_refit_column()
            if rebuild_chips or not getattr(self, "_refit_btns", None):
                self._rebuild_refit_chips()
            else:
                self._sync_refit_chip_checked()
        finally:
            self._syncing = False

    def _has_dock_refits(self):
        dock = self._dock
        if dock is None:
            return False
        return bool(getattr(dock, "_refit_records", None))

    def _update_refit_column(self):
        col = getattr(self, "_refits_col", None)
        if col is None:
            return
        col.setVisible(self._has_dock_refits())

    def _rebuild_chips(self):
        while self.group_layout.count():
            item = self.group_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        self._group_btns = {}
        dock = self._dock
        if dock is None:
            return
        values = list(getattr(dock, "_group_btns", {}) or {})
        if not values:
            QTimer.singleShot(0, self._fit_chip_area)
            return
        active = getattr(dock, "active_groups", set()) or set()
        colors = getattr(dock, "colors", {}) or {}
        style_shapes = getattr(dock, "_style_shapes", None) or {}
        for val in values:
            btn = QPushButton(val)
            btn.setCheckable(True)
            btn.setChecked(val in active)
            tip = val
            sh = style_shapes.get(val)
            if sh:
                tip = "%s · %s" % (val, sh)
            btn.setToolTip(L.html_tooltip(tip))
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            color = colors.get(val, QColor("#888"))
            hexcol = css_hex(color)
            btn.setStyleSheet(
                "QPushButton { background:%s; color:#fff; text-align:center;"
                "  font-size:10px; padding:1px 6px; border-radius:3px;"
                "  min-height:16px; max-height:18px; }"
                "QPushButton:checked { background:%s; }"
                "QPushButton:!checked { background:#5a554e; color:#c8c2b8; }"
                % (hexcol, hexcol)
            )
            btn.adjustSize()
            btn.toggled.connect(lambda _on, v=val: self._on_chip(v))
            self.group_layout.addWidget(btn)
            self._group_btns[val] = btn
        QTimer.singleShot(0, self._fit_chip_area)

    def _rebuild_refit_chips(self):
        layout = getattr(self, "refit_layout", None)
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        self._refit_btns = {}
        dock = self._dock
        if dock is None or not self._has_dock_refits():
            QTimer.singleShot(0, self._fit_chip_area)
            return
        vis = getattr(dock, "_refit_visible", set()) or set()
        colors = getattr(dock, "_refit_colors", {}) or {}
        for rec in dock._refit_records or []:
            rid = rec["id"]
            label = rec.get("name") or str(rid)
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(rid in vis)
            btn.setToolTip(L.html_tooltip("Refit **%s** (id %d)" % (label, rid)))
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            color = colors.get(str(rid), QColor("#888"))
            hexcol = css_hex(color)
            btn.setStyleSheet(
                "QPushButton { background:%s; color:#fff; text-align:center;"
                "  font-size:10px; padding:1px 6px; border-radius:3px;"
                "  min-height:16px; max-height:18px; }"
                "QPushButton:checked { background:%s; }"
                "QPushButton:!checked { background:#5a554e; color:#c8c2b8; }"
                % (hexcol, hexcol)
            )
            btn.adjustSize()
            btn.toggled.connect(lambda _on, i=rid: self._on_refit_chip(i))
            layout.addWidget(btn)
            self._refit_btns[rid] = btn
        QTimer.singleShot(0, self._fit_chip_area)

    def _sync_chip_checked(self):
        dock = self._dock
        if dock is None:
            return
        active = getattr(dock, "active_groups", set()) or set()
        for val, btn in (self._group_btns or {}).items():
            want = val in active
            if btn.isChecked() == want:
                continue
            btn.blockSignals(True)
            btn.setChecked(want)
            btn.blockSignals(False)

    def _sync_refit_chip_checked(self):
        dock = self._dock
        if dock is None:
            return
        vis = getattr(dock, "_refit_visible", set()) or set()
        for rid, btn in (self._refit_btns or {}).items():
            want = rid in vis
            if btn.isChecked() == want:
                continue
            btn.blockSignals(True)
            btn.setChecked(want)
            btn.blockSignals(False)

    def _fit_one_chip_scroll(self, scroll, wrap, n_btns):
        if scroll is None or wrap is None:
            return 28
        vw = scroll.viewport().width() if scroll.viewport() else 0
        w = max(int(vw), int(scroll.width()) - 8, 120)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            wrap.setFixedWidth(w)
        if wrap.hasHeightForWidth():
            need = int(wrap.heightForWidth(w))
        else:
            need = int(wrap.sizeHint().height())
        if n_btns < 1:
            need = 28
        return max(28, need + 2)

    def _fit_chip_area(self):
        need_g = self._fit_one_chip_scroll(
            getattr(self, "_group_scroll", None),
            getattr(self, "group_wrap", None),
            len(getattr(self, "_group_btns", {}) or {}),
        )
        need_r = 28
        if self._has_dock_refits():
            need_r = self._fit_one_chip_scroll(
                getattr(self, "_refit_scroll", None),
                getattr(self, "refit_wrap", None),
                len(getattr(self, "_refit_btns", {}) or {}),
            )
        cap = 160
        need = max(need_g, need_r)
        h = min(need, cap)
        for scroll, need_one in (
            (getattr(self, "_group_scroll", None), need_g),
            (getattr(self, "_refit_scroll", None), need_r),
        ):
            if scroll is None:
                continue
            if scroll is self._refit_scroll and not self._has_dock_refits():
                continue
            scroll.setFixedHeight(h)
            scroll.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAsNeeded
                if need_one > cap
                else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            )

    def _on_size(self, value):
        if self._syncing:
            return
        dock = self._dock
        if dock is None or getattr(dock, "sld_size", None) is None:
            return
        dock.sld_size.setValue(int(value))

    def _on_shape(self, *_args):
        if self._syncing:
            return
        dock = self._dock
        cmb = getattr(dock, "cmb_point_shape", None) if dock else None
        if cmb is None:
            return
        data = self.cmb_point_shape.currentData()
        idx = cmb.findData(data)
        if idx >= 0:
            cmb.setCurrentIndex(idx)

    def _on_chip(self, val):
        if self._syncing:
            return
        dock = self._dock
        if dock is None:
            return
        btn = self._group_btns.get(val)
        on = bool(btn is not None and btn.isChecked())
        dock_btn = (getattr(dock, "_group_btns", None) or {}).get(val)
        if dock_btn is not None:
            dock_btn.blockSignals(True)
            dock_btn.setChecked(on)
            dock_btn.blockSignals(False)
        if on:
            dock.active_groups.add(val)
        else:
            dock.active_groups.discard(val)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            dock._sync_measure_stroke()
        dock.schedule_filter()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            dock._sync_zoom_controls(rebuild_chips=False, skip=self)

    def _set_all_groups(self, on):
        dock = self._dock
        if dock is None:
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            dock._set_all_groups(on)

    def _on_group_none_toggled(self, on):
        """Delegate to the dock so None On/Off can stash and restore chips."""
        if self._syncing:
            return
        dock = self._dock
        if dock is None:
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            dock._on_group_none_toggled(on)

    def _sync_group_none_switch(self):
        chk = getattr(self, "chk_group_none", None)
        if chk is None:
            return
        dock = self._dock
        btns = getattr(dock, "_group_btns", None) if dock is not None else None
        if not btns:
            none_on = False
        else:
            active = getattr(dock, "active_groups", None) or set()
            none_on = len(active) == 0
        chk.blockSignals(True)
        chk.setChecked(none_on)
        chk.blockSignals(False)

    def _on_refit_chip(self, rid):
        if self._syncing:
            return
        dock = self._dock
        if dock is None:
            return
        btn = (self._refit_btns or {}).get(rid)
        on = bool(btn is not None and btn.isChecked())
        dock_btn = (getattr(dock, "_refit_btns", None) or {}).get(rid)
        if dock_btn is not None:
            dock_btn.blockSignals(True)
            dock_btn.setChecked(on)
            dock_btn.blockSignals(False)
        if on:
            dock._refit_visible.add(rid)
        else:
            dock._refit_visible.discard(rid)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            dock._rebuild_refit_layers(refresh=True)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            dock._refresh_open_3d()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            dock._sync_zoom_controls(rebuild_chips=False, skip=self)

    def _set_all_refits(self, on):
        dock = self._dock
        if dock is None:
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            dock._set_all_refits(on)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(0, self._fit_chip_area)

    def reload(self, layer, source_canvas=None):
        self._layer = layer
        self.pane.show_layer(layer, adaptive=False)
        if source_canvas is not None:
            QTimer.singleShot(60, lambda sc=source_canvas: self._clone_view(sc))

    def _clone_view(self, source_canvas):
        try:
            ext = source_canvas.extent()
        except Exception:
            return
        if ext is None or ext.isEmpty():
            if self._layer is not None:
                self.pane.show_layer(self._layer, adaptive=True)
            return
        dst = self.pane.canvas
        dst._data_ext = (
            QgsRectangle(source_canvas._data_ext)
            if source_canvas._data_ext
            else QgsRectangle(ext)
        )
        dst._user_view = True
        dst._fitting = True
        try:
            dst.setExtent(QgsRectangle(ext))
            dst.refresh()
            self.pane.overlay.update()
        finally:
            dst._fitting = False

    def _fit(self):
        ext = getattr(self.pane.canvas, "_data_ext", None)
        if ext is None or ext.isEmpty():
            ext = L.padded_data_extent(self.pane.canvas.layers())
        if ext is None or ext.isEmpty():
            ext = L.union_extent(self.pane.canvas.layers())
        if ext is not None and not ext.isEmpty():
            self.pane.canvas.fit_data_extent(ext)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            if self._measure_on:
                self._clear_measure()
                return
            self.close()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self._clear_measure()
        if self._force_close:
            event.accept()
            return
        event.ignore()
        self.hide()


class ARSYSDock(QMainWindow):
    def __init__(self, iface):
        super().__init__(iface.mainWindow())
        self.iface = iface
        self.source = None
        self._source_point_total = 0
        self._group_before_none = None  # chip set restored when None turns Off
        self.line_layer = None
        self.long_layer = None
        self.trans_layer = None
        self.long_line_layer = None
        self.trans_line_layer = None
        self.refit_layer = None
        self.long_refit_layer = None
        self.trans_refit_layer = None
        self._refit_records = []
        self._refit_path = ""
        self._refit_visible = set()
        self._refit_colors = {}
        self._refit_btns = {}
        self.size_layer = None
        self.long_size_layer = None
        self.trans_size_layer = None
        self._size_fields = None
        self.display_mode = "points"
        self._user_picked_draw = False
        self.group_field = "material"
        self.active_groups = set()
        self.colors = {}
        self._imported_cmap = {}
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.timeout.connect(self._apply_filters_now)
        self._building = False
        self._force_close = False
        self.point_size = 2.2
        # Screen mm→px reference. None = Auto (96 DPI, current default).
        self._point_screen_dpi = None
        self.point_shape = L.DEFAULT_MARKER
        self._style_book = None
        self._style_shapes = {}
        self.z_stretch_on = False
        self.z_stretch_factor = 2.0
        self._z_stretch_busy = False
        self._z_stretch_pending = False
        self._z_stretch_timer = QTimer(self)
        self._z_stretch_timer.setSingleShot(True)
        self._z_stretch_timer.timeout.connect(self._rebuild_sections_for_stretch)
        self.cross_hover_on = False
        self._measure_on = False
        self._measure_pane = None  # PlotPane locked after first click
        self.point_info = False
        self.point_info_large = False
        self._hover_xyz = None  # (x, y, z) real metres of highlighted record
        self._hover_fid = None
        self._hover_attrs = None  # last hit attrs (kept briefly for Large info refresh)
        self._hover_kind = None  # 'point' | 'refit' | None
        self._hover_source_pane = None
        self._hover_last_pane = None  # survives leave (for Large info rebuild)
        self._hover_px_py = None
        self._hover_pending = None  # (pane, px, py) for throttled hit-test
        self._coord_source_pane = None  # pane driving Resources Coordinates
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self._run_hover_pending)
        self._point_info_card = None
        self._stage = None
        self._point_info_dirty = False
        self.axis_grid = True
        self.z_step = None  # None = Auto; else metres (Lite Z step)
        self.square_grid = False
        self._quadre_fmt = None
        self._selected_fid = None
        self._selected_xyz = None
        self._selected_attrs = None
        self._find_timer = QTimer(self)
        self._find_timer.setSingleShot(True)
        self._find_timer.timeout.connect(self._run_find)
        # Auto-dismiss Find green ring after idle (no new selection).
        self._find_sel_timer = QTimer(self)
        self._find_sel_timer.setSingleShot(True)
        self._find_sel_timer.timeout.connect(self._on_find_selection_timeout)
        self.arrow_size = L.ARROW_MM_DEFAULT
        self.vector_fixed = False
        self.vector_len_cm = L.VECTOR_LEN_CM_DEFAULT
        self.density_on = False
        self.density_mode = "heatmap"
        self.density_fill = "bands"
        self._density = {
            "plan": (None, None),
            "long": (None, None),
            "trans": (None, None),
        }
        # Manual profile (Phase 1). A/B are (x,y) or None.
        self._profile_a = None
        self._profile_b = None
        self._profile_wide_cm = 10.0
        self._profile_picking = None  # 'A' | 'B' | None
        self._profile_engaged = False  # True after visiting Profile / picking
        self._profile_autostretch_key = None  # profile token already auto-stretched
        self._profile_autostretch_busy = False
        self._profile_stretch_auto = False  # True while Stretch Z was set by Profile
        self._profile_cue_bright = True
        self._profile_cue_timer = QTimer(self)
        self._profile_cue_timer.setInterval(450)
        self._profile_cue_timer.timeout.connect(self._blink_plan_profile_cue)
        self._measure_blink_bright = True
        self._measure_blink_timer = QTimer(self)
        self._measure_blink_timer.setInterval(450)
        self._measure_blink_timer.timeout.connect(self._blink_measure_btn)
        self._measure_esc = None  # QShortcut, created after UI
        self._density_timer = QTimer(self)
        self._density_timer.setSingleShot(True)
        self._density_timer.timeout.connect(self._rebuild_density)
        self._stretch_timer = QTimer(self)
        self._stretch_timer.setSingleShot(True)
        self._stretch_timer.timeout.connect(self._apply_density_stretch)
        self._dens_stretch_user = False
        self._dens_params_user = False
        self._home_extent = {}
        self._zoom_windows = {}
        self._legend_layer = None
        self.ui_theme = "dark"
        self._theme_shown = False
        self._restoring_state = False
        self._session_restore = None  # applied once after _attach_source (Last)
        self._remembered_source = None
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._save_plugin_state)
        _set_ui_theme(self.ui_theme)
        self._watch_legend_layer()

        self.setWindowTitle("ARSYSplotQGIS")
        self.setObjectName("ARSYSplotQGISWindow")
        self.setWindowIcon(QIcon(os.path.join(ICONS_DIR, "ArcheIcon.png")))
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.resize(1280, 840)
        self.setMinimumSize(720, 520)

        self._root = QWidget()
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self._make_side())
        split.addWidget(self._make_stage())
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([280, 900])
        layout = QVBoxLayout(self._root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(split)
        self.setCentralWidget(self._root)
        self._apply_ui_theme()
        self._restore_startup_prefs()
        self._update_last_button()

    def closeEvent(self, event):
        self._save_plugin_state()
        if self._force_close:
            for win in list(getattr(self, "_zoom_windows", {}).values()):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    win._force_close = True
                    win.close()
            self._drop_plugin_layers()
            event.accept()
            return
        event.ignore()
        self.hide()

    def hideEvent(self, event):
        self._save_plugin_state()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        # QGIS app style can repaint editable Base white on first expose.
        if not self._theme_shown:
            self._theme_shown = True
            QTimer.singleShot(0, self._apply_ui_theme)
        if self.source:
            QTimer.singleShot(0, self._refresh_canvases)

    def show_help(self):
        """In-app help modal (bundled index.html)."""
        from .help_dialog import show_help_dialog

        show_help_dialog(self)

    def _touch_state(self):
        """Debounced persist of plugin configuration."""
        if self._restoring_state:
            return
        timer = getattr(self, "_save_timer", None)
        if timer is not None:
            timer.start(1200)

    def _combo_data(self, combo):
        if combo is None:
            return None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            return combo.currentData()
        return None

    def _set_combo_data(self, combo, data):
        if combo is None:
            return
        idx = combo.findData(data)
        if idx < 0 and data is not None:
            idx = combo.findData(str(data))
        if idx < 0:
            return
        combo.blockSignals(True)
        combo.setCurrentIndex(idx)
        combo.blockSignals(False)

    def _set_switch(self, attr, checked):
        w = getattr(self, attr, None)
        if w is None:
            return
        w.blockSignals(True)
        w.setChecked(bool(checked))
        w.blockSignals(False)

    def _filter_spans(self):
        out = {}
        for axis, rng in (
            ("x", getattr(self, "rng_x", None)),
            ("y", getattr(self, "rng_y", None)),
            ("z", getattr(self, "rng_z", None)),
        ):
            if rng is None or getattr(rng, "bar", None) is None:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                out[axis] = list(rng.bar.span())
        return out

    def _apply_filter_spans(self, spans):
        if not isinstance(spans, dict):
            return
        for axis, rng in (
            ("x", getattr(self, "rng_x", None)),
            ("y", getattr(self, "rng_y", None)),
            ("z", getattr(self, "rng_z", None)),
        ):
            pair = spans.get(axis)
            if rng is None or not isinstance(pair, (list, tuple)) or len(pair) != 2:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                a, b = int(pair[0]), int(pair[1])
                rng._block = True
                rng.bar.set_span(a, b)
                rng._block = False
                rng._sync_labels()

    def _collect_plugin_state(self):
        """Snapshot of UI + last source for QgsSettings."""
        state = SStore.load_state() or {}
        src = dict(state.get("source") or {})
        # Keep last file mapping unless a newer one was remembered this session.
        remembered = getattr(self, "_remembered_source", None)
        if isinstance(remembered, dict) and remembered.get("path"):
            src = dict(remembered)

        self._apply_custom_colors_from_buttons()
        custom_lo, custom_hi = D.custom_color_hexes()

        ui = {
            "dark": bool(getattr(self, "chk_dark", None) and self.chk_dark.isChecked()),
            "draw_mode": str(getattr(self, "display_mode", "points") or "points"),
            "user_picked_draw": bool(getattr(self, "_user_picked_draw", False)),
            "point_size": float(getattr(self, "point_size", 2.2) or 2.2),
            "point_shape": self._combo_data(getattr(self, "cmb_point_shape", None)),
            "point_dpi": self._combo_data(getattr(self, "cmb_point_dpi", None)),
            "point_info": bool(
                getattr(self, "chk_point_info", None) and self.chk_point_info.isChecked()
            ),
            "point_info_large": bool(
                getattr(self, "chk_point_info_large", None)
                and self.chk_point_info_large.isChecked()
            ),
            "size": bool(getattr(self, "chk_size", None) and self.chk_size.isChecked()),
            "size_transparent": bool(
                getattr(self, "chk_size_transparent", None)
                and self.chk_size_transparent.isChecked()
            ),
            "arrow_slider": int(
                getattr(self, "sld_arrow", None).value()
                if getattr(self, "sld_arrow", None) is not None
                else 0
            ),
            "vector_fixed": bool(
                getattr(self, "chk_vector_fixed", None)
                and self.chk_vector_fixed.isChecked()
            ),
            "vector_len_cm": float(
                getattr(self, "spn_vector_len", None).value()
                if getattr(self, "spn_vector_len", None) is not None
                else L.VECTOR_LEN_CM_DEFAULT
            ),
            "adaptive": bool(
                getattr(self, "chk_adaptive", None) and self.chk_adaptive.isChecked()
            ),
            "axis_grid": bool(
                getattr(self, "chk_axis_grid", None) and self.chk_axis_grid.isChecked()
            ),
            "axis_grid_user": bool(
                getattr(getattr(self, "chk_axis_grid", None), "_user_set", False)
            ),
            "square_grid": bool(
                getattr(self, "chk_square_grid", None)
                and self.chk_square_grid.isChecked()
            ),
            "square_grid_user": bool(
                getattr(getattr(self, "chk_square_grid", None), "_user_set", False)
            ),
            "z_step": self._combo_data(getattr(self, "cmb_z_step", None)),
            "z_stretch": bool(
                getattr(self, "chk_z_stretch", None) and self.chk_z_stretch.isChecked()
            ),
            "z_stretch_factor": float(
                getattr(self, "spn_z_stretch", None).value()
                if getattr(self, "spn_z_stretch", None) is not None
                else 2.0
            ),
            "cross_hover": bool(
                getattr(self, "chk_cross_hover", None)
                and self.chk_cross_hover.isChecked()
            ),
            "find_or": bool(
                getattr(self, "chk_find_or", None) and self.chk_find_or.isChecked()
            ),
            "dens_mode": str(getattr(self, "density_mode", "heatmap") or "heatmap"),
            "dens_fill": str(getattr(self, "density_fill", "bands") or "bands"),
            "dens_width": int(
                getattr(self, "sld_dens_width", None).value()
                if getattr(self, "sld_dens_width", None) is not None
                else 15
            ),
            "dens_scheme": self._combo_data(getattr(self, "cmb_dens_scheme", None)),
            "dens_custom_lo": custom_lo,
            "dens_custom_hi": custom_hi,
            "dens_kernel": self._combo_data(getattr(self, "cmb_dens_kernel", None)),
            "dens_radius": float(
                getattr(self, "spn_dens_radius", None).value()
                if getattr(self, "spn_dens_radius", None) is not None
                else 0.5
            ),
            "dens_cell": float(
                getattr(self, "spn_dens_cell", None).value()
                if getattr(self, "spn_dens_cell", None) is not None
                else 0.1
            ),
            "dens_levels": int(
                getattr(self, "spn_dens_levels", None).value()
                if getattr(self, "spn_dens_levels", None) is not None
                else 8
            ),
            "dens_labels": bool(
                getattr(self, "chk_dens_labels", None)
                and self.chk_dens_labels.isChecked()
            ),
            "dens_invert": bool(
                getattr(self, "chk_dens_invert", None)
                and self.chk_dens_invert.isChecked()
            ),
            "dens_params_user": bool(getattr(self, "_dens_params_user", False)),
            "dens_stretch_user": bool(getattr(self, "_dens_stretch_user", False)),
            "dens_min": float(
                getattr(self, "spn_dens_min", None).value()
                if getattr(self, "spn_dens_min", None) is not None
                else 0.0
            ),
            "dens_max": float(
                getattr(self, "spn_dens_max", None).value()
                if getattr(self, "spn_dens_max", None) is not None
                else 1.0
            ),
            "profile_wide_cm": float(
                getattr(self, "spn_profile_wide", None).value()
                if getattr(self, "spn_profile_wide", None) is not None
                else getattr(self, "_profile_wide_cm", 10.0)
            ),
        }
        groups = {
            "field": str(getattr(self, "group_field", "") or ""),
            "active": sorted(str(v) for v in (getattr(self, "active_groups", None) or [])),
            "none": bool(
                getattr(self, "chk_group_none", None) and self.chk_group_none.isChecked()
            ),
            "before_none": sorted(
                str(v) for v in (getattr(self, "_group_before_none", None) or [])
            ),
        }
        style_path = ""
        book = getattr(self, "_style_book", None)
        if isinstance(book, dict):
            style_path = str(book.get("path") or "")
        refits = {
            "path": str(getattr(self, "_refit_path", "") or ""),
            "visible": sorted(
                str(v) for v in (getattr(self, "_refit_visible", None) or [])
            ),
            "on": bool(
                getattr(self, "chk_refits_on", None) and self.chk_refits_on.isChecked()
            ),
            "direction": bool(
                getattr(self, "chk_refit_direction", None)
                and self.chk_refit_direction.isChecked()
            ),
            "black": bool(
                getattr(self, "chk_refit_node_black", None)
                and self.chk_refit_node_black.isChecked()
            ),
            "line": self._combo_data(getattr(self, "cmb_refit_line", None)),
            "node": self._combo_data(getattr(self, "cmb_refit_node", None)),
            "node_dim": float(
                getattr(self, "spn_refit_node_dim", None).value()
                if getattr(self, "spn_refit_node_dim", None) is not None
                else R.NODE_MM_DEFAULT
            ),
            "arrow": float(
                getattr(self, "spn_refit_arrow", None).value()
                if getattr(self, "spn_refit_arrow", None) is not None
                else R.ARROW_MM_DEFAULT
            ),
        }
        return {
            "source": src,
            "style_path": style_path,
            "refits": refits,
            "ui": ui,
            "groups": groups,
            "filter_span": self._filter_spans(),
        }

    def _save_plugin_state(self):
        if self._restoring_state:
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            SStore.save_state(self._collect_plugin_state())
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            SStore.save_geometry(self.saveGeometry())
        self._update_last_button()

    def _remember_source(self, kind, mapping):
        """Remember a reloadable file mapping for the Last button."""
        if not isinstance(mapping, dict):
            return
        path = str(mapping.get("path") or "").strip()
        if not path:
            return
        self._remembered_source = {
            "kind": str(kind or "import"),
            "path": path,
            "sheet": str(mapping.get("sheet") or ""),
            "x": str(mapping.get("x") or ""),
            "y": str(mapping.get("y") or ""),
            "z": str(mapping.get("z") or ""),
            "p2x": str(mapping.get("p2x") or ""),
            "p2y": str(mapping.get("p2y") or ""),
            "p2z": str(mapping.get("p2z") or ""),
            "p3x": str(mapping.get("p3x") or ""),
            "p3y": str(mapping.get("p3y") or ""),
            "p3z": str(mapping.get("p3z") or ""),
            "orient": str(mapping.get("orient") or ""),
            "pendent": str(mapping.get("pendent") or ""),
        }
        self._touch_state()
        self._update_last_button()

    def _update_last_button(self):
        btn = getattr(self, "btn_last", None)
        if btn is None:
            return
        state = SStore.load_state()
        remembered = getattr(self, "_remembered_source", None)
        if isinstance(remembered, dict) and remembered.get("path"):
            # Prefer in-memory path for the tooltip even before debounce flush.
            probe = {"source": remembered}
            ok = SStore.last_source_available(probe)
            path = SStore.source_path_from_state(probe)
        else:
            ok = SStore.last_source_available(state)
            path = SStore.source_path_from_state(state)
        btn.setEnabled(ok)
        # html_tooltip collapses whitespace inside each part — pass paragraphs
        # as separate args (same pattern as other Load Data buttons).
        if ok and path:
            btn.setToolTip(
                L.html_tooltip(
                    "Reload the **last** CSV / spreadsheet used with this plugin.",
                    "Also restores saved display settings when possible.",
                    path,
                )
            )
        else:
            btn.setToolTip(
                L.html_tooltip(
                    "Reload the **last** CSV / spreadsheet used with this plugin.",
                    "No saved file yet, or the file is missing.",
                )
            )

    def _restore_startup_prefs(self):
        """Restore chrome / Options prefs that do not need loaded data."""
        state = SStore.load_state()
        geom = SStore.load_geometry()
        if geom is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self.restoreGeometry(geom)
        if not state:
            return
        self._restoring_state = True
        try:
            ui = state.get("ui") or {}
            if isinstance(ui, dict):
                self._apply_ui_prefs(ui, with_data=False)
            style_path = str(state.get("style_path") or "")
            if style_path and os.path.isfile(style_path):
                self._load_style_path(style_path, announce=False)
            src = state.get("source")
            if isinstance(src, dict) and src.get("path"):
                self._remembered_source = dict(src)
        finally:
            self._restoring_state = False

    def _apply_ui_prefs(self, ui, with_data=False):
        if not isinstance(ui, dict):
            return
        dark = bool(ui.get("dark", True))
        self._set_switch("chk_dark", dark)
        self.ui_theme = "dark" if dark else "light"
        _set_ui_theme(self.ui_theme)
        self._apply_ui_theme()

        if ui.get("point_size") is not None and getattr(self, "sld_size", None):
            try:
                ps = max(0.0, min(10.0, float(ui["point_size"])))
            except (TypeError, ValueError):
                ps = 2.2
            self.point_size = ps
            self.sld_size.blockSignals(True)
            self.sld_size.setValue(max(0, min(1000, int(round(ps * 100.0)))))
            self.sld_size.blockSignals(False)
            self.lbl_size.setText("%.2f mm" % ps)

        self._set_combo_data(getattr(self, "cmb_point_shape", None), ui.get("point_shape"))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            data = self._combo_data(self.cmb_point_shape)
            if data is not None:
                self.point_shape = data
        self._set_combo_data(getattr(self, "cmb_point_dpi", None), ui.get("point_dpi"))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._point_screen_dpi = self._combo_data(self.cmb_point_dpi)

        self._set_switch("chk_point_info", ui.get("point_info", False))
        self.point_info = bool(ui.get("point_info", False))
        self._set_switch("chk_point_info_large", ui.get("point_info_large", False))
        self.point_info_large = bool(ui.get("point_info_large", False))

        if getattr(self, "sld_arrow", None) is not None and ui.get("arrow_slider") is not None:
            with suppress(TypeError, ValueError):
                self.sld_arrow.blockSignals(True)
                self.sld_arrow.setValue(int(ui["arrow_slider"]))
                self.sld_arrow.blockSignals(False)
                self.arrow_size = L.arrow_mm_from_slider(self.sld_arrow.value())
                self.lbl_arrow.setText("%.2f mm" % self.arrow_size)

        self._set_switch("chk_vector_fixed", ui.get("vector_fixed", False))
        self.vector_fixed = bool(ui.get("vector_fixed", False))
        if getattr(self, "spn_vector_len", None) is not None and ui.get("vector_len_cm") is not None:
            with suppress(TypeError, ValueError):
                self.spn_vector_len.blockSignals(True)
                self.spn_vector_len.setValue(float(ui["vector_len_cm"]))
                self.spn_vector_len.blockSignals(False)
                self.vector_len_cm = float(self.spn_vector_len.value())

        self._set_switch("chk_adaptive", ui.get("adaptive", False))
        self._set_switch("chk_axis_grid", ui.get("axis_grid", True))
        if getattr(self, "chk_axis_grid", None) is not None:
            self.chk_axis_grid._user_set = bool(ui.get("axis_grid_user", False))
            self.axis_grid = bool(self.chk_axis_grid.isChecked())
        self._set_switch("chk_square_grid", ui.get("square_grid", False))
        if getattr(self, "chk_square_grid", None) is not None:
            self.chk_square_grid._user_set = bool(ui.get("square_grid_user", False))
            self.square_grid = bool(self.chk_square_grid.isChecked())
        self._set_combo_data(getattr(self, "cmb_z_step", None), ui.get("z_step"))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.z_step = self._combo_data(self.cmb_z_step)

        if ui.get("z_stretch_factor") is not None and getattr(self, "spn_z_stretch", None):
            with suppress(TypeError, ValueError):
                self.spn_z_stretch.blockSignals(True)
                self.spn_z_stretch.setValue(float(ui["z_stretch_factor"]))
                self.spn_z_stretch.blockSignals(False)
                self.z_stretch_factor = float(self.spn_z_stretch.value())
        self._set_switch("chk_z_stretch", ui.get("z_stretch", False))
        self.z_stretch_on = bool(ui.get("z_stretch", False))
        if getattr(self, "spn_z_stretch", None) is not None:
            self.spn_z_stretch.setEnabled(self.z_stretch_on)
        if getattr(self, "btn_z_stretch_reset", None) is not None:
            self.btn_z_stretch_reset.setEnabled(self.z_stretch_on)

        self._set_switch("chk_cross_hover", ui.get("cross_hover", False))
        self.cross_hover_on = bool(ui.get("cross_hover", False))
        self._set_switch("chk_find_or", ui.get("find_or", False))

        dens_mode = str(ui.get("dens_mode") or "heatmap")
        dens_fill = str(ui.get("dens_fill") or "bands")
        mode_btn = {
            "heatmap": getattr(self, "btn_dens_heat", None),
            "contours": getattr(self, "btn_dens_iso", None),
            "both": getattr(self, "btn_dens_both", None),
        }.get(dens_mode)
        if mode_btn is not None:
            mode_btn.blockSignals(True)
            mode_btn.setChecked(True)
            mode_btn.blockSignals(False)
            self.density_mode = dens_mode
        fill_btn = {
            "cloud": getattr(self, "btn_dens_cloud", None),
            "bands": getattr(self, "btn_dens_bands", None),
        }.get(dens_fill)
        if fill_btn is not None:
            fill_btn.blockSignals(True)
            fill_btn.setChecked(True)
            fill_btn.blockSignals(False)
            self.density_fill = dens_fill
        if getattr(self, "sld_dens_width", None) is not None and ui.get("dens_width") is not None:
            with suppress(TypeError, ValueError):
                self.sld_dens_width.blockSignals(True)
                self.sld_dens_width.setValue(int(ui["dens_width"]))
                self.sld_dens_width.blockSignals(False)
                self.lbl_dens_width.setText("%.2f mm" % (self.sld_dens_width.value() / 100.0))
        self._load_custom_colors_to_buttons(
            ui.get("dens_custom_lo"), ui.get("dens_custom_hi"),
        )
        dens_scheme = ui.get("dens_scheme")
        if dens_scheme is not None:
            dens_scheme = D.resolve_scheme(dens_scheme)
        self._set_combo_data(getattr(self, "cmb_dens_scheme", None), dens_scheme)
        self._refresh_scheme_icons()
        self._set_combo_data(getattr(self, "cmb_dens_kernel", None), ui.get("dens_kernel"))
        self._sync_custom_color_row()
        for attr, key in (
            ("spn_dens_radius", "dens_radius"),
            ("spn_dens_cell", "dens_cell"),
            ("spn_dens_levels", "dens_levels"),
            ("spn_dens_min", "dens_min"),
            ("spn_dens_max", "dens_max"),
            ("spn_profile_wide", "profile_wide_cm"),
        ):
            spn = getattr(self, attr, None)
            if spn is None or ui.get(key) is None:
                continue
            with suppress(TypeError, ValueError):
                spn.blockSignals(True)
                spn.setValue(float(ui[key]) if attr != "spn_dens_levels" else int(ui[key]))
                spn.blockSignals(False)
        if getattr(self, "spn_profile_wide", None) is not None:
            self._profile_wide_cm = float(self.spn_profile_wide.value())
        self._set_switch("chk_dens_labels", ui.get("dens_labels", False))
        self._set_switch("chk_dens_invert", ui.get("dens_invert", False))
        self._dens_params_user = bool(ui.get("dens_params_user", False))
        self._dens_stretch_user = bool(ui.get("dens_stretch_user", False))

        if with_data:
            self._set_switch("chk_size", ui.get("size", False))
            self._set_switch("chk_size_transparent", ui.get("size_transparent", False))
            self._sync_size_transparent_enabled()
            mode = str(ui.get("draw_mode") or "points")
            if mode in ("points", "vectors", "both", "none"):
                self._select_draw_mode(mode)
                self._user_picked_draw = bool(ui.get("user_picked_draw", True))

    def _load_style_path(self, path, announce=True):
        if not path or not os.path.isfile(path):
            return False
        try:
            book = SF.load_style_file(path)
        except (OSError, UnicodeError, ValueError, TypeError) as exc:
            if announce:
                QMessageBox.warning(self, "Style", str(exc))
            return False
        self._style_book = book
        if getattr(self, "btn_style_clear", None) is not None:
            self.btn_style_clear.setEnabled(True)
        if self.source is not None:
            self._rebuild_group_buttons()
            if self.line_layer is not None:
                self._style_vector_lines()
            self.schedule_filter()
        if announce:
            msg = SF.summary_message(book, self.group_field if self.source else None)
            self.iface.messageBar().pushInfo("ARSYSplotQGIS", msg)
        self._touch_state()
        return True

    def _apply_session_after_attach(self, session):
        """Re-apply groups/filters/colours/refits after Last reload."""
        if not isinstance(session, dict) or self.source is None:
            return
        self._restoring_state = True
        try:
            ui = session.get("ui") or {}
            if isinstance(ui, dict):
                self._apply_ui_prefs(ui, with_data=True)

            style_path = str(session.get("style_path") or "")
            if style_path and os.path.isfile(style_path):
                self._load_style_path(style_path, announce=False)
            else:
                # Sample convenience: sibling .colors next to last file.
                src = session.get("source") or {}
                if str(src.get("kind") or "") == "sample" and os.path.isfile(
                    importer.SAMPLE_COLORS
                ):
                    self._load_style_path(importer.SAMPLE_COLORS, announce=False)

            groups = session.get("groups") or {}
            if isinstance(groups, dict):
                field = str(groups.get("field") or "").strip()
                if field and getattr(self, "cmb_group", None) is not None:
                    idx = self.cmb_group.findText(field)
                    if idx >= 0:
                        self.cmb_group.blockSignals(True)
                        self.cmb_group.setCurrentIndex(idx)
                        self.cmb_group.blockSignals(False)
                        self.group_field = field
                        self._rebuild_group_buttons()
                before = groups.get("before_none") or []
                self._group_before_none = set(str(v) for v in before) or None
                active = groups.get("active")
                if groups.get("none"):
                    if active:
                        self._group_before_none = set(str(v) for v in active)
                    self._apply_group_visibility(set())
                elif isinstance(active, list):
                    want = set(str(v) for v in active)
                    if want:
                        self._apply_group_visibility(want)
                    else:
                        self._set_all_groups(True)
                else:
                    self._set_all_groups(True)

            self._apply_filter_spans(session.get("filter_span"))

            ref = session.get("refits") or {}
            if isinstance(ref, dict):
                self._set_combo_data(getattr(self, "cmb_refit_line", None), ref.get("line"))
                self._set_combo_data(getattr(self, "cmb_refit_node", None), ref.get("node"))
                if getattr(self, "spn_refit_node_dim", None) is not None and ref.get("node_dim") is not None:
                    with suppress(TypeError, ValueError):
                        self.spn_refit_node_dim.blockSignals(True)
                        self.spn_refit_node_dim.setValue(float(ref["node_dim"]))
                        self.spn_refit_node_dim.blockSignals(False)
                if getattr(self, "spn_refit_arrow", None) is not None and ref.get("arrow") is not None:
                    with suppress(TypeError, ValueError):
                        self.spn_refit_arrow.blockSignals(True)
                        self.spn_refit_arrow.setValue(float(ref["arrow"]))
                        self.spn_refit_arrow.blockSignals(False)
                self._set_switch("chk_refit_direction", ref.get("direction", True))
                self._set_switch("chk_refit_node_black", ref.get("black", False))
                rpath = str(ref.get("path") or "")
                if rpath and os.path.isfile(rpath):
                    vis = ref.get("visible")
                    self._load_refits_from_path(
                        rpath,
                        visible=set(str(v) for v in vis) if isinstance(vis, list) else None,
                        announce=False,
                    )
                self._set_switch("chk_refits_on", ref.get("on", True))
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._on_refit_style_changed()

            # Size / grids that need enabled widgets after attach.
            if isinstance(ui, dict):
                if ui.get("size") and getattr(self, "chk_size", None) is not None:
                    if self.chk_size.isEnabled():
                        self._set_switch("chk_size", True)
                        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                            self._on_size_toggled(True)
                if ui.get("size_transparent"):
                    self._set_switch("chk_size_transparent", True)
                if ui.get("vector_fixed") and getattr(self, "chk_vector_fixed", None):
                    self._set_switch("chk_vector_fixed", True)
                    self.vector_fixed = True
                    if getattr(self, "spn_vector_len", None) is not None:
                        self.spn_vector_len.setEnabled(True)
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        self._on_vector_fixed_toggled(True)
                if ui.get("point_info"):
                    self._set_switch("chk_point_info", True)
                    self.point_info = True
                    if getattr(self, "chk_point_info_large", None) is not None:
                        self.chk_point_info_large.setEnabled(True)
                if ui.get("z_stretch"):
                    self._set_switch("chk_z_stretch", True)
                    self.z_stretch_on = True
                    if getattr(self, "spn_z_stretch", None) is not None:
                        self.spn_z_stretch.setEnabled(True)
                    if getattr(self, "btn_z_stretch_reset", None) is not None:
                        self.btn_z_stretch_reset.setEnabled(True)
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        self._on_z_stretch_toggled(True)
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._apply_grid_options()
                    self._apply_z_step()
                    self._apply_point_sizes(for_paper=False)

            self._apply_filters_now()
            if bool(ui.get("adaptive")) if isinstance(ui, dict) else False:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._on_adaptive_toggled(True)
        finally:
            self._restoring_state = False
            self._touch_state()

    def load_last(self):
        """Reload the last CSV/spreadsheet and restore saved display state."""
        state = SStore.load_state() or {}
        remembered = getattr(self, "_remembered_source", None)
        if isinstance(remembered, dict) and remembered.get("path"):
            src = dict(remembered)
            # Merge UI snapshot from disk so Last restores toggles too.
            state = dict(state)
            state["source"] = src
        else:
            src = state.get("source") or {}
        path = str(src.get("path") or "").strip()
        if not path or not os.path.isfile(path):
            QMessageBox.information(
                self,
                "Last",
                "No previous file is saved, or it is no longer available.",
            )
            self._update_last_button()
            return
        mapping = {
            "path": path,
            "sheet": str(src.get("sheet") or ""),
            "x": str(src.get("x") or ""),
            "y": str(src.get("y") or ""),
            "z": str(src.get("z") or ""),
            "p2x": str(src.get("p2x") or ""),
            "p2y": str(src.get("p2y") or ""),
            "p2z": str(src.get("p2z") or ""),
            "p3x": str(src.get("p3x") or ""),
            "p3y": str(src.get("p3y") or ""),
            "p3z": str(src.get("p3z") or ""),
            "orient": str(src.get("orient") or ""),
            "pendent": str(src.get("pendent") or ""),
        }
        if not mapping["x"] or not mapping["y"]:
            QMessageBox.warning(
                self,
                "Last",
                "The saved import mapping is incomplete. Use Import again.",
            )
            return
        label = os.path.basename(path)
        sheet = mapping.get("sheet") or ""
        if sheet:
            label = "%s · %s" % (label, sheet)
        self._session_restore = dict(state)
        try:
            with _qgis_busy("ARSYSplotQGIS: loading last file"):
                layer, skipped = importer.build_pointz_layer(
                    path,
                    mapping["x"],
                    mapping["y"],
                    mapping["z"],
                    p2x_field=mapping.get("p2x") or "",
                    p2y_field=mapping.get("p2y") or "",
                    p2z_field=mapping.get("p2z") or "",
                    p3x_field=mapping.get("p3x") or "",
                    p3y_field=mapping.get("p3y") or "",
                    p3z_field=mapping.get("p3z") or "",
                    orient_field=mapping.get("orient") or "",
                    pendent_field=mapping.get("pendent") or "",
                    sheet=sheet,
                )
                self._remember_source(src.get("kind") or "import", mapping)
                self._attach_source(layer, label)
        except Exception as exc:
            self._session_restore = None
            QMessageBox.warning(self, "Last", str(exc))
            return
        session = self._session_restore
        self._session_restore = None
        self._apply_session_after_attach(session)
        extra = " (%d rows skipped)" % skipped if skipped else ""
        self.iface.messageBar().pushInfo(
            "ARSYSplotQGIS",
            "Loaded last file: %d points%s." % (layer.featureCount(), extra),
        )
        self._save_plugin_state()

    def _on_theme_toggled(self, checked):
        self.ui_theme = "dark" if checked else "light"
        self._apply_ui_theme()
        self._touch_state()

    def _root_stylesheet(self):
        t = UI_THEME
        spin_up = os.path.join(ICONS_DIR, "spin_up.svg").replace("\\", "/")
        spin_down = os.path.join(ICONS_DIR, "spin_down.svg").replace("\\", "/")
        return (
            "QMainWindow, QWidget { background:%(bg)s; color:%(ink)s; font-size:12px; }"
            "QPushButton { background:%(btn)s; color:%(ink)s;"
            "  border:1px solid %(btn_border)s; border-radius:6px; padding:4px 8px; }"
            "QPushButton:hover { background:%(btn_hover)s; }"
            "QPushButton:disabled { color:%(disabled)s; }"
            "QLineEdit, QAbstractSpinBox, QSpinBox, QDoubleSpinBox, QComboBox {"
            "  background:%(btn)s; color:%(ink)s;"
            "  border:1px solid %(btn_border)s; padding:2px 4px;"
            "  selection-background-color:%(accent)s; selection-color:#fff8ee; }"
            "QAbstractSpinBox { padding:2px 18px 2px 4px; }"
            "QAbstractSpinBox QLineEdit, QSpinBox QLineEdit, QDoubleSpinBox QLineEdit {"
            "  background:%(btn)s; color:%(ink)s; border:none; }"
            "QComboBox QAbstractItemView { background:%(btn)s; color:%(ink)s;"
            "  selection-background-color:%(accent)s; }"
            "QDoubleSpinBox::up-button, QSpinBox::up-button,"
            "QDoubleSpinBox::down-button, QSpinBox::down-button {"
            "  subcontrol-origin: border; width:16px; background:%(spin_btn)s;"
            "  border:none; }"
            "QDoubleSpinBox::up-button, QSpinBox::up-button {"
            "  subcontrol-position: top right; }"
            "QDoubleSpinBox::down-button, QSpinBox::down-button {"
            "  subcontrol-position: bottom right; }"
            "QDoubleSpinBox::up-button:hover, QSpinBox::up-button:hover,"
            "QDoubleSpinBox::down-button:hover, QSpinBox::down-button:hover {"
            "  background:%(accent)s; }"
            "QDoubleSpinBox::up-arrow, QSpinBox::up-arrow {"
            '  image: url("%(spin_up)s"); width:8px; height:5px; }'
            "QDoubleSpinBox::down-arrow, QSpinBox::down-arrow {"
            '  image: url("%(spin_down)s"); width:8px; height:5px; }'
            "QPushButton:checked { background:%(accent)s; border-color:%(accent_border)s; }"
            "QGroupBox { border:1px solid %(group_border)s; border-radius:6px;"
            "  margin-top:10px; background:%(bg)s; }"
            "QGroupBox::title { subcontrol-origin: margin; left:8px; padding:0 4px; }"
            "QTabWidget { background:%(bg)s; border:none; }"
            "QTabWidget::pane { border:1px solid %(group_border)s;"
            "  border-top:1px solid %(group_border)s;"
            "  border-radius:0 0 4px 4px; top:-1px; background:%(bg)s;"
            "  padding:0; margin:0; }"
            # Native QTabBar base line is often white under QGIS — suppress it.
            "QTabBar { background:%(bg)s; border:none; }"
            # Options tabs: translucent green (same family as Refit Point info).
            "QTabWidget#arsysOptTabs QTabBar::tab {"
            "  background:rgba(46,125,50,0.32); color:%(ink)s;"
            "  border:1px solid rgba(165,214,167,0.55); border-bottom:none;"
            "  border-top-left-radius:4px; border-top-right-radius:4px;"
            "  padding:3px 5px; margin-right:1px; margin-bottom:0;"
            "  min-width:0; }"
            "QTabWidget#arsysOptTabs QTabBar::tab:selected {"
            "  background:rgba(46,125,50,0.78); color:#ffffff;"
            "  border:1px solid rgba(165,214,167,0.95);"
            "  border-bottom:1px solid rgba(46,125,50,0.78);"
            "  margin-bottom:-1px; padding-bottom:4px; }"
            "QTabWidget#arsysOptTabs QTabBar::tab:hover:!selected {"
            "  background:rgba(46,125,50,0.48); }"
            # Fallback for any other tab bars in the dock.
            "QTabBar::tab { background:%(btn)s; color:%(ink)s;"
            "  border:1px solid %(btn_border)s; border-bottom:none;"
            "  border-top-left-radius:4px; border-top-right-radius:4px;"
            "  padding:3px 5px; margin-right:1px; margin-bottom:0;"
            "  min-width:0; }"
            "QTabBar::tab:selected { background:%(accent)s; color:#fff8ee;"
            "  border:1px solid %(accent_border)s; border-bottom:1px solid %(accent)s;"
            "  margin-bottom:-1px; padding-bottom:4px; }"
            "QTabBar::tab:hover:!selected { background:%(btn_hover)s; }"
            "QScrollArea { border: none; background:%(bg)s; }"
            "QScrollBar:vertical {"
            "  background:transparent; width:8px; margin:2px 1px 2px 0; }"
            "QScrollBar:horizontal {"
            "  background:transparent; height:8px; margin:0 2px 1px 2px; }"
            "QScrollBar::handle:vertical, QScrollBar::handle:horizontal {"
            "  background:%(btn_border)s; border-radius:4px; min-height:20px; min-width:20px; }"
            "QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {"
            "  background:%(accent)s; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,"
            "QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {"
            "  width:0; height:0; border:none; background:none; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical,"
            "QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {"
            "  background:transparent; }"
            "QTableWidget#arsysFindTable {"
            "  background:%(btn)s; color:%(ink)s;"
            "  alternate-background-color:%(panel)s;"
            "  border:1px solid %(btn_border)s; gridline-color:%(btn_border)s;"
            "  selection-background-color:%(accent)s; selection-color:#fff8ee;"
            "  font-size:11px; }"
            "QTableWidget#arsysFindTable::item {"
            "  padding:2px 5px; color:%(ink)s; background:%(btn)s; }"
            "QTableWidget#arsysFindTable::item:alternate {"
            "  background:%(panel)s; color:%(ink)s; }"
            "QTableWidget#arsysFindTable::item:selected {"
            "  background:%(accent)s; color:#fff8ee; }"
            "QTableWidget#arsysFindTable QHeaderView::section {"
            "  background:%(panel)s; color:%(ink)s;"
            "  border:none; border-right:1px solid %(btn_border)s;"
            "  border-bottom:1px solid %(btn_border)s; padding:3px 5px;"
            "  font-size:10px; font-weight:600; }"
            "QSlider { background:transparent; }"
            "QSlider::groove:horizontal { background:%(groove)s; height:6px;"
            "  border-radius:3px; }"
            "QSlider::handle:horizontal { background:%(accent)s; width:12px;"
            "  margin:-4px 0; border-radius:6px; }"
            "QSlider::groove:horizontal:disabled { background:%(groove)s; }"
            "QSlider::handle:horizontal:disabled { background:%(disabled)s; }"
            + TOOLTIP_CSS
        ) % dict(t, spin_up=spin_up, spin_down=spin_down)

    def _style_editable_controls(self):
        """Palette + local sheets so QGIS does not leave white Base on first show."""
        pal = _theme_palette()
        self.setPalette(pal)
        if getattr(self, "_root", None) is not None:
            self._root.setPalette(pal)
        line_css = _spin_line_css()
        for widget in self.findChildren(QWidget):
            if isinstance(
                widget,
                (
                    QAbstractSpinBox,
                    QSpinBox,
                    QDoubleSpinBox,
                    QComboBox,
                    QSlider,
                    QTableWidget,
                    QScrollArea,
                ),
            ):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    widget.setPalette(pal)
                    widget.setAutoFillBackground(True)
            if isinstance(widget, QTableWidget):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    widget.horizontalHeader().setPalette(pal)
                    widget.viewport().setPalette(pal)
                    widget.viewport().setAutoFillBackground(True)
            if isinstance(widget, QScrollArea):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    vp = widget.viewport()
                    if vp is not None:
                        vp.setPalette(pal)
                        vp.setAutoFillBackground(True)
            if isinstance(widget, QAbstractSpinBox):
                if widget.objectName() == "arsysClipSpin":
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        widget.setStyleSheet(_clip_spin_css())
                        _fit_clip_spin_width(widget)
                    continue
                line = widget.lineEdit()
                if line is not None:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        line.setPalette(pal)
                        line.setStyleSheet(line_css)

    def _apply_ui_theme(self):
        _set_ui_theme(self.ui_theme)
        global COMPACT_BTN_CSS
        COMPACT_BTN_CSS = compact_btn_css()
        sheet = self._root_stylesheet()
        self.setStyleSheet(sheet)
        if getattr(self, "_root", None) is not None:
            self._root.setStyleSheet(sheet)
        self._style_editable_controls()
        if getattr(self, "_lab_load", None) is not None:
            self._lab_load.setStyleSheet(
                "#arsysLoadDataLabel { color:%s; background:transparent; border:none;"
                "  padding:0; margin:0; }" % UI_THEME["ink"]
            )
        if getattr(self, "lbl_profile_status", None) is not None:
            self.lbl_profile_status.setStyleSheet(
                "color:%s;" % UI_THEME.get("muted", "#8a8178")
            )
        if getattr(self, "lbl_refits_file", None) is not None:
            self.lbl_refits_file.setStyleSheet(
                "color:%s;" % UI_THEME.get("muted", "#8a8178")
            )
        css = compact_btn_css()
        ink = UI_THEME.get("ink", "#fff5e6")
        for btn in (
            getattr(self, "btn_dens_auto", None),
            getattr(self, "btn_dens_cut", None),
            getattr(self, "btn_dens_heat", None),
            getattr(self, "btn_dens_iso", None),
            getattr(self, "btn_dens_both", None),
            getattr(self, "btn_dens_cloud", None),
            getattr(self, "btn_dens_bands", None),
            getattr(self, "btn_draw_points", None),
            getattr(self, "btn_draw_vectors", None),
            getattr(self, "btn_draw_both", None),
            getattr(self, "btn_draw_none", None),
            getattr(self, "btn_help", None),
            getattr(self, "btn_import", None),
            getattr(self, "btn_sample", None),
            getattr(self, "btn_last", None),
            getattr(self, "btn_use", None),
            getattr(self, "btn_to_qgis", None),
            getattr(self, "btn_profile_csv", None),
            getattr(self, "btn_profile_to_qgis", None),
            getattr(self, "btn_style", None),
            getattr(self, "btn_style_clear", None),
            getattr(self, "btn_refits_load", None),
            getattr(self, "btn_refits_all", None),
            getattr(self, "btn_refits_none", None),
            getattr(self, "btn_profile_new", None),
            getattr(self, "btn_reset", None),
            getattr(self, "btn_redraw", None),
            getattr(self, "btn_z_stretch_reset", None),
            getattr(self, "btn_3d", None),
            getattr(self, "btn_measure", None),
            getattr(self, "btn_recalc_angles", None),
        ):
            if btn is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    btn.setStyleSheet(css)
                name = getattr(btn, "_arsys_icon", None)
                if name:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        sz = btn.iconSize().width() or 18
                        btn.setIcon(_themed_icon(name, ink, sz))
        for pane in (
            getattr(self, "plan", None),
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            if pane is not None:
                pane.apply_theme()
        if getattr(self, "_filters_panel", None) is not None:
            t = UI_THEME
            self._filters_panel.setStyleSheet(
                "background:%s; %s" % (t["panel"], TOOLTIP_CSS)
            )
            self._filters_lab.setStyleSheet("color:%s;" % t["muted"])
            self._style_coord_labels()
        if getattr(self, "_dens_scale", None) is not None:
            self._dens_scale.setStyleSheet(TOOLTIP_CSS)
            self._dens_scale.update()
        ink = UI_THEME.get("ink", "#fff5e6")
        for lab in (
            getattr(self, "lbl_dens_c0", None),
            getattr(self, "lbl_dens_c1", None),
        ):
            if lab is not None:
                lab.setStyleSheet("color:%s;" % ink)
        for rng in (
            getattr(self, "rng_x", None),
            getattr(self, "rng_y", None),
            getattr(self, "rng_z", None),
        ):
            if rng is not None:
                rng.apply_theme()
        # Filter group uses the global QGroupBox sheet from _root_stylesheet.
        for win in list(getattr(self, "_zoom_windows", {}).values()):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                win.apply_theme()
        for sw in (
            getattr(self, "chk_dark", None),
            getattr(self, "chk_group_none", None),
            getattr(self, "chk_adaptive", None),
            getattr(self, "chk_size", None),
            getattr(self, "chk_size_transparent", None),
            getattr(self, "chk_z_stretch", None),
            getattr(self, "chk_cross_hover", None),
            getattr(self, "chk_vector_fixed", None),
            getattr(self, "chk_point_info", None),
            getattr(self, "chk_point_info_large", None),
            getattr(self, "chk_axis_grid", None),
            getattr(self, "chk_square_grid", None),
            getattr(self, "chk_find_or", None),
            getattr(self, "chk_dens_labels", None),
            getattr(self, "chk_dens_invert", None),
            getattr(self, "chk_refits_on", None),
            getattr(self, "chk_refit_direction", None),
            getattr(self, "chk_refit_node_black", None),
        ):
            if sw is not None:
                sw.update()
        if getattr(self, "_point_info_card", None) is not None:
            _kind = getattr(self, "_hover_kind", None)
            self._point_info_card.apply_theme(
                "refit" if _kind == "refit" else "point"
            )
        self._style_find_table()
        self._style_find_detail()
        tabs = getattr(self, "opt_tabs", None)
        if tabs is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pal = _theme_palette()
                tabs.setPalette(pal)
                tabs.setAutoFillBackground(True)
                bar = tabs.tabBar()
                if bar is not None:
                    bar.setDrawBase(False)
                    bar.setPalette(pal)
                    bar.setAutoFillBackground(True)
        # Black switch: remountings follow canvas chrome (dark → white).
        if (
            getattr(self, "refit_layer", None) is not None
            and self._refit_node_black()
        ):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._apply_refit_style(refresh=True)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._refresh_open_3d()
        # Isolines follow canvas chrome: dark → white, light → black.
        if getattr(self, "density_on", False) and getattr(self, "_density", None):
            with_heat = self.density_mode in ("heatmap", "both")
            mm = self._isoline_width() if hasattr(self, "_isoline_width") else 0.15
            for pair in self._density.values():
                _rst, ctr = D.split_pair(pair)
                if ctr is not None:
                    D.style_contours(
                        ctr,
                        with_heatmap=with_heat,
                        scheme=self._density_scheme()
                        if hasattr(self, "_density_scheme")
                        else "arsys",
                        labels=self._density_labels_on()
                        if hasattr(self, "_density_labels_on")
                        else False,
                        width=mm,
                        invert=self._density_invert()
                        if hasattr(self, "_density_invert")
                        else False,
                        theme_name=UI_THEME.get("name"),
                    )
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self.plan.canvas.refresh()
                self.longp.canvas.refresh()
                self.transp.canvas.refresh()
                self._refresh_zooms()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            view3d.apply_open_theme(self.iface, self.ui_theme)
        tip = tooltip_palette()
        _retint_html_tooltips(self, tip["ink"], tip["bg"])
        if getattr(self, "_root", None) is not None:
            _retint_html_tooltips(self._root, tip["ink"], tip["bg"])
        # Pane / zoom / Resources keep local sheets — refresh tip colours there too.
        for pane in (
            getattr(self, "plan", None),
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            if pane is not None:
                _retint_html_tooltips(pane, tip["ink"], tip["bg"])
        for win in list(getattr(self, "_zoom_windows", {}).values()):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                _retint_html_tooltips(win, tip["ink"], tip["bg"])
        for rng in (
            getattr(self, "rng_x", None),
            getattr(self, "rng_y", None),
            getattr(self, "rng_z", None),
        ):
            if rng is not None:
                _retint_html_tooltips(rng, tip["ink"], tip["bg"])
        if getattr(self, "_dens_scale", None) is not None:
            _retint_html_tooltips(self._dens_scale, tip["ink"], tip["bg"])
        if getattr(self, "_filters_panel", None) is not None:
            _retint_html_tooltips(self._filters_panel, tip["ink"], tip["bg"])
        # Theme / stylesheet can change QGroupBox sizeHint — re-align the row.
        QTimer.singleShot(0, self._sync_resources_tool_row)

    def _make_side(self):
        side = QWidget()
        side.setObjectName("arsysSide")
        side.setMinimumWidth(260)
        side.setMaximumWidth(360)
        self._side = side
        col = QVBoxLayout(side)
        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        self._title_lab = QLabel("ARSYSplot<strong>QGIS</strong>")
        self._title_lab.setTextFormat(Qt.TextFormat.RichText)
        self._title_lab.setStyleSheet("font-size:16px;")
        title_row.addWidget(self._title_lab, 1)
        self.btn_help = QPushButton("?")
        self.btn_help.setFixedSize(22, 22)
        self.btn_help.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_help.setToolTip(
            L.html_tooltip(
                "**Help** — how to use the plugin.",
                "Same guide as Help → Plugins → ARSYSplotQGIS.",
            )
        )
        self.btn_help.setStyleSheet(compact_btn_css())
        self.btn_help.clicked.connect(self.show_help)
        title_row.addWidget(self.btn_help)
        self.chk_dark = ToggleSwitch("Dark")
        self.chk_dark.setChecked(True)
        self.chk_dark.setToolTip(
            L.html_tooltip(
                "**Dark / Light** workspace chrome, canvases and axes.",
                "Export PNG stays on a white paper background.",
            )
        )
        self.chk_dark.toggled.connect(self._on_theme_toggled)
        title_row.addWidget(self.chk_dark)
        col.addLayout(title_row)

        self.lbl_file = QLabel("No layer")
        self.lbl_count = QLabel("0 / 0 points")
        col.addWidget(self.lbl_file)
        col.addWidget(self.lbl_count)

        src_row = QHBoxLayout()
        src_row.setSpacing(4)
        src_row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self._lab_load = QLabel("Load\nData")
        self._lab_load.setObjectName("arsysLoadDataLabel")
        self._lab_load.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = QFont()
        font.setPixelSize(12)
        self._lab_load.setFont(font)
        self._lab_load.setAutoFillBackground(False)
        self._lab_load.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        fm = self._lab_load.fontMetrics()
        try:
            text_w = max(fm.horizontalAdvance("Load"), fm.horizontalAdvance("Data"))
        except AttributeError:
            text_w = max(fm.width("Load"), fm.width("Data"))
        src_h = max(fm.lineSpacing() * 2 + 4, 34)
        self._lab_load.setFixedSize(QSize(text_w + 6, src_h))
        src_row.addWidget(self._lab_load)
        self.btn_import = _source_icon_button(
            "import.svg",
            "Import **CSV** or spreadsheet (**xlsx / ods / xls**) ",
            src_h,
        )
        self.btn_import.clicked.connect(self.import_csv)
        self.btn_sample = _source_icon_button(
            "sample.svg",
            "Load a sample dataset",
            src_h,
        )
        self.btn_sample.clicked.connect(self.load_sample)
        self.btn_last = _source_icon_button(
            "last.svg",
            "Reload the **last** CSV / spreadsheet used with this plugin",
            src_h,
        )
        self.btn_last.clicked.connect(self.load_last)
        self.btn_last.setEnabled(False)
        self.btn_use = _source_icon_button(
            "layer.svg",
            "Use the selected QGIS **point layer**. Copies attributes, colours, size",
            src_h,
        )
        self.btn_use.clicked.connect(self.use_selected_layer)
        src_row.addWidget(self.btn_import, 1)
        src_row.addWidget(self.btn_sample, 1)
        src_row.addWidget(self.btn_use, 1)
        src_row.addWidget(self.btn_last, 1)
        col.addLayout(src_row)

        gbox = QGroupBox("Group")
        gcol = QVBoxLayout(gbox)
        self.cmb_group = QComboBox()
        self.cmb_group.setToolTip(
            L.html_tooltip(
                "**Field** used to colour and filter objects",
            )
        )
        self.cmb_group.currentTextChanged.connect(self._on_group_field)
        field_row = QHBoxLayout()
        field_row.setSpacing(6)
        field_lab = QLabel("Field")
        field_lab.setBuddy(self.cmb_group)
        field_row.addWidget(field_lab)
        field_row.addWidget(self.cmb_group, 1)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.chk_group_none = ToggleSwitch("None")
        self.chk_group_none.setChecked(False)
        self.chk_group_none.setToolTip(
            L.html_tooltip(
                "**None** On — hide every group.",
                "**None** Off — show every group.",
            )
        )
        self.chk_group_none.toggled.connect(self._on_group_none_toggled)
        self.btn_style = QPushButton("Load colours…")
        self.btn_style.setToolTip(
            L.html_tooltip(
                "Load a **.colors** file.",
                "See help for **.colors** file format",
            )
        )
        self.btn_style.clicked.connect(self.load_style_file)
        self.btn_style_clear = QPushButton("Clear")
        self.btn_style_clear.setToolTip(
            L.html_tooltip(
                "Drop the loaded **``.colors``** book and restore auto / layer colours",
                "with the current Point model.",
            )
        )
        self.btn_style_clear.clicked.connect(self.clear_style_file)
        self.btn_style_clear.setEnabled(False)
        row.addWidget(self.chk_group_none, 0)
        row.addWidget(self.btn_style, 1)
        row.addWidget(self.btn_style_clear, 1)
        self.group_wrap = FlowHost()
        self.group_layout = FlowLayout(
            self.group_wrap, margin=0, h_spacing=3, v_spacing=2
        )
        scroll = QScrollArea()
        scroll.setObjectName("arsysGroupScroll")
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.group_wrap)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        # Height follows chips (see _fit_group_chip_area); do not eat blank space.
        scroll.setMinimumHeight(28)
        scroll.setMaximumHeight(220)
        self._group_scroll = scroll
        self._group_box = gbox
        gcol.addLayout(field_row)
        gcol.addLayout(row)
        gcol.addWidget(scroll, 0)
        gbox.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        # Group = content-sized; Options gets the leftover vertical space.
        col.addWidget(gbox, 0)

        opt = QGroupBox("Options")
        ocol = QVBoxLayout(opt)
        ocol.setContentsMargins(6, 10, 6, 6)
        ocol.setSpacing(6)
        self.opt_tabs = QTabWidget()
        self.opt_tabs.setObjectName("arsysOptTabs")
        # Document mode + QGIS palette paints a bright base line under the tabs.
        self.opt_tabs.setDocumentMode(False)
        self.opt_tabs.setTabPosition(QTabWidget.TabPosition.North)
        self.opt_tabs.tabBar().setDrawBase(False)
        self.opt_tabs.tabBar().setExpanding(False)
        self.opt_tabs.tabBar().setUsesScrollButtons(False)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            # Prefer ElideNone; tight padding keeps all four labels visible.
            self.opt_tabs.tabBar().setElideMode(Qt.TextElideMode.ElideNone)

        gen_page = QWidget()
        gopt = QVBoxLayout(gen_page)
        gopt.setContentsMargins(6, 8, 6, 6)
        gopt.setSpacing(6)

        def _gen_group(title):
            box = QGroupBox(title)
            lay = QVBoxLayout(box)
            lay.setContentsMargins(6, 10, 6, 6)
            lay.setSpacing(5)
            return box, lay

        def _switch_row(caption, switch):
            wrap = QWidget()
            row = QHBoxLayout(wrap)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            lab = QLabel(caption)
            lab.setStyleSheet("font-size:12px;")
            row.addWidget(lab, 0, Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(switch, 0, Qt.AlignmentFlag.AlignVCenter)
            row.addStretch(1)
            return wrap

        # Draw first (mode for points / vectors / both / none).
        draw_row = QHBoxLayout()
        draw_row.setSpacing(3)
        draw_row.addWidget(QLabel("Draw"))
        self.btn_draw_points = QPushButton("Points")
        self.btn_draw_vectors = QPushButton("Vectors")
        self.btn_draw_both = QPushButton("Both")
        self.btn_draw_none = QPushButton("None")
        self._draw_group = QButtonGroup(self)
        self._draw_group.setExclusive(True)
        for btn in (
            self.btn_draw_points,
            self.btn_draw_vectors,
            self.btn_draw_both,
            self.btn_draw_none,
        ):
            btn.setCheckable(True)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setStyleSheet(compact_btn_css())
            self._draw_group.addButton(btn)
        self.btn_draw_points.setChecked(True)
        self.btn_draw_points.setToolTip(
            L.html_tooltip(
                "**P1:** object centre.",
            )
        )
        self.btn_draw_vectors.setToolTip(
            L.html_tooltip(
                "**P2→P3** geometric axis after import (legacy P1→P2 if P3 missing).",
                "Arrow **sense** uses the improved method: adaptive flip from "
                "inclination when Δz points up and |Δz|/L is significant.",
            )
        )
        self.btn_draw_both.setToolTip(
            L.html_tooltip(
                "**Centre** and **axis** of each object.",
            )
        )
        self.btn_draw_none.setToolTip(
            L.html_tooltip(
                "**Hide** points and vectors so density is fully visible.",
            )
        )
        self.btn_draw_vectors.setEnabled(False)
        self.btn_draw_both.setEnabled(False)
        self.btn_draw_points.clicked.connect(lambda: self._set_draw_mode("points"))
        self.btn_draw_vectors.clicked.connect(lambda: self._set_draw_mode("vectors"))
        self.btn_draw_both.clicked.connect(lambda: self._set_draw_mode("both"))
        self.btn_draw_none.clicked.connect(lambda: self._set_draw_mode("none"))
        draw_row.addWidget(self.btn_draw_points)
        draw_row.addWidget(self.btn_draw_vectors)
        draw_row.addWidget(self.btn_draw_both)
        draw_row.addWidget(self.btn_draw_none)
        gopt.addLayout(draw_row)

        # Point: size, model, info cards.
        point_box, point_lay = _gen_group("Point")
        size_row = QHBoxLayout()
        size_row.addWidget(QLabel("Point size"))
        self.sld_size = QSlider(Qt.Orientation.Horizontal)
        # 0…1000 → 0.00…10.00 mm (0.01 mm); continuous drag, no tick stops.
        self.sld_size.setRange(0, 1000)
        self.sld_size.setSingleStep(1)
        self.sld_size.setPageStep(10)
        self.sld_size.setValue(220)
        self.sld_size.setTracking(True)
        self.sld_size.setTickPosition(QSlider.TickPosition.NoTicks)
        size_tip = L.html_tooltip(
            "Point diameter in **mm** on paper (range **0–10**). "
            "On screen: **mm → px** using the **DPI** selector beside Point model "
            "(Auto = 96)",
        )
        self.sld_size.setToolTip(size_tip)
        self.sld_size.valueChanged.connect(self._on_point_size)
        self.lbl_size = QLabel("2.20 mm")
        self.lbl_size.setToolTip(size_tip)
        self.lbl_size.setMinimumWidth(52)
        size_row.addWidget(self.sld_size, 1)
        size_row.addWidget(self.lbl_size)
        point_lay.addLayout(size_row)
        shape_row = QHBoxLayout()
        shape_row.addWidget(QLabel("Model"))
        self.cmb_point_shape = QComboBox()
        for sid, label in L.MARKER_SHAPES:
            self.cmb_point_shape.addItem(label, sid)
        idx = self.cmb_point_shape.findData(L.DEFAULT_MARKER)
        if idx >= 0:
            self.cmb_point_shape.setCurrentIndex(idx)
        self.cmb_point_shape.setToolTip(
            L.html_tooltip(
                "**Point model** — default marker for values without a .colors shape.",
                "A loaded .colors file (Load colours…) can set a shape per group value.",
                "Changing Model does not override shapes already set in that file.",
            )
        )
        self.cmb_point_shape.currentIndexChanged.connect(self._on_point_shape)
        shape_row.addWidget(self.cmb_point_shape, 1)
        shape_row.addWidget(QLabel("DPI"))
        self.cmb_point_dpi = QComboBox()
        self.cmb_point_dpi.addItem("Auto", None)
        for dpi in (12, 18, 24, 36, 48, 72, 96, 120):
            self.cmb_point_dpi.addItem("%d" % dpi, dpi)
        self.cmb_point_dpi.setCurrentIndex(0)
        self.cmb_point_dpi.setMinimumWidth(72)
        self.cmb_point_dpi.setToolTip(
            L.html_tooltip(
                "Screen **mm → px** reference (does not change paper mm).",
                "**Auto** = 96 DPI (default). Lower DPI → smaller on-screen points.",
            )
        )
        self.cmb_point_dpi.currentIndexChanged.connect(self._on_point_dpi)
        shape_row.addWidget(self.cmb_point_dpi)
        point_lay.addLayout(shape_row)
        self.chk_point_info = ToggleSwitch("")
        self.chk_point_info.setChecked(False)
        self.chk_point_info.setEnabled(False)
        self.chk_point_info.setToolTip(
            L.html_tooltip(
                "Hover a point to show a card with its attributes",
                "(coordinates, material, quadre, …).",
                "On a **refit** vertex: id, name, n and that node’s X/Y/Z.",
            )
        )
        self.chk_point_info.toggled.connect(self._on_point_info_toggled)
        self.chk_point_info_large = ToggleSwitch("")
        self.chk_point_info_large.setChecked(False)
        self.chk_point_info_large.setEnabled(False)
        self.chk_point_info_large.setToolTip(
            L.html_tooltip(
                "Excavation points: show **all** attributes on the card.",
                "Off: a short preferred list (id, quadre, material, P1, …).",
                "Refits: a remounting pill (name, n, each vertex as [x,y,z])",
                "instead of the hovered node’s X/Y/Z.",
            )
        )
        self.chk_point_info_large.toggled.connect(self._on_point_info_large_toggled)
        info_row = QHBoxLayout()
        info_row.setSpacing(8)
        info_row.addWidget(_switch_row("Point info", self.chk_point_info), 1)
        info_row.addWidget(_switch_row("Large info", self.chk_point_info_large), 1)
        point_lay.addLayout(info_row)
        self.chk_size = ToggleSwitch("")
        self.chk_size.setChecked(False)
        self.chk_size.setEnabled(False)
        self.chk_size.setToolTip(
            L.html_tooltip(
                "**Size** — real-size **box** from **llarg / ample / gruix** (mm).",
                "**P1** = centre of the base on the ground; **P2→P3** = long axis",
                "of that base face. **gruix** rises from the base into the object.",
                "Orientation from **G_orientacio** / **G_pendent** (or the vector);",
                "without angles/vector, axis-aligned footprint on P1.",
                "Requires those dim fields (or EN synonyms / sample long·large·depth).",
            )
        )
        self.chk_size.toggled.connect(self._on_size_toggled)
        self.chk_size_transparent = ToggleSwitch("")
        self.chk_size_transparent.setChecked(False)
        self.chk_size_transparent.setEnabled(False)
        self.chk_size_transparent.setToolTip(
            L.html_tooltip(
                "**Transparent** — when **Size** is On, draw the boxes with a",
                "semi-transparent fill so overlaps stay readable.",
                "**Off** (default): opaque fills on screen and on export.",
                "Export follows this switch whenever Size is On.",
            )
        )
        self.chk_size_transparent.toggled.connect(self._on_size_transparent_toggled)
        size_mode_row = QHBoxLayout()
        size_mode_row.setSpacing(8)
        size_mode_row.addWidget(_switch_row("Size", self.chk_size), 1)
        size_mode_row.addWidget(
            _switch_row("Transparent", self.chk_size_transparent), 1,
        )
        point_lay.addLayout(size_mode_row)
        gopt.addWidget(point_box)

        # Vector: arrow head + fixed shaft length.
        vec_box, vec_lay = _gen_group("Vector")
        arrow_row = QHBoxLayout()
        arrow_row.addWidget(QLabel("Arrow size"))
        self.sld_arrow = QSlider(Qt.Orientation.Horizontal)
        self.sld_arrow.setRange(0, L.ARROW_SLIDER_MAX)
        self.sld_arrow.setSingleStep(1)
        self.sld_arrow.setPageStep(5)
        self.sld_arrow.setValue(L.arrow_slider_from_mm(L.ARROW_MM_DEFAULT))
        self.sld_arrow.setTracking(True)
        self.sld_arrow.setEnabled(False)
        arrow_tip = L.html_tooltip(
            "Arrow-head size. Unit: **mm**. Fine steps at small sizes.",
        )
        self.sld_arrow.setToolTip(arrow_tip)
        self.sld_arrow.valueChanged.connect(self._on_arrow_size)
        self.lbl_arrow = QLabel("%.2f mm" % L.ARROW_MM_DEFAULT)
        self.lbl_arrow.setToolTip(arrow_tip)
        self.lbl_arrow.setMinimumWidth(52)
        arrow_row.addWidget(self.sld_arrow, 1)
        arrow_row.addWidget(self.lbl_arrow)
        vec_lay.addLayout(arrow_row)
        vec_row = QHBoxLayout()
        vec_row.setSpacing(6)
        self.chk_vector_fixed = ToggleSwitch("Fixed")
        self.chk_vector_fixed.setChecked(False)
        self.chk_vector_fixed.setEnabled(False)
        self.chk_vector_fixed.setToolTip(
            L.html_tooltip(
                "**Fixed** vector length. **On** = all shafts the same Length (cm).",
                "**Off** = real P2–P3 size in metres.",
                "Arrow **sense** uses the improved method (adaptive flip from "
                "inclination): geometric axis is still P2→P3 after import.",
            )
        )
        self.chk_vector_fixed.toggled.connect(self._on_vector_fixed_toggled)
        vec_row.addWidget(self.chk_vector_fixed, 0)
        vec_row.addWidget(QLabel("Length"))
        self.spn_vector_len = QDoubleSpinBox()
        self.spn_vector_len.setRange(0.5, 500.0)
        self.spn_vector_len.setDecimals(1)
        self.spn_vector_len.setSingleStep(1.0)
        self.spn_vector_len.setSuffix(" cm")
        self.spn_vector_len.setValue(L.VECTOR_LEN_CM_DEFAULT)
        self.spn_vector_len.setEnabled(False)
        self.spn_vector_len.setFixedWidth(88)
        self.spn_vector_len.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        self.spn_vector_len.setToolTip(
            L.html_tooltip(
                "Shaft length when **Fixed** is on. Unit: **centimetres** (map).",
                "Centred on P1 when present; direction follows the improved "
                "orientation sense. Arrow-head size stays under Arrow size.",
            )
        )
        self.spn_vector_len.valueChanged.connect(self._on_vector_len)
        vec_row.addWidget(self.spn_vector_len, 0)
        vec_row.addStretch(1)
        vec_lay.addLayout(vec_row)
        gopt.addWidget(vec_box)

        # View: frame + grids + Z step (sections).
        view_box, view_lay = _gen_group("View")
        self.chk_adaptive = ToggleSwitch("")
        self.chk_adaptive.setToolTip(
            L.html_tooltip(
                "**On:** zoom axes to the filtered cloud.",
                "**Off:** restore the original full-data axis frame.",
            )
        )
        self.chk_adaptive.toggled.connect(self._on_adaptive_toggled)
        frame_row = QHBoxLayout()
        frame_row.setSpacing(8)
        frame_row.addWidget(_switch_row("Adaptive frame", self.chk_adaptive), 1)
        frame_row.addStretch(1)
        view_lay.addLayout(frame_row)
        self.chk_axis_grid = ToggleSwitch("")
        self.chk_axis_grid.setChecked(True)
        self.chk_axis_grid.setEnabled(False)
        self.chk_axis_grid.setToolTip(
            L.html_tooltip(
                "**Metric grid** in metres: 1 m lines on Plan; metre and Z steps on the sections.",
                "Not the archaeological square labels (those are **Archaeological grid**).",
            )
        )
        self.chk_axis_grid.toggled.connect(self._on_axis_grid_toggled)
        self.chk_square_grid = ToggleSwitch("")
        self.chk_square_grid.setChecked(False)
        self.chk_square_grid.setEnabled(False)
        self.chk_square_grid.setToolTip(
            L.html_tooltip(
                "**Archaeological squares** from the **quadre** field (e.g. R16): letter on Y, number on X, at cell centres.",
                "Needs a valid quadre that matches the metre coordinates. Not the metric metre grid (**Axis grid**).",
            )
        )
        self.chk_square_grid.toggled.connect(self._on_square_grid_toggled)
        grid_row = QHBoxLayout()
        grid_row.setSpacing(8)
        grid_row.addWidget(_switch_row("Axis grid", self.chk_axis_grid), 1)
        grid_row.addWidget(_switch_row("Archaeological grid", self.chk_square_grid), 1)
        view_lay.addLayout(grid_row)
        z_row = QHBoxLayout()
        z_row.addWidget(QLabel("Z step"))
        self.cmb_z_step = QComboBox()
        for lab, val in (
            ("Auto", None),
            ("1 cm", 0.01),
            ("2 cm", 0.02),
            ("5 cm", 0.05),
            ("10 cm", 0.1),
            ("20 cm", 0.2),
            ("25 cm", 0.25),
            ("50 cm", 0.5),
            ("1 m", 1.0),
        ):
            self.cmb_z_step.addItem(lab, val)
        self.cmb_z_step.setEnabled(False)
        self.cmb_z_step.setToolTip(
            L.html_tooltip(
                "**Z** tick / grid spacing on sections (real metres).",
                "**Auto** picks a cm-friendly step from the visible range. Not the same as Stretch Z.",
            )
        )
        self.cmb_z_step.currentIndexChanged.connect(self._on_z_step)
        z_row.addWidget(self.cmb_z_step, 1)
        view_lay.addLayout(z_row)
        self.btn_3d = QPushButton("Open 3D view")
        self.btn_3d.setToolTip(
            L.html_tooltip(
                "Open the point cloud in a **separate 3D window** (orbit / zoom).",
                "Uses the plugin’s own viewer — **not** the QGIS 3D map view",
                "(more stable on QGIS 3.40).",
            )
        )
        self.btn_3d.clicked.connect(self.open_3d)
        self.btn_3d.setEnabled(False)
        view_lay.addWidget(self.btn_3d)
        gopt.addWidget(view_box)

        self.btn_redraw = QPushButton("Redraw")
        self.btn_redraw.setEnabled(False)
        self.btn_redraw.setToolTip(
            L.html_tooltip(
                "**Redraw:** close **Density** and **Profile** and show the loaded data.",
                "Also clears the Find **green ring** (keeps the query).",
                "Does not clear A/B, group filters, or General options.",
                "Opening the General tab alone leaves Density/Profile as they are.",
            )
        )
        self.btn_redraw.clicked.connect(self._on_redraw_loaded)
        gopt.addWidget(self.btn_redraw)
        gopt.addStretch(1)
        self.opt_tabs.addTab(gen_page, "General")

        dens_page = QWidget()
        dcol = QVBoxLayout(dens_page)
        dcol.setContentsMargins(6, 8, 6, 6)
        dcol.setSpacing(6)
        # Density engages on tab select (no On switch); mutually exclusive with Profile.
        dens_mode = QHBoxLayout()
        dens_mode.setSpacing(3)
        dens_mode.addWidget(QLabel("Show"))
        self.btn_dens_heat = QPushButton("Heatmap")
        self.btn_dens_iso = QPushButton("Isolines")
        self.btn_dens_both = QPushButton("Both")
        self._dens_mode_group = QButtonGroup(self)
        self._dens_mode_group.setExclusive(True)
        for btn, mode in (
            (self.btn_dens_heat, "heatmap"),
            (self.btn_dens_iso, "contours"),
            (self.btn_dens_both, "both"),
        ):
            btn.setCheckable(True)
            btn.setEnabled(False)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setStyleSheet(compact_btn_css())
            self._dens_mode_group.addButton(btn)
            btn.clicked.connect(lambda _on, m=mode: self._set_density_mode(m))
            dens_mode.addWidget(btn)
        self.btn_dens_heat.setChecked(True)
        self.btn_dens_heat.setToolTip(
            L.html_tooltip(
                "Filled density (**Cloud** or **Bands**).",
            )
        )
        self.btn_dens_iso.setToolTip(
            L.html_tooltip(
                "Contours of equal **raster-cell** KDE.",
            )
        )
        self.btn_dens_both.setToolTip(
            L.html_tooltip(
                "**Heatmap** with isolines on top.",
            )
        )
        dcol.addLayout(dens_mode)
        width_tip = L.html_tooltip(
            "Isoline stroke. Unit: **mm**. Range **0–1**.",
        )
        width_row = QHBoxLayout()
        lbl_width = QLabel("Line width")
        lbl_width.setToolTip(width_tip)
        width_row.addWidget(lbl_width)
        self.sld_dens_width = QSlider(Qt.Orientation.Horizontal)
        self.sld_dens_width.setOrientation(Qt.Orientation.Horizontal)
        self.sld_dens_width.setRange(0, 100)
        self.sld_dens_width.setValue(15)
        self.sld_dens_width.setMinimumHeight(22)
        self.sld_dens_width.setEnabled(False)
        self.sld_dens_width.setToolTip(width_tip)
        self.sld_dens_width.valueChanged.connect(self._on_density_width)
        self.lbl_dens_width = QLabel("0.15 mm")
        self.lbl_dens_width.setMinimumWidth(52)
        self.lbl_dens_width.setToolTip(width_tip)
        width_row.addWidget(self.sld_dens_width, 1)
        width_row.addWidget(self.lbl_dens_width)
        dcol.addLayout(width_row)
        fill_row = QHBoxLayout()
        fill_row.setSpacing(3)
        fill_row.addWidget(QLabel("Fill"))
        self.btn_dens_cloud = QPushButton("Cloud")
        self.btn_dens_bands = QPushButton("Bands")
        self._dens_fill_group = QButtonGroup(self)
        self._dens_fill_group.setExclusive(True)
        for btn, fill in (
            (self.btn_dens_cloud, "cloud"),
            (self.btn_dens_bands, "bands"),
        ):
            btn.setCheckable(True)
            btn.setEnabled(False)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setStyleSheet(compact_btn_css())
            self._dens_fill_group.addButton(btn)
            btn.clicked.connect(lambda _on, f=fill: self._set_density_fill(f))
            fill_row.addWidget(btn)
        self.btn_dens_bands.setChecked(True)
        self.btn_dens_cloud.setToolTip(
            L.html_tooltip(
                "**Cloud:** smooth interpolated colour. Same KDE as Bands.",
            )
        )
        self.btn_dens_bands.setToolTip(
            L.html_tooltip(
                "**Bands:** discrete colour classes on the KDE raster (QGIS-style).",
            )
        )
        dcol.addLayout(fill_row)
        pal_row = QHBoxLayout()
        pal_row.addWidget(QLabel("Colour"))
        self.cmb_dens_scheme = QComboBox()
        self.cmb_dens_scheme.setIconSize(QSize(72, 14))
        self.density_invert = False
        for sid, label, _stops in D.COLOR_SCHEMES:
            self.cmb_dens_scheme.addItem(
                D.scheme_icon(sid, invert=False),
                label,
                sid,
            )
        self.cmb_dens_scheme.addItem(
            D.scheme_icon(D.CUSTOM_SCHEME, invert=False),
            D.CUSTOM_LABEL,
            D.CUSTOM_SCHEME,
        )
        idx = self.cmb_dens_scheme.findData(D.DEFAULT_SCHEME)
        if idx >= 0:
            self.cmb_dens_scheme.setCurrentIndex(idx)
        self.cmb_dens_scheme.setEnabled(False)
        self.cmb_dens_scheme.setToolTip(
            L.html_tooltip(
                "**Colour** of the density surface (heatmap and isolines).",
                "**Custom** — pick start/end colours under the Resources density scale.",
            )
        )
        self.cmb_dens_scheme.currentIndexChanged.connect(self._on_density_scheme)
        pal_row.addWidget(self.cmb_dens_scheme, 1)
        dcol.addLayout(pal_row)
        rng_row = QHBoxLayout()
        rng_row.setSpacing(8)
        rng_row.setContentsMargins(0, 0, 0, 0)
        self.lbl_dens_min = QLabel("Min")
        self.lbl_dens_max = QLabel("Max")
        for lab in (self.lbl_dens_min, self.lbl_dens_max):
            lab.setStyleSheet("font-size:10px;")
            lab.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        # Compact clusters: [Min + spin] … [Max + spin] … Auto
        # Spins hug digits+arrows; slack is only between clusters.
        rng_row.addWidget(self.lbl_dens_min, 0)
        self.spn_dens_min = QDoubleSpinBox()
        self.spn_dens_min.setRange(0.0, 1.0e9)
        self.spn_dens_min.setSingleStep(0.1)
        self.spn_dens_min.setValue(0.0)
        self.spn_dens_min.setEnabled(False)
        _tune_clip_spin(self.spn_dens_min)
        self.spn_dens_min.valueChanged.connect(self._on_density_clip)
        rng_row.addWidget(self.spn_dens_min, 0)
        rng_row.addSpacing(10)
        rng_row.addWidget(self.lbl_dens_max, 0)
        self.spn_dens_max = QDoubleSpinBox()
        self.spn_dens_max.setRange(0.0, 1.0e9)
        self.spn_dens_max.setSingleStep(0.1)
        self.spn_dens_max.setValue(1.0)
        self.spn_dens_max.setEnabled(False)
        _tune_clip_spin(self.spn_dens_max)
        self.spn_dens_max.valueChanged.connect(self._on_density_clip)
        self._set_clip_tooltips()
        rng_row.addWidget(self.spn_dens_max, 0)
        rng_row.addStretch(1)
        self.btn_dens_cut = QPushButton("Auto")
        _tune_auto_btn(self.btn_dens_cut)
        self.btn_dens_cut.setEnabled(False)
        self.btn_dens_cut.setToolTip(
            L.html_tooltip(
                "**On:** Min = 2% of positive plan cells; Max = peak cell.",
                "**Off:** you set Min/Max. Raster cells, not a point count.",
            )
        )
        self.btn_dens_cut.clicked.connect(self._auto_density_stretch)
        rng_row.addWidget(self.btn_dens_cut, 0)
        dcol.addLayout(rng_row)
        rad_row = QHBoxLayout()
        lbl_radius = QLabel("Radius")
        radius_tip = L.html_tooltip(
            "Kernel bandwidth. Unit: **metres (m)**. Larger = smoother.",
        )
        lbl_radius.setToolTip(radius_tip)
        rad_row.addWidget(lbl_radius)
        self.spn_dens_radius = QDoubleSpinBox()
        self.spn_dens_radius.setDecimals(2)
        self.spn_dens_radius.setRange(0.05, 80.0)
        self.spn_dens_radius.setSingleStep(0.05)
        self.spn_dens_radius.setValue(0.50)
        self.spn_dens_radius.setSuffix(" m")
        self.spn_dens_radius.setMinimumWidth(88)
        self.spn_dens_radius.setEnabled(False)
        self.spn_dens_radius.setToolTip(radius_tip)
        self.spn_dens_radius.valueChanged.connect(self._on_density_params)
        rad_row.addWidget(self.spn_dens_radius, 1)
        self.btn_dens_auto = QPushButton("Auto")
        _tune_auto_btn(self.btn_dens_auto)
        self.btn_dens_auto.setEnabled(False)
        self.btn_dens_auto.setToolTip(
            L.html_tooltip(
                "**On:** Radius and Cell follow the filtered extent (**m**).",
                "**Off:** you set them.",
            )
        )
        self.btn_dens_auto.clicked.connect(self._on_radius_auto)
        rad_row.addWidget(self.btn_dens_auto)
        dcol.addLayout(rad_row)
        ker_cell = QHBoxLayout()
        ker_cell.addWidget(QLabel("Kernel"))
        self.cmb_dens_kernel = QComboBox()
        for label, val in D.KERNELS:
            self.cmb_dens_kernel.addItem(label, val)
        self.cmb_dens_kernel.setEnabled(False)
        self.cmb_dens_kernel.setToolTip(
            L.html_tooltip(
                "**Kernel** shape on the raster: Quartic, Triangular, Uniform, Triweight, Epanechnikov.",
            )
        )
        self.cmb_dens_kernel.currentIndexChanged.connect(self._schedule_density)
        ker_cell.addWidget(self.cmb_dens_kernel, 1)
        cell_tip = L.html_tooltip(
            "**Cell** size of the density grid, in **metres**.",
            "Smaller = sharper surface (slower). Larger = smoother, faster.",
            "Rebuilt when you change it. The value is limited if it is too fine",
            "for memory, or larger than the kernel **Radius**.",
        )
        lbl_cell = QLabel("Cell")
        lbl_cell.setToolTip(cell_tip)
        ker_cell.addWidget(lbl_cell)
        self.spn_dens_cell = QDoubleSpinBox()
        self.spn_dens_cell.setDecimals(3)
        self.spn_dens_cell.setRange(0.005, 20.0)
        self.spn_dens_cell.setSingleStep(0.01)
        self.spn_dens_cell.setValue(0.05)
        self.spn_dens_cell.setSuffix(" m")
        self.spn_dens_cell.setMinimumWidth(88)
        self.spn_dens_cell.setEnabled(False)
        self.spn_dens_cell.setToolTip(cell_tip)
        self.spn_dens_cell.valueChanged.connect(self._on_density_params)
        self.spn_dens_cell.editingFinished.connect(self._on_density_params)
        self.spn_dens_radius.editingFinished.connect(self._on_density_params)
        ker_cell.addWidget(self.spn_dens_cell, 1)
        dcol.addLayout(ker_cell)
        iso_row = QHBoxLayout()
        iso_row.addWidget(QLabel("Isolines"))
        self.spn_dens_levels = QSpinBox()
        self.spn_dens_levels.setRange(3, 16)
        self.spn_dens_levels.setValue(8)
        self.spn_dens_levels.setEnabled(False)
        self.spn_dens_levels.setToolTip(
            L.html_tooltip(
                "Contour intervals between **Min** and **Max** cell values.",
            )
        )
        self.spn_dens_levels.valueChanged.connect(self._schedule_density_stretch)
        iso_row.addWidget(self.spn_dens_levels, 1)
        self.chk_dens_labels = ToggleSwitch("Labels")
        self.chk_dens_labels.setEnabled(False)
        self.chk_dens_labels.setToolTip(
            L.html_tooltip(
                "Write the **raster-cell** KDE value on each isoline.",
            )
        )
        self.chk_dens_labels.toggled.connect(self._on_density_labels)
        iso_row.addWidget(self.chk_dens_labels)
        dcol.addLayout(iso_row)
        op_row = QHBoxLayout()
        op_tip = L.html_tooltip(
            "Opacity of painted **raster cells**. **100%** = solid; empty stays clear.",
        )
        lbl_op = QLabel("Opacity")
        lbl_op.setToolTip(op_tip)
        op_row.addWidget(lbl_op)
        self.sld_dens_op = QSlider(Qt.Orientation.Horizontal)
        self.sld_dens_op.setRange(20, 100)
        self.sld_dens_op.setValue(70)
        self.sld_dens_op.setEnabled(False)
        self.sld_dens_op.setToolTip(op_tip)
        self.sld_dens_op.valueChanged.connect(self._on_density_opacity)
        self.lbl_dens_op = QLabel("70%")
        self.lbl_dens_op.setMinimumWidth(36)
        self.lbl_dens_op.setToolTip(op_tip)
        op_row.addWidget(self.sld_dens_op, 1)
        op_row.addWidget(self.lbl_dens_op)
        dcol.addLayout(op_row)
        dcol.addStretch(1)
        self.opt_tabs.addTab(dens_page, "Density")

        find_page = QWidget()
        fcol = QVBoxLayout(find_page)
        fcol.setContentsMargins(6, 8, 6, 6)
        fcol.setSpacing(6)
        find_note = QLabel("Exact words in any field · default AND")
        find_note.setStyleSheet("font-size:10px;")
        find_note.setWordWrap(True)
        fcol.addWidget(find_note)
        q_row = QHBoxLayout()
        q_row.setSpacing(6)
        q_row.addWidget(QLabel("Query"))
        self.edt_find = QLineEdit()
        self.edt_find.setPlaceholderText("e.g. m10 os")
        self.edt_find.setEnabled(False)
        self.edt_find.setClearButtonEnabled(True)
        self.edt_find.setToolTip(
            L.html_tooltip(
                "Space-separated **exact words** across all attributes.",
                "Default **AND** (every word). Toggle **OR** for any-word match.",
            )
        )
        self.edt_find.textChanged.connect(self._schedule_find)
        self.edt_find.returnPressed.connect(self._find_select_first)
        q_row.addWidget(self.edt_find, 1)
        self.chk_find_or = ToggleSwitch("OR")
        self.chk_find_or.setChecked(False)
        self.chk_find_or.setEnabled(False)
        self.chk_find_or.setToolTip(
            L.html_tooltip(
                "**Off:** all words required (AND).",
                "**On:** any word matches (OR).",
            )
        )
        self.chk_find_or.toggled.connect(self._schedule_find)
        q_row.addWidget(self.chk_find_or)
        fcol.addLayout(q_row)
        self.lbl_find_status = QLabel("")
        self.lbl_find_status.setStyleSheet("font-size:10px;")
        self.lbl_find_status.hide()
        fcol.addWidget(self.lbl_find_status)
        # Table with named columns (not "a - b - c —" captions).
        self.tbl_find = QTableWidget(0, 0)
        self.tbl_find.setObjectName("arsysFindTable")
        self.tbl_find.setEnabled(False)
        self.tbl_find.setMinimumHeight(96)
        # Alternating rows need themed AlternateBase (QGIS default is white).
        self.tbl_find.setAlternatingRowColors(True)
        self.tbl_find.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.tbl_find.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_find.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_find.setShowGrid(False)
        self.tbl_find.verticalHeader().setVisible(False)
        self.tbl_find.horizontalHeader().setStretchLastSection(True)
        self.tbl_find.horizontalHeader().setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        # Stretch columns to the panel width — avoid horizontal scroll.
        self.tbl_find.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.tbl_find.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.tbl_find.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tbl_find.setWordWrap(False)
        self.tbl_find.setToolTip(
            L.html_tooltip(
                "List of matching records. Column titles are the field names from the data.",
                "Click a row to highlight that point with a **green ring** on Plan, Longitudinal and Transversal.",
            )
        )
        self.tbl_find.itemSelectionChanged.connect(self._on_find_selection)
        self.tbl_find.cellClicked.connect(self._on_find_cell)
        fcol.addWidget(self.tbl_find, 1)
        # Keep alias so older call sites / themes do not break mid-refactor.
        self.lst_find = self.tbl_find
        self.lbl_find_detail = QLabel("")
        self.lbl_find_detail.setObjectName("arsysFindDetail")
        self.lbl_find_detail.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_find_detail.setWordWrap(True)
        self.lbl_find_detail.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        # Shrink to the scroll viewport width (prevents horizontal overflow).
        self.lbl_find_detail.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.lbl_find_detail.setMinimumWidth(0)
        self.lbl_find_detail.hide()
        detail_scroll = QScrollArea()
        detail_scroll.setObjectName("arsysFindDetailScroll")
        detail_scroll.setWidgetResizable(True)
        detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        detail_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        detail_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        detail_scroll.setWidget(self.lbl_find_detail)
        detail_scroll.setMinimumHeight(80)
        detail_scroll.setMaximumHeight(220)
        self._find_detail_scroll = detail_scroll
        detail_scroll.hide()
        fcol.addWidget(detail_scroll, 1)
        self.btn_find_clear = QPushButton("Clear selection")
        self.btn_find_clear.setEnabled(False)
        self.btn_find_clear.hide()
        self.btn_find_clear.setToolTip(
            L.html_tooltip(
                "Deselect the current Find hit: removes the **green ring** and hides the detail card.",
                "The search text and the hit list stay as they are.",
            )
        )
        self.btn_find_clear.clicked.connect(self._clear_find_selection)
        fcol.addWidget(self.btn_find_clear)
        self.opt_tabs.addTab(find_page, "Find")

        # ----- Profile (manual A–B profile; Phase 1) -----
        prof_page = QWidget()
        pcol = QVBoxLayout(prof_page)
        pcol.setContentsMargins(6, 8, 6, 6)
        pcol.setSpacing(6)
        wide_row = QHBoxLayout()
        wide_row.addWidget(QLabel("Wide"))
        self.spn_profile_wide = QDoubleSpinBox()
        self.spn_profile_wide.setRange(1.0, 50000.0)
        self.spn_profile_wide.setDecimals(0)
        self.spn_profile_wide.setSingleStep(1.0)
        self.spn_profile_wide.setSuffix(" cm")
        self.spn_profile_wide.setValue(10.0)
        self.spn_profile_wide.setToolTip(
            L.html_tooltip(
                "**Wide** — full width of the profile strip on Plan, in **centimetres**, measured perpendicular to A→B.",
                "Points are kept by their **XY** position only (all depths Z are included).",
            )
        )
        self.spn_profile_wide.valueChanged.connect(self._on_profile_wide)
        wide_row.addWidget(self.spn_profile_wide, 1)
        pcol.addLayout(wide_row)
        self.btn_profile_new = QPushButton("New Profile")
        self.btn_profile_new.setToolTip(
            L.html_tooltip(
                "Clear the current profile and start again: **Pick A**, then **Pick B** on Plan.",
            )
        )
        self.btn_profile_new.clicked.connect(self._new_profile)
        pcol.addWidget(self.btn_profile_new)

        def _coord_spin(lo=-1e7, hi=1e7):
            sp = QDoubleSpinBox()
            sp.setRange(lo, hi)
            # Site metres; arrow step = 1 cm.
            sp.setDecimals(2)
            sp.setSingleStep(0.01)
            sp.setEnabled(False)
            return sp

        self.spn_profile_ax = _coord_spin()
        self.spn_profile_ay = _coord_spin()
        self.spn_profile_bx = _coord_spin()
        self.spn_profile_by = _coord_spin()
        self.spn_profile_ax.valueChanged.connect(self._on_profile_a_coords)
        self.spn_profile_ay.valueChanged.connect(self._on_profile_a_coords)
        self.spn_profile_bx.valueChanged.connect(self._on_profile_b_coords)
        self.spn_profile_by.valueChanged.connect(self._on_profile_b_coords)
        a_row = QHBoxLayout()
        a_row.addWidget(QLabel("A"))
        a_row.addWidget(QLabel("X"))
        a_row.addWidget(self.spn_profile_ax, 1)
        a_row.addWidget(QLabel("Y"))
        a_row.addWidget(self.spn_profile_ay, 1)
        pcol.addLayout(a_row)
        b_row = QHBoxLayout()
        b_row.addWidget(QLabel("B"))
        b_row.addWidget(QLabel("X"))
        b_row.addWidget(self.spn_profile_bx, 1)
        b_row.addWidget(QLabel("Y"))
        b_row.addWidget(self.spn_profile_by, 1)
        pcol.addLayout(b_row)
        self.lbl_profile_status = QLabel(
            "Open this tab to pick A then B on Plan (cue on the Plan title bar)."
        )
        self.lbl_profile_status.setWordWrap(True)
        self.lbl_profile_status.setStyleSheet(
            "color:%s;" % UI_THEME.get("muted", "#8a8178")
        )
        pcol.addWidget(self.lbl_profile_status)
        pcol.addStretch(1)
        self.opt_tabs.addTab(prof_page, "Profile")

        # ----- Refits (remuntatges overlays; not used by KDE) -----
        # Same packing as Group / Profile: tight rows, Expanding buttons.
        # Chip area expands into leftover space; scrollbar only when needed.
        ref_page = QWidget()
        rcol = QVBoxLayout(ref_page)
        rcol.setContentsMargins(6, 8, 6, 6)
        rcol.setSpacing(6)
        # Filename above Load / On
        self.lbl_refits_file = QLabel("No refits loaded.")
        self.lbl_refits_file.setWordWrap(True)
        self.lbl_refits_file.setStyleSheet(
            "color:%s;" % UI_THEME.get("muted", "#8a8178")
        )
        rcol.addWidget(self.lbl_refits_file)
        # 1) Load | On (project remountings; Off hides without unloading)
        ref_btns = QHBoxLayout()
        ref_btns.setSpacing(4)
        self.btn_refits_load = QPushButton("Load…")
        self.btn_refits_load.setToolTip(
            L.html_tooltip(
                "Load a **``.refits``** file (id|name|points).",
                "Branches: separate directed chains with ``/``.",
                "Polylines are drawn on Plan, Long and Trans. They never enter Density (KDE).",
            )
        )
        self.btn_refits_load.clicked.connect(self.load_refits_file)
        self.btn_refits_load.setStyleSheet(compact_btn_css())
        self.btn_refits_load.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.chk_refits_on = ToggleSwitch("On")
        self.chk_refits_on.setChecked(True)
        self.chk_refits_on.setEnabled(False)
        self.chk_refits_on.setToolTip(
            L.html_tooltip(
                "**On** — project loaded remountings on Plan, Long, Trans and 3D.",
                "**Off** — hide them without unloading the file.",
            )
        )
        self.chk_refits_on.toggled.connect(self._on_refits_on_toggled)
        ref_btns.addWidget(self.btn_refits_load, 1)
        ref_btns.addWidget(self.chk_refits_on, 0)
        rcol.addLayout(ref_btns)
        # 2) Line style + width (Profile-style: control stretches)
        line_row = QHBoxLayout()
        line_row.setSpacing(6)
        line_row.addWidget(QLabel("Line"))
        self.cmb_refit_line = QComboBox()
        for label, key in (
            ("Line", "solid"),
            ("Dots", "dot"),
            ("Dash", "dash"),
            ("Dash-dot", "dash dot"),
        ):
            self.cmb_refit_line.addItem(label, key)
        self.cmb_refit_line.setEnabled(False)
        self.cmb_refit_line.setToolTip(
            L.html_tooltip(
                "Stroke for remounting polylines: **Line**, **Dots**,",
                "**Dash**, or **Dash-dot**.",
            )
        )
        self.cmb_refit_line.currentIndexChanged.connect(self._on_refit_style_changed)
        line_row.addWidget(self.cmb_refit_line, 1)
        self.spn_refit_width = QDoubleSpinBox()
        self.spn_refit_width.setRange(R.WIDTH_MM_MIN, R.WIDTH_MM_MAX)
        self.spn_refit_width.setDecimals(2)
        self.spn_refit_width.setSingleStep(0.1)
        self.spn_refit_width.setSuffix(" mm")
        self.spn_refit_width.setValue(R.WIDTH_MM_DEFAULT)
        self.spn_refit_width.setEnabled(False)
        self.spn_refit_width.setToolTip(
            L.html_tooltip("Stroke **width** of remounting polylines (mm).")
        )
        self.spn_refit_width.valueChanged.connect(self._on_refit_style_changed)
        line_row.addWidget(self.spn_refit_width, 1)
        rcol.addLayout(line_row)
        # 3) Direction + Arrow (free mm)
        dir_row = QHBoxLayout()
        dir_row.setSpacing(6)
        self.chk_refit_direction = ToggleSwitch("Direction")
        self.chk_refit_direction.setChecked(True)
        self.chk_refit_direction.setEnabled(False)
        self.chk_refit_direction.setToolTip(
            L.html_tooltip(
                "**Direction** — filled arrow in the **refit colour** at the end",
                "of every branch (order in the file; ``/`` separates branches).",
                "Does **not** remove any element marker. **Off** = hide arrows.",
            )
        )
        self.chk_refit_direction.toggled.connect(self._on_refit_style_changed)
        dir_row.addWidget(self.chk_refit_direction, 0)
        dir_row.addWidget(QLabel("Arrow"))
        self.spn_refit_arrow = QDoubleSpinBox()
        self.spn_refit_arrow.setRange(R.ARROW_MM_MIN, R.ARROW_MM_MAX)
        self.spn_refit_arrow.setDecimals(2)
        self.spn_refit_arrow.setSingleStep(0.1)
        self.spn_refit_arrow.setSuffix(" mm")
        self.spn_refit_arrow.setValue(R.ARROW_MM_DEFAULT)
        self.spn_refit_arrow.setEnabled(False)
        self.spn_refit_arrow.setToolTip(
            L.html_tooltip(
                "End-arrow **size** (mm, free). **0** = no visible head",
                "even when Direction is on.",
            )
        )
        self.spn_refit_arrow.valueChanged.connect(self._on_refit_style_changed)
        dir_row.addWidget(self.spn_refit_arrow, 1)
        rcol.addLayout(dir_row)
        # 4) Nodes: shape + Dim
        node_row = QHBoxLayout()
        node_row.setSpacing(6)
        node_row.addWidget(QLabel("Nodes"))
        self.cmb_refit_node = QComboBox()
        self.cmb_refit_node.addItem("None", None)
        for sid, label in L.MARKER_SHAPES:
            self.cmb_refit_node.addItem(label, sid)
        idx = self.cmb_refit_node.findData(R.NODE_SHAPE_DEFAULT)
        if idx >= 0:
            self.cmb_refit_node.setCurrentIndex(idx)
        self.cmb_refit_node.setEnabled(False)
        self.cmb_refit_node.setToolTip(
            L.html_tooltip(
                "**Nodes** — marker on **every** remounting element from the file.",
                "Same shapes as General → Point → Model. **None** = no markers.",
            )
        )
        self.cmb_refit_node.currentIndexChanged.connect(self._on_refit_style_changed)
        node_row.addWidget(self.cmb_refit_node, 1)
        node_row.addWidget(QLabel("Dim"))
        self.spn_refit_node_dim = QDoubleSpinBox()
        self.spn_refit_node_dim.setRange(R.NODE_MM_MIN, R.NODE_MM_MAX)
        self.spn_refit_node_dim.setDecimals(2)
        self.spn_refit_node_dim.setSingleStep(0.1)
        self.spn_refit_node_dim.setSuffix(" mm")
        self.spn_refit_node_dim.setValue(R.NODE_MM_DEFAULT)
        self.spn_refit_node_dim.setEnabled(False)
        self.spn_refit_node_dim.setToolTip(
            L.html_tooltip("**Dim** — size of each element marker (mm).")
        )
        self.spn_refit_node_dim.valueChanged.connect(self._on_refit_style_changed)
        node_row.addWidget(self.spn_refit_node_dim, 1)
        rcol.addLayout(node_row)
        # 5) Black (whole remounting) — Off by default; above All / None
        black_row = QHBoxLayout()
        black_row.setSpacing(6)
        self.chk_refit_node_black = ToggleSwitch("Black")
        self.chk_refit_node_black.setChecked(False)
        self.chk_refit_node_black.setEnabled(False)
        self.chk_refit_node_black.setToolTip(
            L.html_tooltip(
                "**Black** — paint the **whole** remounting monochrome",
                "(line, nodes and Direction arrow): **black** in Light,",
                "**white** in Dark. **Off** by default.",
            )
        )
        self.chk_refit_node_black.toggled.connect(self._on_refit_style_changed)
        black_row.addWidget(self.chk_refit_node_black, 0)
        black_row.addStretch(1)
        rcol.addLayout(black_row)
        # 6) All / None (same as Group: equal Expanding) + chips
        chip_bar = QHBoxLayout()
        chip_bar.setSpacing(4)
        self.btn_refits_all = QPushButton("All")
        self.btn_refits_none = QPushButton("None")
        self.btn_refits_all.setEnabled(False)
        self.btn_refits_none.setEnabled(False)
        self.btn_refits_all.setToolTip(L.html_tooltip("Show **every** refit."))
        self.btn_refits_none.setToolTip(L.html_tooltip("Hide **every** refit."))
        self.btn_refits_all.clicked.connect(lambda: self._set_all_refits(True))
        self.btn_refits_none.clicked.connect(lambda: self._set_all_refits(False))
        for b in (self.btn_refits_all, self.btn_refits_none):
            b.setStyleSheet(compact_btn_css())
            b.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
        chip_bar.addWidget(self.btn_refits_all, 1)
        chip_bar.addWidget(self.btn_refits_none, 1)
        rcol.addLayout(chip_bar)
        self.refit_wrap = FlowHost()
        self.refit_layout = FlowLayout(
            self.refit_wrap, margin=0, h_spacing=3, v_spacing=2
        )
        ref_scroll = QScrollArea()
        ref_scroll.setObjectName("arsysRefitScroll")
        ref_scroll.setWidgetResizable(True)
        ref_scroll.setWidget(self.refit_wrap)
        ref_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Scroll only when chips exceed the free space in the tab.
        ref_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        ref_scroll.setFrameShape(QFrame.Shape.NoFrame)
        ref_scroll.setMinimumHeight(28)
        ref_scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._refit_scroll = ref_scroll
        rcol.addWidget(ref_scroll, 1)
        self.opt_tabs.addTab(ref_page, "Refits")


        self.opt_tabs.tabBar().setUsesScrollButtons(True)

        self.opt_tabs.currentChanged.connect(self._on_opt_tab_changed)
        ocol.addWidget(self.opt_tabs, 1)

        foot = QHBoxLayout()
        foot.setSpacing(6)
        self.btn_reset = QPushButton("Reset")
        self.btn_reset.setToolTip(
            L.html_tooltip(
                "**Reset view:** all groups, full XYZ range, default sizes,",
                "Draw → Points, Adaptive off, and **re-fit** the three canvases.",
                "Does not change Density settings or Dark/Light.",
            )
        )
        self.btn_reset.clicked.connect(self.reset_view)
        self.btn_reset.setEnabled(False)
        foot.addWidget(self.btn_reset, 1)
        self.btn_to_qgis = QPushButton("To QGIS layer")
        self.btn_to_qgis._arsys_icon = "to_qgis.svg"
        self.btn_to_qgis.setIcon(
            _themed_icon("to_qgis.svg", UI_THEME.get("ink", "#fff5e6"), 16)
        )
        self.btn_to_qgis.setIconSize(QSize(16, 16))
        self.btn_to_qgis.setToolTip(
            L.html_tooltip(
                "Add the **full** loaded table to the QGIS project as a temporary **memory** point layer",
                "(all attributes; current plugin filters are ignored).",
                "Save it yourself (GeoPackage…) if you need it after closing QGIS.",
            )
        )
        self.btn_to_qgis.clicked.connect(self.publish_to_qgis)
        self.btn_to_qgis.setEnabled(False)
        foot.addWidget(self.btn_to_qgis, 1)
        ocol.addLayout(foot)
        opt.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        col.addWidget(opt, 1)
        return side

    def _make_stage(self):
        stage = QWidget()
        self._stage = stage
        grid = QGridLayout(stage)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(1)
        self.plan = PlotPane(
            "Plan · X / Y", "x", "y", "X", "Y", on_zoom=self._open_zoom
        )
        self.longp = PlotPane(
            "Longitudinal · X / Z", "x", "z", "X", "Z", on_zoom=self._open_zoom
        )
        self.transp = PlotPane(
            "Transversal · Y / Z", "y", "z", "Y", "Z", on_zoom=self._open_zoom
        )
        self._point_info_card = PointInfoCard(stage)
        # Inner body scrolls; mosaic cell (MosaicScroll) keeps equal 2×2 proportions.
        self._filters_body = QWidget()
        fl = QVBoxLayout(self._filters_body)
        fl.setContentsMargins(6, 4, 6, 6)
        fl.setSpacing(8)
        self._filters_lab = QLabel("Resources")
        fl.addWidget(self._filters_lab)
        # 1) Filter first (always): XYZ range
        self._filter_box = QGroupBox("Filter")
        fbox = QVBoxLayout(self._filter_box)
        fbox.setContentsMargins(8, 10, 8, 8)
        fbox.setSpacing(4)
        self.rng_x = RangeSliders("x", self.schedule_filter)
        self.rng_y = RangeSliders("y", self.schedule_filter)
        self.rng_z = RangeSliders("z", self.schedule_filter)
        fbox.addWidget(self.rng_x)
        fbox.addWidget(self.rng_y)
        fbox.addWidget(self.rng_z)
        btn_reset = QPushButton("Reset")
        btn_reset.setToolTip(
            L.html_tooltip(
                "**Reset Filter:** restore full **X / Y / Z** ranges only.",
                "Does not change Point size, Draw, groups, Density or Stretch Z.",
            )
        )
        btn_reset.clicked.connect(self.reset_xyz_filter)
        fbox.addWidget(btn_reset)
        fl.addWidget(self._filter_box)
        # Stretch Z — longitudinal / transversal only (plan stays isotropic).
        # One row: On | Factor | spin | Reset (same idea as Lite .stretch-z-line).
        stretch_box = QGroupBox("Stretch Z")
        scol = QVBoxLayout(stretch_box)
        scol.setContentsMargins(8, 10, 8, 8)
        scol.setSpacing(4)
        stretch_row = QHBoxLayout()
        stretch_row.setSpacing(6)
        self.chk_z_stretch = ToggleSwitch("On")
        self.chk_z_stretch.setChecked(False)
        # Fixed width so "On" + track never get squeezed by Factor/Reset.
        self.chk_z_stretch.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        self.chk_z_stretch.setToolTip(
            L.html_tooltip(
                "Exaggerate **height (Z)** on Longitudinal and Transversal only — Plan stays 1∶1.",
                "Both sections use the same Factor; a long trench and a narrow width may look different.",
                "Applies on screen, zoom windows and PNG export. Axis labels stay in **real** metres.",
            )
        )
        self.chk_z_stretch.toggled.connect(self._on_z_stretch_toggled)
        stretch_row.addWidget(self.chk_z_stretch, 0)
        stretch_row.addWidget(QLabel("Factor"), 0)
        self.spn_z_stretch = QDoubleSpinBox()
        self.spn_z_stretch.setRange(1.0, 50.0)
        self.spn_z_stretch.setSingleStep(0.5)
        self.spn_z_stretch.setDecimals(1)
        self.spn_z_stretch.setValue(2.0)
        self.spn_z_stretch.setEnabled(False)
        self.spn_z_stretch.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        )
        self.spn_z_stretch.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        # Compact: enough for "50.0" + arrows, not a full-row expander.
        self.spn_z_stretch.setFixedWidth(68)
        self.spn_z_stretch.setToolTip(
            L.html_tooltip(
                "Vertical exaggeration. **1** = true scale;",
                "**2** = Z drawn twice as tall as X/Y, etc.",
            )
        )
        self.spn_z_stretch.valueChanged.connect(self._on_z_stretch_factor)
        stretch_row.addWidget(self.spn_z_stretch, 0)
        self.btn_z_stretch_reset = QPushButton("Reset")
        self.btn_z_stretch_reset.setEnabled(False)
        self.btn_z_stretch_reset.setToolTip(
            L.html_tooltip(
                "Set Factor back to **1** (true vertical scale).",
            )
        )
        self.btn_z_stretch_reset.clicked.connect(self._on_z_stretch_reset)
        stretch_row.addWidget(self.btn_z_stretch_reset, 0)
        scol.addLayout(stretch_row)
        # Cross-view hover: highlight the same record on the other two panes.
        hover_box = QGroupBox("Cross-view")
        hcol = QVBoxLayout(hover_box)
        hcol.setContentsMargins(8, 10, 8, 8)
        hcol.setSpacing(4)
        self.chk_cross_hover = ToggleSwitch("On")
        self.chk_cross_hover.setChecked(False)
        self.chk_cross_hover.setToolTip(
            L.html_tooltip(
                "Point under the mouse is marked on the **other two** projections",
                "(plan ↔ longitudinal ↔ transversal). Same record, blue ring.",
                "Main panes only — not Zoom windows or density.",
            )
        )
        self.chk_cross_hover.toggled.connect(self._on_cross_hover_toggled)
        hcol.addWidget(self.chk_cross_hover)
        measure_box = QGroupBox("Measure")
        mcol = QVBoxLayout(measure_box)
        mcol.setContentsMargins(8, 10, 8, 8)
        mcol.setSpacing(4)
        self.btn_measure = QPushButton("Measure")
        self.btn_measure.setCheckable(True)
        self.btn_measure.setEnabled(False)
        # Same compact chrome / height as Stretch Z Reset and Cross-view switch.
        self.btn_measure.setStyleSheet(compact_btn_css())
        self.btn_measure.setFixedHeight(28)
        self.btn_measure.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Fixed,
        )
        # Reserve width for blink/checked so the Measure group never grows later.
        _mf = QFont(self.btn_measure.font())
        _mf.setBold(True)
        _mw = QFontMetrics(_mf).horizontalAdvance("Measure") + 20
        self.btn_measure.setMinimumWidth(max(64, _mw))
        self.btn_measure.setToolTip(
            L.html_tooltip(
                "Measure **distance between two points** on a 2D view.",
                "Click **Measure**, then **A** and **B** on Plan, Longitudinal or Transversal. "
                "You can switch view at any time (starts a new pair there). "
                "Distance is in **real metres** (Stretch Z does not change the value). "
                "**Esc** or click **Measure** again to stop. Middle-drag still pans.",
            )
        )
        self.btn_measure.toggled.connect(self._on_measure_toggled)
        mcol.addWidget(self.btn_measure)
        # Recalculate G_orientacio / G_pendent from the geometric axis.
        angles_box = QGroupBox("Orientation")
        acol = QVBoxLayout(angles_box)
        acol.setContentsMargins(8, 10, 8, 8)
        acol.setSpacing(4)
        self.btn_recalc_angles = QPushButton("Recalculate")
        self.btn_recalc_angles.setEnabled(False)
        self.btn_recalc_angles.setStyleSheet(compact_btn_css())
        self.btn_recalc_angles.setFixedHeight(28)
        self.btn_recalc_angles.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Fixed,
        )
        self.btn_recalc_angles.setToolTip(
            L.html_tooltip(
                "Recalculate **G_orientacio** and **G_pendent** from the "
                "P2→P3 axis (improved method).",
                "Overwrites existing values. Rows without a vector axis are skipped.",
            )
        )
        self.btn_recalc_angles.clicked.connect(self._on_recalc_vector_angles)
        acol.addWidget(self.btn_recalc_angles)
        # Cursor XYZ readout (any plot canvas → real metres), QGIS-style X Y Z.
        coords_box = QGroupBox("Coordinates")
        coords_box.setToolTip(
            L.html_tooltip(
                "**Cursor position** on Plan, Longitudinal, Transversal or Zoom.",
                "Three values in **X Y Z** order (real metres). ",
            )
        )
        ccol = QVBoxLayout(coords_box)
        ccol.setContentsMargins(8, 10, 8, 8)
        ccol.setSpacing(2)
        # Values only (no X:/Y:/Z: labels): e.g. 23.67  --  -378.47
        self.lbl_coords_res = QLabel("--  --  --")
        self.lbl_coords_res.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        )
        ccol.addWidget(self.lbl_coords_res)
        self._style_coord_labels()
        # Soft min so the title stays readable; scroll absorbs overflow in narrow cells.
        _cfm = QFontMetrics(coords_box.font())
        coords_box.setMinimumWidth(max(120, _cfm.horizontalAdvance("Coordinates") + 24))
        # Lite .res-row-2 { align-items: stretch }: lock equal outer height from the start.
        self._res_stretch_box = stretch_box
        self._res_measure_box = measure_box
        self._res_cross_box = hover_box
        self._res_angles_box = angles_box
        self._res_coords_box = coords_box
        _res_row_policy = QSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Preferred,
        )
        for _box in (stretch_box, measure_box, hover_box, angles_box, coords_box):
            _box.setSizePolicy(_res_row_policy)
        # Wrap when the Resources cell is narrow (Orientation row) instead of
        # forcing the mosaic column wider.
        self._res_tools_host = FlowHost()
        stretch_hover = FlowLayout(self._res_tools_host, margin=0, h_spacing=6, v_spacing=6)
        stretch_hover.addWidget(stretch_box)
        stretch_hover.addWidget(measure_box)
        stretch_hover.addWidget(hover_box)
        stretch_hover.addWidget(angles_box)
        stretch_hover.addWidget(coords_box)
        fl.addWidget(self._res_tools_host)
        QTimer.singleShot(0, self._sync_resources_tool_row)
        # Esc cancels Measure even when a canvas overlay has focus.
        self._measure_esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._measure_esc.setContext(Qt.ShortcutContext.WindowShortcut)
        self._measure_esc.activated.connect(self._on_measure_escape)
        self._measure_esc.setEnabled(False)
        # 2) Below: content that appears / disappears (e.g. density scale)
        self._resources_dynamic = QWidget()
        dyn = QVBoxLayout(self._resources_dynamic)
        dyn.setContentsMargins(0, 0, 0, 0)
        dyn.setSpacing(6)
        self._dens_scale_row = QWidget(self._resources_dynamic)
        scale_row = QHBoxLayout(self._dens_scale_row)
        scale_row.setContentsMargins(0, 0, 0, 0)
        scale_row.setSpacing(8)
        self._dens_scale = DensityScaleBar(self._dens_scale_row)
        scale_row.addWidget(self._dens_scale, 1)
        self.chk_dens_invert = ToggleSwitch("Invert")
        self.chk_dens_invert.setEnabled(False)
        self.chk_dens_invert.hide()
        self.chk_dens_invert.setToolTip(
            L.html_tooltip(
                "Reverse the **density scale** (colours flip end to end).",
            )
        )
        self.chk_dens_invert.toggled.connect(self._on_density_invert)
        # Align with the colour strip (top), not the value labels below.
        inv_col = QWidget(self._dens_scale_row)
        inv_lay = QVBoxLayout(inv_col)
        inv_lay.setContentsMargins(0, 4, 0, 0)
        inv_lay.setSpacing(0)
        inv_lay.addWidget(self.chk_dens_invert, 0, Qt.AlignmentFlag.AlignTop)
        inv_lay.addStretch(1)
        scale_row.addWidget(inv_col, 0, Qt.AlignmentFlag.AlignTop)
        dyn.addWidget(self._dens_scale_row)
        # Custom ramp endpoints — under the scale, only when Colour = Custom.
        self._dens_custom_row = QWidget(self._resources_dynamic)
        custom_row = QHBoxLayout(self._dens_custom_row)
        custom_row.setContentsMargins(0, 0, 0, 0)
        custom_row.setSpacing(8)
        self.lbl_dens_c0 = QLabel("Start")
        self.lbl_dens_c1 = QLabel("End")
        self.btn_dens_c0 = QgsColorButton(self._dens_custom_row)
        self.btn_dens_c1 = QgsColorButton(self._dens_custom_row)
        c0, c1 = D.custom_colors()
        for btn, col, title in (
            (self.btn_dens_c0, c0, "Density start colour"),
            (self.btn_dens_c1, c1, "Density end colour"),
        ):
            btn.setAllowOpacity(False)
            btn.setColorDialogTitle(title)
            btn.setDefaultColor(col)
            btn.setColor(col)
            btn.setMinimumWidth(56)
            btn.setMaximumWidth(88)
            btn.setFixedHeight(24)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                btn.setShowNoColor(False)
            btn.setToolTip(
                L.html_tooltip(
                    "**Custom** density ramp: choose start and end colours.",
                    "**Cloud** interpolates between them; **Bands** samples "
                    "the same ramp into fixed classes (Levels).",
                )
            )
        self.btn_dens_c0.colorChanged.connect(self._on_custom_density_color)
        self.btn_dens_c1.colorChanged.connect(self._on_custom_density_color)
        custom_row.addWidget(self.lbl_dens_c0, 0)
        custom_row.addWidget(self.btn_dens_c0, 0)
        custom_row.addWidget(self.lbl_dens_c1, 0)
        custom_row.addWidget(self.btn_dens_c1, 0)
        custom_row.addStretch(1)
        self._dens_custom_row.hide()
        dyn.addWidget(self._dens_custom_row)
        # Profile exports (visible while Profile tab / profile is active).
        self._profile_export_box = QGroupBox("Profile export")
        pex = QHBoxLayout(self._profile_export_box)
        pex.setContentsMargins(8, 10, 8, 8)
        pex.setSpacing(6)
        ink = UI_THEME.get("ink", "#fff5e6")
        self.btn_profile_csv = QPushButton("Export CSV…")
        self.btn_profile_csv._arsys_icon = "export.svg"
        self.btn_profile_csv.setIcon(_themed_icon("export.svg", ink, 16))
        self.btn_profile_csv.setIconSize(QSize(16, 16))
        self.btn_profile_csv.setToolTip(
            L.html_tooltip(
                "Save **profile** as CSV.",
            )
        )
        self.btn_profile_csv.clicked.connect(self._export_profile_csv)
        pex.addWidget(self.btn_profile_csv, 1)
        self.btn_profile_to_qgis = QPushButton("To QGIS layer")
        self.btn_profile_to_qgis._arsys_icon = "to_qgis.svg"
        self.btn_profile_to_qgis.setIcon(_themed_icon("to_qgis.svg", ink, 16))
        self.btn_profile_to_qgis.setIconSize(QSize(16, 16))
        self.btn_profile_to_qgis.setToolTip(
            L.html_tooltip(
                "Add **profile** to QGIS as memory layer.",
            )
        )
        self._menu_profile_qgis = QMenu(self.btn_profile_to_qgis)
        self._act_profile_qgis_long = QAction("LONG section (plan axis × Z)", self)
        self._act_profile_qgis_trans = QAction(
            "TRANS section (other plan axis × Z)", self
        )
        self._act_profile_qgis_both = QAction("LONG + TRANS", self)
        self._menu_profile_qgis.addAction(self._act_profile_qgis_long)
        self._menu_profile_qgis.addAction(self._act_profile_qgis_trans)
        self._menu_profile_qgis.addAction(self._act_profile_qgis_both)
        self._act_profile_qgis_long.triggered.connect(
            lambda: self._publish_profile_sections("long")
        )
        self._act_profile_qgis_trans.triggered.connect(
            lambda: self._publish_profile_sections("trans")
        )
        self._act_profile_qgis_both.triggered.connect(
            lambda: self._publish_profile_sections("both")
        )
        self.btn_profile_to_qgis.setMenu(self._menu_profile_qgis)
        pex.addWidget(self.btn_profile_to_qgis, 1)
        self._profile_export_box.hide()
        dyn.addWidget(self._profile_export_box)
        fl.addWidget(self._resources_dynamic)
        fl.addStretch(1)
        self._filters_panel = MosaicScroll()
        self._filters_panel.setWidget(self._filters_body)
        for _cell in (self.plan, self.longp, self.transp, self._filters_panel):
            _cell.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Expanding,
            )
            _cell.setMinimumSize(0, 0)
        grid.addWidget(self.plan, 0, 0)
        grid.addWidget(self.longp, 0, 1)
        grid.addWidget(self.transp, 1, 0)
        grid.addWidget(self._filters_panel, 1, 1)
        grid.setRowStretch(0, 1)
        grid.setRowStretch(1, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setRowMinimumHeight(0, 0)
        grid.setRowMinimumHeight(1, 0)
        grid.setColumnMinimumWidth(0, 0)
        grid.setColumnMinimumWidth(1, 0)
        self._wire_cross_hover()
        # Drag A/B on Plan once endpoints exist (hit-test in overlay).
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.plan.overlay._profile_drag = self._on_profile_endpoint_drag
        return stage

    def schedule_filter(self):
        self._filter_timer.start(120)
        self._touch_state()

    def import_csv(self):
        dlg = importer.ImportCsvDialog(self)
        exec_fn = getattr(dlg, "exec", None) or dlg.exec_
        if exec_fn() != dlg.Accepted:
            return
        mapping = dlg.result_mapping()
        if not mapping:
            return
        path = mapping["path"]
        label = os.path.basename(path)
        sheet = mapping.get("sheet") or ""
        if sheet:
            label = "%s · %s" % (label, sheet)
        try:
            with _qgis_busy("ARSYSplotQGIS: importing table"):
                layer, skipped = importer.build_pointz_layer(
                    path,
                    mapping["x"],
                    mapping["y"],
                    mapping["z"],
                    p2x_field=mapping.get("p2x") or "",
                    p2y_field=mapping.get("p2y") or "",
                    p2z_field=mapping.get("p2z") or "",
                    p3x_field=mapping.get("p3x") or "",
                    p3y_field=mapping.get("p3y") or "",
                    p3z_field=mapping.get("p3z") or "",
                    orient_field=mapping.get("orient") or "",
                    pendent_field=mapping.get("pendent") or "",
                    sheet=sheet,
                )
                self._remember_source("import", mapping)
                self._attach_source(layer, label)
        except Exception as exc:
            QMessageBox.warning(self, "Import", str(exc))
            return
        extra = " (%d rows skipped)" % skipped if skipped else ""
        self.iface.messageBar().pushInfo(
            "ARSYSplotQGIS", "Loaded %d points%s." % (layer.featureCount(), extra)
        )
        self._save_plugin_state()

    def load_refits_file(self):
        if self.source is None:
            QMessageBox.information(
                self,
                "Refits",
                "Load excavation points first, then load a .refits file.",
            )
            return
        start = DATA_DIR if os.path.isdir(DATA_DIR) else PLUGIN_DIR
        if self._refit_path:
            start = os.path.dirname(self._refit_path) or start
        path, _flt = QFileDialog.getOpenFileName(
            self,
            "Load refits",
            start,
            "Refits (*.refits);;All files (*)",
        )
        if not path:
            return
        self._load_refits_from_path(path, announce=True)

    def _load_refits_from_path(self, path, visible=None, announce=True):
        """Load ``.refits`` from ``path``; optional ``visible`` id set."""
        if self.source is None or not path:
            return False
        try:
            records, skipped = R.parse_refits_file(path)
        except R.RefitsError as exc:
            if announce:
                QMessageBox.warning(self, "Refits", str(exc))
            return False
        # Same site metres as the point cloud — reject if XY ranges never meet.
        align_msg = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            align_msg = R.xy_alignment_issue(records, L.xyz_extent(self.source))
        if align_msg:
            # Do not keep the rejected chains; leave any previously loaded set as-is.
            if announce:
                QMessageBox.warning(self, "Refits", align_msg)
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self.iface.messageBar().pushWarning("ARSYSplotQGIS", align_msg)
            return False
        self._refit_records = records
        self._refit_path = path
        all_ids = {rec["id"] for rec in records}
        if visible is None:
            self._refit_visible = set(all_ids)
        else:
            keep = set(visible) & all_ids
            self._refit_visible = keep if keep else set(all_ids)
        chk = getattr(self, "chk_refits_on", None)
        if chk is not None:
            chk.blockSignals(True)
            chk.setChecked(True)
            chk.blockSignals(False)
        self._ensure_refit_layers()
        self._rebuild_refit_layers(refresh=True)
        self._rebuild_refit_chips()
        self._set_refit_controls_enabled(True)
        self._refresh_open_3d()
        label = os.path.basename(path)
        extra = " (%d rows skipped)" % len(skipped) if skipped else ""
        status = "%s — %d refit(s)%s" % (label, len(records), extra)
        tip = path
        if skipped:
            tip = "%s\n%d row(s) skipped." % (path, len(skipped))
        self.lbl_refits_file.setText(status)
        self.lbl_refits_file.setToolTip(tip)
        if announce:
            self.iface.messageBar().pushInfo(
                "ARSYSplotQGIS",
                "Loaded %d refit(s)%s." % (len(records), extra),
            )
        self._touch_state()
        return True

    def clear_refits(self, refresh=True):
        """Unload refits (new source / reset). Not exposed in the Refits tab UI."""
        if not isinstance(refresh, bool):
            refresh = True
        self._refit_records = []
        self._refit_path = ""
        self._refit_visible = set()
        self._refit_colors = {}
        for lyr in (
            self.refit_layer,
            self.long_refit_layer,
            self.trans_refit_layer,
        ):
            L.release_private(lyr)
        self.refit_layer = None
        self.long_refit_layer = None
        self.trans_refit_layer = None
        if getattr(self, "btn_refits_load", None) is not None:
            self._set_refit_controls_enabled(False)
            chk = getattr(self, "chk_refits_on", None)
            if chk is not None:
                chk.blockSignals(True)
                chk.setChecked(True)
                chk.blockSignals(False)
            self.lbl_refits_file.setText("No refits loaded.")
            self.lbl_refits_file.setToolTip("")
            self.btn_refits_load.setToolTip(
                L.html_tooltip(
                    "Load a **``.refits``** file (id|name|points).",
                    "Branches: separate directed chains with ``/``.",
                    "Polylines are drawn on Plan, Long and Trans. They never enter Density (KDE).",
                )
            )
        self._rebuild_refit_chips()
        if refresh:
            self._refresh_canvases()
        self._refresh_open_3d()


    def _refits_projected(self):
        """True when a file is loaded and the On switch projects remountings."""
        if not getattr(self, "_refit_records", None):
            return False
        chk = getattr(self, "chk_refits_on", None)
        if chk is None:
            return True
        return bool(chk.isChecked())

    def _refit_payload_for_3d(self):
        """Visible remounting chains for the 3D viewer (empty if On is Off)."""
        if not self._refits_projected():
            return []
        dark = getattr(self, "ui_theme", "dark") == "dark"
        mono = self._refit_node_black()
        direction = self._refit_direction_on()
        nodes = self._refit_node_shape() is not None
        vis = getattr(self, "_refit_visible", None)
        ranges = self._xyz_filter_ranges()
        colors = getattr(self, "_refit_colors", {}) or {}
        out = []
        for rec in self._refit_records or []:
            rid = rec.get("id")
            if vis is not None and rid not in vis:
                continue
            if not R.refit_in_xyz(rec, ranges):
                continue
            if mono:
                color = R._mono_ink(dark)
            else:
                color = QColor(colors.get(str(rid), QColor("#888888")))
            for chain in R._record_parts(rec):
                if len(chain) < 2:
                    continue
                pts = []
                for pt in chain:
                    try:
                        pts.append(
                            (float(pt[0]), float(pt[1]), float(pt[2]))
                        )
                    except (TypeError, ValueError, IndexError):
                        pts = []
                        break
                if len(pts) < 2:
                    continue
                out.append({
                    "points": pts,
                    "color": QColor(color),
                    "direction": direction,
                    "nodes": nodes,
                })
        return out

    def _refresh_open_3d(self):
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            view3d.refresh_open_views(
                self.iface,
                self.source,
                self.group_field,
                display_mode=self._draw_mode_for_3d(),
                arrow_size=self.arrow_size,
                refits=self._refit_payload_for_3d(),
                **self._vector_draw_kwargs(),
                **self._size_kwargs_for_3d(),
            )

    def _on_refits_on_toggled(self, *_args):
        if not getattr(self, "_refit_records", None):
            return
        self._refresh_canvases()
        self._refresh_open_3d()

    def _set_refit_controls_enabled(self, on):
        on = bool(on)
        for name in (
            "chk_refits_on",
            "btn_refits_all",
            "btn_refits_none",
            "cmb_refit_line",
            "spn_refit_width",
            "chk_refit_direction",
            "spn_refit_arrow",
            "cmb_refit_node",
            "spn_refit_node_dim",
            "chk_refit_node_black",
        ):
            w = getattr(self, name, None)
            if w is not None:
                w.setEnabled(on)

    def _refit_line_style(self):
        cmb = getattr(self, "cmb_refit_line", None)
        if cmb is None:
            return "solid"
        data = cmb.currentData()
        return data if data else "solid"

    def _refit_width_mm(self):
        spn = getattr(self, "spn_refit_width", None)
        if spn is None:
            return R.WIDTH_MM_DEFAULT
        return float(spn.value())

    def _refit_direction_on(self):
        chk = getattr(self, "chk_refit_direction", None)
        if chk is None:
            return True
        return bool(chk.isChecked())

    def _refit_arrow_mm(self):
        spn = getattr(self, "spn_refit_arrow", None)
        if spn is None:
            return R.ARROW_MM_DEFAULT
        return float(spn.value())

    def _refit_node_shape(self):
        cmb = getattr(self, "cmb_refit_node", None)
        if cmb is None:
            return R.NODE_SHAPE_DEFAULT
        return cmb.currentData()

    def _refit_node_mm(self):
        spn = getattr(self, "spn_refit_node_dim", None)
        if spn is None:
            return R.NODE_MM_DEFAULT
        return float(spn.value())

    def _refit_node_black(self):
        chk = getattr(self, "chk_refit_node_black", None)
        if chk is None:
            return False
        return bool(chk.isChecked())

    def _apply_refit_style(self, refresh=True, for_paper=False):
        layer = getattr(self, "refit_layer", None)
        if layer is None:
            return
        # Screen Black: white on Dark chrome. Paper/SVG/PNG: always black ink
        # (white sheet) — same idea as density isolines for_paper.
        dark_ui = (
            False
            if for_paper
            else (getattr(self, "ui_theme", "dark") == "dark")
        )
        self._refit_colors = R.style_by_id(
            layer,
            cmap=self._refit_colors,
            width_mm=self._refit_width_mm(),
            line_style=self._refit_line_style(),
            direction=self._refit_direction_on(),
            arrow_mm=self._refit_arrow_mm(),
            node_shape=self._refit_node_shape(),
            node_mm=self._refit_node_mm(),
            node_black=self._refit_node_black(),
            dark_ui=dark_ui,
        )
        L.copy_renderer(layer, self.long_refit_layer)
        L.copy_renderer(layer, self.trans_refit_layer)
        if refresh:
            self._refresh_canvases()

    def _on_refit_style_changed(self, *_args):
        if not getattr(self, "_refit_records", None):
            return
        self._apply_refit_style(refresh=True)
        self._refresh_open_3d()

    def _ensure_refit_layers(self):
        if self.source is None:
            return
        crs = self.source.crs()
        if self.refit_layer is None:
            self.refit_layer = R.make_plan_layer(
                self.source.name() + " · refits", crs
            )
            L.keep_private(self.refit_layer)
        if self.long_refit_layer is None:
            self.long_refit_layer = R.make_section_layer(
                self.source.name() + " · XZ refits", crs
            )
            L.keep_private(self.long_refit_layer)
        if self.trans_refit_layer is None:
            self.trans_refit_layer = R.make_section_layer(
                self.source.name() + " · YZ refits", crs
            )
            L.keep_private(self.trans_refit_layer)
        # Keep overlay CRS locked to the point cloud (heal stale 25831 layers).
        if crs is not None and crs.isValid():
            for lyr in (
                self.refit_layer,
                self.long_refit_layer,
                self.trans_refit_layer,
            ):
                if lyr is None:
                    continue
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    lyr.setCrs(crs)

    def _xyz_filter_ranges(self):
        """Active Resources XYZ window ``{x,y,z: (lo, hi)}``, or ``None``."""
        rx = getattr(self, "rng_x", None)
        ry = getattr(self, "rng_y", None)
        rz = getattr(self, "rng_z", None)
        if rx is None or ry is None or rz is None:
            return None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            return {
                "x": rx.values(),
                "y": ry.values(),
                "z": rz.values(),
            }
        return None

    def _rebuild_refit_layers(self, refresh=True):
        if not self._refit_records or self.source is None:
            return
        self._ensure_refit_layers()
        vis = self._refit_visible
        ranges = self._xyz_filter_ranges()
        R.fill_plan_layer(
            self.refit_layer,
            self._refit_records,
            visible_ids=vis,
            ranges=ranges,
        )
        z_s = self._z_stretch()
        prof = self._profile_spec()
        if getattr(self, "_profile_engaged", False) and prof is None:
            L.clear_section(self.long_refit_layer)
            L.clear_section(self.trans_refit_layer)
        else:
            R.fill_section_layer(
                self.long_refit_layer,
                self._refit_records,
                "long",
                z_stretch=z_s,
                profile=prof,
                visible_ids=vis,
                ranges=ranges,
            )
            R.fill_section_layer(
                self.trans_refit_layer,
                self._refit_records,
                "trans",
                z_stretch=z_s,
                profile=prof,
                visible_ids=vis,
                ranges=ranges,
            )
        self._apply_refit_style(refresh=refresh)

    def _rebuild_refit_chips(self):
        layout = getattr(self, "refit_layout", None)
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        self._refit_btns = {}
        for rec in self._refit_records or []:
            rid = rec["id"]
            label = rec["name"] or str(rid)
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(rid in self._refit_visible)
            btn.setToolTip(L.html_tooltip("Refit **%s** (id %d)" % (label, rid)))
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            color = self._refit_colors.get(str(rid), QColor("#888"))
            hexcol = css_hex(color)
            btn.setStyleSheet(
                "QPushButton { background:%s; color:#fff; text-align:center;"
                "  font-size:10px; padding:1px 6px; border-radius:3px;"
                "  min-height:16px; max-height:18px; }"
                "QPushButton:checked { background:%s; }"
                "QPushButton:!checked { background:#5a554e; color:#c8c2b8; }"
                % (hexcol, hexcol)
            )
            btn.adjustSize()
            btn.toggled.connect(lambda _on, i=rid: self._on_refit_chip(i))
            layout.addWidget(btn)
            self._refit_btns[rid] = btn
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._sync_zoom_controls(rebuild_chips=True)

    def _on_refit_chip(self, rid):
        btn = (self._refit_btns or {}).get(rid)
        if btn is None:
            return
        if btn.isChecked():
            self._refit_visible.add(rid)
        else:
            self._refit_visible.discard(rid)
        self._rebuild_refit_layers(refresh=True)
        self._refresh_open_3d()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._sync_zoom_controls(rebuild_chips=False)

    def _set_all_refits(self, on):
        if on:
            self._refit_visible = {rec["id"] for rec in self._refit_records}
        else:
            self._refit_visible = set()
        for rid, btn in (self._refit_btns or {}).items():
            btn.blockSignals(True)
            btn.setChecked(on and rid in self._refit_visible)
            btn.blockSignals(False)
        self._rebuild_refit_layers(refresh=True)
        self._refresh_open_3d()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._sync_zoom_controls(rebuild_chips=False)

    def load_sample(self):
        path = importer.SAMPLE_CSV
        if not os.path.isfile(path):
            QMessageBox.warning(
                self, "Sample", "sample.csv was not found in the plugin data/ folder."
            )
            return
        mapping = {
            "path": path,
            "sheet": "",
            "x": "p1x",
            "y": "p1y",
            "z": "p1z",
            "p2x": "p2x",
            "p2y": "p2y",
            "p2z": "p2z",
            "p3x": "p3x",
            "p3y": "p3y",
            "p3z": "p3z",
            "orient": "",
            "pendent": "",
        }
        try:
            with _qgis_busy("ARSYSplotQGIS: loading sample"):
                layer, skipped = importer.build_pointz_layer(
                    path,
                    "p1x",
                    "p1y",
                    "p1z",
                    p2x_field="p2x",
                    p2y_field="p2y",
                    p2z_field="p2z",
                    p3x_field="p3x",
                    p3y_field="p3y",
                    p3z_field="p3z",
                )
                self._remember_source("sample", mapping)
                self._attach_source(layer, "sample.csv")
        except Exception as exc:
            QMessageBox.warning(self, "Sample", str(exc))
            return
        extra = " (%d rows skipped)" % skipped if skipped else ""
        self.iface.messageBar().pushInfo(
            "ARSYSplotQGIS",
            "Loaded sample: %d points%s." % (layer.featureCount(), extra),
        )
        self._save_plugin_state()

    def _is_user_layer(self, layer):
        if layer is None or not hasattr(layer, "wkbType"):
            return False
        if layer.customProperty("arsysplotqgis"):
            return False
        return True

    def _layer_switch_on(self, layer):
        """Legend checkbox (the eye/switch), not the highlighted row."""
        if layer is None:
            return False
        root = QgsProject.instance().layerTreeRoot()
        node = root.findLayer(layer.id())
        if node is None:
            return True
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            return bool(node.itemVisibilityChecked())
        return bool(node.isVisible())

    def _visible_user_point_layers(self):
        out = []
        root = QgsProject.instance().layerTreeRoot()
        for node in root.findLayers():
            lyr = node.layer()
            if not self._is_user_layer(lyr):
                continue
            if not self._layer_switch_on(lyr):
                continue
            if (
                QgsWkbTypes.geometryType(lyr.wkbType())
                != QgsWkbTypes.GeometryType.PointGeometry
            ):
                continue
            out.append(lyr)
        return out

    def _remember_legend_layer(self, layer):
        if self._is_user_layer(layer):
            self._legend_layer = layer

    def _on_legend_selection(self, *_args):
        view = self.iface.layerTreeView()
        if view is None:
            return
        current = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            current = view.currentLayer()
        if self._is_user_layer(current):
            self._remember_legend_layer(current)
            return
        for lyr in view.selectedLayers() or []:
            if self._is_user_layer(lyr):
                self._remember_legend_layer(lyr)
                return

    def _watch_legend_layer(self):
        self._remember_legend_layer(self.iface.activeLayer())
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.iface.currentLayerChanged.connect(self._remember_legend_layer)
        view = self.iface.layerTreeView()
        if view is None:
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            view.currentLayerChanged.connect(self._remember_legend_layer)
        sel = view.selectionModel()
        if sel is not None:
            sel.selectionChanged.connect(self._on_legend_selection)
        self._on_legend_selection()

    def _selected_project_layer(self):
        """Prefer the layer with the legend switch ON, not only the focused row.

        Clicking a layer name (A) leaves it current even if its checkbox is
        off. Turning B on without clicking the name would otherwise still
        load A.
        """
        view = self.iface.layerTreeView()
        current = None
        if view is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                current = view.currentLayer()
            if not self._is_user_layer(current):
                node = view.currentNode()
                if node is not None and hasattr(node, "layer"):
                    current = node.layer()
        selected = []
        if view is not None:
            selected = list(view.selectedLayers() or [])
        visible = self._visible_user_point_layers()
        visible_ids = {lyr.id() for lyr in visible}

        def pick(*layers):
            for lyr in layers:
                if self._is_user_layer(lyr) and lyr.id() in visible_ids:
                    return lyr
            return None

        found = pick(current, *selected, self.iface.activeLayer(), self._legend_layer)
        if found is not None:
            return found
        if len(visible) == 1:
            return visible[0]
        if visible:
            return visible[0]
        if self._is_user_layer(current):
            return current
        if self._is_user_layer(self._legend_layer):
            return self._legend_layer
        return None

    def use_selected_layer(self):
        layer = self._selected_project_layer()
        if layer is None or not hasattr(layer, "wkbType"):
            QMessageBox.warning(
                self,
                "Layer",
                "Select a point layer in the QGIS layer list, then click "
                "Use selected layer.",
            )
            return
        if (
            QgsWkbTypes.geometryType(layer.wkbType())
            != QgsWkbTypes.GeometryType.PointGeometry
        ):
            QMessageBox.warning(self, "Layer", "Need a point layer.")
            return
        try:
            with _qgis_busy("ARSYSplotQGIS: reading layer"):
                style = L.imported_layer_style(layer)
                clone, skipped = L.clone_as_private_source(layer)
                extra = " (%d rows skipped)" % skipped if skipped else ""
                self._attach_source(clone, layer.name(), style=style)
        except Exception as exc:
            QMessageBox.warning(self, "Layer", str(exc))
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.iface.setActiveLayer(layer)
        self._legend_layer = layer
        nvec = 0
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            nvec = int(clone.customProperty("arsysplotqgis_vectors") or 0)
        vec_txt = (", %d vectors" % nvec) if nvec else ""
        self.iface.messageBar().pushInfo(
            "ARSYSplotQGIS",
            "Using a private copy of “%s”: %d points%s%s. "
            "The project layer is unchanged."
            % (
                layer.name(),
                clone.featureCount(),
                vec_txt,
                extra,
            ),
        )

    def publish_to_qgis(self):
        """Full loaded table → project memory layer (legend). Filters ignored."""
        if self.source is None or not self.source.isValid():
            QMessageBox.warning(
                self,
                "To QGIS",
                "Load data first (Import, Sample or Use selected layer).",
            )
            return
        try:
            with _qgis_busy("ARSYSplotQGIS: sending layer to QGIS"):
                label = ""
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    label = str(
                        self.source.customProperty("arsysplotqgis_file")
                        or self.source.name()
                        or ""
                    )
                if label:
                    label = os.path.splitext(os.path.basename(label))[0] or label
                published = L.publish_source_to_project(
                    self.source,
                    name=label or "ARSYSplot",
                )
        except Exception as exc:
            QMessageBox.warning(self, "To QGIS", str(exc))
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.iface.setActiveLayer(published)
            self.iface.zoomToActiveLayer()
        self.iface.messageBar().pushInfo(
            "ARSYSplotQGIS",
            "Added “%s” to the project (%d points, memory). "
            "Save the layer (e.g. GeoPackage) if you need it after closing QGIS."
            % (published.name(), published.featureCount()),
        )

    # ----- Profile (manual A–B profile) ------------------------------------

    def _profile_is_ready(self):
        return P.profile_ready(
            self._profile_a,
            self._profile_b,
            self._profile_wide_cm,
        )

    def _profile_spec(self):
        """Dict for ``rebuild_section(..., profile=)`` or None.

        Only while Profile is engaged. A/B may still be stored when Density
        suspends the profile so the cut can be restored later.
        """
        if not getattr(self, "_profile_engaged", False):
            return None
        if not self._profile_is_ready():
            return None
        a, b = self._profile_a, self._profile_b
        frame = P.segment_frame(a[0], a[1], b[0], b[1])
        wide_m = P.cm_to_m(self._profile_wide_cm)
        if frame is None or wide_m <= 0.0:
            return None
        return {"frame": frame, "wide_m": wide_m}

    def _on_opt_tab_changed(self, index):
        tabs = getattr(self, "opt_tabs", None)
        if tabs is None:
            return
        name = ""
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            name = str(tabs.tabText(index) or "")
        # Density ↔ Profile exclusive. Refits parks both
        # (points come back). General / Find do not; Redraw does explicitly.
        if name == "Density":
            self._engage_density_mode()
            return
        if name == "Profile":
            self._engage_profile_mode()
            return
        if name == "Refits":
            # Drop KDE + restore Draw → Points; park Profile (keep A/B/Wide).
            self._profile_turn_density_off()
            self._suspend_profile_for_density()
            return
        # Leaving Profile while still picking: drop the Plan cue.
        if self._profile_picking and name != "Profile":
            self._stop_profile_pick()
            self._set_plan_profile_cue(None)

    def _profile_turn_density_off(self):
        """Drop density surface and restore Draw → Points."""
        if not self.density_on:
            return
        self._set_density_on(False)

    def _suspend_profile_for_density(self):
        """Hide profile / use site-wide sections; keep A, B and Wide."""
        self._stop_profile_pick()
        self._set_plan_profile_cue(None)
        if not getattr(self, "_profile_engaged", False):
            # Still refresh overlay in case a stale profile is painted.
            self._apply_profile_visuals()
            return
        self._profile_engaged = False
        self._update_profile_ui()
        self._apply_profile_visuals()
        if self.source is not None:
            self._apply_filters_now()

    def _on_redraw_loaded(self):
        """General → Redraw: park Density and Profile; show loaded data."""
        self._clear_find_selection(keep_query=True)
        self._profile_turn_density_off()
        self._suspend_profile_for_density()

    def _engage_density_mode(self):
        """Entering Density tab: suspend Profile display; build KDE if loaded."""
        self._set_density_on(True)

    def _engage_profile_mode(self):
        """Entering Profile: off Density; restore A/B or start Pick A/B."""
        self._profile_engaged = True
        self._profile_turn_density_off()
        self._sync_profile_spins_from_state()
        self._update_profile_ui()
        self._apply_profile_visuals()
        if self.source is not None:
            self._apply_filters_now()
        # Auto workflow: incomplete profile → Pick A, then Pick B.
        if self.source is None:
            self._set_plan_profile_cue(None)
            return
        if self._profile_is_ready():
            self._set_plan_profile_cue(None)
            return
        if self._profile_a is None:
            self._start_profile_pick("A")
        elif self._profile_b is None:
            self._start_profile_pick("B")

    def _start_profile_pick(self, which):
        if self.source is None:
            return
        which = "A" if str(which).upper() == "A" else "B"
        self._profile_engaged = True
        self._profile_turn_density_off()
        self._profile_picking = which
        ov = getattr(getattr(self, "plan", None), "overlay", None)
        if ov is not None:
            ov._profile_click = self._on_profile_plan_click
            ov.setCursor(Qt.CursorShape.CrossCursor)
        cue = "Pick A on Plan" if which == "A" else "Pick B on Plan"
        self._set_plan_profile_cue(cue)
        self._update_profile_status(cue + "…")

    def _stop_profile_pick(self):
        self._profile_picking = None
        ov = getattr(getattr(self, "plan", None), "overlay", None)
        if ov is not None:
            ov._profile_click = None
            ov.setCursor(Qt.CursorShape.ArrowCursor)

    def _set_plan_profile_cue(self, text):
        """Show / hide blinking cue centred on the Plan title bar."""
        plan = getattr(self, "plan", None)
        lab = getattr(plan, "_cue_lab", None) if plan is not None else None
        timer = getattr(self, "_profile_cue_timer", None)
        if lab is None:
            return
        if not text:
            lab.clear()
            lab.setVisible(False)
            if timer is not None:
                timer.stop()
            return
        lab.setText(str(text))
        lab.setVisible(True)
        self._profile_cue_bright = True
        self._apply_plan_profile_cue_style(True)
        if timer is not None:
            timer.start()

    def _apply_plan_profile_cue_style(self, bright):
        plan = getattr(self, "plan", None)
        lab = getattr(plan, "_cue_lab", None) if plan is not None else None
        if lab is None:
            return
        which = self._profile_picking
        # Pick A = red cue; Pick B = blue cue (blink between saturated / soft).
        if which == "B":
            if bright:
                lab.setStyleSheet(
                    "color:#1a5cff; font-weight:800; font-size:13px;"
                    " letter-spacing:0.06em; background:rgba(40,100,255,0.20);"
                    " border:1px solid #3366ff; border-radius:4px; padding:2px 10px;"
                )
            else:
                lab.setStyleSheet(
                    "color:#66aaff; font-weight:800; font-size:13px;"
                    " letter-spacing:0.06em; background:rgba(100,160,255,0.18);"
                    " border:1px solid #6699ff; border-radius:4px; padding:2px 10px;"
                )
            return
        if bright:
            lab.setStyleSheet(
                "color:#ff1a1a; font-weight:800; font-size:13px;"
                " letter-spacing:0.06em; background:rgba(255,40,40,0.18);"
                " border:1px solid #ff3333; border-radius:4px; padding:2px 10px;"
            )
        else:
            lab.setStyleSheet(
                "color:#ff8888; font-weight:800; font-size:13px;"
                " letter-spacing:0.06em; background:rgba(255,100,100,0.16);"
                " border:1px solid #ff6666; border-radius:4px; padding:2px 10px;"
            )

    def _blink_plan_profile_cue(self):
        plan = getattr(self, "plan", None)
        lab = getattr(plan, "_cue_lab", None) if plan is not None else None
        if lab is None or not lab.isVisible():
            timer = getattr(self, "_profile_cue_timer", None)
            if timer is not None:
                timer.stop()
            return
        self._profile_cue_bright = not bool(getattr(self, "_profile_cue_bright", True))
        self._apply_plan_profile_cue_style(self._profile_cue_bright)

    def _on_profile_plan_click(self, px, py):
        which = self._profile_picking
        if which not in ("A", "B"):
            return
        xy = self._pane_map_xy(self.plan, px, py)
        if xy is None:
            return
        self._set_profile_point(which, xy[0], xy[1], from_spin=False)

    def _on_profile_endpoint_drag(self, which, map_x, map_y, phase):
        """Live-move A or B on Plan; rebuild LONG/TRANS when the drag ends."""
        which = "A" if str(which).upper() == "A" else "B"
        try:
            x, y = float(map_x), float(map_y)
        except (TypeError, ValueError):
            return
        if which == "A":
            self._profile_a = (x, y)
        else:
            self._profile_b = (x, y)
        self._profile_engaged = True
        self._sync_profile_spins_from_state()
        # Profile footprint follows the mouse; sections wait for release.
        self._apply_profile_visuals()
        if phase != "end":
            return
        self._profile_turn_density_off()
        self._update_profile_ui()
        if self._profile_is_ready() and self.source is not None:
            self._apply_filters_now()
        # Keep Pick B cue if B is still missing after dragging A.
        if self._profile_picking == "B" and self._profile_b is None:
            ov = getattr(getattr(self, "plan", None), "overlay", None)
            if ov is not None:
                ov._profile_click = self._on_profile_plan_click
                ov.setCursor(Qt.CursorShape.CrossCursor)
            self._set_plan_profile_cue("Pick B on Plan")
        elif self._profile_is_ready():
            self._stop_profile_pick()
            self._set_plan_profile_cue(None)

    def _set_profile_point(self, which, x, y, from_spin=False):
        try:
            x, y = float(x), float(y)
        except (TypeError, ValueError):
            return
        if which == "A":
            self._profile_a = (x, y)
            if not from_spin:
                self._sync_profile_spins_from_state()
            self._stop_profile_pick()
            self._profile_engaged = True
            self._profile_turn_density_off()
            self._update_profile_ui()
            self._apply_profile_visuals()
            if self.source is not None:
                self._apply_filters_now()
            # Automatically continue with B.
            self._start_profile_pick("B")
            return
        self._profile_b = (x, y)
        if not from_spin:
            self._sync_profile_spins_from_state()
        self._stop_profile_pick()
        self._set_plan_profile_cue(None)
        self._profile_engaged = True
        self._profile_turn_density_off()
        self._update_profile_ui()
        self._apply_profile_visuals()
        if self.source is not None:
            # Rebuild U/V sections and force-fit (see _refresh_canvases).
            self._apply_filters_now()

    def _sync_profile_spins_from_state(self):
        spins = (
            getattr(self, "spn_profile_ax", None),
            getattr(self, "spn_profile_ay", None),
            getattr(self, "spn_profile_bx", None),
            getattr(self, "spn_profile_by", None),
        )
        if any(s is None for s in spins):
            return
        for s in spins:
            s.blockSignals(True)
        a, b = self._profile_a, self._profile_b
        if a is not None:
            self.spn_profile_ax.setEnabled(True)
            self.spn_profile_ay.setEnabled(True)
            self.spn_profile_ax.setValue(a[0])
            self.spn_profile_ay.setValue(a[1])
        if b is not None:
            self.spn_profile_bx.setEnabled(True)
            self.spn_profile_by.setEnabled(True)
            self.spn_profile_bx.setValue(b[0])
            self.spn_profile_by.setValue(b[1])
        for s in spins:
            s.blockSignals(False)

    def _on_profile_a_coords(self, *_args):
        if getattr(self, "spn_profile_ax", None) is None:
            return
        if not self.spn_profile_ax.isEnabled():
            return
        self._profile_a = (
            self.spn_profile_ax.value(),
            self.spn_profile_ay.value(),
        )
        self._after_profile_endpoint_change()

    def _on_profile_b_coords(self, *_args):
        if getattr(self, "spn_profile_bx", None) is None:
            return
        if not self.spn_profile_bx.isEnabled():
            return
        self._profile_b = (
            self.spn_profile_bx.value(),
            self.spn_profile_by.value(),
        )
        self._after_profile_endpoint_change()

    def _after_profile_endpoint_change(self):
        self._profile_engaged = True
        self._profile_turn_density_off()
        # Typing A then B: advance cue / finish like clicks.
        if self._profile_a is not None and self._profile_b is None:
            self._start_profile_pick("B")
        elif self._profile_is_ready():
            self._stop_profile_pick()
            self._set_plan_profile_cue(None)
        self._update_profile_ui()
        self._apply_profile_visuals()
        if self.source is not None:
            self._apply_filters_now()

    def _on_profile_wide(self, value):
        try:
            self._profile_wide_cm = float(value)
        except (TypeError, ValueError):
            self._profile_wide_cm = 10.0
        if self._profile_engaged or self._profile_is_ready():
            self._profile_engaged = True
            self._update_profile_ui()
            self._apply_profile_visuals()
            if self.source is not None and self._profile_is_ready():
                self._apply_filters_now()

    def _count_profile_points(self):
        src = self.source
        if src is None or not self._profile_is_ready():
            return 0
        a, b = self._profile_a, self._profile_b
        frame = P.segment_frame(a[0], a[1], b[0], b[1])
        wide_m = P.cm_to_m(self._profile_wide_cm)
        if frame is None:
            return 0
        n = 0
        for feat in src.getFeatures():
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue
            pt = geom.constGet()
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                if P.in_corridor(float(pt.x()), float(pt.y()), frame, wide_m):
                    n += 1
        return n

    def _update_profile_status(self, text=None):
        lab = getattr(self, "lbl_profile_status", None)
        if lab is None:
            return
        if text is not None:
            lab.setText(text)
            return
        if self._profile_picking in ("A", "B"):
            lab.setText(
                "Follow the blinking cue on Plan — pick point %s."
                % self._profile_picking
            )
            return
        if self._profile_is_ready():
            n = self._count_profile_points()
            lab.setText(
                "Profile: %d point%s\n"
                "Drag A/B on Plan to adjust" % (n, "" if n == 1 else "s")
            )
        elif self._profile_a is None and self._profile_b is None:
            lab.setText("Pick A then B on Plan (blinking cue on the Plan bar).")
        elif self._profile_b is None:
            lab.setText("Point A set — pick B on Plan (or drag A to adjust).")
        else:
            lab.setText("A and B are too close, or Wide is zero.")

    def _update_profile_ui(self):
        self._update_profile_status()
        has = self.source is not None
        ready = self._profile_is_ready()
        for w in (
            getattr(self, "btn_profile_new", None),
            getattr(self, "spn_profile_wide", None),
        ):
            if w is not None:
                w.setEnabled(has)
        if has:
            for sp in (
                getattr(self, "spn_profile_ax", None),
                getattr(self, "spn_profile_ay", None),
                getattr(self, "spn_profile_bx", None),
                getattr(self, "spn_profile_by", None),
            ):
                if sp is not None:
                    sp.setEnabled(True)
        self._sync_profile_export_box(ready)

    def _sync_profile_export_box(self, ready=None):
        box = getattr(self, "_profile_export_box", None)
        if box is None:
            return
        if ready is None:
            ready = self._profile_is_ready()
        # Only while Profile is the active mode (not while Density suspends it).
        show = bool(getattr(self, "_profile_engaged", False))
        box.setVisible(show)
        for w in (
            getattr(self, "btn_profile_csv", None),
            getattr(self, "btn_profile_to_qgis", None),
        ):
            if w is not None:
                w.setEnabled(bool(ready) and self.source is not None)
        for act in (
            getattr(self, "_act_profile_qgis_long", None),
            getattr(self, "_act_profile_qgis_trans", None),
            getattr(self, "_act_profile_qgis_both", None),
        ):
            if act is not None:
                act.setEnabled(bool(ready) and self.source is not None)

    def _profile_source_basename(self):
        """Stem of the loaded data file/layer name (for export defaults)."""
        base = ""
        src = getattr(self, "source", None)
        if src is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                base = str(src.customProperty("arsysplotqgis_file") or src.name() or "")
        if base:
            base = os.path.splitext(os.path.basename(base))[0] or base
        base = re.sub(r"[^\w\-]+", "_", (base or "ARSYSplot").strip())
        return base.strip("_") or "ARSYSplot"

    def _export_profile_csv(self):
        """Save profile records (Group ∩ Resources) as CSV + U/V / plan axis."""
        if self.source is None or not self.source.isValid():
            QMessageBox.warning(
                self,
                "Export CSV",
                "Load data first (Import, Sample or Use selected layer).",
            )
            return
        spec = self._profile_spec()
        if spec is None:
            QMessageBox.warning(
                self,
                "Export CSV",
                "Define a profile first (Pick A and B on Plan).",
            )
            return
        from datetime import date

        suggested = "%s_SelectedProfile_%s.csv" % (
            self._profile_source_basename(),
            date.today().strftime("%Y%m%d"),
        )
        path, _flt = QFileDialog.getSaveFileName(
            self,
            "Export profile CSV",
            suggested,
            "CSV (*.csv);;All files (*)",
        )
        if not path:
            return
        if not path.lower().endswith(".csv"):
            path = path + ".csv"
        frame = spec["frame"]
        wide_m = spec["wide_m"]
        plan_axis = P.long_plan_axis(frame)
        fields = [f.name() for f in self.source.fields()]
        extra = [
            "X",
            "Y",
            "Z",
            "dist_AB",
            "offset",
            "plan_%s" % plan_axis.upper(),
        ]
        n = 0
        try:
            with open(path, "w", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                writer.writerow(fields + extra)
                for feat in self.source.getFeatures():
                    geom = feat.geometry()
                    if geom is None or geom.isEmpty():
                        continue
                    pt = geom.constGet()
                    try:
                        x = float(pt.x())
                        y = float(pt.y())
                        z = float(pt.z()) if pt.is3D() else 0.0
                    except (AttributeError, TypeError, ValueError):
                        continue
                    if not P.in_corridor(x, y, frame, wide_m):
                        continue
                    uv = P.to_uv(x, y, frame)
                    if uv is None:
                        continue
                    u, v = uv
                    h = P.long_h_from_uv(u, frame)
                    if h is None:
                        continue
                    row = []
                    for name in fields:
                        val = feat[name]
                        if val is None or str(val) in ("NULL", "None"):
                            row.append("")
                        else:
                            row.append(val)
                    row.extend([x, y, z, u, v, h])
                    writer.writerow(row)
                    n += 1
        except OSError as exc:
            QMessageBox.warning(self, "Export CSV", str(exc))
            return
        self.iface.messageBar().pushInfo(
            "ARSYSplotQGIS",
            "Wrote %d profile point%s to %s."
            % (n, "" if n == 1 else "s", os.path.basename(path)),
        )

    def _publish_profile_sections(self, which="both"):
        """Add Profile LONG and/or TRANS section layers to the QGIS project."""
        if self.source is None or not self.source.isValid():
            QMessageBox.warning(
                self,
                "To QGIS",
                "Load data first (Import, Sample or Use selected layer).",
            )
            return
        if not self._profile_is_ready():
            QMessageBox.warning(
                self,
                "To QGIS",
                "Define a profile first (Pick A and B on Plan).",
            )
            return
        which = str(which or "both").lower()
        want_long = which in ("long", "both", "all")
        want_trans = which in ("trans", "both", "all")
        if not want_long and not want_trans:
            want_long = want_trans = True
        long_axis = "X"
        trans_axis = "Y"
        spec = self._profile_spec()
        if spec is not None:
            long_axis = P.long_plan_axis(spec["frame"]).upper()
            trans_axis = P.trans_plan_axis(spec["frame"]).upper()
        base = self._profile_source_basename()
        published = []
        try:
            with _qgis_busy("ARSYSplotQGIS: sending profile sections to QGIS"):
                if want_long:
                    lyr = getattr(self, "long_layer", None)
                    if lyr is None or not lyr.isValid() or lyr.featureCount() < 1:
                        raise ValueError("LONG section has no points yet.")
                    published.append(
                        L.publish_vector_to_project(
                            lyr,
                            name="%s · Profile LONG (%s/Z)" % (base, long_axis),
                        )
                    )
                if want_trans:
                    lyr = getattr(self, "trans_layer", None)
                    if lyr is None or not lyr.isValid() or lyr.featureCount() < 1:
                        raise ValueError("TRANS section has no points yet.")
                    published.append(
                        L.publish_vector_to_project(
                            lyr,
                            name="%s · Profile TRANS (%s/Z)" % (base, trans_axis),
                        )
                    )
        except Exception as exc:
            QMessageBox.warning(self, "To QGIS", str(exc))
            return
        if not published:
            QMessageBox.warning(self, "To QGIS", "Nothing to publish.")
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.iface.setActiveLayer(published[0])
            self.iface.zoomToActiveLayer()
        names = ", ".join("“%s”" % lyr.name() for lyr in published)
        self.iface.messageBar().pushInfo(
            "ARSYSplotQGIS",
            "Added %s (point section layers only, same as LONG/TRANS panes). "
            "Save as GeoPackage to keep them." % names,
        )

    def _apply_profile_visuals(self):
        """Profile overlay on Plan + LONG/TRANS titles/axis labels."""
        plan = getattr(self, "plan", None)
        longp = getattr(self, "longp", None)
        transp = getattr(self, "transp", None)
        ready = self._profile_is_ready()
        engaged = bool(getattr(self, "_profile_engaged", False))
        a = self._profile_a if engaged else None
        b = self._profile_b if engaged else None
        if plan is not None and getattr(plan, "overlay", None) is not None:
            poly = None
            if (
                engaged
                and ready
                and self._profile_a is not None
                and self._profile_b is not None
            ):
                poly = P.corridor_polygon(
                    self._profile_a[0],
                    self._profile_a[1],
                    self._profile_b[0],
                    self._profile_b[1],
                    P.cm_to_m(self._profile_wide_cm),
                )
            # Marks only while Profile is engaged (hidden under Density).
            plan.overlay.set_profile_corridor(poly, a=a, b=b)
        if engaged and ready:
            # LONG = dominant Plan axis; TRANS = the other Plan axis (same ticks).
            long_ax = "x"
            trans_ax = "y"
            spec = self._profile_spec()
            if spec is not None:
                long_ax = P.long_plan_axis(spec["frame"])
                trans_ax = P.trans_plan_axis(spec["frame"])
            long_lab = long_ax.upper()
            trans_lab = trans_ax.upper()
            if longp is not None:
                longp._title_lab.setText("Longitudinal · %s / Z" % long_lab)
                longp.h_axis = long_ax
                longp.h_label = long_lab
                longp.overlay.h_axis = long_ax
                longp.overlay.h_label = long_lab
            if transp is not None:
                transp._title_lab.setText("Transversal · %s / Z" % trans_lab)
                transp.h_axis = trans_ax
                transp.h_label = trans_lab
                transp.overlay.h_axis = trans_ax
                transp.overlay.h_label = trans_lab
        else:
            if longp is not None:
                longp._title_lab.setText("Longitudinal · X / Z")
                longp.h_axis = "x"
                longp.h_label = "X"
                longp.overlay.h_axis = "x"
                longp.overlay.h_label = "X"
            if transp is not None:
                transp._title_lab.setText("Transversal · Y / Z")
                transp.h_axis = "y"
                transp.h_label = "Y"
                transp.overlay.h_axis = "y"
                transp.overlay.h_label = "Y"
        for pane in (longp, transp, plan):
            if pane is not None and getattr(pane, "overlay", None) is not None:
                pane.overlay.update()

    def _clear_profile_endpoints(self):
        """Forget A/B and reset coordinate spins (no canvas rebuild)."""
        self._stop_profile_pick()
        self._set_plan_profile_cue(None)
        self._profile_a = None
        self._profile_b = None
        for sp in (
            getattr(self, "spn_profile_ax", None),
            getattr(self, "spn_profile_ay", None),
            getattr(self, "spn_profile_bx", None),
            getattr(self, "spn_profile_by", None),
        ):
            if sp is None:
                continue
            sp.blockSignals(True)
            sp.setValue(0.0)
            sp.setEnabled(False)
            sp.blockSignals(False)

    def _reset_profile_autostretch(self):
        """Drop auto Stretch Z from a previous profile."""
        self._profile_autostretch_key = None
        if not getattr(self, "_profile_stretch_auto", False):
            return
        self._profile_stretch_auto = False
        chk = getattr(self, "chk_z_stretch", None)
        spn = getattr(self, "spn_z_stretch", None)
        if chk is not None:
            chk.blockSignals(True)
            chk.setChecked(False)
            chk.blockSignals(False)
        self.z_stretch_on = False
        if spn is not None:
            spn.blockSignals(True)
            spn.setEnabled(False)
            spn.setValue(2.0)
            spn.blockSignals(False)
        self.z_stretch_factor = 2.0

    def clear_profile(self, rebuild=True):
        """Leave profile mode: drop profile and restore site-wide LONG/TRANS."""
        self._clear_profile_endpoints()
        self._profile_engaged = False
        self._reset_profile_autostretch()
        self._update_profile_ui()
        self._apply_profile_visuals()
        if rebuild and self.source is not None:
            self._apply_filters_now()

    def _new_profile(self):
        """Clear profile and start Pick A — LONG/TRANS stay empty until B."""
        self._clear_profile_endpoints()
        self._profile_engaged = True
        self._reset_profile_autostretch()
        self._profile_turn_density_off()
        # Empty section panes (do NOT flash site-wide XZ/YZ).
        for lyr in (
            getattr(self, "long_layer", None),
            getattr(self, "trans_layer", None),
            getattr(self, "long_line_layer", None),
            getattr(self, "trans_line_layer", None),
        ):
            L.clear_section(lyr)
        self._update_profile_ui()
        self._apply_profile_visuals()
        self._refresh_canvases()
        if self.source is not None:
            self._start_profile_pick("A")
        else:
            self._update_profile_status("Load data first, then New Profile.")

    def _drop_plugin_layers(self, keep_source=None):
        self._drop_density_layers()
        for lyr in (
            self.long_layer,
            self.trans_layer,
            self.line_layer,
            self.long_line_layer,
            self.trans_line_layer,
            self.refit_layer,
            self.long_refit_layer,
            self.trans_refit_layer,
            self.size_layer,
            self.long_size_layer,
            self.trans_size_layer,
        ):
            L.release_private(lyr)
        src = self.source
        if (
            src is not None
            and src is not keep_source
            and src.customProperty("arsysplotqgis") == "source"
        ):
            L.release_private(src)
        if keep_source is None:
            self.source = None
            self._source_point_total = 0
        self.long_layer = None
        self.trans_layer = None
        self.line_layer = None
        self.long_line_layer = None
        self.trans_line_layer = None
        self.refit_layer = None
        self.long_refit_layer = None
        self.trans_refit_layer = None
        self.size_layer = None
        self.long_size_layer = None
        self.trans_size_layer = None
        self._size_fields = None

    def _attach_source(self, layer, label, style=None):
        self._drop_plugin_layers(keep_source=layer)
        L.clear_plugin_legend()
        self.source = layer
        # Memory providers report the same count with/without subsetString, so
        # cache the unfiltered total once (empty subset) for the status line.
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            layer.setSubsetString("")
        try:
            self._source_point_total = int(layer.featureCount())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            self._source_point_total = 0
        if getattr(self, "btn_to_qgis", None) is not None:
            self.btn_to_qgis.setEnabled(layer is not None and layer.isValid())
        # New data: drop any previous profile and refits.
        self.clear_profile(rebuild=False)
        self.clear_refits(refresh=False)
        if layer.customProperty("arsysplotqgis") == "source":
            L.keep_private(layer)
        style = style or {}
        self._imported_cmap = dict(style.get("cmap") or {})
        if style.get("field"):
            self.group_field = style["field"]
        else:
            # Prefer material (empty cells already stored as (empty)).
            self.group_field = L.guess_group_field(layer)
        imported_size = style.get("size")
        if imported_size:
            self.point_size = max(0.0, min(10.0, float(imported_size)))
            slider = max(0, min(1000, int(round(self.point_size * 100.0))))
            self.sld_size.blockSignals(True)
            self.sld_size.setValue(slider)
            self.sld_size.blockSignals(False)
            self.lbl_size.setText("%.2f mm" % self.point_size)
        self.long_layer = L.make_section_layer(
            layer.name() + " · XZ", layer.crs(), layer.fields()
        )
        self.trans_layer = L.make_section_layer(
            layer.name() + " · YZ", layer.crs(), layer.fields()
        )
        self.line_layer = L.make_line_layer(
            layer.name() + " · vec", layer.crs(), layer.fields()
        )
        self.long_line_layer = L.make_section_line_layer(
            layer.name() + " · XZ vec", layer.crs(), layer.fields()
        )
        self.trans_line_layer = L.make_section_line_layer(
            layer.name() + " · YZ vec", layer.crs(), layer.fields()
        )
        self._size_fields = L.resolve_size_fields(layer)
        self.size_layer = None
        self.long_size_layer = None
        self.trans_size_layer = None
        if self._size_fields:
            self.size_layer = L.make_size_layer(
                layer.name() + " · size", layer.crs(), layer.fields()
            )
            self.long_size_layer = L.make_size_layer(
                layer.name() + " · XZ size",
                layer.crs(),
                layer.fields(),
                section=True,
            )
            self.trans_size_layer = L.make_size_layer(
                layer.name() + " · YZ size",
                layer.crs(),
                layer.fields(),
                section=True,
            )
        for lyr in (
            self.long_layer,
            self.trans_layer,
            self.line_layer,
            self.long_line_layer,
            self.trans_line_layer,
            self.size_layer,
            self.long_size_layer,
            self.trans_size_layer,
        ):
            L.keep_private(lyr)
        self.display_mode = "points"
        self._user_picked_draw = False
        self.btn_draw_points.setChecked(True)
        chk_size = getattr(self, "chk_size", None)
        if chk_size is not None:
            chk_size.blockSignals(True)
            chk_size.setChecked(False)
            chk_size.setEnabled(bool(self._size_fields))
            chk_size.blockSignals(False)
        self._sync_size_transparent_enabled()
        self.lbl_file.setText(label)
        self.btn_3d.setEnabled(True)
        self.btn_reset.setEnabled(True)
        if getattr(self, "btn_measure", None) is not None:
            self.btn_measure.setEnabled(True)
        if getattr(self, "btn_recalc_angles", None) is not None:
            self.btn_recalc_angles.setEnabled(True)
        if getattr(self, "btn_redraw", None) is not None:
            self.btn_redraw.setEnabled(True)
        if getattr(self, "btn_to_qgis", None) is not None:
            self.btn_to_qgis.setEnabled(True)
        self._sync_density_controls()
        self._update_profile_ui()
        # If Options already sits on Density, build the surface for the new data.
        tabs = getattr(self, "opt_tabs", None)
        if tabs is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                if str(tabs.tabText(tabs.currentIndex()) or "") == "Density":
                    self._engage_density_mode()
        if getattr(self, "chk_point_info", None) is not None:
            self.chk_point_info.setEnabled(True)
            self.chk_point_info_large.setEnabled(bool(self.chk_point_info.isChecked()))
        self._set_find_enabled(True)
        self._clear_find_selection(keep_query=False)
        self._fill_group_combo()
        self._reset_range_bounds()
        self._rebuild_group_buttons()
        self._set_all_groups(True)
        self._apply_filters_now()
        self.plan.show_layer(
            self._pane_layers(self.plan),
            adaptive=True,
            fit_from=self._pane_fit_layers(self.plan),
        )
        self.longp.show_layer(
            self._pane_layers(self.longp),
            adaptive=True,
            fit_from=self._pane_fit_layers(self.longp),
        )
        self.transp.show_layer(
            self._pane_layers(self.transp),
            adaptive=True,
            fit_from=self._pane_fit_layers(self.transp),
        )
        self._capture_home_extents()
        self._refresh_quadre_formatters()

    def _fill_group_combo(self):
        self.cmb_group.blockSignals(True)
        self.cmb_group.clear()
        for f in self.source.fields():
            self.cmb_group.addItem(f.name())
        idx = self.cmb_group.findText(self.group_field)
        if idx >= 0:
            self.cmb_group.setCurrentIndex(idx)
        self.cmb_group.blockSignals(False)

    def _on_group_field(self, name):
        if not self.source or not name:
            return
        self.group_field = name
        self._rebuild_group_buttons()
        self._set_all_groups(True)
        if self.line_layer is not None:
            self._style_vector_lines()
        self.schedule_filter()

    def _style_maps(self):
        """Colour / shape maps from the loaded book for the active group field."""
        book = getattr(self, "_style_book", None)
        if not book:
            return {}, {}
        return SF.maps_for_field(book, self.group_field)

    def _restyle_points(self, values=None):
        """Apply colours + per-value shapes to the source layer."""
        if self.source is None:
            return
        if values is None:
            values = (
                list(self._group_btns)
                if getattr(self, "_group_btns", None)
                else L.unique_groups(self.source, self.group_field)
            )
        style_cmap, style_shapes = self._style_maps()
        self._style_shapes = dict(style_shapes)
        cmap_base = dict(getattr(self, "_imported_cmap", None) or {})
        cmap_base.update(style_cmap)
        self.colors = L.style_by_group(
            self.source,
            self.group_field,
            size=self.point_size,
            values=values,
            cmap=cmap_base or None,
            shape=self._point_shape(),
            shapes=style_shapes or None,
        )
        # style_by_group writes paper mm; soften glyphs for the live canvases.
        self._apply_point_sizes(for_paper=False)
        if self._size_mode_on() and self.size_layer is not None:
            self._apply_size_style()

    def load_style_file(self):
        start = DATA_DIR if os.path.isdir(DATA_DIR) else PLUGIN_DIR
        book = getattr(self, "_style_book", None)
        if book and book.get("path"):
            start = os.path.dirname(book["path"]) or start
        path, _flt = QFileDialog.getOpenFileName(
            self,
            "Load group colours",
            start,
            "Group colours (*.colors);;Text (*.txt);;All files (*)",
        )
        if not path:
            return
        if not self._load_style_path(path, announce=True):
            return
        book = getattr(self, "_style_book", None) or {}
        if self.source is not None:
            self._set_all_groups(True)
        warns = list(book.get("warnings") or [])
        if warns:
            msg = SF.summary_message(book, self.group_field if self.source else None)
            preview = "\n".join(warns[:12])
            if len(warns) > 12:
                preview += "\n… (%d more)" % (len(warns) - 12)
            QMessageBox.information(
                self,
                "Style warnings",
                "%s\n\n%s" % (msg, preview),
            )
        self._save_plugin_state()

    def clear_style_file(self):
        self._style_book = None
        self._style_shapes = {}
        self.btn_style_clear.setEnabled(False)
        self._touch_state()
        if self.source is None:
            return
        self._rebuild_group_buttons()
        self._set_all_groups(True)
        if self.line_layer is not None:
            self._style_vector_lines()
        self.schedule_filter()
        self.iface.messageBar().pushInfo("ARSYSplotQGIS", "Style cleared.")

    def _rebuild_group_buttons(self):
        while self.group_layout.count():
            item = self.group_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        if not self.source:
            self._group_btns = {}
            self.active_groups = set()
            self._sync_zoom_controls(rebuild_chips=True)
            return
        values = L.unique_groups(self.source, self.group_field)
        self._restyle_points(values)
        self._group_btns = {}
        for val in values:
            btn = QPushButton(val)
            btn.setCheckable(True)
            btn.setChecked(True)
            tip = val
            sh = (getattr(self, "_style_shapes", None) or {}).get(val)
            if sh:
                tip = "%s · %s" % (val, sh)
            btn.setToolTip(L.html_tooltip(tip))
            # Width follows the label; FlowLayout wraps chips across rows.
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            color = self.colors.get(val, QColor("#888"))
            hexcol = css_hex(color)
            btn.setStyleSheet(
                "QPushButton { background:%s; color:#fff; text-align:center;"
                "  font-size:10px; padding:1px 6px; border-radius:3px;"
                "  min-height:16px; max-height:18px; }"
                "QPushButton:checked { background:%s; }"
                "QPushButton:!checked { background:#5a554e; color:#c8c2b8; }"
                % (hexcol, hexcol)
            )
            btn.adjustSize()
            btn.toggled.connect(lambda _on, v=val: self._toggle_group(v))
            self.group_layout.addWidget(btn)
            self._group_btns[val] = btn
        self.active_groups = set(values)
        self._group_before_none = None
        self._sync_group_none_switch()
        QTimer.singleShot(0, self._fit_group_chip_area)
        self._sync_measure_stroke()
        self._sync_zoom_controls(rebuild_chips=True)

    def _fit_group_chip_area(self):
        """Shrink/grow the Group chip scroll to the wrapped chip height (capped)."""
        scroll = getattr(self, "_group_scroll", None)
        wrap = getattr(self, "group_wrap", None)
        if scroll is None or wrap is None:
            return
        vw = scroll.viewport().width() if scroll.viewport() else 0
        w = max(int(vw), int(scroll.width()) - 8, 100)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            wrap.setFixedWidth(w)
        if wrap.hasHeightForWidth():
            need = int(wrap.heightForWidth(w))
        else:
            need = int(wrap.sizeHint().height())
        n_btns = len(getattr(self, "_group_btns", {}) or {})
        if n_btns < 1:
            need = 28
        need = max(28, need + 2)
        # Soft cap: leave room for Options; at most ~38% of the side column.
        side_h = 0
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            side = getattr(self, "_side", None)
            if side is not None:
                side_h = int(side.height())
        cap = 220
        if side_h > 0:
            cap = max(72, min(220, int(side_h * 0.38)))
        h = min(need, cap)
        scroll.setFixedHeight(h)
        scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if need > cap
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        gbox = getattr(self, "_group_box", None)
        if gbox is not None:
            gbox.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Re-wrap group chips when the side column width/height changes.
        QTimer.singleShot(0, self._fit_group_chip_area)

    def _toggle_group(self, val):
        btn = self._group_btns.get(val)
        if btn is None:
            return
        before = set(self.active_groups)
        if btn.isChecked():
            self.active_groups.add(val)
        else:
            self.active_groups.discard(val)
        # Last chip cleared by hand → stash that selection for None Off.
        if before and not self.active_groups:
            self._group_before_none = before
        elif self.active_groups:
            self._group_before_none = None
        self._sync_group_none_switch()
        self._sync_measure_stroke()
        self.schedule_filter()
        self._sync_zoom_controls(rebuild_chips=False)

    def _on_group_none_toggled(self, on):
        """None On hides every group (stashing the selection); Off restores it."""
        btns = getattr(self, "_group_btns", None) or {}
        if on:
            if self.active_groups:
                self._group_before_none = set(self.active_groups)
            self._apply_group_visibility(set())
            return
        stash = getattr(self, "_group_before_none", None)
        self._group_before_none = None
        if stash:
            want = set(stash) & set(btns)
            if not want:
                want = set(btns)
        else:
            want = set(btns)
        self._apply_group_visibility(want)

    def _sync_group_none_switch(self):
        chk = getattr(self, "chk_group_none", None)
        if chk is None:
            return
        btns = getattr(self, "_group_btns", None) or {}
        if not btns:
            none_on = False
        else:
            none_on = len(self.active_groups) == 0
        chk.blockSignals(True)
        chk.setChecked(none_on)
        chk.blockSignals(False)

    def _apply_group_visibility(self, active):
        """Set chip checked state to ``active`` and refresh filters / zooms."""
        btns = getattr(self, "_group_btns", None) or {}
        active = set(active) & set(btns)
        for val, btn in btns.items():
            want = val in active
            if btn.isChecked() == want:
                continue
            btn.blockSignals(True)
            btn.setChecked(want)
            btn.blockSignals(False)
        self.active_groups = active
        self._sync_group_none_switch()
        self._sync_measure_stroke()
        self.schedule_filter()
        self._sync_zoom_controls(rebuild_chips=False)

    def _set_all_groups(self, on):
        self._group_before_none = None
        if not getattr(self, "_group_btns", None):
            self._sync_group_none_switch()
            return
        self._apply_group_visibility(
            set(self._group_btns) if on else set()
        )

    def _reset_range_bounds(self):
        if not self.source:
            return
        ext = L.xyz_extent(self.source)
        self.rng_x.set_bounds(*ext["x"])
        self.rng_y.set_bounds(*ext["y"])
        self.rng_z.set_bounds(*ext["z"])

    def reset_ranges(self):
        self.rng_x.reset(notify=False)
        self.rng_y.reset(notify=False)
        self.rng_z.reset(notify=False)

    def reset_xyz_filter(self):
        """Filter panel Reset: full XYZ only (not Point size / Draw / groups)."""
        if not self.source:
            return
        self._filter_timer.stop()
        self.reset_ranges()
        self._apply_filters_now()

    def reset_view(self):
        if not self.source:
            return
        self._filter_timer.stop()
        self._clear_find_selection(keep_query=False)
        self.chk_adaptive.blockSignals(True)
        self.chk_adaptive.setChecked(False)
        self.chk_adaptive.blockSignals(False)
        if getattr(self, "chk_size", None) is not None:
            self.chk_size.blockSignals(True)
            self.chk_size.setChecked(False)
            self.chk_size.blockSignals(False)
        if getattr(self, "chk_size_transparent", None) is not None:
            self.chk_size_transparent.blockSignals(True)
            self.chk_size_transparent.setChecked(False)
            self.chk_size_transparent.blockSignals(False)
            self._sync_size_transparent_enabled()
        self.z_step = None
        if getattr(self, "cmb_z_step", None) is not None:
            self.cmb_z_step.blockSignals(True)
            self.cmb_z_step.setCurrentIndex(0)  # Auto
            self.cmb_z_step.blockSignals(False)
            self._apply_z_step()
        self.sld_size.blockSignals(True)
        self.sld_size.setValue(220)
        self.sld_size.blockSignals(False)
        self.point_size = 2.2
        self.lbl_size.setText("2.20 mm")
        self._point_screen_dpi = None
        if getattr(self, "cmb_point_dpi", None) is not None:
            self.cmb_point_dpi.blockSignals(True)
            self.cmb_point_dpi.setCurrentIndex(0)  # Auto
            self.cmb_point_dpi.blockSignals(False)
        self.sld_arrow.blockSignals(True)
        self.sld_arrow.setValue(L.arrow_slider_from_mm(L.ARROW_MM_DEFAULT))
        self.sld_arrow.blockSignals(False)
        self.arrow_size = L.ARROW_MM_DEFAULT
        self.lbl_arrow.setText("%.2f mm" % self.arrow_size)
        self.vector_fixed = False
        self.vector_len_cm = L.VECTOR_LEN_CM_DEFAULT
        if getattr(self, "chk_vector_fixed", None) is not None:
            self.chk_vector_fixed.blockSignals(True)
            self.chk_vector_fixed.setChecked(False)
            self.chk_vector_fixed.blockSignals(False)
        if getattr(self, "spn_vector_len", None) is not None:
            self.spn_vector_len.blockSignals(True)
            self.spn_vector_len.setValue(L.VECTOR_LEN_CM_DEFAULT)
            self.spn_vector_len.setEnabled(False)
            self.spn_vector_len.blockSignals(False)
        self._select_draw_mode("points")
        self._user_picked_draw = False
        if getattr(self, "_group_btns", None):
            for btn in self._group_btns.values():
                btn.blockSignals(True)
                btn.setChecked(True)
                btn.blockSignals(False)
            self.active_groups = set(self._group_btns)
        self._group_before_none = None
        self._sync_group_none_switch()
        self._sync_zoom_controls(rebuild_chips=False)
        self._clear_measure()
        self.reset_ranges()
        self._restyle_points()
        self._apply_filters_now()
        # Force the same enquadram as first load (adaptive fit), even though
        # the Adaptive switch stays Off. Deferred once: density/setLayers can
        # emit extent changes after the synchronous pass.
        self._fit_main_views()
        self._capture_home_extents()
        QTimer.singleShot(0, self._fit_main_views)
        QTimer.singleShot(0, self._capture_home_extents)
        for win in list(getattr(self, "_zoom_windows", {}).values()):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                if win.isVisible() and win._layer is not None:
                    win._fit()
                if hasattr(win, "_clear_measure"):
                    win._clear_measure()
        for dlg in list(getattr(self.iface, "_arsysplotqgis_3d", [])):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                if dlg.isVisible():
                    dlg.reload(
                        self.group_field,
                        keep_camera=False,
                        display_mode=self._draw_mode_for_3d(),
                        arrow_size=self.arrow_size,
                        **self._vector_draw_kwargs(),
                        **self._size_kwargs_for_3d(),
                    )

    def _fit_main_views(self):
        """Re-fit plan / XZ / YZ to the filtered point footprint (axis frame)."""
        if self.source is None:
            return
        for pane in (self.plan, self.longp, self.transp):
            layers = self._pane_layers(pane)
            fit_from = self._pane_fit_layers(pane)
            pane.show_layer(layers, adaptive=True, fit_from=fit_from)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pane.canvas._user_view = False
                pane.overlay.update()

    def _full_pane_extent(self, pane):
        """Padded full-data frame for a pane (ignores XYZ / group subset)."""
        if self.source is None:
            return None
        key, _pts = self._pane_key_and_points(pane)
        xyz = L.xyz_extent(self.source)
        if key == "plan":
            (x0, x1), (y0, y1) = xyz["x"], xyz["y"]
        elif key == "long":
            (x0, x1), (y0, y1) = xyz["x"], xyz["z"]
        elif key == "trans":
            (x0, x1), (y0, y1) = xyz["y"], xyz["z"]
        else:
            return None
        return L._pad_rect(QgsRectangle(float(x0), float(y0), float(x1), float(y1)))

    def _pane_home_key(self, pane):
        key, _pts = self._pane_key_and_points(pane)
        return key

    def _capture_home_extents(self):
        """Remember the original full-data axis frame (Adaptive Off target)."""
        if self.source is None:
            return
        home = {}
        for pane in (self.plan, self.longp, self.transp):
            key = self._pane_home_key(pane)
            if not key:
                continue
            ext = self._full_pane_extent(pane)
            if ext is None or ext.isEmpty():
                cur = getattr(pane.canvas, "_data_ext", None)
                if cur is not None and not cur.isEmpty():
                    ext = QgsRectangle(cur)
            if ext is not None and not ext.isEmpty():
                home[key] = QgsRectangle(ext)
        if home:
            self._home_extent = home

    def _force_pane_extent(self, pane, ext):
        """Set layers, then force the axis/data frame to ``ext``."""
        if pane is None or ext is None or ext.isEmpty():
            return
        layers = self._pane_layers(pane)
        pane.show_layer(layers, adaptive=False)
        canvas = pane.canvas
        canvas.fit_data_extent(QgsRectangle(ext))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            canvas._user_view = False
            canvas._data_ext = QgsRectangle(ext)
            canvas._apply_fit()
            pane.overlay.update()
        canvas.refresh()

    def _fit_filtered_views(self):
        """Adaptive On: zoom every pane to the filtered cloud."""
        if self.source is None:
            return
        for pane in (self.plan, self.longp, self.transp):
            layers = self._pane_layers(pane)
            fit_from = self._pane_fit_layers(pane)
            ext = L.padded_data_extent(fit_from)
            if ext is None or ext.isEmpty():
                ext = L.padded_data_extent(
                    [lyr for lyr in (fit_from or []) if lyr is not None] or layers
                )
            if ext is None or ext.isEmpty():
                ext = L.union_extent(layers)
            if ext is not None and not ext.isEmpty():
                self._force_pane_extent(pane, ext)
            else:
                pane.show_layer(layers, adaptive=True, fit_from=fit_from)
        self._refresh_zooms()

    def _fit_full_extent_views(self):
        """Adaptive Off: restore the original full-data axis frame."""
        if self.source is None:
            return
        if not self._home_extent:
            self._capture_home_extents()
        for pane in (self.plan, self.longp, self.transp):
            key = self._pane_home_key(pane)
            ext = None
            if key and key in self._home_extent:
                ext = QgsRectangle(self._home_extent[key])
            if ext is None or ext.isEmpty():
                ext = self._full_pane_extent(pane)
            if ext is not None and not ext.isEmpty():
                self._force_pane_extent(pane, ext)
            else:
                layers = self._pane_layers(pane)
                pane.show_layer(layers, adaptive=False)
        self._refresh_zooms()

    def _on_adaptive_toggled(self, on):
        if self.source is None:
            return
        if on:
            self._fit_filtered_views()
            # setLayers / density can emit a late extent change — re-apply once.
            QTimer.singleShot(0, self._fit_filtered_views)
            return
        self._fit_full_extent_views()
        QTimer.singleShot(0, self._fit_full_extent_views)

    def _size_mode_on(self):
        chk = getattr(self, "chk_size", None)
        return bool(chk is not None and chk.isChecked() and self._size_fields)

    def _size_transparent_on(self):
        chk = getattr(self, "chk_size_transparent", None)
        return bool(chk is not None and chk.isChecked())

    def _sync_size_transparent_enabled(self):
        chk = getattr(self, "chk_size_transparent", None)
        if chk is None:
            return
        # Transparent only applies while Size boxes are drawn.
        can = bool(self._size_fields) and self._size_mode_on()
        chk.setEnabled(can)
        if not can:
            # Off when Size is Off so the next Size On starts opaque.
            chk.blockSignals(True)
            chk.setChecked(False)
            chk.blockSignals(False)

    def _vector_size_on_top(self):
        """Opaque Size: draw shafts on the box top face (not the ground base)."""
        return bool(self._size_mode_on() and not self._size_transparent_on())

    def _on_size_toggled(self, on):
        self._touch_state()
        if self.source is None or not self._size_fields:
            return
        self._sync_size_transparent_enabled()
        if on:
            self._rebuild_size_layers(refresh=False)
        # Size On/Off moves vectors between base and top face.
        self._rebuild_vector_layers(refresh=True)
        self._refresh_open_3d()

    def _on_size_transparent_toggled(self, _on=False):
        self._touch_state()
        if self.source is None or not self._size_fields:
            return
        if self._size_mode_on() and self.size_layer is not None:
            self._apply_size_style()
        # Opaque ↔ transparent also switches vector base vs top-face placement.
        self._rebuild_vector_layers(refresh=True)
        self._refresh_open_3d()

    def _size_kwargs_for_3d(self):
        """Pass General → Point → Size state into the open 3D window."""
        on = self._size_mode_on()
        return {
            "size_fields": self._size_fields if on else None,
            "size_on": on,
            "size_transparent": bool(on and self._size_transparent_on()),
        }

    def _rebuild_size_layers(self, refresh=True):
        if not self._size_fields or self.source is None:
            return
        if self.size_layer is None:
            return
        L.rebuild_size_plan(self.source, self.size_layer, self._size_fields)
        z_s = self._z_stretch()
        prof = self._profile_spec()
        if getattr(self, "_profile_engaged", False) and prof is None:
            L.clear_section(self.long_size_layer)
            L.clear_section(self.trans_size_layer)
        else:
            L.rebuild_size_section(
                self.source,
                self.long_size_layer,
                self._size_fields,
                "long",
                z_stretch=z_s,
                profile=prof,
            )
            L.rebuild_size_section(
                self.source,
                self.trans_size_layer,
                self._size_fields,
                "trans",
                z_stretch=z_s,
                profile=prof,
            )
        self._apply_size_style()
        if refresh:
            self._refresh_canvases()

    def _apply_size_style(self):
        """Restyle Size boxes; opaque unless Transparent is On."""
        if self.size_layer is None:
            return
        values = (
            list(self._group_btns)
            if getattr(self, "_group_btns", None)
            else None
        )
        L.style_size_by_group(
            self.size_layer,
            self.group_field,
            cmap=self.colors,
            values=values,
            opaque=not self._size_transparent_on(),
        )
        L.copy_renderer(self.size_layer, self.long_size_layer)
        L.copy_renderer(self.size_layer, self.trans_size_layer)

    def _on_axis_grid_toggled(self, on):
        self.chk_axis_grid._user_set = True
        self.axis_grid = bool(on)
        self._apply_grid_options()

    def _on_z_step(self, _index=None):
        cmb = getattr(self, "cmb_z_step", None)
        if cmb is None:
            return
        self.z_step = cmb.currentData()
        self._apply_z_step()

    def _apply_z_step(self):
        step = getattr(self, "z_step", None)
        panes = []
        for name in ("plan", "longp", "transp"):
            pane = getattr(self, name, None)
            if pane is not None:
                panes.append(pane)
        for win in (getattr(self, "_zoom_windows", None) or {}).values():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                panes.append(win.pane)
        for pane in panes:
            ov = getattr(pane, "overlay", None)
            if ov is None:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                if getattr(pane, "v_axis", None) == "z":
                    ov.set_z_step(step)
                else:
                    ov.set_z_step(None)

    def _on_square_grid_toggled(self, on):
        self.chk_square_grid._user_set = True
        if on:
            # Rebuild every time — attach may have run before attrs were ready.
            self._quadre_fmt = (
                QG.formatters_from_layer(self.source) if self.source else None
            )
            if self._quadre_fmt is None:
                self.chk_square_grid.blockSignals(True)
                self.chk_square_grid.setChecked(False)
                self.chk_square_grid.blockSignals(False)
                self.square_grid = False
                self.chk_square_grid.setEnabled(False)
                self.chk_square_grid.setToolTip(
                    L.html_tooltip(
                        "**Archeo** grid unavailable: no usable **quadre** field, or the values do not match the metre coordinates.",
                        "Turn this on when the data include valid excavation squares (e.g. R16).",
                    )
                )
                self._apply_grid_options()
                return
            self.chk_square_grid.setEnabled(True)
        self.square_grid = bool(self.chk_square_grid.isChecked())
        self._apply_grid_options()

    def _refresh_quadre_formatters(self):
        """Rebuild letter/number formatters from the source ``quadre`` field."""
        has_data = self.source is not None
        self._quadre_fmt = QG.formatters_from_layer(self.source) if has_data else None
        letters = self._quadre_fmt is not None
        if getattr(self, "chk_axis_grid", None) is not None:
            self.chk_axis_grid.setEnabled(has_data)
        if getattr(self, "cmb_z_step", None) is not None:
            self.cmb_z_step.setEnabled(has_data)
            if has_data:
                if not getattr(self.chk_axis_grid, "_user_set", False):
                    self.chk_axis_grid.blockSignals(True)
                    self.chk_axis_grid.setChecked(True)
                    self.chk_axis_grid.blockSignals(False)
                self.axis_grid = bool(self.chk_axis_grid.isChecked())
            else:
                self.axis_grid = True
        if getattr(self, "chk_square_grid", None) is not None:
            want = bool(getattr(self.chk_square_grid, "_user_set", False)) and (
                self.chk_square_grid.isChecked()
            )
            self.chk_square_grid.setEnabled(has_data and letters)
            tip = L.html_tooltip(
                "**Archaeological squares** from the **quadre** field (e.g. R16): letter on Y, number on X, at cell centres.",
                "Needs a valid quadre that matches the metre coordinates. Not the metric metre grid (**Axis**).",
            )
            if not letters:
                tip = L.html_tooltip(
                    "**Archeo** grid unavailable: no usable **quadre** field, or the values do not match the metre coordinates.",
                    "Turn this on when the data include valid excavation squares (e.g. R16).",
                )
                self.chk_square_grid.blockSignals(True)
                self.chk_square_grid.setChecked(False)
                self.chk_square_grid.blockSignals(False)
                self.square_grid = False
            else:
                if want:
                    self.chk_square_grid.blockSignals(True)
                    self.chk_square_grid.setChecked(True)
                    self.chk_square_grid.blockSignals(False)
                self.square_grid = bool(self.chk_square_grid.isChecked())
            self.chk_square_grid.setToolTip(tip)
        self._apply_grid_options()

    def _apply_grid_options(self):
        use_square = bool(self.square_grid) and self._quadre_fmt is not None
        panes = []
        for name in ("plan", "longp", "transp"):
            pane = getattr(self, name, None)
            if pane is not None:
                panes.append(pane)
        for win in (getattr(self, "_zoom_windows", None) or {}).values():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                panes.append(win.pane)
        for pane in panes:
            ov = getattr(pane, "overlay", None)
            if ov is None:
                continue
            # Separate calls so one failure does not skip square-grid / formatters.
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ov.set_show_grid(bool(self.axis_grid))
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ov.set_square_grid(use_square)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ov.set_quadre_formatters(self._quadre_fmt)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ov.update()
        self._apply_z_step()

    def _apply_filters_now(self):
        if not self.source:
            return
        ranges = {
            "x": self.rng_x.values(),
            "y": self.rng_y.values(),
            "z": self.rng_z.values(),
        }
        groups = self.active_groups
        if not getattr(self, "_group_btns", None):
            groups = None
        L.apply_subset(self.source, groups, ranges, self.group_field)
        self._clear_cross_hover()
        if getattr(self, "_group_btns", None) and self.colors:
            self._restyle_points(list(self._group_btns))
        z_s = self._z_stretch()
        prof = self._profile_spec()
        if getattr(self, "_profile_engaged", False) and prof is None:
            L.clear_section(self.long_layer)
            L.clear_section(self.trans_layer)
            L.clear_section(self.long_line_layer)
            L.clear_section(self.trans_line_layer)
            L.clear_section(self.long_refit_layer)
            L.clear_section(self.trans_refit_layer)
            L.clear_section(self.long_size_layer)
            L.clear_section(self.trans_size_layer)
        else:
            L.rebuild_section(
                self.source,
                self.long_layer,
                "long",
                z_stretch=z_s,
                profile=prof,
            )
            L.rebuild_section(
                self.source,
                self.trans_layer,
                "trans",
                z_stretch=z_s,
                profile=prof,
            )
        L.copy_renderer(self.source, self.long_layer)
        L.copy_renderer(self.source, self.trans_layer)
        nvec = self._rebuild_vector_layers(refresh=False)
        self._rebuild_refit_layers(refresh=False)
        if self._size_mode_on():
            self._rebuild_size_layers(refresh=False)
        self._sync_draw_buttons()
        vis = int(self.source.featureCount())
        total = int(getattr(self, "_source_point_total", 0) or 0)
        if total < vis:
            # Safety if total was never cached (or layer grew).
            total = vis
        self.lbl_count.setText("%d / %d points · %d vectors" % (vis, total, nvec))
        if self.density_on:
            if not self._dens_params_user:
                self._auto_density_params(rebuild=False)
            self._rebuild_density(refresh=False)
        self._refresh_canvases()
        self._refresh_open_3d()
        self._sync_z_stretch_overlays()
        if prof is not None:
            self._maybe_autostretch_profile_z()

    def _profile_autostretch_token(self):
        a, b = self._profile_a, self._profile_b
        src_id = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            src_id = self.source.id() if self.source is not None else None
        return (
            a,
            b,
            round(float(self._profile_wide_cm or 0.0), 3),
            src_id,
        )

    def _maybe_autostretch_profile_z(self):
        """Balance Stretch Z for LONG readability without crushing TRANS.

        Canvas metres are isotropic. A thin level needs Stretch Z on LONG, but
        TRANS only spans ~Wide on the other plan axis — too much stretch makes
        TRANS a vertical "fly" in a huge empty grid. Cap stretch using both
        panes; re-apply when the profile / file changes (may lower a leftover
        high factor from a previous profile).
        """
        if getattr(self, "_profile_autostretch_busy", False):
            return
        if not self._profile_is_ready():
            return
        token = self._profile_autostretch_token()
        if token == getattr(self, "_profile_autostretch_key", None):
            return
        long_lyr = getattr(self, "long_layer", None)
        if long_lyr is None or not long_lyr.isValid() or long_lyr.featureCount() < 1:
            return
        long_ext = L.feature_extent(long_lyr)
        if long_ext is None or long_ext.isEmpty():
            return
        cur = float(self._z_stretch() or 1.0)
        long_h = max(float(long_ext.width()), 1e-6)
        z_disp = max(float(long_ext.height()), 1e-9)
        z_real = z_disp / max(cur, 1e-9)
        # Ideal for LONG: Z band ≈ 45% of cut length.
        needed_long = (0.45 * long_h) / max(z_real, 1e-9)
        # Cap for TRANS: other plan axis ≈ profile Wide (cm). Keep
        # z_disp / trans_w from exploding (fly column).
        trans_w = P.cm_to_m(self._profile_wide_cm) or 0.1
        trans_lyr = getattr(self, "trans_layer", None)
        if (
            trans_lyr is not None
            and trans_lyr.isValid()
            and trans_lyr.featureCount() > 0
        ):
            t_ext = L.feature_extent(trans_lyr)
            if t_ext is not None and not t_ext.isEmpty():
                trans_w = max(trans_w, float(t_ext.width()), 0.05)
        # After stretch, prefer z_disp ≲ 5 × TRANS horizontal span.
        needed_trans_cap = (5.0 * max(trans_w, 0.05)) / max(z_real, 1e-9)
        needed = min(needed_long, needed_trans_cap, 50.0)
        needed = max(1.0, float(L._clamp_z_stretch(needed)))
        needed = max(1.0, min(50.0, round(needed * 2.0) / 2.0))
        # Already fine, or user set a higher factor manually.
        if z_real / long_h >= 0.18 and cur <= needed * 1.05:
            self._profile_autostretch_key = token
            return
        if abs(needed - cur) <= 0.05 * max(cur, 1.0):
            self._profile_autostretch_key = token
            return
        # Do not lower a user-chosen stretch unless we set it ourselves.
        if needed < cur and not getattr(self, "_profile_stretch_auto", False):
            self._profile_autostretch_key = token
            return
        self._profile_autostretch_key = token
        self._profile_autostretch_busy = True
        try:
            chk = getattr(self, "chk_z_stretch", None)
            spn = getattr(self, "spn_z_stretch", None)
            if needed <= 1.05:
                if getattr(self, "_profile_stretch_auto", False):
                    if chk is not None:
                        chk.blockSignals(True)
                        chk.setChecked(False)
                        chk.blockSignals(False)
                    self.z_stretch_on = False
                    if spn is not None:
                        spn.blockSignals(True)
                        spn.setEnabled(False)
                        spn.setValue(2.0)
                        spn.blockSignals(False)
                    self.z_stretch_factor = 2.0
                    self._profile_stretch_auto = False
                    self._rebuild_sections_for_stretch()
                return
            if chk is not None:
                chk.blockSignals(True)
                chk.setChecked(True)
                chk.blockSignals(False)
            self.z_stretch_on = True
            if spn is not None:
                spn.blockSignals(True)
                spn.setEnabled(True)
                spn.setValue(needed)
                spn.blockSignals(False)
            self.z_stretch_factor = needed
            self._profile_stretch_auto = True
            self._rebuild_sections_for_stretch()
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self.iface.messageBar().pushInfo(
                    "ARSYSplotQGIS",
                    "Stretch Z ×%.1f (balanced for LONG and TRANS). "
                    "Adjust under Resources → Stretch Z if needed." % needed,
                )
        finally:
            self._profile_autostretch_busy = False

    def _z_stretch(self):
        """Effective Z exaggeration for section panes (1 = isotropic)."""
        on = bool(getattr(self, "z_stretch_on", False))
        if getattr(self, "chk_z_stretch", None) is not None:
            on = bool(self.chk_z_stretch.isChecked())
        if not on:
            return 1.0
        spn = getattr(self, "spn_z_stretch", None)
        if spn is not None:
            return L._clamp_z_stretch(spn.value())
        return L._clamp_z_stretch(getattr(self, "z_stretch_factor", 2.0))

    def _sync_z_stretch_overlays(self):
        stretch = self._z_stretch()
        for pane in (
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            if pane is None:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pane.overlay.set_z_stretch(stretch)
        # Plan stays isotropic.
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if getattr(self, "plan", None) is not None:
                self.plan.overlay.set_z_stretch(1.0)
        for win in list(getattr(self, "_zoom_windows", {}).values()):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                if getattr(win.pane, "v_axis", None) == "z":
                    win.pane.overlay.set_z_stretch(stretch)
                else:
                    win.pane.overlay.set_z_stretch(1.0)

    def _schedule_z_stretch_rebuild(self, delay_ms=180):
        """Debounce Stretch Factor; density rebuild is slow and re-entrant via processEvents."""
        timer = getattr(self, "_z_stretch_timer", None)
        if timer is None:
            self._rebuild_sections_for_stretch()
            return
        timer.start(max(0, int(delay_ms)))

    def _rebuild_sections_for_stretch(self):
        """Reproject XZ/YZ layers and re-fit section views after stretch change.

        Density is built from the stretched section layers. A nested call while
        ``_qgis_busy`` pumps events (spin Factor fast) must not rebuild points
        under an in-flight KDE — that leaves density and markers vertically
        separated. Busy+pending keeps one coherent pass, then re-runs if needed.
        """
        if getattr(self, "_z_stretch_busy", False):
            self._z_stretch_pending = True
            return
        timer = getattr(self, "_z_stretch_timer", None)
        if timer is not None:
            timer.stop()
        if self.source is None:
            self._sync_z_stretch_overlays()
            return
        self._z_stretch_busy = True
        self._z_stretch_pending = False
        try:
            # Snapshot stretch for this pass; Factor may change under processEvents.
            z_s = self._z_stretch()
            prof = self._profile_spec()
            if getattr(self, "_profile_engaged", False) and prof is None:
                L.clear_section(self.long_layer)
                L.clear_section(self.trans_layer)
                L.clear_section(self.long_line_layer)
                L.clear_section(self.trans_line_layer)
                L.clear_section(self.long_refit_layer)
                L.clear_section(self.trans_refit_layer)
                L.clear_section(self.long_size_layer)
                L.clear_section(self.trans_size_layer)
            else:
                L.rebuild_section(
                    self.source,
                    self.long_layer,
                    "long",
                    z_stretch=z_s,
                    profile=prof,
                )
                L.rebuild_section(
                    self.source,
                    self.trans_layer,
                    "trans",
                    z_stretch=z_s,
                    profile=prof,
                )
                self._rebuild_vector_layers(refresh=False)
            L.copy_renderer(self.source, self.long_layer)
            L.copy_renderer(self.source, self.trans_layer)
            self._rebuild_refit_layers(refresh=False)
            if self._size_mode_on():
                self._rebuild_size_layers(refresh=False)
            self._sync_z_stretch_overlays()
            self._clear_cross_hover()
            dens = getattr(self, "_density_timer", None)
            if dens is not None:
                dens.stop()
            if self.density_on:
                self._rebuild_density(refresh=False)
            # Re-fit section panes so exaggerated Z fills the frame.
            # Must use _pane_layers (includes density) — _pane_draw_layers alone
            # would drop the LONG/TRANS KDE after a stretch change.
            for pane in (self.longp, self.transp):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    pane.show_layer(
                        self._pane_layers(pane),
                        adaptive=True,
                        fit_from=self._pane_fit_layers(pane),
                    )
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                adaptive = bool(
                    getattr(self, "chk_adaptive", None)
                    and self.chk_adaptive.isChecked()
                )
                self.plan.show_layer(
                    self._pane_layers(self.plan),
                    adaptive=adaptive,
                    fit_from=self._pane_fit_layers(self.plan),
                )
            for win in list(getattr(self, "_zoom_windows", {}).values()):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    if getattr(win.pane, "v_axis", None) == "z":
                        win._fit()
            if abs(self._z_stretch() - z_s) > 1e-9:
                self._z_stretch_pending = True
        finally:
            self._z_stretch_busy = False
            if getattr(self, "_z_stretch_pending", False):
                self._z_stretch_pending = False
                # Coalesce rapid Factor spins into one follow-up rebuild.
                self._schedule_z_stretch_rebuild(60)

    def _on_z_stretch_toggled(self, on):
        # Manual change — stop Profile from fighting the user on the next cut.
        if not getattr(self, "_profile_autostretch_busy", False):
            self._profile_stretch_auto = False
        self.z_stretch_on = bool(on)
        spn = getattr(self, "spn_z_stretch", None)
        if spn is not None:
            spn.setEnabled(bool(on))
        btn = getattr(self, "btn_z_stretch_reset", None)
        if btn is not None:
            btn.setEnabled(bool(on))
        # Toggle applies immediately (busy guard still protects density).
        self._rebuild_sections_for_stretch()

    def _on_z_stretch_factor(self, value):
        if not getattr(self, "_profile_autostretch_busy", False):
            self._profile_stretch_auto = False
        self.z_stretch_factor = L._clamp_z_stretch(value)
        if not getattr(self, "z_stretch_on", False):
            if getattr(self, "chk_z_stretch", None) is not None:
                if not self.chk_z_stretch.isChecked():
                    return
            else:
                return
        # Debounce: spinning Factor while density is on must not nest rebuilds.
        if getattr(self, "_z_stretch_busy", False):
            self._z_stretch_pending = True
            return
        self._schedule_z_stretch_rebuild(180)

    def _on_z_stretch_reset(self):
        spn = getattr(self, "spn_z_stretch", None)
        if spn is None:
            return
        if not getattr(self, "_profile_autostretch_busy", False):
            self._profile_stretch_auto = False
        spn.setValue(1.0)

    def _wire_pane_point_click(self, pane):
        """Bind Find-on-click for one plot pane (main or Zoom)."""
        if pane is None or getattr(pane, "overlay", None) is None:
            return
        ov = pane.overlay

        def _click(px, py, p=pane):
            self._on_pane_point_click(p, px, py)

        ov._point_click = _click

    def _wire_pane_hover(self, pane):
        """Bind hover move/leave for coords + optional Point info / Cross-view."""
        if pane is None or getattr(pane, "overlay", None) is None:
            return
        ov = pane.overlay

        def _move(px, py, p=pane):
            self._queue_pane_hover(p, px, py)

        def _leave(p=pane):
            self._on_pane_hover_leave(p)

        ov._hover_move = _move
        ov._hover_leave = _leave

    def _wire_cross_hover(self):
        """Bind main-pane overlays to coords / hit-test hover + Find click."""
        for pane in (
            getattr(self, "plan", None),
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            if pane is None or getattr(pane, "overlay", None) is None:
                continue
            self._wire_pane_hover(pane)
            self._wire_pane_point_click(pane)

    def _hover_tracking_on(self):
        return bool(
            getattr(self, "point_info", False) or getattr(self, "cross_hover_on", False)
        )

    # ----- Find (Lite parity) -------------------------------------------------

    def _set_find_enabled(self, on):
        on = bool(on) and self.source is not None
        for w in (
            getattr(self, "edt_find", None),
            getattr(self, "chk_find_or", None),
            getattr(self, "tbl_find", None),
        ):
            if w is not None:
                w.setEnabled(on)

    def _style_find_table(self):
        """Theme Find hit table so QGIS does not paint white alternate rows."""
        tbl = getattr(self, "tbl_find", None)
        if tbl is None:
            return
        pal = _theme_palette()
        t = UI_THEME
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            tbl.setPalette(pal)
            tbl.setAutoFillBackground(True)
            tbl.viewport().setPalette(pal)
            tbl.viewport().setAutoFillBackground(True)
            hdr = tbl.horizontalHeader()
            if hdr is not None:
                hdr.setPalette(pal)
                hdr.setAutoFillBackground(True)
        tbl.setStyleSheet(
            "QTableWidget#arsysFindTable {"
            "  background:%(btn)s; color:%(ink)s;"
            "  alternate-background-color:%(panel)s;"
            "  border:1px solid %(btn_border)s;"
            "  selection-background-color:%(accent)s; selection-color:#fff8ee;"
            "  font-size:11px;"
            "}"
            "QTableWidget#arsysFindTable::item {"
            "  padding:2px 5px; color:%(ink)s;"
            "}"
            "QTableWidget#arsysFindTable::item:selected {"
            "  background:%(accent)s; color:#fff8ee;"
            "}"
            "QHeaderView::section {"
            "  background:%(panel)s; color:%(ink)s;"
            "  border:none; border-right:1px solid %(btn_border)s;"
            "  border-bottom:1px solid %(btn_border)s;"
            "  padding:3px 5px; font-size:10px; font-weight:600;"
            "}" % t
        )

    def _style_find_detail(self):
        """Find fiche uses the **UI theme** (not inverted tooltip colours)."""
        lab = getattr(self, "lbl_find_detail", None)
        scroll = getattr(self, "_find_detail_scroll", None)
        t = UI_THEME
        pal = _theme_palette()
        if scroll is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                scroll.setPalette(pal)
                scroll.setAutoFillBackground(True)
                vp = scroll.viewport()
                if vp is not None:
                    vp.setPalette(pal)
                    vp.setAutoFillBackground(True)
                    vp.setStyleSheet("background:%(btn)s; color:%(ink)s;" % t)
            scroll.setStyleSheet(
                "QScrollArea#arsysFindDetailScroll {"
                "  background:%(btn)s; border:none;"
                "}" % t
            )
        if lab is None:
            return
        lab.setPalette(pal)
        lab.setAutoFillBackground(True)
        lab.setStyleSheet(
            "QLabel#arsysFindDetail {"
            "  background:%(btn)s; color:%(ink)s;"
            "  border:1px solid %(btn_border)s;"
            "  border-radius:6px; padding:6px 8px; font-size:11px;"
            "}" % t
        )

    def _schedule_find(self, *_args):
        timer = getattr(self, "_find_timer", None)
        if timer is not None:
            timer.start(180)

    def _find_tokens(self, query):
        return [t for t in str(query or "").strip().lower().split() if t]

    def _find_escape_re(self, token):
        return re.escape(str(token))

    def _find_value_matches(self, value, token):
        # Exact whole-word match (Lite valueMatchesToken).
        re_pat = r"(^|[^a-z0-9])" + self._find_escape_re(token) + r"(?![a-z0-9])"
        return re.search(re_pat, value) is not None

    def _find_attr_values(self, attrs):
        values = []
        for v in (attrs or {}).values():
            if v is None:
                continue
            s = str(v).strip()
            if s:
                values.append(s.lower())
        return values

    def _find_row_matches(self, attrs, tokens, match_or):
        if not tokens:
            return False
        values = self._find_attr_values(attrs)
        if not values:
            return False

        def hit(token):
            return any(self._find_value_matches(v, token) for v in values)

        return any(hit(t) for t in tokens) if match_or else all(hit(t) for t in tokens)

    def _find_list_columns(self):
        """Column headers for the Find hit table (fields that exist in the layer)."""
        names = []
        if self.source is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                names = [f.name() for f in self.source.fields()]
        if not names:
            return list(FIND_LIST_FIELDS)
        lower = {str(n).lower(): n for n in names}
        cols = []
        for key in FIND_LIST_FIELDS:
            hit = lower.get(str(key).lower())
            if hit is not None and hit not in cols:
                cols.append(hit)
        # Fill up to 4 columns with other non-coordinate fields when preferred
        # ones are missing (e.g. sample has quadre/material but no id/numero).
        skip = {c.lower() for c in cols}
        skip.update({"p1x", "p1y", "p1z", "p2x", "p2y", "p2z", "p3x", "p3y", "p3z"})
        if len(cols) < 4:
            for name in names:
                if str(name).lower() in skip:
                    continue
                cols.append(name)
                skip.add(str(name).lower())
                if len(cols) >= 4:
                    break
        return cols or names[:4]

    def _feature_attrs(self, feat):
        attrs = {}
        if feat is None or self.source is None:
            return attrs
        for field in self.source.fields():
            name = field.name()
            with suppress(
                AttributeError, RuntimeError, TypeError, ValueError, KeyError
            ):
                attrs[name] = feat.attribute(name)
        geom = feat.geometry()
        x = y = z = None
        if geom is not None and not geom.isEmpty():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pt = geom.constGet()
                x = float(pt.x())
                y = float(pt.y())
                if hasattr(pt, "is3D") and pt.is3D() and hasattr(pt, "z"):
                    z = float(pt.z())
                elif hasattr(pt, "z"):
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        z = float(pt.z())
        if z is None:
            z = 0.0
            with suppress(
                AttributeError, RuntimeError, TypeError, ValueError, KeyError
            ):
                raw = attrs.get("p1z")
                if raw is not None and str(raw).strip() != "":
                    z = float(raw)
        if x is not None and y is not None:
            attrs["p1x"] = x
            attrs["p1y"] = y
            attrs["p1z"] = z
            return attrs, (x, y, z)
        return attrs, None

    def _run_find(self):
        edt = getattr(self, "edt_find", None)
        tbl = getattr(self, "tbl_find", None)
        if edt is None or tbl is None or self.source is None:
            return
        tokens = self._find_tokens(edt.text())
        match_or = bool(
            getattr(self, "chk_find_or", None) is not None
            and self.chk_find_or.isChecked()
        )
        cols = self._find_list_columns()
        tbl.blockSignals(True)
        tbl.setRowCount(0)
        tbl.setColumnCount(len(cols))
        tbl.setHorizontalHeaderLabels(cols)
        if not tokens:
            tbl.blockSignals(False)
            self._set_find_status("")
            # Empty query: drop selection (Lite).
            self._clear_find_selection(keep_query=True)
            return
        hits = []
        for feat in self.source.getFeatures():
            attrs, xyz = self._feature_attrs(feat)
            if xyz is None:
                continue
            if not self._find_row_matches(attrs, tokens, match_or):
                continue
            hits.append((feat.id(), attrs, xyz))
            if len(hits) >= 500:
                break
        select_row = -1
        for row, (fid, attrs, xyz) in enumerate(hits):
            tbl.insertRow(row)
            payload = (fid, xyz, attrs)
            for col, key in enumerate(cols):
                cell = QTableWidgetItem(_point_info_cell_text((attrs or {}).get(key)))
                if col == 0:
                    cell.setData(Qt.ItemDataRole.UserRole, payload)
                tbl.setItem(row, col, cell)
            if self._selected_fid == fid:
                select_row = row
        tbl.blockSignals(False)
        if select_row >= 0:
            tbl.selectRow(select_row)
        if not hits:
            self._clear_find_selection(keep_query=True)
            self._set_find_status("No matches.")
            return
        if self._selected_fid is not None and not any(
            fid == self._selected_fid for fid, _a, _x in hits
        ):
            self._clear_find_selection(keep_query=True)
        mode = "OR" if match_or else "AND"
        n = len(hits)
        more = "+" if n >= 500 else ""
        self._set_find_status(
            "%d%s match%s (%s). Columns = field names."
            % (n, more, "" if n == 1 else "es", mode)
        )

    def _set_find_status(self, text):
        lab = getattr(self, "lbl_find_status", None)
        if lab is None:
            return
        if not text:
            lab.hide()
            lab.setText("")
            return
        lab.setText(text)
        lab.show()

    def _find_row_payload(self, row):
        tbl = getattr(self, "tbl_find", None)
        if tbl is None or row is None or row < 0:
            return None
        item = tbl.item(row, 0)
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _on_find_selection(self):
        tbl = getattr(self, "tbl_find", None)
        if tbl is None:
            return
        rows = tbl.selectionModel().selectedRows() if tbl.selectionModel() else []
        if not rows:
            return
        data = self._find_row_payload(rows[0].row())
        if not data:
            return
        fid, xyz, attrs = data
        if fid == self._selected_fid:
            return
        self._select_find_hit(fid, xyz, attrs)

    def _on_find_cell(self, row, _col):
        data = self._find_row_payload(row)
        if not data:
            return
        fid, xyz, attrs = data
        self._select_find_hit(fid, xyz, attrs)

    def _find_select_first(self):
        tbl = getattr(self, "tbl_find", None)
        if tbl is None or tbl.rowCount() < 1:
            self._run_find()
            if tbl is None or tbl.rowCount() < 1:
                return
        tbl.selectRow(0)
        data = self._find_row_payload(0)
        if data:
            fid, xyz, attrs = data
            self._select_find_hit(fid, xyz, attrs)

    def _show_find_tab(self):
        tabs = getattr(self, "opt_tabs", None)
        if tabs is None:
            return
        for i in range(tabs.count()):
            if str(tabs.tabText(i) or "") == "Find":
                tabs.setCurrentIndex(i)
                return

    def _arm_find_selection_timeout(self):
        """Restart the 15 s idle timer that clears the green ring."""
        t = getattr(self, "_find_sel_timer", None)
        if t is None:
            return
        t.stop()
        t.start(15000)

    def _on_find_selection_timeout(self):
        if self._selected_fid is None:
            return
        self._clear_find_selection(keep_query=True)

    def _select_find_hit(self, fid, xyz, attrs, show_tab=False):
        self._selected_fid = fid
        self._selected_xyz = xyz
        self._selected_attrs = attrs
        self._reveal_find_hit(attrs, xyz)
        self._fill_find_detail(attrs)
        self._apply_selection_marks(xyz)
        btn = getattr(self, "btn_find_clear", None)
        if btn is not None:
            btn.setEnabled(True)
            btn.show()
        self._arm_find_selection_timeout()
        self._ensure_point_in_view(xyz)
        if show_tab:
            self._show_find_tab()

    def _on_pane_point_click(self, pane, px, py):
        """Lite parity: click a plotted point → Find fiche (+ green ring)."""
        if self.source is None:
            return
        if getattr(self, "_measure_on", False):
            return
        # Profile pick (A/B) owns the click — never open Find alongside it.
        if getattr(self, "_profile_picking", None) in ("A", "B"):
            return
        ov = getattr(pane, "overlay", None)
        if ov is not None and getattr(ov, "_suppress_point_click", False):
            return
        # Draw → None: points are hidden — do not select “ghost” features.
        if getattr(self, "display_mode", "points") == "none":
            return
        map_xy = self._pane_map_xy(pane, px, py)
        if map_xy is None:
            return
        hit = self._hit_source_feature(pane, map_xy[0], map_xy[1])
        if hit is None:
            return
        x, y, z, fid, attrs = hit[0], hit[1], hit[2], hit[3], hit[4]
        self._select_find_hit(fid, (x, y, z), attrs, show_tab=True)

    def _fill_find_detail(self, attrs):
        lab = getattr(self, "lbl_find_detail", None)
        scroll = getattr(self, "_find_detail_scroll", None)
        if lab is None:
            return
        self._style_find_detail()
        # Match Options chrome (UI_THEME) — never inverted tooltip colours.
        t = UI_THEME
        ink = t["ink"]
        muted = t.get("disabled") or (
            "#8a8178" if str(ink).lower().startswith("#fff") else "#6b645c"
        )
        # Full loaded schema (same rule as Large Point info).
        names = self._loaded_field_names(attrs)
        xyz = [h for h in ("p1x", "p1y", "p1z") if h in names]
        headers = xyz + [h for h in names if h not in xyz]

        def kv_cell(key):
            return (
                '<td style="color:%(muted)s;padding:1px 4px 1px 0;text-align:left;'
                'vertical-align:top;white-space:nowrap;">%(key)s</td>'
                '<td style="color:%(ink)s;padding:1px 8px 1px 0;'
                "vertical-align:top;font-family:monospace;"
                'word-wrap:break-word;overflow-wrap:anywhere;">%(val)s</td>'
                % {
                    "muted": muted,
                    "ink": ink,
                    "key": _point_info_escape(key),
                    "val": _point_info_escape(
                        _point_info_cell_text((attrs or {}).get(key))
                    ),
                }
            )

        # Two field-pairs per row, left-aligned, fixed table width (no h-scroll).
        items = list(headers)
        if len(items) % 2:
            items.append("")
        rows = []
        for i in range(0, len(items), 2):
            k1, k2 = items[i], items[i + 1]
            left = kv_cell(k1)
            if not k2:
                right = "<td></td><td></td>"
            else:
                right = kv_cell(k2)
            rows.append("<tr>%s%s</tr>" % (left, right))
        lab.setText(
            '<table width="100%%" cellspacing="0" cellpadding="0" '
            'style="table-layout:fixed;width:100%%;border-collapse:collapse;'
            'background:transparent;color:%s;font-size:11px;line-height:1.25;">'
            "<colgroup>"
            '<col style="width:22%%"><col style="width:28%%">'
            '<col style="width:22%%"><col style="width:28%%">'
            "</colgroup>"
            "%s</table>" % (ink, "".join(rows))
        )
        lab.show()
        if scroll is not None:
            scroll.show()

    def _clear_find_selection(self, keep_query=True):
        t = getattr(self, "_find_sel_timer", None)
        if t is not None:
            t.stop()
        self._selected_fid = None
        self._selected_xyz = None
        self._selected_attrs = None
        self._apply_selection_marks(None)
        lab = getattr(self, "lbl_find_detail", None)
        scroll = getattr(self, "_find_detail_scroll", None)
        if lab is not None:
            lab.clear()
            lab.hide()
        if scroll is not None:
            scroll.hide()
        btn = getattr(self, "btn_find_clear", None)
        if btn is not None:
            btn.setEnabled(False)
            btn.hide()
        if not keep_query:
            edt = getattr(self, "edt_find", None)
            tbl = getattr(self, "tbl_find", None)
            if edt is not None:
                edt.blockSignals(True)
                edt.clear()
                edt.blockSignals(False)
            if tbl is not None:
                tbl.blockSignals(True)
                tbl.setRowCount(0)
                tbl.blockSignals(False)
            self._set_find_status("")

    def _iter_plot_panes(self):
        """Main panes + open zoom panes (for selection marks / clicks)."""
        for pane in (
            getattr(self, "plan", None),
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            if pane is not None:
                yield pane
        for win in list(getattr(self, "_zoom_windows", {}).values()):
            pane = getattr(win, "pane", None)
            if pane is not None:
                yield pane

    def _apply_selection_marks(self, xyz):
        for pane in self._iter_plot_panes():
            if getattr(pane, "overlay", None) is None:
                continue
            if xyz is None:
                pane.overlay.set_selection_mark(None, None)
                continue
            mxy = self._hover_map_for_pane(pane, xyz)
            if mxy is None:
                pane.overlay.set_selection_mark(None, None)
            else:
                pane.overlay.set_selection_mark(mxy[0], mxy[1])

    def _reveal_find_hit(self, attrs, xyz):
        """Unhide group / expand XYZ filters so the hit is drawable (Lite)."""
        changed = False
        gfield = getattr(self, "group_field", None)
        if gfield and attrs and gfield in attrs:
            gval = L.group_label(attrs.get(gfield))
            btns = getattr(self, "_group_btns", None) or {}
            if gval in btns and gval not in self.active_groups:
                btn = btns[gval]
                btn.blockSignals(True)
                btn.setChecked(True)
                btn.blockSignals(False)
                self.active_groups.add(gval)
                changed = True
        if xyz is not None:
            x, y, z = xyz
            for axis, val, rng in (
                ("x", x, getattr(self, "rng_x", None)),
                ("y", y, getattr(self, "rng_y", None)),
                ("z", z, getattr(self, "rng_z", None)),
            ):
                if rng is None or not math.isfinite(float(val)):
                    continue
                lo, hi = rng.values()
                if val < lo or val > hi:
                    nlo = min(lo, val)
                    nhi = max(hi, val)
                    rng.set_values(nlo, nhi)
                    changed = True
        if changed:
            self._sync_measure_stroke()
            self._apply_filters_now()

    def _ensure_point_in_view(self, xyz):
        """Pan each main pane if the hit lies outside the current frame."""
        if xyz is None:
            return
        for pane in (
            getattr(self, "plan", None),
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            if pane is None or getattr(pane, "canvas", None) is None:
                continue
            mxy = self._hover_map_for_pane(pane, xyz)
            if mxy is None:
                continue
            canvas = pane.canvas
            ext = canvas.extent()
            if ext is None or ext.isEmpty():
                continue
            mx, my = mxy
            # Margin ~8% of the current view.
            pad_x = max(ext.width() * 0.08, 0.05)
            pad_y = max(ext.height() * 0.08, 0.05)
            if (
                ext.xMinimum() + pad_x <= mx <= ext.xMaximum() - pad_x
                and ext.yMinimum() + pad_y <= my <= ext.yMaximum() - pad_y
            ):
                continue
            w = ext.width()
            h = ext.height()
            canvas._user_view = True
            canvas._fitting = True
            try:
                canvas.setExtent(
                    QgsRectangle(
                        mx - w / 2.0,
                        my - h / 2.0,
                        mx + w / 2.0,
                        my + h / 2.0,
                    )
                )
                canvas.refresh()
            finally:
                canvas._fitting = False
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pane.overlay.update()

    def _sync_point_info_flags(self):
        self.point_info = bool(
            getattr(self, "chk_point_info", None) is not None
            and self.chk_point_info.isChecked()
        )
        self.point_info_large = bool(
            self.point_info
            and getattr(self, "chk_point_info_large", None) is not None
            and self.chk_point_info_large.isChecked()
        )

    def _on_point_info_toggled(self, on):
        self._sync_point_info_flags()
        if getattr(self, "chk_point_info_large", None) is not None:
            self.chk_point_info_large.setEnabled(
                self.point_info and self.source is not None
            )
            if not self.point_info:
                self.chk_point_info_large.blockSignals(True)
                self.chk_point_info_large.setChecked(False)
                self.chk_point_info_large.blockSignals(False)
                self.point_info_large = False
        self._point_info_dirty = True
        if not self.point_info:
            self._hide_point_info_card()
            if not self.cross_hover_on:
                self._clear_cross_hover()
        else:
            self._refresh_point_info_card()

    def _on_point_info_large_toggled(self, _on):
        self._sync_point_info_flags()
        self._point_info_dirty = True
        # Force a visible rebuild even if the mouse left the canvas to click.
        self._refresh_point_info_card(force_show=True)

    def _refresh_point_info_card(self, force_show=False):
        """Rebuild / re-place the card from the last hit (Large info toggle)."""
        self._sync_point_info_flags()
        if not self.point_info:
            self._hide_point_info_card()
            return
        attrs = getattr(self, "_hover_attrs", None)
        if not attrs:
            return
        self._fill_point_info_card(attrs)
        self._point_info_dirty = False
        pane = self._hover_source_pane or getattr(self, "_hover_last_pane", None)
        pos = getattr(self, "_hover_px_py", None)
        pending = getattr(self, "_hover_pending", None)
        if pending is not None:
            pane = pending[0]
            pos = (pending[1], pending[2])
        if pane is not None and pos is not None:
            self._place_point_info_card(pane, pos[0], pos[1])
            if self._hover_xyz is not None and self._hover_source_pane is not None:
                self._apply_hover_marks(self._hover_xyz, pane)
        elif force_show:
            card = getattr(self, "_point_info_card", None)
            stage = getattr(self, "_stage", None)
            if card is not None and stage is not None:
                # Park the rebuilt card near the top-left of the stage.
                card.place_on(stage, 24, 24)

    def _on_cross_hover_toggled(self, on):
        self.cross_hover_on = bool(on)
        if not self._hover_tracking_on():
            self._clear_cross_hover()
            return
        if self._hover_xyz is not None and self._hover_source_pane is not None:
            self._apply_hover_marks(self._hover_xyz, self._hover_source_pane)
        elif not self.cross_hover_on and not self.point_info:
            self._clear_cross_hover()

    def _main_plot_panes(self):
        return [
            p
            for p in (
                getattr(self, "plan", None),
                getattr(self, "longp", None),
                getattr(self, "transp", None),
            )
            if p is not None
        ]

    def _sync_measure_stroke(self):
        """Pick a measure-line colour that does not clash with active Group chips."""
        colors = getattr(self, "colors", None) or {}
        active = getattr(self, "active_groups", None) or set()
        # Only visible chips — hidden groups must not block signal colours.
        if active:
            used = [colors[g] for g in active if g in colors]
        else:
            used = list(colors.values())
        stroke = pick_measure_stroke(used)
        for pane in self._main_plot_panes():
            ov = getattr(pane, "overlay", None)
            if ov is not None:
                ov._measure_stroke = QColor(stroke)
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    ov.update()
        for win in list(getattr(self, "_zoom_windows", {}).values()):
            ov = getattr(getattr(win, "pane", None), "overlay", None)
            if ov is not None:
                ov._measure_stroke = QColor(stroke)
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    ov.update()

    def _on_measure_toggled(self, on):
        self._measure_on = bool(on)
        self._measure_pane = None
        esc = getattr(self, "_measure_esc", None)
        if esc is not None:
            esc.setEnabled(bool(on))
        for pane in self._main_plot_panes():
            ov = getattr(pane, "overlay", None)
            if ov is None:
                continue
            ov.clear_measure()
            ov._measure_click = None
            ov._escape_cb = None
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ov._restore_idle_cursor()
        if not self._measure_on:
            self._set_measure_blink(False)
            return
        self._sync_measure_stroke()
        for pane in self._main_plot_panes():
            ov = getattr(pane, "overlay", None)
            if ov is None:
                continue
            ov._measure_click = lambda px, py, p=pane: self._on_measure_click(p, px, py)
            ov._escape_cb = self._on_measure_escape
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ov._restore_idle_cursor()
        self._set_measure_blink(True)

    def _on_measure_click(self, pane, px, py):
        if not self._measure_on or pane is None:
            return
        ov = getattr(pane, "overlay", None)
        if ov is None:
            return
        xy = ov._profile_screen_to_map(px, py)
        if xy is None:
            return
        # Switching view while Measure is on: clear others and start A here.
        if self._measure_pane is not pane:
            self._measure_pane = pane
            for other in self._main_plot_panes():
                if other is pane:
                    continue
                oov = getattr(other, "overlay", None)
                if oov is None:
                    continue
                oov.clear_measure()
            ov.set_measure(a=xy, b=None, live=None)
            return
        if ov._measure_a is None or ov._measure_b is not None:
            # Start a new pair on the same view.
            ov.set_measure(a=xy, b=None, live=None)
            return
        ov.set_measure(a=ov._measure_a, b=xy, live=None)
        # Keep mode on so a further click starts a new pair.

    def _on_measure_escape(self):
        if self._measure_on:
            self._clear_measure()

    def _set_measure_blink(self, on):
        timer = getattr(self, "_measure_blink_timer", None)
        if timer is None:
            return
        if on:
            self._measure_blink_bright = True
            self._apply_measure_btn_blink(True)
            timer.start()
        else:
            timer.stop()
            self._restore_measure_btn_style()

    def _blink_measure_btn(self):
        if not self._measure_on:
            self._set_measure_blink(False)
            return
        self._measure_blink_bright = not bool(
            getattr(self, "_measure_blink_bright", True)
        )
        self._apply_measure_btn_blink(self._measure_blink_bright)

    def _on_recalc_vector_angles(self):
        layer = self.source
        if layer is None or not layer.isValid():
            QMessageBox.warning(
                self,
                "Recalculate",
                "Load data first (Import, Sample or Use selected layer).",
            )
            return
        try:
            updated, skipped = L.fill_vector_angles(layer, force=True)
        except Exception as exc:
            QMessageBox.warning(self, "Recalculate", str(exc))
            return
        # Drop cached hover/selection attrs so Point info shows new G_* values.
        self._hover_attrs = None
        self._selected_attrs = None
        msg = "Recalculated orientation/inclination on %d row(s)." % updated
        if skipped:
            msg += " Skipped %d without a vector axis." % skipped
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.iface.messageBar().pushInfo("ARSYSplotQGIS", msg)
        QMessageBox.information(self, "Recalculate", msg)

    def _sync_resources_tool_row(self):
        """Keep Stretch Z / Measure / Cross-view / Orientation / Coordinates same outer height."""
        boxes = [
            getattr(self, "_res_stretch_box", None),
            getattr(self, "_res_measure_box", None),
            getattr(self, "_res_cross_box", None),
            getattr(self, "_res_angles_box", None),
            getattr(self, "_res_coords_box", None),
        ]
        boxes = [b for b in boxes if b is not None]
        if len(boxes) < 2:
            return
        for box in boxes:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                box.setMinimumHeight(0)
        h = 0
        for box in boxes:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                h = max(
                    h, int(box.sizeHint().height()), int(box.minimumSizeHint().height())
                )
        if h <= 0:
            return
        for box in boxes:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                box.setMinimumHeight(h)

    @staticmethod
    def _fmt_coord_value(value):
        if value is None:
            return "--"
        try:
            v = float(value)
            if not math.isfinite(v):
                return "--"
            return "%.2f" % v
        except (TypeError, ValueError):
            return "--"

    @classmethod
    def _fmt_qgis_xyz(cls, x, y, z):
        """Resources readout: values only, always X Y Z order (``23.67  --  -378.47``)."""
        return "%s  %s  %s" % (
            cls._fmt_coord_value(x),
            cls._fmt_coord_value(y),
            cls._fmt_coord_value(z),
        )

    def _fmt_zoom_coords(self, pane, x, y, z):
        """Zoom bar: same as Resources — ``Coordinates:`` + X Y Z values, no letters."""
        if x is None and y is None and z is None:
            return "Coordinates: --"
        return "Coordinates: %s" % self._fmt_qgis_xyz(x, y, z)

    def _style_coord_labels(self):
        t = UI_THEME
        muted = t.get("muted") or t.get("ink", "#8a8178")
        css = (
            "color:%s; font-family:monospace; font-size:11px;"
            " background:transparent; border:none;" % muted
        )
        lab = getattr(self, "lbl_coords_res", None)
        if lab is not None:
            lab.setStyleSheet(css)

    def _set_resources_coords(self, x, y, z):
        lab = getattr(self, "lbl_coords_res", None)
        if lab is not None:
            lab.setText(self._fmt_qgis_xyz(x, y, z))

    def _clear_resources_coords(self):
        self._set_resources_coords(None, None, None)

    def _zoom_window_for_pane(self, pane):
        if pane is None:
            return None
        for win in list(getattr(self, "_zoom_windows", {}).values()):
            if getattr(win, "pane", None) is pane:
                return win
        return None

    def _set_zoom_coords(self, win, pane, x, y, z):
        if win is None:
            return
        lab = getattr(win, "lbl_coords", None)
        if lab is None:
            return
        lab.setText(self._fmt_zoom_coords(pane, x, y, z))

    def _cursor_xyz_from_map(self, pane, map_x, map_y):
        """Map coords under cursor → partial real XYZ ``(x, y, z)`` (None = unknown)."""
        key = self._pane_view_key(pane)
        if key is None:
            return None, None, None
        try:
            mx, my = float(map_x), float(map_y)
        except (TypeError, ValueError):
            return None, None, None
        if key == "plan":
            return mx, my, None
        stretch = self._z_stretch()
        if stretch <= 0:
            stretch = 1.0
        z = my / stretch
        prof = self._profile_spec()
        if prof is not None and prof.get("frame") is not None:
            frame = prof["frame"]
            if key == "long":
                # LONG H = plan axis of axial foot → reconstruct XY on A→B (v=0).
                ax, ay, c, s, _length = frame
                u = None
                with suppress(ZeroDivisionError, TypeError, ValueError):
                    if abs(c) >= abs(s):
                        if abs(c) > 1e-12:
                            u = (mx - ax) / c
                    else:
                        if abs(s) > 1e-12:
                            u = (mx - ay) / s
                if u is not None:
                    xy = P.xy_from_uv(u, 0.0, frame)
                    if xy is not None:
                        return float(xy[0]), float(xy[1]), z
                if P.long_plan_axis(frame) == "x":
                    return mx, None, z
                return None, mx, z
            if key == "trans":
                # Only the non-dominant plan axis is known.
                if P.trans_plan_axis(frame) == "y":
                    return None, mx, z
                return mx, None, z
        if key == "long":
            return mx, None, z
        if key == "trans":
            return None, mx, z
        return None, None, None

    def _pixel_in_plot(self, pane, px, py):
        ov = getattr(pane, "overlay", None) if pane is not None else None
        if ov is None or not hasattr(ov, "pixel_in_plot"):
            return False
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            return bool(ov.pixel_in_plot(px, py))
        return False

    def _update_cursor_coords(self, pane, px, py):
        """Refresh Resources (+ Zoom label) from cursor position on a plot canvas."""
        win = self._zoom_window_for_pane(pane)
        # Only inside the data plot frame (letterbox / axis chrome → --).
        if not self._pixel_in_plot(pane, px, py):
            self._clear_cursor_coords(pane)
            return
        map_xy = self._pane_map_xy(pane, px, py)
        if map_xy is None:
            self._clear_cursor_coords(pane)
            return
        x, y, z = self._cursor_xyz_from_map(pane, map_xy[0], map_xy[1])
        self._coord_source_pane = pane
        self._set_resources_coords(x, y, z)
        self._set_zoom_coords(win, pane, x, y, z)

    def _clear_cursor_coords(self, pane=None):
        """Clear readout when leaving the plot frame (keep other Zoom labels)."""
        win = self._zoom_window_for_pane(pane) if pane is not None else None
        if win is not None:
            self._set_zoom_coords(win, pane, None, None, None)
        if pane is None or getattr(self, "_coord_source_pane", None) is pane:
            self._coord_source_pane = None
            self._clear_resources_coords()

    def _apply_measure_btn_blink(self, bright):
        btn = getattr(self, "btn_measure", None)
        if btn is None:
            return
        # Colours only — same font/padding as compact_btn_css (no geometry jump).
        if bright:
            btn.setStyleSheet(
                "QPushButton { background:#d97726; color:#1c1916;"
                "  border:1px solid #f0a050; border-radius:6px;"
                "  font-size:10px; padding:2px 4px; }" + TOOLTIP_CSS
            )
        else:
            btn.setStyleSheet(
                "QPushButton { background:#5a3a18; color:#fff5e6;"
                "  border:1px solid #d97726; border-radius:6px;"
                "  font-size:10px; padding:2px 4px; }" + TOOLTIP_CSS
            )

    def _restore_measure_btn_style(self):
        btn = getattr(self, "btn_measure", None)
        if btn is None:
            return
        btn.setStyleSheet(compact_btn_css())

    def _clear_measure(self):
        btn = getattr(self, "btn_measure", None)
        if btn is not None and btn.isChecked():
            btn.setChecked(False)
            return
        self._measure_on = False
        self._measure_pane = None
        esc = getattr(self, "_measure_esc", None)
        if esc is not None:
            esc.setEnabled(False)
        self._set_measure_blink(False)
        for pane in self._main_plot_panes():
            ov = getattr(pane, "overlay", None)
            if ov is None:
                continue
            ov._measure_click = None
            ov._escape_cb = None
            ov.clear_measure()
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ov._restore_idle_cursor()

    def _queue_pane_hover(self, pane, px, py):
        # Always track cursor for Resources/Zoom Coordinates; Point info / Cross-view
        # hit-testing runs in the same throttled tick when enabled.
        self._hover_pending = (pane, float(px), float(py))
        timer = getattr(self, "_hover_timer", None)
        if timer is not None and not timer.isActive():
            timer.start(40)

    def _run_hover_pending(self):
        pending = getattr(self, "_hover_pending", None)
        self._hover_pending = None
        if not pending:
            return
        pane, px, py = pending
        canvas = getattr(pane, "canvas", None)
        if canvas is not None and getattr(canvas, "_pan_last", None) is not None:
            return
        self._update_cursor_coords(pane, px, py)
        if self._hover_tracking_on():
            self._apply_pane_hover_at(pane, px, py)

    def _on_pane_hover_leave(self, pane):
        self._clear_cursor_coords(pane)
        if self._hover_source_pane is pane or self._hover_xyz is not None:
            self._clear_cross_hover()

    def _hide_point_info_card(self):
        card = getattr(self, "_point_info_card", None)
        if card is not None:
            card.clear()

    def _loaded_field_names(self, attrs=None):
        """Every field from the loaded dataset, in schema order (+ geometry P1)."""
        names = []
        src = getattr(self, "source", None)
        if src is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                names = [f.name() for f in src.fields()]
        if not names and attrs:
            names = [k for k in attrs.keys() if k not in ("p1x", "p1y", "p1z")]
        # Geometry P1 always available for display even if absent as attributes.
        for extra in ("p1x", "p1y", "p1z"):
            if attrs is not None and extra in attrs and extra not in names:
                names.append(extra)
            elif attrs is None and extra not in names:
                # Keep schema-only list untouched when no attrs yet.
                pass
        return names

    def _point_info_headers(self, field_names):
        names = list(field_names or [])
        self._sync_point_info_flags()
        # Large = full schema. Never a preferred/short subset.
        if self.point_info_large:
            return names
        lower = {str(n).lower(): n for n in names}
        preferred = []
        for key in POINT_INFO_SMALL_FIELDS:
            hit = lower.get(str(key).lower())
            if hit is not None and hit not in preferred:
                preferred.append(hit)
        if preferred:
            return preferred
        return names[:8]

    def _fill_point_info_card(self, attrs, kind=None):
        card = getattr(self, "_point_info_card", None)
        if card is None or not attrs:
            return
        kind = kind or getattr(self, "_hover_kind", None) or "point"
        card.apply_theme("refit" if kind == "refit" else "point")
        self._sync_point_info_flags()
        if kind == "refit":
            if self.point_info_large:
                # Whole remounting: name, n, file points cell — not the hovered node.
                card.set_refit_summary(
                    attrs.get("name"),
                    attrs.get("n"),
                    attrs.get("points_text") or "",
                )
            else:
                # Compact: hovered vertex only (id / name / n / x y z).
                order = ("id", "name", "n", "x", "y", "z")
                pairs = [(k, attrs.get(k)) for k in order if k in attrs]
                card.set_rows(pairs, two_columns=False)
            return
        names = self._loaded_field_names(attrs)
        headers = self._point_info_headers(names)
        # Keep X/Y/Z together at the top so Large does not bury them.
        xyz = [h for h in ("p1x", "p1y", "p1z") if h in headers]
        headers = xyz + [h for h in headers if h not in xyz]
        # Large: every loaded field in a two-column tip (no scrollbar).
        if self.point_info_large:
            pairs = [(h, attrs.get(h)) for h in headers]
            card.set_rows(pairs, two_columns=True)
        else:
            pairs = [(h, attrs.get(h)) for h in headers if h in attrs]
            card.set_rows(pairs, two_columns=False)

    def _place_point_info_card(self, pane, px, py):
        card = getattr(self, "_point_info_card", None)
        stage = getattr(self, "_stage", None)
        if card is None or stage is None or pane is None:
            return
        ov = getattr(pane, "overlay", None)
        if ov is None:
            return
        global_pt = ov.mapToGlobal(QPoint(int(round(px)), int(round(py))))
        local = stage.mapFromGlobal(global_pt)
        card.place_on(stage, local.x(), local.y())

    def _clear_cross_hover(self):
        self._hover_xyz = None
        self._hover_fid = None
        self._hover_kind = None
        # Keep _hover_attrs / _hover_px_py so Large info can rebuild after a click
        # in the Options panel (mouse leave clears the mark but not the last hit).
        self._hover_source_pane = None
        self._hover_pending = None
        timer = getattr(self, "_hover_timer", None)
        if timer is not None:
            timer.stop()
        self._hide_point_info_card()
        for pane in (
            getattr(self, "plan", None),
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            if pane is None or getattr(pane, "overlay", None) is None:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pane.overlay.set_cross_hover(None, None, None)

    def _pane_map_xy(self, pane, px, py):
        """Pixel → map coordinates on the pane canvas."""
        canvas = getattr(pane, "canvas", None)
        if canvas is None:
            return None
        xform = canvas.getCoordinateTransform()
        if xform is None:
            return None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            pt = xform.toMapCoordinates(int(round(px)), int(round(py)))
            return float(pt.x()), float(pt.y())
        return None

    def _hover_tol_map(self, pane, px_tol=10.0):
        canvas = getattr(pane, "canvas", None)
        if canvas is None:
            return 0.25
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            mupp = float(canvas.mapUnitsPerPixel())
            if mupp > 0:
                return mupp * float(px_tol)
        return 0.25

    def _pane_view_key(self, pane):
        """``'plan' | 'long' | 'trans'`` for main panes and Zoom clones."""
        if pane is None:
            return None
        if pane is getattr(self, "plan", None):
            return "plan"
        if pane is getattr(self, "longp", None):
            return "long"
        if pane is getattr(self, "transp", None):
            return "trans"
        role = getattr(pane, "pane_role", None)
        if role in ("plan", "long", "trans"):
            return role
        h = getattr(pane, "h_axis", None)
        v = getattr(pane, "v_axis", None)
        if h == "x" and v == "y":
            return "plan"
        if v == "z" and h == "y":
            return "trans"
        if v == "z":
            return "long"
        return None

    def _points_drawn(self):
        """True when excavation point symbols are visible (not Draw → None/Vectors)."""
        return getattr(self, "display_mode", "points") in ("points", "both")

    def _hit_source_feature(self, pane, map_x, map_y):
        """Nearest filtered source point: ``(x, y, z, fid, attrs, d2)`` or None."""
        # Hidden points must not produce ghost hits (Draw → None / Vectors-only).
        if not self._points_drawn():
            return None
        src = self.source
        if src is None or src.featureCount() < 1:
            return None
        key = self._pane_view_key(pane)
        if key is None:
            return None
        stretch = self._z_stretch() if key in ("long", "trans") else 1.0
        tol = self._hover_tol_map(pane)
        tol2 = tol * tol
        best = None
        best_d2 = tol2
        fields = src.fields()
        field_names = [f.name() for f in fields]
        for feat in src.getFeatures():
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue
            pt = geom.constGet()
            _ok = False
            x = y = z = None
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                x = float(pt.x())
                y = float(pt.y())
                z = None
                if hasattr(pt, "is3D") and pt.is3D() and hasattr(pt, "z"):
                    z = float(pt.z())
                elif hasattr(pt, "z"):
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        z = float(pt.z())
                _ok = True
            if not _ok or x is None or y is None:
                continue
            # Fall back to attribute P1 Z when geometry is 2D / z missing.
            if z is None:
                z = 0.0
                with suppress(
                    AttributeError, RuntimeError, TypeError, ValueError, KeyError
                ):
                    iz = fields.lookupField("p1z")
                    if iz >= 0:
                        raw_z = feat.attribute(iz)
                        if raw_z is not None and str(raw_z).strip() != "":
                            z = float(raw_z)
            prof = self._profile_spec()
            if prof is not None and key in ("long", "trans"):
                # Same projection as rebuild_section: plan axis × Z (not raw U/V).
                if not P.in_corridor(x, y, prof["frame"], prof["wide_m"]):
                    continue
                if key == "long":
                    uv = P.to_uv(x, y, prof["frame"])
                    if uv is None:
                        continue
                    h = P.long_h_from_uv(uv[0], prof["frame"])
                else:
                    h = P.trans_h_from_xy(x, y, prof["frame"])
                if h is None:
                    continue
                d2 = (h - map_x) ** 2 + (z * stretch - map_y) ** 2
            elif key == "plan":
                d2 = (x - map_x) ** 2 + (y - map_y) ** 2
            elif key == "long":
                d2 = (x - map_x) ** 2 + (z * stretch - map_y) ** 2
            else:
                d2 = (y - map_x) ** 2 + (z * stretch - map_y) ** 2
            if d2 <= best_d2:
                best_d2 = d2
                attrs = {}
                for name in field_names:
                    with suppress(
                        AttributeError, RuntimeError, TypeError, ValueError, KeyError
                    ):
                        attrs[name] = feat.attribute(name)
                # Geometry XYZ always win (attribute p1z may be null/duplicate).
                attrs["p1x"] = x
                attrs["p1y"] = y
                attrs["p1z"] = z
                best = (x, y, z, feat.id(), attrs, d2)
        return best

    def _hit_refit_vertex(self, pane, map_x, map_y):
        """Nearest visible refit vertex: ``(x, y, z, fid, attrs, d2)`` or None."""
        if not self._refits_projected():
            return None
        records = getattr(self, "_refit_records", None) or []
        if not records:
            return None
        key = self._pane_view_key(pane)
        if key is None:
            return None
        vis = getattr(self, "_refit_visible", None)
        stretch = self._z_stretch() if key in ("long", "trans") else 1.0
        tol = self._hover_tol_map(pane)
        tol2 = tol * tol
        best = None
        best_d2 = tol2
        prof = self._profile_spec()
        for rec in records:
            rid = rec.get("id")
            if vis is not None and rid not in vis:
                continue
            if (
                prof is not None
                and key in ("long", "trans")
                and not R.refit_in_profile(rec, prof)
            ):
                continue
            name = rec.get("name") or str(rid)
            for vi, pt in enumerate(rec.get("points") or []):
                x, y, z = float(pt[0]), float(pt[1]), float(pt[2])
                if prof is not None and key in ("long", "trans"):
                    if key == "long":
                        uv = P.to_uv(x, y, prof["frame"])
                        if uv is None:
                            continue
                        h = P.long_h_from_uv(uv[0], prof["frame"])
                    else:
                        h = P.trans_h_from_xy(x, y, prof["frame"])
                    if h is None:
                        continue
                    d2 = (h - map_x) ** 2 + (z * stretch - map_y) ** 2
                elif key == "plan":
                    d2 = (x - map_x) ** 2 + (y - map_y) ** 2
                elif key == "long":
                    d2 = (x - map_x) ** 2 + (z * stretch - map_y) ** 2
                else:
                    d2 = (y - map_x) ** 2 + (z * stretch - map_y) ** 2
                if d2 <= best_d2:
                    best_d2 = d2
                    n_pts = len(rec.get("points") or [])
                    attrs = {
                        "id": rid,
                        "name": name,
                        "n": n_pts,
                        "x": x,
                        "y": y,
                        "z": z,
                        "points_text": rec.get("points_text") or "",
                    }
                    best = (x, y, z, ("refit", rid, vi), attrs, d2)
        return best

    def _hover_map_for_pane(self, pane, xyz):
        """Real (x,y,z) → map position on this pane (Z stretch / profile plan axes)."""
        if xyz is None or pane is None:
            return None
        x, y, z = xyz
        key = self._pane_view_key(pane)
        if key is None:
            return None
        stretch = self._z_stretch()
        if key == "plan":
            return float(x), float(y)
        prof = self._profile_spec()
        if prof is not None:
            # Match section layers: LONG = plan axis of axial foot, TRANS = other.
            if key == "long":
                uv = P.to_uv(x, y, prof["frame"])
                if uv is None:
                    return None
                h = P.long_h_from_uv(uv[0], prof["frame"])
                if h is None:
                    return None
                return float(h), float(z) * stretch
            if key == "trans":
                h = P.trans_h_from_xy(x, y, prof["frame"])
                if h is None:
                    return None
                return float(h), float(z) * stretch
            return None
        if key == "long":
            return float(x), float(z) * stretch
        if key == "trans":
            return float(y), float(z) * stretch
        return None

    def _apply_hover_marks(self, xyz, source_pane):
        """Paint cross-view / local hover marks for ``xyz``."""
        for other in (self.plan, self.longp, self.transp):
            if other is None or getattr(other, "overlay", None) is None:
                continue
            if not self.cross_hover_on and not (
                self.point_info and other is source_pane
            ):
                other.overlay.set_cross_hover(None, None, None)
                continue
            mxy = self._hover_map_for_pane(other, xyz)
            if mxy is None:
                other.overlay.set_cross_hover(None, None, None)
                continue
            if self.cross_hover_on:
                role = "here" if other is source_pane else "other"
            else:
                role = "here"
            other.overlay.set_cross_hover(mxy[0], mxy[1], role)

    def _apply_pane_hover_at(self, pane, px, py):
        if not self._hover_tracking_on():
            self._clear_cross_hover()
            return
        if self.source is None and not (getattr(self, "_refit_records", None) or []):
            self._clear_cross_hover()
            return
        # Ignore hover while panning this pane.
        canvas = getattr(pane, "canvas", None)
        if canvas is not None and getattr(canvas, "_pan_last", None) is not None:
            return
        map_xy = self._pane_map_xy(pane, px, py)
        if map_xy is None:
            self._clear_cross_hover()
            return
        hit_pt = self._hit_source_feature(pane, map_xy[0], map_xy[1])
        hit_rf = self._hit_refit_vertex(pane, map_xy[0], map_xy[1])
        hit = None
        kind = None
        if hit_pt is not None and hit_rf is not None:
            if hit_rf[5] < hit_pt[5]:
                hit, kind = hit_rf, "refit"
            else:
                hit, kind = hit_pt, "point"
        elif hit_rf is not None:
            hit, kind = hit_rf, "refit"
        elif hit_pt is not None:
            hit, kind = hit_pt, "point"
        if hit is None:
            self._clear_cross_hover()
            return
        x, y, z, fid, attrs = hit[0], hit[1], hit[2], hit[3], hit[4]
        xyz = (x, y, z)
        same = (
            self._hover_fid == fid
            and self._hover_kind == kind
            and self._hover_source_pane is pane
            and not getattr(self, "_point_info_dirty", False)
        )
        self._hover_xyz = xyz
        self._hover_fid = fid
        self._hover_attrs = attrs
        self._hover_kind = kind
        self._hover_source_pane = pane
        self._hover_last_pane = pane
        self._hover_px_py = (float(px), float(py))
        if not same or self.cross_hover_on or self.point_info:
            self._apply_hover_marks(xyz, pane)
        if self.point_info:
            self._sync_point_info_flags()
            # Always rebuild: Large/small must refresh even on the same feature.
            self._fill_point_info_card(attrs, kind=kind)
            self._point_info_dirty = False
            self._place_point_info_card(pane, px, py)
        else:
            self._hide_point_info_card()

    def _point_shape(self):
        cmb = getattr(self, "cmb_point_shape", None)
        if cmb is not None:
            sid = cmb.currentData()
            if sid:
                return L.resolve_marker_shape(sid)
        return L.resolve_marker_shape(getattr(self, "point_shape", L.DEFAULT_MARKER))

    def _on_point_shape(self, *_args):
        self.point_shape = self._point_shape()
        self._sync_zoom_controls(rebuild_chips=False)
        if self.source is None:
            return
        # Rebuild so style-file shapes stay per value; combo is the default only.
        if getattr(self, "_style_shapes", None) or getattr(self, "_style_book", None):
            self._restyle_points()
            L.copy_renderer(self.source, self.long_layer)
            L.copy_renderer(self.source, self.trans_layer)
        else:
            L.apply_marker_shape(self.source, self.point_shape)
            L.apply_marker_shape(self.long_layer, self.point_shape)
            L.apply_marker_shape(self.trans_layer, self.point_shape)
        self.plan.canvas.refresh()
        self.longp.canvas.refresh()
        self.transp.canvas.refresh()
        self._refresh_zooms()

    def _on_point_size(self, value):
        self.point_size = max(0.0, min(10.0, int(value) / 100.0))
        self.lbl_size.setText("%.2f mm" % self.point_size)
        self._sync_zoom_controls(rebuild_chips=False)
        self._touch_state()
        if self.source is None:
            return
        self._apply_point_sizes(for_paper=False)
        self.plan.canvas.refresh()
        self.longp.canvas.refresh()
        self.transp.canvas.refresh()
        self._refresh_zooms()

    def _point_screen_dpi_value(self):
        """Effective DPI for screen mm→px. Auto → 96."""
        dpi = getattr(self, "_point_screen_dpi", None)
        if dpi is None:
            return 96.0
        try:
            return max(1.0, float(dpi))
        except (TypeError, ValueError):
            return 96.0

    def _mm_to_screen_px(self, mm):
        """Paper mm → screen px at the selected reference DPI.

        ``25.4`` = mm per inch. ``px = mm × DPI / 25.4``.
        Auto uses 96 DPI (stable preview, not the canvas outputDpi).
        """
        return max(0.0, float(mm) * self._point_screen_dpi_value() / 25.4)

    def _on_point_dpi(self, _index=None):
        raw = self.cmb_point_dpi.currentData()
        self._point_screen_dpi = None if raw is None else int(raw)
        if self.source is None:
            return
        self._apply_point_sizes(for_paper=False)
        self.plan.canvas.refresh()
        self.longp.canvas.refresh()
        self.transp.canvas.refresh()
        self._refresh_zooms()

    def _apply_point_sizes(self, for_paper=False):
        """Apply marker sizes: paper uses mm; screen uses mm→px at canvas DPI."""
        size_mm = max(0.0, float(self.point_size))
        width_mm = max(0.25, size_mm * 0.35)
        if for_paper:
            L.apply_marker_size(self.source, size_mm, size_unit="mm")
            L.apply_marker_size(self.long_layer, size_mm, size_unit="mm")
            L.apply_marker_size(self.trans_layer, size_mm, size_unit="mm")
            L.apply_line_width(self.line_layer, width_mm)
            L.apply_line_width(self.long_line_layer, width_mm)
            L.apply_line_width(self.trans_line_layer, width_mm)
            return
        size_px = self._mm_to_screen_px(size_mm)
        L.apply_marker_size(self.source, size_px, size_unit="px")
        L.apply_marker_size(self.long_layer, size_px, size_unit="px")
        L.apply_marker_size(self.trans_layer, size_px, size_unit="px")
        # Lines stay in mm (QGIS converts with the same canvas DPI).
        L.apply_line_width(self.line_layer, width_mm)
        L.apply_line_width(self.long_line_layer, width_mm)
        L.apply_line_width(self.trans_line_layer, width_mm)

    def _on_vector_fixed_toggled(self, on):
        self.vector_fixed = bool(on)
        has = self.line_layer is not None and self.line_layer.featureCount() > 0
        if getattr(self, "spn_vector_len", None) is not None:
            self.spn_vector_len.setEnabled(bool(on) and has)
        if self.source is not None:
            self._apply_filters_now()

    def _on_vector_len(self, value):
        try:
            self.vector_len_cm = max(0.5, float(value))
        except (TypeError, ValueError):
            self.vector_len_cm = L.VECTOR_LEN_CM_DEFAULT
        if self.vector_fixed and self.source is not None:
            self._apply_filters_now()

    def _on_arrow_size(self, value):
        self.arrow_size = L.arrow_mm_from_slider(value)
        self.lbl_arrow.setText("%.2f mm" % self.arrow_size)
        if self.line_layer is None:
            return
        # Full restyle (not only mutate symbol layers): after Fixed rebuilds the
        # geometries, in-place MarkerLine size updates can look like a no-op.
        self._style_vector_lines()
        self.plan.canvas.refresh()
        self.longp.canvas.refresh()
        self.transp.canvas.refresh()
        self._refresh_zooms()
        view3d.apply_open_arrow_size(self.iface, self.arrow_size)

    def _density_widgets(self):
        return (
            self.btn_dens_heat,
            self.btn_dens_iso,
            self.btn_dens_both,
            self.btn_dens_cloud,
            self.btn_dens_bands,
            self.spn_dens_radius,
            self.btn_dens_auto,
            self.spn_dens_cell,
            self.cmb_dens_kernel,
            self.cmb_dens_scheme,
            self.chk_dens_invert,
            self.spn_dens_min,
            self.spn_dens_max,
            self.btn_dens_cut,
            self.spn_dens_levels,
            self.chk_dens_labels,
            self.sld_dens_width,
            self.sld_dens_op,
        )

    def _sync_density_controls(self):
        on = bool(self.density_on and self.source is not None)
        for w in self._density_widgets():
            w.setEnabled(on)
        if on:
            self.spn_dens_levels.setEnabled(True)
            self.chk_dens_labels.setEnabled(True)
            iso_on = self.density_mode in ("contours", "both") or (
                self.chk_dens_labels.isChecked()
            )
            self.sld_dens_width.setEnabled(iso_on)
            self.sld_dens_op.setEnabled(self.density_mode in ("heatmap", "both"))
            fill_on = self.density_mode in ("heatmap", "both")
            self.btn_dens_cloud.setEnabled(fill_on)
            self.btn_dens_bands.setEnabled(fill_on)
            self.cmb_dens_scheme.setEnabled(True)
            self.chk_dens_invert.setEnabled(True)
        self._sync_auto_buttons()

    def _set_density_on(self, on):
        """Turn density surface on/off (tab Density engages; Profile turns off)."""
        on = bool(on)
        if on and self.source is None:
            on = False
        if on:
            # Mutual exclusion of display modes; keep A/B for later restore.
            self._suspend_profile_for_density()
        if bool(self.density_on) == on:
            # Re-entering Density with surface already on: still refresh controls.
            if on:
                self._sync_density_controls()
            return
        self.density_on = on
        self._select_draw_mode("none" if self.density_on else "points")
        if self.density_on and self.source is not None:
            self._auto_density_params(rebuild=False)
        self._sync_density_controls()
        if self.density_on:
            self._rebuild_density()
        else:
            self._drop_density_layers()
            self._refresh_canvases()
            self._refresh_density_scale()
        self._refresh_open_3d()

    def _set_density_mode(self, mode):
        self.density_mode = mode
        self._sync_density_controls()
        if self.density_on:
            self._rebuild_density()
        else:
            self._refresh_density_scale()

    def _set_density_fill(self, fill):
        self.density_fill = "cloud" if fill == "cloud" else "bands"
        if self.density_on:
            self._apply_density_stretch()

    def _sync_auto_buttons(self):
        pairs = (
            (self.btn_dens_cut, not self._dens_stretch_user),
            (self.btn_dens_auto, not self._dens_params_user),
        )
        for btn, on in pairs:
            btn.blockSignals(True)
            btn.setChecked(on)
            btn.blockSignals(False)

    def _schedule_density(self, *_args):
        if not self.density_on:
            return
        self._density_timer.start(280)

    def _on_density_params(self, *_args):
        self._dens_params_user = True
        self._sync_auto_buttons()
        self._schedule_density()

    def _on_radius_auto(self, *_args):
        self._auto_density_params(True)

    def _auto_density_params(self, rebuild=True):
        if self.source is None:
            return
        radius, pixel = D.suggest_params(self.source)
        # Auto aims for a smooth on-screen grid; manual Cell keeps the spin value.
        canvas = getattr(getattr(self, "plan", None), "canvas", None)
        if canvas is not None:
            cw = int(canvas.width() or 0)
            ch = int(canvas.height() or 0)
            dpr = 1.0
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                dpr = float(canvas.devicePixelRatioF())
            if dpr < 1.0:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    dpr = float(canvas.devicePixelRatio())
            dpr = max(1.0, dpr)
            prev = D.preview_pixel(
                self.source.extent(),
                cw,
                ch,
                radius,
                device_pixel_ratio=dpr,
            )
            pixel = min(float(pixel), float(prev))
        self.spn_dens_radius.blockSignals(True)
        self.spn_dens_cell.blockSignals(True)
        self.spn_dens_radius.setValue(radius)
        self.spn_dens_cell.setValue(pixel)
        self.spn_dens_radius.blockSignals(False)
        self.spn_dens_cell.blockSignals(False)
        self._dens_params_user = False
        self._sync_auto_buttons()
        if rebuild and self.density_on:
            self._rebuild_density()

    def _density_scheme(self):
        sid = self.cmb_dens_scheme.currentData()
        return sid if sid else D.DEFAULT_SCHEME

    def _density_invert(self):
        return bool(getattr(self, "density_invert", False))

    def _density_custom_on(self):
        return self._density_scheme() == D.CUSTOM_SCHEME

    def _apply_custom_colors_from_buttons(self):
        b0 = getattr(self, "btn_dens_c0", None)
        b1 = getattr(self, "btn_dens_c1", None)
        if b0 is None or b1 is None:
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            D.set_custom_colors(b0.color(), b1.color())

    def _load_custom_colors_to_buttons(self, hex0=None, hex1=None):
        """Push saved / module Custom colours into the Resources pickers."""
        if hex0 or hex1:
            D.set_custom_colors(hex0, hex1)
        c0, c1 = D.custom_colors()
        for btn, col in (
            (getattr(self, "btn_dens_c0", None), c0),
            (getattr(self, "btn_dens_c1", None), c1),
        ):
            if btn is None:
                continue
            btn.blockSignals(True)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                btn.setColor(col)
            btn.blockSignals(False)

    def _sync_custom_color_row(self):
        row = getattr(self, "_dens_custom_row", None)
        if row is None:
            return
        bar = getattr(self, "_dens_scale", None)
        show = bool(
            self._density_custom_on()
            and self.density_on
            and bar is not None
            and bar.isVisible()
        )
        row.setVisible(show)
        for w in (
            getattr(self, "btn_dens_c0", None),
            getattr(self, "btn_dens_c1", None),
        ):
            if w is not None:
                w.setEnabled(show)

    def _on_custom_density_color(self, *_args):
        self._apply_custom_colors_from_buttons()
        self._refresh_scheme_icons()
        self._touch_state()
        if self.density_on and self._density_custom_on():
            self._restyle_density_colours()

    def _refresh_scheme_icons(self):
        inv = self._density_invert()
        cmb = getattr(self, "cmb_dens_scheme", None)
        if cmb is None:
            return
        cmb.blockSignals(True)
        for i in range(cmb.count()):
            sid = cmb.itemData(i)
            if sid:
                cmb.setItemIcon(i, D.scheme_icon(sid, invert=inv))
        cmb.blockSignals(False)

    def _on_density_invert(self, on):
        self.density_invert = bool(on)
        self._refresh_scheme_icons()
        self._touch_state()
        if self.density_on:
            self._apply_density_stretch()

    def _density_clip(self):
        mn = float(self.spn_dens_min.value())
        mx = float(self.spn_dens_max.value())
        limits = D.raster_limits(self._plan_density_raster())
        if limits is not None:
            dmax = float(limits["max"])
            mn = min(max(0.0, mn), dmax)
            mx = min(max(mn, mx), dmax)
            if mx <= mn:
                mx = dmax
        return mn, mx

    def _clip_spins_busy(self):
        return bool(self.spn_dens_min.hasFocus() or self.spn_dens_max.hasFocus())

    def _on_density_clip(self, *_args):
        self._dens_stretch_user = True
        self._sync_auto_buttons()
        mn = self.spn_dens_min.value()
        mx = self.spn_dens_max.value()
        if mx < mn:
            self.spn_dens_max.blockSignals(True)
            self.spn_dens_max.setValue(mn)
            self.spn_dens_max.blockSignals(False)
        self._schedule_density_stretch()

    def _plan_density_raster(self):
        rst, _ctr = D.split_pair(self._density.get("plan"))
        return rst

    def _first_density_raster(self):
        rst = self._plan_density_raster()
        if rst is not None:
            return rst
        for key in ("long", "trans"):
            rst, _ctr = D.split_pair(self._density.get(key))
            if rst is not None:
                return rst
        return None

    def _clip_for_raster(self, rst):
        user_min, user_max = self._density_clip()
        ref = D.raster_limits(self._plan_density_raster())
        dest = D.raster_limits(rst)
        return D.map_clip(user_min, user_max, ref, dest)

    def _sync_density_range(self, rlayer, reset=False):
        """Fit Min/Max spinboxes to the real KDE range; Auto = 2% cut."""
        if rlayer is None:
            rlayer = self._first_density_raster()
        limits = D.raster_limits(rlayer) if rlayer is not None else None
        if limits is None:
            return
        dmax = float(limits["max"])
        if dmax <= 0:
            return
        if self._clip_spins_busy() and not reset:
            return
        if dmax < 1:
            step = max(dmax / 200.0, 0.01)
        elif dmax < 20:
            step = max(dmax / 200.0, 0.01)
        elif dmax < 200:
            step = max(dmax / 200.0, 0.01)
        else:
            step = max(dmax / 200.0, 0.1)
        apply_auto = reset or not self._dens_stretch_user
        self.spn_dens_min.blockSignals(True)
        self.spn_dens_max.blockSignals(True)
        for spn in (self.spn_dens_min, self.spn_dens_max):
            spn.setRange(0.0, 1.0e9)
            spn.setDecimals(2)
            spn.setSingleStep(step)
        if apply_auto:
            self.spn_dens_min.setValue(float(limits["cut_low"]))
            self.spn_dens_max.setValue(dmax)
            self._dens_stretch_user = False
            self._sync_auto_buttons()
        self.spn_dens_min.blockSignals(False)
        self.spn_dens_max.blockSignals(False)
        self._set_clip_tooltips(dmax)

    def _set_clip_tooltips(self, plan_peak=None):
        """Min/Max are plan-absolute in the UI, applied as peak fractions."""
        peak = ""
        if plan_peak is not None and float(plan_peak) > 0:
            peak = "Plan **peak cell** is now **%.4g** (reference for all views)." % (
                float(plan_peak),
            )
        min_tip = L.html_tooltip(
            "**Min** colour cut for the density surface (absolute value from Plan).",
            "Applied as the same share of each view’s peak (Plan, Longitudinal, Transversal).",
            "Values below Min are not painted.",
            peak or "**Auto:** Min ≈ 2% of positive Plan cells.",
        )
        max_tip = L.html_tooltip(
            "**Max** colour cut for the density surface (absolute value from Plan).",
            "Applied as the same share of each view’s peak (Plan, Longitudinal, Transversal).",
            peak
            or "**Auto:** Max = Plan peak (100% of each local peak; tips stay visible).",
        )
        for widget, tip in (
            (getattr(self, "spn_dens_min", None), min_tip),
            (getattr(self, "lbl_dens_min", None), min_tip),
            (getattr(self, "spn_dens_max", None), max_tip),
            (getattr(self, "lbl_dens_max", None), max_tip),
        ):
            if widget is not None:
                widget.setToolTip(tip)

    def _auto_density_stretch(self, *_args):
        self.btn_dens_cut.blockSignals(True)
        self.btn_dens_cut.setChecked(True)
        self.btn_dens_cut.blockSignals(False)
        self.spn_dens_min.blockSignals(True)
        self.spn_dens_max.blockSignals(True)
        self.spn_dens_min.clearFocus()
        self.spn_dens_max.clearFocus()
        self.spn_dens_min.blockSignals(False)
        self.spn_dens_max.blockSignals(False)
        self._dens_stretch_user = False
        rst = self._first_density_raster()
        if rst is None:
            if self.density_on:
                self._rebuild_density()
            return
        self._sync_density_range(rst, reset=True)
        self._apply_density_stretch()

    def _schedule_density_stretch(self, *_args):
        if not self.density_on:
            return
        has_raster = any(
            D.split_pair(pair)[0] is not None for pair in self._density.values()
        )
        if has_raster:
            self._stretch_timer.start(160)
        else:
            self._schedule_density()

    def _apply_density_stretch(self):
        if not self.density_on:
            return
        scheme = self._density_scheme()
        opacity = max(0.15, self.sld_dens_op.value() / 100.0)
        levels = self.spn_dens_levels.value()
        labels = self._density_labels_on()
        mode = self.density_mode
        styled = False
        for key, pair in list(self._density.items()):
            rst, ctr = D.split_pair(pair)
            if rst is None:
                continue
            clip_min, clip_max = self._clip_for_raster(rst)
            self._density[key] = D.restyle_pair(
                rst,
                ctr,
                mode,
                levels,
                opacity,
                scheme=scheme,
                labels=labels,
                clip_min=clip_min,
                clip_max=clip_max,
                fill=self.density_fill,
                line_width=self._isoline_width(),
                invert=self._density_invert(),
            )
            styled = True
        if styled:
            self._refresh_canvases()
            self._refresh_density_scale()

    def _refresh_density_scale(self):
        """Show/hide the horizontal density scale in the Resources panel."""
        bar = getattr(self, "_dens_scale", None)
        inv = getattr(self, "chk_dens_invert", None)
        if bar is None:
            return
        if (
            not self.density_on
            or self.density_mode == "contours"
            or self.source is None
        ):
            bar.clear()
            if inv is not None:
                inv.hide()
            self._sync_custom_color_row()
            return
        rst = self._plan_density_raster() or self._first_density_raster()
        legend = D.heatmap_legend(rst) if rst is not None else None
        bar.set_legend(legend)
        if inv is not None:
            inv.setVisible(bar.isVisible())
            inv.setEnabled(bool(self.density_on and self.source is not None))
        self._sync_custom_color_row()

    def _restyle_density_colours(self):
        """Re-apply Colour / Invert / Custom ramp to open density layers."""
        if not self.density_on:
            self._sync_custom_color_row()
            return
        if self._density_custom_on():
            self._apply_custom_colors_from_buttons()
        scheme = self._density_scheme()
        opacity = max(0.15, self.sld_dens_op.value() / 100.0)
        with_heat = self.density_mode in ("heatmap", "both")
        styled = False
        for pair in self._density.values():
            rst, ctr = D.split_pair(pair)
            if rst is not None:
                clip_min, clip_max = self._clip_for_raster(rst)
                D.style_heatmap(
                    rst,
                    opacity=opacity,
                    scheme=scheme,
                    levels=self.spn_dens_levels.value(),
                    clip_min=clip_min,
                    clip_max=clip_max,
                    fill=self.density_fill,
                    invert=self._density_invert(),
                )
                styled = True
            if ctr is not None:
                D.style_contours(
                    ctr,
                    with_heatmap=with_heat,
                    scheme=scheme,
                    labels=self._density_labels_on(),
                    width=self._isoline_width(),
                    invert=self._density_invert(),
                    theme_name=UI_THEME.get("name"),
                )
                styled = True
        if styled:
            self.plan.canvas.refresh()
            self.longp.canvas.refresh()
            self.transp.canvas.refresh()
            self._refresh_zooms()
            self._refresh_density_scale()
        else:
            self._sync_custom_color_row()

    def _on_density_scheme(self, *_args):
        self._touch_state()
        self._restyle_density_colours()

    def _density_labels_on(self):
        return bool(self.chk_dens_labels.isChecked())

    def _on_density_labels(self, *_args):
        self._sync_density_controls()
        if not self.density_on:
            return
        on = self._density_labels_on()
        if self.density_mode == "heatmap":
            self._apply_density_stretch()
            return
        for pair in self._density.values():
            _rst, ctr = D.split_pair(pair)
            if ctr is not None:
                D.style_contour_labels(ctr, on=on)
        self.plan.canvas.refresh()
        self.longp.canvas.refresh()
        self.transp.canvas.refresh()
        self._refresh_zooms()

    def _isoline_width(self):
        return max(0.0, min(1.0, int(self.sld_dens_width.value()) / 100.0))

    def _on_density_width(self, value):
        mm = max(0.0, min(1.0, int(value) / 100.0))
        self.lbl_dens_width.setText("%.2f mm" % mm)
        if not self.density_on:
            return
        with_heat = self.density_mode in ("heatmap", "both")
        styled = False
        for pair in self._density.values():
            _rst, ctr = D.split_pair(pair)
            if ctr is not None:
                D.style_contours(
                    ctr,
                    with_heatmap=with_heat,
                    scheme=self._density_scheme(),
                    labels=self._density_labels_on(),
                    width=mm,
                    invert=self._density_invert(),
                    theme_name=UI_THEME.get("name"),
                )
                styled = True
        if styled:
            self._refresh_canvases()

    def _on_density_opacity(self, value):
        self.lbl_dens_op.setText("%d%%" % int(value))
        op = max(0.15, int(value) / 100.0)
        for pair in self._density.values():
            rst, _ctr = D.split_pair(pair)
            if rst is not None:
                rst.setOpacity(op)
                rst.triggerRepaint()
        if self.density_on:
            self.plan.canvas.refresh()
            self.longp.canvas.refresh()
            self.transp.canvas.refresh()

    def _drop_density_layers(self):
        self._density_timer.stop()
        self._stretch_timer.stop()
        for key, pair in list(self._density.items()):
            D.release_pair(*pair)
            self._density[key] = (None, None)

    def _rebuild_density(self, refresh=True):
        if not self.density_on or self.source is None:
            self._drop_density_layers()
            self._refresh_density_scale()
            if refresh:
                self._refresh_canvases()
            return
        radius = self.spn_dens_radius.value()
        pixel = self.spn_dens_cell.value()
        kernel = self.cmb_dens_kernel.currentData()
        if kernel is None:
            kernel = 0
        levels = self.spn_dens_levels.value()
        opacity = max(0.15, self.sld_dens_op.value() / 100.0)
        mode = self.density_mode
        jobs = (
            ("plan", self.source),
            ("long", self.long_layer),
            ("trans", self.trans_layer),
        )
        new_pairs = {}
        try:
            with _qgis_busy("ARSYSplotQGIS: density"):
                for key, lyr in jobs:
                    if lyr is None or lyr.featureCount() < 2:
                        new_pairs[key] = (None, None)
                        continue
                    rad, pix = D.adapt_kernel(
                        lyr,
                        radius,
                        pixel,
                        None if key == "plan" else self.source,
                    )
                    # UI Cell drives the KDE grid. Safety bounds (crest / memory)
                    # stay inside build_heatmap → _clamp_pixel.
                    new_pairs[key] = D.build_pair(
                        lyr,
                        rad,
                        pix,
                        kernel,
                        mode,
                        levels,
                        opacity,
                        scheme=self._density_scheme(),
                        labels=self._density_labels_on(),
                        clip_min=None,
                        clip_max=None,
                        fill=self.density_fill,
                        line_width=self._isoline_width(),
                        invert=self._density_invert(),
                    )
        except Exception as exc:
            self._drop_density_layers()
            QMessageBox.warning(
                self, "Density", "Could not build the density surface.\n%s" % exc
            )
            self.density_on = False
            self._sync_density_controls()
            self._refresh_density_scale()
            if refresh:
                self._refresh_canvases()
            return
        self._drop_density_layers()
        self._density = new_pairs
        # Reflect the cell actually used by KDE (after memory/radius clamps).
        plan_rst, _ = D.split_pair(self._density.get("plan"))
        if plan_rst is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                raw = plan_rst.customProperty("arsysplotqgis_cell")
                if raw not in (None, ""):
                    eff = float(raw)
                    if abs(eff - float(self.spn_dens_cell.value())) > 1e-9:
                        self.spn_dens_cell.blockSignals(True)
                        self.spn_dens_cell.setValue(eff)
                        self.spn_dens_cell.blockSignals(False)
        rst = self._first_density_raster()
        if rst is not None:
            self._sync_density_range(rst, reset=not self._dens_stretch_user)
            # Restyle applies Min/Max; canvases refreshed below.
            scheme = self._density_scheme()
            opacity = max(0.15, self.sld_dens_op.value() / 100.0)
            levels = self.spn_dens_levels.value()
            labels = self._density_labels_on()
            mode = self.density_mode
            for key, pair in list(self._density.items()):
                r, c = D.split_pair(pair)
                if r is None:
                    continue
                clip_min, clip_max = self._clip_for_raster(r)
                self._density[key] = D.restyle_pair(
                    r,
                    c,
                    mode,
                    levels,
                    opacity,
                    scheme=scheme,
                    labels=labels,
                    clip_min=clip_min,
                    clip_max=clip_max,
                    fill=self.density_fill,
                    line_width=self._isoline_width(),
                    invert=self._density_invert(),
                )
            self._refresh_density_scale()
        else:
            self._refresh_density_scale()
        if refresh:
            self._refresh_canvases()

    def _line_width(self):
        return max(0.25, float(self.point_size) * 0.35)

    def _pane_key_and_points(self, pane):
        """Map a pane (main or zoom clone) to density key + point layer."""
        if pane is self.plan:
            return "plan", self.source
        if pane is self.longp:
            return "long", self.long_layer
        if pane is self.transp:
            return "trans", self.trans_layer
        role = getattr(pane, "pane_role", None)
        if role == "plan":
            return "plan", self.source
        if role == "long":
            return "long", self.long_layer
        if role == "trans":
            return "trans", self.trans_layer
        h = getattr(pane, "h_axis", None)
        v = getattr(pane, "v_axis", None)
        if h == "x" and v == "y":
            return "plan", self.source
        if h == "x" and v == "z":
            return "long", self.long_layer
        if h == "offset" and v == "z":
            return "trans", self.trans_layer
        if h == "y" and v == "z":
            # Classic TRANS. Profile LONG-as-Y must set pane_role='long'.
            return "trans", self.trans_layer
        return None, None

    def _refit_layer_for_pane(self, pane):
        if not self._refits_projected():
            return None
        key, _pts = self._pane_key_and_points(pane)
        if key == "plan":
            return self.refit_layer
        if key == "long":
            return self.long_refit_layer
        if key == "trans":
            return self.trans_refit_layer
        return None

    def _pane_fit_layers(self, pane):
        """Point (and visible vector) layers that define the data footprint.

        Refits are drawn on top but must **not** drive the frame / Z span —
        deep remountings (e.g. L1↔L2) would otherwise stretch or clip the
        excavation cloud when Fit / Adaptive / refresh re-frames the pane.
        Size boxes stay on the excavation footprint (same P1 centres).
        """
        key, pts = self._pane_key_and_points(pane)
        if key == "plan":
            lines = self.line_layer
        elif key == "long":
            lines = self.long_line_layer
        elif key == "trans":
            lines = self.trans_line_layer
        else:
            return []
        out = []
        if pts is not None:
            out.append(pts)
        if self.display_mode in ("vectors", "both") and lines is not None:
            out.append(lines)
        return out

    def _size_layer_for_pane(self, pane):
        if not self._size_mode_on():
            return None
        key, _pts = self._pane_key_and_points(pane)
        if key == "plan":
            return self.size_layer
        if key == "long":
            return self.long_size_layer
        if key == "trans":
            return self.trans_size_layer
        return None

    def _pane_draw_layers(self, pane):
        """Points / size boxes / vectors for the current Draw mode.

        QgsMapCanvas: first layer = topmost. Size boxes replace points; when
        both Size and vectors are drawn, vectors sit **above** the boxes so
        opaque fills do not hide the shafts/arrowheads.
        """
        key, pts = self._pane_key_and_points(pane)
        if key == "plan":
            lines = self.line_layer
        elif key == "long":
            lines = self.long_line_layer
        elif key == "trans":
            lines = self.trans_line_layer
        else:
            return []
        mode = self.display_mode
        out = []
        size_on = False
        if mode in ("points", "both"):
            size_lyr = self._size_layer_for_pane(pane)
            if size_lyr is not None and size_lyr.featureCount() > 0:
                out.append(size_lyr)
                size_on = True
            elif pts is not None:
                out.append(pts)
        if mode in ("vectors", "both") and lines is not None:
            if size_on:
                out.insert(0, lines)
            else:
                out.append(lines)
        return out


    def _pane_layers(self, pane):
        key, _pts = self._pane_key_and_points(pane)
        out = list(self._pane_draw_layers(pane))
        # Refits sit above points/vectors; never feed KDE.
        ref = self._refit_layer_for_pane(pane)
        if ref is not None and ref.featureCount() > 0:
            out.insert(0, ref)
        if self.density_on and key is not None:
            rst, ctr = D.split_pair(self._density.get(key))
            # QgsMapCanvas: first = topmost. Isolines above KDE raster fill.
            if ctr is not None:
                out.append(ctr)
            if self.density_mode in ("heatmap", "both") and rst is not None:
                out.append(rst)
        return out

    def build_paper_density(self, pane, world, plot_w, plot_h, label_size_pt=None):
        """Ephemeral paper-resolution (raster, isolines); caller must release."""
        if not self.density_on:
            return None, None
        key, pts = self._pane_key_and_points(pane)
        if pts is None or pts.featureCount() < 2:
            return None, None
        radius = self.spn_dens_radius.value()
        pixel_ui = self.spn_dens_cell.value()
        kernel = self.cmb_dens_kernel.currentData()
        if kernel is None:
            kernel = 0
        rad, _pix = D.adapt_kernel(
            pts,
            radius,
            pixel_ui,
            None if key == "plan" else self.source,
        )
        pix = D.paper_pixel(world, plot_w, plot_h, rad)
        mode = self.density_mode
        levels = self.spn_dens_levels.value()
        opacity = max(0.15, self.sld_dens_op.value() / 100.0)
        scheme = self._density_scheme()
        labels = self._density_labels_on()
        fill = self.density_fill
        line_width = self._isoline_width()
        invert = self._density_invert()
        rst, ctr = D.build_paper_pair(
            pts,
            rad,
            pix,
            kernel,
            mode,
            levels,
            opacity,
            scheme=scheme,
            labels=labels,
            clip_min=None,
            clip_max=None,
            fill=fill,
            line_width=line_width,
            invert=invert,
        )
        if rst is None:
            return None, None
        clip_min, clip_max = self._clip_for_raster(rst)
        # Keep for_paper so isolines stay black (not UI theme ink).
        rst, ctr = D.restyle_pair(
            rst,
            ctr,
            mode,
            levels,
            opacity,
            scheme=scheme,
            labels=labels,
            clip_min=clip_min,
            clip_max=clip_max,
            fill=fill,
            line_width=line_width,
            invert=invert,
            for_paper=True,
        )
        if labels and ctr is not None:
            D.style_contour_labels(ctr, on=True, size_pt=label_size_pt)
        return rst, ctr

    def _select_draw_mode(self, mode):
        self._user_picked_draw = True
        self.display_mode = mode
        mapping = {
            "points": self.btn_draw_points,
            "vectors": self.btn_draw_vectors,
            "both": self.btn_draw_both,
            "none": self.btn_draw_none,
        }
        btn = mapping.get(mode)
        if btn is None:
            return
        btn.blockSignals(True)
        btn.setChecked(True)
        btn.blockSignals(False)

    def _set_draw_mode(self, mode):
        self._select_draw_mode(mode)
        self._touch_state()
        self._refresh_canvases()
        # Drop ghost Point info / cross-hover when points are no longer drawn.
        if not self._points_drawn() and getattr(self, "_hover_kind", None) == "point":
            self._clear_cross_hover()
        self._refresh_open_3d()

    def _draw_mode_for_3d(self):
        return "points" if self.display_mode == "none" else self.display_mode

    def _vector_draw_kwargs(self):
        return {
            "vector_fixed": bool(getattr(self, "vector_fixed", False)),
            "vector_len_cm": float(
                getattr(self, "vector_len_cm", L.VECTOR_LEN_CM_DEFAULT)
                or L.VECTOR_LEN_CM_DEFAULT
            ),
        }

    def _vector_size_lift_kwargs(self):
        """Pass Size top-face lift into rebuild_vectors / section lines."""
        on_top = self._vector_size_on_top()
        return {
            "size_fields": self._size_fields if on_top else None,
            "size_on_top": on_top,
        }

    def _style_vector_lines(self):
        """Restyle plan/section shafts; rim + contrast only on opaque Size top."""
        if self.line_layer is None:
            return
        L.style_lines_by_group(
            self.line_layer,
            self.group_field,
            width=self._line_width(),
            head=self.arrow_size,
            values=list(self._group_btns)
            if getattr(self, "_group_btns", None)
            else None,
            cmap=self.colors,
            on_opaque_box=self._vector_size_on_top(),
        )
        L.copy_renderer(self.line_layer, self.long_line_layer)
        L.copy_renderer(self.line_layer, self.trans_line_layer)

    def _rebuild_vector_layers(self, refresh=True):
        """Rebuild plan + section vector shafts (honours opaque Size top face)."""
        if self.source is None or self.line_layer is None:
            return 0
        vec_fixed = bool(getattr(self, "vector_fixed", False))
        vec_cm = float(
            getattr(self, "vector_len_cm", L.VECTOR_LEN_CM_DEFAULT)
            or L.VECTOR_LEN_CM_DEFAULT
        )
        lift = self._vector_size_lift_kwargs()
        nvec = L.rebuild_vectors(
            self.source,
            self.line_layer,
            fixed=vec_fixed,
            fixed_cm=vec_cm,
            **lift,
        )
        z_s = self._z_stretch()
        prof = self._profile_spec()
        if getattr(self, "_profile_engaged", False) and prof is None:
            L.clear_section(self.long_line_layer)
            L.clear_section(self.trans_line_layer)
        else:
            L.rebuild_section_lines(
                self.source,
                self.long_line_layer,
                "long",
                z_stretch=z_s,
                profile=prof,
                fixed=vec_fixed,
                fixed_cm=vec_cm,
                **lift,
            )
            L.rebuild_section_lines(
                self.source,
                self.trans_line_layer,
                "trans",
                z_stretch=z_s,
                profile=prof,
                fixed=vec_fixed,
                fixed_cm=vec_cm,
                **lift,
            )
        self._style_vector_lines()
        self._sync_draw_buttons()
        if refresh:
            self._refresh_canvases()
        return nvec

    def _sync_draw_buttons(self):
        has = self.line_layer is not None and self.line_layer.featureCount() > 0
        self.btn_draw_vectors.setEnabled(has)
        self.btn_draw_both.setEnabled(has)
        self.sld_arrow.setEnabled(has)
        if getattr(self, "chk_vector_fixed", None) is not None:
            self.chk_vector_fixed.setEnabled(has)
        if getattr(self, "spn_vector_len", None) is not None:
            self.spn_vector_len.setEnabled(
                has and bool(getattr(self, "vector_fixed", False))
            )
        if not has and self.display_mode in ("vectors", "both"):
            self.display_mode = "points"
        mapping = {
            "points": self.btn_draw_points,
            "vectors": self.btn_draw_vectors,
            "both": self.btn_draw_both,
            "none": self.btn_draw_none,
        }
        btn = mapping.get(self.display_mode, self.btn_draw_points)
        if not btn.isEnabled():
            btn = self.btn_draw_points
            self.display_mode = "points"
        btn.blockSignals(True)
        btn.setChecked(True)
        btn.blockSignals(False)

    def _layer_for_pane(self, pane):
        layers = self._pane_layers(pane)
        return layers[0] if layers else None

    def _sync_zoom_controls(self, rebuild_chips=False, skip=None):
        """Push Point size / Model / Group chips to open zoom windows."""
        for win in list(getattr(self, "_zoom_windows", {}).values()):
            if win is None or win is skip:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                win.sync_from_dock(rebuild_chips=rebuild_chips)

    def _open_zoom(self, pane):
        layers = self._pane_layers(pane)
        if not layers:
            return
        key = id(pane)
        win = self._zoom_windows.get(key)
        try:
            alive = win is not None
        except Exception:
            alive = False
        if alive:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                win.reload(layers, pane.canvas)
                win.sync_from_dock(rebuild_chips=True)
                zp = getattr(win, "pane", None)
                self._wire_pane_hover(zp)
                self._wire_pane_point_click(zp)
                xyz = getattr(self, "_selected_xyz", None)
                if xyz is not None:
                    self._apply_selection_marks(xyz)
                win.show()
                win.raise_()
                win.activateWindow()
                return
        win = ZoomWindow(pane, layers, parent=self)
        self._zoom_windows[key] = win
        zp = getattr(win, "pane", None)
        self._wire_pane_hover(zp)
        self._wire_pane_point_click(zp)
        xyz = getattr(self, "_selected_xyz", None)
        if xyz is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._apply_selection_marks(xyz)
        win.show()
        win.raise_()
        win.activateWindow()

    def _refresh_zooms(self):
        kept = {}
        for key, win in list(self._zoom_windows.items()):
            _ok = False
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                visible = win.isVisible()
                _ok = True
            if not _ok:
                continue
            if not visible:
                kept[key] = win
                continue
            pane = None
            if key == id(self.plan):
                pane = self.plan
            elif key == id(self.longp):
                pane = self.longp
            elif key == id(self.transp):
                pane = self.transp
            if pane is not None:
                win.reload(self._pane_layers(pane), None)
            kept[key] = win
        self._zoom_windows = kept

    def _refresh_canvases(self):
        adaptive = self.chk_adaptive.isChecked()
        # Profile sections live in U/V — always re-fit those panes to the profile
        # cloud. Keeping the site XZ/YZ home frame makes LONG/TRANS look empty.
        prof_ready = self._profile_is_ready()
        sec_adaptive = True if prof_ready else adaptive
        self.plan.show_layer(
            self._pane_layers(self.plan),
            adaptive=adaptive,
            fit_from=self._pane_fit_layers(self.plan),
        )
        self.longp.show_layer(
            self._pane_layers(self.longp),
            adaptive=sec_adaptive,
            fit_from=self._pane_fit_layers(self.longp),
        )
        self.transp.show_layer(
            self._pane_layers(self.transp),
            adaptive=sec_adaptive,
            fit_from=self._pane_fit_layers(self.transp),
        )
        self._refresh_zooms()

    def open_3d(self):
        with _qgis_busy("ARSYSplotQGIS: 3D view"):
            view3d.open_3d_view(
                self.iface,
                self.source,
                parent=self,
                group_field=self.group_field,
                display_mode=self._draw_mode_for_3d(),
                arrow_size=self.arrow_size,
                refits=self._refit_payload_for_3d(),
                **self._vector_draw_kwargs(),
                **self._size_kwargs_for_3d(),
            )
