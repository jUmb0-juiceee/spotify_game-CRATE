from alembic import context
from sqlalchemy import create_engine, pool

from game.backend.config import DatabaseSettings


database_url = DatabaseSettings().database_url(user="crate_migrator")


if context.is_offline_mode():
    context.configure(url=database_url, literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(database_url, poolclass=pool.NullPool, hide_parameters=True)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
