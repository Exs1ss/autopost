"""Уведомления владельцу в Telegram (если бот настроен). Ошибки отправки никогда не ломают публикацию."""
from __future__ import annotations

from .config import env
from .telegram import Telegram, TGError, esc


def _client() -> tuple[Telegram, str] | None:
    token, owner = env("TELEGRAM_BOT_TOKEN"), env("TG_OWNER_ID")
    if not token or not owner:
        return None
    return Telegram(token), owner


def send_text(text: str) -> None:
    c = _client()
    if not c:
        return
    try:
        c[0].send(c[1], esc(text))
    except (TGError, OSError) as e:
        print(f"[notify] не удалось отправить в Telegram: {e}")


def result_text(result: dict, errors: list[str]) -> str:
    lines = []
    for key, name in (("instagram", "Instagram"), ("threads", "Threads")):
        if result.get(key):
            link = result[key].get("permalink")
            lines.append(f"✅ {name}: " + (f'<a href="{esc(link)}">открыть</a>' if link else "опубликовано"))
    for e in errors:
        lines.append(f"❌ {esc(e)}")
    return "\n".join(lines)


def published(result: dict, errors: list[str], scheduled: bool) -> None:
    c = _client()
    if not c:
        return
    head = "🗓 Пост по графику" if scheduled else "🚀 Пост"
    text = f"{head}: <b>{esc(result.get('topic'))}</b>\n\n{result_text(result, errors)}"
    try:
        c[0].send(c[1], text)
    except (TGError, OSError) as e:
        print(f"[notify] не удалось отправить в Telegram: {e}")
