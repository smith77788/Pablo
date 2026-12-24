"""Explicit owner nominations: public reference metadata, not a crawler.

A preview is a syntactic check, never proof a resource exists or is public.
No DNS, HTTP, Telegram or AI access is used by this module.
"""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlsplit

MAX_LINES = 40
MAX_INPUT = 16_000
MAX_TITLE = 140
_HANDLE = re.compile(r"[A-Za-z][A-Za-z0-9_]{4,31}\Z")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_RESERVED = {
    "addemoji", "addlist", "addstickers", "boost", "confirmphone", "contact", "giftcode",
    "invoice", "iv", "joinchat", "login", "proxy", "setlanguage", "share", "socks",
}
_NON_PUBLIC_SUFFIX = {"example", "internal", "invalid", "local", "localhost", "onion", "test"}


def _reference(value: str) -> tuple[str, str]:
    if len(value) > 512 or any(ord(c) > 127 or c in "\\%" for c in value):
        raise ValueError
    try:
        url = urlsplit(value)
        host = url.hostname
        if (url.scheme != "https" or not host or url.username is not None or
                url.password is not None or url.port is not None or url.query or url.fragment
                or "?" in value or "#" in value or url.netloc.lower() != host.lower()):
            raise ValueError
    except (ValueError, UnicodeError):
        raise ValueError from None
    host = host.lower()
    if host == "t.me":
        handle = url.path.removeprefix("/").removesuffix("/")
        if not _HANDLE.fullmatch(handle) or handle.lower() in _RESERVED:
            raise ValueError
        return f"https://t.me/{handle.lower()}", "telegram_handle"
    labels = host.split(".")
    if (len(host) > 253 or len(labels) < 2 or any(not _LABEL.fullmatch(x) for x in labels)
            or not labels[-1].isalpha() or labels[-1] in _NON_PUBLIC_SUFFIX
            or url.path not in ("", "/")):
        raise ValueError
    return f"https://{host}/", "website"


def preview(text: str) -> dict:
    """Parse a bounded paste. Never silently omit an invalid line."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_INPUT:
        raise ValueError("Вставьте непустой список ссылок до 16000 символов.")
    lines = [(i, line.strip()) for i, line in enumerate(text.split("\n"), 1) if line.strip()]
    if len(lines) > MAX_LINES:
        raise ValueError("Не более 40 ссылок за один раз.")
    out, seen = [], set()
    duplicates = 0
    for i, line in lines:
        try:
            if any(unicodedata.category(c).startswith("C") for c in line):
                raise ValueError
            parts = line.split(maxsplit=1)
            url, kind = _reference(parts[0])
            title = parts[1].strip() if len(parts) > 1 else url
            if title.startswith(("— ", "– ", "- ")):
                title = title[2:].strip()
            if not title or len(title) > MAX_TITLE or "<" in title or ">" in title:
                raise ValueError
        except (ValueError, UnicodeError):
            raise ValueError(f"Строка {i}: требуется публичный HTTPS-адрес сайта или открытое имя Telegram.") from None
        if url in seen:
            duplicates += 1
            continue
        seen.add(url)
        out.append({"url": url, "title": title, "kind": kind})
    if not out:
        raise ValueError("Нет ссылок для предварительного просмотра.")
    return {"items": out, "duplicates": duplicates}


def _fingerprint(items: list[dict]) -> str:
    import hashlib
    import json
    return hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def review(text: str) -> dict:
    result = preview(text)
    return {**result, "fingerprint": _fingerprint(result["items"])}


_PREFIX = "knowledge-source:v1:"
MAX_CATALOG = 200


async def nominate(pool, owner_id: int, community_id: int, text: str, fingerprint: str) -> dict:
    """Record explicitly confirmed references for the curator, not knowledge.

    Re-check ownership in the same transaction. Existing curator note storage
    keeps rollout reversible; notes cannot trigger fetches or automatic actions.
    """
    from services import community_agents
    import hashlib
    result = review(text)
    if not isinstance(fingerprint, str) or fingerprint != result["fingerprint"]:
        raise ValueError("Список изменился. Проверьте предварительный просмотр ещё раз.")
    items = result["items"]
    keys = [_PREFIX + hashlib.sha256(x["url"].encode()).hexdigest() for x in items]
    inserted = 0
    async with pool.acquire() as conn, conn.transaction():
        # Serialize nominations for this community so the bounded catalog is
        # enforced under concurrent requests and ownership cannot change.
        if not await conn.fetchval(
            "SELECT id FROM cb_communities WHERE owner_id=$1 AND id=$2 FOR UPDATE",
            int(owner_id), int(community_id),
        ):
            raise PermissionError("Сообщество не найдено.")
        existing = {r["dedup_key"] for r in await conn.fetch(
            """SELECT dedup_key FROM cb_agent_actions WHERE community_id=$1
               AND agent_key='knowledge_curator' AND kind='note'
               AND dedup_key LIKE 'knowledge-source:v1:%'""", int(community_id))}
        if len(existing | set(keys)) > MAX_CATALOG:
            raise ValueError("В каталоге не более 200 источников.")
        for item, key in zip(items, keys):
            if key in existing:
                continue
            aid = await community_agents.propose(
                conn, int(community_id), "knowledge_curator", "note",
                "Источник для изучения: " + item["title"],
                body=item["url"] + "\nСсылка предложена владельцем. Содержимое ещё не получено и не изучено.",
                payload={"source_nomination": item, "origin": "owner_link_nomination"},
                dedup_key=key,
            )
            if aid is None:
                raise RuntimeError("source nomination receipt not confirmed")
            inserted += 1
    return {"added": inserted, "existing": len(items) - inserted,
            "duplicates": result["duplicates"]}


async def list_catalog(pool, owner_id: int, community_id: int) -> list[dict]:
    import json
    rows = await pool.fetch(
        """SELECT a.id,a.payload,a.status,a.created_at FROM cb_agent_actions a
           JOIN cb_communities c ON c.id=a.community_id
           WHERE c.id=$1 AND c.owner_id=$2 AND a.agent_key='knowledge_curator'
             AND a.kind='note' AND a.dedup_key LIKE 'knowledge-source:v1:%'
           ORDER BY a.created_at DESC,a.id DESC LIMIT 200""", int(community_id), int(owner_id))
    out = []
    for row in rows:
        payload = row["payload"]
        if isinstance(payload, str):
            payload = json.loads(payload)
        item = payload.get("source_nomination") if isinstance(payload, dict) else None
        if not isinstance(item, dict):
            continue
        # Metadata only: neither an acknowledged note nor a dismissed note is
        # evidence of reading an external source.
        status = {"rejected": "dismissed", "applied": "acknowledged"}.get(row["status"], "nominated")
        out.append({"id": row["id"], "url": item["url"], "title": item["title"], "kind": item["kind"],
                    "status": status, "created_at": row["created_at"].isoformat(), "studied": False})
    return out
