# -*- coding: utf-8 -*-
"""ARSYSplotQGIS workspace package: Write / Read GeoPackage.

A ``.gpkg`` holds:
- layer ``points`` — PointZ excavation table (full attributes)
- table ``arsys_meta`` — key/value (format version, session JSON, optional
  embedded ``.refits`` / ``.structures`` text for round-trip)

Not a QGIS ``.qgz`` project. Complements Last (CSV path in QgsSettings) and
To QGIS (memory layers on the open project).
"""
from __future__ import annotations

from contextlib import suppress
import json
import os
import sqlite3
import tempfile

from qgis.core import (
    QgsCoordinateTransformContext,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayer,
)

FORMAT_VERSION = 1
LAYER_POINTS = "points"
META_TABLE = "arsys_meta"
META_FORMAT = "format_version"
META_SESSION = "session"
META_REFITS = "refits_text"
META_STRUCTURES = "structures_text"
# Literal SQL only: SQLite cannot bind table names, and Bandit B608 flags
# string-built queries even when the identifier is a fixed constant.
_SQL_META_EXISTS = (
    "SELECT name FROM sqlite_master WHERE type='table' AND name=?"
)
_SQL_CREATE_META = (
    "CREATE TABLE IF NOT EXISTS arsys_meta ("
    "key TEXT PRIMARY KEY NOT NULL, value TEXT)"
)
_SQL_UPSERT_META = (
    "INSERT OR REPLACE INTO arsys_meta (key, value) VALUES (?, ?)"
)
_SQL_SELECT_META = "SELECT key, value FROM arsys_meta"


class WorkspaceGpkgError(ValueError):
    """User-facing write / read error."""


def _ensure_gpkg_path(path):
    path = str(path or "").strip()
    if not path:
        raise WorkspaceGpkgError("path required")
    if not path.lower().endswith(".gpkg"):
        path = path + ".gpkg"
    return path


def refits_text_from_records(records):
    """Serialize loaded refit records to ``*.refits`` pipe text."""
    if not records:
        return ""
    lines = ["id|name|points"]
    for rec in records:
        rid = rec.get("id")
        name = str(rec.get("name") or "").strip()
        pts = str(rec.get("points_text") or "").strip()
        if rid is None or not name or not pts:
            continue
        lines.append("%s|%s|%s" % (int(rid), name, pts))
    if len(lines) < 2:
        return ""
    return "\n".join(lines) + "\n"


def structures_text_from_records(records, styles=None):
    """Serialize structure records via the normal ``*.structures`` writer."""
    if not records:
        return ""
    from . import structures as ST

    fd, tmp = tempfile.mkstemp(suffix=ST.STRUCTURES_EXT)
    os.close(fd)
    try:
        ST.write_structures_file(tmp, records, styles=styles or {})
        with open(tmp, "r", encoding="utf-8") as fh:
            return fh.read()
    except ST.StructuresError:
        return ""
    finally:
        with suppress(OSError):
            os.unlink(tmp)


def write_temp_overlay(text, suffix):
    """Write embedded overlay text to a temp file; return path (caller may keep)."""
    text = str(text or "")
    if not text.strip():
        return ""
    fd, path = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        if not text.endswith("\n"):
            fh.write("\n")
    return path


def _writer_error(result):
    """Normalize writeAsVectorFormatV3 / V2 return to (code, message)."""
    if result is None:
        return -1, "write failed"
    if isinstance(result, tuple):
        code = result[0]
        msg = result[1] if len(result) > 1 else ""
        return code, str(msg or "")
    return int(result), ""


def _write_vector_layer(layer, path, layer_name, overwrite_file):
    if layer is None or not layer.isValid():
        raise WorkspaceGpkgError("points layer is missing or invalid")
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = layer_name
    options.fileEncoding = "UTF-8"
    if overwrite_file:
        action = getattr(
            QgsVectorFileWriter, "CreateOrOverwriteFile", None
        )
    else:
        action = getattr(
            QgsVectorFileWriter, "CreateOrOverwriteLayer", None
        )
    if action is not None:
        options.actionOnExistingFile = action

    transform = QgsCoordinateTransformContext()
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        transform = QgsProject.instance().transformContext()

    write_v3 = getattr(QgsVectorFileWriter, "writeAsVectorFormatV3", None)
    if write_v3 is not None:
        result = write_v3(layer, path, transform, options)
    else:
        result = QgsVectorFileWriter.writeAsVectorFormat(
            layer, path, "UTF-8", layer.crs(), "GPKG",
            onlySelected=False, options=options,
        )
    code, msg = _writer_error(result)
    no_error = getattr(QgsVectorFileWriter, "NoError", 0)
    if code != no_error:
        raise WorkspaceGpkgError(msg or "could not write GeoPackage layer")


def _write_meta_table(path, session, refits_text="", structures_text=""):
    conn = sqlite3.connect(path)
    try:
        conn.execute(_SQL_CREATE_META)
        rows = [
            (META_FORMAT, str(FORMAT_VERSION)),
            (META_SESSION, json.dumps(session or {}, ensure_ascii=False)),
        ]
        if refits_text:
            rows.append((META_REFITS, refits_text))
        if structures_text:
            rows.append((META_STRUCTURES, structures_text))
        conn.executemany(_SQL_UPSERT_META, rows)
        conn.commit()
    except sqlite3.Error as exc:
        raise WorkspaceGpkgError("could not write meta table: %s" % exc) from exc
    finally:
        conn.close()


def write_workspace_gpkg(
    path,
    points_layer,
    session=None,
    refits_text="",
    structures_text="",
):
    """Write ``points`` + ``arsys_meta`` into ``path`` (creates/overwrites).

    ``points_layer`` must already hold the full feature table (caller
    materializes lean sources). ``session`` is the plugin state dict
    (same shape as ``_collect_plugin_state``).
    """
    path = _ensure_gpkg_path(path)
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        raise WorkspaceGpkgError("directory not found: %s" % parent)

    # Clear filter subset for a full dump (caller usually already did this).
    prev_subset = ""
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        prev_subset = points_layer.subsetString() or ""
        if prev_subset:
            points_layer.setSubsetString("")
    try:
        n = 0
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            n = int(points_layer.featureCount() or 0)
        if n < 1:
            raise WorkspaceGpkgError("no points to write")
        _write_vector_layer(points_layer, path, LAYER_POINTS, overwrite_file=True)
    finally:
        if prev_subset:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                points_layer.setSubsetString(prev_subset)

    payload = dict(session or {})
    # Mark package origin; Last still uses CSV mapping separately.
    src = dict(payload.get("source") or {})
    src["kind"] = "gpkg"
    src["path"] = os.path.abspath(path)
    payload["source"] = src
    # Overlay paths are replaced by embedded text on read.
    ref = dict(payload.get("refits") or {})
    ref["path"] = ""
    payload["refits"] = ref
    st = dict(payload.get("structures") or {})
    st["path"] = ""
    payload["structures"] = st

    _write_meta_table(path, payload, refits_text, structures_text)
    return path


def _read_meta_table(path):
    if not os.path.isfile(path):
        raise WorkspaceGpkgError("file not found")
    conn = sqlite3.connect(path)
    try:
        cur = conn.execute(_SQL_META_EXISTS, (META_TABLE,))
        if cur.fetchone() is None:
            return {}
        rows = conn.execute(_SQL_SELECT_META).fetchall()
    except sqlite3.Error as exc:
        raise WorkspaceGpkgError("could not read meta table: %s" % exc) from exc
    finally:
        conn.close()
    return {str(k): ("" if v is None else str(v)) for k, v in rows}


def open_points_layer(path):
    """Open the ``points`` layer from a workspace GeoPackage (OGR)."""
    path = str(path or "").strip()
    if not path or not os.path.isfile(path):
        raise WorkspaceGpkgError("file not found")
    uri = "%s|layername=%s" % (path, LAYER_POINTS)
    layer = QgsVectorLayer(uri, LAYER_POINTS, "ogr")
    if not layer.isValid():
        # Fallback: first layer in the package.
        layer = QgsVectorLayer(path, LAYER_POINTS, "ogr")
    if not layer.isValid():
        raise WorkspaceGpkgError("GeoPackage has no readable points layer")
    n = 0
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        n = int(layer.featureCount() or 0)
    if n < 1:
        raise WorkspaceGpkgError("points layer is empty")
    return layer


def read_workspace_gpkg(path):
    """Return ``(points_layer, session_dict, extras)``.

    ``extras`` may include ``refits_text`` / ``structures_text``.
    ``session_dict`` is empty when meta is missing (points-only package).
    """
    path = str(path or "").strip()
    if not path.lower().endswith(".gpkg"):
        raise WorkspaceGpkgError("file must use the .gpkg extension")
    points = open_points_layer(path)
    meta = _read_meta_table(path)
    session = {}
    raw = meta.get(META_SESSION) or ""
    if raw.strip():
        try:
            data = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise WorkspaceGpkgError("invalid session meta: %s" % exc) from exc
        if isinstance(data, dict):
            session = data
    extras = {
        "refits_text": meta.get(META_REFITS) or "",
        "structures_text": meta.get(META_STRUCTURES) or "",
        "format_version": meta.get(META_FORMAT) or "",
        "path": os.path.abspath(path),
    }
    return points, session, extras


def prepare_session_overlays(session, extras):
    """Inject temp overlay paths from embedded text into ``session``.

    Returns ``(session, temp_paths)`` — caller may delete temps later.
    """
    session = dict(session or {})
    extras = extras or {}
    temps = []

    refits_text = str(extras.get("refits_text") or "")
    if refits_text.strip():
        from . import refits as R

        tmp = write_temp_overlay(refits_text, R.REFITS_EXT)
        if tmp:
            temps.append(tmp)
            ref = dict(session.get("refits") or {})
            ref["path"] = tmp
            ref["embedded"] = True
            session["refits"] = ref

    structures_text = str(extras.get("structures_text") or "")
    if structures_text.strip():
        from . import structures as ST

        tmp = write_temp_overlay(structures_text, ST.STRUCTURES_EXT)
        if tmp:
            temps.append(tmp)
            st = dict(session.get("structures") or {})
            st["path"] = tmp
            st["embedded"] = True
            session["structures"] = st

    return session, temps
