#!/usr/bin/env python3
"""Bot de Telegram: gasolineras mas baratas por zona o por trayecto.

Arranque:
    export TELEGRAM_TOKEN=...            # el que da @BotFather
    export GASOLINERAS_ALLOWED_IDS=123   # opcional, limita quien puede usarlo
    python3 bot.py
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import sys
from pathlib import Path

from datetime import timedelta

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from gasolineras import consulta, francia, fuente, geo
from gasolineras.horarios import ahora

log = logging.getLogger("gasolineras.bot")

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")


def _ids_permitidos(valor: str) -> set[int]:
    try:
        return {int(x) for x in valor.replace(",", " ").split()}
    except ValueError:
        # Mejor no arrancar que arrancar abierto a todo el mundo por una errata.
        raise SystemExit(f"GASOLINERAS_ALLOWED_IDS debe ser una lista de ids numericos, no {valor!r}") from None


PERMITIDOS = _ids_permitidos(os.environ.get("GASOLINERAS_ALLOWED_IDS", ""))
PREFS = fuente.CACHE_DIR / "prefs.json"
MEM_TTL = 1800  # cada cuanto se relee la fuente; el geoportal publica cada hora

# Que paises se cargan. Cada uno es un padron independiente: si Francia no
# responde, Espana sigue funcionando y al reves.
CARGADORES = {"ES": fuente.cargar_padron, "FR": francia.cargar_padron}
NOMBRE_PAIS = {"ES": "Espana", "FR": "Francia"}
BANDERA = {"ES": "🇪🇸", "FR": "🇫🇷"}
PAISES = [c.strip().upper() for c in os.environ.get("GASOLINERAS_PAISES", "es,fr").split(",") if c.strip()]
if not PAISES or set(PAISES) - CARGADORES.keys():
    raise SystemExit(f"GASOLINERAS_PAISES admite {sorted(CARGADORES)}; tiene {PAISES}")

DEFECTOS = {"producto": "goa", "radio": 10.0, "solo_abiertas": True, "orden": "coste"}

# A partir de cuanto se avisa de que los precios de un pais no son recientes.
# Espana publica cada hora y Francia cada 10 min: dos horas sin nada nuevo ya
# es senal de que la fuente esta caida o se ha atascado.
AVISAR_DESDE = timedelta(hours=2)
# Precio de una estacion concreta sin actualizar desde hace estos dias.
DIAS_PRECIO_VIEJO = 4

# ------------------------------------------------------------------ datos

_padrones: dict[str, fuente.Padron] = {}
_todas: list[fuente.Estacion] = []
_carga = asyncio.Lock()   # una sola ronda de descargas a la vez
_primera_ronda: asyncio.Event | None = None   # se crea dentro del event loop
ESPERA_PRIMERA_CARGA = 90  # s que una consulta espera a que haya algun pais


def _evento() -> asyncio.Event:
    """Se activa al acabar la primera ronda de TODOS los paises.

    No al llegar el primero: Francia baja en 2 s y Espana en 5-10, y una
    consulta en Rubi atendida con solo Francia cargada respondia "no hay
    ninguna estacion" (visto en la prueba de extremo a extremo)."""
    global _primera_ronda
    if _primera_ronda is None:
        _primera_ronda = asyncio.Event()
    return _primera_ronda


async def _cargar_pais(pais: str) -> None:
    """Carga un pais en un hilo y lo publica en cuanto esta, sin esperar a los demas."""
    global _padrones, _todas
    try:
        p = await asyncio.to_thread(CARGADORES[pais])
    except Exception as exc:
        log.error("%s: sin datos (%s); conservo los anteriores si los hay", pais, exc)
        return
    # Se sustituye el diccionario entero: una consulta en curso sigue con el viejo.
    nuevos = {**_padrones, pais: p}
    _padrones = nuevos
    _todas = [e for q in nuevos.values() for e in q.estaciones]
    log.info("%s: %s", pais, p.resumen())
    if p.de_cache:
        log.warning("%s: NINGUNA fuente respondio, se sirve una copia local", pais)


async def _recargar() -> None:
    """Descarga los padrones de todos los paises EN PARALELO.

    En paralelo y publicando cada uno al terminar: si las fuentes de un pais
    tardan (cortafuegos que descarta paquetes = timeouts largos), el otro ya
    esta disponible. Antes se cargaban en serie y el bot no atendia a nadie
    hasta acabar.
    """
    async with _carga:
        try:
            await asyncio.gather(*(_cargar_pais(c) for c in PAISES))
        finally:
            _evento().set()


async def padrones() -> dict[str, fuente.Padron]:
    """Padrones en memoria. Si la primera carga no ha acabado, la espera (con tope)."""
    if not _evento().is_set():
        if not _carga.locked():
            asyncio.create_task(_recargar())
        try:
            await asyncio.wait_for(_evento().wait(), ESPERA_PRIMERA_CARGA)
        except asyncio.TimeoutError:
            pass
    if not _padrones:
        raise fuente.FuenteError("todavia no tengo precios: las fuentes no responden. Prueba /diag en un rato")
    return _padrones


async def _refrescador() -> None:
    """Carga al arrancar y relee cada MEM_TTL sin que ninguna consulta espere."""
    while True:
        try:
            await _recargar()
        except Exception:
            log.exception("fallo la carga de precios; sigo con los datos anteriores")
        await asyncio.sleep(MEM_TTL)


async def post_init(app: Application) -> None:
    """Arranca la carga en segundo plano y NO la espera.

    Antes se esperaba aqui a tener los precios, y hasta entonces el bot no
    recogia mensajes: con un pais inalcanzable eso eran minutos de silencio.
    Ahora atiende desde el primer segundo y quien pregunte antes de que haya
    datos espera a la primera carga (con aviso).
    """
    app.bot_data["refrescador"] = asyncio.create_task(_refrescador())


async def post_shutdown(app: Application) -> None:
    tarea = app.bot_data.get("refrescador")
    if tarea:
        tarea.cancel()


# ------------------------------------------------------- preferencias

def _leer_prefs() -> dict:
    try:
        return json.loads(PREFS.read_text())
    except (OSError, ValueError):
        return {}


def _prefs(uid: int) -> dict:
    return {**DEFECTOS, **_leer_prefs().get(str(uid), {})}


def _guardar_pref(uid: int, clave: str, valor) -> None:
    todo = _leer_prefs()
    todo.setdefault(str(uid), {})[clave] = valor
    PREFS.parent.mkdir(parents=True, exist_ok=True)
    tmp = PREFS.with_suffix(".tmp")
    tmp.write_text(json.dumps(todo, indent=1))
    tmp.replace(PREFS)  # escritura atomica: no deja el fichero a medias


def autorizado(update: Update) -> bool:
    return not PERMITIDOS or bool(update.effective_user and update.effective_user.id in PERMITIDOS)


async def _rechazar(update: Update) -> None:
    """Antes se ignoraba en silencio: con una errata en el id el dueno del bot
    no recibia respuesta y no habia nada en el log que lo explicara."""
    u = update.effective_user
    log.warning("mensaje de un usuario no autorizado: id=%s", u.id if u else "?")
    if update.effective_message and u:
        await update.effective_message.reply_text(
            f"No estas autorizado a usar este bot. Tu id de Telegram es {u.id}; "
            f"si eres el dueno, anadelo a GASOLINERAS_ALLOWED_IDS y reinicia."
        )


# ---------------------------------------------------------------- formato

def _linea(inf: consulta.Informe, r: consulta.Resultado, trayecto: bool) -> str:
    e = r.estacion
    # El flujo frances no publica la marca: decirlo, no que la estacion no tenga.
    rotulo = html.escape(e.rotulo or ("marca no publicada" if e.pais == "FR" else "sin rotulo"), quote=False)
    if len(inf.paises) > 1 or e.pais != "ES":
        rotulo = f"{BANDERA.get(e.pais, e.pais)} {rotulo}"
    donde = html.escape(f"{e.direccion}, {e.municipio}", quote=False)
    if trayecto:
        sitio = f"km {r.km_desde_origen:.0f} · desvio {r.distancia_km:.1f} km"
    else:
        sitio = f"a {r.distancia_km:.1f} km"
    ahorro = inf.ahorro_vs_media(r)
    extra = (f" · ahorras {ahorro:.2f} € / {consulta.LITROS_REPOSTAJE:.0f} L"
             if ahorro and ahorro > 0.5 else "")
    horario = html.escape(e.horario.descripcion(), quote=False)
    # Francia da fecha por precio: avisar si la estacion lleva dias sin tocarlo.
    cuando = e.actualizado.get(inf.producto)
    viejo = ""
    if cuando is not None:
        dias = (ahora().replace(tzinfo=None) - cuando).days
        if dias >= DIAS_PRECIO_VIEJO:
            viejo = f" · ⚠️ precio de hace {dias} dias"
    return (
        f"{r.icono} <b>{r.precio:.3f} €/L</b> — {rotulo}\n"
        f"   {sitio}{extra}{viejo}\n"
        f"   <a href=\"{html.escape(e.maps_url, quote=True)}\">{donde}</a>\n"
        f"   <i>{horario}</i>"
    )


def _aviso(pais: str, p: fuente.Padron) -> str:
    """Una linea, solo si los precios de ese pais no son de ahora.

    Dos casos distintos y se dicen distinto: que no se haya podido descargar
    (copia local) o que la fuente responda pero publique datos viejos.
    """
    nombre = NOMBRE_PAIS.get(pais, pais)
    e = p.edad
    reciente = e is not None and e < AVISAR_DESDE
    # Una copia local de hace media hora es tan buena como la descarga: el
    # geoportal falla a rachas y no hay que alarmar por eso (se ve en /diag).
    if p.de_cache and not reciente:
        cuando = p.copia_de.strftime("%d/%m/%Y %H:%M") if p.copia_de else "fecha desconocida"
        return (f"🛑 <b>{nombre}: no consigo datos nuevos.</b> La fuente no responde y "
                f"esto es una copia guardada el {cuando} (<code>/diag</code>).")
    if e is None or reciente:
        return ""
    horas = e.total_seconds() / 3600
    cuanto = f"{horas:.0f} h" if horas < 48 else f"{horas / 24:.0f} dias"
    return (f"⚠️ <b>{nombre}: precios de hace {cuanto}.</b> La fuente responde pero "
            f"no publica nada mas reciente.")


def _cabecera(inf: consulta.Informe, titulo: str, pads: dict[str, fuente.Padron]) -> str:
    nombre = fuente.PRODUCTOS[inf.producto][1]
    titulo = html.escape(titulo, quote=False)
    # Solo cuentan los paises de los que salen resultados: una consulta en
    # Rubi no tiene por que avisar de que los datos de Francia son viejos.
    relevantes = sorted(inf.paises) or sorted(pads)
    avisos = [a for c in relevantes if c in pads and (a := _aviso(c, pads[c]))]
    # Un pais sin cargar puede ser justo el de la consulta: que no parezca
    # que alli no hay gasolineras.
    avisos += [f"🛑 <b>{NOMBRE_PAIS.get(c, c)}: todavia sin datos.</b> Sus fuentes no han "
               f"respondido; estos resultados no la incluyen (<code>/diag</code>)."
               for c in PAISES if c not in pads]
    pie = " · ".join(
        f"{BANDERA.get(c, c)} {html.escape(pads[c].fecha, quote=False)}" if len(relevantes) > 1
        else html.escape(pads[c].fecha, quote=False)
        for c in relevantes if c in pads
    )
    previo = "\n".join(avisos) + "\n\n" if avisos else ""
    if inf.media is None:
        return f"{previo}<b>{titulo}</b>\nNo hay ninguna estacion con {nombre} en ese ambito."
    cerradas = f" · {inf.n_descartadas_cerradas} cerradas ahora" if inf.n_descartadas_cerradas else ""
    return (
        f"{previo}"
        f"<b>{titulo}</b>\n"
        f"{nombre} · {inf.n_consideradas} estaciones{cerradas}\n"
        f"media {inf.media:.3f} · rango {inf.minimo:.3f}–{inf.maximo:.3f} €/L\n"
        f"<i>datos oficiales de: {pie}</i>"
    )


def _responder(inf: consulta.Informe, titulo: str, pads: dict[str, fuente.Padron],
               trayecto: bool = False) -> str:
    partes = [_cabecera(inf, titulo, pads)]
    partes += [_linea(inf, r, trayecto) for r in inf.resultados]
    if any(r.abierta is None for r in inf.resultados):
        partes.append("⚪ = horario no declarado o incompleto en origen; no puedo confirmar que este abierta.")
    if inf.resultados and inf.minimo is not None and inf.resultados[0].precio > inf.minimo + 1e-9:
        partes.append(
            f"ℹ️ La mas barata del ambito esta a {inf.minimo:.3f} €/L, pero queda mas lejos y el "
            f"desvio se come la diferencia. Con <code>/orden precio</code> ordeno solo por precio."
        )
    return "\n\n".join(partes)


async def _mostrar(aviso, texto: str) -> None:
    """Sustituye el "Mirando precios…" por la respuesta.

    Si Telegram rechaza el HTML (un caracter raro en una direccion, por
    ejemplo), se manda en texto plano en vez de dejar el mensaje de espera
    colgado para siempre.
    """
    try:
        await aviso.edit_text(texto, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    except BadRequest as exc:
        log.error("Telegram rechazo la respuesta en HTML (%s); la mando en texto plano", exc)
        plano = html.unescape(re.sub(r"<[^>]+>", "", texto))
        await aviso.edit_text(plano[:4096], disable_web_page_preview=True)


# --------------------------------------------------------------- comandos

FUENTES_TXT = ", ".join(
    {"ES": "Ministerio para la Transicion Ecologica (Espana)",
     "FR": "prix-carburants.gouv.fr (Francia)"}[c] for c in PAISES)

AYUDA = """<b>Gasolineras baratas</b>

📍 <b>Mandame tu ubicacion</b> (clip → Ubicacion) y te doy las mas baratas alrededor.

/ruta Barcelona a Lleida — las mas baratas a lo largo del trayecto
/producto goa — que carburante miro: {prods}
   (en Francia la 95 habitual es la E10: <code>/producto e10</code>)
/radio 15 — radio de busqueda en km
/abiertas — alternar si descarto las cerradas
/orden precio — ordenar solo por precio, sin descontar el desvio
/diag — de donde salen los datos y de cuando son
/ajustes — ver como lo tienes

El ranking de cercania descuenta lo que cuesta el desvio (ida y vuelta a {consumo} L/100 km), asi que no te manda 12 km por dos centimos. En trayecto no se descuenta: el camino ya lo haces.

Datos oficiales: {fuentes}. El bot los relee cada 30 min; cada fuente publica a su ritmo (<code>/diag</code>)."""


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not autorizado(update):
        return await _rechazar(update)
    await update.effective_message.reply_text(
        AYUDA.format(prods=", ".join(fuente.PRODUCTOS), consumo=consulta.CONSUMO_L_100KM,
                     fuentes=FUENTES_TXT),
        parse_mode=ParseMode.HTML,
    )


async def cmd_ajustes(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not autorizado(update):
        return await _rechazar(update)
    p = _prefs(update.effective_user.id)
    await update.effective_message.reply_text(
        f"Producto: {fuente.PRODUCTOS[p['producto']][1]} ({p['producto']})\n"
        f"Radio: {p['radio']:.0f} km\n"
        f"Descartar cerradas: {'si' if p['solo_abiertas'] else 'no'}\n"
        f"Orden: {p['orden']}\n"
        f"Hora peninsular ahora: {ahora():%H:%M}"
    )


async def cmd_producto(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not autorizado(update):
        return await _rechazar(update)
    arg = (ctx.args[0].lower() if ctx.args else "")
    if arg not in fuente.PRODUCTOS:
        await update.effective_message.reply_text("Uso: /producto " + " | ".join(fuente.PRODUCTOS))
        return
    _guardar_pref(update.effective_user.id, "producto", arg)
    await update.effective_message.reply_text(f"Vale, busco {fuente.PRODUCTOS[arg][1]}.")


async def cmd_radio(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not autorizado(update):
        return await _rechazar(update)
    try:
        km = float(ctx.args[0].replace(",", "."))
        if not 0.5 <= km <= 100:
            raise ValueError
    except (IndexError, ValueError):
        await update.effective_message.reply_text("Uso: /radio 15   (entre 0,5 y 100 km)")
        return
    _guardar_pref(update.effective_user.id, "radio", km)
    await update.effective_message.reply_text(f"Radio de busqueda: {km:.0f} km.")


async def cmd_abiertas(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not autorizado(update):
        return await _rechazar(update)
    uid = update.effective_user.id
    nuevo = not _prefs(uid)["solo_abiertas"]
    _guardar_pref(uid, "solo_abiertas", nuevo)
    await update.effective_message.reply_text(
        "Descarto las que estan cerradas ahora." if nuevo else "Te enseno tambien las cerradas."
    )


async def cmd_orden(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not autorizado(update):
        return await _rechazar(update)
    arg = (ctx.args[0].lower() if ctx.args else "")
    if arg not in ("precio", "coste"):
        p = _prefs(update.effective_user.id)
        await update.effective_message.reply_text(
            f"Ahora mismo: {p['orden']}.\n"
            "/orden precio — las mas baratas, me da igual lo lejos que esten\n"
            "/orden coste — descuenta lo que cuesta el desvio (por defecto)"
        )
        return
    _guardar_pref(update.effective_user.id, "orden", arg)
    await update.effective_message.reply_text(
        "Ordeno solo por precio." if arg == "precio"
        else "Ordeno descontando el coste del desvio."
    )


async def cmd_diag(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """De donde salen los datos y de cuando son. Para mirarlo sin entrar al servidor."""
    if not autorizado(update):
        return await _rechazar(update)
    try:
        pads = await padrones()
    except fuente.FuenteError as exc:
        await update.effective_message.reply_text(f"🛑 Sin datos de precios: {exc}")
        return
    bloques = []
    for c in PAISES:
        pad = pads.get(c)
        if pad is None:
            bloques.append(f"{BANDERA.get(c, c)} <b>{NOMBRE_PAIS.get(c, c)}</b>: 🛑 sin datos")
            continue
        lineas = [f"{BANDERA.get(c, c)} <b>{NOMBRE_PAIS.get(c, c)}</b>",
                  f"Origen: {html.escape(pad.origen, quote=False)}",
                  f"Publicados: {html.escape(pad.fecha, quote=False)}"]
        e = pad.edad
        if e is not None:
            lineas.append(f"Antiguedad: {e.total_seconds() / 3600:.1f} h")
        lineas.append(f"Estaciones: {len(pad.estaciones)}")
        if pad.de_cache:
            cuando = pad.copia_de.strftime("%d/%m/%Y %H:%M") if pad.copia_de else "?"
            lineas.append(f"🛑 Copia local del {cuando}: ninguna fuente respondio.")
        else:
            lineas.append("🟢 Descargado de la fuente.")
        lineas += [f"⚠️ {html.escape(str(i), quote=False)}" for i in pad.incidencias]
        bloques.append("\n".join(lineas))
    await update.effective_message.reply_text("\n\n".join(bloques), parse_mode=ParseMode.HTML)


async def recibir_ubicacion(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not autorizado(update):
        return await _rechazar(update)
    msg = update.effective_message
    if msg is None or msg.location is None:
        return
    loc = msg.location
    p = _prefs(update.effective_user.id)
    aviso = await msg.reply_text("Mirando precios…" if _padrones else
                                 "Mirando precios… (acabo de arrancar y estoy descargandolos, puede tardar un poco)")
    try:
        pads = await padrones()
        inf = await asyncio.to_thread(
            consulta.cerca, _todas, "", loc.latitude, loc.longitude,
            p["producto"], p["radio"], 5, p["solo_abiertas"],
            penalizar_desvio=p["orden"] == "coste",
        )
    except fuente.FuenteError as exc:
        await aviso.edit_text(f"No he podido consultar los precios: {exc}")
        return
    except Exception:
        # Sin esto el mensaje se queda en "Mirando precios…" para siempre.
        log.exception("fallo en la consulta por ubicacion")
        await aviso.edit_text("Algo ha fallado consultando los precios. Esta en el log del bot.")
        return
    await _mostrar(aviso, _responder(inf, f"Mas baratas en {p['radio']:.0f} km", pads))


_SEPARADOR = re.compile(r"\s+(?:a|hasta|->|–>|→|-)\s+|\s*;\s*", re.IGNORECASE)


async def cmd_ruta(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not autorizado(update):
        return await _rechazar(update)
    texto = " ".join(ctx.args).strip()
    partes = [x.strip() for x in _SEPARADOR.split(texto, maxsplit=1) if x.strip()]
    if len(partes) != 2:
        await update.effective_message.reply_text("Uso: /ruta Barcelona a Lleida")
        return

    p = _prefs(update.effective_user.id)
    aviso = await update.effective_message.reply_text(f"Calculando la ruta {partes[0]} → {partes[1]}…")
    try:
        origen = await asyncio.to_thread(geo.geocodificar, partes[0])
        destino = await asyncio.to_thread(geo.geocodificar, partes[1])
        pts, km = await asyncio.to_thread(geo.ruta, origen, destino)
        pads = await padrones()
        inf = await asyncio.to_thread(
            consulta.trayecto, _todas, "", pts, p["producto"], 3.0, 8, p["solo_abiertas"],
        )
    except (geo.RutaError, fuente.FuenteError) as exc:
        await aviso.edit_text(str(exc))
        return
    except Exception:
        log.exception("fallo calculando la ruta")
        await aviso.edit_text("Algo ha fallado calculando la ruta. Esta en el log del bot.")
        return
    # El titulo lo escribe el usuario: _cabecera lo escapa antes de meterlo en HTML.
    await _mostrar(aviso, _responder(inf, f"{partes[0].title()} → {partes[1].title()} · {km:.0f} km",
                                     pads, trayecto=True))


async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    log.exception("fallo manejando una actualizacion", exc_info=ctx.error)


def configurar_logging() -> None:
    """Formato comun y, sobre todo, httpx callado.

    httpx registra la URL completa de cada peticion, y el token va DENTRO de la
    ruta (/bot<token>/getUpdates): a nivel INFO el token acaba escrito en el log
    cada pocos segundos, y de ahi lo lee cualquiera con acceso a `docker logs` o
    al journal. A WARNING se siguen viendo los fallos de red, sin el token.
    """
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)


def construir(token: str, base_url: str | None = None) -> Application:
    """La aplicacion con todos sus manejadores. base_url solo para pruebas."""
    b = Application.builder().token(token).post_init(post_init).post_shutdown(post_shutdown)
    if base_url:
        b = b.base_url(base_url)
    app = b.build()
    app.add_handler(CommandHandler(["start", "ayuda", "help"], cmd_start))
    app.add_handler(CommandHandler("ajustes", cmd_ajustes))
    app.add_handler(CommandHandler("producto", cmd_producto))
    app.add_handler(CommandHandler("radio", cmd_radio))
    app.add_handler(CommandHandler("abiertas", cmd_abiertas))
    app.add_handler(CommandHandler("orden", cmd_orden))
    app.add_handler(CommandHandler("diag", cmd_diag))
    app.add_handler(CommandHandler("ruta", cmd_ruta))
    # Solo mensajes nuevos: la ubicacion en tiempo real llega despues como
    # mensajes EDITADOS cada pocos segundos; contestar a cada uno seria spam,
    # y ademas en ellos update.message es None (antes reventaba ahi).
    app.add_handler(MessageHandler(filters.LOCATION & filters.UpdateType.MESSAGE, recibir_ubicacion))
    app.add_error_handler(on_error)
    return app


def main() -> int:
    configurar_logging()
    if not TOKEN:
        print("falta TELEGRAM_TOKEN en el entorno", file=sys.stderr)
        return 1
    app = construir(TOKEN)
    if PERMITIDOS:
        log.info("acceso limitado a %d usuario(s)", len(PERMITIDOS))
    else:
        log.warning("GASOLINERAS_ALLOWED_IDS vacio: cualquiera que encuentre el bot podra usarlo")
    log.info("paises: %s", ", ".join(PAISES))
    app.run_polling(allowed_updates=Update.ALL_TYPES)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
