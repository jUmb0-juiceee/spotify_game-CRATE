import { useEffect, useState } from "react";

const statusMessage = {
  checking: "Проверяем подключение…",
  ready: "API и база данных готовы",
  unavailable: "API или база данных недоступны",
};

export function App() {
  const [status, setStatus] = useState<keyof typeof statusMessage>("checking");

  useEffect(() => {
    const request = new AbortController();

    async function checkReadiness() {
      try {
        const response = await fetch("/api/health/ready", { signal: request.signal });
        const result = response.ok ? await response.json() : null;
        if (!request.signal.aborted) {
          setStatus(result?.status === "ok" ? "ready" : "unavailable");
        }
      } catch {
        if (!request.signal.aborted) setStatus("unavailable");
      }
    }

    void checkReadiness();
    return () => request.abort();
  }, []);

  return (
    <main>
      <h1>CRATE</h1>
      <p role="status">{statusMessage[status]}</p>
    </main>
  );
}
