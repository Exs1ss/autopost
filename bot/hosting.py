"""Делает картинки доступными по публичной ссылке — Meta скачивает их сама по URL.

Варианты:
1. GitHub Actions (по умолчанию): картинки коммитятся в репозиторий, ссылки вида
   https://raw.githubusercontent.com/<owner>/<repo>/<commit>/media/...  (репозиторий должен быть публичным).
2. Свой хостинг: задайте MEDIA_BASE_URL — бот подставит его перед относительным путём файла
   (файлы туда выкладываете сами, например синхронизацией папки media/).
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

import requests

from .config import ROOT, env


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()


def git_commit_push(paths: list[Path], message: str) -> str:
    """Коммитит файлы и пушит; возвращает SHA коммита."""
    rel = [str(p.relative_to(ROOT)) for p in paths]
    _git("add", "-A", "--", *rel)
    if _git("diff", "--cached", "--name-only"):
        _git("commit", "-m", message)
    for attempt in range(3):
        try:
            _git("push")
            break
        except subprocess.CalledProcessError:
            if attempt == 2:
                raise
            _git("pull", "--rebase")
    return _git("rev-parse", "HEAD")


def _wait_public(urls: list[str], timeout: int = 120) -> None:
    deadline = time.time() + timeout
    for url in urls:
        while True:
            try:
                r = requests.head(url, timeout=20, allow_redirects=True)
                if r.status_code == 200:
                    break
            except requests.RequestException:
                pass
            if time.time() > deadline:
                raise RuntimeError(
                    f"Картинка недоступна по ссылке {url}. Если это GitHub — проверьте, что репозиторий публичный."
                )
            time.sleep(4)


def publish_media(files: list[Path], message: str) -> list[str]:
    rel = [p.relative_to(ROOT).as_posix() for p in files]
    base = env("MEDIA_BASE_URL")
    if base:
        urls = [f"{base.rstrip('/')}/{r}" for r in rel]
    elif env("GITHUB_ACTIONS") == "true":
        repo = env("GITHUB_REPOSITORY", required=True)
        sha = git_commit_push(files, message)
        urls = [f"https://raw.githubusercontent.com/{repo}/{sha}/{r}" for r in rel]
    else:
        raise SystemExit(
            "Не знаю, где разместить картинки. Запускайте через GitHub Actions или задайте MEDIA_BASE_URL. "
            "Для проверки без публикации используйте --dry-run."
        )
    _wait_public(urls)
    return urls
