"""Тесты Telegram-бота без сети: поддельные Telegram, ИИ, GitHub и Meta. Запуск: python tests/test_tgbot.py"""
from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from bot import article as A  # noqa: E402
from bot import history, pipeline, tgbot  # noqa: E402
from bot.telegram import Telegram, chunks  # noqa: E402

OWNER = 111
STRANGER = 222

LLM_JSON = json.dumps({
    "topic": "Студия X выпустила игру Y",
    "cover": {"title": "Игра Y вышла", "subtitle": "Что важно знать"},
    "slides": [{"title": f"Слайд {i}", "text": "Текст слайда про новость, достаточно длинный для проверки переноса строк."} for i in range(6)],
    "instagram_caption": "Подпись к новости.\n\nА вы что думаете?",
    "hashtags": ["игры", "новости"],
    "threads_text": "Коротко о новости для Threads.",
}, ensure_ascii=False)

ARTICLE_HTML = """<html><head><title>Studio X ships game Y</title></head><body>
<nav>menu menu menu</nav><article><h1>Studio X ships game Y</h1>
""" + "".join(f"<p>Paragraph {i}: Studio X announced today that game Y has shipped on all platforms after five years of development and many delays.</p>" for i in range(8)) + """
</article><footer>footer</footer></body></html>"""


class FakeTG(Telegram):
    def __init__(self):
        super().__init__("TEST")
        self.calls: list[tuple[str, dict]] = []
        self.n = 1000

    def call(self, method, files=None, http_timeout=60, **params):
        self.calls.append((method, params))
        self.n += 1
        if method == "getUpdates":
            return []
        return {"message_id": self.n}

    def sent(self, method="sendMessage") -> list[dict]:
        return [p for m, p in self.calls if m == method]

    def last_text(self) -> str:
        texts = [p.get("text", "") for m, p in self.calls if m in ("sendMessage", "editMessageText")]
        return texts[-1] if texts else ""

    def buttons(self) -> list[str]:
        for m, p in reversed(self.calls):
            mk = p.get("reply_markup") or {}
            if "inline_keyboard" in mk:
                return [b.get("callback_data", "") for row in mk["inline_keyboard"] for b in row]
        return []


class FakeGH:
    def __init__(self):
        self.secrets: dict[str, str] = {}

    def set_secret(self, name, value):
        self.secrets[name] = value

    def list_secrets(self):
        return set(self.secrets)


def msg(text, user=OWNER, reply_to: dict | None = None, mid=1):
    m = {"message_id": mid, "from": {"id": user}, "chat": {"id": user, "type": "private"}, "text": text}
    if reply_to:
        m["reply_to_message"] = {"message_id": reply_to["message_id"], "from": {"is_bot": True}, "text": reply_to["text"]}
    return {"update_id": 1, "message": m}


def cb(data, text="", user=OWNER):
    return {"update_id": 1, "callback_query": {
        "id": "cq", "from": {"id": user}, "data": data,
        "message": {"message_id": 50, "chat": {"id": user}, "text": text},
    }}


def prompt_of(tg: FakeTG) -> dict:
    """Последний ForceReply-вопрос бота → как его увидит пользователь (без HTML)."""
    import re

    for m, p in reversed(tg.calls):
        if m == "sendMessage" and "force_reply" in (p.get("reply_markup") or {}):
            return {"message_id": 999, "text": re.sub(r"<[^>]+>", "", p["text"])}
    raise AssertionError("бот ничего не спросил")


class Env:
    """Временная копия рабочей папки: config.yaml, state/, media/."""

    def __enter__(self):
        self.tmp = Path(tempfile.mkdtemp())
        shutil.copy(ROOT / "tests" / "fixtures" / "config.yaml", self.tmp / "config.yaml")  # не зависим от рабочих настроек
        # тесты проверяют обе соцсети, как бы ни был настроен рабочий config.yaml
        c = self.tmp / "config.yaml"
        c.write_text(re.sub(r"(?m)^(  (?:instagram|threads|enabled):) false", r"\1 true", c.read_text(encoding="utf-8")), encoding="utf-8")
        (self.tmp / "state").mkdir()
        self.gh = FakeGH()
        self.patches = [
            mock.patch.object(tgbot, "ROOT", self.tmp),
            mock.patch.object(tgbot, "CONFIG", self.tmp / "config.yaml"),
            mock.patch.object(tgbot, "DRAFTS", self.tmp / "state" / "drafts"),
            mock.patch.object(pipeline, "ROOT", self.tmp),
            mock.patch.object(history, "HISTORY", self.tmp / "state" / "history.json"),
            mock.patch.dict("os.environ", {"BOT_CONFIG": str(self.tmp / "config.yaml"), "TG_OWNER_ID": str(OWNER),
                                           "GEMINI_API_KEY": "k", "GITHUB_ACTIONS": ""}),
            mock.patch("bot.llm._complete", return_value=LLM_JSON),
            mock.patch.object(tgbot.Bot, "secrets", lambda self_: env_gh(self_)),
        ]
        for p in self.patches:
            p.start()
        global CURRENT
        CURRENT = self
        self.tg = FakeTG()
        self.bot = tgbot.Bot(self.tg)
        return self

    def cfg(self) -> dict:
        return yaml.safe_load((self.tmp / "config.yaml").read_text(encoding="utf-8"))

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


CURRENT: Env | None = None


def env_gh(_bot):
    return CURRENT.gh


# ---------------- тесты ----------------
def test_owner_claim():
    with Env() as e, mock.patch.dict("os.environ", {"TG_OWNER_ID": ""}):
        e.bot = tgbot.Bot(e.tg)
        e.bot.handle(msg("привет", user=STRANGER))
        assert "не настроен" in e.tg.last_text()
        e.bot.handle(msg("/start"))
        assert e.gh.secrets["TG_OWNER_ID"] == str(OWNER)
        assert "слушается только вас" in " ".join(p["text"] for p in e.tg.sent())
        n = len(e.tg.calls)
        e.bot.handle(msg("/menu", user=STRANGER))
        assert len(e.tg.calls) == n, "чужой не должен получать ответ"
        e.bot.handle(cb("m:content", user=STRANGER))
        assert e.tg.calls[-1][0] == "answerCallbackQuery"
    print("✓ владелец: первый /start, чужие игнорируются")


def test_sections_render():
    with Env() as e:
        for s in ("main", "content", "sched", "car", "design", "pub", "ai", "hist"):
            text, markup = e.bot.section(s)
            assert text and markup["inline_keyboard"], s
            for row in markup["inline_keyboard"]:
                for b in row:
                    assert len(b.get("callback_data", "").encode()) <= 64
        e.bot.handle(msg("/start"))
        assert any(m == "setMyCommands" for m, _ in e.tg.calls)
    print("✓ все разделы меню рисуются")


def test_link_to_draft_to_publish():
    with Env() as e:
        art = {"url": "https://news.example.com/a", "site": "news.example.com", "title": "T", "text": "x" * 500, "date": ""}
        with mock.patch.object(A, "fetch", return_value=art) as fetch:
            e.bot.handle(msg("https://news.example.com/a коротко, упор на цифры"))
        fetch.assert_called_once_with("https://news.example.com/a")
        assert e.tg.sent("sendMediaGroup"), "превью-альбом не отправлен"
        drafts = list((e.tmp / "state" / "drafts").glob("*.json"))
        assert len(drafts) == 1
        d = json.loads(drafts[0].read_text(encoding="utf-8"))
        assert d["note"] == "коротко, упор на цифры"
        assert d["source"] == art["url"]
        assert "text" not in d["article"], "текст чужой статьи не должен попадать в репозиторий"
        assert "Источник: news.example.com" in d["caption"]
        did = d["id"]
        assert f"p:{did}:both" in e.tg.buttons()

        # правка подписи
        e.bot.handle(cb(f"ec:{did}"))
        e.bot.handle(msg("Новая подпись", reply_to=prompt_of(e.tg)))
        assert json.loads(drafts[0].read_text(encoding="utf-8"))["caption"] == "Новая подпись"

        # публикация
        with mock.patch.object(pipeline, "publish_media", return_value=["https://img/1.jpg"] * 8) as pm, \
             mock.patch("bot.pipeline.InstagramClient.post_carousel", return_value={"id": "1", "permalink": "https://ig/p/1"}) as ig, \
             mock.patch("bot.pipeline.ThreadsClient.post", return_value={"id": "2", "permalink": "https://th/p/2"}) as th, \
             mock.patch.dict("os.environ", {"IG_ACCESS_TOKEN": "a", "THREADS_ACCESS_TOKEN": "b", "IG_USER_ID": "9", "THREADS_USER_ID": "8"}):
            e.bot.handle(cb(f"p:{did}:both"))
        pm.assert_called_once()
        assert ig.call_args[0][1] == "Новая подпись"
        assert th.call_args[0][0] == "Коротко о новости для Threads."
        h = json.loads((e.tmp / "state" / "history.json").read_text(encoding="utf-8"))
        assert h[-1]["ok"] and h[-1]["source"] == art["url"] and h[-1]["instagram"]["permalink"] == "https://ig/p/1"
        assert not drafts[0].exists(), "после успешной публикации черновик удаляется"
        assert "https://ig/p/1" in e.tg.last_text()
        # повторное нажатие
        e.bot.handle(cb(f"p:{did}:both"))
        assert "уже опубликован" in e.tg.last_text()
    print("✓ ссылка → черновик → правка → публикация")


def test_publish_only_threads_and_failure_keeps_draft():
    with Env() as e:
        e.bot.handle(msg("/post Почему игры дорожают"))
        did = json.loads(next((e.tmp / "state" / "drafts").glob("*.json")).read_text(encoding="utf-8"))["id"]
        with mock.patch.object(pipeline, "publish_media") as pm, \
             mock.patch("bot.pipeline.ThreadsClient.post", side_effect=pipeline.MetaAPIError("token expired")), \
             mock.patch.dict("os.environ", {"THREADS_ACCESS_TOKEN": "b", "THREADS_USER_ID": "8"}):
            e.bot.handle(cb(f"p:{did}:th"))
        pm.assert_not_called()  # threads_mode: text — картинки не нужны
        assert "token expired" in e.tg.last_text()
        assert tgbot.load_draft(did), "при ошибке черновик остаётся"
    print("✓ только Threads; при ошибке черновик сохраняется")


def test_pasted_text_redo_and_delete():
    with Env() as e:
        e.bot.handle(msg("Длинный текст новости. " * 30))
        d1 = json.loads(next((e.tmp / "state" / "drafts").glob("*.json")).read_text(encoding="utf-8"))
        assert d1["article"]["text"], "вставленный текст хранится для «Переделать»"
        e.bot.handle(cb(f"r:{d1['id']}"))
        files = list((e.tmp / "state" / "drafts").glob("*.json"))
        assert len(files) == 1 and d1["id"] not in files[0].name
        d2 = json.loads(files[0].read_text(encoding="utf-8"))
        media = [p for p in (e.tmp / "media").iterdir() if p.is_dir()]
        assert media == [e.tmp / d2["folder"]], f"должен остаться один комплект слайдов: {media}"
        e.bot.handle(cb(f"x:{d2['id']}"))
        assert not list((e.tmp / "state" / "drafts").glob("*.json"))
        assert "удалён" in e.tg.last_text()
    print("✓ текст без ссылки, «Переделать», «Удалить»")


def test_article_errors_are_reported():
    with Env() as e:
        with mock.patch.object(A, "fetch", side_effect=A.ArticleError("сайт ответил ошибкой 403")):
            e.bot.handle(msg("https://closed.example.com/x"))
        assert "403" in e.tg.last_text()
        assert not (e.tmp / "state" / "drafts").exists() or not list((e.tmp / "state" / "drafts").glob("*.json"))
    print("✓ ошибка сайта показывается пользователю")


def test_fields_and_toggles():
    with Env() as e:
        e.bot.handle(cb("e:times"))
        e.bot.handle(msg("18:30, 9:05 18:30", reply_to=prompt_of(e.tg)))
        assert e.cfg()["schedule"]["times"] == ["09:05", "18:30"]
        assert '"09:05"' in (e.tmp / "config.yaml").read_text(encoding="utf-8"), "время должно быть в кавычках"

        e.bot.handle(cb("e:times"))
        e.bot.handle(msg("утром", reply_to=prompt_of(e.tg)))
        assert any("не нашёл время" in p.get("text", "") for p in e.tg.sent())
        assert e.cfg()["schedule"]["times"] == ["09:05", "18:30"]

        e.bot.handle(cb("e:rubrics"))
        e.bot.handle(msg("• Новости\n- Разборы\n\nИстории", reply_to=prompt_of(e.tg)))
        assert e.cfg()["blog"]["rubrics"] == ["Новости", "Разборы", "Истории"]

        e.bot.handle(cb("e:queue_add"))
        e.bot.handle(msg("Вышел трейлер Z", reply_to=prompt_of(e.tg)))
        assert e.cfg()["blog"]["topic_queue"] == ["Вышел трейлер Z"]
        e.bot.handle(cb("e:queue"))
        e.bot.handle(msg("-", reply_to=prompt_of(e.tg)))
        assert e.cfg()["blog"]["topic_queue"] == []

        e.bot.handle(cb("e:tz"))
        e.bot.handle(msg("asia/almaty", reply_to=prompt_of(e.tg)))
        assert e.cfg()["timezone"] == "Asia/Almaty"

        e.bot.handle(cb("e:c_accent"))
        e.bot.handle(msg("ff2a6d", reply_to=prompt_of(e.tg)))
        assert e.cfg()["design"]["accent"] == "#FF2A6D"
        assert e.tg.sent("sendMediaGroup"), "после смены цвета приходит пример слайдов"

        e.bot.handle(cb("e:slides"))
        e.bot.handle(msg("12", reply_to=prompt_of(e.tg)))
        assert e.cfg()["carousel"]["content_slides"] == 6

        e.bot.handle(cb("d:sun"))
        assert "sun" not in e.cfg()["schedule"]["days"]
        e.bot.handle(cb("d:sun"))
        assert e.cfg()["schedule"]["days"][-1] == "sun"

        e.bot.handle(cb("t:pause", text="Автопостер"))
        assert e.cfg()["schedule"]["enabled"] is False
        e.bot.handle(msg("/resume"))
        assert e.cfg()["schedule"]["enabled"] is True

        e.bot.handle(cb("t:ig"))
        assert e.cfg()["publish"]["instagram"] is False
        e.bot.handle(cb("t:ai"))
        assert e.cfg()["publish"]["label_ai_generated"] is True
        e.bot.handle(cb("tm"))
        assert e.cfg()["publish"]["threads_mode"] == "carousel"
        e.bot.handle(cb("t:cta"))
        assert e.cfg()["carousel"]["cta_slide"]["enabled"] is False

        e.bot.handle(cb("th:1"))
        assert e.cfg()["design"]["background"] == "#0D0221"
        e.bot.handle(cb("pv:anthropic"))
        c = e.cfg()["ai"]
        assert c["provider"] == "anthropic" and c["model"] == "claude-sonnet-5-5" and c["fallback_models"] == []

        text = (e.tmp / "config.yaml").read_text(encoding="utf-8")
        assert "# --- График публикаций ---" in text, "комментарии в config.yaml сохраняются"
    print("✓ настройки: поля, проверки, переключатели, темы, комментарии сохраняются")


def test_set_key_deletes_message():
    with Env() as e:
        e.bot.handle(cb("k:GEMINI_API_KEY"))
        p = prompt_of(e.tg)
        e.bot.handle(msg("AIzaSECRET123", reply_to=p, mid=77))
        assert e.gh.secrets["GEMINI_API_KEY"] == "AIzaSECRET123"
        deleted = [x["message_id"] for x in e.tg.sent("deleteMessage")]
        assert 77 in deleted and p["message_id"] in deleted
        assert all("AIzaSECRET123" not in json.dumps(c, ensure_ascii=False) for m, c in e.tg.calls if m != "deleteMessage")
    print("✓ ключ сохраняется в секреты, сообщение с ключом удаляется")


def test_article_extract():
    class R:
        status_code = 200
        headers = {"content-type": "text/html; charset=utf-8"}
        encoding = "utf-8"
        apparent_encoding = "utf-8"
        text = ARTICLE_HTML

    with mock.patch("bot.article.requests.get", return_value=R()):
        a = A.fetch("https://www.example.com/news/1")
    assert a["site"] == "example.com"
    assert "Paragraph 3" in a["text"] and "footer" not in a["text"]
    assert A.find_url("смотри (https://ex.com/a?b=1).") == "https://ex.com/a?b=1"

    R.status_code = 403
    with mock.patch("bot.article.requests.get", return_value=R()):
        try:
            A.fetch("https://x.com")
            raise AssertionError("ожидалась ошибка")
        except A.ArticleError as err:
            assert "403" in str(err)
    print("✓ извлечение статьи и ошибки сайта")


def test_chunks():
    parts = chunks("строка\n" * 2000, 4096)
    assert all(len(p) <= 4096 for p in parts) and "".join(parts).count("строка") == 2000
    print("✓ длинные сообщения режутся по 4096")


def test_run_loop_exits_without_token():
    with mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": ""}):
        assert tgbot.run() == 0
    print("✓ без токена бот спокойно выходит")


def test_run_loop_processes_and_confirms():
    class LoopTG(FakeTG):
        def __init__(self, _token):
            super().__init__()
            self.batches = [[{**msg("/help"), "update_id": 41}], []]

        def call(self, method, files=None, http_timeout=60, **params):
            if method == "getUpdates":
                self.calls.append((method, params))
                return self.batches.pop(0) if self.batches else []
            return super().call(method, files, http_timeout, **params)

    holder = {}

    def make(token):
        holder["tg"] = LoopTG(token)
        return holder["tg"]

    with Env(), mock.patch.object(tgbot, "Telegram", side_effect=make), \
         mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "t", "TG_IDLE_SECONDS": "1", "TG_FIRST_WAIT": "1"}):
        assert tgbot.run() == 0
    tg = holder["tg"]
    gets = [p for m, p in tg.calls if m == "getUpdates"]
    assert gets[-1]["offset"] == 42, "обработанные сообщения подтверждаются"
    assert any("Как пользоваться" in p.get("text", "") for p in tg.sent())
    print("✓ цикл: обработал сообщение, подтвердил offset, вышел по бездействию")


def test_schedule_pause():
    from bot import main as bot_main

    with Env() as e:
        e.bot.handle(msg("/pause"))
        with mock.patch("bot.main.make_post") as mp:
            assert bot_main.main([]) == 0
        mp.assert_not_called()
    print("✓ пауза: публикация по графику пропускается")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("OK")
