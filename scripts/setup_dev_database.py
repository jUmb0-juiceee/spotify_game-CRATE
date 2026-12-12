"""Create and migrate the isolated local development database."""
import os
import subprocess
import sys
from pathlib import Path

import psycopg
from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from game.backend.config import DatabaseSettings


def main():
    settings = DatabaseSettings()
    url = settings.database_url(user="crate_migrator")
    name = "crate_dev_local"
    with psycopg.connect(host=url.host, port=url.port, dbname=url.database, user=url.username,
                         password=url.password, autocommit=True) as database:
        if not database.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            database.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    environment = os.environ | {"POSTGRES_DB": name}
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], env=environment, check=True)
    print("Development database crate_dev_local is ready.")


if __name__ == "__main__":
    main()
