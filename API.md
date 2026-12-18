# Isaac Sim Dashboard API v1.0

The dashboard web page uses this HTTP API for all of its work. Your own scripts and tools can call it to do the same things: start and stop a user's Isaac Sim GPU machine, read its setup progress, manage the user's private files, turn recordings into a 3D environment with the pipeline and, for administrators, manage users and all machines.

Every installation has its own API. All requests and responses use JSON, with UTF-8 encoding.

- [Before you start](#before-you-start)
- [Authentication](#authentication)
- [Errors](#errors)
- [Endpoint overview](#endpoint-overview)
- [Account](#account): `GET /me`
- [Machine](#machine): `/instance`, `/instance/log`, `/instance/start`, `/instance/stop`, `/instance/terminate`, `/instance/allow-ip`
- [Files](#files): `/files`, `/files/upload-url`, `/files/download-url`
- [Pipeline](#pipeline): `/pipeline/jobs`
- [Administration](#administration): `/admin/users`, `/admin/instances`
- [Shared objects](#shared-objects): Machine status, Capacity search, Pipeline job

---

## Before you start

You need three values from your installation: the **API URL**, the **sign-in domain** and the **client ID**. They are public, because the dashboard serves them to every browser in `config.js`. Ask your administrator for the dashboard URL, then read the three values from it:

```bash
DASHBOARD=https://d1234abcdefgh.cloudfront.net
curl -sS "$DASHBOARD/config.js"
```

```
window.APP_CONFIG = {
  apiUrl: "https://a1b2c3d4e5.execute-api.eu-central-1.amazonaws.com",
  cognitoDomain: "https://isaac-sim-dashboard-123456789012.auth.eu-central-1.amazoncognito.com",
  clientId: "4abcdefghijklmnopqrstuv567",
  region: "eu-central-1"
};
```

Store them in shell variables. All examples in this document use these variables:

```bash
CONFIG=$(curl -sS "$DASHBOARD/config.js")
API=$(printf '%s' "$CONFIG" | sed -n 's/.*apiUrl: "\([^"]*\)".*/\1/p')
COGNITO_DOMAIN=$(printf '%s' "$CONFIG" | sed -n 's/.*cognitoDomain: "\([^"]*\)".*/\1/p')
CLIENT_ID=$(printf '%s' "$CONFIG" | sed -n 's/.*clientId: "\([^"]*\)".*/\1/p')
echo "$API $COGNITO_DOMAIN $CLIENT_ID"
```

Some examples use [`jq`](https://jqlang.org/) to read values from JSON responses. It is preinstalled in AWS CloudShell; on your own computer, install it with your package manager.

**The base URL has no path prefix and no version segment.** For example, `GET /instance` is `GET https://a1b2c3d4e5.execute-api.eu-central-1.amazonaws.com/instance`.

---

## Authentication

Every endpoint requires a valid **access token** from the installation's Amazon Cognito user pool, sent as a Bearer token:

```
Authorization: Bearer <access token>
```

- Every request acts **as the signed-in user**. `/instance` and `/files` always refer to that user's own machine and files; there is no way to address another user's resources through them.
- Endpoints under `/admin/` additionally require the user to be in the `admins` group.
- Access tokens are valid for **60 minutes**. Refresh tokens are valid for **30 days**.

### Getting a token

Users can only sign in through the Cognito sign-in page in a browser (OAuth 2.0 authorization code flow with PKCE). Password sign-in through the API is disabled. For scripts, sign in once in the browser, copy the **refresh token**, and use it to get new access tokens with curl:

1. Open the dashboard and sign in as the user your script should act as.
2. In the same browser tab, open the developer tools (F12), switch to **Console**, and run:
   ```js
   sessionStorage.getItem("refresh_token")
   ```
3. Copy the value without the quotes. Close the tab when you're done. To be safe, don't click **Sign out**, because signing out can invalidate the token.
4. Exchange the refresh token for an access token:

```bash
REFRESH_TOKEN='paste-the-refresh-token-here'
TOKEN=$(curl -sS -X POST "$COGNITO_DOMAIN/oauth2/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  --data-urlencode grant_type=refresh_token \
  --data-urlencode client_id="$CLIENT_ID" \
  --data-urlencode refresh_token="$REFRESH_TOKEN" | jq -r .access_token)
```

Check that the token works:

```bash
curl -sS "$API/me" -H "Authorization: Bearer $TOKEN"
```

When you get `401 {"message":"Unauthorized"}` after an hour, run step 4 again. After 30 days, repeat steps 1–3.

Treat the refresh token like a password. Anyone who has it can act as that user for 30 days.

### Browser calls

Browsers may only call the API from the dashboard's own origin (CORS). Calls from scripts, servers and command-line tools aren't affected by this.

---

## Errors

Every error response has a JSON body. Errors come from two places, so check for both fields:

| Source | Body | Status codes |
|---|---|---|
| The API itself | `{"error": "<plain-English message>"}` | 400, 403, 404, 409, 500 |
| The API gateway, before your request reaches the API | `{"message": "<short text>"}` | 401, 404, 429, 500, 503 |

These errors can happen on **every** endpoint. Errors specific to one endpoint are listed under that endpoint.

| Status | Body | Cause |
|---|---|---|
| `401` | `{"message":"Unauthorized"}` | The `Authorization` header is missing, or the token is malformed, expired, or from another installation. Get a new access token. |
| `404` | `{"message":"Not Found"}` | No endpoint exists for this combination of method and path. Check spelling, the method, and that there is no trailing slash. |
| `429` | `{"message":"Too Many Requests"}` | You sent too many requests in a short time. Wait a few seconds and retry. |
| `500` | `{"error":"Internal error: <name>"}` | An unexpected error occurred while handling the request, for example a temporary AWS failure. `<name>` names the kind of error. Retry once; if it persists, give the name to your administrator. |
| `500` | `{"message":"Internal Server Error"}` | The API crashed before it could send a response. Retry once; if it persists, contact your administrator. |
| `503` | `{"message":"Service Unavailable"}` | The request took longer than 30 seconds and was cut off. It may still have finished in the background, so check the current state, for example with `GET /instance`, before you retry. |

All endpoints that read a JSON body can also return:

| Status | Body | Cause |
|---|---|---|
| `400` | `{"error":"Invalid JSON in request body."}` | The body isn't valid JSON. |

---

## Endpoint overview

| Method | Path | What it does | Admins only |
|---|---|---|---|
| `GET` | [`/me`](#get-me) | Returns who you are signed in as | |
| `GET` | [`/instance`](#get-instance) | Returns your machine's status | |
| `GET` | [`/instance/log`](#get-instancelog) | Returns your machine's setup log | |
| `POST` | [`/instance/start`](#post-instancestart) | Starts or creates your machine | |
| `POST` | [`/instance/stop`](#post-instancestop) | Stops your machine, keeping its disk | |
| `POST` | [`/instance/terminate`](#post-instanceterminate) | Deletes your machine and its disk | |
| `POST` | [`/instance/allow-ip`](#post-instanceallow-ip) | Lets your current IP address reach the stream | |
| `GET` | [`/files`](#get-files) | Lists your files and folders | |
| `POST` | [`/files/upload-url`](#post-filesupload-url) | Returns a temporary upload link for one file | |
| `GET` | [`/files/download-url`](#get-filesdownload-url) | Returns a temporary download link for one file | |
| `POST` | [`/files/folder`](#post-filesfolder) | Creates a folder | |
| `POST` | [`/files/delete`](#post-filesdelete) | Deletes files and folders | |
| `DELETE` | [`/files`](#delete-files) | Deletes one file (older form) | |
| `POST` | [`/files/move`](#post-filesmove) | Moves or renames files and folders | |
| `GET` | [`/pipeline/jobs`](#get-pipelinejobs) | Returns the pipeline's state and your jobs | |
| `POST` | [`/pipeline/jobs`](#post-pipelinejobs) | Starts a pipeline job | |
| `GET` | [`/pipeline/jobs/{id}`](#get-pipelinejobsid) | Returns one job | |
| `GET` | [`/pipeline/jobs/{id}/log`](#get-pipelinejobsidlog) | Returns the job machine's log | |
| `GET` | [`/pipeline/jobs/{id}/download-url`](#get-pipelinejobsiddownload-url) | Returns a temporary download link for a job's file | |
| `POST` | [`/pipeline/jobs/{id}/cancel`](#post-pipelinejobsidcancel) | Cancels a running job | |
| `DELETE` | [`/pipeline/jobs/{id}`](#delete-pipelinejobsid) | Deletes a finished job | |
| `GET` | [`/admin/users`](#get-adminusers) | Lists all users | Yes |
| `POST` | [`/admin/users`](#post-adminusers) | Invites a new user by email | Yes |
| `POST` | [`/admin/users/{username}`](#post-adminusersusername) | Changes a user's admin rights or enables/disables them | Yes |
| `DELETE` | [`/admin/users/{username}`](#delete-adminusersusername) | Deletes a user with their machine and files | Yes |
| `GET` | [`/admin/instances`](#get-admininstances) | Lists all machines | Yes |
| `POST` | [`/admin/instances/{id}/{action}`](#post-admininstancesidaction) | Stops or deletes any machine | Yes |

**Conventions in responses:**
- Fields that hold a date and time as a string (for example `launchTime`) use ISO 8601 in UTC, such as `2026-11-11T09:02:11+00:00`.
- Fields named `ts` or `phaseSince` are Unix timestamps in seconds, as decimal numbers.
- A field shown as `null` is present with the value `null`.
- A field described as "only when …" is missing entirely otherwise.

---

## Account

### `GET /me`

Returns the identity of the signed-in user and whether they are an administrator.

**Authentication:** any signed-in user.

**Request parameters:** none.

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `sub` | string | The user's permanent unique ID. Machines and files are stored under this ID. |
| `username` | string | The user's internal user name (a UUID). Use this value for `{username}` in the admin endpoints. |
| `admin` | boolean | `true` if the user is in the `admins` group. |

**Errors:** only the [common errors](#errors).

**Example:**

```bash
curl -sS "$API/me" -H "Authorization: Bearer $TOKEN"
```

```json
{"sub": "a1b2c3d4-0000-4000-8000-123456789abc", "username": "a1b2c3d4-0000-4000-8000-123456789abc", "admin": false}
```

---

## Machine

Each user has at most one machine. The typical sequence is:

1. Call `POST /instance/start`.
2. Poll `GET /instance` every 10–15 seconds until `phase` is `ready`, or until `lastError` is set.
3. Open `viewerUrl` in a Chromium-based browser.
4. Call `POST /instance/stop` when you're done.

A first start takes 20–30 minutes; a restart of a stopped machine takes a few minutes. Machines are stopped automatically after `maxSessionHours`.

> **Important: the machine's firewall uses the IP address the request comes from.** `POST /instance/start` and `POST /instance/allow-ip` replace the allowed address with the **caller's** public IP. If your script runs on a server, the server's address is allowed, not the address of the person watching the stream. Call these two endpoints from the network where the stream will be viewed.

### `GET /instance`

Returns the current status of your machine, including its setup progress and the result of the last start.

**Authentication:** any signed-in user.

**Request parameters:** none.

**Response:** `200 OK` with a [Machine status](#machine-status) object.

**Errors:** only the [common errors](#errors).

**Example:**

```bash
curl -sS "$API/instance" -H "Authorization: Bearer $TOKEN"
```

```json
{
  "state": "running",
  "instanceId": "i-0123456789abcdef0",
  "instanceType": "g6e.2xlarge",
  "zone": "eu-central-1a",
  "publicIp": "3.120.10.20",
  "launchTime": "2026-11-11T09:02:11+00:00",
  "owner": "a1b2c3d4-0000-4000-8000-123456789abc",
  "ownerEmail": "user@example.com",
  "runningHours": 0.42,
  "phase": "ready",
  "detail": "Isaac Sim is ready",
  "phaseSince": 1762853012.4,
  "viewerUrl": "http://3.120.10.20:8210",
  "lastError": null,
  "search": null,
  "allowedIps": ["203.0.113.7"],
  "signalPort": 49100,
  "streamPort": 47998,
  "maxSessionHours": 4.0
}
```

### `GET /instance/log`

Returns the last 300 lines of your machine's setup log.

The machine uploads this log every 15 seconds while it sets up and runs Isaac Sim. Use it to see why a start is slow or failed.

**Authentication:** any signed-in user.

**Request parameters:** none.

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `log` | string | The log text, with lines separated by `\n`. Empty if the machine hasn't uploaded a log since its last start. |
| `updated` | string or `null` | When the log was last uploaded (ISO 8601). `null` if there is no log yet. |

**Errors:**

| Status | Body | Cause |
|---|---|---|
| `404` | `{"error":"No instance exists."}` | You have no machine. Start one first. |

**Example:**

```bash
curl -sS "$API/instance/log" -H "Authorization: Bearer $TOKEN" | jq -r .log | tail -20
```

```
+ 09:14:02 status pulling 'Downloading Isaac Sim container (about 20 GB on first start)'
+ 09:14:02 timeout 3600 docker pull nvcr.io/nvidia/isaac-sim:6.2.0
6.2.0: Pulling from nvidia/isaac-sim
...
```

### `POST /instance/start`

Starts your machine, or creates a new one if you have none.

The request returns immediately. The search for a free GPU machine runs in the background, so follow it with [`GET /instance`](#get-instance).

**Authentication:** any signed-in user.

**Request parameters:** none. No body is needed.

**What happens, depending on your machine's current state:**

| Current state | Effect |
|---|---|
| `none` (no machine) | Searches for a free GPU machine across all configured machine types and availability zones, and creates it. The response has `state: "requesting"`. |
| `stopped` | Restarts the machine in its own zone; it switches to a fallback machine type if its own type has no capacity. The response has `state: "requesting"`. A machine set up by an older version (v1.2 or older) isn't restarted; see the `409` below. |
| `requesting` (a start is already running) | Nothing new starts. Returns the current status. |
| `pending` or `running` | Nothing starts. The firewall is set to the caller's IP address (like [`allow-ip`](#post-instanceallow-ip)), and the current status is returned. |
| `stopping` | Fails with `409`. |

In every case that starts something, the machine's firewall is set to the caller's IP address.

**Response:** `200 OK` with a [Machine status](#machine-status) object.

**Errors:**

| Status | Body | Cause |
|---|---|---|
| `409` | `{"error":"The instance is currently stopping. Please wait a moment and start it again."}` | The machine is shutting down. Wait until `GET /instance` shows `stopped`, then retry. |
| `409` | `{"error":"This machine was set up by an older version of the dashboard and can't reach your files anymore. Please delete it (your stored files are kept) and start a new one."}` | The stopped machine was created with v1.2 or older and can't use the storage anymore. Call [`POST /instance/terminate`](#post-instanceterminate), then start again. `GET /instance` shows the same text in `lastError` while such a machine is stopped. |

**Failures during the background search** don't appear in this response. `GET /instance` then shows `state` `none` or `stopped`, with the reason in `lastError` and the full search result in `search`. These messages stay visible for one hour:

| `lastError` | Cause |
|---|---|
| `No GPU capacity available right now (tried: <types>). Please try again in a few minutes.` | AWS had no free machine of any configured type in any zone. Try again later. |
| `The vCPU quota for G instances is exhausted. Please increase 'Running On-Demand G and VT instances' in Service Quotas.` | The AWS account isn't allowed to run more GPU machines. An administrator has to request a higher quota. |
| `Starting the machine timed out. Please try again.` | The background search didn't finish within 10 minutes. |
| `Internal error while starting: <name>` | An unexpected AWS error. Retry once, then contact your administrator. |

**Example:**

```bash
curl -sS -X POST "$API/instance/start" -H "Authorization: Bearer $TOKEN"
```

```json
{
  "state": "requesting",
  "detail": "Looking for free GPU capacity",
  "search": {
    "phase": "requesting",
    "detail": "Looking for free GPU capacity",
    "ts": 1762851700.1,
    "zones": ["eu-central-1a", "eu-central-1b", "eu-central-1c"],
    "types": ["g6e.2xlarge", "g6e.xlarge", "g6.2xlarge", "g5.2xlarge", "g6.4xlarge", "g5.4xlarge", "g4dn.2xlarge"],
    "attempts": {}
  },
  "instanceType": null,
  "maxSessionHours": 4.0
}
```

Wait until the machine is ready:

```bash
while :; do
  S=$(curl -sS "$API/instance" -H "Authorization: Bearer $TOKEN")
  echo "$S" | jq -r '"\(.state)  \(.phase // "-")  \(.detail // "")"'
  [ "$(echo "$S" | jq -r .phase)" = ready ] && { echo "$S" | jq -r .viewerUrl; break; }
  [ "$(echo "$S" | jq -r '.lastError // empty')" != "" ] && { echo "$S" | jq -r .lastError; break; }
  [ "$(echo "$S" | jq -r .phase)" = error ] && { echo "$S" | jq -r .detail; break; }
  sleep 15
done
```

### `POST /instance/stop`

Shuts down your machine but keeps its disk, so the next start is fast. Your files are copied back to storage while the machine shuts down.

**Authentication:** any signed-in user.

**Request parameters:** none. No body is needed.

**Response:** `200 OK` with a [Machine status](#machine-status) object, usually with `state: "stopping"`. If the machine is already `stopping` or `stopped`, nothing happens and the current status is returned.

**Errors:**

| Status | Body | Cause |
|---|---|---|
| `404` | `{"error":"No instance exists."}` | You have no machine. |

**Example:**

```bash
curl -sS -X POST "$API/instance/stop" -H "Authorization: Bearer $TOKEN"
```

```json
{"state": "stopping", "instanceId": "i-0123456789abcdef0", "instanceType": "g6e.2xlarge", "zone": "eu-central-1a", "publicIp": null, "launchTime": "2026-11-11T09:02:11+00:00", "owner": "a1b2c3d4-0000-4000-8000-123456789abc", "ownerEmail": "user@example.com", "runningHours": null, "lastError": null, "search": null, "allowedIps": ["203.0.113.7"], "signalPort": 49100, "streamPort": 47998, "maxSessionHours": 4.0}
```

### `POST /instance/terminate`

Permanently deletes your machine and its disk.

Your files in storage are kept. The next start is a full first start again, which takes 20–30 minutes. This can't be undone.

**Authentication:** any signed-in user.

**Request parameters:** none. No body is needed.

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `state` | string | Always `"shutting-down"`. A few seconds later, `GET /instance` returns `state: "none"`. |

**Errors:**

| Status | Body | Cause |
|---|---|---|
| `404` | `{"error":"No instance exists."}` | You have no machine. |

**Example:**

```bash
curl -sS -X POST "$API/instance/terminate" -H "Authorization: Bearer $TOKEN"
```

```json
{"state": "shutting-down"}
```

### `POST /instance/allow-ip`

Replaces the machine's firewall rules so that only the caller's current public IP address can reach the stream.

Call it after changing networks, for example to another Wi-Fi or a VPN. Both IPv4 and IPv6 addresses work. Any previously allowed address loses access.

**Authentication:** any signed-in user.

**Request parameters:** none. No body is needed. The IP address is taken from the request itself.

**Response:** `200 OK` with a [Machine status](#machine-status) object. `allowedIps` contains the new address.

**Errors:**

| Status | Body | Cause |
|---|---|---|
| `404` | `{"error":"No instance exists."}` | You have no machine. |

**Example:**

```bash
curl -sS -X POST "$API/instance/allow-ip" -H "Authorization: Bearer $TOKEN" | jq .allowedIps
```

```json
["198.51.100.23"]
```

---

## Files

Each user has a private file storage area with files and folders. While the user's machine runs, its folder `/workspace` and the storage area are **kept equal in both directions about every 30 seconds**:

- Files you upload, move, rename or delete through the API change in `/workspace` within about 30 seconds.
- Files saved, moved or deleted in `/workspace` (for example from Isaac Sim) change in the storage area within about 30 seconds.
- While the machine is stopped, changes through the API are applied when it starts again (phase `syncing`).
- If a file was changed on both sides between two syncs, the newer version keeps the name and the older one is kept as `<name>.conflict1`.

Machines created before this version used a one-way copy and can't reach the storage anymore. Delete and recreate such a machine once; your stored files are kept.

**Only your own machine reaches your files.** Code running on a machine (for example Python in Isaac Sim) can list, read, write and delete only its owner's storage area. It gets short-lived keys for exactly that area from the dashboard, not through this API, and can't reach other users' files. The API itself always works on the signed-in user's own area.

**Paths** are relative to your storage area, for example `scene.usd` or `robots/arm/arm.usd`:

- **Folders end with `/`**, for example `robots/` or `robots/arm/`. File paths never end with `/`.
- A leading `/` is ignored.
- A path must not be empty and must not contain empty parts (`a//b`), `.` or `..`, backslashes or control characters.
- A path must not point outside your area (for example `../other.usd`).
- A path must be at most 900 bytes long.
- A file and a folder can't have the same name in the same place, and nothing can be stored below a file.
- `.isaac-sync` at the top is used by the machine's sync. The API hides it and refuses to change it.

**Folders:** the storage (Amazon S3) has no real folders. A folder exists while files are stored below it. An empty folder is kept as a marker object named like the folder (`robots/`), and the API writes that marker when you delete or move the last item out of a folder, so the folder stays, like on a normal disk.

Uploads and downloads don't go through the API. The API gives you a temporary direct link to the storage (Amazon S3), and you send the file to that link or fetch it from there. Each link works for **15 minutes**, for one file.

**Common errors of the file endpoints:**

| Status | Body (examples) | Cause |
|---|---|---|
| `400` | `{"error":"Invalid path."}` | A path breaks the [path rules](#files). |
| `400` | `{"error":"Invalid file name: it ends with '/'."}` | A folder path was given where a file path is needed. |
| `400` | `{"error":"Path is too long."}` | The path has more than 900 bytes. |
| `400` | `{"error":"'.isaac-sync' is used by the workspace sync and can't be changed."}` | The path is `.isaac-sync` or below it. |
| `409` | `{"error":"A folder named 'robots' already exists."}` | The target name is taken by a folder or a file, or a part of the path is a file. |

### `GET /files`

Lists all files and folders in your storage area, sorted by path, ignoring case.

**Authentication:** any signed-in user.

**Request parameters:** none.

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `files` | array | One object per file. Empty if you have no files. Folder markers are not listed here. |
| `files[].name` | string | The file's path relative to your storage area. |
| `files[].size` | integer | Size in bytes. |
| `files[].lastModified` | string | When the file was last written (ISO 8601). |
| `folders` | array of strings | Every folder, ending with `/`: empty folders (markers) and all folders that files are stored in, at every level. |
| `totalSize` | integer | Sum of all file sizes in bytes. |
| `count` | integer | Number of files. |

**Errors:** only the [common errors](#errors).

**Example:**

```bash
curl -sS "$API/files" -H "Authorization: Bearer $TOKEN"
```

```json
{"files": [
  {"name": "robots/arm/arm.usd", "size": 2483021, "lastModified": "2026-11-10T14:22:05+00:00"},
  {"name": "scene.usd", "size": 104857, "lastModified": "2026-11-11T08:01:44+00:00"}
 ],
 "folders": ["maps/", "robots/", "robots/arm/"],
 "totalSize": 2587878, "count": 2}
```

### `POST /files/upload-url`

Returns a temporary link for uploading one file to your storage area. Folders in the path are created as needed.

If a file with the same name exists, uploading replaces it.

**Authentication:** any signed-in user.

**Request body** (`Content-Type: application/json`):

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | string | Required | The file's path, following the [path rules](#files), for example `scenes/warehouse.usd`. |

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `url` | string | Upload link, valid for 15 minutes. Send the file content to it with an HTTP `PUT` request, with no `Authorization` header. A single upload can be up to 5 GB. |

**Errors:** the [common errors of the file endpoints](#files), for example `409` when a folder has the same name, and `400` `{"error":"Invalid JSON in request body."}`.

When the upload itself (the `PUT` to `url`) fails, S3 answers with an XML error instead. The most common one is `403 AccessDenied` with `Request has expired`: the link is older than 15 minutes, so request a new one.

**Example:**

```bash
UPLOAD_URL=$(curl -sS -X POST "$API/files/upload-url" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "scenes/warehouse.usd"}' | jq -r .url)
curl -sS --fail -T ./warehouse.usd "$UPLOAD_URL" && echo "uploaded"
```

The first call returns:

```json
{"url": "https://isaac-sim-dashboard-files-123456789012.s3.eu-central-1.amazonaws.com/users/a1b2c3d4-.../scenes/warehouse.usd?X-Amz-Algorithm=AWS4-HMAC-SHA256&..."}
```

### `GET /files/download-url`

Returns a temporary link for downloading one file from your storage area.

**Authentication:** any signed-in user.

**Query parameters:**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `name` | string | Required | The file's path as returned by [`GET /files`](#get-files). URL-encode it. |

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `url` | string | Download link, valid for 15 minutes. Fetch it with an HTTP `GET` request, with no `Authorization` header. Browsers save the file under its own name. |

**Errors:** the `400` [common errors of the file endpoints](#files).

The API doesn't check whether the file exists. For a file that doesn't exist, the link itself fails with an S3 `404 NoSuchKey` error.

**Example:**

```bash
DOWNLOAD_URL=$(curl -sS -G "$API/files/download-url" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "name=scenes/warehouse.usd" | jq -r .url)
curl -sS --fail -o warehouse.usd "$DOWNLOAD_URL" && echo "downloaded"
```

### `POST /files/folder`

Creates an empty folder. Missing parent folders are created with it. If the folder already exists, nothing changes.

**Authentication:** any signed-in user.

**Request body** (`Content-Type: application/json`):

| Field | Type | Required | Description |
|---|---|---|---|
| `path` | string | Required | The folder's path. The trailing `/` is optional here. |

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `folder` | string | The folder's path, ending with `/`. |
| `created` | boolean | `false` if the folder already existed. |

**Errors:** the [common errors of the file endpoints](#files), for example `409` when a file has the same name.

**Example:**

```bash
curl -sS -X POST "$API/files/folder" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"path": "scenes/maps"}'
```

```json
{"folder": "scenes/maps/", "created": true}
```

### `POST /files/delete`

Deletes files and folders. **A folder is deleted with everything in it.** The folders the deleted items were in stay, even when they become empty.

Paths that don't exist are skipped without an error.

**Authentication:** any signed-in user.

**Request body** (`Content-Type: application/json`):

| Field | Type | Required | Description |
|---|---|---|---|
| `paths` | array of strings | Required | 1 to 1000 paths. Folder paths must end with `/`. |

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `deleted` | integer | Number of stored objects deleted: files plus folder markers. |

**Errors:** the `400` [common errors of the file endpoints](#files), and `400` `{"error":"'paths' must be a non-empty list."}` or `{"error":"At most 1000 items per request."}`.

**Example:**

```bash
curl -sS -X POST "$API/files/delete" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"paths": ["notes.txt", "old-scenes/"]}'
```

```json
{"deleted": 14}
```

### `DELETE /files`

Deletes one file. Kept for older clients; [`POST /files/delete`](#post-filesdelete) does the same for several files and for folders.

**Authentication:** any signed-in user.

**Query parameters:**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `name` | string | Required | The file's path as returned by [`GET /files`](#get-files). URL-encode it. |

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `deleted` | boolean | Always `true`. This is also returned when no file with that name existed. |

**Errors:** the `400` [common errors of the file endpoints](#files).

**Example:**

```bash
curl -sS -G -X DELETE "$API/files" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "name=scenes/warehouse.usd"
```

```json
{"deleted": true}
```

### `POST /files/move`

Moves or renames files and folders. A rename is a move within the same folder. A folder is moved with everything in it.

Each stored object is copied to its new place and then deleted at the old one, so an interrupted move never loses data; at worst an object exists in both places. The folders the items were moved out of stay, even when they become empty.

**Long moves:** the API stops starting new copies after about 20 seconds and answers `"remaining": true`. Send the **same request again with `"resume": true`** until `remaining` is `false`. With `resume`, the existence checks are skipped, because the targets were partly created by the earlier call. If the API answers `503` or `504` (gateway timeout, possible for very large files), the move continues in the background: wait a few seconds and send the request again with `"resume": true`.

**Authentication:** any signed-in user.

**Request body** (`Content-Type: application/json`):

| Field | Type | Required | Description |
|---|---|---|---|
| `moves` | array | Required | 1 to 1000 moves. |
| `moves[].from` | string | Required | Current path. Folder paths end with `/`. |
| `moves[].to` | string | Required | New path: a file path for a file, a folder path ending with `/` for a folder. The new path's parent folder doesn't need to exist. |
| `resume` | boolean | Optional | `true` to continue a move that answered `remaining: true`. Default `false`. |

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `moved` | integer | Number of stored objects moved by this call. |
| `remaining` | boolean | `true` if the move isn't finished; send the request again with `"resume": true`. |

**Errors:** the [common errors of the file endpoints](#files), and:

| Status | Body (examples) | Cause |
|---|---|---|
| `400` | `{"error":"Move a folder to a folder path (ending with '/') and a file to a file path."}` | `from` and `to` are not both files or both folders. |
| `400` | `{"error":"Cannot move the folder 'scenes' into itself."}` | `to` is the folder itself or inside it. |
| `404` | `{"error":"'old.usd' does not exist."}` | Nothing exists at `from`. |
| `409` | `{"error":"A file named 'scene.usd' already exists."}` | Something exists at `to`. Moves never overwrite. |
| `409` | `{"error":"Two items would get the same name."}` | Two moves in the request have the same `to`. |

**Example:** rename a file, and move a folder into another folder:

```bash
curl -sS -X POST "$API/files/move" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"moves": [{"from": "scene.usd", "to": "warehouse.usd"},
                 {"from": "robots/", "to": "scenes/robots/"}]}'
```

```json
{"moved": 4, "remaining": false}
```

---

## Pipeline

The pipeline turns recordings of a real room (videos, photos or 360° shots) into a 3D environment, a Gaussian splat `scene.ply`, and on request a USD file `scene.usd` of it for Isaac Sim 6 or newer. It runs the pipeline in `pipeline/`, whose contract is `pipeline/vertrag/VERTRAG.md`, and the converter in `convert/`.

- Each **job** runs on its own GPU machine, which deletes itself at the end. It is separate from the user's Isaac Sim machine and doesn't appear in [`GET /instance`](#get-instance).
- Each user can have **one job at a time**. Jobs of other users are invisible.
- The recordings are read from a folder of the user's [files](#files). On success, the result is written to the user's files under `pipeline/<name>/`, so it appears in `/workspace/pipeline/<name>/` on the Isaac Sim machine. Which files depends on the job's `output`: `scene.ply` and `sparse_points.ply`, `scene.usd`, or all three. The job's `files` lists them.
- A job takes about 30–90 minutes. Progress is updated about every 15 seconds.
- Texts written by the pipeline itself (`message`, `error.message`, `error.hint`, `warnings[].message`) are German, as the pipeline writes them.

**Common errors of the pipeline endpoints:**

| Status | Body (examples) | Cause |
|---|---|---|
| `404` | `{"error":"Job not found."}` | No job with this `id` exists for the signed-in user. |

### `GET /pipeline/jobs`

Returns whether the pipeline is ready and the signed-in user's jobs, newest first (at most 30).

**Authentication:** any signed-in user.

**Request parameters:** none.

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `setup.ready` | boolean | `true` when the pipeline's images are built. Jobs can only be started then. |
| `setup.tag` | string or `null` | Version tag of the images in use. |
| `setup.building` | boolean | `true` while new images are being built (after `./isaac.sh up` with a changed pipeline). |
| `setup.buildFailed` | boolean | `true` when the last image build failed. Images built earlier, if any, are still used. |
| `jobs` | array | [Job](#pipeline-job) objects. |

**Errors:** only the [common errors](#errors).

**Example:**

```bash
curl -sS "$API/pipeline/jobs" -H "Authorization: Bearer $TOKEN"
```

```json
{"setup": {"ready": true, "tag": "p-8eda432220c0", "building": false, "buildFailed": false},
 "jobs": [{"id": "20261209-091200-ab12", "name": "Labor", "folder": "Labor/", "status": "running", "progress": 0.47,
           "stepKey": "training", "stepNumber": 3, "step": "Umgebung berechnen", "eta": 1260, "...": "..."}]}
```

### `POST /pipeline/jobs`

Starts a job. The answer comes right away with `status` `starting`; the GPU machine is searched for and started in the background, like [`POST /instance/start`](#post-instancestart) does.

**Authentication:** any signed-in user.

**Request body:**

| Field | Type | Required | Description |
|---|---|---|---|
| `folder` | string | Required | Folder of your files with the recordings, ending with `/`, for example `Labor/`. All videos (`.mp4`, `.mov`, `.m4v`, `.mkv`) and photos (`.jpg`, `.jpeg`, `.png`, `.heic`, `.heif`) in it and in its subfolders are used, at most 2000 files and 100 GB. |
| `name` | string | Required | Name of the job and of the result folder `pipeline/<name>/`: 1–64 letters, digits, spaces, `.`, `_` or `-`, starting with a letter, digit or `_`. |
| `projection` | string | Optional | `auto` (default) detects 360° recordings by their 2:1 shape, `perspective` for a normal camera, `equirectangular` for a 360° camera. |
| `quality` | string | Optional | `standard` (default, 60,000 training steps) or `quick` (15,000 steps: sooner, less detail). |
| `output` | string | Optional | Which files are saved: `ply` (default: `scene.ply` and `sparse_points.ply`), `usd` (`scene.usd`, a `ParticleField3DGaussianSplat` prim at `/World/Scene`, +Z up) or `both`. The dashboard sends `both` unless the user picks something else. If the conversion to USD fails, the job still succeeds and saves the PLY files instead, with the warning `USD_CONVERSION_FAILED`. |

**Response:** `201 Created` with the new [Job](#pipeline-job) object.

**Errors:**

| Status | Body (examples) | Cause |
|---|---|---|
| `400` | `{"error":"This folder contains no videos or photos (MP4, MOV, M4V, MKV, JPG, PNG, HEIC)."}` | The folder has no recordings, or doesn't exist. |
| `400` | `{"error":"At most 2000 recordings per job."}`, `{"error":"The recordings in this folder are larger than 100 GB."}` | The folder has too many or too large recordings. |
| `400` | `{"error":"Invalid path."}` | `folder` breaks the [path rules](#files). |
| `400` | `{"error":"Please enter a name of up to 64 letters, digits, spaces, '.', '_' or '-'."}` | `name` is empty or has other characters. |
| `400` | `{"error":"projection must be auto, perspective or equirectangular."}` | Unknown `projection` (likewise for `quality` and `output`). |
| `409` | `{"error":"The pipeline is still being set up. Please try again later."}` | The images aren't built yet (`setup.ready` is `false`). |
| `409` | `{"error":"You already have a pipeline job running. Wait until it has finished or cancel it."}` | Another of your jobs is `starting`, `running` or `cancelling`. |
| `409` | `{"error":"My files already has a folder 'pipeline/Labor'. Please choose another name."}` | The result folder exists. |

**Example:**

```bash
curl -sS -X POST "$API/pipeline/jobs" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"folder": "Labor/", "name": "Labor", "projection": "auto", "quality": "quick", "output": "both"}'
```

### `GET /pipeline/jobs/{id}`

Returns one [Job](#pipeline-job) object. **Errors:** `404` and the [common errors](#errors).

### `GET /pipeline/jobs/{id}/log`

Returns the last 500 lines of the job machine's log, updated about every 15 seconds while the machine runs.

**Response:** `200 OK` with `log` (string, empty until the machine has written one) and `updated` (ISO 8601 or `null`).

### `GET /pipeline/jobs/{id}/download-url`

Returns a temporary download link (15 minutes) for a file of a job.

**Query parameters:** `file`, one of `scene.ply`, `sparse_points.ply` and `scene.usd` (from the result folder in your files), `cameras.json` and `result.json` (the pipeline's own result description, see the contract).

**Response:** `200 OK` with `url`.

**Errors:** `400` for another `file`, `404` when the file doesn't exist (yet).

### `POST /pipeline/jobs/{id}/cancel`

Cancels a job that is `starting` or `running`. The job machine notices this within about 15 seconds and stops the running stage; the job then becomes `cancelled` and the machine deletes itself.

**Response:** `200 OK` with the [Job](#pipeline-job) object, `status` `cancelling`. **Errors:** `409` `{"error":"This job is not running."}`.

### `DELETE /pipeline/jobs/{id}`

Deletes a finished, failed or cancelled job: its description, progress, log and outputs. The result in your files (`pipeline/<name>/`) is kept.

**Response:** `200 OK` with `{"deleted": true}`. **Errors:** `409` `{"error":"Cancel the job first."}` while the job runs.

---

## Administration

All endpoints in this section require the signed-in user to be in the `admins` group. For everyone else, they return:

| Status | Body | Cause |
|---|---|---|
| `403` | `{"error":"Only administrators are allowed to do this."}` | The signed-in user isn't an administrator. |

A user who was just made an administrator gets admin rights with their next access token, at the latest after 60 minutes. Refresh the token to get them right away.

### `GET /admin/users`

Lists all users of the installation, sorted by email address, with their machine's state.

**Request parameters:** none.

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `users` | array | One object per user. |
| `users[].username` | string | Internal user name (a UUID). Use it as `{username}` in the endpoints below. |
| `users[].email` | string | The user's email address, which is also their sign-in name. |
| `users[].sub` | string | The user's permanent unique ID. It matches `owner` in machine objects. |
| `users[].status` | string | The account's sign-up status: `FORCE_CHANGE_PASSWORD` means invited but not signed in yet, and `CONFIRMED` means active. Other values come from Amazon Cognito, for example `RESET_REQUIRED`. |
| `users[].enabled` | boolean | `false` if the account is disabled and can't sign in. |
| `users[].created` | string | When the account was created (ISO 8601). |
| `users[].admin` | boolean | `true` if the user is in the `admins` group. |
| `users[].instance` | string | The state of the user's machine (`pending`, `running`, `stopping` or `stopped`), or `none`. |

**Errors:** `403` (see above) and the [common errors](#errors).

**Example:**

```bash
curl -sS "$API/admin/users" -H "Authorization: Bearer $TOKEN"
```

```json
{"users": [
  {"username": "a1b2c3d4-0000-4000-8000-123456789abc", "email": "user@example.com", "sub": "a1b2c3d4-0000-4000-8000-123456789abc",
   "status": "CONFIRMED", "enabled": true, "created": "2026-11-03T10:15:00.123000+00:00", "admin": false, "instance": "running"}
]}
```

### `POST /admin/users`

Creates a user account and sends the user an invitation email with a registration code (Cognito's temporary password).

The registration code has 12 letters and digits and is valid for 7 days. The user signs in with it as the password and must set a new password at first sign-in.

**Request body** (`Content-Type: application/json`):

| Field | Type | Required | Description |
|---|---|---|---|
| `email` | string | Required | The user's email address. Leading and trailing spaces are removed, and it is stored in lower case. |
| `admin` | boolean | Optional | `true` to make the user an administrator right away. Default: `false`. |

**Response:** `201 Created`

| Field | Type | Description |
|---|---|---|
| `username` | string | The new user's internal user name (a UUID). |
| `email` | string | The email address as stored. |

**Errors:**

| Status | Body | Cause |
|---|---|---|
| `400` | `{"error":"Please enter a valid email address."}` | `email` is missing or contains no `@`. |
| `409` | `{"error":"This email address is already registered."}` | A user with this email address already exists. |
| `500` | `{"error":"Internal error: InvalidParameterException"}` | Amazon Cognito rejected the address as malformed, for example `name@`. |

**Example:**

```bash
curl -sS -X POST "$API/admin/users" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"email": "new.user@example.com", "admin": false}'
```

```json
{"username": "f9e8d7c6-0000-4000-8000-abcdef012345", "email": "new.user@example.com"}
```

### `POST /admin/users/{username}`

Grants or removes a user's admin rights, and enables or disables their account.

Disabling an account blocks new sign-ins. It doesn't stop the user's running machine, and this API keeps accepting access tokens the user already holds until they expire (up to 60 minutes).

**Path parameters:**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `username` | string | Required | The user's `username` from [`GET /admin/users`](#get-adminusers). |

**Request body** (`Content-Type: application/json`). Send at least one field; fields you leave out are not changed.

| Field | Type | Required | Description |
|---|---|---|---|
| `admin` | boolean | Optional | `true` adds the user to the `admins` group; `false` removes them from it. |
| `enabled` | boolean | Optional | `true` enables the account; `false` disables it. |

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `updated` | boolean | Always `true`. |

**Errors:**

| Status | Body | Cause |
|---|---|---|
| `400` | `{"error":"You cannot remove your own admin rights or disable your own account."}` | `username` is your own account, and the body sets `admin` or `enabled` to `false`. This prevents locking every admin out. |
| `400` | `{"error":"Invalid JSON in request body."}` | The body isn't valid JSON. |
| `500` | `{"error":"Internal error: UserNotFoundException"}` | No user with this `username` exists. |

**Example:**

```bash
curl -sS -X POST "$API/admin/users/f9e8d7c6-0000-4000-8000-abcdef012345" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"admin": true}'
```

```json
{"updated": true}
```

### `DELETE /admin/users/{username}`

Permanently deletes a user, their machine, all of their stored files, and their pipeline jobs (a running job machine is deleted too).

This can't be undone.

**Path parameters:**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `username` | string | Required | The user's `username` from [`GET /admin/users`](#get-adminusers). |

**Request parameters:** no query parameters and no body.

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `deleted` | boolean | Always `true`. |

**Errors:**

| Status | Body | Cause |
|---|---|---|
| `400` | `{"error":"You cannot delete your own account."}` | `username` is your own account. |
| `404` | `{"error":"User not found."}` | No user with this `username` exists. |

**Example:**

```bash
curl -sS -X DELETE "$API/admin/users/f9e8d7c6-0000-4000-8000-abcdef012345" \
  -H "Authorization: Bearer $TOKEN"
```

```json
{"deleted": true}
```

### `GET /admin/instances`

Lists every machine of the installation that isn't deleted, with its owner and setup progress: the users' Isaac Sim machines and the pipeline's job machines (`role` `pipeline`).

**Request parameters:** none.

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `instances` | array | One object per machine. |

Each object has the machine fields of the [Machine status](#machine-status) object, from `state` to `viewerUrl`: `state`, `instanceId`, `instanceType`, `zone`, `publicIp`, `launchTime`, `owner`, `ownerEmail` and `runningHours`, plus `phase`, `detail`, `phaseSince` and `viewerUrl` while the machine is running. `role` is `isaac` for an Isaac Sim machine and `pipeline` for a pipeline job machine, which has no `phase`, `detail`, `phaseSince` or `viewerUrl`. It doesn't contain `lastError`, `search`, `allowedIps`, `signalPort`, `streamPort` or `maxSessionHours`.

**Errors:** `403` (see above) and the [common errors](#errors).

**Example:**

```bash
curl -sS "$API/admin/instances" -H "Authorization: Bearer $TOKEN"
```

```json
{"instances": [
  {"state": "running", "instanceId": "i-0123456789abcdef0", "instanceType": "g6e.2xlarge", "zone": "eu-central-1a",
   "publicIp": "3.120.10.20", "launchTime": "2026-11-11T09:02:11+00:00", "owner": "a1b2c3d4-0000-4000-8000-123456789abc",
   "ownerEmail": "user@example.com", "runningHours": 0.42, "phase": "starting",
   "detail": "Isaac Sim is starting (first start builds the shader cache: 15 minutes or more)", "phaseSince": 1762852410.7}
]}
```

### `POST /admin/instances/{id}/{action}`

Stops or permanently deletes any user's machine.

**Path parameters:**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `id` | string | Required | The machine's `instanceId` from [`GET /admin/instances`](#get-admininstances), for example `i-0123456789abcdef0`. |
| `action` | string | Required | `stop` shuts the machine down and keeps its disk. `terminate` deletes the machine and its disk; the user's files are kept. A pipeline job machine can't be stopped: both actions delete it, and its job becomes `failed`. |

**Request parameters:** no query parameters and no body.

**Response:** `200 OK`

| Field | Type | Description |
|---|---|---|
| `ok` | boolean | Always `true`. |

**Errors:**

| Status | Body | Cause |
|---|---|---|
| `400` | `{"error":"Action must be 'stop' or 'terminate'."}` | `action` is something other than `stop` or `terminate`. |
| `404` | `{"error":"Instance not found."}` | The machine exists in the AWS account but doesn't belong to this installation. |
| `500` | `{"error":"Internal error: ClientError"}` | `id` isn't a valid machine ID, or no machine with this ID exists. |

**Example:**

```bash
curl -sS -X POST "$API/admin/instances/i-0123456789abcdef0/stop" \
  -H "Authorization: Bearer $TOKEN"
```

```json
{"ok": true}
```

---

## Shared objects

### Machine status

Returned by `GET /instance`, `POST /instance/start`, `POST /instance/stop` and `POST /instance/allow-ip`. Its fields depend on `state`.

**`state` values:**

| Value | Meaning |
|---|---|
| `none` | You have no machine. |
| `requesting` | A start is in progress: the API is looking for free GPU capacity. |
| `pending` | AWS is booting the machine. |
| `running` | The machine is on. Check `phase` for Isaac Sim's progress. |
| `stopping` | The machine is shutting down. |
| `stopped` | The machine is off; its disk is kept. |

**When `state` is `requesting`:**

| Field | Type | Description |
|---|---|---|
| `state` | string | `"requesting"`. |
| `detail` | string | Human-readable progress text. |
| `search` | object | The [Capacity search](#capacity-search). |
| `instanceType` | string or `null` | The type of the stopped machine being restarted, or `null` when a new machine is created. |
| `maxSessionHours` | number | Hours after which a running machine is stopped automatically. |

**When `state` is `none`:**

| Field | Type | Description |
|---|---|---|
| `state` | string | `"none"`. |
| `lastError` | string or `null` | Why the last start failed, if it failed within the last hour. Otherwise `null`. |
| `search` | object or `null` | The [Capacity search](#capacity-search) of the last start, for one hour after it ended. Otherwise `null`. |

**When a machine exists** (`pending`, `running`, `stopping`, `stopped`):

| Field | Type | Description |
|---|---|---|
| `state` | string | See the table above. |
| `instanceId` | string | AWS ID of the machine, for example `i-0123456789abcdef0`. |
| `instanceType` | string | AWS machine type, for example `g6e.2xlarge`. |
| `zone` | string | AWS availability zone, for example `eu-central-1a`. |
| `publicIp` | string or `null` | The machine's public IP address. `null` while it is stopped. It changes on every start. |
| `launchTime` | string | When the machine was last started (ISO 8601). |
| `owner` | string | The owner's `sub`. |
| `ownerEmail` | string | The owner's email address. |
| `runningHours` | number or `null` | Hours since `launchTime`, rounded to 2 decimals. `null` unless `state` is `running`. |
| `phase` | string | Only when `running`. Isaac Sim's setup progress; see the next table. |
| `detail` | string | Only when `running`. Human-readable progress text, or the error message when `phase` is `error`. |
| `phaseSince` | number | Only when `running` and the machine has reported progress. When the current phase began (Unix seconds). |
| `viewerUrl` | string | Only when `phase` is `ready`. The address to open in the browser to see the stream. It only works from an address in `allowedIps`, and needs a Chromium-based browser. |
| `lastError` | string or `null` | Why the last start failed, if `state` is `stopped` and the start failed within the last hour. Otherwise `null`. |
| `search` | object or `null` | The [Capacity search](#capacity-search) of the last start, for one hour after it ended. Otherwise `null`. |
| `allowedIps` | array of strings | IP addresses that may reach the stream. |
| `signalPort` | integer | TCP port for stream signaling (`49100`). The viewer uses it automatically. |
| `streamPort` | integer | UDP port for the video stream (`47998`). The viewer uses it automatically. |
| `maxSessionHours` | number | Hours after which a running machine is stopped automatically. |

**`phase` values,** in the order they normally occur:

| Value | Meaning |
|---|---|
| `booting` | The operating system is starting. The machine hasn't reported progress yet. |
| `setup` | Installing Docker and NVIDIA tools. This happens on the first start only. |
| `pulling` | Downloading the Isaac Sim container (about 20 GB). This happens on the first start only. |
| `syncing` | Copying your files from storage to `/workspace`. |
| `building` | Building the web viewer for the machine's current IP address. |
| `starting` | Isaac Sim is starting. The first start builds the shader cache, which takes 15 minutes or more. |
| `ready` | Isaac Sim is ready. Open `viewerUrl`. |
| `error` | Setup failed. `detail` has the reason, and [`GET /instance/log`](#get-instancelog) has the details. Stop and start the machine to retry, or delete it to start from scratch. |

### Capacity search

Describes the most recent search for a free GPU machine. A start tries every machine type in every zone, in order, until one works. A restart of a stopped machine tries only the machine's own zone.

| Field | Type | Description |
|---|---|---|
| `phase` | string | `requesting` while the search runs, `launched` when a machine was found, `error` when none was found. |
| `detail` | string | Human-readable result, or the error message. |
| `ts` | number | When the search last changed (Unix seconds). |
| `zones` | array of strings | Availability zones in the order they are tried. |
| `types` | array of strings | Machine types in the order they are tried. |
| `attempts` | object | One entry per combination tried so far, keyed `"<type>\|<zone>"`, for example `"g6e.2xlarge\|eu-central-1a"`. Combinations not tried yet are missing while the search runs. |
| `attempts.*.result` | string | The outcome; see the next table. |
| `attempts.*.code` | string or `null` | The AWS error code, for example `InsufficientInstanceCapacity`, or `null`. |

**`result` values:**

| Value | Meaning |
|---|---|
| `trying` | Being tried right now. |
| `launched` | A machine was started with this combination. |
| `no_capacity` | AWS has no free machine of this type in this zone right now. |
| `not_offered` | This machine type isn't available in this zone. |
| `quota` | The account's GPU quota doesn't allow this machine type. |
| `skipped_quota` | Not tried, because the same type already failed on the quota in another zone. |
| `error` | Another AWS error; see `code`. |
| `not_tried` | Not tried, because the search ended before reaching this combination. |

**Example** (one zone without capacity, the second zone worked):

```json
{
  "phase": "launched",
  "detail": "Machine found and started",
  "ts": 1762851712.9,
  "zones": ["eu-central-1a", "eu-central-1b", "eu-central-1c"],
  "types": ["g6e.2xlarge", "g6e.xlarge"],
  "attempts": {
    "g6e.2xlarge|eu-central-1a": {"result": "no_capacity", "code": "InsufficientInstanceCapacity"},
    "g6e.2xlarge|eu-central-1b": {"result": "launched", "code": null},
    "g6e.2xlarge|eu-central-1c": {"result": "not_tried", "code": null},
    "g6e.xlarge|eu-central-1a": {"result": "not_tried", "code": null},
    "g6e.xlarge|eu-central-1b": {"result": "not_tried", "code": null},
    "g6e.xlarge|eu-central-1c": {"result": "not_tried", "code": null}
  }
}
```

### Pipeline job

Returned by the [`/pipeline/jobs`](#pipeline) endpoints.

| Field | Type | Description |
|---|---|---|
| `id` | string | The job's ID, for example `20261209-091200-ab12` (UTC start time and 4 random characters). |
| `name` | string | The name given at the start. |
| `folder` | string | Folder of the recordings, for example `Labor/`. |
| `resultFolder` | string | Where the result is saved in your files, for example `pipeline/Labor/`. |
| `projection`, `quality`, `output` | string | As given at the start. `output` is `ply` for jobs started before the output choice existed. |
| `files` | array of strings | The files the job saves (or saved) in `resultFolder`, for example `["scene.ply", "sparse_points.ply", "scene.usd"]`. After a failed conversion to USD it lists the PLY files. |
| `created` | string | When the job was started (ISO 8601). |
| `mediaCount`, `mediaBytes` | integer | Number and total size of the recordings in `folder` at the start. |
| `instanceType` | string or `null` | Type of the job machine, once it was started. |
| `status` | string | See the next table. |
| `phase`, `detail` | string or `null` | The job machine's own step and an English description, until the pipeline runs and after it: `setup`, `pulling`, `preparing`, `running`, `converting` (to USD), `uploading`, `done`. |
| `progress` | number or `null` | Overall progress from 0 to 1, from the pipeline. |
| `stepNumber`, `stepKey`, `step` | integer, string, string | The pipeline's current step: `1` `preprocess` (preparing the recordings, 10 % of the total), `2` `colmap` (camera positions, 25 %), `3` `training` (the environment, 60 %), `4` `export` (5 %). `step` is the pipeline's German name. |
| `stepProgress` | number or `null` | Progress of the current step, 0 to 1. |
| `eta` | number or `null` | Estimated seconds left in the current step. |
| `message` | string or `null` | The pipeline's latest message (German). |
| `warnings` | array | Warnings of a finished job: `{code, stage, message}`. The job still succeeded. `USD_CONVERSION_FAILED` (no `stage`, English message) means the USD file couldn't be made and the PLY files were saved instead. |
| `error` | object or `null` | Why a job failed: `code`, `message` and `hint` (what to change), from the pipeline (German) or the job machine (English). |
| `metrics` | object or `null` | The pipeline's numbers for a finished job, for example `registered_images`, `gaussians`, `training_seconds`. |
| `durationSeconds`, `finishedAt` | number, string | Only when the pipeline has finished. |

**`status` values:**

| Value | Meaning |
|---|---|
| `starting` | Searching for and starting the job machine. |
| `running` | The job machine is preparing or the pipeline is running. |
| `cancelling` | A cancel was requested; the machine is stopping the pipeline. |
| `succeeded` | Finished. The result is in `resultFolder`. |
| `failed` | Failed. See `error`. Codes from the job machine: `NO_MACHINE` (no GPU machine was free), `GPU_DRIVER_TOO_OLD`, `INPUT_UNUSABLE` (no usable recordings), `TOOL_MISSING`, `TOOL_FAILED`, `MACHINE_GONE` (the machine ended without a result, for example after `PIPELINE_MAX_HOURS`). All other codes come from the pipeline (contract, section 6). |
| `cancelled` | Cancelled by the user. |
