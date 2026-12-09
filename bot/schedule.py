"""Расписание: когда пора публиковать.

Workflow запускается каждые 30 минут; бот сам решает по config.yaml, нужен ли пост сейчас.
Слот — это «дата + время из расписания». Каждый слот публикуется один раз (максимум 2 попытки).
"""
from __future__ import annotations

from datetime import datetime, timedelta

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAY_NAMES_RU = {"mon": "пн", "tue": "вт", "wed": "ср", "thu": "чт", "fri": "пт", "sat": "сб", "sun": "вс"}
MAX_ATTEMPTS = 2


def parse_time(t) -> tuple[int, int]:
    if isinstance(t, int):  # YAML 1.1 читает 18:30 без кавычек как 1110 (минуты)
        t = f"{t // 60}:{t % 60}"
    h, m = str(t).strip().split(":")
    h, m = int(h), int(m)
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(f"неверное время: {t}")
    return h, m


def _slots_for_day(cfg: dict, day: datetime) -> list[datetime]:
    sch = cfg.get("schedule") or {}
    days = [d.lower()[:3] for d in (sch.get("days") or DAYS)]
    if DAYS[day.weekday()] not in days:
        return []
    out = []
    for t in sch.get("times") or ["09:00"]:
        h, m = parse_time(t)
        out.append(day.replace(hour=h, minute=m, second=0, microsecond=0))
    return sorted(out)


def slot_key(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M")


def done_platforms(entries: list[dict], key: str) -> set[str]:
    done = set()
    for e in entries:
        if e.get("slot") == key:
            for p in ("instagram", "threads"):
                if e.get(p):
                    done.add(p)
    return done


def attempts(entries: list[dict], key: str) -> int:
    return sum(1 for e in entries if e.get("slot") == key)


def due_slot(cfg: dict, now: datetime, entries: list[dict], platforms: set[str]) -> tuple[str | None, set[str]]:
    """Возвращает (ключ слота, платформы, куда ещё нужно опубликовать) или (None, ∅)."""
    window = timedelta(hours=float((cfg.get("schedule") or {}).get("window_hours", 6)))
    candidates = []
    for back in (1, 0):  # вчерашние слоты тоже, если окно переходит через полночь
        day = now - timedelta(days=back)
        candidates += [s for s in _slots_for_day(cfg, day) if s <= now and now - s <= window]
    if not candidates:
        return None, set()
    slot = max(candidates)  # только самый свежий слот — пропущенные старые не догоняем
    key = slot_key(slot)
    todo = platforms - done_platforms(entries, key)
    if not todo or attempts(entries, key) >= MAX_ATTEMPTS:
        return None, set()
    return key, todo


def next_slot(cfg: dict, now: datetime) -> datetime | None:
    for back in range(0, 8):
        day = now + timedelta(days=back)
        for s in _slots_for_day(cfg, day):
            if s > now:
                return s
    return None
