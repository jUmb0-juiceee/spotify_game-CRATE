import csv
import io
import os
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest

from catalog.importer.artist_catalog import (
    Artist, Candidate, Resolution, persist_catalog, read_candidates, resolve_candidates,
)
from catalog.importer.snapshot import ImportSourceError, Snapshot, column_order
from catalog.importer.staging import selection_digest
from game.backend.config import DatabaseSettings


def gid(index):
    return str(UUID(int=index))


def test_snapshot_resolution_checks_aliases_and_independent_identity_hints(tmp_path):
    path = tmp_path / "source.tar.bz2"
    path.touch()
    snapshot = Snapshot(path, 31, "2026-01-01T00:00:00+00:00", "a" * 64, 0, path.stat().st_mtime_ns)
    tables = {
        "artist_type": [{"id": "1", "name": "Person"}],
        "iso_3166_1": [{"area": "5", "code": "GB"}],
        "artist_alias": [
            {"artist": "1", "name": "Alias", "type": "1"},
            {"artist": "1", "name": "Finder", "type": "3"},
        ],
        "artist": [
            {"id": "1", "gid": gid(1), "name": "Écho", "type": "1", "area": "5"},
            {"id": "2", "gid": gid(2), "name": "E\u0301cho"},
        ],
    }

    def members(_path, names):
        for name in names:
            table = name.rsplit("/", 1)[-1]
            columns = column_order(table, 31)
            body = "".join("\t".join(row.get(key, r"\N") for key in columns) + "\n" for row in tables[table])
            yield name, io.BytesIO(body.encode("utf-8"))

    candidates = [
        Candidate("Ambiguous", "écho", "", "", ""),
        Candidate("Qualified", "écho", "Person", "GB", ""),
        Candidate("Known", "irrelevant", "", "", gid(2)),
        Candidate("Alias", "alias", "", "", ""),
        Candidate("Hint", "finder", "", "", ""),
        Candidate("Wrong country", "écho", "Person", "US", ""),
    ]
    rows, aliases = resolve_candidates(snapshot, members, candidates)
    assert [row.status for row in rows] == ["ambiguous", "matched", "matched", "matched", "not_found", "ambiguous"]
    assert [row.artist.mbid for row in rows if row.artist] == [gid(1), gid(2), gid(1)]
    assert rows[2].artist.country_code is None
    assert len(rows[0].options) == 2
    assert aliases == {"1": {"Alias"}}


def test_manifest_rejects_normalized_duplicate_names_and_invalid_ids(tmp_path):
    path = tmp_path / "candidates.csv"
    path.write_text("name,query,type,country,mbid\nEcho,,,,\nECHO,,,,\n", encoding="utf-8")
    with pytest.raises(ImportSourceError, match="повторяющееся"):
        read_candidates(path)
    path.write_text("name,query,type,country,mbid\nEcho,,,,invented\n", encoding="utf-8")
    with pytest.raises(ImportSourceError, match="MBID"):
        read_candidates(path)


def test_reviewed_manifest_pins_all_artist_identities_with_release_evidence():
    root = Path(__file__).resolve().parents[1]
    candidates = read_candidates(root / "catalog/artist_candidates.csv")
    with (root / "docs/ARTIST_IDENTITY_AUDIT.csv").open(encoding="utf-8", newline="") as file:
        audit = {row["requested_name"]: row for row in csv.DictReader(file)}
    assert len(candidates) == len(audit) == 259
    assert len({candidate.mbid for candidate in candidates}) == 259
    resolved = []
    for candidate in candidates:
        evidence = audit[candidate.name]
        assert candidate.mbid == evidence["confirmed_mbid"]
        assert evidence["anchor_title"]
        for field, entity in (("anchor_release_group", "release-group"), ("official_release", "release")):
            prefix = f"https://musicbrainz.org/{entity}/"
            assert evidence[field].startswith(prefix)
            assert str(UUID(evidence[field].removeprefix(prefix))) == evidence[field].removeprefix(prefix)
        if evidence["previous_mbid"]:
            assert evidence["previous_mbid"] == candidate.mbid
        else:
            assert evidence["alternatives_reviewed"]
            resolved.append(candidate.name)
    assert len(resolved) == 17
    by_name = {candidate.name: candidate.mbid for candidate in candidates}
    assert by_name["Aphex Twin"] == "f22942a1-6f70-4f48-866e-238cb2308fbd"
    assert by_name["Frank Ocean"] == "e520459c-dff4-491d-a6e4-c97be35e0044"


@pytest.mark.integration
@pytest.mark.skipif(os.environ.get("CRATE_TEST_IMPORT_DATABASE") != "1", reason="isolated PostgreSQL required")
def test_catalog_membership_is_idempotent_and_preserves_prior_review_and_identity():
    url = DatabaseSettings().database_url(user="crate_migrator")
    assert url.database.startswith("crate_import_test_"), "Use a dedicated import test database"
    token = uuid4().hex
    snapshot = Snapshot(Path("fixture"), 31, "2026-01-01T00:00:00+00:00", token * 2, 0, 0)
    seed = Artist("1", str(uuid4()), "Fixture control", "Person", None, None)
    newcomer = Artist("2", str(uuid4()), "Fixture newcomer", "Group", "GB", None)
    conflict = Artist("3", str(uuid4()), "Different artist", "Group", None, None)
    candidate = Candidate(f"Fixture {token}", "fixture", "", "", "")
    seed_candidate = Candidate(f"Control {token}", "control", "", "", seed.mbid)
    both = [
        Resolution(seed_candidate, "matched", "pinned_mbid", seed, (seed,)),
        Resolution(candidate, "matched", "exact_name_or_alias", newcomer, (newcomer,)),
    ]
    with psycopg.connect(host=url.host, port=url.port, dbname=url.database,
                         user=url.username, password=url.password) as db:
        with db.transaction(force_rollback=True):
            db.execute("SET LOCAL ROLE crate_catalog_writer")
            initial = persist_catalog(db, snapshot, both, {"2": {"Alternate name"}}, {seed.mbid})
            assert [row[6:8] for row in initial] == [("not_imported", "not_started")] * 2
            source_id = db.execute("SELECT id FROM music.source_snapshots WHERE sha256 = %s",
                                   (snapshot.digest,)).fetchone()[0]
            db.execute("""
                INSERT INTO music.import_runs (source_snapshot_id, selection_sha256, rule_version, status, checkpoints)
                VALUES (%s, %s, 'test', 'completed', '{"validation":{}}')
            """, (source_id, selection_digest([seed.mbid])))
            second = persist_catalog(db, snapshot, both, {"2": {"Alternate name"}}, {seed.mbid})
            assert [row[6:8] for row in second] == [("imported", "pending_review"), ("not_imported", "not_started")]
            db.execute("""
                UPDATE music.artist_catalog SET review_status = 'verified'
                WHERE artist_id = (SELECT artist_id FROM music.external_identifiers WHERE value = %s)
            """, (seed.mbid,))
            wrong = Resolution(candidate, "matched", "pinned_mbid", conflict, (conflict,))
            for _ in range(2):
                result = persist_catalog(db, snapshot, [both[0], wrong], {}, {seed.mbid})
                assert result[0][7] == "verified"
                assert result[1][5] == "conflict"
            assert db.execute("SELECT count(*) FROM music.artist_catalog WHERE source_snapshot_id = %s",
                              (source_id,)).fetchone()[0] == 2
            assert db.execute("SELECT count(*) FROM music.artist_aliases WHERE source_snapshot_id = %s",
                              (source_id,)).fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM music.external_identifiers WHERE value = %s",
                              (conflict.mbid,)).fetchone()[0] == 0
