"""TTS-абстракция: edge-tts с retry/backoff и hash-lock (§1.6)."""
from __future__ import annotations

import asyncio
import hashlib
import re
import uuid
from pathlib import Path
from typing import Callable, Protocol

from .config import Settings

TIMEOUT = 10.0
RETRIES_IN_ATTEMPT = 2
RETRY_BACKOFF = (1.0, 3.0)
MAX_AUTO_ATTEMPTS = 3

FILENAME_RE = re.compile(r"^[a-f0-9]{64}\.mp3$")


def audio_filename(lang: str, voice: str, phrase_norm: str) -> str:
    key = f"{lang}:{voice}:{phrase_norm}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest() + ".mp3"


class TtsError(Exception):
    pass


class TtsEngine(Protocol):
    async def synthesize(self, text: str, lang: str, voice: str, out_path: Path) -> None:
        ...


class EdgeTtsEngine:
    """Обёртка над edge-tts. Импортируется лениво, чтобы тесты могли подменить движок."""

    async def synthesize(self, text: str, lang: str, voice: str, out_path: Path) -> None:
        import edge_tts  # type: ignore

        communicate = edge_tts.Communicate(text=text, voice=voice)
        tmp_path = out_path.with_suffix(".mp3.part")
        await asyncio.wait_for(communicate.save(str(tmp_path)), timeout=TIMEOUT)
        if not tmp_path.exists() or tmp_path.stat().st_size == 0:
            raise TtsError("edge-tts вернул пустой файл")
        tmp_path.replace(out_path)


class TtsService:
    def __init__(self, settings: Settings, engine: TtsEngine | None = None) -> None:
        self.settings = settings
        self.engine: TtsEngine | None = engine if engine is not None else (
            EdgeTtsEngine() if settings.tts_enabled else None
        )
        self.audio_dir = Path(settings.audio_dir)
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, asyncio.Lock] = {}
        # Очередь из одного воркера: гарантирует последовательный вызов движка.
        self._worker_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        # Event loop приложения: нужен, чтобы запускать фоновые задачи
        # и из sync-эндпоинтов (которые FastAPI выполняет в пуле потоков).
        self._loop: asyncio.AbstractEventLoop | None = None

    def attach_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        self._loop = loop

    def lock_for(self, filename: str) -> asyncio.Lock:
        lock = self._locks.get(filename)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[filename] = lock
        return lock

    def path_for(self, filename: str) -> Path:
        return self.audio_dir / filename

    def exists(self, filename: str | None) -> bool:
        if not filename or not FILENAME_RE.match(filename):
            return False
        p = self.path_for(filename)
        return p.is_file() and p.stat().st_size > 0

    async def generate_once(self, text: str, lang: str, filename: str) -> None:
        """Одна попытка: до 2 ретраев внутри попытки (backoff 1s, 3s)."""
        if self.engine is None:
            raise TtsError("TTS недоступен")
        voice = self.settings.voice_for(lang)
        out_path = self.path_for(filename)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        last_exc: Exception | None = None
        for idx in range(RETRIES_IN_ATTEMPT + 1):
            try:
                async with self._worker_lock:
                    await self.engine.synthesize(text, lang, voice, out_path)
                if not out_path.exists() or out_path.stat().st_size == 0:
                    raise TtsError("TTS вернул пустой файл")
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if idx < RETRIES_IN_ATTEMPT:
                    await asyncio.sleep(RETRY_BACKOFF[idx])
        raise TtsError(str(last_exc) if last_exc else "TTS error")

    def generate_locked(self, text: str, lang: str, filename: str) -> None:
        """Синхронная точка входа для фонового потока: запускает собственный event loop."""
        async def runner() -> None:
            async with self.lock_for(filename):
                if self.exists(filename):
                    return
                await self.generate_once(text, lang, filename)

        asyncio.run(runner())

    async def generate_async(self, text: str, lang: str, filename: str) -> None:
        """Асинхронная генерация под hash-lock."""
        async with self.lock_for(filename):
            if self.exists(filename):
                return
            await self.generate_once(text, lang, filename)

    def spawn(self, text: str, lang: str, filename: str, on_done: Callable[[bool, str | None], None]) -> asyncio.Task | None:
        """Запускает генерацию в фоне и вызывает on_done(ok, error).

        Может вызываться как из event loop, так и из рабочего потока sync-эндпоинта.
        """
        async def runner() -> None:
            ok = False
            err: str | None = None
            try:
                await self.generate_async(text, lang, filename)
                ok = True
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                err = str(exc)
            try:
                on_done(ok, err)
            except Exception:  # noqa: BLE001
                pass

        try:
            asyncio.get_running_loop()
            in_loop = True
        except RuntimeError:
            in_loop = False
        if in_loop:
            task = asyncio.create_task(runner())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return task
        loop = self._loop
        if loop is None or loop.is_closed():
            raise TtsError("Event loop недоступен для фоновой генерации TTS")
        asyncio.run_coroutine_threadsafe(self._spawn_in_loop(runner()), loop)
        return None

    async def _spawn_in_loop(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


def safe_filename(filename: str) -> bool:
    return bool(FILENAME_RE.fullmatch(filename or ""))
