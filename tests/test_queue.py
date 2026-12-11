"""Очередь тем: ссылки из очереди → пост по статье, своя тема без подгонки под нишу, удаление после публикации.

    python -X utf8 tests/test_queue.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import yaml  # noqa: E402

from bot import article as A  # noqa: E402
from bot import llm, pipeline  # noqa: E402
from bot import main as bot_main  # noqa: E402
import test_tgbot as T  # noqa: E402

URL = "https://tengrinews.kz/kazakhstan_news/dostavka-pinduoduo-614458/"
ART = {"url": URL, "site": "tengrinews.kz", "title": "Доставка Pinduoduo обернулась очередями",
       "text": "Покупатели жалуются на очереди в пунктах выдачи. " * 20, "date": "2026-12-10"}


def cfg_with_queue(queue):
    c = yaml.safe_load((ROOT / "tests" / "fixtures" / "config.yaml").read_text(encoding="utf-8"))
    c["blog"]["topic_queue"] = queue
    return c


def test_pick():
    c = cfg_with_queue(["МРП", URL, "Землетрясение"])
    pub = {"threads": {"id": "1"}}
    assert pipeline.pick_rubric_and_topic(c, [])[1] == "МРП"
    # опубликованная тема пропускается, неудачная попытка — нет
    assert pipeline.pick_rubric_and_topic(c, [{"forced_topic": "МРП", "ok": False}])[1] == "МРП"
    assert pipeline.pick_rubric_and_topic(c, [{"forced_topic": "МРП", **pub}])[1] == URL
    # ссылка, по которой вышел пост НЕ по статье (как раньше), — берётся снова
    entries = [{"forced_topic": "МРП", **pub}, {"forced_topic": URL, "source": None, **pub}]
    assert pipeline.pick_rubric_and_topic(c, entries)[1] == URL
    entries.append({"forced_topic": URL, "source": URL, **pub})
    assert pipeline.pick_rubric_and_topic(c, entries)[1] == "Землетрясение"
    assert pipeline.queue_url(URL + " коротко") == URL and pipeline.queue_url("тема про https://x.com") is None
    print("✓ выбор темы из очереди")


def test_literal_topic_prompt():
    seen = {}
    with mock.patch.object(llm, "_generate", side_effect=lambda cfg, p, n: seen.setdefault("p", p) and {}):
        llm.generate_post(cfg_with_queue([]), "Геймдизайн", [], "Новый МРП в Казахстане")
    p = seen["p"]
    assert "«Новый МРП в Казахстане»" in p and "НЕ подгоняй" in p and "Сегодняшняя рубрика: —" in p
    with mock.patch.object(llm, "_generate", side_effect=lambda cfg, p, n: seen.update(p2=p) or {}):
        llm.generate_post(cfg_with_queue([]), "Геймдизайн", [], None)
    assert "Сегодняшняя рубрика: Геймдизайн" in seen["p2"] and "НЕ подгоняй" not in seen["p2"]
    assert "не подгоняй её под тематику блога" in llm.ARTICLE_PROMPT
    print("✓ своя тема — строго по теме, без подгонки под нишу")


class Tmp:
    def __enter__(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = self.tmp / "config.yaml"
        shutil.copy(ROOT / "tests" / "fixtures" / "config.yaml", self.cfg)
        self.p = [mock.patch.object(pipeline, "ROOT", self.tmp),
                  mock.patch.dict(os.environ, {"BOT_CONFIG": str(self.cfg)})]
        for p in self.p:
            p.start()
        return self

    def set_queue(self, q):
        text = self.cfg.read_text(encoding="utf-8")
        import re

        text = re.sub(r"(?m)^  topic_queue:.*(\n    - .*)*", "  topic_queue:\n" + "".join(f'    - "{x}"\n' for x in q).rstrip("\n"), text)
        self.cfg.write_text(text, encoding="utf-8")

    def queue(self):
        return yaml.safe_load(self.cfg.read_text(encoding="utf-8"))["blog"]["topic_queue"]

    def __exit__(self, *exc):
        for p in self.p:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


def test_make_post_url_and_removal():
    with Tmp() as t:
        t.set_queue([URL + " коротко, с цифрами", "МРП"])
        raw_before = t.cfg.read_text(encoding="utf-8")
        cfg = yaml.safe_load(raw_before)
        post = json.loads(T.LLM_JSON)
        with mock.patch.object(pipeline.A, "fetch", return_value=dict(ART)) as fetch, \
             mock.patch.object(pipeline, "generate_from_article", return_value=post) as gen_art, \
             mock.patch.object(pipeline, "generate_post") as gen:
            d = pipeline.make_post(cfg, [], datetime(2026, 12, 10, 15, 0))
        fetch.assert_called_once_with(URL)
        gen.assert_not_called()
        assert gen_art.call_args[0][3] == "коротко, с цифрами", "пожелание после ссылки передаётся ИИ"
        assert d["source"] == URL and d["queue_item"] == URL + " коротко, с цифрами" and d["forced_topic"] == d["queue_item"]
        # не опубликовано — остаётся; опубликовано — убирается
        assert pipeline.done_with_queue(d, {"ok": False}) is None and len(t.queue()) == 2
        assert pipeline.done_with_queue(d, {"threads": {"id": "1"}}) == t.cfg
        assert t.queue() == ["МРП"]
        raw = t.cfg.read_text(encoding="utf-8")
        assert raw.count("#") == raw_before.count("#"), "комментарии в config.yaml сохранились"

        # тема, заданная вручную (/post тема), очередь не трогает
        with mock.patch.object(pipeline, "generate_post", return_value=post):
            d2 = pipeline.make_post(cfg, [], datetime(2026, 12, 10, 15, 1), topic="Своя тема")
        assert d2["queue_item"] is None and d2["forced_topic"] == "Своя тема"

        # ссылка из очереди не открылась → пост на свою тему + предупреждение, ссылка остаётся
        t.set_queue([URL])
        cfg = yaml.safe_load(t.cfg.read_text(encoding="utf-8"))
        with mock.patch.object(pipeline.A, "fetch", side_effect=A.ArticleError("сайт ответил ошибкой 403")), \
             mock.patch.object(pipeline, "generate_post", return_value=post) as gen:
            d3 = pipeline.make_post(cfg, [], datetime(2026, 12, 10, 15, 2))
        assert gen.call_args[0][3] is None and d3["queue_item"] is None and "403" in d3["warning"]
        assert pipeline.done_with_queue(d3, {"threads": {"id": "1"}}) is None and t.queue() == [URL]
        # а ссылка, присланная вручную, при ошибке — ошибка
        try:
            with mock.patch.object(pipeline.A, "fetch", side_effect=A.ArticleError("403")):
                pipeline.make_post(cfg, [], datetime(2026, 12, 10, 15, 3), topic=URL)
            raise AssertionError("ошибка проглочена")
        except A.ArticleError:
            pass
    print("✓ ссылка из очереди → пост по статье; опубликованное убирается из очереди")


def test_scheduled_removes_and_warns():
    with Tmp() as t:
        t.set_queue(["МРП", "Землетрясение"])
        cfg = yaml.safe_load(t.cfg.read_text(encoding="utf-8"))
        now = datetime.now()
        cfg["schedule"] = {"enabled": True, "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                           "times": [now.strftime("%H:%M")], "window_hours": 6}
        cfg["timezone"] = "UTC"
        draft = {"post": {"topic": "МРП"}, "queue_item": "МРП", "warning": "проверка",
                 "caption": "c", "threads_text": "t", "slides": [], "folder": "media/x"}
        sent = []
        hist = t.tmp / "history.json"
        with mock.patch.object(bot_main, "load_config", return_value=cfg), \
             mock.patch.object(bot_main, "make_post", return_value=draft), \
             mock.patch.object(bot_main, "publish", return_value=({"topic": "МРП", "threads": {"id": "1"}, "ok": True}, [])), \
             mock.patch.object(bot_main.history, "HISTORY", hist), \
             mock.patch.object(bot_main.notify, "send_text", side_effect=sent.append), \
             mock.patch.object(bot_main.notify, "published"), \
             mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "", "BOT_CONFIG": str(t.cfg)}):
            assert bot_main.main(["--force"]) == 0
        assert t.queue() == ["Землетрясение"], t.queue()
        assert any("проверка" in s for s in sent)
    print("✓ пост по графику убирает тему из очереди и сообщает о проблеме со ссылкой")


def test_bot_queue_link_flow():
    with T.Env() as e, \
         mock.patch.object(pipeline.A, "fetch", return_value=dict(ART)), \
         mock.patch.object(pipeline, "publish_media", return_value=["https://img/1.jpg"] * 8), \
         mock.patch("bot.pipeline.InstagramClient.post_carousel", return_value={"id": "1", "permalink": "https://ig/p/1"}), \
         mock.patch("bot.pipeline.ThreadsClient.post", return_value={"id": "2", "permalink": "https://th/p/2"}), \
         mock.patch.dict("os.environ", {"IG_ACCESS_TOKEN": "a", "THREADS_ACCESS_TOKEN": "b", "IG_USER_ID": "9", "THREADS_USER_ID": "8"}):
        e.bot.handle(T.cb("e:queue"))
        e.bot.handle(T.msg(f"{URL}\nСвоя тема", reply_to=T.prompt_of(e.tg)))
        assert e.cfg()["blog"]["topic_queue"] == [URL, "Своя тема"]
        e.bot.handle(T.cb("auto"))  # «пусть ИИ выберет» — берёт первую из очереди
        drafts = list((e.tmp / "state" / "drafts").glob("*.json"))
        d = json.loads(drafts[0].read_text(encoding="utf-8"))
        assert d["source"] == URL and d["queue_item"] == URL
        assert "Источник: tengrinews.kz" in d["caption"]
        e.bot.handle(T.cb(f"p:{d['id']}:both"))
        assert e.cfg()["blog"]["topic_queue"] == ["Своя тема"], e.cfg()["blog"]["topic_queue"]
    print("✓ бот: ссылка в очереди → пост-новость → после публикации убрана из очереди")


def test_bot_queue_delete_buttons():
    from bot import tgbot
    with T.Env() as e:
        topics = [f"Тема номер {i}" for i in range(1, 11)] + ["https://example.com/news/1"]
        c = tgbot.load_rt()
        tgbot.set_path(c, ("blog", "topic_queue"), topics)
        e.bot.save_cfg(c, "test")
        assert "m:queue" in json.dumps(e.bot.section("content")[1])
        text, markup = e.bot.section("queue")
        btns = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
        dels = [b for b in btns if b.startswith("qd:")]
        assert len(dels) == 8 and "m:queue.1" in btns and "qc" in btns, btns
        assert all(len(b.encode()) <= 64 for b in btns)
        # удаляем вторую тему
        e.bot.handle(T.cb(dels[1]))
        q = e.cfg()["blog"]["topic_queue"]
        assert "Тема номер 2" not in q and len(q) == 10
        assert "Убрал из очереди: Тема номер 2" in json.dumps([p for m, p in e.tg.calls if m == "sendMessage"][-1], ensure_ascii=False)
        # старая кнопка с тем же индексом, но тема уже другая — ищем по отпечатку, не удаляем чужое
        e.bot.handle(T.cb(dels[1]))
        assert len(e.cfg()["blog"]["topic_queue"]) == 10 and "уже нет" in e.tg.sent()[-1]["text"]
        # кнопка со второй страницы (индекс сдвинулся после удаления) — удаляется нужная тема
        _, m2 = e.bot.section("queue.1")
        last = [b["callback_data"] for row in m2["inline_keyboard"] for b in row if b["callback_data"].startswith("qd:")][-1]
        e.bot.handle(T.cb("qd:9:" + last.split(":")[2] + ":1"))
        assert "https://example.com/news/1" not in e.cfg()["blog"]["topic_queue"]
        # очистить всё — с подтверждением
        e.bot.handle(T.cb("qc"))
        assert len(e.cfg()["blog"]["topic_queue"]) == 9
        e.bot.handle(T.cb("qcy"))
        assert e.cfg()["blog"]["topic_queue"] == []
        text, markup = e.bot.section("queue")
        assert "Очередь пуста" in text and "qc" not in json.dumps(markup)
    print("✓ бот: удаление тем из очереди кнопками, очистка с подтверждением")


if __name__ == "__main__":
    for fn in (test_pick, test_literal_topic_prompt, test_make_post_url_and_removal,
               test_scheduled_removes_and_warns, test_bot_queue_link_flow,
               test_bot_queue_delete_buttons):
        fn()
    print("OK")
