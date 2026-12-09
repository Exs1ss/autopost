"""Минимальный клиент GitHub REST API для приложения-пульта."""
from __future__ import annotations

import base64
import io
import time
import zipfile

import requests

API = "https://api.github.com"


class GitHubError(RuntimeError):
    pass


class GitHub:
    def __init__(self, token: str, repo: str):
        self.repo = repo.strip().strip("/")
        if self.repo.startswith("https://github.com/"):
            self.repo = self.repo[len("https://github.com/"):]
        self.repo = self.repo.removesuffix(".git")
        self.s = requests.Session()
        self.s.headers.update({
            "Authorization": f"Bearer {token.strip()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "autoposter-app",
        })
        self.default_branch = "main"

    # ---------- базовое ----------
    def _req(self, method: str, path: str, **kw) -> requests.Response:
        url = path if path.startswith("http") else f"{API}{path}"
        try:
            r = self.s.request(method, url, timeout=60, **kw)
        except requests.RequestException as e:
            raise GitHubError(f"Нет связи с GitHub: {e}") from e
        if r.status_code >= 400:
            try:
                msg = r.json().get("message", r.text)
            except ValueError:
                msg = r.text
            hints = {
                401: "Токен GitHub недействителен или истёк.",
                403: "У токена не хватает прав (нужны Contents, Actions, Secrets: Read and write).",
                404: "Репозиторий или файл не найден (проверьте имя репозитория и доступ токена к нему).",
            }
            raise GitHubError(f"{hints.get(r.status_code, 'Ошибка GitHub')} [{r.status_code}: {msg}]")
        return r

    def connect(self) -> dict:
        info = self._req("GET", f"/repos/{self.repo}").json()
        self.default_branch = info.get("default_branch", "main")
        return info

    # ---------- файлы ----------
    def read_file(self, path: str) -> tuple[str, str]:
        data = self._req("GET", f"/repos/{self.repo}/contents/{path}", params={"ref": self.default_branch}).json()
        return base64.b64decode(data["content"]).decode("utf-8"), data["sha"]

    def write_file(self, path: str, text: str, sha: str | None, message: str) -> str:
        body = {
            "message": message,
            "content": base64.b64encode(text.encode("utf-8")).decode(),
            "branch": self.default_branch,
        }
        if sha:
            body["sha"] = sha
        return self._req("PUT", f"/repos/{self.repo}/contents/{path}", json=body).json()["content"]["sha"]

    # ---------- секреты ----------
    def list_secrets(self) -> set[str]:
        data = self._req("GET", f"/repos/{self.repo}/actions/secrets", params={"per_page": 100}).json()
        return {s["name"] for s in data.get("secrets", [])}

    def set_secret(self, name: str, value: str) -> None:
        from nacl import encoding, public

        key = self._req("GET", f"/repos/{self.repo}/actions/secrets/public-key").json()
        pk = public.PublicKey(key["key"].encode(), encoding.Base64Encoder())
        sealed = public.SealedBox(pk).encrypt(value.strip().encode())
        self._req(
            "PUT",
            f"/repos/{self.repo}/actions/secrets/{name}",
            json={"encrypted_value": base64.b64encode(sealed).decode(), "key_id": key["key_id"]},
        )

    # ---------- запуски ----------
    def dispatch(self, workflow: str, inputs: dict) -> dict:
        """Запускает workflow и возвращает объект запуска (ждёт, пока он появится в списке)."""
        def recent() -> list[dict]:
            return self._req(
                "GET",
                f"/repos/{self.repo}/actions/workflows/{workflow}/runs",
                params={"event": "workflow_dispatch", "per_page": 10},
            ).json().get("workflow_runs", [])

        before = {r["id"] for r in recent()}
        self._req(
            "POST",
            f"/repos/{self.repo}/actions/workflows/{workflow}/dispatches",
            json={"ref": self.default_branch, "inputs": {k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in inputs.items()}},
        )
        for _ in range(30):
            time.sleep(2)
            new = [r for r in recent() if r["id"] not in before]
            if new:
                return max(new, key=lambda r: r["id"])
        raise GitHubError("Запуск не появился в списке GitHub Actions. Проверьте вкладку Actions в репозитории.")

    def run(self, run_id: int) -> dict:
        return self._req("GET", f"/repos/{self.repo}/actions/runs/{run_id}").json()

    def wait_run(self, run_id: int, on_status=None, timeout: int = 1200) -> dict:
        deadline = time.time() + timeout
        while True:
            r = self.run(run_id)
            if on_status:
                on_status(r.get("status"))
            if r.get("status") == "completed":
                return r
            if time.time() > deadline:
                raise GitHubError("Запуск идёт слишком долго. Посмотрите его на GitHub.")
            time.sleep(5)

    def download_artifact(self, run_id: int, name: str) -> zipfile.ZipFile:
        arts = self._req("GET", f"/repos/{self.repo}/actions/runs/{run_id}/artifacts").json().get("artifacts", [])
        art = next((a for a in arts if a["name"] == name), None)
        if not art:
            raise GitHubError(f"В запуске нет артефакта «{name}».")
        r = self._req("GET", art["archive_download_url"], allow_redirects=True)
        return zipfile.ZipFile(io.BytesIO(r.content))

    def workflow_state(self, workflow: str) -> str:
        return self._req("GET", f"/repos/{self.repo}/actions/workflows/{workflow}").json().get("state", "")

    def enable_workflow(self, workflow: str) -> None:
        self._req("PUT", f"/repos/{self.repo}/actions/workflows/{workflow}/enable")
