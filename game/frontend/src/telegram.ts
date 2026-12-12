type BackButton = {
  show(): void; hide(): void;
  onClick(handler: () => void): void; offClick(handler: () => void): void;
};
type WebApp = {
  initData: string;
  colorScheme: string;
  ready(): void;
  expand(): void;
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
  app.onEvent("themeChanged", theme);
  return () => app.offEvent("themeChanged", theme);
}
