"""Оформление карусели по примерам: фото, скриншоты, страницы брендбука (PDF) и файлы шрифтов.

Как это работает:
1. Пользователь присылает боту картинки, PDF, ZIP, презентации, путь к папке на компьютере, ссылку
   на Google Диск или сайт — картинки копятся в «подборке» (state/style/inbox), цвета из CSS/SVG/тем
   презентаций — в пожеланиях, шрифты — в fonts/custom.
2. analyze(): считаем самые частые цвета на картинках, показываем картинки ИИ (если он умеет смотреть)
   и просим подобрать палитру слайдов. Без ИИ — подбираем палитру сами по частым цветам.
3. Палитру проверяем на читаемость (контраст текста и фона) и при необходимости поправляем.
4. Шрифты .ttf/.otf сохраняются в fonts/custom и ставятся на заголовки и/или текст.
"""
from __future__ import annotations

import colorsys
import contextlib
import io
import json
import os
import re
import shutil
import time
import zipfile
from collections import Counter, defaultdict
from html import unescape
from pathlib import Path
from typing import Callable, NamedTuple
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlparse

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import llm
from . import slides as SL
from .config import ROOT

MAX_INBOX = 12  # сколько картинок держим в подборке
MAX_PDF_PAGES = 8
LLM_IMAGES = 6  # сколько картинок показываем ИИ
IMAGE_EXT = {".jpg", ".jpeg", ".jfif", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".psd", ".avif", ".heic", ".heif"}
PDF_EXT = {".pdf", ".ai"}  # .ai из Illustrator обычно сохранён с PDF внутри
FONT_EXT = {".ttf", ".otf", ".woff", ".woff2"}
# архивы и файлы-архивы: ZIP, презентации и документы Office, Keynote, Sketch, Figma (.fig)
ZIP_EXT = {".zip", ".pptx", ".potx", ".docx", ".dotx", ".xlsx", ".key", ".sketch", ".fig", ".odp", ".odt"}
TEXT_EXT = {".svg", ".css", ".scss", ".sass", ".less", ".txt", ".md"}  # из них берём HEX-цвета
MAX_FILE = 50 * 1024 * 1024  # один файл
MAX_TOTAL = 300 * 1024 * 1024  # всего прочитать из папки/архива
MAX_ENTRIES = 3000  # сколько файлов смотреть в папке
MAX_FONTS = 4
MAX_TEXT = 20
MAX_DEPTH = 3  # архив в архиве в папке
MIN_SIDE = 160  # картинки меньше — иконки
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
def _is_image(data: bytes) -> bool:
    try:
        with Image.open(io.BytesIO(data)):
            return True
    except Exception:  # noqa: BLE001
        return False


def kind_of(name: str, mime: str = "", data: bytes = b"") -> str:
    """Что за файл: font / pdf / image / zip (архив, презентация, документ) / text (цвета) / other."""
    ext = Path(name or "").suffix.lower()
    mime = (mime or "").lower()
    if ext in FONT_EXT or "font" in mime:
        return "font"
    if ext in PDF_EXT or mime == "application/pdf":
        return "pdf"
    if ext in TEXT_EXT or mime in ("image/svg+xml", "text/css", "text/plain", "text/markdown"):
        return "text"
    if ext in IMAGE_EXT or mime.startswith("image/"):
        return "image"
    if ext in ZIP_EXT or "zip" in mime or mime.startswith("application/vnd.openxmlformats"):
        return "zip"
    if data[:4] == b"%PDF":
        return "pdf"
    if data[:4] == b"PK\x03\x04":
        return "zip"
    if data and _is_image(data):
        return "image"
    return "other"


def inbox() -> list[Path]:
    d = inbox_dir()
    return sorted(d.glob("*.jpg")) if d.exists() else []


def _prune() -> None:
    """Держим подборку небольшой: старые картинки уходят."""
    files = inbox()
    for old in files[: max(0, len(files) - MAX_INBOX)]:
        old.unlink(missing_ok=True)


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


def _open_image(data: bytes) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        return img
    except Exception as e:  # noqa: BLE001
        raise StyleError(f"не получилось открыть картинку: {e}") from e


def _pdf_pages(data: bytes, limit: int) -> list[Path]:
    try:
        import pymupdf
    except ImportError as e:  # pragma: no cover
        raise StyleError("для PDF нужна библиотека pymupdf: pip install pymupdf") from e
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        raise StyleError(f"не получилось открыть PDF: {e}") from e
    saved: list[Path] = []
    with doc:
        for i, page in enumerate(doc):
            if i >= limit:
                break
            zoom = 1400 / max(page.rect.width, page.rect.height, 1)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            saved.append(_save_image(Image.open(io.BytesIO(pix.tobytes("png"))), f"pdf{i + 1}"))
    if not saved:
        raise StyleError("в PDF нет страниц")
    return saved


# ---------- цвета в тексте: CSS, SVG, заметки брендбука, темы презентаций ----------
HEX_IN_TEXT = re.compile(r"(?<![&\w])#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![0-9a-zA-Z])")
RGB_IN_TEXT = re.compile(r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})")
# темы Office по умолчанию — это не фирменные цвета, их не берём
OFFICE_DEFAULTS = ({"4472C4", "ED7D31"}, {"156082", "E97132"}, {"4F81BD", "C0504D"})
OFFICE_FONTS = {"Calibri", "Calibri Light", "Aptos", "Aptos Display", "Cambria", "Arial", "Times New Roman", "+mn-lt", "+mj-lt"}


def _norm_hex(h: str) -> str:
    h = h.upper()
    return "#" + "".join(c * 2 for c in h[1:]) if len(h) == 4 else h


def _hex_counts(text: str) -> Counter:
    counts: Counter = Counter(_norm_hex(h) for h in HEX_IN_TEXT.findall(text))
    for r, g, b in RGB_IN_TEXT.findall(text):
        if max(int(r), int(g), int(b)) <= 255:
            counts[to_hex((int(r), int(g), int(b)))] += 1
    return counts


def _top(counts: Counter, n: int = 8) -> list[str]:
    return [h for h, _ in counts.most_common(n)]


def _office_theme(xml: bytes) -> tuple[list[str], list[str]]:
    """Цвета и шрифты темы презентации/документа (ppt|word|xl/theme/theme1.xml)."""
    t = xml.decode("utf-8", "ignore")
    m = re.search(r"<a:clrScheme.*?</a:clrScheme>", t, re.S)
    colors = ["#" + v.upper() for v in re.findall(r'srgbClr val="([0-9A-Fa-f]{6})"', m.group(0))] if m else []
    if any(d <= {c[1:] for c in colors} for d in OFFICE_DEFAULTS):
        colors = []
    fonts = [f for f in re.findall(r'<a:(?:majorFont|minorFont)>\s*<a:latin typeface="([^"]+)"', t) if f not in OFFICE_FONTS]
    return colors, fonts


# ---------- разбор файлов, архивов и папок ----------
class Entry(NamedTuple):
    name: str  # путь внутри папки/архива — по нему понимаем тип
    size: int  # 0 — неизвестно
    load: Callable[[], bytes]


class Bundle:
    """Что удалось взять из файла, архива, папки или ссылки."""

    def __init__(self, source: str = "", budget: int = MAX_INBOX):
        self.source = source
        self.budget = budget
        self.reserve = 0  # место, оставленное под картинки, пока разбираем PDF и архивы
        self.saved: list[Path] = []
        self.pages = 0
        self.fonts: list[dict] = []
        self.font_names: list[str] = []
        self.colors: Counter = Counter()
        self.skipped: list[str] = []
        self.extra = 0  # подходящие файлы, на которые не хватило места
        self.read = 0
        self.swatch = False

    def left(self) -> int:
        return max(0, self.budget - len(self.saved) - self.reserve)

    @property
    def images(self) -> int:
        return len(self.saved) - (1 if self.swatch else 0)

    @property
    def top_colors(self) -> list[str]:
        return _top(self.colors)

    def __getitem__(self, key: str):  # совместимость со старым форматом from_url
        return {"saved": self.saved, "images": self.images, "colors": self.top_colors, "site": self.source}[key]


UNKNOWN = ("Не знаю, что делать с этим файлом. Пришлите картинку, PDF, архив ZIP, презентацию PPTX, "
           "шрифт .ttf/.otf или ссылку.")


def ingest(data: bytes, name: str, mime: str = "", b: Bundle | None = None, depth: int = 0) -> Bundle:
    """Разбирает один файл (картинка, PDF, шрифт, архив, CSS/SVG). depth > 0 — файл внутри папки или архива:
    ошибки тогда не прерывают разбор, а попадают в «пропущено»."""
    b = b if b is not None else Bundle(Path(name).name)
    b.read += len(data)
    kind = kind_of(name, mime, data)
    try:
        if kind == "font":
            if len(b.fonts) < MAX_FONTS:
                fname = Path(name).name if Path(name).suffix.lower() in FONT_EXT else Path(name).stem + ".ttf"
                info = save_font(data, fname)
                if all(f["id"] != info["id"] for f in b.fonts):
                    b.fonts.append(info)
        elif kind == "pdf":
            n = min(MAX_PDF_PAGES, b.left())
            if not n:
                b.extra += 1
            else:
                got = _pdf_pages(data, n)
                b.saved += got
                b.pages += len(got)
        elif kind == "image":
            if not b.left():
                b.extra += 1
            else:
                img = _open_image(data)
                if depth and min(img.size) < MIN_SIDE:  # иконки в папках не нужны
                    b.skipped.append(name)
                else:
                    b.saved.append(_save_image(img, "img"))
        elif kind == "zip":
            _ingest_zip(data, name, b, depth)
        elif kind == "text":
            b.colors.update(_hex_counts(data[:2_000_000].decode("utf-8", "ignore")))
        else:
            raise StyleError(UNKNOWN)
    except StyleError:
        if depth == 0:
            raise
        b.skipped.append(name)
    return b


def _ingest_zip(data: bytes, name: str, b: Bundle, depth: int) -> None:
    if depth >= MAX_DEPTH:
        b.skipped.append(name)
        return
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise StyleError(f"не получилось открыть архив {Path(name).name}") from e
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()][:MAX_ENTRIES]
        for i in infos:
            if re.search(r"(^|/)theme/theme1\.xml$", i.filename) and i.file_size < 2_000_000:
                colors, fonts = _office_theme(zf.read(i))
                for c in colors:
                    b.colors[c] += 30
                b.font_names += [f for f in fonts if f not in b.font_names]
        _ingest_entries([Entry(i.filename, i.file_size, lambda i=i: zf.read(i)) for i in infos], b, depth + 1)


def _junk(name: str) -> bool:
    parts = name.replace("\\", "/").split("/")
    return any(p.startswith(".") or p in ("__MACOSX", "node_modules") for p in parts) or \
        parts[-1].lower() in ("thumbs.db", "desktop.ini")


def _spread(items: list, k: int) -> list:
    """Сначала k равномерно разбросанных элементов (чтобы взять примеры со всей папки), потом остальные."""
    if k <= 0 or len(items) <= k:
        return items
    idx = list(dict.fromkeys(round(i * (len(items) - 1) / max(k - 1, 1)) for i in range(k)))
    rest = [x for j, x in enumerate(items) if j not in set(idx)]
    return [items[j] for j in idx] + rest


def _font_rank(e: Entry) -> tuple:
    n = Path(e.name).stem.lower()
    return (0 if re.search(r"regular|bold|medium|book|roman", n) else 1, len(n), n)


def _ingest_entries(entries: list[Entry], b: Bundle, depth: int) -> None:
    groups: dict[str, list[Entry]] = defaultdict(list)
    for e in entries:
        if _junk(e.name):
            continue
        if e.size > MAX_FILE:
            b.skipped.append(e.name)
            continue
        groups[kind_of(e.name)].append(e)
    b.skipped += [e.name for e in groups["other"]]

    def take(e: Entry) -> None:
        if b.read > MAX_TOTAL:
            b.extra += 1
            return
        try:
            data = e.load()
        except Exception:  # noqa: BLE001 — нет доступа, битый архив, пароль и т. п.
            b.skipped.append(e.name)
            return
        ingest(data, e.name, b=b, depth=depth)

    for e in sorted(groups["font"], key=_font_rank)[:MAX_FONTS]:
        take(e)
    for e in sorted(groups["text"], key=lambda e: e.name.lower())[:MAX_TEXT]:
        take(e)
    images = sorted(groups["image"], key=lambda e: e.name.lower())
    heavy = sorted(groups["pdf"] + groups["zip"], key=lambda e: e.name.lower())
    reserve = min(len(images), max(1, b.left() // 2)) if images and heavy else 0
    b.reserve += reserve
    for e in heavy:
        if kind_of(e.name) == "pdf" and not b.left():
            b.extra += 1
            continue
        take(e)
    b.reserve -= reserve
    for e in _spread(images, b.left()):
        if not b.left():
            b.extra += 1
            continue
        take(e)


def _finish(b: Bundle, empty: str = "") -> Bundle:
    colors = b.top_colors
    if colors:
        add_wish(f"Фирменные цвета из {b.source}: {', '.join(colors)}")
    if b.font_names:
        add_wish(f"Шрифты в шаблоне {b.source}: {', '.join(b.font_names[:4])}")
    if not b.saved and colors:
        b.saved.append(_save_image(_swatch(colors), "site-colors"))
        b.swatch = True
    if not b.saved and not b.fonts:
        extra = f" Пропустил: {skipped_summary(b.skipped)}." if b.skipped else ""
        raise StyleError(empty or f"в «{b.source}» не нашлось картинок, PDF, шрифтов или цветов.{extra}")
    _prune()
    return b


def skipped_summary(names: list[str]) -> str:
    exts = Counter(Path(n).suffix.lower() or Path(n).name for n in names)
    return ", ".join(f"{e} ×{c}" if c > 1 else e for e, c in exts.most_common(6))


def add_reference(data: bytes, name: str, mime: str = "") -> list[Path]:
    """Добавляет картинку или PDF (страницы) в подборку. Возвращает сохранённые файлы."""
    if kind_of(name, mime) not in ("image", "pdf"):
        raise StyleError("пришлите картинку (JPG/PNG), PDF брендбука или файл шрифта .ttf/.otf")
    b = ingest(data, name, mime)
    _prune()
    return b.saved


def from_file(data: bytes, name: str, mime: str = "") -> Bundle:
    """Файл, присланный в Telegram: картинка, PDF, ZIP, PPTX/DOCX, CSS/SVG."""
    return _finish(ingest(data, name, mime))


# ---------- папка или файл на компьютере, где запущен бот ----------
PATH_RE = re.compile(r"""^\s*["']?((?:[A-Za-z]:[\\/]|\\\\|~[\\/]|/)[^\n"']*)""")
SKIP_DIRS = {"node_modules", "__pycache__", "$RECYCLE.BIN", "System Volume Information"}


def find_path(text: str) -> str | None:
    """Путь к папке или файлу в начале сообщения: C:\\..., \\\\сервер\\..., ~/..., /home/..."""
    m = PATH_RE.match(text or "")
    if not m or "://" in m.group(1):
        return None
    p = m.group(1).strip()
    if p.startswith("/") and not p.startswith("//") and not Path(p).exists():
        return None  # похоже на команду, а не на путь
    return p


def from_path(raw: str) -> Bundle:
    p = Path(os.path.expandvars(os.path.expanduser(raw.strip().strip("\"'"))))
    if not p.exists():
        raise StyleError(f"не нашёл «{p}» на компьютере, где запущен бот. "
                         "Скопируйте путь в проводнике: правый клик по папке → «Копировать как путь».")
    b = Bundle(p.name or str(p))
    if p.is_file():
        if p.stat().st_size > MAX_FILE:
            raise StyleError(f"файл больше {MAX_FILE // 2**20} МБ")
        ingest(p.read_bytes(), p.name, b=b)
        return _finish(b)
    entries: list[Entry] = []
    for dirpath, dirs, files in os.walk(p):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS)
        for f in sorted(files):
            fp = Path(dirpath) / f
            try:
                size = fp.stat().st_size
            except OSError:
                continue
            entries.append(Entry(fp.relative_to(p).as_posix(), size, fp.read_bytes))
        if len(entries) >= MAX_ENTRIES:
            break
    if not entries:
        raise StyleError(f"папка «{b.source}» пустая")
    _ingest_entries(entries[:MAX_ENTRIES], b, depth=1)
    return _finish(b)


# ---------- примеры по ссылке ----------
LINK_IMAGES = 4  # сколько картинок брать со страницы
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def looks_like_file(url: str) -> bool:
    """Прямая ссылка на картинку, PDF, архив или шрифт (по расширению в адресе)."""
    ext = Path(urlparse(url).path).suffix.lower()
    return ext in IMAGE_EXT | PDF_EXT | ZIP_EXT | FONT_EXT


def _fetch(url: str, limit: int = MAX_FILE) -> tuple[bytes, str, dict]:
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
                raise StyleError(f"файл по ссылке слишком большой (больше {limit // 2**20} МБ)")
        return data, r.headers.get("content-type", "").split(";")[0].strip().lower(), r.headers


def _download(url: str, limit: int = MAX_FILE) -> tuple[bytes, str]:
    data, ctype, _ = _fetch(url, limit)
    return data, ctype


def _filename(headers) -> str:
    cd = headers.get("content-disposition", "") or ""
    if m := re.search(r"filename\*=(?:UTF-8|utf-8)''([^;]+)", cd):
        return unquote(m.group(1).strip().strip('"'))
    if m := re.search(r'filename="?([^";]+)"?', cd):
        name = m.group(1).strip()
        with contextlib.suppress(UnicodeError):
            name = name.encode("latin-1").decode("utf-8")
        return name
    return ""


# --- Google Диск и Google Документы/Презентации ---
DRIVE_CLOSED = ("Google Диск не отдал файл. Откройте доступ: «Настройки доступа» → «Все, у кого есть ссылка» "
                "(читатель) — и пришлите ссылку ещё раз.")
NATIVE_EXPORT = {
    "presentation": ("https://docs.google.com/presentation/d/{id}/export/pdf", "Google Презентация.pdf"),
    "document": ("https://docs.google.com/document/d/{id}/export?format=pdf", "Google Документ.pdf"),
    "spreadsheets": ("https://docs.google.com/spreadsheets/d/{id}/export?format=pdf", "Google Таблица.pdf"),
    "drawings": ("https://docs.google.com/drawings/d/{id}/export/png", "Google Рисунок.png"),
}
DRIVE_ENTRY = re.compile(r'id="entry-([\w-]+)".*?href="([^"]+)".*?flip-entry-title">([^<]*)', re.S)


def drive_link(url: str) -> tuple[str, str] | None:
    """('folder' | 'file' | 'presentation' | 'document' | 'spreadsheets' | 'drawings', id) или None."""
    u = urlparse(url)
    host = u.netloc.lower()
    if host not in ("drive.google.com", "docs.google.com", "drive.usercontent.google.com"):
        return None
    if m := re.match(r"/(?:a/[^/]+/)?(document|presentation|spreadsheets|drawings)/d/([\w-]{10,})", u.path):
        return m.group(1), m.group(2)
    if m := re.search(r"/folders/([\w-]{10,})", u.path):
        return "folder", m.group(1)
    if m := re.search(r"/file/d/([\w-]{10,})", u.path):
        return "file", m.group(1)
    if ids := parse_qs(u.query).get("id"):
        return ("folder" if "folderview" in u.path else "file"), ids[0]
    return None


def _drive_file(fid: str) -> tuple[bytes, str, str]:
    url = "https://drive.usercontent.google.com/download?" + urlencode({"id": fid, "export": "download", "confirm": "t"})
    try:
        data, ctype, headers = _fetch(url)
        if "html" in ctype:  # большой файл: страница «не удалось проверить на вирусы» с формой скачивания
            page = data.decode("utf-8", "ignore")
            form = re.search(r'<form[^>]+id="download-form"[^>]+action="([^"]+)"(.*?)</form>', page, re.S)
            if not form:
                raise StyleError(DRIVE_CLOSED)
            params = dict(re.findall(r'<input[^>]+name="([^"]+)"[^>]+value="([^"]*)"', form.group(2)))
            data, ctype, headers = _fetch(unescape(form.group(1)) + "?" + urlencode(params))
            if "html" in ctype:
                raise StyleError(DRIVE_CLOSED)
    except StyleError as e:
        if "слишком большой" in str(e):
            raise
        raise StyleError(DRIVE_CLOSED) from e
    return data, _filename(headers) or fid, ctype


def _drive_native(kind: str, fid: str) -> tuple[bytes, str, str]:
    url, name = NATIVE_EXPORT[kind]
    try:
        data, ctype, _ = _fetch(url.format(id=fid))
    except StyleError as e:
        raise StyleError(DRIVE_CLOSED) from e
    if "html" in ctype:
        raise StyleError(DRIVE_CLOSED)
    return data, name, ctype


def _drive_folder(fid: str, prefix: str = "", depth: int = 0, out: list[Entry] | None = None) -> tuple[str, list[Entry]]:
    out = [] if out is None else out
    try:
        data, _, _ = _fetch(f"https://drive.google.com/embeddedfolderview?id={fid}", limit=5 * 2**20)
    except StyleError as e:
        raise StyleError(DRIVE_CLOSED) from e
    page = data.decode("utf-8", "ignore")
    if "flip-entries" not in page and "flip-list" not in page:
        raise StyleError(DRIVE_CLOSED)
    m = re.search(r"<title>(.*?)</title>", page, re.S)
    title = unescape(m.group(1)).strip() if m else ""
    for eid, href, name in DRIVE_ENTRY.findall(page):
        if len(out) >= MAX_ENTRIES:
            break
        name, href = unescape(name).strip() or eid, unescape(href)
        link = drive_link(href)
        if link and link[0] == "folder":
            if depth < 2:
                with contextlib.suppress(StyleError):
                    _drive_folder(link[1], f"{prefix}{name}/", depth + 1, out)
        elif link and link[0] in NATIVE_EXPORT:
            ext = Path(NATIVE_EXPORT[link[0]][1]).suffix
            out.append(Entry(f"{prefix}{name}{ext}", 0, lambda k=link: _drive_native(*k)[0]))
        else:
            out.append(Entry(f"{prefix}{name}", 0, lambda i=eid: _drive_file(i)[0]))
    return title, out


def _drive_into(url: str, b: Bundle, depth: int = 0) -> None:
    kind, fid = drive_link(url)  # type: ignore[misc]
    if kind == "folder":
        title, entries = _drive_folder(fid)
        b.source = b.source or title or "папки Google Диска"
        if not entries:
            raise StyleError("папка на Google Диске пустая (или в ней только недоступные файлы)")
        _ingest_entries(entries, b, depth + 1)
        return
    data, name, ctype = _drive_native(kind, fid) if kind in NATIVE_EXPORT else _drive_file(fid)
    b.source = b.source or name
    ingest(data, name, ctype, b, depth)


def from_drive(url: str) -> Bundle:
    b = Bundle()
    _drive_into(url, b)
    return _finish(b)


# --- обычные сайты ---
ASSET_WORDS = re.compile(r"brand|бренд|guide|logo|лого|press|media.?kit|identity|айдентик|стиль|style", re.I)


def _page_images(page: str, base: str) -> list[str]:
    found: list[str] = []
    for pat in (r'<meta[^>]+(?:property|name)=["\'](?:og:image(?::secure_url)?|twitter:image)["\'][^>]*content=["\']([^"\']+)',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\'](?:og:image|twitter:image)["\']',
                r'<link[^>]+rel=["\']image_src["\'][^>]*href=["\']([^"\']+)',
                r'<img[^>]+(?:data-src|src)=["\']([^"\']+)',
                r'<(?:img|source)[^>]+srcset=["\']\s*([^"\'\s,]+)',
                r'background(?:-image)?\s*:\s*url\(\s*["\']?([^"\')]+)'):
        for m in re.finditer(pat, page, re.I):
            u = urljoin(base, unescape(m.group(1).strip()))
            if u.startswith("http") and not urlparse(u).path.lower().endswith(".svg") and u not in found:
                found.append(u)
    return found


def _asset_links(page: str, base: str) -> list[str]:
    """Ссылки на брендбук/логотипы со страницы: PDF, ZIP, Google Диск."""
    out: list[str] = []
    for m in re.finditer(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', page, re.I | re.S):
        href = urljoin(base, unescape(m.group(1).strip()))
        text = re.sub(r"<[^>]+>", " ", m.group(2))
        ext = Path(urlparse(href).path).suffix.lower()
        if href.startswith("http") and (ext in PDF_EXT | ZIP_EXT or drive_link(href)) \
                and ASSET_WORDS.search(href + " " + text) and href not in out:
            out.append(href)
    return out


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
        counts[_norm_hex(m.group(1))] += 50
    counts.update(_hex_counts(css))
    return _top(counts)


def _swatch(colors: list[str]) -> Image.Image:
    img = Image.new("RGB", (800, 800), colors[0])
    d = ImageDraw.Draw(img)
    w = 800 // max(len(colors), 1)
    for i, c in enumerate(colors):
        d.rectangle([i * w, 500, (i + 1) * w, 800], fill=c)
    return img


def from_url(url: str) -> Bundle:
    """Примеры по ссылке: Google Диск (файл, папка, презентация), картинка, PDF, архив, шрифт
    или страница сайта (её картинки, цвета из CSS и ссылки на брендбук)."""
    if urlparse(url).scheme not in ("http", "https"):
        raise StyleError("нужна ссылка, начинающаяся с http:// или https://")
    if drive_link(url):
        return from_drive(url)
    site = urlparse(url).netloc.lower().removeprefix("www.")
    data, ctype, headers = _fetch(url)
    name = _filename(headers) or Path(urlparse(url).path).name or "file"
    b = Bundle(site)
    if "html" not in ctype and not (not ctype and data.lstrip()[:1] == b"<"):
        if kind_of(name, ctype, data) == "other":
            raise StyleError(f"по ссылке не страница и не картинка ({ctype})")
        ingest(data, name, ctype, b)
        return _finish(b)
    page = data.decode("utf-8", "ignore")
    for img_url in _page_images(page, url)[:15]:
        if b.images >= LINK_IMAGES:
            break
        try:
            raw, itype = _download(img_url, limit=10 * 1024 * 1024)
            if itype and not itype.startswith("image/"):
                continue
            img = _open_image(raw)
            if min(img.size) < 200:  # иконки и пиксели не нужны
                continue
            b.saved.append(_save_image(img, "web"))
        except (StyleError, OSError, Image.DecompressionBombError):
            continue
    for i, c in enumerate(_page_colors(page, url)):
        b.colors[c] = 100 - i
    for link in _asset_links(page, url)[:2]:  # брендбук или логотипы, выложенные на странице
        with contextlib.suppress(StyleError):
            if drive_link(link):
                _drive_into(link, b, depth=1)
            else:
                raw, itype, hdrs = _fetch(link)
                ingest(raw, _filename(hdrs) or Path(urlparse(link).path).name, itype, b, depth=1)
    return _finish(b, empty="на странице не нашлось ни картинок, ни цветов (возможно, сайт закрыт для ботов). "
                            "Пришлите скриншот страницы.")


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
Подбери оформление слайдов карусели 1080×1350 в этом стиле — не только цвета, но и макет: композицию,
шрифты, украшения, чтобы карусель была похожа на примеры по характеру. Устройство слайда: фон (цвет или
градиент из двух цветов), крупный заголовок, основной текст, второстепенный текст, номер слайда, индикатор
листания и акцентный цвет. Текст должен легко читаться на фоне. Если в брендбуке указаны фирменные цвета
(HEX) — используй именно их.

Верни JSON:
{{
  "background": "#RRGGBB",
  "background_2": "#RRGGBB или null",
  "text": "#RRGGBB",
  "muted": "#RRGGBB",
  "accent": "#RRGGBB",
  "layout": "left — текст слева | center — по центру | bottom — текст прижат вниз, журнальный стиль",
  "title_case": "normal | upper — заголовки ЗАГЛАВНЫМИ",
  "title_scale": число от 0.8 до 1.25 — крупность заголовков,
  "marker": "bar — короткая полоска | line — тонкая линия во всю ширину | dot — точка | none",
  "number": "big — крупная цифра | outline — контурная цифра | circle — цифра в круге | label — маленькая плашка | none",
  "shapes": "none | circles — большие полупрозрачные круги | corner — уголки-скобки | frame — тонкая рамка | diagonal — диагональный клин | stripe — полоса слева | sun — большой яркий круг, наполовину за краем",
  "pattern": "none | dots — точки | grid — сетка | lines — диагональные линии | chart — линия графика с точками внизу обложки",
  "gradient": "vertical | diagonal | radial (важно, только если есть background_2)",
  "card": true или false — текст слайда на полупрозрачной плашке,
  "footer": "dots — точки | bar — полоса прогресса | counter — счётчик 01 / 08 | none",
  "highlight": "none | words — ключевые слова на цветной плашке | title — заголовки на плашке | mixed — и то и другое вперемешку | color — ключевые слова просто акцентным цветом",
  "header": "none | brand — шапка: имя аккаунта/логотип слева, счётчик 01 / 08 справа, под ними линия прогресса",
  "art": true или false — на обложке 3D-иконка по теме, значок с главной цифрой и плашка-тег над заголовком (инфографика, новостной стиль),
  "blocks": true или false — слайды-инфографика: карточки с иконками, крупные цифры, расчёты, цитата (вместо сплошного текста),
  "alt_bg": true или false — светлые и тёмные слайды вперемешку,
  "vary": true или false — слайды чередуют расположение текста (сверху / снизу / по центру), чтобы карусель не была однообразной,
  "font_style": "geometric (Montserrat) | grotesk (Inter) | modern (Manrope) | serif (с засечками) | narrow (узкий Oswald) | rounded (скруглённый) | wide (широкий Unbounded) | mono (моноширинный) | handwritten (рукописный)",
  "fonts_seen": ["названия шрифтов, если они видны или указаны в брендбуке"],
  "background_photo": номер картинки (с 1), которая хорошо подойдёт фоном слайдов под затемнением, или null,
  "summary": "1–2 предложения по-русски: какой это стиль и почему такие цвета и макет"
}}
Для полей с вариантами верни ровно одно значение (например "center"), без пояснений."""

FONT_ALIASES = {"геометрический": "geometric", "гротеск": "grotesk", "антиква": "serif", "узкий": "narrow",
                "скруглённый": "rounded", "моноширинный": "mono", "рукописный": "handwritten", "широкий": "wide"}

# готовые шаблоны макета (без цветов): название, параметры поверх значений по умолчанию
TEMPLATES: dict[str, tuple[str, dict]] = {
    "classic": ("Классика", {"font_style": "grotesk"}),
    "minimal": ("Минимализм", {"layout": "center", "marker": "none", "number": "label", "footer": "counter",
                               "highlight": "words", "font_style": "modern"}),
    "editorial": ("Журнал", {"layout": "bottom", "marker": "line", "number": "outline", "shapes": "frame",
                             "footer": "bar", "gradient": "diagonal", "font_style": "serif"}),
    "tech": ("Техно", {"title_case": "upper", "number": "label", "pattern": "grid", "shapes": "corner",
                       "footer": "counter", "font_style": "mono"}),
    "bold": ("Яркий", {"title_case": "upper", "title_scale": 1.1, "shapes": "diagonal", "pattern": "dots",
                       "footer": "bar", "highlight": "mixed", "vary": True, "font_style": "wide"}),
    "soft": ("Мягкий", {"layout": "center", "number": "circle", "shapes": "circles", "card": True,
                        "gradient": "radial", "marker": "dot", "font_style": "rounded"}),
    "notes": ("Заметки", {"number": "label", "pattern": "lines", "card": True, "title_scale": 1.2, "marker": "none",
                          "shapes": "stripe", "highlight": "words", "font_style": "handwritten"}),
    "magazine": ("Обложка", {"title_case": "upper", "number": "circle", "marker": "line", "footer": "counter",
                             "highlight": "mixed", "vary": True, "title_scale": 1.1, "font_style": "geometric"}),
    "news": ("Новости", {"header": "brand", "art": True, "shapes": "sun", "pattern": "chart", "highlight": "color",
                         "number": "label", "marker": "none", "footer": "none", "blocks": True, "alt_bg": True,
                         "font_style": "modern"}),
}
LAYOUT_RU = {
    "layout": {"left": "текст слева", "center": "по центру", "bottom": "текст внизу"},
    "title_case": {"upper": "ЗАГОЛОВКИ ЗАГЛАВНЫМИ"},
    "marker": {"bar": "полоска", "line": "линия", "dot": "точка"},
    "number": {"big": "крупные номера", "outline": "контурные номера", "circle": "номера в круге",
               "label": "номера-плашки", "none": "без номеров"},
    "shapes": {"circles": "круги", "corner": "уголки", "frame": "рамка", "diagonal": "диагональ", "stripe": "полоса слева",
               "sun": "большой круг у края"},
    "pattern": {"dots": "узор из точек", "grid": "сетка", "lines": "линии", "chart": "график внизу обложки"},
    "footer": {"dots": "точки листания", "bar": "полоса прогресса", "counter": "счётчик 01 / 08"},
    "highlight": {"words": "слова на плашках", "title": "заголовки на плашках", "mixed": "плашки под словами и заголовками",
                  "color": "ключевые слова цветом"},
    "header": {"brand": "шапка с именем и счётчиком"},
}


def fix_layout(data: dict) -> dict:
    """Параметры макета из ответа ИИ: только те, что он вернул, с проверкой значений."""
    full = SL.layout_of(data)
    out = {k: full[k] for k in SL.LAYOUT_DEFAULTS if k in data and data[k] is not None}
    fs = str(data.get("font_style") or "").strip().lower().split()[0] if str(data.get("font_style") or "").strip() else ""
    fs = FONT_ALIASES.get(fs, fs)
    if fs in SL.FONT_PRESETS:
        out["font_style"] = fs
    return out


def template_layout(key: str) -> dict:
    return {**SL.LAYOUT_DEFAULTS, **TEMPLATES[key][1]}


def custom_fonts(design: dict) -> bool:
    return "fonts/custom/" in str(design.get("font_title", "")) + str(design.get("font_body", ""))


def layout_design(layout: dict, design: dict, force_fonts: bool = False) -> dict:
    """design + макет + шрифтовая пара (свои шрифты из брендбука не заменяем, если не force_fonts)."""
    out = {**design, **{k: v for k, v in layout.items() if k != "font_style"}}
    fs = layout.get("font_style")
    if fs in SL.FONT_PRESETS and (force_fonts or not custom_fonts(design)):
        out["font_title"], out["font_body"], out["font_medium"] = SL.FONT_PRESETS[fs]
    return out


def font_style_of(design: dict) -> str | None:
    for k, (title, _, _) in SL.FONT_PRESETS.items():
        if design.get("font_title") == title:
            return k
    return None


def describe_layout(layout: dict) -> str:
    """Коротко по-русски: «по центру · номера в круге · круги · шрифт Comfortaa…»."""
    lay = SL.layout_of(layout)
    parts = [LAYOUT_RU["layout"][lay["layout"]]]
    for k in ("title_case", "header", "number", "marker", "shapes", "pattern", "footer", "highlight"):
        if lay[k] in LAYOUT_RU[k]:
            parts.append(LAYOUT_RU[k][lay[k]])
    if lay["art"]:
        parts.append("3D-иконки и значки на обложке")
    if lay["blocks"]:
        parts.append("слайды-инфографика")
    if lay["alt_bg"]:
        parts.append("светлые и тёмные слайды вперемешку")
    if lay["card"]:
        parts.append("плашка под текстом")
    if lay["vary"]:
        parts.append("текст то сверху, то снизу, то по центру")
    if lay["title_scale"] != 1.0:
        parts.append("заголовки " + ("крупнее" if lay["title_scale"] > 1 else "мельче"))
    fs = layout.get("font_style")
    if fs in SL.FONT_NAMES:
        parts.append("шрифт " + SL.FONT_NAMES[fs])
    return " · ".join(parts)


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
            avoid_line=("Это уже предлагали, дай заметно другой вариант в том же стиле (другой макет и/или цвета): "
                        + json.dumps({k: avoid.get(k) for k in ("background", "accent", "layout", "number", "shapes",
                                                                 "pattern", "font_style") if avoid.get(k) is not None},
                                     ensure_ascii=False) + "\n")
            if avoid else "",
        )
        parts: list[tuple[str, object]] = [("text", prompt_text)] + [("image", _jpeg(p)) for p in use]
        data = llm.complete_json(cfg, SYSTEM, parts)
        proposal["design"] = fix_design(data)
        proposal["summary"] = str(data.get("summary") or "").strip()[:400]
        proposal["fonts_seen"] = [str(f)[:60] for f in (data.get("fonts_seen") or []) if str(f).strip()][:5]
        proposal["layout"] = fix_layout(data)
        proposal["font_style"] = proposal["layout"].get("font_style", "")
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
