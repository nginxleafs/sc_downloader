# План исправления проекта SoundCloud Downloader

Документ содержит оценку состояния кода и пошаговый план исправлений.
Приоритеты: **P0** — ломает основную сценарий или видно пользователю (в т.ч. дефекты из скриншота);
**P1** — ошибки кода, которые проявляются в реальных ситуациях; **P2** — качество/сопровождение.

---

## 1. Оценка проекта (кратко)

Что сделано хорошо:

* Код разбит на понятные модули (`config`, `net`, `hls`, `soundcloud`, `downloader`, `sources`,
  `handlers`, `cache`, `models`, `errors`), у модулей есть докстринги и аннотации типов.
* Ошибки для пользователя вынесены в отдельные исключения (`errors.py`).
* Есть кеш, ретраи, пул `client_id`, разбор m3u8, конвертация через ffmpeg, ID3-теги через mutagen.
* Именование и структура читаемые, «магия» сведена к минимуму.

Что не так:

* **Нет ни одного теста.** Любая правка делается «на глазок»; часть багов (см. ниже) ловится
  автотестами за секунды.
* **Интерфейсные дефекты** (скриншот): заголовок плейлиста с количеством треков дублируется
  в статус-сообщении и в подписи первого альбома; в поиске не появляются результаты SoundCloud.
* **Несколько ошибок кода, которые падают или молча ломают функцию**: неимпортированное имя
  `DownloadFailedError` (`NameError`), нормализация поиска выбрасывает кириллицу, `IndexError` на
  пустом файле, проверка размера выполняется до вставки обложки, `EXT-X-BYTERANGE` в HLS
  разбирается, но не применяется, блокирующий `subprocess.run` в event loop и др.
* Местами код продублирован (`_embed_tags` в `downloader.py` и `_tag_mp3` в `sources.py`),
  есть мёртвый код (`_download_youtube`, пустой цикл в `_scrape_client_ids`).
* Кеш не ограничен по размеру по умолчанию (в проекте уже `.cache` на 5,4 ГБ).

---

## 2. Сводная таблица дефектов

| ID | Приоритет | Файл:строка | Суть | Как проявляется |
|----|-----------|-------------|------|-----------------|
| UI-1 | P0 | `handlers.py:575, 604-606, 500-542` | Заголовок плейлиста с количеством треков попадает и в статус-сообщение, и в подпись первого альбома; в статусе количество повторяется дважды («29 трек(ов)» и «Отправлено: 29») | Скриншот: «📦 Iruks — 29 трек(ов)» сверху и такая же подпись у альбома |
| UI-2 | P0 | `sources.py:238-266` | `_search_soundcloud` отбрасывает трек, если в ответе `search/tracks` нет пригодных транскодингов (`media.transcodings` пуст или только DRM/preview) | SoundCloud никогда не попадает в результаты `/search` |
| UI-3 | P0 | `soundcloud.py:344-349` | `build_track` вызывает `refresh_streams` только когда `track.streams` не пуст и **все** потоки DRM; при пустом списке потоков подбор `client_id` не запускается | Следствие UI-2: даже если SoundCloud-трек попал в поиск, он не скачается («нет доступных потоков») |
| UI-4 | P1 | `handlers.py:213-226` | `_esc(text)[:60]` — обрезка после HTML-экранирования разрезает сущность (`&amp;` → `&am`) | Telegram отвечает ошибкой парсинга; `_edit` молча уходит в fallback без разметки |
| UI-5 | P1 | `handlers.py:101-112, 243-283` | `callback_data="pick:{idx}"` привязан к индексу в текущей сессии; старая кнопка после нового поиска откроет трек из нового списка | Пользователь нажимает старую кнопку — скачивается не тот трек |
| UI-6 | P1 | `handlers.py:555-626` | В плейлисте нет `send_chat_action` во время скачивания/отправки; прогресс обновляется только после блока из 10 треков | Долгое «молчание» бота |
| C-1 | P0 | `soundcloud.py:24-31, 457` | `DownloadFailedError` не импортирован, но используется | `NameError` при ответе `404` на запрос ссылки на поток |
| C-2 | P0 | `sources.py:111-116` | `_norm` делает `encode("ascii","ignore")` — кириллица/любой не-латинский текст превращается в `""`; `score_result` возвращает 0.0, результат отфильтровывается (`< 0.45`) | Поиск по русскому названию/исполнителю ничего не находит (проверено: `score_result('Кино Группа крови', 'Группа крови') == 0.0`) |
| C-3 | P0 | `downloader.py:442-448` | `_looks_like_mp3` обращается к `head[1]` на файле короче 2 байт; ловится только `OSError` | `IndexError` на пустом/битом файле (проверено) вместо понятной ошибки |
| C-4 | P1 | `soundcloud.py:250-291` | Во второй попытке `resolve` `reset_discovery()` вызывается, но `tried` не очищается; новый набор id фильтруется как «уже пробовали» | Повторный перебор `client_id` фактически не работает |
| C-5 | P1 | `downloader.py:170-176` | Лимит размера проверяется до `_embed_tags` (обложка добавляется после проверки) | Готовый mp3 может превысить лимит/лимит Telegram |
| C-6 | P1 | `sources.py:799-805` | `_download_soundcloud` не вызывает `_tag_mp3` (ID3-теги не пишутся), размер проверяется после конвертации без тегов | Треки из поиска SoundCloud без тегов/обложки |
| C-7 | P1 | `hls.py:90-102, 198-206` | `#EXT-X-BYTERANGE` парсится, но `#range=len@off` в URL не используется при скачивании (фрагмент отбрасывается, Range-заголовок не шлётся) | Для таких плейлистов каждый «сегмент» — целый файл; склейка битая |
| C-8 | P1 | `hls.py:237-268, 204` | `_aes128_cbc_decrypt` использует блокирующий `subprocess.run` внутри корутины `fetch` | Заморозка event loop на время расшифровки |
| C-9 | P1 | `net.py:116`, `hls.py:145-164`, `sources.py:848-862` | Тело ответа читается целиком в память (`resp.read()`/`write_bytes`), лимит проверяется уже после скачивания | Большие файлы «съедают» RAM, превышение лимита обнаруживается в конце |
| C-10 | P1 | `sources.py:159-195` | `asyncio.gather` ждёт все источники без таймаута; yt-dlp-поиск (в треде) может висеть | Поиск зависает на медленном источнике |
| C-11 | P1 | `sources.py:365-383, 923-947` | `_ytdlp_search` не берёт `_ytdlp_lock` (в отличие от скачивания) | Параллельный запуск множества процессов yt-dlp |
| C-12 | P1 | `cache.py:77-109`, `config.py:115`, `.env.example` | `CACHE_MAX_MB` по умолчанию 0 (без лимита); в `.env.example` нет `CACHE_ENABLED`/`CACHE_MAX_MB`; запись меты неатомарна; tmp-имя `key.tmp` общее для конкурентных записей | Рост `.cache` без предела (5,4 ГБ уже), гонки при одновременной записи |
| C-13 | P2 | `handlers.py:574` + `downloader.py:63` | В `_send_playlist` свой семафор `concurrency`, плюс внутренний `Downloader._sem` — двойное ограничение | Ограничение параллельности умножается/дублируется |
| C-14 | P2 | `handlers.py:460-473` | `_make_thumbnail` при ошибке ffmpeg не удаляет `*.src` | Мусорные файлы в `downloads/thumbs` |
| C-15 | P2 | `main.py:47-88` | Нет обработчика `dp.errors` | Необработанное исключение оставляет сообщение «Разбираю ссылку…» навсегда |
| C-16 | P2 | `handlers.py:289-302` | Неизвестные команды (`/foo`) молча игнорируются | Нет ответа пользователю |
| C-17 | P2 | `sources.py:745-746`, `soundcloud.py:160-165` | Мёртвый код: `_download_youtube` не вызывается; пустой цикл `for m in ...: pass` | Зашумляет код |
| C-18 | P2 | `downloader.py:265-302`, `sources.py:950-979` | Дублирование записи ID3-тегов | Две версии логики, расхождения |
| C-19 | P2 | `requirements.txt` | Нет `cryptography` (приоритетный AES-декриптор), нет dev-зависимостей | Расшифровка AES только через openssl-сабпроцесс |
| C-20 | P2 | `README.md:48-49`, `net.py:46` | README обещает «ротацию User-Agent», по факту один UA на экземпляр `HttpClient` | Документация расходится с кодом |
| C-21 | P2 | Весь проект | Нет тестов и конфигурации линтера | Регрессии не ловятся |
| C-22 | P2 | `handlers.py` (все хендлеры) | Нет проверки доступа/антиабуза (любой пользователь Telegram, без cooldown) | Бот могут «выжать» посторонние |
| S-1 | P0 | `handlers.py:629-656` (`_deliver`), `cache.py`, `models.py` | При каждой отправке mp3 грузится в Telegram заново (`FSInputFile`), `file_id` из ответа Telegram не сохраняется | Даже закешированный трек отправляется секунды: узкое место — загрузка байтов в Bot API |
| S-2 | P0 | `downloader.py:106-142` (`resolve`), `soundcloud.py:344-349` | Кеш проверяется только в `download_track`, уже после `resolve`/`build_track`/`refresh_streams` (и `hydrate_tracks` для плейлистов) | Запросы к SoundCloud на каждый повторный запрос, хотя файл уже скачан |
| S-3 | P1 | `cache.py:51-59` (`get`) | Кеш-файл копируется в новую папку (`shutil.copyfile`) синхронно в event loop | Лишний ввод-вывод на каждый трек и блокировка цикла на время копии |
| S-4 | P1 | `handlers.py:428-476`, `601` | Миниатюра (сеть + ffmpeg) готовится даже для треков, которые можно отправить по `file_id` | Лишние сетевые запросы/задержки при отправке из кеша |
| S-5 | P1 | `handlers.py:578-612` | Плейлист обрабатывается блоками «скачали 10 → отправили → скачали следующие 10» без перекрытия | Паузы между альбомами; для кеша — неоправданная последовательность |
| S-6 | P2 | `handlers.py:305-331, 555-626` | Лишние сообщения/редактирования (`Разбираю ссылку…`, `Скачиваю…`, `_edit` после отправки) даже когда всё уже в кеше | Несколько лишних round-trip к Telegram (100–300 мс каждый) |

---

## 3. Пошаговый план исправлений

Порядок выбран так, чтобы сначала убрать видимое пользователю (скриншот) и падения, затем —
надёжность и ресурсы, затем — чистку и тесты.

### Этап 0. Подготовка (15–20 мин)

1. Создать каркас тестов (без него дальше не проверять правки):
   * `tests/__init__.py` (не обязателен), `tests/conftest.py`;
   * `pytest.ini` или секция `[tool.pytest.ini_options]` в `pyproject.toml`:
     ```ini
     [pytest]
     asyncio_mode = auto
     testpaths = tests
     ```
   * в `.venv` установить `pytest`, `pytest-asyncio` (dev-зависимости можно вынести в `requirements-dev.txt`).
2. Запустить существующий код хотя бы на импорт: `.venv/bin/python -c "import main, handlers, downloader, sources, soundcloud, hls, cache, config, net, models, errors"`.
3. Зафиксировать базовую линию: `.venv/bin/python -m compileall -q .` (должно быть без ошибок).

**Проверка этапа:** `pytest` запускается и собирает 0 тестов без ошибок импорта.

---

### Этап 1. Интерфейс — то, что видно на скриншоте (P0)

#### 1.1. Убрать дублирование заголовка плейлиста (UI-1)

Файл: `handlers.py`, функции `_send_playlist` (строки 555–626) и `_send_albums` (496–552).

Причина: `_send_playlist` передаёт `first_caption = f"📦 <b>{title}</b> — {total} трек(ов)"` в
`_send_albums`, а тот ставит её подписью первому элементу альбома. Плюс статус-сообщение уже
содержит «📦 Iruks — 29 трек(ов)» и в конце «✅ Отправлено: 29».

Что сделать:

1. Убрать `first_caption` из вызова `_send_albums` (строки 604–606) и сам параметр из
   `_send_albums`/`_album_item` (или передавать `None`). Заголовок плейлиста остаётся только в
   статус-сообщении.
2. Привести финальный текст статуса к одному упоминанию количества:
   ```python
   # было: "📦 <b>{title}</b> — {total} трек(ов)\n✅ Отправлено: {sent}"
   # стало:
   f"📦 <b>{_esc(title)}</b>\n✅ Отправлено: {sent} из {total}"
   ```
   (и аналогично ветку с ошибками: `✅ Отправлено: {sent} из {total}\n❌ Не удалось: {len(failed)} …`).
3. В промежуточном статусе (строка 566) оставить `"📦 <b>{title}</b>\n⬇️ 0/{total}"` — количество
   будет только в прогрессе.

**Проверка:** скачать плейлист из 2–3 треков: в чате одно сообщение-статус с итогом и альбом
без подписи «📦 … — N трек(ов)».

#### 1.2. Вернуть SoundCloud в результаты поиска (UI-2, UI-3)

Файлы: `sources.py:238-266` (`_search_soundcloud`), `soundcloud.py:344-349` (`build_track`),
`sources.py:788-821` (`_download_soundcloud`).

Причина: ответ `search/tracks` часто не содержит `media.transcodings` (или только DRM), а
`_search_soundcloud` безусловно отбрасывает такие треки:

```python
streams = _parse_transcodings(raw)
playable = [s for s in streams if not s.is_drm and not s.is_preview]
if not playable:
    continue          # ← отсюда «SoundCloud пропал из поиска»
```

Что сделать:

1. В `_search_soundcloud` не фильтровать по транскодингам. Достаточно отсеять явно
   недоступные: `raw.get("streamable") is False` или `raw.get("policy") == "BLOCK"`.
   Транскодинги (`streams`) оставить как есть — они пригодятся при скачивании.
2. В `SoundCloud.build_track` исправить условие на «нет ни одного пригодного потока»:
   ```python
   def _has_playable(streams) -> bool:
       return any(not s.is_drm and not s.is_preview for s in streams)

   async def build_track(self, data):
       track = self.make_track(data)
       if not _has_playable(track.streams):
           await self.refresh_streams(track)
       return track
   ```
   (то же условие использовать в `_search_soundcloud`, если там понадобится проверка).
3. В `_download_soundcloud` проверка уже есть (`if not any(not s.is_drm …)`) — после п. 2 она
   начнёт работать: `build_track` подберёт `client_id` с обычным потоком.
4. В `sources.search` при равном счёте SoundCloud уже не проигрывает (сортировка по
   `is_downloadable`), отдельно ничего менять не нужно.

**Проверка:** `/search` по латинскому и русскому запросу — в списке есть строки с «☁️ … (SoundCloud)»;
нажатие на такую строку скачивает трек (или показывает внятную ошибку, если реально DRM).

#### 1.3. Обрезка текста до экранирования (UI-4)

Файл: `handlers.py`, `_do_search` (строки 213–226) и `cb_pick` (строка 257).

Добавить helper рядом с `_esc`:

```python
def _clip_esc(text: str | None, limit: int) -> str:
    s = str(text or "")
    if len(s) > limit:
        s = s[: max(0, limit - 1)] + "…"
    return _esc(s)
```

Заменить `_esc(r.title)[:60]` → `_clip_esc(r.title, 60)`, `_esc(r.artist)[:30]` → `_clip_esc(r.artist, 30)`,
`_esc(result.title)[:80]` → `_clip_esc(result.title, 80)`. В `_esc`-вызовах, где нет обрезки,
оставить как есть.

**Проверка:** поиск по названию с `&` и `<` (например, «AC/DC & friends») — сообщение
отправляется с HTML-разметкой, без fallback и без «битых» сущностей.

#### 1.4. Защитить кнопки поиска от устаревших индексов (UI-5)

Файл: `handlers.py`.

1. В `SearchSession` добавить `sid: str` (строки 59–63) и генерировать его в `_put_session`
   (`uuid.uuid4().hex[:8]`).
2. В `_search_results_keyboard(results, sid)` формировать `callback_data=f"pick:{sid}:{idx}"`.
3. В `cb_pick`: парсить `cb.data.split(":", 2)`; если `session.sid != sid` или индекс вне
   диапазона — ответить «⚠️ Список устарел. Запустите поиск заново: /search» и выйти.
4. Обновить все места вызова `_search_results_keyboard` (`_do_search`, `_drm_fallback`) и
   `_put_session` (должен возвращать `sid`, если он генерируется там, либо генерировать до вызова).

**Проверка:** выполнить поиск A, затем поиск B, нажать кнопку из сообщения A — бот сообщает, что
список устарел, а не скачивает трек из B.

#### 1.5. Индикация работы в плейлисте и при выборе из поиска (UI-6)

Файл: `handlers.py`.

* В `_send_playlist`: перед обработкой каждого блока из 10 треков отправлять
  `await message.bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_VOICE)` (в `try/except`,
  как в `_send_single`).
* В `cb_pick`: перед `download_external` отправить `ChatAction.UPLOAD_VOICE` (и `TYPING` для поиска).
* Опционально: обновлять статус после каждого завершённого трека, а не блока:
  держать счётчик и вызывать `_edit` не чаще одного раза в 2–3 секунды (Telegram ограничивает
  частоту редактирований).

**Проверка:** визуально — у сообщения статуса появляется «печатает/отправляет файл».

---

### Этап 2. Критические ошибки кода (P0/P1)

#### 2.1. Импорт `DownloadFailedError` (C-1)

`soundcloud.py:24-31`: добавить `DownloadFailedError` в импорт из `errors`. **Проверка:** тест или
`python -c "import soundcloud"` + тест `get_stream_url` при 404 (мок HTTP) ожидает
`DownloadFailedError`, а не `NameError`.

#### 2.2. Нормализация поиска для кириллицы и других алфавитов (C-2)

`sources.py:111-116`:

```python
def _norm(text: str | None) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text).casefold()
    s = re.sub(r"[\W_]+", " ", s, flags=re.UNICODE).strip()
    return s
```

* Убедиться, что `score_result` работает на юникоде (он использует `difflib`/`in` — работает).
* Опционально (если нужны смешанные запросы «kino» ↔ «кино»): добавить небольшую таблицу
  транслитерации кириллицы и в `score_result` брать максимум из двух сравнений (оригинал и
  транслит). Таблицу положить рядом с `_norm`.
* Тест: `score_result("Кино Группа крови", "Группа крови", None, None) > 0.45`,
  `_norm("Кино — Группа крови") == "кино группа крови"`.

#### 2.3. `_looks_like_mp3` на коротких файлах (C-3)

`downloader.py:442-448`:

```python
def _looks_like_mp3(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(3)
    except OSError:
        return False
    if len(head) >= 3 and head == b"ID3":
        return True
    return len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0
```

Тест: пустой файл, файл из 1 байта, `b"ID3..."`, `b"\xff\xfb..."`, текст — без исключений.

#### 2.4. Повторный перебор `client_id` в `resolve` (C-4)

`soundcloud.py:250-291`: во второй попытке очищать `tried`:

```python
for attempt in range(2):
    if attempt:
        self.pool.reset_discovery()
        tried.clear()
    ids = await self.pool.all_ids(self.http)
    fresh = [x for x in ids if x not in tried]
    if not fresh:
        break
    ...
```

(и убрать `or ids`, из-за которого второй проход перебирал уже проверенные id). Покрыть тестом
с фейковыми пулом и HTTP: первый проход — все 401, после `reset_discovery` пул отдаёт новый id,
второй проход — 200.

#### 2.5. Проверка размера после записи тегов (C-5, C-6)

* `downloader.py:167-189` (`_download_track_inner`): перенести проверку `size > max_file_size`
  после `_embed_tags`, затем заново взять `size = mp3_path.stat().st_size` и собрать
  `DownloadedTrack`.
* `sources.py:788-821` (`_download_soundcloud`): добавить `await asyncio.to_thread(_tag_mp3, mp3, track.title, track.uploader, track.artwork_url)` перед проверкой размера (сейчас тегов нет вовсе).
* Проверить остальные пути (`_download_audius`, `_download_catalog`, `_download_ytdlp`): там
  размер уже считается после `_tag_mp3`/постпроцессора yt-dlp — оставить.

#### 2.6. HLS `EXT-X-BYTERANGE` (C-7)

`hls.py`:

1. В `HlsSegment` (строки 22–28) заменить строку-хак `#range=…` на поля:
   ```python
   range_offset: int | None = None
   range_length: int | None = None
   ```
2. В `parse_m3u8` (строки 90–102) заполнять эти поля из `#EXT-X-BYTERANGE`, а не дописывать
   фрагмент к URL. Учесть, что при отсутствии `@offset` смещение = конец предыдущего диапазона
   того же файла (хранить последний offset для URL).
3. В `fetch` (строки 198–206) собирать заголовки:
   ```python
   headers = dict(HLS_HEADERS)
   if seg.range_length:
       start = seg.range_offset or 0
       headers["Range"] = f"bytes={start}-{start + seg.range_length - 1}"
   body = await http.get_bytes(seg.url, headers=headers, timeout=max(http.timeout, 120.0))
   ```
4. Тест: плейлист с `#EXT-X-BYTERANGE` → проверяется, что в фейковый HTTP передан `Range`, и
   склейка содержит ровно нужные куски.

#### 2.7. Расшифровка AES без блокировки event loop (C-8)

`hls.py:237-268`: сделать функцию асинхронной (`async def _aes128_cbc_decrypt`), ветку `openssl`
переписать на `asyncio.create_subprocess_exec` с `communicate(input=data)` (openssl читает stdin
и пишет stdout); вызов в `fetch` — `body = await _aes128_cbc_decrypt(...)`. Ветку `cryptography`
оставить (CPU-нагрузка копеечная). Добавить `cryptography` в `requirements.txt` (C-19).

---

### Этап 3. Надёжность загрузки и ресурсы (P1)

#### 3.1. Потоковое скачивание с лимитом (C-9)

Добавить в `net.py` метод `download_to_file(url, dest, *, headers=None, max_size=None, timeout=None)`
с чтением `resp.content.iter_chunked(64 * 1024)`, записью во временный `.part` и проверкой лимита
на каждом чанке (и по `Content-Length`, если он есть). По ошибке удалять `.part`. Повторить
ретраи по статусам/сетевым ошибкам по аналогии с `request()`.

Заменить на него:

* `hls.py:145-164` (`download_file`);
* `sources.py:848-862` (`_http_download`).

Исключение о превышении размера перенести в `errors.py` (сейчас `DownloadSizeError` определён в
`hls.py`, а `FileTooBigError` — в `errors.py`; использовать одно).

#### 3.2. Таймауты и блокировка yt-dlp в поиске (C-10, C-11)

`sources.py:159-195` (`search`): обернуть каждый поисковый корутин в `asyncio.wait_for(..., timeout=...)`
(например, 15 с; для yt-dlp-поиска — 20 с), результат-исключение/таймаут отбрасывать как сейчас.

`sources.py:365-383` (`_search_youtube`): выполнять `_ytdlp_search` под `self._ytdlp_lock`:

```python
async with self._ytdlp_lock:
    entries = await asyncio.to_thread(self._ytdlp_search, query, 10)
```

#### 3.3. Кеш: лимит, атомарность, конфиг (C-12)

* `config.py:115`: значение по умолчанию для `CACHE_MAX_MB` сделать ненулевым (например, 2048).
* `.env.example`: добавить строки `CACHE_ENABLED=1` и `CACHE_MAX_MB=2048` с комментариями.
* `cache.py:77-109` (`put`): уникальное имя временного файла (`mp3.with_name(f"{key}.{uuid.uuid4().hex[:6]}.tmp")`),
  мета-json писать через tmp + `Path.replace`, чтобы не было частично записанных файлов.
* `Downloader.start` (`downloader.py:69-79`): вызывать `self.cache._prune()` (сделать метод
  публичным `prune()`), чтобы лимит применялся уже при старте, а не только после следующей записи.
* `cache.py:66-67` (`get`): `size` брать по фактическому `dest.stat().st_size`, а не из меты.

#### 3.4. Уборка временных файлов миниатюр (C-14)

`handlers.py:428-476` (`_make_thumbnail`): `src` удалять в `finally`; при неудаче ffmpeg удалять и
недописанный `cached`. Для директории `download_dir/thumbs` добавить ограничение (например,
удалять файлы старше 7 дней при старте или при превышении числа файлов).

#### 3.5. Двойной семафор в плейлисте (C-13)

`handlers.py:574`: убрать локальный `sem = asyncio.Semaphore(concurrency)` (или заменить на
`asyncio.Semaphore(1)` для ограничения отправки) — параллельность скачивания уже ограничена
`Downloader._sem` (`downloader.py:63`). Оставить `worker` без внешнего семафора.

#### 3.6. Глобальный обработчик ошибок (C-15)

`main.py`: зарегистрировать `@dp.errors()` (импорт `ErrorEvent` из `aiogram.types`), в обработчике:

* залогировать `event.exception` с traceback;
* если в `event.update` есть сообщение/callback — ответить пользователю «❌ Внутренняя ошибка.
  Попробуйте позже.» и снять «зависшее» статус-сообщение, если возможно;
* вернуть `True`.

#### 3.7. Неизвестные команды (C-16)

`handlers.py`: добавить хендлер `@router.message(F.text.startswith("/"))` в конец файла, который
отвечает «Неизвестная команда. /help — справка». Он не должен перехватывать `/start`, `/search`,
`/help`, `/about` — за счёт регистрации после них.

#### 3.8. Ограничение доступа и антиабуз (C-22, опционально)

* `config.py`: `allowed_user_ids: set[int]` из `ALLOWED_USER_IDS` (пусто = все) и
  `user_cooldown: float` из `USER_COOLDOWN_SECONDS` (по умолчанию, например, 3 с).
* `handlers.py`: простая проверка в начале хендлеров (или middleware `router.message.middleware` с
  `BaseMiddleware`): если пользователь не в списке — молча/«доступ ограничен»; если запрос чаще
  cooldown — «подождите N с». Хранить `last_request: dict[int, float]` и чистить старые записи.

---

### Этап 4. Скорость: быстро отдавать уже скачанное (P0/P1)

Цель: после первого скачивания трек должен отправляться **без запросов к SoundCloud и без
повторной загрузки байтов в Telegram**. У «быстрых» ботов это достигается кешем `file_id`:
Telegram хранит файл у себя, и повторная отправка по `file_id` почти мгновенна.

#### 4.1. Хранить `file_id` Telegram в кеше (S-1)

1. `models.py`: добавить в `DownloadedTrack` поля `telegram_file_id: str | None = None`
   и `cache_key: str | None = None` (ключ, под которым трек лежит в `TrackCache`).
2. `cache.py`:
   * в `put` записывать в мета-json `telegram_file_id` (если есть);
   * в `get` читать его обратно и выставлять `cache_key = key`;
   * добавить метод `set_file_id(key: str, file_id: str) -> None`: атомарно (tmp + `replace`,
     см. п. 3.3) дописывает `telegram_file_id` в мета-json;
   * в `Downloader.download_track` / `download_external` после успешного скачивания выставлять
     `result.cache_key = key`.
3. `handlers.py` (`_deliver`, строки 629–656): после `answer_audio` забрать `file_id` из ответа
   и сохранить его в кеш:
   ```python
   sent = await message.answer_audio(FSInputFile(...), ...)
   file_id = sent.audio.file_id if sent and sent.audio else None
   if file_id and downloaded.cache_key:
       downloader.cache.set_file_id(downloaded.cache_key, file_id)
   ```
   `_deliver` сейчас не получает `downloader` — передать его (или вернуть `Message` из
   `_deliver` и сохранять `file_id` в вызывающем коде).
4. В `_send_albums` (`handlers.py:496-552`): `answer_media_group` возвращает список `Message` —
   сопоставить их с `batch` (по порядку) и сохранить `file_id` каждого трека тем же методом.
5. Отправка при наличии `telegram_file_id`:
   * одиночный трек: `await message.answer_audio(downloaded.telegram_file_id, caption=...)`
     (без `FSInputFile`, `thumbnail`, `performer`, `title` — метаданные и обложка остаются от
     первой загрузки);
   * альбом: `InputMediaAudio(media=downloaded.telegram_file_id, caption=...)` в `_album_item`.
6. Обработка протухшего `file_id`: если Telegram вернул ошибку вида «wrong file identifier /
   file_id is invalid» (например, сменили бота), отправить файлом через `FSInputFile` и обновить
   `file_id` в кеше.

Ограничения `file_id`, которые надо учесть: он привязан к конкретному боту (не переносится между
ботами/токенами), тип должен совпадать («audio» отправляется как audio), поменять обложку/ID3
при отправке по `file_id` нельзя — только `caption`.

#### 4.2. Проверять кеш до запросов к SoundCloud (S-2)

1. Одиночный трек (`downloader.py:106-117`, `soundcloud.py:344-349`): для `kind == "track"` после
   `resolve` (или по id, извлечённому из ссылки) проверить `cache.get(key_for_sc_track(id))`.
   При попадании **не вызывать** `sc.build_track`/`refresh_streams`: вернуть `ResolvedRequest` с
   лёгким `Track` (id, title, uploader, duration, artwork_url из меты, `streamable=True`,
   `policy=None`), чтобы `download_track` отдал файл из кеша. Порядок «resolve → кеш →
   build_track» вместо «resolve → build_track (перебор client_id) → download_track → кеш».
2. Ещё лучше — кеш «ссылка → id трека» (ключ `key_for_url(url)`, TTL 10–30 мин): тогда
   повторный запрос той же ссылки не делает даже `resolve`.
3. Плейлисты (`downloader.py:119-136`): кешировать результат `resolve` + `hydrate_tracks` по URL
   (`cache_dir/playlists/<sha1(url)>.json`, TTL ~15 мин) — список полей
   `{id, title, uploader, duration, artwork_url}`. Повторный запрос плейлиста не делает
   `hydrate_tracks`. Если все треки плейлиста уже в кеше — запросов к API SoundCloud нет вообще.

#### 4.3. Не копировать файл из кеша (S-3)

* `cache.py:40-75` (`get`): возвращать `path=mp3` (файл прямо в `.cache/tracks`) без
  `shutil.copyfile` и без создания каталога `cache-<key>-…`.
* `downloader.py:304-307` (`release`): если путь лежит внутри `self.cache.dir` — ничего не
  удалять (`if downloaded.path.is_relative_to(self.cache.dir): return`). Тогда `release()` из
  хендлеров безопасно вызывать как сейчас.
* Любые оставшиеся файловые операции из кеша выполнять через `asyncio.to_thread`, чтобы не
  блокировать event loop.

#### 4.4. Не готовить миниатюру при отправке по `file_id` (S-4)

* В `_deliver`, `_album_item`, `_send_playlist` (`handlers.py:601`) вызывать `_make_thumbnail`
  только если `downloaded.telegram_file_id is None`; для отправки по `file_id` `thumbnail`
  не передавать.
* Для новых (первая загрузка) треков миниатюра остаётся как сейчас.

#### 4.5. Конвейер для плейлистов (S-5)

* `_send_playlist` (`handlers.py:578-612`): перекрыть скачивание и отправку — запускать загрузку
  следующего блока из 10 (`asyncio.create_task`) до/во время отправки текущего альбома;
  отправлять альбом, когда его блок готов.
* Если у всех треков блока уже есть `telegram_file_id` — отправлять альбом сразу (`InputMediaAudio`
  с `media=file_id`), без скачивания и без `_make_thumbnail`.

#### 4.6. Меньше лишних сообщений и редактирований (S-6)

* Если все треки уже в кеше (тем более с `file_id`) — не показывать «🔍 Разбираю ссылку…» и
  «⬇️ Скачиваю…»: сразу отправлять аудио/альбом; временное статус-сообщение, если оно создано,
  удалять после отправки (`await status.delete()`), а не редактировать.
* `_edit` прогресса — не чаще одного раза в 2–3 секунды; `send_chat_action` не отправлять, когда
  отправка мгновенная.

#### 4.7. Опционально: локальный Bot API сервер и «прогретые» `file_id`

* Локальный `telegram-bot-api --local` (в aiogram — `AiohttpSession(api=TelegramAPIServer.from_base("http://127.0.0.1:8081"))`):
  ускоряет первую загрузку больших файлов и снимает лимит 50 МБ; на повторную отправку по
  `file_id` не влияет (она и так мгновенная).
* Служебный закрытый канал: при первом появлении трека в библиотеке/кеше сразу заливать его в
  канал и хранить `file_id` (или `chat_id` + `message_id` для `copyMessage`), чтобы к моменту
  запроса пользователя `file_id` уже был.

**Проверка этапа:**
* повторный запрос того же трека: в логах нет запросов к SoundCloud (`resolve`/`tracks`/`media`),
  время до появления аудио — сотни миллисекунд;
* в `.cache/tracks/<key>.json` после первой отправки появился `telegram_file_id`;
* при повторной отправке `FSInputFile` не используется (проверяется логом/тестом);
* плейлист из закешированных треков отправляется без `hydrate_tracks`, без `_make_thumbnail` и
  без повторной загрузки файлов;
* при искусственно испорченном `file_id` в мете трек всё равно отправляется (fallback на файл) и
  `file_id` обновляется.

---

### Этап 5. Чистка и сопровождение (P2)

#### 5.1. Единый модуль ID3-тегов (C-18)

Вынести запись тегов в новый `tags.py`: `async def tag_mp3(path, *, title, artist, artwork_url=None, genre=None, url=None, http=None)`
(скачивание обложки — через `HttpClient`, запись через mutagen в `asyncio.to_thread`). Заменить
`Downloader._embed_tags` и `sources._tag_mp3` на вызовы этого модуля.

#### 5.2. Мёртвый код (C-17)

* Удалить `SourceSearch._download_youtube` (`sources.py:745-746`).
* Удалить пустой цикл в `ClientIdPool._scrape_client_ids` (`soundcloud.py:162-165`).
* Проверить неиспользуемые импорты (`asyncio`/`Path` при необходимости).

#### 5.3. Зависимости и документация (C-19, C-20)

* `requirements.txt`: добавить `cryptography>=41`, зафиксировать разумные минимальные версии;
  dev-зависимости — в `requirements-dev.txt` (`pytest`, `pytest-asyncio`).
* `README.md`: либо реализовать ротацию User-Agent в `net.py` (выбирать UA из `USER_AGENTS` на
  запрос), либо убрать это утверждение из описания `net.py`.
* Описать в README команду запуска тестов.

#### 5.4. Тесты (C-21)

Создать `tests/` и покрыть:

| Файл тестов | Что проверяет |
|-------------|---------------|
| `test_urls.py` | `extract_soundcloud_urls`: трек, плейлист `/sets/`, приватная `/s-XXXX`, `m.`/`mobile.`, хвостовая пунктуация, дубли, не-SoundCloud |
| `test_scoring.py` | `_norm` (кириллица, латиница, пунктуация), `score_result` (точное совпадение, длительность, пустые строки, «+0.85» при вхождении) |
| `test_media.py` | `_looks_like_mp3`: пустой файл, 1 байт, `ID3`, `0xFF 0xFB`, текст |
| `test_m3u8.py` | `parse_m3u8`: обычный плейлист, master с `BANDWIDTH`, `EXT-X-KEY` AES-128 с IV и без, `EXT-X-MAP`, `EXT-X-BYTERANGE`, порядок сегментов |
| `test_hls.py` | `download_hls` с фейковым HTTP: порядок склейки, Range-заголовок, ошибка сегмента отменяет остальные; расшифровка AES (если доступна `cryptography`) |
| `test_cache.py` | `put/get` (в т.ч. копия файла в новой папке), превью не кешируется, `prune` по `CACHE_MAX_MB`, битый json → `None` |
| `test_config.py` | `load_dotenv` (кавычки, `export`, комментарии), значения по умолчанию, `problems()` |
| `test_transcodings.py` | `_parse_transcodings`: DRM, preview, сортировка по score; `build_track` вызывает `refresh_streams` при пустых потоках |
| `test_resolve.py` | `resolve`: перебор id, 401/403 → следующий, вторая попытка после `reset_discovery` использует новые id |
| `test_soundcloud_search.py` | `_search_soundcloud` возвращает трек без `media.transcodings` (регрессия UI-2) |
| `test_handlers_utils.py` | `_esc`, `_clip_esc`, `_safe_filename`, `_user_key`, клавиатура поиска (`pick:<sid>:<idx>`) |
| `test_fast_send.py` | `_deliver`/`_album_item` используют `file_id`, когда он есть, и `FSInputFile`, когда нет; `set_file_id` обновляет мета-json; `release` не удаляет файл из `cache.dir`; `resolve` не вызывает `build_track`/`hydrate_tracks` при полном кеше |

Для сетевых вызовов использовать фейковый `HttpClient` с записью параметров, без реальной сети.

#### 5.5. Линтер (опционально)

Добавить `ruff` (или `pyflakes`) в dev-зависимости и конфиг в `pyproject.toml`; запуск
`ruff check .` — уберёт неиспользуемые импорты и неопределённые имена автоматически.

---

## 4. Порядок выполнения и критерии готовности

1. Этап 0 → Этап 1 → Этап 2 → Этап 3 → Этап 4 (скорость) → Этап 5 (чистка).
2. После каждого шага: `.venv/bin/python -m compileall -q .`, `pytest -q`, ручная проверка
   сценария из пункта «Проверка» этого шага.
3. Ручной smoke-тест бота в конце (запуск `.venv/bin/python main.py`):
   * `/start` — приветствие и кнопка поиска;
   * ссылка на плейлист из 2–3 треков — одно итоговое сообщение, альбом без дублирующей подписи;
   * `/search` по латинскому названию — есть строки с «☁️ … (SoundCloud)»; скачивание работает;
   * `/search` по русскому названию — результаты есть (не пустой список);
   * `/search` с `&`/`<` в названии — сообщение с разметкой, без ошибок Telegram;
   * поиск A → поиск B → кнопка из A — «список устарел»;
   * трек, у которого поток отдаёт 404, — понятная ошибка без `NameError`;
   * `CACHE_MAX_MB` задан малым значением — после скачивания кеш не превышает лимит;
   * повторное скачивание того же трека — отдаётся из кеша;
   * повторная отправка того же трека: нет запросов к SoundCloud в логах, в `.cache/tracks/<key>.json`
     появился `telegram_file_id`, аудио приходит почти мгновенно (без повторной загрузки файла);
   * плейлист из полностью закешированных треков отправляется без `hydrate_tracks`, без запросов
     обложек и без повторной загрузки mp3;
   * смена/порча `file_id` в мете — трек всё равно отправляется (fallback на `FSInputFile`).

**Definition of Done:** все пункты P0/P1 закрыты, тесты этапов 4 и 5.4 зелёные, ручной smoke-тест
пройден, README и `.env.example` соответствуют коду.
