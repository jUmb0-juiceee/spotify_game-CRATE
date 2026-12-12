import re
import tarfile
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID


class ImportSourceError(ValueError):
    pass


SUPPORTED_SCHEMAS = {30, 31}
MAX_ROW_BYTES = 1024 * 1024
COPY_ESCAPE = re.compile(rb"\\([0-7]{1,3}|x[0-9a-fA-F]{1,2}|.)")
COPY_CONTROL = {
    b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r",
    b"t": b"\t", b"v": b"\v",
}

# Column order from the tagged MusicBrainz schema sources. The ISRC source
# column was removed in schema 31.
LAYOUT = {
    "artist": "id gid name sort_name begin_date_year begin_date_month begin_date_day "
              "end_date_year end_date_month end_date_day type area gender comment "
              "edits_pending last_updated ended begin_area end_area",
    "artist_type": "id name parent child_order description gid",
    "artist_alias": "id artist name locale edits_pending last_updated type sort_name "
                    "begin_date_year begin_date_month begin_date_day end_date_year end_date_month "
                    "end_date_day primary_for_locale ended",
    "artist_credit": "id name artist_count ref_count created edits_pending gid",
    "artist_credit_name": "artist_credit position artist name join_phrase",
    "recording": "id gid name artist_credit length comment edits_pending last_updated video",
    "track": "id gid recording medium position number name artist_credit length edits_pending "
             "last_updated is_data_track",
    "medium": "id release position format name edits_pending last_updated track_count gid",
    "release": "id gid name artist_credit release_group status packaging language script "
               "barcode comment edits_pending quality last_updated",
    "release_group": "id gid name artist_credit type comment edits_pending last_updated",
    "release_country": "release country date_year date_month date_day",
    "release_unknown_country": "release date_year date_month date_day",
    "release_status": "id name parent child_order description gid",
    "release_group_primary_type": "id name parent child_order description gid",
    "release_group_secondary_type": "id name parent child_order description gid",
    "release_group_secondary_type_join": "release_group secondary_type created",
    "medium_format": "id name parent child_order year has_discids description gid",
    "iso_3166_1": "area code",
    "isrc": "id recording isrc edits_pending created",
    "recording_gid_redirect": "gid new_id created",
}


def column_order(table: str, sequence: int) -> list[str]:
    if table == "isrc" and sequence == 30:
        return "id recording isrc source edits_pending created".split()
    return LAYOUT[table].split()


def canonical_mbid(value: str) -> str:
    return str(UUID(value))


def _unescape(match: re.Match[bytes]) -> bytes:
    token = match[1]
    if token[:1] in b"01234567":
        return bytes([int(token, 8) & 255])
    if token.startswith(b"x") and len(token) > 1:
        return bytes([int(token[1:], 16)])
    return COPY_CONTROL.get(token, token)


def copy_value(raw: bytes) -> str | None:
    if raw == b"\\N":
        return None
    if b"\\" in raw:
        raw = COPY_ESCAPE.sub(_unescape, raw)
    return raw.decode("utf-8")


def archive_members(path: Path, names: set[str]):
    remaining = names.copy()
    with tarfile.open(path, "r|bz2", bufsize=256 * 1024) as archive:
        for member in archive:
            name = member.name.removeprefix("./")
            if name not in remaining:
                continue
            with _member_file(archive, member, name) as stream:
                yield name, stream
            remaining.remove(name)
            if not remaining:
                return
    if remaining:
        raise ImportSourceError(f"В архиве отсутствуют файлы: {', '.join(sorted(remaining))}")


def _member_file(archive, member, name):
    if not member.isfile():
        raise ImportSourceError(f"{name}: ожидался обычный файл в архиве")
    stream = archive.extractfile(member)
    if stream is None:
        raise ImportSourceError(f"{name}: не удалось открыть файл в архиве")
    return stream


def indexed_members(archive, _path, names):
    members = {}
    for member in archive.getmembers():
        name = member.name.removeprefix("./")
        if name in names:
            if name in members:
                raise ImportSourceError(f"{name}: в архиве есть повторяющиеся файлы")
            members[name] = member
    missing = names - members.keys()
    if missing:
        raise ImportSourceError(f"В архиве отсутствуют файлы: {', '.join(sorted(missing))}")
    for name, member in members.items():
        with _member_file(archive, member, name) as stream:
            yield name, stream


@dataclass(frozen=True)
class Snapshot:
    path: Path
    schema: int
    exported_at: str
    digest: str
    size: int
    mtime_ns: int

    def check_unchanged(self) -> None:
        stat = self.path.stat()
        if (stat.st_size, stat.st_mtime_ns) != (self.size, self.mtime_ns):
            raise ImportSourceError("Файл выгрузки изменился во время чтения")


def read_snapshot(path: Path, expected_digest: str | None = None) -> Snapshot:
    files = {"SCHEMA_SEQUENCE", "TIMESTAMP"}
    metadata = {}
    stat = path.stat()
    for name, stream in archive_members(path, files):
        body = stream.read(1025)
        if len(body) > 1024:
            raise ImportSourceError(f"{name}: слишком длинное значение")
        try:
            metadata[name] = body.decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise ImportSourceError(f"{name}: ожидалось значение ASCII") from exc
    try:
        schema = int(metadata["SCHEMA_SEQUENCE"])
        timestamp = datetime.fromisoformat(metadata["TIMESTAMP"])
        if timestamp.utcoffset() is None:
            raise ValueError("timezone")
    except ValueError as exc:
        raise ImportSourceError("Некорректный SCHEMA_SEQUENCE или TIMESTAMP") from exc
    if schema not in SUPPORTED_SCHEMAS:
        raise ImportSourceError(f"Схема {schema} не поддерживается. Поддерживаются 30 и 31")
    digest = sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(4 * 1024 * 1024):
            digest.update(chunk)
    if expected_digest is not None and digest.hexdigest() != expected_digest.lower():
        raise ImportSourceError("SHA-256 архива не совпадает с указанной суммой")
    snapshot = Snapshot(path, schema, timestamp.isoformat(), digest.hexdigest(), stat.st_size, stat.st_mtime_ns)
    snapshot.check_unchanged()
    return snapshot


def projected_rows(stream, table, schema, columns, selectors=()):
    layout = column_order(table, schema)
    offsets = tuple(layout.index(column) for column in columns)
    filters = tuple((layout.index(column), keys) for column, keys in selectors)
    count = len(layout)
    line_no = 0
    while raw := stream.readline(MAX_ROW_BYTES + 1):
        line_no += 1
        if len(raw) > MAX_ROW_BYTES or not raw.endswith(b"\n"):
            raise ImportSourceError(f"{table}:{line_no}: строка оборвана или превышает 1 МиБ")
        fields = raw.removesuffix(b"\n").split(b"\t")
        if len(fields) != count:
            raise ImportSourceError(f"{table}:{line_no}: ожидалось {count} колонок, получено {len(fields)}")
        if filters and not any(fields[index] in keys for index, keys in filters):
            yield None
            continue
        try:
            yield tuple(copy_value(fields[index]) for index in offsets)
        except UnicodeDecodeError as exc:
            raise ImportSourceError(f"{table}:{line_no}: повреждён UTF-8") from exc
