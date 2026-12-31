"""Точка входа: запускает Telegram-бота SoundCloud Downloader.

Запуск:
    .venv/bin/python main.py

Все настройки — в .env (обязателен только BOT_TOKEN).
"""

from __future__ import annotations

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from config import Settings, load_dotenv


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )
    # слишком шумные логгеры
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


async def _set_commands(bot: Bot) -> None:
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Начать / справка"),
            BotCommand(command="search", description="Поиск по названию"),
            BotCommand(command="help", description="Как пользоваться"),
            BotCommand(command="about", description="О боте"),
        ]
    )


async def main() -> int:
    load_dotenv()
    settings = Settings.from_env()
    _setup_logging(settings.log_level)
    log = logging.getLogger("sc_downloader")

    problems = settings.problems()
    if problems:
        for p in problems:
            log.error("⚠️  %s", p)
        log.error("Исправьте .env и запустите снова.")
        return 2

    from handlers import router
    from downloader import Downloader

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    downloader = Downloader(settings)

    # зависимости для хендлеров
    dp["settings"] = settings
    dp["downloader"] = downloader

    await downloader.start()
    try:
        me = await bot.get_me()
        log.info("Бот запущен: @%s", me.username or me.id)
        try:
            await _set_commands(bot)
        except Exception as exc:  # noqa: BLE001
            log.debug("Не удалось установить команды: %s", exc)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await downloader.stop()
        await bot.session.close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("\nОстановлено.")
