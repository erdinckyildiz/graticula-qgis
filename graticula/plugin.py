"""The plugin: a panel, a branch in the Browser panel, a menu under Web, and entries in the layers' own menus."""

from __future__ import annotations

from qgis.core import Qgis, QgsApplication, QgsMapLayerType, QgsMessageLog, QgsProject, QgsSettings, QgsVectorLayer, QgsVectorTileLayer
from qgis.gui import QgsGui
from qgis.PyQt.QtCore import Qt, QTimer, QUrl
from qgis.PyQt.QtGui import QDesktopServices, QIcon
from qgis.PyQt.QtWidgets import QAction, QApplication, QDialog, QMessageBox, QPushButton

from . import accounts, dialogs, layers, panel, tree, work
from .i18n import tr
from .portal import PortalError

MENU = "Graticula"
CLOSED = "graticula/panel_closed"


class GraticulaPlugin:
    def __init__(self, iface) -> None:
        self.iface = iface
        self.actions: list[QAction] = []

    def initGui(self) -> None:
        window = self.iface.mainWindow()
        self.panel, self.drop = panel.Panel(window, self), panel.Drop(self.add_row)
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.panel)
        # QGIS puts back its own panels before a plugin's is there, so this one is put back here.
        window.restoreDockWidget(self.panel)
        self.panel.setVisible(not QgsSettings().value(CLOSED, False, type=bool))
        self.panel.toggleViewAction().toggled.connect(lambda shown: QgsSettings().setValue(CLOSED, not shown))
        self.iface.registerCustomDropHandler(self.drop)
        toggle = QAction(QIcon(tree.LOGO), tr("Graticula Panel"), window)
        self.panel.setToggleVisibilityAction(toggle)
        self.iface.addPluginToWebMenu(MENU, toggle)
        self.iface.addWebToolBarIcon(toggle)
        self.actions.append(toggle)
        for text, run, icon in ((tr("Publish a Layer…"), self.publish, "mActionSharingExport.svg"), (tr("Sign In to a Server…"), self.sign_in, "")):
            action = QAction(QgsApplication.getThemeIcon(icon) if icon else QIcon(tree.LOGO), text, window)
            action.triggered.connect(lambda _checked=False, run=run: run())
            action.setToolTip(f"{MENU}: {text}")
            self.iface.addPluginToWebMenu(MENU, action)
            if icon:
                self.iface.addWebToolBarIcon(action)
            self.actions.append(action)
        for text, run in ((tr("Publish to Graticula…"), lambda: self.publish(self.iface.activeLayer())),
                          (tr("Save the Symbols to the Server"), self.save_symbols)):
            action = QAction(QIcon(tree.LOGO), text, window)
            action.triggered.connect(lambda _checked=False, run=run: run())
            self.iface.addCustomActionForLayerType(action, MENU, QgsMapLayerType.VectorLayer, True)
            self.actions.append(action)
        self.provider, self.menus = tree.Provider(), tree.Menus(self)
        QgsApplication.dataItemProviderRegistry().addProvider(self.provider)
        QgsGui.dataItemGuiProviderRegistry().addProvider(self.menus)
        QgsProject.instance().legendLayersAdded.connect(self.added)

    def unload(self) -> None:
        QgsProject.instance().legendLayersAdded.disconnect(self.added)
        self.iface.unregisterCustomDropHandler(self.drop)
        self.iface.removeDockWidget(self.panel)
        self.panel.deleteLater()
        QgsGui.dataItemGuiProviderRegistry().removeProvider(self.menus)
        QgsApplication.dataItemProviderRegistry().removeProvider(self.provider)
        for action in self.actions:
            self.iface.removePluginWebMenu(MENU, action)
            self.iface.removeWebToolBarIcon(action)
            self.iface.removeCustomActionForLayerType(action)
        self.actions.clear()

    # -- telling the user -------------------------------------------------------------------
    def say(self, text: str, made: dict | None = None, level=Qgis.MessageLevel.Success, button: tuple | None = None) -> None:
        """Shows a message; `made` is what a job gave, with its "notes" and the server's own "losses"."""
        bar, notes = self.iface.messageBar(), list((made or {}).get("notes") or [])
        if made and made.get("losses"):
            for loss in made["losses"]:
                QgsMessageLog.logMessage(f"{text} {loss}", MENU, Qgis.MessageLevel.Info)
            notes.append(tr("How the server draws it differs in places: see Log Messages, Graticula."))
        for note in notes:
            QgsMessageLog.logMessage(f"{text} {note}", MENU, Qgis.MessageLevel.Warning)
        # Something left out is to be read, so such a message stays until it is closed.
        item = bar.createMessage(MENU, " ".join([text, *notes]))
        if button:
            made = QPushButton(button[0])
            made.clicked.connect(lambda: (button[1](), bar.popWidget(item)))
            item.layout().addWidget(made)
        bar.pushWidget(item, Qgis.MessageLevel.Warning if notes and level == Qgis.MessageLevel.Success else level,
                       0 if notes or button or level == Qgis.MessageLevel.Critical else 8)

    def failed(self, error: Exception, server: str = "") -> None:
        if isinstance(error, PortalError) and error.signed_out and server:
            self.say(tr("Your sign-in to {server} has ended.", server=server.split("://")[1]), level=Qgis.MessageLevel.Critical,
                     button=(tr("Sign In Again…"), lambda: self.sign_in(server)))
            return
        self.say(str(error) if isinstance(error, PortalError) else f"{type(error).__name__}: {error}", level=Qgis.MessageLevel.Critical)

    def refresh(self, server: str = "") -> None:
        self.panel.servers(server)
        self.iface.reloadConnections()
        if self.provider.root is not None:
            try:
                self.provider.root.refresh()
            except RuntimeError:  # the Browser has made a new one since
                pass

    # -- servers ----------------------------------------------------------------------------
    def sign_in(self, server: str = "") -> bool:
        dialog = dialogs.SignIn(self.iface.mainWindow(), server)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        server = dialog.signed_in
        self.refresh(server)
        self.panel.setUserVisible(True)
        self.say(tr("You are signed in to {server}.", server=server.split("://")[1]))
        return True

    def sign_out(self, server: str) -> None:
        answer = QMessageBox.question(
            self.iface.mainWindow(), MENU,
            tr("Sign out of {server}? Layers from it that are not public stop working, also in saved projects.", server=server.split("://")[1]))
        if answer == QMessageBox.StandardButton.Yes:
            accounts.sign_out(server)
            self.refresh()

    def open(self, server: str, item: str | None) -> None:
        QDesktopServices.openUrl(QUrl(f"{server}/home/item.html?id={item}" if item else server))

    def copy(self, text: str) -> None:
        QApplication.clipboard().setText(text)

    def show(self, server: str = "") -> None:
        self.panel.setUserVisible(True)
        self.panel.servers(server)

    # -- the map ----------------------------------------------------------------------------
    def add(self, item) -> None:
        """Adds every layer of a feature service, in a group when there is more than one."""
        self.add_service(item.server, item.url, item.name(), item.kind)

    def add_row(self, about: dict) -> None:
        """Adds a row of the panel: a service, or one layer of it."""
        self.add_service(about["server"], about["url"], about.get("title") or about["url"].split("/")[-2], about["type"], about.get("layer"))

    def add_service(self, server: str, url: str, name: str, kind: str = "Feature Service", only: int | None = None) -> None:
        try:
            made = layers.make(url, name, kind, accounts.portal(server), only)
        except PortalError as e:
            self.failed(e, server)
            return
        good = [l for l in made if l.isValid()]
        if good:
            project = QgsProject.instance()
            if len(made) > 1:
                group = project.layerTreeRoot().insertGroup(0, name)
                project.addMapLayers(good, False)
                for layer in good:
                    group.addLayer(layer)
            else:
                project.addMapLayers(good)
        bad = [f"{l.name()}: {l.error().summary() or l.dataProvider() and l.dataProvider().error().summary() or '?'}" for l in made if not l.isValid()]
        if bad or not made:
            self.say(tr("Not added: {what}", what="; ".join(bad)) if bad else tr("This service has no layer."), level=Qgis.MessageLevel.Warning)

    def added(self, new: list) -> None:
        """A vector tile layer of ours came onto the map, however it did: it takes its service's style."""
        for layer in new:
            if isinstance(layer, QgsVectorTileLayer) and not layer.customProperty("graticula/dressed") and layers.service_of(layer):
                layer.setCustomProperty("graticula/dressed", True)
                QTimer.singleShot(0, lambda layer=layer: self._dress(layer))

    def _dress(self, layer) -> None:
        try:
            layers.dress(layer)
        except PortalError as e:
            self.failed(e, layers.service_of(layer)[0])
        except RuntimeError:
            pass  # removed again already

    # -- publishing -------------------------------------------------------------------------
    def publish(self, layer=None, server: str = "") -> None:
        if not accounts.servers() and not self.sign_in():
            return
        dialog = dialogs.Publish(self.iface.mainWindow(), layer, server)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if dialog.over:
            self.overwrite(dialog.server.currentData(), dialog.over[0], dialog.title.text().strip(), dialog.over[1],
                           dialog.layer.currentLayer(), dialog.selected.isChecked(), dialog.symbols.isChecked())
            return
        self.send(dialog.server.currentData(), dialog.source(), dialog.title.text().strip(), dialog.folder.currentText(),
                  dialog.access.currentData(), dialog.drawing())

    def send(self, server: str, source, title: str, folder: str, access: str, drawing) -> None:
        def done(made, error) -> None:
            if error:
                self.failed(error, server)
                return
            self.refresh()
            self.say(tr("{title} is published, with {n} features.", title=made["title"], n=made["count"]), made,
                     button=(tr("Add to Map"), lambda: self.add_service(server, made["url"], made["title"])))

        work.start(tr("Publishing {name}", name=title), work.publish(accounts.portal(server), source, title, folder, access, drawing), done)

    def _about(self, server: str, address: str) -> dict | None:
        try:
            return accounts.portal(server).ask(address)
        except PortalError as e:
            self.failed(e, server)
            return None

    def update(self, server: str, address: str, name: str) -> None:
        about = self._about(server, address)
        if about is None:
            return
        dialog = dialogs.Update(self.iface.mainWindow(), name, about, self.iface.activeLayer())
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.write(server, address, name, dialog.source(), dialog.mode, dialog.key.currentField(), dialog.drawing())

    def write(self, server: str, address: str, name: str, source, mode: str, key: str, drawing) -> None:
        def done(made, error) -> None:
            if error:
                self.failed(error, server)
                return
            self.reload(address)
            self.say(tr("{n} features written to {name}. It had {before} and has {after} now.", n=made["count"], name=name,
                        before=made["before"], after=made["after"]), made)

        work.start(tr("Updating {name}", name=name), work.update(accounts.portal(server), source, address, mode, key, drawing), done)

    def overwrite(self, server: str, address: str, name: str, about: dict | None = None, layer=None, selected: bool | None = None,
                  symbols: bool = True) -> None:
        about = about or self._about(server, address)
        if about is None:
            return
        if "layers" in about or "tables" in about:  # a service: its only layer is meant
            only = layers.sublayers(about)
            if len(only) != 1:
                self.say(tr("{name} has {n} layers. Open it in the panel, and overwrite one from its own menu.", name=name, n=len(only)),
                         level=Qgis.MessageLevel.Info)
                return
            address = f"{address}/{only[0]['id']}"
            about = self._about(server, address)
            if about is None:
                return
        dialog = dialogs.Overwrite(self.iface.mainWindow(), name, about, layer or self.iface.activeLayer(), selected, symbols)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.replace(server, address, name, dialog.source(), dialog.drawing())

    def replace(self, server: str, address: str, name: str, source, drawing) -> None:
        def done(made, error) -> None:
            if error:
                self.failed(error, server)
                return
            self.refresh()
            self.reload(address, True)
            self.say(tr("{name} is overwritten. It had {before} features and has {after} now.", name=name, before=made["before"],
                        after=made["after"]), made)

        work.start(tr("Overwriting {name}", name=name), work.overwrite(accounts.portal(server), source, address, drawing), done)

    def reload(self, address: str, fields: bool = False) -> None:
        """Map layers that show this address read it again; with `fields` their fields too, and they keep their look here."""
        for layer in QgsProject.instance().mapLayers().values():
            found = layers.service_of(layer)
            if found and address.startswith(found[1]):
                if fields and isinstance(layer, QgsVectorLayer) and not layer.isEditable():
                    layer.setDataSource(layer.source(), layer.name(), layer.providerType(), False)
                layer.reload()
                layer.triggerRepaint()

    def draw(self, server: str, address: str, name: str) -> None:
        about = self._about(server, address)
        if about is None:
            return
        dialog = dialogs.Symbols(self.iface.mainWindow(), name, about)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.paint(server, address, name, dialog.layer.currentLayer())

    def save_symbols(self) -> None:
        """A layer that came from the server gives its symbols, as they are here now, back to it."""
        layer = self.iface.activeLayer()
        found = layers.service_of(layer) if layer else None
        if not found:
            self.say(tr("This layer is not from a server you are signed in to. Publish it, or use the server layer's menu in the Graticula panel."),
                     level=Qgis.MessageLevel.Info)
            return
        self.paint(*found, layer.name(), layer)

    def paint(self, server: str, address: str, name: str, layer) -> None:
        drawing = work.drawing_of(layer)
        if isinstance(drawing, str):
            self.say(drawing, level=Qgis.MessageLevel.Warning)
            return

        def done(made, error) -> None:
            if error:
                self.failed(error, server)
            else:
                self.say(tr("The symbols of {name} on the server are changed.", name=name), made)

        names = [f.name() for f in layer.fields()]
        work.start(tr("Publishing the symbols of {name}", name=name), work.draw(accounts.portal(server), address, names, drawing), done)
