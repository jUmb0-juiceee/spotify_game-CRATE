"""Administrator workspace over the same live catalog used by players."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from .auth import admin_user
from .catalog import ArtistId, base_edition, release_group
from .catalog_admin import LOCK, Input, append, mutation, one, rows

router = APIRouter(prefix="/api/admin/workspace", dependencies=[Depends(admin_user)])


@router.get("/artists")
def artists(request: Request):
    with request.app.state.database.connect() as db:
        return rows(db, """
            SELECT a.id,a.name FROM music.artists a
            JOIN music.artist_catalog managed ON managed.artist_id=a.id
            WHERE managed.import_status='imported' ORDER BY lower(a.name),a.id
        """)


@router.get("/discography")
def discography(request: Request, artist: ArtistId):
    with request.app.state.database.connect() as db:
        name = one(db, "SELECT id,name FROM music.artists WHERE id=:artist", artist=artist)
        releases = rows(db, """
            SELECT group_id AS id,min(group_title) AS title,min(category) AS kind,bool_and(guest) AS guest,
                min((SELECT min((date->>'year')::int) FROM jsonb_array_elements(dates) date)) AS year
            FROM (
                SELECT group_id,edition_id,group_title,category,guest,dates
                FROM review.catalog_slots WHERE artist_id=:artist
                UNION
                SELECT e.group_id,e.edition_id,e.group_title,e.category,false,e.dates
                FROM review.catalog_editions e
                JOIN review.source_credits c ON c.kind='group' AND c.mbid=e.source_group
                JOIN music.external_identifiers x ON x.entity_type='artist' AND x.identifier_type='mbid'
                    AND x.state='active' AND x.artist_id=:artist AND x.value::uuid=ANY(c.artists)
            ) slots
            GROUP BY group_id ORDER BY year DESC NULLS LAST,title,id
        """, artist=artist)
    return {"artist": name, "releases": releases}


def workspace_tracks(db, artist, group):
    return rows(db, """
        WITH primary_rows AS (
            SELECT DISTINCT ON (s.recording_mbid) s.*,
                ordered.disc AS base_disc,ordered.position AS base_position
            FROM review.catalog_slots s
            LEFT JOIN LATERAL (
                SELECT pos.disc,pos.position FROM review.positions pos
                WHERE pos.edition_mbid=:base AND pos.recording_mbid=s.recording_mbid
                ORDER BY pos.disc,pos.position LIMIT 1
            ) ordered ON true
            WHERE s.group_id=:group AND s.artist_id=:artist
            ORDER BY s.recording_mbid, (s.status='Official') DESC NULLS LAST,
                s.exact_credit DESC NULLS LAST, (s.edition_id=:base) DESC NULLS LAST,s.complete DESC,
                s.disc,s.position,s.track_mbid
        )
        SELECT p.recording_mbid AS id,p.track_mbid AS track,p.track_title AS title,p.duration_ms,
            p.group_title,p.group_credit,p.category,st.status,st.source,st.version,
            (SELECT min((date->>'year')::int) FROM jsonb_array_elements(p.dates) date) AS year
        FROM primary_rows p JOIN review.catalog_status st ON st.mbid=p.recording_mbid
        ORDER BY p.base_disc NULLS LAST,p.base_position NULLS LAST,p.disc,p.position,p.track_mbid
    """, artist=artist, group=group, base=base_edition(db, group))


@router.get("/releases/{release_id}")
def release(request: Request, release_id: UUID, artist: ArtistId):
    with request.app.state.database.connect() as db:
        group = release_group(db, release_id)
        header = one(db, """
            SELECT e.group_title,e.group_credit,e.category FROM review.catalog_editions e
            WHERE e.group_id=:group AND (EXISTS (SELECT 1 FROM review.catalog_slots s
               WHERE s.group_id=e.group_id AND s.artist_id=:artist) OR EXISTS (
               SELECT 1 FROM review.source_credits c JOIN music.external_identifiers x
                 ON x.entity_type='artist' AND x.identifier_type='mbid' AND x.state='active'
                 AND x.artist_id=:artist AND x.value::uuid=ANY(c.artists)
               WHERE c.kind='group' AND c.mbid=e.source_group))
            ORDER BY e.edition_id LIMIT 1
        """, group=group, artist=artist)
        result = workspace_tracks(db, artist, group)
        editions = rows(db, """
            SELECT e.edition_id AS id,e.source_group AS "group",e.edition_title AS title,e.status,
                (SELECT array_agg(DISTINCT proof.source) FROM review.supplements proof
                 WHERE proof.payload->>'edition'=e.edition_id::text) AS sources,
                (SELECT min((date->>'year')::int) FROM jsonb_array_elements(e.dates) date) AS year
            FROM review.catalog_editions e WHERE e.group_id=:group ORDER BY year NULLS LAST,title,id
        """, group=group)
    return {"title": header["group_title"], "artist": header["group_credit"], "kind": header["category"],
            "year": min((item["year"] for item in editions if item["year"]), default=None), "editions": editions,
            "tracks": [{key: track[key] for key in ("id", "track", "title", "duration_ms", "status", "source", "version")}
                       for track in result]}


def blocker(db, mbid, artist, track):
    return one(db, """
        SELECT (SELECT min(pair_id) FROM review.catalog_duplicates d WHERE d.mbid=:mbid) AS pair,
          CASE
            WHEN admission.value->>'decision'='disputed' THEN 'Сохранён спорный глобальный допуск'
            WHEN flag.value IS NOT NULL THEN 'Запись помечена как возможный дубликат'
            WHEN existence.value->>'decision' IN ('rejected','disputed') THEN 'Есть решение о существовании записи'
            WHEN author.value->>'decision' IN ('rejected','disputed') THEN 'Есть решение об авторстве'
            WHEN placement.value->>'decision' IN ('rejected','disputed') THEN 'Есть решение о позиции трек-листа'
            WHEN s.status IS DISTINCT FROM 'Official' THEN 'У выбранного издания отсутствует официальный статус'
            WHEN s.exact_credit IS DISTINCT FROM true AND
                 NOT (coalesce(author.value->>'decision','')='approved' AND
                      coalesce(placement.value->>'decision','')='approved') THEN
                'Авторство записи и позиции требует ручной проверки'
          END AS reason
        FROM review.catalog_slots s
        LEFT JOIN review.latest admission ON admission.scope='admission' AND admission.target=s.recording_mbid::text
        LEFT JOIN review.latest existence ON existence.scope='existence' AND existence.target=s.recording_mbid::text
        LEFT JOIN review.latest flag ON flag.scope='duplicate_flag' AND flag.target=s.recording_mbid::text
        LEFT JOIN review.latest author ON author.scope='artist' AND author.target=s.recording_mbid::text
             AND author.context=s.artist_id::text
        LEFT JOIN review.latest placement ON placement.scope='placement' AND placement.target=s.track_mbid::text
             AND placement.context=s.artist_id::text
        WHERE s.artist_id=:artist AND s.recording_mbid=:mbid AND s.track_mbid=:track
    """, mbid=mbid, artist=artist, track=track)


class Vote(Input):
    artist: Annotated[int, Field(gt=0, lt=2**63)]
    track: UUID
    version: int | None
    decision: Literal["approved", "rejected"]


class Batch(Input):
    artist: Annotated[int, Field(gt=0, lt=2**63)]


class Change(Input):
    id: UUID
    version: int


class Undo(Input):
    changes: list[Change] = Field(min_length=1, max_length=1000)


def vote(db, actor, artist, mbid, track, decision, version):
    problem = blocker(db, mbid, artist, track)
    if decision == "approved" and (problem["reason"] or problem["pair"] is not None):
        return {"id": mbid, "pair": problem["pair"], "reason": problem["reason"] or "Разберите конфликт дубликатов"}
    result = append(db, actor, "admission", mbid, "", {"decision": decision, "track": str(track), "artist": artist},
                    "", version)
    return {"id": mbid, "version": result["id"]}


@router.post("/recordings/{mbid}", dependencies=mutation)
def decide(request: Request, mbid: UUID, data: Vote, actor=Depends(admin_user)):
    with request.app.state.database.begin() as db:
        db.execute(LOCK)
        result = vote(db, actor, data.artist, mbid, data.track, data.decision, data.version)
        if "reason" in result:
            raise HTTPException(409, result | {"id": str(mbid)})
        if data.decision == "approved" and not rows(db, """
            SELECT 1 FROM review.playable_catalog WHERE recording_mbid=:mbid AND artist_id=:artist
        """, mbid=mbid, artist=data.artist):
            raise HTTPException(409, {"id": str(mbid), "reason": "Нет подходящего представления записи"})
        return {"changes": [result], "blocked": []}


@router.post("/releases/{release_id}/admit-pending", dependencies=mutation)
def admit_pending(request: Request, release_id: UUID, data: Batch, actor=Depends(admin_user)):
    with request.app.state.database.begin() as db:
        db.execute(LOCK)
        tracks = workspace_tracks(db, data.artist, release_group(db, release_id))
        pending = [track for track in tracks if track["status"] == "pending"]
        if len(pending) > 1000:
            raise HTTPException(422, "В одном действии можно подтвердить до 1000 записей")
        changes, blocked = [], []
        for track in pending:
            result = vote(db, actor, data.artist, track["id"], track["track"], "approved", track["version"])
            (blocked if "reason" in result else changes).append(result)
        return {"changes": changes, "blocked": blocked}


@router.post("/undo", dependencies=mutation)
def undo(request: Request, data: Undo, actor=Depends(admin_user)):
    with request.app.state.database.begin() as db:
        db.execute(LOCK)
        for change in data.changes:
            saved = one(db, """
                SELECT id,actor,previous,value FROM review.latest WHERE scope='admission' AND target=:id
            """, id=str(change.id))
            if saved["id"] != change.version or saved["actor"] != int(actor["id"]) or not (saved["value"] or {}).get("track"):
                raise HTTPException(409, "Решение уже изменилось")
            append(db, actor, "admission", change.id, "", saved["previous"], "", saved["id"])
        return {"restored": len(data.changes)}
