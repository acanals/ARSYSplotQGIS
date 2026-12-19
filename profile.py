# -*- coding: utf-8 -*-
"""Manual profile: segment A→B + horizontal Wide (XY), vertical prism.

Wide is the horizontal width perpendicular to A→B. Membership is a 2D XY test;
Z is not clipped by Wide (vertical prism). Local frame: origin at A, U along
A→B, V perpendicular.

Section horizontal axis (LONG / TRANS) has two projections:

- **hybrid** (legacy): LONG = Plan X or Y of the axial foot (dominant A→B) × Z;
  TRANS = the other Plan axis of each point × Z (same tick style as Planta).
- **local**: LONG = U (metres along A→B) × Z; TRANS = V (perpendicular offset) × Z.
"""
from contextlib import suppress
import math


PROJECTION_HYBRID = "hybrid"
PROJECTION_LOCAL = "local"
_PROJECTIONS = frozenset((PROJECTION_HYBRID, PROJECTION_LOCAL))


def cm_to_m(wide_cm):
    try:
        return max(0.0, float(wide_cm)) / 100.0
    except (TypeError, ValueError):
        return 0.0


def normalize_projection(value):
    """Return ``local`` or ``hybrid`` (default ``local``)."""
    raw = str(value or "").strip().lower()
    if raw in _PROJECTIONS:
        return raw
    return PROJECTION_LOCAL


def segment_frame(ax, ay, bx, by):
    """Return (ax, ay, cos, sin, length) or None if A≈B."""
    try:
        ax, ay, bx, by = float(ax), float(ay), float(bx), float(by)
    except (TypeError, ValueError):
        return None
    dx, dy = bx - ax, by - ay
    length = math.hypot(dx, dy)
    if not math.isfinite(length) or length < 1e-9:
        return None
    return ax, ay, dx / length, dy / length, length


def to_uv(x, y, frame):
    """Map site (x,y) → (u,v) in the segment frame (origin A)."""
    if frame is None:
        return None
    ax, ay, c, s, _length = frame
    try:
        dx, dy = float(x) - ax, float(y) - ay
    except (TypeError, ValueError):
        return None
    u = dx * c + dy * s
    v = -dx * s + dy * c
    return u, v


def in_corridor(x, y, frame, wide_m):
    """True if (x,y) lies in the finite XY footprint of the vertical prism."""
    uv = to_uv(x, y, frame)
    if uv is None or frame is None:
        return False
    u, v = uv
    half = max(0.0, float(wide_m or 0.0)) * 0.5
    if half <= 0.0:
        return False
    _ax, _ay, _c, _s, length = frame
    return (0.0 <= u <= length) and (abs(v) <= half)


def corridor_polygon(ax, ay, bx, by, wide_m):
    """Four XY corners of the profile footprint (closed ring, CCW-ish).

    Order: A-left, B-left, B-right, A-right (looking along A→B).
    """
    frame = segment_frame(ax, ay, bx, by)
    if frame is None:
        return None
    half = max(0.0, float(wide_m or 0.0)) * 0.5
    if half <= 0.0:
        return None
    ax, ay, c, s, length = frame
    # Perpendicular unit (left of direction): (-s, c)
    px, py = -s * half, c * half
    bx2 = ax + c * length
    by2 = ay + s * length
    return (
        (ax + px, ay + py),
        (bx2 + px, by2 + py),
        (bx2 - px, by2 - py),
        (ax - px, ay - py),
    )


def xy_from_uv(u, v, frame):
    """Inverse of to_uv."""
    if frame is None:
        return None
    ax, ay, c, s, _length = frame
    try:
        uu, vv = float(u), float(v)
    except (TypeError, ValueError):
        return None
    return ax + uu * c - vv * s, ay + uu * s + vv * c


def long_plan_axis(frame):
    """Which Plan axis to use on LONG (hybrid): dominant A→B ('x' or 'y')."""
    if frame is None:
        return "x"
    _ax, _ay, c, s, _length = frame
    return "x" if abs(c) >= abs(s) else "y"


def trans_plan_axis(frame):
    """Plan axis for TRANS (hybrid): the other site axis."""
    return "y" if long_plan_axis(frame) == "x" else "x"


def long_h_from_uv(u, frame):
    """Hybrid LONG: Plan X or Y of the foot of the perpendicular on A→B."""
    if frame is None:
        return None
    ax, ay, c, s, _length = frame
    try:
        uu = float(u)
    except (TypeError, ValueError):
        return None
    if abs(c) >= abs(s):
        return ax + uu * c
    return ay + uu * s


def trans_h_from_xy(x, y, frame):
    """Hybrid TRANS: non-dominant site axis of the point."""
    try:
        x, y = float(x), float(y)
    except (TypeError, ValueError):
        return None
    if trans_plan_axis(frame) == "y":
        return y
    return x


def long_h_local(u, frame):
    """Local LONG: metres along A→B from A (U)."""
    _ = frame
    try:
        return float(u)
    except (TypeError, ValueError):
        return None


def trans_h_local(v, frame):
    """Local TRANS: perpendicular offset from A→B (V)."""
    _ = frame
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def section_h(mode, x, y, frame, projection=PROJECTION_HYBRID):
    """Horizontal pane metre for a site (x, y) on LONG or TRANS.

    Single decision point for hybrid vs local projection.
    """
    if frame is None:
        return None
    mode = str(mode or "long").strip().lower()
    proj = normalize_projection(projection)
    uv = to_uv(x, y, frame)
    if uv is None:
        return None
    u, v = uv
    if proj == PROJECTION_LOCAL:
        if mode == "long":
            return long_h_local(u, frame)
        return trans_h_local(v, frame)
    if mode == "long":
        return long_h_from_uv(u, frame)
    return trans_h_from_xy(x, y, frame)


def section_axis_labels(frame, projection=PROJECTION_LOCAL):
    """Return ``(long_axis, long_label, trans_axis, trans_label)`` for pane chrome.

    Local uses ``u``/``v`` (not planar site squares — avoids whole-metre snap).
    Hybrid uses dominant / other Plan axes ``x``/``y``.
    """
    proj = normalize_projection(projection)
    if proj == PROJECTION_LOCAL:
        return "u", "U", "v", "V"
    long_ax = long_plan_axis(frame)
    trans_ax = trans_plan_axis(frame)
    return long_ax, long_ax.upper(), trans_ax, trans_ax.upper()


def round_axis_bounds(vmin, vmax):
    """Whole-metre axis span: floor(min) … ceil(max), at least 1 m wide."""
    try:
        lo, hi = float(vmin), float(vmax)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return None
    if hi < lo:
        lo, hi = hi, lo
    a = math.floor(lo)
    b = math.ceil(hi)
    if b <= a:
        b = a + 1
    return float(a), float(b)


def profile_ready(a, b, wide_cm):
    """True when A, B and Wide define a usable profile."""
    if not a or not b or len(a) < 2 or len(b) < 2:
        return False
    if cm_to_m(wide_cm) <= 0.0:
        return False
    return segment_frame(a[0], a[1], b[0], b[1]) is not None


def endpoint_hs_for_mode(frame, mode, projection=PROJECTION_HYBRID):
    """Return ``(h_a, h_b)`` on LONG or TRANS for profile endpoints.

    Values are pane data metres (same space as section geometries). Either
    may lie outside the find-cloud span when A/B are placed beyond the data.

    Local TRANS: A and B both sit at ``v=0`` (same H) — no duplicate A/B
    horizontal marks; callers should skip confusing TRANS endpoint labels.
    """
    if frame is None:
        return None, None
    ax, ay, c, s, length = frame
    mode = str(mode or "long").strip().lower()
    proj = normalize_projection(projection)
    if proj == PROJECTION_LOCAL:
        if mode == "long":
            return 0.0, float(length)
        # A and B share the cut centreline (v=0).
        return 0.0, 0.0
    if mode == "long":
        return long_h_from_uv(0.0, frame), long_h_from_uv(length, frame)
    bx = ax + c * length
    by = ay + s * length
    return trans_h_from_xy(ax, ay, frame), trans_h_from_xy(bx, by, frame)


def section_endpoint_marks(a, b, projection=PROJECTION_HYBRID):
    """Horizontal positions of A/B on LONG and TRANS (pane data metres).

    Returns ``(long_marks, trans_marks)`` where each mark is ``(h, label)``
    with ``label`` in ``{'A','B'}``. Empty tuples when A≈B.

    Local TRANS: no horizontal A/B marks (both at v=0 — confusing duplicates).
    """
    if not a or not b or len(a) < 2 or len(b) < 2:
        return (), ()
    frame = segment_frame(a[0], a[1], b[0], b[1])
    if frame is None:
        return (), ()
    proj = normalize_projection(projection)
    long_a, long_b = endpoint_hs_for_mode(frame, "long", projection=proj)
    long_marks = []
    if long_a is not None:
        long_marks.append((float(long_a), "A"))
    if long_b is not None:
        long_marks.append((float(long_b), "B"))
    if proj == PROJECTION_LOCAL:
        return tuple(long_marks), ()
    trans_a, trans_b = endpoint_hs_for_mode(frame, "trans", projection=proj)
    trans_marks = []
    if trans_a is not None:
        trans_marks.append((float(trans_a), "A"))
    if trans_b is not None:
        trans_marks.append((float(trans_b), "B"))
    return tuple(long_marks), tuple(trans_marks)


def count_in_corridor(points_xy, a, b, wide_cm):
    """Count (x,y) pairs inside the profile (for status labels)."""
    frame = None
    with suppress(TypeError, ValueError, IndexError):
        frame = segment_frame(a[0], a[1], b[0], b[1])
    wide_m = cm_to_m(wide_cm)
    if frame is None or wide_m <= 0.0:
        return 0
    n = 0
    for pt in points_xy or ():
        if pt is None or len(pt) < 2:
            continue
        if in_corridor(pt[0], pt[1], frame, wide_m):
            n += 1
    return n
