"""The servers in QGIS's Browser panel. The branches read the server in a thread of the Browser's own."""

from __future__ import annotations

from pathlib import Path

from qgis.core import Qgis, QgsDataCollectionItem, QgsDataItemProvider, QgsErrorItem, QgsLayerItem
from qgis.gui import QgsDataItemGuiProvider
from qgis.PyQt.QtGui import QIcon

from . import accounts, layers
from .i18n import tr
from .portal import Portal, PortalError

ROOT = "graticula:"
LOGO = str(Path(__file__).parent / "icon.svg")
MARK = {"Feature Service": "mIconVector.svg", "Map Service": "mIconRaster.svg", "Image Service": "mIconRaster.svg",
        "Vector Tile Service": "mIconVectorTileLayer.svg"}


class Branch(QgsDataCollectionItem):
    """A branch whose children `load(self)` gives."""

    def __init__(self, parent, name: str, path: str, icon: str, load) -> None:
        super().__init__(parent, name, path, "graticula")
        self.setIconName(icon)
        self.load = load
        self.kids: list = []  # keeps the children's Python halves

    def createChildren(self) -> list:
        try:
            self.kids = self.load(self)
        except PortalError as e:
            text = tr("Your sign-in has ended. Sign in again from the server's menu.") if e.signed_out else str(e)
            self.kids = [QgsErrorItem(self, text, self.path() + "/error")]
        return self.kids


class Server(Branch):
    def __init__(self, parent, entry: dict) -> None:
        self.url = entry["url"]
        super().__init__(parent, f"{self.url.split('://')[1]} ({entry['user']})", f"{ROOT}/{self.url}", LOGO, _of_server)


class Service(Branch):
    """A feature service, whose children are its layers."""

    def __init__(self, parent, server: str, item: dict) -> None:
        self.server, self.item, self.url, self.kind = server, item, item["url"].rstrip("/"), item["type"]
        super().__init__(parent, item.get("title") or self.url.split("/")[-2], f"{parent.path()}/{item.get('id') or item['title']}",
                         MARK[self.kind], _of_service)


class Layer(QgsLayerItem):
    """What goes on the map as it is: a feature service's layer, or a whole service of another kind."""

    def __init__(self, parent, server: str, item: dict, name: str, path: str, url: str, uri: str, shape, provider: str) -> None:
        super().__init__(parent, name, path, uri, shape, provider)
        self.server, self.item, self.url, self.kind = server, item, url, item["type"]
        self.setState(Qgis.BrowserItemState.Populated)


def _of_root(root: Branch) -> list:
    return [Server(root, s) for s in accounts.servers()]


def _of_server(server: Server) -> list:
    path, url = server.path(), server.url
    folder = "mIconFolder.svg"
    made = [Branch(server, tr("My Content"), path + "/mine", folder, lambda b: _mine(b, url)),
            Branch(server, tr("My Groups"), path + "/groups", folder, lambda b: _groups(b, url)),
            Branch(server, tr("Organization"), path + "/all", folder, lambda b: services(b, url, *accounts.portal(url).search())),
            Branch(server, tr("Services Directory"), path + "/directory", folder, lambda b: _directory(b, url, ""))]
    for place, branch in enumerate(made):
        branch.setSortKey(place)  # in this order, whatever the language
    return made


def _mine(branch: Branch, url: str) -> list:
    portal = accounts.portal(url)
    made = [Branch(branch, title, f"{branch.path()}/{key}", "mIconFolder.svg", lambda b, key=key: services(b, url, *portal.content(key)))
            for key, title in portal.folders()]
    return made + services(branch, url, *portal.content())


def _groups(branch: Branch, url: str) -> list:
    portal = accounts.portal(url)
    return [Branch(branch, title, f"{branch.path()}/{key}", "mIconFolder.svg", lambda b, key=key: services(b, url, *portal.search(f'group:"{key}"')))
            for key, title in portal.groups()]


def _directory(branch: Branch, url: str, folder: str) -> list:
    inside, found = accounts.portal(url).directory(folder)
    return [Branch(branch, name, f"{branch.path()}/{name}", "mIconFolder.svg", lambda b, name=name: _directory(b, url, name))
            for name in (inside if not folder else [])] + services(branch, url, found)


def services(branch: Branch, server: str, items: list[dict], unread: int = 0) -> list:
    authcfg = (accounts.entry(server) or {}).get("authcfg", "")
    out: list = []
    for item in sorted(items, key=lambda i: (i.get("title") or "").casefold()):
        kind, url = item["type"], item["url"].rstrip("/")
        if kind == "Feature Service":
            out.append(Service(branch, server, item))
            continue
        name = item.get("title") or url.split("/")[-2]
        if kind == "Vector Tile Service":
            uri, provider = layers.tiles(url, authcfg), layers.TILES
        else:
            uri, provider = layers.images(url, authcfg), layers.IMAGES
        # The same name can be there as a feature and as a tile service, so the kind is in the path and the tooltip.
        made = Layer(branch, server, item, name, f"{branch.path()}/{kind}/{item.get('id') or name}", url, uri, layers.BROWSER[kind], provider)
        made.setIconName(MARK[kind])
        made.setToolTip(f"{kind}: {url}")
        out.append(made)
    if unread:
        out.append(QgsErrorItem(branch, tr("{n} more items are not listed. Search for them.", n=unread), branch.path() + "/unread"))
    return out


def _of_service(service: Service) -> list:
    portal: Portal = accounts.portal(service.server)
    about = portal.ask(service.url)
    tables = {t["id"] for t in about.get("tables") or []}
    out = []
    for one in layers.sublayers(about):
        url = f"{service.url}/{one['id']}"
        shape = Qgis.BrowserLayerType.TableLayer if one["id"] in tables else layers.SHAPES.get(one.get("geometryType"), Qgis.BrowserLayerType.Vector)
        out.append(Layer(service, service.server, service.item, one["name"], f"{service.path()}/{one['id']}", url,
                         layers.features(url, portal.authcfg, about.get("spatialReference")), shape, layers.FEATURES))
    return out


def offers(do, server: str, item: dict, url: str, name: str, layer: bool) -> list[tuple]:
    """What a service's menu offers here and in the panel; `layer` is for one layer of a feature service."""
    made = [(tr("Overwrite…"), lambda: do.overwrite(server, url, name))] if layer or item["type"] == "Feature Service" else []
    made += [(tr("Update from a Map Layer…"), lambda: do.update(server, url, name)),
            (tr("Take the Symbols of a Map Layer…"), lambda: do.draw(server, url, name))] if layer else []
    made.append((tr("Copy the Address"), lambda: do.copy(url)))
    if item.get("id"):
        made.append((tr("Open in Browser"), lambda: do.open(server, item["id"])))
    return made


class Provider(QgsDataItemProvider):
    def __init__(self) -> None:
        super().__init__()
        self.root = None

    def name(self) -> str:
        return "Graticula"

    def dataProviderKey(self) -> str:
        return "graticula"

    def capabilities(self):
        return Qgis.DataItemProviderCapability.NetworkSources

    def createDataItem(self, path: str, parent):
        if path:
            return None
        self.root = Branch(parent, "Graticula", ROOT, LOGO, _of_root)
        self.root.setIcon(QIcon(LOGO))
        return self.root


class Menus(QgsDataItemGuiProvider):
    """What the Browser's items offer. `actions` is the plugin, whose methods they run."""

    def __init__(self, actions) -> None:
        super().__init__()
        self.actions = actions

    def name(self) -> str:
        return "Graticula"

    def populateContextMenu(self, item, menu, _selected, _context) -> None:
        do = self.actions
        told: list = []
        if isinstance(item, Server):
            told = [(tr("Show in the Panel"), lambda: do.show(item.url)), (tr("Publish a Layer…"), lambda: do.publish(None, item.url)), (tr("Refresh"), item.refresh),
                      (tr("Open in Browser"), lambda: do.open(item.url, None)),
                      (tr("Sign In Again…"), lambda: do.sign_in(item.url)), (tr("Sign Out"), lambda: do.sign_out(item.url))]
        elif isinstance(item, (Service, Layer)):
            whole = isinstance(item, Service)
            made = offers(do, item.server, item.item, item.url, item.name(), not whole and item.kind == "Feature Service")
            told = [(tr("Add to Map"), lambda: do.add(item)), *made] if whole else made
        elif isinstance(item, Branch) and item.path() == ROOT:
            told = [(tr("Sign In to a Server…"), do.sign_in), (tr("Show the Panel"), do.show), (tr("Refresh"), item.refresh)]
        elif isinstance(item, Branch):
            told = [(tr("Refresh"), item.refresh)]
        first = menu.actions()[0] if menu.actions() else None
        for text, run in told:
            made = menu.addAction(text)
            made.triggered.connect(lambda _checked=False, run=run: run())
            menu.insertAction(first, made)
        if first and told:
            menu.insertSeparator(first)

    def handleDoubleClick(self, item, _context) -> bool:
        if isinstance(item, Branch) and item.path() == ROOT and not accounts.servers():
            self.actions.sign_in()
            return True
        if isinstance(item, Service):
            self.actions.add(item)
            return True
        return False
