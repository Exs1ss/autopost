"""Правка оформления обычными словами в боте (ИИ подменён).

    python -X utf8 tests/test_design_edit.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from bot import design_edit as DE  # noqa: E402
from bot import slides  # noqa: E402
import test_tgbot as T  # noqa: E402


def test_clean():
    plan = DE.clean({
        "is_design": True, "template": "news",
        "set": {"accent": "e54", "text": "#zzzzzz", "background_2": None, "background": None, "highlight": "Color",
                "blocks": "true", "title_scale": 5, "font_style": "serif", "background_image": None,
                "arrow_text": "свайп →", "hack": 1, "shapes": "triangle"},
        "content_slides": 20, "cta": False, "reply": "ok",
    })
    assert plan["set"] == {"accent": "#EE5544", "arrow_text": "свайп →"}, plan["set"]
    assert plan["layout"] == {"highlight": "color", "blocks": True, "title_scale": 1.3, "font_style": "serif"}
    assert sorted(plan["remove"]) == ["background_2", "background_image"], "обязательный фон не удаляется"
    assert plan["template"] == "news" and plan["carousel"] == {"content_slides": 8, "cta": False} and plan["changes"]
    assert not DE.clean({"is_design": True, "set": {"nope": 1}})["changes"]
    assert DE.looks_like_design("сделай акцент красным") and DE.looks_like_design("Убери круги")
    assert not DE.looks_like_design("Unity против Godot для новичка")
    assert "плохо читается" in DE.contrast_warning({"background": "#FFFFFF", "text": "#EEEEEE"})
    assert DE.contrast_warning({"background": "#000000", "text": "#FFFFFF"}) == ""
    # в запросе к ИИ — текущее оформление, варианты и шаблоны
    p = DE._prompt({"design": {"background": "#000000", "font_title": "fonts/Inter-ExtraBold.otf"}, "carousel": {}}, "фон синий")
    assert "«фон синий»" in p and "news (Новости)" in p and "sun" in p and "Inter-ExtraBold" not in p
    print("✓ правка словами: проверка плана от ИИ")


def answer(**kw) -> dict:
    return {"is_design": True, "template": None, "set": {}, "content_slides": None, "cta": None,
            "reply": "Сделал акцент красным.", "cannot": "", **kw}


def test_bot_design_by_text():
    with T.Env() as e, mock.patch.object(slides, "icon", lambda _e: None):
        before = e.cfg()["design"]["accent"]
        with mock.patch.object(DE, "complete_json", return_value=answer(set={"accent": "#E5484D"})) as cj:
            e.bot.handle(T.msg("сделай акцент красным"))
        cj.assert_called_once()
        assert e.cfg()["design"]["accent"] == "#E5484D"
        assert "✅ Сделал акцент красным." in json.dumps(e.tg.calls[-2:], ensure_ascii=False) or \
               any("Сделал акцент" in json.dumps(p, ensure_ascii=False) for m, p in e.tg.calls if m == "editMessageText")
        assert e.tg.sent("sendMediaGroup"), "после правки — пример слайдов"
        assert "st:undo" in json.dumps(e.bot.section("design")[1])
        # отмена
        e.bot.handle(T.cb("st:undo"))
        assert e.cfg()["design"]["accent"] == before
        assert "Вернул" in json.dumps([p for m, p in e.tg.calls if m == "sendMessage"][-1], ensure_ascii=False)
        e.bot.handle(T.cb("st:undo"))
        assert "Нечего отменять" in e.tg.last_text()

        # шаблон + шрифт + число слайдов + убрать градиент
        with mock.patch.object(DE, "complete_json", return_value=answer(
                template="news", set={"font_style": "serif", "background_2": None}, content_slides=5, reply="Новости.")):
            e.bot.handle(T.msg("формат как новости, шрифт с засечками, 5 слайдов"))
        d = e.cfg()["design"]
        assert d["header"] == "brand" and d["blocks"] is True and "PlayfairDisplay" in d["font_title"]
        assert "background_2" not in d and e.cfg()["carousel"]["content_slides"] == 5
        e.bot.handle(T.cb("st:undo"))
        assert "header" not in e.cfg()["design"] and e.cfg()["carousel"]["content_slides"] != 5

        # похоже на оформление, но это тема поста → пишем пост
        n_albums = len(e.tg.sent("sendMediaGroup"))
        with mock.patch.object(DE, "complete_json", return_value={"is_design": False, "reply": "", "cannot": ""}):
            e.bot.handle(T.msg("Как выбрать цвет для персонажа"))
        assert list((e.tmp / "state" / "drafts").glob("*.json")), "создан черновик поста"
        assert len(e.tg.sent("sendMediaGroup")) == n_albums + 1

        # без слов про оформление ИИ оформления не спрашиваем
        with mock.patch.object(DE, "complete_json") as cj:
            e.bot.handle(T.msg("Unity против Godot для новичка"))
        cj.assert_not_called()

        # кнопка «Изменить словами» → непонятная просьба
        e.bot.handle(T.cb("st:say"))
        with mock.patch.object(DE, "complete_json", return_value={"is_design": False, "cannot": "Размер 4:5 менять нельзя."}):
            e.bot.handle(T.msg("сделай квадрат", reply_to=T.prompt_of(e.tg)))
        edits = [p for m, p in e.tg.calls if m == "editMessageText"]
        assert "4:5" in edits[-1]["text"] and "Примеры" in edits[-1]["text"]
        e.bot.handle(T.cb("st:say"))
        with mock.patch.object(DE, "complete_json", return_value={"is_design": False}):
            e.bot.handle(T.msg("абв", reply_to=T.prompt_of(e.tg)))
        assert "Не понял" in [p for m, p in e.tg.calls if m == "editMessageText"][-1]["text"]
    print("✓ бот: правка оформления словами, отмена, тема поста не путается")


def test_reply_to_draft_redraws():
    with T.Env() as e, mock.patch.object(slides, "icon", lambda _e: None):
        e.bot.handle(T.msg("Плейтесты"))
        drafts = list((e.tmp / "state" / "drafts").glob("*.json"))
        did = drafts[0].stem
        d0 = json.loads(drafts[0].read_text(encoding="utf-8"))
        first = (e.tmp / d0["slides"][0]).read_bytes()
        # ответ на сообщение черновика (у него кнопки с id черновика)
        draft_msg = [p for m, p in e.tg.calls if m == "sendMessage" and f"r:{did}" in json.dumps(p.get("reply_markup") or {})][-1]
        upd = T.msg("фон сделай бордовым")
        upd["message"]["reply_to_message"] = {"message_id": 7, "from": {"is_bot": True}, "text": "📝 Черновик",
                                              "reply_markup": draft_msg["reply_markup"]}
        n = len(e.tg.sent("sendMediaGroup"))
        with mock.patch.object(DE, "complete_json", return_value=answer(set={"background": "#5A1020"}, reply="Фон бордовый.")):
            e.bot.handle(upd)
        assert e.cfg()["design"]["background"] == "#5A1020"
        d1 = json.loads(drafts[0].read_text(encoding="utf-8"))
        assert d1["slides"] == d0["slides"] and (e.tmp / d1["slides"][0]).read_bytes() != first, "черновик перерисован"
        assert len(e.tg.sent("sendMediaGroup")) == n + 1
        assert d1["caption"] == d0["caption"], "текст поста не меняется"
        # кнопка «Перерисовать» у черновика
        assert f"rd:{did}" in e.tg.buttons()
        e.bot.handle(T.cb(f"rd:{did}"))
        assert len(e.tg.sent("sendMediaGroup")) == n + 2
    print("✓ ответ на черновик просьбой про оформление — черновик перерисован")


if __name__ == "__main__":
    test_clean()
    test_bot_design_by_text()
    test_reply_to_draft_redraws()
    print("OK")
