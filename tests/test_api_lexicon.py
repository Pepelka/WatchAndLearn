"""API-тесты поиска/импорта субтитров и лексического фильтра «До просмотра»."""
from __future__ import annotations

import pytest

from app.providers.subtitles import DownloadedSubtitle, ProviderError, SubtitleCandidate, SubtitleProvider
from conftest import SIMPLE_SRT, import_simple

REMOTE_SRT = """1
00:00:01,000 --> 00:00:03,000
The glacier vanished into the fog.

2
00:00:04,000 --> 00:00:06,000
Nobody could explain the glacier.

3
00:00:07,000 --> 00:00:09,000
They walked toward the silent river.
""".encode("utf-8")


class FakeProvider(SubtitleProvider):
    def __init__(self) -> None:
        self.search_calls: list[tuple[str, str]] = []
        self.download_calls: list[int] = []
        self.search_error: ProviderError | None = None
        self.download_error: ProviderError | None = None
        self.downloads_remaining: int | None = 42
        self.candidates: list[SubtitleCandidate] = [
            SubtitleCandidate(
                file_id=105,
                title="The Matrix",
                language="en",
                release="BluRay",
                download_count=300,
                imdb_id="0133093",
                year=1999,
                kind="movie",
            ),
            SubtitleCandidate(
                file_id=101,
                title="The Matrix",
                language="en",
                release="WEBRip",
                download_count=150,
                imdb_id="0133093",
                year=1999,
                kind="movie",
            ),
        ]

    def search(self, query: str, language: str) -> list[SubtitleCandidate]:
        self.search_calls.append((query, language))
        if self.search_error:
            raise self.search_error
        return list(self.candidates)

    def download(self, file_id: int) -> DownloadedSubtitle:
        self.download_calls.append(file_id)
        if self.download_error:
            raise self.download_error
        return DownloadedSubtitle(
            file_id=file_id,
            filename="The.Glacier.2020.srt",
            content=REMOTE_SRT,
            remaining=self.downloads_remaining,
        )


@pytest.fixture
def provider():
    return FakeProvider()


@pytest.fixture
def env(make_env, provider):
    e = make_env(subtitles_provider=provider)
    yield e
    e.close()


# ------------------------------------------------------------ search (JSON)
def test_search_json_ok_and_validation(env, provider):
    c = env.client
    r = c.get("/api/movies/search", params={"q": "The Matrix", "lang": "en"})
    assert r.status_code == 200
    body = r.json()
    assert body["query"] == "The Matrix" and body["language"] == "en" and body["total"] == 2
    assert [it["file_id"] for it in body["items"]] == [105, 101]
    assert body["items"][0]["download_count"] == 300
    assert provider.search_calls == [("The Matrix", "en")]
    # Пустой запрос — пустой список без обращения к провайдеру.
    r = c.get("/api/movies/search", params={"q": "   ", "lang": "en"})
    assert r.status_code == 200 and r.json()["items"] == [] and r.json()["total"] == 0
    assert len(provider.search_calls) == 1
    # Неверный язык.
    r = c.get("/api/movies/search", params={"q": "x", "lang": "de"})
    assert r.status_code == 422 and r.json()["error_code"] == "invalid_language"


def test_search_json_provider_errors(env, provider):
    c = env.client
    provider.search_error = ProviderError(
        "provider_not_configured",
        "Не задан TMDB_API_KEY (см. .env.example)",
        status_code=503,
        missing="TMDB_API_KEY",
    )
    r = c.get("/api/movies/search", params={"q": "x", "lang": "en"})
    assert r.status_code == 503
    assert r.json()["error_code"] == "provider_not_configured"
    assert "TMDB_API_KEY" in r.json()["detail"]

    provider.search_error = ProviderError("opensubtitles_rate_limited", "Слишком много запросов", status_code=429)
    r = c.get("/api/movies/search", params={"q": "x", "lang": "es"})
    assert r.status_code == 429 and r.json()["error_code"] == "opensubtitles_rate_limited"


# ------------------------------------------------------------ import-remote (JSON)
def test_import_remote_json_and_dedup(env, provider):
    c = env.client
    r = c.post("/api/movies/import-remote", json={"file_id": 105, "title": "The Glacier", "language": "en"})
    assert r.status_code == 201, r.text
    movie = r.json()
    assert movie["title"] == "The Glacier" and movie["language"] == "en"
    assert movie["source"] == "opensubtitles" and movie["lines_count"] == 3
    assert movie["downloads_remaining"] == 42
    assert provider.download_calls == [105]
    # Повторный импорт тех же байт — дедупликация по file_hash.
    r2 = c.post("/api/movies/import-remote", json={"file_id": 105, "title": "Again", "language": "en"})
    assert r2.status_code == 409 and r2.json()["error_code"] == "duplicate_file"
    # Фильм доступен в общем списке.
    ids = [m["id"] for m in c.get("/api/movies").json()]
    assert movie["id"] in ids


def test_import_remote_validation_and_errors(env, provider):
    c = env.client
    assert c.post("/api/movies/import-remote", json={"file_id": 0, "language": "en"}).status_code == 422
    assert c.post("/api/movies/import-remote", json={"file_id": "abc", "language": "en"}).status_code == 422
    r = c.post("/api/movies/import-remote", json={"file_id": 105, "language": "de"})
    assert r.status_code == 422 and r.json()["error_code"] == "invalid_language"
    r = c.post("/api/movies/import-remote", data="notjson", headers={"content-type": "application/json"})
    assert r.status_code == 422
    provider.download_error = ProviderError("subtitle_file_not_found", "Файл не найден", status_code=404)
    r = c.post("/api/movies/import-remote", json={"file_id": 404, "language": "en"})
    assert r.status_code == 404 and r.json()["error_code"] == "subtitle_file_not_found"
    # Ничего не сохранилось.
    assert c.get("/api/movies").json() == []


# ------------------------------------------------------------ prewatch + lexicon
def test_prewatch_zipf_filter_and_lexicon(env):
    c = env.client
    m = import_simple(c, watched=0, title="Filter Movie")
    mid = m["id"]

    # Без zipf — прежний режим (совместимость).
    plain = c.get(f"/api/movies/{mid}/prewatch").json()
    assert "funnel" not in plain and "zipf_cutoff" not in plain

    # С порогом — фильтр + воронка.
    low = c.get(f"/api/movies/{mid}/prewatch", params={"zipf": 3.0}).json()
    assert low["zipf_cutoff"] == 3.0 and low["funnel"]["kept"] == low["total"] == 0
    high = c.get(f"/api/movies/{mid}/prewatch", params={"zipf": 5.5}).json()
    assert high["zipf_cutoff"] == 5.5 and high["total"] == 4
    assert all(it["lemma_pos"] in {"NOUN", "VERB", "ADJ", "ADV"} for it in high["items"])
    assert all(it["zipf"] < 5.5 for it in high["items"])
    f = high["funnel"]
    assert f["total"] == 4 and f["kept"] == 4 and f["repeated"] == 1
    assert high["items"][0]["lemma"] == "run" and high["items"][0]["frequency"] == 2

    lex = c.get(f"/api/movies/{mid}/lexicon").json()
    assert lex["language"] == "en" and lex["zipf_cutoff"] == 4.3
    assert lex["zipf_min"] == 3.0 and lex["zipf_max"] == 5.5 and lex["zipf_step"] == 0.1
    assert [p["id"] for p in lex["presets"]] == ["B1", "B2", "C1"]
    assert lex["preset"] == "B2" and lex["default_zipf_cutoff"] == 4.3
    assert lex["funnel"]["total"] == 4
    assert "funnel" in c.get(f"/api/movies/{mid}/lexicon", params={"zipf": 5.5}).json()
    assert c.get("/api/movies/9999/lexicon").status_code == 404


def test_prefs_put_and_persist_across_requests(env):
    c = env.client
    m = import_simple(c, watched=0)
    mid = m["id"]
    r = c.put("/api/lexicon/prefs/en", json={"zipf_cutoff": 5.5})
    assert r.status_code == 200
    body = r.json()
    assert body["zipf_cutoff"] == 5.5 and body["preset"] is None
    assert body["prefs"]["en"]["zipf_cutoff"] == 5.5
    # Клэмп к диапазону 3.0–5.5.
    assert c.put("/api/lexicon/prefs/en", json={"zipf_cutoff": 99}).json()["zipf_cutoff"] == 5.5
    assert c.put("/api/lexicon/prefs/es", json={"zipf": 1.0}).json()["zipf_cutoff"] == 3.0
    # Ошибки.
    assert c.put("/api/lexicon/prefs/de", json={"zipf_cutoff": 4.0}).status_code == 422
    r = c.put("/api/lexicon/prefs/en", json={})
    assert r.status_code == 422 and r.json()["error_code"] == "missing_zipf_cutoff"
    # /lexicon и /prewatch без zipf используют сохранённый порог.
    lex = c.get(f"/api/movies/{mid}/lexicon").json()
    assert lex["zipf_cutoff"] == 5.5 and lex["total"] == 4
    pw = c.get(f"/api/movies/{mid}/prewatch").json()
    assert "funnel" not in pw  # без zipf prewatch остаётся прежним


def test_prewatch_known_all_by_list_and_first_page(env):
    c = env.client
    m = import_simple(c, watched=0)
    mid = m["id"]
    c.put("/api/lexicon/prefs/en", json={"zipf_cutoff": 5.5})
    before = c.get(f"/api/movies/{mid}/lexicon").json()
    assert before["total"] == 4
    # Явный список лемм.
    r = c.post(f"/api/movies/{mid}/known-all", json={"lemmas": ["Run", "today"]})
    assert r.status_code == 200
    assert r.json()["added"] == 2 and r.json()["known"] == ["run", "today"]
    mid_res = c.get(f"/api/movies/{mid}/lexicon").json()
    assert mid_res["funnel"]["known"] == 2 and mid_res["total"] == 2
    assert {it["lemma"] for it in mid_res["items"]} == {"fast", "stop"}
    # Повторное добавление — UPSERT без дублей и без падения.
    assert c.post(f"/api/movies/{mid}/known-all", json=["run"]).json()["added"] == 1
    assert c.get(f"/api/movies/{mid}/lexicon").json()["funnel"]["known"] == 2
    # Пустое тело — первая страница текущего фильтра (fast, stop).
    r = c.post(f"/api/movies/{mid}/known-all", json={})
    assert r.status_code == 200
    assert sorted(r.json()["known"]) == ["fast", "stop"]
    after = c.get(f"/api/movies/{mid}/lexicon").json()
    assert after["total"] == 0 and after["funnel"]["known"] == 4
    assert c.post("/api/movies/9999/known-all", json={}).status_code == 404


# ------------------------------------------------------------ HTML / HTMX
def test_movies_page_has_htmx_and_search_form(env):
    c = env.client
    html = c.get("/movies").text
    assert '<script src="/static/htmx.min.js" defer></script>' in html
    assert "initMovies" in c.get("/static/app.js").text
    assert c.get("/static/htmx.min.js").status_code == 200


def test_movies_search_htmx_fragment_and_json_fallback(env, provider):
    c = env.client
    hx = {"HX-Request": "true"}
    r = c.get("/movies/search", params={"q": "The Matrix", "lang": "en"}, headers=hx)
    assert r.status_code == 200
    assert "The Matrix" in r.text and 'hx-post="/movies/import-remote"' in r.text
    assert 'name="file_id" value="105"' in r.text and 'name="language" value="en"' in r.text
    assert "<html" not in r.text
    # Пустой запрос.
    r = c.get("/movies/search", params={"q": "", "lang": "en"}, headers=hx)
    assert "Введите название" in r.text
    # Ошибка конфигурации — фрагмент с 200 (htmx не делает swap на 4xx/5xx).
    provider.search_error = ProviderError(
        "provider_not_configured", "Не задан TMDB_API_KEY", status_code=503, missing="TMDB_API_KEY"
    )
    r = c.get("/movies/search", params={"q": "x", "lang": "en"}, headers=hx)
    assert r.status_code == 200
    assert "provider_not_configured" in r.text and "TMDB_API_KEY" in r.text
    # Без HX-заголовка — JSON с настоящим статусом.
    r = c.get("/movies/search", params={"q": "x", "lang": "en"})
    assert r.status_code == 503 and r.json()["error_code"] == "provider_not_configured"
    # Неверный lang для HTML приводится к en.
    provider.search_error = None
    r = c.get("/movies/search", params={"q": "x", "lang": "de"}, headers=hx)
    assert r.status_code == 200 and provider.search_calls[-1] == ("x", "en")


def test_movies_import_remote_htmx_fragment(env, provider):
    c = env.client
    hx = {"HX-Request": "true"}
    r = c.post(
        "/movies/import-remote",
        data={"file_id": "105", "title": "The Glacier", "language": "en"},
        headers=hx,
    )
    assert r.status_code == 200
    assert "Импортировано: The Glacier" in r.text and "3 реплик" in r.text
    assert "осталось скачиваний: 42" in r.text and "<html" not in r.text
    movies = c.get("/api/movies").json()
    assert len(movies) == 1 and movies[0]["title"] == "The Glacier"
    detail = c.get(f"/api/movies/{movies[0]['id']}").json()
    assert detail["source"] == "opensubtitles" and detail["lines_count"] == 3
    # Повтор — фрагмент с ошибкой и 200.
    r = c.post("/movies/import-remote", data={"file_id": "105", "language": "en"}, headers=hx)
    assert r.status_code == 200 and "Ошибка импорта" in r.text and "duplicate_file" in r.text
    # Невалидные поля.
    r = c.post("/movies/import-remote", data={"file_id": "0", "language": "en"}, headers=hx)
    assert r.status_code == 200 and "Ошибка импорта" in r.text
    r = c.post("/movies/import-remote", data={"file_id": "105", "language": "de"}, headers=hx)
    assert r.status_code == 200 and "Ошибка импорта" in r.text
    # Без HX — JSON.
    provider.download_error = ProviderError("subtitle_file_not_found", "нет", status_code=404)
    r = c.post("/movies/import-remote", data={"file_id": "404", "language": "en"})
    assert r.status_code == 404 and r.json()["error_code"] == "subtitle_file_not_found"


def test_imported_remote_movie_full_prewatch_flow(env):
    """После импорта из OpenSubtitles фильм доступен в «До просмотра» с фильтром."""
    c = env.client
    movie = c.post(
        "/api/movies/import-remote", json={"file_id": 105, "title": "The Glacier", "language": "en"}
    ).json()
    assert c.get(f"/movies/{movie['id']}").status_code == 200
    assert c.get(f"/movies/{movie['id']}/script").status_code == 200
    lex = c.get(f"/api/movies/{movie['id']}/lexicon").json()
    assert lex["total"] >= 1


def test_prewatch_possessive_s_folds_to_base_word(env):
    """В «До просмотра» subject's сворачивается в subject, а it's остаётся сокращением."""
    c = env.client
    srt = (
        "1\n00:00:01,000 --> 00:00:03,000\nThe subject's mind can trace the idea.\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\nIt's really at the mercy of your subject's prejudice.\n"
    ).encode("utf-8")
    m = c.post(
        "/api/movies/import",
        files={"file": ("p.srt", srt, "text/plain")},
        data={"language": "en", "title": "Possessive"},
    ).json()
    mid = m["id"]
    c.put("/api/lexicon/prefs/en", json={"zipf_cutoff": 5.5})
    lex = c.get(f"/api/movies/{mid}/lexicon").json()
    lemmas = {it["lemma"]: it for it in lex["items"]}
    assert "subject's" not in lemmas
    assert lemmas["subject"]["frequency"] == 2
    assert lemmas["subject"]["surface_top"] == "subject"
    # Сокращение it's — отдельный word_key, не сворачивается к it.
    assert "it's" in lemmas and "it" not in lemmas
    # Цели «учить»/«знаю» с посессивной формой резолвятся в базовую лемму.
    r = c.post(f"/api/movies/{mid}/words/subject%27s/known")
    assert r.status_code == 200 and r.json()["lemma"] == "subject"
    lex2 = c.get(f"/api/movies/{mid}/lexicon").json()
    assert lex2["funnel"]["known"] == 1
    assert all(it["lemma"] != "subject" for it in lex2["items"])
