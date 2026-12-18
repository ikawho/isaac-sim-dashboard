#!/usr/bin/env bash
# Isaac Sim Dashboard - deploy and tear down from AWS CloudShell (or any shell with AWS CLI + SAM CLI)
#
#   ADMIN_EMAIL=you@company.com ACCEPT_EULA=Y ./isaac.sh up   # first deployment
#   ./isaac.sh up                                             # update (previous values are reused)
#   ./isaac.sh down                                           # delete EVERYTHING (including files!) except the
#                                                             # pipeline images in ECR, so a new stack reuses them
#   ./isaac.sh delete                                         # like down, and also delete the pipeline images
#   ./isaac.sh status
#
# Optional variables: STACK_NAME, AWS_REGION, INSTANCE_TYPE, FALLBACK_INSTANCE_TYPES, MAX_SESSION_HOURS, ISAAC_IMAGE,
#                     FRAME_ANCESTORS (sites allowed to embed the dashboard, default https://olat.vcrp.de),
#                     PIPELINE_INSTANCE_TYPES, PIPELINE_MAX_HOURS (3D environment pipeline, see README),
#                     DOCKERHUB_USER (+ DOCKERHUB_TOKEN, asked for if not set): Docker Hub login for the pipeline's
#                     image build, stored encrypted in SSM Parameter Store until ./isaac.sh down
set -euo pipefail
cd "$(dirname "$0")"

STACK="${STACK_NAME:-isaac-sim-dashboard}"
REGION="${AWS_REGION:-$(aws configure get region 2>/dev/null || echo eu-central-1)}"
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"

say()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m  %s\n' "$*" >&2; }
die()  { printf '\033[1;31mXX\033[0m  %s\n' "$*" >&2; exit 1; }

[[ "$STACK" =~ ^[a-z][a-z0-9-]{2,40}$ ]] || die "STACK_NAME may only contain lowercase letters, digits and '-' (3-41 characters)."
[[ "$STACK" == *aws* || "$STACK" == *amazon* || "$STACK" == *cognito* ]] && die "STACK_NAME must not contain 'aws', 'amazon' or 'cognito'."

stack_exists() { aws cloudformation describe-stacks --stack-name "$STACK" >/dev/null 2>&1; }
output()       { aws cloudformation describe-stacks --stack-name "$STACK" \
                   --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
prev_param()   { aws cloudformation describe-stacks --stack-name "$STACK" \
                   --query "Stacks[0].Parameters[?ParameterKey=='$1'].ParameterValue" --output text 2>/dev/null || true; }

up() {
  command -v sam >/dev/null || die "SAM CLI is missing (it is preinstalled in CloudShell)."
  local email="${ADMIN_EMAIL:-}" eula="${ACCEPT_EULA:-}"
  if stack_exists; then
    [[ -z "$email" ]] && email="$(prev_param AdminEmail)"
    [[ -z "$eula"  ]] && eula="$(prev_param AcceptNvidiaEula)"
  fi
  [[ -n "$email" && "$email" != "None" ]] || die "First deployment: ADMIN_EMAIL=you@company.com ACCEPT_EULA=Y ./isaac.sh up"
  [[ "$eula" == "Y" ]] || die "Please read the NVIDIA Omniverse License Agreement and accept it with ACCEPT_EULA=Y."

  local params=("AdminEmail=$email" "AcceptNvidiaEula=Y")
  [[ -n "${INSTANCE_TYPE:-}"     ]] && params+=("InstanceType=$INSTANCE_TYPE")
  [[ -n "${FALLBACK_INSTANCE_TYPES+x}" ]] && params+=("FallbackInstanceTypes=$FALLBACK_INSTANCE_TYPES")
  [[ -n "${MAX_SESSION_HOURS:-}" ]] && params+=("MaxSessionHours=$MAX_SESSION_HOURS")
  [[ -n "${ISAAC_IMAGE:-}"       ]] && params+=("IsaacSimImage=$ISAAC_IMAGE")
  [[ -n "${FRAME_ANCESTORS+x}"   ]] && params+=("AllowedFrameAncestors=$FRAME_ANCESTORS")
  [[ -n "${PIPELINE_INSTANCE_TYPES:-}" ]] && params+=("PipelineInstanceTypes=$PIPELINE_INSTANCE_TYPES")
  [[ -n "${PIPELINE_MAX_HOURS:-}"      ]] && params+=("PipelineMaxHours=$PIPELINE_MAX_HOURS")

  save_dockerhub_token
  ensure_sam_bucket

  say "Deploying stack '$STACK' to $REGION (the first time takes about 5-10 minutes) ..."
  sam deploy \
    --template-file template.yaml \
    --stack-name "$STACK" \
    --region "$REGION" \
    --resolve-s3 \
    --capabilities CAPABILITY_IAM \
    --no-confirm-changeset \
    --no-fail-on-empty-changeset \
    --parameter-overrides "${params[@]}"

  local site files api domain pool client dist url
  site=$(output WebsiteBucketName); api=$(output ApiUrl); domain=$(output CognitoDomain); pool=$(output UserPoolId)
  client=$(output UserPoolClientId); dist=$(output DistributionId); url=$(output DashboardUrl)

  say "Uploading frontend to s3://$site ..."
  local build; build=$(mktemp -d)
  cp -r frontend/. "$build/"
  cat > "$build/config.js" <<EOF
window.APP_CONFIG = {
  apiUrl: "$api",
  cognitoDomain: "$domain",
  clientId: "$client",
  userPoolId: "$pool",
  region: "$REGION"
};
EOF
  aws s3 sync "$build/" "s3://$site/" --delete --only-show-errors
  rm -rf "$build"
  aws cloudfront create-invalidation --distribution-id "$dist" --paths "/*" >/dev/null

  check_quota
  build_pipeline_images

  echo
  say "Done. Dashboard: $url"
  say "The first admin ($email) receives a registration code by email."
}

# sam deploy --resolve-s3 keeps its upload bucket in the stack "aws-sam-cli-managed-default".
# If that bucket was deleted but the stack wasn't, SAM fails with "S3 Bucket does not exist".
# Delete the stale stack so SAM creates a fresh one with a new bucket.
ensure_sam_bucket() {
  local ms=aws-sam-cli-managed-default bucket err
  bucket=$(aws cloudformation describe-stack-resource --stack-name "$ms" --logical-resource-id SamCliSourceBucket \
             --query StackResourceDetail.PhysicalResourceId --output text 2>/dev/null) || return 0   # no stack yet: SAM creates it
  err=$(aws s3api head-bucket --bucket "$bucket" 2>&1 >/dev/null) && return 0                       # bucket is fine
  [[ "$err" == *404* || "$err" == *"Not Found"* || "$err" == *NoSuchBucket* ]] || return 0           # e.g. 403: leave it to SAM
  warn "SAM's upload bucket '$bucket' no longer exists. Recreating SAM's helper stack '$ms' ..."
  aws cloudformation delete-stack --stack-name "$ms"
  aws cloudformation wait stack-delete-complete --stack-name "$ms" \
    || die "Could not delete '$ms'. Delete it in the CloudFormation console ($REGION), then run ./isaac.sh up again."
}

# The pipeline's base images come from Docker Hub, which allows only about 10 anonymous downloads per hour per
# IP address. CodeBuild shares its addresses with other AWS customers, so the image build logs in with a Docker Hub
# access token when one is stored here (SSM Parameter Store, read by the buildspec in template.yaml).
DOCKERHUB_PARAM="/$STACK/dockerhub"
save_dockerhub_token() {
  [[ -n "${DOCKERHUB_USER:-}" ]] || return 0
  local token="${DOCKERHUB_TOKEN:-}" file
  if [[ -z "$token" ]]; then
    read -rsp "Docker Hub access token for $DOCKERHUB_USER: " token; echo
  fi
  [[ -n "$token" ]] || die "No Docker Hub access token given."
  # the same check docker login does: ask Docker Hub's registry for a pull token with these credentials
  DH_USER="$DOCKERHUB_USER" DH_TOKEN="$token" python3 - <<'PY' || die "The Docker Hub token was not saved."
import base64, os, sys, urllib.error, urllib.request
auth = base64.b64encode(f"{os.environ['DH_USER']}:{os.environ['DH_TOKEN']}".encode()).decode()
req = urllib.request.Request("https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/python:pull",
                             headers={"Authorization": f"Basic {auth}"})
try:
    urllib.request.urlopen(req, timeout=20)
except urllib.error.HTTPError as e:
    sys.exit("Docker Hub rejected DOCKERHUB_USER / DOCKERHUB_TOKEN." if e.code == 401 else f"Docker Hub answered {e.code}.")
except OSError as e:
    sys.exit(f"Could not reach Docker Hub: {e}")
PY
  file=$(mktemp); chmod 600 "$file"
  printf '%s' "$token" > "$file"
  aws ssm put-parameter --name "$DOCKERHUB_PARAM/user" --type String --value "$DOCKERHUB_USER" --overwrite >/dev/null
  aws ssm put-parameter --name "$DOCKERHUB_PARAM/token" --type SecureString --value "file://$file" --overwrite >/dev/null
  rm -f "$file"
  say "Docker Hub token of $DOCKERHUB_USER saved (encrypted, SSM Parameter Store $DOCKERHUB_PARAM/token)."
}

# The pipeline's Docker images are built in AWS CodeBuild and kept in ECR: the three stages of pipeline/ and
# "convert" (convert/, turns the result into USD for Isaac Sim).
# The ECR repositories are created here, outside the stack: the images survive ./isaac.sh down, so a new stack can
# use them right away. ./isaac.sh delete removes them. Each repository keeps the 3 newest images.
PIPELINE_STAGES=(preprocess colmap fvdb convert)
pipeline_repo() { echo "$STACK-umgebung-$1"; }

ensure_pipeline_repos() {
  local s repo
  for s in "${PIPELINE_STAGES[@]}"; do
    repo=$(pipeline_repo "$s")
    aws ecr describe-repositories --repository-names "$repo" >/dev/null 2>&1 && continue
    aws ecr create-repository --repository-name "$repo" --tags "Key=Project,Value=$STACK" >/dev/null
    aws ecr put-lifecycle-policy --repository-name "$repo" --lifecycle-policy-text \
      '{"rules":[{"rulePriority":1,"description":"keep the 3 newest images","selection":{"tagStatus":"any","countType":"imageCountMoreThan","countNumber":3},"action":{"type":"expire"}}]}' >/dev/null
    say "Created the ECR repository $repo for the pipeline images."
  done
}

# true if all pipeline images with this tag are in ECR
pipeline_images_exist() {
  local s
  [[ -n "$1" ]] || return 1
  for s in "${PIPELINE_STAGES[@]}"; do
    aws ecr describe-images --repository-name "$(pipeline_repo "$s")" --image-ids "imageTag=$1" >/dev/null 2>&1 || return 1
  done
}

# The tag is a hash of the files that go into the images (pipeline/ and convert/), so a build only runs when they
# changed.
# ECR is what counts: _build/pipeline-image.json (read by the dashboard) is written again for a new stack.
build_pipeline_images() {
  local dir=pipeline project files tag marker build_id state zip old d
  for d in "$dir" convert/Dockerfile; do
    [[ -e "$d" ]] || { warn "${d%%/*}/ is missing: the Pipeline tab stays unavailable."; return 0; }
  done
  project=$(output PipelineBuildProject); files=$(output FilesBucketName)
  ensure_pipeline_repos
  tag="p-$(find "$dir"/{umgebung,docker,requirements,scripts/build.sh} convert/{Dockerfile,requirements.txt,ply_to_usd.py} \
             -type f ! -name '*.pyc' \
             ! -path '*/__pycache__/*' ! -path '*/.pytest_cache/*' -print0 \
           | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -c1-12)"
  if pipeline_images_exist "$tag"; then
    marker=$(aws s3 cp "s3://$files/_build/pipeline-image.json" - 2>/dev/null || true)
    if [[ "$marker" != *"\"$tag\""* ]]; then
      printf '{"tag":"%s","builtAt":null,"reused":"%s"}' "$tag" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        | aws s3 cp - "s3://$files/_build/pipeline-image.json" --content-type application/json --only-show-errors
      say "Reusing the pipeline images in ECR ($tag): the Pipeline tab can be used right away."
    else
      say "Pipeline images are up to date ($tag)."
    fi
    return 0
  fi
  # the dashboard must not offer images that are gone from ECR (e.g. deleted by hand)
  old=$(aws s3 cp "s3://$files/_build/pipeline-image.json" - 2>/dev/null \
          | python3 -c 'import json,sys; print(json.load(sys.stdin).get("tag") or "")' 2>/dev/null || true)
  if [[ -n "$old" ]] && ! pipeline_images_exist "$old"; then
    aws s3 rm "s3://$files/_build/pipeline-image.json" --only-show-errors || true
  fi
  build_id=$(aws s3 cp "s3://$files/_build/pipeline-build.json" - 2>/dev/null \
               | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["buildId"] if d.get("tag")==sys.argv[1] else "")' "$tag" 2>/dev/null || true)
  if [[ -n "$build_id" ]]; then
    state=$(aws codebuild batch-get-builds --ids "$build_id" --query 'builds[0].buildStatus' --output text 2>/dev/null || echo "?")
    if [[ "$state" == "IN_PROGRESS" ]]; then
      say "The pipeline images are being built (CodeBuild build $build_id)."
      return 0
    fi
  fi
  if ! aws ssm get-parameter --name "$DOCKERHUB_PARAM/user" >/dev/null 2>&1; then
    warn "No Docker Hub token stored: the image build downloads anonymously and may fail with"
    warn "\"429 Too Many Requests\". To avoid that: DOCKERHUB_USER=<name> ./isaac.sh up (README, Pipeline settings)."
  fi
  say "Uploading pipeline/ and convert/ for the image build ..."
  zip=$(mktemp --suffix .zip)
  # pipeline/ is the root of the zip (its scripts/build.sh expects that), convert/ goes in as convert/
  python3 - "$dir" convert "$zip" <<'PY'
import os, sys, zipfile
src, conv, out = sys.argv[1], sys.argv[2], sys.argv[3]
if os.path.exists(os.path.join(src, "convert")):
    sys.exit(f"{src}/convert already exists - it would clash with the convert/ folder")
def add(z, folder, prefix):
    for root, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git", ".pytest_cache", "jobs")]
        for n in names:
            if not n.endswith(".pyc"):
                p = os.path.join(root, n)
                z.write(p, os.path.join(prefix, os.path.relpath(p, folder)))
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    add(z, src, "")
    add(z, conv, "convert")
PY
  aws s3 cp "$zip" "s3://$files/_build/pipeline-src.zip" --only-show-errors
  rm -f "$zip"
  build_id=$(aws codebuild start-build --project-name "$project" \
               --environment-variables-override "name=IMAGE_TAG,value=$tag,type=PLAINTEXT" --query build.id --output text)
  printf '{"tag":"%s","buildId":"%s","started":"%s"}' "$tag" "$build_id" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    | aws s3 cp - "s3://$files/_build/pipeline-build.json" --content-type application/json --only-show-errors
  say "Building the pipeline images in AWS CodeBuild (about 30-60 minutes; the first build takes longest)."
  say "The Pipeline tab can be used when it has finished. Progress: CodeBuild console, project $project."
}

check_quota() {
  # L-DB2E81BA = "Running On-Demand G and VT instances" (vCPUs)
  local q
  q=$(aws service-quotas get-service-quota --service-code ec2 --quota-code L-DB2E81BA \
        --query 'Quota.Value' --output text 2>/dev/null || echo "?")
  if [[ "$q" != "?" ]] && (( ${q%.*} < 8 )); then
    warn "Your vCPU quota for G instances in $REGION is $q. g6e.2xlarge needs 8 vCPUs per user."
    warn "Request an increase: aws service-quotas request-service-quota-increase --service-code ec2 --quota-code L-DB2E81BA --desired-value 32"
  fi
}

down() {
  if ! stack_exists; then
    # the stack may have been deleted earlier (e.g. by an older version) - still remove what it left behind
    warn "Stack '$STACK' does not exist. Removing only what earlier installs left behind (Lambda logs, SAM helper stack)."
    confirm_down "${1:-}" "the Lambda logs of '$STACK' and SAM's helper stack with its upload bucket (unless another SAM project in $REGION still uses it)"
    aws ssm delete-parameters --names "$DOCKERHUB_PARAM/user" "$DOCKERHUB_PARAM/token" >/dev/null 2>&1 || true
    cleanup_lambda_logs
    cleanup_sam_helper
    say "Everything removed."
    kept_images_note
    return 0
  fi
  confirm_down "${1:-}" "EVERYTHING of '$STACK' except the pipeline images in ECR: all users, machines, files and pipeline jobs, the stored Docker Hub token, the Lambda logs, and SAM's helper stack with its upload bucket (unless another SAM project in $REGION still uses it)"
  local site files
  site=$(output WebsiteBucketName); files=$(output FilesBucketName)

  say "Stopping running pipeline image builds ..."
  local b
  for b in $(aws codebuild list-builds-for-project --project-name "$STACK-pipeline-build" --query 'ids[]' --output text 2>/dev/null); do
    [[ "$b" == "None" ]] && continue
    aws codebuild stop-build --id "$b" >/dev/null 2>&1 || true
  done

  say "Terminating all Isaac Sim and pipeline machines ..."
  local ids
  ids=$(aws ec2 describe-instances \
          --filters "Name=tag:Project,Values=$STACK" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
          --query 'Reservations[].Instances[].InstanceId' --output text)
  if [[ -n "$ids" ]]; then
    aws ec2 terminate-instances --instance-ids $ids >/dev/null
    aws ec2 wait instance-terminated --instance-ids $ids
  fi

  say "Deleting the users' security groups ..."
  for sg in $(aws ec2 describe-security-groups --filters "Name=tag:Project,Values=$STACK" \
                --query 'SecurityGroups[].GroupId' --output text); do
    for _ in 1 2 3 4 5 6; do
      aws ec2 delete-security-group --group-id "$sg" 2>/dev/null && break
      sleep 10
    done
  done

  say "Emptying S3 buckets ..."
  for b in "$site" "$files"; do
    [[ -n "$b" && "$b" != "None" ]] && aws s3 rm "s3://$b" --recursive --only-show-errors || true
  done

  say "Deleting stack '$STACK' ..."
  # SAM deletes the uploaded code once per function; all functions share one package,
  # so the repeated "Could not find and delete the S3 object" lines are harmless.
  sam delete --stack-name "$STACK" --region "$REGION" --no-prompts 2>&1 \
    | grep -v "Could not find and delete the S3 object" || true
  stack_exists && die "Stack '$STACK' still exists - check the CloudFormation console."

  aws ssm delete-parameters --names "$DOCKERHUB_PARAM/user" "$DOCKERHUB_PARAM/token" >/dev/null 2>&1 || true
  cleanup_lambda_logs
  cleanup_sam_helper
  say "Everything removed."
  kept_images_note
}

kept_images_note() {
  [[ "${DELETING_ALL:-}" == 1 ]] && return 0
  local s n=0
  for s in "${PIPELINE_STAGES[@]}"; do
    aws ecr describe-repositories --repository-names "$(pipeline_repo "$s")" >/dev/null 2>&1 && n=$((n + 1))
  done
  (( n )) && say "Kept the pipeline images in ECR ($STACK-umgebung-*, about 2 USD per month), so the next ./isaac.sh up can use them right away. To delete them too: ./isaac.sh delete"
  return 0
}

# Like down, and also deletes the ECR repositories with the pipeline images.
delete_all() {
  confirm_down "${1:-}" "EVERYTHING of '$STACK': all users, machines, files and pipeline jobs, the pipeline images in ECR ($STACK-umgebung-*), the stored Docker Hub token, the Lambda logs, and SAM's helper stack with its upload bucket (unless another SAM project in $REGION still uses it)"
  DELETING_ALL=1 down -y
  local s repo n=0
  for s in "${PIPELINE_STAGES[@]}"; do
    repo=$(pipeline_repo "$s")
    aws ecr delete-repository --repository-name "$repo" --force >/dev/null 2>&1 && n=$((n + 1))
  done
  say "Deleted $n ECR repositor$( (( n == 1 )) && echo y || echo ies) with pipeline images."
}

confirm_down() {   # $1 = "-y" to skip the question, $2 = what will be deleted
  [[ "$1" == "-y" ]] && return 0
  echo "This deletes $2 in $REGION."
  read -r -p "Continue? [yes/N] " a
  [[ "$a" == "yes" ]] || die "Aborted."
}

# Lambda creates the log groups /aws/lambda/<function> outside the stack, so CloudFormation doesn't delete them.
# Delete this stack's groups whose function no longer exists; groups of a still-running install with a longer
# name (e.g. "$STACK-test") keep their function and are left alone.
cleanup_lambda_logs() {
  local g n=0
  for g in $(aws logs describe-log-groups --log-group-name-prefix "/aws/lambda/$STACK-" \
               --query 'logGroups[].logGroupName' --output text); do
    [[ "$g" == "None" ]] && continue
    aws lambda get-function --function-name "${g#/aws/lambda/}" >/dev/null 2>&1 && continue
    aws logs delete-log-group --log-group-name "$g" && n=$((n + 1))
  done
  say "Deleted $n Lambda log group(s)."
}

# sam deploy --resolve-s3 created the helper stack "aws-sam-cli-managed-default" with a versioned upload bucket.
# It is shared by all SAM projects in this region, so it is only removed when no other SAM stack is left.
cleanup_sam_helper() {
  local ms=aws-sam-cli-managed-default bucket s others=()
  aws cloudformation describe-stacks --stack-name "$ms" >/dev/null 2>&1 || return 0
  for s in $(aws cloudformation describe-stacks --query 'Stacks[].StackName' --output text); do
    [[ "$s" == "$ms" ]] && continue
    aws cloudformation get-template-summary --stack-name "$s" --query 'DeclaredTransforms' --output text 2>/dev/null \
      | grep -q 'AWS::Serverless' && others+=("$s")
  done
  if (( ${#others[@]} )); then
    warn "Keeping SAM's helper stack '$ms': other SAM stacks still use it (${others[*]})."
    return 0
  fi
  say "Deleting SAM's helper stack '$ms' and its upload bucket ..."
  bucket=$(aws cloudformation describe-stack-resource --stack-name "$ms" --logical-resource-id SamCliSourceBucket \
             --query StackResourceDetail.PhysicalResourceId --output text 2>/dev/null || true)
  if [[ -n "$bucket" && "$bucket" != "None" ]] && aws s3api head-bucket --bucket "$bucket" 2>/dev/null; then
    empty_versioned_bucket "$bucket"
    aws s3api delete-bucket --bucket "$bucket"
  fi
  aws cloudformation delete-stack --stack-name "$ms"
  aws cloudformation wait stack-delete-complete --stack-name "$ms" \
    || warn "Could not delete '$ms'. Delete it in the CloudFormation console ($REGION)."
}

# Deletes every object version and delete marker; "aws s3 rm" can't empty a versioned bucket.
empty_versioned_bucket() {
  local bucket="$1" batch
  batch=$(mktemp)
  while :; do
    # at most 500 entries per listing, so versions + delete markers stay within delete-objects' limit of 1000
    aws s3api list-object-versions --bucket "$bucket" --max-items 500 --output json \
      --query '{Objects: [Versions[].{Key: Key, VersionId: VersionId}, DeleteMarkers[].{Key: Key, VersionId: VersionId}][]}' > "$batch"
    grep -q '"Key"' "$batch" || break
    aws s3api delete-objects --bucket "$bucket" --delete "file://$batch" >/dev/null
  done
  rm -f "$batch"
}

status() {
  stack_exists || { warn "Stack '$STACK' does not exist."; return 0; }
  aws cloudformation describe-stacks --stack-name "$STACK" \
    --query 'Stacks[0].[StackStatus, Outputs[?OutputKey==`DashboardUrl`].OutputValue | [0]]' --output text
  aws ec2 describe-instances --filters "Name=tag:Project,Values=$STACK" \
    "Name=instance-state-name,Values=pending,running,stopping,stopped" \
    --query 'Reservations[].Instances[].[Tags[?Key==`OwnerEmail`].Value|[0], InstanceType, State.Name, PublicIpAddress]' \
    --output table
}

case "${1:-}" in
  up)     up ;;
  down)   down "${2:-}" ;;
  delete) delete_all "${2:-}" ;;
  status) status ;;
  *) echo "Usage: $0 up | down [-y] | delete [-y] | status"; exit 1 ;;
esac
