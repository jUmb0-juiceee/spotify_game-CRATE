import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text


COOKIE = "crate_session"
router = APIRouter(prefix="/api")


def validate_init_data(raw, token, max_age, now=None):
    now = time.time() if now is None else now
    try:
        pairs = parse_qsl(raw, strict_parsing=True, keep_blank_values=True, max_num_fields=50)
        fields = dict(pairs)
        if len(pairs) != len(fields):
            raise ValueError("duplicate fields")
        signature = fields.pop("hash")
        message = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, message.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("signature")
        age = now - int(fields["auth_date"])
        if age < -30 or age > max_age:
            raise ValueError("expired")
        user = json.loads(fields["user"])
        if type(user["id"]) is not int or not 0 < user["id"] < 2**63:
            raise ValueError("user id")
        if not isinstance(user.get("first_name"), str) or not 1 <= len(user["first_name"]) <= 256:
            raise ValueError("first name")
        for field in ("last_name", "username"):
            if field in user and (not isinstance(user[field], str) or len(user[field]) > 256):
                raise ValueError("user field")
        return user
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        raise HTTPException(401, "Недействительные данные Telegram") from exc


def check_origin(request: Request):
    if request.headers.get("origin") != request.app.state.settings.app_origin:
        raise HTTPException(403, "Источник запроса запрещён")


def current_user(request: Request):
    token = request.cookies.get(COOKIE, "")
    if not token or len(token) > 128:
        raise HTTPException(401, "Требуется вход")
    with request.app.state.database.connect() as connection:
        user = connection.execute(text("""
            SELECT u.id, u.telegram_user_id, u.first_name, u.last_name, u.username, u.role
            FROM game.sessions s JOIN game.users u ON u.id = s.user_id
            WHERE s.token_hash = :hash AND s.expires_at > now()
        """), {"hash": hashlib.sha256(token.encode()).hexdigest()}).mappings().one_or_none()
    if user is None:
        raise HTTPException(401, "Сессия истекла")
    return dict(user) | {"id": str(user["id"]), "telegram_user_id": str(user["telegram_user_id"])}


def admin_user(user=Depends(current_user)):
    if user["role"] != "admin":
        raise HTTPException(403, "Требуются права администратора")
    return user


def login(request, response, user):
    settings = request.app.state.settings
    token = secrets.token_urlsafe(32)
    old_token = request.cookies.get(COOKIE, "")
    with request.app.state.database.begin() as connection:
        identity = connection.execute(text("""
            INSERT INTO game.users (telegram_user_id, first_name, last_name, username)
            VALUES (:id, :first_name, :last_name, :username)
            ON CONFLICT (telegram_user_id) DO UPDATE SET
                first_name = excluded.first_name, last_name = excluded.last_name,
                username = excluded.username, last_login_at = now()
            RETURNING id, telegram_user_id, first_name, last_name, username, role
        """), {key: user.get(key) for key in ("id", "first_name", "last_name", "username")}).mappings().one()
        connection.execute(text("DELETE FROM game.sessions WHERE expires_at <= now() OR token_hash = :hash"),
                           {"hash": hashlib.sha256(old_token.encode()).hexdigest()})
        connection.execute(text("""
            INSERT INTO game.sessions (token_hash, user_id, expires_at)
            VALUES (:hash, :user, now() + :ttl * interval '1 second')
        """), {"hash": hashlib.sha256(token.encode()).hexdigest(), "user": identity["id"],
               "ttl": settings.session_ttl_seconds})
    response.set_cookie(COOKIE, token, httponly=True, secure=settings.app_origin.startswith("https://"),
                        samesite="strict", max_age=settings.session_ttl_seconds, path="/api")
    return dict(identity) | {"id": str(identity["id"]), "telegram_user_id": str(identity["telegram_user_id"])}


class TelegramLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    init_data: str = Field(min_length=1, max_length=16384)


@router.get("/auth/config")
def auth_config(request: Request):
    return {"dev_auth_enabled": request.app.state.settings.dev_auth_enabled}


@router.post("/auth/telegram", dependencies=[Depends(check_origin)])
def telegram_login(payload: TelegramLogin, request: Request, response: Response):
    settings = request.app.state.settings
    token = settings.telegram_bot_token.get_secret_value()
    if not token:
        raise HTTPException(503, "Telegram-вход ожидает настройки")
    return login(request, response, validate_init_data(payload.init_data, token, settings.init_data_max_age_seconds))


@router.post("/auth/dev", dependencies=[Depends(check_origin)])
def dev_login(request: Request, response: Response):
    if not request.app.state.settings.dev_auth_enabled:
        raise HTTPException(404, "Development-вход отключён")
    return login(request, response, {"id": -1, "first_name": "Локальный пользователь"})


@router.get("/me")
def profile(user=Depends(current_user)):
    return user


@router.get("/admin/access")
def admin_access(user=Depends(admin_user)):
    return {"role": user["role"]}


@router.post("/auth/logout", status_code=204, dependencies=[Depends(check_origin)])
def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE, "")
    with request.app.state.database.begin() as connection:
        connection.execute(text("DELETE FROM game.sessions WHERE token_hash = :hash"),
                           {"hash": hashlib.sha256(token.encode()).hexdigest()})
    response.delete_cookie(COOKIE, path="/api")
