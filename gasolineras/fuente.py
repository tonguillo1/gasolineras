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

import json
import logging
import os
import time
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .horarios import TZ_PENINSULA, Horario, ahora, parse as parse_horario

log = logging.getLogger(__name__)

XLS_URL = "https://geoportalgasolineras.es/resources/files/preciosEESS_es.xls"
REST_BASE = "https://sedeaplicaciones.minetur.gob.es/ServiciosRESTCarburantes/PreciosCarburantes"
UA = "gasolineras-bot/1.1 (uso personal; +https://github.com/tonguillo1/gasolineras)"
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
# normalizado es el mismo en el XLS y en el JSON del REST.
PRODUCTOS: dict[str, tuple[str, str]] = {
    "g95": ("precio gasolina 95 e5", "Gasolina 95"),
    "g98": ("precio gasolina 98 e5", "Gasolina 98"),
    "goa": ("precio gasoleo a", "Gasoleo A"),
    "goa+": ("precio gasoleo premium", "Gasoleo Premium"),
    "glp": ("precio gases licuados del petroleo", "GLP"),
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

def _con_cache(clave: str, url: str, valido) -> bytes:
    """Descarga url, o devuelve la copia local si no se puede.

    Solo se guarda lo que `valido` acepta: una pagina de error servida con
    status 200 dejaria el bot sin datos buenos hasta el proximo refresco.
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    destino = CACHE_DIR / clave
    if destino.exists() and time.time() - destino.stat().st_mtime < CACHE_TTL:
        return destino.read_bytes()

    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=120) as r:
            crudo = r.read()
        if not valido(crudo):
            raise FuenteError("la respuesta no son datos de precios")
    except Exception as exc:
        motivo = str(exc)
    else:
        destino.write_bytes(crudo)
        return crudo

    if destino.exists():
        copia = datetime.fromtimestamp(destino.stat().st_mtime, TZ_PENINSULA)
        log.warning("%s no disponible (%s); sirvo la copia local de %s",
                    urllib.parse.urlparse(url).netloc, motivo, copia.strftime("%d/%m/%Y %H:%M"))
        return destino.read_bytes()
    raise FuenteError(f"no se pudo consultar {url}: {motivo}")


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


def _cargar_xls() -> tuple[list[Estacion], str]:
    crudo = _con_cache("preciosEESS.xls", XLS_URL,
                       lambda b: b.startswith(OLE2) and len(b) > 500_000)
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


def _cargar_rest() -> tuple[list[Estacion], str]:
    path = "/EstacionesTerrestres/"
    crudo = _con_cache(urllib.parse.quote(path, safe="") + ".json", REST_BASE + path, _rest_util)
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

def cargar() -> tuple[list[Estacion], str]:
    """(estaciones de toda Espana, fecha que declara la fuente)."""
    fallos = []
    for nombre, backend in (("geoportal", _cargar_xls), ("sede REST", _cargar_rest)):
        try:
            estaciones, fecha = backend()
        except FuenteError as exc:
            log.warning("fuente %s no utilizable: %s", nombre, exc)
            fallos.append(f"{nombre}: {exc}")
            continue
        if estaciones:
            log.info("padron desde %s: %d estaciones, fecha %s", nombre, len(estaciones), fecha)
            return estaciones, fecha
        fallos.append(f"{nombre}: sin estaciones utilizables")
    raise FuenteError("ninguna fuente dio datos -> " + " | ".join(fallos))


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
