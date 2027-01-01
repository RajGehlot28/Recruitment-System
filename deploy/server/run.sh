#!/bin/bash
# Starts or updates HireFlow on the server. Usage: run.sh <bucket> <public URL>
set -euo pipefail
. "$(dirname "$0")/common.sh"
bucket=$1
url=$2

python3 "$root/app/deploy/server/write_env.py"

# The database password is made here and never leaves the server.
[ -s "$root/db_password" ] || (umask 077; openssl rand -hex 24 > "$root/db_password")
google_file=""
[ -f "$root/secrets/google.json" ] && google_file=/run/hireflow/google.json
(umask 077; cat > "$root/compose.env" <<SETTINGS
BUCKET=$bucket
PUBLIC_URL=$url
GOOGLE_FILE=$google_file
DB_PASSWORD=$(cat "$root/db_password")
SETTINGS
)
load_settings

dc up -d --wait db

# Load the old data once, into an empty database, before the application first starts.
tables=$(sql -d hireflow -Atc "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
dump="s3://$bucket/migration/hireflow_db.sql"
if [ "$tables" = 0 ] && aws s3 ls "$dump" > /dev/null; then
  aws s3 cp "$dump" - | sql -d hireflow --single-transaction > /dev/null
  echo "Loaded the old database:"
  row_counts hireflow
fi

dc build
dc run --rm -T backend alembic upgrade head
dc up -d --remove-orphans --wait
dc restart proxy
docker image prune -f > /dev/null

install -m 0644 "$root/app/deploy/server/hireflow-backup.service" \
  "$root/app/deploy/server/hireflow-backup.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now hireflow-backup.timer
# Through the proxy, on this server. The first certificate can take a minute.
host=${url#*://}
curl -fsS --retry 30 --retry-delay 4 --retry-all-errors --resolve "$host:443:127.0.0.1" "$url/health"
