"""Алгоритм SRS (таблица переходов §1.8) и правило утреннего рубежа 04:00."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from math import floor
from zoneinfo import ZoneInfo

MAX_INTERVAL_DAYS = 3650
MIN_EASE = 1.3
FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def parse_utc(value: str) -> datetime:
    return datetime.strptime(value, FORMAT).replace(tzinfo=timezone.utc)


def format_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime(FORMAT)


def round_half_up(x: float) -> int:
    return int(floor(x + 0.5))


def clamp_ease(x: float) -> float:
    return round(max(MIN_EASE, x), 2)


def clamp_interval(x: int) -> int:
    return max(0, min(MAX_INTERVAL_DAYS, int(x)))


def study_day_local(now_utc: datetime, tz: ZoneInfo):
    local = now_utc.astimezone(tz)
    d = local.date()
    if local.hour < 4:
        d = d - timedelta(days=1)
    return d


def study_day_bounds_utc(now_utc: datetime, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """[начало, конец) текущего учебного дня (с 04:00 по APP_TZ) в UTC."""
    d = study_day_local(now_utc, tz)
    start_local = datetime.combine(d, time(4, 0), tzinfo=tz)
    end_local = datetime.combine(d + timedelta(days=1), time(4, 0), tzinfo=tz)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def due_after_days(now_utc: datetime, n_days: int, tz: ZoneInfo) -> str:
    """Срок через n_days учебных дней на 04:00 по APP_TZ (UTC ISO-8601)."""
    d = study_day_local(now_utc, tz)
    due_local = datetime.combine(d + timedelta(days=n_days), time(4, 0), tzinfo=tz)
    return format_utc(due_local.astimezone(timezone.utc))


@dataclass(frozen=True)
class SrsCard:
    state: str
    learning_step: int
    repetitions: int
    interval_days: int
    ease_factor: float
    lapses: int


@dataclass(frozen=True)
class SrsResult:
    state: str
    learning_step: int
    repetitions: int
    interval_days: int
    ease_factor: float
    lapses: int
    next_review_at: str


def apply_rating(card: SrsCard, rating: int, now_utc: datetime, tz: ZoneInfo) -> SrsResult:
    """Возвращает новое состояние карточки по таблице переходов §1.8."""
    if rating not in (1, 2, 3, 4):
        raise ValueError("rating должен быть 1..4")
    now_plus = lambda minutes: format_utc(now_utc + timedelta(minutes=minutes))  # noqa: E731

    state = card.state
    step = card.learning_step
    reps = card.repetitions
    ivl = card.interval_days
    ease = card.ease_factor
    lapses = card.lapses

    if state in ("new", "learning"):
        if state == "new":
            # Для new колонки repetitions/lapses в таблице фиксированы.
            if rating == 1:
                return SrsResult("learning", 0, 0, 0, ease, lapses, now_plus(1))
            if rating == 2:
                return SrsResult("learning", 0, 0, 0, ease, lapses, now_plus(5))
            if rating == 3:
                return SrsResult("learning", 1, 0, 0, ease, lapses, now_plus(10))
            return SrsResult("review", 0, 1, clamp_interval(4), ease, lapses, due_after_days(now_utc, 4, tz))
        # learning
        if step == 0:
            if rating == 1:
                return SrsResult("learning", 0, reps, 0, ease, lapses, now_plus(1))
            if rating == 2:
                return SrsResult("learning", 0, reps, 0, ease, lapses, now_plus(5))
            if rating == 3:
                return SrsResult("learning", 1, reps, 0, ease, lapses, now_plus(10))
            return SrsResult("review", 0, reps + 1, clamp_interval(4), ease, lapses, due_after_days(now_utc, 4, tz))
        # step == 1
        if rating == 1:
            return SrsResult("learning", 0, reps, 0, ease, lapses, now_plus(1))
        if rating == 2:
            return SrsResult("learning", 1, reps, 0, ease, lapses, now_plus(10))
        if rating == 3:
            return SrsResult("review", 0, reps + 1, clamp_interval(1), ease, lapses, due_after_days(now_utc, 1, tz))
        return SrsResult("review", 0, reps + 1, clamp_interval(4), ease, lapses, due_after_days(now_utc, 4, tz))

    if state == "relearning":
        if rating == 1:
            return SrsResult("relearning", 0, reps, 0, ease, lapses, now_plus(10))
        if rating == 2:
            return SrsResult("relearning", 0, reps, 0, ease, lapses, now_plus(15))
        if rating == 3:
            return SrsResult("review", 0, reps + 1, clamp_interval(1), ease, lapses, due_after_days(now_utc, 1, tz))
        return SrsResult("review", 0, reps + 1, clamp_interval(4), ease, lapses, due_after_days(now_utc, 4, tz))

    # review
    if rating == 1:
        return SrsResult(
            "relearning", 0, 0, 0, clamp_ease(ease - 0.2), lapses + 1, now_plus(10)
        )
    if rating == 2:
        hard = max(ivl + 1, round_half_up(ivl * 1.2))
        return SrsResult(
            "review", 0, reps + 1, clamp_interval(hard), clamp_ease(ease - 0.15), lapses,
            due_after_days(now_utc, clamp_interval(hard), tz),
        )
    if rating == 3:
        good = max(ivl + 1, round_half_up(ivl * ease))
        return SrsResult(
            "review", 0, reps + 1, clamp_interval(good), ease, lapses,
            due_after_days(now_utc, clamp_interval(good), tz),
        )
    good = max(ivl + 1, round_half_up(ivl * ease))
    easy = max(good + 1, round_half_up(ivl * ease * 1.3))
    return SrsResult(
        "review", 0, reps + 1, clamp_interval(easy), clamp_ease(ease + 0.15), lapses,
        due_after_days(now_utc, clamp_interval(easy), tz),
    )
