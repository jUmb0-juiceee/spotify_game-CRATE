"""Authenticated read API for the playable catalog."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from .auth import current_user
from .catalog_admin import one, rows

router = APIRouter(prefix="/api/catalog", dependencies=[Depends(current_user)])
ArtistId = Annotated[int, Query(gt=0, lt=2**63)]


@router.get("/artists")
def artists(request: Request, q: Annotated[str, Query(max_length=120)] = ""):
    with request.app.state.database.connect() as db:
        return rows(db, """
            SELECT a.id,a.name FROM music.artists a
            WHERE EXISTS (SELECT 1 FROM review.playable_catalog p WHERE p.artist_id=a.id)
              AND (strpos(lower(a.name),lower(:q))>0 OR EXISTS (
                  SELECT 1 FROM music.artist_aliases alias
                  WHERE alias.artist_id=a.id AND strpos(lower(alias.name),lower(:q))>0
              ))
            ORDER BY lower(a.name),a.id
        """, q=q.strip())


@router.get("/discography")
def discography(request: Request, artist: ArtistId):
    with request.app.state.database.connect() as db:
        releases = rows(db, """
            SELECT DISTINCT release_id AS id,release_title AS title,kind,year,month,day
            FROM review.playable_catalog WHERE artist_id=:artist
            ORDER BY year DESC NULLS LAST,month DESC NULLS LAST,day DESC NULLS LAST,title,id
        """, artist=artist)
        name = one(db, "SELECT id,name FROM music.artists WHERE id=:artist AND :visible",
                   artist=artist, visible=bool(releases))
    for release in releases:
        del release["month"], release["day"]
    return {"artist": name, "releases": releases}


@router.get("/releases/{release_id}")
def release(request: Request, release_id: UUID, artist: ArtistId):
    with request.app.state.database.connect() as db:
        result = rows(db, """
            SELECT p.release_title,p.year,p.kind,a.name AS artist,p.track_title,p.duration_ms
            FROM review.playable_catalog p JOIN music.artists a ON a.id=p.artist_id
            WHERE p.release_id=:release AND p.artist_id=:artist
            ORDER BY p.disc,p.position,p.track_mbid
        """, release=release_id, artist=artist)
    if not result:
        raise HTTPException(404, "Релиз не найден")
    title, year, kind, name = (result[0][key] for key in ("release_title", "year", "kind", "artist"))
    return {"title": title, "year": year, "kind": kind, "artist": name, "tracks": [
        {"title": row["track_title"], "duration_ms": row["duration_ms"]} for row in result
    ]}
