"""Import an Apache Ossie semantic model into NeoCortex.

An Ossie model describes business datasets (each one table), their fields (columns under business names),
relationships and metrics. NeoCortex lays that over what it read from the database itself: keys, row counts,
value codes and personal-data flags stay NeoCortex's, so access rules never depend on a model's output.
Everything imported is a draft until a person approves it."""
from __future__ import annotations

import re

import sqlglot
from sqlglot import exp

MAX_METRICS = 40


class OssieError(ValueError):
    pass


def _models(document: dict) -> list[dict]:
    """A file may hold one model at its root, or several under semantic_model."""
    if not isinstance(document, dict):
        return []
    return [m for m in document.get("semantic_model") or [document] if isinstance(m, dict)]


def _expression(item: dict) -> str:
    block = item.get("expression") or {}
    for dialect in block.get("dialects") or block.get("nonportable_dialects") or []:
        if dialect.get("expression"):
            return str(dialect["expression"]).strip()
    return ""


def _extension(item: dict) -> dict:
    for ext in item.get("custom_extensions") or item.get("nonportable_extensions") or []:
        data = ext.get("data") if isinstance(ext, dict) else None
        if isinstance(data, dict):
            return data
    return {}


def _title(item: dict) -> str:
    """The name a person would read: the original wording where the export kept it, else the identifier."""
    context = item.get("ai_context")
    synonyms = context.get("synonyms") if isinstance(context, dict) else None
    text = str(synonyms[0] if synonyms else item.get("name") or "")
    text = re.sub(r"\s*\([^()]*\.[^()]*\)$", "", text)          # "Order (database.schema.table)"
    text = " ".join(re.sub(r"[_\s]+", " ", text).split())
    return text[:1].upper() + text[1:]


def _plain_sql(sql: str, tables: dict[str, dict]) -> str:
    """NeoCortex adds schema names itself and refuses them in a query, so take them out of the engine's SQL."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except sqlglot.errors.SqlglotError:
        return sql
    for node in list(tree.find_all(exp.Table)) + list(tree.find_all(exp.Column)):
        name = node.name if isinstance(node, exp.Table) else node.table
        known = tables.get(str(name).lower())
        if node.args.get("db") and known and str(node.args["db"].name).lower() == known["schema"].lower():
            node.set("db", None)
            node.set("catalog", None)
    return tree.sql(dialect="postgres")


def _is_total(sql: str) -> bool:
    """A metric is one number for many rows. Per-row calculations, which the engine also lists, are not metrics."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except sqlglot.errors.SqlglotError:
        return False
    return (isinstance(tree, exp.Select) and len(tree.expressions) == 1 and not tree.args.get("group")
            and tree.expressions[0].find(exp.AggFunc) is not None and tree.find(exp.Window) is None)


def apply(documents: dict[str, dict], tables: dict[str, dict], joins: list[dict]) -> tuple[list[dict], str]:
    """Update `tables` and `joins` in place. Returns (metric ideas, a note saying what was imported).

    New joins carry match_pct None and `from_engine`, so the caller can check them against the data."""
    models = [m for name, doc in documents.items() if name.startswith("semantic_model") for m in _models(doc)]
    if not any(m.get("datasets") for m in models):
        raise OssieError("The Apache Ossie export holds no datasets.")
    described, renamed, added, metrics = set(), 0, 0, {}
    for model in models:
        table_of: dict[str, str] = {}                      # dataset name -> table
        column_of: dict[str, dict[str, str]] = {}          # dataset name -> {field name: column}
        # One table may appear as two concepts. The one with the most fields goes last, so it names the table.
        for dataset in sorted(model.get("datasets") or [], key=lambda d: len(d.get("fields") or [])):
            parts = str(dataset.get("source") or "").split(".")
            name = parts[-1].strip('"').lower()
            table = tables.get(name)
            if not table or (len(parts) > 1 and parts[-2].strip('"').lower() != table["schema"].lower()):
                continue
            table_of[dataset["name"]] = name
            columns = {c["name"].lower(): c for c in table["columns"]}
            fields = column_of.setdefault(dataset["name"], {})
            table["entity"] = _title(dataset)[:120] or table["entity"]
            if dataset.get("description"):
                table["description"] = str(dataset["description"]).strip()
                described.add(name)
            for field in dataset.get("fields") or []:
                extension = _extension(field)
                if extension.get("entity") == "sql_attribute":
                    if str(field.get("datatype")).lower() != "boolean" and extension.get("sql"):
                        metrics.setdefault(_title(field).lower(), (field, str(extension["sql"])))
                    continue
                column = columns.get(_expression(field).strip('"').lower())
                if not column:
                    continue
                fields[field["name"]] = column["name"]
                if field.get("description"):
                    column["description"] = str(field["description"]).strip()
                    column["business_name"] = _title(field)[:160]
                    renamed += 1
        known = {(j["from_table"], j["from_column"].lower(), j["to_table"], j["to_column"].lower()) for j in joins}
        for rel in model.get("relationships") or []:
            source, target = table_of.get(rel.get("from")), table_of.get(rel.get("to"))
            if not source or not target:
                continue
            left = [column_of[rel["from"]].get(c, c) for c in rel.get("from_columns") or []]
            right = [column_of[rel["to"]].get(c, c) for c in rel.get("to_columns") or []]
            if not left or len(left) != len(right):
                continue
            if not set(left) <= {c["name"] for c in tables[source]["columns"]} \
                    or not set(right) <= {c["name"] for c in tables[target]["columns"]}:
                continue
            key = (source, ", ".join(left).lower(), target, ", ".join(right).lower())
            if key in known:
                continue
            known.add(key)
            added += 1
            joins.append({"from_table": source, "from_column": ", ".join(left), "to_table": target,
                          "to_column": ", ".join(right), "cardinality": "many to one", "match_pct": None,
                          "confidence": "Medium", "evidence": "Found by the ontology engine.", "from_engine": True})
        for metric in model.get("metrics") or []:
            sql = _extension(metric).get("sql") or _expression(metric)
            if sql:
                metrics.setdefault(_title(metric).lower(), (metric, str(sql)))
    ideas = [{"name": _title(item), "sql": _plain_sql(sql, tables),
              "definition": str(item.get("description") or _title(item)).strip()}
             for item, sql in [m for m in metrics.values() if _is_total(m[1])][:MAX_METRICS]]
    note = (f"Imported from the Apache Ossie model: descriptions for {len(described)} tables and {renamed} columns, "
            f"{added} joins the database does not declare, and {len(ideas)} metric ideas.")
    return ideas, note
