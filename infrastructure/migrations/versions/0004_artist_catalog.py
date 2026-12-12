"""Track managed artists independently of their MusicBrainz identity."""

from alembic import op


revision = "0004_artist_catalog"
down_revision = "0003_catalog_writer"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE music.artists ADD COLUMN country_code text CHECK (country_code ~ '^[A-Z]{2}$')
    """)
    op.execute("""
        CREATE TABLE music.artist_aliases (
            artist_id bigint NOT NULL REFERENCES music.artists(id),
            name text NOT NULL CHECK (btrim(name) <> ''),
            source_snapshot_id bigint NOT NULL REFERENCES music.source_snapshots(id),
            PRIMARY KEY (artist_id, name)
        )
    """)
    op.execute("""
        CREATE TABLE music.artist_catalog (
            artist_id bigint PRIMARY KEY REFERENCES music.artists(id),
            source_snapshot_id bigint NOT NULL REFERENCES music.source_snapshots(id),
            import_status text NOT NULL DEFAULT 'not_imported'
                CHECK (import_status IN ('not_imported', 'imported')),
            review_status text NOT NULL DEFAULT 'not_started'
                CHECK (review_status IN ('not_started', 'pending_review', 'in_review', 'needs_correction', 'verified')),
            discography_run_id bigint REFERENCES music.import_runs(id),
            added_at timestamptz NOT NULL DEFAULT now(),
            CHECK (
                (import_status = 'imported' AND review_status <> 'not_started' AND discography_run_id IS NOT NULL)
                OR (import_status = 'not_imported' AND review_status = 'not_started' AND discography_run_id IS NULL)
            )
        )
    """)
    op.execute("""
        CREATE TABLE music.artist_catalog_candidates (
            candidate_key text PRIMARY KEY,
            requested_name text NOT NULL CHECK (btrim(requested_name) <> ''),
            source_snapshot_id bigint NOT NULL REFERENCES music.source_snapshots(id),
            match_status text NOT NULL CHECK (match_status IN ('matched', 'ambiguous', 'not_found', 'conflict')),
            artist_id bigint REFERENCES music.artist_catalog(artist_id),
            resolution_note text NOT NULL CHECK (btrim(resolution_note) <> ''),
            alternatives jsonb NOT NULL CHECK (jsonb_typeof(alternatives) = 'array'),
            CHECK (match_status <> 'matched' OR artist_id IS NOT NULL)
        )
    """)


def downgrade() -> None:
    op.drop_table("artist_catalog_candidates", schema="music")
    op.drop_table("artist_catalog", schema="music")
    op.drop_table("artist_aliases", schema="music")
    op.drop_column("artists", "country_code", schema="music")
