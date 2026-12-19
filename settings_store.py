# -*- coding: utf-8 -*-
"""Persistent plugin preferences via QgsSettings (no extra install)."""

from __future__ import annotations

import json
from contextlib import suppress

from qgis.core import QgsSettings

PREFIX = "ARSYSplotQGIS/"
STATE_KEY = PREFIX + "state"
GEOMETRY_KEY = PREFIX + "geometry"
STATE_VERSION = 1


def _settings():
    return QgsSettings()


def load_state():
    """Return the saved state dict, or ``None``."""
    raw = _settings().value(STATE_KEY, "")
    if not raw:
        return None
    if isinstance(raw, bytes):
        with suppress(UnicodeDecodeError, TypeError, ValueError):
            raw = raw.decode("utf-8")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    # Older / double-wrapped payloads: JSON string of a JSON object.
    if isinstance(data, str):
        with suppress(TypeError, ValueError, json.JSONDecodeError):
            data = json.loads(data)
    if not isinstance(data, dict):
        return None
    return data


def save_state(data):
    """Persist ``data`` (dict). Empty / None clears the key."""
    s = _settings()
    if not data:
        s.remove(STATE_KEY)
        return
    payload = dict(data)
    payload["v"] = STATE_VERSION
    try:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return
    s.setValue(STATE_KEY, text)


def load_geometry():
    """Return saved window geometry ``QByteArray``, or ``None``."""
    raw = _settings().value(GEOMETRY_KEY, None)
    if raw is None:
        return None
    with suppress(TypeError, ValueError):
        from qgis.PyQt.QtCore import QByteArray

        if isinstance(raw, QByteArray):
            return raw if not raw.isEmpty() else None
        if isinstance(raw, (bytes, bytearray)):
            ba = QByteArray(bytes(raw))
            return ba if not ba.isEmpty() else None
        if isinstance(raw, str) and raw:
            ba = QByteArray.fromBase64(raw.encode("ascii"))
            return ba if not ba.isEmpty() else None
    return None


def save_geometry(geometry):
    """Store window geometry ``QByteArray``."""
    s = _settings()
    if geometry is None:
        s.remove(GEOMETRY_KEY)
        return
    with suppress(TypeError, ValueError, AttributeError):
        from qgis.PyQt.QtCore import QByteArray

        if isinstance(geometry, QByteArray):
            s.setValue(GEOMETRY_KEY, geometry)
        else:
            s.setValue(GEOMETRY_KEY, QByteArray(bytes(geometry)))


def source_path_from_state(state):
    """Absolute path of the last import/sample file, or ``''``."""
    if not isinstance(state, dict):
        return ""
    src = state.get("source") or {}
    if not isinstance(src, dict):
        return ""
    path = str(src.get("path") or "").strip()
    return path


def last_source_available(state=None):
    """True when Last can reload a file that still exists on disk."""
    import os

    if state is None:
        state = load_state()
    path = source_path_from_state(state)
    return bool(path and os.path.isfile(path))
