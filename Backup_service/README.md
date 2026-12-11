# NYP Video Librarian — Backup Service

AWS CDK stack that provisions an EC2 instance with [LucidLink](https://www.lucidlink.com/) and [rclone](https://rclone.org/) for video file backup.

## Infrastructure

| Resource | Details |
|---|---|
| EC2 | `t3a.medium`, Amazon Linux 2023, `us-east-1b` (`subnet-c0dbdca4`) |
| EBS | 30 GB `gp3` root volume (`/dev/xvda`) |
| VPC | `vpc-e7469f9c` |
| Key pair | `nyp.dev.ds` |
| Secret | `backup-service/lucid2` (Secrets Manager) |
| Secret | `backup-service/dropbox` (Secrets Manager) - Stores Dropbox API credentials for rclone |

SSH (22) and HTTP (80, media/thumbnails via nginx) ingress are both allowed from `10.199.240.0/20`, `10.195.240.0/20`, `10.197.240.0/20`, `10.193.240.0/20`.

Available subnets (change `subnets[0]` in the stack to switch):
- `subnet-c0dbdca4` — `us-east-1b`
- `subnet-3b3b6766` — `us-east-1a`
- `subnet-7671903c` — `us-east-1d`

## On Instance Startup

1. Installs `fuse3`, `lucid2`, `rclone`, `wget`, `unzip`, `jq`, `cronie`, and `nginx`.
2. Enables and starts the `crond` service.
3. Sets the system timezone to `America/New_York`.
4. Creates `/usr/local/bin/lucid2-start.sh` — fetches LucidLink credentials from Secrets Manager and starts the LucidLink daemon.
5. Registers and enables a systemd service (`lucid2`) that runs the daemon as `ec2-user` on every boot, mounting the filespace at `/home/ec2-user/fileshare`.
6. Sets up rclone Dropbox remote (`nyp_dropbox`) by fetching credentials (client ID, client secret, and token) from the `backup-service/dropbox` secret in AWS Secrets Manager.
7. Adds a cron job for the `ec2-user` to run `rclone copy /home/ec2-user/fileshare/ nyp_dropbox:/nyp_video_backup --max-age 1d` every day at 6 AM, logging output to `/var/log/rclone_backup.log`.
8. Downloads a static `ffmpeg` build to `/usr/local/bin/ffmpeg` (used by `src/fs.py` to generate video thumbnails).
9. Configures and starts `nginx`, serving `/media/` from `/home/ec2-user/fileshare/` (the LucidLink mount) and `/thumbnails/` from `/home/ec2-user/backup-service/thumbnails/`. Runs as `ec2-user` (not the default `nginx` user) so it can read files owned by `ec2-user` under both directories. See [Media & Thumbnails](#media--thumbnails).

## Media & Thumbnails

`api-service` can't serve the archive itself — it deploys to ECS, a separate host with no access to this instance's LucidLink FUSE mount — so this instance serves its own bytes directly over HTTP via nginx:

- **`GET /media/<path>`** — the raw archive file, for video playback. Point the UI's `VITE_MEDIA_BASE_URL` at `http://<instance-eip-or-dns>/media`.
- **`GET /thumbnails/<id>.jpg`** — a generated thumbnail, where `<id>` is the same base64url-encoded path the UI already uses for video-detail routing (`encodeVideoId()` in the UI's `src/utils/video.js`, mirrored server-side by `_thumbnail_id()` in `src/fs.py`). Point the UI's `VITE_THUMBNAIL_BASE_URL` at `http://<instance-eip-or-dns>/thumbnails`.

Thumbnails are generated once per video file, inline during the same background walk that populates the `ls` cache (`src/fs.py`'s `_walk_listing`) — not on request, and never sent back over SQS (a reply that size would repeat the same "HTTP content length exceeded" failure a large plain-text listing already caused). A video's thumbnail is skipped if it already exists on disk, so re-walks only generate thumbnails for files that are new since the last walk.

Relevant environment variables (all optional, sensible defaults shown):

| Variable | Purpose | Default |
|---|---|---|
| `THUMBNAIL_DIR` | Where generated thumbnails are written; nginx's `/thumbnails/` alias must point here | `thumbnails` (relative to the systemd unit's `WorkingDirectory`, i.e. `/home/ec2-user/backup-service/thumbnails`) |
| `THUMBNAIL_SEEK_SECONDS` | How many seconds into the video ffmpeg seeks before grabbing a frame | `3` |
| `FFMPEG_BIN` | Path to the ffmpeg binary | `ffmpeg` (resolved via `PATH`; installed to `/usr/local/bin/ffmpeg`) |

**Getting nginx/ffmpeg onto an already-running instance:** EC2 `UserData` only runs on
first boot, so a `cdk deploy` that only changes the userdata script does nothing to an
instance that's already up — it would need to be replaced for the new userdata to
execute. `deploy/setup_remote.sh` installs/configures nginx and ffmpeg the same way,
idempotently, and that script already runs on every normal CI/CD deploy (push to
`develop`/`staging`/`main` → SSM Run Command, see below) — so a regular app deploy is
enough to get this onto the currently-running instance, no manual SSH and no instance
replacement required. The CDK userdata version exists for instances that don't exist
yet (a replacement or a fresh `cdk deploy` in a new environment).

**nginx default site:** the `nginx` package ships its own default
`server {}` block embedded directly in `/etc/nginx/nginx.conf` (not a separate
`conf.d` file) — `server_name _;`, listening on both `0.0.0.0:80` and `[::]:80`, no
explicit `default_server`. It collides with `archive.conf`'s `server_name _;`, and
since `archive.conf` only listens on IPv4, any IPv6 request on port 80 goes straight
to the stock site with no ambiguity at all — confirmed in production (`curl
http://localhost/` resolved `localhost` to `::1` and got the "Welcome to nginx"
page instead of the archive). Both the CDK userdata and `setup_remote.sh` remove
that embedded block (`sed -i '/^    server {$/,/^    }$/d' /etc/nginx/nginx.conf`)


## S3 superset archive 

An add-on that mirrors **all** archive content — the live LucidLink fileshare
*plus* the historical Dropbox archive — into one S3 bucket that only ever
grows. Besides being a third copy, the bucket is the prerequisite for the
planned AWS features (Transcribe/Rekognition/MediaConvert only read from S3)
and the future presigned-URL media serving path for the UI.

Two
independent switches must both be flipped before anything happens:

1. **Infra:** the bucket and its IAM grants only exist in the CDK stack when
   `ARCHIVE_BUCKET_NAME` is set at synth time (same optional-env pattern as
   the SQS grants). A `cdk deploy` without it changes nothing S3-related.
2. **Jobs:** `deploy/s3-sync.sh` exits immediately unless the operator has
   created `/home/ec2-user/backup-service/s3_sync.env` on the instance, and
   `setup_remote.sh` only installs (and otherwise removes) the cron entries
   based on that same file. Ordinary CI/CD deploys never enable the feature.

Nothing in the browsing/media stack (SQS, SQLite, nginx on port 80) is
involved in any way.

### Design guarantees

- **Superset by construction:** every mode is `rclone copy` — nothing ever
  deletes from the bucket. Files removed from LucidLink stay in S3 forever.
- **Superset by IAM:** the instance role is granted put/get/list/multipart but
  deliberately **not** `s3:DeleteObject`, so even a buggy job cannot delete.
- **No fighting over conflicting versions:** the Dropbox job runs with
  `--ignore-existing`, so it only contributes paths S3 doesn't have yet;
  LucidLink (the live side) is authoritative for everything else. Bucket
  versioning (superseded versions expire after 90 days) backstops overwrites.
- **No hourly tree walks:** the hourly job uses `--max-age 2h --no-traverse`
  (the same trick as the daily Dropbox backup cron). All jobs share one
  `flock` so runs never stack.
- **No accidental full backfill:** `reconcile` (no age filter) and `dropbox`
  (pulls in Dropbox's whole archive) can each turn into a multi-day transfer
  the first time they run, so neither is installed by default — see
  `S3_SYNC_JOBS` below. Enabling the feature only ever starts the cheap
  `hourly` job unless you explicitly opt in to more.
- Junk excluded everywhere: `.Trashes/**`, `.DS_Store`, `._*`.

### The jobs (`deploy/s3-sync.sh`)

| Cron (if enabled) | Mode | What it does | Installed by default? |
|---|---|---|---|
| hourly | `hourly` | LucidLink → S3, recently-modified files only | **Yes** |
| 1 AM | `reconcile` | LucidLink → S3, full compare (can run for days the first time) | No — opt in via `S3_SYNC_JOBS` |
| 8 AM | `dropbox` | Dropbox → S3, gap-fill only (after the 6 AM Dropbox backup) | No — opt in via `S3_SYNC_JOBS` |
| manual only | `seed` | Initial full copy with progress; run in tmux | Never installed to cron |

Which cron jobs get installed is controlled by `S3_SYNC_JOBS` in
`s3_sync.env` — a comma-separated subset of `hourly`, `reconcile`,
`dropbox`. Defaults to `hourly` alone. This means: turning the feature on
**only** protects new/changed content going forward. The existing archive's
historical backfill — reaching full "everything in S3" coverage — is a
**separate, deliberate decision** made later, either by adding `reconcile`
and/or `dropbox` to `S3_SYNC_JOBS` (accepting that the first run will be a
long, full-archive transfer), or by running `seed` by hand, ideally
bandwidth-throttled (`BWLIMIT`) and/or scoped to one folder at a time via
`SRC_DIR`, so it happens on your terms rather than as a surprise.

### Activation runbook

1. **Create the bucket.** If you create it yourself (console or
   `aws s3 mb`), **skip `cdk deploy` for this** — the bucket name is
   globally unique, so CDK would try to create a *second* bucket with the
   same name and fail, and this stack's `cdk deploy` currently also risks
   replacing the EC2 instance (see the caution below). Instead, grant the
   instance role access directly:

   ```bash
   aws iam put-role-policy \
     --role-name <instance-role-name> \
     --policy-name S3ArchiveBucketAccess \
     --policy-document '{
       "Version": "2012-10-17",
       "Statement": [
         {"Effect": "Allow", "Action": ["s3:ListBucket", "s3:GetBucketLocation"], "Resource": "arn:aws:s3:::<bucket-name>"},
         {"Effect": "Allow", "Action": ["s3:PutObject", "s3:GetObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"], "Resource": "arn:aws:s3:::<bucket-name>/*"}
       ]
     }'
   ```

   Deliberately no `s3:DeleteObject`, matching the CDK-managed path's IAM
   design. (If instead you want CDK to own bucket creation from a clean
   slate, use `ARCHIVE_BUCKET_NAME` at synth time as before — just be aware
   of the instance-replacement risk noted below first.)

2. **Enable the jobs on the instance** (SSH or Session Manager):

   ```bash
   cat > /home/ec2-user/backup-service/s3_sync.env <<'EOF'
   ARCHIVE_BUCKET=<bucket-name>
   S3_SYNC_JOBS=hourly   # add ",reconcile" and/or ",dropbox" only when ready for a full backfill
   # Optional overrides (defaults shown):
   # BWLIMIT=40M          # rclone syntax; timetables work: "08:00,30M 20:00,off"
   # TRANSFERS=4
   EOF
   ```

   Then either push any commit to develop (the deploy re-runs
   `setup_remote.sh`, which installs only the jobs listed in
   `S3_SYNC_JOBS`) or run
   `bash /home/ec2-user/backup-service/deploy/setup_remote.sh` manually.

3. **Verify:** drop a test file in the fileshare and confirm it reaches S3
   within the hour. Logs: `/home/ec2-user/backup-service/logs/rclone_s3.log`.

4. **When ready for full coverage** of the existing archive, either add
   `reconcile` (and/or `dropbox`) to `S3_SYNC_JOBS` and redeploy, or run
   `seed` by hand:

   ```bash
   tmux new -s s3seed
   BWLIMIT="08:00,30M 20:00,off" TRANSFERS=8 /home/ec2-user/backup-service/deploy/s3-sync.sh seed
   /home/ec2-user/backup-service/deploy/s3-sync.sh dropbox
   ```

   Delete a test file from LucidLink afterward and confirm it *persists* in
   S3 as a sanity check.

**To deactivate:** delete `s3_sync.env` and redeploy (or re-run
`setup_remote.sh`) — the cron entries are removed; the bucket and its content
stay.

**Caution on `cdk deploy` for this stack right now:** a `cdk diff` run
2026-08-05 showed the EC2 instance flagged for **replacement** on the next
real deploy, for reasons unrelated to this feature (the AMI is pinned to
"latest Amazon Linux 2023", which has drifted since the instance's last
boot; the instance type and root volume size also differ from what's
currently declared in code). A replacement means a fresh instance: the
SQLite index and generated thumbnails — both built from many hours of
walking the archive — would be lost and have to rebuild from zero. Until
the AMI is pinned to a fixed id (and the instance-type/volume drift is
resolved deliberately), avoid `cdk deploy` on this stack; prefer direct
AWS CLI changes for anything urgent, as this section does.

### Future steps that build on this (in order)

1. Track per-file S3 sync state in the SQLite index (`last_backup` column) →
   "backed up" badge in the UI.
2. Presigned S3 URLs issued by the api-service for media playback (replaces
   the VPN/port-80 path with HTTPS + per-user auth; the nginx path keeps
   working throughout).
3. AI pipeline: S3 event → MediaConvert (H.264 proxies + audio extraction) →
   Transcribe (subtitles) → Rekognition (labels) → OpenSearch (search by
   spoken/seen content in the UI).

## Deploy

```bash
export LUCID_USERNAME=<your-lucid-username>
export LUCID_PASSWORD=<your-lucid-password>
export DROPBOX_CLIENT_ID=<your-dropbox-client-id>
export DROPBOX_CLIENT_SECRET=<your-dropbox-client-secret>
export DROPBOX_TOKEN=<your-dropbox-token-json> # This should be the full JSON token block obtained from 'rclone authorize'
export SQS_PUB_QUEUE_ARN=<arn-of-the-publisher-queue> # optional; grants sqs:SendMessage to the instance role
export SQS_SUB_QUEUE_ARN=<arn-of-the-listener-queue>  # optional; grants sqs:ReceiveMessage/DeleteMessage to the instance role
export EIP_ALLOCATION_ID=<eipalloc-...>               # optional; reuse a fixed Elastic IP so every instance keeps the same address
export ARCHIVE_BUCKET_NAME=<bucket-name>              # optional; creates the S3 superset archive bucket + instance-role grants (see "S3 superset archive")
cdk bootstrap # for the first time only
cdk deploy
```

## Destroy

```bash
cdk destroy
```

## CI/CD (GitHub Actions → EC2 via AWS SSM)

The application in `src/` is built, tested and deployed across three
environments by [`.github/workflows/ci-cd.yml`](.github/workflows/ci-cd.yml),
which calls the reusable [`.github/workflows/deploy.yml`](.github/workflows/deploy.yml):

- **Test** — runs on every pull request and push to `develop`/`staging`/`main`:
  installs `src/requirements.txt` and runs `pytest tests/`. Pull requests stop
  here (no deploy).
- **Deploy** — after tests pass, deploys to the environment that matches the
  branch (or the one chosen in a manual *Run workflow*). There is **no inbound
  SSH**: the job authenticates to AWS via OIDC, uploads a `src/`+`deploy/`
  tarball and `app.env` to an S3 artifacts bucket, then uses **SSM Run Command**
  to have the instance pull them and run
  [`deploy/setup_remote.sh`](deploy/setup_remote.sh) which:
  1. Creates/updates a virtualenv at `/home/ec2-user/backup-service/venv` and
     installs `deploy/requirements.txt` (runtime = `boto3`, `pydantic`,
     `watchdog`).
  2. Installs the [`backup-service`](deploy/backup-service.service) systemd unit,
     which runs `python -m src.main` as `ec2-user`, restarts on failure, and
     starts on boot.

  The uploaded artifacts (including `app.env`) are removed from S3 after the run
  and the bucket expires objects after 7 days as a backstop.

The service runs as a module (`python -m src.main`) from
`/home/ec2-user/backup-service` so the `from src.*` imports resolve.

### Environments

| Environment | Trigger branch | GitHub Environment |
|---|---|---|
| Development | `develop` | `development` |
| Staging | `staging` | `staging` |
| Production | `main` | `production` |

A manual run (**Actions → CI/CD → Run workflow**) lets you pick any of the three
environments regardless of branch. Deploys are serialized per environment, so
different environments can deploy in parallel but not over themselves.

### Required secrets (per GitHub Environment)

Create three environments under **Settings → Environments**: `development`,
`staging`, `production`. Add the following secrets to **each** environment so a
deploy targets the right EC2 instance and queues (you can also add protection
rules, e.g. required reviewers on `production`):

| Secret | Purpose |
|---|---|
| `AWS_REGION` | AWS region of the instance/bucket (used by the AWS CLI in the deploy job) |
| `AWS_DEPLOY_ROLE_ARN` | IAM role the deploy job assumes via OIDC (stack output `GitHubDeployRoleArn`) |
| `INSTANCE_ID` | Target EC2 instance id (stack output `InstanceId`) the SSM command targets |
| `DEPLOY_BUCKET` | S3 artifacts bucket name (stack output `DeployArtifactsBucket`) |
| `SQS_PUB_QUEUE_URL` | Publisher queue URL written to the instance `app.env` |
| `SQS_SUB_QUEUE_URL` | Listener queue URL written to the instance `app.env` |
| `AWS_ACCESS_KEY_ID` | AWS access key the service uses for SQS; written to the instance `app.env` |
| `AWS_SECRET_ACCESS_KEY` | AWS secret key paired with the access key; written to the instance `app.env` |
| `AWS_SESSION_TOKEN` | *(optional)* session token for temporary credentials; only written to `app.env` when set |

The resolved environment name is also written to `app.env` as `APP_ENVIRONMENT`
for visibility on the instance. (There are **no** SSH-related secrets — deploys
go over SSM, not SSH.)

`FS_MONITOR_DIR` is also written to `app.env`: it defaults to
`/home/ec2-user/fileshare` and can be overridden per environment with a GitHub
environment **variable** (not secret) of the same name. Without it the fs
monitor and listing-cache warmer threads skip starting.

### Deploy transport: AWS SSM (no public SSH)

The deploy job never uses SSH. Its security group allows `tcp/22` only from the
internal/corporate subnets (`10.199.240.0/20`, `10.197.240.0/20`,
`10.195.240.0/20`, `10.193.240.0/20`) for interactive access — CI/CD reaches the
instance through Systems Manager over the instance's **outbound** connection,
which sidesteps having to allowlist GitHub's thousands of rotating runner IPs in
a firewall:

1. Authenticates to AWS via **OIDC** (`AWS_DEPLOY_ROLE_ARN`, no long-lived keys).
2. Uploads `app.tar.gz` (`src/`+`deploy/`) and `app.env` to
   `s3://$DEPLOY_BUCKET/deploys/<sha>-<run-id>/` (encrypted; secrets stay out of
   the SSM command body and CloudTrail).
3. Runs `aws ssm send-command` (`AWS-RunShellScript`) against `INSTANCE_ID`; the
   instance pulls the artifacts with its instance role and runs
   `deploy/setup_remote.sh` as `ec2-user`.
4. Polls the command, prints stdout/stderr, fails the job on a non-`Success`
   status, and removes the uploaded artifacts in an `if: always()` step.

The CDK stack provisions this as code:
- The instance role gets the AWS-managed `AmazonSSMManagedInstanceCore` policy so
  the SSM agent (preinstalled on Amazon Linux 2023) can register, plus read
  access to the artifacts bucket.
- The GitHub OIDC provider is **imported** by default (its ARN derives from the
  account id; override with `GITHUB_OIDC_PROVIDER_ARN`, or set
  `CREATE_GITHUB_OIDC_PROVIDER=true` for an account without one).
- `GitHubDeployRole` is trusted by `repo:<owner>/<repo>:*` (override with the
  `GITHUB_REPOSITORY` env var) and granted least-privilege `ssm:SendCommand`
  (scoped to this instance + the `AWS-RunShellScript` document), the read-only
  command-status calls, and put/delete on the artifacts bucket.

After `cdk deploy`, copy the `GitHubDeployRoleArn`, `InstanceId` and
`DeployArtifactsBucket` outputs into the `AWS_DEPLOY_ROLE_ARN`, `INSTANCE_ID` and
`DEPLOY_BUCKET` secrets respectively.

> **Outbound reachability:** SSM requires the instance to reach the SSM/S3
> endpoints — via a NAT/Internet Gateway route or VPC interface endpoints for
> `ssm`, `ssmmessages`, `ec2messages` (and an S3 gateway endpoint). No public IP
> or inbound access is needed.

> **AWS credentials:** the SQS clients read explicit credentials from the
> `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` (and optional `AWS_SESSION_TOKEN`)
> environment variables rather than the default provider chain. In CI/CD these
> come from the per-environment GitHub secrets and are written into the
> instance's `app.env` (which is `chmod 600` and travels through the encrypted
> S3 bucket, not the SSM command body/CloudTrail). The **deploy job itself**
> still authenticates to AWS via OIDC (`AWS_DEPLOY_ROLE_ARN`) — those runtime
> keys are only for the service on the instance.
>
> The CDK stack also provisions the EC2 **instance IAM role** with
> least-privilege SQS permissions scoped to the `SQS_PUB_QUEUE_ARN` (send) and
> `SQS_SUB_QUEUE_ARN` (receive/delete) queues — see `backup_service_stack.py`.
> Each grant is added only when its env var is set at `cdk deploy` time, so
> infra-only deploys can omit them.

### Operating the service on the instance

```bash
sudo systemctl status backup-service     # current state
sudo journalctl -u backup-service -f     # live logs
sudo systemctl restart backup-service    # manual restart
```

## SQS Messaging Components

This service interacts with AWS SQS queues to publish and consume messages. It
includes a Pydantic message schema (`models.py`), publisher and listener
clients, a message dispatcher (`sqs_message_processor.py`), and a `watchdog`
filesystem monitor (`fs.py`) that emits a message on every change under the
watched directory.

### `sqs_publisher.py`

This module provides the `SQSMessagePublisher` class, a utility for sending messages to an AWS SQS queue.

**Key Features:**
*   **Initialization**: Configured with an SQS queue URL, which can be provided during instantiation or sourced from the `SQS_PUB_QUEUE_URL` environment variable. The underlying boto3 client is created with explicit credentials read from `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`.
*   **Message Publishing**: The `publish_message` method allows sending a message body (string) along with optional message attributes to the configured SQS queue.

**Usage Example (within `main.py` or other scripts):**
```python
import os
from src.sqs_publisher import SQSMessagePublisher
from src.models import Command, SQSMessage

# Ensure SQS_PUB_QUEUE_URL and AWS_REGION are set as environment variables
publisher = SQSMessagePublisher(
    queue_url=os.environ.get('SQS_PUB_QUEUE_URL'),
    region_name=os.environ.get('AWS_REGION'),
)
message = SQSMessage(
    source="backup-service",
    action="backup",
    command=Command(attributes={"resource_id": "video_123"}),
)
publisher.publish_message(
    message_body=message.model_dump_json(),
    message_attributes={
        'MessageType': {
            'DataType': 'String',
            'StringValue': 'BackupRequest'
        }
    }
)
```

### `sqs_listener.py`

This module provides the `SQSMessageListener` class, a utility for continuously listening for and processing messages from an AWS SQS queue.

**Key Features:**
*   **Initialization**: Configured with an SQS queue URL and AWS region, which can be provided during instantiation or sourced from `SQS_SUB_QUEUE_URL` and `AWS_REGION` environment variables. The underlying boto3 client is created with explicit credentials read from `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`.
*   **Message Listening**: The `listen_for_messages` method polls the SQS queue for new messages.
*   **Message Processing**: The `process_message` method is a placeholder designed to be overridden by subclasses for custom message handling logic.
*   **Message Deletion**: After successful processing, messages are deleted from the queue using `delete_message`.
*   **Continuous Listening**: The `start_listening` method provides a loop to continuously poll for messages, process them, and handle errors.

**Usage Example (within `main.py` or other scripts):**
```python
from sqs_listener import SQSMessageListener
import os
import json

class MyMessageProcessor(SQSMessageListener):
    def process_message(self, message):
        print(f"Received and processing message: {message.get('Body')}")
        # Add your custom logic here, e.g., parse JSON, perform actions
        try:
            message_body = json.loads(message.get('Body'))
            print(f"Action: {message_body.get('action')}")
        except json.JSONDecodeError:
            print("Message body is not valid JSON.")

# Ensure SQS_QUEUE_URL and AWS_REGION are set as environment variables
listener = MyMessageProcessor(
    queue_url=os.environ.get('SQS_SUB_QUEUE_URL'),
    region_name=os.environ.get('AWS_REGION')
)
# To start continuous listening (blocking call for the current thread)
# listener.start_listening()
```

### `models.py` — message schema

All SQS message bodies are modelled with [Pydantic](https://docs.pydantic.dev/)
so producers and consumers share one validated schema:

```python
class Command(BaseModel):
    attributes: dict

class SQSMessage(BaseModel):
    source: str                 # who emitted the message (e.g. "backup-service")
    action: str                 # event kind (e.g. "fs-event", "welcome-message")
    timestamp: datetime         # defaults to the current UTC time when omitted
    command: Command            # instruction payload for the consumer
```

Bodies are serialized with `SQSMessage(...).model_dump_json()` and can be
parsed back with `SQSMessage.model_validate_json(...)`. `timestamp` serializes
to ISO-8601.

### `fs.py` — filesystem monitor

Uses [`watchdog`](https://pypi.org/project/watchdog/) to watch a directory,
publish an SQS notification for each change, and keep a SQLite index of every
file's metadata in sync with the filesystem.

*   **`FileMonitorHandler`**: a `watchdog` event handler. On init it runs
    `sync_fs` once to (re)build the index for `FS_MONITOR_DIR`. Its
    `on_created` / `on_modified` / `on_deleted` / `on_moved` callbacks each
    build a human-readable message and call `post_notification`, and — for
    file (non-directory) events — keep the SQLite `files` table in sync:
    `on_created`/`on_modified` upsert the file's stats, `on_deleted` removes
    its row, and `on_moved` removes the old path's row and upserts the new
    one under its new path. Directory events only trigger a notification. A
    file that disappears between the watchdog event and the stat call is
    logged and skipped rather than crashing the handler.
*   **`sync_fs(root, db_path=None)`**: recursively lists every file under
    `root` and upserts its `path`, `size`, `created`, `modified` and
    `accessed` stats into the SQLite database, creating the database file,
    its schema, and any missing parent directories if they don't already
    exist. After a completed walk it also **purges stale rows** — indexed
    paths under `root` the walk no longer found — so files deleted while the
    service wasn't watching (watchdog only covers live deletions) don't
    linger in the index. A failed walk never purges. Progress is committed
    every `SYNC_COMMIT_BATCH_FILES` files (env var, default 500) — a
    multi-hour walk as one transaction rolled everything back on every
    restart *and* held an exclusive lock that made every concurrent read
    fail with "database is locked". The database runs in **WAL mode** (set
    idempotently by `get_db_connection`) so readers and the walk's writer
    never block each other.
*   **`get_db_connection(db_path=None)`**: opens (creating if needed) the
    SQLite database at `db_path`, or the `FS_DB_PATH` environment variable, or
    `backup_service.db` by default, and ensures the `files` table exists.
*   **`post_notification(msg)`**: wraps `msg` in an `SQSMessage` with
    `action="fs-event"` and publishes it. The publisher is created lazily on
    first use (`get_publisher()`), so importing the module has no side effects.
*   **`ls(path)`**: returns a JSON array of every path found recursively under
    `path` (used by the message dispatcher). Listings are cached: a cached
    result is served immediately, and once it is older than
    `LS_CACHE_TTL_SECONDS` (default 300) a background thread re-walks the
    directory — so the SQS listener never blocks on a slow FUSE walk after the
    first request. File events from `FileMonitorHandler` mark the cache stale,
    and a warmer thread pre-walks `FS_MONITOR_DIR` at startup.
*   **`list_folders(root, db_path=None)`**: returns a JSON array of every
    folder under `root` whose subtree contains at least one video file, as
    sorted paths **relative to `root`** (e.g. `"2023/Fowler"`; `""` is the
    root itself). Ancestor folders are included so a parent is selectable
    even when its videos all sit in deeper subfolders. Served entirely from
    the SQLite index — no mount walk, and the reply stays small enough for a
    single SQS message even for the whole archive.
*   **`ls_folder(folder, db_path=None)`**: returns a JSON array of
    `{"path", "size", "modified"}` objects for every video file in
    `folder`'s subtree, sorted by path — again served from the SQLite index,
    so consumers get file metadata without a per-file `file_size` round
    trip. Capped at `LS_FOLDER_MAX_RESULTS` entries (env var, default 2000):
    past that it returns `{"error": ...}` asking for a narrower folder
    rather than risking an oversized SQS reply.

    Together these two commands are the **browse-by-folder** path for the
    UI: fetch the folder list once (small), then fetch one folder's videos
    on demand (small) — instead of one giant recursive `ls` of the archive
    root, whose reply exceeded the SQS size limit in production.

The directory to watch is read from the `FS_MONITOR_DIR` environment
variable. The SQLite index path is read from `FS_DB_PATH` (defaults to
`backup_service.db` in the working directory).

### `sqs_message_processor.py` — message dispatch

`process_message(msg)` inspects a received message and dispatches it to the
right handler. The result is published back to the queue by the listener;
anything unrecognized returns `None`.

`action == "fs"` messages dispatch on `command.attributes.command`:

| Command | Attributes | Handler | Reply |
|---|---|---|---|
| `ls` | `path` | `fs.ls(path)` | JSON array of every path under `path`, recursively (cached; can exceed the SQS reply size for large subtrees — prefer the folder commands below) |
| `folders` | `path` (the archive root), optional `depth` | `fs.list_folders(path)` | JSON array of folders containing videos, relative to `path`, capped at `depth` levels (default `FOLDERS_MAX_DEPTH`, 2 — the full archive's flat folder list exceeded SQS's 1 MB limit in production; deeper videos are reported under their depth-level ancestor) |
| `ls_folder` | `path` (one folder) | `fs.ls_folder(path)` | JSON array of `{"path", "size", "modified"}` for the folder's subtree, or `{"error": ...}` when it exceeds `LS_FOLDER_MAX_RESULTS` |

All three ride the api-service's generic `POST /fs/ls` endpoint (it forwards
the command attributes verbatim), e.g.
`{"attributes": {"command": "folders", "path": "/home/ec2-user/fileshare"}}`.

`action == "backup"` starts a backup via `backup.start_backup()`, and
`action == "file_size"` returns `fs.file_size(command.attributes.path)`.

### `main.py` — threaded orchestration

`main.py` runs the publisher, listener and filesystem monitor concurrently with
Python's `threading` module:

*   **`run_publisher()`**: sends one startup message via the shared
    **`post_message(msg)`** helper, which builds an `SQSMessage` and publishes it
    (skipping with a warning if `SQS_PUB_QUEUE_URL` / `AWS_REGION` are unset).
*   **`SQSMessageProcessor`** (extends `SQSMessageListener`): its
    `process_message` parses the JSON body, dispatches it through
    `sqs_message_processor.process_message`, and re-publishes the result with
    `post_message`.
*   **`run_listener()`**: starts the `SQSMessageProcessor` polling loop
    (skips if `SQS_SUB_QUEUE_URL` / `AWS_REGION` are unset).
*   **`run_fs_monitor()`**: starts a `watchdog` `Observer` with
    `FileMonitorHandler` on `FS_MONITOR_DIR`.
*   **Main block**: starts the publisher thread plus the listener and fs-monitor
    daemon threads, then blocks until `Ctrl+C`.

**To Run `main.py`:**

Ensure the following environment variables are set:
```bash
export SQS_PUB_QUEUE_URL="YOUR_PUBLISHER_SQS_QUEUE_URL"
export SQS_SUB_QUEUE_URL="YOUR_LISTENER_SQS_QUEUE_URL"
export AWS_REGION="YOUR_AWS_REGION"
export AWS_ACCESS_KEY_ID="YOUR_AWS_ACCESS_KEY_ID"
export AWS_SECRET_ACCESS_KEY="YOUR_AWS_SECRET_ACCESS_KEY"
export FS_MONITOR_DIR="/home/ec2-user/fileshare"   # directory the fs monitor watches
# export FS_DB_PATH="/path/to/backup_service.db"     # optional; defaults to backup_service.db in the cwd
# export AWS_SESSION_TOKEN="YOUR_AWS_SESSION_TOKEN"  # only for temporary credentials
```
Then execute:
```bash
python -m src.main
```
The publisher thread sends one message and exits; the listener thread
continuously polls for messages; the fs-monitor thread publishes a message on
every change under `FS_MONITOR_DIR`. Press `Ctrl+C` to stop and exit.