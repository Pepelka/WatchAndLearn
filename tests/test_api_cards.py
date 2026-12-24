"""Интеграционные API-тесты: импорт, словарь, карточки, идентичность, лимиты, оценка (§5)."""
from __future__ import annotations

import time

from conftest import SIMPLE_SRT, import_simple


def _wait_audio(env, card_id, kind="phrase", timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        c = env.client.get(f"/api/cards/{card_id}").json()
        a = c["audio"][kind]
        if a["audio_url"] or (not a["pending"] and a["attempts"] >= 1):
            return a
        time.sleep(0.05)
    return env.client.get(f"/api/cards/{card_id}").json()["audio"][kind]


# ------------------------------------------------------------------ import
def test_import_errors_and_sanitize(env):
    c = env.client
    # 415
    r = c.post("/api/movies/import", files={"file": ("a.txt", b"hello", "text/plain")}, data={"language": "en"})
    assert r.status_code == 415
    # 413
    r = c.post("/api/movies/import", files={"file": ("a.srt", b"x" * (env.settings.max_upload_mb * 1024 * 1024 + 1), "text/plain")}, data={"language": "en"})
    assert r.status_code == 413
    # 422 — пустой/битый
    r = c.post("/api/movies/import", files={"file": ("a.srt", b"not a subtitle", "text/plain")}, data={"language": "en"})
    assert r.status_code == 422
    # 422 — неверный язык
    r = c.post("/api/movies/import", files={"file": ("a.srt", SIMPLE_SRT.encode(), "text/plain")}, data={"language": "de"})
    assert r.status_code == 422
    # Успешный импорт + санитизация пути
    r = c.post(
        "/api/movies/import",
        files={"file": ("../../evil\\dir/My.Movie.srt", SIMPLE_SRT.encode(), "text/plain")},
        data={"language": "en"},
    )
    assert r.status_code == 201, r.text
    m = r.json()
    assert m["source_filename"] == "My.Movie.srt"
    assert m["title"] == "My.Movie"
    assert m["lines_count"] == 4
    # 409 — дубликат
    r2 = c.post("/api/movies/import", files={"file": ("b.srt", SIMPLE_SRT.encode(), "text/plain")}, data={"language": "en"})
    assert r2.status_code == 409


def test_import_vtt_and_delete_preserves_context(env):
    c = env.client
    vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nHello <v>friend</v>.\n".encode()
    r = c.post("/api/movies/import", files={"file": ("a.vtt", vtt, "text/plain")}, data={"language": "en", "title": "VTT Movie"})
    assert r.status_code == 201, r.text
    mv = r.json()
    # отмечаем просмотренным, чтобы контекст был виден в API
    mv = c.patch(f"/api/movies/{mv['id']}", json={"watched": 1}).json()
    # создаём карточку с контекстом
    line_id = c.get(f"/api/movies/{mv['id']}/script").json()["items"][0]["id"]
    res = c.post("/api/cards", json={"language": "en", "text": "friend", "movie_id": mv["id"], "context_line_id": line_id})
    assert res.status_code in (200, 201), res.text
    card = res.json()["card"]
    assert card["context_line"] == "Hello friend."
    # удаляем фильм
    assert c.delete(f"/api/movies/{mv['id']}").status_code == 204
    card2 = c.get(f"/api/cards/{card['id']}").json()
    assert card2["movie_id"] is None and card2["context_line_id"] is None
    assert card2["context_line"] == "Hello friend."


def test_movies_patch_and_list(env):
    c = env.client
    m = import_simple(c)
    r = c.patch(f"/api/movies/{m['id']}", json={"title": "Renamed", "watched": 1})
    assert r.status_code == 200 and r.json()["watched"] == 1 and r.json()["title"] == "Renamed"
    assert c.patch(f"/api/movies/{m['id']}", json={"watched": 5}).status_code == 422
    assert c.patch(f"/api/movies/{m['id']}", json={"title": "  "}).status_code == 422
    assert c.patch("/api/movies/9999", json={"title": "x"}).status_code == 404
    lst = c.get("/api/movies").json()
    assert len(lst) == 1 and lst[0]["lines_count"] == 4


# ------------------------------------------------------------------ prewatch
def test_prewatch_pagination_and_filters(env):
    c = env.client
    # 35 уникальных слов → больше одной порции по 20
    lines = []
    for i in range(1, 36):
        lines.append(f"{i}\n00:00:{i:02d},000 --> 00:00:{i:02d},500\nCoolword{i} alpha beta\n")
    # слова с цифрами в слове NLP отфильтрует (number), поэтому пишем буквами
    words = [
        "amber", "bacon", "cabin", "delta", "ember", "fable", "gable", "habit", "igloo", "joker",
        "karma", "lemon", "mango", "noble", "olive", "panda", "quota", "robin", "sable", "tiger",
        "ultra", "vivid", "whale", "xenon", "yacht", "zebra", "acorn", "bison", "cider", "dwarf",
        "eagle", "flint", "grape", "hazel", "ivory",
    ]
    lines = [
        f"{i}\n00:00:{i:02d},000 --> 00:00:{i:02d},500\n{w} alpha beta\n"
        for i, w in enumerate(words, start=1)
    ]
    srt = "\n".join(lines).encode()
    m = c.post("/api/movies/import", files={"file": ("a.srt", srt, "text/plain")}, data={"language": "en"}).json()
    p1 = c.get(f"/api/movies/{m['id']}/prewatch?offset=0&limit=20").json()
    assert p1["limit"] == 20 and len(p1["items"]) == 20 and p1["has_more"] is True
    assert all(set(it.keys()) == {"lemma", "surface_top", "frequency", "occurrences"} for it in p1["items"])
    p2 = c.get(f"/api/movies/{m['id']}/prewatch?offset=20&limit=20").json()
    assert len(p2["items"]) == 17 and p2["has_more"] is False
    assert not ({it["lemma"] for it in p1["items"]} & {it["lemma"] for it in p2["items"]})
    assert p1["total"] == 37 == len(p1["items"]) + len(p2["items"])
    # лимит вне диапазона 20–30 → 25 по умолчанию
    assert c.get(f"/api/movies/{m['id']}/prewatch?offset=0&limit=5").json()["limit"] == 25


def test_prewatch_learn_creates_card_even_without_deepl(env):
    c = env.client
    m = import_simple(c)
    pw = c.get(f"/api/movies/{m['id']}/prewatch?offset=0&limit=25").json()
    running = next(w for w in pw["items"] if w["lemma"] == "run")
    assert running["surface_top"] == "running"
    r = c.post(f"/api/movies/{m['id']}/words/run/learn")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] is True
    card = body["card"]
    assert card["card_type"] == "word"
    assert card["lemma"] == "run"
    assert card["phrase"] == "running"
    assert card["translation_status"] == "error"  # нет ключа DeepL
    assert card["translation"] is None
    assert card["context_line_id"] is not None
    assert card["context_line"] == "I am running fast."
    # Второй вызов — карточка уже существует
    r2 = c.post(f"/api/movies/{m['id']}/words/run/learn").json()
    assert r2["created"] is False and r2["card"]["id"] == card["id"]
    # слово исчезло из «До просмотра»
    pw2 = c.get(f"/api/movies/{m['id']}/prewatch?offset=0&limit=25").json()
    assert all(w["lemma"] != "run" for w in pw2["items"])
    # known_words = learning
    kw = c.get("/api/known-words?language=en").json()
    assert any(k["lemma"] == "run" and k["status"] == "learning" for k in kw)


def test_prewatch_learn_context_hidden_for_unwatched(env):
    c = env.client
    m = import_simple(c, watched=0)
    r = c.post(f"/api/movies/{m['id']}/words/run/learn").json()
    assert r["context_hidden"] is True
    assert r["card"]["context_line"] is None
    # в БД контекст сохранён
    import sqlite3

    conn = sqlite3.connect(env.settings.db_path)
    ctx = conn.execute("SELECT context_line FROM cards WHERE id = ?", (r["card"]["id"],)).fetchone()[0]
    conn.close()
    assert ctx == "I am running fast."


def test_known_words_endpoints(env):
    c = env.client
    m = import_simple(c)
    r = c.post(f"/api/movies/{m['id']}/words/today/known").json()
    assert r["status"] == "known" and r["lemma"] == "today"
    kw = c.get("/api/known-words?language=en&status=known").json()
    assert kw and kw[0]["lemma"] == "today"
    r = c.patch("/api/known-words/en/today", json={"status": "learning"}).json()
    assert r["status"] == "learning"
    assert c.patch("/api/known-words/en/nope", json={"status": "known"}).status_code == 404
    assert c.patch("/api/known-words/en/today", json={"status": "bad"}).status_code == 422
    assert c.delete("/api/known-words/en/today").status_code == 204
    assert c.delete("/api/known-words/en/today").status_code == 404
    # слово снова доступно в «До просмотра»
    pw = c.get(f"/api/movies/{m['id']}/prewatch?offset=0&limit=25").json()
    assert any(w["lemma"] == "today" for w in pw["items"])


# ------------------------------------------------------------------ identity
def test_identity_forms_and_phrases(env):
    c = env.client
    srt = (
        "1\n00:00:01,000 --> 00:00:03,000\nI run every day.\n\n"
        "2\n00:00:03,200 --> 00:00:05,000\nHe runs fast.\n\n"
        "3\n00:00:05,200 --> 00:00:07,000\nShe is running now.\n\n"
        "4\n00:00:07,200 --> 00:00:09,000\nDon't stop.\n\n"
        "5\n00:00:09,200 --> 00:00:11,000\nDo stop.\n\n"
        "6\n00:00:11,200 --> 00:00:13,000\nRun into the woods.\n"
    ).encode()
    m = c.post("/api/movies/import", files={"file": ("a.srt", srt, "text/plain")}, data={"language": "en"}).json()
    ids = [ln["id"] for ln in c.get(f"/api/movies/{m['id']}/script").json()["items"]]

    r1 = c.post("/api/cards", json={"language": "en", "text": "run", "movie_id": m["id"], "context_line_id": ids[0]})
    assert r1.status_code == 201 and r1.json()["created"] is True
    card_run = r1.json()["card"]
    # runs → та же карточка, phrase не меняется
    r2 = c.post("/api/cards", json={"language": "en", "text": "runs", "movie_id": m["id"], "context_line_id": ids[1]})
    assert r2.status_code == 200 and r2.json()["created"] is False
    assert r2.json()["card"]["id"] == card_run["id"]
    assert r2.json()["card"]["phrase"] == "run"
    # running → та же
    r3 = c.post("/api/cards", json={"language": "en", "text": "running", "movie_id": m["id"], "context_line_id": ids[2]})
    assert r3.status_code == 200 and r3.json()["card"]["id"] == card_run["id"]

    # сокращения ≠ основа
    r_dont = c.post("/api/cards", json={"language": "en", "text": "don't", "movie_id": m["id"], "context_line_id": ids[3]}).json()
    r_do = c.post("/api/cards", json={"language": "en", "text": "do", "movie_id": m["id"], "context_line_id": ids[4]}).json()
    assert r_dont["card"]["id"] != r_do["card"]["id"]
    assert r_dont["card"]["lemma"] == "don't"
    assert r_do["card"]["lemma"] == "do"

    # фраза — отдельная карточка
    r_ph = c.post("/api/cards", json={"language": "en", "text": "run into", "movie_id": m["id"], "context_line_id": ids[5]})
    assert r_ph.status_code == 201
    ph = r_ph.json()["card"]
    assert ph["card_type"] == "phrase" and ph["lemma"] is None and ph["phrase_norm"] == "run into"
    assert ph["id"] != card_run["id"]
    # «run into» не ломает word-карточку run


def test_phrase_repeat_fills_empty_context_and_retire(env):
    c = env.client
    m = import_simple(c)
    ids = [ln["id"] for ln in c.get(f"/api/movies/{m['id']}/script").json()["items"]]
    # добавляем фразу без контекста (movie_id=None, context_line_id=None)
    r1 = c.post("/api/cards", json={"language": "en", "text": "running fast"}).json()
    assert r1["created"] is True
    ph_id = r1["card"]["id"]
    assert r1["card"]["context_line"] is None
    # повторно с контекстом
    r2 = c.post("/api/cards", json={"language": "en", "text": "Running  fast!", "movie_id": m["id"], "context_line_id": ids[2]}).json()
    assert r2["created"] is False and r2["context_filled"] is True
    assert r2["card"]["id"] == ph_id
    assert r2["card"]["phrase"] == "running fast"
    assert r2["card"]["context_line"] == "I am running fast."
    # повторно — контекст уже есть
    r3 = c.post("/api/cards", json={"language": "en", "text": "running fast", "movie_id": m["id"], "context_line_id": ids[3]}).json()
    assert r3["context_filled"] is False and r3["card"]["context_line"] == "I am running fast."

    # retire фразы не трогает known_words
    before_kw = c.get("/api/known-words?language=en").json()
    r = c.patch(f"/api/cards/{ph_id}", json={"retire": True})
    assert r.status_code == 200 and r.json()["deleted"] is True
    assert c.get("/api/known-words?language=en").json() == before_kw
    assert len(c.get(f"/api/cards?q=running%20fast").json()["items"]) == 0


def test_known_learning_switches_to_learning_when_added(env):
    c = env.client
    m = import_simple(c)
    c.post(f"/api/movies/{m['id']}/words/running/known")  # known для word_key run
    assert any(k["lemma"] == "run" and k["status"] == "known" for k in c.get("/api/known-words?language=en").json())
    r = c.post("/api/cards", json={"language": "en", "text": "running"}).json()
    assert r["created"] is True
    assert any(k["lemma"] == "run" and k["status"] == "learning" for k in c.get("/api/known-words?language=en").json())


def test_delete_word_card_removes_only_learning(env):
    c = env.client
    # карточка со статусом learning
    r = c.post("/api/cards", json={"language": "en", "text": "running"}).json()
    cid = r["card"]["id"]
    # вручную создаём learning
    import sqlite3

    conn = sqlite3.connect(env.settings.db_path)
    conn.execute("INSERT INTO known_words (language, lemma, status) VALUES ('en', 'run', 'learning')")
    conn.commit()
    assert c.delete(f"/api/cards/{cid}").status_code == 204
    left = conn.execute("SELECT * FROM known_words WHERE language='en' AND lemma='run'").fetchall()
    assert left == []
    # теперь статус known — не трогается
    conn.execute("INSERT INTO known_words (language, lemma, status) VALUES ('en', 'run', 'known')")
    conn.commit()
    r2 = c.post("/api/cards", json={"language": "en", "text": "runs"}).json()
    # при добавлении known переключился на learning, удаление уберёт запись
    c.delete(f"/api/cards/{r2['card']['id']}")
    assert conn.execute("SELECT status FROM known_words WHERE language='en' AND lemma='run'").fetchone() is None
    # а если карточку удалили, но статус known (retire-сценарий) — запись остаётся
    conn.execute("INSERT OR REPLACE INTO known_words (language, lemma, status) VALUES ('en', 'run', 'known')")
    conn.commit()
    r3 = c.post("/api/cards", json={"language": "en", "text": "run"}).json()
    cid3 = r3["card"]["id"]
    assert c.patch(f"/api/cards/{cid3}", json={"retire": True}).status_code == 200
    assert conn.execute("SELECT status FROM known_words WHERE language='en' AND lemma='run'").fetchone()[0] == "known"
    conn.close()


def test_card_management_translation_and_reset(env):
    c = env.client
    r = c.post("/api/cards", json={"language": "en", "text": "running"}).json()
    card = r["card"]
    assert card["translation_status"] == "error"  # без ключа
    # ручная правка
    r = c.patch(f"/api/cards/{card['id']}", json={"translation": "бег"}).json()
    c2 = r["card"]
    assert c2["translation"] == "бег" and c2["translation_status"] == "ok" and c2["revision"] == card["revision"] + 1
    # пустой перевод запрещён
    assert c.patch(f"/api/cards/{card['id']}", json={"translation": "  "}).status_code == 422
    # кеш не изменился
    import sqlite3

    conn = sqlite3.connect(env.settings.db_path)
    assert conn.execute("SELECT COUNT(*) FROM translation_cache").fetchone()[0] == 0
    conn.close()
    # список с фильтрами
    lst = c.get("/api/cards?language=en&translation_status=ok").json()
    assert lst["total"] == 1 and lst["items"][0]["id"] == card["id"]
    assert c.get("/api/cards?q=бег").json()["total"] == 1
    assert c.get("/api/cards?q=nothing").json()["total"] == 0
    # сброс
    c.patch(f"/api/cards/{card['id']}", json={"translation": "бег2"})
    before_reset = c.get(f"/api/cards/{card['id']}").json()
    r = c.post(f"/api/cards/{card['id']}/reset").json()
    c3 = r["card"]
    assert c3["state"] == "new" and c3["learning_step"] == 0 and c3["repetitions"] == 0
    assert c3["interval_days"] == 0 and c3["ease_factor"] == 2.5 and c3["lapses"] == 0
    assert c3["last_reviewed_at"] is None
    assert c3["revision"] == before_reset["revision"] + 1


def test_translate_endpoint_without_key(env):
    c = env.client
    m = import_simple(c)
    r = c.post("/api/cards", json={"language": "en", "text": "running", "movie_id": m["id"]}).json()
    cid = r["card"]["id"]
    assert r["card"]["translation_status"] == "error"
    r2 = c.post(f"/api/cards/{cid}/translate").json()
    assert r2["card"]["translation_status"] == "error"
    assert r2["card"]["translation_error"] == "no_api_key"
    # /api/translate без ключа
    tr = c.post("/api/translate", json={"source_lang": "en", "text": "Hello", "context": "Hello there"}).json()
    assert tr["status"] == "error" and tr["error_code"] == "no_api_key"
    # пустой текст
    assert c.post("/api/translate", json={"source_lang": "en", "text": "  "}).status_code == 422
