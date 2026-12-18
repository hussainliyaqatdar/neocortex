"""Importing the engine's Apache Ossie export, and choosing the model service."""
from __future__ import annotations

import copy

import pytest

from app import ossie
from app.config import Settings


def _column(name: str) -> dict:
    return {"name": name, "business_name": name.title(), "description": ""}


TABLES = {
    "orders": {"schema": "sales", "entity": "Order", "description": "rule text",
               "columns": [_column("orderid"), _column("customerid"), _column("orderdate")]},
    "customers": {"schema": "sales", "entity": "Customer", "description": "rule text",
                  "columns": [_column("customerid"), _column("customername")]},
}


def _field(name: str, column: str, **extra) -> dict:
    return {"name": name, "expression": {"nonportable_dialects": [{"dialect": "ANSI_SQL", "expression": column}]}, **extra}


DOCUMENTS = {"semantic_model.yaml": {
    "version": "0.3.0.dev0", "name": "shop",
    "datasets": [
        {"name": "sales_order", "source": "shop.sales.orders", "description": "An order a customer placed.",
         "ai_context": {"synonyms": ["Sales Order"]},
         "fields": [_field("order_number", "orderid", description="Identifies the order."),
                    _field("buyer", "customerid"),
                    {"name": "order_count", "ai_context": {"synonyms": ["Order count"]}, "description": "Orders placed.",
                     "nonportable_extensions": [{"vendor_name": "NVIDIA_AUTO_ONTOLOGY", "data": {
                         "entity": "sql_attribute", "sql": "SELECT COUNT(sales.orders.orderid) FROM sales.orders"}}]},
                    {"name": "order_age", "description": "Days since the order.",
                     "nonportable_extensions": [{"vendor_name": "NVIDIA_AUTO_ONTOLOGY", "data": {
                         "entity": "sql_attribute", "sql": "SELECT CURRENT_DATE - orderdate FROM sales.orders"}}]}]},
        {"name": "customer", "source": "shop.sales.customers", "fields": [_field("customer_key", "customerid")]},
        {"name": "ghost", "source": "shop.sales.nothing"},
    ],
    "relationships": [{"name": "r1", "from": "sales_order", "to": "customer",
                       "from_columns": ["buyer"], "to_columns": ["customer_key"]},
                      {"name": "r2", "from": "sales_order", "to": "ghost", "from_columns": ["buyer"], "to_columns": ["x"]}],
}}


def test_import_lays_the_model_over_what_was_read():
    tables, joins = copy.deepcopy(TABLES), []
    ideas, note = ossie.apply(copy.deepcopy(DOCUMENTS), tables, joins)
    orders = tables["orders"]
    assert orders["entity"] == "Sales Order"
    assert orders["description"] == "An order a customer placed."
    assert orders["columns"][0] == {"name": "orderid", "business_name": "Order number",
                                    "description": "Identifies the order."}
    assert tables["customers"]["description"] == "rule text"          # the model said nothing
    assert [(j["from_column"], j["to_table"], j["to_column"]) for j in joins] == [("customerid", "customers", "customerid")]
    assert joins[0]["from_engine"]
    assert [i["name"] for i in ideas] == ["Order count"]             # the per-row calculation is not a metric
    assert "sales." not in ideas[0]["sql"].lower()
    assert "1 joins" in note


def test_import_does_not_repeat_a_declared_join():
    joins = [{"from_table": "orders", "from_column": "customerid", "to_table": "customers", "to_column": "customerid"}]
    ossie.apply(copy.deepcopy(DOCUMENTS), copy.deepcopy(TABLES), joins)
    assert len(joins) == 1


def test_import_refuses_an_empty_export():
    with pytest.raises(ossie.OssieError):
        ossie.apply({"semantic_model.yaml": {"name": "shop"}}, copy.deepcopy(TABLES), [])


def test_an_nvidia_key_selects_nvidia(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_API_KEY", "other-key")
    monkeypatch.setenv("LLM_PROVIDER", "")
    monkeypatch.setenv("LLM_MODE", "auto")
    s = Settings()
    assert (s.llm_provider, s.llm_api_key, s.llm_mode) == ("nvidia", "test-key", "live")
    assert "nvidia" in s.llm_base_url and s.llm_model.startswith("nvidia/")
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    assert Settings().llm_api_key == "other-key"
