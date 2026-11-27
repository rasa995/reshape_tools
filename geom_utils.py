# -*- coding: utf-8 -*-
"""Layer and geometry helpers of the Reshape Tools plugin (QGIS glue
around reshape_core): reading features into plain point lists and writing
them back with their Z/M values, multi type and curve type."""

import traceback

from qgis.core import (
    Qgis,
    QgsFeatureRequest,
    QgsGeometry,
    QgsLineString,
    QgsMessageLog,
    QgsMultiLineString,
    QgsMultiPolygon,
    QgsPointXY,
    QgsPolygon,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
    QgsWkbTypes,
)

from . import reshape_core as core

TITLE = "Reshape Tools"
LINE = Qgis.GeometryType.Line
POLY = Qgis.GeometryType.Polygon


def is_supported_layer(layer):
    return (isinstance(layer, QgsVectorLayer) and layer.isValid()
            and layer.geometryType() in (LINE, POLY))


def project_layers():
    return [l for l in QgsProject.instance().mapLayers().values() if is_supported_layer(l)]


def editable_layers():
    return [l for l in project_layers() if l.isEditable()]


def log_exception(level=Qgis.MessageLevel.Info):
    """Write the exception being handled to the message log (tab 'Reshape Tools')."""
    QgsMessageLog.logMessage(traceback.format_exc(), TITLE, level)


def geometry_problem(geom):
    if geom is None or geom.isNull() or geom.isEmpty():
        return "empty geometry"
    if QgsWkbTypes.isCurvedType(geom.wkbType()) and geom.constGet().hasCurvedSegments():
        return "geometry with arcs"
    return None


def straight(geom):
    """The same geometry as straight segments: a curve type without arcs
    becomes the equivalent LineString / Polygon type with the same vertices."""
    if QgsWkbTypes.isCurvedType(geom.wkbType()):
        return QgsGeometry(geom.constGet().segmentize())
    return geom


def zm_parts(geom):
    """[[[(x, y, z, m), ...] per ring] per part] of a straight geometry
    (a missing dimension is NaN); rings keep their closing vertex."""
    def pts(curve):
        return [(p.x(), p.y(), p.z(), p.m()) for p in curve.points()]
    out = []
    g = geom.constGet()
    geoms = [g.geometryN(i) for i in range(g.numGeometries())] if geom.isMultipart() else [g]
    for part in geoms:
        if geom.type() == LINE:
            out.append([pts(part)])
        else:
            rings = [pts(part.exteriorRing())]
            rings += [pts(part.interiorRing(i)) for i in range(part.numInteriorRings())]
            out.append(rings)
    return out


def geom_to_parts(geom):
    """QgsGeometry -> ('line'|'poly', parts) in 2D (see reshape_core):
    rings without their closing vertex."""
    geom = straight(geom)
    if geom.type() == LINE:
        lines = geom.asMultiPolyline() if geom.isMultipart() else [geom.asPolyline()]
        return "line", [[[(p.x(), p.y()) for p in ln]] for ln in lines]
    polys = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
    return "poly", [[core.dedupe([(p.x(), p.y()) for p in ring], closed=True) for ring in pl]
                    for pl in polys]


def _closed(kind, pts):
    return pts + [pts[0]] if kind == "poly" and pts else list(pts)


def _curve(pts, zm, has_z, has_m):
    if zm is None:
        return QgsLineString([QgsPointXY(x, y) for x, y in pts])
    vals = core.carry_zm(zm, pts)
    return QgsLineString([p[0] for p in pts], [p[1] for p in pts],
                         [v[0] for v in vals] if has_z else [],
                         [v[1] for v in vals] if has_m else [])


def _flat_zm(zm):
    """All original vertices with Z/M of a feature in one list: a vertex may
    move from one ring to another, it keeps its values."""
    return [v for part in zm for ring in part for v in ring]


def parts_to_geom(kind, parts, layer, was_multi, zm=None, has_z=False, has_m=False,
                  curved=False):
    """Geometry from the 2D parts; Z/M carried over from the original
    vertices (zm, as zm_parts) and interpolated for new ones. curved: write
    a curve type (no arcs). None if a part is too small."""
    if kind == "line" and any(len(part[0]) < 2 for part in parts):
        return None
    if kind == "poly" and any(len(ring) < 3 for part in parts for ring in part):
        return None
    geoms = []
    for pi, part in enumerate(parts):
        if kind == "line":
            src = zm[pi][0] if zm is not None and pi < len(zm) else (
                _flat_zm(zm) if zm is not None else None)
            geoms.append(_curve(part[0], src, has_z, has_m))
            continue
        poly = QgsPolygon()
        for ri, ring in enumerate(part):
            src = None
            if zm is not None:
                src = (zm[pi][ri] if pi < len(zm) and ri < len(zm[pi]) else _flat_zm(zm))
            curve = _curve(_closed(kind, ring), src, has_z, has_m)
            if ri == 0:
                poly.setExteriorRing(curve)
            else:
                poly.addInteriorRing(curve)
        geoms.append(poly)
    if len(geoms) == 1:
        geom = QgsGeometry(geoms[0])
    else:
        multi = QgsMultiLineString() if kind == "line" else QgsMultiPolygon()
        for g in geoms:
            multi.addGeometry(g)
        geom = QgsGeometry(multi)
    if curved:
        geom = QgsGeometry(geom.constGet().toCurveType())
    if was_multi or QgsWkbTypes.isMultiType(layer.wkbType()):
        geom.convertToMultiType()
    return geom


def bbox_request(bb):
    return QgsFeatureRequest().setFilterRect(QgsRectangle(*bb)).setNoAttributes()


def polyline_geom(pts):
    return QgsGeometry.fromPolylineXY([QgsPointXY(*p) for p in pts])


def polygon_geom(pts):
    return QgsGeometry.fromPolygonXY([[QgsPointXY(*p) for p in pts + pts[:1]]])
