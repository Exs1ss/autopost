"""Скачивает статью по ссылке и достаёт из неё заголовок и основной текст."""
from __future__ import annotations

import html as html_lib
import json
import re
from urllib.parse import urlparse

import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
MAX_CHARS = 15000
MIN_CHARS = 300


class ArticleError(RuntimeError):
    pass


def find_url(text: str) -> str | None:
    m = URL_RE.search(text or "")
    return m.group(0).rstrip(").,;!?»”") if m else None


def site_name(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def _fallback(html: str) -> tuple[str, str]:
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    if m:
        title = html_lib.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
    body = re.sub(r"(?is)<(script|style|noscript|nav|footer|header|aside)[^>]*>.*?</\1>", " ", html)
    paras = re.findall(r"(?is)<p[^>]*>(.*?)</p>", body)
    text = "\n\n".join(
        t for t in (html_lib.unescape(re.sub(r"<[^>]+>", " ", p)) for p in paras) if len(t.split()) > 5
    )
    return title, re.sub(r"[ \t]+", " ", text).strip()


def fetch(url: str) -> dict:
    """→ {"url", "site", "title", "text", "date"}. Бросает ArticleError, если текст достать не удалось."""
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "ru,en;q=0.8"}, timeout=30)
    except requests.RequestException as e:
        raise ArticleError(f"не удалось открыть ссылку: {e}") from e
    if r.status_code >= 400:
        raise ArticleError(f"сайт ответил ошибкой {r.status_code} (возможно, закрыт для ботов или нужен вход)")
    if "html" not in r.headers.get("content-type", "html"):
        raise ArticleError("по ссылке не веб-страница (PDF, картинка или файл)")
    r.encoding = r.encoding if r.encoding and r.encoding.lower() != "iso-8859-1" else r.apparent_encoding
    page = r.text

    title = text = date = ""
    try:
        import trafilatura

        raw = trafilatura.extract(
            page, url=url, output_format="json", with_metadata=True, include_comments=False, include_tables=False
        )
        if raw:
            data = json.loads(raw)
            title, text, date = data.get("title") or "", data.get("text") or "", data.get("date") or ""
    except Exception as e:  # noqa: BLE001 — запасной разбор ниже
        print(f"[article] trafilatura: {e}")
    if len(text) < MIN_CHARS:
        t2, x2 = _fallback(page)
        title = title or t2
        text = x2 if len(x2) > len(text) else text
    if len(text) < MIN_CHARS:
        raise ArticleError(
            "не получилось достать текст статьи (сайт отдаёт его скриптом или закрыт пейволлом). "
            "Скопируйте текст статьи и пришлите его сообщением."
        )
    return {"url": url, "site": site_name(url), "title": title.strip(), "text": text[:MAX_CHARS], "date": date}


def from_text(text: str) -> dict:
    """Статья, присланная прямо текстом (без ссылки)."""
    first = text.strip().split("\n", 1)[0][:150]
    return {"url": None, "site": "", "title": first, "text": text.strip()[:MAX_CHARS], "date": ""}
