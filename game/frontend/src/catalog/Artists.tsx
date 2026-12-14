import { useEffect, useState } from "react";
import { Artist, Checkpoint, Group, Page } from "../catalogApi";
import { label, Meter, Options, Pager, ProgressButtons, Resource, Segments, Sheet, Source, year } from "./shared";

type Summary = { artists: number; imported: number; verified: number; awaiting_import: number;
  recordings: number; approved: number; disputed: number; rejected: number; duplicates: number; requests: number };

export function Overview({ open, revision }: Options) {
  const [detail, setDetail] = useState(false);
  return <>
    <h1>Управление каталогом</h1>
    <Resource<Checkpoint | null> path="/checkpoint" revision={revision}>{saved => saved &&
      <button className="cr-primary" onClick={() => open(saved.group
        ? { kind: "release", artist: saved.artist_id, group: saved.group, edition: saved.edition,
            offset: saved.offset, filter: saved.filter }
        : { kind: "artist", artist: saved.artist_id })}>Продолжить проверку</button>
    }</Resource>
    <Resource<{ positions_done: number; positions_disputed: number; editions_verified: number }>
      path="/placement-progress" revision={revision}>{progress =>
      <div className="cr-summary" aria-label="Прогресс сверки">
        <div><strong>{progress.positions_done}</strong><span>позиций сверено</span></div>
        <div><strong>{progress.editions_verified}</strong><span>изданий проверено</span></div>
        <div><strong>{progress.positions_disputed}</strong><span>спорных позиций</span></div>
      </div>
    }</Resource>
    <nav className="cr-sections" aria-label="Разделы каталога">
      <button className="cr-row cr-section-primary" onClick={() => open({ kind: "artists" })}><strong>Исполнители</strong><span aria-hidden>›</span></button>
      <button className="cr-row" onClick={() => open({ kind: "recordings", filter: "review" })}>Требуют проверки<span aria-hidden>›</span></button>
      <button className="cr-row" onClick={() => open({ kind: "duplicates" })}>Дубликаты<span aria-hidden>›</span></button>
      <button className="cr-row" onClick={() => open({ kind: "requests" })}>Заявки<span aria-hidden>›</span></button>
      <button className="cr-row" onClick={() => open({ kind: "history" })}>История<span aria-hidden>›</span></button>
    </nav>
    <details className="cr-details" onToggle={event => setDetail(event.currentTarget.open)}>
      <summary>Подробная статистика</summary>
      {detail && <Resource<Summary> path="/statistics" revision={revision}>{stats =>
        <dl className="cr-facts">
          <div><dt>Проверено исполнителей</dt><dd>{stats.verified} / {stats.artists}</dd></div>
          <div><dt>Дискографии</dt><dd>{stats.imported} · ожидают {stats.awaiting_import}</dd></div>
          <div><dt>Допуск записей</dt><dd>{stats.approved} утверждено · {stats.recordings} опубликовано</dd></div>
          <div><dt>Спорные / исключённые кандидаты</dt><dd>{stats.disputed} / {stats.rejected}</dd></div>
          <div><dt>Дубликаты / заявки</dt><dd>{stats.duplicates} / {stats.requests}</dd></div>
        </dl>
      }</Resource>}
    </details>
  </>;
}

const initialFilters = { q: "", status: "", imported: "", country: "", sort: "name" };
const activeCount = (filters: typeof initialFilters) => Number(!!filters.status) + Number(!!filters.imported) + Number(!!filters.country);
const statuses = ["not_started", "pending_review", "in_review", "needs_correction", "verified"];

export function Artists({ open, revision }: Options) {
  const [offset, setOffset] = useState(0);
  const [query, setQuery] = useState("");
  const [filters, setFilters] = useState(initialFilters);
  const [draft, setDraft] = useState<typeof initialFilters>();
  const count = activeCount(filters);
  useEffect(() => {
    const timer = window.setTimeout(() => {
      if (query.trim() !== filters.q) {
        setFilters(previous => ({ ...previous, q: query.trim() }));
        setOffset(0);
      }
    }, 250);
    return () => window.clearTimeout(timer);
  }, [query, filters.q]);

  const params = new URLSearchParams({ ...filters, offset: String(offset) });
  return <>
    <h1>Исполнители</h1>
    <div className="cr-search">
      <input type="search" aria-label="Поиск по имени или псевдониму" placeholder="Имя или псевдоним"
        value={query} maxLength={120} onChange={event => setQuery(event.target.value)} />
      <button onClick={() => setDraft(filters)}>Фильтры{count > 0 && ` · ${count}`}</button>
    </div>
    {count > 0 && <button className="cr-text" onClick={() => { setFilters({ ...initialFilters, q: filters.q }); setOffset(0); }}>Сбросить фильтры</button>}
    {draft && <Sheet title="Фильтры исполнителей" close={() => setDraft(undefined)}>
      <form className="cr-form" onSubmit={event => {
        event.preventDefault(); setFilters({ ...draft, q: query.trim() }); setOffset(0); setDraft(undefined);
      }}>
        <label>Проверка<select value={draft.status} onChange={event => setDraft({ ...draft, status: event.target.value })}>
          <option value="">Любой статус</option>
          {statuses.map(value => <option key={value} value={value}>{label(value)}</option>)}
        </select></label>
        <label>Дискография<select value={draft.imported} onChange={event => setDraft({ ...draft, imported: event.target.value })}>
          <option value="">Все исполнители</option><option value="imported">Импортированы</option>
          <option value="not_imported">Ожидают импорта</option>
        </select></label>
        <label>Код страны<input placeholder="Например, US" value={draft.country} pattern="[A-Z]{2}" maxLength={2}
          onChange={event => setDraft({ ...draft, country: event.target.value.toUpperCase().replace(/[^A-Z]/g, "") })} /></label>
        <label>Сортировка<select value={draft.sort} onChange={event => setDraft({ ...draft, sort: event.target.value })}>
          <option value="name">По алфавиту</option><option value="recordings">По числу записей</option>
        </select></label>
        <button className="cr-primary">Применить</button>
      </form>
    </Sheet>}
    <Resource<Page<Artist>> path={`/artists?${params}`} revision={revision}>{data => <>
      {data.items.length === 0 && <p>Исполнители по этим фильтрам не найдены.</p>}
      <ul className="cr-list">{data.items.map(a => <li key={a.id}>
        <button className="cr-row" onClick={() => open({ kind: "artist", artist: a.id })}>
          <span className="cr-row-main"><strong>{a.name}</strong><small>{label(a.review_status === "not_started" && a.import_status === "not_imported"
            ? "not_imported" : a.review_status)}</small>
            {a.placement_total > 0 && <Meter total={a.placement_total} done={a.placement_done} />}
          </span><span className="cr-chevron" aria-hidden>›</span>
        </button>
      </li>)}</ul>
      <Pager offset={offset} next={data.next} setOffset={setOffset} />
    </>}</Resource>
  </>;
}

const categories = [["album","Альбомы"], ["ep","EP"], ["single","Синглы"], ["more","Ещё"]] as const;
type Category = typeof categories[number][0];

export function ArtistDetail({ id, open, action, revision }: Options & { id: number }) {
  const [category, setCategory] = useState<Category>("album");
  const [more, setMore] = useState<"collaboration" | "other">("collaboration");
  const [offset, setOffset] = useState(0);
  const [details, setDetails] = useState(false);
  const current = category === "more" ? more : category;
  return <Resource<Artist> path={`/artists/${id}`} revision={revision}>{artist => <>
    <div className="cr-title-row"><h1>{artist.name}</h1>
      <button className="cr-icon" aria-label="Об исполнителе и статус проверки" onClick={() => setDetails(true)}>⋯</button>
    </div>
    <div className="cr-progress-block">
      <small>{label(artist.import_status === "not_imported" ? artist.import_status : artist.review_status)}</small>
      {artist.placement_total > 0 && <Meter total={artist.placement_total} done={artist.placement_done} />}
    </div>
    {details && <Sheet title={artist.name} close={() => setDetails(false)}>
      {artist.mbid && <Source kind="artist" id={artist.mbid} />}
      {artist.country_code && <p>Страна: {artist.country_code}</p>}
      {artist.aliases.length > 0 && <p>Псевдонимы: {artist.aliases.join(", ")}</p>}
      <p>Допуск записей: {artist.approved} утверждено · {artist.decided} с решением из {artist.total}</p>
      {artist.disputed > 0 && <p>Спорные случаи по записям: {artist.disputed}</p>}
      {artist.reviewed_at && <small>Последнее изменение {new Date(artist.reviewed_at).toLocaleString("ru")}</small>}
      {artist.import_status === "imported" && <ProgressButtons current={artist.version ? artist.review_status : null} update={decision => {
        setDetails(false);
        action(`/artists/${id}/progress`, { decision, version: artist.version }, "Изменить статус исполнителя");
      }} />}
    </Sheet>}
    <Segments name="Категории дискографии" options={categories} value={category}
      change={value => { setCategory(value); setOffset(0); }} />
    {category === "more" && <>
      <Segments name="Дополнительные категории" options={[["collaboration","Совместные"],["other","Прочие релизы"]]}
        value={more} change={value => { setMore(value); setOffset(0); }} />
      <div className="cr-inline-actions">
        <button onClick={() => open({ kind: "recordings", artist: id, filter: "pending" })}>Непроверенные записи</button>
        <button onClick={() => open({ kind: "recordings", artist: id, filter: "review" })}>Спорные</button>
        <button onClick={() => open({ kind: "recordings", artist: id, filter: "excluded" })}>Исключённые</button>
        <button onClick={() => open({ kind: "requests", artist: id })}>Отсутствующие</button>
      </div>
    </>}
    {artist.import_status !== "imported" ? <p>Дискография ожидает импорта.</p>
      : <Resource<Page<Group>> path={`/artists/${id}/groups?category=${current}&offset=${offset}`} revision={revision}>{data => <>
        {data.items.length === 0 && <p>В сохранённой выборке нет релизов этой категории.</p>}
        <ul className="cr-list">{data.items.map(group => <li key={group.mbid}>
          <button className="cr-row" onClick={() => open({ kind: "release", artist: id, group: group.mbid, edition: group.primary_mbid })}>
            <span className="cr-row-main"><strong>{group.title}</strong>
              <small>{[year(group.dates), label(group.category), group.editions > 1 ? `Изданий: ${group.editions}` : ""].filter(Boolean).join(" · ")}</small>
              {group.placement_total > 0 && <Meter total={group.placement_total} done={group.placement_done} />}
            </span><span className="cr-chevron" aria-hidden>›</span>
          </button>
        </li>)}</ul>
        <Pager offset={offset} next={data.next} setOffset={setOffset} />
      </>}</Resource>}
  </>}</Resource>;
}
