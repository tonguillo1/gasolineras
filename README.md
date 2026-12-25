# gasolineras

Bot de Telegram que dice qué gasolinera te sale más barata **en tu zona** o **a lo
largo de un trayecto**, en **España y Francia**, con los datos abiertos oficiales
de cada país (Ministerio para la Transición Ecológica y DGCCRF).

```
🟢 1.469 €/L — PLENERGY
   a 5.7 km · ahorras 14.53 € / 50 L
   CARRETERA DEL MIG KM. 36, Hospitalet de Llobregat
   24 h
```

## De dónde salen los datos

Cada país es un padrón independiente con sus propias fuentes. Si uno falla, el
otro sigue funcionando. `GASOLINERAS_PAISES=es` desactiva Francia.

### España

Dos fuentes oficiales del mismo padrón, probadas en este orden:

1. **El fichero del geoportal del ministerio** —
   `https://geoportalgasolineras.es/resources/files/preciosEESS_es.xls`
   Excel 97, ~7,9 MB, unas 11.400 estaciones, actualizado cada hora. Es la
   fuente que se usa hoy. **Falla a rachas**: el 24/12/2026 dio 503 en 3 de 6
   peticiones seguidas, con 200 entre medias. Por eso cada descarga se reintenta
   dos veces (a los 2 y 5 s) antes de pasar a la siguiente fuente.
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

### Francia

Flujo oficial de [prix-carburants.gouv.fr](https://www.prix-carburants.gouv.fr/)
(DGCCRF, Licence Ouverte / Etalab 2.0). Unas 9.850 estaciones, de las que ~9.600
tienen algún precio vigente. El flujo no trae la marca: el nombre sale de
[OpenStreetMap](https://www.openstreetmap.org/copyright) (© colaboradores de
OpenStreetMap, ODbL), por el id oficial que OSM guarda en
`ref:FR:prix-carburants` o, si no, por la gasolinera más cercana a menos de
150 m. Se baja una vez a la semana (Overpass, ~8 MB) y se guarda en la caché;
si falla, el bot sigue con los nombres que tenga.

Fuentes de precios:

1. **`https://donnees.roulez-eco.fr/opendata/instantane`**: ZIP de ~1 MB con un
   XML de ~12 MB. Es el origen.
2. **Dataset v2 de `data.economie.gouv.fr`** (Opendatasoft), exportado en JSON
   pidiendo solo las columnas necesarias: ~1,8 MB comprimido. Se recolecta del
   anterior cada 10-15 min. Comprobado el 24/12/2026: las dos dan las mismas
   9.592 estaciones; 8 difieren en precio porque una copia era 24 min más nueva.

Diferencias con España que se notan en el bot:

| Rareza | Consecuencia |
|---|---|
| **No hay marca/rótulo** en los datos | Se muestran dirección y localidad, sin marca |
| Cada precio trae su fecha (`maj`); hay estaciones que dejan de actualizar | Se **descartan** los precios de más de 30 días (`GASOLINERAS_FR_MAX_DIAS`) y se avisa en la línea de los de más de 4 días. El 24/12/2026, 7.544 de 33.416 precios tenían más de una semana |
| La 95 habitual es **E10** (SP95-E10), no E5 | `/producto e10`. Solo ~2.700 estaciones venden SP95 (E5), frente a ~7.600 con E10 |
| `roulez-eco` sirve desde varios nodos con copias de distinta hora | En tres peticiones seguidas llegaron ficheros de las 19:20, 20:10 y 19:50 UTC. La fecha que muestra el bot es la del ZIP, así que se ve cuál ha tocado |
| Las horas son locales aunque el JSON diga `+00:00` | Coinciden al segundo con las del XML, que no llevan zona: se ignora el sufijo |
| Coordenadas en grados × 100.000 | `4277664` = 42,77664 |
| `automate-24-24` | Surtidor con tarjeta a cualquier hora: se considera abierta siempre |

⚠️ **El 31 % de las estaciones francesas sale con horario ⚪ (desconocido)**,
frente al 4,5 % en España. No es un fallo del parser: 1.493 declaran los 7 días
abiertos sin ninguna hora, 1.242 no declaran horario y 248 se declaran cerradas
todos los días pese a tener precios vigentes. Como en España, no se descartan:
se marcan como dudosas.

### Cómo se elige de dónde salen los datos

En tres fases, y en este orden:

1. **Copia local aún fresca** (menos de 30 min), para no bajar 8 MB en cada consulta.
2. **Descarga en vivo**, fuente por fuente, con dos reintentos ante 5xx o fallo de red.
3. **Último recurso**: la copia local *más reciente de cualquier fuente*, sea de
   cuándo sea. Si sus datos tienen más de 2 h, el bot lo dice con un 🛑. Una
   copia de hace media hora no se anuncia: es tan buena como la descarga.

Esto es por país. Los avisos solo salen para los países que aparecen en la
respuesta: buscar en Rubí no avisa de que los datos de Francia sean viejos.

La fase 3 va al final, y no fuente por fuente, por un fallo concreto: cuando el
REST murió, su copia local de dos semanas antes bastaba para servirse **sin
intentar siquiera** la otra fuente, y el bot daba precios viejos como si fueran
de hoy.

Para ver qué está pasando, `/diag` en Telegram o, en el servidor:

```bash
python3 -m gasolineras.diagnostico
```

Dice, país por país y fuente por fuente, si se puede descargar, qué edad tienen
los datos y qué copia local hay guardada. Sale con código 1 si algún país está
sirviendo una copia o no tiene datos.

## Uso

Manda tu **ubicación** por Telegram y devuelve las más baratas alrededor. Con
ubicación en tiempo real contesta una vez, al compartirla; las actualizaciones
posteriores (Telegram las manda como mensajes editados) se ignoran.

| Comando | Qué hace |
|---|---|
| (ubicación) | Las 5 más baratas en tu radio |
| `/ruta Barcelona a Lleida` | Las más baratas a lo largo del camino. Admite lugares de España, Francia y Andorra |
| `/producto goa` | `g95` `e10` `g98` `goa` `goa+` `glp` `e85` `gnc` `adblue`. En Francia solo hay `g95` `e10` `g98` `goa` `glp` `e85` |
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

Todo esto (España) está verificado contra el servicio real (26/10/2026) y es la razón de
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

Cobertura (24/12/2026): 95,5 % de las estaciones con franjas utilizables, 4,5 %
marcadas no fiables, 0 que el parser acepte y deje sin horario.

Los horarios son **hora peninsular**, no la del servidor: un LXC en UTC desplazaría
el filtro. Por eso nunca se usa `datetime.now()` a secas, sino
`horarios.ahora()` con `ZoneInfo("Europe/Madrid")`.

## Limitaciones conocidas

- **Canarias**: el filtro de apertura usa hora peninsular. Allí va una hora
  desplazado. Habría que resolverlo por provincia. Francia continental comparte
  zona horaria con la península; Córcega también. Los territorios de ultramar
  no aparecen en el flujo francés.
- **Andorra y Portugal no tienen datos**: no hay un flujo abierto equivalente
  integrado. `/ruta` puede empezar o acabar en Andorra, pero no verás sus precios.
- **Comparar entre países solo vale si los dos están al día**. Si España lleva
  horas en copia local y Francia no, la mezcla engaña. El aviso de antigüedad
  sale por país precisamente para eso.
- **`/ruta` depende del servidor público de demostración de OSRM**, que no tiene
  SLA. Si se cae, el comando falla; el resto del bot sigue funcionando. Para uso
  intensivo, levantar OSRM propio u openrouteservice con clave.
- **Sin histórico**: solo se ve la foto actual. Guardar los snapshots permitiría
  responder "¿está caro hoy?"; no está hecho.
- Los precios son los que **declara cada estación** al ministerio. Un error de
  declaración se propaga tal cual. Tampoco recogen descuentos de cliente
  (tarjeta de socio, Esclat/Bonpreu, Repsol Waylet...): el padrón lleva el PVP,
  así que el cartel de la estación puede ser más bajo de lo que se ve aquí.
- **Los servicios oficiales se caen con cierta frecuencia** (503). Cuando pasa,
  se reintenta, después se sirve la última copia local y, si tiene más de 2 h,
  el mensaje lo avisa en la primera línea. Una respuesta que no pase la
  validación de su formato nunca sobrescribe la copia buena.

## Tests

`test_extremo.py` levanta el bot real (`bot.construir`) contra una API de
Telegram falsa local (`tests/falso_telegram.py`), que valida el HTML como
Telegram, y le manda ubicaciones, ubicaciones en tiempo real, comandos editados
y usuarios no autorizados. No necesita red ni token.

```bash
for t in tests/test_*.py; do python3 "$t" || break; done
python3 tests/cobertura.py      # usa las copias de la cache de los dos países
```

`cobertura.py` no es un test unitario: pasa el parser por todos los horarios
reales descargados y cuenta cuántos no reconoce.
