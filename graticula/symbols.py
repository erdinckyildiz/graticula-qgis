"""A QGIS layer's symbols and labels as the drawingInfo an ArcGIS-shaped server takes.

QGIS reads a drawingInfo itself when it opens a service, so only this direction is here. What has no place on the other side
is named in the notes and not passed over in silence. Sizes in Esri's documents are points.
"""

from __future__ import annotations

import base64
import math

from qgis.core import (NULL, Qgis, QgsArrowSymbolLayer, QgsExpression, QgsFields, QgsLinePatternFillSymbolLayer, QgsLineSymbol,
                       QgsMarkerSymbol, QgsPalLayerSettings, QgsRenderContext, QgsSimpleFillSymbolLayer, QgsSimpleLineSymbolLayer,
                       QgsSimpleMarkerSymbolLayer, QgsSymbol, QgsUnitTypes, QgsVectorLayer, QgsWkbTypes)
from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, QPointF, Qt
from qgis.PyQt.QtGui import QColor, QImage, QPainter

#: The server's limits for one marker picture and for all of a layer's.
MOST_PICTURE, MOST_PICTURES = 256 * 1024, 900 * 1024
#: How many pixels a marker picture has for each of the 96 to the inch it is shown at.
SHARP = 4
UNITS = {QgsUnitTypes.RenderUnit.RenderMillimeters: 72 / 25.4, QgsUnitTypes.RenderUnit.RenderPoints: 1.0,
         QgsUnitTypes.RenderUnit.RenderPixels: 0.75, QgsUnitTypes.RenderUnit.RenderInches: 72.0}
#: A width of 0 is QGIS's hairline: one pixel.
HAIRLINE = 0.75
DASHES = {Qt.PenStyle.DashLine: "esriSLSDash", Qt.PenStyle.DotLine: "esriSLSDot", Qt.PenStyle.DashDotLine: "esriSLSDashDot",
          Qt.PenStyle.DashDotDotLine: "esriSLSDashDotDot"}
#: Qt's own patterns, in shares of the line's width.
STEPS = {Qt.PenStyle.DashLine: (4, 2), Qt.PenStyle.DotLine: (1, 2), Qt.PenStyle.DashDotLine: (4, 2, 1, 2),
         Qt.PenStyle.DashDotDotLine: (4, 2, 1, 2, 1, 2)}
#: Qt's hatches as the angles of their lines.
HATCHES = {Qt.BrushStyle.HorPattern: (0,), Qt.BrushStyle.VerPattern: (90,), Qt.BrushStyle.CrossPattern: (0, 90),
           Qt.BrushStyle.BDiagPattern: (45,), Qt.BrushStyle.FDiagPattern: (135,), Qt.BrushStyle.DiagCrossPattern: (45, 135)}
Q = Qgis.LabelQuadrantPosition
PLACED = {Q.AboveLeft: "AboveLeft", Q.Above: "AboveCenter", Q.AboveRight: "AboveRight", Q.Left: "CenterLeft", Q.Over: "CenterCenter",
          Q.Right: "CenterRight", Q.BelowLeft: "BelowLeft", Q.Below: "BelowCenter", Q.BelowRight: "BelowRight"}


class NotDrawn(Exception):
    """The layer is drawn in a way that no drawingInfo says."""


def cim(rgba: list[int]) -> dict:
    return {"type": "CIMRGBColor", "values": [*rgba[:3], round(rgba[3] / 2.55, 2)]}


def field_of(text: str, fields: QgsFields) -> str | None:
    """The field that a renderer's attribute or a label names, or None when it is an expression of more than that."""
    index = fields.lookupField(text)
    if index < 0:
        said = QgsExpression(text)
        if not said.isField():
            return None
        index = fields.lookupField(next(iter(said.referencedColumns()), ""))
    return fields[index].name() if index >= 0 else None


class _Out:
    def __init__(self, layer: QgsVectorLayer) -> None:
        self.layer, self.notes = layer, []
        self.point = layer.geometryType() == QgsWkbTypes.GeometryType.PointGeometry
        self.weight = 0
        #: The server draws the classes of a layer as one kind of marker, so with one picture all are pictures.
        self.pictures = False

    def note(self, what: str) -> None:
        if what not in self.notes:
            self.notes.append(what)

    def colour(self, given: QColor, opacity: float) -> list[int]:
        return [given.red(), given.green(), given.blue(), round(given.alpha() * opacity)]

    def points(self, size: float, unit) -> float:
        if unit not in UNITS:
            self.note("sizes in map units")
            return HAIRLINE
        return round(size * UNITS[unit], 3)

    def width(self, size: float, unit) -> float:
        return self.points(size, unit) or HAIRLINE

    # -- symbols ----------------------------------------------------------------------------
    def symbol(self, symbol: QgsSymbol) -> dict:
        if symbol.hasDataDefinedProperties():
            self.note("settings by an expression or a field")
        parts = [s for s in symbol.symbolLayers() if s.enabled()]
        if any(s.paintEffect() and s.paintEffect().enabled() and s.paintEffect().type() != "drawSource"
               and not (s.paintEffect().type() == "effectStack" and _plain(s.paintEffect())) for s in parts):
            self.note("shadows and other effects")
        opacity = symbol.opacity() * self.layer.opacity()
        if isinstance(symbol, QgsMarkerSymbol):
            return self.marker(symbol, parts, opacity)
        if isinstance(symbol, QgsLineSymbol):
            return self.line(parts, opacity)
        return self.fill(parts, opacity)

    def marker(self, symbol: QgsMarkerSymbol, parts: list, opacity: float) -> dict:
        if len(parts) == 1 and isinstance(parts[0], QgsSimpleMarkerSymbolLayer) and not self.pictures:
            one = parts[0]
            if _circle(one):
                size = self.points(one.size(), one.sizeUnit()) if one.sizeUnit() in UNITS else 6
                self.points(one.size(), one.sizeUnit())
                return {"type": "esriSMS", "style": "esriSMSCircle", "size": size, "angle": 0, "xoffset": 0, "yoffset": 0,
                        "color": self.colour(one.fillColor(), opacity), "outline": self.outline(one, opacity)}
        return self.picture(symbol) or {"type": "esriSMS", "style": "esriSMSCircle", "size": 6, "angle": 0, "xoffset": 0, "yoffset": 0,
                                        "color": self.colour(symbol.color(), opacity), "outline": NOTHING}

    def outline(self, one, opacity: float) -> dict:
        """The outline of a simple marker or a simple fill."""
        colour = self.colour(one.strokeColor(), opacity)
        if one.strokeStyle() == Qt.PenStyle.NoPen or not colour[3]:
            return NOTHING
        return {"type": "esriSLS", "style": DASHES.get(one.strokeStyle(), "esriSLSSolid"), "color": colour,
                "width": self.width(one.strokeWidth(), one.strokeWidthUnit())}

    def picture(self, symbol: QgsMarkerSymbol) -> dict | None:
        """A marker of any other kind, as it is drawn here. The point it stands on stays the picture's middle."""
        if any(u not in UNITS for u in (symbol.sizeUnit(), *(s.outputUnit() for s in symbol.symbolLayers()))):
            self.note("sizes in map units")
            return None
        drawn = symbol.clone()
        drawn.setOpacity(symbol.opacity() * self.layer.opacity())
        for one in drawn.symbolLayers():
            if isinstance(one, QgsSimpleMarkerSymbolLayer) and one.strokeWidth() == 0:
                one.setStrokeWidth(HAIRLINE)  # a hairline is one pixel, and here a pixel is a quarter of one
                one.setStrokeWidthUnit(QgsUnitTypes.RenderUnit.RenderPoints)
        for sharp in (SHARP, 2, 1):
            context = QgsRenderContext()
            context.setScaleFactor(96 * sharp / 25.4)
            drawn.startRender(context, QgsFields())
            box = drawn.bounds(QPointF(0, 0), context)
            drawn.stopRender(context)
            across = 2 * math.ceil(max(abs(box.left()), abs(box.right()), abs(box.top()), abs(box.bottom()))) + 2 * sharp
            if across <= 512:
                break
        else:
            self.note("large marker pictures, drawn as circles")
            return None
        image = QImage(across, across, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        context = QgsRenderContext.fromQPainter(painter)
        context.setScaleFactor(96 * sharp / 25.4)
        drawn.startRender(context, QgsFields())
        drawn.renderPoint(QPointF(across / 2, across / 2), None, context)
        drawn.stopRender(context)
        painter.end()
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        buffer.close()
        self.weight += data.size()
        if data.size() > MOST_PICTURE or self.weight > MOST_PICTURES:
            self.note("large marker pictures, drawn as circles")
            return None
        size = round(across / sharp * 0.75, 3)
        return {"type": "esriPMS", "imageData": base64.b64encode(bytes(data)).decode(), "contentType": "image/png",
                "width": size, "height": size, "angle": 0, "xoffset": 0, "yoffset": 0}

    def line(self, parts: list, opacity: float) -> dict:
        strokes = [s for s in (self.stroke(p, opacity) for p in parts) if s]
        if len(strokes) == 1 and strokes[0][1]:
            return strokes[0][1]
        if not strokes:
            colour = self.colour(parts[0].color(), opacity) if parts else [0, 0, 0, 0]
            return {"type": "esriSLS", "style": "esriSLSSolid", "color": colour, "width": HAIRLINE}
        return {"type": "CIMSymbolReference", "symbol": {"type": "CIMLineSymbol", "symbolLayers": [s[0] for s in strokes[::-1]]}}

    def stroke(self, one, opacity: float) -> tuple[dict, dict | None] | None:
        """One line as a CIM layer, and as a plain Esri line where that says the same."""
        if not isinstance(one, QgsSimpleLineSymbolLayer):
            self.note("arrows" if isinstance(one, QgsArrowSymbolLayer) else "markers and patterns along lines")
            return None
        if one.penStyle() == Qt.PenStyle.NoPen:
            return None
        if one.offset():
            self.note("line offsets")
        colour, width = self.colour(one.color(), opacity), self.width(one.width(), one.widthUnit())
        caps = {Qt.PenCapStyle.FlatCap: "Butt", Qt.PenCapStyle.SquareCap: "Square"}
        joins = {Qt.PenJoinStyle.MiterJoin: "Miter", Qt.PenJoinStyle.BevelJoin: "Bevel"}
        layer = {"type": "CIMSolidStroke", "enable": True, "width": width, "color": cim(colour),
                 "capStyle": caps.get(one.penCapStyle(), "Round"), "joinStyle": joins.get(one.penJoinStyle(), "Round")}
        plain = None
        if one.useCustomDashPattern():
            steps = [self.points(d, one.customDashPatternUnit()) for d in one.customDashVector()]
        else:
            steps = [round(d * width, 3) for d in STEPS.get(one.penStyle(), ())]
            plain = {"type": "esriSLS", "style": DASHES.get(one.penStyle(), "esriSLSSolid"), "color": colour, "width": width}
        if steps:
            layer["effects"] = [{"type": "CIMGeometricEffectDashes", "dashTemplate": steps, "lineDashEnding": "NoConstraint"}]
        return layer, plain

    def fill(self, parts: list, opacity: float) -> dict:
        if len(parts) == 1 and isinstance(parts[0], QgsSimpleFillSymbolLayer) and parts[0].brushStyle() in (Qt.BrushStyle.SolidPattern, Qt.BrushStyle.NoBrush):
            one = parts[0]
            clear = one.brushStyle() == Qt.BrushStyle.NoBrush
            return {"type": "esriSFS", "style": "esriSFSNull" if clear else "esriSFSSolid",
                    "color": [0, 0, 0, 0] if clear else self.colour(one.fillColor(), opacity), "outline": self.outline(one, opacity)}
        layers = []
        for one in parts:
            if isinstance(one, QgsSimpleFillSymbolLayer):
                layers += self.simple_fill(one, opacity)
            elif isinstance(one, QgsLinePatternFillSymbolLayer):
                inner = [s for s in one.subSymbol().symbolLayers() if isinstance(s, QgsSimpleLineSymbolLayer)]
                if inner:
                    layers.append(self.hatch(one.lineAngle(), self.points(one.distance(), one.distanceUnit()),
                                             self.width(inner[0].width(), inner[0].widthUnit()), self.colour(inner[0].color(), opacity)))
            elif isinstance(one, QgsSimpleLineSymbolLayer):
                stroke = self.stroke(one, opacity)
                layers += [stroke[0]] if stroke else []
            else:
                self.note("fills of gradients, markers and pictures")
                if one.color().alpha() and one.type() == Qgis.SymbolType.Fill:
                    layers.append({"type": "CIMSolidFill", "enable": True, "color": cim(self.colour(one.color(), opacity))})
        if not any(s["type"] == "CIMSolidFill" for s in layers):
            # Not every client draws a hatch, and none draws an area without a fill. A light one stands for the hatch.
            hatch = next((s["lineSymbol"]["symbolLayers"][0]["color"]["values"] for s in layers if s["type"] == "CIMHatchFill"), None)
            colour = [*hatch[:3], round(hatch[3] * 0.3, 2)] if hatch else [255, 255, 255, 0]
            layers.insert(0, {"type": "CIMSolidFill", "enable": True, "color": {"type": "CIMRGBColor", "values": colour}})
        return {"type": "CIMSymbolReference", "symbol": {"type": "CIMPolygonSymbol", "symbolLayers": layers[::-1]}}

    def simple_fill(self, one: QgsSimpleFillSymbolLayer, opacity: float) -> list[dict]:
        colour, brush = self.colour(one.fillColor(), opacity), one.brushStyle()
        if brush in HATCHES:
            out = [self.hatch(angle, 6, HAIRLINE, colour) for angle in HATCHES[brush]]
        else:
            if brush not in (Qt.BrushStyle.SolidPattern, Qt.BrushStyle.NoBrush):
                self.note("dotted fills")
            out = [] if brush == Qt.BrushStyle.NoBrush else [{"type": "CIMSolidFill", "enable": True, "color": cim(colour)}]
        edge = self.outline(one, opacity)
        if edge is not NOTHING:
            stroke = {"type": "CIMSolidStroke", "enable": True, "width": edge["width"], "color": cim(edge["color"])}
            if one.strokeStyle() in STEPS:
                stroke["effects"] = [{"type": "CIMGeometricEffectDashes", "lineDashEnding": "NoConstraint",
                                      "dashTemplate": [round(d * edge["width"], 3) for d in STEPS[one.strokeStyle()]]}]
            out.append(stroke)
        return out

    def hatch(self, angle: float, apart: float, width: float, colour: list[int]) -> dict:
        self.note("hatched fills, drawn as a light fill where hatches are not known")
        return {"type": "CIMHatchFill", "enable": True, "rotation": float(angle), "separation": apart, "lineSymbol": {
            "type": "CIMLineSymbol", "symbolLayers": [{"type": "CIMSolidStroke", "enable": True, "width": width, "color": cim(colour)}]}}

    def mixed(self, classes: list) -> None:
        marks = [c.symbol().symbolLayers() for c in classes if isinstance(c.symbol(), QgsMarkerSymbol)]
        self.pictures = any(len(m) != 1 or not isinstance(m[0], QgsSimpleMarkerSymbolLayer) or not _circle(m[0]) for m in marks)

    # -- the renderer -----------------------------------------------------------------------
    def simple(self, symbol: QgsSymbol) -> dict:
        return {"type": "simple", "symbol": self.symbol(symbol), "label": "", "description": ""}

    def renderer(self, given=None) -> dict:
        given = given or self.layer.renderer()
        kind = given.type() if given else ""
        if kind in ("pointCluster", "pointDisplacement", "mergedFeatureRenderer", "invertedPolygonRenderer"):
            self.note({"pointCluster": "clusters", "pointDisplacement": "moved points", "mergedFeatureRenderer": "merged features"}
                      .get(kind, "inverted fill"))
            return self.renderer(given.embeddedRenderer())
        if kind == "singleSymbol":
            return self.simple(given.symbol())
        if kind == "categorizedSymbol":
            return self.categories(given)
        if kind == "graduatedSymbol":
            return self.classes(given)
        if kind == "RuleRenderer":
            rules = [r for r in given.rootRule().descendants() if r.active() and r.symbol()]
            if len(rules) == 1 and not rules[0].filterExpression():
                return self.simple(rules[0].symbol())
            if rules:
                self.note("rules: every feature has the first rule's symbol")
                return self.simple(rules[0].symbol())
        raise NotDrawn(kind)

    def categories(self, given) -> dict:
        shown = [c for c in given.categories() if c.renderState()]
        field = field_of(given.classAttribute(), self.layer.fields())
        if not shown:
            raise NotDrawn("empty")
        if not field:
            self.note("classes by an expression")
            return self.simple(shown[0].symbol())
        if len(shown) < len(given.categories()):
            self.note("classes switched off here")
        self.mixed(shown)
        infos, rest = [], None
        for one in shown:
            values = one.value() if isinstance(one.value(), list) else [one.value()]
            drawn = self.symbol(one.symbol())
            for v in values:
                if v is None or v == NULL or v == "":
                    rest = (drawn, one.label())
                else:
                    text = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
                    infos.append({"value": text, "label": one.label() or text, "symbol": drawn})
        out = {"type": "uniqueValue", "field1": field, "uniqueValueInfos": infos}
        return {**out, "defaultSymbol": rest[0], "defaultLabel": rest[1]} if rest else out

    def classes(self, given) -> dict:
        shown = [r for r in given.ranges() if r.renderState()]
        field = field_of(given.classAttribute(), self.layer.fields())
        if not shown:
            raise NotDrawn("empty")
        if not field:
            self.note("classes by an expression")
            return self.simple(shown[0].symbol())
        if len(shown) < len(given.ranges()):
            self.note("classes switched off here")
        self.mixed(shown)
        shown.sort(key=lambda r: r.upperValue())
        return {"type": "classBreaks", "field": field, "minValue": shown[0].lowerValue(), "classBreakInfos": [
            {"classMinValue": r.lowerValue(), "classMaxValue": r.upperValue(), "label": r.label(), "symbol": self.symbol(r.symbol())}
            for r in shown]}

    # -- labels -----------------------------------------------------------------------------
    def labels(self) -> list[dict]:
        labeling = self.layer.labeling()
        if not self.layer.labelsEnabled() or labeling is None:
            return []
        if labeling.type() != "simple":
            self.note("label rules")
            return []
        given = labeling.settings()
        if not given.drawLabels:
            return []
        field = field_of(given.fieldName, self.layer.fields())
        if not field:
            self.note("labels by an expression")
            return []
        if given.dataDefinedProperties().hasActiveProperties():
            self.note("label settings by an expression or a field")
        form = given.format()
        if form.background().enabled() or form.shadow().enabled() or given.callout() and given.callout().enabled():
            self.note("label backgrounds, shadows and callouts")
        halo, font = form.buffer(), form.font()
        bold = font.bold() or "bold" in form.namedStyle().lower()
        opacity = self.layer.opacity()
        ranged = given.scaleVisibility
        return [{
            "labelExpressionInfo": {"expression": f'$feature["{field}"]'}, "labelExpression": f"[{field}]", "useCodedValues": True,
            "labelPlacement": "esriServer" + self.placed(given),
            "minScale": given.minimumScale if ranged else 0, "maxScale": given.maximumScale if ranged else 0,
            "symbol": {"type": "esriTS", "color": self.colour(form.color(), form.opacity() * opacity),
                       "haloColor": self.colour(halo.color(), halo.opacity() * opacity),
                       "haloSize": self.points(halo.size(), halo.sizeUnit()) if halo.enabled() else 0,
                       "font": {"family": font.family(), "size": self.points(form.size(), form.sizeUnit()) if form.sizeUnit() in UNITS else 10,
                                "style": "italic" if font.italic() or "italic" in form.namedStyle().lower() else "normal",
                                "weight": "bold" if bold else "normal"}}}]

    def placed(self, given: QgsPalLayerSettings) -> str:
        shape = self.layer.geometryType()
        if shape == QgsWkbTypes.GeometryType.LineGeometry:
            return "LinePlacementAboveAlong"
        if shape == QgsWkbTypes.GeometryType.PolygonGeometry:
            return "PolygonPlacementAlwaysHorizontal"
        where = "AboveRight"  # where QGIS tries first when it chooses the side itself
        if given.placement == Qgis.LabelPlacement.OverPoint:
            where = PLACED.get(given.pointSettings().quadrant() if hasattr(given, "pointSettings") else given.quadOffset, where)
        return "PointLabelPlacement" + where

    def drawing(self) -> dict:
        if self.layer.blendMode() != QPainter.CompositionMode.CompositionMode_SourceOver:
            self.note("blending")
        if self.layer.diagramsEnabled():
            self.note("charts")
        return {"renderer": self.renderer(), "transparency": 0, "labelingInfo": self.labels()}


NOTHING = {"type": "esriSLS", "style": "esriSLSNull", "color": [0, 0, 0, 0], "width": 0}


def _circle(one: QgsSimpleMarkerSymbolLayer) -> bool:
    return one.shape() == Qgis.MarkerShape.Circle and one.offset().x() == 0 and one.offset().y() == 0


def _plain(stack) -> bool:
    """Whether an effect stack only draws the symbol itself, as QGIS's default one does."""
    return all(e.type() == "drawSource" or not e.enabled() for e in stack.effectList())


def read(layer: QgsVectorLayer) -> tuple[dict, list[str]]:
    """The layer's drawing with QGIS's field names, and what it could not carry. Runs in the window's thread.

    Raises NotDrawn for a layer drawn in a way that has no counterpart, such as a heatmap.
    """
    out = _Out(layer)
    return out.drawing(), out.notes


def plain(shape: str) -> dict:
    """One grey symbol that reads no field, for a server layer of this kind of geometry."""
    line = {"type": "esriSLS", "style": "esriSLSSolid", "color": [90, 90, 90, 255], "width": 0.75}
    symbol = line if "line" in shape.lower() else {"type": "esriSFS", "style": "esriSFSSolid", "color": [180, 180, 180, 255], "outline": line}
    if "point" in shape.lower():
        symbol = {"type": "esriSMS", "style": "esriSMSCircle", "color": [180, 180, 180, 255], "size": 5, "angle": 0, "xoffset": 0, "yoffset": 0,
                  "outline": line}
    return {"renderer": {"type": "simple", "symbol": symbol}, "labelingInfo": None}


def renamed(drawing: dict, names: dict[str, str]) -> tuple[dict, list[str]]:
    """The drawing with the server's field names; what reads a field that the server has not is taken out and named."""
    renderer, notes = dict(drawing["renderer"]), []
    for key in ("field", "field1"):
        if key in renderer:
            if renderer[key] in names:
                renderer[key] = names[renderer[key]]
            else:
                notes.append("classes by a field the server does not have")
                infos = renderer.get("uniqueValueInfos") or renderer.get("classBreakInfos")
                renderer = {"type": "simple", "symbol": infos[0]["symbol"], "label": "", "description": ""}
                break
    labels = []
    for one in drawing["labelingInfo"]:
        here = one["labelExpression"][1:-1]
        if here in names:
            labels.append({**one, "labelExpression": f"[{names[here]}]", "labelExpressionInfo": {"expression": f'$feature["{names[here]}"]'}})
        else:
            notes.append("labels by a field the server does not have")
    return {**drawing, "renderer": renderer, "labelingInfo": labels}, notes
