"""Routes /files* - private file storage per user under s3://<bucket>/users/<sub>/

Paths are relative to the user's folder. Folder paths end with "/". S3 has no real folders:
an empty folder is a zero-byte marker object "path/" (as in the S3 console and rclone's
--s3-directory-markers), and a folder also exists implicitly while keys below it exist.
The GPU machine mirrors this folder to Isaac Sim's /workspace with rclone bisync (userdata.sh).
"""
import os
import time

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from common import ApiError, body, route, user_sub, wrap

REGION = os.environ["AWS_REGION"]
BUCKET = os.environ["FILES_BUCKET"]
s3 = boto3.client("s3", region_name=REGION,
                  endpoint_url=f"https://s3.{REGION}.amazonaws.com",
                  config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))

MAX_PATH = 900            # S3 keys may have 1024 bytes; "users/<sub>/" takes the rest
MAX_ITEMS = 1000          # paths / moves per request
TIME_BUDGET = 20          # seconds; the HTTP API gives up after 30 s, the client continues with "resume"
SINGLE_COPY_LIMIT = 5 * 1024 ** 3   # copy_object handles up to 5 GB, larger objects need a multipart copy
SYNC_FILE = ".isaac-sync"           # kept by the machine's sync (userdata.sh); hidden here and protected


# ---------------------------------------------------------------- Paths
def _clean(rel, folder=False):
    """Normalised relative path; folders end with "/". Rejects anything that could leave the user's folder."""
    if not isinstance(rel, str):
        raise ApiError(400, "Invalid path.")
    rel = rel.strip()
    if any(ord(c) < 32 or c in "\\\x7f" for c in rel):
        raise ApiError(400, "Invalid path: control characters and backslashes are not allowed.")
    if rel.endswith("/") and not folder:
        raise ApiError(400, "Invalid file name: it ends with '/'.")
    parts = rel.strip("/").split("/")
    if any(p.strip() in ("", ".", "..") for p in parts):
        raise ApiError(400, "Invalid path.")
    norm = "/".join(parts) + ("/" if folder else "")
    if parts[0] == SYNC_FILE:
        raise ApiError(400, f"'{SYNC_FILE}' is used by the workspace sync and can't be changed.")
    if len(norm.encode()) > MAX_PATH:
        raise ApiError(400, "Path is too long.")
    return norm


def _parents(rel):
    """'a/b/c.usd' or 'a/b/c/' -> ['a/', 'a/b/']"""
    parts = rel.rstrip("/").split("/")[:-1]
    return ["/".join(parts[:i]) + "/" for i in range(1, len(parts) + 1)]


def _list(prefix):
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix):
        yield from page.get("Contents", [])


def _file_exists(key):
    try:
        s3.head_object(Bucket=BUCKET, Key=key)
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def _folder_exists(prefix):
    return s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix, MaxKeys=1).get("KeyCount", 0) > 0


def _check_target(root, rel, allow_overwrite=False):
    """A file and a folder with the same name can't both exist on the machine's disk, so refuse that,
    and refuse paths below an existing file."""
    name = rel.rstrip("/")
    if rel.endswith("/"):
        if _file_exists(root + name):
            raise ApiError(409, f"A file named '{name}' already exists.")
        if _folder_exists(root + rel):
            raise ApiError(409, f"A folder named '{name}' already exists.")
    else:
        if _folder_exists(root + rel + "/"):
            raise ApiError(409, f"A folder named '{name}' already exists.")
        if not allow_overwrite and _file_exists(root + rel):
            raise ApiError(409, f"A file named '{name}' already exists.")
    for p in _parents(rel):
        if _file_exists(root + p.rstrip("/")):
            raise ApiError(409, f"'{p.rstrip('/')}' is a file, not a folder.")


def _keep_folders(root, folders):
    """Deleting or moving the last item out of a folder would make the (implicit) folder disappear.
    Like on a normal disk the folder stays: write its marker if it is now empty."""
    for f in sorted(folders):
        if f and not _folder_exists(root + f):
            s3.put_object(Bucket=BUCKET, Key=root + f, Body=b"")


def _delete_keys(keys):
    keys = list(keys)
    for i in range(0, len(keys), 1000):
        r = s3.delete_objects(Bucket=BUCKET, Delete={"Quiet": True, "Objects": [{"Key": k} for k in keys[i:i + 1000]]})
        if r.get("Errors"):
            e = r["Errors"][0]
            raise ApiError(500, f"Could not delete '{e['Key']}': {e.get('Code')}")
    return len(keys)


def _copy(src, dst, size):
    if size <= SINGLE_COPY_LIMIT:
        s3.copy_object(Bucket=BUCKET, Key=dst, CopySource={"Bucket": BUCKET, "Key": src}, MetadataDirective="COPY")
    else:
        s3.copy({"Bucket": BUCKET, "Key": src}, BUCKET, dst)


def _items(data, key):
    items = data.get(key)
    if not isinstance(items, list) or not items:
        raise ApiError(400, f"'{key}' must be a non-empty list.")
    if len(items) > MAX_ITEMS:
        raise ApiError(400, f"At most {MAX_ITEMS} items per request.")
    return items


# ---------------------------------------------------------------- Routes
def _listing(root):
    files, folders = [], set()
    for o in _list(root):
        rel = o["Key"][len(root):]
        if not rel or rel == SYNC_FILE:
            continue
        if rel.endswith("/"):
            folders.add(rel)
        else:
            files.append({"name": rel, "size": o["Size"], "lastModified": o["LastModified"].isoformat()})
        folders.update(_parents(rel))
    files.sort(key=lambda f: f["name"].lower())
    return {"files": files, "folders": sorted(folders, key=str.lower),
            "totalSize": sum(f["size"] for f in files), "count": len(files)}


def _is_folder_path(p):
    return isinstance(p, str) and p.strip().endswith("/")


def _delete(root, paths):
    keys, parents, folders = set(), set(), []
    for p in paths:
        rel = _clean(p, folder=_is_folder_path(p))
        parents.update(_parents(rel)[-1:])
        if rel.endswith("/"):
            folders.append(rel)
            keys.update(o["Key"] for o in _list(root + rel))
        else:
            keys.add(root + rel)
    n = _delete_keys(sorted(keys))
    # the folders the items were in stay, unless they were deleted themselves
    _keep_folders(root, {f for f in parents if not any(f.startswith(d) for d in folders)})
    return n


def _move(root, moves, resume):
    """Moves (renames) files and folders. Each object is copied, then its source deleted, so an
    interrupted move never loses data. After TIME_BUDGET seconds it stops and answers remaining=true;
    the client repeats the same request with resume=true until remaining is false."""
    started = time.monotonic()
    pairs = []
    for m in moves:
        if not isinstance(m, dict):
            raise ApiError(400, "Each move needs 'from' and 'to'.")
        src_raw, dst_raw = m.get("from"), m.get("to")
        is_folder = _is_folder_path(src_raw)
        if is_folder != _is_folder_path(dst_raw):
            raise ApiError(400, "Move a folder to a folder path (ending with '/') and a file to a file path.")
        src, dst = _clean(src_raw, is_folder), _clean(dst_raw, is_folder)
        if src == dst:
            continue
        if is_folder and dst.startswith(src):
            raise ApiError(400, f"Cannot move the folder '{src.rstrip('/')}' into itself.")
        pairs.append((src, dst, is_folder))

    targets = [d for _, d, _ in pairs]
    if len(set(targets)) != len(targets):
        raise ApiError(409, "Two items would get the same name.")
    if not resume:
        for src, dst, is_folder in pairs:
            if not (_folder_exists(root + src) if is_folder else _file_exists(root + src)):
                raise ApiError(404, f"'{src.rstrip('/')}' does not exist.")
            _check_target(root, dst)

    moved, left_parents = 0, set()
    for src, dst, is_folder in pairs:
        left_parents.update(_parents(src)[-1:])
        objects = list(_list(root + src)) if is_folder else [
            o for o in _list(root + src) if o["Key"] == root + src]
        for o in objects:
            if time.monotonic() - started > TIME_BUDGET:
                return {"moved": moved, "remaining": True}
            new_key = root + dst + o["Key"][len(root + src):]
            _copy(o["Key"], new_key, o["Size"])
            s3.delete_object(Bucket=BUCKET, Key=o["Key"])
            moved += 1
    _keep_folders(root, {f for f in left_parents if not any(f.startswith(s) for s, _, isf in pairs if isf)})
    return {"moved": moved, "remaining": False}


def _handle(event):
    owner = user_sub(event)
    root = f"users/{owner}/"
    r = route(event)
    qs = event.get("queryStringParameters") or {}

    if r == "GET /files":
        return 200, _listing(root)

    if r == "POST /files/upload-url":
        rel = _clean(body(event).get("name"))
        _check_target(root, rel, allow_overwrite=True)   # uploading the same name replaces the file
        url = s3.generate_presigned_url("put_object", Params={"Bucket": BUCKET, "Key": root + rel}, ExpiresIn=900)
        return 200, {"url": url}

    if r == "GET /files/download-url":
        rel = _clean(qs.get("name"))
        fname = rel.rsplit("/", 1)[-1].replace('"', "")
        url = s3.generate_presigned_url("get_object", ExpiresIn=900, Params={
            "Bucket": BUCKET, "Key": root + rel,
            "ResponseContentDisposition": f'attachment; filename="{fname}"'})
        return 200, {"url": url}

    if r == "POST /files/folder":
        rel = _clean(body(event).get("path"), folder=True)
        if _folder_exists(root + rel):
            return 200, {"folder": rel, "created": False}
        _check_target(root, rel)
        s3.put_object(Bucket=BUCKET, Key=root + rel, Body=b"")
        return 200, {"folder": rel, "created": True}

    if r == "POST /files/delete":
        return 200, {"deleted": _delete(root, _items(body(event), "paths"))}

    if r == "DELETE /files":   # single file, kept for older clients
        return 200, {"deleted": _delete(root, [qs.get("name")]) > 0}

    if r == "POST /files/move":
        data = body(event)
        return 200, _move(root, _items(data, "moves"), bool(data.get("resume")))

    raise ApiError(404, "Unknown route.")


handler = wrap(_handle)
