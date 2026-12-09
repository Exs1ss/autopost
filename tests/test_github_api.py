"""Тест клиента GitHub на поддельных ответах (без сети)."""
from __future__ import annotations

import base64
import io
import json
import sys
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nacl import encoding, public  # noqa: E402

from app.github_api import GitHub  # noqa: E402


class R:
    def __init__(self, data=None, status=200, content=b""):
        self._d, self.status_code, self.content = data, status, content
        self.text = json.dumps(data) if data is not None else ""

    def json(self):
        return self._d


def test_client():
    sk = public.PrivateKey.generate()
    pk_b64 = sk.public_key.encode(encoding.Base64Encoder()).decode()
    state = {"runs": [{"id": 1}], "put": {}}
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as z:
        z.writestr("x/post.json", "{}")

    def request(method, url, timeout=None, **kw):
        if url.endswith("/repos/me/bot"):
            return R({"default_branch": "master", "private": False})
        if url.endswith("/contents/config.yaml") and method == "GET":
            return R({"content": base64.b64encode("a: 1\n".encode()).decode(), "sha": "s1"})
        if "/contents/" in url and method == "PUT":
            state["put"] = kw["json"]
            return R({"content": {"sha": "s2"}})
        if url.endswith("/secrets/public-key"):
            return R({"key": pk_b64, "key_id": "k1"})
        if "/actions/secrets/" in url and method == "PUT":
            state["secret"] = kw["json"]
            return R({}, 201)
        if url.endswith("/dispatches"):
            state["dispatch"] = kw["json"]
            state["runs"].insert(0, {"id": 2, "html_url": "u"})
            return R(None, 204)
        if url.endswith("/post.yml/runs"):
            return R({"workflow_runs": state["runs"]})
        if url.endswith("/runs/2/artifacts"):
            return R({"artifacts": [{"name": "preview", "archive_download_url": "https://dl/zip"}]})
        if url == "https://dl/zip":
            return R(None, 200, zbuf.getvalue())
        if url.endswith("/repos/me/nope"):
            return R({"message": "Not Found"}, 404)
        raise AssertionError(f"неожиданный запрос {method} {url}")

    gh = GitHub("tok", "https://github.com/me/bot.git")
    assert gh.repo == "me/bot"
    with mock.patch.object(gh.s, "request", side_effect=request), mock.patch("app.github_api.time.sleep"):
        gh.connect()
        assert gh.default_branch == "master"
        text, sha = gh.read_file("config.yaml")
        assert text == "a: 1\n" and sha == "s1"
        assert gh.write_file("config.yaml", "b: 2\n", sha, "m") == "s2"
        assert state["put"]["branch"] == "master" and state["put"]["sha"] == "s1"

        gh.set_secret("GEMINI_API_KEY", "  secret-value ")
        sealed = base64.b64decode(state["secret"]["encrypted_value"])
        assert public.SealedBox(sk).decrypt(sealed) == b"secret-value"
        assert state["secret"]["key_id"] == "k1"

        run = gh.dispatch("post.yml", {"dry_run": True, "topic": "x"})
        assert run["id"] == 2
        assert state["dispatch"] == {"ref": "master", "inputs": {"dry_run": "true", "topic": "x"}}
        z = gh.download_artifact(2, "preview")
        assert z.namelist() == ["x/post.json"]

    bad = GitHub("tok", "me/nope")
    with mock.patch.object(bad.s, "request", side_effect=request):
        try:
            bad.connect()
            raise AssertionError("ожидалась ошибка")
        except Exception as e:  # noqa: BLE001
            assert "не найден" in str(e)


if __name__ == "__main__":
    test_client()
    print("OK")
