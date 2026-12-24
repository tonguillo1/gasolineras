"""No es un test unitario: mide los horarios contra TODO el padron real.

    python3 tests/cobertura.py                 # usa las copias de la cache
    python3 tests/cobertura.py fichero.xls     # o un .xls / .zip concretos

Acepta el XLS del geoportal (Espana) y el ZIP de roulez-eco (Francia).
"""
import sys, pathlib, collections
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from gasolineras import francia, fuente

rutas = [pathlib.Path(a).expanduser() for a in sys.argv[1:]] or [
    fuente.CACHE_DIR / "preciosEESS.xls", fuente.CACHE_DIR / "fr_instantane.zip"]

for ruta in rutas:
    if not ruta.exists():
        print(f"{ruta}: no existe (arranca el bot o el diagnostico una vez)\n")
        continue
    crudo = ruta.read_bytes()
    est, fecha = (francia._parse_xml if crudo[:2] == b"PK" else fuente._parse_xls)(crudo)
    print(f"== {ruta.name} · {fecha}: {len(est)} estaciones")
    no_fiables = [e.horario.crudo for e in est if not e.horario.fiable]
    vacias = [e.horario.crudo for e in est if e.horario.fiable and not any(e.horario.tramos.values())]
    ok = len(est) - len(no_fiables) - len(vacias)
    print(f"parseadas con franjas : {ok}  ({100*ok/len(est):.1f}%)")
    print(f"marcadas no fiables   : {len(no_fiables)}  ({100*len(no_fiables)/len(est):.1f}%)")
    print(f"fiables pero vacias   : {len(vacias)}  <-- deberia ser 0")
    print("no fiables mas frecuentes:")
    for c, n in collections.Counter(no_fiables).most_common(5):
        print(f"  {n:5}  {c!r}")
    if vacias:
        print("FALLO: fiables sin franjas")
        for c, n in collections.Counter(vacias).most_common(10):
            print(f"  {n:5}  {c!r}")
    print()
