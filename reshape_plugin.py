# -*- coding: utf-8 -*-
"""Plugin entry: Reshape Tools toolbar, menu entry, map tool."""

import os

from qgis.PyQt.QtGui import QIcon

try:  # Qt6
    from qgis.PyQt.QtGui import QAction
except ImportError:  # Qt5
    from qgis.PyQt.QtWidgets import QAction

from .geom_utils import TITLE
from .reshape_tool import ReshapeMapTool
from .reshape_toolbar import ReshapeToolbar

MENU = "&Reshape Tools"


class ReshapeToolsPlugin:

    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.toolbar = None
        self.tool = None

    def initGui(self):
        icon = QIcon(os.path.join(os.path.dirname(__file__), "icon.svg"))
        self.action = QAction(icon, "Reshape (multi-layer)", self.iface.mainWindow())
        self.action.setCheckable(True)
        self.action.setToolTip("{}: reshape the features of all layers in edit mode with one "
                               "line; shared boundaries move together".format(TITLE))
        self.action.triggered.connect(self._toggle)

        self.toolbar = ReshapeToolbar(self.iface, self.action, self.iface.mainWindow())
        self.iface.addToolBar(self.toolbar)
        self.iface.addPluginToVectorMenu(MENU, self.action)

        self.tool = ReshapeMapTool(self.iface, self.toolbar)
        self.tool.setAction(self.action)

    def _toggle(self, checked):
        canvas = self.iface.mapCanvas()
        if checked:
            canvas.setMapTool(self.tool)
        elif canvas.mapTool() is self.tool:
            canvas.unsetMapTool(self.tool)

    def unload(self):
        canvas = self.iface.mapCanvas()
        if self.tool is not None:
            if canvas.mapTool() is self.tool:
                canvas.unsetMapTool(self.tool)
            self.tool.cleanup()
        if self.action is not None:
            self.iface.removePluginVectorMenu(MENU, self.action)
        if self.toolbar is not None:
            self.toolbar.cleanup()
            self.iface.mainWindow().removeToolBar(self.toolbar)
            self.toolbar.deleteLater()
        self.tool = None
        self.toolbar = None
        self.action = None
