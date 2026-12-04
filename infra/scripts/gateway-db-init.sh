#!/bin/sh
# One-shot, idempotent: creates the `openwa` role + database on the Postgres server for the WhatsApp gateway.
#  * Local stack: runs before wa-gateway starts (compose service gateway-db-init). Safe to run on every `up`.
#  * Azure (docker-compose.azure.yml): run ONCE by hand with the server admin login, see docs/DEPLOY_AZURE.md:
#        docker compose -f docker-compose.azure.yml --profile init run --rm gateway-db-init
#    When CF_DB_PASSWORD is set it also creates the application role/database `connectflow` (not needed locally: POSTGRES_USER already is it).
set -eu
: "${PGPASSWORD:?}" "${OPENWA_DB_PASSWORD:?}"
CF_DB_PASSWORD="${CF_DB_PASSWORD:-}"
psql -h "${PGHOST:-postgres}" -U "${PGUSER:-connectflow}" -d postgres -v ON_ERROR_STOP=1 -v pw="$OPENWA_DB_PASSWORD" -v cfpw="$CF_DB_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE openwa LOGIN PASSWORD %L', :'pw') WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'openwa') \gexec
SELECT format('ALTER ROLE openwa PASSWORD %L', :'pw') \gexec
-- managed Postgres (Azure): the admin is not a superuser, so it must be a member of the role to be allowed to make it a database owner
SELECT format('GRANT openwa TO %I', current_user) \gexec
SELECT 'CREATE DATABASE openwa OWNER openwa' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'openwa') \gexec
-- optional: the application role + database (only when CF_DB_PASSWORD is given)
SELECT format('CREATE ROLE connectflow LOGIN PASSWORD %L', :'cfpw') WHERE :'cfpw' <> '' AND NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'connectflow') \gexec
SELECT format('ALTER ROLE connectflow PASSWORD %L', :'cfpw') WHERE :'cfpw' <> '' \gexec
SELECT format('GRANT connectflow TO %I', current_user) WHERE :'cfpw' <> '' \gexec
SELECT 'CREATE DATABASE connectflow OWNER connectflow' WHERE :'cfpw' <> '' AND NOT EXISTS (SELECT FROM pg_database WHERE datname = 'connectflow') \gexec
SQL
echo "gateway database ready"
