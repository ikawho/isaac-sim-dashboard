"""Tests for the credential broker (src/credentials.py) and the machine's helper creds.py (in src/userdata.sh).

    pip install -r tests/requirements.txt
    python -m pytest tests

moto can't evaluate session policies, so whether the keys really can't reach another user's folder is
checked by AWS's own policy engine in tests/simulate_policies.py. Here we check that the broker
gives keys only to the right caller and always with the narrowed policy.
"""
import datetime
import gzip
import importlib
import json
import os
import re
import sys
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

SRC = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, SRC)

ACCOUNT = "123456789012"   # moto's default account
REGION = "eu-central-1"
BUCKET = "isaac-files-test"
PROJECT = "isaac-test"
ALICE = "11111111-2222-3333-4444-555555555555"
BOB = "99999999-8888-7777-6666-555555555555"
CONTEXT = SimpleNamespace(invoked_function_arn=f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{PROJECT}-credentials")


@pytest.fixture
def aws(monkeypatch):
    for k, v in {"AWS_DEFAULT_REGION": REGION, "AWS_REGION": REGION, "AWS_ACCESS_KEY_ID": "testing",
                 "AWS_SECRET_ACCESS_KEY": "testing", "PROJECT": PROJECT, "FILES_BUCKET": BUCKET,
                 "INSTANCE_ROLE_NAME": "isaac-test-InstanceRole-ABC",
                 "MACHINE_FILES_ROLE_ARN": f"arn:aws:iam::{ACCOUNT}:role/isaac-test-MachineFilesRole-XYZ"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        iam = boto3.client("iam")
        iam.create_role(RoleName="isaac-test-MachineFilesRole-XYZ", AssumeRolePolicyDocument="{}")
        import credentials
        credentials = importlib.reload(credentials)   # new boto3 clients inside the mock
        ec2 = boto3.client("ec2")
        ami = ec2.describe_images(Owners=["amazon"])["Images"][0]["ImageId"]

        def machine(tags, state="running"):
            iid = ec2.run_instances(ImageId=ami, MinCount=1, MaxCount=1, TagSpecifications=[{
                "ResourceType": "instance", "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}],
            )["Instances"][0]["InstanceId"]
            if state == "stopped":
                ec2.stop_instances(InstanceIds=[iid])
            elif state == "terminated":
                ec2.terminate_instances(InstanceIds=[iid])
            return iid

        calls = []
        real = credentials.sts.assume_role
        monkeypatch.setattr(credentials.sts, "assume_role", lambda **kw: calls.append(kw) or real(**kw))
        yield SimpleNamespace(mod=credentials, machine=machine, calls=calls)


def event(user_arn):
    return {"requestContext": {"authorizer": {"iam": {"userArn": user_arn, "accountId": ACCOUNT}}}}


def caller(iid, role="isaac-test-InstanceRole-ABC", account=ACCOUNT):
    return f"arn:aws:sts::{account}:assumed-role/{role}/{iid}"


def test_machine_gets_keys_only_for_its_owner(aws):
    iid = aws.machine({"Project": PROJECT, "Owner": ALICE})
    r = aws.mod.handler(event(caller(iid)), CONTEXT)
    assert r["statusCode"] == 200
    keys = json.loads(r["body"])
    assert keys["Version"] == 1 and keys["AccessKeyId"] and keys["SessionToken"]
    datetime.datetime.fromisoformat(keys["Expiration"])   # format the AWS CLI / SDKs expect

    (call,) = aws.calls
    assert call["RoleArn"].endswith("MachineFilesRole-XYZ") and call["RoleSessionName"] == iid
    assert call["DurationSeconds"] == 900
    policy = json.loads(call["Policy"])
    text = json.dumps(policy)
    assert BOB not in text and "users/*" not in text and '"*"' not in text
    by_sid = {s["Sid"]: s for s in policy["Statement"]}
    assert by_sid["OwnFiles"]["Resource"] == f"arn:aws:s3:::{BUCKET}/users/{ALICE}/*"
    assert by_sid["OwnFolderCheck"]["Resource"] == f"arn:aws:s3:::{BUCKET}/users/{ALICE}"
    assert by_sid["OwnFolderCheck"]["Action"] == "s3:GetObject"
    assert by_sid["ListOwnFiles"]["Condition"] == {"StringLike": {"s3:prefix": [f"users/{ALICE}", f"users/{ALICE}/*"]}}
    assert by_sid["OwnStatus"]["Resource"] == [f"arn:aws:s3:::{BUCKET}/_status/{iid}.json",
                                                f"arn:aws:s3:::{BUCKET}/_status/{iid}.log"]
    assert all(s["Effect"] == "Allow" for s in policy["Statement"])
    assert len(json.dumps(policy, separators=(",", ":"))) < 2048   # AWS limit for session policies


def test_two_machines_get_different_folders(aws):
    a = aws.machine({"Project": PROJECT, "Owner": ALICE})
    b = aws.machine({"Project": PROJECT, "Owner": BOB})
    assert aws.mod.handler(event(caller(a)), CONTEXT)["statusCode"] == 200
    assert aws.mod.handler(event(caller(b)), CONTEXT)["statusCode"] == 200
    pa, pb = (json.loads(c["Policy"]) for c in aws.calls)
    assert ALICE in json.dumps(pa) and BOB not in json.dumps(pa) and b not in json.dumps(pa)
    assert BOB in json.dumps(pb) and ALICE not in json.dumps(pb) and a not in json.dumps(pb)


def test_machine_may_stop_but_not_restart_after_termination(aws):
    stopped = aws.machine({"Project": PROJECT, "Owner": ALICE}, state="stopped")
    gone = aws.machine({"Project": PROJECT, "Owner": ALICE}, state="terminated")
    for iid in (stopped, gone):
        assert aws.mod.handler(event(caller(iid)), CONTEXT)["statusCode"] == 403
    assert aws.calls == []


@pytest.mark.parametrize("make_arn", [
    lambda iid: caller(iid, role="SomeOtherRole"),                   # another role in the account
    lambda iid: caller(iid, account="210987654321"),                  # same role name, other account
    lambda iid: f"arn:aws:sts::{ACCOUNT}:assumed-role/isaac-test-InstanceRole-ABC/not-an-instance",
    lambda iid: f"arn:aws:iam::{ACCOUNT}:user/admin",                  # an IAM user
    lambda iid: caller("i-0123456789abcdef0"),                        # instance that doesn't exist
    lambda iid: "",
])
def test_wrong_callers_get_nothing(aws, make_arn):
    iid = aws.machine({"Project": PROJECT, "Owner": ALICE})
    assert aws.mod.handler(event(make_arn(iid)), CONTEXT)["statusCode"] == 403
    assert aws.calls == []


@pytest.mark.parametrize("tags", [
    {"Project": "other-stack", "Owner": ALICE},   # machine of another install
    {"Project": PROJECT},                         # no owner
    {"Project": PROJECT, "Owner": "*"},           # would widen the policy
    {"Project": PROJECT, "Owner": f"{ALICE}/../{BOB}"},
])
def test_machines_without_valid_owner_get_nothing(aws, tags):
    iid = aws.machine(tags)
    assert aws.mod.handler(event(caller(iid)), CONTEXT)["statusCode"] == 403
    assert aws.calls == []


def test_pipeline_machine_gets_only_its_job_and_owner(aws):
    job = "20261209-091200-ab12"
    iid = aws.machine({"Project": PROJECT, "Owner": ALICE, "Role": "pipeline", "PipelineJob": job})
    assert aws.mod.handler(event(caller(iid)), CONTEXT)["statusCode"] == 200
    policy = json.loads(aws.calls[0]["Policy"])
    text = json.dumps(policy)
    assert BOB not in text and '"*"' not in text and "_status" not in text
    by_sid = {s["Sid"]: s for s in policy["Statement"]}
    bucket = f"arn:aws:s3:::{BUCKET}"
    assert by_sid["ReadOwnFiles"] == {"Sid": "ReadOwnFiles", "Effect": "Allow", "Action": "s3:GetObject",
                                      "Resource": f"{bucket}/users/{ALICE}/*"}
    assert by_sid["WriteResult"]["Resource"] == f"{bucket}/users/{ALICE}/pipeline/*"
    assert "s3:DeleteObject" not in by_sid["WriteResult"]["Action"]   # can't delete the user's files
    assert by_sid["JobFolder"]["Resource"] == f"{bucket}/pipeline/{ALICE}/{job}/*"
    assert by_sid["ListOwnFiles"]["Condition"] == {"StringLike": {"s3:prefix": [f"users/{ALICE}/*", f"pipeline/{ALICE}/{job}/*"]}}
    assert len(json.dumps(policy, separators=(",", ":"))) < 2048


@pytest.mark.parametrize("job", ["", "*", "a/b", "../x", "x" * 65])
def test_pipeline_machine_with_bad_job_tag_gets_nothing(aws, job):
    iid = aws.machine({"Project": PROJECT, "Owner": ALICE, "Role": "pipeline", "PipelineJob": job})
    assert aws.mod.handler(event(caller(iid)), CONTEXT)["statusCode"] == 403
    assert aws.calls == []


def test_event_without_identity_is_denied(aws):
    assert aws.mod.handler({}, CONTEXT)["statusCode"] == 403
    assert aws.mod.handler({"requestContext": {}}, CONTEXT)["statusCode"] == 403


# ---------------------------------------------------------------- the machine side (src/userdata.sh)
def userdata():
    with open(os.path.join(SRC, "userdata.sh"), encoding="utf-8") as f:
        return f.read()


def creds_module():
    src = re.search(r"cat > /opt/isaac/creds.py <<'CREDS'\n(.*?)\nCREDS\n", userdata(), re.S).group(1)
    src = src.replace("__CREDENTIALS_URL__", "https://abc123.lambda-url.eu-central-1.on.aws/") \
             .replace("__REGION__", REGION)
    ns = {"__name__": "creds"}
    exec(compile(src, "creds.py", "exec"), ns)
    return SimpleNamespace(**ns)


def test_creds_py_signature_matches_botocore(monkeypatch):
    import botocore.auth
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from botocore.credentials import Credentials

    c = creds_module()
    url = "https://abc123.lambda-url.eu-central-1.on.aws/"
    keys = {"AccessKeyId": "ASIAEXAMPLE", "SecretAccessKey": "secret/key+example", "Token": "token-123=="}
    now = datetime.datetime(2026, 11, 27, 12, 34, 56, tzinfo=datetime.timezone.utc)
    ours = c.signed(url, keys, now)

    monkeypatch.setattr(botocore.auth, "get_current_datetime", lambda *a, **k: now.replace(tzinfo=None))
    req = AWSRequest(method="GET", url=url)
    SigV4Auth(Credentials(keys["AccessKeyId"], keys["SecretAccessKey"], keys["Token"]), "lambda", REGION).add_auth(req)
    assert "SignedHeaders=host;x-amz-date;x-amz-security-token," in req.headers["Authorization"]
    assert ours["Authorization"] == req.headers["Authorization"]
    assert ours["x-amz-security-token"] == keys["Token"]


def test_creds_py_cache_expiry():
    c = creds_module()
    soon = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=2)
    later = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=12)
    assert not c.valid({"Expiration": soon.isoformat()})
    assert c.valid({"Expiration": later.isoformat()})


def test_rendered_user_data_fits_and_is_complete(monkeypatch):
    for k, v in {"PROJECT": PROJECT, "FILES_BUCKET": "isaac-sim-dashboard-filesbucket-abcdefghijkl",
                 "VPC_ID": "vpc-1", "SUBNETS": "subnet-1", "LAUNCH_TEMPLATE_ID": "lt-1",
                 "LAUNCH_TEMPLATE_VERSION": "1", "ISAAC_IMAGE": "nvcr.io/nvidia/isaac-sim:6.2.0",
                 "AWS_REGION": REGION, "AWS_DEFAULT_REGION": REGION, "INSTANCE_TYPES": "g6e.2xlarge",
                 "CREDENTIALS_URL": "https://abcdefghijklmnopqrstuvwxyz012345.lambda-url.eu-central-1.on.aws/"}.items():
        monkeypatch.setenv(k, v)
    import ec2ops
    ec2ops = importlib.reload(ec2ops)
    data = ec2ops._user_data(ALICE)
    assert len(data) < 16 * 1024   # EC2's limit for user data
    script = gzip.decompress(data).decode()
    assert not re.search(r"__[A-Z_]+__", script)
    assert f'OWNER="{ALICE}"' in script and 'URL, REGION, CACHE = "https://abcdefghij' in script
