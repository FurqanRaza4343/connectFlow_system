#!/usr/bin/env bash
# ConnectFlow backup for the Azure layout (docker-compose.azure.yml): Postgres lives on Azure, the rest on the VM.
# Usage (on the VM):  cd infra && ./scripts/backup-azure.sh
# Produces ../backups/<UTC-stamp>/ with: connectflow.dump + openwa.dump (pg_dump -Fc via a throw-away postgres:16 client container),
# gateway-volume.tar.gz (WhatsApp session keys), env.enc (AES-256, needs BACKUP_PASSPHRASE), SHA256SUMS. Keeps the newest 7 sets.
# Optional offsite copy: RCLONE_REMOTE=remote:path (rclone must be installed and configured; e.g. Azure Blob or Backblaze B2).
# Azure ALSO keeps its own automatic backups of the server (point-in-time restore, 7 days by default): this script is the second, independent copy.
set -euo pipefail
cd "$(dirname "$0")/.."
envget() { local v; v="$(grep -E "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2-)"; v="${v%\"}"; v="${v#\"}"; echo "${!1:-$v}"; }
for k in BACKUP_PASSPHRASE CF_DB_PASSWORD PG_HOST OPENWA_DB_PASSWORD RCLONE_REMOTE BACKUP_DIR; do export "$k=$(envget $k)"; done
: "${BACKUP_PASSPHRASE:?set BACKUP_PASSPHRASE in infra/.env}" "${CF_DB_PASSWORD:?}" "${PG_HOST:?}" "${OPENWA_DB_PASSWORD:?}"
DC="docker compose -f docker-compose.azure.yml"
ROOT="${BACKUP_DIR:-../backups}"
OUT="$ROOT/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$OUT"
log() { echo "[backup $(date -u +%H:%M:%S)] $*"; }

# libpq URLs (the passwords are letters+digits only, so no URL-encoding is needed); passed only as an argument to a local throw-away container
CF_URL="postgresql://connectflow:${CF_DB_PASSWORD}@${PG_HOST}:5432/connectflow"
pgdump() { docker run --rm -e PGSSLMODE=require postgres:16-alpine pg_dump -Fc "$1"; }

log "pg_dump connectflow";  pgdump "$CF_URL" > "$OUT/connectflow.dump"
log "pg_dump openwa";       pgdump "postgresql://openwa:${OPENWA_DB_PASSWORD}@${PG_HOST}:5432/openwa" > "$OUT/openwa.dump"

# gateway volume (WhatsApp session keys + auth DB): brief stop => consistent files
log "stopping wa-gateway briefly"
$DC stop wa-gateway >/dev/null
trap '$DC start wa-gateway >/dev/null || true' EXIT
VOL="$($DC config --format json 2>/dev/null | sed -n 's/.*"name": *"\([^"]*openwa-data\)".*/\1/p' | head -1)"
VOL="${VOL:-connectflow_openwa-data}"
log "archiving volume $VOL"
docker run --rm -v "$VOL":/data:ro -v "$(cd "$OUT" && pwd)":/out alpine tar czf /out/gateway-volume.tar.gz -C /data .
$DC start wa-gateway >/dev/null; trap - EXIT; log "wa-gateway restarted"

log "encrypting .env"
openssl enc -aes-256-cbc -pbkdf2 -salt -pass env:BACKUP_PASSPHRASE -in .env -out "$OUT/env.enc"
(cd "$OUT" && sha256sum connectflow.dump openwa.dump gateway-volume.tar.gz env.enc > SHA256SUMS)

# verify the dumps are readable (list the table of contents)
for f in connectflow openwa; do
  docker run --rm -i postgres:16-alpine pg_restore -l < "$OUT/$f.dump" >/dev/null && log "$f.dump readable" || { log "ERROR: $f.dump unreadable"; exit 1; }
done

# retention: newest 7 sets
ls -1d "$ROOT"/20* 2>/dev/null | sort -r | tail -n +8 | while read -r d; do log "removing old set $d"; rm -rf "$d"; done

if [ -n "${RCLONE_REMOTE:-}" ]; then
  log "offsite copy to $RCLONE_REMOTE"
  rclone copy "$OUT" "$RCLONE_REMOTE/$(basename "$OUT")" --quiet
fi
log "done: $OUT ($(du -sh "$OUT" | cut -f1))"
