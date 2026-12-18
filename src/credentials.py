"""Credential broker for the GPU machines (Lambda function URL, AWS_IAM auth).

Users can run their own Python code on their machine, and every program on the machine can use the
machine's role. So that role gets no S3 rights at all. Instead, the machine asks this function for
keys (via /opt/isaac/creds.py, see userdata.sh). The function
  1. takes the caller's identity from the signed request (AWS checked the signature; the machine
     cannot fake it): arn:aws:sts::<account>:assumed-role/<InstanceRole>/<instance-id>,
  2. reads the instance's Owner tag (set by the dashboard at launch; the machine cannot change tags),
  3. returns 15-minute keys of MachineFilesRole, limited by a session policy to
     users/<owner>/ and the machine's own status files _status/<instance-id>.json/.log.
     A pipeline job machine (tag Role=pipeline, see pipeline.py) gets other keys instead: it may read
     its owner's files, write the result to users/<owner>/pipeline/ and use its job's folder
     pipeline/<owner>/<job>/.

Nothing is created per user or per machine, so there is nothing to clean up.
"""
import json
import os
import re

import boto3
from botocore.exceptions import ClientError

from common import log

PROJECT = os.environ["PROJECT"]
BUCKET = os.environ["FILES_BUCKET"]
INSTANCE_ROLE_NAME = os.environ["INSTANCE_ROLE_NAME"]
FILES_ROLE_ARN = os.environ["MACHINE_FILES_ROLE_ARN"]
DURATION = 900   # seconds, the minimum; the machine asks again before the keys expire
# A machine that is shutting down or terminated gets no new keys. "stopping" is allowed because
# the machine copies its last changes to S3 while it stops.
ALLOWED_STATES = {"pending", "running", "stopping"}

ec2 = boto3.client("ec2")
sts = boto3.client("sts")

CALLER = re.compile(r"arn:(aws[a-z-]*):sts::(\d{12}):assumed-role/([\w+=,.@-]+)/(i-[0-9a-f]{8,32})")
SUB = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
JOB = re.compile(r"[A-Za-z0-9._-]{1,64}")
ROLE_TAG, PIPELINE, JOB_TAG = "Role", "pipeline", "PipelineJob"   # same as ec2ops / pipeline.py


class Denied(Exception):
    pass


def session_policy(partition, owner, instance_id):
    """What the returned keys may do. AWS allows only what both this policy and the role allow."""
    bucket = f"arn:{partition}:s3:::{BUCKET}"
    home = f"users/{owner}/"
    return {
        "Version": "2012-10-17",
        "Statement": [
            {   # rclone: read, write, delete, copy (= get + put), multipart uploads of big files
                "Sid": "OwnFiles", "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject",
                           "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"],
                "Resource": f"{bucket}/{home}*",
            },
            {   # rclone checks once whether "users/<owner>" itself is a file (normally: not found)
                "Sid": "OwnFolderCheck", "Effect": "Allow",
                "Action": "s3:GetObject", "Resource": f"{bucket}/users/{owner}",
            },
            {   # listing only inside the own folder
                "Sid": "ListOwnFiles", "Effect": "Allow",
                "Action": "s3:ListBucket", "Resource": bucket,
                "Condition": {"StringLike": {"s3:prefix": [f"users/{owner}", f"{home}*"]}},
            },
            {   # boot status and boot log of this machine only
                "Sid": "OwnStatus", "Effect": "Allow",
                "Action": "s3:PutObject",
                "Resource": [f"{bucket}/_status/{instance_id}.json", f"{bucket}/_status/{instance_id}.log"],
            },
        ],
    }


def pipeline_policy(partition, owner, job):
    """Keys of a pipeline job machine: read the recordings, write the result, use the job's folder."""
    bucket = f"arn:{partition}:s3:::{BUCKET}"
    home, job_dir = f"users/{owner}/", f"pipeline/{owner}/{job}/"
    rw = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]
    return {
        "Version": "2012-10-17",
        "Statement": [
            {"Sid": "ReadOwnFiles", "Effect": "Allow", "Action": "s3:GetObject", "Resource": f"{bucket}/{home}*"},
            {"Sid": "WriteResult", "Effect": "Allow",
             "Action": ["s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"],
             "Resource": f"{bucket}/{home}pipeline/*"},
            {"Sid": "JobFolder", "Effect": "Allow", "Action": rw, "Resource": f"{bucket}/{job_dir}*"},
            {"Sid": "ListOwnFiles", "Effect": "Allow", "Action": "s3:ListBucket", "Resource": bucket,
             "Condition": {"StringLike": {"s3:prefix": [f"{home}*", f"{job_dir}*"]}}},
        ],
    }


def _caller(event, account):
    iam = ((event.get("requestContext") or {}).get("authorizer") or {}).get("iam") or {}
    m = CALLER.fullmatch(iam.get("userArn") or "")
    if not m:
        raise Denied(f"caller is not an instance role session: {iam.get('userArn')!r}")
    partition, acct, role, iid = m.groups()
    if acct != account or role != INSTANCE_ROLE_NAME:
        raise Denied(f"caller role {acct}/{role} is not this stack's instance role")
    return partition, iid


def _owner(iid):
    try:
        res = ec2.describe_instances(InstanceIds=[iid])["Reservations"]
    except ClientError as e:
        raise Denied(f"instance {iid}: {e.response['Error']['Code']}")
    inst = next((i for r in res for i in r["Instances"]), None)
    if not inst:
        raise Denied(f"instance {iid} not found")
    tags = {t["Key"]: t["Value"] for t in inst.get("Tags", [])}
    if tags.get("Project") != PROJECT:
        raise Denied(f"instance {iid} does not belong to {PROJECT}")
    if inst["State"]["Name"] not in ALLOWED_STATES:
        raise Denied(f"instance {iid} is {inst['State']['Name']}")
    owner = tags.get("Owner", "")
    if not SUB.fullmatch(owner):
        raise Denied(f"instance {iid} has no valid Owner tag")
    job = None
    if tags.get(ROLE_TAG) == PIPELINE:
        job = tags.get(JOB_TAG, "")
        if not JOB.fullmatch(job):
            raise Denied(f"pipeline instance {iid} has no valid {JOB_TAG} tag")
    return owner, job


def _answer(status, data):
    return {"statusCode": status, "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
            "body": json.dumps(data)}


def handler(event, context):
    account = context.invoked_function_arn.split(":")[4]
    try:
        partition, iid = _caller(event, account)
        owner, job = _owner(iid)
    except Denied as e:
        log.warning("Denied: %s", e)
        return _answer(403, {"message": "Forbidden"})
    creds = sts.assume_role(
        RoleArn=FILES_ROLE_ARN, RoleSessionName=iid, DurationSeconds=DURATION,
        Policy=json.dumps(pipeline_policy(partition, owner, job) if job else session_policy(partition, owner, iid),
                          separators=(",", ":")),
    )["Credentials"]
    log.info("Keys for %s (owner %s) until %s", iid, owner, creds["Expiration"].isoformat())
    # format of the AWS CLI / SDK "credential_process"
    return _answer(200, {"Version": 1, "AccessKeyId": creds["AccessKeyId"],
                         "SecretAccessKey": creds["SecretAccessKey"], "SessionToken": creds["SessionToken"],
                         "Expiration": creds["Expiration"].isoformat()})
