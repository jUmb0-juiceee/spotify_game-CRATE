"""Create the normalized music catalog."""

from alembic import op


revision = "0002_music_catalog"
down_revision = "0001_create_schemas"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE music.source_snapshots (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            source_name text NOT NULL CHECK (btrim(source_name) <> ''),
            source_reference text,
            license text NOT NULL CHECK (btrim(license) <> ''),
            archive_format text NOT NULL CHECK (btrim(archive_format) <> ''),
            schema_version text NOT NULL CHECK (btrim(schema_version) <> ''),
            exported_at timestamptz,
            sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            CONSTRAINT uq_source_snapshot_hash UNIQUE (source_name, sha256)
        )
    """)
    op.execute("""
        CREATE TABLE music.import_runs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            source_snapshot_id bigint NOT NULL REFERENCES music.source_snapshots (id),
            selection_sha256 text NOT NULL CHECK (selection_sha256 ~ '^[0-9a-f]{64}$'),
            rule_version text NOT NULL CHECK (btrim(rule_version) <> ''),
            status text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'running', 'interrupted', 'failed', 'completed')),
            started_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz CHECK (finished_at >= started_at),
            counters jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(counters) = 'object'),
            checkpoints jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(checkpoints) = 'object')
        )
    """)
    op.execute("""
        CREATE INDEX ix_import_runs_resume
        ON music.import_runs (source_snapshot_id, selection_sha256, rule_version, id DESC)
    """)
    op.execute("""
        CREATE TABLE music.artists (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            name text NOT NULL CHECK (btrim(name) <> ''),
            artist_type text,
            disambiguation text
        )
    """)
    op.execute("""
        CREATE TABLE music.artist_credits (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            display_name text NOT NULL CHECK (btrim(display_name) <> '')
        )
    """)
    op.execute("""
        CREATE TABLE music.artist_credit_members (
            credit_id bigint NOT NULL REFERENCES music.artist_credits (id),
            position integer NOT NULL CHECK (position >= 0),
            artist_id bigint NOT NULL REFERENCES music.artists (id),
            credited_name text NOT NULL CHECK (btrim(credited_name) <> ''),
            join_phrase text NOT NULL DEFAULT '',
            PRIMARY KEY (credit_id, position)
        )
    """)
    op.execute("CREATE INDEX ix_credit_members_artist ON music.artist_credit_members (artist_id)")
    op.execute("""
        CREATE TABLE music.recordings (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            title text NOT NULL CHECK (btrim(title) <> ''),
            credit_id bigint NOT NULL REFERENCES music.artist_credits (id),
            duration_ms integer CHECK (duration_ms >= 0),
            is_video boolean,
            catalog_status text NOT NULL DEFAULT 'pending'
                CHECK (catalog_status IN ('pending', 'eligible', 'excluded', 'retired')),
            canonical_recording_id bigint,
            is_canonical boolean GENERATED ALWAYS AS (canonical_recording_id IS NULL) STORED,
            canonical_target_flag boolean GENERATED ALWAYS AS (true) STORED,
            CONSTRAINT uq_recordings_id_canonical UNIQUE (id, is_canonical),
            CONSTRAINT fk_recordings_canonical
                FOREIGN KEY (canonical_recording_id, canonical_target_flag)
                REFERENCES music.recordings (id, is_canonical) DEFERRABLE INITIALLY IMMEDIATE
        )
    """)
    op.execute("CREATE INDEX ix_recordings_credit ON music.recordings (credit_id)")
    op.execute("""
        CREATE INDEX ix_recordings_canonical ON music.recordings (canonical_recording_id)
        WHERE canonical_recording_id IS NOT NULL
    """)
    op.execute("""
        CREATE TABLE music.recording_artists (
            recording_id bigint NOT NULL REFERENCES music.recordings (id),
            artist_id bigint NOT NULL REFERENCES music.artists (id),
            role text NOT NULL DEFAULT 'unspecified'
                CHECK (role IN ('primary', 'featured', 'unspecified')),
            import_run_id bigint NOT NULL REFERENCES music.import_runs (id),
            evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object' AND evidence <> '{}'),
            PRIMARY KEY (recording_id, artist_id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_recording_artists_artist ON music.recording_artists (artist_id, recording_id)
    """)
    op.execute("""
        CREATE TABLE music.release_groups (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            title text NOT NULL CHECK (btrim(title) <> ''),
            credit_id bigint NOT NULL REFERENCES music.artist_credits (id),
            primary_type text
        )
    """)
    op.execute("CREATE INDEX ix_release_groups_credit ON music.release_groups (credit_id)")
    op.execute("""
        CREATE TABLE music.release_group_secondary_types (
            release_group_id bigint NOT NULL REFERENCES music.release_groups (id),
            secondary_type text NOT NULL CHECK (btrim(secondary_type) <> ''),
            PRIMARY KEY (release_group_id, secondary_type)
        )
    """)
    op.execute("""
        CREATE TABLE music.releases (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            release_group_id bigint NOT NULL REFERENCES music.release_groups (id),
            credit_id bigint NOT NULL REFERENCES music.artist_credits (id),
            title text NOT NULL CHECK (btrim(title) <> ''),
            release_status text
        )
    """)
    op.execute("CREATE INDEX ix_releases_group ON music.releases (release_group_id)")
    op.execute("CREATE INDEX ix_releases_credit ON music.releases (credit_id)")
    op.execute("""
        CREATE TABLE music.release_events (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            release_id bigint NOT NULL REFERENCES music.releases (id),
            territory_code text CHECK (btrim(territory_code) <> ''),
            release_year smallint CHECK (release_year BETWEEN 1 AND 9999),
            release_month smallint CHECK (release_month BETWEEN 1 AND 12),
            release_day smallint,
            CONSTRAINT ck_release_event_presence CHECK (
                release_year IS NOT NULL OR territory_code IS NOT NULL
            ),
            CONSTRAINT ck_release_event_date CHECK (
                (release_month IS NULL OR release_year IS NOT NULL)
                AND (
                    release_day IS NULL OR (
                        release_month IS NOT NULL AND release_day BETWEEN 1 AND
                        CASE
                            WHEN release_month IN (4, 6, 9, 11) THEN 30
                            WHEN release_month = 2 AND
                                (release_year % 400 = 0 OR
                                 (release_year % 4 = 0 AND release_year % 100 <> 0)) THEN 29
                            WHEN release_month = 2 THEN 28
                            ELSE 31
                        END
                    )
                )
            ),
            CONSTRAINT uq_release_event UNIQUE NULLS NOT DISTINCT
                (release_id, territory_code, release_year, release_month, release_day)
        )
    """)
    op.execute("""
        CREATE TABLE music.media (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            release_id bigint NOT NULL REFERENCES music.releases (id),
            position integer NOT NULL CHECK (position >= 1),
            title text,
            format text,
            CONSTRAINT uq_medium_position UNIQUE (release_id, position)
        )
    """)
    op.execute("""
        CREATE TABLE music.release_tracks (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            medium_id bigint NOT NULL REFERENCES music.media (id),
            recording_id bigint NOT NULL REFERENCES music.recordings (id),
            credit_id bigint NOT NULL REFERENCES music.artist_credits (id),
            position integer NOT NULL CHECK (position >= 0),
            track_number text NOT NULL CHECK (btrim(track_number) <> ''),
            title text NOT NULL CHECK (btrim(title) <> ''),
            duration_ms integer CHECK (duration_ms >= 0),
            CONSTRAINT uq_release_track_position UNIQUE (medium_id, position)
        )
    """)
    op.execute("CREATE INDEX ix_release_tracks_recording ON music.release_tracks (recording_id)")
    op.execute("CREATE INDEX ix_release_tracks_credit ON music.release_tracks (credit_id)")
    op.execute("""
        CREATE TABLE music.external_identifiers (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            source_snapshot_id bigint NOT NULL REFERENCES music.source_snapshots (id),
            identifier_type text NOT NULL,
            value text NOT NULL,
            state text NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'alias', 'retired')),
            artist_id bigint REFERENCES music.artists (id),
            credit_id bigint REFERENCES music.artist_credits (id),
            recording_id bigint REFERENCES music.recordings (id),
            release_group_id bigint REFERENCES music.release_groups (id),
            release_id bigint REFERENCES music.releases (id),
            release_track_id bigint REFERENCES music.release_tracks (id),
            entity_type text GENERATED ALWAYS AS (
                CASE
                    WHEN artist_id IS NOT NULL THEN 'artist'
                    WHEN credit_id IS NOT NULL THEN 'artist_credit'
                    WHEN recording_id IS NOT NULL THEN 'recording'
                    WHEN release_group_id IS NOT NULL THEN 'release_group'
                    WHEN release_id IS NOT NULL THEN 'release'
                    WHEN release_track_id IS NOT NULL THEN 'release_track'
                END
            ) STORED,
            entity_id bigint GENERATED ALWAYS AS (
                coalesce(artist_id, credit_id, recording_id, release_group_id, release_id, release_track_id)
            ) STORED,
            CONSTRAINT ck_external_identifier_target CHECK (
                num_nonnulls(artist_id, credit_id, recording_id, release_group_id, release_id, release_track_id) = 1
            ),
            CONSTRAINT ck_external_identifier_value CHECK (
                (identifier_type = 'mbid' AND
                    value ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
                OR (identifier_type = 'isrc' AND recording_id IS NOT NULL
                    AND state <> 'alias' AND value ~ '^[A-Z]{2}[A-Z0-9]{3}[0-9]{7}$')
            )
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_external_mbid ON music.external_identifiers (entity_type, value)
        WHERE identifier_type = 'mbid'
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_external_active_mbid ON music.external_identifiers (entity_type, entity_id)
        WHERE identifier_type = 'mbid' AND state = 'active'
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_external_recording_isrc ON music.external_identifiers (value, recording_id)
        WHERE identifier_type = 'isrc'
    """)
    op.execute("""
        CREATE INDEX ix_external_identifier_entity ON music.external_identifiers (entity_type, entity_id)
    """)
    op.execute("""
        CREATE TABLE music.catalog_review (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            import_run_id bigint NOT NULL REFERENCES music.import_runs (id),
            recording_id bigint REFERENCES music.recordings (id),
            artist_id bigint REFERENCES music.artists (id),
            reason_code text NOT NULL CHECK (btrim(reason_code) <> ''),
            source_reference jsonb NOT NULL CHECK (
                jsonb_typeof(source_reference) = 'object' AND source_reference <> '{}'
            ),
            evidence jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(evidence) = 'object'),
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX ix_catalog_review_run ON music.catalog_review (import_run_id, id)")
    op.execute("""
        CREATE TABLE music.catalog_review_decisions (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            review_id bigint NOT NULL REFERENCES music.catalog_review (id),
            decision text NOT NULL CHECK (decision IN ('accepted', 'excluded', 'reopened')),
            decided_by text NOT NULL CHECK (btrim(decided_by) <> ''),
            note text NOT NULL CHECK (btrim(note) <> ''),
            decided_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE INDEX ix_catalog_review_decisions_review ON music.catalog_review_decisions (review_id, id DESC)
    """)


def downgrade() -> None:
    for table in (
        "catalog_review_decisions",
        "catalog_review",
        "external_identifiers",
        "release_tracks",
        "media",
        "release_events",
        "releases",
        "release_group_secondary_types",
        "release_groups",
        "recording_artists",
        "recordings",
        "artist_credit_members",
        "artist_credits",
        "artists",
        "import_runs",
        "source_snapshots",
    ):
        op.drop_table(table, schema="music")
