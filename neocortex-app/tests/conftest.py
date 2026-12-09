import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# Unit tests must never reach a real model or Langfuse.
for k in ("GEMINI_API_KEY", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "GRANOLA_API_KEY", "ACCESS_CODE", "LLM_MODE"):
    os.environ.pop(k, None)


@pytest.fixture(scope="session")
def server():
    """Runs the real app on a free port in demo mode, so the scripted model can call back into it."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "PORT": str(port), "DEMO_PACE_S": "0", "RUNS_DIR": str(ROOT / "runs_test")}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=ROOT, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(60):
        try:
            if httpx.get(base + "/api/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.5)
    else:
        p.kill()
        raise RuntimeError("server did not start")
    yield base
    p.terminate()


def run_and_wait(base: str, hypothesis: str, role: str = "pm", timeout: float = 60) -> dict:
    rid = httpx.post(base + "/api/runs", json={"hypothesis": hypothesis, "role": role}).json()["id"]
    end = time.time() + timeout
    while time.time() < end:
        d = httpx.get(f"{base}/api/runs/{rid}").json()
        if d["status"] in ("done", "failed"):
            return d
        time.sleep(0.4)
    raise TimeoutError("run did not finish")
