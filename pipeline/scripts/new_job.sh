#!/usr/bin/env bash
# Legt aus einem Ordner mit Fotos/Videos einen Job-Ordner an: Dateien nach input/media/ kopieren,
# input/manifest.json schreiben. 360°-Aufnahmen werden am Seitenverhältnis 2:1 erkannt.
#   scripts/new_job.sh /pfad/zum/datensatz /pfad/zum/job [auto|perspective|equirectangular]
# Schnelltest mit weniger Trainingsschritten:  STEPS=15000 scripts/new_job.sh ...
# Braucht das Image umgebung-preprocess (scripts/build.sh). Der Datensatz-Ordner wird nur gelesen.
set -euo pipefail
SRC="$(cd "${1:?Datensatz-Ordner angeben}" && pwd)"
JOB_ARG="${2:?Job-Ordner angeben}"
PROJECTION="${3:-auto}"
PREFIX="${PREFIX:-umgebung}"
TAG="${TAG:-1.1.0}"

mkdir -p "${JOB_ARG}"
JOB="$(cd "${JOB_ARG}" && pwd)"
case "${JOB}/" in
  "${SRC}/"*) echo "Der Job-Ordner darf nicht im Datensatz-Ordner liegen." >&2; exit 2 ;;
esac

EXTRA=()
if [ -n "${STEPS:-}" ]; then EXTRA+=(--step-budget "${STEPS}"); fi

docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -e USER=umgebung \
  -v "${SRC}:/data:ro" -v "${JOB}:/job" \
  --entrypoint python "${PREFIX}-preprocess:${TAG}" \
  -m umgebung.tools.new_job --source /data --source-name "$(basename "${SRC}")" \
  --job-dir /job --job-id "$(basename "${JOB}")" \
  --projection "${PROJECTION}" "${EXTRA[@]}"
