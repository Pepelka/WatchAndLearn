"""Тесты SRS, границы 04:00 и статистики (§5, п.4, 9)."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.srs import (
    SrsCard,
    apply_rating,
    due_after_days,
    format_utc,
    round_half_up,
    study_day_bounds_utc,
)


TZ = ZoneInfo("UTC")


def dt(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


# ------------------------------------------------------------------ округление
def test_round_half_up():
    assert round_half_up(0.5) == 1
    assert round_half_up(1.5) == 2
    assert round_half_up(2.5) == 3
    assert round_half_up(2.499) == 2
    assert round_half_up(3.5) == 4


# ------------------------------------------------------------------ 04:00
def test_study_day_before_and_after_4am():
    # 03:59 UTC относится к прошлому учебному дню, 04:00 — к новому.
    before = dt("2026-01-15T03:59:00Z")
    after = dt("2026-01-15T04:00:00Z")
    s1, e1 = study_day_bounds_utc(before, TZ)
    s2, e2 = study_day_bounds_utc(after, TZ)
    assert format_utc(s1) == "2026-01-14T04:00:00Z"
    assert format_utc(e1) == "2026-01-15T04:00:00Z"
    assert format_utc(s2) == "2026-01-15T04:00:00Z"
    assert format_utc(e2) == "2026-01-16T04:00:00Z"


def test_due_after_days_0330_example():
    # Вторник 03:00 → study_day = понедельник → +1 день = вторник 04:00.
    now = dt("2026-01-13T03:00:00Z")  # Tuesday
    assert due_after_days(now, 1, TZ) == "2026-01-13T04:00:00Z"
    assert due_after_days(now, 4, TZ) == "2026-01-16T04:00:00Z"


def test_timezone_local_boundary():
    tz = ZoneInfo("Europe/Berlin")  # UTC+1 зимой
    # 02:59 UTC = 03:59 Berlin → прошлый учебный день
    # 03:00 UTC = 04:00 Berlin → новый учебный день
    before = dt("2026-01-15T02:59:00Z")
    after = dt("2026-01-15T03:00:00Z")
    s1, _ = study_day_bounds_utc(before, tz)
    s2, _ = study_day_bounds_utc(after, tz)
    assert format_utc(s1) == "2026-01-14T03:00:00Z"
    assert format_utc(s2) == "2026-01-15T03:00:00Z"


# ------------------------------------------------------------------ таблица переходов
NOW = dt("2026-01-15T12:00:00Z")


def card(state, step=0, reps=0, ivl=0, ease=2.5, lapses=0):
    return SrsCard(state, step, reps, ivl, ease, lapses)


def test_new_transitions():
    r1 = apply_rating(card("new"), 1, NOW, TZ)
    assert (r1.state, r1.learning_step, r1.repetitions, r1.interval_days) == ("learning", 0, 0, 0)
    assert r1.next_review_at == "2026-01-15T12:01:00Z"

    r2 = apply_rating(card("new"), 2, NOW, TZ)
    assert (r2.state, r2.learning_step, r2.interval_days) == ("learning", 0, 0)
    assert r2.next_review_at == "2026-01-15T12:05:00Z"

    r3 = apply_rating(card("new"), 3, NOW, TZ)
    assert (r3.state, r3.learning_step, r3.repetitions, r3.interval_days) == ("learning", 1, 0, 0)
    assert r3.next_review_at == "2026-01-15T12:10:00Z"

    r4 = apply_rating(card("new"), 4, NOW, TZ)
    assert (r4.state, r4.learning_step, r4.repetitions, r4.interval_days) == ("review", 0, 1, 4)
    assert r4.ease_factor == 2.5
    assert r4.next_review_at == due_after_days(NOW, 4, TZ)


def test_learning_step0_transitions():
    r1 = apply_rating(card("learning", step=0, reps=2), 1, NOW, TZ)
    assert (r1.state, r1.learning_step, r1.repetitions) == ("learning", 0, 2)
    assert r1.next_review_at == "2026-01-15T12:01:00Z"

    r2 = apply_rating(card("learning", step=0, reps=2), 2, NOW, TZ)
    assert (r2.state, r2.learning_step, r2.repetitions) == ("learning", 0, 2)
    assert r2.next_review_at == "2026-01-15T12:05:00Z"

    r3 = apply_rating(card("learning", step=0, reps=2), 3, NOW, TZ)
    assert (r3.state, r3.learning_step, r3.repetitions) == ("learning", 1, 2)
    assert r3.next_review_at == "2026-01-15T12:10:00Z"

    r4 = apply_rating(card("learning", step=0, reps=2), 4, NOW, TZ)
    assert (r4.state, r4.learning_step, r4.repetitions, r4.interval_days) == ("review", 0, 3, 4)
    assert r4.next_review_at == due_after_days(NOW, 4, TZ)


def test_learning_step1_transitions():
    r1 = apply_rating(card("learning", step=1, reps=1), 1, NOW, TZ)
    assert (r1.state, r1.learning_step, r1.repetitions) == ("learning", 0, 1)
    assert r1.next_review_at == "2026-01-15T12:01:00Z"

    r2 = apply_rating(card("learning", step=1, reps=1), 2, NOW, TZ)
    assert (r2.state, r2.learning_step, r2.repetitions) == ("learning", 1, 1)
    assert r2.next_review_at == "2026-01-15T12:10:00Z"

    r3 = apply_rating(card("learning", step=1, reps=1), 3, NOW, TZ)
    assert (r3.state, r3.learning_step, r3.repetitions, r3.interval_days) == ("review", 0, 2, 1)
    assert r3.next_review_at == due_after_days(NOW, 1, TZ)

    r4 = apply_rating(card("learning", step=1, reps=1), 4, NOW, TZ)
    assert (r4.state, r4.learning_step, r4.repetitions, r4.interval_days) == ("review", 0, 2, 4)
    assert r4.next_review_at == due_after_days(NOW, 4, TZ)


def test_relearning_transitions():
    r1 = apply_rating(card("relearning", reps=3, lapses=1), 1, NOW, TZ)
    assert (r1.state, r1.repetitions, r1.lapses) == ("relearning", 3, 1)
    assert r1.next_review_at == "2026-01-15T12:10:00Z"

    r2 = apply_rating(card("relearning", reps=3, lapses=1), 2, NOW, TZ)
    assert (r2.state, r2.repetitions) == ("relearning", 3)
    assert r2.next_review_at == "2026-01-15T12:15:00Z"

    r3 = apply_rating(card("relearning", reps=3, lapses=1), 3, NOW, TZ)
    assert (r3.state, r3.learning_step, r3.repetitions, r3.interval_days) == ("review", 0, 4, 1)
    assert r3.next_review_at == due_after_days(NOW, 1, TZ)

    r4 = apply_rating(card("relearning", reps=3, lapses=1), 4, NOW, TZ)
    assert (r4.state, r4.learning_step, r4.repetitions, r4.interval_days) == ("review", 0, 4, 4)
    assert r4.next_review_at == due_after_days(NOW, 4, TZ)


def test_review_transitions_and_formulas():
    c = card("review", reps=5, ivl=10, ease=2.5, lapses=1)
    r1 = apply_rating(c, 1, NOW, TZ)
    assert (r1.state, r1.learning_step, r1.interval_days, r1.repetitions, r1.lapses) == ("relearning", 0, 0, 0, 2)
    assert r1.ease_factor == pytest.approx(2.3)
    assert r1.next_review_at == "2026-01-15T12:10:00Z"

    r2 = apply_rating(c, 2, NOW, TZ)
    hard = max(10 + 1, round_half_up(10 * 1.2))  # 12
    assert (r2.state, r2.interval_days, r2.repetitions, r2.lapses) == ("review", hard, 6, 1)
    assert r2.ease_factor == pytest.approx(2.35)
    assert r2.next_review_at == due_after_days(NOW, hard, TZ)

    r3 = apply_rating(c, 3, NOW, TZ)
    good = max(10 + 1, round_half_up(10 * 2.5))  # 25
    assert (r3.state, r3.interval_days, r3.repetitions) == ("review", good, 6)
    assert r3.ease_factor == pytest.approx(2.5)
    assert r3.next_review_at == due_after_days(NOW, good, TZ)

    r4 = apply_rating(c, 4, NOW, TZ)
    easy = max(good + 1, round_half_up(10 * 2.5 * 1.3))  # max(26, 33) = 33
    assert (r4.state, r4.interval_days, r4.repetitions) == ("review", easy, 6)
    assert r4.ease_factor == pytest.approx(2.65)
    assert r4.next_review_at == due_after_days(NOW, easy, TZ)


def test_ease_floor_and_interval_cap():
    c = card("review", reps=5, ivl=10, ease=1.4, lapses=0)
    r = apply_rating(c, 1, NOW, TZ)
    assert r.ease_factor == pytest.approx(1.3)
    r2 = apply_rating(card("review", reps=5, ivl=3650, ease=2.5), 4, NOW, TZ)
    assert r2.interval_days == 3650
    r3 = apply_rating(card("review", reps=5, ivl=3650, ease=2.5), 3, NOW, TZ)
    assert r3.interval_days == 3650


def test_full_matrix_all_20_rows_smoke():
    rows = []
    for state, step in [("new", 0), ("learning", 0), ("learning", 1), ("relearning", 0), ("review", 0)]:
        for rating in (1, 2, 3, 4):
            res = apply_rating(card(state, step=step, reps=2, ivl=10, ease=2.5, lapses=1), rating, NOW, TZ)
            rows.append((state, step, rating, res.state))
    assert len(rows) == 20
    # Ключевые ячейки матрицы
    assert ("new", 0, 1, "learning") in rows
    assert ("learning", 0, 4, "review") in rows
    assert ("learning", 1, 3, "review") in rows
    assert ("relearning", 0, 2, "relearning") in rows
    assert ("review", 0, 1, "relearning") in rows
