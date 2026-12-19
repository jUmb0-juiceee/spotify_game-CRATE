"""Apply a completed moderation report to the local playable catalog."""
import argparse
import json
from pathlib import Path
from uuid import UUID

from psycopg.types.json import Jsonb
from sqlalchemy import create_engine

from game.backend.config import DatabaseSettings
from .discogs import digest
from .rules import rank


def project(row):
    preferred = next((entry["edition"] for entry in reversed(row["corrections"])
                      if entry["kind"] == "prefer"), None)
    evidence = {key: row[key] for key in ("metadata_decision", "discogs_status", "authorship",
                                         "authorship_conflict", "duplicates", "versions")}
    evidence["risks"] = row["metadata_risks"]
    evidence["preferred_edition"] = preferred
    ready = (
        row["metadata_decision"] == "clear"
        and row["discogs_matched"] and row["authorship"] == "confirmed"
        and not row["authorship_conflict"] and not row["metadata_risks"] and not row["canonical"]
        and not any(value["status"].endswith("candidate") for value in row["duplicates"].values())
    )
    placements = {}
    for position in row["positions"]:
        proof = position["discogs_track_releases"]
        placements[str(UUID(position["track"]))] = {
            "rank": rank(position["release"]),
            "discogs": proof if position["eligible"] and position["authorship"] == "confirmed" else [],
        }
    return evidence, placements, ready and any(position["discogs"] for position in placements.values())


def apply_report(db, report, artists):
    manifest = json.loads((report / "run.json").read_text(encoding="utf-8"))
    if not (manifest["source"]["discogs"] and
            tuple(map(int, manifest["rules"].split("."))) >= (8, 1, 2)):
        raise ValueError("A completed report with Discogs track evidence from verification 8.1.2+ is required")
    file = report / "recordings.jsonl"
    run_key = manifest["id"] + ":" + digest(file)
    expected = json.loads((report / "summary.json").read_text(encoding="utf-8"))["artist_recordings"]
    chosen = set(artists)
    seen = set()
    processed = 0
    with db.transaction(), db.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(720071)")
        cursor.execute("""
            CREATE TEMP TABLE moderation_input(
                artist_mbid uuid, mbid uuid, evidence jsonb, placements jsonb, allow_automatic boolean,
                PRIMARY KEY (artist_mbid,mbid)
            ) ON COMMIT DROP
        """)
        with file.open(encoding="utf-8") as records, cursor.copy("COPY moderation_input FROM STDIN") as copy:
            for line in records:
                row = json.loads(line)
                artist = UUID(row["artist"])
                processed += 1
                if artist in chosen:
                    evidence, placements, allowed = project(row)
                    copy.write_row((artist, UUID(row["mbid"]), Jsonb(evidence), Jsonb(placements), allowed))
                    seen.add(artist)
        if processed != expected or not chosen or seen != chosen:
            raise ValueError("The report is incomplete or does not contain every explicitly selected artist")
        cursor.execute("""
            CREATE TEMP TABLE moderation_mapped ON COMMIT DROP AS
            SELECT member.artist_id,i.mbid,i.evidence,i.placements,i.allow_automatic
            FROM moderation_input i
            JOIN music.external_identifiers x ON x.entity_type='artist' AND x.identifier_type='mbid'
                AND x.state='active' AND x.value=i.artist_mbid::text
            JOIN review.candidate_artists member ON member.artist_id=x.artist_id AND member.mbid=i.mbid
        """)
        cursor.execute("""
            SELECT (SELECT count(*) FROM moderation_input),
                   (SELECT count(*) FROM moderation_mapped),
                   (SELECT count(*) FROM review.candidate_artists member JOIN review.candidates c USING(mbid)
                    WHERE c.source_id>0 AND artist_id IN (SELECT DISTINCT artist_id FROM moderation_mapped)
                      AND NOT EXISTS (SELECT 1 FROM moderation_mapped mapped
                                      WHERE mapped.artist_id=member.artist_id AND mapped.mbid=member.mbid))
        """)
        submitted, mapped, missing = cursor.fetchone()
        if submitted != mapped or missing:
            raise ValueError(f"Report and PostgreSQL artist selections differ ({submitted=}, {mapped=}, {missing=})")
        cursor.execute("""
            INSERT INTO review.automated_catalog AS old
                (artist_id,mbid,run_key,evidence,placements,allow_automatic)
            SELECT artist_id,mbid,%s,evidence,placements,allow_automatic FROM moderation_mapped
            ON CONFLICT (artist_id,mbid) DO UPDATE SET run_key=excluded.run_key,evidence=excluded.evidence,
                placements=excluded.placements,allow_automatic=excluded.allow_automatic
            WHERE old.run_key IS DISTINCT FROM excluded.run_key
               OR old.evidence IS DISTINCT FROM excluded.evidence
               OR old.placements IS DISTINCT FROM excluded.placements
               OR old.allow_automatic IS DISTINCT FROM excluded.allow_automatic
        """, (run_key,))
        changed = cursor.rowcount
        cursor.execute("""
            SELECT artist.name,count(p.recording_mbid),count(DISTINCT p.release_id),
                count(p.recording_mbid) FILTER (WHERE p.manual)
            FROM (SELECT DISTINCT artist_id FROM moderation_mapped) scope
            JOIN music.artists artist ON artist.id=scope.artist_id
            LEFT JOIN review.playable_catalog p ON p.artist_id=scope.artist_id
            GROUP BY artist.id ORDER BY lower(artist.name)
        """)
        return {"run": manifest["id"], "evidence_rows": mapped, "changed": changed,
                "artists": [dict(zip(("artist", "recordings", "releases", "manual"), row)) for row in cursor]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--artist-file", type=Path, required=True, help="Explicit selection, one artist MBID per line")
    args = parser.parse_args()
    artists = [UUID(line.strip()) for line in args.artist_file.read_text(encoding="utf-8-sig").splitlines()
               if line.strip()]
    engine = create_engine(DatabaseSettings().database_url(user="crate_migrator"))
    connection = engine.raw_connection()
    try:
        print(json.dumps(apply_report(connection.driver_connection, args.report, artists), ensure_ascii=False))
    finally:
        connection.close()
        engine.dispose()


if __name__ == "__main__":
    main()
