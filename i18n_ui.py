"""UI string catalog for ARSYSplotQGIS (live UI only).

Load English (and later other locales) from ``msg/<lang>.json``.
API: ``t(key, **kwargs)`` for a single string; ``t_parts(key)`` for tip
paragraph lists (``html_tooltip(*t_parts(...))``).

**In scope:** widget labels, tooltips, Resources notify texts, dialog copy,
busy/progress captions, user-facing errors shown via notify.

**Out of scope:** help (``index.html`` / ``help_dialog``), README content,
code comments / docstrings, QGIS objectName identifiers.

**Key convention** (dotted, nested JSON)::

- ``title.*`` — window / notify titles
- ``ui.*`` — short control labels (buttons, tabs, form rows)
- ``tip.*`` — ``html_tooltip`` paragraphs (string or JSON array)
- ``busy.*`` — QGIS wait-cursor / task captions
- domain sections — ``import.*``, ``export.*``, ``density.*``, ``profile.*``,
  ``to_qgis.*``, ``layer.*``, ``vectors.*``, ``view3d.*``, ``plugin.*``, …

Optional per-file ``meta.label`` is the language name shown in the UI selector.

Missing keys in a non-English catalog fall back to ``msg/en.json``.

Check: ``python3 scripts/check_ui_catalog.py`` (literal keys + dynamic
prefixes such as ``tab.*`` / ``ui.z_step_*``).
"""

from __future__ import annotations

import json
import os
from contextlib import suppress

_PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
_MSG_DIR = os.path.join(_PLUGIN_DIR, "msg")
_catalog = {}
_en_catalog = {}
_lang = "en"


def msg_dir():
    return _MSG_DIR


def current_lang():
    return _lang


def _lookup(data, key):
    """Resolve dotted keys in a nested or flat dict."""
    if not key:
        return None
    if isinstance(data, dict) and key in data:
        return data[key]
    cur = data
    for part in str(key).split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    if isinstance(cur, dict):
        return None
    return cur


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            return raw
    except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError):
        pass
    return {}


def _ensure_en_fallback():
    global _en_catalog
    if _en_catalog:
        return
    _en_catalog = _read_json(os.path.join(_MSG_DIR, "en.json"))


def available_languages():
    """Return ``[(code, label), ...]`` for each ``msg/<code>.json`` (sorted)."""
    _ensure_en_fallback()
    out = []
    try:
        names = os.listdir(_MSG_DIR)
    except OSError:
        names = []
    for name in sorted(names):
        if not name.endswith(".json"):
            continue
        code = name[:-5].strip()
        if not code:
            continue
        data = _read_json(os.path.join(_MSG_DIR, name))
        label = None
        meta = data.get("meta") if isinstance(data, dict) else None
        if isinstance(meta, dict):
            label = meta.get("label") or meta.get("name")
        if not label:
            label = code
        out.append((code, str(label)))
    if not out:
        out = [("en", "English")]
    return out


def load(lang="en"):
    """Load ``msg/<lang>.json`` into the process catalog. Return True on success."""
    global _catalog, _lang
    _ensure_en_fallback()
    code = str(lang or "en").strip() or "en"
    path = os.path.join(_MSG_DIR, f"{code}.json")
    data = _read_json(path)
    if not data and code != "en":
        # Missing / broken locale → keep English catalog and code.
        data = dict(_en_catalog)
        code = "en"
    elif not data:
        data = dict(_en_catalog)
    _catalog = data
    _lang = code
    return bool(data)


def reload():
    """Reload the current language file from disk."""
    return load(_lang)


def _resolve(key):
    """Lookup key in active catalog, then English fallback."""
    if not _catalog:
        with suppress(Exception):
            load(_lang)
    val = _lookup(_catalog, key)
    if val is None and _lang != "en":
        _ensure_en_fallback()
        val = _lookup(_en_catalog, key)
    return val


def fmt_int(n):
    """Format an integer with the **OS** locale (thousands grouping).

    Uses ``QLocale.system()`` — not ``QLocale.c()``. The C locale is for
    data entry (decimal point ``.`` on spins); display counts follow the
    desktop language (e.g. ``12.000`` / ``12 000`` / ``12,000``).
    """
    try:
        value = int(n)
    except (TypeError, ValueError):
        return "0"
    with suppress(Exception):
        from qgis.PyQt.QtCore import QLocale

        return QLocale.system().toString(value)
    return str(value)


def t(key, default=None, **kwargs):
    """Return catalog text for ``key``, with optional ``str.format`` kwargs.

    Missing key → English fallback → ``default`` if given → the key string.
    """
    val = _resolve(key)
    if val is None:
        text = default if default is not None else str(key)
    else:
        text = str(val)
    if kwargs:
        with suppress(KeyError, ValueError, IndexError, TypeError):
            text = text.format(**kwargs)
    return text


def t_parts(key, default=None, **kwargs):
    """Return tip paragraphs for ``key`` (JSON array or single string).

    Use with ``html_tooltip(*t_parts("tip.foo"))``. Each list item is one
    tooltip paragraph. Optional ``kwargs`` are applied via ``str.format``.
    """
    val = _resolve(key)
    if val is None:
        if default is None:
            parts = [str(key)]
        elif isinstance(default, (list, tuple)):
            parts = [str(x) for x in default]
        else:
            parts = [str(default)]
    elif isinstance(val, list):
        parts = [str(x) for x in val]
    else:
        parts = [str(val)]
    if not kwargs:
        return parts
    out = []
    for part in parts:
        text = part
        with suppress(KeyError, ValueError, IndexError, TypeError):
            text = part.format(**kwargs)
        out.append(text)
    return out
