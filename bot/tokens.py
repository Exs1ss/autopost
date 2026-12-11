"""Работа с токенами.

    python -m bot.tokens check     # проверить токены и показать ID и имена аккаунтов
    python -m bot.tokens refresh   # продлить долгосрочные токены (живут 60 дней) и обновить секреты GitHub

Продление работает для токенов Threads и Instagram API with Instagram Login.
Новые токены записываются туда же, где лежат ключи: в .env на сервере (или в секреты GitHub в Actions).
"""
from __future__ import annotations

import subprocess
import sys

import requests

from . import secrets_store
from .config import env, load_dotenv
from .meta import InstagramClient, MetaAPIError, ThreadsClient


def _ig_base() -> str:
    return f"https://{env('IG_API_HOST', 'graph.instagram.com')}/{env('IG_API_VERSION', 'v25.0')}"


def _th_base() -> str:
    return f"https://{env('THREADS_API_HOST', 'graph.threads.net')}/v1.0"


def check() -> int:
    ok = True
    if env("IG_ACCESS_TOKEN"):
        try:
            me = InstagramClient(env("IG_ACCESS_TOKEN"), _ig_base(), env("IG_USER_ID") or "me").me()
            print(f"Instagram ✓ @{me.get('username')}  IG_USER_ID={me.get('user_id') or me.get('id')}")
        except MetaAPIError as e:
            ok = False
            print(f"Instagram ✗ {e}")
    else:
        print("Instagram — IG_ACCESS_TOKEN не задан")
    if env("THREADS_ACCESS_TOKEN"):
        try:
            me = ThreadsClient(env("THREADS_ACCESS_TOKEN"), _th_base(), "me").me()
            print(f"Threads   ✓ @{me.get('username')}  THREADS_USER_ID={me.get('id')}")
        except MetaAPIError as e:
            ok = False
            print(f"Threads   ✗ {e}")
    else:
        print("Threads — THREADS_ACCESS_TOKEN не задан")
    return 0 if ok else 1


def _refresh(url: str, grant: str, token: str) -> tuple[str, int]:
    r = requests.get(url, params={"grant_type": grant, "access_token": token}, timeout=60)
    data = r.json()
    if r.status_code != 200 or "access_token" not in data:
        raise MetaAPIError(f"HTTP {r.status_code}: {data}")
    return data["access_token"], int(data.get("expires_in", 0))


def _set_github_secret(name: str, value: str) -> bool:
    try:
        secrets_store.set_secret(name, value)
    except Exception as e:  # noqa: BLE001
        print(f"  не удалось сохранить новый {name}: {e} (токен продлён на стороне Meta, сохраните его вручную)")
        return False
    print(f"  {name} сохранён")
    return True


def refresh() -> int:
    failed = False
    host = env("IG_API_HOST", "graph.instagram.com")
    if env("IG_ACCESS_TOKEN") and host == "graph.instagram.com":
        try:
            token, ttl = _refresh(f"https://{host}/refresh_access_token", "ig_refresh_token", env("IG_ACCESS_TOKEN"))
            print(f"Instagram: токен продлён ещё на {ttl // 86400} дн.")
            _set_github_secret("IG_ACCESS_TOKEN", token)
        except (MetaAPIError, subprocess.CalledProcessError) as e:
            failed = True
            print(f"Instagram: не удалось продлить токен: {e}")
    elif env("IG_ACCESS_TOKEN"):
        print("Instagram: используется Facebook Login — автопродление не поддерживается, см. README.")

    if env("THREADS_ACCESS_TOKEN"):
        try:
            token, ttl = _refresh(
                f"https://{env('THREADS_API_HOST', 'graph.threads.net')}/refresh_access_token",
                "th_refresh_token",
                env("THREADS_ACCESS_TOKEN"),
            )
            print(f"Threads: токен продлён ещё на {ttl // 86400} дн.")
            _set_github_secret("THREADS_ACCESS_TOKEN", token)
        except (MetaAPIError, subprocess.CalledProcessError) as e:
            failed = True
            print(f"Threads: не удалось продлить токен: {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    load_dotenv()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    sys.exit({"check": check, "refresh": refresh}.get(cmd, check)())
