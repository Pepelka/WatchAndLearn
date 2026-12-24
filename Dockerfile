FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DB_PATH=/data/db/app.sqlite3 \
    AUDIO_DIR=/data/audio \
    BACKUP_DIR=/backup

# sqlite3 CLI нужен скрипту резервного копирования (scripts/backup.sh)
RUN apt-get update \
    && apt-get install -y --no-install-recommends sqlite3 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY scripts ./scripts
RUN chmod +x scripts/backup.sh \
    && useradd --create-home --uid 1000 --shell /usr/sbin/nologin wl \
    && mkdir -p /data/db /data/audio /backup \
    && chown -R wl:wl /data /backup /app

USER wl
EXPOSE 8000
VOLUME ["/data/db", "/data/audio"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"

# Ровно один воркер: asyncio.Lock по хешу TTS и кеш квоты DeepL живут в памяти процесса (§1.6).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
