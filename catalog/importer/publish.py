import json
from collections import Counter

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from game.backend.config import DatabaseSettings

from .snapshot import ImportSourceError
from .staging import RULE_VERSION, emit


IDENTIFIERS = {
    "artists": ("artist", "artist_id"),
    "artist_credits": ("artist_credit", "credit_id"),
    "recordings": ("recording", "recording_id"),
    "release_groups": ("release_group", "release_group_id"),
    "releases": ("release", "release_id"),
    "release_tracks": ("release_track", "release_track_id"),
}
PUBLISH_LOCK = 5920640


class PublishConflict(ValueError):
    pass


def _insert(database, table, *, returning=False, ignore=False, **values):
    statement = sql.SQL("INSERT INTO music.{} ({}) VALUES ({})").format(
        sql.Identifier(table),
        sql.SQL(", ").join(map(sql.Identifier, values)),
        sql.SQL(", ").join(sql.Placeholder() for _ in values),
    )
    if ignore:
        statement += sql.SQL(" ON CONFLICT DO NOTHING")
    if returning:
        statement += sql.SQL(" RETURNING id")
    response = database.execute(statement, tuple(values.values()))
    if returning:
        return response.fetchone()[0]


class CatalogWriter:
    def __init__(self, source, database, snapshot_id, run_id):
        self.source = source
        self.database = database
        self.snapshot_id = snapshot_id
        self.run_id = run_id
        self.saved_ids = {}
        self.pending_ids = {}

    def _cached_id(self, entity, source_id, write):
        key = (entity, source_id)
        if key in self.saved_ids:
            return self.saved_ids[key]
        if key not in self.pending_ids:
            self.pending_ids[key] = write(source_id)
        return self.pending_ids[key]

    def finish_candidate(self, *, written):
        if written:
            self.saved_ids.update(self.pending_ids)
        self.pending_ids.clear()

    def _row(self, table, source_id):
        # Table names come from the fixed adapter, never from archive data.
        row = self.source.execute(f"SELECT * FROM {table} WHERE id = ?", (source_id,)).fetchone()
        if row is None:
            raise PublishConflict(f"{table}:{source_id}: отсутствует исходная запись")
        return row

    def _lookup(self, table, source_id):
        return self._row(table, source_id)["name"] if source_id is not None else None

    def _mbid(self, entity, value):
        return self.database.execute(
            """
            SELECT entity_id, state FROM music.external_identifiers
            WHERE identifier_type = 'mbid' AND entity_type = %s AND value = %s
            """,
            (entity, value),
        ).fetchone()

    def _entity(self, table, mbid, **values):
        entity, target = IDENTIFIERS[table]
        previous = self._mbid(entity, mbid)
        if previous is not None:
            if previous[1] != "active":
                raise PublishConflict(f"{entity} {mbid}: текущий MBID сопоставлен с {previous[1]}")
            return previous[0], False
        identity = _insert(self.database, table, returning=True, **values)
        _insert(
            self.database, "external_identifiers",
            source_snapshot_id=self.snapshot_id, identifier_type="mbid", value=mbid, **{target: identity},
        )
        return identity, True

    def artist(self, source_id):
        return self._cached_id("artist", source_id, self._artist)

    def _artist(self, source_id):
        row = self._row("artist", source_id)
        artist_type = self._lookup("artist_type", row["type"])
        return self._entity("artists", row["gid"], name=row["name"],
                            artist_type=artist_type, disambiguation=row["comment"] or None)[0]

    def credit(self, source_id):
        return self._cached_id("artist_credit", source_id, self._credit)

    def _credit(self, source_id):
        row = self._row("artist_credit", source_id)
        credit, created = self._entity("artist_credits", row["gid"], display_name=row["name"])
        members = [
            (member["position"], self.artist(member["artist"]), member["name"], member["join_phrase"])
            for member in self.source.execute(
                "SELECT * FROM artist_credit_name WHERE artist_credit = ? ORDER BY position", (source_id,)
            )
        ]
        if not created:
            previous = self.database.execute(
                """
                SELECT position, artist_id, credited_name, join_phrase
                FROM music.artist_credit_members WHERE credit_id = %s ORDER BY position
                """,
                (credit,),
            ).fetchall()
            if previous != members:
                raise PublishConflict(f"Кредит {row['gid']}: изменился состав участников")
            return credit
        for position, artist_id, name, join_phrase in members:
            _insert(self.database, "artist_credit_members", credit_id=credit, position=position,
                    artist_id=artist_id, credited_name=name, join_phrase=join_phrase)
        return credit

    def _release_group(self, source_id):
        return self._cached_id("release_group", source_id, self._write_release_group)

    def _write_release_group(self, source_id):
        row = self._row("release_group", source_id)
        group, _ = self._entity(
            "release_groups", row["gid"], title=row["name"], credit_id=self.credit(row["artist_credit"]),
            primary_type=self._lookup("release_group_primary_type", row["type"]),
        )
        for (kind,) in self.source.execute(
            "SELECT secondary_type FROM release_group_secondary_type_join WHERE release_group = ?", (source_id,)
        ):
            _insert(self.database, "release_group_secondary_types", ignore=True, release_group_id=group,
                    secondary_type=self._lookup("release_group_secondary_type", kind))
        return group

    def _release(self, source_id):
        return self._cached_id("release", source_id, self._write_release)

    def _write_release(self, source_id):
        row = self._row("release", source_id)
        release_group = self._release_group(row["release_group"])
        release_id, created = self._entity(
            "releases", row["gid"], release_group_id=release_group, credit_id=self.credit(row["artist_credit"]),
            title=row["name"], release_status=self._lookup("release_status", row["status"]),
        )
        if not created and self.database.execute(
            "SELECT release_group_id FROM music.releases WHERE id = %s", (release_id,)
        ).fetchone()[0] != release_group:
            raise PublishConflict(f"Релиз {row['gid']}: изменилась группа релизов")
        events = self.source.execute(
            """
            SELECT coalesce(codes.code, 'area:' || country.country) AS territory, date_year, date_month, date_day
            FROM release_country country LEFT JOIN iso_3166_1 codes ON codes.area = country.country
            WHERE country.release = ?
            UNION
            SELECT NULL, date_year, date_month, date_day
            FROM release_unknown_country WHERE release = ? AND date_year IS NOT NULL
            """,
            (source_id, source_id),
        )
        with self.database.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO music.release_events
                    (release_id, territory_code, release_year, release_month, release_day)
                VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING
                """,
                ((release_id, *event) for event in events),
            )
        return release_id

    def _track(self, source_id, recording):
        row = self._row("track", source_id)
        medium = self._row("medium", row["medium"])
        release = self._release(medium["release"])
        result = self.database.execute(
            "SELECT id FROM music.media WHERE release_id = %s AND position = %s",
            (release, medium["position"]),
        ).fetchone()
        medium_id = result[0] if result else _insert(
            self.database, "media", returning=True, release_id=release, position=medium["position"],
            title=medium["name"] or None, format=self._lookup("medium_format", medium["format"]),
        )
        track, created = self._entity(
            "release_tracks", row["gid"], medium_id=medium_id, recording_id=recording,
            credit_id=self.credit(row["artist_credit"]), position=row["position"],
            track_number=row["number"], title=row["name"], duration_ms=row["length"],
        )
        if not created and self.database.execute(
            "SELECT medium_id, position, recording_id FROM music.release_tracks WHERE id = %s",
            (track,),
        ).fetchone() != (medium_id, row["position"], recording):
            raise PublishConflict(f"Трек {row['gid']}: изменилась позиция или музыкальная запись")

    def _recording_identifiers(self, source_id, recording):
        for (isrc,) in self.source.execute("SELECT isrc FROM isrc WHERE recording = ?", (source_id,)):
            collision = self.database.execute(
                """
                SELECT recording_id FROM music.external_identifiers
                WHERE identifier_type = 'isrc' AND value = %s AND recording_id <> %s
                """,
                (isrc, recording),
            ).fetchone()
            if collision:
                raise PublishConflict(f"ISRC {isrc} связан с другой записью в локальном каталоге")
            _insert(self.database, "external_identifiers", ignore=True, source_snapshot_id=self.snapshot_id,
                    identifier_type="isrc", value=isrc, recording_id=recording)
        for (alias,) in self.source.execute("SELECT gid FROM recording_gid_redirect WHERE new_id = ?", (source_id,)):
            previous = self._mbid("recording", alias)
            if previous is None:
                _insert(self.database, "external_identifiers", source_snapshot_id=self.snapshot_id,
                        identifier_type="mbid", value=alias, state="alias", recording_id=recording)
            elif previous != (recording, "alias"):
                raise PublishConflict(f"Перенаправление MBID {alias} конфликтует с локальным каталогом")

    def recording(self, assessment):
        source_id = assessment["source_id"]
        row = self._row("recording", source_id)
        recording, _ = self._entity(
            "recordings", row["gid"], title=row["name"], credit_id=self.credit(row["artist_credit"]),
            duration_ms=row["length"], is_video=False, catalog_status="eligible",
        )
        self._recording_identifiers(source_id, recording)
        for source_track in assessment["official_track_ids"]:
            self._track(source_track, recording)
        for artist in assessment["artists"]:
            _insert(self.database, "recording_artists", ignore=True, recording_id=recording,
                    artist_id=self.artist(artist["source_id"]), import_run_id=self.run_id,
                    role=artist["role"],
                    evidence=Jsonb({"recording_mbid": row["gid"], "matched_track_mbids": artist["track_mbids"]}))
        return recording

    def review(self, assessment, *, recording_id=None):
        for reason in assessment["reasons"]:
            review_id = _insert(
                self.database, "catalog_review", returning=True, import_run_id=self.run_id,
                recording_id=recording_id, reason_code=reason,
                source_reference=Jsonb({"recording_mbid": assessment.get("mbid"),
                                        "recording_source_id": assessment["source_id"]}),
                evidence=Jsonb(assessment),
            )
            if assessment["status"] == "excluded":
                _insert(self.database, "catalog_review_decisions", review_id=review_id, decision="excluded",
                        decided_by=f"crate_importer:{RULE_VERSION}", note=reason)


def _start_run(database, profile):
    source_name = "synthetic_musicbrainz_fixture" if profile["fixture"] else "MusicBrainz"
    _insert(
        database, "source_snapshots", ignore=True, source_name=source_name,
        license="synthetic test data" if profile["fixture"] else "CC0-1.0",
        archive_format="tar.bz2", schema_version=str(profile["schema"]),
        exported_at=profile["exported_at"], sha256=profile["sha256"],
        source_reference=None if profile["fixture"] else "https://musicbrainz.org/doc/MusicBrainz_Database/Download",
    )
    snapshot_id = database.execute(
        "SELECT id FROM music.source_snapshots WHERE source_name = %s AND sha256 = %s",
        (source_name, profile["sha256"]),
    ).fetchone()[0]
    key = (snapshot_id, profile["selection_sha256"], profile["rules"])
    existing = database.execute(
        """
        SELECT id, status FROM music.import_runs
        WHERE source_snapshot_id = %s AND selection_sha256 = %s AND rule_version = %s
        """,
        key,
    ).fetchone()
    if existing is None:
        run_id = _insert(database, "import_runs", returning=True, source_snapshot_id=key[0],
                         selection_sha256=key[1], rule_version=key[2], status="running")
    else:
        run_id, status = existing
        if status == "completed":
            return snapshot_id, run_id, True
        database.execute(
            "UPDATE music.import_runs SET status = 'running', finished_at = NULL WHERE id = %s", (run_id,)
        )
    return snapshot_id, run_id, False


def _publish_records(source, database, snapshot_id, run_id):
    writer = CatalogWriter(source, database, snapshot_id, run_id)
    for (artist_id,) in source.execute("SELECT id FROM seeds ORDER BY id"):
        writer.artist(artist_id)
    writer.finish_candidate(written=True)

    totals = Counter(published=0, review=0, excluded=0, errors=0)
    for processed, (result,) in enumerate(
        source.execute("SELECT result FROM assessments ORDER BY recording"), start=1,
    ):
        if processed % 500 == 0:
            emit("publish_progress", run=run_id, processed=processed - 1, **totals)
        assessment = json.loads(result)
        if assessment["status"] != "accepted":
            writer.review(assessment)
            totals[assessment["status"]] += 1
            continue
        try:
            with database.transaction():
                recording = writer.recording(assessment)
        except (PublishConflict, psycopg.IntegrityError) as exc:
            writer.finish_candidate(written=False)
            conflict = str(exc) if isinstance(exc, PublishConflict) else exc.diag.constraint_name
            issue = assessment | {
                "status": "review", "reasons": ["catalog_conflict"], "conflict": conflict,
            }
            writer.review(issue)
            totals["review"] += 1
            totals["errors"] += 1
        else:
            writer.finish_candidate(written=True)
            if assessment["unconfirmed_seed_ids"]:
                issue = assessment | {"status": "review", "reasons": ["unconfirmed_collaborator"]}
                writer.review(issue, recording_id=recording)
                totals["collaborator_reviews"] += 1
            totals["published"] += 1
    return totals


def publish(source, *, allow_fixture=False, settings=None):
    profile = json.loads(source.execute("SELECT profile FROM job").fetchone()[0])
    if profile["rules"] != RULE_VERSION or not source.execute(
        "SELECT 1 FROM phases WHERE phase = 'validation'"
    ).fetchone():
        raise ImportSourceError("Сначала завершите проверку снимка текущей версией импортера")
    if profile["fixture"] and not allow_fixture:
        raise ImportSourceError("Публикация искусственной выгрузки разрешена только в интеграционных тестах")
    url = (settings or DatabaseSettings()).database_url(user="crate_migrator")
    with psycopg.connect(
        host=url.host, port=url.port, dbname=url.database, user=url.username,
        password=url.password, autocommit=True, connect_timeout=3,
    ) as database:
        database.execute("SET ROLE crate_catalog_writer")
        if not database.execute("SELECT pg_try_advisory_lock(%s)", (PUBLISH_LOCK,)).fetchone()[0]:
            raise ImportSourceError("Другой процесс уже публикует музыкальный каталог")
        with database.transaction():
            snapshot_id, run_id, completed = _start_run(database, profile)
        if completed:
            emit("publication_reused", run=run_id)
            return run_id
        try:
            with database.transaction():
                totals = _publish_records(source, database, snapshot_id, run_id)
                checkpoints = dict(source.execute("SELECT phase, counters FROM phases").fetchall())
                database.execute(
                    """
                    UPDATE music.import_runs
                    SET status = 'completed', finished_at = now(), counters = %s, checkpoints = %s
                    WHERE id = %s
                    """,
                    (Jsonb(totals), Jsonb({key: json.loads(value) for key, value in checkpoints.items()}), run_id),
                )
        except (Exception, KeyboardInterrupt) as exc:
            status = "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
            database.execute(
                "UPDATE music.import_runs SET status = %s, finished_at = now(), counters = %s WHERE id = %s",
                (status, Jsonb({"errors": 1}), run_id),
            )
            raise
        emit("publication_finished", run=run_id, **totals)
        return run_id
