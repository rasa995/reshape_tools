# -*- coding: utf-8 -*-
"""
Geometry core of the Reshape Tools plugin.

Pure Python, no QGIS imports: the logic can be tested without QGIS and does
not depend on any QGIS API version.

Conventions
-----------
* Coordinates are (x, y) tuples in the CRS of the layers being edited.
* A polygon ring is a point list WITHOUT its closing vertex; a line part is
  a point list as it is.
* parts: for polygons [[ring, hole, ...], ...] (one list of rings per part),
  for lines [[line], ...] (one line per part).
* Sketch = the reshape line drawn by the user (open polyline).
* Contact = a place where the sketch crosses or touches a boundary.

Reshape rules (as ArcGIS Pro's Reshape tool)
--------------------------------------------
* The feature takes the shape of the sketch between the first and the last
  place where the sketch crosses or touches it; the rest of the sketch is
  ignored.
* Line: the part of the line between those two places is replaced by the
  sketch. With "single intersection", a sketch touching the line only once
  replaces the shorter side of the line by the longer tail of the sketch
  (this also extends a line from its end).
* Polygon ring: there are two ways to close the ring with the sketch (keep
  one or the other side of the old ring). If the sketch runs outside the
  ring, the ring grows (the result with the larger area); if it runs inside,
  the ring is cut and the piece with the greatest perimeter is kept. The
  other result is offered as an alternative ("choose result").

Topological reshape
-------------------
The feature whose boundary the sketch spans the furthest (polygons first)
is reshaped by the rules above; the old stretch P is replaced by the new
stretch N. Every other feature whose boundary runs along P gets the same
replacement, so shared boundaries stay identical. Vertices of other
features lying on P (nodes: where a shared part ends, where a line ends on
or crosses the boundary) move onto N at the same relative position along
the stretch, so connected boundaries stretch and stay connected.
"""

import math
from bisect import bisect_right

TINY = 1e-12            # identical coordinates
MEASURE_EPS = 1e-9      # identical positions along a line


# --------------------------------------------------------------------------
# Basic helpers
# --------------------------------------------------------------------------

def dist(p, q):
    return math.hypot(p[0] - q[0], p[1] - q[1])


def seg_dist(p, a, b):
    """Distance from p to segment a-b: (distance, t in [0,1], closest point)."""
    ax, ay = a
    dx = b[0] - ax
    dy = b[1] - ay
    l2 = dx * dx + dy * dy
    if l2 <= 0.0:
        t = 0.0
    else:
        t = ((p[0] - ax) * dx + (p[1] - ay) * dy) / l2
        t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    qx = ax + t * dx
    qy = ay + t * dy
    return math.hypot(p[0] - qx, p[1] - qy), t, (qx, qy)


def dedupe(pts, closed=False, eps=TINY):
    """Remove consecutive duplicate points (and a closing duplicate if closed)."""
    out = []
    for p in pts:
        if out and dist(out[-1], p) <= eps:
            continue
        out.append(p)
    if closed:
        while len(out) > 1 and dist(out[0], out[-1]) <= eps:
            out.pop()
    return out


def polyline_cum(pts):
    cum = [0.0]
    for i in range(1, len(pts)):
        cum.append(cum[-1] + dist(pts[i - 1], pts[i]))
    return cum


def signed_area(pts):
    """Signed area of a ring (positive = counter-clockwise); with or without
    the closing vertex."""
    s = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def polygon_area(pts):
    return abs(signed_area(pts))


def ring_perimeter(pts):
    n = len(pts)
    return sum(dist(pts[i], pts[(i + 1) % n]) for i in range(n))


def point_in_ring(pts, p):
    """True if p lies inside the ring pts (ray casting). Points on the
    boundary may go either way."""
    x, y = p
    inside = False
    j = len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > y) != (yj > y) and x < xi + (y - yi) * (xj - xi) / (yj - yi):
            inside = not inside
        j = i
    return inside


def bbox_of(pts, pad=0.0):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)


def bbox_union(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def bbox_intersects(a, b):
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def in_bbox(p, bb):
    return bb[0] <= p[0] <= bb[2] and bb[1] <= p[1] <= bb[3]


def carry_zm(orig, new_pts):
    """Z/M values for the vertices of a changed line or ring.

    orig: [(x, y, z, m), ...] of the original line or ring (a closed ring
    repeats its first vertex at the end); z or m is NaN where unknown.
    new_pts: [(x, y), ...] of the new geometry.
    Returns [(z, m), ...]: a vertex the original already had (same XY) keeps
    its own values; any other vertex gets the values interpolated at its
    nearest position on the original. Unknown values stay unknown (NaN)."""
    exact = {}
    for x, y, z, m in orig:
        exact.setdefault((x, y), (z, m))
    xy = [(v[0], v[1]) for v in orig]
    out = []
    for p in new_pts:
        p = (p[0], p[1])
        if p in exact:
            out.append(exact[p])
            continue
        if len(orig) == 1:
            out.append((orig[0][2], orig[0][3]))
            continue
        best = None
        for i in range(len(xy) - 1):
            d, t, _q = seg_dist(p, xy[i], xy[i + 1])
            if best is None or d < best[0]:
                best = (d, i, t)
        _d, i, t = best
        a, b = orig[i], orig[i + 1]
        out.append((a[2] + t * (b[2] - a[2]), a[3] + t * (b[3] - a[3])))
    return out


def fold_backs(pts, closed, eps):
    """Vertices where the boundary turns back onto itself (a spike of zero
    width, which GEOS still reports as valid)."""
    n = len(pts)
    if closed and n > 1 and dist(pts[0], pts[-1]) <= TINY:
        pts = pts[:-1]
        n -= 1
    out = []
    rng = range(n) if closed else range(1, n - 1)
    for i in rng:
        u, v, w = pts[(i - 1) % n], pts[i], pts[(i + 1) % n]
        if dist(u, v) <= eps or dist(v, w) <= eps:
            continue
        du, tu, _q = seg_dist(w, v, u)
        dw, tw, _q = seg_dist(u, v, w)
        if (du <= eps and tu > 0.0) or (dw <= eps and tw > 0.0):
            out.append(v)
    return out


def _orient(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_seg(a, b, p):
    return (min(a[0], b[0]) - TINY <= p[0] <= max(a[0], b[0]) + TINY
            and min(a[1], b[1]) - TINY <= p[1] <= max(a[1], b[1]) + TINY)


def segments_intersect(a1, a2, b1, b2):
    """True if the closed segments a1-a2 and b1-b2 have a point in common."""
    o1, o2 = _orient(a1, a2, b1), _orient(a1, a2, b2)
    o3, o4 = _orient(b1, b2, a1), _orient(b1, b2, a2)
    scale = max(dist(a1, a2), dist(b1, b2), TINY)
    z = TINY * scale * scale
    if ((o1 > z and o2 < -z) or (o1 < -z and o2 > z)) and \
            ((o3 > z and o4 < -z) or (o3 < -z and o4 > z)):
        return True
    if abs(o1) <= z and _on_seg(a1, a2, b1):
        return True
    if abs(o2) <= z and _on_seg(a1, a2, b2):
        return True
    if abs(o3) <= z and _on_seg(b1, b2, a1):
        return True
    if abs(o4) <= z and _on_seg(b1, b2, a2):
        return True
    return False


# --------------------------------------------------------------------------
# Polyline with measures
# --------------------------------------------------------------------------

class Path:
    """Open polyline with cumulative lengths (measures)."""
    __slots__ = ("pts", "cum", "length")

    def __init__(self, pts):
        self.pts = dedupe(list(pts))
        self.cum = polyline_cum(self.pts)
        self.length = self.cum[-1] if self.pts else 0.0

    def point_at(self, m):
        pts, cum = self.pts, self.cum
        if len(pts) == 1 or m <= 0.0:
            return pts[0]
        if m >= self.length:
            return pts[-1]
        i = min(bisect_right(cum, m) - 1, len(pts) - 2)
        seg = cum[i + 1] - cum[i]
        t = 0.0 if seg <= 0.0 else (m - cum[i]) / seg
        a, b = pts[i], pts[i + 1]
        return (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))

    def sub(self, m0, m1):
        """Points from measure m0 to m1 (reversed if m0 > m1)."""
        if m0 > m1:
            return list(reversed(self.sub(m1, m0)))
        m0 = max(0.0, m0)
        m1 = min(self.length, m1)
        out = [self.point_at(m0)]
        for i, c in enumerate(self.cum):
            if m0 + MEASURE_EPS < c < m1 - MEASURE_EPS:
                out.append(self.pts[i])
        out.append(self.point_at(m1))
        return dedupe(out)

    def nearest(self, p):
        """(distance, measure, point)."""
        pts = self.pts
        if len(pts) == 1:
            return dist(p, pts[0]), 0.0, pts[0]
        best = None
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            d, t, q = seg_dist(p, a, b)
            if best is None or d < best[0]:
                best = (d, self.cum[i] + t * (self.cum[i + 1] - self.cum[i]), q)
        return best


def _same_path(p1, p2, eps):
    """True if two point lists describe the same polyline (same direction)."""
    if not p1 or not p2:
        return False
    if dist(p1[0], p2[0]) > eps or dist(p1[-1], p2[-1]) > eps:
        return False
    a, b = Path(p1), Path(p2)
    if abs(a.length - b.length) > 2.0 * eps:
        return False
    for f in (0.25, 0.5, 0.75):
        if dist(a.point_at(f * a.length), b.point_at(f * b.length)) > 2.0 * eps:
            return False
    return True


# --------------------------------------------------------------------------
# Contacts of the sketch with a boundary
# --------------------------------------------------------------------------

class Contact:
    __slots__ = ("ms", "mb", "pt")

    def __init__(self, ms, mb, pt):
        self.ms = ms        # measure along the sketch
        self.mb = mb        # measure along the boundary (ring: from vertex 0)
        self.pt = pt        # the point ON the boundary

    def __repr__(self):
        return "Contact(ms={:.4f}, mb={:.4f}, pt={})".format(self.ms, self.mb, self.pt)


def _seg_contacts(a1, a2, b1, b2, eps):
    """Contacts of sketch segment a1-a2 with boundary segment b1-b2:
    [(t along a, u along b, point on b)]."""
    out = []
    rx, ry = a2[0] - a1[0], a2[1] - a1[1]
    sx, sy = b2[0] - b1[0], b2[1] - b1[1]
    den = rx * sy - ry * sx
    lr, ls = math.hypot(rx, ry), math.hypot(sx, sy)
    if lr > 0.0 and ls > 0.0 and abs(den) > 1e-12 * lr * ls:
        qx, qy = b1[0] - a1[0], b1[1] - a1[1]
        t = (qx * sy - qy * sx) / den
        u = (qx * ry - qy * rx) / den
        if -1e-12 <= t <= 1.0 + 1e-12 and -1e-12 <= u <= 1.0 + 1e-12:
            u = min(1.0, max(0.0, u))
            out.append((min(1.0, max(0.0, t)), u, (b1[0] + u * sx, b1[1] + u * sy)))
    for t, p in ((0.0, a1), (1.0, a2)):
        d, u, q = seg_dist(p, b1, b2)
        if d <= eps:
            out.append((t, u, q))
    for u, p in ((0.0, b1), (1.0, b2)):
        d, t, _q = seg_dist(p, a1, a2)
        if d <= eps:
            out.append((t, u, p))
    return out


def contacts(sketch, pts, closed, eps):
    """All places where the sketch (Path) crosses or touches the boundary
    pts (ring without closing vertex if closed). Sorted along the sketch."""
    b = list(pts) + [pts[0]] if closed else list(pts)
    if len(b) < 2:
        return []
    bcum = polyline_cum(b)
    perim = bcum[-1]
    s = sketch.pts
    out = []
    bboxes = [bbox_of((b[j], b[j + 1]), eps) for j in range(len(b) - 1)]
    for i in range(len(s) - 1):
        a1, a2 = s[i], s[i + 1]
        abb = bbox_of((a1, a2), eps)
        la = sketch.cum[i + 1] - sketch.cum[i]
        for j in range(len(b) - 1):
            if not bbox_intersects(abb, bboxes[j]):
                continue
            b1, b2 = b[j], b[j + 1]
            lb = bcum[j + 1] - bcum[j]
            for t, u, q in _seg_contacts(a1, a2, b1, b2, eps):
                mb = bcum[j] + u * lb
                if closed and mb >= perim - MEASURE_EPS:
                    mb = 0.0
                out.append(Contact(sketch.cum[i] + t * la, mb, q))
    out.sort(key=lambda c: (c.ms, c.mb))
    merged = []
    for c in out:
        if merged and abs(c.ms - merged[-1].ms) <= eps and dist(c.pt, merged[-1].pt) <= eps:
            continue
        merged.append(c)
    return merged


def _boundary_gap(c1, c2, length, closed):
    d = abs(c1.mb - c2.mb)
    if closed:
        d = min(d, length - d)
    return d


# --------------------------------------------------------------------------
# Reshape of one feature
# --------------------------------------------------------------------------

class Option:
    """One possible result of reshaping one feature.

    old: the replaced stretch of the old boundary, from S to E;
    new: the new stretch (from the sketch), from S to E;
    kind 'grow' / 'cut' (polygon ring), 'line' (two contacts) or
    'single' (line touched once)."""
    __slots__ = ("pi", "ri", "new_parts", "old", "new", "span", "kind")

    def __init__(self, pi, ri, new_parts, old, new, span, kind):
        self.pi, self.ri = pi, ri
        self.new_parts = new_parts
        self.old = old
        self.new = new
        self.span = span
        self.kind = kind


def _replace(parts, pi, ri, pts):
    out = [list(part) for part in parts]
    out[pi][ri] = pts
    return out


def _ring_ok(ring, k):
    """True if the first k segments of the ring (the new stretch) do not
    touch any other, non-adjacent segment of the ring."""
    m = len(ring)
    if m < 3:
        return False
    if polygon_area(ring) <= TINY:
        return False
    boxes = [bbox_of((ring[j], ring[(j + 1) % m])) for j in range(m)]
    for i in range(k):
        a1, a2 = ring[i], ring[(i + 1) % m]
        for j in range(m):
            if j == i or j == (i + 1) % m or j == (i - 1) % m:
                continue
            if j < k and j < i:
                continue                    # pair already checked
            if not bbox_intersects(boxes[i], boxes[j]):
                continue
            if segments_intersect(a1, a2, ring[j], ring[(j + 1) % m]):
                return False
    return True


def _new_stretch(sketch, c1, c2):
    """The sketch between two contacts, starting and ending exactly on the
    boundary."""
    pts = sketch.sub(c1.ms, c2.ms)
    pts[0] = c1.pt
    pts[-1] = c2.pt
    return dedupe(pts)


def _reshape_ring(parts, pi, ri, sketch, eps, cs):
    ring = parts[pi][ri]
    closed_path = Path(ring + [ring[0]])
    perim = closed_path.length
    first, last = cs[0], cs[-1]
    if _boundary_gap(first, last, perim, True) <= eps:
        return [], "The line starts and ends at the same place of the boundary."
    new = _new_stretch(sketch, first, last)
    if len(new) < 2:
        return [], "The line is too short."
    # where does the new stretch run: inside or outside the ring?
    samples = [((new[i][0] + new[i + 1][0]) / 2.0, (new[i][1] + new[i + 1][1]) / 2.0)
               for i in range(len(new) - 1)] + new[1:-1]
    samples = [p for p in samples if closed_path.nearest(p)[0] > eps]
    if not samples:
        return [], "The line runs along the boundary; nothing to change."
    inside = sum(1 for p in samples if point_in_ring(ring, p)) / float(len(samples))
    double = Path(ring + ring + [ring[0]])

    def arc(m0, m1):
        if m1 <= m0 + MEASURE_EPS:
            m1 += perim
        return double.sub(m0, m1)

    p1 = arc(first.mb, last.mb)          # S -> E forward along the ring
    p2 = arc(last.mb, first.mb)          # E -> S forward along the ring
    p1[0], p1[-1] = first.pt, last.pt
    p2[0], p2[-1] = last.pt, first.pt
    k = len(new) - 1
    sign = signed_area(ring)
    cands = []
    for old, rest in ((p1, p2), (list(reversed(p2)), list(reversed(p1)))):
        # replace `old` (S -> E) by `new`; keep `rest` (E -> S)
        cand = dedupe(new + rest[1:-1], closed=True)
        if not _ring_ok(cand, min(k, len(cand))):
            continue
        area = polygon_area(cand)
        per = ring_perimeter(cand)
        if (signed_area(cand) > 0) != (sign > 0):
            cand = list(reversed(cand))
        cands.append((area, per, cand, old))
    if not cands:
        return [], "The reshaped boundary would cross itself."
    grow = inside < 0.5
    cands.sort(key=lambda c: -(c[0] if grow else c[1]))
    span = last.ms - first.ms
    return [Option(pi, ri, _replace(parts, pi, ri, cand), old, new, span,
                   "grow" if grow else "cut")
            for _a, _p, cand, old in cands], None


def _reshape_line(parts, pi, ri, sketch, eps, cs, single):
    line = parts[pi][ri]
    path = Path(line)
    first, last = cs[0], cs[-1]
    if _boundary_gap(first, last, path.length, False) > eps and last.ms - first.ms > eps:
        new = _new_stretch(sketch, first, last)
        if first.mb <= last.mb:
            pts = path.sub(0.0, first.mb)[:-1] + new + path.sub(last.mb, path.length)[1:]
        else:
            pts = (path.sub(0.0, last.mb)[:-1] + list(reversed(new))
                   + path.sub(first.mb, path.length)[1:])
        old = path.sub(first.mb, last.mb)
        old[0], old[-1] = first.pt, last.pt
        return [Option(pi, ri, _replace(parts, pi, ri, dedupe(pts)), old, new,
                       last.ms - first.ms, "line")], None
    if not single:
        return [], ("The line touches the feature only once (tick 'Reshape lines with a "
                    "single intersection' to reshape it anyway).")
    x = first
    after = sketch.sub(x.ms, sketch.length)
    before = sketch.sub(x.ms, 0.0)
    tail = after if Path(after).length >= Path(before).length else before
    tail = dedupe([x.pt] + tail[1:])
    if len(tail) < 2 or Path(tail).length <= eps:
        return [], "The line touches the feature only once and does not go on from there."
    if x.mb <= path.length - x.mb:      # the start side is the shorter one
        old = path.sub(x.mb, 0.0)
        pts = list(reversed(tail)) + path.sub(x.mb, path.length)[1:]
    else:
        old = path.sub(x.mb, path.length)
        pts = path.sub(0.0, x.mb)[:-1] + tail
    old[0] = x.pt
    return [Option(pi, ri, _replace(parts, pi, ri, dedupe(pts)), old, tail, 0.0,
                   "single")], None


def reshape_feature(kind, parts, sketch, eps, single=True):
    """Ways to reshape one feature with the sketch (a Path), the default
    first. kind: 'poly' or 'line'. Returns (options, reason)."""
    best = None
    for pi, part in enumerate(parts):
        for ri, pts in enumerate(part):
            if len(pts) < 2:
                continue
            cs = contacts(sketch, pts, kind == "poly", eps)
            if not cs:
                continue
            span = cs[-1].ms - cs[0].ms
            if best is None or span > best[0] + eps:
                best = (span, pi, ri, cs)
    if best is None:
        return [], "The line does not cross or touch the feature."
    _span, pi, ri, cs = best
    if kind == "poly":
        if len(cs) < 2:
            return [], "The line must cross or touch the polygon boundary at least twice."
        return _reshape_ring(parts, pi, ri, sketch, eps, cs)
    return _reshape_line(parts, pi, ri, sketch, eps, cs, single)


# --------------------------------------------------------------------------
# Plans: what one sketch does to a set of features
# --------------------------------------------------------------------------

class Item:
    """A feature that may take part: key (any hashable), kind ('poly' or
    'line'), parts (see module doc). editable False: the feature is only
    looked at (its layer is not in edit mode), never chosen to be reshaped
    first. selected: the feature is selected (selected features are
    reshaped first, as in ArcGIS Pro); active: it is in the active layer
    (preferred over other layers)."""
    __slots__ = ("key", "kind", "parts", "editable", "selected", "active")

    def __init__(self, key, kind, parts, editable=True, selected=False, active=False):
        self.key = key
        self.kind = kind
        self.parts = parts
        self.editable = editable
        self.selected = selected
        self.active = active


class Plan:
    __slots__ = ("ok", "reason", "changes", "paths", "primary", "option", "options",
                 "crossed", "notes")

    def __init__(self, reason=None):
        self.ok = reason is None
        self.reason = reason
        self.changes = {}           # key -> new parts
        self.paths = []             # [(old stretch, new stretch)] for preview / flash
        self.primary = None         # key of the feature reshaped first (topological)
        self.option = 0             # chosen alternative
        self.options = 0            # number of alternatives
        self.crossed = []           # keys crossed by the sketch but not changed
        self.notes = []


def _parts_area(parts):
    return sum(polygon_area(part[0]) - sum(polygon_area(h) for h in part[1:])
               for part in parts if part)


def _found(items, sketch, eps, single):
    """(found, reasons): found = [(span, index, item, options)] for every
    editable feature the sketch reshapes."""
    found = []
    reasons = []
    for idx, it in enumerate(items):
        if not it.editable:
            continue
        opts, reason = reshape_feature(it.kind, it.parts, sketch, eps, single)
        if opts:
            found.append((opts[0].span, idx, it, opts))
        elif reason and "does not cross" not in reason:
            reasons.append(reason)
    return found, reasons


def _choices(found, eps, pull):
    """The possible first reshapes [(item, option, side)], best first (Tab
    cycles through them). Selected features only, if any is selected (as
    ArcGIS Pro); then the feature the sketch spans the furthest; among
    those the active layer first, then polygons, the smaller polygon first
    (a big background polygon is rarely the one meant), growing results
    first. side: which side of the old stretch the polygon lies on."""
    if any(f[2].selected for f in found):
        found = [f for f in found if f[2].selected]
    top = max(f[0] for f in found)
    prim = [f for f in found if f[0] >= top - eps]
    prim.sort(key=lambda f: (not f[2].active, f[2].kind != "poly",
                             _parts_area(f[2].parts) if f[2].kind == "poly" else 0.0,
                             f[3][0].kind != "grow", f[1]))
    choices = []
    for _span, _idx, it, opts in prim:
        for o in opts:
            side = _inner_side(it.parts, Path(o.old), eps) if it.kind == "poly" else 0
            if not any(_same_path(o.old, c.old, eps) and _same_path(o.new, c.new, eps)
                       and (pull or s == side) for _i, c, s in choices):
                choices.append((it, o, side))
    return choices


def _opposite(item, old, sign, eps):
    """True if the polygon item lies on the other side of the old stretch
    than the side sign (a neighbour across the reshaped boundary)."""
    if item.kind != "poly" or not sign:
        return False
    return _inner_side(item.parts, old, eps) == -sign


def independent_plan(items, sketch_pts, eps, single=True, alt=0, pull=False):
    """Each editable feature the sketch crosses is reshaped on its own
    (only the selected ones, if any is selected). Unless pull (QGIS
    topological editing on), a polygon across the replaced boundary from
    the first reshaped feature keeps its shape, so the neighbour is not
    pulled along; alt (Tab) picks which side is reshaped."""
    sketch = Path(sketch_pts)
    if len(sketch.pts) < 2 or sketch.length <= eps:
        return Plan("Draw a longer line.")
    found, reasons = _found(items, sketch, eps, single)
    if not found:
        return Plan(reasons[0] if reasons else "The line does not cross any feature.")
    choices = _choices(found, eps, pull)
    plan = Plan()
    plan.options = len(choices)
    plan.option = alt % len(choices)
    pitem, popt, _side = choices[plan.option]
    old = Path(popt.old)
    sign = _inner_side(pitem.parts, old, eps) if pitem.kind == "poly" else 0
    only_selected = any(f[2].selected for f in found)
    for _span, _idx, it, opts in found:
        if only_selected and not it.selected:
            continue
        opt = popt if it.key == pitem.key else opts[0]
        if it.key != pitem.key and not pull and _opposite(it, old, sign, eps):
            continue
        plan.changes[it.key] = opt.new_parts
        plan.paths.append((opt.old, opt.new))
    _add_crossed(plan, found)
    return plan


def topological_plan(items, sketch_pts, eps, single=True, alt=0, pull=False):
    """Reshape the feature the sketch spans the furthest and move the
    features lying on the replaced boundary with it: lines running along it
    and polygons on the same side (copies in other layers). pull True (QGIS
    topological editing on): also the neighbours on the other side, and
    features touching the stretch at a vertex. alt picks one of the
    alternative results (Tab)."""
    sketch = Path(sketch_pts)
    if len(sketch.pts) < 2 or sketch.length <= eps:
        return Plan("Draw a longer line.")
    found, reasons = _found(items, sketch, eps, single)
    if not found:
        return Plan(reasons[0] if reasons else
                    "The line does not cross or touch any feature in a layer in edit mode.")
    choices = _choices(found, eps, pull)
    plan = Plan()
    plan.options = len(choices)
    plan.option = alt % len(choices)
    pitem, popt, _side = choices[plan.option]
    plan.primary = pitem.key
    plan.paths.append((popt.old, popt.new))
    plan.changes[pitem.key] = popt.new_parts
    own = {f[2].key: f[3] for f in found}
    if popt.kind == "single":
        # a line touched once: other lines touched at the same place are
        # reshaped the same way; polygons are not changed
        for it in items:
            if it.key == pitem.key or it.kind != "line" or not it.editable:
                continue
            for o in own.get(it.key, ()):
                if (o.kind == "single" and dist(o.old[0], popt.old[0]) <= eps
                        and _same_path(o.new, popt.new, eps)):
                    plan.changes[it.key] = o.new_parts
        _add_crossed(plan, found)
        return plan
    old = Path(popt.old)
    new = Path(popt.new)
    others = [it for it in items if it.key != pitem.key]
    mapping = _node_mapping(old, new, eps)
    sign = _inner_side(pitem.parts, old, eps) if pitem.kind == "poly" else 0
    for it in others:
        info = _path_info(it, old, eps)
        if not pull:
            # only copies of the reshaped boundary move: lines running along
            # it, and polygons lying on the same side as the reshaped one
            info = [(pi, ri, pts, on, ts, runs, []) for pi, ri, pts, on, ts, runs, _iso
                    in info if runs]
            if it.kind == "poly" and info and not (
                    sign and _same_side(it, info, sign, eps)):
                info = []
        parts = [list(part) for part in it.parts]
        changed = False
        for pi, ri, pts, on, ts, runs, isolated in info:
            res = _rebuild(pts, it.kind == "poly", on, ts, runs, isolated, new, mapping)
            if res is not None:
                parts[pi][ri] = res
                changed = True
        if changed:
            plan.changes[it.key] = parts
    _add_crossed(plan, found)
    return plan


def point_in_parts(parts, p):
    """True if p lies inside the polygon parts (inside an exterior ring and
    in none of its holes)."""
    for part in parts:
        if part and len(part[0]) >= 3 and point_in_ring(part[0], p):
            if not any(len(h) >= 3 and point_in_ring(h, p) for h in part[1:]):
                return True
    return False


def _side_probe(a, b, ta, tb, sign, eps):
    """Point next to the middle of segment a-b (lying on the old stretch),
    on the side given by sign (+1: left of the old stretch's direction)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    ln = math.hypot(dx, dy)
    if ln <= TINY:
        return None
    if tb < ta:                         # the segment runs against the stretch
        dx, dy = -dx, -dy
    d = min(ln / 4.0, max(4.0 * eps, ln * 0.01))
    mx, my = (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0
    return (mx - sign * dy / ln * d, my + sign * dx / ln * d)


def _inner_side(parts, old, eps):
    """+1 if the polygon lies left of the old stretch (in its direction),
    -1 if right, 0 if this cannot be told."""
    votes = 0
    for i in range(len(old.pts) - 1):
        a, b = old.pts[i], old.pts[i + 1]
        if dist(a, b) <= 4.0 * eps:
            continue
        p = _side_probe(a, b, 0.0, 1.0, 1, eps)
        q = _side_probe(a, b, 0.0, 1.0, -1, eps)
        if p is None:
            continue
        inp, inq = point_in_parts(parts, p), point_in_parts(parts, q)
        if inp != inq:
            votes += 1 if inp else -1
    return (votes > 0) - (votes < 0)


def _same_side(item, info, sign, eps):
    """True if the polygon item lies on the same side of the old stretch as
    the reshaped polygon (a copy on top of it), False if it is on the other
    side (a neighbour). info: _path_info of the item."""
    votes = 0
    for _pi, _ri, pts, _on, ts, runs, _iso in info:
        for a, b in runs:
            for i in range(a, b):
                j = (i + 1) % len(pts)
                p = _side_probe(pts[i], pts[j], ts[i], ts[j], sign, eps)
                if p is not None:
                    votes += 1 if point_in_parts(item.parts, p) else -1
    return votes > 0


def _add_crossed(plan, found):
    plan.crossed = [f[2].key for f in found if f[2].key not in plan.changes]


def _insert_points(pts, closed, points, eps):
    """pts with each of `points` inserted where it lies on a segment (and is
    not already a vertex)."""
    pts = list(pts)
    for x in points:
        if any(dist(p, x) <= eps for p in pts):
            continue
        n = len(pts)
        nseg = n if closed else n - 1
        best = None
        for i in range(nseg):
            d, _t, _q = seg_dist(x, pts[i], pts[(i + 1) % n])
            if d <= eps and (best is None or d < best[0]):
                best = (d, i)
        if best is not None:
            pts.insert(best[1] + 1, x)
    return pts


def _path_info(item, old, eps):
    """For each ring / line of the item that touches the old stretch:
    (pi, ri, pts, on, ts, runs, isolated) - pts with S and E inserted,
    on[i] / ts[i]: vertex i lies on the old stretch, at measure ts[i];
    runs: [(a, b)] vertex index ranges whose segments all run along it
    (closed rings are rotated so no run wraps); isolated: other vertices on
    it."""
    bb = bbox_of(old.pts, eps)
    closed = item.kind == "poly"
    out = []
    for pi, part in enumerate(item.parts):
        for ri, pts in enumerate(part):
            if len(pts) < 2 or not bbox_intersects(bbox_of(pts), bb):
                continue
            pts = _insert_points(pts, closed, (old.pts[0], old.pts[-1]), eps)
            n = len(pts)
            on, ts = [], []
            for p in pts:
                if in_bbox(p, bb):
                    d, m, _q = old.nearest(p)
                    on.append(d <= eps)
                    ts.append(m)
                else:
                    on.append(False)
                    ts.append(0.0)
            if not any(on):
                continue
            nseg = n if closed else n - 1
            seg_on = []
            for i in range(nseg):
                j = (i + 1) % n
                ok = on[i] and on[j]
                if ok:
                    a, b = pts[i], pts[j]
                    mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
                    ok = (old.nearest(mid)[0] <= eps
                          and abs(abs(ts[i] - ts[j]) - dist(a, b)) <= 2.0 * eps
                          and dist(a, b) > TINY)
                seg_on.append(ok)
            if closed:
                if all(seg_on):
                    continue                # the whole ring lies on the stretch
                # rotate so that the closing segment is not on the stretch
                r = next(i for i in range(nseg) if not seg_on[(i - 1) % nseg])
                pts = pts[r:] + pts[:r]
                on = on[r:] + on[:r]
                ts = ts[r:] + ts[:r]
                seg_on = seg_on[r:] + seg_on[:r]
            runs = []
            i = 0
            while i < len(seg_on):
                if seg_on[i]:
                    j = i
                    while j < len(seg_on) and seg_on[j]:
                        j += 1
                    runs.append((i, j))      # vertices i..j
                    i = j
                else:
                    i += 1
            in_run = set()
            for a, b in runs:
                in_run.update(range(a, b + 1))
            isolated = [i for i in range(n) if on[i] and i not in in_run]
            if not runs and not isolated:
                continue
            out.append((pi, ri, pts, on, ts, runs, isolated))
    return out


def _node_mapping(old, new, eps):
    """Measure on the new stretch for a measure on the old one: a node
    keeps its relative position along the stretch (at 40 % of the old
    stretch -> at 40 % of the new one). Nodes keep their order and never
    merge; the ends S and E stay where they are."""

    def f(t):
        if t <= eps:
            return 0.0
        if t >= old.length - eps:
            return new.length
        return t / old.length * new.length
    return f


def _rebuild(pts, closed, on, ts, runs, isolated, new, mapping):
    """The ring / line with its runs replaced by the matching part of the
    new stretch and its isolated vertices on the old stretch moved onto it.
    None if nothing changes."""
    run_at = {a: b for a, b in runs}
    iso = set(isolated)
    out = []
    i = 0
    n = len(pts)
    while i < n:
        if i in run_at:
            b = run_at[i]
            out.extend(new.sub(mapping(ts[i]), mapping(ts[b])))
            i = b + 1
            continue
        if i in iso:
            out.append(new.point_at(mapping(ts[i])))
        else:
            out.append(pts[i])
        i += 1
    out = dedupe(out, closed=closed)
    if out == dedupe(pts, closed=closed):
        return None
    return out
