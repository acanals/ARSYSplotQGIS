"""Lite-style workspace: plan / longitudinal / transversal + filters."""

import csv
import math
import os
import re
import secrets
from contextlib import contextmanager, suppress
from typing import ClassVar

from qgis.core import (
    NULL,
    QgsCoordinateReferenceSystem,
    QgsMapRendererCustomPainterJob,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsScopedProxyProgressTask,
    QgsWkbTypes,
)
from qgis.gui import QgsColorButton, QgsMapCanvas
from qgis.PyQt.QtCore import QByteArray, QLocale, QPoint, QRect, QSize, Qt, QTimer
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
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QShortcut,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QStackedLayout,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import density as D
from . import density_grid as DG  # Phase 2 removable
from . import export_dialog as E
from . import flip_view as FV
from . import importer, view3d
from . import layers as L
from . import notify as MSG
from . import point_cloud as PC
from . import profile as P
from . import quadre_grid as QG
from . import refits as R
from . import settings_store as SStore
from . import source_info as SI
from . import structures as ST
from . import style_file as SF
from . import workspace_gpkg as WG
from .colors_util import css_hex, pick_measure_stroke
from .i18n_ui import available_languages, current_lang, fmt_int, t, t_parts
from .i18n_ui import load as load_ui_strings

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
    paint_paper_profile_corridor,
    paint_paper_profile_section_marks,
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
        "QToolTip {{ background-color:{bg}; color:{ink}; border:1px solid {border};"
        "  padding:6px 9px; font-size:11px; }}".format(**tip)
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
            updated = updated.replace(f"color:{old}", f"color:{ink}")
            updated = updated.replace(f"color: {old}", f"color:{ink}")
        for old in known_bg:
            if old.lower() == bg.lower():
                continue
            updated = updated.replace(
                f"background-color:{old}", f"background-color:{bg}"
            )
            updated = updated.replace(
                f"background-color: {old}", f"background-color:{bg}"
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


def resources_btn_css():
    """Tighter push-buttons for the Resources mosaic cell (9px)."""
    t = UI_THEME
    return (
        "QPushButton { background:%(btn)s; color:%(ink)s; border:1px solid %(btn_border)s;"
        "  border-radius:4px; font-size:9px; padding:1px 3px; }"
        "QPushButton:hover { background:%(btn_hover)s; }"
        "QPushButton:disabled { color:%(disabled)s; background:%(btn)s;"
        "  border-color:%(btn_border)s; }"
        "QPushButton:checked { background:%(accent)s; border-color:%(accent_border)s; }"
        "QPushButton:checked:disabled { background:%(btn)s; border-color:%(btn_border)s;"
        "  color:%(disabled)s; }" + TOOLTIP_CSS
    ) % t


def resources_menu_button_css():
    """Resources To QGIS menu-button at the same 9px density."""
    return (
        resources_btn_css()
        + (
            "QPushButton { padding-right:4px; text-align:left; }"
            "QPushButton::menu-indicator {"
            "  subcontrol-origin: padding; subcontrol-position: right center;"
            "  width:10px; height:10px; right:4px;"
            "}"
        )
    )


def resources_cell_css():
    """Scoped compact chrome for the Resources mosaic cell only."""
    t = UI_THEME
    return (
        "QWidget#arsysResourcesCell {{"
        "  background:{panel}; color:{ink}; font-size:9px; }}"
        "QWidget#arsysResourcesCell QWidget {{"
        "  font-size:9px; }}"
        "QWidget#arsysResourcesCell QGroupBox {{"
        "  border:1px solid {group_border}; border-radius:4px;"
        "  margin-top:6px; background:{bg}; font-size:9px; }}"
        "QWidget#arsysResourcesCell QGroupBox::title {{"
        "  subcontrol-origin: margin; left:6px; padding:0 3px; font-size:9px; }}"
        "QWidget#arsysResourcesCell QGroupBox#arsysDensScaleBox {{"
        "  margin-top:4px; border-radius:3px; padding-top:0px; }}"
        "QWidget#arsysResourcesCell QPushButton {{"
        "  background:{btn}; color:{ink}; border:1px solid {btn_border};"
        "  border-radius:4px; padding:1px 3px; font-size:9px; }}"
        "QWidget#arsysResourcesCell QPushButton:hover {{ background:{btn_hover}; }}"
        "QWidget#arsysResourcesCell QPushButton:disabled {{"
        "  color:{disabled}; }}"
        "QWidget#arsysResourcesCell QPushButton:checked {{"
        "  background:{accent}; border-color:{accent_border}; }}"
        "QWidget#arsysResourcesCell QLineEdit,"
        "QWidget#arsysResourcesCell QAbstractSpinBox,"
        "QWidget#arsysResourcesCell QSpinBox,"
        "QWidget#arsysResourcesCell QDoubleSpinBox,"
        "QWidget#arsysResourcesCell QComboBox {{"
        "  background:{btn}; color:{ink}; border:1px solid {btn_border};"
        "  padding:0px 2px; font-size:9px; min-height:18px; }}"
        "QWidget#arsysResourcesCell QLabel {{"
        "  font-size:9px; }}"
        "QWidget#arsysResourcesCell QLabel#arsysResourcesTitle {{"
        "  color:{muted}; font-size:11px; letter-spacing:0.04em; }}"
    ).format(**t) + TOOLTIP_CSS


def popup_menu_css():
    """Themed popup for menu-buttons (Profile → To QGIS, …)."""
    t = UI_THEME
    return (
        "QMenu#arsysPopupMenu {"
        "  background:%(panel)s; color:%(ink)s;"
        "  border:1px solid %(accent_border)s; border-radius:6px;"
        "  padding:6px 0;"
        "}"
        "QMenu#arsysPopupMenu::item {"
        "  background:transparent; color:%(ink)s;"
        "  padding:8px 20px 8px 14px; margin:2px 6px;"
        "  border-radius:4px; font-size:11px;"
        "}"
        "QMenu#arsysPopupMenu::item:selected {"
        "  background:%(accent)s; color:#fff8ee;"
        "}"
        "QMenu#arsysPopupMenu::item:disabled {"
        "  color:%(disabled)s;"
        "}"
        "QMenu#arsysPopupMenu::separator {"
        "  height:1px; background:%(btn_border)s;"
        "  margin:5px 10px;"
        "}"
        "QMenu#arsysPopupMenu::indicator { width:0; height:0; }"
        + TOOLTIP_CSS
    ) % t


def menu_button_css():
    """Push-button that owns a QMenu: visible split + chevron affordance."""
    return (
        compact_btn_css()
        + (
            "QPushButton { padding-right:4px; text-align:left; }"
            "QPushButton::menu-indicator {"
            "  subcontrol-origin: padding; subcontrol-position: right center;"
            "  width:12px; height:12px; right:6px;"
            "}"
        )
    )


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
def _qgis_busy(text=None):
    """QGIS wait cursor and the status-bar task spinner. No extra libraries."""
    from qgis.utils import OverrideCursor

    if text is None:
        text = t("busy.default")
    task = None
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        task = QgsScopedProxyProgressTask(text)
    try:
        with OverrideCursor(Qt.CursorShape.WaitCursor):
            QApplication.processEvents()
            yield
    finally:
        del task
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
        "QLineEdit {{ font-size:11px; padding:0px; border:none;"
        "  background:{btn}; color:{ink}; selection-background-color:{accent}; }}"
    ).format(**UI_THEME)


_CLIP_SPIN_BTN = 14  # px; must match #arsysClipSpin::up/down-button width


def _clip_spin_css():
    """Min/Max only: digits flush to arrows — no spare padding strip."""
    t = UI_THEME
    spin_up = os.path.join(ICONS_DIR, "spin_up.svg").replace("\\", "/")
    spin_down = os.path.join(ICONS_DIR, "spin_down.svg").replace("\\", "/")
    ctx = dict(
        t,
        btn_w=_CLIP_SPIN_BTN,
        spin_up=spin_up,
        spin_down=spin_down,
    )
    return (
        "QDoubleSpinBox#arsysClipSpin {{"
        "  background:{btn}; color:{ink};"
        "  border:1px solid {btn_border};"
        "  padding:1px {btn_w}px 1px 3px;"
        "  min-height:24px; }}"
        "QDoubleSpinBox#arsysClipSpin QLineEdit {{"
        "  border:none; padding:0px; margin:0px;"
        "  background:{btn}; color:{ink};"
        "  selection-background-color:{accent}; }}"
        "QDoubleSpinBox#arsysClipSpin::up-button,"
        "QDoubleSpinBox#arsysClipSpin::down-button {{"
        "  subcontrol-origin: border; width:{btn_w}px;"
        "  background:{spin_btn}; border:none; }}"
        "QDoubleSpinBox#arsysClipSpin::up-button {{"
        "  subcontrol-position: top right; }}"
        "QDoubleSpinBox#arsysClipSpin::down-button {{"
        "  subcontrol-position: bottom right; }}"
        "QDoubleSpinBox#arsysClipSpin::up-button:hover,"
        "QDoubleSpinBox#arsysClipSpin::down-button:hover {{"
        "  background:{accent}; }}"
        "QDoubleSpinBox#arsysClipSpin::up-arrow {{"
        '  image: url("{spin_up}"); width:8px; height:5px; }}'
        "QDoubleSpinBox#arsysClipSpin::down-arrow {{"
        '  image: url("{spin_down}"); width:8px; height:5px; }}'
    ).format(**ctx)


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


def _is_qgis_null(value):
    """True for a QGIS NULL. Python None is not treated as QGIS NULL."""
    if value is None:
        return False
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        if value is NULL or value == NULL:
            return True
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        if hasattr(value, "isNull") and value.isNull():
            return True
    return False


def _point_info_cell_text(value):
    if value is None:
        return "—"
    if _is_qgis_null(value):
        return ""
    if isinstance(value, float):
        if math.isnan(value):
            return "—"
        if abs(value) >= 1000 or (abs(value) > 0 and abs(value) < 0.001):
            return f"{value:.4g}"
        text = f"{value:.4f}".rstrip("0").rstrip(".")
        return text or "0"
    text = str(value).strip()
    return text if text else "—"


# Display stays text; sort key lives here (UserRole is the Find hit payload).
_FIND_SORT_ROLE = int(Qt.ItemDataRole.UserRole) + 2


def _find_sort_key(value):
    """Mixed sort: numbers by value, then text; empties last.

    ``(0, float)`` numeric · ``(1, str)`` text · ``(2, "")`` empty/missing.
    """
    if value is None or _is_qgis_null(value):
        return (2, "")
    if isinstance(value, bool):
        return (1, "true" if value else "false")
    if isinstance(value, int):
        return (0, float(value))
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return (2, "")
        return (0, float(value))
    text = str(value).strip()
    if not text or text == "—":
        return (2, "")
    norm = text.replace(" ", "").replace(",", ".")
    with suppress(TypeError, ValueError):
        num = float(norm)
        if math.isfinite(num):
            return (0, num)
    return (1, text.casefold())


class FindTableItem(QTableWidgetItem):
    """Find cell: show text, sort numeric fields as numbers (not 1, 10, 100)."""

    def __lt__(self, other):
        if not isinstance(other, QTableWidgetItem):
            return NotImplemented
        ka = self.data(_FIND_SORT_ROLE)
        kb = other.data(_FIND_SORT_ROLE)
        if ka is None:
            ka = (1, self.text().casefold())
        if kb is None:
            kb = (1, other.text().casefold())
        try:
            return ka < kb
        except TypeError:
            return (ka[0], str(ka[1])) < (kb[0], str(kb[1]))


def _make_find_table_item(value, payload=None):
    cell = FindTableItem(_point_info_cell_text(value))
    cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
    cell.setData(_FIND_SORT_ROLE, _find_sort_key(value))
    if payload is not None:
        cell.setData(Qt.ItemDataRole.UserRole, payload)
    return cell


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
        # Structures: ochre glass + white text (distinct from refits).
        if variant == "structure":
            return (
                "rgba(196, 92, 38, 0.78)",
                "#ffffff",
                "rgba(255, 204, 128, 0.95)",
                "#ffe0b2",
            )
        tip = tooltip_palette()
        ink = tip["ink"]
        muted = "#8a8178" if ink.lower().startswith("#fff") else "#6b645c"
        return tip["bg"], ink, tip["border"], muted

    def apply_theme(self, variant="point"):
        self._variant = (
            variant if variant in ("point", "refit", "structure") else "point"
        )
        bg, ink, border, _muted = self._tip_colors(self._variant)
        pal = QPalette(self.palette())
        # Palette roles need opaque QColor; sheet carries the translucent fill.
        if self._variant == "refit":
            pal_bg = QColor("#2e7d32")
        elif self._variant == "structure":
            pal_bg = QColor("#c45c26")
        else:
            pal_bg = QColor(bg)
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
            f"QFrame#arsysPointInfo {{"
            f"  background-color:{bg}; color:{ink};"
            f"  border:1px solid {border}; border-radius:8px;"
            f"}}"
        )
        self._lab.setStyleSheet(
            f"QLabel#arsysPiBody {{"
            f"  background-color:transparent; color:{ink}; border:none;"
            f"  font-size:12px; padding:0;"
            f"}}"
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
            f'<td style="color:{muted};padding:4px {gap}px 4px 0;'
            f'text-align:right;vertical-align:top;white-space:nowrap;'
            f'width:{key_w}px;min-width:{key_w}px;">{_point_info_escape(key)}</td>'
            f'<td style="color:{ink};padding:4px {after}px 4px 0;'
            f'vertical-align:top;font-family:monospace;white-space:nowrap;">'
            f'{_point_info_escape(_point_info_cell_text(value))}</td>'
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
                rows.append(f"<tr>{left}{right}</tr>")
            max_w = 560
        else:
            for key, value in self._pairs:
                rows.append(
                    f"<tr>{self._kv_cells(key, value, muted, ink, key_w=key_w, gap=8)}</tr>"
                )
            max_w = 320
        self._lab.setText(
            '<table cellspacing="0" cellpadding="0" style="background:transparent;'
            'color:{};border-collapse:collapse;font-size:12px;line-height:1.35;">'
            "{}</table>".format(ink, "".join(rows))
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
                    pts.append(f"[{tok}]")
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
            f'<div style="color:{ink};font-size:12px;line-height:1.4;">'
            f'<div style="font-weight:700;font-size:13px;margin:0 0 6px 0;">'
            f"{title}</div>"
            f'<div style="color:{muted};margin:0 0 6px 0;">'
            "n&nbsp;=&nbsp;"
            f'<span style="color:{ink};font-family:monospace;">{n_txt}</span>'
            "</div>"
            f'<div style="color:{muted};margin:0 0 2px 0;">points</div>'
            f'<div style="color:{ink};font-family:monospace;font-size:11px;'
            'white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;">'
            f"{pts}</div>"
            "</div>"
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
        self.move(round(x), round(y))
        self.raise_()
        self.show()


class DensityScaleBar(QWidget):
    """Horizontal density scale: one label at each colour-class boundary."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._colors = []
        self._bounds = []
        # Tight to bar + labels only — no empty pad below (that inflated the
        # gap to the Invert / Step row).
        self.setMinimumHeight(38)
        self.setMaximumHeight(42)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip(
            L.html_tooltip(*t_parts("tip.density_scale_legend"))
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
        r = self.contentsRect().adjusted(4, 2, -4, -2)
        lab_h = 16
        gap = 2
        bar_h = 14
        if r.height() < bar_h + gap + lab_h:
            bar_h = max(10, r.height() - gap - lab_h)
        bar = QRect(r.x(), r.y(), r.width(), bar_h)
        n = len(self._colors)
        sw = bar.width() / float(max(n, 1))
        p.setPen(Qt.PenStyle.NoPen)
        for i, c in enumerate(self._colors):
            x0 = bar.x() + round(i * sw)
            x1 = bar.x() + round((i + 1) * sw)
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
            cx = bar.x() + round(i * sw)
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
    """Zoom / Export / Flip: black edge in light mode so they stay visible."""
    # Local button sheets must include QToolTip or tips become unreadable.
    if light:
        return (
            "QPushButton { background:#ffffff; border:1px solid #000000;"
            "  border-radius:4px; padding:0; }"
            "QPushButton:hover { background:#f0f0f0; }"
            "QPushButton:checked { background:#e8e0d6; border-color:#d97726; }"
            "QPushButton:disabled { background:#f5f5f5; border-color:#666666; }"
            + TOOLTIP_CSS
        )
    t = UI_THEME
    return (
        "QPushButton { background:%(btn)s; border:1px solid %(btn_border)s;"
        "  border-radius:4px; padding:0; }"
        "QPushButton:hover { background:%(btn_hover)s; }"
        "QPushButton:checked { background:%(accent)s; border-color:%(accent_border)s; }"
        "QPushButton:disabled { background:%(btn)s; border-color:%(btn_border)s; }"
        + TOOLTIP_CSS
    ) % t


def _local_metre_crs(name="ARSYs local"):
    """Back-compat shim — Flip / site CRS live in ``flip_view``."""
    return FV.local_metre_crs(name)


def _flip_derived_crs(src_crs, flip_h, flip_v, name="ARSYs flip"):
    """Back-compat shim — use ``flip_view.derived_crs`` / ``sync_pane``."""
    return FV.derived_crs(src_crs, flip_h, flip_v, name)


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
    return f"{name}.{ext}"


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
        self.setMinimumHeight(18)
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
        return max(0, min(1000, round(t)))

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
        xa = round(self._t_to_x(self._a))
        xb = round(self._t_to_x(self._b))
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
        self.v0 = QLineEdit()
        self.v1 = QLineEdit()
        for ed in (self.v0, self.v1):
            ed.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            ed.setFixedWidth(64)
            ed.setFixedHeight(20)
            ed.setPlaceholderText(t("ui.em_dash"))
            ed.setToolTip(
                L.html_tooltip(*t_parts("tip.filter_bound", axis=axis.upper()))
            )
        self.v0.editingFinished.connect(lambda: self._on_edit_finished(True))
        self.v1.editingFinished.connect(lambda: self._on_edit_finished(False))
        self.bar = DualRangeBar(self._changed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(self._axis_lab)
        row.addWidget(self.v0)
        row.addWidget(self.bar, 1)
        row.addWidget(self.v1)
        self.apply_theme()
        self.setToolTip(
            L.html_tooltip(*t_parts("tip.filter_range", axis=axis.upper()))
        )

    def apply_theme(self):
        ink = UI_THEME["ink"]
        btn = UI_THEME["btn"]
        border = UI_THEME["btn_border"]
        accent = UI_THEME["accent"]
        self.setStyleSheet(TOOLTIP_CSS)
        self._axis_lab.setStyleSheet(
            f"color:{ink};font-weight:700;font-size:9px;"
        )
        edit_css = (
            f"QLineEdit {{ background:{btn}; color:{ink};"
            f" border:1px solid {border}; border-radius:3px;"
            f" padding:0 3px; font-size:9px;"
            f" selection-background-color:{accent}; }}"
        )
        self.v0.setStyleSheet(edit_css)
        self.v1.setStyleSheet(edit_css)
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
        t0 = round((a - self._lo) / span * 1000.0)
        t1 = round((b - self._lo) / span * 1000.0)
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

    @staticmethod
    def _parse_metres(text):
        s = str(text or "").strip().lower().replace("m", "").strip()
        if not s:
            return None
        s = s.replace(",", ".")
        try:
            return float(s)
        except ValueError:
            return None

    def _on_edit_finished(self, is_lo):
        if self._block:
            return
        ed = self.v0 if is_lo else self.v1
        raw = self._parse_metres(ed.text())
        a, b = self.values()
        span = self._hi - self._lo
        if raw is None or span <= 0:
            self._sync_labels()
            return
        if is_lo:
            # Outside full data range → left handle back to start (_lo).
            if raw < self._lo or raw > self._hi:
                a = self._lo
            else:
                a = min(raw, b)
        else:
            # Outside full data range → right handle back to its start (_hi).
            if raw < self._lo or raw > self._hi:
                b = self._hi
            else:
                b = max(raw, a)
        self.set_values(a, b, notify=True)

    def _sync_labels(self):
        a, b = self.values()
        for ed, val in ((self.v0, a), (self.v1, b)):
            ed.blockSignals(True)
            ed.setText(f"{val:.3f}")
            ed.blockSignals(False)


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
        # Planar X/Y → whole excavation metres; section Z → ±Z_AXIS_PAD_M real.
        # Local Profile U/V must NOT be treated as Plan X/Y (would floor ±Wide/2
        # to −1…+1 m). Resolve axes from the dock before snapping.
        overlay = getattr(self, "_overlay", None)
        if overlay is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                h_axis = getattr(overlay, "h_axis", "x")
                v_axis = getattr(overlay, "v_axis", "y")
                wrap = self.parent()
                pane = wrap.parent() if wrap is not None else None
                if (
                    pane is not None
                    and getattr(pane, "pane_role", None) in ("long", "trans")
                    and hasattr(pane, "_find_dock")
                ):
                    dock = pane._find_dock()
                    if dock is not None and getattr(
                        dock, "_profile_engaged", False
                    ):
                        with suppress(
                            AttributeError, RuntimeError, TypeError, ValueError
                        ):
                            dock._sync_profile_section_axes()
                        if (
                            dock._profile_is_ready()
                            and P.normalize_projection(
                                getattr(
                                    dock,
                                    "_profile_projection",
                                    P.PROJECTION_LOCAL,
                                )
                            )
                            == P.PROJECTION_LOCAL
                        ):
                            h_axis = (
                                "u" if pane.pane_role == "long" else "v"
                            )
                            overlay.h_axis = h_axis
                            overlay.h_label = h_axis.upper()
                            pane.h_axis = h_axis
                            pane.h_label = h_axis.upper()
                        else:
                            h_axis = getattr(overlay, "h_axis", h_axis)
                zs = 1.0
                if hasattr(overlay, "z_stretch"):
                    zs = float(overlay.z_stretch() or 1.0)
                x0, x1, y0, y1 = snap_world_rect(
                    ext.xMinimum(),
                    ext.xMaximum(),
                    ext.yMinimum(),
                    ext.yMaximum(),
                    h_axis,
                    v_axis,
                    z_stretch=zs,
                    pad_z=True,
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
        icx, icy, w, h, _inner_w, _inner_h = self._axis_frame_px()
        try:
            mupp = float(self.mapUnitsPerPixel())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            mupp = 0.0
        if mupp <= 0:
            mupp = ext.width() / float(max(w, 1))
        new_mupp = mupp * factor
        # No view zoom ceiling/floor relative to Fit — only guard against
        # non-finite / zero map-units-per-pixel (float blow-ups).
        if not math.isfinite(new_mupp) or new_mupp <= 0:
            return
        new_mupp = max(1e-12, min(1e12, new_mupp))
        factor = new_mupp / mupp if mupp > 0 else factor
        xform = self.getCoordinateTransform()
        if xform is None:
            return
        anchor = xform.toMapCoordinates(round(icx), round(icy))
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
                now = xform2.toMapCoordinates(round(icx), round(icy))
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
        except (AttributeError, RuntimeError, TypeError, ValueError):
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
        # Section panes: optional short-axis pad for Hybrid letterboxing.
        # Axis ticks still use the tight _data_ext from the overlay.
        #
        # Local U/V: do **not** further inflate map H from Z aspect. The axis
        # frame is already whole metres (corridor nested inside); Z-driven
        # min_w would open empty "fake V" beyond that metric box.
        v_axis = getattr(overlay, "v_axis", None) if overlay is not None else None
        h_axis = getattr(overlay, "h_axis", None) if overlay is not None else None
        local_uv = str(h_axis or "").strip().lower() in ("u", "v")
        if (
            v_axis == "z"
            and not local_uv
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
        self.flip_h = False
        self.flip_v = False
        # True only when destination CRS actually mirrors (points stay visible).
        self._flip_crs_active = False
        self._flip_src_crs = QgsCoordinateReferenceSystem()
        self._flip_dest_crs = QgsCoordinateReferenceSystem()
        # flip_view state key / last key pushed to the canvas (never toWkt).
        self._flip_crs_cache_key = None
        self._flip_crs_applied_key = None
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
        # Flip H/V only on Plan (site X/Y); LONG/TRANS inherit — never flip Z.
        self._flip_wrap = QWidget()
        flip_row = QHBoxLayout(self._flip_wrap)
        flip_row.setContentsMargins(0, 0, 6, 0)
        flip_row.setSpacing(3)
        flip_sep = QFrame()
        flip_sep.setFrameShape(QFrame.Shape.VLine)
        flip_sep.setFixedWidth(2)
        flip_sep.setStyleSheet("color: rgba(128,128,128,0.45);")
        flip_row.addWidget(flip_sep)
        self.btn_flip_h = _icon_button(
            "flip_h.svg", t("tip.icon_flip_h"))
        self.btn_flip_h.setCheckable(True)
        self.btn_flip_h.setEnabled(False)
        self.btn_flip_h.toggled.connect(self._on_flip_h)
        flip_row.addWidget(self.btn_flip_h)
        self.btn_flip_v = _icon_button(
            "flip_v.svg", t("tip.icon_flip_v"))
        self.btn_flip_v.setCheckable(True)
        self.btn_flip_v.setEnabled(False)
        self.btn_flip_v.toggled.connect(self._on_flip_v)
        flip_row.addWidget(self.btn_flip_v)
        flip_sep2 = QFrame()
        flip_sep2.setFrameShape(QFrame.Shape.VLine)
        flip_sep2.setFixedWidth(2)
        flip_sep2.setStyleSheet("color: rgba(128,128,128,0.45);")
        flip_row.addWidget(flip_sep2)
        head.addWidget(self._flip_wrap, 0)
        self.btn_export = _icon_button(
            "export.svg", t("tip.icon_export"))
        self.btn_export.setEnabled(False)
        self.btn_export.clicked.connect(self.export_image)
        head.addWidget(self.btn_export)
        self.btn_fit = _icon_button(
            "fit.svg", t("tip.icon_fit"))
        self.btn_fit.setEnabled(False)
        self.btn_fit.clicked.connect(self._fit_view)
        head.addWidget(self.btn_fit)
        self.btn_zoom = _icon_button(
            "zoom.svg", t("tip.icon_zoom"))
        self.btn_zoom.setEnabled(False)
        self.btn_zoom.clicked.connect(self._emit_zoom)
        # Flip chrome only on the main Plan pane (not LONG/TRANS, not Zoom).
        if on_zoom is None or self.pane_role != "plan":
            self._flip_wrap.hide()
        if on_zoom is None:
            # Zoom window: title is on the OS window chrome only.
            self._title_lab.hide()
            self.btn_export.hide()
            self.btn_fit.hide()
            self.btn_zoom.hide()
        head.addWidget(self.btn_zoom)
        # Far/Near chip: inside the drawing area (bottom-left of the map),
        # not a separate chrome row under the canvas.
        self.lbl_lod_chip = QLabel("", self.wrap)
        self.lbl_lod_chip.setObjectName("arsysPaneLodChip")
        self.lbl_lod_chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_lod_chip.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, False
        )
        self.lbl_lod_chip.hide()
        self._lod_chip_mode = None
        box = QVBoxLayout(self)
        box.setContentsMargins(6, 4, 6, 6)
        box.setSpacing(2)
        if on_zoom is not None:
            box.addLayout(head)
        box.addWidget(self.wrap, 1)
        self._sync_overlay_flip()
        self.apply_theme()

    def set_lod_mode(self, mode, label=None):
        """Far/Near chip inside the drawing area (bottom-left)."""
        want = mode if mode in ("far", "near") else None
        text = str(label or "").strip() if want else ""
        lab = getattr(self, "lbl_lod_chip", None)
        if lab is None:
            return
        self._lod_chip_mode = want
        if want is None:
            lab.clear()
            lab.setToolTip("")
            lab.hide()
            return
        lab.setText(text or ("Near" if want == "near" else "Far"))
        tip_key = "tip.lod_near" if want == "near" else "tip.lod_far"
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            lab.setToolTip(L.html_tooltip(*t_parts(tip_key)))
        self._style_lod_chip()
        lab.show()
        self._place_lod_chip()

    def _place_lod_chip(self):
        """Pin chip to bottom-left of the drawing widget (axis-pad strip)."""
        lab = getattr(self, "lbl_lod_chip", None)
        wrap = getattr(self, "wrap", None)
        if lab is None or wrap is None or lab.isHidden():
            return
        lab.adjustSize()
        # Bottom-left of the wrap (below X ticks), not the map inner frame.
        margin = 6
        x = margin
        y = int(wrap.height() - lab.height() - margin)
        lab.move(max(0, x), max(0, y))
        lab.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_lod_chip()

    def _style_lod_chip(self):
        lab = getattr(self, "lbl_lod_chip", None)
        if lab is None:
            return
        ink = "#5c2e15"
        border = "#c45c26"
        fill = "#e8a06a"
        lab.setStyleSheet(
            "QLabel#arsysPaneLodChip {"
            f"  color:{ink}; background:{fill}; border:1px solid {border};"
            "  border-radius:8px; padding:0px 7px; font-weight:600;"
            "  font-size:10px; min-width:2.2em;"
            "}"
        )

    def apply_theme(self):
        t = UI_THEME
        light = t.get("name") == "light"
        ink = t.get("ink", "#1a1816" if light else "#fff5e6")
        self.canvas.setCanvasColor(QColor(t["canvas"]))
        self._title_lab.setStyleSheet(
            "color:{};font-size:11px;letter-spacing:0.04em;".format(t["muted"])
        )
        self.setStyleSheet("background:{}; {}".format(t["panel"], TOOLTIP_CSS))
        css = _pane_icon_btn_css(light)
        for btn in (
            getattr(self, "btn_flip_h", None),
            getattr(self, "btn_flip_v", None),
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
        self._style_lod_chip()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.overlay.update()
        self.canvas.refresh()

    def _sync_overlay_flip(self):
        FV.sync_overlay_flags(self)

    def data_to_map_xy(self, x, y):
        """Data / layer metres → canvas map metres (axis flip)."""
        return FV.data_to_map_xy(
            x,
            y,
            bool(self.flip_h),
            bool(self.flip_v),
            bool(getattr(self, "_flip_crs_active", False)),
        )

    def map_to_data_xy(self, x, y):
        """Canvas map metres → data / layer metres (axis flip is involutive)."""
        return FV.map_to_data_xy(
            x,
            y,
            bool(self.flip_h),
            bool(self.flip_v),
            bool(getattr(self, "_flip_crs_active", False)),
        )

    def data_to_map_rect(self, xmin, xmax, ymin, ymax):
        return FV.data_to_map_rect(
            xmin,
            xmax,
            ymin,
            ymax,
            bool(self.flip_h),
            bool(self.flip_v),
            bool(getattr(self, "_flip_crs_active", False)),
        )

    def _on_flip_h(self, checked):
        # Capture previous flags before overwrite — needed to unflip the
        # current canvas extent (flags are already new when the dock runs).
        # Do not invalidate here: that clears _flip_crs_active and would make
        # map→data use the wrong transform; the dock / _apply_axis_flip capture
        # first, then invalidate.
        prev_h, prev_v = bool(self.flip_h), bool(self.flip_v)
        self.flip_h = bool(checked)
        dock = self._find_dock()
        if dock is not None and self.pane_role == "plan":
            # Single dock-owned pipeline (flags → CRS → layers; keep zoom).
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                dock.on_plan_axis_flip_changed(prev_plan_flip=(prev_h, prev_v))
            return
        self._apply_axis_flip(refit=False, prev_flip=(prev_h, prev_v))

    def _on_flip_v(self, checked):
        prev_h, prev_v = bool(self.flip_h), bool(self.flip_v)
        self.flip_v = bool(checked)
        dock = self._find_dock()
        if dock is not None and self.pane_role == "plan":
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                dock.on_plan_axis_flip_changed(prev_plan_flip=(prev_h, prev_v))
            return
        self._apply_axis_flip(refit=False, prev_flip=(prev_h, prev_v))

    def set_axis_flip(self, flip_h=None, flip_v=None, apply=True):
        """Set flip flags (optionally without user toggle signals)."""
        if flip_h is not None:
            self.flip_h = bool(flip_h)
            btn = getattr(self, "btn_flip_h", None)
            if btn is not None:
                btn.blockSignals(True)
                btn.setChecked(self.flip_h)
                btn.blockSignals(False)
        if flip_v is not None:
            self.flip_v = bool(flip_v)
            btn = getattr(self, "btn_flip_v", None)
            if btn is not None:
                btn.blockSignals(True)
                btn.setChecked(self.flip_v)
                btn.blockSignals(False)
        if apply:
            self._apply_axis_flip(refit=True)

    def _apply_axis_flip(self, refit=False, prev_flip=None):
        """Local Flip refresh for a single pane (sections / fallback).

        Prefer ``ARSYSDock.on_plan_axis_flip_changed`` for Plan toggles — that
        path composes layers via the dock instead of ``canvas.layers()``.
        View capture/restore goes through ``flip_view`` (data ↔ map).
        """
        old_h, old_v, old_active = FV.pane_flip_flags(self)
        if prev_flip is not None:
            with suppress(TypeError, ValueError):
                old_h, old_v = bool(prev_flip[0]), bool(prev_flip[1])
        snap = FV.capture_view(
            self, flip_h=old_h, flip_v=old_v, active=old_active
        )
        FV.invalidate_pane(self)
        dock = self._find_dock()
        layers = []
        fit_from = None
        if dock is not None and hasattr(dock, "_pane_layers"):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                layers = list(dock._pane_layers(self) or [])
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                fit_from = dock._pane_fit_layers(self)
        if not layers:
            layers = list(self.canvas.layers() or [])
        # CRS must be resolved before overlay flip flags (needs _flip_crs_active).
        if layers or fit_from:
            self.show_layer(
                layers,
                adaptive=False,
                fit_from=fit_from if fit_from else None,
            )
            restored = FV.restore_view(self, snap)
            if (
                not restored
                and refit
                and dock is not None
                and dock._has_point_store()
            ):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    ext = dock._cloud_fit_extent_for_pane(self)
                    if ext is not None and not ext.isEmpty():
                        self.canvas.fit_data_extent(
                            self._fit_extent_for_canvas(ext)
                        )
                        self.canvas._user_view = False
        else:
            # Still build destination CRS from source so Flip state is live.
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                data_crs = None
                if dock is not None and getattr(dock, "source", None) is not None:
                    data_crs = dock.source.crs()
                FV.ensure_canvas_crs(self, data_crs=data_crs)
            self._sync_overlay_flip()
            self.canvas.refresh()
            self.overlay.update()
        if dock is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                dock._touch_state()

    def _destination_crs_for_layers(self, crs_layer):
        """Canvas destination CRS honouring Flip H/V (via ``flip_view``).

        Always derive from the excavation **data** CRS (``dock.source``), never
        from a Flip-baked count raster. State key (not ``toWkt``) owns identity.
        """
        dock = self._find_dock()
        data_crs = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if dock is not None and getattr(dock, "source", None) is not None:
                data_crs = dock.source.crs()
        resolved = FV.sync_pane(self, data_crs=data_crs, crs_layer=crs_layer)
        return resolved.dest_crs

    def _emit_zoom(self):
        if self._on_zoom:
            self._on_zoom(self)

    def _fit_view(self):
        """Re-frame to the current data extent (quick fit after zoom/pan)."""
        # Prefer filtered-cloud footprint (Profile corridor × live Stretch Z).
        # Never Fit LONG/TRANS to a sparse LOD marker bbox or stale baked Z.
        dock = self._find_dock()
        # Local U/V chrome before snap inside fit_data_extent.
        if dock is not None and getattr(dock, "_profile_engaged", False):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                dock._sync_profile_section_axes()
        from_canvas_ext = False
        ext = None
        if (
            dock is not None
            and dock._has_point_store()
            and hasattr(dock, "_cloud_fit_extent_for_pane")
        ):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ext = dock._cloud_fit_extent_for_pane(self)
        if ext is None or ext.isEmpty():
            ext = getattr(self.canvas, "_data_ext", None)
            if ext is not None and not ext.isEmpty():
                from_canvas_ext = True
        if ext is None or ext.isEmpty():
            fit_from = None
            if dock is not None and hasattr(dock, "_pane_fit_layers"):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    fit_from = dock._pane_fit_layers(self)
            srcs = fit_from if fit_from else (self.canvas.layers() or [])
            ext = L.padded_data_extent(srcs)
        if ext is None or ext.isEmpty():
            ext = L.union_extent(self.canvas.layers() or [])
        if (
            dock is not None
            and ext is not None
            and not ext.isEmpty()
            and hasattr(dock, "_union_rect_with_structures")
        ):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ext = dock._union_rect_with_structures(
                    self, ext, visible_only=True
                )
        if ext is not None and not ext.isEmpty():
            if not from_canvas_ext:
                ext = self._fit_extent_for_canvas(ext)
            self.canvas.fit_data_extent(ext)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self.overlay.update()
            # Restore far count raster immediately (debounce can leave near markers).
            if dock is not None and dock._has_point_store():
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    dock._refresh_cloud_lod_views(refresh_canvas=True)

    def export_image(self):
        if self.wrap.width() < 20 or self.wrap.height() < 20:
            MSG.plugin_notify(self, t("export.too_small"), level="warning", title=t("title.export"))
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
        axis_grid_on = True
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            axis_grid_on = bool(self.overlay._show_grid)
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
            axis_grid_on=axis_grid_on,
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
            MSG.plugin_notify(self, t("export.write_failed", path=path), level="error", title=t("title.export"))
            return
        win = self.window()
        iface = getattr(win, "iface", None)
        if iface is None and win is not None:
            iface = getattr(win.parent(), "iface", None) if win.parent() else None
        if iface is not None:
            MSG.plugin_notify(self, t("export.saved", name=os.path.basename(path)), level="success")

    def _export_world_rect(self):
        """World box of the labelled plot for paper.

        At Fit / overview (``_user_view`` False): hug the stored data footprint
        (true 1∶N), not the letterboxed canvas. After zoom/pan (Near from a
        large filter, or any user view): use the **visible** plot-frame
        extent so the export matches what the pane shows.
        """
        overlay = self.overlay
        canvas = self.canvas
        h_axis = getattr(overlay, "h_axis", "x") if overlay is not None else "x"
        v_axis = getattr(overlay, "v_axis", "y") if overlay is not None else "y"
        zs = 1.0
        if overlay is not None and hasattr(overlay, "z_stretch"):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                zs = float(overlay.z_stretch() or 1.0)

        def _snap(x0, x1, y0, y1):
            return snap_world_rect(
                x0, x1, y0, y1, h_axis, v_axis, z_stretch=zs, pad_z=False
            )

        # Zoomed / panned: exact visible labelled frame (no outward metre snap —
        # floor/ceil would pull in points that sit under the axis pads / outside
        # what the pane shows, especially on thin TRANS/LONG frames).
        user_view = bool(getattr(canvas, "_user_view", False))
        if user_view and overlay is not None:
            xform = canvas.getCoordinateTransform()
            if xform is not None:
                frame = overlay._plot_frame(
                    xform, overlay.width(), overlay.height()
                )
                if frame is not None and len(frame) >= 8:
                    return (
                        float(frame[4]),
                        float(frame[5]),
                        float(frame[6]),
                        float(frame[7]),
                    )

        data = overlay._data_rect() if overlay is not None else None
        if data is not None and not data.isEmpty():
            # _data_rect already includes the Z margin.
            return _snap(
                data.xMinimum(),
                data.xMaximum(),
                data.yMinimum(),
                data.yMaximum(),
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
            # for_paper: Black→one black "Refit"/"Structure" swatch.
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

        plot_w = max(1, round(E.mm_to_px(inner_w_mm, dpi)))
        plot_h = max(1, round(E.mm_to_px(inner_h_mm, dpi)))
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
            plot_w = max(1, round(E.mm_to_px(inner_w_mm, dpi)))
            plot_h = max(1, round(E.mm_to_px(inner_h_mm, dpi)))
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
        left = round(E.mm_to_px(left_mm, dpi))
        top = round(E.mm_to_px(top_mm, dpi))
        right = left + plot_w
        bottom = top + plot_h
        out_w = max(1, round(E.mm_to_px(paper_w_mm, dpi)))
        out_h = max(1, round(E.mm_to_px(paper_h_mm, dpi)))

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
        structure_paper_styled = False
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
                if (
                    getattr(dock, "structure_line_layer", None) is not None
                    or getattr(dock, "structure_area_layer", None) is not None
                ):
                    with suppress(
                        AttributeError, RuntimeError, TypeError, ValueError
                    ):
                        dock._apply_structure_style(refresh=False, for_paper=True)
                        structure_paper_styled = True
                # Size boxes keep the live Transparent setting on paper too.
                layers.extend(dock._pane_draw_layers(self))
                ref = dock._refit_layer_for_pane(self)
                # Structures under points (Z lives in geometry); refits on top.
                st_line, st_area = dock._structure_layers_for_pane(self)
                if st_line is not None and st_line.featureCount() > 0:
                    layers.append(st_line)
                if st_area is not None and st_area.featureCount() > 0:
                    layers.append(st_area)
                if ref is not None and ref.featureCount() > 0:
                    layers.insert(0, ref)
                if dock.density_on:
                    with _qgis_busy(t("busy.paper_density")):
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

            # Metre Axis grid: default OVER the map (matches screen). Export
            # option ``grid_down`` paints it under the drawing instead.
            # Axes chrome (frame / ticks / labels) is always after the map.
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
            grid_down = bool(opts.get("grid_down", False))
            # Refresh flip CRS state, then map extent into canvas/map space.
            crs_probe = None
            for lyr in layers:
                prop = str(lyr.customProperty("arsysplotqgis") or "")
                if prop.startswith(("refits", "structures", "size")):
                    continue
                crs_probe = lyr
                break
            if crs_probe is None and layers:
                crs_probe = layers[0]
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._destination_crs_for_layers(crs_probe)
            mx0, mx1, my0, my1 = self.data_to_map_rect(xmin, xmax, ymin, ymax)
            flip_h = bool(self.flip_h) and bool(
                getattr(self, "_flip_crs_active", False)
            )
            flip_v = bool(self.flip_v) and bool(
                getattr(self, "_flip_crs_active", False)
            )

            def _export_label(v, flip, base):
                lab = -float(v) if flip else float(v)
                if callable(base):
                    return base(lab)
                if abs(lab) >= 10.0:
                    return f"{lab:.0f}"
                return f"{lab:.2f}"

            exp_fmt_h = (
                (lambda v, _f=flip_h, _b=fmt_h: _export_label(v, _f, _b))
                if flip_h
                else fmt_h
            )
            exp_fmt_v = (
                (lambda v, _f=flip_v, _b=fmt_v: _export_label(v, _f, _b))
                if flip_v
                else fmt_v
            )

            def _paint_export_grid():
                if not show_grid:
                    return
                paint_paper_axes(
                    painter,
                    left,
                    top,
                    right,
                    bottom,
                    mx0,
                    mx1,
                    my0,
                    my1,
                    self.h_axis,
                    self.v_axis,
                    self.h_label,
                    self.v_label,
                    dpi,
                    z_stretch=z_stretch,
                    show_grid=True,
                    fmt_h=exp_fmt_h,
                    fmt_v=exp_fmt_v,
                    scale_n=scale_n,
                    z_step=z_step,
                    stage="grid",
                )

            if show_grid and grid_down:
                _paint_export_grid()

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
            # Transparent map clear so a grid painted under the layers
            # (``grid_down``) is not wiped by an opaque renderer fill.
            settings.setBackgroundColor(QColor(0, 0, 0, 0))
            settings.setExtent(QgsRectangle(mx0, my0, mx1, my1))
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                crs_layer = None
                for lyr in layers:
                    prop = str(lyr.customProperty("arsysplotqgis") or "")
                    if prop.startswith(("refits", "structures", "size")):
                        continue
                    crs_layer = lyr
                    break
                if crs_layer is None and layers:
                    crs_layer = layers[0]
                dest = self._destination_crs_for_layers(crs_layer)
                settings.setDestinationCrs(dest)
                settings.setTransformContext(
                    QgsProject.instance().transformContext()
                )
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
            except (AttributeError, RuntimeError, TypeError, ValueError):
                self.canvas.render(painter)
            painter.restore()

            # Default: grid over density / points / vectors (under chrome).
            if show_grid and not grid_down:
                _paint_export_grid()

            # Profile overlay (Plan band + A/B; LONG/TRANS top marks).
            # Screen draws these on the axes overlay — map export alone misses them.
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                if dock is not None and getattr(dock, "_profile_engaged", False):
                    ov = getattr(self, "overlay", None)
                    if self.pane_role == "plan":
                        pa = pb = None
                        poly = None
                        if ov is not None:
                            poly = getattr(ov, "_profile_poly", None)
                            pa = getattr(ov, "_profile_a", None)
                            pb = getattr(ov, "_profile_b", None)
                        # Zoom / stale overlay: rebuild from dock endpoints.
                        if pa is None:
                            pa = getattr(dock, "_profile_a", None)
                        if pb is None:
                            pb = getattr(dock, "_profile_b", None)
                        if (
                            (poly is None or len(poly) < 3)
                            and pa is not None
                            and pb is not None
                        ):
                            poly = P.corridor_polygon(
                                pa[0],
                                pa[1],
                                pb[0],
                                pb[1],
                                P.cm_to_m(
                                    getattr(dock, "_profile_wide_cm", 10.0)
                                ),
                            )
                        if poly or pa is not None or pb is not None:
                            poly_m = None
                            if poly:
                                poly_m = tuple(
                                    self.data_to_map_xy(p[0], p[1]) for p in poly
                                )
                            a_m = (
                                self.data_to_map_xy(pa[0], pa[1])
                                if pa is not None
                                else None
                            )
                            b_m = (
                                self.data_to_map_xy(pb[0], pb[1])
                                if pb is not None
                                else None
                            )
                            paint_paper_profile_corridor(
                                painter,
                                left,
                                top,
                                right,
                                bottom,
                                mx0,
                                mx1,
                                my0,
                                my1,
                                polygon_xy=poly_m,
                                a=a_m,
                                b=b_m,
                                dpi=dpi,
                            )
                    elif self.v_axis == "z":
                        # Always rebuild from dock A/B so Zoom / stale overlays
                        # still export the profile ends.
                        marks = None
                        a = getattr(dock, "_profile_a", None)
                        b = getattr(dock, "_profile_b", None)
                        if a is not None and b is not None:
                            long_m, trans_m = P.section_endpoint_marks(a, b)
                            role = str(
                                getattr(self, "pane_role", "") or ""
                            ).lower()
                            if role == "long":
                                marks = long_m
                            elif role == "trans":
                                marks = trans_m
                            else:
                                longp = getattr(dock, "longp", None)
                                if (
                                    longp is not None
                                    and self.h_axis
                                    == getattr(longp, "h_axis", None)
                                ):
                                    marks = long_m
                                else:
                                    marks = trans_m
                        if not marks and ov is not None:
                            marks = getattr(ov, "_profile_section_marks", None)
                        if marks:
                            marks_m = [
                                (self.data_to_map_xy(float(h), 0.0)[0], lab)
                                for h, lab in marks
                            ]
                            paint_paper_profile_section_marks(
                                painter,
                                left,
                                top,
                                right,
                                bottom,
                                mx0,
                                mx1,
                                my0,
                                my1,
                                marks=marks_m,
                                dpi=dpi,
                            )

            bar_info = paint_paper_axes(
                painter,
                left,
                top,
                right,
                bottom,
                mx0,
                mx1,
                my0,
                my1,
                self.h_axis,
                self.v_axis,
                self.h_label,
                self.v_label,
                dpi,
                z_stretch=z_stretch,
                show_grid=False,
                fmt_h=exp_fmt_h,
                fmt_v=exp_fmt_v,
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
                    f"1∶{int(scale_n)}",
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
                foot = (
                    f"Made by ArcheSystem — ARSYSplotQGIS · {view} · "
                    f"{paper} {orient} · 1∶{int(scale_n)}"
                )
                if n_pts:
                    foot += f" · {n_pts} pts"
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
                if structure_paper_styled:
                    with suppress(
                        AttributeError, RuntimeError, TypeError, ValueError
                    ):
                        dock._apply_structure_style(refresh=True, for_paper=False)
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
            gen.setTitle(opts.get("title") or self.title or "ARSYSplotQGIS")
        painter = QPainter(gen)
        try:
            self._paint_export(painter, layout, opts)
        finally:
            painter.end()
        return os.path.isfile(path) and os.path.getsize(path) > 0

    def _fit_extent_for_canvas(self, ext):
        """Data-space extent → canvas extent when Flip H/V CRS is active."""
        return FV.fit_extent_for_canvas(
            ext,
            bool(self.flip_h),
            bool(self.flip_v),
            bool(getattr(self, "_flip_crs_active", False)),
        )

    def show_layer(self, layer, adaptive=False, fit_from=None):
        if isinstance(layer, (list, tuple)):
            layers = [lyr for lyr in layer if lyr is not None]
        else:
            layers = [layer] if layer is not None else []
        if fit_from is None:
            fit_srcs = None
        elif isinstance(fit_from, (list, tuple)):
            fit_srcs = [lyr for lyr in fit_from if lyr is not None]
        else:
            fit_srcs = [fit_from] if fit_from is not None else None
        # Density grid + Draw None parks KDE → empty stack; keep Zoom/Fit
        # alive from the excavation footprint (fit_from).
        enabled = bool(layers) or bool(fit_srcs)
        if hasattr(self, "btn_zoom"):
            self.btn_zoom.setEnabled(enabled)
        if hasattr(self, "btn_fit"):
            self.btn_fit.setEnabled(enabled)
        if hasattr(self, "btn_export"):
            self.btn_export.setEnabled(enabled)
        if self.pane_role == "plan" and self._on_zoom is not None:
            for btn in (
                getattr(self, "btn_flip_h", None),
                getattr(self, "btn_flip_v", None),
            ):
                if btn is not None:
                    btn.setEnabled(enabled)
        if not layers:
            self.canvas.setLayers([])
            if enabled and (adaptive or self.canvas.extent().isEmpty()):
                ext = L.padded_data_extent(fit_srcs or [])
                if ext is None or ext.isEmpty():
                    ext = L.union_extent(fit_srcs or [])
                dock = self._find_dock()
                if dock is not None and ext is not None:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        ext = dock._expand_section_extent_for_profile(self, ext)
                if ext is not None and not ext.isEmpty():
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        crs_layer = fit_srcs[0]
                        dock = self._find_dock()
                        data_crs = None
                        if dock is not None and getattr(dock, "source", None):
                            data_crs = dock.source.crs()
                        FV.ensure_canvas_crs(
                            self, data_crs=data_crs, crs_layer=crs_layer
                        )
                    self._sync_overlay_flip()
                    self.canvas.fit_data_extent(self._fit_extent_for_canvas(ext))
            else:
                self._sync_overlay_flip()
            self.canvas.refresh()
            self.overlay.update()
            return
        # Destination CRS must follow excavation points/vectors — never
        # refits overlays (paint-order can put them first).
        crs_layer = None
        for lyr in layers:
            prop = str(lyr.customProperty("arsysplotqgis") or "")
            if prop.startswith(("refits", "structures", "size")):
                continue
            crs_layer = lyr
            break
        if crs_layer is None:
            crs_layer = layers[0]
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            dock = self._find_dock()
            data_crs = None
            if dock is not None and getattr(dock, "source", None) is not None:
                data_crs = dock.source.crs()
            # flip_view owns identity via state key (never toWkt/authid).
            FV.ensure_canvas_crs(self, data_crs=data_crs, crs_layer=crs_layer)
        self._sync_overlay_flip()
        self.canvas.setLayers(list(layers))
        did_fit = False
        if adaptive or self.canvas.extent().isEmpty():
            dock = self._find_dock()
            if dock is not None and getattr(dock, "_profile_engaged", False):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    dock._sync_profile_section_axes()
            ext = None
            # Profile Local/Hybrid: prefer corridor cloud span over layer bbox
            # (vectors / Size can inflate V far beyond Wide).
            if (
                dock is not None
                and self.pane_role in ("long", "trans")
                and dock._has_point_store()
                and hasattr(dock, "_cloud_fit_extent_for_pane")
            ):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    ext = dock._cloud_fit_extent_for_pane(self)
            if ext is None or ext.isEmpty():
                srcs = fit_srcs if fit_srcs else layers
                ext = L.padded_data_extent(srcs)
                if ext is None or ext.isEmpty():
                    ext = L.union_extent(layers)
                if dock is not None and ext is not None:
                    with suppress(
                        AttributeError, RuntimeError, TypeError, ValueError
                    ):
                        ext = dock._expand_section_extent_for_profile(self, ext)
            if (
                dock is not None
                and ext is not None
                and not ext.isEmpty()
                and hasattr(dock, "_union_rect_with_structures")
            ):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    ext = dock._union_rect_with_structures(
                        self, ext, visible_only=True
                    )
            if ext is not None and not ext.isEmpty():
                self.canvas.fit_data_extent(self._fit_extent_for_canvas(ext))
                did_fit = True
        self.canvas.refresh()
        # refresh() can mark _user_view via extentsChanged — keep overview
        # after a programmatic Fit so cloud LOD does not enter false "near".
        if did_fit or adaptive:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self.canvas._user_view = False
        self.overlay.update()


class ZoomWindow(QMainWindow):
    def __init__(self, pane, layer, parent=None):
        super().__init__(parent)
        self._force_close = False
        self._layer = layer
        self._dock = parent
        self._group_btns = {}
        self._syncing = False
        self.setWindowTitle(f"ARSYSplotQGIS · Zoom · {pane.title}")
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.resize(1100, 800)
        self.setMinimumSize(560, 480)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self._lbl_size_title = QLabel(t("ui.point_size"))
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
            L.html_tooltip(*t_parts("tip.size_3"))
        )
        self.sld_size.valueChanged.connect(self._on_size)
        bar.addWidget(self.sld_size, 1)
        self.lbl_size = QLabel(t("ui.mm_fmt", v=2.20))
        self.lbl_size.setMinimumWidth(52)
        bar.addWidget(self.lbl_size)
        self._lbl_model = QLabel(t("ui.model"))
        bar.addWidget(self._lbl_model)
        self.cmb_point_shape = QComboBox()
        for sid, label in L.MARKER_SHAPES:
            self.cmb_point_shape.addItem(label, sid)
        self.cmb_point_shape.setMinimumWidth(100)
        self.cmb_point_shape.setMaximumWidth(160)
        self.cmb_point_shape.setToolTip(
            L.html_tooltip(*t_parts("tip.point_shape_2"))
        )
        self.cmb_point_shape.currentIndexChanged.connect(self._on_shape)
        bar.addWidget(self.cmb_point_shape)
        bar.addStretch(1)
        # Cursor XYZ (this Zoom canvas only) — centred in the free bar space.
        self.lbl_coords = QLabel(t("ui.coordinates_empty"))
        self.lbl_coords.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_coords.setMinimumWidth(220)
        self.lbl_coords.setToolTip(
            L.html_tooltip(*t_parts("tip.coords"))
        )
        bar.addWidget(self.lbl_coords, 1)
        bar.addStretch(1)
        self.btn_measure = _icon_button(
            "measure.svg", t("tip.icon_measure"))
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
        # Same order as main panes: Export, then Fit (then Close).
        self.btn_export = _icon_button(
            "export.svg", t("tip.icon_export"))
        self.btn_export.clicked.connect(lambda: self.pane.export_image())
        bar.addWidget(self.btn_export)
        self.btn_fit = _icon_button(
            "fit.svg", t("tip.icon_fit"))
        self.btn_fit.clicked.connect(self._fit)
        bar.addWidget(self.btn_fit)
        self.btn_close = _icon_button(
            "close.svg", t("tip.icon_close"))
        self.btn_close.clicked.connect(self.close)
        bar.addWidget(self.btn_close)
        self._measure_on = False

        self.pane = PlotPane(
            pane.title, pane.h_axis, pane.v_axis, pane.h_label, pane.v_label
        )
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.pane.pane_role = getattr(pane, "pane_role", None)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.pane.set_axis_flip(
                flip_h=bool(getattr(pane, "flip_h", False)),
                flip_v=bool(getattr(pane, "flip_v", False)),
                apply=False,
            )
            self.pane._sync_overlay_flip()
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
        self._source_pane = pane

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
        self.chk_group_all = ToggleSwitch(t("ui.all"))
        self.chk_group_all.setChecked(False)
        self.chk_group_all.setToolTip(
            L.html_tooltip(*t_parts("tip.group_all"))
        )
        self.chk_group_all.toggled.connect(self._on_group_all_toggled)
        self.chk_group_none = ToggleSwitch(t("ui.none"))
        self.chk_group_none.setChecked(False)
        self.chk_group_none.setToolTip(
            L.html_tooltip(*t_parts("tip.group_none"))
        )
        self.chk_group_none.toggled.connect(self._on_group_none_toggled)
        chip_bar.addWidget(self.chk_group_all)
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
        self.btn_zoom_refits_all = QPushButton(t("ui.all_short"))
        self.btn_zoom_refits_none = QPushButton(t("ui.none"))
        self.btn_zoom_refits_all.setToolTip(
            L.html_tooltip(*t_parts("tip.refits_all"))
        )
        self.btn_zoom_refits_none.setToolTip(
            L.html_tooltip(*t_parts("tip.refits_none"))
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
            "QMainWindow {{ background:{bg}; }}"
            "QWidget {{ background:{bg}; color:{ink}; }}".format(**t) + TOOLTIP_CSS
        )
        for lab in (
            getattr(self, "_lbl_size_title", None),
            getattr(self, "lbl_size", None),
            getattr(self, "_lbl_model", None),
        ):
            if lab is not None:
                lab.setStyleSheet(f"color:{ink};")
        lab_c = getattr(self, "lbl_coords", None)
        if lab_c is not None:
            muted = t.get("muted") or ink
            lab_c.setStyleSheet(
                f"color:{muted}; font-family:monospace; font-size:11px;"
            )
        css = _pane_icon_btn_css(light)
        for btn in (
            getattr(self, "btn_measure", None),
            getattr(self, "btn_export", None),
            getattr(self, "btn_fit", None),
            getattr(self, "btn_close", None),
        ):
            if btn is None:
                continue
            btn.setStyleSheet(css)
            name = getattr(btn, "_arsys_icon", None)
            if name:
                btn.setIcon(_themed_icon(name, ink, 14))
        for sw in (
            getattr(self, "chk_group_all", None),
            getattr(self, "chk_group_none", None),
        ):
            if sw is not None:
                sw.update()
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
                slider = round(float(size) * 100.0)
                slider = max(0, min(1000, slider))
                self.sld_size.blockSignals(True)
                self.sld_size.setValue(slider)
                self.sld_size.blockSignals(False)
                self.lbl_size.setText(f"{float(size):.2f} mm")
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
            self._sync_group_all_none_switches()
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
                tip = f"{val} · {sh}"
            btn.setToolTip(L.html_tooltip(tip))
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            color = colors.get(val, QColor("#888"))
            hexcol = css_hex(color)
            btn.setStyleSheet(
                f"QPushButton {{ background:{hexcol}; color:#fff; text-align:center;"
                f"  font-size:10px; padding:1px 6px; border-radius:3px;"
                f"  min-height:16px; max-height:18px; }}"
                f"QPushButton:checked {{ background:{hexcol}; }}"
                f"QPushButton:!checked {{ background:#5a554e; color:#c8c2b8; }}"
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
            btn.setToolTip(L.html_tooltip(t("tip.refit_chip", label=label, rid=rid)))
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            color = colors.get(str(rid), QColor("#888"))
            hexcol = css_hex(color)
            btn.setStyleSheet(
                f"QPushButton {{ background:{hexcol}; color:#fff; text-align:center;"
                f"  font-size:10px; padding:1px 6px; border-radius:3px;"
                f"  min-height:16px; max-height:18px; }}"
                f"QPushButton:checked {{ background:{hexcol}; }}"
                f"QPushButton:!checked {{ background:#5a554e; color:#c8c2b8; }}"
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

    def _on_group_all_toggled(self, on):
        """Delegate to the dock (ALL On = every group; Off = hide all)."""
        if self._syncing:
            return
        dock = self._dock
        if dock is None:
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            dock._on_group_all_toggled(on)

    def _on_group_none_toggled(self, on):
        """Delegate to the dock so None On/Off can stash and restore chips."""
        if self._syncing:
            return
        dock = self._dock
        if dock is None:
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            dock._on_group_none_toggled(on)

    def _sync_group_all_none_switches(self):
        """Mirror dock ALL / None switch state onto this Zoom strip."""
        dock = self._dock
        btns = getattr(dock, "_group_btns", None) if dock is not None else None
        active = getattr(dock, "active_groups", None) or set() if dock else set()
        if not btns:
            all_on = False
            none_on = False
        else:
            all_on = len(active) == len(btns)
            none_on = len(active) == 0
        for chk, want in (
            (getattr(self, "chk_group_all", None), all_on),
            (getattr(self, "chk_group_none", None), none_on),
        ):
            if chk is None:
                continue
            chk.blockSignals(True)
            chk.setChecked(want)
            chk.blockSignals(False)

    def _sync_group_none_switch(self):
        """Compat alias — keep Zoom sync in one place."""
        self._sync_group_all_none_switches()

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

    def reload(self, layer, source_canvas=None, fit_from=None):
        self._layer = layer
        # fit_from keeps Zoom alive when the display stack is empty
        # (Density grid + Draw None) without injecting point layers.
        self.pane.show_layer(layer, adaptive=False, fit_from=fit_from)
        if source_canvas is not None:
            QTimer.singleShot(60, lambda sc=source_canvas: self._clone_view(sc))
        elif not layer and fit_from:
            self.pane.show_layer([], adaptive=True, fit_from=fit_from)

    def _clone_view(self, source_canvas):
        try:
            ext = source_canvas.extent()
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return
        if ext is None or ext.isEmpty():
            if self._layer:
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
        dock = getattr(self, "_dock", None)
        if dock is None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                dock = self.pane._find_dock()
        # Cloud: one path — force far layers then fit in *destination* CRS.
        if dock is not None and dock._has_point_store():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                dock._sync_cloud_zoom_window(
                    self, preserve_extent=False, force_far=True
                )
            return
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


class FindResultsWindow(QMainWindow):
    """Full-column table of current Find hits (holistic view of the match set)."""

    def __init__(self, dock, parent=None):
        super().__init__(parent)
        self._dock = dock
        self._force_close = False
        self.setWindowTitle(t("title.find_table"))
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.resize(900, 480)
        body = QWidget()
        self.setCentralWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("font-size:11px;")
        lay.addWidget(self.lbl_status)
        self.table = QTableWidget(0, 0)
        self.table.setObjectName("arsysFindResultsTable")
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionsMovable(True)
        self.table.horizontalHeader().setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setWordWrap(False)
        self.table.cellClicked.connect(self._on_cell)
        lay.addWidget(self.table, 1)
        self.apply_theme()

    def apply_theme(self):
        tui = UI_THEME
        pal = _theme_palette()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.setPalette(pal)
            self.table.setPalette(pal)
            self.table.setAutoFillBackground(True)
            vp = self.table.viewport()
            if vp is not None:
                vp.setPalette(pal)
                vp.setAutoFillBackground(True)
            hdr = self.table.horizontalHeader()
            if hdr is not None:
                hdr.setPalette(pal)
                hdr.setAutoFillBackground(True)
        self.setStyleSheet(
            "QMainWindow {{ background:{bg}; color:{ink}; }}"
            "QLabel {{ color:{ink}; background:transparent; }}"
            "QTableWidget#arsysFindResultsTable {{"
            "  background:{btn}; color:{ink};"
            "  alternate-background-color:{panel};"
            "  border:1px solid {btn_border};"
            "  selection-background-color:{accent}; selection-color:#fff8ee;"
            "  font-size:11px; gridline-color:{btn_border};"
            "}}"
            "QTableWidget#arsysFindResultsTable::item {{"
            "  padding:2px 6px; color:{ink};"
            "}}"
            "QTableWidget#arsysFindResultsTable::item:selected {{"
            "  background:{accent}; color:#fff8ee;"
            "}}"
            "QHeaderView::section {{"
            "  background:{panel}; color:{ink};"
            "  border:none; border-right:1px solid {btn_border};"
            "  border-bottom:1px solid {btn_border};"
            "  padding:4px 6px; font-size:10px; font-weight:600;"
            "}}".format(**tui)
        )

    def load_hits(self, columns, rows):
        """``rows`` = list of ``(fid, xyz, attrs)``; ``columns`` = field names."""
        tbl = self.table
        cols = list(columns or [])
        sorting = tbl.isSortingEnabled()
        tbl.setSortingEnabled(False)
        tbl.blockSignals(True)
        tbl.setRowCount(0)
        tbl.setColumnCount(len(cols))
        tbl.setHorizontalHeaderLabels(cols)
        for r, payload in enumerate(rows or []):
            fid, xyz, attrs = payload
            tbl.insertRow(r)
            for c, key in enumerate(cols):
                raw = (attrs or {}).get(key)
                payload = (fid, xyz, attrs) if c == 0 else None
                tbl.setItem(r, c, _make_find_table_item(raw, payload=payload))
        tbl.blockSignals(False)
        tbl.setSortingEnabled(sorting)
        n = len(rows or [])
        plural = "" if n == 1 else "s"
        self.lbl_status.setText(
            t("ui.find_table_status", n=n, plural=plural)
        )
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            tbl.resizeColumnsToContents()
            # Cap extreme widths so many columns stay usable.
            hdr = tbl.horizontalHeader()
            if hdr is not None:
                for i in range(tbl.columnCount()):
                    if hdr.sectionSize(i) > 220:
                        hdr.resizeSection(i, 220)

    def _on_cell(self, row, _col):
        item = self.table.item(row, 0)
        if item is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        dock = getattr(self, "_dock", None)
        if not data or dock is None:
            return
        fid, xyz, attrs = data
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            # Holistic browse: ring only — do not pan/zoom the three panes.
            dock._select_find_hit(
                fid, xyz, attrs, show_tab=False, ensure_view=False
            )

    def closeEvent(self, event):
        if self._force_close:
            event.accept()
            return
        event.ignore()
        self.hide()


class ARSYSDock(QMainWindow):
    def __init__(self, iface):
        super().__init__(iface.mainWindow())
        self.iface = iface
        start_lang = "en"
        with suppress(Exception):
            st0 = SStore.load_state() or {}
            ui0 = st0.get("ui") if isinstance(st0, dict) else None
            if isinstance(ui0, dict) and ui0.get("lang"):
                start_lang = str(ui0.get("lang") or "en")
        with suppress(Exception):
            load_ui_strings(start_lang)
        self.source = None
        self._source_point_total = 0
        self._point_cloud = None  # PC.PointCloudStore when loaded
        self._cloud_mask = None
        self._cloud_plan_layer = None  # LOD PointZ for Plan (store display path)
        self._cloud_lod_n = 0
        self._cloud_agg = {}  # plan/long/trans → QgsRasterLayer (full-mask count)
        self._cloud_agg_paths = {}
        # Flip-baked count rasters (display only) — see flip_view.FlipRasterCache.
        self._cloud_agg_flip = FV.FlipRasterCache()
        self._cloud_near = {"plan": False, "long": False, "trans": False}
        self._cloud_dens_input = {}  # plan/long/trans → full-mask Point layer for KDE
        self._source_backend = None  # original project layer (lean attach)
        self._import_mapping_lean = None  # mapping to rebuild full table for To QGIS
        self._cloud_lod_timer = QTimer(self)
        self._cloud_lod_timer.setSingleShot(True)
        self._cloud_lod_timer.timeout.connect(self._on_cloud_lod_timer)
        self._cloud_zoom_pending = set()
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
        self.structure_line_layer = None
        self.structure_area_layer = None
        self.long_structure_layer = None
        self.trans_structure_layer = None
        self._structure_records = []
        self._structure_path = ""
        self._structure_visible = set()
        self._structure_colors = {}  # chip paint colours from last style pass
        self._structure_style_seed = {}  # file seeds {str(id): sparse style}
        self._structure_style_overrides = {}  # session overrides
        self._structure_inspect_id = None  # Edit selector / chip selection
        self._structure_btns = {}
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
        # Bumped on each apply/Reset so a nested pass (processEvents in Density /
        # busy cursor) cannot finish with stale XYZ and re-stick the filter.
        self._filter_epoch = 0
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
        self._z_stretch_applied = 1.0  # last stretch baked into section map units
        self._z_stretch_busy = False
        self._z_stretch_pending = False
        self._z_stretch_timer = QTimer(self)
        self._z_stretch_timer.setSingleShot(True)
        self._z_stretch_timer.timeout.connect(
            lambda: self._run_section_stretch_pipeline("timer")
        )
        self.cross_hover_on = False
        self._measure_on = False
        self._measure_pane = None  # PlotPane locked after first click
        self.point_info = False
        self.point_info_large = False
        self._hover_xyz = None  # (x, y, z) real metres of highlighted record
        self._hover_fid = None
        self._hover_attrs = None  # last hit attrs (kept briefly for Large info refresh)
        self._hover_kind = None  # 'point' | 'refit' | 'structure' | None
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
        # Green Find ring on panes: auto-clear after a short TTL (fiche stays).
        self._selection_mark_ttl_ms = 15_000
        self._selection_mark_timer = QTimer(self)
        self._selection_mark_timer.setSingleShot(True)
        self._selection_mark_timer.timeout.connect(self._on_selection_mark_timeout)
        self._find_timer = QTimer(self)
        self._find_timer.setSingleShot(True)
        self._find_timer.timeout.connect(self._run_find)
        self.arrow_size = L.ARROW_MM_DEFAULT
        self.vector_fixed = False
        self.vector_len_cm = L.VECTOR_LEN_CM_DEFAULT
        self.density_on = False
        self.density_mode = "both"
        self.density_fill = "bands"
        self._dens_step_syncing = False
        self._dens_count_peak = 0.0
        # Exclusive view switch: idle | density | profile | refits
        # Draw (display_mode) is always global. Density may temporarily hide
        # symbols via _density_quiet (render override — not a second Draw).
        self._view_mode = "idle"
        self._density_auto_none_pending = True
        self._density_quiet = False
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
        # Section H: local U/V (default) or hybrid site X/Y.
        self._profile_projection = P.PROJECTION_LOCAL
        # One-shot: Fit LONG/TRANS to the corridor after A/B/Wide/mode changes.
        self._profile_refit_pending = False
        # One-shot: Fit LONG/TRANS back to the site frame after leaving Profile.
        self._sections_site_refit_pending = False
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
        # Resources message line: notices auto-clear (short lifetime).
        self._resources_notice_timer = QTimer(self)
        self._resources_notice_timer.setSingleShot(True)
        self._resources_notice_timer.timeout.connect(self._on_resources_notice_timeout)
        self._resources_notice_ttl_ms = 10_000
        self._resources_notice_queue_max = 8
        self._resources_notice_tick = QTimer(self)
        self._resources_notice_tick.setInterval(250)
        self._resources_notice_tick.timeout.connect(self._update_resources_countdown)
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

        self.setWindowTitle(t("title.plugin"))
        self.setObjectName("ARSYSplotQGISWindow")
        self.setWindowIcon(QIcon(os.path.join(ICONS_DIR, "ArcheIcon.png")))
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.resize(1280, 840)
        self.setMinimumSize(720, 520)

        self._root = QWidget()
        split = QSplitter(Qt.Orientation.Horizontal)
        self._split = split
        split.addWidget(self._make_side())
        split.addWidget(self._make_stage())
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([356, 900])
        layout = QVBoxLayout(self._root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(split)
        self.setCentralWidget(self._root)
        self._apply_ui_theme()
        self._restore_startup_prefs()
        self._update_last_button()
        self._update_gpkg_buttons()
        self._connect_cloud_lod_extents()

    def _connect_cloud_lod_extents(self):
        """Pan/zoom may flip cloud far↔near (markers vs count raster)."""
        for pane in (
            getattr(self, "plan", None),
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            canvas = getattr(pane, "canvas", None) if pane is not None else None
            if canvas is None:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                canvas.extentsChanged.connect(self._schedule_cloud_lod_views)

    def _schedule_cloud_lod_views(self):
        if not self._has_point_store():
            return
        t = getattr(self, "_cloud_lod_timer", None)
        if t is None:
            return
        t.start(120)

    def _wire_cloud_zoom_extents(self, win):
        """Zoom window has its own far/near — do not share main-pane LOD fills."""
        if win is None:
            return
        canvas = getattr(getattr(win, "pane", None), "canvas", None)
        if canvas is None:
            return
        if getattr(win, "_cloud_ext_wired", False):
            return

        def _on_ext(_win=win):
            if not self._has_point_store():
                return
            # Debounce per window via the shared timer + pending set.
            pending = getattr(self, "_cloud_zoom_pending", None)
            if pending is None:
                pending = set()
                self._cloud_zoom_pending = pending
            pending.add(id(_win))
            t = getattr(self, "_cloud_lod_timer", None)
            if t is not None:
                t.start(120)

        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            canvas.extentsChanged.connect(_on_ext)
            win._cloud_ext_wired = True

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
        QTimer.singleShot(0, self._fit_side_for_option_tabs)
        if self.source:
            QTimer.singleShot(0, self._refresh_canvases)

    def show_help(self, fragment=None):
        """In-app help modal (bundled index.html). Optional HTML id to open at."""
        from .help_dialog import show_help_dialog

        show_help_dialog(self, fragment=fragment)

    def _fill_lang_combo(self, select=None):
        """Populate language combo from ``msg/*.json``."""
        cmb = getattr(self, "cmb_lang", None)
        if cmb is None:
            return
        want = str(select or current_lang() or "en")
        cmb.blockSignals(True)
        cmb.clear()
        for code, label in available_languages():
            # Compact: code in the list; full label in item tooltip.
            cmb.addItem(code, code)
            idx = cmb.count() - 1
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                cmb.setItemData(idx, label, Qt.ItemDataRole.ToolTipRole)
        idx = cmb.findData(want)
        if idx < 0:
            idx = cmb.findData("en")
        if idx >= 0:
            cmb.setCurrentIndex(idx)
        cmb.blockSignals(False)

    def _on_lang_changed(self, *_args):
        if getattr(self, "_restoring_state", False):
            return
        code = self._combo_data(getattr(self, "cmb_lang", None))
        code = str(code or "").strip() or "en"
        if code == current_lang():
            return
        with suppress(Exception):
            load_ui_strings(code)
        self._retranslate_ui()
        self._touch_state()

    def _retranslate_ui(self):
        """Refresh visible chrome / Options / Resources from the active catalog."""
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.setWindowTitle(t("title.plugin"))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._title_lab.setText(t("title.plugin_html"))
        cmb = getattr(self, "cmb_lang", None)
        if cmb is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                cmb.setToolTip(L.html_tooltip(*t_parts("tip.language")))
                cmb.setAccessibleName(t("ui.language"))
                self._fill_lang_combo(select=current_lang())
        for widget, key, tip_key in (
            (getattr(self, "chk_dark", None), "ui.dark", "tip.dark"),
            (getattr(self, "chk_group_all", None), "ui.all", "tip.group_all"),
            (getattr(self, "chk_group_none", None), "ui.none", "tip.group_none"),
            (getattr(self, "btn_style", None), "ui.load_colours", "tip.style"),
            (getattr(self, "btn_style_clear", None), "ui.clear", "tip.style_clear"),
            (getattr(self, "btn_draw_points", None), "ui.points", "tip.draw_points"),
            (getattr(self, "btn_draw_vectors", None), "ui.vectors", "tip.draw_vectors"),
            (getattr(self, "btn_draw_both", None), "ui.both", "tip.draw_both"),
            (getattr(self, "btn_draw_none", None), "ui.none", "tip.draw_none"),
            (getattr(self, "btn_reset", None), "ui.reset", "tip.reset"),
            (getattr(self, "btn_help", None), "ui.help", "tip.help"),
            (getattr(self, "btn_res_to_qgis", None), "ui.to_qgis_layer", "tip.res_to_qgis"),
            (getattr(self, "btn_3d", None), "ui.open_3d", "tip.3d"),
            (getattr(self, "chk_full_fidelity", None), None, "tip.full_fidelity"),
            (getattr(self, "btn_redraw", None), "ui.redraw", "tip.redraw"),
            (getattr(self, "btn_file_info", None), "ui.file_info", "tip.file_info"),
            (getattr(self, "btn_find_view_table", None), "ui.view_table", "tip.view_table"),
            (getattr(self, "btn_profile_new", None), "ui.new_profile", "tip.profile_new"),
            (getattr(self, "btn_refits_load", None), "ui.load_ellipsis", "tip.refits_load"),
            (getattr(self, "chk_refits_on", None), "ui.on", "tip.refits_on"),
            (getattr(self, "btn_refits_all", None), "ui.all_short", "tip.refits_all"),
            (getattr(self, "btn_refits_none", None), "ui.none", "tip.refits_none"),
            (getattr(self, "btn_structures_load", None), "ui.load_ellipsis", "tip.structures_load"),
            (getattr(self, "btn_structures_save", None), "ui.save_styles_ellipsis", "tip.structures_save_styles"),
            (getattr(self, "chk_structures_on", None), "ui.on", "tip.structures_on"),
            (getattr(self, "btn_structures_all", None), "ui.all_short", "tip.structures_all"),
            (getattr(self, "btn_structures_none", None), "ui.none", "tip.structures_none"),
            (getattr(self, "chk_structure_black", None), "ui.black", "tip.structure_black"),
            (getattr(self, "cmb_structure_edit", None), None, "tip.structure_edit"),
            (getattr(self, "btn_structure_inspect_reset", None), "ui.reset", "tip.structure_inspect_reset"),
            (getattr(self, "chk_structure_inspect_fill", None), "ui.fill", "tip.structure_inspect_fill"),
            (getattr(self, "btn_measure", None), "ui.measure", "tip.measure"),
            (getattr(self, "lbl_coords_res", None), None, "tip.coords_box"),
            (getattr(self, "btn_recalc_angles", None), "ui.recalculate", "tip.recalc_angles"),
            (getattr(self, "chk_z_stretch", None), "ui.on", "tip.z_stretch_2"),
            (getattr(self, "btn_z_stretch_reset", None), "ui.reset", "tip.z_stretch_reset"),
            (
                getattr(self, "chk_profile_local", None),
                "ui.profile_projection_local",
                "tip.profile_projection",
            ),
            (getattr(self, "chk_cross_hover", None), "ui.on", "tip.cross_hover"),
            (getattr(self, "chk_point_info", None), "ui.point_info", "tip.point_info"),
            (getattr(self, "chk_point_info_large", None), "ui.large_info", "tip.point_info_large"),
            (getattr(self, "chk_size", None), "ui.size", "tip.size"),
            (getattr(self, "chk_size_transparent", None), "ui.transparent", "tip.size_transparent"),
            (getattr(self, "chk_vector_fixed", None), "ui.fixed", "tip.vector_fixed"),
            # Adaptive / Axis / Archeo: label is external; track-only switch.
            (getattr(self, "chk_adaptive", None), None, "tip.adaptive"),
            (getattr(self, "chk_axis_grid", None), None, "tip.axis_grid"),
            (getattr(self, "chk_square_grid", None), None, "tip.square_grid"),
        ):
            if widget is None:
                continue
            if key:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    widget.setText(t(key))
                    if widget is getattr(self, "chk_structure_inspect_fill", None):
                        widget.setMinimumWidth(widget.sizeHint().width())
            if tip_key:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    widget.setToolTip(L.html_tooltip(*t_parts(tip_key)))
        for box, key in (
            (getattr(self, "_group_box", None), "ui.group"),
            (getattr(self, "_options_box", None), "ui.options"),
            (getattr(self, "_filter_box", None), "ui.filter"),
            (getattr(self, "_stretch_box", None), "ui.stretch_z"),
            (getattr(self, "_profile_proj_box", None), "ui.profile_projection"),
            (getattr(self, "_hover_box", None), "ui.cross_view"),
            (getattr(self, "_measure_box", None), "ui.measure"),
            (getattr(self, "_angles_box", None), "ui.orientation"),
            (getattr(self, "_qgis_box", None), "ui.to_qgis"),
            (getattr(self, "_dens_scale_box", None), "ui.density_scale"),
            (getattr(self, "_density_grid_box", None), "ui.density_grid"),
            (getattr(self, "_profile_export_box", None), "ui.profile_export"),
            (getattr(self, "_refit_select_box", None), "ui.select"),
            (getattr(self, "_structure_select_box", None), "ui.select"),
            (getattr(self, "_structure_inspect_box", None), "ui.edit"),
        ):
            if box is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    box.setTitle(t(key))
        for lab, key in (
            (getattr(self, "_lab_load", None), "ui.load_data"),
            (getattr(self, "_field_lab", None), "ui.field"),
            (getattr(self, "_filters_lab", None), "ui.resources"),
            (getattr(self, "lbl_refits_file", None), "ui.no_refits"),
            (getattr(self, "lbl_structures_file", None), "ui.no_structures"),
        ):
            if lab is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    # Keep dynamic file name on refits label when a file is loaded.
                    if lab is getattr(self, "lbl_refits_file", None) or lab is getattr(
                        self, "lbl_structures_file", None
                    ):
                        tip = lab.toolTip()
                        if tip:
                            continue
                    lab.setText(t(key))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._sync_density_grid_sample_warn()
        # Options tabs (stable ids).
        tabs = getattr(self, "opt_tabs", None)
        if tabs is not None:
            for i in range(tabs.count()):
                tid = self._opt_tab_id(i)
                if tid:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        tabs.setTabText(i, t(f"tab.{tid}"))
        self._fit_side_for_option_tabs()
        # Pane titles (LONG/TRANS may use profile axis labels).
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if getattr(self, "plan", None) is not None:
                self.plan._title_lab.setText(t("ui.plan_title"))
                self.plan.title = t("ui.plan_title")
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._apply_profile_visuals(sections=True)
        # Source icon tooltips.
        for btn, tip_key in (
            (getattr(self, "btn_import", None), "tip.icon_import"),
            (getattr(self, "btn_sample", None), "tip.icon_sample"),
            (getattr(self, "btn_last", None), "tip.icon_last"),
            (getattr(self, "btn_use", None), "tip.icon_layer"),
            (getattr(self, "btn_write_gpkg", None), "tip.icon_write_gpkg"),
            (getattr(self, "btn_read_gpkg", None), "tip.icon_read_gpkg"),
        ):
            if btn is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    btn.setToolTip(L.html_tooltip(t(tip_key)))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._update_last_button()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._update_gpkg_buttons()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._set_lod_mode_pill(getattr(self, "_lod_mode", None))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._apply_ui_theme()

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
            "lang": str(
                self._combo_data(getattr(self, "cmb_lang", None))
                or current_lang()
                or "en"
            ),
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
            "profile_projection": P.normalize_projection(
                getattr(self, "_profile_projection", P.PROJECTION_LOCAL)
            ),
            "cross_hover": bool(
                getattr(self, "chk_cross_hover", None)
                and self.chk_cross_hover.isChecked()
            ),
            "find_or": bool(
                getattr(self, "chk_find_or", None) and self.chk_find_or.isChecked()
            ),
            "dens_mode": str(getattr(self, "density_mode", "both") or "both"),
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
            "dens_step": float(
                getattr(self, "spn_dens_step", None).value()
                if getattr(self, "spn_dens_step", None) is not None
                else 0.1
            ),
            "dens_labels": bool(
                getattr(self, "chk_dens_labels", None)
                and self.chk_dens_labels.isChecked()
            ),
            "dens_invert": bool(
                getattr(self, "chk_dens_invert", None)
                and self.chk_dens_invert.isChecked()
            ),
            "dens_count_units": bool(
                getattr(self, "chk_dens_count_units", None)
                and self.chk_dens_count_units.isChecked()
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
            "dens_grid": bool(
                getattr(self, "chk_dens_grid", None)
                and self.chk_dens_grid.isChecked()
            ),
            "dens_grid_m": float(
                getattr(self, "spn_dens_grid", None).value()
                if getattr(self, "spn_dens_grid", None) is not None
                else 0.5
            ),
            "dens_grid_metric": self._combo_data(
                getattr(self, "cmb_dens_grid_metric", None)
            ),
            "dens_grid_values": bool(
                getattr(self, "chk_dens_grid_values", None)
                and self.chk_dens_grid_values.isChecked()
            ),
            "dens_grid_user_size": bool(
                getattr(self, "_dens_grid_user_size", False)
            ),
            "density_on": bool(getattr(self, "density_on", False)),
            "opt_tab": (
                self._opt_tab_id()
                if getattr(self, "opt_tabs", None) is not None
                else ""
            ),
            "profile_wide_cm": float(
                getattr(self, "spn_profile_wide", None).value()
                if getattr(self, "spn_profile_wide", None) is not None
                else getattr(self, "_profile_wide_cm", 10.0)
            ),
            # Site X/Y from Plan only; LONG/TRANS derive (Z never flips).
            "plan_flip_h": bool(
                getattr(getattr(self, "plan", None), "flip_h", False)
            ),
            "plan_flip_v": bool(
                getattr(getattr(self, "plan", None), "flip_v", False)
            ),
        }
        none_on = bool(
            getattr(self, "chk_group_none", None) and self.chk_group_none.isChecked()
        )
        before_none = [
            str(v) for v in (getattr(self, "_group_before_none", None) or [])
        ]
        # Never persist None On with an empty stash — Last would restore a blank
        # Plan with nothing to bring back when None turns Off.
        if none_on and not before_none:
            before_none = sorted(
                str(v) for v in (getattr(self, "_group_btns", None) or {})
            )
            if not before_none:
                none_on = False
        groups = {
            "field": str(getattr(self, "group_field", "") or ""),
            "active": sorted(str(v) for v in (getattr(self, "active_groups", None) or [])),
            "none": none_on,
            "before_none": sorted(before_none),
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
        structures = {
            "path": str(getattr(self, "_structure_path", "") or ""),
            "visible": sorted(
                str(v) for v in (getattr(self, "_structure_visible", None) or [])
            ),
            "on": bool(
                getattr(self, "chk_structures_on", None)
                and self.chk_structures_on.isChecked()
            ),
            "black": bool(
                getattr(self, "chk_structure_black", None)
                and self.chk_structure_black.isChecked()
            ),
            "line": self._combo_data(getattr(self, "cmb_structure_line", None)),
            "width": float(
                getattr(self, "spn_structure_width", None).value()
                if getattr(self, "spn_structure_width", None) is not None
                else ST.WIDTH_MM_DEFAULT
            ),
            "fill": float(
                getattr(self, "spn_structure_fill", None).value()
                if getattr(self, "spn_structure_fill", None) is not None
                else ST.FILL_OPACITY_DEFAULT
            ),
            # Session overrides only (file seeds reload from the .structures path).
            "styles": dict(getattr(self, "_structure_style_overrides", None) or {}),
        }
        return {
            "source": src,
            "style_path": style_path,
            "refits": refits,
            "structures": structures,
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
                L.html_tooltip(*t_parts("tip.last_ok"), path)
            )
        else:
            btn.setToolTip(
                L.html_tooltip(*t_parts("tip.last_missing"))
            )

    def _fit_side_for_option_tabs(self):
        """Open the left column wide enough for General…Structures."""
        if not self.isVisible():
            return
        split = getattr(self, "_split", None)
        side = getattr(self, "_side", None)
        tabs = getattr(self, "opt_tabs", None)
        if split is None or side is None or tabs is None:
            return
        bar = tabs.tabBar()
        if bar is None or bar.count() <= 0 or bar.width() <= 0:
            return
        last = bar.tabRect(bar.count() - 1)
        if not last.isValid():
            return
        overflow = int(last.right()) + 1 - int(bar.width())
        if overflow <= 0:
            fitted = int(side.width() or 0)
            if fitted > side.minimumWidth():
                side.setMinimumWidth(min(fitted, side.maximumWidth()))
            return
        need = int(side.width() or 0) + overflow + 4
        if need > side.maximumWidth():
            side.setMaximumWidth(need)
        if side.minimumWidth() < need:
            side.setMinimumWidth(need)
        sizes = split.sizes()
        total = sum(sizes) if sizes else 0
        if total <= 0:
            total = max(int(self.width() or 0), need + 400)
        stage = max(1, total - need)
        split.setSizes([need, stage])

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

        lang = str(ui.get("lang") or "").strip()
        if lang:
            cmb = getattr(self, "cmb_lang", None)
            if cmb is not None:
                cmb.blockSignals(True)
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._fill_lang_combo(select=lang)
                cmb.blockSignals(False)
            if lang != current_lang():
                with suppress(Exception):
                    load_ui_strings(lang)
                    self._retranslate_ui()

        if ui.get("point_size") is not None and getattr(self, "sld_size", None):
            try:
                ps = max(0.0, min(10.0, float(ui["point_size"])))
            except (TypeError, ValueError):
                ps = 2.2
            self.point_size = ps
            self.sld_size.blockSignals(True)
            self.sld_size.setValue(max(0, min(1000, round(ps * 100.0))))
            self.sld_size.blockSignals(False)
            self.lbl_size.setText(f"{ps:.2f} mm")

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
                self.lbl_arrow.setText(t("ui.mm_fmt", v=self.arrow_size))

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

        proj = P.normalize_projection(ui.get("profile_projection", P.PROJECTION_LOCAL))
        self._profile_projection = proj
        self._set_switch("chk_profile_local", proj == P.PROJECTION_LOCAL)

        self._set_switch("chk_cross_hover", ui.get("cross_hover", False))
        self.cross_hover_on = bool(ui.get("cross_hover", False))
        self._set_switch("chk_find_or", ui.get("find_or", False))

        dens_mode = str(ui.get("dens_mode") or "both")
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
                self.lbl_dens_width.setText(
                    t("ui.mm_fmt", v=self.sld_dens_width.value() / 100.0)
                )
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
            ("spn_dens_step", "dens_step"),
            ("spn_dens_min", "dens_min"),
            ("spn_dens_max", "dens_max"),
            ("spn_profile_wide", "profile_wide_cm"),
        ):
            spn = getattr(self, attr, None)
            if spn is None or ui.get(key) is None:
                continue
            with suppress(TypeError, ValueError):
                spn.blockSignals(True)
                if attr == "spn_dens_levels":
                    spn.setValue(int(ui[key]))
                else:
                    spn.setValue(float(ui[key]))
                spn.blockSignals(False)
        if getattr(self, "spn_profile_wide", None) is not None:
            self._profile_wide_cm = float(self.spn_profile_wide.value())
        self._set_switch("chk_dens_labels", ui.get("dens_labels", False))
        self._set_switch("chk_dens_invert", ui.get("dens_invert", False))
        self._set_switch("chk_dens_count_units", ui.get("dens_count_units", False))
        self._dens_params_user = bool(ui.get("dens_params_user", False))
        self._dens_stretch_user = bool(ui.get("dens_stretch_user", False))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._configure_density_domain_spins()
            self._sync_step_from_levels()

        # Density grid chrome (applied; rebuild waits until Density is engaged).
        if getattr(self, "spn_dens_grid", None) is not None and ui.get("dens_grid_m") is not None:
            with suppress(TypeError, ValueError):
                self.spn_dens_grid.blockSignals(True)
                self.spn_dens_grid.setValue(float(ui["dens_grid_m"]))
                self.spn_dens_grid.blockSignals(False)
        self._set_combo_data(
            getattr(self, "cmb_dens_grid_metric", None), ui.get("dens_grid_metric")
        )
        self._dens_grid_user_size = bool(ui.get("dens_grid_user_size", False))
        grid_chk = getattr(self, "chk_dens_grid", None)
        if grid_chk is not None:
            want_grid = bool(ui.get("dens_grid", False))
            grid_chk.blockSignals(True)
            grid_chk.setChecked(want_grid)
            grid_chk.blockSignals(False)
        vals_chk = getattr(self, "chk_dens_grid_values", None)
        if vals_chk is not None:
            want_vals = bool(ui.get("dens_grid_values", False))
            if ui.get("dens_grid") and "dens_grid_values" not in ui:
                want_vals = True
            vals_chk.blockSignals(True)
            vals_chk.setChecked(want_vals and bool(ui.get("dens_grid", False)))
            vals_chk.blockSignals(False)

        # Permanent Flip X/Y from Plan only; LONG/TRANS inherit (no Z flip).
        plan = getattr(self, "plan", None)
        if plan is not None and hasattr(plan, "set_axis_flip"):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                plan.set_axis_flip(
                    flip_h=bool(ui.get("plan_flip_h", False)),
                    flip_v=bool(ui.get("plan_flip_v", False)),
                    apply=bool(with_data),
                )
            if with_data:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._propagate_plan_axis_flip()
            else:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._propagate_plan_axis_flip(apply=False)

        if with_data:
            self._set_switch("chk_size", ui.get("size", False))
            self._set_switch("chk_size_transparent", ui.get("size_transparent", False))
            self._sync_size_transparent_enabled()
            mode = str(ui.get("draw_mode") or "points")
            if mode in ("points", "vectors", "both", "none"):
                was_density = bool(
                    getattr(self, "density_on", False)
                    or getattr(self, "_view_mode", None) == "density"
                )
                self._select_draw_mode(mode)
                self._user_picked_draw = bool(ui.get("user_picked_draw", True))
                # Keep Density symbol-hide if Density is already engaged
                # (Last can restore Draw after _engage_density_mode).
                # Otherwise re-arm so the next Density open still hides.
                if was_density:
                    self._density_quiet = True
                    self._density_auto_none_pending = False
                else:
                    self._density_quiet = False
                    self._density_auto_none_pending = True

    def _load_style_path(self, path, announce=True):
        if not path or not os.path.isfile(path):
            return False
        try:
            book = SF.load_style_file(path)
        except (OSError, UnicodeError, ValueError, TypeError) as exc:
            if announce:
                self.notify(str(exc), level="error", title=t("title.style"))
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
            self.notify(msg, level="info")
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
                stash = {str(v) for v in before}
                active = groups.get("active")
                active_set = (
                    {str(v) for v in active} if isinstance(active, list) else set()
                )
                if groups.get("none"):
                    # Prefer explicit stash; else chips that were active.
                    if not stash and active_set:
                        stash = set(active_set)
                    if stash:
                        self._group_before_none = stash
                        self._apply_group_visibility(set())
                    else:
                        # Corrupt None On with empty stash → heal: show all
                        # (otherwise Last looks like “nothing loaded”).
                        self._set_all_groups(True)
                elif active_set:
                    self._group_before_none = None
                    self._apply_group_visibility(active_set)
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
                        visible={str(v) for v in vis} if isinstance(vis, list) else None,
                        announce=False,
                    )
                self._set_switch("chk_refits_on", ref.get("on", True))
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._on_refit_style_changed()

            st = session.get("structures") or {}
            if isinstance(st, dict):
                self._set_combo_data(
                    getattr(self, "cmb_structure_line", None), st.get("line")
                )
                for attr, key in (
                    ("spn_structure_width", "width"),
                    ("spn_structure_fill", "fill"),
                ):
                    spn = getattr(self, attr, None)
                    if spn is not None and st.get(key) is not None:
                        with suppress(TypeError, ValueError):
                            spn.blockSignals(True)
                            spn.setValue(float(st[key]))
                            spn.blockSignals(False)
                self._set_switch("chk_structure_black", st.get("black", False))
                spath = str(st.get("path") or "")
                saved_styles = st.get("styles") if isinstance(st.get("styles"), dict) else {}
                if spath and os.path.isfile(spath):
                    svis = st.get("visible")
                    self._load_structures_from_path(
                        spath,
                        visible=(
                            {int(float(v)) for v in svis}
                            if isinstance(svis, list)
                            else None
                        ),
                        announce=False,
                        style_overrides=saved_styles,
                    )
                self._set_switch("chk_structures_on", st.get("on", True))
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._on_structure_style_changed()

            # Structures may have widened the XYZ bars; re-apply saved spans
            # against the expanded site bounds.
            self._apply_filter_spans(session.get("filter_span"))

            # Size / grids that need enabled widgets after attach.
            if isinstance(ui, dict):
                if (
                    ui.get("size")
                    and getattr(self, "chk_size", None) is not None
                    and self.chk_size.isEnabled()
                ):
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
            # Drop deferred filter passes scheduled during group/style restore
            # so they cannot fire mid-KDE via processEvents in _qgis_busy.
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._filter_timer.stop()
            if bool(ui.get("adaptive")) if isinstance(ui, dict) else False:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._on_adaptive_toggled(True)

            # Re-open Density / Options tab from the saved session (mask ready).
            if isinstance(ui, dict):
                opt_tab = str(ui.get("opt_tab") or "")
                want_density = bool(ui.get("density_on")) or opt_tab in (
                    "density", "Density",
                )
                tabs = getattr(self, "opt_tabs", None)
                # Already on Density (no saved opt_tab) → still engage once here.
                if not want_density and tabs is not None:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        if self._opt_tab_id() == "density":
                            want_density = True
                if tabs is not None and opt_tab:
                    i = self._find_opt_tab_index(opt_tab)
                    if i >= 0 and tabs.currentIndex() != i:
                        # Density/Profile/Refits engage via currentChanged.
                        tabs.setCurrentIndex(i)
                if want_density and self.source is not None:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        if (
                            getattr(self, "_view_mode", None) != "density"
                            or not getattr(self, "density_on", False)
                        ):
                            self._set_view_mode("density", rebuild_density=True)
                    if (
                        getattr(self, "chk_dens_grid", None) is not None
                        and self.chk_dens_grid.isChecked()
                    ):
                        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                            self._sync_density_show_buttons()
                            self._sync_density_export_box()
                            self._rebuild_density_grid()
                            self._refresh_canvases()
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
            self.notify(t("last.none"), level="info", title=t("title.last"))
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
            self.notify(t("last.mapping_incomplete"), level="warning", title=t("title.last"))
            return
        label = os.path.basename(path)
        sheet = mapping.get("sheet") or ""
        if sheet:
            label = f"{label} · {sheet}"
        self._session_restore = dict(state)
        try:
            with _qgis_busy(t("busy.loading_last")):
                layer, skipped, cloud = importer.build_pointz_layer(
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
                self._attach_source(layer, label, cloud=cloud)
                if cloud is not None:
                    self._import_mapping_lean = dict(mapping)
        except (AttributeError, RuntimeError, TypeError, ValueError, OSError) as exc:
            self._session_restore = None
            self.notify(str(exc), level="error", title=t("title.last"))
            return
        session = self._session_restore
        self._session_restore = None
        self._apply_session_after_attach(session)
        extra = f" ({skipped} rows skipped)" if skipped else ""
        n_pts = int(
            getattr(self, "_source_point_total", 0) or layer.featureCount() or 0
        )
        self.notify(t("last.loaded", n=fmt_int(n_pts), extra=extra), level="success")
        self._save_plugin_state()

    def _update_gpkg_buttons(self):
        """Enable Write when a point source is loaded."""
        btn = getattr(self, "btn_write_gpkg", None)
        if btn is None:
            return
        ok = bool(
            getattr(self, "source", None) is not None
            and self.source.isValid()
            and int(getattr(self, "_source_point_total", 0) or 0) > 0
        )
        if not ok and getattr(self, "_point_cloud", None) is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ok = int(getattr(self._point_cloud, "n", 0) or 0) > 0
        btn.setEnabled(bool(ok))

    def write_workspace_gpkg(self):
        """Save points + session (+ overlays) to a workspace GeoPackage."""
        if self.source is None or not self.source.isValid():
            self.notify(t("gpkg.need_data"), level="warning", title=t("title.gpkg"))
            return
        path, _filt = QFileDialog.getSaveFileName(
            self,
            t("title.gpkg"),
            "",
            t("gpkg.filter"),
        )
        if not path:
            return
        if not str(path).lower().endswith(".gpkg"):
            path = path + ".gpkg"
        try:
            with _qgis_busy(t("busy.writing_gpkg")):
                points = self._materialize_source_for_publish()
                session = self._collect_plugin_state()
                refits_text = ""
                if getattr(self, "_refit_records", None):
                    refits_text = WG.refits_text_from_records(self._refit_records)
                    if not refits_text:
                        rpath = str(getattr(self, "_refit_path", "") or "")
                        if rpath and os.path.isfile(rpath):
                            with suppress(OSError, UnicodeDecodeError), open(
                                rpath, "r", encoding="utf-8"
                            ) as fh:
                                refits_text = fh.read()
                structures_text = ""
                if getattr(self, "_structure_records", None):
                    styles = dict(
                        getattr(self, "_structure_style_overrides", None) or {}
                    )
                    structures_text = WG.structures_text_from_records(
                        self._structure_records, styles=styles
                    )
                    if not structures_text:
                        spath = str(getattr(self, "_structure_path", "") or "")
                        if spath and os.path.isfile(spath):
                            with suppress(OSError, UnicodeDecodeError), open(
                                spath, "r", encoding="utf-8"
                            ) as fh:
                                structures_text = fh.read()
                WG.write_workspace_gpkg(
                    path,
                    points,
                    session=session,
                    refits_text=refits_text,
                    structures_text=structures_text,
                )
                n_pts = int(
                    getattr(self, "_source_point_total", 0)
                    or points.featureCount()
                    or 0
                )
        except (
            WG.WorkspaceGpkgError,
            AttributeError,
            RuntimeError,
            TypeError,
            ValueError,
            OSError,
        ) as exc:
            self.notify(str(exc), level="error", title=t("title.gpkg"))
            return
        self.notify(
            t("gpkg.written", n=fmt_int(n_pts)),
            level="success",
            title=t("title.gpkg"),
        )

    def _attach_workspace_gpkg_points(self, points_src, path, session=None):
        """Attach GPKG points. Large tables use a lean shell plus PointCloudStore.

        The OGR ``points`` layer stays as ``_source_backend`` for Find, reindex,
        and To QGIS / Write GPKG materialize.
        """
        label = os.path.basename(path)
        n_est = 0
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            n_est = int(points_src.featureCount() or 0)
        session = session if isinstance(session, dict) else {}
        if PC.wants_lean_load(n_est):
            groups = session.get("groups") if isinstance(session.get("groups"), dict) else {}
            gfield = str((groups or {}).get("field") or "").strip()
            if not gfield:
                gfield = L.guess_group_field(points_src)
            cloud = PC.PointCloudStore.from_layer(points_src, gfield)
            if cloud is None or int(getattr(cloud, "n", 0) or 0) < 1:
                raise ValueError(t("layer.no_plottable"))
            shell = L.make_lean_source_shell(
                points_src, extent=cloud.extent(), name=label
            )
            L.keep_private(shell)
            shell.setCustomProperty("arsysplotqgis_file", path)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                points_src.setCustomProperty("arsysplotqgis", "gpkg_backend")
                points_src.setCustomProperty("arsysplotqgis_file", path)
            self._attach_source(
                shell, label, cloud=cloud, backend=points_src
            )
            return shell, 0
        clone, skipped = L.clone_as_private_source(points_src, name=label)
        L.keep_private(clone)
        clone.setCustomProperty("arsysplotqgis_file", path)
        self._attach_source(clone, label)
        return clone, skipped

    def read_workspace_gpkg(self):
        """Load a workspace GeoPackage written by Write GPKG."""
        path, _filt = QFileDialog.getOpenFileName(
            self,
            t("title.gpkg"),
            "",
            t("gpkg.filter"),
        )
        if not path:
            return
        temps = []
        skipped = 0
        attached = None
        try:
            with _qgis_busy(t("busy.reading_gpkg")):
                points_src, session, extras = WG.read_workspace_gpkg(path)
                session, temps = WG.prepare_session_overlays(session, extras)
                self._session_restore = dict(session) if session else {}
                attached, skipped = self._attach_workspace_gpkg_points(
                    points_src, path, session
                )
                session = self._session_restore
                self._session_restore = None
                if session:
                    self._apply_session_after_attach(session)
        except (
            WG.WorkspaceGpkgError,
            AttributeError,
            RuntimeError,
            TypeError,
            ValueError,
            OSError,
        ) as exc:
            self._session_restore = None
            self.notify(str(exc), level="error", title=t("title.gpkg"))
            return
        finally:
            for tmp in temps:
                with suppress(OSError):
                    if tmp and os.path.isfile(tmp):
                        os.unlink(tmp)
        extra = f" ({skipped} rows skipped)" if skipped else ""
        n_pts = int(getattr(self, "_source_point_total", 0) or 0)
        if not n_pts and attached is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                n_pts = int(attached.featureCount() or 0)
        self.notify(
            t("gpkg.loaded", n=fmt_int(n_pts), extra=extra),
            level="success",
            title=t("title.gpkg"),
        )
        self._update_gpkg_buttons()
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
            "QGroupBox#arsysDensScaleBox {"
            "  margin-top:8px; border-radius:4px; padding-top:0px; }"
            "QGroupBox#arsysDensScaleBox::title {"
            "  left:6px; padding:0 3px; }"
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
                # C locale on spins: decimal point is always '.' (ca/es would
                # treat typed "10.5" as thousands). Display counts use
                # fmt_int → QLocale.system() instead.
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    widget.setLocale(QLocale.c())
                if widget.objectName() == "arsysClipSpin":
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        widget.setStyleSheet(_clip_spin_css())
                        _fit_clip_spin_width(widget)
                    continue
                if widget.objectName() == "arsysStepSpin":
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        widget.setStyleSheet(
                            _clip_spin_css()
                            .replace("arsysClipSpin", "arsysStepSpin")
                            .replace("min-height:24px", "min-height:20px")
                        )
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
                "#arsysLoadDataLabel {{ color:{}; background:transparent; border:none;"
                "  padding:0; margin:0; }}".format(UI_THEME["ink"])
            )
        if getattr(self, "lbl_profile_status", None) is not None:
            self.lbl_profile_status.setStyleSheet(
                "color:{};".format(UI_THEME.get("muted", "#8a8178"))
            )
        if getattr(self, "lbl_refits_file", None) is not None:
            self.lbl_refits_file.setStyleSheet(
                "color:{};".format(UI_THEME.get("muted", "#8a8178"))
            )
        if getattr(self, "lbl_structures_file", None) is not None:
            self.lbl_structures_file.setStyleSheet(
                "color:{};".format(UI_THEME.get("muted", "#8a8178"))
            )
        self._style_lod_mode_pill()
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
            getattr(self, "btn_write_gpkg", None),
            getattr(self, "btn_read_gpkg", None),
            getattr(self, "btn_style", None),
            getattr(self, "btn_style_clear", None),
            getattr(self, "btn_refits_load", None),
            getattr(self, "btn_refits_all", None),
            getattr(self, "btn_refits_none", None),
            getattr(self, "btn_structures_load", None),
            getattr(self, "btn_structures_save", None),
            getattr(self, "btn_structures_all", None),
            getattr(self, "btn_structures_none", None),
            getattr(self, "btn_profile_new", None),
            getattr(self, "btn_reset", None),
            getattr(self, "btn_redraw", None),
            getattr(self, "btn_file_info", None),
            getattr(self, "btn_3d", None),
        ):
            if btn is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    btn.setStyleSheet(css)
                name = getattr(btn, "_arsys_icon", None)
                if name:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        sz = btn.iconSize().width() or 18
                        btn.setIcon(_themed_icon(name, ink, sz))
        # Resources mosaic cell — 9px density (not the side-panel compact 10px).
        res_css = resources_btn_css()
        for btn in (
            getattr(self, "_btn_filter_reset", None),
            getattr(self, "btn_dens_grid_csv", None),
            getattr(self, "btn_profile_csv", None),
            getattr(self, "btn_z_stretch_reset", None),
            getattr(self, "btn_measure", None),
            getattr(self, "btn_recalc_angles", None),
        ):
            if btn is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    btn.setStyleSheet(res_css)
                name = getattr(btn, "_arsys_icon", None)
                if name:
                    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                        sz = btn.iconSize().width() or 12
                        btn.setIcon(_themed_icon(name, ink, sz))
        # Menu-button + popup (Resources → To QGIS) need their own chrome.
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._style_resources_qgis_menu()
        for pane in (
            getattr(self, "plan", None),
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            if pane is not None:
                pane.apply_theme()
        if getattr(self, "_filters_panel", None) is not None:
            t = UI_THEME
            panel_css = "background:{}; {}".format(t["panel"], TOOLTIP_CSS)
            self._filters_panel.setStyleSheet(panel_css)
            cell = getattr(self, "_resources_cell", None)
            if cell is not None:
                cell.setStyleSheet(resources_cell_css())
            foot = getattr(self, "_resources_footer", None)
            if foot is not None:
                foot.setStyleSheet(
                    "background:{}; font-size:9px;".format(t["panel"])
                )
            self._filters_lab.setStyleSheet(
                "color:{};font-size:11px;letter-spacing:0.04em;".format(t["muted"])
            )
            self._style_coord_labels()
            self._style_resources_status()
            self._style_resources_qgis_menu()
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._fit_resources_footer_height()
        if getattr(self, "_dens_scale", None) is not None:
            self._dens_scale.setStyleSheet(TOOLTIP_CSS)
            self._dens_scale.update()
        ink = UI_THEME.get("ink", "#fff5e6")
        for lab in (
            getattr(self, "lbl_dens_c0", None),
            getattr(self, "lbl_dens_c1", None),
            getattr(self, "lbl_dens_step", None),
        ):
            if lab is not None:
                lab.setStyleSheet(f"color:{ink}; font-size:9px;")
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
            getattr(self, "chk_group_all", None),
            getattr(self, "chk_group_none", None),
            getattr(self, "chk_adaptive", None),
            getattr(self, "chk_full_fidelity", None),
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
            getattr(self, "chk_structures_on", None),
            getattr(self, "chk_structure_black", None),
        ):
            if sw is not None:
                sw.update()
        if getattr(self, "_point_info_card", None) is not None:
            _kind = getattr(self, "_hover_kind", None)
            if _kind == "refit":
                self._point_info_card.apply_theme("refit")
            elif _kind == "structure":
                self._point_info_card.apply_theme("structure")
            else:
                self._point_info_card.apply_theme("point")
        self._style_find_table()
        self._style_find_detail()
        win = getattr(self, "_find_table_window", None)
        if win is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                win.apply_theme()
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
        if (
            getattr(self, "structure_line_layer", None) is not None
            and self._structure_black()
        ):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._apply_structure_style(refresh=True)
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
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._refit_structure_edit_spins()
        fill = getattr(self, "chk_structure_inspect_fill", None)
        if fill is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                fill.setMinimumWidth(fill.sizeHint().width())

    def _make_side(self):
        side = QWidget()
        side.setObjectName("arsysSide")
        side.setMinimumWidth(260)
        side.setMaximumWidth(360)
        # Startup width is widened later so every Options tab label fits.
        self._side = side
        col = QVBoxLayout(side)
        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        self._title_lab = QLabel(t("title.plugin_html"))
        self._title_lab.setTextFormat(Qt.TextFormat.RichText)
        self._title_lab.setStyleSheet("font-size:16px;")
        title_row.addWidget(self._title_lab, 1)
        self.cmb_lang = QComboBox()
        self.cmb_lang.setObjectName("arsysLangCombo")
        self.cmb_lang.setFixedHeight(22)
        self.cmb_lang.setMinimumWidth(56)
        self.cmb_lang.setMaximumWidth(100)
        self.cmb_lang.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents
        )
        self.cmb_lang.setCursor(Qt.CursorShape.PointingHandCursor)
        self._fill_lang_combo()
        self.cmb_lang.setToolTip(L.html_tooltip(*t_parts("tip.language")))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.cmb_lang.setAccessibleName(t("ui.language"))
        self.cmb_lang.currentIndexChanged.connect(self._on_lang_changed)
        title_row.addWidget(self.cmb_lang)
        self.chk_dark = ToggleSwitch(t("ui.dark"))
        self.chk_dark.setChecked(True)
        self.chk_dark.setToolTip(
            L.html_tooltip(*t_parts("tip.dark"))
        )
        self.chk_dark.toggled.connect(self._on_theme_toggled)
        title_row.addWidget(self.chk_dark)
        col.addLayout(title_row)

        self.lbl_file = QLabel(t("ui.no_layer"))
        self.lbl_count = QLabel(t("ui.points_zero"))
        self.lbl_lod_mode = QLabel("")
        self.lbl_lod_mode.setObjectName("arsysLodModePill")
        self.lbl_lod_mode.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_lod_mode.hide()
        self._lod_mode = None  # None | "far" | "near"
        count_row = QHBoxLayout()
        count_row.setContentsMargins(0, 0, 0, 0)
        count_row.setSpacing(8)
        count_row.addWidget(self.lbl_count, 0)
        count_row.addWidget(self.lbl_lod_mode, 0)
        count_row.addStretch(1)
        col.addWidget(self.lbl_file)
        col.addLayout(count_row)

        src_row = QHBoxLayout()
        src_row.setSpacing(4)
        src_row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self._lab_load = QLabel(t("ui.load_data"))
        self._lab_load.setObjectName("arsysLoadDataLabel")
        self._lab_load.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = QFont()
        font.setPixelSize(12)
        self._lab_load.setFont(font)
        self._lab_load.setAutoFillBackground(False)
        self._lab_load.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        fm = self._lab_load.fontMetrics()
        try:
            text_w = max(fm.horizontalAdvance(t("ui.load")), fm.horizontalAdvance(t("ui.data")))
        except AttributeError:
            text_w = max(fm.width(t("ui.load")), fm.width(t("ui.data")))
        src_h = max(fm.lineSpacing() * 2 + 4, 34)
        self._lab_load.setFixedSize(QSize(text_w + 6, src_h))
        src_row.addWidget(self._lab_load)
        self.btn_import = _source_icon_button(
            "import.svg", t("tip.icon_import"), src_h)
        self.btn_import.clicked.connect(self.import_csv)
        self.btn_sample = _source_icon_button(
            "sample.svg", t("tip.icon_sample"), src_h)
        self.btn_sample.clicked.connect(self.load_sample)
        self.btn_last = _source_icon_button(
            "last.svg", t("tip.icon_last"), src_h)
        self.btn_last.clicked.connect(self.load_last)
        self.btn_last.setEnabled(False)
        self.btn_use = _source_icon_button(
            "layer.svg", t("tip.icon_layer"), src_h)
        self.btn_use.clicked.connect(self.use_selected_layer)
        self.btn_write_gpkg = _source_icon_button(
            "write_gpkg.svg", t("tip.icon_write_gpkg"), src_h)
        self.btn_write_gpkg.clicked.connect(self.write_workspace_gpkg)
        self.btn_write_gpkg.setEnabled(False)
        self.btn_read_gpkg = _source_icon_button(
            "read_gpkg.svg", t("tip.icon_read_gpkg"), src_h)
        self.btn_read_gpkg.clicked.connect(self.read_workspace_gpkg)
        src_row.addWidget(self.btn_import, 1)
        src_row.addWidget(self.btn_sample, 1)
        src_row.addWidget(self.btn_use, 1)
        src_row.addWidget(self.btn_last, 1)
        src_row.addWidget(self.btn_write_gpkg, 1)
        src_row.addWidget(self.btn_read_gpkg, 1)
        col.addLayout(src_row)

        gbox = QGroupBox(t("ui.group"))
        self._group_box = gbox
        gcol = QVBoxLayout(gbox)
        self.cmb_group = QComboBox()
        self.cmb_group.setToolTip(
            L.html_tooltip(*t_parts("tip.group"))
        )
        self.cmb_group.currentTextChanged.connect(self._on_group_field)
        field_row = QHBoxLayout()
        field_row.setSpacing(6)
        field_lab = QLabel(t("ui.field"))
        self._field_lab = field_lab
        field_lab.setBuddy(self.cmb_group)
        field_row.addWidget(field_lab)
        field_row.addWidget(self.cmb_group, 1)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.chk_group_all = ToggleSwitch(t("ui.all"))
        self.chk_group_all.setChecked(False)
        self.chk_group_all.setToolTip(
            L.html_tooltip(*t_parts("tip.group_all"))
        )
        self.chk_group_all.toggled.connect(self._on_group_all_toggled)
        self.chk_group_none = ToggleSwitch(t("ui.none"))
        self.chk_group_none.setChecked(False)
        self.chk_group_none.setToolTip(
            L.html_tooltip(*t_parts("tip.group_none"))
        )
        self.chk_group_none.toggled.connect(self._on_group_none_toggled)
        self.btn_style = QPushButton(t("ui.load_colours"))
        self.btn_style.setToolTip(
            L.html_tooltip(*t_parts("tip.style"))
        )
        self.btn_style.clicked.connect(self.load_style_file)
        self.btn_style_clear = QPushButton(t("ui.clear"))
        self.btn_style_clear.setToolTip(
            L.html_tooltip(*t_parts("tip.style_clear"))
        )
        self.btn_style_clear.clicked.connect(self.clear_style_file)
        self.btn_style_clear.setEnabled(False)
        row.addWidget(self.chk_group_all, 0)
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

        opt = QGroupBox(t("ui.options"))
        self._options_box = opt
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
            # Prefer ElideNone; the side column opens wide enough for every label.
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
        draw_row.addWidget(QLabel(t("ui.draw")))
        self.btn_draw_points = QPushButton(t("ui.points"))
        self.btn_draw_vectors = QPushButton(t("ui.vectors"))
        self.btn_draw_both = QPushButton(t("ui.both"))
        self.btn_draw_none = QPushButton(t("ui.none"))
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
            L.html_tooltip(*t_parts("tip.draw_points"))
        )
        self.btn_draw_vectors.setToolTip(
            L.html_tooltip(*t_parts("tip.draw_vectors"))
        )
        self.btn_draw_both.setToolTip(
            L.html_tooltip(*t_parts("tip.draw_both"))
        )
        self.btn_draw_none.setToolTip(
            L.html_tooltip(*t_parts("tip.draw_none"))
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
        point_box, point_lay = _gen_group(t("ui.point"))
        size_row = QHBoxLayout()
        size_row.addWidget(QLabel(t("ui.point_size")))
        self.sld_size = QSlider(Qt.Orientation.Horizontal)
        # 0…1000 → 0.00…10.00 mm (0.01 mm); continuous drag, no tick stops.
        self.sld_size.setRange(0, 1000)
        self.sld_size.setSingleStep(1)
        self.sld_size.setPageStep(10)
        self.sld_size.setValue(220)
        self.sld_size.setTracking(True)
        self.sld_size.setTickPosition(QSlider.TickPosition.NoTicks)
        size_tip = L.html_tooltip(*t_parts("tip.size_2"))
        self.sld_size.setToolTip(size_tip)
        self.sld_size.valueChanged.connect(self._on_point_size)
        self.lbl_size = QLabel(t("ui.mm_fmt", v=2.20))
        self.lbl_size.setToolTip(size_tip)
        self.lbl_size.setMinimumWidth(52)
        size_row.addWidget(self.sld_size, 1)
        size_row.addWidget(self.lbl_size)
        point_lay.addLayout(size_row)
        shape_row = QHBoxLayout()
        shape_row.addWidget(QLabel(t("ui.model")))
        self.cmb_point_shape = QComboBox()
        for sid, label in L.MARKER_SHAPES:
            self.cmb_point_shape.addItem(label, sid)
        idx = self.cmb_point_shape.findData(L.DEFAULT_MARKER)
        if idx >= 0:
            self.cmb_point_shape.setCurrentIndex(idx)
        self.cmb_point_shape.setToolTip(
            L.html_tooltip(*t_parts("tip.point_shape"))
        )
        self.cmb_point_shape.currentIndexChanged.connect(self._on_point_shape)
        shape_row.addWidget(self.cmb_point_shape, 1)
        shape_row.addWidget(QLabel(t("ui.dpi")))
        self.cmb_point_dpi = QComboBox()
        self.cmb_point_dpi.addItem(t("ui.dpi_auto"), None)
        for dpi in (12, 18, 24, 36, 48, 72, 96, 120):
            self.cmb_point_dpi.addItem(f"{dpi}", dpi)
        self.cmb_point_dpi.setCurrentIndex(0)
        self.cmb_point_dpi.setMinimumWidth(72)
        self.cmb_point_dpi.setToolTip(
            L.html_tooltip(*t_parts("tip.point_dpi"))
        )
        self.cmb_point_dpi.currentIndexChanged.connect(self._on_point_dpi)
        shape_row.addWidget(self.cmb_point_dpi)
        point_lay.addLayout(shape_row)
        self.chk_point_info = ToggleSwitch("")
        self.chk_point_info.setChecked(False)
        self.chk_point_info.setEnabled(False)
        self.chk_point_info.setToolTip(
            L.html_tooltip(*t_parts("tip.point_info"))
        )
        self.chk_point_info.toggled.connect(self._on_point_info_toggled)
        self.chk_point_info_large = ToggleSwitch("")
        self.chk_point_info_large.setChecked(False)
        self.chk_point_info_large.setEnabled(False)
        self.chk_point_info_large.setToolTip(
            L.html_tooltip(*t_parts("tip.point_info_large"))
        )
        self.chk_point_info_large.toggled.connect(self._on_point_info_large_toggled)
        info_row = QHBoxLayout()
        info_row.setSpacing(8)
        info_row.addWidget(_switch_row(t("ui.point_info"), self.chk_point_info), 1)
        info_row.addWidget(_switch_row(t("ui.large_info"), self.chk_point_info_large), 1)
        point_lay.addLayout(info_row)
        self.chk_size = ToggleSwitch("")
        self.chk_size.setChecked(False)
        self.chk_size.setEnabled(False)
        self.chk_size.setToolTip(
            L.html_tooltip(*t_parts("tip.size"))
        )
        self.chk_size.toggled.connect(self._on_size_toggled)
        self.chk_size_transparent = ToggleSwitch("")
        self.chk_size_transparent.setChecked(False)
        self.chk_size_transparent.setEnabled(False)
        self.chk_size_transparent.setToolTip(
            L.html_tooltip(*t_parts("tip.size_transparent"))
        )
        self.chk_size_transparent.toggled.connect(self._on_size_transparent_toggled)
        size_mode_row = QHBoxLayout()
        size_mode_row.setSpacing(8)
        size_mode_row.addWidget(_switch_row(t("ui.size"), self.chk_size), 1)
        size_mode_row.addWidget(
            _switch_row(t("ui.transparent"), self.chk_size_transparent), 1,
        )
        point_lay.addLayout(size_mode_row)
        gopt.addWidget(point_box)

        # Vector: arrow head + fixed shaft length.
        vec_box, vec_lay = _gen_group(t("ui.vector"))
        arrow_row = QHBoxLayout()
        arrow_row.addWidget(QLabel(t("ui.arrow_size")))
        self.sld_arrow = QSlider(Qt.Orientation.Horizontal)
        self.sld_arrow.setRange(0, L.ARROW_SLIDER_MAX)
        self.sld_arrow.setSingleStep(1)
        self.sld_arrow.setPageStep(5)
        self.sld_arrow.setValue(L.arrow_slider_from_mm(L.ARROW_MM_DEFAULT))
        self.sld_arrow.setTracking(True)
        self.sld_arrow.setEnabled(False)
        arrow_tip = L.html_tooltip(*t_parts("tip.arrow"))
        self.sld_arrow.setToolTip(arrow_tip)
        self.sld_arrow.valueChanged.connect(self._on_arrow_size)
        self.lbl_arrow = QLabel(t("ui.mm_fmt", v=L.ARROW_MM_DEFAULT))
        self.lbl_arrow.setToolTip(arrow_tip)
        self.lbl_arrow.setMinimumWidth(52)
        arrow_row.addWidget(self.sld_arrow, 1)
        arrow_row.addWidget(self.lbl_arrow)
        vec_lay.addLayout(arrow_row)
        vec_row = QHBoxLayout()
        vec_row.setSpacing(6)
        self.chk_vector_fixed = ToggleSwitch(t("ui.fixed"))
        self.chk_vector_fixed.setChecked(False)
        self.chk_vector_fixed.setEnabled(False)
        self.chk_vector_fixed.setToolTip(
            L.html_tooltip(*t_parts("tip.vector_fixed"))
        )
        self.chk_vector_fixed.toggled.connect(self._on_vector_fixed_toggled)
        vec_row.addWidget(self.chk_vector_fixed, 0)
        vec_row.addWidget(QLabel(t("ui.length")))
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
            L.html_tooltip(*t_parts("tip.vector_len"))
        )
        self.spn_vector_len.valueChanged.connect(self._on_vector_len)
        vec_row.addWidget(self.spn_vector_len, 0)
        vec_row.addStretch(1)
        vec_lay.addLayout(vec_row)
        gopt.addWidget(vec_box)

        # View: frame + grids + Z step (sections).
        view_box, view_lay = _gen_group(t("ui.view"))
        self.chk_adaptive = ToggleSwitch("")
        self.chk_adaptive.setToolTip(
            L.html_tooltip(*t_parts("tip.adaptive"))
        )
        self.chk_adaptive.toggled.connect(self._on_adaptive_toggled)
        # Full fidelity: Off at plugin start; not persisted. Explicit On + risk dialog.
        self.chk_full_fidelity = ToggleSwitch("")
        self.chk_full_fidelity.setChecked(False)
        self.chk_full_fidelity.setToolTip(
            L.html_tooltip(*t_parts("tip.full_fidelity"))
        )
        self.chk_full_fidelity.toggled.connect(self._on_full_fidelity_toggled)
        frame_row = QHBoxLayout()
        frame_row.setSpacing(8)
        frame_row.addWidget(
            _switch_row(t("ui.full_fidelity"), self.chk_full_fidelity), 1
        )
        frame_row.addWidget(_switch_row(t("ui.adaptive_frame"), self.chk_adaptive), 1)
        view_lay.addLayout(frame_row)
        self.chk_axis_grid = ToggleSwitch("")
        self.chk_axis_grid.setChecked(True)
        self.chk_axis_grid.setEnabled(False)
        self.chk_axis_grid.setToolTip(
            L.html_tooltip(*t_parts("tip.axis_grid"))
        )
        self.chk_axis_grid.toggled.connect(self._on_axis_grid_toggled)
        self.chk_square_grid = ToggleSwitch("")
        self.chk_square_grid.setChecked(False)
        self.chk_square_grid.setEnabled(False)
        self.chk_square_grid.setToolTip(
            L.html_tooltip(*t_parts("tip.square_grid"))
        )
        self.chk_square_grid.toggled.connect(self._on_square_grid_toggled)
        grid_row = QHBoxLayout()
        grid_row.setSpacing(8)
        grid_row.addWidget(_switch_row(t("ui.axis_grid"), self.chk_axis_grid), 1)
        grid_row.addWidget(_switch_row(t("ui.archaeological_grid"), self.chk_square_grid), 1)
        view_lay.addLayout(grid_row)
        self.cmb_z_step = QComboBox()
        for key, val in (
            ("ui.z_step_auto", None),
            ("ui.z_step_1cm", 0.01),
            ("ui.z_step_2cm", 0.02),
            ("ui.z_step_5cm", 0.05),
            ("ui.z_step_10cm", 0.1),
            ("ui.z_step_20cm", 0.2),
            ("ui.z_step_25cm", 0.25),
            ("ui.z_step_50cm", 0.5),
            ("ui.z_step_1m", 1.0),
        ):
            self.cmb_z_step.addItem(t(key), val)
        self.cmb_z_step.setEnabled(False)
        self.cmb_z_step.setToolTip(
            L.html_tooltip(*t_parts("tip.z_step"))
        )
        self.cmb_z_step.currentIndexChanged.connect(self._on_z_step)
        self.cmb_z_step.setSizePolicy(
            QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
        )
        self.btn_3d = QPushButton(t("ui.open_3d"))
        self.btn_3d.setToolTip(
            L.html_tooltip(*t_parts("tip.3d"))
        )
        self.btn_3d.clicked.connect(self.open_3d)
        self.btn_3d.setEnabled(False)
        z_3d_row = QHBoxLayout()
        z_3d_row.setSpacing(8)
        z_3d_row.addWidget(QLabel(t("ui.z_step")), 0)
        z_3d_row.addWidget(self.cmb_z_step, 1)
        z_3d_row.addWidget(self.btn_3d, 0)
        view_lay.addLayout(z_3d_row)
        gopt.addWidget(view_box)

        self.btn_redraw = QPushButton(t("ui.redraw"))
        self.btn_redraw.setEnabled(False)
        self.btn_redraw.setToolTip(
            L.html_tooltip(*t_parts("tip.redraw"))
        )
        self.btn_redraw.clicked.connect(self._on_redraw_loaded)
        self.btn_file_info = QPushButton(t("ui.file_info"))
        self.btn_file_info.setEnabled(False)
        self.btn_file_info.setToolTip(
            L.html_tooltip(*t_parts("tip.file_info"))
        )
        self.btn_file_info.clicked.connect(self._on_file_info)
        redraw_row = QHBoxLayout()
        redraw_row.setSpacing(8)
        redraw_row.addWidget(self.btn_redraw, 1)
        redraw_row.addWidget(self.btn_file_info, 0)
        gopt.addLayout(redraw_row)
        gopt.addStretch(1)
        self._add_opt_tab(gen_page, "general")

        dens_page = QWidget()
        dcol = QVBoxLayout(dens_page)
        dcol.setContentsMargins(6, 8, 6, 6)
        dcol.setSpacing(6)
        # Density engages on tab select (no On switch); mutually exclusive with Profile.
        dens_mode = QHBoxLayout()
        dens_mode.setSpacing(3)
        dens_mode.addWidget(QLabel(t("ui.show")))
        self.btn_dens_heat = QPushButton(t("ui.heatmap"))
        self.btn_dens_iso = QPushButton(t("ui.isolines"))
        self.btn_dens_both = QPushButton(t("ui.both"))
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
        self.btn_dens_both.setChecked(True)
        self.btn_dens_heat.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_heat"))
        )
        self.btn_dens_iso.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_iso"))
        )
        self.btn_dens_both.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_both"))
        )
        dcol.addLayout(dens_mode)
        width_tip = L.html_tooltip(*t_parts("tip.width"))
        width_row = QHBoxLayout()
        lbl_width = QLabel(t("ui.line_width"))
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
        self.lbl_dens_width = QLabel(t("ui.mm_fmt", v=0.15))
        self.lbl_dens_width.setMinimumWidth(52)
        self.lbl_dens_width.setToolTip(width_tip)
        width_row.addWidget(self.sld_dens_width, 1)
        width_row.addWidget(self.lbl_dens_width)
        dcol.addLayout(width_row)
        fill_row = QHBoxLayout()
        fill_row.setSpacing(3)
        fill_row.addWidget(QLabel(t("ui.fill")))
        self.btn_dens_cloud = QPushButton(t("ui.cloud"))
        self.btn_dens_bands = QPushButton(t("ui.bands"))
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
            L.html_tooltip(*t_parts("tip.dens_cloud"))
        )
        self.btn_dens_bands.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_bands"))
        )
        dcol.addLayout(fill_row)
        pal_row = QHBoxLayout()
        pal_row.addWidget(QLabel(t("ui.colour")))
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
            L.html_tooltip(*t_parts("tip.dens_scheme"))
        )
        self.cmb_dens_scheme.currentIndexChanged.connect(self._on_density_scheme)
        pal_row.addWidget(self.cmb_dens_scheme, 1)
        dcol.addLayout(pal_row)
        rng_row = QHBoxLayout()
        rng_row.setSpacing(8)
        rng_row.setContentsMargins(0, 0, 0, 0)
        self.lbl_dens_min = QLabel(t("ui.min"))
        self.lbl_dens_max = QLabel(t("ui.max"))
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
        self.btn_dens_cut = QPushButton(t("ui.auto"))
        _tune_auto_btn(self.btn_dens_cut)
        self.btn_dens_cut.setEnabled(False)
        self.btn_dens_cut.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_cut"))
        )
        self.btn_dens_cut.clicked.connect(self._auto_density_stretch)
        rng_row.addWidget(self.btn_dens_cut, 0)
        dcol.addLayout(rng_row)
        rad_row = QHBoxLayout()
        lbl_radius = QLabel(t("ui.radius"))
        radius_tip = L.html_tooltip(*t_parts("tip.radius"))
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
        self.btn_dens_auto = QPushButton(t("ui.auto"))
        _tune_auto_btn(self.btn_dens_auto)
        self.btn_dens_auto.setEnabled(False)
        self.btn_dens_auto.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_auto"))
        )
        self.btn_dens_auto.clicked.connect(self._on_radius_auto)
        rad_row.addWidget(self.btn_dens_auto)
        dcol.addLayout(rad_row)
        ker_cell = QHBoxLayout()
        ker_cell.addWidget(QLabel(t("ui.kernel")))
        self.cmb_dens_kernel = QComboBox()
        for label, val in D.KERNELS:
            self.cmb_dens_kernel.addItem(label, val)
        self.cmb_dens_kernel.setEnabled(False)
        self.cmb_dens_kernel.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_kernel"))
        )
        self.cmb_dens_kernel.currentIndexChanged.connect(self._schedule_density)
        ker_cell.addWidget(self.cmb_dens_kernel, 1)
        cell_tip = L.html_tooltip(*t_parts("tip.cell"))
        lbl_cell = QLabel(t("ui.cell"))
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
        iso_row.addWidget(QLabel(t("ui.isolines")))
        self.spn_dens_levels = QSpinBox()
        self.spn_dens_levels.setRange(D.ISOLINES_MIN, D.ISOLINES_MAX)
        self.spn_dens_levels.setValue(8)
        self.spn_dens_levels.setEnabled(False)
        self.spn_dens_levels.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_levels", lo=D.ISOLINES_MIN, hi=D.ISOLINES_MAX))
        )
        self.spn_dens_levels.valueChanged.connect(self._on_density_levels)
        iso_row.addWidget(self.spn_dens_levels, 1)
        self.chk_dens_labels = ToggleSwitch(t("ui.labels"))
        self.chk_dens_labels.setEnabled(False)
        self.chk_dens_labels.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_labels"))
        )
        self.chk_dens_labels.toggled.connect(self._on_density_labels)
        iso_row.addWidget(self.chk_dens_labels)
        dcol.addLayout(iso_row)
        count_row = QHBoxLayout()
        count_row.setSpacing(8)
        count_row.setContentsMargins(0, 0, 0, 0)
        self.chk_dens_count_units = ToggleSwitch(t("ui.count_units"))
        self.chk_dens_count_units.setEnabled(False)
        self.chk_dens_count_units.setChecked(False)
        self.chk_dens_count_units.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_count_units"))
        )
        self.chk_dens_count_units.toggled.connect(self._on_density_count_units)
        count_row.addWidget(self.chk_dens_count_units, 0)
        count_row.addStretch(1)
        dcol.addLayout(count_row)
        op_row = QHBoxLayout()
        op_tip = L.html_tooltip(*t_parts("tip.op"))
        lbl_op = QLabel(t("ui.opacity"))
        lbl_op.setToolTip(op_tip)
        op_row.addWidget(lbl_op)
        self.sld_dens_op = QSlider(Qt.Orientation.Horizontal)
        self.sld_dens_op.setRange(20, 100)
        self.sld_dens_op.setValue(70)
        self.sld_dens_op.setEnabled(False)
        self.sld_dens_op.setToolTip(op_tip)
        self.sld_dens_op.valueChanged.connect(self._on_density_opacity)
        self.lbl_dens_op = QLabel(t("ui.pct_fmt", v=70))
        self.lbl_dens_op.setMinimumWidth(36)
        self.lbl_dens_op.setToolTip(op_tip)
        op_row.addWidget(self.sld_dens_op, 1)
        op_row.addWidget(self.lbl_dens_op)
        dcol.addLayout(op_row)
        dcol.addStretch(1)
        self._add_opt_tab(dens_page, "density")

        find_page = QWidget()
        fcol = QVBoxLayout(find_page)
        fcol.setContentsMargins(6, 8, 6, 6)
        fcol.setSpacing(6)
        find_note = QLabel(t("ui.find_note"))
        find_note.setStyleSheet("font-size:10px;")
        find_note.setWordWrap(True)
        fcol.addWidget(find_note)
        q_row = QHBoxLayout()
        q_row.setSpacing(6)
        q_row.addWidget(QLabel(t("ui.query")))
        self.edt_find = QLineEdit()
        self.edt_find.setPlaceholderText(t("ui.find_placeholder"))
        self.edt_find.setEnabled(False)
        self.edt_find.setClearButtonEnabled(True)
        self.edt_find.setToolTip(
            L.html_tooltip(*t_parts("tip.find_2"))
        )
        self.edt_find.textChanged.connect(self._schedule_find)
        self.edt_find.returnPressed.connect(self._find_select_first)
        q_row.addWidget(self.edt_find, 1)
        self.chk_find_or = ToggleSwitch(t("ui.or"))
        self.chk_find_or.setChecked(False)
        self.chk_find_or.setEnabled(False)
        self.chk_find_or.setToolTip(
            L.html_tooltip(*t_parts("tip.find_or"))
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
            L.html_tooltip(*t_parts("tip.find"))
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
        self.btn_find_view_table = QPushButton(t("ui.view_table"))
        self.btn_find_view_table.setEnabled(False)
        self.btn_find_view_table.hide()
        self.btn_find_view_table.setToolTip(
            L.html_tooltip(*t_parts("tip.view_table"))
        )
        self.btn_find_view_table.clicked.connect(self._open_find_results_table)
        fcol.addWidget(self.btn_find_view_table)
        self._find_table_window = None
        self._add_opt_tab(find_page, "find")

        # ----- Profile (manual A–B profile; Phase 1) -----
        prof_page = QWidget()
        pcol = QVBoxLayout(prof_page)
        pcol.setContentsMargins(6, 8, 6, 6)
        pcol.setSpacing(6)
        wide_row = QHBoxLayout()
        wide_row.addWidget(QLabel(t("ui.wide")))
        self.spn_profile_wide = QDoubleSpinBox()
        # Locale: all spins get QLocale.c() in _apply_ui_theme (decimal '.').
        self.spn_profile_wide.setRange(1.0, 50000.0)
        self.spn_profile_wide.setDecimals(2)
        self.spn_profile_wide.setSingleStep(0.25)
        self.spn_profile_wide.setSuffix(" cm")
        self.spn_profile_wide.setValue(10.0)
        self.spn_profile_wide.setToolTip(
            L.html_tooltip(*t_parts("tip.profile_wide"))
        )
        self.spn_profile_wide.valueChanged.connect(self._on_profile_wide)
        wide_row.addWidget(self.spn_profile_wide, 1)
        pcol.addLayout(wide_row)
        self.btn_profile_new = QPushButton(t("ui.new_profile"))
        self.btn_profile_new.setToolTip(
            L.html_tooltip(*t_parts("tip.profile_new"))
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
        a_row.addWidget(QLabel(t("ui.a")))
        a_row.addWidget(QLabel(t("ui.x")))
        a_row.addWidget(self.spn_profile_ax, 1)
        a_row.addWidget(QLabel(t("ui.y")))
        a_row.addWidget(self.spn_profile_ay, 1)
        pcol.addLayout(a_row)
        b_row = QHBoxLayout()
        b_row.addWidget(QLabel(t("ui.b")))
        b_row.addWidget(QLabel(t("ui.x")))
        b_row.addWidget(self.spn_profile_bx, 1)
        b_row.addWidget(QLabel(t("ui.y")))
        b_row.addWidget(self.spn_profile_by, 1)
        pcol.addLayout(b_row)
        self.lbl_profile_status = QLabel(
            t("ui.profile_open_tab")
        )
        self.lbl_profile_status.setWordWrap(True)
        self.lbl_profile_status.setStyleSheet(
            "color:{};".format(UI_THEME.get("muted", "#8a8178"))
        )
        pcol.addWidget(self.lbl_profile_status)
        pcol.addStretch(1)
        self._add_opt_tab(prof_page, "profile")

        # ----- Refits (remuntatges overlays; not used by KDE) -----
        # Same packing as Group / Profile: tight rows, Expanding buttons.
        # Select holds chips + All/None; leftover tab space stays below.
        ref_page = QWidget()
        rcol = QVBoxLayout(ref_page)
        rcol.setContentsMargins(6, 8, 6, 6)
        rcol.setSpacing(6)
        # Filename above Load / On
        self.lbl_refits_file = QLabel(t("ui.no_refits"))
        self.lbl_refits_file.setWordWrap(True)
        self.lbl_refits_file.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )
        self.lbl_refits_file.setStyleSheet(
            "color:{};".format(UI_THEME.get("muted", "#8a8178"))
        )
        rcol.addWidget(self.lbl_refits_file)
        # 1) Load | On (project remountings; Off hides without unloading)
        ref_btns = QHBoxLayout()
        ref_btns.setSpacing(4)
        self.btn_refits_load = QPushButton(t("ui.load_ellipsis"))
        self.btn_refits_load.setToolTip(
            L.html_tooltip(*t_parts("tip.refits_load"))
        )
        self.btn_refits_load.clicked.connect(self.load_refits_file)
        self.btn_refits_load.setStyleSheet(compact_btn_css())
        self.btn_refits_load.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.chk_refits_on = ToggleSwitch(t("ui.on"))
        self.chk_refits_on.setChecked(True)
        self.chk_refits_on.setEnabled(False)
        self.chk_refits_on.setToolTip(
            L.html_tooltip(*t_parts("tip.refits_on"))
        )
        self.chk_refits_on.toggled.connect(self._on_refits_on_toggled)
        ref_btns.addWidget(self.btn_refits_load, 1)
        ref_btns.addWidget(self.chk_refits_on, 0)
        rcol.addLayout(ref_btns)
        # 2) Line style + width (Profile-style: control stretches)
        line_row = QHBoxLayout()
        line_row.setSpacing(6)
        line_row.addWidget(QLabel(t("ui.line")))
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
            L.html_tooltip(*t_parts("tip.refit_line"))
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
            L.html_tooltip(*t_parts("tip.refit_width"))
        )
        self.spn_refit_width.valueChanged.connect(self._on_refit_style_changed)
        line_row.addWidget(self.spn_refit_width, 1)
        rcol.addLayout(line_row)
        # 3) Direction + Arrow (free mm)
        dir_row = QHBoxLayout()
        dir_row.setSpacing(6)
        self.chk_refit_direction = ToggleSwitch(t("ui.direction"))
        self.chk_refit_direction.setChecked(True)
        self.chk_refit_direction.setEnabled(False)
        self.chk_refit_direction.setToolTip(
            L.html_tooltip(*t_parts("tip.refit_direction"))
        )
        self.chk_refit_direction.toggled.connect(self._on_refit_style_changed)
        dir_row.addWidget(self.chk_refit_direction, 0)
        dir_row.addWidget(QLabel(t("ui.arrow")))
        self.spn_refit_arrow = QDoubleSpinBox()
        self.spn_refit_arrow.setRange(R.ARROW_MM_MIN, R.ARROW_MM_MAX)
        self.spn_refit_arrow.setDecimals(2)
        self.spn_refit_arrow.setSingleStep(0.1)
        self.spn_refit_arrow.setSuffix(" mm")
        self.spn_refit_arrow.setValue(R.ARROW_MM_DEFAULT)
        self.spn_refit_arrow.setEnabled(False)
        self.spn_refit_arrow.setToolTip(
            L.html_tooltip(*t_parts("tip.refit_arrow"))
        )
        self.spn_refit_arrow.valueChanged.connect(self._on_refit_style_changed)
        dir_row.addWidget(self.spn_refit_arrow, 1)
        rcol.addLayout(dir_row)
        # 4) Nodes: shape + Dim
        node_row = QHBoxLayout()
        node_row.setSpacing(6)
        node_row.addWidget(QLabel(t("ui.nodes")))
        self.cmb_refit_node = QComboBox()
        self.cmb_refit_node.addItem(t("ui.none"), None)
        for sid, label in L.MARKER_SHAPES:
            self.cmb_refit_node.addItem(label, sid)
        idx = self.cmb_refit_node.findData(R.NODE_SHAPE_DEFAULT)
        if idx >= 0:
            self.cmb_refit_node.setCurrentIndex(idx)
        self.cmb_refit_node.setEnabled(False)
        self.cmb_refit_node.setToolTip(
            L.html_tooltip(*t_parts("tip.refit_node"))
        )
        self.cmb_refit_node.currentIndexChanged.connect(self._on_refit_style_changed)
        node_row.addWidget(self.cmb_refit_node, 1)
        node_row.addWidget(QLabel(t("ui.dim")))
        self.spn_refit_node_dim = QDoubleSpinBox()
        self.spn_refit_node_dim.setRange(R.NODE_MM_MIN, R.NODE_MM_MAX)
        self.spn_refit_node_dim.setDecimals(2)
        self.spn_refit_node_dim.setSingleStep(0.1)
        self.spn_refit_node_dim.setSuffix(" mm")
        self.spn_refit_node_dim.setValue(R.NODE_MM_DEFAULT)
        self.spn_refit_node_dim.setEnabled(False)
        self.spn_refit_node_dim.setToolTip(
            L.html_tooltip(*t_parts("tip.refit_node_dim"))
        )
        self.spn_refit_node_dim.valueChanged.connect(self._on_refit_style_changed)
        node_row.addWidget(self.spn_refit_node_dim, 1)
        rcol.addLayout(node_row)
        # 5) Black (whole remounting) — Off by default; above Select
        black_row = QHBoxLayout()
        black_row.setSpacing(6)
        self.chk_refit_node_black = ToggleSwitch(t("ui.black"))
        self.chk_refit_node_black.setChecked(False)
        self.chk_refit_node_black.setEnabled(False)
        self.chk_refit_node_black.setToolTip(
            L.html_tooltip(*t_parts("tip.refit_node_black"))
        )
        self.chk_refit_node_black.toggled.connect(self._on_refit_style_changed)
        black_row.addWidget(self.chk_refit_node_black, 0)
        black_row.addStretch(1)
        rcol.addLayout(black_row)
        # 6) Select — chips, then All / None
        self._refit_select_box = QGroupBox(t("ui.select"))
        self._refit_select_box.setObjectName("arsysRefitSelect")
        self._refit_select_box.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )
        sel = QVBoxLayout(self._refit_select_box)
        sel.setContentsMargins(6, 10, 6, 6)
        sel.setSpacing(5)
        self.refit_wrap = FlowHost()
        self.refit_layout = FlowLayout(
            self.refit_wrap, margin=0, h_spacing=3, v_spacing=2
        )
        ref_scroll = QScrollArea()
        ref_scroll.setObjectName("arsysRefitScroll")
        ref_scroll.setWidgetResizable(True)
        ref_scroll.setWidget(self.refit_wrap)
        ref_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        ref_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        ref_scroll.setFrameShape(QFrame.Shape.NoFrame)
        # Height follows chips (see _fit_refit_chip_area).
        ref_scroll.setMinimumHeight(28)
        ref_scroll.setMaximumHeight(160)
        ref_scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        self._refit_scroll = ref_scroll
        sel.addWidget(ref_scroll, 0)
        chip_bar = QHBoxLayout()
        chip_bar.setSpacing(4)
        self.btn_refits_all = QPushButton(t("ui.all_short"))
        self.btn_refits_none = QPushButton(t("ui.none"))
        self.btn_refits_all.setEnabled(False)
        self.btn_refits_none.setEnabled(False)
        self.btn_refits_all.setToolTip(L.html_tooltip(*t_parts("tip.refits_all")))
        self.btn_refits_none.setToolTip(L.html_tooltip(*t_parts("tip.refits_none")))
        self.btn_refits_all.clicked.connect(lambda: self._set_all_refits(True))
        self.btn_refits_none.clicked.connect(lambda: self._set_all_refits(False))
        for b in (self.btn_refits_all, self.btn_refits_none):
            b.setStyleSheet(compact_btn_css())
            b.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
        chip_bar.addWidget(self.btn_refits_all, 1)
        chip_bar.addWidget(self.btn_refits_none, 1)
        sel.addLayout(chip_bar)
        rcol.addWidget(self._refit_select_box, 0)
        rcol.addStretch(1)
        self._add_opt_tab(ref_page, "refits")

        # ----- Structures (lines + areas overlay; not used by KDE) -----
        st_page = QWidget()
        scol = QVBoxLayout(st_page)
        scol.setContentsMargins(6, 8, 6, 6)
        scol.setSpacing(6)
        self.lbl_structures_file = QLabel(t("ui.no_structures"))
        self.lbl_structures_file.setWordWrap(True)
        self.lbl_structures_file.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )
        self.lbl_structures_file.setStyleSheet(
            "color:{};".format(UI_THEME.get("muted", "#8a8178"))
        )
        scol.addWidget(self.lbl_structures_file)
        # 1) Load | Save styles… | On
        st_btns = QHBoxLayout()
        st_btns.setSpacing(4)
        self.btn_structures_load = QPushButton(t("ui.load_ellipsis"))
        self.btn_structures_load.setToolTip(
            L.html_tooltip(*t_parts("tip.structures_load"))
        )
        self.btn_structures_load.clicked.connect(self.load_structures_file)
        self.btn_structures_load.setStyleSheet(compact_btn_css())
        self.btn_structures_load.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.btn_structures_save = QPushButton(t("ui.save_styles_ellipsis"))
        self.btn_structures_save.setEnabled(False)
        self.btn_structures_save.setToolTip(
            L.html_tooltip(*t_parts("tip.structures_save_styles"))
        )
        self.btn_structures_save.clicked.connect(self.save_structures_styles_file)
        self.btn_structures_save.setStyleSheet(compact_btn_css())
        self.btn_structures_save.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.chk_structures_on = ToggleSwitch(t("ui.on"))
        self.chk_structures_on.setChecked(True)
        self.chk_structures_on.setEnabled(False)
        self.chk_structures_on.setToolTip(
            L.html_tooltip(*t_parts("tip.structures_on"))
        )
        self.chk_structures_on.toggled.connect(self._on_structures_on_toggled)
        st_btns.addWidget(self.btn_structures_load, 1)
        st_btns.addWidget(self.btn_structures_save, 1)
        st_btns.addWidget(self.chk_structures_on, 0)
        scol.addLayout(st_btns)
        # 2) Line style + width
        st_line_row = QHBoxLayout()
        st_line_row.setSpacing(6)
        st_line_row.addWidget(QLabel(t("ui.line")))
        self.cmb_structure_line = QComboBox()
        for label, key in (
            ("Line", ST.LINE_STYLE_SOLID),
            ("Dots", ST.LINE_STYLE_DOT),
            ("Dash", ST.LINE_STYLE_DASH),
            ("Dash-dot", ST.LINE_STYLE_DASH_DOT),
        ):
            self.cmb_structure_line.addItem(label, key)
        self.cmb_structure_line.setEnabled(False)
        self.cmb_structure_line.setToolTip(
            L.html_tooltip(*t_parts("tip.structure_line"))
        )
        self.cmb_structure_line.currentIndexChanged.connect(
            self._on_structure_style_changed
        )
        st_line_row.addWidget(self.cmb_structure_line, 1)
        self.spn_structure_width = QDoubleSpinBox()
        self.spn_structure_width.setRange(ST.WIDTH_MM_MIN, ST.WIDTH_MM_MAX)
        self.spn_structure_width.setDecimals(2)
        self.spn_structure_width.setSingleStep(0.1)
        self.spn_structure_width.setSuffix(" mm")
        self.spn_structure_width.setValue(ST.WIDTH_MM_DEFAULT)
        self.spn_structure_width.setEnabled(False)
        self.spn_structure_width.setToolTip(
            L.html_tooltip(*t_parts("tip.structure_width"))
        )
        self.spn_structure_width.valueChanged.connect(
            self._on_structure_style_changed
        )
        st_line_row.addWidget(self.spn_structure_width, 1)
        scol.addLayout(st_line_row)
        # 3) Fill opacity (areas)
        st_fill_row = QHBoxLayout()
        st_fill_row.setSpacing(6)
        st_fill_row.addWidget(QLabel(t("ui.fill_opacity")))
        self.spn_structure_fill = QDoubleSpinBox()
        self.spn_structure_fill.setRange(0.0, 1.0)
        self.spn_structure_fill.setDecimals(2)
        self.spn_structure_fill.setSingleStep(0.05)
        self.spn_structure_fill.setValue(ST.FILL_OPACITY_DEFAULT)
        self.spn_structure_fill.setEnabled(False)
        self.spn_structure_fill.setToolTip(
            L.html_tooltip(*t_parts("tip.structure_fill"))
        )
        self.spn_structure_fill.valueChanged.connect(
            self._on_structure_style_changed
        )
        st_fill_row.addWidget(self.spn_structure_fill, 1)
        scol.addLayout(st_fill_row)
        # 4) Black
        st_black_row = QHBoxLayout()
        st_black_row.setSpacing(6)
        self.chk_structure_black = ToggleSwitch(t("ui.black"))
        self.chk_structure_black.setChecked(False)
        self.chk_structure_black.setEnabled(False)
        self.chk_structure_black.setToolTip(
            L.html_tooltip(*t_parts("tip.structure_black"))
        )
        self.chk_structure_black.toggled.connect(self._on_structure_style_changed)
        st_black_row.addWidget(self.chk_structure_black, 0)
        st_black_row.addStretch(1)
        scol.addLayout(st_black_row)
        # 5) Select — chips, then All / None
        self._structure_select_box = QGroupBox(t("ui.select"))
        self._structure_select_box.setObjectName("arsysStructureSelect")
        self._structure_select_box.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )
        sel = QVBoxLayout(self._structure_select_box)
        sel.setContentsMargins(6, 10, 6, 6)
        sel.setSpacing(5)
        self.structure_wrap = FlowHost()
        self.structure_layout = FlowLayout(
            self.structure_wrap, margin=0, h_spacing=3, v_spacing=2
        )
        st_scroll = QScrollArea()
        st_scroll.setObjectName("arsysStructureScroll")
        st_scroll.setWidgetResizable(True)
        st_scroll.setWidget(self.structure_wrap)
        st_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        st_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        st_scroll.setFrameShape(QFrame.Shape.NoFrame)
        # Height follows chips (see _fit_structure_chip_area); do not push Edit down.
        st_scroll.setMinimumHeight(28)
        st_scroll.setMaximumHeight(160)
        st_scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        self._structure_scroll = st_scroll
        sel.addWidget(st_scroll, 0)
        st_chip_bar = QHBoxLayout()
        st_chip_bar.setSpacing(4)
        self.btn_structures_all = QPushButton(t("ui.all_short"))
        self.btn_structures_none = QPushButton(t("ui.none"))
        self.btn_structures_all.setEnabled(False)
        self.btn_structures_none.setEnabled(False)
        self.btn_structures_all.setToolTip(
            L.html_tooltip(*t_parts("tip.structures_all"))
        )
        self.btn_structures_none.setToolTip(
            L.html_tooltip(*t_parts("tip.structures_none"))
        )
        self.btn_structures_all.clicked.connect(lambda: self._set_all_structures(True))
        self.btn_structures_none.clicked.connect(
            lambda: self._set_all_structures(False)
        )
        for b in (self.btn_structures_all, self.btn_structures_none):
            b.setStyleSheet(compact_btn_css())
            b.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
        st_chip_bar.addWidget(self.btn_structures_all, 1)
        st_chip_bar.addWidget(self.btn_structures_none, 1)
        sel.addLayout(st_chip_bar)
        scol.addWidget(self._structure_select_box, 0)
        # 6) Edit — immediately under Select
        self._structure_inspect_box = QGroupBox(t("ui.edit"))
        self._structure_inspect_box.setObjectName("arsysStructureEdit")
        self._structure_inspect_box.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )
        insp = QVBoxLayout(self._structure_inspect_box)
        insp.setContentsMargins(6, 10, 6, 6)
        insp.setSpacing(5)
        insp_head = QHBoxLayout()
        insp_head.setSpacing(6)
        self.cmb_structure_edit = QComboBox()
        self.cmb_structure_edit.setEnabled(False)
        self.cmb_structure_edit.setToolTip(
            L.html_tooltip(*t_parts("tip.structure_edit"))
        )
        self.cmb_structure_edit.currentIndexChanged.connect(
            self._on_structure_edit_combo
        )
        insp_head.addWidget(self.cmb_structure_edit, 1)
        self.btn_structure_inspect_color = QgsColorButton(self._structure_inspect_box)
        self.btn_structure_inspect_color.setAllowOpacity(False)
        self.btn_structure_inspect_color.setColorDialogTitle(t("ui.colour"))
        self.btn_structure_inspect_color.setFixedWidth(40)
        self.btn_structure_inspect_color.setFixedHeight(20)
        self.btn_structure_inspect_color.setEnabled(False)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.btn_structure_inspect_color.setShowNoColor(False)
        self.btn_structure_inspect_color.setToolTip(
            L.html_tooltip(*t_parts("tip.structure_inspect_colour"))
        )
        self.btn_structure_inspect_color.colorChanged.connect(
            self._on_structure_inspect_changed
        )
        insp_head.addWidget(self.btn_structure_inspect_color, 0)
        self.btn_structure_inspect_reset = QPushButton(t("ui.reset"))
        self.btn_structure_inspect_reset.setEnabled(False)
        self.btn_structure_inspect_reset.setStyleSheet(compact_btn_css())
        self.btn_structure_inspect_reset.setToolTip(
            L.html_tooltip(*t_parts("tip.structure_inspect_reset"))
        )
        self.btn_structure_inspect_reset.clicked.connect(
            self._on_structure_inspect_reset
        )
        insp_head.addWidget(self.btn_structure_inspect_reset, 0)
        insp.addLayout(insp_head)
        insp_row = QHBoxLayout()
        insp_row.setSpacing(6)
        self.chk_structure_inspect_fill = ToggleSwitch(t("ui.fill"))
        self.chk_structure_inspect_fill.setEnabled(False)
        self.chk_structure_inspect_fill.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self.chk_structure_inspect_fill.setMinimumWidth(
            self.chk_structure_inspect_fill.sizeHint().width()
        )
        self.chk_structure_inspect_fill.setToolTip(
            L.html_tooltip(*t_parts("tip.structure_inspect_fill"))
        )
        self.chk_structure_inspect_fill.toggled.connect(
            self._on_structure_inspect_changed
        )
        insp_row.addWidget(self.chk_structure_inspect_fill, 0)
        self.spn_structure_inspect_opacity = QDoubleSpinBox()
        self.spn_structure_inspect_opacity.setRange(0.0, 1.0)
        self.spn_structure_inspect_opacity.setDecimals(2)
        self.spn_structure_inspect_opacity.setSingleStep(0.05)
        self.spn_structure_inspect_opacity.setEnabled(False)
        self.spn_structure_inspect_opacity.setToolTip(
            L.html_tooltip(*t_parts("tip.structure_inspect_opacity"))
        )
        self.spn_structure_inspect_opacity.valueChanged.connect(
            self._on_structure_inspect_changed
        )
        self._compact_edit_spin(self.spn_structure_inspect_opacity, "1.00")
        insp_row.addWidget(self.spn_structure_inspect_opacity, 1)
        self.spn_structure_inspect_width = QDoubleSpinBox()
        self.spn_structure_inspect_width.setRange(ST.WIDTH_MM_MIN, ST.WIDTH_MM_MAX)
        self.spn_structure_inspect_width.setDecimals(2)
        self.spn_structure_inspect_width.setSingleStep(0.1)
        self.spn_structure_inspect_width.setSuffix(" mm")
        self.spn_structure_inspect_width.setEnabled(False)
        self.spn_structure_inspect_width.setToolTip(
            L.html_tooltip(*t_parts("tip.structure_inspect_width"))
        )
        self.spn_structure_inspect_width.valueChanged.connect(
            self._on_structure_inspect_changed
        )
        self._compact_edit_spin(self.spn_structure_inspect_width, "4.00 mm")
        insp_row.addWidget(self.spn_structure_inspect_width, 1)
        insp.addLayout(insp_row)
        self._structure_inspect_box.hide()
        scol.addWidget(self._structure_inspect_box, 0)
        scol.addStretch(1)
        self._add_opt_tab(st_page, "structures")


        self.opt_tabs.tabBar().setUsesScrollButtons(True)

        self.opt_tabs.currentChanged.connect(self._on_opt_tab_changed)
        ocol.addWidget(self.opt_tabs, 1)

        foot = QHBoxLayout()
        foot.setSpacing(6)
        self.btn_reset = QPushButton(t("ui.reset"))
        self.btn_reset.setToolTip(
            L.html_tooltip(*t_parts("tip.reset"))
        )
        self.btn_reset.clicked.connect(self.reset_view)
        self.btn_reset.setEnabled(False)
        foot.addWidget(self.btn_reset, 1)
        self.btn_help = QPushButton(t("ui.help"))
        self.btn_help.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_help.setToolTip(L.html_tooltip(*t_parts("tip.help")))
        self.btn_help.setStyleSheet(compact_btn_css())
        self.btn_help.clicked.connect(self.show_help)
        foot.addWidget(self.btn_help, 1)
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
            t("ui.plan_title"), "x", "y", "X", "Y", on_zoom=self._open_zoom
        )
        self.longp = PlotPane(
            t("ui.long_title"), "x", "z", "X", "Z", on_zoom=self._open_zoom
        )
        self.transp = PlotPane(
            t("ui.trans_title"), "y", "z", "Y", "Z", on_zoom=self._open_zoom
        )
        self._point_info_card = PointInfoCard(stage)
        # Inner body scrolls; mosaic cell (MosaicScroll) keeps equal 2×2 proportions.
        self._filters_body = QWidget()
        fl = QVBoxLayout(self._filters_body)
        fl.setContentsMargins(4, 2, 4, 4)
        fl.setSpacing(4)
        self._filters_lab = QLabel(t("ui.resources"))
        self._filters_lab.setObjectName("arsysResourcesTitle")
        self._filters_lab.setStyleSheet(
            "color:{};font-size:11px;letter-spacing:0.04em;".format(UI_THEME["muted"])
        )
        fl.addWidget(self._filters_lab)
        # 1) Filter first (always): XYZ range
        self._filter_box = QGroupBox(t("ui.filter"))
        fbox = QVBoxLayout(self._filter_box)
        fbox.setContentsMargins(4, 6, 4, 4)
        fbox.setSpacing(2)
        self.rng_x = RangeSliders("x", self.schedule_filter)
        self.rng_y = RangeSliders("y", self.schedule_filter)
        self.rng_z = RangeSliders("z", self.schedule_filter)
        fbox.addWidget(self.rng_x)
        fbox.addWidget(self.rng_y)
        fbox.addWidget(self.rng_z)
        btn_reset = QPushButton(t("ui.reset"))
        btn_reset.setStyleSheet(resources_btn_css())
        btn_reset.setFixedHeight(20)
        btn_reset.setToolTip(
            L.html_tooltip(*t_parts("tip.btn_reset"))
        )
        btn_reset.clicked.connect(self.reset_xyz_filter)
        self._btn_filter_reset = btn_reset
        fbox.addWidget(btn_reset)
        fl.addWidget(self._filter_box)
        # Stretch Z — longitudinal / transversal only (plan stays isotropic).
        # One row: On | Factor | spin | Reset (same idea as Lite .stretch-z-line).
        stretch_box = QGroupBox(t("ui.stretch_z"))
        self._stretch_box = stretch_box
        scol = QVBoxLayout(stretch_box)
        scol.setContentsMargins(4, 6, 4, 4)
        scol.setSpacing(2)
        stretch_row = QHBoxLayout()
        stretch_row.setSpacing(4)
        self.chk_z_stretch = ToggleSwitch(t("ui.on"))
        self.chk_z_stretch.setChecked(False)
        # Fixed width so "On" + track never get squeezed by Factor/Reset.
        self.chk_z_stretch.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        self.chk_z_stretch.setToolTip(
            L.html_tooltip(*t_parts("tip.z_stretch_2"))
        )
        self.chk_z_stretch.toggled.connect(self._on_z_stretch_toggled)
        stretch_row.addWidget(self.chk_z_stretch, 0)
        stretch_row.addWidget(QLabel(t("ui.factor")), 0)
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
            L.html_tooltip(*t_parts("tip.z_stretch"))
        )
        self.spn_z_stretch.valueChanged.connect(self._on_z_stretch_factor)
        stretch_row.addWidget(self.spn_z_stretch, 0)
        self.btn_z_stretch_reset = QPushButton(t("ui.reset"))
        self.btn_z_stretch_reset.setEnabled(False)
        self.btn_z_stretch_reset.setStyleSheet(resources_btn_css())
        self.btn_z_stretch_reset.setFixedHeight(20)
        self.btn_z_stretch_reset.setToolTip(
            L.html_tooltip(*t_parts("tip.z_stretch_reset"))
        )
        self.btn_z_stretch_reset.clicked.connect(self._on_z_stretch_reset)
        stretch_row.addWidget(self.btn_z_stretch_reset, 0)
        scol.addLayout(stretch_row)
        # Profile projection: Local U/V (On) vs Hybrid site X/Y (Off).
        proj_box = QGroupBox(t("ui.profile_projection"))
        self._profile_proj_box = proj_box
        pcol = QVBoxLayout(proj_box)
        pcol.setContentsMargins(4, 6, 4, 4)
        pcol.setSpacing(2)
        self.chk_profile_local = ToggleSwitch(t("ui.profile_projection_local"))
        self.chk_profile_local.setChecked(True)
        self.chk_profile_local.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        self.chk_profile_local.setToolTip(
            L.html_tooltip(*t_parts("tip.profile_projection"))
        )
        self.chk_profile_local.toggled.connect(self._on_profile_projection_toggled)
        pcol.addWidget(self.chk_profile_local)
        proj_box.hide()
        # Cross-view hover: highlight the same record on the other two panes.
        hover_box = QGroupBox(t("ui.cross_view"))
        self._hover_box = hover_box
        hcol = QVBoxLayout(hover_box)
        hcol.setContentsMargins(4, 6, 4, 4)
        hcol.setSpacing(2)
        self.chk_cross_hover = ToggleSwitch(t("ui.on"))
        self.chk_cross_hover.setChecked(False)
        self.chk_cross_hover.setToolTip(
            L.html_tooltip(*t_parts("tip.cross_hover"))
        )
        self.chk_cross_hover.toggled.connect(self._on_cross_hover_toggled)
        hcol.addWidget(self.chk_cross_hover)
        measure_box = QGroupBox(t("ui.measure"))
        self._measure_box = measure_box
        mcol = QVBoxLayout(measure_box)
        mcol.setContentsMargins(4, 6, 4, 4)
        mcol.setSpacing(2)
        self.btn_measure = QPushButton(t("ui.measure"))
        self.btn_measure.setCheckable(True)
        self.btn_measure.setEnabled(False)
        # Same compact chrome / height as Stretch Z Reset and Cross-view switch.
        self.btn_measure.setStyleSheet(resources_btn_css())
        self.btn_measure.setFixedHeight(20)
        self.btn_measure.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Fixed,
        )
        # Reserve width for blink/checked so the Measure group never grows later.
        _mf = QFont(self.btn_measure.font())
        _mf.setPointSize(9)
        _mf.setBold(True)
        _mw = QFontMetrics(_mf).horizontalAdvance(t("ui.measure")) + 16
        self.btn_measure.setMinimumWidth(max(56, _mw))
        self.btn_measure.setToolTip(
            L.html_tooltip(*t_parts("tip.measure"))
        )
        self.btn_measure.toggled.connect(self._on_measure_toggled)
        mcol.addWidget(self.btn_measure)
        # Recalculate G_orientacio / G_pendent from the geometric axis.
        angles_box = QGroupBox(t("ui.orientation"))
        self._angles_box = angles_box
        acol = QVBoxLayout(angles_box)
        acol.setContentsMargins(4, 6, 4, 4)
        acol.setSpacing(2)
        self.btn_recalc_angles = QPushButton(t("ui.recalculate"))
        self.btn_recalc_angles.setEnabled(False)
        self.btn_recalc_angles.setStyleSheet(resources_btn_css())
        self.btn_recalc_angles.setFixedHeight(20)
        self.btn_recalc_angles.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Fixed,
        )
        self.btn_recalc_angles.setToolTip(
            L.html_tooltip(*t_parts("tip.recalc_angles"))
        )
        self.btn_recalc_angles.clicked.connect(self._on_recalc_vector_angles)
        acol.addWidget(self.btn_recalc_angles)
        # Single To QGIS control (mode-aware menu) on the tools row.
        # Coordinates live on the bottom message line (see footer stack).
        ink_q = UI_THEME.get("ink", "#fff5e6")
        qgis_box = QGroupBox(t("ui.to_qgis"))
        self._qgis_box = qgis_box
        qcol = QVBoxLayout(qgis_box)
        qcol.setContentsMargins(4, 6, 4, 4)
        qcol.setSpacing(2)
        self.btn_res_to_qgis = QPushButton(t("ui.to_qgis_layer"))
        self.btn_res_to_qgis.setObjectName("arsysMenuButton")
        self.btn_res_to_qgis._arsys_icon = "to_qgis.svg"
        self.btn_res_to_qgis.setIcon(_themed_icon("to_qgis.svg", ink_q, 12))
        self.btn_res_to_qgis.setIconSize(QSize(12, 12))
        self.btn_res_to_qgis.setFixedHeight(20)
        self.btn_res_to_qgis.setToolTip(
            L.html_tooltip(*t_parts("tip.res_to_qgis"))
        )
        self.btn_res_to_qgis.setEnabled(False)
        self._menu_res_qgis = QMenu(self.btn_res_to_qgis)
        self._menu_res_qgis.setObjectName("arsysPopupMenu")
        self._menu_res_qgis.setToolTipsVisible(True)
        self._menu_res_qgis.aboutToShow.connect(self._rebuild_resources_to_qgis_menu)
        self.btn_res_to_qgis.setMenu(self._menu_res_qgis)
        self._style_resources_qgis_menu()
        qcol.addWidget(self.btn_res_to_qgis)
        # Lite .res-row-2 { align-items: stretch }: lock equal outer height from the start.
        self._res_stretch_box = stretch_box
        self._res_profile_proj_box = proj_box
        self._res_measure_box = measure_box
        self._res_cross_box = hover_box
        self._res_angles_box = angles_box
        self._res_qgis_box = qgis_box
        _res_row_policy = QSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Preferred,
        )
        for _box in (
            stretch_box,
            proj_box,
            measure_box,
            hover_box,
            angles_box,
            qgis_box,
        ):
            _box.setSizePolicy(_res_row_policy)
        # Wrap when the Resources cell is narrow (Orientation row) instead of
        # forcing the mosaic column wider.
        self._res_tools_host = FlowHost()
        stretch_hover = FlowLayout(self._res_tools_host, margin=0, h_spacing=4, v_spacing=4)
        stretch_hover.addWidget(stretch_box)
        stretch_hover.addWidget(proj_box)
        stretch_hover.addWidget(measure_box)
        stretch_hover.addWidget(hover_box)
        stretch_hover.addWidget(angles_box)
        stretch_hover.addWidget(qgis_box)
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
        dyn.setSpacing(4)
        # Density scale group: colour bar on top; Invert + Step on one line.
        self._dens_scale_box = QGroupBox(t("ui.density_scale"))
        self._dens_scale_box.setObjectName("arsysDensScaleBox")
        self._dens_scale_box.hide()
        dens_scale_lay = QVBoxLayout(self._dens_scale_box)
        # Compact = zero gap between colour bar and Invert/Step — not a
        # smaller scale bar.
        dens_scale_lay.setContentsMargins(4, 6, 4, 2)
        dens_scale_lay.setSpacing(0)
        # Keep legacy alias used by theme / layout helpers.
        self._dens_scale_row = self._dens_scale_box

        scale_row = QHBoxLayout()
        scale_row.setContentsMargins(0, 0, 0, 0)
        scale_row.setSpacing(4)
        self._dens_scale = DensityScaleBar(self._dens_scale_box)
        scale_row.addWidget(self._dens_scale, 1)
        # Custom Start/End on the same line as the colour bar (Colour = Custom).
        self._dens_custom_row = QWidget(self._dens_scale_box)
        custom_row = QHBoxLayout(self._dens_custom_row)
        custom_row.setContentsMargins(0, 0, 0, 0)
        custom_row.setSpacing(3)
        self.lbl_dens_c0 = QLabel(t("ui.start"))
        self.lbl_dens_c0.setStyleSheet("font-size:9px;")
        self.lbl_dens_c1 = QLabel(t("ui.end"))
        self.lbl_dens_c1.setStyleSheet("font-size:9px;")
        self.btn_dens_c0 = QgsColorButton(self._dens_custom_row)
        self.btn_dens_c1 = QgsColorButton(self._dens_custom_row)
        c0, c1 = D.custom_colors()
        for btn, col, title in (
            (self.btn_dens_c0, c0, t("ui.density_start_colour")),
            (self.btn_dens_c1, c1, t("ui.density_end_colour")),
        ):
            btn.setAllowOpacity(False)
            btn.setColorDialogTitle(title)
            btn.setDefaultColor(col)
            btn.setColor(col)
            btn.setFixedWidth(40)
            btn.setFixedHeight(20)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                btn.setShowNoColor(False)
            btn.setToolTip(
                L.html_tooltip(*t_parts("tip.dens_custom_colours"))
            )
        self.btn_dens_c0.colorChanged.connect(self._on_custom_density_color)
        self.btn_dens_c1.colorChanged.connect(self._on_custom_density_color)
        custom_row.addWidget(self.lbl_dens_c0, 0, Qt.AlignmentFlag.AlignVCenter)
        custom_row.addWidget(self.btn_dens_c0, 0, Qt.AlignmentFlag.AlignVCenter)
        custom_row.addWidget(self.lbl_dens_c1, 0, Qt.AlignmentFlag.AlignVCenter)
        custom_row.addWidget(self.btn_dens_c1, 0, Qt.AlignmentFlag.AlignVCenter)
        self._dens_custom_row.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self._dens_custom_row.hide()
        scale_row.addWidget(
            self._dens_custom_row, 0, Qt.AlignmentFlag.AlignVCenter
        )
        dens_scale_lay.addLayout(scale_row)

        ctrl_row = QHBoxLayout()
        ctrl_row.setContentsMargins(0, 0, 0, 0)
        ctrl_row.setSpacing(6)
        self.chk_dens_invert = ToggleSwitch(t("ui.invert"))
        self.chk_dens_invert.setEnabled(False)
        self.chk_dens_invert.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_invert"))
        )
        self.chk_dens_invert.toggled.connect(self._on_density_invert)
        ctrl_row.addWidget(self.chk_dens_invert, 0, Qt.AlignmentFlag.AlignVCenter)
        self.lbl_dens_step = QLabel(t("ui.step"))
        self.lbl_dens_step.setStyleSheet("font-size:9px;")
        step_tip = L.html_tooltip(
            *t_parts("tip.step", lo=D.ISOLINES_MIN, hi=D.ISOLINES_MAX)
        )
        self.lbl_dens_step.setToolTip(step_tip)
        self.spn_dens_step = QDoubleSpinBox()
        # Own object name: theme must not force the narrow Min/Max clip width.
        self.spn_dens_step.setObjectName("arsysStepSpin")
        self.spn_dens_step.setDecimals(3)
        self.spn_dens_step.setRange(0.001, 1.0e9)
        self.spn_dens_step.setSingleStep(0.01)
        self.spn_dens_step.setValue(0.1)
        self.spn_dens_step.setEnabled(False)
        self.spn_dens_step.setToolTip(step_tip)
        self.spn_dens_step.setKeyboardTracking(False)
        self.spn_dens_step.setButtonSymbols(
            QAbstractSpinBox.ButtonSymbols.UpDownArrows
        )
        self.spn_dens_step.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.spn_dens_step.setStyleSheet(
            _clip_spin_css()
            .replace("arsysClipSpin", "arsysStepSpin")
            .replace("min-height:24px", "min-height:20px")
        )
        self.spn_dens_step.setMinimumWidth(72)
        self.spn_dens_step.setFixedWidth(80)
        self.spn_dens_step.setFixedHeight(20)
        step_edit = self.spn_dens_step.lineEdit()
        if step_edit is not None:
            step_edit.setMaxLength(12)
            step_edit.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
        # keyboardTracking False → fires on Enter / focus-out and on arrows.
        self.spn_dens_step.valueChanged.connect(self._on_density_step)
        ctrl_row.addWidget(self.lbl_dens_step, 0, Qt.AlignmentFlag.AlignVCenter)
        ctrl_row.addWidget(self.spn_dens_step, 0, Qt.AlignmentFlag.AlignVCenter)
        ctrl_row.addStretch(1)
        dens_scale_lay.addLayout(ctrl_row)
        dyn.addWidget(self._dens_scale_box)
        # Density grid | Export — same horizontal Resources line.
        self._density_tools_row = QWidget()
        dens_tools = QHBoxLayout(self._density_tools_row)
        dens_tools.setContentsMargins(0, 0, 0, 0)
        dens_tools.setSpacing(4)
        dens_tools.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        ink_d = UI_THEME.get("ink", "#fff5e6")

        def _dens_pair(caption, widget):
            """Label + control kept as one horizontal unit."""
            wrap = QWidget()
            row = QHBoxLayout(wrap)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(2)
            lab = QLabel(caption)
            lab.setStyleSheet("font-size:9px;")
            row.addWidget(lab, 0, Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
            wrap.setSizePolicy(
                QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
            )
            return wrap

        # Density grid (Phase 2, removable): one horizontal strip of pairs.
        # To QGIS for Density lives under Resources → To QGIS (unified menu).
        self._density_grid_box = QGroupBox(t("ui.density_grid"))
        self._density_grid_box.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred
        )
        dg = QHBoxLayout(self._density_grid_box)
        dg.setContentsMargins(4, 4, 4, 4)
        dg.setSpacing(4)
        self.chk_dens_grid = ToggleSwitch("")
        self.chk_dens_grid.setChecked(False)
        self.chk_dens_grid.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_grid_2"))
        )
        self.chk_dens_grid.toggled.connect(self._on_density_grid_toggled)
        dg.addWidget(_dens_pair(t("ui.on"), self.chk_dens_grid), 0)
        self.spn_dens_grid = QDoubleSpinBox()
        self.spn_dens_grid.setDecimals(2)
        self.spn_dens_grid.setRange(0.10, 20.0)
        self.spn_dens_grid.setSingleStep(0.25)
        self.spn_dens_grid.setValue(0.50)
        self.spn_dens_grid.setSuffix(" m")
        self.spn_dens_grid.setFixedWidth(56)
        self.spn_dens_grid.setFixedHeight(20)
        self.spn_dens_grid.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_grid"))
        )
        self.spn_dens_grid.valueChanged.connect(self._on_density_grid_size)
        dg.addWidget(_dens_pair(t("ui.grid"), self.spn_dens_grid), 0)
        self.cmb_dens_grid_metric = QComboBox()
        self.cmb_dens_grid_metric.addItem(t("ui.kde"), "kde")
        self.cmb_dens_grid_metric.addItem(t("ui.count"), "count")
        self.cmb_dens_grid_metric.setFixedWidth(56)
        self.cmb_dens_grid_metric.setFixedHeight(20)
        self.cmb_dens_grid_metric.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_grid_metric"))
        )
        self.cmb_dens_grid_metric.currentIndexChanged.connect(
            self._on_density_grid_metric
        )
        dg.addWidget(_dens_pair(t("ui.metric"), self.cmb_dens_grid_metric), 0)
        self.chk_dens_grid_values = ToggleSwitch("")
        # Follows Density grid On: On→Values On, Off→Values Off.
        self.chk_dens_grid_values.setChecked(False)
        self.chk_dens_grid_values.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_grid_values"))
        )
        self.chk_dens_grid_values.toggled.connect(self._on_density_grid_values)
        dg.addWidget(_dens_pair(t("ui.values"), self.chk_dens_grid_values), 0)
        self.btn_dens_grid_csv = QPushButton(t("ui.csv_ellipsis"))
        self.btn_dens_grid_csv._arsys_icon = "export.svg"
        self.btn_dens_grid_csv.setIcon(_themed_icon("export.svg", ink_d, 12))
        self.btn_dens_grid_csv.setIconSize(QSize(12, 12))
        self.btn_dens_grid_csv.setStyleSheet(resources_btn_css())
        self.btn_dens_grid_csv.setFixedHeight(20)
        self.btn_dens_grid_csv.setToolTip(
            L.html_tooltip(*t_parts("tip.dens_grid_csv"))
        )
        self.btn_dens_grid_csv.clicked.connect(self._export_density_grid_csv)
        self.btn_dens_grid_csv.setEnabled(False)
        dg.addWidget(_dens_pair(t("ui.export"), self.btn_dens_grid_csv), 0)
        # Column: Density grid controls + sample warning (visible under grid On).
        dens_grid_col = QWidget()
        dens_grid_col.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred
        )
        dens_grid_v = QVBoxLayout(dens_grid_col)
        dens_grid_v.setContentsMargins(0, 0, 0, 0)
        dens_grid_v.setSpacing(4)
        dens_grid_v.addWidget(self._density_grid_box, 0, Qt.AlignmentFlag.AlignLeft)
        self.lbl_dens_grid_sampled = QLabel("")
        self.lbl_dens_grid_sampled.setObjectName("arsysDensGridSampled")
        self.lbl_dens_grid_sampled.setWordWrap(True)
        self.lbl_dens_grid_sampled.setVisible(False)
        self.lbl_dens_grid_sampled.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextBrowserInteraction
        )
        self.lbl_dens_grid_sampled.setOpenExternalLinks(False)
        st_w = MSG.style_for_level("warning")
        self.lbl_dens_grid_sampled.setStyleSheet(
            "QLabel#arsysDensGridSampled {"
            f"background:{st_w['bg']};color:{st_w['ink']};"
            f"border:1px solid {st_w['border']};border-radius:3px;"
            "padding:4px 6px;font-size:10px;"
            "}"
        )
        dens_grid_v.addWidget(self.lbl_dens_grid_sampled, 0)
        dens_tools.addWidget(dens_grid_col, 0, Qt.AlignmentFlag.AlignTop)
        dens_tools.addStretch(1)
        self._density_tools_row.hide()
        self._density_grid_cells = None
        dyn.addWidget(self._density_tools_row)
        # Profile CSV only (To QGIS lives under Resources → To QGIS).
        self._profile_export_box = QGroupBox(t("ui.profile_export"))
        pex = QHBoxLayout(self._profile_export_box)
        pex.setContentsMargins(4, 6, 4, 4)
        pex.setSpacing(4)
        ink = UI_THEME.get("ink", "#fff5e6")
        self.btn_profile_csv = QPushButton(t("ui.export_csv_ellipsis"))
        self.btn_profile_csv._arsys_icon = "export.svg"
        self.btn_profile_csv.setIcon(_themed_icon("export.svg", ink, 12))
        self.btn_profile_csv.setIconSize(QSize(12, 12))
        self.btn_profile_csv.setStyleSheet(resources_btn_css())
        self.btn_profile_csv.setFixedHeight(20)
        self.btn_profile_csv.setToolTip(
            L.html_tooltip(*t_parts("tip.profile_csv"))
        )
        self.btn_profile_csv.clicked.connect(self._export_profile_csv)
        pex.addWidget(self.btn_profile_csv, 1)
        self._profile_export_box.hide()
        dyn.addWidget(self._profile_export_box)
        fl.addWidget(self._resources_dynamic)
        fl.addStretch(1)
        self._resources_notice = None  # active short-lived HTML notice
        self._resources_notice_key = None
        self._resources_notice_help = None
        self._resources_notice_level = "info"
        self._resources_notice_ttl_armed = None  # ms used for the active notice
        self._resources_notice_queue = []  # waiting notices (FIFO)
        self._density_status_dismissed = False
        self._density_sampled = False
        # Scrollable tools/filters only — Position / notices stay pinned below.
        self._filters_panel = MosaicScroll()
        self._filters_panel.setWidget(self._filters_body)
        # Bottom footer of the Resources mosaic cell (outside the scroll).
        # Position ↔ system messages share one slot; notices overlay Position.
        coords_host = QWidget()
        coords_host.setObjectName("arsysResourcesCoords")
        self._coords_box = coords_host
        self._res_coords_box = coords_host
        coords_host.setToolTip(
            L.html_tooltip(*t_parts("tip.coords_box"))
        )
        ccol = QHBoxLayout(coords_host)
        ccol.setContentsMargins(4, 2, 4, 2)
        ccol.setSpacing(0)
        # One line: Position: xxx / yyy / zzz (no GroupBox chrome).
        self.lbl_coords_res = QLabel(t("ui.position_empty"))
        self.lbl_coords_res.setObjectName("arsysResourcesPosition")
        self.lbl_coords_res.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        )
        self.lbl_coords_res.setToolTip(
            L.html_tooltip(*t_parts("tip.coords_box"))
        )
        ccol.addWidget(self.lbl_coords_res, 1)
        self._style_coord_labels()
        self._resources_status_host = QWidget()
        self._resources_status_host.setObjectName("arsysResourcesStatusHost")
        status_col = QVBoxLayout(self._resources_status_host)
        status_col.setContentsMargins(0, 0, 0, 0)
        status_col.setSpacing(2)
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(8)
        self.lbl_resources_status = QLabel("")
        self.lbl_resources_status.setObjectName("arsysResourcesStatus")
        self.lbl_resources_status.setWordWrap(True)
        self.lbl_resources_status.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_resources_status.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextBrowserInteraction
        )
        self.lbl_resources_status.setOpenExternalLinks(False)
        self.lbl_resources_status.linkActivated.connect(self._on_resources_status_link)
        self.lbl_resources_countdown = QLabel("")
        self.lbl_resources_countdown.setObjectName("arsysResourcesCountdown")
        self.lbl_resources_countdown.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.lbl_resources_countdown.setMinimumWidth(52)
        status_row.addWidget(self.lbl_resources_status, 1)
        status_row.addWidget(self.lbl_resources_countdown, 0)
        status_col.addLayout(status_row)
        self._resources_footer = QWidget()
        self._resources_footer.setObjectName("arsysResourcesFooter")
        self._resources_footer.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self._resources_footer_stack = QStackedLayout(self._resources_footer)
        self._resources_footer_stack.setContentsMargins(0, 0, 0, 0)
        self._resources_footer_stack.setStackingMode(
            QStackedLayout.StackingMode.StackOne
        )
        self._resources_footer_stack.addWidget(coords_host)  # 0 — idle
        self._resources_footer_stack.addWidget(self._resources_status_host)  # 1 — notice
        self._resources_footer_stack.setCurrentIndex(0)
        # QStackedLayout sizeHint = max of all pages; collapse inactive so
        # a tall notice does not leave a blank row under Position later.
        self._fit_resources_footer_height()
        # Resources mosaic cell = scrollable body + sticky bottom line.
        self._resources_cell = QWidget()
        self._resources_cell.setObjectName("arsysResourcesCell")
        self._resources_cell.setStyleSheet(resources_cell_css())
        res_cell = QVBoxLayout(self._resources_cell)
        res_cell.setContentsMargins(0, 0, 0, 0)
        res_cell.setSpacing(0)
        res_cell.addWidget(self._filters_panel, 1)
        res_cell.addWidget(self._resources_footer, 0)
        for _cell in (self.plan, self.longp, self.transp, self._resources_cell):
            _cell.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Expanding,
            )
            _cell.setMinimumSize(0, 0)
        grid.addWidget(self.plan, 0, 0)
        grid.addWidget(self.longp, 0, 1)
        grid.addWidget(self.transp, 1, 0)
        grid.addWidget(self._resources_cell, 1, 1)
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
            label = f"{label} · {sheet}"
        try:
            with _qgis_busy(t("busy.importing")):
                layer, skipped, cloud = importer.build_pointz_layer(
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
                self._attach_source(layer, label, cloud=cloud)
                self._import_mapping_lean = dict(mapping) if cloud is not None else None
        except (AttributeError, RuntimeError, TypeError, ValueError, OSError) as exc:
            self.notify(str(exc), level="error", title=t("title.import"))
            return
        extra = f" ({skipped} rows skipped)" if skipped else ""
        n_pts = int(
            getattr(self, "_source_point_total", 0) or layer.featureCount() or 0
        )
        self.notify(t("import.loaded", n=fmt_int(n_pts), extra=extra), level="success")
        self._save_plugin_state()

    def load_refits_file(self):
        if self.source is None:
            self.notify(t("refits.need_points"), level="info", title=t("title.refits"))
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
                self.notify(str(exc), level="error", title=t("title.refits"))
            return False
        # Same site metres as the point cloud — reject if XY ranges never meet.
        # Prefer store / full filter-bar span; never invent a lean (0,1) ghost.
        align_msg = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            src_xyz = self._data_xyz_extent()
            if not src_xyz:
                rx = getattr(self, "rng_x", None)
                ry = getattr(self, "rng_y", None)
                rz = getattr(self, "rng_z", None)
                if (
                    rx is not None
                    and ry is not None
                    and hasattr(rx, "_lo")
                    and hasattr(ry, "_lo")
                ):
                    src_xyz = {
                        "x": (float(rx._lo), float(rx._hi)),
                        "y": (float(ry._lo), float(ry._hi)),
                        "z": (
                            (float(rz._lo), float(rz._hi))
                            if rz is not None and hasattr(rz, "_lo")
                            else (0.0, 1.0)
                        ),
                    }
            align_msg = R.xy_alignment_issue(records, src_xyz)
        if align_msg:
            # Do not keep the rejected chains; leave any previously loaded set as-is.
            if announce:
                self.notify(align_msg, level="warning", title=t("title.refits"))
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self.notify(align_msg, level="warning")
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
        extra = f" ({len(skipped)} rows skipped)" if skipped else ""
        status = f"{label} — {len(records)} refit(s){extra}"
        tip = path
        if skipped:
            tip = f"{path}\n{len(skipped)} row(s) skipped."
        self.lbl_refits_file.setText(status)
        self.lbl_refits_file.setToolTip(tip)
        if announce:
            self.notify(t("refits.loaded", n=len(records), extra=extra), level="success")
        self._sync_resources_to_qgis()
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
            self.lbl_refits_file.setText(t("ui.no_refits"))
            self.lbl_refits_file.setToolTip("")
            self.btn_refits_load.setToolTip(
                L.html_tooltip(*t_parts("tip.refits_load"))
            )
        self._rebuild_refit_chips()
        self._sync_resources_to_qgis()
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

    def _store_payload_for_3d(self):
        """PointCloudStore + filter mask for lean / unified 3D collect."""
        if not self._has_point_store():
            return None, None
        cloud = self._point_cloud
        mask = getattr(self, "_cloud_mask", None)
        return cloud, mask

    def _refresh_open_3d(self):
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            cloud, mask = self._store_payload_for_3d()
            view3d.refresh_open_views(
                self.iface,
                self.source,
                self.group_field,
                display_mode=self._draw_mode_for_3d(),
                arrow_size=self.arrow_size,
                refits=self._refit_payload_for_3d(),
                structures=self._structure_payload_for_3d(),
                point_cloud=cloud,
                cloud_mask=mask,
                max_points=self._display_point_cap(),
                **self._vector_draw_kwargs(),
                **self._size_kwargs_for_3d(),
            )

    def _on_refits_on_toggled(self, *_args):
        if not getattr(self, "_refit_records", None):
            self._sync_resources_to_qgis()
            return
        self._refresh_canvases()
        self._refresh_open_3d()
        self._sync_resources_to_qgis()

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
            btn.setToolTip(L.html_tooltip(t("tip.refit_chip", label=label, rid=rid)))
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            color = self._refit_colors.get(str(rid), QColor("#888"))
            hexcol = css_hex(color)
            btn.setStyleSheet(
                f"QPushButton {{ background:{hexcol}; color:#fff; text-align:center;"
                f"  font-size:10px; padding:1px 6px; border-radius:3px;"
                f"  min-height:16px; max-height:18px; }}"
                f"QPushButton:checked {{ background:{hexcol}; }}"
                f"QPushButton:!checked {{ background:#5a554e; color:#c8c2b8; }}"
            )
            btn.adjustSize()
            btn.toggled.connect(lambda _on, i=rid: self._on_refit_chip(i))
            layout.addWidget(btn)
            self._refit_btns[rid] = btn
        QTimer.singleShot(0, self._fit_refit_chip_area)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._sync_zoom_controls(rebuild_chips=True)

    def _fit_refit_chip_area(self):
        """Shrink/grow the Refits chip scroll to wrapped height (capped)."""
        scroll = getattr(self, "_refit_scroll", None)
        wrap = getattr(self, "refit_wrap", None)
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
        n_btns = len(getattr(self, "_refit_btns", {}) or {})
        if n_btns < 1:
            need = 28
        need = max(28, need + 2)
        cap = 160
        h = min(need, cap)
        scroll.setFixedHeight(h)
        scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if need > cap
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )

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

    # ------------------------------------------------------------------
    # Structures (lines + areas overlay; mirrors Refits, no Direction/Nodes)
    # ------------------------------------------------------------------
    def load_structures_file(self):
        if self.source is None:
            self.notify(
                t("structures.need_points"), level="info", title=t("title.structures")
            )
            return
        start = DATA_DIR if os.path.isdir(DATA_DIR) else PLUGIN_DIR
        if self._structure_path:
            start = os.path.dirname(self._structure_path) or start
        path, _flt = QFileDialog.getOpenFileName(
            self,
            "Load structures",
            start,
            "Structures (*.structures);;All files (*)",
        )
        if not path:
            return
        self._load_structures_from_path(path, announce=True)

    def save_structures_styles_file(self):
        """Write current geometry + effective styles to a ``.structures`` file.

        Explicit authorship action (never auto-overwrite). After a successful
        write, file seeds are refreshed and session style overrides cleared.
        """
        records = getattr(self, "_structure_records", None) or []
        if not records:
            self.notify(
                t("structures.need_file"), level="info", title=t("title.structures")
            )
            return
        start = getattr(self, "_structure_path", "") or ""
        if not start:
            base = DATA_DIR if os.path.isdir(DATA_DIR) else PLUGIN_DIR
            start = os.path.join(base, "structures.structures")
        path, _flt = QFileDialog.getSaveFileName(
            self,
            t("ui.save_styles_ellipsis"),
            start,
            "Structures (*.structures);;All files (*)",
        )
        if not path:
            return
        if not path.lower().endswith(ST.STRUCTURES_EXT):
            path += ST.STRUCTURES_EXT
        styles = self._effective_structure_styles()
        try:
            n = ST.write_structures_file(path, records, styles=styles)
        except ST.StructuresError as exc:
            self.notify(str(exc), level="error", title=t("title.structures"))
            return
        except OSError as exc:
            self.notify(str(exc), level="error", title=t("title.structures"))
            return
        # Reseed from the file we just wrote; overrides are now in the seed.
        try:
            fresh, _skipped = ST.parse_structures_file(path)
        except ST.StructuresError:
            fresh = None
        if fresh:
            # Keep geometry objects already in memory; refresh style seeds only
            # when ids match. Full replace if the write round-trip is clean.
            by_id = {rec["id"]: rec for rec in fresh}
            if set(by_id) == {rec["id"] for rec in records}:
                for rec in records:
                    src = by_id.get(rec["id"])
                    if src is not None:
                        rec["style"] = dict(src.get("style") or {})
                        rec["points_text"] = src.get("points_text") or rec.get(
                            "points_text"
                        )
                self._structure_style_seed = ST.seeds_from_records(records)
            else:
                self._structure_records = fresh
                self._structure_style_seed = ST.seeds_from_records(fresh)
        self._structure_style_overrides = {}
        self._structure_path = path
        label = os.path.basename(path)
        self.lbl_structures_file.setText(f"{label} — {n} structure(s)")
        self.lbl_structures_file.setToolTip(path)
        self._apply_structure_style(refresh=True)
        self._refresh_structure_chip_styles()
        self._sync_structure_inspector()
        self.notify(
            t("structures.styles_saved", n=n, name=label),
            level="success",
            title=t("title.structures"),
        )
        self._touch_state()

    def _load_structures_from_path(
        self, path, visible=None, announce=True, style_overrides=None
    ):
        """Load ``.structures`` from ``path``; optional ``visible`` id set.

        ``style_overrides`` — session dict ``{str(id): sparse style}`` applied
        on top of file seeds (Last restore). A normal Load clears overrides.
        """
        if self.source is None or not path:
            return False
        try:
            records, skipped = ST.parse_structures_file(path)
        except ST.StructuresError as exc:
            if announce:
                self.notify(str(exc), level="error", title=t("title.structures"))
            return False
        # Same site metres as the point cloud. Distant structures on that
        # grid are allowed; only a local/projected magnitude mismatch rejects.
        src_xyz = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            src_xyz = self._data_xyz_extent()
            if not src_xyz:
                rx = getattr(self, "rng_x", None)
                ry = getattr(self, "rng_y", None)
                rz = getattr(self, "rng_z", None)
                if (
                    rx is not None
                    and ry is not None
                    and hasattr(rx, "_lo")
                    and hasattr(ry, "_lo")
                ):
                    src_xyz = {
                        "x": (float(rx._lo), float(rx._hi)),
                        "y": (float(ry._lo), float(ry._hi)),
                        "z": (
                            (float(rz._lo), float(rz._hi))
                            if rz is not None and hasattr(rz, "_lo")
                            else (0.0, 1.0)
                        ),
                    }
        mismatch = ST.grid_mismatch_issue(records, src_xyz)
        if mismatch:
            if announce:
                self.notify(mismatch, level="warning", title=t("title.structures"))
            return False
        distant_note = ST.xy_alignment_issue(records, src_xyz)
        self._structure_records = records
        self._structure_path = path
        self._structure_style_seed = ST.seeds_from_records(records)
        # Keep only overrides that still match loaded ids.
        all_ids = {rec["id"] for rec in records}
        id_keys = {str(i) for i in all_ids}
        if isinstance(style_overrides, dict):
            self._structure_style_overrides = {
                str(k): dict(v)
                for k, v in style_overrides.items()
                if str(k) in id_keys and isinstance(v, dict)
            }
        else:
            self._structure_style_overrides = {}
        if visible is None:
            self._structure_visible = set(all_ids)
        else:
            keep = set(visible) & all_ids
            self._structure_visible = keep if keep else set(all_ids)
        chk = getattr(self, "chk_structures_on", None)
        if chk is not None:
            chk.blockSignals(True)
            chk.setChecked(True)
            chk.blockSignals(False)
        self._ensure_structure_layers()
        self._rebuild_structure_layers(refresh=True)
        self._rebuild_structure_chips()
        self._set_structure_controls_enabled(True)
        # Keep Edit selection when id still exists; else first record.
        keep = self._structure_inspect_id
        if keep not in all_ids:
            keep = records[0]["id"] if records else None
        self._rebuild_structure_edit_combo(select_id=keep)
        self._set_structure_inspect(keep, sync_only=False)
        label = os.path.basename(path)
        extra = f" ({len(skipped)} rows skipped)" if skipped else ""
        status = f"{label} — {len(records)} structure(s){extra}"
        tip = path
        if skipped:
            tip = f"{path}\n{len(skipped)} row(s) skipped."
        self.lbl_structures_file.setText(status)
        self.lbl_structures_file.setToolTip(tip)
        if announce:
            self.notify(
                t("structures.loaded", n=len(records), extra=extra), level="success"
            )
            if distant_note:
                self.notify(distant_note, level="info", title=t("title.structures"))
        self._apply_site_frame(reset_filter=bool(announce), refit=True)
        self._refresh_open_3d()
        self._sync_resources_to_qgis()
        self._touch_state()
        return True

    def clear_structures(self, refresh=True):
        """Unload structures (new source / reset). Not exposed in the tab UI."""
        if not isinstance(refresh, bool):
            refresh = True
        self._structure_records = []
        self._structure_path = ""
        self._structure_visible = set()
        self._structure_colors = {}
        self._structure_style_seed = {}
        self._structure_style_overrides = {}
        self._structure_inspect_id = None
        for lyr in (
            self.structure_line_layer,
            self.structure_area_layer,
            self.long_structure_layer,
            self.trans_structure_layer,
        ):
            L.release_private(lyr)
        self.structure_line_layer = None
        self.structure_area_layer = None
        self.long_structure_layer = None
        self.trans_structure_layer = None
        if getattr(self, "btn_structures_load", None) is not None:
            self._set_structure_controls_enabled(False)
            chk = getattr(self, "chk_structures_on", None)
            if chk is not None:
                chk.blockSignals(True)
                chk.setChecked(True)
                chk.blockSignals(False)
            self.lbl_structures_file.setText(t("ui.no_structures"))
            self.lbl_structures_file.setToolTip("")
            self.btn_structures_load.setToolTip(
                L.html_tooltip(*t_parts("tip.structures_load"))
            )
        self._rebuild_structure_chips()
        self._rebuild_structure_edit_combo()
        self._set_structure_inspect(None)
        self._refresh_open_3d()
        self._sync_resources_to_qgis()
        if self.source is not None:
            self._apply_site_frame(reset_filter=True, refit=bool(refresh))
        elif refresh:
            self._refresh_canvases()

    def _structures_projected(self):
        """True when a file is loaded and the On switch projects structures."""
        if not getattr(self, "_structure_records", None):
            return False
        chk = getattr(self, "chk_structures_on", None)
        if chk is None:
            return True
        return bool(chk.isChecked())

    def _structure_payload_for_3d(self):
        """Visible structures for the 3D viewer (empty if On is Off).

        ``line``/``curve`` → one open chain (densified). ``area`` → one closed
        ring chain per exterior/hole ring.
        """
        if not self._structures_projected():
            return []
        dark = getattr(self, "ui_theme", "dark") == "dark"
        mono = self._structure_black()
        vis = getattr(self, "_structure_visible", None)
        ranges = self._xyz_filter_ranges()
        styles = self._effective_structure_styles()
        out = []
        for rec in self._structure_records or []:
            rid = rec.get("id")
            if vis is not None and rid not in vis:
                continue
            if not ST.structure_in_xyz(rec, ranges):
                continue
            st = styles.get(str(rid)) or {}
            if mono:
                color = ST._mono_ink(dark)
            else:
                color = QColor(st.get("color") or "#888888")
                if not color.isValid():
                    color = QColor("#888888")
            kind = rec.get("kind") or ST.KIND_LINE
            if kind == ST.KIND_AREA:
                fill_on = bool(st.get("fill", True))
                try:
                    opac = float(st.get("fill_opacity", ST.FILL_OPACITY_DEFAULT))
                except (TypeError, ValueError):
                    opac = ST.FILL_OPACITY_DEFAULT
                opac = max(0.0, min(1.0, opac))
                # Wireframe edges always (outline).
                for pts, closed in ST.area_chains_for_3d(rec):
                    if len(pts) < 2:
                        continue
                    out.append({
                        "points": pts,
                        "color": QColor(color),
                        "kind": ST.KIND_AREA,
                        "closed": bool(closed),
                    })
                # Filled faces when Fill is on (Plan fill → 3D translucent faces).
                if fill_on and opac > 0.0:
                    for outer, holes in ST.area_faces_for_3d(rec):
                        if len(outer) < 3:
                            continue
                        out.append({
                            "face": True,
                            "id": rid,
                            "points": outer,
                            "holes": list(holes or []),
                            "color": QColor(color),
                            "fill_opacity": opac,
                            "kind": ST.KIND_AREA,
                        })
                continue
            if not ST.is_linear_kind(kind):
                continue
            fill_on = bool(st.get("fill", False))
            try:
                opac = float(st.get("fill_opacity", ST.FILL_OPACITY_DEFAULT))
            except (TypeError, ValueError):
                opac = ST.FILL_OPACITY_DEFAULT
            opac = max(0.0, min(1.0, opac))
            # Wireframe: path, or extruded curtain (top + bottom outline).
            for pts, closed in ST.linear_chains_for_3d(rec):
                if len(pts) < 2:
                    continue
                out.append({
                    "points": pts,
                    "color": QColor(color),
                    "kind": kind,
                    "closed": bool(closed),
                })
            # Optional ribbon faces when Fill is on (same rule as areas).
            if fill_on and opac > 0.0:
                for outer, holes in ST.linear_faces_for_3d(rec):
                    if len(outer) < 3:
                        continue
                    out.append({
                        "face": True,
                        "id": rid,
                        "points": outer,
                        "holes": list(holes or []),
                        "color": QColor(color),
                        "fill_opacity": opac,
                        "kind": kind,
                    })
        return out

    def _on_structures_on_toggled(self, *_args):
        if not getattr(self, "_structure_records", None):
            self._sync_resources_to_qgis()
            return
        self._apply_site_frame(reset_filter=False, refit=True)
        self._refresh_canvases()
        self._refresh_open_3d()
        self._sync_resources_to_qgis()

    def _set_structure_controls_enabled(self, on):
        on = bool(on)
        for name in (
            "chk_structures_on",
            "btn_structures_save",
            "btn_structures_all",
            "btn_structures_none",
            "cmb_structure_line",
            "spn_structure_width",
            "spn_structure_fill",
            "chk_structure_black",
            "cmb_structure_edit",
        ):
            w = getattr(self, name, None)
            if w is not None:
                w.setEnabled(on)
        # Edit characteristics follow whether a structure is selected.
        if not on:
            self._set_structure_edit_widgets_enabled(False)

    def _set_structure_edit_widgets_enabled(self, on):
        """Enable colour / fill / width / Reset inside the Edit group."""
        on = bool(on)
        for name in (
            "btn_structure_inspect_color",
            "chk_structure_inspect_fill",
            "spn_structure_inspect_opacity",
            "spn_structure_inspect_width",
            "btn_structure_inspect_reset",
        ):
            w = getattr(self, name, None)
            if w is not None:
                w.setEnabled(on)

    def _structure_line_style(self):
        cmb = getattr(self, "cmb_structure_line", None)
        if cmb is None:
            return ST.LINE_STYLE_SOLID
        data = cmb.currentData()
        return data if data else ST.LINE_STYLE_SOLID

    def _structure_width_mm(self):
        spn = getattr(self, "spn_structure_width", None)
        if spn is None:
            return ST.WIDTH_MM_DEFAULT
        return float(spn.value())

    def _structure_fill_opacity(self):
        spn = getattr(self, "spn_structure_fill", None)
        if spn is None:
            return ST.FILL_OPACITY_DEFAULT
        return float(spn.value())

    def _structure_black(self):
        chk = getattr(self, "chk_structure_black", None)
        if chk is None:
            return False
        return bool(chk.isChecked())

    def _structure_style_globals(self):
        """Global Structure tab defaults (under file seed / session override)."""
        return {
            "width_mm": self._structure_width_mm(),
            "line_style": self._structure_line_style(),
            "fill_opacity": self._structure_fill_opacity(),
        }

    def _effective_structure_styles(self):
        """Merged styles for paint: globals ← file seed ← session overrides."""
        return ST.merge_structure_styles(
            getattr(self, "_structure_records", None) or [],
            seeds=getattr(self, "_structure_style_seed", None) or {},
            overrides=getattr(self, "_structure_style_overrides", None) or {},
            globals_=self._structure_style_globals(),
        )

    def _apply_structure_style(self, refresh=True, for_paper=False):
        line_lyr = getattr(self, "structure_line_layer", None)
        area_lyr = getattr(self, "structure_area_layer", None)
        if line_lyr is None and area_lyr is None:
            return
        # Screen Black: white on Dark chrome. Paper: always black ink.
        dark_ui = (
            False
            if for_paper
            else (getattr(self, "ui_theme", "dark") == "dark")
        )
        mono = self._structure_black()
        styles = self._effective_structure_styles()
        if line_lyr is not None:
            ST.style_line_layer(
                line_lyr, styles=styles, mono=mono, dark_ui=dark_ui
            )
        if area_lyr is not None:
            ST.style_area_layer(
                area_lyr, styles=styles, mono=mono, dark_ui=dark_ui
            )
        # Chip colours follow every loaded id. Distant structures are often
        # outside the XYZ prism until the site frame expands, after chips exist.
        if not for_paper:
            self._structure_colors = self._structure_chip_color_map(
                styles=styles, mono=mono, dark_ui=dark_ui
            )
            self._refresh_structure_chip_styles()
        # Section layers hold line + curve + area cuts — style from features,
        # not a copy of the plan line renderer (area ids would be missing).
        for sec in (
            getattr(self, "long_structure_layer", None),
            getattr(self, "trans_structure_layer", None),
        ):
            if sec is not None:
                ST.style_section_layer(
                    sec, styles=styles, mono=mono, dark_ui=dark_ui
                )
        if refresh:
            self._refresh_canvases()

    def _on_structure_style_changed(self, *_args):
        if not getattr(self, "_structure_records", None):
            return
        self._apply_structure_style(refresh=True)
        self._refresh_structure_chip_styles()
        # Globals may change effective width/opacity for ids without overrides.
        self._sync_structure_inspector()
        self._refresh_open_3d()

    def _structure_kind(self, rid):
        for rec in getattr(self, "_structure_records", None) or []:
            if rec.get("id") == rid:
                return rec.get("kind") or ST.KIND_LINE
        return ST.KIND_LINE

    def _structure_name(self, rid):
        for rec in getattr(self, "_structure_records", None) or []:
            if rec.get("id") == rid:
                return rec.get("name") or str(rid)
        return str(rid) if rid is not None else ""

    def _rebuild_structure_edit_combo(self, select_id=None):
        """Populate Edit → structure selector; keep ``select_id`` when possible."""
        cmb = getattr(self, "cmb_structure_edit", None)
        if cmb is None:
            return
        records = list(self._structure_records or [])
        if select_id is None:
            select_id = getattr(self, "_structure_inspect_id", None)
        cmb.blockSignals(True)
        cmb.clear()
        want = None
        for rec in records:
            rid = rec.get("id")
            if rid is None:
                continue
            name = str(rec.get("name") or "").strip() or str(rid)
            cmb.addItem(f"{rid} · {name}", rid)
            if rid == select_id:
                want = cmb.count() - 1
        if want is None and cmb.count() > 0:
            want = 0
        if want is not None:
            cmb.setCurrentIndex(want)
        cmb.blockSignals(False)

    def _on_structure_edit_combo(self, *_args):
        cmb = getattr(self, "cmb_structure_edit", None)
        if cmb is None:
            return
        rid = cmb.currentData()
        self._set_structure_inspect(rid, sync_only=False)

    def _set_structure_inspect(self, rid, sync_only=False):
        """Select a structure for the Edit group (``None`` clears when unloaded)."""
        if rid is not None:
            try:
                rid = int(rid)
            except (TypeError, ValueError):
                rid = None
            ids = {rec["id"] for rec in (self._structure_records or [])}
            if rid not in ids:
                rid = None
        self._structure_inspect_id = rid
        box = getattr(self, "_structure_inspect_box", None)
        has_records = bool(self._structure_records)
        if box is not None:
            box.setVisible(has_records)
        # Keep the combo in sync when selection comes from a chip.
        cmb = getattr(self, "cmb_structure_edit", None)
        if cmb is not None and has_records:
            cmb.blockSignals(True)
            if rid is None:
                if cmb.count() > 0:
                    cmb.setCurrentIndex(0)
                    rid = cmb.currentData()
                    try:
                        rid = int(rid) if rid is not None else None
                    except (TypeError, ValueError):
                        rid = None
                    self._structure_inspect_id = rid
            else:
                idx = cmb.findData(rid)
                if idx < 0:
                    idx = cmb.findData(int(rid)) if rid is not None else -1
                if idx >= 0:
                    cmb.setCurrentIndex(idx)
            cmb.blockSignals(False)
        if not sync_only:
            self._refresh_structure_chip_styles()
        self._sync_structure_inspector()

    def _sync_structure_inspector(self):
        """Fill Edit widgets from the effective style of the selected id."""
        rid = getattr(self, "_structure_inspect_id", None)
        box = getattr(self, "_structure_inspect_box", None)
        if box is None:
            return
        if not self._structure_records:
            box.hide()
            self._set_structure_edit_widgets_enabled(False)
            return
        box.show()
        if rid is None:
            self._set_structure_edit_widgets_enabled(False)
            return
        styles = self._effective_structure_styles()
        st = dict(styles.get(str(rid)) or {})
        kind = st.get("kind") or self._structure_kind(rid)
        is_area = kind == ST.KIND_AREA
        color = QColor(st.get("color") or "#888888")
        if not color.isValid():
            color = QColor("#888888")
        btn = getattr(self, "btn_structure_inspect_color", None)
        chk = getattr(self, "chk_structure_inspect_fill", None)
        opac = getattr(self, "spn_structure_inspect_opacity", None)
        width = getattr(self, "spn_structure_inspect_width", None)
        reset = getattr(self, "btn_structure_inspect_reset", None)
        widgets = (btn, chk, opac, width, reset)
        for w in widgets:
            if w is not None:
                w.blockSignals(True)
        if btn is not None:
            btn.setEnabled(True)
            btn.setColor(color)
        if reset is not None:
            reset.setEnabled(True)
        if chk is not None:
            chk.setEnabled(is_area)
            chk.setChecked(bool(st.get("fill", is_area)) if is_area else False)
        if opac is not None:
            opac.setEnabled(is_area and bool(st.get("fill", is_area)))
            opac.setValue(float(st.get("fill_opacity", ST.FILL_OPACITY_DEFAULT)))
        if width is not None:
            width.setEnabled(True)
            width.setValue(float(st.get("width_mm", ST.WIDTH_MM_DEFAULT)))
        for w in widgets:
            if w is not None:
                w.blockSignals(False)

    def _patch_structure_override(self, rid, **fields):
        """Merge sparse session override fields for ``rid``."""
        key = str(int(rid))
        store = getattr(self, "_structure_style_overrides", None)
        if store is None:
            store = {}
            self._structure_style_overrides = store
        cur = dict(store.get(key) or {})
        for k, v in fields.items():
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v
        if cur:
            store[key] = cur
        else:
            store.pop(key, None)

    def _on_structure_inspect_changed(self, *_args):
        rid = getattr(self, "_structure_inspect_id", None)
        if rid is None or not self._structure_records:
            return
        kind = self._structure_kind(rid)
        is_area = kind == ST.KIND_AREA
        btn = getattr(self, "btn_structure_inspect_color", None)
        chk = getattr(self, "chk_structure_inspect_fill", None)
        opac = getattr(self, "spn_structure_inspect_opacity", None)
        width = getattr(self, "spn_structure_inspect_width", None)
        patch = {}
        if btn is not None:
            c = btn.color()
            if c.isValid():
                patch["color"] = f"#{c.red():02x}{c.green():02x}{c.blue():02x}"
        if is_area and chk is not None:
            fill_on = bool(chk.isChecked())
            patch["fill"] = fill_on
            if opac is not None:
                patch["fill_opacity"] = float(opac.value()) if fill_on else 0.0
                opac.blockSignals(True)
                opac.setEnabled(fill_on)
                opac.blockSignals(False)
        if width is not None:
            patch["width_mm"] = float(width.value())
        self._patch_structure_override(rid, **patch)
        self._apply_structure_style(refresh=True)
        self._refresh_structure_chip_styles()
        self._refresh_open_3d()
        self._touch_state()

    def _on_structure_inspect_reset(self, *_args):
        rid = getattr(self, "_structure_inspect_id", None)
        if rid is None:
            return
        store = getattr(self, "_structure_style_overrides", None) or {}
        store.pop(str(int(rid)), None)
        self._structure_style_overrides = store
        self._apply_structure_style(refresh=True)
        self._refresh_structure_chip_styles()
        self._sync_structure_inspector()
        self._refresh_open_3d()
        self._touch_state()

    def _ensure_structure_layers(self):
        if self.source is None:
            return
        crs = self.source.crs()
        name = self.source.name()
        if self.structure_line_layer is None:
            self.structure_line_layer = ST.make_plan_line_layer(
                name + " · structures", crs
            )
            L.keep_private(self.structure_line_layer)
        if self.structure_area_layer is None:
            self.structure_area_layer = ST.make_plan_area_layer(
                name + " · structure areas", crs
            )
            L.keep_private(self.structure_area_layer)
        if self.long_structure_layer is None:
            self.long_structure_layer = ST.make_section_layer(
                name + " · XZ structures", crs
            )
            L.keep_private(self.long_structure_layer)
        if self.trans_structure_layer is None:
            self.trans_structure_layer = ST.make_section_layer(
                name + " · YZ structures", crs
            )
            L.keep_private(self.trans_structure_layer)
        # Keep overlay CRS locked to the point cloud.
        if crs is not None and crs.isValid():
            for lyr in (
                self.structure_line_layer,
                self.structure_area_layer,
                self.long_structure_layer,
                self.trans_structure_layer,
            ):
                if lyr is None:
                    continue
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    lyr.setCrs(crs)

    def _rebuild_structure_layers(self, refresh=True):
        if not self._structure_records or self.source is None:
            return
        self._ensure_structure_layers()
        vis = self._structure_visible
        ranges = self._xyz_filter_ranges()
        ST.fill_plan_line_layer(
            self.structure_line_layer,
            self._structure_records,
            visible_ids=vis,
            ranges=ranges,
        )
        ST.fill_plan_area_layer(
            self.structure_area_layer,
            self._structure_records,
            visible_ids=vis,
            ranges=ranges,
        )
        z_s = self._z_stretch()
        prof = self._profile_spec()
        if getattr(self, "_profile_engaged", False) and prof is None:
            L.clear_section(self.long_structure_layer)
            L.clear_section(self.trans_structure_layer)
        else:
            ST.fill_section_layer(
                self.long_structure_layer,
                self._structure_records,
                "long",
                z_stretch=z_s,
                profile=prof,
                visible_ids=vis,
                ranges=ranges,
            )
            ST.fill_section_layer(
                self.trans_structure_layer,
                self._structure_records,
                "trans",
                z_stretch=z_s,
                profile=prof,
                visible_ids=vis,
                ranges=ranges,
            )
        self._apply_structure_style(refresh=refresh)

    def _compact_edit_spin(self, spn, sample):
        """Keep Edit opacity / width spins readable without crowding Fill."""
        spn.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        spn.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        spn.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        fm = spn.fontMetrics()
        try:
            text_w = int(fm.horizontalAdvance(sample))
        except AttributeError:
            text_w = int(fm.width(sample))
        spn.setMinimumWidth(text_w + 16 + 12)
        spn.setMaximumWidth(text_w + 16 + 28)
        line = spn.lineEdit()
        if line is not None:
            line.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )

    def _refit_structure_edit_spins(self):
        opac = getattr(self, "spn_structure_inspect_opacity", None)
        width = getattr(self, "spn_structure_inspect_width", None)
        if opac is not None:
            self._compact_edit_spin(opac, "1.00")
        if width is not None:
            self._compact_edit_spin(width, "4.00 mm")

    def _structure_chip_color_map(self, styles=None, mono=False, dark_ui=False):
        """Paint colour for every loaded structure id (chips / legend fallback)."""
        styles = dict(styles or self._effective_structure_styles() or {})
        cmap = {}
        for rec in getattr(self, "_structure_records", None) or []:
            rid = rec.get("id")
            if rid is None:
                continue
            key = str(rid)
            if mono:
                cmap[key] = QColor(ST._mono_ink(dark_ui))
                continue
            st = dict(styles.get(key) or {})
            color = QColor(st.get("color") or "#888888")
            if not color.isValid():
                color = QColor("#888888")
            cmap[key] = color
        return cmap

    def _structure_chip_color(self, rid):
        """Chip colour from Black / effective style, not the current XYZ paint."""
        colors = getattr(self, "_structure_colors", None) or {}
        color = colors.get(str(rid))
        if color is not None and QColor(color).isValid():
            return QColor(color)
        if self._structure_black():
            dark = getattr(self, "ui_theme", "dark") == "dark"
            return QColor(ST._mono_ink(dark))
        styles = self._effective_structure_styles()
        st = dict(styles.get(str(rid)) or {})
        color = QColor(st.get("color") or "#888888")
        if not color.isValid():
            color = QColor("#888888")
        return color

    def _structure_chip_stylesheet(self, rid, color=None):
        """CSS for one structure chip (colour + selected-inspect ring)."""
        if color is None:
            color = self._structure_chip_color(rid)
        hexcol = css_hex(color)
        selected = rid == getattr(self, "_structure_inspect_id", None)
        ring = UI_THEME.get("accent", "#d97726") if selected else "transparent"
        pad = "0px 5px" if selected else "1px 6px"
        return (
            f"QPushButton {{ background:{hexcol}; color:#fff; text-align:center;"
            f"  font-size:10px; padding:{pad}; border-radius:3px;"
            f"  border:2px solid {ring};"
            f"  min-height:16px; max-height:18px; }}"
            f"QPushButton:checked {{ background:{hexcol}; }}"
            f"QPushButton:!checked {{ background:#5a554e; color:#c8c2b8; }}"
        )

    def _refresh_structure_chip_styles(self):
        for rid, btn in (getattr(self, "_structure_btns", None) or {}).items():
            if btn is None:
                continue
            btn.setStyleSheet(self._structure_chip_stylesheet(rid))

    def _fit_structure_chip_area(self):
        """Shrink/grow the Structures chip scroll to wrapped height (capped)."""
        scroll = getattr(self, "_structure_scroll", None)
        wrap = getattr(self, "structure_wrap", None)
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
        n_btns = len(getattr(self, "_structure_btns", {}) or {})
        if n_btns < 1:
            need = 28
        need = max(28, need + 2)
        cap = 160
        h = min(need, cap)
        scroll.setFixedHeight(h)
        scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if need > cap
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )

    def _rebuild_structure_chips(self):
        layout = getattr(self, "structure_layout", None)
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        self._structure_btns = {}
        for rec in self._structure_records or []:
            rid = rec["id"]
            label = rec["name"] or str(rid)
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(rid in self._structure_visible)
            btn.setToolTip(
                L.html_tooltip(*t_parts("tip.structure_chip", label=label, rid=rid))
            )
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            btn.setStyleSheet(self._structure_chip_stylesheet(rid))
            btn.adjustSize()
            btn.toggled.connect(lambda _on, i=rid: self._on_structure_chip(i))
            btn.clicked.connect(lambda _checked=False, i=rid: self._set_structure_inspect(i))
            layout.addWidget(btn)
            self._structure_btns[rid] = btn
        QTimer.singleShot(0, self._fit_structure_chip_area)

    def _on_structure_chip(self, rid):
        btn = (self._structure_btns or {}).get(rid)
        if btn is None:
            return
        if btn.isChecked():
            self._structure_visible.add(rid)
        else:
            self._structure_visible.discard(rid)
        self._rebuild_structure_layers(refresh=True)
        self._refresh_open_3d()

    def _set_all_structures(self, on):
        if on:
            self._structure_visible = {rec["id"] for rec in self._structure_records}
        else:
            self._structure_visible = set()
        for rid, btn in (self._structure_btns or {}).items():
            btn.blockSignals(True)
            btn.setChecked(on and rid in self._structure_visible)
            btn.blockSignals(False)
        self._rebuild_structure_layers(refresh=True)
        self._refresh_open_3d()

    def load_sample(self):
        path = importer.SAMPLE_CSV
        if not os.path.isfile(path):
            self.notify(t("sample.missing"), level="warning", title=t("title.sample"))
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
            with _qgis_busy(t("busy.loading_sample")):
                layer, skipped, cloud = importer.build_pointz_layer(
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
                self._attach_source(layer, "sample.csv", cloud=cloud)
        except (AttributeError, RuntimeError, TypeError, ValueError, OSError) as exc:
            self.notify(str(exc), level="error", title=t("title.sample"))
            return
        extra = f" ({skipped} rows skipped)" if skipped else ""
        self.notify(t("sample.loaded", n=layer.featureCount(), extra=extra), level="success")
        self._save_plugin_state()

    def _is_user_layer(self, layer):
        if layer is None or not hasattr(layer, "wkbType"):
            return False
        return not layer.customProperty("arsysplotqgis")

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
            self.notify(t("layer.select_first"), level="warning", title=t("title.layer"))
            return
        if (
            QgsWkbTypes.geometryType(layer.wkbType())
            != QgsWkbTypes.GeometryType.PointGeometry
        ):
            self.notify(t("layer.need_point"), level="warning", title=t("title.layer"))
            return
        try:
            with _qgis_busy(t("busy.reading_layer")):
                style = L.imported_layer_style(layer)
                n_est = 0
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    n_est = int(layer.featureCount())
                if PC.wants_lean_load(n_est):
                    # Lean: arrays + empty shell — no attribute-by-attribute clone.
                    gfield = L.guess_group_field(layer)
                    cloud = PC.PointCloudStore.from_layer(layer, gfield)
                    if cloud is None or cloud.n < 1:
                        raise ValueError(t("layer.no_plottable"))
                    shell = L.make_lean_source_shell(
                        layer, extent=cloud.extent(), name=layer.name()
                    )
                    self._attach_source(
                        shell,
                        layer.name(),
                        style=style,
                        cloud=cloud,
                        backend=layer,
                    )
                    skipped = 0
                    attached = shell
                    lean = True
                else:
                    clone, skipped = L.clone_as_private_source(layer)
                    self._attach_source(clone, layer.name(), style=style)
                    attached = clone
                    lean = False
                extra = f" ({skipped} rows skipped)" if skipped else ""
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            self.notify(str(exc), level="error", title=t("title.layer"))
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.iface.setActiveLayer(layer)
        self._legend_layer = layer
        nvec = 0
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            nvec = int(attached.customProperty("arsysplotqgis_vectors") or 0)
        vec_txt = f", {nvec} vectors" if nvec else ""
        n_pts = int(
            getattr(self, "_source_point_total", 0) or attached.featureCount() or 0
        )
        if lean:
            self.notify(t("layer.using_lean", name=layer.name(), n=fmt_int(n_pts)), level="info")
        else:
            self.notify(t("layer.using_copy", name=layer.name(), n=fmt_int(n_pts), vec=vec_txt, extra=extra), level="info")

    def publish_to_qgis(self):
        """Full loaded table → project memory layer (legend). Filters ignored."""
        if self.source is None or not self.source.isValid():
            self.notify(t("to_qgis.need_data"), level="warning", title=t("title.to_qgis"))
            return
        try:
            with _qgis_busy(t("busy.sending_layer")):
                label = ""
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    label = str(
                        self.source.customProperty("arsysplotqgis_file")
                        or self.source.name()
                        or ""
                    )
                if label:
                    label = os.path.splitext(os.path.basename(label))[0] or label
                publish_src = self._materialize_source_for_publish()
                published = L.publish_source_to_project(
                    publish_src,
                    name=label or "ARSYSplot",
                )
                # Lean/backends often carry a single-symbol renderer — push the
                # plugin Group colours / categories onto the public layer.
                self._style_published_layer(published)
        except (AttributeError, RuntimeError, TypeError, ValueError, OSError) as exc:
            self.notify(str(exc), level="error", title=t("title.to_qgis"))
            return
        n_pts = 0
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            n_pts = int(published.featureCount() or 0)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.iface.setActiveLayer(published)
            self.iface.zoomToActiveLayer()
        self.notify(
            t("to_qgis.added", name=published.name(), n=fmt_int(n_pts)),
            level="success",
            title=t("title.to_qgis"),
        )

    def _style_published_layer(self, layer):
        """Apply dock Group field colours / Model to a To QGIS memory layer."""
        if layer is None or not layer.isValid():
            return
        gfield = self.group_field or "material"
        if layer.fields().lookupField(gfield) < 0:
            # Fall back to a field that exists on the published table.
            for cand in ("material", "group", "Material", "Group"):
                if layer.fields().lookupField(cand) >= 0:
                    gfield = cand
                    break
            else:
                return
        values = None
        if getattr(self, "_group_btns", None):
            values = list(self._group_btns)
        cloud = getattr(self, "_point_cloud", None)
        if not values and cloud is not None:
            values = list(getattr(cloud, "group_labels", ()) or ())
        style_cmap, style_shapes = self._style_maps()
        cmap_base = dict(getattr(self, "_imported_cmap", None) or {})
        cmap_base.update(style_cmap)
        if getattr(self, "colors", None):
            cmap_base.update(self.colors)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            L.style_by_group(
                layer,
                gfield,
                size=max(0.0, float(self.point_size)),
                values=values,
                cmap=cmap_base or None,
                shape=self._point_shape(),
                shapes=style_shapes or None,
            )

    def _materialize_source_for_publish(self):
        """Return a feature-bearing layer for To QGIS (lean → backend or re-import)."""
        src = self.source
        if src is not None and src.isValid() and int(src.featureCount() or 0) > 0:
            return src
        backend = getattr(self, "_source_backend", None)
        if backend is not None and backend.isValid():
            # Prefer a private full clone so the project layer stays untouched.
            clone, _skipped = L.clone_as_private_source(backend)
            L.keep_private(clone)
            return clone
        mapping = getattr(self, "_import_mapping_lean", None)
        if mapping and mapping.get("path"):
            layer, _skipped, _cloud = importer.build_pointz_layer(
                mapping["path"],
                mapping["x"],
                mapping["y"],
                mapping.get("z") or "",
                p2x_field=mapping.get("p2x") or "",
                p2y_field=mapping.get("p2y") or "",
                p2z_field=mapping.get("p2z") or "",
                p3x_field=mapping.get("p3x") or "",
                p3y_field=mapping.get("p3y") or "",
                p3z_field=mapping.get("p3z") or "",
                orient_field=mapping.get("orient") or "",
                pendent_field=mapping.get("pendent") or "",
                sheet=mapping.get("sheet") or "",
                lean=False,
            )
            L.keep_private(layer)
            return layer
        raise ValueError(
            "Lean cloud source has no features to publish. "
            "Re-import or use a project layer as the backend."
        )

    def _sync_plan_density_for_export(self):
        """Flush pending Min/Max and restyle Plan raster+isolines as one pair."""
        timer = getattr(self, "_stretch_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        rst, ctr = D.split_pair(self._density.get("plan"))
        if rst is None or not rst.isValid():
            return None, None
        clip_min, clip_max = self._clip_for_raster(rst)
        self._density["plan"] = D.restyle_pair(
            rst,
            ctr,
            self.density_mode,
            int(self.spn_dens_levels.value()),
            max(0.15, self.sld_dens_op.value() / 100.0),
            scheme=self._density_scheme(),
            labels=self._density_labels_on(),
            clip_min=clip_min,
            clip_max=clip_max,
            fill=self.density_fill,
            line_width=self._isoline_width(),
            invert=self._density_invert(),
        )
        return D.split_pair(self._density.get("plan"))

    def publish_density_to_qgis(self):
        """To QGIS: Plan KDE, or Density grid layers while grid is On."""
        grid_on = bool(
            getattr(self, "chk_dens_grid", None)
            and self.chk_dens_grid.isChecked()
        )
        if grid_on:
            self._publish_density_grid_to_qgis()
            return

        rst = self._plan_density_raster()
        if rst is None or not rst.isValid():
            self.notify(t("density.need_plan"), level="warning", title=t("title.density_to_qgis"))
            return
        try:
            with _qgis_busy(t("busy.sending_density")):
                rst, ctr = self._sync_plan_density_for_export()
                if rst is None or not rst.isValid():
                    raise ValueError(
                        "Plan density surface is not ready to export."
                    )
                want_iso = self.density_mode in ("contours", "both")
                if not want_iso:
                    ctr = None
                label = self._profile_source_basename()
                published, published_iso = D.publish_density_to_project(
                    rst,
                    contour=ctr,
                    name=label or "ARSYSplot",
                )
        except (
            AttributeError,
            MemoryError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
        ) as exc:
            self.notify(str(exc), level="error", title=t("title.density_to_qgis"))
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._refresh_density_scale()
            self._refresh_canvases()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.iface.setActiveLayer(published)
            self.iface.zoomToActiveLayer()
        lines = [t("density.added_kde", name=published.name())]
        if published_iso is not None:
            lines.append(t("density.isolines", name=published_iso.name()))
        lines.append(t("density.save_hint"))
        msg = "\n".join(lines)
        self.notify(msg, level="success", title=t("title.density_to_qgis"))

    def _publish_density_grid_to_qgis(self):
        """Density grid On → fill + reticule (± values) in the QGIS legend."""
        cells = getattr(self, "_density_grid_cells", None)
        if not cells:
            self._rebuild_density_grid()
            cells = getattr(self, "_density_grid_cells", None)
        if not cells:
            self.notify(t("density.grid_empty"), level="warning", title=t("title.density_grid_to_qgis"))
            return
        rst = self._plan_density_raster()
        crs = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if rst is not None:
                crs = rst.crs()
        show_vals = bool(
            getattr(self, "chk_dens_grid_values", None)
            and self.chk_dens_grid_values.isChecked()
        )
        try:
            with _qgis_busy(t("busy.sending_density_grid")):
                label = self._profile_source_basename()
                fill_lyr, grid_lyr, values_lyr = DG.publish_grid_to_project(
                    cells,
                    crs=crs,
                    name=label or "ARSYSplot",
                    show_values=show_vals,
                    opacity=max(0.15, self.sld_dens_op.value() / 100.0),
                )
        except (
            AttributeError,
            MemoryError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
        ) as exc:
            self.notify(str(exc), level="error", title=t("title.density_grid_to_qgis"))
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.iface.setActiveLayer(fill_lyr)
            self.iface.zoomToActiveLayer()
        parts = [
            f"“{fill_lyr.name()}” (fill)",
            f"“{grid_lyr.name()}” (reticule)",
        ]
        if values_lyr is not None:
            parts.append(f"“{values_lyr.name()}” (values)")
        msg = (
            t("density.grid_added", parts=", ".join(parts))
            + "\n"
            + t("density.grid_save_hint")
        )
        self.notify(msg, level="success", title=t("title.density_grid_to_qgis"))

    def _profile_is_ready(self):
        return P.profile_ready(
            self._profile_a,
            self._profile_b,
            self._profile_wide_cm,
        )

    def _profile_active(self):
        """True only while Profile is engaged and A/B/Wide are ready."""
        return bool(
            getattr(self, "_profile_engaged", False) and self._profile_is_ready()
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
        return {
            "frame": frame,
            "wide_m": wide_m,
            "projection": P.normalize_projection(
                getattr(self, "_profile_projection", P.PROJECTION_LOCAL)
            ),
        }

    def _reset_section_panes_for_site(self):
        """Leave Profile frame: site X/Z · Y/Z again (before the next LOD pass).

        Clears corridor ``_user_view`` so far/near uses the site overview, not
        the thin profile extent. Zoom LONG/TRANS panes follow the same axes.
        """
        self._profile_refit_pending = False
        self._sections_site_refit_pending = True
        near = getattr(self, "_cloud_near", None)
        if isinstance(near, dict):
            near = dict(near)
            near["long"] = False
            near["trans"] = False
            self._cloud_near = near
        for pane, h_ax, h_lab in (
            (getattr(self, "longp", None), "x", "X"),
            (getattr(self, "transp", None), "y", "Y"),
        ):
            if pane is None:
                continue
            canvas = getattr(pane, "canvas", None)
            if canvas is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    canvas._user_view = False
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pane.h_axis = h_ax
                pane.h_label = h_lab
                if getattr(pane, "overlay", None) is not None:
                    pane.overlay.h_axis = h_ax
                    pane.overlay.h_label = h_lab
        # Open Zoom windows: drop corridor extent + restore section axes.
        for key, win in list(getattr(self, "_zoom_windows", {}).items()):
            pane = getattr(win, "pane", None)
            if pane is None:
                continue
            src = getattr(win, "_source_pane", None)
            if src is getattr(self, "longp", None):
                h_ax, h_lab = "x", "X"
            elif src is getattr(self, "transp", None):
                h_ax, h_lab = "y", "Y"
            else:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pane.h_axis = h_ax
                pane.h_label = h_lab
                if getattr(pane, "overlay", None) is not None:
                    pane.overlay.h_axis = h_ax
                    pane.overlay.h_label = h_lab
            zc = getattr(pane, "canvas", None)
            if zc is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    zc._user_view = False
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                win._cloud_near = False
            if self._has_point_store():
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._sync_cloud_zoom_window(
                        win, preserve_extent=False, force_far=True
                    )


    _OPT_TAB_IDS = (
        "general", "density", "find", "profile", "refits", "structures",
    )
    _OPT_TAB_LEGACY: ClassVar[dict] = {
        "General": "general",
        "Density": "density",
        "Find": "find",
        "Profile": "profile",
        "Refits": "refits",
        "Structures": "structures",
    }

    def _add_opt_tab(self, page, tab_id):
        """Add an Options tab with stable id (tabData) and catalog label."""
        idx = self.opt_tabs.addTab(page, t(f"tab.{tab_id}"))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.opt_tabs.setTabData(idx, tab_id)
        return idx

    def _opt_tab_id(self, index=None):
        """Stable Options tab id (general/density/find/profile/refits)."""
        tabs = getattr(self, "opt_tabs", None)
        if tabs is None:
            return ""
        if index is None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                index = tabs.currentIndex()
        if index is None or int(index) < 0:
            return ""
        data = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            data = tabs.tabData(int(index))
        if data:
            return str(data)
        name = ""
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            name = str(tabs.tabText(int(index)) or "")
        if name in self._OPT_TAB_LEGACY:
            return self._OPT_TAB_LEGACY[name]
        for tid in self._OPT_TAB_IDS:
            if name == t(f"tab.{tid}"):
                return tid
        return name.lower() if name else ""

    def _find_opt_tab_index(self, tab_id):
        tabs = getattr(self, "opt_tabs", None)
        if tabs is None or not tab_id:
            return -1
        want = str(tab_id)
        want_id = self._OPT_TAB_LEGACY.get(want, want.lower() if want else "")
        for i in range(tabs.count()):
            if self._opt_tab_id(i) == want_id:
                return i
        return -1

    def _on_opt_tab_changed(self, index):
        tabs = getattr(self, "opt_tabs", None)
        if tabs is None:
            return
        tab_id = self._opt_tab_id(index)
        # Tab policy:
        #   General / Find  — do not park Density or Profile (leave the view).
        #   Density / Profile / Refits — exclusive modes via _set_view_mode.
        #   General → Redraw — idle (parks Density + Profile).
        if tab_id == "density":
            self._set_view_mode("density", rebuild_density=True)
            self._sync_resources_status()
            return
        if tab_id == "profile":
            self._set_view_mode("profile")
            self._sync_resources_status()
            return
        if tab_id == "refits":
            self._set_view_mode("refits")
            self._sync_resources_status()
            return
        if tab_id == "structures":
            self._set_view_mode("structures")
            self._sync_resources_status()
            return
        # Leaving Profile while still picking: drop the Plan cue only.
        if self._profile_picking and tab_id != "profile":
            self._stop_profile_pick()
            self._set_plan_profile_cue(None)
        self._sync_resources_status()

    def _kde_off(self):
        """Drop KDE layers only — never touch global Draw."""
        self.density_on = False
        self._density_sampled = False
        self._density_quiet = False
        self._clear_density_grid_overlay()  # Phase 2 removable
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._deactivate_density_grid()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._drop_cloud_density_inputs()
        self._sync_density_controls()
        self._drop_density_layers()
        self._refresh_density_scale()
        self._sync_resources_status()

    def _profile_cut_off(self):
        """Hide profile cut; keep A, B and Wide. Restore site section frames.

        Returns True only when a **ready** profile was parked (LONG/TRANS were
        in corridor/UV space). Engaged-but-incomplete (Pick A…) does not force
        a site re-fit — that path was yanking lean panes to a bogus (0,1) home.
        """
        self._stop_profile_pick()
        self._set_plan_profile_cue(None)
        was = bool(getattr(self, "_profile_engaged", False))
        was_ready = bool(was and self._profile_is_ready())
        if not was:
            self._apply_profile_visuals()
            return False
        self._profile_engaged = False
        self._reset_profile_autostretch()
        if was_ready:
            self._reset_section_panes_for_site()
        else:
            self._profile_refit_pending = False
            self._sections_site_refit_pending = False
        self._update_profile_ui()
        self._apply_profile_visuals()
        return was_ready

    def _set_view_mode(self, mode, rebuild_density=False):
        """Central exclusive-view switch: idle | density | profile | refits | structures.

        Draw (display_mode) is global and never forked per view. Density may
        use ``_density_quiet`` to hide symbols in Density only (first open),
        without changing the global Draw.
        General / Find do not call this (they leave the exclusive mode alone).
        """
        mode = str(mode or "idle").strip().lower()
        if mode not in ("idle", "density", "profile", "refits", "structures"):
            mode = "idle"
        prev = getattr(self, "_view_mode", "idle") or "idle"

        if mode == "density" and self.source is None:
            mode = "idle"

        # Same mode: Density rebuilds; Profile re-engages; Refits/idle repair.
        if mode == prev:
            if mode == "density":
                if self.source is None:
                    return
                self.density_on = True
                if not self._dens_params_user:
                    self._auto_density_params(rebuild=False)
                self._sync_density_controls()
                if rebuild_density:
                    self._rebuild_density()
                self._refresh_open_3d()
                self._sync_resources_to_qgis()
            elif mode == "profile":
                if self.density_on:
                    self._kde_off()
                self._profile_engaged = True
                self._sync_profile_spins_from_state()
                self._update_profile_ui()
                self._apply_profile_visuals()
                if self.source is not None and self._profile_is_ready():
                    self._profile_refit_pending = True
                    self._apply_filters_now()
                elif self.source is not None:
                    self._refresh_canvases()
                self._refresh_open_3d()
                self._sync_resources_to_qgis()
                # Resume Pick A/B cue after leaving via General / Find.
                if self.source is None or self._profile_is_ready():
                    self._set_plan_profile_cue(None)
                elif self._profile_a is None:
                    self._start_profile_pick("A")
                elif self._profile_b is None:
                    self._start_profile_pick("B")
            elif mode in ("refits", "structures", "idle"):
                leaked = bool(
                    self.density_on
                    or getattr(self, "_profile_engaged", False)
                )
                if leaked:
                    self._kde_off()
                    left_prof = self._profile_cut_off()
                    if prev == "density" or leaked:
                        self._sync_draw_buttons()
                    if self.source is not None:
                        self._apply_filters_now()
                        if left_prof:
                            self._refit_site_section_frames()
                    else:
                        self._refresh_canvases()
                else:
                    self._refresh_canvases()
                self._refresh_open_3d()
                self._sync_resources_to_qgis()
            return

        need_filter = False
        if mode == "density":
            if self._profile_cut_off():
                need_filter = True
            self._view_mode = "density"
            self.density_on = True
            # Entering Density: hide point/vector symbols (chrome → None) without
            # rewriting global display_mode. User Draw picks clear quiet.
            self._density_quiet = True
            self._density_auto_none_pending = False
            self._sync_draw_buttons()
            # Default Show for a Density session: heatmap + isolines.
            self.density_mode = "both"
            self._deactivate_density_grid()
            if not self._dens_params_user:
                self._auto_density_params(rebuild=False)
            self._sync_density_controls()
            if need_filter and self.source is not None:
                self._apply_filters_now()
                self._refit_site_section_frames()
                self._rebuild_density(refresh=False)
                self._refresh_canvases()
            else:
                self._rebuild_density()
            self._refresh_open_3d()
            self._sync_resources_to_qgis()
            return

        if mode == "profile":
            self._kde_off()
            self._view_mode = "profile"
            # After leaving Density, button chrome follows global Draw again.
            if prev == "density":
                self._sync_draw_buttons()
            self._profile_engaged = True
            self._profile_refit_pending = True
            self._sync_profile_spins_from_state()
            self._update_profile_ui()
            self._apply_profile_visuals()
            if self.source is not None:
                self._apply_filters_now()
            else:
                self._refresh_canvases()
            self._refresh_open_3d()
            self._sync_resources_to_qgis()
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
            return

        # refits | structures | idle — park KDE + profile cut; restore site LONG/TRANS.
        was_density = bool(
            prev == "density" or self.density_on
        )
        self._kde_off()
        left_profile = self._profile_cut_off()
        self._view_mode = mode
        if was_density:
            self._sync_draw_buttons()
        if self.source is not None and (left_profile or was_density):
            self._apply_filters_now()
            if left_profile:
                self._refit_site_section_frames()
        elif self.source is not None:
            # Idle→Refits with no parked mode: still refresh layer stack.
            self._refresh_canvases()
        else:
            self._refresh_canvases()
        self._refresh_open_3d()
        self._sync_resources_to_qgis()

    def _profile_turn_density_off(self):
        """Profile picks/edits: park KDE without re-entering the tab switch."""
        if not self.density_on:
            if getattr(self, "_view_mode", None) == "density":
                self._view_mode = "profile"
            return
        self._kde_off()
        if getattr(self, "_view_mode", None) == "density":
            self._view_mode = "profile"
        self._refresh_canvases()
        self._refresh_open_3d()

    def _on_redraw_loaded(self):
        """General → Redraw: park Density and Profile; show loaded data."""
        self._clear_find_selection(keep_query=True)
        self._set_view_mode("idle")

    def _on_file_info(self):
        """General → File info: read-only report of the loaded point source."""
        if self.source is None or not self.source.isValid():
            self.notify(t("file_info.need_data"), level="warning", title=t("title.file_info"))
            return
        SI.show_source_info(self, self)

    def _engage_density_mode(self):
        """Back-compat: Density tab / restore after Load."""
        self._set_view_mode("density", rebuild_density=True)

    def _engage_profile_mode(self):
        """Back-compat: Profile tab."""
        self._set_view_mode("profile")

    def _start_profile_pick(self, which):
        if self.source is None:
            return
        which = "A" if str(which).upper() == "A" else "B"
        self._profile_engaged = True
        self._profile_turn_density_off()
        if getattr(self, "_view_mode", None) != "profile":
            self._view_mode = "profile"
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

    def _on_profile_endpoint_drag(self, which, data_x, data_y, phase):
        """Live-move A or B on Plan; rebuild LONG/TRANS when the drag ends.

        Coordinates are data metres (same Flip contract as Pick / paint).
        """
        which = "A" if str(which).upper() == "A" else "B"
        try:
            x, y = float(data_x), float(data_y)
        except (TypeError, ValueError):
            return
        if which == "A":
            self._profile_a = (x, y)
        else:
            self._profile_b = (x, y)
        self._profile_engaged = True
        self._sync_profile_spins_from_state()
        # Plan band follows the mouse. LONG/TRANS marks + axis labels wait for
        # release — otherwise A/B jump while section points still show the old cut.
        if phase != "end":
            self._apply_profile_visuals(sections=False)
            return
        self._profile_turn_density_off()
        self._update_profile_ui()
        if self._profile_is_ready() and self.source is not None:
            # Rebuild points first, then marks/axes from the same A/B.
            self._profile_refit_pending = True
            self._apply_filters_now()
        else:
            self._apply_profile_visuals(sections=True)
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
                self._profile_refit_pending = True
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
            self._profile_refit_pending = True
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
            self._profile_refit_pending = True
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
                self._profile_refit_pending = True
                self._apply_filters_now()

    def _count_profile_points(self):
        if not self._profile_is_ready():
            return 0
        a, b = self._profile_a, self._profile_b
        frame = P.segment_frame(a[0], a[1], b[0], b[1])
        wide_m = P.cm_to_m(self._profile_wide_cm)
        if frame is None:
            return 0
        if self._has_point_store():
            cloud = self._point_cloud
            mask = getattr(self, "_cloud_mask", None)
            if mask is None:
                import numpy as np
                mask = np.ones(cloud.n, dtype=bool)
            cm = cloud.corridor_mask(mask, frame, wide_m)
            return int(cm.sum()) if cm is not None else 0
        src = self.source
        if src is None:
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
                t("ui.profile_pick_follow", point=self._profile_picking)
            )
            return
        if self._profile_is_ready():
            n = self._count_profile_points()
            lab.setText(
                t(
                    "ui.profile_ready",
                    n=n,
                    plural="" if n == 1 else "s",
                )
            )
        elif self._profile_a is None and self._profile_b is None:
            lab.setText(t("ui.profile_pick_ab"))
        elif self._profile_b is None:
            lab.setText(t("ui.profile_pick_b"))
        else:
            lab.setText(t("ui.profile_too_close"))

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
        self._sync_resources_to_qgis()

    def _style_resources_qgis_menu(self):
        """Theme Resources → To QGIS popup + menu-button chrome."""
        menu = getattr(self, "_menu_res_qgis", None)
        btn = getattr(self, "btn_res_to_qgis", None)
        if menu is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                menu.setObjectName("arsysPopupMenu")
                menu.setStyleSheet(popup_menu_css())
                pal = _theme_palette()
                menu.setPalette(pal)
                menu.setAutoFillBackground(True)
        if btn is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                btn.setStyleSheet(resources_menu_button_css())
                ink = UI_THEME.get("ink", "#fff5e6")
                name = getattr(btn, "_arsys_icon", None)
                if name:
                    btn.setIcon(_themed_icon(name, ink, btn.iconSize().width() or 12))

    def _sync_resources_to_qgis(self):
        """Enable Resources → To QGIS when data is loaded."""
        btn = getattr(self, "btn_res_to_qgis", None)
        if btn is None:
            return
        ready = bool(
            self.source is not None
            and self.source.isValid()
        )
        btn.setEnabled(ready)

    def _rebuild_resources_to_qgis_menu(self):
        """Rebuild mode-aware To QGIS menu just before it opens."""
        menu = getattr(self, "_menu_res_qgis", None)
        if menu is None:
            return
        menu.clear()
        self._style_resources_qgis_menu()
        has_data = bool(
            self.source is not None and self.source.isValid()
        )
        mode = str(getattr(self, "_view_mode", "idle") or "idle").lower()

        def _add(label, slot, enabled=True, tip=None):
            act = QAction(label, menu)
            act.setEnabled(bool(enabled) and has_data)
            if tip:
                act.setToolTip(tip)
            act.triggered.connect(slot)
            menu.addAction(act)
            return act

        _add(t("ui.qgis_full_table"), self.publish_to_qgis, has_data)
        menu.addSeparator()

        if mode == "density":
            grid_on = bool(
                getattr(self, "chk_dens_grid", None)
                and self.chk_dens_grid.isChecked()
            )
            dens_label = (
                t("ui.qgis_density_grid")
                if grid_on
                else t("ui.qgis_density_kde")
            )
            rst = self._plan_density_raster() if has_data else None
            dens_ok = bool(
                has_data
                and (
                    (grid_on and getattr(self, "_density_grid_cells", None))
                    or (
                        not grid_on
                        and rst is not None
                        and rst.isValid()
                    )
                )
            )
            if grid_on and dens_ok is False and has_data:
                # Allow click to rebuild/notify via publish path.
                dens_ok = True
            _add(
                dens_label,
                self.publish_density_to_qgis,
                dens_ok,
                L.html_tooltip(*t_parts("tip.density_to_qgis")),
            )
            return

        if mode == "profile":
            ready = bool(has_data and self._profile_is_ready())
            _add(
                t("ui.profile_qgis_long"),
                lambda: self._publish_profile_sections("long"),
                ready,
            )
            _add(
                t("ui.profile_qgis_trans"),
                lambda: self._publish_profile_sections("trans"),
                ready,
            )
            _add(
                t("ui.profile_qgis_both"),
                lambda: self._publish_profile_sections("both"),
                ready,
            )
            return

        if mode == "refits":
            ready = bool(
                has_data
                and getattr(self, "_refit_records", None)
                and (
                    getattr(self, "chk_refits_on", None) is None
                    or self.chk_refits_on.isChecked()
                )
            )
            _add(
                t("ui.qgis_plan"),
                lambda: self._publish_refit_views("plan"),
                ready,
            )
            _add(
                t("ui.qgis_long"),
                lambda: self._publish_refit_views("long"),
                ready,
            )
            _add(
                t("ui.qgis_trans"),
                lambda: self._publish_refit_views("trans"),
                ready,
            )
            _add(
                t("ui.qgis_all_views"),
                lambda: self._publish_refit_views("all"),
                ready,
            )
            return

        if mode == "structures":
            ready = bool(
                has_data
                and getattr(self, "_structure_records", None)
                and (
                    getattr(self, "chk_structures_on", None) is None
                    or self.chk_structures_on.isChecked()
                )
            )
            _add(
                t("ui.qgis_plan"),
                lambda: self._publish_structure_views("plan"),
                ready,
            )
            _add(
                t("ui.qgis_long"),
                lambda: self._publish_structure_views("long"),
                ready,
            )
            _add(
                t("ui.qgis_trans"),
                lambda: self._publish_structure_views("trans"),
                ready,
            )
            _add(
                t("ui.qgis_all_views"),
                lambda: self._publish_structure_views("all"),
                ready,
            )
            return

        # General / idle — publish filtered Plan / LONG / TRANS display layers.
        _add(
            t("ui.qgis_plan"),
            lambda: self._publish_view_layers("plan"),
            has_data,
        )
        _add(
            t("ui.qgis_long"),
            lambda: self._publish_view_layers("long"),
            has_data,
        )
        _add(
            t("ui.qgis_trans"),
            lambda: self._publish_view_layers("trans"),
            has_data,
        )
        _add(
            t("ui.qgis_all_views"),
            lambda: self._publish_view_layers("all"),
            has_data,
        )

    def _sync_profile_export_box(self, ready=None):
        """Resources → Profile export CSV + Projection while Profile is engaged."""
        if ready is None:
            ready = self._profile_is_ready()
        show = bool(getattr(self, "_profile_engaged", False))
        box = getattr(self, "_profile_export_box", None)
        if box is not None:
            box.setVisible(show)
        btn = getattr(self, "btn_profile_csv", None)
        if btn is not None:
            btn.setEnabled(bool(ready) and self.source is not None)
        proj_box = getattr(self, "_profile_proj_box", None)
        if proj_box is not None:
            proj_box.setVisible(show)
            if show:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._sync_resources_tool_row()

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
            self.notify(t("profile.need_data"), level="warning", title=t("title.export_csv"))
            return
        spec = self._profile_spec()
        if spec is None:
            self.notify(t("profile.need_ab"), level="warning", title=t("title.export_csv"))
            return
        from datetime import date

        suggested = (
            f"{self._profile_source_basename()}_SelectedProfile_"
            f"{date.today().strftime('%Y%m%d')}.csv"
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
        extra = [
            "X",
            "Y",
            "Z",
            "dist_AB",
            "offset",
            f"plan_{plan_axis.upper()}",
        ]
        n = 0
        lean_store = bool(self._is_lean_source() and self._has_point_store())
        try:
            with open(path, "w", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                if lean_store:
                    cloud = self._point_cloud
                    mask = getattr(self, "_cloud_mask", None)
                    idxs = cloud.corridor_indices(mask, frame, wide_m)
                    # Indexed attrs + group + p1*
                    fields = ["p1x", "p1y", "p1z", self.group_field or "material"]
                    for key in (cloud.find_cols or {}):
                        if key not in fields:
                            fields.append(key)
                    writer.writerow(fields + extra)
                    gfield = self.group_field or "material"
                    for i in idxs:
                        i = int(i)
                        x = float(cloud.x[i])
                        y = float(cloud.y[i])
                        z = float(cloud.z[i])
                        uv = P.to_uv(x, y, frame)
                        if uv is None:
                            continue
                        u, v = uv
                        h = P.long_h_from_uv(u, frame)
                        if h is None:
                            continue
                        attrs = cloud.attrs_at(i, group_field=gfield)
                        row = [attrs.get(name, "") for name in fields]
                        row.extend([x, y, z, u, v, h])
                        writer.writerow(row)
                        n += 1
                else:
                    fields = [f.name() for f in self.source.fields()]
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
            self.notify(str(exc), level="error", title=t("title.export_csv"))
            return
        self.notify(t("profile.csv_wrote", n=n, plural='' if n == 1 else 's', name=os.path.basename(path)), level="success")

    def _visible_store_indices(self):
        """Indices currently passing Group ∩ XYZ filters (or all if no mask)."""
        import numpy as np

        cloud = getattr(self, "_point_cloud", None)
        if cloud is None or int(getattr(cloud, "n", 0) or 0) < 1:
            return None
        mask = getattr(self, "_cloud_mask", None)
        if mask is None:
            return np.arange(int(cloud.n), dtype=np.int64)
        return np.flatnonzero(np.asarray(mask, dtype=bool))

    def _resolve_view_layer_for_publish(self, which):
        """Return ``(layer, ephemeral)`` for General Plan / LONG / TRANS → QGIS.

        Always materialise from the PointCloudStore with the current Group ∩
        XYZ mask when the store is available (works for lean shells and avoids
        memory-provider ``featureCount``/subset mismatches). Ephemeral layers
        must be released after publish. Without a store, fall back to the
        private source / section panes.
        """
        which = str(which or "").lower()
        src = self.source
        cloud = getattr(self, "_point_cloud", None)
        gfield = self.group_field or "material"

        idxs = self._visible_store_indices()
        if (
            idxs is not None
            and len(idxs) > 0
            and cloud is not None
            and src is not None
            and src.isValid()
        ):
            crs = src.crs()
            fields = src.fields()
            z_s = self._z_stretch()
            if which == "plan":
                lyr = L.make_lod_plan_layer("arsys-pub-plan", crs, fields)
                L.keep_private(lyr)
                PC.fill_plan_layer(lyr, cloud, idxs, group_field=gfield)
                return lyr, True
            if which == "long":
                lyr = L.make_section_layer("arsys-pub-long", crs, fields)
                L.keep_private(lyr)
                PC.fill_section_layer(
                    lyr, cloud, idxs, "long", z_stretch=z_s, group_field=gfield
                )
                return lyr, True
            if which == "trans":
                lyr = L.make_section_layer("arsys-pub-trans", crs, fields)
                L.keep_private(lyr)
                PC.fill_section_layer(
                    lyr, cloud, idxs, "trans", z_stretch=z_s, group_field=gfield
                )
                return lyr, True
            return None, False

        # No store / empty filter — last-resort pane layers or source.
        if which == "plan" and src is not None and src.isValid():
            return src, False
        if which == "long":
            lyr = getattr(self, "long_layer", None)
            if L.layer_alive(lyr):
                return lyr, False
        if which == "trans":
            lyr = getattr(self, "trans_layer", None)
            if L.layer_alive(lyr):
                return lyr, False
        return None, False

    def _publish_view_layers(self, which="all"):
        """General mode: publish filtered Plan / LONG / TRANS display layers."""
        if self.source is None or not self.source.isValid():
            self.notify(t("to_qgis.need_data"), level="warning", title=t("title.to_qgis"))
            return
        which = str(which or "all").lower()
        want = {
            "plan": which in ("plan", "all", "both"),
            "long": which in ("long", "all", "both"),
            "trans": which in ("trans", "all", "both"),
        }
        if not any(want.values()):
            want = {"plan": True, "long": True, "trans": True}
        base = self._profile_source_basename()
        jobs = []
        if want["plan"]:
            jobs.append(("plan", f"{base} · Plan", "view_plan"))
        if want["long"]:
            jobs.append(("long", f"{base} · LONG", "view_long"))
        if want["trans"]:
            jobs.append(("trans", f"{base} · TRANS", "view_trans"))
        published = []
        errors = []
        try:
            with _qgis_busy(t("busy.sending_layer")):
                for key, name, kind in jobs:
                    lyr, ephemeral = self._resolve_view_layer_for_publish(key)
                    try:
                        if not L.layer_alive(lyr):
                            errors.append(t("layer.section_empty"))
                            continue
                        n = 0
                        with suppress(
                            AttributeError, RuntimeError, TypeError, ValueError
                        ):
                            n = int(lyr.featureCount() or 0)
                        if n < 1:
                            errors.append(t("layer.section_empty"))
                            continue
                        pub = L.publish_vector_to_project(
                            lyr, name=name, kind=kind
                        )
                        # Ephemeral store fills have no dock renderer (esp.
                        # LONG/TRANS in Far) — always push Group colours.
                        with suppress(
                            AttributeError,
                            RuntimeError,
                            TypeError,
                            ValueError,
                        ):
                            self._style_published_layer(pub)
                        published.append(pub)
                    finally:
                        if ephemeral and lyr is not None:
                            with suppress(
                                AttributeError,
                                RuntimeError,
                                TypeError,
                                ValueError,
                            ):
                                L.release_private(lyr)
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            self.notify(str(exc), level="error", title=t("title.to_qgis"))
            return
        if not published:
            self.notify(
                errors[0] if errors else t("to_qgis.nothing"),
                level="warning",
                title=t("title.to_qgis"),
            )
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.iface.setActiveLayer(published[0])
            self.iface.zoomToActiveLayer()
        names = ", ".join(f"“{lyr.name()}”" for lyr in published)
        self.notify(t("to_qgis.sections_added", names=names), level="success")

    def _publish_profile_sections(self, which="both"):
        """Add Profile LONG and/or TRANS section layers to the QGIS project."""
        if self.source is None or not self.source.isValid():
            self.notify(t("to_qgis.need_data"), level="warning", title=t("title.to_qgis"))
            return
        if not self._profile_is_ready():
            self.notify(
                t("to_qgis.need_profile"), level="warning", title=t("title.to_qgis")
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
            _la, long_axis, _ta, trans_axis = P.section_axis_labels(
                spec["frame"],
                projection=spec.get("projection"),
            )
        base = self._profile_source_basename()
        published = []
        try:
            with _qgis_busy(t("busy.sending_profile")):
                if want_long:
                    lyr = getattr(self, "long_layer", None)
                    if lyr is None or not lyr.isValid() or lyr.featureCount() < 1:
                        raise ValueError(t("profile.long_empty"))
                    published.append(
                        L.publish_vector_to_project(
                            lyr,
                            name=f"{base} · Profile LONG ({long_axis}/Z)",
                        )
                    )
                if want_trans:
                    lyr = getattr(self, "trans_layer", None)
                    if lyr is None or not lyr.isValid() or lyr.featureCount() < 1:
                        raise ValueError(t("profile.trans_empty"))
                    published.append(
                        L.publish_vector_to_project(
                            lyr,
                            name=f"{base} · Profile TRANS ({trans_axis}/Z)",
                        )
                    )
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            self.notify(str(exc), level="error", title=t("title.to_qgis"))
            return
        if not published:
            self.notify(t("to_qgis.nothing"), level="warning", title=t("title.to_qgis"))
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.iface.setActiveLayer(published[0])
            self.iface.zoomToActiveLayer()
        names = ", ".join(f"“{lyr.name()}”" for lyr in published)
        self.notify(t("to_qgis.sections_added", names=names), level="success")

    def _publish_refit_views(self, which="all"):
        """Add Refits Plan / LONG / TRANS layers plus companion record layers."""
        if self.source is None or not self.source.isValid():
            self.notify(t("to_qgis.need_data"), level="warning", title=t("title.to_qgis"))
            return
        if not getattr(self, "_refit_records", None):
            self.notify(
                t("to_qgis.need_refits"), level="warning", title=t("title.to_qgis")
            )
            return
        which = str(which or "all").lower()
        want = {
            "plan": which in ("plan", "all", "both"),
            "long": which in ("long", "all", "both"),
            "trans": which in ("trans", "all", "both"),
        }
        if not any(want.values()):
            want = {"plan": True, "long": True, "trans": True}
        # Ensure panes match current chips / filters before cloning.
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._rebuild_refit_layers(refresh=False)
        base = self._profile_source_basename()
        view_names = {
            "plan": f"{base} · Plan",
            "long": f"{base} · LONG",
            "trans": f"{base} · TRANS",
        }
        refit_jobs = []
        if want["plan"]:
            refit_jobs.append(
                ("plan", getattr(self, "refit_layer", None), f"{base} · Refits Plan")
            )
        if want["long"]:
            refit_jobs.append(
                ("long", getattr(self, "long_refit_layer", None), f"{base} · Refits LONG")
            )
        if want["trans"]:
            refit_jobs.append(
                (
                    "trans",
                    getattr(self, "trans_refit_layer", None),
                    f"{base} · Refits TRANS",
                )
            )
        published = []
        errors = []
        try:
            with _qgis_busy(t("busy.sending_refits")):
                for key, lyr, name in refit_jobs:
                    # Companion excavation records for this view (not orphan refits).
                    rec, ephemeral = self._resolve_view_layer_for_publish(key)
                    try:
                        if L.layer_alive(rec):
                            n_rec = 0
                            with suppress(
                                AttributeError, RuntimeError, TypeError, ValueError
                            ):
                                n_rec = int(rec.featureCount() or 0)
                            if n_rec > 0:
                                pub_rec = L.publish_vector_to_project(
                                    rec,
                                    name=view_names[key],
                                    kind=f"view_{key}",
                                )
                                # Plan/LONG/TRANS fills from the store are
                                # unstyled; Far leaves section panes empty so
                                # the clone has no Group renderer → black dots.
                                with suppress(
                                    AttributeError,
                                    RuntimeError,
                                    TypeError,
                                    ValueError,
                                ):
                                    self._style_published_layer(pub_rec)
                                published.append(pub_rec)
                    finally:
                        if ephemeral and rec is not None:
                            with suppress(
                                AttributeError, RuntimeError, TypeError, ValueError
                            ):
                                L.release_private(rec)

                    if not L.layer_alive(lyr):
                        errors.append(t("refits.view_empty"))
                        continue
                    n = 0
                    with suppress(
                        AttributeError, RuntimeError, TypeError, ValueError
                    ):
                        n = int(lyr.featureCount() or 0)
                    if n < 1:
                        errors.append(t("refits.view_empty"))
                        continue
                    published.append(
                        L.publish_vector_to_project(
                            lyr, name=name, kind="refits"
                        )
                    )
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            self.notify(str(exc), level="error", title=t("title.to_qgis"))
            return
        if not published:
            self.notify(
                errors[0] if errors else t("to_qgis.nothing"),
                level="warning",
                title=t("title.to_qgis"),
            )
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.iface.setActiveLayer(published[0])
            self.iface.zoomToActiveLayer()
        names = ", ".join(f"“{lyr.name()}”" for lyr in published)
        self.notify(t("refits.views_added", names=names), level="success")

    def _publish_structure_views(self, which="all"):
        """Add Structures Plan (lines + areas) / LONG / TRANS layers to QGIS."""
        if self.source is None or not self.source.isValid():
            self.notify(t("to_qgis.need_data"), level="warning", title=t("title.to_qgis"))
            return
        if not getattr(self, "_structure_records", None):
            self.notify(
                t("to_qgis.need_structures"), level="warning", title=t("title.to_qgis")
            )
            return
        which = str(which or "all").lower()
        want = {
            "plan": which in ("plan", "all", "both"),
            "long": which in ("long", "all", "both"),
            "trans": which in ("trans", "all", "both"),
        }
        if not any(want.values()):
            want = {"plan": True, "long": True, "trans": True}
        # Ensure layers match current chips / filters before cloning.
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._rebuild_structure_layers(refresh=False)
        base = self._profile_source_basename()
        jobs = []
        if want["plan"]:
            jobs.append(
                (getattr(self, "structure_line_layer", None), f"{base} · Structures Plan")
            )
            jobs.append(
                (
                    getattr(self, "structure_area_layer", None),
                    f"{base} · Structures Plan (areas)",
                )
            )
        if want["long"]:
            jobs.append(
                (
                    getattr(self, "long_structure_layer", None),
                    f"{base} · Structures LONG",
                )
            )
        if want["trans"]:
            jobs.append(
                (
                    getattr(self, "trans_structure_layer", None),
                    f"{base} · Structures TRANS",
                )
            )
        published = []
        errors = []
        try:
            with _qgis_busy(t("busy.sending_structures")):
                for lyr, name in jobs:
                    if not L.layer_alive(lyr):
                        errors.append(t("structures.view_empty"))
                        continue
                    n = 0
                    with suppress(
                        AttributeError, RuntimeError, TypeError, ValueError
                    ):
                        n = int(lyr.featureCount() or 0)
                    if n < 1:
                        errors.append(t("structures.view_empty"))
                        continue
                    published.append(
                        L.publish_vector_to_project(
                            lyr, name=name, kind="structures"
                        )
                    )
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            self.notify(str(exc), level="error", title=t("title.to_qgis"))
            return
        if not published:
            self.notify(
                errors[0] if errors else t("to_qgis.nothing"),
                level="warning",
                title=t("title.to_qgis"),
            )
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.iface.setActiveLayer(published[0])
            self.iface.zoomToActiveLayer()
        names = ", ".join(f"\u201c{lyr.name()}\u201d" for lyr in published)
        self.notify(t("structures.views_added", names=names), level="success")

    def _sync_profile_section_axes(self):
        """Set LONG/TRANS h_axis / titles for the current projection.

        Must run **before** Fit / whole-metre snap. Local U/V are not planar
        site axes — if Fit still sees ``x``/``y``, ±Wide/2 gets snapped to
        whole metres and TRANS V looks absurd vs reality.
        """
        longp = getattr(self, "longp", None)
        transp = getattr(self, "transp", None)
        engaged = bool(getattr(self, "_profile_engaged", False))
        ready = bool(engaged and self._profile_is_ready())
        if engaged and ready:
            proj = P.normalize_projection(
                getattr(self, "_profile_projection", P.PROJECTION_LOCAL)
            )
            long_ax, long_lab, trans_ax, trans_lab = "x", "X", "y", "Y"
            spec = self._profile_spec()
            if spec is not None:
                long_ax, long_lab, trans_ax, trans_lab = P.section_axis_labels(
                    spec["frame"], projection=proj
                )
            if longp is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    longp._title_lab.setText(t("ui.long_title_axis", axis=long_lab))
                    longp.h_axis = long_ax
                    longp.h_label = long_lab
                    if getattr(longp, "overlay", None) is not None:
                        longp.overlay.h_axis = long_ax
                        longp.overlay.h_label = long_lab
            if transp is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    transp._title_lab.setText(t("ui.trans_title_axis", axis=trans_lab))
                    transp.h_axis = trans_ax
                    transp.h_label = trans_lab
                    if getattr(transp, "overlay", None) is not None:
                        transp.overlay.h_axis = trans_ax
                        transp.overlay.h_label = trans_lab
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._propagate_plan_axis_flip(apply=False)
            return
        if longp is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                longp._title_lab.setText(t("ui.long_title"))
                longp.h_axis = "x"
                longp.h_label = "X"
                if getattr(longp, "overlay", None) is not None:
                    longp.overlay.h_axis = "x"
                    longp.overlay.h_label = "X"
        if transp is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                transp._title_lab.setText(t("ui.trans_title"))
                transp.h_axis = "y"
                transp.h_label = "Y"
                if getattr(transp, "overlay", None) is not None:
                    transp.overlay.h_axis = "y"
                    transp.overlay.h_label = "Y"
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._propagate_plan_axis_flip(apply=False)

    def _apply_profile_visuals(self, sections=True):
        """Profile overlay on Plan (+ LONG/TRANS titles/A/B when ``sections``).

        Pass ``sections=False`` while dragging A/B on Plan so the green band
        follows the mouse without moving LONG/TRANS marks ahead of the points.
        """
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
        long_marks = ()
        trans_marks = ()
        if sections:
            proj = P.normalize_projection(
                getattr(self, "_profile_projection", P.PROJECTION_LOCAL)
            )
            if engaged and ready and a is not None and b is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    long_marks, trans_marks = P.section_endpoint_marks(
                        a, b, projection=proj
                    )
            # Titles + h_axis (Local U/V or Hybrid X/Y) — shared with Fit path.
            self._sync_profile_section_axes()
            if longp is not None and getattr(longp, "overlay", None) is not None:
                longp.overlay.set_profile_section_marks(
                    long_marks if engaged and ready else None
                )
            if transp is not None and getattr(transp, "overlay", None) is not None:
                transp.overlay.set_profile_section_marks(
                    trans_marks if engaged and ready else None
                )
        # Keep open Zoom windows in sync (Plan corridor ± LONG/TRANS marks).
        for key, win in list(getattr(self, "_zoom_windows", {}).items()):
            pane = getattr(win, "pane", None)
            if pane is None or getattr(pane, "overlay", None) is None:
                continue
            if plan is not None and key == id(plan):
                poly = None
                if engaged and ready and a is not None and b is not None:
                    poly = P.corridor_polygon(
                        a[0],
                        a[1],
                        b[0],
                        b[1],
                        P.cm_to_m(self._profile_wide_cm),
                    )
                pane.overlay.set_profile_corridor(
                    poly if engaged else None,
                    a=a,
                    b=b,
                )
            elif sections and longp is not None and key == id(longp):
                with suppress(
                    AttributeError, RuntimeError, TypeError, ValueError
                ):
                    if engaged and ready:
                        pane.h_axis = longp.h_axis
                        pane.h_label = longp.h_label
                        pane.overlay.h_axis = longp.h_axis
                        pane.overlay.h_label = longp.h_label
                    else:
                        pane.h_axis = "x"
                        pane.h_label = "X"
                        pane.overlay.h_axis = "x"
                        pane.overlay.h_label = "X"
                pane.overlay.set_profile_section_marks(
                    long_marks if engaged and ready else None
                )
            elif sections and transp is not None and key == id(transp):
                with suppress(
                    AttributeError, RuntimeError, TypeError, ValueError
                ):
                    if engaged and ready:
                        pane.h_axis = transp.h_axis
                        pane.h_label = transp.h_label
                        pane.overlay.h_axis = transp.h_axis
                        pane.overlay.h_label = transp.h_label
                    else:
                        pane.h_axis = "y"
                        pane.h_label = "Y"
                        pane.overlay.h_axis = "y"
                        pane.overlay.h_label = "Y"
                pane.overlay.set_profile_section_marks(
                    trans_marks if engaged and ready else None
                )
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
        self._z_stretch_applied = 1.0

    def _refit_site_section_frames(self):
        """After leaving Profile: Fit LONG/TRANS to the site frame (not Plan).

        Never call ``_fit_full_extent_views`` here — on lean shells a stale
        home of ``(0,1)`` would yank Plan/sections and look like a CRS change.
        """
        if self.source is None:
            return
        self._sections_site_refit_pending = False
        adaptive = False
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            adaptive = bool(
                getattr(self, "chk_adaptive", None)
                and self.chk_adaptive.isChecked()
            )
        # Prefer a fresh store-based home if the cached one is missing/bogus.
        if not self._home_extent:
            self._capture_home_extents()
        for pane in (
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            if pane is None:
                continue
            ext = None
            if adaptive and self._has_point_store():
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    ext = self._cloud_fit_extent_for_pane(pane)
            if ext is None or ext.isEmpty():
                key = self._pane_home_key(pane)
                if key and key in (self._home_extent or {}):
                    ext = QgsRectangle(self._home_extent[key])
            if ext is None or ext.isEmpty():
                ext = self._full_pane_extent(pane)
            if ext is not None and not ext.isEmpty():
                self._force_pane_extent(pane, ext)
            else:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    pane.show_layer(
                        self._pane_layers(pane),
                        adaptive=False,
                        fit_from=self._pane_fit_layers(pane),
                    )
            canvas = getattr(pane, "canvas", None)
            if canvas is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    canvas._user_view = False
        self._refresh_zooms()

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
        self._profile_refit_pending = False
        self._reset_profile_autostretch()
        self._profile_turn_density_off()
        # Empty section panes (do NOT flash site-wide XZ/YZ).
        for lyr in (
            getattr(self, "long_layer", None),
            getattr(self, "trans_layer", None),
            getattr(self, "long_line_layer", None),
            getattr(self, "trans_line_layer", None),
            getattr(self, "long_size_layer", None),
            getattr(self, "trans_size_layer", None),
            getattr(self, "long_refit_layer", None),
            getattr(self, "trans_refit_layer", None),
        ):
            L.clear_section(lyr)
        # Mark sections near so Fit/draw never reattach the site count raster.
        near = getattr(self, "_cloud_near", None)
        if isinstance(near, dict):
            near = dict(near)
            near["long"] = True
            near["trans"] = True
            self._cloud_near = near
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
            self.structure_line_layer,
            self.structure_area_layer,
            self.long_structure_layer,
            self.trans_structure_layer,
            self.size_layer,
            self.long_size_layer,
            self.trans_size_layer,
            self._cloud_plan_layer,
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
            self._sync_resources_to_qgis()
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._update_gpkg_buttons()
            if getattr(self, "btn_file_info", None) is not None:
                self.btn_file_info.setEnabled(False)
            if getattr(self, "btn_redraw", None) is not None:
                self.btn_redraw.setEnabled(False)
        self.long_layer = None
        self.trans_layer = None
        self.line_layer = None
        self.long_line_layer = None
        self.trans_line_layer = None
        self.refit_layer = None
        self.long_refit_layer = None
        self.trans_refit_layer = None
        self.structure_line_layer = None
        self.structure_area_layer = None
        self.long_structure_layer = None
        self.trans_structure_layer = None
        self.size_layer = None
        self.long_size_layer = None
        self.trans_size_layer = None
        self._size_fields = None
        self._point_cloud = None
        self._cloud_mask = None
        self._cloud_plan_layer = None
        self._cloud_lod_n = 0
        self._source_backend = None
        self._import_mapping_lean = None
        self._drop_cloud_aggregates()
        self._drop_cloud_density_inputs()
        self._cloud_near = {"plan": False, "long": False, "trans": False}

    def _drop_cloud_aggregates(self):
        """Release cloud-mode count rasters and temp GeoTIFFs."""
        import os

        for key, lyr in list(getattr(self, "_cloud_agg", {}).items()):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                L.release_private(lyr)
        self._cloud_agg = {}
        for key, path in list(getattr(self, "_cloud_agg_paths", {}).items()):
            with suppress(OSError, TypeError, ValueError):
                if path and os.path.isfile(path):
                    os.remove(path)
        self._cloud_agg_paths = {}
        cache = getattr(self, "_cloud_agg_flip", None)
        if isinstance(cache, FV.FlipRasterCache):
            cache.clear(release_private=L.release_private)
        else:
            self._cloud_agg_flip = FV.FlipRasterCache()

    def _drop_cloud_agg_flip_only(self):
        """Drop Flip-baked count copies; keep the base data-space aggregates."""
        cache = getattr(self, "_cloud_agg_flip", None)
        if isinstance(cache, FV.FlipRasterCache):
            cache.clear(release_private=L.release_private)
        else:
            self._cloud_agg_flip = FV.FlipRasterCache()

    def _drop_cloud_density_inputs(self):
        """Release full-mask Point layers used as KDE / density-grid input."""
        for key, lyr in list(getattr(self, "_cloud_dens_input", {}).items()):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                L.release_private(lyr)
        self._cloud_dens_input = {}

    def _density_input_alive(self, lyr):
        """Live dens-input layer, or None if missing / already deleted in C++."""
        return lyr if L.layer_alive(lyr) else None

    def _reset_for_new_data_file(self):
        """Full workspace wipe for Import / Sample / Layer (not Last).

        Same idea as reopening the plugin empty: park Density/Profile/Refits,
        close Zoom, clear Find/Measure/style/.colors, Flip Off, Stretch/Cross
        Off, Options → General. Theme / window size are kept.
        ``_apply_loaded_view_defaults`` finishes sizes, XYZ, groups and fit
        once the source is attached.
        """
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._filter_timer.stop()
        for tname in (
            "_density_timer",
            "_stretch_timer",
            "_z_stretch_timer",
            "_hover_timer",
            "_find_timer",
            "_profile_cue_timer",
            "_measure_blink_timer",
            "_cloud_lod_timer",
            "_resources_notice_timer",
            "_resources_notice_tick",
        ):
            t = getattr(self, tname, None)
            if t is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    t.stop()

        for win in list(getattr(self, "_zoom_windows", {}).values()):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                win._force_close = True
                win.close()
        self._zoom_windows = {}

        tabs = getattr(self, "opt_tabs", None)
        if tabs is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                tabs.blockSignals(True)
                tabs.setCurrentIndex(0)  # General
                tabs.blockSignals(False)

        self._style_book = None
        self._style_shapes = {}
        if getattr(self, "btn_style_clear", None) is not None:
            self.btn_style_clear.setEnabled(False)

        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._clear_measure()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._clear_find_selection(keep_query=False)
        self._hover_xyz = None
        self._hover_fid = None
        self._hover_attrs = None
        self._hover_kind = None
        self._hover_source_pane = None
        self._hover_last_pane = None
        self._hover_px_py = None
        self._hover_pending = None
        self._coord_source_pane = None

        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.clear_profile(rebuild=False)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.clear_refits(refresh=False)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.clear_structures(refresh=False)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._kde_off()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._deactivate_density_grid()
        self.density_on = False
        self.density_mode = "both"
        self._view_mode = "idle"
        self._density_auto_none_pending = True
        self._density_quiet = False
        self._dens_params_user = False
        self._dens_stretch_user = False
        self._dens_grid_user_size = False
        self._profile_wide_cm = 10.0
        self._profile_projection = P.PROJECTION_LOCAL
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._sync_density_show_buttons()
        if getattr(self, "spn_profile_wide", None) is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self.spn_profile_wide.blockSignals(True)
                self.spn_profile_wide.setValue(10.0)
                self.spn_profile_wide.blockSignals(False)

        for name, default in (
            ("chk_z_stretch", False),
            ("chk_profile_local", True),
            ("chk_cross_hover", False),
            ("chk_point_info", False),
            ("chk_point_info_large", False),
            ("chk_find_or", False),
            ("chk_adaptive", False),
            ("chk_size", False),
            ("chk_size_transparent", False),
            ("chk_vector_fixed", False),
            ("chk_dens_grid", False),
            ("chk_dens_grid_values", False),
            ("chk_dens_labels", False),
            ("chk_dens_invert", False),
            ("chk_dens_count_units", False),
        ):
            self._set_switch(name, default)
        self._dens_count_peak = 0.0
        self._dens_step_syncing = False
        self.z_stretch_on = False
        self.z_stretch_factor = 2.0
        self._z_stretch_applied = 1.0
        self.cross_hover_on = False
        self.point_info = False
        self.point_info_large = False
        if getattr(self, "spn_z_stretch", None) is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self.spn_z_stretch.blockSignals(True)
                self.spn_z_stretch.setValue(2.0)
                self.spn_z_stretch.setEnabled(False)
                self.spn_z_stretch.blockSignals(False)
        if getattr(self, "btn_z_stretch_reset", None) is not None:
            self.btn_z_stretch_reset.setEnabled(False)

        plan = getattr(self, "plan", None)
        if plan is not None and hasattr(plan, "set_axis_flip"):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                plan.set_axis_flip(flip_h=False, flip_v=False, apply=False)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._propagate_plan_axis_flip(apply=False)

        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._update_profile_ui()
            self._sync_density_controls()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._clear_resources_notice()

    def _attach_source(self, layer, label, style=None, cloud=None, backend=None):
        # Import / Sample / Layer: full wipe. Last sets ``_session_restore`` first.
        restoring = bool(getattr(self, "_session_restore", None))
        self._attach_label = label
        self._attach_style = dict(style) if style else None
        if not restoring:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._reset_for_new_data_file()

        self._drop_plugin_layers(keep_source=layer)
        L.clear_plugin_legend()
        self.source = layer
        self._source_backend = backend
        # New dataset: forget previous pan/zoom before filters/LOD run.
        for pane in (
            getattr(self, "plan", None),
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            canvas = getattr(pane, "canvas", None) if pane is not None else None
            if canvas is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    canvas._user_view = False
        # Memory providers report the same count with/without subsetString, so
        # cache the unfiltered total once (empty subset) for the status line.
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            layer.setSubsetString("")
        try:
            self._source_point_total = int(layer.featureCount())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            self._source_point_total = 0
        # Lean shell has 0 features — trust the pre-built cloud count.
        if cloud is not None and getattr(cloud, "n", 0):
            self._source_point_total = int(cloud.n)
        self._sync_resources_to_qgis()
        # New data: drop any previous profile / refits / Density view.
        self.clear_profile(rebuild=False)
        self.clear_refits(refresh=False)
        self.clear_structures(refresh=False)
        self.density_on = False
        self._view_mode = "idle"
        self._density_auto_none_pending = True
        self._density_quiet = False
        self._dens_grid_user_size = False  # Phase 2 removable
        self._clear_density_grid_overlay()
        if layer.customProperty("arsysplotqgis") == "source":
            L.keep_private(layer)
        style = style or {}
        self._imported_cmap = dict(style.get("cmap") or {})
        if style.get("field"):
            self.group_field = style["field"]
        else:
            # Prefer material (empty cells already stored as (empty)).
            self.group_field = L.guess_group_field(layer)
        # Always index XYZ into PointCloudStore (unified pipeline). Lean shell
        # and far count-raster still follow CLOUD_THRESHOLD / marker budget.
        self._point_cloud = None
        self._cloud_mask = None
        self._cloud_lod_n = 0
        self._cloud_plan_layer = None
        self._cloud_near = {"plan": False, "long": False, "trans": False}
        self._drop_cloud_aggregates()
        self._drop_cloud_density_inputs()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError, MemoryError):
            if cloud is not None and getattr(cloud, "n", 0) > 0:
                self._point_cloud = cloud
            else:
                # clear_structures / site frame can reapply the previous
                # XYZ and group subset. Index the full table, not that slice.
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    layer.setSubsetString("")
                with _qgis_busy(t("busy.indexing")):
                    self._point_cloud = PC.PointCloudStore.from_layer(
                        layer, self.group_field
                    )
            if self._point_cloud is not None and self._point_cloud.n > 0:
                self._source_point_total = int(self._point_cloud.n)
                self._cloud_plan_layer = L.make_lod_plan_layer(
                    layer.name() + " · LOD",
                    layer.crs(),
                    layer.fields(),
                )
                L.keep_private(self._cloud_plan_layer)
                if PC.wants_lean_load(self._point_cloud.n):
                    self.notify(
                        t(
                            "cloud.large_table",
                            n=fmt_int(self._point_cloud.n),
                            lod=fmt_int(PC.MAX_DISPLAY_POINTS),
                        ),
                        level="info",
                    )
        imported_size = style.get("size")
        if imported_size:
            self.point_size = max(0.0, min(10.0, float(imported_size)))
            slider = max(0, min(1000, round(self.point_size * 100.0)))
            self.sld_size.blockSignals(True)
            self.sld_size.setValue(slider)
            self.sld_size.blockSignals(False)
            self.lbl_size.setText(t("ui.mm_fmt", v=self.point_size))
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
        cloud_now = getattr(self, "_point_cloud", None)
        if (
            not self._size_fields
            and cloud_now is not None
            and cloud_now.has_size_dims()
        ):
            # Lean arrays may carry dims even if the shell schema omits them.
            self._size_fields = {
                "llarg": "llarg",
                "ample": "ample",
                "gruix": "gruix",
            }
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
        if getattr(self, "btn_file_info", None) is not None:
            self.btn_file_info.setEnabled(True)
        self._sync_resources_to_qgis()
        self._sync_density_controls()
        self._update_profile_ui()
        # Last re-opens Density only in ``_apply_session_after_attach``
        # (after groups / ranges / mask). Engaging here runs KDE on an empty
        # or stale mask and shows “no valid KDE from the current points”.
        if getattr(self, "chk_point_info", None) is not None:
            self.chk_point_info.setEnabled(True)
            self.chk_point_info_large.setEnabled(bool(self.chk_point_info.isChecked()))
        self._set_find_enabled(True)
        self._clear_find_selection(keep_query=False)
        self._fill_group_combo()
        self._reset_range_bounds()
        self._rebuild_group_buttons()
        self._set_all_groups(True)
        if not restoring:
            # Default sizes / Draw / Flip Off / fit — fresh load of this source.
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._apply_loaded_view_defaults()
        else:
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
        self._update_gpkg_buttons()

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
        if self._has_point_store():
            with (
                suppress(
                    AttributeError, RuntimeError, TypeError, ValueError, MemoryError
                ),
                _qgis_busy(t("busy.reindexing")),
            ):
                backend = getattr(self, "_source_backend", None)
                src = (
                    backend
                    if backend is not None and backend.isValid()
                    else self.source
                )
                if src is not None:
                    # getFeatures() honours subsetString — clear XYZ filter so
                    # reindex keeps the full excavation (not the live Z window).
                    self._point_cloud = self._reindex_point_store(src)
                # Lean import shell has no rows: keep material labels from load.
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
        self._restyle_cloud_display_layers()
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
                preview += f"\n… ({len(warns) - 12} more)"
            self.notify(f'{msg}\n\n{preview}', level="success", title=t("title.style_warnings"))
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
        self.notify(t("style.cleared"), level="success")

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
        cloud = getattr(self, "_point_cloud", None)
        if (
            self._has_point_store()
            and cloud is not None
            and cloud.group_labels
        ):
            values = list(cloud.group_labels)
        else:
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
                tip = f"{val} · {sh}"
            btn.setToolTip(L.html_tooltip(tip))
            # Width follows the label; FlowLayout wraps chips across rows.
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            color = self.colors.get(val, QColor("#888"))
            hexcol = css_hex(color)
            btn.setStyleSheet(
                f"QPushButton {{ background:{hexcol}; color:#fff; text-align:center;"
                "  font-size:10px; padding:1px 6px; border-radius:3px;"
                "  min-height:16px; max-height:18px; }}"
                f"QPushButton:checked {{ background:{hexcol}; }}"
                "QPushButton:!checked { background:#5a554e; color:#c8c2b8; }"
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
        self._sync_group_all_none_switches()
        self._sync_measure_stroke()
        self.schedule_filter()
        self._sync_zoom_controls(rebuild_chips=False)

    def _on_group_all_toggled(self, on):
        """ALL On shows every group; Off hides every group (like None On)."""
        if on:
            self._set_all_groups(True)
            return
        # Off while all were selected → stash + hide (same end state as None).
        btns = getattr(self, "_group_btns", None) or {}
        if self.active_groups and len(self.active_groups) == len(btns):
            self._group_before_none = set(self.active_groups)
        self._set_all_groups(False)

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

    def _sync_group_all_none_switches(self):
        """ALL On ↔ every chip; None On ↔ no chips; both Off when partial."""
        btns = getattr(self, "_group_btns", None) or {}
        if not btns:
            all_on = False
            none_on = False
        else:
            n_act = len(self.active_groups)
            all_on = n_act == len(btns)
            none_on = n_act == 0
        for chk, want in (
            (getattr(self, "chk_group_all", None), all_on),
            (getattr(self, "chk_group_none", None), none_on),
        ):
            if chk is None:
                continue
            chk.blockSignals(True)
            chk.setChecked(want)
            chk.blockSignals(False)

    def _sync_group_none_switch(self):
        """Compat alias for older call sites."""
        self._sync_group_all_none_switches()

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
        self._sync_group_all_none_switches()
        self._sync_measure_stroke()
        self.schedule_filter()
        self._sync_zoom_controls(rebuild_chips=False)

    def _set_all_groups(self, on):
        if on:
            self._group_before_none = None
        if not getattr(self, "_group_btns", None):
            self._sync_group_all_none_switches()
            return
        self._apply_group_visibility(
            set(self._group_btns) if on else set()
        )

    def _reset_range_bounds(self):
        if not self.source:
            return
        ext = self._xyz_bar_extent()
        if not ext:
            return
        self.rng_x.set_bounds(*ext["x"])
        self.rng_y.set_bounds(*ext["y"])
        self.rng_z.set_bounds(*ext["z"])

    def reset_ranges(self):
        self.rng_x.reset(notify=False)
        self.rng_y.reset(notify=False)
        self.rng_z.reset(notify=False)

    def _clear_xyz_filter_edit_focus(self):
        """Drop focus from Filter line edits so editingFinished cannot fight Reset."""
        for rng in (
            getattr(self, "rng_x", None),
            getattr(self, "rng_y", None),
            getattr(self, "rng_z", None),
        ):
            if rng is None:
                continue
            for ed in (getattr(rng, "v0", None), getattr(rng, "v1", None)):
                if ed is None:
                    continue
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    ed.blockSignals(True)
                    ed.clearFocus()
                    ed.blockSignals(False)

    def _restore_full_xyz_filter(self, apply=True):
        """Full data XYZ window on the Resources filter bars.

        Refreshes bounds from the store (not a stale subset), forces the dual
        handles to the full span, and optionally rebuilds the mask. Bumps
        ``_filter_epoch`` so an in-flight ``_apply_filters_now`` that started
        with a narrow Z window cannot overwrite the result after Reset.
        """
        self._filter_timer.stop()
        self._filter_epoch = int(getattr(self, "_filter_epoch", 0) or 0) + 1
        self._clear_xyz_filter_edit_focus()
        if not self.source:
            return
        # set_bounds already spans 0…1000; reset_ranges is belt-and-suspenders.
        self._reset_range_bounds()
        self.reset_ranges()
        if apply:
            self._apply_filters_now()

    def reset_xyz_filter(self):
        """Filter panel Reset: full XYZ only (not Point size / Draw / groups)."""
        if not self.source:
            return
        self._restore_full_xyz_filter(apply=True)
        self._touch_state()

    def _confirm_plugin_reset(self):
        """Warn that Reset discards the current session work."""
        if getattr(self, "_reset_confirm_skip", False):
            return True
        reply = QMessageBox.warning(
            self,
            t("title.reset"),
            t("reset.confirm"),
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return reply == QMessageBox.StandardButton.Ok

    def _layer_is_alive(self, layer):
        if layer is None:
            return False
        try:
            return bool(layer.isValid())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return False

    def _capture_reset_reload(self):
        """Remember how to load the current points again after a plugin Reset."""
        src = self.source
        if src is None:
            return None
        recipe = {
            "label": getattr(self, "_attach_label", None) or self.lbl_file.text(),
            "style": dict(self._attach_style) if getattr(self, "_attach_style", None) else None,
        }
        backend = getattr(self, "_source_backend", None)
        if self._layer_is_alive(backend) and self._is_user_layer(backend):
            recipe["kind"] = "layer"
            recipe["layer"] = backend
            return recipe
        path = ""
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            path = str(src.customProperty("arsysplotqgis_file") or "").strip()
        if path.lower().endswith(".gpkg") and os.path.isfile(path):
            recipe["kind"] = "gpkg"
            recipe["path"] = path
            return recipe
        mapping = None
        for candidate in (
            getattr(self, "_import_mapping_lean", None),
            getattr(self, "_remembered_source", None),
        ):
            if not isinstance(candidate, dict):
                continue
            cand_path = str(candidate.get("path") or "").strip()
            if not cand_path or not os.path.isfile(cand_path):
                continue
            if path and os.path.abspath(cand_path) != os.path.abspath(path):
                continue
            mapping = dict(candidate)
            break
        if mapping is not None:
            recipe["kind"] = "file"
            recipe["mapping"] = mapping
            return recipe
        legend = getattr(self, "_legend_layer", None)
        if self._layer_is_alive(legend) and self._is_user_layer(legend):
            recipe["kind"] = "layer"
            recipe["layer"] = legend
            return recipe
        n_feat = 0
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            n_feat = int(src.featureCount() or 0)
        if n_feat > 0:
            clone, _skipped = L.clone_as_private_source(
                src, name=recipe.get("label") or src.name()
            )
            L.keep_private(clone)
            recipe["kind"] = "memory"
            recipe["layer"] = clone
            return recipe
        return None

    def _restore_startup_controls(self):
        """Put session controls back to the values of a newly opened plugin."""
        self._reset_for_new_data_file()
        self.density_fill = "bands"
        self._set_density_fill("bands")
        for widget, value in (
            (getattr(self, "spn_dens_radius", None), 0.50),
            (getattr(self, "spn_dens_cell", None), 0.05),
            (getattr(self, "spn_dens_levels", None), 8),
            (getattr(self, "sld_dens_width", None), 15),
            (getattr(self, "spn_dens_min", None), 0.0),
            (getattr(self, "spn_dens_max", None), 1.0),
        ):
            if widget is None:
                continue
            widget.blockSignals(True)
            widget.setValue(value)
            widget.blockSignals(False)
        scheme = getattr(self, "cmb_dens_scheme", None)
        if scheme is not None:
            scheme.blockSignals(True)
            idx = scheme.findData(D.DEFAULT_SCHEME)
            if idx >= 0:
                scheme.setCurrentIndex(idx)
            scheme.blockSignals(False)
        kernel = getattr(self, "cmb_dens_kernel", None)
        if kernel is not None:
            kernel.blockSignals(True)
            kernel.setCurrentIndex(0)
            kernel.blockSignals(False)
        for name, checked in (("chk_axis_grid", True), ("chk_square_grid", False)):
            chk = getattr(self, name, None)
            if chk is None:
                continue
            chk.blockSignals(True)
            chk.setChecked(checked)
            chk.blockSignals(False)
            chk._user_set = False
        if getattr(self, "chk_full_fidelity", None) is not None:
            self.chk_full_fidelity.blockSignals(True)
            self.chk_full_fidelity.setChecked(False)
            self.chk_full_fidelity.blockSignals(False)
        for dlg in list(getattr(self.iface, "_arsysplotqgis_3d", [])):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                dlg.close()
        self.iface._arsysplotqgis_3d = []

    def _clear_main_canvases(self):
        for pane in (
            getattr(self, "plan", None),
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            canvas = getattr(pane, "canvas", None) if pane is not None else None
            if canvas is None:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                canvas.setLayers([])

    def _reload_after_plugin_reset(self, recipe):
        """Load the captured source again, without restoring session work."""
        kind = recipe.get("kind")
        if kind == "layer":
            layer = recipe.get("layer")
            if not self._layer_is_alive(layer):
                raise ValueError(t("reset.reload_failed"))
            style = L.imported_layer_style(layer)
            n_est = 0
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                n_est = int(layer.featureCount() or 0)
            if PC.wants_lean_load(n_est):
                gfield = L.guess_group_field(layer)
                cloud = PC.PointCloudStore.from_layer(layer, gfield)
                if cloud is None or cloud.n < 1:
                    raise ValueError(t("layer.no_plottable"))
                shell = L.make_lean_source_shell(
                    layer, extent=cloud.extent(), name=layer.name()
                )
                self._attach_source(
                    shell, layer.name(), style=style, cloud=cloud, backend=layer
                )
            else:
                clone, _skipped = L.clone_as_private_source(layer)
                self._attach_source(clone, layer.name(), style=style)
            self._legend_layer = layer
            return
        if kind == "gpkg":
            path = recipe["path"]
            points_src, _session, _extras = WG.read_workspace_gpkg(path)
            self._attach_workspace_gpkg_points(points_src, path)
            return
        if kind == "file":
            mapping = dict(recipe.get("mapping") or {})
            path = str(mapping.get("path") or "")
            layer, _skipped, cloud = importer.build_pointz_layer(
                path,
                mapping.get("x") or "p1x",
                mapping.get("y") or "p1y",
                mapping.get("z") or "",
                p2x_field=mapping.get("p2x") or "",
                p2y_field=mapping.get("p2y") or "",
                p2z_field=mapping.get("p2z") or "",
                p3x_field=mapping.get("p3x") or "",
                p3y_field=mapping.get("p3y") or "",
                p3z_field=mapping.get("p3z") or "",
                orient_field=mapping.get("orient") or "",
                pendent_field=mapping.get("pendent") or "",
                sheet=mapping.get("sheet") or "",
            )
            kind_name = "sample" if path == importer.SAMPLE_CSV else "import"
            self._remember_source(kind_name, mapping)
            label = recipe.get("label") or os.path.basename(path)
            self._attach_source(layer, label, cloud=cloud)
            self._import_mapping_lean = dict(mapping) if cloud is not None else None
            return
        if kind == "memory":
            layer = recipe.get("layer")
            if not self._layer_is_alive(layer):
                raise ValueError(t("reset.reload_failed"))
            clone, _skipped = L.clone_as_private_source(
                layer, name=recipe.get("label") or layer.name()
            )
            self._attach_source(
                clone,
                recipe.get("label") or clone.name(),
                style=recipe.get("style"),
            )
            return
        raise ValueError(t("reset.reload_failed"))

    def reset_view(self):
        """Options Reset: restart the plugin workspace and load the data again.

        Theme, language and window size stay. Session work is discarded.
        """
        if not self.source:
            return
        if not self._confirm_plugin_reset():
            return
        recipe = self._capture_reset_reload()
        if recipe is None:
            self.notify(t("reset.reload_failed"), level="error", title=t("title.reset"))
            return
        self._session_restore = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._restore_startup_controls()
        self._drop_plugin_layers(keep_source=None)
        self._clear_main_canvases()
        self.lbl_file.setText(t("ui.no_layer"))
        self.btn_reset.setEnabled(False)
        try:
            with _qgis_busy(t("busy.indexing")):
                self._reload_after_plugin_reset(recipe)
        except (
            AttributeError,
            RuntimeError,
            TypeError,
            ValueError,
            OSError,
            WG.WorkspaceGpkgError,
        ) as exc:
            self.notify(str(exc), level="error", title=t("title.reset"))
            return
        n_pts = int(getattr(self, "_source_point_total", 0) or 0)
        self.notify(t("reset.done", n=fmt_int(n_pts)), level="success", title=t("title.reset"))
        self._save_plugin_state()

    def _apply_loaded_view_defaults(self):
        """Sizes, XYZ, groups and fit after a fresh source attach."""
        if not self.source:
            return
        self._filter_timer.stop()
        # XYZ first — before other Reset work that may processEvents (Density,
        # canvas refresh). Otherwise a stale apply can re-stick Z after the UI
        # already showed the full range.
        self._restore_full_xyz_filter(apply=False)
        self._clear_find_selection(keep_query=False)
        # Drop previous-file pan/zoom so cloud LOD does not treat a stale
        # canvas frame as "near" while filters rebuild (small → 300k load).
        for pane in (
            getattr(self, "plan", None),
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            canvas = getattr(pane, "canvas", None) if pane is not None else None
            if canvas is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    canvas._user_view = False
        self.chk_adaptive.blockSignals(True)
        self.chk_adaptive.setChecked(False)
        self.chk_adaptive.blockSignals(False)
        if getattr(self, "chk_full_fidelity", None) is not None:
            self.chk_full_fidelity.blockSignals(True)
            self.chk_full_fidelity.setChecked(False)
            self.chk_full_fidelity.blockSignals(False)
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
        self.lbl_size.setText(t("ui.mm_fmt", v=2.20))
        self._point_screen_dpi = None
        if getattr(self, "cmb_point_dpi", None) is not None:
            self.cmb_point_dpi.blockSignals(True)
            self.cmb_point_dpi.setCurrentIndex(0)  # Auto
            self.cmb_point_dpi.blockSignals(False)
        self.sld_arrow.blockSignals(True)
        self.sld_arrow.setValue(L.arrow_slider_from_mm(L.ARROW_MM_DEFAULT))
        self.sld_arrow.blockSignals(False)
        self.arrow_size = L.ARROW_MM_DEFAULT
        self.lbl_arrow.setText(t("ui.mm_fmt", v=self.arrow_size))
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
        # _select_draw_mode clears the Density auto-hide flag; re-arm so the
        # first Density open after load/Reset still hides symbols (quiet).
        self._density_auto_none_pending = True
        self._density_quiet = False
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
        # Flip X/Y Off on Plan; LONG/TRANS inherit (Z never flips).
        plan = getattr(self, "plan", None)
        if plan is not None and hasattr(plan, "set_axis_flip"):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                plan.set_axis_flip(flip_h=False, flip_v=False, apply=False)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._propagate_plan_axis_flip(apply=False)
        self._restyle_points()
        self._apply_filters_now()
        # Force the same enquadram as first load (adaptive fit), even though
        # the Adaptive switch stays Off. Deferred once: density/setLayers can
        # emit extent changes after the synchronous pass.
        self._fit_main_views()
        self._capture_home_extents()
        QTimer.singleShot(0, self._fit_main_views)
        QTimer.singleShot(0, self._capture_home_extents)
        for pane in (
            getattr(self, "plan", None),
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            if pane is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._sync_zoom_axis_flip(pane)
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
                        max_points=self._display_point_cap(),
                        **self._vector_draw_kwargs(),
                        **self._size_kwargs_for_3d(),
                    )
        self._touch_state()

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
                self._ensure_whole_metre_frame(pane)
                pane.overlay.update()
        # After Fit/load, re-evaluate far/near from the new overview extent
        # (do not keep markers chosen against a previous file's frame).
        if self._has_point_store():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._refresh_cloud_lod_views(refresh_canvas=True)

    def _expand_section_extent_for_profile(self, pane, ext):
        """Widen LONG/TRANS footprint so A/B outside the find cloud stay in frame.

        Fit uses ``feature_extent`` (points only). Without this, an endpoint
        beyond the cloud is clipped and TRANS/LONG A/B marks disappear or drift.
        """
        if ext is None or ext.isEmpty():
            return ext
        if not getattr(self, "_profile_engaged", False):
            return ext
        if not self._profile_is_ready():
            return ext
        role = getattr(pane, "pane_role", None)
        if role not in ("long", "trans"):
            return ext
        a = getattr(self, "_profile_a", None)
        b = getattr(self, "_profile_b", None)
        if a is None or b is None:
            return ext
        proj = P.normalize_projection(
            getattr(self, "_profile_projection", P.PROJECTION_LOCAL)
        )
        long_m, trans_m = P.section_endpoint_marks(a, b, projection=proj)
        marks = long_m if role == "long" else trans_m
        if not marks:
            return ext
        xs = [float(ext.xMinimum()), float(ext.xMaximum())]
        for h, _lab in marks:
            with suppress(TypeError, ValueError):
                xs.append(float(h))
        if len(xs) < 3:
            return ext
        return QgsRectangle(
            min(xs),
            float(ext.yMinimum()),
            max(xs),
            float(ext.yMaximum()),
        )

    def _snap_pane_extent(self, pane, ext, pad_z=False):
        """Whole-metre X/Y; optional section Z ±Z_AXIS_PAD_M (real metres).

        ``pad_z`` is True only for raw layer extents. Stored ``_data_ext`` is
        already Z-padded by ``fit_data_extent`` — re-snap with pad_z=False.

        Local Profile ``u``/``v`` use the same whole-metre *frame* as Plan X/Y
        (points stay at true cut metres; the corridor nests inside metres).
        """
        if ext is None or ext.isEmpty():
            return ext
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            ext = self._expand_section_extent_for_profile(pane, ext)
        ov = getattr(pane, "overlay", None)
        h_axis = getattr(ov, "h_axis", None) or getattr(pane, "h_axis", "x")
        v_axis = getattr(ov, "v_axis", None) or getattr(pane, "v_axis", "y")
        # Belt-and-braces: if projection is Local but chrome lagged, force U/V
        # labels (metric snap still applies — same language as Plan metres).
        if (
            getattr(self, "_profile_engaged", False)
            and self._profile_is_ready()
            and P.normalize_projection(
                getattr(self, "_profile_projection", P.PROJECTION_LOCAL)
            )
            == P.PROJECTION_LOCAL
            and getattr(pane, "pane_role", None) in ("long", "trans")
            and str(h_axis or "").strip().lower() not in ("u", "v")
        ):
            h_axis = "u" if pane.pane_role == "long" else "v"
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pane.h_axis = h_axis
                pane.h_label = h_axis.upper()
                if ov is not None:
                    ov.h_axis = h_axis
                    ov.h_label = h_axis.upper()
        zs = 1.0
        if ov is not None and hasattr(ov, "z_stretch"):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                zs = float(ov.z_stretch() or 1.0)
        x0, x1, y0, y1 = snap_world_rect(
            ext.xMinimum(),
            ext.xMaximum(),
            ext.yMinimum(),
            ext.yMaximum(),
            h_axis,
            v_axis,
            z_stretch=zs,
            pad_z=pad_z,
        )
        return QgsRectangle(x0, y0, x1, y1)

    def _ensure_whole_metre_frame(self, pane):
        """Expand stored content footprint to whole metres and re-fit if needed.

        Painting a snapped frame while the canvas view still hugs a fractional
        cloud clamps the box to the panel → visible *franges* on LONG/TRANS.
        Z margin is applied once in fit; here only planar sides are re-asserted.

        ``canvas._data_ext`` is map metres (Flip-aware). Snap + Profile A/B
        expansion run in data space, then the result is mapped back — same
        Flip contract as Fit / paint (never mix map extent with data marks).

        Local Profile U/V are included: the cut band nests inside whole metres
        (same metric language as Plan; point coordinates stay true U/V).
        """
        if pane is None:
            return
        canvas = getattr(pane, "canvas", None)
        if canvas is None:
            return
        ext = getattr(canvas, "_data_ext", None)
        if ext is None or ext.isEmpty():
            return
        fh, fv, active = FV.pane_flip_flags(pane)
        ext_data = FV.map_extent_to_data(QgsRectangle(ext), fh, fv, active)
        if ext_data is None or ext_data.isEmpty():
            return
        snapped = self._snap_pane_extent(pane, ext_data, pad_z=False)
        if snapped is None or snapped.isEmpty():
            return
        if hasattr(pane, "_fit_extent_for_canvas"):
            snapped = pane._fit_extent_for_canvas(snapped)
        if snapped is None or snapped.isEmpty():
            return
        cur = canvas._data_ext
        changed = (
            abs(float(cur.xMinimum()) - float(snapped.xMinimum())) > 1e-6
            or abs(float(cur.xMaximum()) - float(snapped.xMaximum())) > 1e-6
            or abs(float(cur.yMinimum()) - float(snapped.yMinimum())) > 1e-6
            or abs(float(cur.yMaximum()) - float(snapped.yMaximum())) > 1e-6
        )
        if not changed:
            return
        canvas._data_ext = QgsRectangle(snapped)
        if getattr(canvas, "_user_view", False):
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            canvas._apply_fit()
            ov = getattr(pane, "overlay", None)
            if ov is not None:
                ov.update()
            canvas.refresh()

    def _data_xyz_extent(self):
        """Full XYZ bounds of the loaded excavation (store-aware for lean shells).

        Lean private sources have no features — ``L.xyz_extent`` would fall
        back to ``(0,1)×(0,1)`` and jump the canvas as if the CRS changed.
        """
        cloud = getattr(self, "_point_cloud", None)
        if self._has_point_store() and cloud is not None:
            ext = cloud.extent()
            if ext:
                return ext
        if self.source is None:
            return None
        return L.xyz_extent(self.source)

    def _structure_xyz_extent(self, visible_only=False):
        records = list(getattr(self, "_structure_records", None) or [])
        if not records:
            return None
        if visible_only:
            vis = getattr(self, "_structure_visible", None)
            ranges = self._xyz_filter_ranges()
            kept = []
            for rec in records:
                rid = rec.get("id")
                if vis is not None and rid not in vis:
                    continue
                if not ST.structure_in_xyz(rec, ranges):
                    continue
                kept.append(rec)
            records = kept
        return ST.records_xyz_extent(records)

    def _xyz_bar_extent(self):
        """Resources XYZ bar bounds: points ∪ loaded structures, independent of On.

        Turning Structures Off hides the overlays and restores the drawing
        frame, but the filter bars keep covering the loaded file so the
        current X/Y/Z values are not reset.
        """
        ext = self._data_xyz_extent()
        if not getattr(self, "_structure_records", None):
            return ext
        return ST.union_xyz_extent(ext, self._structure_xyz_extent(visible_only=False))

    def _site_xyz_extent(self):
        """Point-cloud XYZ, unioned with loaded structures when they are On."""
        if not self._structures_projected():
            return self._data_xyz_extent()
        return self._xyz_bar_extent()

    def _xyz_filter_covers_bounds(self):
        ranges = self._xyz_filter_ranges()
        if not ranges:
            return True
        for axis, rng in (
            ("x", getattr(self, "rng_x", None)),
            ("y", getattr(self, "rng_y", None)),
            ("z", getattr(self, "rng_z", None)),
        ):
            if rng is None or not hasattr(rng, "_lo"):
                continue
            lo, hi = ranges.get(axis) or (None, None)
            if lo is None:
                continue
            if (
                abs(float(lo) - float(rng._lo)) > 1e-6
                or abs(float(hi) - float(rng._hi)) > 1e-6
            ):
                return False
        return True

    def _union_rect_with_structures(self, pane, rect, visible_only=False):
        if rect is None or not self._structures_projected():
            return rect
        if getattr(self, "_profile_engaged", False) and getattr(pane, "pane_role", None) in (
            "long",
            "trans",
        ):
            return rect
        records = list(getattr(self, "_structure_records", None) or [])
        if visible_only:
            vis = getattr(self, "_structure_visible", None)
            ranges = self._xyz_filter_ranges()
            records = [
                rec
                for rec in records
                if (vis is None or rec.get("id") in vis) and ST.structure_in_xyz(rec, ranges)
            ]
        ext = ST.records_xyz_extent(records)
        if not ext:
            return rect
        key, _pts = self._pane_key_and_points(pane)
        zs = 1.0 if key == "plan" else float(self._z_stretch() or 1.0)
        if key == "plan":
            h0, h1 = ext["x"]
            v0, v1 = ext["y"]
        elif key == "long":
            h0, h1 = ext["x"]
            v0, v1 = float(ext["z"][0]) * zs, float(ext["z"][1]) * zs
        elif key == "trans":
            h0, h1 = ext["y"]
            v0, v1 = float(ext["z"][0]) * zs, float(ext["z"][1]) * zs
        else:
            return rect
        pad_h = max(0.05, 0.02 * (float(h1) - float(h0) or 1.0))
        pad_v = max(0.05, 0.02 * (float(v1) - float(v0) or 1.0))
        extra = QgsRectangle(
            float(h0) - pad_h,
            float(v0) - pad_v,
            float(h1) + pad_h,
            float(v1) + pad_v,
        )
        out = QgsRectangle(rect)
        out.combineExtentWith(extra)
        return out

    def _apply_site_frame(self, reset_filter=True, refit=True):
        """Refresh XYZ bar bounds / home frame after structures load, clear or On."""
        if self.source is None:
            return
        was_full = self._xyz_filter_covers_bounds()
        old = None if reset_filter else self._xyz_filter_ranges()
        self._reset_range_bounds()
        if reset_filter or was_full or not old:
            self.reset_ranges()
        else:
            for axis, rng in (
                ("x", getattr(self, "rng_x", None)),
                ("y", getattr(self, "rng_y", None)),
                ("z", getattr(self, "rng_z", None)),
            ):
                if rng is None or axis not in old:
                    continue
                rng.set_values(*old[axis])
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._apply_filters_now()
        self._capture_home_extents()
        if not refit:
            return
        if self._adaptive_on():
            self._fit_filtered_views()
        else:
            self._fit_full_extent_views()

    def _full_pane_extent(self, pane):
        """Padded full-data frame for a pane (ignores XYZ / group subset).

        Section Z uses the current Stretch Z factor so Adaptive Off restores a
        frame that matches the drawn (stretched) section geometry.
        """
        if self.source is None:
            return None
        key, _pts = self._pane_key_and_points(pane)
        if key not in ("plan", "long", "trans"):
            return None
        # Store path: same HV projection as Fit / Adaptive On (incl. Stretch Z).
        if self._has_point_store():
            cloud = getattr(self, "_point_cloud", None)
            if cloud is not None and int(getattr(cloud, "n", 0) or 0) > 0:
                with suppress(AttributeError, ImportError, RuntimeError, TypeError, ValueError):
                    import numpy as np

                    mask = np.ones(int(cloud.n), dtype=bool)
                    zs = 1.0 if key == "plan" else self._z_stretch()
                    span = PC.data_hv_span(
                        cloud, mask, mode=key, z_stretch=zs, profile=None
                    )
                    if span is not None:
                        (h0, h1), (v0, v1) = span
                        if h1 < h0:
                            h0, h1 = h1, h0
                        if v1 < v0:
                            v0, v1 = v1, v0
                        padded = L._pad_rect(
                            QgsRectangle(
                                float(h0), float(v0), float(h1), float(v1)
                            )
                        )
                        padded = self._union_rect_with_structures(
                            pane, padded, visible_only=False
                        )
                        return self._snap_pane_extent(pane, padded)
        xyz = self._site_xyz_extent()
        if not xyz:
            return None
        zs = 1.0 if key == "plan" else float(self._z_stretch() or 1.0)
        if key == "plan":
            (x0, x1), (y0, y1) = xyz["x"], xyz["y"]
        elif key == "long":
            (x0, x1), (z0, z1) = xyz["x"], xyz["z"]
            y0, y1 = float(z0) * zs, float(z1) * zs
        elif key == "trans":
            (x0, x1), (z0, z1) = xyz["y"], xyz["z"]
            y0, y1 = float(z0) * zs, float(z1) * zs
        else:
            return None
        padded = L._pad_rect(
            QgsRectangle(float(x0), float(y0), float(x1), float(y1))
        )
        padded = self._union_rect_with_structures(pane, padded, visible_only=False)
        return self._snap_pane_extent(pane, padded)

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
                    # Canvas may already be in flipped map space — keep as-is.
                    ext = QgsRectangle(cur)
            if ext is not None and not ext.isEmpty():
                # Drop lean empty-shell ghosts (~0–1 m) if a real store exists.
                if (
                    self._has_point_store()
                    and abs(float(ext.xMaximum()) - float(ext.xMinimum())) <= 1.5
                    and abs(float(ext.yMaximum()) - float(ext.yMinimum())) <= 1.5
                    and max(abs(float(ext.xMinimum())), abs(float(ext.yMinimum())))
                    < 2.0
                ):
                    continue
                home[key] = QgsRectangle(ext)
        if home:
            self._home_extent = home

    def _force_pane_extent(self, pane, ext):
        """Force the axis/data frame to whole-metre ``ext`` (view only).

        Does **not** call ``show_layer`` — Adaptive must reframe without
        rebuilding the draw stack (LOD / density / Flip CRS stay put).
        """
        if pane is None or ext is None or ext.isEmpty():
            return
        canvas = getattr(pane, "canvas", None)
        if canvas is None:
            return
        # Always expand planar sides to complete metre squares before fit.
        # Do not rewrite ``_data_ext`` afterwards with a fractional bbox —
        # that was leaving Plan as a fringe of the first/last excavation square.
        snapped = self._snap_pane_extent(pane, QgsRectangle(ext))
        if snapped is None or snapped.isEmpty():
            return
        fit_ext = snapped
        if hasattr(pane, "_fit_extent_for_canvas"):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                fit_ext = pane._fit_extent_for_canvas(snapped)
        canvas.fit_data_extent(QgsRectangle(fit_ext))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            canvas._user_view = False
            ov = getattr(pane, "overlay", None)
            if ov is not None:
                ov.update()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            canvas.refresh()

    def _adaptive_extent_for_pane(self, pane):
        """Filtered footprint for Adaptive On (store-aware; not LOD sample)."""
        if pane is None:
            return None
        ext = None
        if self._has_point_store():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ext = self._cloud_fit_extent_for_pane(pane)
        if ext is not None and not ext.isEmpty():
            return ext
        fit_from = self._pane_fit_layers(pane)
        ext = L.padded_data_extent(fit_from)
        if ext is None or ext.isEmpty():
            ext = L.padded_data_extent(
                [lyr for lyr in (fit_from or []) if lyr is not None] or []
            )
        if ext is not None and not ext.isEmpty():
            ext = self._union_rect_with_structures(pane, ext, visible_only=True)
        return ext

    def _fit_filtered_views(self):
        """Adaptive On: zoom every pane to the filtered cloud (whole metres)."""
        if self.source is None:
            return
        for pane in (self.plan, self.longp, self.transp):
            ext = self._adaptive_extent_for_pane(pane)
            if ext is not None and not ext.isEmpty():
                self._force_pane_extent(pane, ext)
            else:
                # Last resort: allow show_layer to derive a frame.
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    pane.show_layer(
                        self._pane_layers(pane),
                        adaptive=True,
                        fit_from=self._pane_fit_layers(pane),
                    )
        # Overview / zoom changed — re-evaluate far vs near markers.
        if self._has_point_store():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._refresh_cloud_lod_views(refresh_canvas=True)
        self._refresh_zooms()

    def _fit_full_extent_views(self):
        """Adaptive Off: restore the full-data axis frame (live Stretch Z)."""
        if self.source is None:
            return
        if not self._home_extent:
            self._capture_home_extents()
        for pane in (self.plan, self.longp, self.transp):
            # Prefer a live full-data span so Stretch Z / Flip stay coherent;
            # cached home is only a fallback when the store span is unavailable.
            ext = self._full_pane_extent(pane)
            if ext is None or ext.isEmpty():
                key = self._pane_home_key(pane)
                if key and key in (self._home_extent or {}):
                    ext = QgsRectangle(self._home_extent[key])
            if ext is not None and not ext.isEmpty():
                self._force_pane_extent(pane, ext)
        if self._has_point_store():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._refresh_cloud_lod_views(refresh_canvas=True)
        self._refresh_zooms()

    def _adaptive_on(self):
        return bool(
            getattr(self, "chk_adaptive", None) and self.chk_adaptive.isChecked()
        )

    def _reframe_for_adaptive_filter(self):
        """Adaptive On after an XYZ/group filter: zoom to the filtered cloud.

        Not used from LOD / pan / wheel — those must keep the user's view.
        """
        if self.source is None or not self._adaptive_on():
            return
        if self._profile_active():
            # Sections stay on the corridor; Plan may follow the filter.
            ext = self._adaptive_extent_for_pane(self.plan)
            if ext is not None and not ext.isEmpty():
                self._force_pane_extent(self.plan, ext)
            if self._has_point_store():
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._refresh_cloud_lod_views(refresh_canvas=False)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._refresh_zooms()
            return
        self._fit_filtered_views()

    def _on_adaptive_toggled(self, on):
        """Adaptive Frame: reframe only — do not rebuild Draw / Density stacks."""
        if self.source is None:
            return
        if on:
            self._fit_filtered_views()
            # Density / setLayers can emit a late extent change — re-apply once.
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

    def _size_data_available(self):
        """True when Size boxes can be built (layer fields or store dims)."""
        if self._size_fields:
            return True
        cloud = getattr(self, "_point_cloud", None)
        return bool(cloud is not None and cloud.has_size_dims())

    def _on_size_toggled(self, on):
        self._touch_state()
        if self.source is None or not self._size_data_available():
            return
        self._sync_size_transparent_enabled()
        if on:
            self._rebuild_size_layers(refresh=False)
        # Size On/Off moves vectors between base and top face.
        self._rebuild_vector_layers(refresh=True)
        self._refresh_zooms()
        self._refresh_open_3d()

    def _on_size_transparent_toggled(self, _on=False):
        self._touch_state()
        if self.source is None or not self._size_data_available():
            return
        if self._size_mode_on() and self.size_layer is not None:
            self._apply_size_style()
        # Opaque ↔ transparent also switches vector base vs top-face placement.
        self._rebuild_vector_layers(refresh=True)
        self._refresh_zooms()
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
        if self.size_layer is None:
            return
        cloud = getattr(self, "_point_cloud", None)
        use_store = bool(
            self._has_point_store()
            and cloud is not None
            and cloud.has_size_dims()
        )
        z_s = self._z_stretch()
        prof = self._profile_spec()
        if use_store:
            idxs = self._store_display_indices(prefer_near=True)
            if getattr(self, "_profile_engaged", False) and prof is not None:
                mask = getattr(self, "_cloud_mask", None)
                idxs_sec = cloud.corridor_indices(
                    mask,
                    prof.get("frame"),
                    prof.get("wide_m"),
                    max_points=self._display_point_cap(),
                )
            else:
                idxs_sec = idxs
            L.rebuild_size_plan_from_store(
                cloud, idxs, self.size_layer, group_field=self.group_field
            )
            if getattr(self, "_profile_engaged", False) and prof is None:
                L.clear_section(self.long_size_layer)
                L.clear_section(self.trans_size_layer)
            else:
                L.rebuild_size_section_from_store(
                    cloud,
                    idxs_sec,
                    self.long_size_layer,
                    "long",
                    z_stretch=z_s,
                    profile=prof,
                    group_field=self.group_field,
                )
                L.rebuild_size_section_from_store(
                    cloud,
                    idxs_sec,
                    self.trans_size_layer,
                    "trans",
                    z_stretch=z_s,
                    profile=prof,
                    group_field=self.group_field,
                )
        else:
            if not self._size_fields or self.source is None:
                return
            L.rebuild_size_plan(self.source, self.size_layer, self._size_fields)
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

    def _quadre_formatters_from_data(self):
        """Archeo formatters from source features, or lean store ``quadre``."""
        fmt = None
        # Lean shells have no features; sample the layer only when it holds rows.
        # ``featureCount()`` on a Group-filtered memory source can abort QGIS.
        if self.source is not None and not self._is_lean_source():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                fmt = QG.formatters_from_layer(self.source)
        if fmt is None and getattr(self, "_point_cloud", None) is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                fmt = QG.formatters_from_cloud(
                    self._point_cloud,
                    mask=getattr(self, "_cloud_mask", None),
                )
        return fmt

    def _on_square_grid_toggled(self, on):
        self.chk_square_grid._user_set = True
        if on:
            # Rebuild every time — attach may have run before attrs were ready.
            self._quadre_fmt = self._quadre_formatters_from_data()
            if self._quadre_fmt is None:
                self.chk_square_grid.blockSignals(True)
                self.chk_square_grid.setChecked(False)
                self.chk_square_grid.blockSignals(False)
                self.square_grid = False
                self.chk_square_grid.setEnabled(False)
                self.chk_square_grid.setToolTip(
                    L.html_tooltip(*t_parts("tip.archeo_grid_unavailable_no_usable_quadr"))
                )
                self._apply_grid_options()
                return
            self.chk_square_grid.setEnabled(True)
        self.square_grid = bool(self.chk_square_grid.isChecked())
        self._apply_grid_options()

    def _refresh_quadre_formatters(self):
        """Rebuild letter/number formatters from ``quadre`` (layer or lean store)."""
        has_data = self.source is not None
        self._quadre_fmt = (
            self._quadre_formatters_from_data() if has_data else None
        )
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
            tip = L.html_tooltip(*t_parts("tip.archaeological_squares_from_the_quadre"))
            if not letters:
                tip = L.html_tooltip(*t_parts("tip.archeo_grid_unavailable_no_usable_quadr"))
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

    def _is_lean_source(self):
        """True when ``source`` is a schema shell (no cloned feature table)."""
        src = getattr(self, "source", None)
        if src is None:
            return False
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            return str(src.customProperty("arsysplotqgis_lean") or "") in (
                "1",
                "true",
                "True",
            )
        return False

    def _has_point_store(self):
        """True when the unified PointCloudStore is loaded and non-empty."""
        cloud = getattr(self, "_point_cloud", None)
        return cloud is not None and int(getattr(cloud, "n", 0) or 0) > 0

    def _reindex_point_store(self, layer):
        """Rebuild ``PointCloudStore`` from ``layer`` ignoring the live XYZ subset.

        ``layer.getFeatures()`` honours ``subsetString``. Indexing while a
        Resources Z filter is active would shrink the store to that window;
        Filter/Options Reset would then treat the slice as the full extent.
        """
        if layer is None:
            return getattr(self, "_point_cloud", None)
        prev = ""
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            prev = str(layer.subsetString() or "")
        if prev:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                layer.setSubsetString("")
        try:
            return PC.PointCloudStore.from_layer(layer, self.group_field)
        finally:
            if prev:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    layer.setSubsetString(prev)

    def _style_lod_mode_pill(self):
        """Terracotta rounded pill for Far / Near (inactive-button look)."""
        lab = getattr(self, "lbl_lod_mode", None)
        if lab is None:
            return
        # Terracotta / clay — readable on dark and light chrome.
        ink = "#5c2e15"
        border = "#c45c26"
        fill = "#e8a06a"
        lab.setStyleSheet(
            "QLabel#arsysLodModePill {"
            f"  color:{ink}; background:{fill}; border:1px solid {border};"
            "  border-radius:10px; padding:1px 10px; font-weight:600;"
            "  font-size:11px; min-width:2.6em;"
            "}"
        )

    def _header_lod_mode(self, vis):
        """Static Far/Near from filter size (not Plan/LONG/TRANS zoom)."""
        n = int(vis or 0)
        if n <= 0:
            return None
        return "far" if PC.wants_far_raster(n, self._display_point_cap()) else "near"

    def _set_lod_mode_pill(self, mode):
        """Header Far/Near: general LOD treatment of the filtered load.

        Static vs zoom — ``Far`` when ``vis > MAX_DISPLAY_POINTS`` (count-raster
        policy), ``Near`` when every filtered point can be drawn as markers.
        Pane chrome chips only appear under Far (per-view zoom); under Near the
        header alone is enough.
        """
        self._lod_mode = mode if mode in ("far", "near") else None
        lab = getattr(self, "lbl_lod_mode", None)
        if lab is None:
            return
        if self._lod_mode is None:
            lab.clear()
            lab.setToolTip("")
            lab.hide()
            return
        if self._lod_mode == "far":
            lab.setText(t("ui.lod_far"))
            lab.setToolTip(L.html_tooltip(*t_parts("tip.lod_far")))
        else:
            lab.setText(t("ui.lod_near"))
            lab.setToolTip(L.html_tooltip(*t_parts("tip.lod_near")))
        self._style_lod_mode_pill()
        lab.show()

    def _sync_pane_lod_pills(self, near_map=None, lod_regime=None):
        """Per-view chips only under Far regime (hidden when header is Near)."""
        if lod_regime is None:
            vis = 0
            cloud = getattr(self, "_point_cloud", None)
            mask = getattr(self, "_cloud_mask", None)
            if cloud is not None and mask is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    vis = int(cloud.visible_count(mask) or 0)
            lod_regime = bool(PC.wants_far_raster(vis, self._display_point_cap()))
        near_map = near_map or getattr(self, "_cloud_near", None) or {}
        panes = (
            ("plan", getattr(self, "plan", None)),
            ("long", getattr(self, "longp", None)),
            ("trans", getattr(self, "transp", None)),
        )
        for key, pane in panes:
            if pane is None or not hasattr(pane, "set_lod_mode"):
                continue
            if not lod_regime:
                pane.set_lod_mode(None)
                continue
            near = bool(near_map.get(key, False))
            mode = "near" if near else "far"
            label = t("ui.lod_near") if near else t("ui.lod_far")
            pane.set_lod_mode(mode, label=label)
        # Open Zoom windows: own far/near only when Far regime is on.
        for win in list((getattr(self, "_zoom_windows", None) or {}).values()):
            if win is None:
                continue
            zp = getattr(win, "pane", None)
            if zp is None or not hasattr(zp, "set_lod_mode"):
                continue
            if not lod_regime:
                zp.set_lod_mode(None)
                continue
            near = bool(getattr(win, "_cloud_near", False))
            mode = "near" if near else "far"
            label = t("ui.lod_near") if near else t("ui.lod_far")
            zp.set_lod_mode(mode, label=label)

    def _set_point_count_status(self, vis, total, vec_bit="", lod_mode=None):
        """Point counts + header Far/Near + pane chips (Far regime only)."""
        lab = getattr(self, "lbl_count", None)
        if lab is not None:
            lab.setText(
                t(
                    "ui.points_count",
                    vis=fmt_int(vis),
                    total=fmt_int(total),
                    vec=vec_bit or "",
                )
            )
        self._set_lod_mode_pill(lod_mode)
        # Pane chips only when the global treatment is Far — not when Near.
        self._sync_pane_lod_pills(
            near_map=getattr(self, "_cloud_near", None),
            lod_regime=(lod_mode == "far"),
        )

    def _apply_filters_now(self):
        if not self.source:
            return
        # Capture epoch up front. Reset / a newer schedule bumps it; if a nested
        # pass (processEvents in Density / busy) started with older XYZ, bail
        # before writing mask / subset so the filter cannot stick.
        epoch = int(getattr(self, "_filter_epoch", 0) or 0) + 1
        self._filter_epoch = epoch
        # Unified path whenever the store exists (all normal loads after Fase 1).
        if self._has_point_store():
            self._apply_filters_store(epoch=epoch)
            return
        # Fallback only if indexing failed — keep a minimal classic path.
        ranges = {
            "x": self.rng_x.values(),
            "y": self.rng_y.values(),
            "z": self.rng_z.values(),
        }
        groups = self.active_groups
        if not getattr(self, "_group_btns", None):
            groups = None
        if not self._filter_epoch_alive(epoch):
            return
        L.apply_subset(self.source, groups, ranges, self.group_field)
        if not self._filter_epoch_alive(epoch):
            return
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
            L.clear_section(self.long_structure_layer)
            L.clear_section(self.trans_structure_layer)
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
        if not self._filter_epoch_alive(epoch):
            return
        L.copy_renderer(self.source, self.long_layer)
        L.copy_renderer(self.source, self.trans_layer)
        nvec = self._rebuild_vector_layers(refresh=False)
        self._rebuild_refit_layers(refresh=False)
        self._rebuild_structure_layers(refresh=False)
        if self._size_mode_on():
            self._rebuild_size_layers(refresh=False)
        self._sync_draw_buttons()
        vis = int(self.source.featureCount())
        total = int(getattr(self, "_source_point_total", 0) or 0)
        total = max(total, vis)
        vec_bit = t("ui.vectors_bit", nvec=fmt_int(nvec)) if nvec else ""
        self._set_point_count_status(
            vis, total, vec_bit=vec_bit, lod_mode=self._header_lod_mode(vis)
        )
        if self.density_on:
            if not self._dens_params_user:
                self._auto_density_params(rebuild=False)
            self._rebuild_density(refresh=False)
        if not self._filter_epoch_alive(epoch):
            return
        self._refresh_canvases()
        self._reframe_for_adaptive_filter()
        self._refresh_open_3d()
        self._sync_z_stretch_overlays()
        if prof is not None:
            self._maybe_autostretch_profile_z()
        if getattr(self, "_profile_engaged", False):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._apply_profile_visuals()

    def _apply_filters_cloud(self):
        """Back-compat name — prefer ``_apply_filters_store``."""
        self._apply_filters_store()

    def _filter_epoch_alive(self, epoch):
        """False when Reset / a newer apply superseded this pass."""
        return int(epoch) == int(getattr(self, "_filter_epoch", 0) or 0)

    def _apply_filters_store(self, epoch=None):
        """Unified filters: NumPy mask + LOD markers; far raster when needed."""
        cloud = self._point_cloud
        if cloud is None or self.source is None:
            return
        if epoch is None:
            epoch = int(getattr(self, "_filter_epoch", 0) or 0)
        ranges = {
            "x": self.rng_x.values(),
            "y": self.rng_y.values(),
            "z": self.rng_z.values(),
        }
        groups = self.active_groups
        if not getattr(self, "_group_btns", None):
            groups = None
        if not self._filter_epoch_alive(epoch):
            return
        lean = self._is_lean_source()
        if lean:
            # Lean shell has no features — never drive visibility via subsetString.
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self.source.setSubsetString("")
        else:
            # Full private source: keep subset for vectors / size / profile CSV.
            L.apply_subset(self.source, groups, ranges, self.group_field)
        if not self._filter_epoch_alive(epoch):
            return
        mask = cloud.compute_mask(ranges, groups)
        self._cloud_mask = mask
        self._drop_cloud_density_inputs()
        vis = cloud.visible_count(mask)
        total = int(getattr(self, "_source_point_total", 0) or cloud.n or 0)
        self._clear_cross_hover()
        if getattr(self, "_group_btns", None) and self.colors:
            self._restyle_points(list(self._group_btns))
        if not self._filter_epoch_alive(epoch):
            return
        z_s = self._z_stretch()
        # Count rasters only when the marker budget is exceeded.
        if PC.wants_far_raster(vis, self._display_point_cap()):
            self._rebuild_cloud_aggregates(z_stretch=z_s)
        else:
            self._drop_cloud_aggregates()
        if not self._filter_epoch_alive(epoch):
            return
        self._refresh_cloud_lod_views(refresh_canvas=False)
        nvec = self._rebuild_vector_layers(refresh=False)
        if self._size_mode_on():
            self._rebuild_size_layers(refresh=False)
        self._rebuild_refit_layers(refresh=False)
        self._rebuild_structure_layers(refresh=False)
        self._sync_draw_buttons()
        if not self._filter_epoch_alive(epoch):
            return
        vec_bit = t("ui.vectors_bit", nvec=fmt_int(nvec)) if nvec else ""
        # Header Far/Near = filter size vs 12k (static); panes only under Far.
        self._set_point_count_status(
            vis, total, vec_bit=vec_bit, lod_mode=self._header_lod_mode(vis)
        )
        if self.density_on:
            if not self._dens_params_user:
                self._auto_density_params(rebuild=False)
            self._rebuild_density(refresh=False)
        if not self._filter_epoch_alive(epoch):
            return
        self._refresh_canvases()
        self._reframe_for_adaptive_filter()
        self._refresh_open_3d()
        self._sync_z_stretch_overlays()
        if self._profile_spec() is not None:
            self._maybe_autostretch_profile_z()
        if getattr(self, "_profile_engaged", False):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._apply_profile_visuals()

    def _rebuild_cloud_aggregates(self, z_stretch=1.0):
        """Full-mask count rasters for Plan / LONG / TRANS (when far applies)."""
        cloud = getattr(self, "_point_cloud", None)
        mask = getattr(self, "_cloud_mask", None)
        if cloud is None or mask is None:
            self._drop_cloud_aggregates()
            return
        vis = cloud.visible_count(mask)
        if not PC.wants_far_raster(vis, self._display_point_cap()):
            self._drop_cloud_aggregates()
            return
        crs = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            crs = self.source.crs() if self.source is not None else None
        self._drop_cloud_aggregates()
        for key, mode in (("plan", "plan"), ("long", "long"), ("trans", "trans")):
            zs = 1.0 if key == "plan" else z_stretch
            rlayer, path = PC.build_count_raster_layer(
                cloud,
                mask,
                mode=mode,
                z_stretch=zs,
                crs=crs,
                name=f"cloud-{key}",
            )
            if rlayer is None:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                L.keep_private(rlayer)
            self._cloud_agg[key] = rlayer
            if path:
                self._cloud_agg_paths[key] = path

    def _cloud_count_raster_for_pane(self, pane):
        """Count raster for a pane — Flip-baked when H/V is on, else base agg.

        Far LOD always uses this. Flip must not switch the view to markers.
        Fit extents still use the unflipped base (``_pane_fit_layers``) so
        ``_fit_extent_for_canvas`` can map data → map once.
        """
        if pane is None or not self._has_point_store():
            return None
        key, _pts = self._pane_key_and_points(pane)
        if key is None:
            return None
        base = (getattr(self, "_cloud_agg", None) or {}).get(key)
        if base is None or not base.isValid():
            return None
        flip_h, flip_v = FV.pane_display_axes(pane)
        if not flip_h and not flip_v:
            return base
        data_crs = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if self.source is not None:
                data_crs = self.source.crs()
        resolved = FV.sync_pane(pane, data_crs=data_crs)
        if not resolved.active:
            # Derived CRS unavailable — keep data-space raster.
            return base
        cache = getattr(self, "_cloud_agg_flip", None)
        if not isinstance(cache, FV.FlipRasterCache):
            cache = FV.FlipRasterCache()
            self._cloud_agg_flip = cache
        return cache.display_layer(
            key,
            base,
            flip_h,
            flip_v,
            resolved.dest_crs,
            keep_private=L.keep_private,
        )

    def _on_cloud_lod_timer(self):
        """Main-pane LOD refresh, then any Zoom windows that asked for an update."""
        self._refresh_cloud_lod_views(refresh_canvas=True)
        pending = getattr(self, "_cloud_zoom_pending", None) or set()
        self._cloud_zoom_pending = set()
        if not pending:
            return
        for win in list((getattr(self, "_zoom_windows", None) or {}).values()):
            if win is None or id(win) not in pending:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                if not win.isVisible():
                    continue
                self._sync_cloud_zoom_window(win, preserve_extent=True)

    def _ensure_zoom_cloud_marker_layer(self, win, mode):
        """Private marker layer for one Zoom window (not shared with main)."""
        lyr = getattr(win, "_cloud_marker_layer", None)
        if lyr is not None and lyr.isValid():
            return lyr
        if self.source is None:
            return None
        name = f"{self.source.name()} · zoom LOD"
        if mode == "plan":
            lyr = L.make_lod_plan_layer(name, self.source.crs(), self.source.fields())
        else:
            lyr = L.make_section_layer(name, self.source.crs(), self.source.fields())
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            L.keep_private(lyr)
        win._cloud_marker_layer = lyr
        return lyr

    def _ensure_zoom_cloud_line_layer(self, win, mode):
        """Private vector shafts for one Zoom window (own LOD idxs, not main)."""
        lyr = getattr(win, "_cloud_line_layer", None)
        if lyr is not None and lyr.isValid():
            return lyr
        if self.source is None:
            return None
        name = f"{self.source.name()} · zoom vec"
        if mode == "plan":
            lyr = L.make_line_layer(name, self.source.crs(), self.source.fields())
        else:
            lyr = L.make_section_line_layer(
                name, self.source.crs(), self.source.fields()
            )
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            L.keep_private(lyr)
        win._cloud_line_layer = lyr
        return lyr

    def _ensure_zoom_cloud_size_layer(self, win, mode):
        """Private Size boxes for one Zoom window (same idxs as Zoom Near)."""
        lyr = getattr(win, "_cloud_size_layer", None)
        if lyr is not None and lyr.isValid():
            return lyr
        if self.source is None:
            return None
        name = f"{self.source.name()} · zoom size"
        lyr = L.make_size_layer(
            name,
            self.source.crs(),
            self.source.fields(),
            section=(mode != "plan"),
        )
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            L.keep_private(lyr)
        win._cloud_size_layer = lyr
        return lyr

    def _style_zoom_cloud_size_layer(self, lyr):
        """Match Zoom Size boxes to the main Size style."""
        if lyr is None:
            return
        if getattr(self, "size_layer", None) is not None:
            L.copy_renderer(self.size_layer, lyr)
            return
        values = (
            list(self._group_btns)
            if getattr(self, "_group_btns", None)
            else None
        )
        L.style_size_by_group(
            lyr,
            self.group_field,
            cmap=self.colors,
            values=values,
            opaque=not self._size_transparent_on(),
        )

    def _style_zoom_cloud_line_layer(self, lyr):
        """Match Zoom shafts to the main vector style."""
        if lyr is None:
            return
        if self.line_layer is not None:
            L.copy_renderer(self.line_layer, lyr)
            return
        L.style_lines_by_group(
            lyr,
            self.group_field,
            width=self._line_width(),
            head=self.arrow_size,
            values=list(self._group_btns)
            if getattr(self, "_group_btns", None)
            else None,
            cmap=self.colors,
            on_opaque_box=self._vector_size_on_top(),
        )

    def _sync_cloud_zoom_window(self, win, preserve_extent=True, force_far=False):
        """Far/near for a Zoom window from *its* canvas extent (paper kept)."""
        if not self._has_point_store() or win is None:
            return
        cloud = getattr(self, "_point_cloud", None)
        mask = getattr(self, "_cloud_mask", None)
        if cloud is None or mask is None:
            return
        try:
            import numpy as np
        except ImportError:
            return
        src_pane = getattr(win, "_source_pane", None)
        zoom_pane = getattr(win, "pane", None)
        if src_pane is None or zoom_pane is None:
            return
        key, _pts = self._pane_key_and_points(src_pane)
        mode = key if key in ("plan", "long", "trans") else "plan"
        z_s = self._z_stretch()
        zs = 1.0 if mode == "plan" else z_s
        gfield = self.group_field or "group"
        rect = self._cloud_pane_extent_hv(zoom_pane, mode=mode)
        data_span = PC.data_hv_span(cloud, mask, mode=mode, z_stretch=zs)
        # Flip-baked count for the Zoom pane; base agg for Fit footprint.
        agg = self._cloud_count_raster_for_pane(zoom_pane)
        fit_agg = (getattr(self, "_cloud_agg", None) or {}).get(mode)
        # Stable paper footprint = full filtered cloud.
        paper_ext = self._cloud_fit_extent_for_pane(src_pane)

        near = False
        idxs = np.asarray([], dtype=np.int64)
        prof = (
            self._profile_spec()
            if getattr(self, "_profile_engaged", False)
            else None
        )
        prof_sec = bool(prof is not None and mode in ("long", "trans"))
        if prof_sec:
            # Profile Zoom: always corridor markers in U/V (never site far raster).
            near = True
            idxs = cloud.corridor_indices(
                mask,
                prof.get("frame"),
                prof.get("wide_m"),
                max_points=self._display_point_cap(),
            )
        elif not force_far and rect is not None:
            idxs_in = cloud.indices_in_rect(
                mask, rect[0], rect[1], rect[2], rect[3], mode=mode, z_stretch=zs
            )
            n_in = len(idxs_in)
            zoomed = PC.view_wants_markers(
                rect, data_span, frac=PC.MARKERS_VIEW_FRAC
            )
            if n_in <= self._display_point_cap():
                near = True
                idxs = idxs_in
            elif zoomed and n_in > 0:
                near = True
                sub = np.zeros(cloud.n, dtype=bool)
                sub[idxs_in] = True
                idxs = cloud.lod_indices(sub, self._display_point_cap())
        win._cloud_near = bool(near)

        # Fill Zoom-private layers for this extent; stack policy is shared.
        marker = self._ensure_zoom_cloud_marker_layer(win, mode)
        line_lyr = self._ensure_zoom_cloud_line_layer(win, mode)
        size_on = bool(
            self._size_mode_on()
            and self._size_data_available()
            and cloud.has_size_dims()
        )
        size_lyr = (
            self._ensure_zoom_cloud_size_layer(win, mode) if size_on else None
        )
        draw = self._effective_draw_mode()
        want_pts = draw in ("points", "both")
        want_vec = draw in ("vectors", "both") and cloud.has_axes()
        vec_fixed = bool(getattr(self, "vector_fixed", False))
        vec_cm = float(
            getattr(self, "vector_len_cm", L.VECTOR_LEN_CM_DEFAULT)
            or L.VECTOR_LEN_CM_DEFAULT
        )
        lift_top = bool(self._vector_size_on_top())

        def _clear_zoom_markers():
            if marker is None:
                return
            if mode == "plan":
                PC.fill_plan_layer(marker, cloud, [], group_field=gfield)
            else:
                PC.fill_section_layer(
                    marker, cloud, [], mode, z_stretch=z_s, group_field=gfield
                )

        def _clear_zoom_size():
            lyr = getattr(win, "_cloud_size_layer", None)
            if lyr is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    L.clear_section(lyr)

        def _fill_markers(sel):
            if marker is None:
                return
            if mode == "plan":
                PC.fill_plan_layer(marker, cloud, sel, group_field=gfield)
            elif prof_sec:
                PC.fill_section_layer_profile(
                    marker,
                    cloud,
                    sel,
                    mode,
                    z_stretch=z_s,
                    profile=prof,
                    group_field=gfield,
                )
            else:
                PC.fill_section_layer(
                    marker,
                    cloud,
                    sel,
                    mode,
                    z_stretch=z_s,
                    group_field=gfield,
                )
            self._style_cloud_marker_layer(marker)

        def _fill_size(sel):
            if size_lyr is None:
                return
            if mode == "plan":
                L.rebuild_size_plan_from_store(
                    cloud, sel, size_lyr, group_field=gfield
                )
            else:
                L.rebuild_size_section_from_store(
                    cloud,
                    sel,
                    size_lyr,
                    mode,
                    z_stretch=z_s,
                    profile=prof if prof_sec else None,
                    group_field=gfield,
                )
            self._style_zoom_cloud_size_layer(size_lyr)

        def _fill_lines(sel):
            if line_lyr is None:
                return
            if mode == "plan":
                L.rebuild_vectors_from_store(
                    cloud,
                    sel,
                    line_lyr,
                    group_field=gfield,
                    fixed=vec_fixed,
                    fixed_cm=vec_cm,
                    size_on_top=lift_top,
                )
            else:
                L.rebuild_section_lines_from_store(
                    cloud,
                    sel,
                    line_lyr,
                    mode,
                    z_stretch=z_s,
                    profile=prof,
                    group_field=gfield,
                    fixed=vec_fixed,
                    fixed_cm=vec_cm,
                    size_on_top=lift_top,
                )
            self._style_zoom_cloud_line_layer(line_lyr)

        if near:
            if want_pts and size_on and size_lyr is not None:
                _clear_zoom_markers()
                _fill_size(idxs)
            elif want_pts:
                _clear_zoom_size()
                _fill_markers(idxs)
            else:
                _clear_zoom_markers()
                _clear_zoom_size()
            if want_vec:
                _fill_lines(idxs)
            elif line_lyr is not None:
                L.clear_section(line_lyr)
        else:
            # Far: Size off; markers empty unless no count raster (fallback).
            _clear_zoom_size()
            idxs_far = cloud.lod_indices(mask, self._display_point_cap())
            if want_vec:
                _fill_lines(idxs_far)
            elif line_lyr is not None:
                L.clear_section(line_lyr)
            if agg is not None and agg.isValid():
                _clear_zoom_markers()
            elif want_pts:
                _fill_markers(idxs_far)
            else:
                _clear_zoom_markers()

        _st_line, _st_area = self._structure_layers_for_pane(src_pane)
        # Shared stack policy (Size vs Model, vectors, density, refits, far agg).
        layers = self._assemble_view_stack(
            key,
            near=near,
            pts=marker,
            size_lyr=size_lyr if size_on else getattr(win, "_cloud_size_layer", None),
            lines=line_lyr,
            agg=agg,
            ref=self._refit_layer_for_pane(src_pane),
            struct_line=_st_line,
            struct_area=_st_area,
            overlays=True,
        )

        fit = []
        if fit_agg is not None and fit_agg.isValid():
            fit = [fit_agg]
        elif layers:
            fit = list(layers)
        if not layers and not fit:
            return
        canvas = zoom_pane.canvas
        # Paper footprint in **canvas / map** metres (Flip H/V applied).
        paper_map = None
        if paper_ext is not None and not paper_ext.isEmpty():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                paper_map = (
                    zoom_pane._fit_extent_for_canvas(paper_ext)
                    if hasattr(zoom_pane, "_fit_extent_for_canvas")
                    else QgsRectangle(paper_ext)
                )
        # Keep / restore view extent around the layer swap.
        prev_ext = None
        if preserve_extent and not force_far:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                prev_ext = QgsRectangle(canvas.extent())
        do_fit = bool(force_far or not preserve_extent)
        if do_fit:
            zoom_pane.show_layer(layers, adaptive=True, fit_from=fit or layers)
            # padded_data_extent can be in layer CRS; fullExtent is canvas CRS
            # (correct with Flip). Prefer that so Fit is never an empty frame.
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                fe = canvas.fullExtent()
                if fe is not None and not fe.isEmpty():
                    canvas.fit_data_extent(fe)
                elif paper_map is not None and not paper_map.isEmpty():
                    canvas.fit_data_extent(paper_map)
        else:
            # Wheel / pan LOD refresh: swap layers without rebuilding Flip CRS
            # or re-fitting (that remapped the extent and broke Zoom after Flip).
            crs_layer = None
            for lyr in layers:
                prop = str(lyr.customProperty("arsysplotqgis") or "")
                if prop.startswith(("refits", "structures", "size")):
                    continue
                crs_layer = lyr
                break
            if crs_layer is None and layers:
                crs_layer = layers[0]
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                data_crs = None
                if self.source is not None:
                    data_crs = self.source.crs()
                FV.ensure_canvas_crs(
                    zoom_pane, data_crs=data_crs, crs_layer=crs_layer
                )
                zoom_pane._sync_overlay_flip()
                canvas.setLayers(list(layers))
            if prev_ext is not None and not prev_ext.isEmpty():
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    canvas._fitting = True
                    canvas._user_view = True
                    canvas.setExtent(prev_ext)
                    canvas.refresh()
                    canvas._fitting = False
            else:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    canvas.refresh()
        if paper_map is not None and not paper_map.isEmpty():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                canvas._data_ext = QgsRectangle(paper_map)
        # Panel-chrome chip: this Zoom's own Far/Near (same LOD regime).
        if hasattr(zoom_pane, "set_lod_mode"):
            lod_regime = bool(PC.wants_far_raster(
                cloud.visible_count(mask), self._display_point_cap()
            ))
            if not lod_regime:
                zoom_pane.set_lod_mode(None)
            else:
                mode = "near" if near else "far"
                zoom_pane.set_lod_mode(
                    mode,
                    label=t("ui.lod_near") if near else t("ui.lod_far"),
                )
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            zoom_pane.overlay.update()

    def _cloud_fit_extent_for_pane(self, pane):
        """Full filtered-cloud footprint for Fit (never the sparse LOD sample).

        Profile LONG/TRANS use corridor metres (dominant / other plan axis × Z),
        not the site-wide XZ/YZ span — otherwise a Y-dominant cut is framed on X.
        """
        if not self._has_point_store():
            return None
        cloud = getattr(self, "_point_cloud", None)
        mask = getattr(self, "_cloud_mask", None)
        if cloud is None or mask is None:
            return None
        key, _pts = self._pane_key_and_points(pane)
        mode = key if key in ("plan", "long", "trans") else "plan"
        zs = 1.0 if mode == "plan" else self._z_stretch()
        prof = None
        if mode in ("long", "trans") and getattr(self, "_profile_engaged", False):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                prof = self._profile_spec()
        span = PC.data_hv_span(
            cloud, mask, mode=mode, z_stretch=zs, profile=prof
        )
        if span is None:
            return None
        (h0, h1), (v0, v1) = span
        if h1 < h0:
            h0, h1 = h1, h0
        if v1 < v0:
            v0, v1 = v1, v0
        # Breathing room (~2%). Local U/V: no H pad — Fit snaps U/V to whole
        # metres so the corridor (±Wide/2 or 0…L) nests inside metric ticks.
        local_uv = False
        if prof is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                local_uv = (
                    P.normalize_projection(prof.get("projection"))
                    == P.PROJECTION_LOCAL
                )
        if local_uv:
            span_v = max(v1 - v0, 1e-6)
            pad_h = 0.0
            pad_v = max(0.01, 0.02 * span_v)
        else:
            pad_h = max(0.05, 0.02 * (h1 - h0 or 1.0))
            pad_v = max(0.05, 0.02 * (v1 - v0 or 1.0))
        rect = QgsRectangle(h0 - pad_h, v0 - pad_v, h1 + pad_h, v1 + pad_v)
        return self._union_rect_with_structures(pane, rect, visible_only=True)

    def _cloud_pane_extent_hv(self, pane, mode="plan"):
        """Visible plot → (h0,h1,v0,v1) in **data** cloud space (unflipped).

        Prefer the labelled plot frame (inside axis pads), not the full canvas
        extent — letterboxed TRANS/LONG and pad strips otherwise pull in points
        that the overlay chrome hides. Flip H/V uses a derived canvas CRS
        (x'=-x, y'=-y); count arrays stay in the source CRS, so map→data before
        ``indices_in_rect``.
        """
        canvas = getattr(pane, "canvas", None)
        if canvas is None:
            return None
        h0 = h1 = v0 = v1 = None
        overlay = getattr(pane, "overlay", None)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if overlay is not None:
                xform = canvas.getCoordinateTransform()
                if xform is not None:
                    frame = overlay._plot_frame(
                        xform, overlay.width(), overlay.height()
                    )
                    if frame is not None and len(frame) >= 8:
                        h0 = float(frame[4])
                        h1 = float(frame[5])
                        v0 = float(frame[6])
                        v1 = float(frame[7])
        if h0 is None:
            ext = None
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ext = canvas.extent()
            if ext is None or ext.isEmpty():
                return None
            h0 = float(ext.xMinimum())
            h1 = float(ext.xMaximum())
            v0 = float(ext.yMinimum())
            v1 = float(ext.yMaximum())
        flip_active = bool(getattr(pane, "_flip_crs_active", False))
        flip_h, flip_v = FV.pane_display_axes(pane)
        flip_h = flip_active and flip_h
        flip_v = flip_active and flip_v
        # Map → data: Flip about origin is involutive (same as data→map).
        if flip_h:
            h0, h1 = -h1, -h0
        if flip_v:
            v0, v1 = -v1, -v0
        return (h0, h1, v0, v1)

    def _style_cloud_marker_layer(self, layer):
        """Copy plan group styling onto a cloud LOD / section marker layer."""
        if layer is None or self.source is None:
            return
        L.copy_renderer(self.source, layer)
        # Model (Cross, …) must follow General — Zoom/LOD are what the user sees.
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            L.apply_marker_shape(layer, self._point_shape())
        # Live canvases use px sizes; a bare clone can look like default QGIS dots.
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            size_mm = max(0.0, float(self.point_size))
            size_px = self._mm_to_screen_px(size_mm)
            L.apply_marker_size(layer, size_px, size_unit="px")

    def _restyle_cloud_display_layers(self):
        """Push source colours / Model / size onto every cloud marker layer."""
        if not self._has_point_store():
            return
        layers = [
            getattr(self, "_cloud_plan_layer", None),
            getattr(self, "long_layer", None),
            getattr(self, "trans_layer", None),
        ]
        for win in (getattr(self, "_zoom_windows", None) or {}).values():
            if win is None:
                continue
            layers.append(getattr(win, "_cloud_marker_layer", None))
        for lyr in layers:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._style_cloud_marker_layer(lyr)

    def _refresh_cloud_lod_views(
        self, refresh_canvas=True, skip_profile_section_fill=False
    ):
        """Far = count raster only; near = Model-styled markers in view.

        Flip is orthogonal: it never forces markers or clears the count raster.
        PLAN keeps the far/near LOD policy. With Profile engaged, LONG/TRANS
        always show corridor markers (never the site-wide count raster).

        ``skip_profile_section_fill``: Stretch pipeline Bake already wrote
        Profile markers — do not fill them a second time in the same pass.
        """
        # Before corridor Fit / whole-metre ensure: Local must already be U/V.
        if getattr(self, "_profile_engaged", False):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._sync_profile_section_axes()
        if not self._has_point_store():
            return
        cloud = getattr(self, "_point_cloud", None)
        mask = getattr(self, "_cloud_mask", None)
        if cloud is None or mask is None:
            return
        try:
            import numpy as np
        except ImportError:
            return
        gfield = self.group_field or "group"
        z_s = self._z_stretch()
        prof = self._profile_spec()
        prof_engaged = bool(getattr(self, "_profile_engaged", False))
        prof_active = bool(prof_engaged and prof is not None)
        panes = (
            ("plan", getattr(self, "plan", None), "plan"),
            ("long", getattr(self, "longp", None), "long"),
            ("trans", getattr(self, "transp", None), "trans"),
        )
        lod_n = 0
        near_map = {"plan": False, "long": False, "trans": False}
        for key, pane, mode in panes:
            zs = 1.0 if mode == "plan" else z_s
            # Profile LONG/TRANS: corridor markers (or empty while picking).
            if mode in ("long", "trans") and prof_engaged:
                near_map[key] = True
                if skip_profile_section_fill and prof_active:
                    lyr = (
                        self.long_layer if mode == "long" else self.trans_layer
                    )
                    with suppress(
                        AttributeError, RuntimeError, TypeError, ValueError
                    ):
                        lod_n = max(lod_n, int(lyr.featureCount() or 0))
                    continue
                if prof_active:
                    idxs_p = cloud.corridor_indices(
                        mask,
                        prof.get("frame"),
                        prof.get("wide_m"),
                        max_points=self._display_point_cap(),
                    )
                    PC.fill_section_layer_profile(
                        self.long_layer if mode == "long" else self.trans_layer,
                        cloud,
                        idxs_p,
                        mode,
                        z_stretch=z_s,
                        profile=prof,
                        group_field=gfield,
                    )
                    self._style_cloud_marker_layer(
                        self.long_layer if mode == "long" else self.trans_layer
                    )
                    lod_n = max(lod_n, len(idxs_p))
                else:
                    PC.fill_section_layer(
                        self.long_layer if mode == "long" else self.trans_layer,
                        cloud,
                        [],
                        mode,
                        z_stretch=z_s,
                        group_field=gfield,
                    )
                continue
            canvas = getattr(pane, "canvas", None) if pane is not None else None
            user_view = bool(getattr(canvas, "_user_view", False)) if canvas else False
            rect = (
                self._cloud_pane_extent_hv(pane, mode=mode)
                if pane is not None
                else None
            )
            data_span = PC.data_hv_span(cloud, mask, mode=mode, z_stretch=zs)
            # Overview / Fit / fresh load (_user_view False): far for large
            # tables — Flip does not change this (count raster is Flip-baked).
            if not user_view:
                vis = cloud.visible_count(mask)
                if vis <= self._display_point_cap():
                    near = True
                    idxs = np.flatnonzero(mask)
                else:
                    near = False
                    idxs = np.asarray([], dtype=np.int64)
            elif rect is None:
                vis = cloud.visible_count(mask)
                near = vis <= self._display_point_cap()
                idxs = np.flatnonzero(mask) if near else np.asarray([], dtype=np.int64)
            else:
                h0, h1, v0, v1 = rect
                idxs_in = cloud.indices_in_rect(
                    mask, h0, h1, v0, v1, mode=mode, z_stretch=zs
                )
                n_in = len(idxs_in)
                # Early markers: moderate zoom (view < frac of data span),
                # not only when ≤ MAX points remain in frame.
                zoomed = PC.view_wants_markers(
                    rect, data_span, frac=PC.MARKERS_VIEW_FRAC
                )
                if n_in <= self._display_point_cap():
                    near = True
                    idxs = idxs_in
                elif zoomed and n_in > 0:
                    near = True
                    sub = np.zeros(cloud.n, dtype=bool)
                    sub[idxs_in] = True
                    idxs = cloud.lod_indices(sub, self._display_point_cap())
                else:
                    near = False
                    idxs = np.asarray([], dtype=np.int64)
            near_map[key] = bool(near)
            if key == "plan":
                plan_lod = getattr(self, "_cloud_plan_layer", None)
                if plan_lod is not None:
                    if near:
                        PC.fill_plan_layer(
                            plan_lod, cloud, idxs, group_field=gfield
                        )
                        self._style_cloud_marker_layer(plan_lod)
                        lod_n = max(lod_n, len(idxs))
                    else:
                        PC.fill_plan_layer(
                            plan_lod, cloud, [], group_field=gfield
                        )
            elif key == "long":
                if near:
                    PC.fill_section_layer(
                        self.long_layer,
                        cloud,
                        idxs,
                        "long",
                        z_stretch=z_s,
                        group_field=gfield,
                    )
                    self._style_cloud_marker_layer(self.long_layer)
                    lod_n = max(lod_n, len(idxs))
                else:
                    PC.fill_section_layer(
                        self.long_layer,
                        cloud,
                        [],
                        "long",
                        z_stretch=z_s,
                        group_field=gfield,
                    )
            elif key == "trans":
                if near:
                    PC.fill_section_layer(
                        self.trans_layer,
                        cloud,
                        idxs,
                        "trans",
                        z_stretch=z_s,
                        group_field=gfield,
                    )
                    self._style_cloud_marker_layer(self.trans_layer)
                    lod_n = max(lod_n, len(idxs))
                else:
                    PC.fill_section_layer(
                        self.trans_layer,
                        cloud,
                        [],
                        "trans",
                        z_stretch=z_s,
                        group_field=gfield,
                    )
        prev_near = getattr(self, "_cloud_near", None) or {}
        prev_plan_near = bool(prev_near.get("plan"))
        self._cloud_near = near_map
        # Plan near still drives vector/size rebuilds; header Far is filter-only.
        plan_near = bool(near_map.get("plan"))
        self._cloud_lod_n = lod_n if plan_near else 0
        # Near / Profile / Draw→Vectors|Both: rebuild shafts (LOD even when far).
        nvec = 0
        want_vec = self._effective_draw_mode() in ("vectors", "both")
        if plan_near or prev_plan_near or prof_engaged or want_vec:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                nvec = int(self._rebuild_vector_layers(refresh=False) or 0)
            if self._size_mode_on() and (plan_near or prev_plan_near or prof_engaged):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._rebuild_size_layers(refresh=False)
        else:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._sync_draw_buttons()
        vis = cloud.visible_count(mask)
        lod_regime = bool(PC.wants_far_raster(vis, self._display_point_cap()))
        if refresh_canvas:
            total = int(getattr(self, "_source_point_total", 0) or cloud.n or 0)
            vec_bit = t("ui.vectors_bit", nvec=fmt_int(nvec)) if nvec else ""
            # Header Far/Near from filter size; panes/Zoom only under Far.
            self._set_point_count_status(
                vis,
                total,
                vec_bit=vec_bit,
                lod_mode=self._header_lod_mode(vis),
            )
            self._refresh_canvases()
        else:
            self._sync_pane_lod_pills(near_map=near_map, lod_regime=lod_regime)

    def _profile_autostretch_token(self):
        a, b = self._profile_a, self._profile_b
        src_id = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            src_id = self.source.id() if self.source is not None else None
        return (
            a,
            b,
            round(float(self._profile_wide_cm or 0.0), 3),
            P.normalize_projection(
                getattr(self, "_profile_projection", P.PROJECTION_LOCAL)
            ),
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
                    self._run_section_stretch_pipeline("autostretch_off")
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
            self._run_section_stretch_pipeline("autostretch")
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self.notify(t("profile.stretch_z", factor=f"{needed:.1f}"), level="info")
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
            self._run_section_stretch_pipeline("immediate")
            return
        timer.start(max(0, int(delay_ms)))

    def _scale_section_map_rect(self, rect, ratio):
        """Scale the vertical (Z) map axis of a LONG/TRANS canvas rect."""
        if rect is None:
            return None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if rect.isEmpty():
                return None
            r = float(ratio)
            if abs(r - 1.0) < 1e-12:
                return QgsRectangle(rect)
            return QgsRectangle(
                float(rect.xMinimum()),
                float(rect.yMinimum()) * r,
                float(rect.xMaximum()),
                float(rect.yMaximum()) * r,
            )
        return None

    def _capture_section_user_views(self):
        """Snapshot zoom/pan on section panes / Zoom windows before Stretch Z."""
        out = []
        panes = [getattr(self, "longp", None), getattr(self, "transp", None)]
        for win in list(getattr(self, "_zoom_windows", {}).values()):
            if win is None:
                continue
            if getattr(getattr(win, "pane", None), "v_axis", None) == "z":
                panes.append(win.pane)
        for pane in panes:
            if pane is None:
                continue
            canvas = getattr(pane, "canvas", None)
            if canvas is None:
                continue
            user = bool(getattr(canvas, "_user_view", False))
            ext = None
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                cur = canvas.extent()
                if cur is not None and not cur.isEmpty():
                    ext = QgsRectangle(cur)
            out.append((pane, user, ext))
        return out

    def _section_frame_extent(self, pane):
        """Canvas-mapped LONG/TRANS footprint at the *current* Stretch Z.

        Source of truth = filtered cloud (+ Profile corridor). Layer extents are
        only a last resort when there is no store (legacy QgsVector path).
        """
        if pane is None:
            return None
        fit_ext = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if self._has_point_store():
                fit_ext = self._cloud_fit_extent_for_pane(pane)
        if fit_ext is None or fit_ext.isEmpty():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                fit_ext = L.padded_data_extent(self._pane_fit_layers(pane) or [])
        if fit_ext is None or fit_ext.isEmpty():
            return None
        snapped = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            snapped = self._snap_pane_extent(pane, fit_ext, pad_z=True)
        use = snapped if snapped is not None and not snapped.isEmpty() else fit_ext
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            mapped = pane._fit_extent_for_canvas(use)
            if mapped is not None and not mapped.isEmpty():
                return QgsRectangle(mapped)
        return QgsRectangle(use)

    def _restore_section_user_view(self, pane, user, ext, ratio):
        """Keep a section zoom after Stretch Z; refresh ``_data_ext`` footprint."""
        if pane is None:
            return False
        canvas = getattr(pane, "canvas", None)
        if canvas is None:
            return False
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            mapped = self._section_frame_extent(pane)
            if mapped is not None and not mapped.isEmpty():
                canvas._data_ext = QgsRectangle(mapped)
        if not user or ext is None:
            return False
        scaled = self._scale_section_map_rect(ext, ratio)
        if scaled is None or scaled.isEmpty():
            return False
        blocked = False
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            canvas.blockSignals(True)
            blocked = True
        try:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                canvas.setExtent(QgsRectangle(scaled))
        finally:
            if blocked:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    canvas.blockSignals(False)
        canvas._user_view = True
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            ov = getattr(pane, "overlay", None)
            if ov is not None:
                ov.update()
            canvas.refresh()
        return True

    def _bake_section_geometries(self, z_s, prof):
        """Write LONG/TRANS geometries once at ``z_s`` (Bake phase).

        Returns True when Profile corridor markers were written here so LOD must
        not refill them in the same pass.
        """
        profile_baked = False
        engaged = bool(getattr(self, "_profile_engaged", False))
        if engaged and prof is None:
            for lyr in (
                getattr(self, "long_layer", None),
                getattr(self, "trans_layer", None),
                getattr(self, "long_line_layer", None),
                getattr(self, "trans_line_layer", None),
                getattr(self, "long_refit_layer", None),
                getattr(self, "trans_refit_layer", None),
                getattr(self, "long_structure_layer", None),
                getattr(self, "trans_structure_layer", None),
                getattr(self, "long_size_layer", None),
                getattr(self, "trans_size_layer", None),
            ):
                L.clear_section(lyr)
            return False
        if self._has_point_store():
            cloud = getattr(self, "_point_cloud", None)
            mask = getattr(self, "_cloud_mask", None)
            if cloud is None or mask is None:
                return False
            gfield = self.group_field or "group"
            if engaged and prof is not None:
                for mode, lyr in (
                    ("long", getattr(self, "long_layer", None)),
                    ("trans", getattr(self, "trans_layer", None)),
                ):
                    if lyr is None:
                        continue
                    idxs = cloud.corridor_indices(
                        mask,
                        prof.get("frame"),
                        prof.get("wide_m"),
                        max_points=self._display_point_cap(),
                    )
                    PC.fill_section_layer_profile(
                        lyr,
                        cloud,
                        idxs,
                        mode,
                        z_stretch=z_s,
                        profile=prof,
                        group_field=gfield,
                    )
                    self._style_cloud_marker_layer(lyr)
                profile_baked = True
            elif PC.wants_far_raster(
                cloud.visible_count(mask), self._display_point_cap()
            ):
                # Site Far: count rasters bake Stretch; Near markers wait for LOD.
                self._rebuild_cloud_aggregates(z_stretch=z_s)
            return profile_baked
        # Legacy QgsVector source: rebuild section layers in place.
        L.rebuild_section(
            self.source, self.long_layer, "long", z_stretch=z_s, profile=prof
        )
        L.rebuild_section(
            self.source, self.trans_layer, "trans", z_stretch=z_s, profile=prof
        )
        return False

    def _frame_section_panes_after_stretch(self, saved_views, ratio):
        """Frame phase: restore user Z-zoom or Fit from cloud footprint."""
        kept = set()
        for pane, user, ext in saved_views:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pane.show_layer(
                    self._pane_layers(pane),
                    adaptive=False,
                    fit_from=None,
                )
                if self._restore_section_user_view(pane, user, ext, ratio):
                    kept.add(id(pane))
        for pane in (self.longp, self.transp):
            if pane is None or id(pane) in kept:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pane.show_layer(
                    self._pane_layers(pane),
                    adaptive=False,
                    fit_from=None,
                )
                mapped = self._section_frame_extent(pane)
                canvas = getattr(pane, "canvas", None)
                if mapped is not None and canvas is not None:
                    canvas.fit_data_extent(mapped)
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
            if win is None:
                continue
            pane = getattr(win, "pane", None)
            if getattr(pane, "v_axis", None) != "z":
                continue
            if id(pane) in kept:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._sync_cloud_zoom_window(
                        win, preserve_extent=True, force_far=False
                    )
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                win._fit()

    def _run_section_stretch_pipeline(self, reason=""):
        """Single Stretch Z contract: Capture → Bake → Companions → Frame → LOD.

        ``reason`` is for debugging only (toggle / factor / timer / autostretch).
        Nested calls while density rebuild pumps events set pending and coalesce.
        Zoomed Near views keep pan/zoom; only the Z map axis is rescaled.
        """
        _ = reason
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
            # --- Capture ---
            old_zs = float(getattr(self, "_z_stretch_applied", 1.0) or 1.0)
            z_s = float(self._z_stretch())
            ratio = (z_s / old_zs) if old_zs > 1e-12 else 1.0
            saved_views = self._capture_section_user_views()
            prof = self._profile_spec()

            # --- Bake (one geometry write at z_s) ---
            profile_baked = self._bake_section_geometries(z_s, prof)

            # --- Companions ---
            if not (getattr(self, "_profile_engaged", False) and prof is None):
                self._rebuild_vector_layers(refresh=False)
            if self.source is not None and not self._is_lean_source():
                L.copy_renderer(self.source, self.long_layer)
                L.copy_renderer(self.source, self.trans_layer)
            else:
                self._style_cloud_marker_layer(self.long_layer)
                self._style_cloud_marker_layer(self.trans_layer)
            self._rebuild_refit_layers(refresh=False)
            self._rebuild_structure_layers(refresh=False)
            if self._size_mode_on():
                self._rebuild_size_layers(refresh=False)
            self._sync_z_stretch_overlays()
            self._clear_cross_hover()
            dens = getattr(self, "_density_timer", None)
            if dens is not None:
                dens.stop()
            if self.density_on:
                self._rebuild_density(refresh=False)

            # --- Axes before Frame (Local U/V must not be snapped as Plan X/Y) ---
            if getattr(self, "_profile_engaged", False):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._sync_profile_section_axes()

            # --- Frame (cloud footprint / restore zoom — never stale layer Z) ---
            self._frame_section_panes_after_stretch(saved_views, ratio)

            # --- LOD finalize (skip Profile refill when Bake already wrote it) ---
            if self._has_point_store():
                self._refresh_cloud_lod_views(
                    refresh_canvas=True,
                    skip_profile_section_fill=bool(profile_baked),
                )

            # --- Commit ---
            if getattr(self, "_profile_engaged", False):
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._apply_profile_visuals()
            self._z_stretch_applied = z_s
            if abs(self._z_stretch() - z_s) > 1e-9:
                self._z_stretch_pending = True
        finally:
            self._z_stretch_busy = False
            if getattr(self, "_z_stretch_pending", False):
                self._z_stretch_pending = False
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
        self._run_section_stretch_pipeline("toggle")

    def _on_profile_projection_toggled(self, on):
        """Resources → Projection: On = Local U/V, Off = Hybrid site X/Y."""
        self._profile_projection = (
            P.PROJECTION_LOCAL if on else P.PROJECTION_HYBRID
        )
        if not getattr(self, "_profile_engaged", False):
            self._touch_state()
            return
        # Drop pan/zoom so Fit uses the new H space (Hybrid metres ≠ Local U/V).
        for pane in (
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            canvas = getattr(pane, "canvas", None) if pane is not None else None
            if canvas is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    canvas._user_view = False
        for key, win in list(getattr(self, "_zoom_windows", {}).items()):
            pane = getattr(win, "pane", None)
            if getattr(pane, "v_axis", None) != "z":
                continue
            zc = getattr(pane, "canvas", None)
            if zc is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    zc._user_view = False
        self._profile_refit_pending = True
        self._profile_autostretch_key = None
        self._touch_state()
        # Axes before Bake/Fit — otherwise Local V (±Wide/2) is snapped to ±1 m.
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._sync_profile_section_axes()
        self._run_section_stretch_pipeline("projection")
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._apply_profile_visuals(sections=True)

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
            "QTableWidget#arsysFindTable {{"
            "  background:{btn}; color:{ink};"
            "  alternate-background-color:{panel};"
            "  border:1px solid {btn_border};"
            "  selection-background-color:{accent}; selection-color:#fff8ee;"
            "  font-size:11px;"
            "}}"
            "QTableWidget#arsysFindTable::item {{"
            "  padding:2px 5px; color:{ink};"
            "}}"
            "QTableWidget#arsysFindTable::item:selected {{"
            "  background:{accent}; color:#fff8ee;"
            "}}"
            "QHeaderView::section {{"
            "  background:{panel}; color:{ink};"
            "  border:none; border-right:1px solid {btn_border};"
            "  border-bottom:1px solid {btn_border};"
            "  padding:3px 5px; font-size:10px; font-weight:600;"
            "}}".format(**t)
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
                    vp.setStyleSheet(
                        "background:{btn}; color:{ink};".format(**t)
                    )
            scroll.setStyleSheet(
                "QScrollArea#arsysFindDetailScroll {{"
                "  background:{btn}; border:none;"
                "}}".format(**t)
            )
        if lab is None:
            return
        lab.setPalette(pal)
        lab.setAutoFillBackground(True)
        lab.setStyleSheet(
            "QLabel#arsysFindDetail {{"
            "  background:{btn}; color:{ink};"
            "  border:1px solid {btn_border};"
            "  border-radius:6px; padding:6px 8px; font-size:11px;"
            "}}".format(**t)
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
            if v is None or _is_qgis_null(v):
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
        cloud = getattr(self, "_point_cloud", None)
        if (
            self._has_point_store()
            and cloud is not None
            and getattr(cloud, "find_cols", None)
        ):
            names = list(cloud.find_cols.keys())
        if not names and self.source is not None:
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
        if self._has_point_store():
            hits = self._run_find_cloud(tokens, match_or, limit=PC.FIND_MAX_HITS)
        else:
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
                raw = (attrs or {}).get(key)
                cell_payload = payload if col == 0 else None
                tbl.setItem(
                    row, col, _make_find_table_item(raw, payload=cell_payload)
                )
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
        cap = PC.FIND_MAX_HITS if self._has_point_store() else 500
        more = "+" if n >= cap else ""
        plural = "" if n == 1 else "es"
        self._set_find_status(
            f"{n}{more} match{plural} ({mode}). Columns = field names."
        )
        self._sync_find_view_table_button()
        self._refresh_find_results_window()

    def _run_find_cloud(self, tokens, match_or, limit=None):
        """Find on cloud search index (filtered mask), capped at ``limit``."""
        cloud = getattr(self, "_point_cloud", None)
        mask = getattr(self, "_cloud_mask", None)
        if cloud is None:
            return []
        if mask is None:
            try:
                import numpy as np

                mask = np.ones(cloud.n, dtype=bool)
            except ImportError:
                return []
        lim = int(limit or PC.FIND_MAX_HITS)
        idxs = cloud.find_matches(mask, tokens, match_or=match_or, limit=lim)
        hits = []
        for i in idxs:
            i = int(i)
            attrs = self._attrs_for_cloud_index(i)
            xyz = (float(cloud.x[i]), float(cloud.y[i]), float(cloud.z[i]))
            fid = int(cloud.fids[i]) if cloud.fids is not None else i
            hits.append((fid, attrs, xyz))
        return hits

    def _attrs_for_cloud_index(self, index):
        """Attributes for a cloud row (indexed cols, then optional backend enrich)."""
        cloud = getattr(self, "_point_cloud", None)
        if cloud is None:
            return {}
        gfield = self.group_field or "material"
        attrs = cloud.attrs_at(index, group_field=gfield)
        fid = int(cloud.fids[int(index)]) if cloud.fids is not None else int(index)
        backend = getattr(self, "_source_backend", None)
        src = None
        if backend is not None and backend.isValid() and int(backend.featureCount() or 0) > 0:
            src = backend
        elif (
            self.source is not None
            and self.source.isValid()
            and int(self.source.featureCount() or 0) > 0
        ):
            src = self.source
        if src is None:
            return attrs
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            feat = src.getFeature(fid)
            if feat is None or not feat.isValid():
                return attrs
            for field in src.fields():
                name = field.name()
                with suppress(
                    AttributeError, RuntimeError, TypeError, ValueError, KeyError
                ):
                    attrs[name] = feat.attribute(name)
            attrs["p1x"] = float(cloud.x[int(index)])
            attrs["p1y"] = float(cloud.y[int(index)])
            attrs["p1z"] = float(cloud.z[int(index)])
        return attrs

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
        # Ring + fiche only — never pan/zoom (Flip + ensure_view destroyed frames).
        self._select_find_hit(fid, xyz, attrs, ensure_view=False)

    def _on_find_cell(self, row, _col):
        data = self._find_row_payload(row)
        if not data:
            return
        fid, xyz, attrs = data
        self._select_find_hit(fid, xyz, attrs, ensure_view=False)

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
            self._select_find_hit(fid, xyz, attrs, ensure_view=False)

    def _show_find_tab(self):
        tabs = getattr(self, "opt_tabs", None)
        if tabs is None:
            return
        for i in range(tabs.count()):
            if self._opt_tab_id(i) == "find":
                tabs.setCurrentIndex(i)
                return

    def _select_find_hit(self, fid, xyz, attrs, show_tab=False, ensure_view=False):
        """Select a Find hit: fiche + ring. Pan only if ``ensure_view`` (canvas click).

        Default ``ensure_view=False`` — list/table must not move panes (Flip CRS).
        """
        self._selected_fid = fid
        self._selected_xyz = xyz
        self._selected_attrs = attrs
        self._reveal_find_hit(attrs, xyz)
        self._fill_find_detail(attrs)
        self._apply_selection_marks(xyz)
        if ensure_view:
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
        # Draw → None (or Density quiet): no ghost point picks.
        if self._effective_draw_mode() == "none":
            return
        map_xy = self._pane_map_xy(pane, px, py)
        if map_xy is None:
            return
        # Cloud far: click a count cell → zoom toward near / list candidates.
        if (
            self._has_point_store()
            and self._cloud_pane_is_far(pane)
            and self._cloud_far_click(pane, map_xy[0], map_xy[1])
        ):
            return
        hit = self._hit_source_feature(pane, map_xy[0], map_xy[1])
        if hit is None:
            return
        x, y, z, fid, attrs = hit[0], hit[1], hit[2], hit[3], hit[4]
        self._select_find_hit(
            fid, (x, y, z), attrs, show_tab=True, ensure_view=True
        )

    def _cloud_pane_is_far(self, pane):
        """True when this pane (or its Zoom role) is in count-raster far mode."""
        if not self._has_point_store():
            return False
        key, _pts = self._pane_key_and_points(pane)
        # Profile LONG/TRANS never use the site count raster.
        if (
            key in ("long", "trans")
            and getattr(self, "_profile_engaged", False)
        ):
            return False
        # Zoom windows keep their own near flag.
        for win in (getattr(self, "_zoom_windows", None) or {}).values():
            if win is not None and getattr(win, "pane", None) is pane:
                if hasattr(win, "_cloud_near"):
                    return not bool(win._cloud_near)
                break
        if key is None:
            return False
        near_map = getattr(self, "_cloud_near", None) or {}
        return not bool(near_map.get(key, False))

    def _cloud_far_click(self, pane, map_x, map_y):
        """Far count-raster click → open one point's fiche (no zoom, no list).

        Picks a random point inside the clicked count cell and shows its Find
        detail card. Does not change the view extent or run a Find query.
        """
        cloud = getattr(self, "_point_cloud", None)
        mask = getattr(self, "_cloud_mask", None)
        if cloud is None or mask is None:
            return False
        key, _pts = self._pane_key_and_points(pane)
        # Profile LONG/TRANS never use the site count raster.
        if (
            key in ("long", "trans")
            and getattr(self, "_profile_engaged", False)
        ):
            return False
        mode = key if key in ("plan", "long", "trans") else "plan"
        z_s = self._z_stretch()
        zs = 1.0 if mode == "plan" else z_s
        win = cloud.cell_window_at(
            mask, map_x, map_y, mode=mode, z_stretch=zs
        )
        if win is None:
            return False
        h0, h1, v0, v1 = win
        idxs = cloud.indices_in_rect(
            mask, h0, h1, v0, v1, mode=mode, z_stretch=zs
        )
        if idxs is None or len(idxs) < 1:
            return False
        # One representative point from the cell (random among hits).
        try:
            i = int(secrets.choice(list(idxs)))
        except (TypeError, ValueError, IndexError):
            i = int(idxs[0])
        fid = int(cloud.fids[i]) if cloud.fids is not None else i
        attrs = self._attrs_for_cloud_index(i)
        xyz = (float(cloud.x[i]), float(cloud.y[i]), float(cloud.z[i]))
        self._select_find_hit(
            fid, xyz, attrs, show_tab=True, ensure_view=False
        )
        return True

    def _populate_find_hits(self, hits, status=""):
        """Fill the Find table from ``(fid, attrs, xyz)`` rows."""
        tbl = getattr(self, "tbl_find", None)
        if tbl is None:
            return
        cols = self._find_list_columns()
        tbl.blockSignals(True)
        tbl.setRowCount(0)
        tbl.setColumnCount(len(cols))
        tbl.setHorizontalHeaderLabels(cols)
        select_row = -1
        for row, (fid, attrs, xyz) in enumerate(hits):
            tbl.insertRow(row)
            payload = (fid, xyz, attrs)
            for col, key in enumerate(cols):
                raw = (attrs or {}).get(key)
                cell_payload = payload if col == 0 else None
                tbl.setItem(
                    row, col, _make_find_table_item(raw, payload=cell_payload)
                )
            if self._selected_fid == fid:
                select_row = row
        tbl.blockSignals(False)
        if select_row >= 0:
            tbl.selectRow(select_row)
        if status:
            self._set_find_status(status)
        self._sync_find_view_table_button()
        self._refresh_find_results_window()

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
            key_html = _point_info_escape(key)
            val_html = _point_info_escape(
                _point_info_cell_text((attrs or {}).get(key))
            )
            return (
                f'<td style="color:{muted};padding:1px 4px 1px 0;text-align:left;'
                f'vertical-align:top;white-space:nowrap;">{key_html}</td>'
                f'<td style="color:{ink};padding:1px 8px 1px 0;'
                "vertical-align:top;font-family:monospace;"
                f'word-wrap:break-word;overflow-wrap:anywhere;">{val_html}</td>'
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
            rows.append(f"<tr>{left}{right}</tr>")
        body = "".join(rows)
        lab.setText(
            f'<table width="100%" cellspacing="0" cellpadding="0" '
            f'style="table-layout:fixed;width:100%;border-collapse:collapse;'
            f'background:transparent;color:{ink};font-size:11px;line-height:1.25;">'
            "<colgroup>"
            '<col style="width:22%"><col style="width:28%">'
            '<col style="width:22%"><col style="width:28%">'
            "</colgroup>"
            f"{body}</table>"
        )
        lab.show()
        if scroll is not None:
            scroll.show()

    def _clear_find_selection(self, keep_query=True):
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
        self._sync_find_view_table_button()
        self._refresh_find_results_window()

    def _collect_find_hit_rows(self):
        """Current Find list as ``(fid, xyz, attrs)`` (full attrs when available)."""
        tbl = getattr(self, "tbl_find", None)
        if tbl is None:
            return []
        rows = []
        for r in range(tbl.rowCount()):
            data = self._find_row_payload(r)
            if not data:
                continue
            fid, xyz, attrs = data
            # Refresh attrs so the holistic table has the full schema.
            enriched = attrs or {}
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                cloud = getattr(self, "_point_cloud", None)
                if self._has_point_store() and cloud is not None and cloud.fids is not None:
                    try:
                        import numpy as np

                        idxs = np.flatnonzero(cloud.fids == int(fid))
                        if idxs.size:
                            enriched = self._attrs_for_cloud_index(int(idxs[0])) or enriched
                    except (ImportError, TypeError, ValueError):
                        pass
                elif self.source is not None:
                    feat = self.source.getFeature(int(fid))
                    if feat is not None and feat.isValid():
                        got = self._feature_attrs(feat)
                        if isinstance(got, tuple):
                            enriched = got[0] or enriched
            rows.append((fid, xyz, enriched))
        return rows

    def _find_results_columns(self, rows):
        """All field names for the Find results window (schema order)."""
        sample = None
        for _fid, _xyz, attrs in rows or ():
            if attrs:
                sample = attrs
                break
        names = self._loaded_field_names(sample)
        if not names and sample:
            names = list(sample.keys())
        # Prefer geometry P1 first when present.
        xyz = [h for h in ("p1x", "p1y", "p1z") if h in names]
        return xyz + [h for h in names if h not in xyz]

    def _sync_find_view_table_button(self):
        btn = getattr(self, "btn_find_view_table", None)
        tbl = getattr(self, "tbl_find", None)
        if btn is None:
            return
        n = int(tbl.rowCount()) if tbl is not None else 0
        on = n > 0
        btn.setEnabled(on)
        if on:
            btn.show()
        else:
            btn.hide()

    def _open_find_results_table(self):
        """Open / raise the full-column Find results window."""
        rows = self._collect_find_hit_rows()
        if not rows:
            self.notify(
                t("ui.find_table_empty"),
                level="info",
                title=t("title.find"),
            )
            return
        win = getattr(self, "_find_table_window", None)
        if win is None:
            win = FindResultsWindow(self, parent=self)
            self._find_table_window = win
        cols = self._find_results_columns(rows)
        win.apply_theme()
        win.load_hits(cols, rows)
        win.setWindowTitle(
            f"{t('title.find_table')} · {len(rows)}"
        )
        win.show()
        win.raise_()
        win.activateWindow()

    def _refresh_find_results_window(self):
        """Keep an open Find results window in sync with the hit list."""
        win = getattr(self, "_find_table_window", None)
        if win is None or not win.isVisible():
            return
        rows = self._collect_find_hit_rows()
        if not rows:
            win.hide()
            return
        win.apply_theme()
        win.load_hits(self._find_results_columns(rows), rows)
        win.setWindowTitle(f"{t('title.find_table')} · {len(rows)}")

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

    def _arm_selection_mark_ttl(self):
        """Restart the Find-ring auto-clear countdown."""
        timer = getattr(self, "_selection_mark_timer", None)
        if timer is None:
            return
        ms = int(getattr(self, "_selection_mark_ttl_ms", 15_000) or 15_000)
        timer.stop()
        if ms > 0:
            timer.start(ms)

    def _stop_selection_mark_ttl(self):
        timer = getattr(self, "_selection_mark_timer", None)
        if timer is not None:
            timer.stop()

    def _on_selection_mark_timeout(self):
        """TTL elapsed — drop the green ring; keep Find fiche/selection identity."""
        # Drop xyz used only to paint/re-paint the ring (Zoom reopen, etc.).
        self._selected_xyz = None
        self._apply_selection_marks(None)

    def _apply_selection_marks(self, xyz):
        if xyz is None:
            self._stop_selection_mark_ttl()
        else:
            self._arm_selection_mark_ttl()
        for pane in self._iter_plot_panes():
            ov = getattr(pane, "overlay", None)
            if ov is None:
                continue
            # Keep overlay Flip flags in sync so the ring uses map metres.
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pane._sync_overlay_flip()
            if xyz is None:
                ov.set_selection_mark(None, None)
                continue
            # Data metres — paint converts Flip (same contract as cross-hover).
            mxy = self._pane_data_xy_for_xyz(pane, xyz)
            if mxy is None:
                ov.set_selection_mark(None, None)
            else:
                ov.set_selection_mark(mxy[0], mxy[1])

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
        """Pan each main pane if the hit lies outside the current frame.

        Uses **canvas/map** metres (projection + Flip). Panning with raw site
        metres against a Flip CRS extent yanked Plan/LONG/TRANS off-frame.

        Only **translates** the existing map extent (same size and scale).
        """
        if xyz is None:
            return
        for pane in (
            getattr(self, "plan", None),
            getattr(self, "longp", None),
            getattr(self, "transp", None),
        ):
            if pane is None or getattr(pane, "canvas", None) is None:
                continue
            mxy = self._pane_canvas_xy_for_xyz(pane, xyz)
            if mxy is None:
                continue
            canvas = pane.canvas
            ext = canvas.extent()
            if ext is None or ext.isEmpty():
                continue
            mx, my = float(mxy[0]), float(mxy[1])
            # Margin ~8% of the current view.
            pad_x = max(ext.width() * 0.08, 0.05)
            pad_y = max(ext.height() * 0.08, 0.05)
            if (
                ext.xMinimum() + pad_x <= mx <= ext.xMaximum() - pad_x
                and ext.yMinimum() + pad_y <= my <= ext.yMaximum() - pad_y
            ):
                continue
            cx = 0.5 * (float(ext.xMinimum()) + float(ext.xMaximum()))
            cy = 0.5 * (float(ext.yMinimum()) + float(ext.yMaximum()))
            dx = mx - cx
            dy = my - cy
            if abs(dx) < 1e-12 and abs(dy) < 1e-12:
                continue
            # Preserve the exact current footprint; only shift its origin.
            canvas._fitting = True
            try:
                canvas.setExtent(
                    QgsRectangle(
                        float(ext.xMinimum()) + dx,
                        float(ext.yMinimum()) + dy,
                        float(ext.xMaximum()) + dx,
                        float(ext.yMaximum()) + dy,
                    )
                )
                canvas.refresh()
            finally:
                canvas._fitting = False
            canvas._user_view = True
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
            self.notify(t("recalculate.need_data"), level="warning", title=t("title.recalculate"))
            return
        cloud = getattr(self, "_point_cloud", None)
        if self._is_lean_source() and cloud is not None and cloud.has_axes():
            # Lean shell has no features — rewrite store G_* from P2→P3.
            import math

            import numpy as np

            from . import vector_angles as VA

            n = cloud.n
            g_or = np.full(n, np.nan, dtype=np.float64)
            g_pe = np.full(n, np.nan, dtype=np.float64)
            updated = skipped = 0
            for i in range(n):
                p1, p2, p3 = L._store_pts_at(cloud, i)
                raw = L.vector_axis_raw_pts(p1, p2, p3)
                if raw is None:
                    skipped += 1
                    continue
                angles = VA.compute_angles(raw[0], raw[1])
                if not angles:
                    skipped += 1
                    continue
                o = angles.get("orientacio")
                p = angles.get("inclinacio")
                if o is not None and math.isfinite(float(o)):
                    g_or[i] = float(o)
                if p is not None and math.isfinite(float(p)):
                    g_pe[i] = abs(float(p))
                updated += 1
            cloud.set_angle_arrays(g_or, g_pe)
            self._hover_attrs = None
            self._selected_attrs = None
            if self._size_mode_on():
                self._rebuild_size_layers(refresh=False)
            self._rebuild_vector_layers(refresh=True)
            self._refresh_open_3d()
            msg = t("recalculate.done", n=updated)
            if skipped:
                msg += t("recalculate.skipped", n=skipped)
            self.notify(msg, level="success", title=t("title.recalculate"))
            return
        try:
            updated, skipped = L.fill_vector_angles(layer, force=True)
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            self.notify(str(exc), level="error", title=t("title.recalculate"))
            return
        # Drop cached hover/selection attrs so Point info shows new G_* values.
        self._hover_attrs = None
        self._selected_attrs = None
        # Keep store angles in sync when present.
        if cloud is not None and cloud.has_axes():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError, MemoryError):
                self._point_cloud = self._reindex_point_store(layer)
                self._apply_filters_now()
        msg = t("recalculate.done", n=updated)
        if skipped:
            msg += t("recalculate.skipped", n=skipped)
        self.notify(msg, level="success", title=t("title.recalculate"))

    def _sync_resources_tool_row(self):
        """Keep Stretch Z / Projection / Measure / Cross-view / Orientation / To QGIS same outer height."""
        boxes = [
            getattr(self, "_res_stretch_box", None),
            getattr(self, "_res_profile_proj_box", None),
            getattr(self, "_res_measure_box", None),
            getattr(self, "_res_cross_box", None),
            getattr(self, "_res_angles_box", None),
            getattr(self, "_res_qgis_box", None),
        ]
        boxes = [b for b in boxes if b is not None and b.isVisible()]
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
            return f"{v:.2f}"
        except (TypeError, ValueError):
            return "--"

    @classmethod
    def _fmt_qgis_xyz(cls, x, y, z):
        """Bare X Y Z values (Zoom bar / legacy): ``23.67  --  -378.47``."""
        return (
            f"{cls._fmt_coord_value(x)}  "
            f"{cls._fmt_coord_value(y)}  "
            f"{cls._fmt_coord_value(z)}"
        )

    @classmethod
    def _fmt_resources_position(cls, x, y, z):
        """Resources footer: ``Position: xxx / yyy / zzz``."""
        return t(
            "ui.position_fmt",
            x=cls._fmt_coord_value(x),
            y=cls._fmt_coord_value(y),
            z=cls._fmt_coord_value(z),
        )

    def _fmt_zoom_coords(self, pane, x, y, z):
        """Zoom bar: ``Coordinates:`` + X Y Z values, no letters."""
        if x is None and y is None and z is None:
            return t("ui.coordinates_empty")
        return t("ui.coordinates_fmt", xyz=self._fmt_qgis_xyz(x, y, z))

    def _style_coord_labels(self):
        theme = UI_THEME
        muted = theme.get("muted") or theme.get("ink", "#8a8178")
        css = (
            f"color:{muted}; font-family:monospace; font-size:9px;"
            " background:transparent; border:none;"
        )
        lab = getattr(self, "lbl_coords_res", None)
        if lab is not None:
            lab.setStyleSheet(css)

    def _set_resources_coords(self, x, y, z):
        lab = getattr(self, "lbl_coords_res", None)
        if lab is not None:
            lab.setText(self._fmt_resources_position(x, y, z))

    def _clear_resources_coords(self):
        lab = getattr(self, "lbl_coords_res", None)
        if lab is not None:
            lab.setText(t("ui.position_empty"))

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
        # Colours only — same font/padding as resources_btn_css (no geometry jump).
        if bright:
            btn.setStyleSheet(
                "QPushButton { background:#d97726; color:#1c1916;"
                "  border:1px solid #f0a050; border-radius:4px;"
                "  font-size:9px; padding:1px 3px; }" + TOOLTIP_CSS
            )
        else:
            btn.setStyleSheet(
                "QPushButton { background:#5a3a18; color:#fff5e6;"
                "  border:1px solid #d97726; border-radius:4px;"
                "  font-size:9px; padding:1px 3px; }" + TOOLTIP_CSS
            )

    def _restore_measure_btn_style(self):
        btn = getattr(self, "btn_measure", None)
        if btn is None:
            return
        btn.setStyleSheet(resources_btn_css())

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
        cloud = getattr(self, "_point_cloud", None)
        if self._has_point_store() and cloud is not None:
            gfield = self.group_field or "material"
            store_names = []
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                store_names = list(cloud.attr_field_names(group_field=gfield) or [])
            if not store_names and getattr(cloud, "find_cols", None):
                store_names = list(cloud.find_cols.keys())
            for key in store_names:
                if key not in names:
                    names.append(key)
        if not names and attrs:
            names = [k for k in attrs if k not in ("p1x", "p1y", "p1z")]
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
        if kind == "refit":
            card.apply_theme("refit")
        elif kind == "structure":
            card.apply_theme("structure")
        else:
            card.apply_theme("point")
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
        if kind == "structure":
            if self.point_info_large:
                card.set_refit_summary(
                    attrs.get("name"),
                    attrs.get("n"),
                    attrs.get("points_text") or "",
                )
            else:
                order = ("id", "name", "kind", "n", "x", "y", "z")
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
        global_pt = ov.mapToGlobal(QPoint(round(px), round(py)))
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
        """Pixel → data coordinates on the pane (unflips axis Flip H/V)."""
        canvas = getattr(pane, "canvas", None)
        if canvas is None:
            return None
        xform = canvas.getCoordinateTransform()
        if xform is None:
            return None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            pt = xform.toMapCoordinates(round(px), round(py))
            mx, my = float(pt.x()), float(pt.y())
            if hasattr(pane, "map_to_data_xy"):
                return pane.map_to_data_xy(mx, my)
            return mx, my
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
        """``'plan' | 'long' | 'trans'`` for main panes and Zoom clones.

        Prefer stable ``pane_role`` (Profile may temporarily set LONG ``h_axis``
        to Y — do not reclassify that pane as TRANS).
        """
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
        # Only treat as TRANS when role is missing and axes are the site default.
        if v == "z" and h == "y" and role != "long":
            return "trans"
        if v == "z":
            return "long"
        return None

    def _effective_draw_mode(self):
        """Global Draw, or None while Density quiet (symbols hidden)."""
        if getattr(self, "_density_quiet", False) and (
            getattr(self, "_view_mode", None) == "density"
            or getattr(self, "density_on", False)
        ):
            return "none"
        return getattr(self, "display_mode", "points") or "points"

    def _points_drawn(self):
        """True when excavation point symbols are visible (not Draw → None/Vectors)."""
        return self._effective_draw_mode() in ("points", "both")

    def _hit_source_feature(self, pane, map_x, map_y):
        """Nearest filtered source point: ``(x, y, z, fid, attrs, d2)`` or None."""
        # Hidden points must not produce ghost hits (Draw → None / Vectors-only).
        if not self._points_drawn():
            return None
        key = self._pane_view_key(pane)
        if key is None:
            return None
        if self._has_point_store():
            return self._hit_cloud_feature(pane, map_x, map_y, key)
        src = self.source
        if src is None or src.featureCount() < 1:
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
                # Same projection as rebuild_section (hybrid plan-axis or local U/V).
                if not P.in_corridor(x, y, prof["frame"], prof["wide_m"]):
                    continue
                h = P.section_h(
                    key,
                    x,
                    y,
                    prof["frame"],
                    projection=prof.get("projection"),
                )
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

    def _hit_cloud_feature(self, pane, map_x, map_y, key):
        """Cloud-mode nearest hit using NumPy arrays (+ profile corridor when on)."""
        cloud = getattr(self, "_point_cloud", None)
        mask = getattr(self, "_cloud_mask", None)
        if cloud is None or mask is None or cloud.n < 1:
            return None
        stretch = self._z_stretch() if key in ("long", "trans") else 1.0
        tol = self._hover_tol_map(pane)
        if tol is None or tol <= 0:
            tol = 1.0
        prof = self._profile_spec()
        # Profile sections: corridor indices + hybrid/local projection.
        if prof is not None and key in ("long", "trans"):
            idxs = cloud.corridor_indices(
                mask,
                prof.get("frame"),
                prof.get("wide_m"),
                max_points=self._display_point_cap() * 4,
            )
            best = None
            best_d2 = tol * tol
            for i in idxs:
                i = int(i)
                x = float(cloud.x[i])
                y = float(cloud.y[i])
                z = float(cloud.z[i])
                if not P.in_corridor(x, y, prof["frame"], prof["wide_m"]):
                    continue
                h = P.section_h(
                    key,
                    x,
                    y,
                    prof["frame"],
                    projection=prof.get("projection"),
                )
                if h is None:
                    continue
                d2 = (h - map_x) ** 2 + (z * stretch - map_y) ** 2
                if d2 <= best_d2:
                    best_d2 = d2
                    fid = int(cloud.fids[i]) if cloud.fids is not None else i
                    attrs = self._attrs_for_cloud_index(i)
                    best = (x, y, z, fid, attrs, d2)
            return best
        mode = key if key in ("plan", "long", "trans") else "plan"
        hit = cloud.nearest_hv(
            mask, map_x, map_y, mode=mode, z_stretch=stretch, tol=tol
        )
        if hit is None:
            return None
        i, d2 = hit
        x = float(cloud.x[i])
        y = float(cloud.y[i])
        z = float(cloud.z[i])
        fid = int(cloud.fids[i]) if cloud.fids is not None else i
        attrs = self._attrs_for_cloud_index(i)
        return (x, y, z, fid, attrs, d2)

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
                    h = P.section_h(
                        key,
                        x,
                        y,
                        prof["frame"],
                        projection=prof.get("projection"),
                    )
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

    def _hit_structure_vertex(self, pane, map_x, map_y):
        """Nearest visible structure control vertex → ``(x,y,z,fid,attrs,d2)``."""
        if not self._structures_projected():
            return None
        records = getattr(self, "_structure_records", None) or []
        if not records:
            return None
        key = self._pane_view_key(pane)
        if key is None:
            return None
        vis = getattr(self, "_structure_visible", None)
        ranges = self._xyz_filter_ranges()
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
            if not ST.structure_in_xyz(rec, ranges):
                continue
            if (
                prof is not None
                and key in ("long", "trans")
                and not ST.structure_in_profile(rec, prof)
            ):
                continue
            name = rec.get("name") or str(rid)
            kind = rec.get("kind") or ST.KIND_LINE
            pts = list(rec.get("points") or [])
            for vi, pt in enumerate(pts):
                try:
                    x, y, z = float(pt[0]), float(pt[1]), float(pt[2])
                except (TypeError, ValueError, IndexError):
                    continue
                if prof is not None and key in ("long", "trans"):
                    h = P.section_h(
                        key,
                        x,
                        y,
                        prof["frame"],
                        projection=prof.get("projection"),
                    )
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
                    attrs = {
                        "id": rid,
                        "name": name,
                        "kind": kind,
                        "n": len(pts),
                        "x": x,
                        "y": y,
                        "z": z,
                        "points_text": rec.get("points_text") or "",
                    }
                    best = (x, y, z, ("structure", rid, vi), attrs, d2)
        return best

    def _pane_data_xy_for_xyz(self, pane, xyz):
        """Site (x,y,z) → **data** metres on this pane (before Flip).

        Plan: (x, y). LONG/TRANS: site X/Y × Z·stretch, or Profile hybrid /
        local projection when engaged.

        Overlay rings store this space and convert with ``_data_to_map_xy``
        at paint time. Canvas ``extent()`` / pan need ``_pane_canvas_xy_for_xyz``.
        """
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
        if prof is not None and key in ("long", "trans"):
            h = P.section_h(
                key,
                x,
                y,
                prof["frame"],
                projection=prof.get("projection"),
            )
            if h is None:
                return None
            return float(h), float(z) * stretch
        if key == "long":
            return float(x), float(z) * stretch
        if key == "trans":
            return float(y), float(z) * stretch
        return None

    def _hover_map_for_pane(self, pane, xyz):
        """Back-compat name — data-space pane projection (not Flip/canvas)."""
        return self._pane_data_xy_for_xyz(pane, xyz)

    def _pane_canvas_xy_for_xyz(self, pane, xyz):
        """Site (x,y,z) → **canvas/map** metres on this pane (projection + Flip).

        Single contract for pan / hit-in-view tests against ``canvas.extent()``.
        """
        dxy = self._pane_data_xy_for_xyz(pane, xyz)
        if dxy is None or pane is None:
            return None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            pane._sync_overlay_flip()
        if hasattr(pane, "data_to_map_xy"):
            return pane.data_to_map_xy(dxy[0], dxy[1])
        return float(dxy[0]), float(dxy[1])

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
            # Data metres — overlay paint applies Flip (``_data_to_map_xy``).
            mxy = self._pane_data_xy_for_xyz(other, xyz)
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
        if (
            self.source is None
            and not (getattr(self, "_refit_records", None) or [])
            and not (getattr(self, "_structure_records", None) or [])
        ):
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
        hit_st = self._hit_structure_vertex(pane, map_xy[0], map_xy[1])
        candidates = []
        if hit_pt is not None:
            candidates.append((hit_pt[5], hit_pt, "point"))
        if hit_rf is not None:
            candidates.append((hit_rf[5], hit_rf, "refit"))
        if hit_st is not None:
            candidates.append((hit_st[5], hit_st, "structure"))
        if not candidates:
            self._clear_cross_hover()
            return
        candidates.sort(key=lambda t: t[0])
        _d2, hit, kind = candidates[0]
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
        # Cloud near / Zoom use private LOD layers, not ``self.source``.
        self._restyle_cloud_display_layers()
        self.plan.canvas.refresh()
        self.longp.canvas.refresh()
        self.transp.canvas.refresh()
        self._refresh_zooms()

    def _on_point_size(self, value):
        self.point_size = max(0.0, min(10.0, int(value) / 100.0))
        self.lbl_size.setText(t("ui.mm_fmt", v=self.point_size))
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

    def _cloud_marker_layers(self):
        """Plan LOD + Zoom marker layers (sections use long/trans_layer)."""
        out = []
        lod = getattr(self, "_cloud_plan_layer", None)
        if lod is not None:
            out.append(lod)
        for win in (getattr(self, "_zoom_windows", None) or {}).values():
            marker = getattr(win, "_cloud_marker_layer", None) if win else None
            if marker is not None:
                out.append(marker)
        return out

    def _apply_point_sizes(self, for_paper=False):
        """Apply marker sizes: paper uses mm; screen uses mm→px at canvas DPI."""
        size_mm = max(0.0, float(self.point_size))
        width_mm = max(0.25, size_mm * 0.35)
        if for_paper:
            # Same paper mm on source, sections, and Plan/Zoom LOD layers.
            # Plan Near draws ``_cloud_plan_layer`` — leaving it in screen px
            # made Plan exports smaller than LONG/TRANS at the same Point size.
            L.apply_marker_size(self.source, size_mm, size_unit="mm")
            L.apply_marker_size(self.long_layer, size_mm, size_unit="mm")
            L.apply_marker_size(self.trans_layer, size_mm, size_unit="mm")
            for lyr in self._cloud_marker_layers():
                L.apply_marker_size(lyr, size_mm, size_unit="mm")
            L.apply_line_width(self.line_layer, width_mm)
            L.apply_line_width(self.long_line_layer, width_mm)
            L.apply_line_width(self.trans_line_layer, width_mm)
            return
        size_px = self._mm_to_screen_px(size_mm)
        L.apply_marker_size(self.source, size_px, size_unit="px")
        L.apply_marker_size(self.long_layer, size_px, size_unit="px")
        L.apply_marker_size(self.trans_layer, size_px, size_unit="px")
        for lyr in self._cloud_marker_layers():
            L.apply_marker_size(lyr, size_px, size_unit="px")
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
        self.lbl_arrow.setText(t("ui.mm_fmt", v=self.arrow_size))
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
            self.chk_dens_count_units,
            self.spn_dens_min,
            self.spn_dens_max,
            self.btn_dens_cut,
            self.spn_dens_levels,
            self.spn_dens_step,
            self.chk_dens_labels,
            self.sld_dens_width,
            self.sld_dens_op,
        )

    def _sync_density_show_buttons(self):
        """Show Heatmap/Isolines/Both: no checked chrome while Density grid On."""
        heat = getattr(self, "btn_dens_heat", None)
        iso = getattr(self, "btn_dens_iso", None)
        both = getattr(self, "btn_dens_both", None)
        group = getattr(self, "_dens_mode_group", None)
        if heat is None or iso is None or both is None:
            return
        grid_on = bool(
            getattr(self, "chk_dens_grid", None) and self.chk_dens_grid.isChecked()
        )
        mode = str(getattr(self, "density_mode", "both") or "both")
        target = {
            "heatmap": heat,
            "contours": iso,
            "both": both,
        }.get(mode, both)
        for btn in (heat, iso, both):
            btn.blockSignals(True)
        if group is not None:
            group.setExclusive(False)
        for btn in (heat, iso, both):
            btn.setChecked(False)
        if not grid_on:
            target.setChecked(True)
            if group is not None:
                group.setExclusive(True)
        for btn in (heat, iso, both):
            btn.blockSignals(False)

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
            self.chk_dens_count_units.setEnabled(True)
            self.spn_dens_step.setEnabled(True)
        self._sync_density_show_buttons()
        self._sync_auto_buttons()

    def _set_density_on(self, on, force_rebuild=False):
        """Back-compat shim → central ``_set_view_mode``."""
        _ = force_rebuild
        if on:
            self._set_view_mode("density", rebuild_density=True)
        elif getattr(self, "_view_mode", None) == "density":
            self._set_view_mode("idle")
        else:
            self._kde_off()
            self._refresh_canvases()
            self._refresh_open_3d()

    def _set_density_mode(self, mode):
        self.density_mode = mode
        # Show owns Plan KDE/isolines — turn Density grid off (option 2).
        self._deactivate_density_grid()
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

    def _density_suggest_extent(self):
        """Extent for Auto Radius/Cell — lean shell may be empty of features."""
        if self._has_point_store():
            cloud = self._point_cloud
            mask = getattr(self, "_cloud_mask", None)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                span = PC.data_hv_span(cloud, mask, mode="plan", z_stretch=1.0)
                if span is not None:
                    (h0, h1), (v0, v1) = span
                    return QgsRectangle(float(h0), float(v0), float(h1), float(v1))
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ext = cloud.extent()
                if ext:
                    return QgsRectangle(
                        float(ext["x"][0]),
                        float(ext["y"][0]),
                        float(ext["x"][1]),
                        float(ext["y"][1]),
                    )
        if self.source is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ext = self.source.extent()
                if ext is not None and not ext.isEmpty():
                    return QgsRectangle(ext)
        return None

    def _auto_density_params(self, rebuild=True):
        if self.source is None:
            return
        extent = self._density_suggest_extent()
        if extent is not None and not extent.isEmpty():
            # suggest_params only needs width/height of extent.
            class _Ext:
                def extent(self_inner):
                    return extent

            radius, pixel = D.suggest_params(_Ext())
        else:
            radius, pixel = D.suggest_params(self.source)
        # Auto aims for a smooth on-screen grid; manual Cell keeps the spin value.
        canvas = getattr(getattr(self, "plan", None), "canvas", None)
        if canvas is not None and extent is not None and not extent.isEmpty():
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
                extent,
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

    def _dens_count_units_on(self):
        return bool(
            getattr(self, "chk_dens_count_units", None)
            and self.chk_dens_count_units.isChecked()
        )

    def _domain_clip(self):
        """Active Min/Max in the UI domain (KDE or Count)."""
        return float(self.spn_dens_min.value()), float(self.spn_dens_max.value())

    def _configure_density_domain_spins(self):
        """Decimals / step size for Min, Max and Step in the active domain."""
        count_on = self._dens_count_units_on()
        mn_spn = getattr(self, "spn_dens_min", None)
        mx_spn = getattr(self, "spn_dens_max", None)
        step_spn = getattr(self, "spn_dens_step", None)
        if count_on:
            for spn in (mn_spn, mx_spn):
                if spn is None:
                    continue
                spn.setDecimals(0)
                spn.setSingleStep(1.0)
                spn.setRange(0.0, 1.0e9)
            if step_spn is not None:
                # May be fractional when Isolines > (Max − Min).
                step_spn.setDecimals(1)
                step_spn.setSingleStep(1.0)
                step_spn.setRange(0.1, 1.0e9)
            return
        dmax = 0.0
        limits = D.raster_limits(self._plan_density_raster())
        if limits is not None:
            dmax = float(limits["max"])
        if dmax > 0 and dmax < 200:
            ui_step = max(dmax / 200.0, 0.01)
        elif dmax > 0:
            ui_step = max(dmax / 200.0, 0.1)
        else:
            ui_step = 0.1
        for spn in (mn_spn, mx_spn):
            if spn is None:
                continue
            spn.setDecimals(2)
            spn.setSingleStep(ui_step)
            spn.setRange(0.0, 1.0e9)
        if step_spn is not None:
            step_spn.setDecimals(2)
            step_spn.setSingleStep(max(ui_step, 0.01))
            step_spn.setRange(0.001, 1.0e9)

    def _step_spin_busy(self):
        spn = getattr(self, "spn_dens_step", None)
        return bool(spn is not None and spn.hasFocus())

    def _sync_step_from_levels(self):
        """Step = (Max − Min) / Isolines in the active domain."""
        if getattr(self, "_dens_step_syncing", False):
            return
        if self._step_spin_busy():
            return
        spn = getattr(self, "spn_dens_step", None)
        levels = getattr(self, "spn_dens_levels", None)
        if spn is None or levels is None:
            return
        mn, mx = self._domain_clip()
        span = float(mx) - float(mn)
        n = D._class_count(levels.value())
        if span <= 0.0:
            return
        delta = span / float(n)
        self._dens_step_syncing = True
        spn.blockSignals(True)
        spn.setValue(float(delta))
        spn.blockSignals(False)
        self._dens_step_syncing = False

    def _sync_levels_from_step(self):
        """Set Isolines from the Step the user entered (keep that Step)."""
        if getattr(self, "_dens_step_syncing", False):
            return
        spn = getattr(self, "spn_dens_step", None)
        levels = getattr(self, "spn_dens_levels", None)
        if spn is None or levels is None:
            return
        mn, mx = self._domain_clip()
        span = float(mx) - float(mn)
        delta = float(spn.value())
        if span <= 0.0 or delta <= 0.0 or not math.isfinite(delta):
            return
        n_ideal = span / delta
        n = D._class_count(round(n_ideal))
        self._dens_step_syncing = True
        levels.blockSignals(True)
        levels.setValue(n)
        levels.blockSignals(False)
        # Rewrite Step only when Isolines was clamped to the allowed range.
        lo = float(D.ISOLINES_MIN) - 0.5
        hi = float(D.ISOLINES_MAX) + 0.5
        if n_ideal < lo or n_ideal > hi:
            spn.blockSignals(True)
            spn.setValue(span / float(n))
            spn.blockSignals(False)
        self._dens_step_syncing = False

    def _on_density_step(self, *_args):
        if getattr(self, "_dens_step_syncing", False):
            return
        self._sync_levels_from_step()
        self._touch_state()
        self._schedule_density_stretch()

    def _on_density_levels(self, *_args):
        if getattr(self, "_dens_step_syncing", False):
            return
        self._sync_step_from_levels()
        self._schedule_density_stretch()

    def _on_density_count_units(self, on):
        on = bool(on)
        if on:
            # Count units and Density grid are exclusive: Count owns the
            # Density surface, so close the Plan grid overlay first.
            self._deactivate_density_grid()
            cmb = getattr(self, "cmb_dens_grid_metric", None)
            if cmb is not None:
                idx = cmb.findData("count")
                if idx >= 0:
                    cmb.blockSignals(True)
                    cmb.setCurrentIndex(idx)
                    cmb.blockSignals(False)
        self._dens_stretch_user = False
        self._configure_density_domain_spins()
        self._touch_state()
        rst = self._first_density_raster()
        if rst is not None:
            self._sync_density_range(rst, reset=True)
        self._sync_density_grid_box()
        if self.density_on:
            self._apply_density_stretch()
            self._refresh_canvases()
            self._refresh_open_3d()

    def _compute_count_peak(self):
        """Max find Count on the Plan Density-grid cell size."""
        rst = self._plan_density_raster()
        if rst is None or not rst.isValid() or self.source is None:
            return None
        spn = getattr(self, "spn_dens_grid", None)
        cell = DG.clamp_cell_m(spn.value() if spn is not None else 0.5)
        cells = DG.aggregate_plan_grid(
            rst,
            cell,
            point_layer=self.source,
            metric="count",
        )
        if not cells:
            return None
        peak = max(int(c.get("count") or 0) for c in cells)
        return peak if peak > 0 else None

    def _count_to_kde_clip(self, count_min, count_max):
        """Map Count-domain Min/Max onto Plan KDE intensity for soft fill."""
        peak_c = float(getattr(self, "_dens_count_peak", 0.0) or 0.0)
        limits = D.raster_limits(self._plan_density_raster())
        if peak_c <= 0.0 or limits is None:
            return float(count_min), float(count_max)
        dmax = float(limits["max"])
        if dmax <= 0.0:
            return float(count_min), float(count_max)
        mn = max(0.0, float(count_min)) / peak_c * dmax
        mx = max(mn, float(count_max) / peak_c * dmax)
        mn = min(max(0.0, mn), dmax)
        mx = min(max(mn, mx), dmax)
        if mx <= mn:
            mx = dmax
        return mn, mx

    def _density_clip(self):
        """KDE-space clip for raster styling (maps Count domain when needed)."""
        mn, mx = self._domain_clip()
        if self._dens_count_units_on():
            return self._count_to_kde_clip(mn, mx)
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
        self._sync_step_from_levels()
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
        """Fit Min/Max spinboxes in the active domain (KDE or Count)."""
        if self._dens_count_units_on():
            self._sync_count_range(reset=reset)
            return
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
        apply_auto = reset or not self._dens_stretch_user
        self.spn_dens_min.blockSignals(True)
        self.spn_dens_max.blockSignals(True)
        self._configure_density_domain_spins()
        if apply_auto:
            self.spn_dens_min.setValue(float(limits["cut_low"]))
            # Soft Max: do not lock the ramp to a single local crest.
            soft = float(limits.get("cut_high", dmax) or dmax)
            if soft <= float(limits["cut_low"]):
                soft = dmax
            self.spn_dens_max.setValue(soft)
            self._dens_stretch_user = False
            self._sync_auto_buttons()
        self.spn_dens_min.blockSignals(False)
        self.spn_dens_max.blockSignals(False)
        self._sync_step_from_levels()
        self._set_clip_tooltips(dmax)

    def _sync_count_range(self, reset=False):
        """Auto Min/Max = 0 … peak find Count on the Density-grid cell size."""
        if self._clip_spins_busy() and not reset:
            return
        peak = self._compute_count_peak()
        if peak is None:
            return
        self._dens_count_peak = float(peak)
        apply_auto = reset or not self._dens_stretch_user
        self.spn_dens_min.blockSignals(True)
        self.spn_dens_max.blockSignals(True)
        self._configure_density_domain_spins()
        if apply_auto:
            self.spn_dens_min.setValue(0.0)
            self.spn_dens_max.setValue(float(peak))
            self._dens_stretch_user = False
            self._sync_auto_buttons()
        self.spn_dens_min.blockSignals(False)
        self.spn_dens_max.blockSignals(False)
        self._sync_step_from_levels()
        self._set_clip_tooltips(peak)

    def _set_clip_tooltips(self, plan_peak=None):
        """Min/Max tooltips for the active domain (KDE or Count)."""
        if self._dens_count_units_on():
            peak = ""
            if plan_peak is not None and float(plan_peak) > 0:
                peak = t("tip.dens_peak_count", n=int(float(plan_peak)))
            min_tip = L.html_tooltip(
                *t_parts("tip.min_2"),
                peak or t("tip.dens_min_auto_count"),
            )
            max_tip = L.html_tooltip(
                *t_parts("tip.max_2"),
                peak or t("tip.dens_max_auto_count"),
            )
        else:
            peak = ""
            if plan_peak is not None and float(plan_peak) > 0:
                peak = t("tip.dens_peak_kde", peak=f"{float(plan_peak):.4g}")
            min_tip = L.html_tooltip(
                *t_parts("tip.min"),
                peak or t("tip.dens_min_auto_kde"),
            )
            max_tip = L.html_tooltip(
                *t_parts("tip.max"),
                peak or t("tip.dens_max_auto_kde"),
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

    def _sync_density_export_box(self):
        """Resources density tools row visibility while Density is on.

        To QGIS for Density is under the unified Resources → To QGIS menu.
        """
        row = getattr(self, "_density_tools_row", None)
        show = bool(self.density_on and self.source is not None)
        if row is not None:
            row.setVisible(show)
        self._sync_resources_to_qgis()

    def _density_grid_count_xy(self):
        """Filtered Plan XY from the point store for exact Density grid Count.

        Returns ``(xs, ys)`` arrays, or None when the store/mask is unavailable
        (caller may fall back to a QGIS point layer).
        """
        if not self._has_point_store():
            return None
        cloud = getattr(self, "_point_cloud", None)
        mask = getattr(self, "_cloud_mask", None)
        if cloud is None or mask is None or getattr(cloud, "n", 0) < 1:
            return None
        try:
            import numpy as np

            m = np.asarray(mask, dtype=bool)
            if m.size != int(cloud.n) or not np.any(m):
                return None
            return cloud.x[m], cloud.y[m]
        except (AttributeError, TypeError, ValueError):
            return None

    def _full_fidelity_on(self):
        """True when Options → View → Full fidelity is On (session only)."""
        chk = getattr(self, "chk_full_fidelity", None)
        return bool(chk is not None and chk.isChecked())

    def _display_point_cap(self):
        """Effective Far / marker / 3D budget (uncapped under Full fidelity)."""
        return PC.display_point_cap(self._full_fidelity_on())

    def _density_point_cap(self):
        """Effective Heatmap dens-input budget (uncapped under Full fidelity)."""
        return PC.density_point_cap(self._full_fidelity_on())

    def _on_full_fidelity_toggled(self, checked):
        """Confirm risk on Off→On; then rebuild LOD / Density with new caps."""
        if checked:
            reply = QMessageBox.warning(
                self,
                t("title.full_fidelity"),
                t("full_fidelity.confirm"),
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Ok:
                chk = getattr(self, "chk_full_fidelity", None)
                if chk is not None:
                    chk.blockSignals(True)
                    chk.setChecked(False)
                    chk.blockSignals(False)
                return
        self._apply_full_fidelity_changed()

    def _apply_full_fidelity_changed(self):
        """Rebuild draw / Density paths after Full fidelity toggles."""
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._drop_cloud_density_inputs()
        if self._has_point_store():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                cloud = getattr(self, "_point_cloud", None)
                mask = getattr(self, "_cloud_mask", None)
                vis = cloud.visible_count(mask) if cloud is not None and mask is not None else 0
                if PC.wants_far_raster(vis, self._display_point_cap()):
                    self._rebuild_cloud_aggregates(z_stretch=self._z_stretch())
                else:
                    self._drop_cloud_aggregates()
                self._refresh_cloud_lod_views(refresh_canvas=True)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._rebuild_vector_layers(refresh=False)
            if self._size_mode_on():
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._rebuild_size_layers(refresh=False)
        if bool(getattr(self, "density_on", False)):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._rebuild_density(refresh=True)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._rebuild_density_grid()
        else:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._refresh_canvases()
        self._sync_density_grid_sample_warn()
        self._sync_resources_status()
        self._refresh_open_3d()

    def _sync_density_grid_sample_warn(self):
        """Show / hide the Density grid sample alert under the controls."""
        lab = getattr(self, "lbl_dens_grid_sampled", None)
        if lab is None:
            return
        grid_on = bool(
            getattr(self, "chk_dens_grid", None)
            and self.chk_dens_grid.isChecked()
            and bool(getattr(self, "density_on", False))
        )
        sampled = bool(getattr(self, "_density_sampled", False))
        show = bool(grid_on and sampled and not self._full_fidelity_on())
        if show:
            cap = int(PC.DENSITY_MAX_POINTS)
            lab.setText(t("density.grid_sampled", cap=fmt_int(cap)))
        else:
            lab.clear()
        lab.setVisible(show)

    def _sync_density_grid_box(self):
        """Density grid (Phase 2, removable): show controls while Density is on."""
        box = getattr(self, "_density_grid_box", None)
        if box is None:
            return
        show = bool(self.density_on and self.source is not None)
        box.setVisible(show)
        row = getattr(self, "_density_tools_row", None)
        if row is not None:
            row.setVisible(show)
        rst = self._plan_density_raster() if show else None
        has = rst is not None and rst.isValid()
        count_on = self._dens_count_units_on()
        on = bool(getattr(self, "chk_dens_grid", None) and self.chk_dens_grid.isChecked())
        enabled = bool(has and not count_on)
        for w in (
            getattr(self, "chk_dens_grid", None),
            getattr(self, "spn_dens_grid", None),
            getattr(self, "cmb_dens_grid_metric", None),
            getattr(self, "chk_dens_grid_values", None),
        ):
            if w is not None:
                w.setEnabled(enabled)
        btn = getattr(self, "btn_dens_grid_csv", None)
        if btn is not None:
            # Export only while Density grid On (same rule as Values default).
            btn.setEnabled(bool(on and enabled))
        # To QGIS ↔ grid exclusivity (what Plan shows).
        self._sync_density_export_box()
        self._sync_density_grid_sample_warn()
        if count_on:
            self._clear_density_grid_overlay()
            return
        if not show or not has or not on:
            if not on or not show:
                self._clear_density_grid_overlay()
            return
        # Suggest cell once per surface if spin still at default-ish.
        spn = getattr(self, "spn_dens_grid", None)
        if spn is not None and not getattr(self, "_dens_grid_user_size", False):
            suggested = DG.suggest_cell_m(rst)
            spn.blockSignals(True)
            spn.setValue(suggested)
            spn.blockSignals(False)

    def _clear_density_grid_overlay(self):
        """Density grid (Phase 2, removable)."""
        self._density_grid_cells = None
        plan = getattr(self, "plan", None)
        self._sync_density_grid_overlay_to(
            getattr(plan, "overlay", None) if plan is not None else None
        )
        for key, win in list(getattr(self, "_zoom_windows", {}).items()):
            if plan is not None and key == id(plan):
                zp = getattr(win, "pane", None)
                self._sync_density_grid_overlay_to(
                    getattr(zp, "overlay", None) if zp is not None else None
                )
        btn = getattr(self, "btn_dens_grid_csv", None)
        if btn is not None:
            btn.setEnabled(False)

    def _rebuild_density_grid(self):
        """Density grid (Phase 2, removable): aggregate Plan KDE → overlay."""
        chk = getattr(self, "chk_dens_grid", None)
        if self._dens_count_units_on():
            self._clear_density_grid_overlay()
            return
        if not self.density_on or chk is None or not chk.isChecked():
            self._clear_density_grid_overlay()
            return
        rst = self._plan_density_raster()
        if rst is None or not rst.isValid():
            self._clear_density_grid_overlay()
            return
        cell = DG.clamp_cell_m(
            getattr(self, "spn_dens_grid", None).value()
            if getattr(self, "spn_dens_grid", None) is not None
            else 0.5
        )
        metric = "kde"
        cmb = getattr(self, "cmb_dens_grid_metric", None)
        if cmb is not None:
            metric = DG.normalize_metric(cmb.currentData())
        if metric == "count" and self._dens_count_units_on():
            user_min, user_max = self._domain_clip()
        elif metric == "count":
            user_min = user_max = None
        else:
            user_min, user_max = self._density_clip()
        # Count: full filtered store XY (exact). KDE cells still from Plan raster.
        point_xy = self._density_grid_count_xy()
        pts = None if point_xy is not None else self.source
        cells = DG.aggregate_plan_grid(
            rst,
            cell,
            point_layer=pts,
            point_xy=point_xy,
            metric=metric,
            clip_min=user_min,
            clip_max=user_max,
            levels=self.spn_dens_levels.value(),
            scheme=self._density_scheme(),
            invert=self._density_invert(),
        )
        self._density_grid_cells = cells
        plan = getattr(self, "plan", None)
        self._sync_density_grid_overlay_to(
            getattr(plan, "overlay", None) if plan is not None else None
        )
        # Keep open Plan Zoom windows in sync.
        for key, win in list(getattr(self, "_zoom_windows", {}).items()):
            if key != id(plan):
                continue
            zp = getattr(win, "pane", None)
            self._sync_density_grid_overlay_to(
                getattr(zp, "overlay", None) if zp is not None else None
            )
        btn = getattr(self, "btn_dens_grid_csv", None)
        if btn is not None:
            btn.setEnabled(bool(cells) and bool(chk.isChecked()))
        self._sync_density_grid_sample_warn()

    def _density_surface_on_canvas(self):
        """False while Density grid On — KDE/isolines yield the Plan surface."""
        if not self.density_on:
            return False
        chk = getattr(self, "chk_dens_grid", None)
        return not (chk is not None and chk.isChecked())

    def _set_density_grid_values_switch(self, on):
        """Density grid Values chrome: On with grid On, Off when grid closes."""
        chk = getattr(self, "chk_dens_grid_values", None)
        if chk is None:
            return
        want = bool(on)
        if bool(chk.isChecked()) == want:
            return
        chk.blockSignals(True)
        chk.setChecked(want)
        chk.blockSignals(False)

    def _deactivate_density_grid(self):
        """Turn Density grid Off without a full canvas refresh (caller rebuilds)."""
        chk = getattr(self, "chk_dens_grid", None)
        if chk is None or not chk.isChecked():
            self._set_density_grid_values_switch(False)
            return
        chk.blockSignals(True)
        chk.setChecked(False)
        chk.blockSignals(False)
        self._set_density_grid_values_switch(False)
        self._clear_density_grid_overlay()
        self._sync_density_grid_sample_warn()

    def _on_density_grid_toggled(self, *_args):
        if self._dens_count_units_on():
            self._deactivate_density_grid()
            self._sync_density_grid_box()
            self._refresh_canvases()
            self._refresh_open_3d()
            return
        grid_on = bool(
            getattr(self, "chk_dens_grid", None) and self.chk_dens_grid.isChecked()
        )
        # Opening grid → Values On; closing → Values Off (user can still toggle
        # Values while the grid stays On).
        self._set_density_grid_values_switch(grid_on)
        self._sync_density_show_buttons()
        self._sync_density_export_box()
        self._sync_density_grid_sample_warn()
        self._rebuild_density_grid()
        # Park or restore KDE + isolines under the grid overlay.
        self._refresh_canvases()
        self._refresh_open_3d()

    def _on_density_grid_size(self, *_args):
        self._dens_grid_user_size = True
        self._rebuild_density_grid()

    def _on_density_grid_metric(self, *_args):
        self._rebuild_density_grid()

    def _on_density_grid_values(self, *_args):
        plan = getattr(self, "plan", None)
        self._sync_density_grid_overlay_to(
            getattr(plan, "overlay", None) if plan is not None else None
        )
        for key, win in list(getattr(self, "_zoom_windows", {}).items()):
            if plan is not None and key == id(plan):
                zp = getattr(win, "pane", None)
                self._sync_density_grid_overlay_to(
                    getattr(zp, "overlay", None) if zp is not None else None
                )

    def _density_grid_metric(self):
        cmb = getattr(self, "cmb_dens_grid_metric", None)
        if cmb is None:
            return "kde"
        return DG.normalize_metric(cmb.currentData())

    def _export_density_grid_csv(self):
        """Density grid (Phase 2, removable): save aggregated cells."""
        chk = getattr(self, "chk_dens_grid", None)
        if chk is None or not chk.isChecked() or not self.density_on:
            self.notify(t("density.grid_on_first"), level="warning", title=t("title.density_grid"))
            return
        cells = getattr(self, "_density_grid_cells", None)
        if not cells:
            rst = self._plan_density_raster()
            if rst is None or not rst.isValid():
                self.notify(t("density.no_plan_surface"), level="warning", title=t("title.density_grid"))
                return
            cell = DG.clamp_cell_m(
                self.spn_dens_grid.value()
                if getattr(self, "spn_dens_grid", None) is not None
                else 0.5
            )
            user_min, user_max = self._density_clip()
            metric = self._density_grid_metric()
            point_xy = self._density_grid_count_xy()
            pts = None if point_xy is not None else self.source
            cells = DG.aggregate_plan_grid(
                rst,
                cell,
                point_layer=pts,
                point_xy=point_xy,
                metric=metric,
                clip_min=user_min,
                clip_max=user_max,
                levels=self.spn_dens_levels.value(),
                scheme=self._density_scheme(),
                invert=self._density_invert(),
            )
            self._density_grid_cells = cells
        if not cells:
            self.notify(t("density.no_positive_cells"), level="warning", title=t("title.density_grid"))
            return
        base = self._profile_source_basename()
        path, _flt = QFileDialog.getSaveFileName(
            self,
            "Export density grid CSV",
            f"{base}_density_grid.csv",
            "CSV (*.csv)",
        )
        if not path:
            return
        if not path.lower().endswith(".csv"):
            path += ".csv"
        try:
            DG.write_csv(path, cells)
        except OSError as exc:
            self.notify(str(exc), level="error", title=t("title.density_grid"))
            return
        self.notify(t("density.saved_cells", n=len(cells), path=path), level="success", title=t("title.density_grid"))

    def _count_domain_legend(self):
        """Resources scale legend in find-Count units (equal Isolines breaks)."""
        mn, mx = self._domain_clip()
        try:
            mn = float(mn)
            mx = float(mx)
        except (TypeError, ValueError):
            return None
        if not (math.isfinite(mn) and math.isfinite(mx)) or mx <= mn:
            return None
        n = D._class_count(self.spn_dens_levels.value())
        scheme = self._density_scheme()
        invert = self._density_invert()
        colors = [
            QColor(D.color_at((i + 0.5) / float(n), scheme, invert=invert))
            for i in range(n)
        ]
        bounds = D._equal_bounds(mn, mx, n)
        return mn, mx, colors, bounds

    def _kde_domain_legend(self):
        """Fallback legend from current KDE-domain Min/Max when raster legend is unavailable."""
        mn, mx = self._domain_clip()
        try:
            mn = float(mn)
            mx = float(mx)
        except (TypeError, ValueError):
            return None
        if not (math.isfinite(mn) and math.isfinite(mx)) or mx <= mn:
            return None
        n = D._class_count(self.spn_dens_levels.value())
        scheme = self._density_scheme()
        invert = self._density_invert()
        colors = [
            QColor(D.color_at((i + 0.5) / float(n), scheme, invert=invert))
            for i in range(n)
        ]
        bounds = D._equal_bounds(mn, mx, n)
        return mn, mx, colors, bounds

    def _refresh_density_scale(self):
        """Show/hide the Density scale group in the Resources panel."""
        bar = getattr(self, "_dens_scale", None)
        box = getattr(self, "_dens_scale_box", None)
        inv = getattr(self, "chk_dens_invert", None)
        step_spn = getattr(self, "spn_dens_step", None)
        if bar is None:
            self._sync_density_export_box()
            self._sync_density_grid_box()
            return
        dens_on = bool(self.density_on and self.source is not None)
        if not dens_on:
            bar.clear()
            if box is not None:
                box.hide()
            self._sync_custom_color_row()
            self._sync_density_export_box()
            self._sync_density_grid_box()
            return
        if self._dens_count_units_on():
            legend = self._count_domain_legend()
        else:
            rst = self._plan_density_raster() or self._first_density_raster()
            legend = D.heatmap_legend(rst) if rst is not None else None
            if legend is None:
                legend = self._kde_domain_legend()
        if legend is not None:
            bar.set_legend(legend)
        else:
            bar.clear()
        if box is not None:
            box.setVisible(True)
        if inv is not None:
            inv.setEnabled(dens_on)
        if step_spn is not None:
            step_spn.setEnabled(dens_on)
        self._sync_custom_color_row()
        self._sync_density_export_box()
        self._sync_density_grid_box()
        if getattr(self, "chk_dens_grid", None) and self.chk_dens_grid.isChecked():
            self._rebuild_density_grid()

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
        self.lbl_dens_width.setText(t("ui.mm_fmt", v=mm))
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
        self.lbl_dens_op.setText(t("ui.pct_fmt", v=int(value)))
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

    def _density_build_failed(self, message, refresh=True):
        """Abort Density; leave Draw / Refits as they are."""
        self._drop_density_layers()
        self.density_on = False
        self._density_sampled = False
        if getattr(self, "_view_mode", None) == "density":
            self._view_mode = "idle"
        self._sync_density_controls()
        self._refresh_density_scale()
        self._sync_resources_status()
        if refresh:
            self._refresh_canvases()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self.notify(message, level="warning", title=t("title.density"))

    def _prepare_cloud_density_inputs(self):
        """Build Point layers for KDE (LOD-capped when the mask is huge)."""
        cloud = getattr(self, "_point_cloud", None)
        mask = getattr(self, "_cloud_mask", None)
        self._density_sampled = False
        if self.source is None:
            self._drop_cloud_density_inputs()
            return {}
        if cloud is not None and mask is None:
            # Density before the first filter pass — build mask without a nested rebuild.
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ranges = {
                    "x": self.rng_x.values(),
                    "y": self.rng_y.values(),
                    "z": self.rng_z.values(),
                }
                groups = self.active_groups
                if not getattr(self, "_group_btns", None):
                    groups = None
                mask = cloud.compute_mask(ranges, groups)
                self._cloud_mask = mask
        if cloud is None or mask is None:
            self._drop_cloud_density_inputs()
            return {}
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._density_sampled = bool(
                cloud.visible_count(mask) > int(self._density_point_cap())
            )
        z_s = self._z_stretch()
        crs = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            crs = self.source.crs()
        out = {}
        store = getattr(self, "_cloud_dens_input", None)
        if not isinstance(store, dict):
            store = {}
            self._cloud_dens_input = store
        for key, mode, zs in (
            ("plan", "plan", 1.0),
            ("long", "long", z_s),
            ("trans", "trans", z_s),
        ):
            lyr = self._density_input_alive(store.get(key))
            if lyr is None:
                # Drop zombie Python ref (C++ already gone) before recreating.
                store.pop(key, None)
                lyr = PC.make_density_input_layer(
                    f"{self.source.name()} · dens {key}", crs=crs
                )
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    L.keep_private(lyr)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                PC.fill_density_input_layer(
                    lyr,
                    cloud,
                    mask,
                    mode=mode,
                    z_stretch=zs,
                    max_points=self._density_point_cap(),
                )
            n = 0
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                n = int(lyr.featureCount() or 0) if L.layer_alive(lyr) else 0
            if n >= 2 and L.layer_alive(lyr):
                out[key] = lyr
                store[key] = lyr
            else:
                out[key] = None
                if not L.layer_alive(lyr):
                    store.pop(key, None)
        return out

    def _style_resources_status(self, level=None, next_level=None):
        """Theme the active notice strip (``next_level`` kept for call-site compat)."""
        _ = next_level
        host = getattr(self, "_resources_status_host", None)
        lab = getattr(self, "lbl_resources_status", None)
        if host is None and lab is None:
            return
        cur_level = MSG.normalize_level(
            level if level is not None else getattr(self, "_resources_notice_level", "info")
        )
        st = MSG.style_for_level(cur_level)
        bg = st["bg"]
        ink = st["ink"]
        border = st["border"]
        # Link colour: keep readable on error (white strip → light cyan).
        link = "#b9e7ff" if cur_level == "error" else ink
        sheet = (
            f"QWidget#arsysResourcesStatusHost {{"
            f" background-color:{bg}; border:1px solid {border};"
            f" border-radius:3px; }}"
            f"QLabel#arsysResourcesStatus {{"
            f" background:transparent; color:{ink};"
            f" font-size:9px; padding:2px 2px 2px 4px; }}"
            f"QLabel#arsysResourcesStatus a {{ color:{link}; }}"
            f"QLabel#arsysResourcesCountdown {{"
            f" background:transparent; color:{ink};"
            f" font-size:9px; font-weight:600; font-family:monospace;"
            f" padding:2px 6px 2px 0; }}"
        )
        if host is not None:
            host.setStyleSheet(sheet)
        elif lab is not None:
            lab.setStyleSheet(sheet)

    def _on_resources_status_link(self, href):
        """Footer «See Help» → in-app help (section from notice or active tab)."""
        frag = getattr(self, "_resources_notice_help", None)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            s = str(href or "").strip()
            if s.startswith("#"):
                frag = s.lstrip("#") or frag
            elif s:
                frag = s
        if not frag:
            tabs = getattr(self, "opt_tabs", None)
            if tabs is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    frag = self._opt_tab_id() or None
        self.show_help(fragment=frag or None)

    def notify(
        self,
        text,
        level="info",
        title=None,
        help_frag=None,
        key=None,
        ttl_ms=None,
    ):
        """Canonical plugin message → Resources bottom line (queued + TTL).

        ``level``: info | success | warning | error (QGIS MessageBar colours).
        New notices wait in a FIFO queue so each one is shown for its full TTL.
        Same ``key`` replaces the matching active/queued item (no duplicates).
        """
        level = MSG.normalize_level(level)
        html = MSG.format_notice_html(text, level=level, title=title)
        self._set_resources_notice(
            html, help_frag=help_frag, key=key, ttl_ms=ttl_ms, level=level
        )

    def _resources_notice_item(self, text, help_frag=None, key=None, ttl_ms=None, level=None):
        """Build one queue/active notice payload."""
        return {
            "text": str(text or "").strip(),
            "help_frag": help_frag,
            "key": key,
            "ttl_ms": ttl_ms,
            "level": MSG.normalize_level(level or "info"),
        }

    def _enqueue_resources_notice(self, item):
        """Append or replace-by-key in the waiting queue (capped)."""
        if not item or not item.get("text"):
            return
        q = getattr(self, "_resources_notice_queue", None)
        if q is None:
            self._resources_notice_queue = []
            q = self._resources_notice_queue
        key = item.get("key")
        if key is not None:
            for i, old in enumerate(q):
                if old.get("key") == key:
                    q[i] = item
                    return
        q.append(item)
        cap = int(getattr(self, "_resources_notice_queue_max", 8) or 8)
        if len(q) > cap:
            del q[:-cap]

    def _apply_resources_notice_item(self, item, restart_ttl=True):
        """Make ``item`` the active Resources notice."""
        if not item or not item.get("text"):
            self._resources_notice = None
            self._resources_notice_key = None
            self._resources_notice_help = None
            self._resources_notice_level = "info"
            self._resources_notice_ttl_armed = None
            self._stop_resources_notice_ttl()
            self._sync_resources_status()
            return
        self._resources_notice = item["text"]
        self._resources_notice_key = item.get("key")
        self._resources_notice_help = item.get("help_frag")
        self._resources_notice_level = MSG.normalize_level(item.get("level") or "info")
        if restart_ttl:
            self._arm_resources_notice_ttl(item.get("ttl_ms"))
        self._sync_resources_status()

    def _set_resources_notice(
        self, text, help_frag=None, key=None, ttl_ms=None, level=None
    ):
        """Show or queue a short-lived HTML notice on the Resources line.

        Prefer :meth:`notify` for new call sites (handles level / title).
        Empty ``text`` clears the active notice and the whole queue.
        """
        raw = str(text or "").strip()
        if not raw:
            self._resources_notice_queue = []
            self._apply_resources_notice_item(None)
            return
        item = self._resources_notice_item(
            raw, help_frag=help_frag, key=key, ttl_ms=ttl_ms, level=level
        )
        active = getattr(self, "_resources_notice", None)
        # Same key as the active notice → replace in place and restart TTL.
        if active and key is not None and key == getattr(self, "_resources_notice_key", None):
            self._apply_resources_notice_item(item, restart_ttl=True)
            return
        if active:
            self._enqueue_resources_notice(item)
            self._sync_resources_status()  # refresh countdown +N
            return
        self._apply_resources_notice_item(item, restart_ttl=True)

    def _arm_resources_notice_ttl(self, ttl_ms=None):
        """(Re)start the auto-clear timer for the current Resources notice."""
        timer = getattr(self, "_resources_notice_timer", None)
        if timer is None:
            return
        ms = ttl_ms
        if ms is None:
            ms = getattr(self, "_resources_notice_ttl_ms", 10_000)
        ms = max(500, int(ms))
        self._resources_notice_ttl_armed = ms
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            timer.stop()
            timer.start(ms)
        tick = getattr(self, "_resources_notice_tick", None)
        if tick is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                tick.start()
        self._update_resources_countdown()

    def _stop_resources_notice_ttl(self):
        timer = getattr(self, "_resources_notice_timer", None)
        if timer is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                timer.stop()
        tick = getattr(self, "_resources_notice_tick", None)
        if tick is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                tick.stop()
        cd = getattr(self, "lbl_resources_countdown", None)
        if cd is not None:
            cd.clear()
        self._resources_notice_ttl_armed = None

    def _resources_notice_remaining_s(self):
        """Whole seconds left on the Resources notice TTL (0 if inactive)."""
        timer = getattr(self, "_resources_notice_timer", None)
        if timer is None or not timer.isActive():
            return 0
        ms = -1
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            ms = int(timer.remainingTime())
        if ms < 0:
            return 0
        # Ceil so the first paint shows the full TTL (e.g. 10), not 9.
        return max(0, math.ceil(ms / 1000.0))

    def _resources_notice_queue_len(self):
        q = getattr(self, "_resources_notice_queue", None) or []
        return len(q)

    def _update_resources_countdown(self):
        """Refresh far-right countdown (+ queued count when waiting)."""
        cd = getattr(self, "lbl_resources_countdown", None)
        if cd is None:
            return
        left = self._resources_notice_remaining_s()
        if left <= 0:
            cd.clear()
            return
        nq = self._resources_notice_queue_len()
        cd.setText(f"{left}s · +{nq}" if nq else f"{left}s")

    def _on_resources_notice_timeout(self):
        """TTL elapsed — promote next queued notice, else dismiss."""
        q = getattr(self, "_resources_notice_queue", None) or []
        if q:
            nxt = q.pop(0)
            self._apply_resources_notice_item(nxt, restart_ttl=True)
            return
        if getattr(self, "_resources_notice", None):
            self._stop_resources_notice_ttl()
            self._resources_notice = None
            self._resources_notice_key = None
            self._resources_notice_help = None
            self._resources_notice_level = "info"
            self._sync_resources_status()
            return
        # Tab-scoped Density sampling line also expires after its TTL.
        self._density_status_dismissed = True
        self._stop_resources_notice_ttl()
        self._sync_resources_status()

    def _clear_resources_notice(self, key=None):
        """Clear active notice (and queue), or only matching ``key`` entries."""
        if key is None:
            self._resources_notice_queue = []
            self._apply_resources_notice_item(None)
            return
        q = getattr(self, "_resources_notice_queue", None) or []
        self._resources_notice_queue = [it for it in q if it.get("key") != key]
        if key == getattr(self, "_resources_notice_key", None):
            # Drop active and promote next waiting notice (full TTL).
            nxt = None
            if self._resources_notice_queue:
                nxt = self._resources_notice_queue.pop(0)
            self._apply_resources_notice_item(nxt, restart_ttl=True)
            return
        self._sync_resources_status()

    def _fit_resources_footer_height(self):
        """Size the sticky footer to the *current* stack page only.

        ``QStackedLayout`` reports ``max(children sizeHint)``, so after a
        multi-line notice the Position page would sit above a blank row
        (visual ``line+1``). Collapse inactive pages while fitting.
        """
        stack = getattr(self, "_resources_footer_stack", None)
        foot = getattr(self, "_resources_footer", None)
        if stack is None or foot is None:
            return
        cur = stack.currentWidget()
        if cur is None:
            return
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            for i in range(stack.count()):
                w = stack.widget(i)
                if w is None:
                    continue
                if w is cur:
                    w.setMaximumHeight(16777215)
                    w.setSizePolicy(
                        QSizePolicy.Policy.Expanding,
                        QSizePolicy.Policy.Preferred,
                    )
                else:
                    # Zero vertical contribution to the stack sizeHint.
                    w.setMaximumHeight(0)
                    w.setSizePolicy(
                        QSizePolicy.Policy.Expanding,
                        QSizePolicy.Policy.Ignored,
                    )
            stack.invalidate()
            # Prefer height-for-width so wrapped notices size correctly.
            fw = int(foot.width() or 0)
            if fw <= 0:
                cell = getattr(self, "_resources_cell", None)
                if cell is not None:
                    fw = int(cell.width() or 0)
            h = 0
            if fw > 0 and cur.hasHeightForWidth():
                h = int(cur.heightForWidth(fw) or 0)
            if h <= 0:
                h = int(cur.sizeHint().height() or 0)
            h = max(22, h, int(cur.minimumSizeHint().height() or 0))
            foot.setFixedHeight(h)
            foot.updateGeometry()
            cell = getattr(self, "_resources_cell", None)
            if cell is not None:
                cell.updateGeometry()

    def _sync_resources_status(self):
        """Resources bottom line = system message zone.

        Priority: active queued notice, then tab-scoped warnings (Density
        sampling). One notice at a time for its full TTL; countdown shows
        remaining time and ``+N`` when more are waiting.
        """
        host = getattr(self, "_resources_status_host", None)
        lab = getattr(self, "lbl_resources_status", None)
        if lab is None:
            return
        text = getattr(self, "_resources_notice", None) or ""
        level = getattr(self, "_resources_notice_level", "info") or "info"
        density_msg = False
        if not text:
            tab_id = ""
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                tab_id = self._opt_tab_id()
            if tab_id == "density" and bool(getattr(self, "density_on", False)):
                sampled = bool(getattr(self, "_density_sampled", False))
                if not sampled:
                    self._density_status_dismissed = False
                elif not bool(getattr(self, "_density_status_dismissed", False)):
                    cap = int(PC.DENSITY_MAX_POINTS)
                    level = "warning"
                    text = MSG.format_notice_html(
                        t("density.sampled", cap=fmt_int(cap)),
                        level=level,
                        title=t("title.density"),
                    )
                    self._resources_notice_help = "density"
                    self._resources_notice_level = level
                    density_msg = True
            else:
                # Leaving Density (or Density Off) allows the notice next time.
                self._density_status_dismissed = False
        stack = getattr(self, "_resources_footer_stack", None)
        if text:
            self._style_resources_status(level=level)
            lab.setText(text)
            if host is not None:
                host.show()
            else:
                lab.show()
            # Overlay message on the Position slot (do not push layout up).
            if stack is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    stack.setCurrentIndex(1)
            if density_msg:
                timer = getattr(self, "_resources_notice_timer", None)
                if timer is not None and not timer.isActive():
                    self._arm_resources_notice_ttl()
            self._update_resources_countdown()
        else:
            lab.clear()
            cd = getattr(self, "lbl_resources_countdown", None)
            if cd is not None:
                cd.clear()
            # Restore Position in the same footer slot.
            if stack is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    stack.setCurrentIndex(0)
            elif host is not None:
                host.hide()
            else:
                lab.hide()
        self._fit_resources_footer_height()

    def _cloud_density_point_layer(self, key="plan"):
        """Full-mask density input for ``key``, or None."""
        if not self._has_point_store():
            return None
        inputs = getattr(self, "_cloud_dens_input", None) or {}
        lyr = self._density_input_alive(inputs.get(key))
        n = 0
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            n = int(lyr.featureCount() or 0) if lyr is not None else 0
        if lyr is not None and n >= 2:
            return lyr
        prepared = self._prepare_cloud_density_inputs()
        return prepared.get(key)

    def _build_density_pairs(self, jobs, dens_ref, radius, pixel, kernel,
                             mode, levels, opacity):
        """Run KDE for each ``(key, point_layer)`` job. Skip dead layers."""
        dens_ref = dens_ref if L.layer_alive(dens_ref) else None
        new_pairs = {}
        for key, lyr in jobs:
            lyr = lyr if L.layer_alive(lyr) else None
            n = 0
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                n = int(lyr.featureCount() or 0) if lyr is not None else 0
            if lyr is None or n < 2:
                new_pairs[key] = (None, None)
                continue
            rad, pix = D.adapt_kernel(
                lyr,
                radius,
                pixel,
                None if key == "plan" else dens_ref,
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
        return new_pairs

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
        # Store path: KDE on dens-input layers (LOD-capped when mask is huge).
        if self._has_point_store():
            dens_in = self._prepare_cloud_density_inputs()
            jobs = (
                ("plan", dens_in.get("plan")),
                ("long", dens_in.get("long")),
                ("trans", dens_in.get("trans")),
            )
            # Scale LONG/TRANS from the dens Plan layer — lean source has no extent.
            dens_ref = dens_in.get("plan")
        else:
            jobs = (
                ("plan", self.source),
                ("long", self.long_layer),
                ("trans", self.trans_layer),
            )
            dens_ref = self.source
        new_pairs = {}
        try:
            with _qgis_busy(t("busy.density")):
                new_pairs = self._build_density_pairs(
                    jobs, dens_ref, radius, pixel, kernel, mode, levels, opacity
                )
        except (
            AttributeError,
            MemoryError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
        ) as exc:
            # Stale dens-input after filter/Flip drop: recreate once.
            retried = False
            if "has been deleted" in str(exc) and self._has_point_store():
                self._drop_cloud_density_inputs()
                try:
                    dens_in = self._prepare_cloud_density_inputs()
                    jobs = (
                        ("plan", dens_in.get("plan")),
                        ("long", dens_in.get("long")),
                        ("trans", dens_in.get("trans")),
                    )
                    with _qgis_busy(t("busy.density")):
                        new_pairs = self._build_density_pairs(
                            jobs,
                            dens_in.get("plan"),
                            radius,
                            pixel,
                            kernel,
                            mode,
                            levels,
                            opacity,
                        )
                    retried = True
                except (
                    AttributeError,
                    MemoryError,
                    OSError,
                    RuntimeError,
                    TypeError,
                    ValueError,
                ):
                    retried = False
            if not retried:
                self._density_build_failed(
                    f"Could not build the density surface.\n{exc}",
                    refresh=refresh,
                )
                return
        # No usable raster → same blank Draw→None trap as a hard failure.
        if all(D.split_pair(pair)[0] is None for pair in new_pairs.values()):
            self._density_build_failed(
                "Could not build the density surface "
                "(no valid KDE from the current points).",
                refresh=refresh,
            )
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
        self._sync_resources_status()
        self._sync_density_grid_sample_warn()
        if refresh:
            self._refresh_canvases()

    def _line_width(self):
        return max(0.25, float(self.point_size) * 0.35)

    def _plan_points_layer(self):
        """Plan point layer: LOD sample in cloud mode, else full source."""
        if self._has_point_store():
            lod = getattr(self, "_cloud_plan_layer", None)
            if lod is not None:
                return lod
        return self.source

    def _pane_key_and_points(self, pane):
        """Map a pane (main or zoom clone) to density key + point layer."""
        plan_pts = self._plan_points_layer()
        if pane is self.plan:
            return "plan", plan_pts
        if pane is self.longp:
            return "long", self.long_layer
        if pane is self.transp:
            return "trans", self.trans_layer
        role = getattr(pane, "pane_role", None)
        if role == "plan":
            return "plan", plan_pts
        if role == "long":
            return "long", self.long_layer
        if role == "trans":
            return "trans", self.trans_layer
        h = getattr(pane, "h_axis", None)
        v = getattr(pane, "v_axis", None)
        if h == "x" and v == "y":
            return "plan", plan_pts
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

    def _structure_layers_for_pane(self, pane):
        """``(line_layer, area_layer_or_None)`` for ``pane``.

        Plan gets both; LONG / TRANS only the projected line section layer.
        """
        if not self._structures_projected():
            return None, None
        key, _pts = self._pane_key_and_points(pane)
        if key == "plan":
            return self.structure_line_layer, self.structure_area_layer
        if key == "long":
            return self.long_structure_layer, None
        if key == "trans":
            return self.trans_structure_layer, None
        return None, None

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
        if pts is not None and pts.featureCount() > 0:
            out.append(pts)
        if self._effective_draw_mode() in ("vectors", "both") and lines is not None:
            out.append(lines)
        # Profile LONG/TRANS: fit to corridor markers, never the site count raster.
        prof_sec = bool(
            key in ("long", "trans")
            and getattr(self, "_profile_engaged", False)
        )
        # Cloud: prefer count raster for footprint (stable Fit / home frame).
        if (
            self._has_point_store()
            and key is not None
            and not prof_sec
        ):
            agg = (getattr(self, "_cloud_agg", None) or {}).get(key)
            if agg is not None and agg.isValid():
                return [agg]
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

    def _pane_near_flag(self, key, near=None):
        """Effective Near for ``key`` (Profile LONG/TRANS always Near)."""
        if near is not None:
            flag = bool(near)
        else:
            flag = bool((getattr(self, "_cloud_near", {}) or {}).get(key, False))
        if (
            key in ("long", "trans")
            and getattr(self, "_profile_engaged", False)
        ):
            return True
        return flag

    def _assemble_view_stack(
        self,
        key,
        *,
        near,
        pts=None,
        size_lyr=None,
        lines=None,
        agg=None,
        ref=None,
        struct_line=None,
        struct_area=None,
        overlays=True,
    ):
        """Single paint contract for main panes and Zoom.

        Reads current Draw / Size / Density config. Caller supplies the layer
        objects already filled for this view (main store layers or Zoom-private
        clones). QgsMapCanvas: first = topmost.

        - Near + Size On → Size boxes replace Model markers.
        - Far → count raster for points (no Size); vectors may still show.
        - ``overlays=False`` → points/size/vectors only (export draw path).
        """
        if key not in ("plan", "long", "trans"):
            return []
        near = self._pane_near_flag(key, near)
        draw = self._effective_draw_mode()
        want_pts = draw in ("points", "both")
        want_vec = draw in ("vectors", "both")
        # Cloud far = count raster for points; Vectors may still draw a LOD sample.
        cloud_far = bool(self._has_point_store() and not near)
        out = []
        size_used = False
        if want_pts and not cloud_far:
            if (
                self._size_mode_on()
                and size_lyr is not None
                and size_lyr.featureCount() > 0
            ):
                out.append(size_lyr)
                size_used = True
            elif pts is not None and pts.featureCount() > 0:
                out.append(pts)
        if want_vec and lines is not None and lines.featureCount() > 0:
            if size_used:
                out.insert(0, lines)
            else:
                out.append(lines)
        if not overlays:
            return out
        # Structures + refits never feed KDE.
        # Structures under points/vectors (elevation is in geometry Z);
        # refits on top. QgsMapCanvas: first = topmost.
        if struct_line is not None and struct_line.featureCount() > 0:
            out.append(struct_line)
        if struct_area is not None and struct_area.featureCount() > 0:
            out.append(struct_area)
        if ref is not None and ref.featureCount() > 0:
            out.insert(0, ref)
        # Density grid On: hide Plan KDE + isolines (grid overlay owns Plan).
        show_kde = bool(self.density_on and key is not None)
        if show_kde and key == "plan" and not self._density_surface_on_canvas():
            show_kde = False
        dens_rst = None
        if show_kde:
            dens_rst, ctr = D.split_pair(self._density.get(key))
            if ctr is not None:
                out.append(ctr)
            if self.density_mode in ("heatmap", "both") and dens_rst is not None:
                out.append(dens_rst)
        # Cloud far: count raster (not on Profile LONG/TRANS). If the raster is
        # missing, fall back to markers — same for main panes and Zoom.
        prof_sec = bool(
            key in ("long", "trans")
            and getattr(self, "_profile_engaged", False)
        )
        if (
            self._has_point_store()
            and not prof_sec
            and dens_rst is None
            and cloud_far
            and draw != "none"
        ):
            if agg is not None and agg.isValid():
                out.append(agg)
            elif want_pts and pts is not None and pts.featureCount() > 0:
                out.append(pts)
        return out

    def _pane_draw_layers(self, pane):
        """Points / size / vectors for the current Draw mode (no density/refits)."""
        key, pts = self._pane_key_and_points(pane)
        if key == "plan":
            lines = self.line_layer
        elif key == "long":
            lines = self.long_line_layer
        elif key == "trans":
            lines = self.trans_line_layer
        else:
            return []
        return self._assemble_view_stack(
            key,
            near=self._pane_near_flag(key),
            pts=pts,
            size_lyr=self._size_layer_for_pane(pane),
            lines=lines,
            overlays=False,
        )

    def _pane_layers(self, pane):
        """Full on-canvas stack for a main pane (draw + density + refits + far)."""
        key, pts = self._pane_key_and_points(pane)
        if key == "plan":
            lines = self.line_layer
        elif key == "long":
            lines = self.long_line_layer
        elif key == "trans":
            lines = self.trans_line_layer
        else:
            return []
        near = self._pane_near_flag(key)
        agg = None
        if self._has_point_store() and not near:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                agg = self._cloud_count_raster_for_pane(pane)
        st_line, st_area = self._structure_layers_for_pane(pane)
        return self._assemble_view_stack(
            key,
            near=near,
            pts=pts,
            size_lyr=self._size_layer_for_pane(pane),
            lines=lines,
            agg=agg,
            ref=self._refit_layer_for_pane(pane),
            struct_line=st_line,
            struct_area=st_area,
            overlays=True,
        )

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
        self._density_quiet = False
        self._density_auto_none_pending = False
        self.display_mode = mode
        self._check_draw_button(mode)

    def _check_draw_button(self, mode):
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

    def _source_has_vector_axes(self):
        """True when P2→P3 (or store axes) can feed Draw → Vectors."""
        cloud = getattr(self, "_point_cloud", None)
        if self._has_point_store() and cloud is not None:
            return bool(cloud.has_axes())
        if self.line_layer is not None and self.line_layer.featureCount() > 0:
            return True
        src = self.source
        if src is None:
            return False
        names = set()
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            names = {str(f.name()).lower() for f in src.fields()}
        need = ("p2x", "p2y", "p2z", "p3x", "p3y", "p3z")
        return all(n in names for n in need)

    def _set_draw_mode(self, mode):
        mode = str(mode or "points").strip().lower()
        if mode in ("vectors", "both") and not self._source_has_vector_axes():
            # Lazaret-style tables: P1 only — Vectors cannot draw; say so clearly.
            self._select_draw_mode("points")
            self.notify(
                t("vectors.no_axes"),
                level="error",
                title=t("title.vectors"),
                help_frag="options",
                key="draw_vectors",
            )
            self._touch_state()
            self._refresh_canvases()
            self._refresh_open_3d()
            return
        self._clear_resources_notice(key="draw_vectors")
        self._select_draw_mode(mode)
        if mode in ("vectors", "both"):
            # Far overview: build a LOD shaft sample so Vectors is not a no-op.
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._rebuild_vector_layers(refresh=False)
        self._touch_state()
        self._refresh_canvases()
        # Drop ghost Point info / cross-hover when points are no longer drawn.
        if not self._points_drawn() and getattr(self, "_hover_kind", None) == "point":
            self._clear_cross_hover()
        self._refresh_open_3d()

    def _draw_mode_for_3d(self):
        mode = self._effective_draw_mode()
        return "points" if mode == "none" else mode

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

    def _store_display_indices(self, prefer_near=True):
        """Indices for Vectors/Size from the current filter mask (LOD-capped).

        When ``prefer_near`` and Plan is far, returns empty so Size boxes hide
        with markers. Draw → Vectors|Both passes ``prefer_near=False`` so a
        spatial LOD sample of shafts still appears on the far overview.
        """
        import numpy as np

        cloud = getattr(self, "_point_cloud", None)
        mask = getattr(self, "_cloud_mask", None)
        if cloud is None or mask is None or cloud.n < 1:
            return np.asarray([], dtype=np.int64)
        if prefer_near:
            near = bool((getattr(self, "_cloud_near", {}) or {}).get("plan"))
            vis = cloud.visible_count(mask)
            if (not near) and PC.wants_far_raster(vis, self._display_point_cap()):
                return np.asarray([], dtype=np.int64)
        n = int(np.count_nonzero(mask))
        if n <= self._display_point_cap():
            return np.flatnonzero(mask)
        return cloud.lod_indices(mask, self._display_point_cap())

    def _rebuild_vector_layers(self, refresh=True):
        """Rebuild plan + section vector shafts (honours opaque Size top face)."""
        if self.line_layer is None:
            return 0
        vec_fixed = bool(getattr(self, "vector_fixed", False))
        vec_cm = float(
            getattr(self, "vector_len_cm", L.VECTOR_LEN_CM_DEFAULT)
            or L.VECTOR_LEN_CM_DEFAULT
        )
        lift = self._vector_size_lift_kwargs()
        z_s = self._z_stretch()
        prof = self._profile_spec()
        cloud = getattr(self, "_point_cloud", None)
        use_store = bool(
            self._has_point_store()
            and cloud is not None
            and cloud.has_axes()
        )
        if use_store:
            # Vectors/Both: LOD shafts even while Plan is far (count overview).
            prefer_near = self._effective_draw_mode() not in ("vectors", "both")
            idxs = self._store_display_indices(prefer_near=prefer_near)
            # Profile: shafts for corridor membership (cap separately).
            if getattr(self, "_profile_engaged", False) and prof is not None:
                mask = getattr(self, "_cloud_mask", None)
                idxs_sec = cloud.corridor_indices(
                    mask,
                    prof.get("frame"),
                    prof.get("wide_m"),
                    max_points=self._display_point_cap(),
                )
            else:
                idxs_sec = idxs
            nvec = L.rebuild_vectors_from_store(
                cloud,
                idxs,
                self.line_layer,
                group_field=self.group_field,
                fixed=vec_fixed,
                fixed_cm=vec_cm,
                size_on_top=bool(lift.get("size_on_top")),
            )
            if getattr(self, "_profile_engaged", False) and prof is None:
                L.clear_section(self.long_line_layer)
                L.clear_section(self.trans_line_layer)
            else:
                L.rebuild_section_lines_from_store(
                    cloud,
                    idxs_sec,
                    self.long_line_layer,
                    "long",
                    z_stretch=z_s,
                    profile=prof,
                    group_field=self.group_field,
                    fixed=vec_fixed,
                    fixed_cm=vec_cm,
                    size_on_top=bool(lift.get("size_on_top")),
                )
                L.rebuild_section_lines_from_store(
                    cloud,
                    idxs_sec,
                    self.trans_line_layer,
                    "trans",
                    z_stretch=z_s,
                    profile=prof,
                    group_field=self.group_field,
                    fixed=vec_fixed,
                    fixed_cm=vec_cm,
                    size_on_top=bool(lift.get("size_on_top")),
                )
        else:
            if self.source is None:
                return 0
            nvec = L.rebuild_vectors(
                self.source,
                self.line_layer,
                fixed=vec_fixed,
                fixed_cm=vec_cm,
                **lift,
            )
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
        # Offer Vectors/Both whenever a table is loaded. Missing P2→P3 is
        # explained on the Resources message line (not a dead control).
        loaded = self.source is not None
        has = bool(self._source_has_vector_axes()) if loaded else False
        self.btn_draw_vectors.setEnabled(loaded)
        self.btn_draw_both.setEnabled(loaded)
        self.sld_arrow.setEnabled(has)
        if getattr(self, "chk_vector_fixed", None) is not None:
            self.chk_vector_fixed.setEnabled(has)
        if getattr(self, "spn_vector_len", None) is not None:
            self.spn_vector_len.setEnabled(
                has and bool(getattr(self, "vector_fixed", False))
            )
        if not has and self.display_mode in ("vectors", "both"):
            self.display_mode = "points"
            # Keep Density quiet if armed — only fall back Draw, not the hide.
        # Chrome follows effective view (Density quiet → None) without
        # rewriting global display_mode.
        mode = self._effective_draw_mode()
        mapping = {
            "points": self.btn_draw_points,
            "vectors": self.btn_draw_vectors,
            "both": self.btn_draw_both,
            "none": self.btn_draw_none,
        }
        btn = mapping.get(mode, self.btn_draw_points)
        if mode != "none" and not btn.isEnabled():
            self.display_mode = "points"
            # Do not clear Density quiet here — disabled Vectors must not
            # re-show excavation symbols while Density is hiding them.
            if not (
                getattr(self, "_density_quiet", False)
                and (
                    getattr(self, "_view_mode", None) == "density"
                    or getattr(self, "density_on", False)
                )
            ):
                mode = "points"
            else:
                mode = "none"
        self._check_draw_button(mode)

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

    def _sync_density_grid_overlay_to(self, overlay):
        """Density grid (Phase 2): push cells onto a Plan overlay (main or Zoom)."""
        if overlay is None or not hasattr(overlay, "set_density_grid"):
            return
        chk = getattr(self, "chk_dens_grid", None)
        on = bool(chk is not None and chk.isChecked() and self.density_on)
        cells = getattr(self, "_density_grid_cells", None) if on else None
        show_vals = bool(
            getattr(self, "chk_dens_grid_values", None)
            and self.chk_dens_grid_values.isChecked()
        )
        overlay.set_density_grid(cells if on else None, show_values=show_vals)

    def on_plan_axis_flip_changed(self, prev_plan_flip=None):
        """Flip pipeline: capture views → inherit flags → CRS/layers → restore.

        View math lives in ``flip_view`` (data ↔ map). This method only
        orchestrates dock layers / LOD. Flip must not yank a user zoom to far.
        """
        plan = getattr(self, "plan", None)
        if plan is None:
            return
        flip_x = bool(getattr(plan, "flip_h", False))
        flip_y = bool(getattr(plan, "flip_v", False))
        longp = getattr(self, "longp", None)
        transp = getattr(self, "transp", None)
        # Plan flags are already new after the toggle — capture with previous.
        if prev_plan_flip is not None:
            prev_h, prev_v = bool(prev_plan_flip[0]), bool(prev_plan_flip[1])
        else:
            prev_h, prev_v = flip_x, flip_y
        _ph, _pv, plan_active = FV.pane_flip_flags(plan)
        saved = {}
        snap = FV.capture_view(
            plan, flip_h=prev_h, flip_v=prev_v, active=plan_active
        )
        if snap is not None:
            saved[id(plan)] = snap
        for pane in (longp, transp):
            # Section flags still match the canvas until set_axis_flip below.
            snap = FV.capture_view(pane)
            if snap is not None:
                saved[id(pane)] = snap
        # 1) Propagate site X/Y → section H only (never flip Z).
        long_h, long_v = FV.section_flip_axes(
            flip_x,
            flip_y,
            "long",
            h_axis=getattr(longp, "h_axis", "x") if longp is not None else "x",
        )
        trans_h, trans_v = FV.section_flip_axes(
            flip_x,
            flip_y,
            "trans",
            h_axis=getattr(transp, "h_axis", "y") if transp is not None else "y",
        )
        if longp is not None and hasattr(longp, "set_axis_flip"):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                longp.set_axis_flip(flip_h=long_h, flip_v=long_v, apply=False)
        if transp is not None and hasattr(transp, "set_axis_flip"):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                transp.set_axis_flip(flip_h=trans_h, flip_v=trans_v, apply=False)
        # 2) Invalidate Flip CRS + baked raster caches (never clear _user_view).
        for pane in (plan, longp, transp):
            if pane is None:
                continue
            FV.invalidate_pane(pane)
        self._drop_cloud_agg_flip_only()
        # 3) Compose layers, then restore each captured view (or overview Fit).
        if self._has_point_store():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._restyle_cloud_display_layers()
        for pane in (plan, longp, transp):
            if pane is None:
                continue
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._show_pane_after_flip(pane, saved.get(id(pane)))
        # 4) LOD against restored extents (near stays near when zoomed).
        if self._has_point_store():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._refresh_cloud_lod_views(refresh_canvas=False)
            for pane in (plan, longp, transp):
                if pane is None:
                    continue
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    pane.show_layer(
                        self._pane_layers(pane),
                        adaptive=False,
                        fit_from=self._pane_fit_layers(pane),
                    )
        # 5) Open Zoom windows: same Flip contract (capture → compose → restore).
        for pane in (plan, longp, transp):
            if pane is not None:
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self._sync_zoom_axis_flip(pane)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            self._touch_state()

    def _show_pane_after_flip(self, pane, snap=None):
        """Compose dock layers + Flip CRS; ``flip_view.restore_view`` or Fit."""
        if pane is None:
            return
        layers = list(self._pane_layers(pane) or [])
        fit_from = list(self._pane_fit_layers(pane) or [])
        pane.show_layer(layers, adaptive=False, fit_from=fit_from or layers)
        if FV.restore_view(pane, snap):
            return
        # Overview only when there was no user zoom to restore.
        ext = None
        if self._has_point_store():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ext = self._cloud_fit_extent_for_pane(pane)
        if ext is None or ext.isEmpty():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                ext = L.padded_data_extent(fit_from or layers)
        if ext is not None and not ext.isEmpty():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                pane.canvas.fit_data_extent(pane._fit_extent_for_canvas(ext))
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            pane.canvas._user_view = False
            pane.overlay.update()

    def _propagate_plan_axis_flip(self, apply=True):
        """Back-compat for session restore / Reset — prefer ``on_plan_axis_flip_changed``."""
        plan = getattr(self, "plan", None)
        if plan is None:
            return
        if apply:
            self.on_plan_axis_flip_changed()
            return
        flip_x = bool(getattr(plan, "flip_h", False))
        flip_y = bool(getattr(plan, "flip_v", False))
        longp = getattr(self, "longp", None)
        transp = getattr(self, "transp", None)
        long_h, long_v = FV.section_flip_axes(
            flip_x,
            flip_y,
            "long",
            h_axis=getattr(longp, "h_axis", "x") if longp is not None else "x",
        )
        trans_h, trans_v = FV.section_flip_axes(
            flip_x,
            flip_y,
            "trans",
            h_axis=getattr(transp, "h_axis", "y") if transp is not None else "y",
        )
        if longp is not None and hasattr(longp, "set_axis_flip"):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                longp.set_axis_flip(flip_h=long_h, flip_v=long_v, apply=False)
        if transp is not None and hasattr(transp, "set_axis_flip"):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                transp.set_axis_flip(flip_h=trans_h, flip_v=trans_v, apply=False)

    def _sync_zoom_axis_flip(self, pane):
        """Push Flip H/V from a main pane onto its open Zoom clone."""
        key = id(pane)
        win = getattr(self, "_zoom_windows", {}).get(key)
        if win is None:
            return
        zp = getattr(win, "pane", None)
        if zp is None or not hasattr(zp, "set_axis_flip"):
            return
        # Capture → invalidate → compose → restore (same Flip view contract).
        snap = FV.capture_view(zp)
        FV.invalidate_pane(zp)
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            zp.set_axis_flip(
                flip_h=bool(getattr(pane, "flip_h", False)),
                flip_v=bool(getattr(pane, "flip_v", False)),
                apply=False,
            )
            zp._sync_overlay_flip()
        if self._has_point_store():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._wire_cloud_zoom_extents(win)
                self._sync_cloud_zoom_window(
                    win, preserve_extent=True, force_far=False
                )
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                FV.restore_view(zp, snap)
        else:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                layers = list(self._pane_layers(pane) or [])
                fit = list(self._pane_fit_layers(pane) or [])
                win.reload(layers, None, fit_from=fit)
                zp.show_layer(
                    layers, adaptive=False, fit_from=fit or layers
                )
                FV.restore_view(zp, snap)

    def _sync_zoom_profile_section_marks(self, src_pane, zoom_pane):
        """Copy Plan corridor / LONG·TRANS A/B marks onto a Zoom overlay."""
        if src_pane is None or zoom_pane is None:
            return
        src_ov = getattr(src_pane, "overlay", None)
        zo = getattr(zoom_pane, "overlay", None)
        if src_ov is None or zo is None:
            return
        role = str(getattr(src_pane, "pane_role", "") or "")
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if role == "plan" and hasattr(zo, "set_profile_corridor"):
                zo.set_profile_corridor(
                    getattr(src_ov, "_profile_poly", None),
                    a=getattr(src_ov, "_profile_a", None),
                    b=getattr(src_ov, "_profile_b", None),
                )
            elif hasattr(zo, "set_profile_section_marks"):
                zo.set_profile_section_marks(
                    getattr(src_ov, "_profile_section_marks", None)
                )

    def _open_zoom(self, pane):
        # Same visible stack as the main pane — never inject points when Draw is None.
        layers = list(self._pane_layers(pane) or [])
        fit = list(self._pane_fit_layers(pane) or [])
        if not layers and not fit:
            return
        key = id(pane)
        win = self._zoom_windows.get(key)
        try:
            alive = win is not None
        except (AttributeError, RuntimeError, TypeError, ValueError):
            alive = False
        if alive:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                if self._has_point_store():
                    self._wire_cloud_zoom_extents(win)
                    win.sync_from_dock(rebuild_chips=True)
                    self._sync_cloud_zoom_window(win, preserve_extent=False)
                    # Clone main view after cloud layers are in place.
                    QTimer.singleShot(
                        60, lambda sc=pane.canvas, w=win: w._clone_view(sc)
                    )
                else:
                    win.reload(layers, pane.canvas, fit_from=fit)
                    win.sync_from_dock(rebuild_chips=True)
                zp = getattr(win, "pane", None)
                self._wire_pane_hover(zp)
                self._wire_pane_point_click(zp)
                if pane is getattr(self, "plan", None):
                    self._sync_density_grid_overlay_to(
                        getattr(zp, "overlay", None)
                    )
                self._sync_zoom_profile_section_marks(pane, zp)
                xyz = getattr(self, "_selected_xyz", None)
                if xyz is not None:
                    self._apply_selection_marks(xyz)
                win.show()
                win.raise_()
                win.activateWindow()
                return
        win = ZoomWindow(pane, layers, parent=self)
        self._zoom_windows[key] = win
        # Constructor reload() has no fit_from — apply empty-stack framing now.
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            if self._has_point_store():
                self._wire_cloud_zoom_extents(win)
                self._sync_cloud_zoom_window(win, preserve_extent=False)
                QTimer.singleShot(
                    60, lambda sc=pane.canvas, w=win: w._clone_view(sc)
                )
            else:
                win.reload(layers, pane.canvas, fit_from=fit)
        zp = getattr(win, "pane", None)
        self._wire_pane_hover(zp)
        self._wire_pane_point_click(zp)
        if pane is getattr(self, "plan", None):
            self._sync_density_grid_overlay_to(getattr(zp, "overlay", None))
        self._sync_zoom_profile_section_marks(pane, zp)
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
                if self._has_point_store():
                    # Own far/near from the Zoom canvas — do not clone main LOD.
                    self._wire_cloud_zoom_extents(win)
                    self._sync_cloud_zoom_window(win, preserve_extent=True)
                else:
                    layers = list(self._pane_layers(pane) or [])
                    fit = list(self._pane_fit_layers(pane) or [])
                    win.reload(layers, None, fit_from=fit)
                if pane is getattr(self, "plan", None):
                    zp = getattr(win, "pane", None)
                    self._sync_density_grid_overlay_to(
                        getattr(zp, "overlay", None)
                    )
            kept[key] = win
        self._zoom_windows = kept

    def _refresh_canvases(self):
        # Profile sections live in U/V. Re-fit LONG/TRANS only on a one-shot
        # pending flag (A/B/Wide/mode) — not on every LOD tick, or wheel zoom
        # is undone and _user_view resets to the far overview rule.
        # Gate on engaged+ready: A/B kept after leaving Profile must not lock
        # the corridor frame into Refits / Density / idle.
        #
        # Adaptive Frame must NOT reframe here: LOD refresh after pan/wheel
        # calls this path and would yank the view back to the filter fit.
        # Filter changes call ``_reframe_for_adaptive_filter`` separately.
        prof_active = self._profile_active()
        refit = bool(
            prof_active and getattr(self, "_profile_refit_pending", False)
        )
        # Site re-fit after leaving Profile is done by `_refit_site_section_frames`
        # (store-aware). Do not adaptive-fit here — lean/far would fall back to
        # union_extent(refits) and yank the frame.
        if refit:
            self._profile_refit_pending = False
        # Push the current draw stack without changing the axis frame.
        self.plan.show_layer(
            self._pane_layers(self.plan),
            adaptive=False,
            fit_from=self._pane_fit_layers(self.plan),
        )
        self.longp.show_layer(
            self._pane_layers(self.longp),
            adaptive=False,
            fit_from=self._pane_fit_layers(self.longp),
        )
        self.transp.show_layer(
            self._pane_layers(self.transp),
            adaptive=False,
            fit_from=self._pane_fit_layers(self.transp),
        )
        did_reframe = False
        if refit:
            for pane in (self.longp, self.transp):
                ext = self._adaptive_extent_for_pane(pane)
                if ext is not None and not ext.isEmpty():
                    self._force_pane_extent(pane, ext)
                    did_reframe = True
        # Planar X/Y → whole metres on all three panes (fixes section fringes
        # when the view still hugged a fractional cloud). Skips user zoom/pan.
        for pane in (self.plan, self.longp, self.transp):
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._ensure_whole_metre_frame(pane)
        # Profile corridor refit changed the overview — refresh far/near after
        # without re-entering this method (refresh_canvas=False).
        if did_reframe and self._has_point_store():
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self._refresh_cloud_lod_views(refresh_canvas=False)
        self._refresh_zooms()

    def open_3d(self):
        with _qgis_busy(t("busy.view3d")):
            cloud, mask = self._store_payload_for_3d()
            view3d.open_3d_view(
                self.iface,
                self.source,
                parent=self,
                group_field=self.group_field,
                display_mode=self._draw_mode_for_3d(),
                arrow_size=self.arrow_size,
                refits=self._refit_payload_for_3d(),
                structures=self._structure_payload_for_3d(),
                point_cloud=cloud,
                cloud_mask=mask,
                max_points=self._display_point_cap(),
                **self._vector_draw_kwargs(),
                **self._size_kwargs_for_3d(),
            )
