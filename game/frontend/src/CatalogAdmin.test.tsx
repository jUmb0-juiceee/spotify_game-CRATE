import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "./App";
import { CatalogAdmin } from "./CatalogAdmin";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("keeps administration out of the player navigation", async () => {
  vi.stubGlobal("fetch", vi.fn(async (path: string) => path === "/api/catalog/artists" ? Response.json([]) : Response.json({
    id: "1", telegram_user_id: "1", first_name: "Player", role: "user",
  })));
  render(<App />);
  await screen.findByRole("heading", { name: "Каталог" });
  expect(screen.queryByRole("button", { name: "Режим администратора" })).toBeNull();
});

it("confirms the count before sending a versioned bulk decision", async () => {
  const pick = { mbid: "93af7559-8be3-4ba4-bff5-da43094f2f43", version: 12 };
  const fetcher = vi.fn(async (path: string, _init?: RequestInit) => {
    if (path.endsWith("/checkpoint")) return Response.json(null);
    if (path.endsWith("/statistics")) return Response.json({ artists: 2 });
    if (path.includes("/recordings?")) return Response.json({
      items: [{ ...pick, title: "Test recording", credit: "Artist", automatic: "review", admission: "disputed" }],
      next: null,
    });
    return Response.json({ changed: 1 });
  });
  vi.stubGlobal("fetch", fetcher);
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  render(<CatalogAdmin close={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "Требуют проверки" }));
  expect(await screen.findByText("Test recording")).toBeTruthy();
  expect(screen.queryByRole("checkbox")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Выбрать" }));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Выбрать Test recording" }));
  fireEvent.click(screen.getByRole("button", { name: "Утвердить" }));
  const dialog = screen.getByRole("dialog");
  expect(dialog.textContent).toContain("1 записей");
  expect(fetcher.mock.calls.some(([path, init]) => path.endsWith("/recordings/decisions") && init?.method === "POST")).toBe(false);
  fireEvent.change(within(dialog).getByLabelText("Комментарий"), { target: { value: "Проверено" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Подтвердить" }));
  await screen.findByText("Сохранено.");
  expect(fetcher).toHaveBeenCalledWith("/api/admin/catalog/recordings/decisions", expect.objectContaining({
    method: "POST",
    body: JSON.stringify({ decision: "approved", items: [pick], confirmed_count: 1, comment: "Проверено" }),
  }));
});
