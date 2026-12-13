"""Which organization the current request or analysis belongs to.

Connectors, metrics, uploads and the audit log are all read through this. With no organization set, those reads
return nothing and writes fail, so a forgotten scope shows too little rather than another organization's data.
The value follows the request into worker threads and tasks (contextvars)."""
from __future__ import annotations

import contextlib
from contextvars import ContextVar

_org: ContextVar[str | None] = ContextVar("nc_org", default=None)


def current() -> str | None:
    return _org.get()


def require() -> str:
    oid = _org.get()
    if not oid:
        raise RuntimeError("No organization in scope.")
    return oid


@contextlib.contextmanager
def use(org_id: str | None):
    token = _org.set(org_id)
    try:
        yield
    finally:
        _org.reset(token)
