#!/bin/bash
# Pipeline job machine (see src/pipeline.py): runs ONE job of pipeline and then
# shuts down, which terminates the machine (InstanceInitiatedShutdownBehavior=terminate).
# Placeholders __...__ are filled in by pipeline.py. Like userdata.sh it gets its S3 keys from the
# credential broker (creds.py); those keys only reach this user's files and this job's folder.
set -uo pipefail
mkdir -p /opt/isaac
cat > /opt/isaac/env <<'EOF'
OWNER="__OWNER__"
BUCKET="__BUCKET__"
REGION="__REGION__"
JOB="__JOB__"
PROJECT="__PROJECT__"
IMAGE_PREFIX="__IMAGE_PREFIX__"
IMAGE_TAG="__IMAGE_TAG__"
export AWS_CONFIG_FILE=/opt/isaac/aws-config AWS_SDK_LOAD_CONFIG=1   # S3 keys from creds.py
EOF
__CREDS_SETUP__
source /opt/isaac/env
export AWS_DEFAULT_REGION="$REGION" HOME=/root
J="s3://$BUCKET/pipeline/$OWNER/$JOB"
W=/opt/job                       # on the machine's own disk
SRC="$W/src" JOBDIR="$W/job"
LOG=/var/log/pipeline-job.log
CANCELLED="$W/.cancelled"
mkdir -p "$SRC" "$JOBDIR"
exec > >(tee -a "$LOG") 2>&1
echo "===== pipeline job $JOB $(date -Is)"

# status <phase> <detail> [code] [hint]: the machine's own steps, read by the dashboard (status.json)
status() {
  python3 -c 'import json,sys,time; print(json.dumps({"phase":sys.argv[1],"detail":sys.argv[2],"code":sys.argv[3] or None,"hint":sys.argv[4] or None,"ts":int(time.time())}))' \
    "$1" "$2" "${3:-}" "${4:-}" | aws s3 cp - "$J/status.json" --content-type application/json --only-show-errors || true
}
push() {   # log, progress and result to S3, so the dashboard can show them
  tail -n 500 "$LOG" | aws s3 cp - "$J/machine.log" --content-type text/plain --only-show-errors >/dev/null 2>&1 || true
  [ -f "$JOBDIR/progress.jsonl" ] && aws s3 cp "$JOBDIR/progress.jsonl" "$J/progress.jsonl" --only-show-errors >/dev/null 2>&1
  [ -f "$JOBDIR/output/result.json" ] && aws s3 cp "$JOBDIR/output/result.json" "$J/output/result.json" --only-show-errors >/dev/null 2>&1
  return 0
}
cancel_requested() { aws s3 ls "$J/cancel" >/dev/null 2>&1; }

# Every 15 s: copy log and progress; if the user cancelled, stop the running stage. The pipeline
# then writes "cancelled" itself (SIGTERM, contract: at most ~10 s).
(
  while true; do
    push
    if [ ! -f "$CANCELLED" ] && cancel_requested; then
      echo "Cancel requested by the user"
      touch "$CANCELLED"
      docker ps -q --filter label=umgebung-job | xargs -r docker kill --signal TERM
    fi
    sleep 15
  done
) &
LOOP=$!
finish() {
  kill "$LOOP" 2>/dev/null
  push
  echo "===== done $(date -Is), shutting down"
  push
  sync
  shutdown -h now
}
trap finish EXIT
fail() { echo "FAILED: $1"; status failed "$1" "${2:-}" "${3:-}"; exit 1; }
stop_if_cancelled() { [ -f "$CANCELLED" ] && { status cancelled "Cancelled by the user."; exit 0; }; return 0; }
set -x

# ---- 1. Docker and GPU driver (the COLMAP image needs CUDA 12.9, i.e. driver 575 or newer)
status setup "Checking the GPU"
for i in $(seq 60); do docker info >/dev/null 2>&1 && break; sleep 5; done
DRIVER=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -n1)
[ -n "$DRIVER" ] || fail "No NVIDIA GPU or driver found on the machine." TOOL_MISSING
[ "${DRIVER%%.*}" -ge 575 ] || fail "The NVIDIA driver $DRIVER is too old; the pipeline needs 575 or newer." \
  GPU_DRIVER_TOO_OLD "Ask the administrator to use a newer Deep Learning AMI (parameter AmiId)."
stop_if_cancelled

# ---- 2. Images from ECR (pull rights come from the machine's own role, not from the S3 keys)
status pulling "Downloading the pipeline images"
REGISTRY="${IMAGE_PREFIX%%/*}"
for i in 1 2 3; do
  AWS_CONFIG_FILE=/dev/null aws ecr get-login-password --region "$REGION" \
    | docker login --username AWS --password-stdin "$REGISTRY" && break
  sleep 10
done
for stage in preprocess colmap fvdb convert; do
  timeout 3600 docker pull --quiet "$IMAGE_PREFIX-$stage:$IMAGE_TAG" || fail "Could not download the image $stage." TOOL_MISSING
  stop_if_cancelled
done

# ---- 3. Recordings from the user's files
status preparing "Copying the recordings"
aws s3 cp "$J/job.json" "$W/job.json" --only-show-errors || fail "The job description is missing."
read_job() { python3 -c 'import json,sys; v=json.load(open(sys.argv[1])).get(sys.argv[2]); print("" if v is None else v)' "$W/job.json" "$1"; }
FOLDER=$(read_job folder) NAME=$(read_job name) PROJECTION=$(read_job projection) STEPS=$(read_job steps)
RESULT=$(read_job resultFolder) OUTPUT=$(read_job output)
[ -n "$OUTPUT" ] || OUTPUT=ply
aws s3 sync "s3://$BUCKET/users/$OWNER/$FOLDER" "$SRC/" --only-show-errors --exclude ".isaac-sync" \
  || fail "Could not copy the recordings from My files."
stop_if_cancelled

# Job folder with the pipeline's own tool: recognises 360° shots (2:1) and skips unusable files.
EXTRA=()
[ -n "$STEPS" ] && EXTRA+=(--step-budget "$STEPS")
OUT=$(docker run --rm -e HOME=/tmp -v "$SRC:/data:ro" -v "$JOBDIR:/job" --entrypoint python \
        "$IMAGE_PREFIX-preprocess:$IMAGE_TAG" -m umgebung.tools.new_job --source /data --source-name "$NAME" \
        --job-dir /job --job-id "$JOB" --project-id "$PROJECT" --projection "$PROJECTION" "${EXTRA[@]}" 2>&1)
CODE=$?
echo "$OUT"
[ "$CODE" -eq 0 ] || fail "$(echo "$OUT" | tail -n 8)" INPUT_UNUSABLE \
  "Check the recordings in the folder (formats, resolution, at least 20 positions)."

# ---- 4. The three stages, as scripts/run_job.sh does
status running "Pipeline is running"
CODE=0
for stage in preprocess colmap fvdb; do
  stop_if_cancelled
  ARGS=(--rm --label umgebung-job=1 -e HOME=/tmp -e USER=umgebung -v "$JOBDIR:/job")
  [ "$stage" != preprocess ] && ARGS+=(--gpus all)
  [ "$stage" = fvdb ] && ARGS+=(--shm-size=8g)
  echo "=== stage $stage ($(date +%T))"
  docker run "${ARGS[@]}" "$IMAGE_PREFIX-$stage:$IMAGE_TAG"
  CODE=$?
  push
  [ "$CODE" -eq 0 ] || break
done
echo "pipeline exit code $CODE"

# ---- 5. USD for Isaac Sim (output "usd" or "both"). The pipeline has succeeded at this point, so nothing is lost
#         if the conversion fails or the user cancels it: the PLY files are saved instead, and convert.json tells
#         the dashboard to show a warning.
FILES=()
if [ "$CODE" -eq 0 ] && [ -f "$JOBDIR/output/scene.ply" ]; then
  [ "$OUTPUT" != usd ] && FILES+=(scene.ply sparse_points.ply)
  if [ "$OUTPUT" != ply ]; then
    CCODE=1 COUT="Cancelled by the user."
    if [ ! -f "$CANCELLED" ]; then
      status converting "Converting to USD"
      echo "=== convert ($(date +%T))"
      COUT=$(timeout 1800 docker run --rm --label umgebung-job=1 -e HOME=/tmp -v "$JOBDIR/output:/out" \
               "$IMAGE_PREFIX-convert:$IMAGE_TAG" /out/scene.ply /out/scene.usd 2>&1)
      CCODE=$?
      echo "$COUT"
      [ "$CCODE" -eq 124 ] && COUT="$COUT (timed out after 30 minutes)"
      [ -f "$CANCELLED" ] && COUT="Cancelled by the user."
    fi
    if [ "$CCODE" -eq 0 ] && [ -f "$JOBDIR/output/scene.usd" ]; then
      FILES+=(scene.usd)
    else
      [ "$OUTPUT" = usd ] && FILES+=(scene.ply sparse_points.ply)
      python3 -c 'import json,sys; print(json.dumps({"ok": False, "error": sys.argv[1]}))' "$(echo "$COUT" | tail -n 5)" \
        | aws s3 cp - "$J/convert.json" --content-type application/json --only-show-errors || true
    fi
  fi
fi

# ---- 6. Results: result.json, reports and cameras to the job folder, the chosen files to My files
status uploading "Saving the results"
[ -d "$JOBDIR/output/reports" ] && aws s3 cp "$JOBDIR/output/reports" "$J/output/reports" --recursive --only-show-errors
[ -f "$JOBDIR/output/cameras.json" ] && aws s3 cp "$JOBDIR/output/cameras.json" "$J/output/cameras.json" --only-show-errors
for f in "${FILES[@]}"; do
  [ -f "$JOBDIR/output/$f" ] && { aws s3 cp "$JOBDIR/output/$f" "s3://$BUCKET/users/$OWNER/$RESULT$f" --only-show-errors \
    || fail "Could not copy $f to My files." TOOL_FAILED; }
done
push   # result.json last, so the dashboard sees "succeeded" only when the files are in place
if [ -f "$JOBDIR/output/result.json" ]; then
  status done "Finished"
elif [ -f "$CANCELLED" ]; then
  status cancelled "Cancelled by the user."
else
  fail "The pipeline stopped without a result (exit code $CODE). See the log." TOOL_FAILED
fi
