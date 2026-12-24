"""Тесты эксплуатации: PWA-манифест/иконки, очистка осиротевших .mp3, /healthz."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from app.tts import audio_filename
from scripts.cleanup_audio import cleanup, find_orphans


def test_manifest_lists_icons_and_icons_are_served(env):
    c = env.client
    r = c.get("/manifest.webmanifest")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/manifest+json")
    data = r.json()
    assert data["start_url"] == "/movies" and data["display"] == "standalone"
    sizes = {i["sizes"] for i in data["icons"]}
    assert {"192x192", "512x512"} <= sizes
    for icon in data["icons"]:
        assert icon["src"].startswith("/static/") and icon["type"] == "image/png"
        ir = c.get(icon["src"])
        assert ir.status_code == 200, icon["src"]
        assert ir.content[:8] == b"\x89PNG\r\n\x1a\n"
    # страница подключает манифест и иконку
    html = c.get("/movies").text
    assert 'rel="manifest"' in html and "icon-192.png" in html and "apple-touch-icon" in html


def test_healthz_ok(env):
    r = env.client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok", "db": "ok"}


def _touch(p: Path, data: bytes = b"ID3") -> Path:
    p.write_bytes(data)
    return p


def test_cleanup_audio_dry_run_then_apply(tmp_path):
    audio = tmp_path / "audio"
    audio.mkdir()
    db = tmp_path / "app.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE card_audio (card_id INTEGER, kind TEXT, audio_path TEXT, pending INTEGER, "
        "attempts INTEGER, error TEXT, updated_at TEXT, PRIMARY KEY (card_id, kind))"
    )
    used = audio_filename("en", "en-US-AriaNeural", "running")
    orphan = audio_filename("en", "en-US-AriaNeural", "orphan")
    conn.execute("INSERT INTO card_audio (card_id, kind, audio_path) VALUES (1, 'phrase', ?)", (used,))
    conn.commit()
    conn.close()

    used_p = _touch(audio / used, b"ID3used")
    orphan_p = _touch(audio / orphan, b"ID3orphan")
    part = _touch(audio / "not-a-hash.mp3.tmp", b"x")  # посторонние файлы не трогаем
    other = _touch(audio / "readme.txt", b"x")

    found = find_orphans(db, audio)
    assert [p.name for p in found] == [orphan]
    # dry-run: ничего не удалено
    cleanup(db, audio, apply=False)
    assert orphan_p.exists() and used_p.exists()

    cleanup(db, audio, apply=True)
    assert not orphan_p.exists()
    assert used_p.exists() and part.exists() and other.exists()

    # NULL audio_path / pending-строки не считаются ссылками
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO card_audio (card_id, kind, audio_path, pending) VALUES (2, 'phrase', NULL, 1)")
    conn.commit()
    conn.close()
    assert find_orphans(db, audio) == []
