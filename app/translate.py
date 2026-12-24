"""Перевод через DeepL API Free + кеш translation_cache + кеш квоты /v2/usage (§1.5)."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import httpx

from .config import Settings

QUOTA_TTL_SECONDS = 600
TIMEOUT = 5.0
MAX_RETRIES = 2
RETRY_BACKOFF = (0.5, 1.5)


@dataclass
class TranslateOutcome:
    status: str  # 'ok' | 'pending' | 'error'
    translation: str | None = None
    error_code: str | None = None
    quota: dict | None = None


@dataclass
class UsageInfo:
    character_count: int | None = None
    character_limit: int | None = None
    fetched_at: float = 0.0

    def as_dict(self) -> dict:
        limit = self.character_limit
        count = self.character_count
        return {
            "character_count": count,
            "character_limit": limit,
            "remaining": (limit - count) if (limit is not None and count is not None) else None,
            "fetched_at": self.fetched_at or None,
        }


class DeepLClient:
    """Клиент DeepL. Один экземпляр на процесс (см. §1.6 «один воркер»)."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._settings = settings
        self._transport = transport
        self._usage: UsageInfo | None = None
        self._usage_lock = asyncio.Lock()
        self._quota_exhausted = False
        self._key_invalid = False

    # --- квота ---------------------------------------------------------
    def invalidate_usage_cache(self) -> None:
        self._usage = None

    async def get_usage(self, force: bool = False) -> UsageInfo | None:
        key = self._settings.deepl_key
        if not key:
            return None
        now = time.time()
        if not force and self._usage is not None and (now - self._usage.fetched_at) < QUOTA_TTL_SECONDS:
            return self._usage
        async with self._usage_lock:
            now = time.time()
            if not force and self._usage is not None and (now - self._usage.fetched_at) < QUOTA_TTL_SECONDS:
                return self._usage
            try:
                async with httpx.AsyncClient(
                    base_url=self._settings.deepl_api_url,
                    timeout=TIMEOUT,
                    transport=self._transport,
                ) as client:
                    r = await client.get(
                        "/v2/usage", headers={"Authorization": f"DeepL-Auth-Key {key}"}
                    )
                if r.status_code == 200:
                    data = r.json()
                    self._usage = UsageInfo(
                        character_count=data.get("character_count"),
                        character_limit=data.get("character_limit"),
                        fetched_at=time.time(),
                    )
                    return self._usage
                if r.status_code in (403, 456):
                    self.invalidate_usage_cache()
            except (httpx.TimeoutException, httpx.TransportError):
                return self._usage
            return self._usage

    def quota_snapshot(self) -> dict:
        return self._usage.as_dict() if self._usage is not None else {"character_count": None, "character_limit": None, "remaining": None, "fetched_at": None}

    @property
    def quota_exhausted(self) -> bool:
        return self._quota_exhausted

    @property
    def key_invalid(self) -> bool:
        return self._key_invalid

    def reset_failure_flags(self) -> None:
        self._quota_exhausted = False
        self._key_invalid = False

    # --- перевод -------------------------------------------------------
    async def translate(self, text: str, source_lang: str, target_lang: str, context: str | None = None) -> TranslateOutcome:
        """Перевод с ретраями. Возвращает статус по детерминированной таблице §1.5."""
        key = self._settings.deepl_key
        if not key:
            return TranslateOutcome("error", None, "no_api_key", self.quota_snapshot())
        if self._quota_exhausted:
            return TranslateOutcome("error", None, "quota_exhausted", self.quota_snapshot())
        if self._key_invalid:
            return TranslateOutcome("error", None, "invalid_api_key", self.quota_snapshot())

        text = (text or "").strip()[:500]
        if not text:
            return TranslateOutcome("error", None, "empty_text", self.quota_snapshot())
        payload: dict = {"text": [text], "target_lang": target_lang.upper(), "source_lang": source_lang.upper()}
        if context:
            payload["context"] = context[:500]

        last_error: str | None = None
        for attempt in range(MAX_RETRIES + 1):
            try:
                async with httpx.AsyncClient(
                    base_url=self._settings.deepl_api_url,
                    timeout=TIMEOUT,
                    transport=self._transport,
                ) as client:
                    r = await client.post(
                        "/v2/translate",
                        json=payload,
                        headers={"Authorization": f"DeepL-Auth-Key {key}"},
                    )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"network: {type(exc).__name__}"
                if attempt < MAX_RETRIES:
                    await asyncio.sleep(RETRY_BACKOFF[attempt])
                    continue
                return TranslateOutcome("pending", None, "timeout", self.quota_snapshot())

            if 200 <= r.status_code < 300:
                try:
                    data = r.json()
                    translations = data.get("translations") or []
                    text_out = translations[0].get("text") if translations else None
                except Exception:
                    return TranslateOutcome("error", None, "bad_response", self.quota_snapshot())
                if not text_out or not str(text_out).strip():
                    return TranslateOutcome("error", None, "empty_translation", self.quota_snapshot())
                return TranslateOutcome("ok", str(text_out).strip(), None, self.quota_snapshot())

            status = r.status_code
            if status == 456:
                # Квота исчерпана: без ретраев, кеш /v2/usage инвалидируется немедленно.
                self._quota_exhausted = True
                self.invalidate_usage_cache()
                return TranslateOutcome("error", None, "quota_exhausted", self.quota_snapshot())
            if status == 403:
                self._key_invalid = True
                return TranslateOutcome("error", None, "invalid_api_key", self.quota_snapshot())
            if status == 429 or 500 <= status < 600:
                last_error = f"http_{status}"
                if attempt < MAX_RETRIES:
                    await asyncio.sleep(RETRY_BACKOFF[attempt])
                    continue
                return TranslateOutcome("pending", None, last_error, self.quota_snapshot())
            # Иная ошибка валидации: без ретраев.
            return TranslateOutcome("error", None, f"http_{status}", self.quota_snapshot())

        return TranslateOutcome("pending", None, last_error or "unknown", self.quota_snapshot())
