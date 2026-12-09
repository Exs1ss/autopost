from __future__ import annotations

import json
import shutil
from datetime import date, timedelta
from pathlib import Path

from .config import ROOT

HISTORY = ROOT / "state" / "history.json"
MEDIA = ROOT / "media"


def load() -> list[dict]:
    if HISTORY.exists():
        return json.loads(HISTORY.read_text(encoding="utf-8") or "[]")
    return []


def save(entries: list[dict]) -> None:
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    HISTORY.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def posted_on(entries: list[dict], day: str) -> bool:
    return any(e.get("date") == day and e.get("ok") for e in entries)


def cleanup_media(today: date, keep_days: int) -> list[Path]:
    """Удаляет папки media/YYYY-MM-DD* старше keep_days. Возвращает удалённые пути."""
    removed = []
    if not MEDIA.exists():
        return removed
    border = today - timedelta(days=keep_days)
    for d in MEDIA.iterdir():
        if not d.is_dir():
            continue
        try:
            folder_day = date.fromisoformat(d.name[:10])
        except ValueError:
            continue
        if folder_day < border:
            shutil.rmtree(d)
            removed.append(d)
    return removed
