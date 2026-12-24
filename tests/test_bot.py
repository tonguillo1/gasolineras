"""Formato de las respuestas del bot: avisos, escapado y paises."""
import os, sys, pathlib, tempfile, unittest
from datetime import datetime, timedelta
from unittest import mock

os.environ.setdefault("GASOLINERAS_CACHE", tempfile.mkdtemp())
os.environ.setdefault("TELEGRAM_TOKEN", "")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import bot
from gasolineras import consulta, fuente
from gasolineras.fuente import Estacion, Padron
from gasolineras.horarios import ahora, parse

H24 = parse("L-D: 24H")


def _padron(horas: float, de_cache=False, pais="ES"):
    fecha = (ahora() - timedelta(hours=horas)).strftime("%d/%m/%Y %H:%M")
    return Padron([], fecha, "prueba", de_cache, ahora() if de_cache else None)


def _informe(*estaciones):
    rs = [consulta.Resultado(e, e.precios["goa"], 1.0, None, True) for e in estaciones]
    return consulta._informe(rs, "", "goa", 0)


ES = Estacion("1", "BP", "Calle <x>", "Rubi", "B", 41.5, 2.0, H24, {"goa": 1.5})
FR = Estacion("FR1", "", "Route", "66000 Perpignan", "", 42.7, 2.9, H24, {"goa": 1.8}, "FR",
              {"goa": datetime.now() - timedelta(days=9)})


class TestAvisos(unittest.TestCase):
    def test_datos_recientes_sin_aviso(self):
        self.assertEqual(bot._aviso("ES", _padron(0.5)), "")

    def test_copia_local_reciente_no_alarma(self):
        # El geoportal falla a rachas: una copia de hace 30 min es buena.
        self.assertEqual(bot._aviso("ES", _padron(0.5, de_cache=True)), "")

    def test_copia_local_vieja_alarma(self):
        self.assertIn("🛑", bot._aviso("ES", _padron(30, de_cache=True)))

    def test_fuente_viva_con_datos_viejos_lo_dice_distinto(self):
        a = bot._aviso("FR", _padron(30))
        self.assertIn("⚠️", a)
        self.assertIn("Francia", a)
        self.assertNotIn("🛑", a)

    def test_solo_avisa_de_los_paises_que_salen_en_la_respuesta(self):
        pads = {"ES": _padron(0.2), "FR": _padron(50)}
        texto = bot._responder(_informe(ES), "Rubi", pads)
        self.assertNotIn("Francia", texto)
        texto = bot._responder(_informe(ES, FR), "Frontera", pads)
        self.assertIn("Francia", texto)


class TestFormato(unittest.TestCase):
    def test_el_titulo_del_usuario_se_escapa(self):
        # /ruta <b a Lleida rompia el HTML de Telegram y dejaba el mensaje colgado.
        texto = bot._responder(_informe(ES), "<b → Lleida", {"ES": _padron(0.1)})
        self.assertIn("&lt;b → Lleida", texto)
        self.assertIn("Calle &lt;x&gt;", texto)

    def test_bandera_y_precio_viejo_en_francia(self):
        texto = bot._responder(_informe(ES, FR), "x", {"ES": _padron(0.1), "FR": _padron(0.1)})
        self.assertIn("🇫🇷", texto)
        self.assertIn("🇪🇸", texto)
        self.assertIn("precio de hace 9 dias", texto)

    def test_sin_bandera_si_todo_es_de_espana(self):
        texto = bot._responder(_informe(ES), "x", {"ES": _padron(0.1)})
        self.assertNotIn("🇪🇸", texto)


class TestConfiguracion(unittest.TestCase):
    def test_ids_permitidos(self):
        self.assertEqual(bot._ids_permitidos("1, 2 3"), {1, 2, 3})
        self.assertEqual(bot._ids_permitidos(""), set())

    def test_una_errata_en_los_ids_no_arranca_abierto(self):
        with self.assertRaises(SystemExit):
            bot._ids_permitidos("123,abc")


if __name__ == "__main__":
    unittest.main()
