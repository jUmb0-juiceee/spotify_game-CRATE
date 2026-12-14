import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Tracklist } from "../catalogApi";
import { ReleaseWorkspace } from "./ReleaseWorkspace";

const data: Tracklist = {
  edition: { mbid: "edition", group_mbid: "group", title: "Main", credit: "Artist",
    category: "album", group_title: "Album", dates: [{ year: 2022, month: null, day: null }],
    published: true, complete: true, status: "Official", edition_count: 2, review_status: null, version: null },
  progress: { total: 1, done: 0, pending: 0, disputed: 1 },
  items: [{ mbid: "track", candidate_mbid: "rec", recording_mbid: "rec", disc: 1, position: 1,
    number: "1", title: "Intro", credit: "Artist", duration_ms: 90000, automatic: "accepted",
    reasons: [], placement: "disputed", admission: null, approval_blocker: null, in_artist: true,
    published: true, version: 3 }],
  next: null,
};

const props = () => ({
  screen: { kind: "release" as const, artist: 9, group: "group" },
  open: vi.fn(), action: vi.fn(), savePlace: vi.fn(), revision: 0, invalidate: vi.fn(),
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("saves approval in one click and restores the previous state without refetching the list", async () => {
  const fetcher = vi.fn(async (_path: string, init?: RequestInit) => {
    if (!init?.body) return Response.json(data);
    if (JSON.parse(String(init.body)).decision === "restore") {
      return Response.json({ placement: "disputed", version: 5, progress: data.progress });
    }
    return Response.json({ placement: "approved", version: 4, progress: { total: 1, done: 1, pending: 0, disputed: 0 } });
  });
  vi.stubGlobal("fetch", fetcher);
  const options = props();
  render(<ReleaseWorkspace {...options} />);
  expect(screen.queryByRole("checkbox")).toBeNull();
  fireEvent.click(await screen.findByRole("button", { name: "Утвердить · Intro" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Утвердить · Intro", pressed: true })).toBeTruthy());
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByText("1 / 1 позиций")).toBeTruthy();
  expect(fetcher).toHaveBeenLastCalledWith("/api/admin/catalog/editions/edition/positions/track/decision",
    expect.objectContaining({ body: JSON.stringify({ artist_id: 9, decision: "approved", version: 3 }) }));
  fireEvent.click(screen.getByRole("button", { name: "Отменить" }));
  await screen.findByText("Предыдущее решение восстановлено.");
  expect(screen.getByRole("button", { name: "Требуется проверка · Intro", pressed: true })).toBeTruthy();
  expect(fetcher.mock.calls.filter(([, init]) => init?.method === "GET")).toHaveLength(1);
  expect(options.savePlace).toHaveBeenCalledWith({ artist_id: 9, group: "group", edition: "edition", offset: 0, filter: "all" });
});

it("reports conflicts, shows details on demand, and only selects tracks in selection mode", async () => {
  vi.stubGlobal("fetch", vi.fn(async (path: string, init?: RequestInit) => {
    if (init?.method === "POST") return Response.json({ detail: "Решение изменилось. Обновите страницу." }, { status: 409 });
    if (path.includes("/groups/group/editions")) return Response.json({ items: [data.edition,
      { ...data.edition, mbid: "alt", title: "Deluxe" }], next: null });
    if (path.includes("/editions/alt?")) return Response.json({ ...data, edition: { ...data.edition, mbid: "alt", title: "Deluxe" } });
    return Response.json(data);
  }));
  const options = props();
  render(<ReleaseWorkspace {...options} />);
  fireEvent.click(await screen.findByRole("button", { name: "Отклонить · Intro" }));
  expect((await screen.findByRole("alert")).textContent).toContain("Решение изменилось");
  expect(screen.getByRole("button", { name: "Отклонить · Intro", pressed: false })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /^Intro/ }));
  const sheet = screen.getByRole("dialog", { name: "Intro" });
  fireEvent.click(within(sheet).getByRole("button", { name: "Закрыть" }));
  fireEvent.click(screen.getByRole("button", { name: "Выбрать" }));
  fireEvent.click(screen.getByRole("button", { name: "Подходящие на странице" }));
  fireEvent.click(screen.getByRole("button", { name: "Утвердить выбранные позиции" }));
  expect(options.action).toHaveBeenCalledWith("/editions/decisions",
    expect.objectContaining({ edition: "edition", artist_id: 9, confirmed_count: 1 }), expect.stringContaining("1 поз."));
  fireEvent.click(screen.getByRole("button", { name: "Готово" }));
  expect(screen.queryByRole("checkbox")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Издание · 2022/ }));
  fireEvent.click(await screen.findByRole("button", { name: /Deluxe/ }));
  await screen.findByRole("button", { name: /Издание · 2022 · Deluxe/ });
  expect(options.savePlace).toHaveBeenCalledWith(expect.objectContaining({ edition: "alt" }));
});
