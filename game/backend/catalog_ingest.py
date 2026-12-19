"""Import exact MusicBrainz entities or sourced administrator supplements."""
from threading import Lock
from time import monotonic, sleep
from typing import Annotated, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request as WebRequest, build_opener
from uuid import NAMESPACE_URL, UUID, uuid5
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, HttpUrl
from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import DBAPIError
from catalog.importer.validation import main_release_credit

from .auth import admin_user
from .catalog_admin import Input, mutation, one, rows

router = APIRouter(prefix="/api/admin/ingest", dependencies=[Depends(admin_user)])
Artist = Annotated[int, Field(gt=0, lt=2**63)]
Name = Annotated[str, Field(min_length=1, max_length=300, pattern=r"\S")]
Kind = Literal["album", "ep", "single", "other"]
REFERENCE = Annotated[str, Field(min_length=1, max_length=500)]
PAGE_SIZE = 8
MUSICBRAINZ = "https://musicbrainz.org"
agent = "CRATE/8.2 (https://github.com/jUmb0-juiceee/spotify_game-CRATE)"
request_lock = Lock()
last_request = 0.0


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def mbid(raw, kind):
    candidate = raw.strip()
    if "://" in candidate:
        parsed = urlsplit(candidate)
        parts = parsed.path.strip("/").split("/")
        if parsed.scheme != "https" or parsed.netloc not in {"musicbrainz.org", "www.musicbrainz.org"} or (
            len(parts) != 2 or parts[0] != kind
        ):
            raise HTTPException(422, f"Нужна ссылка MusicBrainz типа {kind}")
        candidate = parts[-1]
    try:
        return str(UUID(candidate))
    except ValueError as exc:
        raise HTTPException(422, "Некорректный MBID") from exc


def fetch(path, **params):
    global last_request
    url = f"{MUSICBRAINZ}/ws/2/{path}?{urlencode(params | {'fmt': 'json'})}"
    with request_lock:
        sleep(max(0, 1.1 - (monotonic() - last_request)))
        last_request = monotonic()
        try:
            with build_opener(NoRedirect()).open(WebRequest(url, headers={
                "User-Agent": agent, "Accept": "application/json",
            }), timeout=12) as result:
                body = result.read(8 * 1024 * 1024 + 1)
                if len(body) > 8 * 1024 * 1024:
                    raise HTTPException(502, "MusicBrainz вернул слишком большой ответ")
                return json.loads(body)
        except HTTPError as exc:
            if exc.code == 404:
                raise HTTPException(404, "MusicBrainz не нашёл указанный объект") from exc
            raise HTTPException(503, f"MusicBrainz временно недоступен (HTTP {exc.code})") from exc
        except (URLError, TimeoutError, ValueError) as exc:
            raise HTTPException(503, "MusicBrainz временно недоступен") from exc


def credit(entity, main=False):
    entries = entity.get("artist-credit") or []
    members = [(str(UUID(entry["artist"]["id"])),entry.get("joinphrase","")) for entry in entries]
    people = sorted(set(main_release_credit(members) if main else (artist for artist,_ in members)))
    display = "".join(entry["name"] + entry.get("joinphrase", "") for entry in entries)
    return people, display


def date_parts(date):
    fields = [int(value) for value in date.split("-") if value and value.isdigit()]
    return dict(zip(("year","month","day"), fields))


def release_payload(edition_id, recording_id=None, groups=None):
    release = fetch(f"release/{edition_id}", inc="artist-credits+recordings+release-groups+isrcs")
    group_id = str(UUID(release["release-group"]["id"]))
    if groups is None:
        groups = {}
    if group_id not in groups:
        groups[group_id] = fetch(f"release-group/{group_id}", inc="artist-credits")
    group = groups[group_id]
    owners, display = credit(release, main=True)
    group_owners, group_display = credit(group, main=True)
    tracks = []
    complete = bool(release.get("media"))
    for medium in release.get("media", []):
        available = medium.get("tracks", [])
        complete &= len(available) == medium.get("track-count")
        for track in available:
            recording = track["recording"]
            if recording_id and recording["id"] != recording_id:
                continue
            members, track_credit = credit(track)
            authors, recording_credit = credit(recording)
            # The API can omit nested recording credits. Fetch them rather than infer them from the edition.
            if not authors:
                recording = fetch(f"recording/{recording['id']}", inc="artist-credits+isrcs")
                authors, recording_credit = credit(recording)
            tracks.append({
                "track": str(UUID(track["id"])), "recording": str(UUID(recording["id"])),
                "title": track["title"], "recording_title": recording["title"],
                "artists": members, "recording_artists": authors, "credit": track_credit or recording_credit,
                "disc": medium["position"], "position": track["position"], "number": track["number"],
                "duration": track.get("length") or recording.get("length"), "isrcs": sorted(recording.get("isrcs") or []),
            })
    if not tracks:
        raise HTTPException(422, "В издании нет нужной записи или MusicBrainz не предоставил трек-лист")
    kind = (group.get("primary-type") or "other").lower()
    if kind not in {"album", "ep", "single"} or "Compilation" in group.get("secondary-types", []):
        kind = "other"
    return {"edition": edition_id, "group": group_id, "title": release["title"], "group_title": group["title"],
            "credit": group_display or display, "artists": owners, "group_artists": group_owners, "kind": kind,
            "status": release.get("status"), "dates": [date_parts(release.get("date") or group.get("first-release-date") or "")],
            "source": "musicbrainz", "reference": f"{MUSICBRAINZ}/release/{edition_id}",
            "complete": complete and not recording_id, "tracks": tracks}


def target(db, artist_id):
    return one(db, """
        SELECT x.value AS mbid,a.name FROM music.artist_catalog managed JOIN music.artists a ON a.id=managed.artist_id
        JOIN music.external_identifiers x ON x.entity_type='artist' AND x.artist_id=a.id
            AND x.identifier_type='mbid' AND x.state='active'
        WHERE a.id=:artist AND managed.import_status='imported'
    """, artist=artist_id)


def save(db, artist, actor, payload):
    command = text("SELECT review.add_supplement(:artist,:actor,:data)").bindparams(bindparam("data", type_=JSONB))
    try:
        return db.scalar(command, {"artist": artist, "actor": int(actor["id"]), "data": payload})
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "P0001":
            raise HTTPException(409, exc.orig.diag.message_primary) from exc
        raise


class MusicBrainzImport(Input):
    artist: Artist
    release: REFERENCE
    recording: REFERENCE | None = None


class Refresh(Input):
    artist: Artist
    scope: Literal["artist", "track_artist"] = "artist"
    offset: int = Field(default=0, ge=0, le=50000)
    recheck: bool = False


@router.post("/musicbrainz", dependencies=mutation)
def from_musicbrainz(request: Request, data: MusicBrainzImport, actor=Depends(admin_user)):
    with request.app.state.database.connect() as db:
        target(db, data.artist)
    payload = release_payload(mbid(data.release, "release"), mbid(data.recording, "recording") if data.recording else None)
    with request.app.state.database.begin() as db:
        changed = save(db, data.artist, actor, payload)
    return {"changed": int(changed), "group": payload["group"], "tracks": len(payload["tracks"])}


@router.post("/refresh", dependencies=mutation)
def refresh(request: Request, data: Refresh, actor=Depends(admin_user)):
    with request.app.state.database.connect() as db:
        owner = target(db, data.artist)["mbid"]
    response = fetch("release", **{data.scope: owner}, limit=PAGE_SIZE, offset=data.offset)
    editions = [str(UUID(entry["id"])) for entry in response.get("releases", ())]
    with request.app.state.database.connect() as db:
        known = {str(r["mbid"]) for r in rows(db, """
            SELECT mbid FROM review.editions WHERE mbid=ANY(CAST(:editions AS uuid[])) AND complete
        """, editions=editions)}
    changed = 0
    groups = {}
    for edition in editions:
        if edition in known and not data.recheck:
            continue
        payload = release_payload(edition, groups=groups)
        with request.app.state.database.begin() as db:
            changed += int(save(db, data.artist, actor, payload))
    next_offset = data.offset + len(editions)
    return {"changed": changed, "next": next_offset if editions and next_offset < response["release-count"] else None}


class Manual(Input):
    artist: Artist
    source: HttpUrl
    confirmed: Literal[True]
    edition: UUID | None = None
    title: Name
    kind: Kind = "album"
    year: int | None = Field(default=None, ge=1850, le=2100)
    track: Name | None = None
    recording: UUID | None = None
    disc: int = Field(default=1, ge=1, le=100)
    position: int = Field(default=1, ge=1, le=1000)
    duration: int | None = Field(default=None, gt=0, le=86_400_000)
    isrc: Annotated[str, Field(pattern=r"^[A-Z]{2}[A-Z0-9]{3}[0-9]{7}$")] | None = None


@router.post("/manual", dependencies=mutation)
def manual(request: Request, data: Manual, actor=Depends(admin_user)):
    with request.app.state.database.begin() as db:
        owner = target(db, data.artist)
        if data.edition:
            edition = one(db, """
                SELECT e.mbid,e.group_mbid,e.title,g.title AS group_title,g.category,e.status,e.dates,e.credit,
                    coalesce(c.artists,'{}') AS edition_artists,coalesce(gc.artists,'{}') AS group_artists
                FROM review.editions e JOIN review.groups g ON g.mbid=e.group_mbid
                LEFT JOIN review.source_credits c ON c.kind='edition' AND c.mbid=e.mbid
                LEFT JOIN review.source_credits gc ON gc.kind='group' AND gc.mbid=g.mbid
                WHERE e.mbid=:edition
            """, edition=data.edition)
        else:
            key = f"crate:manual:{owner['mbid']}:{data.kind}:{data.year}:{data.title.strip().casefold()}"
            edition = {"mbid": uuid5(NAMESPACE_URL, key+":edition"), "group_mbid": uuid5(NAMESPACE_URL,key),
                       "title": data.title.strip(), "group_title": data.title.strip(), "category": data.kind,
                       "dates": [{"year": data.year}], "credit":owner["name"], "status": "Official",
                       "edition_artists": [owner["mbid"]], "group_artists": [owner["mbid"]]}
        payload = {"edition":str(edition["mbid"]), "group":str(edition["group_mbid"]), "title":edition["title"],
                   "group_title":edition["group_title"], "kind":edition["category"], "credit":edition["credit"],
                   "status":edition["status"], "dates":edition["dates"], "artists":list(map(str,edition["edition_artists"])),
                   "group_artists":list(map(str,edition["group_artists"])), "tracks":[], "complete":False,
                   "source":"manual", "reference":str(data.source)}
        if data.track:
            key = f"crate:manual:{edition['mbid']}:{data.disc}:{data.position}"
            recording = data.recording or uuid5(NAMESPACE_URL, f"{key}:recording:{data.track.strip().casefold()}")
            payload["tracks"].append({
                "track":str(uuid5(NAMESPACE_URL,key)), "recording":str(recording), "title":data.track.strip(),
                "recording_title":data.track.strip(), "artists":[owner["mbid"]], "recording_artists":[owner["mbid"]],
                "credit":owner["name"],"disc":data.disc,"position":data.position,"number":str(data.position),
                "duration":data.duration,"isrcs":[data.isrc] if data.isrc else [],
            })
        changed = save(db, data.artist, actor, payload)
    return {"changed":int(changed),"group":payload["group"],"edition":payload["edition"],"tracks":len(payload["tracks"])}


class Link(Input):
    artist: Artist
    member: UUID
    representative: UUID
    proof: Annotated[str, Field(min_length=5, max_length=500, pattern=r"\S")]


@router.post("/group-link", dependencies=mutation)
def group_link(request: Request, data: Link, actor=Depends(admin_user)):
    with request.app.state.database.begin() as db:
        try:
            db.execute(text("SELECT review.set_group_link(:artist,:actor,:member,:root,:proof)"),
                       dict(artist=data.artist, actor=int(actor["id"]), member=data.member,
                            root=data.representative, proof=data.proof))
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == "P0001":
                raise HTTPException(409, exc.orig.diag.message_primary) from exc
            raise
    return {"group": data.representative}
