"""Capa de datos: cache, antiguedad y orden del ranking."""
import json, os, sys, pathlib, tempfile, time, unittest
from datetime import datetime, timedelta

os.environ.setdefault("GASOLINERAS_CACHE", tempfile.mkdtemp())
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import urllib.error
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


class TestPrioridadDeFuentes(unittest.TestCase):
    """Lo que motivo esto: con el REST muerto y una copia suya de hace dos
    semanas en disco, el bot la servia como si fueran los precios de hoy."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        fuente.CACHE_DIR = self.tmp
        fuente.CACHE_TTL = 1800
        fuente.ESPERAS_REINTENTO = ()   # sin esperas reales en los tests
        self.original_urlopen = urllib.request.urlopen
        self.original_fuentes = fuente.FUENTES
        self.servido = {}
        urllib.request.urlopen = self._responder
        fuente.FUENTES = (self._fuente("principal", "a.bin", "https://a.test/a.bin"),
                          self._fuente("respaldo", "b.bin", "https://b.test/b.bin"))

    def tearDown(self):
        urllib.request.urlopen = self.original_urlopen
        fuente.FUENTES = self.original_fuentes

    def _responder(self, req, *a, **k):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url not in self.servido:
            raise OSError(f"503 simulado para {url}")
        return _Resp(self.servido[url])

    @staticmethod
    def _fuente(nombre, clave, url):
        def parse(crudo):
            d = json.loads(crudo.decode())
            est = [fuente.Estacion(id=str(i), rotulo=d["rotulo"], direccion="x", municipio="x",
                                   provincia="x", lat=41.5, lon=2.0,
                                   horario=parse_horario("L-D: 24H"), precios={"g95": d["precio"]})
                   for i in range(d["n"])]
            return est, d["fecha"]
        return fuente.Fuente(nombre, clave, url, lambda b: b.startswith(b"{"), parse)

    @staticmethod
    def _cuerpo(rotulo, fecha, n=2, precio=1.5):
        return json.dumps({"rotulo": rotulo, "fecha": fecha, "n": n, "precio": precio}).encode()

    def _poner_cache(self, clave, cuerpo, hace_horas):
        f = self.tmp / clave
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(cuerpo)
        viejo = time.time() - hace_horas * 3600
        os.utime(f, (viejo, viejo))

    # --- fase 2: descarga

    def test_usa_la_fuente_principal_cuando_responde(self):
        self.servido["https://a.test/a.bin"] = self._cuerpo("PRINCIPAL", "15/12/2026 01:00")
        p = fuente.cargar_padron()
        self.assertEqual(p.origen, "principal")
        self.assertFalse(p.de_cache)

    def test_pasa_al_respaldo_si_la_principal_falla(self):
        self.servido["https://b.test/b.bin"] = self._cuerpo("RESPALDO", "15/12/2026 01:00")
        p = fuente.cargar_padron()
        self.assertEqual(p.origen, "respaldo")
        self.assertFalse(p.de_cache)
        self.assertTrue(any("principal" in i for i in p.incidencias))

    def test_una_copia_vieja_del_respaldo_no_impide_descargar_la_principal(self):
        """El fallo que habia: la copia rancia ganaba antes de intentar nada."""
        self._poner_cache("b.bin", self._cuerpo("VIEJO", "02/12/2026 00:00"), hace_horas=13 * 24)
        self.servido["https://a.test/a.bin"] = self._cuerpo("PRINCIPAL", "15/12/2026 01:00")
        p = fuente.cargar_padron()
        self.assertEqual(p.origen, "principal")
        self.assertEqual(p.estaciones[0].rotulo, "PRINCIPAL")
        self.assertFalse(p.de_cache)

    # --- fase 1: copia aun fresca

    def test_una_copia_fresca_evita_volver_a_descargar(self):
        self._poner_cache("a.bin", self._cuerpo("DE_CACHE", "15/12/2026 00:30"), hace_horas=0.1)
        p = fuente.cargar_padron()  # no hay nada servido: si descargase, fallaria
        self.assertEqual(p.estaciones[0].rotulo, "DE_CACHE")
        self.assertFalse(p.de_cache)  # fresca no es lo mismo que de emergencia

    # --- fase 3: ultimo recurso

    def test_si_todo_falla_sirve_la_copia_mas_reciente_y_lo_marca(self):
        self._poner_cache("a.bin", self._cuerpo("VIEJA_A", "01/12/2026 00:00"), hace_horas=20 * 24)
        self._poner_cache("b.bin", self._cuerpo("MENOS_VIEJA_B", "02/12/2026 00:00"), hace_horas=13 * 24)
        p = fuente.cargar_padron()
        self.assertTrue(p.de_cache)
        self.assertEqual(p.estaciones[0].rotulo, "MENOS_VIEJA_B")
        self.assertIsNotNone(p.copia_de)
        self.assertIn("COPIA LOCAL", p.resumen())

    def test_sin_fuentes_ni_copias_falla_con_el_motivo(self):
        with self.assertRaises(fuente.FuenteError) as cm:
            fuente.cargar_padron()
        self.assertIn("principal", str(cm.exception))
        self.assertIn("respaldo", str(cm.exception))

    # --- validacion

    def test_una_respuesta_invalida_no_se_guarda_en_cache(self):
        self.servido["https://a.test/a.bin"] = b"<html>Service Unavailable</html>"
        self.servido["https://b.test/b.bin"] = self._cuerpo("RESPALDO", "15/12/2026 01:00")
        p = fuente.cargar_padron()
        self.assertEqual(p.origen, "respaldo")
        self.assertFalse((self.tmp / "a.bin").exists())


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


class TestReintentos(unittest.TestCase):
    """El geoportal da 503 a rachas: un 503 suelto no debe tirar el refresco."""

    def setUp(self):
        self.original = urllib.request.urlopen
        self.esperas = fuente.ESPERAS_REINTENTO
        fuente.ESPERAS_REINTENTO = (0, 0)
        self.llamadas = 0

    def tearDown(self):
        urllib.request.urlopen = self.original
        fuente.ESPERAS_REINTENTO = self.esperas

    def _servir(self, codigos):
        import urllib.error
        def urlopen(req, *a, **k):
            codigo = codigos[min(self.llamadas, len(codigos) - 1)]
            self.llamadas += 1
            if codigo != 200:
                raise urllib.error.HTTPError(req.full_url, codigo, "x", {}, None)
            return _Resp(b"datos")
        urllib.request.urlopen = urlopen

    def test_un_503_y_luego_200_vale(self):
        self._servir([503, 200])
        self.assertEqual(fuente._descargar("https://a.test/x", lambda b: True), b"datos")
        self.assertEqual(self.llamadas, 2)

    def test_503_persistente_falla_tras_tres_intentos(self):
        self._servir([503])
        with self.assertRaises(urllib.error.HTTPError):
            fuente._descargar("https://a.test/x", lambda b: True)
        self.assertEqual(self.llamadas, 3)

    def test_un_404_no_se_reintenta(self):
        self._servir([404])
        with self.assertRaises(urllib.error.HTTPError):
            fuente._descargar("https://a.test/x", lambda b: True)
        self.assertEqual(self.llamadas, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
