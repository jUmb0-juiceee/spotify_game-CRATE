import os
from uuid import uuid4

import pytest
from sqlalchemy import MetaData, Table, create_engine, text
from sqlalchemy.exc import IntegrityError

from game.backend.config import DatabaseSettings


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("CRATE_TEST_DATABASE") != "1", reason="local PostgreSQL required"),
]


@pytest.fixture
def catalog():
    engine = create_engine(DatabaseSettings().database_url(user="crate_migrator"))
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            metadata = MetaData(schema="music")

            def table(name: str) -> Table:
                return Table(name, metadata, autoload_with=connection, resolve_fks=False)

            try:
                yield connection, table
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


def insert_id(connection, table, **values):
    return connection.scalar(table.insert().values(**values).returning(table.c.id))


def assert_rejected(connection, statement, *, constraint):
    with pytest.raises(IntegrityError) as error, connection.begin_nested():
        connection.execute(statement)
    assert error.value.orig.diag.constraint_name == constraint


@pytest.fixture
def import_run(catalog):
    connection, table = catalog
    snapshot_id = insert_id(
        connection,
        table("source_snapshots"),
        source_name="synthetic",
        license="test",
        archive_format="synthetic",
        schema_version="1",
        sha256=uuid4().hex * 2,
    )
    run_id = insert_id(
        connection,
        table("import_runs"),
        source_snapshot_id=snapshot_id,
        selection_sha256="b" * 64,
        rule_version="test-1",
    )
    return snapshot_id, run_id


def test_credits_recordings_and_editions_preserve_many_to_many_links(catalog, import_run):
    connection, table = catalog
    artist = table("artists")
    first_artist = insert_id(connection, artist, name="Same Name", disambiguation="first")
    second_artist = insert_id(connection, artist, name="Same Name", disambiguation="second")
    credit = insert_id(connection, table("artist_credits"), display_name="First & Second")
    connection.execute(
        table("artist_credit_members").insert(),
        [
            {"credit_id": credit, "artist_id": first_artist, "position": 0,
             "credited_name": "First", "join_phrase": " & "},
            {"credit_id": credit, "artist_id": second_artist, "position": 1,
             "credited_name": "Second", "join_phrase": ""},
        ],
    )
    recording = insert_id(connection, table("recordings"), credit_id=credit, title="Recording")
    for artist_id in (first_artist, second_artist):
        connection.execute(
            table("recording_artists").insert().values(
                recording_id=recording, artist_id=artist_id, import_run_id=import_run[1],
                evidence={"recording_credit": credit},
            )
        )

    group = insert_id(connection, table("release_groups"), title="Album", credit_id=credit)
    second_recording = insert_id(
        connection, table("recordings"), credit_id=credit, title="Another recording",
    )
    for title in ("Album", "Album reissue"):
        release = insert_id(
            connection, table("releases"), release_group_id=group, credit_id=credit, title=title,
        )
        medium = insert_id(connection, table("media"), release_id=release, position=1)
        tracks = table("release_tracks")
        connection.execute(
            tracks.insert().values(
                medium_id=medium, recording_id=recording, credit_id=credit, position=0,
                track_number="0", title="Recording",
            )
        )
        if title == "Album":
            connection.execute(
                tracks.insert().values(
                    medium_id=medium, recording_id=second_recording, credit_id=credit, position=1,
                    track_number="A1", title="Another recording",
                )
            )
            assert_rejected(
                connection,
                tracks.insert().values(
                    medium_id=medium, recording_id=second_recording, credit_id=credit, position=0,
                    track_number="0", title="Duplicate position",
                ),
                constraint="uq_release_track_position",
            )

    credits = table("recording_artists")
    credit_artists = credits.select().with_only_columns(credits.c.artist_id).where(
        credits.c.recording_id == recording,
    )
    assert set(connection.scalars(credit_artists)) == {
        first_artist, second_artist,
    }
    release_groups = connection.execute(
        text("""
            SELECT release.title, array_agg(track.recording_id ORDER BY track.position)
            FROM music.releases AS release
            JOIN music.media AS medium ON medium.release_id = release.id
            JOIN music.release_tracks AS track ON track.medium_id = medium.id
            WHERE release.release_group_id = :group
            GROUP BY release.id ORDER BY release.title
        """),
        {"group": group},
    ).all()
    assert release_groups == [("Album", [recording, second_recording]), ("Album reissue", [recording])]
    row = connection.execute(
        table("recordings").select().where(table("recordings").c.id == recording)
    ).one()
    assert (row.duration_ms, row.is_video, row.catalog_status) == (None, None, "pending")


def test_release_dates_accept_partial_metadata_and_reject_invalid_dates(catalog):
    connection, table = catalog
    credit = insert_id(connection, table("artist_credits"), display_name="Artist")
    group = insert_id(connection, table("release_groups"), credit_id=credit, title="Album")
    release = insert_id(
        connection, table("releases"), release_group_id=group, credit_id=credit, title="Album",
    )
    events = table("release_events")
    year_only = events.insert().values(release_id=release, release_year=2000)
    connection.execute(year_only)
    connection.execute(events.insert().values(
        release_id=release, release_year=2000, release_month=2, release_day=29,
    ))
    connection.execute(events.insert().values(release_id=release, territory_code="XW"))
    assert_rejected(connection, year_only, constraint="uq_release_event")
    for date in ({"release_month": 3, "territory_code": "XW"},
                 {"release_year": 1900, "release_month": 2, "release_day": 29}):
        assert_rejected(
            connection, events.insert().values(release_id=release, **date),
            constraint="ck_release_event_date",
        )


def test_external_ids_preserve_aliases_and_allow_isrc_collisions(catalog, import_run):
    connection, table = catalog
    credit = insert_id(connection, table("artist_credits"), display_name="Artist")
    recordings = table("recordings")
    first = insert_id(connection, recordings, credit_id=credit, title="One")
    second = insert_id(connection, recordings, credit_id=credit, title="Two")
    artist = insert_id(connection, table("artists"), name="Artist")
    ids = table("external_identifiers").insert().values(source_snapshot_id=import_run[0])

    mbid = str(uuid4())
    connection.execute(ids.values(identifier_type="mbid", value=mbid, recording_id=first))
    alias = str(uuid4())
    connection.execute(ids.values(identifier_type="mbid", value=alias, recording_id=first, state="alias"))
    assert_rejected(
        connection, ids.values(identifier_type="mbid", value=alias, recording_id=second),
        constraint="uq_external_mbid",
    )
    assert_rejected(
        connection, ids.values(identifier_type="mbid", value=str(uuid4()), recording_id=first),
        constraint="uq_external_active_mbid",
    )
    assert_rejected(
        connection, ids.values(identifier_type="mbid", value=str(uuid4()), recording_id=first, artist_id=artist),
        constraint="ck_external_identifier_target",
    )
    assert_rejected(
        connection, ids.values(identifier_type="mbid", value=str(uuid4()), recording_id=0),
        constraint="external_identifiers_recording_id_fkey",
    )
    isrc = "USAAA2600001"
    for recording_id in (first, second):
        connection.execute(ids.values(identifier_type="isrc", value=isrc, recording_id=recording_id))
    assert_rejected(
        connection, ids.values(identifier_type="isrc", value=isrc, recording_id=first),
        constraint="uq_external_recording_isrc",
    )


def test_canonical_links_preserve_recordings_and_reject_chains_and_cycles(catalog):
    connection, table = catalog
    credit = insert_id(connection, table("artist_credits"), display_name="Artist")
    recordings = table("recordings")
    first = insert_id(connection, recordings, credit_id=credit, title="Canonical")
    duplicate = insert_id(
        connection, recordings, credit_id=credit, title="Duplicate", canonical_recording_id=first,
    )
    third = insert_id(connection, recordings, credit_id=credit, title="Independent")

    for source, target in ((first, duplicate), (third, duplicate), (third, third)):
        statement = recordings.update().where(recordings.c.id == source).values(
            canonical_recording_id=target,
        )
        assert_rejected(connection, statement, constraint="fk_recordings_canonical")

    connection.execute(text("SET CONSTRAINTS music.fk_recordings_canonical DEFERRED"))
    connection.execute(recordings.update().where(recordings.c.id == first).values(
        canonical_recording_id=third,
    ))
    connection.execute(recordings.update().where(recordings.c.id == duplicate).values(
        canonical_recording_id=third,
    ))
    connection.execute(text("SET CONSTRAINTS music.fk_recordings_canonical IMMEDIATE"))
    rows = connection.execute(
        recordings.select().with_only_columns(recordings.c.id, recordings.c.canonical_recording_id)
        .where(recordings.c.id.in_([first, duplicate, third])).order_by(recordings.c.id)
    ).all()
    assert rows == [(first, third), (duplicate, third), (third, None)]


def test_review_stores_source_references_before_catalog_publication(catalog, import_run):
    connection, table = catalog
    reviews = table("catalog_review")
    review_id = insert_id(
        connection, reviews, import_run_id=import_run[1], reason_code="credit_conflict",
        source_reference={"recording_mbid": str(uuid4())}, evidence={"track_credit_missing": True},
    )
    decisions = table("catalog_review_decisions")
    for decision in ("excluded", "reopened", "accepted"):
        connection.execute(decisions.insert().values(
            review_id=review_id, decision=decision, decided_by="synthetic reviewer", note="fixture",
        ))
    review = connection.execute(reviews.select().where(reviews.c.id == review_id)).one()
    assert review.recording_id is None
    history = connection.scalars(
        decisions.select().with_only_columns(decisions.c.decision)
        .where(decisions.c.review_id == review_id).order_by(decisions.c.id)
    ).all()
    assert history == ["excluded", "reopened", "accepted"]
