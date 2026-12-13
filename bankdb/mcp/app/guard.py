"""Checks on model-written SQL before it reaches Postgres.

The real protection is in the database: the mcp_reader role can only SELECT on schema bank and
every transaction is read-only (bankdb/sql/03-reader-role.sh). These checks only turn obvious
mistakes into clear messages the model can act on, and keep one call to one statement.
"""
import datetime as dt
import decimal
import re
import uuid

from mcp.server.mcpserver.exceptions import ToolError

MAX_ROWS_LIMIT = 500
MAX_SQL_CHARS = 8000
MAX_CELL_CHARS = 500

_COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)
_STRINGS = re.compile(r"'(?:[^']|'')*'")
_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


class QueryRejected(ToolError):
    """A failure the model should read and fix (refused SQL, Postgres error). As a ToolError,
    the MCP SDK passes its message to the model; any other exception reaches it only as
    "Error executing tool <name>"."""


def check_sql(sql: str) -> str:
    """Return the statement to run (trailing semicolon removed) or raise QueryRejected."""
    if not isinstance(sql, str) or not sql.strip():
        raise QueryRejected("Empty query. Send one SELECT statement.")
    if len(sql) > MAX_SQL_CHARS:
        raise QueryRejected(f"Query is longer than {MAX_SQL_CHARS} characters.")
    stmt = sql.strip().rstrip(";").strip()
    bare = _STRINGS.sub("''", _COMMENTS.sub(" ", stmt)).strip()
    if ";" in bare:
        raise QueryRejected("Only one statement per call: remove the extra ';'.")
    first = re.match(r"[\s(]*([A-Za-z]+)", bare)
    if not first or first.group(1).lower() not in ("select", "with"):
        raise QueryRejected("Only read-only queries are allowed: start with SELECT or WITH.")
    return stmt


def clamp_rows(max_rows) -> int:
    try:
        n = int(max_rows)
    except (TypeError, ValueError):
        n = 100
    return max(1, min(n, MAX_ROWS_LIMIT))


def check_table_name(name: str) -> str:
    n = (name or "").strip().lower()
    if n.startswith("bank."):
        n = n[5:]
    if not _IDENT.match(n):
        raise QueryRejected(f"Not a table name: {name!r}. Use list_tables to see the tables.")
    return n


def to_jsonable(value):
    """Postgres values -> JSON-friendly values (numbers stay numbers, dates become ISO strings)."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, decimal.Decimal):
        return int(value) if value == value.to_integral_value() and abs(value) < 2**53 else float(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, (dt.timedelta,)):
        return str(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    s = value.decode("utf-8", "replace") if isinstance(value, (bytes, memoryview)) else str(value)
    return s if len(s) <= MAX_CELL_CHARS else s[:MAX_CELL_CHARS] + "…"
