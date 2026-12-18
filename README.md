# Isaac Sim Dashboard v2.0

Isaac Sim Dashboard is a web page where each user signs in and starts their own cloud GPU machine running NVIDIA Isaac Sim with one click. Isaac Sim then runs in a browser tab, streamed from the machine. Use it when you need Isaac Sim but don't have a suitable NVIDIA RTX workstation, or when several people need their own Isaac Sim without sharing one computer. Every user gets private file storage that appears inside Isaac Sim, and administrators can invite users and see every machine. The whole setup lives in your own AWS account. You install it with one command and remove it with one command, both run from AWS CloudShell, a terminal in the browser that comes with every AWS account.

## What's new in v2.0

- **Pipeline tab: a 3D environment from recordings.** Upload videos, photos or 360° shots of a real room to **My files**, pick the folder, and a GPU machine of its own turns them into a Gaussian splat in about 30–90 minutes. The result lands in **My files** and so in Isaac Sim's `/workspace`.
- **PLY, USD or both.** The USD file opens directly in Isaac Sim 6.0 and newer (**File → Open**); the PLY is for splat viewers.
- **Pipeline images built in your own account.** `./isaac.sh up` builds them with AWS CodeBuild the first time, in about 30–60 minutes. A free Docker Hub token is recommended for the build (`DOCKERHUB_USER=<name> ./isaac.sh up`).
- **`./isaac.sh delete`** removes everything like `down`, and also the pipeline images, which `down` keeps.
- **Machines stop after 4 hours** by default on new installs (was 8).

**Updating from v1.3:** no machines need to be recreated; the first build of the pipeline images takes about 30–60 minutes. See [Updating and removing](#updating-and-removing).

All changes are listed in [CHANGELOG.md](CHANGELOG.md).

## Prerequisites

You need:

- **An AWS account where you can create resources.** An administrator account is the simplest; a restricted university or company account may block the install. You work in the [AWS Console](https://console.aws.amazon.com/) only.
- **GPU quota in your AWS region.** AWS limits how many GPU machines an account can run; new accounts often start at 0. In the console, open **Service Quotas → AWS services → Amazon EC2 → Running On-Demand G and VT instances**. Each running Isaac Sim machine needs 8 vCPUs, so request at least `8` for one user, or `32` for four users at once. Approval can take a few hours to a couple of days, so do this first.
- **An email address** for the first administrator account. The sign-in details are sent there.
- **Agreement to the NVIDIA Omniverse License Agreement.** The installer downloads NVIDIA's Isaac Sim container, and you accept the license by setting `ACCEPT_EULA=Y`.

You do **not** need to install anything on your own computer. CloudShell already includes the AWS CLI and the AWS SAM CLI (`sam`), the two tools the installer uses.

## Quickstart

**1. Open CloudShell in your region.** In the AWS Console, pick a region in the top-right corner. `eu-central-1` (Frankfurt) is the default here; any region with G-type GPU machines works. Then click the CloudShell icon (`>_`) in the top bar.

**2. Upload the project.** On the project's GitHub page, open **Releases**, pick the latest release, and download `isaac-sim-dashboard.zip` from its **Assets**. Don't use the "Source code" downloads; they unpack into a differently named folder. In CloudShell, use **Actions → Upload file** to upload the ZIP, then run:

```bash
cd ~ && unzip -o isaac-sim-dashboard.zip && cd isaac-sim-dashboard
```

**3. Install.** Replace the email address with your own:

```bash
ADMIN_EMAIL=your@email.com ACCEPT_EULA=Y ./isaac.sh up
```

The first install takes about 5–10 minutes. It ends with output like this:

```
==> Done. Dashboard: https://example.cloudfront.net/
==> The first admin (your@email.com) receives a registration code by email.
```

**4. Sign in.** Open the dashboard URL and sign in with your email address and enter the **registration code** from the email as the password. The email comes from `no-reply@verificationemail.com`. You must set a new password on first sign-in: at least 12 characters, with upper case, lower case and a number.

If the email doesn't arrive (university and company mail servers often filter this sender), set a password yourself in CloudShell:

4.1. Find the user pool ID:
```bash
aws cognito-idp list-user-pools --max-results 20 --region eu-central-1 \
--query "UserPools[?Name=='isaac-sim-dashboard-users'].Id" --output text
```

4.2. Check the account status:
```bash
aws cognito-idp admin-get-user --user-pool-id <POOL_ID> --username <ADMIN_EMAIL> \
--region eu-central-1 --query UserStatus
```

4.3. Set a permanent password (at least 12 characters, with upper case, lower case and a number):
```bash
aws cognito-idp admin-set-user-password --user-pool-id <POOL_ID> --username <ADMIN_EMAIL> \
--password '<your password>' --permanent --region eu-central-1
```

**5. Start Isaac Sim.** Click **Start machine**. The dashboard first searches for a free GPU machine; the **GPU capacity search** table shows every machine type and zone it tries. It then shows the setup steps. The first start takes 20–30 minutes, because the Isaac Sim container (about 20 GB) is downloaded and its shader cache is built. When the status shows **Ready**, click **Open Isaac Sim**. It opens in a new tab and needs a Chromium-based browser such as Chrome or Edge.

### Daily use

| Button | What it does | Cost while in this state |
|---|---|---|
| **Stop machine** | Shuts the machine down but keeps its disk, so the next start takes only a few minutes. | Disk storage only, about 20–25 USD per month |
| **Delete machine** | Removes the machine and its disk. Your files are kept. The next start is a full 20–30 minute first start again. Click twice: the first click turns the button red, the second deletes. | Nothing |
| **Allow my current IP** | The stream only works from the internet address you started the machine from. Click this after changing networks, for example to another Wi-Fi or a VPN. | – |

**My files** is a small file manager for your private storage, which appears in Isaac Sim as the folder `/workspace`:

- Upload files with **Upload files** or by dragging them onto the drop zone. Upload whole folders, including empty subfolders, by dragging them onto the drop zone. They go into the folder you have open.
- Create folders, open them with a click, and go back with the path above the list (`/workspace / scenes / ...`).
- Rename, download and delete with the small buttons in each row. Deleting a folder deletes everything in it.
- Tick several items to move or delete them together, or drag items onto a folder or onto a part of the path.
- The total size and number of files are shown next to the title.

While your machine runs, **My files** and `/workspace` are synced in both directions about every 30 seconds. Uploads, new folders, moves and deletions in the dashboard appear in Isaac Sim, and what you save, move or delete in `/workspace` appears in the dashboard; the list refreshes itself every 30 seconds while the machine runs, or click **Refresh**. **Deleting a file in Isaac Sim also deletes it from My files.** If a file was changed on both sides within the same 30 seconds, the newer version keeps the name and the other one is kept as `<name>.conflict1`. The hidden file `.isaac-sync` in `/workspace` keeps the sync running; leave it there.

Running machines are stopped automatically after 4 hours (or the `MAX_SESSION_HOURS` your administrator set), so a forgotten machine doesn't keep costing money.

### Pipeline: a 3D environment from recordings

The **Pipeline** tab, between **Workspace** and **Admin**, turns videos, photos or 360° shots of a real room into a 3D environment: a Gaussian splat, as `scene.ply` and/or `scene.usd`, which Isaac Sim opens directly. It runs the pipeline in `pipeline/` (preprocess → COLMAP → fVDB Reality Capture) and then, for USD, the converter in `convert/`.

1. Upload the recordings to a folder in **My files**: videos (MP4, MOV, M4V, MKV) or photos (JPG, PNG, HEIC). Subfolders are included.
2. On the **Pipeline** tab, pick that folder, the type of recordings (detect automatically, normal camera or 360° camera), the quality, the output file and a name. **Standard** trains 60,000 steps; **Quick test** trains 15,000 and is done sooner, with less detail. **Output file**: **PLY and USD** (the default), **USD (for Isaac Sim)** or **PLY (Gaussian splat)**. The PLY is for splat viewers such as SuperSplat; the USD is made from it in about a minute at the end of the job.
3. Click **Start computation**. The job gets its own GPU machine, separate from your Isaac Sim machine, which is started, runs the job and deletes itself at the end. The list shows the step (1–4), the progress and the time left in the step, updated every 15 seconds. A job takes about 30–90 minutes.
4. When it has finished, the result is in **My files** under `pipeline/<name>/`, and so in `/workspace/pipeline/<name>/` in Isaac Sim: `scene.usd`, and/or `scene.ply` with the COLMAP point cloud `sparse_points.ply`, depending on the output file you chose. You can also download `scene.ply` and `scene.usd` from the job. If the conversion to USD fails, the job still finishes and saves the PLY files instead, with a warning.

**Opening the result in Isaac Sim.** On your Isaac Sim machine, choose **File → Open** and open `/workspace/pipeline/<name>/scene.usd`, or drag it into an open scene to add it there. The file holds one prim `/World/Scene` of the OpenUSD type `ParticleField3DGaussianSplat`, which Isaac Sim 6.0 and newer renders natively (the default `ISAAC_IMAGE` is 6.2.0; older versions show nothing). Keep in mind:
- The splat is only visible: it has no collision geometry, so robots fall through it. Add a ground plane (**Create → Physics → Ground Plane**) or your own collision objects.
- +Z is up, as in Isaac Sim, but the scale is arbitrary: the pipeline doesn't know real distances. Scale the prim (or its parent) so that a known distance in the room has the right length.
- The origin is at the middle of the reconstructed points, not on the floor.

Each user can run one job at a time. **Cancel** (two clicks) stops the job within about half a minute. **Delete** removes a finished job from the list; its result in My files is kept. If the recordings can't be used, the job says why and what to change, in German, as the pipeline writes it. **Machine log** shows the job machine's output.

Tips for good recordings, from the pipeline's description: move slowly and steadily so consecutive images overlap by about two thirds, go once all the way around the area while looking towards its centre, keep the light even, and avoid moving people. Carry a 360° camera on a pole above head height.

A job machine costs about as much per hour as an Isaac Sim machine, so roughly 1–3 USD per job. It runs on the GPU quota you also use for Isaac Sim machines.

Administrators see an extra **Admin** tab (**Verwaltung** in German), where they can invite users by email, make other users admins, disable accounts, and stop or delete any machine.

Every **Delete** button, for files, your machine and in the Admin tab, asks for a second click instead of opening a browser pop-up, because pop-ups don't appear when the dashboard is embedded in OLAT. If you don't click again within 5 seconds, nothing is deleted.

The dashboard starts in light mode. The sun and moon buttons at the top right, left of the flags, switch between the light and the dark theme; the browser remembers the choice.

The dashboard is in German by default. Use the German and UK flags at the top right to switch between German and English; the browser remembers the choice. Only the dashboard itself is translated. Status details and error messages sent by the server, the boot log, emails and everything in CloudShell stay in English.

### Updating and removing

To update to a new version, first download `isaac-sim-dashboard.zip` from the latest release on GitHub. In CloudShell, remove the previous directory and the previous ZIP file:
```bash
cd ~ && rm -rf ~/isaac-sim-dashboard && rm isaac-sim-dashboard.zip
```

Upload the new ZIP file, unzip it and change into the directory:
```bash
cd ~ && unzip isaac-sim-dashboard.zip && cd isaac-sim-dashboard
```

Run the install command without variables. Existing users, files and machines are kept:
```bash
./isaac.sh up
```

When you update from v1.0, the dashboard gets its own sign-in form instead of Cognito's sign-in pages. After that update, everyone has to sign in once more; passwords stay the same.

When you update from v1.1, nobody has to sign in again. Reload the dashboard once (Ctrl+Shift+R) so the browser loads the new files; it then opens in German.

When you update from v1.2, all machines have to be recreated once, because new machines get their file access in a new, safer way (each machine can only reach its owner's files). **Before** running `./isaac.sh up`, delete all machines: in the **Admin** tab click **Delete** for each machine, or ask every user to click **Delete machine**. Stored files are kept, and a running machine copies its last changes to the storage first. After the update, users click **Start machine** to get a new one.

If you update first, machines from v1.2 or older lose access to the storage at once: a running one can no longer copy its changes (changes made since its last copy, at most about 2 minutes earlier, are lost when it is deleted), and a stopped one can't be started; the dashboard then asks to delete it.

When you update from v1.3, machines are kept and don't have to be recreated. `./isaac.sh up` starts the first build of the pipeline images (about 30–60 minutes, see [Pipeline settings](#pipeline-settings)); until it has finished, the **Pipeline** tab says the pipeline is being set up. Give a Docker Hub token for the build with `DOCKERHUB_USER=<name> ./isaac.sh up`. The automatic stop keeps your current `MAX_SESSION_HOURS`; only new installs use the new default of 4 hours. Reload the dashboard once (Ctrl+Shift+R).

All changes are listed in [CHANGELOG.md](CHANGELOG.md).

Show the installation status and all machines:

```bash
./isaac.sh status
```

Remove **everything**, including all users, all machines and all stored files, but keep the pipeline images (see below). You are asked to type `yes`:

```bash
./isaac.sh down
```

`down` leaves nothing of the dashboard in the region except the four pipeline images in Amazon ECR (repositories `<stack name>-umgebung-preprocess`, `-colmap`, `-fvdb` and `-convert`, about 2 USD per month). They are kept on purpose: building them takes 30–60 minutes, so the next `./isaac.sh up` with the same stack name uses them right away, and the Pipeline tab works as soon as the stack is deployed. To remove them as well, use `delete` instead of `down`. It does everything `down` does and then deletes the four repositories with their images:

```bash
./isaac.sh delete
```

Besides the stack itself (users, website, API, network, both S3 buckets with all files) and all machines with their disks and security groups, it also deletes:

- the CloudWatch log groups of the dashboard's Lambda functions, which AWS creates outside the stack;
- SAM's helper stack `aws-sam-cli-managed-default` with its upload bucket, which `./isaac.sh up` created on the first install. It is shared by all SAM projects in the region, so `down` keeps it, with a message, if another SAM project there still uses it.

If you removed the dashboard with an older version, these two were left behind. Run `./isaac.sh down` again with the current version: when the stack no longer exists, it removes only these leftovers.

Only the project folder and ZIP in your CloudShell home directory stay. Remove them with:

```bash
cd ~ && rm -rf ~/isaac-sim-dashboard ~/isaac-sim-dashboard.zip
```

To stop a single machine, use **Stop machine** in the dashboard, not `down`.

## The three most important settings

Set these as variables in front of `./isaac.sh up`, on the first install or on any later update. A value you set is remembered: later runs of `./isaac.sh up` without it keep the last value. To go back to the default, set the default value explicitly.

### 1. `INSTANCE_TYPE` and `FALLBACK_INSTANCE_TYPES`: which GPU machine is used

`INSTANCE_TYPE` is the preferred GPU machine type; the default is `g6e.2xlarge` (NVIDIA L40S GPU, 8 vCPUs). If AWS has none free, the dashboard tries the `FALLBACK_INSTANCE_TYPES` in order, in every zone of the region. The default fallback list is `g6e.xlarge,g6.2xlarge,g5.2xlarge,g6.4xlarge,g5.4xlarge,g4dn.2xlarge`.

```bash
INSTANCE_TYPE=g6.2xlarge FALLBACK_INSTANCE_TYPES=g5.2xlarge,g6e.2xlarge ./isaac.sh up
```

Only G-family types (`g4dn`, `g5`, `g6`, `g6e`, `g7e`) are allowed, because streaming needs the NVIDIA video encoder those GPUs have. `g4dn` (an older T4 GPU) is the last resort: Isaac Sim is slow on it, or may not start at all. Set `FALLBACK_INSTANCE_TYPES=` (empty) to never use another type.

### 2. `MAX_SESSION_HOURS`: automatic stop

A running machine is stopped automatically after this many hours. The default is `4` (8 before v2.0), and the allowed range is 1–72. A GPU machine costs about 1–3 USD per hour while running, so this limit protects you from forgotten machines.

```bash
MAX_SESSION_HOURS=8 ./isaac.sh up
```

### 3. `AWS_REGION`: where everything runs

This sets the AWS region for the whole installation. By default it is the region CloudShell is open in, or `eu-central-1` if none is set. Pick a region close to your users, because the stream lag depends on the distance. The region needs G-type GPU machines and at least three availability zones. The GPU quota is set separately per region, so request it again there.

```bash
AWS_REGION=eu-west-1 ADMIN_EMAIL=your@email.com ACCEPT_EULA=Y ./isaac.sh up
```

To run a second, independent installation next to the first one, for example for testing, also give it its own `STACK_NAME`, such as `STACK_NAME=isaac-dev`. To use another Isaac Sim version, set `ISAAC_IMAGE`; the default is `nvcr.io/nvidia/isaac-sim:6.2.0`.

### Pipeline settings

The images of the pipeline are built in your AWS account by **AWS CodeBuild** and stored in **Amazon ECR**, in four repositories that `./isaac.sh up` creates outside the stack (`<stack name>-umgebung-preprocess`, `-colmap`, `-fvdb` and `-convert`), so `./isaac.sh down` keeps them (`./isaac.sh delete` removes them). `up` starts the build itself when ECR has no images of the current `pipeline/` and `convert/` folders yet, so after a change of the files that go into the images or the first time; it doesn't wait for it. If the images are already there, for example after `down` and a new `up`, it uses them and the Pipeline tab works right away. The first build takes about 30–60 minutes. Until it has finished, the Pipeline tab says that the pipeline is being set up. You can follow the build in the CodeBuild console (project `<stack name>-pipeline-build`).

- `PIPELINE_INSTANCE_TYPES`: the GPU machine types for jobs, tried in this order in every zone. The default is `g6e.xlarge,g6e.2xlarge,g6.2xlarge,g5.2xlarge,g6.4xlarge,g5.4xlarge`. The pipeline needs an Ampere GPU or newer, so `g4dn` is not allowed.
- `PIPELINE_MAX_HOURS`: a job machine is deleted after this many hours even if the job hasn't finished, so a job that hangs doesn't keep costing money. The default is `6`, the allowed range 1–48.

```bash
PIPELINE_INSTANCE_TYPES=g6e.xlarge,g6e.2xlarge PIPELINE_MAX_HOURS=4 ./isaac.sh up
```

**Docker Hub token (recommended).** The images are built on base images from Docker Hub. Docker Hub allows only about 10 anonymous downloads per hour per IP address, and CodeBuild machines share their addresses with other AWS customers, so a build can fail with `429 Too Many Requests` before it really starts. With a free Docker Hub account the limit counts for your account instead:

1. Sign in at [hub.docker.com](https://hub.docker.com) (a free account is enough), open **Account settings → Personal access tokens**, and create a token with the access **Public Repo Read-only**.
2. Pass your Docker Hub user name to `up`. It asks for the token without showing it, checks it with Docker Hub, and stores it encrypted in AWS Systems Manager Parameter Store (`/<stack name>/dockerhub/`). Later runs of `up` reuse it.

```bash
DOCKERHUB_USER=<your Docker Hub name> ./isaac.sh up
```

The build then logs in to Docker Hub before it downloads anything. Without a token it downloads anonymously, and `up` warns about that. `./isaac.sh down` deletes the stored token too. Because `down` keeps the images, you only need to give it again when a new build is needed, for example after `pipeline/` changed or after `./isaac.sh delete`. To replace the token, run the command above again.

### Embedding the dashboard in an LMS (OLAT)

The dashboard can be shown inside a course page, for example as an OLAT "External page" element pointing to the dashboard URL. It has its own sign-in form for this, because Cognito's sign-in pages refuse to load inside a frame. Only the sites listed in `FRAME_ANCESTORS` may embed it; the default is `https://olat.vcrp.de`. Give several sites separated by spaces, or an empty value to forbid embedding:

```bash
FRAME_ANCESTORS="https://olat.vcrp.de https://lms.example.org" ./isaac.sh up
```

**Open Isaac Sim** always opens the stream in a new browser tab. If the LMS blocks new tabs from the frame, allow popups for the course element.

## When something goes wrong

| What you see | What to do |
|---|---|
| **S3 Bucket does not exist** during `./isaac.sh up` | SAM's upload bucket was deleted. Since v1.2, `./isaac.sh up` notices this and recreates it, so just run it again. With older versions, delete the stack `aws-sam-cli-managed-default` in the CloudFormation console first. |
| **Start failed – No GPU capacity available** | AWS has no free GPU machine of any listed type. Try again later, or use another region. |
| **Start failed – vCPU quota** | Request a higher GPU quota (see Prerequisites). |
| A setup step takes very long, or **Start failed** with "see boot log" | Open **Boot log** under the status. It shows the machine's setup output, updated every 15 seconds. The last lines usually show the error. |
| Isaac Sim tab opens but stays black | Click **Allow my current IP**, then reload the Isaac Sim tab. |
| A file deleted or moved in **My files** comes back | The machine was created with v1.2 or older, which copies files back one way. Delete the machine once and start it again; your files are kept. |
| **This machine was set up by an older version of the dashboard and can't reach your files anymore** | The machine was created with v1.2 or older. Click **Delete machine**, then **Start machine**; your stored files are kept. |
| The **Pipeline** tab says setting up the pipeline failed, and the build log shows `429 Too Many Requests` | Docker Hub's limit for anonymous downloads was used up. Store a Docker Hub token (see **Pipeline settings**): `DOCKERHUB_USER=<name> ./isaac.sh up`, which starts a new build. If the log says "Docker Hub login failed", the stored token is wrong or was deleted on Docker Hub; give a new one the same way. |
| The **Pipeline** tab says the pipeline is still being set up | The image build hasn't finished. Wait for it (CodeBuild console, project `<stack name>-pipeline-build`). If it says the setup failed, open the build's log there, fix the cause and run `./isaac.sh up` again, which starts a new build. |
| A pipeline job fails with **GPU_DRIVER_TOO_OLD** | The Deep Learning AMI on the job machine has an NVIDIA driver older than 575. Deploy again later, when AWS has updated the AMI, or set a newer AMI with the template parameter `AmiId`. |
| A finished job says **the conversion to USD failed** | The job saved `scene.ply` instead. Open **Machine log** in the job: the lines after `=== convert` show the converter's message. The converter needs the PLY format described in `pipeline/vertrag/VERTRAG.md`; if the message says so, the pipeline's output format has changed. |
| A pipeline job fails with **MACHINE_GONE** | The job machine ended without a result, for example because `PIPELINE_MAX_HOURS` was reached or an administrator deleted it. Open **Machine log** in the job and start the job again. |
| Files don't appear in `/workspace` (or in **My files**) after a minute | On the machine, run `sudo journalctl -u isaac-sync --since -10min` to see the sync's messages. |

If the boot log isn't enough, you can open a terminal on the machine from CloudShell. SSH isn't needed. First list the IDs of the running machines, then connect to one:

```bash
aws ec2 describe-instances --filters "Name=tag:Project,Values=isaac-sim-dashboard" "Name=instance-state-name,Values=running" --query "Reservations[].Instances[].[InstanceId, Tags[?Key=='OwnerEmail'].Value|[0]]" --output text
aws ssm start-session --target i-0123456789abcdef0
sudo tail -100 /var/log/isaac-boot.log
sudo docker logs --tail 80 isim-isaac-sim-1
```

## Project structure

```
isaac-sim-dashboard/
├── isaac.sh            The only command you run: up | down | delete | status
├── API.md              Reference for the HTTP API, for scripts and integrations
├── template.yaml       Describes everything AWS creates for the installation (network, login,
│                       storage, web hosting, API, GPU machine template). Deployed with AWS SAM.
├── src/                Server code runs on AWS Lambda (Python 3.12)
│   ├── instance.py     Start / stop / delete your own machine, boot log
│   ├── ec2ops.py       GPU machine logic: capacity search, fallbacks, firewall per user, status
│   ├── files.py        Your private file storage: list, upload/download links, folders, move, delete
│   ├── credentials.py  Gives each GPU machine short-lived storage keys for its owner's files only
│   ├── pipeline.py     Pipeline tab: starts a GPU machine per job, reports progress and results
│   ├── admin.py        Admin tab: users and all machines
│   ├── autostop.py     Runs every 15 minutes, stops machines after MAX_SESSION_HOURS and deletes
│   │                   pipeline job machines after PIPELINE_MAX_HOURS
│   ├── common.py       Shared helpers (login check, error responses)
│   ├── userdata.sh     Setup script that runs on each GPU machine: installs Docker and rclone,
│   │                   downloads Isaac Sim, builds the web viewer, syncs /workspace with S3
│   └── pipeline_userdata.sh  Script of a pipeline job machine: runs one job, saves the result, shuts down
├── pipeline/           The 3D environment pipeline (Docker images, its own README and
│                       contract in vertrag/VERTRAG.md); built into ECR by CodeBuild
├── convert/            Turns the pipeline's scene.ply into scene.usd for Isaac Sim (ply_to_usd.py,
│                       its Dockerfile and test); built into ECR by CodeBuild with the pipeline
├── tests/              Offline tests and policy checks for maintainers (see "Checking the file access")
└── frontend/           The dashboard web page (plain HTML/CSS/JavaScript, no build step)
    ├── index.html
    ├── app.js
    ├── i18n.js         All dashboard texts in German and English
    └── styles.css
```

How the parts fit together: the dashboard page is served through CloudFront and calls an API. The API checks your login (Amazon Cognito) and runs the Python functions in `src/`. When you click **Start machine**, those functions create a GPU machine (Amazon EC2) from the AWS Deep Learning AMI and pass it `userdata.sh`. The machine runs Isaac Sim and NVIDIA's web viewer in Docker, and streams to your browser over WebRTC. Its firewall only lets in your own IP address. Your files are stored in Amazon S3; on the machine, rclone keeps `/workspace` and your S3 folder in sync in both directions. To call the API from your own scripts, see [API.md](API.md).

**Who can reach the files.** Users can run their own Python code in Isaac Sim, so everything the machine may do, its user may do. The machine's own AWS role therefore has no storage rights at all. It may only ask `credentials.py` for keys. That function checks which machine is asking (AWS confirms this from the signed request; the machine can't fake it), reads the machine's owner from its tags, and returns keys that work for 15 minutes and only for that owner's folder `users/<owner>/` and the machine's own status files. Code on one user's machine can't list, read, change or delete another user's files. Nothing is created per user, so there is nothing extra to clean up when a machine or user is deleted.

**The pipeline.** A pipeline job is a folder in the storage bucket, `pipeline/<owner>/<job>/`. `pipeline.py` writes the job's description there and starts a GPU machine with `pipeline_userdata.sh`. That machine pulls the pipeline images from ECR, copies the recordings, runs the three stages and copies its progress, log and result back every 15 seconds; the dashboard reads them from there. A cancel is a marker file in the same folder. If the job asks for USD, the machine then runs the convert image on `scene.ply`. At the end it copies the chosen files (`scene.ply`, `scene.usd`) to the owner's files and shuts down, which deletes it. Its storage keys come from `credentials.py` too, and only work for reading its owner's files, writing to `users/<owner>/pipeline/` and its own job's folder.

**Key dependencies:**
- **Tools**, preinstalled in CloudShell: AWS CLI v2, AWS SAM CLI.
- **AWS services:** CloudFormation, Lambda, API Gateway (HTTP API), Cognito, S3, CloudFront, EC2, Systems Manager, EventBridge, CodeBuild and ECR (pipeline images).
- **On the GPU machine:**
  - AWS Deep Learning Base AMI (Ubuntu 22.04, NVIDIA driver)
  - Docker with the NVIDIA Container Toolkit
  - The NVIDIA Isaac Sim container `nvcr.io/nvidia/isaac-sim`
  - [rclone](https://rclone.org) (`rclone bisync`) for the two-way sync of `/workspace` with S3
  - NVIDIA's WebRTC web viewer, built from the [isaac-sim/IsaacSim](https://github.com/isaac-sim/IsaacSim) repository

## Checking the USD converter (maintainers)

`convert/test_ply_to_usd.py` converts a small synthetic splat and checks the USD file. It needs the converter's own packages:
```bash
pip install -r convert/requirements.txt pytest && python -m pytest convert
```

To try the converter on a real result, for example a downloaded `scene.ply`: `python convert/ply_to_usd.py scene.ply scene.usd`.

## Checking the file access (maintainers)

Two checks in `tests/` show that a machine only reaches its owner's files:

- `tests/test_credentials.py` runs offline with [moto](https://github.com/getmoto/moto), a fake AWS. It checks that `credentials.py` gives keys only to a machine of this installation, only while it runs or stops, and always limited to the owner's folder, and that the machine's helper signs its request correctly.
  ```bash
  pip install -r tests/requirements.txt && python -m pytest tests
  ```
- `tests/simulate_policies.py` asks AWS's IAM policy simulator to evaluate the real policies from `template.yaml` and `credentials.py`. It lists each action on the own folder, another user's folder and the status files as allowed or denied, and fails if any result is unexpected. It needs AWS credentials (for example in CloudShell, after `pip install pyyaml`) and creates nothing.
  If your role may not use the simulator (like the `IsaacSimDeveloper` SSO role), the script uses IAM Access Analyzer instead. That one can't take request details such as the folder being listed, so it skips the listing and Lambda-invoke checks and says so. The listing rule is still checked by `test_credentials.py`.
  ```bash
  python3 tests/simulate_policies.py
  ```

## Releasing a new version (maintainers)

Users install from the ZIP attached to a GitHub release, so every new version needs a tag and a release. Run this on a computer with `git` and the [GitHub CLI](https://cli.github.com/) (`gh`), signed in with `gh auth login`.

1. Add the changes under a new version heading in [CHANGELOG.md](CHANGELOG.md), then commit and push:
   ```bash
   git add -A && git commit -m "Describe the change" && git push
   ```
2. Pick the new version number and update the title of this README if it changed. Then tag the release, build the ZIP from the tag, and publish it. Replace `v2.0` with the new version:
   ```bash
   VERSION=v2.0
   git tag -a "$VERSION" -m "Isaac Sim Dashboard $VERSION" && git push origin "$VERSION"
   git archive --format=zip --prefix=isaac-sim-dashboard/ -o isaac-sim-dashboard.zip "$VERSION"
   awk -v v="$VERSION" '/^## /{p=($2==v); next} p' CHANGELOG.md > release-notes.md
   gh release create "$VERSION" isaac-sim-dashboard.zip --title "Isaac Sim Dashboard $VERSION" --notes-file release-notes.md
   rm isaac-sim-dashboard.zip release-notes.md
   ```

The `--prefix` makes the ZIP unpack into `isaac-sim-dashboard/`, which the install commands above expect. The `awk` line copies the new version's section of CHANGELOG.md into the release notes.
