"""Cheap input checks shared by HTTP, MCP and the sandbox launcher."""

from typing import Annotated

from pydantic import AfterValidator, Field

from sql_lab.query_worker import MAX_SQL_BYTES

MAX_SQL_CHARS = 6000


def sql_error(sql: str) -> str | None:
    if not isinstance(sql, str) or not sql.strip() or "\x00" in sql:
        return "invalid_sql"
    if len(sql) > MAX_SQL_CHARS:
        return "sql_too_large"
    try:
        return "sql_too_large" if len(sql.encode("utf-8")) > MAX_SQL_BYTES else None
    except UnicodeError:
        return "invalid_sql"


def validate_sql_text(sql: str) -> str:
    error = sql_error(sql)
    if error:
        raise ValueError(error)
    return sql


# Keep MCP digests bound to the exact bytes supplied by the caller.
SQLText = Annotated[str, Field(min_length=1, max_length=MAX_SQL_CHARS), AfterValidator(validate_sql_text)]
