"""A QGIS layer's features as the server takes them: GeoJSON in WGS 84, with the types GeoJSON cannot say declared apart."""

from __future__ import annotations

import json
import math
import re
import unicodedata

from qgis.core import (NULL, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsCsException, QgsFeatureRequest, QgsProject,
                       QgsVectorLayer, QgsVectorLayerFeatureSource)
from qgis.PyQt.QtCore import QByteArray, QDate, QDateTime, QTime, QVariant

from .i18n import tr
from .portal import PortalError, column_name

#: The server makes these itself, and refuses rows that bring them.
OWN = {"objectid", "globalid", "geom"}
NOT_WRITTEN = {"esriFieldTypeOID", "esriFieldTypeGlobalID", "esriFieldTypeGeometry"}
#: Whole numbers past the first go into a decimal column, which keeps them exact up to the second.
INT32, EXACT = 2**31 - 1, 2**53
DATE, DOUBLE, TEXT, WHOLE = "esriFieldTypeDate", "esriFieldTypeDouble", "esriFieldTypeString", "esriFieldTypeInteger"
BIG = "esriFieldTypeBigInteger"
#: The server's types that hold what is sent as each of ours without losing any of it. Text goes into the special ones too:
#: QGIS reads them as text, and a value that is not one is refused before anything is written.
HOLDS = {WHOLE: {WHOLE, BIG, DOUBLE}, BIG: {BIG}, DOUBLE: {DOUBLE}, DATE: {DATE, "esriFieldTypeDateOnly", "esriFieldTypeTimestampOffset"},
         TEXT: {TEXT, "esriFieldTypeGUID", "esriFieldTypeDateOnly", "esriFieldTypeTimeOnly", "esriFieldTypeTimestampOffset"}}


def service_name(text: str) -> str:
    """A service name from a title: Latin letters, digits and underscores, starting with a letter."""
    text = text.replace("ı", "i").replace("İ", "I").replace("ß", "ss")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")[:100]
    return text if text[:1].isalpha() else f"layer_{text}".rstrip("_")


def value(given):
    """One attribute as JSON has it, or None."""
    if given is None or given == NULL or (isinstance(given, QVariant) and given.isNull()):
        return None
    if isinstance(given, QDateTime):
        if not given.isValid():
            return None
        # The server keeps moments. A time with no zone is this computer's, and QGIS and browsers show it so again.
        return given.toUTC().toString("yyyy-MM-ddTHH:mm:ss.zzz") + "Z"
    if isinstance(given, QDate):
        return given.toString("yyyy-MM-dd") + "T00:00:00Z" if given.isValid() else None
    if isinstance(given, QTime):
        return given.toString("HH:mm:ss") if given.isValid() else None
    if isinstance(given, float):
        return given if math.isfinite(given) else None
    if isinstance(given, (list, dict)):
        return json.dumps(given, ensure_ascii=False, default=str)
    if isinstance(given, (bool, int, str)):
        return given
    return str(given)


def _type(field) -> str | None:
    """A field's Esri type, where the server has to be told it. An integer's size it sees from the values."""
    name = field.typeName().lower()
    kind = field.type()
    if kind in (QVariant.Date, QVariant.DateTime):
        return DATE
    if kind == QVariant.Double:
        return DOUBLE
    if kind in (QVariant.Int, QVariant.UInt, QVariant.LongLong, QVariant.ULongLong, QVariant.Bool) and "json" not in name:
        return None
    return TEXT


class Source:
    """What is sent of a layer. Made in the window's thread; `read` may run in another."""

    def __init__(self, layer: QgsVectorLayer, selected: bool) -> None:
        self.name = layer.name()
        self.fields = [f for f in layer.fields() if f.type() != QVariant.ByteArray and column_name(f.name()) not in OWN]
        self.left_out = [f.name() for f in layer.fields() if f.type() == QVariant.ByteArray]
        self.types = {f.name(): t for f in self.fields if (t := _type(f))}
        #: The largest whole number and the longest text in each field, known once the features are read.
        self.most: dict[str, int] = {}
        self.spatial = layer.isSpatial()
        self.count = layer.selectedFeatureCount() if selected else layer.featureCount()
        self._source = QgsVectorLayerFeatureSource(layer)
        self._request = QgsFeatureRequest()
        if selected:
            self._request.setFilterFids(layer.selectedFeatureIds())
        wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
        self._to = QgsCoordinateTransform(layer.crs(), wgs84, QgsProject.instance().transformContext())

    def names(self) -> list[str]:
        return [f.name() for f in self.fields]

    def read(self, keep: set[str] | None = None, feedback=None, say=lambda _step, _share: None) -> tuple[bytes, int]:
        """The features as a GeoJSON document, with the fields in `keep`, and how many there are."""
        wanted = [f.name() for f in self.fields if keep is None or f.name() in keep]
        keys = [json.dumps(n, ensure_ascii=False) + ":" for n in wanted]
        whole = [i for i, n in enumerate(wanted) if n not in self.types]
        texts = [i for i, n in enumerate(wanted) if self.types.get(n) == TEXT]
        most = [0] * len(wanted)
        parts, count = [], 0
        for feature in self._source.getFeatures(self._request):
            if feedback and feedback.isCanceled():
                raise PortalError(tr("Cancelled."))
            shape = "null"
            if self.spatial and feature.hasGeometry():
                geometry = feature.geometry()
                try:
                    geometry.transform(self._to)
                except QgsCsException:
                    raise PortalError(tr("Feature {id} cannot be brought into WGS 84. Check the layer's coordinate system.",
                                         id=feature.id())) from None
                shape = geometry.asJson(10) if not geometry.isEmpty() else "null"
            given = [value(feature[n]) for n in wanted]
            for i in whole:
                if given[i] is not None:
                    most[i] = max(most[i], abs(given[i]))
            for i in texts:
                if given[i] is not None:
                    most[i] = max(most[i], len(str(given[i])))
            values = (json.dumps(v, ensure_ascii=False) for v in given)
            parts.append(f'{{"type":"Feature","geometry":{shape},"properties":{{{",".join(k + v for k, v in zip(keys, values))}}}}}')
            count += 1
            if count % 500 == 0 and self.count > 0:
                say("read", min(1.0, count / self.count))
        self.most = dict(zip(wanted, most))
        self.types.update({wanted[i]: DOUBLE for i in whole if INT32 < most[i] <= EXACT})
        return ('{"type":"FeatureCollection","features":[' + ",".join(parts) + "]}").encode(), count


def match(names: list[str], about: dict) -> tuple[dict[str, str], list[str]]:
    """Which of a server layer's fields each of QGIS's goes into, and those that go into none."""
    there = {f["name"].lower(): f["name"] for f in about.get("fields") or []
             if f.get("type") not in NOT_WRITTEN and f.get("editable") is not False and f["name"].lower() not in OWN}
    found, lost = {}, []
    for name in names:
        target = there.get(name.lower()) or there.get(column_name(name))
        if target and target not in found.values():
            found[name] = target
        elif column_name(name) not in OWN:
            lost.append(name)
    return found, lost


class Plan:
    """What overwriting changes in a server layer's fields.

    `add` and `retype` are fields as addToDefinition takes them, `drop` are names on the server, and `into` is where each of
    QGIS's fields goes. `kept` are those the server fills by itself. Exact once the source is read; before that a whole number
    or a text that turns out too long for its field is not known.
    """

    def __init__(self, source: Source, about: dict) -> None:
        there = {f["name"].lower(): f for f in about.get("fields") or []}
        self.into, missing = match(source.names(), about)
        self.add, self.retype, self.kept = [], [], []
        for field in source.fields:
            name = field.name()
            wanted = {"name": column_name(name), "type": source.types.get(name, BIG if source.most.get(name, 0) > EXACT else WHOLE), "alias": field.alias() or name}
            if name in self.into:
                old = there[self.into[name].lower()]
                if not _holds(old, field.typeName(), wanted["type"], source.most.get(name, 0)):
                    self.retype.append({**wanted, "name": old["name"], "alias": old.get("alias") or wanted["alias"]})
            elif name in missing:
                if name.lower() in there or column_name(name) in there:
                    self.kept.append(name)
                elif column_name(name) not in (a["name"] for a in self.add):
                    self.add.append(wanted)
                    self.into[name] = wanted["name"]
        tracked = {str(v).lower() for v in (about.get("editFieldsInfo") or {}).values()}
        filled = {v.lower() for v in self.into.values()} | {column_name(n) for n in source.left_out}
        self.drop = [f["name"] for key, f in there.items() if key not in filled | tracked | OWN and f.get("type") not in NOT_WRITTEN
                     and f.get("editable") is not False]


def _holds(old: dict, here: str, kind: str, most: int) -> bool:
    there = old.get("type")
    if kind == TEXT and there == TEXT:
        return not old.get("length") or most <= int(old["length"])
    if there == here and most <= INT32:
        return True  # the layer came from the server with this type
    if kind == WHOLE and there == "esriFieldTypeSmallInteger":
        return most < 2**15
    if kind == DOUBLE and there == BIG:
        return most > INT32  # only a whole number is measured
    return there in HOLDS.get(kind, ())


def drawn_with(about: dict) -> set[str]:
    """The fields that a server layer's symbols and labels read, in small letters. The server deletes none of them."""
    drawing = about.get("drawingInfo") or {}
    text = json.dumps([drawing.get("labelingInfo"), drawing.get("renderer")], ensure_ascii=False).lower()
    named = {f["name"].lower() for f in about.get("fields") or []}
    return {n for n in named if f'"{n}"' in text or f"[{n}]" in text or f"$feature.{n}" in text or f"$feature['{n}']" in text}


def kept_by(about: dict) -> set[str]:
    """The fields that hold a server layer's subtypes and its time, in small letters."""
    time = about.get("timeInfo") or {}
    return {str(v).lower() for v in (about.get("typeIdField"), about.get("subtypeField"), time.get("startTimeField"), time.get("endTimeField")) if v}


def shape_of(layer: QgsVectorLayer) -> str:
    """What a server layer of this layer's features says of its geometry; "" for a table."""
    return {0: "esriGeometryPoint", 1: "esriGeometryPolyline", 2: "esriGeometryPolygon"}.get(int(layer.geometryType()), "")


def fits(layer: QgsVectorLayer, about: dict) -> bool:
    there = (about.get("geometryType") or "").replace("Multipoint", "Point")
    return shape_of(layer) == there


def published(names: list[str], about: dict) -> dict[str, str]:
    """The server's name of every field that it has, by QGIS's."""
    there = {f["name"].lower(): f["name"] for f in about.get("fields") or []}
    return {n: t for n in names if (t := there.get(n.lower()) or there.get(column_name(n)))}
