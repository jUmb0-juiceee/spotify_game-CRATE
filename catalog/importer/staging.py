import json
import sqlite3
import sys
from dataclasses import dataclass
from hashlib import sha256
from itertools import batched
from pathlib import Path

from .snapshot import ImportSourceError, Snapshot, archive_members, canonical_mbid, projected_rows


RULE_VERSION = "catalog-3.1"
STAGING_VERSION = 2
BATCH_SIZE = 2000


@dataclass(frozen=True)
class Projection:
    source: str
    columns: str
    target: str = ""
    where: str = "1"
    key: str = ""
    distinct: bool = False
    extra: str = ""
    selectors: tuple[tuple[str, str], ...] = ()

    @property
    def table(self):
        return self.target or self.source

    @property
    def inputs(self):
        return tuple(self.columns.split())

    @property
    def where_inputs(self):
        return tuple(self.extra.split())


def redirects():
    return Projection(
        "recording_gid_redirect", "gid new_id",
        where="new_id IN (SELECT id FROM candidates)", key="gid",
        selectors=(("new_id", "SELECT id FROM candidates"),),
    )


PHASES = {
    "artists_and_reference_data": [
        Projection("artist", "id gid", "seeds", "gid IN (SELECT gid FROM requested)", "id"),
        *(Projection(name, "id name", key="id") for name in (
            "artist_type", "release_status", "release_group_primary_type",
            "release_group_secondary_type", "medium_format",
        )),
        Projection("iso_3166_1", "area code", key="area, code"),
    ],
    "seed_credits": [
        Projection("artist_credit_name", "artist_credit", "seed_credits",
                   "artist IN (SELECT id FROM seeds)", "artist_credit", True, extra="artist",
                   selectors=(("artist", "SELECT id FROM seeds"),)),
    ],
    "candidates": [
        Projection("recording", "id", "candidates", "artist_credit IN (SELECT artist_credit FROM seed_credits)",
                   "id", True, extra="artist_credit",
                   selectors=(("artist_credit", "SELECT artist_credit FROM seed_credits"),)),
        Projection("track", "recording", "track_candidates",
                   "artist_credit IN (SELECT artist_credit FROM seed_credits)", "recording", True,
                   extra="artist_credit", selectors=(("artist_credit", "SELECT artist_credit FROM seed_credits"),)),
    ],
    "recordings_and_tracks": [
        Projection("recording", "id gid name artist_credit length video",
                   where="id IN (SELECT id FROM candidates)", key="id",
                   selectors=(("id", "SELECT id FROM candidates"),)),
        Projection("track", "id gid recording medium position number name artist_credit length is_data_track",
                   where="recording IN (SELECT id FROM candidates)", key="id",
                   selectors=(("recording", "SELECT id FROM candidates"),)),
        Projection("isrc", "recording isrc", where="recording IN (SELECT id FROM candidates)",
                   key="recording, isrc", selectors=(("recording", "SELECT id FROM candidates"),)),
        redirects(),
    ],
    "media_and_isrc_conflicts": [
        Projection("medium", "id release position format name", where="id IN (SELECT medium FROM track)", key="id",
                   selectors=(("id", "SELECT DISTINCT medium FROM track"),)),
        Projection("isrc", "recording isrc", "isrc_matches", "isrc IN (SELECT isrc FROM isrc)",
                   "recording, isrc", selectors=(("isrc", "SELECT DISTINCT isrc FROM isrc"),)),
    ],
    "releases": [
        Projection("release", "id gid name artist_credit release_group status",
                   where="id IN (SELECT release FROM medium) OR artist_credit IN (SELECT artist_credit FROM seed_credits)",
                   key="id", selectors=(("id", "SELECT DISTINCT release FROM medium"),
                                       ("artist_credit", "SELECT artist_credit FROM seed_credits"))),
    ],
    "release_groups": [
        Projection("release_country", "release country date_year date_month date_day",
                   where="release IN (SELECT id FROM release)", key="release, country",
                   selectors=(("release", "SELECT id FROM release"),)),
        Projection("release_unknown_country", "release date_year date_month date_day",
                   where="release IN (SELECT id FROM release)", key="release",
                   selectors=(("release", "SELECT id FROM release"),)),
        Projection("release_group", "id gid name artist_credit type",
                   where="id IN (SELECT release_group FROM release)", key="id",
                   selectors=(("id", "SELECT DISTINCT release_group FROM release"),)),
        Projection("release_group_secondary_type_join", "release_group secondary_type",
                   where="release_group IN (SELECT release_group FROM release)", key="release_group, secondary_type",
                   selectors=(("release_group", "SELECT DISTINCT release_group FROM release"),)),
    ],
    "credits": [
        *(Projection(source, columns, where=f"{key.split(',')[0]} IN (SELECT id FROM used_credits)", key=key,
                     selectors=((key.split(",")[0], "SELECT id FROM used_credits"),))
          for source, columns, key in (
              ("artist_credit", "id gid name artist_count", "id"),
              ("artist_credit_name", "artist_credit position artist name join_phrase", "artist_credit, position"),
          )),
    ],
    "credit_artists": [
        Projection("artist", "id gid name type comment",
                   where="id IN (SELECT artist FROM artist_credit_name UNION SELECT id FROM seeds)", key="id",
                   selectors=(("id", "SELECT artist FROM artist_credit_name UNION SELECT id FROM seeds"),)),
    ],
}

TEXT_COLUMNS = {"gid", "name", "comment", "code", "isrc", "video", "is_data_track", "number", "join_phrase"}


def emit(event: str, **fields) -> None:
    print(json.dumps({"event": event, **fields}, ensure_ascii=True), file=sys.stderr, flush=True)


def parse_artists(path: Path) -> list[str]:
    try:
        values = {canonical_mbid(line.strip()) for line in path.read_text(encoding="utf-8-sig").splitlines()
                  if line.strip()}
    except ValueError as exc:
        raise ImportSourceError("Список артистов должен содержать один MBID на строку") from exc
    if not 1 <= len(values) <= 8:
        raise ImportSourceError("Для контрольной выборки нужен список от одного до восьми уникальных MBID")
    return sorted(values)


def selection_digest(artists: list[str]) -> str:
    return sha256("\n".join(artists).encode()).hexdigest()


def open_work(path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    target = path.resolve().as_uri() + "?mode=ro" if read_only else path
    connection = sqlite3.connect(target, timeout=1, isolation_level=None, uri=read_only)
    connection.row_factory = sqlite3.Row
    return connection


def initialize(connection, snapshot: Snapshot, artists: list[str], fixture: bool):
    profile = {
        "sha256": snapshot.digest, "schema": snapshot.schema, "exported_at": snapshot.exported_at,
        "selection_sha256": selection_digest(artists), "rules": RULE_VERSION,
        "staging": STAGING_VERSION, "fixture": fixture,
    }
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute("CREATE TABLE IF NOT EXISTS job (profile TEXT NOT NULL)")
        previous = connection.execute("SELECT profile FROM job").fetchone()
        if previous is not None and json.loads(previous[0]) != profile:
            raise ImportSourceError("Рабочий каталог уже связан с другой выгрузкой, выборкой или версией правил")
        if previous is None:
            connection.execute("INSERT INTO job VALUES (?)", (json.dumps(profile),))
            connection.execute("CREATE TABLE phases (phase TEXT PRIMARY KEY, counters TEXT NOT NULL)")
            connection.execute("CREATE TABLE requested (gid TEXT PRIMARY KEY)")
            connection.executemany("INSERT INTO requested VALUES (?)", ((gid,) for gid in artists))
            connection.execute("CREATE TABLE assessments (recording INTEGER PRIMARY KEY, result TEXT NOT NULL)")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _read_projection(connection, snapshot, spec, stream, phase):
    fields = ", ".join(spec.inputs)
    definition = ", ".join(
        f"{name} {'TEXT' if name in TEXT_COLUMNS else 'INTEGER'}"
        for name in dict.fromkeys((*spec.inputs, *spec.where_inputs))
    )
    existing_fields = ", ".join(
        f"{name} {'TEXT' if name in TEXT_COLUMNS else 'INTEGER'}" for name in spec.inputs
    )
    connection.execute(
        f"CREATE TABLE {spec.table} ({existing_fields}, PRIMARY KEY ({spec.key})) WITHOUT ROWID"
    )
    connection.execute(f"CREATE TEMP TABLE transfer ({definition})")
    inputs = tuple(dict.fromkeys((*spec.inputs, *spec.where_inputs)))
    binds = ", ".join("?" for _ in inputs)
    conflict = "OR IGNORE" if spec.distinct else ""
    copy = f"INSERT {conflict} INTO {spec.table} SELECT {fields} FROM transfer WHERE {spec.where}"
    read = saved = 0
    emit("table_started", phase=phase, table=spec.source)
    selectors = _bounded_selectors(connection, spec.selectors)
    numeric = tuple(index for index, name in enumerate(inputs) if name not in TEXT_COLUMNS)
    for batch in batched(projected_rows(stream, spec.source, snapshot.schema, inputs, selectors), BATCH_SIZE):
        try:
            converted = []
            for position, row in enumerate(batch, start=read + 1):
                if row is None:
                    continue
                values = list(row)
                for index in numeric:
                    if values[index] is not None:
                        try:
                            values[index] = int(values[index])
                        except ValueError as exc:
                            raise ImportSourceError(
                                f"{spec.source}:{position}: {inputs[index]} должен быть целым числом"
                            ) from exc
                converted.append(values)
            if converted:
                connection.executemany(f"INSERT INTO transfer VALUES ({binds})", converted)
                saved += connection.execute(copy).rowcount
                connection.execute("DELETE FROM transfer")
        except sqlite3.IntegrityError as exc:
            raise ImportSourceError(
                f"{spec.source}: конфликт ключей в строках {read + 1}–{read + len(batch)}"
            ) from exc
        read += len(batch)
        if read % 100_000 == 0:
            emit("table_progress", phase=phase, table=spec.source, rows=read, selected=saved, errors=0)
    connection.execute("DROP TABLE transfer")
    emit("table_finished", phase=phase, table=spec.source, rows=read, selected=saved, errors=0)
    return {"read": read, "selected": saved}


def _bounded_selectors(connection, selectors):
    result = []
    for column, query in selectors:
        matches = set()
        for (value,) in connection.execute(query):
            if value is not None:
                matches.add(str(value).encode("ascii"))
            if len(matches) > 250_000:
                return ()
        result.append((column, matches))
    return result


def extract_phase(connection, snapshot, phase, projections, members=archive_members):
    connection.execute("BEGIN IMMEDIATE")
    try:
        previous = connection.execute("SELECT 1 FROM phases WHERE phase = ?", (phase,)).fetchone()
        if previous:
            emit("phase_reused", phase=phase)
            connection.commit()
            return
        by_member = {f"mbdump/{spec.source}": spec for spec in projections}
        counters = {}
        for member, stream in members(snapshot.path, set(by_member)):
            spec = by_member[member]
            counters[spec.source] = _read_projection(connection, snapshot, spec, stream, phase)
        _finish_phase(connection, phase)
        snapshot.check_unchanged()
        connection.execute("INSERT INTO phases VALUES (?, ?)", (phase, json.dumps(counters)))
        connection.commit()
        emit("phase_finished", phase=phase)
    except BaseException:
        connection.rollback()
        raise


def _finish_phase(connection, phase):
    if phase == "artists_and_reference_data":
        missing = connection.execute("SELECT gid FROM requested EXCEPT SELECT gid FROM seeds").fetchall()
        if missing:
            raise ImportSourceError("MBID отсутствуют среди актуальных артистов снимка: "
                                    + ", ".join(row[0] for row in missing))
    elif phase == "candidates":
        connection.execute("INSERT OR IGNORE INTO candidates SELECT recording FROM track_candidates")
    elif phase == "recordings_and_tracks":
        connection.execute("CREATE INDEX track_recording ON track (recording)")
        connection.execute("CREATE INDEX track_medium ON track (medium)")
        connection.execute("CREATE INDEX candidate_isrc ON isrc (isrc)")
        connection.execute("CREATE INDEX recording_redirect_target ON recording_gid_redirect (new_id)")
    elif phase == "media_and_isrc_conflicts":
        connection.execute("CREATE INDEX isrc_match_value ON isrc_matches (isrc, recording)")
    elif phase == "release_groups":
        connection.execute("""
            CREATE TABLE used_credits AS
            SELECT artist_credit AS id FROM recording
            UNION SELECT artist_credit FROM track
            UNION SELECT artist_credit FROM release
            UNION SELECT artist_credit FROM release_group
        """)
        connection.execute("CREATE UNIQUE INDEX used_credit_id ON used_credits (id)")
