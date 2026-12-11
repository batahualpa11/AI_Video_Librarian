#!/usr/bin/env bash
#
# Idempotent remote setup script executed on the EC2 instance by the
# GitHub Actions deploy job. Creates/updates the virtualenv, installs runtime
# dependencies, installs the systemd unit and (re)starts the service.
#
# Assumes the application files have already been copied to $APP_DIR by scp.
set -euo pipefail

APP_DIR="${APP_DIR:-/home/ec2-user/backup-service}"
VENV_DIR="$APP_DIR/venv"
SERVICE_NAME="backup-service"
UNIT_SRC="$APP_DIR/deploy/${SERVICE_NAME}.service"
UNIT_DEST="/etc/systemd/system/${SERVICE_NAME}.service"

cd "$APP_DIR"

echo "==> Ensuring Python virtualenv exists at $VENV_DIR"
if [ ! -d "$VENV_DIR" ]; then
  python3 -m venv "$VENV_DIR"
fi

echo "==> Installing runtime dependencies"
"$VENV_DIR/bin/python" -m pip install --upgrade pip
"$VENV_DIR/bin/pip" install --requirement "$APP_DIR/deploy/requirements.txt"

# nginx + ffmpeg are also provisioned in backup_service_stack.py's CDK userdata,
# for instances that don't exist yet (userdata only runs on first boot, so an
# already-running instance never picks up userdata changes). Repeating the
# setup here -- idempotently -- is what actually gets it onto THIS instance
# without waiting for a replacement.
echo "==> Ensuring nginx is installed and configured for media/thumbnail serving"
if ! command -v nginx >/dev/null 2>&1; then
  sudo dnf install -y nginx
fi
sudo tee /etc/nginx/conf.d/archive.conf > /dev/null <<'NGINX'
server {
    listen 80 default_server;
    server_name _;

    # The UI builds media URLs by appending the archive's ABSOLUTE path
    # (as returned by fs/ls) to its media base URL, so the location prefix
    # must include the fileshare root -- a bare "location /media/" made the
    # alias double the prefix (/home/ec2-user/fileshare/home/ec2-user/...)
    # and every media request 404'd.
    location /media/home/ec2-user/fileshare/ {
        alias /home/ec2-user/fileshare/;
    }

    location /thumbnails/ {
        alias /home/ec2-user/backup-service/thumbnails/;
    }
}
NGINX
# Runs as ec2-user (not the default nginx user) so it can read files owned by
# ec2-user under both directories without loosening their permissions. Only
# matches the very first run -- after that the line no longer reads
# "user nginx;", so repeat runs are a no-op.
sudo sed -i 's/^user nginx;/user ec2-user;/' /etc/nginx/nginx.conf
# AL2023's nginx package embeds its own default site directly in nginx.conf
# (server_name "_", listening on both 0.0.0.0:80 AND [::]:80) rather than as
# a separate conf.d file. It collides with archive.conf's server_name "_" and,
# since archive.conf only listens on IPv4, IPv6 requests on port 80 go to the
# stock site with no ambiguity at all (confirmed in production: curl over
# IPv6 loopback got the "Welcome to nginx" page). Removing it is a no-op if
# it's already gone (e.g. a second run of this script).
sudo sed -i '/^    server {$/,/^    }$/d' /etc/nginx/nginx.conf
sudo systemctl enable nginx
sudo systemctl restart nginx

echo "==> Ensuring ffmpeg is installed (thumbnail generation, src/fs.py)"
if [ ! -x /usr/local/bin/ffmpeg ]; then
  wget https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz -O /tmp/ffmpeg.tar.xz
  mkdir -p /tmp/ffmpeg-extract
  tar xf /tmp/ffmpeg.tar.xz -C /tmp/ffmpeg-extract --strip-components=1
  sudo cp /tmp/ffmpeg-extract/ffmpeg /usr/local/bin/ffmpeg
  sudo chmod +x /usr/local/bin/ffmpeg
  rm -rf /tmp/ffmpeg.tar.xz /tmp/ffmpeg-extract
fi

# Opt-in S3 superset archive sync (see README "S3 superset archive"). The
# cron jobs are installed only when the operator has created s3_sync.env on
# this instance; without it this section removes any previous install and the
# feature stays fully dormant -- deploys alone never enable it.
echo "==> S3 archive sync (opt-in)"
chmod +x "$APP_DIR/deploy/s3-sync.sh"
S3_SYNC_CONFIG="$APP_DIR/s3_sync.env"
if [ -f "$S3_SYNC_CONFIG" ]; then
  # shellcheck source=/dev/null
  source "$S3_SYNC_CONFIG"
  # Comma-separated subset of hourly,reconcile,dropbox to install as cron
  # jobs. Defaults to hourly ONLY: reconcile has no --max-age filter and
  # dropbox pulls in Dropbox's whole archive, so either would attempt a full
  # historical backfill the first time it ran. That's a deliberate, separate
  # decision (see the README's "S3 superset archive" section) -- enabling
  # the feature must never silently kick off a multi-day transfer.
  S3_SYNC_JOBS="${S3_SYNC_JOBS:-hourly}"

  # Ensure the S3 remote exists in the rclone config. env_auth: rclone uses
  # the instance role's credentials -- nothing stored on disk.
  RCLONE_CONF=/home/ec2-user/.config/rclone/rclone.conf
  if ! grep -q '^\[nyp_s3\]$' "$RCLONE_CONF" 2>/dev/null; then
    mkdir -p "$(dirname "$RCLONE_CONF")"
    cat >> "$RCLONE_CONF" <<'RCLONE'

[nyp_s3]
type = s3
provider = AWS
env_auth = true
region = us-east-1
RCLONE
  fi

  {
    echo "# Installed by deploy/setup_remote.sh (regenerated every deploy; do not edit)."
    echo "# S3 superset archive sync -- all modes share one lock, nothing ever deletes."
    echo "# Active jobs (from S3_SYNC_JOBS in s3_sync.env): $S3_SYNC_JOBS"
    IFS=',' read -ra S3_JOBS_ARR <<< "$S3_SYNC_JOBS"
    for job in "${S3_JOBS_ARR[@]}"; do
      job="$(echo "$job" | xargs)"   # trim whitespace
      case "$job" in
        hourly)    echo "0 * * * * ec2-user $APP_DIR/deploy/s3-sync.sh hourly" ;;
        reconcile) echo "0 1 * * * ec2-user $APP_DIR/deploy/s3-sync.sh reconcile" ;;
        dropbox)   echo "0 8 * * * ec2-user $APP_DIR/deploy/s3-sync.sh dropbox" ;;
        "") ;;
        *) echo "# unrecognized S3_SYNC_JOBS entry ignored: $job" ;;
      esac
    done
  } | sudo tee /etc/cron.d/backup-service-s3 > /dev/null
  echo "S3 sync ENABLED ($S3_SYNC_CONFIG present); jobs installed: $S3_SYNC_JOBS"
else
  sudo rm -f /etc/cron.d/backup-service-s3
  echo "S3 sync not enabled ($S3_SYNC_CONFIG absent); no cron jobs installed."
fi

echo "==> Installing/refreshing systemd unit"
sudo cp "$UNIT_SRC" "$UNIT_DEST"
sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE_NAME"

echo "==> Restarting service"
sudo systemctl restart "$SERVICE_NAME"

echo "==> Service status"
sudo systemctl --no-pager --full status "$SERVICE_NAME" || true

echo "==> Deploy complete"
