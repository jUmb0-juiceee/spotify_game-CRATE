import os

import pytest
from sqlalchemy import create_engine, text

from game.backend.config import DatabaseSettings


@pytest.mark.integration
@pytest.mark.skipif(os.environ.get("CRATE_TEST_DATABASE") != "1", reason="local PostgreSQL required")
def test_schema_and_default_table_permissions() -> None:
    engine = create_engine(DatabaseSettings().database_url(user="crate_migrator"))
    try:
        with engine.connect() as connection:
            with connection.begin() as transaction:
                schemas = connection.execute(
                    text(
                        "SELECT nspname FROM pg_namespace "
                        "WHERE nspname IN ('music', 'game') ORDER BY nspname"
                    )
                ).scalars().all()
                assert schemas == ["game", "music"]
                connection.execute(text("CREATE TABLE music.crate_permission_probe (id integer)"))
                connection.execute(text("CREATE TABLE game.crate_permission_probe (id integer)"))
                privileges = connection.execute(
                    text(
                        """
                        SELECT has_table_privilege('crate_app', 'music.crate_permission_probe', 'SELECT'),
                               has_table_privilege('crate_app', 'music.crate_permission_probe', 'INSERT'),
                               has_table_privilege('crate_app', 'game.crate_permission_probe', 'INSERT'),
                               has_schema_privilege('crate_app', 'game', 'CREATE')
                        """
                    )
                ).one()
                assert privileges == (True, False, True, False)
                transaction.rollback()
    finally:
        engine.dispose()
