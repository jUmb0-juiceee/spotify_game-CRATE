"""Read four indexed archive members for the editions already in review."""
import argparse
from pathlib import Path
import sys
import tarfile

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from catalog.importer.snapshot import projected_rows, read_snapshot
from game.backend.config import DatabaseSettings


def extract(archive, index, edition_ids, schema):
    from indexed_bzip2 import IndexedBzip2File

    def select(tar, table, columns, key, values):
        keys = {str(value).encode("ascii") for value in values}
        with tar.extractfile(f"mbdump/{table}") as stream:
            for row in projected_rows(stream, table, schema, columns.split(), ((key, keys),)):
                if row is not None:
                    yield row

    with IndexedBzip2File(str(archive), parallelization=4) as reader:
        reader.import_index(str(index))
        with tarfile.open(fileobj=reader, mode="r:") as tar:
            media = {key: (edition_ids[release], number, int(count)) for key, release, number, count
                     in select(tar, "medium", "id release position track_count", "release", edition_ids)}
            print(f"Selected {len(media)} media", flush=True)
            tracks = list(select(tar, "track", "gid recording medium position number name artist_credit length",
                                 "medium", media))
            print(f"Read {len(tracks)} source positions", flush=True)
            recordings = dict(select(tar, "recording", "id gid", "id", {row[1] for row in tracks}))
            credits = dict(select(tar, "artist_credit", "id name", "id", {row[6] for row in tracks}))
    from collections import Counter

    observed = Counter(row[2] for row in tracks if int(row[3]) > 0)
    if any(observed[key] < count for key, (_, _, count) in media.items()):
        raise ValueError("Source track count was not recovered for all media")
    return [(gid, media[medium][0], recordings.get(recording), media[medium][1], position, number, title,
             credits.get(credit), length) for gid, recording, medium, position, number, title, credit, length in tracks]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("index", type=Path)
    parser.add_argument("staging", type=Path)
    args = parser.parse_args()
    import sqlite3
    import json

    with sqlite3.connect(args.staging.resolve().as_uri() + "?mode=ro", uri=True) as source:
        profile = json.loads(source.execute("SELECT profile FROM job").fetchone()[0])
        ids = dict(source.execute("SELECT id,gid FROM release"))
    url = DatabaseSettings().database_url(user="crate_migrator")
    with psycopg.connect(host=url.host, port=url.port, dbname=url.database,
                         user=url.username, password=url.password) as db:
        pending = {str(row[0]) for row in db.execute("""
            SELECT e.mbid FROM review.editions e JOIN review.groups g ON g.mbid=e.group_mbid
            JOIN music.import_runs r ON r.id=g.run_id JOIN music.source_snapshots s ON s.id=r.source_snapshot_id
            WHERE NOT e.complete AND s.sha256=%s AND r.selection_sha256=%s
        """, (profile["sha256"], profile["selection_sha256"]))}
        if not pending:
            print("No incomplete staged editions")
            return
        selected = {str(key): gid for key, gid in ids.items() if gid in pending}
        if set(selected.values()) != pending:
            raise ValueError("Staging release IDs do not cover the review editions")
        snapshot = read_snapshot(args.archive, profile["sha256"])
        tracks = extract(args.archive, args.index, selected, snapshot.schema)
        snapshot.check_unchanged()
        db.execute("SELECT pg_advisory_xact_lock(720071)")
        db.execute("""
            CREATE TEMP TABLE complete_positions (
                mbid uuid PRIMARY KEY, edition_mbid uuid, recording_mbid uuid, disc int,
                position int, number text, title text, credit text, duration_ms int
            ) ON COMMIT DROP
        """)
        with db.cursor().copy("COPY complete_positions FROM STDIN") as copy:
            for row in tracks:
                copy.write_row(row)
        if db.execute("""
            SELECT count(*) FROM review.positions p JOIN complete_positions f USING(mbid)
            WHERE (p.edition_mbid, p.recording_mbid) IS DISTINCT FROM (f.edition_mbid, f.recording_mbid)
        """).fetchone()[0]:
            raise ValueError("Source positions disagree with staged evidence")
        db.execute("""
            INSERT INTO review.positions(mbid,edition_mbid,recording_mbid,candidate_mbid,disc,position,number,title,credit,duration_ms,published)
            SELECT f.mbid,f.edition_mbid,f.recording_mbid,c.mbid,f.disc,f.position,f.number,f.title,f.credit,f.duration_ms,false
            FROM complete_positions f LEFT JOIN review.candidates c ON c.mbid=f.recording_mbid
            ON CONFLICT (mbid) DO NOTHING
        """)
        updated = db.execute("UPDATE review.editions SET complete=true WHERE mbid=ANY(%s::uuid[])",
                             (sorted(pending),)).rowcount
    print(f"Completed {updated} review editions")


if __name__ == "__main__":
    main()
