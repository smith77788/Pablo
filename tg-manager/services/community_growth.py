"""Рост сообщества: каждый участник и каждый желающий приводит следующих.

ПЕТЛЯ. Человек подал заявку. Он видит, сколько мест первого состава осталось,
и два пути: заплатить или привести друзей. Личную ссылку получает даже тот,
кто ещё не вошёл, поэтому очередь на вход сама зовёт новых людей. Приведённые
видят тот же выбор и получают свои ссылки.

ЧТО ЗАСЧИТЫВАЕТСЯ. Не заявка и не вступление, а результат: друг оплатил вход
либо две недели состоит в группе и писал в трёх разных днях. Пустые аккаунты
поэтому ничего не дают. Человека засчитывают один раз и тому, кто привёл его
первым; тех, кто уже был в сообществе, не засчитывают.

НАГРАДА. `invite_seat` друзей — бессрочное место, пока они есть; у кого срок
оплачен, тому каждый друг добавляет `invite_days` дней.

Никому не пишем первыми: ссылку распространяют сами люди.
"""
from __future__ import annotations

import html
import logging
from typing import Any, Optional
from urllib.parse import quote

import asyncpg

from services import community_builder as cb

log = logging.getLogger(__name__)

STAY_DAYS = 14
ACTIVE_DAYS = 3
MILESTONES = (10, 25, 50, 75, 90, 100)      # процент занятых мест


def share_url(link: str, text: str) -> str:
    return f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(text)}"


async def personal_link(pool: asyncpg.Pool, tg_api, com: dict[str, Any], tg: int) -> str:
    """Личная ссылка с заявкой: одна на человека, создаётся по его просьбе."""
    have = await pool.fetchval("SELECT link FROM cb_core_invites WHERE community_id=$1 AND tg_user_id=$2",
                               com["id"], tg)
    if have:
        return have
    got = await tg_api.call("createChatInviteLink", chat_id=com["tg_chat_id"], creates_join_request=True,
                            name=f"друг {tg}"[:32])
    return await pool.fetchval(
        """INSERT INTO cb_core_invites(community_id, tg_user_id, link) VALUES($1,$2,$3)
           ON CONFLICT (community_id, tg_user_id) DO UPDATE SET link=cb_core_invites.link RETURNING link""",
        com["id"], tg, got["invite_link"])


async def remember_inviter(pool: asyncpg.Pool, community_id: int, invited: int, link: str) -> bool:
    """Записать, кто привёл. Первый привёл — первый и считается; бывшие и
    нынешние участники сообщества новыми людьми не становятся."""
    if not link:
        return False
    return await pool.execute(
        """INSERT INTO cb_core_referrals(community_id, invited_tg, inviter_tg)
           SELECT $1, $2, i.tg_user_id FROM cb_core_invites i
           WHERE i.community_id=$1 AND i.link=$3 AND i.tg_user_id <> $2
             AND NOT EXISTS (SELECT 1 FROM cb_members m WHERE m.community_id=$1 AND m.tg_user_id=$2)
             AND NOT EXISTS (SELECT 1 FROM cb_core_referrals r WHERE r.community_id=$1
                             AND r.invited_tg=i.tg_user_id AND r.inviter_tg=$2)
           ON CONFLICT DO NOTHING""", community_id, invited, link) == "INSERT 0 1"


async def progress(pool: asyncpg.Pool, community_id: int, tg: int) -> dict[str, int]:
    r = await pool.fetchrow(
        "SELECT COUNT(*) AS came, COUNT(counted_at) AS counted FROM cb_core_referrals "
        "WHERE community_id=$1 AND inviter_tg=$2", community_id, tg)
    return {"came": int(r["came"]), "counted": int(r["counted"])}


async def credit(pool: asyncpg.Pool, s: dict[str, Any], invited: int) -> Optional[dict[str, Any]]:
    """Друг засчитан: отметить один раз и выдать награду тому, кто привёл."""
    from services import community_core as core
    cid = s["community_id"]
    async with pool.acquire() as conn, conn.transaction():
        s = await core._lock(conn, cid)
        inviter = await conn.fetchval(
            "UPDATE cb_core_referrals SET counted_at=now() WHERE community_id=$1 AND invited_tg=$2 "
            "AND counted_at IS NULL RETURNING inviter_tg", cid, invited)
        if not inviter:
            return None
        n = int(await conn.fetchval("SELECT COUNT(*) FROM cb_core_referrals WHERE community_id=$1 AND inviter_tg=$2 "
                                    "AND counted_at IS NOT NULL", cid, inviter))
        had = await conn.fetchval("SELECT seat_no FROM cb_core_seats WHERE community_id=$1 AND tg_user_id=$2 "
                                  "AND revoked_at IS NULL", cid, inviter)
        blocked = await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM cb_members WHERE community_id=$1 AND tg_user_id=$2 AND banned) "
            "OR EXISTS (SELECT 1 FROM cb_core_seats WHERE community_id=$1 AND tg_user_id=$2 "
            "AND revoked_at IS NOT NULL)", cid, inviter)
        seat = until = None
        if not had and not blocked and s["invite_seat"] and n >= s["invite_seat"]:
            seat = await core._seat(conn, s, inviter, "invite")
        if not had and not seat and s["invite_days"]:
            until = await conn.fetchval(
                """UPDATE cb_core_access SET until=GREATEST(until, now()) + make_interval(days => $3),
                     remind_stage=0, updated_at=now()
                   WHERE community_id=$1 AND tg_user_id=$2 AND removed_at IS NULL RETURNING until""",
                cid, inviter, s["invite_days"])
    return {"inviter": int(inviter), "counted": n, "seat_no": seat, "until": until, "had_seat": bool(had)}


async def reward(pool: asyncpg.Pool, tg_api, com: dict[str, Any], s: dict[str, Any], invited: int) -> bool:
    """Засчитать друга, сообщить пригласившему и впустить, если заслужил место."""
    from services import community_core as core
    got = await credit(pool, s, invited)
    if not got:
        return False
    title = html.escape(com["title"])
    if got["seat_no"]:
        await core.let_in(tg_api, s, com["tg_chat_id"], got["inviter"],
                          f"🎉 Друзей с вами: {got['counted']}. "
                          + core.welcome_text(com["title"], seat_no=got["seat_no"]))
        await core.sync_tag(pool, tg_api, com, s, got["inviter"])
        return True
    text = f"👥 Ваш друг теперь в «{title}». Всего с вами: {got['counted']}."
    left = s["invite_seat"] - got["counted"]
    if got["until"]:
        text += f" Доступ продлён до {got['until']:%d.%m.%Y}."
    if not got["had_seat"] and s["invite_seat"] and left > 0:
        text += f" До бесплатного бессрочного места осталось: {left}."
    try:
        await tg_api.call("sendMessage", chat_id=got["inviter"], text=text, parse_mode="HTML")
    except cb.TgError:
        log.info("community_growth: сообщение пригласившему не доставлено community=%s", com["id"])
    return True


async def count_settled(pool: asyncpg.Pool, tg_api, com: dict[str, Any], s: dict[str, Any]) -> int:
    """Вошедшие без оплаты засчитываются, когда прижились."""
    rows = await pool.fetch(
        """SELECT r.invited_tg FROM cb_core_referrals r
           JOIN cb_members m ON m.community_id=r.community_id AND m.tg_user_id=r.invited_tg
           WHERE r.community_id=$1 AND r.counted_at IS NULL AND m.in_chat AND NOT m.banned
             AND m.joined_at < now() - make_interval(days => $2)
             AND (SELECT COUNT(*) FROM cb_core_activity a WHERE a.community_id=$1
                  AND a.tg_user_id=r.invited_tg) >= $3
           ORDER BY r.created_at LIMIT 100""", com["id"], STAY_DAYS, ACTIVE_DAYS)
    n = 0
    for r in rows:
        n += await reward(pool, tg_api, com, s, r["invited_tg"])
    return n


def invite_text(title: str, *, free: int, limit: int) -> str:
    if free > 0:
        return f"Собирается первый состав «{title}»: свободно {free} мест из {limit}, доступ бессрочный."
    return f"Присоединяйся к «{title}»."


async def invite_card(pool: asyncpg.Pool, tg_api, com: dict[str, Any], s: dict[str, Any],
                      tg: int) -> tuple[str, dict[str, Any]]:
    """Личная ссылка, ход и кнопка «Поделиться» — для команды и для заявки."""
    from services import community_core as core
    link = await personal_link(pool, tg_api, com, tg)
    st, got = await core.standing(pool, s, tg), await progress(pool, com["id"], tg)
    async with pool.acquire() as conn:
        free = max(0, s["founder_limit"] - await core.taken(conn, com["id"]))
    text = [f"👥 <b>Приглашение в «{html.escape(com['title'])}»</b>"]
    if st["seat_no"]:
        text.append(f"Ваше место в первом составе №{st['seat_no']}.")
    elif s["invite_seat"] and free:
        text.append(f"Приведите друзей: {s['invite_seat']}, и {'бессрочное место ваше бесплатно' if (s['join_stars'] or s.get('join_usdt')) else 'место в первом составе ваше'}. Уже засчитано: "
                    f"{got['counted']}.")
    if st["until"] and not st["seat_no"] and s["invite_days"]:
        text.append(f"Каждый друг продлевает ваш доступ на {s['invite_days']} дн.")
    text.append(f"Пришли по ссылке: {got['came']}, засчитано: {got['counted']}. Друг засчитывается, когда оплатит "
                f"вход или приживётся: {STAY_DAYS} дней в группе и сообщения в {ACTIVE_DAYS} разных днях.")
    text.append(link)
    share = share_url(link, invite_text(com["title"], free=free, limit=s["founder_limit"]))
    return "\n\n".join(text), {"inline_keyboard": [[{"text": "Поделиться с друзьями", "url": share}]]}


def _taken_pct(seats: int, limit: int) -> int:
    return max([m for m in MILESTONES if limit and seats * 100 >= m * limit], default=0)


async def announce_launch(pool: asyncpg.Pool, tg_api, com: dict[str, Any], s: dict[str, Any]) -> bool:
    """Одно сообщение в группу при первом запуске: что изменилось для каждого
    и что сделать прямо сейчас. Взятые на старте рубежи отдельно не объявляются."""
    seats = int(await pool.fetchval("SELECT COUNT(*) FROM cb_core_seats WHERE community_id=$1 AND revoked_at IS NULL",
                                    com["id"]) or 0)
    if not s["milestones"] or not s["founder_limit"]:
        return False
    await pool.execute("UPDATE cb_core_settings SET milestone_done=$2 WHERE community_id=$1",
                       com["id"], _taken_pct(seats, s["founder_limit"]))
    text = (f"🏅 <b>В «{html.escape(com['title'])}» открыт первый состав</b>\n\n"
            f"Мест: {s['founder_limit']}. Кто уже здесь, получает место без условий: напишите в группу любое "
            "сообщение, и в ближайшие минуты рядом с вашим именем появится метка "
            f"«{html.escape(s['label_founder'])}».\n\n")
    if s["invite_seat"]:
        text += f"Новым участникам место дают друзья: приведите {s['invite_seat']}, и оно ваше. "
    text += "Ваш номер и статусы — /level, личная ссылка для друзей — /invite."
    try:
        await tg_api.call("sendMessage", chat_id=com["tg_chat_id"], text=text, parse_mode="HTML", reply_markup={
            "inline_keyboard": [[{"text": "Моя ссылка для друзей", "callback_data": f"cbgr:{com['id']}"}]]})
    except cb.TgError as e:
        log.info("community_growth: запуск не объявлен community=%s: %s", com["id"], e.description)
        return False
    return True


async def milestone(pool: asyncpg.Pool, tg_api, com: dict[str, Any], s: dict[str, Any]) -> int:
    """Рубеж набора — одно сообщение в группу с кнопкой «Позвать». Отметка до
    отправки; за один проход объявляется только старший из взятых рубежей."""
    if not s["milestones"] or not s["founder_limit"] or not s["gate_link"]:
        return 0
    seats = int(await pool.fetchval("SELECT COUNT(*) FROM cb_core_seats WHERE community_id=$1 AND revoked_at IS NULL",
                                    com["id"]) or 0)
    done = _taken_pct(seats, s["founder_limit"])
    if not done or not await pool.fetchval(
            "UPDATE cb_core_settings SET milestone_done=$2 WHERE community_id=$1 AND milestone_done < $2 RETURNING 1",
            com["id"], done):
        return 0
    left = s["founder_limit"] - seats
    text = (f"🏁 Первый состав собран: {seats}. Спасибо всем, кто звал своих." if left <= 0 else
            f"🚀 Нас уже {seats} из {s['founder_limit']}. Осталось мест с бессрочным доступом: {left}.\n\n"
            "Позовите тех, кого здесь не хватает. Личная ссылка — /invite.")
    share = share_url(s["gate_link"], invite_text(com["title"], free=max(0, left), limit=s["founder_limit"]))
    try:
        await tg_api.call("sendMessage", chat_id=com["tg_chat_id"], text=text, reply_markup={
            "inline_keyboard": [[{"text": "Позвать", "url": share}]]})
    except cb.TgError as e:
        log.info("community_growth: рубеж не объявлен community=%s: %s", com["id"], e.description)
    return done


async def engine_button(pool: asyncpg.Pool, owner_id: int, s: dict[str, Any], bot_username: str) -> list[dict[str, str]]:
    """Ряд с кнопкой «Сделать такое сообщество»: новый владелец приходит по
    партнёрской ссылке того, в чьём сообществе он её увидел."""
    if not s["promote_engine"] or not bot_username:
        return []
    try:
        from database import db
        code = await db.get_or_create_referral_code(pool, owner_id)
    except Exception:  # noqa: BLE001 — кнопка необязательна
        log.debug("community_growth: партнёрский код недоступен", exc_info=True)
        return []
    return [{"text": "Сделать такое сообщество себе", "url": f"https://t.me/{bot_username}?start={code}"}]


async def leaders(pool: asyncpg.Pool, community_id: int) -> list[dict[str, Any]]:
    return [dict(r) for r in await pool.fetch(
        """SELECT r.inviter_tg AS tg_user_id, COUNT(*) AS came, COUNT(r.counted_at) AS counted,
                  COALESCE(MAX(NULLIF(m.full_name,'')), MAX(m.username), '') AS name
           FROM cb_core_referrals r
           LEFT JOIN cb_members m ON m.community_id=r.community_id AND m.tg_user_id=r.inviter_tg
           WHERE r.community_id=$1 GROUP BY r.inviter_tg ORDER BY 3 DESC, 2 DESC LIMIT 20""", community_id)]
