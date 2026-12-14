import { useEffect, useState } from "react";
import { Change, Edition, Page, Pair, Recording } from "../catalogApi";
import { Options, label, dates, duration, Resource, Pager, Source } from "./shared";

export function Duplicates({ open, revision }: Options) {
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
      <ul className="cr-list">{data.items.map(pair => <li key={pair.id}>
        <button className="cr-row" onClick={() => open({ kind: "pair", id: pair.id })}>
          <span className="cr-row-main"><strong>{pair.left_title}</strong>
            <strong>{pair.right_title ?? "Запись вне выборки"}</strong>
            <small>Общий ISRC · {label(pair.decision)}</small></span><span aria-hidden>›</span>
        </button>
      </li>)}</ul>
      <Pager offset={offset} next={data.next} setOffset={setOffset} />
    </>}</Resource>
  </>;
}

export function PairDetail({ id, open, action, revision }: Options & { id: number }) {
  const [canonical, setCanonical] = useState("");
  return <Resource<{ pair: Pair; recordings: (Recording & { editions: Edition[] })[] }> path={`/duplicates/${id}`} revision={revision}>
    {({ pair, recordings }) => <>
      <h1>Сравнение записей</h1>
      <p>Общий ISRC · {label(pair.decision)}</p>
      <div className="catalog-comparison">{recordings.map(record => <article key={record.mbid}>
        <h2>{record.title}</h2><p>{record.credit || "Кредиты неизвестны"} · {duration(record.duration_ms)}</p>
        {record.mbid === pair.canonical && <small>Основная запись</small>}
        <details className="cr-details"><summary>Источники и издания</summary>
          <p>ISRC: {record.isrcs.join(", ") || "нет"}</p><Source kind="recording" id={record.mbid} />
          <button onClick={() => open({ kind: "recording", mbid: record.mbid })}>Проверить запись</button>
          <ul className="catalog-list">{record.editions.map(e => <li key={e.mbid}>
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
          {decision === "duplicate" ? "Дубликаты" : decision === "disputed" ? "Отложить" : label(decision)}
        </button>)}</div>
    </>}
  </Resource>;
}

export function Requests({ artist, revision, action }: Options & { artist?: number }) {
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

export function History({ revision }: Options) {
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
        <strong>{scopes[e.scope] || e.scope} · {state(e.value) === "—" ? "снято решение" : state(e.value)}</strong>
        <p className="cr-muted">{new Date(e.at).toLocaleString("ru")} · администратор #{e.actor}</p>
        {e.comment && <p>{e.comment}</p>}
        <details className="cr-details"><summary>Подробности</summary>
          <code>{e.target}{e.context && ` · ${e.context}`}</code>
          <p>{state(e.previous)} → {state(e.value)}</p>
        </details>
      </li>)}</ul>
      <Pager offset={offset} next={data.next} setOffset={setOffset} />
    </>}</Resource>
  </>;
}
