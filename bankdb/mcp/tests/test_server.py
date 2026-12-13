"""Unit tests: SQL checks, value conversion and the bearer-key middleware (no database needed).
Database behaviour (read-only role, real queries) is checked by local/deploy-bankdb.sh."""
import asyncio
import datetime as dt
import decimal
import os

import pytest

os.environ.setdefault("MCP_API_KEY", "test-key")

from app.guard import QueryRejected, check_sql, check_table_name, clamp_rows, to_jsonable  # noqa: E402
from app.server import BearerAuth  # noqa: E402


@pytest.mark.parametrize("sql", [
    "SELECT 1",
    "select * from customers limit 5;",
    "  WITH t AS (SELECT 1) SELECT * FROM t",
    "(SELECT 1) UNION (SELECT 2)",
    "SELECT ';' AS semicolon_in_string",
    "-- leading comment\nSELECT 1",
    "SELECT 1 /* a; b */",
])
def test_allows_single_select(sql):
    assert check_sql(sql)


@pytest.mark.parametrize("sql, why", [
    ("", "Empty"),
    ("DELETE FROM customers", "start with SELECT"),
    ("UPDATE accounts SET balance = 0", "start with SELECT"),
    ("SELECT 1; DROP TABLE customers", "one statement"),
    ("select 1; select 2", "one statement"),
    ("SET default_transaction_read_only = off", "start with SELECT"),
    ("BEGIN READ WRITE", "start with SELECT"),
    ("x" * 9000, "longer than"),
])
def test_rejects(sql, why):
    with pytest.raises(QueryRejected, match=why):
        check_sql(sql)


def test_trailing_semicolon_removed():
    assert check_sql("SELECT 1;  ") == "SELECT 1"


@pytest.mark.parametrize("given, want", [(None, 100), ("x", 100), (0, 1), (50, 50), (10_000, 500)])
def test_clamp_rows(given, want):
    assert clamp_rows(given) == want


def test_table_names():
    assert check_table_name("Transactions") == "transactions"
    assert check_table_name("bank.loans") == "loans"
    for bad in ('customers"; drop', "pg_catalog.pg_authid", "a b", ""):
        with pytest.raises(QueryRejected):
            check_table_name(bad)


def test_to_jsonable():
    assert to_jsonable(decimal.Decimal("12.50")) == 12.5
    assert to_jsonable(decimal.Decimal("1000.00")) == 1000
    assert to_jsonable(dt.date(2026, 12, 13)) == "2026-12-13"
    assert to_jsonable("x" * 600).endswith("…")


def _status(path, auth=None):
    """Status code BearerAuth gives for a request; 200 means it reached the wrapped app."""
    sent = []
    scope = {"type": "http", "path": path,
             "headers": [(b"authorization", auth.encode())] if auth else []}

    async def inner_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def send(msg):
        sent.append(msg)

    asyncio.run(BearerAuth(inner_app, "test-key")(scope, None, send))
    return sent[0]["status"]


def test_auth():
    assert _status("/mcp") == 401
    assert _status("/mcp", "Bearer wrong") == 401
    assert _status("/mcp", "Bearer test-key") == 200
    assert _status("/healthz") == 200
