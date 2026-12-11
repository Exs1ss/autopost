"""Рисует слайды карусели 1080×1350 (JPEG — единственный формат, который принимает Instagram API).

Кроме цветов и шрифтов, вид слайдов задают ключи макета в разделе design (все необязательные;
без них слайды выглядят как раньше):
  layout       left | center | bottom      — выравнивание и где стоит текст
  title_case   normal | upper              — заголовки как есть или ЗАГЛАВНЫМИ
  title_scale  0.75…1.3                    — крупнее/мельче заголовки
  marker       bar | line | dot | none     — акцентный элемент у заголовка
  number       big | outline | circle | label | none — номер слайда
  shapes       none | circles | corner | frame | diagonal | stripe | sun — фигуры на фоне (sun — большой круг у края)
  pattern      none | dots | grid | lines | chart — узор фона (chart — линия графика внизу обложки)
  gradient     vertical | diagonal | radial — направление градиента (если есть background_2)
  card         true | false                — текст на полупрозрачной плашке
  footer       dots | bar | counter | none — индикатор листания
  arrow_text   «листай →»                  — подсказка листать ("" — убрать)
  highlight    none | words | title | mixed | color — плашки под текстом: ключевые слова (**так** в тексте),
                                             заголовки на плашке, то и другое вперемешку, или слова акцентным цветом
  vary         true | false                — слайды чередуют расположение текста: сверху, снизу, по центру
  header       none | brand                — шапка: логотип и имя аккаунта, счётчик 01 / 08 и линия прогресса
  art          true | false                — обложка с 3D-иконкой, значком-цифрой и плашкой-тегом над заголовком;
                                             на слайдах — небольшая иконка (эмодзи из поста, рисунки Microsoft Fluent Emoji, MIT)
  logo         assets/logo.png             — логотип для шапки (необязательно)
  blocks       true | false                — слайды-инфографика: карточки, крупные цифры, расчёты, цитата (вид слайда
                                             выбирает ИИ; у старых постов — обычный текст)
  alt_bg       true | false                — светлые и тёмные слайды вперемешку (alt_background, alt_text, alt_accent —
                                             цвета второй палитры, необязательно)
Шрифт можно указать с толщиной для переменных шрифтов: fonts/lib/Montserrat.ttf@800
"""
from __future__ import annotations

import contextlib
import json
import re
from functools import lru_cache
from pathlib import Path

from urllib.parse import quote

import requests
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

from .config import ROOT

W, H = 1080, 1350
PAD = 96

# первое значение — по умолчанию (прежний вид слайдов)
LAYOUT_OPTIONS: dict[str, tuple[str, ...]] = {
    "layout": ("left", "center", "bottom"),
    "title_case": ("normal", "upper"),
    "marker": ("bar", "line", "dot", "none"),
    "number": ("big", "outline", "circle", "label", "none"),
    "shapes": ("none", "circles", "corner", "frame", "diagonal", "stripe", "sun"),
    "pattern": ("none", "dots", "grid", "lines", "chart"),
    "gradient": ("vertical", "diagonal", "radial"),
    "footer": ("dots", "bar", "counter", "none"),
    "highlight": ("none", "words", "title", "mixed", "color"),
    "header": ("none", "brand"),
}
LAYOUT_DEFAULTS: dict = {k: v[0] for k, v in LAYOUT_OPTIONS.items()} | {
    "title_scale": 1.0, "card": False, "vary": False, "art": False, "blocks": False, "alt_bg": False}
BLOCK_KINDS = ("text", "list", "big", "numbers", "calc", "cards", "quote")
OK_GREEN = (47, 163, 107)
# чередование расположения текста на слайдах (vary): (по вертикали, выравнивание; None — как в макете)
VARIANTS = (("top", None), ("bottom", None), ("middle", "center"))
HL_RE = re.compile(r"\*\*(.+?)\*\*")
WORD_HL_RE = re.compile(r"^([^\w*]*)\*\*(.+?)\*\*([^\w*]*)$")


def plain(text: str) -> str:
    """Текст без отметок **ключевых слов**."""
    return text.replace("**", "")


def _lum(c: tuple[int, int, int]) -> float:
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(c[0]) + 0.7152 * ch(c[1]) + 0.0722 * ch(c[2])


def _mix(a, b, t: float) -> tuple[int, int, int]:
    """Цвет между a и b (t=0 — a, t=1 — b)."""
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b))  # type: ignore[return-value]


def _contrast(a, b) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)

# шрифтовые пары: заголовок, текст, средний (подпись, индикатор). Все с кириллицей, лицензия OFL.
FONT_PRESETS: dict[str, tuple[str, str, str]] = {
    "grotesk": ("fonts/Inter-ExtraBold.otf", "fonts/Inter-Regular.otf", "fonts/Inter-Medium.otf"),
    "geometric": ("fonts/lib/Montserrat.ttf@800", "fonts/lib/Montserrat.ttf@400", "fonts/lib/Montserrat.ttf@600"),
    "modern": ("fonts/lib/Manrope.ttf@800", "fonts/lib/Manrope.ttf@400", "fonts/lib/Manrope.ttf@600"),
    "serif": ("fonts/lib/PlayfairDisplay.ttf@800", "fonts/lib/Lora.ttf@400", "fonts/lib/Lora.ttf@600"),
    "narrow": ("fonts/lib/Oswald.ttf@700", "fonts/lib/Rubik.ttf@400", "fonts/lib/Oswald.ttf@500"),
    "rounded": ("fonts/lib/Comfortaa.ttf@700", "fonts/lib/Rubik.ttf@400", "fonts/lib/Rubik.ttf@500"),
    "wide": ("fonts/lib/Unbounded.ttf@800", "fonts/lib/Manrope.ttf@500", "fonts/lib/Manrope.ttf@700"),
    "mono": ("fonts/lib/JetBrainsMono.ttf@800", "fonts/lib/JetBrainsMono.ttf@400", "fonts/lib/JetBrainsMono.ttf@600"),
    "handwritten": ("fonts/lib/Caveat.ttf@700", "fonts/lib/Manrope.ttf@400", "fonts/lib/Manrope.ttf@600"),
}
FONT_NAMES = {
    "grotesk": "Inter — строгий гротеск", "geometric": "Montserrat — геометрический", "modern": "Manrope — современный",
    "serif": "Playfair + Lora — с засечками", "narrow": "Oswald — узкий", "rounded": "Comfortaa — скруглённый",
    "wide": "Unbounded — широкий", "mono": "JetBrains Mono — моноширинный", "handwritten": "Caveat — рукописный",
}


def _hex(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return tuple(int(c[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def split_font(spec: str) -> tuple[str, int | None]:
    """'fonts/lib/X.ttf@800' → ('fonts/lib/X.ttf', 800)."""
    m = re.match(r"^(.*)@(\d{3})$", spec or "")
    return (m.group(1), int(m.group(2))) if m else (spec, None)


def font_exists(spec: str) -> bool:
    path, _ = split_font(spec)
    return (ROOT / path).exists()


@lru_cache(maxsize=512)
def load_font(spec: str, size: int) -> ImageFont.FreeTypeFont:
    """Шрифт по абсолютному пути; @толщина — для переменных шрифтов."""
    path, weight = split_font(spec)
    font = ImageFont.truetype(path, size)
    if weight:
        with contextlib.suppress(OSError, ValueError, AttributeError):  # не переменный шрифт — как есть
            axes = font.get_variation_axes()
            font.set_variation_by_axes([
                max(a["minimum"], min(a["maximum"], weight)) if a["name"] in (b"Weight", "Weight") else a["default"]
                for a in axes
            ])
    return font


FALLBACK_FONT = "fonts/Inter-Medium.otf"


@lru_cache(maxsize=128)
def covers(spec: str, text: str) -> bool:
    """Есть ли в шрифте все символы текста (например, стрелка «→» есть не везде)."""
    font = load_font(spec, 40)

    def mask(ch: str) -> bytes:
        img = Image.new("L", (80, 80))
        ImageDraw.Draw(img).text((10, 10), ch, font=font, fill=255)
        return img.tobytes()

    notdef = mask("\U000F0000")
    return all(mask(c) != notdef for c in set(text) if not c.isspace())


def layout_of(design: dict) -> dict:
    """Параметры макета из design с проверкой значений."""
    out = dict(LAYOUT_DEFAULTS)
    for k, opts in LAYOUT_OPTIONS.items():
        v = str(design.get(k) or "").strip().lower()
        if v in opts:
            out[k] = v
    with contextlib.suppress(TypeError, ValueError):
        out["title_scale"] = round(min(1.3, max(0.75, float(design.get("title_scale", 1.0)))), 2)
    out["card"] = design.get("card") in (True, "true", "yes", 1)
    out["vary"] = design.get("vary") in (True, "true", "yes", 1)
    for key in ("art", "blocks", "alt_bg"):
        out[key] = design.get(key) in (True, "true", "yes", 1)
    return out


# ---------- 3D-иконки (Microsoft Fluent Emoji, лицензия MIT) ----------
EMOJI_MAP_FILE = Path(__file__).with_name("emoji_3d.json")
EMOJI_CDN = "https://raw.githubusercontent.com/microsoft/fluentui-emoji/main/assets/"
EMOJI_DIR = ROOT / "assets" / "emoji"
_icons: dict[str, Image.Image] = {}


@lru_cache(maxsize=1)
def _emoji_map() -> dict[str, str]:
    try:
        return json.loads(EMOJI_MAP_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def emoji_key(emoji: str) -> str:
    return (emoji or "").replace("\ufe0f", "").strip()


def has_icon(emoji: str) -> bool:
    return emoji_key(emoji) in _emoji_map()


def icon(emoji: str) -> Image.Image | None:
    """3D-картинка эмодзи (RGBA); скачивается один раз в assets/emoji. Нет сети или такой иконки — None."""
    key = emoji_key(emoji)
    if key in _icons:
        return _icons[key]
    rel = _emoji_map().get(key)
    if not rel:
        return None
    path = EMOJI_DIR / ("-".join(f"{ord(c):x}" for c in key) + ".png")
    if not path.exists():
        try:
            r = requests.get(EMOJI_CDN + quote(rel), timeout=15)
            r.raise_for_status()
            if not r.content.startswith(b"\x89PNG"):
                return None
            EMOJI_DIR.mkdir(parents=True, exist_ok=True)
            path.write_bytes(r.content)
        except (requests.RequestException, OSError):
            return None
    try:
        with Image.open(path) as im:
            _icons[key] = im.convert("RGBA")
    except OSError:
        return None
    return _icons[key]


class Renderer:
    def __init__(self, design: dict, handle: str):
        self.d = design
        self.handle = handle
        self.bg = _hex(design["background"])
        self.bg2 = _hex(design["background_2"]) if design.get("background_2") else None
        self.fg = _hex(design["text"])
        self.muted = _hex(design["muted"])
        self.accent = _hex(design["accent"])
        self.f_title = self._path(design["font_title"])
        self.f_body = self._path(design["font_body"])
        self.f_med = self._path(design.get("font_medium", design["font_body"]))
        self.L = layout_of(design)
        self.scale = self.L["title_scale"]
        self.align = "center" if self.L["layout"] == "center" else "left"
        hl = self.L["highlight"]
        self.words_hl = hl in ("words", "mixed", "color")
        self.hl_box = hl != "color"  # color — слова просто акцентным цветом, без плашки
        self.header = self.L["header"] == "brand"
        self.top0 = 190 if self.header else PAD  # где начинается содержимое слайда
        self.logo = None
        if design.get("logo") and (ROOT / design["logo"]).exists():
            with contextlib.suppress(OSError), Image.open(ROOT / design["logo"]) as im:
                lg = im.convert("RGBA")
                lg.thumbnail((200, 56))
                self.logo = lg
        # цвет текста на плашке: фон или основной текст — что читается лучше на акценте
        self.on_accent = max((self.bg, self.fg), key=lambda c: _contrast(c, self.accent))
        self.arrow = design.get("arrow_text", "листай →")
        self.f_arrow = self.f_med if covers(self.f_med, self.arrow or " ") else str(ROOT / FALLBACK_FONT)
        # фото фоном (под затемнением цветом фона): background_image + background_overlay (0…1)
        self.photo = None
        if design.get("background_image"):
            path = ROOT / design["background_image"]
            if path.exists():
                with Image.open(path) as im:
                    self.photo = ImageOps.fit(im.convert("RGB"), (W, H))
        self.overlay = min(0.95, max(0.3, float(design.get("background_overlay", 0.78))))
        self.word = self.accent  # цвет выделенных слов (highlight: color)
        self.source = ""  # «Источник: …» внизу слайдов (в шапочном макете)
        self.alt = self._make_alt(design)
        base = {"bg": self.bg, "fg": self.fg, "muted": self.muted}
        self.dark = base if _lum(self.bg) <= _lum(self.alt["bg"]) else self.alt  # палитра тёмных карточек

    @staticmethod
    def _path(spec: str) -> str:
        path, weight = split_font(spec)
        return str(ROOT / path) + (f"@{weight}" if weight else "")

    # ---------- базовые утилиты ----------
    def _font(self, spec: str, size: int) -> ImageFont.FreeTypeFont:
        return load_font(spec, size)

    def _case(self, text: str) -> str:
        return text.upper() if self.L["title_case"] == "upper" else text

    def _gradient_mask(self) -> Image.Image:
        kind = self.L["gradient"]
        if kind == "radial":
            return Image.radial_gradient("L").resize((W, H))
        v = Image.linear_gradient("L").resize((W, H))
        if kind == "diagonal":
            h = Image.linear_gradient("L").transpose(Image.Transpose.ROTATE_90).resize((W, H))
            return ImageChops.add(v, ImageChops.invert(h), scale=2.0)
        return v

    def _canvas(self, kind: str = "content", n: int = 1) -> Image.Image:
        img = Image.new("RGB", (W, H), self.bg)
        if self.bg2:
            img = Image.composite(Image.new("RGB", (W, H), self.bg2), img, self._gradient_mask())
        if self.photo is not None:
            img = Image.blend(self.photo, img, self.overlay)
        return self._decorate(img, kind, n)

    def _decorate(self, img: Image.Image, kind: str = "content", n: int = 1) -> Image.Image:
        """Узор и фигуры фона — полупрозрачным слоем поверх. kind: cover | content | cta."""
        pattern, shapes = self.L["pattern"], self.L["shapes"]
        if pattern == "none" and shapes == "none":
            return img
        ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)
        fg, acc = self.fg, self.accent
        if pattern == "dots":
            for x in range(34, W, 44):
                for y in range(34, H, 44):
                    d.ellipse([x - 2, y - 2, x + 2, y + 2], fill=fg + (38,))
        elif pattern == "grid":
            for x in range(0, W, 90):
                d.line([(x, 0), (x, H)], fill=fg + (22,), width=1)
            for y in range(0, H, 90):
                d.line([(0, y), (W, y)], fill=fg + (22,), width=1)
        elif pattern == "lines":
            for k in range(-H, W, 46):
                d.line([(k, 0), (k + H, H)], fill=fg + (16,), width=2)
        elif pattern == "chart" and (kind == "cover" or n % 4 == 1 and n > 1):  # линия графика с точками
            pts = [(560, 1250), (700, 1200), (840, 1240), (950, 1180), (W + 10, 1205)]
            if kind != "cover":  # на слайдах — то справа вверху, то слева внизу
                pts = [(700, 300), (830, 245), (950, 290), (W + 10, 250)]
            d.line(pts, fill=self.muted + (60,), width=7, joint="curve")
            for x, y in pts[:-1]:
                d.ellipse([x - 15, y - 15, x + 15, y + 15], fill=self.muted + (75,))
        if shapes == "circles":
            d.ellipse([W - 400, -280, W + 260, 380], fill=acc + (44,))
            d.ellipse([-320, H - 340, 320, H + 300], fill=acc + (28,))
        elif shapes == "corner":
            n, t, m = 92, 6, 42
            d.rectangle([m, m, m + n, m + t], fill=acc + (255,))
            d.rectangle([m, m, m + t, m + n], fill=acc + (255,))
            d.rectangle([W - m - n, H - m - t, W - m, H - m], fill=acc + (255,))
            d.rectangle([W - m - t, H - m - n, W - m, H - m], fill=acc + (255,))
        elif shapes == "frame":
            d.rounded_rectangle([40, 40, W - 40, H - 40], radius=28, outline=self.muted + (170,), width=3)
        elif shapes == "diagonal":
            d.polygon([(int(W * 0.42), 0), (W, 0), (W, int(H * 0.4))], fill=acc + (40,))
        elif shapes == "stripe":
            d.rectangle([0, 0, 18, H], fill=acc + (255,))
        elif shapes == "sun":  # большой акцентный круг, наполовину за краем
            spots = ([W - 56, 560, W + 264, 880], [W - 90, H - 330, W + 230, H - 10], [-230, H - 330, 90, H - 10])
            box = [W - 162, 130, W + 178, 470] if kind == "cover" else spots[(n - 1) % 3]
            d.ellipse(box, fill=acc + (255,))
        img = img.convert("RGBA")
        img.alpha_composite(ov)
        return img.convert("RGB")

    def _card(self, img: Image.Image, box: tuple[int, int, int, int]) -> None:
        ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(ov).rounded_rectangle(box, radius=36, fill=self.fg + (24,))
        img.paste(ov, (0, 0), ov)

    @staticmethod
    def _wrap(text: str, font: ImageFont.FreeTypeFont, max_w: int) -> list[str]:
        lines: list[str] = []
        for para in text.split("\n"):
            para = para.strip()
            if not para:
                lines.append("")
                continue
            para = HL_RE.sub(lambda m: " ".join(f"**{w}**" for w in m.group(1).split()), para)
            if para.startswith("• "):
                indent = font.getlength("•  ")
                sub = Renderer._wrap(para[2:], font, int(max_w - indent))
                lines.append("• " + sub[0])
                lines.extend("\t" + s for s in sub[1:])
                continue
            words, cur = para.split(), ""
            for w in words:
                trial = f"{cur} {w}".strip()
                if font.getlength(plain(trial)) <= max_w:
                    cur = trial
                else:
                    if cur:
                        lines.append(cur)
                    # очень длинное слово — режем принудительно
                    if font.getlength(plain(w)) > max_w:
                        w = plain(w)
                    while font.getlength(w) > max_w:
                        cut = len(w)
                        while cut > 1 and font.getlength(w[:cut]) > max_w:
                            cut -= 1
                        lines.append(w[:cut])
                        w = w[cut:]
                    cur = w
            lines.append(cur)
        return lines

    def _fit(self, text: str, font_path: str, max_w: int, max_h: int, start: int, minimum: int, spacing: float):
        """Подбирает максимальный размер шрифта, при котором текст влезает в блок."""
        size = start
        while True:
            font = self._font(font_path, size)
            lines = self._wrap(text, font, max_w)
            line_h = int(size * spacing)
            height = line_h * len(lines)
            if height <= max_h or size <= minimum:
                return font, lines, line_h, height
            size -= 2

    @staticmethod
    def _band(font: ImageFont.FreeTypeFont, y: float) -> tuple[int, int]:
        """Верх и низ плашки под строкой, нарисованной в точке y."""
        ascent, descent = font.getmetrics()
        return int(y + ascent * 0.1), int(y + ascent + descent * 0.45)

    def _rich(self, draw, x: float, y: float, text: str, font, color) -> None:
        """Строка, где **слова** стоят на акцентной плашке."""
        if "**" not in text or not self.words_hl:
            draw.text((x, y), plain(text), font=font, fill=color)
            return
        segs: list[list] = []
        for i, word in enumerate(text.split(" ")):
            m = WORD_HL_RE.match(word)
            parts = [(m.group(1), False), (m.group(2), True), (m.group(3), False)] if m else [(plain(word), False)]
            if i:
                prev_hl = bool(segs) and segs[-1][1]
                parts.insert(0, (" ", prev_hl and bool(m) and not m.group(1)))
            for t, hl in parts:
                if not t:
                    continue
                if segs and segs[-1][1] == hl:
                    segs[-1][0] += t
                else:
                    segs.append([t, hl])
        top, bottom = self._band(font, y)
        cx = x
        for t, hl in segs:
            w = font.getlength(t)
            if hl and self.hl_box:
                draw.rounded_rectangle([cx - 10, top - 4, cx + w + 10, bottom + 4], radius=10, fill=self.accent)
            fill = (self.on_accent if self.hl_box else self.word) if hl else color
            draw.text((cx, y), t, font=font, fill=fill)
            cx += w

    def _draw_lines(self, draw, lines, font, line_h, x, y, color, boxed: bool = False):
        ind = font.getlength("•  ")
        for line in lines:
            bullet, cont = line.startswith("• "), line.startswith("\t")
            body = line[2:] if bullet else line[1:] if cont else line
            lx = x
            if self.align == "center":
                lx = (W - font.getlength(plain(body)) - (ind if bullet or cont else 0)) / 2
            if bullet:
                draw.text((lx, y), "•", font=font, fill=self.accent)
            tx = lx + ind if bullet or cont else lx
            if boxed and body.strip():  # строка заголовка на плашке
                top, bottom = self._band(font, y)
                draw.rounded_rectangle([tx - 20, top - 8, tx + font.getlength(plain(body)) + 20, bottom + 8],
                                       radius=12, fill=self.accent)
                draw.text((tx, y), plain(body), font=font, fill=self.on_accent)
            else:
                self._rich(draw, tx, y, body, font, color)
            y += line_h
        return y

    def _marker(self, draw, y: int, width: int, height: int) -> None:
        """Акцентный элемент у заголовка (полоска, линия или точка)."""
        kind = self.L["marker"]
        x = (W - width) // 2 if self.align == "center" else PAD
        if kind == "bar":
            draw.rectangle([x, y, x + width, y + height], fill=self.accent)
        elif kind == "line":
            mid = y + height // 2
            draw.rectangle([PAD, mid - 2, W - PAD, mid + 1], fill=self.accent)
        elif kind == "dot":
            r = max(10, height)
            cx = W // 2 if self.align == "center" else PAD + r
            cy = y + height // 2
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=self.accent)

    def _header(self, img: Image.Image, draw, index: int, total: int) -> None:
        """Шапка: логотип и имя аккаунта слева, счётчик справа, под ними линия прогресса."""
        y, x = PAD, PAD
        if self.logo is not None:
            img.paste(self.logo, (x, y - self.logo.height // 2), self.logo)
            x += self.logo.width + 16
        name = self.handle.lstrip("@").upper()
        if name:
            draw.text((x, y), name, font=self._font(self.f_title, 30), fill=self.fg, anchor="lm")
        draw.text((W - PAD, y + 12), f"{index + 1:02d} / {total:02d}", font=self._font(self.f_med, 30),
                  fill=self.muted, anchor="rm")
        ly = 142
        track = tuple(int(m * 0.35 + b * 0.65) for m, b in zip(self.muted, self.bg))
        draw.rounded_rectangle([PAD, ly - 2, W - PAD, ly + 2], radius=2, fill=track)
        end = PAD + max(60, int((W - 2 * PAD) * (index + 1) / total))
        draw.rounded_rectangle([PAD, ly - 3, end, ly + 3], radius=3, fill=self.accent)

    def _pill(self, draw, x: float, y: float, text: str, size: int, center: bool = False) -> tuple[int, int]:
        """Акцентная плашка-«таблетка» с текстом; x — левый край (или центр при center)."""
        f = self._font(self.f_title, size)
        pad, h = int(size * 0.7), int(size * 1.65)
        w = int(f.getlength(text)) + 2 * pad
        x = int(x - w / 2) if center else int(x)
        draw.rounded_rectangle([x, int(y), x + w, int(y) + h], radius=h // 2, fill=self.accent)
        draw.text((x + w / 2, y + h / 2), text, font=f, fill=self.on_accent, anchor="mm")
        return w, h

    def _footer(self, draw, index: int, total: int, arrow: bool = True):
        f = self._font(self.f_med, 30)
        y = H - PAD + 10
        style = self.L["footer"]
        if self.header:  # имя и счётчик уже в шапке — внизу источник и «листай →», у самого края
            if self.source and index > 0:
                fs = self._font(self.f_med, 26)
                src = "Источник: " + self.source
                while fs.getlength(src) > W - 2 * PAD - 190 and len(src) > 12:
                    src = src[:-2].rstrip() + "…" if not src.endswith("…") else src[:-2] + "…"
                draw.text((PAD, H - 52), src, font=fs, fill=self.muted, anchor="ls")
            if arrow and self.arrow and index < total - 1:
                color = self.accent if _contrast(self.accent, self.bg) >= 2.5 else self.word
                draw.text((W - PAD, H - 52), self.arrow, font=self._font(self.f_arrow, 30), fill=color, anchor="rs")
            return
        draw.text((PAD, y), self.handle, font=f, fill=self.muted, anchor="ls")
        if style == "dots":  # точки, текущая — крупнее
            dot_r, gap = 6, 22
            cx = W // 2 - (total - 1) * gap // 2
            for i in range(total):
                fill = self.accent if i == index else self.muted
                r = dot_r + 2 if i == index else dot_r - 1
                draw.ellipse([cx + i * gap - r, y - 10 - r, cx + i * gap + r, y - 10 + r], fill=fill)
        elif style == "bar":  # полоса прогресса
            x0, x1 = W // 2 - 140, W // 2 + 140
            draw.rounded_rectangle([x0, y - 13, x1, y - 7], radius=3, fill=self.muted)
            draw.rounded_rectangle([x0, y - 13, x0 + int((x1 - x0) * (index + 1) / total), y - 7], radius=3, fill=self.accent)
        elif style == "counter":
            draw.text((W // 2, y), f"{index + 1:02d} / {total:02d}", font=f, fill=self.muted, anchor="ms")
        if arrow and self.arrow and index < total - 1:
            draw.text((W - PAD, y), self.arrow, font=self._font(self.f_arrow, 30), fill=self.accent, anchor="rs")

    def _number(self, img: Image.Image, draw, number: int) -> int:
        """Рисует номер слайда; возвращает, сколько места он занял сверху."""
        kind = self.L["number"]
        center = self.align == "center"
        text = f"{number:02d}"
        if kind in ("big", "outline"):
            f = self._font(self.f_title, 140)
            t0 = self.top0
            pos, anchor = ((W // 2, t0 + 20), "mt") if center else ((PAD - 6, t0 + 20), "lt")
            if kind == "big":
                draw.text(pos, text, font=f, fill=self.accent, anchor=anchor)
            else:  # контур: рисуем на прозрачном слое, заливка «вырезает» середину
                ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                ImageDraw.Draw(ov).text(pos, text, font=f, fill=(0, 0, 0, 0), anchor=anchor,
                                        stroke_width=3, stroke_fill=self.accent + (255,))
                img.paste(ov, (0, 0), ov)
            return 230
        if kind == "circle":
            d = 120
            x = (W - d) // 2 if center else PAD
            draw.ellipse([x, self.top0 + 10, x + d, self.top0 + 10 + d], fill=self.accent)
            draw.text((x + d // 2, self.top0 + 10 + d // 2), text, font=self._font(self.f_title, 52), fill=self.bg, anchor="mm")
            return 190
        if kind == "label":
            f = self._font(self.f_med, 38)
            w = int(f.getlength(text)) + 48
            x = (W - w) // 2 if center else PAD
            draw.rounded_rectangle([x, self.top0 + 10, x + w, self.top0 + 74], radius=32, fill=self.accent)
            draw.text((x + w // 2, self.top0 + 42), text, font=f, fill=self.on_accent, anchor="mm")
            return 130
        return 40

    # ---------- типы слайдов ----------
    def _art(self, img: Image.Image, draw, emoji: str, badge: str) -> int:
        """3D-иконка и значок под ней в верхней части обложки; возвращает, где они кончаются (0 — ничего нет)."""
        ico = icon(emoji) if emoji else None
        cx = W // 2 if self.align == "center" else int(W * 0.64)
        y = self.top0 + 40
        if ico is not None:
            size = 300
            im = ico.resize((size, size), Image.Resampling.LANCZOS)
            img.paste(im, (cx - size // 2, y), im)
            y += size - 10
        if badge:
            _, h = self._pill(draw, cx, y, badge, 44, center=True)
            y += h
        return y if (ico is not None or badge) else 0

    def cover(self, title: str, subtitle: str, total: int, tag: str = "", emoji: str = "", badge: str = "") -> Image.Image:
        img = self._canvas("cover")
        draw = ImageDraw.Draw(img)
        if self.header:
            self._header(img, draw, 0, total)
        art = self.L["art"]
        tag = plain(tag).strip().upper() if art else ""
        art_end = self._art(img, draw, emoji, plain(badge).strip()) if art else 0
        max_w = W - 2 * PAD - (140 if art else 90 if self.L["shapes"] == "sun" else 0)
        s = self.scale
        end = H - PAD - 150  # низ текстового блока
        room = end - (art_end + 60 if art_end else self.top0 + 40)
        f_s, l_s, lh_s, h_s = self._fit(subtitle, self.f_body, max_w, min(280, room // 3), 52 if not art else 44, 30, 1.35)
        tag_h = 56 + 34 if tag else 0
        mark = 86 if self.L["marker"] != "none" else 0
        f_t, l_t, lh_t, h_t = self._fit(self._case(title), self.f_title, max_w,
                                        min(600, room - h_s - 50 - tag_h - mark), int(128 * s), int(56 * s), 1.1)
        block = tag_h + mark + h_t + 50 + h_s
        if self.L["layout"] == "bottom" or art:
            y = max(self.top0 + 40, end - block)
        else:
            y = max(self.top0 + 90 if self.header else 180, (H - block) // 2 - 30)
        if art_end:
            y = max(y, art_end + 60)
        if tag:
            f_tag = self._font(self.f_title, 34)
            wt = int(f_tag.getlength(tag)) + 48
            self._pill(draw, (W - wt) / 2 if self.align == "center" else PAD, y, tag, 34)
            y += tag_h
        if mark:
            self._marker(draw, y, 120, 16)
            y += mark
        boxed = self.L["highlight"] in ("title", "mixed")
        y = self._draw_lines(draw, l_t, f_t, lh_t, PAD, y, self.fg, boxed=boxed)
        self._draw_lines(draw, l_s, f_s, lh_s, PAD, y + 50, self.muted)
        self._footer(draw, 0, total)
        return img

    def content(self, number: int, title: str, text: str, index: int, total: int, emoji: str = "") -> Image.Image:
        pos = "bottom" if self.L["layout"] == "bottom" else "top"
        align = self.align
        if self.L["vary"]:  # слайды чередуют расположение; первый — как в макете
            order = sorted(VARIANTS, key=lambda v: v[0] != pos)
            pos, alt = order[(number - 1) % len(order)]
            align = alt or align
        hl = self.L["highlight"]
        boxed = hl == "title" or (hl == "mixed" and number % 3 == 2)
        saved, self.align = self.align, align
        try:
            with self._palette(index):
                return self._content(number, title, text, index, total, pos, boxed, emoji)
        finally:
            self.align = saved

    def _content(self, number, title, text, index, total, pos: str, boxed: bool, emoji: str = "") -> Image.Image:
        img = self._canvas("content", number)
        draw = ImageDraw.Draw(img)
        if self.header:
            self._header(img, draw, index, total)
        card = self.L["card"]
        max_w = W - 2 * PAD - (40 if card else 0) - (40 if boxed else 0)
        x = PAD + (20 if card else 0) + (20 if boxed else 0)
        top = self.top0 + self._number(img, draw, number)
        ico = icon(emoji) if self.L["art"] and emoji else None
        if ico is not None:  # небольшая иконка справа, на уровне номера
            im = ico.resize((150, 150), Image.Resampling.LANCZOS)
            img.paste(im, (W - PAD - 150, self.top0), im)
            top = max(top, self.top0 + 180)
        s = self.scale
        f_t, l_t, lh_t, h_t = self._fit(self._case(title), self.f_title, max_w, 260, int(76 * s), int(44 * s), 1.12)
        mark = 108 if self.L["marker"] != "none" else 50
        bottom = H - PAD - 90
        f_b, l_b, lh_b, h_b = self._fit(text, self.f_body, W - 2 * PAD - (40 if card else 0),
                                        bottom - (top + h_t + mark) - (40 if card else 0), 56, 28, 1.42)
        block = h_t + mark + h_b
        y = top
        if pos == "bottom":
            y = max(top, bottom - block - (20 if card else 0))
        elif pos == "middle":
            y = max(top, top + (bottom - top - block) // 2)
        if card:
            self._card(img, (PAD - 30, y - 40, W - PAD + 30, y + block + 10))
        y = self._draw_lines(draw, l_t, f_t, lh_t, x, y, self.fg, boxed=boxed)
        if self.L["marker"] != "none":
            self._marker(draw, y + 40, 80, 8)
        y += mark
        self._draw_lines(draw, l_b, f_b, lh_b, PAD + (20 if card else 0), y, self.fg)
        self._footer(draw, index, total)
        return img

    def cta(self, title: str, text: str, index: int, total: int) -> Image.Image:
        with self._palette(index):
            return self._cta(title, text, index, total)

    def _cta(self, title: str, text: str, index: int, total: int) -> Image.Image:
        img = self._canvas("cta", index)
        draw = ImageDraw.Draw(img)
        if self.header:
            self._header(img, draw, index, total)
        max_w = W - 2 * PAD
        s = self.scale
        f_t, l_t, lh_t, h_t = self._fit(self._case(title), self.f_title, max_w, 400, int(96 * s), int(56 * s), 1.12)
        f_b, l_b, lh_b, h_b = self._fit(text, self.f_body, max_w, 420, 46, 30, 1.4)
        mark = 128 if self.L["marker"] != "none" else 60
        block = h_t + mark + h_b
        if self.L["layout"] == "bottom":
            y = max(PAD + 40, H - PAD - 220 - block)
        else:
            y = (H - block) // 2 - 40
        y = self._draw_lines(draw, l_t, f_t, lh_t, PAD, y, self.fg, boxed=self.L["highlight"] == "title")
        if self.L["marker"] != "none":
            self._marker(draw, y + 60, 120, 8)
        y += mark
        self._draw_lines(draw, l_b, f_b, lh_b, PAD, y, self.muted)
        f_h = self._font(self.f_title, 54)
        color = self.accent if _contrast(self.accent, self.bg) >= 2.5 else self.word
        if self.align == "center":
            draw.text((W // 2, H - PAD - 120), self.handle, font=f_h, fill=color, anchor="ms")
        else:
            draw.text((PAD, H - PAD - 120), self.handle, font=f_h, fill=color, anchor="ls")
        self._footer(draw, index, total, arrow=False)
        return img

    # ---------- светлые/тёмные слайды вперемешку (alt_bg) ----------
    def _make_alt(self, design: dict) -> dict:
        """Вторая палитра: светлая для тёмного оформления (и наоборот)."""
        dark = _lum(self.bg) < 0.3
        ab = _hex(design["alt_background"]) if design.get("alt_background") else _hex("#F4F2EC" if dark else "#0E1F4D")
        if design.get("alt_text"):
            at = _hex(design["alt_text"])
        elif _contrast(self.bg, ab) >= 4.5:
            at = self.bg
        else:
            at = max(((17, 24, 39), (255, 255, 255)), key=lambda c: _contrast(c, ab))
        am = _hex(design["alt_muted"]) if design.get("alt_muted") else _mix(at, ab, 0.35)
        if design.get("alt_accent"):
            aw = _hex(design["alt_accent"])
        elif _contrast(self.accent, ab) >= 3:
            aw = self.accent
        else:  # яркий вариант цвета фона: тёмно-синий фон → синие слова на светлом
            m = max(self.bg) or 1
            aw = tuple(min(255, int(c * 170 / m)) for c in self.bg)
            if _contrast(aw, ab) < 3:
                aw = at
        return {"bg": ab, "bg2": None, "fg": at, "muted": am, "word": aw, "photo": None,
                "on_accent": max((ab, at), key=lambda c: _contrast(c, self.accent))}

    @contextlib.contextmanager
    def _palette(self, index: int):
        """Чётные по счёту слайды (2, 4, 6…) — во второй палитре, если включено alt_bg."""
        if not (self.L["alt_bg"] and index % 2 == 1):
            yield
            return
        keep = {k: getattr(self, k) for k in self.alt}
        for k, v in self.alt.items():
            setattr(self, k, v)
        try:
            yield
        finally:
            for k, v in keep.items():
                setattr(self, k, v)

    # ---------- инфографика (blocks) ----------
    def slide(self, number: int, s: dict, index: int, total: int) -> Image.Image:
        """Слайд поста: инфографикой (если включено blocks и у слайда есть kind) или обычным текстом."""
        kind = s.get("kind") if self.L["blocks"] else None
        if kind in BLOCK_KINDS and kind != "text":
            with self._palette(index):
                return self._blocks_slide(number, s, index, total)
        return self.content(number, s["title"], s["text"], index, total, s.get("emoji", ""))

    def _icon_w(self, spec: str) -> bool:
        spec = (spec or "").strip()
        return bool(spec) and (spec in ("ok", "warn") or spec.isdigit() or icon(spec) is not None)

    def _icon(self, img: Image.Image, draw, spec: str, x: int, y: int, size: int) -> None:
        """Иконка блока: 3D-эмодзи, номер в круге, галочка (ok) или «!» (warn)."""
        spec = (spec or "").strip()
        if spec in ("ok", "warn") or spec.isdigit():
            fill = OK_GREEN if spec == "ok" else self.accent
            d = int(size * 0.82)
            x0, y0 = x + (size - d) // 2, y + (size - d) // 2
            draw.ellipse([x0, y0, x0 + d, y0 + d], fill=fill)
            cx, cy = x0 + d / 2, y0 + d / 2
            if spec == "ok":
                w = max(4, d // 11)
                draw.line([(cx - d * 0.22, cy + d * 0.01), (cx - d * 0.05, cy + d * 0.18), (cx + d * 0.24, cy - d * 0.17)],
                          fill=(255, 255, 255), width=w, joint="curve")
            else:
                text = "!" if spec == "warn" else spec
                draw.text((cx, cy), text, font=self._font(self.f_title, int(d * 0.5)), fill=self.on_accent, anchor="mm")
            return
        im = icon(spec)
        if im is not None:
            im = im.resize((size, size), Image.Resampling.LANCZOS)
            img.paste(im, (x, y), im)

    def _panel(self, img: Image.Image, draw, box, style: str) -> dict:
        """Карточка; возвращает цвета для текста на ней. style: plain | strong | outline | soft."""
        light = _lum(self.bg) > 0.4
        x0, y0, x1, y1 = box
        r = 30
        if style == "strong":
            if light:  # тёмная карточка на светлом слайде
                dk = self.dark
                draw.rounded_rectangle(box, radius=r, fill=dk["bg"])
                return {"title": dk["fg"], "text": dk["muted"], "value": self.accent}
            draw.rounded_rectangle(box, radius=r, fill=self.accent)
            return {"title": self.on_accent, "text": _mix(self.on_accent, self.accent, 0.2), "value": self.on_accent}
        fill = (255, 255, 255) if light else _mix(self.bg, self.fg, 0.08)
        if light:  # мягкая тень
            sh = Image.new("L", (W, H), 0)
            ImageDraw.Draw(sh).rounded_rectangle([x0, y0 + 10, x1, y1 + 10], radius=r, fill=34)
            sh = sh.filter(ImageFilter.GaussianBlur(18))
            img.paste(Image.new("RGB", (W, H), _mix(self.bg, (20, 30, 60), 0.6)), (0, 0), sh)
        outline = {"outline": self.accent, "soft": _mix(self.fg, self.bg, 0.78)}.get(style)
        draw.rounded_rectangle(box, radius=r, fill=fill, outline=outline, width=3 if outline else 0)
        return {"title": self.fg, "text": self.muted, "value": self.word}

    def _tx(self, text: str, spec: str, size: int, width: int, spacing: float = 1.3):
        f = self._font(spec, max(12, size))
        lines = [ln.lstrip("\t") for ln in self._wrap(plain(text), f, max(40, width))] if text else []
        lh = int(size * spacing)
        return f, lines, lh, lh * len(lines)

    @staticmethod
    def _put(draw, f, lines, lh, x, y, color, go: bool) -> None:
        if go:
            for i, ln in enumerate(lines):
                draw.text((x, y + i * lh), ln, font=f, fill=color)

    @staticmethod
    def _cap(f, text: str) -> int:
        """Высота цифр/заглавных над базовой линией."""
        return int(-f.getbbox(text or "0", anchor="ls")[1])

    def _blocks_slide(self, number: int, s: dict, index: int, total: int) -> Image.Image:
        img = self._canvas("content", number)
        draw = ImageDraw.Draw(img)
        if self.header:
            self._header(img, draw, index, total)
        else:
            self._number(img, draw, number)
        y0 = self.top0 + (10 if self.header else 110)
        bottom = H - 130
        best = None
        for k in (1.0, 0.92, 0.85, 0.78, 0.72, 0.66, 0.6):
            h = self._blocks_all(img, draw, s, y0, k, go=False)
            best = k
            if y0 + h <= bottom:
                break
        self._blocks_all(img, draw, s, y0, best, go=True)
        self._footer(draw, index, total)
        return img

    def _blocks_all(self, img, draw, s: dict, y0: int, k: float, go: bool) -> int:
        y = y0 + self._title2(draw, s.get("title", ""), y0, k, go) + int(44 * k)
        kind = s["kind"]
        y = getattr(self, f"_b_{kind}")(img, draw, s, y, k, go)
        if s.get("banner"):
            y += int(26 * k)
            f, lines, lh, th = self._tx(s["banner"], self.f_title, int(34 * k), W - 2 * PAD - 40)
            h = th + int(44 * k)
            if go:
                c = self._panel(img, draw, (PAD - 24, y, W - PAD + 24, y + h), "strong")
                color = self.accent if _lum(self.bg) > 0.4 else c["title"]
                for i, ln in enumerate(lines):
                    draw.text((W // 2, y + int(22 * k) + i * lh + lh // 2), ln, font=f, fill=color, anchor="mm")
            y += h
        if s.get("note"):
            y += int(40 * k)
            f, lines, lh, th = self._tx(s["note"], self.f_title if _lum(self.bg) > 0.4 else self.f_med, int(34 * k), W - 2 * PAD)
            self._put(draw, f, lines, lh, PAD, y, self.fg if _lum(self.bg) > 0.4 else self.muted, go)
            y += th
        return y - y0

    def _title2(self, draw, title: str, y: int, k: float, go: bool) -> int:
        """Заголовок: часть до **выделения** — основным цветом, выделенное — с новой строки акцентным."""
        t = self._case(title)
        i = t.find("**")
        a, b = (t[:i].strip(), t[i:].strip()) if i > 0 else (t, "")
        size = int(76 * self.scale * k)
        while True:
            f = self._font(self.f_title, size)
            la = self._wrap(plain(a), f, W - 2 * PAD) if a else []
            lb = self._wrap(b, f, W - 2 * PAD) if b else []
            lh = int(size * 1.12)
            if (len(la) + len(lb)) * lh <= 300 * k or size < 40:
                break
            size -= 4
        if go:
            yy = y
            for ln in la:
                draw.text((PAD, yy), ln, font=f, fill=self.fg)
                yy += lh
            saved = self.words_hl
            self.words_hl = True
            for ln in lb:
                self._rich(draw, PAD, yy, ln, f, self.fg)
                yy += lh
            self.words_hl = saved
        return (len(la) + len(lb)) * lh

    # --- виды блоков ---
    def _b_list(self, img, draw, s, y, k, go):
        x0, x1, pad, gap, isz = PAD - 24, W - PAD + 24, int(34 * k), int(22 * k), int(96 * k)
        for it in s["items"]:
            has = self._icon_w(it.get("icon"))
            tx = x0 + pad + (isz + int(28 * k) if has else 0)
            ft, lt, lht, ht = self._tx(it.get("title", ""), self.f_title, int(40 * k), x1 - pad - tx, 1.2)
            fb, lb, lhb, hb = self._tx(it.get("text", ""), self.f_med, int(31 * k), x1 - pad - tx, 1.38)
            inner = ht + (int(10 * k) + hb if lb else 0)
            h = max(isz if has else 0, inner) + 2 * pad
            if go:
                c = self._panel(img, draw, (x0, y, x1, y + h), "plain")
                if has:
                    self._icon(img, draw, it["icon"], x0 + pad, y + (h - isz) // 2, isz)
                ty = y + (h - inner) // 2
                self._put(draw, ft, lt, lht, tx, ty, c["title"], go)
                self._put(draw, fb, lb, lhb, tx, ty + ht + int(10 * k), c["text"], go)
            y += h + gap
        return y - gap

    def _b_big(self, img, draw, s, y, k, go):
        x0, x1, pad = PAD - 24, W - PAD + 24, int(42 * k)
        fl, ll, lhl, hl = self._tx(s.get("label", ""), self.f_title, int(36 * k), x1 - x0 - 2 * pad)
        size = int(200 * k)
        fv = self._font(self.f_title, size)
        while fv.getlength(s["value"]) > x1 - x0 - 2 * pad and size > 60:
            size -= 8
            fv = self._font(self.f_title, size)
        cap = self._cap(fv, s["value"])
        h = pad + hl + int(26 * k) + cap + pad + int(8 * k)
        if go:
            c = self._panel(img, draw, (x0, y, x1, y + h), "strong")
            self._put(draw, fl, ll, lhl, x0 + pad, y + pad, c["title"], go)
            draw.text((x0 + pad - 4, y + h - pad), s["value"], font=fv, fill=c["title"], anchor="ls")
        y += h
        items = s.get("items") or []
        if items:
            y += int(24 * k)
            n, gap = len(items), int(24 * k)
            cw = (x1 - x0 - gap * (n - 1)) // n
            isz, p2 = int(64 * k), int(30 * k)
            fvs = self._font(self.f_title, int(84 * k))
            caps = max(self._cap(fvs, it.get("value", "")) for it in items)
            h2 = p2 + isz + int(30 * k) + caps + p2
            for i, it in enumerate(items):
                cx = x0 + i * (cw + gap)
                if go:
                    c = self._panel(img, draw, (cx, y, cx + cw, y + h2), "plain")
                    has = self._icon_w(it.get("icon"))
                    if has:
                        self._icon(img, draw, it["icon"], cx + p2, y + p2, isz)
                    tx = cx + p2 + (isz + int(18 * k) if has else 0)
                    ft = self._font(self.f_title, int(34 * k))
                    draw.text((tx, y + p2 + isz // 2), plain(it.get("title", "")), font=ft, fill=c["title"], anchor="lm")
                    draw.text((cx + p2 + int(8 * k), y + h2 - p2), it.get("value", ""), font=fvs,
                              fill=self.accent if _lum(self.bg) < 0.4 else self.word, anchor="ls")
            y += h2
        return y

    def _b_numbers(self, img, draw, s, y, k, go):
        x0, x1, pad, gap, isz = PAD - 24, W - PAD + 24, int(40 * k), int(30 * k), int(76 * k)
        for i, it in enumerate(s["items"]):
            fv = self._font(self.f_title, int(136 * k))
            val = it.get("value", "")
            vw = int(fv.getlength(val)) if val else 0
            cap = self._cap(fv, val) if val else 0
            tx = x0 + pad + int(10 * k) + (vw + int(40 * k) if vw else 0)
            fb, lb, lhb, hb = self._tx(it.get("text", ""), self.f_med, int(31 * k), x1 - pad - tx, 1.38)
            ft = self._font(self.f_title, int(42 * k))
            body = max(cap, hb)
            h = pad + isz + int(26 * k) + body + pad
            if go:
                c = self._panel(img, draw, (x0, y, x1, y + h), "strong" if i % 2 else "plain")
                self._icon(img, draw, it.get("icon") or str(i + 1), x0 + pad - int(6 * k), y + pad, isz)
                draw.text((x0 + pad + isz + int(14 * k), y + pad + isz // 2), plain(it.get("title", "")), font=ft,
                          fill=c["title"], anchor="lm")
                by = y + pad + isz + int(26 * k)
                if val:
                    draw.text((x0 + pad + int(10 * k), by + (body + cap) // 2), val, font=fv, fill=c["value"], anchor="ls")
                self._put(draw, fb, lb, lhb, tx, by + (body - hb) // 2, c["text"], go)
            y += h + gap
        return y - gap

    def _b_calc(self, img, draw, s, y, k, go):
        x0, x1, pad, gap = PAD - 24, W - PAD + 24, int(34 * k), int(22 * k)
        for it in s["items"]:
            val = it.get("value", "")
            if not val:  # предмет расчёта: иконка + название + пояснение
                isz = int(120 * k)
                has = self._icon_w(it.get("icon"))
                tx = x0 + pad + (isz + int(26 * k) if has else 0)
                ft, lt, lht, ht = self._tx(it.get("title", ""), self.f_title, int(42 * k), x1 - pad - tx, 1.2)
                fb, lb, lhb, hb = self._tx(it.get("text", ""), self.f_med, int(30 * k), x1 - pad - tx)
                inner = ht + (int(12 * k) + hb if lb else 0)
                h = max(isz if has else 0, inner) + 2 * pad
                if go:
                    c = self._panel(img, draw, (x0, y, x1, y + h), "plain")
                    if has:
                        self._icon(img, draw, it["icon"], x0 + pad - int(8 * k), y + (h - isz) // 2, isz)
                    ty = y + (h - inner) // 2
                    self._put(draw, ft, lt, lht, tx, ty, c["title"], go)
                    self._put(draw, fb, lb, lhb, tx, ty + ht + int(12 * k), c["text"], go)
            else:
                fv = self._font(self.f_title, int(92 * k))
                vw = int(fv.getlength(val))
                tw = x1 - x0 - 2 * pad - vw - int(30 * k)
                ft, lt, lht, ht = self._tx(it.get("title", ""), self.f_title, int(40 * k), tw, 1.2)
                fb, lb, lhb, hb = self._tx(it.get("text", ""), self.f_med, int(31 * k), tw)
                inner = ht + (int(10 * k) + hb if lb else 0)
                h = max(inner, self._cap(fv, val)) + 2 * pad + int(24 * k)
                if go:
                    c = self._panel(img, draw, (x0, y, x1, y + h), "strong" if it.get("main") else "soft")
                    ty = y + (h - inner) // 2
                    self._put(draw, ft, lt, lht, x0 + pad, ty, c["title"], go)
                    self._put(draw, fb, lb, lhb, x0 + pad, ty + ht + int(10 * k), c["text"], go)
                    draw.text((x1 - pad, y + h // 2), val, font=fv, fill=c["title"], anchor="rm")
            y += h + gap
        total = s.get("total") or {}
        if total.get("value"):
            y += int(20 * k)
            fl = self._font(self.f_med, int(34 * k))
            fv = self._font(self.f_title, int(88 * k))
            while fv.getlength(total["value"]) > x1 - x0 - 2 * pad and fv.size > 30:
                fv = self._font(self.f_title, fv.size - 6)
            cap = self._cap(fv, total["value"])
            h = int(44 * k) + int(32 * k) + int(28 * k) + cap + int(44 * k)
            if go:
                c = self._panel(img, draw, (x0, y, x1, y + h), "outline")
                draw.text((x0 + pad, y + int(44 * k)), plain(total.get("label", "")), font=fl, fill=c["text"])
                draw.text((x0 + pad, y + h - int(44 * k)), total["value"], font=fv,
                          fill=self.accent if _lum(self.bg) < 0.4 else self.word, anchor="ls")
            y += h + gap
        return y - gap

    def _b_cards(self, img, draw, s, y, k, go):
        x0, x1, pad, gap, isz = PAD - 24, W - PAD + 24, int(44 * k), int(32 * k), int(84 * k)
        for i, it in enumerate(s["items"]):
            has = self._icon_w(it.get("icon"))
            ft = self._font(self.f_title, int(42 * k))
            fb, lb, lhb, hb = self._tx(it.get("text", ""), self.f_med, int(33 * k), x1 - x0 - 2 * pad, 1.42)
            h = pad + isz + (int(28 * k) + hb if lb else 0) + pad
            if go:
                c = self._panel(img, draw, (x0, y, x1, y + h), "strong" if i % 2 else "plain")
                if has:
                    self._icon(img, draw, it["icon"], x0 + pad - int(6 * k), y + pad, isz)
                draw.text((x0 + pad + (isz + int(20 * k) if has else 0), y + pad + isz // 2), plain(it.get("title", "")),
                          font=ft, fill=c["title"], anchor="lm")
                self._put(draw, fb, lb, lhb, x0 + pad, y + pad + isz + int(28 * k), c["text"], go)
            y += h + gap
        return y - gap

    def _b_quote(self, img, draw, s, y, k, go):
        x0, x1 = PAD - 24, W - PAD + 24
        if s.get("tag") and go:
            self._pill(draw, PAD, y, plain(s["tag"]).upper(), int(28 * k))
        y += int(46 * k) + int(60 * k) if s.get("tag") else 0
        fq = self._font(self.f_title, int(220 * k))
        if go:
            draw.text((PAD - 8, y + int(150 * k)), "«", font=fq, fill=self.accent, anchor="ls")
        y += int(130 * k)
        f, lines, lh, th = self._tx(s.get("text", ""), self.f_title, int(44 * k), W - 2 * PAD, 1.3)
        self._put(draw, f, lines, lh, PAD, y, self.fg, go)
        y += th
        if s.get("question"):
            y += int(60 * k)
            pad, isz = int(38 * k), int(70 * k)
            has = self._icon_w("💬")
            tx = x0 + pad + (isz + int(20 * k) if has else 0)
            ft, lt, lht, ht = self._tx(s["question"], self.f_title, int(40 * k), x1 - pad - tx, 1.2)
            fa, la, lha, ha = self._tx(s.get("answer", ""), self.f_med, int(32 * k), x1 - x0 - 2 * pad)
            h = pad + max(isz, ht) + (int(22 * k) + ha if la else 0) + pad
            if go:
                c = self._panel(img, draw, (x0, y, x1, y + h), "strong")
                if has:
                    self._icon(img, draw, "💬", x0 + pad, y + pad, isz)
                self._put(draw, ft, lt, lht, tx, y + pad + max(0, (isz - ht) // 2), c["title"], go)
                self._put(draw, fa, la, lha, x0 + pad, y + pad + max(isz, ht) + int(22 * k), c["value"], go)
            y += h
        link = s.get("link")
        if link:
            y += int(36 * k)
            if go:
                self._pill(draw, PAD, y, link, int(34 * k))
            y += int(34 * k * 1.65)
        return y


def render_carousel(post: dict, cfg: dict, out_dir: Path) -> list[Path]:
    """Рисует все слайды поста и возвращает пути к файлам (01.jpg, 02.jpg, …)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    car = cfg["carousel"]
    cta = car.get("cta_slide", {})
    r = Renderer(cfg["design"], car.get("handle", ""))
    r.source = ", ".join(x for x in (post.get("source_name"), post.get("source_date")) if x)

    slides = post["slides"]
    # Instagram: максимум 10 элементов в карусели
    max_content = 10 - 1 - (1 if cta.get("enabled") else 0)
    slides = slides[:max_content]
    total = 1 + len(slides) + (1 if cta.get("enabled") else 0)

    c = post["cover"]
    images = [r.cover(c["title"], c["subtitle"], total, c.get("tag", ""), c.get("emoji", ""), c.get("badge", ""))]
    for i, s in enumerate(slides, start=1):
        images.append(r.slide(i, s, i, total))
    if cta.get("enabled"):
        images.append(r.cta(cta.get("title", ""), cta.get("text", ""), total - 1, total))

    paths = []
    for i, img in enumerate(images, start=1):
        p = out_dir / f"{i:02d}.jpg"
        img.save(p, "JPEG", quality=92, optimize=True, progressive=False)
        paths.append(p)
    return paths
