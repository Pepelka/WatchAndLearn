"""Тесты TTS (card_audio, автопопытки, ручной повтор, lock) и безопасности аудио (§5, п.7, 10)."""
from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import time
from pathlib import Path

import pytest

from app.tts import FILENAME_RE, TtsService, audio_filename, safe_filename
from conftest import import_simple


def wait_until(pred, timeout=4.0, interval=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(interval)
    return False


def audio_row(env, card_id, kind):
    conn = sqlite3.connect(env.settings.db_path)
    conn.row_factory = sqlite3.Row
    try:
        r = conn.execute(
            "SELECT * FROM card_audio WHERE card_id = ? AND kind = ?", (card_id, kind)
        ).fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


def make_card(env, text="running", movie_id=None, context_line_id=None):
    body = {"language": "en", "text": text}
    if movie_id is not None:
        body["movie_id"] = movie_id
    if context_line_id is not None:
        body["context_line_id"] = context_line_id
    r = env.client.post("/api/cards", json=body)
    assert r.status_code in (200, 201), r.text
    return r.json()["card"]


def mk(env, text, kind="phrase"):
    """Вычисляет ожидаемое имя mp3-файла так же, как приложение."""
    from app.normalize import phrase_norm

    return audio_filename("en", env.settings.voice_for("en"), phrase_norm(text))


# ------------------------------------------------------------------ filename
def test_audio_filename_is_sha256_of_lang_voice_norm():
    name = audio_filename("en", "en-US-AriaNeural", "hello world")
    assert re_full(name)
    assert name == hashlib.sha256(b"en:en-US-AriaNeural:hello world").hexdigest() + ".mp3"
    assert safe_filename(name) is True
    for bad in ["../x.mp3", "a" * 63 + ".mp3", "A" * 64 + ".mp3", "x" * 64 + ".wav", "", "a/b.mp3", "..\\evil.mp3"]:
        assert safe_filename(bad) is False, bad


def re_full(name):
    return bool(FILENAME_RE.fullmatch(name))


# ------------------------------------------------------------------ автогенерация
def test_review_next_autogenerates_phrase_then_context_independently(env):
    c = env.client
    m = import_simple(c)
    c.patch(f"/api/movies/{m['id']}", json={"watched": 1})
    line_id = c.get(f"/api/movies/{m['id']}/script").json()["items"][2]["id"]  # "I am running fast."
    card = make_card(env, "running", m["id"], line_id)
    cid = card["id"]

    # Пока карточку не показывали в сессии — строк card_audio ещё нет.
    assert audio_row(env, cid, "phrase") is None
    assert audio_row(env, cid, "context") is None

    nxt = c.get("/api/review/next?language=en").json()
    assert nxt["status"] == "card" and nxt["card"]["id"] == cid
    assert nxt["card"]["audio"]["phrase"]["pending"] in (0, 1)

    # Ждём завершения обеих генераций (phrase и context).
    assert wait_until(lambda: (audio_row(env, cid, "phrase") or {}).get("pending") == 0
                      and audio_row(env, cid, "phrase")["audio_path"] is not None, timeout=5)
    assert wait_until(lambda: (audio_row(env, cid, "context") or {}).get("pending") == 0
                      and audio_row(env, cid, "context")["audio_path"] is not None, timeout=5)

    phrase_row = audio_row(env, cid, "phrase")
    ctx_row = audio_row(env, cid, "context")
    assert phrase_row["attempts"] == 0 and phrase_row["error"] is None
    assert ctx_row["attempts"] == 0 and ctx_row["error"] is None
    assert phrase_row["audio_path"] == mk(env, "running")
    assert ctx_row["audio_path"] == mk(env, "I am running fast.")
    # Оба файла реально на диске
    assert (Path(env.settings.audio_dir) / phrase_row["audio_path"]).is_file()
    assert (Path(env.settings.audio_dir) / ctx_row["audio_path"]).is_file()
    # Голос EN
    assert env.tts.calls and all(lang == "en" and voice == env.settings.tts_voice_en for _, lang, voice in env.tts.calls)


def test_audio_endpoint_serves_file_with_cache_headers(env):
    c = env.client
    m = import_simple(c)
    line_id = c.get(f"/api/movies/{m['id']}/script").json()["items"][2]["id"]
    card = make_card(env, "running", m["id"], line_id)
    # ручной запуск phrase
    r = c.post(f"/api/cards/{card['id']}/audio", json={"kind": "phrase"})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body == {"kind": "phrase", "audio_url": None, "pending": 1, "attempts": 0}
    assert wait_until(lambda: (audio_row(env, card["id"], "phrase") or {}).get("pending") == 0)
    url = f"/api/audio/{audio_row(env, card['id'], 'phrase')['audio_path']}"
    r = c.get(url)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("audio/mpeg")
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert r.content.startswith(b"ID3")


def test_manual_audio_idempotent_when_file_ready(env):
    c = env.client
    card = make_card(env, "running")
    cid = card["id"]
    r1 = c.post(f"/api/cards/{cid}/audio", json={"kind": "phrase"})
    assert r1.status_code == 202
    assert wait_until(lambda: (audio_row(env, cid, "phrase") or {}).get("pending") == 0)
    calls_before = len(env.tts.calls)
    r2 = c.post(f"/api/cards/{cid}/audio", json={"kind": "phrase"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["audio_url"] == f"/api/audio/{mk(env, 'running')}"
    assert r2.json()["pending"] == 0
    time.sleep(0.1)
    assert len(env.tts.calls) == calls_before  # повторно не синтезировали


def test_context_without_context_returns_422(env):
    c = env.client
    card = make_card(env, "running")
    r = c.post(f"/api/cards/{card['id']}/audio", json={"kind": "context"})
    assert r.status_code == 422 and r.json()["error_code"] == "no_context"
    r = c.post(f"/api/cards/{card['id']}/audio", json={"kind": "wrong"})
    assert r.status_code == 422
    r = c.post("/api/cards/9999/audio", json={"kind": "phrase"})
    assert r.status_code == 404


# ------------------------------------------------------------------ повторы и лимит 3
def test_auto_attempts_limit_3_and_manual_reset(env):
    c = env.client
    env.tts.fail_times = 100  # все попытки падают
    m = import_simple(c)
    card = make_card(env, "running")
    # Ускоряем внутренние ретраи (1s, 3s), чтобы тест был быстрым.
    import app.tts as tts_mod

    orig_backoff = tts_mod.RETRY_BACKOFF
    tts_mod.RETRY_BACKOFF = (0.0, 0.0)
    try:
        # Каждый показ карточки — одна автопопытка (attempts растёт на 1).
        for expected in (1, 2, 3):
            before = len(env.tts.calls)
            r = c.get("/api/review/next?language=en")
            assert r.status_code == 200 and r.json()["status"] == "card"
            assert wait_until(
                lambda: (audio_row(env, card["id"], "phrase") or {}).get("attempts") == expected
                and not env.state.tts_inflight,
                timeout=5,
            )
            row = audio_row(env, card["id"], "phrase")
            assert row["attempts"] == expected
            assert row["audio_path"] is None
            assert row["pending"] == 1  # неудача оставляет pending=1 (§1.6)
            assert row["error"]
            # одна попытка = 1 + 2 ретрая внутри
            assert len(env.tts.calls) - before == 3
        # 4-я автогенерация не запускается
        before = len(env.tts.calls)
        r = c.get("/api/review/next?language=en")
        assert r.json()["status"] == "card"
        time.sleep(0.15)
        assert len(env.tts.calls) == before
        assert audio_row(env, card["id"], "phrase")["attempts"] == 3

        # Ручной повтор сбрасывает attempts=0 и запускает генерацию заново
        env.tts.fail_times = 0
        r = c.post(f"/api/cards/{card['id']}/audio", json={"kind": "phrase"})
        assert r.status_code == 202
        assert r.json()["attempts"] == 0
        assert wait_until(lambda: audio_row(env, card["id"], "phrase")["pending"] == 0, timeout=5)
        row = audio_row(env, card["id"], "phrase")
        assert row["attempts"] == 0 and row["error"] is None and row["audio_path"] == mk(env, "running")
    finally:
        tts_mod.RETRY_BACKOFF = orig_backoff


# ------------------------------------------------------------------ независимость kind
def test_phrase_error_does_not_block_context(env):
    c = env.client
    m = import_simple(c)
    c.patch(f"/api/movies/{m['id']}", json={"watched": 1})
    line_id = c.get(f"/api/movies/{m['id']}/script").json()["items"][2]["id"]  # "I am running fast."
    card = make_card(env, "Hello", m["id"], line_id)
    cid = card["id"]
    env.tts.fail_words = {"Hell"}  # phrase падает, context — нет
    r = c.get("/api/review/next?language=en")
    assert r.json()["status"] == "card"
    assert wait_until(lambda: (audio_row(env, cid, "phrase") or {}).get("attempts", 0) >= 1, timeout=5)
    assert wait_until(lambda: (audio_row(env, cid, "context") or {}).get("audio_path") is not None, timeout=5)
    assert audio_row(env, cid, "phrase")["audio_path"] is None
    assert audio_row(env, cid, "context")["pending"] == 0 and audio_row(env, cid, "context")["error"] is None
    # Ручной повтор только phrase не трогает context
    env.tts.fail_words = set()
    r = c.post(f"/api/cards/{cid}/audio", json={"kind": "phrase"})
    assert r.status_code == 202
    assert wait_until(lambda: audio_row(env, cid, "phrase")["audio_path"] is not None, timeout=5)
    assert audio_row(env, cid, "phrase")["audio_path"] == mk(env, "Hello")
    ctx_row = audio_row(env, cid, "context")
    assert ctx_row["attempts"] == 0 and ctx_row["audio_path"] == mk(env, "I am running fast.")


# ------------------------------------------------------------------ CHECK и чистка
def test_card_audio_check_constraint(env):
    c = env.client
    card = make_card(env, "running")
    conn = sqlite3.connect(env.settings.db_path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO card_audio (card_id, kind, audio_path, pending) VALUES (?, 'phrase', 'x.mp3', 1)",
            (card["id"],),
        )
    conn.close()


def test_delete_card_cascades_card_audio(env):
    c = env.client
    card = make_card(env, "running")
    r = c.post(f"/api/cards/{card['id']}/audio", json={"kind": "phrase"})
    assert wait_until(lambda: (audio_row(env, card["id"], "phrase") or {}).get("pending") == 0)
    assert audio_row(env, card["id"], "phrase") is not None
    assert c.delete(f"/api/cards/{card['id']}").status_code == 204
    assert audio_row(env, card["id"], "phrase") is None


# ------------------------------------------------------------------ lock / один воркер
def test_same_hash_generates_once_concurrently(tmp_path):
    from app.config import Settings

    class CountingEngine:
        def __init__(self):
            self.calls = 0
            self.active = 0
            self.max_active = 0

        async def synthesize(self, text, lang, voice, out_path):
            self.calls += 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            await asyncio.sleep(0.05)
            out_path.write_bytes(b"mp3")
            self.active -= 1

    settings = Settings(db_path=str(tmp_path / "db.sqlite3"), audio_dir=str(tmp_path / "audio"))
    eng = CountingEngine()
    svc = TtsService(settings, engine=eng)

    async def run():
        fname = audio_filename("en", settings.voice_for("en"), "hello")
        await asyncio.gather(
            svc.generate_async("hello", "en", fname),
            svc.generate_async("hello", "en", fname),
            svc.generate_async("hello", "en", fname),
        )
        # Разные файлы — но один глобальный воркер (без параллельного вызова движка).
        await asyncio.gather(
            svc.generate_async("one", "en", audio_filename("en", settings.voice_for("en"), "one")),
            svc.generate_async("two", "en", audio_filename("en", settings.voice_for("en"), "two")),
        )

    asyncio.run(run())
    assert eng.max_active == 1
    assert eng.calls == 3  # hello — 1 раз + one + two


def test_tts_service_no_engine_raises(tmp_path):
    from app.config import Settings
    from app.tts import TtsError

    settings = Settings(db_path=str(tmp_path / "db.sqlite3"), audio_dir=str(tmp_path / "audio"), tts_enabled=False)
    svc = TtsService(settings)
    assert svc.engine is None

    async def run():
        await svc.generate_async("hi", "en", audio_filename("en", "v", "hi"))

    with pytest.raises(TtsError):
        asyncio.run(run())


# ------------------------------------------------------------------ аудио: безопасность
def test_audio_path_traversal_rejected(env):
    c = env.client
    # Внутрь AUDIO_DIR кладём валидный файл, рядом — «секрет» за его пределами.
    audio_dir = Path(env.settings.audio_dir)
    secret = audio_dir.parent / "secret.mp3"
    secret.write_bytes(b"secret")
    valid = "a" * 64 + ".mp3"
    (audio_dir / valid).write_bytes(b"ID3ok")
    assert c.get(f"/api/audio/{valid}").status_code == 200
    assert c.get(f"/api/audio/{'b' * 64}.mp3").status_code == 404

    for path in [
        "/api/audio/..%2F..%2Fsecret.mp3",
        "/api/audio/..%2fsecret.mp3",
        "/api/audio/%2e%2e%2fsecret.mp3",
        "/api/audio/..%5Csecret.mp3",
        "/api/audio/C:%5CWindows%5Cwin.ini",
        "/api/audio/" + ("a" * 64 + ".mp3") + "%2F..%2Fsecret.mp3",
        "/api/audio/short.mp3",
        "/api/audio/" + "A" * 64 + ".mp3",
        "/api/audio/evil.mp3",
    ]:
        r = c.get(path)
        assert r.status_code in (400, 404), (path, r.status_code, r.text)
        assert b"secret" not in r.content


# ------------------------------------------------------------------ статус в card JSON
def test_card_json_audio_block_defaults_and_pending(env):
    c = env.client
    card = make_card(env, "running")
    cid = card["id"]
    a = card["audio"]
    assert set(a.keys()) == {"phrase", "context"}
    assert a["phrase"] == {"audio_url": None, "pending": 0, "attempts": 0, "error": None}
    assert a["context"] == {"audio_url": None, "pending": 0, "attempts": 0, "error": None}
    assert card["context_hidden"] is False
    # audio_pending фильтр в списке карточек
    assert c.get("/api/cards?audio_pending=1").json()["total"] == 0
    env.tts.delay = 0.3
    r = c.post(f"/api/cards/{cid}/audio", json={"kind": "phrase"})
    assert r.status_code == 202
    assert c.get("/api/cards?audio_pending=1").json()["total"] == 1
    assert wait_until(lambda: (audio_row(env, cid, "phrase") or {}).get("pending") == 0, timeout=5)
    assert c.get("/api/cards?audio_pending=1").json()["total"] == 0
    full = c.get(f"/api/cards/{cid}").json()
    assert full["audio"]["phrase"]["audio_url"] == f"/api/audio/{mk(env, 'running')}"


# ------------------------------------------------------------------ озвучка слова «До просмотра»
def test_prewatch_word_audio_generates_then_serves_and_reuses(env):
    c = env.client
    m = import_simple(c, watched=0)
    mid = m["id"]
    word_path = f"/api/movies/{mid}/words/run/audio"

    # GET-статус до генерации: pending, синтез не запускается.
    r = c.get(word_path, params={"text": "running"})
    assert r.status_code == 202, r.text
    assert r.json() == {"state": "pending", "audio_url": None, "pending": 1, "background": False}
    assert env.tts.calls == []

    # POST без тела берёт surface_top слова из фильма ("running").
    r = c.post(word_path)
    assert r.status_code == 202, r.text
    assert r.json() == {"state": "pending", "audio_url": None, "pending": 1, "background": True}
    expected = audio_filename("en", env.settings.voice_for("en"), "running")
    assert wait_until(lambda: env.state.tts.exists(expected), timeout=5)
    assert env.tts.calls == [("running", "en", env.settings.tts_voice_en)]

    # Повторный POST и GET видят готовый файл и не синтезируют заново.
    r = c.post(word_path)
    assert r.status_code == 200, r.text
    assert r.json() == {"state": "ready", "audio_url": f"/api/audio/{expected}", "pending": 0}
    r = c.get(word_path, params={"text": "running"})
    assert r.status_code == 200 and r.json()["audio_url"] == f"/api/audio/{expected}"
    assert len(env.tts.calls) == 1
    assert (Path(env.settings.audio_dir) / expected).is_file()

    # Файл раздаётся с теми же заголовками, что и аудио карточек.
    audio = c.get(f"/api/audio/{expected}")
    assert audio.status_code == 200
    assert audio.headers["content-type"].startswith("audio/mpeg")
    assert audio.headers["cache-control"] == "public, max-age=31536000, immutable"
    # Озвучка слова не создаёт строк card_audio.
    conn = sqlite3.connect(env.settings.db_path)
    assert conn.execute("SELECT COUNT(*) FROM card_audio").fetchone()[0] == 0
    conn.close()


def test_prewatch_word_audio_validation_and_unavailable(env):
    c = env.client
    m = import_simple(c, watched=0)
    # Неизвестный фильм — 404; явно пустой text — 422; text из одних знаков — 422.
    assert c.post("/api/movies/9999/words/run/audio").status_code == 404
    assert c.get("/api/movies/9999/words/run/audio").status_code == 404
    r = c.post(f"/api/movies/{m['id']}/words/run/audio", json={"text": "   "})
    assert r.status_code == 422 and r.json()["error_code"] == "empty_text"
    r = c.get(f"/api/movies/{m['id']}/words/run/audio", params={"text": "  "})
    assert r.status_code == 422 and r.json()["error_code"] == "empty_text"
    assert env.tts.calls == []

    # TTS выключен (движка нет): 503 с понятным error_code/detail, синтез не запускается.
    orig_engine = env.state.tts.engine
    env.state.tts.engine = None
    try:
        for method in ("post", "get"):
            r = getattr(c, method)(f"/api/movies/{m['id']}/words/run/audio")
            assert r.status_code == 503, r.text
            body = r.json()
            assert body["error"] == "tts_unavailable" and body["state"] == "unavailable"
            assert body["detail"] == "Озвучка недоступна"
        assert env.tts.calls == []
    finally:
        env.state.tts.engine = orig_engine