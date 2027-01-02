# Shared by the server scripts. Sourced, not run.
export AWS_REGION="${AWS_REGION:-ap-south-1}" AWS_DEFAULT_REGION="${AWS_REGION:-ap-south-1}"
root=/opt/hireflow
compose_file="$root/app/deploy/server/docker-compose.yml"

# Settings saved by run.sh: BUCKET, PUBLIC_URL, GOOGLE_FILE and DB_PASSWORD.
load_settings() {
  set -a
  . "$root/compose.env"
  set +a
}

dc() { docker compose -f "$compose_file" "$@"; }

sql() { dc exec -T db psql -X -q -v ON_ERROR_STOP=1 -U hireflow "$@"; }

# "table rows" for every table in one database.
row_counts() {
  sql -d "$1" -At -F ' ' -c "
    SELECT table_name,
           (xpath('/row/c/text()',
                  query_to_xml(format('SELECT count(*) AS c FROM %I', table_name),
                               false, true, '')))[1]::text
    FROM information_schema.tables
    WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
    ORDER BY table_name"
}
