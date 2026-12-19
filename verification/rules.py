"""Source matching, contextual moderation, and canonical representation."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from functools import lru_cache
import re
from urllib.parse import urlsplit

from .discogs import ids, name_key, transliterate

VERSION = re.compile(r"\b(remix|live|acoustic|demo|instrumental|radio edit|extended|clean|explicit|remaster(?:ed)?|sped up|slowed|re recorded|mono|stereo|reprise|karaoke|edit)\b")
EXPANDED = re.compile(r"\b(deluxe|expanded|bonus|anniversary|special edition|geek pack)\b")
AVAILABLE = "SPOTIFY_AVAILABLE"
UNVERIFIED = "SPOTIFY_UNVERIFIED"
SPOTIFY_STATUSES = {
    AVAILABLE, UNVERIFIED, "SPOTIFY_UNAVAILABLE_IN_MARKETS", "SPOTIFY_REMOVED_CONFIRMED",
    "SPOTIFY_LINK_FOUND", "SPOTIFY_VERSION_MISMATCH", "SPOTIFY_NOT_FOUND", "SPOTIFY_CHECK_ERROR",
}


@lru_cache(maxsize=32768)
def version(title):
    # Keep the original label in evidence. Only qualifiers after a boundary
    # classify the version; a song called "Live" is not necessarily live.
    return frozenset(tag for suffix in re.split(r"\s+[-–—]\s+|[\[\]()]", title or "")[1:]
                     for tag in VERSION.findall(name_key(suffix)))


def align(left, right, tolerance=2500):
    blocks = SequenceMatcher(a=[name_key(x["title"]) for x in left],
                             b=[name_key(x["title"]) for x in right], autojunk=False).get_matching_blocks()
    matches, conflicts = [], []
    for a,b,n in blocks:
        for i in range(n):
            x,y = left[a+i],right[b+i]
            d1,d2 = x.get("duration"),y.get("duration")
            if version(x["title"]) != version(y["title"]) or (d1 is not None and d2 is not None and abs(d1-d2)>tolerance):
                conflicts.append([a+i,b+i])
            else:
                matches.append([a+i,b+i])
    state = ("insufficient" if not left or not right else "full" if len(matches)==len(left)==len(right)
             else "partial" if matches else "mismatch")
    return {"status":state,"aligned":matches,"conflicts":conflicts,"counts":[len(left),len(right)]}


def official_urls(urls):
    return {(parsed.hostname, parsed.path.rstrip("/")) for url in urls if (parsed:=urlsplit(url)).hostname
            and parsed.path.strip("/") and parsed.hostname not in {"discogs.com","www.discogs.com","open.spotify.com","musicbrainz.org"}}


def identify(name, aliases, links, candidates, external, editions):
    direct = ids(links,"artist")
    official = official_urls(x["url"] for x in links if x.get("type") == "official homepage" and not x.get("ended"))
    names = {key for value in (name,*aliases) for key in (name_key(value),transliterate(value))}
    reference = defaultdict(list)
    for edition in editions.values():
        if edition["complete"] and edition["status"] == "Official" and len(edition["tracks"]) >= 2:
            reference[name_key(edition["title"])].append(edition)
    assessments = []
    for candidate in candidates:
        key = candidate["id"]
        keys = {name_key(re.sub(r"\s+\(\d+\)$","",x)) for x in (candidate["name"],*candidate["aliases"])}
        if key not in direct and not keys & names and not official & official_urls(candidate["links"]):
            continue
        matching = {name_key(row["title"]) for row in external if key in row["credits"] and any(
            align(e["tracks"],row["tracks"])["status"] == "full" for e in reference[name_key(row["title"])]
        )}
        signs = ([ "active_direct_link"] if key in direct else []) + (
                ["shared_official_url"] if official & official_urls(candidate["links"]) else [])
        if len(matching) >= 2 and keys & names:
            signs.append("name_and_multiple_full_tracklists")
        assessments.append({"id":key,"name":candidate["name"],"signs":signs,"matching_releases":len(matching)})
    linked = [x for x in assessments if "active_direct_link" in x["signs"]]
    corroborated = [x for x in linked if {"shared_official_url","name_and_multiple_full_tracklists"} & set(x["signs"])]
    if len(direct)>1:
        # An artist can have separate performance and legal-name profiles, or
        # an erroneous external link. Match the performance catalogue only
        # when one of the linked identities has independent catalogue evidence.
        strong = corroborated if len(corroborated)==1 else linked
        status = "confirmed" if len(corroborated)==1 else "ambiguous"
    else:
        strong = linked or [x for x in assessments if x["signs"]]
        status = "confirmed" if len(strong)==1 else "ambiguous" if len(strong)>1 else "unverified"
    return {"status":status,"id":strong[0]["id"] if status=="confirmed" else None,"direct_ids":sorted(direct),"alternatives":assessments}


def match_release(mb, candidates, artist_id, tolerance):
    direct = ids(mb["links"],"release")
    barcode = re.sub(r"\D","",mb.get("barcode") or "")
    years = {str(y) for _,y,_,_ in mb["dates"] if y}
    catalog = {name_key(x) for x in mb["catalog"]}
    results = []
    for d in candidates:
        same_credit = bool(artist_id and artist_id in d["credits"])
        if d["id"] not in direct and (not same_credit or name_key(d["title"]) != name_key(mb["title"])):
            continue
        match = align(mb["tracks"],d["tracks"],tolerance)
        signs = []
        if d["id"] in direct: signs.append("direct_link")
        if same_credit: signs.append("artist")
        if barcode and barcode in {re.sub(r"\D","",x or "") for x in d["barcodes"]}: signs.append("barcode")
        if catalog & {name_key(x) for x in d["catalog"] if x}: signs.append("catalog_number")
        if (d["date"] or "")[:4] in years: signs.append("year")
        if {name_key(x) for x in d["formats"]} & {name_key(x) for x in mb["formats"]}: signs.append("format")
        if d["country"] and any(territory and name_key(territory) == name_key(d["country"]) for territory,*_ in mb["dates"]):
            signs.append("region")
        if any(name_key(x) == mb["type"] for x in d["descriptions"]):
            signs.append("release_type")
        verified = not match["conflicts"] and (
            "direct_link" in signs or (same_credit and "barcode" in signs)
            or (same_credit and mb["complete"] and match["status"] == "full"
                and "catalog_number" in signs and ("year" in signs or "format" in signs)))
        results.append({"id":d["id"],"master":d["master"],"title":d["title"],"year":(d["date"] or "")[:4],
                        "signs":signs,"verified_edition":verified,**match})
    exact = [r for r in results if r["verified_edition"]]
    linked = [r for r in exact if "direct_link" in r["signs"]]
    exact = linked or exact
    masters = {r["master"] for r in exact}
    equivalent = len(exact)>1 and len(masters)==1 and bool(next(iter(masters))) and all(r["aligned"] for r in exact)
    shared = set.intersection(*({a for a,_ in r["aligned"]} for r in exact)) if equivalent else set()
    return {"status":"matched" if len(exact)==1 else "master_equivalent" if shared else
                     "ambiguous" if exact else "group_candidate" if results else "not_found",
            "id":exact[0]["id"] if len(exact)==1 else None,"matches":results,
            "master_tracks":sorted(shared),"equivalent_ids":[r["id"] for r in exact] if shared else []}


def attribution(recording, position, artist):
    recording, track = set(recording["credit"]),set(position["credits"])
    if artist in recording and artist in track:
        return "confirmed"
    if recording and track and ((artist in recording) != (artist in track)):
        return "credit_conflict"
    return "unverified"


def spotify_identifier(url, kind):
    parsed = urlsplit(url)
    match = re.fullmatch(r"/(?:intl-[a-zA-Z-]+/)?" + kind + r"/([a-zA-Z0-9]{22})/?", parsed.path)
    return match[1] if parsed.scheme=="https" and parsed.hostname=="open.spotify.com" and match else None


def availability(links, observations, markets, as_of, days):
    history = [link for link in links if any(spotify_identifier(link["url"],kind) for kind in ("album","track"))]
    latest = {}
    for row in observations:
        seen = datetime.fromisoformat(row["observed_at"])
        if row["market"] not in markets or not as_of-timedelta(days=days) <= seen <= as_of:
            continue
        market = row["market"]
        if market not in latest or seen >= datetime.fromisoformat(latest[market]["observed_at"]):
            latest[market] = row
    states = {row["status"] for row in latest.values()} - {UNVERIFIED,"SPOTIFY_CHECK_ERROR"}
    status = (AVAILABLE if AVAILABLE in states else next(iter(states)) if len(states)==1
              else "SPOTIFY_CHECK_ERROR" if latest else "SPOTIFY_LINK_FOUND" if history else UNVERIFIED)
    return {"status":status,"markets":sorted(latest),"proofs":list(latest.values()),"historical_links":history}


def rank(edition):
    tags = set(edition["secondary"])
    if tags & {"compilation","dj-mix","mixtape/street","live","remix"}:
        return 4
    kind = edition["type"]
    if kind == "album":
        return int(bool(EXPANDED.search(name_key(edition["title"]))))
    return {"ep":2,"single":3}.get(kind,4)


def first_date(edition):
    return min(((year,month or 13,day or 32) for _,year,month,day in edition["dates"] if year),default=(9999,13,32))


def choose(positions, preferred=None, require_current=False):
    eligible = [p for p in positions if p["eligible"] and
                (not require_current or p["spotify"]["status"] == AVAILABLE)]
    if preferred:
        eligible = [p for p in eligible if p["edition"]==preferred]
    if not eligible:
        return None, "no_eligible_representation"
    ordered = sorted(eligible,key=lambda p:(rank(p["release"]),first_date(p["release"]),p["edition"],p["track"]))
    head = ordered[0]
    if any(rank(p["release"])==rank(head["release"]) and
           first_date(p["release"])==first_date(head["release"]) and p["release"]["group"]!=head["release"]["group"]
           for p in ordered[1:]):
        return None, "independent_releases_tied"
    return head,"release_priority"


def duplicate_map(records, canonical, decisions, tolerance=2500):
    """Only explicit canonical evidence forms edges. Shared IDs are clues."""
    peers = defaultdict(dict)
    for key, rec in records.items():
        for other in rec.get("isrc_collisions",[]):
            peer = other.get("other_recording_mbid") or f"source:{other['other_source_id']}"
            if peer == key:
                continue
            match = records.get(peer)
            status = "candidate"
            if match:
                a,b = rec.get("duration"),match.get("duration")
                if version(rec["title"]) != version(match["title"]) and (version(rec["title"]) or version(match["title"])):
                    status = "different_version"
                elif name_key(rec["title"]) == name_key(match["title"]) and rec["credit"] == match["credit"] and a and b and abs(a-b)<=tolerance:
                    status = "consistent_candidate"
            data = peers[key].setdefault(peer,{"status":status,"isrcs":[]})
            data["isrcs"].append(other["isrc"])
    roots = defaultdict(set)
    for origin,target in canonical.items():
        roots[origin].add(target)
    for row in decisions:
        member,root = row.get("member"),row.get("canonical")
        if row["decision"]=="duplicate" and member and root:
            roots[member].add(root)
            peers[member].setdefault(root,{"status":"candidate","isrcs":[]})
        # Older administrative decisions for non-duplicates reference a pair ID.
        pair = row.get("pair")
        if pair and row["decision"] in {"different_version","unrelated"}:
            for first,second in (pair,pair[::-1]):
                if second in peers[first]:
                    peers[first][second].update(status=row["decision"],event_id=row["event_id"])
    result = {}
    for member, candidates in roots.items():
        if len(candidates)!=1:
            continue
        root = next(iter(candidates))
        if root == member or root in roots or any(entry.get("event_id") and entry["status"] in {"different_version","unrelated"}
                                                   for entry in (peers.get(member,{}).get(root,{}),peers.get(root,{}).get(member,{}))):
            continue
        result[member] = root
        for a,b in ((member,root),(root,member)):
            if b in peers[a]:
                peers[a][b]["status"] = "canonical"
    return dict(peers), result


def validate_observation(row):
    seen = datetime.fromisoformat(row["observed_at"])
    if seen.tzinfo is None or seen > datetime.now(timezone.utc):
        raise ValueError("Observation time must be in the past with a UTC offset")
    if row["status"] not in SPOTIFY_STATUSES or not re.fullmatch(r"[A-Z]{2}",row["market"]) or not row.get("proof"):
        raise ValueError("Invalid Spotify status, market or proof")
    if row["status"] == AVAILABLE and not (
        row.get("official") is True and row.get("exact_version") is True
        and row.get("playable_track") is True and row.get("playable_release") is True
        and spotify_identifier(row.get("track_url",""),"track") and spotify_identifier(row.get("release_url",""),"album")
    ):
        raise ValueError("Availability requires both exact official URLs and playable track/release")
