"""Делает картинки доступными по публичной ссылке — Meta скачивает их сама по URL.

Варианты (на сервере выберите один в .env):
1. MEDIA_BASE_URL=https://ваш-домен — картинки раздаёт сам бот (python -m bot.server, порт MEDIA_PORT),
   а HTTPS даёт Caddy из docker-compose. Ссылки: https://ваш-домен/media/...
2. MEDIA_GITHUB_REPO=owner/repo + GH_PAT — картинки загружаются в ПУБЛИЧНЫЙ репозиторий GitHub через API,
   ссылки вида https://raw.githubusercontent.com/<repo>/<commit>/<путь>. Домен не нужен.
3. В GitHub Actions — коммит в текущий репозиторий (как в исходной версии).
"""
from __future__ import annotations

import base64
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


def github_upload(files: list[Path], message: str) -> list[str]:
    """Загружает файлы в репозиторий через GitHub API (git на сервере не нужен). Возвращает raw-ссылки."""
    repo = env("MEDIA_GITHUB_REPO", required=True)
    token = env("GH_PAT", required=True)
    branch = env("MEDIA_GITHUB_BRANCH", "main")
    prefix = env("MEDIA_GITHUB_PATH", "server-media").strip("/")
    api = f"https://api.github.com/repos/{repo}/contents"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    urls = []
    for f in files:
        path = f"{prefix}/{f.relative_to(ROOT / 'media').as_posix()}" if prefix else f.relative_to(ROOT).as_posix()
        body = {"message": message, "branch": branch, "content": base64.b64encode(f.read_bytes()).decode()}
        old = requests.get(f"{api}/{path}", headers=headers, params={"ref": branch}, timeout=60)
        if old.status_code == 200:
            body["sha"] = old.json()["sha"]
        r = requests.put(f"{api}/{path}", headers=headers, json=body, timeout=120)
        if r.status_code not in (200, 201):
            raise RuntimeError(f"GitHub не принял {path}: HTTP {r.status_code} {r.text[:300]}")
        sha = r.json()["commit"]["sha"]
        urls.append(f"https://raw.githubusercontent.com/{repo}/{sha}/{path}")
    return urls


def publish_media(files: list[Path], message: str) -> list[str]:
    rel = [p.relative_to(ROOT).as_posix() for p in files]
    base = env("MEDIA_BASE_URL")
    if base:
        urls = [f"{base.rstrip('/')}/{r}" for r in rel]
    elif env("MEDIA_GITHUB_REPO"):
        urls = github_upload(files, message)
    elif env("GITHUB_ACTIONS") == "true":
        repo = env("GITHUB_REPOSITORY", required=True)
        sha = git_commit_push(files, message)
        urls = [f"https://raw.githubusercontent.com/{repo}/{sha}/{r}" for r in rel]
    else:
        raise SystemExit(
            "Не знаю, где разместить картинки: задайте в .env MEDIA_BASE_URL или MEDIA_GITHUB_REPO (см. README → «Сервер»). "
            "Для проверки без публикации используйте --dry-run."
        )
    _wait_public(urls)
    return urls
