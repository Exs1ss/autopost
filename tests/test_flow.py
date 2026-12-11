"""Офлайн-тест полного цикла: ИИ и API Meta подменены заглушками, ничего не публикуется.

    python -m pytest tests -q      (или просто: python tests/test_flow.py)
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot import history, main as bot_main  # noqa: E402

FAKE_POST = {
    "topic": "Как планировать неделю за 20 минут",
    "cover": {"title": "Неделя под контролем за 20 минут", "subtitle": "Простая система планирования, которая не развалится к среде"},
    "slides": [
        {"title": "Выгрузите всё из головы", "text": "Запишите все задачи, идеи и обещания в один список. Не сортируйте, просто выписывайте 5 минут подряд."},
        {"title": "Отметьте 3 главные цели", "text": "Что сделает неделю успешной, даже если остальное сорвётся?\n• один рабочий результат\n• одно личное дело\n• одно дело для здоровья"},
        {"title": "Поставьте задачи в календарь", "text": "Задача без времени — это пожелание. Выделите конкретные слоты под главные цели в первую половину недели."},
        {"title": "Оставьте 30% свободным", "text": "Срочное всё равно прилетит. Пустые окна в календаре — это не лень, а страховка от переработок."},
        {"title": "Сгруппируйте мелочи", "text": "Письма, звонки, оплаты — в один блок по 45 минут в день, а не вразброс между важными делами."},
        {"title": "Пятничный разбор", "text": "10 минут в пятницу: что получилось, что перенести, что вычеркнуть насовсем. Так система учится вместе с вами."},
    ],
    "instagram_caption": "Планирование не должно занимать полдня.\n\nВот система на 20 минут, которой я пользуюсь каждое воскресенье.\n\nА вы планируете неделю заранее?",
    "hashtags": ["планирование", "продуктивность", "таймменеджмент", "фриланс"],
    "threads_text": "Планирую неделю за 20 минут: выгружаю всё из головы, выбираю 3 главные цели, ставлю их в календарь и оставляю 30% времени пустым. Последний пункт — самый недооценённый. #продуктивность",
}


class FakeResp:
    def __init__(self, data, status=200):
        self._d, self.status_code, self.text = data, status, json.dumps(data)

    def json(self):
        return self._d


def fake_meta(calls):
    counter = {"n": 0}

    def post(url, data=None, timeout=None):
        calls.append(("POST", url, dict(data or {})))
        counter["n"] += 1
        return FakeResp({"id": f"id{counter['n']}"})

    def get(url, params=None, timeout=None):
        calls.append(("GET", url, dict(params or {})))
        fields = (params or {}).get("fields", "")
        if "status_code" in fields:
            return FakeResp({"status_code": "FINISHED"})
        if "status" in fields:
            return FakeResp({"status": "FINISHED"})
        if "permalink" in fields:
            return FakeResp({"permalink": "https://example.com/p/xyz"})
        return FakeResp({"id": "u1", "user_id": "u1"})

    return post, get


def run_full_cycle(threads_mode: str = "text"):
    calls: list = []
    post, get = fake_meta(calls)
    with tempfile.TemporaryDirectory() as tmp:
        hist = Path(tmp) / "history.json"
        cfg = bot_main.load_config()
        cfg["publish"]["threads_mode"] = threads_mode
        cfg["publish"]["instagram"] = cfg["publish"]["threads"] = True
        cfg["blog"]["topic_queue"] = []
        # слот расписания «10 минут назад» — значит, пора публиковать
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        t = datetime.now(ZoneInfo(cfg["timezone"])) - timedelta(minutes=10)
        cfg["schedule"] = {"days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "times": [t.strftime("%H:%M")], "window_hours": 6}
        env = {"IG_ACCESS_TOKEN": "t", "THREADS_ACCESS_TOKEN": "t", "MEDIA_BASE_URL": "https://cdn.example.com", "GITHUB_ACTIONS": "",
               "IG_API_HOST": "", "IG_USER_ID": "", "MEDIA_GITHUB_REPO": "",
               "TELEGRAM_BOT_TOKEN": "", "TG_OWNER_ID": ""}  # не брать значения из .env
        with mock.patch.dict("os.environ", env), \
             mock.patch.object(history, "HISTORY", hist), \
             mock.patch.object(bot_main, "load_config", return_value=cfg), \
             mock.patch("bot.pipeline.generate_post", return_value=json.loads(json.dumps(FAKE_POST))), \
             mock.patch("bot.hosting._wait_public"), \
             mock.patch("bot.meta.requests.post", side_effect=post), \
             mock.patch("bot.meta.requests.get", side_effect=get), \
             mock.patch("bot.meta.time.sleep"):
            code = bot_main.main([])
            saved = json.loads(hist.read_text(encoding="utf-8"))
            # повторный запуск в тот же слот не должен публиковать снова
            n_before = len(calls)
            code2 = bot_main.main([])
            assert code2 == 0 and len(calls) == n_before, "повторный запуск опубликовал дубль"
    return code, calls, saved


def test_full_cycle_text_threads():
    code, calls, saved = run_full_cycle("text")
    assert code == 0
    ig_posts = [c for c in calls if c[0] == "POST" and "graph.instagram.com" in c[1]]
    th_posts = [c for c in calls if c[0] == "POST" and "graph.threads.net" in c[1]]
    items = [c for c in ig_posts if c[2].get("is_carousel_item") == "true"]
    carousel = [c for c in ig_posts if c[2].get("media_type") == "CAROUSEL"]
    assert len(items) == 8, len(items)                       # обложка + 6 + финальный
    assert all(c[2]["image_url"].startswith("https://cdn.example.com/media/") for c in items)
    assert len(carousel) == 1 and carousel[0][2]["children"].count(",") == 7
    assert "#планирование" in carousel[0][2]["caption"]
    assert any(c[1].endswith("/media_publish") for c in ig_posts)
    assert th_posts[0][2]["media_type"] == "TEXT" and th_posts[-1][1].endswith("/threads_publish")
    assert saved[-1]["ok"] and saved[-1]["instagram"]["permalink"]


def test_full_cycle_threads_carousel():
    code, calls, _ = run_full_cycle("carousel")
    assert code == 0
    th = [c for c in calls if c[0] == "POST" and "graph.threads.net" in c[1]]
    assert sum(1 for c in th if c[2].get("is_carousel_item") == "true") == 8
    assert any(c[2].get("media_type") == "CAROUSEL" for c in th)


def test_schedule():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from bot import schedule as S
    tz = ZoneInfo("Asia/Qyzylorda")
    cfg = {"schedule": {"days": ["mon", "wed"], "times": ["09:00", "18:30"], "window_hours": 6}}
    both = {"instagram", "threads"}
    wed = datetime(2026, 12, 9, 10, 7, tzinfo=tz)            # среда
    assert S.due_slot(cfg, wed, [], both) == ("2026-12-09 09:00", both)
    assert S.due_slot(cfg, datetime(2026, 12, 9, 8, 37, tzinfo=tz), [], both)[0] is None   # ещё рано
    assert S.due_slot(cfg, datetime(2026, 12, 9, 15, 37, tzinfo=tz), [], both)[0] is None  # окно 6 ч прошло
    assert S.due_slot(cfg, datetime(2026, 12, 10, 10, 7, tzinfo=tz), [], both)[0] is None  # четверг не в графике
    assert S.due_slot(cfg, datetime(2026, 12, 9, 19, 7, tzinfo=tz), [], both)[0] == "2026-12-09 18:30"
    # Instagram уже вышел — остаётся только Threads
    done = [{"slot": "2026-12-09 09:00", "instagram": {"id": "1"}}]
    assert S.due_slot(cfg, wed, done, both) == ("2026-12-09 09:00", {"threads"})
    # две неудачные попытки — больше не пробуем
    fails = [{"slot": "2026-12-09 09:00"}, {"slot": "2026-12-09 09:00"}]
    assert S.due_slot(cfg, wed, fails, both)[0] is None
    assert S.next_slot(cfg, wed).strftime("%d %H:%M") == "09 18:30"
    assert S.next_slot(cfg, datetime(2026, 12, 9, 20, 0, tzinfo=tz)).strftime("%a %H:%M") == "Mon 09:00"


def test_gemini_fallback():
    from bot import llm
    cfg = bot_main.load_config()
    good = json.dumps({**FAKE_POST}, ensure_ascii=False)
    seen = []

    def post(url, headers=None, json=None, timeout=None):
        seen.append((url, json["model"]))
        if json["model"] == "gemini-3.5-flash":
            return FakeResp({"error": {"message": "quota"}}, 429)
        return FakeResp({"choices": [{"message": {"content": "```json\n" + good + "\n```"}}]})

    with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "k"}), mock.patch("bot.llm.requests.post", side_effect=post):
        p = llm.generate_post(cfg, "рубрика", [])
    assert p["topic"] == FAKE_POST["topic"]
    assert seen[0][1] == "gemini-3.5-flash" and seen[1][1] == "gemini-2.5-flash"
    assert seen[0][0].startswith("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")


if __name__ == "__main__":
    test_schedule()
    test_gemini_fallback()
    test_full_cycle_text_threads()
    test_full_cycle_threads_carousel()
    print("OK")
