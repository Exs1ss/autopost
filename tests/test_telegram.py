"""Клиент Telegram: повтор при обрыве связи и токен не попадает в тексты ошибок.

    python -X utf8 tests/test_telegram.py
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402

from bot import telegram as T  # noqa: E402

TOKEN = "123456:AAFC" + "x" * 31
ERR = requests.exceptions.ConnectTimeout(f"HTTPSConnectionPool(host='api.telegram.org'): /bot{TOKEN}/sendMessage timed out")


class Ok:
    status_code = 200

    def json(self):
        return {"ok": True, "result": {"message_id": 1}}


def test_retry_and_scrub():
    tg = T.Telegram(TOKEN)
    with mock.patch("bot.telegram.time.sleep") as sleep, \
         mock.patch("bot.telegram.requests.post", side_effect=[ERR, ERR, Ok()]) as post:
        assert tg.send(1, "hi")["message_id"] == 1
        assert post.call_count == 3 and sleep.call_count == 2, "два повтора после обрыва"
    with mock.patch("bot.telegram.time.sleep"), mock.patch("bot.telegram.requests.post", side_effect=ERR):
        try:
            tg.send(1, "hi")
            raise AssertionError("ошибка не поднялась")
        except T.TGError as e:
            assert "AAFC" not in str(e) and "нет связи" in str(e)
    with mock.patch("bot.telegram.requests.post", side_effect=ERR) as post:
        try:
            tg.updates(None)
        except T.TGError:
            pass
        assert post.call_count == 1, "getUpdates повторяется в главном цикле, не здесь"
    assert "AAFC" not in T.esc(str(ERR)) and "bot***" in T.esc(str(ERR))
    print("✓ обрыв связи: повтор; токен скрыт в ошибках")


if __name__ == "__main__":
    test_retry_and_scrub()
    print("OK")
