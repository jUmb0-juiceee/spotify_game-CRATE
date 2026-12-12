import csv
import io
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
from contextlib import closing
from pathlib import Path
from uuid import UUID

import psycopg
import pytest

from catalog.importer.publish import publish
from catalog.importer.snapshot import ImportSourceError, copy_value, read_snapshot
from catalog.importer.staging import PHASES, extract_phase, initialize, open_work
from game.backend.config import DatabaseSettings


def gid(key):
    return str(UUID(int=key))


def copy_field(value):
    if value is None:
        return r"\N"
    return str(value).replace("\\", "\\\\").replace("\n", r"\n").replace("\t", r"\t")


def table_body(rows):
    return "".join("\t".join(map(copy_field, row)) + "\n" for row in rows).encode("utf-8")


def synthetic_snapshot(folder, *, schema=31, bad_track=False):
    timestamp = "2026-04-20 04:10:30.000000+00"
    artist_types = [(1, "Person", None, 0, "", gid(801))]
    artists = [
        (identity, gid(100 + identity), name, name, *([None] * 6), 1, None, None, "",
         0, timestamp, "f", None, None)
        for identity, name in [(1, "Артист"), (2, "Артист"), (3, "Guest")]
    ]
    credit_members = [(1, 0, 1, "Артист", " feat. "), (1, 1, 3, "Guest", ""),
                      (2, 0, 2, "Артист", ""), (3, 0, 1, "Артист", "")]
    credits = [(1, "Артист feat. Guest", 2, 1, timestamp, 0, gid(201)),
               (2, "Артист", 1, 1, timestamp, 0, gid(202)),
               (3, "Артист", 1, 1, timestamp, 0, gid(203))]
    recordings = [
        (key, gid(300 + key), title, credit, length, "", 0, timestamp, video)
        for key, title, credit, length, video in (
            (1, "Совместная\tзапись", 1, None, "f"),
            (2, "Different Artist", 2, 1010, "f"),
            (3, "Video", 3, 911, "t"),
            (4, "Bootleg Only", 3, 1000, "f"),
            (5, "ISRC Collision", 3, 2000, "f"),
            (6, "Unrelated Outside Selection", 2, 3000, "f"),
            (7, "Compilation Only", 3, 4000, "f"),
            (8, "Track Credit Conflict", 3, 5000, "f"),
            (9, "Song (Demo)", 3, 6000, "f"),
            (10, "Promo", 3, 7000, "f"),
        )
    ]
    tracks = [
        (key, gid(400 + key), recording, medium, position, str(position), title, credit,
         None, 0, timestamp, "f")
        for key, recording, medium, position, title, credit in (
            (1, 1, 1, 1, "Album track", 1),
            (2, 1, 2, 1, "Reissue track", 1),
            (3, 2, 1, 2, "Unrelated on selected artist album", 2),
            (4, 3, 1, 3, "Video", 3),
            (5, 4, 3, 1, "Unofficial", 3),
            (6, 5, 1, 4, "ISRC Collision", 3),
            (7, 7, 4, 1, "Compilation Only", 3),
            (8, 8, 1, 5, "Track Credit Conflict", 2),
            (9, 9, 1, 6, "Song (Demo)", 3),
            (10, 10, 5, 1, "Promo", 3),
        )
    ]
    media = [(key, key, 1, 1, "", 0, timestamp, 1, gid(500 + key)) for key in range(1, 6)]
    releases = [
        (key, gid(600 + key), title, 3, group, status, None, None, None, None, "", 0, -1, timestamp)
        for key, title, group, status in (
            (1, "Album", 1, 1), (2, "Reissue", 1, 1), (3, "Live bootleg", 1, 2),
            (4, "Hits", 2, 1), (5, "Promo", 3, 3), (6, "=Без совпадающих треков <test>", 1, 1),
        )
    ]
    groups = [(key, gid(700 + key), title, 3, 1, "", 0, timestamp)
              for key, title in ((1, "Album"), (2, "Hits"), (3, "Promo"))]
    regions = [(1, 1, 2025, None, None), (2, 1, 2026, 1, 1)]
    contents = {
        "artist": artists, "artist_type": artist_types, "artist_credit": credits,
        "artist_credit_name": credit_members, "recording": recordings, "track": tracks,
        "medium": media, "release": releases, "release_group": groups,
        "release_country": regions, "release_unknown_country": [(1, 2025, None, None)],
        "release_status": [(1, "Official", None, 0, "", gid(811)), (2, "Bootleg", None, 1, "", gid(812)),
                           (3, "Promotion", None, 2, "", gid(813))],
        "release_group_primary_type": [(1, "Album", None, 0, "", gid(821))],
        "release_group_secondary_type": [(1, "Compilation", None, 0, "", gid(831))],
        "release_group_secondary_type_join": [(2, 1, timestamp)],
        "medium_format": [(1, "CD", None, 0, None, "t", "", gid(841))],
        "iso_3166_1": [(1, "XW")],
        "isrc": [(key, rec, code, *((None,) if schema == 30 else ()), 0, timestamp)
                 for key, rec, code in ((1, 1, "USAAA2600001"), (2, 5, "USAAA2600002"), (3, 6, "USAAA2600002"))],
        "recording_gid_redirect": [(gid(900), 1, timestamp)],
    }
    files = {"SCHEMA_SEQUENCE": f"{schema}\n".encode(), "TIMESTAMP": f"{timestamp}\n".encode()}
    # Reverse the table order to ensure dependencies are independent of member order.
    for name in reversed(contents):
        body = table_body(contents[name])
        files[f"mbdump/{name}"] = body + b"bad\n" if name == "track" and bad_track else body
    archive_path = folder / "fixture.tar.bz2"
    with tarfile.open(archive_path, "w:bz2") as archive:
        for name, body in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(body)
            archive.addfile(member, io.BytesIO(body))
    return archive_path


def scan_command(tmp_path, archive):
    artist_list = tmp_path / "artists.txt"
    artist_list.write_text(gid(101) + "\n", encoding="utf-8")
    return [
        sys.executable, "-m", "catalog.importer", "scan", "--archive", str(archive),
        "--artists", str(artist_list), "--work-dir", str(tmp_path / "work"), "--fixture",
    ]


@pytest.mark.parametrize("schema", [30, 31])
def test_cli_scans_partial_metadata_and_ambiguous_candidates(tmp_path, schema):
    archive = synthetic_snapshot(tmp_path, schema=schema)
    command = scan_command(tmp_path, archive)
    first = subprocess.run(command, capture_output=True, check=True, text=True, encoding="utf-8")
    summary = json.loads(first.stdout)
    assert summary["counts"] == {"accepted": 1, "excluded": 2, "review": 5}
    assert summary["schema"] == schema
    report = Path(summary["report"])
    assessments = {row["source_id"]: row for row in map(json.loads, report.read_text(encoding="utf-8").splitlines())}
    assert assessments[1]["title"] == "Совместная\tзапись"
    assert [artist["mbid"] for artist in assessments[1]["artists"]] == [gid(101), gid(103)]
    assert [artist["role"] for artist in assessments[1]["artists"]] == ["primary", "featured"]
    assert set(assessments[1]["official_track_ids"]) == {1, 2}
    assert 2 not in assessments  # Album-level credit does not make the track a candidate.
    assert assessments[3]["reasons"] == ["video_recording"]
    assert assessments[4]["reasons"] == ["bootleg_only"]
    assert assessments[5]["isrc_collisions"] == [
        {"isrc": "USAAA2600002", "other_source_id": 6, "other_recording_mbid": None},
    ]
    assert "compilation_or_credit_requires_review" in assessments[7]["reasons"]
    assert "no_confirmed_official_credit" in assessments[8]["reasons"]
    assert "demo_requires_review" in assessments[9]["reasons"]
    assert assessments[10]["status"] == "review"
    previous = report.read_bytes()
    resumed = subprocess.run(command, capture_output=True, check=True, text=True, encoding="utf-8")
    assert resumed.stderr.count('"phase_reused"') == len(PHASES) + 1
    assert report.read_bytes() == previous


def test_unknown_schema_and_bad_rows_never_reach_validation(tmp_path):
    archive = synthetic_snapshot(tmp_path, schema=99)
    with pytest.raises(ImportSourceError, match="99"):
        read_snapshot(archive)
    archive = synthetic_snapshot(tmp_path, bad_track=True)
    command = scan_command(tmp_path, archive)
    failed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
    assert failed.returncode == 1
    assert "track:11" in failed.stderr
    assert not (tmp_path / "work" / "assessment.jsonl").exists()
    with closing(open_work(tmp_path / "work" / "staging.sqlite3")) as work:
        assert [row[0] for row in work.execute("SELECT phase FROM phases ORDER BY rowid")] == [
            "artists_and_reference_data", "seed_credits",
        ]


def test_interrupted_phase_rolls_back_and_reuses_previous_checkpoint(tmp_path, monkeypatch):
    archive = synthetic_snapshot(tmp_path)
    snapshot = read_snapshot(archive)
    from catalog.importer import staging

    original_rows = staging.projected_rows
    work_path = tmp_path / "interrupted.sqlite3"
    with closing(open_work(work_path)) as work:
        initialize(work, snapshot, [gid(101)], True)
        extract_phase(work, snapshot, "artists_and_reference_data", PHASES["artists_and_reference_data"])

        def interrupted(*args):
            yield next(original_rows(*args))
            raise KeyboardInterrupt

        monkeypatch.setattr(staging, "BATCH_SIZE", 1)
        monkeypatch.setattr(staging, "projected_rows", interrupted)
        with pytest.raises(KeyboardInterrupt):
            extract_phase(work, snapshot, "seed_credits", PHASES["seed_credits"])
        with pytest.raises(sqlite3.OperationalError, match="no such table"):
            work.execute("SELECT * FROM seed_credits")
        assert work.execute("SELECT phase FROM phases").fetchone()[0] == "artists_and_reference_data"
        monkeypatch.setattr(staging, "projected_rows", original_rows)
        extract_phase(work, snapshot, "seed_credits", PHASES["seed_credits"])
        assert work.execute("SELECT count(*) FROM seed_credits").fetchone()[0] == 2


def test_copy_parser_keeps_literal_null_and_decodes_escaped_bytes():
    assert copy_value(rb"\N") is None
    assert copy_value(rb"\\N") == r"\N"
    assert copy_value(rb"a\tb\nc\141\x62") == "a\tb\ncab"
    assert copy_value(rb"\320\260") == "а"


def test_indexed_reader_matches_streaming_reader(tmp_path):
    pytest.importorskip("indexed_bzip2")
    archive = synthetic_snapshot(tmp_path)
    command = scan_command(tmp_path, archive)
    subprocess.run(command, capture_output=True, check=True)
    original = (tmp_path / "work" / "assessment.jsonl").read_bytes()
    command[command.index("--work-dir") + 1] = str(tmp_path / "indexed")
    indexed = command + ["--archive-threads", "2"]
    subprocess.run(indexed, capture_output=True, check=True)
    assert (tmp_path / "indexed" / "assessment.jsonl").read_bytes() == original
    result = subprocess.run(indexed, capture_output=True, check=True)
    assert b'"archive_index_reused"' in result.stderr


def test_control_report_has_per_artist_totals_discography_and_evidence(tmp_path):
    archive = synthetic_snapshot(tmp_path)
    command = scan_command(tmp_path, archive)
    (tmp_path / "artists.txt").write_text(gid(101) + "\n" + gid(103) + "\n", encoding="utf-8")
    subprocess.run(command, capture_output=True, check=True)
    output = tmp_path / "reports"
    result = subprocess.run(
        [sys.executable, "-m", "catalog.importer", "report", "--work-dir", str(tmp_path / "work"),
         "--output-dir", str(output)],
        capture_output=True, check=True, text=True, encoding="utf-8",
    )
    assert json.loads(result.stdout)["artists"] == 2

    def rows(name):
        with (output / name).open(encoding="utf-8-sig", newline="") as file:
            return list(csv.DictReader(file))

    artists = {artist["artist_mbid"]: artist for artist in rows("artists.csv")}
    assert artists[gid(101)]["candidates"] == "8"
    assert artists[gid(101)]["accepted"] == "1"
    assert artists[gid(101)]["excluded"] == "2"
    assert artists[gid(101)]["review"] == "5"
    assert artists[gid(101)]["accepted_extra_editions"] == "1"
    assert artists[gid(101)]["possible_isrc_duplicates"] == "1"
    assert artists[gid(101)]["accepted_collaborations"] == "1"
    assert artists[gid(103)]["candidates"] == "1"
    assert artists[gid(103)]["official_editions"] == "2"
    assert artists[gid(101)]["official_editions"] == "4"
    discography = {row["release_mbid"]: row for row in rows("releases.csv") if row["artist_mbid"] == gid(101)}
    assert discography[gid(606)]["release_title"] == "'=Без совпадающих треков <test>"
    assert discography[gid(606)]["accepted_recordings_on_edition"] == "0"
    assert {row["release_mbid"] for row in rows("recording_releases.csv")
            if row["artist_mbid"] == gid(103) and row["included_edition"] == "1"} == {gid(601), gid(602)}
    html = (output / "index.html").read_text(encoding="utf-8")
    assert "Искусственная тестовая выгрузка" in html
    assert "Совместная\tзапись" in html
    assert "&lt;test&gt;" in html and "<test>" not in html


@pytest.mark.integration
@pytest.mark.skipif(os.environ.get("CRATE_TEST_IMPORT_DATABASE") != "1", reason="isolated PostgreSQL required")
def test_publication_is_atomic_resumable_and_read_only_for_game(tmp_path, monkeypatch):
    from catalog.importer import publish as publisher

    settings = DatabaseSettings()
    url = settings.database_url(user="crate_migrator")
    assert url.database.startswith("crate_import_test_"), "Use a dedicated empty import test database"
    archive = synthetic_snapshot(tmp_path)
    subprocess.run(scan_command(tmp_path, archive), check=True, capture_output=True)
    args = dict(host=url.host, port=url.port, dbname=url.database, user=url.username, password=url.password)

    original_publish = publisher._publish_records

    def fail_after_writing(*args):
        original_publish(*args)
        raise KeyboardInterrupt

    with closing(open_work(tmp_path / "work" / "staging.sqlite3")) as work:
        with pytest.raises(ImportSourceError, match="искусственной"):
            publish(work, settings=settings)
        monkeypatch.setattr(publisher, "_publish_records", fail_after_writing)
        with pytest.raises(KeyboardInterrupt):
            publish(work, allow_fixture=True, settings=settings)
        with psycopg.connect(**args) as database:
            assert database.execute("SELECT count(*) FROM music.recordings").fetchone()[0] == 0
            run, state = database.execute("SELECT id, status FROM music.import_runs").fetchone()
            assert state == "interrupted"

        monkeypatch.setattr(publisher, "_publish_records", original_publish)
        assert publish(work, allow_fixture=True, settings=settings) == run
        assert publish(work, allow_fixture=True, settings=settings) == run

    queries = {
        "recordings": 1, "release_tracks": 2, "recording_artists": 2, "releases": 2,
        "catalog_review": 8, "catalog_review_decisions": 2, "import_runs": 1,
    }
    with psycopg.connect(**args) as database:
        for table, count in queries.items():
            assert database.execute(f"SELECT count(*) FROM music.{table}").fetchone()[0] == count, table
        assert database.execute(
            "SELECT role FROM music.recording_artists ORDER BY role",
        ).fetchall() == [("featured",), ("primary",)]
        assert database.execute(
            "SELECT count(DISTINCT entity_id) FROM music.external_identifiers "
            "WHERE entity_type = 'recording' AND identifier_type = 'mbid'"
        ).fetchone()[0] == 1
        assert database.execute(
            "SELECT source_name FROM music.source_snapshots"
        ).fetchone()[0] == "synthetic_musicbrainz_fixture"
        assert database.execute("SELECT status FROM music.import_runs").fetchone()[0] == "completed"
        assert database.execute(
            "SELECT has_schema_privilege('crate_catalog_writer', 'game', 'USAGE')"
        ).fetchone()[0] is False
