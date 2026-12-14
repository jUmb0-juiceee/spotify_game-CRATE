import { useEffect, useState } from "react";
import { setupTelegram, telegram } from "./telegram";
import { CatalogAdmin } from "./CatalogAdmin";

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
  const [page, setPage] = useState<"home" | "profile" | "catalog">("home");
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
    const home = () => setPage("home");
    back.show(); back.onClick(home);
    return () => { back.offClick(home); back.hide(); };
  }, [page]);

  async function localLogin() {
    setBusy(true);
    try { setUser(await api("/auth/dev", "POST")); setStatus(""); }
    catch { setStatus("Локальный вход недоступен. Проверьте конфигурацию сервера."); }
    finally { setBusy(false); }
  }

  async function logout() {
    setBusy(true);
    try { await api("/auth/logout", "POST"); setUser(null); setPage("home"); setStatus("Вы вышли. Откройте CRATE снова для входа."); }
    catch { setStatus("Не удалось завершить сеанс. Повторите попытку."); }
    finally { setBusy(false); }
  }

  return <main>
    <header><span>CRATE</span>{user && <nav aria-label="Разделы">
      <button aria-current={page === "home" ? "page" : undefined} onClick={() => setPage("home")}>Главная</button>
      <button aria-current={page === "profile" ? "page" : undefined} onClick={() => setPage("profile")}>Профиль</button>
      {user.role === "admin" && <button aria-current={page === "catalog" ? "page" : undefined} onClick={() => setPage("catalog")}>Управление каталогом</button>}
    </nav>}</header>
    {status && <p role="status">{status}</p>}
    {!user && dev && <button disabled={busy} onClick={localLogin}>Войти локально</button>}
    {user && page === "home" && <section><h1>Привет, {user.first_name}</h1><p>Добро пожаловать в CRATE</p><button onClick={() => setPage("profile")}>Открыть профиль</button></section>}
    {user && page === "profile" && <section><h1>Профиль</h1><dl>
      <dt>Имя</dt><dd>{user.first_name}</dd>
      {user.username && <><dt>Telegram</dt><dd>@{user.username}</dd></>}
      <dt>Роль</dt><dd>{user.role === "admin" ? "Администратор" : "Игрок"}</dd>
    </dl><button disabled={busy} onClick={logout}>Выйти</button></section>}
    {user?.role === "admin" && page === "catalog" && <CatalogAdmin close={() => setPage("home")} />}
  </main>;
}
