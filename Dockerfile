# Debian, y NO python:3.12-slim a proposito.
#
# sedeaplicaciones.minetur.gob.es solo acepta AES256-GCM-SHA384 (RSA estatico,
# sin forward secrecy) y, si el cliente no lo ofrece, cierra el TCP sin mandar
# alerta TLS: el handshake muere con SSLEOFError y el padron no carga.
# El Python oficial de Docker no ofrece ese cifrado; el de Debian si, que es el
# que usa el LXC de deploy/README.md. Comprobado: Debian 5/5, slim 0/5.
# Si algun dia el ministerio actualiza su TLS, esto puede volver a python:slim.
FROM debian:13-slim

ENV PYTHONUNBUFFERED=1
WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Dependencias primero (aprovecha la caché de capas). Venv como en el README:
# Debian marca el python del sistema como externally-managed (PEP 668).
COPY requirements.txt .
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt
ENV PATH=/opt/venv/bin:$PATH

# Código (el token NO se copia: va en /etc/gasolineras.env via env_file)
COPY bot.py ./
COPY gasolineras/ ./gasolineras/

# El bot no necesita root: solo sale a Internet y escribe su caché.
# (equivale al User=gasolineras de la unidad systemd del repo)
RUN groupadd --system gasolineras \
 && useradd --system --gid gasolineras --no-create-home gasolineras \
 && mkdir -p /var/lib/gasolineras \
 && chown gasolineras:gasolineras /var/lib/gasolineras
USER gasolineras

CMD ["python3", "bot.py"]
