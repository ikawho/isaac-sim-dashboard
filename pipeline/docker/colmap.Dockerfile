# syntax=docker/dockerfile:1
# Stufe colmap "Kamerapositionen berechnen": offizielles COLMAP-Image, per Digest fest gepinnt.
#
#   colmap/colmap@sha256:b809882552887b6471094dcadd2f2eb01656b010663564c43a5e7f04c0a08f2f
#   = COLMAP 4.2.0.dev0, Commit fff58c7 vom 23.07.2026, mit CUDA 12.9.1, Ubuntu 24.04
# COLMAP wird nicht neu gebaut. Dazu kommen nur Python (Steuerung, pycolmap zum Lesen) und der Vokabelbaum.
# Voraussetzung auf dem Host: NVIDIA-Treiber ab 575 (CUDA 12.9).
#
#   docker build -f docker/colmap.Dockerfile -t umgebung-colmap .
#   docker run --rm --gpus all -v /pfad/zum/job:/job umgebung-colmap

ARG COLMAP_IMAGE=colmap/colmap@sha256:b809882552887b6471094dcadd2f2eb01656b010663564c43a5e7f04c0a08f2f
FROM ${COLMAP_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 \
        python3-venv \
        ca-certificates \
        curl \
 && rm -rf /var/lib/apt/lists/*

# Vokabelbaum für die Schleifenerkennung beim sequentiellen Matching. Liegt im Image, damit zur Laufzeit
# kein Internetzugang nötig ist. URL und Prüfsumme aus COLMAP src/colmap/retrieval/resources.h (Commit fff58c7).
ARG VOCAB_TREE_URL=https://github.com/colmap/colmap/releases/download/3.11.1/vocab_tree_faiss_flickr100K_words256K.bin
ARG VOCAB_TREE_SHA256=96ca8ec8ea60b1f73465aaf2c401fd3b3ca75cdba2d3c50d6a2f6f760f275ddc
RUN mkdir -p /opt/colmap \
 && curl -fsSL -o /opt/colmap/vocab_tree_faiss_flickr100K_words256K.bin "${VOCAB_TREE_URL}" \
 && echo "${VOCAB_TREE_SHA256}  /opt/colmap/vocab_tree_faiss_flickr100K_words256K.bin" | sha256sum -c -

# Python für die Steuerung. pycolmap 4.2.0 liest nur (Modelle, Kennzahlen, Kameras); es hat dasselbe Datei- und
# Datenbankformat wie der Snapshot. Geschrieben wird ausschließlich mit dem COLMAP-Programm des Images.
COPY requirements/colmap.txt /tmp/requirements.txt
RUN python3 -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt \
 && test -x /usr/local/bin/colmap

WORKDIR /app
COPY umgebung /app/umgebung
ENV PATH=/opt/venv/bin:${PATH} \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    UMGEBUNG_JOB_DIR=/job \
    COLMAP_BIN=colmap \
    COLMAP_VOCAB_TREE=/opt/colmap/vocab_tree_faiss_flickr100K_words256K.bin

RUN python -c "import pycolmap, umgebung.colmap_stage.run; print('pycolmap', pycolmap.__version__)"

ENTRYPOINT ["python", "-m", "umgebung.colmap_stage"]
