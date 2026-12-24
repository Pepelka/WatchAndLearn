"""Интеграционные тесты перевода на уровне API: /api/cards, /api/cards/{id}/translate, /api/translate (§1.5, §5 п.6)."""
from __future__ import annotations

import json
import sqlite3

import httpx
import pytest

from conftest import import_simple


class DeepLRecorder:
    """Mock-транспорт httpx: отвечает на /v2/translate и /v2/usage по сценарию."""

    def __init__(self) -> None:
        self.translate_responses: list = []
        self.usage_responses: list = []
        self.translate_calls: list[dict] = []
        self.usage_calls: int = 0

    def translate(self, *items):
        self.translate_responses.extend(items)
        return self

    def usage(self, *items):
        self.usage_responses.extend(items)
        return self

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/usage":
            self.usage_calls += 1
            item = self.usage_responses.pop(0) if self.usage_responses else {"character_count": 0, "character_limit": 500000}
            if not isinstance(item, httpx.Response):
                item = httpx.Response(200, json=item)
            return item
        if request.url.path == "/v2/translate":
            if request.headers.get("authorization") != "DeepL-Auth-Key test-key:fx":
                return httpx.Response(403)
            self.translate_calls.append(json.loads(request.content.decode("utf-8")))
            item = self.translate_responses.pop(0) if self.translate_responses else httpx.Response(500)
            if isinstance(item, httpx.Response):
                return item
            return httpx.Response(200, json=item)
        return httpx.Response(404)

    def transport(self) -> httpx.MockTransport:
        async def ahandler(request: httpx.Request) -> httpx.Response:
            return self.handler(request)

        return httpx.MockTransport(ahandler)


def ok(text):
    return {"translations": [{"text": text}]}


@pytest.fixture
def translation_env(make_env):
    rec = DeepLRecorder().usage({"character_count": 10, "character_limit": 500000})
    tr = rec.transport()
    env = make_env(deepl_api_key="test-key:fx", deepl_transport=tr, clock=None)
    env.rec = rec
    env.tr = tr
    yield env
    env.close()


def source_counts(env):
    conn = sqlite3.connect(env.settings.db_path)
    try:
        return {
            "cards": conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0],
            "cache": conn.execute("SELECT COUNT(*) FROM translation_cache").fetchone()[0],
        }
    finally:
        conn.close()


def log_count(env):
    conn = sqlite3.connect(env.settings.db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM review_logs").fetchone()[0]
    finally:
        conn.close()


# ------------------------------------------------------------------ создание карточки с переводом
def test_create_card_success_writes_cache_and_ok(translation_env):
    env = translation_env
    c = env.client
    m = import_simple(c)
    line_id = c.get(f"/api/movies/{m['id']}/script").json()["items"][2]["id"]
    env.rec.translate(ok("бег"))
    r = c.post("/api/cards", json={"language": "en", "text": "running", "movie_id": m["id"], "context_line_id": line_id})
    assert r.status_code == 201, r.text
    card = r.json()["card"]
    assert card["translation"] == "бег" and card["translation_status"] == "ok"
    assert card["translation_error"] is None
    # В DeepL ушёл phrase + context реплики
    call = env.rec.translate_calls[-1]
    assert call["text"] == ["running"]
    assert call["context"] == "I am running fast."
    assert call["source_lang"] == "EN" and call["target_lang"] == "RU"
    assert source_counts(env) == {"cards": 1, "cache": 1}
    # Повторный запрос той же карточки — без нового вызова DeepL (дубль)
    r2 = c.post("/api/cards", json={"language": "en", "text": "runs", "movie_id": m["id"], "context_line_id": line_id})
    assert r2.status_code == 200 and r2.json()["created"] is False
    assert len(env.rec.translate_calls) == 1
    # Перевод по phrase_norm из кеша — DeepL не вызывается и кеш не растёт
    calls_before = len(env.rec.translate_calls)
    cache_before = source_counts(env)["cache"]
    r3 = c.post("/api/translate", json={"source_lang": "en", "text": "Running!"})
    assert r3.status_code == 200
    assert r3.json()["translation"] == "бег" and r3.json()["cached"] is True
    assert len(env.rec.translate_calls) == calls_before
    assert source_counts(env)["cache"] == cache_before


def test_create_card_403_456_429_errors_not_cached(translation_env):
    env = translation_env
    c = env.client
    # 403 → error / invalid_api_key, без ретрая
    env.rec.translate(httpx.Response(403))
    r = c.post("/api/cards", json={"language": "en", "text": "jumping"})
    card = r.json()["card"]
    assert card["translation"] is None and card["translation_status"] == "error"
    assert card["translation_error"] == "invalid_api_key"
    assert len(env.rec.translate_calls) == 1
    # Флаг «неверный ключ» липкий: следующая карточка не ходит в сеть
    r = c.post("/api/cards", json={"language": "en", "text": "swimming"})
    assert r.json()["card"]["translation_status"] == "error"
    assert len(env.rec.translate_calls) == 1
    assert source_counts(env)["cache"] == 0
    # Явный /api/cards/{id}/translate сбрасывает флаг и повторяет запрос
    env.rec.translate(ok("плавание"))
    cid = r.json()["card"]["id"]
    r = c.post(f"/api/cards/{cid}/translate")
    assert r.status_code == 200
    assert r.json()["card"]["translation"] == "плавание" and r.json()["card"]["translation_status"] == "ok"
    assert source_counts(env)["cache"] == 1


def test_create_card_456_invalidates_usage_cache_immediately(translation_env):
    env = translation_env
    c = env.client
    stats = c.get("/api/stats").json()
    assert stats["deepl_quota"]["character_count"] == 10
    assert env.rec.usage_calls == 1
    # 456 → error / quota_exhausted, usage-кеш инвалидируется
    env.rec.translate(httpx.Response(456))
    r = c.post("/api/cards", json={"language": "en", "text": "jumping"})
    card = r.json()["card"]
    assert (card["translation_status"], card["translation_error"]) == ("error", "quota_exhausted")
    assert len(env.rec.translate_calls) == 1  # без ретраев
    env.rec.usage({"character_count": 500000, "character_limit": 500000})
    stats = c.get("/api/stats").json()
    assert env.rec.usage_calls == 2  # кеш реально инвалидирован
    assert stats["deepl_quota"]["remaining"] == 0
    # Автоперевод не ходит в сеть пока квота исчерпана
    r = c.post("/api/cards", json={"language": "en", "text": "swimming"})
    assert r.json()["card"]["translation_error"] == "quota_exhausted"
    assert len(env.rec.translate_calls) == 1
    assert source_counts(env)["cache"] == 0


def test_create_card_429_and_5xx_after_retries_is_pending_then_retranslate(translation_env, monkeypatch):
    import app.translate as mod

    async def no_sleep(_):
        return None

    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    env = translation_env
    c = env.client
    env.rec.translate(httpx.Response(429), httpx.Response(429), httpx.Response(429))
    r = c.post("/api/cards", json={"language": "en", "text": "jumping"})
    card = r.json()["card"]
    assert (card["translation_status"], card["translation_error"]) == ("pending", "http_429")
    assert len(env.rec.translate_calls) == 3  # 1 + 2 ретрая
    assert source_counts(env)["cache"] == 0
    # Доперевод: 5xx, затем успех
    env.rec.translate(httpx.Response(503), httpx.Response(503), ok("прыжки"))
    r = c.post(f"/api/cards/{card['id']}/translate")
    assert r.status_code == 200
    c2 = r.json()["card"]
    assert c2["translation"] == "прыжки" and c2["translation_status"] == "ok" and c2["translation_error"] is None
    assert source_counts(env)["cache"] == 1
    # phrase_norm карточки уже в кеше → следующий /translate берёт из кеша без DeepL
    calls = len(env.rec.translate_calls)
    r = c.post(f"/api/cards/{card['id']}/translate")
    assert r.json()["card"]["translation"] == "прыжки"
    assert len(env.rec.translate_calls) == calls


def test_translate_endpoint_and_cache(translation_env):
    env = translation_env
    c = env.client
    # /api/stats прогревает кеш /v2/usage → quota попадает в ответ /api/translate
    assert c.get("/api/stats").json()["deepl_quota"]["character_limit"] == 500000
    env.rec.translate(ok("привет"))
    r = c.post("/api/translate", json={"source_lang": "en", "text": "Hello!", "context": "Hello there."})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["translation"] == "привет" and body["error_code"] is None
    assert body["quota"]["character_limit"] == 500000
    assert source_counts(env)["cache"] == 1
    # Повтор — из кеша, без DeepL
    env.rec.translate(httpx.Response(500))
    r2 = c.post("/api/translate", json={"source_lang": "en", "text": "  hello "})
    assert r2.status_code == 200 and r2.json()["translation"] == "привет" and r2.json()["cached"] is True
    assert len(env.rec.translate_calls) == 1
    # Ошибка не пишется в кеш
    env.rec.translate(httpx.Response(400))
    r3 = c.post("/api/translate", json={"source_lang": "en", "text": "Unknown phrase"})
    assert r3.status_code == 200
    assert r3.json()["status"] == "error" and r3.json()["error_code"] == "http_400"
    assert source_counts(env)["cache"] == 1
    # Другой язык — свой ключ кеша
    env.rec.translate(ok("собака"))
    r4 = c.post("/api/translate", json={"source_lang": "es", "text": "perro"})
    assert r4.json()["translation"] == "собака"
    assert source_counts(env)["cache"] == 2
    # валидации
    assert c.post("/api/translate", json={"source_lang": "en", "text": "   "}).status_code == 422
    assert c.post("/api/translate", json={"source_lang": "fr", "text": "bonjour"}).status_code == 422


def test_manual_translation_edit_does_not_touch_cache(translation_env):
    env = translation_env
    c = env.client
    env.rec.translate(ok("бег"))
    card = c.post("/api/cards", json={"language": "en", "text": "running"}).json()["card"]
    assert source_counts(env)["cache"] == 1
    r = c.patch(f"/api/cards/{card['id']}", json={"translation": "бег (ручной)"})
    assert r.status_code == 200 and r.json()["card"]["translation"] == "бег (ручной)"
    conn = sqlite3.connect(env.settings.db_path)
    cached = conn.execute("SELECT translation FROM translation_cache").fetchone()[0]
    conn.close()
    assert cached == "бег"  # кеш не изменён
    # /api/translate по-прежнему отдаёт кешированное значение, а не ручную правку
    r = c.post("/api/translate", json={"source_lang": "en", "text": "running"})
    assert r.json()["translation"] == "бег" and r.json()["cached"] is True


def test_card_translate_recovers_after_456_via_explicit_button(translation_env):
    env = translation_env
    c = env.client
    env.rec.translate(httpx.Response(456))
    card = c.post("/api/cards", json={"language": "en", "text": "jumping"}).json()["card"]
    assert card["translation_error"] == "quota_exhausted"
    # Квота пополнилась; кнопка «Перевести» сбрасывает липкий флаг
    env.rec.translate(ok("прыжки"))
    r = c.post(f"/api/cards/{card['id']}/translate")
    c2 = r.json()["card"]
    assert c2["translation"] == "прыжки" and c2["translation_status"] == "ok" and c2["revision"] == card["revision"] + 1


def test_prewatch_learn_with_deepl(translation_env):
    env = translation_env
    c = env.client
    m = import_simple(c)
    env.rec.translate(ok("бег"))
    r = c.post(f"/api/movies/{m['id']}/words/run/learn")
    assert r.status_code == 200, r.text
    card = r.json()["card"]
    assert card["translation"] == "бег" and card["translation_status"] == "ok"
    assert env.rec.translate_calls[-1]["context"] == "I am running fast."
    # Повторный learn не вызывает DeepL
    calls = len(env.rec.translate_calls)
    r2 = c.post(f"/api/movies/{m['id']}/words/run/learn")
    assert r2.json()["created"] is False
    assert len(env.rec.translate_calls) == calls


def test_single_word_and_phrase_creation_validation(translation_env):
    env = translation_env
    c = env.client
    assert c.post("/api/cards", json={"language": "en", "text": "   "}).status_code == 422
    assert c.post("/api/cards", json={"language": "en", "text": "x" * 501}).status_code == 422
    assert c.post("/api/cards", json={"language": "de", "text": "hallo"}).status_code == 422
    assert c.post("/api/cards", json={"language": "en", "text": "hello", "context_line_id": 99999}).status_code == 422
    assert c.post("/api/cards", json={"language": "en", "text": "hello", "movie_id": 99999}).status_code == 422
    assert c.post("/api/cards/99999/translate").status_code == 404
