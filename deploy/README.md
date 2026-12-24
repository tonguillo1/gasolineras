# Despliegue en un LXC de Proxmox

Contenedor Debian 12 sin privilegios, 512 MB de RAM y 2 GB de disco sobran.
El proceso se queda en unos 100-150 MB con el padron nacional en memoria.

## Como llega el codigo al contenedor

El repositorio es **privado**, asi que `git clone` dentro del LXC pediria
credenciales. Para no meter un token de GitHub en el contenedor, se copia el
codigo desde una maquina que ya tenga acceso al repo:

```bash
# en la maquina que ya tiene acceso a GitHub (no en el LXC)
git clone https://github.com/tonguillo1/gasolineras /tmp/gasolineras
tar -czf /tmp/gasolineras.tar.gz -C /tmp --exclude='.git' gasolineras

# desde el host Proxmox, al contenedor <CTID>
pct push <CTID> /tmp/gasolineras.tar.gz /tmp/gasolineras.tar.gz
pct exec <CTID> -- tar -xzf /tmp/gasolineras.tar.gz -C /opt
pct exec <CTID> -- mv /opt/gasolineras /opt/gasolineras.tmp
```

Las alternativas, si prefieres actualizar con `git pull` desde dentro:

- **Deploy key de solo lectura**: genera una clave en el LXC
  (`ssh-keygen -t ed25519 -N ''`), anadela en *Settings → Deploy keys* del repo
  sin permiso de escritura, y clona por SSH. Es la opcion limpia para un
  servicio que quieras actualizar solo.
- **Hacer publico el repositorio**: no hay nada sensible en el codigo (el token
  vive en `/etc/gasolineras.env`, que esta en `.gitignore`), pero es tu decision.

## Instalacion

```bash
# en el LXC
apt update && apt install -y python3 python3-venv

adduser --system --group --home /opt/gasolineras gasolineras
# (el codigo ya esta en /opt/gasolineras por el paso anterior)
cd /opt/gasolineras
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# token y permisos
cp .env.example /etc/gasolineras.env
chmod 600 /etc/gasolineras.env
$EDITOR /etc/gasolineras.env        # TELEGRAM_TOKEN y GASOLINERAS_ALLOWED_IDS

chown -R gasolineras:gasolineras /opt/gasolineras
install -m 644 deploy/gasolineras-bot.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now gasolineras-bot
journalctl -u gasolineras-bot -f
```

## Actualizar

```bash
cd /opt/gasolineras
git pull
.venv/bin/pip install -r requirements.txt          # ojo: xlrd es necesario
sudo -u gasolineras .venv/bin/python -m gasolineras.diagnostico
systemctl restart gasolineras-bot
```

El diagnóstico antes de reiniciar dice si el contenedor llega a las fuentes y de
cuándo son los datos. Si imprime `copia local` en vez de `descarga: OK`, el bot
va a servir precios viejos y hay que resolver eso primero: casi siempre es que
falta `xlrd` o que el contenedor no sale a `geoportalgasolineras.es`. El
geoportal además falla a rachas (503): si el diagnóstico dice FALLA una vez,
repítelo antes de tocar nada.

## Cosas a tener en cuenta

- **No hace falta cron.** El bot se refresca solo cada 30 min en segundo plano.
  El ministerio publica cada hora y Francia cada 10 min.
- **No necesita puertos abiertos ni TLS**: habla con Telegram por *long polling*,
  conexion saliente. No expongas nada.
- **Salida a Internet necesaria**: `geoportalgasolineras.es` (precios de
  España), `donnees.roulez-eco.fr` y `data.economie.gouv.fr` (Francia),
  `api.telegram.org` y, para `/ruta`, `router.project-osrm.org` y
  `nominatim.openstreetmap.org`. `sedeaplicaciones.minetur.gob.es` solo hace
  falta si algún día vuelve el servicio REST de respaldo. Si filtras la salida
  del contenedor, **añade los dos hosts franceses antes de actualizar**; si no,
  Francia saldrá sin datos (España sigue funcionando).
- `MemoryMax=400M` corta por lo sano si algo se desmadra. Medido con España y
  Francia cargadas y dos recargas seguidas: pico de ~160 MB de RSS. Hay margen.
- Este bot no es critico: no lo metas en el mismo contenedor que nada de
  produccion.
- El token va en `/etc/gasolineras.env` con permisos 600, nunca en el
  repositorio ni en la linea de comandos (quedaria en el historial del shell).
- Hasta el commit `37c179d` httpx escribia en el log la URL de cada peticion a
  Telegram, **con el token dentro**. Si el bot corrio con una version anterior,
  el token esta en el journal (o en `docker logs`): **revocalo en @BotFather**
  (`/revoke`), pon el nuevo en `/etc/gasolineras.env` y reinicia. Bajar el nivel
  de log no borra lo ya escrito.
