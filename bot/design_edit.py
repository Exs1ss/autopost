"""Правка оформления обычными словами: «сделай акцент красным», «убери круги», «заголовки крупнее».

ИИ получает текущее оформление и список того, что можно менять, и возвращает план правок.
План проверяется здесь: неизвестные ключи и значения отбрасываются.
"""
from __future__ import annotations

import json
import re

from . import slides as SL
from . import style as ST
from .llm import complete_json

# слова, по которым короткое сообщение похоже на просьбу про оформление (окончательно решает ИИ)
TRIGGER = re.compile(
    r"(?i)(цвет|фон|шрифт|акцент|оформлен|дизайн|заголов|плашк|круг|макет|светл|т[её]мн|крупн|мельч|"
    r"размер|располож|иконк|эмодзи|формат|стил[ьеяю]|красн|син[иеяй]|зел[её]н|ж[её]лт|ч[её]рн|бел[ыоа]|оранж|"
    r"фиолет|розов|сер[ыо]|голуб|бирюз|градиент|узор|рамк|шапк|счётчик|счетчик|номер|листай|инфограф|"
    r"контраст|ярч|бледн|жирн|заглавн|прописн|слайд|обложк|выдел|сетк|полос|фото|шаблон|тем[уаы]\b)"
)

COLOR_KEYS = {
    "background": "фон слайдов",
    "background_2": "второй цвет фона для градиента (null — без градиента)",
    "text": "основной текст и заголовки",
    "muted": "второстепенный текст: подзаголовок, пояснения, счётчик, имя аккаунта внизу",
    "accent": "акцент: плашки, номера, полоски, круги, «листай →», выделенные слова, линия прогресса",
    "alt_background": "фон светлых (вторых) слайдов при alt_bg",
    "alt_text": "текст на вторых слайдах",
    "alt_muted": "второстепенный текст на вторых слайдах",
    "alt_accent": "цвет выделенных слов на вторых слайдах",
}
REMOVABLE = {"background_2", "alt_background", "alt_text", "alt_muted", "alt_accent", "background_image", "logo"}
HEX_RE = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

OPTION_RU = {
    "layout": "left — текст слева | center — по центру | bottom — текст внизу",
    "title_case": "normal | upper — заголовки ЗАГЛАВНЫМИ",
    "marker": "bar — полоска у заголовка | line — линия во всю ширину | dot — точка | none",
    "number": "big — крупный номер | outline — контурный | circle — в круге | label — плашка | none — без номеров",
    "shapes": "none | circles — полупрозрачные круги | corner — уголки | frame — рамка | diagonal — клин | "
              "stripe — полоса слева | sun — большой яркий круг у края",
    "pattern": "none | dots — точки | grid — сетка | lines — линии | chart — линия графика",
    "gradient": "vertical | diagonal | radial — направление градиента (если есть background_2)",
    "footer": "dots — точки листания | bar — полоса прогресса | counter — 01 / 08 | none",
    "highlight": "none | words — слова на плашке | title — заголовки на плашке | mixed — вперемешку | "
                 "color — ключевые слова цветом",
    "header": "none | brand — шапка: имя аккаунта, счётчик и линия прогресса сверху",
}
BOOL_RU = {
    "card": "текст на полупрозрачной плашке",
    "vary": "слайды чередуют расположение текста",
    "art": "3D-иконки, значок с цифрой и тег на обложке",
    "blocks": "слайды-инфографика: карточки, крупные цифры, расчёты",
    "alt_bg": "светлые и тёмные слайды вперемешку",
}

SYSTEM = """Ты — помощник дизайнера Instagram-каруселей. Человек обычными словами просит поменять оформление,
а ты переводишь просьбу в точные настройки. Отвечаешь СТРОГО одним JSON-объектом без пояснений."""

PROMPT = """Сообщение человека: «{text}»

Сначала реши: это просьба изменить оформление/формат слайдов (цвета, шрифты, макет, украшения, число слайдов)?
Или это тема для нового поста (например «как выбрать цвет персонажа» — это ТЕМА, а не просьба)?

Текущее оформление (design):
{current}
Карусель: слайдов с текстом {n_slides}, финальный слайд-призыв {cta}.

Что можно менять:
Цвета (HEX #RRGGBB):
{colors}
Макет (одно значение из списка):
{options}
Включить/выключить (true/false):
{bools}
title_scale — крупность заголовков, 0.75…1.3 (1.0 — обычно; «крупнее» ≈ +0.15, «мельче» ≈ −0.15)
background_overlay — затемнение фото-фона, 0.3…0.95 (больше — фото виднее меньше)
background_image — только null, чтобы убрать фото с фона
arrow_text — подсказка листать (по умолчанию «листай →», "" — убрать)
font_style — шрифт: {fonts}
template — готовый шаблон макета целиком: {templates}
content_slides — сколько слайдов с текстом (3…8); cta — финальный слайд с призывом подписаться (true/false)

Правила:
- Меняй только то, о чём просят. «Где-то» и неточные просьбы толкуй разумно: «плашки», «кружки», «выделения»,
  «стрелка» — это accent; «подписи», «мелкий текст» — muted; «светлые слайды» — alt_*.
- Цвет словами («красный», «потемнее», «как у Netflix») — подбери приятный оттенок в HEX.
- Если меняешь фон или текст — проследи, чтобы текст читался (контраст); при необходимости поправь text/muted.
- «Формат» — это макет/шаблон или число слайдов. Размер картинки всегда 1080×1350 (4:5), его менять нельзя.
- Чего сделать нельзя — коротко напиши в "cannot".

Верни JSON:
{{
  "is_design": true или false,
  "template": "ключ шаблона или null",
  "set": {{"ключ": значение, ...}},
  "content_slides": число или null,
  "cta": true/false или null,
  "reply": "одной-двумя фразами по-русски, что поменял",
  "cannot": "что не получится, или пустая строка"
}}"""


def looks_like_design(text: str) -> bool:
    return len(text) < 400 and bool(TRIGGER.search(text))


def _hex(v) -> str | None:
    m = HEX_RE.match(str(v or "").strip())
    if not m:
        return None
    h = m.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return "#" + h.upper()


def _prompt(cfg: dict, text: str) -> str:
    design = cfg.get("design") or {}
    car = cfg.get("carousel") or {}
    shown = {k: v for k, v in design.items() if not str(k).startswith("font_")}
    shown["font_style"] = ST.font_style_of(design) or "свой шрифт"
    return PROMPT.format(
        text=text.strip()[:400],
        current=json.dumps(shown, ensure_ascii=False, default=str),
        n_slides=car.get("content_slides", 6),
        cta="есть" if (car.get("cta_slide") or {}).get("enabled") else "нет",
        colors="\n".join(f"  {k} — {v}" for k, v in COLOR_KEYS.items()),
        options="\n".join(f"  {k}: {OPTION_RU[k]}" for k in SL.LAYOUT_OPTIONS),
        bools="\n".join(f"  {k} — {v}" for k, v in BOOL_RU.items()),
        fonts=" | ".join(f"{k} ({SL.FONT_NAMES[k].split(' — ')[0]})" for k in SL.FONT_PRESETS),
        templates=" | ".join(f"{k} ({name})" for k, (name, _) in ST.TEMPLATES.items()),
    )


def clean(ans: dict) -> dict:
    """План правок из ответа ИИ, только допустимые ключи и значения."""
    plan: dict = {"is_design": bool(ans.get("is_design")), "template": None, "layout": {}, "set": {},
                  "remove": [], "carousel": {}, "reply": str(ans.get("reply") or "").strip()[:400],
                  "cannot": str(ans.get("cannot") or "").strip()[:300]}
    if ans.get("template") in ST.TEMPLATES:
        plan["template"] = ans["template"]
    raw = ans.get("set") if isinstance(ans.get("set"), dict) else {}
    for k, v in raw.items():
        if k in COLOR_KEYS:
            if v is None or v == "":
                if k in REMOVABLE:
                    plan["remove"].append(k)
            elif (h := _hex(v)):
                plan["set"][k] = h
        elif k in SL.LAYOUT_OPTIONS:
            v = str(v or "").strip().lower()
            if v in SL.LAYOUT_OPTIONS[k]:
                plan["layout"][k] = v
        elif k in BOOL_RU:
            if isinstance(v, bool) or str(v).lower() in ("true", "false"):
                plan["layout"][k] = v is True or str(v).lower() == "true"
        elif k == "title_scale":
            try:
                plan["layout"][k] = round(min(1.3, max(0.75, float(v))), 2)
            except (TypeError, ValueError):
                pass
        elif k == "background_overlay":
            try:
                plan["set"][k] = round(min(0.95, max(0.3, float(v))), 2)
            except (TypeError, ValueError):
                pass
        elif k == "font_style" and v in SL.FONT_PRESETS:
            plan["layout"]["font_style"] = v
        elif k in ("background_image", "logo") and not v:
            plan["remove"].append(k)
        elif k == "arrow_text" and isinstance(v, str):
            plan["set"][k] = v.strip()[:24]
    if isinstance(ans.get("font_style"), str) and ans["font_style"] in SL.FONT_PRESETS:
        plan["layout"]["font_style"] = ans["font_style"]
    try:
        if ans.get("content_slides") is not None:
            plan["carousel"]["content_slides"] = min(8, max(3, int(ans["content_slides"])))
    except (TypeError, ValueError):
        pass
    if isinstance(ans.get("cta"), bool):
        plan["carousel"]["cta"] = ans["cta"]
    plan["changes"] = bool(plan["template"] or plan["layout"] or plan["set"] or plan["remove"] or plan["carousel"])
    return plan


def interpret(cfg: dict, text: str) -> dict:
    return clean(complete_json(cfg, SYSTEM, _prompt(cfg, text)))


def contrast_warning(design: dict) -> str:
    """Предупреждение, если текст плохо читается на фоне."""
    try:
        bg, fg = SL._hex(design["background"]), SL._hex(design["text"])
    except (KeyError, ValueError, TypeError):
        return ""
    if SL._contrast(bg, fg) < 3:
        return "⚠️ Текст плохо читается на этом фоне — можно попросить «сделай текст контрастнее»."
    return ""
