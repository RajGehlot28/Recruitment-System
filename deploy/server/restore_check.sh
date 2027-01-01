#!/bin/bash
# Proves the newest backup can be restored, by loading it into a throwaway database.
set -euo pipefail
. "$(dirname "$0")/common.sh"
load_settings

name=$(aws s3 ls "s3://$BUCKET/backups/" | awk '{print $4}' | sort | tail -n 1)
[ -n "$name" ] || { echo "No backup found" >&2; exit 1; }

drop() { sql -d postgres -c "DROP DATABASE IF EXISTS restore_check"; }
trap drop EXIT
drop
sql -d postgres -c "CREATE DATABASE restore_check"
aws s3 cp "s3://$BUCKET/backups/$name" - | gunzip | sql -d restore_check > /dev/null

echo "Backup $name, rows per table (restored | live):"
join <(row_counts restore_check | sort) <(row_counts hireflow | sort) | awk '{print $1, $2, "|", $3}'
