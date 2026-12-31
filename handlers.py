"""Обработчики Telegram-бота (aiogram 3)."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from aiogram import F, Router
from aiogram.enums import ChatAction, ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaAudio,
    Message,
)

from config import Settings
from downloader import Downloader
from errors import (
    DRMProtectedError,
    DownloaderError,
    FileTooBigError,
    GeoBlockedError,
    TooLongError,
)
from models import DownloadedTrack
from soundcloud import extract_soundcloud_urls
from sources import SOURCE_EMOJI, SOURCE_LABELS, SearchResult

log = logging.getLogger(__name__)

router = Router(name="sc_downloader")

HELP_TEXT = (
    "🎧 <b>SoundCloud Downloader</b>\n\n"
    "Пришлите ссылку на трек с SoundCloud — я скачаю его и отправлю вам mp3.\n"
    "Если трек под DRM — бот сам поищет его на других источниках и скачает там.\n\n"
    "Что можно присылать:\n"
    "• <code>https://soundcloud.com/artist/track</code>\n"
    "• приватные ссылки с токеном <code>…/track/s-XXXX</code>\n"
    "• ссылки на плейлисты (<code>/sets/…</code>) — скачаю <b>все</b> треки и пришлю альбомами по 10\n\n"
    "🔎 <b>Поиск по названию</b> — нажмите кнопку «Поиск» или отправьте /search\n"
    "Команды: /search — поиск, /help — справка, /about — информация"
)


class SearchFlow(StatesGroup):
    waiting_query = State()


@dataclass
class SearchSession:
    """Последние результаты поиска пользователя (для кнопок скачивания)."""
    results: list[SearchResult] = field(default_factory=list)



# Хранилище сессий поиска: ключ — chat_id:user_id
_SEARCH_SESSIONS: dict[str, SearchSession] = {}
_MAX_SEARCH_SESSIONS = 500


def _put_session(key: str, session: SearchSession) -> None:
    if len(_SEARCH_SESSIONS) >= _MAX_SEARCH_SESSIONS and key not in _SEARCH_SESSIONS:
        # выкидываем самую старую запись (dict сохраняет порядок вставки)
        _SEARCH_SESSIONS.pop(next(iter(_SEARCH_SESSIONS)), None)
    _SEARCH_SESSIONS[key] = session


def _user_key(message_or_cb: Message | CallbackQuery) -> str:
    user_id = message_or_cb.from_user.id if message_or_cb.from_user else 0
    chat_id = 0
    if isinstance(message_or_cb, CallbackQuery):
        # у CallbackQuery нет .chat — чат лежит в прикреплённом сообщении
        if message_or_cb.message is not None:
            chat_id = message_or_cb.message.chat.id
    else:
        chat_id = message_or_cb.chat.id if message_or_cb.chat else 0
    return f"{chat_id}:{user_id}"


# ------------------------------------------------------------------ клавиатуры


def _main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔎 Поиск по названию", callback_data="search:start")]
        ]
    )


def _search_results_keyboard(results: list[SearchResult]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for idx, r in enumerate(results):
        dur = f" · {int(r.duration // 60)}:{int(r.duration % 60):02d}" if r.duration else ""
        title = r.title.strip()
        if len(title) > 30:
            title = title[:29] + "…"
        source = SOURCE_LABELS.get(r.source, r.source)
        text = f"{r.emoji} {title}{dur} · {source}"
        rows.append([InlineKeyboardButton(text=text, callback_data=f"pick:{idx}")])
    rows.append([InlineKeyboardButton(text="🔁 Другой запрос", callback_data="search:start")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


SOURCES_TEXT = (
    "SoundCloud, Audius, Spotify, Deezer, Apple Music, Rutube, Dailymotion и YouTube"
)


# ------------------------------------------------------------------ команды


@router.message(CommandStart())
async def cmd_start(message: Message, settings: Settings, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        HELP_TEXT
        + f"\n\nЛимит: до {settings.max_file_size // 1024 // 1024} МБ и "
        f"{settings.max_duration // 60} мин на трек.",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
        reply_markup=_main_keyboard(),
    )


@router.message(Command("help"))
async def cmd_help(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        HELP_TEXT, parse_mode=ParseMode.HTML, disable_web_page_preview=True,
        reply_markup=_main_keyboard(),
    )


@router.message(Command("about"))
async def cmd_about(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "Бот принимает ссылки SoundCloud и отправляет mp3.\n"
        "Скачивание идёт через публичное API SoundCloud; если поток зашифрован (DRM) — "
        "бот сам ищет ту же песню на других источниках (SoundCloud-перезаливы, Audius, "
        "Rutube, Dailymotion, YouTube) и скачивает оттуда.\n\n"
        "Поиск по названию ищет сразу по Spotify, Deezer, Apple Music, SoundCloud, Audius, "
        "Rutube, Dailymotion и YouTube. Для каталогов (Spotify/Deezer/Apple Music) бот "
        "сначала пробует найти полную версию на скачиваемых источниках; если её нет — "
        "присылает 30-секундное превью и помечает его.\n\n"
        "Поиск по названию: /search или кнопка «Поиск».",
        disable_web_page_preview=True,
        reply_markup=_main_keyboard(),
    )


@router.message(Command("search"))
async def cmd_search(message: Message, state: FSMContext) -> None:
    await state.set_state(SearchFlow.waiting_query)
    await message.answer(
        "🔎 <b>Поиск музыки</b>\n\nОтправьте название трека и исполнителя "
        "(например: <i>Silva Bumpa Test Us</i>).\n"
        f"Ищу на: {SOURCES_TEXT}.\n"
        "Потом выберете нужный вариант кнопкой.\n\n/start — отмена.",
        parse_mode=ParseMode.HTML,
    )


@router.callback_query(F.data == "search:start")
async def cb_search_start(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(SearchFlow.waiting_query)
    await cb.answer()
    # старая клавиатура остаётся у сообщения — убираем кнопки
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:  # noqa: BLE001
        pass
    await cb.message.answer(
        "🔎 <b>Поиск музыки</b>\n\nОтправьте название трека и исполнителя "
        "(например: <i>Silva Bumpa Test Us</i>).\n"
        f"Ищу на: {SOURCES_TEXT}.\n"
        "Потом выберете нужный вариант кнопкой.\n\n/start — отмена.",
        parse_mode=ParseMode.HTML,
    )


# ------------------------------------------------------------------ поиск


async def _do_search(message: Message, query: str, downloader: Downloader) -> None:
    status = await message.answer(
        f"🔎 Ищу: <b>{_esc(query)}</b>\n"
        "Опрашиваю Spotify, Deezer, Apple Music, SoundCloud, Audius, Rutube, Dailymotion, YouTube…"
    )
    try:
        results = await downloader.search(query, limit=8)
    except Exception as exc:  # noqa: BLE001
        log.exception("Ошибка поиска: %s", exc)
        await _edit(status, "❌ Поиск не удался. Попробуйте позже.")
        return

    if not results:
        await _edit(status, "😕 Ничего не нашлось. Попробуйте другой запрос.")
        return

    _put_session(_user_key(message), SearchSession(results=results))

    lines = [f"🔎 Нашёл по запросу: <b>{_esc(query)}</b>\n"]
    for idx, r in enumerate(results, 1):
        dur = f" · {int(r.duration // 60)}:{int(r.duration % 60):02d}" if r.duration else ""
        lines.append(
            f"{idx}. {r.emoji} {_esc(r.title)[:60]}{dur} — <i>{_esc(r.artist)[:30]}</i> "
            f"({r.label})"
        )
    lines.append("\nНажмите на вариант ниже, чтобы скачать mp3.")
    await _edit(
        status,
        "\n".join(lines)[:4096],
        reply_markup=_search_results_keyboard(results),
    )


@router.message(SearchFlow.waiting_query, F.text & ~F.text.startswith("/"))
async def on_search_query(message: Message, state: FSMContext, downloader: Downloader) -> None:
    query = (message.text or "").strip()
    if not query:
        return
    # если прислали ссылку — выходим из поиска и обрабатываем как ссылку
    if extract_soundcloud_urls(query):
        await state.clear()
        await _handle_urls(message, extract_soundcloud_urls(query)[0], downloader)
        return
    await state.clear()
    await _do_search(message, query, downloader)


@router.callback_query(F.data.startswith("pick:"))
async def cb_pick(cb: CallbackQuery, downloader: Downloader) -> None:
    await cb.answer()
    key = _user_key(cb)
    session = _SEARCH_SESSIONS.get(key)
    try:
        idx = int(cb.data.split(":", 1)[1])
    except ValueError:
        return
    if not session or idx < 0 or idx >= len(session.results):
        await cb.message.edit_text("⚠️ Список устарел. Запустите поиск заново: /search")
        return
    result = session.results[idx]
    status = await cb.message.answer(
        f"⬇️ Ищу и скачиваю: <b>{_esc(result.title)[:80]}</b> ({result.label})…"
    )
    try:
        downloaded = await downloader.download_external(result)
    except FileTooBigError as exc:
        await _edit(status, f"📦 {exc}")
        return
    except DownloaderError as exc:
        await _edit(status, f"❌ {result.label}: {exc}")
        return
    except Exception as exc:  # noqa: BLE001
        log.exception("Ошибка скачивания выбранного результата: %s", exc)
        await _edit(status, "❌ Не удалось скачать этот вариант. Попробуйте другой.")
        return
    try:
        thumb = await _make_thumbnail(downloader, downloaded.artwork_url)
        await _deliver(cb.message, downloaded, thumb)
        note = ""
        if downloaded.preview:
            note = "\n⚠️ <i>Полная версия не нашлась — это 30-секундное превью.</i>"
        await _edit(
            status,
            f"✅ Готово: {_esc(downloaded.artist)} — {_esc(downloaded.title)}\n"
            f"<i>Источник: {SOURCE_LABELS.get(downloaded.source, downloaded.source)}</i>{note}",
        )
    finally:
        downloader.release(downloaded)


# ------------------------------------------------------------------ ссылки


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, downloader: Downloader) -> None:
    urls = extract_soundcloud_urls(message.text or "")
    if not urls:
        await message.answer(
            "Пришлите ссылку на SoundCloud, например:\n"
            "<code>https://soundcloud.com/artist/track</code>\n\n"
            "Или найдите трек по названию через кнопку «🔎 Поиск».",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=_main_keyboard(),
        )
        return
    await _handle_urls(message, urls[0], downloader)


async def _handle_urls(message: Message, url: str, downloader: Downloader) -> None:
    status_msg = await message.answer("🔍 Разбираю ссылку…")
    try:
        if message.bot:
            await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    except Exception:  # noqa: BLE001
        pass

    try:
        resolved = await downloader.resolve(url)
    except DownloaderError as exc:
        await _edit(status_msg, f"❌ {exc}")
        return
    except Exception as exc:  # noqa: BLE001
        log.exception("Ошибка разбора ссылки: %s", exc)
        await _edit(status_msg, "❌ Не удалось разобрать ссылку. Попробуйте позже.")
        return

    tracks = resolved.tracks
    if len(tracks) > 1:
        title = resolved.playlist_title or "Плейлист"
        await _send_playlist(
            message, downloader, tracks, title,
            cover_url=resolved.playlist_artwork, status_msg=status_msg,
        )
    else:
        await _send_single(message, status_msg, downloader, tracks[0])


async def _send_single(
    message: Message, status_msg: Message, downloader: Downloader, track
) -> None:
    await _edit(status_msg, f"⬇️ Скачиваю: <b>{_esc(track.display_name)}</b>…")
    try:
        if message.bot:
            await message.bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_VOICE)
    except Exception:  # noqa: BLE001
        pass

    try:
        downloaded = await downloader.download_track(track)
    except DRMProtectedError as exc:
        await _drm_fallback(message, status_msg, downloader, track, str(exc))
        return
    except FileTooBigError as exc:
        await _edit(status_msg, f"📦 {exc}")
        return
    except TooLongError as exc:
        await _edit(status_msg, f"⏱ {exc}")
        return
    except GeoBlockedError as exc:
        await _edit(status_msg, f"🌍 {exc}")
        return
    except DownloaderError as exc:
        await _edit(status_msg, f"❌ {exc}")
        return
    except Exception as exc:  # noqa: BLE001
        log.exception("Ошибка загрузки: %s", exc)
        await _edit(status_msg, "❌ Не удалось скачать трек.")
        return

    try:
        thumb = await _make_thumbnail(downloader, downloaded.artwork_url)
        await _deliver(message, downloaded, thumb)
        await _edit(status_msg, f"✅ Готово: {_esc(downloaded.artist)} — {_esc(downloaded.title)}")
    finally:
        downloader.release(downloaded)


async def _drm_fallback(
    message: Message, status_msg: Message, downloader: Downloader, track, reason: str
) -> None:
    """Трек под DRM — ищем ту же песню на других источниках и скачиваем там."""
    query = f"{track.uploader} {track.title}".strip() if track.uploader else track.title
    await _edit(
        status_msg,
        f"🔒 {_esc(reason)}\n\n🔎 Ищу «<b>{_esc(query)}</b>» на других источниках…",
    )
    try:
        downloaded, candidates = await downloader.find_alternative(
            query, expected_duration=track.duration
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("Ошибка альтернативного поиска: %s", exc)
        await _edit(status_msg, f"🔒 {_esc(reason)}\n\n❌ Поиск на других источниках не удался.")
        return

    if downloaded is not None:
        try:
            downloader.apply_source_metadata(downloaded, track)
            thumb = await _make_thumbnail(downloader, downloaded.artwork_url)
            await _deliver(message, downloaded, thumb)
            await _edit(
                status_msg,
                f"✅ {_esc(downloaded.artist)} — {_esc(downloaded.title)}",
            )
        finally:
            downloader.release(downloaded)
        return

    # не смогли скачать — показываем список и даём выбрать вручную
    if candidates:
        _put_session(_user_key(message), SearchSession(results=candidates))
        await _edit(
            status_msg,
            f"🔒 {_esc(reason)}\n\n"
            "Автоматически скачать с других источников не вышло, но вот что нашлось. "
            "Выберите вариант:",
            reply_markup=_search_results_keyboard(candidates),
        )
    else:
        await _edit(
            status_msg,
            f"🔒 {_esc(reason)}\n\n"
            "На других источниках тоже ничего не нашлось. Попробуйте поиск по названию: /search",
        )


ALBUM_MAX_ITEMS = 10          # лимит Telegram: 2..10 элементов в альбоме
ALBUM_MAX_BYTES = 45 * 1024 * 1024  # запас от фактического лимита ~50 МБ на альбом
THUMB_MAX_SIDE = 320          # требования Telegram к thumbnail: JPEG, <=200kB, <=320px


async def _make_thumbnail(downloader: Downloader, url: str | None) -> Path | None:
    """Готовит миниатюру обложки (JPEG, <=200 КБ, <=320px) для аудио-альбома Telegram."""
    if not url:
        return None
    thumb_dir = downloader.settings.download_dir / "thumbs"
    thumb_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(url.encode()).hexdigest()[:16]
    cached = thumb_dir / f"{key}.jpg"
    if cached.exists() and cached.stat().st_size > 0:
        return cached

    # SoundCloud отдаёт готовый квадрат 300x300: подменяем размер в URL
    small_url = re.sub(
        r"-(large|t500x500|original|small|crop|badge|t67x67|tiny|mini)(\.[a-zA-Z]+)$",
        r"-t300x300\2",
        url,
    )
    if small_url != url:
        small_url = re.sub(r"\.(png|jpg|jpeg)$", ".jpg", small_url)
        try:
            data = await downloader.fetch_bytes(small_url, timeout=15.0)
            if data and len(data) <= 200 * 1024 and data[:2] == b"\xff\xd8":
                cached.write_bytes(data)
                return cached
        except Exception:  # noqa: BLE001
            pass

    # иначе скачиваем оригинал и уменьшаем ffmpeg-ом
    try:
        data = await downloader.fetch_bytes(url, timeout=15.0)
        if not data:
            return None
        src = thumb_dir / f"{key}.src"
        src.write_bytes(data)
        ffmpeg = downloader.settings.ffmpeg
        if ffmpeg:
            proc = await asyncio.create_subprocess_exec(
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
                "-vf", f"scale={THUMB_MAX_SIDE}:{THUMB_MAX_SIDE}:force_original_aspect_ratio=decrease",
                "-frames:v", "1", "-q:v", "6", str(cached),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.communicate()
        src.unlink(missing_ok=True)
        if cached.exists() and 0 < cached.stat().st_size <= 200 * 1024:
            return cached
    except Exception as exc:  # noqa: BLE001
        log.debug("Миниатюра не сделана (%s): %s", url[:60], exc)
    return None


def _album_item(
    downloaded: DownloadedTrack, thumb: Path | None, caption: str | None = None
) -> InputMediaAudio:
    return InputMediaAudio(
        media=FSInputFile(
            downloaded.path,
            filename=f"{_safe_filename(downloaded.artist)} - {_safe_filename(downloaded.title)}.mp3",
        ),
        thumbnail=FSInputFile(thumb) if thumb else None,
        caption=caption,
        parse_mode=ParseMode.HTML if caption else None,
        duration=int(downloaded.duration) if downloaded.duration else None,
        performer=downloaded.artist or None,
        title=downloaded.title or None,
    )


async def _send_albums(
    message: Message,
    downloader: Downloader,
    items: list[tuple[DownloadedTrack, Path | None]],
    first_caption: str | None = None,
) -> int:
    """Отправляет треки альбомами по 10. Возвращает число успешно отправленных."""
    sent = 0
    batch: list[tuple[DownloadedTrack, Path | None]] = []
    batch_bytes = 0
    caption_pending = first_caption

    async def flush() -> int:
        nonlocal batch, batch_bytes, sent, caption_pending
        if not batch:
            return 0
        caption = caption_pending
        caption_pending = None
        count = 0
        if len(batch) == 1:
            d, thumb = batch[0]
            try:
                await _deliver(message, d, thumb, caption=caption)
                count = 1
            except Exception as exc:  # noqa: BLE001
                log.warning("Не удалось отправить %s: %s", d.title, exc)
        else:
            media = [
                _album_item(d, thumb, caption=caption if i == 0 else None)
                for i, (d, thumb) in enumerate(batch)
            ]
            try:
                await message.answer_media_group(media)
                count = len(batch)
            except Exception as exc:  # noqa: BLE001
                log.warning("Альбом не отправился (%s), отправляю по одному", exc)
                for d, thumb in batch:
                    try:
                        await _deliver(message, d, thumb)
                        count += 1
                    except Exception as exc2:  # noqa: BLE001
                        log.warning("Не удалось отправить %s: %s", d.title, exc2)
                    await asyncio.sleep(0.3)
        sent += count
        batch = []
        batch_bytes = 0
        return count

    for d, thumb in items:
        if len(batch) >= ALBUM_MAX_ITEMS or (
            batch and batch_bytes + d.size > ALBUM_MAX_BYTES
        ):
            await flush()
        batch.append((d, thumb))
        batch_bytes += d.size
    await flush()
    return sent


async def _send_playlist(
    message: Message,
    downloader: Downloader,
    tracks: list,
    title: str,
    cover_url: str | None = None,
    status_msg: Message | None = None,
) -> None:
    """Скачивает весь плейлист и присылает его альбомами по 10 (с обложками треков)."""
    total = len(tracks)
    status = status_msg or await message.answer(f"📦 <b>{_esc(title)}</b> — {total} трек(ов)")
    await _edit(status, f"📦 <b>{_esc(title)}</b> — {total} трек(ов)\n⬇️ 0/{total}")

    # обложка плейлиста — для треков без собственной обложки
    cover_thumb = await _make_thumbnail(downloader, cover_url) if cover_url else None

    sent = 0
    failed: list[str] = []
    done = 0
    sem = asyncio.Semaphore(downloader.settings.concurrency)
    first_caption: str | None = f"📦 <b>{_esc(title)}</b> — {total} трек(ов)"

    # Качаем и сразу отправляем блоками по 10 — в порядке плейлиста
    for start in range(0, total, ALBUM_MAX_ITEMS):
        chunk = tracks[start:start + ALBUM_MAX_ITEMS]

        async def worker(track):
            nonlocal done
            async with sem:
                try:
                    return await downloader.download_track_or_alternative(track)
                except DownloaderError as exc:
                    log.info("Плейлист: «%s» пропущен: %s", track.title, exc)
                except Exception as exc:  # noqa: BLE001
                    log.warning("Плейлист: «%s» упал: %s", track.title, exc)
                finally:
                    done += 1
                return None

        results = await asyncio.gather(*(worker(t) for t in chunk))
        items: list[tuple[DownloadedTrack, Path | None]] = []
        try:
            for track, d in zip(chunk, results):
                if d is None:
                    failed.append(track.title if track.title and track.title != "Без названия" else "трек")
                    continue
                thumb = await _make_thumbnail(downloader, d.artwork_url) or cover_thumb
                items.append((d, thumb))
            if items:
                sent += await _send_albums(
                    message, downloader, items, first_caption=first_caption
                )
                first_caption = None
        finally:
            for d in results:
                if d is not None:
                    downloader.release(d)
        await _edit(status, f"📦 <b>{_esc(title)}</b> — {total} трек(ов)\n⬇️ {done}/{total}")

    if failed:
        short = ", ".join(failed[:5]) + ("…" if len(failed) > 5 else "")
        await _edit(
            status,
            f"📦 <b>{_esc(title)}</b> — {total} трек(ов)\n"
            f"✅ Отправлено: {sent}\n"
            f"❌ Не удалось: {len(failed)} ({_esc(short)})",
        )
    else:
        await _edit(
            status,
            f"📦 <b>{_esc(title)}</b> — {total} трек(ов)\n✅ Отправлено: {sent}",
        )


async def _deliver(
    message: Message,
    downloaded: DownloadedTrack,
    thumb: Path | None = None,
    caption: str | None = None,
) -> None:
    if caption is None:
        caption = f"<b>{_esc(downloaded.artist)}</b> — {_esc(downloaded.title)}"
        if downloaded.genre:
            caption += f"\n<i>#{_esc(downloaded.genre)}</i>"
        if downloaded.preview:
            caption += "\n⚠️ <i>Превью 30 секунд (полная версия не найдена)</i>"
        if downloaded.source and downloaded.source != "soundcloud":
            caption += f"\n<i>Источник: {SOURCE_EMOJI.get(downloaded.source, '')} {SOURCE_LABELS.get(downloaded.source, downloaded.source)}</i>"
        caption = caption[:1024]
    audio = FSInputFile(
        downloaded.path,
        filename=f"{_safe_filename(downloaded.artist)} - {_safe_filename(downloaded.title)}.mp3",
    )
    await message.answer_audio(
        audio,
        caption=caption,
        parse_mode=ParseMode.HTML,
        duration=int(downloaded.duration) if downloaded.duration else None,
        performer=downloaded.artist or None,
        title=downloaded.title or None,
        thumbnail=FSInputFile(thumb) if thumb else None,
    )


# ------------------------------------------------------------------ утилиты


async def _edit(msg: Message, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
    try:
        await msg.edit_text(
            text, parse_mode=ParseMode.HTML, disable_web_page_preview=True,
            reply_markup=reply_markup,
        )
    except Exception:  # noqa: BLE001
        try:
            await msg.edit_text(text[:4096])
        except Exception:  # noqa: BLE001
            pass


def _esc(text: str | None) -> str:
    if not text:
        return ""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


_BAD_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def _safe_filename(name: str | None) -> str:
    if not name:
        return "track"
    clean = _BAD_CHARS.sub("_", name).strip(" .")
    return (clean or "track")[:80]
