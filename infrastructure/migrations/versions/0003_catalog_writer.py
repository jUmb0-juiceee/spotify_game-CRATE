"""Provision the local catalog writer capability and the import identity."""

from alembic import op


revision = "0003_catalog_writer"
down_revision = "0002_music_catalog"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'crate_catalog_writer') THEN
                CREATE ROLE crate_catalog_writer NOLOGIN;
            END IF;
        END
        $$
    """)
    op.execute("GRANT USAGE ON SCHEMA music TO crate_catalog_writer")
    op.execute("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA music TO crate_catalog_writer")
    op.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA music TO crate_catalog_writer")
    op.execute("""
        ALTER DEFAULT PRIVILEGES IN SCHEMA music
        GRANT SELECT, INSERT, UPDATE ON TABLES TO crate_catalog_writer
    """)
    op.execute("""
        ALTER DEFAULT PRIVILEGES IN SCHEMA music GRANT USAGE ON SEQUENCES TO crate_catalog_writer
    """)
    op.create_unique_constraint(
        "uq_import_run_profile", "import_runs",
        ["source_snapshot_id", "selection_sha256", "rule_version"], schema="music",
    )


def downgrade() -> None:
    op.drop_constraint("uq_import_run_profile", "import_runs", type_="unique", schema="music")
    op.execute("""
        ALTER DEFAULT PRIVILEGES IN SCHEMA music REVOKE USAGE ON SEQUENCES FROM crate_catalog_writer
    """)
    op.execute("""
        ALTER DEFAULT PRIVILEGES IN SCHEMA music
        REVOKE SELECT, INSERT, UPDATE ON TABLES FROM crate_catalog_writer
    """)
    op.execute("REVOKE USAGE ON ALL SEQUENCES IN SCHEMA music FROM crate_catalog_writer")
    op.execute("REVOKE SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA music FROM crate_catalog_writer")
    op.execute("REVOKE USAGE ON SCHEMA music FROM crate_catalog_writer")
