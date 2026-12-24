"""Ручная очистка «осиротевших» .mp3 в AUDIO_DIR (§1.6).

Осиротевшим считается файл `*.mp3` в корне AUDIO_DIR, имя которого не совпадает
ни с одним `card_audio.audio_path` в БД. По умолчанию — dry-run; удаление только с `--apply`.

Использование:
    python scripts/cleanup_audio.py [--apply] [--db PATH] [--audio DIR]
    docker compose exec app python scripts/cleanup_audio.py --apply
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.tts import FILENAME_RE  # noqa: E402


def find_orphans(db_path: str | Path, audio_dir: str | Path) -> list[Path]:
    """Возвращает список неиспользуемых .mp3 в audio_dir (без удаления)."""
    audio = Path(audio_dir)
    if not audio.is_dir():
        return []
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        referenced = {
            row[0]
            for row in conn.execute("SELECT audio_path FROM card_audio WHERE audio_path IS NOT NULL")
        }
    finally:
        conn.close()
    orphans: list[Path] = []
    for p in sorted(audio.iterdir()):
        if not p.is_file():
            continue
        if not FILENAME_RE.match(p.name):
            continue
        if p.name not in referenced:
            orphans.append(p)
    return orphans


def cleanup(db_path: str | Path, audio_dir: str | Path, *, apply: bool = False) -> list[Path]:
    orphans = find_orphans(db_path, audio_dir)
    if apply:
        for p in orphans:
            try:
                p.unlink()
            except FileNotFoundError:
                pass
    return orphans


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Очистка осиротевших .mp3 в AUDIO_DIR")
    parser.add_argument("--db", default=os.environ.get("DB_PATH", "data/db/app.sqlite3"))
    parser.add_argument("--audio", default=os.environ.get("AUDIO_DIR", "data/audio"))
    parser.add_argument("--apply", action="store_true", help="реально удалить файлы (по умолчанию dry-run)")
    args = parser.parse_args(argv)

    if not Path(args.db).is_file():
        print(f"cleanup: БД не найдена: {args.db}", file=sys.stderr)
        return 1
    orphans = cleanup(args.db, args.audio, apply=args.apply)
    verb = "удалено" if args.apply else "будет удалено (dry-run; добавьте --apply)"
    total = sum(p.stat().st_size for p in orphans) if orphans else 0
    print(f"cleanup: осиротевших .mp3 — {len(orphans)}, {total} байт; {verb}")
    for p in orphans:
        print(f"  {p.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
