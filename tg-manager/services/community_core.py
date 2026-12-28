"""Ядро сообщества: места первого состава, вход и продление, статусы, метки.

ЧТО ДЕЛАЕТ САМ, БЕЗ ВЛАДЕЛЬЦА:
  • ведёт счёт мест первого состава и выдаёт номера; два человека не займут
    последнее место — на время оплаты место держится за тем, кто открыл счёт;
  • на заявку в группу отвечает сам: своих впускает, новому присылает условия
    и счёт, после оплаты впускает без участия человека;
  • возвращает бывших участников бесплатным местом;
  • считает вклад (`community_contribution`), предлагает или сам выдаёт статусы
    «ядро» и «связной» и снимает их не сразу, а после месяца ниже порога;
  • ставит метки рядом с именем (setChatMemberTag) и запрещает участникам
    менять их себе;
  • напоминает о продлении, а тех, кто держит статус за вклад, от платы
    освобождает.

ДЕНЬГИ. С 26.12.2026 платный вход оплачивается в USDT (TRC-20): человек
переводит сумму до цента на кошелёк ВЛАДЕЛЬЦА сообщества (usdt_wallet в
настройках), автопроверка (services/payment_checker) узнаёт перевод по сумме и
сама впускает (`confirm_usdt_payment`). Деньги идут владельцу, не нам.
Звёзды (счёт от бота владельца, `on_payment` из `auto_responder`) остались за
рубильником services/stars_payments и по умолчанию не выставляются; уже
выставленные счета и оплаченный доступ работают. Ключ повтора — `charge_id`
(для USDT — «usdt:» + хэш транзакции).

ГРАНИЦЫ. Исключить движок может только того, у кого был оплаченный срок и он
вышел вместе с отсрочкой; кто за вход не платил, того неоплата не касается.
Отметка об исключении ставится до вызова Telegram.
"""
from __future__ import annotations

import html
import json
import logging
import random
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import asyncpg

from services import community_builder as cb
from services import community_contribution as contrib
from services import community_society as soc

log = logging.getLogger(__name__)

PAYLOAD = "cbcore:"
HOLD_MINUTES = 15
USDT_HOLD_MINUTES = 60      # перевод USDT идёт минуты: место и сумма держатся дольше
RENEW_HOLD_DAYS = 14        # ссылка из напоминания должна пережить отсрочку
SCORE_EVERY_HOURS = 6
LAPSE_DAYS = 30             # сколько вклад должен быть ниже порога до снятия
REPROPOSE_DAYS = 30
MERIT_GRACE_DAYS = 14       # срок после снятия статуса, чтобы успеть оплатить
REMIND_DAYS = 5
REMOVE_FIRST_RUN = 3        # канарейка: первый прогон исключает не больше
REMOVE_PER_RUN = 20
INVITE_BACK_PER_RUN = 50
SUBSCRIPTION_DAYS = 30      # подписка звёздами в Telegram бывает только месячной
TAG_MAX = 16

STATUS_FIELD = {"core": "label_core", "node": "label_node"}
STATE_LABELS = {"proposed": "ждёт решения", "active": "действует", "rejected": "отклонён", "lapsed": "снят"}
SOURCE_LABELS = {"payment": "оплата", "return": "возвращение", "launch": "при запуске", "owner": "выдал владелец",
                 "invite": "за приглашённых друзей"}
_EDITABLE = {
    "founder_limit": (0, 200000), "join_stars": (0, 10000), "renew_stars": (0, 10000),
    "join_usdt": (0, 100000), "renew_usdt": (0, 100000),
    "period_days": (1, 366), "grace_days": (1, 60), "core_min": (5, 1000), "node_min": (5, 1000),
    "invite_seat": (0, 100), "invite_days": (0, 365),
}
_FLAGS = ("open_entry", "status_covers_fee", "return_former", "auto_remove", "milestones", "promote_engine")
_LABELS = ("label_founder", "label_core", "label_node", "label_mod")


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── Настройки ────────────────────────────────────────────────────────────────

async def get_settings(pool, community_id: int) -> dict[str, Any]:
    r = await pool.fetchrow("SELECT * FROM cb_core_settings WHERE community_id=$1", community_id)
    if not r:
        await pool.execute("INSERT INTO cb_core_settings(community_id) VALUES($1) ON CONFLICT DO NOTHING",
                           community_id)
        r = await pool.fetchrow("SELECT * FROM cb_core_settings WHERE community_id=$1", community_id)
    return dict(r)


async def active_settings(pool, community_id: int) -> Optional[dict[str, Any]]:
    r = await pool.fetchrow("SELECT * FROM cb_core_settings WHERE community_id=$1 AND enabled", community_id)
    return dict(r) if r else None


def clean_label(value: Any) -> str:
    """Метка Telegram: 1–16 знаков, без эмодзи."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text or len(text) > TAG_MAX:
        raise ValueError(f"Метка — от 1 до {TAG_MAX} знаков")
    if not re.fullmatch(r"[\w .\-+&/#№]+", text):
        raise ValueError("В метке можно только буквы, цифры и простые знаки, без эмодзи")
    return text


async def save_settings(pool, owner_id: int, community_id: int, data: dict[str, Any]) -> dict[str, Any]:
    cur = await get_settings(pool, community_id)
    new: dict[str, Any] = {}
    for key, (lo, hi) in _EDITABLE.items():
        if key in data:
            try:
                v = int(data[key])
            except (TypeError, ValueError):
                raise ValueError("Введите целое число") from None
            if not lo <= v <= hi:
                raise ValueError(f"Допустимо от {lo} до {hi}")
            new[key] = v
    for key in _FLAGS:
        if key in data:
            new[key] = bool(data[key])
    for key in _LABELS:
        if key in data:
            new[key] = clean_label(data[key])
    if "autonomy" in data:
        if data["autonomy"] not in ("review", "auto"):
            raise ValueError("Неизвестный режим")
        new["autonomy"] = data["autonomy"]
    if "usdt_wallet" in data:
        from services import usdt_checkout
        wallet = str(data["usdt_wallet"] or "").strip()
        if wallet and not usdt_checkout.valid_wallet(wallet):
            raise ValueError("Это не адрес кошелька TRON: он начинается с T и длиной 34 знака")
        new["usdt_wallet"] = wallet
    if "bot_id" in data:
        bot_id = int(data["bot_id"]) if str(data["bot_id"] or "").strip().isdigit() else None
        if bot_id and not await pool.fetchval(
                "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND is_active", bot_id, owner_id):
            raise ValueError("Этот бот не подключён к вашему кабинету")
        new["bot_id"] = bot_id
    merged = {**cur, **new}
    labels = [merged[k].lower() for k in _LABELS]
    if len(set(labels)) != len(labels):
        raise ValueError("Метки должны отличаться друг от друга")
    if (merged.get("join_usdt") or merged.get("renew_usdt")) and not merged.get("usdt_wallet"):
        raise ValueError("Для платного входа в USDT укажите свой кошелёк TRC-20: деньги придут на него")
    if (merged["join_stars"] or merged["renew_stars"]) and not merged["bot_id"]:
        raise ValueError("Для платного входа выберите бота, на который придут звёзды")
    if new:
        sets = ", ".join(f"{k}=${i}" for i, k in enumerate(new, start=2))
        await pool.execute(f"UPDATE cb_core_settings SET {sets}, updated_at=now() WHERE community_id=$1",
                           community_id, *new.values())
    return await get_settings(pool, community_id)


def suggest_limit(members: int) -> int:
    """Мест первого состава для группы такого размера: своим хватит всем, а
    новым остаётся столько, чтобы набор было видно и он был достижим."""
    for v in (30, 50, 100, 200, 300, 500, 1000, 2000, 5000, 10000):
        if v >= members * 2:
            return v
    return min(members * 2, _EDITABLE["founder_limit"][1])


async def _launch(pool, tg, com: dict[str, Any], *, quick: bool) -> None:
    """Первое включение: места своим и одно объявление в группе, чтобы польза
    была видна сразу, а не когда наберутся новые люди."""
    from services import community_growth
    cid, chat_id = com["id"], com["tg_chat_id"]
    if quick:
        try:
            members = int(await tg.call("getChatMemberCount", chat_id=chat_id))
        except cb.TgError:
            members = 0
        if members:
            await pool.execute("UPDATE cb_core_settings SET founder_limit=$2 WHERE community_id=$1",
                               cid, suggest_limit(members))
    # Молчащих бот не видит, но администраторов Telegram называет: у владельца
    # место появится сразу, даже если группу подключили минуту назад.
    try:
        admins = await tg.call("getChatAdministrators", chat_id=chat_id)
    except cb.TgError:
        admins = []
    for a in admins if isinstance(admins, list) else []:
        u = a.get("user") or {}
        if u.get("id") and not u.get("is_bot"):
            await soc.touch_member(pool, cid, u["id"], username=u.get("username") or "",
                                   full_name=" ".join(filter(None, (u.get("first_name"), u.get("last_name")))))
    await seat_everyone(pool, cid)
    await community_growth.announce_launch(pool, tg, com, await get_settings(pool, cid))


async def enable(pool, tg, com: dict[str, Any], bot_id: int, *, quick: bool = False) -> dict[str, Any]:
    """Включить: вход только по заявке, свои метки участники не меняют.
    `quick` — число мест движок подбирает сам по размеру группы."""
    s = await get_settings(pool, com["id"])
    chat_id = com["tg_chat_id"]
    me = await tg.call("getChatMember", chat_id=chat_id, user_id=bot_id)
    need = {"can_invite_users": "Пригласительные ссылки", "can_restrict_members": "Блокировка пользователей",
            "can_manage_tags": "Метки участников"}
    lacking = [label for right, label in need.items() if not me.get(right)]
    if lacking:
        raise ValueError("Боту Infragram в группе нужны права: " + ", ".join(lacking))
    link = s["gate_link"]
    if not link:
        got = await tg.call("createChatInviteLink", chat_id=chat_id, creates_join_request=True, name="Вход")
        link = got.get("invite_link") or ""
    # Иначе любой участник сам напишет себе чужой статус рядом с именем.
    perms = dict((await tg.call("getChat", chat_id=chat_id)).get("permissions") or {})
    if perms and perms.get("can_edit_tag") is not False:
        perms["can_edit_tag"] = False
        await tg.call("setChatPermissions", chat_id=chat_id, permissions=perms,
                      use_independent_chat_permissions=True)
    await pool.execute(
        "UPDATE cb_core_settings SET enabled=TRUE, enabled_at=COALESCE(enabled_at, now()), gate_link=$2, "
        "updated_at=now() WHERE community_id=$1", com["id"], link)
    await soc.mod_log(pool, com["id"], "владелец", "core_on", None, "Ядро сообщества включено")
    if not s["enabled_at"]:
        await _launch(pool, tg, com, quick=quick)
    return await get_settings(pool, com["id"])


async def disable(pool, community_id: int) -> None:
    await pool.execute("UPDATE cb_core_settings SET enabled=FALSE, updated_at=now() WHERE community_id=$1",
                       community_id)
    await soc.mod_log(pool, community_id, "владелец", "core_off", None, "Ядро сообщества выключено")


# ── Места первого состава ────────────────────────────────────────────────────

async def _lock(conn, community_id: int) -> dict[str, Any]:
    """Все решения о местах сообщества идут по одному: строка настроек — замок."""
    r = await conn.fetchrow("SELECT * FROM cb_core_settings WHERE community_id=$1 FOR UPDATE", community_id)
    if not r:
        raise ValueError("Ядро сообщества не настроено")
    return dict(r)


async def taken(conn, community_id: int, but_user: int = 0) -> int:
    """Занятые места вместе с теми, что держатся под открытыми счетами."""
    return int(await conn.fetchval(
        """SELECT (SELECT COUNT(*) FROM cb_core_seats WHERE community_id=$1 AND revoked_at IS NULL)
                + (SELECT COUNT(*) FROM cb_core_invoices WHERE community_id=$1 AND kind='founder'
                    AND status='open' AND hold_until > now() AND tg_user_id <> $2)""",
        community_id, but_user) or 0)


async def _seat(conn, s: dict[str, Any], tg: int, source: str, *, force: bool = False) -> Optional[int]:
    """Место под замком `_lock`. None — мест нет. `force` — место уже оплачено."""
    cid = s["community_id"]
    have = await conn.fetchval(
        "SELECT seat_no FROM cb_core_seats WHERE community_id=$1 AND tg_user_id=$2 AND revoked_at IS NULL", cid, tg)
    if have:
        return int(have)
    if not force and await taken(conn, cid, tg) >= s["founder_limit"]:
        return None
    # Место получено иначе (пригласил друзей, вернулся): его открытый счёт
    # больше не держит второе место.
    await conn.execute("UPDATE cb_core_invoices SET status='expired' WHERE community_id=$1 AND tg_user_id=$2 "
                       "AND status='open' AND kind='founder'", cid, tg)
    return int(await conn.fetchval(
        """INSERT INTO cb_core_seats(community_id, seat_no, tg_user_id, source)
           VALUES($1, (SELECT COALESCE(MAX(seat_no), 0) + 1 FROM cb_core_seats WHERE community_id=$1), $2, $3)
           RETURNING seat_no""", cid, tg, source))


async def grant_seat(pool, community_id: int, tg: int, source: str = "owner") -> Optional[int]:
    async with pool.acquire() as conn, conn.transaction():
        no = await _seat(conn, await _lock(conn, community_id), tg, source)
    if no:
        await soc.mod_log(pool, community_id, "движок" if source != "owner" else "владелец", "core_seat", tg,
                          f"место №{no}: {SOURCE_LABELS[source]}")
    return no


async def revoke_seat(pool, community_id: int, tg: int) -> bool:
    r = await pool.fetchval(
        "UPDATE cb_core_seats SET revoked_at=now() WHERE community_id=$1 AND tg_user_id=$2 AND revoked_at IS NULL "
        "RETURNING seat_no", community_id, tg)
    if r:
        await soc.mod_log(pool, community_id, "владелец", "core_seat_off", tg, f"место №{r} отозвано")
    return bool(r)


_LAUNCH_WHERE = """m.community_id=$1 AND m.in_chat AND NOT m.banned AND NOT EXISTS (
    SELECT 1 FROM cb_core_seats s WHERE s.community_id=$1 AND s.tg_user_id=m.tg_user_id)"""


_OLDTIMER = """ AND NOT EXISTS (SELECT 1 FROM cb_core_newcomers n WHERE n.community_id=$1 AND n.tg_user_id=m.tg_user_id)
    AND NOT EXISTS (SELECT 1 FROM cb_core_access a WHERE a.community_id=$1 AND a.tg_user_id=m.tg_user_id)
    AND NOT EXISTS (SELECT 1 FROM cb_core_referrals r WHERE r.community_id=$1 AND r.invited_tg=m.tg_user_id)"""


async def seat_oldtimers(pool, community_id: int) -> int:
    """Старожилы, которых бот увидел только после запуска: место им положено
    так же, как тем, кого он знал при включении."""
    if not await pool.fetchval(f"SELECT EXISTS (SELECT 1 FROM cb_members m WHERE {_LAUNCH_WHERE}{_OLDTIMER})",
                               community_id):
        return 0
    return (await seat_everyone(pool, community_id, oldtimers=True))["seated"]


async def seat_everyone(pool, community_id: int, *, oldtimers: bool = False) -> dict[str, int]:
    """Закрепить места за теми, кто уже в группе: по старшинству вступления.
    У кого место отозвали, тот сам не возвращается."""
    who = _LAUNCH_WHERE + (_OLDTIMER if oldtimers else "")
    async with pool.acquire() as conn, conn.transaction():
        s = await _lock(conn, community_id)
        free = max(0, s["founder_limit"] - await taken(conn, community_id))
        res = await conn.execute(
            f"""INSERT INTO cb_core_seats(community_id, seat_no, tg_user_id, source)
                SELECT $1, (SELECT COALESCE(MAX(seat_no), 0) FROM cb_core_seats WHERE community_id=$1)
                           + ROW_NUMBER() OVER (ORDER BY p.joined_at, p.id), p.tg_user_id, 'launch'
                FROM (SELECT m.id, m.tg_user_id, m.joined_at FROM cb_members m WHERE {who}
                      ORDER BY m.joined_at, m.id LIMIT $2) p""", community_id, free)
        left = int(await conn.fetchval(f"SELECT COUNT(*) FROM cb_members m WHERE {who}", community_id) or 0)
    n = int(res.split()[-1])
    if n:
        await soc.mod_log(pool, community_id, "владелец", "core_seat", None, f"закреплено мест: {n}")
    return {"seated": n, "left": left}


# ── Право на вход ────────────────────────────────────────────────────────────

async def claim_return(pool, s: dict[str, Any], tg: int, username: str = "") -> Optional[int]:
    """Бывший участник возвращается на место первого состава. Право даёт
    список владельца или запись о том, что человек был здесь до запуска ядра."""
    if not s["return_former"]:
        return None
    cid = s["community_id"]
    async with pool.acquire() as conn, conn.transaction():
        s = await _lock(conn, cid)
        if await conn.fetchval("SELECT 1 FROM cb_core_seats WHERE community_id=$1 AND tg_user_id=$2 "
                               "AND revoked_at IS NOT NULL", cid, tg):
            return None
        row = await conn.fetchval(
            "SELECT id FROM cb_core_returnees WHERE community_id=$1 AND used_by IS NULL AND who = ANY($2::text[]) "
            "ORDER BY id LIMIT 1", cid, [str(tg)] + ([username.lower()] if username else []))
        was = row or await conn.fetchval(
            "SELECT 1 FROM cb_members WHERE community_id=$1 AND tg_user_id=$2 AND NOT in_chat AND NOT banned "
            "AND joined_at < $3", cid, tg, s["enabled_at"] or _now())
        if not was:
            return None
        no = await _seat(conn, s, tg, "return")
        if no and row:
            await conn.execute("UPDATE cb_core_returnees SET used_by=$2, used_at=now() WHERE id=$1", row, tg)
    if no:
        await soc.mod_log(pool, cid, "движок", "core_seat", tg, f"место №{no}: {SOURCE_LABELS['return']}")
    return no


async def standing(pool, s: dict[str, Any], tg: int) -> dict[str, Any]:
    """Положение человека: есть ли право быть в группе и на чём оно держится."""
    cid = s["community_id"]
    r = await pool.fetchrow(
        """SELECT (SELECT seat_no FROM cb_core_seats WHERE community_id=$1 AND tg_user_id=$2
                    AND revoked_at IS NULL) AS seat_no,
                  (SELECT until FROM cb_core_access WHERE community_id=$1 AND tg_user_id=$2) AS until,
                  ARRAY(SELECT status FROM cb_core_statuses WHERE community_id=$1 AND tg_user_id=$2
                    AND state='active' ORDER BY status) AS statuses,
                  (SELECT role FROM cb_members WHERE community_id=$1 AND tg_user_id=$2) AS role,
                  COALESCE((SELECT banned FROM cb_members WHERE community_id=$1 AND tg_user_id=$2), FALSE) AS banned""",
        cid, tg)
    d = dict(r)
    d["statuses"] = list(d["statuses"] or [])
    d["moderator"] = d.pop("role") in ("moderator", "admin")
    merit = s["status_covers_fee"] and bool(d["statuses"])
    d["allowed"] = not d["banned"] and bool(
        d["seat_no"] or d["moderator"] or merit or (d["until"] and d["until"] > _now()))
    return d


def tag_of(s: dict[str, Any], st: dict[str, Any]) -> str:
    """Метка у имени: главное первым, остальное — пока влезает в 16 знаков."""
    parts = ([s["label_mod"]] if st.get("moderator") else [])
    parts += [s[STATUS_FIELD[k]] for k in ("core", "node") if k in st["statuses"]]
    parts += [s["label_founder"]] if st.get("seat_no") else []
    out = ""
    for p in parts:
        nxt = f"{out} {p}" if out else p
        if len(nxt) <= TAG_MAX:
            out = nxt
    return out


# ── Счёт и оплата ────────────────────────────────────────────────────────────

async def _bot_token(pool, bot_id: int) -> str:
    from services.token_vault import decrypt_token
    raw = await pool.fetchval("SELECT token FROM managed_bots WHERE bot_id=$1 AND is_active", bot_id)
    return decrypt_token(raw) if raw else ""


def paid(s: dict[str, Any], which: str = "join") -> bool:
    """Платный ли вход (или продление): цена задана в звёздах или в USDT."""
    return bool(s.get(f"{which}_stars") or s.get(f"{which}_usdt"))


def price(s: dict[str, Any], which: str = "join") -> Optional[dict[str, int]]:
    """Чем человек может заплатить сейчас: {"stars": n, "usdt": $}. None — нечем.

    USDT — основной способ (нужен кошелёк владельца). Звёзды — только если их
    включила площадка (services/stars_payments). Цена есть, а заплатить нечем —
    None: заявку тогда решает владелец, бесплатным вход от этого не становится.
    """
    from services import stars_payments, usdt_checkout
    usdt = int(s.get(f"{which}_usdt") or 0)
    if usdt and usdt_checkout.valid_wallet(s.get("usdt_wallet") or ""):
        return {"stars": 0, "usdt": usdt}
    stars = int(s.get(f"{which}_stars") or 0)
    if stars and stars_payments.enabled():
        return {"stars": stars, "usdt": 0}
    return None


async def offer(pool, s: dict[str, Any], tg: int) -> Optional[dict[str, Any]]:
    """Что предложить человеку сейчас: вид счёта и цена. None — платить не за что
    или нечем (тогда заявку решает владелец)."""
    st = await standing(pool, s, tg)
    if st["banned"] or st["seat_no"]:
        return None
    if st["until"]:
        p = price(s, "renew")
        return {"kind": "renew", **p} if p else None
    p = price(s, "join") if paid(s, "join") else None
    if not p:
        return None
    async with pool.acquire() as conn:
        free = await taken(conn, s["community_id"], tg) < s["founder_limit"]
    return {"kind": "founder" if free else "join", **p}


async def open_invoice(pool, http, s: dict[str, Any], tg: int, title: str, *, what: dict | None = None,
                       call=None) -> Optional[dict[str, Any]]:
    """Счёт от имени бота владельца. Открытый счёт на тех же условиях не
    плодится; место первого состава держится, пока счёт жив."""
    what = what or await offer(pool, s, tg)
    if what and what.get("usdt"):
        return await _open_usdt_invoice(pool, s, tg, what)
    from services import stars_payments
    if not what or not what.get("stars") or not s["bot_id"] or not stars_payments.enabled():
        return None
    cid, kind = s["community_id"], what["kind"]
    subscription = kind == "renew" and s["period_days"] == SUBSCRIPTION_DAYS
    async with pool.acquire() as conn, conn.transaction():
        s = await _lock(conn, cid)
        if kind == "founder" and await taken(conn, cid, tg) >= s["founder_limit"]:
            kind = "join"
        old = await conn.fetchrow("SELECT * FROM cb_core_invoices WHERE community_id=$1 AND tg_user_id=$2 "
                                  "AND status='open' FOR UPDATE", cid, tg)
        if (old and old["link"] and old["hold_until"] > _now() and old["kind"] == kind
                and old["stars"] == what["stars"] and old["bot_id"] == s["bot_id"]
                and old["period_days"] == s["period_days"]):
            return dict(old)
        if old:
            await conn.execute("UPDATE cb_core_invoices SET status='expired' WHERE id=$1", old["id"])
        inv = dict(await conn.fetchrow(
            """INSERT INTO cb_core_invoices(community_id, tg_user_id, bot_id, kind, stars, period_days,
                                            subscription, hold_until)
               VALUES($1,$2,$3,$4,$5,$6,$7, now() + make_interval(mins => $8)) RETURNING *""",
            cid, tg, s["bot_id"], kind, what["stars"], s["period_days"], subscription,
            RENEW_HOLD_DAYS * 1440 if kind == "renew" else HOLD_MINUTES))
    texts = {"founder": (f"Место в первом составе «{title}»", "Бессрочный доступ: один платёж, без продлений."),
             "join": (f"Вступление в «{title}»", f"Доступ на {inv['period_days']} дн., дальше — продление."),
             "renew": (f"Продление в «{title}»", f"Доступ ещё на {inv['period_days']} дн.")}
    name, about = texts[kind]
    params: dict[str, Any] = {"title": name[:32], "description": about[:255], "payload": f"{PAYLOAD}{inv['id']}",
                              "provider_token": "", "currency": "XTR",
                              "prices": [{"label": name[:32], "amount": inv["stars"]}]}
    if subscription:
        params["subscription_period"] = SUBSCRIPTION_DAYS * 86400
    try:
        if call is None:
            from services import bot_api
            token = await _bot_token(pool, s["bot_id"])
            data = await bot_api._call(http, token, "createInvoiceLink", **params) if token else {}
        else:
            data = await call("createInvoiceLink", **params)
    except Exception:  # noqa: BLE001 — без ссылки счёта нет: место отпускаем ниже
        log.warning("community_core: счёт не выставлен community=%s", cid, exc_info=True)
        data = {}
    link = data.get("result") if data.get("ok") else None
    if not link:
        await pool.execute("UPDATE cb_core_invoices SET status='expired' WHERE id=$1", inv["id"])
        return None
    await pool.execute("UPDATE cb_core_invoices SET link=$2 WHERE id=$1", inv["id"], link)
    # Опрос бота раз в 10 секунд — столько же Telegram ждёт ответа на оплату.
    from services import workflow_runtime
    workflow_runtime.mark_hot(s["bot_id"], HOLD_MINUTES * 60)
    return {**inv, "link": link}


async def _open_usdt_invoice(pool, s: dict[str, Any], tg: int, what: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Счёт в USDT на кошелёк владельца: сумма до цента, засчитывает автопроверка.
    Тот же открытый счёт отдаётся повторно, пока он жив: сумма у человека не меняется."""
    from services import usdt_checkout
    cid, kind, usd = s["community_id"], what["kind"], int(what["usdt"])
    cents = usd * 100
    hold = RENEW_HOLD_DAYS * 1440 if kind == "renew" else USDT_HOLD_MINUTES
    async with pool.acquire() as conn, conn.transaction():
        s = await _lock(conn, cid)
        wallet = (s.get("usdt_wallet") or "").strip()
        if not usdt_checkout.valid_wallet(wallet):
            return None
        if kind == "founder" and await taken(conn, cid, tg) >= s["founder_limit"]:
            kind = "join"
        old = await conn.fetchrow("SELECT * FROM cb_core_invoices WHERE community_id=$1 AND tg_user_id=$2 "
                                  "AND status='open' FOR UPDATE", cid, tg)
        if (old and old["usdt_cents"] == cents and old["kind"] == kind and old["hold_until"] > _now()
                and old["period_days"] == s["period_days"]):
            row = await conn.fetchrow("SELECT * FROM usdt_checkouts WHERE kind='cb' AND ref=$1", str(old["id"]))
            if row and row["wallet"] == wallet and row["confirmed_at"] is None:
                return {**dict(old), "link": "", "usdt": usdt_checkout.public(dict(row)), "usdt_row": dict(row)}
        if old:
            await conn.execute("UPDATE cb_core_invoices SET status='expired' WHERE id=$1", old["id"])
        inv = dict(await conn.fetchrow(
            """INSERT INTO cb_core_invoices(community_id, tg_user_id, bot_id, kind, stars, usdt_cents,
                                            period_days, subscription, hold_until)
               VALUES($1,$2,$3,$4,0,$5,$6,FALSE, now() + make_interval(mins => $7)) RETURNING *""",
            cid, tg, int(s["bot_id"] or 0), kind, cents, s["period_days"], hold))
        row = await usdt_checkout.open_in_tx(conn, kind="cb", ref=str(inv["id"]), buyer_id=tg,
                                             wallet=wallet, base_usd=usd, ttl_minutes=hold)
    return {**inv, "link": "", "usdt": usdt_checkout.public(row), "usdt_row": row}


def usdt_pay_text(inv: dict[str, Any]) -> str:
    """Как заплатить по счёту в USDT — для сообщения в Telegram."""
    from services import usdt_checkout
    return usdt_checkout.instructions_html(inv["usdt_row"])


def usdt_pay_buttons(inv: dict[str, Any]) -> list[list[dict]]:
    from services import usdt_checkout
    return usdt_checkout.copy_buttons(inv["usdt_row"])


def price_text(inv: dict[str, Any]) -> str:
    """Цена счёта для текста: «12.34 USDT» или «50 ⭐»."""
    return f"{inv['usdt']['amount']} USDT" if inv.get("usdt") else f"{inv['stars']} ⭐"


def _invoice_id(payload: Any) -> Optional[int]:
    raw = str(payload or "")
    tail = raw[len(PAYLOAD):] if raw.startswith(PAYLOAD) else ""
    return int(tail) if tail.isdigit() and len(tail) < 18 else None


async def check_pre_checkout(pool, bot_id: int, query: dict[str, Any]) -> tuple[bool, str | None]:
    """Последняя проверка до списания: тот ли человек, та ли сумма, есть ли место."""
    iid = _invoice_id(query.get("invoice_payload"))
    inv = iid and await pool.fetchrow("SELECT * FROM cb_core_invoices WHERE id=$1 AND bot_id=$2", iid, bot_id)
    if not inv:
        return False, "Счёт не найден. Откройте новый."
    if int((query.get("from") or {}).get("id") or 0) != inv["tg_user_id"]:
        return False, "Счёт выставлен другому человеку."
    if query.get("currency") != "XTR" or int(query.get("total_amount") or 0) != inv["stars"]:
        return False, "Сумма счёта не совпадает. Откройте новый."
    if inv["status"] != "open":
        return False, "Счёт уже закрыт. Откройте новый."
    async with pool.acquire() as conn, conn.transaction():
        s = await _lock(conn, inv["community_id"])
        if not s["enabled"]:
            return False, "Приём участников сейчас закрыт."
        if await conn.fetchval("SELECT 1 FROM cb_members WHERE community_id=$1 AND tg_user_id=$2 AND banned",
                               inv["community_id"], inv["tg_user_id"]):
            return False, "Вступление недоступно."
        if await conn.fetchval("SELECT 1 FROM cb_core_seats WHERE community_id=$1 AND tg_user_id=$2 "
                               "AND revoked_at IS NULL", inv["community_id"], inv["tg_user_id"]):
            return False, "У вас уже бессрочное место, платить не нужно."
        if inv["kind"] == "founder" and await taken(conn, inv["community_id"], inv["tg_user_id"]) \
                >= s["founder_limit"]:
            return False, "Места первого состава закончились. Откройте новый счёт."
        # Счёт мог закрыться, пока мы ждали замок.
        held = await conn.fetchval(
            "UPDATE cb_core_invoices SET hold_until=GREATEST(hold_until, now() + interval '10 minutes') "
            "WHERE id=$1 AND status='open' RETURNING id", iid)
    return (True, None) if held else (False, "Счёт уже закрыт. Откройте новый.")


async def on_payment(pool, bot_id: int, payment: dict[str, Any], payer: int) -> Optional[dict[str, Any]]:
    """Засчитать списание. None — чужой счёт или повтор того же списания.
    Деньги уже сняты, поэтому место выдаётся, даже если квота успела кончиться."""
    iid = _invoice_id(payment.get("invoice_payload"))
    charge = str(payment.get("telegram_payment_charge_id") or "")
    if not iid or not charge:
        return None
    async with pool.acquire() as conn, conn.transaction():
        inv = await conn.fetchrow("SELECT * FROM cb_core_invoices WHERE id=$1 AND bot_id=$2", iid, bot_id)
        if not inv or inv["tg_user_id"] != int(payer or 0):
            return None
        res = await _credit_in_tx(conn, dict(inv), charge, stars=int(payment.get("total_amount") or 0))
    if res:
        await soc.mod_log(pool, res["community_id"], "движок", "core_paid", res["tg_user_id"],
                          f"{payment.get('total_amount')} ⭐ — " + _granted(res))
    return res


def _granted(res: dict[str, Any]) -> str:
    return f"место №{res['seat_no']}" if res["seat_no"] else f"до {res['until']:%d.%m.%Y}"


async def _credit_in_tx(conn, inv: dict[str, Any], charge: str, *, stars: int = 0,
                        usdt_cents: int = 0) -> Optional[dict[str, Any]]:
    """Засчитать оплату счёта внутри транзакции: место или срок доступа.
    None — это списание уже учтено (ключ повтора charge_id)."""
    s = await _lock(conn, inv["community_id"])
    cid, tg, iid = inv["community_id"], inv["tg_user_id"], inv["id"]
    if await conn.execute(
            """INSERT INTO cb_core_charges(charge_id, community_id, invoice_id, tg_user_id, stars, usdt_cents)
               VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING""",
            charge, cid, iid, tg, stars, usdt_cents) != "INSERT 0 1":
        return None
    await conn.execute("UPDATE cb_core_invoices SET status='paid', paid_at=COALESCE(paid_at, now()) WHERE id=$1",
                       iid)
    seat = until = None
    if inv["kind"] == "founder":
        seat = await _seat(conn, s, tg, "payment", force=True)
    else:
        until = await conn.fetchval(
            """INSERT INTO cb_core_access(community_id, tg_user_id, until, auto_renew)
               VALUES($1,$2, now() + make_interval(days => $3), $4)
               ON CONFLICT (community_id, tg_user_id) DO UPDATE SET
                 until=GREATEST(cb_core_access.until, now()) + make_interval(days => $3),
                 auto_renew=$4, remind_stage=0, removed_at=NULL, updated_at=now()
               RETURNING until""", cid, tg, inv["period_days"], inv["subscription"])
    return {"community_id": cid, "tg_user_id": tg, "kind": inv["kind"], "seat_no": seat, "until": until,
            "bot_id": inv["bot_id"]}


async def confirm_usdt_payment(pool, checkout: dict[str, Any], tx_hash: str) -> Optional[dict[str, Any]]:
    """Перевод USDT за вход пришёл (services/payment_checker). None — уже учтён.
    Деньги уже у владельца, поэтому место выдаётся, даже если квота кончилась."""
    from services import usdt_checkout
    try:
        iid = int(checkout["ref"])
    except (TypeError, ValueError):
        return None
    async with pool.acquire() as conn, conn.transaction():
        if not await usdt_checkout.claim_in_tx(conn, int(checkout["id"]), tx_hash):
            return None
        inv = await conn.fetchrow("SELECT * FROM cb_core_invoices WHERE id=$1 AND tg_user_id=$2",
                                  iid, int(checkout["buyer_id"]))
        if not inv:
            return None
        res = await _credit_in_tx(conn, dict(inv), "usdt:" + tx_hash,
                                  usdt_cents=usdt_checkout_cents(checkout))
    if res:
        await soc.mod_log(pool, res["community_id"], "движок", "core_paid", res["tg_user_id"],
                          f"{float(checkout['amount']):.2f} USDT — " + _granted(res))
    return res


def usdt_checkout_cents(checkout: dict[str, Any]) -> int:
    return int(round(float(checkout["amount"]) * 100))


async def community_of(pool, community_id: int) -> Optional[dict[str, Any]]:
    r = await pool.fetchrow("SELECT * FROM cb_communities WHERE id=$1 AND status<>'archived'", community_id)
    return cb._community_out(r) if r else None


def welcome_text(title: str, *, seat_no: int | None = None, until: datetime | None = None) -> str:
    t = html.escape(title)
    if seat_no:
        return f"🎉 Вы в первом составе «{t}», место №{seat_no}. Доступ бессрочный, продлевать не нужно."
    return f"✅ Доступ в «{t}» открыт до {until:%d.%m.%Y}." if until else f"✅ Доступ в «{t}» открыт."


async def let_in(tg_api, s: dict[str, Any], chat_id: int, user_id: int, text: str,
                 buttons: list[dict[str, str]] | None = None) -> str:
    """Впустить: принять ждущую заявку, а если её нет — прислать ссылку.
    Ссылка ведёт к заявке, поэтому чужому она права на вход не даёт."""
    try:
        await tg_api.call("approveChatJoinRequest", chat_id=chat_id, user_id=user_id)
        done = "approved"
    except cb.TgError:
        done = "link"
    rows = [buttons] if buttons else []
    if done == "link" and s["gate_link"]:
        rows.insert(0, [{"text": "Войти в сообщество", "url": s["gate_link"]}])
    markup = {"inline_keyboard": rows} if rows else None
    try:
        await tg_api.call("sendMessage", chat_id=user_id, text=text, parse_mode="HTML",
                          **({"reply_markup": markup} if markup else {}))
    except cb.TgError:
        done = "approved" if done == "approved" else "undelivered"
    return done


async def after_payment(pool, http, token: str, res: dict[str, Any]) -> None:
    """Сообщить о месте и впустить. Основной бот не дотянулся до человека —
    пишет бот, который выставил счёт."""
    com = await community_of(pool, res["community_id"])
    s = await get_settings(pool, res["community_id"])
    if not com:
        return
    from config import BOT_TOKEN
    main = cb.BotApiTelegram(http, BOT_TOKEN)
    text = welcome_text(com["title"], seat_no=res["seat_no"], until=res["until"])
    from services import community_growth
    me = {}
    try:
        me = await main.call("getMe")
    except cb.TgError:
        log.debug("community_core: getMe не ответил", exc_info=True)
    more = await community_growth.engine_button(pool, com["owner_id"], s, me.get("username") or "")
    if await let_in(main, s, com["tg_chat_id"], res["tg_user_id"], text, more) == "undelivered":
        await let_in(cb.BotApiTelegram(http, token), s, 0, res["tg_user_id"], text)
    await sync_tag(pool, main, com, s, res["tg_user_id"])
    if res["kind"] != "renew":
        await community_growth.reward(pool, main, com, s, res["tg_user_id"])


# ── Метки в Telegram ─────────────────────────────────────────────────────────

def _no_right(e: cb.TgError) -> bool:
    d = e.description.lower()
    return "not enough rights" in d or "need administrator" in d or "admin_required" in d


async def _put_tag(tg_api, chat_id: int, user_id: int, tag: str) -> None:
    try:
        await tg_api.call("setChatMemberTag", chat_id=chat_id, user_id=user_id, tag=tag)
    except cb.TgError as e:
        if e.retry_after or _no_right(e) or "admin" not in e.description.lower():
            raise
        # У администратора вместо метки — должность.
        await tg_api.call("setChatAdministratorCustomTitle", chat_id=chat_id, user_id=user_id, custom_title=tag)


async def _save_tag(pool, cid: int, tg: int, tag: str, error: str = "") -> None:
    await pool.execute(
        """INSERT INTO cb_core_tags(community_id, tg_user_id, tag, error) VALUES($1,$2,$3,$4)
           ON CONFLICT (community_id, tg_user_id) DO UPDATE SET tag=EXCLUDED.tag, error=EXCLUDED.error,
             synced_at=now()""", cid, tg, tag, error[:200])


async def sync_tag(pool, tg_api, com: dict[str, Any], s: dict[str, Any], tg: int) -> bool:
    """Метка одного человека сразу после события. Сбой догонит общий проход."""
    tag = tag_of(s, await standing(pool, s, tg))
    have = await pool.fetchrow("SELECT tag, error FROM cb_core_tags WHERE community_id=$1 AND tg_user_id=$2",
                               com["id"], tg)
    if (have["tag"] == tag and not have["error"]) if have else not tag:
        return True
    try:
        await _put_tag(tg_api, com["tg_chat_id"], tg, tag)
    except cb.TgError as e:
        log.info("community_core: метка не поставлена community=%s: %s", com["id"], e.description)
        return False
    await _save_tag(pool, com["id"], tg, tag)
    return True


async def tag_diff(pool, s: dict[str, Any]) -> list[dict[str, Any]]:
    """У кого метка в Telegram не та. Отказ по человеку повторяем через сутки."""
    rows = await pool.fetch(
        """SELECT m.tg_user_id, m.role, s.seat_no, COALESCE(t.tag, '') AS tag, COALESCE(t.error, '') AS error,
                  t.synced_at,
                  ARRAY(SELECT status FROM cb_core_statuses x WHERE x.community_id=$1
                        AND x.tg_user_id=m.tg_user_id AND x.state='active') AS statuses
           FROM cb_members m
           LEFT JOIN cb_core_seats s ON s.community_id=$1 AND s.tg_user_id=m.tg_user_id AND s.revoked_at IS NULL
           LEFT JOIN cb_core_tags t ON t.community_id=$1 AND t.tg_user_id=m.tg_user_id
           WHERE m.community_id=$1 AND m.in_chat ORDER BY m.id""", s["community_id"])
    out = []
    for r in rows:
        want = tag_of(s, {"moderator": r["role"] in ("moderator", "admin"), "seat_no": r["seat_no"],
                          "statuses": list(r["statuses"] or [])})
        if r["error"]:
            if _now() - r["synced_at"] < timedelta(days=1):
                continue
        elif want == r["tag"]:
            continue
        out.append({"tg_user_id": r["tg_user_id"], "tag": want, "was": r["tag"]})
    return out


# ── Операция: метки, исключения, приглашения бывших ──────────────────────────

ACTIONS = {"tags": "Метки участников", "remove": "Исключение не продливших", "invite_back": "Приглашение бывших"}


async def expired_members(pool, s: dict[str, Any]) -> list[dict[str, Any]]:
    """Кого можно исключить: срок и отсрочка вышли, места и статуса нет."""
    rows = await pool.fetch(
        """SELECT a.tg_user_id, a.until, COALESCE(NULLIF(m.full_name,''), m.username, '') AS name
           FROM cb_core_access a
           LEFT JOIN cb_members m ON m.community_id=a.community_id AND m.tg_user_id=a.tg_user_id
           WHERE a.community_id=$1 AND a.removed_at IS NULL AND a.remind_stage >= 2
             AND a.until < now() - make_interval(days => $2)
             AND COALESCE(m.in_chat, TRUE) AND COALESCE(m.role, 'member') NOT IN ('moderator', 'admin')
             AND NOT EXISTS (SELECT 1 FROM cb_core_seats x WHERE x.community_id=$1
                 AND x.tg_user_id=a.tg_user_id AND x.revoked_at IS NULL)
             AND NOT ($3 AND EXISTS (SELECT 1 FROM cb_core_statuses x WHERE x.community_id=$1
                 AND x.tg_user_id=a.tg_user_id AND x.state='active'))
           ORDER BY a.until""", s["community_id"], s["grace_days"], s["status_covers_fee"])
    return [dict(r) for r in rows]


async def run_action(pool, tg_api, *, owner_id: int, params: dict[str, Any], hooks: cb.Hooks) -> dict[str, Any]:
    try:
        cid, action = int(params["community_id"]), str(params["action"])
    except (KeyError, TypeError, ValueError):
        return {"status": "failed", "summary": "⚠️ Ядро сообщества: неверные параметры", "failed": 1}
    com = await cb.get_community(pool, owner_id, cid)
    s = com and await active_settings(pool, cid)
    if not s or action not in ACTIONS:
        return {"status": "failed", "summary": "⚠️ Ядро сообщества не включено", "failed": 1}
    step = {"tags": _run_tags, "remove": _run_remove, "invite_back": _run_invite_back}[action]
    return await step(pool, tg_api, com, s, hooks)


def _result(ok: int, failed: int, text: str, stopped: str = "") -> dict[str, Any]:
    status = "done" if not failed and not stopped else ("partial" if ok else "failed")
    tail = (f", ошибок {failed}" if failed else "") + (f". {stopped}" if stopped else "")
    return {"status": status, "ok": ok, "failed": failed, "summary": text + tail}


async def _run_tags(pool, tg_api, com, s, hooks) -> dict[str, Any]:
    todo = await tag_diff(pool, s)
    await hooks.declare_total(len(todo))
    ok = failed = 0
    stopped = ""
    for t in todo:
        if await hooks.is_cancelled():
            break
        try:
            try:
                await _put_tag(tg_api, com["tg_chat_id"], t["tg_user_id"], t["tag"])
            except cb.TgError as e:
                if not e.retry_after or e.retry_after > cb._MAX_RETRY_AFTER:
                    raise
                await hooks.pause(float(e.retry_after) + 1)
                await _put_tag(tg_api, com["tg_chat_id"], t["tg_user_id"], t["tag"])
            await _save_tag(pool, com["id"], t["tg_user_id"], t["tag"])
            ok += 1
        except cb.TgError as e:
            failed += 1
            if _no_right(e) or e.retry_after:
                stopped = cb.describe_tg_error(e.description)
                break
            await _save_tag(pool, com["id"], t["tg_user_id"], t["was"], e.description)
        await hooks.progress(ok + failed)
        await hooks.pause(random.uniform(*cb._PAUSE))
    return _result(ok, failed, f"🏷 «{com['title']}»: меток обновлено {ok}", stopped)


async def _run_remove(pool, tg_api, com, s, hooks) -> dict[str, Any]:
    cid = com["id"]
    first = not await pool.fetchval("SELECT 1 FROM cb_core_access WHERE community_id=$1 AND removed_at IS NOT NULL "
                                    "LIMIT 1", cid)
    everyone = await expired_members(pool, s)
    todo = everyone[:REMOVE_FIRST_RUN if first else REMOVE_PER_RUN]
    await hooks.declare_total(len(todo))
    ok = failed = 0
    stopped = ""
    for m in todo:
        if await hooks.is_cancelled():
            break
        tg = m["tg_user_id"]
        # Человек мог продлить, пока шёл прогон: берём, только если срок всё ещё вышел.
        if not await pool.fetchval(
                """UPDATE cb_core_access SET removed_at=now(), updated_at=now()
                   WHERE community_id=$1 AND tg_user_id=$2 AND removed_at IS NULL AND until=$3
                   RETURNING 1""", cid, tg, m["until"]):
            continue
        try:
            # Бан на две минуты вместо «забанить и разбанить»: оборвись процесс
            # между двумя вызовами, человек остался бы заблокирован навсегда.
            await cb._tg(tg_api, hooks, "banChatMember", chat_id=com["tg_chat_id"], user_id=tg,
                         until_date=int(_now().timestamp()) + 120)
        except cb.TgError as e:
            failed += 1
            await pool.execute("UPDATE cb_core_access SET removed_at=NULL WHERE community_id=$1 AND tg_user_id=$2",
                               cid, tg)
            if _no_right(e) or e.retry_after:
                stopped = cb.describe_tg_error(e.description)
                break
            continue
        ok += 1
        await soc.mod_log(pool, cid, "движок", "core_removed", tg, "срок доступа вышел")
        try:
            await tg_api.call("sendMessage", chat_id=tg, parse_mode="HTML",
                              text=f"Доступ в «{html.escape(com['title'])}» закончился. Вернуться можно в любой "
                                   "момент — откройте ссылку и продлите.",
                              reply_markup={"inline_keyboard": [[{"text": "Вернуться", "url": s["gate_link"]}]]}
                              if s["gate_link"] else None)
        except cb.TgError:
            pass  # личка закрыта: вход по ссылке всё равно открыт
        await hooks.progress(ok + failed)
        await hooks.pause(random.uniform(*cb._PAUSE))
    left = len(everyone) - ok
    note = f" Осталось {left} — следующим прогоном." if left > 0 and not failed else ""
    return _result(ok, failed, f"⏳ «{com['title']}»: исключено по сроку {ok}.{note}", stopped)


async def _run_invite_back(pool, tg_api, com, s, hooks) -> dict[str, Any]:
    """Одно личное сообщение каждому из списка. Дойдёт до тех, кто открывал
    основного бота; остальных возвращает общая ссылка."""
    if not s["return_former"] or not s["gate_link"]:
        return {"status": "failed", "failed": 1, "summary": "⚠️ Возврат бывших участников выключен"}
    rows = await pool.fetch(
        """SELECT r.id, COALESCE(CASE WHEN r.who ~ '^[0-9]{5,15}$' THEN r.who::bigint END, m.tg_user_id) AS tg
           FROM cb_core_returnees r
           LEFT JOIN cb_members m ON m.community_id=r.community_id AND lower(m.username)=r.who
           WHERE r.community_id=$1 AND r.used_by IS NULL AND r.invited_at IS NULL ORDER BY r.id LIMIT $2""",
        com["id"], INVITE_BACK_PER_RUN)
    await hooks.declare_total(len(rows))
    ok = missed = 0
    for r in rows:
        if await hooks.is_cancelled():
            break
        await pool.execute("UPDATE cb_core_returnees SET invited_at=now() WHERE id=$1", r["id"])
        try:
            if not r["tg"]:
                raise cb.TgError("chat not found")
            await cb._tg(tg_api, hooks, "sendMessage", chat_id=r["tg"], parse_mode="HTML",
                         text=f"Вы раньше были в «{html.escape(com['title'])}». За вами бесплатное бессрочное место "
                              "в первом составе, пока они не закончились.",
                         reply_markup={"inline_keyboard": [[{"text": "Вернуться", "url": s["gate_link"]}]]})
            ok += 1
        except cb.TgError:
            missed += 1
        await hooks.progress(ok + missed)
        await hooks.pause(random.uniform(*cb._PAUSE))
    tail = f"; не открывали бота: {missed} — им отправьте ссылку для входа" if missed else ""
    return {"status": "done", "ok": ok, "failed": 0, "skipped": missed,
            "summary": f"↩️ «{com['title']}»: приглашено {ok}{tail}"}


async def add_returnees(pool, community_id: int, text: str) -> int:
    who = set()
    for raw in re.split(r"[\s,;]+", text or ""):
        w = re.sub(r"^(https?://)?t\.me/", "", raw.strip()).lstrip("@").lower()
        if re.fullmatch(r"[a-z][a-z0-9_]{3,31}|[0-9]{5,15}", w):
            who.add(w)
    if not who:
        raise ValueError("Не нашёл ни одного имени пользователя или id")
    if len(who) > 5000:
        raise ValueError("Не больше 5000 за один раз")
    rows = await pool.fetch(
        "INSERT INTO cb_core_returnees(community_id, who) SELECT $1, unnest($2::text[]) "
        "ON CONFLICT DO NOTHING RETURNING id", community_id, sorted(who))
    return len(rows)


# ── Статусы за вклад ─────────────────────────────────────────────────────────

async def evaluate(pool, s: dict[str, Any], tg: int | None = None) -> dict[int, dict[str, Any]]:
    now = _now()
    sig = await contrib.collect(pool, s["community_id"], now, only=tg)
    if tg is not None:
        sig.setdefault(tg, contrib.empty_signals())
    return {k: {"core": contrib.core_score(v, now), "node": contrib.node_score(v, now)} for k, v in sig.items()}


async def _set_state(pool, cid: int, tg: int, status: str, state: str, by: str, *, score: int | None = None,
                     why: list[str] | None = None) -> None:
    await pool.execute(
        """INSERT INTO cb_core_statuses(community_id, tg_user_id, status, state, score, evidence, decided_by, decided_at)
           VALUES($1,$2,$3,$4,COALESCE($5,0),COALESCE($6::jsonb,'[]'::jsonb),$7,now())
           ON CONFLICT (community_id, tg_user_id, status) DO UPDATE SET state=EXCLUDED.state,
             score=COALESCE($5, cb_core_statuses.score), evidence=COALESCE($6::jsonb, cb_core_statuses.evidence),
             decided_by=EXCLUDED.decided_by, decided_at=now(), below_since=NULL, notified_at=NULL, updated_at=now()""",
        cid, tg, status, state, score, json.dumps(why, ensure_ascii=False) if why is not None else None, by[:80])
    if state == "lapsed":
        # Пока действовал статус, платить было не за что: срок в прошлом не
        # должен исключить человека в тот же день.
        await pool.execute(
            """UPDATE cb_core_access SET until=GREATEST(until, now() + make_interval(days => $3)), remind_stage=0,
                 updated_at=now() WHERE community_id=$1 AND tg_user_id=$2""", cid, tg, MERIT_GRACE_DAYS)
    if state in ("active", "lapsed", "rejected"):
        await soc.mod_log(pool, cid, by, "core_status", tg, f"{status}: {STATE_LABELS[state]}")


async def decide_status(pool, community_id: int, tg: int, status: str, decision: str,
                        by: str = "владелец") -> bool:
    """approve | reject — по предложению; grant | revoke — рукой владельца."""
    if status not in STATUS_FIELD:
        raise ValueError("Неизвестный статус")
    state = {"approve": "active", "grant": "active", "reject": "rejected", "revoke": "lapsed"}.get(decision)
    if not state:
        raise ValueError("Неизвестное решение")
    cur = await pool.fetchval("SELECT state FROM cb_core_statuses WHERE community_id=$1 AND tg_user_id=$2 "
                              "AND status=$3", community_id, tg, status)
    if (decision in ("approve", "reject") and cur != "proposed") or (decision == "revoke" and cur != "active"):
        return False
    if decision == "grant" and not await pool.fetchval(
            "SELECT 1 FROM cb_members WHERE community_id=$1 AND tg_user_id=$2", community_id, tg):
        raise ValueError("Такого участника в сообществе нет")
    await _set_state(pool, community_id, tg, status, state, by)
    return True


async def score_community(pool, s: dict[str, Any]) -> dict[str, int]:
    """Пересчитать вклад: новые предложения, выдача в режиме «само», снятие."""
    cid, now = s["community_id"], _now()
    auto = s["autonomy"] == "auto"
    cur = {(r["tg_user_id"], r["status"]): dict(r) for r in await pool.fetch(
        "SELECT * FROM cb_core_statuses WHERE community_id=$1", cid)}
    inside = {r["tg_user_id"] for r in await pool.fetch(
        "SELECT tg_user_id FROM cb_members WHERE community_id=$1 AND in_chat AND NOT banned", cid)}
    scores = await evaluate(pool, s)
    n = {"proposed": 0, "granted": 0, "lapsed": 0}
    zero = {k: {"score": 0, "why": [], "ready": False} for k in STATUS_FIELD}
    for tg in set(scores) | {k[0] for k in cur}:
        for status in STATUS_FIELD:
            res, row = scores.get(tg, zero)[status], cur.get((tg, status))
            need, state = s[f"{status}_min"], row["state"] if row else ""
            if state == "active":
                # Порог сохранения мягче порога выдачи: статус не мигает.
                below = res["score"] < need * 0.6
                since = (row["below_since"] or now) if below else None
                await pool.execute(
                    "UPDATE cb_core_statuses SET score=$4, evidence=$5::jsonb, below_since=$6, updated_at=now() "
                    "WHERE community_id=$1 AND tg_user_id=$2 AND status=$3 AND state='active'",
                    cid, tg, status, res["score"], json.dumps(res["why"], ensure_ascii=False), since)
                # Выданное рукой владельца движок сам не отбирает.
                if below and auto and row["decided_by"] == "движок" and now - since >= timedelta(days=LAPSE_DAYS):
                    await _set_state(pool, cid, tg, status, "lapsed", "движок", score=res["score"], why=res["why"])
                    n["lapsed"] += 1
                continue
            if tg not in inside or not res["ready"] or res["score"] < need:
                continue
            if state in ("rejected", "lapsed") and row["decided_by"] != "движок" \
                    and now - row["decided_at"] < timedelta(days=REPROPOSE_DAYS):
                continue
            if auto:
                await _set_state(pool, cid, tg, status, "active", "движок", score=res["score"], why=res["why"])
                n["granted"] += 1
            elif state != "proposed":
                await _set_state(pool, cid, tg, status, "proposed", "движок", score=res["score"], why=res["why"])
                n["proposed"] += 1
    await pool.execute("UPDATE cb_core_settings SET scored_at=now() WHERE community_id=$1", cid)
    return n


# ── Фоновый проход ───────────────────────────────────────────────────────────

def status_callback(decision: str, status: str, community_id: int, tg: int) -> str:
    return f"cbst:{decision}:{status}:{community_id}:{tg}"


async def _notify_proposals(pool, tg_api, com: dict[str, Any], s: dict[str, Any]) -> int:
    rows = await pool.fetch(
        """SELECT x.*, COALESCE(NULLIF(m.full_name,''), m.username, 'участник') AS name, m.username
           FROM cb_core_statuses x JOIN cb_members m ON m.community_id=x.community_id AND m.tg_user_id=x.tg_user_id
           WHERE x.community_id=$1 AND x.state='proposed' AND x.notified_at IS NULL
           ORDER BY x.score DESC LIMIT 5""", com["id"])
    sent = 0
    for r in rows:
        await pool.execute("UPDATE cb_core_statuses SET notified_at=now() WHERE community_id=$1 AND tg_user_id=$2 "
                           "AND status=$3", com["id"], r["tg_user_id"], r["status"])
        why = "\n".join(html.escape(w) for w in cb._jsonb(r["evidence"]) or [])
        nick = f" (@{html.escape(r['username'])})" if r["username"] else ""
        try:
            await tg_api.call(
                "sendMessage", chat_id=com["owner_id"], parse_mode="HTML",
                text=f"🏅 «{html.escape(com['title'])}»: {html.escape(r['name'])}{nick}, заработан статус "
                     f"«{html.escape(s[STATUS_FIELD[r['status']]])}», {r['score']} очков.\n\n{why}",
                reply_markup={"inline_keyboard": [[
                    {"text": "✅ Выдать", "callback_data": status_callback("ok", r["status"], com["id"], r["tg_user_id"])},
                    {"text": "✖️ Не сейчас", "callback_data": status_callback("no", r["status"], com["id"],
                                                                              r["tg_user_id"])}]]})
            sent += 1
        except cb.TgError:
            log.info("community_core: предложение не доставлено владельцу community=%s", com["id"])
    return sent


async def _remind(pool, http, tg_api, com: dict[str, Any], s: dict[str, Any]) -> int:
    """Два напоминания: до конца срока и в день окончания. Без второго никто
    не исключается — `expired_members` требует, чтобы оно ушло."""
    rows = await pool.fetch(
        """SELECT * FROM cb_core_access WHERE community_id=$1 AND removed_at IS NULL AND remind_stage < 2
             AND ((until < now() + make_interval(days => $2) AND remind_stage=0
                   AND NOT (auto_renew AND until > now()))
                  OR (until < now() - CASE WHEN auto_renew THEN interval '1 day' ELSE interval '0' END))
           ORDER BY until LIMIT 50""", com["id"], REMIND_DAYS)
    sent = 0
    for r in rows:
        tg = r["tg_user_id"]
        st = await standing(pool, s, tg)
        if st["seat_no"] or st["moderator"] or st["banned"] or (s["status_covers_fee"] and st["statuses"]):
            continue
        over = r["until"] <= _now()
        p = price(s, "renew")
        inv = await open_invoice(pool, http, s, tg, com["title"], what={"kind": "renew", **p}) if p else None
        if not inv:
            continue  # продлить нечем — не пугаем сроком и не исключаем
        # Повторить ту же отметку нельзя: два прохода не пришлют напоминание дважды.
        if not await pool.fetchval(
                "UPDATE cb_core_access SET remind_stage=$3, until=CASE WHEN $4 THEN GREATEST(until, now()) "
                "ELSE until END, updated_at=now() WHERE community_id=$1 AND tg_user_id=$2 "
                "AND remind_stage=$5 AND until=$6 RETURNING 1",
                com["id"], tg, 2 if over else 1, over, r["remind_stage"], r["until"]):
            continue
        title = html.escape(com["title"])
        text = (f"⏳ Доступ в «{title}» закончился. Продлите в течение {s['grace_days']} дн., чтобы остаться."
                if over else f"⏳ Доступ в «{title}» действует до {r['until']:%d.%m.%Y}. Продлить можно заранее, "
                             "оставшиеся дни сохранятся.")
        if inv.get("usdt"):
            text += "\n\nПродление — переводом USDT:\n" + usdt_pay_text(inv)
            markup = {"inline_keyboard": usdt_pay_buttons(inv)}
        else:
            markup = {"inline_keyboard": [[{"text": f"Продлить за {inv['stars']} ⭐", "url": inv["link"]}]]}
        # Не открывал основного бота — напишет тот, через который он платил.
        for api in (tg_api, cb.BotApiTelegram(http, await _bot_token(pool, inv["bot_id"]))):
            try:
                await api.call("sendMessage", chat_id=tg, text=text, parse_mode="HTML", reply_markup=markup)
                sent += 1
                break
            except cb.TgError:
                log.info("community_core: напоминание не доставлено community=%s", com["id"])
    return sent


async def stop_needless_subscriptions(pool, call_as) -> int:
    """Место, статус за вклад или выключенное ядро: списывать больше не за что.
    Без этого Telegram продолжил бы брать звёзды с того, кому доступ бесплатен."""
    rows = await pool.fetch(
        """SELECT a.community_id, a.tg_user_id, l.charge_id, l.bot_id FROM cb_core_access a
           JOIN cb_core_settings s ON s.community_id=a.community_id
           JOIN cb_communities c ON c.id=a.community_id
           JOIN LATERAL (SELECT h.charge_id, i.bot_id FROM cb_core_charges h
                JOIN cb_core_invoices i ON i.id=h.invoice_id AND i.subscription
                WHERE h.community_id=a.community_id AND h.tg_user_id=a.tg_user_id
                ORDER BY h.created_at DESC LIMIT 1) l ON TRUE
           WHERE a.auto_renew AND (NOT s.enabled OR c.status='archived'
             OR EXISTS (SELECT 1 FROM cb_core_seats x WHERE x.community_id=a.community_id
                        AND x.tg_user_id=a.tg_user_id AND x.revoked_at IS NULL)
             OR (s.status_covers_fee AND EXISTS (SELECT 1 FROM cb_core_statuses x
                 WHERE x.community_id=a.community_id AND x.tg_user_id=a.tg_user_id AND x.state='active')))
           LIMIT 50""")
    n = 0
    for r in rows:
        try:
            await call_as(r["bot_id"], "editUserStarSubscription", user_id=r["tg_user_id"],
                          telegram_payment_charge_id=r["charge_id"], is_canceled=True)
        except cb.TgError as e:
            log.warning("community_core: подписка не остановлена community=%s: %s", r["community_id"], e.description)
            continue
        await pool.execute("UPDATE cb_core_access SET auto_renew=FALSE, updated_at=now() "
                           "WHERE community_id=$1 AND tg_user_id=$2", r["community_id"], r["tg_user_id"])
        n += 1
    return n


async def tick(pool, http, tg_api) -> dict[str, int]:
    """Проход по включённым сообществам. Массовое — только операцией в очереди."""
    from services import community_connect, community_growth, operation_bus
    n = {"communities": 0, "proposed": 0, "granted": 0, "reminded": 0}
    await pool.execute("UPDATE cb_core_invoices SET status='expired' WHERE status='open' "
                       "AND hold_until < now() - interval '1 day'")
    await pool.execute("DELETE FROM cb_core_activity WHERE day < CURRENT_DATE - 120")

    async def _as(bot_id: int, method: str, **params: Any) -> Any:
        return await cb.BotApiTelegram(http, await _bot_token(pool, bot_id)).call(method, **params)

    await stop_needless_subscriptions(pool, _as)
    # Ждущий оплату счёт: бота опрашиваем часто, пока не придёт следующий проход.
    from services import workflow_runtime
    for r in await pool.fetch("SELECT DISTINCT bot_id FROM cb_core_invoices WHERE status='open' AND hold_until > now()"):
        workflow_runtime.mark_hot(r["bot_id"], 700)
    for r in await pool.fetch(
            """SELECT s.* FROM cb_core_settings s JOIN cb_communities c ON c.id=s.community_id
               WHERE s.enabled AND c.status <> 'archived' ORDER BY s.community_id"""):
        s = dict(r)
        com = await community_of(pool, s["community_id"])
        if not com:
            continue
        n["communities"] += 1
        try:
            await seat_oldtimers(pool, s["community_id"])
            if not s["scored_at"] or _now() - s["scored_at"] > timedelta(hours=SCORE_EVERY_HOURS):
                got = await score_community(pool, s)
                n["proposed"] += got["proposed"]
                n["granted"] += got["granted"]
                await _notify_proposals(pool, tg_api, com, s)
            n["reminded"] += await _remind(pool, http, tg_api, com, s)
            await community_connect.tick(pool, tg_api, com)
            await community_growth.count_settled(pool, tg_api, com, s)
            await community_growth.milestone(pool, tg_api, com, s)
            todo = []
            if await tag_diff(pool, s):
                todo.append("tags")
            if s["auto_remove"] and await expired_members(pool, s):
                todo.append("remove")
            for action in todo:
                if not await pool.fetchval(
                        """SELECT 1 FROM operation_queue WHERE owner_id=$1 AND op_type='community_core'
                           AND params->>'community_id'=$2 AND params->>'action'=$3
                           AND (status IN ('pending','running') OR created_at > now() - interval '6 hours')
                           LIMIT 1""", com["owner_id"], str(com["id"]), action):
                    await operation_bus.submit(pool, com["owner_id"], "community_core",
                                               {"community_id": com["id"], "action": action})
        except PermissionError:
            log.info("community_core: тариф владельца не включает операцию community=%s", com["id"])
        except Exception:  # noqa: BLE001 — одно сообщество не останавливает остальные
            log.exception("community_core.tick community=%s", com["id"])
    return n


async def run_tick(pool) -> dict[str, int]:
    import aiohttp
    from config import BOT_TOKEN
    async with aiohttp.ClientSession() as http:
        return await tick(pool, http, cb.BotApiTelegram(http, BOT_TOKEN))


# ── Сводка для экрана и карточка участника ───────────────────────────────────

async def overview(pool, owner_id: int, community_id: int) -> dict[str, Any]:
    s = await get_settings(pool, community_id)
    async with pool.acquire() as conn:
        busy = await taken(conn, community_id)
    c = dict(await pool.fetchrow(
        f"""SELECT (SELECT COUNT(*) FROM cb_core_seats WHERE community_id=$1 AND revoked_at IS NULL) AS seats,
              (SELECT COUNT(*) FROM cb_members m WHERE {_LAUNCH_WHERE}) AS unseated,
              (SELECT COUNT(*) FROM cb_core_access WHERE community_id=$1 AND removed_at IS NULL AND until > now()) AS paid,
              (SELECT COALESCE(SUM(stars), 0) FROM cb_core_charges WHERE community_id=$1) AS stars_total,
              (SELECT COALESCE(SUM(stars), 0) FROM cb_core_charges WHERE community_id=$1
                AND created_at > now() - interval '30 days') AS stars_month,
              (SELECT COALESCE(SUM(usdt_cents), 0) FROM cb_core_charges WHERE community_id=$1) AS usdt_cents_total,
              (SELECT COALESCE(SUM(usdt_cents), 0) FROM cb_core_charges WHERE community_id=$1
                AND created_at > now() - interval '30 days') AS usdt_cents_month,
              (SELECT COUNT(*) FROM cb_core_returnees WHERE community_id=$1) AS returnees,
              (SELECT COUNT(*) FROM cb_core_returnees WHERE community_id=$1 AND used_by IS NOT NULL) AS returned,
              (SELECT COUNT(*) FROM cb_core_returnees WHERE community_id=$1 AND used_by IS NULL
                AND invited_at IS NULL) AS to_invite,
              (SELECT COUNT(*) FROM cb_connects WHERE community_id=$1 AND status='accepted') AS connects,
              (SELECT COUNT(*) FROM cb_connects WHERE community_id=$1
                AND (a_result IN ('deal','useful') OR b_result IN ('deal','useful'))) AS connects_useful,
              (SELECT COUNT(*) FROM cb_core_referrals WHERE community_id=$1) AS invited,
              (SELECT COUNT(*) FROM cb_core_referrals WHERE community_id=$1 AND counted_at IS NOT NULL) AS counted""",
        community_id))
    people = [dict(r) for r in await pool.fetch(
        """SELECT x.tg_user_id, x.status, x.state, x.score, x.evidence, x.below_since IS NOT NULL AS below,
                  COALESCE(NULLIF(m.full_name,''), m.username, '') AS name, COALESCE(m.username, '') AS username
           FROM cb_core_statuses x
           LEFT JOIN cb_members m ON m.community_id=x.community_id AND m.tg_user_id=x.tg_user_id
           WHERE x.community_id=$1 AND x.state IN ('proposed','active')
           ORDER BY (x.state='proposed') DESC, x.score DESC LIMIT 200""", community_id)]
    for p in people:
        p["evidence"] = cb._jsonb(p["evidence"]) or []
        p["status_label"], p["state_label"] = s[STATUS_FIELD[p["status"]]], STATE_LABELS[p["state"]]
    bots = [{"bot_id": r["bot_id"], "label": "@" + r["username"] if r["username"] else r["first_name"] or "бот"}
            for r in await pool.fetch("SELECT bot_id, username, first_name FROM managed_bots "
                                      "WHERE added_by=$1 AND is_active ORDER BY id", owner_id)]
    seats = [dict(r) for r in await pool.fetch(
        """SELECT s.seat_no, s.tg_user_id, s.source, COALESCE(NULLIF(m.full_name,''), m.username, '') AS name
           FROM cb_core_seats s LEFT JOIN cb_members m ON m.community_id=s.community_id AND m.tg_user_id=s.tg_user_id
           WHERE s.community_id=$1 AND s.revoked_at IS NULL ORDER BY s.seat_no DESC LIMIT 50""", community_id)]
    for x in seats:
        x["source_label"] = SOURCE_LABELS[x["source"]]
    expired = await expired_members(pool, s)
    from services import community_growth
    leaders = await community_growth.leaders(pool, community_id)
    for k in ("enabled_at", "scored_at", "created_at", "updated_at"):
        s[k] = s[k].isoformat() if s[k] else None
    free = max(0, s["founder_limit"] - busy)
    com = await community_of(pool, community_id)
    share = community_growth.share_url(s["gate_link"], community_growth.invite_text(
        com["title"], free=free, limit=s["founder_limit"])) if com and s["gate_link"] else ""
    from services import stars_payments
    return {"settings": s, "share": share, "stars_on": stars_payments.enabled(), "seats": seats, "leaders": leaders, "people": people, "bots": bots,
            "expired": [{"tg_user_id": e["tg_user_id"], "name": e["name"], "until": e["until"].isoformat()}
                        for e in expired[:100]],
            "stats": {**{k: int(v or 0) for k, v in c.items()}, "held": max(0, busy - int(c["seats"])),
                      "free": free, "expired": len(expired)}}


async def card(pool, s: dict[str, Any], tg: int, name: str) -> str:
    """Карточка участника для команды /level: что есть и чего не хватает."""
    st = await standing(pool, s, tg)
    res = (await evaluate(pool, s, tg))[tg]
    lines = [f"🏅 <b>{html.escape(name or 'Участник')}</b>"]
    if st["seat_no"]:
        lines.append(f"{html.escape(s['label_founder'])} №{st['seat_no']}, доступ бессрочный")
    elif st["until"]:
        lines.append(f"Доступ до {st['until']:%d.%m.%Y}")
    for status, field in STATUS_FIELD.items():
        label, r, need = html.escape(s[field]), res[status], s[f"{status}_min"]
        if status in st["statuses"]:
            lines.append(f"\n✅ <b>{label}</b>, вклад {r['score']}")
        else:
            todo = ([f"набрать ещё {need - r['score']} очков"] if r["score"] < need else []) + r["missing"]
            lines.append(f"\n<b>{label}</b>: {r['score']} из {need}"
                         + (f"\nОсталось: {html.escape('; '.join(todo))}" if todo else ""))
        lines += [html.escape(w) for w in r["why"] if not w.startswith("⚠️")]
    return "\n".join(lines)
