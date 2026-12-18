# syntax=docker/dockerfile:1
# Stufe preprocess "Aufnahmen vorbereiten" (nur CPU):
# Video-Frames, Unschärfefilter, Fotos, 360°-Bilder/-Videos -> Perspektivansichten, Masken, Rig-Konfiguration.
#
#   docker build -f docker/preprocess.Dockerfile -t umgebung-preprocess .
#   docker run --rm -v /pfad/zum/job:/job umgebung-preprocess

FROM python:3.12-slim

# ffmpeg dekodiert alle Videos (inkl. HEVC, Rotations-Metadaten, HDR-Tonemapping über zscale)
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

COPY requirements/preprocess.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

WORKDIR /app
COPY umgebung /app/umgebung
ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    UMGEBUNG_JOB_DIR=/job

ENTRYPOINT ["python", "-m", "umgebung.preprocess"]
