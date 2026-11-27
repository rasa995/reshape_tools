# -*- coding: utf-8 -*-
"""Reshape Tools toolbar: one tool button with a drop-down arrow (like the
Vertex Tool button). Clicking the button toggles the map tool; the arrow
opens the settings: mode, options and help."""

from types import SimpleNamespace

from qgis.core import QgsApplication, QgsProject, QgsSettings
from qgis.PyQt.QtWidgets import (
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QToolBar,
    QToolButton,
    QWidget,
    QWidgetAction,
)

try:  # Qt6
    from qgis.PyQt.QtGui import QAction, QActionGroup
except ImportError:  # Qt5
    from qgis.PyQt.QtWidgets import QAction, QActionGroup

from .geom_utils import TITLE, editable_layers
from .reshape_tool import MODE_INDEPENDENT, MODE_TOPO

SETTINGS = "ReshapeTools/"

HINT_TOPO = ("Topological: draw a line that starts and ends on a boundary (or crosses it). "
             "The feature the line spans the furthest is reshaped, and the same boundary in "
             "the other layers in edit mode moves with it: polygons lying on the same side "
             "(copies on top of it) and lines running along it. Neighbours on the other "
             "side keep their shape, which can leave a gap or overlap, as in ArcGIS Pro.\n\n"
             "With the option 'Pull neighbouring polygons along', the neighbours on the "
             "other side move too, so shared boundaries stay identical, and features "
             "connected to the replaced stretch (where a shared part ends, or a line ends on "
             "it) stretch along and stay connected.")
HINT_INDEPENDENT = ("Independent: every feature of the layers in edit mode that the line "
                    "crosses is reshaped on its own, as the standard Reshape tool would do it "
                    "in each layer (only the selected ones, if features are selected). Use it "
                    "for layers on top of each other that do not share their boundaries.\n\n"
                    "A polygon on the other side of the replaced boundary (the neighbour) keeps "
                    "its shape unless 'Pull neighbouring polygons along' is ticked; Tab switches which side "
                    "is reshaped.")
HINT_GENERAL = ("Drawing: left click adds a vertex, right click or Enter applies, Backspace "
                "removes the last vertex, Esc cancels. Snapping and the Advanced Digitizing "
                "panel work as with the QGIS digitizing tools.\n\n"
                "Rules (as ArcGIS Pro's Reshape tool): the feature takes the shape of the line "
                "between the first and the last place where the line crosses or touches it. "
                "A polygon grows where the line runs outside it and is cut where it runs "
                "inside (the piece with the greatest perimeter is kept). Tab / Shift+Tab shows "
                "the other possible result. A line touched only once is reshaped from there "
                "(its shorter side is replaced, so you can also extend it from its end) when "
                "'Reshape lines with a single intersection' is ticked.\n\n"
                "While drawing, the stretch that will be replaced (dashed orange), the new "
                "boundary (magenta) and the area in between are shown, with a box next to the "
                "cursor saying what will change, or why it would be refused.\n\n"
                "Only layers in edit mode are changed. Nothing is written if a geometry would "
                "become invalid or fold back onto itself, or (option) if polygons would get a "
                "new overlap or gap within their layer. Every reshape is one undoable edit per "
                "layer (Ctrl+Z).")

# (attribute, settings key, label, tooltip, default)
OPTIONS = (
    ("act_single", "single_intersection", "Reshape lines with a single intersection",
     "A line that the reshape line touches or crosses only once is reshaped from there: its "
     "shorter side is replaced by the reshape line (also extends a line from its end). "
     "Otherwise lines are only reshaped where the reshape line touches them twice or more.",
     True),
    ("act_pull", "pull_neighbours", "Pull neighbouring polygons along",
     "On: the neighbours on the other side of the reshaped boundary move too (one grows, "
     "the other shrinks), so shared boundaries stay identical, and lines ending on the "
     "boundary stay connected. Off (default, as in ArcGIS Pro): only the reshaped feature, "
     "its copies on the same side in other layers and lines along the boundary change; the "
     "neighbour keeps its shape. Independent of QGIS topological editing.", False),
    ("act_area", "area_checks", "Refuse new gaps and overlaps within a layer",
     "With 'Pull neighbouring polygons along' on: before writing, check that no polygon gets a new "
     "overlap with another polygon of its layer, and that no new enclosed gap appears between "
     "them. Without that option neighbours are left as they are on purpose, so this "
     "check is not made.", True),
    ("act_preview", "preview", "Show preview while drawing",
     "Compute and show the result while the line is drawn.", True),
)


def _to_bool(v, default):
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).lower() in ("true", "1", "yes")


def _to_float(v, default):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _widget_action(menu, widget):
    act = QWidgetAction(menu)
    act.setDefaultWidget(widget)
    menu.addAction(act)
    return act


class ReshapeToolbar(QToolBar):

    def __init__(self, iface, tool_action, parent=None):
        super().__init__(TITLE, parent)
        self.setObjectName("ReshapeToolsToolbar")
        self.setToolTip(TITLE)
        self.iface = iface

        self.btn_tool = QToolButton()
        self.btn_tool.setDefaultAction(tool_action)
        self.btn_tool.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.menu = QMenu(self.btn_tool)
        self.menu.setToolTipsVisible(True)
        self.btn_tool.setMenu(self.menu)
        self.addWidget(self.btn_tool)

        # ---- mode
        self.menu_mode = self.menu.addMenu("Mode")
        self.menu_mode.setToolTipsVisible(True)
        group = QActionGroup(self)
        group.setExclusive(True)
        self.act_topo = QAction("Topological (shared boundaries move together)", self)
        self.act_indep = QAction("Independent (each feature on its own)", self)
        for act, hint in ((self.act_topo, HINT_TOPO), (self.act_indep, HINT_INDEPENDENT)):
            act.setCheckable(True)
            act.setToolTip(hint)
            act.setStatusTip(hint)
            group.addAction(act)
            self.menu_mode.addAction(act)

        # ---- layers (information only: all layers in edit mode take part)
        self.act_layers = QAction("Layers: all line/polygon layers in edit mode", self)
        self.act_layers.setEnabled(False)
        self.menu.addAction(self.act_layers)
        self.menu.aboutToShow.connect(self._update_layers_label)

        # ---- options
        self.menu_opt = self.menu.addMenu("Options")
        self.menu_opt.setToolTipsVisible(True)
        for attr, _key, label, tip, _default in OPTIONS:
            act = QAction(label, self)
            act.setCheckable(True)
            act.setToolTip(tip)
            setattr(self, attr, act)
            self.menu_opt.addAction(act)
        self.menu_opt.addSeparator()
        eps_box = QWidget()
        el = QHBoxLayout(eps_box)
        el.setContentsMargins(24, 2, 6, 2)
        el.addWidget(QLabel("Shared-edge tolerance"))
        self.sp_eps = QDoubleSpinBox()
        self.sp_eps.setDecimals(6)
        self.sp_eps.setRange(0.000001, 10.0)
        self.sp_eps.setToolTip("Boundaries closer than this (in layer units) count as shared "
                               "and move together; the reshape line counts as touching a "
                               "boundary within this distance.")
        el.addWidget(self.sp_eps)
        _widget_action(self.menu_opt, eps_box)

        # ---- help
        self.menu.addSeparator()
        icon = QgsApplication.getThemeIcon("/mActionHelpContents.svg")
        self.act_help = QAction(icon, "Help…", self)
        self.act_help.setToolTip("How Reshape Tools works (current mode)")
        self.act_help.triggered.connect(self._show_help)
        self.menu.addAction(self.act_help)

        self._load_settings()
        self.act_topo.toggled.connect(self._mode_changed)
        self.sp_eps.valueChanged.connect(self._save_settings)
        for attr, _key, _label, _tip, _default in OPTIONS:
            getattr(self, attr).toggled.connect(self._save_settings)

        prj = QgsProject.instance()
        self._signals = [(prj.layersAdded, self._update_layers_label),
                         (prj.layersRemoved, self._update_layers_label)]
        for sig, slot in self._signals:
            sig.connect(slot)
        self._update_layers_label()

    # ------------------------------------------------------------ public
    def mode(self):
        return MODE_INDEPENDENT if self.act_indep.isChecked() else MODE_TOPO

    def current_settings(self):
        # neighbours on the other side of a reshaped boundary follow only with
        # the option on (independent of QGIS topological editing); without it
        # they keep their shape (as in ArcGIS Pro), so new gaps / overlaps
        # with them are intended
        pull = self.act_pull.isChecked()
        return SimpleNamespace(mode=self.mode(), eps=self.sp_eps.value(),
                               single=self.act_single.isChecked(),
                               pull=pull,
                               area_checks=self.act_area.isChecked() and pull,
                               preview=self.act_preview.isChecked())

    def cleanup(self):
        for sig, slot in self._signals:
            try:
                sig.disconnect(slot)
            except (TypeError, RuntimeError):
                pass

    # ------------------------------------------------------------ settings
    def _update_layers_label(self, *args):
        try:
            n = len(editable_layers())
        except RuntimeError:
            return
        self.act_layers.setText("Layers: all line/polygon layers in edit mode ({})".format(n))

    def _load_settings(self):
        s = QgsSettings()
        mode = int(_to_float(s.value(SETTINGS + "mode", MODE_TOPO), MODE_TOPO))
        (self.act_indep if mode == MODE_INDEPENDENT else self.act_topo).setChecked(True)
        self.sp_eps.setValue(_to_float(s.value(SETTINGS + "shared_tolerance", 0.001), 0.001))
        for attr, key, _label, _tip, default in OPTIONS:
            getattr(self, attr).setChecked(_to_bool(s.value(SETTINGS + key, default), default))
        self._update_mode_label()

    def _save_settings(self, *args):
        s = QgsSettings()
        s.setValue(SETTINGS + "mode", self.mode())
        s.setValue(SETTINGS + "shared_tolerance", self.sp_eps.value())
        for attr, key, _label, _tip, _default in OPTIONS:
            s.setValue(SETTINGS + key, getattr(self, attr).isChecked())

    def _mode_changed(self, *args):
        self._update_mode_label()
        self._save_settings()

    def _update_mode_label(self):
        topo = self.mode() == MODE_TOPO
        self.menu_mode.setTitle("Mode: " + ("Topological" if topo else "Independent"))
        self.menu_mode.setToolTip(HINT_TOPO if topo else HINT_INDEPENDENT)

    def _show_help(self):
        hint = HINT_TOPO if self.mode() == MODE_TOPO else HINT_INDEPENDENT
        QMessageBox.information(self, TITLE, hint + "\n\n" + HINT_GENERAL)
