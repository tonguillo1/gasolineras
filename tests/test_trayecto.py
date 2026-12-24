"""Trayecto: el indice en rejilla debe dar lo mismo que medir contra todo."""
import math, os, random, sys, pathlib, tempfile, unittest

os.environ.setdefault("GASOLINERAS_CACHE", tempfile.mkdtemp())
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from gasolineras import consulta, geo
from gasolineras.fuente import Estacion
from gasolineras.horarios import parse

H24 = parse("L-D: 24H")


def _estacion(i, lat, lon, precio=1.5):
    return Estacion(str(i), "x", "d", "m", "p", lat, lon, H24, {"goa": precio})


def _fuerza_bruta(estaciones, pts, desvio):
    via = geo.submuestrear(pts)
    segs = list(zip(via, via[1:]))
    return {e.id for e in estaciones
            if min(geo.dist_a_segmento((e.lat, e.lon), a, b) for a, b in segs) <= desvio}


class TestTrayecto(unittest.TestCase):
    def test_igual_que_fuerza_bruta_en_una_ruta_larga_hacia_el_norte(self):
        random.seed(7)
        # Barcelona -> Paris con curvas: 7 grados de latitud de diferencia.
        pts = [(41.39 + t * 7.46 + 0.05 * math.sin(k / 30), 2.17 + 0.3 * math.sin(k / 200))
               for k in range(2000) for t in [k / 1999]]
        est = [_estacion(i, random.uniform(41, 49.5), random.uniform(1.0, 3.5)) for i in range(6000)]
        inf = consulta.trayecto(est, "", pts, "goa", 3.0, 10**6)
        self.assertEqual({r.estacion.id for r in inf.resultados}, _fuerza_bruta(est, pts, 3.0))
        self.assertGreater(len(inf.resultados), 50)

    def test_estacion_al_norte_justo_dentro_del_margen(self):
        # Lo que fallaba antes: el margen de longitud se calculaba con la
        # latitud de salida (41) y se quedaba corto a 49 grados.
        pts = [(41.0, 2.0), (49.0, 2.0)]
        km_por_grado_lon = geo.KM_POR_GRADO * math.cos(math.radians(49.0))
        e = _estacion("norte", 49.0 - 0.001, 2.0 + 2.9 / km_por_grado_lon)
        inf = consulta.trayecto([e], "", pts, "goa", 3.0)
        self.assertEqual([r.estacion.id for r in inf.resultados], ["norte"])

    def test_ordena_por_precio_y_da_el_km_del_trayecto(self):
        pts = [(41.0, 2.0), (41.5, 2.0)]
        est = [_estacion("cara", 41.1, 2.01, 1.6), _estacion("barata", 41.4, 2.01, 1.4)]
        inf = consulta.trayecto(est, "", pts, "goa", 3.0)
        self.assertEqual([r.estacion.id for r in inf.resultados], ["barata", "cara"])
        self.assertAlmostEqual(inf.resultados[0].km_desde_origen, 44.5, delta=1.5)
        self.assertEqual(inf.paises, frozenset({"ES"}))

    def test_ruta_de_un_solo_punto(self):
        self.assertEqual(consulta.trayecto([_estacion(1, 41, 2)], "", [(41, 2)], "goa").resultados, [])


if __name__ == "__main__":
    unittest.main()
