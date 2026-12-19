import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { telegram } from "./telegram";
import "./playerCatalog.css";

type Artist = { id: number; name: string };
type ReleaseKind = "album" | "ep" | "single" | "other";
type ReleaseCard = { id: string; title: string; year: number | null; kind: ReleaseKind };
type Discography = { artist: Artist; releases: ReleaseCard[] };
type Release = Omit<ReleaseCard, "id"> & { artist: string; tracks: { title: string; duration_ms: number | null }[] };
const releaseTypes: Record<ReleaseKind, string> = { album: "Альбом", ep: "EP", single: "Сингл", other: "Другой релиз" };
const categories = [["album", "Альбомы"], ["ep", "EP"], ["single", "Синглы"]] as const;
type Category = typeof categories[number][0];

function useCatalog<T>(path: string) {
  const [state, setState] = useState<{ path: string; data?: T; error?: boolean }>();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const request = new AbortController();
    fetch(`/api/catalog${path}`, { credentials: "same-origin", signal: request.signal })
      .then(response => { if (!response.ok) throw new Error(); return response.json(); })
      .then(data => { if (!request.signal.aborted) setState({ path, data }); })
      .catch(() => { if (!request.signal.aborted) setState({ path, error: true }); });
    return () => request.abort();
  }, [path, attempt]);
  return {
    ...(state?.path === path ? state : {}),
    retry: () => { setState(undefined); setAttempt(value => value + 1); },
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

function ArtistList({ search, setSearch, open }: { search: string; setSearch(value: string): void; open(artist: Artist): void }) {
  const result = useCatalog<Artist[]>("/artists");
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

function ReleaseScreen({ artist, release, back }: { artist: Artist; release: ReleaseCard; back(): void }) {
  const result = useCatalog<Release>(`/releases/${release.id}?artist=${artist.id}`);
  const info = result.data ?? { ...release, artist: artist.name };
  return <>
    <button className="player-back" onClick={back}>← Дискография</button>
    <div className="player-hero"><Placeholder /><div>
      <h1>{info.title}</h1>
      <p className="player-muted">{[info.artist, info.year, releaseTypes[info.kind]].filter(Boolean).join(" · ")}</p>
    </div></div>
    {result.data ? <ol className="player-tracks">
      {result.data.tracks.map((track, index) => <li key={index}>
        <span aria-hidden className="player-muted">{index + 1}</span><span>{track.title}</span>
        <span className="player-muted">{duration(track.duration_ms)}</span>
      </li>)}
    </ol> : <LoadState {...result} />}
  </>;
}

export function PlayerCatalog() {
  const [search, setSearch] = useState("");
  const [artist, setArtist] = useState<Artist>();
  const [release, setRelease] = useState<ReleaseCard>();
  const [category, setCategory] = useState<Category>();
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
    if (!button || !artist) return;
    const onBack = () => {
      if (release) { returnTo.current = scroll.current; setRelease(undefined); }
      else { returnTo.current = 0; setArtist(undefined); }
    };
    button.show(); button.onClick(onBack);
    return () => { button.offClick(onBack); button.hide(); };
  }, [artist, release]);

  if (!artist) return <ArtistList search={search} setSearch={setSearch} open={value => {
    setCategory(undefined); setArtist(value);
  }} />;
  return <>
    <div hidden={Boolean(release)}>
      <button className="player-back" onClick={back}>← Каталог</button>
      <div className="player-hero player-hero-artist"><Placeholder round /><h1>{artist.name}</h1></div>
      <DiscographyView artist={artist} category={category} setCategory={setCategory} open={value => {
        scroll.current = window.scrollY; setRelease(value);
      }} />
    </div>
    {release && <ReleaseScreen artist={artist} release={release} back={back} />}
  </>;
}

function DiscographyView({ artist, category, setCategory, open }: {
  artist: Artist; category?: Category; setCategory(value: Category): void; open(release: ReleaseCard): void;
}) {
  const result = useCatalog<Discography>(`/discography?artist=${artist.id}`);
  const releases = result.data?.releases ?? [];
  const section = (release: ReleaseCard) => release.kind === "other" ? "album" : release.kind;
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
