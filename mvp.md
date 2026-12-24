# Спецификация приложения для изучения языков по фильмам (MVP v1.4)

**Рабочая концепция:** персональное mobile-first веб-приложение (PWA) для предварительной подготовки к просмотру фильмов и сериалов (и разбора после) на английском и испанском языках с переводом на русский, озвучкой и интервальным повторением карточек.

**Ключевые принципы:**
- работа без обязательной LLM — быстро, дёшево, предсказуемо, с полным контролем пользователя над словарём;
- основной сценарий — **телефон** (интерфейс, выделение фраз, аудио и PWA проектируются прежде всего под мобильный браузер);
- **одно слово = одна карточка на язык** (канонизация однословных карточек по лемме, без дублирования между фильмами и словоформами);
- без жёсткой привязки к диалекту (один голос по умолчанию для `en` и один для `es`);
- агрессивное кеширование и проверка сторонних пакетов на PyPI до установки.

**Явно вне MVP:**
- офлайн-очередь оценок и синхронизация (PWA кеширует только оболочку и статику);
- фоновый воркер/батчи TTS (аудио генерируется по требованию при просмотре/озвучке карточки);
- контекстно-зависимый ключ кеша переводов (кеш глобален по `phrase_norm`);
- UI-таблица настроек (настройки хранятся в env / `.env`);
- парсер `.ass`, автопоиск субтитров, экспорт в Anki, AI-помощник.

---

## 1. Функциональные возможности

### 1.1. Импорт и управление фильмами
- Загрузка локальных `.srt` / `.vtt` (мобильный file picker + drag-and-drop на ПК).
- Пользователь **явно выбирает язык** (`en` / `es`) при загрузке. Поле `title` по умолчанию заполняется из имени файла без расширения (можно отредактировать при импорте и позже).
- Санитизация `source_filename`: сохранять только `Path(name).name` без путей и нулевых байтов; имя файла никогда не используется при формировании путей на диске.
- Лимит размера файла: `MAX_UPLOAD_MB` (по умолчанию `5 MB`).
- Автоопределение кодировки (`utf-8-sig` → `charset-normalizer` / `cp1252` fallback), чтобы не ломались `ñ`, `á`, `é`, `¿`, `¡`.
- Дедупликация импорта по `file_hash` (SHA-256 от исходных байтов файла).
- Явные ошибки импорта:
  - `409 Conflict` — файл с таким `file_hash` уже загружен;
  - `413 Payload Too Large` — превышен `MAX_UPLOAD_MB`;
  - `415 Unsupported Media Type` — расширение не `.srt` / `.vtt`;
  - `422 Unprocessable Entity` — не удалось определить кодировку, невалидный формат или 0 реплик после очистки.
- Управление фильмом:
  - переименование (`title`);
  - переключатель **«Фильм просмотрен»** (`watched` `0 ↔ 1`);
  - удаление фильма (каскадно удаляет `subtitle_lines`; у карточек `movie_id` и `context_line_id` сбрасываются в `NULL`, текстовый снимок `cards.context_line` сохраняется).

### 1.2. Очистка, разбиение и склейка субтитров
- **Общее:**
  - поддержка `CRLF` и `LF`; cue сортируются по `start_ms` (при равенстве — в исходном порядке);
  - удаление явных SDH-пометок: сегменты, **целиком** заключённые в `[...]` или `(...)`, и метки говорящих вида `JOHN:` / `MARÍA:` в начале строки. Осмысленные скобки внутри реплики (сегмент содержит слова диалога, а не отдельную пометку) не сносятся; при сомнении скобки сохраняются;
  - у одиночной реплики (не многорепличной cue) ведущий `- ` также снимается.
- **Специфика VTT:**
  - снимаются: блоки `STYLE`, `REGION`, `NOTE`, идентификаторы cue, настройки позиции на строке таймкода (`align:...`, `position:...`), теги `<v Speaker>`, `<c.class>`, `<i>`, `<b>`, `<u>`, караоке-таймкоды `<00:00:00.000>`;
  - поддерживаются таймкоды без часов (`MM:SS.mmm`);
  - файл без валидного заголовка `WEBVTT` отклоняется (`422`).
- **Многорепличные cue** (в одной записи две реплики через `- `, например `- Hello!\n- Bye.`):
  - **разбиваются первыми, до этапа склейки**, на отдельные записи `subtitle_lines` с одинаковыми `start_ms` / `end_ms` и снятием ведущего `- `, чтобы не смешивать говорящих в контексте карточки и поиске соседних реплик;
  - строки, полученные из одной исходной cue, помечаются как «из одной cue» (или определяются по совпадению `start_ms`/`end_ms`) и **не склеиваются обратно**.
- **Склейка соседних строк (выполняется после разбиения):**
  - склеиваются только если одновременно: последний **значимый** символ предыдущей строки не является завершающей пунктуацией (`.`, `!`, `?`, `…`; закрывающие кавычки/скобки `»`, `"`, `)`, `]` пропускаются при поиске последнего значимого символа), временной зазор `end_ms → start_ms <= 500` мс, следующая строка не начинается с `- ` и строки не принадлежат одной исходной многорепличной cue (в частности, не имеют одинаковых `start_ms`/`end_ms`);
  - тексты соединяются одним пробелом; `start_ms` берётся от первой строки, `end_ms` — от последней;
  - после разбиений и склеек выполняется **перенумерация `seq_num` с `1`**.

### 1.3. Идентичность карточек и связь с `known_words`
- Тип карточки определяется автоматически после нормализации:
  - одно слово (нет пробелов) → `card_type = 'word'`, `lemma` обязательна;
  - фраза (есть пробелы) → `card_type = 'phrase'`, `lemma = NULL`.
- **Канонизация леммы для `word`-карточек** (`word_key`, нормализованный `NFC` + `lower`):
  - обычное слово → `lemma` из `spaCy` в контексте реплики; если `spaCy` не дал лемму или токен вне словаря — fallback `phrase_norm`;
  - **EN-сокращения** (`don't`, `won't`, `can't`, `it's`, `I'm`, `they're`, `I'd`, `I'll`, `we've` и т. п.) — `word_key` = сама сокращённая форма после нормализации (`phrase_norm`), **не** сводится к `do`/`will`/`can`/`it`; частицы `n't`, `'s`, `'re`, `'ve`, `'ll`, `'d` приклеиваются обратно к основе перед сравнением;
  - **ES-клитики** (*dámelo*, *decirme*, *irse*) и иные случаи, где `spaCy` даёт нестабильную лемму, — fallback `phrase_norm`, чтобы слово не сливалось с инфинитивом;
  - поле `lemma` в `cards` хранит именно `word_key`.
- Уникальность:
  - для `word` — глобально по `(language, lemma)` (поэтому `run`, `runs`, `running` сходятся в **одну** карточку, а `don't` и `do` — в **разные**);
  - для `phrase` — глобально по `(language, phrase_norm)`.
- **Что хранится и куда отправляется для `word`-карточки:**
  - `phrase` = самая частая поверхностная форма (`surface_top` из «До просмотра» или слово из читалки, по которому создана карточка); при повторном добавлении другой словоформы (`running` → `runs`) существующая карточка **не пересоздаётся**, `phrase` не меняется, возвращается существующая (в ответе можно сообщить, что карточка уже есть);
  - DeepL: переводится `phrase` (поверхностная форма) с `context` реплики; `lemma` в DeepL не отправляется;
  - TTS: озвучивается `phrase` (поверхностная форма); если `phrase` позже не меняется, аудио остаётся валидным;
  - на лицевой стороне показывается `phrase`.
- Правила согласованности `known_words` и `cards` (обе записи всегда в **одной транзакции**):
  - **«Знаю» в «До просмотра»:** upsert `known_words = 'known'` (для `word_key` леммы).
  - **«Учить» в «До просмотра»:** upsert `known_words = 'learning'` + создание `word`-карточки (если ещё нет).
  - **«В карточки» в читалке (слово):** если `word`-карточка уже существует — возвращается существующая; если у неё пустой контекст (`context_line IS NULL` / `context_line_id IS NULL`), контекст дозаполняется из текущей реплики; если у слова в `known_words` стоял статус `known` — он переключается на `learning`.
  - **«В карточки» в читалке (фраза):** `known_words` не затрагивается. Если `phrase`-карточка с таким `phrase_norm` уже существует — возвращается существующая; если у неё пустой контекст, он так же дозаполняется из текущей реплики.
  - **Выбор контекста при создании из «До просмотра»:** для `word`-карточки берётся **первое вхождение** `surface_top` (искомая словоформа) в порядке `seq_num`; текст этой реплики сохраняется в `context_line`, её `id` — в `context_line_id`. Если форма не найдена (например, из-за нормализации) — первое вхождение любой словоформы с тем же `word_key`.
  - **«Уже знаю» (retire) на карточке:** для `word` ставится `known_words = 'known'`, сама карточка удаляется (история в `review_logs` сохраняется!); для `phrase` карточка просто удаляется, `known_words` не затрагивается.
  - **Удаление карточки:** для `word` удаляется запись из `known_words`, **только если** её статус `'learning'` (чтобы слово снова появилось в «До просмотра»); статус `'known'` не трогается.
  - **Управление словарём:** пользователь может вручную переключить слово `known ↔ learning` или удалить запись из `known_words`; лемма при записи нормализуется (`NFC` + `lower`) и совпадает с `word_key`.

### 1.4. Два режима работы с текстом
- **Режим «До просмотра» (без спойлеров):**
  - список уникальных лемм фильма с показом самой частой поверхностной формы (`surface_top`), отсортированный по убыванию частоты в фильме;
  - исключает: базовый стоп-лист, `PROPN`, числа, междометия, `known_words` (`known` и `learning`) и существующие `word`-карточки по `lemma`;
  - порционная выдача по 20–30 слов;
  - нажатие **«Учить»** пытается получить перевод `surface_top` (кеш → DeepL, с `context` выбранной реплики по §1.3). Если DeepL недоступен, квота исчерпана или ключ отсутствует — **карточка всё равно создаётся** с `translation = NULL` и `translation_status` по детерминированному правилу из §1.5, чтобы не терять прогресс разбора; пользователь получает понятное уведомление;
  - контекст из непросмотренного фильма (`movies.watched = 0`) на карточке скрыт до отметки «Фильм просмотрен» (можно раскрыть вручную).
- **Режим «После просмотра» (интерактивный скрипт):**
  - мобильная читалка с подсветкой реплик (и заделом на синхронизацию по `end_time`);
  - на телефоне: тап по слову открывает перевод; режим диапазона (тап по первому и последнему слову) выбирает фразу. На ПК дополнительно поддерживается `window.getSelection()`;
  - кнопка перевода **всей строки целиком**;
  - кнопка **«В карточки»** (если DeepL упал — позволяет сохранить карточку с ручным вводом перевода или со статусом `error`/`pending`).

### 1.5. Перевод и кеширование
- **Нормализация `phrase_norm`:**
  1. `unicodedata.normalize("NFC", text)` (устраняет расхождения macOS `e` + combining acute);
  2. приведение к нижнему регистру (`lower()`);
  3. замена `’` → `'` и `\u00a0` → пробел, схлопывание пробелов;
  4. снятие краевой пунктуации из явного набора: `.,!?;:…¿¡«»“”„"()[]{}—–-` и пробелов;
  5. парные внешние одинарные кавычки `'...'` снимаются, но **ведущий апостроф сохраняется**, если он непарный (сохраняет `'cause`, `'em`, `'til`, `'bout`, `'round`) — внутренние апострофы (`don't`, `it's`, `o'clock`) не трогаются;
  6. **диакритика сохраняется** (`sí`/`si`, `él`/`el`, `cómo`/`como`, `papá`/`papa`).
- **Целевой язык:** явно задаётся в `TARGET_LANG` (по умолчанию `ru`).
- **Провайдер DeepL API Free (`api-free.deepl.com` для ключей `:fx`):**
  - передавать строку субтитров в параметр `context` (обрезая до 500 символов; `text` также валидировать ≤ 500 символов);
  - таймаут `5s`, до `2` ретраев (backoff `0.5s`, `1.5s`) только на `429` / `5xx` / сетевой таймаут; **без ретраев** на `456` (квота исчерпана) и `403` (неверный ключ);
  - квота проверяется через `GET /v2/usage` (кеш значения на 10 мин); при исчерпанной квоте показывать остаток, отключать автозапрос и предлагать ручной ввод;
  - **детерминированное правило `translation_status`:**

    | Ситуация | `translation_status` | Повторный автозапрос |
    | --- | --- | --- |
    | Успех (кеш или DeepL `2xx`) | `ok` | не нужен |
    | Нет ключа / `403` (неверный ключ) | `error` | не выполняется до исправления ключа |
    | `456` (квота исчерпана) | `error` | не выполняется; **кеш `/v2/usage` инвалидируется немедленно** |
    | Сетевой таймаут / `429` / `5xx` после ретраев | `pending` | можно повторить позже (кнопка «Перевести» / доперевод) |
    | Иная ошибка валидации | `error` | по кнопке |

  - ошибки не пишутся в `translation_cache`;
  - ручная правка `cards.translation` обновляет **только** карточку (ставит `translation_status = 'ok'`, непустую строку) и не изменяет `translation_cache`;
  - для `pending`/`error`-карточек доступен повторный перевод: `POST /api/cards/{id}/translate` — берёт `phrase` + `context_line`, пытается DeepL (с учётом кеша), обновляет `translation`/`translation_status`/`translation_error` по таблице выше.

### 1.6. Озвучка (TTS)
- Хранение `.mp3` в отдельном named volume по пути `AUDIO_DIR` (`/data/audio`), имя файла — `<sha256(lang + ':' + voice + ':' + phrase_norm)>.mp3`.
- Раздача через `GET /api/audio/{filename}` с жёсткой проверкой `^[a-f0-9]{64}\.mp3$`, заголовками `Content-Type: audio/mpeg` и `Cache-Control: public, max-age=31536000, immutable`.
- Значения по умолчанию:
  - `TTS_VOICE_EN=en-US-AriaNeural`, `TTS_VOICE_ES=es-ES-ElviraNeural`;
  - таймаут `10s`, `2` ретрая внутри одной попытки (backoff `1s`, `3s`), лимит автопопыток `3` **на каждый `kind`** (`card_audio.attempts`);
  - `asyncio.Lock` по хешу файла, чтобы не запускать параллельную генерацию одного и того же аудио.
- **Требование к запуску:** ровно **один процесс/воркер** приложения (`uvicorn --workers 1`), так как `asyncio.Lock` по хешу и кеш квоты DeepL хранятся в памяти процесса. При необходимости масштабирования lock и кеш квоты переносятся в БД/файл.
- Генерация **по требованию** (при нажатии озвучки / открытии видимой карточки, плюс кнопка повтора при `card_audio.pending = 1`). Лавины запросов при открытии колоды нет.
- **Раздельный статус озвучки для фразы и контекста** (отдельные строки в `card_audio` с ключом `(card_id, kind)`, где `kind = 'phrase' | 'context'`; поля `audio_path`, `pending`, `attempts`, `error`, `updated_at`). Ошибка или лимит попыток одного `kind` не блокирует другой вид аудио. Ручной повтор (`POST /api/cards/{id}/audio`) сбрасывает `attempts` для соответствующего `kind` в `0` и запускает генерацию заново; автогенерация выполняется только при `attempts < 3`. Успех выставляет `audio_path`, `pending = 0`, `error = NULL`; неудача — `pending = 1`, `attempts += 1`, текст ошибки в `error`.
- **Один воркер:** см. требование к запуску выше; `edge-tts` вызывается из единственного процесса, параллельные запросы одного и того же хеша ждут `asyncio.Lock`.
- Фолбэк: локальный TTS или клиентский `Web Speech API` (последний работает только live и `.mp3` не сохраняет).
- Очистка «осиротевших» `.mp3` выполняется отдельным ручным CLI-скриптом обслуживания (проверка ссылок `card_audio.audio_path` по всем карточкам).
- **Мобильное автопроигрывание:** сессия начинается с кнопки «Начать сессию» для разблокировки аудиоконтекста.

### 1.7. Карточки, управление словарём и SRS
- **Управление карточками:**
  - список и поиск по языку, статусу (`new`/`learning`/`review`/`relearning`), `translation_status != 'ok'`;
  - редактирование перевода (`translation`, ставит `translation_status = 'ok'`; пустая строка не допускается), сброс прогресса (`state='new'`, `learning_step=0`, `repetitions=0`, `interval_days=0`, `ease_factor=2.5`, `lapses=0`, `last_reviewed_at=NULL`, `next_review_at=now`, `revision += 1`; `review_logs` не удаляются, поэтому после сброса карточка снова учитывается в счётчике `state_before = 'new'` и занимает место в `MAX_NEW_PER_DAY` — это осознанное поведение), удаление карточки, пометка «Уже знаю» (retire).
- **Сессия повторения:**
  - фильтр по языку (`en` / `es`);
  - лимит новых карточек в день **на язык**: `MAX_NEW_PER_DAY` (по умолчанию `20`); считается по `review_logs` с `state_before = 'new'` и `language = <язык>` за текущий логический день (от `04:00` по `APP_TZ`);
  - **защита от двойной отправки оценки (оптимистичная блокировка):** `POST /api/review/{card_id}/rate` в одной транзакции проверяет ожидаемое состояние карточки: `cards.state = state_before` и `cards.revision = expected_revision` (`state` и `revision` клиент получает вместе с карточкой из `/api/review/next` и отправляет обратно). При несовпадении — `409 Conflict` (`error_code = 'stale_card'`), повторная запись в `review_logs` и пересчёт интервала не выполняются. Поле `cards.revision` увеличивается на `1` при каждом `UPDATE` карточки (включая оценку, сброс прогресса и правку перевода), поэтому защита работает и для повторных оценок внутри одной секунды. Если `state_before = 'new'`, в той же транзакции проверяется остаток лимита `MAX_NEW_PER_DAY` для языка; при исчерпании — `409 Conflict` (`error_code = 'new_limit_reached'`, без записи в `review_logs`);
  - порядок выдачи очереди:
    1. просроченные `learning` / `relearning` (`next_review_at <= now`), от самых старых;
    2. просроченные `review` (`next_review_at <= now`), от самых старых;
    3. `new` (в пределах оставшегося дневного лимита), по порядку `created_at ASC`;
  - если в очереди остались только внутридневные карточки с будущим `next_review_at` — показать экран «На сейчас всё. Следующая карточка через N мин» + кнопку «Показать досрочно» (для карточек со сроком `<= 30 мин`). Ожидание в открытой вкладке не используется.
- **Отображение карточки:**
  - **Лицевая:** `phrase` + автопроигрывание + «Показать контекст» (соседние реплики: 1 до и 1 после по `seq_num`, если `context_line_id IS NOT NULL`; для непросмотренного фильма — предупреждение о спойлере).
  - **Оборотная:** `translation` (или кнопка «Перевести / Ввести вручную», если `translation_status != 'ok'`) + снимок `context_line` с подсветкой + озвучка контекста + кнопка перевода всей строки.

### 1.8. Точный алгоритм SRS (таблица переходов)

**Правило утреннего рубежа `04:00` (`due_after_days(now_utc, n_days, tz)`):**
- `now_local = now_utc.astimezone(ZoneInfo(APP_TZ))`
- `study_day = now_local.date() - 1 day`, если `now_local.hour < 4`, иначе `now_local.date()`
- `due_local = datetime.combine(study_day + timedelta(days=n_days), time(4, 0), tzinfo=tz)`
- `next_review_at = due_local.astimezone(timezone.utc)` (сохраняется как `YYYY-MM-DDTHH:MM:SSZ`).
- *Пример:* сейчас вторник `03:00` → `study_day` = понедельник → при `interval_days = 1` срок наступит во вторник `04:00` (следующий учебный день).

**Округление интервалов `review`:** `round_half_up(x) = floor(x + 0.5)`:
- `hard = max(interval_days + 1, round_half_up(interval_days * 1.2))`
- `good = max(interval_days + 1, round_half_up(interval_days * ease_factor))`
- `easy = max(good + 1, round_half_up(interval_days * ease_factor * 1.3))`
- верхняя граница `interval_days`: `3650` дней; нижняя граница `ease_factor`: `1.3`; `ease_factor` округляется до 2 знаков (`round(ease, 2)`).

| Текущее `state` (`step`) | Оценка (`rating`) | Новое `state` | `step` | `interval_days` | `ease_factor` | `repetitions` | `lapses` | `next_review_at` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `new` (`0`) | `1` Снова | `learning` | `0` | `0` | без изм. | `0` | без изм. | `now + 1 мин` |
| `new` (`0`) | `2` Трудно | `learning` | `0` | `0` | без изм. | `0` | без изм. | `now + 5 мин` |
| `new` (`0`) | `3` Хорошо | `learning` | `1` | `0` | без изм. | `0` | без изм. | `now + 10 мин` |
| `new` (`0`) | `4` Легко | `review` | `0` | `4` | без изм. (`2.5`) | `1` | без изм. | `due_after_days(4)` |
| `learning` (`0`) | `1` Снова | `learning` | `0` | `0` | без изм. | без изм. | без изм. | `now + 1 мин` |
| `learning` (`0`) | `2` Трудно | `learning` | `0` | `0` | без изм. | без изм. | без изм. | `now + 5 мин` |
| `learning` (`0`) | `3` Хорошо | `learning` | `1` | `0` | без изм. | без изм. | без изм. | `now + 10 мин` |
| `learning` (`0`) | `4` Легко | `review` | `0` | `4` | без изм. | `reps + 1` | без изм. | `due_after_days(4)` |
| `learning` (`1`) | `1` Снова | `learning` | `0` | `0` | без изм. | без изм. | без изм. | `now + 1 мин` |
| `learning` (`1`) | `2` Трудно | `learning` | `1` | `0` | без изм. | без изм. | без изм. | `now + 10 мин` |
| `learning` (`1`) | `3` Хорошо | `review` | `0` | `1` | без изм. | `reps + 1` | без изм. | `due_after_days(1)` |
| `learning` (`1`) | `4` Легко | `review` | `0` | `4` | без изм. | `reps + 1` | без изм. | `due_after_days(4)` |
| `relearning` (`0`) | `1` Снова | `relearning` | `0` | `0` | без изм. | без изм. | без изм. | `now + 10 мин` |
| `relearning` (`0`) | `2` Трудно | `relearning` | `0` | `0` | без изм. | без изм. | без изм. | `now + 15 мин` |
| `relearning` (`0`) | `3` Хорошо | `review` | `0` | `1` | без изм. | `reps + 1` | без изм. | `due_after_days(1)` |
| `relearning` (`0`) | `4` Легко | `review` | `0` | `4` | без изм. | `reps + 1` | без изм. | `due_after_days(4)` |
| `review` (`0`) | `1` Снова | `relearning` | `0` | `0` | `max(1.3, ease - 0.2)` | `0` | `lapses + 1` | `now + 10 мин` |
| `review` (`0`) | `2` Трудно | `review` | `0` | `hard` | `max(1.3, ease - 0.15)` | `reps + 1` | без изм. | `due_after_days(hard)` |
| `review` (`0`) | `3` Хорошо | `review` | `0` | `good` | без изм. | `reps + 1` | без изм. | `due_after_days(good)` |
| `review` (`0`) | `4` Легко | `review` | `0` | `easy` | `ease + 0.15` | `reps + 1` | без изм. | `due_after_days(easy)` |

Каждая оценка пишется в `review_logs` в той же транзакции, что и обновление `cards`.

### 1.9. Статистика (`GET /api/stats`)
Считается на лету в Python по `APP_TZ` и границе `04:00`:
- **Повторений сегодня** — число записей `review_logs` в текущем учебном дне (всего и по языкам `en`/`es`).
- **Новых сегодня** — число `review_logs` с `state_before = 'new'` в текущем учебном дне **по каждому языку отдельно** / `MAX_NEW_PER_DAY` (лимит на язык, §1.7).
- **Серия дней (streak)** — общая по обоим языкам: число подряд идущих учебных дней с `>= 1` повторением (любой язык), заканчивающихся сегодняшним (или вчерашним, если сегодня ещё `0`).
- **Доля успешных (30 дней)** — общая по обоим языкам: `count(rating >= 3) / count(*)` за последние 30 учебных дней.
- Размер кеша переводов, остаток квоты DeepL (из кеша `/v2/usage`), число строк `card_audio` с `pending = 1` (с разбивкой по `kind`) и число карточек с `translation_status != 'ok'`.

---

## 2. Технологический стек, конфигурация и инфраструктура

### Конфигурация (env / `.env`, не в образе и не в git)
- `APP_TZ` — например `Europe/Berlin` (обязательна или дефолт `UTC`);
- `TARGET_LANG=ru`;
- `DEEPL_API_KEY` — ключ DeepL API Free (`:fx`);
- `MAX_NEW_PER_DAY=20`;
- `MAX_UPLOAD_MB=5`;
- `TTS_VOICE_EN=en-US-AriaNeural`, `TTS_VOICE_ES=es-ES-ElviraNeural`;
- `DB_PATH=/data/db/app.sqlite3`, `AUDIO_DIR=/data/audio`.

### Стек
| Слой | Технология | Примечания |
| --- | --- | --- |
| Бэкенд | Python + FastAPI | Синхронные `def`-эндпоинты (или `asyncio.to_thread`) для `spaCy` и `sqlite3` |
| NLP | `spaCy` (`en_core_web_sm`, `es_core_news_sm`) | Явная склейка EN-сокращений (`don't` → `do` + `n't`) для `surface_top`, фильтр `PROPN` |
| Субтитры | Парсер `.srt`/`.vtt` + детектор кодировки + SDH-фильтр | Проверка статуса библиотек на PyPI до установки |
| Перевод | DeepL API Free (`httpx`) | `api-free.deepl.com`, `context`, `GET /v2/usage` |
| TTS | Абстракция (`edge-tts` / fallback) | Retry + backoff + hash lock + `card_audio.attempts < 3` для автогенерации |
| БД | SQLite (`WAL`, `busy_timeout`) | `PRAGMA foreign_keys = ON` **на каждом новом соединении**; **named Docker volumes** |
| Миграции | Нумерованные `.sql` + `schema_migrations` | Без Alembic |
| Фронтенд | HTMX + Alpine.js / Vanilla JS (mobile-first) | Раздаётся тем же FastAPI; открытый CORS не нужен |
| Доступ и PWA | Docker Compose + **Tailscale HTTPS** (`tailscale serve`) | Альтернатива — Caddy + локальный CA (требует ручного доверия сертификату на телефоне); Service Worker кеширует только оболочку/статику |
| Безопасность | Без авторизации (личное приложение) | Доступ строго внутри Tailscale/LAN, порт наружу не публикуется |

### Резервные копии
Простой скрипт/команда (cron или вручную раз в неделю):
1. консистентный снимок БД: `sqlite3 "$DB_PATH" ".backup '/backup/app-$(date +%F).sqlite3'"`;
2. архив `AUDIO_DIR` (`tar -czf ...`).

---

## 3. Схема данных (SQLite)

Все временные метки хранятся в **UTC ISO-8601** (`YYYY-MM-DDTHH:MM:SSZ`).

```sql
-- Выполнять на КАЖДОМ новом соединении:
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 30000;

-- Один раз при инициализации файла БД:
PRAGMA journal_mode = WAL;

CREATE TABLE schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE movies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    language TEXT NOT NULL CHECK (language IN ('en', 'es')),
    source TEXT NOT NULL DEFAULT 'upload',
    source_filename TEXT,
    file_hash TEXT NOT NULL UNIQUE,
    watched INTEGER NOT NULL DEFAULT 0 CHECK (watched IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE subtitle_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    seq_num INTEGER NOT NULL,
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    text TEXT NOT NULL,
    UNIQUE (movie_id, seq_num)
);

CREATE INDEX idx_subtitle_lines_movie_start
    ON subtitle_lines (movie_id, start_ms);

CREATE TABLE known_words (
    language TEXT NOT NULL CHECK (language IN ('en', 'es')),
    lemma TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'known' CHECK (status IN ('known', 'learning')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (language, lemma)
);

CREATE TABLE translation_cache (
    source_lang TEXT NOT NULL,
    target_lang TEXT NOT NULL,
    phrase_norm TEXT NOT NULL,
    translation TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT 'deepl',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (source_lang, target_lang, phrase_norm)
);

CREATE TABLE cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    language TEXT NOT NULL CHECK (language IN ('en', 'es')),
    card_type TEXT NOT NULL CHECK (card_type IN ('word', 'phrase')),
    phrase TEXT NOT NULL,
    phrase_norm TEXT NOT NULL,
    lemma TEXT,
    translation TEXT,
    translation_status TEXT NOT NULL DEFAULT 'pending' CHECK (translation_status IN ('pending', 'ok', 'error')),
    translation_error TEXT,
    movie_id INTEGER REFERENCES movies(id) ON DELETE SET NULL,
    context_line_id INTEGER REFERENCES subtitle_lines(id) ON DELETE SET NULL,
    context_line TEXT, -- снимок текста реплики на момент создания карточки
    state TEXT NOT NULL DEFAULT 'new' CHECK (state IN ('new', 'learning', 'review', 'relearning')),
    learning_step INTEGER NOT NULL DEFAULT 0,
    repetitions INTEGER NOT NULL DEFAULT 0,
    interval_days INTEGER NOT NULL DEFAULT 0,
    ease_factor REAL NOT NULL DEFAULT 2.5,
    lapses INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0), -- оптимистичная блокировка оценки, §1.7
    last_reviewed_at TEXT,
    next_review_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK (trim(phrase) != ''),
    CHECK (card_type != 'word' OR (lemma IS NOT NULL AND trim(lemma) != '')),
    CHECK (card_type != 'phrase' OR lemma IS NULL),
    CHECK (translation_status != 'ok' OR (translation IS NOT NULL AND trim(translation) != '')),
    CHECK (learning_step IN (0, 1)),
    CHECK (repetitions >= 0 AND interval_days >= 0 AND lapses >= 0 AND ease_factor >= 1.3)
);

-- updated_at обновляется приложением при каждом UPDATE карточки (state/reps/next_review_at/...),
-- revision увеличивается на 1 при каждом UPDATE (в т.ч. при оценке в /api/review/{card_id}/rate) —
-- пара (state, revision) используется для защиты от двойной отправки оценки (§1.7).

CREATE UNIQUE INDEX idx_cards_unique_word
    ON cards (language, lemma)
    WHERE card_type = 'word';

CREATE UNIQUE INDEX idx_cards_unique_phrase
    ON cards (language, phrase_norm)
    WHERE card_type = 'phrase';

CREATE INDEX idx_cards_due
    ON cards (language, next_review_at);

CREATE TABLE card_audio (
    card_id INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('phrase', 'context')),
    audio_path TEXT, -- имя файла <sha256>.mp3 в AUDIO_DIR; NULL пока аудио не готово
    pending INTEGER NOT NULL DEFAULT 0 CHECK (pending IN (0, 1)),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    error TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (card_id, kind),
    CHECK (audio_path IS NULL OR pending = 0)
);

CREATE INDEX idx_card_audio_pending
    ON card_audio (kind, pending)
    WHERE pending = 1;

CREATE TABLE review_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id INTEGER REFERENCES cards(id) ON DELETE SET NULL,
    language TEXT NOT NULL CHECK (language IN ('en', 'es')),
    rating INTEGER NOT NULL CHECK (rating IN (1, 2, 3, 4)), -- 1=Снова, 2=Трудно, 3=Хорошо, 4=Легко
    state_before TEXT NOT NULL,
    interval_days_after INTEGER NOT NULL,
    reviewed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX idx_review_logs_card_id
    ON review_logs (card_id);

CREATE INDEX idx_review_logs_lang_reviewed_at
    ON review_logs (language, reviewed_at);
```

---

## 4. API-эндпоинты и контракты

Страницы (`/movies`, `/movies/{id}`, `/cards`, `/review`, `/stats`) возвращают HTML/HTMX-фрагменты; `/api/*` — JSON (кроме `GET /api/audio/{filename}` — бинарный `audio/mpeg`). Все JSON-эндпоинты с телом принимают и возвращают `snake_case`; ошибки — `{"error_code": "...", "detail": "..."}`.

| Метод и путь | Назначение |
| --- | --- |
| `GET /healthz` | Статус сервиса и доступность БД (для Docker healthcheck) |
| `GET /api/stats` | Статистика: повторения и новые по языкам, streak, retention, кеш, квота DeepL, `card_audio.pending`, `translation_status != 'ok'` (§1.9) |
| `GET /api/movies` | Список фильмов (`id`, `title`, `language`, `watched`, число реплик) |
| `POST /api/movies/import` | `multipart/form-data`: `file`, `language`, `title?` → `201` (фильм); `409` дубликат `file_hash`; `413`; `415`; `422` |
| `PATCH /api/movies/{id}` | `{title?, watched?: 0\|1}` → `200` (фильм) |
| `DELETE /api/movies/{id}` | Удаление фильма (каскад `subtitle_lines`; `cards.context_line` сохраняется) → `204` |
| `GET /api/movies/{id}/prewatch?offset=0&limit=25` | Порция новых лемм по убыванию частоты: `{items: [{lemma, surface_top, frequency, occurrences}], total, offset, limit, has_more}`; `limit` 20–30 (по умолчанию 25); текст реплик не возвращается (без спойлеров) |
| `POST /api/movies/{id}/words/{lemma}/known` | Upsert `known_words = 'known'` → `200 {language, lemma, status}` |
| `POST /api/movies/{id}/words/{lemma}/learn` | `known_words = 'learning'` + создание/возврат `word`-карточки; контекст — первое вхождение `surface_top` по `seq_num` (§1.3); при сбое DeepL карточка всё равно создаётся → `200 {card, created, context_hidden}` |
| `GET /api/movies/{id}/script?after_seq=0&limit=200` | Строки читалки `{items: [{id, seq_num, start_ms, end_ms, text}], has_more}` |
| `POST /api/translate` | `{source_lang, text, context?}` → `{status: 'ok'\|'pending'\|'error', translation?, error_code?, quota?}`; для кнопки «Перевести строку» и подсказок в читалке; успешный результат пишется в `translation_cache`, ошибки — нет |
| `GET /api/audio/{filename}` | Раздача `<sha256>.mp3` (`^[a-f0-9]{64}\.mp3$`, иначе `400`/`404`) с `Cache-Control: public, max-age=31536000, immutable` |
| `POST /api/cards/{id}/audio` | `{kind: 'phrase'\|'context'}` → ручной повтор: `attempts = 0`, запуск генерации → `202 {kind, audio_url: null, pending: 1, attempts: 0}` (или `200` с готовым `audio_url`, если файл уже есть) |
| `GET /api/cards?language=&state=&translation_status=&audio_pending=&q=&offset=0&limit=50` | Список карточек с фильтрами и поиском (`q` по `phrase`/`translation`; `audio_pending=1` — есть хотя бы один `card_audio.pending = 1`); в каждой карточке — блок `audio: {phrase: {...}, context: {...}}` |
| `POST /api/cards` | Создание карточки из читалки: `{language, text, movie_id, context_line_id}` → `201 {card, created: true}` или `200 {card, created: false, context_filled: bool}` (дубль по `lemma`/`phrase_norm`; пустой контекст дозаполняется); `422` для пустого/слишком длинного `text` |
| `PATCH /api/cards/{id}` | `{translation?}` (непустая строка → `translation_status = 'ok'`, кеш не меняется) и/или `{retire: true}` («Уже знаю»: для `word` → `known_words = 'known'`, для `phrase` `known_words` не трогается; затем карточка удаляется) → `200 {card}` или `200 {deleted: true}` |
| `POST /api/cards/{id}/translate` | Повторный перевод `pending`/`error`-карточки: `phrase` + `context_line` → DeepL/кеш → `200 {card}` (`translation`, `translation_status`, `translation_error`) |
| `POST /api/cards/{id}/reset` | Сброс SRS-прогресса до `new` (`review_logs` сохраняются, `revision += 1`) → `200 {card}` |
| `DELETE /api/cards/{id}` | Удаление карточки (для `word` снимает `'learning'` в `known_words`, `'known'` не трогает; `review_logs` сохраняются; `card_audio` удаляется каскадом) → `204` |
| `GET /api/known-words?language=&status=&q=` | Ручное управление словарём: список записей `known_words` |
| `PATCH /api/known-words/{language}/{lemma}` | `{status: 'known'\|'learning'}` → `200 {language, lemma, status, updated_at}` |
| `DELETE /api/known-words/{language}/{lemma}` | Удаление записи из `known_words` → `204` / `404` |
| `GET /review` | Экран сессии повторения (выбор языка `en`/`es`, кнопка «Начать сессию») |
| `GET /api/review/next?language=en\|es&early=0\|1` | `{status: 'card', card: {id, language, card_type, phrase, translation, translation_status, context_line, context_hidden, state, revision, audio: {phrase, context}}, limits: {new_done, new_limit, due_left}}`; `{status: 'waiting', next_in_minutes, card_id?}` (досрочно при `early=1` только для `next_review_at <= now + 30 мин`); `{status: 'done', new_limit_reached: bool}` (`true`, если новых больше нельзя, а просроченных нет) |
| `POST /api/review/{card_id}/rate` | `{rating: 1\|2\|3\|4, state_before, expected_revision}` → `200 {card, next_review_at, limits, next: {status, ...}}`; `409 {error_code: 'stale_card'\|'new_limit_reached', current_card?}` — повторная запись в `review_logs` не выполняется |

### Ключевые контракты
- **`card` (JSON):** `{id, language, card_type, phrase, translation, translation_status, translation_error, movie_id, context_line_id, context_line, state, learning_step, repetitions, interval_days, ease_factor, lapses, revision, last_reviewed_at, next_review_at, created_at, updated_at, audio: {phrase: {audio_url, pending, attempts, error}, context: {audio_url, pending, attempts, error}}}`. Поле `context_line` равно `null` (и `context_hidden = true`), если фильм не просмотрен (`movies.watched = 0`), — текст раскрывается только по явному запросу/кнопке «Показать контекст».
- **`POST /api/cards`:** `card_type` определяется по наличию пробела в нормализованном `text`; для `word` вычисляется `word_key` (§1.3) и сохраняется в `lemma`; `phrase_norm` — по §1.5; `phrase` — исходное выделение (trim, без схлопывания регистра). Дедупликация: `word` по `(language, lemma)`, `phrase` по `(language, phrase_norm)`. При дубле существующая карточка возвращается без пересоздания; `phrase` не меняется; если `context_line IS NULL` — контекст дозаполняется текущей репликой (`context_line_id`, `context_line`).
- **`POST /api/cards/{id}/audio`:** идемпотентен по `(card_id, kind)`; если `audio_path` уже существует и файл на диске — возвращает `200` с `audio_url = /api/audio/<file>`; иначе сбрасывает `attempts = 0`, `pending = 1`, `error = NULL` и запускает генерацию (ответ `202`). Генерация одного `kind` не блокирует другой.
- **Очередь `/api/review/next`:** порядок из §1.7; при `status = 'card'` для `new`-карточек лимит уже учтён (карточка выдаётся, только если `new_done < MAX_NEW_PER_DAY`); `revision` и `state` — обязательные поля запроса `rate`.

---

## 5. Тесты и критерии приёмки

### Обязательные автотесты (`pytest`)
1. **`phrase_norm`:** NFC (combining accents vs composed), диакритика (`sí`/`si`, `él`/`el`), краевая пунктуация (`¿...?!`, `«...»`, `—`, `…`), сохранение `'cause`/`'em`/`'til` и снятие парных `'...'`, `NBSP` и множественные пробелы, замена `’` → `'`.
2. **Парсер субтитров:** UTF-8 BOM, `cp1252`, `CRLF`, SDH `[...]`/`(...)`/`NAME:` (сегмент целиком в скобках удаляется, смысловые скобки сохраняются), снятие ведущего `- ` у одиночной реплики, разбиение многорепличных cue (`- A\n- B`) **до** склейки, запрет склейки строк одной исходной cue (в т.ч. с одинаковыми `start_ms`/`end_ms`) и строк, начинающихся с `- `, склейка только при зазоре `<= 500` мс и отсутствии завершающей пунктуации у последнего **значимого** символа (случаи `Hello."`, `Really?)`, `Wait...»`), `seq_num` после разбиения и склейки перенумерован с `1`, VTT (`STYLE`, `REGION`, `NOTE`, `<v>`, `<c.x>`, `<00:00:00.000>`, `MM:SS.mmm`), отклонение файла без `WEBVTT` → `422`.
3. **Импорт:** идемпотентность (`file_hash` → `409`), ошибки `413` / `415` / `422`, санитизация `source_filename`.
4. **SRS:** полный прогон матрицы `state × rating` (20 переходов), округление `round_half_up`, порог `ease_factor >= 1.3`, граница `04:00` (включая `03:00` и `04:00`/`04:01` в локальной таймзоне: `03:59` относится к прошлому учебному дню, `04:00` — к новому), лимит `MAX_NEW_PER_DAY` **на язык** (`en` и `es` считаются независимо), сброс прогресса сохраняет `review_logs` и снова расходует лимит, сохранение `review_logs` при удалении карточки.
5. **Идентичность карточек:** `run` / `runs` / `running` сходятся в одну `word`-карточку; `don't` ≠ `do`, `won't` ≠ `will`, `it's` ≠ `it` (сокращение хранится как `word_key`); ES-клитики (`dámelo`) не сливаются с инфинитивом; фраза `run into` создаёт отдельную `phrase`-карточку; повторное добавление `phrase` возвращает существующую карточку и дозаполняет пустой `context_line`; retire `phrase` удаляет карточку без изменения `known_words`; удаление `word`-карточки убирает `'learning'` из `known_words`, но не трогает `'known'`; контекст из «До просмотра» — первое вхождение `surface_top` по `seq_num`, fallback на любую форму с тем же `word_key`.
6. **Перевод и кеш:** успех → `ok`; нет ключа / `403` / `456` → `error`; таймаут / `429` / `5xx` после ретраев → `pending`; на `456` и `403` ретраев нет; `456` немедленно инвалидирует кеш `/v2/usage` (следующий запрос снова читает usage); ошибки не пишутся в `translation_cache`; ручная правка `translation` не меняет кеш; `POST /api/cards/{id}/translate` допереводит `pending`/`error`-карточку.
7. **TTS:** один воркер; `card_audio` раздельно по `kind`; ошибка/лимит `phrase` не блокирует `context`; автогенерация выполняется только при `attempts < 3`, на 4-й попытке не запускается; ручной повтор сбрасывает `attempts` в `0`; успех ставит `audio_path`, `pending = 0`, `error = NULL`; `CHECK (audio_path IS NULL OR pending = 0)`; `asyncio.Lock` по хешу (параллельные запросы не генерируют файл дважды); идемпотентность `POST /api/cards/{id}/audio` при уже готовом файле.
8. **Сессия и API:** повторный `POST /api/review/{card_id}/rate` с тем же `state`/`expected_revision` → `409 stale_card`, второй записи в `review_logs` нет (в т.ч. два запроса в одну и ту же секунду); устаревший `expected_revision` после сброса/ручной правки → `409`; оценка `new` при исчерпанном лимите → `409 new_limit_reached`; порядок очереди (`learning`/`relearning` → `review` → `new`) и экран «следующая через N мин» / «Показать досрочно» только для `<= 30 мин`; `early=1` не выдаёт карточку со сроком `> 30 мин`.
9. **Статистика (`/api/stats`):** «Новых сегодня» и лимит раздельно по `en`/`es`; streak общий по языкам; retention за 30 учебных дней общий; учебный день на границе `04:00` по `APP_TZ`; счётчики `card_audio.pending` по `kind` и `translation_status != 'ok'`.
10. **Безопасность аудио:** отклонение path traversal в `GET /api/audio/{filename}` (`../`, абсолютные пути, неверный хеш → `400`/`404`).

### Критерии приёмки по экранам (проверка на реальном телефоне)
- **Импорт:** загрузка `.srt` и `.vtt` с телефона, повторная загрузка того же файла даёт понятную ошибку дубликата, фильм можно переименовать, отметить просмотренным и удалить.
- **До просмотра:** показана порция из 20–30 лемм без `PROPN` и уже известных слов; «Знаю» скрывает слово; «Учить» создаёт карточку даже при отключённом DeepL (со статусом `pending`/`error`); пагинация не сбрасывает и не дублирует слова.
- **Читалка:** тап по слову и выбор диапазона фразы работают без конфликта с системным меню телефона; доступна кнопка перевода всей строки; повторное добавление `running` при существующем `run` не создаёт дубль; повторное добавление фразы с пустым контекстом дозаполняет контекст.
- **Карточки / словарь:** работают поиск, ручная правка перевода (не затирает кеш), доперевод `pending`/`error` (включая инвалидацию квоты после `456`), сброс прогресса, «Уже знаю» и удаление с сохранением статистики; переключение `known ↔ learning` и удаление в словаре.
- **Сессия повторения:** аудио разблокируется кнопкой «Начать сессию» и далее проигрывается автоматически; язык `en`/`es` не смешивается; при исчерпании очереди с оставшимся `learning` показывается «через N мин» и кнопка «Показать досрочно»; повторная отправка оценки не дублирует запись и показывает актуальное состояние; лимит новых на язык и раздельная статистика по языкам на экране `/stats`.

---

## 6. Реалистичный план разработки (16–20 вечеров)

- **Этап 1 — Фундамент, импорт и чтение (4–5 вечеров):**
  FastAPI, SQLite + `.sql`-миграции (`foreign_keys = ON` на каждом коннекте), конфигурация env, парсер `.srt`/`.vtt` + кодировки + разбиение многорепличных cue + безопасная склейка, `phrase_norm`, DeepL (`context`, ретраи, `GET /v2/usage`) + кеш, мобильная читалка с тап-диапазоном, тесты парсера и нормализации, `/healthz`.
- **Этап 2 — Карточки, TTS и SRS (4–5 вечеров):**
  `card_type` + partial unique indexes, переходы `known_words ↔ cards`, CRUD карточек и фильмов, TTS по требованию (`edge-tts` + lock + безопасная раздача `/api/audio/{filename}`), полная таблица SRS + `04:00` + `review_logs` + `/stats`, тесты SRS и идентичности карточек.
- **Этап 3 — Фильтр «До просмотра» (2–3 вечера):**
  `spaCy` (`en_core_web_sm`, `es_core_news_sm`) с обработкой EN-сокращений, фильтр `PROPN`, частотная сортировка, порции 20–30 слов, создание карточек с `translation_status = 'pending'/'error'` при сбоях DeepL, скрытие контекста для `movies.watched = 0`.
- **Этап 4 — Docker, HTTPS, PWA и телефон (4–5 вечеров):**
  Docker Compose с named volumes, `tailscale serve` (HTTPS), Service Worker (кеш оболочки и статики), манифест PWA, скрипт бэкапа и очистки сиротских `.mp3`, прогон приёмочных критериев и полировка UX на реальном телефоне.
- **Резерв на баги и реальные субтитры (2 вечера).**
