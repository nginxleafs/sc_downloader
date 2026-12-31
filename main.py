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
from aiogram.types import BotCommand, ErrorEvent

from config import Settings, load_dotenv
from i18n import DEFAULT_LANGUAGE, t
from storage import get_user_language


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


_COMMANDS: dict[str, list[tuple[str, str]]] = {
    "en": [
        ("start", "Start / help"),
        ("search", "Search by title"),
        ("help", "How to use"),
        ("about", "About the bot"),
        ("lang", "Change language"),
    ],
    "ru": [
        ("start", "Начать / справка"),
        ("search", "Поиск по названию"),
        ("help", "Как пользоваться"),
        ("about", "О боте"),
        ("lang", "Сменить язык"),
    ],
}


async def _set_commands(bot: Bot) -> None:
    """Меню команд: английское по умолчанию и отдельное для каждого языка."""
    for lang, items in _COMMANDS.items():
        commands = [BotCommand(command=c, description=d) for c, d in items]
        # без language_code — значение по умолчанию для всех языков без своего меню
        await bot.set_my_commands(
            commands, language_code=None if lang == DEFAULT_LANGUAGE else lang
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

    @dp.errors()
    async def _on_error(event: ErrorEvent) -> bool:
        exc = event.exception
        log.error(
            "Необработанная ошибка: %s",
            exc,
            exc_info=(type(exc), exc, exc.__traceback__) if exc is not None else None,
        )
        update = event.update
        # снимаем «зависшее» сообщение и отвечаем пользователю на его языке
        try:
            if update.message is not None:
                uid = update.message.from_user.id if update.message.from_user else 0
                user_text = t("internal_error", get_user_language(uid, settings.language))
                await update.message.answer(user_text)
            elif update.callback_query is not None:
                cb = update.callback_query
                lang = get_user_language(cb.from_user.id, settings.language)
                user_text = t("internal_error", lang)
                if cb.message is not None:
                    try:
                        await cb.message.edit_text(user_text)
                    except Exception:  # noqa: BLE001
                        pass
                await cb.answer(t("internal_error_alert", lang), show_alert=False)
        except Exception as notify_exc:  # noqa: BLE001
            log.debug("Не удалось сообщить пользователю об ошибке: %s", notify_exc)
        return True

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
