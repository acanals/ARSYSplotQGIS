"""ARSYSplotQGIS system messages → Resources bottom line.

Single channel for non-interactive Info / Success / Warning / Error notices.
Colours match QGIS ``QgsMessageBar`` (Info / Success / Warning / Critical).
The dock queues chained notices so each one is shown for its full TTL.
"""

from __future__ import annotations

import html as html_lib
from contextlib import suppress

# QGIS QgsMessageBarItem styles (qgsmessagebaritem.cpp).
RESOURCES_MSG_STYLES = {
    "info": {
        "bg": "#e7f5fe",
        "ink": "#2554a1",
        "border": "#b9cfe4",
        "label": "Info",
    },
    "success": {
        "bg": "#dff0d8",
        "ink": "#000000",
        "border": "#8e998a",
        "label": "Success",
    },
    "warning": {
        "bg": "#ffc800",
        "ink": "#000000",
        "border": "#e0aa00",
        "label": "Warning",
    },
    "error": {
        "bg": "#d65253",
        "ink": "#ffffff",
        "border": "#9b3d3d",
        "label": "Error",
    },
}

# Aliases → canonical level.
_LEVEL_ALIASES = {
    "info": "info",
    "information": "info",
    "success": "success",
    "ok": "success",
    "warning": "warning",
    "warn": "warning",
    "error": "error",
    "critical": "error",
    "danger": "error",
}


def normalize_level(level):
    """Return canonical level name (info|success|warning|error)."""
    key = str(level or "info").strip().lower()
    return _LEVEL_ALIASES.get(key, "info")


def style_for_level(level):
    """Return ``{bg, ink, border, label}`` for ``level``."""
    return dict(RESOURCES_MSG_STYLES[normalize_level(level)])


def format_notice_html(text, level="info", title=None):
    """Build one-line RichText for the Resources message strip."""
    st = style_for_level(level)
    label = str(title or st["label"] or "").strip() or st["label"]
    raw = str(text or "").strip()
    if not raw:
        return ""
    # Keep intentional HTML (e.g. See Help links); else escape plain text.
    if "<a " in raw.lower() or raw.startswith("<"):
        body = " ".join(part.strip() for part in raw.splitlines() if part.strip())
    else:
        body = html_lib.escape(" ".join(raw.split()))
    return f"<b>{html_lib.escape(label)}:</b> {body}"


def find_arsys_dock(widget):
    """Walk parents for the main ARSYSDock (has Resources message host)."""
    w = widget
    seen = set()
    for _ in range(48):
        if w is None:
            break
        wid = id(w)
        if wid in seen:
            break
        seen.add(wid)
        if (
            callable(getattr(w, "notify", None))
            and getattr(w, "_resources_status_host", None) is not None
        ):
            return w
        parent = getattr(w, "parent", None)
        w = parent() if callable(parent) else None
    return None


def plugin_notify(
    widget,
    text,
    level="info",
    title=None,
    help_frag=None,
    key=None,
    ttl_ms=None,
):
    """Route a notice to the dock Resources line. Return True if delivered."""
    dock = find_arsys_dock(widget)
    if dock is None:
        return False
    with suppress(AttributeError, RuntimeError, TypeError, ValueError):
        dock.notify(
            text,
            level=level,
            title=title,
            help_frag=help_frag,
            key=key,
            ttl_ms=ttl_ms,
        )
        return True
    return False
