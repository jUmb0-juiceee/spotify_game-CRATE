import csv
import json
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import psycopg
from psycopg.types.json import Jsonb

from game.backend.config import DatabaseSettings

from .publish import PUBLISH_LOCK, _insert
from .snapshot import ImportSourceError, canonical_mbid, projected_rows
from .staging import emit, selection_digest


CONTROL_ARTISTS = Path(__file__).resolve().parents[1] / "control_artists.txt"
MANIFEST_FIELDS = ("name", "query", "type", "country", "mbid")
REPORT_FIELDS = (
    "requested_name", "name", "mbid", "artist_type", "country_code",
    "match_status", "import_status", "review_status", "evidence", "other_mbids",
)


def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


@dataclass(frozen=True)
class Candidate:
    name: str
    query: str
    artist_type: str
    country: str
    mbid: str


@dataclass(frozen=True)
class Artist:
    source_id: str
    mbid: str
    name: str
    artist_type: str | None
    country_code: str | None
    disambiguation: str | None


@dataclass(frozen=True)
class Resolution:
    candidate: Candidate
    status: str
    evidence: str
    artist: Artist | None
    options: tuple[Artist, ...]


def read_candidates(path):
    candidates = {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if tuple(reader.fieldnames or ()) != MANIFEST_FIELDS:
            raise ImportSourceError("Ожидаются столбцы name,query,type,country,mbid")
        for row in reader:
            if None in row or None in row.values():
                raise ImportSourceError(f"Строка {reader.line_num}: неверное количество столбцов")
            name, query, artist_type, country, mbid = (row[key].strip() for key in MANIFEST_FIELDS)
            key = normalized(name)
            if not key or key in candidates:
                raise ImportSourceError(f"Строка {reader.line_num}: пустое или повторяющееся имя")
            if country and (len(country) != 2 or not country.isascii() or not country.isalpha()):
                raise ImportSourceError(f"Строка {reader.line_num}: неверный код страны")
            try:
                mbid = canonical_mbid(mbid) if mbid else ""
            except ValueError as exc:
                raise ImportSourceError(f"Строка {reader.line_num}: неверный MBID") from exc
            candidates[key] = Candidate(name, normalized(query or name), artist_type, country.upper(), mbid)
    if not candidates:
        raise ImportSourceError("Список кандидатов пуст")
    return list(candidates.values())


def _rows(snapshot, members, table, columns, selectors=()):
    emit("artist_table_started", table=table)
    name = f"mbdump/{table}"
    for _, stream in members(snapshot.path, {name}):
        for count, row in enumerate(projected_rows(stream, table, snapshot.schema, columns, selectors), start=1):
            if count % 500_000 == 0:
                emit("artist_table_progress", table=table, rows=count)
            if row:
                yield row


def _resolve(candidate, options):
    selected = [
        artist for artist in options
        if (not candidate.mbid or candidate.mbid == artist.mbid)
        and (not candidate.artist_type or candidate.artist_type == artist.artist_type)
        and (not candidate.country or candidate.country == artist.country_code)
    ]
    if len(selected) == 1:
        evidence = "pinned_mbid" if candidate.mbid else "exact_name_or_alias"
        if candidate.artist_type or candidate.country:
            evidence += "_with_hints"
        return Resolution(candidate, "matched", evidence, selected[0], tuple(options))
    if options:
        reason = "multiple_matches" if selected else "hints_do_not_match"
        return Resolution(candidate, "ambiguous", reason, None, tuple(options))
    return Resolution(candidate, "not_found", "missing_mbid" if candidate.mbid else "missing_name", None, ())


def resolve_candidates(snapshot, members, candidates):
    types = dict(_rows(snapshot, members, "artist_type", ("id", "name")))
    countries = defaultdict(set)
    for area, code in _rows(snapshot, members, "iso_3166_1", ("area", "code")):
        countries[area].add(code)
    queries = {candidate.query for candidate in candidates if not candidate.mbid}
    pinned = {candidate.mbid for candidate in candidates if candidate.mbid}
    alias_matches = defaultdict(set)
    for artist_id, alias, kind in _rows(snapshot, members, "artist_alias", ("artist", "name", "type")):
        key = normalized(alias)
        if kind != "3" and key in queries:
            alias_matches[artist_id].add(key)

    by_name = defaultdict(list)
    by_mbid = {}
    for source_id, mbid, name, kind, area, comment in _rows(
        snapshot, members, "artist", ("id", "gid", "name", "type", "area", "comment")
    ):
        names = alias_matches.get(source_id, set()) | ({normalized(name)} & queries)
        if not names and mbid not in pinned:
            continue
        area_codes = countries.get(area, set())
        country = next(iter(area_codes)) if len(area_codes) == 1 else None
        artist = Artist(source_id, mbid, name, types.get(kind), country, comment or None)
        by_mbid[mbid] = artist
        for key in names:
            by_name[key].append(artist)

    resolutions = []
    for candidate in candidates:
        options = by_name[candidate.query]
        if candidate.mbid:
            options = [by_mbid[candidate.mbid]] if candidate.mbid in by_mbid else []
        resolutions.append(_resolve(candidate, options))

    selected = {row.artist.source_id: row.artist for row in resolutions if row.artist}
    aliases = defaultdict(set)
    selectors = (("artist", {key.encode("ascii") for key in selected}),)
    for artist_id, name, kind in _rows(snapshot, members, "artist_alias", ("artist", "name", "type"), selectors):
        if kind != "3" and normalized(name) != normalized(selected[artist_id].name):
            aliases[artist_id].add(name)
    snapshot.check_unchanged()
    return resolutions, aliases


def _save_resolution(database, snapshot_id, control, control_run, resolution, aliases):
    candidate, artist = resolution.candidate, resolution.artist
    candidate_key = normalized(candidate.name)
    status, evidence = resolution.status, resolution.evidence
    artist_id = None
    if artist:
        identity = database.execute("""
            SELECT artist_id, state FROM music.external_identifiers
            WHERE identifier_type = 'mbid' AND entity_type = 'artist' AND value = %s
        """, (artist.mbid,)).fetchone()
        previous = database.execute("""
            SELECT artist_id FROM music.artist_catalog_candidates
            WHERE candidate_key = %s AND artist_id IS NOT NULL
        """, (candidate_key,)).fetchone()
        if identity and identity[1] != "active":
            status, evidence = "conflict", "inactive_local_mbid"
        elif previous and (not identity or identity[0] != previous[0]):
            status, evidence = "conflict", "different_local_identity"
        else:
            artist_id = _save_artist(database, snapshot_id, artist, identity, aliases)
            imported = bool(artist.mbid in control and control_run)
            _insert(database, "artist_catalog", ignore=True, artist_id=artist_id, source_snapshot_id=snapshot_id,
                    import_status="imported" if imported else "not_imported",
                    review_status="pending_review" if imported else "not_started",
                    discography_run_id=control_run if imported else None)
            if imported:
                database.execute("""
                    UPDATE music.artist_catalog
                    SET import_status = 'imported', review_status = 'pending_review', discography_run_id = %s
                    WHERE artist_id = %s AND import_status = 'not_imported'
                """, (control_run, artist_id))

    options = [
        {"mbid": option.mbid, "name": option.name, "artist_type": option.artist_type,
         "country_code": option.country_code, "disambiguation": option.disambiguation}
        for option in sorted(resolution.options, key=lambda value: value.mbid)
    ]
    database.execute("""
        INSERT INTO music.artist_catalog_candidates
            (candidate_key, requested_name, source_snapshot_id, match_status, artist_id, resolution_note, alternatives)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (candidate_key) DO UPDATE SET
            requested_name = excluded.requested_name, source_snapshot_id = excluded.source_snapshot_id,
            match_status = excluded.match_status, artist_id = coalesce(excluded.artist_id, artist_catalog_candidates.artist_id),
            resolution_note = excluded.resolution_note, alternatives = excluded.alternatives
    """, (candidate_key, candidate.name, snapshot_id, status, artist_id, evidence, Jsonb(options)))
    import_status, review_status = ("", "")
    if artist_id is not None:
        import_status, review_status = database.execute("""
            SELECT import_status, review_status FROM music.artist_catalog WHERE artist_id = %s
        """, (artist_id,)).fetchone()
    others = ";".join(option["mbid"] for option in options if artist_id is None or option["mbid"] != artist.mbid)
    return (candidate.name, artist.name if artist_id else "", artist.mbid if artist_id else "",
            artist.artist_type if artist_id else "", artist.country_code if artist_id else "", status,
            import_status, review_status, evidence, others)


def _save_artist(database, snapshot_id, artist, identity, aliases):
    if identity:
        artist_id = identity[0]
        database.execute("""
            UPDATE music.artists SET country_code = coalesce(country_code, %s),
                artist_type = coalesce(artist_type, %s), disambiguation = coalesce(disambiguation, %s)
            WHERE id = %s
        """, (artist.country_code, artist.artist_type, artist.disambiguation, artist_id))
    else:
        artist_id = _insert(database, "artists", returning=True, name=artist.name,
                            artist_type=artist.artist_type, country_code=artist.country_code,
                            disambiguation=artist.disambiguation)
        _insert(database, "external_identifiers", source_snapshot_id=snapshot_id, identifier_type="mbid",
                value=artist.mbid, artist_id=artist_id)
    with database.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO music.artist_aliases (artist_id, name, source_snapshot_id)
            VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
        """, [(artist_id, alias, snapshot_id) for alias in sorted(aliases.get(artist.source_id, ()))])
    return artist_id


def persist_catalog(database, snapshot, resolutions, aliases, control):
    if not database.execute("SELECT pg_try_advisory_xact_lock(%s)", (PUBLISH_LOCK,)).fetchone()[0]:
        raise ImportSourceError("Другой процесс импортирует музыкальный каталог")
    _insert(database, "source_snapshots", ignore=True, source_name="MusicBrainz", sha256=snapshot.digest,
            schema_version=str(snapshot.schema), exported_at=snapshot.exported_at, license="CC0-1.0",
            archive_format="tar.bz2", source_reference="https://musicbrainz.org/doc/MusicBrainz_Database/Download")
    snapshot_id = database.execute("""
        SELECT id FROM music.source_snapshots WHERE source_name = 'MusicBrainz' AND sha256 = %s
    """, (snapshot.digest,)).fetchone()[0]
    control_run = database.execute("""
        SELECT runs.id
        FROM music.import_runs AS runs JOIN music.source_snapshots AS sources ON sources.id = runs.source_snapshot_id
        WHERE runs.selection_sha256 = %s AND runs.status = 'completed'
            AND runs.checkpoints ? 'validation' AND sources.source_name = 'MusicBrainz'
        ORDER BY runs.id DESC LIMIT 1
    """, (selection_digest(sorted(control)),)).fetchone()
    return [
        _save_resolution(database, snapshot_id, control, control_run[0] if control_run else None, row, aliases)
        for row in resolutions
    ]


def import_artists(snapshot, members, manifest, report, *, preview=False):
    resolutions, aliases = resolve_candidates(snapshot, members, read_candidates(manifest))
    if preview:
        details = [
            {"name": row.candidate.name, "status": row.status, "evidence": row.evidence,
             "mbid": row.artist.mbid if row.artist else None,
             "options": [vars(value) for value in row.options]}
            for row in resolutions
        ]
        report.write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
        return dict(Counter(row.status for row in resolutions))

    control = set(CONTROL_ARTISTS.read_text(encoding="utf-8").split())
    settings = DatabaseSettings().database_url(user="crate_migrator")
    with psycopg.connect(host=settings.host, port=settings.port, dbname=settings.database,
                         user=settings.username, password=settings.password, connect_timeout=3) as database:
        database.execute("SET LOCAL ROLE crate_catalog_writer")
        rows = persist_catalog(database, snapshot, resolutions, aliases, control)
    with NamedTemporaryFile(dir=report.parent, suffix=".csv.tmp", mode="w", encoding="utf-8",
                            newline="", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(REPORT_FIELDS)
            for row in rows:
                writer.writerow("'" + field if isinstance(field, str) and field.lstrip().startswith(
                    ("=", "+", "-", "@")) else field for field in row)
            handle.close()
            temporary.replace(report)
        finally:
            handle.close()
            temporary.unlink(missing_ok=True)
    return dict(Counter(row[5] for row in rows))
