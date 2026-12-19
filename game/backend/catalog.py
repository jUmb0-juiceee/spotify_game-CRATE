"""Authenticated read API for the playable catalog."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from .auth import current_user
from .catalog_admin import one, rows

router = APIRouter(prefix="/api/catalog", dependencies=[Depends(current_user)])
ArtistId = Annotated[int, Query(gt=0, lt=2**63)]

RELEASE_GROUP = """
    SELECT coalesce(
        (SELECT group_id FROM review.catalog_editions WHERE edition_id=:release),
        (SELECT coalesce(l.representative,g.mbid) FROM review.groups g
         LEFT JOIN review.group_links l ON l.member=g.mbid WHERE g.mbid=:release)
    ) AS id
"""

BASE_EDITION = """
    SELECT e.edition_id FROM review.catalog_editions e
    JOIN review.positions p ON p.edition_mbid=e.edition_id AND p.position>0
    WHERE e.group_id=:group AND e.status='Official'
    GROUP BY e.edition_id,e.complete,e.edition_title,e.dates
    ORDER BY e.complete DESC,(e.edition_title ~* '(deluxe|expanded|anniversary|bonus)'),
        count(*) DESC,(SELECT min((d->>'year')::int) FROM jsonb_array_elements(e.dates) d),e.edition_id
    LIMIT 1
"""


def release_group(db, release_id):
    return one(db, RELEASE_GROUP, release=release_id)["id"]


def base_edition(db, group):
    candidates = rows(db, BASE_EDITION, group=group)
    return candidates[0]["edition_id"] if candidates else None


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
            SELECT release_id AS id,min(release_title) AS title,min(kind) AS kind,
                (array_agg(year ORDER BY year,month,day))[1] AS year,
                (array_agg(month ORDER BY year,month,day))[1] AS month,
                (array_agg(day ORDER BY year,month,day))[1] AS day,bool_and(guest) AS guest
            FROM review.playable_catalog WHERE artist_id=:artist GROUP BY release_id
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
        group = release_group(db, release_id)
        if group is None:
            raise HTTPException(404, "Релиз не найден")
        base = base_edition(db, group)
        result = rows(db, """
            SELECT p.release_title,p.year,p.kind,coalesce(p.group_credit,a.name) AS artist,
                p.track_title,p.duration_ms
            FROM review.playable_catalog p JOIN music.artists a ON a.id=p.artist_id
            LEFT JOIN LATERAL (
                SELECT pos.disc,pos.position FROM review.positions pos
                WHERE pos.edition_mbid=:base AND pos.recording_mbid=p.recording_mbid
                ORDER BY pos.disc,pos.position LIMIT 1
            ) ordered ON true
            WHERE p.release_id=:group AND p.artist_id=:artist
            ORDER BY ordered.disc NULLS LAST,ordered.position NULLS LAST,p.disc,p.position,p.track_mbid
        """, group=group, artist=artist, base=base)
    if not result:
        raise HTTPException(404, "Релиз не найден")
    title, year, kind, name = (result[0][key] for key in ("release_title", "year", "kind", "artist"))
    return {"title": title, "year": year, "kind": kind, "artist": name, "tracks": [
        {"title": row["track_title"], "duration_ms": row["duration_ms"]} for row in result
    ]}
