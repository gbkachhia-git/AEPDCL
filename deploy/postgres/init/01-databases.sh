#!/bin/bash
# Runs once on first start of the postgres container (docker-entrypoint-initdb.d).
# Creates the two INDEPENDENT application databases and a read-only role used ONLY for
# AI-generated SQL (Text-to-SQL). PostGIS / TimescaleDB are enabled when the image provides them
# (timescale/timescaledb-ha:pg16 does); failure to enable them is non-fatal — the apps degrade gracefully.
# (no `set -u`: when the host file is not executable the entrypoint SOURCES this script, and strict mode would leak into it)

PSQL="psql -v ON_ERROR_STOP=0 --username ${POSTGRES_USER:-postgres}"

for DB in "${MAIN_DB_NAME:-discom_main}" "${SIM_DB_NAME:-discom_sim}"; do
  echo "[init] creating database ${DB}"
  $PSQL -d postgres -c "CREATE DATABASE \"${DB}\"" || true
  for EXT in postgis timescaledb pg_trgm; do
    $PSQL -d "${DB}" -c "CREATE EXTENSION IF NOT EXISTS ${EXT}" \
      || echo "[init] extension ${EXT} unavailable in ${DB} (non-fatal)"
  done
done

# Read-only role for the Text-to-SQL executor (main database only).
RO_USER="${MAIN_DB_RO_USER:-discom_ro}"
RO_PASS="${MAIN_DB_RO_PASSWORD:-discom_ro_change_me}"
MAIN="${MAIN_DB_NAME:-discom_main}"
$PSQL -d postgres -c "DO \$\$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='${RO_USER}') THEN CREATE ROLE ${RO_USER} LOGIN PASSWORD '${RO_PASS}'; END IF; END \$\$;"
$PSQL -d postgres -c "GRANT CONNECT ON DATABASE \"${MAIN}\" TO ${RO_USER}"
$PSQL -d "${MAIN}" -c "GRANT USAGE ON SCHEMA public TO ${RO_USER}"
# NOTE: no ALTER DEFAULT PRIVILEGES on purpose — the read-only role may read ONLY the Text-to-SQL allow-list.
# The main backend (app/modules/ai/nlq/executor.py::ensure_ro_role) creates/refreshes the role and grants SELECT on exactly
# those tables at every startup (after Alembic has created them).
$PSQL -d postgres -c "ALTER ROLE ${RO_USER} SET default_transaction_read_only = on"
$PSQL -d postgres -c "ALTER ROLE ${RO_USER} SET statement_timeout = '15s'"
echo "[init] done"
