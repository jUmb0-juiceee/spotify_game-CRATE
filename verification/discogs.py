"""Stream official gzip XML dumps into selection-specific SQLite indexes."""
from contextlib import closing
import gzip
import hashlib
from functools import lru_cache
import json
from pathlib import Path
import re
import sqlite3
import xml.etree.ElementTree as ET


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@lru_cache(maxsize=32768)
def name_key(value):
    import unicodedata
    value = unicodedata.normalize("NFKC", value or "").casefold().replace("ё", "е")
    return " ".join(re.findall(r"[^\W_]+", value))


def transliterate(value):
    letters = dict(zip("абвгдежзийклмнопрстуфхцчшщъыьэюя",
                       "a b v g d e zh z i y k l m n o p r s t u f kh ts ch sh shch _ y _ e yu ya".split(), strict=True))
    return "".join(letters.get(char,char).replace("_","") for char in name_key(value))


def ids(links, kind):
    found = set()
    for link in links:
        match = re.fullmatch(r"https?://(?:www\.)?discogs\.com/" + kind + r"/([1-9]\d*)(?:-[^/?#]+)?(?:[?#].*)?", link["url"])
        if match and not link.get("ended"):
            found.add(match[1])
    return found


def credits(node):
    return [a.findtext("id") for a in node.findall("artists/artist") if a.findtext("id")]


def duration(value):
    try:
        parts = [int(x) for x in (value or "").split(":")]
        return sum(x * 60**i for i,x in enumerate(reversed(parts))) * 1000 if len(parts) in (2,3) else None
    except ValueError:
        return None


def release(row):
    tracks = []
    for track in row.iterfind("tracklist/.//track"):
        position, title = track.findtext("position"), track.findtext("title")
        if position and title and not track.findall("sub_tracks/track"):
            tracks.append({"position":position, "title":title, "duration":duration(track.findtext("duration")),
                           "credits":credits(track)})
    return {"id":row.get("id"), "title":row.findtext("title") or "", "credits":credits(row),
            "date":row.findtext("released"), "country":row.findtext("country"), "master":row.findtext("master_id"),
            "tracks":tracks, "formats":[n.get("name") for n in row.findall("formats/format")],
            "descriptions":[n.text for n in row.findall("formats/format/descriptions/description")],
            "barcodes":[n.get("value") for n in row.findall("identifiers/identifier") if n.get("type") == "Barcode"],
            "catalog":[n.get("catno") for n in row.findall("labels/label")]}


def artists(path, names, artist_ids):
    # iterparse handles profiles with embedded line breaks and escaped XML.
    with gzip.open(path, "rb") as stream:
        parser = iter(ET.iterparse(stream, events=("start","end")))
        _, root = next(parser)
        if root.tag != "artists":
            raise ValueError("Unexpected Discogs artists XML root")
        depth = 1
        for event, elem in parser:
            depth += 1 if event == "start" else -1
            if event == "end" and depth == 1:
                artist_id, title = elem.findtext("id"), elem.findtext("name") or ""
                aliases = [node.text for node in elem.findall("namevariations/name") if node.text]
                key = name_key(re.sub(r"\s+\(\d+\)$", "", title))
                if artist_id in artist_ids or key in names or any(name_key(x) in names for x in aliases):
                    yield {"id":artist_id,"name":title,"aliases":aliases,
                           "links":[node.text for node in elem.findall("urls/url") if node.text]}
                root.remove(elem)


def releases(path, artist_ids, release_ids):
    # Official dump has one top-level <release id="…"> per record. Split at
    # closing tags in bounded chunks (profiles/notes have escaped markup).
    # Parse XML only for potential matches, then validate actual artist credits.
    artist_pattern = re.compile(rb"<id>(?:" + b"|".join(key.encode("ascii") for key in sorted(artist_ids)) + rb")</id>") if artist_ids else None
    start = re.compile(rb'^<release id="([0-9]+)">')
    suffix = b"</release>"
    with gzip.open(path,"rb") as stream:
        if stream.readline().strip() != b"<releases>":
            raise ValueError("Unexpected Discogs releases XML root")
        tail = b""
        while chunk := stream.read(4 * 1024 * 1024):
            parts = (tail + chunk).split(suffix)
            tail = parts.pop()
            if len(tail) > 32*1024*1024:
                raise ValueError("Unrecognised release framing")
            for part in parts:
                part = part.lstrip()
                match = start.match(part)
                if not match:
                    raise ValueError("Unrecognised release framing")
                if match[1].decode("ascii") not in release_ids and (not artist_pattern or not artist_pattern.search(part)):
                    continue
                entry = release(ET.fromstring(part + suffix))
                if entry["id"] in release_ids or set(entry["credits"]) & artist_ids or any(set(t["credits"]) & artist_ids for t in entry["tracks"]):
                    yield entry
        if tail.strip() != b"</releases>":
            raise ValueError("Discogs release file ended unexpectedly")


def prepare(staging, relations, dumps, output, checksums, target_file=None):
    names = set()
    with closing(sqlite3.connect(staging.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        seeds = dict(db.execute("SELECT a.gid,a.name FROM seeds s JOIN artist a ON a.id=s.id"))
    if target_file:
        targets = set(target_file.read_text(encoding="utf-8-sig").split())
        if targets - seeds.keys():
            raise ValueError("Artist list is not covered by staging database")
        seeds = {key:value for key,value in seeds.items() if key in targets}
    for title in seeds.values():
        names.update((name_key(title), transliterate(title)))
    metadata = json.loads(relations.read_text(encoding="utf-8"))
    direct_ids = set().union(*(ids(metadata["links"].get(key, []),"artist") for key in seeds))
    direct_releases = set().union(*(ids(rows,"release") for rows in metadata["links"].values()
                                   if rows and rows[0]["entity"] == "release"))
    signature = {name:checksum for checksum,name in (line.split() for line in checksums.read_text().splitlines() if line.strip())}
    archive_paths = [dumps / name for name in sorted(signature) if name.endswith(("_artists.xml.gz","_releases.xml.gz"))]
    if len(archive_paths) != 2:
        raise ValueError("Expected one artists dump and one releases dump")
    manifest = json.dumps({"snapshot":metadata["snapshot"],"relations":digest(relations),
                           "targets":sorted(seeds),"archives":{p.name:signature[p.name] for p in archive_paths},
                           "index_version":1}, sort_keys=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(output)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS checkpoints(stage TEXT PRIMARY KEY, manifest TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS artists(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS releases(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        """)
        saved = dict(db.execute("SELECT stage,manifest FROM checkpoints"))
        if any(value != manifest for value in saved.values()):
            raise ValueError("Use a separate Discogs index path for changed sources or targets")
        for stage, archive in zip(("artists","releases"), archive_paths, strict=True):
            if stage in saved:
                continue
            if digest(archive) != signature[archive.name]:
                raise ValueError(f"{archive.name}: official SHA-256 mismatch")
            print(f"{stage}: archive verified", flush=True)
            selected = artists(archive, names, direct_ids) if stage == "artists" else releases(
                archive, {r[0] for r in db.execute("SELECT id FROM artists")} | direct_ids, direct_releases)
            with db:
                db.executemany(f"INSERT INTO {stage} VALUES (?,?)",
                               ((entry["id"],json.dumps(entry,ensure_ascii=False)) for entry in selected if entry["id"]))
                db.execute("INSERT INTO checkpoints VALUES (?,?)", (stage,manifest))
            print(f"{stage}: {db.execute(f'SELECT count(*) FROM {stage}').fetchone()[0]} selected", flush=True)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("staging","relations","dumps","output","checksums"):
        parser.add_argument(argument, type=Path)
    parser.add_argument("--target-file", type=Path)
    prepare(**vars(parser.parse_args()))
