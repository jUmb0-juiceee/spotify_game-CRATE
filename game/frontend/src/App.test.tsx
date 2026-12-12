import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "./App";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("shows readiness after receiving a successful health check", async () => {
  const fetchReady = vi.fn().mockResolvedValue(Response.json({ status: "ok" }));
  vi.stubGlobal("fetch", fetchReady);

  render(<App />);

  expect(screen.getByRole("status").textContent).toBe("Проверяем подключение…");
  await screen.findByText("API и база данных готовы");
  expect(fetchReady).toHaveBeenCalledWith(
    "/api/health/ready",
    expect.objectContaining({ signal: expect.any(AbortSignal) }),
  );
});

it("shows an unavailable state when the readiness endpoint returns 503", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json(null, { status: 503 })));

  render(<App />);

  await screen.findByText("API или база данных недоступны");
});
