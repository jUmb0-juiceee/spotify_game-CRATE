import { ReactNode, useEffect, useRef, useState } from "react";
import { catalogApi, Checkpoint, DateParts, Decision, Progress, ReviewFilter, Version } from "../catalogApi";

export type Screen =
  | { kind: "overview" | "artists" | "duplicates" | "history" }
  | { kind: "artist" | "requests"; artist?: number }
  | { kind: "release"; artist: number; group: string; edition?: string; offset?: number; filter?: ReviewFilter }
  | { kind: "recording"; mbid: string; artist?: number }
  | { kind: "recordings"; artist?: number; filter?: string }
  | { kind: "pair"; id: number };

export type Open = (screen: Screen) => void;
export type Payload = { path: string; body: unknown; label: string };
export type Action = (path: string, body: unknown, label: string) => void;
export type Options = { open: Open; action: Action; revision: number };
export type WorkspaceOptions = Options & { savePlace: (state: Checkpoint) => void; invalidate: () => void };
export type Selection = { mbid: string; version: Version };

const names: Record<string, string> = {
  accepted: "Допущена автоматически", review: "На проверку", excluded: "Исключена импортёром",
  approved: "Утверждено", rejected: "Отклонено", disputed: "Требуется проверка", undo: "Снять решение",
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
export const label = (key?: string | null) => key ? names[key] ?? key : "Не проверено";
const mb = (kind: string, id: string) => `https://musicbrainz.org/${kind}/${id}`;
const dateText = (date: DateParts) => [date.year, date.month, date.day].filter(x => x != null).map((x, i) => String(x).padStart(i ? 2 : 4, "0")).join("-");
export const dates = (values: DateParts[]) => [...new Set(values.map(dateText).filter(Boolean))].sort().join(", ") || "Дата неизвестна";
export const year = (values: DateParts[]) => values.map(date => date.year).filter((value): value is number => value != null)
  .sort((a, b) => a - b)[0];
export const duration = (ms: number | null) => ms == null ? "Длительность неизвестна" : `${Math.floor(ms / 60000)}:${String(Math.floor(ms / 1000) % 60).padStart(2, "0")}`;

export function useResource<T>(path: string, revision: number): { data?: T; error?: string } {
  const [result, setResult] = useState<{ path: string; data?: T; error?: string }>();
  const loaded = useRef<{ path: string; revision: number }>(undefined);
  useEffect(() => {
    if (loaded.current?.path === path && loaded.current.revision === revision) return;
    let active = true;
    catalogApi<T>(path).then(data => {
      if (active) { loaded.current = { path, revision }; setResult({ path, data }); }
    },
      error => { if (active) setResult({ path, error: error.message }); });
    return () => { active = false; };
  }, [path, revision]);
  return result?.path === path ? result : {};
}

export function Segments<T extends string>({ name, options, value, change }: {
  name: string; options: ReadonlyArray<readonly [T, string]>; value: T; change: (value: T) => void;
}) {
  return <div className="cr-segments" role="group" aria-label={name}>
    {options.map(([key, title]) => <button key={key} type="button" aria-pressed={key === value}
      onClick={() => change(key)}>{title}</button>)}
  </div>;
}

export function Sheet({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    titleRef.current?.focus();
    return () => { if (typeof dialog.close === "function") dialog.close(); else dialog.removeAttribute("open"); };
  }, []);
  return <dialog ref={ref} className="cr-sheet" aria-label={title} onCancel={event => { event.preventDefault(); close(); }}
    onClick={event => { if (event.target === event.currentTarget) close(); }}>
    <div className="cr-sheet-inner">
      <div className="cr-title-row"><h2 ref={titleRef} tabIndex={-1}>{title}</h2><button type="button"
        className="cr-icon" aria-label="Закрыть" onClick={close}>×</button></div>
      {children}
    </div>
  </dialog>;
}

export function Meter({ done, total, noun = "позиций" }: { done: number; total: number; noun?: string }) {
  return <div className="cr-meter"><progress value={done} max={total || 1} aria-label={`Проверено ${noun}`} />
    <span>{done} / {total} {noun}</span></div>;
}

export function Resource<T>({ path, revision, children }: { path: string; revision: number; children: (value: T) => ReactNode }) {
  const { data, error } = useResource<T>(path, revision);
  if (error) return <p role="alert">{error}</p>;
  if (data === undefined) return <p role="status">Загрузка…</p>;
  return children(data);
}

export function Pager({ offset, next, setOffset }: { offset: number; next: number | null; setOffset: (offset: number) => void }) {
  return <div className="catalog-controls">
    {offset > 0 && <button onClick={() => setOffset(Math.max(0, offset - 30))}>Предыдущая страница</button>}
    {next !== null && <button onClick={() => setOffset(next)}>Следующая страница</button>}
  </div>;
}

export function Source({ kind, id }: { kind: string; id: string }) {
  return <a className="catalog-id" href={mb(kind, id)} target="_blank" rel="noreferrer">MusicBrainz · {id}</a>;
}

export function Decisions({ onChoose, version, current, options = ["approved", "rejected", "disputed", "undo"] }: {
  current?: string | null; version: Version; onChoose: (decision: Decision) => void; options?: Decision[];
}) {
  return <div className="catalog-controls">
    {options.map(decision => <button key={decision} disabled={decision === "undo" && (version === null || !current)}
      onClick={() => onChoose(decision)}>{decision === "approved" ? "Утвердить" : decision === "rejected" ? "Отклонить" : decision === "disputed" ? "Отметить спорным" : label(decision)}</button>)}
  </div>;
}

export function ProgressButtons({ current, update }: { current: string | null; update: (decision: Progress) => void }) {
  return <div className="catalog-controls">
    {(["in_review", "needs_correction", "verified", "undo"] as const).map(value =>
      <button key={value} disabled={current === value || (!current && value === "undo")} onClick={() => update(value)}>
        {value === "verified" ? "Завершить проверку" : label(value)}
      </button>)}
  </div>;
}
