-- Пользовательские настройки лексического фильтра «До просмотра» (§1.4).
-- Порог Zipf хранится для каждого языка отдельно (en: 4.3, es: 4.6 по умолчанию).

CREATE TABLE user_lexicon_prefs (
    language TEXT PRIMARY KEY CHECK (language IN ('en', 'es')),
    zipf_cutoff REAL NOT NULL CHECK (zipf_cutoff >= 0.0 AND zipf_cutoff <= 8.0),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
