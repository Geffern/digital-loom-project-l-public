#!/bin/sh
set -eu

# The image runs this only on a fresh volume, as the PostgreSQL administrator.
# psql quotes the password as a SQL literal, including any special characters.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --set=app_password="$PROJECT_L_DB_PASSWORD" <<'SQL'
CREATE ROLE project_l LOGIN PASSWORD :'app_password';
CREATE DATABASE project_l OWNER project_l;
CREATE DATABASE project_l_test OWNER project_l;
SQL
