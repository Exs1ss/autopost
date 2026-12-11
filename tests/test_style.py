"""Тесты оформления по примерам без сети: палитра, контраст, PDF, шрифты, фото-фон и сценарий в боте.

    python -X utf8 tests/test_style.py
"""
from __future__ import annotations

import io
import json
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from PIL import Image, ImageDraw  # noqa: E402

from bot import slides, style  # noqa: E402
from bot import tgbot  # noqa: E402
import test_tgbot as T  # noqa: E402


def png(colors: list[tuple[str, float]], size=(400, 500)) -> bytes:
    """Картинка из горизонтальных полос: [(цвет, доля высоты)]."""
    img = Image.new("RGB", size, "#000000")
    d = ImageDraw.Draw(img)
    y = 0
    for c, share in colors:
        h = int(size[1] * share)
        d.rectangle([0, y, size[0], y + h], fill=c)
        y += h
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def pdf(pages: list[str]) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    for c in pages:
        page = doc.new_page(width=600, height=800)
        rgb = tuple(int(c[i : i + 2], 16) / 255 for i in (1, 3, 5))
        page.draw_rect(page.rect, color=rgb, fill=rgb)
        page.insert_text((50, 100), "Brand colors", fontsize=30, color=(1, 1, 1))
    return doc.tobytes()


def close(a: str, b: str, tol: int = 6) -> bool:
    return max(abs(x - y) for x, y in zip(style.to_rgb(a), style.to_rgb(b))) <= tol


class Tmp:
    """Временный ROOT со шрифтами и config.yaml для style/slides."""

    def __enter__(self):
        self.tmp = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "fonts", self.tmp / "fonts", ignore=shutil.ignore_patterns("custom"))
        self.p = [mock.patch.object(style, "ROOT", self.tmp), mock.patch.object(slides, "ROOT", self.tmp)]
        for p in self.p:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self.p:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------- функции ----------------
def test_colors():
    assert style.contrast("#FFFFFF", "#000000") > 20
    fixed = style.ensure_contrast("#333333", ["#222222"], 7)
    assert style.contrast(fixed, "#222222") >= 7
    fixed = style.ensure_contrast("#EEEEEE", ["#FFFFFF"], 4.5)
    assert style.contrast(fixed, "#FFFFFF") >= 4.5
    d = style.fix_design({"background": "#101010", "background_2": "nope", "text": "#151515", "muted": "#202020", "accent": "#181818"})
    assert d["background_2"] is None and style.contrast(d["text"], "#101010") >= 7 and style.contrast(d["accent"], "#101010") >= 3
    try:
        style.fix_design({"background": "red", "text": "#fff", "muted": "#aaa", "accent": "#f00"})
        raise AssertionError("неверный цвет принят")
    except style.StyleError:
        pass
    print("✓ контраст и проверка цветов")


def test_palette_and_heuristic():
    with Tmp():
        style.add_reference(png([("#0A1A3A", 0.7), ("#FF3366", 0.1), ("#FFFFFF", 0.2)]), "a.png")
        pal = style.palette(style.inbox())
        assert close(pal[0][0], "#0A1A3A") and pal[0][1] > 0.6, pal
        h = style.fix_design(style.heuristic(pal))
        assert close(h["background"], "#0A1A3A")
        assert close(h["accent"], "#FF3366"), h
        assert style.contrast(h["text"], h["background"]) >= 7
    print("✓ палитра с картинки и подбор без ИИ")


def test_inbox_pdf_and_limits():
    with Tmp():
        saved = style.add_reference(pdf(["#112233", "#445566", "#778899"]), "brandbook.pdf", "application/pdf")
        assert len(saved) == 3 and all(p.suffix == ".jpg" for p in saved)
        with Image.open(saved[0]) as im:
            assert im.getpixel((5, 5)) == (17, 34, 51) or max(abs(a - b) for a, b in zip(im.getpixel((5, 5)), (17, 34, 51))) < 4
        for i in range(15):
            style.add_reference(png([("#%02X0000" % (i * 10), 1.0)]), f"{i}.png")
        assert len(style.inbox()) == style.MAX_INBOX
        for bad, name in ((b"not an image", "x.png"), (b"%PDF-broken", "x.pdf"), (b"zip", "x.zip")):
            try:
                style.add_reference(bad, name)
                raise AssertionError(f"{name} принят")
            except style.StyleError:
                pass
        style.add_wish("акцент красный")
        assert "красный" in style.wishes()
        style.clear_inbox()
        assert not style.inbox() and not style.wishes()
    print("✓ подборка: PDF по страницам, лимит, ошибки, пожелания")


def test_analyze_ai_and_fallback():
    with Tmp():
        style.add_reference(png([("#FFFFFF", 0.8), ("#0057FF", 0.2)]), "a.png")
        seen = {}

        def fake(cfg, system, parts):
            seen["parts"] = parts
            return {"background": "#FFFFFF", "background_2": None, "text": "#EEEEEE", "muted": "#888888",
                    "accent": "#0057FF", "fonts_seen": ["Montserrat"], "background_photo": 1, "summary": "Чистый стиль."}

        with mock.patch("bot.llm.complete_json", side_effect=fake):
            prop = style.analyze({"ai": {}}, note="светлый фон")
        kinds = [k for k, _ in seen["parts"]]
        assert kinds == ["text", "image"], kinds
        assert "светлый фон" in seen["parts"][0][1] and "#FFFFFF" in seen["parts"][0][1]
        assert prop["source"] == "ai" and prop["design"]["accent"] == "#0057FF"
        assert style.contrast(prop["design"]["text"], "#FFFFFF") >= 7, "текст исправлен под светлый фон"
        assert prop["fonts_seen"] == ["Montserrat"] and prop["background_photo"] == style.inbox()[0].name

        with mock.patch("bot.llm.complete_json", side_effect=SystemExit("Не задана переменная окружения GEMINI_API_KEY")):
            prop2 = style.analyze({"ai": {}})
        assert prop2["source"] == "local" and "GEMINI" in prop2["ai_error"]
        assert close(prop2["design"]["background"], "#FFFFFF")
    print("✓ анализ: ИИ видит картинки и пожелания, без ИИ — запасной вариант")


def test_llm_parts():
    from bot import llm

    parts = [("text", "привет"), ("image", b"\xff\xd8x")]
    o = llm._parts_openai(parts)
    assert o[0] == {"type": "text", "text": "привет"} and o[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    a = llm._parts_anthropic(parts)
    assert a[1]["source"]["media_type"] == "image/jpeg"
    assert llm._parts_openai("строка") == "строка"
    print("✓ картинки уходят в ИИ в нужном формате")


def test_fonts_and_background_render():
    with Tmp() as t:
        info = style.save_font((ROOT / "fonts" / "Inter-Bold.otf").read_bytes(), "MyBrand.otf")
        assert info["cyrillic"] is True and info["path"].startswith("fonts/custom/") and style.find_font(info["id"])
        try:
            style.save_font(b"junk", "x.ttf")
            raise AssertionError("мусор принят как шрифт")
        except style.StyleError:
            pass
        style.add_reference(png([("#FF0000", 0.5), ("#00FF00", 0.5)], size=(800, 600)), "photo.jpg")
        bg = style.make_background(None)
        assert (t.tmp / bg).exists()
        design = {"background": "#000000", "text": "#FFFFFF", "muted": "#AAAAAA", "accent": "#FFCC00",
                  "font_title": info["path"], "font_body": "fonts/Inter-Regular.otf", "background_image": bg,
                  "background_overlay": 0.5}
        img = slides.Renderer(design, "@x").cover("Заголовок", "Подзаголовок", 3)
        top, bottom = img.getpixel((5, 5)), img.getpixel((5, 1340))
        assert top[0] > 90 and top[1] < 40, top  # красная половина фото просвечивает
        assert bottom[1] > 90 and bottom[0] < 40, bottom
        plain = slides.Renderer({**design, "background_image": "assets/nope.jpg"}, "@x").cover("З", "П", 3)
        assert plain.getpixel((5, 5)) == (0, 0, 0)
    print("✓ шрифты сохраняются, фото-фон рисуется под затемнением")


# ---------------- сценарий в боте ----------------
def photo_msg(file_id="F1", group=None, caption=None):
    m = {"message_id": 7, "from": {"id": T.OWNER}, "chat": {"id": T.OWNER, "type": "private"},
         "photo": [{"file_id": "small", "file_size": 10}, {"file_id": file_id, "file_size": 1000}]}
    if group:
        m["media_group_id"] = group
    if caption:
        m["caption"] = caption
    return {"update_id": 1, "message": m}


def doc_msg(name, mime, file_id="D1"):
    return {"update_id": 1, "message": {"message_id": 8, "from": {"id": T.OWNER}, "chat": {"id": T.OWNER, "type": "private"},
                                        "document": {"file_id": file_id, "file_name": name, "mime_type": mime, "file_size": 2000}}}


def test_bot_flow():
    files = {
        "F1": png([("#14213D", 0.75), ("#FCA311", 0.25)]),
        "F2": png([("#14213D", 0.6), ("#E5E5E5", 0.4)]),
        "D1": pdf(["#14213D", "#FCA311"]),
        "FONT": (ROOT / "fonts" / "Inter-Medium.otf").read_bytes(),
    }
    with T.Env() as e, Tmp() as t:
        shutil.copy(e.tmp / "config.yaml", t.tmp / "config.yaml")
        with mock.patch.object(tgbot, "CONFIG", t.tmp / "config.yaml"), \
             mock.patch.dict("os.environ", {"BOT_CONFIG": str(t.tmp / "config.yaml")}), \
             mock.patch.object(T.FakeTG, "download", lambda self_, fid, **k: files[fid], create=True), \
             mock.patch("bot.llm.complete_json", return_value={
                 "background": "#14213D", "background_2": "#0B1426", "text": "#FFFFFF", "muted": "#A8B0C0",
                 "accent": "#FCA311", "fonts_seen": [], "background_photo": 2, "summary": "Тёмно-синий с оранжевым."}):
            cfg = lambda: tgbot.load_config(t.tmp / "config.yaml")  # noqa: E731

            # альбом из двух фото — одно сообщение бота, которое обновляется
            e.bot.handle(photo_msg("F1", group="G", caption="акцент оранжевый"))
            n_sent = len(e.tg.sent())
            e.bot.handle(photo_msg("F2", group="G"))
            assert len(e.tg.sent()) == n_sent, "на второе фото альбома — правка, а не новое сообщение"
            assert "подборке примеров: <b>2</b>" in e.tg.last_text()
            assert "st:go" in e.tg.buttons()
            assert "оранжевый" in style.wishes()

            # PDF — страницы в подборку
            e.bot.handle(doc_msg("brand.pdf", "application/pdf", "D1"))
            assert len(style.inbox()) == 4 and "PDF: 2" in e.tg.last_text()

            # неизвестный файл
            e.bot.handle(doc_msg("x.zip", "application/zip", "Z"))
            assert "Не знаю" in e.tg.last_text()

            # подбор стиля → превью + предложение
            albums = len(e.tg.sent("sendMediaGroup"))
            e.bot.handle(T.cb("st:go"))
            assert len(e.tg.sent("sendMediaGroup")) == albums + 1, "пришёл пример слайдов"
            assert "#FCA311" in e.tg.last_text() and "st:applybg" in e.tg.buttons()
            assert cfg()["design"]["accent"] != "#FCA311", "до применения конфиг не меняется"

            # применить с фото-фоном
            e.bot.handle(T.cb("st:applybg"))
            d = cfg()["design"]
            assert d["background"] == "#14213D" and d["accent"] == "#FCA311" and d["background_2"] == "#0B1426"
            assert d["background_image"].startswith("assets/backgrounds/") and (t.tmp / d["background_image"]).exists()
            assert not style.inbox() and style.load_proposal() is None, "подборка очищена после применения"
            raw = (t.tmp / "config.yaml").read_text(encoding="utf-8")
            assert raw.index("background_image:") < raw.index("# --- Публикация"), "новые строки — внутри раздела design"
            text, markup = e.bot.section("design")
            assert "Фото фоном: да" in text and "st:nobg" in json.dumps(markup)

            # убрать фото-фон
            e.bot.handle(T.cb("st:nobg"))
            assert "background_image" not in cfg()["design"]
            assert "\n\n# --- Публикация ---\npublish:" in (t.tmp / "config.yaml").read_text(encoding="utf-8")

            # шрифт документом → кнопки → везде
            e.bot.handle(doc_msg("Brand.otf", "font/otf", "FONT"))
            btn = [b for b in e.tg.buttons() if b.startswith("sf:a:")][0]
            e.bot.handle(T.cb(btn))
            d = cfg()["design"]
            assert d["font_title"].startswith("fonts/custom/") and d["font_body"] == d["font_title"]
            assert "st:nofont" in json.dumps(e.bot.section("design")[1])
            e.bot.handle(T.cb("st:nofont"))
            assert cfg()["design"]["font_title"] == "fonts/Inter-ExtraBold.otf"

            # подбор без примеров
            e.bot.handle(T.cb("st:go"))
            assert "пуста" in e.tg.last_text()
            for s in ("design",):
                for row in e.bot.section(s)[1]["inline_keyboard"]:
                    for b in row:
                        assert len(b.get("callback_data", "").encode()) <= 64
    print("✓ бот: альбом, PDF, подбор, применение с фото-фоном, шрифт")


class Resp:
    def __init__(self, body: bytes, ctype: str, status: int = 200):
        self.body, self.status_code, self.headers = body, status, {"content-type": ctype}

    def iter_content(self, n):
        for i in range(0, len(self.body), n):
            yield self.body[i : i + n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


BIG = png([("#2B2D42", 0.7), ("#EF233C", 0.3)], size=(900, 700))
ICON = png([("#000000", 1.0)], size=(32, 32))
PAGE = b"""<html><head><meta property="og:image" content="/img/hero.png">
<meta name="theme-color" content="#2B2D42"><link rel="stylesheet" href="/s.css">
<style>.btn{background:#EF233C;color:#fff} .x{color:#EF233C}</style></head>
<body><img src="/favicon.png"><img data-src="https://cdn.site.com/a.png"><img src="/logo.svg"></body></html>"""
WEB = {
    "https://brand.com/": (PAGE, "text/html; charset=utf-8"),
    "https://brand.com/img/hero.png": (BIG, "image/png"),
    "https://brand.com/favicon.png": (ICON, "image/png"),
    "https://cdn.site.com/a.png": (BIG, "image/png"),
    "https://brand.com/s.css": (b"body{background:#2B2D42} a{color:#8D99AE}", "text/css"),
    "https://x.com/brand.pdf": (None, "application/pdf"),
    "https://x.com/pic.jpg": (BIG, "image/jpeg"),
    "https://colors.com/": (b"<html><style>h1{color:#123456} p{color:#123456} b{color:#FFAA00}</style></html>", "text/html"),
    "https://empty.com/": (b"<html><body>hi</body></html>", "text/html"),
}
SEEN: list[str] = []


def fake_get(url, headers=None, timeout=None, stream=False):
    SEEN.append(url)
    if url not in WEB:
        return Resp(b"", "text/html", 404)
    body, ctype = WEB[url]
    if body is None:
        body = pdf(["#2B2D42"])
    return Resp(body, ctype)


def test_from_url():
    with Tmp(), mock.patch("bot.style.requests.get", side_effect=fake_get):
        assert style.looks_like_file("https://x.com/a/b.PNG?x=1") and style.looks_like_file("https://x.com/brand.pdf")
        assert not style.looks_like_file("https://news.com/article/123")
        r = style.from_url("https://brand.com/")
        assert r["images"] == 2, r  # og:image + data-src; иконка и svg пропущены
        assert "https://brand.com/logo.svg" not in SEEN
        assert r["colors"][0] == "#2B2D42" and "#EF233C" in r["colors"] and "#FFFFFF" in r["colors"], r["colors"]
        assert "brand.com" in style.wishes() and "#EF233C" in style.wishes()
        assert len(style.from_url("https://x.com/brand.pdf")["saved"]) == 1
        assert style.from_url("https://x.com/pic.jpg")["images"] == 1
        r = style.from_url("https://colors.com/")
        assert r["images"] == 0 and r["colors"][0] == "#123456" and len(r["saved"]) == 1, "из цветов — образец"
        for bad in ("https://empty.com/", "https://nope.com/", "ftp://x.com/a.png"):
            try:
                style.from_url(bad)
                raise AssertionError(f"{bad} принят")
            except style.StyleError:
                pass
    print("✓ по ссылке: страница (картинки + цвета CSS), PDF, картинка, ошибки")


def test_bot_links():
    with T.Env() as e, Tmp(), mock.patch("bot.style.requests.get", side_effect=fake_get), \
         mock.patch("bot.llm._complete", side_effect=AssertionError("статью не должны генерировать")):
        e.bot.handle(T.msg("/style https://brand.com/ светлее"))
        assert "brand.com" in e.tg.last_text() and "картинок: 2" in e.tg.last_text(), e.tg.last_text()
        assert "st:go" in e.tg.buttons() and "светлее" in style.wishes()
        # прямая ссылка на картинку без команды — тоже пример оформления
        e.bot.handle(T.msg("https://x.com/pic.jpg"))
        assert "x.com" in e.tg.last_text() and len(style.inbox()) == 3
        # кнопка «По ссылке» → ответ ссылкой
        e.bot.handle(T.cb("st:link"))
        e.bot.handle(T.msg("https://x.com/brand.pdf", reply_to=T.prompt_of(e.tg)))
        assert len(style.inbox()) == 4
        e.bot.handle(T.msg("/style"))
        assert "st:link" in e.tg.buttons()
        e.bot.handle(T.msg("/style https://empty.com/"))
        assert "Пришлите скриншот" in e.tg.last_text()
    print("✓ бот: /style ссылка, прямая ссылка на картинку, кнопка «По ссылке»")


def test_github_mode_persists_assets():
    files = {"F1": png([("#14213D", 0.7), ("#FCA311", 0.3)]), "FONT": (ROOT / "fonts" / "Inter-Medium.otf").read_bytes()}
    with T.Env() as e, Tmp() as t:
        shutil.copy(e.tmp / "config.yaml", t.tmp / "config.yaml")
        persisted = []
        with mock.patch.object(tgbot, "CONFIG", t.tmp / "config.yaml"), \
             mock.patch.object(tgbot, "ROOT", t.tmp), \
             mock.patch.dict("os.environ", {"BOT_CONFIG": str(t.tmp / "config.yaml"), "GITHUB_ACTIONS": "true"}), \
             mock.patch.object(tgbot.Bot, "persist", lambda self_, paths, msg: persisted.append([str(x) for x in paths])), \
             mock.patch.object(T.FakeTG, "download", lambda self_, fid, **k: files[fid], create=True), \
             mock.patch("bot.llm.complete_json", side_effect=SystemExit("нет ключа")):
            assert "GitHub" in tgbot.help_text() and "секретах GitHub" in tgbot.keys_place()
            e.bot.handle(photo_msg("F1"))
            e.bot.handle(T.cb("st:go"))
            e.bot.handle(T.cb("st:applybg"))
            bg = [p for p in persisted if any("assets" in x for x in p)]
            cfgs = [i for i, p in enumerate(persisted) if any(x.endswith("config.yaml") for x in p)]
            assert bg and persisted.index(bg[0]) < cfgs[-1], "фото-фон сохраняется в репозиторий раньше конфига"
            e.bot.handle(doc_msg("Brand.otf", "font/otf", "FONT"))
            assert any("fonts" in x and "custom" in x for x in persisted[-1])
    with mock.patch.dict("os.environ", {"GITHUB_ACTIONS": ""}):
        assert "сервере" in tgbot.help_text() and ".env" in tgbot.keys_place()
    print("✓ режим GitHub: фото-фон и шрифты сохраняются в репозиторий, тексты про GitHub")


if __name__ == "__main__":
    for fn in (test_colors, test_palette_and_heuristic, test_inbox_pdf_and_limits, test_analyze_ai_and_fallback,
               test_llm_parts, test_fonts_and_background_render, test_bot_flow, test_from_url, test_bot_links, test_github_mode_persists_assets):
        fn()
    print("OK")
