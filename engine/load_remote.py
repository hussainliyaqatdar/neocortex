"""Copy the Wide World Importers sample into a Postgres you already run, such as the one on Render.

    neocortex-app\\.venv\\Scripts\\python.exe engine\\load_remote.py

It asks for the server's admin connection URL (typing is hidden, and nothing is saved; you can set
TARGET_DATABASE_URL instead). It makes a separate database for the sample, so your own data is not touched,
loads the sample, and creates a SELECT-only user. At the end it prints the one setting to add in Render.

Needs Git, and a database user that may create databases and roles. Use the External connection URL from the
Render dashboard when running this on your own computer.
"""
from __future__ import annotations

import argparse
import getpass
import os
import secrets
import sys

import psycopg
from psycopg import errors, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

import setup as engine_setup          # the pinned sample files, and the names shared with the local setup

READER = engine_setup.READER
MARKER = "NeoCortex sample warehouse (Wide World Importers)"     # only a database with this comment is ever dropped
LOCAL = ("localhost", "127.0.0.1", "::1")


def admin_conninfo(url: str) -> dict:
    url = url.strip()
    for old in ("postgresql+psycopg://", "postgres://"):
        if url.startswith(old):
            url = "postgresql://" + url[len(old):]
    info = conninfo_to_dict(url)
    if not info.get("host") or not info.get("user"):
        sys.exit("That does not look like a Postgres connection URL (postgresql://user:password@host/database).")
    if info["host"] not in LOCAL and "sslmode" not in info:
        info["sslmode"] = "require"
    info.setdefault("connect_timeout", "15")
    return info


def connect(info: dict, dbname: str, autocommit: bool = False) -> psycopg.Connection:
    try:
        return psycopg.connect(make_conninfo("", **{**info, "dbname": dbname}), autocommit=autocommit)
    except psycopg.OperationalError as e:
        hint = ""
        if ".render.com" not in info["host"] and info["host"].startswith("dpg-"):
            hint = "\nThat looks like Render's internal address, which only works inside Render. Use the External URL."
        sys.exit(f"Could not connect to {info['host']}: {str(e).strip()[:300]}{hint}")


def run_file(conn: psycopg.Connection, path) -> None:
    with conn.cursor() as cur:
        cur.execute(path.read_text(encoding="utf-8"))
    conn.commit()


def load_data(conn: psycopg.Connection, base) -> int:
    files = sorted((base / "data").glob("*.csv"))
    for n, path in enumerate(files, 1):
        schema, table = (part.lower() for part in path.stem.split(".", 1))
        query = sql.SQL("COPY {}.{} FROM STDIN WITH (FORMAT csv, HEADER true, NULL '\\N')").format(
            sql.Identifier(schema), sql.Identifier(table))
        with conn.cursor() as cur, cur.copy(query) as copy, open(path, "rb") as f:
            while chunk := f.read(1 << 20):
                copy.write(chunk)
        conn.commit()
        if n % 8 == 0 or n == len(files):
            print(f"  loaded {n} of {len(files)} tables")
    return len(files)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--name", default=engine_setup.SAMPLE_DB, help="database to create for the sample")
    ap.add_argument("--force", action="store_true", help="drop and reload the sample database if this script made it")
    ap.add_argument("--no-reader", action="store_true",
                    help="for a host that will not let this user create roles: use the same user, with the sample "
                         "database set to read-only for every session")
    args = ap.parse_args()

    url = os.getenv("TARGET_DATABASE_URL") or getpass.getpass("Admin connection URL for your Postgres (hidden): ")
    info = admin_conninfo(url)
    name = args.name
    if name == info.get("dbname"):
        sys.exit("Choose a different --name: the sample must not go into the database you connected to.")

    admin = connect(info, info.get("dbname") or "postgres", autocommit=True)
    print(f"Connected to {info['host']} as {info['user']}.")
    comment = None
    exists = admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
    if exists:
        row = admin.execute("SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s",
                            (name,)).fetchone()
        comment = row[0] if row else None
        if comment != MARKER:
            sys.exit(f"A database called '{name}' already exists and was not made by this script. "
                     "Nothing was changed. Use --name to pick another name.")

    reload = args.force or not exists
    if exists and not args.force:
        print(f"The sample database '{name}' already exists, so it is not loaded again.")
    if reload:
        engine_setup.fetch()
        base = engine_setup.SRC / "auto-ontology-eval" / "datasets" / engine_setup.SAMPLE_DB
        try:
            if exists:
                admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        except errors.InsufficientPrivilege:
            sys.exit("This database user may not create databases. Use Render's admin user, or create an empty "
                     f"database called '{name}' in the dashboard and run this again with --force.")
        admin.execute(sql.SQL("COMMENT ON DATABASE {} IS {}").format(sql.Identifier(name), sql.Literal(MARKER)))
        db = connect(info, name)
        print("Creating tables")
        for f in ("01_schemas.sql", "02_sequences.sql", "03_tables.sql", "04_indexes.sql"):
            run_file(db, base / "ddl" / f)
        print("Loading data (about 240 MB, this takes a few minutes)")
        load_data(db, base)
        print("Adding keys and views")
        for f in ("05_fkeys.sql", "06_views.sql"):
            if (base / "ddl" / f).exists():
                run_file(db, base / "ddl" / f)
        db.close()

    if args.no_reader:
        # No second user is possible here, so the sample database itself is made read-only for new sessions.
        # NeoCortex also only ever sends SELECT statements, so this is a second lock, not the only one.
        user, password = info["user"], info.get("password", "")
        admin.execute(sql.SQL("ALTER DATABASE {} SET default_transaction_read_only = on").format(sql.Identifier(name)))
        db = connect(info, name, autocommit=True)
        tables = db.execute("SELECT count(*) FROM information_schema.tables WHERE table_type = 'BASE TABLE' "
                            "AND table_schema NOT IN ('pg_catalog', 'information_schema')").fetchone()[0]
        db.close()
    else:
        user = READER
        # The read-only user. It is new on every run, so the password printed below is the one that works.
        password = secrets.token_hex(16)
        try:
            if not admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (READER,)).fetchone():
                admin.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(READER)))
            admin.execute(sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE").format(
                sql.Identifier(READER), sql.Literal(password)))
            admin.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(sql.Identifier(READER)))
        except errors.InsufficientPrivilege:
            sys.exit("This database user may not create roles, so the read-only user could not be made. "
                     "The sample is loaded. Nothing else was changed. Run this again with --no-reader to use "
                     "the same user with the sample database set to read-only instead.")
        admin.execute(sql.SQL("ALTER DATABASE {} RESET default_transaction_read_only").format(sql.Identifier(name)))   # an earlier --no-reader run
        admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(name), sql.Identifier(READER)))
        db = connect(info, name, autocommit=True)
        schemas = [r[0] for r in db.execute("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%' "
                                            "AND nspname <> 'information_schema'")]
        for s_ in schemas:
            db.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(s_), sql.Identifier(READER)))
            db.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(sql.Identifier(s_), sql.Identifier(READER)))
        tables = db.execute("SELECT count(*) FROM information_schema.tables WHERE table_type = 'BASE TABLE' "
                            "AND table_schema NOT IN ('pg_catalog', 'information_schema')").fetchone()[0]
        db.close()

    # Check it the way the app will use it: it can read, and it cannot write.
    reader = connect({**info, "user": user, "password": password}, name)
    seen = reader.execute("SELECT count(*) FROM sales.customers").fetchone()[0]
    reader.rollback()
    try:
        reader.execute("CREATE TABLE should_fail (x int)")
        sys.exit("The read-only user was able to write. Do not use it. Nothing was added to Render.")
    except errors.ReadOnlySqlTransaction:
        pass
    reader.close()

    port = info.get("port", "5432")
    ssl = f"?sslmode={info['sslmode']}" if "sslmode" in info else ""
    print(f"\nDone: {tables} tables in '{name}'. The sample connection sees {seen} customers and cannot write.")
    print("\nIn the Render dashboard, open your web service, then Environment, and add this setting:")
    print(f"WWI_DATABASE_URL=postgresql+psycopg://{user}:{password}@{info['host']}:{port}/{name}{ssl}")
    print("Then save, which redeploys. Clear this terminal afterwards. The password is shown only here.")


if __name__ == "__main__":
    main()
