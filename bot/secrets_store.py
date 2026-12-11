"""Где хранятся ключи и токены.

* На своём сервере — в файле .env рядом с проектом (путь можно поменять переменной ENV_FILE).
* Если запустить в GitHub Actions — в секретах репозитория (нужны GH_PAT и GITHUB_REPOSITORY).
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from .config import ROOT, env


def env_file() -> Path:
    return Path(os.environ.get("ENV_FILE") or ROOT / ".env")


class EnvFileStore:
    """Ключи в файле .env. Значение сразу попадает и в окружение текущего процесса."""

    def __init__(self, path: Path | None = None):
        self.path = path or env_file()

    def set_secret(self, name: str, value: str) -> None:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
            raise ValueError(f"недопустимое имя ключа: {name}")
        if "\n" in value or "\r" in value:
            raise ValueError("ключ не может содержать перенос строки")
        lines = self.path.read_text(encoding="utf-8").splitlines() if self.path.exists() else []
        pattern = re.compile(rf"^\s*#?\s*{name}\s*=")
        line = f"{name}={value}"
        for i, old in enumerate(lines):
            if pattern.match(old):
                lines[i] = line
                break
        else:
            lines.append(line)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # пишем во временный файл и подменяем — чтобы .env не обнулился при сбое
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".env.")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)
        os.environ[name] = value

    def list_secrets(self) -> set[str]:
        names = {k for k, v in os.environ.items() if v.strip()}
        if self.path.exists():
            for raw in self.path.read_text(encoding="utf-8").splitlines():
                key, sep, value = raw.strip().partition("=")
                if sep and not key.startswith("#") and value.strip():
                    names.add(key.strip())
        return names


def store():
    """Хранилище ключей для текущего способа запуска."""
    if env("GITHUB_ACTIONS") == "true":
        from app.github_api import GitHub

        token, repo = env("GH_PAT") or env("GH_TOKEN"), env("GITHUB_REPOSITORY")
        if not token or not repo:
            raise RuntimeError("нет секрета GH_PAT — без него ключи в GitHub не поменять.")
        return GitHub(token, repo)
    return EnvFileStore()


def set_secret(name: str, value: str) -> None:
    store().set_secret(name, value)
    os.environ[name] = value
