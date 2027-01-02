#!/bin/bash
# Copies the database to the storage bucket.
set -euo pipefail
. "$(dirname "$0")/common.sh"
load_settings

name="backups/hireflow-$(date -u +%Y%m%dT%H%M%SZ).sql.gz"
dc exec -T db pg_dump -U hireflow --no-owner --no-privileges hireflow \
  | gzip | aws s3 cp - "s3://$BUCKET/$name"
echo "Saved $name"
