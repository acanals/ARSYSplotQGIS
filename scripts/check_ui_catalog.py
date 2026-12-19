#!/usr/bin/env python3
"""Check live-UI catalog keys: used in code vs ``msg/en.json``.

Usage (from plugin root or any cwd)::

    python3 scripts/check_ui_catalog.py

Exit codes: 0 OK, 1 missing keys, 2 catalog/IO error.

Dynamic prefixes (built at runtime, e.g. ``t(f"tab.{id}")``) are listed in
``DYNAMIC_PREFIXES`` and count as used when any leaf under that prefix exists.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
EN_JSON = PLUGIN_DIR / "msg" / "en.json"

# Runtime-built keys (literal key string never appears as t("...")).
DYNAMIC_PREFIXES = (
    "tab.",  # dock: t(f"tab.{tab_id}")
    "ui.z_step_",  # dock: t(key) from z-step tuple
    "ui.dpi_",  # export_dialog: t(key) from dpi tuple (not dpi_auto)
)

# Product / object names that may stay as code identifiers (not catalog).
# Listed for documentation only — this script does not enforce them.


def flatten(data, prefix=""):
    out = {}
    if not isinstance(data, dict):
        return out
    for key, val in data.items():
        full = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(val, dict):
            out.update(flatten(val, full))
        else:
            out[full] = val
    return out


def collect_used(py_paths):
    used = set()
    files = {}

    class Visitor(ast.NodeVisitor):
        def __init__(self, path):
            self.path = path

        def visit_Call(self, node):
            name = None
            if isinstance(node.func, ast.Name):
                name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                name = node.func.attr
            if name in ("t", "t_parts") and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                    used.add(arg0.value)
                    files.setdefault(arg0.value, set()).add(self.path.name)
            self.generic_visit(node)

    for path in py_paths:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(path))
        Visitor(path).visit(tree)
    return used, files


def covered_by_dynamic(key, used_dynamic_hits):
    for prefix in DYNAMIC_PREFIXES:
        if key.startswith(prefix):
            used_dynamic_hits.add(prefix)
            return True
    return False


def main():
    if not EN_JSON.is_file():
        print(f"ERROR: missing {EN_JSON}", file=sys.stderr)
        return 2
    try:
        catalog = flatten(json.loads(EN_JSON.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: cannot load catalog: {exc}", file=sys.stderr)
        return 2

    py_paths = sorted(PLUGIN_DIR.glob("*.py"))
    used, files = collect_used(py_paths)
    dyn_hits = set()

    missing = sorted(k for k in used if k not in catalog)
    unused = []
    for key in sorted(catalog):
        if key in used:
            continue
        if key.startswith("meta."):
            # File metadata for the language selector (not accessed via t()).
            continue
        if covered_by_dynamic(key, dyn_hits):
            continue
        unused.append(key)

    print(f"catalog leaves: {len(catalog)}")
    print(f"literal t()/t_parts() keys: {len(used)}")
    print(f"dynamic prefixes hit: {sorted(dyn_hits) or '(none matched)'}")
    print(f"missing: {len(missing)}")
    for key in missing:
        where = ", ".join(sorted(files.get(key, [])))
        print(f"  MISSING  {key}  ({where})")
    print(f"unused (not literal, not dynamic-prefix): {len(unused)}")
    for key in unused:
        print(f"  UNUSED   {key}")

    if missing:
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
