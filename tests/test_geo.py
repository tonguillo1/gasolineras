import sys, pathlib, unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from gasolineras import geo

BCN = (41.3874, 2.1700)
LLEIDA = (41.6176, 0.6200)


class TestGeo(unittest.TestCase):
    def test_haversine_distancia_conocida(self):
        # Barcelona-Lleida en linea recta. Comprobado aparte sobre la
        # esfera: dlon 1,55 grados a lat 41,5 son 129,2 km y dlat 0,23 son
        # 25,6 km, hipotenusa 131,7 km.
        d = geo.haversine(*BCN, *LLEIDA)
        self.assertAlmostEqual(d, 131.6, delta=0.5)

    def test_haversine_mismo_punto(self):
        self.assertEqual(geo.haversine(*BCN, *BCN), 0.0)

    def test_dist_a_segmento_proyeccion_interior(self):
        # Punto justo al norte del punto medio de un segmento este-oeste.
        a, b = (41.0, 1.0), (41.0, 2.0)
        p = (41.09, 1.5)  # ~10 km al norte
        self.assertAlmostEqual(geo.dist_a_segmento(p, a, b), 10, delta=0.5)

    def test_dist_a_segmento_fuera_del_extremo(self):
        # Mas alla del extremo: la distancia es al extremo, no a la recta.
        a, b = (41.0, 1.0), (41.0, 2.0)
        p = (41.0, 3.0)
        d = geo.dist_a_segmento(p, a, b)
        esperado = geo.haversine(41.0, 3.0, 41.0, 2.0)
        self.assertAlmostEqual(d, esperado, delta=1.0)

    def test_dist_a_segmento_degenerado(self):
        a = b = (41.0, 1.0)
        self.assertAlmostEqual(geo.dist_a_segmento((41.09, 1.0), a, b), 10, delta=0.5)

    def test_submuestrear_conserva_extremos(self):
        pts = [(41.0 + i * 0.001, 1.0) for i in range(500)]
        out = geo.submuestrear(pts, paso_km=1.0)
        self.assertEqual(out[0], pts[0])
        self.assertEqual(out[-1], pts[-1])
        self.assertLess(len(out), len(pts))
        # ~55 km de recorrido a paso de 1 km: del orden de 55 vertices.
        self.assertAlmostEqual(len(out), 56, delta=5)

    def test_submuestrear_vacio(self):
        self.assertEqual(geo.submuestrear([]), [])

    def test_submuestrear_un_punto(self):
        self.assertEqual(geo.submuestrear([BCN]), [BCN])


class TestGeocodificar(unittest.TestCase):
    def setUp(self):
        import urllib.error
        self.HTTPError = urllib.error.HTTPError
        self.orig = geo._get
        geo._cache_lugares.clear()
        geo._nominatim_ultima = 0.0
        self.llamadas = []

    def tearDown(self):
        geo._get = self.orig

    def _servir(self, *respuestas):
        def get(url, timeout=60):
            r = respuestas[min(len(self.llamadas), len(respuestas) - 1)]
            self.llamadas.append(url)
            if isinstance(r, int):
                raise self.HTTPError(url, r, "x", {}, None)
            return r
        geo._get = get

    def test_un_629_suelto_se_reintenta(self):
        self._servir(629, [{"lat": "41.49", "lon": "2.03"}])
        self.assertEqual(geo.geocodificar("Rubi"), (41.49, 2.03))
        self.assertEqual(len(self.llamadas), 2)

    def test_limitado_dos_veces_da_un_mensaje_claro(self):
        self._servir(629)
        with self.assertRaises(geo.RutaError) as cm:
            geo.geocodificar("Rubi")
        self.assertIn("prueba en un minuto", str(cm.exception))

    def test_un_lugar_ya_buscado_no_se_vuelve_a_pedir(self):
        self._servir([{"lat": "42.69", "lon": "2.89"}])
        geo.geocodificar("Perpignan")
        geo.geocodificar("  perpignan ")
        self.assertEqual(len(self.llamadas), 1)

    def test_busca_en_espana_francia_y_andorra(self):
        self._servir([{"lat": "42.5", "lon": "1.5"}])
        geo.geocodificar("Andorra la Vella")
        self.assertIn("countrycodes=es%2Cfr%2Cad", self.llamadas[0])

    def test_sin_resultados(self):
        self._servir([])
        with self.assertRaises(geo.RutaError):
            geo.geocodificar("Sitioquenoexiste")


if __name__ == "__main__":
    unittest.main(verbosity=2)
