"""Share logical releases and live recording decisions between catalog modes."""
from alembic import op

revision = "0009_catalog_workspace"
down_revision = "0008_playable_catalog"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE review.source_credits (
            kind text NOT NULL CHECK (kind IN ('group','edition','recording','track')),
            mbid uuid NOT NULL,
            artists uuid[] NOT NULL,
            origin text NOT NULL CHECK (origin IN ('snapshot','musicbrainz','manual')),
            PRIMARY KEY (kind,mbid)
        );
        CREATE TABLE review.group_links (
            member uuid PRIMARY KEY REFERENCES review.groups,
            representative uuid NOT NULL REFERENCES review.groups,
            automatic boolean NOT NULL,
            evidence text NOT NULL,
            CHECK (member<>representative OR NOT automatic)
        );
        CREATE TABLE review.supplements (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            artist_id bigint NOT NULL REFERENCES music.artist_catalog,
            actor bigint NOT NULL REFERENCES game.users,
            source text NOT NULL,
            source_key text NOT NULL,
            payload jsonb NOT NULL,
            imported_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE(artist_id,source_key)
        );
        CREATE SEQUENCE review.supplement_recording_id START WITH -1 INCREMENT BY -1;
        ALTER VIEW review.playable_catalog RENAME TO playable_v81;

        CREATE VIEW review.catalog_editions AS
        SELECT e.mbid AS edition_id,g.mbid AS source_group,coalesce(l.representative,g.mbid) AS group_id,
               root.title AS group_title,root.credit AS group_credit,g.category,
               e.title AS edition_title,e.status,e.complete,e.dates,e.credit
        FROM review.editions e JOIN review.groups g ON g.mbid=e.group_mbid
        LEFT JOIN review.group_links l ON l.member=g.mbid
        JOIN review.groups root ON root.mbid=coalesce(l.representative,g.mbid);

        CREATE VIEW review.catalog_slots AS
        SELECT ca.artist_id,ca.mbid AS recording_mbid,p.mbid AS track_mbid,
               e.*,p.title AS track_title,p.duration_ms,p.disc,p.position,
               (CASE WHEN g_credit.artists IS NULL AND e_credit.artists IS NULL
                   THEN EXISTS (SELECT 1 FROM review.artist_groups ag WHERE ag.artist_id=ca.artist_id
                                AND ag.group_mbid=e.source_group AND NOT ag.collaboration)
                   ELSE x.value::uuid=ANY(coalesce(g_credit.artists,'{}') || coalesce(e_credit.artists,'{}'))
               END) IS NOT TRUE AS guest,
               (x.value::uuid=ANY(r_credit.artists) AND x.value::uuid=ANY(t_credit.artists)) AS exact_credit
        FROM review.candidate_artists ca
        JOIN review.positions p ON p.candidate_mbid=ca.mbid
        JOIN review.catalog_editions e ON e.edition_id=p.edition_mbid
        LEFT JOIN music.external_identifiers x ON x.entity_type='artist' AND x.identifier_type='mbid'
            AND x.state='active' AND x.artist_id=ca.artist_id
        LEFT JOIN review.source_credits g_credit ON g_credit.kind='group' AND g_credit.mbid=e.source_group
        LEFT JOIN review.source_credits e_credit ON e_credit.kind='edition' AND e_credit.mbid=e.edition_id
        LEFT JOIN review.source_credits r_credit ON r_credit.kind='recording' AND r_credit.mbid=ca.mbid
        LEFT JOIN review.source_credits t_credit ON t_credit.kind='track' AND t_credit.mbid=p.mbid;

        CREATE VIEW review.catalog_duplicates AS
        SELECT endpoint.mbid,pair.id AS pair_id
        FROM review.duplicate_pairs pair
        LEFT JOIN review.latest verdict ON verdict.scope='duplicate' AND verdict.target=pair.id::text
        CROSS JOIN LATERAL (VALUES (pair.left_mbid), (pair.right_mbid)) endpoint(mbid)
        WHERE endpoint.mbid IS NOT NULL AND coalesce(verdict.value->>'decision','disputed')='disputed'
        UNION ALL
        SELECT (value->>'member')::uuid,target::bigint FROM review.latest
        WHERE scope='duplicate' AND value->>'decision'='duplicate';

        CREATE VIEW review.playable_catalog AS
        WITH decisions AS MATERIALIZED (
            SELECT scope,target,context,value FROM review.latest WHERE value IS NOT NULL
        ), duplicates AS MATERIALIZED (SELECT DISTINCT mbid FROM review.catalog_duplicates),
        candidates AS MATERIALIZED (
            SELECT ca.artist_id,ca.mbid,auto.placements,auto.evidence,
                coalesce(admission.value->>'decision'='approved',false) AS manual
            FROM review.candidate_artists ca
            LEFT JOIN review.automated_catalog auto USING (artist_id,mbid)
            LEFT JOIN decisions admission ON admission.scope='admission' AND admission.target=ca.mbid::text
            LEFT JOIN decisions existence ON existence.scope='existence' AND existence.target=ca.mbid::text
            LEFT JOIN decisions author ON author.scope='artist' AND author.target=ca.mbid::text
                AND author.context=ca.artist_id::text
            LEFT JOIN decisions flag ON flag.scope='duplicate_flag' AND flag.target=ca.mbid::text
            LEFT JOIN duplicates duplicate ON duplicate.mbid=ca.mbid
            WHERE (admission.value->>'decision'='approved' OR (admission.value IS NULL AND auto.allow_automatic))
              AND coalesce(existence.value->>'decision','') NOT IN ('rejected','disputed')
              AND coalesce(author.value->>'decision','') NOT IN ('rejected','disputed')
              AND flag.value IS NULL AND duplicate.mbid IS NULL
        ), options AS (
            SELECT s.*,c.manual,date.year,date.month,date.day,
                row_number() OVER (PARTITION BY s.artist_id,s.recording_mbid ORDER BY
                    s.guest,
                    coalesce(c.evidence->>'preferred_edition'=s.edition_id::text,false) DESC,
                    coalesce((c.placements->s.track_mbid::text->>'rank')::int,
                        CASE s.category WHEN 'album' THEN
                            CASE WHEN s.edition_title ~* '(deluxe|expanded|anniversary|bonus)' THEN 1 ELSE 0 END
                            WHEN 'ep' THEN 2 WHEN 'single' THEN 3 ELSE 4 END),
                    date.year,date.month,date.day,s.edition_id,s.disc,s.position,s.track_mbid) AS preference
            FROM candidates c JOIN review.catalog_slots s ON s.artist_id=c.artist_id AND s.recording_mbid=c.mbid
            LEFT JOIN decisions decision ON decision.scope='placement' AND decision.target=s.track_mbid::text
                AND decision.context=s.artist_id::text
            LEFT JOIN LATERAL (
                SELECT d.year,d.month,d.day FROM jsonb_to_recordset(s.dates) AS d(year int,month int,day int)
                WHERE d.year IS NOT NULL ORDER BY d.year,d.month,d.day LIMIT 1
            ) date ON true
            WHERE s.status='Official'
              AND coalesce(decision.value->>'decision','') NOT IN ('rejected','disputed')
              AND (c.manual AND (s.exact_credit IS DISTINCT FROM false OR decision.value->>'decision'='approved')
                   OR jsonb_array_length(coalesce(c.placements->s.track_mbid::text->'discogs','[]')) > 0)
        )
        SELECT artist_id,recording_mbid,track_mbid,group_id AS release_id,group_title AS release_title,track_title,
               CASE WHEN category IN ('album','ep','single') THEN category ELSE 'other' END AS kind,
               year,month,day,disc,position,duration_ms,manual,guest,edition_id,group_credit
        FROM options WHERE preference=1;

        CREATE VIEW review.catalog_status AS
        WITH admitted AS MATERIALIZED (
            SELECT recording_mbid,bool_or(manual) AS manual FROM review.playable_catalog GROUP BY recording_mbid
        ), excluded AS (
            SELECT m.mbid FROM review.automated_catalog m GROUP BY m.mbid
            HAVING bool_and(m.evidence->>'metadata_decision'='exclude')
        )
        SELECT c.mbid,d.id AS version,
            CASE WHEN a.recording_mbid IS NOT NULL THEN 'admitted'
                 WHEN d.value->>'decision'='rejected' OR (d.value IS NULL AND x.mbid IS NOT NULL) THEN 'excluded'
                 ELSE 'pending' END AS status,
            CASE WHEN a.recording_mbid IS NOT NULL THEN CASE WHEN a.manual THEN 'manual' ELSE 'automatic' END
                 WHEN d.value IS NOT NULL THEN 'manual' WHEN x.mbid IS NOT NULL THEN 'automatic' END AS source
        FROM review.candidates c LEFT JOIN admitted a ON a.recording_mbid=c.mbid
        LEFT JOIN excluded x ON x.mbid=c.mbid
        LEFT JOIN review.latest d ON d.scope='admission' AND d.target=c.mbid::text;

        CREATE FUNCTION review.reconcile_groups() RETURNS void LANGUAGE sql
        SET search_path=pg_catalog AS $$
            DELETE FROM review.group_links WHERE automatic;
            INSERT INTO review.group_links(member,representative,automatic,evidence)
            WITH sizes AS (
                SELECT e.mbid,g.mbid AS group_id,lower(btrim(g.title)) AS title,g.category,
                    c.artists,(SELECT min((date->>'year')::int) FROM jsonb_array_elements(e.dates) date) AS year,
                    array_agg(p.recording_mbid ORDER BY p.disc,p.position,p.mbid) AS recordings
                FROM review.editions e JOIN review.groups g ON g.mbid=e.group_mbid
                JOIN review.source_credits c ON c.kind='group' AND c.mbid=g.mbid AND cardinality(c.artists)>0
                JOIN review.positions p ON p.edition_mbid=e.mbid AND p.position>0
                WHERE e.complete AND e.status='Official'
                  AND NOT EXISTS (SELECT 1 FROM review.group_links l WHERE g.mbid IN (l.member,l.representative))
                GROUP BY e.mbid,g.mbid,c.artists
                HAVING bool_and(p.recording_mbid IS NOT NULL)
            ), matching AS (
                SELECT array_agg(DISTINCT group_id ORDER BY group_id) AS groups
                FROM sizes WHERE year IS NOT NULL GROUP BY title,category,year,artists,recordings
                HAVING count(DISTINCT group_id)>1
            ), choices AS (
                SELECT member,(array_agg(DISTINCT groups[1]))[1] AS root
                FROM matching CROSS JOIN LATERAL unnest(groups[2:]) AS member
                GROUP BY member HAVING count(DISTINCT groups[1])=1
            )
            SELECT member,root,true,'matching complete recordings, release year, type and exact credits'
            FROM choices c WHERE NOT EXISTS (SELECT 1 FROM choices other WHERE other.member=c.root);
        $$;
        REVOKE ALL ON FUNCTION review.reconcile_groups() FROM PUBLIC;

        GRANT SELECT ON review.source_credits,review.group_links,review.supplements,review.catalog_editions,
            review.catalog_slots,review.catalog_duplicates,review.playable_catalog,review.catalog_status TO crate_app;
    """)


def downgrade():
    op.execute("""
        DROP VIEW review.catalog_status,review.playable_catalog,review.catalog_duplicates,
                  review.catalog_slots,review.catalog_editions;
        ALTER VIEW review.playable_v81 RENAME TO playable_catalog;
        DROP FUNCTION review.reconcile_groups();
        DROP TABLE review.supplements,review.group_links,review.source_credits;
        DROP SEQUENCE review.supplement_recording_id;
    """)
