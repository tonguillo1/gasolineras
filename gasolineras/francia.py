"""Gasolineras de Francia: flujo oficial de prix-carburants.gouv.fr.

Dos fuentes del mismo dato (DGCCRF, Licence Ouverte / Etalab 2.0), en este
orden:

1. El flujo clasico, https://donnees.roulez-eco.fr/opendata/instantane
   ZIP de ~1 MB con un XML (ISO-8859-1) de ~12 MB. Es el origen: el portal
   de datos lo recolecta de aqui.

2. El dataset v2 de data.economie.gouv.fr (Opendatasoft), exportado en JSON
   pidiendo solo las columnas que se usan (~1,8 MB comprimido, ~14 MB en
   claro). Se recolecta del anterior cada 10-15 min.

Comprobado contra el servicio real el 24/12/2026 (9.851 estaciones en ambos).
Diferencias con los datos espanoles que importan aqui:
  - No hay marca ni rotulo: solo direccion y localidad. El nombre sale de
    OpenStreetMap (ver nombrar): por el id oficial, que OSM guarda en
    'ref:FR:prix-carburants', y si no, por la gasolinera mas cercana.
  - Coordenadas en grados x 100.000 ('4277664' = 42,77664).
  - Cada precio trae su fecha ('maj'). Hay estaciones que dejan de actualizar
    y su ultimo precio se queda meses publicado: de 33.416 precios, 7.544
    tenian mas de una semana y 1.213 mas de un mes. Se descartan los de mas
    de MAX_DIAS y el bot avisa de los que pasan de unos dias.
  - Las horas ('maj', horarios) son hora local francesa. El export JSON les
    pone '+00:00', pero coinciden al segundo con las del XML, que no llevan
    zona: es la hora local mal etiquetada, no UTC. Se ignora el sufijo.
  - No hay fecha global en los datos. Del ZIP se usa su hora de generacion;
    del JSON, el 'maj' mas reciente.
  - Horarios estructurados por dia, no texto libre (ver horario_frances).
"""
from __future__ import annotations

import io
import json
import logging
import math
import os
import threading
import urllib.request
import urllib.parse
import zipfile
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from xml.etree import ElementTree as ET

from . import fuente
from .fuente import Estacion, Fuente, FuenteError, Padron
from .horarios import TZ_PENINSULA, Horario, ahora, describir

XML_URL = "https://donnees.roulez-eco.fr/opendata/instantane"
ODS_URL = (
    "https://data.economie.gouv.fr/api/explore/v2.1/catalog/datasets/"
    "prix-des-carburants-en-france-flux-instantane-v2/exports/json"
)

# Nombre frances -> alias comun (los de fuente.PRODUCTOS).
PRODUCTOS_FR = {"Gazole": "goa", "SP95": "g95", "E10": "e10", "SP98": "g98", "E85": "e85", "GPLc": "glp"}
# Prefijo de columna en el dataset v2 -> nombre frances.
_COLUMNAS_ODS = {"gazole": "Gazole", "sp95": "SP95", "e10": "E10", "sp98": "SP98", "e85": "E85", "gplc": "GPLc"}

# Precio con mas de estos dias = estacion que ya no informa. Se descarta.
MAX_DIAS = int(os.environ.get("GASOLINERAS_FR_MAX_DIAS", 30))

_ODS_CAMPOS = ",".join(
    ["id", "latitude", "longitude", "cp", "adresse", "ville", "horaires"]
    + [f"{c}_{s}" for c in _COLUMNAS_ODS for s in ("prix", "maj")]
)


# ------------------------------------------------------------- horarios

def _minutos(hhmm: str) -> int | None:
    """'06.30' -> 390. Acepta tambien ':' por si cambian el separador."""
    try:
        h, m = hhmm.replace(":", ".").split(".")
        h, m = int(h), int(m)
    except (ValueError, AttributeError):
        return None
    return h * 60 + m if 0 <= h <= 24 and 0 <= m < 60 else None


def horario_frances(automate: bool, dias: list[tuple[int, bool, list[tuple[str, str]]]] | None) -> Horario:
    """Construye un Horario a partir de lo que declara la estacion.

    `dias` es [(dia 1..7 con 1 = lunes, ferme, [(ouverture, fermeture), ...])]
    o None si no declara horario.

    Reglas, derivadas de los 9.851 registros del 24/12/2026:
      - automate-24-24 = surtidor con tarjeta a cualquier hora: abierta siempre
        para repostar, aunque la tienda tenga horario (5.923 estaciones).
      - ferme = '1' cierra ese dia; trae una franja de relleno '01.00-01.00'.
      - Franjas de longitud cero ('13.00-13.00', 7.268) son relleno: se ignoran.
      - '00.00-23.59' es el dia entero.
      - 43 franjas cruzan medianoche ('18.00-02.00'): se reparten como en
        Espana, parte en el dia y arrastre al siguiente.
      - Sin horario declarado (1.267): no se puede decidir -> no fiable.
      - Un dia abierto sin ninguna franja valida tampoco permite decidir.
    """
    if automate:
        todo = {d: [(0, 1440)] for d in range(7)}
        return Horario(tramos=todo, fiable=True, crudo="24 h (automata con tarjeta)")
    if not dias:
        return Horario(tramos={}, fiable=False, crudo="sin horario declarado")

    tramos: dict[int, list[tuple[int, int]]] = {d: [] for d in range(7)}
    fiable = len({d for d, _, _ in dias}) == 7
    sin_horas = 0
    for dia, ferme, franjas in dias:
        d = (dia - 1) % 7
        if ferme:
            continue
        validas = 0
        for ouv, ferm in franjas:
            ini, fin = _minutos(ouv), _minutos(ferm)
            if ini is None or fin is None or ini == fin:
                continue
            if fin == 1439:
                fin = 1440  # '23.59' es fin de dia
            validas += 1
            if fin > ini:
                tramos[d].append((ini, fin))
            else:
                tramos[d].append((ini, 1440))
                tramos[(d + 1) % 7].append((0, fin))
        if not validas:
            fiable = False
            sin_horas += 1
    if all(ferme for _, ferme, _ in dias):
        # "Cerrada todos los dias" con precios vigentes: ruido de declaracion.
        return Horario(tramos=tramos, fiable=False, crudo="declara cerrada todos los dias")
    texto = describir(tramos) if any(tramos.values()) else ""
    if sin_horas:
        # 1.481 estaciones marcan los 7 dias abiertos sin dar ninguna hora.
        aviso = "dias abiertos sin horas declaradas"
        texto = f"{texto} ({aviso})" if texto else aviso
    return Horario(tramos=tramos, fiable=fiable, crudo=texto)


# ------------------------------------------------------------- comunes

def _fecha_maj(maj: str) -> datetime | None:
    """'2026-12-24 08:22:00' o '2026-12-24T08:22:00+00:00' -> datetime local."""
    try:
        return datetime.strptime(str(maj)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _estacion(id_: str, lat: str, lon: str, cp: str, adresse: str, ville: str,
              horario: Horario, precios_crudos: list[tuple[str, str, str]],
              limite: datetime, mas_reciente: list[datetime]) -> Estacion | None:
    """precios_crudos: [(nombre frances, valor, maj)]."""
    try:
        la, lo = float(lat) / 100000, float(lon) / 100000
    except (TypeError, ValueError):
        return None
    if not (la or lo):
        return None
    precios: dict[str, float] = {}
    fechas: dict[str, datetime] = {}
    for nombre, valor, maj in precios_crudos:
        alias = PRODUCTOS_FR.get(nombre)
        cuando = _fecha_maj(maj)
        try:
            p = float(valor)
        except (TypeError, ValueError):
            continue
        # Filtro de cordura: un precio fuera de 0,2-5 EUR/L es un error de carga.
        if alias is None or cuando is None or not 0.2 < p < 5 or cuando < limite:
            continue
        precios[alias] = p
        fechas[alias] = cuando
        mas_reciente[0] = max(mas_reciente[0], cuando)
    if not precios:
        return None
    ville = (ville or "").strip()
    return Estacion(
        id=f"FR{id_}",
        rotulo="",
        direccion=(adresse or "").strip(),
        municipio=f"{(cp or '').strip()} {ville.title() if ville.isupper() else ville}".strip(),
        provincia="",
        lat=la,
        lon=lo,
        horario=horario,
        precios=precios,
        pais="FR",
        actualizado=fechas,
    )


def _limite() -> datetime:
    return ahora().replace(tzinfo=None) - timedelta(days=MAX_DIAS)


def _texto_fecha(mas_reciente: datetime) -> str:
    # Un 'maj' en el futuro (reloj mal puesto en la estacion) no debe hacer
    # parecer frescos unos datos que no lo son.
    return min(mas_reciente, ahora().replace(tzinfo=None)).strftime("%d/%m/%Y %H:%M")


# --------------------------------------------------- fuente 1: XML (ZIP)

def _xml_util(crudo: bytes) -> bool:
    return crudo[:2] == b"PK" and len(crudo) > 100_000


def _parse_xml(crudo: bytes) -> tuple[list[Estacion], str]:
    try:
        z = zipfile.ZipFile(io.BytesIO(crudo))
        nombre = next(n for n in z.namelist() if n.lower().endswith(".xml"))
        xml = z.open(nombre)
    except (zipfile.BadZipFile, StopIteration) as exc:
        raise FuenteError(f"el ZIP de roulez-eco no trae el XML esperado: {exc}") from exc

    limite, mas_reciente = _limite(), [datetime.min]
    estaciones: list[Estacion] = []
    # iterparse + clear: el arbol entero de 12 MB pesaria >100 MB en memoria.
    for _, pdv in ET.iterparse(xml, events=("end",)):
        if pdv.tag != "pdv":
            continue
        h = pdv.find("horaires")
        if h is None:
            horario = horario_frances(False, None)
        else:
            dias = [
                (int(j.get("id", 0)), j.get("ferme") == "1",
                 [(x.get("ouverture", ""), x.get("fermeture", "")) for x in j.findall("horaire")])
                for j in h.findall("jour")
            ]
            horario = horario_frances(h.get("automate-24-24") == "1", dias)
        precios = [(p.get("nom"), p.get("valeur"), p.get("maj")) for p in pdv.findall("prix")]
        e = _estacion(pdv.get("id"), pdv.get("latitude"), pdv.get("longitude"), pdv.get("cp"),
                      pdv.findtext("adresse"), pdv.findtext("ville"), horario, precios,
                      limite, mas_reciente)
        if e:
            estaciones.append(e)
        pdv.clear()
    if not estaciones:
        return [], ""
    return estaciones, _fecha_zip(z.getinfo(nombre)) or _texto_fecha(mas_reciente[0])


def _fecha_zip(info: zipfile.ZipInfo) -> str | None:
    """Hora de generacion del XML, pasada a hora local.

    El ZIP guarda la hora en UTC: coincide al segundo con el Last-Modified
    del servidor. Es mejor fecha que el 'maj' mas reciente, porque
    donnees.roulez-eco.fr sirve desde varios nodos con copias de distinta
    hora (19:20, 20:10 y 19:50 UTC en tres peticiones seguidas el 24/12/2026)
    y asi se ve de cual es la que ha tocado.
    """
    try:
        generado = datetime(*info.date_time, tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return generado.astimezone(TZ_PENINSULA).strftime("%d/%m/%Y %H:%M")


# ------------------------------------------- fuente 2: JSON (dataset v2)

def _ods_util(crudo: bytes) -> bool:
    try:
        datos = json.loads(crudo)
    except (ValueError, UnicodeDecodeError):
        return False
    return isinstance(datos, list) and len(datos) > 1000


def _lista(x) -> list:
    return x if isinstance(x, list) else ([] if x is None else [x])


def _parse_ods(crudo: bytes) -> tuple[list[Estacion], str]:
    limite, mas_reciente = _limite(), [datetime.min]
    estaciones: list[Estacion] = []
    for r in json.loads(crudo):
        try:
            h = json.loads(r["horaires"]) if r.get("horaires") else None
        except ValueError:
            h = None
        if not h:
            horario = horario_frances(False, None)
        else:
            dias = [
                (int(j.get("@id", 0)), j.get("@ferme") == "1",
                 [(x.get("@ouverture", ""), x.get("@fermeture", "")) for x in _lista(j.get("horaire"))])
                for j in _lista(h.get("jour"))
            ]
            horario = horario_frances(h.get("@automate-24-24") == "1", dias)
        precios = [(nombre, r.get(f"{col}_prix"), r.get(f"{col}_maj"))
                   for col, nombre in _COLUMNAS_ODS.items() if r.get(f"{col}_prix") is not None]
        e = _estacion(str(r.get("id")), r.get("latitude"), r.get("longitude"), r.get("cp"),
                      r.get("adresse"), r.get("ville"), horario, precios, limite, mas_reciente)
        if e:
            estaciones.append(e)
    if not estaciones:
        return [], ""
    return estaciones, _texto_fecha(mas_reciente[0])


# ---------------------------------------------------------------- api

FUENTES = (
    Fuente("roulez-eco (XML)", "fr_instantane.zip", XML_URL, _xml_util, _parse_xml),
    Fuente("data.economie.gouv.fr (JSON)", "fr_v2.json",
           ODS_URL + "?" + urllib.parse.urlencode({"select": _ODS_CAMPOS}), _ods_util, _parse_ods),
)


# --- Nombres desde OpenStreetMap (ODbL, (c) colaboradores de OpenStreetMap) ---
# Medido el 25/12/2026: de 9.599 estaciones, 9.560 por id, 17 por posicion
# (mediana 26 m) y 22 sin nombre. Una consulta a la semana: el Overpass publico
# pide no automatizar mas que eso, y el principal estaba saturado (502).
OSM_URLS = ("https://overpass.kumi.systems/api/interpreter", "https://overpass-api.de/api/interpreter")
OSM_CONSULTA = ('[out:json][timeout:240];area["ISO3166-1"="FR"][admin_level=2]->.a;'
                "nwr[amenity=fuel](area.a);out center tags;")
OSM_CLAVE = "nombres_fr.json"
OSM_DIAS = 7
CERCA_M = 150
log = logging.getLogger(__name__)
_refrescando = threading.Lock()


def compactar_osm(crudo: bytes) -> dict:
    """Respuesta de Overpass -> {"ref": {id: nombre}, "pos": [[lat, lon, nombre]]}."""
    ref, pos = {}, []
    for e in json.loads(crudo)["elements"]:
        t = e.get("tags", {})
        nombre = (t.get("brand") or t.get("name") or t.get("operator") or "").strip()
        if not nombre:
            continue
        if t.get("ref:FR:prix-carburants"):
            ref[t["ref:FR:prix-carburants"].strip()] = nombre
        c = e if "lat" in e else e.get("center")
        if c:
            pos.append([c["lat"], c["lon"], nombre])
    return {"ref": ref, "pos": pos}


def _celda(lat: float, lon: float) -> tuple[int, int]:
    return round(lat * 100), round(lon * 100)  # ~1,1 km: 150 m caben en las 9 vecinas


def nombrar(estaciones: list[Estacion], datos: dict) -> list[Estacion]:
    """Pone rotulo a cada estacion: por id oficial, si no la mas cercana a < CERCA_M."""
    celdas: dict[tuple[int, int], list] = {}
    for la, lo, nombre in datos.get("pos", ()):
        celdas.setdefault(_celda(la, lo), []).append((la, lo, nombre))
    ref = datos.get("ref", {})
    salida = []
    for e in estaciones:
        nombre = ref.get(e.id.removeprefix("FR"))
        if not nombre:
            ci, cj = _celda(e.lat, e.lon)
            mejor = CERCA_M
            for i in (-1, 0, 1):
                for j in (-1, 0, 1):
                    for la, lo, n in celdas.get((ci + i, cj + j), ()):
                        d = 6371000 * math.hypot(math.radians(la - e.lat),
                                                 math.radians(lo - e.lon) * math.cos(math.radians(e.lat)))
                        if d < mejor:
                            mejor, nombre = d, n
        salida.append(replace(e, rotulo=nombre) if nombre else e)
    return salida


def _refrescar_osm() -> None:
    try:
        for url in OSM_URLS:
            try:
                req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": OSM_CONSULTA}).encode(),
                                             headers={"User-Agent": fuente.UA})
                with urllib.request.urlopen(req, timeout=300) as r:
                    datos = compactar_osm(r.read())
                if len(datos["ref"]) < 1000:
                    raise FuenteError(f"solo {len(datos['ref'])} nombres")
                fuente._guardar_cache(OSM_CLAVE, json.dumps(datos, ensure_ascii=False).encode())
                log.info("nombres de Francia desde OSM: %d por id, %d por posicion", len(datos["ref"]), len(datos["pos"]))
                return
            except Exception as exc:  # noqa: BLE001 - sin nombres el bot sigue funcionando
                log.warning("OSM %s: %s", urllib.parse.urlparse(url).netloc, exc)
    finally:
        _refrescando.release()


def _nombres_osm() -> dict:
    """Nombres en cache; si faltan o tienen mas de OSM_DIAS, se refrescan en segundo plano."""
    cache = fuente._leer_cache(OSM_CLAVE)
    if (cache is None or ahora() - cache[1] > timedelta(days=OSM_DIAS)) and _refrescando.acquire(blocking=False):
        threading.Thread(target=_refrescar_osm, name="osm-fr", daemon=True).start()
    return json.loads(cache[0]) if cache else {}


def cargar_padron() -> Padron:
    """Padron frances con la misma politica de frescura que el espanol."""
    p = fuente.cargar_padron(FUENTES)
    return replace(p, estaciones=nombrar(p.estaciones, _nombres_osm()))
