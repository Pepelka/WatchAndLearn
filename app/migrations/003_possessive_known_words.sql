-- Притяжательные формы на `'s` в known_words сворачиваются к базовой лемме (§1.3).
-- EN-сокращения (it's, that's, he's, let's, …) не трогаем — они остаются word_key.
-- Существующая запись базовой леммы имеет приоритет (INSERT OR IGNORE).

INSERT OR IGNORE INTO known_words (language, lemma, status, updated_at)
SELECT language,
       substr(lemma, 1, length(lemma) - 2),
       status,
       updated_at
FROM known_words
WHERE lemma LIKE '%''s'
  AND length(lemma) > 2
  AND lower(substr(lemma, 1, length(lemma) - 2)) NOT IN (
      'it', 'that', 'there', 'what', 'who', 'he', 'she',
      'let', 'here', 'where', 'when', 'why', 'how', 'this'
  );

DELETE FROM known_words
WHERE lemma LIKE '%''s'
  AND length(lemma) > 2
  AND lower(substr(lemma, 1, length(lemma) - 2)) NOT IN (
      'it', 'that', 'there', 'what', 'who', 'he', 'she',
      'let', 'here', 'where', 'when', 'why', 'how', 'this'
  );

-- Старые word-карточки с посессивным 's (если есть): сворачиваем к базовой лемме,
-- только когда карточки с такой леммой ещё нет (иначе не трогаем из-за UNIQUE).
UPDATE cards
SET lemma = substr(lemma, 1, length(lemma) - 2),
    phrase = CASE
        WHEN lower(phrase) LIKE '%''s' AND length(phrase) > 2 THEN substr(phrase, 1, length(phrase) - 2)
        ELSE phrase
    END,
    phrase_norm = CASE
        WHEN lower(phrase_norm) LIKE '%''s' AND length(phrase_norm) > 2 THEN substr(phrase_norm, 1, length(phrase_norm) - 2)
        ELSE phrase_norm
    END
WHERE card_type = 'word'
  AND lemma LIKE '%''s'
  AND length(lemma) > 2
  AND lower(substr(lemma, 1, length(lemma) - 2)) NOT IN (
      'it', 'that', 'there', 'what', 'who', 'he', 'she',
      'let', 'here', 'where', 'when', 'why', 'how', 'this'
  )
  AND NOT EXISTS (
      SELECT 1 FROM cards c2
      WHERE c2.language = cards.language
        AND c2.card_type = 'word'
        AND c2.lemma = substr(cards.lemma, 1, length(cards.lemma) - 2)
  );
