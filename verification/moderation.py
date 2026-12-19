"""Reconcile sources without changing the catalog or administrator decisions."""
from collections import Counter, defaultdict
from time import perf_counter

from sqlalchemy import text
from .discogs import ids, name_key
from .rules import AVAILABLE, attribution, availability, choose, duplicate_map, identify, match_release, rank, version


def reverse_gaps(artist_id, external, editions, records, seen, edition_seen):
    """Propose missing titles without presenting every physical pressing as a gap."""
    known_tracks = defaultdict(set)
    known_titles = {name_key(row["title"]) for row in records.values()}
    known_editions = {name_key(row["title"]) for row in editions.values()}
    for edition in editions.values():
        for track in edition["tracks"]:
            if track.get("recording"):
                known_tracks[name_key(track["title"]),version(track["title"])].add(track["recording"])
    covered_masters = {r["master"] for r in external if r["master"] and
                       (r["id"] in edition_seen or name_key(r["title"]) in known_editions)}
    grouped = {}
    for release in external:
        if {name_key(x) for x in release["descriptions"]} & {
            "unofficial release","bootleg","promo","test pressing","partially unofficial",
        }:
            continue
        master = release["master"] or f"release:{release['id']}"
        absent = []
        for i,track in enumerate(release["tracks"]):
            title = name_key(track["title"])
            if (i not in seen[release["id"]] and artist_id in (track["credits"] or release["credits"])
                    and title not in known_titles):
                qualifier = version(track["title"])
                alternatives = sorted(known_tracks[title,qualifier])
                absent.append((("recording",master,title,tuple(sorted(qualifier))), {
                    "kind":"recording","title":track["title"],"position":track["position"],
                    "possible_mbids":alternatives,"status":"MISSING_FROM_CRATE",
                }))
        if (release["id"] not in edition_seen and release["master"] not in covered_masters
                and name_key(release["title"]) not in known_editions and artist_id in release["credits"]
                and absent):
            absent.append((("release",master),{"kind":"release","title":release["title"],"status":"MISSING_FROM_CRATE"}))
        for key,row in absent:
            current = grouped.setdefault(key,row | {"discogs_release":release["id"],"discogs_master":release["master"],
                                                    "examples":[],"observations":0})
            current["observations"] += 1
            if len(current["examples"])<5:
                current["examples"].append(release["id"])
    return list(grouped.values())


def verify_artist(mb, db, artist, source_artists, source_releases, facts, corrections, as_of, config):
    start = perf_counter()
    published,canonical,events,managed = facts
    internal,aliases = managed.get(artist,("",[]))
    records, editions, positions = mb.selection(artist,db)
    tolerance = config["duration_tolerance_ms"]
    markets,days = config["markets"],config["spotify_max_age_days"]
    identity = identify(mb.names[artist],aliases,mb.links.get(artist,[]),source_artists,source_releases,editions)
    external_id = identity["id"]
    artist_releases = [r for r in source_releases if external_id and
                       (external_id in r["credits"] or any(external_id in t["credits"] for t in r["tracks"]))]
    by_id = {r["id"]:r for r in source_releases}
    by_title = defaultdict(dict)
    for r in artist_releases:
        by_title[name_key(r["title"])][r["id"]] = r
    release_results = {}
    seen = defaultdict(set)
    edition_seen = set()
    matched_records = set()
    corroborated_tracks = defaultdict(list)
    for key, release in editions.items():
        options = dict(by_title.get(name_key(release["title"]),{}))
        options.update({d:by_id[d] for d in ids(release["links"],"release") if d in by_id})
        evidence = match_release(release,options.values(),external_id,tolerance)
        if not source_releases:
            evidence["status"] = "source_unavailable"
        elif not external_id and not options:
            evidence["status"] = "artist_unverified"
        release_results[key] = evidence
        for result in evidence["matches"]:
            peer = by_id[result["id"]]
            equivalent = result["id"] in evidence["equivalent_ids"]
            if evidence["id"] == result["id"] or equivalent or (external_id and result["status"] == "full" and release["complete"]):
                edition_seen.add(result["id"])
                for a,b in result["aligned"]:
                    seen[result["id"]].add(b)
                    rec = release["tracks"][a].get("recording")
                    if rec in records and (external_id in (peer["tracks"][b]["credits"] or peer["credits"])):
                        matched_records.add(rec)
                        if evidence["id"] == result["id"] or (equivalent and a in evidence["master_tracks"]) or (result["status"] == "full" and not result["conflicts"] and
                                                              evidence["status"] != "ambiguous"):
                            track = release["tracks"][a].get("track")
                            if track:
                                corroborated_tracks[track].append(result["id"])
    duplicate_decisions = []
    for key,value in events["duplicate"].items():
        found = db.execute(text("""
            SELECT left_mbid::text,right_mbid::text FROM review.duplicate_pairs WHERE id=CAST(:id AS bigint)
        """),{"id":key[0]}).one_or_none()
        duplicate_decisions.append(value | ({"pair":list(found)} if found and found[1] else {}))
    peers,roots = duplicate_map(records,canonical,duplicate_decisions,tolerance)
    manual = defaultdict(list)
    for correction in corrections:
        manual[correction["recording"]].append(correction)
    results = []
    for rid,row in sorted(records.items()):
        editorial = manual[rid]
        preferred = next((x.get("edition") for x in reversed(editorial) if x["kind"]=="prefer"),None)
        excluded_manually = next((x["excluded"] for x in reversed(editorial) if x["kind"]=="exclude"),False)
        active = {scope:events[scope].get((rid,context)) for scope,context in
                  (("admission",""),("existence",""),("artist",internal),("duplicate_flag",""))}
        negative = [s for s in ("admission","existence","artist") if (active[s] or {}).get("decision") in {"rejected","disputed"}]
        alternatives = []
        conflict = False
        for pos in positions[rid]:
            release = editions[pos["edition"]]
            proof = attribution(row,pos,artist)
            conflict |= proof=="credit_conflict"
            placement = events["placement"].get((pos["track"],internal))
            tags = version(row["title"])
            pos_tags = version(pos["title"])
            good = (release["status"]=="Official" and proof=="confirmed" and tags==pos_tags
                    and (placement or {}).get("decision") not in {"rejected","disputed"})
            compact_release = {k:v for k,v in release.items() if k!="tracks"}
            alternatives.append(pos | {"eligible":good,"authorship":proof,"release":compact_release,
                "discogs_track_releases":sorted(set(corroborated_tracks.get(pos["track"], ()))),
                "source_match":release_results[pos["edition"]]["status"],"placement":placement,
                "spotify":availability(release["links"]+row["links"],
                    [x["observation"] for x in editorial if x["kind"]=="spotify" and x["edition"]==pos["edition"]],
                    markets,as_of,days)})
        preliminary, selection_reason = choose(alternatives,preferred)
        current, current_reason = choose(alternatives,preferred,require_current=True)
        warnings = sorted(set(row["reasons"]) - {"shared_isrc","compilation_or_credit_requires_review",
                           "no_confirmed_official_credit","promotion_only","bootleg_only"})
        risks = list(warnings)
        if active["duplicate_flag"]:
            risks.append("manual_duplicate_flag")
        if any(other["status"].endswith("candidate") for other in peers.get(rid,{}).values()):
            risks.append("unresolved_duplicate")
        if rid in canonical and rid not in roots:
            risks.append("conflicting_canonical_evidence")
        if negative:
            risks.extend("manual_"+scope for scope in negative)
        if not preliminary:
            risks.append(selection_reason)
        if conflict and not preliminary:
            risks.append("credit_conflict")
        excluded = (excluded_manually or any((active[s] or {}).get("decision")=="rejected" for s in negative)
                    or "video_recording" in warnings or ("bootleg_only" in row["reasons"]
                        and not any(p["release"]["status"]=="Official" for p in alternatives)))
        metadata_risks = sorted(set(risks))
        metadata_decision = ("exclude" if excluded else "alternative" if rid in roots
                             else "review" if metadata_risks else "clear")
        if current_reason=="independent_releases_tied":
            risks.append(current_reason)
        if excluded:
            decision = "EXCLUDE_RECOMMENDED"
        elif rid in roots:
            decision = "CANONICAL_ALTERNATIVE"
        elif "unresolved_duplicate" in risks:
            decision = "DUPLICATE_CANDIDATE"
        elif risks:
            decision = "HOLD_FOR_REVIEW"
        elif not current:
            decision = "HOLD_SPOTIFY_UNVERIFIED"
        else:
            decision = "APPROVE_RECOMMENDED"
        target = current if decision=="APPROVE_RECOMMENDED" else preliminary
        selected = target["track"] if target else None
        for pos in alternatives:
            pos["representation"] = ("PRIMARY" if pos["track"]==selected else "ALTERNATIVE_REPRESENTATION"
                                     if pos["eligible"] else "NOT_ELIGIBLE")
        results.append({"mbid":rid,"title":row["title"],"credit_mbids":row["credit"],"duration":row["duration"],
            "versions":sorted(version(row["title"])),"original":row["status"],"original_reasons":row["reasons"],
            "decision":decision,"risks":sorted(set(risks)),"published":rid in published,"discogs_matched":rid in matched_records,
            "metadata_decision":metadata_decision,"metadata_risks":metadata_risks,
            "discogs_status":"MATCHED" if rid in matched_records else "NOT_FOUND_IN_DISCOGS" if external_id else "NOT_ASSESSED",
            "existence":"corroborated" if rid in matched_records else "musicbrainz_documented",
            "authorship":"confirmed" if preliminary else "conflict" if conflict else "unverified",
            "authorship_conflict":conflict,"canonical":roots.get(rid),
            "primary":target["edition"] if target else None,"primary_track":selected,"selection_reason":selection_reason,
            "spotify":target["spotify"]["status"] if target else None,"current_edition":current["edition"] if current else None,
            "historical_links":row["links"],"manual":active,"corrections":editorial,"duplicates":peers.get(rid,{}),
            "positions":alternatives})

    missing = reverse_gaps(external_id,artist_releases,editions,records,seen,edition_seen)
    missing.extend({**r,"origin":"manual"} for r in corrections if r["kind"]=="add")
    summary = summarize(results,missing)
    summary.update(seconds=round(perf_counter()-start,2),discogs_identity=identity["status"],
                   discogs_releases=len(artist_releases),editions=len(editions),
                   supported_editions=sum(r["status"]=="matched" for r in release_results.values()))
    return {"artist":artist,"name":mb.names[artist],"identity":identity,"summary":summary,
            "recordings":results,"missing":missing,"release_matches":release_results}


def summarize(results, missing):
    counts = Counter(row["decision"] for row in results)
    return {"processed":len(results),"discogs_matched":sum(row["discogs_matched"] for row in results),
        "decisions":dict(counts),"credit_conflicts":sum(row["authorship_conflict"] for row in results),
        "spotify":dict(Counter(row["spotify"] or "NO_PRIMARY" for row in results)),
        "historical_spotify":sum(any("open.spotify.com/" in x["url"] for x in r["historical_links"])
                                 or any(p["spotify"]["historical_links"] for p in r["positions"]) for r in results),
        "duplicate_pairs":len({tuple(sorted((r["mbid"],other))) for r in results for other in r["duplicates"]}),
        "missing_candidates":len(missing),"missing_release_candidates":sum(r["kind"]=="release" for r in missing),
        "missing_track_candidates":sum(r["kind"]=="recording" for r in missing),"primary_albums_replacing_singles":sum(
            any(rank(p["release"]) in (0,1) and p["track"]==r["primary_track"] for p in r["positions"])
            and any(p["eligible"] and rank(p["release"])==3 for p in r["positions"]) for r in results)}
