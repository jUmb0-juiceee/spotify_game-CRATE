from datetime import datetime, timezone
import os
from uuid import uuid4

import pytest
from collections import defaultdict
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from game.backend.config import DatabaseSettings
from verification.musicbrainz import database, fingerprint
from verification.moderation import reverse_gaps
from verification.rules import (
    AVAILABLE, align, attribution, availability, choose, duplicate_map, identify, match_release, validate_observation,
)
from verification.storage import open_store


def track(title, duration=140000):
    return {"title":title,"duration":duration}


def position(kind, key, *, state=AVAILABLE, title=None, year=2020):
    return {"edition":key,"track":key,"eligible":True,"spotify":{"status":state},
            "release":{"type":kind,"group":key,"title":title or key,"secondary":[],"dates":[(None,year,None,None)]}}


def test_artist_requires_identity_evidence():
    first = {"id":"1","name":"Platina","aliases":[],"links":[]}
    second = first | {"id":"2","name":"Platina (2)"}
    assert identify("Платина",[],[],[first,second],[],{})["status"]=="unverified"
    links = [{"url":"https://www.discogs.com/artist/2-Platina","ended":False}]
    assert identify("Платина",[],links,[first,second],[],{})["id"]=="2"
    other = {"url":"https://www.discogs.com/artist/1","ended":False}
    assert identify("Платина",[],links+[other],[first,second],[],{})["status"]=="ambiguous"
    reference = {title:{"title":title,"complete":True,"status":"Official","tracks":[track(title),track(title+" end")]}
                 for title in ("First album","Second album")}
    credited = [r | {"credits":["2"]} for r in reference.values()]
    assert identify("Платина",[],links+[other],[first,second],credited,reference)["id"]=="2"


def test_release_and_tracklist_matching():
    tracks = [track("Opening"),track("Second")]
    assert align(tracks,tracks+[track("Bonus")])["status"]=="partial"
    assert align(tracks,[track("Opening",None),track("Second")])["status"]=="full"
    left = {"title":"Album","links":[],"barcode":"1234","dates":[("US",2020,None,None)],
            "catalog":[],"formats":["CD"],"tracks":tracks,"complete":True,"type":"album"}
    right = {"id":"1","title":"Album","barcodes":["1234"],"catalog":[],"date":"2020",
             "formats":["CD"],"tracks":tracks,"credits":["100"],"master":"master","country":"US","descriptions":["Album"]}
    assert match_release(left,[right],"100",2500)["id"]=="1"
    assert match_release(left,[right | {"credits":["200"]}],"100",2500)["status"]=="not_found"
    external = right | {"tracks":[track("Missing extra") | {"credits":[],"position":"B2"}]}
    gaps = reverse_gaps("100",[external,external | {"id":"2"}],{"local":left},{},defaultdict(set),set())
    assert len(gaps)==1 and gaps[0]["kind"]=="recording" and gaps[0]["observations"]==2


def test_attribution_uses_both_credits():
    assert attribution({"credit":["a"]},{"credits":["b"]},"a")=="credit_conflict"
    assert attribution({"credit":["a"]},{"credits":[]},"a")=="unverified"
    assert attribution({"credit":["a","b"]},{"credits":["a","c"]},"a")=="confirmed"


def test_duplicate_candidates_and_conflicting_chains():
    first = track("Song") | {"credit":["a"],"isrc_collisions":[{"other_recording_mbid":"b","other_source_id":2,"isrc":"same"}]}
    second = track("Song") | {"credit":["a"]}
    records = {"a":first,"b":second}
    pairs,roots = duplicate_map(records,{},[])
    assert pairs["a"]["b"]["status"]=="consistent_candidate" and not roots
    _,roots = duplicate_map(records,{"a":"b","b":"c"},[])
    assert "a" not in roots
    _,roots = duplicate_map(records,{"a":"b"},[])
    assert roots=={"a":"b"}


@pytest.mark.parametrize("qualifier",["Live","Remix","Acoustic","Radio Edit"])
def test_alternative_versions_remain_distinct(qualifier):
    assert align([track("Song")],[track(f"Song ({qualifier})")])["status"]=="mismatch"
    peers,roots = duplicate_map({"a":track("Song") | {"credit":["x"],"isrc_collisions":[
        {"other_recording_mbid":"b","other_source_id":2,"isrc":"same"}]},
        "b":track(f"Song ({qualifier})") | {"credit":["x"]}}, {}, [])
    assert peers["a"]["b"]["status"]=="different_version" and not roots


def test_album_priority_requires_current_evidence():
    album, single = position("album","Album",year=2021), position("single","Single")
    assert choose([single,album],require_current=True)[0]==album
    album["spotify"]["status"] = "SPOTIFY_REMOVED_CONFIRMED"
    assert choose([single,album],require_current=True)[0]==single


def test_unique_bonus_and_single_survive():
    bonus=position("album","deluxe",title="Album (Deluxe)")
    main=position("album","main",title="Album")
    single=position("single","unique")
    assert choose([bonus,main],require_current=True)[0]==main
    assert choose([bonus],require_current=True)[0]==bonus
    assert choose([single],require_current=True)[0]==single


def test_spotify_cannot_be_inferred_from_url_or_wrong_market():
    as_of = datetime(2026,12,19,tzinfo=timezone.utc)
    links=[{"url":"https://open.spotify.com/album/"+"A"*22}]
    assert availability(links,[],["US"],as_of,7)["status"]=="SPOTIFY_LINK_FOUND"
    assert choose([position("album","album",state="SPOTIFY_LINK_FOUND")],require_current=True)[0] is None
    proof={"status":AVAILABLE,"market":"GB","observed_at":as_of.isoformat(),"proof":"manual check",
           "official":True,"exact_version":True,"playable_track":True,"playable_release":True,
           "track_url":"https://open.spotify.com/track/"+"a"*22,"release_url":links[0]["url"]}
    validate_observation(proof)
    assert availability(links,[proof],["US"],as_of,7)["status"]=="SPOTIFY_LINK_FOUND"
    assert availability(links,[proof],["GB"],as_of,7)["status"]==AVAILABLE
    with pytest.raises(ValueError):
        validate_observation(proof | {"playable_track":False})


def test_resume_arbitrary_set_and_manual_corrections(tmp_path):
    a,b,c = (str(uuid4()) for _ in range(3))
    path = tmp_path/"research.sqlite3"
    change = {"artist":a,"recording":b,"kind":"exclude","excluded":True}
    with open_store(path) as store:
        first = store.job({"artists":[a,b]})
        store.attach(first,"source",a,{"artist":a,"checked":True})
        store.correct([change])
        store.correct([change])
    with open_store(path) as store:
        assert store.corrections()==[change]
        assert store.job({"artists":[a,b]})==first
        second = store.job({"artists":[a,c]})
        assert store.existing("source",a) and not store.existing("source",c)
        store.attach(second,"source",a)
        assert list(store.results(second))==[{"artist":a,"checked":True}]


@pytest.mark.integration
def test_postgres_is_read_only():
    settings=DatabaseSettings()
    if os.environ.get("CRATE_TEST_IMPORT_DATABASE")!="1" or not settings.postgres_db.startswith("crate_import_test_"):
        pytest.skip("Disposable PostgreSQL required")
    with database(settings) as connection:
        before=fingerprint(connection)
        with pytest.raises(DBAPIError), connection.begin_nested():
            connection.execute(text("DELETE FROM review.events WHERE false"))
        assert fingerprint(connection)==before
