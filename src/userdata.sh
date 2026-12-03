#!/bin/bash
# Runs on the instance's first boot and sets up a systemd service
# that starts Isaac Sim + web viewer on EVERY boot with the current public IP.
set -euxo pipefail

mkdir -p /opt/isaac
cat > /opt/isaac/env <<'EOF'
OWNER="__OWNER__"
BUCKET="__BUCKET__"
REGION="__REGION__"
IMAGE="__IMAGE__"
EOF
# rclone (workspace <-> S3 sync) is configured only through environment variables;
# it gets its keys from creds.py (below), no long-lived keys are stored on the machine.
# NO_CHECK_BUCKET: the bucket exists, and the role may not create buckets (rclone would try on mkdir).
# DIRECTORY_MARKERS: empty folders are kept as "folder/" objects, as the dashboard does.
cat >> /opt/isaac/env <<'EOF'
export RCLONE_CONFIG_S3_TYPE=s3 RCLONE_CONFIG_S3_PROVIDER=AWS RCLONE_CONFIG_S3_ENV_AUTH=true
export RCLONE_CONFIG_S3_REGION="$REGION" RCLONE_CONFIG_S3_DIRECTORY_MARKERS=true RCLONE_CONFIG_S3_NO_CHECK_BUCKET=true
export RCLONE_CONFIG=/dev/null   # no config file, only the variables above
export AWS_CONFIG_FILE=/opt/isaac/aws-config AWS_SDK_LOAD_CONFIG=1   # S3 keys from creds.py (aws CLI, rclone)
EOF

# ---------------------------------------------------------------- S3 keys for this machine
# The machine's role has no S3 rights (users can run code here). creds.py asks the dashboard's
# credential broker (src/credentials.py) for 15-minute keys that fit only users/<owner>/ and this
# machine's _status files. The AWS CLI and rclone run it by themselves ("credential_process").
cat > /opt/isaac/aws-config <<'EOF'
[default]
region = __REGION__
credential_process = /usr/bin/python3 /opt/isaac/creds.py
EOF
cat > /opt/isaac/creds.py <<'CREDS'
import datetime, hashlib, hmac, json, os, sys, time, urllib.parse, urllib.request
URL, REGION, CACHE = "__CREDENTIALS_URL__", "__REGION__", "/run/isaac-creds.json"
def get(url, headers={}, method="GET"):
    for n in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers, method=method), timeout=10) as r:
                return r.read().decode()
        except Exception as e:
            err = e; time.sleep(2 ** n)
    sys.exit(f"creds.py: {url}: {err}")
def role_keys():  # instance role keys from the metadata service (IMDSv2)
    md = "http://169.254.169.254/latest/"
    h = {"X-aws-ec2-metadata-token": get(md + "api/token", {"X-aws-ec2-metadata-token-ttl-seconds": "300"}, "PUT")}
    role = get(md + "meta-data/iam/security-credentials/", h).split()[0]
    return json.loads(get(md + "meta-data/iam/security-credentials/" + role, h))
def signed(url, k, now):  # AWS Signature V4 for a GET without body, service "lambda"
    host, path = urllib.parse.urlsplit(url).netloc, urllib.parse.urlsplit(url).path or "/"
    t, d = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    hd = {"host": host, "x-amz-date": t, "x-amz-security-token": k["Token"]}
    names = ";".join(sorted(hd))
    req = "\n".join(["GET", path, "", *(f"{n}:{hd[n]}" for n in sorted(hd)), "", names, hashlib.sha256(b"").hexdigest()])
    scope = f"{d}/{REGION}/lambda/aws4_request"
    key = ("AWS4" + k["SecretAccessKey"]).encode()
    for part in (d, REGION, "lambda", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(key, "\n".join(["AWS4-HMAC-SHA256", t, scope, hashlib.sha256(req.encode()).hexdigest()]).encode(), hashlib.sha256).hexdigest()
    hd["Authorization"] = f"AWS4-HMAC-SHA256 Credential={k['AccessKeyId']}/{scope}, SignedHeaders={names}, Signature={sig}"
    del hd["host"]
    return hd
def valid(c):  # still valid for at least 5 minutes?
    return datetime.datetime.fromisoformat(c["Expiration"]).timestamp() - time.time() > 300
if __name__ == "__main__":
    try:
        with open(CACHE) as f:
            c = json.load(f)
        if valid(c):
            sys.exit(print(json.dumps(c)))
    except (OSError, ValueError, KeyError):
        pass
    out = get(URL, signed(URL, role_keys(), datetime.datetime.now(datetime.timezone.utc)))
    try:  # cache for the next calls (root only)
        tmp = f"{CACHE}.{os.getpid()}"
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            f.write(out)
        os.replace(tmp, CACHE)
    except OSError:
        pass
    print(out)
CREDS

# ---------------------------------------------------------------- Boot script
cat > /opt/isaac/boot.sh <<'BOOT'
#!/bin/bash
set -uo pipefail
source /opt/isaac/env
export HOME=/home/ubuntu
export AWS_DEFAULT_REGION="$REGION"
REPO=/opt/isaac/IsaacSim
WS=/home/ubuntu/workspace
COMPOSE="docker compose -p isim -f $REPO/tools/docker/docker-compose.yml -f /opt/isaac/override.yml"

TOKEN=$(curl -s -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 21600")
md() { curl -s -H "X-aws-ec2-metadata-token: $TOKEN" "http://169.254.169.254/latest/meta-data/$1"; }
IID=$(md instance-id)
PUBLIC_IP=$(md public-ipv4)

status() {
  printf '{"phase":"%s","detail":"%s","publicIp":"%s","ts":%s}' "$1" "$2" "$PUBLIC_IP" "$(date +%s)" \
    | aws s3 cp - "s3://$BUCKET/_status/$IID.json" --content-type application/json --only-show-errors || true
}
fail() { status error "$1 (see boot log)"; exit 1; }

# ---- Boot log: everything this script prints goes to $LOG, and the last 300 lines are copied
# to s3://<bucket>/_status/<instance-id>.log every 15 s, so the dashboard can show it.
LOG=/var/log/isaac-boot.log
exec > >(tee -a "$LOG") 2>&1
echo "===== boot $(date -Is) instance $IID ip $PUBLIC_IP"
push_log() { tail -n 300 "$LOG" | aws s3 cp - "s3://$BUCKET/_status/$IID.log" --content-type text/plain --only-show-errors >/dev/null 2>&1 || true; }
( while true; do push_log; sleep 15; done ) &
LOG_LOOP=$!
trap 'kill $LOG_LOOP 2>/dev/null; push_log' EXIT
trap 'status error "Setup was interrupted (service stopped during setup)"; exit 1' TERM INT
export PS4='+ $(date +%T) '   # timestamps on every traced command
set -x

if [ ! -f /opt/isaac/.installed ]; then
  export DEBIAN_FRONTEND=noninteractive
  # On first boot, cloud-init and unattended-upgrades often hold the apt lock for a while.
  status setup "Waiting for first-boot system updates to finish"
  timeout 900 cloud-init status --wait || true
  APT="apt-get -y -o DPkg::Lock::Timeout=900"

  status setup "Installing packages (apt)"
  timeout 1200 $APT update || true
  timeout 1200 $APT install git acl jq curl ca-certificates unzip || fail "apt-get install failed"

  # rclone, pinned, for the two-way sync of the workspace folder with S3 (sync.sh)
  status setup "Installing rclone"
  RCLONE_VER=v1.69.1
  RCLONE_ZIP="rclone-$RCLONE_VER-linux-$(dpkg --print-architecture).zip"
  ( set -e; cd /tmp
    curl -fsSLO "https://downloads.rclone.org/$RCLONE_VER/$RCLONE_ZIP"
    curl -fsSL "https://downloads.rclone.org/$RCLONE_VER/SHA256SUMS" | grep " $RCLONE_ZIP\$" | sha256sum -c -
    unzip -oq "$RCLONE_ZIP"
    install -m 755 "${RCLONE_ZIP%.zip}/rclone" /usr/local/bin/rclone
    rm -rf "$RCLONE_ZIP" "${RCLONE_ZIP%.zip}" ) || fail "rclone installation failed"

  # Docker (normally present in the Deep Learning AMI)
  if ! command -v docker >/dev/null; then
    status setup "Installing Docker"
    timeout 1200 bash -c 'curl -fsSL https://get.docker.com | sh' || fail "Docker installation failed"
  fi
  # NVIDIA Container Toolkit (normally present)
  if ! command -v nvidia-ctk >/dev/null; then
    status setup "Installing NVIDIA Container Toolkit"
    curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
    curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
      | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
      > /etc/apt/sources.list.d/nvidia-container-toolkit.list
    { timeout 1200 $APT update && timeout 1200 $APT install nvidia-container-toolkit; } || fail "NVIDIA Container Toolkit installation failed"
  fi
  status setup "Configuring Docker for the GPU"
  nvidia-ctk runtime configure --runtime=docker || true
  timeout 300 systemctl restart docker || fail "Docker restart failed"

  # Docker Compose v2
  if ! docker compose version >/dev/null 2>&1; then
    status setup "Installing Docker Compose"
    timeout 1200 $APT install docker-compose-plugin || {
      mkdir -p /usr/local/lib/docker/cli-plugins
      curl -fsSL "https://github.com/docker/compose/releases/latest/download/docker-compose-linux-$(uname -m)" \
        -o /usr/local/lib/docker/cli-plugins/docker-compose
      chmod +x /usr/local/lib/docker/cli-plugins/docker-compose
    }
  fi

  # Volume mounts as in the Isaac Sim docs (container user 1234:1234)
  mkdir -p $HOME/docker/isaac-sim/{cache/main,cache/computecache,cache/kit,config,data,logs,pkg} $HOME/.cache/ov/hub
  chown -R 1234:1234 $HOME/docker $HOME/.cache/ov/hub

  # Workspace folder synced with S3 (ubuntu + container user may write)
  mkdir -p "$WS"
  chown ubuntu:ubuntu "$WS"
  setfacl -m u:1234:rwx "$WS"; setfacl -d -m u:1234:rwx "$WS"; setfacl -d -m u:1000:rwx "$WS"

  # Isaac Sim repo, only for tools/docker (Compose + web viewer)
  status setup "Downloading Isaac Sim repository (docker tools)"
  VER="${IMAGE##*:}"
  rm -rf "$REPO"
  GIT_LFS_SKIP_SMUDGE=1 timeout 1200 git clone --depth 1 --branch "v$VER" https://github.com/isaac-sim/IsaacSim.git "$REPO" \
    || { rm -rf "$REPO"; GIT_LFS_SKIP_SMUDGE=1 timeout 1200 git clone --depth 1 https://github.com/isaac-sim/IsaacSim.git "$REPO"; } \
    || fail "Could not clone the Isaac Sim repository"
  touch /opt/isaac/.installed
fi

status pulling "Downloading Isaac Sim container (about 20 GB on first start)"
timeout 3600 docker pull "$IMAGE" || fail "docker pull $IMAGE failed"

status syncing "Syncing your files from S3"
/opt/isaac/sync.sh --wait || true
setfacl -R -m u:1234:rwX "$WS" || true

# Extra mount: ~/workspace -> /workspace in the Isaac Sim container
export ISAACSIM_HOST="$PUBLIC_IP" ISAAC_SIM_IMAGE="$IMAGE" ACCEPT_EULA=Y
SVC=$(docker compose -f "$REPO/tools/docker/docker-compose.yml" config --services 2>/dev/null | grep -i isaac | grep -vi -e web -e viewer | head -n1)
SVC=${SVC:-isaac-sim}
cat > /opt/isaac/override.yml <<EOF
services:
  $SVC:
    volumes:
      - $WS:/workspace:rw
EOF

status building "Building web viewer for IP $PUBLIC_IP"
cd "$REPO"
$COMPOSE down --remove-orphans >/dev/null 2>&1 || true
timeout 1800 $COMPOSE build || fail "Building the web viewer failed"
# All services except Isaac Sim itself (= the web viewer)
OTHERS=$($COMPOSE config --services | grep -vxF "$SVC" | tr '\n' ' ')

# Start only Isaac Sim. We do NOT use "compose up" for everything: the viewer depends on the
# Isaac Sim health check, which gives up long before the first start (shader cache) is done.
# Instead we wait for Isaac Sim's own "ready" log line and start the viewer afterwards.
status starting "Isaac Sim is starting (first start builds the shader cache: 15 minutes or more)"
$COMPOSE up -d --no-deps "$SVC" || fail "Starting the Isaac Sim container failed"
CID=$($COMPOSE ps -aq "$SVC")

set +x   # the wait loop would flood the log; print the container log every minute instead
for i in $(seq 1 540); do
  (( i % 6 == 0 )) && { echo "--- Isaac Sim container log ($(date +%T)):"; docker logs --tail 5 "$CID" 2>&1; }
  if docker logs "$CID" 2>&1 | grep -q "Streaming App is loaded"; then
    echo "--- Isaac Sim is ready, starting the web viewer ($OTHERS)"
    $COMPOSE up -d --no-deps $OTHERS || fail "Starting the web viewer failed"
    status ready "Isaac Sim is ready"
    exit 0
  fi
  # Crash detection: container exited, or keeps restarting
  read -r STATE CODE RESTARTS < <(docker inspect -f '{{.State.Status}} {{.State.ExitCode}} {{.RestartCount}}' "$CID" 2>/dev/null || echo "missing 0 0")
  if [[ "$STATE" == exited || "$STATE" == dead || "$STATE" == missing ]] || (( RESTARTS >= 3 )); then
    echo "--- Isaac Sim container stopped: state=$STATE exit code=$CODE restarts=$RESTARTS. Last 80 log lines:"
    docker logs --tail 80 "$CID" 2>&1
    nvidia-smi 2>&1 | head -15
    fail "Isaac Sim crashed (container $STATE, exit code $CODE)"
  fi
  sleep 10
done
echo "--- Isaac Sim not ready after 90 minutes. Last 80 log lines:"
docker logs --tail 80 "$CID" 2>&1
fail "Isaac Sim was not ready within 90 minutes"
BOOT

# ---------------------------------------------------------------- Two-way sync with S3
# ~/workspace (= /workspace in Isaac Sim) and s3://<bucket>/users/<owner>/ are kept equal in both
# directions: new, changed, moved and deleted files and folders, on the machine or in the dashboard.
# rclone bisync remembers the last state of both sides in $STATE (on this disk, so it survives a stop),
# which tells a file deleted on one side apart from a file new on the other.
# Runs at boot (boot.sh), every 30 s (isaac-sync.timer) and at shutdown (ExecStop).
cat > /opt/isaac/sync.sh <<'SYNC'
#!/bin/bash
# usage: sync.sh [--wait]   (--wait: wait for a running sync instead of skipping this round)
set -uo pipefail
source /opt/isaac/env
WS=/home/ubuntu/workspace
REMOTE="s3:$BUCKET/users/$OWNER"
STATE=/opt/isaac/bisync
[ -d "$WS" ] || exit 0
mkdir -p "$STATE"
exec 9>/run/isaac-sync.lock
if [ "${1:-}" = "--wait" ]; then flock 9; else flock -n 9 || exit 0; fi

COMMON=(--create-empty-src-dirs --exclude "*.tmp" --exclude ".~lock*" --exclude ".Trash-*/**" --log-level NOTICE)
bisync() {
  rclone bisync "$WS" "$REMOTE" "${COMMON[@]}" --workdir "$STATE" \
    --resilient --recover --max-lock 5m --max-delete 100 \
    --conflict-resolve newer --conflict-loser num "$@"
}
# bisync refuses to work while one side has no files at all ("Empty current listing"), e.g. after a user
# deleted everything. A small hidden file keeps both sides non-empty; the dashboard hides it.
keep_file() {
  [ -e "$WS/.isaac-sync" ] || echo "Keeps the sync of this folder with the dashboard running." > "$WS/.isaac-sync"
}
# bisync's memory of the last run: one listing per side. Missing after a critical error.
usable_state() {
  local f
  for f in "$STATE"/*.path1.lst "$STATE"/*.path2.lst; do
    [ -f "$f" ] && grep -qv '^#' "$f" || return 1
  done
}

if [ ! -f "$STATE/.initialized" ]; then
  # First sync of this machine: S3 is the truth (the workspace folder is new and empty).
  echo "sync: first sync, copying the files from S3"
  rclone mkdir "$REMOTE" && rclone sync "$REMOTE" "$WS" "${COMMON[@]}" \
    && keep_file && bisync --resync && touch "$STATE/.initialized"
elif usable_state; then
  keep_file
  bisync   # a failed round is simply repeated in 30 s
else
  # No usable memory: start over from the union of both sides, the newer version wins.
  # Nothing is deleted, so nothing can be lost (a file deleted meanwhile may come back).
  echo "sync: starting bisync over from both sides"
  keep_file
  rclone mkdir "$REMOTE" && bisync --resync --resync-mode newer
fi
SYNC
chmod +x /opt/isaac/boot.sh /opt/isaac/sync.sh

cat > /etc/systemd/system/isaac-sim.service <<'UNIT'
[Unit]
Description=Isaac Sim + web viewer (dashboard)
After=network-online.target docker.service
# Wants (not Requires): boot.sh restarts Docker during setup; with Requires that restart
# would stop this service and kill boot.sh itself.
Wants=network-online.target docker.service

[Service]
Type=simple
RemainAfterExit=yes
ExecStart=/opt/isaac/boot.sh
ExecStop=/opt/isaac/sync.sh --wait
TimeoutStartSec=infinity
TimeoutStopSec=600

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/isaac-sync.service <<'UNIT'
[Unit]
Description=Two-way sync of the workspace folder with S3
[Service]
Type=oneshot
ExecStart=/opt/isaac/sync.sh
UNIT

cat > /etc/systemd/system/isaac-sync.timer <<'UNIT'
[Unit]
Description=Two-way sync of the workspace folder with S3 every 30 seconds
[Timer]
OnBootSec=1min
OnUnitActiveSec=30s
AccuracySec=1s
[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable isaac-sync.timer isaac-sim.service
systemctl start isaac-sync.timer
systemctl start --no-block isaac-sim.service
