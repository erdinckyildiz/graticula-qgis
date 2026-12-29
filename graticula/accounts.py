"""The servers signed in to.

What is secret is in QGIS's own authentication database, which its master password protects; the settings only name the
server, the user and the entry there. Layers name that entry too, so a project holds no token, and signing in again under
the same entry brings its layers back.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path

from qgis.core import QgsApplication, QgsAuthMethodConfig, QgsSettings

from .i18n import tr
from .portal import Portal, PortalError, normalize

KEY = "graticula/servers"
#: The app the server knows this plugin as. Its browser sign-in may come back to any port of this computer.
APP = "graticula-qgis"
ROOT = "/sharing/rest/oauth2"
#: How long QGIS waits for the person in the browser, in seconds.
PATIENCE = 240
#: How long a sign-in with a password is asked to last, in minutes: 14 days. The server gives what it allows.
LASTS = 20160


def servers() -> list[dict]:
    """[{"url", "user", "authcfg"}], in the order they were added."""
    try:
        return json.loads(QgsSettings().value(KEY, "[]") or "[]")
    except ValueError:
        return []


def entry(url: str) -> dict | None:
    return next((s for s in servers() if s["url"] == url), None)


def portal(url: str) -> Portal:
    found = entry(url)
    if not found:
        raise PortalError(tr("Sign in to {server} first.", server=url), 401)
    return Portal(url, found["authcfg"], found["user"])


def _keep(url: str, user: str, authcfg: str) -> None:
    new = {"url": url, "user": user, "authcfg": authcfg}
    known = servers()
    kept = [new if s["url"] == url else s for s in known]
    QgsSettings().setValue(KEY, json.dumps(kept if entry(url) else [*known, new]))


def _store(url: str, method: str, settings: dict[str, str]) -> str:
    """Writes the server's entry in the authentication database, in place of an older one. Returns its id."""
    manager = QgsApplication.authManager()
    if manager.isDisabled() or not manager.setMasterPassword(True):
        raise PortalError(tr("QGIS's authentication database is not open, so the sign-in cannot be kept."))
    config = QgsAuthMethodConfig(method)
    config.setName(f"Graticula: {url.split('://')[1]}")
    config.setUri(url)
    old = (entry(url) or {}).get("authcfg")
    if old and old in manager.configIds():
        config.setId(old)
    for name, value in settings.items():
        config.setConfig(name, value)
    if config.id():
        manager.clearCachedConfig(config.id())
        done = manager.updateAuthenticationConfig(config)
    else:
        done = manager.storeAuthenticationConfig(config)
        done = done[0] if isinstance(done, tuple) else done
    if not done or not config.id():
        raise PortalError(tr("QGIS could not keep the sign-in in its authentication database."))
    return config.id()


def _drop(authcfg: str) -> None:
    manager = QgsApplication.authManager()
    manager.clearCachedConfig(authcfg)
    manager.removeAuthenticationConfig(authcfg)
    # QGIS leaves the tokens of a browser sign-in in a file of their own.
    (Path(QgsApplication.qgisSettingsDirPath()) / "oauth2-cache" / f"authcfg-{authcfg}.ini").unlink(missing_ok=True)


def _confirm(url: str, authcfg: str, new: bool) -> str:
    """Who the server says this is. A new entry that does not work is not left behind."""
    try:
        user = Portal(url, authcfg).ask("/sharing/rest/community/self", wait=PATIENCE + 30).get("username")
        if not user:
            raise PortalError(tr("The server did not say who signed in."))
    except PortalError:
        if new:
            _drop(authcfg)
        raise
    _keep(url, user, authcfg)
    return user


def with_password(server: str, user: str, password: str) -> str:
    url = normalize(server)
    token = Portal(url).token(user, password, LASTS)
    new = entry(url) is None
    return _confirm(url, _store(url, "EsriToken", {"token": token}), new)


def offers_browser(server: str) -> bool:
    return Portal(normalize(server)).signs_in(APP, "http://127.0.0.1:7071/")


def _free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return one.getsockname()[1]


def with_browser(server: str) -> str:
    """QGIS's own OAuth 2.0 with PKCE. It opens the browser at the first request, and renews the token itself later."""
    url = normalize(server)
    new = entry(url) is None
    config = {"version": 1, "configType": 1, "grantFlow": 3, "accessMethod": 0, "persistToken": True, "name": "Graticula",
              "clientId": APP, "redirectHost": "127.0.0.1", "redirectPort": _free_port(), "redirectUrl": "", "requestTimeout": PATIENCE,
              "requestUrl": f"{url}{ROOT}/authorize", "tokenUrl": f"{url}{ROOT}/token", "refreshTokenUrl": f"{url}{ROOT}/token"}
    return _confirm(url, _store(url, "OAuth2", {"oauth2config": json.dumps(config)}), new)


def sign_out(url: str) -> None:
    found = entry(url)
    if found:
        _drop(found["authcfg"])
        QgsSettings().setValue(KEY, json.dumps([s for s in servers() if s["url"] != url]))
