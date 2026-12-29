"""The plugin's windows: signing in, publishing a layer, updating one, and choosing whose symbols to take."""

from __future__ import annotations

from qgis.core import QgsMapLayerProxyModel, QgsNetworkAccessManager, QgsVectorLayer
from qgis.gui import QgsFieldComboBox, QgsMapLayerComboBox, QgsPasswordLineEdit
from qgis.PyQt.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox,
                                 QLabel, QLineEdit, QMessageBox, QPushButton, QRadioButton, QVBoxLayout)

from . import accounts, data, work
from .i18n import tr
from .portal import PortalError, normalize

ACCESS = (("Only me", "private"), ("My organization", "org"), ("Everyone", "public"))
F = QgsMapLayerProxyModel.Filter
SHAPES = {"esriGeometryPoint": F.PointLayer, "esriGeometryMultipoint": F.PointLayer, "esriGeometryPolyline": F.LineLayer,
          "esriGeometryPolygon": F.PolygonLayer}
Button = QDialogButtonBox.StandardButton


def _note(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    return label


class SignIn(QDialog):
    def __init__(self, parent, server: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Sign In to Graticula"))
        self.setMinimumWidth(460)
        self.busy = self.given_up = False
        box = QVBoxLayout(self)
        form = QFormLayout()
        self.server = QLineEdit(server or "https://")
        self.server.setReadOnly(bool(server))
        form.addRow(tr("Server address"), self.server)
        box.addLayout(form)
        self.browser = QPushButton(tr("Sign In with Browser"))
        self.browser.setDefault(True)
        self.browser.clicked.connect(self.with_browser)
        box.addWidget(self.browser)
        group = QGroupBox(tr("Or with a user name and password"))
        inside = QFormLayout(group)
        self.user = QLineEdit((accounts.entry(server) or {}).get("user", ""))
        self.password = QgsPasswordLineEdit()
        self.enter = QPushButton(tr("Sign In with Password"))
        self.enter.setAutoDefault(False)
        self.enter.clicked.connect(self.with_password)
        self.password.returnPressed.connect(self.with_password)
        inside.addRow(tr("User name"), self.user)
        inside.addRow(tr("Password"), self.password)
        inside.addRow("", self.enter)
        box.addWidget(group)
        self.said = _note(tr("Your password is not saved. QGIS keeps the sign-in in its authentication database."))
        box.addWidget(self.said)
        buttons = QDialogButtonBox(Button.Cancel)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)

    @property
    def signed_in(self) -> str:
        return normalize(self.server.text())

    def _run(self, words: str, job) -> None:
        if self.busy:
            return
        self.busy, self.given_up = True, False
        for one in (self.browser, self.enter, self.server):
            one.setEnabled(False)
        self.said.setText(words)
        QApplication.processEvents()
        try:
            job()
        except PortalError as e:
            self.said.setText(tr("Cancelled.") if self.given_up else str(e))
        else:
            self.accept()
        finally:
            self.busy = False
            for one in (self.browser, self.enter, self.server):
                one.setEnabled(True)

    def with_password(self) -> None:
        user, password = self.user.text().strip(), self.password.text()
        if not user or not password:
            self.said.setText(tr("Fill in the user name and the password."))
            return
        self._run(tr("Signing in…"), lambda: accounts.with_password(self.server.text(), user, password))

    def with_browser(self) -> None:
        def job() -> None:
            if not accounts.offers_browser(self.server.text()):
                raise PortalError(tr("This server does not offer it for QGIS. Use your user name and password."))
            self.said.setText(tr("Sign in on the page in your browser. This window is waiting for it."))
            accounts.with_browser(self.server.text())
        self._run(tr("Opening your browser…"), job)

    def reject(self) -> None:
        if self.busy:
            self.given_up = True
            QgsNetworkAccessManager.instance().abortAuthBrowser()
            return
        super().reject()


class _Send(QDialog):
    """What publishing and updating share: whose features, and the buttons."""

    def __init__(self, parent, title: str, go: str, layer=None, about: dict | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(480)
        self.box = QVBoxLayout(self)
        self.form = QFormLayout()
        self.box.addLayout(self.form)
        self.layer = QgsMapLayerComboBox()
        # Only layers whose shapes could be those of the server's layer, when there is one.
        kind = SHAPES.get(about.get("geometryType"), QgsMapLayerProxyModel.Filter.NoGeometry) if about else QgsMapLayerProxyModel.Filter.VectorLayer
        self.layer.setFilters(kind)
        if layer:
            self.layer.setLayer(layer)
        self.selected = QCheckBox(tr("Only the selected features"))
        self.symbols = QCheckBox(tr("Symbols and labels too"))
        self.said = _note()
        self.buttons = QDialogButtonBox(Button.Ok | Button.Cancel)
        self.buttons.button(Button.Ok).setText(go)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

    def finish(self) -> None:
        self.box.addWidget(self.said)
        self.box.addWidget(self.buttons)
        self.layer.layerChanged.connect(self.changed)
        self.changed(self.layer.currentLayer())

    def changed(self, layer: QgsVectorLayer | None) -> None:
        count = layer.selectedFeatureCount() if layer else 0
        self.selected.setEnabled(count > 0)
        self.selected.setChecked(count > 0)
        self.selected.setText(tr("Only the {n} selected features", n=count) if count else tr("Only the selected features"))
        self.buttons.button(Button.Ok).setEnabled(layer is not None)
        if layer is None:
            self.said.setText(tr("There is no layer on the map for this."))

    def drawing(self):
        """The layer's symbols if they are wanted, read here because a layer belongs to the window's thread."""
        layer = self.layer.currentLayer()
        return work.drawing_of(layer) if self.symbols.isChecked() and layer.isSpatial() else None

    def source(self) -> data.Source:
        return data.Source(self.layer.currentLayer(), self.selected.isChecked())


class Publish(_Send):
    def __init__(self, parent, layer=None, server: str = "") -> None:
        super().__init__(parent, tr("Publish a Layer"), tr("Publish"), layer)
        self.over: tuple[str, dict] | None = None  # the layer to overwrite instead, when the title is that of one
        self.server = QComboBox()
        for s in accounts.servers():
            self.server.addItem(f"{s['url'].split('://')[1]} ({s['user']})", s["url"])
        self.server.setCurrentIndex(max(0, self.server.findData(server)))
        self.title = QLineEdit()
        self.folder = QComboBox()
        self.folder.setEditable(True)
        self.folder.lineEdit().setPlaceholderText(tr("No folder"))
        self.folder.setToolTip(tr("A folder that is not there yet is made."))
        self.access = QComboBox()
        for words, key in ACCESS:
            self.access.addItem(tr(words), key)
        self.symbols.setChecked(True)
        for words, one in ((tr("Layer"), self.layer), ("", self.selected), (tr("Server"), self.server), (tr("Title"), self.title),
                           (tr("Folder"), self.folder), (tr("Who can see it"), self.access), ("", self.symbols)):
            self.form.addRow(words, one)
        self.server.currentIndexChanged.connect(self.folders)
        self.finish()
        self.folders()

    def changed(self, layer) -> None:
        self.said.clear()
        super().changed(layer)
        self.title.setText(layer.name() if layer else "")

    def folders(self) -> None:
        """Lists the user's folders beside the window, so a slow server does not hold it."""
        self.folder.clear()
        self.folder.addItem("")
        asked = self.server.currentData()

        def done(found, _error) -> None:
            try:
                if asked == self.server.currentData():
                    self.folder.addItems([title for _key, title in found or []])
            except RuntimeError:
                pass  # the window was closed first

        work.start(tr("Reading your folders"), lambda _say, _feedback: accounts.portal(asked).folders(), done, hidden=True)

    def accept(self) -> None:
        title = self.title.text().strip()
        if not title:
            self.said.setText(tr("Give the layer a title."))
            return
        name = data.service_name(title)
        portal = accounts.portal(self.server.currentData())
        self.setEnabled(False)
        try:
            taken = portal.taken(name)
            about = portal.ask(taken[0] + "/0", wait=15) if taken and taken[1] == portal.user else {}
        except PortalError as e:
            self.said.setText(str(e))
            return
        finally:
            self.setEnabled(True)
        if taken:
            if taken[1] != portal.user:
                self.said.setText(tr("The name {name} is taken on the server. Choose another title.", name=name))
                return
            if not data.fits(self.layer.currentLayer(), about):
                self.said.setText(tr("You have a service named {name}, but its features are of another kind of geometry, so this layer cannot "
                                     "overwrite it. Choose another title.", name=name))
                return
            asked = QMessageBox.question(
                self, tr("Publish a Layer"), tr("You already have a service named {name}. Overwrite it? You see what changes first.", name=name),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if asked != QMessageBox.StandardButton.Yes:
                return
            self.over = (taken[0] + "/0", about)
        super().accept()


class Update(_Send):
    def __init__(self, parent, name: str, about: dict, layer=None) -> None:
        super().__init__(parent, tr("Update {name}", name=name), tr("Update"), layer, about)
        self.about, self.name = about, name
        self.form.addRow(tr("Take features from"), self.layer)
        self.form.addRow("", self.selected)
        group = QGroupBox(tr("Features already on the server"))
        inside = QVBoxLayout(group)
        self.modes = QButtonGroup(self)
        self.key = QgsFieldComboBox()
        for i, words in enumerate((tr("Change those with the same key, and add the others"), tr("Leave them, and only add"),
                                   tr("Delete all of them first, with their attachments"))):
            button = QRadioButton(words)
            self.modes.addButton(button, i)
            inside.addWidget(button)
            if i == 0:
                row = QFormLayout()
                row.setContentsMargins(24, 0, 0, 0)
                row.addRow(tr("Key field"), self.key)
                inside.addLayout(row)
        self.modes.button(0).setChecked(True)
        self.modes.button(0).toggled.connect(self.key.setEnabled)
        self.box.addWidget(group)
        self.box.addWidget(self.symbols)
        self.finish()

    @property
    def mode(self) -> str:
        return (work.UPSERT, work.ADD, work.REPLACE)[self.modes.checkedId()]

    def changed(self, layer) -> None:
        self.said.clear()
        super().changed(layer)
        self.key.setLayer(layer)
        if not layer:
            return
        into, lost = data.match([f.name() for f in layer.fields()], self.about)
        if lost:
            self.said.setText(tr("Fields the server's layer does not have, left out: {names}", names=", ".join(lost)))

    def accept(self) -> None:
        if self.mode == work.UPSERT:
            into, _lost = data.match([f.name() for f in self.layer.currentLayer().fields()], self.about)
            if self.key.currentField() not in into:
                self.said.setText(tr("Choose a key field that both layers have."))
                return
        if self.mode == work.REPLACE:
            count = self.source().count
            asked = QMessageBox.warning(
                self, tr("Update {name}", name=self.name),
                tr("Every feature of {name} on the server is deleted, with its attachments, and {n} are written in their place. "
                   "This cannot be undone.", name=self.name, n=count),
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
            if asked != QMessageBox.StandardButton.Ok:
                return
        super().accept()


class Overwrite(_Send):
    """A layer of the server becomes a map layer: its features, its fields and, if wanted, its symbols."""

    def __init__(self, parent, name: str, about: dict, layer=None, selected: bool | None = None, symbols: bool = True) -> None:
        super().__init__(parent, tr("Overwrite {name}", name=name), tr("Overwrite"), layer, about)
        self.about, self.name = about, name
        self.form.addRow(tr("Overwrite with"), self.layer)
        self.form.addRow("", self.selected)
        self.symbols.setChecked(symbols)
        self.box.addWidget(self.symbols)
        # Enter does not do it: this cannot be undone.
        self.buttons.button(Button.Ok).setAutoDefault(False)
        self.buttons.button(Button.Cancel).setDefault(True)
        self.selected.toggled.connect(self.tell)
        self.finish()
        if selected is not None and self.selected.isEnabled():
            self.selected.setChecked(selected)

    def changed(self, layer) -> None:
        super().changed(layer)
        self.tell()

    def tell(self) -> None:
        """Says what will happen, before it does."""
        if self.layer.currentLayer() is None:
            return
        source = self.source()
        plan = data.Plan(source, self.about)
        lines = [tr("Every feature of {name} on the server is deleted, and {n} are written in their place. This cannot be undone.",
                    name=self.name, n=source.count)]
        if self.about.get("hasAttachments"):
            lines.append(tr("Its attachments are deleted too, if there are any."))
        for words, names in ((tr("New fields: {names}"), [f["name"] for f in plan.add]), (tr("Fields deleted: {names}"), plan.drop),
                             (tr("Fields that change type: {names}"), [f["name"] for f in plan.retype])):
            if names:
                lines.append(words.replace("{names}", ", ".join(names)))
        lines.append(tr("Its address, its sharing and its title stay as they are."))
        self.said.setText("\n".join(lines))


class Symbols(_Send):
    """Which map layer's symbols a server layer takes."""

    def __init__(self, parent, name: str, about: dict) -> None:
        super().__init__(parent, tr("Symbols of {name}", name=name), tr("Publish the Symbols"), None, about)
        self.symbols.setChecked(True)
        self.form.addRow(tr("Take the symbols of"), self.layer)
        self.said.setText(tr("Everybody who opens this layer from the server will see them."))
        self.selected.hide()
        self.finish()
