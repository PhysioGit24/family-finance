#!/usr/bin/env bash
# Nightly encrypted backup with restic. Configure once in /etc/finance-backup.env:
#   RESTIC_REPOSITORY=...        (offsite, e.g. b2:bucket:finance or an SFTP host)
#   RESTIC_PASSWORD_FILE=/root/.finance-restic-pass
#   LOCAL_REPOSITORY=/mnt/usb/finance-restic   (optional second copy)
#   FD_NTFY_URL=https://ntfy.sh/<topic>        (optional: one phone message when a backup fails)
set -euo pipefail
set -a  # restic reads its password and storage keys from the environment
source "${BACKUP_ENV:-/etc/finance-backup.env}"
set +a

notify() {  # the address is private, so curl reads it from stdin, not from the command line
  [[ -z ${FD_NTFY_URL:-} ]] || printf 'url = "%s"\n' "$FD_NTFY_URL" |
    curl -fsS -m 20 -o /dev/null -d "The off-site backup failed. Check the server." -K - || true
}
trap '(($? == 0)) || notify' EXIT
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
MNT=${MNT:-/srv/finance}

mountpoint -q "$MNT" || { echo "Encrypted volume is locked; skipping backup."; exit 1; }
docker compose -f "$APP_DIR/docker-compose.yml" exec -T app python -m app.cli backup /data/backup/finance.db

failed=0  # one repository failing doesn't stop the next
for repo in "$RESTIC_REPOSITORY" ${LOCAL_REPOSITORY:-}; do
  RESTIC_REPOSITORY="$repo" restic backup --tag finance "$MNT/data/backup/finance.db" &&
    RESTIC_REPOSITORY="$repo" restic forget --tag finance --keep-daily 30 --keep-monthly 24 --prune ||
    failed=1
done
exit $failed
