"""Por que el bot tiene (o no) los precios de hoy.

    python3 -m gasolineras.diagnostico

Imprime, para cada pais y fuente: si se puede descargar, que edad tienen los datos y
que copia local hay guardada. Pensado para pegar la salida tal cual cuando algo
no cuadra.
"""
from __future__ import annotations

import sys
import urllib.parse

from . import francia, fuente
from .horarios import ahora


def main() -> int:
    print(f"hora peninsular: {ahora():%d/%m/%Y %H:%M %Z}")
    print(f"cache:           {fuente.CACHE_DIR}")
    print(f"refresco cada:   {fuente.CACHE_TTL} s")
    try:
        import xlrd
        print(f"xlrd:            {xlrd.__version__}")
    except ImportError:
        print("xlrd:            NO INSTALADO  <-- sin esto no se puede leer el fichero del geoportal")
    print()

    codigo = 0
    for pais, fuentes, cargar in (("ESPANA", fuente.FUENTES, fuente.cargar_padron),
                                  ("FRANCIA", francia.FUENTES, francia.cargar_padron)):
        print(f"=============== {pais}")
        for f in fuentes:
            _probar(f)
        print()
        try:
            p = cargar()
        except fuente.FuenteError as exc:
            print(f"RESULTADO {pais}: sin datos -> {exc}\n")
            codigo = 1
            continue
        print(f"RESULTADO {pais}: {p.resumen()}")
        for i in p.incidencias:
            print(f"  incidencia: {i}")
        if p.de_cache:
            print("  AVISO: se esta sirviendo una copia local porque ninguna fuente respondio.")
            codigo = 1
        print()
    return codigo


def _probar(f: fuente.Fuente) -> None:
    host = urllib.parse.urlparse(f.url).netloc
    print(f"--- {f.nombre}  ({host})")
    guardada = fuente._leer_cache(f.clave)
    if guardada:
        print(f"    copia local:  {len(guardada[0]) / 1e6:.1f} MB, guardada el {guardada[1]:%d/%m/%Y %H:%M}")
    else:
        print("    copia local:  ninguna")
    try:
        crudo = fuente._descargar(f.url, f.valido)
    except Exception as exc:
        print(f"    descarga:     FALLA -> {exc}")
        return
    print(f"    descarga:     OK, {len(crudo) / 1e6:.1f} MB")
    try:
        estaciones, fecha = f.parse(crudo)
    except Exception as exc:
        print(f"    lectura:      FALLA -> {exc}")
        return
    e = fuente.edad(fecha)
    edad_txt = f"{e.total_seconds() / 3600:.1f} h" if e is not None else "no interpretable"
    print(f"    lectura:      {len(estaciones)} estaciones, fecha {fecha}, publicados hace {edad_txt}")


if __name__ == "__main__":
    sys.exit(main())
