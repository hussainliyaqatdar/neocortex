"""Set up the private ontology engine and the sample warehouse on this machine.

    python setup.py            fetch sources, write settings, load the sample warehouse, start the engine
    python setup.py load       reload the sample warehouse from scratch
    python setup.py stop       stop the containers (data is kept)

Needs Git and Docker. The NVIDIA key is copied from neocortex-app/.env and is never printed.
"""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / ".src"
ENV = HERE / ".env"                       # engine settings and passwords (git-ignored)
APP_LINK = HERE / "neocortex.env"         # what NeoCortex needs to reach the engine (git-ignored)
APP_ENV = HERE.parent / "neocortex-app" / ".env"

SOURCES = {   # pinned, so a rebuild gives the same engine
    "auto-ontology": ("https://github.com/NVIDIA/auto-ontology.git", "1ecfbc4752a5ff16ed52a4ae2ceab268b19ec08b"),
    "auto-ontology-eval": ("https://github.com/NVIDIA/auto-ontology-eval.git", "10e956becb644fa4e20baefa9ef5e5b8f21479bf"),
}
SAMPLE_DB = "wideworldimporters"
READER = "neocortex_ro"                   # SELECT only. NeoCortex and the engine both read the warehouse with it.
MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
ENDPOINT = "https://integrate.api.nvidia.com/v1"


def run(*args: str, stdin: bytes | None = None, quiet: bool = False) -> str:
    res = subprocess.run(args, input=stdin, capture_output=True, cwd=HERE)
    if res.returncode:
        sys.exit(f"Command failed: {' '.join(args[:6])}\n{res.stderr.decode(errors='replace')[-2000:]}")
    out = res.stdout.decode(errors="replace")
    if not quiet and out.strip():
        print(out.strip()[-1500:])
    return out


def read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def fetch() -> None:
    SRC.mkdir(exist_ok=True)
    for name, (url, commit) in SOURCES.items():
        target = SRC / name
        if not (target / ".git").exists():
            print(f"Fetching {name}")
            run("git", "clone", "-q", "-c", "core.autocrlf=false", url, str(target), quiet=True)
        run("git", "-C", str(target), "checkout", "-q", commit, quiet=True)


def write_settings() -> dict[str, str]:
    key = read_env(APP_ENV).get("NVIDIA_API_KEY") or os.getenv("NVIDIA_API_KEY", "")
    if not key:
        sys.exit("Add NVIDIA_API_KEY to neocortex-app/.env first.")
    old = read_env(ENV)
    pg = old.get("POSTGRES_PASSWORD") or secrets.token_hex(16)
    reader = old.get("SAMPLE_READER_PASSWORD") or secrets.token_hex(16)
    values = {
        "POSTGRES_USER": "postgres", "POSTGRES_PASSWORD": pg, "POSTGRES_DB": "auto_ontology",
        "POSTGRES_DATABASE": "auto_ontology", "SAMPLE_READER_PASSWORD": reader,
        "CONNECTION_STRINGS": f"postgresql://{READER}:{reader}@postgres:5432/{SAMPLE_DB}",
        "DEFAULT_MODELS_API_KEY": key, "DEFAULT_MODELS_ENDPOINT": ENDPOINT, "DEFAULT_MODELS_MODEL": MODEL,
        "EMBED_ENDPOINT": ENDPOINT, "EMBED_MODEL": "nvidia/nemotron-3.5-embed-1b",
        "RERANK_ENDPOINT": "https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-rerank-8b/reranking",
        "RERANK_MODEL": "nvidia/nemotron-3.5-rerank-8b",
        "SEMANTIC_COMPILATION_ENABLED": "true", "TABLE_SQL_ATTRIBUTES_ENABLED": "true",
        "LLM_MAX_INFLIGHT": "2", "SEMANTIC_LLM_MAX_INFLIGHT": "2",   # the free key has a low request limit
        "AUTH_SECRET": old.get("AUTH_SECRET") or secrets.token_hex(32), "APP_URL": "http://127.0.0.1:8000",
    }
    ENV.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    APP_LINK.write_text(
        "# Written by setup.py. NeoCortex reads this to reach the engine and the sample warehouse.\n"
        "ENGINE_URL=http://127.0.0.1:3001\n"
        f"WWI_DATABASE_URL=postgresql+psycopg://{READER}:{reader}@127.0.0.1:5434/{SAMPLE_DB}\n", encoding="utf-8")
    print("Settings written (engine/.env and engine/neocortex.env).")
    return values


def psql(sql: str | bytes, db: str = SAMPLE_DB, data: bytes | None = None) -> str:
    """Run SQL inside the database container. With `data`, the SQL is a COPY ... FROM STDIN."""
    base = ["docker", "compose", "exec", "-T", "postgres", "psql", "-q", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", db]
    if data is not None:
        return run(*base, "-c", str(sql), stdin=data, quiet=True)
    return run(*base, "-tA", stdin=sql.encode() if isinstance(sql, str) else sql, quiet=True)


def load_sample(env: dict[str, str], force: bool = False) -> None:
    run("docker", "compose", "up", "-d", "--wait", "postgres", quiet=True)
    exists = psql(f"SELECT 1 FROM pg_database WHERE datname = '{SAMPLE_DB}';", "auto_ontology").strip()
    loaded = exists and psql("SELECT 1 FROM pg_roles r, pg_namespace n WHERE r.rolname = 'neocortex_ro' "
                             "AND n.nspname = 'sales';").strip()
    if loaded and not force:
        print("The sample warehouse is already loaded.")
        return
    base = SRC / "auto-ontology-eval" / "datasets" / SAMPLE_DB
    psql(f"DROP DATABASE IF EXISTS {SAMPLE_DB} WITH (FORCE);", "auto_ontology")
    psql(f"CREATE DATABASE {SAMPLE_DB};", "auto_ontology")
    print("Creating tables")
    for name in ("01_schemas.sql", "02_sequences.sql", "03_tables.sql", "04_indexes.sql"):
        psql((base / "ddl" / name).read_bytes())
    files = sorted((base / "data").glob("*.csv"))
    for n, path in enumerate(files, 1):
        schema, table = (part.lower() for part in path.stem.split(".", 1))
        psql(f"COPY {schema}.{table} FROM STDIN WITH (FORMAT csv, HEADER true, NULL '\\N')", data=path.read_bytes())
        if n % 10 == 0 or n == len(files):
            print(f"Loaded {n} of {len(files)} tables")
    print("Adding keys and views")
    for name in ("05_fkeys.sql", "06_views.sql"):
        if (base / "ddl" / name).exists():
            psql((base / "ddl" / name).read_bytes())
    pw = env["SAMPLE_READER_PASSWORD"]          # hex only, so safe inside quotes
    psql(f"""
DO $$ BEGIN CREATE ROLE {READER} LOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$;
ALTER ROLE {READER} WITH LOGIN PASSWORD '{pw}' NOSUPERUSER NOCREATEDB NOCREATEROLE;
ALTER ROLE {READER} SET default_transaction_read_only = on;
DO $$ DECLARE s text; BEGIN
  FOR s IN SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema' LOOP
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO {READER}', s);
    EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO {READER}', s);
  END LOOP;
END $$;
""")
    count = psql("SELECT count(*) FROM information_schema.tables WHERE table_type = 'BASE TABLE' "
                 "AND table_schema NOT IN ('pg_catalog', 'information_schema');").strip()
    print(f"Sample warehouse ready: {count} tables, read-only user {READER}.")


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else "up"
    if command == "stop":
        run("docker", "compose", "stop")
        return
    fetch()
    env = write_settings()
    load_sample(env, force=command == "load")
    if command == "load":
        return
    print("Building and starting the engine. The first build takes several minutes.")
    run("docker", "build", "-q", "-t", "auto-ontology:base", str(SRC / "auto-ontology"), quiet=True)
    run("docker", "compose", "up", "-d", "--build", quiet=True)
    print("Engine started on http://127.0.0.1:3001 (this machine only).")


if __name__ == "__main__":
    main()
