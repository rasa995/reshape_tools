# -*- coding: utf-8 -*-
"""Integration tests with QGIS: memory layers, a real map canvas, the
toolbar, the map tool and plugin load/unload.

Run with the Python of QGIS (skipped without QGIS), from the plugin folder:

    "C:\\Program Files\\QGIS 3.44.x\\bin\\python-qgis-ltr.bat" -m unittest discover -s tests
    "C:\\Program Files\\QGIS 4.x\\bin\\python-qgis.bat" -m unittest discover -s tests
"""

import importlib
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from qgis.core import (
        QgsApplication,
        QgsCoordinateReferenceSystem,
        QgsFeature,
        QgsGeometry,
        QgsPointXY,
        QgsProject,
        QgsRectangle,
        QgsVectorLayer,
        QgsWkbTypes,
    )
    from qgis.gui import QgsAdvancedDigitizingDockWidget, QgsMapCanvas, QgsMapMouseEvent
    from qgis.PyQt.QtCore import QEvent, QObject, QPoint, Qt, pyqtSignal
    from qgis.PyQt.QtWidgets import QMainWindow
    HAVE_QGIS = True
except ImportError:
    HAVE_QGIS = False

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = None
CRS = "EPSG:3857"
A = "Polygon((0 0, 10 0, 10 10, 0 10, 0 0))"
B = "Polygon((10 0, 20 0, 20 10, 10 10, 10 0))"
BULGE = [(10, 2), (13, 4), (13, 6), (10, 8)]        # pushes the edge x=10 into B


def plugin_package():
    sys.path.insert(0, os.path.dirname(PLUGIN_DIR))
    try:
        return importlib.import_module(os.path.basename(PLUGIN_DIR))
    finally:
        sys.path.pop(0)


def layer(geom_type, name, wkts, crs=CRS, editable=True):
    lyr = QgsVectorLayer("{}?crs={}".format(geom_type, crs), name, "memory")
    feats = []
    for wkt in wkts:
        f = QgsFeature()
        f.setGeometry(QgsGeometry.fromWkt(wkt))
        feats.append(f)
    lyr.dataProvider().addFeatures(feats)
    QgsProject.instance().addMapLayer(lyr)
    if editable:
        lyr.startEditing()
    return lyr


def geoms(lyr):
    return [f.geometry() for f in sorted(lyr.getFeatures(), key=lambda f: f.id())]


class MessageBar:
    def __init__(self, messages):
        self.messages = messages

    def pushMessage(self, _title, text, level=None, duration=None):  # noqa: N802
        self.messages.append(text)


if HAVE_QGIS:
    class Iface(QObject):
        currentLayerChanged = pyqtSignal(object)

        def __init__(self):
            super().__init__()
            self.window = QMainWindow()
            self.canvas = QgsMapCanvas(self.window)
            self.canvas.resize(800, 600)
            self.canvas.setDestinationCrs(QgsCoordinateReferenceSystem(CRS))
            self.canvas.setExtent(QgsRectangle(-10, -10, 30, 20))
            self.cad = QgsAdvancedDigitizingDockWidget(self.canvas, self.window)
            self.messages = []
            self.bar = MessageBar(self.messages)

        def mapCanvas(self):
            return self.canvas

        def cadDockWidget(self):
            return self.cad

        def messageBar(self):
            return self.bar

        def activeLayer(self):
            return None

        def mainWindow(self):
            return self.window

        def addToolBar(self, tb):
            self.window.addToolBar(tb)

        def addPluginToVectorMenu(self, _menu, _action):
            pass

        def removePluginVectorMenu(self, _menu, _action):
            pass


@unittest.skipUnless(HAVE_QGIS, "QGIS is not available")
class Integration(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        global APP                                  # pylint: disable=global-statement
        if QgsApplication.instance() is None:
            APP = QgsApplication([], True)
            APP.initQgis()
        cls.pkg = plugin_package()
        cls.tool_mod = importlib.import_module(cls.pkg.__name__ + ".reshape_tool")

    def setUp(self):
        QgsProject.instance().clear()
        self.iface = Iface()
        self.plugin = self.pkg.classFactory(self.iface)
        self.plugin.initGui()
        self.tb = self.plugin.toolbar
        self.tool = self.plugin.tool
        self.tb.sp_eps.setValue(0.001)
        self.tb.act_topo.setChecked(True)
        self.tb.act_pull.setChecked(True)                   # neighbours follow
        for act in (self.tb.act_single, self.tb.act_area, self.tb.act_preview):
            act.setChecked(True)

    def tearDown(self):
        self.plugin.unload()
        QgsProject.instance().clear()

    def draw(self, pts, alt=0):
        self.tool.points = [QgsPointXY(x, y) for x, y in pts]
        self.tool.alt = alt
        self.tool.finish()

    # ---------------------------------------------------------------- UI
    def test_toolbar_is_one_button_with_menu(self):
        self.assertEqual(len(self.tb.actions()), 1)
        texts = [a.text() for a in self.tb.menu.actions() if a.text()]
        self.assertTrue(any(t.startswith("Mode:") for t in texts))
        self.assertTrue(any(t.startswith("Layers:") for t in texts))
        self.assertIn("Help…", texts)

    # ---------------------------------------------------------------- topological
    def test_shared_edge_across_layers(self):
        la = layer("Polygon", "parcels", [A])
        lb = layer("Polygon", "landuse", [B])
        ll = layer("LineString", "roads", ["LineString(10 -5, 10 15)"])
        self.draw(BULGE)
        ga, gb = geoms(la)[0], geoms(lb)[0]
        self.assertGreater(ga.area(), 100.0)
        self.assertAlmostEqual(ga.area() + gb.area(), 200.0)
        self.assertAlmostEqual(ga.intersection(gb).area(), 0.0)
        self.assertTrue(ga.touches(gb))
        line = geoms(ll)[0]
        self.assertAlmostEqual(line.length(), 7 + 2 * 13 ** 0.5 + 2 + 7, places=6)
        for lyr in (la, lb, ll):
            self.assertEqual(lyr.undoStack().count(), 1)

    def test_neighbour_kept_without_topological_editing(self):
        # as in ArcGIS Pro: the polygon and its copy in another layer change,
        # the neighbour keeps its shape (an overlap / gap in its layer is wanted)
        self.tb.act_pull.setChecked(False)
        QgsProject.instance().setTopologicalEditing(True)   # has no effect
        la = layer("Polygon", "test99", [A])
        lg = layer("Polygon", "geol", [A, B])
        self.draw(BULGE)
        ga = geoms(la)[0]
        gcopy, gb = geoms(lg)
        self.assertGreater(ga.area(), 100.0)
        self.assertAlmostEqual(ga.symDifference(gcopy).area(), 0.0)
        self.assertAlmostEqual(gb.area(), 100.0)
        self.assertEqual(lg.undoStack().count(), 1)

    def test_same_layer_neighbours(self):
        la = layer("Polygon", "parcels", [A, B])
        self.draw(BULGE)
        ga, gb = geoms(la)
        self.assertAlmostEqual(ga.area() + gb.area(), 200.0)
        self.assertAlmostEqual(ga.intersection(gb).area(), 0.0)
        self.assertEqual(la.undoStack().count(), 1)

    def test_node_between_three_polygons(self):
        la = layer("Polygon", "parcels", [A, "Polygon((10 0, 20 0, 20 5, 10 5, 10 0))",
                                          "Polygon((10 5, 20 5, 20 10, 10 10, 10 5))"])
        self.draw([(10, 2), (12, 3), (12, 7), (10, 8)])
        gs = geoms(la)
        self.assertTrue(all(g.isGeosValid() for g in gs))
        self.assertAlmostEqual(sum(g.area() for g in gs), 200.0)
        self.assertAlmostEqual(QgsGeometry.unaryUnion(gs).area(), 200.0)
        self.assertIn(QgsPointXY(12, 5), [QgsPointXY(v.x(), v.y()) for v in gs[1].vertices()])

    def test_readonly_neighbour_reported_and_refused(self):
        la = layer("Polygon", "parcels", [A])
        lb = layer("Polygon", "fixed", [B], editable=False)
        self.draw(BULGE)
        self.assertGreater(geoms(la)[0].area(), 100.0)     # other layer: no overlap check
        self.assertAlmostEqual(geoms(lb)[0].area(), 100.0)
        self.assertIn("NOT in edit mode", self.iface.messages[-1])

    def test_overlap_in_layer_refused(self):
        # C is in the same layer but does not share the edge: A would overlap it
        la = layer("Polygon", "parcels", [A, "Polygon((11 3, 12 3, 12 7, 11 7, 11 3))"])
        self.draw(BULGE)
        self.assertAlmostEqual(geoms(la)[0].area(), 100.0)
        self.assertIn("overlap", self.iface.messages[-1])
        self.assertEqual(la.undoStack().count(), 0)

    def test_alternative_result(self):
        la = layer("Polygon", "parcels", [A])
        self.draw([(2, 9), (2, 12), (8, 12), (8, 9)], alt=1)
        self.assertAlmostEqual(geoms(la)[0].area(), 12.0)

    def test_z_values_kept(self):
        la = layer("PolygonZ", "z", ["PolygonZ((0 0 1, 10 0 2, 10 10 3, 0 10 4, 0 0 1))"])
        self.draw(BULGE)
        g = geoms(la)[0]
        self.assertTrue(QgsWkbTypes.hasZ(g.wkbType()))
        zs = {(round(v.x(), 6), round(v.y(), 6)): v.z() for v in g.vertices()}
        self.assertEqual(zs[(10.0, 0.0)], 2.0)
        self.assertAlmostEqual(zs[(10.0, 2.0)], 2.2)

    def test_curve_layer_written_as_curve_type(self):
        la = layer("MultiSurface", "curves", ["MultiSurface(" + A[len("Polygon"):] + ")"])
        self.draw(BULGE)
        g = geoms(la)[0]
        self.assertEqual(QgsWkbTypes.displayString(g.wkbType()), "MultiSurface")
        self.assertGreater(g.area(), 100.0)

    # ---------------------------------------------------------------- independent
    def test_independent_overlapping_layers(self):
        la = layer("Polygon", "big", [A])
        lb = layer("Polygon", "small", ["Polygon((1 1, 9 1, 9 9, 1 9, 1 1))"])
        self.tb.act_indep.setChecked(True)
        self.draw([(2, 8), (2, 12), (8, 12), (8, 8)])
        self.assertAlmostEqual(geoms(la)[0].area(), 112.0)
        self.assertAlmostEqual(geoms(lb)[0].area(), 82.0)

    def test_line_extend_single_intersection(self):
        ll = layer("LineString", "roads", ["LineString(0 0, 10 0)"])
        self.draw([(10, 0), (15, 3)])
        self.assertAlmostEqual(geoms(ll)[0].length(), 10 + 34 ** 0.5)

    # ---------------------------------------------------------------- events
    def _event(self, kind, x, y, button):
        pix = self.iface.canvas.getCoordinateTransform().transform(QgsPointXY(x, y))
        ev = QgsMapMouseEvent(self.iface.canvas, kind, QPoint(int(round(pix.x())),
                                                                int(round(pix.y()))),
                              button, button, Qt.KeyboardModifier.NoModifier)
        return ev

    def test_mouse_drawing_and_preview(self):
        la = layer("Polygon", "parcels", [A])
        self.iface.canvas.setMapTool(self.tool)
        pts = [(5, 8), (5, 13), (7, 13), (7, 8)]
        for x, y in pts:
            self.tool.canvasMoveEvent(self._event(QEvent.Type.MouseMove, x, y,
                                                  Qt.MouseButton.NoButton))
            self.tool.canvasReleaseEvent(self._event(QEvent.Type.MouseButtonRelease, x, y,
                                                     Qt.MouseButton.LeftButton))
        self.assertEqual(len(self.tool.points), 4)
        self.tool._preview()
        self.assertIn("Changes", self.tool.info_box.text())
        self.tool.canvasReleaseEvent(self._event(QEvent.Type.MouseButtonRelease, 7, 8,
                                                 Qt.MouseButton.RightButton))
        self.assertGreater(geoms(la)[0].area(), 103.0)     # pixel positions, not exact
        self.assertEqual(la.undoStack().count(), 1)
        self.assertEqual(self.tool.points, [])


if __name__ == "__main__":
    unittest.main()
