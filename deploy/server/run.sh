#!/bin/bash
# Starts or updates HireFlow on the server. Usage: run.sh <bucket> <public URL>
set -euo pipefail
. "$(dirname "$0")/common.sh"
bucket=$1
url=$2

python3 "$root/app/deploy/server/write_env.py"

# The database password is made here and never leaves the server.
[ -s "$root/db_password" ] || (umask 077; openssl rand -hex 24 > "$root/db_password")
[ -s "$root/demo_db_password" ] || (umask 077; openssl rand -hex 24 > "$root/demo_db_password")
[ -s "$root/demo_jwt" ] || (umask 077; openssl rand -hex 32 > "$root/demo_jwt")
# The demo gets its own signing key and only the token it needs to reach the agent.
(umask 077; {
  echo "JWT_SECRET_KEY=$(cat "$root/demo_jwt")"
  grep '^AGENT_SERVICE_TOKEN=' "$root/app.env"
} > "$root/demo.env")
google_file=""
[ -f "$root/secrets/google.json" ] && google_file=/run/hireflow/google.json
(umask 077; cat > "$root/compose.env" <<SETTINGS
BUCKET=$bucket
PUBLIC_URL=$url
GOOGLE_FILE=$google_file
DB_PASSWORD=$(cat "$root/db_password")
DEMO_DB_PASSWORD=$(cat "$root/demo_db_password")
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
bash "$root/app/deploy/server/demo_reset.sh"
dc run --rm -T backend alembic upgrade head
dc up -d --remove-orphans --wait
dc restart proxy
docker image prune -f > /dev/null

install -m 0644 "$root"/app/deploy/server/*.service "$root"/app/deploy/server/*.timer \
  /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now hireflow-backup.timer hireflow-demo-reset.timer
# Through the proxy, on this server. The first certificate can take a minute.
host=${url#*://}
curl -fsS --retry 30 --retry-delay 4 --retry-all-errors --resolve "$host:443:127.0.0.1" "$url/health"
