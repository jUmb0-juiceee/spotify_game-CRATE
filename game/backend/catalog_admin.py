"""Administrative access to imported evidence and versioned manual decisions."""
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB

from .auth import admin_user, check_origin

router = APIRouter(prefix="/api/admin/catalog", dependencies=[Depends(admin_user)])
mutation = [Depends(check_origin)]
Page = Annotated[int, Query(ge=0, le=50000)]
ArtistId = Annotated[int, Field(gt=0, lt=2**63)]
Note = Annotated[str, Field(max_length=2000)]
Decision = Literal["approved", "rejected", "disputed", "undo"]
LOCK = text("SELECT pg_advisory_xact_lock(720071)")


def rows(db, sql, **params):
    return [dict(row) for row in db.execute(text(sql), params).mappings()]


def one(db, sql, **params):
    row = db.execute(text(sql), params).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "Объект каталога не найден")
    return dict(row)


def page(rows, offset):
    return {"items": rows[:30], "next": offset + 30 if len(rows) > 30 else None}


ARTIST_STATS = """
    WITH decisions AS (
        SELECT ca.artist_id, c.mbid, c.automatic,
            imported_link.artist_id IS NOT NULL AS available,
            a.value->>'decision' AS admission, relation.value->>'decision' AS relation,
            existence.value->>'decision' AS existence,
            flag.value->>'decision'='disputed' OR EXISTS (
                SELECT 1 FROM review.duplicate_pairs d
                LEFT JOIN review.latest resolved ON resolved.scope='duplicate' AND resolved.target=d.id::text
                WHERE (d.left_mbid=c.mbid OR d.right_mbid=c.mbid)
                  AND coalesce(resolved.value->>'decision','disputed')='disputed'
            ) OR EXISTS (
                SELECT 1 FROM review.positions p JOIN review.latest placement
                ON placement.scope='placement' AND placement.target=p.mbid::text
                AND placement.context=ca.artist_id::text AND placement.value->>'decision'='disputed'
                WHERE p.candidate_mbid=c.mbid
            ) AS issue
        FROM review.candidate_artists ca JOIN review.candidates c USING(mbid)
        LEFT JOIN music.external_identifiers x ON x.entity_type='recording' AND x.identifier_type='mbid'
            AND x.value=c.mbid::text AND x.state='active'
        LEFT JOIN music.recording_artists imported_link ON imported_link.recording_id=x.recording_id
            AND imported_link.artist_id=ca.artist_id
        LEFT JOIN review.latest a ON a.scope='admission' AND a.target=c.mbid::text
        LEFT JOIN review.latest relation ON relation.scope='artist' AND relation.target=c.mbid::text
            AND relation.context=ca.artist_id::text
        LEFT JOIN review.latest existence ON existence.scope='existence' AND existence.target=c.mbid::text
        LEFT JOIN review.latest flag ON flag.scope='duplicate_flag' AND flag.target=c.mbid::text
    ), counts AS (
        SELECT artist_id,count(*) AS total,
          count(*) FILTER (WHERE available) AS available,
          count(*) FILTER (WHERE issue OR relation='disputed' OR existence='disputed' OR
            admission='disputed' OR (automatic='review' AND admission IS NULL)) AS disputed,
          count(*) FILTER (WHERE admission IN ('approved','rejected') OR relation='rejected'
                              OR existence='rejected') AS decided
        FROM decisions GROUP BY artist_id
    ), artist_list AS (
        SELECT a.id,a.name,a.country_code,x.value AS mbid, ca.import_status,
          coalesce(v.value->>'decision',ca.review_status) AS saved_status,
          v.id AS version, greatest(v.at, (
              SELECT max(change.at) FROM review.events change
              WHERE (change.context=a.id::text AND change.scope IN ('artist','placement','edition_progress','request'))
                 OR (change.scope IN ('admission','existence','duplicate_flag') AND EXISTS (
                       SELECT 1 FROM review.candidate_artists seen
                       WHERE seen.artist_id=a.id AND seen.mbid::text=change.target))
          )) AS reviewed_at,
          coalesce(counts.total,0) AS total, coalesce(counts.available,0) AS available,
          coalesce(playable.approved,0) AS approved, coalesce(counts.disputed,0) AS disputed,
          coalesce(counts.decided,0) AS decided,
          EXISTS (SELECT 1 FROM review.events WHERE scope='request' AND context=a.id::text) OR EXISTS (
              SELECT 1 FROM review.latest WHERE scope='edition_progress' AND context=a.id::text
              AND value->>'decision'='needs_correction'
          ) AS needs_followup,
          (SELECT coalesce(array_agg(name ORDER BY name),'{}') FROM music.artist_aliases WHERE artist_id=a.id) AS aliases
        FROM music.artist_catalog ca JOIN music.artists a ON a.id=ca.artist_id
        LEFT JOIN music.external_identifiers x ON x.artist_id=a.id AND x.identifier_type='mbid' AND x.state='active'
        LEFT JOIN counts ON counts.artist_id=a.id
        LEFT JOIN (SELECT artist_id,count(*) AS approved FROM review.playable_catalog GROUP BY artist_id) playable
            ON playable.artist_id=a.id
        LEFT JOIN review.latest v ON v.scope='artist_progress' AND v.target=a.id::text
    ), artists AS (
        SELECT *, CASE WHEN saved_status='verified' AND (total=0 OR decided<total OR disputed>0 OR needs_followup)
                  THEN 'needs_correction'
                  WHEN saved_status='pending_review' AND decided>0 THEN 'in_review'
                  ELSE saved_status END AS review_status FROM artist_list
    )
"""

RECORDINGS = """
    SELECT c.mbid,c.title,c.credit,c.duration_ms,c.automatic,c.isrcs,
           c.evidence->'reasons' AS reasons,
           admission.value->>'decision' AS admission, admission.id AS version,
           existence.value->>'decision' AS existence, existence.id AS existence_version,
           flag.value->>'decision' AS duplicate_flag, flag.id AS flag_version,
           canon.value->>'canonical' AS canonical,
           (EXISTS (SELECT 1 FROM music.external_identifiers x
              JOIN music.recordings r ON r.id=x.recording_id
              WHERE x.identifier_type='mbid' AND x.value=c.mbid::text AND r.catalog_status='eligible'
           ) AND coalesce(admission.value->>'decision','')='approved'
             AND coalesce(existence.value->>'decision','') NOT IN ('rejected','disputed')
             AND flag.value IS NULL AND canon.id IS NULL
             AND NOT EXISTS (SELECT 1 FROM review.duplicate_pairs p LEFT JOIN review.latest d
                ON d.scope='duplicate' AND d.target=p.id::text
                WHERE (p.left_mbid=c.mbid OR p.right_mbid=c.mbid)
                  AND coalesce(d.value->>'decision','disputed')='disputed')
             AND EXISTS (SELECT 1 FROM review.candidate_artists a
                LEFT JOIN review.latest r ON r.scope='artist' AND r.target=c.mbid::text AND r.context=a.artist_id::text
                WHERE a.mbid=c.mbid AND coalesce(r.value->>'decision','') NOT IN ('rejected','disputed'))
            ) AS published_admission
    FROM review.candidates c
    LEFT JOIN review.latest admission ON admission.scope='admission' AND admission.target=c.mbid::text
    LEFT JOIN review.latest existence ON existence.scope='existence' AND existence.target=c.mbid::text
    LEFT JOIN review.latest flag ON flag.scope='duplicate_flag' AND flag.target=c.mbid::text
    LEFT JOIN LATERAL (
        SELECT id,value FROM review.latest WHERE scope='duplicate' AND value->>'decision'='duplicate'
        AND value->>'member'=c.mbid::text LIMIT 1
    ) canon ON true
"""


@router.get("/statistics")
def statistics(request: Request):
    with request.app.state.database.connect() as db:
        return one(db, ARTIST_STATS + """
            SELECT count(*) AS artists, count(*) FILTER (WHERE import_status='imported') AS imported,
              count(*) FILTER (WHERE review_status='verified') AS verified,
              count(*) FILTER (WHERE review_status='in_review') AS in_review,
              count(*) FILTER (WHERE import_status='not_imported') AS awaiting_import,
              (SELECT count(*) FROM music.recordings) AS recordings,
              (SELECT count(*) FROM music.releases) AS releases,
              (SELECT count(*) FROM music.release_tracks) AS positions,
              (SELECT count(*) FROM review.candidates WHERE automatic='accepted') AS auto_accepted,
              (SELECT count(*) FROM review.candidates WHERE automatic='review') AS auto_disputed,
              (SELECT count(*) FROM review.candidates WHERE automatic='excluded') AS auto_excluded,
              (SELECT count(DISTINCT recording_mbid) FROM review.playable_catalog) AS approved,
              (SELECT count(*) FROM review.candidates c LEFT JOIN review.latest a
                 ON a.scope='admission' AND a.target=c.mbid::text
                 WHERE coalesce(a.value->>'decision',c.automatic) IN ('disputed','review')) AS disputed,
              (SELECT count(*) FROM review.candidates c LEFT JOIN review.latest a
                 ON a.scope='admission' AND a.target=c.mbid::text
                 WHERE coalesce(a.value->>'decision',c.automatic) IN ('rejected','excluded')) AS rejected,
              (SELECT count(*) FROM review.duplicate_pairs p LEFT JOIN review.latest d
                ON d.scope='duplicate' AND d.target=p.id::text
                WHERE coalesce(d.value->>'decision','disputed')='disputed') AS duplicates,
              (SELECT count(*) FROM review.latest WHERE scope='duplicate_flag'
                AND value->>'decision'='disputed') AS duplicate_flags,
              (SELECT count(*) FROM review.events WHERE scope='request') AS requests
            FROM artists
        """)


@router.get("/artists")
def artists(request: Request, offset: Page = 0, q: Annotated[str, Query(max_length=120)] = "",
            sort: Literal["name", "recordings"] = "name",
            country: Annotated[str, Query(pattern=r"^([A-Z]{2})?$")] = "",
            imported: Literal["", "imported", "not_imported"] = "",
            status: Literal["", "not_started", "pending_review", "in_review", "needs_correction", "verified"] = ""):
    order = "available DESC, " if sort == "recordings" else ""
    with request.app.state.database.connect() as db:
        result = rows(db, ARTIST_STATS + f"""
            SELECT artists.* FROM artists WHERE (strpos(lower(name),lower(:q))>0 OR :q='' OR EXISTS
                (SELECT 1 FROM unnest(aliases) alias WHERE strpos(lower(alias),lower(:q))>0))
                AND (:country='' OR country_code=:country)
                AND (:imported='' OR import_status=:imported) AND (:status='' OR review_status=:status)
            ORDER BY {order}lower(name),id LIMIT 31 OFFSET :offset
        """, q=q, country=country, imported=imported, status=status, offset=offset)
        result = page(result, offset)
        progress = artist_placements(db, [artist["id"] for artist in result["items"]])
        result["items"] = [artist | progress.get(artist["id"], EMPTY_PLACEMENTS) for artist in result["items"]]
        return result


@router.get("/artists/{artist_id}")
def artist(request: Request, artist_id: int):
    with request.app.state.database.connect() as db:
        summary = one(db, ARTIST_STATS + " SELECT * FROM artists WHERE id=:artist", artist=artist_id)
        return summary | artist_placements(db, [artist_id]).get(artist_id, EMPTY_PLACEMENTS)


EMPTY_PLACEMENTS = {"placement_total": 0, "placement_done": 0, "placement_disputed": 0}


def artist_placements(db, artist_ids):
    if not artist_ids:
        return {}
    summary = rows(db, """
        SELECT artist_id,count(*) AS placement_total,
            count(*) FILTER (WHERE decision IN ('approved','rejected')) AS placement_done,
            count(*) FILTER (WHERE decision='disputed') AS placement_disputed
        FROM (
            SELECT ag.artist_id,d.value->>'decision' AS decision
            FROM review.artist_groups ag JOIN review.editions e ON e.group_mbid=ag.group_mbid
            JOIN review.positions p ON p.edition_mbid=e.mbid
            LEFT JOIN review.latest d ON d.scope='placement' AND d.target=p.mbid::text AND d.context=ag.artist_id::text
            WHERE ag.artist_id=ANY(:artists) AND (e.published OR d.id IS NOT NULL)
        ) placements GROUP BY artist_id
    """, artists=artist_ids)
    return {row.pop("artist_id"): row for row in summary}


@router.get("/placement-progress")
def placement_progress(request: Request):
    with request.app.state.database.connect() as db:
        return one(db, """
            SELECT count(*) FILTER (WHERE d.value->>'decision' IN ('approved','rejected')) AS positions_done,
              count(*) FILTER (WHERE d.value->>'decision'='disputed') AS positions_disputed,
              (SELECT count(*) FROM review.latest WHERE scope='edition_progress' AND value->>'decision'='verified'
                AND NOT EXISTS (
                    SELECT 1 FROM review.positions p LEFT JOIN review.latest marker ON marker.scope='placement'
                      AND marker.target=p.mbid::text AND marker.context=review.latest.context
                    WHERE p.edition_mbid::text=review.latest.target
                      AND coalesce(marker.value->>'decision','') NOT IN ('approved','rejected')
                )) AS editions_verified
            FROM review.latest d WHERE d.scope='placement'
        """)


EDITION_ORDER = """
    e.published DESC, coalesce(lower(e.status)='official',false) DESC,
    (SELECT min((date->>'year')::int * 10000 + coalesce((date->>'month')::int,0) * 100
                    + coalesce((date->>'day')::int,0))
     FROM jsonb_array_elements(e.dates) AS date WHERE (date->>'year') IS NOT NULL) ASC NULLS LAST,
    e.mbid
"""

POSITION_SUMMARY = """
    SELECT count(*) AS total,
        count(*) FILTER (WHERE d.value->>'decision' IN ('approved','rejected')) AS done,
        count(*) FILTER (WHERE d.value->>'decision'='disputed') AS disputed,
        count(*) FILTER (WHERE d.value IS NULL) AS pending
    FROM review.positions p LEFT JOIN review.latest d ON d.scope='placement'
      AND d.target=p.mbid::text AND d.context=CAST(:artist AS text)
    WHERE p.edition_mbid=:mbid
"""


@router.get("/artists/{artist_id}/groups")
def groups(request: Request, artist_id: int, offset: Page = 0,
           category: Literal["album", "ep", "single", "collaboration", "other"] = "album"):
    with request.app.state.database.connect() as db:
        result = rows(db, f"""
            SELECT g.*,
                (SELECT count(*) FROM review.editions e WHERE e.group_mbid=g.mbid) AS editions,
                principal.dates, principal.mbid AS primary_mbid,
                (SELECT count(*) FROM review.positions p WHERE p.edition_mbid=principal.mbid) AS placement_total,
                (SELECT count(*) FROM review.positions p JOIN review.latest d ON d.scope='placement'
                    AND d.target=p.mbid::text AND d.context=a.artist_id::text AND d.value->>'decision' IN ('approved','rejected')
                    WHERE p.edition_mbid=principal.mbid) AS placement_done
            FROM review.artist_groups a JOIN review.groups g ON g.mbid=a.group_mbid
            JOIN LATERAL (SELECT e.mbid,e.dates FROM review.editions e WHERE e.group_mbid=g.mbid
                          ORDER BY {EDITION_ORDER} LIMIT 1) principal ON true
            WHERE a.artist_id=:artist AND
              CASE WHEN a.collaboration THEN 'collaboration'
                   WHEN g.category IN ('album','ep','single') THEN g.category ELSE 'other' END=:category
            ORDER BY lower(g.title),g.mbid LIMIT 31 OFFSET :offset
        """, artist=artist_id, category=category, offset=offset)
        return page(result, offset)


@router.get("/groups/{mbid}/editions")
def editions(request: Request, mbid: UUID, offset: Page = 0):
    with request.app.state.database.connect() as db:
        group = one(db, "SELECT * FROM review.groups WHERE mbid=:mbid", mbid=mbid)
        result = rows(db, f"""
            SELECT e.* FROM review.editions e WHERE e.group_mbid=:mbid
            ORDER BY {EDITION_ORDER} LIMIT 31 OFFSET :offset
        """, mbid=mbid, offset=offset)
        return {"group": group, **page(result, offset)}


@router.get("/groups/{mbid}/tracklist")
def primary_tracklist(request: Request, mbid: UUID, artist_id: int, offset: Page = 0,
                      status: Literal["all","pending","disputed"] = "all"):
    with request.app.state.database.connect() as db:
        primary = one(db, f"""
            SELECT e.mbid FROM review.editions e JOIN review.artist_groups a ON a.group_mbid=e.group_mbid
            WHERE e.group_mbid=:mbid AND a.artist_id=:artist ORDER BY {EDITION_ORDER} LIMIT 1
        """, mbid=mbid, artist=artist_id)
        return tracklist(db, primary["mbid"], artist_id, offset, status)


@router.get("/editions/{mbid}")
def edition(request: Request, mbid: UUID, artist_id: int, offset: Page = 0, pending: bool = False,
            status: Literal["all","pending","disputed"] = "all"):
    with request.app.state.database.connect() as db:
        return tracklist(db, mbid, artist_id, offset, "pending" if pending else status)


def tracklist(db, mbid, artist_id, offset, status):
    header = one(db, """
            SELECT e.*,g.category,g.title AS group_title,
              (SELECT count(*) FROM review.editions related WHERE related.group_mbid=g.mbid) AS edition_count,
              progress.id AS version,
              CASE WHEN progress.value->>'decision'='verified' AND EXISTS (
                  SELECT 1 FROM review.positions p LEFT JOIN review.latest d ON d.scope='placement'
                  AND d.target=p.mbid::text AND d.context=ag.artist_id::text
                  WHERE p.edition_mbid=e.mbid AND coalesce(d.value->>'decision','') NOT IN ('approved','rejected')
              ) THEN 'needs_correction' ELSE progress.value->>'decision' END AS review_status
            FROM review.editions e JOIN review.groups g ON g.mbid=e.group_mbid
            JOIN review.artist_groups ag ON ag.group_mbid=g.mbid AND ag.artist_id=:artist
            LEFT JOIN review.latest progress ON progress.scope='edition_progress' AND progress.target=e.mbid::text
              AND progress.context=ag.artist_id::text
            WHERE e.mbid=:mbid
    """, mbid=mbid, artist=artist_id)
    result = rows(db, """
            SELECT p.*, c.automatic,coalesce(c.evidence->'reasons','[]') AS reasons,
              published.value->>'decision' AS admission, placement.value->>'decision' AS placement,
              placement.id AS version, a.mbid IS NOT NULL AS in_artist,
              CASE WHEN a.mbid IS NULL THEN 'Запись вне выборки исполнителя'
                   WHEN author.value->>'decision' IN ('rejected','disputed') THEN 'Есть замечание об авторстве'
                   WHEN existence.value->>'decision' IN ('rejected','disputed') THEN 'Есть замечание о самой записи'
              END AS approval_blocker
            FROM review.positions p LEFT JOIN review.candidates c ON c.mbid=p.candidate_mbid
            LEFT JOIN review.candidate_artists a ON a.artist_id=:artist AND a.mbid=c.mbid
            LEFT JOIN review.latest published ON published.scope='admission' AND published.target=c.mbid::text
            LEFT JOIN review.latest placement ON placement.scope='placement' AND
              placement.target=p.mbid::text AND placement.context=CAST(:artist AS text)
            LEFT JOIN review.latest author ON author.scope='artist' AND author.target=c.mbid::text
              AND author.context=CAST(:artist AS text)
            LEFT JOIN review.latest existence ON existence.scope='existence' AND existence.target=c.mbid::text
            WHERE p.edition_mbid=:mbid AND CASE :status WHEN 'pending' THEN placement.value IS NULL
                WHEN 'disputed' THEN placement.value->>'decision'='disputed' ELSE true END
            ORDER BY p.disc,p.position,p.mbid LIMIT 31 OFFSET :offset
    """, mbid=mbid, artist=artist_id, status=status, offset=offset)
    return {"edition": header, "progress": one(db, POSITION_SUMMARY, mbid=mbid, artist=artist_id), **page(result, offset)}


@router.get("/recordings")
def recordings(request: Request, offset: Page = 0, artist_id: int | None = None,
               status: Literal["all", "review", "excluded", "pending", "flagged"] = "all"):
    with request.app.state.database.connect() as db:
        result = rows(db, RECORDINGS + """
            WHERE (:all_artists OR EXISTS (
                SELECT 1 FROM review.candidate_artists a WHERE a.artist_id=:artist AND a.mbid=c.mbid))
            AND CASE :status
                WHEN 'review' THEN coalesce(admission.value->>'decision',c.automatic) IN ('review','disputed')
                WHEN 'excluded' THEN c.automatic='excluded' OR admission.value->>'decision'='rejected'
                WHEN 'pending' THEN admission.value IS NULL
                WHEN 'flagged' THEN flag.value->>'decision'='disputed'
                ELSE true END
            ORDER BY lower(c.title),c.mbid LIMIT 31 OFFSET :offset
        """, offset=offset, artist=artist_id, all_artists=artist_id is None, status=status)
        return page(result, offset)


@router.get("/recordings/{mbid}")
def recording(request: Request, mbid: UUID, artist_id: int = 0, offset: Page = 0):
    with request.app.state.database.connect() as db:
        record = one(db, RECORDINGS + " WHERE c.mbid=:mbid", mbid=mbid)
        record["playable"] = rows(db, """
            SELECT p.artist_id,p.release_id,p.release_title,p.manual,a.name AS artist
            FROM review.playable_catalog p JOIN music.artists a ON a.id=p.artist_id
            WHERE p.recording_mbid=:mbid ORDER BY a.name
        """, mbid=mbid)
        record["moderation"] = rows(db, """
            SELECT a.name AS artist,m.allow_automatic,m.evidence,
                (SELECT coalesce(jsonb_agg(DISTINCT proof.release),'[]')
                 FROM jsonb_each(m.placements) position,
                      jsonb_array_elements(position.value->'discogs') proof(release)) AS discogs
            FROM review.automated_catalog m JOIN music.artists a ON a.id=m.artist_id
            WHERE m.mbid=:mbid ORDER BY a.name
        """, mbid=mbid)
        record["provenance"] = rows(db, """
            SELECT s.source,s.payload->>'source' AS kind,s.imported_at
            FROM review.supplements s
            WHERE s.payload->'tracks' @> jsonb_build_array(jsonb_build_object('recording',CAST(:mbid AS text)))
            ORDER BY s.imported_at DESC LIMIT 20
        """, mbid=mbid)
        record["catalog_status"] = one(db, "SELECT status,source FROM review.catalog_status WHERE mbid=:mbid", mbid=mbid)
        links = rows(db, """
            SELECT p.mbid AS track_mbid, e.mbid, e.title,e.dates,e.group_mbid,p.disc,p.number,
              e.published, a.artist_id AS artist_id, m.id AS version,m.value->>'decision' AS placement
            FROM review.positions p JOIN review.editions e ON e.mbid=p.edition_mbid
            LEFT JOIN review.artist_groups a ON a.group_mbid=e.group_mbid AND a.artist_id=:artist
            LEFT JOIN review.latest m ON m.scope='placement' AND m.target=p.mbid::text
              AND m.context=CAST(:artist AS text)
            WHERE p.candidate_mbid=:mbid ORDER BY e.published DESC, lower(e.title), p.mbid
            LIMIT 31 OFFSET :offset
        """, mbid=mbid, artist=artist_id, offset=offset)
        membership = rows(db, """
            SELECT a.artist_id,x.name,x.id, l.id AS version, l.value->>'decision' AS decision
            FROM review.candidate_artists a JOIN music.artists x ON x.id=a.artist_id
            LEFT JOIN review.latest l ON l.scope='artist' AND l.target=a.mbid::text
            AND l.context=a.artist_id::text WHERE a.mbid=:mbid ORDER BY x.name
        """, mbid=mbid)
        evidence = one(db, "SELECT evidence,run_id,source_id FROM review.candidates WHERE mbid=:mbid", mbid=mbid)
        record["external_recording"] = evidence["source_id"] > 0 or any(p["kind"]=="musicbrainz" for p in record["provenance"])
        return {"recording": record, "artists": membership, **evidence, **page(links, offset)}


@router.get("/duplicates")
def duplicates(request: Request, offset: Page = 0, pending: bool = True):
    with request.app.state.database.connect() as db:
        result = rows(db, """
            SELECT p.*,l.title AS left_title,r.title AS right_title,
              d.id AS version,d.value->>'decision' AS decision
            FROM review.duplicate_pairs p JOIN review.candidates l ON l.mbid=p.left_mbid
            LEFT JOIN review.candidates r ON r.mbid=p.right_mbid
            LEFT JOIN review.latest d ON d.scope='duplicate' AND d.target=p.id::text
            WHERE NOT :pending OR coalesce(d.value->>'decision','disputed')='disputed'
            ORDER BY p.id LIMIT 31 OFFSET :offset
        """, pending=pending, offset=offset)
        return page(result, offset)


@router.get("/duplicates/{pair_id}")
def duplicate(request: Request, pair_id: int):
    with request.app.state.database.connect() as db:
        pair = one(db, """
            SELECT p.*,d.id AS version,d.value->>'decision' AS decision,d.value->>'canonical' AS canonical
            FROM review.duplicate_pairs p LEFT JOIN review.latest d ON d.scope='duplicate' AND d.target=p.id::text
            WHERE p.id=:id
        """, id=pair_id)
        sides = rows(db, RECORDINGS + " WHERE c.mbid=:left OR c.mbid=:right", left=pair["left_mbid"], right=pair["right_mbid"])
        for side in sides:
            side["editions"] = rows(db, """
                SELECT DISTINCT e.mbid,e.title,e.dates FROM review.positions p
                JOIN review.editions e ON e.mbid=p.edition_mbid WHERE p.candidate_mbid=:mbid
                ORDER BY e.title,e.mbid LIMIT 30
            """, mbid=side["mbid"])
        return {"pair": pair, "recordings": sides}


@router.get("/history")
def history(request: Request, offset: Page = 0, target: Annotated[str, Query(max_length=80)] = ""):
    with request.app.state.database.connect() as db:
        return page(rows(db, """
            SELECT * FROM review.events WHERE (:target='' OR target=:target)
            AND scope<>'checkpoint' ORDER BY id DESC LIMIT 31 OFFSET :offset
        """, target=target, offset=offset), offset)


@router.get("/requests")
def requests(request: Request, offset: Page = 0, artist_id: int = 0):
    with request.app.state.database.connect() as db:
        return page(rows(db, """
            SELECT e.*,a.name AS artist FROM review.events e
            JOIN music.artists a ON a.id::text=e.context
            WHERE e.scope='request' AND (:artist=0 OR a.id=:artist)
            ORDER BY e.id DESC LIMIT 31 OFFSET :offset
        """, artist=artist_id, offset=offset), offset)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Mutation(Input):
    version: int | None = Field(ge=1)
    comment: Note = ""


class RecordingDecision(Mutation):
    scope: Literal["admission", "existence", "artist", "duplicate_flag"]
    decision: Decision | Literal["comment"]
    artist_id: ArtistId | None = None


class BulkItem(Input):
    mbid: UUID
    version: int | None = Field(ge=1)


class BulkDecision(Input):
    artist_id: ArtistId
    edition: UUID
    items: list[BulkItem] = Field(min_length=1, max_length=300)
    decision: Decision
    confirmed_count: int = Field(ge=1, le=300)
    comment: Note = ""


class GlobalBulkDecision(Input):
    items: list[BulkItem] = Field(min_length=1, max_length=300)
    decision: Decision
    confirmed_count: int = Field(ge=1, le=300)
    comment: Note = ""


class DuplicateDecision(Mutation):
    decision: Literal["duplicate", "different_version", "unrelated", "disputed", "undo"]
    canonical: UUID | None = None


class MissingRequest(Input):
    artist_id: ArtistId
    kind: Literal["release", "recording"]
    title: str = Field(min_length=1, max_length=300)
    mbid: UUID | None = None
    link: str | None = Field(default=None, pattern=r"^https://musicbrainz\.org/(?:release|release-group|recording)/[0-9a-fA-F-]{36}$")
    comment: Note = ""


class Progress(Mutation):
    decision: Literal["in_review", "needs_correction", "verified", "undo"]


class Checkpoint(Input):
    artist_id: ArtistId
    group: UUID | None = None
    edition: UUID | None = None
    offset: int = Field(default=0, ge=0, le=50000)
    filter: Literal["all","pending","disputed"] = "all"


def decision_value(decision):
    return None if decision == "undo" else {"decision": decision}


def append(db, actor, scope, target, context, value, comment, version, *, comment_only=False):
    params = dict(scope=scope, target=str(target), context=str(context))
    previous = rows(db, "SELECT id,value,previous FROM review.latest WHERE scope=:scope AND target=:target AND context=:context", **params)
    if (previous[0]["id"] if previous else None) != version:
        raise HTTPException(409, "Решение изменилось. Обновите страницу.")
    previous_value = previous[0]["value"] if previous else None
    if comment_only:
        value = previous_value
    elif value == {"decision": "restore_previous"}:
        if not previous or previous_value is None:
            raise HTTPException(409, "Нет активного решения для отмены")
        value = previous[0]["previous"]
    elif value is None and previous_value is None:
        raise HTTPException(409, "Нет активного решения для отмены")
    sql = text("""
        INSERT INTO review.events(scope,target,context,actor,previous,value,comment)
        VALUES (:scope,:target,:context,:actor,:previous,:value,:comment) RETURNING id,at
    """).bindparams(bindparam("previous", type_=JSONB(none_as_null=True)),
                    bindparam("value", type_=JSONB(none_as_null=True)))
    row = db.execute(sql, params | dict(actor=int(actor["id"]), previous=previous_value,
                                       value=value, comment=comment)).mappings().one()
    return dict(row)


@router.post("/recordings/{mbid}/decision", dependencies=mutation)
def decide_recording(request: Request, mbid: UUID, data: RecordingDecision, actor=Depends(admin_user)):
    with request.app.state.database.begin() as db:
        db.execute(LOCK)
        one(db, "SELECT mbid FROM review.candidates WHERE mbid=:mbid", mbid=mbid)
        if data.scope == "artist":
            one(db, "SELECT artist_id FROM review.candidate_artists WHERE mbid=:mbid AND artist_id=:id",
                mbid=mbid,id=data.artist_id)
        elif data.artist_id is not None:
            raise HTTPException(422, "Контекст исполнителя допустим только для авторства")
        if data.scope == "duplicate_flag" and data.decision not in {"disputed", "undo", "comment"}:
            raise HTTPException(422, "Флаг можно поставить или снять")
        if data.decision == "comment":
            if not data.comment:
                raise HTTPException(422, "Введите комментарий")
            return append(db, actor, data.scope, mbid, data.artist_id or "", None,
                          data.comment, data.version, comment_only=True)
        return append(db, actor, data.scope, mbid, data.artist_id or "", decision_value(data.decision), data.comment, data.version)


BULK_POSITIONS = """
    SELECT p.mbid,p.published,a.mbid IS NOT NULL AS in_artist,
      d.id AS version,d.value->>'decision' AS decision,
      CASE WHEN a.mbid IS NULL THEN 'Запись вне выборки исполнителя'
           WHEN authorship.value->>'decision' IN ('rejected','disputed') THEN 'Есть замечание об авторстве'
           WHEN existence.value->>'decision' IN ('rejected','disputed') THEN 'Есть замечание о самой записи'
      END AS approval_blocker
    FROM review.positions p JOIN review.editions e ON e.mbid=p.edition_mbid
    JOIN review.artist_groups g ON g.group_mbid=e.group_mbid AND g.artist_id=:artist
    LEFT JOIN review.candidate_artists a ON a.artist_id=g.artist_id AND a.mbid=p.candidate_mbid
    LEFT JOIN music.external_identifiers x ON x.entity_type='recording' AND x.identifier_type='mbid'
      AND x.state='active' AND x.value=p.candidate_mbid::text
    LEFT JOIN music.recording_artists link ON link.artist_id=g.artist_id AND link.recording_id=x.recording_id
    LEFT JOIN review.latest authorship ON authorship.scope='artist' AND authorship.target=p.candidate_mbid::text
      AND authorship.context=g.artist_id::text
    LEFT JOIN review.latest existence ON existence.scope='existence' AND existence.target=p.candidate_mbid::text
    LEFT JOIN review.latest d ON d.scope='placement' AND d.target=p.mbid::text AND d.context=g.artist_id::text
    WHERE e.mbid=:edition
"""


@router.get("/editions/{mbid}/bulk-preview")
def bulk_preview(request: Request, mbid: UUID, artist_id: int):
    with request.app.state.database.connect() as db:
        result = rows(db, BULK_POSITIONS + """
            AND p.published AND link.artist_id IS NOT NULL AND d.value IS NULL
            AND coalesce(authorship.value->>'decision','') NOT IN ('rejected','disputed')
            AND coalesce(existence.value->>'decision','') NOT IN ('rejected','disputed')
            ORDER BY p.mbid LIMIT 301
        """, artist=artist_id, edition=mbid)
        if len(result) > 300:
            raise HTTPException(422, "Выберите до 300 позиций вручную")
        return {"items": [{"mbid": row["mbid"], "version": row["version"]} for row in result]}


def ready_admissions(db, edition, artist):
    """Propose global decisions for manually checked positions on an official edition."""
    one(db, """
        SELECT e.mbid FROM review.editions e JOIN review.artist_groups g ON g.group_mbid=e.group_mbid
        WHERE e.mbid=:edition AND g.artist_id=:artist
    """, edition=edition, artist=artist)
    return rows(db, """
        SELECT DISTINCT c.mbid,admission.id AS version
        FROM review.positions p JOIN review.candidates c ON c.mbid=p.candidate_mbid
        JOIN review.editions e ON e.mbid=p.edition_mbid AND e.status='Official'
        JOIN review.candidate_artists credit ON credit.mbid=c.mbid AND credit.artist_id=:artist
        JOIN review.latest placement ON placement.scope='placement' AND placement.target=p.mbid::text
            AND placement.context=CAST(:artist AS text) AND placement.value->>'decision'='approved'
        LEFT JOIN review.latest admission ON admission.scope='admission' AND admission.target=c.mbid::text
        LEFT JOIN review.latest existence ON existence.scope='existence' AND existence.target=c.mbid::text
        LEFT JOIN review.latest authorship ON authorship.scope='artist' AND authorship.target=c.mbid::text
            AND authorship.context=CAST(:artist AS text)
        LEFT JOIN review.latest flag ON flag.scope='duplicate_flag' AND flag.target=c.mbid::text
        WHERE p.edition_mbid=:edition AND admission.value IS NULL
          AND coalesce(existence.value->>'decision','') NOT IN ('rejected','disputed')
          AND coalesce(authorship.value->>'decision','') NOT IN ('rejected','disputed')
          AND flag.value IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM review.duplicate_pairs pair LEFT JOIN review.latest verdict
                ON verdict.scope='duplicate' AND verdict.target=pair.id::text
              WHERE (pair.left_mbid=c.mbid OR pair.right_mbid=c.mbid)
                AND (coalesce(verdict.value->>'decision','disputed')='disputed' OR verdict.value->>'member'=c.mbid::text)
          )
        ORDER BY c.mbid LIMIT 301
    """, edition=edition, artist=artist)


@router.get("/editions/{mbid}/admission-preview")
def admission_preview(request: Request, mbid: UUID, artist_id: int):
    with request.app.state.database.connect() as db:
        items = ready_admissions(db, mbid, artist_id)
        if len(items) > 300:
            raise HTTPException(422, "Для глобального допуска выберите до 300 записей в очереди")
        return {"items": items}


def confirmed(data):
    if data.confirmed_count != len(data.items) or len({item.mbid for item in data.items}) != len(data.items):
        raise HTTPException(422, "Количество выбранных объектов изменилось")


class EditionAdmission(Input):
    artist_id: ArtistId
    items: list[BulkItem] = Field(min_length=1, max_length=300)
    confirmed_count: int = Field(ge=1, le=300)
    comment: Note = ""


@router.post("/editions/{mbid}/admissions", dependencies=mutation)
def confirm_admission(request: Request, mbid: UUID, data: EditionAdmission, actor=Depends(admin_user)):
    confirmed(data)
    with request.app.state.database.begin() as db:
        db.execute(LOCK)
        eligible = {entry["mbid"]: entry["version"] for entry in ready_admissions(db, mbid, data.artist_id)}
        if {item.mbid: item.version for item in data.items} != eligible:
            raise HTTPException(409, "Набор подходящих записей изменился. Откройте подтверждение заново.")
        for item in data.items:
            append(db, actor, "admission", item.mbid, "", decision_value("approved"), data.comment, item.version)
        return {"changed": len(data.items)}


@router.post("/editions/decisions", dependencies=mutation)
def decide_edition(request: Request, data: BulkDecision, actor=Depends(admin_user)):
    confirmed(data)
    with request.app.state.database.begin() as db:
        db.execute(LOCK)
        valid = {row["mbid"]: row for row in rows(db, BULK_POSITIONS, artist=data.artist_id, edition=data.edition)}
        for item in data.items:
            row = valid.get(item.mbid)
            if not row or (data.decision == "approved" and not row["in_artist"]):
                raise HTTPException(422, "Позиция не принадлежит выбранному контексту проверки")
            if data.decision == "approved" and row["approval_blocker"]:
                raise HTTPException(409, row["approval_blocker"])
            append(db, actor, "placement", item.mbid, data.artist_id, decision_value(data.decision), data.comment, item.version)
        return {"changed": len(data.items)}


class PositionDecision(Mutation):
    artist_id: ArtistId
    decision: Literal["approved","rejected","disputed","undo","restore"]


@router.post("/editions/{mbid}/positions/{track}/decision", dependencies=mutation)
def decide_position(request: Request, mbid: UUID, track: UUID, data: PositionDecision, actor=Depends(admin_user)):
    with request.app.state.database.begin() as db:
        db.execute(LOCK)
        row = one(db, BULK_POSITIONS + " AND p.mbid=:track", artist=data.artist_id, edition=mbid, track=track)
        if data.decision == "approved" and row["approval_blocker"]:
            raise HTTPException(409, row["approval_blocker"])
        value = {"decision": "restore_previous"} if data.decision == "restore" else decision_value(data.decision)
        change = append(db, actor, "placement", track, data.artist_id, value, data.comment, data.version)
        current = one(db, """
            SELECT value->>'decision' AS placement FROM review.events WHERE id=:id
        """, id=change["id"])
        return {"version": change["id"], **current,
                "progress": one(db, POSITION_SUMMARY, mbid=mbid, artist=data.artist_id)}


@router.post("/recordings/decisions", dependencies=mutation)
def decide_recordings(request: Request, data: GlobalBulkDecision, actor=Depends(admin_user)):
    confirmed(data)
    with request.app.state.database.begin() as db:
        db.execute(LOCK)
        for item in data.items:
            one(db, "SELECT mbid FROM review.candidates WHERE mbid=:mbid", mbid=item.mbid)
            append(db, actor, "admission", item.mbid, "", decision_value(data.decision), data.comment, item.version)
        return {"changed": len(data.items)}


@router.post("/duplicates/{pair_id}", dependencies=mutation)
def decide_duplicate(request: Request, pair_id: int, data: DuplicateDecision, actor=Depends(admin_user)):
    with request.app.state.database.begin() as db:
        db.execute(LOCK)
        pair = one(db, "SELECT * FROM review.duplicate_pairs WHERE id=:id", id=pair_id)
        value = decision_value(data.decision)
        if data.decision == "duplicate":
            if (data.canonical is None or pair["right_mbid"] is None
                    or data.canonical not in (pair["left_mbid"], pair["right_mbid"])):
                raise HTTPException(422, "Выберите известную каноническую запись из пары")
            member = pair["right_mbid"] if data.canonical == pair["left_mbid"] else pair["left_mbid"]
            if rows(db, """
                SELECT 1 FROM review.latest WHERE scope='duplicate' AND target<>:target
                AND value->>'decision'='duplicate' AND
                (value->>'member' IN (:member,:root) OR value->>'canonical'=:member)
            """, target=str(pair_id), member=str(member), root=str(data.canonical)):
                raise HTTPException(409, "Сначала разрешите конфликт с существующей канонической связью")
            value |= {"canonical": str(data.canonical), "member": str(member)}
        elif data.canonical is not None:
            raise HTTPException(422, "Каноническая запись задаётся только для дубликатов")
        return append(db, actor, "duplicate", pair_id, "", value, data.comment, data.version)


@router.post("/requests", dependencies=mutation, status_code=201)
def add_request(request: Request, data: MissingRequest, actor=Depends(admin_user)):
    with request.app.state.database.begin() as db:
        db.execute(LOCK)
        one(db, "SELECT artist_id FROM music.artist_catalog WHERE artist_id=:id", id=data.artist_id)
        return append(db, actor, "request", uuid4(), data.artist_id,
                      data.model_dump(mode="json", exclude={"artist_id", "comment"}), data.comment, None)


@router.post("/artists/{artist_id}/progress", dependencies=mutation)
def artist_progress(request: Request, artist_id: int, data: Progress, actor=Depends(admin_user)):
    with request.app.state.database.begin() as db:
        db.execute(LOCK)
        artist = one(db, ARTIST_STATS + " SELECT * FROM artists WHERE id=:artist", artist=artist_id)
        if artist["import_status"] != "imported":
            raise HTTPException(409, "Дискография ещё не импортирована")
        if data.decision == "verified" and (not artist["total"] or artist["decided"] < artist["total"]
                                            or artist["disputed"] or artist["needs_followup"]):
            raise HTTPException(409, "Остались непроверенные записи, спорные случаи или замечания")
        return append(db, actor, "artist_progress", artist_id, "", decision_value(data.decision), data.comment, data.version)


@router.post("/editions/{mbid}/progress", dependencies=mutation)
def edition_progress(request: Request, mbid: UUID, artist_id: int, data: Progress, actor=Depends(admin_user)):
    with request.app.state.database.begin() as db:
        db.execute(LOCK)
        positions = rows(db, BULK_POSITIONS, artist=artist_id, edition=mbid)
        if not positions:
            raise HTTPException(404, "Издание или его позиции не найдены")
        if data.decision == "verified" and any(p["decision"] not in {"approved", "rejected"} for p in positions):
            raise HTTPException(409, "Остались нерешённые позиции")
        return append(db, actor, "edition_progress", mbid, artist_id, decision_value(data.decision), data.comment, data.version)


@router.get("/checkpoint")
def checkpoint(request: Request, actor=Depends(admin_user)):
    with request.app.state.database.connect() as db:
        found = rows(db, "SELECT value FROM review.latest WHERE scope='checkpoint' AND target=:actor", actor=actor["id"])
        return found[0]["value"] if found else None


@router.post("/checkpoint", dependencies=mutation)
def save_checkpoint(request: Request, data: Checkpoint, actor=Depends(admin_user)):
    with request.app.state.database.begin() as db:
        db.execute(LOCK)
        one(db, "SELECT artist_id FROM music.artist_catalog WHERE artist_id=:id", id=data.artist_id)
        if data.group is not None:
            one(db, "SELECT group_mbid FROM review.artist_groups WHERE artist_id=:id AND group_mbid=:group",
                id=data.artist_id, group=data.group)
        if data.edition is not None:
            one(db, "SELECT mbid FROM review.editions WHERE group_mbid=:group AND mbid=:edition",
                group=data.group, edition=data.edition)
        previous = rows(db, "SELECT id,value FROM review.latest WHERE scope='checkpoint' AND target=:actor", actor=actor["id"])
        value = data.model_dump(mode="json", exclude_defaults=True)
        if previous and previous[0]["value"] == value:
            return {"saved": True}
        return append(db, actor, "checkpoint", actor["id"], "", value, "", previous[0]["id"] if previous else None)
