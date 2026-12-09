"""Phase 0 sandbox proof for model-written Python.

What this gives you: a separate process, an empty environment, an import allow-list, a minimal
set of builtins, a wall-clock timeout, and an output cap. On Linux it also sets CPU and memory
limits.

What it does NOT give you: real isolation. A determined attacker can escape restricted
builtins in CPython. Phase 1 moves execution into a container (gVisor or Firecracker) with no
network. The spike report states this plainly.
"""
from __future__ import annotations

import json
import subprocess
import sys

RUNNER = r'''
import sys, json, builtins, math, statistics
ALLOWED = {"math", "statistics", "json", "decimal", "fractions", "itertools", "functools", "collections"}
_real_import = builtins.__import__
def _guarded(name, *a, **k):
    if name.split(".")[0] not in ALLOWED:
        raise ImportError("import of '%s' is not allowed in the sandbox" % name)
    return _real_import(name, *a, **k)
_names = ("abs all any bool dict enumerate float int len list map max min print range round set sorted "
          "str sum tuple zip isinstance repr filter reversed pow divmod Exception ValueError "
          "ZeroDivisionError KeyError TypeError IndexError").split()
safe = {n: getattr(builtins, n) for n in _names}
safe["__import__"] = _guarded
payload = json.loads(sys.stdin.read())
code = payload.pop("__code__")
g = {"__builtins__": safe, "data": payload, "math": math, "statistics": statistics}
exec(compile(code, "<analysis>", "exec"), g)
'''

MAX_OUT = 20_000


def _limits():  # pragma: no cover - linux only
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
        resource.setrlimit(resource.RLIMIT_AS, (768 * 1024 * 1024, 768 * 1024 * 1024))
    except Exception:
        pass


def run_python(code: str, data: dict | None = None, timeout_s: float = 6.0) -> dict:
    payload = dict(data or {})
    payload["__code__"] = code
    kwargs = {}
    if sys.platform != "win32":
        kwargs["preexec_fn"] = _limits
    try:
        p = subprocess.run(
            [sys.executable, "-I", "-c", RUNNER],
            input=json.dumps(payload), capture_output=True, text=True, timeout=timeout_s,
            env={}, **kwargs,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Timed out after {timeout_s:.0f}s", "stdout": ""}
    out = (p.stdout or "")[:MAX_OUT]
    if p.returncode != 0:
        err = (p.stderr or "").strip().splitlines()
        return {"ok": False, "error": (err[-1] if err else "Failed")[:300], "stdout": out}
    return {"ok": True, "stdout": out, "error": None}
