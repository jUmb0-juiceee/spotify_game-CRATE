"""Create the game and music schemas."""

from alembic import op


revision = "0001_create_schemas"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA music")
    op.execute("CREATE SCHEMA game")
    op.execute("GRANT USAGE ON SCHEMA music, game TO crate_app")
    op.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA music GRANT SELECT ON TABLES TO crate_app")
    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA game "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO crate_app"
    )
    op.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA game GRANT USAGE ON SEQUENCES TO crate_app")


def downgrade() -> None:
    op.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA game REVOKE USAGE ON SEQUENCES FROM crate_app")
    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA game "
        "REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM crate_app"
    )
    op.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA music REVOKE SELECT ON TABLES FROM crate_app")
    op.execute("DROP SCHEMA game")
    op.execute("DROP SCHEMA music")
