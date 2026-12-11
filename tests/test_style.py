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
            e.bot.handle(doc_msg("x.exe", "application/octet-stream", "Z"))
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

def zipped(files: dict[str, bytes]) -> bytes:
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
    return buf.getvalue()


THEME = b"""<a:theme><a:themeElements><a:clrScheme name="Brand"><a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>
<a:accent1><a:srgbClr val="7B2CBF"/></a:accent1><a:accent2><a:srgbClr val="FF6B35"/></a:accent2></a:clrScheme>
<a:fontScheme><a:majorFont><a:latin typeface="Montserrat"/></a:majorFont><a:minorFont><a:latin typeface="Calibri"/></a:minorFont>
</a:fontScheme></a:themeElements></a:theme>"""
OFFICE_THEME = b'<a:clrScheme name="Office"><a:accent1><a:srgbClr val="4472C4"/></a:accent1><a:accent2><a:srgbClr val="ED7D31"/></a:accent2></a:clrScheme>'


def brand_zip() -> bytes:
    font = (ROOT / "fonts" / "Inter-Medium.otf").read_bytes()
    files = {f"Brand/photos/{i:02}.png": png([("#%02X3050" % (i * 8), 1.0)]) for i in range(30)}
    files.update({
        "Brand/guide.pdf": pdf(["#1D3557", "#E63946", "#1D3557"]),
        "Brand/fonts/Inter-Medium.otf": font,
        "Brand/colors.css": b":root{--main:#1D3557;--accent:#E63946} .a{color:#E63946}",
        "Brand/logo.svg": b'<svg><path fill="#E63946"/></svg>',
        "Brand/icon.png": png([("#000000", 1.0)], size=(40, 40)),
        "Brand/logo.eps": b"%!PS",
        "__MACOSX/Brand/._01.png": b"junk",
        "Brand/deck.pptx": zipped({"ppt/theme/theme1.xml": THEME, "ppt/media/image1.png": png([("#7B2CBF", 1.0)])}),
    })
    return zipped(files)


def test_bundles():
    with Tmp() as t:
        assert style.kind_of("a.pptx") == "zip" and style.kind_of("a.svg", "image/svg+xml") == "text"
        assert style.kind_of("noext", "", b"%PDF-1.4") == "pdf" and style.kind_of("x.exe") == "other"
        # ZIP с папкой брендбука: PDF, фото (равномерно), шрифт, CSS/SVG, презентация с темой
        b = style.from_file(brand_zip(), "Brand.zip", "application/zip")
        assert len(b.saved) == style.MAX_INBOX and b.pages == 3, (len(b.saved), b.pages)
        assert b.extra > 0, "лишние фото не взяты"
        assert [f["family"] for f in b.fonts] == ["Inter Medium"] and (t.tmp / b.fonts[0]["path"]).exists()
        assert b.top_colors[0] in ("#7B2CBF", "#FF6B35") and "#E63946" in b.top_colors, b.top_colors
        assert "Montserrat" in b.font_names and "Calibri" not in b.font_names
        assert ".eps" in style.skipped_summary(b.skipped) and not any("__MACOSX" in x for x in b.skipped)
        assert "#E63946" in style.wishes() and "Montserrat" in style.wishes()
        assert len(style.inbox()) == style.MAX_INBOX
        # тема Office по умолчанию — не фирменные цвета
        assert style._office_theme(OFFICE_THEME)[0] == []
        # только CSS — образец цветов
        style.clear_inbox()
        b = style.from_file(b"body{background:#101820;color:#FEE715}", "brand.css")
        assert b.images == 0 and b.swatch and b.top_colors[:2] == ["#101820", "#FEE715"]
        for bad, name in ((b"zzz", "x.zip"), (b"MZ", "x.exe")):
            try:
                style.from_file(bad, name)
                raise AssertionError(name)
            except style.StyleError:
                pass

        # папка на компьютере
        style.clear_inbox()
        src = t.tmp / "Мой брендбук"
        (src / "фото").mkdir(parents=True)
        (src / ".git").mkdir()
        (src / ".git" / "x.png").write_bytes(png([("#FF0000", 1.0)]))
        for i in range(3):
            (src / "фото" / f"{i}.jpg").write_bytes(png([("#0B3D91", 0.7), ("#FC3D21", 0.3)]))
        (src / "brand.pdf").write_bytes(pdf(["#0B3D91"]))
        (src / "readme.docx").write_bytes(zipped({"word/theme/theme1.xml": THEME}))
        assert style.find_path(f'"{src}"') == str(src) and style.find_path("C:\\Users\\x y\\Бренд\nсветлее") == "C:\\Users\\x y\\Бренд"
        assert style.find_path("/start") is None and style.find_path("https://x.com/a") is None
        assert style.find_path("~/Brand") == "~/Brand"
        b = style.from_path(f'"{src}"')
        assert b.source == "Мой брендбук" and b.images == 4 and b.pages == 1 and "#7B2CBF" in b.top_colors
        assert not any(".git" in str(x) for x in b.skipped)
        b = style.from_path(str(src / "brand.pdf"))
        assert b.pages == 1
        for bad in (str(t.tmp / "нет такой"), str(t.tmp / "empty")):
            (t.tmp / "empty").mkdir(exist_ok=True)
            try:
                style.from_path(bad)
                raise AssertionError(bad)
            except style.StyleError:
                pass
    print("✓ ZIP, папка на компьютере, PPTX/DOCX-темы, CSS/SVG, шрифты из папки")


FOLDER_HTML = """<html><head><title>Brand Kit</title></head><body><div class="flip-entries">
<div class="flip-entry" id="entry-SUBFOLDER0001"><div class="flip-entry-info"><a href="https://drive.google.com/drive/folders/SUBFOLDER0001"><div class="flip-entry-title">Logos</div></a></div></div>
<div class="flip-entry" id="entry-FILEPNG00001"><div class="flip-entry-info"><a href="https://drive.google.com/file/d/FILEPNG00001/view?usp=drive_web"><div class="flip-entry-title">cover.png</div></a></div></div>
<div class="flip-entry" id="entry-SLIDES000001"><div class="flip-entry-info"><a href="https://docs.google.com/presentation/d/SLIDES000001/edit?usp=drive_web"><div class="flip-entry-title">Guidelines</div></a></div></div>
<div class="flip-entry" id="entry-FILEEPS00001"><div class="flip-entry-info"><a href="https://drive.google.com/file/d/FILEEPS00001/view?usp=drive_web"><div class="flip-entry-title">logo.eps</div></a></div></div>
</div></body></html>"""
SUB_HTML = """<html><head><title>Logos</title></head><body><div class="flip-entries">
<div class="flip-entry" id="entry-FILEFONT0001"><div class="flip-entry-info"><a href="https://drive.google.com/file/d/FILEFONT0001/view"><div class="flip-entry-title">Inter-Medium.otf</div></a></div></div>
</div></body></html>"""


def test_drive_and_site_assets():
    dl = "https://drive.usercontent.google.com/download?id={}&export=download&confirm=t"
    web = {
        "https://drive.google.com/embeddedfolderview?id=FOLDER000001": (FOLDER_HTML.encode(), "text/html"),
        "https://drive.google.com/embeddedfolderview?id=SUBFOLDER0001": (SUB_HTML.encode(), "text/html"),
        dl.format("FILEPNG00001"): (BIG, "application/octet-stream", 'attachment; filename="cover.png"'),
        dl.format("FILEFONT0001"): ((ROOT / "fonts" / "Inter-Medium.otf").read_bytes(), "application/octet-stream", 'attachment; filename="Inter-Medium.otf"'),
        dl.format("CLOSED000001"): (b"<html>sign in</html>", "text/html"),
        dl.format("BIGFILE00001"): (b'<html><form id="download-form" action="https://drive.usercontent.google.com/download" method="get">'
                                     b'<input type="hidden" name="id" value="BIGFILE00001"><input type="hidden" name="uuid" value="u1"></form></html>', "text/html"),
        "https://drive.usercontent.google.com/download?id=BIGFILE00001&uuid=u1": (None, "application/pdf", "attachment; filename*=UTF-8''%D0%91%D1%80%D0%B5%D0%BD%D0%B4.pdf"),
        "https://docs.google.com/presentation/d/SLIDES000001/export/pdf": (None, "application/pdf"),
        "https://studio.com/": (b'<html><body><a href="https://studio.com/files/Brandbook.pdf">Brand guidelines</a>'
                                b'<a href="/files/report.pdf">Annual report</a><a href="https://drive.google.com/drive/folders/FOLDER000001">Press kit</a>'
                                b'<div style="background-image:url(/bg.jpg)"></div></body></html>', "text/html"),
        "https://studio.com/files/Brandbook.pdf": (None, "application/pdf"),
        "https://studio.com/bg.jpg": (BIG, "image/jpeg"),
    }
    seen: list[str] = []

    def get(url, headers=None, timeout=None, stream=False):
        seen.append(url)
        if url not in web:
            return Resp(b"", "text/html", 404)
        body, ctype, *cd = web[url]
        r = Resp(pdf(["#2B2D42", "#EF233C"]) if body is None else body, ctype)
        if cd:
            r.headers["content-disposition"] = cd[0]
        return r

    assert style.drive_link("https://drive.google.com/drive/u/0/folders/FOLDER000001?usp=sharing") == ("folder", "FOLDER000001")
    assert style.drive_link("https://drive.google.com/file/d/FILEPNG00001/view") == ("file", "FILEPNG00001")
    assert style.drive_link("https://drive.google.com/open?id=FILEPNG00001") == ("file", "FILEPNG00001")
    assert style.drive_link("https://docs.google.com/presentation/d/SLIDES000001/edit#slide=id.p") == ("presentation", "SLIDES000001")
    assert style.drive_link("https://example.com/file/d/x") is None
    with Tmp(), mock.patch("bot.style.requests.get", side_effect=get):
        b = style.from_url("https://drive.google.com/drive/folders/FOLDER000001")
        assert b.source == "Brand Kit" and b.images == 3 and b.pages == 2, (b.source, b.images, b.pages)
        assert [f["family"] for f in b.fonts] == ["Inter Medium"], "шрифт из подпапки"
        assert not any("FILEEPS00001" in u for u in seen), ".eps даже не скачиваем"
        assert style.from_url("https://drive.google.com/file/d/BIGFILE00001/view").source == "Бренд.pdf"
        try:
            style.from_url("https://drive.google.com/file/d/CLOSED000001/view")
            raise AssertionError("закрытый файл принят")
        except style.StyleError as e:
            assert "Все, у кого есть ссылка" in str(e)
        try:
            style.from_url("https://drive.google.com/drive/folders/NOPE00000001")
            raise AssertionError
        except style.StyleError as e:
            assert "доступ" in str(e)
        # сайт: фон из CSS + ссылки на брендбук (PDF) и пресс-кит (Google Диск), отчёт не берём
        style.clear_inbox()
        seen.clear()
        b = style.from_url("https://studio.com/")
        assert "https://studio.com/files/Brandbook.pdf" in seen and "https://studio.com/files/report.pdf" not in seen
        assert "https://drive.google.com/embeddedfolderview?id=FOLDER000001" in seen
        assert b.pages >= 2 and b.images >= 4, (b.images, b.pages)
    print("✓ Google Диск: папка с подпапками, файл, презентация, большой файл, закрытый доступ; сайт с брендбуком")


def test_bot_paths_and_drive():
    with T.Env() as e, Tmp() as t, mock.patch("bot.llm._complete", side_effect=AssertionError("пост не нужен")):
        src = t.tmp / "Brand Folder"
        src.mkdir()
        (src / "a.png").write_bytes(BIG)
        (src / "Inter-Medium.otf").write_bytes((ROOT / "fonts" / "Inter-Medium.otf").read_bytes())
        # путь без команды (как из «Копировать как путь»), пожелание — на следующей строке
        e.bot.handle(T.msg(f'"{src}"\nакцент жёлтый'))
        txt = e.tg.last_text()
        assert "Brand Folder" in txt and "картинок: 1" in txt and "Inter Medium" in txt, txt
        assert any(b.startswith("sf:t:") for b in e.tg.buttons()) and "st:go" in e.tg.buttons()
        assert "жёлтый" in style.wishes()
        # кнопка «Папка» → ответ путём
        e.bot.handle(T.cb("st:folder"))
        e.bot.handle(T.msg(str(src / "a.png"), reply_to=T.prompt_of(e.tg)))
        assert len(style.inbox()) == 2
        e.bot.handle(T.msg("/style C:\\нет\\такой папки"))
        assert "не нашёл" in e.tg.last_text()
        # ZIP документом
        files = {"Z": brand_zip()}
        with mock.patch.object(T.FakeTG, "download", lambda self_, fid, **k: files[fid], create=True):
            e.bot.handle(doc_msg("Brand.zip", "application/zip", "Z"))
        assert "PDF: 3" in e.tg.last_text() or "страниц PDF: 3" in e.tg.last_text(), e.tg.last_text()
        # ссылка на Google Диск без команды — в стиль, а не в пост
        with mock.patch.object(style, "from_url", return_value=style.Bundle("Kit")) as fu, \
             mock.patch.object(style, "_finish", side_effect=lambda b, empty="": b):
            e.bot.handle(T.msg("https://drive.google.com/drive/folders/FOLDER000001"))
            assert fu.called
    print("✓ бот: путь к папке, кнопка «Папка», ZIP документом, ссылка на Google Диск")


BASE = {"background": "#101828", "background_2": "#1D2939", "text": "#FFFFFF", "muted": "#98A2B3", "accent": "#F79009",
        "font_title": "fonts/Inter-ExtraBold.otf", "font_body": "fonts/Inter-Regular.otf", "font_medium": "fonts/Inter-Medium.otf"}


def test_layouts_render():
    with Tmp():
        long_text = "• Пункт один про механику\n• Пункт два\n" + "Длинный текст слайда, который должен переноситься. " * 6
        # по умолчанию — прежний вид; все варианты всех параметров рисуются без ошибок
        combos = [{}] + [{k: v} for k, opts in slides.LAYOUT_OPTIONS.items() for v in opts[1:]]
        combos += [{"card": True}, {"title_scale": 1.3, "title_case": "upper"}, {"arrow_text": ""}]
        combos += [style.template_layout(k) for k in style.TEMPLATES]
        for c in combos:
            d = style.layout_design(c, BASE) if "font_style" in c else {**BASE, **c}
            r = slides.Renderer(d, "@handle")
            for im in (r.cover("Заголовок обложки", "Подзаголовок", 6), r.content(3, "Заголовок слайда", long_text, 3, 6),
                       r.cta("Подпишись", "Каждый день — польза", 5, 6)):
                assert im.size == (1080, 1350)
        # разные макеты дают разные картинки
        a = slides.Renderer(BASE, "@h").content(1, "Т", "текст", 1, 5).tobytes()
        b = slides.Renderer({**BASE, "layout": "center", "number": "circle"}, "@h").content(1, "Т", "текст", 1, 5).tobytes()
        assert a != b
        # все шрифтовые пары есть и с кириллицей
        for k, specs in slides.FONT_PRESETS.items():
            for spec in specs:
                assert slides.font_exists(spec), spec
            f = slides.load_font(slides.Renderer._path(specs[0]), 40)
            assert style._has_cyrillic(f), k
        # переменный шрифт: @800 толще, чем @400
        thin = slides.load_font(slides.Renderer._path("fonts/lib/Montserrat.ttf@400"), 60).getmask("Ж").getbbox()
        bold = slides.load_font(slides.Renderer._path("fonts/lib/Montserrat.ttf@800"), 60).getmask("Ж").getbbox()
        assert bold[2] - bold[0] > thin[2] - thin[0]
        # в Comfortaa нет «→» — стрелку рисуем запасным шрифтом
        r = slides.Renderer(style.layout_design({"font_style": "rounded"}, BASE), "@h")
        assert r.f_arrow.endswith("Inter-Medium.otf")
        # неверные значения → по умолчанию
        lay = slides.layout_of({"layout": "diagonal", "title_scale": "99", "card": "yes"})
        assert lay["layout"] == "left" and lay["title_scale"] == 1.3 and lay["card"] is True
        assert style.fix_layout({"layout": "center", "number": "xxx", "font_style": "Рукописный"}) == \
            {"layout": "center", "number": "big", "font_style": "handwritten"}
        assert style.fix_layout({"background": "#000000"}) == {}
        assert "по центру" in style.describe_layout(style.template_layout("soft"))
    print("✓ макеты: все варианты рисуются, шаблоны, шрифтовые пары с кириллицей, толщина, запасная стрелка")


def test_bot_layout():
    files = {"F1": png([("#14213D", 0.75), ("#FCA311", 0.25)])}
    ai = {"background": "#14213D", "background_2": None, "text": "#FFFFFF", "muted": "#A8B0C0", "accent": "#FCA311",
          "layout": "center", "number": "circle", "shapes": "circles", "card": True, "font_style": "rounded",
          "summary": "Мягкий округлый стиль."}
    with T.Env() as e, Tmp() as t:
        shutil.copy(e.tmp / "config.yaml", t.tmp / "config.yaml")
        with mock.patch.object(tgbot, "CONFIG", t.tmp / "config.yaml"), \
             mock.patch.dict("os.environ", {"BOT_CONFIG": str(t.tmp / "config.yaml")}), \
             mock.patch.object(T.FakeTG, "download", lambda self_, fid, **k: files[fid], create=True), \
             mock.patch("bot.llm.complete_json", return_value=ai) as cj:
            cfg = lambda: tgbot.load_config(t.tmp / "config.yaml")["design"]  # noqa: E731
            e.bot.handle(photo_msg("F1"))
            e.bot.handle(T.cb("st:go"))
            assert "Макет:" in e.tg.last_text() and "по центру" in e.tg.last_text() and "Comfortaa" in e.tg.last_text()
            assert "layout" not in cfg(), "до применения макет не меняется"
            e.bot.handle(T.cb("st:go"))  # другой вариант — ИИ знает, какой макет уже предлагали
            prompt = cj.call_args[0][2][0][1]
            assert '"layout": "center"' in prompt and '"font_style": "rounded"' in prompt
            e.bot.handle(T.cb("st:apply"))
            d = cfg()
            assert d["layout"] == "center" and d["number"] == "circle" and d["card"] is True
            assert d["font_title"] == "fonts/lib/Comfortaa.ttf@700"
            assert "по центру" in e.bot.section("design")[0]
            # шаблоны: меню → пример → применить (сбрасывает остальные параметры)
            e.bot.handle(T.cb("st:tpl"))
            assert "st:tp:tech" in e.tg.buttons()
            albums = len(e.tg.sent("sendMediaGroup"))
            e.bot.handle(T.cb("st:tp:tech"))
            assert len(e.tg.sent("sendMediaGroup")) == albums + 1 and "st:ta:tech" in e.tg.buttons()
            assert cfg()["layout"] == "center", "пример не меняет конфиг"
            e.bot.handle(T.cb("st:ta:tech"))
            d = cfg()
            assert "layout" not in d and "card" not in d and d["pattern"] == "grid" and d["title_case"] == "upper"
            assert d["font_title"].startswith("fonts/lib/JetBrainsMono")
            e.bot.handle(T.cb("st:ta:classic"))
            d = cfg()
            assert not any(k in d for k in slides.LAYOUT_DEFAULTS) and d["font_title"] == "fonts/Inter-ExtraBold.otf"
            raw = (t.tmp / "config.yaml").read_text(encoding="utf-8")
            assert "\n\n# --- Публикация ---\npublish:" in raw
            # шрифты
            e.bot.handle(T.cb("st:fonts"))
            assert "st:fn:serif" in e.tg.buttons()
            e.bot.handle(T.cb("st:fn:serif"))
            assert cfg()["font_body"] == "fonts/lib/Lora.ttf@400"
            for row in e.bot.section("design")[1]["inline_keyboard"]:
                for b in row:
                    assert len(b.get("callback_data", "").encode()) <= 64
    print("✓ бот: ИИ подбирает макет, «другой вариант», применение, шаблоны, шрифты")


def test_highlight_and_vary():
    from bot import llm

    with Tmp():
        txt = "Главное — **проверить, весело ли** играть, а не красота."
        plain_ = txt.replace("**", "")
        r0 = slides.Renderer(BASE, "@h")
        # без плашек отметки не видны: картинка как у текста без звёздочек
        assert r0.content(1, "Т", txt, 1, 5).tobytes() == r0.content(1, "Т", plain_, 1, 5).tobytes()
        assert r0.cover("Игра за **30 дней**", "п", 5).tobytes() == r0.cover("Игра за 30 дней", "п", 5).tobytes()
        rw = slides.Renderer({**BASE, "highlight": "words"}, "@h")
        assert rw.content(1, "Т", txt, 1, 5).tobytes() != rw.content(1, "Т", plain_, 1, 5).tobytes(), "слова на плашке"
        # перенос считается по тексту без звёздочек
        f = slides.load_font(slides.Renderer._path(BASE["font_body"]), 40)
        assert slides.Renderer._wrap("**а б в**", f, 2000) == ["**а** **б** **в**"]
        # заголовок на плашке: title — везде, mixed — на обложке и каждом третьем слайде
        rt = slides.Renderer({**BASE, "highlight": "title"}, "@h")
        assert rt.content(1, "Заголовок", "т", 1, 5).tobytes() != r0.content(1, "Заголовок", "т", 1, 5).tobytes()
        rm = slides.Renderer({**BASE, "highlight": "mixed"}, "@h")
        assert rm.content(1, "Заголовок", "т", 1, 5).tobytes() == rw.content(1, "Заголовок", "т", 1, 5).tobytes()
        assert rm.content(2, "Заголовок", "т", 2, 5).tobytes() != rw.content(2, "Заголовок", "т", 2, 5).tobytes()
        # текст на плашке читается: цвет — фон или текст, что контрастнее с акцентом
        assert slides.Renderer({**BASE, "accent": "#FFD400"}, "@h").on_accent == slides._hex(BASE["background"])
        assert slides.Renderer({**BASE, "accent": "#1A1AFF"}, "@h").on_accent == slides._hex(BASE["text"])
        # разное расположение: первый слайд как обычно, второй — текст ниже, третий — по центру
        rv = slides.Renderer({**BASE, "vary": True, "number": "none"}, "@h")

        def first_text_row(im):
            g = im.convert("L")
            for y in range(150, 1200):
                if any(g.getpixel((x, y)) > 200 for x in range(96, 900, 3)):
                    return y
            return None

        ys = [first_text_row(rv.content(i, "Заголовок", "Короткий текст", i, 6)) for i in (1, 2, 3, 4)]
        assert ys[0] < ys[2] < ys[1] and ys[3] == ys[0], ys
        assert rv.content(1, "З", "т", 1, 6).tobytes() == slides.Renderer({**BASE, "number": "none"}, "@h").content(1, "З", "т", 1, 6).tobytes()
        assert slides.layout_of({"vary": "true"})["vary"] and not slides.layout_of({})["vary"]
        # вперемешку: шаблоны и описание
        assert "плашки" in style.describe_layout({"highlight": "mixed", "vary": True})
        assert style.fix_layout({"highlight": "words", "vary": True}) == {"highlight": "words", "vary": True}
    # ИИ, который пишет пост: отметки только в слайдах и не больше двух
    assert llm._marks("a **b c** d **e** f **g** h", 2) == "a **b c** d **e** f g h"
    assert llm._marks("**ok** и ** лишние", 2) == "**ok** и  лишние" and llm._marks("**x**", 0) == "x"
    data = llm._validate({"topic": "t", "cover": {"title": "**A** **B**", "subtitle": "**s**"},
                          "slides": [{"title": "**t**", "text": "**1** **2** **3**"}] * 2,
                          "instagram_caption": "**жирный**", "hashtags": ["x"], "threads_text": "**th**"}, 2)
    assert data["cover"] == {"title": "**A** B", "subtitle": "s", "tag": "", "emoji": "", "badge": ""} \
        and data["slides"][0] == {"title": "**t**", "text": "**1** **2** 3", "emoji": ""}
    assert data["instagram_caption"] == "жирный" and data["threads_text"] == "th"
    print("✓ плашки под словами и заголовками, чередование расположения, отметки в тексте поста")


def test_bot_highlight_buttons():
    with T.Env() as e, Tmp() as t:
        shutil.copy(e.tmp / "config.yaml", t.tmp / "config.yaml")
        with mock.patch.object(tgbot, "CONFIG", t.tmp / "config.yaml"), \
             mock.patch.dict("os.environ", {"BOT_CONFIG": str(t.tmp / "config.yaml")}):
            cfg = lambda: tgbot.load_config(t.tmp / "config.yaml")["design"]  # noqa: E731
            assert "st:hl" in json.dumps(e.bot.section("design")[1]) and "Плашки: нет" in json.dumps(e.bot.section("design")[1], ensure_ascii=False)
            seen = []
            for _ in range(5):
                e.bot.handle(T.cb("st:hl"))
                seen.append(cfg().get("highlight"))
            assert seen == ["words", "title", "mixed", "color", None], seen
            albums = e.tg.sent("sendMediaGroup")
            assert albums and len(albums[-1]["media"]) == 4, "пример: обложка + 3 слайда"
            e.bot.handle(T.cb("st:vary"))
            assert cfg()["vary"] is True and "✅ Разное расположение" in json.dumps(e.bot.section("design")[1], ensure_ascii=False)
            e.bot.handle(T.cb("st:vary"))
            assert "vary" not in cfg()
            assert "\n\n# --- Публикация ---\npublish:" in (t.tmp / "config.yaml").read_text(encoding="utf-8")
    print("✓ бот: кнопки «Плашки» и «Разное расположение»")


def test_news_design():
    """Новостной макет: шапка со счётчиком, 3D-иконка, значок и тег на обложке, слова цветом."""
    base = {"background": "#0E1F4D", "text": "#FFFFFF", "muted": "#8FA3D6", "accent": "#F3B136",
            "font_title": "fonts/Inter-ExtraBold.otf", "font_body": "fonts/Inter-Regular.otf"}
    news = {**base, **{k: v for k, v in style.template_layout("news").items() if k != "font_style"}}
    fake = Image.new("RGBA", (256, 256), (200, 120, 60, 255))
    calls = []

    def fake_icon(e):
        calls.append(e)
        return fake if e == "📦" else None

    with mock.patch.object(slides, "icon", fake_icon):
        r = slides.Renderer(news, "@acc")
        plain_ = r.cover("Пошлина и НДС", "п", 8)
        full = r.cover("Пошлина и НДС на заказы **с Pinduoduo**", "Что меняется", 8, "С 1 января 2027", "📦", "+ НДС 16%")
        # иконка нарисована: в её области есть «коробочный» цвет
        assert (200, 120, 60) in [full.getpixel((x, y)) for x in range(560, 860, 10) for y in range(240, 520, 10)]
        assert plain_.tobytes() != full.tobytes()
        # шапка: линия прогресса акцентом слева, длина зависит от номера слайда
        assert full.getpixel((100, 142))[0] > 200, "начало линии прогресса — акцентом"
        c1, c5 = r.content(1, "Т", "текст", 1, 8), r.content(5, "Т", "текст", 5, 8)
        assert c1.getpixel((500, 142)) != c5.getpixel((500, 142)), "прогресс растёт"
        # слова цветом: акцентный цвет без плашки
        hl = r.content(1, "Т", "очень **важно**", 1, 8)
        assert hl.tobytes() != r.content(1, "Т", "очень важно", 1, 8).tobytes()
        # иконка слайда: неизвестное эмодзи — просто без картинки, без ошибки
        r.content(2, "Т", "т", 2, 8, "🫥")
        # без art иконки не запрашиваются и тег не рисуется
        r0 = slides.Renderer(base, "@acc")
        calls.clear()
        assert r0.cover("З", "п", 8, "ТЕГ", "📦", "1").tobytes() == r0.cover("З", "п", 8).tobytes() and not calls
    assert slides.has_icon("📦") and slides.has_icon("🎮") and not slides.has_icon("x")
    assert len(slides._emoji_map()) > 1000
    # ответ ИИ: тег, эмодзи и значок проходят проверку, лишнее отбрасывается
    from bot import llm
    data = {"topic": "t", "cover": {"title": "З", "subtitle": "п", "tag": "С 1 января", "emoji": "это 📦!", "badge": "слишком длинный значок для пилюли"},
            "slides": [{"title": "а", "text": "б", "emoji": "🎮"}, {"title": "в", "text": "г"}],
            "instagram_caption": "c", "hashtags": ["a"], "threads_text": "t"}
    out = llm._validate(data, 2)
    assert out["cover"]["tag"] == "С 1 января" and out["cover"]["emoji"] == "📦" and out["cover"]["badge"] == ""
    assert out["slides"][0]["emoji"] == "🎮" and out["slides"][1]["emoji"] == ""
    assert "Новости" in style.TEMPLATES["news"][0] and "шапка" in style.describe_layout(style.template_layout("news"))
    print("✓ новостной макет: шапка, 3D-иконка, значок, тег, слова цветом")


def test_blocks_and_alt_bg():
    """Слайды-инфографика: все виды рисуются, светлые/тёмные вперемешку, ответ ИИ проверяется, кнопки в боте."""
    from bot import llm
    base = {"background": "#0E1F4D", "text": "#FFFFFF", "muted": "#8FA3D6", "accent": "#F3B136",
            "font_title": "fonts/Inter-ExtraBold.otf", "font_body": "fonts/Inter-Regular.otf"}
    news = {**base, **{k: v for k, v in style.template_layout("news").items() if k != "font_style"}}
    raw = [
        {"kind": "list", "title": "Что **меняется**", "text": "", "items": [{"icon": "1", "title": "А", "text": "б"}, {"icon": "📦", "title": "В"}], "banner": "Вывод"},
        {"kind": "big", "title": "Порог", "label": "Лимит", "value": "200 €", "items": [{"icon": "ok", "title": "Пошлина", "value": "0 €"}], "note": "Итог"},
        {"kind": "numbers", "title": "Два **платежа**", "items": [{"title": "Пошлина", "value": "5%", "text": "от стоимости"}, {"title": "НДС", "value": "16%", "text": "сверху"}]},
        {"kind": "calc", "title": "Пример", "items": [{"icon": "💻", "title": "Гаджет"}, {"title": "Пошлина", "text": "5%", "value": "15 €", "main": True}],
         "total": {"label": "К оплате", "value": "15 € + НДС"}},
        {"kind": "cards", "title": "Кого **затронет**", "items": [{"icon": "ok", "title": "Нет", "text": "т " * 40}, {"icon": "warn", "title": "Да", "text": "т"}]},
        {"kind": "quote", "title": "", "tag": "Мнение", "text": "Длинное мнение " * 8, "question": "А вы?", "answer": "Пишите"},
        {"kind": "magic", "title": "Непонятный вид", "text": "обычный текст"},
        {"kind": "numbers", "title": "Пусто", "text": "запас", "items": [{"title": "без цифры"}]},
    ]
    data = {"topic": "t", "cover": {"title": "З", "subtitle": "п"}, "slides": raw,
            "instagram_caption": "c", "hashtags": ["a"], "threads_text": "t"}
    out = llm._validate(json.loads(json.dumps(data)), 8)["slides"]
    assert [s.get("kind", "text") for s in out] == ["list", "big", "numbers", "calc", "cards", "quote", "text", "text"], out
    assert out[0]["items"][0]["icon"] == "1" and out[0]["banner"] == "Вывод" and out[0]["title"] == "Что **меняется**"
    assert out[0]["text"].startswith("• А — б"), "запасной текст из пунктов"
    assert out[3]["items"][1]["main"] is True and out[3]["total"]["value"] == "15 € + НДС"
    assert "items" not in out[5] and out[5]["question"] == "А вы?"
    assert out[7]["text"] == "запас" and "items" not in out[7]
    fake = Image.new("RGBA", (128, 128), (200, 120, 60, 255))
    with mock.patch.object(slides, "icon", lambda e: fake if e in ("📦", "💻", "💬") else None):
        r = slides.Renderer(news, "@acc")
        r.source = "Сайт, 09.12.2026"
        imgs = [r.slide(i, s, i, 9) for i, s in enumerate(out, start=1)]
        assert all(im.size == (slides.W, slides.H) for im in imgs)
        # чётные слайды светлые, нечётные тёмные
        assert sum(imgs[0].getpixel((20, 700))) > 600 and sum(imgs[1].getpixel((20, 700))) < 200
        # без blocks — обычный текст, тот же что content()
        r2 = slides.Renderer({**news, "blocks": False}, "@acc")
        assert r2.slide(1, out[0], 1, 9).tobytes() == r2.content(1, out[0]["title"], out[0]["text"], 1, 9).tobytes()
        # без alt_bg все слайды тёмные
        r3 = slides.Renderer({**news, "alt_bg": False}, "@acc")
        assert sum(r3.slide(1, out[0], 1, 9).getpixel((20, 700))) < 200
    # в запрос к ИИ схема блоков добавляется только при blocks
    seen = []
    ok = json.dumps(data, ensure_ascii=False)
    with mock.patch.object(llm, "_complete", lambda sys_, prompt, cfg: seen.append(prompt) or ok):
        llm._generate({"design": {"blocks": True}}, "P", 8)
        llm._generate({"design": {}}, "P", 8)
    assert "ИНФОГРАФИКА" in seen[0] and "ИНФОГРАФИКА" not in seen[1] and '"kind"' in seen[0]
    # кнопки в боте
    with T.Env() as e, Tmp() as t:
        shutil.copy(e.tmp / "config.yaml", t.tmp / "config.yaml")
        with mock.patch.object(tgbot, "CONFIG", t.tmp / "config.yaml"), \
             mock.patch.dict("os.environ", {"BOT_CONFIG": str(t.tmp / "config.yaml")}), \
             mock.patch.object(slides, "icon", lambda e: None):
            cfg = lambda: tgbot.load_config(t.tmp / "config.yaml")["design"]  # noqa: E731
            e.bot.handle(T.cb("st:blocks"))
            e.bot.handle(T.cb("st:alt_bg"))
            assert cfg()["blocks"] is True and cfg()["alt_bg"] is True
            kb = json.dumps(e.bot.section("design")[1], ensure_ascii=False)
            assert "✅ Инфографика" in kb and "✅ Светлые/тёмные" in kb
            assert len(e.tg.sent("sendMediaGroup")[-1]["media"]) == 4
            e.bot.handle(T.cb("st:blocks"))
            assert "blocks" not in cfg()
    print("✓ инфографика: виды слайдов, проверка ответа ИИ, светлые/тёмные, кнопки")


if __name__ == "__main__":
    for fn in (test_colors, test_palette_and_heuristic, test_inbox_pdf_and_limits, test_analyze_ai_and_fallback,
               test_llm_parts, test_fonts_and_background_render, test_bot_flow, test_from_url, test_bot_links, test_github_mode_persists_assets,
               test_bundles, test_drive_and_site_assets, test_bot_paths_and_drive, test_layouts_render, test_bot_layout,
               test_highlight_and_vary, test_bot_highlight_buttons, test_news_design,
               test_blocks_and_alt_bg):
        fn()
    print("OK")
