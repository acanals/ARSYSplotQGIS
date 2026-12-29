"""Read-only information window for the loaded point file or layer.

Keeps dock.py from growing: the General → File info button only collects
current workspace state and opens this dialog. CRS is shown first.
"""
from __future__ import annotations

import html
import math
import os
from contextlib import suppress
from datetime import datetime

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsProject,
    QgsUnitTypes,
    QgsWkbTypes,
)
from qgis.PyQt.QtGui import QFont
from qgis.PyQt.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

from .i18n_ui import fmt_int, t


def _yes_no(flag):
    return t("file_info.yes") if flag else t("file_info.no")


def _fmt_num(value, digits=3):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if math.isnan(number):
        return "—"
    return f"{number:.{digits}f}"


def _fmt_span(pair):
    if not pair:
        return "—"
    lo, hi = pair
    return f"{_fmt_num(lo)} … {_fmt_num(hi)}  (Δ {_fmt_num(float(hi) - float(lo))})"


def _fmt_bytes(size):
    try:
        n = int(size)
    except (TypeError, ValueError):
        return "—"
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.2f} MB"


def _fmt_mtime(path):
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return "—"
    return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M")


def _crs_of(obj):
    if obj is None:
        return QgsCoordinateReferenceSystem()
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        crs = obj.crs()
        if crs is not None:
            return crs
    return QgsCoordinateReferenceSystem()


def _crs_rows(crs, prefix=""):
    valid = bool(crs is not None and crs.isValid())
    auth = ""
    desc = ""
    proj = ""
    wkt = ""
    units = "—"
    geographic = False
    if valid:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            auth = str(crs.authid() or "")
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            desc = str(crs.description() or "")
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            proj = str(crs.toProj() or "")
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            wkt = str(crs.toWkt() or "")
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            units = str(QgsUnitTypes.toString(crs.mapUnits()) or "—")
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            geographic = bool(crs.isGeographic())
    kind = t("file_info.crs_unknown")
    if valid and geographic:
        kind = t("file_info.crs_geographic")
    elif valid:
        kind = t("file_info.crs_projected")
    return [
        (prefix + t("file_info.crs_authid"), auth or t("file_info.crs_no_authid")),
        (prefix + t("file_info.crs_name"), desc or "—"),
        (prefix + t("file_info.crs_valid"), _yes_no(valid)),
        (prefix + t("file_info.crs_kind"), kind if valid else "—"),
        (prefix + t("file_info.crs_units"), units if valid else "—"),
        (prefix + t("file_info.crs_proj"), proj or "—"),
        (prefix + t("file_info.crs_wkt"), wkt or "—"),
    ]


def _peek_csv(path):
    encoding = ""
    delimiter = ""
    header = ""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(4096)
    except OSError:
        return encoding, delimiter, header
    text = None
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            text = raw.decode(enc)
            encoding = enc
            break
        except UnicodeDecodeError:
            continue
    if not text:
        return encoding, delimiter, header
    first = text.splitlines()[0] if text.splitlines() else ""
    header = first.strip()
    counts = {sep: first.count(sep) for sep in ("|", ";", ",", "\t")}
    delimiter = max(counts, key=counts.get) if first else ""
    if delimiter == "\t":
        delimiter = "TAB"
    return encoding, delimiter, header


def _source_kind(dock, path):
    remembered = getattr(dock, "_remembered_source", None)
    kind = ""
    if isinstance(remembered, dict):
        kind = str(remembered.get("kind") or "")
        remembered_path = str(remembered.get("path") or "")
        if (
            remembered_path
            and path
            and os.path.abspath(remembered_path) != os.path.abspath(path)
        ):
            kind = ""
    ext = os.path.splitext(path)[1].lower() if path else ""
    if ext == ".gpkg":
        return t("file_info.kind_gpkg")
    if kind == "sample":
        return t("file_info.kind_sample")
    if kind == "import" and ext in (".xlsx", ".ods", ".xls"):
        return t("file_info.kind_sheet")
    if kind == "import":
        return t("file_info.kind_csv")
    if getattr(dock, "_source_backend", None) is not None:
        return t("file_info.kind_layer")
    if ext in (".csv", ".txt"):
        return t("file_info.kind_csv")
    if ext in (".xlsx", ".ods", ".xls"):
        return t("file_info.kind_sheet")
    if path:
        return t("file_info.kind_file")
    return t("file_info.kind_layer")


def _field_names(layer):
    names = []
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        names = [f.name() for f in layer.fields()]
    return names


def _has_all(names, keys):
    have = set(names)
    return all(key in have for key in keys)


def _finite_pairs(cloud, xa, ya, za):
    if cloud is None:
        return 0
    xs = getattr(cloud, xa, None)
    ys = getattr(cloud, ya, None)
    zs = getattr(cloud, za, None)
    if xs is None or ys is None:
        return 0
    n = 0
    try:
        import numpy as np

        ok = np.isfinite(xs) & np.isfinite(ys)
        if zs is not None:
            ok = ok & np.isfinite(zs)
        n = int(ok.sum())
    except (TypeError, ValueError, AttributeError):
        n = 0
    return n


def _extent_from_cloud(cloud):
    if cloud is None:
        return None
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        ext = cloud.extent()
        if ext:
            return ext
    return None


def _extent_from_arrays_raw(cloud):
    """True min/max without the ±0.5 pad used by PointCloudStore.extent()."""
    if cloud is None or getattr(cloud, "n", 0) < 1:
        return None
    try:
        import numpy as np

        return {
            "x": (float(np.min(cloud.x)), float(np.max(cloud.x))),
            "y": (float(np.min(cloud.y)), float(np.max(cloud.y))),
            "z": (float(np.min(cloud.z)), float(np.max(cloud.z))),
        }
    except (TypeError, ValueError, AttributeError):
        return _extent_from_cloud(cloud)


def _local_grid_warning(crs, extent):
    if crs is None or not crs.isValid() or not extent:
        return ""
    geographic = False
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        geographic = bool(crs.isGeographic())
    if geographic:
        return t("file_info.warn_geographic")
    try:
        xs = extent["x"]
        ys = extent["y"]
        localish = max(abs(xs[0]), abs(xs[1]), abs(ys[0]), abs(ys[1])) < 10000
    except (KeyError, TypeError, ValueError, IndexError):
        return ""
    auth = ""
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        auth = str(crs.authid() or "")
    desc = ""
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        desc = str(crs.description() or "")
    projected_named = bool(auth) and not auth.upper().startswith("LOCAL")
    if localish and projected_named and "ARSYS site metres" not in desc:
        return t("file_info.warn_local_vs_projected", crs=auth or desc)
    return ""


def collect_source_info(dock):
    """Build a structured report for the currently loaded point source."""
    layer = getattr(dock, "source", None)
    cloud = getattr(dock, "_point_cloud", None)
    path = ""
    label = ""
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        label = str(getattr(dock, "lbl_file", None).text() or "")
    if layer is not None:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            path = str(layer.customProperty("arsysplotqgis_file") or "")
        if not path:
            remembered = getattr(dock, "_remembered_source", None)
            if isinstance(remembered, dict):
                path = str(remembered.get("path") or "")
        if not path:
            backend = getattr(dock, "_source_backend", None)
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                path = str((backend.source() if backend is not None else "") or "")
        if not path:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                path = str(layer.source() or "")
    names = _field_names(layer) if layer is not None else []
    crs = _crs_of(layer)
    project_crs = QgsCoordinateReferenceSystem()
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        project_crs = QgsProject.instance().crs()
    extent = _extent_from_arrays_raw(cloud)
    total = int(getattr(dock, "_source_point_total", 0) or 0)
    if cloud is not None and getattr(cloud, "n", 0):
        total = int(cloud.n)
    visible = total
    mask = getattr(dock, "_cloud_mask", None)
    if cloud is not None and mask is not None:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            visible = int(cloud.visible_count(mask) or 0)
    nvec = 0
    if layer is not None:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            nvec = int(layer.customProperty("arsysplotqgis_vectors") or 0)
    if cloud is not None and cloud.p2x is not None and cloud.p3x is not None:
        nvec = _finite_pairs(cloud, "p2x", "p2y", "p2z")
        nvec_p3 = _finite_pairs(cloud, "p3x", "p3y", "p3z")
        nvec = min(nvec, nvec_p3) if nvec_p3 or nvec else nvec
    lean = False
    if layer is not None:
        lean = str(layer.customProperty("arsysplotqgis_lean") or "") in ("1", "true", "True")
    backend = getattr(dock, "_source_backend", None)
    geom = "—"
    if layer is not None:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            geom = str(QgsWkbTypes.displayString(layer.wkbType()) or "—")
    file_exists = bool(path) and os.path.isfile(path)
    encoding = delimiter = header = ""
    if file_exists and os.path.splitext(path)[1].lower() in (".csv", ".txt"):
        encoding, delimiter, header = _peek_csv(path)
    mapping = getattr(dock, "_remembered_source", None)
    if not isinstance(mapping, dict):
        mapping = getattr(dock, "_import_mapping_lean", None)
    if not isinstance(mapping, dict):
        mapping = {}
    size_fields = getattr(dock, "_size_fields", None)
    group_field = str(getattr(dock, "group_field", "") or "")
    groups = []
    if cloud is not None:
        groups = list(getattr(cloud, "group_labels", ()) or ())
    style_path = ""
    book = getattr(dock, "_style_book", None)
    if isinstance(book, dict):
        style_path = str(book.get("path") or "")
    warning = _local_grid_warning(crs, extent)

    crs_section = _crs_rows(crs)
    crs_section.append(
        (t("file_info.crs_project"), _crs_label(project_crs))
    )
    if warning:
        crs_section.append((t("file_info.crs_note"), warning))

    source_rows = [
        (t("file_info.label"), label or "—"),
        (t("file_info.kind"), _source_kind(dock, path)),
        (t("file_info.path"), path or "—"),
        (t("file_info.file_exists"), _yes_no(file_exists) if path else "—"),
        (
            t("file_info.file_size"),
            _fmt_bytes(os.path.getsize(path)) if file_exists else "—",
        ),
        (t("file_info.file_mtime"), _fmt_mtime(path) if file_exists else "—"),
        (t("file_info.layer_name"), str(layer.name()) if layer is not None else "—"),
        (t("file_info.geometry"), geom),
        (t("file_info.lean"), _yes_no(lean)),
        (
            t("file_info.backend"),
            str(backend.name()) if backend is not None else "—",
        ),
    ]
    if encoding:
        source_rows.extend(
            [
                (t("file_info.encoding"), encoding),
                (t("file_info.delimiter"), delimiter or "—"),
                (t("file_info.header"), header or "—"),
            ]
        )

    map_rows = []
    for key, label in (
        ("x", t("file_info.map_x")),
        ("y", t("file_info.map_y")),
        ("z", t("file_info.map_z")),
        ("p2x", t("file_info.map_p2x")),
        ("p2y", t("file_info.map_p2y")),
        ("p2z", t("file_info.map_p2z")),
        ("p3x", t("file_info.map_p3x")),
        ("p3y", t("file_info.map_p3y")),
        ("p3z", t("file_info.map_p3z")),
        ("orient", t("file_info.map_orient")),
        ("pendent", t("file_info.map_pendent")),
        ("sheet", t("file_info.map_sheet")),
    ):
        value = str(mapping.get(key) or "").strip()
        if value:
            map_rows.append((label, value))

    count_rows = [
        (t("file_info.points_total"), fmt_int(total)),
        (t("file_info.points_visible"), fmt_int(visible)),
        (t("file_info.vectors"), fmt_int(nvec)),
        (t("file_info.fields_n"), fmt_int(len(names))),
        (
            t("file_info.has_p1"),
            _yes_no(
                _has_all(names, ("p1x", "p1y"))
                or (cloud is not None and getattr(cloud, "x", None) is not None)
            ),
        ),
        (
            t("file_info.has_p2"),
            _yes_no(
                _has_all(names, ("p2x", "p2y", "p2z"))
                or (cloud is not None and cloud.p2x is not None)
            ),
        ),
        (
            t("file_info.has_p3"),
            _yes_no(
                _has_all(names, ("p3x", "p3y", "p3z"))
                or (cloud is not None and cloud.p3x is not None)
            ),
        ),
        (
            t("file_info.has_g"),
            _yes_no(
                _has_all(names, ("G_orientacio", "G_pendent"))
                or (cloud is not None and cloud.g_orient is not None)
            ),
        ),
        (
            t("file_info.has_size"),
            _yes_no(bool(size_fields) or (cloud is not None and cloud.size_llarg is not None)),
        ),
        (t("file_info.has_quadre"), _yes_no(any(n.lower() in ("quadre", "square") for n in names))),
        (t("file_info.group_field"), group_field or "—"),
        (t("file_info.group_n"), fmt_int(len(groups))),
    ]

    extent_rows = []
    if extent:
        extent_rows = [
            (t("file_info.extent_x"), _fmt_span(extent.get("x"))),
            (t("file_info.extent_y"), _fmt_span(extent.get("y"))),
            (t("file_info.extent_z"), _fmt_span(extent.get("z"))),
        ]
    else:
        extent_rows = [(t("file_info.extent_x"), "—")]

    field_rows = []
    if layer is not None:
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            for field in layer.fields():
                field_rows.append((field.name(), str(field.typeName() or "")))

    overlay_rows = [
        (
            t("file_info.refits"),
            _overlay_text(
                getattr(dock, "_refit_path", ""),
                getattr(dock, "_refit_records", None),
            ),
        ),
        (
            t("file_info.structures"),
            _overlay_text(
                getattr(dock, "_structure_path", ""),
                getattr(dock, "_structure_records", None),
            ),
        ),
        (t("file_info.colours"), style_path or "—"),
    ]

    sections = [
        (t("file_info.sec_crs"), crs_section),
        (t("file_info.sec_source"), source_rows),
    ]
    if map_rows:
        sections.append((t("file_info.sec_mapping"), map_rows))
    sections.extend(
        [
            (t("file_info.sec_counts"), count_rows),
            (t("file_info.sec_extent"), extent_rows),
            (t("file_info.sec_fields"), field_rows or [(t("file_info.fields_n"), "0")]),
            (t("file_info.sec_overlays"), overlay_rows),
        ]
    )
    return {
        "crs_authid": (crs.authid() if crs is not None and crs.isValid() else "") or "",
        "crs_name": (crs.description() if crs is not None and crs.isValid() else "") or "",
        "warning": warning,
        "sections": sections,
    }


def _crs_label(crs):
    if crs is None or not crs.isValid():
        return "—"
    auth = str(crs.authid() or "").strip()
    desc = str(crs.description() or "").strip()
    if auth and desc:
        return f"{auth} — {desc}"
    return auth or desc or "—"


def _overlay_text(path, records):
    n = 0
    with suppress(TypeError, ValueError):
        n = len(records or [])
    path = str(path or "").strip()
    if n < 1 and not path:
        return t("file_info.none_loaded")
    if path:
        return t("file_info.overlay_fmt", n=fmt_int(n), path=path)
    return t("file_info.overlay_n", n=fmt_int(n))


def report_plain(info):
    lines = [t("title.file_info"), ""]
    for title, rows in info.get("sections") or []:
        lines.append(title)
        for key, value in rows:
            lines.append(f"  {key}: {value}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def report_html(info):
    parts = [
        "<html><body style='font-family:sans-serif; font-size:12px; color:#1a1816;'>",
        f"<h2 style='margin:0 0 8px 0;'>{html.escape(t('title.file_info'))}</h2>",
        f"<p style='color:#5a554e; margin:0 0 10px 0;'>{html.escape(t('file_info.lead'))}</p>",
    ]
    first = True
    for title, rows in info.get("sections") or []:
        box = (
            "border-left:3px solid #b5651d; background:#faf7f2; padding:8px 10px; margin:0 0 12px 0;"
            if first
            else "margin:0 0 12px 0;"
        )
        first = False
        parts.append(f"<div style='{box}'>")
        parts.append(f"<h3 style='margin:0 0 6px 0;'>{html.escape(str(title))}</h3>")
        parts.append("<table cellspacing='0' cellpadding='3' style='width:100%;'>")
        for key, value in rows:
            parts.append(
                "<tr>"
                f"<td style='vertical-align:top; color:#5a554e; width:38%;'>{html.escape(str(key))}</td>"
                f"<td style='vertical-align:top;'><code>{html.escape(str(value))}</code></td>"
                "</tr>"
            )
        parts.append("</table></div>")
    parts.append("</body></html>")
    return "".join(parts)


def show_source_info(parent, dock):
    """Open the modal File info window. Returns the dialog."""
    info = collect_source_info(dock)
    dlg = QDialog(parent)
    dlg.setWindowTitle(t("title.file_info"))
    dlg.resize(680, 620)
    lay = QVBoxLayout(dlg)
    browser = QTextBrowser(dlg)
    browser.setOpenExternalLinks(False)
    font = QFont(browser.font())
    font.setPointSize(10)
    browser.setFont(font)
    browser.setHtml(report_html(info))
    lay.addWidget(browser, 1)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    copy_btn = QPushButton(t("file_info.copy"))
    buttons.addButton(copy_btn, QDialogButtonBox.ButtonRole.ActionRole)

    def _copy():
        clip = QApplication.clipboard()
        if clip is not None:
            clip.setText(report_plain(info))

    copy_btn.clicked.connect(_copy)
    buttons.rejected.connect(dlg.reject)
    close_btn = buttons.button(QDialogButtonBox.StandardButton.Close)
    if close_btn is not None:
        close_btn.clicked.connect(dlg.accept)
    lay.addWidget(buttons)
    exec_fn = getattr(dlg, "exec", None) or getattr(dlg, "exec_", None)
    exec_fn()
    return dlg
