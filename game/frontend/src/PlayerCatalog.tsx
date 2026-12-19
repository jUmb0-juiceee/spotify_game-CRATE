import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { telegram } from "./telegram";
import { Block, catalogAction, CatalogTools, WorkspaceError } from "./CatalogTools";
import type { Edition } from "./CatalogTools";
import type { Open } from "./catalog/shared";
import "./playerCatalog.css";

type Artist = { id: number; name: string };
type ReleaseKind = "album" | "ep" | "single" | "other";
type ReleaseCard = { id: string; title: string; year: number | null; kind: ReleaseKind; guest?: boolean };
type Discography = { artist: Artist; releases: ReleaseCard[] };
type Track = { title: string; duration_ms: number | null; id?: string; track?: string;
  status?: "admitted" | "excluded" | "pending"; version?: number | null };
type Change = { id: string; version: number };
type Release = Omit<ReleaseCard, "id"> & { artist: string; tracks: Track[]; editions?: Edition[] };
const releaseTypes: Record<ReleaseKind, string> = { album: "Альбом", ep: "EP", single: "Сингл", other: "Другой релиз" };
const categories = [["album", "Альбомы"], ["ep", "EP"], ["single", "Синглы"], ["guest", "Участие в релизах"]] as const;
type Category = typeof categories[number][0];

function useCatalog<T>(path: string, admin: boolean, revision = 0) {
  const endpoint = (admin ? "/api/admin/workspace" : "/api/catalog") + path;
  const [states, setStates] = useState<Record<string, { data?: T; error?: boolean }>>({});
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const request = new AbortController();
    fetch(endpoint, { credentials: "same-origin", signal: request.signal })
      .then(response => { if (!response.ok) throw new Error(); return response.json(); })
      .then(data => { if (!request.signal.aborted) setStates(previous => ({ ...previous, [endpoint]: { data } })); })
      .catch(() => { if (!request.signal.aborted) setStates(previous => ({ ...previous, [endpoint]: { error: true } })); });
    return () => request.abort();
  }, [endpoint, attempt, revision]);
  return {
    ...states[endpoint],
    retry: () => { setStates(previous => ({ ...previous, [endpoint]: {} })); setAttempt(value => value + 1); },
  };
}

function Placeholder({ round = false }: { round?: boolean }) {
  return <div aria-hidden className={round ? "player-art player-art-round" : "player-art"}>
    <span>{round ? "♩" : "◎"}</span>
  </div>;
}

function LoadState({ error, retry }: { error?: boolean; retry(): void }) {
  return error
    ? <p role="status">Не удалось загрузить каталог. <button onClick={retry}>Повторить</button></p>
    : <p className="player-muted" role="status">Загрузка…</p>;
}

function duration(milliseconds: number | null) {
  if (milliseconds === null) return "";
  const seconds = Math.round(milliseconds / 1000);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

function ArtistList({ search, setSearch, open, admin }: {
  search: string; setSearch(value: string): void; open(artist: Artist): void; admin: boolean;
}) {
  const result = useCatalog<Artist[]>("/artists", admin);
  const visible = result.data?.filter(artist => artist.name.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()));
  return <>
    <h1>Каталог</h1>
    <input className="player-search" type="search" maxLength={120} value={search}
      onChange={event => setSearch(event.currentTarget.value)} placeholder="Найти исполнителя" aria-label="Поиск исполнителей" />
    {visible ? <div className="player-artists">
      {visible.map(artist => <button key={artist.id} className="player-artist" onClick={() => open(artist)}>
          <Placeholder round /><strong>{artist.name}</strong>
        </button>)}
      {visible.length === 0 && <p className="player-muted">{search.trim() ? "Исполнители не найдены." : "Каталог пока пуст."}</p>}
    </div> : <LoadState {...result} />}
  </>;
}

function ReleaseScreen({ artist, release, back, admin, open, revision, changed, last, setLast, pendingOnly, setPendingOnly }: {
  artist: Artist; release: ReleaseCard; back(): void; admin: boolean; open: Open;
  revision: number; changed(): void; last: Change[]; setLast(changes: Change[]): void;
  pendingOnly: boolean; setPendingOnly(value: boolean): void;
}) {
  const result = useCatalog<Release>(`/releases/${release.id}?artist=${artist.id}`, admin, revision);
  const info = result.data ?? { ...release, artist: artist.name };
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [blocked, setBlocked] = useState<Block[]>([]);
  const tracks = result.data?.tracks ?? [];
  const admitted = tracks.filter(track => track.status === "admitted").length;
  const pending = tracks.some(track => track.status === "pending");
  const reviewed = tracks.filter(track => track.status !== "pending").length;
  const visible = admin && pendingOnly ? tracks.filter(track => track.status === "pending") : tracks;

  async function moderate(path: string, body: unknown, undo = false) {
    if (busy) return;
    setBusy(true); setMessage(""); setBlocked([]);
    try {
      const data = await catalogAction<{ changes?: Change[]; blocked?: Block[] }>("/workspace" + path, body);
      if (undo || data.changes?.length) setLast(data.changes ?? []);
      setBlocked(data.blocked ?? []);
      setMessage(undo ? "Решение отменено." : data.changes?.length ? `Обновлено: ${data.changes.length}` : "");
      changed();
    } catch (error) {
      if (error instanceof WorkspaceError && error.blocker) setBlocked([error.blocker]);
      else setMessage((error as Error).message);
      changed();
    } finally { setBusy(false); }
  }

  return <>
    <button className="player-back" onClick={back}>← Дискография</button>
    <div className="player-hero"><Placeholder /><div>
      <h1>{info.title}</h1>
      <p className="player-muted">{[info.artist, info.year, releaseTypes[info.kind] ?? releaseTypes.other].filter(Boolean).join(" · ")}</p>
    </div></div>
    {admin && result.data && <div className="player-moderation">
      <div className="player-moderation-progress"><span>Допущено {admitted} из {tracks.length}</span>
        <progress value={reviewed} max={Math.max(tracks.length, 1)} aria-label="Прогресс проверки" /></div>
      <div className="player-filters" aria-label="Фильтр записей">
        <button aria-pressed={!pendingOnly} onClick={() => setPendingOnly(false)}>Все</button>
        <button aria-pressed={pendingOnly} onClick={() => setPendingOnly(true)}>Не проверены</button>
      </div>
      {pending && <button className="player-action" disabled={busy} onClick={() =>
        void moderate(`/releases/${release.id}/admit-pending`, { artist: artist.id })}>Подтвердить оставшиеся</button>}
      {last.length > 0 && <button className="player-back" disabled={busy} onClick={() => void moderate("/undo", { changes: last }, true)}>Отменить последнее</button>}
    </div>}
    {admin && message && <p role="status">{message}</p>}
    {admin && blocked.length > 0 && <div role="status" className="player-conflicts">
      {blocked.map(entry => <p key={entry.id}>
        {tracks.find(track => track.id === entry.id)?.title} · {entry.reason}{" "}
        <button className="player-back" onClick={() => open(entry.pair
          ? { kind: "pair", id: entry.pair } : { kind: "recording", mbid: entry.id, artist: artist.id })}>Разобрать</button>
      </p>)}
    </div>}
    {result.data ? <ol className={admin ? "player-tracks player-tracks-admin" : "player-tracks"}>
      {visible.map((track, index) => <li key={track.id ?? index}>
        <span aria-hidden className="player-muted">{tracks.indexOf(track) + 1}</span><span>{track.title}</span>
        <span className="player-muted">{duration(track.duration_ms)}</span>
        {admin && <div className="player-votes">{([["approved", "admitted", "✓", "Допустить"],
          ["rejected", "excluded", "×", "Исключить"]] as const).map(([decision, status, mark, title]) =>
          <button key={decision} className={`player-vote player-vote-${status}`} disabled={busy}
            aria-pressed={track.status === status} aria-label={`${title} · ${track.title}`}
            onClick={() => { if (track.status !== status) void moderate(`/recordings/${track.id}`, {
              artist: artist.id, track: track.track, decision, version: track.version,
            }); }}>{mark}</button>
        )}</div>}
      </li>)}
    </ol> : <LoadState {...result} />}
    {admin && result.data && <CatalogTools key={release.id} artist={artist.id} group={release.id}
      editions={result.data.editions ?? []} open={open} changed={changed} />}
  </>;
}

export function PlayerCatalog({ admin = false, active = true, open, revision = 0, changed }: {
  admin?: boolean; active?: boolean; open: Open; revision?: number; changed(): void;
}) {
  const [search, setSearch] = useState("");
  const [artist, setArtist] = useState<Artist>();
  const [release, setRelease] = useState<ReleaseCard>();
  const [category, setCategory] = useState<Category>();
  const [last, setLast] = useState<Change[]>([]);
  const [trackFilters, setTrackFilters] = useState<Record<string, boolean>>({});
  const returnTo = useRef(0);
  const scroll = useRef(0);

  function back() {
    if (release) { returnTo.current = scroll.current; setRelease(undefined); }
    else { returnTo.current = 0; setArtist(undefined); }
  }

  useLayoutEffect(() => {
    if (window.scrollY !== returnTo.current) window.scrollTo({ top: returnTo.current, behavior: "instant" });
    returnTo.current = 0;
  }, [artist, release]);

  useEffect(() => {
    const button = telegram()?.BackButton;
    if (!button || !artist || !active) return;
    const onBack = () => {
      if (release) { returnTo.current = scroll.current; setRelease(undefined); }
      else { returnTo.current = 0; setArtist(undefined); }
    };
    button.show(); button.onClick(onBack);
    return () => { button.offClick(onBack); button.hide(); };
  }, [artist, release, active]);

  if (!artist) return <ArtistList admin={admin} search={search} setSearch={setSearch} open={value => {
    setCategory(undefined); setArtist(value);
  }} />;
  return <>
    <div hidden={Boolean(release)}>
      <button className="player-back" onClick={back}>← Каталог</button>
      <div className="player-hero player-hero-artist"><Placeholder round /><h1>{artist.name}</h1></div>
      <DiscographyView artist={artist} admin={admin} revision={revision} category={category} setCategory={setCategory} open={value => {
        scroll.current = window.scrollY; setRelease(value);
      }} />
      {admin && <CatalogTools key={artist.id} artist={artist.id} changed={changed} open={open} />}
    </div>
    {release && <ReleaseScreen key={release.id} artist={artist} release={release} back={back}
      admin={admin} open={open} revision={revision} changed={changed} last={last} setLast={setLast}
      pendingOnly={Boolean(trackFilters[release.id])}
      setPendingOnly={value => setTrackFilters(previous => ({ ...previous, [release.id]: value }))} />}
  </>;
}

function DiscographyView({ artist, category, setCategory, open, admin, revision }: {
  artist: Artist; category?: Category; setCategory(value: Category): void; open(release: ReleaseCard): void;
  admin: boolean; revision: number;
}) {
  const result = useCatalog<Discography>(`/discography?artist=${artist.id}`, admin, revision);
  const releases = result.data?.releases ?? [];
  const section = (release: ReleaseCard) => release.guest ? "guest" :
    release.kind === "ep" || release.kind === "single" ? release.kind : "album";
  const active = category ?? categories.find(([key]) => releases.some(release => section(release) === key))?.[0] ?? "album";
  const visible = releases.filter(release => section(release) === active);
  return <>
    <h2>Дискография</h2>
    <div className="player-filters" aria-label="Тип релиза">{categories.map(([key, title]) =>
      <button key={key} aria-pressed={key === active} onClick={() => setCategory(key)}>{title}</button>
    )}</div>
    {result.data ? <div className="player-releases">{visible.map(release =>
      <button key={release.id} className="player-release" onClick={() => open(release)}>
        <Placeholder /><strong>{release.title}</strong>{release.year && <small>{release.year}</small>}
      </button>
    )}{visible.length === 0 && <p className="player-muted">В этом разделе пока нет релизов.</p>}</div> : <LoadState {...result} />}
  </>;
}
