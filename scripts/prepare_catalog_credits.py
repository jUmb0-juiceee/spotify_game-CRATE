"""Project exact MusicBrainz credits from the existing local staging database."""
import argparse
from pathlib import Path
import sqlite3
import sys

from sqlalchemy import create_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from game.backend.config import DatabaseSettings
from catalog.importer.validation import main_release_credit


def prepare(source, db):
    credits = {}
    for credit, mbid, phrase in source.execute("""
        SELECT n.artist_credit,a.gid,n.join_phrase FROM artist_credit_name n JOIN artist a ON a.id=n.artist
        ORDER BY n.artist_credit,n.position
    """):
        credits.setdefault(credit,[]).append((mbid,phrase))
    queries = {
        "group": "SELECT gid,artist_credit FROM release_group",
        "edition": "SELECT gid,artist_credit FROM release",
        "recording": "SELECT gid,artist_credit FROM recording",
        "track": "SELECT gid,artist_credit FROM track",
    }
    db.execute("SELECT pg_advisory_xact_lock(720071)")
    db.execute("CREATE TEMP TABLE source_credit_input (LIKE review.source_credits) ON COMMIT DROP")
    with db.cursor().copy("COPY source_credit_input FROM STDIN") as copy:
        for kind, query in queries.items():
            for mbid, credit in source.execute(query):
                entries = credits.get(credit, ())
                artists = main_release_credit(entries) if kind in {"group","edition"} else (a for a,_ in entries)
                copy.write_row((kind, mbid, sorted(set(artists)), "snapshot"))
    count = db.execute("""
        INSERT INTO review.source_credits AS current SELECT * FROM source_credit_input
        ON CONFLICT (kind,mbid) DO UPDATE SET artists=excluded.artists
        WHERE current.origin='snapshot' AND current.artists IS DISTINCT FROM excluded.artists
    """).rowcount
    db.execute("""
        INSERT INTO review.artist_groups(artist_id,group_mbid,collaboration)
        SELECT DISTINCT s.artist_id,s.source_group,s.guest
        FROM review.catalog_slots s WHERE s.exact_credit
        ON CONFLICT DO NOTHING
    """)
    db.execute("SELECT review.reconcile_groups()")
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staging", type=Path)
    args = parser.parse_args()
    engine = create_engine(DatabaseSettings().database_url(user="crate_migrator"))
    with sqlite3.connect(args.staging.resolve().as_uri() + "?mode=ro", uri=True) as source, engine.begin() as db:
        print("Credits added or changed:", prepare(source, db.connection.driver_connection))
    engine.dispose()


if __name__ == "__main__":
    main()
