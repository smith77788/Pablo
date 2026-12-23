"""Owner-selected official release feeds. Read-only metadata, no model or posts."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit

import aiohttp

# Fixed publisher-owned public endpoints. Never fetch arbitrary supplied URLs.
CATALOG = {
    "aiogram": ("aiogram", "https://github.com/aiogram/aiogram/releases.atom"),
    "ptb": ("python-telegram-bot", "https://github.com/python-telegram-bot/python-telegram-bot/releases.atom"),
    "bot_api": ("Telegram Bot API", "https://github.com/tdlib/telegram-bot-api/releases.atom"),
}
MAX_BYTES = 750_000


def selected(value):
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(x for x in value if isinstance(x, str) and x in CATALOG))


def catalog():
    return [{"key": key, "title": title, "url": url} for key, (title, url) in CATALOG.items()]


def valid_release_link(key, link):
    if key not in CATALOG:
        return False
    _, feed = CATALOG[key]
    prefix = urlsplit(feed).path.removesuffix(".atom") + "/tag/"
    try:
        u = urlsplit(link)
    except ValueError:
        return False
    tag = u.path[len(prefix):] if u.path.startswith(prefix) else ""
    return (u.scheme == "https" and u.netloc == "github.com" and bool(re.fullmatch(r"[A-Za-z0-9_.+\-]{1,128}", tag))
            and tag not in (".", "..") and not u.query and not u.fragment)


def candidates(key, items):
    """Accept only release links from the selected official repository."""
    title, _ = CATALOG[key]
    result = []
    seen = set()
    for item in items[:6]:
        link = str(item.get("link") or "")
        if not valid_release_link(key, link):
            continue
        if link in seen:
            continue
        seen.add(link)
        release = str(item.get("title") or "").strip()[:120]
        if not release:
            continue
        date = str(item.get("published") or "").strip()[:40]
        # Metadata preview only, with no inferred version-specific advice.
        digest = hashlib.sha256(link.encode()).hexdigest()
        heading = f"{title}: {release} [{digest[:8]}]"
        body = f"Официальный релиз {title}: {release}.\nДата источника: {date or 'не указана'}.\nОписание изменений и совместимость следует проверять в официальных заметках: {link}"
        result.append((f"public-release:{digest}", {"title": heading, "body": body,
            "origin": "public_feed", "tags": ["telegram", "релизы", key],
            "contributors": [], "sources": [{"title": title, "link": link, "published": date}]}))
    return result


async def fetch(key):
    from services.community_ai import parse_feed
    from services.security import resolve_url_is_public
    _, url = CATALOG[key]
    if not await resolve_url_is_public(url):
        raise RuntimeError("Источник недоступен")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
        async with session.get(url, allow_redirects=False) as response:
            if response.status != 200:
                raise RuntimeError("Источник недоступен")
            data = bytearray()
            async for chunk in response.content.iter_chunked(32_768):
                data.extend(chunk)
                if len(data) > MAX_BYTES:
                    raise RuntimeError("Лента превышает лимит")
    entries = parse_feed(data.decode("utf-8", "replace"), 6)
    if not entries:
        raise RuntimeError("Лента пуста или не распознана")
    return entries


async def _choices(conn, com, *, lock=False):
    from services.community_ai import merge_settings
    query = "SELECT ai_settings FROM cb_communities WHERE id=$1 AND owner_id=$2"
    if lock:
        query += " FOR UPDATE"
    row = await conn.fetchrow(query, com["id"], com["owner_id"])
    return selected(merge_settings(row["ai_settings"]).get("knowledge_feeds")) if row else []


async def collect(pool, com):
    from services.community_agents import propose
    cid = com["id"]
    n = 0
    for key in await _choices(pool, com):
        marker = "_public_knowledge_" + key
        # At most one attempt per source per day; no retries of an uncertain run.
        async with pool.acquire() as conn, conn.transaction():
            if key not in await _choices(conn, com, lock=True):
                continue
            claimed = await conn.fetchval(
                """INSERT INTO cb_agents(community_id,agent_key,last_run_at,last_result)
                   VALUES($1,$2,now(),'Запрос начат; итог ещё не подтверждён')
                   ON CONFLICT (community_id,agent_key) DO UPDATE
                   SET last_run_at=now(),last_result=EXCLUDED.last_result
                   WHERE cb_agents.last_run_at IS NULL OR cb_agents.last_run_at < now()-interval '24 hours'
                   RETURNING last_run_at""", cid, marker)
            if claimed is None:
                continue
        try:
            items = candidates(key, await fetch(key))
        except Exception:
            await pool.execute("UPDATE cb_agents SET last_result='Не удалось прочитать источник' WHERE community_id=$1 AND agent_key=$2 AND last_run_at=$3", cid, marker, claimed)
            continue
        async with pool.acquire() as conn, conn.transaction():
            if key not in await _choices(conn, com, lock=True):
                await conn.execute("UPDATE cb_agents SET last_result='Источник выключен' WHERE community_id=$1 AND agent_key=$2 AND last_run_at=$3", cid, marker, claimed)
                continue
            count = 0
            for dedup, item in items:
                if await propose(conn, cid, "knowledge_curator", "kb_candidate", item["title"],
                                 body=item["body"], payload=item, dedup_key=dedup):
                    count += 1
            await conn.execute("UPDATE cb_agents SET last_result=$4 WHERE community_id=$1 AND agent_key=$2 AND last_run_at=$3",
                               cid, marker, claimed, f"Новых предложений: {count}")
        n += count
    return n


async def status(pool, cid):
    rows = await pool.fetch("SELECT agent_key,last_run_at,last_result FROM cb_agents WHERE community_id=$1 AND agent_key=ANY($2::text[])",
                            cid, ["_public_knowledge_" + key for key in CATALOG])
    return {r["agent_key"].removeprefix("_public_knowledge_"): {
        "last_fetch_at": r["last_run_at"].isoformat() if r["last_run_at"] else None,
        "last_result": r["last_result"]} for r in rows}
