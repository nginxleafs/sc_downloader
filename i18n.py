"""Локализация пользовательских сообщений бота.

Все тексты, которые видит пользователь, лежат в ``CATALOG``: ключ → {язык: строка}.
Язык выбирается для каждого пользователя (см. storage.py) и по умолчанию берётся
из LANGUAGE в .env. Логи локализацией не занимаются — они остаются на одном языке.
"""
from __future__ import annotations

SUPPORTED_LANGUAGES: tuple[str, ...] = ("en", "ru")
DEFAULT_LANGUAGE = "en"
LANGUAGE_NAMES = {"en": "English", "ru": "Русский"}

CATALOG: dict[str, dict[str, str]] = {
    # ------------------------------------------------------------ общее
    "access_denied": {
        "ru": "⛔ Доступ ограничен.",
        "en": "⛔ Access denied.",
    },
    "internal_error": {
        "ru": "❌ Внутренняя ошибка. Попробуйте позже.",
        "en": "❌ Internal error. Please try again later.",
    },
    "internal_error_alert": {
        "ru": "❌ Внутренняя ошибка",
        "en": "❌ Internal error",
    },
    "unknown_command": {
        "ru": "Неизвестная команда. /help — справка",
        "en": "Unknown command. /help — help",
    },
    "search_button": {
        "ru": "🔎 Поиск по названию",
        "en": "🔎 Search by title",
    },
    "new_query_button": {
        "ru": "🔁 Другой запрос",
        "en": "🔁 New query",
    },
    "start_limits": {
        "ru": "Лимит: до {mb} МБ и {minutes} мин на трек.",
        "en": "Limit: up to {mb} MB and {minutes} min per track.",
    },
    "help_text": {
        "ru": (
            "🎧 <b>SoundCloud Downloader</b>\n\n"
            "Пришлите ссылку на трек с SoundCloud — я скачаю его и отправлю вам mp3.\n"
            "Если трек под DRM — бот сам поищет его на других источниках и скачает там.\n\n"
            "Что можно присылать:\n"
            "• <code>https://soundcloud.com/artist/track</code>\n"
            "• приватные ссылки с токеном <code>…/track/s-XXXX</code>\n"
            "• ссылки на плейлисты (<code>/sets/…</code>) — скачаю <b>все</b> треки и пришлю альбомами по 10\n\n"
            "🔎 <b>Поиск по названию</b> — просто напишите название трека и исполнителя, или нажмите «Поиск» / /search\n"
            "Команды: /search — поиск, /help — справка, /about — информация, /lang — язык"
        ),
        "en": (
            "🎧 <b>SoundCloud Downloader</b>\n\n"
            "Send a SoundCloud track link — I will download it and send you the mp3.\n"
            "If the track is DRM-protected, the bot will search for it on other sources and download it there.\n\n"
            "What you can send:\n"
            "• <code>https://soundcloud.com/artist/track</code>\n"
            "• private links with a token <code>…/track/s-XXXX</code>\n"
            "• playlist links (<code>/sets/…</code>) — I will download <b>all</b> tracks and send them in albums of 10\n\n"
            "🔎 <b>Search by title</b> — just type the track title and artist, or press «Search» / /search\n"
            "Commands: /search — search, /help — help, /about — info, /lang — language"
        ),
    },
    "about_text": {
        "ru": (
            "Бот принимает ссылки SoundCloud и отправляет mp3.\n"
            "Скачивание идёт через публичное API SoundCloud; если поток зашифрован (DRM) — "
            "бот сам ищет ту же песню на других источниках (SoundCloud-перезаливы, Audius, "
            "Rutube, Dailymotion, YouTube) и скачивает оттуда.\n\n"
            "Поиск по названию ищет сразу по Spotify, Deezer, Apple Music, SoundCloud, Audius, "
            "Rutube, Dailymotion и YouTube. Для каталогов (Spotify/Deezer/Apple Music) бот "
            "сначала пробует найти полную версию на скачиваемых источниках; если её нет — "
            "присылает 30-секундное превью и помечает его.\n\n"
            "Поиск по названию: /search или кнопка «Поиск»."
        ),
        "en": (
            "The bot accepts SoundCloud links and sends mp3 files.\n"
            "Downloads go through SoundCloud's public API; if a stream is encrypted (DRM), "
            "the bot searches for the same song on other sources (SoundCloud re-uploads, Audius, "
            "Rutube, Dailymotion, YouTube) and downloads it from there.\n\n"
            "Title search queries Spotify, Deezer, Apple Music, SoundCloud, Audius, Rutube, "
            "Dailymotion and YouTube at once. For catalogs (Spotify/Deezer/Apple Music) the bot "
            "first tries to find the full version on downloadable sources; if there is none, "
            "it sends a 30-second preview and marks it.\n\n"
            "Title search: /search or the «Search» button."
        ),
    },
    "lang_pick": {
        "ru": "Выберите язык:",
        "en": "Choose a language:",
    },
    "lang_changed": {
        "ru": "Язык переключён: {name}",
        "en": "Language switched: {name}",
    },
    # ------------------------------------------------------------ поиск
    "search_intro": {
        "ru": (
            "🔎 <b>Поиск музыки</b>\n\n"
            "Отправьте название трека и исполнителя (например: <i>Silva Bumpa Test Us</i>).\n"
            "Ищу на: {sources}.\n"
            "Потом выберите нужный вариант кнопкой.\n\n/start — отмена."
        ),
        "en": (
            "🔎 <b>Music search</b>\n\n"
            "Send the track title and artist (for example: <i>Silva Bumpa Test Us</i>).\n"
            "Searching on: {sources}.\n"
            "Then pick the variant you need with a button.\n\n/start — cancel."
        ),
    },
    "search_status": {
        "ru": (
            "🔎 Ищу: <b>{query}</b>\n"
            "Опрашиваю Spotify, Deezer, Apple Music, SoundCloud, Audius, Rutube, Dailymotion, YouTube…"
        ),
        "en": (
            "🔎 Searching: <b>{query}</b>\n"
            "Querying Spotify, Deezer, Apple Music, SoundCloud, Audius, Rutube, Dailymotion, YouTube…"
        ),
    },
    "search_failed": {
        "ru": "❌ Поиск не удался. Попробуйте позже.",
        "en": "❌ Search failed. Please try again later.",
    },
    "search_empty": {
        "ru": "😕 Ничего не нашлось. Попробуйте другой запрос.",
        "en": "😕 Nothing found. Try a different query.",
    },
    "search_found": {
        "ru": "🔎 Нашёл по запросу: <b>{query}</b>\n",
        "en": "🔎 Found for the query: <b>{query}</b>\n",
    },
    "search_pick_hint": {
        "ru": "\nНажмите на вариант ниже, чтобы скачать mp3.",
        "en": "\nTap an option below to download the mp3.",
    },
    "session_expired": {
        "ru": "⚠️ Список устарел. Запустите поиск заново: /search",
        "en": "⚠️ The list is outdated. Start the search again: /search",
    },
    "pick_downloading": {
        "ru": "⬇️ Ищу и скачиваю: <b>{title}</b> ({label})…",
        "en": "⬇️ Looking up and downloading: <b>{title}</b> ({label})…",
    },
    "pick_failed": {
        "ru": "❌ Не удалось скачать этот вариант. Попробуйте другой.",
        "en": "❌ Could not download this option. Try another one.",
    },
    "preview_note": {
        "ru": "\n⚠️ <i>Полная версия не нашлась — это 30-секундное превью.</i>",
        "en": "\n⚠️ <i>The full version was not found — this is a 30-second preview.</i>",
    },
    "done_with_source": {
        "ru": "✅ Готово: {artist} — {title}\n<i>Источник: {source}</i>{note}",
        "en": "✅ Done: {artist} — {title}\n<i>Source: {source}</i>{note}",
    },
    "done": {
        "ru": "✅ Готово: {artist} — {title}",
        "en": "✅ Done: {artist} — {title}",
    },
    # ------------------------------------------------------------ ссылки и одиночные треки
    "resolving": {
        "ru": "🔍 Разбираю ссылку…",
        "en": "🔍 Parsing the link…",
    },
    "resolve_failed": {
        "ru": "❌ Не удалось разобрать ссылку. Попробуйте позже.",
        "en": "❌ Could not parse the link. Please try again later.",
    },
    "downloading_track": {
        "ru": "⬇️ Скачиваю: <b>{name}</b>…",
        "en": "⬇️ Downloading: <b>{name}</b>…",
    },
    "download_failed": {
        "ru": "❌ Не удалось скачать трек.",
        "en": "❌ Could not download the track.",
    },
    "drm_searching": {
        "ru": "🔒 {reason}\n\n🔎 Ищу «<b>{query}</b>» на других источниках…",
        "en": "🔒 {reason}\n\n🔎 Searching «<b>{query}</b>» on other sources…",
    },
    "alt_search_failed": {
        "ru": "🔒 {reason}\n\n❌ Поиск на других источниках не удался.",
        "en": "🔒 {reason}\n\n❌ The search on other sources failed.",
    },
    "alt_candidates": {
        "ru": (
            "🔒 {reason}\n\n"
            "Автоматически скачать с других источников не вышло, но вот что нашлось. "
            "Выберите вариант:"
        ),
        "en": (
            "🔒 {reason}\n\n"
            "Could not download automatically from other sources, but here is what was found. "
            "Pick an option:"
        ),
    },
    "alt_none": {
        "ru": (
            "🔒 {reason}\n\n"
            "На других источниках тоже ничего не нашлось. Попробуйте поиск по названию: /search"
        ),
        "en": (
            "🔒 {reason}\n\n"
            "Nothing was found on other sources either. Try a title search: /search"
        ),
    },
    "file_too_big_prefix": {
        "ru": "📦 {reason}",
        "en": "📦 {reason}",
    },
    "too_long_prefix": {
        "ru": "⏱ {reason}",
        "en": "⏱ {reason}",
    },
    "geo_blocked_prefix": {
        "ru": "🌍 {reason}",
        "en": "🌍 {reason}",
    },
    "source_failed_prefix": {
        "ru": "❌ {label}: {reason}",
        "en": "❌ {label}: {reason}",
    },
    "error_prefix": {
        "ru": "❌ {reason}",
        "en": "❌ {reason}",
    },
    "source_line": {
        "ru": "<i>Источник: {source}</i>",
        "en": "<i>Source: {source}</i>",
    },
    "preview_caption": {
        "ru": "⚠️ <i>Превью 30 секунд (полная версия не найдена)</i>",
        "en": "⚠️ <i>30-second preview (full version not found)</i>",
    },
    "playlist_default_title": {
        "ru": "Плейлист",
        "en": "Playlist",
    },
    "untitled": {
        "ru": "Без названия",
        "en": "Untitled",
    },
    "track_word": {
        "ru": "трек",
        "en": "track",
    },
    # ------------------------------------------------------------ плейлисты
    "playlist_header": {
        "ru": "📦 <b>{title}</b>",
        "en": "📦 <b>{title}</b>",
    },
    "playlist_progress": {
        "ru": "📦 <b>{title}</b>\n⬇️ {done}/{total}",
        "en": "📦 <b>{title}</b>\n⬇️ {done}/{total}",
    },
    "playlist_sent_summary": {
        "ru": "📦 <b>{title}</b>\n✅ Отправлено: {sent} из {total}",
        "en": "📦 <b>{title}</b>\n✅ Sent: {sent} of {total}",
    },
    "playlist_partial_summary": {
        "ru": "📦 <b>{title}</b>\n✅ Отправлено: {sent} из {total}\n❌ Не удалось: {failed} ({names})",
        "en": "📦 <b>{title}</b>\n✅ Sent: {sent} of {total}\n❌ Failed: {failed} ({names})",
    },
    # ------------------------------------------------------------ ошибки загрузчика (errors.py)
    "err_not_a_link": {
        "ru": "Не вижу ссылку на SoundCloud.",
        "en": "I can't see a SoundCloud link.",
    },
    "err_empty_playlist": {
        "ru": "В плейлисте нет доступных треков.",
        "en": "The playlist has no available tracks.",
    },
    "err_unsupported_link": {
        "ru": "Эта ссылка SoundCloud не поддерживается.",
        "en": "This SoundCloud link is not supported.",
    },
    "err_user_profile": {
        "ru": "Ссылки на профиль пока не поддерживаются — пришлите ссылку на трек или плейлист.",
        "en": "Profile links are not supported yet — send a track or playlist link.",
    },
    "err_geo_blocked": {
        "ru": "Трек недоступен для прослушивания.",
        "en": "The track is not available for listening.",
    },
    "err_too_long": {
        "ru": "Трек длиннее {minutes} мин — такое не отправляю.",
        "en": "The track is longer than {minutes} min — I don't send such tracks.",
    },
    "err_drm": {
        "ru": "Трек отдаётся только в защищённом потоке (DRM) и не поддаётся обычному скачиванию.",
        "en": "The track is only served as a protected (DRM) stream and can't be downloaded normally.",
    },
    "err_no_streams": {
        "ru": "У трека нет доступных потоков.",
        "en": "The track has no available streams.",
    },
    "err_stream_failed": {
        "ru": "Не удалось скачать поток. {details}",
        "en": "Could not download the stream. {details}",
    },
    "err_ffmpeg_missing": {
        "ru": "ffmpeg не найден — нечем конвертировать в mp3.",
        "en": "ffmpeg not found — nothing to convert to mp3 with.",
    },
    "err_ffmpeg_missing_short": {
        "ru": "ffmpeg не найден.",
        "en": "ffmpeg not found.",
    },
    "err_ffmpeg_convert": {
        "ru": "ffmpeg не смог сконвертировать файл: {details}",
        "en": "ffmpeg could not convert the file: {details}",
    },
    "err_file_too_big": {
        "ru": "Файл {size} МБ больше лимита {limit} МБ.",
        "en": "The file is {size} MB, which is over the {limit} MB limit.",
    },
    "err_size_exceeded": {
        "ru": "Размер {size} превышает лимит {limit}",
        "en": "Size {size} exceeds the limit {limit}",
    },
    "err_not_found": {
        "ru": "Трек не найден — возможно, он удалён или ссылка неверна.",
        "en": "Track not found — it may have been removed or the link is wrong.",
    },
    "err_rate_limit": {
        "ru": "SoundCloud временно ограничил запросы. Попробуйте через минуту.",
        "en": "SoundCloud has temporarily limited requests. Try again in a minute.",
    },
    "err_sc_http": {
        "ru": "SoundCloud вернул ошибку {status}.",
        "en": "SoundCloud returned error {status}.",
    },
    "err_sc_connect": {
        "ru": "Не удалось связаться с SoundCloud: {details}",
        "en": "Could not reach SoundCloud: {details}",
    },
    "err_stream_rejected": {
        "ru": "SoundCloud отклонил запрос ссылки на поток (доступ ограничен).",
        "en": "SoundCloud rejected the stream link request (access restricted).",
    },
    "err_stream_gone": {
        "ru": "Поток больше недоступен — попробуйте ещё раз.",
        "en": "The stream is no longer available — please try again.",
    },
    "err_no_stream_url": {
        "ru": "SoundCloud не выдал ссылку на поток.",
        "en": "SoundCloud did not return a stream link.",
    },
    "err_sc_search": {
        "ru": "Поиск SoundCloud недоступен: {details}",
        "en": "SoundCloud search is unavailable: {details}",
    },
    "err_catalog_no_preview": {
        "ru": "{label}: полная версия не найдена, а превью недоступно.",
        "en": "{label}: the full version was not found and no preview is available.",
    },
    "err_no_mp3": {
        "ru": "{label}: не удалось получить mp3.",
        "en": "{label}: could not get an mp3.",
    },
    "err_stream_drm_short": {
        "ru": "Поток недоступен (DRM).",
        "en": "The stream is unavailable (DRM).",
    },
    "err_preview_too_big": {
        "ru": "Превью больше лимита файла.",
        "en": "The preview is larger than the file size limit.",
    },
    "err_download_stream": {
        "ru": "Не удалось скачать поток: {details}",
        "en": "Could not download the stream: {details}",
    },
    "err_ytdlp_login": {
        "ru": "источник требует вход/куки (YouTube); попробуйте другой вариант.",
        "en": "the source requires login/cookies (YouTube); try another option.",
    },
    "err_ytdlp_unsupported": {
        "ru": "yt-dlp не поддерживает эту ссылку.",
        "en": "yt-dlp does not support this link.",
    },
}


def normalize_language(lang: str | None) -> str:
    """Приводит код языка к поддерживаемому (ru/en), иначе — язык по умолчанию."""
    code = (lang or "").strip().lower()[:2]
    return code if code in SUPPORTED_LANGUAGES else DEFAULT_LANGUAGE


def t(key: str, lang: str | None = None, **params: object) -> str:
    """Текст сообщения на нужном языке. Неизвестный ключ возвращается как есть."""
    entry = CATALOG.get(key)
    if entry is None:
        return key
    text = entry.get(normalize_language(lang)) or entry[DEFAULT_LANGUAGE]
    return text.format(**params) if params else text
