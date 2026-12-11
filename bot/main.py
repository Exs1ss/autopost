"""Точка входа: сгенерировать пост, нарисовать карусель, опубликовать в Instagram и Threads.

Примеры:
    python -m bot.main --dry-run          # только сгенерировать и нарисовать (ничего не публикует)
    python -m bot.main                    # опубликовать, если по расписанию пора
    python -m bot.main --force            # опубликовать прямо сейчас, не глядя на расписание
    python -m bot.main --force --only threads
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from . import history, notify, schedule
from .config import ROOT, env, load_config, load_dotenv
from .hosting import git_commit_push
from .pipeline import build_caption, make_post, pick_rubric_and_topic, publish, slugify  # noqa: F401
from .pipeline import done_with_queue as pipeline_done_with_queue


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
    scheduled = False
    if args.force:
        slot = f"manual {now.strftime('%Y-%m-%d %H:%M')}"
    elif not args.dry_run:
        if (cfg.get("schedule") or {}).get("enabled", True) is False:
            print("Автопостинг по графику на паузе (schedule.enabled: false).")
            return 0
        enabled = {p for p, on in (("instagram", do_ig), ("threads", do_th)) if on}
        slot, todo = schedule.due_slot(cfg, now, entries, enabled)
        if not slot:
            nxt = schedule.next_slot(cfg, now)
            print("Сейчас не время публикации." + (f" Следующая: {nxt.strftime('%d.%m %H:%M')}" if nxt else ""))
            return 0
        do_ig, do_th = "instagram" in todo, "threads" in todo
        scheduled = True
        print(f"Слот {slot}: публикую в {', '.join(sorted(todo))}")

    # 1–2. Текст и слайды
    try:
        draft = make_post(cfg, entries, now, topic=args.topic)
    except Exception as e:
        if scheduled:
            notify.send_text(f"⚠️ Не получилось подготовить пост по графику ({slot}):\n{e}")
        raise

    if args.dry_run:
        print("\n--- Подпись Instagram ---\n" + draft["caption"])
        print("\n--- Threads ---\n" + draft["threads_text"])
        print("\nDry-run: ничего не опубликовано.")
        return 0

    # 3–4. Публикация
    result, errors = publish(cfg, draft, do_ig, do_th, now, slot)
    entries.append(result)
    history.save(entries)
    queue_cfg = pipeline_done_with_queue(draft, result)
    if draft.get("warning"):
        notify.send_text("⚠️ " + draft["warning"])

    removed = history.cleanup_media(now.date(), int(cfg.get("keep_media_days", 21)))
    if env("GITHUB_ACTIONS") == "true":
        git_commit_push([history.HISTORY, ROOT / "media"] + ([queue_cfg] if queue_cfg else []),
                        f"history: {today} {draft['post']['topic']}")
    if removed:
        print(f"Удалено старых папок с картинками: {len(removed)}")

    notify.published(result, errors, scheduled=scheduled)

    if errors:
        print("\nОшибки:\n- " + "\n- ".join(errors), file=sys.stderr)
        return 1
    print("\nГотово ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
