"""Общие шаги: сделать пост (текст + слайды) и опубликовать его.

Используются и публикацией по графику (bot.main), и Telegram-ботом (bot.tgbot).
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path

from . import article as A
from .config import ROOT, env
from .hosting import publish_media
from .llm import generate_from_article, generate_post, shorten
from .meta import InstagramClient, MetaAPIError, ThreadsClient
from .slides import render_carousel


def slugify(text: str) -> str:
    table = str.maketrans(
        "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
        "abvgdeejziiklmnoprstufhccss_y_eua",
    )
    s = text.lower().translate(table)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s[:40] or "post"


def build_caption(post: dict) -> str:
    tags = " ".join(f"#{t}" for t in post["hashtags"][:30])
    caption = post["instagram_caption"].strip()
    if post.get("source_name"):
        caption += f"\n\nИсточник: {post['source_name']}"
    full = f"{caption}\n\n{tags}" if tags else caption
    return shorten(full, 2200) if len(full) > 2200 else full


def _published(e: dict) -> bool:
    return bool(e.get("instagram") or e.get("threads"))


def queue_url(item: str | None) -> str | None:
    """Если пункт очереди — ссылка (возможно, с пожеланием после неё), возвращает её."""
    url = A.find_url(item or "")
    return url if url and (item or "").strip().startswith(url[:8]) else None


def pick_rubric_and_topic(cfg: dict, entries: list[dict]) -> tuple[str, str | None]:
    rubrics = cfg["blog"].get("rubrics") or ["Полезный пост"]
    rubric = rubrics[len(entries) % len(rubrics)]
    used = {e.get("topic", "").lower() for e in entries}
    for t in cfg["blog"].get("topic_queue") or []:
        t = str(t)
        url = queue_url(t)
        if url:
            # ссылку считаем использованной, только если по ней действительно вышел пост-новость
            if any(e.get("source") == url and _published(e) for e in entries):
                continue
            return rubric, t
        if t.lower() not in used and not any(e.get("forced_topic") == t and _published(e) for e in entries):
            return rubric, t
    return rubric, None


def remove_from_queue(item: str) -> Path | None:
    """Убирает опубликованную тему из очереди в config.yaml (комментарии сохраняются)."""
    import os

    from ruamel.yaml import YAML

    path = Path(os.environ.get("BOT_CONFIG") or ROOT / "config.yaml")
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    c = y.load(path.read_text(encoding="utf-8"))
    q = (c.get("blog") or {}).get("topic_queue")
    if not q or item not in q:
        return None
    q.remove(item)
    with open(path, "w", encoding="utf-8") as f:
        y.dump(c, f)
    print(f"Тема убрана из очереди: {item}")
    return path


def done_with_queue(draft: dict, result: dict) -> Path | None:
    """После публикации: если пост был по теме из очереди — убрать её оттуда."""
    item = draft.get("queue_item")
    if item and _published(result):
        try:
            return remove_from_queue(item)
        except Exception as e:  # noqa: BLE001 — очередь не повод ронять публикацию
            print(f"Не удалось убрать тему из очереди: {e}", file=sys.stderr)
    return None


def past_topics(cfg: dict, entries: list[dict]) -> list[str]:
    return [e["topic"] for e in entries if e.get("topic")][-int(cfg.get("avoid_repeat_last", 40)) :]


def make_post(
    cfg: dict,
    entries: list[dict],
    now: datetime,
    topic: str | None = None,
    article: dict | None = None,
    note: str | None = None,
) -> dict:
    """Генерирует текст, рисует слайды. Возвращает черновик (dict), пригодный для JSON."""
    past = past_topics(cfg, entries)
    queue_item = None
    warning = None
    if not article:
        rubric, queued = pick_rubric_and_topic(cfg, entries)
        if not topic and queued:
            queue_item = queued
        forced = topic or queued
        url = queue_url(forced)
        if url:  # в очереди или в /post — ссылка: делаем пост по статье, а не по тексту ссылки
            print(f"[1/4] Тема — ссылка, скачиваю статью: {url}")
            try:
                article = A.fetch(url)
                extra = forced.replace(url, " ").strip(" \n-—:")
                note = "\n".join(x for x in (note, extra) if x) or None
            except A.ArticleError as e:
                if not queue_item:
                    raise
                # ссылка из очереди не открылась: пост на свободную тему, ссылка остаётся в очереди
                warning = f"Ссылку из очереди не удалось открыть ({e}). Пост сделан на свою тему, ссылка осталась в очереди: {url}"
                print(warning, file=sys.stderr)
                queue_item = forced = None
    if article:
        rubric, forced = "Новость", queue_item
        print(f"[1/4] Генерирую пост по статье: {article.get('url')}")
        post = generate_from_article(cfg, article, past, note)
    else:
        print(f"[1/4] Генерирую пост. Рубрика: {rubric}" + (f" | тема: {forced}" if forced else ""))
        post = generate_post(cfg, rubric, past, forced)
    print(f"      Тема: {post['topic']}")

    base = f"{now.date().isoformat()}-{now.strftime('%H%M%S')}-{slugify(post['topic'])}"
    out_dir, n = ROOT / "media" / base, 2
    while out_dir.exists():
        out_dir, n = ROOT / "media" / f"{base}-{n}", n + 1
    slides = render_carousel(post, cfg, out_dir)
    caption = build_caption(post)
    (out_dir / "post.json").write_text(
        json.dumps({**post, "rubric": rubric, "instagram_caption_full": caption}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[2/4] Нарисовано слайдов: {len(slides)} -> {out_dir.relative_to(ROOT).as_posix()}")
    return {
        "post": post,
        "rubric": rubric,
        "forced_topic": forced,
        "caption": caption,
        "threads_text": post["threads_text"],
        "folder": out_dir.relative_to(ROOT).as_posix(),
        "slides": [p.relative_to(ROOT).as_posix() for p in slides],
        "source": (article or {}).get("url"),
        "queue_item": queue_item,
        "warning": warning,
    }


def publish(cfg: dict, draft: dict, do_ig: bool, do_th: bool, now: datetime, slot: str) -> tuple[dict, list[str]]:
    """Публикует черновик. Возвращает (запись для истории, список ошибок)."""
    pub = cfg.get("publish", {})
    ai_label = bool(pub.get("label_ai_generated", False))
    mode = pub.get("threads_mode", "text")
    slides = [ROOT / p for p in draft["slides"]]
    post = draft["post"]

    need_media = do_ig or (do_th and mode in ("carousel", "cover"))
    urls: list[str] = []
    if need_media:
        print("[3/4] Выкладываю картинки по публичным ссылкам…")
        urls = publish_media(slides, f"media: {post['topic']}")
    else:
        print("[3/4] Картинки не нужны (только текст в Threads).")

    result: dict = {
        "date": now.date().isoformat(),
        "slot": slot,
        "time": now.strftime("%H:%M"),
        "topic": post["topic"],
        "rubric": draft.get("rubric"),
        "forced_topic": draft.get("forced_topic"),
        "folder": draft["folder"],
    }
    if draft.get("source"):
        result["source"] = draft["source"]
    errors: list[str] = []

    if do_ig:
        try:
            ig = InstagramClient(
                env("IG_ACCESS_TOKEN", required=True),
                f"https://{env('IG_API_HOST', 'graph.instagram.com')}/{env('IG_API_VERSION', 'v25.0')}",
                env("IG_USER_ID"),
            )
            result["instagram"] = ig.post_carousel(urls, draft["caption"], ai_label)
            print(f"[4/4] Instagram ✓ {result['instagram'].get('permalink') or result['instagram']['id']}")
        except (MetaAPIError, SystemExit) as e:
            errors.append(f"Instagram: {e}")
            result["instagram_error"] = str(e)
            print(f"[4/4] Instagram ✗ {e}", file=sys.stderr)

    if do_th:
        try:
            th = ThreadsClient(
                env("THREADS_ACCESS_TOKEN", required=True),
                f"https://{env('THREADS_API_HOST', 'graph.threads.net')}/v1.0",
                env("THREADS_USER_ID"),
            )
            images = urls if mode == "carousel" else (urls[:1] if mode == "cover" else [])
            result["threads"] = th.post(draft["threads_text"], images, ai_label)
            print(f"[4/4] Threads ✓ {result['threads'].get('permalink') or result['threads']['id']}")
        except (MetaAPIError, SystemExit) as e:
            errors.append(f"Threads: {e}")
            result["threads_error"] = str(e)
            print(f"[4/4] Threads ✗ {e}", file=sys.stderr)

    result["ok"] = not errors
    return result, errors


def slide_paths(draft: dict) -> list[Path]:
    return [ROOT / p for p in draft["slides"]]
