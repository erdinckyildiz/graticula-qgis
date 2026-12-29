"""The Graticula panel: a server's content, groups, organization and search in one place, as a portal shows them."""

from __future__ import annotations

import json

from qgis.core import Qgis, QgsApplication, QgsMimeDataUtils
from qgis.gui import QgsCustomDropHandler, QgsDockWidget, QgsFilterLineEdit
from qgis.PyQt.QtCore import QDateTime, QLocale, QSize, Qt, QTimer
from qgis.PyQt.QtWidgets import (QAbstractItemView, QComboBox, QFormLayout, QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QTabBar,
                                 QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from . import accounts, layers, tree, work
from .i18n import tr
from .portal import PortalError
from .search import GROUPS, KINDS, MINE, PLACES, SEEN, SORTS, find, ordered

ROLE = Qt.ItemDataRole.UserRole
DROP = "graticula"


def one_layer(about: dict, service: dict, sub: dict) -> dict:
    """A layer of a feature service, as a row of the panel."""
    return {**service, "layer": sub["id"], "name": sub["name"], "table": sub["id"] in {t["id"] for t in about.get("tables") or []},
            "shape": sub.get("geometryType")}


class Tree(QTreeWidget):
    """The rows. One dragged onto the map comes back to the plugin, which adds it as Add to Map does."""

    def mimeData(self, rows):
        uris = []
        for row in rows:
            about = row.data(0, ROLE) or {}
            if about.get("url"):
                uri = QgsMimeDataUtils.Uri()
                uri.layerType, uri.providerKey, uri.name, uri.uri = "custom", DROP, row.text(0), json.dumps(about)
                uris.append(uri)
        return QgsMimeDataUtils.encodeUriList(uris) if uris else None


class Drop(QgsCustomDropHandler):
    def __init__(self, add) -> None:
        super().__init__()
        self.add = add

    def customUriProviderKey(self) -> str:
        return DROP

    def handleCustomUriDrop(self, uri) -> None:
        # After the drop is over: adding asks the server, and the pointer would hang meanwhile.
        QTimer.singleShot(0, lambda about=json.loads(uri.uri): self.add(about))


class Panel(QgsDockWidget):
    """`actions` is the plugin, whose methods the rows and the buttons run."""

    def __init__(self, parent, actions) -> None:
        super().__init__("Graticula", parent)
        self.setObjectName("GraticulaPanel")
        self.actions, self.asked, self.next, self.fresh = actions, 0, -1, False
        inside = QWidget()
        self.setWidget(inside)
        box = QVBoxLayout(inside)
        box.setContentsMargins(6, 6, 6, 6)

        top = QHBoxLayout()
        self.server = QComboBox()
        self.server.setAccessibleName(tr("Server"))
        self.server.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.reread = self._tool("mActionRefresh.svg", tr("Refresh"))
        self.reread.clicked.connect(lambda: self.load())
        self.account = self._tool("mActionOptions.svg", tr("Server and sign-in"))
        self.account.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.account)
        menu.aboutToShow.connect(lambda: self.server_menu(menu))
        self.account.setMenu(menu)
        top.addWidget(self.server, 1)
        top.addWidget(self.reread)
        top.addWidget(self.account)
        box.addLayout(top)

        self.place = QTabBar()
        self.place.setDrawBase(False)
        self.place.setExpanding(False)
        self.place.setUsesScrollButtons(False)  # so the panel is never too narrow for its tabs
        self.place.setElideMode(Qt.TextElideMode.ElideNone)
        for text, key in PLACES:
            self.place.setTabData(self.place.addTab(tr(text)), key)
        box.addWidget(self.place)

        row = QHBoxLayout()
        self.words = QgsFilterLineEdit()
        self.words.setShowSearchIcon(True)
        self.words.setAccessibleName(tr("Search for"))
        self.narrow = self._tool("mActionFilter2.svg", tr("Filter and order"))
        self.narrow.setCheckable(True)
        row.addWidget(self.words, 1)
        row.addWidget(self.narrow)
        box.addLayout(row)

        self.filters = QWidget()
        form = QFormLayout(self.filters)
        form.setContentsMargins(0, 0, 0, 0)
        self.kind, self.sort, self.owner = QComboBox(), QComboBox(), QgsFilterLineEdit()
        self.kind.addItem(tr("Every kind"), "")
        for text, key in KINDS:
            self.kind.addItem(tr(text), key)
        for text, _field, _order in SORTS:
            self.sort.addItem(tr(text))
        self.owner.setPlaceholderText(tr("Anyone"))
        form.addRow(tr("Kind"), self.kind)
        form.addRow(tr("Owner"), self.owner)
        form.addRow(tr("Order"), self.sort)
        self.filters.hide()
        self.narrow.toggled.connect(self.filters.setVisible)
        box.addWidget(self.filters)

        self.list = Tree()
        self.list.setHeaderHidden(True)
        self.list.setUniformRowHeights(True)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.list.setExpandsOnDoubleClick(False)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.menu)
        self.list.itemActivated.connect(self.activated)
        self.list.itemExpanded.connect(self.opened_row)
        self.list.itemSelectionChanged.connect(self.chosen)
        box.addWidget(self.list, 1)

        self.about = QLabel()
        self.about.setWordWrap(True)
        self.about.setTextFormat(Qt.TextFormat.PlainText)
        self.about.hide()
        box.addWidget(self.about)

        foot = QHBoxLayout()
        self.said = QLabel()
        self.said.setWordWrap(True)
        self.more, self.again = QPushButton(tr("Show More")), QPushButton()
        self.more.clicked.connect(lambda: self.load(self.next))
        self.again.clicked.connect(self.enter)
        foot.addWidget(self.said, 1)
        foot.addWidget(self.more)
        foot.addWidget(self.again)
        box.addLayout(foot)

        last = QHBoxLayout()
        self.go = QPushButton(tr("Add to Map"))
        self.go.clicked.connect(self.add)
        self.publish = QPushButton(tr("Publish a Layer…"))
        self.publish.clicked.connect(lambda: self.actions.publish(None, self.server.currentData() or ""))
        last.addWidget(self.go)
        last.addWidget(self.publish)
        last.addStretch(1)
        box.addLayout(last)

        # Typing asks once it pauses; everything else asks at once.
        self.pause = QTimer(self)
        self.pause.setSingleShot(True)
        self.pause.setInterval(400)
        self.pause.timeout.connect(lambda: self.load())
        for one in (self.words, self.owner):
            one.textChanged.connect(lambda: self.pause.start())
            one.returnPressed.connect(lambda: self.load())
        for one in (self.server, self.kind, self.sort):
            one.currentIndexChanged.connect(lambda: self.load())
        self.place.currentChanged.connect(lambda: self.load())
        self.servers()

    @staticmethod
    def _tool(icon: str, text: str) -> QToolButton:
        made = QToolButton()
        made.setIcon(QgsApplication.getThemeIcon(icon))
        made.setAutoRaise(True)
        made.setToolTip(text)
        made.setAccessibleName(text)
        return made

    def sizeHint(self) -> QSize:
        return QSize(340, 600)

    # -- servers ----------------------------------------------------------------------------
    def servers(self, server: str = "") -> None:
        """Reads the list of servers again and what the chosen one has."""
        server = server or self.server.currentData()
        self.server.blockSignals(True)
        self.server.clear()
        for s in accounts.servers():
            self.server.addItem(f"{s['url'].split('://')[1]} ({s['user']})", s["url"])
        self.server.setCurrentIndex(max(0, self.server.findData(server)))
        self.server.blockSignals(False)
        self.fresh = False
        if self.isVisible():
            self.first()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self.first)

    def first(self) -> None:
        """Asks when the panel is first seen, unless that would put up the master password's window as QGIS starts."""
        if self.fresh:
            return
        manager = QgsApplication.authManager()
        if self.server.count() and not manager.masterPasswordIsSet() and not manager.passwordHelperEnabled():
            self.stop(tr("QGIS asks for your master password to use the sign-in."), tr("Show the Content"))
            return
        self.load()

    def server_menu(self, menu: QMenu) -> None:
        menu.clear()
        server, do = self.server.currentData(), self.actions
        offers = [(tr("Open in Browser"), lambda: do.open(server, None)), (tr("Sign In Again…"), lambda: do.sign_in(server)),
                  (tr("Sign Out"), lambda: do.sign_out(server))] if server else []
        for text, run in [*offers, (tr("Sign In to a Server…"), do.sign_in)]:
            menu.addAction(text).triggered.connect(lambda _checked=False, run=run: run())

    def enter(self) -> None:
        if self.again.property("sign in"):
            self.actions.sign_in(self.server.currentData() or "")  # which has the panel read again
        else:
            self.load()

    def stop(self, text: str, button: str = "", sign_in: bool = False) -> None:
        self.said.setText(text)
        self.more.hide()
        self.again.setText(button)
        self.again.setProperty("sign in", sign_in)
        self.again.setVisible(bool(button))
        QTimer.singleShot(0, self.fit)

    def refused(self, error: Exception, server: str) -> None:
        if isinstance(error, PortalError) and error.signed_out:
            self.stop(tr("Your sign-in to {server} has ended.", server=server.split("://")[1]), tr("Sign In Again…"), True)
        else:
            self.stop(str(error), tr("Try Again"))

    # -- reading ----------------------------------------------------------------------------
    def load(self, start: int = 1) -> None:
        self.pause.stop()
        self.asked += 1
        self.fresh = True
        asked, server, place = self.asked, self.server.currentData(), self.place.tabData(self.place.currentIndex())
        words, kind, owner, sort = self.words.text(), self.kind.currentData(), self.owner.text() if place != MINE else "", self.sort.currentIndex()
        self.owner.setEnabled(place != MINE)
        self.words.setPlaceholderText(tr("Search in {place}", place=self.place.tabText(self.place.currentIndex())))
        self.narrow.setChecked(self.narrow.isChecked() or bool(kind or owner))
        for one in (self.place, self.words, self.narrow, self.reread, self.publish):
            one.setEnabled(bool(server))
        if not server:
            self.list.clear()
            self.stop(tr("Sign in to see a server's services here."), tr("Sign In to a Server…"), True)
            return
        browse = place in (MINE, GROUPS) and not (words.strip() or kind or owner.strip())
        self.stop(tr("Searching…") if words.strip() else tr("Reading…"))

        def job(_say, _feedback) -> dict:
            portal = accounts.portal(server)
            if not browse:
                return find(portal, words, place, kind, owner, sort, start)
            if place == GROUPS:
                return {"groups": portal.groups()}
            items, unread = portal.content()
            return {"folders": portal.folders(), "results": ordered(items, sort), "unread": unread}

        def done(page, error) -> None:
            if asked != self.asked:  # an answer to what has changed since is dropped
                return
            if start == 1:
                self.list.clear()
            if error:
                self.refused(error, server)
                return
            for what in ("folders", "groups"):
                for key, title in sorted(page.get(what) or [], key=lambda f: f[1].casefold()):
                    self.branch({"open": what, "key": key, "server": server}, title)
            self.put(None, server, page)
            self.next = int(page.get("nextStart") or -1)
            self.stop(self.count(page, words))
            self.more.setVisible(self.next > 0)

        self._ask(job, done)

    def _ask(self, job, done) -> None:
        def safe(page, error) -> None:
            try:
                done(page, error)
            except RuntimeError:
                pass  # the panel or the row went away first

        work.start(tr("Reading…"), job, safe, hidden=True)

    def count(self, page: dict, words: str) -> str:
        rows = [self.list.topLevelItem(i).data(0, ROLE) or {} for i in range(self.list.topLevelItemCount())]
        shown, total = sum(1 for r in rows if r.get("url")), int(page.get("total") or 0)
        if self.next > 0:
            return tr("{n} of {total} services", n=shown, total=total)
        if rows:
            return tr("{n} services", n=shown) if shown else ""
        if "groups" in page:
            return tr("You are not in a group.")
        return tr("Nothing found. Try fewer words, or look in Everything.") if words.strip() or "folders" not in page else tr("You have no services yet.")

    def branch(self, about: dict, title: str) -> None:
        row = QTreeWidgetItem([title])
        row.setIcon(0, QgsApplication.getThemeIcon("mIconFolder.svg"))
        row.setData(0, ROLE, about)
        row.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        self.list.addTopLevelItem(row)

    def put(self, under: QTreeWidgetItem | None, server: str, page: dict) -> None:
        for item in page.get("results") or []:
            if not item.get("url"):
                continue
            row = QTreeWidgetItem([item.get("title") or item["id"]])
            row.setIcon(0, QgsApplication.getThemeIcon(tree.MARK[item["type"]]))
            row.setToolTip(0, f"{tr(_kind(item))}\n{item['url']}")
            row.setData(0, ROLE, {**item, "url": item["url"].rstrip("/"), "server": server})
            if item["type"] == "Feature Service":
                row.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
            self._hang(under, row)
        if page.get("unread"):
            self.note(under, tr("{n} more items are not listed. Search for them.", n=page["unread"]))

    def _hang(self, under: QTreeWidgetItem | None, row: QTreeWidgetItem) -> None:
        if under is None:
            self.list.addTopLevelItem(row)
        else:
            under.addChild(row)

    def note(self, under: QTreeWidgetItem | None, text: str) -> None:
        row = QTreeWidgetItem([text])
        row.setFlags(Qt.ItemFlag.ItemIsEnabled)
        row.setToolTip(0, text)
        self._hang(under, row)

    def opened_row(self, row: QTreeWidgetItem) -> None:
        """A folder, a group or a feature service is opened: it reads what is in it, once."""
        about = row.data(0, ROLE) or {}
        if row.childCount() or not about:
            return
        self.note(row, tr("Reading…"))
        server, sort = about["server"], self.sort.currentIndex()

        def job(_say, _feedback) -> dict:
            portal = accounts.portal(server)
            if about.get("url"):
                return {"service": portal.ask(about["url"])}
            found, unread = portal.content(about["key"]) if about["open"] == "folders" else portal.search(f'group:"{about["key"]}"')
            return {"results": ordered(found, sort), "unread": unread}

        def done(page, error) -> None:
            row.takeChildren()
            if error:
                row.setExpanded(False)  # opening it again asks again
                self.refused(error, server)
                return
            self.put(row, server, page)
            for sub in layers.sublayers(page.get("service") or {}):
                one = one_layer(page["service"], about, sub)
                made = QTreeWidgetItem([sub["name"]])
                shape = Qgis.BrowserLayerType.TableLayer if one["table"] else layers.SHAPES.get(one["shape"], Qgis.BrowserLayerType.Vector)
                made.setIcon(0, QgsApplication.getThemeIcon(SHAPE_ICONS.get(shape, "mIconVector.svg")))
                made.setData(0, ROLE, one)
                row.addChild(made)
            if not row.childCount():
                self.note(row, tr("This service has no layer.") if about.get("url") else tr("No services here."))

        self._ask(job, done)

    # -- the rows ---------------------------------------------------------------------------
    def items(self) -> list[dict]:
        found = [row.data(0, ROLE) for row in self.list.selectedItems()]
        return [about for about in found if about and about.get("url")]

    def chosen(self) -> None:
        items = self.items()
        self.go.setEnabled(bool(items))
        self.about.setVisible(len(items) == 1)
        if len(items) != 1:
            return
        one = items[0]
        when = QLocale().toString(QDateTime.fromMSecsSinceEpoch(int(one.get("modified") or 0)).date(), QLocale.FormatType.ShortFormat)
        lines = [" · ".join((tr(_kind(one)), one.get("owner") or "", when)),
                 tr("Who can see it: {who}", who=tr(SEEN.get(one.get("access"), "Everyone"))), " ".join((one.get("snippet") or "").split())[:300]]
        self.about.setText("\n".join(l for l in lines if l))
        self.fit()

    def fit(self) -> None:
        """A dock gives a label of several lines the room of one, so its height is asked for."""
        for label in (self.about, self.said):
            label.setMinimumHeight(max(0, label.heightForWidth(label.width())))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        QTimer.singleShot(0, self.fit)

    def activated(self, row: QTreeWidgetItem, _column: int) -> None:
        about = row.data(0, ROLE) or {}
        if about.get("url"):
            self.actions.add_row(about)
        elif about:
            row.setExpanded(not row.isExpanded())

    def add(self) -> None:
        for about in self.items():
            self.actions.add_row(about)

    def menu(self, where) -> None:
        items = self.items()
        if not items:
            return
        menu = QMenu(self)
        menu.addAction(tr("Add to Map")).triggered.connect(self.add)
        if len(items) == 1:
            one = items[0]
            layer = "layer" in one
            for text, run in tree.offers(self.actions, one["server"], one, f"{one['url']}/{one['layer']}" if layer else one["url"],
                                         one["name"] if layer else one.get("title") or one["id"], layer):
                menu.addAction(text).triggered.connect(lambda _checked=False, run=run: run())
        menu.popup(self.list.viewport().mapToGlobal(where))


SHAPE_ICONS = {Qgis.BrowserLayerType.Point: "mIconPointLayer.svg", Qgis.BrowserLayerType.Line: "mIconLineLayer.svg",
               Qgis.BrowserLayerType.Polygon: "mIconPolygonLayer.svg", Qgis.BrowserLayerType.TableLayer: "mIconTableLayer.svg"}


def _kind(item: dict) -> str:
    return next((text for text, key in KINDS if key == item["type"]), item["type"])
