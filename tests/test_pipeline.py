"""Tests for the Pipeline tab's backend (src/pipeline.py) and its job machine script (src/pipeline_userdata.sh).

    pip install -r tests/requirements.txt
    python -m pytest tests

Everything runs against moto (S3, EC2). The examples of the pipeline's own contract
(pipeline/vertrag/beispiele/) are used as the machine's output.
"""
import gzip
import importlib
import json
import os
import re
import subprocess
import sys
import time
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

ROOT = os.path.join(os.path.dirname(__file__), "..")
SRC = os.path.join(ROOT, "src")
EXAMPLES = os.path.join(ROOT, "pipeline", "vertrag", "beispiele")
sys.path.insert(0, SRC)

REGION = "eu-central-1"
BUCKET = "isaac-files-test"
PROJECT = "isaac-test"
ALICE = "11111111-2222-3333-4444-555555555555"
BOB = "99999999-8888-7777-6666-555555555555"


def example(name):
    with open(os.path.join(EXAMPLES, name), "rb") as f:
        return f.read()


@pytest.fixture
def aws(monkeypatch):
    env = {"AWS_DEFAULT_REGION": REGION, "AWS_REGION": REGION, "AWS_ACCESS_KEY_ID": "testing",
           "AWS_SECRET_ACCESS_KEY": "testing", "PROJECT": PROJECT, "FILES_BUCKET": BUCKET,
           "ISAAC_IMAGE": "nvcr.io/nvidia/isaac-sim:6.2.0", "INSTANCE_TYPES": "g6e.2xlarge",
           "PIPELINE_INSTANCE_TYPES": "g6e.xlarge,g6.2xlarge", "PIPELINE_IMAGE_PREFIX":
           f"123456789012.dkr.ecr.{REGION}.amazonaws.com/{PROJECT}-umgebung",
           "CREDENTIALS_URL": "https://abcdefghijklmnopqrstuvwxyz012345.lambda-url.eu-central-1.on.aws/",
           "AWS_LAMBDA_FUNCTION_NAME": f"{PROJECT}-pipeline", "USER_POOL_ID": "eu-central-1_test"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        ec2 = boto3.client("ec2")
        vpc = ec2.create_vpc(CidrBlock="10.42.0.0/16")["Vpc"]["VpcId"]
        subnet = ec2.create_subnet(VpcId=vpc, CidrBlock="10.42.0.0/20")["Subnet"]["SubnetId"]
        sg = ec2.create_security_group(GroupName="pipeline", Description="x", VpcId=vpc)["GroupId"]
        ami = ec2.describe_images(Owners=["amazon"])["Images"][0]["ImageId"]
        lt = ec2.create_launch_template(LaunchTemplateName="isaac", LaunchTemplateData={"ImageId": ami})["LaunchTemplate"]
        for k, v in {"VPC_ID": vpc, "SUBNETS": subnet, "LAUNCH_TEMPLATE_ID": lt["LaunchTemplateId"],
                     "LAUNCH_TEMPLATE_VERSION": "1", "PIPELINE_SECURITY_GROUP": sg}.items():
            monkeypatch.setenv(k, v)
        s3 = boto3.client("s3")
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        import ec2ops
        import files
        import pipeline
        importlib.reload(ec2ops)
        importlib.reload(files)
        pipeline = importlib.reload(pipeline)   # new boto3 clients inside the mock

        invokes = []
        monkeypatch.setattr(pipeline, "_invoke_launch", lambda owner, job: invokes.append((owner, job)))

        def put(key, body=b"x"):
            s3.put_object(Bucket=BUCKET, Key=key, Body=body)

        def ready(tag="p-test"):
            put("_build/pipeline-image.json", json.dumps({"tag": tag}).encode())

        def keys(prefix=""):
            return sorted(o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents", []))

        yield SimpleNamespace(mod=pipeline, ec2ops=ec2ops, ec2=ec2, s3=s3, put=put, ready=ready, keys=keys,
                              invokes=invokes, ami=ami, sg=sg)


def start(aws, owner=ALICE, **data):
    body = {"folder": "Labor/", "name": "Labor", "projection": "auto", "quality": "standard", **data}
    return aws.mod.start(owner, "alice@example.com", body)


def api_error(fn, *args, **kw):
    from common import ApiError
    with pytest.raises(ApiError) as e:
        fn(*args, **kw)
    return e.value


# ---------------------------------------------------------------- Start
def test_start_needs_built_images(aws):
    aws.put(f"users/{ALICE}/Labor/video.mp4")
    assert aws.mod.setup_state()["ready"] is False
    assert api_error(start, aws).status == 409
    aws.ready()
    assert aws.mod.setup_state() == {"ready": True, "tag": "p-test", "building": False, "buildFailed": False}


def test_start_writes_job_and_launches_asynchronously(aws):
    aws.ready()
    aws.put(f"users/{ALICE}/Labor/video.mp4", b"v" * 100)
    aws.put(f"users/{ALICE}/Labor/fotos/IMG_1.HEIC", b"p" * 10)
    aws.put(f"users/{ALICE}/Labor/notes.txt")
    view = start(aws, quality="quick")
    assert view["status"] == "starting"
    assert (view["mediaCount"], view["mediaBytes"]) == (2, 110)
    meta = json.loads(aws.s3.get_object(Bucket=BUCKET, Key=f"pipeline/{ALICE}/{view['id']}/job.json")["Body"].read())
    assert meta["folder"] == "Labor/" and meta["steps"] == 15000 and meta["imageTag"] == "p-test"
    assert meta["resultFolder"] == "pipeline/Labor/"
    assert meta["output"] == "ply" and view["output"] == "ply" and view["files"] == ["scene.ply", "sparse_points.ply"]
    assert aws.invokes == [(ALICE, view["id"])]


@pytest.mark.parametrize("output, files", [
    ("usd", ["scene.usd"]),
    ("both", ["scene.ply", "sparse_points.ply", "scene.usd"]),
])
def test_start_stores_the_output_choice(aws, output, files):
    aws.ready()
    aws.put(f"users/{ALICE}/Labor/video.mp4")
    view = start(aws, output=output)
    meta = json.loads(aws.s3.get_object(Bucket=BUCKET, Key=f"pipeline/{ALICE}/{view['id']}/job.json")["Body"].read())
    assert meta["output"] == output and view["files"] == files


@pytest.mark.parametrize("data, status", [
    ({"folder": "Leer/"}, 400),                    # no recordings in it
    ({"folder": "../" + BOB + "/Labor/"}, 400),    # leaves the user's folder
    ({"name": ""}, 400),
    ({"name": "a/b"}, 400),
    ({"name": "x" * 65}, 400),
    ({"projection": "fisheye"}, 400),
    ({"quality": "ultra"}, 400),
    ({"output": "obj"}, 400),
])
def test_start_rejects_bad_input(aws, data, status):
    aws.ready()
    aws.put(f"users/{ALICE}/Labor/video.mp4")
    aws.put(f"users/{ALICE}/Leer/readme.txt")
    aws.put(f"users/{BOB}/Labor/video.mp4")
    assert api_error(start, aws, **data).status == status
    assert aws.invokes == []


def test_only_one_job_per_user(aws):
    aws.ready()
    for who in (ALICE, BOB):
        aws.put(f"users/{who}/Labor/video.mp4")
    start(aws, name="Eins")
    assert api_error(start, aws, name="Zwei").status == 409
    start(aws, owner=BOB)   # other users are not blocked
    assert len(aws.invokes) == 2


def test_result_folder_must_be_new(aws):
    aws.ready()
    aws.put(f"users/{ALICE}/Labor/video.mp4")
    aws.put(f"users/{ALICE}/pipeline/Labor/scene.ply")
    assert api_error(start, aws).status == 409


# ---------------------------------------------------------------- Status
def job(aws, owner=ALICE, **meta):
    jid = meta.pop("id", "20261209-091200-ab12")
    m = {"id": jid, "name": "Labor", "folder": "Labor/", "resultFolder": "pipeline/Labor/", "created": "2026-12-09T09:12:00Z",
         "createdTs": time.time(), "imageTag": "p-test", **meta}
    aws.put(f"pipeline/{owner}/{jid}/job.json", json.dumps(m).encode())
    return jid


def machine(aws, jid, owner=ALICE, state="running"):
    iid = aws.ec2.run_instances(ImageId=aws.ami, MinCount=1, MaxCount=1, TagSpecifications=[{
        "ResourceType": "instance", "Tags": [{"Key": "Project", "Value": PROJECT}, {"Key": "Owner", "Value": owner},
                                             {"Key": "Role", "Value": "pipeline"}, {"Key": "PipelineJob", "Value": jid}]}],
    )["Instances"][0]["InstanceId"]
    if state == "terminated":
        aws.ec2.terminate_instances(InstanceIds=[iid])
    return iid


def test_running_job_shows_last_progress_line(aws):
    jid = job(aws)
    iid = machine(aws, jid)
    d = f"pipeline/{ALICE}/{jid}/"
    aws.put(d + "status.json", b'{"phase": "running", "detail": "Pipeline is running"}')
    lines = example("progress.jsonl").decode().splitlines()
    cut = next(i for i, l in enumerate(lines) if '"step_key": "training"' in l and '"event": "progress"' in l)
    # end with a line without "progress" (stage_finished): the last progress line counts
    tail = lines[:cut + 1] + ['{"stage": "colmap", "event": "stage_finished", "status": "succeeded"}']
    aws.put(d + "progress.jsonl", "\n".join(tail).encode())
    v = aws.mod.list_jobs(ALICE)[0]
    expected = json.loads(lines[cut])
    assert v["status"] == "running" and v["stepKey"] == "training" and v["stepNumber"] == 3
    assert v["progress"] == expected["progress"] and v["message"] == expected["message"]
    assert iid and v["error"] is None


def test_finished_job_reads_result(aws):
    jid = job(aws)
    d = f"pipeline/{ALICE}/{jid}/"
    aws.put(d + "status.json", b'{"phase": "done"}')
    aws.put(d + "output/result.json", example("result-erfolg.json"))
    v = aws.mod.get_job(ALICE, jid)
    assert v["status"] == "succeeded" and v["metrics"]["gaussians"] == 1827329
    assert v["warnings"][0]["code"] == "LOW_REGISTRATION"


def test_usd_job_lists_usd_and_old_jobs_count_as_ply(aws):
    old = job(aws)
    new = job(aws, id="20261210-091200-cd34", name="Neu", resultFolder="pipeline/Neu/", output="both")
    for jid in (old, new):
        aws.put(f"pipeline/{ALICE}/{jid}/status.json", b'{"phase": "done"}')
        aws.put(f"pipeline/{ALICE}/{jid}/output/result.json", example("result-erfolg.json"))
    v = aws.mod.get_job(ALICE, old)
    assert v["output"] == "ply" and v["files"] == ["scene.ply", "sparse_points.ply"]
    v = aws.mod.get_job(ALICE, new)
    assert v["status"] == "succeeded" and v["files"] == ["scene.ply", "sparse_points.ply", "scene.usd"]
    assert [w["code"] for w in v["warnings"]] == ["LOW_REGISTRATION"]


def test_failed_usd_conversion_keeps_the_ply_and_warns(aws):
    jid = job(aws, output="usd")
    d = f"pipeline/{ALICE}/{jid}/"
    aws.put(d + "status.json", b'{"phase": "done"}')
    aws.put(d + "output/result.json", example("result-erfolg.json"))
    aws.put(d + "convert.json", b'{"ok": false, "error": "USD conversion failed: the PLY file is truncated"}')
    v = aws.mod.get_job(ALICE, jid)
    assert v["status"] == "succeeded" and v["files"] == ["scene.ply", "sparse_points.ply"]
    assert v["warnings"][-1]["code"] == "USD_CONVERSION_FAILED" and "truncated" in v["warnings"][-1]["message"]


def test_converting_job_is_still_running(aws):
    jid = job(aws, output="both")
    machine(aws, jid)
    d = f"pipeline/{ALICE}/{jid}/"
    aws.put(d + "status.json", b'{"phase": "converting", "detail": "Converting to USD"}')
    aws.put(d + "output/result.json", example("result-erfolg.json"))
    v = aws.mod.get_job(ALICE, jid)
    assert v["status"] == "running" and v["phase"] == "converting"


def test_failed_job_shows_pipeline_error_and_hint(aws):
    jid = job(aws)
    aws.put(f"pipeline/{ALICE}/{jid}/output/result.json", example("result-fehler-aufnahmen.json"))
    v = aws.mod.get_job(ALICE, jid)
    assert v["status"] == "failed" and v["error"]["code"] == "SFM_TOO_FEW_REGISTERED"
    assert v["error"]["hint"].startswith("Die Aufnahmen")


def test_machine_failure_before_the_pipeline_ran(aws):
    jid = job(aws)
    aws.put(f"pipeline/{ALICE}/{jid}/status.json",
            b'{"phase": "failed", "detail": "The NVIDIA driver 550 is too old", "code": "GPU_DRIVER_TOO_OLD", "hint": "Ask"}')
    v = aws.mod.get_job(ALICE, jid)
    assert v["status"] == "failed" and v["error"]["code"] == "GPU_DRIVER_TOO_OLD"


def test_machine_gone_without_result_counts_as_failed(aws):
    jid = job(aws, createdTs=time.time() - 3600, instanceId="i-0123456789abcdef0")
    machine(aws, jid, state="terminated")
    v = aws.mod.get_job(ALICE, jid)
    assert v["status"] == "failed" and v["error"]["code"] == "MACHINE_GONE"


def test_no_capacity_is_shown(aws):
    jid = job(aws, launchError="No GPU capacity available right now")
    assert aws.mod.get_job(ALICE, jid)["error"]["code"] == "NO_MACHINE"


def test_jobs_of_other_users_are_invisible(aws):
    jid = job(aws, owner=BOB)
    assert aws.mod.list_jobs(ALICE) == []
    assert api_error(aws.mod.get_job, ALICE, jid).status == 404
    assert api_error(aws.mod.get_job, ALICE, "../" + BOB).status == 404


# ---------------------------------------------------------------- Cancel, delete, download
def test_cancel_writes_marker(aws):
    jid = job(aws)
    machine(aws, jid)
    assert aws.mod.cancel(ALICE, jid)["status"] == "cancelling"
    assert f"pipeline/{ALICE}/{jid}/cancel" in aws.keys()
    assert aws.mod.get_job(ALICE, jid)["status"] == "cancelling"
    assert api_error(aws.mod.delete, ALICE, jid).status == 409   # still running


def test_cancel_finished_job_is_refused(aws):
    jid = job(aws)
    aws.put(f"pipeline/{ALICE}/{jid}/output/result.json", example("result-erfolg.json"))
    assert api_error(aws.mod.cancel, ALICE, jid).status == 409


def test_delete_removes_only_the_job_folder(aws):
    jid = job(aws)
    other = job(aws, id="20261208-090000-ffff")
    aws.put(f"pipeline/{ALICE}/{jid}/output/result.json", example("result-erfolg.json"))
    aws.put(f"users/{ALICE}/pipeline/Labor/scene.ply")
    aws.mod.delete(ALICE, jid)
    assert aws.keys(f"pipeline/{ALICE}/{jid}/") == []
    assert aws.keys(f"pipeline/{ALICE}/{other}/") != []
    assert aws.keys(f"users/{ALICE}/pipeline/") == [f"users/{ALICE}/pipeline/Labor/scene.ply"]


def test_download_only_known_files(aws):
    jid = job(aws)
    aws.put(f"users/{ALICE}/pipeline/Labor/scene.ply")
    assert "pipeline/Labor/scene.ply" in aws.mod.download_url(ALICE, jid, "scene.ply")["url"]
    assert api_error(aws.mod.download_url, ALICE, jid, "job.json").status == 400
    assert api_error(aws.mod.download_url, ALICE, jid, "cameras.json").status == 404
    assert api_error(aws.mod.download_url, ALICE, jid, "scene.usd").status == 404
    aws.put(f"users/{ALICE}/pipeline/Labor/scene.usd")
    assert "pipeline/Labor/scene.usd" in aws.mod.download_url(ALICE, jid, "scene.usd")["url"]


def test_deleting_a_user_removes_jobs_and_machine(aws):
    jid = job(aws)
    iid = machine(aws, jid)
    aws.mod.delete_user(ALICE)
    assert aws.keys(f"pipeline/{ALICE}/") == []
    state = aws.ec2.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]["State"]["Name"]
    assert state in ("shutting-down", "terminated")


# ---------------------------------------------------------------- Machines
def test_pipeline_machines_are_not_isaac_machines(aws):
    jid = job(aws)
    machine(aws, jid)
    assert aws.ec2ops.find_instance(ALICE) is None
    assert len(aws.ec2ops.list_instances(ALICE, kind="pipeline")) == 1
    assert len(aws.ec2ops.list_instances(kind="all")) == 1


def test_launch_worker_starts_tagged_self_terminating_machine(aws, monkeypatch):
    jid = job(aws, email="alice@example.com")
    calls = []
    real = aws.ec2ops.ec2.run_instances
    monkeypatch.setattr(aws.ec2ops.ec2, "run_instances", lambda **kw: calls.append(kw) or real(**kw))
    aws.mod.launch_worker(ALICE, jid)
    (kw,) = calls
    assert kw["InstanceType"] == "g6e.xlarge" and kw["SecurityGroupIds"] == [aws.sg]
    assert kw["InstanceInitiatedShutdownBehavior"] == "terminate"
    tags = {t["Key"]: t["Value"] for t in kw["TagSpecifications"][0]["Tags"]}
    assert tags["Role"] == "pipeline" and tags["PipelineJob"] == jid and tags["Owner"] == ALICE
    meta = json.loads(aws.s3.get_object(Bucket=BUCKET, Key=f"pipeline/{ALICE}/{jid}/job.json")["Body"].read())
    assert meta["instanceId"].startswith("i-") and meta["instanceType"] == "g6e.xlarge"
    aws.mod.launch_worker(ALICE, jid)   # a second (retried) call doesn't start another machine
    assert len(calls) == 1


def test_launch_worker_respects_early_cancel(aws, monkeypatch):
    jid = job(aws)
    aws.put(f"pipeline/{ALICE}/{jid}/cancel")
    monkeypatch.setattr(aws.ec2ops.ec2, "run_instances", lambda **kw: pytest.fail("must not launch"))
    aws.mod.launch_worker(ALICE, jid)
    assert aws.mod.get_job(ALICE, jid)["status"] == "cancelled"


# ---------------------------------------------------------------- Job machine script
def test_rendered_user_data_fits_and_is_complete(aws):
    data = aws.mod.user_data(ALICE, "20261209-091200-ab12", "p-test")
    assert len(data) < 16 * 1024   # EC2's limit for user data
    script = gzip.decompress(data).decode()
    assert not re.search(r"__[A-Z_]+__", script)
    assert f'OWNER="{ALICE}"' in script and 'IMAGE_TAG="p-test"' in script
    assert "for stage in preprocess colmap fvdb convert" in script and '-convert:$IMAGE_TAG" /out/scene.ply /out/scene.usd' in script
    assert "cat > /opt/isaac/creds.py <<'CREDS'" in script and 'URL, REGION, CACHE = "https://abcdefghij' in script
    path = os.path.join(os.path.dirname(__file__), ".rendered_pipeline_userdata.sh")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(script)
        subprocess.run(["bash", "-n", path], check=True)
    finally:
        os.remove(path)
