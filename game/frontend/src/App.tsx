import { useEffect, useRef, useState } from "react";
import { setupTelegram, telegram } from "./telegram";
import { CatalogAdmin } from "./CatalogAdmin";
import { PlayerCatalog } from "./PlayerCatalog";
import type { Screen } from "./catalog/shared";

type User = { id: string; telegram_user_id: string; first_name: string; username: string | null; role: "user" | "admin" };

async function api(path: string, method = "GET", body?: unknown) {
  const response = await fetch(`/api${path}`, {
    method, credentials: "same-origin",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) throw new Error(String(response.status));
  return response.status === 204 ? null : response.json();
}

export function App() {
  const [user, setUser] = useState<User | null>(null);
  const [page, setPage] = useState<"catalog" | "profile" | "admin">("catalog");
  const [advanced, setAdvanced] = useState<Screen>();
  const [revision, setRevision] = useState(0);
  const advancedScroll = useRef(0);
  const [dev, setDev] = useState(false);
  const [status, setStatus] = useState("Выполняем вход…");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    const dispose = setupTelegram();
    async function enter() {
      try {
        let account;
        try { account = await api("/me"); }
        catch (error) {
          if (!(error instanceof Error) || error.message !== "401") throw error;
          const initData = telegram()?.initData;
          if (initData) account = await api("/auth/telegram", "POST", { init_data: initData });
        }
        if (active && account) { setUser(account); setStatus(""); return; }
        const config = await api("/auth/config");
        if (active) { setDev(config.dev_auth_enabled); setStatus("Откройте CRATE через Telegram-бота."); }
      } catch { if (active) setStatus("Не удалось войти. Проверьте соединение и откройте приложение снова."); }
    }
    void enter();
    return () => { active = false; dispose(); };
  }, []);

  useEffect(() => {
    const back = telegram()?.BackButton;
    if (!back || page !== "profile") return;
    const catalog = () => setPage("catalog");
    back.show(); back.onClick(catalog);
    return () => { back.offClick(catalog); back.hide(); };
  }, [page]);

  async function localLogin() {
    setBusy(true);
    try { setUser(await api("/auth/dev", "POST")); setStatus(""); }
    catch { setStatus("Локальный вход недоступен. Проверьте конфигурацию сервера."); }
    finally { setBusy(false); }
  }

  async function logout() {
    setBusy(true);
    try { await api("/auth/logout", "POST"); setUser(null); setPage("catalog"); setStatus("Вы вышли. Откройте CRATE снова для входа."); }
    catch { setStatus("Не удалось завершить сеанс. Повторите попытку."); }
    finally { setBusy(false); }
  }

  if (!user) return <main className="login">
    <header><span>CRATE</span></header>
    {status && <p role="status">{status}</p>}
    {dev && <button disabled={busy} onClick={localLogin}>Войти локально</button>}
  </main>;

  const admin = user.role === "admin" && page === "admin";
  function navigate(next: "catalog" | "profile" | "admin") {
    setAdvanced(undefined);
    setPage(next);
  }
  function closeAdvanced() {
    setAdvanced(undefined);
    setRevision(value => value + 1);
    requestAnimationFrame(() => { window.scrollTo(0, advancedScroll.current); });
  }

  return <div className="player-shell">
    <aside className="player-sidebar">
      <strong className="player-brand">CRATE</strong>
      <nav aria-label="Разделы">
        <button aria-current={page === "catalog" || admin ? "page" : undefined} onClick={() => navigate(page === "admin" ? "admin" : "catalog")}>Каталог</button>
        <button disabled title="Раздел пока недоступен">Коллекция</button>
        <button disabled title="Раздел пока недоступен">Паки</button>
        <button aria-current={page === "profile" ? "page" : undefined} onClick={() => navigate("profile")}>Профиль</button>
      </nav>
      {user.role === "admin" && <button className="player-admin" onClick={() => navigate(admin ? "catalog" : "admin")}>
        {admin ? "Пользовательский режим" : "Режим администратора"}
      </button>}
    </aside>
    <main className="player-main">
      {status && <p role="status">{status}</p>}
      <div hidden={page === "profile" || Boolean(advanced)}>
        <PlayerCatalog admin={admin} active={page !== "profile" && !advanced} revision={revision}
          open={screen => { advancedScroll.current = window.scrollY; setAdvanced(screen); }}
          changed={() => setRevision(value => value + 1)} />
      </div>
      {admin && advanced && <CatalogAdmin initial={advanced} close={closeAdvanced} />}
      {page === "profile" && <section><h1>Профиль</h1><dl>
        <dt>Имя</dt><dd>{user.first_name}</dd>
        {user.username && <><dt>Telegram</dt><dd>@{user.username}</dd></>}
        <dt>Роль</dt><dd>{user.role === "admin" ? "Администратор" : "Игрок"}</dd>
      </dl><button disabled={busy} onClick={logout}>Выйти</button></section>}
    </main>
  </div>;
}
