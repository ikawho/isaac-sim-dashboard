"""Routes /pipeline/* - the 3D environment pipeline (the folder pipeline/ next to src/).

A job turns recordings in a folder of the user's files into a Gaussian splat (scene.ply). Every job
runs on its own short-lived GPU machine (pipeline_userdata.sh), launched with the same capacity
search as the Isaac Sim machines (ec2ops.launch) and tagged Role=pipeline, PipelineJob=<job>.
The machine terminates itself when the job is done.

Everything about a job lives in s3://<files>/pipeline/<owner>/<job>/:
  job.json          written here: name, folder, options, machine
  status.json       written by the machine: phase and detail of its own steps (setup, download, ...)
  progress.jsonl    the pipeline's progress events (contract section 5), copied by the machine
  machine.log       the machine's log
  output/           result.json (contract section 4.4), reports/, cameras.json
  convert.json      written by the machine only if the conversion to USD failed: {"ok": false, "error": ...}
  cancel            marker: the user asked to cancel; the machine stops the running stage
The result is copied to the user's files, users/<owner>/pipeline/<name>/, so it appears in Isaac Sim under
/workspace. Which files depends on the job's "output": ply = scene.ply and sparse_points.ply, usd = scene.usd
(made from scene.ply by the convert image, convert/ply_to_usd.py), both = all three. If the conversion fails,
the PLY files are saved instead.
"""
import gzip
import json
import os
import re
import secrets
import time

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

import ec2ops
from common import ApiError, body, log, route, user_sub, username, wrap
from files import _clean

REGION = os.environ["AWS_REGION"]
BUCKET = os.environ["FILES_BUCKET"]
PROJECT = os.environ["PROJECT"]
TYPES = [t.strip() for t in os.environ.get("PIPELINE_INSTANCE_TYPES", "").split(",") if t.strip()]
SG_ID = os.environ.get("PIPELINE_SECURITY_GROUP", "")
IMAGE_PREFIX = os.environ.get("PIPELINE_IMAGE_PREFIX", "")   # <registry>/<stack>-umgebung
CREDENTIALS_URL = os.environ.get("CREDENTIALS_URL", "")

s3 = boto3.client("s3", region_name=REGION,
                  endpoint_url=f"https://s3.{REGION}.amazonaws.com",
                  config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
cognito = boto3.client("cognito-idp")

IMAGE_READY_KEY = "_build/pipeline-image.json"   # written by the CodeBuild run when the images are pushed
BUILD_KEY = "_build/pipeline-build.json"         # written by isaac.sh up when it starts a build
JOB_TAG = "PipelineJob"
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv"}                  # as pipeline/umgebung/preprocess/validate.py
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif"}
MAX_MEDIA = 2000
MAX_MEDIA_BYTES = 100 * 1024 ** 3   # the machine's disk also holds the images and the job folder
QUALITY_STEPS = {"quick": 15000, "standard": None}           # None = the pipeline's default (60 000)
PROJECTIONS = {"auto", "perspective", "equirectangular"}
PLY_FILES = ["scene.ply", "sparse_points.ply"]
OUTPUT_FILES = {"ply": PLY_FILES, "usd": ["scene.usd"], "both": PLY_FILES + ["scene.usd"]}
NAME = re.compile(r"[\w][\w .-]{0,63}")
JOB_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}")
ACTIVE = {"starting", "running", "cancelling"}
LAUNCH_GRACE = 900       # seconds a job may wait for its machine before it counts as failed
MAX_JOBS_LISTED = 30
DOWNLOADS = {"scene.ply": "result", "sparse_points.ply": "result", "scene.usd": "result",
             "cameras.json": "output", "result.json": "output"}


# ---------------------------------------------------------------- S3 helpers
def _job_dir(owner, job):
    return f"pipeline/{owner}/{job}/"


def _get_json(key):
    try:
        return json.loads(s3.get_object(Bucket=BUCKET, Key=key)["Body"].read())
    except ClientError:
        return None
    except ValueError:
        log.warning("Not valid JSON: %s", key)
        return None


def _put_json(key, data):
    s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(data).encode(), ContentType="application/json")


def _exists(key):
    try:
        s3.head_object(Bucket=BUCKET, Key=key)
        return True
    except ClientError:
        return False


def _last_event(owner, job):
    """Last progress line of progress.jsonl (read from the end of the file only). Lines without
    "progress" (stage_started, stage_finished, ...) are skipped."""
    try:
        raw = s3.get_object(Bucket=BUCKET, Key=_job_dir(owner, job) + "progress.jsonl",
                            Range="bytes=-8192")["Body"].read().decode("utf-8", "replace")
    except ClientError:
        return None
    for line in reversed(raw.strip().splitlines()):
        try:
            ev = json.loads(line)
        except ValueError:
            continue   # the first line of the range may be cut
        if isinstance(ev, dict) and ev.get("progress") is not None:
            return ev
    return None


def _delete_prefix(prefix):
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix):
        keys = [{"Key": o["Key"]} for o in page.get("Contents", [])]
        if keys:
            s3.delete_objects(Bucket=BUCKET, Delete={"Objects": keys, "Quiet": True})


# ---------------------------------------------------------------- Setup (images)
def setup_state():
    """ready: images are in ECR. building: isaac.sh started a build that hasn't finished yet.
    buildFailed: the last build of new images failed (the previous images, if any, are still used)."""
    image = _get_json(IMAGE_READY_KEY) or {}
    build = _get_json(BUILD_KEY) or {}
    out = {"ready": bool(image.get("tag")), "tag": image.get("tag"), "building": False, "buildFailed": False}
    if build.get("tag") and build.get("tag") != image.get("tag") and build.get("buildId"):
        try:
            state = boto3.client("codebuild").batch_get_builds(ids=[build["buildId"]])["builds"][0]["buildStatus"]
        except (ClientError, IndexError, KeyError):
            state = "IN_PROGRESS"
        out["building"] = state == "IN_PROGRESS"
        out["buildFailed"] = state in ("FAILED", "FAULT", "STOPPED", "TIMED_OUT")
    if not (TYPES and SG_ID and IMAGE_PREFIX):
        out.update(ready=False, building=False)
    return out


# ---------------------------------------------------------------- Job view
def _view(owner, meta, inst):
    job = meta["id"]
    d = _job_dir(owner, job)
    st = _get_json(d + "status.json") or {}
    res = _get_json(d + "output/result.json")
    out = {k: meta.get(k) for k in ("id", "name", "folder", "projection", "quality", "created",
                                    "resultFolder", "mediaCount", "mediaBytes", "instanceType")}
    out["output"] = meta.get("output") or "ply"     # jobs from before the output choice made only PLY
    out["files"] = list(OUTPUT_FILES[out["output"]])
    out.update(phase=st.get("phase"), detail=st.get("detail"), progress=None, step=None, stepKey=None,
               stepNumber=None, stepProgress=None, eta=None, message=None, warnings=[], error=None, metrics=None)
    ev = _last_event(owner, job)
    if ev:
        out.update(progress=ev.get("progress"), step=ev.get("step_name"), stepKey=ev.get("step_key"),
                   stepNumber=ev.get("step"), stepProgress=ev.get("step_progress"), eta=ev.get("eta_seconds"),
                   message=ev.get("message"))
    cancel = _exists(d + "cancel")
    alive = inst is not None and inst["State"]["Name"] in ("pending", "running")
    age = time.time() - meta.get("createdTs", 0)

    if res and res.get("status") in ("succeeded", "failed", "cancelled"):
        out["status"] = res["status"]
        out["warnings"] = res.get("warnings") or []
        out["error"] = res.get("error")
        out["metrics"] = res.get("metrics")
        out["durationSeconds"] = res.get("duration_seconds")
        out["finishedAt"] = res.get("finished_at")
        if res["status"] == "succeeded" and st.get("phase") != "done" and alive:
            out["status"] = "running"   # result is being converted or copied to My files
        if res["status"] == "succeeded" and out["output"] != "ply":
            conv = _get_json(d + "convert.json")
            if conv and not conv.get("ok"):
                out["files"] = list(PLY_FILES)
                out["warnings"] = out["warnings"] + [{"code": "USD_CONVERSION_FAILED",
                                                      "message": f"USD conversion failed: {conv.get('error') or '?'}"}]
    elif st.get("phase") in ("failed", "cancelled"):
        out["status"] = st["phase"]
        if st["phase"] == "failed":
            out["error"] = {"code": st.get("code") or "MACHINE_FAILED", "message": st.get("detail"),
                            "hint": st.get("hint")}
    elif meta.get("launchError"):
        out["status"] = "failed"
        out["error"] = {"code": "NO_MACHINE", "message": meta["launchError"], "hint": None}
    elif alive or (not meta.get("instanceId") and age < LAUNCH_GRACE):
        out["status"] = "cancelling" if cancel else ("running" if st else "starting")
    elif cancel:
        out["status"] = "cancelled"
    else:
        out["status"] = "failed"
        out["error"] = {"code": "MACHINE_GONE",
                        "message": "The pipeline machine ended before the job had a result.",
                        "hint": "See the log. Start the job again."}
    return out


def _metas(owner):
    """job.json of all jobs of a user, newest first."""
    ids = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=f"pipeline/{owner}/",
                                                              Delimiter="/"):
        ids += [p["Prefix"].rstrip("/").rsplit("/", 1)[-1] for p in page.get("CommonPrefixes", [])]
    metas = []
    for job in sorted((j for j in ids if JOB_ID.fullmatch(j)), reverse=True)[:MAX_JOBS_LISTED]:
        meta = _get_json(_job_dir(owner, job) + "job.json")
        if meta:
            metas.append(meta)
    return metas


def _machines(owner):
    return {ec2ops._tags(i).get(JOB_TAG): i for i in ec2ops.list_instances(owner, kind=ec2ops.PIPELINE)}


def list_jobs(owner):
    machines = _machines(owner)
    return [_view(owner, m, machines.get(m["id"])) for m in _metas(owner)]


def _job(owner, job):
    if not isinstance(job, str) or not JOB_ID.fullmatch(job):
        raise ApiError(404, "Job not found.")
    meta = _get_json(_job_dir(owner, job) + "job.json")
    if not meta:
        raise ApiError(404, "Job not found.")
    return meta


def get_job(owner, job):
    meta = _job(owner, job)
    return _view(owner, meta, _machines(owner).get(job))


# ---------------------------------------------------------------- Start
def _media(owner, folder):
    root = f"users/{owner}/"
    count, size = 0, 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=root + folder):
        for o in page.get("Contents", []):
            if os.path.splitext(o["Key"])[1].lower() in VIDEO_EXT | IMAGE_EXT:
                count += 1
                size += o["Size"]
    return count, size


def _email(event):
    try:
        u = cognito.admin_get_user(UserPoolId=os.environ["USER_POOL_ID"], Username=username(event))
        return next((a["Value"] for a in u["UserAttributes"] if a["Name"] == "email"), "")
    except ClientError:
        return ""


def start(owner, email, data):
    if not setup_state()["ready"]:
        raise ApiError(409, "The pipeline is still being set up. Please try again later.")
    folder = _clean(data.get("folder"), folder=True)
    name = (data.get("name") or "").strip()
    if not NAME.fullmatch(name) or name in (".", ".."):
        raise ApiError(400, "Please enter a name of up to 64 letters, digits, spaces, '.', '_' or '-'.")
    projection = data.get("projection") or "auto"
    quality = data.get("quality") or "standard"
    output = data.get("output") or "ply"
    if projection not in PROJECTIONS:
        raise ApiError(400, "projection must be auto, perspective or equirectangular.")
    if quality not in QUALITY_STEPS:
        raise ApiError(400, "quality must be quick or standard.")
    if output not in OUTPUT_FILES:
        raise ApiError(400, "output must be ply, usd or both.")
    if any(j["status"] in ACTIVE for j in list_jobs(owner)):
        raise ApiError(409, "You already have a pipeline job running. Wait until it has finished or cancel it.")
    count, size = _media(owner, folder)
    if not count:
        raise ApiError(400, "This folder contains no videos or photos (MP4, MOV, M4V, MKV, JPG, PNG, HEIC).")
    if count > MAX_MEDIA:
        raise ApiError(400, f"At most {MAX_MEDIA} recordings per job.")
    if size > MAX_MEDIA_BYTES:
        raise ApiError(400, "The recordings in this folder are larger than 100 GB.")
    result_folder = f"pipeline/{name}/"
    if s3.list_objects_v2(Bucket=BUCKET, Prefix=f"users/{owner}/{result_folder}", MaxKeys=1).get("KeyCount"):
        raise ApiError(409, f"My files already has a folder 'pipeline/{name}'. Please choose another name.")

    job = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + secrets.token_hex(2)
    meta = {"id": job, "name": name, "folder": folder, "projection": projection, "quality": quality,
            "steps": QUALITY_STEPS[quality], "output": output, "resultFolder": result_folder, "mediaCount": count,
            "mediaBytes": size, "email": email, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "createdTs": time.time(), "imageTag": setup_state()["tag"]}
    _put_json(_job_dir(owner, job) + "job.json", meta)
    _invoke_launch(owner, job)
    return _view(owner, meta, None)


def _invoke_launch(owner, job):
    """Starts launch_worker asynchronously: the capacity search may take longer than the API's 30 s."""
    boto3.client("lambda").invoke(
        FunctionName=os.environ["AWS_LAMBDA_FUNCTION_NAME"], InvocationType="Event",
        Payload=json.dumps({"worker": "launch", "owner": owner, "job": job}).encode())


def _creds_setup():
    """The S3-key helper of the Isaac Sim machines (creds.py and its AWS config), taken from userdata.sh,
    so both kinds of machines use the same code."""
    with open(os.path.join(os.path.dirname(__file__), "userdata.sh"), encoding="utf-8") as f:
        src = f.read()
    m = re.search(r"(cat > /opt/isaac/aws-config <<'EOF'\n.*?\nCREDS\n)", src, re.S)
    if not m:
        raise RuntimeError("creds.py block not found in userdata.sh")
    return m.group(1)


def user_data(owner, job, tag):
    with open(os.path.join(os.path.dirname(__file__), "pipeline_userdata.sh"), encoding="utf-8") as f:
        script = f.read()
    script = script.replace("__CREDS_SETUP__\n", _creds_setup())
    for k, v in {"__OWNER__": owner, "__BUCKET__": BUCKET, "__REGION__": REGION, "__JOB__": job,
                 "__PROJECT__": PROJECT, "__IMAGE_PREFIX__": IMAGE_PREFIX, "__IMAGE_TAG__": tag,
                 "__CREDENTIALS_URL__": CREDENTIALS_URL}.items():
        script = script.replace(k, v)
    return gzip.compress(script.encode(), mtime=0)


def launch_worker(owner, job):
    """Runs asynchronously: finds GPU capacity and starts the job's machine."""
    key = _job_dir(owner, job) + "job.json"
    meta = _get_json(key)
    if not meta or meta.get("instanceId") or meta.get("launchError"):
        return
    if _exists(_job_dir(owner, job) + "cancel"):
        _put_json(_job_dir(owner, job) + "status.json",
                  {"phase": "cancelled", "detail": "Cancelled before the machine started.", "ts": int(time.time())})
        return
    try:
        inst = ec2ops.launch(
            owner, meta.get("email"), types=TYPES, sg_id=SG_ID, terminate_on_shutdown=True,
            user_data=user_data(owner, job, meta["imageTag"]),
            name=f"pipeline-{meta.get('email') or owner[:8]}",
            extra_tags=[{"Key": ec2ops.ROLE_TAG, "Value": ec2ops.PIPELINE}, {"Key": JOB_TAG, "Value": job}])
        meta.update(instanceId=inst["InstanceId"], instanceType=inst["InstanceType"])
    except ApiError as e:
        meta["launchError"] = e.message
    except Exception as e:  # noqa: BLE001 - never let the async invoke retry (it would launch twice)
        log.exception("Pipeline launch failed")
        meta["launchError"] = f"Internal error while starting the machine: {e.__class__.__name__}"
    _put_json(key, meta)


# ---------------------------------------------------------------- Other actions
def cancel(owner, job):
    view = get_job(owner, job)
    if view["status"] not in ACTIVE:
        raise ApiError(409, "This job is not running.")
    s3.put_object(Bucket=BUCKET, Key=_job_dir(owner, job) + "cancel", Body=b"")
    view["status"] = "cancelling"
    return view


def delete(owner, job):
    view = get_job(owner, job)
    if view["status"] in ACTIVE:
        raise ApiError(409, "Cancel the job first.")
    _delete_prefix(_job_dir(owner, job))
    return {"deleted": True}


def job_log(owner, job):
    _job(owner, job)
    try:
        obj = s3.get_object(Bucket=BUCKET, Key=_job_dir(owner, job) + "machine.log")
    except ClientError:
        return {"log": "", "updated": None}
    return {"log": obj["Body"].read().decode("utf-8", "replace"), "updated": obj["LastModified"].isoformat()}


def download_url(owner, job, fname):
    meta = _job(owner, job)
    where = DOWNLOADS.get(fname)
    if not where:
        raise ApiError(400, f"file must be one of {', '.join(DOWNLOADS)}.")
    key = (f"users/{owner}/{meta['resultFolder']}{fname}" if where == "result"
           else _job_dir(owner, job) + "output/" + fname)
    if not _exists(key):
        raise ApiError(404, "This file does not exist (yet).")
    url = s3.generate_presigned_url("get_object", ExpiresIn=900, Params={
        "Bucket": BUCKET, "Key": key, "ResponseContentDisposition": f'attachment; filename="{fname}"'})
    return {"url": url}


def delete_user(owner):
    """Admin deletes a user: stop their job machine and remove their job data."""
    for inst in ec2ops.list_instances(owner, kind=ec2ops.PIPELINE):
        ec2ops.terminate_instance(inst)
    _delete_prefix(f"pipeline/{owner}/")


# ---------------------------------------------------------------- Routes
def _handle(event):
    owner = user_sub(event)
    r = route(event)
    params = event.get("pathParameters") or {}
    qs = event.get("queryStringParameters") or {}
    if r == "GET /pipeline/jobs":
        return 200, {"setup": setup_state(), "jobs": list_jobs(owner)}
    if r == "POST /pipeline/jobs":
        return 201, start(owner, _email(event), body(event))
    if r == "GET /pipeline/jobs/{id}":
        return 200, get_job(owner, params.get("id"))
    if r == "GET /pipeline/jobs/{id}/log":
        return 200, job_log(owner, params.get("id"))
    if r == "GET /pipeline/jobs/{id}/download-url":
        return 200, download_url(owner, params.get("id"), qs.get("file"))
    if r == "POST /pipeline/jobs/{id}/cancel":
        return 200, cancel(owner, params.get("id"))
    if r == "DELETE /pipeline/jobs/{id}":
        return 200, delete(owner, params.get("id"))
    raise ApiError(404, "Unknown route.")


_api_handler = wrap(_handle)


def handler(event, context):
    if event.get("worker") == "launch":   # asynchronous self-invocation from start()
        launch_worker(event["owner"], event["job"])
        return {"ok": True}
    return _api_handler(event, context)
