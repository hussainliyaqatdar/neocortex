"""Read-only SQL guard. Parses the query and rejects anything that is not a plain SELECT
over allowed tables and columns. This is a policy check, not a substitute for a read-only
database user (the DB connection is also opened read-only)."""
from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

DENIED_FUNCS = {
    # postgres
    "pg_sleep", "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "lo_import", "lo_export",
    "dblink", "dblink_exec", "set_config", "pg_terminate_backend", "pg_cancel_backend",
    "current_setting", "pg_stat_file", "copy",
    # sqlite
    "load_extension", "readfile", "writefile", "edit",
}

WRITE_NODES = (
    exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Alter, exp.Merge,
    exp.Command, exp.TruncateTable, exp.Grant, exp.Set, exp.Use,
)


class SQLRejected(ValueError):
    """Raised with a message that is safe to show to the model and the user."""


@dataclass
class GuardResult:
    sql: str
    tables: set[str] = field(default_factory=set)


def validate(
    sql: str,
    dialect: str,
    allowed_tables: set[str],
    denied_columns: dict[str, set[str]] | None = None,
    all_columns: dict[str, set[str]] | None = None,
    max_rows: int = 200,
) -> GuardResult:
    denied_columns = denied_columns or {}
    all_columns = all_columns or {}
    sql = (sql or "").strip().rstrip(";").strip()
    if not sql:
        raise SQLRejected("Empty query.")
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except sqlglot.errors.ParseError as e:
        raise SQLRejected(f"Could not parse SQL: {str(e)[:200]}") from e
    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise SQLRejected("Exactly one statement is allowed.")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Subquery, exp.With)) and not tree.find(exp.Select):
        raise SQLRejected("Only SELECT queries are allowed.")
    if isinstance(tree, WRITE_NODES) or tree.find(*WRITE_NODES):
        raise SQLRejected("Only read-only SELECT queries are allowed.")

    for fn in tree.find_all(exp.Func):
        name = (fn.name or "").lower() if not isinstance(fn, exp.Anonymous) else (fn.this or "").lower()
        if name in DENIED_FUNCS:
            raise SQLRejected(f"Function '{name}' is not allowed.")

    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    alias_to_table: dict[str, str] = {}
    tables: set[str] = set()
    for t in tree.find_all(exp.Table):
        name = (t.name or "").lower()
        if not name or name in cte_names:
            continue
        if t.db or t.catalog:
            raise SQLRejected("Schema-qualified table names are not allowed. Use plain table names.")
        tables.add(name)
        alias_to_table[(t.alias or t.name).lower()] = name
    for t in tables:
        if t not in allowed_tables:
            raise SQLRejected(f"Table '{t}' is not available to your role.")

    for star in tree.find_all(exp.Star):
        parent = star.parent
        if isinstance(parent, exp.Count):
            continue
        for t in tables:
            blocked = denied_columns.get(t, set())
            if blocked:
                raise SQLRejected(
                    f"SELECT * on '{t}' is not allowed because some columns are restricted. "
                    f"List the columns you need explicitly."
                )

    for col in tree.find_all(exp.Column):
        cname = (col.name or "").lower()
        qual = (col.table or "").lower()
        candidates = [alias_to_table[qual]] if qual in alias_to_table else list(tables)
        for t in candidates:
            if cname in denied_columns.get(t, set()):
                raise SQLRejected(f"Column '{t}.{cname}' is restricted for your role.")

    wrapped = f"SELECT * FROM ({sql}) AS _nc_q LIMIT {int(max_rows) + 1}"
    return GuardResult(sql=wrapped, tables=tables)
