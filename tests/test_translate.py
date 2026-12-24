"""Тесты DeepL-клиента и статусов перевода (§5, п.6).

Патчим httpx.AsyncClient внутри app.translate, чтобы не ходить в сеть.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest

from app.config import Settings
from app.translate import DeepLClient


def make_client(key="test-key:fx"):
    return Settings(
        deepl_api_key=key,
        db_path=":memory:",
        audio_dir=".",
    )


class FakeAsyncClient:
    """Подменяет httpx.AsyncClient: отвечает по сценарию из списка ответов/исключений."""

    def __init__(self, handler):
        self.handler = handler
        self.calls: list[tuple[str, str]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, headers=None):
        self.calls.append(("GET", url))
        return self.handler("GET", url, None)

    async def post(self, url, json=None, headers=None):
        self.calls.append(("POST", url))
        return self.handler("POST", url, json)


class Recorder:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, method, url, json):
        self.calls.append((method, url))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(method, url, json)
        return item


def install(monkeypatch, recorder):
    import app.translate as mod

    def factory(*args, **kwargs):
        return FakeAsyncClient(recorder)

    monkeypatch.setattr(mod.httpx, "AsyncClient", factory)


def resp(status, json_body=None):
    return httpx.Response(status_code=status, json=json_body if json_body is not None else {})


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# ------------------------------------------------------------------ успех
def test_success_ok(monkeypatch):
    rec = Recorder([resp(200, {"translations": [{"text": "бег"}]})])
    install(monkeypatch, rec)
    client = DeepLClient(make_client())
    out = run(client.translate("running", "en", "ru", "I am running fast."))
    assert out.status == "ok" and out.translation == "бег"
    assert rec.calls == [("POST", "/v2/translate")]


# ------------------------------------------------------------------ нет ключа
def test_no_key_returns_error_without_requests(monkeypatch):
    rec = Recorder([])
    install(monkeypatch, rec)
    client = DeepLClient(make_client(key=""))
    out = run(client.translate("hi", "en", "ru"))
    assert out.status == "error" and out.error_code == "no_api_key"
    assert rec.calls == []


# ------------------------------------------------------------------ 403
def test_403_no_retry_and_sticky(monkeypatch):
    rec = Recorder([resp(403), resp(200, {"translations": [{"text": "x"}]})])
    install(monkeypatch, rec)
    client = DeepLClient(make_client())
    out = run(client.translate("hi", "en", "ru"))
    assert out.status == "error" and out.error_code == "invalid_api_key"
    assert len(rec.calls) == 1  # без ретраев
    out2 = run(client.translate("hi2", "en", "ru"))
    assert out2.status == "error" and len(rec.calls) == 1  # до исправления ключа автозапрос не идёт
    # reset_failure_flags разрешает новую попытку
    client.reset_failure_flags()
    out3 = run(client.translate("hi3", "en", "ru"))
    assert out3.status == "ok"


# ------------------------------------------------------------------ 456
def test_456_no_retry_invalidates_usage_and_sticky(monkeypatch):
    rec = Recorder([
        resp(200, {"character_count": 100, "character_limit": 500000}),  # usage
        resp(456),                                                        # translate → квота
    ])
    install(monkeypatch, rec)
    client = DeepLClient(make_client())
    usage = run(client.get_usage())
    assert usage.character_count == 100
    assert client.quota_snapshot()["remaining"] == 499900
    # кеш usage свежий — повторный вызов не должен ходить в сеть
    run(client.get_usage())
    assert len([c for c in rec.calls if c[0] == "GET"]) == 1

    out = run(client.translate("hi", "en", "ru"))
    assert out.status == "error" and out.error_code == "quota_exhausted"
    assert len([c for c in rec.calls if c[0] == "POST"]) == 1  # без ретраев
    # кеш usage инвалидирован немедленно
    assert client.quota_snapshot()["character_count"] is None
    rec.responses.append(resp(200, {"character_count": 500000, "character_limit": 500000}))
    run(client.get_usage())
    assert len([c for c in rec.calls if c[0] == "GET"]) == 2
    # последующие переводы не идут в сеть, пока флаг не сброшен
    out2 = run(client.translate("hi2", "en", "ru"))
    assert out2.error_code == "quota_exhausted"
    assert len([c for c in rec.calls if c[0] == "POST"]) == 1


# ------------------------------------------------------------------ 429 / 5xx / таймаут
def test_429_retries_then_pending(monkeypatch):
    import app.translate as mod

    sleeps: list[float] = []
    async def fake_sleep(x):
        sleeps.append(x)
    monkeypatch.setattr(mod.asyncio, "sleep", fake_sleep)
    rec = Recorder([resp(429), resp(429), resp(429)])
    install(monkeypatch, rec)
    client = DeepLClient(make_client())
    out = run(client.translate("hi", "en", "ru"))
    assert out.status == "pending" and out.error_code == "http_429"
    assert len(rec.calls) == 3  # 1 + 2 ретрая
    assert sleeps == [0.5, 1.5]


def test_5xx_then_success(monkeypatch):
    import app.translate as mod

    async def fake_sleep(x):
        return None
    monkeypatch.setattr(mod.asyncio, "sleep", fake_sleep)
    rec = Recorder([resp(503), resp(200, {"translations": [{"text": "а"}]})])
    install(monkeypatch, rec)
    client = DeepLClient(make_client())
    out = run(client.translate("hi", "en", "ru"))
    assert out.status == "ok" and out.translation == "а"
    assert len(rec.calls) == 2


def test_timeout_retries_then_pending(monkeypatch):
    import app.translate as mod

    sleeps: list[float] = []
    async def fake_sleep(x):
        sleeps.append(x)
    monkeypatch.setattr(mod.asyncio, "sleep", fake_sleep)
    req = httpx.Request("POST", "https://api-free.deepl.com/v2/translate")
    rec = Recorder([
        httpx.ReadTimeout("t1", request=req),
        httpx.ReadTimeout("t2", request=req),
        httpx.ReadTimeout("t3", request=req),
    ])
    install(monkeypatch, rec)
    client = DeepLClient(make_client())
    out = run(client.translate("hi", "en", "ru"))
    assert out.status == "pending" and out.error_code == "timeout"
    assert len(rec.calls) == 3 and sleeps == [0.5, 1.5]


def test_other_validation_error_no_retry(monkeypatch):
    rec = Recorder([resp(400)])
    install(monkeypatch, rec)
    client = DeepLClient(make_client())
    out = run(client.translate("hi", "en", "ru"))
    assert out.status == "error" and out.error_code == "http_400"
    assert len(rec.calls) == 1


def test_payload_context_truncated_to_500(monkeypatch):
    seen = {}
    def handler(method, url, json):
        seen["json"] = json
        return resp(200, {"translations": [{"text": "ок"}]})
    rec = Recorder([handler])
    install(monkeypatch, rec)
    client = DeepLClient(make_client())
    long_ctx = "x" * 900
    out = run(client.translate("t" * 600, "en", "ru", long_ctx))
    assert out.status == "ok"
    assert len(seen["json"]["context"]) == 500
    assert len(seen["json"]["text"][0]) == 500
    assert seen["json"]["source_lang"] == "EN" and seen["json"]["target_lang"] == "RU"


def test_usage_cached_and_returns_none_without_key(monkeypatch):
    rec = Recorder([])
    install(monkeypatch, rec)
    client = DeepLClient(make_client(key=""))
    assert run(client.get_usage()) is None
    assert rec.calls == []
