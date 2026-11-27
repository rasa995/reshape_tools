# -*- coding: utf-8 -*-
"""Checking and writing the changes of one reshape operation.

Before anything is written, every changed geometry is checked: it must not
become invalid, fold back onto itself or (optionally) get a new overlap or
leave a new enclosed gap with the other polygons of its layer. Writing is
all or nothing across layers, one undoable edit command per layer."""

from qgis.core import Qgis, QgsFeatureRequest, QgsGeometry, QgsRectangle, QgsWkbTypes

from . import reshape_core as core
from .geom_utils import (
    bbox_request,
    geom_to_parts,
    geometry_problem,
    log_exception,
    parts_to_geom,
    polyline_geom,
    straight,
    zm_parts,
)


class Entry:
    """A feature read for one operation, with its new parts."""
    __slots__ = ("layer", "fid", "kind", "parts", "orig_geom", "orig_valid", "was_multi",
                 "zm", "has_z", "has_m", "curved", "new_parts")

    @property
    def key(self):
        return (self.layer.id(), self.fid)

    def new_geometry(self):
        return parts_to_geom(self.kind, self.new_parts, self.layer, self.was_multi, self.zm,
                             self.has_z, self.has_m, self.curved)


def make_entry(layer, feature):
    """Entry for a feature, or None if its geometry is not supported."""
    geom = feature.geometry()
    if geometry_problem(geom):
        return None
    e = Entry()
    e.layer = layer
    e.fid = feature.id()
    e.kind, e.parts = geom_to_parts(geom)
    e.orig_geom = QgsGeometry(geom)
    e.orig_valid = geom.isGeosValid()
    e.was_multi = geom.isMultipart()
    wkb = geom.wkbType()
    e.has_z, e.has_m = QgsWkbTypes.hasZ(wkb), QgsWkbTypes.hasM(wkb)
    e.zm = zm_parts(straight(geom)) if (e.has_z or e.has_m) else None
    e.curved = QgsWkbTypes.isCurvedType(wkb) or QgsWkbTypes.isCurvedType(layer.wkbType())
    e.new_parts = None
    return e


def describe(e, primary):
    return ("feature {} in '{}' ({})".format(
        e.fid, e.layer.name(),
        "the reshaped feature" if e.key in primary else "a feature sharing the boundary"))


def prepare(entries, primary=(), eps=0.001, area_checks=True):
    """Check the changes of `entries` (with new_parts set) without writing.
    Returns (ok, message, changed) with changed = [(entry, new geometry)]."""
    changed = []
    for e in sorted(entries, key=lambda e: (e.key not in primary, e.key)):
        if e.new_parts is None:
            continue
        g = e.new_geometry()
        if g is None or g.isEmpty() or (e.orig_valid and not g.isGeosValid()):
            return False, ("Refused: {} would become an invalid geometry (e.g. a "
                           "self-intersection or a part collapsing). Nothing was changed."
                           .format(describe(e, primary))), changed
        changed.append((e, g))
    if not changed:
        return False, "Nothing to change.", changed
    problem = _fold_back_problem(changed, primary, eps)
    if problem is None and area_checks:
        problem = _area_problems(changed, primary, eps)
    if problem:
        return False, problem, changed
    return True, None, changed


def commit(entries, label, primary=(), eps=0.001, area_checks=True):
    """Check, then write (one edit command per layer). All or nothing: if
    writing fails in a layer, the layers already written are taken back.
    Returns (ok, message)."""
    ok, problem, changed = prepare(entries, primary, eps, area_checks)
    if not ok:
        return False, problem
    by_layer = {}
    for e, g in changed:
        by_layer.setdefault(e.layer.id(), (e.layer, []))[1].append((e.fid, g))
    for e, _g in changed:
        if not e.layer.isEditable():
            return False, "'{}' is not in edit mode; nothing was changed.".format(e.layer.name())
        cur = None
        for f in e.layer.getFeatures(QgsFeatureRequest(e.fid).setNoAttributes()):
            cur = f.geometry()
        if cur is None or cur.asWkb() != e.orig_geom.asWkb():
            return False, ("Feature {} in '{}' was changed or deleted in the meantime; nothing "
                           "was changed. Try again.".format(e.fid, e.layer.name()))
    written = []
    counts = []

    def take_back():
        for done in reversed(written):
            done.undoStack().undo()
            done.triggerRepaint()

    for layer, items in by_layer.values():
        layer.beginEditCommand(label)
        try:
            ok = all(layer.changeGeometry(fid, g) for fid, g in items)
        except Exception as ex:             # pylint: disable=broad-exception-caught
            log_exception(Qgis.MessageLevel.Critical)
            layer.destroyEditCommand()
            take_back()
            return False, ("Writing to '{}' failed ({}: {}); nothing was changed (changes "
                           "already written to other layers were taken back)."
                           .format(layer.name(), type(ex).__name__, ex))
        if not ok:
            layer.destroyEditCommand()
            take_back()
            return False, ("Writing to '{}' failed; nothing was changed (changes already "
                           "written to other layers were taken back).".format(layer.name()))
        layer.endEditCommand()
        written.append(layer)
        counts.append("{}: {}".format(layer.name(), len(items)))
    for layer in written:
        layer.triggerRepaint()
    return True, ", ".join(counts)


def _fold_back_problem(changed, primary, eps):
    tol = max(eps, 1e-9)
    for e, _g in changed:
        closed = e.kind == "poly"
        before = set(p for part in e.parts for r in part for p in core.fold_backs(r, closed, tol))
        for part in e.new_parts:
            for r in part:
                for p in core.fold_backs(r, closed, tol):
                    if p not in before:
                        return ("Refused: {} would fold back onto its own boundary at "
                                "({:.3f}, {:.3f}) (a spike of zero width). Nothing was changed."
                                .format(describe(e, primary), p[0], p[1]))
    return None


def _area_problems(changed, primary, eps):
    tiny = max(10.0 * eps * eps, 1e-10)
    layers = {}
    for e, g in changed:
        if e.kind == "poly":
            layers.setdefault(e.layer.id(), (e.layer, []))[1].append((e, g))
    for layer, items in layers.values():
        try:
            msg = _area_problem(layer, items, primary, eps, tiny)
        except Exception:                   # pylint: disable=broad-exception-caught
            log_exception(Qgis.MessageLevel.Warning)     # e.g. GEOS failing on invalid data
            msg = None
        if msg:
            return msg
    return None


def _area_problem(layer, items, primary, eps, tiny):
    """A new overlap or a new enclosed gap between the changed polygons and
    the other polygons of their layer."""
    bb = None
    for e, g in items:
        d = e.orig_geom.symDifference(g)
        if d is None or d.isEmpty():
            continue
        r = d.boundingBox()
        bb = core.bbox_union(bb, (r.xMinimum(), r.yMinimum(), r.xMaximum(), r.yMaximum()))
    if bb is None:
        return None
    pad = 0.05 * max(bb[2] - bb[0], bb[3] - bb[1]) + 10.0 * eps
    bb = (bb[0] - pad, bb[1] - pad, bb[2] + pad, bb[3] + pad)
    rect = QgsGeometry.fromRect(QgsRectangle(*bb))
    frame = polyline_geom([(bb[0], bb[1]), (bb[2], bb[1]), (bb[2], bb[3]),
                           (bb[0], bb[3]), (bb[0], bb[1])])
    keys = {e.key for e, _g in items}
    old = [(e, e.orig_geom.intersection(rect)) for e, _g in items]
    new = [(e, g.intersection(rect)) for e, g in items]
    others = []
    for f in layer.getFeatures(bbox_request(bb)):
        if (layer.id(), f.id()) in keys:
            continue
        og = f.geometry()
        if geometry_problem(og):
            continue
        others.append((f.id(), og.intersection(rect)))
    for i, (e, ng) in enumerate(new):
        og_ = old[i][1]
        pairs = [(ofid, og, og) for ofid, og in others]
        pairs += [(new[j][0].fid, new[j][1], old[j][1]) for j in range(i + 1, len(new))]
        for ofid, o_new, o_old in pairs:
            grown = ng.intersection(o_new).area() - og_.intersection(o_old).area()
            if grown > tiny:
                return ("Refused: {} would overlap feature {} of the same layer ({:.4g} square "
                        "map units). Nothing was changed. Put the layer in edit mode if its "
                        "features should move along, or draw the line along the shared "
                        "boundary.".format(describe(e, primary), ofid, grown))
    rest = [g for _fid, g in others]
    gap_before = rect.difference(QgsGeometry.unaryUnion([g for _e, g in old] + rest))
    gap_after = rect.difference(QgsGeometry.unaryUnion([g for _e, g in new] + rest))
    if gap_after.isEmpty():
        return None
    pieces = gap_after.asGeometryCollection() if gap_after.isMultipart() else [gap_after]
    for piece in pieces:
        if piece.area() <= tiny or piece.intersects(frame):
            continue
        if not gap_before.isEmpty() and piece.intersection(gap_before).area() > tiny:
            continue                        # an existing gap that changed shape
        pt = piece.pointOnSurface().asPoint()
        fids = ", ".join(str(e.fid) for e, _g in new)
        return ("Refused: the reshape would leave a new gap of {:.4g} square map units near "
                "({:.3f}, {:.3f}) between feature {} in '{}' and its neighbours. Nothing was "
                "changed.".format(piece.area(), pt.x(), pt.y(), fids, layer.name()))
    return None
