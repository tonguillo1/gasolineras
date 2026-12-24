"""De extremo a extremo: el bot REAL (bot.construir) contra una API de Telegram
falsa local, sin red. Lo que comprueba salio de fallos de verdad:

  - la ubicacion en tiempo real llega despues como mensajes EDITADOS, con
    update.message = None: el bot reventaba;
  - con un pais cargado y el otro aun no, una consulta en Rubi respondia
    "no hay ninguna estacion";
  - un usuario no autorizado no recibia nada y no quedaba rastro;
  - el HTML de la respuesta tiene que pasar el parser de Telegram.
"""
import asyncio, os, sys, pathlib, tempfile, time, unittest
from datetime import timedelta

os.environ.setdefault("GASOLINERAS_CACHE", tempfile.mkdtemp())
os.environ["TELEGRAM_TOKEN"] = ""
for v in ("NO_PROXY", "no_proxy"):
    os.environ[v] = "127.0.0.1,localhost"
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import falso_telegram as ft
import bot
from gasolineras import fuente, geo
from gasolineras.fuente import Estacion, Padron
from gasolineras.horarios import ahora, parse

H24 = parse("L-D: 24H")
RUBI = {"latitude": 41.4936, "longitude": 2.0325}


def _padron(estaciones, retraso=0.0):
    def cargar():
        time.sleep(retraso)
        return Padron(estaciones, ahora().strftime("%d/%m/%Y %H:%M"), "prueba", False, None)
    return cargar


ES = [Estacion("1", "ESCLAT", "Ctra C-1413a & km 9,4", "RUBI", "BARCELONA", 41.4886, 2.0410, H24, {"goa": 1.489}),
      Estacion("2", "PANDORA", "N-II km 597", "PALLEJA", "BARCELONA", 41.4221, 1.9986, H24, {"goa": 1.398})]
FR = [Estacion("FR1", "", "Route d'Espagne", "66000 Perpignan", "", 42.678, 2.890, H24, {"goa": 1.87}, "FR")]


class TestExtremoAExtremo(unittest.TestCase):
    def setUp(self):
        ft.ENVIADOS.clear(); ft.PENDIENTES.clear()
        self.srv = ft.arrancar()
        self.url = f"http://127.0.0.1:{self.srv.server_port}/bot"
        bot._padrones, bot._todas, bot._primera_ronda = {}, [], None
        bot._carga = asyncio.Lock()
        self.cargadores, self.permitidos = dict(bot.CARGADORES), set(bot.PERMITIDOS)
        # Espana tarda mas que Francia, como en la realidad.
        bot.CARGADORES.update(ES=_padron(ES, 1.5), FR=_padron(FR, 0.1))
        self.u = 0

    def tearDown(self):
        bot.CARGADORES.clear(); bot.CARGADORES.update(self.cargadores)
        bot.PERMITIDOS.clear(); bot.PERMITIDOS.update(self.permitidos)
        self.srv.shutdown(); self.srv.server_close()

    def _update(self, **k):
        self.u += 1
        ft.PENDIENTES.append({"update_id": self.u, **k})

    def _ejecutar(self, esperar_respuestas, tope=20):
        async def main():
            app = bot.construir("123:FALSO", base_url=self.url)
            async with app:
                await bot.post_init(app)
                await app.start()
                await app.updater.start_polling(poll_interval=0.05)
                t0 = time.time()
                while time.time() - t0 < tope:
                    await asyncio.sleep(0.1)
                    if not ft.PENDIENTES and len(ft.ENVIADOS) >= esperar_respuestas:
                        break
                await asyncio.sleep(0.5)   # por si llega algo de mas
                await app.updater.stop(); await app.stop()
                await bot.post_shutdown(app)
        asyncio.run(main())
        return ft.ENVIADOS

    def test_ubicacion_recien_arrancado_espera_a_todos_los_paises(self):
        self._update(message=ft.mensaje(location=RUBI))
        enviados = self._ejecutar(2)
        self.assertEqual([m for m, _, _ in enviados], ["sendMessage", "editMessageText"])
        final = enviados[-1]
        self.assertEqual(final[2], [], f"Telegram rechazaria el HTML: {final[2]}")
        self.assertIn("PANDORA", final[1])
        self.assertNotIn("No hay ninguna estacion", final[1])

    def test_ubicacion_en_tiempo_real_no_revienta_ni_spamea(self):
        m = ft.mensaje(location={**RUBI, "live_period": 900})
        self._update(message=m)
        for _ in range(3):
            self._update(edited_message={**m, "edit_date": int(time.time()), "location": {**RUBI, "live_period": 900}})
        enviados = self._ejecutar(2)
        # Una respuesta (aviso + resultado) al envio inicial, nada por las ediciones.
        self.assertEqual([m for m, _, _ in enviados], ["sendMessage", "editMessageText"])
        self.assertIn("PANDORA", enviados[-1][1])

    def test_comando_editado_no_revienta(self):
        m = ft.mensaje(text="/ajustes", entities=[{"type": "bot_command", "offset": 0, "length": 8}])
        self._update(edited_message={**m, "edit_date": int(time.time())})
        enviados = self._ejecutar(1)
        self.assertTrue(enviados and "Producto" in enviados[0][1])

    def test_no_autorizado_recibe_su_id(self):
        bot.PERMITIDOS.clear(); bot.PERMITIDOS.add(424242)
        self._update(message=ft.mensaje(location=RUBI))
        enviados = self._ejecutar(1)
        self.assertEqual(len(enviados), 1)
        self.assertIn(str(ft.USER["id"]), enviados[0][1])

    def test_si_un_pais_no_carga_se_dice(self):
        def falla():
            raise fuente.FuenteError("503")
        bot.CARGADORES.update(ES=falla)
        self._update(message=ft.mensaje(location=RUBI))
        enviados = self._ejecutar(2)
        self.assertIn("Espana: todavia sin datos", enviados[-1][1])

    def test_ruta_con_frontera(self):
        lugares = {"rubi": (41.4936, 2.0325), "perpignan": (42.6986, 2.8956)}
        orig_geo, orig_ruta = geo.geocodificar, geo.ruta
        geo.geocodificar = lambda t, *a: lugares[t.lower()]
        geo.ruta = lambda o, d: ([o, (41.9, 2.7), d], 190.0)
        try:
            self._update(message=ft.mensaje(text="/ruta Rubi a Perpignan",
                                            entities=[{"type": "bot_command", "offset": 0, "length": 5}]))
            enviados = self._ejecutar(2)
        finally:
            geo.geocodificar, geo.ruta = orig_geo, orig_ruta
        final = enviados[-1]
        self.assertEqual(final[2], [])
        self.assertIn("🇫🇷", final[1])
        self.assertIn("🇪🇸", final[1])


if __name__ == "__main__":
    unittest.main()
