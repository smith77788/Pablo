"""GitHub для автономного разработчика (services/autodev.py): только REST, без git.

В контейнере Railway нет ни git, ни рабочей копии репозитория, поэтому агент
читает файлы, делает ветку, коммит и PR через API GitHub.

Рамка, которую держит сам клиент, а не только агент: писать можно ТОЛЬКО в
ветки с префиксом autodev/ (policy.BRANCH_PREFIX) и только без force. Слить PR,
закрыть чужой PR, тронуть прод-ветку или настройки репозитория клиент не умеет
вовсе: таких методов здесь нет. Токен в журнал не пишется.
"""
from __future__ import annotations

import base64
import logging
from typing import Any
from urllib.parse import quote

import aiohttp

from services.autodev_policy import BRANCH_PREFIX

log = logging.getLogger(__name__)

API = "https://api.github.com"


class GitHubError(RuntimeError):
    pass


def _own_branch(branch: str) -> str:
    b = str(branch or "")
    if not b.startswith(BRANCH_PREFIX) or ".." in b or b.endswith("/"):
        raise GitHubError(f"запись разрешена только в ветки {BRANCH_PREFIX}*: {b!r}")
    return b


class GitHub:
    def __init__(self, token: str, repo: str, *, timeout: float = 30.0):
        if not token or "/" not in repo:
            raise GitHubError("нет токена или репозитория")
        self._repo = repo
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "infragram-autodev",
        }
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def _req(self, method: str, path: str, *, json_body: Any = None,
                   ok_404: bool = False, raw: bool = False) -> Any:
        url = f"{API}/repos/{self._repo}{path}"
        async with (aiohttp.ClientSession(timeout=self._timeout) as s,
                    s.request(method, url, headers=self._headers, json=json_body) as r):
            if r.status == 404 and ok_404:
                return None
            if r.status >= 400:
                body = (await r.text())[:300]
                raise GitHubError(f"GitHub {method} {path}: {r.status} {body}")
            if raw:
                return await r.text()
            if r.status == 204:
                return None
            return await r.json()

    # ── чтение ────────────────────────────────────────────────────────────
    async def branch_sha(self, branch: str) -> str:
        data = await self._req("GET", f"/git/ref/heads/{quote(branch, safe='/')}")
        return data["object"]["sha"]

    async def read_file(self, path: str, ref: str) -> str | None:
        data = await self._req("GET", f"/contents/{quote(path)}?ref={quote(ref, safe='')}",
                               ok_404=True)
        if not data or isinstance(data, list) or data.get("type") != "file":
            return None
        if data.get("encoding") == "base64" and data.get("content") is not None:
            return base64.b64decode(data["content"]).decode("utf-8", errors="replace")
        # Файлы больше 1 МБ API отдаёт без содержимого — читаем блоб.
        blob = await self._req("GET", f"/git/blobs/{data['sha']}")
        return base64.b64decode(blob.get("content") or "").decode("utf-8", errors="replace")

    async def tree_paths(self, sha: str) -> list[str]:
        data = await self._req("GET", f"/git/trees/{sha}?recursive=1")
        return [t["path"] for t in data.get("tree") or [] if t.get("type") == "blob"]

    async def open_prs(self) -> list[dict]:
        out: list[dict] = []
        for page in (1, 2, 3):
            data = await self._req("GET", f"/pulls?state=open&per_page=100&page={page}")
            out.extend({"number": p["number"], "title": p.get("title") or "",
                        "head": (p.get("head") or {}).get("ref") or "",
                        "head_sha": (p.get("head") or {}).get("sha") or "",
                        "url": p.get("html_url") or "", "draft": bool(p.get("draft"))}
                       for p in data or [])
            if len(data or []) < 100:
                break
        return out

    async def recent_closed(self, prefix: str, limit: int = 40) -> list[dict]:
        """Недавно закрытые и влитые PR из веток с префиксом (свои прошлые задачи)."""
        data = await self._req("GET", "/pulls?state=closed&sort=updated&direction=desc&per_page=100")
        out = [{"number": p["number"], "title": p.get("title") or "",
                "merged": bool(p.get("merged_at"))}
               for p in data or [] if ((p.get("head") or {}).get("ref") or "").startswith(prefix)]
        return out[:limit]

    async def check_runs(self, sha: str) -> list[dict]:
        data = await self._req("GET", f"/commits/{sha}/check-runs?per_page=100")
        return [{"id": c.get("id"), "name": c.get("name") or "", "status": c.get("status") or "",
                 "conclusion": c.get("conclusion") or "",
                 "app": ((c.get("app") or {}).get("slug") or "")}
                for c in (data or {}).get("check_runs") or []]

    async def job_log_tail(self, job_id: int, lines: int = 120) -> str:
        """Хвост журнала упавшей проверки GitHub Actions (id проверки = id задания)."""
        try:
            text = await self._req("GET", f"/actions/jobs/{int(job_id)}/logs", raw=True)
        except GitHubError as exc:
            return f"(журнал недоступен: {str(exc)[:120]})"
        return "\n".join((text or "").splitlines()[-lines:])

    async def pr_files(self, number: int) -> list[str]:
        data = await self._req("GET", f"/pulls/{int(number)}/files?per_page=100")
        return [f.get("filename") for f in data or [] if f.get("filename")]

    # ── запись (только свои ветки) ────────────────────────────────────────
    async def create_branch(self, branch: str, from_sha: str) -> None:
        b = _own_branch(branch)
        await self._req("POST", "/git/refs", json_body={"ref": f"refs/heads/{b}", "sha": from_sha})

    async def commit_files(self, branch: str, files: dict[str, str], message: str) -> str:
        """Один коммит со всеми файлами поверх головы своей ветки, без force."""
        b = _own_branch(branch)
        head = await self.branch_sha(b)
        commit = await self._req("GET", f"/git/commits/{head}")
        tree = await self._req("POST", "/git/trees", json_body={
            "base_tree": commit["tree"]["sha"],
            "tree": [{"path": p, "mode": "100644", "type": "blob", "content": c}
                     for p, c in files.items()]})
        new = await self._req("POST", "/git/commits", json_body={
            "message": message, "tree": tree["sha"], "parents": [head]})
        await self._req("PATCH", f"/git/refs/heads/{quote(b, safe='/')}",
                        json_body={"sha": new["sha"], "force": False})
        return new["sha"]

    async def open_draft_pr(self, branch: str, base: str, title: str, body: str) -> dict:
        b = _own_branch(branch)
        data = await self._req("POST", "/pulls", json_body={
            "title": title, "head": b, "base": base, "body": body, "draft": True})
        return {"number": data["number"], "url": data.get("html_url") or ""}
