#!/bin/sh
# Apply idempotent migrations on first container start (base schema is 01_schema.sql).
set -e
for f in /migrations/*.sql; do
  echo "applying $f"
  psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f "$f"
done
