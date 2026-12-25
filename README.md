# WatchAndLearn (MVP v1.4)

Персональное mobile-first PWA для подготовки к просмотру фильмов и разбора после — по субтитрам `.srt`/`.vtt` на английском и испанском с переводом на русский, озвучкой и интервальным повторением. Спецификация — [`mvp.md`](mvp.md).

## Возможности

- **Импорт фильмов:** `.srt` / `.vtt` (включая `.srt` из OpenSubtitles), автоопределение кодировки (`utf-8-sig` → `charset-normalizer` → `cp1252`), очистка SDH, разбиение многорепличных реплик, безопасная склейка, дедупликация по `file_hash`, лимит размера.
- **Поиск субтитров:** название → TMDB (поиск, `imdb_id`) → OpenSubtitles REST API v1 (`GET /subtitles` с фильтром `hearing_impaired`/`machine_translated` и сортировкой по `download_count`, `POST /download` → `.srt`), импорт в один клик; блок поиска на странице «Фильмы» рядом с ручной загрузкой.
- **«До просмотра»:** лексический фильтр под уровень B2+ (`app/nlp/lexical_filter.py`): воронка стоп-слова/известные/карточки → части речи (`NOUN`/`VERB`/`ADJ`/`ADV`) → без `PROPN` и `PERSON`/`GPE`/`LOC`/`ORG` → порог `zipf < cutoff` (по умолчанию en 4.3, es 4.6; `user_lexicon_prefs`), сортировка «повторяющиеся в фильме → более редкие», слайдер Zipf 3.0–5.5 (шаг 0.1), пресеты B1/B2/C1, воронка и кнопка «Знаю всё показанное»; порции по 25, кнопки «Знаю» / «Учить», озвучка слова (🔊) и автоподгрузка следующей группы после отметки всех слов текущей; контекст непросмотренного фильма скрыт.
- **Читалка:** тап по слову, выбор диапазона фразы вторым тапом, перевод строки целиком, «В карточки», `window.getSelection()` на ПК.
- **Карточки:** одна карточка на слово (`lemma`) или фразу (`phrase_norm`), ручная правка перевода, доперевод `pending`/`error`, сброс прогресса, «Уже знаю», удаление с сохранением статистики; словарь `known_words`.
- **Повторение:** SRS по таблице §1.8 (learning steps 1/5/10 мин, `due_after_days` с границей 04:00 по `APP_TZ`), лимит `MAX_NEW_PER_DAY` на язык, оптимистичная блокировка `state` + `revision` (409 `stale_card` / `new_limit_reached`), экран «следующая через N мин» и «Показать досрочно» только для `<= 30 мин`.
- **Озвучка:** `edge-tts` по требованию, отдельные `card_audio` для `phrase` и `context`, 2 ретрая, до 3 автопопыток на `kind`, ручной повтор, раздача `/api/audio/<sha256>.mp3` с immutable-кешем.
- **DeepL:** `context` до 500 символов, ретраи только на 429/5xx/таймаут, кеш `translation_cache` (ошибки не кешируются), кеш `/v2/usage` на 10 мин с инвалидацией при `456`, липкие флаги `quota_exhausted`/`key_invalid` (сбрасываются явным «Перевести»).
- **Статистика:** повторы и новые по языкам, общий streak, retention за 30 учебных дней, кеш, квота DeepL, `card_audio.pending` по `kind`, карточки без перевода.
- **PWA:** манифест с иконками 192/512, Service Worker кеширует только оболочку/статику (`/api/*` и HTML — всегда из сети).

## Быстрый старт (локально)

Нужен Python 3.10+.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt
Copy-Item .env.example .env   # отредактируйте APP_TZ, DEEPL_API_KEY и др.
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

> В этом рабочем окружении venv имеет структуру `bin/` (`./.venv/bin/python`), а не `Scripts/` — используйте тот интерпретатор, который создан у вас.
> Запускать нужно **ровно один воркер** (`--workers 1`): `asyncio.Lock` по хешу TTS и кеш квоты DeepL хранятся в памяти процесса.

Откройте `http://127.0.0.1:8000/movies`. Без `DEEPL_API_KEY` приложение работает: карточки создаются с `translation_status = 'error'`, перевод можно ввести вручную. При `TTS_ENABLED=0` озвучка отключается (клиент не будет запрашивать аудио).

### Переменные окружения (`.env`)

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `APP_TZ` | `UTC` | Часовой пояс учебного дня (граница 04:00), напр. `Europe/Berlin` |
| `TARGET_LANG` | `ru` | Язык перевода |
| `DEEPL_API_KEY` | — | Ключ DeepL API Free (`:fx`) |
| `DEEPL_API_URL` | `https://api-free.deepl.com` | Для платного ключа — `https://api.deepl.com` |
| `MAX_NEW_PER_DAY` | `20` | Лимит новых карточек в день на язык |
| `MAX_UPLOAD_MB` | `5` | Лимит размера субтитров |
| `TTS_VOICE_EN` / `TTS_VOICE_ES` | `en-US-AriaNeural` / `es-ES-ElviraNeural` | Голоса edge-tts |
| `TTS_ENABLED` | `1` | `0`/`false` — отключить TTS |
| `OPENSUBTITLES_USER_AGENT` | `WatchAndLearn v1.4` | User-Agent для OpenSubtitles REST API v1 |
| `TMDB_API_KEY` | — | Ключ TMDB API v3 (поиск фильмов и `imdb_id`); пусто — онлайн-поиск отключён |
| `OPENSUBTITLES_API_KEY` | — | Ключ OpenSubtitles REST API v1; пусто — онлайн-поиск отключён |
| `DB_PATH` | `data/db/app.sqlite3` | Файл SQLite |
| `AUDIO_DIR` | `data/audio` | Каталог `.mp3` |

> Онлайн-поиск работает только при заданных `TMDB_API_KEY` и `OPENSUBTITLES_API_KEY`; без них роуты возвращают `provider_not_configured`, а UI показывает подсказку.

## Поиск субтитров и лексический фильтр

- **Поиск:** `GET /api/movies/search?q=...&lang=en|es` → кандидаты (`file_id`, `title`, `language`, `release`, `download_count`, `year`…); `POST /api/movies/import-remote` с `{file_id, title, language}` скачивает `.srt` и импортирует его штатным парсером с дедупликацией по `file_hash`. В UI те же действия — HTMX-фрагменты `GET /movies/search` и `POST /movies/import-remote` (без `HX-Request` отвечают JSON с настоящими HTTP-кодами).
- **Фильтр «До просмотра»:** `GET /api/movies/{id}/prewatch?zipf=...` (с параметром — фильтр и `funnel`, без — прежний ответ), `GET /api/movies/{id}/lexicon`, `PUT /api/lexicon/prefs/{language}` (клэмп 3.0–5.5 с шагом 0.1), `POST /api/movies/{id}/known-all` (`{lemmas:[...]}` или пустое тело — первая страница фильтра), `POST /api/movies/{id}/words/{lemma}/audio` (`{text}` опционально; `200 ready`, `202 pending`, `503 tts_unavailable`) и `GET` того же пути для опроса статуса без запуска синтеза. Воронка: стоп-слова → известные/карточки → части речи (`NOUN`/`VERB`/`ADJ`/`ADV`) → `PROPN` и сущности `PERSON`/`GPE`/`LOC`/`ORG` → порог Zipf (`zipf >= cutoff` отсекается); сортировка: сначала `frequency >= 2`, затем более редкие.

## Тесты

```powershell
$env:PYTHONIOENCODING="utf-8"
.\.venv\bin\python.exe -m pytest -q
```

Покрытие соответствует §5 `mvp.md`: `test_subtitles_norm.py` (парсер, `phrase_norm`, идентичность карточек), `test_srs.py` (матрица SRS, 04:00, `round_half_up`), `test_api_cards.py` (импорт, prewatch, карточки, словарь), `test_translate.py` и `test_api_translate.py` (DeepL, кеш, квота, API), `test_tts_audio.py` (TTS, лимит попыток, lock, безопасность аудио), `test_session_stats.py` (очередь, 409, лимит на язык, early, статистика), `test_pwa_ops.py` (манифест/иконки, healthz, очистка `.mp3`), `test_subtitles_provider.py` (TMDB/OpenSubtitles на mock `httpx`), `test_lexical_filter.py` (воронка, пороги, сортировка, prefs), `test_api_lexicon.py` (поиск/импорт субтитров, `/lexicon`, `PUT /api/lexicon/prefs/{language}`, «Знаю всё показанное», HTMX-фрагменты).

`spacy` и `wordfreq` — опциональные зависимости: если установлены (`pip install spacy wordfreq` + модели `en_core_web_sm`/`es_core_news_sm`), используются `SpacyNlp` и `zipf_frequency`; иначе работают детерминированные `HeuristicNlp` и встроенные таблицы Zipf (EN/ES).

## Docker + Tailscale (этап 4)

```sh
cp .env.example .env        # заполните DEEPL_API_KEY, APP_TZ
docker compose up -d --build
docker compose ps           # healthcheck: GET /healthz
```

> **Windows + Docker Desktop (per-user установка):** CLI лежит в `%LOCALAPPDATA%\Programs\DockerDesktop\resources\bin`. Если `docker` не находится в PATH текущей оболочки, добавьте этот каталог в PATH (он же нужен для `docker-credential-desktop`) и перезапустите терминал:
> ```powershell
> $env:PATH = "$env:LOCALAPPDATA\Programs\DockerDesktop\resources\bin;$env:PATH"
> ```

- Данные лежат в named volumes: `wl_db` → `/data/db`, `wl_audio` → `/data/audio`, `wl_backup` → `/backup`.
- Порт публикуется только на `127.0.0.1:8000` — наружу его не выставляйте.
- HTTPS и доступ с телефона — через Tailscale:

```sh
tailscale serve --bg https / http://127.0.0.1:8000
# либо: tailscale serve --bg 8000
tailscale serve status
```

На телефоне откройте выданный `https://<machine>.<tailnet>.ts.net` в Safari/Chrome и добавьте приложение на домашний экран (PWA: standalone-режим, иконки 192/512). Service Worker и установка PWA требуют HTTPS (или `localhost`).

### Бэкапы

```sh
# внутри контейнера: консистентный снимок sqlite3 .backup + tar AUDIO_DIR → /backup (volume wl_backup)
docker compose exec app /app/scripts/backup.sh
# ротация копий старше 30 дней:
docker compose exec -e KEEP_DAYS=30 app /app/scripts/backup.sh

# выгрузить архив на хост:
docker compose cp app:/backup ./backup
```

Локально без Docker (нужен `sqlite3` CLI): `DB_PATH=data/db/app.sqlite3 AUDIO_DIR=data/audio BACKUP_DIR=backup scripts/backup.sh` (в Git Bash / WSL).

### Очистка осиротевших `.mp3`

```sh
# dry-run: показывает, какие файлы не упомянуты в card_audio.audio_path
docker compose exec app python scripts/cleanup_audio.py
# удалить:
docker compose exec app python scripts/cleanup_audio.py --apply
```

Локально: `.venv\bin\python.exe scripts\cleanup_audio.py --apply`.

### Иконки

`app/static/icon-192.png` и `icon-512.png` генерируются скриптом без внешних зависимостей:

```sh
python scripts/make_icons.py
```

## Структура

```
app/
  main.py            FastAPI-эндпоинты (§4), TTS-оркестрация, раздача страниц/аудио
  services/          бизнес-логика: фильмы, prewatch, карточки, очередь, оценка, статистика, импорт субтитров
    subtitle_import.py  поиск (TMDB+OpenSubtitles) и импорт удалённых субтитров
  providers/
    subtitles.py     SubtitleProvider: TmdbClient, OpenSubtitlesClient, фильтрация кандидатов, ProviderError
  subtitles.py       парсер и склейка .srt/.vtt
  normalize.py       phrase_norm, нормализация слов
  nlp/               spaCy-обёртка (en/es) + детерминированный fallback HeuristicNlp
    lexical_filter.py  фильтр «До просмотра»: воронка, пороги Zipf, пресеты, user_lexicon_prefs
  srs.py             таблица переходов SRS, due_after_days, учебный день 04:00
  translate.py       DeepLClient: translate, get_usage, кеш квоты, флаги
  tts.py             TtsService: edge-tts, retry/backoff, per-hash asyncio.Lock, spawn
  db.py              SQLite-подключение (WAL, foreign_keys, busy_timeout), .sql-миграции
  config.py          Settings из env/.env
  pages.py           HTML-оболочка страниц + HTMX-фрагменты поиска/импорта
  migrations/001_init.sql  схема §3
  migrations/002_lexicon_prefs.sql  таблица user_lexicon_prefs (порог Zipf по языкам)
  static/            app.css, app.js, htmx.min.js, sw.js, icon-192.png, icon-512.png
scripts/
  backup.sh          бэкап БД + аудио
  cleanup_audio.py   очистка осиротевших .mp3 (dry-run по умолчанию)
  make_icons.py      генерация PWA-иконок
tests/               pytest-набор (§5)
```

## Замечания

- `spaCy` в этом окружении не устанавливался (нет wheels/совместимой сборки), поэтому по умолчанию работает `HeuristicNlp` — детерминированные правила лемматизации EN/ES, покрывающие §1.3 (EN-сокращения как отдельные `lemma`, ES-клитики как fallback, фильтр стоп-слов/`PROPN` по эвристикам). Если поставить `spacy` и модели `en_core_web_sm`/`es_core_news_sm`, `app/nlp/__init__.py` (`load_nlp()`) использует их автоматически, с откатом на `HeuristicNlp` при их отсутствии. `wordfreq` аналогично опционален: без него частотность Zipf берётся из встроенных таблиц.
- SQLite-миграции — нумерованные `app/migrations/NNN_*.sql`, применяются при создании приложения (`apply_migrations`) с записью в `schema_migrations`; каждое новое соединение включает `foreign_keys = ON`, `busy_timeout = 30000`, а файл БД переводится в `WAL`.
- `review_logs` сохраняются при сбросе прогресса, удалении карточек и фильмов (`ON DELETE SET NULL`).
