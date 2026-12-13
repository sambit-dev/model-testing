"""MCP server for the demo bank database (Streamable HTTP, bearer key).

Tools: list_tables, describe_table, run_query. Connects as the read-only role mcp_reader
(PGHOST/PGPORT/PGDATABASE/PGUSER/PGPASSWORD). Open WebUI registers it as the tool server
"Bank database" (local/deploy-bankdb.sh). Every query is logged with its duration and row count.
"""
import hmac
import json
import logging
import os
import time

import psycopg
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse

from .guard import QueryRejected, check_sql, check_table_name, clamp_rows, to_jsonable

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("bank-mcp")

API_KEY = os.environ.get("MCP_API_KEY", "")
SCHEMA = "bank"
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                            open_world_hint=False)

INSTRUCTIONS = """Read-only access to the demo bank's PostgreSQL database (schema "bank", fictional data).
Tables: branches, customers, accounts, transactions, cards, loans.
Before writing SQL, call list_tables and describe_table for the tables you need, so you use the
real column names and values. Then call run_query with ONE PostgreSQL SELECT (or WITH) statement.
Aggregate in SQL (COUNT, SUM, AVG, GROUP BY) instead of fetching many rows, and add ORDER BY and
LIMIT. transactions.amount is always positive: use direction ('Credit' or 'Debit') for money in or
out. Amounts are in the account currency (accounts.currency); loans are in AED. If a query fails,
read the error, fix the SQL and try again. Answer from the returned rows only."""

mcp = MCPServer(name="bank-database", title="Bank database", version="0.1.0", instructions=INSTRUCTIONS)


async def _connect() -> psycopg.AsyncConnection:
    conn = await psycopg.AsyncConnection.connect(connect_timeout=5, options="-c search_path=bank",
                                                 application_name="bank-mcp")
    await conn.set_read_only(True)          # every transaction BEGIN ... READ ONLY
    return conn


async def _fetch(sql: str, params=None, max_rows: int = 500):
    async with await _connect() as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql, params)
            if cur.description is None:
                return [], [], False
            cols = [d.name for d in cur.description]
            rows = await cur.fetchmany(max_rows + 1)
            truncated = len(rows) > max_rows
            return cols, [[to_jsonable(v) for v in r] for r in rows[:max_rows]], truncated


@mcp.tool(annotations=READ_ONLY)
async def list_tables() -> dict:
    """List the bank database's tables with their description and approximate row count."""
    cols, rows, _ = await _fetch(
        """SELECT c.relname AS table_name, obj_description(c.oid, 'pg_class') AS description,
                  greatest(c.reltuples, 0)::bigint AS approx_rows
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = %s AND c.relkind = 'r' ORDER BY c.relname""", (SCHEMA,))
    return {"schema": SCHEMA, "tables": [dict(zip(cols, r)) for r in rows]}


@mcp.tool(annotations=READ_ONLY)
async def describe_table(table_name: str) -> dict:
    """Show a table's columns (type, nullable, description), its foreign keys and 3 sample rows.

    Args:
        table_name: a table from list_tables, e.g. "transactions".
    """
    name = check_table_name(table_name)
    cols, rows, _ = await _fetch(
        """SELECT a.attname AS column, format_type(a.atttypid, a.atttypmod) AS type,
                  NOT a.attnotnull AS nullable, col_description(a.attrelid, a.attnum) AS description
           FROM pg_attribute a
           JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped
           ORDER BY a.attnum""", (SCHEMA, name))
    if not rows:
        raise QueryRejected(f"No table {name!r} in schema bank. Use list_tables to see the tables.")
    columns = [dict(zip(cols, r)) for r in rows]
    _, fks, _ = await _fetch(
        """SELECT pg_get_constraintdef(con.oid) FROM pg_constraint con
           JOIN pg_class c ON c.oid = con.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = %s AND c.relname = %s AND con.contype IN ('f', 'c')""", (SCHEMA, name))
    scols, srows, _ = await _fetch(f'SELECT * FROM bank."{name}" LIMIT 3', max_rows=3)
    return {"table": f"bank.{name}", "columns": columns,
            "constraints": [r[0] for r in fks],
            "sample_rows": [dict(zip(scols, r)) for r in srows]}


@mcp.tool(annotations=READ_ONLY)
async def run_query(sql: str, max_rows: int = 100) -> dict:
    """Run ONE read-only PostgreSQL query (SELECT or WITH) on the bank database and return the rows.

    Tables are in schema bank (search_path is set, so "customers" works). Queries time out after
    15 seconds. Prefer aggregates and LIMIT over fetching many rows.

    Args:
        sql: a single SELECT or WITH statement.
        max_rows: rows to return, 1-500 (default 100). truncated=true means there were more.
    """
    stmt = check_sql(sql)
    n = clamp_rows(max_rows)
    t0 = time.monotonic()
    try:
        cols, rows, truncated = await _fetch(stmt, max_rows=n)
    except psycopg.Error as e:
        diag = getattr(e, "diag", None)
        msg = (diag.message_primary if diag and diag.message_primary else str(e)).strip()
        hint = diag.message_hint if diag and diag.message_hint else ""
        log.info("query failed in %.0f ms: %s | %s", (time.monotonic() - t0) * 1000, msg, stmt[:300])
        raise QueryRejected(f"PostgreSQL error: {msg}" + (f" (hint: {hint})" if hint else "")) from None
    ms = (time.monotonic() - t0) * 1000
    log.info("query ok in %.0f ms, %d rows%s: %s", ms, len(rows), " (truncated)" if truncated else "",
             " ".join(stmt.split())[:300])
    return {"columns": cols, "rows": rows, "row_count": len(rows), "truncated": truncated,
            "duration_ms": round(ms)}


@mcp.custom_route("/healthz", methods=["GET"], include_in_schema=False)
async def healthz(request: Request) -> JSONResponse:
    try:
        await _fetch("SELECT 1")
        return JSONResponse({"ok": True, "database": True})
    except Exception as e:  # report, don't crash the probe
        return JSONResponse({"ok": False, "database": False, "error": type(e).__name__}, status_code=503)


class BearerAuth:
    """ASGI middleware: /mcp requires "Authorization: Bearer <MCP_API_KEY>"; /healthz is open."""

    def __init__(self, app, key: str):
        self.app, self.key = app, key

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/mcp"):
            got = dict(scope.get("headers") or []).get(b"authorization", b"").decode("latin-1")
            ok = bool(self.key) and hmac.compare_digest(got.encode(), f"Bearer {self.key}".encode())
            if not ok:
                body = json.dumps({"error": "unauthorized"}).encode()
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"www-authenticate", b"Bearer")]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


ALLOWED_HOSTS = [h.strip() for h in os.environ.get(
    "MCP_ALLOWED_HOSTS",
    "bank-mcp.llm.svc.cluster.local:8000,bank-mcp.llm.svc:8000,bank-mcp:8000,localhost:8000,127.0.0.1:8000",
).split(",") if h.strip()]

app = BearerAuth(
    mcp.streamable_http_app(
        stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                                     allowed_hosts=ALLOWED_HOSTS, allowed_origins=[]),
    ),
    API_KEY,
)
if not API_KEY:
    log.warning("MCP_API_KEY not set: every /mcp request will be refused")
