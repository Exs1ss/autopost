"""Оформление карусели по примерам: фото, скриншоты, страницы брендбука (PDF) и файлы шрифтов.

Как это работает:
1. Пользователь присылает боту картинки или PDF — они копятся в «подборке» (state/style/inbox).
2. analyze(): считаем самые частые цвета на картинках, показываем картинки ИИ (если он умеет смотреть)
   и просим подобрать палитру слайдов. Без ИИ — подбираем палитру сами по частым цветам.
3. Палитру проверяем на читаемость (контраст текста и фона) и при необходимости поправляем.
4. Шрифты .ttf/.otf сохраняются в fonts/custom и ставятся на заголовки и/или текст.
"""
from __future__ import annotations

import colorsys
import io
import json
import re
import shutil
import time
from collections import Counter
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import llm
from .config import ROOT

MAX_INBOX = 12  # сколько картинок держим в подборке
MAX_PDF_PAGES = 8
LLM_IMAGES = 6  # сколько картинок показываем ИИ
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
FONT_EXT = {".ttf", ".otf"}
HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


class StyleError(RuntimeError):
    pass


# ---------- пути (через функции, чтобы в тестах можно было подменить ROOT) ----------
def style_dir() -> Path:
    return ROOT / "state" / "style"


def inbox_dir() -> Path:
    return style_dir() / "inbox"


def proposal_path() -> Path:
    return style_dir() / "proposal.json"


def wishes_path() -> Path:
    return style_dir() / "wishes.txt"


def fonts_dir() -> Path:
    return ROOT / "fonts" / "custom"


def backgrounds_dir() -> Path:
    return ROOT / "assets" / "backgrounds"


# ---------- подборка примеров ----------
def kind_of(name: str, mime: str = "") -> str:
    ext = Path(name or "").suffix.lower()
    if ext in FONT_EXT or "font" in mime:
        return "font"
    if ext == ".pdf" or mime == "application/pdf":
        return "pdf"
    if ext in IMAGE_EXT or mime.startswith("image/"):
        return "image"
    return "other"


def inbox() -> list[Path]:
    d = inbox_dir()
    return sorted(d.glob("*.jpg")) if d.exists() else []


def clear_inbox() -> None:
    shutil.rmtree(inbox_dir(), ignore_errors=True)
    wishes_path().unlink(missing_ok=True)


def add_wish(text: str) -> None:
    text = (text or "").strip()
    if text:
        wishes_path().parent.mkdir(parents=True, exist_ok=True)
        with open(wishes_path(), "a", encoding="utf-8") as f:
            f.write(text[:500] + "\n")


def wishes() -> str:
    p = wishes_path()
    return p.read_text(encoding="utf-8").strip() if p.exists() else ""


def _save_image(img: Image.Image, tag: str) -> Path:
    d = inbox_dir()
    d.mkdir(parents=True, exist_ok=True)
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        img = bg
    img = img.convert("RGB")
    img.thumbnail((1600, 1600))
    p = d / f"{time.time_ns()}-{tag}.jpg"
    img.save(p, "JPEG", quality=88)
    return p


def add_reference(data: bytes, name: str, mime: str = "") -> list[Path]:
    """Добавляет картинку или PDF (страницы) в подборку. Возвращает сохранённые файлы."""
    kind = kind_of(name, mime)
    saved: list[Path] = []
    if kind == "pdf":
        try:
            import pymupdf
        except ImportError as e:  # pragma: no cover
            raise StyleError("для PDF нужна библиотека pymupdf: pip install pymupdf") from e
        try:
            doc = pymupdf.open(stream=data, filetype="pdf")
        except Exception as e:  # noqa: BLE001
            raise StyleError(f"не получилось открыть PDF: {e}") from e
        with doc:
            for i, page in enumerate(doc):
                if i >= MAX_PDF_PAGES:
                    break
                zoom = 1400 / max(page.rect.width, page.rect.height, 1)
                pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
                saved.append(_save_image(Image.open(io.BytesIO(pix.tobytes("png"))), f"pdf{i + 1}"))
        if not saved:
            raise StyleError("в PDF нет страниц")
    elif kind == "image":
        try:
            img = Image.open(io.BytesIO(data))
            img.load()
        except Exception as e:  # noqa: BLE001
            raise StyleError(f"не получилось открыть картинку: {e}") from e
        saved.append(_save_image(img, "img"))
    else:
        raise StyleError("пришлите картинку (JPG/PNG), PDF брендбука или файл шрифта .ttf/.otf")
    # держим подборку небольшой: старые картинки уходят
    files = inbox()
    for old in files[: max(0, len(files) - MAX_INBOX)]:
        old.unlink(missing_ok=True)
    return saved


# ---------- примеры по ссылке ----------
LINK_IMAGES = 4  # сколько картинок брать со страницы
MAX_FILE = 25 * 1024 * 1024
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def looks_like_file(url: str) -> bool:
    """Прямая ссылка на картинку или PDF (по расширению в адресе)."""
    ext = Path(urlparse(url).path).suffix.lower()
    return ext in IMAGE_EXT or ext == ".pdf"


def _download(url: str, limit: int = MAX_FILE) -> tuple[bytes, str]:
    if urlparse(url).scheme not in ("http", "https"):
        raise StyleError("нужна ссылка, начинающаяся с http:// или https://")
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "ru,en;q=0.8"}, timeout=30, stream=True)
    except requests.RequestException as e:
        raise StyleError(f"не удалось открыть ссылку: {e}") from e
    with r:
        if r.status_code >= 400:
            raise StyleError(f"сайт ответил ошибкой {r.status_code} (возможно, закрыт для ботов или нужен вход)")
        data = b""
        for chunk in r.iter_content(65536):
            data += chunk
            if len(data) > limit:
                raise StyleError("файл по ссылке слишком большой (больше 25 МБ)")
        return data, r.headers.get("content-type", "").split(";")[0].strip().lower()


def _page_images(page: str, base: str) -> list[str]:
    found: list[str] = []
    for pat in (r'<meta[^>]+(?:property|name)=["\'](?:og:image(?::secure_url)?|twitter:image)["\'][^>]*content=["\']([^"\']+)',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\'](?:og:image|twitter:image)["\']',
                r'<link[^>]+rel=["\']image_src["\'][^>]*href=["\']([^"\']+)',
                r'<img[^>]+(?:data-src|src)=["\']([^"\']+)'):
        for m in re.finditer(pat, page, re.I):
            u = urljoin(base, unescape(m.group(1).strip()))
            if u.startswith("http") and not urlparse(u).path.lower().endswith(".svg") and u not in found:
                found.append(u)
    return found


def _page_colors(page: str, base: str) -> list[str]:
    css = " ".join(re.findall(r"(?is)<style[^>]*>(.*?)</style>", page))
    css += " ".join(re.findall(r'style=["\']([^"\']+)', page))
    for href in re.findall(r'<link[^>]+rel=["\']stylesheet["\'][^>]*href=["\']([^"\']+)', page, re.I)[:3]:
        try:
            data, _ = _download(urljoin(base, unescape(href)), limit=2 * 1024 * 1024)
            css += data.decode("utf-8", "ignore")
        except StyleError:
            continue
    counts: Counter = Counter()
    for m in re.finditer(r'<meta[^>]+name=["\']theme-color["\'][^>]*content=["\'](#[0-9a-fA-F]{3,6})', page, re.I):
        counts[m.group(1)] += 50
    for h in re.findall(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![0-9a-zA-Z])", css):
        counts[h] += 1
    out: list[str] = []
    for h, _ in counts.most_common(40):
        h = h.upper()
        if len(h) == 4:
            h = "#" + "".join(c * 2 for c in h[1:])
        if h not in out:
            out.append(h)
    return out[:8]


def _swatch(colors: list[str]) -> Image.Image:
    img = Image.new("RGB", (800, 800), colors[0])
    d = ImageDraw.Draw(img)
    w = 800 // max(len(colors), 1)
    for i, c in enumerate(colors):
        d.rectangle([i * w, 500, (i + 1) * w, 800], fill=c)
    return img


def from_url(url: str) -> dict:
    """Берёт примеры по ссылке: картинку, PDF или страницу (её картинки и цвета из CSS).

    → {"saved": [пути], "images": сколько картинок, "colors": [цвета сайта], "site": домен}
    """
    site = urlparse(url).netloc.lower().removeprefix("www.")
    data, ctype = _download(url)
    name = Path(urlparse(url).path).name or "file"
    if ctype.startswith("image/") or ctype == "application/pdf" or (looks_like_file(url) and "html" not in ctype):
        saved = add_reference(data, name, ctype)
        return {"saved": saved, "images": len(saved), "colors": [], "site": site}
    if "html" not in ctype and ctype:
        raise StyleError(f"по ссылке не страница и не картинка ({ctype})")
    page = data.decode("utf-8", "ignore")
    saved: list[Path] = []
    for img_url in _page_images(page, url)[:15]:
        if len(saved) >= LINK_IMAGES:
            break
        try:
            raw, itype = _download(img_url, limit=10 * 1024 * 1024)
            if itype and not itype.startswith("image/"):
                continue
            with Image.open(io.BytesIO(raw)) as im:
                if min(im.size) < 200:  # иконки и пиксели не нужны
                    continue
            saved += add_reference(raw, "web.jpg", "image/jpeg")
        except (StyleError, OSError, Image.DecompressionBombError):
            continue
    colors = _page_colors(page, url)
    if colors:
        add_wish(f"Фирменные цвета сайта {site} (из его оформления): {', '.join(colors)}")
    if not saved and colors:
        saved.append(_save_image(_swatch(colors), "site-colors"))
    if not saved:
        raise StyleError("на странице не нашлось ни картинок, ни цветов (возможно, сайт закрыт для ботов). "
                         "Пришлите скриншот страницы.")
    return {"saved": saved, "images": sum(1 for p in saved if "site-colors" not in p.name), "colors": colors, "site": site}


# ---------- цвета ----------
def to_hex(rgb) -> str:
    return "#{:02X}{:02X}{:02X}".format(*(max(0, min(255, int(round(v)))) for v in rgb[:3]))


def to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def luminance(h: str) -> float:
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = to_rgb(h)
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def saturation(h: str) -> float:
    r, g, b = (v / 255 for v in to_rgb(h))
    return colorsys.rgb_to_hls(r, g, b)[2]


def mix(a: str, b: str, t: float) -> str:
    ra, rb = to_rgb(a), to_rgb(b)
    return to_hex([ra[i] + (rb[i] - ra[i]) * t for i in range(3)])


def ensure_contrast(fg: str, bgs: list[str], target: float) -> str:
    """Сдвигает цвет к белому или чёрному, пока он не станет читаться на всех фонах."""
    if all(contrast(fg, b) >= target for b in bgs):
        return fg
    dark_bg = sum(luminance(b) for b in bgs) / len(bgs) < 0.18
    goal = "#FFFFFF" if dark_bg else "#000000"
    for step in range(1, 21):
        c = mix(fg, goal, step / 20)
        if all(contrast(c, b) >= target for b in bgs):
            return c
    return goal


def palette(images: list[Path], k: int = 8) -> list[tuple[str, float]]:
    """Самые частые цвета на картинках: [(#RRGGBB, доля площади), …] по убыванию."""
    counts: dict[tuple[int, int, int], float] = {}
    for p in images:
        with Image.open(p) as im:
            im = im.convert("RGB")
            im.thumbnail((240, 240))
            q = im.quantize(colors=k, method=Image.Quantize.MEDIANCUT)
            pal = q.getpalette() or []
            total = im.width * im.height
            for n, idx in q.getcolors() or []:
                rgb = tuple(pal[idx * 3 : idx * 3 + 3])
                counts[rgb] = counts.get(rgb, 0) + n / total / max(len(images), 1)
    merged: list[list] = []
    for rgb, share in sorted(counts.items(), key=lambda x: -x[1]):
        for m in merged:
            if sum((a - b) ** 2 for a, b in zip(m[0], rgb)) < 28**2:
                m[1] += share
                break
        else:
            merged.append([rgb, share])
    merged.sort(key=lambda m: -m[1])
    return [(to_hex(rgb), round(share, 3)) for rgb, share in merged[:10]]


def heuristic(pal: list[tuple[str, float]]) -> dict:
    """Палитра без ИИ: фон — самый частый цвет, акцент — самый насыщенный и заметный."""
    if not pal:
        raise StyleError("на картинках не нашлось цветов")
    bg = pal[0][0]
    bg2 = None
    for h, share in pal[1:4]:
        if share > 0.06 and abs(luminance(h) - luminance(bg)) < 0.08 and contrast(h, bg) > 1.08:
            bg2 = h
            break
    bgs = [bg] + ([bg2] if bg2 else [])
    text = max((h for h, _ in pal), key=lambda h: min(contrast(h, b) for b in bgs))
    if min(contrast(text, b) for b in bgs) < 7:
        text = "#F5F5F7" if luminance(bg) < 0.18 else "#121212"
    accents = [h for h, s in pal if h not in (bg, bg2) and saturation(h) > 0.35]
    accent = max(accents, key=lambda h: saturation(h) * min(contrast(h, b) for b in bgs)) if accents else mix(text, bg, 0.25)
    return {"background": bg, "background_2": bg2, "text": text, "muted": mix(text, bg, 0.38), "accent": accent}


def fix_design(d: dict) -> dict:
    """Проверяет цвета и контраст; возвращает исправленную палитру."""
    out = {}
    for key in ("background", "text", "muted", "accent"):
        v = str(d.get(key) or "").strip()
        if not HEX_RE.match(v):
            raise StyleError(f"неверный цвет {key}: {v!r}")
        out[key] = v.upper()
    bg2 = str(d.get("background_2") or "").strip()
    out["background_2"] = bg2.upper() if HEX_RE.match(bg2) else None
    bgs = [out["background"]] + ([out["background_2"]] if out["background_2"] else [])
    out["text"] = ensure_contrast(out["text"], bgs, 7.0)
    out["muted"] = ensure_contrast(out["muted"], bgs, 3.5)
    out["accent"] = ensure_contrast(out["accent"], bgs, 3.0)
    return out


# ---------- анализ ----------
SYSTEM = """Ты — арт-директор. Изучаешь брендбуки и референсы и подбираешь оформление для слайдов Instagram-карусели.
Отвечаешь СТРОГО одним JSON-объектом без пояснений и без markdown-обёрток."""

PROMPT = """Перед тобой {n} картинок-референсов оформления (страницы брендбука и/или фото).
Цвета, которые чаще всего встречаются на картинках (доля площади): {palette}
{wishes_line}{avoid_line}
Подбери оформление слайдов карусели 1080×1350 в этом стиле. Устройство слайда: фон (сплошной цвет или
вертикальный градиент из двух близких цветов), крупный заголовок, основной текст, второстепенный текст
и акцентный цвет для номеров, полосок и стрелок. Текст должен легко читаться на фоне.
Если в брендбуке указаны фирменные цвета (HEX) — используй именно их.

Верни JSON:
{{
  "background": "#RRGGBB",
  "background_2": "#RRGGBB или null",
  "text": "#RRGGBB",
  "muted": "#RRGGBB",
  "accent": "#RRGGBB",
  "fonts_seen": ["названия шрифтов, если они видны или указаны в брендбуке"],
  "font_style": "одно из: геометрический, гротеск, антиква, узкий, скруглённый, моноширинный, рукописный",
  "background_photo": номер картинки (с 1), которая хорошо подойдёт фоном слайдов под затемнением, или null,
  "summary": "1–2 предложения по-русски: какой это стиль и почему такие цвета"
}}"""


def _jpeg(p: Path, size: int = 1024) -> bytes:
    with Image.open(p) as im:
        im = im.convert("RGB")
        im.thumbnail((size, size))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        return buf.getvalue()


def analyze(cfg: dict, images: list[Path] | None = None, note: str | None = None, avoid: dict | None = None) -> dict:
    """Подбирает палитру по подборке. Возвращает предложение (его можно сохранить и применить)."""
    images = images if images is not None else inbox()
    if not images:
        raise StyleError("подборка пуста — пришлите картинки, скриншоты или PDF брендбука")
    pal = palette(images)
    wish = "\n".join(x for x in (wishes(), note or "") if x).strip()
    proposal: dict = {"palette": pal, "source": "ai", "images": [p.name for p in images]}
    try:
        use = images[:LLM_IMAGES]
        prompt_text = PROMPT.format(
            n=len(use),
            palette=", ".join(f"{h} ({int(s * 100)}%)" for h, s in pal),
            wishes_line=f"Пожелания владельца: {wish}\n" if wish else "",
            avoid_line=("Это уже предлагали, дай заметно другой вариант в том же стиле: "
                        + json.dumps({k: avoid.get(k) for k in ("background", "accent")}, ensure_ascii=False) + "\n")
            if avoid else "",
        )
        parts: list[tuple[str, object]] = [("text", prompt_text)] + [("image", _jpeg(p)) for p in use]
        data = llm.complete_json(cfg, SYSTEM, parts)
        proposal["design"] = fix_design(data)
        proposal["summary"] = str(data.get("summary") or "").strip()[:400]
        proposal["fonts_seen"] = [str(f)[:60] for f in (data.get("fonts_seen") or []) if str(f).strip()][:5]
        proposal["font_style"] = str(data.get("font_style") or "")[:40]
        bp = data.get("background_photo")
        if isinstance(bp, int) and 1 <= bp <= len(use):
            proposal["background_photo"] = use[bp - 1].name
    except (Exception, SystemExit) as e:  # noqa: BLE001 — без ИИ подбираем сами
        proposal["source"] = "local"
        proposal["ai_error"] = str(e)[:300]
        proposal["design"] = fix_design(heuristic(pal))
        proposal["summary"] = "Цвета подобраны по самым частым оттенкам на картинках."
    return proposal


def save_proposal(p: dict) -> None:
    proposal_path().parent.mkdir(parents=True, exist_ok=True)
    proposal_path().write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")


def load_proposal() -> dict | None:
    try:
        return json.loads(proposal_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def drop_proposal() -> None:
    proposal_path().unlink(missing_ok=True)


def make_background(name: str | None) -> str:
    """Копирует картинку из подборки в assets/backgrounds; возвращает путь относительно проекта."""
    files = inbox()
    src = next((p for p in files if p.name == name), None) or (files[0] if files else None)
    if not src:
        raise StyleError("в подборке нет картинок для фона")
    d = backgrounds_dir()
    d.mkdir(parents=True, exist_ok=True)
    dst = d / f"bg-{time.strftime('%Y%m%d-%H%M%S')}.jpg"
    with Image.open(src) as im:
        ImageOps.fit(im.convert("RGB"), (1080, 1350)).save(dst, "JPEG", quality=90)
    return dst.relative_to(ROOT).as_posix()


# ---------- шрифты ----------
def _has_cyrillic(font: ImageFont.FreeTypeFont) -> bool:
    """Есть ли в шрифте кириллица: сравниваем с заведомо отсутствующим символом."""
    def mask(s):
        img = Image.new("L", (400, 120))
        ImageDraw.Draw(img).text((5, 5), s, font=font, fill=255)
        return img.tobytes()

    missing = mask("\U000F0000\U000F0001\U000F0002")
    return mask("ЖЯЩ") != missing and mask("Ж") != mask("\U000F0000")


def save_font(data: bytes, name: str) -> dict:
    """Сохраняет шрифт. Возвращает {"id", "path", "family", "cyrillic"}."""
    ext = Path(name).suffix.lower()
    if ext not in FONT_EXT:
        raise StyleError("шрифт должен быть файлом .ttf или .otf")
    if len(data) > 15 * 1024 * 1024:
        raise StyleError("файл шрифта слишком большой")
    try:
        font = ImageFont.truetype(io.BytesIO(data), 48)
        family, style_name = font.getname()
    except Exception as e:  # noqa: BLE001
        raise StyleError(f"это не похоже на шрифт: {e}") from e
    stem = re.sub(r"[^A-Za-z0-9]+", "-", f"{family}-{style_name}").strip("-")[:40] or f"font-{int(time.time())}"
    d = fonts_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{stem}{ext}"
    path.write_bytes(data)
    return {"id": stem, "path": path.relative_to(ROOT).as_posix(), "family": f"{family} {style_name}".strip(),
            "cyrillic": _has_cyrillic(font)}


def find_font(font_id: str) -> str | None:
    for ext in FONT_EXT:
        p = fonts_dir() / f"{font_id}{ext}"
        if p.exists():
            return p.relative_to(ROOT).as_posix()
    return None
