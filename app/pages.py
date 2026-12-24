"""HTML-оболочки страниц (mobile-first). Вся интерактивность — в /static/app.js."""
from __future__ import annotations

import html
import json

_LAYOUT = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#101418">
<title>{title} — WatchAndLearn</title>
<link rel="manifest" href="/manifest.webmanifest">
<link rel="icon" type="image/png" sizes="192x192" href="/static/icon-192.png">
<link rel="apple-touch-icon" href="/static/icon-192.png">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="stylesheet" href="/static/app.css">
<script src="/static/htmx.min.js" defer></script>
</head>
<body data-page="{name}" data-movie-id="{movie_id}">
<header class="topbar">
  <a class="brand" href="/movies">W&amp;L</a>
  <nav>
    <a href="/movies">Фильмы</a>
    <a href="/cards">Карточки</a>
    <a href="/review">Повторение</a>
    <a href="/stats">Статистика</a>
  </nav>
</header>
<main id="app" class="app"></main>
<div id="toast" class="toast" hidden></div>
<script src="/static/app.js"></script>
</body>
</html>"""


def render(name: str, *, title: str = "", state=None, movie_id: int | str = "", **ctx) -> str:
    return _LAYOUT.format(
        name=html.escape(name),
        title=html.escape(title or "WatchAndLearn"),
        movie_id=html.escape(str(movie_id or "")),
    )


# ---------------------------------------------------------------------------
# HTMX-фрагменты (серверный рендер, без клиентских шаблонов)
# ---------------------------------------------------------------------------

def _e(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def render_search_results(items: list[dict], *, q: str = "", lang: str = "en", error: str | None = None, missing: str | None = None) -> str:
    """Фрагмент для `GET /movies/search` (HTMX): список кандидатов с кнопкой импорта."""
    if error:
        extra = f' <span class="muted">({_e(missing)})</span>' if missing else ""
        return f'<div class="list-empty search-error">Не удалось выполнить поиск: {_e(error)}{extra}</div>'
    if not items:
        return '<div class="list-empty">Ничего не найдено. Попробуйте другое название или язык.</div>'
    rows: list[str] = []
    for it in items:
        fid = it.get("file_id")
        title = it.get("title") or q or "Без названия"
        release = it.get("release") or ""
        kind = it.get("kind") or "movie"
        year = it.get("year")
        season = it.get("season_number")
        episode = it.get("episode_number")
        ep = ""
        if season is not None and episode is not None:
            ep = f"S{int(season):02d}E{int(episode):02d} · "
        elif episode is not None:
            ep = f"E{int(episode):02d} · "
        meta = f"{ep}{release}" if release else ep.rstrip(" ·")
        dl = it.get("download_count") or 0
        rows.append(
            '<div class="search-item">'
            '<div class="word-main">'
            f'<div class="lemma">{_e(title)}</div>'
            f'<div class="muted">{_e(meta)}{" · " if meta else ""}{dl} скачиваний · <span class="badge">{_e(lang)}</span>'
            f' · <span class="badge">{_e(kind)}</span></div>'
            '</div>'
            '<form hx-post="/movies/import-remote" hx-target="#search-status" hx-swap="innerHTML" class="search-import">'
            f'<input type="hidden" name="file_id" value="{_e(fid)}">'
            f'<input type="hidden" name="title" value="{_e(title)}">'
            f'<input type="hidden" name="language" value="{_e(lang)}">'
            '<button class="primary" type="submit">Импортировать</button>'
            '</form>'
            '</div>'
        )
    return (
        f'<div class="muted" style="margin:8px 0">Найдено вариантов: {len(items)}</div>'
        + "".join(rows)
        + '<div id="search-status" class="muted" style="margin-top:8px"></div>'
    )


def render_import_remote_result(movie: dict | None = None, *, error: str | None = None, detail: str | None = None) -> str:
    """Фрагмент ответа `POST /movies/import-remote` (HTMX)."""
    if error:
        extra = f" — {_e(detail)}" if detail and detail != error else ""
        return f'<div class="badge err">Ошибка импорта: {_e(error)}{extra}</div>'
    if not movie:
        return '<div class="badge err">Ошибка импорта</div>'
    mid = movie.get("id")
    title = movie.get("title") or "Фильм"
    lines_count = movie.get("lines_count", 0)
    rem = movie.get("downloads_remaining")
    rem_txt = f" · осталось скачиваний: {rem}" if rem is not None else ""
    return (
        '<div class="import-ok">'
        f'<span class="badge ok">Импортировано: {_e(title)}</span> '
        f'<span class="muted">{_e(lines_count)} реплик{rem_txt}</span> '
        f'<a class="btn" href="/movies/{_e(mid)}">До просмотра</a> '
        f'<a class="btn" href="/movies/{_e(mid)}/script">Читалка</a>'
        '</div>'
    )
