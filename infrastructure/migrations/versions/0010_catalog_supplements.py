"""Append supplemental evidence without updating archive records or decisions."""
from alembic import op

revision = "0010_catalog_supplements"
down_revision = "0009_catalog_workspace"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE INDEX ix_review_candidates_isrc ON review.candidates USING gin(isrcs);
        CREATE INDEX ix_review_candidate_title ON review.candidates(lower(btrim(title)));
        CREATE FUNCTION review.add_supplement(owner_id bigint,actor_id bigint,data jsonb)
        RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE
            owner_mbid uuid;
            run bigint;
            gid uuid := (data->>'group')::uuid;
            eid uuid := (data->>'edition')::uuid;
            recorded uuid;
            position_id uuid;
            entry jsonb;
            codes text[];
            credits uuid[];
            source text := data->>'source';
            fingerprint text := encode(sha256(convert_to(data::text,'UTF8')),'hex');
        BEGIN
            PERFORM pg_advisory_xact_lock(720071);
            SELECT x.value::uuid INTO STRICT owner_mbid
            FROM music.artist_catalog a JOIN music.external_identifiers x ON x.artist_id=a.artist_id
            WHERE a.artist_id=owner_id AND a.import_status='imported'
              AND x.identifier_type='mbid' AND x.state='active' AND x.entity_type='artist';
            IF NOT EXISTS (SELECT 1 FROM game.users WHERE id=actor_id AND role='admin') THEN
                RAISE EXCEPTION 'Administrator required';
            END IF;
            IF NOT ((data->'artists') ? owner_mbid::text OR EXISTS (
                SELECT 1 FROM jsonb_array_elements(data->'tracks') item
                WHERE (item->'artists') ? owner_mbid::text AND (item->'recording_artists') ? owner_mbid::text
            )) THEN
                RAISE EXCEPTION 'Release does not credit the selected artist';
            END IF;
            INSERT INTO review.supplements(artist_id,actor,source,source_key,payload)
            VALUES (owner_id,actor_id,data->>'reference',fingerprint,data)
            ON CONFLICT (artist_id,source_key) DO NOTHING;
            IF NOT FOUND THEN RETURN false; END IF;
            SELECT r.id INTO run FROM music.import_runs r JOIN music.source_snapshots s ON s.id=r.source_snapshot_id
                WHERE s.source_name='crate-supplement' AND r.rule_version='supplement-1' ORDER BY r.id LIMIT 1;
            IF run IS NULL THEN
                INSERT INTO music.source_snapshots(source_name,source_reference,license,archive_format,schema_version,sha256)
                VALUES ('crate-supplement','review.supplements','see source of each entry','json','1',
                        encode(sha256(convert_to('crate-supplement-1','UTF8')),'hex'))
                ON CONFLICT (source_name,sha256) DO UPDATE SET source_reference=excluded.source_reference
                RETURNING id INTO run;
                INSERT INTO music.import_runs(source_snapshot_id,selection_sha256,rule_version,status)
                VALUES (run,fingerprint,'supplement-1','completed') RETURNING id INTO run;
            END IF;
            IF EXISTS (SELECT 1 FROM review.editions e WHERE e.mbid=eid AND e.group_mbid<>gid) THEN
                RAISE EXCEPTION 'Edition refers to a different release group';
            END IF;
            INSERT INTO review.groups VALUES (gid,run,data->>'group_title',data->>'credit',data->>'kind')
                ON CONFLICT DO NOTHING;
            INSERT INTO review.editions(mbid,group_mbid,title,credit,status,dates,published,complete)
                VALUES (eid,gid,data->>'title',data->>'credit',data->>'status',data->'dates',false,
                        coalesce((data->>'complete')::boolean,false)) ON CONFLICT DO NOTHING;
            INSERT INTO review.artist_groups VALUES (owner_id,gid,true) ON CONFLICT DO NOTHING;
            INSERT INTO review.source_credits VALUES
                ('group',gid,ARRAY(SELECT jsonb_array_elements_text(data->'group_artists')::uuid ORDER BY 1),source),
                ('edition',eid,ARRAY(SELECT jsonb_array_elements_text(data->'artists')::uuid ORDER BY 1),source)
                ON CONFLICT DO NOTHING;

            FOR entry IN SELECT value FROM jsonb_array_elements(data->'tracks') LOOP
                recorded := (entry->>'recording')::uuid;
                position_id := (entry->>'track')::uuid;
                IF EXISTS (SELECT 1 FROM review.positions WHERE mbid=position_id
                           AND (edition_mbid,recording_mbid) IS DISTINCT FROM (eid,recorded)) OR
                   (source='manual' AND EXISTS (SELECT 1 FROM review.positions WHERE edition_mbid=eid
                       AND disc=(entry->>'disc')::int AND position=(entry->>'position')::int
                       AND recording_mbid IS DISTINCT FROM recorded)) THEN
                    RAISE EXCEPTION 'Track position already belongs to a different recording';
                END IF;
                credits := ARRAY(SELECT jsonb_array_elements_text(entry->'recording_artists')::uuid ORDER BY 1);
                codes := ARRAY(SELECT jsonb_array_elements_text(entry->'isrcs'));
                IF (entry->'artists') ? owner_mbid::text AND owner_mbid=ANY(credits) THEN
                    INSERT INTO review.candidates
                    VALUES (recorded,run,nextval('review.supplement_recording_id'),entry->>'recording_title',
                            entry->>'credit',(entry->>'duration')::int,'review',
                            jsonb_build_object('reasons',jsonb_build_array('supplemental_source')),codes)
                        ON CONFLICT DO NOTHING;
                    INSERT INTO review.candidate_artists VALUES (recorded,owner_id) ON CONFLICT DO NOTHING;
                    INSERT INTO review.duplicate_pairs(left_mbid,right_key,right_mbid,isrcs)
                    SELECT least(c.mbid,recorded),greatest(c.mbid,recorded)::text,greatest(c.mbid,recorded),
                        ARRAY(SELECT unnest(codes) INTERSECT SELECT unnest(c.isrcs))
                    FROM review.candidates c WHERE c.mbid<>recorded AND (c.isrcs && codes OR
                        (lower(btrim(c.title))=lower(btrim(entry->>'recording_title'))
                         AND EXISTS (SELECT 1 FROM review.candidate_artists membership
                                     WHERE membership.artist_id=owner_id AND membership.mbid=c.mbid)))
                    ON CONFLICT DO NOTHING;
                END IF;
                INSERT INTO review.positions(mbid,edition_mbid,recording_mbid,candidate_mbid,disc,position,number,
                                             title,credit,duration_ms,published)
                VALUES (position_id,eid,recorded,(SELECT mbid FROM review.candidates WHERE mbid=recorded),
                    (entry->>'disc')::int,(entry->>'position')::int,entry->>'number',
                    entry->>'title',entry->>'credit',(entry->>'duration')::int,false)
                ON CONFLICT (mbid) DO UPDATE SET candidate_mbid=excluded.candidate_mbid
                    WHERE review.positions.candidate_mbid IS NULL AND excluded.candidate_mbid IS NOT NULL;
                INSERT INTO review.source_credits VALUES
                    ('recording',recorded,credits,source),
                    ('track',position_id,ARRAY(SELECT jsonb_array_elements_text(entry->'artists')::uuid ORDER BY 1),source)
                    ON CONFLICT DO NOTHING;
            END LOOP;
            IF (data->>'complete')::boolean THEN
                UPDATE review.editions SET complete=true WHERE mbid=eid AND NOT complete AND
                    NOT EXISTS (SELECT 1 FROM review.positions p WHERE p.edition_mbid=eid AND p.position>0
                        AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(data->'tracks') t WHERE t->>'track'=p.mbid::text));
                IF EXISTS (SELECT 1 FROM review.groups g JOIN review.groups candidate ON candidate.title=g.title
                           AND candidate.category=g.category AND candidate.mbid<>g.mbid WHERE g.mbid=gid) THEN
                    PERFORM review.reconcile_groups();
                END IF;
            END IF;
            RETURN true;
        END;
        $$;
        REVOKE ALL ON FUNCTION review.add_supplement(bigint,bigint,jsonb) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION review.add_supplement(bigint,bigint,jsonb) TO crate_app;

        CREATE FUNCTION review.set_group_link(owner_id bigint,actor_id bigint,member_id uuid,root_id uuid,reason text)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN
            PERFORM pg_advisory_xact_lock(720071);
            IF NOT EXISTS (SELECT 1 FROM game.users WHERE id=actor_id AND role='admin')
              OR NOT EXISTS (SELECT 1 FROM review.catalog_slots WHERE artist_id=owner_id AND source_group=member_id)
              OR NOT EXISTS (SELECT 1 FROM review.catalog_slots WHERE artist_id=owner_id AND source_group=root_id)
              OR (member_id<>root_id AND EXISTS (SELECT 1 FROM review.group_links
                  WHERE NOT automatic AND ((member=root_id AND representative<>root_id) OR
                       (representative=member_id AND member<>member_id))))
            THEN RAISE EXCEPTION 'Release group link requires two compatible groups and an administrator'; END IF;
            INSERT INTO review.group_links VALUES (member_id,root_id,false,reason)
            ON CONFLICT (member) DO UPDATE SET representative=excluded.representative,
                automatic=false,evidence=excluded.evidence;
            PERFORM review.reconcile_groups();
        END;
        $$;
        REVOKE ALL ON FUNCTION review.set_group_link(bigint,bigint,uuid,uuid,text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION review.set_group_link(bigint,bigint,uuid,uuid,text) TO crate_app;
    """)


def downgrade():
    # Keep supplemental source data if the application rolls back.
    op.execute("""
        DROP FUNCTION review.add_supplement(bigint,bigint,jsonb),review.set_group_link(bigint,bigint,uuid,uuid,text);
        DROP INDEX review.ix_review_candidates_isrc,review.ix_review_candidate_title;
    """)
