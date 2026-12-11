"""Постоянная работа на своём сервере: Telegram-бот + публикация по графику + продление токенов.

    python -m bot.server

Один процесс делает всё, что в исходной версии делали workflow GitHub Actions:
* отвечает в Telegram сразу (long polling, без пауз между запусками);
* раз в минуту проверяет график и публикует пост, когда пора (то же, что python -m bot.main);
* раз в неделю продлевает токены Instagram/Threads и сохраняет новые в .env;
* если задан MEDIA_BASE_URL — раздаёт картинки из папки media/ по HTTP (порт MEDIA_PORT, по умолчанию 8080).

Важно: один токен Telegram-бота может обслуживать только ОДНА программа. Перед запуском на сервере
выключите workflow «Telegram-бот и график» в GitHub (иначе боты будут мешать друг другу и посты задвоятся).
"""
from __future__ import annotations

import contextlib
import functools
import json
import signal
import sys
import threading
import time
import traceback
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from . import main as scheduled
from . import secrets_store, tgbot, tokens
from .config import ROOT, env, load_dotenv
from .telegram import Telegram, TGError, esc, scrub

STATE = ROOT / "state" / "server.json"
SCHEDULE_EVERY = 60  # секунд между проверками графика
REFRESH_EVERY = 7 * 86400  # продление токенов раз в неделю (живут 60 дней)
CLEANUP_EVERY = 86400

_stop = threading.Event()


def log(*args) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *args, flush=True)


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------- раздача картинок ----------
class MediaHandler(SimpleHTTPRequestHandler):
    """Отдаёт только файлы из media/ — остальное (.env, state/, config.yaml) недоступно."""

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
            return
        if not self.path.startswith("/media/") or ".." in self.path:
            self.send_error(404)
            return
        super().do_GET()

    def do_HEAD(self):  # noqa: N802
        if not self.path.startswith("/media/") or ".." in self.path:
            self.send_error(404)
            return
        super().do_HEAD()

    def list_directory(self, path):
        self.send_error(404)

    def log_message(self, fmt, *args):
        pass


def start_media_server() -> None:
    port = int(env("MEDIA_PORT", "8080"))
    handler = functools.partial(MediaHandler, directory=str(ROOT))
    httpd = ThreadingHTTPServer(("0.0.0.0", port), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True, name="media").start()
    log(f"Картинки раздаются на порту {port} → {env('MEDIA_BASE_URL')}/media/…")


# ---------- периодические задачи ----------
def run_schedule() -> None:
    try:
        code = scheduled.main([])
        if code:
            log(f"Публикация по графику завершилась с кодом {code}")
    except SystemExit as e:
        log(f"Публикация по графику: {e}")
    except Exception:  # noqa: BLE001
        log("Публикация по графику упала:")
        traceback.print_exc()


def run_refresh(state: dict) -> None:
    if time.time() - state.get("tokens_refreshed", 0) < REFRESH_EVERY:
        return
    log("Продлеваю токены…")
    try:
        tokens.refresh()
    except (Exception, SystemExit):  # noqa: BLE001
        traceback.print_exc()
    state["tokens_refreshed"] = time.time()
    save_state(state)


def run_cleanup(state: dict) -> None:
    if time.time() - state.get("cleanup", 0) < CLEANUP_EVERY:
        return
    with contextlib.suppress(Exception):
        removed = tgbot.cleanup_drafts()
        if removed:
            log(f"Удалено старых черновиков: {len(removed)}")
    state["cleanup"] = time.time()
    save_state(state)


# ---------- главный цикл ----------
def serve() -> int:
    load_dotenv(secrets_store.env_file())
    token = env("TELEGRAM_BOT_TOKEN")
    if not token:
        print("TELEGRAM_BOT_TOKEN не задан — впишите его в .env (см. .env.example).", file=sys.stderr)
        return 2

    if env("MEDIA_BASE_URL") and env("MEDIA_SERVE", "true") != "false":
        start_media_server()
    elif not env("MEDIA_GITHUB_REPO"):
        log("⚠️ Не задан ни MEDIA_BASE_URL, ни MEDIA_GITHUB_REPO — публикация с картинками работать не будет.")

    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(ValueError, AttributeError):
            signal.signal(sig, lambda *_: _stop.set())

    tg = Telegram(token)
    bot = tgbot.Bot(tg)
    try:
        me = tg.call("getMe")
        tg.call("deleteWebhook")
        tg.set_commands(tgbot.COMMANDS)
        log(f"Бот @{me['username']} запущен. Владелец: {bot.owner or 'ещё нет — напишите боту /start'}")
    except (TGError, OSError) as e:
        log(f"Telegram недоступен: {e}")

    state = load_state()
    next_schedule = 0.0
    offset = None
    conflict_warned = False
    while not _stop.is_set():
        if time.time() >= next_schedule:
            run_schedule()
            run_refresh(state)
            run_cleanup(state)
            next_schedule = time.time() + SCHEDULE_EVERY

        wait = int(max(1, min(25, next_schedule - time.time())))
        try:
            updates = tg.updates(offset, timeout=wait)
            conflict_warned = False
        except (TGError, OSError) as e:
            if "Conflict" in str(e):
                if not conflict_warned:
                    log("❗ Этим ботом уже пользуется другая программа (скорее всего workflow в GitHub). "
                        "Выключите её — иначе сообщения будут теряться.")
                    conflict_warned = True
                _stop.wait(30)
            else:
                log(f"getUpdates: {e}")
                _stop.wait(5)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            try:
                bot.handle(u)
            except (Exception, SystemExit) as e:  # SystemExit — например, не задан ключ  # noqa: BLE001
                print(scrub(traceback.format_exc()), file=sys.stderr)
                chat = (u.get("message") or u.get("callback_query", {}).get("message") or {}).get("chat", {}).get("id")
                if chat and bot.owner:
                    with contextlib.suppress(Exception):
                        tg.send(chat, f"⚠️ Ошибка: {esc(e)}")
            # владелец мог смениться после /start
            bot.owner = env("TG_OWNER_ID") or bot.owner

    if offset is not None:
        with contextlib.suppress(Exception):
            tg.updates(offset, timeout=0)
    log("Остановлен.")
    return 0


if __name__ == "__main__":
    sys.exit(serve())
