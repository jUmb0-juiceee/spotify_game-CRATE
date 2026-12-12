"""Run the test suite against a disposable PostgreSQL container."""

import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql


ROOT = Path(__file__).resolve().parents[1]


def docker(*args, **kwargs):
    return subprocess.run(("docker", *args), check=True, text=True, **kwargs)


def wait_for_postgres(environment):
    for _ in range(50):
        try:
            with psycopg.connect(
                host=environment["POSTGRES_HOST"], port=environment["POSTGRES_PORT"],
                dbname=environment["POSTGRES_DB"], user=environment["POSTGRES_USER"],
                password=environment["POSTGRES_PASSWORD"], connect_timeout=1,
            ) as database:
                database.execute(sql.SQL("CREATE ROLE crate_app LOGIN PASSWORD {}").format(
                    sql.Literal(environment["POSTGRES_APP_PASSWORD"])
                ))
            return
        except psycopg.OperationalError:
            time.sleep(0.3)
    raise RuntimeError("Одноразовый экземпляр PostgreSQL не ответил")


def main():
    identifier = uuid4().hex[:12]
    container = f"crate-import-test-{identifier}"
    password = secrets.token_hex(24)
    environment = os.environ | {
        "POSTGRES_DB": f"crate_import_test_{identifier}",
        "POSTGRES_USER": "crate_migrator",
        "POSTGRES_PASSWORD": password,
        "POSTGRES_MIGRATOR_PASSWORD": password,
        "POSTGRES_APP_PASSWORD": secrets.token_hex(24),
        "POSTGRES_HOST": "127.0.0.1",
        "CRATE_TEST_IMPORT_DATABASE": "1",
        "CRATE_TEST_DATABASE": "1",
    }

    def python(*args):
        subprocess.run((sys.executable, "-m", *args), cwd=ROOT, env=environment, check=True)

    docker(
        "run", "-d", "--rm", "--name", container, "--tmpfs", "/var/lib/postgresql/data",
        "--publish", "127.0.0.1::5432", "-e", "POSTGRES_DB", "-e", "POSTGRES_USER",
        "-e", "POSTGRES_PASSWORD", "postgres:17-alpine", env=environment, stdout=subprocess.DEVNULL,
    )
    try:
        address = docker("port", container, "5432/tcp", capture_output=True).stdout.strip()
        environment["POSTGRES_PORT"] = address.rsplit(":", 1)[1]
        wait_for_postgres(environment)
        python("alembic", "upgrade", "head")
        python("alembic", "downgrade", "0002_music_catalog")
        python("alembic", "upgrade", "head")
        python("pytest", *sys.argv[1:])
    finally:
        docker("stop", container, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
