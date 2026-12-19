type BackButton = {
  show(): void; hide(): void;
  onClick(handler: () => void): void; offClick(handler: () => void): void;
};
type WebApp = {
  initData: string;
  colorScheme: string;
  platform?: string;
  ready(): void;
  expand(): void;
  isVersionAtLeast?(version: string): boolean;
  isFullscreen?: boolean;
  requestFullscreen?(): void;
  onEvent(event: string, handler: () => void): void;
  offEvent(event: string, handler: () => void): void;
  BackButton: BackButton;
};

declare global {
  interface Window { Telegram?: { WebApp?: WebApp }; }
}

export function telegram() { return window.Telegram?.WebApp; }

export function setupTelegram() {
  const app = telegram();
  if (!app) return () => {};
  const theme = () => { document.documentElement.style.colorScheme = app.colorScheme; };
  theme(); app.ready(); app.expand();
  const fullscreenFailed = () => app.expand();
  app.onEvent("fullscreenFailed", fullscreenFailed);
  const desktop = ["tdesktop", "macos", "unigram"].includes(app.platform ?? "") ||
    window.matchMedia?.("(min-width: 900px)").matches;
  if (desktop && !app.isFullscreen &&
      app.isVersionAtLeast?.("8.0") && app.requestFullscreen) {
    try { app.requestFullscreen(); } catch { app.expand(); }
  }
  app.onEvent("themeChanged", theme);
  return () => {
    app.offEvent("themeChanged", theme);
    app.offEvent("fullscreenFailed", fullscreenFailed);
  };
}
