"""Built-in NovaCart demo warehouse (synthetic data in SQLite, or the DATA_DATABASE_URL database)."""
from __future__ import annotations

from .. import db
from ..config import settings
from .base import Connector


class DemoWarehouse(Connector):
    kind = "demo_warehouse"
    label = "NovaCart demo warehouse"
    category = "sql"
    backing = "sql_driver"
    builtin = True
    description = "Synthetic e-commerce data with a planted checkout problem. Always read-only."
    capabilities = {"rbac_introspection": False, "impersonation": False, "field_masking": True,
                    "incremental_sync": False}

    def test(self) -> dict:
        import time
        t = time.monotonic()
        counts = db.table_counts()
        return {"ok": True, "ms": int((time.monotonic() - t) * 1000), "warnings": [],
                "detail": f"{settings.data_dialect}. " + ", ".join(f"{k} {v:,}" for k, v in counts.items())}

    def schema(self):
        return db.reflect_schema()

    @property
    def dialect(self) -> str:
        return settings.data_dialect

    def home_schema(self) -> str:
        return "public" if settings.data_dialect == "postgres" else "main"

    def query(self, guarded_sql, max_rows, timeout_s, db_role=None):
        return db.run_readonly(guarded_sql, max_rows, timeout_s)
