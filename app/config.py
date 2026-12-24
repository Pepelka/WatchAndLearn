"""Конфигурация приложения из переменных окружения (env / .env)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo


def _load_dotenv() -> None:
    """.env читаем вручную, чтобы не тянуть зависимость python-dotenv."""
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_dotenv()


@dataclass(frozen=True)
class Settings:
    app_tz: str = "UTC"
    target_lang: str = "ru"
    deepl_api_key: str | None = None
    deepl_api_url: str = "https://api-free.deepl.com"
    max_new_per_day: int = 20
    max_upload_mb: int = 5
    tts_voice_en: str = "en-US-AriaNeural"
    tts_voice_es: str = "es-ES-ElviraNeural"
    tts_enabled: bool = True
    db_path: str = "data/db/app.sqlite3"
    audio_dir: str = "data/audio"
    tmdb_api_key: str | None = None
    opensubtitles_api_key: str | None = None
    opensubtitles_user_agent: str | None = "WatchAndLearn v1.4"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.app_tz)

    def voice_for(self, lang: str) -> str:
        return self.tts_voice_en if lang == "en" else self.tts_voice_es

    @property
    def deepl_key(self) -> str:
        return (self.deepl_api_key or "").strip()

    @property
    def tmdb_key(self) -> str:
        return (self.tmdb_api_key or "").strip()

    @property
    def opensubtitles_key(self) -> str:
        return (self.opensubtitles_api_key or "").strip()

    @property
    def opensubtitles_ua(self) -> str:
        return (self.opensubtitles_user_agent or "").strip() or "WatchAndLearn v1.4"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        app_tz=os.environ.get("APP_TZ", "UTC") or "UTC",
        target_lang=os.environ.get("TARGET_LANG", "ru") or "ru",
        deepl_api_key=os.environ.get("DEEPL_API_KEY"),
        deepl_api_url=os.environ.get("DEEPL_API_URL", "https://api-free.deepl.com").rstrip("/"),
        max_new_per_day=int(os.environ.get("MAX_NEW_PER_DAY", "20")),
        max_upload_mb=int(os.environ.get("MAX_UPLOAD_MB", "5")),
        tts_voice_en=os.environ.get("TTS_VOICE_EN", "en-US-AriaNeural"),
        tts_voice_es=os.environ.get("TTS_VOICE_ES", "es-ES-ElviraNeural"),
        tts_enabled=_env_bool("TTS_ENABLED", True),
        db_path=os.environ.get("DB_PATH", "data/db/app.sqlite3"),
        audio_dir=os.environ.get("AUDIO_DIR", "data/audio"),
        tmdb_api_key=os.environ.get("TMDB_API_KEY") or None,
        opensubtitles_api_key=os.environ.get("OPENSUBTITLES_API_KEY") or None,
        opensubtitles_user_agent=os.environ.get("OPENSUBTITLES_USER_AGENT") or "WatchAndLearn v1.4",
    )


def reset_settings_cache() -> None:
    get_settings.cache_clear()
