"""Генерация текста поста: Google Gemini (бесплатно), Claude или любой OpenAI-совместимый API."""
from __future__ import annotations

import base64
import json
import re

import requests

from .config import env

SYSTEM = """Ты — сильный SMM-редактор. Пишешь контент для Instagram-каруселей и Threads.
Отвечаешь СТРОГО одним JSON-объектом без пояснений и без markdown-обёрток."""

PROMPT = """Блог: {niche}
Аудитория: {audience}
Тон: {tone}
Язык: {language}
Избегать: {avoid}

Сегодняшняя рубрика: {rubric}
{topic_line}
Темы, которые уже были (не повторяй их и не делай слишком похожие):
{history}

Сделай один пост. Верни JSON такого вида:
{{
  "topic": "короткое название темы (до 80 символов)",
  "cover": {{"title": "цепляющий заголовок обложки, до 60 символов", "subtitle": "подзаголовок-обещание, до 90 символов"}},
  "slides": [
    {{"title": "заголовок слайда, до 45 символов", "text": "текст слайда, 120–320 символов"}}
  ],
  "instagram_caption": "подпись к карусели: 400–1200 символов, абзацы через \\n\\n, в конце вопрос к аудитории. БЕЗ хэштегов",
  "hashtags": ["хэштег1", "хэштег2"],
  "threads_text": "самостоятельный пост для Threads, до 450 символов, разговорный, можно 1 хэштег в конце"
}}

Требования:
- В "slides" ровно {n_slides} элементов. Каждый слайд — одна законченная мысль, конкретика, примеры.
- В текстах слайдов НЕ используй эмодзи. Списки внутри слайда — с новой строки, начиная с "• ".
- "hashtags": ровно {n_hashtags} штук, без символа #, без пробелов.
- "threads_text" должен быть понятен без карусели.
"""


# Запрос к ИИ — строка или список частей: ("text", str) и ("image", bytes JPEG)
Prompt = str | list[tuple[str, object]]


def _parts_openai(prompt: Prompt):
    if isinstance(prompt, str):
        return prompt
    out = []
    for kind, value in prompt:
        if kind == "image":
            url = "data:image/jpeg;base64," + base64.b64encode(value).decode()
            out.append({"type": "image_url", "image_url": {"url": url}})
        else:
            out.append({"type": "text", "text": str(value)})
    return out


def _parts_anthropic(prompt: Prompt):
    if isinstance(prompt, str):
        return prompt
    out = []
    for kind, value in prompt:
        if kind == "image":
            out.append({"type": "image", "source": {
                "type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(value).decode()}})
        else:
            out.append({"type": "text", "text": str(value)})
    return out


class LLMError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _call_anthropic(system: str, prompt: Prompt, model: str) -> str:
    key = env("ANTHROPIC_API_KEY", required=True)
    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": model,
            "max_tokens": 4000,
            "system": system,
            "messages": [{"role": "user", "content": _parts_anthropic(prompt)}],
        },
        timeout=180,
    )
    if r.status_code != 200:
        raise LLMError(f"Anthropic API {r.status_code}: {r.text[:500]}", r.status_code)
    data = r.json()
    return "".join(block.get("text", "") for block in data.get("content", []))


def _call_openai_compatible(system: str, prompt: Prompt, model: str, base: str, key: str, json_mode: bool) -> str:
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": _parts_openai(prompt)},
        ],
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    r = requests.post(
        f"{base.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json=body,
        timeout=180,
    )
    if r.status_code != 200:
        raise LLMError(f"{base} {r.status_code}: {r.text[:500]}", r.status_code)
    return r.json()["choices"][0]["message"]["content"] or ""


GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"
DEFAULT_MODELS = {"gemini": "gemini-3.5-flash", "anthropic": "claude-sonnet-5-5"}


def _provider(cfg: dict) -> str:
    p = env("LLM_PROVIDER") or (cfg.get("ai") or {}).get("provider")
    if p:
        return p.lower()
    if env("GEMINI_API_KEY"):
        return "gemini"
    if env("ANTHROPIC_API_KEY"):
        return "anthropic"
    return "openai" if env("OPENAI_API_KEY") else "gemini"


def complete_json(cfg: dict, system: str, prompt: Prompt) -> dict:
    """Запрос к ИИ (можно с картинками), ответ — JSON-объект."""
    return _extract_json(_complete(system, prompt, cfg))


def _complete(system: str, prompt: Prompt, cfg: dict) -> str:
    ai = cfg.get("ai") or {}
    provider = _provider(cfg)
    model = env("LLM_MODEL") or ai.get("model") or DEFAULT_MODELS.get(provider)
    models = [model] + [m for m in (ai.get("fallback_models") or []) if m and m != model]
    if provider not in ("gemini", "anthropic", "openai"):
        raise LLMError(f"неизвестный провайдер ИИ: {provider}")
    if provider == "openai" and not model:
        raise LLMError("для provider: openai укажите ai.model в config.yaml")

    last: LLMError | None = None
    for m in models:
        try:
            if provider == "anthropic":
                return _call_anthropic(system, prompt, m)
            if provider == "gemini":
                return _call_openai_compatible(
                    system, prompt, m, GEMINI_BASE, env("GEMINI_API_KEY", required=True), json_mode=False
                )
            base = env("OPENAI_BASE_URL") or ai.get("base_url") or "https://api.openai.com/v1"
            return _call_openai_compatible(system, prompt, m, base, env("OPENAI_API_KEY", required=True), json_mode=True)
        except LLMError as e:
            last = e
            # лимит, модель не найдена или сервис перегружен — пробуем запасную модель
            if e.status in (404, 429, 500, 503) and m != models[-1]:
                print(f"[llm] модель {m} недоступна ({e.status}), пробую следующую…")
                continue
            raise
    raise last or LLMError("ИИ не ответил")


def _extract_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("в ответе нет JSON")
    return json.loads(text[start : end + 1])


EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F900-\U0001F9FF\U00002B00-\U00002BFF️‍]+"
)


def _validate(data: dict, n_slides: int) -> dict:
    for key in ("topic", "cover", "slides", "instagram_caption", "hashtags", "threads_text"):
        if key not in data:
            raise ValueError(f"нет поля {key}")
    slides = data["slides"]
    if not isinstance(slides, list) or len(slides) < 2:
        raise ValueError("слишком мало слайдов")
    data["slides"] = [
        {"title": EMOJI_RE.sub("", s.get("title", "")).strip(), "text": EMOJI_RE.sub("", s.get("text", "")).strip()}
        for s in slides[:n_slides]
    ]
    data["cover"] = {
        "title": EMOJI_RE.sub("", data["cover"].get("title", "")).strip(),
        "subtitle": EMOJI_RE.sub("", data["cover"].get("subtitle", "")).strip(),
    }
    data["hashtags"] = [re.sub(r"[\s#]+", "", str(h)) for h in data["hashtags"] if str(h).strip()]
    data["threads_text"] = shorten(data["threads_text"].strip(), 500)
    return data


def shorten(text: str, limit: int) -> str:
    """Обрезает по границе предложения/слова, чтобы уложиться в лимит символов."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    for sep in (". ", "! ", "? ", "\n"):
        idx = cut.rfind(sep)
        if idx > limit * 0.6:
            return cut[: idx + 1].strip()
    return cut[: cut.rfind(" ")].rstrip(",;:—- ") + "…"


def generate_post(cfg: dict, rubric: str, past_topics: list[str], forced_topic: str | None = None) -> dict:
    blog, car = cfg["blog"], cfg["carousel"]
    n_slides = int(car.get("content_slides", 6))
    prompt = PROMPT.format(
        niche=blog["niche"],
        audience=blog["audience"],
        tone=blog["tone"],
        language=blog.get("language", "русский"),
        avoid=blog.get("avoid", "—"),
        rubric="— (тема задана автором блога, рубрику не учитывай)" if forced_topic else rubric,
        topic_line=(
            f"Тема поста задана автором блога: «{forced_topic}».\n"
            "Пиши строго про эту тему в её прямом смысле. НЕ подгоняй её под нишу блога и не переводи разговор "
            "на другую область (игры, геймдев и т.п.), если этого нет в самой теме: ниша и аудитория выше — "
            "только для тона и подачи. Если тема про свежие события, а точных фактов ты не знаешь — пиши общие "
            "полезные сведения без выдуманных цифр и дат.\n"
        ) if forced_topic else "Тему выбери сам в рамках рубрики.\n",
        history="\n".join(f"- {t}" for t in past_topics) or "- (пока ничего)",
        n_slides=n_slides,
        n_hashtags=int(car.get("hashtags", 8)),
    )
    return _generate(cfg, prompt, n_slides)


def _generate(cfg: dict, prompt: str, n_slides: int) -> dict:
    last_error: Exception | None = None
    for attempt in range(3):
        raw = _complete(SYSTEM, prompt, cfg)
        try:
            return _validate(_extract_json(raw), n_slides)
        except (ValueError, json.JSONDecodeError, AttributeError, TypeError) as e:
            last_error = e
            print(f"[llm] попытка {attempt + 1}: некорректный ответ ({e}), повторяю…")
    raise LLMError(f"ИИ трижды вернул некорректный ответ: {last_error}")


ARTICLE_PROMPT = """Блог: {niche}
Аудитория: {audience}
Тон: {tone}
Язык поста: {language} (если статья на другом языке — переведи)
Избегать: {avoid}

Сделай пост-новость по статье ниже: перескажи главное своими словами, объясни, почему это важно,
и дай контекст. Пиши о самой новости — не подгоняй её под тематику блога, если в статье нет такой связи. Используй ТОЛЬКО факты, цифры, имена и цитаты из статьи —
ничего не додумывай. Если чего-то в статье нет, просто не упоминай это.
{note_line}
Источник: {site}
Заголовок статьи: {title}
Дата статьи: {date}
--- ТЕКСТ СТАТЬИ ---
{text}
--- КОНЕЦ СТАТЬИ ---

Темы, которые уже были (не делай заголовок слово в слово как у них):
{history}

Верни JSON такого вида:
{{
  "topic": "короткое название новости (до 80 символов)",
  "cover": {{"title": "цепляющий заголовок новости, до 60 символов", "subtitle": "суть в одной фразе, до 90 символов"}},
  "slides": [
    {{"title": "заголовок слайда, до 45 символов", "text": "текст слайда, 120–320 символов"}}
  ],
  "instagram_caption": "подпись к карусели: 400–1200 символов, абзацы через \\n\\n, в конце вопрос к аудитории. БЕЗ хэштегов и БЕЗ ссылок",
  "hashtags": ["хэштег1", "хэштег2"],
  "threads_text": "самостоятельный пост для Threads о новости, до 450 символов, разговорный, можно 1 хэштег в конце"
}}

Требования:
- В "slides" ровно {n_slides} элементов: что случилось → подробности → контекст → почему это важно → что дальше.
- В текстах слайдов НЕ используй эмодзи. Списки внутри слайда — с новой строки, начиная с "• ".
- "hashtags": ровно {n_hashtags} штук, без символа #, без пробелов.
- "threads_text" должен быть понятен без карусели.
"""


def generate_from_article(cfg: dict, article: dict, past_topics: list[str], note: str | None = None) -> dict:
    blog, car = cfg["blog"], cfg["carousel"]
    n_slides = int(car.get("content_slides", 6))
    prompt = ARTICLE_PROMPT.format(
        niche=blog["niche"],
        audience=blog["audience"],
        tone=blog["tone"],
        language=blog.get("language", "русский"),
        avoid=blog.get("avoid", "—"),
        note_line=f"Пожелание автора блога к посту: {note}\n" if note else "",
        site=article.get("site") or "текст прислан автором",
        title=article.get("title") or "—",
        date=article.get("date") or "не указана",
        text=article["text"],
        history="\n".join(f"- {t}" for t in past_topics[-15:]) or "- (пока ничего)",
        n_slides=n_slides,
        n_hashtags=int(car.get("hashtags", 8)),
    )
    post = _generate(cfg, prompt, n_slides)
    if article.get("site"):
        post["source_name"] = article["site"]
    if article.get("url"):
        post["source_url"] = article["url"]
    return post
