# SoundCloud Downloader Bot

A Telegram bot built on **aiogram 3**. Send it a SoundCloud link (or a Spotify / Deezer / Apple Music link, or just a song title) and it sends back the track as an mp3 file.

## Quick start

1. Put your bot token into `.env`:
   ```
   BOT_TOKEN=123456:ABC-DEF...
   ```
2. Run from the project folder:
   ```bash
   .venv/bin/python main.py
   ```

That's all. Other settings (limits, proxy, etc.) are optional and described in `.env.example`.

## Usage

* **SoundCloud link** — a track, a playlist (`/sets/…`) or a private link with a token (`…/track/s-XXXX`).
* **Spotify, Deezer or Apple Music link** — a track, album or playlist (see below).
* **Plain text** — the bot searches for it immediately on all sources and shows the results as buttons.
* **Commands:** `/start` and `/help` (instructions), `/about` (info), `/lang` (change language).

## Language

The interface is available in English and Russian. The default language is set with `LANGUAGE` in `.env` (`en` or `ru`). Each user can change it with `/lang` (the «English» / «Русский» buttons); the choice is stored in `user_settings.json`. All user-facing texts live in `i18n.py`. Console logs are always in English.

## Tests

```bash
uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

The tests do not hit the network: the HTTP client and the SoundCloud API are replaced with fakes from `tests/conftest.py`.

## Playlists

A SoundCloud playlist (`/sets/…`) is downloaded **in full**. In its resolve response SoundCloud often returns tracks as stubs (only `id`, no title/author/streams). The bot loads them in batches (`tracks?ids=…`) and restores the original playlist order.

* Every track that is DRM-protected is automatically replaced by an alternative from other sources (title, artist and cover still come from SoundCloud).
* Tracks are sent as **Telegram albums of 10** (the Bot API limit), in the original order.
* If there are fewer than two tracks, they are sent as regular audio messages.
* Each track in an album gets its own thumbnail (the track cover, scaled to a 320 px JPEG); tracks without a cover use the playlist cover.
* Progress is shown in a single message with a bar, for example `🟩🟩🟩⬜⬜⬜⬜⬜⬜⬜ 3/10`. It is removed when the playlist is done. A summary is sent only if some tracks could not be delivered.
* A single track is delivered as just the audio message; the status message is removed.
* The track limit is set by `MAX_PLAYLIST_TRACKS` (default 0 — all tracks).

## Spotify, Deezer, Apple Music

The bot accepts links to a track, an album or a playlist from Spotify, Deezer and Apple Music (`catalog.py`). These services' files are not downloaded directly. The bot gets the track list (title, artist, duration) and, for each track, searches for a downloadable version on other sources, using the same logic as for DRM-protected SoundCloud tracks. If no version is found, the track is skipped and listed as failed in the summary.

* **Spotify:** data comes from the embed page. Playlists are limited to what the embed page returns (usually about 50–100 tracks). The Web API with the anonymous token answers `429`, so it is not used.
* **Deezer:** public API; albums and playlists are read in full (with pagination).
* **Apple Music:** through the iTunes Lookup API — tracks and albums, including a single track inside an album (`?i=`). Apple Music playlists are not supported.

`MAX_PLAYLIST_TRACKS` applies here too. The quality of the match depends on the search: the version is chosen by title and duration, so a different recording can occasionally be picked.

## How SoundCloud restrictions are handled

SoundCloud sometimes limits downloads: some tracks are served only as DRM streams (`cbc-encrypted-hls` / `ctr-encrypted-hls`), and the browser `client_id` can be revoked. The bot handles this as follows:

* **client_id pool.** `ClientIdPool` finds a fresh `client_id` in the JS scripts of soundcloud.com, caches it on disk, adds public fallback ids (including the mobile app id) and the ids set via `SC_CLIENT_ID` / `SC_EXTRA_CLIENT_IDS`. Rejected ids (401/403) are dropped, working ones are remembered and moved to the front of the queue.
* **Client choice per track.** `SoundCloud._collect_streams` checks the transcodings for each track. If the current id only returns DRM, it tries the other ids from the pool until it gets a regular HLS/MP3 stream (`aac_160k`, `aac_96k`, `abr_sq`, …). The working id is remembered for the stream-URL request.
* **Own HLS client.** `hls.py` parses m3u8 playlists itself (including master playlists, `EXT-X-MAP` and AES-128) and downloads segments in parallel. Progressive streams are downloaded in one request.
* **Retries and 429.** `net.py` retries requests, honours `Retry-After`, rotates the User-Agent for each request and backs off exponentially. `PROXY` is used when set.
* **Cache and fast re-sending.** Downloaded tracks are kept in `.cache/tracks` (limit `CACHE_MAX_MB`, 2048 MB by default; old files are removed). Links and playlists are cached in `.cache/links` (15-minute TTL), so repeating the same link does not contact SoundCloud. After the first send, the bot stores the Telegram `file_id` and reuses it next time, so the file is not uploaded again. If a `file_id` has expired, the file is re-sent and the id is updated.
* **DRM → other source (automatic).** If a SoundCloud track is still only available as DRM, `Downloader.find_alternative` searches for the same song by "artist + title" on SoundCloud re-uploads, Rutube, Dailymotion and YouTube (`sources.py`), picks the best match by title and duration, and downloads it. If that fails, the bot shows the candidates as buttons.
* **Conversion to mp3.** ffmpeg re-encodes the stream to mp3 at 192 kbps; mutagen writes the ID3 tags (title, artist, genre, link) and the cover.

## Search by text

Just type a track title and artist. The bot searches **Spotify, Deezer, Apple Music (iTunes), SoundCloud, Audius, Rutube, Dailymotion and YouTube** in parallel and shows the results as buttons: "emoji · title · duration · source".

Pressing a result button:

* **Downloadable sources** (SoundCloud, Audius, Rutube, Dailymotion, YouTube) are downloaded directly: SoundCloud through the bot's HLS client, Audius directly (usually 320 kbps), the others through `yt-dlp` with mp3 post-processing.
* **Catalogs** (Spotify, Deezer, Apple Music) do not provide a full stream without authorisation, so the bot first searches for the full version by "artist + title" on downloadable sources and sends it. If the full version is not found anywhere, it sends a **30-second preview** marked in the caption ("⚠️ 30-second preview").
* On server IPs YouTube sometimes asks to "confirm you're not a bot". In that case set `YTDLP_COOKIES=/path/to/cookies.txt` in `.env` (cookies exported from the browser in Netscape format).

Spotify search uses a public anonymous token that the bot takes from the embed page automatically. Downloading from Spotify itself is not possible (DRM); the catalog is used for accurate titles/artists and previews.

## Project structure

| File | Purpose |
|------|---------|
| `main.py` | startup, polling, dependency registration, bot command menu |
| `handlers.py` | aiogram handlers: links, text search, /start, /help, /about, /lang |
| `downloader.py` | orchestration: resolve → stream → download → mp3 → tags; search and DRM fallback |
| `catalog.py` | Spotify / Deezer / Apple Music links: parsing and track lists |
| `soundcloud.py` | API v2 client, client_id pool, stream selection, track search |
| `sources.py` | search and download: Spotify, Deezer, iTunes, Audius, Rutube, Dailymotion, YouTube |
| `hls.py` | HLS download (segments, AES-128) and direct files |
| `net.py` | aiohttp client with retries, proxy, streamed download with a size limit |
| `cache.py` | disk cache of tracks, `telegram_file_id` and "link → metadata" cache |
| `storage.py` | per-user settings (language) in `user_settings.json` |
| `i18n.py` | all user-facing texts (English and Russian) |
| `tags.py` | writing ID3 tags and cover art with mutagen |
| `models.py` | shared dataclasses (`DownloadedTrack`) |
| `config.py` | settings from `.env` |
| `errors.py` | errors with user-facing messages (i18n keys) |

## Requirements

* Python 3.10+ (the project already has a `.venv` with aiogram, aiohttp, mutagen, cryptography)
* `ffmpeg` in PATH (for mp3)

---

# SoundCloud Downloader Bot (по-русски)

Telegram-бот на **aiogram 3**. Пришлите ссылку SoundCloud (или ссылку Spotify / Deezer / Apple Music, либо просто название песни) — и бот пришлёт трек mp3-файлом.

## Запуск

1. Впишите токен бота в `.env`:
   ```
   BOT_TOKEN=123456:ABC-DEF...
   ```
2. Запустите из папки проекта:
   ```bash
   .venv/bin/python main.py
   ```

Всё. Остальные настройки (лимиты, прокси и т.п.) опциональны и описаны в `.env.example`.

## Как пользоваться

* **Ссылка SoundCloud** — трек, плейлист (`/sets/…`) или приватная ссылка с токеном (`…/track/s-XXXX`).
* **Ссылка Spotify, Deezer или Apple Music** — трек, альбом или плейлист (см. ниже).
* **Обычный текст** — бот сразу ищет по нему на всех источниках и показывает результаты кнопками.
* **Команды:** `/start` и `/help` (инструкция), `/about` (информация), `/lang` (смена языка).

## Язык

Интерфейс есть на английском и русском. Язык по умолчанию задаётся `LANGUAGE` в `.env` (`en` или `ru`). Каждый пользователь может сменить его командой `/lang` (кнопки «English» / «Русский»); выбор хранится в `user_settings.json`. Все тексты для пользователя лежат в `i18n.py`. Логи в консоли всегда на английском.

## Тесты

```bash
uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

Тесты не ходят в сеть: HTTP-клиент и SoundCloud API подменяются фейками из `tests/conftest.py`.

## Плейлисты

Ссылка на плейлист SoundCloud (`/sets/…`) скачивается **целиком**. SoundCloud в ответе на resolve часто отдаёт треки «заглушками» (только `id`, без названия, автора и потоков) — бот сам догружает их пачкой (`tracks?ids=…`) и восстанавливает порядок плейлиста.

* Каждый трек под DRM автоматически заменяется альтернативой с других источников (название, исполнитель и обложка берутся из SoundCloud).
* Треки присылаются **альбомами Telegram по 10** (лимит Bot API) в исходном порядке.
* Если треков меньше двух — присылаются обычными аудио-сообщениями.
* У каждого трека в альбоме своя миниатюра (обложка трека, уменьшенная до 320 px JPEG); для треков без обложки используется обложка плейлиста.
* Прогресс показывается одним сообщением с полосой, например `🟩🟩🟩⬜⬜⬜⬜⬜⬜⬜ 3/10`. По завершении сообщение убирается. Итог присылается только если какие-то треки не отправились.
* Одиночный трек присылается только аудио-сообщением; служебный статус удаляется.
* Лимит количества треков задаётся `MAX_PLAYLIST_TRACKS` (по умолчанию 0 — все).

## Spotify, Deezer, Apple Music

Бот принимает ссылки на трек, альбом и плейлист Spotify, Deezer и Apple Music (`catalog.py`). Файлы с этих сервисов напрямую не скачиваются. Бот получает список треков (название, исполнитель, длительность) и для каждого ищет скачиваемую версию на других источниках — той же логикой, что и для треков SoundCloud под DRM. Если версии нет, трек пропускается и попадает в итог как «не удалось».

* **Spotify:** данные берутся со страницы embed; плейлисты обрезаются тем, что она отдаёт (обычно около 50–100 треков). Web API с анонимным токеном отвечает `429`, поэтому не используется.
* **Deezer:** публичное API; альбомы и плейлисты читаются целиком (с пагинацией).
* **Apple Music:** через iTunes Lookup — треки и альбомы, в том числе один трек внутри альбома (`?i=`). Плейлисты Apple Music не поддерживаются.

Лимит `MAX_PLAYLIST_TRACKS` действует и здесь. Качество совпадения зависит от поиска: версия выбирается по названию и длительности, поэтому иногда может попасться другая запись.

## Как обходятся блокировки SoundCloud

SoundCloud периодически ограничивает скачивание: часть треков отдаётся только в DRM-потоках (`cbc-encrypted-hls` / `ctr-encrypted-hls`), а браузерный `client_id` может быть отозван. Бот справляется с этим так:

* **Пул client_id.** `ClientIdPool` находит свежий `client_id` в JS-скриптах soundcloud.com, кеширует его на диске, добавляет публичные запасные id (в том числе id мобильного приложения) и заданные через `SC_CLIENT_ID` / `SC_EXTRA_CLIENT_IDS`. Отклонённые id (401/403) отбрасываются, рабочие запоминаются и ставятся в начало очереди.
* **Выбор клиента под трек.** `SoundCloud._collect_streams` проверяет транскодинги трека. Если под текущим id есть только DRM, перебираются остальные id из пула, пока не найдётся обычный HLS/MP3 (`aac_160k`, `aac_96k`, `abr_sq`, …). Найденный id запоминается для запроса ссылки на поток.
* **Свой HLS-клиент.** `hls.py` сам разбирает m3u8 (включая master-плейлисты, `EXT-X-MAP` и AES-128) и качает сегменты параллельно; прямые (progressive) потоки скачиваются одним запросом.
* **Ретраи и 429.** `net.py` повторяет запросы с учётом `Retry-After`, меняет User-Agent на каждый запрос и делает экспоненциальную паузу. При необходимости используется `PROXY`.
* **Кеш и быстрая повторная отправка.** Скачанные треки лежат в `.cache/tracks` (лимит `CACHE_MAX_MB`, по умолчанию 2048 МБ, старые удаляются), ссылки и плейлисты — в `.cache/links` (TTL 15 минут), поэтому повторная ссылка не обращается к SoundCloud. После первой отправки бот запоминает Telegram `file_id` и в следующий раз отправляет аудио по нему без повторной загрузки. Если `file_id` устарел, файл отправляется заново и `file_id` обновляется.
* **DRM → другой источник (автоматически).** Если трек на SoundCloud всё же доступен только под DRM, `Downloader.find_alternative` ищет ту же песню по «исполнитель + название» на перезаливах SoundCloud, Rutube, Dailymotion и YouTube (`sources.py`), выбирает лучшее совпадение по названию и длительности и скачивает его. Если автоматически не вышло, бот показывает найденные варианты кнопками.
* **Конвертация в mp3.** ffmpeg перекодирует поток в mp3 192 kbps; mutagen записывает ID3-теги (название, исполнитель, жанр, ссылка) и обложку.

## Поиск по тексту

Просто напишите название трека и исполнителя. Бот параллельно ищет на **Spotify, Deezer, Apple Music (iTunes), SoundCloud, Audius, Rutube, Dailymotion и YouTube** и показывает результаты кнопками вида «эмодзи · название · длительность · источник».

Нажатие на кнопку:

* **Скачиваемые источники** (SoundCloud, Audius, Rutube, Dailymotion, YouTube) скачиваются сразу: SoundCloud нашим HLS-клиентом, Audius напрямую (обычно 320 kbps), остальные через `yt-dlp` с конвертацией в mp3.
* **Каталоги** (Spotify, Deezer, Apple Music) не дают полный поток без авторизации, поэтому бот сначала ищет полную версию по «исполнитель + название» на скачиваемых источниках и отдаёт её. Если полной версии нигде нет, присылается **30-секундное превью** с пометкой в подписи («⚠️ Превью 30 секунд»).
* YouTube на серверных IP иногда требует «подтвердите, что вы не бот». Тогда задайте в `.env` `YTDLP_COOKIES=/path/to/cookies.txt` (экспорт cookies из браузера в формате Netscape).

Поиск в Spotify использует публичный anonymous-токен, который бот сам берёт со страницы embed. Скачивание из Spotify невозможно (DRM); каталог нужен для точных названий и исполнителей и для превью.

## Структура

| Файл | Назначение |
|------|------------|
| `main.py` | запуск, polling, регистрация зависимостей, меню команд |
| `handlers.py` | хендлеры aiogram: ссылки, поиск по тексту, /start, /help, /about, /lang |
| `downloader.py` | оркестрация: resolve → поток → скачивание → mp3 → теги; поиск и подмена DRM |
| `catalog.py` | ссылки Spotify / Deezer / Apple Music: разбор и списки треков |
| `soundcloud.py` | клиент API v2, пул client_id, выбор потока, поиск треков |
| `sources.py` | поиск и скачивание: Spotify, Deezer, iTunes, Audius, Rutube, Dailymotion, YouTube |
| `hls.py` | скачивание HLS (сегменты, AES-128) и прямых файлов |
| `net.py` | aiohttp-клиент с ретраями, прокси, потоковым скачиванием с лимитом |
| `cache.py` | дисковый кеш треков, `telegram_file_id` и кеш «ссылка → метаданные» |
| `storage.py` | настройки пользователей (язык) в `user_settings.json` |
| `i18n.py` | все тексты для пользователя (английский и русский) |
| `tags.py` | запись ID3-тегов и обложки через mutagen |
| `models.py` | общие dataclass-ы (`DownloadedTrack`) |
| `config.py` | настройки из `.env` |
| `errors.py` | ошибки с сообщениями для пользователя (ключи i18n) |

## Требования

* Python 3.10+ (в проекте уже есть `.venv` с aiogram, aiohttp, mutagen, cryptography)
* `ffmpeg` в PATH (для mp3)
