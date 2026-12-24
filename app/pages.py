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
