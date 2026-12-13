"""No es un test unitario: mide el parser de horarios contra TODO el padron real.

    python3 tests/cobertura.py ~/.cache/gasolineras/preciosEESS.xls
"""
import sys, pathlib, collections
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from gasolineras import fuente, horarios

crudo = pathlib.Path(sys.argv[1]).read_bytes()
est, fecha = fuente.estaciones_de_hoja(fuente._hoja_xls(crudo))
print(f"fuente {fecha}: {len(est)} estaciones\n")

no_fiables = [e.horario.crudo for e in est if not e.horario.fiable]
vacias = [e.horario.crudo for e in est if e.horario.fiable and not any(e.horario.tramos.values())]
ok = len(est) - len(no_fiables) - len(vacias)
print(f"parseadas con franjas : {ok}  ({100*ok/len(est):.1f}%)")
print(f"marcadas no fiables   : {len(no_fiables)}  ({100*len(no_fiables)/len(est):.1f}%)")
print(f"fiables pero vacias   : {len(vacias)}  <-- deberia ser 0")
print("\n=== no fiables mas frecuentes ===")
for c, n in collections.Counter(no_fiables).most_common(8):
    print(f"  {n:5}  {c!r}")
if vacias:
    print("\n=== FALLO: fiables sin franjas ===")
    for c, n in collections.Counter(vacias).most_common(10):
        print(f"  {n:5}  {c!r}")
