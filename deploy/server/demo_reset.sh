#!/bin/bash
# Rebuilds the demo from nothing: its database, its made-up company and its resume files.
set -euo pipefail
. "$(dirname "$0")/common.sh"
load_settings

# The demo's database user cannot even connect to the real database.
sql -d postgres <<SQL
SELECT 'CREATE ROLE hireflow_demo LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hireflow_demo') \gexec
ALTER ROLE hireflow_demo PASSWORD '$DEMO_DB_PASSWORD';
REVOKE CONNECT ON DATABASE hireflow FROM PUBLIC;
DROP DATABASE IF EXISTS hireflow_demo WITH (FORCE);
CREATE DATABASE hireflow_demo OWNER hireflow_demo;
REVOKE CONNECT ON DATABASE hireflow_demo FROM PUBLIC;
SQL

# A fresh container also starts with no old resume files.
dc up -d --force-recreate demo-backend
dc exec -T demo-backend alembic upgrade head
dc exec -T demo-backend python -m app.modules.demo.seed
