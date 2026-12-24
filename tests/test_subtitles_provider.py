"""Unit-тесты провайдера субтитров: TMDB + OpenSubtitles REST API v1 (mock httpx)."""
from __future__ import annotations

import json

import httpx
import pytest

from app.providers.subtitles import (
    OpenSubtitlesClient,
    OpenSubtitlesProvider,
    ProviderError,
    TmdbClient,
    build_provider,
    filter_candidates,
    parse_opensubtitles_response,
)

SRT = """1
00:00:01,000 --> 00:00:03,000
Hello there.

2
00:00:04,000 --> 00:00:06,000
How are you doing today?
""".encode("utf-8")


def os_payload() -> dict:
    def row(file_id, lang="en", dl=100, hi=False, mt=False, title="The Matrix", kind="movie", **extra):
        attrs = {
            "language": lang,
            "download_count": dl,
            "hearing_impaired": hi,
            "machine_translated": mt,
            "ai_translated": False,
            "release": "BluRay",
            "ratings": 8.0,
            "files": [{"file_id": file_id, "file_name": "x.srt"}],
            "feature_details": {
                "title": title,
                "year": 1999,
                "imdb_id": 133093,
                "kind": kind,
                **extra,
            },
        }
        return {"id": str(file_id), "type": "subtitle", "attributes": attrs}

    return {
        "total_pages": 1,
        "data": [
            row(101, dl=150),
            row(102, dl=900, hi=True),          # hearing impaired — отсеивается
            row(103, dl=800, mt=True),          # machine translated — отсеивается
            row(104, lang="es", dl=700),        # другой язык — отсеивается при language="en"
            row(105, dl=300, title="Episode 1", kind="episode", season_number=1, episode_number=1),
            {"id": "106", "attributes": {"language": "en", "download_count": 50, "files": []}},  # без file_id
            row(101, dl=150),                   # дубликат file_id
        ],
    }


# --------------------------------------------------------------- parsing/errors
def test_parse_response_filters_and_sorts():
    items = parse_opensubtitles_response(os_payload(), language="en")
    ids = [c.file_id for c in items]
    # 102 (HI) и 103 (MT) отсеяны, 104 (es) не подходит под language="en", дубликат 101 отброшен.
    assert ids == [105, 101]
    assert all(not c.hearing_impaired and not c.machine_translated for c in items)
    assert items[0].download_count == 300 and items[1].download_count == 150
    assert items[0].kind == "episode"
    assert items[0].season_number == 1 and items[0].episode_number == 1
    assert items[1].imdb_id == "133093"
    assert items[1].title == "The Matrix"
    # Без фильтра по языку es-строка тоже попадает (сортировка по download_count по убыванию).
    all_items = parse_opensubtitles_response(os_payload())
    assert [c.file_id for c in all_items] == [104, 105, 101]


def test_parse_garbage_returns_empty():
    assert parse_opensubtitles_response(None) == []
    assert parse_opensubtitles_response({}) == []
    assert parse_opensubtitles_response({"data": "nope"}) == []
    assert parse_opensubtitles_response({"data": [None, {}, {"attributes": None}]}) == []


def test_filter_candidates_rechecks_flags():
    cands = parse_opensubtitles_response(os_payload(), language="en")
    target = [c for c in cands if c.file_id == 101][0]
    target.machine_translated = True
    kept = filter_candidates(cands, language="en")
    assert [c.file_id for c in kept] == [105]


# --------------------------------------------------------------- MockTransport
class Recorder:
    def __init__(self):
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if "api.themoviedb.org" in url:
            return self._tmdb(request)
        if "api.opensubtitles.com" in url:
            return self._os(request)
        if "cdn.opensubtitles.example" in url:
            return httpx.Response(200, content=SRT, headers={"content-type": "application/octet-stream", "content-disposition": 'attachment; filename="The.Matrix.1999.en.srt"'})
        return httpx.Response(404, json={"message": "not found"})

    def _tmdb(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/3/search/movie":
            return httpx.Response(200, json={"page": 1, "total_pages": 1, "results": [{"id": 603, "title": "The Matrix", "release_date": "1999-03-31"}]})
        if path == "/3/search/tv":
            return httpx.Response(200, json={"page": 1, "total_pages": 1, "results": []})
        if path == "/3/movie/603/external_ids":
            return httpx.Response(200, json={"id": 603, "imdb_id": "tt0133093"})
        if path == "/3/movie/999/external_ids":
            return httpx.Response(200, json={"id": 999, "imdb_id": None})
        return httpx.Response(404, json={})

    def _os(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/subtitles":
            # Ответ адаптируем под запрошенный язык.
            payload = os_payload()
            lang = request.url.params.get("languages")
            if lang:
                payload["data"] = [
                    row for row in payload["data"]
                    if (row.get("attributes") or {}).get("language") == lang
                ]
            return httpx.Response(200, json=payload)
        if request.url.path == "/api/v1/download":
            body = json.loads(request.content.decode("utf-8"))
            if body.get("file_id") == 404:
                return httpx.Response(404, json={"message": "not found"})
            if body.get("file_id") == 429:
                return httpx.Response(429, json={"message": "too many"})
            if body.get("file_id") == 400:
                return httpx.Response(400, json={"message": "bad"})
            if body.get("file_id") == 500:
                return httpx.Response(200, json={"remaining": 7})
            return httpx.Response(200, json={"link": "https://cdn.opensubtitles.example/f/101.srt", "remaining": 9, "file_name": "The.Matrix.srt"})
        return httpx.Response(404, json={})


def make_provider(rec: Recorder) -> OpenSubtitlesProvider:
    transport = httpx.MockTransport(rec.handler)
    return OpenSubtitlesProvider(
        TmdbClient("tmdb-key", transport=transport),
        OpenSubtitlesClient("os-key", "WatchAndLearn test UA", transport=transport),
    )


def test_tmdb_search_and_external_ids():
    rec = Recorder()
    tmdb = TmdbClient("tmdb-key", transport=httpx.MockTransport(rec.handler))
    items = tmdb.search("The Matrix")
    assert len(items) == 1
    assert items[0].tmdb_id == 603 and items[0].media_type == "movie" and items[0].year == 1999
    assert tmdb.imdb_id("movie", 603) == "0133093"
    assert tmdb.external_ids("movie", 603)["imdb_tt"] == "tt0133093"
    assert tmdb.imdb_id("movie", 999) is None
    sent = [r for r in rec.requests if r.url.path == "/3/search/movie"][0]
    assert sent.url.params["api_key"] == "tmdb-key" and sent.url.params["query"] == "The Matrix"


def test_provider_search_full_flow():
    rec = Recorder()
    provider = make_provider(rec)
    cands = provider.search("The Matrix", "en")
    # 101 и 105 — после отсева HI/MT; es-строка (104) отсеяна по языку; дубликат 101 отброшен.
    # Сортировка по download_count по убыванию: 105 (300) → 101 (150).
    assert [c.file_id for c in cands] == [105, 101]
    assert all(c.tmdb_id == 603 and c.media_type == "movie" and c.imdb_id == "0133093" for c in cands)
    os_reqs = [r for r in rec.requests if "api.opensubtitles.com" in str(r.url) and r.url.path == "/api/v1/subtitles"]
    assert len(os_reqs) == 1
    req = os_reqs[0]
    assert req.headers["Api-Key"] == "os-key"
    assert req.headers["User-Agent"] == "WatchAndLearn test UA"
    assert req.url.params["imdb_id"] == "0133093"
    assert req.url.params["languages"] == "en"
    assert req.url.params["hearing_impaired"] == "exclude"
    assert req.url.params["machine_translated"] == "exclude"
    assert req.url.params["order_by"] == "download_count"
    assert req.url.params["order_direction"] == "desc"


def test_provider_download_srt():
    rec = Recorder()
    provider = make_provider(rec)
    dl = provider.download(101)
    assert dl.file_id == 101
    assert dl.filename == "The.Matrix.srt"
    assert dl.content == SRT
    assert dl.remaining == 9
    post = [r for r in rec.requests if r.method == "POST"][0]
    assert post.url.path == "/api/v1/download"
    assert json.loads(post.content.decode()) == {"file_id": 101, "sub_format": "srt"}
    # CDN-запрос не тащит Api-Key.
    cdn = [r for r in rec.requests if "cdn.opensubtitles.example" in str(r.url)][0]
    assert "Api-Key" not in cdn.headers


def test_download_errors_map_to_provider_error():
    rec = Recorder()
    provider = make_provider(rec)
    with pytest.raises(ProviderError) as e404:
        provider.download(404)
    assert e404.value.error_code == "subtitle_file_not_found" and e404.value.status_code == 404
    with pytest.raises(ProviderError) as e429:
        provider.download(429)
    assert e429.value.error_code == "opensubtitles_rate_limited"
    with pytest.raises(ProviderError) as e400:
        provider.download(400)
    assert e400.value.error_code == "opensubtitles_error" and e400.value.status_code == 502
    with pytest.raises(ProviderError) as enolink:
        provider.download(500)
    assert enolink.value.error_code == "opensubtitles_no_link"
    with pytest.raises(ProviderError) as eid:
        provider.download(0)
    assert eid.value.error_code == "invalid_file_id" and eid.value.status_code == 422


def test_search_errors_auth_and_rate_limit():
    def handler(request: httpx.Request) -> httpx.Response:
        if "themoviedb" in str(request.url):
            return httpx.Response(200, json={"results": []})
        if request.url.path == "/api/v1/subtitles":
            return httpx.Response(401, json={"message": "bad key"})
        return httpx.Response(404)

    with pytest.raises(ProviderError) as exc:
        OpenSubtitlesClient("k", "ua", transport=httpx.MockTransport(handler)).search(imdb_id="tt0133093")
    assert exc.value.error_code == "opensubtitles_auth_error"

    def rate_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"message": "slow down"})

    with pytest.raises(ProviderError) as exc2:
        OpenSubtitlesClient("k", "ua", transport=httpx.MockTransport(rate_handler)).search(imdb_id="tt0133093")
    assert exc2.value.error_code == "opensubtitles_rate_limited"


def test_missing_keys_raise_provider_not_configured():
    with pytest.raises(ProviderError) as e1:
        TmdbClient("", transport=httpx.MockTransport(lambda r: httpx.Response(500))).search("x")
    assert e1.value.error_code == "provider_not_configured" and e1.value.status_code == 503 and e1.value.missing == "TMDB_API_KEY"
    with pytest.raises(ProviderError) as e2:
        OpenSubtitlesClient("", "ua", transport=httpx.MockTransport(lambda r: httpx.Response(500))).search(imdb_id="tt1")
    assert e2.value.error_code == "provider_not_configured" and e2.value.missing == "OPENSUBTITLES_API_KEY"


def test_invalid_language_and_empty_query():
    rec = Recorder()
    provider = make_provider(rec)
    assert provider.search("  ", "en") == []
    with pytest.raises(ProviderError) as exc:
        provider.search("The Matrix", "de")
    assert exc.value.error_code == "invalid_language" and exc.value.status_code == 422


def test_build_provider_uses_settings():
    class S:
        tmdb_key = "t"
        opensubtitles_key = "o"
        opensubtitles_ua = "UA"

    rec = Recorder()
    p = build_provider(S(), transport=httpx.MockTransport(rec.handler))
    items = p.search("The Matrix", "en")
    assert len(items) == 2
    assert isinstance(p, OpenSubtitlesProvider)
