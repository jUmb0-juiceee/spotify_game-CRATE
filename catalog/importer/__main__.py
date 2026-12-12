import argparse
import json
import sqlite3
import sys
import tarfile
from contextlib import ExitStack, closing
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile

import psycopg

from .artist_catalog import import_artists
from .control_report import write_control_report
from .publish import publish
from .snapshot import ImportSourceError, archive_members, indexed_members, read_snapshot
from .staging import PHASES, emit, extract_phase, initialize, open_work, parse_artists
from .validation import assess, write_report


def _arguments():
    parser = argparse.ArgumentParser(description="Импорт локальной выгрузки MusicBrainz")
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="показать версию схемы, размер и SHA-256")
    scan = commands.add_parser("scan", help="собрать и проверить выборку без записи в PostgreSQL")
    artists = commands.add_parser("artist-catalog", help="импортировать только метаданные артистов")
    for command in (inspect, scan, artists):
        command.add_argument("--archive", required=True, type=Path)
        command.add_argument("--sha256", help="SHA-256 из отдельно проверенного манифеста")
    scan.add_argument("--artists", required=True, type=Path, help="текстовый файл, один MBID на строку")
    scan.add_argument("--work-dir", required=True, type=Path, help="каталог отчёта и чекпоинтов")
    scan.add_argument("--fixture", action="store_true", help="пометить выгрузку как искусственную")
    for command in (scan, artists):
        command.add_argument("--archive-threads", type=int, choices=range(1, 9), default=1,
                             help="потоки чтения bzip2. Для значения больше 1 нужен пакет fast-import")
    artists.add_argument("--work-dir", required=True, type=Path, help="каталог индекса архива")
    artists.add_argument("--candidates", required=True, type=Path)
    artists.add_argument("--output", required=True, type=Path)
    artists.add_argument("--preview", action="store_true", help="JSON со сверкой, без записи в PostgreSQL")
    command = commands.add_parser("publish", help="явно опубликовать проверенную рабочую выборку")
    command.add_argument("--work-dir", required=True, type=Path)
    report = commands.add_parser("report", help="подготовить CSV и HTML для ручной проверки")
    report.add_argument("--work-dir", required=True, type=Path)
    report.add_argument("--output-dir", required=True, type=Path)
    return parser.parse_args()


def _index_archive(reader, snapshot, workspace):
    index = workspace / f"{snapshot.digest}.bzip2.idx"
    if index.is_file():
        reader.import_index(str(index))
        emit("archive_index_reused")
        return
    with NamedTemporaryFile(dir=workspace, suffix=".idx.tmp", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        reader.export_index(str(temporary))
        snapshot.check_unchanged()
        temporary.replace(index)
    finally:
        temporary.unlink(missing_ok=True)


def _archive_reader(stack, args, snapshot):
    if args.archive_threads == 1:
        return archive_members
    try:
        from indexed_bzip2 import IndexedBzip2File
    except ImportError as exc:
        raise ImportSourceError("Установите дополнение fast-import или используйте один поток") from exc
    emit("archive_index_started", threads=args.archive_threads)
    reader = stack.enter_context(closing(IndexedBzip2File(str(snapshot.path), parallelization=args.archive_threads)))
    _index_archive(reader, snapshot, args.work_dir)
    reader.seek(0)
    archive = stack.enter_context(tarfile.open(fileobj=reader, mode="r:"))
    archive.getmembers()
    emit("archive_index_ready", members=len(archive.members))
    return partial(indexed_members, archive)


def main():
    args = _arguments()
    try:
        if args.command in {"publish", "report"}:
            work_file = args.work_dir / "staging.sqlite3"
            if not work_file.is_file():
                raise ImportSourceError("В рабочем каталоге нет завершённой выборки")
            with closing(open_work(work_file, read_only=True)) as source:
                if args.command == "publish":
                    print(json.dumps({"import_run": publish(source)}))
                else:
                    artists = write_control_report(source, args.output_dir)
                    print(json.dumps({"report": str(args.output_dir / "index.html"), "artists": artists}))
            return 0

        emit("snapshot_started", archive=str(args.archive))
        snapshot = read_snapshot(args.archive, args.sha256)
        info = {
            "schema": snapshot.schema, "exported_at": snapshot.exported_at,
            "sha256": snapshot.digest, "size_bytes": snapshot.size,
        }
        emit("snapshot_ready", **info)
        if args.command == "inspect":
            print(json.dumps(info))
            return 0

        args.work_dir.mkdir(parents=True, exist_ok=True)
        with ExitStack() as stack:
            if args.command == "artist-catalog":
                args.output.parent.mkdir(parents=True, exist_ok=True)
                members = _archive_reader(stack, args, snapshot)
                totals = import_artists(snapshot, members, args.candidates, args.output, preview=args.preview)
                print(json.dumps(info | {"report": str(args.output), "counts": totals}))
                return 0
            artists = parse_artists(args.artists)
            connection = stack.enter_context(closing(open_work(args.work_dir / "staging.sqlite3")))
            initialize(connection, snapshot, artists, args.fixture)
            members = _archive_reader(stack, args, snapshot)
            for name, projections in PHASES.items():
                extract_phase(connection, snapshot, name, projections, members)
            assess(connection)
            report = args.work_dir / "assessment.jsonl"
            write_report(connection, report)
            totals = json.loads(connection.execute(
                "SELECT counters FROM phases WHERE phase = 'validation'"
            ).fetchone()[0])
        print(json.dumps(info | {"report": str(report), "fixture": args.fixture, "counts": totals}))
        return 0
    except KeyboardInterrupt:
        emit("interrupted", errors=0)
        return 130
    except (ImportSourceError, OSError, tarfile.TarError, sqlite3.Error) as exc:
        emit("error", errors=1, message=str(exc))
        return 1
    except (psycopg.Error, ValueError) as exc:
        emit("database_error", errors=1, code=getattr(exc, "sqlstate", None),
             message="Проверьте доступность PostgreSQL, конфигурацию и миграции")
        return 1


if __name__ == "__main__":
    sys.exit(main())
