"""Рисует слайды карусели 1080×1350 (JPEG — единственный формат, который принимает Instagram API)."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .config import ROOT

W, H = 1080, 1350
PAD = 96


def _hex(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return tuple(int(c[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


class Renderer:
    def __init__(self, design: dict, handle: str):
        self.d = design
        self.handle = handle
        self.bg = _hex(design["background"])
        self.bg2 = _hex(design["background_2"]) if design.get("background_2") else None
        self.fg = _hex(design["text"])
        self.muted = _hex(design["muted"])
        self.accent = _hex(design["accent"])
        self.f_title = str(ROOT / design["font_title"])
        self.f_body = str(ROOT / design["font_body"])
        self.f_med = str(ROOT / design.get("font_medium", design["font_body"]))
        # фото фоном (под затемнением цветом фона): background_image + background_overlay (0…1)
        self.photo = None
        if design.get("background_image"):
            path = ROOT / design["background_image"]
            if path.exists():
                with Image.open(path) as im:
                    self.photo = ImageOps.fit(im.convert("RGB"), (W, H))
        self.overlay = min(0.95, max(0.3, float(design.get("background_overlay", 0.78))))

    # ---------- базовые утилиты ----------
    def _font(self, path: str, size: int) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(path, size)

    def _canvas(self) -> Image.Image:
        img = Image.new("RGB", (W, H), self.bg)
        if self.bg2:
            top, bottom = self.bg, self.bg2
            draw = ImageDraw.Draw(img)
            for y in range(H):
                t = y / (H - 1)
                draw.line([(0, y), (W, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
        if self.photo is not None:
            img = Image.blend(self.photo, img, self.overlay)
        return img

    @staticmethod
    def _wrap(text: str, font: ImageFont.FreeTypeFont, max_w: int) -> list[str]:
        lines: list[str] = []
        for para in text.split("\n"):
            para = para.strip()
            if not para:
                lines.append("")
                continue
            if para.startswith("• "):
                indent = font.getlength("•  ")
                sub = Renderer._wrap(para[2:], font, int(max_w - indent))
                lines.append("• " + sub[0])
                lines.extend("\t" + s for s in sub[1:])
                continue
            words, cur = para.split(), ""
            for w in words:
                trial = f"{cur} {w}".strip()
                if font.getlength(trial) <= max_w:
                    cur = trial
                else:
                    if cur:
                        lines.append(cur)
                    # очень длинное слово — режем принудительно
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

    def _draw_lines(self, draw, lines, font, line_h, x, y, color):
        for line in lines:
            if line.startswith("• "):
                draw.text((x, y), "•", font=font, fill=self.accent)
                draw.text((x + font.getlength("•  "), y), line[2:], font=font, fill=color)
            elif line.startswith("\t"):
                draw.text((x + font.getlength("•  "), y), line[1:], font=font, fill=color)
            else:
                draw.text((x, y), line, font=font, fill=color)
            y += line_h
        return y

    def _footer(self, draw, index: int, total: int, arrow: bool = True):
        f = self._font(self.f_med, 30)
        y = H - PAD + 10
        draw.text((PAD, y), self.handle, font=f, fill=self.muted, anchor="ls")
        # индикатор прогресса
        dot_r, gap = 6, 22
        dots_w = (total - 1) * gap
        cx = W // 2 - dots_w // 2
        for i in range(total):
            fill = self.accent if i == index else self.muted
            r = dot_r + 2 if i == index else dot_r - 1
            draw.ellipse([cx + i * gap - r, y - 10 - r, cx + i * gap + r, y - 10 + r], fill=fill)
        if arrow and index < total - 1:
            draw.text((W - PAD, y), "листай →", font=f, fill=self.accent, anchor="rs")

    # ---------- типы слайдов ----------
    def cover(self, title: str, subtitle: str, total: int) -> Image.Image:
        img = self._canvas()
        draw = ImageDraw.Draw(img)
        max_w = W - 2 * PAD
        f_t, l_t, lh_t, h_t = self._fit(title, self.f_title, max_w, 600, 128, 64, 1.1)
        f_s, l_s, lh_s, h_s = self._fit(subtitle, self.f_body, max_w, 280, 52, 32, 1.35)
        block = 16 + 70 + h_t + 50 + h_s
        y = max(180, (H - block) // 2 - 30)
        draw.rectangle([PAD, y, PAD + 120, y + 16], fill=self.accent)
        y += 86
        y = self._draw_lines(draw, l_t, f_t, lh_t, PAD, y, self.fg)
        self._draw_lines(draw, l_s, f_s, lh_s, PAD, y + 50, self.muted)
        self._footer(draw, 0, total)
        return img

    def content(self, number: int, title: str, text: str, index: int, total: int) -> Image.Image:
        img = self._canvas()
        draw = ImageDraw.Draw(img)
        max_w = W - 2 * PAD
        f_num = self._font(self.f_title, 140)
        draw.text((PAD - 6, PAD + 20), f"{number:02d}", font=f_num, fill=self.accent, anchor="lt")
        y = PAD + 230
        f_t, l_t, lh_t, _ = self._fit(title, self.f_title, max_w, 260, 76, 44, 1.12)
        y = self._draw_lines(draw, l_t, f_t, lh_t, PAD, y, self.fg)
        y += 40
        draw.rectangle([PAD, y, PAD + 80, y + 8], fill=self.accent)
        y += 60
        body_h = H - PAD - 90 - y
        f_b, l_b, lh_b, _ = self._fit(text, self.f_body, max_w, body_h, 56, 28, 1.42)
        self._draw_lines(draw, l_b, f_b, lh_b, PAD, y, self.fg)
        self._footer(draw, index, total)
        return img

    def cta(self, title: str, text: str, index: int, total: int) -> Image.Image:
        img = self._canvas()
        draw = ImageDraw.Draw(img)
        max_w = W - 2 * PAD
        f_t, l_t, lh_t, h_t = self._fit(title, self.f_title, max_w, 400, 96, 56, 1.12)
        f_b, l_b, lh_b, h_b = self._fit(text, self.f_body, max_w, 420, 46, 30, 1.4)
        block = h_t + 60 + 8 + 60 + h_b
        y = (H - block) // 2 - 40
        y = self._draw_lines(draw, l_t, f_t, lh_t, PAD, y, self.fg)
        y += 60
        draw.rectangle([PAD, y, PAD + 120, y + 8], fill=self.accent)
        y += 68
        self._draw_lines(draw, l_b, f_b, lh_b, PAD, y, self.muted)
        f_h = self._font(self.f_title, 54)
        draw.text((PAD, H - PAD - 120), self.handle, font=f_h, fill=self.accent, anchor="ls")
        self._footer(draw, index, total, arrow=False)
        return img


def render_carousel(post: dict, cfg: dict, out_dir: Path) -> list[Path]:
    """Рисует все слайды поста и возвращает пути к файлам (01.jpg, 02.jpg, …)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    car = cfg["carousel"]
    cta = car.get("cta_slide", {})
    r = Renderer(cfg["design"], car.get("handle", ""))

    slides = post["slides"]
    # Instagram: максимум 10 элементов в карусели
    max_content = 10 - 1 - (1 if cta.get("enabled") else 0)
    slides = slides[:max_content]
    total = 1 + len(slides) + (1 if cta.get("enabled") else 0)

    images = [r.cover(post["cover"]["title"], post["cover"]["subtitle"], total)]
    for i, s in enumerate(slides, start=1):
        images.append(r.content(i, s["title"], s["text"], i, total))
    if cta.get("enabled"):
        images.append(r.cta(cta.get("title", ""), cta.get("text", ""), total - 1, total))

    paths = []
    for i, img in enumerate(images, start=1):
        p = out_dir / f"{i:02d}.jpg"
        img.save(p, "JPEG", quality=92, optimize=True, progressive=False)
        paths.append(p)
    return paths
