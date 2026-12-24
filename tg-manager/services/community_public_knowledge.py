"""Owner-selected official release feeds and dated documentation. Metadata only."""
from __future__ import annotations

import hashlib
import re
from datetime import date
from html.parser import HTMLParser
from urllib.parse import urlsplit

import aiohttp

# Fixed publisher-owned public endpoints. Never fetch arbitrary supplied URLs.
CATALOG = {
    "aiogram": ("aiogram", "https://github.com/aiogram/aiogram/releases.atom"),
    "ptb": ("python-telegram-bot", "https://github.com/python-telegram-bot/python-telegram-bot/releases.atom"),
    "bot_api": ("Telegram Bot API", "https://github.com/tdlib/telegram-bot-api/releases.atom"),
    "telegram_changelog": ("Telegram Bot API · журнал изменений", "https://core.telegram.org/bots/api-changelog"),
    "miniapp_changelog": ("Telegram Mini Apps · журнал изменений", "https://core.telegram.org/bots/webapps"),
}
MAX_BYTES = 750_000
DOCUMENTATION = frozenset(("telegram_changelog", "miniapp_changelog"))
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december")


def _anchor_date(anchor):
    match = re.fullmatch(r"([a-z]+)-([1-9]|[12][0-9]|3[01])-([0-9]{4})", anchor)
    if not match or match[1] not in MONTHS:
        return None
    try:
        return date(int(match[3]), MONTHS.index(match[1]) + 1, int(match[2]))
    except ValueError:
        return None


class _DatedHeadings(HTMLParser):
    def __init__(self):
        super().__init__()
        self.recent = False
        self.heading = None
        self.anchors = []
        self.words = []
        self.dates = {}

    def handle_starttag(self, tag, attrs):
        if tag in ("h2", "h3", "h4"):
            self.heading, self.anchors, self.words = tag, [], []
        elif tag == "a" and self.heading:
            a = dict(attrs)
            name = a.get("name") or ""
            if a.get("href") == "#" + name:
                self.anchors.append(name)

    def handle_data(self, data):
        if self.heading:
            self.words.append(data)

    def handle_endtag(self, tag):
        if tag != self.heading:
            return
        label = " ".join("".join(self.words).split())
        anchor = self.anchors[0] if len(self.anchors) == 1 else ""
        if tag in ("h2", "h3"):
            if anchor == "recent-changes" and label == "Recent changes":
                self.recent = True
            elif not (tag == "h3" and self.recent and re.fullmatch(r"[0-9]{4}", anchor) and label == anchor):
                self.recent = False
        elif self.recent:
            d = _anchor_date(anchor)
            if d and label == f"{MONTHS[d.month - 1].title()} {d.day}, {d.year}":
                self.dates[anchor] = d
        self.heading = None


def parse_documentation(key, html):
    if key not in DOCUMENTATION:
        return []
    parser = _DatedHeadings()
    parser.feed(html)
    parser.close()
    _, url = CATALOG[key]
    return [{"title": f"{MONTHS[d.month - 1].title()} {d.day}, {d.year}",
             "link": f"{url}#{anchor}", "published": d.isoformat()}
            for anchor, d in sorted(parser.dates.items(), key=lambda pair: pair[1], reverse=True)[:6]]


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
    try:
        u = urlsplit(link)
    except ValueError:
        return False
    if key in DOCUMENTATION:
        return bool(_anchor_date(u.fragment) and link == feed + "#" + u.fragment)
    prefix = urlsplit(feed).path.removesuffix(".atom") + "/tag/"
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
        if key in DOCUMENTATION:
            d = _anchor_date(urlsplit(link).fragment)
            date, release = d.isoformat(), d.isoformat()
            body = f"Официальный журнал изменений: {title}.\nДата источника: {date}.\nПодробности и совместимость: {link}"
        else:
            body = f"Официальный релиз {title}: {release}.\nДата источника: {date or 'не указана'}.\nОписание изменений и совместимость следует проверять в официальных заметках: {link}"
        heading = f"{title}: {release} [{digest[:8]}]"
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
    decoded = data.decode("utf-8", "replace")
    entries = parse_documentation(key, decoded) if key in DOCUMENTATION else parse_feed(decoded, 6)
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
