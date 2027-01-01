"""Обработчики Telegram-бота (aiogram 3)."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from aiogram import F, Router
from aiogram.dispatcher.middlewares.base import BaseMiddleware
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaAudio,
    Message,
    TelegramObject,
)

from cache import key_for_sc_track
from catalog import CatalogTrack, find_catalog_link
from config import Settings
from downloader import Downloader
from errors import (
    DRMProtectedError,
    DownloaderError,
    FileTooBigError,
    GeoBlockedError,
    TooLongError,
    error_text,
)
from i18n import DEFAULT_LANGUAGE, LANGUAGE_NAMES, SUPPORTED_LANGUAGES, normalize_language, t
from storage import get_user_language, set_user_language
from models import DownloadedTrack
from soundcloud import extract_soundcloud_urls
from sources import SOURCE_EMOJI, SOURCE_LABELS, SearchResult

log = logging.getLogger(__name__)

router = Router(name="sc_downloader")

@dataclass
class SearchSession:
    """Последние результаты поиска пользователя (для кнопок скачивания)."""
    results: list[SearchResult] = field(default_factory=list)
    sid: str = field(default_factory=lambda: uuid.uuid4().hex[:8])


# Хранилище сессий поиска: ключ — chat_id:user_id
_SEARCH_SESSIONS: dict[str, SearchSession] = {}
_MAX_SEARCH_SESSIONS = 500


def _put_session(key: str, session: SearchSession) -> str:
    if len(_SEARCH_SESSIONS) >= _MAX_SEARCH_SESSIONS and key not in _SEARCH_SESSIONS:
        # выкидываем самую старую запись (dict сохраняет порядок вставки)
        _SEARCH_SESSIONS.pop(next(iter(_SEARCH_SESSIONS)), None)
    _SEARCH_SESSIONS[key] = session
    return session.sid


def _user_key(message_or_cb: Message | CallbackQuery) -> str:
    user_id = message_or_cb.from_user.id if message_or_cb.from_user else 0
    # у Message чат лежит в .chat, у CallbackQuery — в прикреплённом сообщении
    chat = getattr(message_or_cb, "chat", None)
    if chat is None:
        inner = getattr(message_or_cb, "message", None)
        chat = getattr(inner, "chat", None) if inner is not None else None
    chat_id = chat.id if chat else 0
    return f"{chat_id}:{user_id}"


# ------------------------------------------------------------------ middleware

class AccessMiddleware(BaseMiddleware):
    """Ограничение доступа по ALLOWED_USER_IDS и антиабуз по USER_COOLDOWN_SECONDS."""

    def __init__(self) -> None:
        self._last: dict[int, float] = {}

    async def __call__(self, handler, event: TelegramObject, data: dict) -> object:
        settings: Settings | None = data.get("settings")
        user = getattr(event, "from_user", None)
        if settings is None or user is None:
            data["lang"] = normalize_language(settings.language if settings else None)
            return await handler(event, data)

        lang = get_user_language(user.id, settings.language)
        data["lang"] = lang

        if settings.allowed_user_ids and user.id not in settings.allowed_user_ids:
            await self._notify(event, t("access_denied", lang))
            return None

        # Защита от спама временно отключена
        # cooldown = settings.user_cooldown
        # if cooldown and cooldown > 0:
        #     now = time.monotonic()
        #     last = self._last.get(user.id)
        #     if last is not None and now - last < cooldown:
        #         wait = int(cooldown - (now - last)) + 1
        #         await self._notify(event, f"⏳ Слишком часто. Подождите {wait} с.")
        #         return None
        #     self._last[user.id] = now
        #     if len(self._last) > 5000:
        #         cutoff = now - 3600
        #         self._last = {k: v for k, v in self._last.items() if v >= cutoff}
        return await handler(event, data)

    @staticmethod
    async def _notify(event: TelegramObject, text: str) -> None:
        try:
            if isinstance(event, CallbackQuery):
                await event.answer(text, show_alert=True)
            elif isinstance(event, Message):
                await event.answer(text)
        except Exception:  # noqa: BLE001
            pass


_access_middleware = AccessMiddleware()
router.message.middleware(_access_middleware)
router.callback_query.middleware(_access_middleware)


def _lang_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🇬🇧 English", callback_data="lang:en"),
                InlineKeyboardButton(text="🇷🇺 Русский", callback_data="lang:ru"),
            ]
        ]
    )


def _search_results_keyboard(
    results: list[SearchResult], sid: str, lang: str = DEFAULT_LANGUAGE
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for idx, r in enumerate(results):
        dur = f" · {int(r.duration // 60)}:{int(r.duration % 60):02d}" if r.duration else ""
        title = r.title.strip()
        if len(title) > 30:
            title = title[:29] + "…"
        source = SOURCE_LABELS.get(r.source, r.source)
        text = f"{r.emoji} {title}{dur} · {source}"
        rows.append([InlineKeyboardButton(text=text, callback_data=f"pick:{sid}:{idx}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ------------------------------------------------------------------ команды


@router.message(CommandStart())
async def cmd_start(message: Message, settings: Settings, state: FSMContext, lang: str) -> None:
    await state.clear()
    limits = t(
        "start_limits", lang,
        mb=settings.max_file_size // 1024 // 1024, minutes=settings.max_duration // 60,
    )
    await message.answer(
        t("help_text", lang) + f"\n\n{limits}",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


@router.message(Command("help"))
async def cmd_help(message: Message, state: FSMContext, lang: str) -> None:
    await state.clear()
    await message.answer(
        t("help_text", lang), parse_mode=ParseMode.HTML, disable_web_page_preview=True,
    )


@router.message(Command("about"))
async def cmd_about(message: Message, state: FSMContext, lang: str) -> None:
    await state.clear()
    await message.answer(
        t("about_text", lang),
        disable_web_page_preview=True,
    )


@router.message(Command("lang"))
async def cmd_lang(message: Message, state: FSMContext, lang: str) -> None:
    await state.clear()
    await message.answer(t("lang_pick", lang), reply_markup=_lang_keyboard())


@router.callback_query(F.data.startswith("lang:"))
async def cb_lang(cb: CallbackQuery, state: FSMContext) -> None:
    code = (cb.data or "").split(":", 1)[-1]
    if code not in SUPPORTED_LANGUAGES:
        await cb.answer()
        return
    lang = code
    set_user_language(cb.from_user.id, lang)
    await state.clear()
    text = t("lang_changed", lang, name=LANGUAGE_NAMES[lang])
    await cb.answer(text)
    if cb.message is not None:
        try:
            await cb.message.edit_text(text)
        except Exception:  # noqa: BLE001
            pass
    if cb.message is not None:
        await cb.message.answer(
            t("help_text", lang),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )


# ------------------------------------------------------------------ поиск


async def _do_search(message: Message, query: str, downloader: Downloader, lang: str) -> None:
    status = await message.answer(t("search_status", lang, query=_esc(query)))
    await _send_chat_action(message, ChatAction.TYPING)
    try:
        results = await downloader.search(query, limit=8)
    except Exception as exc:  # noqa: BLE001
        log.exception("Search error: %s", exc)
        await _edit(status, t("search_failed", lang))
        return

    if not results:
        await _edit(status, t("search_empty", lang))
        return

    sid = _put_session(_user_key(message), SearchSession(results=results))

    # список уже есть в виде кнопок — текст сообщения только заголовок
    await _edit(
        status,
        t("search_choose", lang),
        reply_markup=_search_results_keyboard(results, sid, lang),
    )


@router.callback_query(F.data.startswith("pick:"))
async def cb_pick(cb: CallbackQuery, downloader: Downloader, lang: str) -> None:
    await cb.answer()
    if cb.message is None:
        return
    key = _user_key(cb)
    session = _SEARCH_SESSIONS.get(key)
    parts = (cb.data or "").split(":", 2)
    if len(parts) != 3:
        return
    sid, idx_raw = parts[1], parts[2]
    try:
        idx = int(idx_raw)
    except ValueError:
        return
    if not session or session.sid != sid or idx < 0 or idx >= len(session.results):
        try:
            await cb.message.edit_text(t("session_expired", lang))
        except Exception:  # noqa: BLE001
            pass
        return
    result = session.results[idx]
    await _send_chat_action(cb.message, ChatAction.TYPING)
    status = await cb.message.answer(
        t("pick_downloading", lang, title=_clip_esc(result.title, 80), label=result.label)
    )
    await _send_chat_action(cb.message, ChatAction.UPLOAD_VOICE)
    try:
        downloaded = await downloader.download_external(result)
    except FileTooBigError as exc:
        await _edit(status, t("file_too_big_prefix", lang, reason=error_text(exc, lang)))
        return
    except DownloaderError as exc:
        await _edit(
            status,
            t("source_failed_prefix", lang, label=result.label, reason=error_text(exc, lang)),
        )
        return
    except Exception as exc:  # noqa: BLE001
        log.exception("Error downloading the selected result: %s", exc)
        await _edit(status, t("pick_failed", lang))
        return
    try:
        thumb = (
            None
            if downloaded.telegram_file_id
            else await _make_thumbnail(downloader, downloaded.artwork_url)
        )
        await _deliver(cb.message, downloaded, thumb, downloader=downloader, lang=lang)
        await _delete(status)
    finally:
        downloader.release(downloaded)


# ------------------------------------------------------------------ ссылки


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, downloader: Downloader, lang: str) -> None:
    text = (message.text or "").strip()
    if await _route_link(message, text, downloader, lang):
        return
    # не ссылка — считаем текст поисковым запросом и сразу ищем по нему
    if text:
        await _do_search(message, text, downloader, lang)


async def _route_link(message: Message, text: str, downloader: Downloader, lang: str) -> bool:
    """Если в тексте ссылка SoundCloud или каталога — обрабатывает её и возвращает True."""
    urls = extract_soundcloud_urls(text)
    if urls:
        await _handle_urls(message, urls[0], downloader, lang)
        return True
    if find_catalog_link(text) is not None:
        await _handle_catalog(message, text, downloader, lang)
        return True
    return False


async def _handle_catalog(message: Message, text: str, downloader: Downloader, lang: str) -> None:
    """Ссылка Spotify / Deezer / Apple Music: берём список треков и скачиваем каждый на других источниках."""
    link = find_catalog_link(text)
    if link is None:
        return
    status_msg = await message.answer(t("resolving", lang))
    await _send_chat_action(message, ChatAction.TYPING)
    try:
        collection = await downloader.resolve_catalog(link)
    except DownloaderError as exc:
        await _edit(status_msg, t("error_prefix", lang, reason=error_text(exc, lang)))
        return
    except Exception as exc:  # noqa: BLE001
        log.exception("Error parsing catalog link: %s", exc)
        await _edit(status_msg, t("resolve_failed", lang))
        return
    title = collection.title or t("playlist_default_title", lang)
    await _send_playlist(
        message, downloader, collection.tracks, title,
        cover_url=collection.artwork_url, status_msg=status_msg, lang=lang,
    )


async def _handle_urls(message: Message, url: str, downloader: Downloader, lang: str) -> None:
    # быстрый путь: ссылка и все её треки уже в кеше — без статус-сообщений и сети
    resolved = await downloader.cached_resolve(url)
    status_msg: Message | None = None
    if resolved is None:
        status_msg = await message.answer(t("resolving", lang))
        await _send_chat_action(message, ChatAction.TYPING)
        try:
            resolved = await downloader.resolve(url)
        except DownloaderError as exc:
            await _edit(status_msg, t("error_prefix", lang, reason=error_text(exc, lang)))
            return
        except Exception as exc:  # noqa: BLE001
            log.exception("Error parsing link: %s", exc)
            await _edit(status_msg, t("resolve_failed", lang))
            return

    tracks = resolved.tracks
    if len(tracks) > 1:
        title = resolved.playlist_title or t("playlist_default_title", lang)
        await _send_playlist(
            message, downloader, tracks, title,
            cover_url=resolved.playlist_artwork, status_msg=status_msg, lang=lang,
        )
    else:
        await _send_single(message, status_msg, downloader, tracks[0], lang)


async def _send_single(
    message: Message, status_msg: Message | None, downloader: Downloader, track, lang: str
) -> None:
    await _edit(status_msg, t("downloading_track", lang, name=_esc(track.display_name)))
    await _send_chat_action(message, ChatAction.UPLOAD_VOICE)

    try:
        downloaded = await downloader.download_track(track)
    except DRMProtectedError as exc:
        await _drm_fallback(message, status_msg, downloader, track, error_text(exc, lang), lang)
        return
    except FileTooBigError as exc:
        await _edit(status_msg, t("file_too_big_prefix", lang, reason=error_text(exc, lang)))
        return
    except TooLongError as exc:
        await _edit(status_msg, t("too_long_prefix", lang, reason=error_text(exc, lang)))
        return
    except GeoBlockedError as exc:
        await _edit(status_msg, t("geo_blocked_prefix", lang, reason=error_text(exc, lang)))
        return
    except DownloaderError as exc:
        await _edit(status_msg, t("error_prefix", lang, reason=error_text(exc, lang)))
        return
    except Exception as exc:  # noqa: BLE001
        log.exception("Download error: %s", exc)
        await _edit(status_msg, t("download_failed", lang))
        return

    try:
        thumb = (
            None
            if downloaded.telegram_file_id
            else await _make_thumbnail(downloader, downloaded.artwork_url)
        )
        await _deliver(message, downloaded, thumb, downloader=downloader, lang=lang)
        await _delete(status_msg)
    finally:
        downloader.release(downloaded)


async def _drm_fallback(
    message: Message, status_msg: Message | None, downloader: Downloader, track, reason: str,
    lang: str,
) -> None:
    """Трек под DRM — ищем ту же песню на других источниках и скачиваем там."""
    query = f"{track.uploader} {track.title}".strip() if track.uploader else track.title
    await _edit(
        status_msg,
        t("drm_searching", lang, reason=_esc(reason), query=_esc(query)),
    )
    try:
        downloaded, candidates = await downloader.find_alternative(
            query, expected_duration=track.duration
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("Alternative search error: %s", exc)
        await _edit(status_msg, t("alt_search_failed", lang, reason=_esc(reason)))
        return

    if downloaded is not None:
        try:
            downloader.apply_source_metadata(downloaded, track)
            thumb = (
                None
                if downloaded.telegram_file_id
                else await _make_thumbnail(downloader, downloaded.artwork_url)
            )
            await _deliver(message, downloaded, thumb, downloader=downloader, lang=lang)
            await _delete(status_msg)
        finally:
            downloader.release(downloaded)
        return

    # не смогли скачать — показываем список и даём выбрать вручную
    if candidates:
        sid = _put_session(_user_key(message), SearchSession(results=candidates))
        await _edit(
            status_msg,
            t("alt_candidates", lang, reason=_esc(reason)),
            reply_markup=_search_results_keyboard(candidates, sid, lang),
        )
    else:
        await _edit(status_msg, t("alt_none", lang, reason=_esc(reason)))


ALBUM_MAX_ITEMS = 10          # лимит Telegram: 2..10 элементов в альбоме
PLAYLIST_TRACK_TIMEOUT = 90.0  # сек: сколько ждём один трек плейлиста (включая поиск замены)
ALBUM_MAX_BYTES = 45 * 1024 * 1024  # запас от фактического лимита ~50 МБ на альбом
THUMB_MAX_SIDE = 320          # требования Telegram к thumbnail: JPEG, <=200kB, <=320px
THUMB_MAX_AGE_DAYS = 7.0
THUMB_MAX_FILES = 1000

_last_thumb_prune = 0.0


def _prune_thumbs(thumb_dir: Path) -> None:
    """Раз в час чистит старые миниатюры: старше 7 дней или сверх 1000 файлов."""
    global _last_thumb_prune
    now = time.monotonic()
    if now - _last_thumb_prune < 3600.0:
        return
    _last_thumb_prune = now
    try:
        files = [p for p in thumb_dir.iterdir() if p.is_file()]
        cutoff = time.time() - THUMB_MAX_AGE_DAYS * 86400
        for p in files:
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink(missing_ok=True)
            except OSError:
                pass
        files = [p for p in files if p.exists()]
        if len(files) > THUMB_MAX_FILES:
            files.sort(key=lambda p: p.stat().st_mtime)
            for p in files[: len(files) - THUMB_MAX_FILES]:
                p.unlink(missing_ok=True)
    except OSError:
        pass


async def _make_thumbnail(downloader: Downloader, url: str | None) -> Path | None:
    """Готовит миниатюру обложки (JPEG, <=200 КБ, <=320px) для аудио-альбома Telegram."""
    if not url:
        return None
    thumb_dir = downloader.settings.download_dir / "thumbs"
    thumb_dir.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(_prune_thumbs, thumb_dir)
    key = hashlib.sha1(url.encode()).hexdigest()[:16]
    cached = thumb_dir / f"{key}.jpg"
    if cached.exists():
        try:
            if 0 < cached.stat().st_size <= 200 * 1024:
                return cached
        except OSError:
            pass
        cached.unlink(missing_ok=True)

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
                await asyncio.to_thread(cached.write_bytes, data)
                return cached
        except Exception:  # noqa: BLE001
            pass

    # иначе скачиваем оригинал и уменьшаем ffmpeg-ом
    src = thumb_dir / f"{key}.src"
    try:
        data = await downloader.fetch_bytes(url, timeout=15.0)
        if not data:
            return None
        await asyncio.to_thread(src.write_bytes, data)
        ffmpeg = downloader.settings.ffmpeg
        if ffmpeg:
            proc = await asyncio.create_subprocess_exec(
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
                "-vf", f"scale={THUMB_MAX_SIDE}:{THUMB_MAX_SIDE}:force_original_aspect_ratio=decrease",
                "-frames:v", "1", "-q:v", "6", str(cached),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.communicate()
        if cached.exists() and 0 < cached.stat().st_size <= 200 * 1024:
            return cached
        cached.unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001
        cached.unlink(missing_ok=True)
        log.debug("Thumbnail not created (%s): %s", url[:60], exc)
    finally:
        src.unlink(missing_ok=True)
    return None


def _remember_file_id(
    downloader: Downloader | None, downloaded: DownloadedTrack, sent: Message | None
) -> None:
    """Запоминает telegram_file_id отправленного аудио (в объекте и в кеше)."""
    audio = getattr(sent, "audio", None) if sent is not None else None
    file_id = getattr(audio, "file_id", None)
    if not file_id:
        return
    downloaded.telegram_file_id = file_id
    if downloader is not None and downloaded.cache_key:
        downloader.cache.set_file_id(downloaded.cache_key, file_id)


def _is_file_id_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in ("file_id", "file identifier", "file reference", "wrong remote file")
    )


def _album_item(downloaded: DownloadedTrack, thumb: Path | None) -> InputMediaAudio:
    if downloaded.telegram_file_id:
        # повторная отправка: Telegram отдаёт файл мгновенно по file_id
        return InputMediaAudio(media=downloaded.telegram_file_id)
    return InputMediaAudio(
        media=FSInputFile(
            downloaded.path,
            filename=f"{_safe_filename(downloaded.artist)} - {_safe_filename(downloaded.title)}.mp3",
        ),
        thumbnail=FSInputFile(thumb) if thumb else None,
        duration=int(downloaded.duration) if downloaded.duration else None,
        performer=downloaded.artist or None,
        title=downloaded.title or None,
    )


async def _send_albums(
    message: Message,
    downloader: Downloader,
    items: list[tuple[DownloadedTrack, Path | None]],
    lang: str | None = None,
    after_batch: Callable[[], Awaitable[None]] | None = None,
) -> int:
    """Отправляет треки альбомами по 10. Возвращает число успешно отправленных.

    ``after_batch`` вызывается после каждой отправленной части — так индикатор плейлиста
    всегда остаётся последним сообщением в чате.
    """
    sent = 0
    batch: list[tuple[DownloadedTrack, Path | None]] = []
    batch_bytes = 0

    async def flush() -> int:
        nonlocal batch, batch_bytes, sent
        if not batch:
            return 0
        count = 0
        if len(batch) == 1:
            d, thumb = batch[0]
            try:
                await _deliver(message, d, thumb, downloader=downloader, lang=lang)
                count = 1
            except Exception as exc:  # noqa: BLE001
                log.warning("Failed to send %s: %s", d.title, exc)
        else:
            media = [_album_item(d, thumb) for d, thumb in batch]
            try:
                messages = await message.answer_media_group(media)
                for (d, _thumb), msg in zip(batch, messages or []):
                    _remember_file_id(downloader, d, msg)
                count = len(batch)
            except Exception as exc:  # noqa: BLE001
                log.warning("Album not sent (%s), sending one by one", exc)
                for d, thumb in batch:
                    try:
                        await _deliver(message, d, thumb, downloader=downloader, lang=lang)
                        count += 1
                    except Exception as exc2:  # noqa: BLE001
                        log.warning("Failed to send %s: %s", d.title, exc2)
                    await asyncio.sleep(0.3)
        sent += count
        batch = []
        batch_bytes = 0
        if count and after_batch is not None:
            await after_batch()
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


def _progress_text(title: str, done: int, total: int, lang: str) -> str:
    """Индикатор плейлиста: полоса из 10 клеток и счётчик «скачано/всего»."""
    cells = 10
    filled = round(cells * done / total) if total else cells
    bar = "🟩" * filled + "⬜" * (cells - filled)
    return t("playlist_progress", lang, title=_esc(title), bar=bar, done=done, total=total)


async def _send_playlist(
    message: Message,
    downloader: Downloader,
    tracks: list,
    title: str,
    cover_url: str | None = None,
    status_msg: Message | None = None,
    lang: str = DEFAULT_LANGUAGE,
) -> None:
    """Скачивает весь плейлист и присылает его альбомами по 10 (с обложками треков)."""
    total = len(tracks)
    all_have_file_id = bool(tracks) and all(
        downloader.cache.has_file_id(key_for_sc_track(t.id)) for t in tracks
    )
    # всё уже в кеше с file_id — отправляем сразу, без статус-сообщения
    status: Message | None = status_msg
    if status is None and not all_have_file_id:
        status = await message.answer(t("playlist_header", lang, title=_esc(title)))
    await _edit(status, _progress_text(title, 0, total, lang))

    # обложка плейлиста — для треков без собственной обложки
    cover_thumb = (
        None
        if all_have_file_id
        else (await _make_thumbnail(downloader, cover_url) if cover_url else None)
    )

    sent = 0
    failed: list[str] = []
    done = 0
    last_edit = 0.0
    flush_task: asyncio.Task | None = None

    async def repost_progress() -> None:
        """Пересоздаёт индикатор внизу чата: после отправки альбома старый уже выше альбома."""
        nonlocal status
        if status is None:
            return
        cancel_flush()
        await _delete(status)
        try:
            status = await message.answer(
                _progress_text(title, done, total, lang),
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except Exception:  # noqa: BLE001
            status = None

    async def progress(force: bool = False) -> None:
        """Обновляет счётчик. Если обновление попало в паузу троттлинга, ставим отложенное —
        иначе последнее значение (например 67/67) потерялось бы."""
        nonlocal last_edit, flush_task
        if status is None:
            return
        now = time.monotonic()
        wait = 2.5 - (now - last_edit)
        if not force and wait > 0:
            if flush_task is None or flush_task.done():
                flush_task = asyncio.create_task(_flush_later(wait))
            return
        last_edit = now
        await _edit(status, _progress_text(title, done, total, lang))

    async def _flush_later(delay: float) -> None:
        await asyncio.sleep(delay)
        await progress(force=True)

    def cancel_flush() -> None:
        if flush_task is not None and not flush_task.done():
            flush_task.cancel()

    # не больше CONCURRENCY треков плейлиста одновременно (вместе с поиском замен и сетью)
    slots = asyncio.Semaphore(max(1, downloader.settings.concurrency))

    async def download_chunk(chunk: list) -> list[DownloadedTrack | None]:
        async def worker(track):
            nonlocal done
            try:
                async with slots:
                    if isinstance(track, CatalogTrack):
                        coro = downloader.download_catalog_track(track)
                    else:
                        coro = downloader.download_track_or_alternative(track)
                    # один «зависший» трек не должен держать весь альбом
                    return await asyncio.wait_for(coro, timeout=PLAYLIST_TRACK_TIMEOUT)
            except asyncio.TimeoutError:
                log.warning("Playlist: '%s' timed out after %.0f s", track.title, PLAYLIST_TRACK_TIMEOUT)
            except DownloaderError as exc:
                log.info("Playlist: '%s' skipped: %s", track.title, exc)
            except Exception as exc:  # noqa: BLE001
                log.warning("Playlist: '%s' crashed: %s", track.title, exc)
            finally:
                done += 1
                # счётчик в статус-баре растёт по мере скачивания (обновление троттлится в progress)
                await progress()
            return None

        return await asyncio.gather(*(worker(t) for t in chunk))

    # Конвейер: следующий блок из 10 качается, пока отправляется текущий альбом
    chunks = [tracks[i:i + ALBUM_MAX_ITEMS] for i in range(0, total, ALBUM_MAX_ITEMS)]
    next_task: asyncio.Task | None = (
        asyncio.create_task(download_chunk(chunks[0])) if chunks else None
    )
    try:
        for ci, chunk in enumerate(chunks):
            current_task = next_task
            next_task = (
                asyncio.create_task(download_chunk(chunks[ci + 1]))
                if ci + 1 < len(chunks)
                else None
            )
            await _send_chat_action(message, ChatAction.UPLOAD_VOICE)
            results = await current_task
            items: list[tuple[DownloadedTrack, Path | None]] = []
            try:
                for track, d in zip(chunk, results):
                    if d is None:
                        failed.append(
                            track.title
                            if track.title and track.title != "Без названия"
                            else t("track_word", lang)
                        )
                        continue
                    if d.telegram_file_id:
                        thumb = None
                    else:
                        thumb = await _make_thumbnail(downloader, d.artwork_url) or cover_thumb
                    items.append((d, thumb))
                if items:
                    sent += await _send_albums(
                        message, downloader, items, lang, after_batch=repost_progress
                    )
            finally:
                for d in results:
                    if d is not None:
                        downloader.release(d)

    finally:
        if next_task is not None and not next_task.done():
            next_task.cancel()
            try:
                await next_task
            except BaseException:  # noqa: BLE001
                pass

    # индикатор больше не нужен: убираем его; итог пишем только если что-то не отправилось
    cancel_flush()
    await _delete(status)
    if failed:
        short = ", ".join(failed[:5]) + ("…" if len(failed) > 5 else "")
        await message.answer(
            t(
                "playlist_partial_summary", lang,
                title=_esc(title), sent=sent, total=total,
                failed=len(failed), names=_esc(short),
            ),
            parse_mode=ParseMode.HTML,
        )


async def _deliver(
    message: Message,
    downloaded: DownloadedTrack,
    thumb: Path | None = None,
    caption: str | None = None,
    downloader: Downloader | None = None,
    lang: str | None = None,
) -> Message | None:
    if caption is None:
        caption = f"<b>{_esc(downloaded.artist)}</b> — {_esc(downloaded.title)}"
        if downloaded.genre:
            caption += f"\n<i>#{_esc(downloaded.genre)}</i>"
        if downloaded.preview:
            caption += "\n" + t("preview_caption", lang)
        if downloaded.source and downloaded.source != "soundcloud":
            source = f"{SOURCE_EMOJI.get(downloaded.source, '')} {SOURCE_LABELS.get(downloaded.source, downloaded.source)}"
            caption += "\n" + t("source_line", lang, source=source)
        caption = caption[:1024]

    if downloaded.telegram_file_id:
        try:
            sent = await message.answer_audio(
                downloaded.telegram_file_id,
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
        except TelegramAPIError as exc:
            if not _is_file_id_error(exc):
                raise
            log.warning("file_id rejected (%s), re-sending the file", exc)
        else:
            _remember_file_id(downloader, downloaded, sent)
            return sent

    audio = FSInputFile(
        downloaded.path,
        filename=f"{_safe_filename(downloaded.artist)} - {_safe_filename(downloaded.title)}.mp3",
    )
    sent = await message.answer_audio(
        audio,
        caption=caption,
        parse_mode=ParseMode.HTML,
        duration=int(downloaded.duration) if downloaded.duration else None,
        performer=downloaded.artist or None,
        title=downloaded.title or None,
        thumbnail=FSInputFile(thumb) if thumb else None,
    )
    _remember_file_id(downloader, downloaded, sent)
    return sent


# ------------------------------------------------------------------ утилиты


async def _send_chat_action(message: Message, action: ChatAction) -> None:
    try:
        if message.bot:
            await message.bot.send_chat_action(message.chat.id, action)
    except Exception:  # noqa: BLE001
        pass


async def _delete(msg: Message | None) -> None:
    """Убирает служебное сообщение (статус), когда результат уже отправлен."""
    if msg is None:
        return
    try:
        await msg.delete()
    except Exception:  # noqa: BLE001
        pass


async def _edit(msg: Message | None, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
    if msg is None:
        return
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


def _clip_esc(text: str | None, limit: int) -> str:
    """Обрезает текст ДО HTML-экранирования, чтобы не разрезать сущность (&amp; → &am)."""
    s = str(text or "")
    if len(s) > limit:
        s = s[: max(0, limit - 1)] + "…"
    return _esc(s)


_BAD_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def _safe_filename(name: str | None) -> str:
    if not name:
        return "track"
    clean = _BAD_CHARS.sub("_", name).strip(" .")
    return (clean or "track")[:80]


# ------------------------------------------------------------------ прочее


@router.message(F.text.startswith("/"))
async def on_unknown_command(message: Message, lang: str) -> None:
    """Любая неизвестная команда — регистрируется последней, после остальных команд."""
    await message.answer(t("unknown_command", lang))
