#!/usr/bin/env bash
# Führt die Pipeline für einen Job-Ordner lokal aus: preprocess -> colmap -> fvdb.
#   scripts/run_job.sh /pfad/zum/job [präfix]
# Nur einzelne Stufen (z. B. nach einer Änderung der Trainingsoptionen):  STAGES=fvdb scripts/run_job.sh ...
# Der Job-Ordner braucht input/manifest.json und input/media/ (scripts/new_job.sh legt beides an).
# Die Container laufen mit der eigenen Benutzer-ID, die Ergebnisse gehören also dem aufrufenden Benutzer.
# Exit-Code der fehlgeschlagenen Stufe: 1 technisch, 2 Aufnahmen/Eingabe, 3 abgebrochen.
set -euo pipefail
JOB="$(cd "${1:?Job-Ordner angeben}" && pwd)"
PREFIX="${2:-umgebung}"
TAG="${TAG:-1.1.0}"
STAGES="${STAGES:-preprocess colmap fvdb}"
# USER und HOME mitgeben: Die eigene Benutzer-ID gibt es in den Images nicht, PyTorch fragt sonst nach dem Namen.
USER_ARGS=(--user "$(id -u):$(id -g)" -e HOME=/tmp -e USER=umgebung)
GPU_ARGS=(--gpus all)

run() {
  local name="$1"; shift
  echo "=== ${name} ($(date +%H:%M:%S)) ==="
  set +e
  docker run --rm "${USER_ARGS[@]}" "$@" -v "${JOB}:/job" "${PREFIX}-${name}:${TAG}"
  local code=$?
  set -e
  if [ "${code}" -ne 0 ]; then
    echo "Stufe ${name} fehlgeschlagen (Exit ${code}). Details: ${JOB}/output/result.json, ${JOB}/logs/" >&2
    exit "${code}"
  fi
}

for stage in ${STAGES}; do
  case "${stage}" in
    preprocess) run preprocess ;;
    colmap)     run colmap "${GPU_ARGS[@]}" ;;
    fvdb)       run fvdb "${GPU_ARGS[@]}" --shm-size=8g ;;
    *) echo "Unbekannte Stufe: ${stage}" >&2; exit 2 ;;
  esac
done
echo "Fertig ($(date +%H:%M:%S)): ${JOB}/output/scene.ply"
