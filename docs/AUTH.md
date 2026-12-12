# Telegram, авторизация и роли — этап 6

Бот отвечает на `/start` в личном чате кнопкой «Открыть CRATE». Mini App содержит главную, профиль, выход, тему Telegram и BackButton. Административные экраны и игровые действия относятся к следующим этапам.

## Вход и сессии

Клиент отправляет исходную строку `Telegram.WebApp.initData` в `POST /api/auth/telegram`. Сервер проверяет HMAC-SHA256 по [правилам Telegram](https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app), отсутствие повторных полей, возраст `auth_date` и поля пользователя. Возраст по умолчанию не больше 300 секунд; допустимое опережение времени — 30 секунд. Подпись проверяется до использования Telegram ID. `initDataUnsafe` не используется.

Повторный вход обновляет тот же аккаунт по уникальному Telegram ID. Cookie `crate_session` имеет HttpOnly, SameSite=Strict, путь `/api` и Secure при HTTPS. В PostgreSQL хранится только SHA-256 токена. По умолчанию сессия живёт час, без автоматического продления. Выход удаляет сессию и cookie. При истечении сессии нужно заново открыть Mini App. Подписанные входные данные могут использоваться повторно в пределах короткого окна свежести.

`GET /api/me` требует действующую сессию. `GET /api/admin/access` дополнительно проверяет актуальную роль в базе: 401 без входа, 403 для игрока, 200 для администратора. Это проверка полномочий, административные операции появятся на этапе 7. Роль из тела запроса не принимается. Изменяющие запросы требуют точного совпадения Origin с `APP_ORIGIN`; интерфейс и API обслуживаются на одном origin. Большие ID передаются в JSON строками.

API не журналирует initData, токен бота и cookie. Не включайте отладочное логирование HTTP-тел. Секреты остаются в игнорируемом `.env`.

## Настройка реального Telegram

В локальном `.env` задайте `TELEGRAM_BOT_TOKEN` и `APP_ORIGIN=https://ваш-адрес` без завершающего слеша и пути. `DEV_AUTH_ENABLED=false`. При `APP_ENVIRONMENT=production` отсутствие токена или HTTPS блокирует запуск. Если сеть требует прокси, задайте `TELEGRAM_PROXY=http://127.0.0.1:порт` либо SOCKS-адрес. Эта настройка используется только ботом.

```powershell
uv run --locked alembic upgrade head
uv run --locked uvicorn game.backend.main:app --host 127.0.0.1 --port 8000
```

В другом терминале запустите интерфейс, затем бот:

```powershell
npm.cmd --prefix game/frontend run dev
```

```powershell
uv run --locked python -m game.bot
```

Для телефонной проверки без сервера допустим [Cloudflare Quick Tunnel](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/). Установите официальный `cloudflared` и запустите:

```powershell
cloudflared tunnel --url http://127.0.0.1:5173
```

Скопируйте полученный HTTPS-origin в `.env`. Перезапустите API и бота. Разрешите ровно этот hostname в терминале интерфейса:

```powershell
$env:CRATE_TUNNEL_HOST = 'полученный-hostname.trycloudflare.com'
npm.cmd --prefix game/frontend run build
npm.cmd --prefix game/frontend run preview
```

Используйте либо dev, либо preview на порту 5173. Для текущей ручной проверки используется preview собранного интерфейса. Туннель публикует только этот порт, PostgreSQL остаётся на loopback. Старые кнопки бота содержат старый URL: после смены туннеля снова отправьте `/start`. Компьютер должен оставаться включённым; после остановки туннеля ссылка перестанет работать. Для остановки процессов в терминалах нажмите Ctrl+C.

## Назначение и отзыв роли

Первый вход всегда создаёт игрока. Администратор не назначается по порядку регистрации, имени или данным браузера. После входа нужного Telegram-аккаунта выполните на сервере:

```powershell
uv run --locked python -m game.backend.manage --telegram-id 123456789 --role admin
uv run --locked python -m game.backend.manage --telegram-id 123456789 --role user
```

Замените пример своим числовым Telegram ID. Команда использует `POSTGRES_MIGRATOR_PASSWORD` и откажется создавать ещё не вошедшего пользователя. Сервер применяет роль немедленно; для обновления подписи в профиле откройте приложение заново.

## Локальный вход без Telegram

Сначала создайте отдельную базу:

```powershell
uv run --locked python scripts/setup_dev_database.py
$env:POSTGRES_DB = 'crate_dev_local'
$env:APP_ENVIRONMENT = 'development'
$env:APP_ORIGIN = 'http://127.0.0.1:5173'
$env:DEV_AUTH_ENABLED = 'true'
uv run --locked uvicorn game.backend.main:app --host 127.0.0.1 --port 8000
```

В браузере появляется кнопка «Войти локально». Используется технический Telegram ID `-1`, только в отдельной базе. Конфигурация запрещает этот вход с рабочей базой, удалённой БД, публичным origin или production. Перед проверкой Telegram остановите API и удалите эти временные переменные окружения, чтобы снова использовать `.env`.

## Ручная приёмка

Откройте бота, отправьте `/start`, нажмите «Открыть CRATE». Проверьте приветствие, профиль с вашим именем и ролью «Игрок», переход назад, закрытие и повторный вход, выход. Повторный вход должен сохранить аккаунт. Проверьте светлую и тёмную темы и отступы на телефоне. Проверку Android/iOS фиксируйте только после фактического запуска на соответствующем устройстве.
