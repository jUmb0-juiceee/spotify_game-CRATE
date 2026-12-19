import { Activity, FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { telegram } from "./telegram";
import { catalogApi, Checkpoint } from "./catalogApi";
import { Payload, Screen, Sheet } from "./catalog/shared";
import { Overview, Artists, ArtistDetail } from "./catalog/Artists";
import { ReleaseWorkspace } from "./catalog/ReleaseWorkspace";
import { RecordingList, RecordingDetail } from "./catalog/Recordings";
import { Duplicates, PairDetail, Requests, History } from "./catalog/Secondary";
import "./catalog.css";

export function CatalogAdmin({ close, initial = { kind: "overview" } }: { close: () => void; initial?: Screen }) {
  const [stack, setStack] = useState([{ screen: initial, id: 0, scroll: 0 }]);
  const [revision, setRevision] = useState(0);
  const [confirmation, setConfirmation] = useState<Payload>();
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const serial = useRef(0);
  const checkpointQueue = useRef(Promise.resolve());
  const savedPlace = useRef("");
  const dirty = useRef(false);
  const savePlace = useCallback((data: Checkpoint) => {
    const key = JSON.stringify(data);
    if (key === savedPlace.current) return;
    savedPlace.current = key;
    checkpointQueue.current = checkpointQueue.current.then(async () => { await catalogApi("/checkpoint", data); })
      .catch(() => {
        if (savedPlace.current === key) savedPlace.current = "";
        setMessage("Не удалось сохранить место проверки.");
      });
  }, []);
  function applyDeferredChanges() {
    if (!dirty.current) return;
    dirty.current = false;
    setRevision(value => value + 1);
  }
  function open(screen: Screen) {
    setMessage("");
    const id = ++serial.current;
    const scroll = window.scrollY;
    setStack(prev => [...prev.slice(0, -1), { ...prev[prev.length - 1], scroll }, { screen, id, scroll: 0 }]);
    if (screen.kind === "artist" && screen.artist) savePlace({ artist_id: screen.artist });
  }
  function back() {
    if (busy) return;
    if (confirmation) { setConfirmation(undefined); return; }
    const dialog = document.querySelector(".cr-sheet[open]");
    if (dialog) { dialog.dispatchEvent(new Event("cancel", { cancelable: true })); return; }
    if (stack.length === 1) close();
    else { applyDeferredChanges(); setMessage(""); setStack(prev => prev.slice(0, -1)); }
  }
  const active = stack[stack.length - 1];
  useEffect(() => { window.scrollTo(0, active.scroll); }, [active.id, active.scroll]);
  useEffect(() => {
    const button = telegram()?.initData ? telegram()?.BackButton : undefined;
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
      case "release": return <ReleaseWorkspace {...options} screen={screen} savePlace={savePlace}
        invalidate={() => { dirty.current = true; }} />;
      case "recordings": return <RecordingList {...options} artist={screen.artist} initial={screen.filter} />;
      case "recording": return <RecordingDetail {...options} mbid={screen.mbid} artist={screen.artist} />;
      case "duplicates": return <Duplicates {...options} />;
      case "pair": return <PairDetail {...options} id={screen.id} />;
      case "requests": return <Requests {...options} artist={screen.artist} />;
      case "history": return <History {...options} />;
    }
  }
  return <section className="catalog">
    <div className="cr-bar">
      {!telegram()?.initData && <button className="cr-icon" aria-label="Назад" onClick={back}>‹</button>}
      <span>{active.screen.kind === "overview" ? "CRATE" : "Каталог CRATE"}</span>
      <button className="cr-text" onClick={close}>К модерации</button>
      {message && <span role="status">{message}</span>}
    </div>
    {stack.map(entry => <Activity key={entry.id} mode={entry.id === active.id ? "visible" : "hidden"}>
      <div>{render(entry.screen)}</div>
    </Activity>)}
    {confirmation && <Sheet title={confirmation.label} close={() => { if (!busy) setConfirmation(undefined); }}>
      <form className="cr-form" onSubmit={confirm}>
        <label>Комментарий <textarea required={(confirmation.body as { decision?: string }).decision === "comment"}
          maxLength={2000} value={comment} onChange={event => setComment(event.target.value)} /></label>
        <div className="cr-inline-actions"><button type="button" disabled={busy} onClick={() => setConfirmation(undefined)}>Отмена</button>
          <button className="cr-primary" disabled={busy}>{busy ? "Сохраняем…" : "Подтвердить"}</button></div>
      </form>
    </Sheet>}
  </section>;
}
