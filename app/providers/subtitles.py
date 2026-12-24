"""Провайдеры субтитров: абстракция `SubtitleProvider` + TMDB + OpenSubtitles REST API v1.

Схема работы:
  1. TMDB (`/search/movie`, `/search/tv`) находит фильм/сериал по названию и
     берёт `imdb_id` через `/movie/{id}/external_ids` или `/tv/{id}/external_ids`.
  2. OpenSubtitles REST API v1 (`GET /api/v1/subtitles`) отдаёт список файлов
     по `imdb_id`; исключаем `hearing_impaired` и `machine_translated`,
     сортируем по `download_count` (по убыванию).
  3. `POST /api/v1/download` возвращает ссылку на файл, который скачивается
     как `.srt`.

Транспорт `httpx` инъектируется (`transport=`), поэтому в тестах сеть не
нужна — достаточно `httpx.MockTransport`.
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

import httpx

TMDB_BASE = "https://api.themoviedb.org/3"
OPENSUBTITLES_BASE = "https://api.opensubtitles.com/api/v1"
DEFAULT_TIMEOUT = 10.0
MAX_TMDB_CANDIDATES = 6
MAX_SEARCH_RESULTS = 30


class ProviderError(Exception):
    """Ошибка внешнего провайдера; `status_code` — предлагаемый HTTP-статус API."""

    def __init__(self, error_code: str, detail: str = "", *, status_code: int = 502, missing: str | None = None) -> None:
        super().__init__(detail or error_code)
        self.error_code = error_code
        self.detail = detail or error_code
        self.status_code = status_code
        self.missing = missing


def _require_key(value: str, env_name: str) -> str:
    key = (value or "").strip()
    if not key:
        raise ProviderError(
            "provider_not_configured",
            f"Не задан {env_name} (см. .env.example)",
            status_code=503,
            missing=env_name,
        )
    return key


def _norm_imdb_id(value: Any) -> str | None:
    """`tt0133093` / `0133093` / 133093 → `0133093` (без префикса tt)."""
    if value is None:
        return None
    raw = str(value).strip()
    if raw.startswith("tt"):
        raw = raw[2:]
    return raw if raw.isdigit() else None


def _int_or_zero(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _year_from_date(value: Any) -> int | None:
    if not value:
        return None
    m = re.match(r"^(\d{4})", str(value))
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------------------
# Модели
# ---------------------------------------------------------------------------

@dataclass
class TmdbItem:
    tmdb_id: int
    media_type: str  # 'movie' | 'tv'
    title: str
    original_title: str = ""
    year: int | None = None
    overview: str = ""
    original_language: str | None = None
    imdb_id: str | None = None  # цифры без префикса tt

    @property
    def imdb_tt(self) -> str | None:
        return f"tt{self.imdb_id}" if self.imdb_id else None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class SubtitleCandidate:
    file_id: int
    title: str
    language: str
    release: str = ""
    download_count: int = 0
    hearing_impaired: bool = False
    machine_translated: bool = False
    ai_translated: bool = False
    imdb_id: str | None = None
    year: int | None = None
    kind: str | None = None  # 'movie' | 'episode' | 'tv'
    season_number: int | None = None
    episode_number: int | None = None
    movie_name: str | None = None
    ratings: float | None = None
    tmdb_id: int | None = None
    media_type: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class DownloadedSubtitle:
    file_id: int
    filename: str
    content: bytes
    remaining: int | None = None
    link: str | None = field(default=None, repr=False)


# ---------------------------------------------------------------------------
# TMDB
# ---------------------------------------------------------------------------

class TmdbClient:
    """Клиент TMDB API v3: поиск фильмов/сериалов и получение `imdb_id`."""

    def __init__(
        self,
        api_key: str | None,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        base_url: str = TMDB_BASE,
    ) -> None:
        self.api_key = api_key or ""
        self._transport = transport
        self._timeout = timeout
        self._base_url = base_url.rstrip("/")

    def _client(self) -> httpx.Client:
        return httpx.Client(transport=self._transport, timeout=self._timeout, follow_redirects=True)

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict:
        key = _require_key(self.api_key, "TMDB_API_KEY")
        query = dict(params or {})
        query["api_key"] = key
        url = f"{self._base_url}{path}"
        try:
            with self._client() as client:
                resp = client.get(url, params=query)
        except httpx.HTTPError as exc:
            raise ProviderError("tmdb_unavailable", f"TMDB недоступен: {exc}", status_code=502) from exc
        if resp.status_code in (401, 403):
            raise ProviderError("tmdb_auth_error", "TMDB отклонил ключ", status_code=502)
        if resp.status_code == 404:
            return {}
        if resp.status_code >= 400:
            raise ProviderError("tmdb_error", f"TMDB вернул {resp.status_code}", status_code=502)
        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderError("tmdb_bad_response", "Некорректный ответ TMDB", status_code=502) from exc
        if not isinstance(data, dict):
            raise ProviderError("tmdb_bad_response", "Некорректный ответ TMDB", status_code=502)
        return data

    def search(self, query: str, *, pages: int = 1) -> list[TmdbItem]:
        q = (query or "").strip()
        if not q:
            return []
        items: list[TmdbItem] = []
        for media_type, path, title_key, date_key in (
            ("movie", "/search/movie", "title", "release_date"),
            ("tv", "/search/tv", "name", "first_air_date"),
        ):
            for page in range(1, max(1, pages) + 1):
                data = self._get(
                    path,
                    {"query": q, "include_adult": "false", "language": "en-US", "page": page},
                )
                for raw in data.get("results") or []:
                    if not isinstance(raw, dict) or raw.get("id") is None:
                        continue
                    title = str(raw.get(title_key) or raw.get("original_title") or raw.get("original_name") or "").strip()
                    if not title:
                        continue
                    items.append(
                        TmdbItem(
                            tmdb_id=int(raw["id"]),
                            media_type=media_type,
                            title=title,
                            original_title=str(raw.get("original_title") or raw.get("original_name") or ""),
                            year=_year_from_date(raw.get(date_key)),
                            overview=str(raw.get("overview") or ""),
                            original_language=raw.get("original_language"),
                        )
                    )
                if page >= _int_or_zero(data.get("total_pages") or 1):
                    break
        # Более популярные результаты TMDB — первыми (популярность не в модели, порядок API сохраняем).
        return items

    def external_ids(self, media_type: str, tmdb_id: int) -> dict:
        path = f"/{'tv' if media_type == 'tv' else 'movie'}/{int(tmdb_id)}/external_ids"
        data = self._get(path)
        imdb = _norm_imdb_id(data.get("imdb_id"))
        return {"imdb_id": imdb, "imdb_tt": f"tt{imdb}" if imdb else None}

    def imdb_id(self, media_type: str, tmdb_id: int) -> str | None:
        return self.external_ids(media_type, tmdb_id)["imdb_id"]


# ---------------------------------------------------------------------------
# Разбор ответа OpenSubtitles
# ---------------------------------------------------------------------------

def parse_opensubtitles_response(payload: Any, *, language: str | None = None) -> list[SubtitleCandidate]:
    """Разбирает JSON `GET /api/v1/subtitles` в список кандидатов.

    Правила:
      - исключаем записи с `hearing_impaired == true` и `machine_translated == true`;
      - язык записи должен совпадать с запрошенным (если он передан);
      - запись без `files[].file_id` пропускаем;
      - сортировка по `download_count` по убыванию (при равенстве — по рейтингу).
    """
    if not isinstance(payload, dict):
        return []
    rows = payload.get("data")
    if not isinstance(rows, list):
        return []
    out: list[SubtitleCandidate] = []
    seen: set[int] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        attrs = row.get("attributes")
        if not isinstance(attrs, dict):
            continue
        if bool(attrs.get("hearing_impaired")):
            continue
        if bool(attrs.get("machine_translated")):
            continue
        lang = str(attrs.get("language") or "").strip().lower()
        if language and lang and lang != language.lower():
            continue
        files = attrs.get("files")
        file_id: int | None = None
        if isinstance(files, list):
            for f in files:
                if isinstance(f, dict) and f.get("file_id") is not None:
                    file_id = _int_or_zero(f.get("file_id"))
                    break
        if not file_id or file_id in seen:
            continue
        seen.add(file_id)
        feature = attrs.get("feature_details") if isinstance(attrs.get("feature_details"), dict) else {}
        imdb = _norm_imdb_id(feature.get("imdb_id"))
        ratings = attrs.get("ratings")
        try:
            rating_val = float(ratings) if ratings is not None else None
        except (TypeError, ValueError):
            rating_val = None
        out.append(
            SubtitleCandidate(
                file_id=file_id,
                title=str(feature.get("title") or feature.get("movie_name") or "").strip(),
                language=lang or (language or ""),
                release=str(attrs.get("release") or "").strip(),
                download_count=_int_or_zero(attrs.get("download_count")),
                hearing_impaired=False,
                machine_translated=False,
                ai_translated=bool(attrs.get("ai_translated")),
                imdb_id=imdb,
                year=_year_from_date(feature.get("year") or feature.get("feature_year")),
                kind=feature.get("kind") or ("episode" if feature.get("episode_number") else None),
                season_number=feature.get("season_number"),
                episode_number=feature.get("episode_number"),
                movie_name=feature.get("movie_name"),
                ratings=rating_val,
            )
        )
    out.sort(key=lambda c: (-c.download_count, -(c.ratings or 0.0), c.file_id))
    return out


def filter_candidates(candidates: Iterable[SubtitleCandidate], *, language: str | None = None) -> list[SubtitleCandidate]:
    """Повторная защита от `hearing_impaired`/`machine_translated` + сортировка."""
    kept = [
        c for c in candidates
        if not c.hearing_impaired and not c.machine_translated and (not language or c.language == language)
    ]
    kept.sort(key=lambda c: (-c.download_count, -(c.ratings or 0.0), c.file_id))
    return kept


# ---------------------------------------------------------------------------
# OpenSubtitles REST API v1
# ---------------------------------------------------------------------------

class OpenSubtitlesClient:
    """Клиент OpenSubtitles REST API v1 (`Api-Key` + обязательный `User-Agent`)."""

    def __init__(
        self,
        api_key: str | None,
        user_agent: str | None,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        base_url: str = OPENSUBTITLES_BASE,
    ) -> None:
        self.api_key = api_key or ""
        self.user_agent = (user_agent or "").strip()
        self._transport = transport
        self._timeout = timeout
        self._base_url = base_url.rstrip("/")

    def _headers(self) -> dict[str, str]:
        key = _require_key(self.api_key, "OPENSUBTITLES_API_KEY")
        return {
            "Api-Key": key,
            "User-Agent": self.user_agent or "WatchAndLearn v1.4",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _client(self) -> httpx.Client:
        return httpx.Client(transport=self._transport, timeout=self._timeout, follow_redirects=True)

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        headers = self._headers()
        url = f"{self._base_url}{path}"
        try:
            with self._client() as client:
                resp = client.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise ProviderError("opensubtitles_unavailable", f"OpenSubtitles недоступен: {exc}", status_code=502) from exc
        return resp

    def search(self, *, imdb_id: str | None = None, query: str | None = None, language: str = "en") -> list[SubtitleCandidate]:
        """`GET /api/v1/subtitles` с фильтрацией `hearing_impaired`/`machine_translated`."""
        if language not in ("en", "es"):
            raise ProviderError("invalid_language", "language должен быть en или es", status_code=422)
        params: dict[str, Any] = {
            "languages": language,
            "hearing_impaired": "exclude",
            "machine_translated": "exclude",
            "ai_translated": "exclude",
            "order_by": "download_count",
            "order_direction": "desc",
        }
        imdb = _norm_imdb_id(imdb_id)
        if imdb:
            params["imdb_id"] = imdb
        elif query:
            params["query"] = query.strip()
        else:
            return []
        resp = self._request("GET", "/subtitles", params=params)
        if resp.status_code in (401, 403):
            raise ProviderError("opensubtitles_auth_error", "OpenSubtitles отклонил ключ или User-Agent", status_code=502)
        if resp.status_code == 429:
            raise ProviderError("opensubtitles_rate_limited", "OpenSubtitles: превышен лимит запросов", status_code=502)
        if resp.status_code >= 400:
            raise ProviderError("opensubtitles_error", f"OpenSubtitles вернул {resp.status_code}", status_code=502)
        try:
            payload = resp.json()
        except ValueError as exc:
            raise ProviderError("opensubtitles_bad_response", "Некорректный ответ OpenSubtitles", status_code=502) from exc
        return parse_opensubtitles_response(payload, language=language)

    def download(self, file_id: int) -> DownloadedSubtitle:
        """`POST /api/v1/download` → ссылка → байты `.srt`."""
        if not file_id or int(file_id) <= 0:
            raise ProviderError("invalid_file_id", "file_id должен быть положительным числом", status_code=422)
        resp = self._request("POST", "/download", json={"file_id": int(file_id), "sub_format": "srt"})
        if resp.status_code == 404:
            raise ProviderError("subtitle_file_not_found", "Файл субтитров не найден в OpenSubtitles", status_code=404)
        if resp.status_code in (401, 403):
            raise ProviderError("opensubtitles_auth_error", "OpenSubtitles отклонил ключ или User-Agent", status_code=502)
        if resp.status_code == 406:
            raise ProviderError("opensubtitles_quota", "OpenSubtitles: исчерпана квота скачиваний", status_code=502)
        if resp.status_code == 429:
            raise ProviderError("opensubtitles_rate_limited", "OpenSubtitles: превышен лимит запросов", status_code=502)
        if resp.status_code >= 400:
            raise ProviderError("opensubtitles_error", f"OpenSubtitles вернул {resp.status_code}", status_code=502)
        try:
            payload = resp.json()
        except ValueError as exc:
            raise ProviderError("opensubtitles_bad_response", "Некорректный ответ OpenSubtitles", status_code=502) from exc
        link = payload.get("link") if isinstance(payload, dict) else None
        if not link or not isinstance(link, str):
            raise ProviderError("opensubtitles_no_link", "OpenSubtitles не вернул ссылку на файл", status_code=502)
        remaining = payload.get("remaining")
        file_name = payload.get("file_name") or ""
        return self._fetch_file(file_id, link, file_name=file_name, remaining=remaining)

    def _fetch_file(self, file_id: int, link: str, *, file_name: str = "", remaining: int | None = None) -> DownloadedSubtitle:
        try:
            # Ссылка на CDN OpenSubtitles: заголовки API не нужны и могут мешать.
            with self._client() as client:
                resp = client.get(link)
        except httpx.HTTPError as exc:
            raise ProviderError("subtitle_download_failed", f"Не удалось скачать файл: {exc}", status_code=502) from exc
        if resp.status_code == 404:
            raise ProviderError("subtitle_file_not_found", "Файл субтитров недоступен по ссылке", status_code=404)
        if resp.status_code >= 400:
            raise ProviderError("subtitle_download_failed", f"Скачивание вернуло {resp.status_code}", status_code=502)
        content = resp.content or b""
        if not content:
            raise ProviderError("subtitle_download_failed", "Пустой файл субтитров", status_code=502)
        fname = (file_name or "").strip() or _filename_from_disposition(resp.headers.get("content-disposition", ""))
        if not fname:
            fname = f"opensubtitles_{int(file_id)}.srt"
        fname = fname.replace("\\", "/").split("/")[-1][:200] or f"opensubtitles_{int(file_id)}.srt"
        if not fname.lower().endswith((".srt", ".vtt")):
            fname = fname.rsplit(".", 1)[0] + ".srt" if "." in fname else fname + ".srt"
        try:
            remaining_int = int(remaining) if remaining is not None else None
        except (TypeError, ValueError):
            remaining_int = None
        return DownloadedSubtitle(file_id=int(file_id), filename=fname, content=content, remaining=remaining_int, link=link)


def _filename_from_disposition(header: str) -> str:
    if not header:
        return ""
    m = re.search(r"filename\*=UTF-8''([^;]+)", header, re.I)
    if m:
        from urllib.parse import unquote

        return unquote(m.group(1).strip().strip('"'))
    m = re.search(r'filename="?([^";]+)"?', header, re.I)
    return m.group(1).strip() if m else ""


# ---------------------------------------------------------------------------
# Абстракция и композитный провайдер
# ---------------------------------------------------------------------------

class SubtitleProvider(ABC):
    """Абстракция источника субтитров."""

    @abstractmethod
    def search(self, query: str, language: str) -> list[SubtitleCandidate]:
        """Кандидаты по названию фильма/сериала (отсортированы по полезности)."""
        raise NotImplementedError

    @abstractmethod
    def download(self, file_id: int) -> DownloadedSubtitle:
        """Скачивает `.srt` по `file_id`."""
        raise NotImplementedError


class OpenSubtitlesProvider(SubtitleProvider):
    """TMDB (поиск + `imdb_id`) → OpenSubtitles (список + скачивание)."""

    def __init__(self, tmdb: TmdbClient, opensubtitles: OpenSubtitlesClient) -> None:
        self.tmdb = tmdb
        self.opensubtitles = opensubtitles

    def search(self, query: str, language: str) -> list[SubtitleCandidate]:
        if language not in ("en", "es"):
            raise ProviderError("invalid_language", "language должен быть en или es", status_code=422)
        q = (query or "").strip()
        if not q:
            return []
        tmdb_items = self.tmdb.search(q)[:MAX_TMDB_CANDIDATES]
        results: list[SubtitleCandidate] = []
        seen_files: set[int] = set()
        for item in tmdb_items:
            imdb = self.tmdb.imdb_id(item.media_type, item.tmdb_id)
            if not imdb:
                continue
            item.imdb_id = imdb
            cands = self.opensubtitles.search(imdb_id=imdb, language=language)
            for c in cands:
                if c.file_id in seen_files:
                    continue
                seen_files.add(c.file_id)
                c.tmdb_id = item.tmdb_id
                c.media_type = item.media_type
                c.imdb_id = imdb
                if not c.title:
                    c.title = item.title
                if not c.year:
                    c.year = item.year
                results.append(c)
        results.sort(key=lambda c: (-c.download_count, -(c.ratings or 0.0), c.file_id))
        return results[:MAX_SEARCH_RESULTS]

    def download(self, file_id: int) -> DownloadedSubtitle:
        return self.opensubtitles.download(file_id)


def build_provider(settings: Any, *, transport: httpx.BaseTransport | None = None) -> OpenSubtitlesProvider:
    """Собирает провайдера из настроек; ключи проверяются при первом запросе."""
    tmdb = TmdbClient(settings.tmdb_key, transport=transport)
    os_client = OpenSubtitlesClient(
        settings.opensubtitles_key,
        settings.opensubtitles_ua,
        transport=transport,
    )
    return OpenSubtitlesProvider(tmdb, os_client)
