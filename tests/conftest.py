"""Общие фикстуры для тестов."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.nlp import HeuristicNlp  # noqa: E402


class FakeClock:
    def __init__(self, start: str = "2026-01-15T12:00:00Z") -> None:
        self.now = datetime.strptime(start, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def set(self, value: str) -> None:
        self.now = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    def advance(self, **kwargs) -> None:
        from datetime import timedelta

        self.now = self.now + timedelta(**kwargs)


class FakeTtsEngine:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.fail_times = 0
        self.delay = 0.0
        self.fail_words: set[str] = set()

    async def synthesize(self, text, lang, voice, out_path) -> None:
        import asyncio

        self.calls.append((text, lang, voice))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("fake tts failure")
        if any(w in text for w in self.fail_words):
            raise RuntimeError("fake tts word failure")
        out_path.write_bytes(b"ID3fake-mp3-data")


@pytest.fixture
def make_env(tmp_path):
    def _make(**overrides):
        clock = overrides.pop("clock", None) or FakeClock()
        tts_engine = overrides.pop("tts_engine", None)
        deepl_transport = overrides.pop("deepl_transport", None)
        subtitles_provider = overrides.pop("subtitles_provider", None)
        nlp = overrides.pop("nlp", None)
        settings_kwargs = dict(
            app_tz="UTC",
            target_lang="ru",
            deepl_api_key=None,
            db_path=str(tmp_path / "db" / "app.sqlite3"),
            audio_dir=str(tmp_path / "audio"),
            max_new_per_day=20,
            tts_enabled=True,
            tts_voice_en="en-US-AriaNeural",
            tts_voice_es="es-ES-ElviraNeural",
        )
        settings_kwargs.update(overrides)
        settings = Settings(**settings_kwargs)
        if tts_engine is None:
            tts_engine = FakeTtsEngine()
        app = create_app(
            settings,
            deepl_transport=deepl_transport,
            nlp=nlp or HeuristicNlp(),
            tts_engine=tts_engine,
            clock=clock,
            subtitles_provider=subtitles_provider,
        )
        client = TestClient(app)
        client.__enter__()  # постоянный event loop для фоновых TTS-задач
        env = type("Env", (), {})()
        env.app = app
        env.client = client
        env.settings = settings
        env.clock = clock
        env.tts = tts_engine
        env.state = app.state.wl
        env.close = lambda: client.__exit__(None, None, None)
        return env
    return _make


@pytest.fixture
def env(make_env):
    e = make_env()
    yield e
    e.close()


SIMPLE_SRT = """1
00:00:01,000 --> 00:00:03,000
Hello there.

2
00:00:04,000 --> 00:00:06,000
How are you doing today?

3
00:00:07,000 --> 00:00:09,000
I am running fast.

4
00:00:10,000 --> 00:00:12,000
Do not stop running now.
"""


def import_simple(client: TestClient, language: str = "en", title: str = "Test Movie", watched: int = 1):
    res = client.post(
        "/api/movies/import",
        files={"file": ("movie.srt", SIMPLE_SRT.encode("utf-8"), "text/plain")},
        data={"language": language, "title": title},
    )
    assert res.status_code == 201, res.text
    movie = res.json()
    if watched:
        r = client.patch(f"/api/movies/{movie['id']}", json={"watched": watched})
        assert r.status_code == 200
        movie = r.json()
    return movie
