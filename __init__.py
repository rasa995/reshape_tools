# -*- coding: utf-8 -*-


def classFactory(iface):
    from .reshape_plugin import ReshapeToolsPlugin
    return ReshapeToolsPlugin(iface)
