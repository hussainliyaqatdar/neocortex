"""Snowflake (SQL warehouse). Snowflake OAuth for a custom client, with PKCE, and the SQL API.

The token is limited to one role. Snowflake has no read-only transaction for this API, so that role is the
real boundary: give it SELECT only. The gateway's SQL guard is a second check, not a replacement.

Snowflake stores unquoted names in capitals. NeoCortex shows them in lower case and leaves names that need
quoting out of the catalog, so an unquoted query always reaches the table the admin chose."""
from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta, timezone

from .. import oauth
from .base import ConnectorError, Field
from .oauth_base import OAuthConnector

_ACCOUNT = re.compile(r"^[a-z0-9][a-z0-9_-]{0,100}(\.[a-z0-9-]{1,63}){0,3}$")
_UNQUOTED = re.compile(r"^[A-Z_][A-Z0-9_$]{0,254}$")
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,254}$")
ADMIN_ROLES = {"ACCOUNTADMIN", "SECURITYADMIN", "SYSADMIN", "ORGADMIN", "USERADMIN"}
CATALOG_ROWS = 20_000


class Snowflake(OAuthConnector):
    kind = "snowflake"
    label = "Snowflake"
    category = "sql"
    backing = "sql_api"
    dialect = "snowflake"
    description = "Read-only SQL over a Snowflake database through the SQL API. Sign in with Snowflake OAuth."
    capabilities = {"rbac_introspection": False, "impersonation": False, "field_masking": True,
                    "incremental_sync": False}
    fields = (
        Field("account", "Account identifier", required=True, help="For example myorg-myaccount"),
        Field("client_id", "OAuth client ID", required=True),
        Field("client_secret", "OAuth client secret", secret=True, required=True),
        Field("role", "Role", required=True, help="A role with SELECT only. The sign-in is limited to it."),
        Field("warehouse", "Warehouse", required=True),
        Field("database", "Database", required=True),
        Field("schema", "Home schema", default="PUBLIC"),
    )

    @classmethod
    def clean(cls, config):
        out = dict(config)
        account = str(out.get("account") or "").strip().lower()
        account = re.sub(r"^https?://", "", account).split("/")[0].removesuffix(".snowflakecomputing.com")
        if account and not _ACCOUNT.match(account):
            raise ConnectorError("Enter only the account identifier, for example myorg-myaccount.")
        out["account"] = account
        for key, what in (("role", "Role"), ("warehouse", "Warehouse"), ("database", "Database"), ("schema", "Home schema")):
            value = str(out.get(key) or ("PUBLIC" if key == "schema" else "")).strip()
            if value and not _NAME.match(value):
                raise ConnectorError(f"{what} must be letters, digits and underscores only.")
            out[key] = value.upper()
        if out["role"] in ADMIN_ROLES:
            raise ConnectorError(f"Do not connect with {out['role']}. Create a role that can only SELECT.")
        return out

    def _base(self) -> str:
        account = str(self.config.get("account") or "")
        if not _ACCOUNT.match(account):
            raise ConnectorError("Enter the Snowflake account identifier and save.")
        return f"https://{account.replace('_', '-')}.snowflakecomputing.com"

    def oauth_spec(self) -> oauth.OAuthSpec:
        b = self._base()
        role = str(self.config.get("role") or "")
        return oauth.OAuthSpec(grant="authorization_code", authorize_url=f"{b}/oauth/authorize",
                               token_url=f"{b}/oauth/token-request", scope=f"refresh_token session:role:{role}",
                               client_auth="basic")

    def setup_help(self):
        return [
            "Create a role with SELECT only, then have an account admin run this once:",
            "CREATE SECURITY INTEGRATION neocortex_oauth\n  TYPE = OAUTH\n  ENABLED = TRUE\n  OAUTH_CLIENT = CUSTOM\n"
            "  OAUTH_CLIENT_TYPE = 'CONFIDENTIAL'\n  OAUTH_REDIRECT_URI = '{redirect_uri}'\n"
            "  OAUTH_ENFORCE_PKCE = TRUE\n  OAUTH_ISSUE_REFRESH_TOKENS = TRUE;",
            "For local testing over http only, also set OAUTH_ALLOW_NON_TLS_REDIRECT_URI = TRUE.",
            "Read the client ID and secret with SELECT SYSTEM$SHOW_OAUTH_CLIENT_SECRETS('NEOCORTEX_OAUTH');",
        ]

    @property
    def _schema(self) -> str:
        return str(self.config.get("schema") or "PUBLIC")

    def home_schema(self) -> str:
        return self._schema.lower()

    def table_schemas(self) -> dict[str, str]:
        raw = self.config.get("table_schemas") or {}
        return {t: s for t, s in raw.items() if s != self.home_schema()}

    # -- SQL API
    def _execute(self, statement: str, max_rows: int, timeout_s: int) -> dict:
        url = f"{self._base()}/api/v2/statements"
        headers = {"Content-Type": "application/json", "X-Snowflake-Authorization-Token-Type": "OAUTH"}
        body = {"statement": statement, "timeout": int(timeout_s), "database": self.config.get("database"),
                "schema": self._schema, "warehouse": self.config.get("warehouse"), "role": self.config.get("role"),
                "parameters": {"query_tag": "neocortex"}}
        deadline = time.monotonic() + timeout_s + 5
        r = self.request("POST", url, headers=headers, json=body)
        while r.status_code == 202:
            handle = str((r.json() or {}).get("statementHandle", ""))
            if not re.match(r"^[A-Za-z0-9-]{1,100}$", handle):
                raise ConnectorError("Snowflake did not say which statement is running.")
            if time.monotonic() > deadline:
                self.request("POST", f"{url}/{handle}/cancel", headers=headers)
                raise ConnectorError(f"The query ran longer than {timeout_s} seconds and was cancelled.")
            time.sleep(0.5)
            r = self.request("GET", f"{url}/{handle}", headers=headers)
        if r.status_code == 422:
            try:
                message = str(r.json().get("message", ""))
            except ValueError:
                message = ""
            raise ConnectorError(message.splitlines()[0][:250] if message else "Snowflake rejected the query.")
        data = self.check(r)
        meta = data.get("resultSetMetaData") or {}
        rows = list(data.get("data") or [])
        parts = meta.get("partitionInfo") or []
        handle = str(data.get("statementHandle", ""))
        for n in range(1, len(parts)):
            if len(rows) >= max_rows or not re.match(r"^[A-Za-z0-9-]{1,100}$", handle):
                break
            rows += self.get_json(f"{url}/{handle}", headers=headers, params={"partition": n}).get("data") or []
        return {"types": meta.get("rowType") or [], "rows": rows}

    def query(self, guarded_sql, max_rows, timeout_s, db_role=None):
        started = time.monotonic()
        res = self._execute(guarded_sql, max_rows + 1, timeout_s)
        types = res["types"]
        rows = [[_value(v, types[i]) for i, v in enumerate(r)] for r in res["rows"][:max_rows]]
        return {"columns": [str(t.get("name", "")).lower() for t in types], "rows": rows,
                "truncated": len(res["rows"]) > max_rows, "ms": int((time.monotonic() - started) * 1000)}

    # -- admin
    def probe(self) -> str:
        res = self._execute("SELECT CURRENT_USER(), CURRENT_ROLE()", 1, 30)
        user, role = (res["rows"] or [["?", "?"]])[0]
        return f"Connected as {user} with role {role}."

    def catalog(self):
        database = str(self.config.get("database") or "")
        if not _NAME.match(database):
            raise ConnectorError("Enter the database and save.")
        res = self._execute(
            f"SELECT table_schema, table_name, column_name, data_type FROM {database}.INFORMATION_SCHEMA.COLUMNS "
            f"WHERE table_schema <> 'INFORMATION_SCHEMA' ORDER BY table_schema, table_name, ordinal_position "
            f"LIMIT {CATALOG_ROWS}", CATALOG_ROWS, 60)
        out: dict[str, dict[str, list[dict]]] = {}
        skip: set[tuple[str, str]] = set()
        for sch, tbl, col, typ in res["rows"]:
            if not (_UNQUOTED.match(sch) and _UNQUOTED.match(tbl)):
                continue
            if not _UNQUOTED.match(col):
                skip.add((sch, tbl))       # a table with a column we cannot address is left out whole
                continue
            out.setdefault(sch.lower(), {}).setdefault(tbl.lower(), []).append({"name": col.lower(), "type": typ})
        for sch, tbl in skip:
            out.get(sch.lower(), {}).pop(tbl.lower(), None)
        out.setdefault(self.home_schema(), {})
        return out

    def schema(self):
        cat = self.catalog()
        chosen = self.table_schemas()
        out = {t: cols for t, cols in cat.get(self.home_schema(), {}).items() if t not in chosen}
        for t, sch in chosen.items():
            if t in cat.get(sch, {}):
                out[t] = cat[sch][t]
        return dict(sorted(out.items()))

    def quote_name(self, name: str) -> str:
        upper = name.upper()
        if not _UNQUOTED.match(upper):
            raise ConnectorError(f"Cannot address the name '{name}'.")
        return f'"{upper}"'

    def sample(self, schema, table, columns, limit, timeout_s, db_role=None):
        quote = self.quote_name
        sql = f"SELECT {', '.join(map(quote, columns))} FROM {quote(schema)}.{quote(table)} LIMIT {int(limit)}"
        return self.query(sql, limit, timeout_s)

    def constraints(self) -> dict:
        database = str(self.config.get("database") or "")
        if not _NAME.match(database):
            return {"primary_keys": {}, "foreign_keys": []}

        def show(what: str) -> list[dict]:
            try:
                res = self._execute(f"SHOW {what} IN DATABASE {database}", CATALOG_ROWS, 60)
            except ConnectorError:
                return []
            names = [str(t.get("name", "")).lower() for t in res["types"]]
            return [dict(zip(names, r)) for r in res["rows"]]

        pks: dict[tuple[str, str], list] = {}
        for r in sorted(show("PRIMARY KEYS"), key=lambda r: int(r.get("key_sequence") or 0)):
            pks.setdefault((r["schema_name"].lower(), r["table_name"].lower()), []).append(r["column_name"].lower())
        fks: dict[tuple, dict] = {}
        for r in sorted(show("IMPORTED KEYS"), key=lambda r: int(r.get("key_sequence") or 0)):
            fk = fks.setdefault((r["fk_schema_name"], r["fk_table_name"], r["fk_name"]), {
                "from": (r["fk_schema_name"].lower(), r["fk_table_name"].lower()), "columns": [],
                "to": (r["pk_schema_name"].lower(), r["pk_table_name"].lower()), "to_columns": []})
            fk["columns"].append(r["fk_column_name"].lower())
            fk["to_columns"].append(r["pk_column_name"].lower())
        return {"primary_keys": pks, "foreign_keys": list(fks.values())}


def _value(v, column: dict):
    """The SQL API sends every value as a string. Turn numbers back into numbers so they can be checked."""
    if v is None:
        return None
    kind = str(column.get("type", "")).lower()
    try:
        if kind == "fixed":
            return int(v) if not column.get("scale") else float(v)
        if kind == "real":
            return float(v)
        if kind == "boolean":
            return str(v).lower() in ("true", "1")
        if kind == "date":
            return (date(1970, 1, 1) + timedelta(days=int(v))).isoformat()
        if kind.startswith("timestamp"):
            seconds = float(str(v).split()[0])
            if abs(seconds) > 1e14:          # nanoseconds
                seconds /= 1e9
            return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError, OSError):
        return v
    return v
