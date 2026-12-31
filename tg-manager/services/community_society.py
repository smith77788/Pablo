"""Society Management: участники, каталог, репутация, маркетплейс, база знаний,
опросы и мероприятия, закрытые клубы, модерация и аналитика сообщества.

Всё здесь работает на РЕАЛЬНЫХ участниках группы: строки `cb_members`
появляются, когда человек вступает или пишет в группе (бот видит это как
администратор), и когда он сам заполняет профиль командой /me. Ничего не
выдумывается и не изображается от имени людей.

Публикация в Telegram (одобренное предложение, вакансия, опрос, анонс,
материал базы знаний) — операция `community_publish` в общей очереди: метка
«публикуется» ставится ДО отправки, повтор не шлёт второй раз.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional

import asyncpg

log = logging.getLogger(__name__)

ROLES = {"member": "Участник", "expert": "Эксперт ⭐", "partner": "Партнёр 🤝",
         "moderator": "Модератор 🛡", "admin": "Администратор"}
LISTING_KINDS = {"offer": "Предложение", "request": "Запрос", "service": "Услуга",
                 "job": "Вакансия", "project": "Совместный проект", "partnership": "Партнёрство"}
LISTING_STATUSES = {"pending": "На проверке", "approved": "Одобрено", "published": "Опубликовано",
                    "rejected": "Отклонено", "closed": "Закрыто"}
# Раздел, куда уходит публикация каждого вида (по listing_kind разделов шаблона).
_LISTING_FALLBACK = {"request": "offer", "service": "offer", "cv": "job"}

REP_DAILY_LIMIT = 5          # сколько благодарностей участник может выдать в сутки


def _ts(v: Any) -> Optional[str]:
    return v.isoformat() if isinstance(v, datetime) else v


def _row(r: Any) -> dict[str, Any]:
    d = dict(r)
    for k, v in list(d.items()):
        if isinstance(v, datetime):
            d[k] = v.isoformat()
        elif isinstance(v, Decimal):
            d[k] = float(v)
    return d


async def own_community(pool: asyncpg.Pool, owner_id: int, community_id: int) -> bool:
    """Калитка владельца: сообщество принадлежит uid."""
    return bool(await pool.fetchval(
        "SELECT 1 FROM cb_communities WHERE id=$1 AND owner_id=$2", community_id, owner_id))


# ── Участники ────────────────────────────────────────────────────────────────

async def touch_member(pool: asyncpg.Pool, community_id: int, user_id: int, *,
                       username: str = "", full_name: str = "", message: bool = False,
                       joined: bool = False, left: bool = False) -> None:
    """Учёт живого участника: вступил, написал или вышел. Fail-soft у вызывающего."""
    await pool.execute(
        """INSERT INTO cb_members(community_id, tg_user_id, username, full_name, messages,
                                  in_chat, last_seen_at)
           VALUES($1,$2,$3,$4,$5,$6,now())
           ON CONFLICT (community_id, tg_user_id) DO UPDATE SET
             username=COALESCE(NULLIF(EXCLUDED.username,''), cb_members.username),
             full_name=COALESCE(NULLIF(EXCLUDED.full_name,''), cb_members.full_name),
             messages=cb_members.messages + EXCLUDED.messages,
             in_chat=CASE WHEN $7 THEN FALSE WHEN $6 THEN TRUE ELSE cb_members.in_chat END,
             joined_at=CASE WHEN $8 THEN now() ELSE cb_members.joined_at END,
             last_seen_at=now(), updated_at=now()""",
        community_id, user_id, username or "", full_name or "", 1 if message else 0,
        not left, left, joined)
    if joined:
        await pool.execute(
            """INSERT INTO cb_core_newcomers(community_id, tg_user_id)
               SELECT $1, $2 WHERE EXISTS (SELECT 1 FROM cb_core_settings WHERE community_id=$1
                                           AND enabled_at IS NOT NULL)
               ON CONFLICT DO NOTHING""", community_id, user_id)
    if message:
        # Дни участия нужны только ядру (services/community_core): без него не копим.
        await pool.execute(
            """INSERT INTO cb_core_activity(community_id, tg_user_id)
               SELECT $1, $2 WHERE EXISTS (SELECT 1 FROM cb_core_settings WHERE community_id=$1 AND enabled)
               ON CONFLICT DO NOTHING""", community_id, user_id)


async def record_activity(pool: asyncpg.Pool, community_id: int, thread_id: int | None, *,
                          messages: int = 0, joins: int = 0, leaves: int = 0) -> None:
    await pool.execute(
        """INSERT INTO cb_activity_daily(community_id, day, thread_id, messages, joins, leaves)
           VALUES($1, CURRENT_DATE, $2, $3, $4, $5)
           ON CONFLICT (community_id, day, thread_id) DO UPDATE SET
             messages=cb_activity_daily.messages+EXCLUDED.messages,
             joins=cb_activity_daily.joins+EXCLUDED.joins,
             leaves=cb_activity_daily.leaves+EXCLUDED.leaves""",
        community_id, int(thread_id or 0), messages, joins, leaves)


_PROFILE_FIELDS = ("specialization", "company", "about", "looking_for", "offers")


def parse_profile_text(text: str) -> dict[str, Any]:
    """Профиль из команды /me.

    Форматы: «/me Специализация; Компания; О себе; Ищу» или построчно
    «Специализация: …», «Компания: …», «О себе: …», «Ищу: …», «Интересы: a, b»."""
    text = (text or "").strip()
    out: dict[str, Any] = {}
    labels = {"специализация": "specialization", "компания": "company", "о себе": "about",
              "ищу": "looking_for", "интересы": "interests", "предлагаю": "offers",
              "видимость": "visibility", "знакомства": "open_to_intro"}
    labelled = False
    for line in text.splitlines():
        m = re.match(r"\s*([А-Яа-яЁё ]{2,20})\s*:\s*(.+)$", line)
        if m and m.group(1).strip().lower() in labels:
            labelled = True
            out[labels[m.group(1).strip().lower()]] = m.group(2).strip()
    if not labelled and text:
        parts = [p.strip() for p in text.split(";")]
        for k, v in zip(_PROFILE_FIELDS, parts):
            if v:
                out[k] = v
    if isinstance(out.get("interests"), str):
        out["interests"] = [i.strip().lower()[:40] for i in re.split(r"[,#]", out["interests"]) if i.strip()][:15]
    for k in _PROFILE_FIELDS:
        if k in out:
            out[k] = str(out[k])[:300]
    if "visibility" in out:
        v = str(out["visibility"]).strip().lower()
        out["visibility"] = ("public" if v.startswith(("все", "всем", "публ")) else
                             "admins" if v.startswith(("адм", "только")) else "members")
    if "open_to_intro" in out:
        out["open_to_intro"] = str(out["open_to_intro"]).strip().lower().startswith(("да", "открыт", "+", "вкл"))
    return out


async def update_profile(pool: asyncpg.Pool, community_id: int, user_id: int,
                         fields: dict[str, Any], *, username: str = "", full_name: str = "") -> dict[str, Any]:
    await touch_member(pool, community_id, user_id, username=username, full_name=full_name)
    sets, args = [], [community_id, user_id]
    for k in _PROFILE_FIELDS:
        if k in fields:
            args.append(str(fields[k] or "")[:300])
            sets.append(f"{k}=${len(args)}")
    if "interests" in fields:
        args.append([str(x).lower()[:40] for x in (fields["interests"] or [])][:15])
        sets.append(f"interests=${len(args)}::text[]")
    if fields.get("visibility") in ("public", "members", "admins"):
        args.append(fields["visibility"])
        sets.append(f"visibility=${len(args)}")
    if "open_to_intro" in fields:
        args.append(bool(fields["open_to_intro"]))
        sets.append(f"open_to_intro=${len(args)}")
    if sets:
        await pool.execute(
            f"UPDATE cb_members SET {', '.join(sets)}, updated_at=now() "
            "WHERE community_id=$1 AND tg_user_id=$2", *args)
    # Профиль — источник графа сообщества: перенос сразу, а не по расписанию,
    # иначе /find и подбор партнёров видят вчерашнего участника.
    try:
        from services import community_graph
        await community_graph.sync_member(pool, community_id, user_id)
    except Exception:  # noqa: BLE001 — граф догонит пересборкой, профиль уже сохранён
        log.warning("community graph: sync_member %s/%s", community_id, user_id, exc_info=True)
    r = await pool.fetchrow("SELECT * FROM cb_members WHERE community_id=$1 AND tg_user_id=$2",
                            community_id, user_id)
    return _row(r) if r else {}


async def list_members(pool: asyncpg.Pool, community_id: int, *, q: str = "", role: str = "",
                       verified: Optional[bool] = None, sort: str = "activity",
                       limit: int = 50, offset: int = 0) -> dict[str, Any]:
    where, args = ["community_id=$1", "NOT banned"], [community_id]
    if q:
        args.append(f"%{q.strip().lower()[:80]}%")
        n = len(args)
        where.append(f"(lower(full_name) LIKE ${n} OR lower(username) LIKE ${n} OR lower(specialization) LIKE ${n} "
                     f"OR lower(company) LIKE ${n} OR lower(about) LIKE ${n} OR EXISTS "
                     f"(SELECT 1 FROM unnest(interests) i WHERE i LIKE ${n}))")
    if role in ROLES:
        args.append(role)
        where.append(f"role=${len(args)}")
    if verified is not None:
        args.append(bool(verified))
        where.append(f"verified=${len(args)}")
    order = {"reputation": "reputation DESC, messages DESC",
             "recent": "joined_at DESC",
             "activity": "messages DESC, reputation DESC"}.get(sort, "messages DESC, reputation DESC")
    w = " AND ".join(where)
    total = int(await pool.fetchval(f"SELECT COUNT(*) FROM cb_members WHERE {w}", *args) or 0)
    args += [max(1, min(int(limit), 200)), max(0, int(offset))]
    rows = await pool.fetch(
        f"SELECT * FROM cb_members WHERE {w} ORDER BY {order}, id "
        f"LIMIT ${len(args) - 1} OFFSET ${len(args)}", *args)
    items = []
    for r in rows:
        d = _row(r)
        d["role_label"] = ROLES.get(d.get("role"), d.get("role"))
        items.append(d)
    return {"items": items, "total": total}


async def find_specialists(pool: asyncpg.Pool, community_id: int, query: str, limit: int = 8) -> list[dict[str, Any]]:
    """Каталог специалистов для /find: профиль заполнен, совпадение по специализации,
    компании, интересам или «о себе»; сначала верифицированные и с репутацией."""
    res = await list_members(pool, community_id, q=query, sort="reputation", limit=60)
    ql = (query or "").strip().lower()
    # Каталог ищет по тому, ЧЕМ человек занимается: интересы и «что ищу»
    # говорят о спросе, а не о предложении, и в выдаче специалистов это шум.
    items = [m for m in res["items"] if (m.get("specialization") or m.get("company")) and any(
        ql in (m.get(k) or "").lower() for k in ("specialization", "company", "about", "full_name", "username"))]
    items.sort(key=lambda m: (not m.get("verified"), -int(m.get("reputation") or 0)))
    return items[:limit]


async def set_member(pool: asyncpg.Pool, community_id: int, user_id: int, *,
                     role: Optional[str] = None, verified: Optional[bool] = None,
                     verify_note: Optional[str] = None, banned: Optional[bool] = None,
                     actor: str = "owner") -> Optional[dict[str, Any]]:
    sets, args = [], [community_id, user_id]
    if role is not None:
        if role not in ROLES:
            raise ValueError("Неизвестная роль")
        args.append(role)
        sets.append(f"role=${len(args)}")
    if verified is not None:
        args.append(bool(verified))
        sets.append(f"verified=${len(args)}")
        sets.append(f"verified_at=CASE WHEN ${len(args)} THEN now() ELSE NULL END")
    if verify_note is not None:
        args.append(str(verify_note)[:300])
        sets.append(f"verify_note=${len(args)}")
    if banned is not None:
        args.append(bool(banned))
        sets.append(f"banned=${len(args)}")
    if not sets:
        return None
    r = await pool.fetchrow(
        f"UPDATE cb_members SET {', '.join(sets)}, updated_at=now() "
        "WHERE community_id=$1 AND tg_user_id=$2 RETURNING *", *args)
    if r:
        what = []
        if role is not None:
            what.append(f"роль: {ROLES[role]}")
        if verified is not None:
            what.append("верифицирован" if verified else "верификация снята")
        if banned is not None:
            what.append("заблокирован в каталоге" if banned else "разблокирован")
        await mod_log(pool, community_id, actor, "member", user_id, "; ".join(what))
    return _row(r) if r else None


# ── Репутация ────────────────────────────────────────────────────────────────

async def give_rep(pool: asyncpg.Pool, community_id: int, from_id: int, to_id: int,
                   reason: str = "") -> dict[str, Any]:
    """Благодарность /rep: +1 получателю, одна на пару в сутки, не себе,
    не больше REP_DAILY_LIMIT в сутки от одного участника."""
    if from_id == to_id:
        return {"ok": False, "reason": "Себе репутацию поднять нельзя"}
    given = int(await pool.fetchval(
        "SELECT COUNT(*) FROM cb_reputation_events WHERE community_id=$1 AND from_user_id=$2 AND day=CURRENT_DATE",
        community_id, from_id) or 0)
    if given >= REP_DAILY_LIMIT:
        return {"ok": False, "reason": f"Сегодня вы уже поблагодарили {REP_DAILY_LIMIT} участников"}
    async with pool.acquire() as conn:
        async with conn.transaction():
            res = await conn.execute(
                """INSERT INTO cb_reputation_events(community_id, from_user_id, to_user_id, delta, reason)
                   VALUES($1,$2,$3,1,$4) ON CONFLICT (community_id, from_user_id, to_user_id, day) DO NOTHING""",
                community_id, from_id, to_id, (reason or "")[:200])
            if res != "INSERT 0 1":
                return {"ok": False, "reason": "Вы уже благодарили этого участника сегодня"}
            await conn.execute(
                """INSERT INTO cb_members(community_id, tg_user_id, reputation) VALUES($1,$2,1)
                   ON CONFLICT (community_id, tg_user_id) DO UPDATE SET reputation=cb_members.reputation+1,
                   updated_at=now()""", community_id, to_id)
            rep = await conn.fetchval(
                "SELECT reputation FROM cb_members WHERE community_id=$1 AND tg_user_id=$2", community_id, to_id)
    return {"ok": True, "reputation": int(rep or 0)}


#: Предел страницы: экран просит сколько нужно, но не бесконечность.
MAX_PAGE = 200


def _page(limit: int, offset: int) -> tuple[int, int]:
    """Границы страницы — в одном месте на все списки сообщества."""
    return max(1, min(int(limit or 50), MAX_PAGE)), max(0, int(offset or 0))


# ── Компании ─────────────────────────────────────────────────────────────────

async def list_companies(pool: asyncpg.Pool, community_id: int, q: str = "", *,
                         limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """Компании сообщества СТРАНИЦЕЙ и с итогом.

    Раньше выборка молча обрывалась на трёхстах: триста первая компания для
    владельца не существовала, и узнать об этом было неоткуда.
    """
    limit, offset = _page(limit, offset)
    args: list[Any] = [community_id]
    w = "community_id=$1"
    if q:
        args.append(f"%{q.lower()[:80]}%")
        w += " AND (lower(name) LIKE $2 OR lower(category) LIKE $2 OR lower(description) LIKE $2)"
    total = int(await pool.fetchval(
        f"SELECT count(*) FROM cb_companies WHERE {w}", *args) or 0)
    rows = await pool.fetch(
        f"SELECT * FROM cb_companies WHERE {w} ORDER BY verified DESC, name "
        f"LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}", *args, limit, offset)
    return {"items": [_row(r) for r in rows], "total": total}


async def save_company(pool: asyncpg.Pool, community_id: int, data: dict[str, Any]) -> dict[str, Any]:
    name = str(data.get("name") or "").strip()[:128]
    if not name:
        raise ValueError("Укажите название компании")
    contact = data.get("contact_user_id")
    try:
        contact = int(contact) if contact not in (None, "") else None
    except (TypeError, ValueError):
        contact = None
    r = await pool.fetchrow(
        """INSERT INTO cb_companies(community_id, name, category, description, website, contact_user_id, verified)
           VALUES($1,$2,$3,$4,$5,$6,$7)
           ON CONFLICT (community_id, name) DO UPDATE SET category=EXCLUDED.category,
             description=EXCLUDED.description, website=EXCLUDED.website,
             contact_user_id=EXCLUDED.contact_user_id, verified=EXCLUDED.verified
           RETURNING *""",
        community_id, name, str(data.get("category") or "")[:80], str(data.get("description") or "")[:1000],
        str(data.get("website") or "")[:300], contact, bool(data.get("verified")))
    return _row(r)


async def delete_company(pool: asyncpg.Pool, community_id: int, company_id: int) -> bool:
    return (await pool.execute("DELETE FROM cb_companies WHERE id=$1 AND community_id=$2",
                               company_id, community_id)) == "DELETE 1"


# ── Предложения, вакансии, проекты ───────────────────────────────────────────

def parse_listing(text: str) -> tuple[str, str]:
    """Первая строка — заголовок, остальное — тело."""
    text = (text or "").strip()
    if not text:
        return "", ""
    lines = text.splitlines()
    return lines[0].strip()[:200], "\n".join(lines[1:]).strip()[:3500]


def listing_meta(body: str) -> tuple[str, Any, str]:
    """Строки «Цена: …» и «Категория: …» из тела публикации — в поля биржи.
    Возвращает (тело без этих строк, цена Decimal|None, категория)."""
    from services.community_exchange import parse_price
    keep, price, category = [], None, ""
    for line in (body or "").splitlines():
        low = line.strip().lower()
        if low.startswith("цена:"):
            price = parse_price(line.split(":", 1)[1])
        elif low.startswith("категория:"):
            category = line.split(":", 1)[1].strip()[:60]
        else:
            keep.append(line)
    return "\n".join(keep).strip(), price, category


async def create_listing(pool: asyncpg.Pool, community_id: int, kind: str, *, title: str, body: str = "",
                         author_user_id: Optional[int] = None, author_name: str = "",
                         tags: list[str] | None = None, source: str = "chat",
                         status: str = "pending", price: Any = None, category: str = "") -> dict[str, Any]:
    if kind not in LISTING_KINDS:
        raise ValueError("Неизвестный вид публикации")
    if not title.strip():
        raise ValueError("Нужен заголовок")
    if author_user_id:
        recent = int(await pool.fetchval(
            "SELECT COUNT(*) FROM cb_listings WHERE community_id=$1 AND author_user_id=$2 AND kind=$3 "
            "AND created_at > now() - interval '7 days' AND status <> 'rejected'",
            community_id, author_user_id, kind) or 0)
        if recent >= 3:
            raise ValueError("Не больше трёх публикаций такого вида в неделю")
    r = await pool.fetchrow(
        """INSERT INTO cb_listings(community_id, kind, author_user_id, author_name, title, body, tags, status,
                                  source, price, category)
           VALUES($1,$2,$3,$4,$5,$6,$7::text[],$8,$9,$10,$11) RETURNING *""",
        community_id, kind, author_user_id, author_name[:128], title.strip()[:200], body.strip()[:3500],
        [t.lower()[:40] for t in (tags or [])][:10], status, source, price, (category or "").strip()[:60])
    return _row(r)


async def list_listings(pool: asyncpg.Pool, community_id: int, *, status: str = "", kind: str = "",
                        limit: int = 100) -> list[dict[str, Any]]:
    w, args = ["l.community_id=$1"], [community_id]
    if status in LISTING_STATUSES:
        args.append(status)
        w.append(f"l.status=${len(args)}")
    if kind in LISTING_KINDS:
        args.append(kind)
        w.append(f"l.kind=${len(args)}")
    args.append(max(1, min(int(limit), 300)))
    rows = await pool.fetch(
        f"""SELECT l.*, m.verified AS author_verified, m.reputation AS author_reputation
            FROM cb_listings l LEFT JOIN cb_members m
              ON m.community_id=l.community_id AND m.tg_user_id=l.author_user_id
            WHERE {' AND '.join(w)} ORDER BY l.created_at DESC LIMIT ${len(args)}""", *args)
    out = []
    for r in rows:
        d = _row(r)
        d["kind_label"] = LISTING_KINDS.get(d["kind"], d["kind"])
        d["status_label"] = LISTING_STATUSES.get(d["status"], d["status"])
        out.append(d)
    return out


async def moderate_listing(pool: asyncpg.Pool, community_id: int, listing_id: int, decision: str,
                           reason: str = "", actor: str = "owner") -> Optional[dict[str, Any]]:
    """approve | reject | close. Одобрение ставит публикацию (см. publish_target)."""
    status = {"approve": "approved", "reject": "rejected", "close": "closed"}.get(decision)
    if not status:
        raise ValueError("Неизвестное решение")
    r = await pool.fetchrow(
        "UPDATE cb_listings SET status=$3, reject_reason=$4, updated_at=now() "
        "WHERE id=$1 AND community_id=$2 AND (status IN ('pending','approved','published') OR $3='closed') "
        "RETURNING *", listing_id, community_id, status, (reason or "")[:300])
    if r:
        await mod_log(pool, community_id, actor, f"listing_{decision}", r["author_user_id"],
                      f"«{r['title'][:80]}»" + (f": {reason}" if reason else ""))
    return _row(r) if r else None


def _listing_parts(listing: dict[str, Any], verified: bool) -> tuple[str, str, list[str], str, str, list[str]]:
    kind = LISTING_KINDS.get(listing["kind"], "Публикация")
    head = f"{'✅ ' if verified else ''}{kind}: {listing['title']}"
    meta = []
    if listing.get("category"):
        meta.append(f"Категория: {listing['category']}")
    if listing.get("price") is not None:
        meta.append(f"Цена: {float(listing['price']):,.0f} ₽".replace(",", " "))
    hint = ""
    if listing.get("kind") in ("offer", "service") and listing.get("status") in ("approved", "published"):
        hint = "Заказать: ответьте на это сообщение командой /order и коротко опишите задачу"
    return (head, listing.get("body") or "", meta, hint, listing.get("author_name") or "",
            list(listing.get("tags") or []))


def listing_text(listing: dict[str, Any], *, verified: bool = False) -> str:
    head, body, meta, hint, author, tags = _listing_parts(listing, verified)
    parts = [head]
    if body:
        parts += ["", body]
    if meta:
        parts += [""] + meta
    if hint:
        parts += ["", hint]
    if author:
        parts += ["", f"Автор: {author}"]
    if tags:
        parts.append(" ".join("#" + t for t in tags))
    return "\n".join(parts)[:4096]


def listing_post(listing: dict[str, Any], *, verified: bool = False):
    """То же объявление для оформленной публикации (community_post_format):
    текст автора выводится как есть, разметка в нём не действует."""
    from services import community_post_format as pf
    return pf.listing_post(*_listing_parts(listing, verified))


def section_for_listing(cfg: dict[str, Any], kind: str) -> Optional[str]:
    """Ключ раздела, куда публикуется предложение данного вида."""
    secs = [s for s in (cfg.get("sections") or []) if s.get("enabled", True)]
    for k in (kind, _LISTING_FALLBACK.get(kind, "")):
        for s in secs:
            if k and s.get("listing_kind") == k:
                return s["key"]
    return None


# ── База знаний ──────────────────────────────────────────────────────────────

async def kb_list(pool: asyncpg.Pool, community_id: int, *, q: str = "",
                  status: str = "", limit: int = 50,
                  offset: int = 0) -> dict[str, Any]:
    """Статьи базы знаний СТРАНИЦЕЙ и с итогом (раньше — молча первые 300)."""
    limit, offset = _page(limit, offset)
    w, args = ["community_id=$1"], [community_id]
    if q:
        args.append(f"%{q.lower()[:80]}%")
        w.append(f"(lower(title) LIKE ${len(args)} OR lower(body) LIKE ${len(args)} OR "
                 f"EXISTS (SELECT 1 FROM unnest(tags) t WHERE t LIKE ${len(args)}))")
    if status in ("active", "outdated", "archived"):
        args.append(status)
        w.append(f"status=${len(args)}")
    total = int(await pool.fetchval(
        f"SELECT count(*) FROM cb_kb_articles WHERE {' AND '.join(w)}", *args) or 0)
    rows = await pool.fetch(
        f"SELECT * FROM cb_kb_articles WHERE {' AND '.join(w)} "
        "ORDER BY (status='active') DESC, updated_at DESC "
        f"LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}", *args, limit, offset)
    out = []
    now = datetime.now(timezone.utc)
    for r in rows:
        d = _row(r)
        d["stale"] = bool(r["reviewed_at"] and now - r["reviewed_at"] > timedelta(days=90))
        out.append(d)
    return {"items": out, "total": total}


async def kb_save(pool: asyncpg.Pool | asyncpg.Connection, community_id: int, data: dict[str, Any]) -> dict[str, Any]:
    title = str(data.get("title") or "").strip()[:200]
    body = str(data.get("body") or "").strip()[:4000]
    if not title or not body:
        raise ValueError("Нужны заголовок и текст")
    status = data.get("status") if data.get("status") in ("active", "outdated", "archived") else "active"
    tags = [str(t).strip().lower()[:40] for t in (data.get("tags") or []) if str(t).strip()][:15]
    aid = data.get("id")
    if aid:
        r = await pool.fetchrow(
            """UPDATE cb_kb_articles SET title=$3, body=$4, tags=$5::text[], section_key=$6, status=$7,
                 reviewed_at=now(), updated_at=now() WHERE id=$1 AND community_id=$2 RETURNING *""",
            int(aid), community_id, title, body, tags, str(data.get("section_key") or "")[:40], status)
        if not r:
            raise ValueError("Материал не найден")
    else:
        r = await pool.fetchrow(
            """INSERT INTO cb_kb_articles(community_id, section_key, title, body, tags, source, status)
               VALUES($1,$2,$3,$4,$5::text[],$6,$7)
               ON CONFLICT (community_id, title) DO UPDATE SET body=EXCLUDED.body, tags=EXCLUDED.tags,
                 status=EXCLUDED.status, reviewed_at=now(), updated_at=now() RETURNING *""",
            community_id, str(data.get("section_key") or "")[:40], title, body, tags,
            str(data.get("source") or "owner")[:40], status)
    return _row(r)


async def kb_delete(pool: asyncpg.Pool, community_id: int, article_id: int) -> bool:
    return (await pool.execute("DELETE FROM cb_kb_articles WHERE id=$1 AND community_id=$2",
                               article_id, community_id)) == "DELETE 1"


async def kb_seed_from_config(pool: asyncpg.Pool, community_id: int, cfg: dict[str, Any]) -> int:
    """Стартовые материалы разделов «база знаний» — в базу (для поиска /kb)."""
    n = 0
    for s in cfg.get("sections") or []:
        for p in s.get("posts") or []:
            if not p.get("title"):
                continue
            res = await pool.execute(
                """INSERT INTO cb_kb_articles(community_id, section_key, title, body, source)
                   VALUES($1,$2,$3,$4,'template') ON CONFLICT (community_id, title) DO NOTHING""",
                community_id, s["key"], p["title"][:200], p["body"][:4000])
            n += res == "INSERT 0 1"
    return n


# ── Опросы и мероприятия ─────────────────────────────────────────────────────

async def event_save(pool: asyncpg.Pool, community_id: int, data: dict[str, Any]) -> dict[str, Any]:
    kind = data.get("kind")
    if kind not in ("poll", "event"):
        raise ValueError("Вид: опрос или мероприятие")
    title = str(data.get("title") or "").strip()[:300]
    if not title:
        raise ValueError("Нужен заголовок")
    opts = [str(o).strip()[:100] for o in (data.get("options") or []) if str(o).strip()][:10]
    if kind == "poll" and len(opts) < 2:
        raise ValueError("В опросе нужно минимум два варианта")
    starts = data.get("starts_at")
    if isinstance(starts, str) and starts:
        try:
            starts = datetime.fromisoformat(starts.replace("Z", "+00:00"))
            if starts.tzinfo is None:
                starts = starts.replace(tzinfo=timezone.utc)
        except ValueError as exc:
            raise ValueError("Неверная дата мероприятия") from exc
    else:
        starts = None
    r = await pool.fetchrow(
        """INSERT INTO cb_events(community_id, kind, section_key, title, details, options, starts_at)
           VALUES($1,$2,$3,$4,$5,$6::jsonb,$7) RETURNING *""",
        community_id, kind, str(data.get("section_key") or "")[:40], title,
        str(data.get("details") or "")[:3000], json.dumps(opts, ensure_ascii=False), starts)
    return _row(r)


async def event_list(pool: asyncpg.Pool, community_id: int, *, limit: int = 50,
                     offset: int = 0) -> dict[str, Any]:
    """Опросы и мероприятия СТРАНИЦЕЙ и с итогом (раньше — молча первые 200)."""
    limit, offset = _page(limit, offset)
    total = int(await pool.fetchval(
        "SELECT count(*) FROM cb_events WHERE community_id=$1", community_id) or 0)
    rows = await pool.fetch(
        "SELECT * FROM cb_events WHERE community_id=$1 "
        "ORDER BY created_at DESC LIMIT $2 OFFSET $3",
        community_id, limit, offset)
    out = []
    for r in rows:
        d = _row(r)
        if isinstance(d.get("options"), str):
            d["options"] = json.loads(d["options"] or "[]")
        out.append(d)
    return {"items": out, "total": total}


def _event_when(ev: dict[str, Any]) -> str:
    dt = ev.get("starts_at")
    if not dt:
        return ""
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt)
    return dt.astimezone(timezone(timedelta(hours=3))).strftime("%d.%m.%Y %H:%M") + " (МСК)"


def event_text(ev: dict[str, Any]) -> str:
    parts = [f"📅 {ev['title']}"]
    when = _event_when(ev)
    if when:
        parts.append("Когда: " + when)
    if ev.get("details"):
        parts += ["", ev["details"]]
    return "\n".join(parts)[:4096]


def event_post(ev: dict[str, Any]):
    """Событие для оформленной публикации: заголовок, время цитатой, описание."""
    from services import community_post_format as pf
    return pf.event_post(ev["title"], _event_when(ev), ev.get("details") or "")


# ── Закрытые клубы ───────────────────────────────────────────────────────────

async def club_save(pool: asyncpg.Pool, community_id: int, tg_chat_id: int, title: str,
                    rule: dict[str, Any]) -> dict[str, Any]:
    access = {"verified": bool(rule.get("verified", True)),
              "min_reputation": max(0, int(rule.get("min_reputation") or 0)),
              "roles": [r for r in (rule.get("roles") or []) if r in ROLES]}
    r = await pool.fetchrow(
        """INSERT INTO cb_clubs(community_id, tg_chat_id, title, access_rule) VALUES($1,$2,$3,$4::jsonb)
           ON CONFLICT (community_id, tg_chat_id) DO UPDATE SET title=EXCLUDED.title,
             access_rule=EXCLUDED.access_rule RETURNING *""",
        community_id, tg_chat_id, title[:128], json.dumps(access))
    return _row(r)


async def club_list(pool: asyncpg.Pool, community_id: int) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        """SELECT c.*, (SELECT COUNT(*) FROM cb_club_invites i WHERE i.club_id=c.id) AS invited
           FROM cb_clubs c WHERE community_id=$1 ORDER BY id""", community_id)
    out = []
    for r in rows:
        d = _row(r)
        if isinstance(d.get("access_rule"), str):
            d["access_rule"] = json.loads(d["access_rule"] or "{}")
        out.append(d)
    return out


def club_eligible(member: dict[str, Any], rule: dict[str, Any]) -> tuple[bool, str]:
    if member.get("banned"):
        return False, "участник заблокирован"
    if rule.get("verified") and not member.get("verified"):
        return False, "нужна верификация"
    if int(member.get("reputation") or 0) < int(rule.get("min_reputation") or 0):
        return False, f"нужна репутация от {rule.get('min_reputation')}"
    roles = rule.get("roles") or []
    if roles and member.get("role") not in roles:
        return False, "нужна роль: " + ", ".join(ROLES[r] for r in roles)
    return True, ""


async def club_eligible_members(pool: asyncpg.Pool, community_id: int, club_id: int) -> list[dict[str, Any]]:
    club = await pool.fetchrow("SELECT * FROM cb_clubs WHERE id=$1 AND community_id=$2", club_id, community_id)
    if not club:
        return []
    rule = json.loads(club["access_rule"]) if isinstance(club["access_rule"], str) else dict(club["access_rule"])
    invited = {r["tg_user_id"]: r["invite_link"] for r in await pool.fetch(
        "SELECT tg_user_id, invite_link FROM cb_club_invites WHERE club_id=$1", club_id)}
    rows = await pool.fetch("SELECT * FROM cb_members WHERE community_id=$1 AND NOT banned", community_id)
    out = []
    for r in rows:
        m = _row(r)
        ok, why = club_eligible(m, rule)
        if ok:
            m["invite_link"] = invited.get(m["tg_user_id"], "")
            out.append(m)
    return out


# ── Модерация и журнал ───────────────────────────────────────────────────────

async def mod_log(pool: asyncpg.Pool, community_id: int, actor: str, action: str,
                  target_user_id: Optional[int], details: str = "") -> None:
    try:
        await pool.execute(
            "INSERT INTO cb_mod_log(community_id, actor, action, target_user_id, details) VALUES($1,$2,$3,$4,$5)",
            community_id, actor[:64], action[:40], target_user_id, details[:500])
    except Exception:  # noqa: BLE001 - журнал не должен ронять действие
        log.warning("cb_mod_log: запись не удалась", exc_info=True)


_MOD_ACTIONS = {"core_on": "Ядро включено", "core_off": "Ядро выключено", "core_seat": "Место первого состава",
                "core_seat_off": "Место отозвано", "core_paid": "Оплата доступа", "core_removed": "Исключён по сроку",
                "core_status": "Статус за вклад", "member": "Участник", "listing_approve": "Публикация одобрена",
                "listing_reject": "Публикация отклонена", "listing_close": "Публикация закрыта",
                "draft_publish": "Материал ИИ опубликован", "draft_reject": "Материал ИИ отклонён",
                "club_invite": "Приглашение в клуб"}


async def mod_log_list(pool: asyncpg.Pool, community_id: int, limit: int = 100) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        "SELECT * FROM cb_mod_log WHERE community_id=$1 ORDER BY created_at DESC LIMIT $2",
        community_id, max(1, min(limit, 500)))
    out = []
    for r in rows:
        d = _row(r)
        d["action_label"] = _MOD_ACTIONS.get(d["action"], d["action"])
        out.append(d)
    return out


# ── Аналитика ────────────────────────────────────────────────────────────────

async def analytics(pool: asyncpg.Pool, community_id: int, cfg: dict[str, Any],
                    threads: dict[str, Optional[int]], days: int = 30) -> dict[str, Any]:
    """Сводка развития: участники, активность по дням и разделам, неактивные разделы."""
    days = max(7, min(int(days or 30), 180))
    # Пять независимых выборок — одним кругом: база в другом регионе, по
    # очереди они стоили ~0,7 с (прод 17.12.2026).
    m, daily, thread_rows, listings, top = await asyncio.gather(
        pool.fetchrow(
            """SELECT COUNT(*) FILTER (WHERE in_chat) AS members,
                      COUNT(*) FILTER (WHERE in_chat AND joined_at > now()-interval '7 days') AS new_7d,
                      COUNT(*) FILTER (WHERE last_seen_at > now()-interval '7 days' AND messages>0) AS active_7d,
                      COUNT(*) FILTER (WHERE verified) AS verified,
                      COUNT(*) FILTER (WHERE specialization<>'' OR company<>'') AS profiles
               FROM cb_members WHERE community_id=$1""", community_id),
        pool.fetch(
            """SELECT day, SUM(messages) AS messages, SUM(joins) AS joins, SUM(leaves) AS leaves
               FROM cb_activity_daily WHERE community_id=$1 AND day > CURRENT_DATE - $2::int
               GROUP BY day ORDER BY day""", community_id, days),
        pool.fetch(
            """SELECT thread_id, SUM(messages) AS messages FROM cb_activity_daily
               WHERE community_id=$1 AND day > CURRENT_DATE - $2::int GROUP BY thread_id""",
            community_id, days),
        pool.fetchrow(
            """SELECT COUNT(*) FILTER (WHERE status='pending') AS pending,
                      COUNT(*) FILTER (WHERE status='published') AS published
               FROM cb_listings WHERE community_id=$1""", community_id),
        pool.fetch(
            """SELECT tg_user_id, full_name, username, reputation, messages, verified FROM cb_members
               WHERE community_id=$1 AND NOT banned ORDER BY reputation DESC, messages DESC LIMIT 10""",
            community_id),
    )
    per_thread = {int(r["thread_id"]): int(r["messages"] or 0) for r in thread_rows}
    sections = []
    for s in cfg.get("sections") or []:
        if not s.get("enabled", True) or s["key"] not in threads:
            continue
        tid = threads[s["key"]]
        msgs = per_thread.get(int(tid or 0), 0)
        sections.append({"key": s["key"], "title": f"{s.get('emoji', '')} {s['title']}".strip(),
                         "messages": msgs, "closed": bool(s.get("closed"))})
    open_secs = [s for s in sections if not s["closed"]]
    inactive = [s for s in open_secs if s["messages"] == 0]
    return {
        "days": days,
        "members": dict(m) if m else {},
        "daily": [{"day": r["day"].isoformat(), "messages": int(r["messages"] or 0),
                   "joins": int(r["joins"] or 0), "leaves": int(r["leaves"] or 0)} for r in daily],
        "sections": sorted(sections, key=lambda s: -s["messages"]),
        "inactive_sections": inactive,
        "listings": dict(listings) if listings else {},
        "top_members": [_row(r) for r in top],
    }
