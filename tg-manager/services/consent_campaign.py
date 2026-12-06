"""Кампания-приглашение по базе согласий: ссылка ботом и автоодобрение заявок.

Почему бот, а не флот. Человек, который сам запускал бота владельца, может
получить от этого бота сообщение через Bot API (~30 сообщений/с на бота), и это
не тратит ни одного действия аккаунтов флота и не копит на них жалобы. Флот
остаётся для тех, кто бота не запускал (`consent_base.reconcile` → via_fleet),
и работает в своих суточных лимитах обычным инвайтером.

Как устроено:
* бот-админ целевого чата создаёт ссылку-ЗАЯВКУ (creates_join_request) с именем
  кампании — по ней видно, что человек пришёл именно по приглашению;
* получатели — подписчики ботов владельца, которые есть в базе согласий и не
  отказались (`contact_opt_out`); каждому одно сообщение, от одного бота;
* отметка «приглашение назначено» (`consent_campaign_recipients`) ставится ДО
  постановки рассылки и уникальна на (владелец, чат, человек): повторный
  запуск в тот же чат этого человека второй раз не позовёт;
* рассылка идёт обычной операцией `run_broadcast` (журнал доставок, стоп,
  возобновление после рестарта — всё её);
* заявка по ссылке кампании от человека из базы одобряется автоматически и
  пишется в `consent_campaign_joins`; остальные заявки — владельцу, как было.

Отписка: «стоп» боту уже снимает человека с цепочек (`auto_responder`), а
теперь ещё и кладёт его в `contact_opt_out` — он выпадает из всех будущих
приглашений и инвайтов.
"""
from __future__ import annotations

import json
import logging

log = logging.getLogger(__name__)

STOP_HINT = "Чтобы больше не получать приглашений, напишите боту «стоп»."
MAX_TEXT = 3500


class CampaignError(Exception):
    """Отказ запуска с текстом для владельца (по-русски)."""


def render_text(text: str) -> str:
    body = (text or "").strip()
    if STOP_HINT not in body:
        body = body + "\n\n" + STOP_HINT
    return body


def assign_recipients(consent_targets: set[str], bot_users: list[dict],
                      opted_out: set[str], already: set[int],
                      prefer_bot_id: int | None = None) -> dict[int, list[int]]:
    """Чистая раздача: {bot_id: [user_id, …]} — каждый человек ровно одному боту.

    Человек берётся, если он в базе согласий по id или по @username, не
    отказался (ни по id, ни по нику) и ему в этот чат ещё не назначали.
    Бот-владелец ссылки идёт первым: его сообщение выглядит самым ожидаемым.
    """
    rows = sorted(bot_users, key=lambda r: (int(r["bot_id"]) != (prefer_bot_id or 0),
                                            int(r["bot_id"])))
    taken: set[int] = set(int(x) for x in already)
    out: dict[int, list[int]] = {}
    for r in rows:
        uid = int(r["user_id"])
        if uid in taken:
            continue
        uname = ("@" + str(r["username"]).lower()) if r.get("username") else None
        keys = {str(uid)} | ({uname} if uname else set())
        if not (keys & consent_targets):
            continue
        if keys & opted_out:
            continue
        taken.add(uid)
        out.setdefault(int(r["bot_id"]), []).append(uid)
    return out


async def _bot_token(pool, owner_id: int, bot_id: int) -> str:
    row = await pool.fetchrow(
        "SELECT token FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND is_active=TRUE",
        int(bot_id), int(owner_id))
    if not row:
        raise CampaignError("Бот не найден среди ваших подключённых ботов")
    from services.token_vault import decrypt_token
    return decrypt_token(row["token"] or "")


async def _create_link(http, token: str, chat: str, name: str) -> dict:
    from services import bot_api
    from services.bot_event_notify import join_error_ru
    chat_ref = chat.strip()
    if chat_ref.startswith("https://t.me/") or chat_ref.startswith("t.me/"):
        chat_ref = "@" + chat_ref.rsplit("/", 1)[-1]
    info = await bot_api._call(http, token, "getChat", chat_id=chat_ref)
    if not info.get("ok"):
        raise CampaignError("Бот не видит этот чат: " + join_error_ru(
            str(info.get("description") or "")))
    chat_obj = info.get("result") or {}
    link = await bot_api._call(http, token, "createChatInviteLink",
                               chat_id=chat_obj.get("id"), name=name[:32],
                               creates_join_request=True)
    if not link.get("ok"):
        raise CampaignError(
            "Не удалось создать ссылку — бот должен быть админом с правом "
            "приглашать: " + join_error_ru(str(link.get("description") or "")))
    return {"chat_id": int(chat_obj["id"]), "title": chat_obj.get("title") or "",
            "invite_link": (link.get("result") or {}).get("invite_link") or ""}


async def launch(pool, http, owner_id: int, *, chat: str, link_bot_id: int,
                 text: str) -> dict:
    """Создать ссылку-заявку и поставить рассылку ботами. → сводка запуска."""
    from services import contact_opt_out, operation_bus
    text = (text or "").strip()
    if not text:
        raise CampaignError("Напишите текст приглашения")
    if len(text) > MAX_TEXT:
        raise CampaignError(f"Текст длиннее {MAX_TEXT} символов")
    if not (chat or "").strip():
        raise CampaignError("Укажите канал или группу")
    consent = {r["target"] for r in await pool.fetch(
        "SELECT target FROM consent_contacts WHERE owner_id=$1", int(owner_id))}
    if not consent:
        raise CampaignError("База согласий пуста — сначала загрузите её")
    token = await _bot_token(pool, owner_id, link_bot_id)
    # Отказы читаются СТРОГО: пустой набор на сбое базы означал бы
    # «никто не отказывался», и приглашение ушло бы тому, кто просил не писать.
    opted = await contact_opt_out.load_opted_out(pool, owner_id, strict=True)
    made = await _create_link(http, token, chat, "Приглашение по согласию")
    if not made["invite_link"]:
        raise CampaignError("Telegram не вернул ссылку — попробуйте ещё раз")
    full_text = render_text(text)
    camp_id = await pool.fetchval(
        "INSERT INTO consent_campaigns(owner_id, chat_id, chat_title, link_bot_id, "
        "invite_link, message_text) VALUES($1,$2,$3,$4,$5,$6) RETURNING id",
        int(owner_id), made["chat_id"], made["title"], int(link_bot_id),
        made["invite_link"], full_text)
    already = {int(r["user_id"]) for r in await pool.fetch(
        "SELECT user_id FROM consent_campaign_recipients WHERE owner_id=$1 AND chat_id=$2",
        int(owner_id), made["chat_id"])}
    bot_users = [dict(r) for r in await pool.fetch(
        "SELECT bu.bot_id, bu.user_id, bu.username FROM bot_users bu "
        "JOIN managed_bots mb ON mb.bot_id=bu.bot_id "
        "WHERE mb.added_by=$1 AND mb.is_active=TRUE AND bu.is_active=TRUE "
        "AND COALESCE(bu.is_blocked, FALSE)=FALSE AND COALESCE(bu.suspect, FALSE)=FALSE",
        int(owner_id))]
    plan = assign_recipients(consent, bot_users, opted, already, int(link_bot_id))
    buttons = [{"text": "Вступить", "url": made["invite_link"]}]
    op_ids, total, failed_bots = [], 0, 0
    for bot_id, uids in plan.items():
        # Отметка ДО постановки: вставились — значит этим людям ещё не
        # назначали; кого вернул конфликт, тот уже назначен другим запуском.
        rows = await pool.fetch(
            "INSERT INTO consent_campaign_recipients(campaign_id, owner_id, chat_id, "
            "user_id, bot_id) SELECT $1,$2,$3,u,$4 FROM unnest($5::bigint[]) AS u "
            "ON CONFLICT DO NOTHING RETURNING user_id",
            camp_id, int(owner_id), made["chat_id"], int(bot_id), uids)
        mine = [int(r["user_id"]) for r in rows]
        if not mine:
            continue
        try:
            op_id = await operation_bus.submit(
                pool, owner_id, "run_broadcast",
                {"bot_id": int(bot_id), "text": full_text, "user_ids": mine,
                 "buttons": buttons},
                total_items=len(mine),
                label=f"Приглашение по согласию: {made['title'][:40]}")
        except Exception:
            log.exception("consent_campaign: рассылка бота %s не поставлена", bot_id)
            # Не поставили — снимаем отметку, иначе эти люди не получат
            # приглашение и при следующем запуске.
            await pool.execute(
                "DELETE FROM consent_campaign_recipients WHERE campaign_id=$1 AND bot_id=$2",
                camp_id, int(bot_id))
            failed_bots += 1
            continue
        op_ids.append(int(op_id))
        total += len(mine)
    await pool.execute(
        "UPDATE consent_campaigns SET op_ids=$2::jsonb, recipients=$3 WHERE id=$1",
        camp_id, json.dumps(op_ids), total)
    return {"campaign_id": camp_id, "chat_title": made["title"],
            "invite_link": made["invite_link"], "recipients": total,
            "bots": len(op_ids), "failed_bots": failed_bots}


async def try_auto_approve(pool, http, token: str, cjr: dict) -> bool:
    """Заявка по ссылке кампании от человека из базы согласий → одобрить.

    True — заявка одобрена здесь, уведомлять владельца не нужно. False —
    обычный путь (ссылка не наша, человека нет в базе, он отказался, сбой).
    """
    link = ((cjr or {}).get("invite_link") or {}).get("invite_link") or ""
    user = (cjr or {}).get("from") or {}
    chat = (cjr or {}).get("chat") or {}
    if not link or not user.get("id") or not chat.get("id"):
        return False
    try:
        camp = await pool.fetchrow(
            "SELECT id, owner_id, chat_id FROM consent_campaigns WHERE invite_link=$1", link)
        if not camp or int(camp["chat_id"]) != int(chat["id"]):
            return False
        keys = [str(int(user["id"]))]
        if user.get("username"):
            keys.append("@" + str(user["username"]).lower())
        hit = await pool.fetchval(
            "SELECT 1 FROM consent_contacts WHERE owner_id=$1 AND target = ANY($2::text[]) "
            "AND NOT EXISTS (SELECT 1 FROM contact_opt_out o WHERE o.owner_id=$1 "
            "AND o.target = ANY($2::text[])) LIMIT 1",
            int(camp["owner_id"]), keys)
        if not hit:
            return False
        from services import bot_api
        res = await bot_api._call(http, token, "approveChatJoinRequest",
                                  chat_id=int(chat["id"]), user_id=int(user["id"]))
        if not res.get("ok"):
            log.info("consent_campaign: заявка %s не одобрена: %s",
                     user.get("id"), res.get("description"))
            return False
        await pool.execute(
            "INSERT INTO consent_campaign_joins(campaign_id, user_id) VALUES($1,$2) "
            "ON CONFLICT DO NOTHING", int(camp["id"]), int(user["id"]))
        return True
    except Exception:
        log.exception("consent_campaign: автоодобрение заявки")
        return False


async def report(pool, owner_id: int, limit: int = 10) -> list[dict]:
    """Кампании владельца: назначено, доставлено, вступило, отписалось."""
    camps = await pool.fetch(
        "SELECT id, chat_title, invite_link, recipients, op_ids, created_at "
        "FROM consent_campaigns WHERE owner_id=$1 ORDER BY created_at DESC LIMIT $2",
        int(owner_id), int(limit))
    out = []
    for c in camps:
        ops = c["op_ids"]
        if isinstance(ops, str):
            ops = json.loads(ops or "[]")
        delivered = await pool.fetchval(
            "SELECT COUNT(*) FROM broadcast_delivery_log dl "
            "JOIN consent_campaign_recipients r ON r.user_id=dl.user_id AND r.campaign_id=$1 "
            "WHERE dl.broadcast_id IN (SELECT (params->>'broadcast_id')::bigint "
            "FROM operation_queue WHERE id = ANY($2::bigint[]) AND owner_id=$3 "
            "AND params ? 'broadcast_id')",
            int(c["id"]), [int(x) for x in ops], int(owner_id)) if ops else 0
        joined = await pool.fetchval(
            "SELECT COUNT(*) FROM consent_campaign_joins WHERE campaign_id=$1", int(c["id"]))
        unsub = await pool.fetchval(
            "SELECT COUNT(*) FROM contact_opt_out o JOIN consent_campaign_recipients r "
            "ON o.target = r.user_id::text WHERE r.campaign_id=$1 AND o.owner_id=$2 "
            "AND o.created_at >= $3",
            int(c["id"]), int(owner_id), c["created_at"])
        out.append({"id": int(c["id"]), "chat_title": c["chat_title"] or "",
                    "invite_link": c["invite_link"], "recipients": int(c["recipients"]),
                    "delivered": int(delivered or 0), "joined": int(joined or 0),
                    "opted_out": int(unsub or 0), "created_at": c["created_at"].isoformat()})
    return out


async def fleet_remainder(pool, owner_id: int) -> list[str]:
    """Цели базы, которым бот написать не может и которые не отказались, —
    их добавляет флот обычным инвайтом (лимиты и «ссылка в ЛС» — его)."""
    from services import consent_base, contact_opt_out
    targets = [r["target"] for r in await pool.fetch(
        "SELECT target FROM consent_contacts WHERE owner_id=$1 ORDER BY imported_at, target",
        int(owner_id))]
    bot_rows = await pool.fetch(
        "SELECT bu.user_id, lower(bu.username) AS username FROM bot_users bu "
        "JOIN managed_bots mb ON mb.bot_id=bu.bot_id "
        "WHERE mb.added_by=$1 AND mb.is_active=TRUE AND bu.is_active=TRUE",
        int(owner_id))
    opted = await contact_opt_out.load_opted_out(pool, owner_id, strict=True)
    split = consent_base.split_by_channel(
        targets, {int(r["user_id"]) for r in bot_rows},
        {"@" + r["username"] for r in bot_rows if r["username"]}, opted)
    return split["via_fleet"]
