"""Que el token no acabe escrito en el log.

httpx registra la URL completa de cada peticion a Telegram, y el token va
dentro de la ruta. Aqui se reproduce la linea tal cual la emitia httpx y se
comprueba que no llega a ningun handler.

Ojo: no vale assertNoLogs/assertLogs, porque ambos REESCRIBEN el nivel del
logger mientras dura el contexto y entonces medirian otra cosa. Se captura
con un handler propio en la raiz.
"""
import sys, pathlib, logging, unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import bot

TOKEN_PEGA = "8000000000:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
LINEA = f"HTTP Request: POST https://api.telegram.org/bot{TOKEN_PEGA}/getUpdates \"HTTP/1.1 200 OK\""


class Captura(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.NOTSET)
        self.vistos: list[str] = []

    def emit(self, record):
        self.vistos.append(record.getMessage())


class TestLoggingSinToken(unittest.TestCase):
    def setUp(self):
        logging.getLogger("httpx").setLevel(logging.NOTSET)   # deshacer entre tests
        bot.configurar_logging()
        self.captura = Captura()
        raiz = logging.getLogger()
        raiz.addHandler(self.captura)
        self.addCleanup(raiz.removeHandler, self.captura)

    def test_el_token_no_llega_al_log(self):
        logging.getLogger("httpx").info(LINEA)
        self.assertEqual(self.captura.vistos, [])
        self.assertNotIn(TOKEN_PEGA, "".join(self.captura.vistos))

    def test_pero_los_fallos_de_httpx_si_se_ven(self):
        logging.getLogger("httpx").warning("se cayo la conexion")
        self.assertEqual(self.captura.vistos, ["se cayo la conexion"])

    def test_el_resto_del_bot_sigue_en_info(self):
        logging.getLogger("gasolineras.bot").info("padron cargado: 11455 estaciones")
        self.assertIn("padron cargado: 11455 estaciones", self.captura.vistos)


if __name__ == "__main__":
    unittest.main()
