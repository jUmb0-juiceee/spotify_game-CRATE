import csv
import json
from collections import Counter
from contextlib import ExitStack
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

from .snapshot import ImportSourceError, canonical_mbid
from .staging import RULE_VERSION, STAGING_VERSION


ARTISTS = (
    "artist_mbid", "artist_name", "disambiguation", "official_editions", "official_release_groups",
    "candidates", "unique_recording_mbids", "accepted", "review", "excluded",
    "accepted_extra_editions", "possible_isrc_duplicates", "accepted_collaborations",
)
RELEASES = (
    "artist_mbid", "release_mbid", "release_group_mbid", "release_title", "release_group_type",
    "first_year_in_snapshot", "in_release_credit", "accepted_recordings_on_edition",
)
RECORDINGS = (
    "artist_mbid", "source_recording_id", "recording_mbid", "recording_title", "duration_ms",
    "status", "reasons", "confirmed_artist_mbids", "confirmed_artist_names",
    "official_editions_in_evidence", "extra_editions", "possible_duplicate_isrcs",
)
LINKS = (
    "artist_mbid", "source_recording_id", "recording_mbid", "track_mbid", "release_mbid",
    "release_title", "release_status", "compilation", "artist_in_track_credit",
    "accepted_for_artist", "included_edition",
)
STATUS = {"accepted": "Допущен", "review": "На проверку", "excluded": "Исключён"}
REASONS = {
    "bootleg_only": "Только бутлеги",
    "catalog_conflict": "Конфликт с локальным каталогом",
    "compilation_or_credit_requires_review": "Сборник или спорный кредит",
    "demo_requires_review": "Демозапись",
    "incomplete_recording_credit": "Неполный кредит записи",
    "missing_recording": "Строка записи отсутствует",
    "no_confirmed_official_credit": "Нет подтверждения на официальном издании",
    "promotion_only": "Только промоиздания",
    "shared_isrc": "Совпадающий ISRC у разных записей",
    "unconfirmed_artist_credit": "Принадлежность этому артисту требует проверки",
    "unknown_media_type": "Тип записи неизвестен",
    "video_recording": "Видеозапись",
}

_CANDIDATES = """
    WITH artist_candidates AS (
        SELECT r.id AS recording_id
        FROM artist_credit_name c JOIN recording r ON r.artist_credit = c.artist_credit
        WHERE c.artist = :artist
        UNION
        SELECT t.recording
        FROM artist_credit_name c JOIN track t ON t.artist_credit = c.artist_credit
        WHERE c.artist = :artist
    )
    SELECT a.result, r.length
    FROM artist_candidates c JOIN assessments a ON a.recording = c.recording_id
    LEFT JOIN recording r ON r.id = c.recording_id
    ORDER BY r.name COLLATE NOCASE, c.recording_id
"""
_EDITIONS = """
    SELECT r.gid, r.name, r.id, g.gid AS group_mbid, kind.name AS primary_type,
           EXISTS (
               SELECT 1 FROM artist_credit_name c
               WHERE c.artist_credit = r.artist_credit AND c.artist = :artist
           ) AS credited,
           (SELECT min(date_year) FROM (
               SELECT date_year FROM release_country WHERE release = r.id
               UNION ALL SELECT date_year FROM release_unknown_country WHERE release = r.id
           )) AS first_year
    FROM release r
    JOIN release_status s ON s.id = r.status AND lower(s.name) = 'official'
    LEFT JOIN release_group g ON g.id = r.release_group
    LEFT JOIN release_group_primary_type kind ON kind.id = g.type
    ORDER BY r.name COLLATE NOCASE, r.id
"""

_HTML_START = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>CRATE — контрольная выборка</title>
<style>
:root{color-scheme:light dark;font:16px/1.5 system-ui,sans-serif}
body{margin:0 auto;padding:1.5rem;max-width:76rem}
nav,summary,th{font-weight:600} header p{overflow-wrap:anywhere}
section{padding-block:1.5rem;border-top:1px solid GrayText}
details{margin-block:0.65rem} summary{cursor:pointer}
.table{overflow-x:auto} table{width:100%;border-collapse:collapse}
td,th{text-align:left;padding:.45rem .65rem;border-bottom:1px solid GrayText;vertical-align:top}
td ul{margin:.25rem 0;padding-inline-start:1.2rem}
</style></head><body><header><h1>Проверка музыкального каталога CRATE</h1>
"""


def _csv_row(writer, fields):
    writer.writerow(
        "'" + field if isinstance(field, str) and field.lstrip("\ufeff ").startswith(("=", "+", "-", "@", "\t", "\r", "\n"))
        else field
        for field in fields
    )


def _link(entity, mbid, label):
    text = escape(str(label or mbid or "—"))
    if not mbid:
        return text
    try:
        value = canonical_mbid(mbid)
    except ValueError:
        return text
    return f'<a href="https://musicbrainz.org/{entity}/{value}">{text}</a>'


def _table(html, headings, rows):
    html.write('<div class="table"><table><thead><tr>')
    html.write("".join(f'<th scope="col">{escape(heading)}</th>' for heading in headings))
    html.write("</tr></thead><tbody>")
    for row in rows:
        html.write("<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>\n")
    html.write("</tbody></table></div>")


def _recordings(source, artist, csv_writers):
    counts = Counter()
    unique = set()
    accepted_editions = Counter()
    html_rows = {status: [] for status in STATUS}

    for result, duration in source.execute(_CANDIDATES, {"artist": artist["id"]}):
        record = json.loads(result)
        reasons = list(record["reasons"])
        status = record["status"]
        participants = record.get("artists", [])
        if status == "accepted" and not any(member["mbid"] == artist["gid"] for member in participants):
            status = "review"
            reasons.append("unconfirmed_artist_credit")
        counts[status] += 1
        mbid = record.get("mbid")
        if mbid:
            unique.add(mbid)
        codes = sorted({collision["isrc"] for collision in record.get("isrc_collisions", [])})
        counts["isrc"] += bool(codes)
        counts["collaborations"] += status == "accepted" and len(participants) > 1

        included_tracks = set(record.get("official_track_ids", []))
        titles = {}
        accepted_for_recording = set()
        for evidence in record.get("release_evidence", []):
            release_id = evidence["release_mbid"]
            eligible = status == "accepted" and evidence["track_id"] in included_tracks
            track_ids = evidence["track_credit_mbids"]
            if release_id and (evidence["release_status"] or "").casefold() == "official":
                titles[release_id] = evidence["release_title"]
            if release_id and eligible:
                accepted_for_recording.add(release_id)
            _csv_row(csv_writers["recording_releases.csv"], (
                artist["gid"], record["source_id"], mbid, evidence["track_mbid"], release_id,
                evidence["release_title"], evidence["release_status"], int(evidence["compilation"]),
                int(artist["gid"] in track_ids), int(status == "accepted"), int(eligible),
            ))
        accepted_editions.update(accepted_for_recording)
        duplicates = max(0, len(accepted_for_recording) - 1)
        counts["extra_editions"] += duplicates
        names = ", ".join(member["name"] for member in participants)
        title = record.get("title") or f"Строка {record['source_id']}"
        _csv_row(csv_writers["recordings.csv"], (
            artist["gid"], record["source_id"], mbid, title, duration, status, "|".join(reasons),
            "|".join(member["mbid"] for member in participants), names, len(titles), duplicates, "|".join(codes),
        ))
        explanation = [REASONS.get(reason, reason) for reason in reasons]
        if codes:
            explanation.append(", ".join(codes))
        releases = "<br>".join(_link("release", release_id, name) for release_id, name in titles.items())
        html_rows[status].append((
            _link("recording", mbid, title), escape(names or "—"), releases or "—",
            escape(", ".join(explanation) or "—"),
        ))

    counts["candidates"] = sum(counts[status] for status in STATUS)
    counts["unique"] = len(unique)
    return counts, accepted_editions, html_rows


def _artist_report(source, artist, html, csv_writers):
    counts, accepted_editions, recording_rows = _recordings(source, artist, csv_writers)
    groups = set()
    editions = []
    for release in source.execute(_EDITIONS, {"artist": artist["id"]}):
        accepted = accepted_editions[release["gid"]]
        if not release["credited"] and not accepted:
            continue
        if release["group_mbid"]:
            groups.add(release["group_mbid"])
        _csv_row(csv_writers["releases.csv"], (
            artist["gid"], release["gid"], release["group_mbid"], release["name"],
            release["primary_type"], release["first_year"], release["credited"], accepted,
        ))
        editions.append((
            _link("release", release["gid"], release["name"]), escape(release["primary_type"] or "—"),
            str(release["first_year"] or "—"), "Да" if release["credited"] else "—", str(accepted),
        ))
    _csv_row(csv_writers["artists.csv"], (
        artist["gid"], artist["name"], artist["comment"], len(editions), len(groups),
        counts["candidates"], counts["unique"], counts["accepted"], counts["review"], counts["excluded"],
        counts["extra_editions"], counts["isrc"], counts["collaborations"],
    ))
    html.write(f'<section id="{canonical_mbid(artist["gid"])}"><h2>{_link("artist", artist["gid"], artist["name"])}</h2>')
    html.write(f'<p>MBID <code>{escape(artist["gid"])}</code> {escape(artist["comment"] or "")}</p>')
    html.write(
        f'<p>Кандидатов {counts["candidates"]} · уникальных MBID {counts["unique"]} · '
        f'изданий {len(editions)} · групп релизов {len(groups)} · '
        f'переизданий {counts["extra_editions"]} · совпадений ISRC {counts["isrc"]} · '
        f'подтверждённых совместных записей {counts["collaborations"]}</p>'
    )
    html.write(f'<details><summary>Официальные издания ({len(editions)})</summary>')
    _table(html, ("Издание", "Тип", "Год", "В кредите издания", "Допущено записей"), editions)
    html.write("</details>")
    for status, label in STATUS.items():
        html.write(f'<details><summary>{label} ({counts[status]})</summary>')
        _table(html, ("Запись", "Подтверждённые артисты", "Официальные издания в источнике", "Причины"),
               recording_rows[status])
        html.write("</details>")
    html.write("</section>")


def write_control_report(source, output_dir: Path):
    if not source.execute("SELECT 1 FROM phases WHERE phase = 'validation'").fetchone():
        raise ImportSourceError("Сначала завершите проверку контрольной выборки")
    profile = json.loads(source.execute("SELECT profile FROM job").fetchone()[0])
    if (profile.get("rules"), profile.get("staging")) != (RULE_VERSION, STAGING_VERSION):
        raise ImportSourceError("Для отчёта нужна выборка текущей версии. Выполните scan в новой папке")
    artists = source.execute(
        "SELECT a.id, a.gid, a.name, a.comment FROM artist a JOIN seeds s ON s.id = a.id ORDER BY a.name, a.gid"
    ).fetchall()
    if len(artists) != source.execute("SELECT count(*) FROM requested").fetchone()[0]:
        raise ImportSourceError("В рабочей выборке отсутствуют сведения о запрошенном артисте")
    output_dir.mkdir(parents=True, exist_ok=True)
    formats = {
        "artists.csv": ARTISTS, "releases.csv": RELEASES,
        "recordings.csv": RECORDINGS, "recording_releases.csv": LINKS,
    }
    with TemporaryDirectory(prefix=".report-", dir=output_dir) as temporary:
        draft = Path(temporary)
        with ExitStack() as stack:
            html = stack.enter_context((draft / "index.html").open("w", encoding="utf-8"))
            csv_writers = {}
            for name, headings in formats.items():
                file = stack.enter_context((draft / name).open("w", encoding="utf-8-sig", newline=""))
                csv_writers[name] = csv.writer(file)
                csv_writers[name].writerow(headings)
            html.write(_HTML_START)
            label = "Искусственная тестовая выгрузка" if profile["fixture"] else "Локальный снимок MusicBrainz"
            html.write(f'<p>{label} · схема {escape(str(profile["schema"]))} · {escape(profile["exported_at"])}</p>'
                       f'<p>SHA-256 <code>{escape(profile["sha256"])}</code></p>')
            html.write("<p>Допуск отражает автоматическую проверку выборки. Ручная приёмка проводится отдельно.</p>")
            csv_links = " · ".join(f'<a href="{name}">{name}</a>' for name in formats)
            html.write(f"<p>{csv_links}</p><nav aria-label=\"Артисты\">")
            links = " · ".join(
                f'<a href="#{canonical_mbid(artist["gid"])}">{escape(artist["name"])}</a>' for artist in artists
            )
            html.write(links + "</nav></header><main>")
            for artist in artists:
                _artist_report(source, artist, html, csv_writers)
            html.write("</main></body></html>")
        for name in formats:
            (draft / name).replace(output_dir / name)
        (draft / "index.html").replace(output_dir / "index.html")
    return len(artists)
