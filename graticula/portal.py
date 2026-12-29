"""Talks to a Graticula server's portal and services, over QGIS's own network settings (proxy, certificates, sign-ins)."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import uuid
from urllib.parse import quote, urlencode, urlsplit

from qgis.core import QgsApplication, QgsNetworkAccessManager
from qgis.PyQt.QtCore import QByteArray, QEventLoop, QObject, Qt, QThread, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest

from .i18n import tr

SERVICE_TYPES = ("Feature Service", "Map Service", "Image Service", "Vector Tile Service")
PAGE = 100
#: Most items one listing reads.
MOST = 1000


class PortalError(Exception):
    """A refusal, in the server's own words where it gave some. Code 0 is no answer at all."""

    def __init__(self, message: str, code: int = 0) -> None:
        super().__init__(message)
        self.code = code

    @property
    def signed_out(self) -> bool:
        return self.code in (401, 498, 499)


def normalize(address: str) -> str:
    """The server's base address from what a person types.

    http:// is refused except to this computer: a password and a token travel on it.
    """
    address = address.strip()
    if "://" not in address:
        address = "https://" + address
    parts = urlsplit(address)
    if not parts.hostname or parts.username or parts.password:
        raise PortalError(tr("This is not a server address."))
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise PortalError(tr("The server's address must start with https://."))
    path = parts.path.rstrip("/")
    for tail in ("/sharing/rest", "/sharing", "/rest/services", "/rest"):
        if path.endswith(tail):
            path = path[: -len(tail)]
            break
    return f"{parts.scheme}://{parts.netloc.lower()}{path}"


def origin(url: str) -> tuple[str, str, int]:
    p = urlsplit(url)
    return p.scheme, (p.hostname or "").lower(), p.port or (443 if p.scheme == "https" else 80)


class _Window(QObject):
    """Runs what another thread asks for in the window's thread. It has to be made there, as importing this does."""

    asked = pyqtSignal(object)

    def __init__(self) -> None:
        super().__init__()
        self.asked.connect(lambda job: job(), Qt.ConnectionType.QueuedConnection)


_window = _Window()
#: The longest a thread waits for the person to answer QGIS's password question, or to sign in in the browser again.
LONGEST = 300


class _Exchange:
    """One request, always made in the window's thread, whoever waits for it.

    In another thread QGIS can wait for the window while it holds Python's lock: to renew a sign-in, to ask for the master
    password, or only to start a request. The window needs that lock, so the two would wait for each other for ever.
    """

    def __init__(self, request: QNetworkRequest, authcfg: str, body: bytes | None, wait: float, sent) -> None:
        self.request, self.authcfg, self.body, self.wait, self.sent = request, authcfg, body, wait, sent
        self.done, self.loop, self.reply, self.given_up = threading.Event(), None, None, False
        self.refused, self.status, self.answer, self.problem, self.words = False, None, b"", None, ""

    def begin(self) -> None:
        try:
            self._begin()
        except BaseException as e:  # noqa: BLE001 - whoever waits has to hear of it
            self.words = str(e)
            self.end()

    def _begin(self) -> None:
        if self.given_up:
            self.end()
            return
        manager, request = QgsApplication.authManager(), self.request
        if self.authcfg:
            ok, request = manager.updateNetworkRequest(request, self.authcfg)
            if not ok or self.given_up:
                self.refused = not ok
                self.end()
                return
        network = QgsNetworkAccessManager.instance()
        self.reply = network.get(request) if self.body is None else network.post(request, QByteArray(self.body))
        self.body = None
        if self.authcfg:
            manager.updateNetworkReply(self.reply, self.authcfg)
        # QGIS stops a request that is silent for a minute, and a large layer is written in one longer silence.
        timer = self.reply.findChild(QTimer, "timeoutTimer")
        if timer:
            timer.setInterval(int(self.wait * 1000))
        if self.sent:
            self.reply.uploadProgress.connect(lambda done, total: self.sent(done / total) if total > 0 else None)
        self.reply.finished.connect(self.finished)
        if self.reply.isFinished():
            self.finished()

    def finished(self) -> None:
        reply, self.reply = self.reply, None
        if reply is None:
            return
        self.status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        self.answer, self.problem, self.words = bytes(reply.readAll()), reply.error(), reply.errorString()
        reply.deleteLater()
        self.end()

    def end(self) -> None:
        self.done.set()
        if self.loop:
            self.loop.quit()

    def abort(self) -> None:
        self.given_up = True
        if self.reply:
            self.reply.abort()

    def run(self, feedback) -> None:
        """Returns when it is over, however it ended."""
        if QThread.currentThread() == _window.thread():
            if feedback:
                feedback.canceled.connect(self.abort)
            self.begin()
            if not self.done.is_set():
                self.loop = QEventLoop()
                self.loop.exec()
            return
        _window.asked.emit(self.begin)
        end = time.monotonic() + LONGEST + self.wait
        while not self.done.wait(0.1):
            if feedback and feedback.isCanceled() or time.monotonic() > end:
                self.given_up = True
                _window.asked.emit(self.abort)
                return


def send(url: str, authcfg: str = "", body: bytes | None = None, kind: str = "", wait: float = 30, feedback=None,
         sent=None) -> tuple[int, bytes]:
    """One request, from any thread. Returns (HTTP status, body); raises when there was no answer.

    `sent(share)` is told how much of the body has gone.
    """
    request = QNetworkRequest(QUrl(url))
    # A redirect to another server would be handed the token.
    request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute, QNetworkRequest.RedirectPolicy.SameOriginRedirectPolicy)
    request.setAttribute(QNetworkRequest.Attribute.CacheLoadControlAttribute, QNetworkRequest.CacheLoadControl.AlwaysNetwork)
    request.setRawHeader(b"Accept", b"application/json")
    if kind:
        request.setRawHeader(b"Content-Type", kind.encode())
    one = _Exchange(request, authcfg, body, wait, sent)
    one.run(feedback)
    if feedback and feedback.isCanceled():
        raise PortalError(tr("Cancelled."))
    server = urlsplit(url).hostname
    if one.refused:
        raise PortalError(tr("You are not signed in to {server}.", server=server), 401)
    if one.status is None or (one.problem != QNetworkReply.NetworkError.NoError and int(one.status) < 400):
        raise PortalError(tr("{server} could not be reached: {why}", server=server, why=one.words))
    return int(one.status), one.answer


class Portal:
    def __init__(self, base: str, authcfg: str = "", user: str = "") -> None:
        self.base, self.authcfg, self.user = base, authcfg, user

    # -- requests ---------------------------------------------------------------------------
    def ask(self, path: str, query: dict | None = None, form: dict | None = None, file: tuple[str, bytes, str] | None = None,
            wait: float = 30, feedback=None, sent=None) -> dict:
        """One request; `path` is under the base, or a whole address (the sign-in only goes to our own server)."""
        url = path if "://" in path else self.base + path
        url += ("&" if "?" in url else "?") + urlencode({"f": "json", **(query or {})})
        body, kind = None, ""
        if file is not None:
            boundary = uuid.uuid4().hex
            body, kind = _multipart(form or {}, file, boundary), f"multipart/form-data; boundary={boundary}"
        elif form is not None:
            body, kind = urlencode(form).encode(), "application/x-www-form-urlencoded"
        status, answer = send(url, self.authcfg if origin(url) == origin(self.base) else "", body, kind, wait, feedback, sent)
        if status >= 400:
            raise PortalError(_words(answer) or tr("The server answered HTTP {code}.", code=status), status)
        try:
            document = json.loads(answer)
        except ValueError:
            raise PortalError(tr("The server did not answer JSON. Is this a Graticula address?")) from None
        if isinstance(document, dict) and isinstance(document.get("error"), dict):
            raise PortalError(_words(answer) or tr("The server refused the request."), int(document["error"].get("code") or 400))
        return document

    # -- signing in -------------------------------------------------------------------------
    def token(self, user: str, password: str, minutes: int) -> str:
        got = self.ask("/sharing/rest/generateToken", form={"username": user, "password": password, "expiration": str(minutes), "f": "json"})
        if not got.get("token"):
            raise PortalError(tr("The server gave no token."))
        return got["token"]

    def signs_in(self, app: str, redirect: str) -> bool:
        """Whether people may sign in to this app with their browser: the server knows it."""
        query = {"client_id": app, "response_type": "code", "redirect_uri": redirect, "state": "x",
                 "code_challenge": "x" * 43, "code_challenge_method": "S256"}
        return send(f"{self.base}/sharing/rest/oauth2/authorize?{urlencode(query)}")[0] < 400

    # -- content ----------------------------------------------------------------------------
    def _pages(self, path: str, key: str, query: dict) -> tuple[list[dict], int]:
        """The services of a listing, and how many of its items were not read."""
        out: list[dict] = []
        start, total = 1, 0
        while start > 0 and len(out) < MOST:
            page = self.ask(path, {**query, "start": start, "num": PAGE})
            got = page.get(key) or []
            out += got
            total = int(page.get("total") or 0)
            start = int(page.get("nextStart") or -1) if got else -1
        return services_only(out), max(0, total - len(out)) if start > 0 else 0

    @property
    def mine(self) -> str:
        return f"/sharing/rest/content/users/{quote(self.user, safe='')}"

    def folders(self) -> list[tuple[str, str]]:
        """[(id, title)] of the user's folders."""
        return [(f["id"], f["title"]) for f in self.ask(self.mine, {"start": 1, "num": 1}).get("folders") or []]

    def content(self, folder: str = "") -> tuple[list[dict], int]:
        return self._pages(self.mine + (f"/{folder}" if folder else ""), "items", {})

    def groups(self) -> list[tuple[str, str]]:
        return [(g["id"], g["title"]) for g in self.ask("/sharing/rest/community/self").get("groups") or []]

    def search(self, words: str = "") -> tuple[list[dict], int]:
        types = " OR ".join(f'type:"{t}"' for t in SERVICE_TYPES)
        return self._pages("/sharing/rest/search", "results", {"q": f"({types}) {words}".strip()})

    def directory(self, folder: str = "") -> tuple[list[str], list[dict]]:
        """The services directory: its folders, and the services in this one as {"title", "type", "url"}."""
        page = self.ask("/rest/services" + (f"/{quote(folder)}" if folder else ""))
        kinds = {t.replace(" Service", "").replace(" ", "") + "Server": t for t in SERVICE_TYPES}
        return page.get("folders") or [], [
            {"title": s["name"].split("/")[-1], "type": kinds[s["type"]], "url": f"{self.base}/rest/services/{s['name']}/{s['type']}"}
            for s in page.get("services") or [] if s.get("type") in kinds]

    def count(self, layer: str) -> int:
        return int(self.ask(layer + "/query", {"where": "1=1", "returnCountOnly": "true"}).get("count") or 0)

    # -- publishing -------------------------------------------------------------------------
    def folder_id(self, title: str) -> str:
        """The id of the user's folder of this title, made when there is none; "" for the root."""
        title = title.strip()
        if not title:
            return ""
        for key, name in self.folders():
            if name.casefold() == title.casefold():
                return key
        return self.ask(self.mine + "/createFolder", form={"title": title, "f": "json"})["folder"]["id"]

    def publish(self, data: bytes, title: str, service: str, folder: str, access: str, types: dict[str, str], say, feedback) -> dict:
        """addItem, publish, share. Returns {"id", "url", "refusal"}; `refusal` says why it was not shared.

        When publishing is refused the uploaded file is taken back, so a second try starts clean.
        """
        into = f"{self.mine}/{folder}" if folder else self.mine
        say("upload", 0)
        source = self.ask(into + "/addItem", form={"title": title, "type": "GeoJson", "f": "json"},
                          file=(f"{service}.geojson", data, "application/geo+json"), wait=900, feedback=feedback,
                          sent=lambda share: say("upload", share)).get("id")
        if not source:
            raise PortalError(tr("The upload was not accepted."))
        say("publish", 1)
        parameters: dict = {"name": service}
        if types:
            parameters["layerInfo"] = {"fields": [{"name": k, "type": v} for k, v in types.items()]}
        try:
            made = (self.ask(into + "/publish", form={"itemId": source, "filetype": "geojson",
                                                      "publishParameters": json.dumps(parameters), "f": "json"},
                             wait=900).get("services") or [{}])[0]
            if isinstance(made.get("error"), dict) or made.get("success") is False or not made.get("serviceItemId"):
                raise PortalError((made.get("error") or {}).get("message") or tr("The layer was not published."), 400)
        except PortalError as refused:
            # Only a refusal takes the file back. No answer (code 0) may mean it is still publishing.
            if refused.code:
                try:
                    self.ask(f"{self.mine}/deleteItems", form={"items": source, "f": "json"})
                except PortalError:
                    pass
            raise
        item = made["serviceItemId"]
        if made.get("jobId"):
            self._await(f"{self.mine}/items/{item}/status", made["jobId"])
        result = {"id": item, "url": (made.get("serviceurl") or "").rstrip("/"), "refusal": ""}
        if access != "private":
            try:
                self.ask(f"{self.mine}/items/{item}/share", form={
                    "everyone": str(access == "public").lower(), "org": "true", "f": "json"})
            except PortalError as refused:
                result["refusal"] = str(refused)
        return result

    def _await(self, path: str, job: str, minutes: float = 30) -> None:
        end = time.monotonic() + minutes * 60
        while time.monotonic() < end:
            state = self.ask(path, {"jobId": job, "jobType": "publish"})
            status = str(state.get("status", "")).lower()
            if status == "completed":
                return
            if status == "failed":
                raise PortalError(state.get("statusMessage") or tr("Publishing failed."), 400)
            time.sleep(1)
        raise PortalError(tr("The server is still publishing. Look for the layer in your content in a few minutes."))

    def append(self, layer: str, data: bytes, how: dict, say, feedback) -> int:
        """Writes features into a layer that exists, in one transaction. Returns how many rows it wrote.

        `how` is what the append operation takes: truncateExisting, upsert, upsertMatchingField, fieldMappings.
        """
        say("upload", 0)
        service = layer.rpartition("/")[0]
        sent = self.ask(service + "/uploads/upload", form={"f": "json"}, file=("rows.geojson", data, "application/geo+json"),
                        wait=900, feedback=feedback, sent=lambda share: say("upload", share))
        upload = (sent.get("item") or {}).get("itemID")
        if not upload:
            raise PortalError(tr("The upload was not accepted."))
        say("write", 1)
        done = self.ask(f"{layer}/append", form={
            "appendUploadId": upload, "appendUploadFormat": "geojson", "async": "false", "f": "json", **how}, wait=1800)
        if str(done.get("status") or "").lower() != "completed":
            raise PortalError(tr("The server did not confirm the change."))
        return int(done.get("recordCount") or 0)

    def define(self, layer: str, fields: list[dict], add: bool) -> None:
        """Adds fields to a hosted layer, or deletes them with what they hold."""
        what = "addToDefinition" if add else "deleteFromDefinition"
        address = layer.replace("/rest/services/", "/rest/admin/services/", 1) + "/" + what
        if self.ask(address, form={what: json.dumps({"fields": fields}), "f": "json"}, wait=120).get("success") is not True:
            raise PortalError(tr("The server did not confirm the change."))

    def taken(self, service: str) -> tuple[str, str] | None:
        """The address and the owner of the hosted feature service of this name, or None. The owner is "" when it is not told."""
        url = f"{self.base}/rest/services/hosted/{quote(service)}/FeatureServer"
        try:
            item = self.ask(url, wait=15).get("serviceItemId")
        except PortalError as e:
            if e.signed_out or not e.code:
                raise
            return None
        try:
            return url, self.ask(f"/sharing/rest/content/items/{item}", wait=15).get("owner") or "" if item else ""
        except PortalError:
            return url, ""

    def draw(self, layer: str, drawing: dict) -> list[str]:
        """Gives a hosted layer its symbols. Returns what the server says it does not draw."""
        address = layer.replace("/rest/services/", "/rest/admin/services/", 1) + "/updateDefinition"
        answer = self.ask(address, form={"updateDefinition": json.dumps({"drawingInfo": drawing}), "f": "json"}, wait=60)
        if answer.get("success") is not True:
            raise PortalError(tr("The server did not confirm the change."))
        return [str(x) for x in answer.get("losses") or []]


def services_only(items: list[dict]) -> list[dict]:
    return [i for i in items if i.get("type") in SERVICE_TYPES and i.get("url")]


def column_name(field: str) -> str:
    """The name the server gives a published field's column."""
    name = re.sub(r"[^a-z0-9]", "_", field.lower())
    if len(name) > 60:
        name = f"{name[:51]}_{hashlib.sha256(field.encode()).hexdigest()[:8]}"
    return name if name[:1].isalpha() else "f_" + name


def _words(body: bytes) -> str:
    """The message of an ArcGIS-shaped error, or ""."""
    try:
        error = json.loads(body).get("error")
    except (ValueError, AttributeError):
        return ""
    if not isinstance(error, dict):
        return str(error or "")
    details = error.get("details") or []
    details = [details] if isinstance(details, str) else details
    said = [str(error.get("message") or "")] + [str(d) for d in details]
    return " ".join(dict.fromkeys(s for s in said if s))[:600]


def _multipart(fields: dict, file: tuple[str, bytes, str], boundary: str) -> bytes:
    out = b""
    for name, value in fields.items():
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    name, data, kind = file
    out += f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\nContent-Type: {kind}\r\n\r\n'.encode()
    return out + data + f"\r\n--{boundary}--\r\n".encode()
