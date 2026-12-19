import { FormEvent, useState } from "react";
import type { Open } from "./catalog/shared";

export async function catalogAction<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(`/api/admin${path}`, { method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await response.json();
  if (!response.ok) throw new WorkspaceError(data.detail);
  return data;
}

export type Block = { id: string; reason: string; pair?: number };
export class WorkspaceError extends Error {
  blocker?: Block;
  constructor(detail: string | Block | unknown) {
    super(typeof detail === "string" ? detail : detail && typeof detail === "object" && "reason" in detail
      ? String(detail.reason) : "Не удалось выполнить действие. Проверьте введённые данные.");
    if (detail && typeof detail === "object" && "id" in detail && "reason" in detail) this.blocker = detail as Block;
  }
}

export type Edition = { id: string; group: string; title: string; year: number | null; status: string | null; sources?: string[] };
export function CatalogTools({ artist, editions, group, changed, open }: {
  artist: number; editions?: Edition[]; group?: string; changed(): void; open: Open;
}) {
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [scope, setScope] = useState<"artist" | "track_artist">("artist");
  const [offset, setOffset] = useState<number | null>(0);
  const [recheck, setRecheck] = useState(false);
  const [edition, setEdition] = useState(editions?.[0]?.id ?? "");
  const [manualEdition, setManualEdition] = useState(editions?.[0]?.id ?? "");

  async function submit<T>(path: string, payload: object, ok: (data: T) => string) {
    if (busy) return;
    setBusy(true); setStatus("");
    try { const data = await catalogAction<T>(`/ingest${path}`, { artist, ...payload }); changed(); setStatus(ok(data)); }
    catch (error) { setStatus((error as Error).message); }
    finally { setBusy(false); }
  }

  function fetchRelease(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void submit<{ changed: number; tracks: number }>("/musicbrainz", {
      release: form.get("release") || edition, recording: form.get("recording") || null,
    }, data => data.changed ? `Получено позиций: ${data.tracks}. Они доступны для проверки.` : "Эти данные уже загружены.");
  }

  function manual(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const inputs = new FormData(event.currentTarget);
    void submit<{ changed: number }>("/manual", {
      source: inputs.get("source"), confirmed: true, edition: manualEdition || null,
      title: inputs.get("title") || editions?.find(item => item.id === manualEdition)?.title,
      kind: inputs.get("kind") || "album", year: inputs.get("year") ? Number(inputs.get("year")) : null,
      track: inputs.get("track") || null, recording: inputs.get("recording") || null,
      disc: Number(inputs.get("disc") || 1), position: Number(inputs.get("position") || 1),
      duration: inputs.get("seconds") ? Math.round(Number(inputs.get("seconds")) * 1000) : null,
      isrc: inputs.get("isrc") || null,
    }, data => data.changed ? "Метаданные сохранены для проверки." : "Эти данные уже сохранены.");
  }

  return <details className="player-tools">
    <summary>Расширенные настройки</summary>
    <div className="player-tool-links">
      <button onClick={() => open({ kind: "duplicates" })}>Дубликаты</button>
      <button onClick={() => open({ kind: "history" })}>История</button>
      <button onClick={() => open({ kind: "overview" })}>Панель проверки</button>
    </div>
    {group && !!editions?.length && <details><summary>Альтернативные издания и источники</summary>
      <ul>{editions.map(item => <li key={item.id}>
        <button onClick={() => open({ kind: "release", artist, group: item.group, edition: item.id })}>{item.title}</button>
        {item.year && ` · ${item.year}`}
        {item.sources?.map((source, index) => <a key={source} href={source} target="_blank" rel="noreferrer">
          {" · "}Источник {index + 1}
        </a>)}
      </li>)}</ul>
    </details>}
    {!group && <details><summary>Обновить дискографию</summary>
      <div className="player-tool-links"><select aria-label="Какие релизы обновлять" value={scope}
        onChange={event => { setScope(event.currentTarget.value as typeof scope); setOffset(0); }}>
        <option value="artist">Собственные и совместные</option><option value="track_artist">Гостевое участие</option>
      </select>
      <label><input type="checkbox" checked={recheck}
        onChange={event => { setRecheck(event.currentTarget.checked); setOffset(0); }} /> Сверить известные издания</label>
      <button disabled={busy} onClick={() => {
        void submit<{ changed: number; next: number | null }>("/refresh", { scope, offset: offset ?? 0, recheck }, data => {
          setOffset(data.next); return `Добавлено изданий: ${data.changed}. ${data.next === null ? "Последняя страница." : "Есть следующая страница."}`;
        });
      }}>{offset ? "Следующая страница" : "Проверить обновления"}</button></div>
    </details>}
    <details><summary>Добавить из MusicBrainz</summary>
      <form className="player-tool-form" onSubmit={fetchRelease}>
        {!!editions?.length && <label>Издание <select value={edition} onChange={event => setEdition(event.currentTarget.value)}>
          {editions.map(item => <option key={item.id} value={item.id}>{[item.title,item.year].filter(Boolean).join(" · ")}</option>)}
        </select></label>}
        <label>Релиз MusicBrainz <input name="release" placeholder="Ссылка или MBID" required={!edition} /></label>
        <label>Запись MusicBrainz <input name="recording" placeholder="Ссылка или MBID для одного трека" /></label>
        <button disabled={busy}>Загрузить для проверки</button>
      </form>
    </details>
    <details><summary>Добавить вручную</summary>
      <form className="player-tool-form" onSubmit={manual}>
        {!!editions?.length && <label>Издание <select value={manualEdition} onChange={event => setManualEdition(event.currentTarget.value)}>
          {editions.map(item => <option key={item.id} value={item.id}>{[item.title,item.year].filter(Boolean).join(" · ")}</option>)}
        </select></label>}
        {!manualEdition && <>
          <label>Название релиза <input name="title" required maxLength={300} /></label>
          <label>Тип <select name="kind"><option value="album">Альбом</option><option value="ep">EP</option>
            <option value="single">Сингл</option><option value="other">Другой релиз</option></select></label>
          <label>Год <input name="year" type="number" min={1850} max={2100} /></label>
        </>}
        <label>Название трека <input name="track" required={Boolean(manualEdition)} maxLength={300} /></label>
        <label>MBID существующей записи <input name="recording" /></label>
        <label>Диск <input name="disc" type="number" min={1} max={100} defaultValue={1} /></label>
        <label>Номер трека <input name="position" type="number" min={1} max={1000} defaultValue={1} /></label>
        <label>Длительность, сек. <input name="seconds" type="number" min={1} max={86400} step="any" /></label>
        <label>ISRC <input name="isrc" pattern="[A-Z]{2}[A-Z0-9]{3}[0-9]{7}" /></label>
        <label>Ссылка на источник <input name="source" type="url" required /></label>
        <label className="player-check"><input type="checkbox" required /> Подтверждаю метаданные по источнику</label>
        <button disabled={busy}>Сохранить для проверки</button>
      </form>
    </details>
    {group && editions?.length ? <details><summary>Разрешить совпадение групп релизов</summary>
      <form className="player-tool-form" onSubmit={event => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        const source = form.get("member") || group;
        const root = form.get("root") || source;
        void submit("/group-link", { member: source, representative: root, proof: form.get("proof") }, () => "Связь групп сохранена.");
      }}>
        <label>Группа, которую меняем <input name="member" placeholder="MBID группы или текущая" /></label>
        <label>Основная группа <input name="root" placeholder="MBID группы или оставить раздельно" /></label>
        <label>Основание <input name="proof" required minLength={5} /></label>
        <button disabled={busy}>Сохранить решение</button>
      </form>
    </details> : null}
    {(status || busy) && <p role="status">{busy ? "Загрузка…" : status}</p>}
  </details>;
}
