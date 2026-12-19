"""Prepare, verify, resume and review the isolated research catalog."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from time import perf_counter
from uuid import UUID

from .discogs import digest, prepare
from .moderation import verify_artist
from .musicbrainz import MusicBrainz, database, extract_relationships, fingerprint, readonly, snapshot_facts
from .reporting import generate
from .storage import key_for, open_store

VERSION = "8.1.2"
DEFAULTS = {"markets":["US","GB","DE"],"spotify_max_age_days":7,"duration_tolerance_ms":2500,"max_artists":32,
            "discogs":True}
ROOT = Path(__file__).resolve().parents[1]


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir",type=Path,default=ROOT/"data/moderation")
    commands = parser.add_subparsers(dest="command",required=True)
    for action in ("prepare-sources","verify"):
        sub = commands.add_parser(action)
        sub.add_argument("--staging",type=Path,default=ROOT/"data/catalog-eight/staging.sqlite3")
        sub.add_argument("--links",type=Path)
        sub.add_argument("--discogs-index",type=Path)
        if action=="prepare-sources":
            sub.add_argument("--archive",type=Path,default=ROOT/"data/mbdump.tar.bz2")
            sub.add_argument("--index",type=Path)
            sub.add_argument("--discogs-dir",type=Path,default=ROOT/"data/discogs")
            sub.add_argument("--checksums",type=Path)
        else:
            choice = sub.add_mutually_exclusive_group(required=True)
            choice.add_argument("--preset",choices=["control-eight"])
            choice.add_argument("--artist-mbid",action="append")
            choice.add_argument("--artist-file",type=Path)
            sub.add_argument("--config",type=Path)
            sub.add_argument("--refresh",action="store_true")
    for action in ("resume","report"):
        commands.add_parser(action).add_argument("--run-id",required=True)
    commands.add_parser("correct").add_argument("--file",required=True,type=Path)
    return parser.parse_args()


def target_list(args):
    if args.artist_mbid:
        raw = args.artist_mbid
    elif args.artist_file and args.artist_file.suffix.lower()==".json":
        raw = json.loads(args.artist_file.read_text(encoding="utf-8-sig"))
        if isinstance(raw,dict):
            raw = raw["artists"]
    else:
        path = args.artist_file or ROOT/"catalog/control_artists.txt"
        raw = path.read_text(encoding="utf-8-sig").split()
    targets = sorted({str(UUID(key)) for key in raw})
    if not targets:
        raise ValueError("Select one or more artists")
    return targets


def config_for(path):
    result = DEFAULTS | (json.loads(path.read_text(encoding="utf-8")) if path else {})
    if result.keys()!=DEFAULTS.keys():
        raise ValueError("Unknown moderation config fields")
    if not result["markets"] or not all(re.fullmatch(r"[A-Z]{2}",m) for m in result["markets"]):
        raise ValueError("Markets require two-letter country codes")
    for name in ("spotify_max_age_days","duration_tolerance_ms","max_artists"):
        if type(result[name]) is not int or result[name]<=0:
            raise ValueError(f"{name} must be a positive integer")
    return result


def discogs_index(path):
    if not path or not path.is_file():
        return [],[],None
    from contextlib import closing
    with closing(readonly(path)) as db:
        marks = dict(db.execute("SELECT stage,manifest FROM checkpoints"))
        if marks.keys() != {"artists","releases"} or marks["artists"]!=marks["releases"]:
            return [],[],None
        artists = [json.loads(p) for p, in db.execute("SELECT payload FROM artists ORDER BY id")]
        releases = [json.loads(p) for p, in db.execute("SELECT payload FROM releases ORDER BY id")]
        return artists,releases,json.loads(marks["artists"])


def peak_memory():
    if os.name!="nt":
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if sys.platform=="darwin" else peak*1024
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("size",wintypes.DWORD),("faults",wintypes.DWORD)] + [
            (name,ctypes.c_size_t) for name in ("peak","working","peak_paged","paged","peak_nonpaged","nonpaged","page","peak_page")]

    current = ctypes.windll.kernel32.GetCurrentProcess
    current.restype = wintypes.HANDLE
    memory = ctypes.windll.psapi.GetProcessMemoryInfo
    memory.argtypes = [wintypes.HANDLE,ctypes.POINTER(Counters),wintypes.DWORD]
    counters = Counters()
    counters.size = ctypes.sizeof(counters)
    if memory(current(),ctypes.byref(counters),counters.size):
        return counters.peak
    return None

def execute(store, work, manifest, *, refresh=False, resume=None):
    start = perf_counter()
    now = datetime.now(timezone.utc)
    mb = MusicBrainz(Path(manifest["staging"]),Path(manifest["links"]))
    conf = manifest["policy"]
    targets = manifest["artists"]
    if len(targets)>conf["max_artists"] or set(targets)-mb.names.keys():
        raise ValueError("Target list exceeds configured limit or staging coverage")
    artists,releases,source_manifest = discogs_index(Path(manifest["discogs_index"])) if conf["discogs"] else ([],[],None)
    if source_manifest and (source_manifest["snapshot"] != mb.metadata["snapshot"]
                            or set(targets)-set(source_manifest["targets"])):
        raise ValueError("Discogs index does not cover this selection")
    edits = store.corrections()
    with database() as db:
        before = fingerprint(db)
        effective = fingerprint(db,activity=False)
        source = {"version":VERSION,"policy":conf,"day":now.date().isoformat(),
                  "staging":digest(mb.path),"links":digest(Path(manifest["links"])),
                  "discogs":source_manifest,"database":effective}
        manifest = manifest | {"source":source}
        if resume:
            old = store.manifest(resume)
            if old["source"]!=source or old["corrections"]!=key_for(edits):
                raise ValueError("Source, day or corrections changed. Start an incremental verify run.")
            manifest = old
        else:
            manifest["corrections"] = key_for(edits)
            manifest["refresh"] = now.isoformat() if refresh else None
            # Reuse the same evidence cut-off within a stable run.
            manifest["as_of"] = now.replace(hour=0,minute=0,second=0,microsecond=0).isoformat()
            if edits:
                observed = [datetime.fromisoformat(x["observation"]["observed_at"]) for x in edits if x["kind"]=="spotify"]
                if observed:
                    manifest["as_of"] = max(datetime.fromisoformat(manifest["as_of"]),*observed).isoformat()
        run = store.job(manifest)
        print(f"run: {run}",flush=True)
        facts = snapshot_facts(db)
        as_of = datetime.fromisoformat(manifest["as_of"])
        for artist in targets:
            relevant = [row for row in edits if row["artist"]==artist]
            token = key_for([source,relevant,manifest["refresh"],manifest["as_of"]])
            if store.existing(token,artist):
                store.attach(run,token,artist)
                print(f"{mb.names[artist]}: cached",flush=True)
                continue
            result = verify_artist(mb,db,artist,artists,releases,facts,relevant,as_of,conf)
            store.attach(run,token,artist,result)
            print(f"{mb.names[artist]}: {result['summary']['processed']} recordings",flush=True)
    with database() as db:
        after = fingerprint(db)
    reports = work/"reports"/run
    summary = generate(store,run,reports)
    integrity = {"before":before,"after":after,"same":before==after}
    (reports/"integrity.json").write_text(json.dumps(integrity,indent=2),encoding="utf-8")
    (reports/"run.json").write_text(json.dumps({"id":run,"rules":VERSION,"source":source,"seconds":round(perf_counter()-start,2),
        "discogs_index_bytes":Path(manifest["discogs_index"]).stat().st_size if source_manifest else 0,
        "staging_bytes":mb.path.stat().st_size,"peak_process_memory_bytes":peak_memory(),"network_requests":0},
        ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"report":str(reports),"processed":summary["artist_recordings"],"same_database":integrity["same"]},ensure_ascii=False))


def main():
    args = arguments()
    work = args.work_dir.resolve()
    work.mkdir(parents=True,exist_ok=True)
    if args.command=="prepare-sources":
        links = args.links or work/"mb-relationships.json"
        if not links.exists():
            index = args.index or next(args.staging.parent.glob("*.bzip2.idx"),None)
            if not index:
                raise ValueError("Supply the existing MusicBrainz bzip2 index")
            extract_relationships(args.staging,args.archive,index,links)
        checksums = args.checksums or work/"discogs/discogs_20261201_CHECKSUM.txt"
        prepare(args.staging,links,args.discogs_dir,args.discogs_index or work/"discogs-202612.sqlite3",checksums)
        return
    with open_store(work/"research.sqlite3") as store:
        if args.command=="correct":
            rows = json.loads(args.file.read_text(encoding="utf-8-sig"))
            store.correct(rows if isinstance(rows,list) else [rows])
            return
        if args.command=="report":
            store.manifest(args.run_id)
            generate(store,args.run_id,work/"reports"/args.run_id)
            return
        if args.command=="resume":
            manifest = store.manifest(args.run_id)
            execute(store,work,manifest,resume=args.run_id)
            return
        execute(store,work,{"staging":str(args.staging.resolve()),
            "links":str((args.links or work/"mb-relationships.json").resolve()),
            "discogs_index":str((args.discogs_index or work/"discogs-202612.sqlite3").resolve()),
            "artists":target_list(args),"policy":config_for(args.config)},refresh=args.refresh)


if __name__ == "__main__":
    try:
        main()
    except (ValueError,OSError) as exc:
        print(str(exc),file=sys.stderr)
        raise SystemExit(1) from exc
