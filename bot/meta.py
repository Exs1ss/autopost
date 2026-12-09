"""Клиенты официальных API: Instagram (Content Publishing) и Threads."""
from __future__ import annotations

import time

import requests


class MetaAPIError(RuntimeError):
    pass


class _Client:
    name = "meta"

    def __init__(self, token: str, base_url: str, user_id: str | None = None, poll_interval: float = 5, poll_timeout: float = 300):
        self.token = token
        self.base = base_url.rstrip("/")
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout
        self.user_id = user_id or self._resolve_user_id()

    # --- HTTP ---
    def _request(self, method: str, path: str, **params) -> dict:
        params["access_token"] = self.token
        url = f"{self.base}/{path.lstrip('/')}"
        for attempt in range(3):
            try:
                if method == "GET":
                    r = requests.get(url, params=params, timeout=60)
                else:
                    r = requests.post(url, data=params, timeout=60)
            except requests.RequestException as e:
                if attempt == 2:
                    raise MetaAPIError(f"{self.name}: сеть недоступна: {e}") from e
                time.sleep(5 * (attempt + 1))
                continue
            try:
                data = r.json()
            except ValueError:
                data = {"raw": r.text[:300]}
            if r.status_code >= 500 and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code != 200 or "error" in data:
                err = data.get("error", data)
                msg = err.get("error_user_msg") or err.get("message") if isinstance(err, dict) else err
                raise MetaAPIError(f"{self.name} {method} {path}: HTTP {r.status_code}: {msg} | {err}")
            return data
        raise MetaAPIError(f"{self.name}: не удалось выполнить запрос {path}")

    def _resolve_user_id(self) -> str:
        raise NotImplementedError

    def me(self) -> dict:
        raise NotImplementedError


class InstagramClient(_Client):
    """Instagram API with Instagram Login (graph.instagram.com) или with Facebook Login (graph.facebook.com)."""

    name = "instagram"

    def _resolve_user_id(self) -> str:
        data = self._request("GET", "me", fields="user_id,id,username")
        return str(data.get("user_id") or data["id"])

    def me(self) -> dict:
        return self._request("GET", "me", fields="user_id,id,username")

    def create_carousel_item(self, image_url: str) -> str:
        return self._request("POST", f"{self.user_id}/media", image_url=image_url, is_carousel_item="true")["id"]

    def create_carousel(self, children: list[str], caption: str, ai_label: bool = False) -> str:
        params = {"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption}
        if ai_label:
            params["is_ai_generated"] = "true"
        return self._request("POST", f"{self.user_id}/media", **params)["id"]

    def wait_ready(self, container_id: str) -> None:
        deadline = time.time() + self.poll_timeout
        while True:
            status = self._request("GET", container_id, fields="status_code,status").get("status_code")
            if status in ("FINISHED", "PUBLISHED"):
                return
            if status in ("ERROR", "EXPIRED"):
                info = self._request("GET", container_id, fields="status")
                raise MetaAPIError(f"instagram: контейнер {container_id} в статусе {status}: {info.get('status')}")
            if time.time() > deadline:
                raise MetaAPIError(f"instagram: контейнер {container_id} не обработан за {self.poll_timeout} с")
            time.sleep(self.poll_interval)

    def publish(self, container_id: str) -> str:
        return self._request("POST", f"{self.user_id}/media_publish", creation_id=container_id)["id"]

    def permalink(self, media_id: str) -> str | None:
        try:
            return self._request("GET", media_id, fields="permalink").get("permalink")
        except MetaAPIError:
            return None

    def post_carousel(self, image_urls: list[str], caption: str, ai_label: bool = False) -> dict:
        if not 2 <= len(image_urls) <= 10:
            raise MetaAPIError(f"instagram: в карусели должно быть 2–10 картинок, а не {len(image_urls)}")
        children = []
        for url in image_urls:
            cid = self.create_carousel_item(url)
            children.append(cid)
        for cid in children:
            self.wait_ready(cid)
        parent = self.create_carousel(children, caption, ai_label)
        self.wait_ready(parent)
        media_id = self.publish(parent)
        return {"id": media_id, "permalink": self.permalink(media_id)}


class ThreadsClient(_Client):
    name = "threads"

    def _resolve_user_id(self) -> str:
        return str(self._request("GET", "me", fields="id,username")["id"])

    def me(self) -> dict:
        return self._request("GET", "me", fields="id,username")

    def _create(self, **params) -> str:
        return self._request("POST", f"{self.user_id}/threads", **params)["id"]

    def wait_ready(self, container_id: str) -> None:
        deadline = time.time() + self.poll_timeout
        while True:
            data = self._request("GET", container_id, fields="status,error_message")
            status = data.get("status")
            if status in ("FINISHED", "PUBLISHED"):
                return
            if status in ("ERROR", "EXPIRED"):
                raise MetaAPIError(f"threads: контейнер {container_id} в статусе {status}: {data.get('error_message')}")
            if time.time() > deadline:
                raise MetaAPIError(f"threads: контейнер {container_id} не обработан за {self.poll_timeout} с")
            time.sleep(self.poll_interval)

    def publish(self, container_id: str) -> str:
        return self._request("POST", f"{self.user_id}/threads_publish", creation_id=container_id)["id"]

    def permalink(self, media_id: str) -> str | None:
        try:
            return self._request("GET", media_id, fields="permalink").get("permalink")
        except MetaAPIError:
            return None

    def post(self, text: str, image_urls: list[str] | None = None, ai_label: bool = False) -> dict:
        image_urls = image_urls or []
        extra = {"is_made_with_ai": "true"} if ai_label else {}
        if not image_urls:
            cid = self._create(media_type="TEXT", text=text, **extra)
        elif len(image_urls) == 1:
            cid = self._create(media_type="IMAGE", image_url=image_urls[0], text=text, **extra)
        else:
            children = [self._create(media_type="IMAGE", image_url=u, is_carousel_item="true") for u in image_urls[:20]]
            for c in children:
                self.wait_ready(c)
            cid = self._create(media_type="CAROUSEL", children=",".join(children), text=text, **extra)
        self.wait_ready(cid)
        media_id = self.publish(cid)
        return {"id": media_id, "permalink": self.permalink(media_id)}
