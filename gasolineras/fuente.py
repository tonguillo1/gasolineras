"""Descarga y normalizacion del padron de estaciones de servicio.

Hay dos fuentes oficiales del mismo dato, y se prueban en este orden:

1. El fichero del geoportal del ministerio,
   https://geoportalgasolineras.es/resources/files/preciosEESS_es.xls
   Excel 97 (BIFF8), ~7,9 MB, unas 11.500 estaciones, actualizado cada hora.

2. El servicio REST de la sede, que es el que se usaba antes:
   https://sedeaplicaciones.minetur.gob.es/ServiciosRESTCarburantes/PreciosCarburantes/

En diciembre de 2026 el REST dejo de responder: devuelve 503 en todas sus
rutas, incluida /Help, mientras la raiz del host sigue dando 200. El ministerio
esta moviendo minetur.gob.es a serviciosmin.gob.es (sede.minetur.gob.es ya
redirige, y el geoportal declara su sede en energia.serviciosmin.gob.es), asi
que el REST puede volver en otra direccion. Se conserva como respaldo en vez de
tirarlo: si vuelve, el bot lo aprovecha sin tocar nada.

Rarezas comunes a las dos fuentes, verificadas contra el servicio real:
  - Decimal con coma, y campo vacio = producto no servido en esa estacion.
  - Hay registros sin coordenadas; sin ellas no sirven para buscar por cercania.
  - Los nombres de las columnas de precio difieren en mayusculas y tildes entre
    una fuente y otra ('Precio gasóleo A' frente a 'Precio Gasoleo A'), asi que
    se normalizan antes de mapearlas.
Y propias del REST, si algun dia vuelve:
  - La ruta necesita barra final o responde 404 con un HTML de error.
  - Las respuestas traen BOM UTF-8: hay que decodificar con utf-8-sig.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .horarios import TZ_PENINSULA, Horario, ahora, parse as parse_horario

log = logging.getLogger(__name__)

XLS_URL = "https://geoportalgasolineras.es/resources/files/preciosEESS_es.xls"
REST_BASE = "https://sedeaplicaciones.minetur.gob.es/ServiciosRESTCarburantes/PreciosCarburantes"
REST_PATH = "/EstacionesTerrestres/"  # la barra final es obligatoria o responde 404
UA = "gasolineras-bot/1.2 (uso personal; +https://github.com/tonguillo1/gasolineras)"
CACHE_DIR = Path(os.environ.get("GASOLINERAS_CACHE", Path.home() / ".cache" / "gasolineras"))
CACHE_TTL = int(os.environ.get("GASOLINERAS_TTL", 1800))
OLE2 = b"\xd0\xcf\x11\xe0"  # firma de los .xls de Excel 97


class FuenteError(RuntimeError):
    pass


def _norm(s: object) -> str:
    """Minusculas, sin tildes y con los espacios colapsados."""
    t = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    return " ".join(t.lower().split())


# alias -> (nombre de columna normalizado, etiqueta para el usuario). El nombre
# normalizado es el mismo en el XLS y en el JSON del REST. Los alias son los
# que ve el usuario y los mismos para todos los paises; francia.py mapea los
# suyos (SP95, E10, Gazole...) a estos.
PRODUCTOS: dict[str, tuple[str, str]] = {
    "g95": ("precio gasolina 95 e5", "Gasolina 95"),
    "e10": ("precio gasolina 95 e10", "Gasolina 95 E10"),
    "g98": ("precio gasolina 98 e5", "Gasolina 98"),
    "goa": ("precio gasoleo a", "Gasoleo A"),
    "goa+": ("precio gasoleo premium", "Gasoleo Premium"),
    "glp": ("precio gases licuados del petroleo", "GLP"),
    "e85": ("precio gasolina 95 e85", "E85 (bioetanol)"),
    "gnc": ("precio gas natural comprimido", "GNC"),
    "adblue": ("precio adblue", "AdBlue"),
}


def _num(v: object) -> float | None:
    s = str(v).strip().replace(",", ".")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


@dataclass(frozen=True)
class Estacion:
    id: str
    rotulo: str
    direccion: str
    municipio: str
    provincia: str
    lat: float
    lon: float
    horario: Horario
    precios: dict[str, float]
    pais: str = "ES"
    # Cuando se publico cada precio, si la fuente lo da por producto (Francia).
    # El padron espanol solo trae una fecha global.
    actualizado: dict[str, datetime] = field(default_factory=dict)

    def precio(self, producto: str) -> float | None:
        return self.precios.get(producto)

    def abierta(self, cuando: datetime | None = None) -> bool | None:
        """True / False / None cuando el horario declarado no es de fiar."""
        return self.horario.abierta(cuando or ahora())

    @property
    def maps_url(self) -> str:
        return f"https://www.google.com/maps/search/?api=1&query={self.lat},{self.lon}"


def _construir(campos: dict[str, object], precios: dict[str, float]) -> Estacion | None:
    lat, lon = _num(campos.get("latitud")), _num(campos.get("longitud"))
    if lat is None or lon is None or not precios:
        return None
    return Estacion(
        id=f"{lat:.6f},{lon:.6f}",
        rotulo=str(campos.get("rotulo", "")).strip(),
        direccion=str(campos.get("direccion", "")).strip(),
        municipio=str(campos.get("municipio", "")).strip(),
        provincia=str(campos.get("provincia", "")).strip(),
        lat=lat,
        lon=lon,
        horario=parse_horario(str(campos.get("horario", ""))),
        precios=precios,
    )


# ------------------------------------------------------------ descarga

# Esperas entre reintentos. El geoportal falla a rachas: el 24/12/2026 dio 503
# en 3 de 6 peticiones seguidas, con 200 entre medias. Sin reintentar, la mitad
# de los refrescos acababan en la copia local.
ESPERAS_REINTENTO: tuple[float, ...] = (2.0, 5.0)
# Segundos sin recibir nada (al conectar o entre bloques) antes de abandonar.
# Con un cortafuegos que descarta paquetes, 120 s x 3 intentos x 2 fuentes eran
# 12 minutos por pais. Las descargas sanas tardan 1-5 s.
TIMEOUT = 30


def _descargar(url: str, valido) -> bytes:
    """Pide url y devuelve el cuerpo solo si `valido` lo acepta.

    Reintenta los fallos de red y los 5xx; un 4xx o un cuerpo invalido no
    mejoran reintentando. Sin red de seguridad a proposito: quien decide si
    vale una copia local es cargar_padron(), que compara la de todas las
    fuentes. Antes esto caia a la copia local a cualquier edad, y con el REST
    muerto el bot servia precios de dos semanas como si fueran de hoy.
    """
    # gzip: el JSON frances baja en 1,8 MB en vez de 14. urllib no lo
    # descomprime solo, asi que se hace aqui si el servidor lo ha usado.
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    for intento, espera in enumerate((*ESPERAS_REINTENTO, None)):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                crudo = r.read()
                cabeceras = getattr(r, "headers", None) or {}
                if (cabeceras.get("Content-Encoding") or "").lower() == "gzip":
                    crudo = gzip.decompress(crudo)
            break
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or espera is None:
                raise
            log.info("%s: HTTP %s, reintento %d en %.0f s", urllib.parse.urlparse(url).netloc,
                     exc.code, intento + 1, espera)
        except OSError as exc:
            if espera is None:
                raise
            log.info("%s: %s, reintento %d en %.0f s", urllib.parse.urlparse(url).netloc,
                     exc, intento + 1, espera)
        time.sleep(espera)
    if not valido(crudo):
        raise FuenteError(f"{urllib.parse.urlparse(url).netloc} no devolvio datos de precios")
    return crudo


def _leer_cache(clave: str) -> tuple[bytes, datetime] | None:
    f = CACHE_DIR / clave
    if not f.exists():
        return None
    return f.read_bytes(), datetime.fromtimestamp(f.stat().st_mtime, TZ_PENINSULA)


def _guardar_cache(clave: str, crudo: bytes) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_DIR / (clave + ".tmp")
    tmp.write_bytes(crudo)
    tmp.replace(CACHE_DIR / clave)


# ------------------------------------------------------- fuente 1: XLS

def _hoja_xls(crudo: bytes):
    try:
        import xlrd
    except ImportError as exc:  # pragma: no cover
        raise FuenteError("falta la dependencia xlrd para leer el fichero del geoportal") from exc
    try:
        return xlrd.open_workbook(file_contents=crudo).sheet_by_index(0)
    except Exception as exc:
        raise FuenteError(f"el fichero del geoportal no se puede abrir: {exc}") from exc


def estaciones_de_hoja(sh) -> tuple[list[Estacion], str]:
    """Lee una hoja del fichero del geoportal. Separada para poder probarla.

    Las primeras filas son metadatos ('Fecha:', 'Descripción:', 'Siglas:') y la
    cabecera real aparece despues, asi que se busca en vez de darla por fija.
    """
    fecha = ""
    cabecera = None
    for i in range(min(12, sh.nrows)):
        fila = [str(c.value).strip() for c in sh.row(i)]
        if _norm(fila[0]) == "fecha:" and len(fila) > 1:
            fecha = fila[1]
        if _norm(fila[0]) == "provincia":
            cabecera = i
            break
    if cabecera is None:
        raise FuenteError("no encuentro la cabecera en el fichero del geoportal")

    col = {_norm(c.value): i for i, c in enumerate(sh.row(cabecera))}
    faltan = {"provincia", "municipio", "direccion", "latitud", "longitud"} - col.keys()
    if faltan:
        raise FuenteError(f"al fichero del geoportal le faltan columnas: {sorted(faltan)}")
    prod_col = {a: col[n] for a, (n, _) in PRODUCTOS.items() if n in col}

    estaciones = []
    for i in range(cabecera + 1, sh.nrows):
        fila = [c.value for c in sh.row(i)]
        precios = {}
        for alias, j in prod_col.items():
            p = _num(fila[j])
            if p is not None:
                precios[alias] = p
        campos = {nombre: fila[j] for nombre, j in col.items() if nombre}
        e = _construir(campos, precios)
        if e:
            estaciones.append(e)
    return estaciones, fecha


def _xls_util(crudo: bytes) -> bool:
    return crudo.startswith(OLE2) and len(crudo) > 500_000


def _parse_xls(crudo: bytes) -> tuple[list[Estacion], str]:
    return estaciones_de_hoja(_hoja_xls(crudo))


# ------------------------------------------------------ fuente 2: REST

def _rest_util(crudo: bytes) -> bool:
    try:
        datos = json.loads(crudo.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        return False
    if isinstance(datos, list):
        return bool(datos)
    return isinstance(datos, dict) and datos.get("ResultadoConsulta") == "OK"


def _parse_rest(crudo: bytes) -> tuple[list[Estacion], str]:
    datos = json.loads(crudo.decode("utf-8-sig"))
    estaciones = []
    for reg in datos.get("ListaEESSPrecio", []):
        campos = {_norm(k): v for k, v in reg.items()}
        campos["longitud"] = campos.get("longitud (wgs84)", "")
        precios = {}
        for alias, (nombre, _) in PRODUCTOS.items():
            p = _num(campos.get(nombre, ""))
            if p is not None:
                precios[alias] = p
        e = _construir(campos, precios)
        if e:
            estaciones.append(e)
    return estaciones, datos.get("Fecha", "")


# ---------------------------------------------------------------- api

@dataclass(frozen=True)
class Fuente:
    nombre: str
    clave: str          # nombre del fichero de cache
    url: str
    valido: object      # callable(bytes) -> bool
    parse: object       # callable(bytes) -> (estaciones, fecha)


FUENTES = (
    Fuente("geoportal", "preciosEESS.xls", XLS_URL, _xls_util, _parse_xls),
    Fuente("sede REST", "estacionesTerrestres.json", REST_BASE + REST_PATH, _rest_util, _parse_rest),
)


@dataclass(frozen=True)
class Padron:
    estaciones: list[Estacion]
    fecha: str                  # la que declara la fuente
    origen: str                 # nombre de la fuente
    de_cache: bool              # True si no se pudo descargar y se uso la copia local
    copia_de: datetime | None   # cuando se guardo esa copia
    incidencias: tuple[str, ...] = ()

    @property
    def edad(self) -> timedelta | None:
        return edad(self.fecha)

    def resumen(self) -> str:
        partes = [f"{len(self.estaciones)} estaciones desde {self.origen}", f"fecha {self.fecha}"]
        e = self.edad
        if e is not None:
            partes.append(f"publicados hace {e.total_seconds() / 3600:.1f} h")
        if self.de_cache:
            cuando = self.copia_de.strftime("%d/%m/%Y %H:%M") if self.copia_de else "?"
            partes.append(f"COPIA LOCAL del {cuando}, no se pudo descargar")
        return " | ".join(partes)


def cargar_padron(fuentes: tuple[Fuente, ...] | None = None) -> Padron:
    """El padron de un pais, con de donde ha salido. Por defecto, Espana.

    Tres fases, en este orden:
      1. Copia local aun fresca (menos de CACHE_TTL), para no bajar 8 MB a cada
         consulta.
      2. Descarga en vivo, fuente por fuente.
      3. Como ultimo recurso, la copia local MAS RECIENTE de cualquier fuente,
         sea de cuando sea, marcada como tal.

    La fase 3 va al final y no por fuente: antes, que el REST tuviera una copia
    de hace dos semanas bastaba para servirla sin intentar siquiera la otra
    fuente.
    """
    fuentes = FUENTES if fuentes is None else fuentes
    incidencias: list[str] = []

    # 1. copia fresca
    for f in fuentes:
        guardada = _leer_cache(f.clave)
        if guardada and (ahora() - guardada[1]).total_seconds() < CACHE_TTL:
            try:
                estaciones, fecha = f.parse(guardada[0])
            except Exception as exc:
                incidencias.append(f"copia local de {f.nombre} ilegible: {exc}")
            else:
                if estaciones:
                    return Padron(estaciones, fecha, f.nombre, False, guardada[1], tuple(incidencias))

    # 2. descarga
    for f in fuentes:
        try:
            crudo = _descargar(f.url, f.valido)
            estaciones, fecha = f.parse(crudo)
        except Exception as exc:
            log.warning("fuente %s no utilizable: %s", f.nombre, exc)
            incidencias.append(f"{f.nombre}: {exc}")
            continue
        if estaciones:
            _guardar_cache(f.clave, crudo)
            log.info("padron desde %s: %d estaciones, fecha %s", f.nombre, len(estaciones), fecha)
            return Padron(estaciones, fecha, f.nombre, False, None, tuple(incidencias))
        incidencias.append(f"{f.nombre}: sin estaciones utilizables")

    # 3. copia local, la mas reciente, a cualquier edad
    candidatas = [(f, g) for f in fuentes if (g := _leer_cache(f.clave))]
    for f, (crudo, cuando) in sorted(candidatas, key=lambda t: t[1][1], reverse=True):
        try:
            estaciones, fecha = f.parse(crudo)
        except Exception as exc:
            incidencias.append(f"copia local de {f.nombre} ilegible: {exc}")
            continue
        if estaciones:
            log.warning("ninguna fuente respondio; sirvo la copia local de %s (%s)",
                        f.nombre, cuando.strftime("%d/%m/%Y %H:%M"))
            return Padron(estaciones, fecha, f.nombre, True, cuando, tuple(incidencias))

    raise FuenteError("ninguna fuente dio datos -> " + " | ".join(incidencias))


def cargar() -> tuple[list[Estacion], str]:
    """(estaciones de toda Espana, fecha que declara la fuente)."""
    p = cargar_padron()
    return p.estaciones, p.fecha


def edad(fecha_fuente: str) -> timedelta | None:
    """Cuanto hace que se publicaron estos precios.

    El geoportal pone '14/12/2026 00:00' y el REST '26/10/2026 7:43:35', a veces
    sin cero inicial. None si no se puede interpretar."""
    for formato in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            publicado = datetime.strptime(str(fecha_fuente).strip(), formato)
        except (ValueError, AttributeError, TypeError):
            continue
        return ahora() - publicado.replace(tzinfo=TZ_PENINSULA)
    return None
