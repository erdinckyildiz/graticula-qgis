"""Tests that need QGIS's Python and no server.

    python-qgis-ltr.bat -m unittest discover -s tests       (Windows; elsewhere the Python that has qgis)
"""
import json
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(HERE), str(HERE / "scripts")]

from qgis.core import (Qgis, QgsApplication, QgsCategorizedSymbolRenderer, QgsDataSourceUri, QgsFeature, QgsFillSymbol, QgsGeometry,
                       QgsGraduatedSymbolRenderer, QgsHeatmapRenderer, QgsLineSymbol, QgsMarkerSymbol, QgsPalLayerSettings,
                       QgsRendererCategory, QgsRendererRange, QgsSimpleLineSymbolLayer, QgsSingleSymbolRenderer, QgsVectorLayer,
                       QgsVectorLayerSimpleLabeling)
from qgis.PyQt.QtCore import QDate, QDateTime, QTime
from qgis.PyQt.QtGui import QColor

app = QgsApplication([], True)
app.initQgis()

import words
from graticula import data, layers, portal, search, symbols


def layer(kind="Point", rows=(), shape="Point(30 40)", more=""):
    made = QgsVectorLayer(f"{kind}?crs=EPSG:4326&field=Ad:string&field=n:integer&field=big:int8&field=x:double&field=t:datetime{more}", "l", "memory")
    out = []
    for values in rows:
        f = QgsFeature(made.fields())
        f.setAttributes(list(values))
        if shape:
            f.setGeometry(QgsGeometry.fromWkt(shape))
        out.append(f)
    made.dataProvider().addFeatures(out)
    return made


def marker(**k):
    return QgsMarkerSymbol.createSimple({a: str(b) for a, b in k.items()})


class Address(unittest.TestCase):
    def test_what_a_person_types(self):
        for given in ("gis.example.com", "https://GIS.example.com/", "https://gis.example.com/sharing/rest", " gis.example.com/rest/services/ "):
            self.assertEqual(portal.normalize(given), "https://gis.example.com")
        self.assertEqual(portal.normalize("https://a.b/portal/rest"), "https://a.b/portal")

    def test_a_password_does_not_travel_in_the_clear(self):
        for given in ("http://gis.example.com", "https://u:p@gis.example.com", ""):
            with self.assertRaises(portal.PortalError):
                portal.normalize(given)
        self.assertEqual(portal.normalize("http://localhost:8080"), "http://localhost:8080")


class Sources(unittest.TestCase):
    def test_a_secured_layer_names_the_sign_in_and_no_token(self):
        url = "https://h/rest/services/a b/FeatureServer/0"
        uri = QgsDataSourceUri(layers.features(url, "abc1234", {"wkid": 102100, "latestWkid": 3857}))
        self.assertEqual((uri.param("url"), uri.param("crs"), uri.authConfigId()), (url, "EPSG:3857", "abc1234"))

    def test_image_services_are_not_read_in_tiles(self):
        self.assertEqual(QgsDataSourceUri(layers.images("https://h/x/ImageServer", "")).param("tiled"), "false")
        self.assertEqual(QgsDataSourceUri(layers.images("https://h/x/MapServer", "")).param("tiled"), "")

    def test_a_vector_tile_address_survives(self):
        uri = QgsDataSourceUri()
        uri.setEncodedUri(layers.tiles("https://h/rest/services/ülke/VectorTileServer", "abc1234", 14))
        self.assertEqual(uri.param("url"), "https://h/rest/services/ülke/VectorTileServer/tile/{z}/{y}/{x}.pbf")
        self.assertEqual((uri.param("zmax"), uri.param("authcfg")), ("14", "abc1234"))


class Features(unittest.TestCase):
    def test_values_and_types(self):
        moment = QDateTime(QDate(2026, 6, 1), QTime(13, 30))
        source = data.Source(layer(rows=[("ığ \"ş\"", 1, 5_000_000_000, 0.1, moment), (None, None, 1, float("nan"), None)]), False)
        document, count = source.read()
        first, second = (f["properties"] for f in json.loads(document)["features"])
        self.assertEqual(count, 2)
        self.assertEqual((first["Ad"], first["n"], first["big"], first["x"]), ('ığ "ş"', 1, 5_000_000_000, 0.1))
        self.assertEqual(first["t"], moment.toUTC().toString("yyyy-MM-ddTHH:mm:ss.zzz") + "Z")
        self.assertEqual(second, {"Ad": None, "n": None, "big": 1, "x": None, "t": None})
        self.assertEqual(source.types, {"Ad": data.TEXT, "x": data.DOUBLE, "t": data.DATE, "big": data.DOUBLE})

    def test_small_whole_numbers_are_left_to_the_server(self):
        source = data.Source(layer(rows=[("a", 1, 2, 3, None)]), False)
        source.read()
        self.assertNotIn("big", source.types)

    def test_shapes_go_in_wgs84_and_none_stays_none(self):
        made = QgsVectorLayer("Point?crs=EPSG:3857&field=a:integer", "l", "memory")
        one, none = QgsFeature(made.fields()), QgsFeature(made.fields())
        one.setGeometry(QgsGeometry.fromWkt("Point(3339584.7238 4865942.2795)"))
        made.dataProvider().addFeatures([one, none])
        found = [f["geometry"] for f in json.loads(data.Source(made, False).read()[0])["features"]]
        self.assertAlmostEqual(found[0]["coordinates"][0], 30, 6)
        self.assertAlmostEqual(found[0]["coordinates"][1], 40, 6)
        self.assertIsNone(found[1])

    def test_only_the_selected(self):
        made = layer(rows=[("a", 1, 1, 1, None), ("b", 2, 1, 1, None)])
        made.selectByExpression("n = 2")
        self.assertEqual([f["properties"]["Ad"] for f in json.loads(data.Source(made, True).read()[0])["features"]], ["b"])

    def test_what_the_server_makes_itself_is_not_sent(self):
        made = layer(rows=[("a", 1, 1, 1, None, 7, "{x}")], more="&field=objectid:integer&field=globalid:string")
        self.assertEqual(data.Source(made, False).names(), ["Ad", "n", "big", "x", "t"])

    def test_match(self):
        about = {"fields": [{"name": "n_fus", "type": "esriFieldTypeInteger"}, {"name": "ad", "type": "esriFieldTypeString"},
                            {"name": "objectid", "type": "esriFieldTypeOID"}, {"name": "kilitli", "type": "esriFieldTypeString", "editable": False}]}
        self.assertEqual(data.match(["Nüfus", "AD", "objectid", "kilitli", "yok"], about), ({"Nüfus": "n_fus", "AD": "ad"}, ["kilitli", "yok"]))

    def test_service_names(self):
        self.assertEqual(data.service_name("İlçe sınırları (2026)"), "Ilce_sinirlari_2026")
        self.assertEqual(data.service_name("2026"), "layer_2026")


class Drawing(unittest.TestCase):
    def read(self, renderer, kind="Point"):
        made = layer(kind)
        made.setRenderer(renderer)
        drawing, notes = symbols.read(made)
        return drawing["renderer"], notes

    def test_a_circle_stays_a_circle(self):
        got, notes = self.read(QgsSingleSymbolRenderer(marker(name="circle", size=4, color="255,0,0,128", outline_width=1)))
        self.assertEqual((got["symbol"]["type"], got["symbol"]["color"], got["symbol"]["size"]), ("esriSMS", [255, 0, 0, 128], 11.339))
        self.assertEqual((got["symbol"]["outline"]["width"], notes), (2.835, []))

    def test_another_shape_is_a_picture_and_then_every_class_is(self):
        got, _ = self.read(QgsCategorizedSymbolRenderer("Ad", [QgsRendererCategory("a", marker(name="star", size=5), "A"),
                                                                QgsRendererCategory(None, marker(name="circle", size=5), "rest")]))
        self.assertEqual([got["uniqueValueInfos"][0]["symbol"]["type"], got["defaultSymbol"]["type"], got["defaultLabel"]], ["esriPMS", "esriPMS", "rest"])

    def test_values_that_share_a_class(self):
        got, _ = self.read(QgsCategorizedSymbolRenderer('"n"', [QgsRendererCategory([1, 2.0], marker(name="circle"), "few")]))
        self.assertEqual((got["field1"], [(i["value"], i["label"]) for i in got["uniqueValueInfos"]]), ("n", [("1", "few"), ("2", "few")]))
        self.assertNotIn("defaultSymbol", got)

    def test_a_class_switched_off_is_said(self):
        _, notes = self.read(QgsCategorizedSymbolRenderer("n", [QgsRendererCategory(1, marker(), "a"), QgsRendererCategory(2, marker(), "b", False)]))
        self.assertEqual(notes, ["classes switched off here"])

    def test_an_expression_is_said(self):
        got, notes = self.read(QgsCategorizedSymbolRenderer("n * 2", [QgsRendererCategory(2, marker(), "a")]))
        self.assertEqual((got["type"], notes), ("simple", ["classes by an expression"]))

    def test_lines(self):
        dash = QgsLineSymbol.createSimple({"line_width": "1", "line_style": "dash", "line_color": "#010203"})
        two = QgsLineSymbol.createSimple({"line_width": "2"})
        two.appendSymbolLayer(QgsSimpleLineSymbolLayer(QColor("#ffffff"), 1))
        got, _ = self.read(QgsGraduatedSymbolRenderer("x", [QgsRendererRange(1, 2, two, "b"), QgsRendererRange(-1, 1, dash, "a")]), "LineString")
        first, second = got["classBreakInfos"]
        self.assertEqual((got["minValue"], first["classMaxValue"], first["symbol"]["style"], first["symbol"]["width"]), (-1, 1, "esriSLSDash", 2.835))
        self.assertEqual([s["width"] for s in second["symbol"]["symbol"]["symbolLayers"]], [2.835, 5.669])  # the top one first

    def test_a_hatch_has_a_light_fill_under_it(self):
        got, notes = self.read(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple({"style": "b_diagonal", "color": "#c83232"})), "Polygon")
        kinds = [s["type"] for s in got["symbol"]["symbol"]["symbolLayers"]]
        self.assertEqual((kinds, len(notes)), (["CIMSolidStroke", "CIMHatchFill", "CIMSolidFill"], 1))

    def test_a_heatmap_is_not_drawn(self):
        with self.assertRaises(symbols.NotDrawn):
            self.read(QgsHeatmapRenderer())

    def test_labels_and_the_servers_names(self):
        made = layer()
        settings = QgsPalLayerSettings()
        settings.fieldName, settings.placement = "Ad", Qgis.LabelPlacement.OverPoint
        settings.scaleVisibility, settings.minimumScale, settings.maximumScale = True, 50000, 1000
        point = settings.pointSettings()
        point.setQuadrant(Qgis.LabelQuadrantPosition.Below)
        settings.setPointSettings(point)
        made.setLabeling(QgsVectorLayerSimpleLabeling(settings))
        made.setLabelsEnabled(True)
        drawing, _ = symbols.read(made)
        one = drawing["labelingInfo"][0]
        self.assertEqual((one["labelPlacement"], one["minScale"], one["maxScale"]), ("esriServerPointLabelPlacementBelowCenter", 50000, 1000))
        self.assertEqual(symbols.renamed(drawing, {"Ad": "ad"})[0]["labelingInfo"][0]["labelExpression"], "[ad]")
        there, notes = symbols.renamed(drawing, {})
        self.assertEqual((there["labelingInfo"], notes), ([], ["labels by a field the server does not have"]))


class Overwriting(unittest.TestCase):
    def layer(self, fields):
        made = QgsVectorLayer("Point?crs=EPSG:4326&" + "&".join("field=" + f for f in fields), "x", "memory")
        one = QgsFeature(made.fields())
        one.setGeometry(QgsGeometry.fromWkt("Point(1 2)"))
        for i, field in enumerate(made.fields()):
            one[i] = {"yil": 2020, "ad": "uzun bir ad", "oran": 1.5}.get(field.name())
        made.dataProvider().addFeatures([one])
        return made

    def plan(self, fields, there):
        source = data.Source(self.layer(fields), False)
        source.read()
        return data.Plan(source, {"fields": [{"name": n, "type": "esriFieldType" + t, "length": 5} for n, t in there]})

    def test_the_same_fields_change_nothing(self):
        plan = self.plan(["yil:integer", "oran:double"], [("objectid", "OID"), ("yil", "Integer"), ("oran", "Double"), ("globalid", "GlobalID")])
        self.assertEqual((plan.add, plan.retype, plan.drop, plan.into), ([], [], [], {"yil": "yil", "oran": "oran"}))

    def test_new_old_and_changed(self):
        plan = self.plan(["yil:integer", "Yeni Alan:string"], [("yil", "String"), ("eski", "Integer")])
        self.assertEqual([(f["name"], f["type"], f["alias"]) for f in plan.add], [("yeni_alan", "esriFieldTypeString", "Yeni Alan")])
        self.assertEqual([(f["name"], f["type"]) for f in plan.retype], [("yil", "esriFieldTypeInteger")])
        self.assertEqual((plan.drop, plan.into), (["eski"], {"yil": "yil", "Yeni Alan": "yeni_alan"}))

    def test_a_text_that_does_not_fit(self):
        self.assertEqual([f["name"] for f in self.plan(["ad:string(50)"], [("ad", "String")]).retype], ["ad"])

    def test_what_the_server_fills_stays(self):
        source = data.Source(self.layer(["created_date:datetime"]), False)
        plan = data.Plan(source, {"fields": [{"name": "created_date", "type": "esriFieldTypeDate", "editable": False}],
                                  "editFieldsInfo": {"creationDateField": "created_date"}})
        self.assertEqual((plan.add, plan.drop, plan.kept), ([], [], ["created_date"]))

    def test_the_fields_that_symbols_read(self):
        about = {"fields": [{"name": n} for n in ("Tur", "ad", "yas", "kod")], "typeIdField": "kod", "drawingInfo": {
            "renderer": {"type": "uniqueValue", "field1": "tur"}, "labelingInfo": [{"labelExpression": "[ad]"}]}}
        self.assertEqual((data.drawn_with(about), data.kept_by(about)), ({"tur", "ad"}, {"kod"}))


class Searching(unittest.TestCase):
    def test_plain_words(self):
        self.assertEqual(search.terms("  tren  hatt* "), "tren hatt*")
        self.assertEqual(search.terms('"tren yolu" -taslak'), '"tren yolu" -taslak')

    def test_what_would_spoil_a_query_is_left_out(self):
        for typed, asked in (('yok"', "yok"), ("(yok", "yok"), ("a:b", "a b"), ("-", ""), ('""', ""), ("(a OR", "a OR")):
            self.assertEqual(search.terms(typed), asked, typed)

    def test_a_query_goes_as_it_is(self):
        self.assertEqual(search.terms("owner:ada OR tags:yol"), "(owner:ada OR tags:yol)")

    def test_the_letters_i(self):
        for typed in ("istanbul", "İstanbul", "ıstanbul", "ISTANBUL"):
            ways = search.terms(typed).strip("()").split(" OR ")
            self.assertIn(typed, ways)
            self.assertIn("istanbul", [w.lower() for w in ways], typed)
        self.assertIn("İstanbul", search.terms("istanbul"))

    def test_a_listing_says_what_it_left_out(self):
        one = portal.Portal("https://a.b", "", "ada")
        item = {"type": "Map Service", "url": "https://a.b/x/MapServer"}
        one.ask = lambda _path, q: {"results": [item] * q["num"], "total": 2345, "nextStart": q["start"] + q["num"]}
        got, unread = one.search()
        self.assertEqual((len(got), unread), (portal.MOST, 2345 - portal.MOST))
        one.ask = lambda _path, q: {"results": [item] * 3, "total": 3, "nextStart": -1}
        self.assertEqual((len(one.search()[0]), one.search()[1]), (3, 0))

    def test_where_to_look(self):
        ask = lambda place, owner="", kind="": search.query("", place, kind, owner, "ada", ["g1", "g2"], "o1")
        self.assertTrue(ask(search.MINE, "bora").endswith(') owner:"ada"'))
        self.assertTrue(ask(search.GROUPS).endswith('(group:"g1" OR group:"g2")'))
        self.assertTrue(ask(search.ORGANIZATION, "bo").endswith('orgid:"o1" owner:bo*'))
        self.assertEqual(ask(search.ALL, "ada b", "Map Service"), '(type:"Map Service") owner:"ada b"')


class Words(unittest.TestCase):
    def test_every_text_has_its_turkish(self):
        have = json.loads((HERE / "graticula" / "words.json").read_text(encoding="utf-8"))["tr"]
        self.assertEqual((words.texts() - set(have), set(have) - words.texts()), (set(), set()))
        for text, said in have.items():
            self.assertEqual(sorted(p.split("}")[0] for p in text.split("{")[1:]), sorted(p.split("}")[0] for p in said.split("{")[1:]), text)


if __name__ == "__main__":
    unittest.main()
