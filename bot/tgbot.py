"""Telegram-бот: пульт управления автопостером и посты по ссылкам на статьи.

На своём сервере бот работает постоянно: python -m bot.server (см. README → «Сервер»).
Функция run() ниже — разовый сеанс: забрать сообщения, ответить и выйти после нескольких минут тишины.

    python -m bot.tgbot            # разовый сеанс (TELEGRAM_BOT_TOKEN в окружении или .env)
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import secrets as pyrand
import shutil
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString as Q

from . import article as A
from . import design_edit as DE
from . import history, pipeline, secrets_store, tokens
from . import schedule as S
from . import slides as SL
from . import style as ST
from .config import ROOT, env, load_config, load_dotenv
from .hosting import git_commit_push
from .llm import shorten
from .notify import result_text
from .slides import Renderer
from .telegram import Telegram, TGError, esc, kb, scrub

CONFIG = ROOT / "config.yaml"
DRAFTS = ROOT / "state" / "drafts"
DRAFT_DAYS = 7

DAYS_RU = [("mon", "Пн"), ("tue", "Вт"), ("wed", "Ср"), ("thu", "Чт"), ("fri", "Пт"), ("sat", "Сб"), ("sun", "Вс")]
TIMEZONES = [
    "Asia/Qyzylorda", "Asia/Almaty", "Asia/Aqtobe", "Asia/Tashkent", "Asia/Bishkek",
    "Asia/Yekaterinburg", "Asia/Omsk", "Asia/Novosibirsk", "Europe/Moscow", "Europe/Minsk",
    "Europe/Kyiv", "Europe/Istanbul", "Asia/Dubai", "Europe/Berlin", "Europe/London", "UTC",
]
THREADS_MODES = [("text", "только текст"), ("carousel", "текст + карусель"), ("cover", "текст + обложка")]
PROVIDERS = [("gemini", "Gemini"), ("anthropic", "Claude"), ("openai", "OpenAI-совм.")]
DEFAULT_MODELS = {"gemini": "gemini-3.5-flash", "anthropic": "claude-sonnet-5-5"}
HL_NAMES = {"none": "нет", "words": "слова", "title": "заголовки", "mixed": "вперемешку", "color": "цвет слов"}
THEMES = [
    ("Неон", ("#0B0B16", "#1C1236", "#F5F5FA", "#A6A3BF", "#B6FF3B")),
    ("Киберпанк", ("#0D0221", "#261447", "#FDFDFD", "#B8A9D9", "#FF2A6D")),
    ("Ретро", ("#1B1B1B", "#2B2118", "#F4E9D8", "#B9A88F", "#FFB000")),
    ("Лёд", ("#06141B", "#11212D", "#ECF4F8", "#9BB4C0", "#4FC3F7")),
    ("Светлая", ("#FFFFFF", "#EEF1F6", "#111827", "#6B7280", "#6D28D9")),
    ("Синий+жёлтый", ("#0E1F4D", "#11245A", "#FFFFFF", "#8FA3D6", "#F3B136")),
]
COLOR_KEYS = ["background", "background_2", "text", "muted", "accent"]
SECRETS = [
    ("GEMINI_API_KEY", "Ключ Gemini"),
    ("IG_ACCESS_TOKEN", "Токен Instagram"),
    ("THREADS_ACCESS_TOKEN", "Токен Threads"),
    ("ANTHROPIC_API_KEY", "Ключ Claude"),
    ("OPENAI_API_KEY", "Ключ OpenAI-совм."),
    ("GH_PAT", "Токен GitHub (картинки)"),
]
SAMPLE = {
    "cover": ("Как рождается игра: от идеи **до релиза**", "Этапы, через которые проходит почти каждый проект",
              "Гайд · 2027", "🎮", "6 этапов"),
    "slide": ("Вертикальный срез", "Короткий кусок игры, доведённый почти до **финального качества**.\n• видно, как будет ощущаться игра\n• по нему дают зелёный свет"),
    "more": [
        ("Плейтесты", "Дайте поиграть людям со стороны и **молча смотрите**: где они застревают, там и правьте.", "🧪"),
        ("Релиз", "Страница в Steam заранее, трейлер и **список желаемого** — за полгода до выхода.", "🚀"),
    ],
}

# пример слайдов-инфографики (макет blocks)
SAMPLE_BLOCKS = [
    {"kind": "list", "title": "С чего **начать игру**", "text": "", "banner": "Сначала прототип, потом красота",
     "items": [{"icon": "💡", "title": "Идея в одну фразу", "text": "что делает игрок и почему ему интересно"},
               {"icon": "🧪", "title": "Прототип за выходные", "text": "серые кубики, но уже играбельно"},
               {"icon": "🎮", "title": "Первый плейтест", "text": "дайте поиграть другу и молча смотрите"}]},
    {"kind": "big", "title": "Срок **маленькой игры**", "text": "", "label": "Первая игра соло", "value": "3 мес",
     "items": [{"icon": "ok", "title": "Можно", "value": "1–3"}, {"icon": "warn", "title": "Риск", "value": "12+"}],
     "note": "Чем меньше проект, тем выше шанс его закончить."},
    {"kind": "numbers", "title": "Steam: **две цифры**", "text": "", "note": "Вишлисты до релиза решают почти всё.",
     "items": [{"title": "Комиссия Steam", "value": "30%", "text": "с продаж, при больших оборотах меньше"},
               {"title": "Вишлисты", "value": "7k", "text": "ориентир для заметного старта инди-игры"}]},
]

# Поля, которые меняются ответом на сообщение: ключ → (путь в config.yaml, название, тип, подсказка)
FIELDS: dict[str, tuple[tuple[str, ...], str, str, str]] = {
    "niche": (("blog", "niche"), "О чём блог", "text", "Опишите тему блога 1–2 предложениями."),
    "audience": (("blog", "audience"), "Аудитория", "text", "Для кого вы пишете."),
    "tone": (("blog", "tone"), "Тон и стиль", "text", "Как должны звучать посты."),
    "language": (("blog", "language"), "Язык постов", "line", "Например: русский, казахский, English."),
    "avoid": (("blog", "avoid"), "Чего избегать", "text", "Запреты для ИИ."),
    "rubrics": (("blog", "rubrics"), "Рубрики", "lines", "Каждая рубрика — с новой строки. Они чередуются по кругу."),
    "queue": (("blog", "topic_queue"), "Очередь тем", "lines_empty",
              "Каждая тема — с новой строки (бот берёт по одной на пост). «-» — очистить."),
    "queue_add": (("blog", "topic_queue"), "Добавить тему в очередь", "append", "Напишите тему, например свежую новость."),
    "handle": (("carousel", "handle"), "Подпись на слайдах", "line", "Например: @gamedonatp"),
    "slides": (("carousel", "content_slides"), "Слайдов с содержанием", "int:2:8", "Число от 2 до 8 (плюс обложка и финальный)."),
    "hashtags": (("carousel", "hashtags"), "Хэштегов в подписи", "int:0:30", "Число от 0 до 30."),
    "cta_title": (("carousel", "cta_slide", "title"), "Заголовок финального слайда", "line", ""),
    "cta_text": (("carousel", "cta_slide", "text"), "Текст финального слайда", "text", "Можно в несколько строк."),
    "times": (("schedule", "times"), "Время публикаций", "times", "Одно или несколько, через пробел: 09:00 18:30"),
    "window": (("schedule", "window_hours"), "Допуск опоздания, часов", "int:1:12",
               "Если запуск задержался, пост всё равно выйдет, но не позже чем через N часов."),
    "tz": (("timezone",), "Часовой пояс", "tz", "Например: " + ", ".join(TIMEZONES[:6])),
    "model": (("ai", "model"), "Модель ИИ", "line", "Например: gemini-3.5-flash"),
    "fallback": (("ai", "fallback_models"), "Запасные модели", "lines_empty", "Каждая с новой строки. «-» — без запасных."),
    "base_url": (("ai", "base_url"), "Адрес API", "line", "Только для OpenAI-совместимых: https://…/v1"),
    **{
        f"c_{k}": (("design", k), name, "color", "Цвет в формате #RRGGBB, например #B6FF3B")
        for k, name in zip(COLOR_KEYS, ["Фон (верх)", "Фон (низ, градиент)", "Основной текст", "Второстепенный текст", "Акцент"])
    },
}

COMMANDS = [
    ("menu", "Меню и настройки"), ("post", "Новый пост (можно с темой)"),
    ("style", "Оформление по примерам: файлы, папка, Google Диск, сайт"),
    ("history", "Последние публикации"), ("check", "Проверить токены"),
    ("pause", "Пауза автопостинга"), ("resume", "Включить автопостинг"), ("help", "Подсказка"),
]

MARK_FIELD = re.compile(r"\(поле: ([a-z_]+)\)\s*$")
MARK_KEY = re.compile(r"\(ключ: ([A-Z_]+)\)\s*$")
MARK_DRAFT = re.compile(r"\(черновик: ([0-9a-f]+), (подпись|threads)\)\s*$")
MARK_NEW = re.compile(r"\(новый пост\)\s*$")
MARK_STYLE = re.compile(r"\(стиль по ссылке\)\s*$")
MARK_DESIGN = re.compile(r"\(оформление словами\)\s*$")
DRAFT_BTN = re.compile(r"^r:([0-9a-f]+)$")
DESIGN_EXAMPLES = ("«сделай акцент красным», «фон темнее», «убери круги», «заголовки крупнее и заглавными», "
                   "«светлые слайды голубоватые», «шрифт с засечками», «формат как Новости», «5 слайдов»")

HELP = (
    "<b>Как пользоваться</b>\n\n"
    "• Пришлите <b>ссылку на статью</b> — сделаю пост-новость: карусель + текст для Threads. "
    "После ссылки можно дописать пожелание, например: <i>«коротко, упор на цифры»</i>.\n"
    "• Пришлите <b>текст статьи</b> (если сайт закрыт) — тоже сделаю пост.\n"
    "• /post <i>тема</i> — пост на свою тему, /post без темы — ИИ выберет сам.\n"
    "• Перед публикацией всегда приходит превью с кнопками.\n"
    "• Пришлите <b>фото, скриншоты или PDF брендбука</b> — подберу оформление карусели в этом стиле. "
    "Файл шрифта <b>.ttf/.otf</b> — поставлю его на слайды.\n"
    "• Напишите словами, что поменять в оформлении: <i>«сделай акцент красным», «убери круги», "
    "«заголовки крупнее», «формат как Новости»</i>. Ответом на черновик — сразу перерисую его.\n\n"
    "/menu — настройки и статус, /history — последние посты, /check — проверить токены, "
    "/pause и /resume — пауза автопостинга по графику.\n\n"
    "{uptime}"
)


def on_github() -> bool:
    return env("GITHUB_ACTIONS") == "true"


def help_text() -> str:
    uptime = ("⏱ Бот живёт на GitHub и проверяет сообщения раз в 5–15 минут. "
              "Когда он «проснулся» и ответил, дальше отвечает сразу, пока вы с ним общаетесь."
              if on_github() else "⏱ Бот работает на сервере круглосуточно и отвечает сразу.")
    return HELP.replace("{uptime}", uptime)


def keys_place() -> str:
    return "в секретах GitHub" if on_github() else "на сервере в файле .env"


# ================= config.yaml =================
def _yaml() -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def load_rt():
    return _yaml().load(CONFIG.read_text(encoding="utf-8"))


def get_path(c, path: tuple[str, ...]):
    cur = c
    for p in path:
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def del_path(c, path: tuple[str, ...]) -> None:
    cur = get_path(c, path[:-1]) if len(path) > 1 else c
    key = path[-1]
    if not (isinstance(cur, dict) and key in cur):
        return
    keys = list(cur.keys())
    ca = getattr(cur, "ca", None)
    # у последнего ключа «висят» пустые строки и заголовок следующего раздела — переносим их на предыдущий
    if ca is not None and keys[-1] == key and len(keys) > 1 and key in ca.items:
        tail = ca.items[key][2] if len(ca.items[key]) > 2 else None
        prev = ca.items.get(keys[-2])
        if tail is not None:
            rest = tail.value
            if rest.lstrip(" ").startswith("#"):  # свой комментарий в строке удаляемого ключа не нужен
                rest = "\n" + rest.partition("\n")[2]
            if prev is not None and len(prev) > 2 and prev[2] is not None:
                prev[2].value = prev[2].value.rstrip("\n") + rest
            else:
                tail.value = rest
                if prev is None:
                    ca.items[keys[-2]] = [None, None, tail, None]
                else:
                    prev[2] = tail
    del cur[key]


def set_path(c, path: tuple[str, ...], value) -> None:
    cur = c
    for p in path[:-1]:
        if cur.get(p) is None:
            cur[p] = {}
        cur = cur[p]
    key = path[-1]
    if isinstance(value, list) and isinstance(cur.get(key), CommentedSeq):
        cur[key].clear()
        cur[key].extend(value)
    elif key not in cur and isinstance(cur, CommentedMap) and len(cur) > 0:
        # новый ключ — перед последним, чтобы не оказаться под заголовком следующего раздела
        cur.insert(len(cur) - 1, key, value)
    else:
        cur[key] = value


def parse_value(kind: str, raw: str, current=None):
    """Проверяет и преобразует ответ пользователя. Бросает ValueError с понятным текстом."""
    text = (raw or "").strip()
    if kind == "text":
        if not text:
            raise ValueError("пустой текст")
        return Q(text)
    if kind == "line":
        return Q(" ".join(text.split()))
    if kind in ("lines", "lines_empty"):
        if kind == "lines_empty" and text in ("-", "—"):
            return []
        items = [Q(x.strip().lstrip("•-– ").strip()) for x in text.splitlines() if x.strip().lstrip("•-– ").strip()]
        if not items:
            raise ValueError("нужна хотя бы одна строка")
        return items
    if kind == "append":
        if not text:
            raise ValueError("пустая тема")
        return [Q(x) for x in (current or [])] + [Q(" ".join(text.split()))]
    if kind.startswith("int:"):
        lo, hi = map(int, kind.split(":")[1:])
        if not re.fullmatch(r"\d+", text) or not lo <= int(text) <= hi:
            raise ValueError(f"нужно целое число от {lo} до {hi}")
        return int(text)
    if kind == "times":
        found = re.findall(r"\b(\d{1,2})[:.](\d{2})\b", text)
        if not found:
            raise ValueError("не нашёл время, пример: 09:00 18:30")
        out = set()
        for h, m in found:
            if not (0 <= int(h) < 24 and 0 <= int(m) < 60):
                raise ValueError(f"неверное время {h}:{m}")
            out.add(f"{int(h):02d}:{int(m):02d}")
        return [Q(t) for t in sorted(out)]
    if kind == "tz":
        tz = next((t for t in TIMEZONES if t.lower() == text.lower()), text)
        try:
            ZoneInfo(tz)
        except Exception:
            raise ValueError("неизвестный часовой пояс, пример: Asia/Almaty") from None
        return Q(tz)
    if kind == "color":
        if not re.fullmatch(r"#?[0-9a-fA-F]{6}", text):
            raise ValueError("нужен цвет вида #B6FF3B")
        return Q("#" + text.lstrip("#").upper())
    raise ValueError(f"неизвестный тип поля {kind}")


# ================= черновики =================
def draft_path(did: str) -> Path:
    return DRAFTS / f"{did}.json"


def load_draft(did: str) -> dict | None:
    p = draft_path(did)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def save_draft(did: str, draft: dict) -> None:
    DRAFTS.mkdir(parents=True, exist_ok=True)
    draft_path(did).write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")


QUEUE_PAGE = 8


def topic_key(topic: str) -> str:
    """Короткий отпечаток темы для кнопки (в callback_data не больше 64 байт)."""
    import hashlib
    return hashlib.md5(topic.encode("utf-8")).hexdigest()[:8]


def latest_draft() -> str | None:
    """id самого свежего черновика."""
    files = sorted(draft_path("x").parent.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0].stem if files else None


def cleanup_drafts() -> list[Path]:
    removed = []
    if not DRAFTS.exists():
        return removed
    border = time.time() - DRAFT_DAYS * 86400
    for p in DRAFTS.glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            d = {}
        if d.get("created", 0) < border:
            folder = ROOT / d.get("folder", "-")
            if d.get("folder") and folder.is_dir():
                shutil.rmtree(folder)
                removed.append(folder)
            p.unlink()
            removed.append(p)
    return removed


# ================= бот =================
class Bot:
    def __init__(self, tg: Telegram):
        self.tg = tg
        self.owner = env("TG_OWNER_ID")
        self.in_actions = env("GITHUB_ACTIONS") == "true"
        self.undo: dict = {}  # чат → оформление до последней правки словами

    # ---------- служебное ----------
    def persist(self, paths: list[Path], message: str) -> None:
        if self.in_actions:
            git_commit_push(paths, message)

    def secrets(self):
        """Ключи: файл .env на сервере или секреты GitHub в Actions."""
        return secrets_store.store()

    def cfg(self) -> dict:
        return load_config()

    def now(self) -> datetime:
        return datetime.now(ZoneInfo(self.cfg().get("timezone", "UTC")))

    def save_cfg(self, c, message: str) -> None:
        buf = io.StringIO()
        _yaml().dump(c, buf)
        CONFIG.write_text(buf.getvalue(), encoding="utf-8")
        self.persist([CONFIG], message)

    # ---------- вход ----------
    def handle(self, upd: dict) -> None:
        if "callback_query" in upd:
            cq = upd["callback_query"]
            chat = cq.get("message", {}).get("chat", {}).get("id")
            if not self.allowed(cq["from"]["id"], chat, cq.get("data", "")):
                self.tg.answer(cq["id"], "Это личный бот")
                return
            self.on_callback(cq, chat)
            return
        msg = upd.get("message")
        if not msg:
            return
        chat = msg["chat"]["id"]
        text = (msg.get("text") or msg.get("caption") or "").strip()
        if not self.allowed(msg["from"]["id"], chat, text, msg):
            return
        self.on_message(msg, chat, text)

    def allowed(self, user_id: int, chat_id, text: str, msg: dict | None = None) -> bool:
        if self.owner:
            return str(user_id) == str(self.owner)
        # Владельца ещё нет: первый, кто напишет /start в личку, становится владельцем
        if msg is None or msg["chat"].get("type") != "private" or not text.startswith("/start"):
            if msg is not None:
                self.tg.send(chat_id, "Бот ещё не настроен. Владелец должен написать /start.")
            return False
        try:
            self.secrets().set_secret("TG_OWNER_ID", str(user_id))
        except Exception as e:  # noqa: BLE001
            self.tg.send(
                chat_id,
                f"Не смог запомнить вас как владельца: {esc(e)}\n\n"
                f"Добавьте <code>TG_OWNER_ID={user_id}</code> вручную в файл .env на сервере.",
            )
            return False
        self.owner = str(user_id)
        os.environ["TG_OWNER_ID"] = self.owner
        self.tg.send(chat_id, "✅ Готово: теперь бот слушается только вас.")
        return True

    # ---------- сообщения ----------
    def on_message(self, msg: dict, chat, text: str) -> None:
        if msg.get("photo") or msg.get("document"):
            return self.on_file(msg, chat)
        reply = msg.get("reply_to_message") or {}
        rtext = reply.get("text") or ""
        if reply and reply.get("from", {}).get("is_bot"):
            if m := MARK_KEY.search(rtext):
                return self.set_key(chat, m.group(1), text, msg["message_id"], reply["message_id"])
            if m := MARK_FIELD.search(rtext):
                return self.set_field(chat, m.group(1), text)
            if m := MARK_DRAFT.search(rtext):
                return self.edit_draft_text(chat, m.group(1), m.group(2), text)
            if MARK_NEW.search(rtext):
                return self.new_post_from_text(chat, text)
            if MARK_STYLE.search(rtext):
                return self.style_from_link(chat, text)
            if MARK_DESIGN.search(rtext):
                self.design_by_text(chat, text, force=True)
                return
            # ответ на черновик просьбой про оформление — меняем и перерисовываем этот черновик
            did = next((m.group(1) for row in (reply.get("reply_markup") or {}).get("inline_keyboard", [])
                        for b in row if (m := DRAFT_BTN.match(b.get("callback_data", "")))), None)
            if did and text and DE.looks_like_design(text) and self.design_by_text(chat, text, did=did):
                return

        if not text:
            self.tg.send(chat, "Пришлите ссылку на статью или текст. /help — подсказка.")
            return
        if text.startswith("/"):
            cmd, _, arg = text.partition(" ")
            cmd = cmd.split("@")[0].lower()
            arg = arg.strip()
            handlers = {
                "/start": lambda: self.send_menu(chat, first=True),
                "/menu": lambda: self.send_menu(chat),
                "/help": lambda: self.tg.send(chat, help_text()),
                "/post": lambda: self.create_draft(chat, topic=arg or None),
                "/history": lambda: self.tg.send(chat, *self.section("hist")),
                "/check": lambda: self.check_tokens(chat),
                "/pause": lambda: self.set_pause(chat, True),
                "/resume": lambda: self.set_pause(chat, False),
                "/settings": lambda: self.send_menu(chat),
                "/style": lambda: self.style_from_link(chat, arg) if arg else self.on_style(chat, "help"),
            }
            fn = handlers.get(cmd)
            if fn:
                fn()
            else:
                self.tg.send(chat, "Не знаю такой команды. /help — подсказка.")
            return
        self.new_post_from_text(chat, text)

    def new_post_from_text(self, chat, text: str) -> None:
        if ST.find_path(text):  # путь к папке или файлу на компьютере — примеры оформления
            return self.style_from_link(chat, text)
        url = A.find_url(text)
        drive = ST.drive_link(url) if url else None
        if url and (ST.looks_like_file(url) or (drive and drive[0] != "document")):
            # прямая ссылка на картинку/PDF/архив или Google Диск — это пример оформления
            return self.style_from_link(chat, text)
        if url:
            note = text.replace(url, " ").strip(" \n-—:") or None
            return self.create_draft(chat, url=url, note=note)
        if text.strip() in ("-", "—"):
            return self.create_draft(chat)
        if len(text) >= 400:
            return self.create_draft(chat, pasted=text)
        # «сделай акцент красным» — правка оформления (если ИИ решит, что это тема, — пишем пост)
        if DE.looks_like_design(text) and self.design_by_text(chat, text):
            return
        # короткий текст — считаем темой
        return self.create_draft(chat, topic=text)

    # ---------- меню ----------
    def send_menu(self, chat, first: bool = False) -> None:
        if first:
            self.tg.set_commands(COMMANDS)
            self.tg.send(chat, help_text())
        self.tg.send(chat, *self.section("main"))

    def section(self, name: str) -> tuple[str, dict]:
        c = load_rt()
        back = [("⬅️ Меню", "m:main")]
        if name == "main":
            sch = c.get("schedule") or {}
            on = sch.get("enabled", True) is not False
            now = self.now()
            nxt = S.next_slot(self.cfg(), now) if on else None
            entries = history.load()
            last = entries[-1] if entries else None
            drafts = len(list(DRAFTS.glob("*.json"))) if DRAFTS.exists() else 0
            lines = [
                "<b>Автопостер</b>",
                f"Автопостинг по графику: {'✅ включён' if on else '⏸ на паузе'}",
            ]
            if nxt:
                lines.append(f"Следующий пост: {S.DAY_NAMES_RU[S.DAYS[nxt.weekday()]]} {nxt.strftime('%d.%m в %H:%M')}")
            if last:
                lines.append(f"Последний: {esc(last.get('date'))} — {esc(shorten(last.get('topic', ''), 60))}"
                             f" {'✅' if last.get('ok') else '⚠️'}")
            if drafts:
                lines.append(f"Черновиков ждут решения: {drafts}")
            lines.append("\nПришлите ссылку на статью — сделаю пост-новость.")
            return "\n".join(lines), kb([
                [("✨ Новый пост", "new"), ("🎲 Пост на тему от ИИ", "auto")],
                [("🧠 Контент", "m:content"), ("📅 График", "m:sched")],
                [("🖼 Карусель", "m:car"), ("🎨 Оформление", "m:design")],
                [("📤 Публикация", "m:pub"), ("🤖 ИИ и ключи", "m:ai")],
                [("📜 История", "m:hist"), ("⏸ Пауза" if on else "▶️ Включить", "t:pause")],
            ])

        if name == "content":
            b = c.get("blog") or {}
            q = b.get("topic_queue") or []
            text = (
                "<b>🧠 Тема и контент</b>\n\n"
                f"<b>О чём блог:</b> {esc(b.get('niche'))}\n\n"
                f"<b>Аудитория:</b> {esc(b.get('audience'))}\n\n"
                f"<b>Тон:</b> {esc(b.get('tone'))}\n\n"
                f"<b>Язык:</b> {esc(b.get('language'))}\n\n"
                f"<b>Чего избегать:</b> {esc(shorten(' '.join(str(b.get('avoid', '')).split()), 300))}\n\n"
                "<b>Рубрики:</b>\n" + "\n".join(f"• {esc(r)}" for r in b.get("rubrics") or []) + "\n\n"
                "<b>Очередь тем:</b>\n" + ("\n".join(f"{i}. {esc(t)}" for i, t in enumerate(q, 1)) or "пусто")
            )
            return text, kb([
                [("✏️ О чём блог", "e:niche"), ("✏️ Аудитория", "e:audience")],
                [("✏️ Тон", "e:tone"), ("✏️ Язык", "e:language")],
                [("✏️ Чего избегать", "e:avoid"), ("✏️ Рубрики", "e:rubrics")],
                [("➕ Тема в очередь", "e:queue_add"), ("✏️ Очередь", "e:queue")],
                [(f"🗂 Очередь тем ({len(q)}) — удалить", "m:queue")],
                back,
            ])

        if name == "queue" or name.startswith("queue."):
            q = [str(t) for t in ((c.get("blog") or {}).get("topic_queue") or [])]
            pages = max(1, (len(q) + QUEUE_PAGE - 1) // QUEUE_PAGE)
            page = min(pages - 1, max(0, int(name.partition(".")[2] or 0)))
            start = page * QUEUE_PAGE
            items = list(enumerate(q))[start:start + QUEUE_PAGE]
            text = ("<b>🗂 Очередь тем</b>\n\nБот берёт темы по порядку, по одной на пост. "
                    "Нажмите на тему, чтобы удалить её.\n\n"
                    + ("\n".join(f"{i + 1}. {esc(t)}" for i, t in items) if q else "Очередь пуста.")
                    + (f"\n\nСтраница {page + 1} из {pages}" if pages > 1 else ""))
            rows = [[(f"🗑 {i + 1}. {shorten(t, 40)}", f"qd:{i}:{topic_key(t)}:{page}")] for i, t in items]
            nav = ([("◀️", f"m:queue.{page - 1}")] if page else []) + ([("▶️", f"m:queue.{page + 1}")] if page < pages - 1 else [])
            if nav:
                rows.append(nav)
            rows.append([("➕ Добавить тему", "e:queue_add")] + ([("🧹 Очистить всё", "qc")] if q else []))
            rows.append([("⬅️ Контент", "m:content")])
            return text, kb(rows)

        if name == "sched":
            sch = c.get("schedule") or {}
            days = [d.lower()[:3] for d in (sch.get("days") or S.DAYS)]
            times = ", ".join(str(t) for t in sch.get("times") or ["09:00"])
            on = sch.get("enabled", True) is not False
            text = (
                "<b>📅 График</b>\n\n"
                f"Автопостинг: {'✅ включён' if on else '⏸ на паузе'}\n"
                f"Время: <b>{esc(times)}</b>\n"
                f"Часовой пояс: {esc(c.get('timezone'))}\n"
                f"Допуск опоздания: {esc(sch.get('window_hours', 6))} ч\n\n"
                "Дни недели — нажмите, чтобы включить или выключить:"
            )
            day_row = [(("✅" if d in days else "▫️") + n, f"d:{d}") for d, n in DAYS_RU]
            return text, kb([
                day_row[:4], day_row[4:],
                [("✏️ Время", "e:times"), ("✏️ Часовой пояс", "e:tz")],
                [("✏️ Допуск", "e:window"), ("⏸ Пауза" if on else "▶️ Включить", "t:pause")],
                back,
            ])

        if name == "car":
            car = c.get("carousel") or {}
            cta = car.get("cta_slide") or {}
            text = (
                "<b>🖼 Карусель</b>\n\n"
                f"Подпись на слайдах: {esc(car.get('handle'))}\n"
                f"Слайдов с содержанием: {esc(car.get('content_slides', 6))}\n"
                f"Хэштегов: {esc(car.get('hashtags', 8))}\n\n"
                f"Финальный слайд: {'✅ есть' if cta.get('enabled', True) else '▫️ нет'}\n"
                f"<b>{esc(cta.get('title'))}</b>\n{esc(cta.get('text'))}"
            )
            return text, kb([
                [("✏️ Подпись", "e:handle"), ("✏️ Слайдов", "e:slides"), ("✏️ Хэштегов", "e:hashtags")],
                [(("✅" if cta.get("enabled", True) else "▫️") + " Финальный слайд", "t:cta")],
                [("✏️ Заголовок финала", "e:cta_title"), ("✏️ Текст финала", "e:cta_text")],
                [("🖼 Пример слайдов", "sample")],
                back,
            ])

        if name == "design":
            d = c.get("design") or {}
            names = {f"c_{k}": FIELDS[f"c_{k}"][1] for k in COLOR_KEYS}
            text = "<b>🎨 Оформление</b>\n\n" + "\n".join(
                f"{names[f'c_{k}']}: <code>{esc(d.get(k, '—'))}</code>" for k in COLOR_KEYS
            )
            font_name = lambda key: Path(str(d.get(key) or "—")).stem  # noqa: E731
            text += f"\nШрифт заголовков: <code>{esc(font_name('font_title'))}</code>"
            text += f"\nШрифт текста: <code>{esc(font_name('font_body'))}</code>"
            if d.get("background_image"):
                text += f"\nФото фоном: да (затемнение {int(float(d.get('background_overlay', 0.78)) * 100)}%)"
            text += f"\nМакет: {esc(ST.describe_layout({**d, 'font_style': None}))}"
            n_refs = len(ST.inbox())
            text += (f"\n\n🧩 В подборке примеров: {n_refs}" if n_refs else "")
            text += ("\n\nГотовые темы (цвета), шаблоны макета, шрифты — или <b>стиль по примеру</b>: пришлите сюда "
                     "фото, скриншоты, PDF брендбука, папку или ссылку — подберу и цвета, и макет."
                     f"\n\n✍️ Или просто напишите, что поменять: {DESIGN_EXAMPLES}.")
            themes = [(n, f"th:{i}") for i, (n, _) in enumerate(THEMES)]
            rows = [
                themes[:3], themes[3:],
                [("✏️ Фон", "e:c_background"), ("✏️ Фон низ", "e:c_background_2")],
                [("✏️ Текст", "e:c_text"), ("✏️ Втор. текст", "e:c_muted"), ("✏️ Акцент", "e:c_accent")],
                [("📐 Шаблоны макета", "st:tpl"), ("🔤 Шрифты", "st:fonts")],
                [(f"🖍 Плашки: {HL_NAMES[SL.layout_of(d)['highlight']]}", "st:hl"),
                 (("✅" if SL.layout_of(d)["vary"] else "▫️") + " Разное расположение", "st:vary")],
                [(("✅" if SL.layout_of(d)["blocks"] else "▫️") + " Инфографика", "st:blocks"),
                 (("✅" if SL.layout_of(d)["alt_bg"] else "▫️") + " Светлые/тёмные", "st:alt_bg")],
                [("✍️ Изменить словами", "st:say")] + ([("↩️ Отменить", "st:undo")] if self.undo else []),
                [("🧩 Стиль по примеру", "st:help")] + ([("🎨 Подобрать стиль", "st:go")] if n_refs else []),
            ]
            extra = []
            if d.get("background_image"):
                extra.append(("🚫 Убрать фото-фон", "st:nobg"))
            if "custom" in str(d.get("font_title", "")) + str(d.get("font_body", "")):
                extra.append(("🔤 Шрифт Inter", "st:nofont"))
            if extra:
                rows.append(extra)
            rows += [[("🖼 Пример слайдов", "sample")], back]
            return text, kb(rows)

        if name == "pub":
            p = c.get("publish") or {}
            mode = dict(THREADS_MODES).get(p.get("threads_mode", "text"), "только текст")
            mark = lambda v: "✅" if v else "▫️"  # noqa: E731
            text = (
                "<b>📤 Публикация</b>\n\n"
                f"{mark(p.get('instagram', True))} Instagram\n"
                f"{mark(p.get('threads', True))} Threads — {mode}\n"
                f"{mark(p.get('label_ai_generated', False))} Метка «создано ИИ»\n\n"
                "Это настройки для постов по графику. Для постов из Telegram куда публиковать "
                "выбираете кнопками под превью."
            )
            return text, kb([
                [(mark(p.get("instagram", True)) + " Instagram", "t:ig"), (mark(p.get("threads", True)) + " Threads", "t:th")],
                [("🧵 Threads: " + mode, "tm")],
                [(mark(p.get("label_ai_generated", False)) + " Метка ИИ", "t:ai")],
                back,
            ])

        if name == "ai":
            ai = c.get("ai") or {}
            prov = ai.get("provider", "gemini")
            try:
                have = self.secrets().list_secrets()
                keys = "\n".join(f"{'✅' if n in have else '▫️'} {label}" for n, label in SECRETS)
            except Exception as e:  # noqa: BLE001
                keys = f"не удалось проверить: {esc(e)}"
            text = (
                "<b>🤖 ИИ и ключи</b>\n\n"
                f"Провайдер: <b>{esc(dict(PROVIDERS).get(prov, prov))}</b>\n"
                f"Модель: <code>{esc(ai.get('model'))}</code>\n"
                f"Запасные: {esc(', '.join(ai.get('fallback_models') or []) or '—')}\n"
                + (f"Адрес API: {esc(ai.get('base_url'))}\n" if prov == "openai" else "")
                + f"\n<b>Ключи</b> (хранятся {keys_place()}):\n{keys}"
            )
            prov_row = [(("✅ " if p == prov else "") + n, f"pv:{p}") for p, n in PROVIDERS]
            return text, kb([
                prov_row,
                [("✏️ Модель", "e:model"), ("✏️ Запасные", "e:fallback")]
                + ([("✏️ Адрес API", "e:base_url")] if prov == "openai" else []),
                [("🔑 Gemini", "k:GEMINI_API_KEY"), ("🔑 Instagram", "k:IG_ACCESS_TOKEN"), ("🔑 Threads", "k:THREADS_ACCESS_TOKEN")],
                [("🔑 Claude", "k:ANTHROPIC_API_KEY"), ("🔑 OpenAI", "k:OPENAI_API_KEY"), ("🔑 GitHub", "k:GH_PAT")],
                [("🔍 Проверить токены", "check")],
                back,
            ])

        if name == "hist":
            entries = history.load()[-10:]
            if not entries:
                return "<b>📜 История</b>\n\nПока ничего не опубликовано.", kb([back])
            rows = []
            for e in reversed(entries):
                marks = []
                for key, label in (("instagram", "IG"), ("threads", "Threads")):
                    if e.get(key):
                        link = e[key].get("permalink")
                        marks.append(f'<a href="{esc(link)}">{label}</a>' if link else f"{label} ✅")
                    elif e.get(f"{key}_error"):
                        marks.append(f"{label} ❌")
                rows.append(f"{esc(e.get('date'))} {esc(e.get('time', ''))} — {esc(shorten(e.get('topic', ''), 70))}\n"
                            f"   {' · '.join(marks) or '—'}")
            return "<b>📜 Последние публикации</b>\n\n" + "\n".join(rows), kb([back])

        return self.section("main")

    # ---------- кнопки ----------
    def on_callback(self, cq: dict, chat) -> None:
        data = cq.get("data", "")
        mid = cq["message"]["message_id"]
        kind, _, arg = data.partition(":")
        self.tg.answer(cq["id"])

        if kind == "m":
            return self.tg.edit(chat, mid, *self.section(arg))
        if kind == "e":
            return self.ask_field(chat, arg)
        if kind == "k":
            label = dict(SECRETS).get(arg, arg)
            self.tg.ask(
                chat,
                f"🔑 <b>{esc(label)}</b>\n\nПришлите ключ ответом на это сообщение. "
                f"Я сохраню его {keys_place()} и сразу удалю ваше сообщение из чата.\n\n(ключ: {arg})",
                "Вставьте ключ",
            )
            return
        if kind == "d":
            c = load_rt()
            sch = c.setdefault("schedule", {})
            days = [d.lower()[:3] for d in (sch.get("days") or S.DAYS)]
            days = [d for d in days if d != arg] if arg in days else days + [arg]
            if not days:
                self.tg.send(chat, "⚠️ Нужен хотя бы один день публикаций.")
                return
            set_path(c, ("schedule", "days"), [Q(d) for d in S.DAYS if d in days])
            self.save_cfg(c, "config: дни публикаций (Telegram)")
            return self.tg.edit(chat, mid, *self.section("sched"))
        if kind == "t":
            c = load_rt()
            path, sect = {
                "pause": (("schedule", "enabled"), None),
                "ig": (("publish", "instagram"), "pub"),
                "th": (("publish", "threads"), "pub"),
                "ai": (("publish", "label_ai_generated"), "pub"),
                "cta": (("carousel", "cta_slide", "enabled"), "car"),
            }[arg]
            default = arg != "ai"
            cur = get_path(c, path)
            set_path(c, path, not (default if cur is None else bool(cur)))
            self.save_cfg(c, f"config: {'.'.join(path)} (Telegram)")
            if sect is None:
                text = cq["message"].get("text", "")
                sect = "sched" if text.startswith("📅") else "main"
            return self.tg.edit(chat, mid, *self.section(sect))
        if kind == "tm":
            c = load_rt()
            modes = [m for m, _ in THREADS_MODES]
            cur = get_path(c, ("publish", "threads_mode")) or "text"
            set_path(c, ("publish", "threads_mode"), Q(modes[(modes.index(cur) + 1) % len(modes)] if cur in modes else "text"))
            self.save_cfg(c, "config: threads_mode (Telegram)")
            return self.tg.edit(chat, mid, *self.section("pub"))
        if kind == "pv":
            c = load_rt()
            set_path(c, ("ai", "provider"), Q(arg))
            if arg in DEFAULT_MODELS:
                set_path(c, ("ai", "model"), Q(DEFAULT_MODELS[arg]))
            if arg != "gemini":
                set_path(c, ("ai", "fallback_models"), [])
            self.save_cfg(c, f"config: ИИ {arg} (Telegram)")
            return self.tg.edit(chat, mid, *self.section("ai"))
        if kind == "th":
            c = load_rt()
            for k, v in zip(COLOR_KEYS, THEMES[int(arg)][1]):
                set_path(c, ("design", k), Q(v))
            self.save_cfg(c, f"config: тема {THEMES[int(arg)][0]} (Telegram)")
            self.tg.edit(chat, mid, *self.section("design"))
            return self.send_sample(chat)
        if kind == "qd":  # удалить тему из очереди: индекс + отпечаток текста (очередь могла измениться)
            idx, key, page = (arg.split(":") + ["", "", "0"])[:3]
            c = load_rt()
            q = get_path(c, ("blog", "topic_queue")) or []
            pos = next((i for i in ([int(idx)] if idx.isdigit() else []) + list(range(len(q)))
                        if i < len(q) and topic_key(str(q[i])) == key), None)
            if pos is None:
                self.tg.send(chat, "Этой темы в очереди уже нет.")
            else:
                gone = str(q[pos])
                del q[pos]
                self.save_cfg(c, "config: тема удалена из очереди (Telegram)")
                self.tg.send(chat, f"🗑 Убрал из очереди: {esc(shorten(gone, 200))}")
            return self.tg.edit(chat, mid, *self.section(f"queue.{page}"))
        if kind == "qc":
            return self.tg.edit(chat, mid, "🧹 Удалить <b>все</b> темы из очереди?",
                                kb([[("✅ Да, очистить", "qcy"), ("Отмена", "m:queue")]]))
        if kind == "qcy":
            c = load_rt()
            if get_path(c, ("blog", "topic_queue")):
                set_path(c, ("blog", "topic_queue"), [])
                self.save_cfg(c, "config: очередь тем очищена (Telegram)")
            return self.tg.edit(chat, mid, *self.section("queue"))
        if kind == "sample":
            return self.send_sample(chat)
        if kind == "st":
            return self.on_style(chat, arg)
        if kind == "sf":
            where, _, font_id = arg.partition(":")
            return self.set_font(chat, where, font_id)
        if kind == "check":
            return self.check_tokens(chat)
        if kind == "new":
            self.tg.ask(
                chat,
                "✨ <b>Новый пост</b>\n\nОтветом на это сообщение пришлите:\n"
                "• ссылку на статью (можно с пожеланием после неё),\n• или тему поста,\n"
                "• или «-», чтобы ИИ выбрал тему сам.\n\n(новый пост)",
                "Ссылка или тема",
            )
            return
        if kind == "auto":
            return self.create_draft(chat)
        if kind in ("p", "r", "x", "ec", "et", "rd"):
            did, _, where = arg.partition(":")
            draft = load_draft(did)
            if not draft:
                self.tg.send(chat, "Этот черновик уже опубликован, удалён или устарел.")
                return
            if kind == "p":
                return self.publish_draft(chat, did, draft, where)
            if kind == "r":
                return self.redo_draft(chat, did, draft)
            if kind == "rd":
                return self.redraw_draft(chat, did)
            if kind == "x":
                self.drop_draft(did, draft)
                self.tg.edit(chat, mid, f"🗑 Черновик удалён: {esc(draft['post']['topic'])}")
                return
            what = "подпись" if kind == "ec" else "threads"
            cur = draft["caption"] if kind == "ec" else draft["threads_text"]
            limit = "до 2200 символов" if kind == "ec" else "до 500 символов"
            self.tg.send(chat, f"<code>{esc(cur)}</code>")
            self.tg.ask(
                chat,
                f"✏️ Пришлите новый текст ({'подпись Instagram' if kind == 'ec' else 'пост Threads'}, {limit}) "
                f"ответом на это сообщение. Текущий — выше, нажмите на него, чтобы скопировать.\n\n(черновик: {did}, {what})",
                "Новый текст",
            )
            return

    # ---------- поля ----------
    def ask_field(self, chat, key: str) -> None:
        path, label, kind, hint = FIELDS[key]
        cur = get_path(load_rt(), path)
        if isinstance(cur, list):
            cur_text = "\n".join(str(x) for x in cur) or "пусто"
        else:
            cur_text = " ".join(str(cur).split()) if kind != "text" else str(cur or "")
        show = "" if kind == "append" else f"\nСейчас:\n<code>{esc(shorten(cur_text or '—', 1500))}</code>\n"
        self.tg.ask(
            chat,
            f"✏️ <b>{esc(label)}</b>\n{show}\n{esc(hint)}\nПришлите новое значение ответом на это сообщение."
            f"\n\n(поле: {key})",
            label,
        )

    def set_field(self, chat, key: str, raw: str) -> None:
        if key not in FIELDS:
            return
        path, label, kind, _ = FIELDS[key]
        c = load_rt()
        try:
            value = parse_value(kind, raw, get_path(c, path))
        except ValueError as e:
            self.tg.send(chat, f"⚠️ {esc(e)}. Попробуйте ещё раз.")
            return self.ask_field(chat, key)
        set_path(c, path, value)
        self.save_cfg(c, f"config: {label} (Telegram)")
        sect = {
            "blog": "content", "schedule": "sched", "timezone": "sched", "carousel": "car", "design": "design", "ai": "ai",
        }.get(path[0], "main")
        self.tg.send(chat, f"✅ Сохранено: {esc(label)}")
        self.tg.send(chat, *self.section(sect))
        if path[0] == "design":
            self.send_sample(chat)

    def set_key(self, chat, name: str, value: str, msg_id: int, prompt_id: int) -> None:
        self.tg.delete(chat, msg_id)
        self.tg.delete(chat, prompt_id)
        value = value.strip()
        if not value or " " in value:
            self.tg.send(chat, "⚠️ Ключ пустой или с пробелами. Нажмите кнопку ещё раз.")
            return
        try:
            self.secrets().set_secret(name, value)
        except Exception as e:  # noqa: BLE001
            self.tg.send(chat, f"⚠️ Не удалось сохранить: {esc(e)}")
            return
        os.environ[name] = value
        self.tg.send(chat, f"✅ {esc(dict(SECRETS).get(name, name))} сохранён. "
                           "Ваше сообщение с ключом удалено из чата.")
        if name in ("IG_ACCESS_TOKEN", "THREADS_ACCESS_TOKEN"):
            self.check_tokens(chat)

    def set_pause(self, chat, pause: bool) -> None:
        c = load_rt()
        set_path(c, ("schedule", "enabled"), not pause)
        self.save_cfg(c, f"config: автопостинг {'пауза' if pause else 'включён'} (Telegram)")
        self.tg.send(chat, "⏸ Автопостинг по графику на паузе. Посты по ссылкам работают."
                     if pause else "▶️ Автопостинг по графику включён.")

    # ---------- оформление по примерам ----------
    def on_file(self, msg: dict, chat) -> None:
        doc = msg.get("document") or {}
        if msg.get("photo"):
            file_id, name, mime, size = msg["photo"][-1]["file_id"], "photo.jpg", "image/jpeg", msg["photo"][-1].get("file_size", 0)
        else:
            file_id, name, mime, size = doc["file_id"], doc.get("file_name") or "file", doc.get("mime_type") or "", doc.get("file_size", 0)
        kind = ST.kind_of(name, mime)
        if kind == "other":
            self.tg.send(chat, ST.UNKNOWN + "\n\nПапку целиком: сожмите её в ZIP (правый клик → «Сжать в ZIP-файл») "
                         "или пришлите путь к ней — /style C:\\…\\Папка.")
            return
        if size and size > 20 * 1024 * 1024:
            self.tg.send(chat, "⚠️ Файл больше 20 МБ — Telegram не даёт ботам такие скачивать. "
                         "Положите его на Google Диск и пришлите ссылку, или пришлите путь к файлу на компьютере.")
            return
        try:
            data = self.tg.download(file_id)
        except (TGError, OSError) as e:
            self.tg.send(chat, f"⚠️ Не получилось скачать файл: {esc(e)}")
            return
        if kind == "font":
            return self.got_font(chat, data, name)
        if kind == "zip":
            self.tg.typing(chat)
        try:
            bundle = ST.from_file(data, name, mime)
        except ST.StyleError as e:
            self.tg.send(chat, f"⚠️ {esc(e)}")
            return
        ST.add_wish(msg.get("caption") or "")
        self.style_report(chat, bundle, group=msg.get("media_group_id"))

    def style_report(self, chat, b, status: int | None = None, group: str | None = None) -> None:
        """Сообщение «что взял»: картинки, страницы PDF, шрифты, цвета; кнопки подбора и шрифтов."""
        got = []
        if b.images:
            if b.pages and b.pages == b.images:
                got.append(f"PDF: {b.pages} стр.")
            else:
                got.append(f"картинок: {b.images}" + (f" (из них страниц PDF: {b.pages})" if b.pages else ""))
        if b.fonts:
            got.append("шрифты: " + ", ".join(esc(f["family"]) for f in b.fonts))
        if b.top_colors:
            got.append("цвета: " + " ".join(f"<code>{c}</code>" for c in b.top_colors[:6]))
        if b.font_names:
            got.append("шрифты в шаблоне: " + esc(", ".join(b.font_names[:4])))
        lines = [f"📥 Из «{esc(b.source)}» взял {', '.join(got) or 'немного'}."]
        if b.extra:
            lines.append(f"Ещё {b.extra} подходящих файлов не взял: в подборке до {ST.MAX_INBOX} картинок "
                         "(беру равномерно со всей папки).")
        if b.skipped:
            lines.append(f"Пропустил {len(b.skipped)} (не тот формат или мелкие иконки): {esc(ST.skipped_summary(b.skipped))}.")
        lines.append(f"В подборке примеров: <b>{len(ST.inbox())}</b>.\n\n"
                     "Можно добавить ещё файлы, ссылки или папки, затем нажмите «🎨 Подобрать стиль». "
                     "Пожелания можно написать в подписи или после ссылки.")
        rows = [[("🎨 Подобрать стиль", "st:go")]]
        if b.fonts:
            self.persist([ROOT / f["path"] for f in b.fonts], "fonts: из примеров оформления")
            lines.append("\n🔤 Шрифт можно поставить кнопками ниже"
                         + ("" if all(f["cyrillic"] for f in b.fonts) else " (⚠️ — нет русских букв)") + ".")
            for f in b.fonts[:4]:
                mark = "" if f["cyrillic"] else "⚠️ "
                rows.append([(f"{mark}{f['family'][:22]}: заголовки", f"sf:t:{f['id']}"), ("текст", f"sf:b:{f['id']}")])
        rows.append([("🗑 Очистить подборку", "st:clear")])
        text, markup = "\n".join(lines), kb(rows)
        if status:
            self.tg.edit(chat, status, text, markup)
            return
        last = getattr(self, "_style_reply", None)
        if group and last and last[0] == group:
            with contextlib.suppress(TGError):
                self.tg.edit(chat, last[1], text, markup)
                return
        sent = self.tg.send(chat, text, markup)
        self._style_reply = (group, sent.get("message_id"))

    def on_style(self, chat, arg: str) -> None:
        if arg == "help":
            self.tg.send(chat, (
                "🧩 <b>Стиль по примеру</b>\n\n"
                "1. Пришлите примеры — любым способом:\n"
                "• картинки, скриншоты чужих каруселей (можно альбомом);\n"
                "• файлы: PDF брендбука, ZIP-архив с папкой, презентацию PPTX/Keynote, DOCX, SVG/CSS, Figma (.fig);\n"
                "• <b>папку на компьютере</b>: /style <i>C:\\Users\\…\\Брендбук</i> (правый клик по папке → «Копировать как путь»);\n"
                "• <b>Google Диск</b>: ссылку на файл, папку или Google Презентацию (доступ «Все, у кого есть ссылка»);\n"
                "• <b>сайт</b>: /style <i>ссылка</i> — возьму картинки, фирменные цвета и брендбук со страницы.\n"
                "2. В подписи можно добавить пожелание: «акцент красный», «светлый фон».\n"
                "3. Нажмите «🎨 Подобрать стиль» — пришлю пример слайдов, его можно применить.\n\n"
                "Шрифт из брендбука: пришлите файл <b>.ttf</b> или <b>.otf</b> документом "
                "(или он найдётся в папке/архиве)."
            ), kb([[("🔗 Ссылка / Google Диск", "st:link"), ("📁 Папка", "st:folder")]]))
            return
        if arg == "link":
            self.tg.ask(chat, "🔗 Пришлите ответом ссылку: Google Диск (файл, папка, презентация), сайт, "
                        "картинка или PDF брендбука.\n\n(стиль по ссылке)", "https://…")
            return
        if arg == "say":
            self.tg.ask(chat, f"✍️ Напишите ответом, что поменять в оформлении. Например: {DESIGN_EXAMPLES}."
                        "\n\n(оформление словами)", "Что поменять?")
            return
        if arg == "undo":
            return self.undo_design(chat)
        if arg == "folder":
            self.tg.ask(chat, "📁 Пришлите ответом путь к папке или файлу на компьютере, где запущен бот.\n"
                        "В проводнике: правый клик по папке → «Копировать как путь», затем вставьте сюда.\n"
                        "Возьму картинки, PDF, архивы, презентации, шрифты и цвета из CSS/SVG.\n\n(стиль по ссылке)",
                        "C:\\Users\\…\\Брендбук")
            return
        if arg == "clear":
            ST.clear_inbox()
            ST.drop_proposal()
            self.tg.send(chat, "🗑 Подборка очищена.")
            return
        if arg == "go":
            return self.style_go(chat)
        if arg == "cancel":
            ST.drop_proposal()
            self.tg.send(chat, "Оформление не менял.")
            return
        if arg in ("apply", "applybg"):
            return self.style_apply(chat, with_photo=arg == "applybg")
        if arg == "tpl":
            rows = [[(name, f"st:tp:{key}") for key, (name, _) in list(ST.TEMPLATES.items())[i : i + 3]]
                    for i in range(0, len(ST.TEMPLATES), 3)]
            self.tg.send(chat, "📐 <b>Шаблоны макета</b>\n\nМеняют композицию, шрифты и украшения слайдов, цвета остаются "
                         "ваши. Нажмите шаблон — пришлю пример, потом можно применить.", kb(rows))
            return
        if arg.startswith("tp:") and arg[3:] in ST.TEMPLATES:
            key = arg[3:]
            lay = ST.template_layout(key)
            self.send_sample(chat, ST.layout_design(lay, self.cfg()["design"]))
            self.tg.send(chat, f"📐 <b>{esc(ST.TEMPLATES[key][0])}</b>: {esc(ST.describe_layout(lay))}",
                         kb([[("✅ Применить", f"st:ta:{key}")], [("📐 Другие шаблоны", "st:tpl")]]))
            return
        if arg.startswith("ta:") and arg[3:] in ST.TEMPLATES:
            key = arg[3:]
            c = load_rt()
            self.write_layout(c, ST.template_layout(key))
            self.save_cfg(c, f"config: шаблон макета {key} (Telegram)")
            note = "\n(Шрифты оставил ваши — из брендбука. Сменить: «🔤 Шрифты».)" if ST.custom_fonts(c.get("design") or {}) else ""
            self.tg.send(chat, f"✅ Шаблон «{esc(ST.TEMPLATES[key][0])}» применён.{note}")
            self.tg.send(chat, *self.section("design"))
            return self.send_sample(chat)
        if arg in ("hl", "vary", "blocks", "alt_bg"):
            c = load_rt()
            lay = SL.layout_of(c.get("design") or {})
            if arg == "hl":
                opts = SL.LAYOUT_OPTIONS["highlight"]
                self.write_layout(c, {"highlight": opts[(opts.index(lay["highlight"]) + 1) % len(opts)]})
            else:
                self.write_layout(c, {arg: not lay[arg]})
            self.save_cfg(c, f"config: {arg} (Telegram)")
            self.tg.send(chat, *self.section("design"))
            return self.send_sample(chat)
        if arg == "fonts":
            keys = list(SL.FONT_PRESETS)
            rows = [[(SL.FONT_NAMES[k].split(" — ")[0], f"st:fn:{k}") for k in keys[i : i + 3]] for i in range(0, len(keys), 3)]
            self.tg.send(chat, "🔤 <b>Шрифты</b> (все с русскими буквами):\n\n"
                         + "\n".join(f"• {esc(SL.FONT_NAMES[k])}" for k in keys)
                         + "\n\nСвой шрифт — пришлите файл .ttf/.otf.", kb(rows))
            return
        if arg.startswith("fn:") and arg[3:] in SL.FONT_PRESETS:
            c = load_rt()
            self.write_layout(c, {"font_style": arg[3:]}, force_fonts=True)
            self.save_cfg(c, f"config: шрифт {arg[3:]} (Telegram)")
            self.tg.send(chat, f"✅ Шрифт: {esc(SL.FONT_NAMES[arg[3:]])}. Пример:")
            return self.send_sample(chat)
        if arg in ("nobg", "nofont"):
            c = load_rt()
            if arg == "nobg":
                del_path(c, ("design", "background_image"))
                del_path(c, ("design", "background_overlay"))
            else:
                set_path(c, ("design", "font_title"), Q("fonts/Inter-ExtraBold.otf"))
                set_path(c, ("design", "font_body"), Q("fonts/Inter-Regular.otf"))
                set_path(c, ("design", "font_medium"), Q("fonts/Inter-Medium.otf"))
            self.save_cfg(c, "config: оформление (Telegram)")
            self.tg.send(chat, *self.section("design"))
            return self.send_sample(chat)

    def style_from_link(self, chat, text: str) -> None:
        text = (text or "").strip()
        path = ST.find_path(text)
        url = None if path else A.find_url(text)
        if not path and not url:
            self.tg.send(chat, "Не вижу ссылки или пути к папке. Примеры:\n/style https://site.com/brandbook.pdf\n"
                         "/style https://drive.google.com/drive/folders/…\n/style C:\\Users\\…\\Брендбук")
            return
        if path:
            wait = "📂 Открываю папку…"
        elif ST.drive_link(url):
            wait = "📂 Смотрю, что на Google Диске…"
        else:
            wait = "🔗 Смотрю, что по ссылке…"
        status = self.tg.send(chat, wait)
        self.tg.typing(chat)
        try:
            bundle = ST.from_path(path) if path else ST.from_url(url)
        except ST.StyleError as e:
            self.tg.edit(chat, status["message_id"], f"⚠️ {esc(e)}")
            return
        ST.add_wish(text.replace(path or url, " ", 1).strip(" \n-—:\"'"))
        self.style_report(chat, bundle, status=status["message_id"])

    def style_go(self, chat) -> None:
        if not ST.inbox():
            self.tg.send(chat, "Подборка пуста. Пришлите картинки, скриншоты или PDF брендбука.")
            return
        status = self.tg.send(chat, "🎨 Изучаю примеры и подбираю цвета…")
        self.tg.typing(chat, "upload_photo")
        cfg = self.cfg()
        prev = ST.load_proposal()
        try:
            prop = ST.analyze(cfg, avoid={**((prev or {}).get("design") or {}), **((prev or {}).get("layout") or {})} or None)
        except ST.StyleError as e:
            self.tg.edit(chat, status["message_id"], f"⚠️ {esc(e)}")
            return
        ST.save_proposal(prop)
        self.tg.delete(chat, status["message_id"])
        design = {**cfg["design"], **{k: v for k, v in prop["design"].items() if v}}
        if not prop["design"].get("background_2"):
            design.pop("background_2", None)
        design.pop("background_image", None)
        design = ST.layout_design(prop.get("layout") or {}, design)
        self.send_sample(chat, design)
        d = prop["design"]
        lines = [f"🎨 <b>Предлагаю такое оформление</b>\n\n{esc(prop.get('summary', ''))}\n"]
        names = {"background": "Фон", "background_2": "Фон низ", "text": "Текст", "muted": "Втор. текст", "accent": "Акцент"}
        lines += [f"{names[k]}: <code>{d[k]}</code>" for k in names if d.get(k)]
        if prop.get("layout"):
            lines.append(f"\n📐 Макет: {esc(ST.describe_layout(prop['layout']))}")
            if prop["layout"].get("font_style") and ST.custom_fonts(cfg["design"]):
                lines.append("<i>Шрифты из брендбука оставлю ваши.</i>")
        if prop.get("fonts_seen"):
            lines.append("\nШрифты в примерах: " + esc(", ".join(prop["fonts_seen"]))
                         + ". Чтобы поставить такой же, пришлите файл .ttf/.otf.")
        if prop.get("source") == "local":
            lines.append(f"\n<i>ИИ не ответил ({esc(prop.get('ai_error', ''))[:150]}), цвета взял с картинок сам.</i>")
        rows = [[("✅ Применить", "st:apply")]]
        rows.append([("🖼 Применить + фото фоном", "st:applybg")])
        rows.append([("🔁 Другой вариант", "st:go"), ("❌ Отмена", "st:cancel")])
        self.tg.send(chat, "\n".join(lines), kb(rows))

    def style_apply(self, chat, with_photo: bool) -> None:
        prop = ST.load_proposal()
        if not prop:
            self.tg.send(chat, "Предложение устарело — нажмите «🎨 Подобрать стиль» ещё раз.")
            return
        c = load_rt()
        d = prop["design"]
        for k in ("background", "text", "muted", "accent"):
            set_path(c, ("design", k), Q(d[k]))
        if d.get("background_2"):
            set_path(c, ("design", "background_2"), Q(d["background_2"]))
        else:
            del_path(c, ("design", "background_2"))
        if prop.get("layout"):
            self.write_layout(c, prop["layout"])
        if with_photo:
            try:
                bg = ST.make_background(prop.get("background_photo"))
                self.persist([ROOT / bg], "assets: фото-фон слайдов")  # в GitHub — до конфига, чтобы файл уже был
                set_path(c, ("design", "background_image"), Q(bg))
                set_path(c, ("design", "background_overlay"), 0.78)
            except ST.StyleError as e:
                self.tg.send(chat, f"⚠️ Фото-фон не поставил: {esc(e)}")
        else:
            del_path(c, ("design", "background_image"))
            del_path(c, ("design", "background_overlay"))
        self.save_cfg(c, "config: оформление по примерам (Telegram)")
        ST.drop_proposal()
        ST.clear_inbox()
        self.tg.send(chat, "✅ Оформление применено — так будут выглядеть следующие карусели.")
        self.tg.send(chat, *self.section("design"))
        self.send_sample(chat)

    def got_font(self, chat, data: bytes, name: str) -> None:
        try:
            info = ST.save_font(data, name)
        except ST.StyleError as e:
            self.tg.send(chat, f"⚠️ {esc(e)}")
            return
        self.persist([ROOT / info["path"]], f"fonts: {info['family']}")
        warn = "" if info["cyrillic"] else "\n\n⚠️ Похоже, в этом шрифте нет русских букв — текст на слайдах может пропасть."
        self.tg.send(chat, f"🔤 Шрифт <b>{esc(info['family'])}</b> сохранён. Куда его поставить?{warn}", kb([
            [("Заголовки", f"sf:t:{info['id']}"), ("Текст", f"sf:b:{info['id']}"), ("Везде", f"sf:a:{info['id']}")],
        ]))

    @staticmethod
    def write_layout(c, layout: dict, force_fonts: bool = False) -> None:
        """Пишет параметры макета в design (значения по умолчанию — убирает из конфига) и шрифтовую пару."""
        for k, default in SL.LAYOUT_DEFAULTS.items():
            if k not in layout:
                continue
            v = layout[k]
            if v == default:
                del_path(c, ("design", k))
            else:
                set_path(c, ("design", k), Q(v) if isinstance(v, str) else v)
        fs = layout.get("font_style")
        if fs in SL.FONT_PRESETS and (force_fonts or not ST.custom_fonts(c.get("design") or {})):
            for key, val in zip(("font_title", "font_body", "font_medium"), SL.FONT_PRESETS[fs]):
                set_path(c, ("design", key), Q(val))

    def set_font(self, chat, where: str, font_id: str) -> None:
        path = ST.find_font(font_id)
        if not path:
            self.tg.send(chat, "Шрифт не найден — пришлите файл ещё раз.")
            return
        c = load_rt()
        if where in ("t", "a"):
            set_path(c, ("design", "font_title"), Q(path))
        if where in ("b", "a"):
            set_path(c, ("design", "font_body"), Q(path))
            set_path(c, ("design", "font_medium"), Q(path))
        self.save_cfg(c, "config: шрифт (Telegram)")
        self.tg.send(chat, "✅ Шрифт поставлен. Пример:")
        self.send_sample(chat)

    def check_tokens(self, chat) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = tokens.check()
        self.tg.send(chat, ("✅ " if code == 0 else "⚠️ ") + "<b>Проверка токенов</b>\n\n" + esc(buf.getvalue().strip()))

    def send_sample(self, chat, design: dict | None = None) -> None:
        cfg = self.cfg()
        r = Renderer(design or cfg["design"], cfg["carousel"].get("handle", ""))
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            t, sub, tag, emo, badge = SAMPLE["cover"]
            imgs = [r.cover(t, sub, 8, tag, emo, badge)]
            if r.L["blocks"]:
                imgs += [r.slide(i, s, i, 8) for i, s in enumerate(SAMPLE_BLOCKS, start=1)]
            else:
                imgs.append(r.content(1, *SAMPLE["slide"], 1, 8, "🧩"))
                imgs += [r.content(i, t, x, i, 8, e) for i, (t, x, e) in enumerate(SAMPLE["more"], start=2)]
            for i, img in enumerate(imgs):
                p = Path(tmp) / f"{i}.jpg"
                img.save(p, "JPEG", quality=88)
                paths.append(p)
            self.tg.album(chat, paths)

    # ---------- черновики ----------
    def create_draft(self, chat, topic: str | None = None, url: str | None = None, note: str | None = None,
                     pasted: str | None = None, art: dict | None = None) -> None:
        self.tg.typing(chat)
        what = "статью" if (url or pasted or art) else ("тему" if topic else "тему на выбор ИИ")
        status = self.tg.send(chat, f"⏳ Читаю {what} и пишу пост… Обычно 1–2 минуты.")
        try:
            if art is None and url:
                art = A.fetch(url)
            elif art is None and pasted:
                art = A.from_text(pasted)
            cfg = self.cfg()
            self.tg.typing(chat, "upload_photo")
            draft = pipeline.make_post(cfg, history.load(), self.now(), topic=topic, article=art, note=note)
        except A.ArticleError as e:
            self.tg.edit(chat, status["message_id"], f"⚠️ {esc(e)}")
            return
        except (Exception, SystemExit) as e:  # noqa: BLE001
            traceback.print_exc()
            self.tg.edit(chat, status["message_id"], f"⚠️ Не получилось сделать пост: {esc(e)}")
            return
        did = pyrand.token_hex(4)
        draft.update({"id": did, "created": time.time(), "note": note, "topic_request": topic})
        if art:
            # текст чужой статьи в публичный репозиторий не кладём — по ссылке его можно скачать заново
            draft["article"] = {k: v for k, v in art.items() if k != "text" or not art.get("url")}
        save_draft(did, draft)
        self.persist([draft_path(did), ROOT / draft["folder"]], f"draft: {draft['post']['topic']}")
        self.tg.delete(chat, status["message_id"])
        self.send_draft(chat, did, draft)

    def send_draft(self, chat, did: str, draft: dict) -> None:
        self.tg.album(chat, pipeline.slide_paths(draft))
        src = draft.get("source")
        text = (
            f"📝 <b>Черновик:</b> {esc(draft['post']['topic'])}\n"
            + (f"Источник: {esc(src)}\n" if src else "")
            + (f"⚠️ {esc(draft['warning'])}\n" if draft.get("warning") else "")
            + f"\n<b>Подпись Instagram</b>\n{esc(draft['caption'])}\n\n"
            f"<b>Threads</b>\n{esc(draft['threads_text'])}"
        )
        self.tg.send(chat, text, kb([
            [("✅ Опубликовать везде", f"p:{did}:both")],
            [("📸 Только Instagram", f"p:{did}:ig"), ("🧵 Только Threads", f"p:{did}:th")],
            [("✏️ Подпись", f"ec:{did}"), ("✏️ Threads", f"et:{did}"), ("🔁 Переделать", f"r:{did}")],
            [("🎨 Перерисовать в новом оформлении", f"rd:{did}")],
            [("🗑 Удалить", f"x:{did}")],
        ]))

    # ---------- оформление словами ----------
    def design_by_text(self, chat, text: str, did: str | None = None, force: bool = False) -> bool:
        """«Сделай акцент красным» → правка design. False — это не про оформление (тогда текст — тема поста)."""
        self.tg.typing(chat)
        status = self.tg.send(chat, "⏳ Разбираю, что поменять в оформлении…")
        try:
            plan = DE.interpret(self.cfg(), text)
        except Exception as e:  # noqa: BLE001
            print(scrub(traceback.format_exc()))
            self.tg.edit(chat, status["message_id"], f"⚠️ Не получилось разобрать просьбу: {esc(e)}")
            return True
        if not (plan["is_design"] and plan["changes"]):
            if force or did or plan["cannot"]:
                head = f"ℹ️ {esc(plan['cannot'])}" if plan["cannot"] else "🤔 Не понял, что поменять в оформлении."
                self.tg.edit(chat, status["message_id"], f"{head}\n\nПримеры: {DESIGN_EXAMPLES}.")
                return True
            self.tg.delete(chat, status["message_id"])
            return False
        c = load_rt()
        before = self.design_snapshot(c)
        if plan["template"]:
            self.write_layout(c, ST.template_layout(plan["template"]))
        if plan["layout"]:
            self.write_layout(c, plan["layout"], force_fonts="font_style" in plan["layout"])
        for k, v in plan["set"].items():
            set_path(c, ("design", k), Q(v) if isinstance(v, str) else v)
        for k in plan["remove"]:
            del_path(c, ("design", k))
        if "content_slides" in plan["carousel"]:
            set_path(c, ("carousel", "content_slides"), plan["carousel"]["content_slides"])
        if "cta" in plan["carousel"]:
            set_path(c, ("carousel", "cta_slide", "enabled"), plan["carousel"]["cta"])
        self.save_cfg(c, "config: оформление словами (Telegram)")
        self.undo[str(chat)] = before
        note = "\n".join(x for x in (
            f"ℹ️ {esc(plan['cannot'])}" if plan["cannot"] else "",
            "ℹ️ Число слайдов поменяется в следующих постах." if "content_slides" in plan["carousel"] else "",
            DE.contrast_warning(dict(c.get("design") or {})),
        ) if x)
        rows = [[("↩️ Отменить", "st:undo"), ("🎨 Оформление", "m:design")]]
        last = None if did else latest_draft()
        if last:
            rows.insert(0, [("🖼 Перерисовать последний черновик", f"rd:{last}")])
        self.tg.edit(chat, status["message_id"], "✅ " + esc(plan["reply"] or "Готово.") + (f"\n\n{note}" if note else ""),
                     kb(rows))
        if did:
            self.redraw_draft(chat, did)
        else:
            self.send_sample(chat)
        return True

    @staticmethod
    def design_snapshot(c) -> dict:
        car = c.get("carousel") or {}
        return {"design": json.loads(json.dumps(dict(c.get("design") or {}), default=str)),
                "content_slides": car.get("content_slides"),
                "cta": (car.get("cta_slide") or {}).get("enabled")}

    def undo_design(self, chat) -> None:
        before = self.undo.pop(str(chat), None)
        if not before:
            self.tg.send(chat, "Нечего отменять.")
            return
        c = load_rt()
        for k in list((c.get("design") or {}).keys()):
            if k not in before["design"]:
                del_path(c, ("design", k))
        for k, v in before["design"].items():
            set_path(c, ("design", k), Q(v) if isinstance(v, str) else v)
        if before["content_slides"] is None:
            del_path(c, ("carousel", "content_slides"))
        else:
            set_path(c, ("carousel", "content_slides"), before["content_slides"])
        if before["cta"] is not None:
            set_path(c, ("carousel", "cta_slide", "enabled"), before["cta"])
        self.save_cfg(c, "config: отмена правки оформления (Telegram)")
        self.tg.send(chat, "↩️ Вернул оформление как было.", kb([[("🎨 Оформление", "m:design")]]))
        self.send_sample(chat)

    def redraw_draft(self, chat, did: str) -> None:
        """Перерисовывает слайды черновика в текущем оформлении (текст поста тот же)."""
        draft = load_draft(did)
        if not draft:
            self.tg.send(chat, "Этот черновик уже опубликован или удалён.")
            return
        folder = ROOT / draft["folder"]
        for old in folder.glob("*.jpg"):
            old.unlink()
        try:
            paths = pipeline.render_carousel(draft["post"], self.cfg(), folder)
        except Exception as e:  # noqa: BLE001
            print(scrub(traceback.format_exc()))
            self.tg.send(chat, f"⚠️ Не получилось перерисовать: {esc(e)}")
            return
        draft["slides"] = [p.relative_to(ROOT).as_posix() for p in paths]
        save_draft(did, draft)
        self.persist([draft_path(did), folder], f"draft redrawn: {draft['post']['topic']}")
        self.send_draft(chat, did, draft)

    def drop_draft(self, did: str, draft: dict, keep_media: bool = False) -> None:
        paths = [draft_path(did)]
        draft_path(did).unlink(missing_ok=True)
        folder = ROOT / draft["folder"]
        if not keep_media and folder.is_dir():
            shutil.rmtree(folder)
            paths.append(folder)
        self.persist(paths, f"draft removed: {draft['post']['topic']}")

    def redo_draft(self, chat, did: str, draft: dict) -> None:
        art = draft.get("article")
        if art and not art.get("text"):
            art = None  # скачаем заново по ссылке
        self.drop_draft(did, draft)
        self.create_draft(
            chat,
            topic=None if (draft.get("source") or art) else (draft.get("topic_request") or draft["post"]["topic"]),
            url=draft.get("source") if not art else None,
            note=draft.get("note"),
            art=art,
        )

    def edit_draft_text(self, chat, did: str, what: str, text: str) -> None:
        draft = load_draft(did)
        if not draft:
            self.tg.send(chat, "Этот черновик уже опубликован или удалён.")
            return
        if not text.strip():
            self.tg.send(chat, "⚠️ Пустой текст.")
            return
        if what == "подпись":
            draft["caption"] = shorten(text.strip(), 2200)
        else:
            draft["threads_text"] = shorten(text.strip(), 500)
        save_draft(did, draft)
        self.persist([draft_path(did)], f"draft edited: {draft['post']['topic']}")
        self.tg.send(chat, "✅ Текст обновлён. Новое превью:")
        self.send_draft(chat, did, draft)

    def publish_draft(self, chat, did: str, draft: dict, where: str) -> None:
        cfg, now = self.cfg(), self.now()
        do_ig, do_th = where in ("both", "ig"), where in ("both", "th")
        if where == "both":  # «везде» = только включённые в настройках соцсети
            pub = cfg.get("publish", {})
            do_ig, do_th = bool(pub.get("instagram", True)), bool(pub.get("threads", True))
            if not (do_ig or do_th):
                self.tg.send(chat, "⚠️ Публикация выключена и для Instagram, и для Threads — включите в разделе «Публикация».")
                return
        status = self.tg.send(chat, "🚀 Публикую… Обычно до минуты.")
        try:
            result, errors = pipeline.publish(cfg, draft, do_ig, do_th, now, f"telegram {now.strftime('%Y-%m-%d %H:%M')}")
        except (Exception, SystemExit) as e:  # noqa: BLE001
            traceback.print_exc()
            self.tg.edit(chat, status["message_id"], f"⚠️ Не получилось опубликовать: {esc(e)}\nЧерновик сохранён — можно попробовать ещё раз.")
            return
        entries = history.load()
        entries.append(result)
        history.save(entries)
        paths = [history.HISTORY]
        if (queue_cfg := pipeline.done_with_queue(draft, result)):
            paths.append(queue_cfg)
        if not errors:
            draft_path(did).unlink(missing_ok=True)
            paths.append(draft_path(did))
        self.persist(paths, f"history: {result['date']} {result['topic']}")
        text = f"{'✅' if not errors else '⚠️'} <b>{esc(result['topic'])}</b>\n\n{result_text(result, errors)}"
        if errors:
            text += "\n\nЧерновик сохранён — кнопки выше всё ещё работают."
        self.tg.edit(chat, status["message_id"], text)


# ================= цикл =================
def run() -> int:
    load_dotenv()
    token = env("TELEGRAM_BOT_TOKEN")
    if not token:
        print("TELEGRAM_BOT_TOKEN не задан — Telegram-бот выключен.")
        return 0
    max_seconds = float(env("TG_MAX_MINUTES", "20")) * 60
    idle = float(env("TG_IDLE_SECONDS", "240"))
    first_wait = float(env("TG_FIRST_WAIT", "20"))

    tg = Telegram(token)
    bot = Bot(tg)
    removed = cleanup_drafts()
    if removed:
        bot.persist(removed, "drafts: удалены старые черновики")
    try:
        tg.call("deleteWebhook")
        tg.set_commands(COMMANDS)
    except TGError as e:
        print(f"deleteWebhook: {e}")

    start = time.time()
    active_until = start + first_wait
    offset = None
    handled = 0
    while True:
        now = time.time()
        if now >= active_until or now - start >= max_seconds:
            break
        wait = int(max(1, min(25, active_until - now)))
        try:
            updates = tg.updates(offset, timeout=wait)
        except (TGError, OSError) as e:
            print(f"getUpdates: {e}")
            time.sleep(3)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            handled += 1
            try:
                bot.handle(u)
            except (Exception, SystemExit) as e:  # noqa: BLE001
                print(scrub(traceback.format_exc()), file=sys.stderr)
                chat = (u.get("message") or u.get("callback_query", {}).get("message") or {}).get("chat", {}).get("id")
                if chat and bot.owner:
                    with contextlib.suppress(Exception):
                        tg.send(chat, f"⚠️ Ошибка: {esc(e)}")
            active_until = time.time() + idle
    if offset is not None:
        with contextlib.suppress(Exception):
            tg.updates(offset, timeout=0)  # подтверждаем обработанные сообщения
    print(f"Обработано обновлений: {handled}")
    return 0


if __name__ == "__main__":
    sys.exit(run())
