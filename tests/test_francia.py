"""Francia: lectura de las dos fuentes y horarios.

Los fragmentos son registros reales del flujo del 24/12/2026, recortados.
"""
import io, json, os, sys, pathlib, tempfile, unittest, zipfile
from datetime import datetime, timedelta
from unittest import mock

os.environ.setdefault("GASOLINERAS_CACHE", tempfile.mkdtemp())
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from gasolineras import francia
from gasolineras.horarios import TZ_PENINSULA, describir

AHORA = datetime(2026, 12, 24, 21, 30, tzinfo=TZ_PENINSULA)

XML = """<?xml version="1.0" encoding="ISO-8859-1" standalone="yes"?>
<pdv_liste>
  <pdv id="66530001" latitude="4277664" longitude="291638" cp="66530" pop="R">
    <adresse>Route du Barcares</adresse>
    <ville>CLAIRA</ville>
    <horaires automate-24-24="1">
      <jour id="1" nom="Lundi" ferme=""/>
      <jour id="2" nom="Mardi" ferme=""/>
      <jour id="3" nom="Mercredi" ferme=""/>
      <jour id="4" nom="Jeudi" ferme=""/>
      <jour id="5" nom="Vendredi" ferme=""/>
      <jour id="6" nom="Samedi" ferme=""/>
      <jour id="7" nom="Dimanche" ferme=""/>
    </horaires>
    <prix nom="Gazole" id="1" maj="2026-12-24 08:22:00" valeur="1.856"/>
    <prix nom="E10" id="5" maj="2026-12-24 08:22:00" valeur="1.929"/>
    <prix nom="SP98" id="6" maj="2025-12-04 05:44:00" valeur="1.989"/>
  </pdv>
  <pdv id="66170002" latitude="4269200" longitude="269100" cp="66170" pop="R">
    <adresse>157 AVENUE JEAN JAURES</adresse>
    <ville>Millas</ville>
    <horaires automate-24-24="">
      <jour id="1" nom="Lundi" ferme=""><horaire ouverture="06.30" fermeture="19.30"/></jour>
      <jour id="2" nom="Mardi" ferme=""><horaire ouverture="06.30" fermeture="19.30"/></jour>
      <jour id="3" nom="Mercredi" ferme=""><horaire ouverture="06.30" fermeture="19.30"/></jour>
      <jour id="4" nom="Jeudi" ferme=""><horaire ouverture="06.30" fermeture="19.30"/></jour>
      <jour id="5" nom="Vendredi" ferme=""><horaire ouverture="06.30" fermeture="19.30"/></jour>
      <jour id="6" nom="Samedi" ferme="1"><horaire ouverture="01.00" fermeture="01.00"/></jour>
      <jour id="7" nom="Dimanche" ferme="">
        <horaire ouverture="07.00" fermeture="13.00"/><horaire ouverture="13.00" fermeture="13.00"/>
      </jour>
    </horaires>
    <prix nom="Gazole" id="1" maj="2026-12-11 10:43:13" valeur="2.095"/>
  </pdv>
  <pdv id="44260003" latitude="4735931" longitude="-186116" cp="44260" pop="R">
    <adresse>Rue des Musiciens</adresse>
    <ville>Malville</ville>
    <prix nom="Gazole" id="1" maj="2026-10-01 14:52:33" valeur="1.899"/>
  </pdv>
</pdv_liste>
"""


def _zip(xml: str, cuando=(2026, 12, 24, 20, 10, 16)) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("PrixCarburants_instantane.xml", cuando), xml.encode("iso-8859-1"))
    return buf.getvalue()


def _parse_xml(xml=XML, **k):
    with mock.patch.object(francia, "ahora", return_value=AHORA):
        return francia._parse_xml(_zip(xml, **k))


class TestXML(unittest.TestCase):
    def setUp(self):
        self.est, self.fecha = _parse_xml()
        self.por_id = {e.id: e for e in self.est}

    def test_coordenadas_en_cienmilesimas(self):
        e = self.por_id["FR66530001"]
        self.assertAlmostEqual(e.lat, 42.77664)
        self.assertAlmostEqual(e.lon, 2.91638)
        self.assertEqual(e.pais, "FR")

    def test_mapea_los_productos_a_los_alias_comunes(self):
        e = self.por_id["FR66530001"]
        self.assertEqual(e.precio("goa"), 1.856)
        self.assertEqual(e.precio("e10"), 1.929)

    def test_descarta_precios_de_hace_mas_de_un_mes(self):
        # SP98 de hace un ano: la estacion ya no lo informa.
        self.assertIsNone(self.por_id["FR66530001"].precio("g98"))

    def test_estacion_sin_ningun_precio_vigente_desaparece(self):
        self.assertNotIn("FR44260003", self.por_id)

    def test_guarda_la_fecha_de_cada_precio(self):
        e = self.por_id["FR66170002"]
        self.assertEqual(e.actualizado["goa"], datetime(2026, 12, 11, 10, 43, 13))

    def test_la_fecha_es_la_del_zip_pasada_a_hora_local(self):
        # 20:10 UTC en el ZIP = 21:10 en Madrid/Paris en invierno.
        self.assertEqual(self.fecha, "24/12/2026 21:10")

    def test_municipio_con_codigo_postal_y_sin_mayusculas_gritonas(self):
        self.assertEqual(self.por_id["FR66530001"].municipio, "66530 Claira")

    def test_zip_sin_xml_falla(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("otra.txt", "x")
        with self.assertRaises(francia.FuenteError):
            francia._parse_xml(buf.getvalue())


class TestHorarios(unittest.TestCase):
    def setUp(self):
        est, _ = _parse_xml()
        self.por_id = {e.id: e for e in est}

    def test_automata_24_24_siempre_abierta(self):
        h = self.por_id["FR66530001"].horario
        self.assertTrue(h.abierta(datetime(2026, 12, 27, 3, 0)))
        self.assertTrue(h.es_24h())

    def test_dia_ferme_cerrado_pese_a_la_franja_de_relleno(self):
        h = self.por_id["FR66170002"].horario
        self.assertFalse(h.abierta(datetime(2026, 12, 26, 10, 0)))   # sabado
        self.assertTrue(h.abierta(datetime(2026, 12, 24, 10, 0)))    # jueves

    def test_franja_nula_se_ignora(self):
        h = self.por_id["FR66170002"].horario
        self.assertTrue(h.abierta(datetime(2026, 12, 27, 12, 59)))   # domingo
        self.assertFalse(h.abierta(datetime(2026, 12, 27, 13, 0)))
        self.assertEqual(h.descripcion(), "L-V: 06:30-19:30; D: 07:00-13:00")

    def test_sin_horario_declarado_no_es_fiable(self):
        self.assertIsNone(francia.horario_frances(False, None).abierta(AHORA))

    def test_dias_abiertos_sin_horas_no_es_fiable(self):
        dias = [(d, False, []) for d in range(1, 8)]
        h = francia.horario_frances(False, dias)
        self.assertIsNone(h.abierta(AHORA))
        # Antes se describia como "cerrada todos los dias": justo lo contrario.
        self.assertNotIn("cerrada", h.descripcion())

    def test_cerrada_todos_los_dias_no_es_fiable(self):
        dias = [(d, True, [("01.00", "01.00")]) for d in range(1, 8)]
        self.assertIsNone(francia.horario_frances(False, dias).abierta(AHORA))

    def test_23_59_es_fin_de_dia(self):
        dias = [(d, False, [("00.00", "23.59")]) for d in range(1, 8)]
        h = francia.horario_frances(False, dias)
        self.assertTrue(h.abierta(datetime(2026, 12, 24, 23, 59, 30)))
        self.assertTrue(h.es_24h())

    def test_cruce_de_medianoche(self):
        dias = [(d, False, [("18.00", "02.00")]) for d in range(1, 8)]
        h = francia.horario_frances(False, dias)
        self.assertTrue(h.abierta(datetime(2026, 12, 25, 1, 30)))
        self.assertFalse(h.abierta(datetime(2026, 12, 25, 2, 30)))


class TestJSON(unittest.TestCase):
    """El respaldo debe dar lo mismo que el XML para el mismo registro."""

    REG = {
        "id": 66170002, "latitude": "4269200", "longitude": "269100", "cp": "66170",
        "adresse": "157 AVENUE JEAN JAURES", "ville": "Millas",
        "horaires": json.dumps({"@automate-24-24": "", "jour": [
            *[{"@id": str(d), "@ferme": "", "horaire": {"@ouverture": "06.30", "@fermeture": "19.30"}}
              for d in range(1, 6)],
            {"@id": "6", "@ferme": "1", "horaire": {"@ouverture": "01.00", "@fermeture": "01.00"}},
            {"@id": "7", "@ferme": "", "horaire": [{"@ouverture": "07.00", "@fermeture": "13.00"},
                                                   {"@ouverture": "13.00", "@fermeture": "13.00"}]},
        ]}),
        # El export etiqueta como UTC lo que es hora local: se ignora el sufijo.
        "gazole_prix": 2.095, "gazole_maj": "2026-12-11T10:43:13+00:00",
        "sp95_prix": None, "sp95_maj": None,
    }

    def test_mismo_resultado_que_el_xml(self):
        relleno = [{"id": i, "latitude": "4200000", "longitude": "200000", "gazole_prix": 1.9,
                    "gazole_maj": "2026-12-24 08:00:00"} for i in range(1, 1001)]
        crudo = json.dumps([self.REG, *relleno]).encode()
        self.assertTrue(francia._ods_util(crudo))
        with mock.patch.object(francia, "ahora", return_value=AHORA):
            est, fecha = francia._parse_ods(crudo)
        a = next(e for e in est if e.id == "FR66170002")
        b = {e.id: e for e in _parse_xml()[0]}["FR66170002"]
        self.assertEqual(a.precios, b.precios)
        self.assertEqual(a.actualizado, b.actualizado)
        self.assertEqual(a.horario.tramos, b.horario.tramos)
        self.assertEqual(fecha, "24/12/2026 08:00")

    def test_una_lista_corta_no_se_da_por_buena(self):
        self.assertFalse(francia._ods_util(b"[]"))
        self.assertFalse(francia._ods_util(b'{"error": "x"}'))


class TestDescribir(unittest.TestCase):
    def test_agrupa_dias_iguales_y_omite_cerrados(self):
        t = {d: [(390, 1170)] for d in range(5)} | {5: [], 6: [(420, 780)]}
        self.assertEqual(describir(t), "L-V: 06:30-19:30; D: 07:00-13:00")

    def test_toda_la_semana_24h(self):
        self.assertEqual(describir({d: [(0, 1440)] for d in range(7)}), "L-D: 24H")

    def test_franjas_partidas(self):
        t = {d: [(480, 720), (840, 1140)] for d in range(7)}
        self.assertEqual(describir(t), "L-D: 08:00-12:00 y 14:00-19:00")


if __name__ == "__main__":
    unittest.main()


class TestNombresOSM(unittest.TestCase):
    """El rotulo frances sale de OSM: por id oficial y, si no, por cercania."""

    OVERPASS = json.dumps({"elements": [
        {"type": "node", "lat": 42.77664, "lon": 2.91638,
         "tags": {"amenity": "fuel", "brand": "Intermarché", "ref:FR:prix-carburants": "66530001"}},
        {"type": "way", "center": {"lat": 43.0, "lon": 3.0},
         "tags": {"amenity": "fuel", "name": "Garage du Port"}},
        {"type": "node", "lat": 44.0, "lon": 4.0, "tags": {"amenity": "fuel"}},
    ]}).encode()

    def est(self, id_, lat, lon):
        return francia.Estacion(id=id_, rotulo="", direccion="", municipio="", provincia="",
                                lat=lat, lon=lon, horario=None, precios={}, pais="FR")

    def test_compactar(self):
        d = francia.compactar_osm(self.OVERPASS)
        self.assertEqual(d["ref"], {"66530001": "Intermarché"})
        self.assertEqual(len(d["pos"]), 2)  # la que no tiene nombre no entra

    def test_nombrar(self):
        d = francia.compactar_osm(self.OVERPASS)
        por_id = self.est("FR66530001", 10.0, 10.0)        # lejos de todo: gana el id
        cerca = self.est("FR1", 43.0005, 3.0)              # ~56 m
        lejos = self.est("FR2", 43.003, 3.0)               # ~330 m
        r = francia.nombrar([por_id, cerca, lejos], d)
        self.assertEqual([e.rotulo for e in r], ["Intermarché", "Garage du Port", ""])
