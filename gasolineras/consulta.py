"""Busqueda de estaciones por cercania o a lo largo de un trayecto."""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime

from . import geo
from .fuente import Estacion
from .horarios import ahora

# Cuanto se tolera que cueste el desvio. Ordenar solo por precio manda al
# usuario 12 km para ahorrar 20 centimos, asi que el ranking penaliza la
# distancia: ida y vuelta, a un consumo tipico, convertido a euros.
CONSUMO_L_100KM = 6.5
# Litros sobre los que se reparte el coste del desvio (y se calcula el ahorro).
LITROS_REPOSTAJE = 50.0


@dataclass(frozen=True)
class Resultado:
    estacion: Estacion
    precio: float
    distancia_km: float          # a la posicion del usuario, o desvio de la ruta
    km_desde_origen: float | None = None   # solo en consultas de trayecto
    abierta: bool | None = None

    @property
    def icono(self) -> str:
        return {True: "🟢", False: "🔴", None: "⚪"}[self.abierta]


@dataclass(frozen=True)
class Informe:
    resultados: list[Resultado]
    fecha_fuente: str
    producto: str
    media: float | None          # media de la zona o del corredor
    minimo: float | None
    maximo: float | None
    n_consideradas: int
    n_descartadas_cerradas: int
    paises: frozenset[str] = frozenset()   # de que padrones salen los candidatos

    def ahorro_vs_media(self, r: Resultado, litros: float = LITROS_REPOSTAJE) -> float | None:
        return None if self.media is None else (self.media - r.precio) * litros


def _coste_desvio(km: float, precio: float) -> float:
    """Euros de combustible que cuesta ir y volver km kilometros."""
    return 2 * km * (CONSUMO_L_100KM / 100.0) * precio


def _informe(
    candidatos: list[Resultado], fecha: str, producto: str, descartadas: int
) -> Informe:
    precios = sorted(r.precio for r in candidatos)
    return Informe(
        resultados=candidatos,
        fecha_fuente=fecha,
        producto=producto,
        media=sum(precios) / len(precios) if precios else None,
        minimo=precios[0] if precios else None,
        maximo=precios[-1] if precios else None,
        n_consideradas=len(precios),
        n_descartadas_cerradas=descartadas,
        paises=frozenset(r.estacion.pais for r in candidatos),
    )


def cerca(
    estaciones: list[Estacion],
    fecha: str,
    lat: float,
    lon: float,
    producto: str,
    radio_km: float = 10.0,
    n: int = 5,
    solo_abiertas: bool = True,
    cuando: datetime | None = None,
    penalizar_desvio: bool = True,
) -> Informe:
    cuando = cuando or ahora()
    candidatos: list[Resultado] = []
    descartadas = 0
    for e in estaciones:
        precio = e.precio(producto)
        if precio is None:
            continue
        d = geo.haversine(lat, lon, e.lat, e.lon)
        if d > radio_km:
            continue
        ab = e.abierta(cuando)
        # Una estacion con horario dudoso (ab is None) se mantiene: descartarla
        # perderia el 4,3% del padron por un fallo de declaracion ajeno.
        if solo_abiertas and ab is False:
            descartadas += 1
            continue
        candidatos.append(Resultado(e, precio, d, None, ab))

    inf = _informe(candidatos, fecha, producto, descartadas)
    if penalizar_desvio:
        # Precio efectivo por litro sobre un repostaje de LITROS_REPOSTAJE.
        def clave(r): return (r.precio + _coste_desvio(r.distancia_km, r.precio) / LITROS_REPOSTAJE, r.distancia_km)
    else:
        def clave(r): return (r.precio, r.distancia_km)
    return replace(inf, resultados=sorted(candidatos, key=clave)[:n])


def _indice_segmentos(via: list[geo.Punto], margen_km: float):
    """Rejilla lat/lon -> segmentos de la ruta que pasan a <= margen_km.

    Sin esto, cada estacion de la caja que envuelve la ruta se mide contra
    todos los segmentos: con Espana y Francia cargadas, un Barcelona-Paris son
    millones de distancias en Python puro. Con la rejilla cada estacion mira
    solo los segmentos de su celda.

    El margen en grados de longitud se calcula con la latitud MAS ALTA de la
    ruta (mas un margen): ahi un grado mide menos, asi que es el margen mas
    ancho que puede hacer falta. Antes se usaba la latitud de salida, y en una
    ruta hacia el norte la caja se quedaba corta por el extremo norte.
    """
    lat_max = min(89.0, max(abs(q[0]) for q in via) + margen_km / geo.KM_POR_GRADO)
    d_lat = margen_km / geo.KM_POR_GRADO
    d_lon = margen_km / (geo.KM_POR_GRADO * math.cos(math.radians(lat_max)))
    celda_lat, celda_lon = max(d_lat, 1e-6), max(d_lon, 1e-6)
    rejilla: dict[tuple[int, int], list[int]] = {}
    for i, (a, b) in enumerate(zip(via, via[1:])):
        la0, la1 = sorted((a[0], b[0]))
        lo0, lo1 = sorted((a[1], b[1]))
        for ci in range(math.floor((la0 - d_lat) / celda_lat), math.floor((la1 + d_lat) / celda_lat) + 1):
            for cj in range(math.floor((lo0 - d_lon) / celda_lon), math.floor((lo1 + d_lon) / celda_lon) + 1):
                rejilla.setdefault((ci, cj), []).append(i)
    return rejilla, celda_lat, celda_lon


def trayecto(
    estaciones: list[Estacion],
    fecha: str,
    pts: list[geo.Punto],
    producto: str,
    desvio_km: float = 3.0,
    n: int = 8,
    solo_abiertas: bool = True,
    cuando: datetime | None = None,
) -> Informe:
    """Estaciones a <= desvio_km de la polilinea, ordenadas por precio.

    Aqui no se penaliza el desvio: el trayecto ya hay que hacerlo, y el coste
    marginal de 2 km es irrelevante frente a llenar el deposito.
    """
    cuando = cuando or ahora()
    via = geo.submuestrear(pts)
    if len(via) < 2:
        return _informe([], fecha, producto, 0)

    rejilla, celda_lat, celda_lon = _indice_segmentos(via, desvio_km)
    segmentos = list(zip(via, via[1:]))
    acum = [0.0]
    for a, b in segmentos:
        acum.append(acum[-1] + geo.haversine(*a, *b))

    candidatos: list[Resultado] = []
    descartadas = 0
    for e in estaciones:
        precio = e.precio(producto)
        if precio is None:
            continue
        cerca_de = rejilla.get((math.floor(e.lat / celda_lat), math.floor(e.lon / celda_lon)))
        if not cerca_de:
            continue
        mejor, mejor_i = min((geo.dist_a_segmento((e.lat, e.lon), *segmentos[i]), i) for i in cerca_de)
        if mejor > desvio_km:
            continue
        ab = e.abierta(cuando)
        if solo_abiertas and ab is False:
            descartadas += 1
            continue
        # Punto kilometrico: inicio del tramo mas lo recorrido hasta la
        # proyeccion de la estacion sobre el (Pitagoras en el plano local).
        a, b = segmentos[mejor_i]
        hasta_a = geo.haversine(a[0], a[1], e.lat, e.lon)
        recorrido = min(math.sqrt(max(0.0, hasta_a ** 2 - mejor ** 2)), acum[mejor_i + 1] - acum[mejor_i])
        candidatos.append(Resultado(e, precio, mejor, acum[mejor_i] + recorrido, ab))

    inf = _informe(candidatos, fecha, producto, descartadas)
    return replace(inf, resultados=sorted(candidatos, key=lambda r: (r.precio, r.distancia_km))[:n])
