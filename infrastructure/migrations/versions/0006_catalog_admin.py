"""Store review evidence and append-only administrative decisions."""
from alembic import op

revision = "0006_catalog_admin"
down_revision = "0005_users_sessions"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE SCHEMA review;
        GRANT USAGE ON SCHEMA review TO crate_app;

        CREATE TABLE review.candidates (
            mbid uuid PRIMARY KEY,
            run_id bigint NOT NULL REFERENCES music.import_runs,
            source_id bigint NOT NULL,
            title text NOT NULL,
            credit text,
            duration_ms integer,
            automatic text NOT NULL CHECK (automatic IN ('accepted','review','excluded')),
            evidence jsonb NOT NULL,
            isrcs text[] NOT NULL,
            UNIQUE (run_id, source_id)
        );
        CREATE TABLE review.candidate_artists (
            mbid uuid REFERENCES review.candidates,
            artist_id bigint REFERENCES music.artist_catalog,
            PRIMARY KEY (artist_id, mbid)
        );
        CREATE TABLE review.groups (
            mbid uuid PRIMARY KEY,
            run_id bigint NOT NULL REFERENCES music.import_runs,
            title text NOT NULL,
            credit text,
            category text NOT NULL
        );
        CREATE TABLE review.artist_groups (
            artist_id bigint REFERENCES music.artist_catalog,
            group_mbid uuid REFERENCES review.groups,
            collaboration boolean NOT NULL,
            PRIMARY KEY (artist_id, group_mbid)
        );
        CREATE TABLE review.editions (
            mbid uuid PRIMARY KEY,
            group_mbid uuid NOT NULL REFERENCES review.groups,
            title text NOT NULL,
            credit text,
            status text,
            dates jsonb NOT NULL,
            published boolean NOT NULL
        );
        CREATE INDEX ix_review_edition_group ON review.editions(group_mbid);
        CREATE TABLE review.positions (
            mbid uuid PRIMARY KEY,
            edition_mbid uuid NOT NULL REFERENCES review.editions,
            candidate_mbid uuid NOT NULL REFERENCES review.candidates,
            disc int NOT NULL,
            position int NOT NULL,
            number text,
            title text NOT NULL,
            credit text,
            duration_ms int,
            published boolean NOT NULL
        );
        CREATE INDEX ix_review_position_edition ON review.positions(edition_mbid,disc,position);
        CREATE INDEX ix_review_position_candidate ON review.positions(candidate_mbid);

        CREATE TABLE review.duplicate_pairs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            left_mbid uuid NOT NULL REFERENCES review.candidates,
            right_key text NOT NULL,
            right_mbid uuid,
            isrcs text[] NOT NULL,
            UNIQUE(left_mbid,right_key),
            CHECK (left_mbid IS DISTINCT FROM right_mbid)
        );
        CREATE INDEX ix_review_duplicate_right ON review.duplicate_pairs(right_mbid);

        CREATE TABLE review.events (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            scope text NOT NULL CHECK (scope IN
                ('admission','existence','artist','placement','duplicate_flag','duplicate','artist_progress','edition_progress','checkpoint','request')),
            target text NOT NULL,
            context text NOT NULL DEFAULT '',
            actor bigint NOT NULL REFERENCES game.users,
            at timestamptz NOT NULL DEFAULT clock_timestamp(),
            previous jsonb,
            value jsonb,
            comment text NOT NULL DEFAULT ''
        );
        CREATE INDEX ix_review_event_target ON review.events(scope,target,context,id DESC);
        CREATE VIEW review.latest AS
            SELECT DISTINCT ON (scope,target,context) *
            FROM review.events ORDER BY scope,target,context,id DESC;
        GRANT SELECT ON ALL TABLES IN SCHEMA review TO crate_app;
        GRANT INSERT ON review.events TO crate_app;
        GRANT USAGE ON SEQUENCE review.events_id_seq TO crate_app;
    """)


def downgrade():
    op.execute("DROP SCHEMA review CASCADE")
