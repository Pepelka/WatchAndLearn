"""Сервис импорта субтитров из внешнего провайдера (TMDB + OpenSubtitles).

Тонкая обёртка над `SubtitleProvider`: поиск кандидатов и импорт выбранного
файла в БД штатным парсером `.srt/.vtt`. Дедупликация — по `sha256` содержимого
(таблица `movies`, поле `file_hash UNIQUE`).
"""
from __future__ import annotations

import hashlib
import sqlite3
from typing import Any

from ..config import Settings
from ..providers.subtitles import DownloadedSubtitle, ProviderError, SubtitleProvider
from ..subtitles import SubtitleError, parse_subtitles
from . import ApiError, get_movie


def search_movies(provider: SubtitleProvider, query: str, language: str) -> list[dict]:
    """Кандидаты для страницы поиска. Ошибки провайдера → `ApiError`."""
    q = (query or "").strip()
    if not q:
        raise ApiError(422, "empty_query", "Введите название фильма или сериала")
    if language not in ("en", "es"):
        raise ApiError(422, "invalid_language", "language должен быть en или es")
    try:
        candidates = provider.search(q, language)
    except ProviderError as exc:
        raise ApiError(exc.status_code, exc.error_code, exc.detail) from exc
    return [c.as_dict() for c in candidates]


def _download(provider: SubtitleProvider, file_id: int) -> DownloadedSubtitle:
    if not file_id or int(file_id) <= 0:
        raise ApiError(422, "invalid_file_id", "file_id должен быть положительным числом")
    try:
        return provider.download(int(file_id))
    except ProviderError as exc:
        raise ApiError(exc.status_code, exc.error_code, exc.detail) from exc


def import_remote(
    conn: sqlite3.Connection,
    settings: Settings,
    provider: SubtitleProvider,
    *,
    file_id: int,
    title: str | None,
    language: str,
) -> dict:
    """Скачивает субтитры по `file_id`, парсит и сохраняет фильм в одной транзакции."""
    if language not in ("en", "es"):
        raise ApiError(422, "invalid_language", "language должен быть en или es")
    downloaded = _download(provider, file_id)
    data = downloaded.content or b""
    if not data:
        raise ApiError(422, "empty_file", "Пустой файл субтитров")
    max_bytes = settings.max_upload_mb * 1024 * 1024
    if len(data) > max_bytes:
        raise ApiError(413, "payload_too_large", f"Файл больше {settings.max_upload_mb} MB")
    file_hash = hashlib.sha256(data).hexdigest()
    if conn.execute("SELECT 1 FROM movies WHERE file_hash = ?", (file_hash,)).fetchone():
        raise ApiError(409, "duplicate_file", "Эти субтитры уже импортированы")
    filename = downloaded.filename or f"opensubtitles_{int(file_id)}.srt"
    try:
        cues = parse_subtitles(data, filename)
    except SubtitleError as exc:
        raise ApiError(422, "invalid_subtitles", str(exc)) from exc
    movie_title = (title or "").strip() or filename.rsplit(".", 1)[0]
    cur = conn.execute(
        "INSERT INTO movies (title, language, source, source_filename, file_hash, watched) "
        "VALUES (?, ?, 'opensubtitles', ?, ?, 0)",
        (movie_title, language, filename, file_hash),
    )
    movie_id = cur.lastrowid
    conn.executemany(
        "INSERT INTO subtitle_lines (movie_id, seq_num, start_ms, end_ms, text) VALUES (?, ?, ?, ?, ?)",
        [(movie_id, i + 1, c.start_ms, c.end_ms, c.text) for i, c in enumerate(cues)],
    )
    movie = get_movie(conn, movie_id)
    if downloaded.remaining is not None:
        movie = dict(movie)
        movie["downloads_remaining"] = downloaded.remaining
    return movie
