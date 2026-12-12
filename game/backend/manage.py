"""Assign roles using the local migration credentials."""
import argparse

from sqlalchemy import create_engine, text

from .config import DatabaseSettings


def main():
    parser = argparse.ArgumentParser(description="Серверное назначение роли CRATE")
    parser.add_argument("--telegram-id", required=True, type=int)
    parser.add_argument("--role", required=True, choices=["user", "admin"])
    args = parser.parse_args()
    engine = create_engine(DatabaseSettings().database_url(user="crate_migrator"))
    try:
        with engine.begin() as connection:
            changed = connection.execute(text("""
                UPDATE game.users SET role = :role WHERE telegram_user_id = :id RETURNING id
            """), {"role": args.role, "id": args.telegram_id}).scalar_one_or_none()
            if changed is None:
                parser.error("Пользователь должен сначала войти в приложение")
        print("Роль пользователя обновлена")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
