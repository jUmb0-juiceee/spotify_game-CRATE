"""Job checkpoints and append-only correction records in local SQLite."""
from contextlib import contextmanager
import hashlib
import json
import sqlite3
from uuid import UUID

from .rules import validate_observation


def json_key(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"))


def key_for(value):
    return hashlib.sha256(json_key(value).encode()).hexdigest()


def correction(row):
    row = dict(row)
    row["artist"] = str(UUID(row["artist"]))
    kind = row["kind"]
    if kind not in {"exclude","prefer","add","spotify"}:
        raise ValueError(f"Unknown correction kind: {kind}")
    if kind=="add":
        if not str(row.get("title","")).strip() or not row.get("proof"):
            raise ValueError("An addition needs a title and an external evidence reference")
        # A local research key does not masquerade as an invented MusicBrainz ID.
        row["recording"] = str(UUID(row["recording"])) if row.get("recording") else "local:"+key_for(row)[:24]
    else:
        row["recording"] = str(UUID(row["recording"]))
    if kind=="exclude" and type(row.get("excluded")) is not bool:
        raise ValueError("exclude requires excluded=true or false")
    if kind in {"prefer","spotify"}:
        row["edition"] = str(UUID(row["edition"]))
    if kind=="spotify":
        validate_observation(row["observation"])
    return row


class Store:
    def __init__(self,path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, manifest TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS results(
                source TEXT, artist TEXT, payload TEXT NOT NULL, PRIMARY KEY(source,artist));
            CREATE TABLE IF NOT EXISTS job_artists(
                job TEXT REFERENCES jobs(id), artist TEXT, source TEXT,
                PRIMARY KEY(job,artist), FOREIGN KEY(source,artist) REFERENCES results(source,artist));
            CREATE TABLE IF NOT EXISTS corrections(
                id INTEGER PRIMARY KEY, content TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE);
        """)

    def close(self):
        self.db.close()

    def correct(self, rows):
        parsed = [correction(row) for row in rows]
        with self.db:
            for row in parsed:
                # Optional supplied correction_id allows deliberately reapplying a
                # previously identical state while ordinary retries are idempotent.
                self.db.execute("INSERT OR IGNORE INTO corrections(content,idempotency_key) VALUES (?,?)",
                                (json_key(row),key_for(row)))

    def corrections(self):
        return [json.loads(data) for data, in self.db.execute("SELECT content FROM corrections ORDER BY id")]

    def job(self, manifest):
        identifier = key_for(manifest)[:20]
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO jobs VALUES (?,?)",(identifier,json_key(manifest)))
        return identifier

    def manifest(self, identifier):
        row = self.db.execute("SELECT manifest FROM jobs WHERE id=?",(identifier,)).fetchone()
        if not row:
            raise ValueError("Unknown moderation run")
        return json.loads(row[0])

    def existing(self, source, artist):
        return bool(self.db.execute("SELECT 1 FROM results WHERE source=? AND artist=?",(source,artist)).fetchone())

    def attach(self, job, source, artist, payload=None):
        with self.db:
            if payload is not None:
                self.db.execute("INSERT OR IGNORE INTO results VALUES (?,?,?)",(source,artist,json_key(payload)))
            self.db.execute("INSERT OR IGNORE INTO job_artists VALUES (?,?,?)",(job,artist,source))

    def results(self, job):
        for payload, in self.db.execute("""
            SELECT results.payload FROM job_artists JOIN results USING(source,artist)
            WHERE job_artists.job=? ORDER BY results.artist
        """,(job,)):
            yield json.loads(payload)


@contextmanager
def open_store(path):
    store = Store(path)
    try:
        yield store
    finally:
        store.close()
