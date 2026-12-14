"""Copy the completed control selection from SQLite, without reading the archive."""
import argparse
from itertools import chain
import json
from pathlib import Path
import sqlite3
import sys

import psycopg
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from game.backend.config import DatabaseSettings


def copy_rows(db, table, columns, rows):
    with db.cursor().copy(f"COPY review.{table} ({columns}) FROM STDIN") as copy:
        for row in rows:
            copy.write_row(row)


def transfer(source, db):
    profile = json.loads(source.execute("SELECT profile FROM job").fetchone()[0])
    run = db.execute("""
        SELECT r.id FROM music.import_runs r JOIN music.source_snapshots s ON s.id=r.source_snapshot_id
        WHERE s.sha256=%s AND r.selection_sha256=%s AND r.rule_version=%s AND r.status='completed'
    """, (profile["sha256"], profile["selection_sha256"], profile["rules"])).fetchone()
    if not run:
        raise ValueError("No matching completed import run")
    db.execute("SELECT pg_advisory_xact_lock(720071)")
    existing = db.execute("SELECT DISTINCT run_id FROM review.candidates").fetchall()
    if existing:
        if existing != [run]:
            raise ValueError("Review evidence already belongs to a different import")
        return db.execute("SELECT automatic,count(*) FROM review.candidates GROUP BY 1").fetchall()

    artists = dict(db.execute("""
        SELECT x.value, a.artist_id FROM music.artist_catalog a JOIN music.external_identifiers x
        ON x.artist_id=a.artist_id AND x.identifier_type='mbid' AND x.state='active'
    """).fetchall())
    seeds = {row[0]: artists[row[1]] for row in source.execute("SELECT id,gid FROM seeds")}
    published = {}
    for kind in ("recording", "release", "release_track"):
        published[kind] = {row[0] for row in db.execute("""
            SELECT value FROM music.external_identifiers
            WHERE entity_type=%s AND identifier_type='mbid' AND state='active'
        """, (kind,))}
    source_isrc = {}
    for key, code in source.execute("SELECT recording,isrc FROM isrc ORDER BY isrc"):
        source_isrc.setdefault(key, []).append(code)
    membership = set()
    pairs = {}
    keys = dict(source.execute("SELECT id,gid FROM recording"))

    def candidates():
        for fields in source.execute("""
            SELECT r.id,r.gid,r.name,c.name,r.length,a.result
            FROM assessments a JOIN recording r ON r.id=a.recording
            LEFT JOIN artist_credit c ON c.id=r.artist_credit
        """):
            key, mbid, title, credit, length, raw = fields
            evidence = json.loads(raw)
            status = evidence["status"]
            if status == "accepted" and mbid not in published["recording"]:
                raise ValueError("Accepted recording missing from the published catalog")
            seed_ids = set(evidence["unconfirmed_seed_ids"])
            seed_ids.update(artist["source_id"] for artist in evidence["artists"])
            membership.update((mbid, seeds[k]) for k in seed_ids if k in seeds)
            for other in evidence["isrc_collisions"]:
                right = other["other_recording_mbid"]
                if right == mbid:
                    continue
                if right and other["other_source_id"] in keys:
                    left, right = sorted((mbid, right))
                else:
                    left = mbid
                right_key = right or f"source:{other['other_source_id']}"
                pairs.setdefault((left, right_key, right), set()).add(other["isrc"])
            yield mbid, run[0], key, title, credit, length, status, Jsonb(evidence), sorted(set(source_isrc.get(key, ())))

    copy_rows(db, "candidates", "mbid,run_id,source_id,title,credit,duration_ms,automatic,evidence,isrcs", candidates())
    copy_rows(db, "candidate_artists", "mbid,artist_id", sorted(membership))
    copy_rows(db, "duplicate_pairs", "left_mbid,right_key,right_mbid,isrcs",
              ((*pair, sorted(codes)) for pair, codes in sorted(pairs.items())))
    copy_rows(db, "groups", "mbid,run_id,title,credit,category", (
        (mbid, run[0], title, credit, "other" if compilation else (kind or "other").lower())
        for mbid,title,credit,kind,compilation in source.execute("""
            SELECT g.gid,g.name,c.name,k.name, EXISTS (
                SELECT 1 FROM release_group_secondary_type_join j
                JOIN release_group_secondary_type s ON s.id=j.secondary_type
                WHERE j.release_group=g.id AND lower(s.name)='compilation')
            FROM release_group g LEFT JOIN artist_credit c ON c.id=g.artist_credit
            LEFT JOIN release_group_primary_type k ON k.id=g.type
        """)
    ))
    dates = {}
    for release, country, year, month, day in chain(
        source.execute("SELECT release,country,date_year,date_month,date_day FROM release_country"),
        source.execute("SELECT release,NULL,date_year,date_month,date_day FROM release_unknown_country"),
    ):
        dates.setdefault(release, []).append(dict(country_source_id=country, year=year, month=month, day=day))
    copy_rows(db, "editions", "mbid,group_mbid,title,credit,status,dates,published", (
        (mbid, group, title, credit, status, Jsonb(dates.get(key, [])), mbid in published["release"])
        for key,mbid,group,title,credit,status in source.execute("""
            SELECT r.id,r.gid,g.gid,r.name,c.name,s.name FROM release r
            JOIN release_group g ON g.id=r.release_group
            LEFT JOIN artist_credit c ON c.id=r.artist_credit LEFT JOIN release_status s ON s.id=r.status
        """)
    ))
    copy_rows(db, "positions", "mbid,edition_mbid,candidate_mbid,disc,position,number,title,credit,duration_ms,published,recording_mbid", (
        (*row, row[0] in published["release_track"], row[2]) for row in source.execute("""
            SELECT t.gid,r.gid,x.gid,m.position,t.position,t.number,t.name,c.name,t.length FROM track t
            JOIN medium m ON m.id=t.medium JOIN release r ON r.id=m.release
            JOIN release_group g ON g.id=r.release_group JOIN assessments a ON a.recording=t.recording
            JOIN recording x ON x.id=t.recording LEFT JOIN artist_credit c ON c.id=t.artist_credit
        """)
    ))
    group_artists = {}
    for group, seed, solo in source.execute("""
        SELECT g.gid,s.id,c.artist_count=1 FROM release_group g
        JOIN artist_credit c ON c.id=g.artist_credit JOIN artist_credit_name n ON n.artist_credit=c.id
        JOIN seeds s ON s.id=n.artist
        UNION
        SELECT g.gid,s.id,c.artist_count=1 FROM release r JOIN release_group g ON g.id=r.release_group
        JOIN artist_credit c ON c.id=r.artist_credit JOIN artist_credit_name n ON n.artist_credit=c.id
        JOIN seeds s ON s.id=n.artist
    """):
        key = (seeds[seed], group)
        group_artists[key] = group_artists.get(key, True) and not solo
    for artist, group in db.execute("""
        SELECT DISTINCT a.artist_id,e.group_mbid FROM review.candidate_artists a
        JOIN review.positions p ON p.candidate_mbid=a.mbid JOIN review.editions e ON e.mbid=p.edition_mbid
        WHERE p.published
    """):
        group_artists.setdefault((artist,str(group)), True)
    copy_rows(db, "artist_groups", "artist_id,group_mbid,collaboration",
              ((*key, collaborative) for key, collaborative in group_artists.items()))
    counts = dict(db.execute("SELECT automatic,count(*) FROM review.candidates GROUP BY 1").fetchall())
    expected = json.loads(source.execute("SELECT counters FROM phases WHERE phase='validation'").fetchone()[0])
    if any(counts.get(key, 0) != value for key, value in expected.items()) or sum(counts.values()) != sum(expected.values()):
        raise ValueError("Assessment totals do not match the completed validation phase")
    return sorted(counts.items())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staging", type=Path)
    args = parser.parse_args()
    url = DatabaseSettings().database_url(user="crate_migrator")
    with sqlite3.connect(args.staging.resolve().as_uri() + "?mode=ro", uri=True) as source:
        with psycopg.connect(host=url.host, port=url.port, dbname=url.database,
                             user=url.username, password=url.password) as db:
            totals = transfer(source, db)
    print(dict(totals))


if __name__ == "__main__":
    main()
