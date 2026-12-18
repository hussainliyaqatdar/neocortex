"""A metric's own SQL: the reference query a person writes for it, for example sales by city by month.

People write schema.table. Agents write plain table names, and NeoCortex adds the schema itself. So the schema is
checked and taken out here, and the query then goes through the same guard as any query an agent writes, under
the access of the person asking."""
from __future__ import annotations

import sqlglot
from sqlglot import exp

from . import connectors, policy, sqlguard
from .config import settings
from .redact import redactor

MAX_ROWS = 50


class MetricSQLError(ValueError):
    """Message is safe to show to the person."""


def plain(sql: str, dialect: str, schema_of: dict[str, str]) -> str:
    """The same single query with the schema names taken out. A table named under another schema is refused."""
    try:
        statements = [s for s in sqlglot.parse(sql.strip().rstrip(";"), read=dialect) if s is not None]
    except sqlglot.errors.SqlglotError as e:
        raise MetricSQLError(f"Could not parse the SQL: {str(e).splitlines()[0][:200]}") from e
    if len(statements) != 1:
        raise MetricSQLError("Write exactly one SELECT statement.")
    tree = statements[0]
    for node in list(tree.find_all(exp.Table)) + list(tree.find_all(exp.Column)):
        schema = node.args.get("db")
        if not schema:
            continue
        is_table = isinstance(node, exp.Table)
        home = schema_of.get((node.name if is_table else node.table).lower())
        if not node.args.get("catalog") and home and schema.name.lower() == home.lower():
            node.set("db", None)
        elif is_table:
            raise MetricSQLError(f"{node.sql(dialect=dialect).split(' AS ')[0]} is not a table in your data scope.")
    return tree.sql(dialect=dialect)


def _checked(role, query: str, dialect: str, qualify: dict[str, str] | None = None) -> str:
    return sqlguard.validate(
        query, dialect, set(role.tables), {t: set(c) for t, c in role.denied_columns.items()}, max_rows=MAX_ROWS,
        masked_columns=role.masked_columns, qualify=qualify).sql


def run(user: dict, sql: str) -> tuple[str, dict]:
    """Check the query against this person's access to the analysis warehouse and run it.
    Returns (connector id, {columns, rows, truncated})."""
    role = policy.effective(user)
    if not role.sql_allowed:
        raise MetricSQLError(role.notes[0] if role.notes else "Your account cannot query the warehouse.")
    rec = connectors.get(role.sql_connector_id)
    dialect = connectors.dialect_of(rec)
    query = plain(sql, dialect, role.schema_of)
    try:
        guarded = _checked(role, query, dialect,
                           {t: s for t, s in role.schema_of.items() if s != role.home_schema})
    except sqlguard.SQLRejected as e:
        raise MetricSQLError(str(e)) from e
    try:
        res = connectors.instance(rec).query(guarded, MAX_ROWS, max(settings.sql_timeout_s, 30), role.db_role)
    except Exception as e:  # noqa: BLE001 - the database says what is wrong with the query
        first = str(e).splitlines()[0] if str(e) else type(e).__name__
        raise MetricSQLError(f"The query did not run: {redactor.text(first)[:300]}") from e
    return rec["id"], {"columns": res["columns"], "rows": redactor.obj(res["rows"]), "truncated": res["truncated"]}


def for_agent(role, sql: str, dialect: str) -> str | None:
    """The plain-name query to give this person's agent, or None when it reads something they may not."""
    try:
        query = plain(sql, dialect, role.schema_of)
        _checked(role, query, dialect)
    except (MetricSQLError, sqlguard.SQLRejected):
        return None
    return query
