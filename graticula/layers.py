"""The server's services as layers that QGIS opens itself, live and with the sign-in of the server's entry."""

from __future__ import annotations

import json
from urllib.parse import quote, urljoin

from qgis.core import (Qgis, QgsCoordinateReferenceSystem, QgsDataSourceUri, QgsMapBoxGlStyleConversionContext,
                       QgsMapBoxGlStyleConverter, QgsRasterLayer, QgsUnitTypes, QgsVectorLayer, QgsVectorTileLayer)
from qgis.PyQt.QtGui import QImage

from . import accounts
from .i18n import tr
from .portal import Portal, PortalError, send

FEATURES, IMAGES, TILES = "arcgisfeatureserver", "arcgismapserver", "xyzvectortiles"


def _esri(url: str, crs: str, authcfg: str, **more: str) -> str:
    uri = QgsDataSourceUri()
    for name, value in {"crs": crs, "url": url, **more}.items():
        uri.setParam(name, value)
    if authcfg:
        uri.setAuthConfigId(authcfg)
    return uri.uri(False)


def features(url: str, authcfg: str, reference: dict | None) -> str:
    """A feature layer's source; `url` ends in the layer's number."""
    crs = QgsCoordinateReferenceSystem(f"EPSG:{(reference or {}).get('latestWkid') or (reference or {}).get('wkid') or 4326}")
    return _esri(url, crs.authid() if crs.isValid() else "EPSG:4326", authcfg)


def images(url: str, authcfg: str) -> str:
    """A map or image service's source. An image service is not read in tiles: those can be LERC, which QGIS does not draw."""
    more = {"tiled": "false"} if url.endswith("/ImageServer") else {}
    return _esri(url, "EPSG:3857", authcfg, format="PNG32", layer="", **more)


def tiles(url: str, authcfg: str, most: int = 22) -> str:
    """A vector tile service's source.

    It is named as plain XYZ tiles: QGIS asks for an ArcGIS vector tile service's description without the sign-in, so one
    that is not public would not open.
    """
    template, style = quote(f"{url}/tile/{{z}}/{{y}}/{{x}}.pbf", safe=":/{}"), quote(f"{url}/resources/styles/root.json", safe=":/")
    return f"type=xyz&url={template}&zmin=0&zmax={most}&styleUrl={style}" + (f"&authcfg={authcfg}" if authcfg else "")


def service_of(layer) -> tuple[str, str] | None:
    """The server and the layer address of a map layer that came from a server signed in to, or None."""
    uri = QgsDataSourceUri()
    if layer.providerType() == TILES:
        uri.setEncodedUri(layer.source())
        url = uri.param("url").split("/tile/{z}")[0]
    elif layer.providerType() in (FEATURES, IMAGES):
        uri = QgsDataSourceUri(layer.source())
        url = uri.param("url").rstrip("/")
    else:
        return None
    return next(((s["url"], url) for s in accounts.servers() if url.startswith(s["url"] + "/")), None)


def make(url: str, name: str, kind: str, portal: Portal, only: int | None = None) -> list:
    """The map layers of a service: one for each layer of a feature service, or for `only` that one, and one for any other."""
    if kind == "Feature Service":
        about = portal.ask(url)
        return [QgsVectorLayer(features(f"{url}/{one['id']}", portal.authcfg, about.get("spatialReference")), one["name"], FEATURES)
                for one in sublayers(about) if only in (None, one["id"])]
    if kind == "Vector Tile Service":
        return [QgsVectorTileLayer(tiles(url, portal.authcfg), name)]
    return [QgsRasterLayer(images(url, portal.authcfg), name, IMAGES)]


def sublayers(about: dict) -> list[dict]:
    """A feature service's layers and tables, without its group layers."""
    return [l for l in (about.get("layers") or []) if l.get("type") != "Group Layer"] + (about.get("tables") or [])


def dress(layer: QgsVectorTileLayer) -> None:
    """Gives a vector tile layer the style that its service has. QGIS reads that without the sign-in too, and gets nothing."""
    base, url = service_of(layer)
    portal = accounts.portal(base)
    about = portal.ask(url)
    wkid = ((about.get("tileInfo") or {}).get("spatialReference") or {}).get("latestWkid")
    if wkid not in (3857, None):
        raise PortalError(tr("The tiles of {name} are not in Web Mercator, and QGIS would put them in the wrong place.", name=layer.name()))
    most = int(about.get("maxzoom") or 22)
    if most != 22:
        layer.setDataSource(tiles(url, portal.authcfg, most), layer.name(), layer.providerType())
    root = f"{url}/resources/styles/root.json"
    style = portal.ask(root)
    context = QgsMapBoxGlStyleConversionContext()
    context.setTargetUnit(QgsUnitTypes.RenderUnit.RenderMillimeters)
    context.setPixelSizeConversionFactor(25.4 / 96)
    if isinstance(style.get("sprite"), str):
        _sprites(portal, urljoin(root, style["sprite"]), context)
    converter = QgsMapBoxGlStyleConverter()
    if converter.convert(style, context) != QgsMapBoxGlStyleConverter.Result.Success:
        raise PortalError(converter.errorMessage())
    layer.setRenderer(converter.renderer().clone())
    if converter.labeling():
        layer.setLabeling(converter.labeling().clone())
        layer.setLabelsEnabled(True)
    layer.triggerRepaint()


def _sprites(portal: Portal, address: str, context: QgsMapBoxGlStyleConversionContext) -> None:
    """The style's pictures. A style without them still draws the rest."""
    try:
        status, index = send(address + ".json", portal.authcfg)
        status2, sheet = send(address + ".png", portal.authcfg) if status < 400 else (404, b"")
        picture = QImage.fromData(sheet)
        if status2 < 400 and not picture.isNull():
            context.setSprites(picture, json.loads(index))
    except (PortalError, ValueError):
        pass


BROWSER = {"Map Service": Qgis.BrowserLayerType.Raster, "Image Service": Qgis.BrowserLayerType.Raster,
           "Vector Tile Service": Qgis.BrowserLayerType.VectorTile}
SHAPES = {"esriGeometryPoint": Qgis.BrowserLayerType.Point, "esriGeometryMultipoint": Qgis.BrowserLayerType.Point,
          "esriGeometryPolyline": Qgis.BrowserLayerType.Line, "esriGeometryPolygon": Qgis.BrowserLayerType.Polygon}
