# CRATE

Музыкальная коллекционная игра для Telegram Mini App. Доступны бот запуска, вход через Telegram, профиль и административная панель проверки музыкального каталога. Управляемый каталог содержит 259 артистов с подтверждёнными MBID. Дискографии восьми контрольных артистов доступны для ручной проверки.

## Локальный запуск на Windows

После установки зависимостей и настройки ngrok запустите Telegram-стенд командой `./scripts/start.ps1`. Для остановки используйте `./scripts/stop.ps1`, для проверки — `./scripts/status.ps1`. Режимы `-Tunnel local` и `-Tunnel cloudflare` доступны при запуске. [Настройка запуска](docs/AUTH.md#единый-запуск-на-windows)

Понадобятся Python 3.14, `uv`, Node.js 24 LTS с npm и запущенный Docker Desktop с Compose. Команды рассчитаны на PowerShell из корня проекта.

### Настройка

Один раз скопируйте `.env.example` в `.env` и заполните `POSTGRES_MIGRATOR_PASSWORD` и `POSTGRES_APP_PASSWORD` разными локальными паролями. Для нового окружения можно сразу сгенерировать файл командой ниже. Она сохраняет существующий `.env`.

```powershell
@'
from pathlib import Path
from secrets import token_hex

sample = Path(".env.example").read_text(encoding="utf-8")
for name in ("POSTGRES_MIGRATOR_PASSWORD", "POSTGRES_APP_PASSWORD"):
    sample = sample.replace(f"{name}=\n", f"{name}={token_hex(24)}\n")
with Path(".env").open("x", encoding="utf-8") as file:
    file.write(sample)
'@ | python -
```

```powershell
uv sync --locked
docker compose up -d --wait db
uv run --locked alembic upgrade head
npm.cmd --prefix game/frontend ci
```

Compose публикует PostgreSQL только на `127.0.0.1:54326`. Роль `crate_migrator` создаётся при инициализации PostgreSQL, а роль `crate_app` — скриптом контейнера на новом томе. При смене паролей в существующем окружении измените пароли соответствующих ролей в самой БД и затем синхронизируйте `.env`.

### API и интерфейс

Запустите команды в двух терминалах из корня проекта.

```powershell
uv run --locked uvicorn game.backend.main:app --host 127.0.0.1 --port 8000
```

```powershell
npm.cmd --prefix game/frontend run dev
```

Откройте `http://127.0.0.1:5173`. Без Telegram интерфейс предложит открыть приложение через бота. Для локального входа используйте отдельную development-базу по [инструкции авторизации](docs/AUTH.md). Проверить инфраструктуру можно напрямую:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health/live
Invoke-RestMethod http://127.0.0.1:8000/api/health/ready
```

`live` проверяет, что API отвечает. `ready` проверяет доступность БД и права текущей роли на обе схемы. При недоступной БД или отсутствующих схемах возвращается HTTP 503. Чтобы остановить серверы разработки, нажмите Ctrl+C в их терминалах. Остановка контейнера с сохранением тома выполняется командой `docker compose stop db`.

## Документация

- [Архитектура и дорожная карта](docs/ARCHITECTURE.md)
- [Музыкальная схема базы данных](docs/DATABASE.md)
- [Telegram, авторизация, роли и временный HTTPS](docs/AUTH.md)
- [Административная панель и ручная проверка каталога](docs/CATALOG_ADMIN.md)
- [Импорт каталога](docs/IMPORT.md)
- [Контрольная выборка и отчёты](docs/CONTROL_SAMPLE.md)
- [Автоматическая модерация и локальные отчёты](docs/MODERATION.md)
- [Управляемый каталог артистов и сводка этапа 5](docs/ARTIST_CATALOG.md)
- [Источники и лицензии](docs/SOURCES.md)
- [Решения](docs/DECISIONS.md)
- [Тестирование](docs/TESTING.md)
- [Журнал прогресса](docs/PROGRESS.md)
