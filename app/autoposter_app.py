"""Автопостер — приложение-пульт для бота автопостинга в Instagram и Threads.

Само приложение ничего не публикует и может быть закрыто: бот работает в GitHub Actions.
Приложение меняет настройки (config.yaml) и секреты в вашем репозитории и запускает бота вручную.
"""
from __future__ import annotations

import io
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import tkinter as tk
from tkinter import colorchooser, messagebox, ttk

from PIL import Image, ImageTk
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString as Q

BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from app import clipboard_fix  # noqa: E402
from app.github_api import GitHub, GitHubError  # noqa: E402
from bot import schedule as S  # noqa: E402
from bot.slides import Renderer  # noqa: E402

APP_NAME = "Автопостер"
WORKFLOW = "post.yml"


def settings_path() -> Path:
    root = Path(os.environ.get("APPDATA") or Path.home() / ".config")
    return root / "Autoposter" / "settings.json"


def load_settings() -> dict:
    try:
        return json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(data: dict) -> None:
    p = settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def open_path(path: Path) -> None:
    if sys.platform.startswith("win"):
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


TIMEZONES = [
    "Asia/Qyzylorda", "Asia/Almaty", "Asia/Aqtobe", "Asia/Tashkent", "Asia/Bishkek",
    "Asia/Yekaterinburg", "Asia/Omsk", "Asia/Novosibirsk", "Europe/Moscow", "Europe/Minsk",
    "Europe/Kyiv", "Europe/Istanbul", "Asia/Dubai", "Europe/Berlin", "Europe/London", "UTC",
]
THREADS_MODES = [("text", "Только текст"), ("carousel", "Текст + карусель"), ("cover", "Текст + обложка")]
PROVIDERS = [
    ("gemini", "Google Gemini — бесплатно (рекомендуется)", "gemini-3.5-flash"),
    ("anthropic", "Claude (Anthropic) — платно", "claude-sonnet-5-5"),
    ("openai", "OpenAI-совместимый (OpenAI, OpenRouter, DeepSeek…)", ""),
]
SECRETS = [
    ("GEMINI_API_KEY", "Ключ Google Gemini", "https://aistudio.google.com/apikey"),
    ("IG_ACCESS_TOKEN", "Токен Instagram", "https://developers.facebook.com/apps/"),
    ("THREADS_ACCESS_TOKEN", "Токен Threads", "https://developers.facebook.com/apps/"),
    ("GH_PAT", "Токен GitHub (автопродление)", "https://github.com/settings/personal-access-tokens/new"),
    ("ANTHROPIC_API_KEY", "Ключ Claude (если выбран)", "https://console.anthropic.com/settings/keys"),
    ("OPENAI_API_KEY", "Ключ OpenAI-совместимого API", ""),
]
COLOR_FIELDS = [
    ("background", "Фон (верх)"),
    ("background_2", "Фон (низ, градиент)"),
    ("text", "Основной текст"),
    ("muted", "Второстепенный текст"),
    ("accent", "Акцент"),
]
SAMPLE = {
    "cover": ("Как рождается игра: от идеи до релиза", "Этапы, через которые проходит почти каждый проект"),
    "slide": ("Вертикальный срез", "Короткий кусок игры, доведённый почти до финального качества.\n• видно, как будет ощущаться игра\n• по нему дают зелёный свет"),
}


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("1080x780")
        self.minsize(960, 700)
        icon = BASE / "app" / "icon.ico"
        if sys.platform.startswith("win") and icon.exists():
            try:
                self.iconbitmap(default=str(icon))
            except tk.TclError:
                pass
        self._setup_style()
        clipboard_fix.install(self)

        self.gh: GitHub | None = None
        self.cfg_text = ""
        self.cfg_sha: str | None = None
        self.cfg = None
        self.secrets: set[str] = set()
        self.history: list[dict] = []
        self.last_run_url: str | None = None
        self._q: queue.Queue = queue.Queue()
        self._preview_imgs: list = []
        self.busy = False

        self._build()
        self.after(100, self._drain)
        self.settings = load_settings()
        if self.settings.get("token") and self.settings.get("repo"):
            self.after(200, lambda: self.connect(self.settings["repo"], self.settings["token"]))
        else:
            self.after(200, self.open_connect_dialog)

    # ================= оформление окна =================
    def _setup_style(self):
        style = ttk.Style(self)
        for theme in ("vista", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        base = ("Segoe UI", 10) if sys.platform.startswith("win") else ("DejaVu Sans", 10)
        self.option_add("*Font", base)
        style.configure("Title.TLabel", font=(base[0], 15, "bold"))
        style.configure("H.TLabel", font=(base[0], 11, "bold"))
        style.configure("Muted.TLabel", foreground="#666666")
        style.configure("Ok.TLabel", foreground="#1a7f37")
        style.configure("Bad.TLabel", foreground="#cf222e")
        style.configure("Big.TButton", font=(base[0], 11, "bold"), padding=(14, 8))
        self.base_font = base

    # ================= каркас =================
    def _build(self):
        top = ttk.Frame(self, padding=(14, 10))
        top.pack(fill="x")
        ttk.Label(top, text=APP_NAME, style="Title.TLabel").pack(side="left")
        ttk.Button(top, text="Подключение…", command=self.open_connect_dialog).pack(side="right")
        self.repo_lbl = ttk.Label(top, text="Не подключено", style="Muted.TLabel")
        self.repo_lbl.pack(side="right", padx=12)

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=10)
        self._tab_posts()
        self._tab_content()
        self._tab_schedule()
        self._tab_design()
        self._tab_ai()

        bottom = ttk.Frame(self, padding=(14, 10))
        bottom.pack(fill="x")
        self.save_btn = ttk.Button(bottom, text="Сохранить настройки", style="Big.TButton", command=self.save_config)
        self.save_btn.pack(side="right")
        ttk.Button(bottom, text="Отменить изменения", command=self.reload_all).pack(side="right", padx=8)
        self.status = ttk.Label(bottom, text="", style="Muted.TLabel")
        self.status.pack(side="left")

    # ---------- вспомогательные виджеты ----------
    def _text(self, parent, label, height, row, col=0, hint=None):
        ttk.Label(parent, text=label, style="H.TLabel").grid(row=row, column=col, sticky="w", pady=(8, 2))
        if hint:
            ttk.Label(parent, text=hint, style="Muted.TLabel").grid(row=row, column=col, sticky="e", pady=(8, 2))
        t = tk.Text(parent, height=height, wrap="word", relief="solid", borderwidth=1, font=self.base_font, undo=True)
        t.grid(row=row + 1, column=col, sticky="nsew")
        return t

    def _entry(self, parent, label, row, col=0, width=40):
        ttk.Label(parent, text=label, style="H.TLabel").grid(row=row, column=col, sticky="w", pady=(8, 2))
        e = ttk.Entry(parent, width=width)
        e.grid(row=row + 1, column=col, sticky="ew")
        return e

    @staticmethod
    def _get_text(t: tk.Text) -> str:
        return t.get("1.0", "end").strip()

    @staticmethod
    def _set_text(t: tk.Text, value: str):
        t.delete("1.0", "end")
        t.insert("1.0", value or "")

    @staticmethod
    def _set_entry(e: ttk.Entry, value):
        e.delete(0, "end")
        e.insert(0, "" if value is None else str(value))

    # ================= вкладка «Публикации» =================
    def _tab_posts(self):
        f = ttk.Frame(self.nb, padding=14)
        self.nb.add(f, text="  Публикации  ")
        f.columnconfigure(0, weight=1)
        f.rowconfigure(5, weight=1)

        self.auto_lbl = ttk.Label(f, text="Автопостинг: —", style="H.TLabel")
        self.auto_lbl.grid(row=0, column=0, sticky="w")
        self.enable_btn = ttk.Button(f, text="Включить автопостинг", command=self.enable_autopost)
        self.next_lbl = ttk.Label(f, text="", style="Muted.TLabel")
        self.next_lbl.grid(row=1, column=0, sticky="w", pady=(2, 10))

        box = ttk.LabelFrame(f, text=" Запустить вручную ", padding=10)
        box.grid(row=2, column=0, sticky="ew")
        box.columnconfigure(1, weight=1)
        ttk.Label(box, text="Тема (необязательно):").grid(row=0, column=0, sticky="w")
        self.manual_topic = ttk.Entry(box)
        self.manual_topic.grid(row=0, column=1, sticky="ew", padx=8)
        btns = ttk.Frame(box)
        btns.grid(row=1, column=0, columnspan=2, sticky="w", pady=(10, 0))
        self.dry_btn = ttk.Button(btns, text="Пробный пост (без публикации)", command=self.dry_run)
        self.dry_btn.pack(side="left")
        self.pub_btn = ttk.Button(btns, text="Опубликовать сейчас", command=self.publish_now)
        self.pub_btn.pack(side="left", padx=8)

        prog = ttk.Frame(f)
        prog.grid(row=3, column=0, sticky="ew", pady=(10, 4))
        prog.columnconfigure(1, weight=1)
        self.run_lbl = ttk.Label(prog, text="")
        self.run_lbl.grid(row=0, column=0, sticky="w")
        self.pbar = ttk.Progressbar(prog, mode="indeterminate", length=200)
        self.run_link = ttk.Button(prog, text="Открыть запуск на GitHub", command=lambda: self.last_run_url and webbrowser.open(self.last_run_url))

        head = ttk.Frame(f)
        head.grid(row=4, column=0, sticky="ew", pady=(10, 4))
        ttk.Label(head, text="История публикаций", style="H.TLabel").pack(side="left")
        ttk.Button(head, text="Обновить", command=self.reload_history).pack(side="right")
        ttk.Button(head, text="Открыть в Threads", command=lambda: self.open_selected("threads")).pack(side="right", padx=4)
        ttk.Button(head, text="Открыть в Instagram", command=lambda: self.open_selected("instagram")).pack(side="right")

        cols = ("date", "time", "topic", "ig", "th")
        self.tree = ttk.Treeview(f, columns=cols, show="headings", height=12)
        for c, t, w in [("date", "Дата", 95), ("time", "Время", 60), ("topic", "Тема", 520), ("ig", "Instagram", 110), ("th", "Threads", 110)]:
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="w" if c == "topic" else "center", stretch=(c == "topic"))
        self.tree.grid(row=5, column=0, sticky="nsew")
        sb = ttk.Scrollbar(f, orient="vertical", command=self.tree.yview)
        sb.grid(row=5, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<Double-1>", lambda e: self.open_selected("instagram") or self.open_selected("threads"))

    # ================= вкладка «Контент» =================
    def _tab_content(self):
        f = ttk.Frame(self.nb, padding=14)
        self.nb.add(f, text="  Тема и контент  ")
        f.columnconfigure(0, weight=3)
        f.columnconfigure(1, weight=2)
        left, right = ttk.Frame(f), ttk.Frame(f)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        right.grid(row=0, column=1, sticky="nsew")
        left.columnconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)

        self.t_niche = self._text(left, "О чём блог", 3, 0)
        self.t_audience = self._text(left, "Аудитория", 2, 2)
        self.t_tone = self._text(left, "Тон и стиль", 2, 4)
        self.t_rubrics = self._text(left, "Рубрики", 8, 6, hint="по одной на строку, идут по кругу")
        left.rowconfigure(7, weight=1)

        self.t_queue = self._text(right, "Очередь тем", 5, 0, hint="по одной на строку")
        ttk.Label(right, text="Эти темы бот возьмёт первыми — удобно для свежих новостей.", style="Muted.TLabel").grid(row=2, column=0, sticky="w")
        self.t_avoid = self._text(right, "Чего избегать", 3, 3)
        self.e_language = self._entry(right, "Язык постов", 5)
        self.e_handle = self._entry(right, "Ник на слайдах", 7)
        nums = ttk.Frame(right)
        nums.grid(row=9, column=0, sticky="w", pady=(10, 0))
        ttk.Label(nums, text="Слайдов с текстом:").pack(side="left")
        self.sp_slides = ttk.Spinbox(nums, from_=2, to=8, width=4)
        self.sp_slides.pack(side="left", padx=(4, 16))
        ttk.Label(nums, text="Хэштегов:").pack(side="left")
        self.sp_tags = ttk.Spinbox(nums, from_=0, to=30, width=4)
        self.sp_tags.pack(side="left", padx=4)

        self.v_cta = tk.BooleanVar()
        ttk.Checkbutton(right, text="Финальный слайд с призывом", variable=self.v_cta).grid(row=10, column=0, sticky="w", pady=(12, 0))
        self.e_cta_title = self._entry(right, "Заголовок финального слайда", 11)
        self.t_cta_text = self._text(right, "Текст финального слайда", 3, 13)

    # ================= вкладка «График» =================
    def _tab_schedule(self):
        f = ttk.Frame(self.nb, padding=14)
        self.nb.add(f, text="  График  ")
        f.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)

        days = ttk.LabelFrame(f, text=" Дни публикаций ", padding=10)
        days.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        self.v_days = {}
        for i, d in enumerate(S.DAYS):
            v = tk.BooleanVar()
            self.v_days[d] = v
            ttk.Checkbutton(days, text=S.DAY_NAMES_RU[d], variable=v, command=self.update_next).grid(row=0, column=i, padx=6)
        quick = ttk.Frame(days)
        quick.grid(row=1, column=0, columnspan=7, sticky="w", pady=(10, 0))
        ttk.Button(quick, text="Каждый день", command=lambda: self._set_days(S.DAYS)).pack(side="left")
        ttk.Button(quick, text="Будни", command=lambda: self._set_days(S.DAYS[:5])).pack(side="left", padx=4)
        ttk.Button(quick, text="Через день", command=lambda: self._set_days(["mon", "wed", "fri", "sun"])).pack(side="left")

        times = ttk.LabelFrame(f, text=" Время публикаций ", padding=10)
        times.grid(row=0, column=1, sticky="nsew")
        self.lb_times = tk.Listbox(times, height=6, width=12, font=(self.base_font[0], 12), relief="solid", borderwidth=1)
        self.lb_times.grid(row=0, column=0, rowspan=4, sticky="ns")
        ttk.Label(times, text="Новое время (ЧЧ:ММ):").grid(row=0, column=1, sticky="w", padx=10)
        self.e_time = ttk.Entry(times, width=8)
        self.e_time.grid(row=1, column=1, sticky="w", padx=10)
        self.e_time.bind("<Return>", lambda e: self.add_time())
        ttk.Button(times, text="Добавить", command=self.add_time).grid(row=2, column=1, sticky="w", padx=10, pady=4)
        ttk.Button(times, text="Удалить выбранное", command=self.del_time).grid(row=3, column=1, sticky="w", padx=10)

        tzf = ttk.LabelFrame(f, text=" Часовой пояс ", padding=10)
        tzf.grid(row=1, column=0, sticky="nsew", padx=(0, 12), pady=12)
        self.cb_tz = ttk.Combobox(tzf, values=TIMEZONES, width=28)
        self.cb_tz.pack(anchor="w")
        self.cb_tz.bind("<<ComboboxSelected>>", lambda e: self.update_next())

        where = ttk.LabelFrame(f, text=" Куда публиковать ", padding=10)
        where.grid(row=1, column=1, sticky="nsew", pady=12)
        self.v_ig, self.v_th, self.v_ai = tk.BooleanVar(), tk.BooleanVar(), tk.BooleanVar()
        ttk.Checkbutton(where, text="Instagram — карусель", variable=self.v_ig).grid(row=0, column=0, sticky="w")
        ttk.Checkbutton(where, text="Threads", variable=self.v_th).grid(row=1, column=0, sticky="w")
        ttk.Label(where, text="Что постить в Threads:").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.cb_thmode = ttk.Combobox(where, values=[m[1] for m in THREADS_MODES], state="readonly", width=24)
        self.cb_thmode.grid(row=3, column=0, sticky="w")
        ttk.Checkbutton(where, text="Помечать посты как созданные с помощью ИИ", variable=self.v_ai).grid(row=4, column=0, sticky="w", pady=(8, 0))

        info = ttk.LabelFrame(f, text=" Ближайшие публикации ", padding=10)
        info.grid(row=2, column=0, columnspan=2, sticky="nsew")
        self.sched_info = ttk.Label(info, text="", justify="left")
        self.sched_info.pack(anchor="w")
        ttk.Label(
            info,
            text="Бот проверяет расписание каждые 30 минут, поэтому пост выходит в течение примерно получаса после "
            "заданного времени (GitHub иногда задерживает запуск ещё на 10–20 минут).\nКомпьютер для этого включать не нужно.",
            style="Muted.TLabel", justify="left", wraplength=980,
        ).pack(anchor="w", pady=(8, 0))

    def _set_days(self, days):
        for d, v in self.v_days.items():
            v.set(d in days)
        self.update_next()

    def add_time(self):
        t = self.e_time.get().strip().replace(".", ":")
        if re.fullmatch(r"\d{1,2}", t):
            t += ":00"
        try:
            h, m = S.parse_time(t)
        except ValueError:
            messagebox.showwarning(APP_NAME, "Введите время в формате ЧЧ:ММ, например 09:30")
            return
        t = f"{h:02d}:{m:02d}"
        items = set(self.lb_times.get(0, "end")) | {t}
        self._set_times(sorted(items))
        self.e_time.delete(0, "end")
        self.update_next()

    def del_time(self):
        for i in reversed(self.lb_times.curselection()):
            self.lb_times.delete(i)
        self.update_next()

    def _set_times(self, times):
        self.lb_times.delete(0, "end")
        for t in times:
            self.lb_times.insert("end", t)

    def update_next(self):
        try:
            cfg = {"schedule": {"days": [d for d, v in self.v_days.items() if v.get()], "times": list(self.lb_times.get(0, "end"))}}
            tz = ZoneInfo(self.cb_tz.get().strip() or "UTC")
        except Exception:
            self.sched_info.config(text="Проверьте часовой пояс")
            return
        if not cfg["schedule"]["days"] or not cfg["schedule"]["times"]:
            self.sched_info.config(text="⚠ Не выбраны дни или время — бот не будет публиковать по расписанию.")
            self.next_lbl.config(text="")
            return
        now = datetime.now(tz)
        out, cur = [], now
        for _ in range(5):
            n = S.next_slot(cfg, cur)
            if not n:
                break
            out.append(n)
            cur = n
        names = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
        text = "\n".join(f"• {names[d.weekday()]} {d.strftime('%d.%m')} в {d.strftime('%H:%M')}" for d in out)
        self.sched_info.config(text=text)
        if out:
            self.next_lbl.config(text=f"Следующий пост: {names[out[0].weekday()]} {out[0].strftime('%d.%m в %H:%M')} (по сохранённому графику)")

    # ================= вкладка «Оформление» =================
    def _tab_design(self):
        f = ttk.Frame(self.nb, padding=14)
        self.nb.add(f, text="  Оформление  ")
        f.columnconfigure(1, weight=1)
        left = ttk.Frame(f)
        left.grid(row=0, column=0, sticky="nw", padx=(0, 20))
        self.color_vars: dict[str, tk.StringVar] = {}
        self.swatches: dict[str, tk.Label] = {}
        ttk.Label(left, text="Цвета слайдов", style="H.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))
        for i, (key, label) in enumerate(COLOR_FIELDS, start=1):
            ttk.Label(left, text=label).grid(row=i, column=0, sticky="w", pady=4)
            sw = tk.Label(left, width=4, relief="solid", borderwidth=1, cursor="hand2")
            sw.grid(row=i, column=1, padx=8)
            sw.bind("<Button-1>", lambda e, k=key: self.pick_color(k))
            var = tk.StringVar()
            ent = ttk.Entry(left, textvariable=var, width=10)
            ent.grid(row=i, column=2)
            ent.bind("<FocusOut>", lambda e: self.render_preview())
            ent.bind("<Return>", lambda e: self.render_preview())
            self.color_vars[key], self.swatches[key] = var, sw
        presets = ttk.Frame(left)
        presets.grid(row=7, column=0, columnspan=3, sticky="w", pady=(16, 0))
        ttk.Label(presets, text="Готовые темы:").grid(row=0, column=0, columnspan=2, sticky="w")
        themes = {
            "Неон": ("#0B0B16", "#1C1236", "#F5F5FA", "#A6A3BF", "#B6FF3B"),
            "Киберпанк": ("#0D0221", "#261447", "#FDFDFD", "#B8A9D9", "#FF2A6D"),
            "Ретро": ("#1B1B1B", "#2B2118", "#F4E9D8", "#B9A88F", "#FFB000"),
            "Лёд": ("#06141B", "#11212D", "#ECF4F8", "#9BB4C0", "#4FC3F7"),
            "Светлая": ("#FFFFFF", "#EEF1F6", "#111827", "#6B7280", "#6D28D9"),
        }
        for i, (name, cols) in enumerate(themes.items()):
            ttk.Button(presets, text=name, command=lambda c=cols: self.apply_theme(c)).grid(row=1 + i // 3, column=i % 3, padx=2, pady=2, sticky="ew")

        right = ttk.Frame(f)
        right.grid(row=0, column=1, sticky="nsew")
        ttk.Label(right, text="Предпросмотр (пример текста)", style="H.TLabel").pack(anchor="w")
        self.preview = ttk.Frame(right)
        self.preview.pack(anchor="w", pady=6)
        self.prev_labels = [ttk.Label(self.preview), ttk.Label(self.preview)]
        for i, l in enumerate(self.prev_labels):
            l.grid(row=0, column=i, padx=(0, 12))
        ttk.Button(right, text="Обновить предпросмотр", command=self.render_preview).pack(anchor="w")

    def apply_theme(self, cols):
        for (key, _), c in zip(COLOR_FIELDS, cols):
            self.color_vars[key].set(c)
        self.render_preview()

    def pick_color(self, key):
        cur = self.color_vars[key].get() or "#000000"
        res = colorchooser.askcolor(color=cur, title="Выберите цвет", parent=self)
        if res and res[1]:
            self.color_vars[key].set(res[1].upper())
            self.render_preview()

    def _design(self) -> dict:
        d = dict(self.cfg.get("design", {})) if self.cfg else {}
        for key, var in self.color_vars.items():
            v = var.get().strip()
            if re.fullmatch(r"#?[0-9a-fA-F]{6}", v):
                d[key] = "#" + v.lstrip("#").upper()
        return d

    def render_preview(self):
        if not self.cfg:
            return
        d = self._design()
        for key, sw in self.swatches.items():
            if d.get(key):
                sw.config(bg=d[key])
        try:
            r = Renderer(d, self.e_handle.get().strip() or "@your_account")
            imgs = [r.cover(*SAMPLE["cover"], total=8), r.content(3, *SAMPLE["slide"], index=3, total=8)]
        except Exception as e:  # noqa: BLE001
            self.set_status(f"Предпросмотр не удался: {e}")
            return
        self._preview_imgs = [ImageTk.PhotoImage(im.resize((324, 405), Image.LANCZOS)) for im in imgs]
        for lbl, ph in zip(self.prev_labels, self._preview_imgs):
            lbl.config(image=ph)

    # ================= вкладка «ИИ и ключи» =================
    def _tab_ai(self):
        f = ttk.Frame(self.nb, padding=14)
        self.nb.add(f, text="  ИИ и ключи  ")
        f.columnconfigure(0, weight=1)

        ai = ttk.LabelFrame(f, text=" Кто пишет посты ", padding=10)
        ai.grid(row=0, column=0, sticky="ew")
        ai.columnconfigure(1, weight=1)
        self.v_provider = tk.StringVar(value="gemini")
        for i, (key, label, _) in enumerate(PROVIDERS):
            ttk.Radiobutton(ai, text=label, value=key, variable=self.v_provider, command=self.on_provider).grid(row=i, column=0, columnspan=3, sticky="w")
        ttk.Label(ai, text="Модель:").grid(row=3, column=0, sticky="w", pady=(10, 0))
        self.e_model = ttk.Entry(ai, width=36)
        self.e_model.grid(row=3, column=1, sticky="w", pady=(10, 0))
        ttk.Label(ai, text="Адрес API (только для OpenAI-совместимых):").grid(row=4, column=0, sticky="w", pady=(6, 0))
        self.e_base = ttk.Entry(ai, width=50)
        self.e_base.grid(row=4, column=1, sticky="w", pady=(6, 0))
        ttk.Label(
            ai,
            text="Gemini бесплатен в пределах лимитов Google — для 1–3 постов в день их хватает с запасом. "
            "На бесплатном тарифе Google может использовать запросы для улучшения своих моделей.",
            style="Muted.TLabel", wraplength=900, justify="left",
        ).grid(row=5, column=0, columnspan=3, sticky="w", pady=(8, 0))

        keys = ttk.LabelFrame(f, text=" Ключи и токены (хранятся в секретах GitHub, обратно их прочитать нельзя) ", padding=10)
        keys.grid(row=1, column=0, sticky="ew", pady=12)
        keys.columnconfigure(2, weight=1)
        self.secret_status: dict[str, ttk.Label] = {}
        self.secret_entries: dict[str, ttk.Entry] = {}
        for i, (name, label, url) in enumerate(SECRETS):
            ttk.Label(keys, text=label).grid(row=i, column=0, sticky="w", pady=4)
            st = ttk.Label(keys, text="—", width=12)
            st.grid(row=i, column=1, sticky="w", padx=6)
            e = ttk.Entry(keys, show="•", width=48)
            e.grid(row=i, column=2, sticky="ew", padx=6)
            ttk.Button(keys, text="Сохранить", command=lambda n=name: self.save_secret(n)).grid(row=i, column=3, padx=2)
            if url:
                ttk.Button(keys, text="Где взять?", command=lambda u=url: webbrowser.open(u)).grid(row=i, column=4, padx=2)
            self.secret_status[name], self.secret_entries[name] = st, e
        ttk.Button(keys, text="Подставить токен этого приложения в GH_PAT", command=self.use_app_token_as_pat).grid(
            row=len(SECRETS), column=2, sticky="w", padx=6, pady=(8, 0)
        )

    def on_provider(self):
        p = self.v_provider.get()
        default = next(m for k, _, m in PROVIDERS if k == p)
        known = {m for _, _, m in PROVIDERS if m}
        if not self.e_model.get().strip() or self.e_model.get().strip() in known:
            self._set_entry(self.e_model, default)
        self.e_base.configure(state="normal" if p == "openai" else "disabled")

    # ================= фоновые задачи =================
    def ui(self, fn):
        """Выполнить fn в главном потоке."""
        self._q.put(fn)

    def _drain(self):
        try:
            while True:
                self._q.get_nowait()()
        except queue.Empty:
            pass
        self.after(100, self._drain)

    def bg(self, work, done=None, busy_text=None):
        if busy_text:
            self.set_status(busy_text)

        def runner():
            try:
                res = work()
                if done:
                    self.ui(lambda: done(res))
            except GitHubError as e:
                self.ui(lambda e=e: self.error(str(e)))
            except Exception as e:  # noqa: BLE001
                tb = traceback.format_exc()
                self.ui(lambda e=e, tb=tb: self.error(f"{e}\n\n{tb[-1500:]}"))

        threading.Thread(target=runner, daemon=True).start()

    def set_status(self, text):
        self.status.config(text=text)

    def error(self, text):
        self.set_status("Ошибка")
        self.set_busy(False)
        messagebox.showerror(APP_NAME, text, parent=self)

    def set_busy(self, on: bool, text: str = ""):
        self.busy = on
        for b in (self.dry_btn, self.pub_btn):
            b.configure(state="disabled" if on else "normal")
        if on:
            self.pbar.grid(row=0, column=1, sticky="w", padx=10)
            self.pbar.start(12)
        else:
            self.pbar.stop()
            self.pbar.grid_remove()
        self.run_lbl.config(text=text)

    # ================= подключение =================
    def open_connect_dialog(self):
        d = tk.Toplevel(self)
        d.title("Подключение к GitHub")
        d.transient(self)
        d.grab_set()
        d.resizable(False, False)
        fr = ttk.Frame(d, padding=18)
        fr.pack(fill="both")
        ttk.Label(fr, text="Подключите репозиторий с ботом", style="Title.TLabel").grid(row=0, column=0, columnspan=2, sticky="w")
        steps = (
            "1. Создайте токен GitHub (кнопка ниже) → «Fine-grained token».\n"
            "2. Repository access → Only select repositories → ваш репозиторий с ботом.\n"
            "3. Permissions → Repository permissions, поставьте «Read and write» для:\n"
            "     • Contents   • Actions   • Secrets\n"
            "4. Expiration — выберите максимальный срок. Нажмите Generate и скопируйте токен."
        )
        ttk.Label(fr, text=steps, justify="left").grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 8))
        ttk.Button(fr, text="Создать токен GitHub", command=lambda: webbrowser.open("https://github.com/settings/personal-access-tokens/new")).grid(row=2, column=0, sticky="w")
        ttk.Label(fr, text="Репозиторий (владелец/имя или ссылка):").grid(row=3, column=0, sticky="w", pady=(14, 2))
        e_repo = ttk.Entry(fr, width=56)
        e_repo.grid(row=4, column=0, columnspan=2, sticky="ew")
        ttk.Label(fr, text="Токен GitHub:").grid(row=5, column=0, sticky="w", pady=(10, 2))
        e_tok = ttk.Entry(fr, width=56, show="•")
        e_tok.grid(row=6, column=0, columnspan=2, sticky="ew")
        self._set_entry(e_repo, self.settings.get("repo", ""))
        self._set_entry(e_tok, self.settings.get("token", ""))

        def go():
            repo, tok = e_repo.get().strip(), e_tok.get().strip()
            if not repo or not tok:
                messagebox.showwarning(APP_NAME, "Заполните оба поля", parent=d)
                return
            d.destroy()
            self.connect(repo, tok)

        ttk.Button(fr, text="Подключиться", style="Big.TButton", command=go).grid(row=7, column=1, sticky="e", pady=(16, 0))
        e_repo.focus_set()

    def connect(self, repo: str, token: str):
        gh = GitHub(token, repo)

        def work():
            info = gh.connect()
            text, sha = gh.read_file("config.yaml")
            secrets = gh.list_secrets()
            hist = self._fetch_history(gh)
            try:
                state = gh.workflow_state(WORKFLOW)
            except GitHubError:
                state = "missing"
            return info, text, sha, secrets, hist, state

        def done(res):
            info, text, sha, secrets, hist, state = res
            self.gh = gh
            self.settings = {"repo": gh.repo, "token": token}
            save_settings(self.settings)
            self.repo_lbl.config(text=f"Репозиторий: {gh.repo}  ✓", style="Ok.TLabel")
            self.apply_config(text, sha)
            self.apply_secrets(secrets)
            self.apply_history(hist)
            self.apply_workflow_state(state)
            self.set_status("Подключено")
            if info.get("private"):
                messagebox.showwarning(
                    APP_NAME,
                    "Репозиторий приватный. Instagram и Threads не смогут скачать картинки по ссылке.\n\n"
                    "Сделайте его публичным: Settings → General → Danger Zone → Change visibility.\n"
                    "Ключи в секретах при этом никто не увидит.",
                )
            if "GH_PAT" not in secrets and messagebox.askyesno(
                APP_NAME,
                "Сохранить этот токен GitHub как секрет GH_PAT?\n\n"
                "Он нужен, чтобы бот сам продлевал токены Instagram и Threads каждые 60 дней.",
            ):
                def pat_done(_):
                    self.set_status("GH_PAT сохранён ✓")
                    self.reload_secrets()

                self.bg(lambda: gh.set_secret("GH_PAT", token), pat_done, "Сохраняю GH_PAT…")

        self.bg(work, done, f"Подключаюсь к {gh.repo}…")

    # ================= config.yaml =================
    def _yaml(self) -> YAML:
        y = YAML()
        y.preserve_quotes = True
        y.width = 4096
        y.indent(mapping=2, sequence=4, offset=2)
        return y

    def apply_config(self, text: str, sha: str):
        self.cfg_text, self.cfg_sha = text, sha
        self.cfg = self._yaml().load(text)
        c = self.cfg
        blog, car, des, pub = c.get("blog", {}), c.get("carousel", {}), c.get("design", {}), c.get("publish", {})
        sch, ai = c.get("schedule", {}) or {}, c.get("ai", {}) or {}
        self._set_text(self.t_niche, blog.get("niche", ""))
        self._set_text(self.t_audience, blog.get("audience", ""))
        self._set_text(self.t_tone, blog.get("tone", ""))
        self._set_text(self.t_rubrics, "\n".join(blog.get("rubrics") or []))
        self._set_text(self.t_queue, "\n".join(blog.get("topic_queue") or []))
        self._set_text(self.t_avoid, " ".join(str(blog.get("avoid", "")).split()))
        self._set_entry(self.e_language, blog.get("language", "русский"))
        self._set_entry(self.e_handle, car.get("handle", ""))
        self._set_entry(self.sp_slides, car.get("content_slides", 6))
        self._set_entry(self.sp_tags, car.get("hashtags", 8))
        cta = car.get("cta_slide", {}) or {}
        self.v_cta.set(bool(cta.get("enabled", True)))
        self._set_entry(self.e_cta_title, cta.get("title", ""))
        self._set_text(self.t_cta_text, cta.get("text", ""))

        days = [d.lower()[:3] for d in (sch.get("days") or S.DAYS)]
        for d, v in self.v_days.items():
            v.set(d in days)
        self._set_times(sorted("%02d:%02d" % S.parse_time(t) for t in (sch.get("times") or ["09:00"])))
        self.cb_tz.set(c.get("timezone", "UTC"))
        self.v_ig.set(bool(pub.get("instagram", True)))
        self.v_th.set(bool(pub.get("threads", True)))
        self.v_ai.set(bool(pub.get("label_ai_generated", False)))
        mode = pub.get("threads_mode", "text")
        self.cb_thmode.set(dict(THREADS_MODES).get(mode, THREADS_MODES[0][1]))

        for key, var in self.color_vars.items():
            var.set(str(des.get(key, "")))
        self.v_provider.set(ai.get("provider", "gemini"))
        self._set_entry(self.e_model, ai.get("model", ""))
        self.e_base.configure(state="normal")
        self._set_entry(self.e_base, ai.get("base_url", ""))
        self.on_provider()
        self.update_next()
        self.render_preview()

    @staticmethod
    def _set_list(parent, key, values):
        cur = parent.get(key)
        if isinstance(cur, CommentedSeq):
            cur.clear()
            cur.extend(values)
        else:
            parent[key] = values

    def collect_config(self) -> str:
        """Переносит значения из формы в YAML (с сохранением комментариев) и возвращает текст."""
        c = self.cfg
        lines = lambda t: [x.strip() for x in self._get_text(t).splitlines() if x.strip()]  # noqa: E731
        blog = c.setdefault("blog", {})
        blog["niche"] = self._get_text(self.t_niche)
        blog["audience"] = self._get_text(self.t_audience)
        blog["tone"] = self._get_text(self.t_tone)
        blog["language"] = self.e_language.get().strip() or "русский"
        blog["avoid"] = self._get_text(self.t_avoid)
        self._set_list(blog, "rubrics", lines(self.t_rubrics) or ["Полезный пост"])
        self._set_list(blog, "topic_queue", lines(self.t_queue))

        car = c.setdefault("carousel", {})
        car["handle"] = self.e_handle.get().strip()
        car["content_slides"] = max(2, min(8, int(self.sp_slides.get() or 6)))
        car["hashtags"] = max(0, min(30, int(self.sp_tags.get() or 8)))
        cta = car.setdefault("cta_slide", {})
        cta["enabled"] = bool(self.v_cta.get())
        cta["title"] = self.e_cta_title.get().strip()
        cta["text"] = self._get_text(self.t_cta_text)

        sch = c.setdefault("schedule", {})
        self._set_list(sch, "days", [Q(d) for d, v in self.v_days.items() if v.get()])
        # время обязательно в кавычках: без них YAML читает 18:30 как число 1110
        self._set_list(sch, "times", [Q(t) for t in self.lb_times.get(0, "end")])
        tz = self.cb_tz.get().strip() or "UTC"
        ZoneInfo(tz)  # проверка
        c["timezone"] = tz

        pub = c.setdefault("publish", {})
        pub["instagram"] = bool(self.v_ig.get())
        pub["threads"] = bool(self.v_th.get())
        pub["label_ai_generated"] = bool(self.v_ai.get())
        label = self.cb_thmode.get()
        pub["threads_mode"] = next((k for k, v in THREADS_MODES if v == label), "text")

        des = c.setdefault("design", {})
        des.update({k: v for k, v in self._design().items() if k in self.color_vars})

        ai = c.setdefault("ai", {})
        ai["provider"] = self.v_provider.get()
        ai["model"] = self.e_model.get().strip()
        ai["base_url"] = self.e_base.get().strip() if self.v_provider.get() == "openai" else ai.get("base_url", "")

        buf = io.StringIO()
        self._yaml().dump(c, buf)
        return buf.getvalue()

    def validate(self) -> str | None:
        if not self._get_text(self.t_niche):
            return "Заполните поле «О чём блог»."
        if not (self.v_ig.get() or self.v_th.get()):
            return "Выберите хотя бы одну соцсеть."
        try:
            ZoneInfo(self.cb_tz.get().strip())
        except Exception:
            return "Неизвестный часовой пояс."
        if self.v_provider.get() == "openai" and not (self.e_model.get().strip() and self.e_base.get().strip()):
            return "Для OpenAI-совместимого API укажите модель и адрес API."
        return None

    def save_config(self, after=None):
        if not self.gh or not self.cfg:
            messagebox.showinfo(APP_NAME, "Сначала подключитесь к репозиторию.")
            return
        problem = self.validate()
        if problem:
            messagebox.showwarning(APP_NAME, problem)
            return
        text = self.collect_config()
        if text == self.cfg_text:
            self.set_status("Изменений нет")
            if after:
                after()
            return
        gh, sha = self.gh, self.cfg_sha

        def done(new_sha):
            self.cfg_text, self.cfg_sha = text, new_sha
            self.set_status("Настройки сохранены ✓  Бот подхватит их при следующем запуске.")
            self.update_next()
            if after:
                after()

        self.bg(lambda: gh.write_file("config.yaml", text, sha, "Настройки из приложения"), done, "Сохраняю настройки…")

    def has_unsaved(self) -> bool:
        if not self.cfg:
            return False
        try:
            return self.collect_config() != self.cfg_text
        except Exception:
            return True

    def reload_all(self):
        if self.gh:
            self.connect(self.gh.repo, self.settings.get("token", ""))

    # ================= секреты =================
    def apply_secrets(self, secrets: set[str]):
        self.secrets = secrets
        for name, lbl in self.secret_status.items():
            if name in secrets:
                lbl.config(text="задан ✓", style="Ok.TLabel")
            else:
                lbl.config(text="не задан", style="Bad.TLabel" if name in ("GEMINI_API_KEY", "IG_ACCESS_TOKEN", "THREADS_ACCESS_TOKEN") else "Muted.TLabel")

    def reload_secrets(self):
        if self.gh:
            gh = self.gh
            self.bg(gh.list_secrets, self.apply_secrets)

    def save_secret(self, name: str):
        if not self.gh:
            return
        value = self.secret_entries[name].get().strip()
        if not value:
            messagebox.showwarning(APP_NAME, "Вставьте значение в поле рядом.")
            return
        gh = self.gh

        def done(_):
            self.secret_entries[name].delete(0, "end")
            self.set_status(f"{name} сохранён ✓")
            self.reload_secrets()

        self.bg(lambda: gh.set_secret(name, value), done, f"Сохраняю {name}…")

    def use_app_token_as_pat(self):
        self._set_entry(self.secret_entries["GH_PAT"], self.settings.get("token", ""))
        self.save_secret("GH_PAT")

    # ================= история =================
    @staticmethod
    def _fetch_history(gh: GitHub) -> list[dict]:
        try:
            text, _ = gh.read_file("state/history.json")
            return json.loads(text or "[]")
        except (GitHubError, ValueError):
            return []

    def apply_history(self, hist: list[dict]):
        self.history = hist
        self.tree.delete(*self.tree.get_children())

        def mark(e, p):
            if e.get(p):
                return "✓ опубликовано"
            if e.get(f"{p}_error"):
                return "✗ ошибка"
            return "—"

        for i, e in reversed(list(enumerate(hist))):
            self.tree.insert("", "end", iid=str(i), values=(e.get("date", ""), e.get("time", ""), e.get("topic", ""), mark(e, "instagram"), mark(e, "threads")))

    def reload_history(self):
        if self.gh:
            gh = self.gh
            self.bg(lambda: self._fetch_history(gh), self.apply_history, "Обновляю историю…")
            self.bg(lambda: gh.workflow_state(WORKFLOW), self.apply_workflow_state)

    def open_selected(self, platform: str) -> bool:
        sel = self.tree.selection()
        if not sel:
            return False
        e = self.history[int(sel[0])]
        info = e.get(platform) or {}
        if info.get("permalink"):
            webbrowser.open(info["permalink"])
            return True
        err = e.get(f"{platform}_error")
        if err:
            messagebox.showinfo(APP_NAME, f"Ошибка публикации:\n\n{err}")
            return True
        return False

    def apply_workflow_state(self, state: str):
        self.enable_btn.grid_remove()
        if state == "active":
            self.auto_lbl.config(text="Автопостинг: включён ✓", style="Ok.TLabel")
        elif state == "missing":
            self.auto_lbl.config(text="Автопостинг: в репозитории нет файла .github/workflows/post.yml", style="Bad.TLabel")
        else:
            self.auto_lbl.config(text="Автопостинг: выключен", style="Bad.TLabel")
            self.enable_btn.grid(row=0, column=0, sticky="e")

    def enable_autopost(self):
        if self.gh:
            gh = self.gh
            self.bg(lambda: gh.enable_workflow(WORKFLOW), lambda _: self.reload_history(), "Включаю…")

    # ================= запуски =================
    def _ensure_ready(self, then):
        if not self.gh:
            messagebox.showinfo(APP_NAME, "Сначала подключитесь к репозиторию.")
            return
        if self.busy:
            return
        need = {"gemini": "GEMINI_API_KEY", "anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}[self.v_provider.get()]
        if need not in self.secrets:
            messagebox.showwarning(APP_NAME, f"Не задан ключ ИИ ({need}). Добавьте его на вкладке «ИИ и ключи».")
            return
        if self.has_unsaved():
            if messagebox.askyesno(APP_NAME, "Есть несохранённые изменения. Сохранить их перед запуском?"):
                self.save_config(after=then)
                return
        then()

    def _start_run(self, inputs: dict, title: str, on_success):
        gh = self.gh
        self.set_busy(True, f"{title}: запускаю…")
        self.run_link.grid_remove()

        def work():
            run = gh.dispatch(WORKFLOW, inputs)
            self.last_run_url = run.get("html_url")
            self.ui(lambda: self.run_link.grid(row=0, column=2, sticky="w"))
            names = {"queued": "в очереди", "in_progress": "выполняется", "waiting": "ожидает"}
            run = gh.wait_run(run["id"], lambda st: self.ui(lambda: self.run_lbl.config(text=f"{title}: {names.get(st, st)}…")))
            return run

        def done(run):
            if run.get("conclusion") != "success":
                self.set_busy(False, f"{title}: завершился с ошибкой ✗")
                if messagebox.askyesno(APP_NAME, "Запуск завершился с ошибкой. Открыть лог на GitHub?"):
                    webbrowser.open(run.get("html_url", ""))
                self.reload_history()
                return
            on_success(run)

        self.bg(work, done)

    def dry_run(self):
        self._ensure_ready(self._do_dry_run)

    def _do_dry_run(self):
        inputs = {"dry_run": True, "force": False, "only": "both", "topic": self.manual_topic.get().strip()}

        def success(run):
            self.run_lbl.config(text="Пробный пост: скачиваю результат…")
            gh = self.gh

            def work():
                z = gh.download_artifact(run["id"], "preview")
                out = Path(tempfile.mkdtemp(prefix="autoposter_preview_"))
                z.extractall(out)
                posts = sorted(out.rglob("post.json"), key=lambda p: p.parent.name)
                if not posts:
                    raise GitHubError("В результате нет post.json")
                return posts[-1].parent

            def shown(folder):
                self.set_busy(False, "Пробный пост готов ✓")
                PreviewWindow(self, folder)

            self.bg(work, shown)

        self._start_run(inputs, "Пробный пост", success)

    def publish_now(self):
        if not messagebox.askyesno(APP_NAME, "Сгенерировать и опубликовать пост прямо сейчас?\nЭто не сдвигает график — плановые посты выйдут как обычно."):
            return
        self._ensure_ready(self._do_publish)

    def _do_publish(self):
        inputs = {"dry_run": False, "force": True, "only": "both", "topic": self.manual_topic.get().strip()}

        def success(_run):
            self.set_busy(False, "Опубликовано ✓")
            self.manual_topic.delete(0, "end")
            self.reload_history()
            self.nb.select(0)

        self._start_run(inputs, "Публикация", success)


class PreviewWindow(tk.Toplevel):
    def __init__(self, master: App, folder: Path):
        super().__init__(master)
        self.title("Пробный пост — предпросмотр")
        self.geometry("1180x760")
        post = json.loads((folder / "post.json").read_text(encoding="utf-8"))
        files = sorted(folder.glob("*.jpg"))

        top = ttk.Frame(self, padding=10)
        top.pack(fill="x")
        ttk.Label(top, text=post.get("topic", ""), style="Title.TLabel").pack(side="left")
        ttk.Button(top, text="Открыть папку со слайдами", command=lambda: open_path(folder)).pack(side="right")

        body = ttk.Frame(self, padding=(10, 0, 10, 10))
        body.pack(fill="both", expand=True)
        body.columnconfigure(2, weight=1)
        body.rowconfigure(0, weight=1)

        canvas = tk.Canvas(body, highlightthickness=0, width=650)
        canvas.grid(row=0, column=0, sticky="ns")
        sb = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        sb.grid(row=0, column=1, sticky="ns")
        canvas.configure(yscrollcommand=sb.set)
        inner = ttk.Frame(canvas)
        canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        wheel = lambda e: canvas.yview_scroll(int(-e.delta / 120) or (-1 if e.delta > 0 else 1), "units")  # noqa: E731
        canvas.bind("<Enter>", lambda e: canvas.bind_all("<MouseWheel>", wheel))
        canvas.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))
        self.imgs = []
        for i, f in enumerate(files):
            ph = ImageTk.PhotoImage(Image.open(f).resize((200, 250), Image.LANCZOS))
            self.imgs.append(ph)
            lbl = ttk.Label(inner, image=ph, cursor="hand2")
            lbl.grid(row=i // 3, column=i % 3, padx=6, pady=6)
            lbl.bind("<Button-1>", lambda e, p=f: open_path(p))

        right = ttk.Frame(body)
        right.grid(row=0, column=2, sticky="nsew", padx=(12, 0))
        right.rowconfigure(1, weight=3)
        right.rowconfigure(3, weight=1)
        right.columnconfigure(0, weight=1)
        ttk.Label(right, text="Подпись в Instagram", style="H.TLabel").grid(row=0, column=0, sticky="w")
        t1 = tk.Text(right, wrap="word", relief="solid", borderwidth=1)
        t1.grid(row=1, column=0, sticky="nsew")
        t1.insert("1.0", post.get("instagram_caption_full") or post.get("instagram_caption", ""))
        ttk.Label(right, text="Пост в Threads", style="H.TLabel").grid(row=2, column=0, sticky="w", pady=(10, 0))
        t2 = tk.Text(right, wrap="word", height=8, relief="solid", borderwidth=1)
        t2.grid(row=3, column=0, sticky="nsew")
        t2.insert("1.0", post.get("threads_text", ""))
        ttk.Label(right, text="Это только предпросмотр — ничего не опубликовано.", style="Muted.TLabel").grid(row=4, column=0, sticky="w", pady=(8, 0))


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
