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
    "current_setting", "pg_stat_file", "copy", "lo_get",
    # these run SQL or read a table named in a string, so they would step around the table list
    "query_to_xml", "query_to_xmlschema", "query_to_xml_and_xmlschema", "table_to_xml", "table_to_xmlschema",
    "table_to_xml_and_xmlschema", "schema_to_xml", "schema_to_xmlschema", "schema_to_xml_and_xmlschema",
    "database_to_xml", "database_to_xmlschema", "database_to_xml_and_xmlschema", "cursor_to_xml",
    # sqlite
    "load_extension", "readfile", "writefile", "edit",
}

# Snowflake: only these functions may be ones sqlglot does not know. Anything else could be a user-defined,
# system or table function, which can reach data outside the table list.
SNOWFLAKE_FUNCS = {
    "approx_count_distinct", "dayname", "div0", "iff", "listagg", "median", "monthname", "nullifzero",
    "percentile_cont", "ratio_to_report", "to_char", "to_date", "to_number", "zeroifnull",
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
    masked_columns: dict[str, dict[str, str]] | None = None,
    qualify: dict[str, str] | None = None,
) -> GuardResult:
    """masked_columns: {table: {column: "hash" | "mask"}}. Every reference to such a column, in any clause,
    is rewritten so the real value never leaves the database.

    qualify: {table: schema} for tables that live outside the connection's home schema. Agents write plain names
    (qualified names from the agent are refused above). We add the schema ourselves, so a table of the same name
    in another schema can never be read by mistake."""
    denied_columns = denied_columns or {}
    masked_columns = masked_columns or {}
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

    if dialect == "snowflake":
        _snowflake_rules(tree)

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
            blocked = denied_columns.get(t, set()) | set(masked_columns.get(t, {}))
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

    rewritten = False
    if any(masked_columns.get(t) for t in tables):
        tree = _apply_masks(tree, tables, alias_to_table, masked_columns, dialect)
        rewritten = True
    if qualify and any(t in qualify for t in tables):
        for t in tree.find_all(exp.Table):
            name = (t.name or "").lower()
            if name in qualify and name not in cte_names:
                schema = qualify[name].upper() if dialect == "snowflake" else qualify[name]
                t.set("db", exp.to_identifier(schema, quoted=True))
        rewritten = True
    if rewritten:
        sql = tree.sql(dialect=dialect)
    wrapped = f"SELECT * FROM ({sql}) AS _nc_q LIMIT {int(max_rows) + 1}"
    return GuardResult(sql=wrapped, tables=tables)


def _snowflake_rules(tree) -> None:
    """Every table must be a plain name. TABLE(), IDENTIFIER(), LATERAL, stages and unknown functions can all
    name data that the table check never sees."""
    for node in tree.walk():
        if isinstance(node, (exp.TableFromRows, exp.Lateral, exp.Parameter)):
            raise SQLRejected("Table functions, LATERAL and variables are not allowed.")
        if isinstance(node, exp.Table) and not isinstance(node.this, exp.Identifier):
            raise SQLRejected("Read from plain table names only. Stages and IDENTIFIER() are not allowed.")
        if isinstance(node, exp.Dot) and node.find(exp.Func):
            raise SQLRejected("Qualified function calls are not allowed.")
        if isinstance(node, exp.Anonymous) and str(node.this).lower() not in SNOWFLAKE_FUNCS:
            raise SQLRejected(f"Function '{str(node.this).lower()}' is not allowed.")


def _mask_expr(mode: str, col: exp.Column, dialect: str) -> exp.Expression:
    if mode == "hash":
        if dialect == "sqlite":
            return exp.Anonymous(this="nc_hash", expressions=[col.copy()])
        return exp.Anonymous(this="md5", expressions=[exp.Cast(this=col.copy(), to=exp.DataType.build("text"))])
    return exp.Literal.string("***")


def _apply_masks(tree, tables, alias_to_table, masked_columns, dialect):
    targets = []
    for col in tree.find_all(exp.Column):
        cname = (col.name or "").lower()
        qual = (col.table or "").lower()
        candidates = [alias_to_table[qual]] if qual in alias_to_table else list(tables)
        for t in candidates:
            mode = masked_columns.get(t, {}).get(cname)
            if mode:
                targets.append((col, mode))
                break
    for col, mode in targets:
        new = _mask_expr(mode, col, dialect)
        if isinstance(col.parent, exp.Select):      # bare projection: keep the output column name
            new = exp.Alias(this=new, alias=exp.to_identifier(col.name))
        col.replace(new)
    return tree
