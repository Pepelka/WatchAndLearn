"""Бизнес-логика: фильмы, карточки, словарь, «До просмотра», сессия, статистика."""
from __future__ import annotations

import hashlib
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..config import Settings
from ..db import utc_now
from ..nlp import BaseNlp, Token
from ..normalize import is_possessive_s, is_single_word, phrase_norm, word_key
from ..srs import (
    SrsCard,
    apply_rating,
    parse_utc,
    study_day_bounds_utc,
    format_utc,
)
from ..subtitles import SubtitleError, parse_subtitles
from ..translate import DeepLClient, TranslateOutcome


class ApiError(Exception):
    def __init__(self, status_code: int, error_code: str, detail: str = "") -> None:
        super().__init__(detail or error_code)
        self.status_code = status_code
        self.error_code = error_code
        self.detail = detail or error_code


# ---------------------------------------------------------------------------
# Фильмы и импорт
# ---------------------------------------------------------------------------

def _sanitize_filename(name: str) -> str:
    name = (name or "").replace("\x00", "")
    # Только базовое имя, без путей (Windows и POSIX).
    name = name.replace("\\", "/").split("/")[-1]
    name = Path(name).name
    return name[:255]


def import_movie(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    filename: str,
    data: bytes,
    language: str,
    title: str | None,
) -> dict:
    if language not in ("en", "es"):
        raise ApiError(422, "invalid_language", "language должен быть en или es")
    safe_name = _sanitize_filename(filename)
    ext = safe_name.lower().rsplit(".", 1)[-1] if "." in safe_name else ""
    if ext not in ("srt", "vtt"):
        raise ApiError(415, "unsupported_media_type", "Поддерживаются только .srt и .vtt")
    max_bytes = settings.max_upload_mb * 1024 * 1024
    if len(data) > max_bytes:
        raise ApiError(413, "payload_too_large", f"Файл больше {settings.max_upload_mb} MB")
    if not data:
        raise ApiError(422, "empty_file", "Пустой файл")
    file_hash = hashlib.sha256(data).hexdigest()
    if conn.execute("SELECT 1 FROM movies WHERE file_hash = ?", (file_hash,)).fetchone():
        raise ApiError(409, "duplicate_file", "Файл с таким содержимым уже загружен")
    try:
        cues = parse_subtitles(data, safe_name)
    except SubtitleError as exc:
        raise ApiError(422, "invalid_subtitles", str(exc)) from exc
    movie_title = (title or "").strip() or (safe_name.rsplit(".", 1)[0] if "." in safe_name else safe_name)
    now = utc_now()
    cur = conn.execute(
        "INSERT INTO movies (title, language, source, source_filename, file_hash, watched, created_at) "
        "VALUES (?, ?, 'upload', ?, ?, 0, ?)",
        (movie_title, language, safe_name, file_hash, now),
    )
    movie_id = cur.lastrowid
    conn.executemany(
        "INSERT INTO subtitle_lines (movie_id, seq_num, start_ms, end_ms, text) VALUES (?, ?, ?, ?, ?)",
        [(movie_id, i + 1, c.start_ms, c.end_ms, c.text) for i, c in enumerate(cues)],
    )
    return get_movie(conn, movie_id)


def get_movie(conn: sqlite3.Connection, movie_id: int) -> dict:
    row = conn.execute(
        "SELECT m.*, (SELECT COUNT(*) FROM subtitle_lines s WHERE s.movie_id = m.id) AS lines_count "
        "FROM movies m WHERE m.id = ?",
        (movie_id,),
    ).fetchone()
    if row is None:
        raise ApiError(404, "movie_not_found", "Фильм не найден")
    return {
        "id": row["id"],
        "title": row["title"],
        "language": row["language"],
        "source": row["source"],
        "source_filename": row["source_filename"],
        "file_hash": row["file_hash"],
        "watched": row["watched"],
        "lines_count": row["lines_count"],
        "created_at": row["created_at"],
    }


def list_movies(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT m.*, (SELECT COUNT(*) FROM subtitle_lines s WHERE s.movie_id = m.id) AS lines_count "
        "FROM movies m ORDER BY m.created_at DESC, m.id DESC"
    ).fetchall()
    return [
        {
            "id": r["id"],
            "title": r["title"],
            "language": r["language"],
            "watched": r["watched"],
            "lines_count": r["lines_count"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


def update_movie(conn: sqlite3.Connection, movie_id: int, *, title: str | None = None, watched: int | None = None) -> dict:
    if conn.execute("SELECT 1 FROM movies WHERE id = ?", (movie_id,)).fetchone() is None:
        raise ApiError(404, "movie_not_found", "Фильм не найден")
    sets: list[str] = []
    params: list = []
    if title is not None:
        t = title.strip()
        if not t:
            raise ApiError(422, "empty_title", "title не может быть пустым")
        sets.append("title = ?")
        params.append(t)
    if watched is not None:
        if watched not in (0, 1):
            raise ApiError(422, "invalid_watched", "watched должен быть 0 или 1")
        sets.append("watched = ?")
        params.append(int(watched))
    if sets:
        params.append(movie_id)
        conn.execute(f"UPDATE movies SET {', '.join(sets)} WHERE id = ?", params)
    return get_movie(conn, movie_id)


def delete_movie(conn: sqlite3.Connection, movie_id: int) -> None:
    cur = conn.execute("DELETE FROM movies WHERE id = ?", (movie_id,))
    if cur.rowcount == 0:
        raise ApiError(404, "movie_not_found", "Фильм не найден")


def get_script_lines(conn: sqlite3.Connection, movie_id: int, after_seq: int = 0, limit: int = 200) -> dict:
    if conn.execute("SELECT 1 FROM movies WHERE id = ?", (movie_id,)).fetchone() is None:
        raise ApiError(404, "movie_not_found", "Фильм не найден")
    limit = max(1, min(500, limit))
    rows = conn.execute(
        "SELECT id, seq_num, start_ms, end_ms, text FROM subtitle_lines "
        "WHERE movie_id = ? AND seq_num > ? ORDER BY seq_num ASC LIMIT ?",
        (movie_id, after_seq, limit + 1),
    ).fetchall()
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [dict(r) for r in rows],
        "has_more": has_more,
        "next_after_seq": rows[-1]["seq_num"] if rows else after_seq,
    }


# ---------------------------------------------------------------------------
# known_words
# ---------------------------------------------------------------------------

def upsert_known(conn: sqlite3.Connection, language: str, lemma: str, status: str) -> dict:
    if status not in ("known", "learning"):
        raise ApiError(422, "invalid_status", "status должен быть known или learning")
    key = phrase_norm(lemma)
    if not key:
        raise ApiError(422, "invalid_lemma", "Пустая лемма")
    now = utc_now()
    conn.execute(
        "INSERT INTO known_words (language, lemma, status, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(language, lemma) DO UPDATE SET status = excluded.status, updated_at = excluded.updated_at",
        (language, key, status, now),
    )
    return {"language": language, "lemma": key, "status": status, "updated_at": now}


def set_known_status(conn: sqlite3.Connection, language: str, lemma: str, status: str) -> dict:
    if language not in ("en", "es"):
        raise ApiError(404, "not_found", "Язык не найден")
    key = phrase_norm(lemma)
    if status not in ("known", "learning"):
        raise ApiError(422, "invalid_status", "status должен быть known или learning")
    now = utc_now()
    cur = conn.execute(
        "UPDATE known_words SET status = ?, updated_at = ? WHERE language = ? AND lemma = ?",
        (status, now, language, key),
    )
    if cur.rowcount == 0:
        raise ApiError(404, "known_word_not_found", "Слово не найдено в словаре")
    return {"language": language, "lemma": key, "status": status, "updated_at": now}


def delete_known(conn: sqlite3.Connection, language: str, lemma: str) -> None:
    key = phrase_norm(lemma)
    cur = conn.execute("DELETE FROM known_words WHERE language = ? AND lemma = ?", (language, key))
    if cur.rowcount == 0:
        raise ApiError(404, "known_word_not_found", "Слово не найдено в словаре")


def list_known(conn: sqlite3.Connection, language: str | None = None, status: str | None = None, q: str | None = None) -> list[dict]:
    sql = "SELECT language, lemma, status, updated_at FROM known_words WHERE 1=1"
    params: list = []
    if language:
        sql += " AND language = ?"
        params.append(language)
    if status:
        sql += " AND status = ?"
        params.append(status)
    if q:
        sql += " AND lemma LIKE ?"
        params.append(f"%{phrase_norm(q)}%")
    sql += " ORDER BY updated_at DESC, lemma ASC"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


# ---------------------------------------------------------------------------
# «До просмотра»: анализ фильма
# ---------------------------------------------------------------------------

@dataclass
class _WordAgg:
    key: str
    lemma: str
    total: int
    surface_counts: dict[str, int]
    first_line_id: dict[str, int]
    first_seq: dict[str, int]
    first_line_text: dict[str, str]
    first_any: tuple[int, int, str] | None = None  # (seq, line_id, text)


@dataclass
class PrewatchWord:
    lemma: str          # word_key
    surface_top: str
    frequency: int
    first_line_id: int
    first_line_text: str
    first_seq: int


def analyze_movie(conn: sqlite3.Connection, movie_id: int, nlp: BaseNlp) -> list[PrewatchWord]:
    """Список уникальных word_key фильма с частотой и первым вхождением (§1.3, §1.4)."""
    movie = conn.execute("SELECT id, language FROM movies WHERE id = ?", (movie_id,)).fetchone()
    if movie is None:
        raise ApiError(404, "movie_not_found", "Фильм не найден")
    lang = movie["language"]
    lines = conn.execute(
        "SELECT id, seq_num, text FROM subtitle_lines WHERE movie_id = ? ORDER BY seq_num ASC",
        (movie_id,),
    ).fetchall()
    aggs: dict[str, _WordAgg] = {}
    for line in lines:
        tokens: list[Token] = nlp.analyze(line["text"], lang)
        for idx, tok in enumerate(tokens):
            if tok.is_number or tok.is_proper or tok.is_stop or tok.is_interj:
                continue
            key = tok.key
            if not key:
                continue
            agg = aggs.get(key)
            if agg is None:
                agg = _WordAgg(key, key, 0, {}, {}, {}, {}, None)
                aggs[key] = agg
            agg.total += 1
            surf = tok.norm_surface if hasattr(tok, "norm_surface") else tok.norm
            # Притяжательный 's показываем базовой формой (subject's → subject).
            if is_possessive_s(surf):
                surf = phrase_norm(surf[:-2]) or surf
            agg.surface_counts[surf] = agg.surface_counts.get(surf, 0) + 1
            if surf not in agg.first_seq or line["seq_num"] < agg.first_seq[surf]:
                agg.first_seq[surf] = line["seq_num"]
                agg.first_line_id[surf] = line["id"]
                agg.first_line_text[surf] = line["text"]
            if agg.first_any is None or line["seq_num"] < agg.first_any[0]:
                agg.first_any = (line["seq_num"], line["id"], line["text"])
    result: list[PrewatchWord] = []
    for key, agg in aggs.items():
        # surface_top — самая частая поверхностная форма; при равенстве — раньше встретилась.
        top = sorted(
            agg.surface_counts.items(), key=lambda kv: (-kv[1], agg.first_seq[kv[0]])
        )[0][0]
        result.append(
            PrewatchWord(
                lemma=key,
                surface_top=top,
                frequency=agg.total,
                first_line_id=agg.first_line_id[top],
                first_line_text=agg.first_line_text[top],
                first_seq=agg.first_seq[top],
            )
        )
    result.sort(key=lambda w: (-w.frequency, w.first_seq, w.lemma))
    return result


def prewatch_page(conn: sqlite3.Connection, movie_id: int, nlp: BaseNlp, offset: int = 0, limit: int = 25) -> dict:
    if limit < 20 or limit > 30:
        limit = 25
    offset = max(0, offset)
    movie = conn.execute("SELECT language FROM movies WHERE id = ?", (movie_id,)).fetchone()
    if movie is None:
        raise ApiError(404, "movie_not_found", "Фильм не найден")
    lang = movie["language"]
    known = {
        r["lemma"]
        for r in conn.execute("SELECT lemma FROM known_words WHERE language = ?", (lang,)).fetchall()
    }
    existing = {
        r["lemma"]
        for r in conn.execute(
            "SELECT lemma FROM cards WHERE language = ? AND card_type = 'word'", (lang,)
        ).fetchall()
    }
    words = [
        w for w in analyze_movie(conn, movie_id, nlp)
        if w.lemma not in known and w.lemma not in existing
    ]
    total = len(words)
    page = words[offset : offset + limit]
    return {
        "items": [
            {
                "lemma": w.lemma,
                "surface_top": w.surface_top,
                "frequency": w.frequency,
                "occurrences": w.frequency,
            }
            for w in page
        ],
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(page) < total,
    }


def _bulk_known_status(conn: sqlite3.Connection, language: str, lemmas: list[str]) -> dict[str, str]:
    """lemma → статус в known_words (`known`/`learning`) для указанных лемм."""
    if not lemmas:
        return {}
    out: dict[str, str] = {}
    # SQLite-лимит параметров — 999, бьём на пачки.
    for i in range(0, len(lemmas), 400):
        chunk = lemmas[i : i + 400]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT lemma, status FROM known_words WHERE language = ? AND lemma IN ({placeholders})",
            (language, *chunk),
        ).fetchall()
        for r in rows:
            out[r["lemma"]] = r["status"]
    return out


def prewatch_filtered_page(
    conn: sqlite3.Connection,
    movie_id: int,
    nlp: BaseNlp,
    *,
    offset: int = 0,
    limit: int = 25,
    zipf_cutoff: float | None = None,
    include_learning: bool = False,
    zipf_fn=None,
) -> dict:
    """«До просмотра» с лексическим фильтром `nlp/lexical_filter.py`.

    В отличие от базового `prewatch_page` (без изменений для совместимости),
    здесь работает воронка: стоп-слова/известные/карточки → части речи →
    имена собственные и сущности → порог Zipf; сортировка по полезности
    (повторяющиеся в фильме и более редкие — первыми).
    """
    from ..nlp.lexical_filter import clamp_cutoff, filter_movie_words, get_zipf_cutoff

    if limit < 20 or limit > 30:
        limit = 25
    offset = max(0, offset)
    movie = conn.execute("SELECT language FROM movies WHERE id = ?", (movie_id,)).fetchone()
    if movie is None:
        raise ApiError(404, "movie_not_found", "Фильм не найден")
    lang = movie["language"]
    cutoff = get_zipf_cutoff(conn, lang) if zipf_cutoff is None else clamp_cutoff(zipf_cutoff, lang)
    known_rows = conn.execute(
        "SELECT lemma, status FROM known_words WHERE language = ?", (lang,)
    ).fetchall()
    known = {r["lemma"] for r in known_rows if include_learning or r["status"] == "known"}
    existing = {
        r["lemma"]
        for r in conn.execute(
            "SELECT lemma FROM cards WHERE language = ? AND card_type = 'word'", (lang,)
        ).fetchall()
    }
    lines = conn.execute(
        "SELECT id, seq_num, text FROM subtitle_lines WHERE movie_id = ? ORDER BY seq_num ASC",
        (movie_id,),
    ).fetchall()
    result = filter_movie_words(
        [r["text"] for r in lines],
        lang,
        known_words=known,
        existing_cards=existing,
        zipf_cutoff=cutoff,
        analyze=nlp.analyze,
        zipf_function=zipf_fn,
    )
    items_all = result.items
    total = len(items_all)
    page = items_all[offset : offset + limit]
    return {
        "items": [it.as_dict() for it in page],
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(page) < total,
        "language": lang,
        "zipf_cutoff": cutoff,
        "funnel": result.funnel.as_dict(),
    }


def prewatch_known_all(conn: sqlite3.Connection, movie_id: int, nlp: BaseNlp, *, entries: list[dict] | None = None) -> dict:
    """«Знаю всё показанное»: массово добавляет леммы в `known_words` со статусом `known`.

    Если `entries` переданы (`[{"lemma": ...}]`), берутся только они;
    иначе — первая страница текущего фильтра «До просмотра».
    """
    from ..nlp.lexical_filter import get_zipf_cutoff

    movie = conn.execute("SELECT language FROM movies WHERE id = ?", (movie_id,)).fetchone()
    if movie is None:
        raise ApiError(404, "movie_not_found", "Фильм не найден")
    lang = movie["language"]
    lemmas: list[str] = []
    if entries is None:
        filt = prewatch_filtered_page(conn, movie_id, nlp, offset=0, limit=25)
        lemmas = [it["lemma"] for it in filt["items"]]
    else:
        for e in entries:
            if isinstance(e, str):
                raw = e
            elif isinstance(e, dict):
                raw = str(e.get("lemma") or "")
            else:
                raw = str(e)
            lemma = phrase_norm(raw)
            if lemma and lemma not in lemmas:
                lemmas.append(lemma)
    now = utc_now()
    added = 0
    for lemma in lemmas:
        cur = conn.execute(
            "INSERT INTO known_words (language, lemma, status, updated_at) VALUES (?, ?, 'known', ?) "
            "ON CONFLICT(language, lemma) DO UPDATE SET status = 'known', updated_at = excluded.updated_at",
            (lang, lemma, now),
        )
        added += 1
    return {"added": added, "language": lang, "zipf_cutoff": get_zipf_cutoff(conn, lang), "known": lemmas}


def prewatch_word_for_learn(conn: sqlite3.Connection, movie_id: int, word: str, nlp: BaseNlp) -> PrewatchWord:
    key = phrase_norm(word)
    movie = conn.execute("SELECT language FROM movies WHERE id = ?", (movie_id,)).fetchone()
    if movie is None:
        raise ApiError(404, "movie_not_found", "Фильм не найден")
    for w in analyze_movie(conn, movie_id, nlp):
        if w.lemma == key:
            return w
    # Fallback: возможно, передали поверхностную форму — ищем по форме.
    lines = conn.execute(
        "SELECT id, seq_num, text FROM subtitle_lines WHERE movie_id = ? ORDER BY seq_num ASC",
        (movie_id,),
    ).fetchall()
    for line in lines:
        tokens = nlp.analyze(line["text"], movie["language"])
        for i, tok in enumerate(tokens):
            if tok.norm == key or tok.key == key:
                surface = tok.key or tok.norm
                if is_possessive_s(surface):
                    surface = phrase_norm(surface[:-2]) or surface
                return PrewatchWord(
                    lemma=tok.key,
                    surface_top=surface,
                    frequency=1,
                    first_line_id=line["id"],
                    first_line_text=line["text"],
                    first_seq=line["seq_num"],
                )
    raise ApiError(404, "word_not_found", "Слово не найдено в фильме")


# ---------------------------------------------------------------------------
# Карточки
# ---------------------------------------------------------------------------

_CARD_SELECT = (
    "SELECT c.*, m.watched AS movie_watched, m.title AS movie_title "
    "FROM cards c LEFT JOIN movies m ON m.id = c.movie_id "
)


def _audio_block(conn: sqlite3.Connection, card_id: int, tts_exists) -> dict:
    rows = conn.execute(
        "SELECT kind, audio_path, pending, attempts, error FROM card_audio WHERE card_id = ?",
        (card_id,),
    ).fetchall()
    by_kind = {r["kind"]: r for r in rows}
    block: dict = {}
    for kind in ("phrase", "context"):
        r = by_kind.get(kind)
        if r is None:
            block[kind] = {"audio_url": None, "pending": 0, "attempts": 0, "error": None}
        else:
            ready = bool(r["audio_path"]) and tts_exists(r["audio_path"])
            block[kind] = {
                "audio_url": f"/api/audio/{r['audio_path']}" if ready else None,
                "pending": r["pending"],
                "attempts": r["attempts"],
                "error": r["error"],
            }
    return block


def card_to_json(conn: sqlite3.Connection, row: sqlite3.Row, *, tts_exists, reveal_context: bool = False) -> dict:
    hidden = bool(row["movie_watched"] == 0) and not reveal_context
    context_line = None if hidden else row["context_line"]
    return {
        "id": row["id"],
        "language": row["language"],
        "card_type": row["card_type"],
        "phrase": row["phrase"],
        "phrase_norm": row["phrase_norm"],
        "lemma": row["lemma"],
        "translation": row["translation"],
        "translation_status": row["translation_status"],
        "translation_error": row["translation_error"],
        "movie_id": row["movie_id"],
        "movie_title": row["movie_title"],
        "movie_watched": row["movie_watched"],
        "context_line_id": row["context_line_id"],
        "context_line": context_line,
        "context_hidden": hidden,
        "state": row["state"],
        "learning_step": row["learning_step"],
        "repetitions": row["repetitions"],
        "interval_days": row["interval_days"],
        "ease_factor": row["ease_factor"],
        "lapses": row["lapses"],
        "revision": row["revision"],
        "last_reviewed_at": row["last_reviewed_at"],
        "next_review_at": row["next_review_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "audio": _audio_block(conn, row["id"], tts_exists),
    }


def _fetch_card_row(conn: sqlite3.Connection, card_id: int) -> sqlite3.Row:
    row = conn.execute(_CARD_SELECT + "WHERE c.id = ?", (card_id,)).fetchone()
    if row is None:
        raise ApiError(404, "card_not_found", "Карточка не найдена")
    return row


def find_word_card(conn: sqlite3.Connection, language: str, lemma: str) -> sqlite3.Row | None:
    return conn.execute(
        _CARD_SELECT + "WHERE c.language = ? AND c.card_type = 'word' AND c.lemma = ?",
        (language, lemma),
    ).fetchone()


def find_phrase_card(conn: sqlite3.Connection, language: str, norm: str) -> sqlite3.Row | None:
    return conn.execute(
        _CARD_SELECT + "WHERE c.language = ? AND c.card_type = 'phrase' AND c.phrase_norm = ?",
        (language, norm),
    ).fetchone()


def translate_text_sync_cached(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    language: str,
    phrase: str,
    context: str | None,
    outcome: TranslateOutcome,
) -> TranslateOutcome:
    """Применяет результат перевода к кешу translation_cache и возвращает итог."""
    norm = phrase_norm(phrase)
    if outcome.status == "ok" and outcome.translation:
        conn.execute(
            "INSERT INTO translation_cache (source_lang, target_lang, phrase_norm, translation, provider, created_at) "
            "VALUES (?, ?, ?, ?, 'deepl', ?) ON CONFLICT(source_lang, target_lang, phrase_norm) "
            "DO UPDATE SET translation = excluded.translation, provider = excluded.provider",
            (language, settings.target_lang, norm, outcome.translation, utc_now()),
        )
    return outcome


def lookup_cache(conn: sqlite3.Connection, settings: Settings, language: str, norm: str) -> str | None:
    row = conn.execute(
        "SELECT translation FROM translation_cache WHERE source_lang = ? AND target_lang = ? AND phrase_norm = ?",
        (language, settings.target_lang, norm),
    ).fetchone()
    return row["translation"] if row else None


def create_word_card_from_prewatch(
    conn: sqlite3.Connection,
    settings: Settings,
    nlp: BaseNlp,
    *,
    movie_id: int,
    word: PrewatchWord,
    outcome: TranslateOutcome,
) -> tuple[dict, bool]:
    """Создаёт word-карточку (или возвращает существующую) + known_words='learning'."""
    movie = conn.execute("SELECT language, watched FROM movies WHERE id = ?", (movie_id,)).fetchone()
    lang = movie["language"]
    upsert_known(conn, lang, word.lemma, "learning")
    existing = find_word_card(conn, lang, word.lemma)
    if existing is not None:
        return (dict(existing), False)
    norm = phrase_norm(word.surface_top)
    if outcome.status == "ok":
        status = "ok"
        trans = outcome.translation
        err = None
        translate_text_sync_cached(conn, settings, language=lang, phrase=word.surface_top, context=word.first_line_text, outcome=outcome)
    else:
        status = outcome.status if outcome.status in ("pending", "error") else "error"
        trans = None
        err = outcome.error_code
    now = utc_now()
    cur = conn.execute(
        "INSERT INTO cards (language, card_type, phrase, phrase_norm, lemma, translation, translation_status, "
        "translation_error, movie_id, context_line_id, context_line, state, learning_step, repetitions, "
        "interval_days, ease_factor, lapses, revision, next_review_at, created_at, updated_at) "
        "VALUES (?, 'word', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', 0, 0, 0, 2.5, 0, 0, ?, ?, ?)",
        (
            lang, word.surface_top, norm, word.lemma, trans, status, err,
            movie_id, word.first_line_id, word.first_line_text, now, now, now,
        ),
    )
    row = _fetch_card_row(conn, cur.lastrowid)
    return (dict(row), True)


def add_card_from_reader(
    conn: sqlite3.Connection,
    settings: Settings,
    nlp: BaseNlp,
    *,
    language: str,
    text: str,
    movie_id: int | None,
    context_line_id: int | None,
    outcome: TranslateOutcome,
) -> tuple[int, dict, bool, bool]:
    """«В карточки» из читалки. Возвращает (card_id, row, created, context_filled)."""
    raw_text = (text or "").strip()
    if not raw_text:
        raise ApiError(422, "empty_text", "Пустой текст")
    if len(raw_text) > 500:
        raise ApiError(422, "text_too_long", "text длиннее 500 символов")
    if language not in ("en", "es"):
        raise ApiError(422, "invalid_language", "language должен быть en или es")
    norm = phrase_norm(raw_text)
    if not norm:
        raise ApiError(422, "empty_text", "Пустой текст после нормализации")
    context_line = None
    if context_line_id is not None:
        line = conn.execute(
            "SELECT s.id, s.text, s.movie_id FROM subtitle_lines s WHERE s.id = ?",
            (context_line_id,),
        ).fetchone()
        if line is None:
            raise ApiError(422, "context_line_not_found", "Реплика контекста не найдена")
        if movie_id is None:
            movie_id = line["movie_id"]
        context_line = line["text"]
    if movie_id is not None:
        m = conn.execute("SELECT language FROM movies WHERE id = ?", (movie_id,)).fetchone()
        if m is None:
            raise ApiError(422, "movie_not_found", "Фильм не найден")
        if m["language"] != language:
            raise ApiError(422, "language_mismatch", "Язык фильма не совпадает с языком карточки")
        if context_line is None:
            # Контекст по умолчанию — первая реплика фильма с этим словом/фразой.
            token = raw_text if is_single_word(norm) else norm
            row = conn.execute(
                "SELECT id, text FROM subtitle_lines WHERE movie_id = ? AND lower(text) LIKE ? "
                "ORDER BY seq_num ASC LIMIT 1",
                (movie_id, f"%{token}%"),
            ).fetchone()
            if row is not None:
                context_line_id = row["id"]
                context_line = row["text"]
    created = False
    context_filled = False
    if is_single_word(norm):
        card_type = "word"
        tokens = nlp.analyze(raw_text, language)
        lemma = None
        if tokens:
            tok = tokens[0]
            lemma = tok.key
        key = lemma or norm
        existing = find_word_card(conn, language, key)
        if existing is not None:
            card_id = existing["id"]
            if existing["context_line"] is None and context_line is not None:
                _fill_context(conn, card_id, movie_id, context_line_id, context_line)
                context_filled = True
        else:
            trans, status, err = _outcome_to_fields(conn, settings, language, raw_text, context_line, outcome)
            now = utc_now()
            cur = conn.execute(
                "INSERT INTO cards (language, card_type, phrase, phrase_norm, lemma, translation, translation_status, "
                "translation_error, movie_id, context_line_id, context_line, state, learning_step, repetitions, "
                "interval_days, ease_factor, lapses, revision, next_review_at, created_at, updated_at) "
                "VALUES (?, 'word', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', 0, 0, 0, 2.5, 0, 0, ?, ?, ?)",
                (
                    language, raw_text, norm, key, trans, status, err,
                    movie_id, context_line_id, context_line, now, now, now,
                ),
            )
            card_id = cur.lastrowid
            created = True
        # known_words: если стоял known — переключаем на learning (запись не создаём, если её нет).
        kw = conn.execute(
            "SELECT status FROM known_words WHERE language = ? AND lemma = ?", (language, key)
        ).fetchone()
        if kw is not None and kw["status"] != "learning":
            conn.execute(
                "UPDATE known_words SET status = 'learning', updated_at = ? WHERE language = ? AND lemma = ?",
                (utc_now(), language, key),
            )
    else:
        card_type = "phrase"
        existing = find_phrase_card(conn, language, norm)
        if existing is not None:
            card_id = existing["id"]
            if existing["context_line"] is None and context_line is not None:
                _fill_context(conn, card_id, movie_id, context_line_id, context_line)
                context_filled = True
        else:
            trans, status, err = _outcome_to_fields(conn, settings, language, raw_text, context_line, outcome)
            now = utc_now()
            cur = conn.execute(
                "INSERT INTO cards (language, card_type, phrase, phrase_norm, lemma, translation, translation_status, "
                "translation_error, movie_id, context_line_id, context_line, state, learning_step, repetitions, "
                "interval_days, ease_factor, lapses, revision, next_review_at, created_at, updated_at) "
                "VALUES (?, 'phrase', ?, ?, NULL, ?, ?, ?, ?, ?, ?, 'new', 0, 0, 0, 2.5, 0, 0, ?, ?, ?)",
                (
                    language, raw_text, norm, trans, status, err,
                    movie_id, context_line_id, context_line, now, now, now,
                ),
            )
            card_id = cur.lastrowid
            created = True
    row = _fetch_card_row(conn, card_id)
    return (card_id, dict(row), created, context_filled)


def _fill_context(conn: sqlite3.Connection, card_id: int, movie_id: int | None, line_id: int | None, text: str) -> None:
    conn.execute(
        "UPDATE cards SET context_line = ?, context_line_id = ?, movie_id = COALESCE(movie_id, ?), "
        "revision = revision + 1, updated_at = ? WHERE id = ?",
        (text, line_id, movie_id, utc_now(), card_id),
    )


def _outcome_fields(settings: Settings, language: str, phrase: str, context: str | None, outcome: TranslateOutcome):
    if outcome.status == "ok":
        return outcome.translation, "ok", None
    status = outcome.status if outcome.status in ("pending", "error") else "error"
    return None, status, outcome.error_code


def _outcome_to_fields(conn: sqlite3.Connection, settings: Settings, language: str, phrase: str, context: str | None, outcome: TranslateOutcome):
    if outcome.status == "ok":
        translate_text_sync_cached(conn, settings, language=language, phrase=phrase, context=context, outcome=outcome)
        return outcome.translation, "ok", None
    status = outcome.status if outcome.status in ("pending", "error") else "error"
    return None, status, outcome.error_code


async def build_card_with_translation(
    conn: sqlite3.Connection,
    settings: Settings,
    nlp: BaseNlp,
    deepl: DeepLClient,
    *,
    language: str,
    text: str,
    movie_id: int | None,
    context_line_id: int | None,
) -> tuple[int, dict, bool, bool]:
    """Асинхронная обёртка: кеш → DeepL, затем создание/возврат карточки.

    Сетевой вызов идёт до транзакции; вставка — в текущем соединении.
    """
    norm = phrase_norm(text)
    raw_text = (text or "").strip()
    if not raw_text or not norm:
        # Пусть add_card_from_reader вернёт стандартную 422-ошибку.
        return add_card_from_reader(
            conn, settings, nlp, language=language, text=text, movie_id=movie_id,
            context_line_id=context_line_id,
            outcome=TranslateOutcome("error", None, "empty_text", deepl.quota_snapshot()),
        )
    # Дубль не требует перевода: квоту DeepL не тратим (§1.3).
    exists = None
    if is_single_word(norm):
        tokens = nlp.analyze(raw_text, language)
        key = tokens[0].key if tokens else norm
        exists = find_word_card(conn, language, key)
    else:
        exists = find_phrase_card(conn, language, norm)
    if exists is not None:
        outcome = TranslateOutcome("error", None, "already_exists", deepl.quota_snapshot())
    else:
        cache = lookup_cache(conn, settings, language, norm)
        if cache:
            outcome = TranslateOutcome("ok", cache, None, deepl.quota_snapshot())
        else:
            context = None
            if context_line_id is not None:
                row = conn.execute("SELECT text FROM subtitle_lines WHERE id = ?", (context_line_id,)).fetchone()
                context = row["text"] if row else None
            outcome = await deepl.translate(raw_text, language, settings.target_lang, context)
    return add_card_from_reader(
        conn, settings, nlp, language=language, text=text, movie_id=movie_id,
        context_line_id=context_line_id, outcome=outcome,
    )


def retire_card(conn: sqlite3.Connection, card_id: int) -> None:
    row = _fetch_card_row(conn, card_id)
    if row["card_type"] == "word" and row["lemma"]:
        upsert_known(conn, row["language"], row["lemma"], "known")
    conn.execute("DELETE FROM cards WHERE id = ?", (card_id,))


def delete_card(conn: sqlite3.Connection, card_id: int) -> None:
    row = _fetch_card_row(conn, card_id)
    if row["card_type"] == "word" and row["lemma"]:
        kw = conn.execute(
            "SELECT status FROM known_words WHERE language = ? AND lemma = ?",
            (row["language"], row["lemma"]),
        ).fetchone()
        if kw is not None and kw["status"] == "learning":
            conn.execute(
                "DELETE FROM known_words WHERE language = ? AND lemma = ?",
                (row["language"], row["lemma"]),
            )
    conn.execute("DELETE FROM cards WHERE id = ?", (card_id,))


def reset_card(conn: sqlite3.Connection, card_id: int) -> dict:
    _fetch_card_row(conn, card_id)
    now = utc_now()
    conn.execute(
        "UPDATE cards SET state = 'new', learning_step = 0, repetitions = 0, interval_days = 0, "
        "ease_factor = 2.5, lapses = 0, last_reviewed_at = NULL, next_review_at = ?, "
        "revision = revision + 1, updated_at = ? WHERE id = ?",
        (now, now, card_id),
    )
    return dict(_fetch_card_row(conn, card_id))


def update_card_translation(conn: sqlite3.Connection, card_id: int, translation: str) -> dict:
    _fetch_card_row(conn, card_id)
    t = (translation or "").strip()
    if not t:
        raise ApiError(422, "empty_translation", "Перевод не может быть пустым")
    conn.execute(
        "UPDATE cards SET translation = ?, translation_status = 'ok', translation_error = NULL, "
        "revision = revision + 1, updated_at = ? WHERE id = ?",
        (t, utc_now(), card_id),
    )
    return dict(_fetch_card_row(conn, card_id))


def apply_translation_outcome(conn: sqlite3.Connection, settings: Settings, card_id: int, outcome: TranslateOutcome) -> dict:
    row = _fetch_card_row(conn, card_id)
    if outcome.status == "ok":
        translate_text_sync_cached(conn, settings, language=row["language"], phrase=row["phrase"], context=row["context_line"], outcome=outcome)
        conn.execute(
            "UPDATE cards SET translation = ?, translation_status = 'ok', translation_error = NULL, "
            "revision = revision + 1, updated_at = ? WHERE id = ?",
            (outcome.translation, utc_now(), card_id),
        )
    else:
        status = outcome.status if outcome.status in ("pending", "error") else "error"
        conn.execute(
            "UPDATE cards SET translation_status = ?, translation_error = ?, "
            "revision = revision + 1, updated_at = ? WHERE id = ?",
            (status, outcome.error_code, utc_now(), card_id),
        )
    return dict(_fetch_card_row(conn, card_id))


def list_cards(
    conn: sqlite3.Connection,
    *,
    language: str | None = None,
    state: str | None = None,
    translation_status: str | None = None,
    audio_pending: int | None = None,
    q: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> dict:
    where = ["1=1"]
    params: list = []
    if language:
        where.append("c.language = ?")
        params.append(language)
    if state:
        where.append("c.state = ?")
        params.append(state)
    if translation_status:
        where.append("c.translation_status = ?")
        params.append(translation_status)
    if audio_pending:
        where.append(
            "EXISTS (SELECT 1 FROM card_audio a WHERE a.card_id = c.id AND a.pending = 1)"
        )
    if q:
        where.append("(c.phrase LIKE ? OR COALESCE(c.translation, '') LIKE ?)")
        like = f"%{q.strip()}%"
        params.extend([like, like])
    limit = max(1, min(200, limit))
    offset = max(0, offset)
    total = conn.execute(
        f"SELECT COUNT(*) AS n FROM cards c WHERE {' AND '.join(where)}", params
    ).fetchone()["n"]
    rows = conn.execute(
        _CARD_SELECT + f"WHERE {' AND '.join(where)} ORDER BY c.created_at DESC, c.id DESC LIMIT ? OFFSET ?",
        params + [limit, offset],
    ).fetchall()
    return {"items": rows, "total": total, "offset": offset, "limit": limit}


# ---------------------------------------------------------------------------
# Лимиты, сессия, оценка, статистика
# ---------------------------------------------------------------------------

def new_done_today(conn: sqlite3.Connection, settings: Settings, language: str, now: datetime) -> int:
    start, end = study_day_bounds_utc(now, settings.tz)
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM review_logs WHERE language = ? AND state_before = 'new' "
        "AND reviewed_at >= ? AND reviewed_at < ?",
        (language, format_utc(start), format_utc(end)),
    ).fetchone()
    return int(row["n"])


def review_limits(conn: sqlite3.Connection, settings: Settings, language: str, now: datetime) -> dict:
    start, end = study_day_bounds_utc(now, settings.tz)
    now_s = format_utc(now)
    due_left = conn.execute(
        "SELECT COUNT(*) AS n FROM cards WHERE language = ? AND state IN ('learning','relearning','review') "
        "AND next_review_at <= ?",
        (language, now_s),
    ).fetchone()["n"]
    return {
        "new_done": new_done_today(conn, settings, language, now),
        "new_limit": settings.max_new_per_day,
        "due_left": int(due_left),
    }


def _pick_next_card(conn: sqlite3.Connection, settings: Settings, language: str, now: datetime, early: bool) -> dict:
    now_s = format_utc(now)
    limits = review_limits(conn, settings, language, now)
    horizon = format_utc(now + timedelta(minutes=30)) if early else now_s
    # 1. Просроченные learning/relearning (и при early=1 — ближайшие <=30 мин).
    row = conn.execute(
        _CARD_SELECT + "WHERE c.language = ? AND c.state IN ('learning','relearning') "
        "AND c.next_review_at <= ? ORDER BY c.next_review_at ASC, c.id ASC LIMIT 1",
        (language, horizon),
    ).fetchone()
    if row is not None:
        return {"status": "card", "card_row": row, "limits": limits, "early": early and row["next_review_at"] > now_s, "kind_hint": "due"}
    # 2. Просроченные review.
    row = conn.execute(
        _CARD_SELECT + "WHERE c.language = ? AND c.state = 'review' "
        "AND c.next_review_at <= ? ORDER BY c.next_review_at ASC, c.id ASC LIMIT 1",
        (language, horizon),
    ).fetchone()
    if row is not None:
        return {"status": "card", "card_row": row, "limits": limits, "early": early and row["next_review_at"] > now_s, "kind_hint": "due"}
    # 3. Новые в пределах лимита.
    if limits["new_done"] < settings.max_new_per_day:
        row = conn.execute(
            _CARD_SELECT + "WHERE c.language = ? AND c.state = 'new' ORDER BY c.created_at ASC, c.id ASC LIMIT 1",
            (language,),
        ).fetchone()
        if row is not None:
            return {"status": "card", "card_row": row, "limits": limits, "early": False, "kind_hint": "new"}
    # 4. Будущие внутридневные карточки.
    future = conn.execute(
        _CARD_SELECT + "WHERE c.language = ? AND c.state IN ('learning','relearning','review') "
        "AND c.next_review_at > ? ORDER BY c.next_review_at ASC, c.id ASC LIMIT 1",
        (language, now_s),
    ).fetchone()
    if future is not None:
        next_dt = parse_utc(future["next_review_at"])
        delta = max(0.0, (next_dt - now).total_seconds())
        minutes = max(1, int(math.ceil(delta / 60.0)))
        early_available = delta <= 30 * 60
        res = {
            "status": "waiting",
            "next_in_minutes": minutes,
            "early_available": early_available,
            "limits": limits,
        }
        # При early=1 карточка со сроком > 30 мин не раскрывается (даже её id).
        if not early or early_available:
            res["card_id"] = future["id"]
        return res
    return {
        "status": "done",
        "new_limit_reached": limits["new_done"] >= settings.max_new_per_day,
        "limits": limits,
    }


def review_next(conn: sqlite3.Connection, settings: Settings, language: str, now: datetime, early: bool = False) -> dict:
    if language not in ("en", "es"):
        raise ApiError(422, "invalid_language", "language должен быть en или es")
    return _pick_next_card(conn, settings, language, now, early)


def rate_card(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    card_id: int,
    rating: int,
    state_before: str,
    expected_revision: int,
    now: datetime,
) -> dict:
    """Оценка карточки с оптимистичной блокировкой (§1.7)."""
    if rating not in (1, 2, 3, 4):
        raise ApiError(422, "invalid_rating", "rating должен быть 1..4")
    row = _fetch_card_row(conn, card_id)
    if row["state"] != state_before or int(row["revision"]) != int(expected_revision):
        raise ApiError(409, "stale_card", "Карточка уже изменилась; обновите её состояние")
    if state_before == "new":
        done = new_done_today(conn, settings, row["language"], now)
        if done >= settings.max_new_per_day:
            raise ApiError(409, "new_limit_reached", "Дневной лимит новых карточек для языка исчерпан")
    srs = apply_rating(
        SrsCard(
            state=row["state"],
            learning_step=row["learning_step"],
            repetitions=row["repetitions"],
            interval_days=row["interval_days"],
            ease_factor=row["ease_factor"],
            lapses=row["lapses"],
        ),
        rating,
        now,
        settings.tz,
    )
    now_s = format_utc(now)
    conn.execute(
        "UPDATE cards SET state = ?, learning_step = ?, repetitions = ?, interval_days = ?, ease_factor = ?, "
        "lapses = ?, last_reviewed_at = ?, next_review_at = ?, revision = revision + 1, updated_at = ? WHERE id = ?",
        (
            srs.state, srs.learning_step, srs.repetitions, srs.interval_days, srs.ease_factor,
            srs.lapses, now_s, srs.next_review_at, now_s, card_id,
        ),
    )
    conn.execute(
        "INSERT INTO review_logs (card_id, language, rating, state_before, interval_days_after, reviewed_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (card_id, row["language"], rating, state_before, srs.interval_days, now_s),
    )
    return {
        "row": _fetch_card_row(conn, card_id),
        "next_review_at": srs.next_review_at,
        "limits": review_limits(conn, settings, row["language"], now),
        "language": row["language"],
    }


def compute_stats(conn: sqlite3.Connection, settings: Settings, now: datetime, deepl: DeepLClient | None = None) -> dict:
    tz = settings.tz
    start, end = study_day_bounds_utc(now, tz)
    start_s, end_s = format_utc(start), format_utc(end)

    reviews_today = {"total": 0, "en": 0, "es": 0}
    for r in conn.execute(
        "SELECT language, COUNT(*) AS n FROM review_logs WHERE reviewed_at >= ? AND reviewed_at < ? GROUP BY language",
        (start_s, end_s),
    ).fetchall():
        reviews_today[r["language"]] = int(r["n"])
        reviews_today["total"] += int(r["n"])

    new_today = {}
    for lang in ("en", "es"):
        done = new_done_today(conn, settings, lang, now)
        new_today[lang] = {"done": done, "limit": settings.max_new_per_day, "remaining": max(0, settings.max_new_per_day - done)}

    # Учебные дни с повторениями.
    log_rows = conn.execute("SELECT reviewed_at, rating FROM review_logs ORDER BY reviewed_at ASC").fetchall()
    days: set = set()
    for r in log_rows:
        reviewed = parse_utc(r["reviewed_at"])
        local = reviewed.astimezone(tz)
        d = local.date()
        if local.hour < 4:
            d = d - timedelta(days=1)
        days.add(d)
    today = now.astimezone(tz)
    today_local_date = today.date()
    if today.hour < 4:
        today_local_date = today_local_date - timedelta(days=1)
    cursor = today_local_date if today_local_date in days else (today_local_date - timedelta(days=1))
    streak = 0
    while cursor in days:
        streak += 1
        cursor = cursor - timedelta(days=1)

    # Retention за последние 30 учебных дней (включая текущий).
    first_day = today_local_date - timedelta(days=29)
    retention_start_utc = _study_day_start_utc(first_day, tz)
    total_30 = 0
    good_30 = 0
    for r in log_rows:
        if r["reviewed_at"] >= retention_start_utc and r["reviewed_at"] < end_s:
            total_30 += 1
            if r["rating"] >= 3:
                good_30 += 1
    retention = (good_30 / total_30) if total_30 else None

    pending_audio = {"phrase": 0, "context": 0}
    for r in conn.execute(
        "SELECT kind, COUNT(*) AS n FROM card_audio WHERE pending = 1 GROUP BY kind"
    ).fetchall():
        pending_audio[r["kind"]] = int(r["n"])
    not_ok = conn.execute("SELECT COUNT(*) AS n FROM cards WHERE translation_status != 'ok'").fetchone()["n"]
    cache_size = conn.execute("SELECT COUNT(*) AS n FROM translation_cache").fetchone()["n"]
    cards_total = conn.execute("SELECT COUNT(*) AS n FROM cards").fetchone()["n"]

    return {
        "reviews_today": reviews_today,
        "new_today": new_today,
        "max_new_per_day": settings.max_new_per_day,
        "streak_days": streak,
        "retention_30d": retention,
        "retention_30d_counts": {"good": good_30, "total": total_30},
        "translation_cache_size": int(cache_size),
        "cards_total": int(cards_total),
        "deepl_quota": deepl.quota_snapshot() if deepl is not None else None,
        "card_audio_pending": pending_audio,
        "translation_not_ok": int(not_ok),
    }


def _study_day_start_utc(day, tz) -> str:
    local = datetime.combine(day, datetime.min.time().replace(hour=4), tzinfo=tz)
    return format_utc(local.astimezone(timezone.utc))
