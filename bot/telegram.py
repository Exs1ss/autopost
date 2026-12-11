"""Минимальный клиент Telegram Bot API (только то, что нужно боту)."""
from __future__ import annotations

import html
import json
import re
import time
from contextlib import ExitStack
from pathlib import Path

import requests

LIMIT = 4096


class TGError(RuntimeError):
    pass


TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}")
RETRIES = (2, 5)  # паузы между повторами, если не удалось подключиться к Telegram


def scrub(text) -> str:
    """Убирает токен бота из текста ошибки (он есть в адресе запроса)."""
    return TOKEN_RE.sub("bot***", str(text if text is not None else ""))


def esc(text) -> str:
    return html.escape(scrub(text), quote=False)


def kb(rows: list[list[tuple[str, str]]]) -> dict:
    """[[(текст, callback_data | url), …], …] → inline-клавиатура."""
    out = []
    for row in rows:
        r = []
        for text, data in row:
            if data.startswith("http"):
                r.append({"text": text, "url": data})
            else:
                r.append({"text": text, "callback_data": data[:64]})
        out.append(r)
    return {"inline_keyboard": out}


def chunks(text: str, limit: int = LIMIT) -> list[str]:
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) + 1 > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts or [""]


class Telegram:
    def __init__(self, token: str):
        self.base = f"https://api.telegram.org/bot{token}"

    def call(self, method: str, files: dict | None = None, http_timeout: int = 60, **params):
        params = {k: v for k, v in params.items() if v is not None}
        retries = () if method == "getUpdates" else RETRIES  # getUpdates и так повторяется в цикле
        for attempt in range(len(retries) + 1):
            try:
                if files:
                    for f in files.values():  # при повторе файлы читаем с начала
                        with_seek = f[1] if isinstance(f, tuple) else f
                        if hasattr(with_seek, "seek"):
                            with_seek.seek(0)
                    data = {k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for k, v in params.items()}
                    r = requests.post(f"{self.base}/{method}", data=data, files=files, timeout=http_timeout)
                else:
                    r = requests.post(f"{self.base}/{method}", json=params, timeout=http_timeout)
                break
            except requests.ConnectionError as e:  # нет интернета, Telegram недоступен, обрыв
                if attempt < len(retries):
                    time.sleep(retries[attempt])
                    continue
                raise TGError(f"{method}: нет связи с Telegram (api.telegram.org) — проверьте интернет или VPN. "
                              f"{type(e).__name__}") from None
            except requests.Timeout:
                raise TGError(f"{method}: Telegram не ответил вовремя — проверьте интернет или VPN") from None
        try:
            body = r.json()
        except ValueError:
            raise TGError(f"{method}: HTTP {r.status_code}") from None
        if not body.get("ok"):
            raise TGError(f"{method}: {body.get('description') or r.status_code}")
        return body["result"]

    # ---------- получение ----------
    def updates(self, offset: int | None, timeout: int = 25) -> list[dict]:
        return self.call(
            "getUpdates",
            http_timeout=timeout + 15,
            offset=offset,
            timeout=timeout,
            allowed_updates=["message", "callback_query"],
        )

    def download(self, file_id: str, max_bytes: int = 20 * 1024 * 1024) -> bytes:
        """Скачивает присланный файл (Bot API отдаёт файлы до 20 МБ)."""
        info = self.call("getFile", file_id=file_id)
        if info.get("file_size", 0) > max_bytes:
            raise TGError("файл больше 20 МБ — Telegram не даёт ботам скачивать такие")
        url = self.base.replace("/bot", "/file/bot", 1) + "/" + info["file_path"]
        r = requests.get(url, timeout=120)
        if r.status_code != 200:
            raise TGError(f"не удалось скачать файл: HTTP {r.status_code}")
        return r.content

    # ---------- отправка ----------
    def send(self, chat_id, text: str, markup: dict | None = None, reply_to: int | None = None) -> dict:
        parts = chunks(text)
        msg = {}
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            msg = self.call(
                "sendMessage",
                chat_id=chat_id,
                text=part,
                parse_mode="HTML",
                disable_web_page_preview=True,
                reply_markup=markup if last else None,
                reply_to_message_id=reply_to if i == 0 else None,
            )
        return msg

    def edit(self, chat_id, message_id: int, text: str, markup: dict | None = None) -> None:
        try:
            self.call(
                "editMessageText",
                chat_id=chat_id,
                message_id=message_id,
                text=chunks(text)[0],
                parse_mode="HTML",
                disable_web_page_preview=True,
                reply_markup=markup,
            )
        except TGError as e:
            if "not modified" not in str(e):
                raise

    def ask(self, chat_id, text: str, placeholder: str = "") -> dict:
        """Сообщение с ForceReply: ответ пользователя придёт как reply на него."""
        return self.call(
            "sendMessage",
            chat_id=chat_id,
            text=text,
            parse_mode="HTML",
            reply_markup={"force_reply": True, "input_field_placeholder": placeholder[:64]},
        )

    def answer(self, callback_id: str, text: str | None = None) -> None:
        try:
            self.call("answerCallbackQuery", callback_query_id=callback_id, text=text)
        except TGError:
            pass  # кнопка устарела — не страшно

    def delete(self, chat_id, message_id: int) -> None:
        try:
            self.call("deleteMessage", chat_id=chat_id, message_id=message_id)
        except TGError:
            pass

    def typing(self, chat_id, action: str = "typing") -> None:
        try:
            self.call("sendChatAction", chat_id=chat_id, action=action)
        except TGError:
            pass

    def album(self, chat_id, paths: list[Path]) -> None:
        """Отправляет до 10 картинок одним альбомом."""
        for start in range(0, len(paths), 10):
            group = paths[start : start + 10]
            with ExitStack() as stack:
                files = {f"f{i}": stack.enter_context(open(p, "rb")) for i, p in enumerate(group)}
                media = [{"type": "photo", "media": f"attach://f{i}"} for i in range(len(group))]
                if len(group) == 1:
                    self.call("sendPhoto", files={"photo": files["f0"]}, chat_id=chat_id, http_timeout=120)
                else:
                    self.call("sendMediaGroup", files=files, chat_id=chat_id, media=media, http_timeout=120)

    def set_commands(self, commands: list[tuple[str, str]]) -> None:
        self.call("setMyCommands", commands=[{"command": c, "description": d} for c, d in commands])
