"""API de Telegram falsa: entrega updates de prueba y guarda lo que el bot envia.

Valida el HTML como lo hace Telegram: solo etiquetas admitidas, y todo '&'
debe ser una entidad (&lt; &gt; &amp; &quot; o numerica).
"""
import json, re, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

USER = {"id": 111, "is_bot": False, "first_name": "Prueba"}
CHAT = {"id": 111, "type": "private"}
ENVIADOS, PENDIENTES = [], []
_id = [100]
ETIQUETAS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "a", "code", "pre",
             "span", "tg-spoiler", "blockquote", "tg-emoji"}


def validar_html(t):
    errores = []
    for m in re.finditer(r"</?([a-zA-Z-]+)", t):
        if m.group(1).lower() not in ETIQUETAS:
            errores.append(f"etiqueta no admitida <{m.group(1)}>")
    sin_tags = re.sub(r"<[^>]*>", "", t)
    for m in re.finditer(r"&[^;\s]{0,10};?", t):
        if not re.fullmatch(r"&(lt|gt|amp|quot|#\d+|#x[0-9a-fA-F]+);", m.group(0)):
            errores.append(f"'&' sin escapar: {m.group(0)!r}")
    if "<" in sin_tags or ">" in sin_tags:
        errores.append("'<' o '>' sin escapar en el texto")
    if len(re.sub(r"<[^>]*>", "", t)) > 4096:
        errores.append("mensaje de mas de 4096 caracteres")
    return errores


def mensaje(**extra):
    _id[0] += 1
    return {"message_id": _id[0], "date": int(time.time()), "chat": CHAT, "from": USER, **extra}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_POST(self):
        metodo = self.path.rsplit("/", 1)[-1]
        n = int(self.headers.get("Content-Length", 0))
        cuerpo = self.rfile.read(n).decode()
        try:
            datos = json.loads(cuerpo) if cuerpo.startswith("{") else {k: v[0] for k, v in parse_qs(cuerpo).items()}
        except ValueError:
            datos = {}
        r = True
        if metodo == "getMe":
            r = {"id": 999, "is_bot": True, "first_name": "gas", "username": "gas_bot",
                 "can_join_groups": False, "can_read_all_group_messages": False, "supports_inline_queries": False}
        elif metodo == "getUpdates":
            r = []
            if PENDIENTES:
                r = [PENDIENTES.pop(0)]
            else:
                time.sleep(0.3)
        elif metodo in ("sendMessage", "editMessageText"):
            texto = datos.get("text", "")
            errs = validar_html(texto) if datos.get("parse_mode") == "HTML" else []
            ENVIADOS.append((metodo, texto, errs))
            if errs:
                self._responder({"ok": False, "error_code": 400,
                                 "description": "Bad Request: can't parse entities: " + "; ".join(errs)}, 400)
                return
            r = mensaje(text=texto)
        elif metodo in ("deleteWebhook", "setMyCommands", "close", "logOut"):
            r = True
        self._responder({"ok": True, "result": r})

    def _responder(self, obj, codigo=200):
        b = json.dumps(obj).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


class _Servidor(ThreadingHTTPServer):
    daemon_threads = True
    def handle_error(self, request, client_address):
        pass  # el bot cierra conexiones de long polling al parar: no es un fallo


def arrancar(puerto=0):
    """Arranca en un puerto libre; devuelve el servidor (srv.server_port)."""
    srv = _Servidor(("127.0.0.1", puerto), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
