"""What runs beside the window, as QGIS tasks: publishing a layer, updating one, and giving one its symbols."""

from __future__ import annotations

import json
from typing import Callable

from qgis.core import QgsApplication, QgsFeedback, QgsTask

from . import data, symbols
from .i18n import tr
from .portal import Portal, PortalError

UPSERT, ADD, REPLACE = "upsert", "add", "replace"
STEPS = {"read": "Reading features…", "upload": "Uploading…", "publish": "Publishing…", "write": "Writing to the layer…"}
#: The share of the progress bar that each step ends at.
REACH = {"read": (0, 25), "upload": (25, 60), "publish": (60, 95), "write": (60, 95)}
_running: set[QgsTask] = set()


class Work(QgsTask):
    """Runs `job(say, feedback)` beside the window, then `done(result, error)` in it."""

    def __init__(self, title: str, job: Callable, done: Callable, hidden: bool) -> None:
        flags = QgsTask.Flag.CanCancel | (QgsTask.Flag.Hidden | QgsTask.Flag.Silent if hidden else QgsTask.Flag.CanCancel)
        super().__init__(title, flags)
        self._title, self._job, self._done, self._feedback = title, job, done, QgsFeedback()
        self._result, self._error = None, None

    def run(self) -> bool:
        try:
            self._result = self._job(self._say, self._feedback)
        except Exception as e:  # noqa: BLE001 - told to the user in finished()
            self._error = e
        return self._error is None

    def _say(self, step: str, share: float) -> None:
        low, high = REACH[step]
        self.setProgress(low + (high - low) * share)
        self.setDescription(f"{self._title}: {tr(STEPS[step])}")

    def cancel(self) -> None:
        self._feedback.cancel()
        super().cancel()

    def finished(self, _ok: bool) -> None:
        _running.discard(self)
        self._done(self._result, self._error)


def start(title: str, job: Callable, done: Callable, hidden: bool = False) -> Work:
    """Starts a job; a hidden one is over in a moment and is not shown among QGIS's tasks."""
    task = Work(title, job, done, hidden)
    _running.add(task)  # a task that only the manager holds loses its Python half
    QgsApplication.taskManager().addTask(task)
    return task


def words(notes: list[str]) -> str:
    return ", ".join(tr(n) for n in dict.fromkeys(notes))


def drawing_of(layer) -> tuple[dict, list[str]] | str:
    """The layer's symbols, or why there are none to send."""
    try:
        return symbols.read(layer)
    except symbols.NotDrawn:
        return tr("This kind of drawing cannot be published.")


def _draw(portal: Portal, address: str, about: dict, names: list[str], drawing) -> tuple[list[str], list[str]]:
    """Gives the layer its symbols. Returns what to tell the user, and what the server says of its own drawing.

    The data is there by now, whatever happens, so nothing is raised.
    """
    if isinstance(drawing, str):
        return [tr("The symbols were not published: {why}", why=drawing)], []
    drawn, notes = drawing
    try:
        drawn, more = symbols.renamed(drawn, data.published(names, about))
        losses = portal.draw(address, drawn)
    except PortalError as e:
        return [tr("The symbols were not published: {why}", why=e)], []
    return lost([*notes, *more]), losses


def lost(notes: list[str]) -> list[str]:
    return [tr("Not carried over: {what}", what=words(notes))] if notes else []


def publish(portal: Portal, source: data.Source, title: str, folder: str, access: str, drawing) -> Callable:
    """The job that publishes `source`. Gives {"url", "id", "title", "count", "notes"}."""
    def job(say, feedback) -> dict:
        content, count = source.read(None, feedback, say)
        if not count:
            raise PortalError(tr("The layer has no features to publish."))
        made = portal.publish(content, title, data.service_name(title), portal.folder_id(folder), access, source.types, say, feedback)
        notes = [tr("The layer was published but not shared: {why}", why=made["refusal"])] if made["refusal"] else []
        if source.left_out:
            notes.append(tr("Fields of binary data were left out: {names}", names=", ".join(source.left_out)))
        address, losses = made["url"] + "/0", []
        if drawing is not None and source.spatial:
            try:
                more, losses = _draw(portal, address, portal.ask(address), source.names(), drawing)
                notes += more
            except PortalError as e:
                notes.append(tr("The symbols were not published: {why}", why=e))
        return {**made, "title": title, "count": count, "notes": notes, "losses": losses}
    return job


def update(portal: Portal, source: data.Source, address: str, mode: str, key: str, drawing) -> Callable:
    """The job that writes `source` into the layer at `address`. Gives {"count", "before", "after", "notes"}."""
    def job(say, feedback) -> dict:
        about = portal.ask(address)
        into, without = data.match(source.names(), about)
        how = {"fieldMappings": json.dumps([{"name": there, "source": here} for here, there in into.items()])}
        if mode == UPSERT:
            if key not in into:
                raise PortalError(tr("The server's layer has no field {name} to match on.", name=key))
            how.update(upsert="true", upsertMatchingField=into[key])
        elif mode == REPLACE:
            how["truncateExisting"] = "true"
        content, count = source.read(set(into), feedback, say)
        if not count:
            raise PortalError(tr("The layer has no features to send."))
        before = portal.count(address)
        written = portal.append(address, content, how, say, feedback)
        notes = [tr("Fields the server's layer does not have, left out: {names}", names=", ".join(without))] if without else []
        losses = []
        if drawing is not None:
            more, losses = _draw(portal, address, about, source.names(), drawing)
            notes += more
        return {"count": written, "before": before, "after": portal.count(address), "notes": notes, "losses": losses}
    return job


def draw(portal: Portal, address: str, names: list[str], drawing: tuple[dict, list[str]]) -> Callable:
    """The job that only sends symbols. Here a refusal is the whole outcome, so it is raised."""
    def job(_say, _feedback) -> dict:
        drawn, more = symbols.renamed(drawing[0], data.published(names, portal.ask(address)))
        losses = portal.draw(address, drawn)
        return {"notes": lost([*drawing[1], *more]), "losses": losses}
    return job
