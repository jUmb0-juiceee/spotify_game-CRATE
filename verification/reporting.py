"""Compact per-artist HTML and streaming machine-readable result files."""
from collections import Counter, defaultdict
import csv
from html import escape
import json


def escaped(value):
    return escape(str(value if value is not None else ""))


def csv_row(writer, fields):
    writer.writerow([("'" + value) if isinstance(value,str) and value.lstrip().startswith(("=","+","-","@")) else value
                     for value in fields])


def html(title, body):
    return f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{escaped(title)}</title><style>
body{{font:16px system-ui;max-width:76rem;margin:auto;padding:1rem;color-scheme:light dark}}
h2{{margin:1rem 0 .25rem}}input,select{{font:inherit;padding:.45rem;margin:.5rem .3rem .5rem 0}}
summary{{cursor:pointer;padding:.35rem 0}}small{{opacity:.75}}table{{border-collapse:collapse}}
td,th{{border-bottom:1px solid GrayText;padding:.4rem;text-align:left}}li{{margin:.25rem}}
.secondary{{overflow-wrap:anywhere}}[hidden]{{display:none!important}}
</style><h1>{escaped(title)}</h1>{body}"""


def artist_html(result):
    groups = defaultdict(list)
    review = []
    for row in result["recordings"]:
        primary = next((p for p in row["positions"] if p["track"]==row["primary_track"]),None)
        if primary and row["decision"] in {"APPROVE_RECOMMENDED","HOLD_SPOTIFY_UNVERIFIED"}:
            groups[(primary["release"]["type"],primary["release"]["title"])].append((row,primary))
        else:
            review.append((row,primary))

    def item(row, primary):
        state = escaped(row["decision"])
        spotify = escaped(row["spotify"] or "—")
        title = escaped(row["title"])
        recording_url = f"https://musicbrainz.org/recording/{escaped(row['mbid'])}"
        release_url = f'<a href="https://musicbrainz.org/release/{escaped(primary["edition"])}">Издание MusicBrainz</a>' if primary else ""
        proof = escaped(", ".join(row["risks"] or row["original_reasons"]))
        return (f'<li data-status="{state}"><details><summary>{title} <small>{state} · {spotify}</small></summary>'
                f'<a href="{recording_url}">Запись MusicBrainz</a> {release_url}'
                f'<p class="secondary">{proof}</p><small>Представлений: {len(row["positions"])} · '
                f'кандидатов в дубликаты: {len(row["duplicates"])}</small></details></li>')

    labels = {"album":"Альбомы","ep":"EP","single":"Синглы","other":"Другое"}
    sections = []
    for (kind,title), rows in sorted(groups.items(),key=lambda entry: ({"album":0,"ep":1,"single":2}.get(entry[0][0],3),entry[0][1].casefold())):
        rows.sort(key=lambda pair:(pair[1]["disc"],pair[1]["position"],pair[0]["mbid"]))
        sections.append(f'<section class="group"><h2>{labels.get(kind,"Другое")} · {escaped(title)}</h2><ol>'
                        + "".join(item(*entry) for entry in rows) + "</ol></section>")
    sections.append('<section class="group"><h2>Спорные, исключённые и альтернативы</h2><ul>'
                    + "".join(item(*entry) for entry in review) + "</ul></section>")
    missing = "".join(f'<li>{escaped(row["title"])} · {escaped(row["kind"])}'
                      + (f' · <a href="https://www.discogs.com/release/{escaped(row["discogs_release"])}">Discogs</a>' if row.get("discogs_release") else "")
                      + "</li>" for row in result["missing"])
    filter_script = """<script>
const search=document.querySelector('#query'), status=document.querySelector('#status');
function filter(){ const query=search.value.toLowerCase();for(const section of document.querySelectorAll('.group')){
const rows=[...section.querySelectorAll('li')];for(const row of rows)
row.hidden=(!row.textContent.toLowerCase().includes(query)&&!section.querySelector('h2').textContent.toLowerCase().includes(query))||
(status.value&&row.dataset.status!==status.value);
section.hidden=rows.every(row=>row.hidden);}}
search.addEventListener('input',filter);status.addEventListener('change',filter);
</script>"""
    options = '<option value="">Все результаты</option>' + "".join(f'<option>{escaped(key)}</option>' for key in result["summary"]["decisions"])
    description = f'<p>Обработано {len(result["recordings"])} · сопоставлено в Discogs {result["summary"]["discogs_matched"]}</p>'
    return html(result["name"],'<a href="index.html">Все исполнители</a>'+description
        +f'<input id="query" aria-label="Поиск" placeholder="Название"><select id="status" aria-label="Результат">{options}</select>'
        +"".join(sections)+f"<details><summary>Предполагаемые пробелы ({len(result['missing'])})</summary><ul>{missing}</ul></details>"+filter_script)


def generate(store, run_id, output):
    output.mkdir(parents=True,exist_ok=True)
    rows = []
    totals = Counter()
    decisions, spotify = Counter(), Counter()
    unique = {}
    with (
        (output/"recordings.jsonl").open("w",encoding="utf-8") as recordings,
        (output/"release-matches.jsonl").open("w",encoding="utf-8") as releases,
        (output/"missing.jsonl").open("w",encoding="utf-8") as missing,
        (output/"summary.csv").open("w",encoding="utf-8-sig",newline="") as summary,
        (output/"spotify.csv").open("w",encoding="utf-8-sig",newline="") as availability,
        (output/"album-priority.csv").open("w",encoding="utf-8-sig",newline="") as priority,
        (output/"review-sample.csv").open("w",encoding="utf-8-sig",newline="") as sample,
    ):
        def line(file, value):
            file.write(json.dumps(value,ensure_ascii=False)+"\n")
        summary_writer = csv.writer(summary)
        summary_writer.writerow(["artist","processed","discogs_tracks","discogs_editions","excluded","review","missing_candidates","duplicate_pairs","spotify_available","seconds"])
        avail_writer = csv.writer(availability)
        avail_writer.writerow(["artist","recording_mbid","title","edition","status","markets","historical_links"])
        priority_writer = csv.writer(priority)
        priority_writer.writerow(["artist","recording_mbid","title","single","single_dates","album","album_dates","status"])
        sample_writer = csv.writer(sample)
        sample_writer.writerow(["artist","edition_mbid","title","reason","independent_review"])
        for result in store.results(run_id):
            from .rules import rank
            name, key, values = result["name"], result["artist"], result["summary"]
            (output/f"{key}.html").write_text(artist_html(result),encoding="utf-8")
            states = values["decisions"]
            pending = states.get("HOLD_FOR_REVIEW",0)+states.get("DUPLICATE_CANDIDATE",0)
            numbers = [values["processed"],values["discogs_matched"],values["supported_editions"],
                       states.get("EXCLUDE_RECOMMENDED",0),pending,values["missing_candidates"],values["duplicate_pairs"],
                       values["spotify"].get("SPOTIFY_AVAILABLE",0),values["seconds"]]
            csv_row(summary_writer,[name,*numbers])
            rows.append(f'<tr><th><a href="{key}.html">{escaped(name)}</a></th>'+ "".join(f"<td>{n}</td>" for n in numbers)+"</tr>")
            totals.update({k:v for k,v in values.items() if isinstance(v,int)})
            decisions.update(states)
            spotify.update(values["spotify"])
            sample_candidates = {}
            for record in result["recordings"]:
                line(recordings,{"artist":key,**record})
                previous = unique.get(record["mbid"],True)
                unique[record["mbid"]] = previous and record["decision"]=="APPROVE_RECOMMENDED"
                for position in record["positions"]:
                    proof = position["spotify"]
                    csv_row(avail_writer,[name,record["mbid"],record["title"],position["edition"],proof["status"],
                        ",".join(proof["markets"])," ".join(link["url"] for link in proof["historical_links"])])
                    difficulty = (4*any(link.get("ended") for link in proof["historical_links"])
                                  + 2*bool(record["duplicates"]) + int(position["release"]["type"]=="single"))
                    candidate = (difficulty,position["release"]["title"],position["edition"])
                    if position["edition"] not in sample_candidates or candidate[0]>sample_candidates[position["edition"]][0]:
                        sample_candidates[position["edition"]] = candidate
                head = next((p for p in record["positions"] if p["track"]==record["primary_track"]),None)
                if head and rank(head["release"]) in (0,1):
                    for single in record["positions"]:
                        if single["eligible"] and rank(single["release"])==3:
                            csv_row(priority_writer,[name,record["mbid"],record["title"],single["edition"],single["release"]["dates"],
                                head["edition"],head["release"]["dates"],record["decision"]])
            sample_sorted = sorted(sample_candidates.values())
            if sample_sorted:
                plain, complex_case = sample_sorted[0],sample_sorted[-1]
                csv_row(sample_writer,[name,plain[2],plain[1],"baseline","pending"])
                if complex_case[2]!=plain[2]:
                    csv_row(sample_writer,[name,complex_case[2],complex_case[1],"historical link / duplicate / single candidate","pending"])
            for mbid, result_match in result["release_matches"].items():
                line(releases,{"artist":key,"edition":mbid,**result_match})
            for gap in result["missing"]:
                line(missing,{"artist":key,**gap})
    totals = dict(totals)
    overall = {"artist_recordings":totals.pop("processed",0),"unique_recordings":len(unique),
               "unique_approved_across_artists":sum(unique.values()),**totals,"decisions":dict(decisions),"spotify":dict(spotify)}
    (output/"summary.json").write_text(json.dumps(overall,ensure_ascii=False,indent=2),encoding="utf-8")
    (output/"index.html").write_text(html("CRATE · отчёт модерации",
        '<p>Счётчики относятся к парам исполнитель–запись. Для каждой позиции Spotify проверяется отдельно.</p>'
        '<table><thead><tr><th>Исполнитель</th><th>Обработано</th><th>Треки Discogs</th><th>Издания Discogs</th>'
        '<th>Исключить</th><th>Спорно</th><th>Пробелы</th><th>Пары</th><th>Spotify</th><th>Секунды</th></tr></thead><tbody>'
        +"".join(rows)+"</tbody></table>"),encoding="utf-8")
    return overall
