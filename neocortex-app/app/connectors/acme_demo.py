"""ACME insurance demo warehouse (data.world benchmark data in SQLite). Added by an admin, never automatically."""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing

from .. import acme_demo, db as dbmod
from .base import Connector


class AcmeDemo(Connector):
    kind = "acme_demo"
    label = "ACME insurance demo warehouse"
    category = "sql"
    backing = "sql_driver"
    dialect = "sqlite"
    share_all_on_create = True
    description = "Demo: property and casualty insurance data (data.world benchmark) with synthetic app events. Read-only."
    capabilities = {"rbac_introspection": False, "impersonation": False, "field_masking": False,
                    "incremental_sync": False}

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(f"file:{acme_demo.ensure().as_posix()}?mode=ro", uri=True)

    def schema(self):
        with closing(self._connect()) as c:
            tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
            return {t: [{"name": r[1], "type": r[2]} for r in c.execute(f'PRAGMA table_info("{t}")')] for t in tables}

    def home_schema(self) -> str:
        return "main"

    def query(self, guarded_sql, max_rows, timeout_s, db_role=None):
        started = time.monotonic()
        with closing(self._connect()) as c:
            c.set_progress_handler(lambda: 1 if time.monotonic() > started + timeout_s else 0, 10000)
            cur = c.execute(guarded_sql)
            cols = [d[0] for d in cur.description or []]
            rows = cur.fetchmany(max_rows + 1)
        return {"columns": cols, "rows": [[dbmod._jsonable(v) for v in r] for r in rows[:max_rows]],
                "truncated": len(rows) > max_rows, "ms": int((time.monotonic() - started) * 1000)}

    def test(self) -> dict:
        t = time.monotonic()
        tables = self.schema()
        return {"ok": True, "ms": int((time.monotonic() - t) * 1000), "warnings": [],
                "detail": f"SQLite demo file. {len(tables)} tables."}
