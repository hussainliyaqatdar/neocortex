"""Wide World Importers, Microsoft's sample sales warehouse, running in the local Postgres that engine/setup.py starts.

It is the built-in demo warehouse when WWI_DATABASE_URL is set. It is read with a SELECT-only user."""
from __future__ import annotations

from sqlalchemy.engine import make_url

from ..config import settings
from .base import ConnectorError
from .postgres import Postgres


class WwiSample(Postgres):
    kind = "wwi_sample"
    label = "Wide World Importers (sample)"
    builtin = True
    description = "Microsoft's sample sales warehouse: customers, orders, invoices, purchasing and stock. Always read-only."
    capabilities = {"rbac_introspection": False, "impersonation": False, "field_masking": True,
                    "incremental_sync": False}
    fields = ()
    schemas = ("sales", "warehouse", "purchasing", "application")   # the website schema only holds views

    def _url(self):
        if not settings.wwi_database_url:
            raise ConnectorError("The sample warehouse is not set up on this server.")
        return make_url(settings.wwi_database_url).update_query_dict({"connect_timeout": "8"})

    @property
    def _schema(self) -> str:
        return "sales"

    def test(self) -> dict:
        res = super().test()
        if res["ok"]:
            res["detail"] = "Connected to the sample warehouse with a read-only user."
        return res
