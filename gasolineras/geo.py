"""Geometria y rutas. Nada aqui necesita una dependencia externa."""
from __future__ import annotations

import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

KM_POR_GRADO = 111.32
OSRM = "https://router.project-osrm.org/route/v1/driving"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
UA = "gasolineras-bot/1.1 (uso personal; +https://github.com/tonguillo1/gasolineras)"

Punto = tuple[float, float]  # (lat, lon)


class RutaError(RuntimeError):
    pass


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _get(url: str, timeout: int = 60) -> dict | list:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


# Donde se buscan los nombres de lugar. Andorra entra aunque no haya precios de
# alli: es origen o destino habitual desde Cataluna y la ruta cruza Espana o
# Francia de todos modos.
PAISES_GEOCODIFICACION = "es,fr,ad"
_NOMBRES_PAIS = {"es": "Espana", "fr": "Francia", "ad": "Andorra", "pt": "Portugal"}

# Nominatim admite como maximo 1 peticion por segundo. Un /ruta hace dos
# seguidas (origen y destino), y dos usuarios a la vez harian cuatro.
_nominatim_lock = threading.Lock()
_nominatim_ultima = 0.0


_cache_lugares: dict[tuple[str, str], Punto] = {}
_LIMITADO = {429, 629}   # 629: codigo propio de Nominatim al limitar peticiones


def geocodificar(texto: str, paises: str = PAISES_GEOCODIFICACION) -> Punto:
    """Nombre de lugar -> (lat, lon) via Nominatim, limitado a `paises`.

    Nominatim pide un User-Agent identificable y max 1 req/s: se respeta
    serializando las llamadas, y los lugares ya buscados no se repiten (un
    pueblo no se mueve). Si limita (429/629) o falla (5xx), un reintento a
    los 3 s; visto el 24/12/2026 un 629 suelto que a los 20 s ya era 200.
    """
    global _nominatim_ultima
    clave = (" ".join(texto.lower().split()), paises)
    if clave in _cache_lugares:
        return _cache_lugares[clave]
    q = urllib.parse.urlencode(
        {"q": texto, "format": "json", "limit": 1, "countrycodes": paises, "addressdetails": 0}
    )
    res = None
    for intento in range(2):
        with _nominatim_lock:
            espera = (1.0 if intento == 0 else 3.0) - (time.monotonic() - _nominatim_ultima)
            if espera > 0:
                time.sleep(espera)
            try:
                res = _get(f"{NOMINATIM}?{q}", timeout=30)
                break
            except urllib.error.HTTPError as exc:
                limitado = exc.code in _LIMITADO or exc.code >= 500
                if intento == 0 and limitado:
                    continue
                if limitado:
                    raise RutaError("el buscador de lugares (OpenStreetMap) me esta limitando "
                                    "o no responde; prueba en un minuto") from exc
                raise RutaError(f"no se pudo geocodificar {texto!r}: {exc}") from exc
            except Exception as exc:
                if intento == 0:
                    continue
                raise RutaError(f"no se pudo geocodificar {texto!r}: {exc}") from exc
            finally:
                _nominatim_ultima = time.monotonic()
    if not res:
        donde = ", ".join(_NOMBRES_PAIS.get(c, c.upper()) for c in paises.split(","))
        raise RutaError(f"no encuentro ningun sitio llamado {texto!r} ({donde})")
    punto = float(res[0]["lat"]), float(res[0]["lon"])
    if len(_cache_lugares) < 2000:
        _cache_lugares[clave] = punto
    return punto


def ruta(origen: Punto, destino: Punto) -> tuple[list[Punto], float]:
    """Polilinea (lat, lon) y km totales.

    Usa el servidor de demostracion publico de OSRM, que no tiene SLA ni
    garantia de disponibilidad. Para uso intensivo, levantar OSRM propio.
    """
    url = f"{OSRM}/{origen[1]},{origen[0]};{destino[1]},{destino[0]}?overview=full&geometries=geojson"
    try:
        d = _get(url)
    except Exception as exc:
        raise RutaError(f"el servicio de rutas no responde: {exc}") from exc
    if d.get("code") != "Ok" or not d.get("routes"):
        raise RutaError(f"no hay ruta por carretera entre esos puntos (OSRM: {d.get('code')})")
    r0 = d["routes"][0]
    return [(lat, lon) for lon, lat in r0["geometry"]["coordinates"]], r0["distance"] / 1000.0


def submuestrear(pts: list[Punto], paso_km: float = 1.0) -> list[Punto]:
    """Un vertice cada ~paso_km. Introduce hasta paso_km/2 de error al recortar
    curvas cerradas, despreciable frente a desvios medidos en kilometros."""
    if not pts:
        return []
    out = [pts[0]]
    acc = 0.0
    for a, b in zip(pts, pts[1:]):
        acc += haversine(*a, *b)
        if acc >= paso_km:
            out.append(b)
            acc = 0.0
    if out[-1] != pts[-1]:
        out.append(pts[-1])
    return out


def dist_a_segmento(p: Punto, a: Punto, b: Punto) -> float:
    """Km de p al segmento ab, en proyeccion plana local (valida a esta escala)."""
    cos_lat = math.cos(math.radians(p[0]))
    ax, ay = a[1] * cos_lat * KM_POR_GRADO, a[0] * KM_POR_GRADO
    bx, by = b[1] * cos_lat * KM_POR_GRADO, b[0] * KM_POR_GRADO
    px, py = p[1] * cos_lat * KM_POR_GRADO, p[0] * KM_POR_GRADO
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))
