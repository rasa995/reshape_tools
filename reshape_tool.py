# -*- coding: utf-8 -*-
"""
Map tool of the Reshape Tools plugin.

Draw a reshape line (left click adds a vertex, right click or Enter
finishes, Backspace removes the last vertex, Esc cancels). Snapping and the
Advanced Digitizing panel work as with the QGIS digitizing tools.

Modes
-----
Topological
    The feature the line spans the furthest is reshaped (ArcGIS Pro rules,
    see reshape_core). Every feature of the layers in edit mode whose
    boundary runs along the replaced stretch moves with it, so shared
    boundaries stay identical; features connected to the stretch (nodes)
    stretch along.
Independent
    Every feature of the layers in edit mode that the line crosses is
    reshaped on its own, as the QGIS / ArcGIS Reshape tool would.
"""

import html

from qgis.core import (
    Qgis,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsPointLocator,
    QgsPointXY,
    QgsProject,
)
from qgis.gui import QgsMapToolAdvancedDigitizing, QgsRubberBand, QgsSnapIndicator
from qgis.PyQt.QtCore import QEvent, QPoint, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QCursor, QTextDocument
from qgis.PyQt.QtWidgets import QFrame, QLabel, QToolTip

from . import reshape_core as core
from .commit import commit, make_entry, prepare
from .geom_utils import (
    LINE,
    POLY,
    TITLE,
    bbox_request,
    editable_layers,
    log_exception,
    polygon_geom,
    polyline_geom,
    project_layers,
)

MODE_TOPO = 0
MODE_INDEPENDENT = 1
PREVIEW_DELAY_MS = 120


def _tip_html(title, lines, warn=False):
    color = "#c05000" if warn else "#007a33"
    body = "".join("<div style='margin-top:2px'>{}</div>".format(html.escape(str(l), quote=False))
                   for l in lines if l)
    return ("<div><b style='color:{}'>{}</b>{}</div>"
            .format(color, html.escape(title, quote=False), body))


def _short_list(items, limit=5):
    items = list(items)
    if len(items) <= limit:
        return ", ".join(items)
    return ", ".join(items[:limit]) + " and {} more".format(len(items) - limit)


class InfoBox(QLabel):
    """Info box drawn on the canvas next to the cursor (unlike a Qt tooltip
    it does not hide by itself). Mouse events go through to the canvas."""
    OFFSET = QPoint(18, 18)
    MAX_WIDTH = 460

    def __init__(self, canvas):
        super().__init__(canvas)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setWordWrap(True)
        self.setMargin(6)
        self.setFrameShape(QFrame.Shape.Box)
        self.setPalette(QToolTip.palette())
        self.setAutoFillBackground(True)
        self._anchor = None
        self.hide()

    def show_text(self, text, anchor=None):
        doc = QTextDocument()
        doc.setDefaultFont(self.font())
        doc.setHtml(text)
        pad = 2 * (self.margin() + self.frameWidth()) + 4
        width = min(int(doc.idealWidth()) + pad, self.MAX_WIDTH)
        self.setText(text)
        self.setFixedWidth(width)
        self.setFixedHeight(self.heightForWidth(width))
        if anchor is not None:
            self._anchor = anchor
        self._place()
        self.show()
        self.raise_()

    def follow(self, anchor):
        self._anchor = anchor
        if self.isVisible():
            self._place()

    def _place(self):
        parent = self.parentWidget()
        if parent is None or self._anchor is None:
            return
        pos = self._anchor + self.OFFSET
        if pos.x() + self.width() > parent.width():
            pos.setX(self._anchor.x() - self.OFFSET.x() - self.width())
        if pos.y() + self.height() > parent.height():
            pos.setY(self._anchor.y() - self.OFFSET.y() - self.height())
        pos.setX(max(0, pos.x()))
        pos.setY(max(0, pos.y()))
        self.move(pos)


class Result:
    """What one reshape line does: the entries with their new parts, the
    stretches for the preview and the messages."""

    def __init__(self):
        self.ok = False
        self.reason = None
        self.entries = []               # editable entries with new_parts
        self.readonly = []              # entries that would change but are not editable
        self.primary = set()
        self.paths = []                 # [(old, new, crs)]
        self.option = 0
        self.options = 0
        self.crossed = 0
        self.notes = []
        self.check = None               # (ok, message) of the checks


class ReshapeMapTool(QgsMapToolAdvancedDigitizing):

    def __init__(self, iface, controls):
        self.iface = iface
        canvas = iface.mapCanvas()
        super().__init__(canvas, iface.cadDockWidget())
        self.controls = controls
        self.points = []                # placed vertices (map CRS, QgsPointXY)
        self.cursor = None              # current cursor position (map CRS)
        self.alt = 0                    # chosen alternative result (Tab)
        self.rb_sketch = QgsRubberBand(canvas, LINE)
        self.rb_sketch.setColor(QColor(200, 0, 0, 220))
        self.rb_sketch.setWidth(2)
        self.rb_old = QgsRubberBand(canvas, LINE)
        self.rb_old.setColor(QColor(255, 120, 0, 230))
        self.rb_old.setWidth(3)
        self.rb_old.setLineStyle(Qt.PenStyle.DashLine)
        self.rb_new = QgsRubberBand(canvas, LINE)
        self.rb_new.setColor(QColor(230, 0, 230, 200))
        self.rb_new.setWidth(4)
        self.rb_area = QgsRubberBand(canvas, POLY)
        self.rb_area.setColor(QColor(255, 120, 0, 60))
        self.rb_area.setStrokeColor(QColor(255, 120, 0, 0))
        self.snap_indicator = QgsSnapIndicator(canvas)
        self.info_box = InfoBox(canvas)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._preview)
        self.setAutoSnapEnabled(True)
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))

    # ------------------------------------------------------------ lifecycle
    def activate(self):
        super().activate()
        self.canvas().installEventFilter(self)

    def deactivate(self):
        self.canvas().removeEventFilter(self)
        self.reset()
        super().deactivate()

    def cleanup(self):
        self._timer.stop()
        self.reset()
        for rb in (self.rb_sketch, self.rb_old, self.rb_new, self.rb_area):
            self.canvas().scene().removeItem(rb)
        self.info_box.deleteLater()
        self.snap_indicator.setMatch(QgsPointLocator.Match())

    def reset(self):
        """Forget the line being drawn."""
        self._timer.stop()
        self.points = []
        self.alt = 0
        self._clear_preview()
        self.rb_sketch.reset(LINE)
        self.info_box.hide()
        try:
            self.cadDockWidget().clearPoints()
        except (AttributeError, RuntimeError):
            pass

    def _clear_preview(self):
        self.rb_old.reset(LINE)
        self.rb_new.reset(LINE)
        self.rb_area.reset(POLY)

    # ------------------------------------------------------------ events
    def eventFilter(self, obj, event):
        # Tab / Shift+Tab would move the keyboard focus away from the canvas
        if (event.type() == QEvent.Type.KeyPress and self.points
                and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)):
            step = -1 if (event.key() == Qt.Key.Key_Backtab
                          or event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 1
            self.alt += step
            self._preview()
            return True
        return False

    def keyPressEvent(self, e):
        key = e.key()
        if key == Qt.Key.Key_Escape:
            self.reset()
            e.accept()
        elif key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete) and self.points:
            self.points.pop()
            self.alt = 0
            self._update_sketch()
            self._schedule()
            e.accept()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.points:
            self.finish()
            e.accept()
        else:
            e.ignore()

    def cadCanvasMoveEvent(self, e):
        self.snap_indicator.setMatch(e.mapPointMatch())
        self.cursor = QgsPointXY(e.mapPoint())
        self.info_box.follow(e.pos())
        if self.points:
            self._update_sketch()
            self._schedule()

    def cadCanvasReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            self.finish()
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        pt = QgsPointXY(e.mapPoint())
        if self.points and pt == self.points[-1]:
            return
        self.points.append(pt)
        self.cursor = pt
        self.info_box.follow(e.pos())
        self._update_sketch()
        self._schedule()

    # ------------------------------------------------------------ drawing
    def _sketch_points(self, with_cursor=True):
        pts = list(self.points)
        if with_cursor and self.cursor is not None and pts and self.cursor != pts[-1]:
            pts.append(self.cursor)
        return pts

    def _update_sketch(self):
        pts = self._sketch_points()
        if len(pts) >= 2:
            self.rb_sketch.setToGeometry(QgsGeometry.fromPolylineXY(pts))
        else:
            self.rb_sketch.reset(LINE)

    def _schedule(self):
        if self.controls.current_settings().preview:
            self._timer.start(PREVIEW_DELAY_MS)

    def _preview(self):
        self._clear_preview()
        pts = self._sketch_points()
        if len(pts) < 2:
            self.info_box.hide()
            return
        cfg = self.controls.current_settings()
        try:
            res = self.compute(pts, cfg, self.alt, check=True)
        except Exception:                   # pylint: disable=broad-exception-caught
            log_exception(Qgis.MessageLevel.Warning)
            self.info_box.hide()
            return
        for old, new, crs in res.paths:
            if len(old) > 1:
                self.rb_old.addGeometry(polyline_geom(old), crs)
            if len(new) > 1:
                self.rb_new.addGeometry(polyline_geom(new), crs)
            ring = core.dedupe(old + list(reversed(new)), closed=True)
            if len(ring) >= 3 and core.polygon_area(ring) > 0.0:
                self.rb_area.addGeometry(polygon_geom(ring), crs)
        self._show_info(res)

    def _show_info(self, res):
        anchor = self.toCanvasCoordinates(self.cursor) if self.cursor else None
        if not res.ok:
            self.info_box.show_text(_tip_html("Nothing would be reshaped", [res.reason],
                                              warn=True), anchor)
            return
        lines = [self._counts_text(res.entries)]
        if res.options > 1:
            lines.append("Result {} of {} - Tab / Shift+Tab shows another one."
                         .format(res.option + 1, res.options))
        if res.readonly:
            lines.append("Not changed (layer not in edit mode): "
                         + _short_list(sorted({e.layer.name() for e in res.readonly})))
        if res.crossed:
            lines.append("{} crossed feature(s) do not share the reshaped boundary and stay "
                         "as they are (the Independent mode reshapes them).".format(res.crossed))
        lines.extend(res.notes)
        ok, msg = res.check if res.check else (True, None)
        if ok:
            lines.append("Right click or Enter to apply, Esc to cancel.")
            self.info_box.show_text(_tip_html("Reshape", lines), anchor)
        else:
            self.info_box.show_text(_tip_html("Would be refused", [msg] + lines[1:], warn=True),
                                    anchor)

    @staticmethod
    def _counts_text(entries):
        counts = {}
        for e in entries:
            counts[e.layer.name()] = counts.get(e.layer.name(), 0) + 1
        return "Changes - " + ", ".join("{}: {}".format(k, v) for k, v in sorted(counts.items()))

    # ------------------------------------------------------------ compute
    def compute(self, map_pts, cfg, alt=0, check=False):
        """Result of the reshape line map_pts (QgsPointXY in map CRS)."""
        res = Result()
        layers = editable_layers()
        if not layers:
            res.reason = "No line or polygon layer is in edit mode."
            return res
        groups = {}
        for layer in layers:
            groups.setdefault(layer.crs().toWkt(), []).append(layer)
        readonly = []
        if cfg.mode == MODE_TOPO:
            readonly = [l for l in project_layers() if not l.isEditable()]
        prj = QgsProject.instance()
        map_crs = self.canvas().mapSettings().destinationCrs()
        reasons = []
        for group in groups.values():
            crs = group[0].crs()
            xf = QgsCoordinateTransform(map_crs, crs, prj)
            try:
                sketch = [(p.x(), p.y()) for p in (xf.transform(q) for q in map_pts)]
            except Exception:               # pylint: disable=broad-exception-caught
                log_exception()
                reasons.append("The line cannot be transformed to the CRS of '{}'."
                               .format(group[0].name()))
                continue
            ro = [l for l in readonly if l.crs() == crs]
            plan, entries = self._plan(group, ro, sketch, cfg, alt)
            if not plan.ok:
                reasons.append(plan.reason)
                continue
            res.options = max(res.options, plan.options)
            res.option = plan.option
            res.crossed += len(plan.crossed)
            res.notes.extend(plan.notes)
            if plan.primary is not None:
                res.primary.add(plan.primary)
            for old, new in plan.paths:
                res.paths.append((old, new, crs))
            for key, parts in plan.changes.items():
                e = entries[key]
                e.new_parts = parts
                (res.entries if e.layer.isEditable() else res.readonly).append(e)
        if not res.entries:
            res.reason = reasons[0] if reasons else "Nothing to change."
            return res
        res.ok = True
        if check:
            ok, msg, _changed = prepare(res.entries, res.primary, cfg.eps, cfg.area_checks)
            res.check = (ok, msg)
        return res

    def _plan(self, layers, readonly_layers, sketch, cfg, alt):
        eps = cfg.eps
        bb = core.bbox_of(sketch, 2.0 * eps)
        entries = {}
        items = self._items(layers, readonly_layers, bb, entries)
        if cfg.mode == MODE_INDEPENDENT:
            return core.independent_plan(items, sketch, eps, cfg.single, alt, cfg.pull), entries
        plan = core.topological_plan(items, sketch, eps, cfg.single, alt, cfg.pull)
        if plan.ok and plan.paths:
            # the replaced stretch may reach beyond the line: read the features there too
            pts = [p for old, new in plan.paths for p in old + new]
            bb2 = core.bbox_union(bb, core.bbox_of(pts, 2.0 * eps))
            if bb2 != bb:
                items = self._items(layers, readonly_layers, bb2, entries)
                plan = core.topological_plan(items, sketch, eps, cfg.single, alt, cfg.pull)
        return plan, entries

    def _items(self, layers, readonly_layers, bb, entries):
        items = []
        try:
            active = self.iface.activeLayer()
        except Exception:                   # pylint: disable=broad-exception-caught
            active = None
        active_id = active.id() if active is not None else None
        for layer in list(layers) + list(readonly_layers):
            editable = layer.isEditable()
            selected = set(layer.selectedFeatureIds())
            is_active = layer.id() == active_id
            for f in layer.getFeatures(bbox_request(bb)):
                key = (layer.id(), f.id())
                e = entries.get(key)
                if e is None:
                    e = make_entry(layer, f)
                    if e is None:
                        continue
                    entries[key] = e
                items.append(core.Item(key, e.kind, e.parts, editable,
                                       f.id() in selected, is_active))
        return items

    # ------------------------------------------------------------ apply
    def finish(self):
        pts = self._sketch_points(with_cursor=False)
        self._timer.stop()
        if len(pts) < 2:
            self.reset()
            return
        cfg = self.controls.current_settings()
        try:
            res = self.compute(pts, cfg, self.alt)
            if not res.ok:
                self._report(res.reason, Qgis.MessageLevel.Warning)
            else:
                ok, info = commit(res.entries, "Reshape", res.primary, cfg.eps,
                                  cfg.area_checks)
                if not ok:
                    self._report(info, Qgis.MessageLevel.Warning)
                else:
                    self._report_done(res, info)
        except Exception as ex:             # pylint: disable=broad-exception-caught
            log_exception(Qgis.MessageLevel.Critical)
            self._report("Reshape failed ({}: {}); see the message log, tab '{}'."
                         .format(type(ex).__name__, ex, TITLE), Qgis.MessageLevel.Critical)
        self.reset()

    def _report_done(self, res, info):
        text = "Reshaped. Features changed - " + info + "."
        level = Qgis.MessageLevel.Success
        if res.readonly:
            text += (" Features sharing the boundary in layers NOT in edit mode were not "
                     "changed: " + ", ".join(sorted({e.layer.name() for e in res.readonly}))
                     + ".")
            level = Qgis.MessageLevel.Warning
        self._report(text, level)
        try:
            geoms = [(polyline_geom(new), crs) for _old, new, crs in res.paths if len(new) > 1]
            for g, crs in geoms:
                self.canvas().flashGeometries([g], crs)
        except Exception:                   # pylint: disable=broad-exception-caught
            log_exception()                 # only a visual hint

    def _report(self, text, level=Qgis.MessageLevel.Info, duration=6):
        self.iface.messageBar().pushMessage(TITLE, text, level, duration)
