#!/bin/sh
# Read-only login for the MCP server (runs once, after the schema and seed).
# The database enforces read-only access, whatever SQL the model writes:
#   - SELECT on schema bank only; nothing on public, no CREATE anywhere, no temp tables
#   - every transaction read-only by default, 15 s statement timeout, at most 10 connections
#     (a session could turn read-only off, but the role has no write privileges anyway)
set -eu
: "${MCP_READER_PASSWORD:?MCP_READER_PASSWORD not set}"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v pw="$MCP_READER_PASSWORD" -v db="$POSTGRES_DB" <<'SQL'
CREATE ROLE mcp_reader LOGIN PASSWORD :'pw' CONNECTION LIMIT 10;
REVOKE ALL ON DATABASE :"db" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db" TO mcp_reader;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE TEMPORARY ON DATABASE :"db" FROM PUBLIC;
GRANT USAGE ON SCHEMA bank TO mcp_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA bank TO mcp_reader;
ALTER ROLE mcp_reader SET default_transaction_read_only = on;
ALTER ROLE mcp_reader SET statement_timeout = '15s';
ALTER ROLE mcp_reader SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE mcp_reader SET search_path = bank;
SQL
echo "mcp_reader created (read-only on schema bank)"
