# gasolineras

Bot de Telegram que dice qué gasolinera te sale más barata **en tu zona** o **a lo
largo de un trayecto**, con los datos abiertos del Ministerio para la Transición
Ecológica.

```
🟢 1.469 €/L — PLENERGY
   a 5.7 km · ahorras 14.53 € / 50 L
   CARRETERA DEL MIG KM. 36, Hospitalet de Llobregat
   24 h
```

## De dónde salen los datos

Dos fuentes oficiales del mismo padrón, probadas en este orden:

1. **El fichero del geoportal del ministerio** —
   `https://geoportalgasolineras.es/resources/files/preciosEESS_es.xls`
   Excel 97, ~7,9 MB, unas 11.400 estaciones, actualizado cada hora. Es la
   fuente que se usa hoy.
2. **El servicio REST de la sede**, que era el original. En diciembre de 2026
   dejó de responder: devuelve 503 en todas sus rutas, `/Help` incluida,
   mientras la raíz del host sigue dando 200. El ministerio está moviendo
   `minetur.gob.es` a `serviciosmin.gob.es` (`sede.minetur.gob.es` ya redirige,
   y el geoportal declara su sede en `energia.serviciosmin.gob.es`), así que
   puede volver en otra dirección. Se conserva como respaldo: si vuelve, el bot
   lo aprovecha sin tocar nada.

Los visores de prensa que circulan (Datadista y compañía) pintan este mismo
padrón, pero **no sirven como fuente**: preprocesan en su backend y publican un
fichero propio que responde 403 si lo pides desde fuera.

### Cómo se elige de dónde salen los datos

En tres fases, y en este orden:

1. **Copia local aún fresca** (menos de 30 min), para no bajar 8 MB en cada consulta.
2. **Descarga en vivo**, fuente por fuente.
3. **Último recurso**: la copia local *más reciente de cualquier fuente*, sea de
   cuándo sea, y el bot lo dice en el mensaje con un 🛑.

La fase 3 va al final, y no fuente por fuente, por un fallo concreto: cuando el
REST murió, su copia local de dos semanas antes bastaba para servirse **sin
intentar siquiera** la otra fuente, y el bot daba precios viejos como si fueran
de hoy.

Para ver qué está pasando, `/diag` en Telegram o, en el servidor:

```bash
python3 -m gasolineras.diagnostico
```

Dice, fuente por fuente, si se puede descargar, qué edad tienen los datos y qué
copia local hay guardada. Sale con código 1 si se está sirviendo una copia.

## Uso

Manda tu **ubicación** por Telegram y devuelve las más baratas alrededor.

| Comando | Qué hace |
|---|---|
| (ubicación) | Las 5 más baratas en tu radio |
| `/ruta Barcelona a Lleida` | Las más baratas a lo largo del camino |
| `/producto goa` | `g95` `g98` `goa` `goa+` `glp` `gnc` `adblue` |
| `/radio 15` | Radio de búsqueda en km |
| `/abiertas` | Alternar si se descartan las cerradas |
| `/orden precio` | Ordenar solo por precio, sin descontar el desvío |
| `/diag` | De dónde salen los datos y de cuándo son |
| `/ajustes` | Ver la configuración actual |

El ranking por cercanía **descuenta lo que cuesta el desvío** (ida y vuelta a
6,5 L/100 km, repartido sobre un depósito de 50 L), para no mandarte 12 km a
ahorrar dos céntimos. En trayecto no se descuenta: el camino ya lo haces.

En la práctica eso significa que una estación a 8 km necesita ser unos **3
céntimos/L más barata** que una a 1 km para adelantarla. Cuando la primera de la
lista no es la del precio más bajo, el bot lo dice y recuerda `/orden precio`.
Con `/orden precio` manda el precio y nada más.

## Instalación

Despliegue en LXC con systemd: **[`deploy/README.md`](deploy/README.md)**.
No necesita puertos abiertos, ni TLS, ni cron.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # incluye xlrd
export TELEGRAM_TOKEN=...          # de @BotFather
export GASOLINERAS_ALLOWED_IDS=... # tu ID de @userinfobot, recomendado
.venv/bin/python bot.py
```

## Rarezas de la fuente, por si tocas el código

Todo esto está verificado contra el servicio real (26/10/2026) y es la razón de
que `fuente.py` y `horarios.py` parezcan más complicados de lo necesario:

| Rareza | Consecuencia |
|---|---|
| Decimal con **coma**, campo vacío = producto no servido | Normalización obligatoria |
| Hay estaciones sin coordenadas | Se descartan: no sirven para buscar por cercanía |
| Las columnas de precio se llaman distinto en cada fuente | `Precio gasóleo A` en el XLS, `Precio Gasoleo A` en el REST: se normalizan (minúsculas, sin tildes) antes de mapearlas |
| El XLS empieza con filas de metadatos antes de la cabecera | La cabecera se busca, no se da por fija |
| El REST necesita barra final | Sin ella responde **404 con HTML**, no JSON |
| Las respuestas del REST traen **BOM UTF-8** | `json.loads` falla sin `utf-8-sig` |
| `/Listados/Provincias/` devuelve **`IDPovincia`** (typo en origen) | Pero dentro de la estación el campo sí es `IDProvincia` |

### Horarios

El campo `Horario` no está documentado. El parser se derivó inspeccionando las
1.165 cadenas distintas de los 11.380 registros nacionales:

- `L-D: 24H` en 5.162 registros. Días en castellano, **`X` es miércoles**.
- Franjas partidas con ` y `: `09:00-14:00 y 16:00-19:00`.
- Horas sin cero inicial: `7:00-22:00`.
- Fin `00:00` significa medianoche del día siguiente, no franja nula.
- 14 franjas cruzan medianoche (`06:00-02:00`) y arrastran al día siguiente.
- **477 estaciones declaran un solo día** (`L: 06:00-22:00`), repartidas por 50 de
  las 52 provincias. Que abran solo los lunes es inverosímil: es ruido de
  declaración en origen. No se pueden arreglar, pero tampoco tratarlas como
  cerradas, así que se marcan **no fiables** (⚪) y nunca se descartan.

Cobertura actual: 95,7 % de las estaciones con franjas utilizables, 4,3 % marcadas
no fiables, 0 que el parser acepte y deje sin horario.

Los horarios son **hora peninsular**, no la del servidor: un LXC en UTC desplazaría
el filtro. Por eso nunca se usa `datetime.now()` a secas, sino
`horarios.ahora()` con `ZoneInfo("Europe/Madrid")`.

## Limitaciones conocidas

- **Canarias**: el filtro de apertura usa hora peninsular. Allí va una hora
  desplazado. Habría que resolverlo por provincia.
- **`/ruta` depende del servidor público de demostración de OSRM**, que no tiene
  SLA. Si se cae, el comando falla; el resto del bot sigue funcionando. Para uso
  intensivo, levantar OSRM propio u openrouteservice con clave.
- **Sin histórico**: solo se ve la foto actual. Guardar los snapshots permitiría
  responder "¿está caro hoy?"; no está hecho.
- Los precios son los que **declara cada estación** al ministerio. Un error de
  declaración se propaga tal cual. Tampoco recogen descuentos de cliente
  (tarjeta de socio, Esclat/Bonpreu, Repsol Waylet...): el padrón lleva el PVP,
  así que el cartel de la estación puede ser más bajo de lo que se ve aquí.
- **El servicio del ministerio se cae con cierta frecuencia** (503 desde su
  IIS). Cuando pasa, se sirve la última copia local y, si tiene más de 2 h, el
  mensaje lo avisa en la primera línea. Una respuesta que no sea un JSON válido
  con `ResultadoConsulta: OK` nunca sobrescribe la copia buena.

## Tests

```bash
python3 tests/test_horarios.py
python3 tests/test_geo.py
python3 tests/test_fuente.py
python3 tests/cobertura.py '~/.cache/gasolineras/*EstacionesTerrestres%2F.json'
```

`cobertura.py` no es un test unitario: pasa el parser por todos los horarios
reales descargados y cuenta cuántos no reconoce.
