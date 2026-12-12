"""Sandbox for model-written Python, including code mode (FR-A5): the script calls gateway functions,
and only what it prints goes back to the model.

What this gives you: a separate process, an empty environment, an import allow-list, a minimal
set of builtins, no private or frame attributes, a time budget and an output cap. On Linux it also
sets CPU and memory limits. The script has no handle on any source: a gateway function is a message
to the parent process, which applies policy, the SQL guard, masking and audit as usual.

What it does NOT give you: real isolation. A determined attacker can escape restricted builtins in
CPython. Moving execution into a container (gVisor or Firecracker) with no network is still to do.
"""
from __future__ import annotations

import ast
import json
import queue
import subprocess
import sys
import threading
import time

MARK = "@@nc@@"

RUNNER = r'''
import sys, json, builtins, math, statistics, io
MARK = "@@nc@@"
ALLOWED = {"math", "statistics", "json", "decimal", "fractions", "itertools", "functools", "collections"}
_real_import = builtins.__import__
_in, _out = sys.stdin, sys.stdout
def _guarded(name, *a, **k):
    if name.split(".")[0] not in ALLOWED:
        raise ImportError("import of '%s' is not allowed in the sandbox" % name)
    return _real_import(name, *a, **k)
def _send(msg):
    _out.write(MARK + json.dumps(msg) + "\n")
    _out.flush()
def _bridge(name):
    def call(*args, **kwargs):
        _send({"call": name, "args": list(args), "kwargs": kwargs})
        reply = json.loads(_in.readline())
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["result"]
    return call
_names = ("abs all any bool dict enumerate float int len list map max min print range round set sorted "
          "str sum tuple zip isinstance repr filter reversed pow divmod next iter Exception ValueError "
          "ZeroDivisionError KeyError TypeError IndexError RuntimeError").split()
safe = {n: getattr(builtins, n) for n in _names}
safe["__import__"] = _guarded
start = json.loads(_in.readline())
g = {"__builtins__": safe, "data": start["data"], "math": math, "statistics": statistics, "json": json}
for name in start["tools"]:
    g[name] = _bridge(name)
buf, error = io.StringIO(), None
sys.stdout = buf
try:
    exec(compile(start["code"], "<analysis>", "exec"), g)
except BaseException as e:
    error = "%s: %s" % (type(e).__name__, e)
sys.stdout = _out
_send({"done": True, "stdout": buf.getvalue()[:20000], "error": error[:300] if error else None})
'''

MAX_OUT = 20_000
_HIDDEN_PREFIXES = ("_", "f_", "gi_", "cr_", "ag_", "tb_", "co_")


def _unsafe(code: str) -> str | None:
    """Attribute names that are the usual way out of restricted builtins. A syntax error is left to the run."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr.startswith(_HIDDEN_PREFIXES):
            return f"Access to '{node.attr}' is not allowed in the sandbox."
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            return f"'{node.id}' is not allowed in the sandbox."
    return None


def _limits():  # pragma: no cover - linux only
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
        resource.setrlimit(resource.RLIMIT_AS, (768 * 1024 * 1024, 768 * 1024 * 1024))
    except Exception:
        pass


def run_python(code: str, data: dict | None = None, timeout_s: float = 6.0, tools: dict | None = None) -> dict:
    """tools: {name: function} the script may call. Arguments and results must be JSON-friendly.
    Time spent inside those functions does not count against the script's budget."""
    if (problem := _unsafe(code)):
        return {"ok": False, "error": problem, "stdout": ""}
    tools = tools or {}
    kwargs = {}
    if sys.platform != "win32":
        kwargs["preexec_fn"] = _limits
    p = subprocess.Popen([sys.executable, "-I", "-c", RUNNER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, env={}, **kwargs)
    lines: queue.Queue = queue.Queue()

    def pump():
        try:
            for line in p.stdout:
                lines.put(line)
        finally:
            lines.put(None)
    threading.Thread(target=pump, daemon=True).start()

    def send(obj):
        p.stdin.write(json.dumps(obj, default=str) + "\n")
        p.stdin.flush()

    budget = timeout_s
    try:
        send({"code": code, "data": data or {}, "tools": sorted(tools)})
        while True:
            started = time.monotonic()
            try:
                line = lines.get(timeout=max(budget, 0.01))
            except queue.Empty:
                return {"ok": False, "error": f"Timed out after {timeout_s:.0f}s", "stdout": ""}
            budget -= time.monotonic() - started
            if line is None:
                return {"ok": False, "error": "The script stopped unexpectedly (it may have run out of memory).", "stdout": ""}
            if not line.startswith(MARK):
                continue
            msg = json.loads(line[len(MARK):])
            if msg.get("done"):
                out = msg.get("stdout") or ""
                return {"ok": not msg.get("error"), "error": msg.get("error"), "stdout": out[:MAX_OUT]}
            fn = tools.get(msg.get("call"))
            try:
                if not fn:
                    raise ValueError("That function is not available.")
                send({"result": fn(*msg.get("args", []), **msg.get("kwargs", {}))})
            except Exception as e:  # noqa: BLE001 - the script sees it as an exception and can carry on
                send({"error": str(e)[:300]})
    except (BrokenPipeError, OSError, ValueError) as e:
        return {"ok": False, "error": f"The sandbox failed: {type(e).__name__}", "stdout": ""}
    finally:
        if p.poll() is None:
            p.kill()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            pass
