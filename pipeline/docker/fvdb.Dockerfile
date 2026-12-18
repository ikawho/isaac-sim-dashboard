# syntax=docker/dockerfile:1
# Stufe fvdb "Umgebung berechnen" und "Ergebnis exportieren": fVDB Reality Capture 0.4.0.
#
# Fest gepinnter, aufeinander abgestimmter Software-Stand:
#   Basis     nvidia/cuda:12.8.0-cudnn-runtime-ubuntu22.04, per Digest gepinnt (Python 3.10)
#   PyTorch   torch 2.10.0, torchvision 0.25.0 (CUDA 12.8)
#   fVDB      fvdb-core 0.4.2+pt210.cu128, fvdb-reality-capture 0.4.0
#   pip       pip 25.0.1, setuptools 75.8.0, wheel 0.45.1
# Voraussetzung auf dem Host: NVIDIA-Treiber ab 570 (CUDA 12.8).
#
#   docker build -f docker/fvdb.Dockerfile -t umgebung-fvdb .
#   docker run --rm --gpus all --shm-size=8g -v /pfad/zum/job:/job umgebung-fvdb
#
# Die installierte Paketliste steht im Image unter /opt/fvdb-python-packages.txt. Um auch alle indirekten Pakete
# festzuschreiben, diese Liste als requirements/fvdb-constraints.txt übernehmen (siehe Kommentar dort).

ARG CUDA_IMAGE=nvidia/cuda:12.8.0-cudnn-runtime-ubuntu22.04@sha256:dab70d0872e15703b3ac7617471206902f6972007a9f514ca2eab8476863fbfd
FROM ${CUDA_IMAGE}

ARG PIP_VERSION=25.0.1
ARG SETUPTOOLS_VERSION=75.8.0
ARG WHEEL_VERSION=0.45.1
ARG TORCH_VERSION=2.10.0
ARG TORCHVISION_VERSION=0.25.0
ARG TORCH_INDEX=https://download.pytorch.org/whl/cu128
ARG FVDB_CORE_VERSION=0.4.2+pt210.cu128
ARG FVDB_RC_VERSION=0.4.0
ARG FVDB_INDEX=https://d36m13axqqhiit.cloudfront.net/simple

# Systempakete (Compiler für Python-Pakete, die nur als Quellpaket vorliegen; Grafik-Bibliotheken für OpenCV)
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 \
        python3-dev \
        python3-venv \
        git \
        build-essential \
        cmake \
        ninja-build \
        libgl1 \
        libglib2.0-0 \
        libvulkan1 \
        ca-certificates \
 && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv /opt/venv
ENV PATH=/opt/venv/bin:${PATH}
RUN pip install --no-cache-dir --upgrade \
        "pip==${PIP_VERSION}" "setuptools==${SETUPTOOLS_VERSION}" "wheel==${WHEEL_VERSION}"

# 1) PyTorch für CUDA 12.8, nur aus dem PyTorch-Index
RUN pip install --no-cache-dir \
        "torch==${TORCH_VERSION}" "torchvision==${TORCHVISION_VERSION}" \
        --index-url "${TORCH_INDEX}"

# 2) sam2 1.1.0 (Abhängigkeit von fVDB Reality Capture) gibt es nur als Quellpaket. Ohne CUDA-Erweiterung und ohne
#    Build-Isolation bauen, sonst lädt pip nur für den Build ein zweites PyTorch herunter. Ergebnis wie bei einer
#    normalen Installation in einem Runtime-Image: sam2 ohne kompilierte Erweiterung. Seine Abhängigkeiten
#    installiert Schritt 3.
RUN SAM2_BUILD_CUDA=0 pip install --no-cache-dir --no-build-isolation --no-deps "sam2==1.1.0"

# 3) fVDB (vorgebaute Wheels vom fVDB-Paketindex) mit allen übrigen Abhängigkeiten. torch/torchvision werden
#    mitgenannt, damit pip sie nicht ersetzt.
COPY requirements/fvdb-constraints.txt /tmp/constraints.txt
RUN pip install --no-cache-dir -c /tmp/constraints.txt \
        "fvdb-core==${FVDB_CORE_VERSION}" \
        "fvdb-reality-capture==${FVDB_RC_VERSION}" \
        "sam2==1.1.0" \
        "torch==${TORCH_VERSION}" "torchvision==${TORCHVISION_VERSION}" \
        --extra-index-url "${FVDB_INDEX}" \
 && pip check \
 && pip freeze --all > /opt/fvdb-python-packages.txt \
 && python -c "import torch; print('torch', torch.__version__, 'cuda', torch.version.cuda); assert torch.version.cuda == '12.8'"

# fVDB legt bei jedem Training die LPIPS-Metrik an und lädt dafür Gewichte nach: AlexNet über torchvision
# (nach TORCH_HOME) und die LPIPS-Schichten von fVDB (in das Paketverzeichnis). Hier vorab laden, damit der
# Container zur Laufzeit kein Internet braucht und auch ohne Root-Rechte läuft.
ENV TORCH_HOME=/opt/torch
RUN python -c "from fvdb_reality_capture.radiance_fields._private.lpips import LPIPSLoss; LPIPSLoss(backbone='alex')" \
 && ls /opt/torch/hub/checkpoints/alexnet-*.pth \
 && python -c "from fvdb_reality_capture.foundation_models.config import get_pretrained_weights_path as p; assert (p() / 'alex.pth').is_file()" \
 && chmod -R a+rX /opt/torch

WORKDIR /app
COPY umgebung /app/umgebung
ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    UMGEBUNG_JOB_DIR=/job

# Prüfung beim Bauen: alle von der Stufe verwendeten fVDB-Klassen sind vorhanden (der Import geht ohne GPU).
RUN python -c "from umgebung.fvdb_stage.run import fvdb_api; fvdb_api(); print('fVDB-API ok')"

# Lauffähig unter jeder Benutzer-ID (docker run --user …): PyTorch fragt beim Import nach dem Benutzernamen
# (getpass.getuser) und bricht ab, wenn die ID im Image nicht eingetragen ist. Mit USER und HOME aus der
# Umgebung entfällt die Abfrage. Steht am Ende, damit ein Neubau die großen Schichten aus dem Cache nimmt.
ENV USER=umgebung \
    HOME=/tmp

ENTRYPOINT ["python", "-m", "umgebung.fvdb_stage"]
