-- MVP v1.4: начальная схема (см. mvp.md §3).
-- updated_at обновляется приложением при каждом UPDATE.
-- revision увеличивается на 1 при каждом UPDATE карточки (включая оценку,
-- сброс прогресса и правку перевода) — пара (state, revision) защищает
-- от двойной отправки оценки (§1.7).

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
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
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
