"""Connector interface. One adapter module per source, no core changes needed to add one (FR-C6)."""
from __future__ import annotations

import ipaddress
import re
import socket
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ..base_errors import ConnectorError


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    type: str = "text"          # text, number, select, password
    secret: bool = False
    required: bool = False
    default: str | int | None = None
    options: tuple[str, ...] = ()
    help: str = ""

    def public(self) -> dict:
        return {"name": self.name, "label": self.label, "type": "password" if self.secret else self.type,
                "secret": self.secret, "required": self.required, "default": self.default,
                "options": list(self.options), "help": self.help}


class Connector(ABC):
    kind: str = ""
    label: str = ""
    category: str = ""          # sql, calls, clickstream, support, recordings
    backing: str = ""           # sql_driver, rest, mcp
    description: str = ""
    builtin: bool = False
    auth: str = ""              # "", "oauth_code" (browser sign-in) or "oauth_client" (client credentials)
    dialect: str = "postgres"   # SQL dialect, for the guard and the analyst
    fields: tuple[Field, ...] = ()
    capabilities: dict[str, bool] = {"rbac_introspection": False, "impersonation": False,
                                     "field_masking": False, "incremental_sync": False}

    def __init__(self, rec: dict, config: dict, secrets: dict):
        self.rec, self.config, self.secrets = rec, config, secrets

    # -- admin operations
    @abstractmethod
    def test(self) -> dict:
        """Return {ok, detail, ms, warnings}. Must never include secrets."""

    @classmethod
    def clean(cls, config: dict) -> dict:
        """Check and normalise non-secret settings before they are saved."""
        return config

    def setup_help(self) -> list[str]:
        """Steps the admin takes in the vendor's product, shown beside the Connect button."""
        return []

    # -- SQL category
    def schema(self) -> dict[str, list[dict]]:
        """The tables agents can address, by plain name: {table: [{name, type}]}. Honors the chosen scope."""
        raise ConnectorError("This connector has no schema.")

    def home_schema(self) -> str:
        """Tables in this schema are addressed by plain name and need no qualification."""
        return "main"

    def catalog(self) -> dict[str, dict[str, list[dict]]]:
        """Everything the connection can see, by schema: {schema: {table: [{name, type}]}}. For choosing a scope."""
        return {self.home_schema(): self.schema()}

    def table_schemas(self) -> dict[str, str]:
        """Plain table name to schema, for tables chosen from a schema other than the home schema."""
        return {}

    def query(self, guarded_sql: str, max_rows: int, timeout_s: int, db_role: str | None = None) -> dict:
        raise ConnectorError("This connector cannot run SQL.")

    share_all_on_create = False       # True only for synthetic demo data; otherwise nothing is shared until chosen

    def constraints(self) -> dict:
        """Keys the database itself declares: {"primary_keys": {(schema, table): [columns]},
        "foreign_keys": [{"from": (schema, table), "columns": [...], "to": (schema, table), "to_columns": [...]}]}.
        Many warehouses declare none, and then relationships are inferred from names and values."""
        return {"primary_keys": {}, "foreign_keys": []}

    def quote_name(self, name: str) -> str:
        """An identifier from the catalog, quoted for this database. A colon would be read as a bind parameter."""
        return '"' + name.replace('"', '""').replace(":", "\\:") + '"'

    def readable_columns(self, db_role: str, schema: str, table: str) -> set[str] | None:
        """The columns this database role may SELECT, or None when the source does not say."""
        return None

    def sample(self, schema: str, table: str, columns: list[str], limit: int, timeout_s: int,
               db_role: str | None = None) -> dict:
        """The first rows of one table, for drafting its dictionary. The names must come from the catalog."""
        def quote(name: str) -> str:          # a colon would otherwise be read as a query parameter
            return '"' + name.replace('"', '""').replace(":", "\\:") + '"'
        sql = f"SELECT {', '.join(map(quote, columns))} FROM {quote(schema)}.{quote(table)} LIMIT {int(limit)}"
        return self.query(sql, limit, timeout_s, db_role)

    def source_policy(self, db_role: str) -> dict | None:
        """What the source itself lets this role read: {tables: set, denied_columns: {table: set}} or None."""
        return None

    # -- calls category
    def search_notes(self, keywords: list[str], limit: int) -> dict:
        raise ConnectorError("This connector cannot search call notes.")

    @classmethod
    def meta(cls) -> dict:
        return {"kind": cls.kind, "label": cls.label, "category": cls.category, "backing": cls.backing,
                "description": cls.description, "capabilities": cls.capabilities, "builtin": cls.builtin, "auth": cls.auth,
                "fields": [f.public() for f in cls.fields], "status": "available"}


IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


def check_ident(value: str, what: str) -> str:
    if not IDENT_RE.match(value or ""):
        raise ConnectorError(f"{what} must be letters, digits and underscores only.")
    return value


def check_host(host: str) -> None:
    """Refuse cloud-metadata and link-local targets. Private networks stay allowed on purpose,
    because databases usually live there. The egress allow-list (FR-S2) is enforced at the network layer."""
    if not host:
        raise ConnectorError("Host is required.")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as e:
        raise ConnectorError(f"Cannot resolve host: {host}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise ConnectorError("That address is not allowed (link-local or metadata range).")


@dataclass
class PlannedConnector:
    kind: str
    label: str
    category: str
    wave: int
    note: str = ""
    capabilities: dict = field(default_factory=dict)

    def meta(self) -> dict:
        return {"kind": self.kind, "label": self.label, "category": self.category, "wave": self.wave,
                "description": self.note, "status": "planned", "fields": [], "capabilities": self.capabilities,
                "builtin": False, "backing": ""}
