import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "./App";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  delete window.Telegram;
});

it("offers the configured local login and opens a profile", async () => {
  vi.stubGlobal("fetch", vi.fn(async (path: string) => {
    if (path === "/api/me") return Response.json({}, { status: 401 });
    if (path === "/api/auth/config") return Response.json({ dev_auth_enabled: true });
    return Response.json({ id: "1", telegram_user_id: "-1", first_name: "Tester", role: "user" });
  }));
  render(<App />);
  fireEvent.click(await screen.findByText("Войти локально"));
  await screen.findByText("Привет, Tester");
  fireEvent.click(screen.getByText("Открыть профиль"));
  expect(screen.getByText("Игрок")).toBeTruthy();
});

it("shows an unavailable state when the connection fails", async () => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("network")));

  render(<App />);

  await screen.findByText("Не удалось войти. Проверьте соединение и откройте приложение снова.");
});

it("logs in with raw Telegram data, navigates back, and logs out", async () => {
  const back = { show: vi.fn(), hide: vi.fn(), onClick: vi.fn(), offClick: vi.fn() };
  window.Telegram = { WebApp: { initData: "signed-raw-data", colorScheme: "dark",
    ready: vi.fn(), expand: vi.fn(), onEvent: vi.fn(), offEvent: vi.fn(), BackButton: back } };
  const fetcher = vi.fn(async (path: string) => {
    if (path === "/api/me") return Response.json({}, { status: 401 });
    if (path === "/api/auth/logout") return new Response(null, { status: 204 });
    return Response.json({ id: "2", telegram_user_id: "123", first_name: "Telegram", role: "admin" });
  });
  vi.stubGlobal("fetch", fetcher);
  render(<App />);
  await screen.findByText("Привет, Telegram");
  expect(fetcher).toHaveBeenCalledWith("/api/auth/telegram", expect.objectContaining({
    body: JSON.stringify({ init_data: "signed-raw-data" }), credentials: "same-origin",
  }));
  expect(window.Telegram.WebApp?.ready).toHaveBeenCalled();
  fireEvent.click(screen.getByText("Открыть профиль"));
  expect(screen.getByText("Администратор")).toBeTruthy();
  expect(back.show).toHaveBeenCalled();
  fireEvent.click(screen.getByText("Главная"));
  expect(back.hide).toHaveBeenCalled();
  fireEvent.click(screen.getByText("Открыть профиль"));
  fireEvent.click(screen.getByText("Выйти"));
  await screen.findByText("Вы вышли. Откройте CRATE снова для входа.");
  expect(screen.queryByText("Администратор")).toBeNull();
});
