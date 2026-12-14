import { useEffect, useRef, useState } from "react";
import { catalogApi, CatalogError, Decision, Edition, Page, PositionProgress, ReviewFilter, Track, Tracklist, Version } from "../catalogApi";
import { dates, duration, label, Meter, Pager, ProgressButtons, Resource, Screen, Segments, Sheet, Source, useResource, WorkspaceOptions, year } from "./shared";

type Props = WorkspaceOptions & { screen: Extract<Screen, { kind: "release" }> };
type Choice = Pick<Track, "mbid" | "version" | "approval_blocker">;
type Update = { placement: string | null; version: Version; progress: PositionProgress };
const filters = [["all","Все"],["pending","Непроверенные"],["disputed","Спорные"]] as const;
const quick = [["approved","✓","Утвердить"],["disputed","?","Требуется проверка"],["rejected","×","Отклонить"]] as const;

export function ReleaseWorkspace({ screen, action, open, revision, savePlace, invalidate }: Props) {
  const { artist, group } = screen;
  const [editionId, setEditionId] = useState(screen.edition);
  const [offset, setOffset] = useState(screen.offset ?? 0);
  const [filter, setFilter] = useState<ReviewFilter>(screen.filter ?? "all");
  const [editionOffset, setEditionOffset] = useState(0);
  const [sheet, setSheet] = useState<"editions" | "release">();
  const [details, setDetails] = useState<Track>();
  const [selection, setSelection] = useState<Record<string, Choice>>();
  const [patches, setPatches] = useState<Record<string, Update>>({});
  const [progress, setProgress] = useState<PositionProgress>();
  const [notice, setNotice] = useState<{ text: string; error?: boolean; undo?: Choice }>();
  const [busy, setBusy] = useState<string>();
  const [reload, setReload] = useState(0);
  const busyRef = useRef(false);
  const scrollTitle = useRef<HTMLHeadingElement>(null);
  const base = editionId ? `/editions/${editionId}` : `/groups/${group}/tracklist`;
  const { data, error } = useResource<Tracklist>(
    `${base}?artist_id=${artist}&offset=${offset}&status=${filter}`, revision + reload,
  );
  const edition = data?.edition;
  const editionMbid = edition?.mbid;
  useEffect(() => {
    if (editionMbid) savePlace({ artist_id: artist, group, edition: editionMbid, offset, filter });
  }, [editionMbid, artist, group, offset, filter, savePlace]);
  useEffect(() => {
    setPatches({}); setProgress(undefined); setSelection(undefined);
  }, [revision, editionId, reload]);

  function page(value: number) {
    setOffset(value);
    scrollTitle.current?.scrollIntoView?.({ block: "start" });
  }
  function changeFilter(value: ReviewFilter) {
    setFilter(value); setOffset(0); setSelection(undefined);
  }
  function chooseEdition(id: string) {
    setEditionId(id); setSheet(undefined); setOffset(0); setNotice(undefined);
    setSelection(undefined); setDetails(undefined); setPatches({}); setProgress(undefined);
  }
  function select(track: Choice) {
    setSelection(previous => {
      if (!previous) return previous;
      const next = { ...previous };
      if (next[track.mbid]) delete next[track.mbid];
      else if (Object.keys(next).length < 300) next[track.mbid] = track;
      return next;
    });
  }
  async function save(track: Choice, decision: Decision | "restore") {
    if (busyRef.current || !edition) return;
    busyRef.current = true;
    setBusy(track.mbid);
    setNotice(undefined);
    try {
      const result = await catalogApi<Update>(`/editions/${edition.mbid}/positions/${track.mbid}/decision`, {
        artist_id: artist, decision, version: track.version,
      });
      setPatches(previous => ({ ...previous, [track.mbid]: result }));
      setProgress(result.progress);
      setNotice({
        text: decision === "restore" ? "Предыдущее решение восстановлено."
          : decision === "undo" ? "Решение снято." : `Позиция · ${label(result.placement)}.`,
        undo: decision !== "restore" && decision !== "undo" ? { ...track, version: result.version } : undefined,
      });
      invalidate();
    } catch (reason) {
      setNotice({ text: (reason as Error).message, error: true });
      if (reason instanceof CatalogError && reason.status === 409) {
        setReload(value => value + 1);
        invalidate();
      }
    } finally { busyRef.current = false; setBusy(undefined); }
  }

  function bulk(decision: Decision, choices = Object.values(selection ?? {})) {
    if (!edition || !choices.length) return;
    action("/editions/decisions", {
      decision, items: choices.map(({ mbid, version }) => ({ mbid, version })), confirmed_count: choices.length,
      edition: edition.mbid, artist_id: artist,
    }, `${label(decision)} · ${choices.length} поз. · «${edition.title}»`);
  }
  async function prepareBulk() {
    if (!edition || busyRef.current) return;
    busyRef.current = true;
    setBusy("bulk");
    try {
      const result = await catalogApi<{ items: Choice[] }>(`/editions/${edition.mbid}/bulk-preview?artist_id=${artist}`);
      if (result.items.length) bulk("approved", result.items);
      else setNotice({ text: "Подходящих непроверенных позиций нет." });
    } catch (reason) { setNotice({ text: (reason as Error).message, error: true }); }
    finally { busyRef.current = false; setBusy(undefined); }
  }
  async function prepareAdmission() {
    if (!edition || busyRef.current) return;
    busyRef.current = true;
    setBusy("admission");
    try {
      const { items } = await catalogApi<{ items: Pick<Choice, "mbid" | "version">[] }>(
        `/editions/${edition.mbid}/admission-preview?artist_id=${artist}`,
      );
      if (!items.length) setNotice({ text: "Нет сверенных записей для первого допуска без замечаний и нерешённых дубликатов." });
      else action(`/editions/${edition.mbid}/admissions`, { artist_id: artist, items, confirmed_count: items.length },
        `Глобальный допуск · ${items.length} зап. из «${edition.title}»`);
    } catch (reason) { setNotice({ text: (reason as Error).message, error: true }); }
    finally { busyRef.current = false; setBusy(undefined); }
  }
  const visible = data?.items.map(track => ({ ...track, ...patches[track.mbid] })) ?? [];
  const pendingCount = progress ?? data?.progress;
  const selectionSize = Object.keys(selection ?? {}).length;
  const hasBlockedSelection = Object.values(selection ?? {}).some(track => track.approval_blocker);
  const selectedDetails = details && { ...details, ...patches[details.mbid] };
  if (error) return <p role="alert">{error} <button onClick={() => setReload(value => value + 1)}>Повторить</button></p>;
  if (!data || !edition || !pendingCount) return <p className="cr-loading" role="status">Загружаем трек-лист…</p>;

  return <>
    <div className="cr-title-row"><h1>{edition.group_title}</h1>
      <button className="cr-icon" aria-label="Сведения об издании и статус проверки" disabled={!!busy}
        onClick={() => setSheet("release")}>⋯</button>
    </div>
    {edition.edition_count > 1
      ? <button className="cr-edition" disabled={!!busy} onClick={() => { setEditionOffset(0); setSheet("editions"); }}>
        Издание · {year(edition.dates) ?? "без даты"} · {edition.title}<span aria-hidden>⌄</span>
      </button>
      : <p className="cr-muted">{[year(edition.dates),label(edition.category)].filter(Boolean).join(" · ")}</p>}
    <div className="cr-progress-block">
      <Meter done={pendingCount.done} total={pendingCount.total} />
      <small>Без решения: {pendingCount.pending} · спорных: {pendingCount.disputed}
        {edition.review_status === "verified" && pendingCount.done === pendingCount.total ? " · Издание проверено" : ""}</small>
    </div>
    <div className="cr-track-toolbar">
      <Segments name="Фильтр позиций" options={filters} value={filter} change={value => { if (!busy) changeFilter(value); }} />
      <button className="cr-text" aria-pressed={!!selection} disabled={!!busy}
        onClick={() => setSelection(selection ? undefined : {})}>{selection ? "Готово" : "Выбрать"}</button>
    </div>
    <h2 className="cr-track-title" ref={scrollTitle}>Трек-лист</h2>
    {!edition.complete && <small className="cr-muted">Показаны только сохранённые позиции.</small>}
    {visible.length === 0 && <p>Позиции по этому фильтру не найдены.</p>}
    <ul className="cr-list cr-tracks">{visible.map(track => <li key={track.mbid} className="cr-track-row">
      {selection && <input className="cr-check" type="checkbox" checked={!!selection[track.mbid]}
        aria-label={`Выбрать ${track.title}`} onChange={() => select(track)} />}
      <span className="cr-track-number" aria-label={`Диск ${track.disc}, трек ${track.number}`}>
        {track.disc > 1 ? `${track.disc}.` : ""}{track.number ?? track.position}
      </span>
      <button className="cr-track-info" onClick={() => setDetails(track)}>
        <strong>{track.title}</strong>
        <small>{track.duration_ms !== null ? `${duration(track.duration_ms)} · ` : ""}
          <span className={`cr-status ${track.placement ?? ""}`}>{label(track.placement)}</span></small>
        {track.approval_blocker && <small className="cr-status disputed">Нужно уточнить</small>}
      </button>
      {!selection && <div className="cr-quick">{quick.map(([decision, symbol, title]) =>
        <button key={decision} className={`cr-icon cr-quick-action ${decision}`}
          aria-label={`${title} · ${track.title}`} title={decision === "approved" && track.approval_blocker || title}
          aria-pressed={track.placement === decision}
          disabled={!!busy || (decision === "approved" && !!track.approval_blocker)}
          onClick={() => void save(track, decision)}>{busy === track.mbid && track.placement === decision ? "…" : symbol}</button>)}
      </div>}
    </li>)}</ul>
    {filter === "pending" && Object.keys(patches).length > 0
      ? <button className="cr-text" onClick={() => { setOffset(0); setReload(value => value + 1); page(0); }}>К следующим непроверенным</button>
      : <Pager offset={offset} next={data.next} setOffset={page} />}
    {selection && <div className="cr-bottom cr-selection">
      <div className="cr-title-row"><strong>Выбрано {selectionSize}</strong>
        <button className="cr-text" onClick={() => setSelection({})}>Снять</button></div>
      <div className="cr-inline-actions">
        <button onClick={() => setSelection(previous => {
          const next = { ...previous };
          for (const track of visible) if (!track.approval_blocker && Object.keys(next).length < 300) next[track.mbid] = track;
          return next;
        })}>Подходящие на странице</button>
        <button disabled={!!busy} onClick={() => void prepareBulk()}>Подходящие в издании</button>
      </div>
      <div className="cr-inline-actions">{quick.map(([decision,symbol,title]) =>
        <button key={decision} disabled={selectionSize === 0 || (decision === "approved" && hasBlockedSelection)}
          className={`cr-status ${decision}`} aria-label={`${title} выбранные позиции`}
          onClick={() => bulk(decision)}>{symbol} {title}</button>)}</div>
      {hasBlockedSelection && <small>Некоторые позиции требуют уточнения. Откройте их подробности.</small>}
      <small>Только это издание и текущий исполнитель</small>
    </div>}
    {notice && <div className={`cr-notice ${selection ? "above-selection" : ""}`} role={notice.error ? "alert" : "status"}>
      <span>{notice.text}</span>
      {notice.undo && <button className="cr-text" disabled={!!busy} onClick={() => void save(notice.undo!, "restore")}>Отменить</button>}
      <button className="cr-icon" aria-label="Закрыть уведомление" onClick={() => setNotice(undefined)}>×</button>
    </div>}
    {sheet === "editions" && <Sheet title="Выбор издания" close={() => setSheet(undefined)}>
      <Resource<Page<Edition>> path={`/groups/${group}/editions?offset=${editionOffset}`} revision={revision}>{items => <>
        <ul className="cr-list">{items.items.map(item => <li key={item.mbid}>
          <button className="cr-row" aria-current={item.mbid === edition.mbid ? "true" : undefined}
            onClick={() => chooseEdition(item.mbid)}><span className="cr-row-main">
              <strong>{item.title}</strong><small>{dates(item.dates)}{item.status ? ` · ${item.status}` : ""}</small>
            </span>{item.mbid === edition.mbid && <span aria-label="Выбрано">✓</span>}</button>
        </li>)}</ul>
        <Pager offset={editionOffset} next={items.next} setOffset={setEditionOffset} />
      </>}</Resource>
    </Sheet>}
    {sheet === "release" && <Sheet title="Об издании" close={() => setSheet(undefined)}>
      <p>{edition.title} · {dates(edition.dates)}</p>
      {edition.credit && <p>{edition.credit}</p>}
      <Source kind="release" id={edition.mbid} />
      <ProgressButtons current={edition.review_status} update={decision => {
        setSheet(undefined);
        action(`/editions/${edition.mbid}/progress?artist_id=${artist}`,
          { decision, version: edition.version }, "Изменить статус издания");
      }} />
      <div className="cr-inline-actions">
        <button disabled={!!busy} onClick={() => { setSheet(undefined); void prepareBulk(); }}>Утвердить подходящие позиции</button>
        <button disabled={!!busy} onClick={() => { setSheet(undefined); void prepareAdmission(); }}>Допустить сверенные записи</button>
      </div>
    </Sheet>}
    {selectedDetails && <Sheet title={selectedDetails.title} close={() => setDetails(undefined)}>
      <p>{selectedDetails.credit || "Кредиты неизвестны"} · {duration(selectedDetails.duration_ms)}</p>
      <p>Позиция · {label(selectedDetails.placement)}</p>
      {selectedDetails.approval_blocker && <p>{selectedDetails.approval_blocker}.</p>}
      <details className="cr-details"><summary>Решение импортёра и ссылки</summary>
        <p>{selectedDetails.automatic ? label(selectedDetails.automatic) : "Вне первоначального отбора"}</p>
        {selectedDetails.reasons.length > 0 && <p>{selectedDetails.reasons.map(label).join(" · ")}</p>}
        {selectedDetails.recording_mbid && <Source kind="recording" id={selectedDetails.recording_mbid} />}
      </details>
      <div className="cr-inline-actions">
        {selectedDetails.placement && <button disabled={!!busy} onClick={() => { setDetails(undefined); void save(selectedDetails, "undo"); }}>Снять решение</button>}
        {selectedDetails.candidate_mbid && <button onClick={() => {
          setDetails(undefined); open({ kind: "recording", mbid: selectedDetails.candidate_mbid!, artist });
        }}>Подробности записи</button>}
      </div>
    </Sheet>}
  </>;
}
