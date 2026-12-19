import json
import re
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile

from .staging import emit


DEMO_TITLE = re.compile(r"(?:\(|\[)\s*demo\b", re.IGNORECASE)
FEATURED_JOIN_PHRASES = {"feat", "feat.", "ft", "ft.", "featuring"}

TRACK_EVIDENCE = """
    SELECT t.id, t.gid, t.artist_credit, t.is_data_track, t.name,
           r.id AS release_id, r.gid AS release_mbid, r.name AS release_title, s.name AS release_status,
           g.id AS release_group_id, r.artist_credit AS release_credit, g.artist_credit AS group_credit,
           EXISTS (
               SELECT 1 FROM release_group_secondary_type_join j
               JOIN release_group_secondary_type kind ON kind.id = j.secondary_type
               WHERE j.release_group = g.id AND lower(kind.name) = 'compilation'
           ) AS compilation
    FROM track t
    LEFT JOIN medium m ON m.id = t.medium
    LEFT JOIN release r ON r.id = m.release
    LEFT JOIN release_status s ON s.id = r.status
    LEFT JOIN release_group g ON g.id = r.release_group
    WHERE t.recording = ? ORDER BY t.id
"""


def main_release_credit(members):
    """Keep ordered lead and joint credits before the first explicit guest join."""
    for mbid, phrase in members:
        yield mbid
        if phrase.strip().casefold() in FEATURED_JOIN_PHRASES:
            break


def _members(connection, credit):
    rows = connection.execute(
        """
        SELECT member.artist, member.join_phrase, a.gid, a.name, a.id AS resolved
        FROM artist_credit_name member
        LEFT JOIN artist a ON a.id = member.artist
        WHERE member.artist_credit = ?
        ORDER BY member.position
        """,
        (credit,),
    ).fetchall()
    expected = connection.execute(
        "SELECT artist_count FROM artist_credit WHERE id = ?", (credit,)
    ).fetchone()
    if not expected or not rows or len(rows) != expected[0] or any(row["resolved"] is None for row in rows):
        return {}

    featured_markers = [
        index for index, row in enumerate(rows[:-1])
        if row["join_phrase"].strip().casefold() in FEATURED_JOIN_PHRASES
    ]
    marker = featured_markers[0] if len(featured_markers) == 1 else None
    return {
        row["artist"]: {
            "mbid": row["gid"],
            "name": row["name"],
            "role": "unspecified" if marker is None else "primary" if index <= marker else "featured",
        }
        for index, row in enumerate(rows)
    }


def assess_recording(connection, candidate, seeds):
    row = connection.execute("SELECT * FROM recording WHERE id = ?", (candidate,)).fetchone()
    if row is None:
        return {"source_id": candidate, "status": "review", "reasons": ["missing_recording"]}

    rec_members = _members(connection, row["artist_credit"])
    participants = {}
    selected_tracks = []
    raw_evidence = []
    seed_candidates = set(rec_members) & seeds
    role_evidence = {}
    track_roles = {}

    for track in connection.execute(TRACK_EVIDENCE, (candidate,)):
        track_members = _members(connection, track["artist_credit"])
        seed_candidates.update(set(track_members) & seeds)
        status = (track["release_status"] or "").casefold()
        complete = track["release_group_id"] is not None and bool(track_members) and all(
            _members(connection, track[field]) for field in ("release_credit", "group_credit")
        )
        official = status == "official" and track["is_data_track"] == "f" and complete
        if official:
            selected_tracks.append(track["id"])
        if official and not track["compilation"] and not DEMO_TITLE.search(track["name"]):
            for artist in rec_members.keys() & track_members.keys():
                participants[artist] = rec_members[artist]
                role_evidence.setdefault(artist, []).append(track["gid"])
                track_roles.setdefault(artist, set()).add(track_members[artist]["role"])
        raw_evidence.append({
            "track_id": track["id"],
            "track_mbid": track["gid"],
            "release_mbid": track["release_mbid"],
            "release_title": track["release_title"],
            "release_status": track["release_status"],
            "compilation": bool(track["compilation"]),
            "metadata_complete": complete,
            "track_credit_mbids": [member["mbid"] for member in track_members.values()],
        })

    collisions = [
        dict(match) for match in connection.execute(
            """
            SELECT match.isrc, match.recording AS other_source_id, r.gid AS other_recording_mbid
            FROM isrc own JOIN isrc_matches match ON match.isrc = own.isrc
            LEFT JOIN recording r ON r.id = match.recording
            WHERE own.recording = ? AND match.recording <> own.recording
            ORDER BY match.isrc, match.recording
            """,
            (candidate,),
        )
    ]
    reasons = []
    if row["video"] == "t":
        reasons.append("video_recording")
    elif row["video"] != "f":
        reasons.append("unknown_media_type")
    if not rec_members:
        reasons.append("incomplete_recording_credit")
    if DEMO_TITLE.search(row["name"]):
        reasons.append("demo_requires_review")
    if collisions:
        reasons.append("shared_isrc")
    if not (participants.keys() & seeds):
        if raw_evidence and all(
            (track["release_status"] or "").casefold() == "bootleg"
            for track in raw_evidence
        ):
            reasons.append("bootleg_only")
        elif any(track["compilation"] for track in raw_evidence):
            reasons.append("compilation_or_credit_requires_review")
        elif raw_evidence and all(
            (track["release_status"] or "").casefold() in {"promotion", "promotional"}
            for track in raw_evidence
        ):
            reasons.append("promotion_only")
        else:
            reasons.append("no_confirmed_official_credit")
    if {"video_recording", "bootleg_only"} & set(reasons):
        outcome = "excluded"
    else:
        outcome = "review" if reasons else "accepted"
    return {
        "source_id": candidate,
        "mbid": row["gid"],
        "title": row["name"],
        "status": outcome,
        "reasons": reasons,
        "unconfirmed_seed_ids": sorted(seed_candidates - participants.keys()),
        "recording_credit_mbids": [member["mbid"] for member in rec_members.values()],
        "artists": [
            {
                "source_id": artist, **metadata, "track_mbids": role_evidence[artist],
                "role": metadata["role"] if track_roles[artist] == {metadata["role"]} else "unspecified",
            }
            for artist, metadata in sorted(participants.items())
        ],
        "official_track_ids": selected_tracks,
        "release_evidence": raw_evidence,
        "isrc_collisions": collisions,
    }


def assess(connection):
    connection.execute("BEGIN IMMEDIATE")
    try:
        if connection.execute("SELECT 1 FROM phases WHERE phase = 'validation'").fetchone():
            connection.commit()
            emit("phase_reused", phase="validation")
            return
        seeds = {row[0] for row in connection.execute("SELECT id FROM seeds")}
        totals = Counter()
        for (candidate,) in connection.execute("SELECT id FROM candidates ORDER BY id"):
            result = assess_recording(connection, candidate, seeds)
            connection.execute("INSERT INTO assessments VALUES (?, ?)", (candidate, json.dumps(result)))
            totals[result["status"]] += 1
            if totals.total() % 1000 == 0:
                emit("phase_progress", phase="validation", candidates=totals.total(), **totals)
        connection.execute("INSERT INTO phases VALUES ('validation', ?)", (json.dumps(totals),))
        connection.commit()
        emit("phase_finished", phase="validation", **totals)
    except BaseException:
        connection.rollback()
        raise


def write_report(connection, target):
    temporary = NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=target.parent, suffix=".tmp", delete=False,
    )
    path = Path(temporary.name)
    try:
        with temporary as report:
            for row in connection.execute("SELECT result FROM assessments ORDER BY recording"):
                report.write(row[0] + "\n")
        path.replace(target)
    finally:
        path.unlink(missing_ok=True)
