#!/usr/bin/env bash
# Baut die drei Container. Aufruf aus dem Projektordner:  scripts/build.sh [präfix]
# Beispiel für AWS ECR:  scripts/build.sh 123456789012.dkr.ecr.eu-central-1.amazonaws.com/umgebung
set -euo pipefail
cd "$(dirname "$0")/.."
PREFIX="${1:-umgebung}"
TAG="${TAG:-1.1.0}"

docker build -f docker/preprocess.Dockerfile -t "${PREFIX}-preprocess:${TAG}" .
docker build -f docker/colmap.Dockerfile     -t "${PREFIX}-colmap:${TAG}" .
docker build -f docker/fvdb.Dockerfile       -t "${PREFIX}-fvdb:${TAG}" .

echo "Fertig: ${PREFIX}-preprocess:${TAG}, ${PREFIX}-colmap:${TAG}, ${PREFIX}-fvdb:${TAG}"
