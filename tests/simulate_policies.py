"""Proves with AWS's own policy engine (IAM policy simulator) that a GPU machine reaches only its owner's files,
and a pipeline job machine only its owner's files and its own job's folder.

    python3 tests/simulate_policies.py            (needs AWS credentials, e.g. in CloudShell; it creates
                                                  and changes nothing)

It takes the policies exactly as deployed: InstanceRole and MachineFilesRole from template.yaml, and the
session policy that src/credentials.py builds for a machine of user ALICE. The simulator then evaluates
what the machine may do with
  1. the keys from the credential broker (MachineFilesRole limited by the session policy; AWS allows
     only what both allow - the simulator's "permissions boundary" input has the same effect),
  2. its own instance role (what any program on the machine gets from the metadata service).
Exit code 0 = every result as expected.

Without the right iam:SimulateCustomPolicy (e.g. the IsaacSimDeveloper SSO role) the script falls back to
IAM Access Analyzer (access-analyzer:CheckAccessNotGranted). That checks one policy at a time:
  - "denied" is proven on the session policy alone (the keys can never do more than the session policy),
  - "allowed" needs both MachineFilesRole and the session policy to grant it.
Access Analyzer can't be given request details such as s3:prefix, so checks of actions the policies allow
only under a condition (ListBucket, the lambda invokes) are left out there; the ListBucket condition is
checked in test_credentials.py.
"""
import json
import os
import sys

import boto3
import yaml
from botocore.config import Config
from botocore.exceptions import ClientError

HERE = os.path.dirname(os.path.abspath(__file__))
PARTITION, REGION, ACCOUNT = "aws", "eu-central-1", "123456789012"   # placeholders, nothing is accessed
STACK, BUCKET = "isaac-sim-dashboard", "isaac-sim-dashboard-filesbucket-example"
ALICE = "11111111-2222-3333-4444-555555555555"
BOB = "99999999-8888-7777-6666-555555555555"
IID, OTHER_IID = "i-0aaaaaaaaaaaaaaaa", "i-0bbbbbbbbbbbbbbbb"
JOB, OTHER_JOB = "20261209-091200-ab12", "20261208-150000-cd34"
B = f"arn:aws:s3:::{BUCKET}"
FN = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{STACK}-credentials"


# ---------------------------------------------------------------- policies from the template
class Loader(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {"!" + suffix: value}


Loader.add_multi_constructor("!", _tag)
VALUES = {"FilesBucket.Arn": B, "AWS::Partition": PARTITION, "AWS::Region": REGION,
          "AWS::AccountId": ACCOUNT, "AWS::StackName": STACK}


def resolve(x):
    if isinstance(x, dict):
        if "!Sub" in x:
            s = x["!Sub"]
            for k, v in VALUES.items():
                s = s.replace("${" + k + "}", v)
            assert "${" not in s, f"unresolved: {s}"
            return s
        if "!GetAtt" in x:
            return VALUES[x["!GetAtt"]]
        return {k: resolve(v) for k, v in x.items()}
    if isinstance(x, list):
        return [resolve(v) for v in x]
    return x


def role_policies(template, name):
    return [json.dumps(resolve(p["PolicyDocument"])) for p in template["Resources"][name]["Properties"]["Policies"]]


def _credentials():
    os.environ.update(PROJECT=STACK, FILES_BUCKET=BUCKET, INSTANCE_ROLE_NAME="x", MACHINE_FILES_ROLE_ARN="x",
                      AWS_DEFAULT_REGION=REGION)
    sys.path.insert(0, os.path.join(HERE, "..", "src"))
    import credentials
    return credentials


def session_policy():
    return json.dumps(_credentials().session_policy(PARTITION, ALICE, IID))


def pipeline_session_policy():
    return json.dumps(_credentials().pipeline_policy(PARTITION, ALICE, JOB))


# ---------------------------------------------------------------- checks: (action, resource, context, allowed?)
def obj(key):
    return f"{B}/{key}"


def prefix(p):
    return [{"ContextKeyName": "s3:prefix", "ContextKeyValues": [p], "ContextKeyType": "string"}]


OBJECT_ACTIONS = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"]
FILE_CHECKS = (
    [(a, obj(f"users/{ALICE}/scene.usd"), [], True) for a in OBJECT_ACTIONS]
    + [(a, obj(f"users/{ALICE}/robots/arm/arm.usd"), [], True) for a in OBJECT_ACTIONS]
    + [("s3:PutObject", obj(f"users/{ALICE}/empty-folder/"), [], True)]          # rclone folder marker
    + [(a, obj(f"users/{BOB}/scene.usd"), [], False) for a in OBJECT_ACTIONS]     # another user's file
    + [(a, obj(f"users/{ALICE}0/x.usd"), [], False) for a in OBJECT_ACTIONS]      # a longer name with the same start
    + [(a, obj("users/x.usd"), [], False) for a in OBJECT_ACTIONS]
    + [("s3:PutObject", obj(f"users/{ALICE}"), [], False)]
    + [("s3:ListBucket", B, prefix(f"users/{ALICE}/"), True),
       ("s3:ListBucket", B, prefix(f"users/{ALICE}/robots/"), True),
       ("s3:ListBucket", B, prefix(f"users/{BOB}/"), False),
       ("s3:ListBucket", B, prefix("users/"), False),
       ("s3:ListBucket", B, prefix(""), False),
       ("s3:ListBucket", B, [], False),                                         # whole bucket
       ("s3:PutObject", obj(f"_status/{IID}.json"), [], True),
       ("s3:PutObject", obj(f"_status/{IID}.log"), [], True),
       ("s3:PutObject", obj(f"_status/{OTHER_IID}.json"), [], False),           # another machine's status
       ("s3:DeleteObject", obj(f"_status/{IID}.json"), [], False),
       ("s3:PutObject", obj(f"_status/launch-{ALICE}.json"), [], False),        # the dashboard's start status
       ("s3:GetObject", obj(f"_status/{OTHER_IID}.log"), [], False),
       ("s3:PutObject", f"arn:aws:s3:::other-bucket/users/{ALICE}/x", [], False),
       ("s3:DeleteBucket", B, [], False)]
    + [(a, obj(f"pipeline/{ALICE}/{JOB}/job.json"), [], False) for a in OBJECT_ACTIONS]   # pipeline jobs: not here
    + [("s3:ListBucket", B, prefix(f"pipeline/{ALICE}/"), False)]
)
# keys of a pipeline job machine running job JOB of ALICE
PIPELINE_CHECKS = (
    [("s3:GetObject", obj(f"users/{ALICE}/Labor/video.mp4"), [], True),                # the recordings
     ("s3:PutObject", obj(f"users/{ALICE}/pipeline/Labor/scene.ply"), [], True),        # the result
     ("s3:AbortMultipartUpload", obj(f"users/{ALICE}/pipeline/Labor/scene.ply"), [], True),
     ("s3:PutObject", obj(f"users/{ALICE}/scene.usd"), [], False),                      # no other writes
     ("s3:DeleteObject", obj(f"users/{ALICE}/Labor/video.mp4"), [], False),
     ("s3:DeleteObject", obj(f"users/{ALICE}/pipeline/Labor/scene.ply"), [], False)]
    + [(a, obj(f"pipeline/{ALICE}/{JOB}/output/result.json"), [], True) for a in OBJECT_ACTIONS]
    + [(a, obj(f"pipeline/{ALICE}/{OTHER_JOB}/job.json"), [], False) for a in OBJECT_ACTIONS]   # another job
    + [(a, obj(f"pipeline/{BOB}/{JOB}/job.json"), [], False) for a in OBJECT_ACTIONS]
    + [(a, obj(f"users/{BOB}/Labor/video.mp4"), [], False) for a in OBJECT_ACTIONS]
    + [("s3:PutObject", obj(f"_status/{IID}.json"), [], False),
       ("s3:ListBucket", B, prefix(f"users/{ALICE}/Labor/"), True),
       ("s3:ListBucket", B, prefix(f"pipeline/{ALICE}/{JOB}/cancel"), True),
       ("s3:ListBucket", B, prefix(f"pipeline/{ALICE}/"), False),
       ("s3:ListBucket", B, prefix(f"users/{BOB}/"), False),
       ("s3:ListBucket", B, [], False)]
)
INSTANCE_ROLE_CHECKS = (
    [(a, r, c, False) for a, r, c, _ in FILE_CHECKS]                            # no S3 rights at all
    + [("lambda:InvokeFunctionUrl", FN,
        [{"ContextKeyName": "lambda:FunctionUrlAuthType", "ContextKeyValues": ["AWS_IAM"], "ContextKeyType": "string"}], True),
       ("lambda:InvokeFunction", FN,
        [{"ContextKeyName": "lambda:InvokedViaFunctionUrl", "ContextKeyValues": ["true"], "ContextKeyType": "boolean"}], True),
       # direct invoke (could carry a made-up caller identity in the event)
       ("lambda:InvokeFunction", FN,
        [{"ContextKeyName": "lambda:InvokedViaFunctionUrl", "ContextKeyValues": ["false"], "ContextKeyType": "boolean"}], False),
       ("lambda:InvokeFunction", FN, [], False),
       ("lambda:InvokeFunctionUrl", f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{STACK}-instance",
        [{"ContextKeyName": "lambda:FunctionUrlAuthType", "ContextKeyValues": ["AWS_IAM"], "ContextKeyType": "string"}], False)]
)


def simulate(iam, policies, checks, boundary=None):
    failures = 0
    for action, resource, context, expected in checks:
        kw = {"PolicyInputList": policies, "ActionNames": [action], "ResourceArns": [resource]}
        if context:
            kw["ContextEntries"] = context
        if boundary:
            kw["PermissionsBoundaryPolicyInputList"] = [boundary]
        r = iam.simulate_custom_policy(**kw)["EvaluationResults"][0]
        allowed = r["EvalDecision"] == "allowed"
        ok = allowed == expected
        failures += not ok
        ctx = f"  [{context[0]['ContextKeyName']}={context[0]['ContextKeyValues'][0]!r}]" if context else ""
        res = resource.replace(B, "bucket").replace(ALICE, "ALICE").replace(BOB, "BOB")
        print(f"  {'ok  ' if ok else 'FAIL'} {'ALLOWED' if allowed else 'denied '}  {action:26} {res}{ctx}")
    return failures


def conditioned_actions(policies):
    """Actions the policies allow only under a condition; Access Analyzer would report them as granted."""
    found = set()
    for p in policies:
        for st in json.loads(p)["Statement"]:
            if "Condition" in st:
                found.update([st["Action"]] if isinstance(st["Action"], str) else st["Action"])
    return found


def analyze(aa, policies, checks, both=None):
    """Same checks with IAM Access Analyzer. policies: deny proven on these; both: allow needs these too."""
    failures = skipped = 0
    conditioned = conditioned_actions(policies + (both or []))
    for action, resource, context, expected in checks:
        if context or action in conditioned:
            skipped += 1
            continue
        def granted(policy):
            r = aa.check_access_not_granted(policyDocument=policy, policyType="IDENTITY_POLICY",
                                            access=[{"actions": [action], "resources": [resource]}])
            return r["result"] == "FAIL"   # FAIL = the policy does grant it
        if expected:
            allowed = all(any(granted(p) for p in group) for group in [policies] + ([both] if both else []))
        else:
            allowed = any(granted(p) for p in policies)
        ok = allowed == expected
        failures += not ok
        res = resource.replace(B, "bucket").replace(ALICE, "ALICE").replace(BOB, "BOB")
        print(f"  {'ok  ' if ok else 'FAIL'} {'ALLOWED' if allowed else 'denied '}  {action:26} {res}")
    print(f"  ({skipped} checks skipped: they depend on request details or conditions ({', '.join(sorted(conditioned))}),"
          " which Access Analyzer can't take)")
    return failures


def ssm_core_policy(iam):
    """The AWS-managed policy InstanceRole also has (None if we may not read it)."""
    arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
    try:
        version = iam.get_policy(PolicyArn=arn)["Policy"]["DefaultVersionId"]
        return json.dumps(iam.get_policy_version(PolicyArn=arn, VersionId=version)["PolicyVersion"]["Document"])
    except ClientError as e:
        print(f"  note: AmazonSSMManagedInstanceCore not checked ({e.response['Error']['Code']} on iam:GetPolicy)")
        return None


def main():
    with open(os.path.join(HERE, "..", "template.yaml"), encoding="utf-8") as f:
        template = yaml.load(f, Loader=Loader)
    cfg = Config(retries={"mode": "standard", "max_attempts": 10})
    iam = boto3.client("iam", config=cfg)
    files_role, session = role_policies(template, "MachineFilesRole"), session_policy()
    instance_role = role_policies(template, "InstanceRole")
    ssm_core = ssm_core_policy(iam)
    if ssm_core:
        instance_role.append(ssm_core)

    try:
        iam.simulate_custom_policy(PolicyInputList=[session], ActionNames=["s3:GetObject"], ResourceArns=[B + "/x"])
        use_simulator = True
    except ClientError as e:
        if e.response["Error"]["Code"] != "AccessDenied":
            raise
        use_simulator = False
        print("No right to use the IAM policy simulator, using IAM Access Analyzer instead.\n")
        aa = boto3.client("accessanalyzer", config=cfg)

    print(f"1) Keys from the credential broker for {IID}, a machine of ALICE (MachineFilesRole + session policy)")
    if use_simulator:
        failures = simulate(iam, files_role, FILE_CHECKS, boundary=session)
    else:
        failures = analyze(aa, [session], FILE_CHECKS, both=files_role)
    print(f"\n2) Keys for a pipeline job machine of ALICE, job {JOB} (MachineFilesRole + pipeline session policy)")
    pipeline_session = pipeline_session_policy()
    if use_simulator:
        failures += simulate(iam, files_role, PIPELINE_CHECKS, boundary=pipeline_session)
    else:
        failures += analyze(aa, [pipeline_session], PIPELINE_CHECKS, both=files_role)
    print(f"\n3) The machine's own instance role (InstanceRole{' + AmazonSSMManagedInstanceCore' if ssm_core else ''})")
    if use_simulator:
        failures += simulate(iam, instance_role, INSTANCE_ROLE_CHECKS)
    else:
        failures += analyze(aa, instance_role, INSTANCE_ROLE_CHECKS)
    print(f"\n{'All results as expected.' if not failures else f'{failures} unexpected result(s).'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
