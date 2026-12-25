"""Unit-тесты лексического фильтра «До просмотра» (§1.4)."""
from __future__ import annotations

import pytest

from app.nlp import Token
from app.nlp.lexical_filter import (
    ALLOWED_POS,
    DEFAULT_ZIPF_CUTOFF,
    EXCLUDED_ENTITIES,
    ZIPF_MAX,
    ZIPF_MIN,
    build_lexicon,
    build_lexicon_for_db,
    clamp_cutoff,
    filter_movie_words,
    filter_tokens_with_set,
    get_zipf_cutoff,
    lexicon_prefs,
    preset_for,
    set_zipf_cutoff,
    zipf_frequency,
)


def tok(text, pos="NOUN", *, key=None, ent="", stop=False, proper=False, number=False, interj=False):
    norm = text.lower()
    return Token(
        text=text,
        norm=norm,
        key=key or norm,
        len_=pos,
        is_stop=stop,
        is_proper=proper,
        is_number=number,
        is_interj=interj,
        ent_type=ent,
    )


def fake_zipf(table):
    def fn(lemma, lang):
        return table.get(lemma, 2.0)

    return fn


# ---------------------------------------------------------------- POS / entities
def test_funnel_known_cards_pos_entities_zipf():
    lines = [
        "alpha bravo charlie delta echo foxtrot golf hotel india juliet",
    ]
    tokens = [
        tok("alpha", "NOUN"),                       # известное → known
        tok("bravo", "VERB"),                       # в карточках → cards
        tok("charlie", "DET"),                      # не та часть речи → pos
        tok("delta", "NOUN", ent="PERSON"),         # сущность PERSON → proper_entity
        tok("echo", "VERB", ent="GPE"),             # сущность GPE → proper_entity
        tok("foxtrot", "ADJ", ent="LOC"),           # сущность LOC → proper_entity
        tok("golf", "ADV", ent="ORG"),              # сущность ORG → proper_entity
        tok("hotel", "PROPN"),                      # имя собственное → proper_entity
        tok("india", "NOUN"),                       # слишком частое (zipf >= cutoff) → zipf
        tok("juliet", "NOUN"),                      # остаётся
        tok("juliet", "NOUN"),                      # повтор → count = 2
    ]

    def analyze(text, lang):
        return tokens

    zipf = fake_zipf({"juliet": 2.5, "india": 5.0, "alpha": 2.0, "bravo": 2.0, "charlie": 2.0,
                      "delta": 2.0, "echo": 2.0, "foxtrot": 2.0, "golf": 2.0, "hotel": 2.0})

    res = build_lexicon(
        lines,
        "en",
        known={"alpha"},
        cards={"bravo"},
        zipf_cutoff=4.3,
        analyze=analyze,
        zipf_function=zipf,
    )
    f = res.funnel
    assert f.total == 10
    assert f.known == 1
    assert f.cards == 1
    assert f.pos == 1
    assert f.proper_entity == 5
    assert f.zipf == 1
    assert f.kept == 1
    assert f.repeated == 1
    assert [w.lemma for w in res.items] == ["juliet"]
    assert res.items[0].frequency == 2 and res.items[0].occurrences == 2
    assert res.items[0].zipf == 2.5 and res.items[0].lemma_pos == "NOUN"


def test_only_allowed_pos_and_blocked_entities():
    assert ALLOWED_POS == {"NOUN", "VERB", "ADJ", "ADV"}
    assert EXCLUDED_ENTITIES == {"PERSON", "GPE", "LOC", "ORG"}
    tokens = [
        tok("keepnoun", "NOUN"),
        tok("keepverb", "VERB"),
        tok("keepadj", "ADJ"),
        tok("keepadv", "ADV"),
        tok("dropdet", "DET"),
        tok("droppron", "PRON"),
        tok("droppunct", "PUNCT"),
        tok("dropnum", "NUM"),
        tok("droppropn", "PROPN"),
        tok("dropstop", "NOUN", stop=True),
        tok("dropnumtok", "NOUN", number=True),
        tok("dropinterj", "NOUN", interj=True),
        tok("mister", "NOUN", ent="PERSON"),
        tok("paris", "NOUN", ent="GPE"),
        tok("london", "NOUN", ent="LOC"),
        tok("acme", "NOUN", ent="ORG"),
    ]
    res = build_lexicon(
        ["x"], "en", zipf_cutoff=4.3,
        analyze=lambda text, lang: tokens,
        zipf_function=lambda lemma, lang: 2.0,
    )
    assert {w.lemma for w in res.items} == {"keepnoun", "keepverb", "keepadj", "keepadv"}
    # DET/PRON/PUNCT/NUM → pos (4); PROPN и PERSON/GPE/LOC/ORG → proper_entity (5);
    # stop/number/interj отсеяны до агрегации (итого total 13).
    assert res.funnel.pos == 4
    assert res.funnel.proper_entity == 5
    assert res.funnel.total == 13


# ---------------------------------------------------------------- cutoff en/es
def test_default_cutoffs_and_threshold_rule():
    assert DEFAULT_ZIPF_CUTOFF == {"en": 4.3, "es": 4.6}
    assert ZIPF_MIN == 3.0 and ZIPF_MAX == 5.5
    # zipf >= cutoff отсекается; строго меньше — остаётся.
    tokens = [tok("borderline", "NOUN"), tok("glacier", "NOUN"), tok("thunder", "NOUN")]
    res = build_lexicon(
        ["x"], "en", zipf_cutoff=4.3,
        analyze=lambda text, lang: tokens,
        zipf_function=fake_zipf({"borderline": 4.3, "glacier": 4.29, "thunder": 4.31}),
    )
    assert [w.lemma for w in res.items] == ["glacier"]
    assert res.funnel.zipf == 2
    # Для испанского дефолт 4.6.
    res_es = build_lexicon(
        ["x"], "es",
        analyze=lambda text, lang: tokens,
        zipf_function=fake_zipf({"borderline": 4.5, "glacier": 4.59, "thunder": 4.6}),
    )
    assert res_es.zipf_cutoff == 4.6
    assert {w.lemma for w in res_es.items} == {"borderline", "glacier"}
    # Низкий cutoff оставляет меньше слов, высокий — больше (zipf 4.0: < 5.0, но >= 3.0).
    low = build_lexicon(["x"], "en", zipf_cutoff=3.0, analyze=lambda t, l: tokens, zipf_function=lambda l, g: 4.0)
    high = build_lexicon(["x"], "en", zipf_cutoff=5.0, analyze=lambda t, l: tokens, zipf_function=lambda l, g: 4.0)
    assert low.funnel.kept == 0 and high.funnel.kept == 3


def test_invalid_language_raises():
    with pytest.raises(ValueError):
        build_lexicon(["x"], "de")


# ---------------------------------------------------------------- сортировка
def test_sort_repeated_first_then_rare():
    tokens = [
        tok("singlecommon", "NOUN"),     # 1×, zipf 3.0
        tok("singlerare", "NOUN"),       # 1×, zipf 2.0
        tok("repcommon", "NOUN"),        # 2×, zipf 3.5
        tok("repcommon", "NOUN"),
        tok("reprarer", "NOUN"),         # 2×, zipf 2.5
        tok("reprarer", "NOUN"),
        tok("reprarest", "NOUN"),        # 3×, zipf 3.0
        tok("reprarest", "NOUN"),
        tok("reprarest", "NOUN"),
    ]
    zipf = fake_zipf({
        "singlecommon": 3.0, "singlerare": 2.0,
        "repcommon": 3.5, "reprarer": 2.5, "reprarest": 3.0,
    })
    res = build_lexicon(
        ["x"], "en", zipf_cutoff=4.3,
        analyze=lambda text, lang: tokens,
        zipf_function=zipf,
    )
    lemmas = [w.lemma for w in res.items]
    # Сначала count >= 2 (внутри — по возрастанию zipf: reprarer 2.5, reprarest 3.0, repcommon 3.5),
    # затем count == 1 (singlerare 2.0, singlecommon 3.0).
    assert lemmas == ["reprarer", "reprarest", "repcommon", "singlerare", "singlecommon"]
    assert res.funnel.kept == 5 and res.funnel.repeated == 3
    assert res.items[0].frequency == 2 and res.items[1].frequency == 3


# ---------------------------------------------------------------- surface_top / агрегация
def test_surface_top_and_lemma_aggregation():
    def analyze(text, lang):
        return [
            tok("Running", "VERB", key="run"),
            tok("runs", "VERB", key="run"),
            tok("ran", "VERB", key="run"),
        ]

    res = build_lexicon(["x"], "en", zipf_cutoff=4.3, analyze=analyze, zipf_function=lambda l, g: 2.0)
    assert len(res.items) == 1
    w = res.items[0]
    assert w.lemma == "run" and w.frequency == 3 and w.surface_top == "running"


def test_possessive_s_folds_to_base_and_aggregates():
    """Притяжательное `'s` сливается с базовым словом (subject's → subject), а сокращения — нет."""
    tokens = [
        tok("subject", "NOUN"),
        tok("subject's", "NOUN", key="subject"),
        tok("subject's", "NOUN", key="subject"),
        tok("it's", "NOUN", key="it's"),
        tok("mind", "NOUN"),
    ]
    res = build_lexicon(
        ["x"], "en", zipf_cutoff=4.3,
        analyze=lambda text, lang: tokens,
        zipf_function=lambda l, g: 2.0,
    )
    by_lemma = {w.lemma: w for w in res.items}
    assert "subject's" not in by_lemma
    assert by_lemma["subject"].frequency == 3
    assert by_lemma["subject"].surface_top == "subject"
    assert by_lemma["it's"].frequency == 1
    assert "it" not in by_lemma


def test_possessive_s_with_heuristic_nlp_end_to_end():
    """Без инъекции: HeuristicNlp даёт subject's → subject, it's остаётся it's."""
    lines = ["The subject's mind is subtle, it's an art. The subject's prejudice."]
    res = build_lexicon(lines, "en", zipf_cutoff=8.0)
    by_lemma = {w.lemma: w for w in res.items}
    assert "subject's" not in by_lemma and "subject" in by_lemma
    assert by_lemma["subject"].frequency == 2
    assert by_lemma["it's"].frequency == 1


def test_fallback_analyzer_without_spacy():
    lines = ["The glacier was beautiful.", "I am running fast.", "Do not stop running now."]
    res = build_lexicon(lines, "en", zipf_cutoff=4.3)
    # На эвристике без spaCy всё работает и не падает.
    assert res.language == "en" and res.zipf_cutoff == 4.3
    assert res.funnel.total >= res.funnel.kept
    assert all(w.lemma_pos in ALLOWED_POS for w in res.items)


def test_zipf_frequency_fallback_is_deterministic():
    a = zipf_frequency("glacier", "en")
    b = zipf_frequency("glacier", "en")
    assert a == b and 0.0 <= a <= 8.0
    assert zipf_frequency("", "en") == 0.0
    assert zipf_frequency("x", "de") == 0.0
    assert zipf_frequency("the", "en") > zipf_frequency("glacier", "en")


# ---------------------------------------------------------------- clamp / preset
def test_clamp_and_preset():
    assert clamp_cutoff(2.0, "en") == 3.0
    assert clamp_cutoff(9.0, "en") == 5.5
    assert clamp_cutoff(4.26, "en") == 4.3
    assert clamp_cutoff("bad", "es") == 4.6
    assert preset_for(3.6) == "B1"
    assert preset_for(4.3) == "B2"
    assert preset_for(4.9) == "C1"
    assert preset_for(4.0) is None


# ---------------------------------------------------------------- user_lexicon_prefs
def test_zipf_prefs_persist_in_sqlite(tmp_path):
    from app.db import apply_migrations, connect

    db = str(tmp_path / "t.sqlite3")
    apply_migrations(db)
    conn = connect(db)
    try:
        # По умолчанию — en 4.3, es 4.6.
        assert get_zipf_cutoff(conn, "en") == 4.3
        assert get_zipf_cutoff(conn, "es") == 4.6
        assert set_zipf_cutoff(conn, "en", 3.8) == 3.8
        conn.commit()
        assert get_zipf_cutoff(conn, "en") == 3.8
        # Повторный вызов — UPSERT, а не дубликат.
        assert set_zipf_cutoff(conn, "en", 5.0) == 5.0
        conn.commit()
        rows = conn.execute("SELECT language, zipf_cutoff FROM user_lexicon_prefs ORDER BY language").fetchall()
        assert [(r["language"], r["zipf_cutoff"]) for r in rows] == [("en", 5.0)]
        # Клэмп диапазона.
        assert set_zipf_cutoff(conn, "es", 99) == 5.5
        conn.commit()
        prefs = lexicon_prefs(conn)
        assert prefs["en"]["zipf_cutoff"] == 5.0 and prefs["en"]["preset"] is None
        assert prefs["es"]["zipf_cutoff"] == 5.5
        with pytest.raises(ValueError):
            set_zipf_cutoff(conn, "de", 4.0)
    finally:
        conn.close()


# ---------------------------------------------------------------- DB integration
def test_build_lexicon_for_db_uses_known_cards_and_prefs(tmp_path):
    from app.db import apply_migrations, connect

    db = str(tmp_path / "t.sqlite3")
    apply_migrations(db)
    conn = connect(db)
    try:
        cur = conn.execute(
            "INSERT INTO movies (title, language, source, source_filename, file_hash, watched) "
            "VALUES ('M', 'en', 'upload', 'm.srt', 'hash1', 0)"
        )
        movie_id = cur.lastrowid
        lines = ["alpha bravo charlie delta", "alpha bravo"]
        conn.executemany(
            "INSERT INTO subtitle_lines (movie_id, seq_num, start_ms, end_ms, text) VALUES (?, ?, ?, ?, ?)",
            [(movie_id, i + 1, i * 1000, i * 1000 + 900, t) for i, t in enumerate(lines)],
        )
        conn.execute(
            "INSERT INTO known_words (language, lemma, status) VALUES ('en', 'alpha', 'known')"
        )
        # learning НЕ должен вычитаться на шаге known.
        conn.execute(
            "INSERT INTO known_words (language, lemma, status) VALUES ('en', 'delta', 'learning')"
        )
        conn.execute(
            "INSERT INTO cards (language, card_type, phrase, phrase_norm, lemma, translation, translation_status) "
            "VALUES ('en', 'word', 'bravo', 'bravo', 'bravo', 'x', 'ok')"
        )
        conn.commit()
        set_zipf_cutoff(conn, "en", 3.0)
        conn.commit()

        tokens = [tok("alpha", "NOUN"), tok("bravo", "NOUN"), tok("charlie", "NOUN"), tok("delta", "NOUN")]

        class Nlp:
            def analyze(self, text, lang):
                return tokens

        res = build_lexicon_for_db(conn, movie_id, Nlp(), zipf_function=lambda l, g: 2.0)
        assert res.zipf_cutoff == 3.0  # порог взят из user_lexicon_prefs
        assert res.funnel.known == 1   # только alpha (status='known')
        assert res.funnel.cards == 1   # bravo
        assert [w.lemma for w in res.items] == ["charlie", "delta"]
        with pytest.raises(LookupError):
            build_lexicon_for_db(conn, 999, Nlp())
    finally:
        conn.close()


def test_aliases_equivalent():
    tokens = [tok("alpha", "NOUN"), tok("beta", "NOUN")]
    kwargs = dict(analyze=lambda t, l: tokens, zipf_function=lambda l, g: 2.0)
    a = build_lexicon(["x"], "en", **kwargs)
    b = filter_movie_words(["x"], "en", known_words={"alpha"}, existing_cards={"beta"}, **kwargs)
    c = filter_tokens_with_set(["x"], "en", known={"alpha"}, cards={"beta"}, **kwargs)
    assert b.funnel.kept == 0 and c.funnel.kept == 0 and b.funnel.known == 1 and b.funnel.cards == 1
    assert a.funnel.kept == 2


def test_migration_003_folds_possessive_known_words(tmp_path):
    from app.db import apply_migrations, connect

    db = str(tmp_path / "t.sqlite3")
    apply_migrations(db)
    conn = connect(db)
    try:
        rows = [
            ("en", "subject's", "known"),
            ("en", "subject", "learning"),
            ("en", "security's", "known"),
            ("en", "it's", "known"),
            ("en", "don't", "known"),
            ("en", "let's", "known"),
        ]
        conn.executemany(
            "INSERT INTO known_words (language, lemma, status) VALUES (?, ?, ?)", rows
        )
        conn.commit()
        # Откатываем schema_migrations к 002 и применяем 003 заново на данных.
        conn.execute("DELETE FROM schema_migrations WHERE version LIKE '003_%'")
        conn.commit()
        applied = apply_migrations(db)
        assert applied == ["003_possessive_known_words"]
        got = {
            r["lemma"]: r["status"]
            for r in conn.execute("SELECT lemma, status FROM known_words WHERE language='en'")
        }
        assert "subject's" not in got and "security's" not in got
        assert got["subject"] == "learning"  # приоритет у более свежей записи
        assert got["security"] == "known"
        # Сокращения не тронуты.
        assert got["it's"] == "known" and got["don't"] == "known" and got["let's"] == "known"
    finally:
        conn.close()
