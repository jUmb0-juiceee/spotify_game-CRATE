"""Adapters for the indexed MusicBrainz archive and the existing staging DB."""
from collections import defaultdict
from contextlib import closing, contextmanager
import json
import sqlite3
import tarfile

from sqlalchemy import create_engine, text

from catalog.importer.snapshot import copy_value, read_snapshot
from game.backend.config import DatabaseSettings


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


@contextmanager
def database(settings=None):
    settings = settings or DatabaseSettings()
    engine = create_engine(settings.database_url(user="crate_app"), connect_args={
        "options": "-c default_transaction_read_only=on -c statement_timeout=60000",
    })
    try:
        with engine.connect() as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            if db.scalar(text("SHOW transaction_read_only")) != "on":
                raise RuntimeError("The audit requires read-only PostgreSQL")
            yield db
    finally:
        engine.dispose()


def fingerprint(db, activity=True):
    tables = {"music.artist_catalog":"artist_id", "music.recordings":"id", "music.releases":"id", "music.release_tracks":"id",
              "music.catalog_review_decisions":"id", "review.events":"id"}
    return {table:list(db.execute(text(
        f"SELECT count(*),md5(string_agg(to_jsonb(t)::text,'' ORDER BY {key})) FROM {table} t"
        + (" WHERE scope<>'checkpoint'" if table == "review.events" and not activity else "")
    )).one()) for table,key in tables.items()}


def snapshot_facts(db):
    canonical = {}
    published = set()
    for source, target in db.execute(text("""
        SELECT x.value,y.value FROM music.recordings r
        JOIN music.external_identifiers x ON x.entity_type='recording' AND x.entity_id=r.id
          AND x.identifier_type='mbid' AND x.state='active'
        LEFT JOIN music.external_identifiers y ON y.entity_type='recording' AND y.entity_id=r.canonical_recording_id
          AND y.identifier_type='mbid' AND y.state='active'
    """)):
        published.add(source)
        if target:
            canonical[source] = target
    events = defaultdict(dict)
    for scope, target, context, value, identifier in db.execute(text("""
        SELECT scope,target,context,value,id FROM review.latest WHERE value IS NOT NULL AND scope<>'checkpoint'
    """)):
        events[scope][(target,context)] = value | {"event_id":identifier}
    artists = {mbid:(str(key),aliases) for mbid,key,aliases in db.execute(text("""
        SELECT x.value,a.id,ARRAY(SELECT name FROM music.artist_aliases WHERE artist_id=a.id)
        FROM music.artists a JOIN music.external_identifiers x ON x.artist_id=a.id
        WHERE x.identifier_type='mbid' AND x.state='active'
    """))}
    return published, canonical, events, artists


def extract_relationships(staging, archive, index, output):
    from indexed_bzip2 import IndexedBzip2File

    def select(tar, table, count, position, keys, columns):
        keys = {str(value).encode("ascii") for value in keys}
        if not keys:
            return
        with tar.extractfile(f"mbdump/{table}") as stream:
            for raw in stream:
                if raw.split(b"\t", position+1)[position] not in keys:
                    continue
                fields = raw.removesuffix(b"\n").split(b"\t")
                if len(fields) != count:
                    raise ValueError(f"{table}: unexpected schema")
                yield tuple(copy_value(fields[i]) for i in columns)

    with closing(readonly(staging)) as stage:
        profile = json.loads(stage.execute("SELECT profile FROM job").fetchone()[0])
        selected = {kind:{str(key):mbid for key,mbid in stage.execute(f"SELECT id,gid FROM {table}")}
                    for kind,table in (("artist","seeds"),("release","release"),("recording","recording"),("release_group","release_group"))}
    snapshot = read_snapshot(archive, profile["sha256"])
    if snapshot.schema != 31:
        raise ValueError("This URL projection requires MusicBrainz schema 31")
    relations = []
    with closing(IndexedBzip2File(str(archive),parallelization=4)) as reader:
        reader.import_index(str(index))
        with tarfile.open(fileobj=reader,mode="r:") as tar:
            for kind,keys in selected.items():
                relations.extend((kind,keys[entity],link,url) for link,entity,url in
                    select(tar,f"l_{kind}_url",9,2,keys,(1,2,3)))
            urls = dict(select(tar,"url",5,0,{r[3] for r in relations},(0,2)))
            barcodes = dict(select(tar,"release",14,0,selected["release"],(1,9)))
            catalogs = defaultdict(list)
            for release,number in select(tar,"release_label",5,1,selected["release"],(1,3)):
                if number and number.casefold() not in ("none","[none]"):
                    catalogs[selected["release"][release]].append(number)
            statuses = {key:(kind,ended=="t") for key,kind,ended in
                        select(tar,"link",11,0,{r[2] for r in relations},(0,1,10))}
            kinds = dict(select(tar,"link_type",16,0,{r[0] for r in statuses.values()},(0,6)))
    snapshot.check_unchanged()
    links = defaultdict(list)
    for kind,mbid,link,url in relations:
        if url in urls:
            relation,ended = statuses.get(link,(None,False))
            links[mbid].append({"entity":kind,"url":urls[url],"type":kinds.get(relation),"ended":ended})
    payload = {"snapshot":snapshot.digest,"exported_at":snapshot.exported_at,"seeds":sorted(selected["artist"].values()),
               "links":links,"barcodes":{k:v for k,v in barcodes.items() if v},"catalog_numbers":catalogs}
    output.parent.mkdir(parents=True,exist_ok=True)
    temporary = output.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload,ensure_ascii=False),encoding="utf-8")
    temporary.replace(output)


class MusicBrainz:
    def __init__(self, path, relations):
        self.path = path
        self.metadata = json.loads(relations.read_text(encoding="utf-8"))
        self.links = self.metadata["links"]
        with closing(readonly(path)) as db:
            self.names = dict(db.execute("SELECT a.gid,a.name FROM seeds s JOIN artist a ON a.id=s.id"))
            profile = json.loads(db.execute("SELECT profile FROM job").fetchone()[0])
            if profile["sha256"] != self.metadata["snapshot"] or sorted(self.names) != self.metadata["seeds"]:
                raise ValueError("MusicBrainz archive metadata and staging database do not match")
            if not db.execute("SELECT 1 FROM phases WHERE phase='validation'").fetchone():
                raise ValueError("MusicBrainz staging extraction is unfinished")
            self.credits = defaultdict(set)
            for credit,mbid in db.execute("""
                SELECT n.artist_credit,a.gid FROM artist_credit_name n JOIN artist a ON a.id=n.artist
            """):
                self.credits[credit].add(mbid)
            self.days = defaultdict(list)
            for key, country, year,month,day in db.execute("""
                SELECT release,i.code,date_year,date_month,date_day FROM release_country c
                LEFT JOIN iso_3166_1 i ON i.area=c.country
                UNION ALL SELECT release,NULL,date_year,date_month,date_day FROM release_unknown_country
            """):
                self.days[key].append((country,year,month,day))
            self.formats = defaultdict(set)
            for key,fmt in db.execute("SELECT m.release,f.name FROM medium m JOIN medium_format f ON f.id=m.format"):
                self.formats[key].add(fmt)
            self.secondary = defaultdict(list)
            for key,kind in db.execute("""
                SELECT j.release_group,t.name FROM release_group_secondary_type_join j
                JOIN release_group_secondary_type t ON t.id=j.secondary_type
            """):
                self.secondary[key].append(kind.casefold())

    def selection(self, artist, db):
        records, editions = {}, {}
        positions = defaultdict(list)
        with closing(readonly(self.path)) as stage:
            seed = stage.execute("SELECT id FROM seeds WHERE gid=?",(artist,)).fetchone()[0]
            for raw,credit,leng in stage.execute("""
                SELECT a.result,r.artist_credit,r.length FROM assessments a JOIN recording r ON r.id=a.recording
            """):
                row = json.loads(raw)
                if seed in row.get("unconfirmed_seed_ids",[]) or any(r["source_id"] == seed for r in row.get("artists",[])):
                    records[row["mbid"]] = row | {"credit":sorted(self.credits[credit]),"duration":leng,
                                                  "links":self.links.get(row["mbid"],[])}
            wanted = {p["release_mbid"] for rec in records.values() for p in rec["release_evidence"]}
            for key,mbid,title,group,gid,kind,credit,status in stage.execute("""
                SELECT r.id,r.gid,r.name,g.gid,g.id,p.name,r.artist_credit,s.name FROM release r
                JOIN release_group g ON g.id=r.release_group LEFT JOIN release_group_primary_type p ON p.id=g.type
                LEFT JOIN release_status s ON s.id=r.status ORDER BY r.gid
            """):
                if mbid in wanted or artist in self.credits[credit]:
                    editions[mbid] = {"id":mbid,"title":title,"group":group,"type":(kind or "other").lower(),
                        "secondary":self.secondary[gid],"status":status,"dates":self.days[key],
                        "credits":sorted(self.credits[credit]),"formats":sorted(self.formats[key]),
                        "barcode":self.metadata.get("barcodes",{}).get(mbid),"catalog":self.metadata.get("catalog_numbers",{}).get(mbid,[]),
                        "links":self.links.get(mbid,[]),"tracks":[],"complete":False}
            for eid,rid,tid,title,credit,leng,disc,position,data in stage.execute("""
                SELECT r.gid,c.gid,t.gid,t.name,t.artist_credit,t.length,m.position,t.position,t.is_data_track
                FROM track t JOIN recording c ON c.id=t.recording JOIN medium m ON m.id=t.medium
                JOIN release r ON r.id=m.release ORDER BY m.position,t.position,t.gid
            """):
                if eid in editions and data == "f":
                    track = {"recording":rid,"track":tid,"edition":eid,"title":title,"credits":sorted(self.credits[credit]),
                             "duration":leng,"disc":disc,"position":position}
                    editions[eid]["tracks"].append(track)
                    if rid in records:
                        positions[rid].append(track)
        if editions:
            stream = db.execution_options(yield_per=1000).execute(text("""
                SELECT e.mbid::text,p.recording_mbid::text,p.mbid::text,p.title,p.duration_ms
                FROM review.editions e JOIN review.positions p ON p.edition_mbid=e.mbid
                WHERE e.complete AND e.mbid=ANY(CAST(:editions AS uuid[]))
                ORDER BY e.mbid,p.disc,p.position,p.mbid
            """),{"editions":list(editions)})
            for eid,rid,tid,title,leng in stream:
                entry = editions[eid]
                if not entry["complete"]:
                    entry["tracks"] = []
                    entry["complete"] = True
                entry["tracks"].append({"recording":rid,"track":tid,"title":title,"duration":leng})
        return records, editions, positions
