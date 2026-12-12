import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo

from game.backend.config import AppSettings


def launch_keyboard(origin):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Открыть CRATE", web_app=WebAppInfo(url=origin))
    ]])


async def main():
    settings = AppSettings()
    token = settings.telegram_bot_token.get_secret_value()
    if not token or not settings.app_origin.startswith("https://"):
        raise SystemExit("Для бота нужны TELEGRAM_BOT_TOKEN и HTTPS APP_ORIGIN")
    dispatcher = Dispatcher()

    @dispatcher.message(CommandStart())
    async def start(message: Message):
        if message.chat.type != "private":
            await message.answer("Откройте личный чат с ботом для запуска CRATE.")
            return
        await message.answer("Добро пожаловать в CRATE!", reply_markup=launch_keyboard(settings.app_origin))

    proxy = settings.telegram_proxy.get_secret_value() or None
    async with Bot(token, session=AiohttpSession(proxy=proxy)) as bot:
        try:
            await dispatcher.start_polling(bot)
        except TelegramAPIError:
            logging.error("Telegram API недоступен. Проверьте конфигурацию и соединение.")


if __name__ == "__main__":
    asyncio.run(main())
