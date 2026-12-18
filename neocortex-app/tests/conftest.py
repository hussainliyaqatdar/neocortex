import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Test-only credentials. The server under test runs with its own throwaway app database.
PW = "Test-Passw0rd-xyz"
ADMIN, PM, SAM = "alex@demo.neocortex", "maya@demo.neocortex", "sam@demo.neocortex"
STAFF = "eng@neocortex.test"                     # NeoCortex's internal team
TMP = Path(tempfile.mkdtemp(prefix="nc_tests_"))
OUTBOX = TMP / "outbox"                          # no email service in tests: messages are written here
TEST_ENV = {
    "APP_DATABASE_URL": f"sqlite:///{(TMP / 'app.db').as_posix()}", "DEMO_USERS": "1", "DEMO_PASSWORD": PW,
    "SECRET_KEY": "test-secret-key-for-fernet", "RUNS_DIR": str(TMP / "runs"), "DEMO_PACE_S": "0",
    "GEMINI_API_KEY": "", "LANGFUSE_PUBLIC_KEY": "", "LANGFUSE_SECRET_KEY": "", "GRANOLA_API_KEY": "",
    "LLM_MODE": "fake", "ADMIN_EMAIL": "", "ADMIN_PASSWORD": "",
    "INTERNAL_ADMIN_EMAIL": STAFF, "INTERNAL_ADMIN_PASSWORD": PW, "MAIL_OUTBOX_DIR": str(OUTBOX),
    "RESEND_API_KEY": "", "SMTP_HOST": "", "MAIL_FROM": "", "PUBLIC_BASE_URL": "", "RENDER_EXTERNAL_URL": "",
    "RENDER": "", "APP_ENV": "", "LANGFUSE_TRACING_ENVIRONMENT": "",
    # tests never call a model service, the ontology engine or the sample warehouse
    "NVIDIA_API_KEY": "", "LLM_PROVIDER": "", "ENGINE_URL": "", "WWI_DATABASE_URL": "",
}
# In-process modules (unit tests) use the same throwaway database and key.
for k, v in TEST_ENV.items():
    os.environ[k] = v


class Api(httpx.Client):
    """httpx client that signs in and sends the CSRF header the API requires."""

    def __init__(self, base: str, email: str | None = None, password: str = PW):
        super().__init__(base_url=base, headers={"x-nc-csrf": "1"}, timeout=60)
        if email:
            r = self.post("/api/auth/login", json={"email": email, "password": password})
            assert r.status_code == 200, r.text

    def run(self, hypothesis: str, timeout: float = 60) -> dict:
        rid = self.post("/api/runs", json={"hypothesis": hypothesis}).json()["id"]
        end = time.time() + timeout
        while time.time() < end:
            d = self.get(f"/api/runs/{rid}").json()
            if d["status"] in ("done", "failed"):
                return d
            time.sleep(0.4)
        raise TimeoutError("run did not finish")


@pytest.fixture(scope="session")
def server():
    """Runs the real app on a free port in demo mode, so the scripted model can call back into it."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, **TEST_ENV, "PORT": str(port)}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=ROOT, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(80):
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
    p.wait(10)


def emailed_token(to: str, timeout: float = 5) -> str:
    """The set-password token from the newest message written for this address. The message is removed."""
    end = time.time() + timeout
    while time.time() < end:
        for f in sorted(OUTBOX.glob("*.eml"), reverse=True):
            text = f.read_text(encoding="utf-8")
            if text.startswith(f"To: {to}\n"):
                f.unlink()
                return text.split("/set-password#token=", 1)[1].split()[0]
        time.sleep(0.1)
    raise AssertionError(f"no email for {to}")


def join(server: str, admin_api: Api, email: str, name: str, role: str, password: str = PW) -> tuple[dict, Api]:
    """Invite someone, set their password from the emailed link, and sign them in."""
    r = admin_api.post("/api/admin/users", json={"email": email, "name": name, "role": role})
    assert r.status_code == 200, r.text
    web = Api(server)
    assert web.post("/api/auth/set-password", json={"token": emailed_token(email), "password": password}).status_code == 200
    return r.json(), Api(server, email, password)


@pytest.fixture(autouse=True)
def in_default_org(server):
    """Tests that call app code directly work inside the default organization, as a signed-in request would."""
    from app import orgs, tenancy
    with tenancy.use(orgs.default_id()):
        yield


@pytest.fixture(scope="session")
def staff(server):
    return Api(server, STAFF)


@pytest.fixture(scope="session")
def admin(server):
    return Api(server, ADMIN)


@pytest.fixture(scope="session")
def pm(server):
    return Api(server, PM)


@pytest.fixture(scope="session")
def sam(server):
    return Api(server, SAM)


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(TMP, ignore_errors=True)
