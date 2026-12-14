import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from game.backend.config import DatabaseSettings
from game.backend.main import app
from test_auth import TOKEN, signed

ORIGIN = "https://crate.example.test"
ADMIN = "/api/admin/catalog"
pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def data():
    settings = DatabaseSettings()
    if os.environ.get("CRATE_TEST_IMPORT_DATABASE") != "1" or not settings.postgres_db.startswith("crate_import_test_"):
        pytest.skip("Disposable catalog integration database required")
    engine = create_engine(settings.database_url(user="crate_migrator"))
    keys = {key: uuid4() for key in ("recording", "peer", "group", "edition", "alt", "first", "second", "repeat", "outside")}
    with engine.begin() as db:
        source = db.scalar(text("""
            INSERT INTO music.source_snapshots(source_name,license,archive_format,schema_version,sha256)
            VALUES ('admin-test','test','synthetic','1',:sha) RETURNING id
        """), {"sha": uuid4().hex * 2})
        run = db.scalar(text("""
            INSERT INTO music.import_runs(source_snapshot_id,selection_sha256,rule_version,status)
            VALUES (:source,:sha,'admin-fixture','completed') RETURNING id
        """), {"source": source, "sha": uuid4().hex * 2})
        artist = db.scalar(text("INSERT INTO music.artists(name,country_code) VALUES ('Control Artist','GB') RETURNING id"))
        other = db.scalar(text("INSERT INTO music.artists(name) VALUES ('Guest Admin Fixture') RETURNING id"))
        params = dict(keys, source=source, run=run, artist=artist, other=other)
        db.execute(text("""
            INSERT INTO music.artist_catalog(artist_id,source_snapshot_id,import_status,review_status,discography_run_id)
            VALUES (:artist,:source,'imported','pending_review',:run),(:other,:source,'imported','pending_review',:run)
        """), params)
        db.execute(text("INSERT INTO music.artist_aliases VALUES (:artist,'Unique Alias',:source)"), params)
        db.execute(text("""
            INSERT INTO review.candidates VALUES
              (:recording,:run,1,'Control Song','Control Artist',130000,'accepted','{"reasons":[]}','{GBABC1100001}'),
              (:peer,:run,2,'Alternate Song','Control Artist',140000,'review','{"reasons":["shared_isrc"]}','{GBABC1100001}')
        """), params)
        db.execute(text("""
            INSERT INTO review.candidate_artists VALUES (:recording,:artist),(:peer,:artist),(:recording,:other)
        """), params)
        db.execute(text("INSERT INTO review.groups VALUES (:group,:run,'Control Album','Control Artist','album')"), params)
        db.execute(text("INSERT INTO review.artist_groups VALUES (:artist,:group,false),(:other,:group,true)"), params)
        db.execute(text("""
            INSERT INTO review.editions(mbid,group_mbid,title,credit,status,dates,published,complete) VALUES
               (:edition,:group,'Original','Control Artist','Official','[{"year": 1999, "month": null, "day": null}]',true,true),
               (:alt,:group,'Deluxe','Control Artist','Official','[]',true,true)
        """), params)
        db.execute(text("""
            INSERT INTO review.positions(mbid,edition_mbid,candidate_mbid,disc,position,number,title,credit,duration_ms,published,recording_mbid) VALUES
               (:first,:edition,:recording,1,1,'1','Control Song','Control Artist',130000,true,:recording),
               (:second,:edition,:peer,1,2,'2','Alternate Song','Control Artist',140000,true,:peer),
               (:repeat,:alt,:recording,1,1,'1','Control Song','Control Artist',130000,true,:recording),
               (:outside,:alt,NULL,1,2,'2','Outside selection','Guest',NULL,false,:outside)
        """), params)
        pair = db.scalar(text("""
            INSERT INTO review.duplicate_pairs(left_mbid,right_key,right_mbid,isrcs)
            VALUES (:recording,:peer_key,:peer,'{GBABC1100001}') RETURNING id
        """), dict(params, peer_key=str(keys["peer"])))
        # A published original stays immutable even when manual decisions change.
        credit = db.scalar(text("INSERT INTO music.artist_credits(display_name) VALUES ('Control Artist') RETURNING id"))
        published = db.scalar(text("""
            INSERT INTO music.recordings(title,credit_id,catalog_status) VALUES ('Source song',:credit,'eligible') RETURNING id
        """), {"credit": credit})
        db.execute(text("""
            INSERT INTO music.external_identifiers(source_snapshot_id,identifier_type,value,recording_id)
            VALUES (:source,'mbid',:mbid,:id)
        """), {"source": source, "mbid": str(keys["recording"]), "id": published})
        db.execute(text("""
            INSERT INTO music.recording_artists(recording_id,artist_id,import_run_id,evidence)
            VALUES (:recording,:artist,:run,jsonb_build_object('fixture',true))
        """), {"recording": published,"artist": artist,"run": run})
    try:
        yield engine, dict({k: str(v) for k,v in keys.items()}, artist=artist, other=other, pair=pair, published=published)
    finally:
        with engine.begin() as db:
            cleanup = (
                "DELETE FROM review.events WHERE actor=(SELECT id FROM game.users WHERE telegram_user_id=431223)",
                "DELETE FROM review.duplicate_pairs WHERE id=:pair",
                "DELETE FROM review.positions WHERE edition_mbid IN (:edition,:alt)",
                "DELETE FROM review.editions WHERE group_mbid=:group",
                "DELETE FROM review.artist_groups WHERE group_mbid=:group",
                "DELETE FROM review.groups WHERE mbid=:group",
                "DELETE FROM review.candidate_artists WHERE mbid IN (:recording,:peer)",
                "DELETE FROM review.candidates WHERE run_id=:run",
                "DELETE FROM music.external_identifiers WHERE recording_id=:published",
                "DELETE FROM music.recording_artists WHERE recording_id=:published",
                "DELETE FROM music.recordings WHERE id=:published",
                "DELETE FROM music.artist_credits WHERE id=:credit",
                "DELETE FROM music.artist_aliases WHERE artist_id=:artist",
                "DELETE FROM music.artist_catalog WHERE artist_id IN (:artist,:other)",
                "DELETE FROM music.artists WHERE id IN (:artist,:other)",
                "DELETE FROM music.import_runs WHERE id=:run",
                "DELETE FROM music.source_snapshots WHERE id=:source",
            )
            for statement in cleanup:
                db.execute(text(statement), dict(params, pair=pair, published=published, credit=credit))
        engine.dispose()


@pytest.fixture
def api(monkeypatch, data):
    engine, keys = data
    monkeypatch.setenv("APP_ORIGIN", ORIGIN)
    monkeypatch.setenv("DEV_AUTH_ENABLED", "false")
    monkeypatch.setenv("APP_ENVIRONMENT", "development")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    with engine.begin() as db:
        db.execute(text("UPDATE game.users SET role='user' WHERE telegram_user_id=431223"))
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get(ADMIN + "/statistics").status_code == 401
        assert client.post("/api/auth/telegram", headers={"Origin": ORIGIN},
                           json={"init_data": signed(431223)}).status_code == 200
        assert client.get(ADMIN + "/statistics").status_code == 403
        with engine.begin() as db:
            db.execute(text("UPDATE game.users SET role='admin' WHERE telegram_user_id=431223"))
        yield client, engine, keys


def test_catalog_navigation_and_origin(api):
    client, _, k = api
    assert client.get(ADMIN + "/statistics").status_code == 200
    artist = client.get(ADMIN + "/artists?q=Unique+Alias&country=GB&sort=recordings").json()["items"][0]
    assert artist["id"] == k["artist"]
    assert (artist["available"], artist["total"]) == (1, 2)
    groups = client.get(ADMIN + f"/artists/{k['artist']}/groups").json()["items"]
    assert [(row["mbid"], row["editions"]) for row in groups] == [(k["group"], 2)]
    assert len(client.get(ADMIN + f"/groups/{k['group']}/editions").json()["items"]) == 2
    tracks = client.get(ADMIN + f"/editions/{k['alt']}?artist_id={k['artist']}").json()["items"]
    assert [row["candidate_mbid"] for row in tracks] == [k["recording"], None]
    recording = client.get(ADMIN + f"/recordings/{k['recording']}?artist_id={k['artist']}").json()
    assert len(recording["items"]) == 2
    assert client.post(ADMIN + f"/recordings/{k['recording']}/decision", headers={"Origin": "https://other.example"},
                       json={"scope": "admission", "decision": "approved", "version": None}).status_code == 403
    # The DB login can append audited events but cannot overwrite source data, evidence or history.
    with app.state.database.begin() as db:
        for sql in ("UPDATE music.recordings SET title='tamper' WHERE false",
                    "UPDATE review.candidates SET title='tamper' WHERE false",
                    "DELETE FROM review.events WHERE false"):
            with pytest.raises(ProgrammingError), db.begin_nested():
                db.execute(text(sql))


def test_decisions_bulk_requests_and_resume(api):
    client, engine, k = api
    headers = {"Origin": ORIGIN}
    def post(path, payload):
        return client.post(ADMIN + path, json=payload, headers=headers)
    def decide(scope, decision, version=None, **extra):
        return post(f"/recordings/{k['recording']}/decision", dict(scope=scope, decision=decision, version=version, **extra))

    approved = decide("admission", "approved", comment="Confirmed recording")
    assert approved.status_code == 200, approved.text
    assert decide("admission", "rejected").status_code == 409
    assert decide("artist", "rejected", artist_id=k["artist"]).status_code == 200
    result = client.get(ADMIN + f"/recordings/{k['recording']}").json()
    assert result["recording"]["admission"] == "approved"
    assert [a["decision"] for a in result["artists"] if a["artist_id"] == k["other"]] == [None]
    assert decide("admission", "undo", approved.json()["id"]).status_code == 200
    assert client.get(ADMIN + f"/recordings/{k['recording']}").json()["recording"]["admission"] is None

    payload = {"artist_id": k["artist"], "edition": k["edition"], "decision": "approved",
               "items": [{"mbid": k["first"], "version": None}, {"mbid": k["repeat"], "version": None}],
               "confirmed_count": 2}
    assert post("/editions/decisions", payload).status_code == 422
    edition = client.get(ADMIN + f"/editions/{k['edition']}?artist_id={k['artist']}").json()
    assert edition["items"][0]["placement"] is None
    payload["items"][1]["mbid"] = k["second"]
    assert post("/editions/decisions", payload).json()["changed"] == 2
    assert client.get(ADMIN + f"/editions/{k['alt']}?artist_id={k['artist']}").json()["items"][0]["placement"] is None
    assert client.get(ADMIN + f"/editions/{k['edition']}?artist_id={k['other']}").json()["items"][0]["placement"] is None
    assert post(f"/artists/{k['artist']}/progress", {"version": None, "decision": "verified"}).status_code == 409
    assert post(f"/editions/{k['edition']}/progress?artist_id={k['artist']}", {"version": None, "decision": "verified"}).status_code == 200

    pair = client.get(ADMIN + f"/duplicates/{k['pair']}").json()
    assert len(pair["recordings"]) == 2 and pair["pair"]["isrcs"] == ["GBABC1100001"]
    decision = post(f"/duplicates/{k['pair']}", {"version": None, "decision": "duplicate", "canonical": k["recording"]})
    assert decision.status_code == 200, decision.text
    assert client.get(ADMIN + f"/recordings/{k['peer']}").json()["recording"]["canonical"] == k["recording"]
    assert post(f"/duplicates/{k['pair']}", {"version": decision.json()["id"], "decision": "undo"}).status_code == 200
    assert client.get(ADMIN + f"/recordings/{k['peer']}").json()["recording"]["canonical"] is None
    assert post("/requests", {"artist_id": k["artist"], "kind": "release", "title": "Missing album"}).status_code == 201
    saved = {"artist_id": k["artist"], "group": k["group"], "edition": k["edition"]}
    assert post("/checkpoint", saved).status_code == 200
    with TestClient(app, base_url=ORIGIN, cookies=dict(client.cookies)) as reopened:
        assert reopened.get(ADMIN + "/checkpoint").json() == saved
        history = reopened.get(ADMIN + f"/history?target={k['recording']}").json()["items"]
        assert any(row["comment"] == "Confirmed recording" and row["actor"] for row in history)
        assert any(row["previous"] == {"decision": "approved"} and row["value"] is None for row in history)
        assert reopened.get(ADMIN + f"/requests?artist_id={k['artist']}").json()["items"][0]["value"]["title"] == "Missing album"
    with engine.connect() as db:
        assert db.execute(text("SELECT title,catalog_status,canonical_recording_id FROM music.recordings WHERE id=:id"),
                          {"id": k["published"]}).one() == ("Source song", "eligible", None)
