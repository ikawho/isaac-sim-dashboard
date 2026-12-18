# Changelog

All notable changes to Isaac Sim Dashboard. Newest version first.

## v2.0 — 2026-12-18

A new **Pipeline** tab turns videos, photos or 360° shots of a real room into a 3D environment (a Gaussian splat as `scene.ply` and/or `scene.usd` for Isaac Sim) with the pipeline in `pipeline/`. Each job runs on its own GPU machine, and the result lands in **My files** and so in Isaac Sim's `/workspace`. Machines are now stopped after 4 hours by default instead of 8.

**Updating from v1.3:** no machines need to be recreated. The first build of the pipeline images takes about 30–60 minutes (see **Upgrading from v1.3** below).

### Added

- **Pipeline tab** between **Workspace** and **Admin**, in German and English:
  - **New 3D environment:** pick a folder of **My files** with recordings (videos MP4/MOV/M4V/MKV, photos JPG/PNG/HEIC, subfolders included), the type of recordings (automatic, normal camera, 360° camera), the quality (**Standard**, 60,000 training steps, or **Quick test**, 15,000), the output file (**PLY and USD**, **USD (for Isaac Sim)** or **PLY (Gaussian splat)**) and a name. Tips for good recordings below the form.
  - **My jobs:** status, a progress bar with the step (1–4) and the time left in the step, the pipeline's latest message, warnings, and for a failed job the pipeline's error with its hint. Updated every 15 seconds while a job runs.
  - **Cancel** and **Delete** use the two-click confirmation, no browser pop-ups. **Download scene.ply** / **Download scene.usd** and **Machine log** per job.
  - The result is copied to **My files** under `pipeline/<name>/`: `scene.ply` and `sparse_points.ply`, `scene.usd`, or all three, as chosen. A finished job with USD shows where to open it in Isaac Sim.
  - One job per user at a time.
- **One GPU machine per job** (`src/pipeline.py`, `src/pipeline_userdata.sh`). It is found with the same capacity search over types and zones as the Isaac Sim machines, accepts no inbound connections, checks that the NVIDIA driver is 575 or newer, pulls the pipeline images, runs the three stages like the pipeline's own `scripts/run_job.sh`, copies progress, log and result to `pipeline/<owner>/<job>/` every 15 seconds, and deletes itself at the end.
- **USD for Isaac Sim** (`convert/`): after the pipeline, a small converter image turns `scene.ply` into `scene.usd` in about a minute, without a GPU. The file holds one OpenUSD `ParticleField3DGaussianSplat` prim (`/World/Scene`, +Z up), which Isaac Sim 6.0 and newer renders natively. If the conversion fails or is cancelled, the job still succeeds and saves the PLY files instead, with a warning.
- **Pipeline images built in your account.** A CodeBuild project builds the images into four ECR repositories (`<stack name>-umgebung-preprocess`, `-colmap`, `-fvdb` and `-convert`, each keeping its 3 newest images). `./isaac.sh up` creates the repositories outside the stack, uploads `pipeline/` and `convert/` and starts a build when ECR has no images of their current state (the image tag is a hash of the files that go into the images), without waiting for it. The first build takes about 30–60 minutes; until then the tab says the pipeline is being set up.
- **`./isaac.sh delete`:** like `down`, and also deletes the four ECR repositories with the pipeline images. `down` keeps them (about 2 USD per month), so a new stack with the same name reuses them and the Pipeline tab works right away, without another 30–60 minute build.
- **Docker Hub token for the image build:** `DOCKERHUB_USER=<name> ./isaac.sh up` asks for a Docker Hub access token, checks it with Docker Hub and stores it encrypted in SSM Parameter Store (`/<stack name>/dockerhub/`). The build logs in with it, because Docker Hub allows only about 10 anonymous downloads per hour per IP address and CodeBuild shares its addresses, so anonymous builds can fail with `429 Too Many Requests`. Without a token the build runs anonymously and `up` warns. `./isaac.sh down` deletes the token.
- New settings: `PIPELINE_INSTANCE_TYPES` (default `g6e.xlarge,g6e.2xlarge,g6.2xlarge,g5.2xlarge,g6.4xlarge,g5.4xlarge`; no `g4dn`, the pipeline needs an Ampere GPU or newer) and `PIPELINE_MAX_HOURS` (default 6): a job machine is deleted after this time even if the job hasn't finished.
- API: `/pipeline/jobs` and `/pipeline/jobs/{id}` with `/log`, `/download-url`, `/cancel` and `DELETE` (see API.md).

### Changed

- **Credential broker:** a pipeline job machine (tags `Role=pipeline`, `PipelineJob=<job>`) gets keys that can read its owner's files, write only to `users/<owner>/pipeline/` (no deleting) and use its own job's folder `pipeline/<owner>/<job>/`. `MachineFilesRole` allows `pipeline/*` as the upper limit; the keys of Isaac Sim machines are unchanged and can't reach `pipeline/`.
- `InstanceRole` may pull the pipeline images from ECR.
- **Admin tab:** the machine list also shows pipeline job machines, marked "Pipeline". They can only be deleted, not stopped. Deleting a user also deletes their pipeline jobs and a running job machine.
- **Auto-stop:** deletes pipeline job machines after `PIPELINE_MAX_HOURS`; Isaac Sim machines are stopped after `MAX_SESSION_HOURS` as before.
- **Auto-stop default is 4 hours** (`MaxSessionHours`, was 8) for new installs, because a forgotten GPU machine costs about 1–3 USD per hour. An update keeps the stack's current value; to change it, run `MAX_SESSION_HOURS=<hours> ./isaac.sh up`.
- `./isaac.sh down` also stops running image builds and deletes the stored Docker Hub token. It keeps the pipeline images in ECR and says so; `./isaac.sh delete` removes them.
- Tests: `tests/test_pipeline.py` (offline, with moto), pipeline cases in `tests/test_credentials.py`, and a pipeline section in `tests/simulate_policies.py`. `convert/test_ply_to_usd.py` checks the USD converter.

### Upgrading from v1.3

1. Download `isaac-sim-dashboard.zip` from the v2.0 release, replace the old folder in CloudShell and run `./isaac.sh up`. To build the pipeline images with a Docker Hub token (recommended), run `DOCKERHUB_USER=<name> ./isaac.sh up` instead. Users, files and machines are kept, and Isaac Sim machines don't have to be recreated.
2. `up` starts the first build of the pipeline images and doesn't wait for it. It takes about 30–60 minutes; until then the Pipeline tab says the pipeline is being set up.
3. Reload the dashboard (Ctrl+Shift+R) so the browser loads the new files.

## v1.3 — 2026-12-03

Users can manage folders in **My files**, which now stays in sync with Isaac Sim's `/workspace` in both directions every 30 seconds. Each GPU machine can now reach only its owner's files. Also new: a light/dark theme switch, a clearer invitation email with a registration code, and `./isaac.sh down` removes everything the dashboard left in the account.

**Updating from v1.2: delete all machines before you run `./isaac.sh up`** (see **Upgrading from v1.2** below).

### Security

- **A GPU machine can only reach its owner's files.** Until now every machine's AWS role could read, change and delete the files of all users (`users/*`) and list the whole storage bucket. Because users can run their own Python code in Isaac Sim (for example with `boto3`), any user could reach other users' files that way.
  - The machine's role (`InstanceRole`) now has no storage rights at all. It may only call the new **credential broker**, a Lambda function (`src/credentials.py`, `<stack name>-credentials`) behind a function URL that only accepts requests signed by the machine role.
  - The broker takes the caller's instance ID from the signed request, reads the machine's `Owner` tag, and returns keys of the new role `MachineFilesRole` that last 15 minutes and are limited by a session policy to `users/<owner>/` (list, read, write, delete, copy, multipart uploads) and to the machine's own `_status/<instance-id>.json` and `.log`. A machine of another installation, or one that is shutting down or terminated, gets no keys.
  - On the machine, the new helper `/opt/isaac/creds.py` fetches these keys for the AWS CLI (boot status, boot log) and rclone (two-way sync) as their `credential_process`, and caches them until 5 minutes before they expire.
  - No IAM resources are created per user or per machine, so nothing extra has to be cleaned up when a machine or user is deleted or in `./isaac.sh down`.
  - Checked on a real machine: its keys list its owner's folder, but listing the bucket, listing another user's folder and writing into it are denied, and the machine's own role alone has no S3 rights.
  - New tests: `tests/test_credentials.py` (offline, with moto) checks the broker's decisions. `tests/simulate_policies.py` checks the deployed policies with AWS's IAM policy simulator, or IAM Access Analyzer when the simulator isn't allowed; it needs AWS credentials and changes nothing.

### Added

- **File manager in My files.** The card next to the machine now handles folders:
  - **Folders:** create folders (inline, no browser dialog), open them with a click, and go back with the path above the list (`/workspace / scenes / …`).
  - **Upload whole folders:** by dragging folders onto the drop zone. Their structure, including empty subfolders, is recreated. There is no folder picker button on purpose: the browser would ask "Upload N files to this site?" in a pop-up, and it would leave empty subfolders out. Uploads go into the folder that is open, four files at a time.
  - **Rename** files and folders inline. Enter saves, Esc cancels.
  - **Move** files and folders: tick them and choose a target folder, or drag them onto a folder or onto a part of the path.
  - **Multi-select** with checkboxes, including "select all", to move or delete several items at once.
  - **Delete folders** with everything in them, with the same two-click confirmation as before. The hint says how many files will be deleted.
  - **Storage usage** next to the title, for example "67,2 MB in 6 Dateien".
  - **Refresh** button. While the machine runs, the list also refreshes itself every 30 seconds.
  - A folder stays when its last item is deleted or moved out, like on a normal disk.
- **Live two-way sync between My files and `/workspace`.** The machine now runs `rclone bisync` (rclone v1.69.1, installed on the first start) every 30 seconds, at start and at shutdown, instead of copying files from S3 only at start and back every 2 minutes.
  - Uploads, new folders, moves, renames and deletions in the dashboard appear in Isaac Sim within about 30 seconds.
  - What is saved, moved or deleted in `/workspace` appears in the dashboard within about 30 seconds. Deleting a file in Isaac Sim now also deletes it from My files.
  - If a file was changed on both sides within the same 30 seconds, the newer version keeps the name, and the other one is kept as `<name>.conflict1`.
  - Changes made in the dashboard while the machine is stopped are applied at its next start.
  - The hidden file `.isaac-sync` in `/workspace` keeps the sync working even when a user deletes all files. The dashboard hides it.
- **New API endpoints** `POST /files/folder`, `POST /files/delete` (files and folders, up to 1000 per request) and `POST /files/move` (move and rename, continued with `resume` for long moves). `GET /files` also returns `folders`, `totalSize` and `count`. See [API.md](API.md#files).
- **Light and dark theme switch.** Two buttons with a sun and a moon, at the top right of the sign-in page and of the dashboard, left of the language flags, switch between the light and the dark theme right away. Light is the default; the dashboard no longer follows the operating system's light/dark setting. The browser remembers the choice, and a saved dark theme is applied before the page appears, so it doesn't flash light first. The button tooltips follow the chosen language.

### Changed

- **Machines from v1.2 or older have to be recreated** (see the Security section). Delete them **before** the update so they can still copy their last changes. After the update they can't reach the storage; a stopped one isn't started anymore, and the dashboard asks to delete it (`409`, also shown as `lastError`). New machines carry the tag `FilesAccess=broker`.
- **New invitation email.** The email lists the dashboard link, then "Your username" and the **registration code** (until now "Temporary password") on lines of their own. The code stands alone in a grey box, so it is easy to copy, and Gmail's **Copy code** picks the code instead of a bracket of the text around it. The email is in English, like before.
  - Users invited in the Admin tab get a registration code of 12 letters and digits, without look-alikes such as `0`/`O` or `1`/`l`. Cognito's own codes contain punctuation such as `,` or `)`. The first admin's code still comes from Cognito, because CloudFormation can't set it.
  - The sign-in page says that the registration code is entered as the password at the first sign-in. The dashboard, README, API.md and `./isaac.sh up` say "registration code" instead of "temporary password".
- The machine's setup script is sent gzip-compressed, because it would otherwise exceed EC2's 16 KB limit for user data.
- Uploading a file is refused (`409`) when a folder of the same name exists or a part of its path is a file, because the machine's disk can't hold both.
- File API errors say what is wrong with a path, for example `Invalid path.` instead of `Invalid file name.`.
- The Files Lambda function may run for 60 seconds (was 30), so a large copy can finish after the API has answered.
- README: new "What's new in v1.3", the My files section, the update note for v1.2 (delete machines first), "Who can reach the files", "Checking the file access" for maintainers, and three new troubleshooting rows (files coming back, outdated machines, `journalctl -u isaac-sync`). API.md: the Files section is rewritten, plus the new `409` of `POST /instance/start` and who can reach the files.

### Fixed

- **Files deleted or moved in the dashboard came back** while a machine was running, because the machine copied its own copy back every 2 minutes. Fixed by the two-way sync.
- **Files uploaded while the machine was running didn't appear in Isaac Sim** until the next start. Fixed by the two-way sync.
- **Files deleted in Isaac Sim came back** at the next start, because deletions were never copied to S3. Fixed by the two-way sync.
- Red error messages at the bottom of the page are readable in the dark theme (dark text on the light red background).
- **`./isaac.sh down` left things behind in the AWS account.** It now also deletes:
  - the CloudWatch log groups of the dashboard's Lambda functions (`/aws/lambda/<stack name>-…`), which AWS creates outside the stack;
  - SAM's helper stack `aws-sam-cli-managed-default` with its versioned upload bucket, including all object versions. It is shared by all SAM projects in the region, so `down` keeps it, with a message, if another SAM-deployed stack still uses it.

  With only the dashboard in the region, nothing of it stays in the account after `down`. The confirmation prompt lists what will be deleted.
- **Leftovers of earlier installs can be removed.** If the stack no longer exists, `./isaac.sh down` now removes only what earlier installs left behind (Lambda log groups, SAM's helper stack) instead of stopping. Log groups are deleted only when their Lambda function no longer exists, so a second install such as `isaac-sim-dashboard-test` keeps its logs.
- README: the removal section lists everything `down` deletes, and how to remove the project folder from CloudShell.

### Upgrading from v1.2

1. **Delete all machines first:** in the **Admin** tab click **Delete** for each machine, or ask every user to click **Delete machine**. Stored files are kept, and a running machine copies its last changes to the storage before it goes. Machines from v1.2 can't reach the storage after the update: a running one could no longer copy its last changes, and a stopped one can't be started anymore.
2. Download `isaac-sim-dashboard.zip` from the v1.3 release, replace the old folder in CloudShell and run `./isaac.sh up`. Users and files are kept, and nobody has to sign in again.
3. Reload the dashboard (Ctrl+Shift+R) so the browser loads the new files. Users then click **Start machine** to get a new machine; its first start also installs rclone for the two-way sync.

## v1.2 — 2026-11-23

Three new functions: the dashboard speaks **German and English**, every **Delete** button asks for a **second click** instead of a browser pop-up, and `./isaac.sh up` **repairs SAM's deleted upload bucket** by itself. They fix deleting inside OLAT and the "S3 Bucket does not exist" error. The dashboard also fits phone screens now.

### Added

- **German and English dashboard.**
  - German is the default. Two flag buttons (Germany, UK) at the top right of the sign-in page and of the dashboard switch the language right away, without reloading. The browser remembers the choice.
  - German texts address users formally ("Sie"). Dates, numbers and file sizes follow the chosen language, for example "20.11.26" and "1,2 MB" in German. The Admin tab is called **Verwaltung** in German.
  - Only the dashboard's own texts are translated. Status details and error messages from the server, the boot log, AWS error codes, emails and all CloudShell output stay in English.
  - New file `frontend/i18n.js` holds all texts of both languages.
- **Two-click delete instead of browser pop-ups.**
  - Applies to all four Delete buttons: a file in My files, your own machine, and in the Admin tab a user or a machine.
  - The first click turns the button red and changes it to **Löschen?** / **Delete?** (for your machine: **Bestätigen: Maschine löschen** / **Confirm: delete machine**). A short note at the bottom of the page says what will be deleted.
  - A second click within 5 seconds deletes. Without a second click the button goes back to normal and nothing is deleted.
  - The dashboard no longer opens any browser pop-up.
- **Automatic repair of SAM's upload bucket in `./isaac.sh up`.**
  - Before deploying, `up` checks whether SAM's upload bucket still exists. If it was deleted but SAM's helper stack `aws-sam-cli-managed-default` wasn't, `up` deletes that stale helper stack, and SAM creates a new bucket in the same run.
  - It only acts when the bucket is really gone. The Isaac Sim stack, users, files and machines are not touched.

### Changed

- README: new section "What's new in v1.2"; describes the language switch, the second click on every **Delete** button, what to expect when updating from v1.1, and the "S3 Bucket does not exist" error in the troubleshooting table.

### Fixed

- **Deleting didn't work inside OLAT.** OLAT's course frame suppresses browser pop-ups, so the delete confirmation never appeared and nothing was deleted. Fixed by the two-click delete above.
- **`./isaac.sh up` failed with "Unable to upload artifact … S3 Bucket does not exist"** when SAM's upload bucket had been deleted. Until now you had to delete the stack `aws-sam-cli-managed-default` by hand. Fixed by the automatic repair above.
- **The dashboard scrolled sideways on phones.** The machine card, My files and the Admin tables now fit the screen; wide tables scroll inside their own card.

### Upgrading from v1.1

Download `isaac-sim-dashboard.zip` from the v1.2 release, replace the old folder in CloudShell and run `./isaac.sh up`. Users, files and machines are kept, and nobody has to sign in again. Reload the dashboard (Ctrl+Shift+R) so the browser loads the new files; it then opens in German.

## v1.1 — 2026-11-20

The dashboard can now be embedded in a learning management system such as OLAT. Cognito's own sign-in pages refuse to load inside a frame (they send `X-Frame-Options: DENY`), so the dashboard now has its own sign-in form.

### Added

- **Own sign-in form in the dashboard.** It talks to Cognito through AWS's `amazon-cognito-identity-js` library (version 6.3.12, loaded from jsDelivr with a Subresource Integrity hash). It uses SRP, so the password is never sent, not even to Cognito. The form covers:
  - signing in with email and password;
  - choosing your own password at first sign-in, after signing in with the temporary password from the invite email;
  - **Forgot password?**: a code by email, then a new password;
  - the 6-digit authenticator code for accounts with MFA.
  
  Errors such as a wrong password, a password that is too weak or an expired code are shown in plain English next to the form.
- **Embedding in an LMS (OLAT).** The new setting `FRAME_ANCESTORS` (template parameter `AllowedFrameAncestors`) lists the sites that may show the dashboard in a frame, separated by spaces. The default is `https://olat.vcrp.de`; an empty value allows no other site.
- README section "Embedding the dashboard in an LMS (OLAT)".
- This changelog.

### Changed

- CloudFront uses its own response-headers policy instead of AWS's managed `SecurityHeadersPolicy`. It sends the same HSTS, `X-Content-Type-Options: nosniff` and `Referrer-Policy` headers as before, but `Content-Security-Policy: frame-ancestors 'self' <allowed sites>` instead of `X-Frame-Options: SAMEORIGIN`.
- The Cognito app client allows the SRP sign-in method (`ALLOW_USER_SRP_AUTH`).
- The Cognito user pool is set explicitly to the Lite tier. New user pools would otherwise default to the Essentials tier, which the dashboard doesn't need.
- `isaac.sh up` writes the user pool ID (`userPoolId`) into the dashboard's `config.js`.
- **Sign out** returns to the dashboard's sign-in form instead of going through Cognito's sign-out page.
- README: version 1.1, an upgrade note, and release steps that take the release notes from this changelog.

### Removed

- The redirect to Cognito's hosted sign-in pages (the OAuth authorization code flow with PKCE in `frontend/app.js`).

### Upgrading from v1.0

1. Download `isaac-sim-dashboard.zip` from the v1.1 release, replace the old folder in CloudShell and run `./isaac.sh up`. Users, files and machines are kept.
2. Everyone has to sign in once more; passwords stay the same.
3. If **Open Isaac Sim** doesn't open a new tab from inside OLAT, allow popups for the course element.

## v1.0 — 2026-11-19

First release.

- Web dashboard on AWS (SAM), installed and removed with `./isaac.sh up` / `./isaac.sh down` from AWS CloudShell.
- Each user starts their own GPU machine running NVIDIA Isaac Sim, streamed to the browser with NVIDIA's WebRTC web viewer.
- Sign-in with Amazon Cognito; administrators invite users by email.
- Private S3 file storage per user, synced into Isaac Sim's `/workspace` folder.
- Setup progress and boot log in the dashboard.
- Admin view: invite users, make admins, disable accounts, stop or delete any machine.
- Machines stop automatically after a configurable number of hours (default 8).
- GPU capacity search across several instance types and availability zones, shown in the dashboard.
