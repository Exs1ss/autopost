"""Смоук-тест приложения с поддельным GitHub (без сети). Запуск: xvfb-run python tests/app_smoke.py OUT_DIR"""
from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from PIL import ImageGrab  # noqa: E402

import app.autoposter_app as A  # noqa: E402
from bot.config import load_config  # noqa: E402
from bot.slides import render_carousel  # noqa: E402

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/shots")
OUT.mkdir(parents=True, exist_ok=True)


class FakeGH:
    files = {
        "config.yaml": (ROOT / "config.yaml").read_text(encoding="utf-8"),
        "state/history.json": json.dumps([
            {"date": "2026-12-07", "time": "09:07", "topic": "Почему No Man's Sky смог вернуть доверие игроков",
             "instagram": {"id": "1", "permalink": "https://instagram.com/p/x"}, "threads": {"id": "2", "permalink": "https://threads.net/x"}},
            {"date": "2026-12-08", "time": "09:37", "topic": "Как устроена монетизация гача-игр",
             "instagram": {"id": "3", "permalink": "https://instagram.com/p/y"}, "threads_error": "threads: HTTP 190 token expired"},
        ], ensure_ascii=False),
    }
    secrets = {"GEMINI_API_KEY", "IG_ACCESS_TOKEN"}
    written: dict = {}
    dispatched: list = []

    def __init__(self, token, repo):
        self.repo = repo

    def connect(self):
        return {"private": False, "default_branch": "main"}

    def read_file(self, path):
        return self.files[path], "sha1"

    def write_file(self, path, text, sha, message):
        FakeGH.written[path] = text
        FakeGH.files[path] = text
        return "sha2"

    def list_secrets(self):
        return set(FakeGH.secrets)

    def set_secret(self, name, value):
        FakeGH.secrets.add(name)

    def workflow_state(self, wf):
        return "active"

    def dispatch(self, wf, inputs):
        FakeGH.dispatched.append(inputs)
        return {"id": 42, "html_url": "https://github.com/x/y/actions/runs/42"}

    def wait_run(self, run_id, on_status=None, timeout=0):
        if on_status:
            on_status("in_progress")
        return {"id": run_id, "status": "completed", "conclusion": "success"}

    def download_artifact(self, run_id, name):
        from test_flow import FAKE_POST
        tmp = Path("/tmp/fake_art/2026-12-09-0907-x")
        files = render_carousel(FAKE_POST, load_config(), tmp)
        (tmp / "post.json").write_text(json.dumps({**FAKE_POST, "instagram_caption_full": FAKE_POST["instagram_caption"] + "\n\n#игры"}, ensure_ascii=False), encoding="utf-8")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for f in files + [tmp / "post.json"]:
                z.write(f, f"{tmp.name}/{f.name}")
        return zipfile.ZipFile(io.BytesIO(buf.getvalue()))


def shot(app, name):
    app.update()
    x, y = app.winfo_rootx(), app.winfo_rooty()
    w, h = app.winfo_width(), app.winfo_height()
    ImageGrab.grab(bbox=(x, y, x + w, y + h), xdisplay=None).save(OUT / f"{name}.png")


def main():
    with mock.patch.object(A, "GitHub", FakeGH), \
         mock.patch.object(A, "load_settings", return_value={"repo": "me/autoposter", "token": "t"}), \
         mock.patch.object(A, "save_settings"), \
         mock.patch.object(A.messagebox, "askyesno", return_value=True), \
         mock.patch.object(A.messagebox, "showwarning", side_effect=lambda *a, **k: print("WARN", a)), \
         mock.patch.object(A.messagebox, "showerror", side_effect=lambda *a, **k: print("ERROR", a)), \
         mock.patch.object(A.messagebox, "showinfo", side_effect=lambda *a, **k: print("INFO", a)):
        app = A.App()
        steps = []

        def step(fn, delay=700):
            steps.append((fn, delay))

        def run_steps(i=0):
            if i >= len(steps):
                app.destroy()
                return
            fn, delay = steps[i]
            fn()
            app.after(delay, lambda: run_steps(i + 1))

        for idx, name in enumerate(["posts", "content", "schedule", "design", "ai"]):
            step(lambda idx=idx: app.nb.select(idx))
            step(lambda name=name: shot(app, name), 200)

        # изменить настройки и сохранить
        def edit():
            app.e_time.insert(0, "18:30")
            app.add_time()
            app.v_days["sun"].set(False)
            app.apply_theme(("#0D0221", "#261447", "#FDFDFD", "#B8A9D9", "#FF2A6D"))
            app._set_text(app.t_queue, "Разбор запуска Cyberpunk 2077")
            app.save_config()
        step(edit, 1200)

        def check_saved():
            import yaml
            text = FakeGH.written["config.yaml"]
            cfg = yaml.safe_load(text)
            assert cfg["schedule"]["times"] == ["09:00", "18:30"], cfg["schedule"]
            assert "sun" not in cfg["schedule"]["days"]
            assert cfg["design"]["accent"] == "#FF2A6D"
            assert cfg["blog"]["topic_queue"] == ["Разбор запуска Cyberpunk 2077"]
            assert "# --- ИИ, который пишет посты ---" in text, "комментарии потерялись"
            assert cfg["ai"]["provider"] == "gemini"
            print("saved config OK; GH_PAT offered:", "GH_PAT" in FakeGH.secrets)
        step(check_saved, 100)
        step(lambda: (app.nb.select(2), shot(app, "schedule_after")), 300)
        step(lambda: (app.nb.select(0), app.dry_run()), 3000)

        def preview_shot():
            wins = [w for w in app.winfo_children() if isinstance(w, A.PreviewWindow)]
            assert wins, "окно предпросмотра не открылось"
            w = wins[0]
            w.update()
            x, y = w.winfo_rootx(), w.winfo_rooty()
            ImageGrab.grab(bbox=(x, y, x + w.winfo_width(), y + w.winfo_height())).save(OUT / "preview.png")
            assert FakeGH.dispatched[-1]["dry_run"] is True
            print("dry run OK")
            w.destroy()
        step(preview_shot, 300)
        step(lambda: app.publish_now(), 2500)
        step(lambda: (print("publish inputs", FakeGH.dispatched[-1]), shot(app, "after_publish")), 200)

        app.after(1500, run_steps)
        app.mainloop()
    print("SMOKE OK")


if __name__ == "__main__":
    main()
