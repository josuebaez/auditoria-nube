# Imagen del trabajador: Motor v3 fijado + capa 1, capa 2 y consolidación.
# Construir con build_push.sh (prepara la carpeta motor/ desde el zip).
FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MOTOR_DIR=/opt/motor PYTHONPATH=/opt/worker:/opt/motor/src \
    TRABAJO_DIR=/tmp/auditoria

RUN apt-get update \
 && apt-get install -y --no-install-recommends poppler-utils fonts-dejavu-core ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# 1. Motor (copiado tal cual del paquete) y su huella ANTES de parchar
COPY motor/ /opt/motor/
COPY auditor/huella.py /opt/worker/auditor/huella.py
RUN python /opt/worker/auditor/huella.py /opt/motor > /opt/motor/.huella \
 && pip install "/opt/motor" pikepdf \
 && echo "huella del Motor: $(cat /opt/motor/.huella)"

# 2. Parche para Python 3.11+ y prueba de arranque del CLI
COPY parche_motor.py /opt/worker/parche_motor.py
RUN python /opt/worker/parche_motor.py /opt/motor \
 && cd /opt/motor && FABRICA_DATA=/tmp/fabrica-prueba python cli.py rules > /tmp/reglas.txt && head -3 /tmp/reglas.txt

# 3. Trabajador
COPY requirements.txt /opt/worker/requirements.txt
RUN pip install -r /opt/worker/requirements.txt
COPY auditor/ /opt/worker/auditor/

RUN useradd --uid 10001 --create-home trabajador && mkdir -p /tmp/auditoria \
 && chown -R trabajador /tmp/auditoria
USER trabajador
WORKDIR /opt/worker
ENTRYPOINT ["python", "-m", "auditor.main"]
