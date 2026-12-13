"""PostgreSQL connector (SQL driver backing).

Access modes (FR-R9):
  manual      NeoCortex policy only.
  mirror      The gateway reads what the mapped database role may SELECT (table and column grants) and applies it.
  impersonate Queries run under `SET LOCAL ROLE <mapped role>`, so Postgres grants and row-level security decide.
              The connection user must be a member of each mapped role (GRANT analyst_role TO nc_connector).

Every query also runs in a READ ONLY transaction with a statement timeout. Use a database user that only
has SELECT. The Test button warns when it has write privileges.
"""
from __future__ import annotations

import time

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL, Engine

from .. import db as dbmod
from .base import Connector, ConnectorError, Field, check_host, check_ident


class Postgres(Connector):
    kind = "postgres"
    label = "PostgreSQL"
    category = "sql"
    backing = "sql_driver"
    description = "Read-only SQL over a PostgreSQL database. Supports role mirroring and impersonation."
    capabilities = {"rbac_introspection": True, "impersonation": True, "field_masking": True,
                    "incremental_sync": False}
    fields = (
        Field("host", "Host", required=True, help="For example db.example.com"),
        Field("port", "Port", type="number", default=5432),
        Field("database", "Database", required=True),
        Field("user", "User", required=True, help="A read-only user. SELECT only."),
        Field("password", "Password", secret=True, required=True),
        Field("sslmode", "SSL mode", type="select", options=("require", "verify-full", "prefer", "disable"), default="require"),
        Field("schema", "Home schema", default="public",
              help="Tables here are used by default. Choose other schemas and tables under Data dictionary."),
    )
    _engines: dict[str, Engine] = {}

    # -- engine
    def _url(self) -> URL:
        c = self.config
        check_host(str(c.get("host", "")))
        check_ident(c.get("schema") or "public", "Schema")
        return URL.create("postgresql+psycopg", username=c.get("user"), password=self.secrets.get("password"),
                          host=c.get("host"), port=int(c.get("port") or 5432), database=c.get("database"),
                          query={"sslmode": c.get("sslmode") or "require", "connect_timeout": "8"})

    def _engine(self) -> Engine:
        conn_cfg = {k: v for k, v in self.config.items() if k != "table_schemas"}   # scope changes must not reset the pool
        key = f"{self.rec['id']}:{self.rec.get('updated', '')}:{hash(self.secrets.get('password'))}:{conn_cfg}"
        eng = self._engines.get(key)
        if eng is None:
            self._engines.clear()
            eng = create_engine(self._url(), pool_pre_ping=True, pool_size=3, max_overflow=2)
            self._engines[key] = eng
        return eng

    @property
    def _schema(self) -> str:
        return self.config.get("schema") or "public"

    # -- admin
    def test(self) -> dict:
        t = time.monotonic()
        warnings: list[str] = []
        try:
            with self._engine().connect() as c:
                c.execute(text("SELECT 1"))
                row = c.execute(text("SELECT current_user, (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)")).first()
                writes = c.execute(text(
                    "SELECT count(*) FROM information_schema.table_privileges WHERE grantee = current_user "
                    "AND table_schema = :s AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE')"),
                    {"s": self._schema}).scalar()
                n_tables = len(inspect(c).get_table_names(schema=self._schema))
        except ConnectorError:
            raise
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "ms": int((time.monotonic() - t) * 1000), "warnings": [],
                    "detail": _clean(e)}
        if row and row[1]:
            warnings.append("This user is a superuser. Use a SELECT-only user.")
        if writes:
            warnings.append(f"This user has write privileges on {writes} grant(s). NeoCortex only runs SELECT, but a read-only user is safer.")
        return {"ok": True, "ms": int((time.monotonic() - t) * 1000), "warnings": warnings,
                "detail": f"Connected as {row[0]}. {n_tables} table(s) in schema '{self._schema}'."}

    def home_schema(self) -> str:
        return self._schema

    def table_schemas(self) -> dict[str, str]:
        raw = self.config.get("table_schemas") or {}
        return {t: check_ident(sch, "Schema") for t, sch in raw.items() if sch != self._schema}

    def catalog(self):
        """Every table and view the connection user can see, in every non-system schema, in one query."""
        sql = text(
            "SELECT table_schema, table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema NOT IN ('pg_catalog', 'information_schema') AND table_schema NOT LIKE 'pg\\_%' "
            "ORDER BY table_schema, table_name, ordinal_position")
        out: dict[str, dict[str, list[dict]]] = {}
        with self._engine().connect() as c:
            for sch, tbl, col, typ in c.execute(sql):
                out.setdefault(sch, {}).setdefault(tbl, []).append({"name": col, "type": typ})
        out.setdefault(self._schema, {})
        return out

    def schema(self):
        """Tables agents can address by plain name: the home schema, with chosen tables from other schemas
        taking the place of any home table of the same name."""
        cat = self.catalog()
        ts = self.table_schemas()
        out = {t: cols for t, cols in cat.get(self._schema, {}).items() if t not in ts}
        for t, sch in ts.items():
            if t in cat.get(sch, {}):
                out[t] = cat[sch][t]
        return dict(sorted(out.items()))

    def query(self, guarded_sql, max_rows, timeout_s, db_role=None):
        started = time.monotonic()
        with self._engine().connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_s) * 1000}"))
            conn.execute(text(f'SET LOCAL search_path TO "{self._schema}"'))
            if self.rec.get("access_mode") == "impersonate":
                if not db_role:
                    raise ConnectorError("No database role is mapped for this user.")
                conn.execute(text(f'SET LOCAL ROLE "{check_ident(db_role, "Database role")}"'))
            res = conn.execute(text(guarded_sql))
            cols, rows = list(res.keys()), res.fetchall()
            conn.rollback()
        truncated = len(rows) > max_rows
        return {"columns": cols, "rows": [[dbmod._jsonable(v) for v in r] for r in rows[:max_rows]],
                "truncated": truncated, "ms": int((time.monotonic() - started) * 1000)}

    def constraints(self) -> dict:
        # pg_catalog, not information_schema: the latter hides constraints from a user who only has SELECT
        sql = text(
            "SELECT c.contype, n.nspname, t.relname, "
            "  (SELECT array_agg(a.attname ORDER BY k.i) FROM unnest(c.conkey) WITH ORDINALITY k(n, i) "
            "     JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.n), "
            "  fn.nspname, ft.relname, "
            "  (SELECT array_agg(a.attname ORDER BY k.i) FROM unnest(c.confkey) WITH ORDINALITY k(n, i) "
            "     JOIN pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = k.n) "
            "FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid JOIN pg_namespace n ON n.oid = t.relnamespace "
            "LEFT JOIN pg_class ft ON ft.oid = c.confrelid LEFT JOIN pg_namespace fn ON fn.oid = ft.relnamespace "
            "WHERE c.contype IN ('p', 'f') AND n.nspname NOT IN ('pg_catalog', 'information_schema')")
        pks: dict[tuple[str, str], list] = {}
        fks: list[dict] = []
        with self._engine().connect() as conn:
            for kind, sch, tbl, cols, fsch, ftbl, fcols in conn.execute(sql):
                if kind == "p":
                    pks[(sch, tbl)] = list(cols)
                else:
                    fks.append({"from": (sch, tbl), "columns": list(cols), "to": (fsch, ftbl), "to_columns": list(fcols)})
        return {"primary_keys": pks, "foreign_keys": fks}

    def readable_columns(self, db_role: str, schema: str, table: str) -> set[str] | None:
        check_ident(db_role, "Database role")
        sql = text(
            "SELECT column_name FROM information_schema.columns c WHERE table_schema = :s AND table_name = :t AND "
            "has_column_privilege(:r, quote_ident(c.table_schema) || '.' || quote_ident(c.table_name), c.column_name, 'SELECT')")
        with self._engine().connect() as conn:
            return {r[0] for r in conn.execute(sql, {"r": db_role, "s": schema, "t": table})}

    def source_policy(self, db_role: str) -> dict | None:
        check_ident(db_role, "Database role")
        ts = self.table_schemas()
        schemas = sorted({self._schema, *ts.values()})
        sql = text(
            "SELECT c.table_schema, c.table_name, c.column_name, "
            "has_column_privilege(:r, quote_ident(c.table_schema) || '.' || quote_ident(c.table_name), c.column_name, 'SELECT') "
            "FROM information_schema.columns c WHERE c.table_schema = ANY(:s)")
        with self._engine().connect() as conn:
            rows = conn.execute(sql, {"r": db_role, "s": schemas}).fetchall()
        readable: dict[str, set[str]] = {}
        blocked: dict[str, set[str]] = {}
        for sch, t, col, ok in rows:
            if sch != ts.get(t, self._schema):      # only the schema this table name resolves to
                continue
            (readable if ok else blocked).setdefault(t, set()).add(col)
        tables = {t for t in readable}
        return {"tables": tables, "denied_columns": {t: blocked[t] for t in tables if t in blocked}}


def _clean(e: Exception) -> str:
    """First line of the driver error, with anything that looks like a password or DSN removed."""
    msg = str(e).splitlines()[0] if str(e) else type(e).__name__
    return msg[:220]
