"""Column summaries from a table's own rows, so a model can draft descriptions without seeing the rows.

The rows come from a query on the warehouse, or from an export a steward uploads for that table. Only the
first SAMPLE_ROWS rows are used, and each column is summarised here: type, how often it is filled, how many
different values it has, the range, and the labels of a category column. Raw rows never go into a model
prompt (PRD FR-A5), and values are withheld for columns that look like personal data."""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass

from .redact import redactor

SAMPLE_ROWS = 100
MAX_LABELS = 12          # a column with more different values than this is not treated as a category
MAX_LABEL_LEN = 40

_NUMBER = re.compile(r"-?\d+(\.\d+)?")
_DATE = re.compile(r"(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4})([ T]\d{1,2}:\d{2}.*)?")
_FLAGS = {"true", "false", "yes", "no", "y", "n", "t", "f", "0", "1"}
_PERSONAL = {"email", "phone", "mobile", "ssn", "dob", "birth", "birthdate", "birthday", "passport", "address", "iban",
             "surname", "firstname", "lastname", "fullname"}
_WITHHOLD = _PERSONAL | {"name", "contact", "owner", "manager", "rep", "agent", "street", "zip", "postcode", "ip", "card"}


@dataclass
class Sample:
    schema: str
    table: str
    rows: int                   # data rows used
    summary: str                # what the model reads
    columns: list[str]          # catalog columns found in the file
    pii: set[str]               # columns that hold personal data
    unknown: list[str]          # headers in the file that are not columns of the table
    missing: list[str]          # columns of the table that are not in the file


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def _words(s: str) -> set[str]:
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    return set(re.findall(r"[a-z0-9]+", spaced.lower())) | {_key(s)}


def _header(rows: list[list[str]]) -> int | None:
    return next((i for i, row in enumerate(rows[:10]) if any(row)), None)


def fits(rows: list[list[str]], cat: dict) -> dict[tuple[str, str], int]:
    """The tables these headers could be an export of, each with the number of columns they share."""
    i = _header(rows)
    names = {_key(h) for h in rows[i] if _key(h)} if i is not None else set()
    out = {}
    for schema, tables in cat.items():
        for table, cols in tables.items():
            columns = {_key(c["name"]) for c in cols}
            hit = len(names & columns)
            if names and hit >= min(2, len(columns)) and hit / len(names) >= 0.6:
                out[(schema, table)] = hit
    return out


def looks_like_data(rows: list[list[str]]) -> bool:
    """Rows of records, as opposed to a hand-written dictionary, which is all text. Used to keep such rows
    away from the model when they match no table."""
    i = _header(rows)
    if i is None:
        return False
    body = [r for r in rows[i + 1:] if any(r)][:SAMPLE_ROWS]
    if len(body) < 5:
        return False
    for j in range(len(rows[i])):
        values = [r[j] for r in body if j < len(r) and r[j]]
        if len(values) < 5:
            continue
        if values == [str(n) for n in range(1, len(values) + 1)]:        # a numbering column
            continue
        if sum(bool(_NUMBER.fullmatch(v) or _DATE.fullmatch(v)) for v in values) >= 0.9 * len(values):
            return True
    return False


def json_sheets(source: str) -> list[tuple[str, list[list[str]]]]:
    """A JSON list of records, as one sheet."""
    try:
        data = json.loads(source)
    except (ValueError, RecursionError):
        return []
    if not (isinstance(data, list) and data and all(isinstance(r, dict) for r in data[:SAMPLE_ROWS])):
        return []
    head = data[:SAMPLE_ROWS]
    keys = list(dict.fromkeys(k for r in head for k in r))
    return [("", [keys] + [["" if r.get(k) is None else str(r.get(k)) for k in keys] for r in head])]


def _describe(name: str, sql_type: str, values: list[str], total: int) -> tuple[str, bool]:
    """One summary line for a column, and whether it holds personal data."""
    words = _words(name)
    personal = bool(words & _PERSONAL) or any(redactor.text(v) != v for v in values)
    withhold = personal or bool(words & _WITHHOLD)
    distinct = Counter(values)
    lower = {v.lower() for v in distinct}
    if not values:
        kind = "empty"
    elif lower <= _FLAGS and len(lower) <= 2:
        kind = "yes/no flag"
    elif all(_NUMBER.fullmatch(v) for v in values):
        kind = "decimal number" if any("." in v for v in values) else "whole number"
    elif all(_DATE.fullmatch(v) for v in values):
        kind = "date or time"
    else:
        kind = "text"
    parts = [kind, f"filled in {len(values)} of {total} rows", f"{len(distinct)} different values"]
    if withhold:
        parts.append("values withheld")
    elif values:
        category = len(distinct) <= MAX_LABELS and len(distinct) * 2 <= len(values)
        labels = [v for v, n in distinct.most_common() if n > 1 and len(v) <= MAX_LABEL_LEN]     # never one-off values
        if category and labels:
            parts.append("values include: " + "; ".join(labels))
        if kind.endswith("number"):
            parts.append(f"range {min(values, key=float)} to {max(values, key=float)}")
        elif kind == "date or time" and all(v[:4].isdigit() for v in values):
            parts.append(f"from {min(values)[:10]} to {max(values)[:10]}")
        elif kind == "text" and not category:
            parts.append(f"about {sum(map(len, values)) // len(values)} characters long")
    return f"- {name} ({sql_type}): " + "; ".join(parts), personal


def summarise(schema: str, table: str, rows: list[list[str]], columns: list[dict]) -> Sample:
    i = _header(rows)
    header = rows[i]
    body = [r for r in rows[i + 1:] if any(r)][:SAMPLE_ROWS]
    known = {_key(c["name"]): c for c in columns}
    lines, found, pii, unknown = [], [], set(), []
    for j, h in enumerate(header):
        col = known.get(_key(h))
        if not col:
            if h:
                unknown.append(h)
            continue
        if col["name"] in found:
            continue
        line, personal = _describe(col["name"], str(col.get("type") or "unknown"),
                                   [r[j] for r in body if j < len(r) and r[j]], len(body))
        lines.append(line)
        found.append(col["name"])
        if personal:
            pii.add(col["name"])
    summary = f"Table {schema}.{table}. Summary of each column over the first {len(body)} rows:\n" + "\n".join(lines)
    return Sample(schema, table, len(body), summary, found, pii, unknown,
                  [c["name"] for c in columns if c["name"] not in found])
