"""Capa de datos: cache, antiguedad y orden del ranking."""
import json, os, sys, pathlib, tempfile, unittest
from datetime import datetime, timedelta

os.environ.setdefault("GASOLINERAS_CACHE", tempfile.mkdtemp())
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import urllib.request
from gasolineras import consulta, fuente
from gasolineras.horarios import TZ_PENINSULA, parse as parse_horario

RUBI = (41.4936, 2.0325)
ESCLAT_RUBI = (41.4886, 2.0410)   # ~0,9 km del centro
PALLEJA = (41.4221, 1.9986)       # ~8,4 km del centro
AHORA = datetime(2026, 12, 13, 13, 0, tzinfo=TZ_PENINSULA)


def _respuesta(lista):
    return json.dumps({"ResultadoConsulta": "OK", "Fecha": "13/12/2026 12:50:00",
                       "ListaEESSPrecio": lista}).encode()


def _registro(rotulo, lat, lon, precio):
    return {"IDEESS": rotulo, "Rótulo": rotulo, "Dirección": "x", "Municipio": "Rubi",
            "Provincia": "BARCELONA", "Latitud": str(lat).replace(".", ","),
            "Longitud (WGS84)": str(lon).replace(".", ","), "Horario": "L-D: 24H",
            "Precio Gasolina 95 E5": precio, "IDMunicipio": "1", "IDProvincia": "08"}


class _Resp:
    def __init__(self, b): self.b = b
    def read(self): return self.b
    def __enter__(self): return self
    def __exit__(self, *a): return False


class TestCache(unittest.TestCase):
    """Comprueban el respaldo REST: el XLS del geoportal se deja fallar a
    proposito sirviendo algo que no empieza por la firma OLE2."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        fuente.CACHE_DIR = self.tmp
        self.original = urllib.request.urlopen

    def tearDown(self):
        urllib.request.urlopen = self.original

    def _servir(self, cuerpo):
        """Sirve `cuerpo` al REST y un fichero invalido al geoportal."""
        def responder(req, *a, **k):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            return _Resp(b"no soy un xls" if url.endswith(".xls") else cuerpo)
        urllib.request.urlopen = responder

    def test_una_pagina_de_error_con_http_200_no_machaca_la_cache(self):
        """El IIS del ministerio sirve HTML cuando falla. Si llegara con 200, no
        debe sobrescribir los ultimos datos buenos ni dejar el bot sin precios."""
        self._servir(_respuesta([_registro("BUENA", 41.5, 2.0, "1,500")]))
        est, _ = fuente.cargar()
        self.assertEqual(len(est), 1)

        fuente.CACHE_TTL = 0  # forzar que intente refrescar
        self._servir(b"<!DOCTYPE HTML><HTML><TITLE>Service Unavailable</TITLE></HTML>")
        est2, _ = fuente.cargar()
        self.assertEqual([e.rotulo for e in est2], ["BUENA"])
        guardado = list(self.tmp.glob("*.json"))[0].read_bytes()
        self.assertIn(b"ResultadoConsulta", guardado)

    def test_json_valido_pero_sin_resultado_ok_tampoco_se_cachea(self):
        self._servir(_respuesta([_registro("BUENA", 41.5, 2.0, "1,500")]))
        fuente.cargar()
        fuente.CACHE_TTL = 0
        self._servir(json.dumps({"ResultadoConsulta": "KO"}).encode())
        est, _ = fuente.cargar()
        self.assertEqual([e.rotulo for e in est], ["BUENA"])

    def test_sin_cache_previa_el_fallo_se_propaga(self):
        fuente.CACHE_TTL = 0
        self._servir(b"<HTML>roto</HTML>")
        with self.assertRaises(fuente.FuenteError):
            fuente.cargar()


class TestEdad(unittest.TestCase):
    def test_fecha_ilegible(self):
        for mala in ("", "no es una fecha", "2026-12-13", None):
            self.assertIsNone(fuente.edad(mala))

    def test_fecha_sin_cero_inicial(self):
        # La fuente publica '26/10/2026 7:43:35', con la hora sin rellenar.
        self.assertIsNotNone(fuente.edad("26/10/2026 7:43:35"))

    def test_una_fecha_futura_da_edad_negativa_no_un_error(self):
        futuro = (fuente.ahora() + timedelta(hours=1)).strftime("%d/%m/%Y %H:%M:%S")
        self.assertLess(fuente.edad(futuro), timedelta(0))


def _est(rotulo, punto, precio):
    return fuente.Estacion(id=rotulo, rotulo=rotulo, direccion="x", municipio=rotulo,
                           provincia="BARCELONA", lat=punto[0], lon=punto[1],
                           horario=parse_horario("L-D: 24H"), precios={"g95": precio})


class TestOrden(unittest.TestCase):
    """Lo que motivo estos tests: estando en Rubi, salia primera una de Palleja."""

    def _primera(self, estaciones, penalizar):
        inf = consulta.cerca(estaciones, "13/12/2026 12:50:00", *RUBI, "g95",
                             10.0, 5, True, AHORA, penalizar_desvio=penalizar)
        return inf.resultados[0].estacion.rotulo

    def test_la_mas_barata_y_mas_cercana_va_primera_en_ambos_modos(self):
        est = [_est("esclat", ESCLAT_RUBI, 1.479), _est("palleja", PALLEJA, 1.499)]
        for penalizar in (True, False):
            with self.subTest(penalizar=penalizar):
                self.assertEqual(self._primera(est, penalizar), "esclat")

    def test_con_dos_centimos_de_diferencia_el_desvio_manda_pero_precio_no(self):
        est = [_est("esclat", ESCLAT_RUBI, 1.499), _est("palleja", PALLEJA, 1.479)]
        self.assertEqual(self._primera(est, True), "esclat")
        self.assertEqual(self._primera(est, False), "palleja")

    def test_con_cuatro_centimos_de_diferencia_compensa_el_desvio(self):
        est = [_est("esclat", ESCLAT_RUBI, 1.519), _est("palleja", PALLEJA, 1.479)]
        self.assertEqual(self._primera(est, True), "palleja")

    def test_fuera_del_radio_no_entra_aunque_sea_la_mas_barata(self):
        lejos = (41.2000, 1.7000)  # bastante mas de 10 km
        est = [_est("esclat", ESCLAT_RUBI, 1.600), _est("lejana", lejos, 1.100)]
        self.assertEqual(self._primera(est, True), "esclat")


class _Celda:
    def __init__(self, v): self.value = v


class _Hoja:
    """Imita lo justo de una hoja de xlrd: nrows y row()."""

    def __init__(self, filas):
        self._filas = filas
        self.nrows = len(filas)

    def row(self, i):
        return [_Celda(v) for v in self._filas[i]]


# Cabecera tal como la escribe el geoportal: minusculas y con tildes, distinta
# de la del REST ('Precio Gasoleo A'), de ahi que se normalice.
CABECERA = ["Provincia", "Municipio", "Localidad", "Código postal", "Dirección",
            "Margen", "Longitud", "Latitud", "Toma de datos",
            "Precio gasolina 95 E5", "Precio gasóleo A", "Rótulo", "Horario"]
METADATOS = [["Fecha:", "14/12/2026 00:00"], ["Descripción:", "Archivo de todos los productos"],
             ["Siglas:", "Margen - D: Derecho"]]


def _hoja(*filas):
    return _Hoja([*METADATOS, CABECERA, *filas])


def _fila(muni="RUBÍ", lon="2,031472", lat="41,478528", g95="1,349", goa="1,489",
          rotulo="ESCLATOIL", horario="L-D: 24H"):
    return ["BARCELONA", muni, muni, "08191", "CARRETERA C1413A KM. 9,4", "D",
            lon, lat, "11/12/2026 17:00", g95, goa, rotulo, horario]


class TestHojaGeoportal(unittest.TestCase):
    def test_lee_fecha_y_estaciones_saltando_los_metadatos(self):
        est, fecha = fuente.estaciones_de_hoja(_hoja(_fila()))
        self.assertEqual(fecha, "14/12/2026 00:00")
        self.assertEqual(len(est), 1)
        self.assertEqual(est[0].rotulo, "ESCLATOIL")
        self.assertEqual(est[0].municipio, "RUBÍ")

    def test_mapea_los_precios_pese_a_tildes_y_mayusculas(self):
        est, _ = fuente.estaciones_de_hoja(_hoja(_fila()))
        self.assertAlmostEqual(est[0].precio("g95"), 1.349)
        self.assertAlmostEqual(est[0].precio("goa"), 1.489)
        self.assertIsNone(est[0].precio("glp"))  # columna ausente en esta hoja

    def test_coordenadas_con_coma_decimal(self):
        est, _ = fuente.estaciones_de_hoja(_hoja(_fila()))
        self.assertAlmostEqual(est[0].lat, 41.478528, places=6)
        self.assertAlmostEqual(est[0].lon, 2.031472, places=6)

    def test_descarta_filas_sin_coordenadas(self):
        est, _ = fuente.estaciones_de_hoja(_hoja(_fila(lat="", lon=""), _fila()))
        self.assertEqual(len(est), 1)

    def test_descarta_filas_sin_ningun_precio(self):
        est, _ = fuente.estaciones_de_hoja(_hoja(_fila(g95="", goa="")))
        self.assertEqual(est, [])

    def test_el_horario_se_parsea(self):
        est, _ = fuente.estaciones_de_hoja(_hoja(_fila(horario="L-V: 09:00-14:00 y 16:00-19:00")))
        self.assertTrue(est[0].horario.fiable)
        self.assertIs(est[0].abierta(datetime(2026, 12, 14, 15, 0, tzinfo=TZ_PENINSULA)), False)
        self.assertIs(est[0].abierta(datetime(2026, 12, 14, 17, 0, tzinfo=TZ_PENINSULA)), True)

    def test_sin_cabecera_falla_en_vez_de_devolver_nada(self):
        with self.assertRaises(fuente.FuenteError):
            fuente.estaciones_de_hoja(_Hoja([["algo", "raro"], ["otra", "cosa"]]))

    def test_si_falta_una_columna_obligatoria_falla(self):
        cab = [c for c in CABECERA if c != "Latitud"]
        with self.assertRaises(fuente.FuenteError):
            fuente.estaciones_de_hoja(_Hoja([*METADATOS, cab, _fila()[:len(cab)]]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
