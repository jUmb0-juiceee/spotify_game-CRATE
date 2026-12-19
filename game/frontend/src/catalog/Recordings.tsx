import { useEffect, useState } from "react";
import { Decision, Page, Recording, Version, Change } from "../catalogApi";
import { Options, Selection, label, dates, duration, Resource, Pager, Source, Decisions, Segments, Sheet } from "./shared";
import type { DateParts } from "../catalogApi";

export function RecordingList({ artist, initial, open, action, revision }: Options & { artist?: number; initial?: string }) {
  const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState(initial ?? "all");
  const [selecting, setSelecting] = useState(false);
  const [more, setMore] = useState(false);
  const [selected, setSelected] = useState<Record<string, Selection>>({});
  useEffect(() => { setSelected({}); }, [revision]);
  const selection = Object.values(selected);
  function filter(value: string) { setStatus(value); setOffset(0); setSelected({}); }
  return <>
    <h1>Проверка записей</h1>
    <div className="cr-track-toolbar">
      <Segments name="Очередь записей" options={[["all","Все"],["pending","Непроверенные"],["review","Спорные"]]}
        value={status} change={filter} />
      <button className="cr-icon" aria-label="Другие фильтры" onClick={() => setMore(true)}>⋯</button>
    </div>
    <div className="cr-inline-actions">
      {status === "excluded" && <small>Исключённые</small>}{status === "flagged" && <small>Отмечены как дубликаты</small>}
      <button className="cr-text" aria-pressed={selecting} onClick={() => { setSelecting(!selecting); setSelected({}); }}>
        {selecting ? "Готово" : "Выбрать"}
      </button>
    </div>
    {more && <Sheet title="Другие фильтры" close={() => setMore(false)}><div className="cr-inline-actions">
      <button onClick={() => { filter("excluded"); setMore(false); }}>Исключённые</button>
      <button onClick={() => { filter("flagged"); setMore(false); }}>Ручные отметки дубликатов</button>
    </div></Sheet>}
    <Resource<Page<Recording>> path={`/recordings?status=${status}&offset=${offset}${artist === undefined ? "" : `&artist_id=${artist}`}`} revision={revision}>{data => <>
      {data.items.length === 0 && <p>Записи по этому фильтру не найдены.</p>}
      <ul className="cr-list cr-tracks">{data.items.map(record => <li className="cr-track-row" key={record.mbid}>
        {selecting && <input className="cr-check" type="checkbox" aria-label={`Выбрать ${record.title}`} checked={Boolean(selected[record.mbid])} onChange={event => {
          const checked = event.target.checked;
          setSelected(prev => {
            const next = { ...prev };
            if (checked && Object.keys(next).length < 300) next[record.mbid] = { mbid: record.mbid, version: record.version };
            else delete next[record.mbid];
            return next;
          });
        }} />}
        <button className="cr-track-info" onClick={() => open({ kind: "recording", mbid: record.mbid, artist })}>
          <strong>{record.title}</strong><small>{record.credit} · {label(record.admission ?? record.automatic)}</small>
        </button>
        <span className="cr-chevron" aria-hidden>›</span>
      </li>)}</ul>
      <Pager offset={offset} next={data.next} setOffset={setOffset} />
      {selecting && <div className="cr-bottom cr-selection">
        <div className="cr-title-row"><strong>Выбрано {selection.length}</strong><button className="cr-text" onClick={() => setSelected({})}>Снять</button></div>
        <button className="cr-text" onClick={() => setSelected(previous => {
          const next = { ...previous };
          for (const record of data.items) if (Object.keys(next).length < 300) next[record.mbid] = { mbid: record.mbid, version: record.version };
          return next;
        })}>Все на странице</button>
        {selection.length > 0 && <Decisions version={1} current="selected" onChoose={decision => action("/recordings/decisions",
          { decision, items: selection, confirmed_count: selection.length },
          `${label(decision)} · ${selection.length} записей · глобальный допуск`)} />}
        <small>Решение о допуске всей записи</small>
      </div>}
    </>}</Resource>
  </>;
}

type RecordingDetailData = Page<{
  mbid: string; title: string; group_mbid: string; dates: DateParts[]; disc: number;
  number: string; artist_id: number | null; published: boolean;
}> & { recording: Recording; artists: { artist_id: number; name: string; decision: string | null; version: Version }[] };

export function RecordingDetail({ mbid, artist, open, action, revision }: Options & { mbid: string; artist?: number }) {
  const [offset, setOffset] = useState(0);
  const [history, setHistory] = useState(false);
  return <Resource<RecordingDetailData> path={`/recordings/${mbid}?artist_id=${artist ?? 0}&offset=${offset}`} revision={revision}>
    {({ recording: r, artists, items, next }) => {
      const choose = (scope: string, version: Version, caption: string, artist_id?: number) => (decision: Decision) =>
        action(`/recordings/${mbid}/decision`, { scope, decision, version, artist_id }, caption);
      return <>
        <h1>{r.title}</h1>
        <p className="cr-muted">{r.credit || "Кредиты неизвестны"} · {duration(r.duration_ms)}</p>
        <details className="cr-details"><summary>Данные источника</summary>
          {r.external_recording !== false && <Source kind="recording" id={mbid} />}
          {r.provenance?.map(entry => <p key={entry.source + entry.imported_at}>
            <a href={entry.source} target="_blank" rel="noreferrer">{entry.kind === "manual" ? "Источник ручного добавления" : "Источник импорта MusicBrainz"}</a>
          </p>)}
          <p>ISRC: {r.isrcs.join(", ") || "не указан"}</p>
          <p>{label(r.automatic)}{r.reasons.length ? ` · ${r.reasons.map(label).join(" · ")}` : ""}</p>
        </details>
        <h2>Допуск записи</h2><p>{r.catalog_status ? {
          admitted: "Допущена", excluded: "Исключена", pending: "Не проверена",
        }[r.catalog_status.status] : label(r.admission)}</p>
        {Boolean(r.playable?.length) && <ul>{r.playable?.map(entry => <li key={entry.artist_id}>
          В каталоге · {entry.artist} · {entry.release_title} · {entry.manual ? "вручную" : "автоматически"}
        </li>)}</ul>}
        {r.admission === "approved" && !r.playable?.length &&
          <p>Ручное утверждение сохранено. Для показа проверьте официальное издание, авторство и дубликаты.</p>}
        {Boolean(r.moderation?.length) && <details className="cr-details">
          <summary>Автоматическая модерация</summary>
          {r.moderation?.map(entry => <div key={entry.artist}>
            <p><strong>{entry.artist}</strong> · {entry.allow_automatic ? "Рекомендован допуск"
              : entry.evidence.metadata_decision === "exclude" ? "Рекомендовано исключение" : "Требуется проверка"}</p>
            <p>{entry.discogs.length ? "Позиции подтверждены Discogs"
              : entry.evidence.discogs_status === "MATCHED" ? "Есть совпадение записи в Discogs, позиция требует проверки"
              : "Нет подтверждённого совпадения Discogs"}</p>
            {entry.evidence.authorship_conflict && <p>Расхождение в авторстве</p>}
            {entry.evidence.risks.length > 0 && <p>{entry.evidence.risks.map(label).join(" · ")}</p>}
            {entry.discogs.length > 0 && <ul>{entry.discogs.map(id => <li key={id}>
              <a href={`https://www.discogs.com/release/${id}`} target="_blank" rel="noreferrer">Издание Discogs {id}</a>
            </li>)}</ul>}
          </div>)}
        </details>}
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
        <details className="cr-details" onToggle={event => setHistory(event.currentTarget.open)}><summary>Комментарии и история</summary>
          {history && <Resource<Page<Change>> path={`/history?target=${mbid}`} revision={revision}>{data => <ul className="cr-list">
            {data.items.map(event => <li key={event.id}><p>{label(String(event.value?.decision ?? ""))} · {new Date(event.at).toLocaleString("ru")}</p>
              {event.comment && <p>{event.comment}</p>}</li>)}
            {!data.items.length && <li>Решений по записи пока нет.</li>}
          </ul>}</Resource>}
        </details>
        <details className="cr-details"><summary>Связанные издания</summary>
        <ul className="catalog-list">{items.map(e => <li key={`${e.mbid}:${e.disc}:${e.number}`}>
          {e.artist_id ? <button className="catalog-link" onClick={() => open({ kind: "release", artist: e.artist_id!, group: e.group_mbid, edition: e.mbid })}>{e.title}</button> : <strong>{e.title}</strong>}
          <p>{dates(e.dates)} · диск {e.disc}, позиция {e.number}</p><Source kind="release" id={e.mbid} />
        </li>)}</ul>
        <Pager offset={offset} next={next} setOffset={setOffset} />
        </details>
      </>;
    }}
  </Resource>;
}
