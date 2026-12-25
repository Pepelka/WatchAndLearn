"""FastAPI-приложение WatchAndLearn (MVP v1.4)."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import pages
from .config import Settings, get_settings
from .db import apply_migrations, connect, transaction
from .nlp import BaseNlp, load_nlp
from .nlp.lexical_filter import (
    ZIPF_MAX,
    ZIPF_MIN,
    ZIPF_PRESETS,
    ZIPF_STEP,
    clamp_cutoff,
    get_zipf_cutoff,
    lexicon_prefs,
    preset_for,
    set_zipf_cutoff,
)
from .normalize import phrase_norm
from .providers.subtitles import SubtitleProvider, build_provider
from .services import (
    ApiError,
    _fetch_card_row,
    _outcome_fields,
    _outcome_to_fields,
    add_card_from_reader,
    apply_translation_outcome,
    build_card_with_translation,
    card_to_json,
    compute_stats,
    create_word_card_from_prewatch,
    delete_card,
    delete_known,
    delete_movie,
    get_movie,
    get_script_lines,
    import_movie,
    find_word_card,
    list_cards,
    list_known,
    list_movies,
    lookup_cache,
    prewatch_filtered_page,
    prewatch_known_all,
    prewatch_page,
    prewatch_word_for_learn,
    rate_card,
    reset_card,
    retire_card,
    review_next,
    set_known_status,
    update_card_translation,
    update_movie,
    upsert_known,
)
from .services.subtitle_import import import_remote, search_movies
from .translate import DeepLClient, TranslateOutcome
from .tts import MAX_AUTO_ATTEMPTS, TtsError, TtsService, audio_filename, safe_filename

STATIC_DIR = Path(__file__).resolve().parent / "static"


class AppState:
    def __init__(
        self,
        settings: Settings,
        *,
        deepl_transport=None,
        nlp: BaseNlp | None = None,
        tts_engine: Any = "default",
        clock=None,
        subtitles_provider: SubtitleProvider | None = None,
    ) -> None:
        self.settings = settings
        self.deepl = DeepLClient(settings, transport=deepl_transport)
        self.nlp: BaseNlp = nlp or load_nlp()
        if tts_engine == "default":
            self.tts = TtsService(settings)
        else:
            self.tts = TtsService(settings, engine=tts_engine)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.subtitles_provider: SubtitleProvider = subtitles_provider or build_provider(settings)
        # (card_id, kind) с активной фоновой генерацией — защита от дублей задач.
        self.tts_inflight: set[tuple[int, str]] = set()
        # Имена файлов озвучки слов «До просмотра» с активной генерацией.
        self.tts_word_inflight: set[str] = set()

    def now(self) -> datetime:
        return self.clock()


@contextmanager
def db_conn(state: AppState) -> Iterator:
    conn = connect(state.settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def _json_safe(value: Any) -> Any:
    return value


def create_app(
    settings: Settings | None = None,
    *,
    deepl_transport=None,
    nlp: BaseNlp | None = None,
    tts_engine: Any = "default",
    clock=None,
    subtitles_provider: SubtitleProvider | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    wl_state = AppState(
        settings,
        deepl_transport=deepl_transport,
        nlp=nlp,
        tts_engine=tts_engine,
        clock=clock,
        subtitles_provider=subtitles_provider,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Event loop приложения нужен TTS-сервису для запуска фоновых задач
        # из sync-эндпоинтов (FastAPI выполняет их в пуле потоков).
        wl_state.tts.attach_loop(asyncio.get_running_loop())
        try:
            yield
        finally:
            wl_state.tts.attach_loop(None)

    app = FastAPI(title="WatchAndLearn", version="1.4", lifespan=lifespan)
    app.state.wl = wl_state
    Path(settings.audio_dir).mkdir(parents=True, exist_ok=True)
    apply_migrations(settings.db_path)

    @app.exception_handler(ApiError)
    async def api_error_handler(request: Request, exc: ApiError):
        return JSONResponse(
            {"error_code": exc.error_code, "detail": exc.detail},
            status_code=exc.status_code,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError):
        if request.url.path.startswith("/api/"):
            first = exc.errors()[0] if exc.errors() else {}
            loc = ".".join(str(x) for x in first.get("loc", []))
            return JSONResponse(
                {"error_code": "validation_error", "detail": f"{loc}: {first.get('msg', 'invalid request')}"},
                status_code=422,
            )
        return JSONResponse({"detail": exc.errors()}, status_code=422)

    def st(request: Request) -> AppState:
        return request.app.state.wl

    def card_json(conn, row, reveal_context: bool = False) -> dict:
        return card_to_json(conn, row, tts_exists=st_obj.tts.exists, reveal_context=reveal_context)

    st_obj = app.state.wl  # noqa: F841 — используется в замыканиях после инициализации

    # ------------------------------------------------------------------ TTS
    def _start_audio(state: AppState, conn, card_id: int, kind: str, *, manual: bool) -> dict:
        if kind not in ("phrase", "context"):
            raise ApiError(422, "invalid_kind", "kind должен быть phrase или context")
        row = _fetch_card_row(conn, card_id)
        if kind == "phrase":
            text = row["phrase"]
        else:
            text = row["context_line"]
            if not text:
                raise ApiError(422, "no_context", "У карточки нет контекста для озвучки")
        filename = audio_filename(row["language"], state.settings.voice_for(row["language"]), phrase_norm(text))
        now = state.now()
        now_candidate = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        inflight_key = (card_id, kind)
        with transaction(conn):
            conn.execute(
                "INSERT OR IGNORE INTO card_audio (card_id, kind, pending, attempts) VALUES (?, ?, 0, 0)",
                (card_id, kind),
            )
            arow = conn.execute(
                "SELECT * FROM card_audio WHERE card_id = ? AND kind = ?", (card_id, kind)
            ).fetchone()
            # Файл уже готов на диске?
            if state.tts.exists(filename):
                conn.execute(
                    "UPDATE card_audio SET audio_path = ?, pending = 0, error = NULL, updated_at = ? "
                    "WHERE card_id = ? AND kind = ?",
                    (filename, now_candidate, card_id, kind),
                )
                return {
                    "state": "ready",
                    "audio_url": f"/api/audio/{filename}",
                    "pending": 0,
                    "attempts": arow["attempts"],
                    "error": None,
                }
            already_running = inflight_key in state.tts_inflight
            if manual:
                conn.execute(
                    "UPDATE card_audio SET audio_path = NULL, pending = 1, attempts = 0, error = NULL, "
                    "updated_at = ? WHERE card_id = ? AND kind = ?",
                    (now_candidate, card_id, kind),
                )
                should_start = not already_running
                if should_start:
                    state.tts_inflight.add(inflight_key)
            else:
                # Неудачная попытка оставляет pending=1 (по §1.6), поэтому
                # критерий автоповтора — attempts < 3 и отсутствие активной задачи.
                if already_running or arow["attempts"] >= MAX_AUTO_ATTEMPTS:
                    should_start = False
                else:
                    conn.execute(
                        "UPDATE card_audio SET audio_path = NULL, pending = 1, error = NULL, updated_at = ? "
                        "WHERE card_id = ? AND kind = ?",
                        (now_candidate, card_id, kind),
                    )
                    should_start = True
                    state.tts_inflight.add(inflight_key)
        if should_start:
            def on_done(ok: bool, err: str | None) -> None:
                try:
                    state.tts_inflight.discard(inflight_key)
                    with db_conn(state) as c2:
                        with transaction(c2):
                            if ok and state.tts.exists(filename):
                                c2.execute(
                                    "UPDATE card_audio SET audio_path = ?, pending = 0, error = NULL, "
                                    "updated_at = ? WHERE card_id = ? AND kind = ?",
                                    (filename, state.now().strftime("%Y-%m-%dT%H:%M:%SZ"), card_id, kind),
                                )
                            else:
                                c2.execute(
                                    "UPDATE card_audio SET pending = 1, attempts = attempts + 1, error = ?, "
                                    "updated_at = ? WHERE card_id = ? AND kind = ?",
                                    (err or "tts_error", state.now().strftime("%Y-%m-%dT%H:%M:%SZ"), card_id, kind),
                                )
                except Exception:  # noqa: BLE001
                    state.tts_inflight.discard(inflight_key)

            try:
                state.tts.spawn(text, row["language"], filename, on_done)
            except TtsError:
                # Движок/loop недоступны: снимаем pending, чтобы не залипнуть навсегда.
                state.tts_inflight.discard(inflight_key)
                with transaction(conn):
                    conn.execute(
                        "UPDATE card_audio SET pending = 0, error = 'tts_unavailable', updated_at = ? "
                        "WHERE card_id = ? AND kind = ?",
                        (now_candidate, card_id, kind),
                    )
        arow = conn.execute(
            "SELECT * FROM card_audio WHERE card_id = ? AND kind = ?", (card_id, kind)
        ).fetchone()
        return {
            "state": "pending" if arow["pending"] else "idle",
            "audio_url": f"/api/audio/{arow['audio_path']}" if arow["audio_path"] and state.tts.exists(arow["audio_path"]) else None,
            "pending": arow["pending"],
            "attempts": arow["attempts"],
            "error": arow["error"],
        }

    def _auto_audio(state: AppState, conn, card: dict) -> None:
        """Автогенерация озвучки при показе видимой карточки (attemps < 3)."""
        if not state.settings.tts_enabled:
            return
        kinds = ["phrase"] + (["context"] if card.get("context_line") else [])
        for kind in kinds:
            try:
                _start_audio(state, conn, card["id"], kind, manual=False)
            except ApiError:
                pass

    def _word_audio_filename(state: AppState, language: str, text: str) -> str:
        if language not in ("en", "es"):
            raise ApiError(422, "invalid_language", "language должен быть en или es")
        norm = phrase_norm(text)
        if not norm:
            raise ApiError(422, "empty_text", "Нужен текст слова")
        return audio_filename(language, state.settings.voice_for(language), norm)

    def _word_audio_unavailable() -> dict:
        return {
            "state": "unavailable",
            "audio_url": None,
            "pending": 0,
            "error": "tts_unavailable",
        }

    def _word_audio_error(res: dict) -> dict:
        """Тело ответа 503: недоступная озвучка + человекочитаемый `detail` для тоста."""
        return {
            **_word_audio_unavailable(),
            "detail": "Озвучка недоступна",
            "error": res.get("error", "tts_unavailable"),
        }

    def _start_word_audio(state: AppState, language: str, text: str) -> tuple[dict, int]:
        """Озвучка отдельного слова из «До просмотра» (без записи в `card_audio`).

        Использует тот же кеш `.mp3`, что и карточки: имя файла —
        `audio_filename(language, voice, phrase_norm(text))`.
        """
        filename = _word_audio_filename(state, language, text)
        norm = phrase_norm(text)
        if state.tts.exists(filename):
            return {
                "state": "ready",
                "audio_url": f"/api/audio/{filename}",
                "pending": 0,
            }, 200
        if state.tts.engine is None:
            return _word_audio_unavailable(), 503
        started = False
        if filename not in state.tts_word_inflight:
            state.tts_word_inflight.add(filename)

            def on_done(ok: bool, err: str | None) -> None:
                state.tts_word_inflight.discard(filename)

            try:
                state.tts.spawn(norm, language, filename, on_done)
                started = True
            except TtsError:
                state.tts_word_inflight.discard(filename)
                return _word_audio_unavailable(), 503
        return {
            "state": "pending",
            "audio_url": None,
            "pending": 1,
            "background": started,
        }, 202

    def _word_audio_status(state: AppState, language: str, text: str) -> tuple[dict, int]:
        """Статус озвучки слова без запуска новой генерации (для опроса с клиента)."""
        filename = _word_audio_filename(state, language, text)
        if state.tts.exists(filename):
            return {
                "state": "ready",
                "audio_url": f"/api/audio/{filename}",
                "pending": 0,
            }, 200
        if state.tts.engine is None:
            return _word_audio_unavailable(), 503
        return {
            "state": "pending",
            "audio_url": None,
            "pending": 1,
            "background": False,
        }, 202

    # ------------------------------------------------------------ healthz
    @app.get("/healthz")
    def healthz():
        with db_conn(st_obj) as conn:
            conn.execute("SELECT 1").fetchone()
        return {"status": "ok", "db": "ok"}

    @app.get("/api/healthz")
    def api_healthz():
        return healthz()

    # -------------------------------------------------------------- stats
    def _stats_payload(state: AppState, conn) -> dict:
        try:
            if state.settings.deepl_key:
                asyncio.get_event_loop()
        except Exception:  # noqa: BLE001
            pass
        return compute_stats(conn, state.settings, state.now(), state.deepl)

    @app.get("/api/stats")
    async def api_stats(request: Request):
        state = st(request)
        if state.settings.deepl_key:
            await state.deepl.get_usage()
        with db_conn(state) as conn:
            return compute_stats(conn, state.settings, state.now(), state.deepl)

    @app.get("/stats", response_class=HTMLResponse)
    def stats_page(request: Request):
        return HTMLResponse(pages.render("stats", state=st(request)))

    # ------------------------------------------------------------- movies
    @app.get("/api/movies")
    def api_movies(request: Request):
        with db_conn(st(request)) as conn:
            return list_movies(conn)

    @app.post("/api/movies/import")
    async def api_import(
        request: Request,
        file: UploadFile = File(...),
        language: str = Form(...),
        title: str | None = Form(None),
    ):
        state = st(request)
        data = await file.read()
        with db_conn(state) as conn:
            with transaction(conn):
                movie = import_movie(
                    conn, state.settings, filename=file.filename or "upload",
                    data=data, language=language, title=title,
                )
        return JSONResponse(movie, status_code=201)

    # ---------------------------------------------------- subtitle search
    def _search_movies_payload(state: AppState, q: str, lang: str) -> dict:
        """JSON-результат поиска кандидатов; при отсутствии ключей — 503 с `missing`."""
        try:
            items = search_movies(state.subtitles_provider, q, lang)
        except ApiError as exc:
            payload = {"error_code": exc.error_code, "detail": exc.detail}
            if exc.error_code == "provider_not_configured":
                payload["missing"] = exc.detail
            raise
        return {"query": q, "language": lang, "items": items, "total": len(items)}

    @app.get("/api/movies/search")
    def api_movies_search(request: Request, q: str = "", lang: str = "en"):
        state = st(request)
        if lang not in ("en", "es"):
            raise ApiError(422, "invalid_language", "lang должен быть en или es")
        if not (q or "").strip():
            return {"query": "", "language": lang, "items": [], "total": 0}
        return _search_movies_payload(state, q.strip(), lang)

    @app.post("/api/movies/import-remote")
    async def api_movies_import_remote(request: Request):
        state = st(request)
        try:
            body = await request.json()
        except Exception:
            raise ApiError(422, "invalid_body", "Ожидается JSON с file_id, title, language")
        if not isinstance(body, dict):
            raise ApiError(422, "invalid_body", "Ожидается JSON с file_id, title, language")
        try:
            file_id = int(body.get("file_id"))
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_file_id", "file_id должен быть целым числом")
        language = body.get("language")
        title = body.get("title")
        if language not in ("en", "es"):
            raise ApiError(422, "invalid_language", "language должен быть en или es")
        with db_conn(state) as conn:
            with transaction(conn):
                movie = import_remote(
                    conn,
                    state.settings,
                    state.subtitles_provider,
                    file_id=file_id,
                    title=str(title) if title is not None else None,
                    language=language,
                )
        return JSONResponse(movie, status_code=201)

    @app.get("/api/movies/{movie_id}")
    def api_movie(movie_id: int, request: Request):
        with db_conn(st(request)) as conn:
            return get_movie(conn, movie_id)

    @app.patch("/api/movies/{movie_id}")
    async def api_patch_movie(movie_id: int, request: Request):
        body = await request.json()
        watched = body.get("watched")
        with db_conn(st(request)) as conn:
            with transaction(conn):
                movie = update_movie(
                    conn, movie_id,
                    title=body.get("title") if "title" in body else None,
                    watched=int(watched) if watched is not None else None,
                )
        return movie

    @app.delete("/api/movies/{movie_id}")
    def api_delete_movie(movie_id: int, request: Request):
        with db_conn(st(request)) as conn:
            with transaction(conn):
                delete_movie(conn, movie_id)
        return Response(status_code=204)

    @app.get("/api/movies/{movie_id}/prewatch")
    def api_prewatch(
        movie_id: int,
        request: Request,
        offset: int = 0,
        limit: int = 25,
        zipf: float | None = None,
    ):
        """Без `zipf` — прежний режим (совместимость); с `zipf` — лексический фильтр + воронка."""
        state = st(request)
        with db_conn(state) as conn:
            if zipf is None:
                return prewatch_page(conn, movie_id, state.nlp, offset=offset, limit=limit)
            try:
                return prewatch_filtered_page(
                    conn, movie_id, state.nlp, offset=offset, limit=limit, zipf_cutoff=zipf
                )
            except ValueError as exc:
                raise ApiError(422, "invalid_zipf", str(exc)) from exc

    @app.get("/api/movies/{movie_id}/lexicon")
    def api_lexicon(movie_id: int, request: Request, zipf: float | None = None):
        """Сводка воронки и текущие настройки порога (для UI «До просмотра»)."""
        state = st(request)
        with db_conn(state) as conn:
            lang_row = conn.execute("SELECT language FROM movies WHERE id = ?", (movie_id,)).fetchone()
            if lang_row is None:
                raise ApiError(404, "movie_not_found", "Фильм не найден")
            lang = lang_row["language"]
            if zipf is not None:
                cutoff = clamp_cutoff(zipf, lang)
            else:
                cutoff = get_zipf_cutoff(conn, lang)
            res = prewatch_filtered_page(conn, movie_id, state.nlp, offset=0, limit=25, zipf_cutoff=cutoff)
            return {
                "language": lang,
                "zipf_cutoff": cutoff,
                "zipf_min": ZIPF_MIN,
                "zipf_max": ZIPF_MAX,
                "zipf_step": ZIPF_STEP,
                "presets": ZIPF_PRESETS,
                "preset": preset_for(cutoff, lang),
                "default_zipf_cutoff": {"en": 4.3, "es": 4.6}.get(lang, 4.3),
                "funnel": res["funnel"],
                "total": res["total"],
                "prefs": lexicon_prefs(conn),
                "items": res["items"][:10],
            }

    @app.put("/api/lexicon/prefs/{language}")
    async def api_set_lexicon_prefs(language: str, request: Request):
        """Сохраняет порог Zipf языка в `user_lexicon_prefs`."""
        state = st(request)
        if language not in ("en", "es"):
            raise ApiError(422, "invalid_language", "language должен быть en или es")
        body = await request.json()
        raw = body.get("zipf_cutoff", body.get("zipf"))
        if raw is None:
            raise ApiError(422, "missing_zipf_cutoff", "Нужен zipf_cutoff")
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_zipf", "zipf_cutoff должен быть числом")
        with db_conn(state) as conn:
            with transaction(conn):
                stored = set_zipf_cutoff(conn, language, value)
            prefs = lexicon_prefs(conn)
        return {
            "language": language,
            "zipf_cutoff": stored,
            "preset": preset_for(stored, language),
            "prefs": prefs,
        }

    @app.post("/api/movies/{movie_id}/known-all")
    async def api_prewatch_known_all(movie_id: int, request: Request):
        """«Знаю всё показанное»: массив лемм (или пустое тело — первая страница фильтра)."""
        state = st(request)
        try:
            body = await request.json()
        except Exception:
            body = None
        entries = None
        if isinstance(body, dict):
            entries = body.get("lemmas", body.get("entries"))
        elif isinstance(body, list):
            entries = body
        with db_conn(state) as conn:
            with transaction(conn):
                res = prewatch_known_all(conn, movie_id, state.nlp, entries=entries)
        return res

    @app.post("/api/movies/{movie_id}/words/{lemma:path}/known")
    def api_word_known(movie_id: int, lemma: str, request: Request):
        state = st(request)
        with db_conn(state) as conn:
            movie = get_movie(conn, movie_id)
            key = phrase_norm(lemma)
            try:
                # Резолвим word_key леммы, если передана поверхностная форма (§1.3).
                key = prewatch_word_for_learn(conn, movie_id, lemma, state.nlp).lemma
            except ApiError:
                pass
            with transaction(conn):
                res = upsert_known(conn, movie["language"], key, "known")
        return res

    @app.post("/api/movies/{movie_id}/words/{lemma:path}/learn")
    async def api_word_learn(movie_id: int, lemma: str, request: Request):
        state = st(request)
        with db_conn(state) as conn:
            movie = get_movie(conn, movie_id)
            word = prewatch_word_for_learn(conn, movie_id, lemma, state.nlp)
            norm = phrase_norm(word.surface_top)
            cached = lookup_cache(conn, state.settings, movie["language"], norm)
            existing = find_word_card(conn, movie["language"], word.lemma)
            if existing is not None:
                # Карточка уже есть — DeepL не вызываем (квоту не тратим).
                outcome = TranslateOutcome("error", None, "already_exists", state.deepl.quota_snapshot())
            elif cached:
                outcome = TranslateOutcome("ok", cached, None, state.deepl.quota_snapshot())
            else:
                outcome = await state.deepl.translate(
                    word.surface_top, movie["language"], state.settings.target_lang, word.first_line_text
                )
            with transaction(conn):
                raw, created = create_word_card_from_prewatch(
                    conn, state.settings, state.nlp, movie_id=movie_id, word=word, outcome=outcome
                )
            row = _fetch_card_row(conn, raw["id"])
            card = card_json(conn, row)
            _auto_audio(state, conn, card)
            card = card_json(conn, _fetch_card_row(conn, raw["id"]))
        return {"card": card, "created": created, "context_hidden": card["context_hidden"]}

    @app.get("/api/movies/{movie_id}/script")
    def api_script(movie_id: int, request: Request, after_seq: int = 0, limit: int = 200):
        with db_conn(st(request)) as conn:
            return get_script_lines(conn, movie_id, after_seq=after_seq, limit=limit)

    # ---------------------------------------------------------- translate
    @app.post("/api/translate")
    async def api_translate(request: Request):
        state = st(request)
        body = await request.json()
        source_lang = body.get("source_lang", "en")
        text = body.get("text", "")
        context = body.get("context")
        if source_lang not in ("en", "es"):
            raise ApiError(422, "invalid_language", "source_lang должен быть en или es")
        norm = phrase_norm(text)
        if not norm:
            raise ApiError(422, "empty_text", "Пустой text")
        with db_conn(state) as conn:
            cached = lookup_cache(conn, state.settings, source_lang, norm)
            if cached:
                return {"status": "ok", "translation": cached, "error_code": None, "quota": state.deepl.quota_snapshot(), "cached": True}
        outcome = await state.deepl.translate(text, source_lang, state.settings.target_lang, context)
        payload = {"status": outcome.status, "error_code": outcome.error_code, "quota": outcome.quota, "cached": False}
        if outcome.status == "ok":
            payload["translation"] = outcome.translation
            with db_conn(state) as conn:
                with transaction(conn):
                    conn.execute(
                        "INSERT INTO translation_cache (source_lang, target_lang, phrase_norm, translation, provider, created_at) "
                        "VALUES (?, ?, ?, ?, 'deepl', strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) "
                        "ON CONFLICT(source_lang, target_lang, phrase_norm) DO UPDATE SET translation = excluded.translation",
                        (source_lang, state.settings.target_lang, norm, outcome.translation),
                    )
        return payload

    # -------------------------------------------------------------- audio
    @app.get("/api/audio/{filename:path}")
    def api_audio(filename: str, request: Request):
        state = st(request)
        if not safe_filename(filename):
            raise ApiError(400, "invalid_audio_filename", "Недопустимое имя файла")
        path = state.tts.path_for(filename)
        if not path.is_file():
            raise ApiError(404, "audio_not_found", "Аудио не найдено")
        return FileResponse(
            str(path),
            media_type="audio/mpeg",
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    @app.post("/api/cards/{card_id}/audio")
    async def api_card_audio(card_id: int, request: Request, body: dict | None = None):
        state = st(request)
        body = body or {}
        kind = body.get("kind", "phrase")
        with db_conn(state) as conn:
            res = _start_audio(state, conn, card_id, kind, manual=True)
        if res["state"] == "ready":
            return JSONResponse(
                {"kind": kind, "audio_url": res["audio_url"], "pending": 0, "attempts": res["attempts"]},
                status_code=200,
            )
        return JSONResponse(
            {"kind": kind, "audio_url": None, "pending": 1, "attempts": res["attempts"]},
            status_code=202,
        )

    def _resolve_word_audio_text(conn, state: AppState, movie_id: int, lemma: str, body) -> tuple[dict, str]:
        """Возвращает (movie, текст для озвучки): из тела `{text}` или `surface_top` слова."""
        movie = get_movie(conn, movie_id)
        text = ""
        if isinstance(body, dict) and "text" in body:
            text = str(body.get("text") or "").strip()
            if not text:
                raise ApiError(422, "empty_text", "Нужен текст слова")
        if not text:
            try:
                text = prewatch_word_for_learn(conn, movie_id, lemma, state.nlp).surface_top
            except ApiError:
                text = lemma
        return movie, text

    @app.post("/api/movies/{movie_id}/words/{lemma:path}/audio")
    async def api_word_audio(movie_id: int, lemma: str, request: Request, body: dict | None = None):
        """Озвучка слова в «До просмотра» (иконка 🔊 рядом с словом).

        Тело необязательно: `{text: "surface"}` (клиент передаёт `surface_top`,
        чтобы не пересчитывать анализ фильма) или пустое — тогда берётся
        `surface_top` слова из фильма. Ответ: `200 {state:'ready', audio_url}`,
        `202 {state:'pending', pending:1}` или `503 {error:'tts_unavailable'}`.
        """
        state = st(request)
        with db_conn(state) as conn:
            movie, text = _resolve_word_audio_text(conn, state, movie_id, lemma, body)
            res, status_code = _start_word_audio(state, movie["language"], text)
        if status_code == 503:
            return JSONResponse(_word_audio_error(res), status_code=503)
        return JSONResponse(res, status_code=status_code)

    @app.get("/api/movies/{movie_id}/words/{lemma:path}/audio")
    async def api_word_audio_status(movie_id: int, lemma: str, request: Request, text: str | None = None):
        """Статус озвучки слова (для опроса готовности без запуска синтеза)."""
        state = st(request)
        body = {"text": text} if text else None
        with db_conn(state) as conn:
            movie, resolved = _resolve_word_audio_text(conn, state, movie_id, lemma, body)
            res, status_code = _word_audio_status(state, movie["language"], resolved)
        if status_code == 503:
            return JSONResponse(_word_audio_error(res), status_code=503)
        return JSONResponse(res, status_code=status_code)

    # -------------------------------------------------------------- cards
    @app.get("/api/cards")
    def api_cards(
        request: Request,
        language: str | None = None,
        state: str | None = None,
        translation_status: str | None = None,
        audio_pending: int | None = None,
        q: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ):
        state_obj = st(request)
        with db_conn(state_obj) as conn:
            res = list_cards(
                conn, language=language, state=state, translation_status=translation_status,
                audio_pending=audio_pending, q=q, offset=offset, limit=limit,
            )
            items = [card_json(conn, r) for r in res["items"]]
        return {"items": items, "total": res["total"], "offset": res["offset"], "limit": res["limit"]}

    @app.post("/api/cards")
    async def api_create_card(request: Request):
        state = st(request)
        body = await request.json()
        language = body.get("language")
        text = body.get("text", "")
        movie_id = body.get("movie_id")
        context_line_id = body.get("context_line_id")
        if language not in ("en", "es"):
            raise ApiError(422, "invalid_language", "language должен быть en или es")
        with db_conn(state) as conn:
            card_id, raw, created, context_filled = await build_card_with_translation(
                conn, state.settings, state.nlp, state.deepl,
                language=language, text=text, movie_id=movie_id, context_line_id=context_line_id,
            )
            card = card_json(conn, _fetch_card_row(conn, card_id))
        return JSONResponse(
            {"card": card, "created": created, "context_filled": context_filled},
            status_code=201 if created else 200,
        )

    @app.get("/api/cards/{card_id}")
    def api_card(card_id: int, request: Request):
        state = st(request)
        with db_conn(state) as conn:
            return card_json(conn, _fetch_card_row(conn, card_id), reveal_context=True)

    @app.patch("/api/cards/{card_id}")
    async def api_patch_card(card_id: int, request: Request):
        state = st(request)
        body = await request.json()
        with db_conn(state) as conn:
            if body.get("retire"):
                with transaction(conn):
                    retire_card(conn, card_id)
                return {"deleted": True}
            if "translation" in body and body["translation"] is not None:
                with transaction(conn):
                    raw = update_card_translation(conn, card_id, str(body["translation"]))
                return {"card": card_json(conn, _fetch_card_row(conn, raw["id"]))}
        raise ApiError(422, "nothing_to_update", "Нужно передать translation или retire=true")

    @app.post("/api/cards/{card_id}/translate")
    async def api_card_translate(card_id: int, request: Request):
        state = st(request)
        with db_conn(state) as conn:
            row = _fetch_card_row(conn, card_id)
            # Явное действие пользователя — повторная попытка после 403/456.
            state.deepl.reset_failure_flags()
            norm = phrase_norm(row["phrase"])
            cached = lookup_cache(conn, state.settings, row["language"], norm)
            if cached:
                outcome = TranslateOutcome("ok", cached, None, state.deepl.quota_snapshot())
            else:
                outcome = await state.deepl.translate(
                    row["phrase"], row["language"], state.settings.target_lang, row["context_line"]
                )
            with transaction(conn):
                apply_translation_outcome(conn, state.settings, card_id, outcome)
            return {"card": card_json(conn, _fetch_card_row(conn, card_id))}

    @app.post("/api/cards/{card_id}/reset")
    def api_reset(card_id: int, request: Request):
        state = st(request)
        with db_conn(state) as conn:
            with transaction(conn):
                reset_card(conn, card_id)
            return {"card": card_json(conn, _fetch_card_row(conn, card_id))}

    @app.delete("/api/cards/{card_id}")
    def api_delete_card(card_id: int, request: Request):
        state = st(request)
        with db_conn(state) as conn:
            with transaction(conn):
                delete_card(conn, card_id)
        return Response(status_code=204)

    # -------------------------------------------------------- known words
    @app.get("/api/known-words")
    def api_known_list(request: Request, language: str | None = None, status: str | None = None, q: str | None = None):
        with db_conn(st(request)) as conn:
            return list_known(conn, language=language, status=status, q=q)

    @app.patch("/api/known-words/{language}/{lemma:path}")
    async def api_known_patch(language: str, lemma: str, request: Request):
        body = await request.json()
        with db_conn(st(request)) as conn:
            with transaction(conn):
                return set_known_status(conn, language, lemma, body.get("status", ""))

    @app.delete("/api/known-words/{language}/{lemma:path}")
    def api_known_delete(language: str, lemma: str, request: Request):
        with db_conn(st(request)) as conn:
            with transaction(conn):
                delete_known(conn, language, lemma)
        return Response(status_code=204)

    # ------------------------------------------------------------- review
    @app.get("/api/review/next")
    def api_review_next(request: Request, language: str = "en", early: int = 0):
        state = st(request)
        with db_conn(state) as conn:
            res = review_next(conn, state.settings, language, state.now(), early=bool(early))
            if res["status"] == "card":
                card = card_json(conn, res["card_row"])
                # Автогенерация озвучки только для реально выданной карточки.
                if state.settings.tts_enabled:
                    _auto_audio(state, conn, card)
                    card = card_json(conn, _fetch_card_row(conn, card["id"]))
                return {
                    "status": "card",
                    "card": {
                        "id": card["id"],
                        "language": card["language"],
                        "card_type": card["card_type"],
                        "phrase": card["phrase"],
                        "translation": card["translation"],
                        "translation_status": card["translation_status"],
                        "translation_error": card["translation_error"],
                        "context_line_id": card["context_line_id"],
                        "context_line": card["context_line"],
                        "context_hidden": card["context_hidden"],
                        "state": card["state"],
                        "revision": card["revision"],
                        "audio": card["audio"],
                    },
                    "limits": res["limits"],
                    "early": res.get("early", False),
                }
            if res["status"] == "waiting":
                payload = {
                    "status": "waiting",
                    "next_in_minutes": res["next_in_minutes"],
                    "early_available": res.get("early_available", False),
                    "limits": res["limits"],
                }
                if "card_id" in res:
                    payload["card_id"] = res["card_id"]
                return payload
            return {"status": "done", "new_limit_reached": res.get("new_limit_reached", False), "limits": res["limits"]}

    @app.post("/api/review/{card_id}/rate")
    async def api_rate(card_id: int, request: Request):
        state = st(request)
        body = await request.json()
        try:
            rating = int(body.get("rating"))
            expected_revision = int(body.get("expected_revision"))
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_body", "Нужны rating и expected_revision")
        state_before = body.get("state_before")
        if not state_before:
            raise ApiError(422, "invalid_body", "Нужен state_before")
        now = state.now()
        with db_conn(state) as conn:
            try:
                with transaction(conn):
                    res = rate_card(
                        conn, state.settings, card_id=card_id, rating=rating,
                        state_before=state_before, expected_revision=expected_revision, now=now,
                    )
            except ApiError as exc:
                if exc.status_code == 409:
                    row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
                    payload = {"error_code": exc.error_code, "detail": exc.detail}
                    if row is not None:
                        payload["current_card"] = card_json(conn, _fetch_card_row(conn, card_id))
                    return JSONResponse(payload, status_code=409)
                raise
            row = res["row"]
            card = card_json(conn, row)
            nxt = review_next(conn, state.settings, res["language"], now, early=False)
            nxt_public = {"status": nxt["status"]}
            if nxt["status"] == "done":
                nxt_public["new_limit_reached"] = nxt.get("new_limit_reached", False)
            if nxt["status"] == "waiting":
                nxt_public["next_in_minutes"] = nxt["next_in_minutes"]
            return {
                "card": card,
                "next_review_at": res["next_review_at"],
                "limits": res["limits"],
                "next": nxt_public,
            }

    # -------------------------------------------------------------- pages
    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/movies")

    def page(name: str, title: str, request: Request, **ctx):
        state = st(request)
        return HTMLResponse(pages.render(name, title=title, state=state, **ctx))

    @app.get("/movies", response_class=HTMLResponse)
    def movies_page(request: Request):
        return page("movies", "Фильмы", request)

    @app.get("/movies/search")
    def movies_search(request: Request, q: str = "", lang: str = "en"):
        """HTMX-фрагмент (HX-Request) или JSON со списком кандидатов из TMDB+OpenSubtitles."""
        state = st(request)
        q = (q or "").strip()
        if lang not in ("en", "es"):
            lang = "en"
        is_hx = request.headers.get("HX-Request") == "true"
        error: str | None = None
        missing: str | None = None
        items: list[dict] = []
        if q:
            try:
                items = search_movies(state.subtitles_provider, q, lang)
            except ApiError as exc:
                if not is_hx:
                    payload: dict = {"error_code": exc.error_code, "detail": exc.detail}
                    if exc.error_code == "provider_not_configured":
                        payload["missing"] = exc.detail
                    return JSONResponse(payload, status_code=exc.status_code)
                error = exc.error_code
                if exc.error_code == "provider_not_configured":
                    missing = exc.detail
        elif is_hx:
            return HTMLResponse('<div class="list-empty">Введите название фильма или сериала</div>')
        if is_hx:
            return HTMLResponse(pages.render_search_results(items, q=q, lang=lang, error=error, missing=missing))
        return {"query": q, "language": lang, "items": items, "total": len(items)}

    @app.post("/movies/import-remote")
    async def movies_import_remote(
        request: Request,
        file_id: str | None = Form(None),
        title: str | None = Form(None),
        language: str | None = Form(None),
    ):
        """HTMX-фрагмент (HX-Request) или JSON: скачивает `file_id` и сохраняет фильм."""
        state = st(request)
        is_hx = request.headers.get("HX-Request") == "true"
        content_type = (request.headers.get("content-type") or "").lower()
        if file_id is None and "json" in content_type:
            try:
                body = await request.json()
            except Exception:
                body = None
            if isinstance(body, dict):
                file_id = body.get("file_id")
                title = body.get("title")
                language = body.get("language")
        try:
            file_id_int = int(str(file_id)) if file_id is not None else 0
        except (TypeError, ValueError):
            file_id_int = 0
        if file_id_int <= 0:
            err = ApiError(422, "invalid_file_id", "file_id должен быть целым числом")
            if is_hx:
                return HTMLResponse(pages.render_import_remote_result(error=err.detail))
            return JSONResponse({"error_code": err.error_code, "detail": err.detail}, status_code=err.status_code)
        if language not in ("en", "es"):
            err = ApiError(422, "invalid_language", "language должен быть en или es")
            if is_hx:
                return HTMLResponse(pages.render_import_remote_result(error=err.detail))
            return JSONResponse({"error_code": err.error_code, "detail": err.detail}, status_code=err.status_code)
        try:
            with db_conn(state) as conn:
                with transaction(conn):
                    movie = import_remote(
                        conn,
                        state.settings,
                        state.subtitles_provider,
                        file_id=file_id_int,
                        title=str(title) if title is not None else None,
                        language=language,
                    )
        except ApiError as exc:
            if is_hx:
                # htmx 2 не делает swap при 4xx/5xx — отдаём фрагмент с 200.
                return HTMLResponse(pages.render_import_remote_result(error=exc.error_code, detail=exc.detail))
            return JSONResponse({"error_code": exc.error_code, "detail": exc.detail}, status_code=exc.status_code)
        if is_hx:
            return HTMLResponse(pages.render_import_remote_result(movie))
        return JSONResponse(movie, status_code=201)

    @app.get("/movies/{movie_id}", response_class=HTMLResponse)
    def movie_page(movie_id: int, request: Request):
        return page("prewatch", "До просмотра", request, movie_id=movie_id)

    @app.get("/movies/{movie_id}/script", response_class=HTMLResponse)
    def script_page(movie_id: int, request: Request):
        return page("reader", "Читалка", request, movie_id=movie_id)

    @app.get("/cards", response_class=HTMLResponse)
    def cards_page(request: Request):
        return page("cards", "Карточки", request)

    @app.get("/review", response_class=HTMLResponse)
    def review_page(request: Request):
        return page("review", "Повторение", request)

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest():
        return JSONResponse(
            {
                "name": "WatchAndLearn",
                "short_name": "W&L",
                "start_url": "/movies",
                "display": "standalone",
                "background_color": "#101418",
                "theme_color": "#101418",
                "icons": [
                    {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                    {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                    {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
                ],
            },
            media_type="application/manifest+json",
        )

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():
        # Браузер должен проверять обновление SW при каждой загрузке, а не держать копию в HTTP-кеше.
        return FileResponse(
            str(STATIC_DIR / "sw.js"),
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )

    class _NoCacheStaticFiles(StaticFiles):
        """Статика без жёсткого HTTP-кеша: браузер ревалидирует по ETag/Last-Modified."""

        def file_response(self, *args, **kwargs):
            response = super().file_response(*args, **kwargs)
            response.headers["Cache-Control"] = "no-cache"
            return response

    app.mount("/static", _NoCacheStaticFiles(directory=str(STATIC_DIR)), name="static")
    return app


app = create_app()
