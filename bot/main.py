"""Точка входа: сгенерировать пост, нарисовать карусель, опубликовать в Instagram и Threads.

Примеры:
    python -m bot.main --dry-run          # только сгенерировать и нарисовать (ничего не публикует)
    python -m bot.main                    # опубликовать, если по расписанию пора
    python -m bot.main --force            # опубликовать прямо сейчас, не глядя на расписание
    python -m bot.main --force --only threads
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from . import history, schedule
from .config import ROOT, env, load_config, load_dotenv
from .hosting import git_commit_push, publish_media
from .llm import generate_post, shorten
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
    full = f"{caption}\n\n{tags}" if tags else caption
    return shorten(full, 2200) if len(full) > 2200 else full


def pick_rubric_and_topic(cfg: dict, entries: list[dict]) -> tuple[str, str | None]:
    rubrics = cfg["blog"].get("rubrics") or ["Полезный пост"]
    rubric = rubrics[len(entries) % len(rubrics)]
    used = {e.get("topic", "").lower() for e in entries}
    for t in cfg["blog"].get("topic_queue") or []:
        if t.lower() not in used and not any(e.get("forced_topic") == t for e in entries):
            return rubric, t
    return rubric, None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Автопостинг в Instagram и Threads")
    ap.add_argument("--dry-run", action="store_true", help="сгенерировать и нарисовать, но не публиковать")
    ap.add_argument("--only", choices=["instagram", "threads"], help="публиковать только в одну соцсеть")
    ap.add_argument("--force", action="store_true", help="опубликовать сейчас, не глядя на расписание")
    ap.add_argument("--topic", help="задать тему вручную")
    args = ap.parse_args(argv)

    load_dotenv()
    cfg = load_config()
    tz = ZoneInfo(cfg.get("timezone", "UTC"))
    now = datetime.now(tz)
    today = now.date().isoformat()
    entries = history.load()

    pub = cfg.get("publish", {})
    do_ig = pub.get("instagram", True) and args.only in (None, "instagram")
    do_th = pub.get("threads", True) and args.only in (None, "threads")

    # Расписание и защита от дублей
    slot = None
    if args.force:
        slot = f"manual {now.strftime('%Y-%m-%d %H:%M')}"
    elif not args.dry_run:
        enabled = {p for p, on in (("instagram", do_ig), ("threads", do_th)) if on}
        slot, todo = schedule.due_slot(cfg, now, entries, enabled)
        if not slot:
            nxt = schedule.next_slot(cfg, now)
            print("Сейчас не время публикации." + (f" Следующая: {nxt.strftime('%d.%m %H:%M')}" if nxt else ""))
            return 0
        do_ig, do_th = "instagram" in todo, "threads" in todo
        print(f"Слот {slot}: публикую в {', '.join(sorted(todo))}")
    ai_label = bool(pub.get("label_ai_generated", False))

    # 1. Контент
    rubric, queued_topic = pick_rubric_and_topic(cfg, entries)
    forced = args.topic or queued_topic
    past = [e["topic"] for e in entries if e.get("topic")][-int(cfg.get("avoid_repeat_last", 40)) :]
    print(f"[1/4] Генерирую пост. Рубрика: {rubric}" + (f" | тема: {forced}" if forced else ""))
    post = generate_post(cfg, rubric, past, forced)
    print(f"      Тема: {post['topic']}")

    # 2. Слайды
    out_dir = ROOT / "media" / f"{today}-{now.strftime('%H%M')}-{slugify(post['topic'])}"
    slides = render_carousel(post, cfg, out_dir)
    caption = build_caption(post)
    (out_dir / "post.json").write_text(
        json.dumps({**post, "rubric": rubric, "instagram_caption_full": caption}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[2/4] Нарисовано слайдов: {len(slides)} → {out_dir.relative_to(ROOT)}")

    if args.dry_run:
        print("\n--- Подпись Instagram ---\n" + caption)
        print("\n--- Threads ---\n" + post["threads_text"])
        print("\nDry-run: ничего не опубликовано.")
        return 0

    # 3. Публичные ссылки на картинки
    mode = pub.get("threads_mode", "text")
    need_media = do_ig or (do_th and mode in ("carousel", "cover"))
    urls: list[str] = []
    if need_media:
        print("[3/4] Выкладываю картинки по публичным ссылкам…")
        urls = publish_media(slides, f"media: {post['topic']}")
    else:
        print("[3/4] Картинки не нужны (только текст в Threads).")

    # 4. Публикация
    result: dict = {
        "date": today,
        "slot": slot,
        "time": now.strftime("%H:%M"),
        "topic": post["topic"],
        "rubric": rubric,
        "forced_topic": forced,
        "folder": out_dir.relative_to(ROOT).as_posix(),
    }
    errors: list[str] = []

    if do_ig:
        try:
            ig = InstagramClient(
                env("IG_ACCESS_TOKEN", required=True),
                f"https://{env('IG_API_HOST', 'graph.instagram.com')}/{env('IG_API_VERSION', 'v25.0')}",
                env("IG_USER_ID"),
            )
            result["instagram"] = ig.post_carousel(urls, caption, ai_label)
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
            result["threads"] = th.post(post["threads_text"], images, ai_label)
            print(f"[4/4] Threads ✓ {result['threads'].get('permalink') or result['threads']['id']}")
        except (MetaAPIError, SystemExit) as e:
            errors.append(f"Threads: {e}")
            result["threads_error"] = str(e)
            print(f"[4/4] Threads ✗ {e}", file=sys.stderr)

    result["ok"] = not errors
    entries.append(result)
    history.save(entries)

    removed = history.cleanup_media(now.date(), int(cfg.get("keep_media_days", 21)))
    if env("GITHUB_ACTIONS") == "true":
        git_commit_push([history.HISTORY, ROOT / "media"], f"history: {today} {post['topic']}")
    if removed:
        print(f"Удалено старых папок с картинками: {len(removed)}")

    if errors:
        print("\nОшибки:\n- " + "\n- ".join(errors), file=sys.stderr)
        return 1
    print("\nГотово ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
