"""Тесты сессии повторения, оптимистичной блокировки, лимита на язык и статистики (§5, п.4, 8, 9)."""
from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

import httpx
import pytest

from conftest import FakeClock, import_simple
from app.srs import due_after_days


# ------------------------------------------------------------------ helpers
def mk_movies(env, specs):
    """specs: [(language, title, srt_text)] — импорт фильмов с разными хешами."""
    for lang, title, srt in specs:
        r = env.client.post(
            "/api/movies/import",
            files={"file": (f"{title}.srt", srt.encode("utf-8"), "text/plain")},
            data={"language": lang, "title": title},
        )
        assert r.status_code == 201, r.text


def srt_lines(lines):
    n = len(lines)
    return "".join(
        f"{i + 1}\n00:00:{i * 2:02d},000 --> 00:00:{i * 2 + 1:02d},000\n{text}\n\n"
        for i, text in enumerate(lines)
    )


ES_SRT = srt_lines(["El perro corre.", "La casa grande.", "Comer manzana."])


def new_card(env, language="en", text="running", movie_id=None, context_line_id=None):
    body = {"language": language, "text": text}
    if movie_id is not None:
        body["movie_id"] = movie_id
    if context_line_id is not None:
        body["context_line_id"] = context_line_id
    r = env.client.post("/api/cards", json=body)
    assert r.status_code in (200, 201), r.text
    return r.json()["card"]


def rate(env, card, rating, state_before=None, expected_revision=None):
    return env.client.post(
        f"/api/review/{card['id']}/rate",
        json={
            "rating": rating,
            "state_before": card["state"] if state_before is None else state_before,
            "expected_revision": card["revision"] if expected_revision is None else expected_revision,
        },
    )


def logs_count(env):
    conn = sqlite3.connect(env.settings.db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM review_logs").fetchone()[0]
    finally:
        conn.close()


def db_card(env, card_id):
    conn = sqlite3.connect(env.settings.db_path)
    conn.row_factory = sqlite3.Row
    try:
        return dict(conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone())
    finally:
        conn.close()


def set_next(env, card_id, next_review_at):
    conn = sqlite3.connect(env.settings.db_path)
    conn.execute("UPDATE cards SET next_review_at = ? WHERE id = ?", (next_review_at, card_id))
    conn.commit()
    conn.close()


# ------------------------------------------------------------------ базовая оценка
def test_review_next_then_rate_happy_path(env):
    c = env.client
    card = new_card(env)
    nxt = c.get("/api/review/next?language=en").json()
    assert nxt["status"] == "card"
    assert nxt["card"]["id"] == card["id"]
    assert nxt["card"]["state"] == "new" and nxt["card"]["revision"] == 0
    assert nxt["limits"] == {"new_done": 0, "new_limit": 20, "due_left": 0}
    r = rate(env, nxt["card"], 4)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["card"]["state"] == "review"
    assert body["card"]["interval_days"] == 4
    assert body["card"]["revision"] == 1
    assert body["limits"]["new_done"] == 1
    # rating 4 → review через 4 дня: в очереди осталась будущая карточка → waiting
    assert body["next"]["status"] == "waiting"
    assert logs_count(env) == 1
    # Проверка next_review_at с учётом 04:00 (12:00Z → учебный день сегодня, +4 дня 04:00Z)
    expected = due_after_days(env.clock.now, 4, env.settings.tz)
    assert body["next_review_at"] == expected
    assert db_card(env, card["id"])["revision"] == 1


# ------------------------------------------------------------------ 409 stale_card
def test_double_rate_same_payload_409_no_second_log(env):
    c = env.client
    card = new_card(env)
    nxt = c.get("/api/review/next?language=en").json()["card"]
    r1 = rate(env, nxt, 3)
    assert r1.status_code == 200
    # Повторная отправка того же запроса (даже в ту же секунду) → 409 stale_card
    r2 = rate(env, nxt, 3)
    assert r2.status_code == 409
    err = r2.json()
    assert err["error_code"] == "stale_card"
    assert err["current_card"]["revision"] == 1 and err["current_card"]["state"] == "learning"
    assert logs_count(env) == 1
    assert db_card(env, card["id"])["revision"] == 1


def test_stale_revision_after_reset_and_translation_edit(env):
    c = env.client
    card = new_card(env)
    nxt = c.get("/api/review/next?language=en").json()["card"]
    # ручная правка перевода увеличивает revision
    r = c.patch(f"/api/cards/{card['id']}", json={"translation": "бег"})
    assert r.status_code == 200 and r.json()["card"]["revision"] == 1
    r = rate(env, nxt, 3)  # старый revision=0
    assert r.status_code == 409 and r.json()["error_code"] == "stale_card"
    assert logs_count(env) == 0
    # берём актуальную карточку
    cur = c.get("/api/review/next?language=en").json()["card"]
    assert cur["revision"] == 1
    # сброс прогресса увеличивает revision
    r = c.post(f"/api/cards/{card['id']}/reset")
    assert r.status_code == 200 and r.json()["card"]["revision"] == 2
    r = rate(env, cur, 3)
    assert r.status_code == 409 and r.json()["error_code"] == "stale_card"
    assert logs_count(env) == 0
    # оценка с актуальным revision работает
    cur = c.get("/api/review/next?language=en").json()["card"]
    assert cur["revision"] == 2
    assert rate(env, cur, 3).status_code == 200
    assert logs_count(env) == 1


def test_rate_unknown_card_and_bad_rating(env):
    c = env.client
    card = new_card(env)
    r = c.post("/api/review/99999/rate", json={"rating": 3, "state_before": "new", "expected_revision": 0})
    assert r.status_code == 404
    r = c.post(f"/api/review/{card['id']}/rate", json={"rating": 5, "state_before": "new", "expected_revision": 0})
    assert r.status_code == 422
    r = c.post(f"/api/review/{card['id']}/rate", json={"rating": 3, "state_before": "review", "expected_revision": 0})
    assert r.status_code == 409 and r.json()["error_code"] == "stale_card"
    r = c.post(f"/api/review/{card['id']}/rate", json={"state_before": "new"})
    assert r.status_code == 422
    assert logs_count(env) == 0


# ------------------------------------------------------------------ лимит на язык
def test_new_limit_per_language_and_404_409(env):
    e = env
    c = e.client
    import dataclasses

    e.state.settings = dataclasses.replace(e.state.settings, max_new_per_day=2)
    en_cards = [new_card(e, "en", f"{w}ing") for w in ("run", "walk", "jump")]
    assert len({c["id"] for c in en_cards}) == 3
    for word in ("perro", "gato"):
        new_card(e, "es", word)
    # EN: две новые оценки (Хорошо → learning, срок через 10 минут)
    for _ in range(2):
        card = c.get("/api/review/next?language=en").json()["card"]
        body = rate(e, card, 3).json()
        assert body["limits"]["new_done"] <= 2
    assert body["limits"]["new_done"] == 2 and body["limits"]["new_limit"] == 2
    # Третья новая карточка EN больше не выдаётся; на сейчас всё (learning через 10 мин)
    nxt = c.get("/api/review/next?language=en").json()
    assert nxt["status"] == "waiting" and nxt["next_in_minutes"] == 10
    assert nxt["limits"]["new_done"] == 2 and nxt["limits"]["new_limit"] == 2
    # ES не затронут: лимит свой
    nxt_es = c.get("/api/review/next?language=es").json()
    assert nxt_es["status"] == "card" and nxt_es["card"]["language"] == "es"
    assert nxt_es["limits"]["new_done"] == 0
    # Оценка new сверх лимита (карточка уже на клиенте) → 409 new_limit_reached
    third = c.get("/api/cards?language=en&state=new").json()["items"][0]
    r = c.post(
        f"/api/review/{third['id']}/rate",
        json={"rating": 3, "state_before": "new", "expected_revision": third["revision"]},
    )
    assert r.status_code == 409 and r.json()["error_code"] == "new_limit_reached"
    assert r.json()["current_card"]["id"] == third["id"]
    assert db_card(e, third["id"])["state"] == "new"
    logs_before = logs_count(e)
    # ES: две новые — лимит исчерпан, EN-логи не помешали
    for _ in range(2):
        card = c.get("/api/review/next?language=es").json()["card"]
        assert card["language"] == "es"
        assert rate(e, card, 3).status_code == 200
    # ES: обе learning впереди → waiting
    assert c.get("/api/review/next?language=es").json()["status"] == "waiting"
    assert logs_count(e) == logs_before + 2
    # EN-оценка карточки в состоянии learning проходит, несмотря на лимит новых
    learning = c.get("/api/cards?language=en&state=learning").json()["items"][0]
    set_next(e, learning["id"], "2020-01-01T00:00:00Z")
    cur = c.get("/api/review/next?language=en").json()["card"]
    assert cur["id"] == learning["id"] and cur["state"] == "learning"
    r = rate(e, cur, 4)
    assert r.status_code == 200
    # Удаляем все EN-карточки кроме третьей new: новых больше нельзя, просроченных нет → done
    for row in c.get("/api/cards?language=en").json()["items"]:
        if row["id"] != third["id"]:
            assert c.delete(f"/api/cards/{row['id']}").status_code == 204
    nxt = c.get("/api/review/next?language=en").json()
    assert nxt["status"] == "done" and nxt["new_limit_reached"] is True
    assert logs_count(e) >= 4  # review_logs сохраняются после удаления карточек


def test_new_limit_resets_at_4am_and_per_study_day(env):
    c = env.client
    env.clock.set("2026-01-15T03:00:00Z")  # учебный день 2026-01-14 (до 04:00)
    import dataclasses

    env.state.settings = dataclasses.replace(env.state.settings, max_new_per_day=1)
    new_card(env, "en", "running")
    new_card(env, "en", "walking")
    cur = c.get("/api/review/next?language=en").json()["card"]
    assert rate(env, cur, 4).status_code == 200  # review через 4 дня
    # всё ещё тот же учебный день (03:59) — лимит исчерпан
    env.clock.set("2026-01-15T03:59:00Z")
    nxt = c.get("/api/review/next?language=en").json()
    assert nxt["status"] == "waiting" and nxt["limits"]["new_done"] == 1
    # 04:00 — новый учебный день, лимит снова доступен
    env.clock.set("2026-01-15T04:00:00Z")
    nxt = c.get("/api/review/next?language=en").json()
    assert nxt["status"] == "card" and nxt["limits"]["new_done"] == 0


def test_reset_card_consumes_limit_again_and_logs_preserved(env):
    c = env.client
    import dataclasses

    env.state.settings = dataclasses.replace(env.state.settings, max_new_per_day=1)
    card = new_card(env, "en", "running")
    new_card(env, "en", "walking")
    nxt = c.get("/api/review/next?language=en").json()["card"]
    assert rate(env, nxt, 4).status_code == 200
    assert c.get("/api/review/next?language=en").json()["status"] == "waiting"
    # сброс прогресса: карточка снова new, но review_logs сохранены → лимит всё ещё израсходован
    r = c.post(f"/api/cards/{card['id']}/reset")
    assert r.status_code == 200
    c2 = r.json()["card"]
    assert c2["state"] == "new" and c2["revision"] == 2
    assert logs_count(env) == 1
    nxt = c.get("/api/review/next?language=en").json()
    assert nxt["status"] == "done" and nxt["new_limit_reached"] is True
    assert nxt["limits"]["new_done"] == 1
    # а rate по сброшенной карточке упирается в лимит
    r = rate(env, c2, 3)
    assert r.status_code == 409 and r.json()["error_code"] == "new_limit_reached"
    assert logs_count(env) == 1


def test_delete_card_preserves_review_logs(env):
    c = env.client
    card = new_card(env, "en", "running")
    nxt = c.get("/api/review/next?language=en").json()["card"]
    assert rate(env, nxt, 3).status_code == 200
    assert c.delete(f"/api/cards/{card['id']}").status_code == 204
    assert logs_count(env) == 1
    conn = sqlite3.connect(env.settings.db_path)
    row = conn.execute("SELECT card_id, language, rating, state_before FROM review_logs").fetchone()
    conn.close()
    assert row == (None, "en", 3, "new")
    stats = c.get("/api/stats").json()
    assert stats["reviews_today"]["total"] == 1 and stats["reviews_today"]["en"] == 1
    assert stats["new_today"]["en"]["done"] == 1


# ------------------------------------------------------------------ порядок очереди
def test_queue_order_learning_relearning_review_new(env):
    c = env.client
    import dataclasses

    env.state.settings = dataclasses.replace(env.state.settings, max_new_per_day=50)
    ids = {}
    # new-карточка (создана первой, чтобы проверить приоритет due над new)
    ids["new"] = new_card(env, "en", "running")["id"]
    ids["review"] = new_card(env, "en", "walking")["id"]
    ids["relearning"] = new_card(env, "en", "jumping")["id"]
    ids["learning"] = new_card(env, "en", "swimming")["id"]
    conn = sqlite3.connect(env.settings.db_path)
    conn.execute("UPDATE cards SET state='review', next_review_at='2026-01-14T10:00:00Z' WHERE id=?", (ids["review"],))
    conn.execute("UPDATE cards SET state='relearning', next_review_at='2026-01-15T11:50:00Z' WHERE id=?", (ids["relearning"],))
    conn.execute("UPDATE cards SET state='learning', next_review_at='2026-01-15T11:40:00Z' WHERE id=?", (ids["learning"],))
    conn.commit()
    conn.close()
    order = []
    for _ in range(4):
        nxt = c.get("/api/review/next?language=en").json()
        assert nxt["status"] == "card", nxt
        order.append(nxt["card"]["id"])
        # «выдёргиваем» карточку из очереди, отодвигая срок далеко вперёд
        set_next(env, nxt["card"]["id"], "2030-01-01T00:00:00Z")
    assert order == [ids["learning"], ids["relearning"], ids["review"], ids["new"]]
    # два просроченных learning: сначала самый старый
    a = new_card(env, "en", "amber")["id"]
    b = new_card(env, "en", "bison")["id"]
    conn = sqlite3.connect(env.settings.db_path)
    conn.execute("UPDATE cards SET state='learning', next_review_at='2026-01-15T11:30:00Z' WHERE id=?", (a,))
    conn.execute("UPDATE cards SET state='learning', next_review_at='2026-01-15T11:00:00Z' WHERE id=?", (b,))
    conn.commit()
    conn.close()
    assert c.get("/api/review/next?language=en").json()["card"]["id"] == b
    set_next(env, b, "2030-01-01T00:00:00Z")
    assert c.get("/api/review/next?language=en").json()["card"]["id"] == a


def test_languages_do_not_mix(env):
    c = env.client
    en = new_card(env, "en", "running")
    es = new_card(env, "es", "perro")
    for _ in range(3):
        nxt = c.get("/api/review/next?language=es").json()
        assert nxt["status"] == "card" and nxt["card"]["language"] == "es" and nxt["card"]["id"] == es["id"]
    nxt = c.get("/api/review/next?language=en").json()
    assert nxt["card"]["id"] == en["id"]
    assert c.get("/api/review/next?language=de").status_code == 422


# ------------------------------------------------------------------ waiting / early
def test_waiting_screen_and_early_only_within_30_minutes(env):
    c = env.client
    card = new_card(env, "en", "running")
    nxt = c.get("/api/review/next?language=en").json()["card"]
    body = rate(env, nxt, 3).json()
    # rating 3 из new → learning, шаг 1, через 10 минут
    assert body["next"]["status"] == "waiting" and body["next"]["next_in_minutes"] == 10
    assert body["card"]["state"] == "learning" and body["card"]["interval_days"] == 0

    # Сразу после оценки: waiting 10 мин, early_available=true; early=1 выдаёт карточку
    nxt = c.get("/api/review/next?language=en").json()
    assert nxt["status"] == "waiting" and nxt["next_in_minutes"] == 10 and nxt["card_id"] == card["id"]
    assert nxt["early_available"] is True
    early = c.get("/api/review/next?language=en&early=1").json()
    assert early["status"] == "card" and early["card"]["id"] == card["id"] and early["early"] is True

    # Через 5 минут (осталось 5) — всё ещё waiting; early=1 работает
    env.clock.advance(minutes=5)
    nxt = c.get("/api/review/next?language=en").json()
    assert nxt["status"] == "waiting" and nxt["next_in_minutes"] == 5 and nxt["early_available"] is True
    early = c.get("/api/review/next?language=en&early=1").json()
    assert early["status"] == "card" and early["early"] is True
    # early=1 не выдаёт карточку со сроком > 30 мин
    set_next(env, card["id"], "2026-01-15T14:00:00Z")  # +115 минут от 12:05
    nxt = c.get("/api/review/next?language=en").json()
    assert nxt["status"] == "waiting" and nxt["next_in_minutes"] == 115 and nxt["early_available"] is False
    early = c.get("/api/review/next?language=en&early=1").json()
    assert early["status"] == "waiting" and early["early_available"] is False
    assert "card" not in early
    assert "card_id" not in early
    # ровно 30 минут — граница включительна
    set_next(env, card["id"], "2026-01-15T12:35:00Z")
    assert c.get("/api/review/next?language=en&early=1").json()["status"] == "card"
    # 31 минута — уже нет
    set_next(env, card["id"], "2026-01-15T12:36:00Z")
    assert c.get("/api/review/next?language=en&early=1").json()["status"] == "waiting"
    assert c.get("/api/review/next?language=en").json()["status"] == "waiting"


def test_due_review_card_appears_after_due_time(env):
    c = env.client
    card = new_card(env, "en", "running")
    nxt = c.get("/api/review/next?language=en").json()["card"]
    body = rate(env, nxt, 4).json()
    assert body["card"]["state"] == "review" and body["card"]["interval_days"] == 4
    set_next(env, card["id"], "2026-01-15T11:00:00Z")  # просрочена
    cur = c.get("/api/review/next?language=en").json()["card"]
    assert cur["id"] == card["id"] and cur["state"] == "review"
    body = rate(env, cur, 1).json()
    assert body["card"]["state"] == "relearning" and body["card"]["lapses"] == 1
    assert body["next_review_at"] == "2026-01-15T12:10:00Z"
    # в очереди снова waiting (через 10 минут), early доступен
    nxt = c.get("/api/review/next?language=en").json()
    assert nxt["status"] == "waiting" and nxt["next_in_minutes"] == 10


def test_done_when_no_cards(env):
    c = env.client
    nxt = c.get("/api/review/next?language=en").json()
    assert nxt["status"] == "done" and nxt["new_limit_reached"] is False
    assert nxt["limits"] == {"new_done": 0, "new_limit": 20, "due_left": 0}


# ------------------------------------------------------------------ статистика
def test_stats_counts_streak_retention_and_4am_boundary(env):
    c = env.client
    import dataclasses

    env.state.settings = dataclasses.replace(env.state.settings, max_new_per_day=50)
    # 3 дня назад — 1 повтор (en), 2 дня назад — 1 повтор (es), вчера — 0, сегодня — 2 (en new + es)
    env.clock.set("2026-01-12T10:00:00Z")
    k1 = new_card(env, "en", "running")["id"]
    c1 = c.get("/api/review/next?language=en").json()["card"]
    assert c1["id"] == k1
    assert rate(env, c1, 4).status_code == 200  # review, срок через 4 дня (16-е 04:00)
    env.clock.set("2026-01-13T10:00:00Z")
    c2 = new_card(env, "es", "perro")["id"]
    es1 = c.get("/api/review/next?language=es").json()["card"]
    assert es1["id"] == c2
    assert rate(env, es1, 4).status_code == 200  # review, срок 17-е 04:00
    # пропускаем 14 января; 15 января 03:30 (учебный день 14-го!) — повтор en
    env.clock.set("2026-01-15T03:30:00Z")
    c3 = new_card(env, "en", "walking")["id"]
    en2 = c.get("/api/review/next?language=en").json()["card"]
    assert en2["id"] == c3
    assert rate(env, en2, 4).status_code == 200
    # 04:10 того же дня — новый учебный день (15-е): ещё один en new (Хорошо)
    env.clock.set("2026-01-15T04:10:00Z")
    c4 = new_card(env, "en", "jumping")["id"]
    en3 = c.get("/api/review/next?language=en").json()["card"]
    assert en3["id"] == c4
    assert rate(env, en3, 3).status_code == 200
    # 12:00 — добавляем ещё es new? нет: смотрим статистику на 04:30
    env.clock.set("2026-01-15T04:30:00Z")
    s = c.get("/api/stats").json()
    # Учебный день 15-го (04:00 15-го → 04:00 16-го): один повтор en (c4).
    assert s["reviews_today"] == {"total": 1, "en": 1, "es": 0}
    assert s["new_today"]["en"] == {"done": 1, "limit": 50, "remaining": 49}
    assert s["new_today"]["es"] == {"done": 0, "limit": 50, "remaining": 50}
    # Учебные дни с повторами: 12 (en), 13 (es), 14 (en, из 03:30 15-го), 15 (en).
    # День 14-го не пустой благодаря повторам в 03:30 → streak = 4 (12,13,14,15)
    assert s["streak_days"] == 4
    # retention за 30 учебных дней: 4 повтора, все rating>=3 (3,4,4,3) → 1.0
    assert s["retention_30d"] == pytest.approx(1.0)
    assert s["retention_30d_counts"] == {"good": 4, "total": 4}
    assert s["translation_cache_size"] == 0
    assert s["translation_not_ok"] == 4
    assert s["cards_total"] == 4
    assert s["card_audio_pending"] == {"phrase": 0, "context": 0}


def test_stats_streak_counts_today_or_yesterday_only(env):
    c = env.client
    card = new_card(env, "en", "running")
    nxt = c.get("/api/review/next?language=en").json()["card"]
    assert rate(env, nxt, 3).status_code == 200
    # Переносим лог на 2 дня назад → сегодня 0, вчера 0 → streak 1 (позавчера? нет: streak заканчивается вчера)
    conn = sqlite3.connect(env.settings.db_path)
    conn.execute("UPDATE review_logs SET reviewed_at = '2026-01-13T10:00:00Z'")
    conn.commit()
    conn.close()
    s = c.get("/api/stats").json()
    assert s["streak_days"] == 0
    # вчерашний лог → streak 1
    conn = sqlite3.connect(env.settings.db_path)
    conn.execute("UPDATE review_logs SET reviewed_at = '2026-01-14T10:00:00Z'")
    conn.commit()
    conn.close()
    assert c.get("/api/stats").json()["streak_days"] == 1
    # 3 дня назад → снова 0
    conn = sqlite3.connect(env.settings.db_path)
    conn.execute("UPDATE review_logs SET reviewed_at = '2026-01-12T10:00:00Z'")
    conn.commit()
    conn.close()
    assert c.get("/api/stats").json()["streak_days"] == 0


def test_stats_retention_only_last_30_study_days(env):
    c = env.client
    card = new_card(env, "en", "running")
    nxt = c.get("/api/review/next?language=en").json()["card"]
    assert rate(env, nxt, 1).status_code == 200  # плохая оценка
    conn = sqlite3.connect(env.settings.db_path)
    # 35 учебных дней назад — вне окна; 10 дней назад — внутри
    conn.execute(
        "INSERT INTO review_logs (card_id, language, rating, state_before, interval_days_after, reviewed_at) "
        "VALUES (?, 'en', 1, 'review', 1, '2025-12-10T10:00:00Z')",
        (card["id"],),
    )
    conn.execute(
        "INSERT INTO review_logs (card_id, language, rating, state_before, interval_days_after, reviewed_at) "
        "VALUES (?, 'es', 4, 'review', 1, '2026-01-05T10:00:00Z')",
        (card["id"],),
    )
    conn.commit()
    conn.close()
    s = c.get("/api/stats").json()
    assert s["retention_30d_counts"] == {"good": 1, "total": 2}
    assert s["retention_30d"] == pytest.approx(0.5)
    assert s["reviews_today"]["total"] == 1


def test_stats_pending_audio_by_kind(env):
    c = env.client
    import dataclasses

    m = import_simple(c)
    line_id = c.get(f"/api/movies/{m['id']}/script").json()["items"][2]["id"]
    cards = [
        new_card(env, "en", "running", m["id"], line_id),
        new_card(env, "en", "walking", m["id"], line_id),
    ]
    env.tts.delay = 0.4
    for card in cards:
        assert c.post(f"/api/cards/{card['id']}/audio", json={"kind": "phrase"}).status_code == 202
    assert c.post(f"/api/cards/{cards[0]['id']}/audio", json={"kind": "context"}).status_code == 202
    s = c.get("/api/stats").json()
    assert s["card_audio_pending"]["phrase"] == 2
    assert s["card_audio_pending"]["context"] == 1
    # ждём завершения всех фоновых задач
    import time

    deadline = time.time() + 8
    while time.time() < deadline and env.state.tts_inflight:
        time.sleep(0.05)
    time.sleep(0.1)
    s = c.get("/api/stats").json()
    assert s["card_audio_pending"] == {"phrase": 0, "context": 0}


def test_stats_deepl_quota_from_usage_cache(env):
    """GET /api/stats читает usage через DeepL-клиент и отдаёт quota."""

    class UsageTransport(httpx.AsyncBaseTransport):
        def __init__(self):
            self.usage_calls = 0

        async def handle_async_request(self, request):
            if request.url.path == "/v2/usage":
                self.usage_calls += 1
                return httpx.Response(200, json={"character_count": 1000, "character_limit": 500000})
            return httpx.Response(404, json={})

    tr = UsageTransport()
    env.state.settings = __import__("dataclasses").replace(env.state.settings, deepl_api_key="test-key:fx")
    env.state.deepl._settings = env.state.settings
    env.state.deepl._transport = tr
    c = env.client
    s = c.get("/api/stats").json()
    assert s["deepl_quota"]["character_count"] == 1000
    assert s["deepl_quota"]["character_limit"] == 500000
    assert s["deepl_quota"]["remaining"] == 499000
    # повторный запрос в пределах TTL — из кеша
    c.get("/api/stats")
    assert tr.usage_calls == 1
