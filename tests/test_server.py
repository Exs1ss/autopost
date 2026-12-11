"""Тесты серверного режима без сети: .env-хранилище, раздача картинок, загрузка в GitHub, главный цикл.

    python -X utf8 tests/test_server.py
"""
from __future__ import annotations

import base64
import os
import shutil
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot import hosting, secrets_store, server, tgbot  # noqa: E402
from bot.config import ROOT  # noqa: E402


def test_env_store():
    tmp = Path(tempfile.mkdtemp())
    try:
        f = tmp / ".env"
        f.write_text("# ключи\nTELEGRAM_BOT_TOKEN=abc\n# IG_ACCESS_TOKEN=\nTG_OWNER_ID=\n", encoding="utf-8")
        st = secrets_store.EnvFileStore(f)
        with mock.patch.dict(os.environ, {}, clear=False):
            st.set_secret("IG_ACCESS_TOKEN", "EAAnew")
            st.set_secret("TG_OWNER_ID", "42")
            st.set_secret("GEMINI_API_KEY", "g1")
            st.set_secret("GEMINI_API_KEY", "g2")
            assert os.environ["IG_ACCESS_TOKEN"] == "EAAnew"
            lines = f.read_text(encoding="utf-8").splitlines()
            assert lines == ["# ключи", "TELEGRAM_BOT_TOKEN=abc", "IG_ACCESS_TOKEN=EAAnew", "TG_OWNER_ID=42", "GEMINI_API_KEY=g2"], lines
            assert {"TELEGRAM_BOT_TOKEN", "IG_ACCESS_TOKEN", "TG_OWNER_ID", "GEMINI_API_KEY"} <= st.list_secrets()
            for bad in ("lower", "A B"):
                try:
                    st.set_secret(bad, "x")
                    raise AssertionError("неверное имя принято")
                except ValueError:
                    pass
            try:
                st.set_secret("X", "a\nEVIL=1")
                raise AssertionError("перенос строки принят")
            except ValueError:
                pass
        # вне GitHub Actions ключи идут в .env
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "", "ENV_FILE": str(f)}):
            assert isinstance(secrets_store.store(), secrets_store.EnvFileStore)
            assert secrets_store.store().path == f
    finally:
        shutil.rmtree(tmp)
    print("✓ ключи сохраняются в .env")


def test_media_server():
    folder = ROOT / "media" / "_test_server"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "01.jpg").write_bytes(b"\xff\xd8jpeg")
    try:
        with mock.patch.dict(os.environ, {"MEDIA_PORT": "0", "MEDIA_BASE_URL": "https://x"}):
            import functools
            from http.server import ThreadingHTTPServer

            httpd = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(server.MediaHandler, directory=str(ROOT)))
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            assert urllib.request.urlopen(f"{base}/media/_test_server/01.jpg").read() == b"\xff\xd8jpeg"
            assert urllib.request.urlopen(f"{base}/health").read() == b"ok"
            for path in ("/.env", "/config.yaml", "/state/history.json", "/media/", "/media/../.env", "/bot/server.py"):
                try:
                    urllib.request.urlopen(f"{base}{path}")
                    raise AssertionError(f"{path} не должен отдаваться")
                except urllib.error.HTTPError as e:
                    assert e.code == 404, (path, e.code)
            httpd.shutdown()
    finally:
        shutil.rmtree(folder)
    print("✓ сервер отдаёт только media/")


def test_github_upload():
    folder = ROOT / "media" / "_test_upload"
    folder.mkdir(parents=True, exist_ok=True)
    files = [folder / "01.jpg", folder / "02.jpg"]
    for i, f in enumerate(files):
        f.write_bytes(bytes([i]) * 10)
    puts = []

    class R:
        def __init__(self, code, data):
            self.status_code, self._d, self.text = code, data, str(data)

        def json(self):
            return self._d

    def put(url, headers=None, json=None, timeout=None):
        puts.append((url, json))
        return R(201, {"commit": {"sha": f"sha{len(puts)}"}})

    try:
        env = {"MEDIA_GITHUB_REPO": "me/media", "GH_PAT": "t", "MEDIA_BASE_URL": "", "GITHUB_ACTIONS": ""}
        with mock.patch.dict(os.environ, env), \
             mock.patch("bot.hosting.requests.get", return_value=R(404, {})), \
             mock.patch("bot.hosting.requests.put", side_effect=put), \
             mock.patch("bot.hosting._wait_public"):
            urls = hosting.publish_media(files, "media: тест")
        assert urls == [
            "https://raw.githubusercontent.com/me/media/sha1/server-media/_test_upload/01.jpg",
            "https://raw.githubusercontent.com/me/media/sha2/server-media/_test_upload/02.jpg",
        ], urls
        assert puts[0][0].endswith("/repos/me/media/contents/server-media/_test_upload/01.jpg")
        assert base64.b64decode(puts[1][1]["content"]) == b"\x01" * 10
    finally:
        shutil.rmtree(folder)
    print("✓ картинки загружаются в репозиторий через API")


class FakeTG:
    def __init__(self, batches):
        self.batches = list(batches)
        self.sent = []

    def call(self, method, **kw):
        return {"username": "testbot"} if method == "getMe" else True

    def set_commands(self, commands):
        self.commands = commands

    def updates(self, offset, timeout=25):
        if not self.batches:
            server._stop.set()
            return []
        b = self.batches.pop(0)
        if isinstance(b, Exception):
            raise b
        return b


def test_main_loop():
    handled, schedules = [], []
    tg = FakeTG([
        tgbot.TGError("getUpdates: Conflict: terminated by other getUpdates request"),
        [{"update_id": 5, "message": {"text": "hi"}}],
        [{"update_id": 6, "message": {"text": "boom"}}],
    ])

    def handle(self, u):
        handled.append(u["update_id"])
        if u["update_id"] == 6:
            raise SystemExit("Не задана переменная окружения GEMINI_API_KEY")

    tmp = Path(tempfile.mkdtemp())
    try:
        env = {"TELEGRAM_BOT_TOKEN": "x", "TG_OWNER_ID": "1", "MEDIA_BASE_URL": "", "MEDIA_GITHUB_REPO": "r"}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(server, "Telegram", lambda token: tg), \
             mock.patch.object(server, "STATE", tmp / "server.json"), \
             mock.patch.object(server, "load_dotenv"), \
             mock.patch.object(server.scheduled, "main", side_effect=lambda argv: schedules.append(1) or 0), \
             mock.patch.object(server.tokens, "refresh", return_value=0) as refresh, \
             mock.patch.object(server._stop, "wait"), \
             mock.patch.object(tgbot.Bot, "handle", handle), \
             mock.patch.object(tgbot.Telegram, "send", lambda *a, **k: None):
            server._stop.clear()
            assert server.serve() == 0
        assert handled == [5, 6], handled
        assert schedules, "график не проверялся"
        assert refresh.call_count == 1
        assert "tokens_refreshed" in (tmp / "server.json").read_text(encoding="utf-8")
    finally:
        server._stop.clear()
        shutil.rmtree(tmp)
    print("✓ главный цикл: конфликт, обработка, ошибки, график, продление")


if __name__ == "__main__":
    for fn in (test_env_store, test_media_server, test_github_upload, test_main_loop):
        fn()
    print("OK")
