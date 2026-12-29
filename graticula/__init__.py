"""Graticula for QGIS."""


def classFactory(iface):
    from .plugin import GraticulaPlugin

    return GraticulaPlugin(iface)
