"""Derive the playable catalog from source evidence and the manual review journal."""
from alembic import op

revision = "0008_playable_catalog"
down_revision = "0007_review_tracklists"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE review.automated_catalog (
            artist_id bigint,
            mbid uuid,
            run_key text NOT NULL,
            evidence jsonb NOT NULL,
            placements jsonb NOT NULL,
            allow_automatic boolean NOT NULL,
            PRIMARY KEY (artist_id, mbid),
            FOREIGN KEY (artist_id, mbid) REFERENCES review.candidate_artists ON DELETE CASCADE
        );
        GRANT SELECT ON review.automated_catalog TO crate_app;

        CREATE VIEW review.playable_catalog AS
        WITH decisions AS MATERIALIZED (
            SELECT scope,target,context,value FROM review.latest WHERE value IS NOT NULL
        ), duplicate_blocks AS MATERIALIZED (
            SELECT endpoint.mbid
            FROM review.duplicate_pairs pair
            LEFT JOIN decisions verdict ON verdict.scope='duplicate' AND verdict.target=pair.id::text
            CROSS JOIN LATERAL (VALUES (pair.left_mbid), (pair.right_mbid)) endpoint(mbid)
            WHERE endpoint.mbid IS NOT NULL AND coalesce(verdict.value->>'decision','disputed')='disputed'
            UNION
            SELECT (value->>'member')::uuid FROM decisions
            WHERE scope='duplicate' AND value->>'decision'='duplicate'
        ), eligible AS (
            SELECT member.artist_id,member.mbid,auto.placements,auto.evidence,
                admission.value->>'decision'='approved' AS manual
            FROM review.candidate_artists member
            LEFT JOIN review.automated_catalog auto USING (artist_id,mbid)
            LEFT JOIN decisions admission ON admission.scope='admission' AND admission.target=member.mbid::text
            LEFT JOIN decisions existence ON existence.scope='existence' AND existence.target=member.mbid::text
            LEFT JOIN decisions author ON author.scope='artist' AND author.target=member.mbid::text
                AND author.context=member.artist_id::text
            LEFT JOIN decisions flag ON flag.scope='duplicate_flag' AND flag.target=member.mbid::text
            WHERE (admission.value->>'decision'='approved' OR
                  (admission.value IS NULL AND auto.allow_automatic))
              AND coalesce(existence.value->>'decision','') NOT IN ('rejected','disputed')
              AND coalesce(author.value->>'decision','') NOT IN ('rejected','disputed')
              AND flag.value IS NULL
              AND NOT EXISTS (SELECT 1 FROM duplicate_blocks blocked WHERE blocked.mbid=member.mbid)
        ), representations AS (
            SELECT candidate.artist_id,candidate.mbid AS recording_mbid,p.mbid AS track_mbid,
                e.mbid AS release_id,e.title AS release_title,p.title AS track_title,
                p.disc,p.position,p.duration_ms,
                CASE WHEN g.category IN ('album','ep','single') THEN g.category ELSE 'other' END AS kind,
                first_date.year,first_date.month,first_date.day,
                coalesce((candidate.placements->p.mbid::text->>'rank')::int,
                    CASE g.category WHEN 'album' THEN
                        CASE WHEN e.title ~* '\\m(deluxe|expanded|anniversary|bonus)\\M' THEN 1 ELSE 0 END
                        WHEN 'ep' THEN 2 WHEN 'single' THEN 3 ELSE 4 END) AS priority,
                coalesce(candidate.evidence->>'preferred_edition'=e.mbid::text,false) AS preferred,
                coalesce(placement.value->>'decision'='approved',false) AS confirmed_placement,
                coalesce(candidate.manual,false) AS manual
            FROM eligible candidate JOIN review.positions p ON p.candidate_mbid=candidate.mbid
            JOIN review.editions e ON e.mbid=p.edition_mbid
            JOIN review.groups g ON g.mbid=e.group_mbid
            JOIN review.artist_groups ag ON ag.group_mbid=g.mbid AND ag.artist_id=candidate.artist_id
            LEFT JOIN decisions placement ON placement.scope='placement' AND placement.target=p.mbid::text
                AND placement.context=candidate.artist_id::text
            LEFT JOIN LATERAL (
                SELECT d.year,d.month,d.day FROM jsonb_to_recordset(e.dates) AS d(year int,month int,day int)
                WHERE d.year IS NOT NULL ORDER BY d.year,d.month,d.day LIMIT 1
            ) first_date ON true
            WHERE e.status='Official'
              AND coalesce(placement.value->>'decision','') NOT IN ('rejected','disputed')
              AND (candidate.manual OR
                   jsonb_array_length(coalesce(candidate.placements->p.mbid::text->'discogs','[]')) > 0)
        ), selected AS (
            SELECT representations.*,first_value(track_mbid) OVER (
                PARTITION BY recording_mbid
                ORDER BY preferred DESC,priority,confirmed_placement DESC,
                    year NULLS LAST,month NULLS LAST,day NULLS LAST,release_id,disc,position,track_mbid
            ) AS primary_track
            FROM representations
        )
        SELECT r.artist_id,r.recording_mbid,r.track_mbid,r.release_id,r.release_title,r.track_title,
            r.kind,r.year,r.month,r.day,r.disc,r.position,r.duration_ms,r.manual
        FROM selected r WHERE r.track_mbid=r.primary_track;
        GRANT SELECT ON review.playable_catalog TO crate_app;
    """)


def downgrade():
    op.execute("DROP VIEW review.playable_catalog; DROP TABLE review.automated_catalog")
