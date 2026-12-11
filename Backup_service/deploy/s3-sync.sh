#!/usr/bin/env bash
#
# S3 superset archive sync (opt-in add-on; see README "S3 superset archive").
#
# Copies archive content into the S3 archive bucket. Deliberately inert until
# the operator creates the config file below -- without it every invocation
# (cron or manual) exits 0 having done nothing, so shipping this script has no
# effect on a box where the feature hasn't been enabled.
#
# Modes:
#   hourly    - LucidLink -> S3, recently-modified files only (no tree walk)
#   reconcile - LucidLink -> S3, full compare (nightly catch-up)
#   dropbox   - Dropbox archive -> S3, gap-fill only (--ignore-existing, so it
#               can never overwrite a live LucidLink version already in S3)
#   seed      - LucidLink -> S3, initial full copy with progress (run manually
#               in tmux for the first ~25 TB; safe to interrupt and re-run)
#
# Which of hourly/reconcile/dropbox get installed as cron jobs is controlled
# by S3_SYNC_JOBS in the config file (setup_remote.sh reads it), NOT by this
# script -- deliberately, since reconcile (no --max-age) and dropbox (pulls
# in Dropbox's whole archive) would each attempt a full historical backfill
# the first time they ran. Default is "hourly" only: new/changed content
# starts flowing into S3 immediately, and the existing archive's backfill
# (reconcile, seed, or a manual chunked copy) stays a separate, deliberate
# decision made later by adding to S3_SYNC_JOBS or running a mode by hand.
# `seed` is never installed to cron either way -- it only ever runs manually.
#
# Every mode is `rclone copy`: nothing here ever deletes from S3 (and the
# instance role has no s3:DeleteObject either). All modes share one lock so
# runs never stack; `hourly` skips instead of queueing when something is
# already running.
set -euo pipefail

CONFIG="${S3_SYNC_CONFIG:-/home/ec2-user/backup-service/s3_sync.env}"
if [ ! -f "$CONFIG" ]; then
  echo "s3-sync: $CONFIG not found; S3 archive sync is not enabled. Nothing to do."
  exit 0
fi
# shellcheck source=/dev/null
source "$CONFIG"

# Required: ARCHIVE_BUCKET. Optional: BWLIMIT (rclone syntax, timetables OK),
# TRANSFERS, SRC_DIR, DEST_PREFIX.
: "${ARCHIVE_BUCKET:?ARCHIVE_BUCKET must be set in $CONFIG}"
SRC="${SRC_DIR:-/home/ec2-user/fileshare/}"
DEST="nyp_s3:${ARCHIVE_BUCKET}/${DEST_PREFIX:-archive}/"
BWLIMIT="${BWLIMIT:-40M}"
TRANSFERS="${TRANSFERS:-4}"

RCLONE=/usr/local/bin/rclone   # cron.d's default PATH does not include /usr/local/bin
LOCK=/home/ec2-user/backup-service/.s3-sync.lock
LOG_DIR=/home/ec2-user/backup-service/logs
mkdir -p "$LOG_DIR"

COMMON=(
  --exclude ".Trashes/**" --exclude ".DS_Store" --exclude "._*"
  --bwlimit "$BWLIMIT" --transfers "$TRANSFERS"
  --log-level INFO --log-file "$LOG_DIR/rclone_s3.log"
)

MODE="${1:?usage: s3-sync.sh hourly|reconcile|dropbox|seed}"
case "$MODE" in
  hourly)
    exec flock -n "$LOCK" "$RCLONE" copy "$SRC" "$DEST" \
      --max-age 2h --no-traverse "${COMMON[@]}"
    ;;
  reconcile)
    exec flock -w 3600 "$LOCK" "$RCLONE" copy "$SRC" "$DEST" --fast-list "${COMMON[@]}"
    ;;
  dropbox)
    # --fast-list: Dropbox supports recursive listing, so this replaces many
    # small one-call-per-folder requests with far fewer, larger ones -- a
    # real fix, not a tweak: a plain `rclone size` against nyp_dropbox hit
    # Dropbox's "too many requests" throttling from the per-folder listing
    # alone, before any transfer even started.
    exec flock -w 3600 "$LOCK" "$RCLONE" copy nyp_dropbox:nyp_video_backup "$DEST" \
      --ignore-existing --fast-list "${COMMON[@]}"
    ;;
  seed)
    exec flock "$LOCK" "$RCLONE" copy "$SRC" "$DEST" --progress --fast-list "${COMMON[@]}"
    ;;
  *)
    echo "s3-sync: unknown mode '$MODE' (expected hourly|reconcile|dropbox|seed)" >&2
    exit 1
    ;;
esac
