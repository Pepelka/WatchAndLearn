#!/bin/sh
# Консистентный бэкап БД (sqlite3 .backup, безопасно при WAL) + архив AUDIO_DIR (§2).
# Использование:
#   локально:            DB_PATH=data/db/app.sqlite3 AUDIO_DIR=data/audio BACKUP_DIR=backup scripts/backup.sh
#   внутри контейнера:   docker compose exec app /app/scripts/backup.sh
#   на хосте (volume):   docker compose exec app sh -c 'BACKUP_DIR=/backup /app/scripts/backup.sh'  → /backup внутри volume
set -eu

DB_PATH="${DB_PATH:-/data/db/app.sqlite3}"
AUDIO_DIR="${AUDIO_DIR:-/data/audio}"
BACKUP_DIR="${BACKUP_DIR:-/backup}"
KEEP_DAYS="${KEEP_DAYS:-0}"

if [ ! -f "$DB_PATH" ]; then
  echo "backup: БД не найдена: $DB_PATH" >&2
  exit 1
fi
if ! command -v sqlite3 >/dev/null 2>&1; then
  echo "backup: не найден sqlite3 CLI (в образе он установлен; локально установите пакет sqlite3)" >&2
  exit 1
fi

mkdir -p "$BACKUP_DIR"
STAMP="$(date +%F_%H%M%S)"

# 1. Консистентный снимок SQLite (корректно работает при включённом WAL).
sqlite3 "$DB_PATH" ".timeout 30000" ".backup '$BACKUP_DIR/app-$STAMP.sqlite3'"
echo "backup: БД  → $BACKUP_DIR/app-$STAMP.sqlite3"

# 2. Архив аудио.
if [ -d "$AUDIO_DIR" ]; then
  tar -czf "$BACKUP_DIR/audio-$STAMP.tar.gz" -C "$AUDIO_DIR" .
  echo "backup: аудио → $BACKUP_DIR/audio-$STAMP.tar.gz"
fi

# 3. Ротация (опционально: KEEP_DAYS>0 удаляет копии старше N дней).
if [ "$KEEP_DAYS" -gt 0 ] 2>/dev/null; then
  find "$BACKUP_DIR" -maxdepth 1 -type f \( -name 'app-*.sqlite3' -o -name 'audio-*.tar.gz' \) -mtime +"$KEEP_DAYS" -print -delete
fi
