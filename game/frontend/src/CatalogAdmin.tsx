import { FormEvent, ReactNode, useEffect, useRef, useState } from "react";
import { telegram } from "./telegram";
import { catalogApi, Artist, Change, Checkpoint, DateParts, Decision, Edition, Group, Page, Pair, Progress, Recording, Track, Version } from "./catalogApi";
import "./catalog.css";

type Screen =
  | { kind: "overview" | "artists" | "duplicates" | "history" }
  | { kind: "artist" | "requests"; artist?: number }
  | { kind: "group"; artist: number; group: string }
  | { kind: "edition"; artist: number; group: string; mbid: string }
  | { kind: "recording"; mbid: string; artist?: number }
  | { kind: "recordings"; artist?: number; filter?: string }
  | { kind: "pair"; id: number };

type Open = (screen: Screen) => void;
type Payload = { path: string; body: unknown; label: string };
type Action = (path: string, body: unknown, label: string) => void;
type Options = { open: Open; action: Action; revision: number };
type Selection = { mbid: string; version: Version };

const names: Record<string, string> = {
  accepted: "Допущена автоматически", review: "На проверку", excluded: "Исключена импортёром",
  approved: "Утверждено", rejected: "Отклонено", disputed: "Спорно", undo: "Отменить решение",
  imported: "Импортировано", not_imported: "Ожидает импорта", not_started: "Не начато",
  pending_review: "Ожидает проверки", in_review: "В работе", needs_correction: "Есть замечания", verified: "Проверено",
  album: "Альбомы", ep: "EP", single: "Синглы", collaboration: "Совместные работы", other: "Сборники и прочее",
  duplicate: "Дубликаты", unrelated: "Не связаны", different_version: "Разные версии",
  video_recording: "Видеозапись", unknown_media_type: "Тип медиа неизвестен",
  incomplete_recording_credit: "Неполные кредиты", demo_requires_review: "Демо требует проверки",
  shared_isrc: "Общий ISRC", bootleg_only: "Только неофициальные издания",
  compilation_or_credit_requires_review: "Сборник или спорные кредиты",
  promotion_only: "Только промоиздания", no_confirmed_official_credit: "Нет подтверждённых официальных кредитов",
};
const label = (key?: string | null) => key ? names[key] ?? key : "Не проверено";
const mb = (kind: string, id: string) => `https://musicbrainz.org/${kind}/${id}`;
const dateText = (date: DateParts) => [date.year, date.month, date.day].filter(x => x != null).map((x, i) => String(x).padStart(i ? 2 : 4, "0")).join("-");
const dates = (values: DateParts[]) => [...new Set(values.map(dateText).filter(Boolean))].sort().join(", ") || "Дата неизвестна";
const duration = (ms: number | null) => ms == null ? "Длительность неизвестна" : `${Math.floor(ms / 60000)}:${String(Math.floor(ms / 1000) % 60).padStart(2, "0")}`;

function useResource<T>(path: string, revision: number): { data?: T; error?: string } {
  const [result, setResult] = useState<{ path: string; data?: T; error?: string }>();
  useEffect(() => {
    let active = true;
    catalogApi<T>(path).then(data => { if (active) setResult({ path, data }); },
      error => { if (active) setResult({ path, error: error.message }); });
    return () => { active = false; };
  }, [path, revision]);
  return result?.path === path ? result : {};
}

function Resource<T>({ path, revision, children }: { path: string; revision: number; children: (value: T) => ReactNode }) {
  const { data, error } = useResource<T>(path, revision);
  if (error) return <p role="alert">{error}</p>;
  if (data === undefined) return <p role="status">Загрузка…</p>;
  return children(data);
}

function Pager({ offset, next, setOffset }: { offset: number; next: number | null; setOffset: (offset: number) => void }) {
  return <div className="catalog-controls">
    {offset > 0 && <button onClick={() => setOffset(Math.max(0, offset - 30))}>Предыдущая страница</button>}
    {next !== null && <button onClick={() => setOffset(next)}>Следующая страница</button>}
  </div>;
}

function Source({ kind, id }: { kind: string; id: string }) {
  return <a className="catalog-id" href={mb(kind, id)} target="_blank" rel="noreferrer">MusicBrainz · {id}</a>;
}

function Decisions({ onChoose, version, current, options = ["approved", "rejected", "disputed", "undo"] }: {
  current?: string | null; version: Version; onChoose: (decision: Decision) => void; options?: Decision[];
}) {
  return <div className="catalog-controls">
    {options.map(decision => <button key={decision} disabled={decision === "undo" && (version === null || !current)}
      onClick={() => onChoose(decision)}>{decision === "approved" ? "Утвердить" : decision === "rejected" ? "Отклонить" : decision === "disputed" ? "Отметить спорным" : label(decision)}</button>)}
  </div>;
}

function ProgressButtons({ current, update }: { current: string | null; update: (decision: Progress) => void }) {
  return <div className="catalog-controls">
    {(["in_review", "needs_correction", "verified", "undo"] as const).map(value =>
      <button key={value} disabled={current === value || (!current && value === "undo")} onClick={() => update(value)}>
        {value === "verified" ? "Завершить проверку" : label(value)}
      </button>)}
  </div>;
}

function Overview({ open, revision }: Options) {
  const metrics = {
    artists: "Исполнители", imported: "Импортированные дискографии", verified: "Проверено исполнителей",
    in_review: "Исполнители в работе", awaiting_import: "Ожидают импорта", recordings: "Опубликованные записи",
    approved: "Утверждено вручную", disputed: "Спорные записи", rejected: "Отклонено или исключено",
    duplicates: "Нерешённые совпадения", duplicate_flags: "Ручные отметки дубликатов", requests: "Заявки", auto_accepted: "Допущено импортёром",
    auto_disputed: "Спорно по импорту", auto_excluded: "Исключено импортёром",
  };
  return <>
    <h1>Управление каталогом</h1>
    <Resource<Checkpoint | null> path="/checkpoint" revision={revision}>{saved => saved &&
      <button onClick={() => open(saved.edition && saved.group
        ? { kind: "edition", artist: saved.artist_id, group: saved.group, mbid: saved.edition }
        : saved.group ? { kind: "group", artist: saved.artist_id, group: saved.group }
          : { kind: "artist", artist: saved.artist_id })}>Продолжить проверку</button>
    }</Resource>
    <div className="catalog-controls">
      <button onClick={() => open({ kind: "artists" })}>Исполнители</button>
      <button onClick={() => open({ kind: "recordings", filter: "review" })}>Спорные записи</button>
      <button onClick={() => open({ kind: "recordings", filter: "excluded" })}>Исключённые</button>
      <button onClick={() => open({ kind: "duplicates" })}>Дубликаты</button>
      <button onClick={() => open({ kind: "requests" })}>Заявки</button>
      <button onClick={() => open({ kind: "history" })}>История</button>
    </div>
    <Resource<Record<string, number>> path="/statistics" revision={revision}>{stats =>
      <dl className="catalog-metrics">{Object.entries(metrics).map(([name, title]) =>
        <div key={name}><dt>{title}</dt><dd>{stats[name]?.toLocaleString("ru")}</dd></div>)}</dl>
    }</Resource>
  </>;
}

function Artists({ open, revision }: Options) {
  const [offset, setOffset] = useState(0);
  const [query, setQuery] = useState("");
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [imported, setImported] = useState("");
  const [country, setCountry] = useState("");
  const [sort, setSort] = useState("name");
  const filter = (value: string, setter: (s: string) => void) => { setOffset(0); setter(value); };
  const params = new URLSearchParams({ q, country: country.length === 2 ? country : "", status, imported, sort, offset: String(offset) });
  return <>
    <h1>Исполнители</h1>
    <form className="catalog-controls" onSubmit={event => { event.preventDefault(); filter(query.trim(), setQ); }}>
      <input aria-label="Имя или псевдоним" placeholder="Имя или псевдоним" value={query} maxLength={120} onChange={event => setQuery(event.target.value)} />
      <button>Найти</button>
    </form>
    <div className="catalog-controls">
      <button onClick={() => filter("pending_review", setStatus)}>Ожидают проверки</button>
      <select aria-label="Статус проверки" value={status} onChange={event => filter(event.target.value, setStatus)}>
        <option value="">Любой статус проверки</option>
        {["not_started", "pending_review", "in_review", "needs_correction", "verified"].map(value =>
          <option key={value} value={value}>{label(value)}</option>)}
      </select>
      <select aria-label="Статус импорта" value={imported} onChange={event => filter(event.target.value, setImported)}>
        <option value="">Любой статус импорта</option><option value="imported">Импортированы</option>
        <option value="not_imported">Ожидают импорта</option>
      </select>
      <input aria-label="Код страны" placeholder="Страна (код)" value={country} maxLength={2}
        onChange={event => filter(event.target.value.toUpperCase().replace(/[^A-Z]/g, ""), setCountry)} />
      <select aria-label="Сортировка" value={sort} onChange={event => filter(event.target.value, setSort)}>
        <option value="name">По алфавиту</option><option value="recordings">По числу записей</option>
      </select>
    </div>
    <Resource<Page<Artist>> path={`/artists?${params}`} revision={revision}>{data => <>
      {data.items.length === 0 && <p>Исполнители по этим фильтрам не найдены.</p>}
      <ul className="catalog-list">{data.items.map(a => <li key={a.id}>
        <button className="catalog-link" onClick={() => open({ kind: "artist", artist: a.id })}>{a.name}</button>
        <p>{label(a.import_status)} · {label(a.review_status)}{a.country_code && ` · ${a.country_code}`}</p>
        {a.aliases.length > 0 && <details><summary>Псевдонимы ({a.aliases.length})</summary>{a.aliases.join(", ")}</details>}
        {a.mbid && <Source kind="artist" id={a.mbid} />}
        <p>Доступно {a.available} · утверждено {a.approved} · спорно {a.disputed}</p>
        {a.total > 0 && <label>Проверено {a.decided} из {a.total}<progress value={a.decided} max={a.total} /></label>}
      </li>)}</ul>
      <Pager offset={offset} next={data.next} setOffset={setOffset} />
    </>}</Resource>
  </>;
}

function ArtistDetail({ id, open, action, revision }: Options & { id: number }) {
  const [category, setCategory] = useState("album");
  const [offset, setOffset] = useState(0);
  return <Resource<Artist> path={`/artists/${id}`} revision={revision}>{artist => <>
    <h1>{artist.name}</h1>
    {artist.mbid && <Source kind="artist" id={artist.mbid} />}
    <p>{label(artist.import_status)} · {label(artist.review_status)}</p>
    {artist.reviewed_at && <p>Изменено {new Date(artist.reviewed_at).toLocaleString("ru")}</p>}
    {artist.import_status === "imported" && <>
      <p>Проверено {artist.decided} из {artist.total} · спорно {artist.disputed}</p>
      <ProgressButtons current={artist.version ? artist.review_status : null} update={decision =>
        action(`/artists/${id}/progress`, { decision, version: artist.version }, "Изменить статус исполнителя")} />
    </>}
    <div className="catalog-controls">
      <button onClick={() => open({ kind: "recordings", artist: id, filter: "pending" })}>Непроверенные</button>
      <button onClick={() => open({ kind: "recordings", artist: id, filter: "review" })}>Спорные</button>
      <button onClick={() => open({ kind: "recordings", artist: id, filter: "excluded" })}>Исключённые</button>
      <button onClick={() => open({ kind: "requests", artist: id })}>Отсутствующие записи</button>
    </div>
    {artist.import_status !== "imported" ? <p>Дискография ожидает импорта.</p> : <>
      <div aria-label="Категории релизов" className="catalog-controls">
        {["album", "ep", "single", "collaboration", "other"].map(value =>
          <button key={value} aria-pressed={category === value} onClick={() => { setCategory(value); setOffset(0); }}>{label(value)}</button>)}
      </div>
      <Resource<Page<Group>> path={`/artists/${id}/groups?category=${category}&offset=${offset}`} revision={revision}>{data => <>
        {data.items.length === 0 && <p>В сохранённой выборке нет релизов этой категории.</p>}
        <ul className="catalog-list">{data.items.map(group => <li key={group.mbid}>
          <button className="catalog-link" onClick={() => open({ kind: "group", artist: id, group: group.mbid })}>{group.title}</button>
          <p>{group.credit || "Кредиты неизвестны"} · изданий {group.editions}</p>
        </li>)}</ul>
        <Pager offset={offset} next={data.next} setOffset={setOffset} />
      </>}</Resource>
    </>}
  </>}</Resource>;
}

function GroupDetail({ group, artist, open, revision }: Options & { group: string; artist: number }) {
  const [offset, setOffset] = useState(0);
  return <Resource<Page<Edition> & { group: Group }> path={`/groups/${group}/editions?offset=${offset}`} revision={revision}>{data => <>
    <h1>{data.group.title}</h1><p>{data.group.credit} · {label(data.group.category)}</p>
    <Source kind="release-group" id={group} />
    <h2>Издания</h2>
    <ul className="catalog-list">{data.items.map(e => <li key={e.mbid}>
      <button className="catalog-link" onClick={() => open({ kind: "edition", artist, group, mbid: e.mbid })}>{e.title}</button>
      <p>{dates(e.dates)} · {e.status || "Статус источника неизвестен"} · {e.published ? "Опубликовано" : "Доказательство импорта"}</p>
      <Source kind="release" id={e.mbid} />
    </li>)}</ul>
    <Pager offset={offset} next={data.next} setOffset={setOffset} />
  </>}</Resource>;
}

function EditionDetail({ mbid, artist, open, action, revision }: Options & { mbid: string; artist: number }) {
  const [offset, setOffset] = useState(0);
  const [pending, setPending] = useState(false);
  const [selected, setSelected] = useState<Record<string, Selection>>({});
  const [message, setMessage] = useState("");
  useEffect(() => { setSelected({}); }, [revision]);
  function decide(decision: Decision, items = Object.values(selected)) {
    if (!items.length) { setMessage("Выберите позиции."); return; }
    action("/editions/decisions", { artist_id: artist, edition: mbid, items, decision, confirmed_count: items.length },
      `${label(decision)} · ${items.length} поз. только в этом издании для текущего исполнителя`);
  }
  async function approveEdition() {
    setMessage("");
    try {
      const { items } = await catalogApi<{ items: Selection[] }>(`/editions/${mbid}/bulk-preview?artist_id=${artist}`);
      decide("approved", items);
    } catch (error) { setMessage((error as Error).message); }
  }
  return <Resource<Page<Track> & { edition: Edition }> path={`/editions/${mbid}?artist_id=${artist}&offset=${offset}&pending=${pending}`} revision={revision}>
    {({ edition, items, next }) => <>
      <h1>{edition.title}</h1>
      <p>{edition.credit || "Кредиты неизвестны"} · {label(edition.category)} · {dates(edition.dates)}</p>
      <p>{edition.group_title} · изданий в группе: {edition.edition_count}</p>
      <Source kind="release" id={mbid} />
      <p>Проверка издания: {label(edition.review_status)}</p>
      <ProgressButtons current={edition.review_status} update={decision => action(
        `/editions/${mbid}/progress?artist_id=${artist}`, { decision, version: edition.version }, "Изменить статус издания")} />
      <h2>Трек-лист</h2>{!edition.complete && <p>Показаны позиции из сохранённой выборки. Полный исходный список доступен в MusicBrainz.</p>}
      <div className="catalog-controls">
        <label><input type="checkbox" checked={pending} onChange={event => { setPending(event.target.checked); setOffset(0); }} /> Только непроверенные</label>
        <button onClick={() => void approveEdition()}>Утвердить подходящие позиции</button>
        <button disabled={Object.keys(selected).length === 0} onClick={() => setSelected({})}>Снять выделение</button>
      </div>
      <p>Выбрано: {Object.keys(selected).length}</p>
      {Object.keys(selected).length > 0 && <Decisions current="selected" version={1} onChoose={decision => decide(decision)} />}
      {message && <p role="status">{message}</p>}
      {items.length === 0 && <p>Нет позиций для этого фильтра.</p>}
      <ul className="catalog-list">{items.map(track => <li key={track.mbid}>
        <div className="catalog-track">
          <input type="checkbox" aria-label={`Выбрать ${track.title}, диск ${track.disc}, трек ${track.number}`}
            checked={Boolean(selected[track.mbid])} onChange={event => {
              const checked = event.target.checked;
              setSelected(prev => {
                const next = { ...prev };
                if (checked && Object.keys(next).length < 300) next[track.mbid] = { mbid: track.mbid, version: track.version };
                else delete next[track.mbid];
                return next;
              });
            }} />
          {track.candidate_mbid ? <button className="catalog-link" onClick={() => open({ kind: "recording", mbid: track.candidate_mbid!, artist })}>
            {track.disc}.{track.number} {track.title}
          </button> : <strong>{track.disc}.{track.number} {track.title}</strong>}
        </div>
        <p>{track.credit || "Кредиты неизвестны"} · {duration(track.duration_ms)}</p>
        {track.recording_mbid && <Source kind="recording" id={track.recording_mbid} />}
        <p>{track.automatic ? label(track.automatic) : "Вне первоначального отбора"} · Позиция: {label(track.placement)} · Допуск: {label(track.admission)}</p>
        {track.reasons.length > 0 && <p>{track.reasons.map(label).join(" · ")}</p>}
        {!track.in_artist && <p>Запись вне кандидатов выбранного исполнителя.</p>}
        <details><summary>Решение по позиции</summary><Decisions current={track.placement} version={track.version}
          options={track.in_artist ? undefined : ["rejected", "disputed", "undo"]}
          onChoose={decision => decide(decision, [{ mbid: track.mbid, version: track.version }])} /></details>
      </li>)}</ul>
      <Pager offset={offset} next={next} setOffset={setOffset} />
    </>}
  </Resource>;
}

function RecordingList({ artist, initial, open, action, revision }: Options & { artist?: number; initial?: string }) {
  const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState(initial ?? "all");
  const [selected, setSelected] = useState<Record<string, Selection>>({});
  useEffect(() => { setSelected({}); }, [revision]);
  const selection = Object.values(selected);
  return <>
    <h1>Музыкальные записи</h1>
    <div className="catalog-controls">
      <select aria-label="Фильтр записей" value={status} onChange={event => { setStatus(event.target.value); setOffset(0); setSelected({}); }}>
        <option value="all">Все кандидаты</option><option value="pending">Непроверенные</option>
        <option value="review">Спорные</option><option value="excluded">Исключённые</option><option value="flagged">Помечены как дубликаты</option>
      </select>
      {selection.length > 0 && <button onClick={() => setSelected({})}>Снять выделение ({selection.length})</button>}
    </div>
    {selection.length > 0 && <Decisions version={1} current="selected" onChoose={decision => action("/recordings/decisions",
      { decision, items: selection, confirmed_count: selection.length },
      `${label(decision)} · ${selection.length} записей. Это решение по допуску самих записей.`)} />}
    <Resource<Page<Recording>> path={`/recordings?status=${status}&offset=${offset}${artist === undefined ? "" : `&artist_id=${artist}`}`} revision={revision}>{data => <>
      {data.items.length === 0 && <p>Записи по этому фильтру не найдены.</p>}
      <ul className="catalog-list">{data.items.map(record => <li key={record.mbid}>
        <div className="catalog-track">
          <input type="checkbox" aria-label={`Выбрать ${record.title}`} checked={Boolean(selected[record.mbid])} onChange={event => {
            const checked = event.target.checked;
            setSelected(prev => {
              const next = { ...prev };
              if (checked && Object.keys(next).length < 300) next[record.mbid] = { mbid: record.mbid, version: record.version };
              else delete next[record.mbid];
              return next;
            });
          }} />
          <button className="catalog-link" onClick={() => open({ kind: "recording", mbid: record.mbid, artist })}>{record.title}</button>
        </div>
        <p>{record.credit} · {label(record.automatic)} · {label(record.admission)}</p>
      </li>)}</ul>
      <Pager offset={offset} next={data.next} setOffset={setOffset} />
    </>}</Resource>
  </>;
}

type RecordingDetailData = Page<{
  mbid: string; title: string; group_mbid: string; dates: DateParts[]; disc: number;
  number: string; artist_id: number | null; published: boolean;
}> & { recording: Recording; artists: { artist_id: number; name: string; decision: string | null; version: Version }[] };

function RecordingDetail({ mbid, artist, open, action, revision }: Options & { mbid: string; artist?: number }) {
  const [offset, setOffset] = useState(0);
  return <Resource<RecordingDetailData> path={`/recordings/${mbid}?artist_id=${artist ?? 0}&offset=${offset}`} revision={revision}>
    {({ recording: r, artists, items, next }) => {
      const choose = (scope: string, version: Version, caption: string, artist_id?: number) => (decision: Decision) =>
        action(`/recordings/${mbid}/decision`, { scope, decision, version, artist_id }, caption);
      return <>
        <h1>{r.title}</h1>
        <p>{r.credit || "Кредиты неизвестны"} · {duration(r.duration_ms)}{r.isrcs.length ? ` · ISRC ${r.isrcs.join(", ")}` : ""}</p>
        <Source kind="recording" id={mbid} />
        <p>{label(r.automatic)}{r.reasons.length ? ` · ${r.reasons.map(label).join(" · ")}` : " · Импортёр не зафиксировал замечаний"}</p>
        <h2>Допуск записи</h2><p>{label(r.admission)}</p>
        {r.admission === "approved" && <p>{r.published_admission
          ? "Утверждена, основание для будущего игрового допуска подтверждено."
          : "Ручное утверждение сохранено. Для будущего допуска требуется проверить публикацию, связи или дубликаты."}</p>}
        <Decisions current={r.admission} version={r.version} onChoose={choose("admission", r.version, "Изменить решение о допуске записи")} />
        <button onClick={() => action(`/recordings/${mbid}/decision`, { scope: "admission", decision: "comment", version: r.version },
          "Добавить комментарий к записи")}>Добавить комментарий</button>
        <details><summary>Существование записи</summary><p>{label(r.existence)}</p>
          <Decisions current={r.existence} version={r.existence_version} onChoose={choose("existence", r.existence_version, "Изменить решение о существовании записи")} />
        </details>
        <details><summary>Принадлежность исполнителям</summary>
          {artists.map(a => <div key={a.artist_id}><p>{a.name} · {label(a.decision)}</p>
            <Decisions current={a.decision} version={a.version} onChoose={choose("artist", a.version, `Изменить принадлежность · ${a.name}`, a.artist_id)} />
          </div>)}
        </details>
        <details><summary>Возможный дубликат</summary>
          {r.canonical && <Source kind="recording" id={r.canonical} />}
          <Decisions current={r.duplicate_flag} version={r.flag_version} options={["disputed", "undo"]}
            onChoose={choose("duplicate_flag", r.flag_version, "Изменить отметку возможного дубликата")} />
        </details>
        <h2>Связанные издания</h2>
        <ul className="catalog-list">{items.map(e => <li key={`${e.mbid}:${e.disc}:${e.number}`}>
          {e.artist_id ? <button className="catalog-link" onClick={() => open({ kind: "edition", artist: e.artist_id!, group: e.group_mbid, mbid: e.mbid })}>{e.title}</button> : <strong>{e.title}</strong>}
          <p>{dates(e.dates)} · диск {e.disc}, позиция {e.number}</p><Source kind="release" id={e.mbid} />
        </li>)}</ul>
        <Pager offset={offset} next={next} setOffset={setOffset} />
      </>;
    }}
  </Resource>;
}

function Duplicates({ open, revision }: Options) {
  const [offset, setOffset] = useState(0);
  const [pending, setPending] = useState(true);
  return <>
    <h1>Возможные дубликаты</h1>
    <div className="catalog-controls">
      <label><input type="checkbox" checked={pending} onChange={event => { setPending(event.target.checked); setOffset(0); }} /> Только нерешённые</label>
      <button onClick={() => open({ kind: "recordings", filter: "flagged" })}>Ручные отметки</button>
    </div>
    <Resource<Page<Pair>> path={`/duplicates?offset=${offset}&pending=${pending}`} revision={revision}>{data => <>
      {data.items.length === 0 && <p>Пар по этому фильтру нет.</p>}
      <ul className="catalog-list">{data.items.map(pair => <li key={pair.id}>
        <button className="catalog-link" onClick={() => open({ kind: "pair", id: pair.id })}>
          {pair.left_title} / {pair.right_title ?? "Запись вне выборки"}
        </button><p>Общий ISRC: {pair.isrcs.join(", ")} · {label(pair.decision)}</p>
      </li>)}</ul>
      <Pager offset={offset} next={data.next} setOffset={setOffset} />
    </>}</Resource>
  </>;
}

function PairDetail({ id, open, action, revision }: Options & { id: number }) {
  const [canonical, setCanonical] = useState("");
  return <Resource<{ pair: Pair; recordings: (Recording & { editions: Edition[] })[] }> path={`/duplicates/${id}`} revision={revision}>
    {({ pair, recordings }) => <>
      <h1>Сравнение записей</h1>
      <p>Общий ISRC: {pair.isrcs.join(", ")} · {label(pair.decision)}</p>
      {pair.canonical && <p>Каноническая: <Source kind="recording" id={pair.canonical} /></p>}
      <div className="catalog-comparison">{recordings.map(record => <article key={record.mbid}>
        <h2>{record.title}</h2><p>{record.credit || "Кредиты неизвестны"} · {duration(record.duration_ms)}</p>
        <p>ISRC: {record.isrcs.join(", ") || "нет"}</p><Source kind="recording" id={record.mbid} />
        <button onClick={() => open({ kind: "recording", mbid: record.mbid })}>Проверить запись</button>
        <details><summary>Связанные издания</summary><ul className="catalog-list">{record.editions.map(e => <li key={e.mbid}>
          <strong>{e.title}</strong><p>{dates(e.dates)}</p><Source kind="release" id={e.mbid} />
        </li>)}</ul></details>
      </article>)}</div>
      {recordings.length < 2 && <p>Вторая запись вне локальной выборки. {pair.right_mbid ? <Source kind="recording" id={pair.right_mbid} /> : `Ключ источника: ${pair.right_key}`}</p>}
      <label>Каноническая запись <select value={canonical} onChange={event => setCanonical(event.target.value)}>
        <option value="">Выберите запись</option>
        {recordings.map(r => <option key={r.mbid} value={r.mbid}>{r.title} · {r.mbid}</option>)}
      </select></label>
      <div className="catalog-controls">{(["duplicate", "different_version", "unrelated", "disputed", "undo"] as const).map(decision =>
        <button key={decision} disabled={(decision === "duplicate" && !canonical) || (decision === "undo" && !pair.decision)}
          onClick={() => action(`/duplicates/${id}`, { decision, version: pair.version, canonical: decision === "duplicate" ? canonical : undefined }, "Сохранить решение по паре")}>
          {decision === "duplicate" ? "Подтвердить дубликат" : label(decision)}
        </button>)}</div>
    </>}
  </Resource>;
}

function Requests({ artist, revision, action }: Options & { artist?: number }) {
  const [offset, setOffset] = useState(0);
  const [kind, setKind] = useState("release");
  const [title, setTitle] = useState("");
  const [reference, setReference] = useState("");
  useEffect(() => { setTitle(""); setReference(""); }, [revision]);
  return <>
    <h1>Заявки на отсутствующие записи</h1>
    {artist ? <form className="catalog-form" onSubmit={event => {
      event.preventDefault();
      const value = reference.trim();
      action("/requests", { artist_id: artist, kind, title, ...(value ? { [value.startsWith("https://") ? "link" : "mbid"]: value } : {}) },
        "Сохранить заявку для выбранного исполнителя");
    }}>
      <label>Тип <select value={kind} onChange={event => setKind(event.target.value)}><option value="release">Релиз</option><option value="recording">Запись</option></select></label>
      <label>Название <input required maxLength={300} value={title} onChange={event => setTitle(event.target.value)} /></label>
      <label>Ссылка MusicBrainz или MBID <input maxLength={120} value={reference} onChange={event => setReference(event.target.value)} /></label>
      <button>Создать заявку</button>
    </form> : <p>Чтобы создать заявку, откройте нужного исполнителя.</p>}
    <Resource<Page<Change>> path={`/requests?offset=${offset}&artist_id=${artist ?? 0}`} revision={revision}>{data => <>
      {data.items.length === 0 && <p>Заявок пока нет.</p>}
      <ul className="catalog-list">{data.items.map(e => <li key={e.id}>
        <strong>{e.artist} · {String(e.value?.title)}</strong>
        <p>{e.value?.kind === "release" ? "Релиз" : "Запись"} · {new Date(e.at).toLocaleString("ru")}</p>
        {typeof e.value?.link === "string" && <a href={e.value.link} target="_blank" rel="noreferrer">MusicBrainz</a>}
        {typeof e.value?.mbid === "string" && <code>{e.value.mbid}</code>}
        {e.comment && <p>{e.comment}</p>}
      </li>)}</ul>
      <Pager offset={offset} next={data.next} setOffset={setOffset} />
    </>}</Resource>
  </>;
}

function History({ revision }: Options) {
  const [offset, setOffset] = useState(0);
  const scopes: Record<string, string> = { admission: "Допуск", existence: "Существование", artist: "Авторство",
    placement: "Позиция в издании", duplicate: "Дубликат", duplicate_flag: "Отметка дубликата",
    artist_progress: "Проверка артиста", edition_progress: "Проверка издания", request: "Заявка" };
  const state = (value: Change["value"]) => value ? typeof value.decision === "string"
    ? `${label(value.decision)}${value.canonical ? ` · ${value.canonical}` : ""}` : String(value.title ?? "") : "—";
  return <>
    <h1>История действий</h1>
    <Resource<Page<Change>> path={`/history?offset=${offset}`} revision={revision}>{data => <>
      {data.items.length === 0 && <p>Действий пока нет.</p>}
      <ul className="catalog-list">{data.items.map(e => <li key={e.id}>
        <strong>{scopes[e.scope] || e.scope} · администратор #{e.actor}</strong>
        <p>{new Date(e.at).toLocaleString("ru")}</p><code>{e.target}{e.context && ` · ${e.context}`}</code>
        <p>{state(e.previous)} → {state(e.value)}</p>{e.comment && <p>{e.comment}</p>}
      </li>)}</ul>
      <Pager offset={offset} next={data.next} setOffset={setOffset} />
    </>}</Resource>
  </>;
}

export function CatalogAdmin({ close }: { close: () => void }) {
  const [stack, setStack] = useState([{ screen: { kind: "overview" } as Screen, id: 0, scroll: 0 }]);
  const [revision, setRevision] = useState(0);
  const [confirmation, setConfirmation] = useState<Payload>();
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const serial = useRef(0);
  const checkpointQueue = useRef(Promise.resolve());
  function open(screen: Screen) {
    setMessage("");
    const id = ++serial.current;
    const scroll = window.scrollY;
    setStack(prev => [...prev.slice(0, -1), { ...prev[prev.length - 1], scroll }, { screen, id, scroll: 0 }]);
    let checkpoint: Checkpoint | undefined;
    if (screen.kind === "artist" && screen.artist) checkpoint = { artist_id: screen.artist };
    if (screen.kind === "group") checkpoint = { artist_id: screen.artist, group: screen.group };
    if (screen.kind === "edition") checkpoint = { artist_id: screen.artist, group: screen.group, edition: screen.mbid };
    if (checkpoint) {
      const data = checkpoint;
      checkpointQueue.current = checkpointQueue.current.then(async () => {
        await catalogApi("/checkpoint", data);
      }).catch(() => { setMessage("Не удалось сохранить место проверки."); });
    }
  }
  function back() {
    if (busy) return;
    if (confirmation) { setConfirmation(undefined); return; }
    if (stack.length === 1) close();
    else { setMessage(""); setStack(prev => prev.slice(0, -1)); }
  }
  const active = stack[stack.length - 1];
  useEffect(() => { window.scrollTo(0, active.scroll); }, [active.id, active.scroll]);
  useEffect(() => {
    const button = telegram()?.BackButton;
    button?.show(); button?.onClick(back);
    return () => { button?.offClick(back); button?.hide(); };
  });
  function action(path: string, body: unknown, title: string) {
    setMessage(""); setComment(""); setConfirmation({ path, body, label: title });
  }
  async function confirm(event: FormEvent) {
    event.preventDefault();
    if (!confirmation || busy) return;
    setBusy(true);
    try {
      await catalogApi(confirmation.path, { ...(confirmation.body as object), comment });
      setConfirmation(undefined); setRevision(value => value + 1); setMessage("Сохранено.");
    } catch (error) {
      setMessage((error as Error).message);
      setRevision(value => value + 1);
      setConfirmation(undefined);
    } finally { setBusy(false); }
  }
  function render(screen: Screen) {
    const options = { open, action, revision };
    switch (screen.kind) {
      case "overview": return <Overview {...options} />;
      case "artists": return <Artists {...options} />;
      case "artist": return <ArtistDetail {...options} id={screen.artist!} />;
      case "group": return <GroupDetail {...options} group={screen.group} artist={screen.artist} />;
      case "edition": return <EditionDetail {...options} mbid={screen.mbid} artist={screen.artist} />;
      case "recordings": return <RecordingList {...options} artist={screen.artist} initial={screen.filter} />;
      case "recording": return <RecordingDetail {...options} mbid={screen.mbid} artist={screen.artist} />;
      case "duplicates": return <Duplicates {...options} />;
      case "pair": return <PairDetail {...options} id={screen.id} />;
      case "requests": return <Requests {...options} artist={screen.artist} />;
      case "history": return <History {...options} />;
    }
  }
  return <section className="catalog">
    <div className="catalog-toolbar">
      <button onClick={back}>Назад</button>
      <button onClick={() => setRevision(value => value + 1)}>Обновить</button>
      {message && <span role="status">{message}</span>}
    </div>
    {stack.map(entry => <div key={entry.id} hidden={entry.id !== active.id}>{render(entry.screen)}</div>)}
    {confirmation && <div className="catalog-overlay">
      <form className="catalog-form catalog-confirm" role="dialog" aria-modal="true" aria-labelledby="catalog-confirm-title" onSubmit={confirm}>
        <h2 id="catalog-confirm-title">{confirmation.label}</h2>
        <label>Комментарий <textarea required={(confirmation.body as { decision?: string }).decision === "comment"}
          maxLength={2000} value={comment} onChange={event => setComment(event.target.value)} /></label>
        <div className="catalog-controls"><button type="button" disabled={busy} onClick={() => setConfirmation(undefined)}>Отмена</button>
          <button disabled={busy}>{busy ? "Сохраняем…" : "Подтвердить"}</button></div>
      </form>
    </div>}
  </section>;
}
