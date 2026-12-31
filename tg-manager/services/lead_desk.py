"""Карточка нового пользователя и быстрые действия из уведомления о нём.

ЗАЧЕМ. Уведомление «новый пользователь запустил бота / вступил в канал /
подал заявку» было строкой с ником: ни Telegram ID, ни телефона, ни одной
кнопки. Чтобы завести человека в CRM, пригласить его в другой ресурс или
написать ему, владелец переписывал ник руками в другой экран. Здесь:

* идентификация человека для текста уведомления — ID, @username, имя, язык,
  Premium и телефон, ЕСЛИ он есть на нашей стороне;
* лид (`user_leads`): кто пришёл, откуда, что с ним уже сделали. Кнопки
  уведомления несут только id лида, владелец проверяется запросом;
* действия: в CRM, сообщение от имени бота, сообщение от виртуального
  менеджера (назначенный аккаунт флота), приглашение в другой ресурс;
* журнал действий (`lead_actions`) — честная отметка в уведомлении и
  аналитика менеджера.

ТЕЛЕФОН. Bot API номер пользователя НЕ отдаёт ни в /start, ни в заявке, ни во
вступлении. Номер у нас бывает только в двух местах: человек сам поделился
контактом с одним из ботов владельца (`bot_users.phone`) или он есть в
контактах аккаунтов флота (`unified_contacts.phones`, синк книги контактов).
Других источников нет, и уведомление так и пишет: «нет данных», а не
выдумывает и не «пробивает».

Всё, что пишет или читает базу, — fail-soft: уведомление важнее карточки, и
сбой базы не должен его глушить (кнопок тогда просто не будет).
"""
from __future__ import annotations

import html
import json
import logging
from typing import Any

log = logging.getLogger(__name__)

# Типы событий, из которых рождается лид.
KINDS = {"start": "запустил бота", "join": "вступил", "join_request": "подал заявку"}

# Статусы лида: последнее, что с ним сделали (для отметки и аналитики).
STATUS_LABELS = {
    "new": "новый",
    "in_crm": "в CRM",
    "messaged": "написали",
    "invited": "пригласили",
    "replied": "ответил менеджеру",
}

ACTION_LABELS = {
    "crm": "📇 В CRM",
    "stage": "🎯 Стадия",
    "message": "✉️ Сообщение",
    "invite": "🔗 Приглашение",
    "note": "📝 Заметка",
    "remind": "⏰ Напоминание",
    "favorite": "⭐ Избранное",
    "opt_out": "🚫 Не писать",
    "kick": "🚷 Исключение",
    "reply": "💬 Ответ человека",
}
VIA_LABELS = {"bot": "от бота", "mgr": "от менеджера", "manager": "от менеджера",
              "botinvite": "в бота (Telegram)", "lead": "менеджеру"}

PHONE_UNKNOWN = ("нет данных — Telegram не передаёт номер ботам, пока человек "
                 "сам им не поделится")
PHONE_HIDDEN = "скрыт настройками приватности Telegram"
PHONE_CHECKING = "проверяю в профиле Telegram…"

# Живая проверка номера аккаунтом флота (профиль Telegram). Каждая — живая
# сессия и запрос резолва, поэтому: кэш на лиде, потолок в час на владельца
# и короткий срок, чтобы уведомление не ждало долго.
LIVE_CACHE_DAYS = 7
LIVE_PER_HOUR = 30
LIVE_TIMEOUT_S = 25.0
LIVE_ACCOUNTS = 2


# ── Идентификация (чистые функции) ─────────────────────────────────────────

def ident_from_user(user: dict | None) -> dict | None:
    """Пользователь Bot API → компактная идентификация. None — без id."""
    if not isinstance(user, dict):
        return None
    try:
        uid = int(user.get("id") or 0)
    except (TypeError, ValueError):
        return None
    if uid <= 0:
        return None
    return {
        "id": uid,
        "username": (user.get("username") or "").strip().lstrip("@")[:64],
        "first_name": (user.get("first_name") or "").strip()[:64],
        "last_name": (user.get("last_name") or "").strip()[:64],
        "language_code": (user.get("language_code") or "").strip()[:8],
        "is_premium": bool(user.get("is_premium")),
    }


def full_name(ident: dict | None) -> str:
    ident = ident or {}
    return " ".join(x for x in (ident.get("first_name"), ident.get("last_name")) if x).strip()


def identity_block(ident: dict | None, phone: str | None,
                   phone_state: str | None = None) -> str:
    """Строки «кто это» для уведомления. Всё из Telegram экранируется. ЧИСТАЯ."""
    if not ident or not ident.get("id"):
        return ""
    lines = []
    name = full_name(ident)
    if name:
        lines.append(f"👤 Имя: {html.escape(name)}")
    lines.append(f"🆔 TG ID: <code>{int(ident['id'])}</code>")
    uname = ident.get("username") or ""
    lines.append("🔗 Username: " + (f"@{html.escape(uname)}" if uname else "нет"))
    if phone:
        lines.append(f"📞 Телефон: <code>{html.escape(phone)}</code>")
    else:
        lines.append("📞 Телефон: " + {"hidden": PHONE_HIDDEN,
                                      "checking": PHONE_CHECKING}.get(
                                          phone_state or "", PHONE_UNKNOWN))
    extra = []
    if ident.get("language_code"):
        extra.append(f"язык {html.escape(ident['language_code'])}")
    if ident.get("is_premium"):
        extra.append("⭐ Premium")
    if extra:
        lines.append("ℹ️ " + ", ".join(extra))
    return "\n".join(lines)


def short_ident(ident: dict | None, who: str) -> str:
    """«@ник (id 123)» для сводки нескольких людей. who уже экранирован."""
    if not ident or not ident.get("id"):
        return who
    return f"{who} (<code>{int(ident['id'])}</code>)"


def recipient_label(lead: dict) -> str:
    uname = (lead.get("username") or "").strip()
    if uname:
        return "@" + html.escape(uname)
    name = full_name(lead)
    return html.escape(name) if name else f"ID {int(lead.get('tg_user_id') or 0)}"


def dm_ref(lead: dict) -> str | None:
    """Куда писать с аккаунта: @username надёжнее, иначе голый ID."""
    uname = (lead.get("username") or "").strip().lstrip("@")
    if uname:
        return uname
    uid = lead.get("tg_user_id")
    return str(int(uid)) if uid else None


def bot_can_write(lead: dict) -> bool:
    """Может ли написать СВОЙ бот владельца, через которого пришёл человек.

    Запустивший бота — да. Подавший заявку — тоже: Bot API разрешает боту
    написать заявителю, пока заявка не разобрана. Вступившему без /start
    бот писать не может (Telegram отвечает «bot can't initiate conversation»).
    Главный бот (bot_id=0) — бот платформы, не владельца: от него не пишем.
    """
    return int(lead.get("source_bot_id") or 0) > 0 and lead.get("source_kind") in (
        "start", "join_request")


def manager_peer_deep(lead: dict) -> dict:
    """Подсказка исполнителю ЛС, где искать человека по голому ID."""
    chats = []
    if lead.get("source_chat_id"):
        chats.append(str(int(lead["source_chat_id"])))
    return {"chats": chats, "name": full_name(lead)[:64], "scan_groups": True}


# ── База ───────────────────────────────────────────────────────────────────

async def lookup_phone(pool, owner_id: int, tg_user_id: int) -> str | None:
    """Номер человека, если он есть У ЭТОГО владельца. Иначе None."""
    try:
        row = await pool.fetchrow(
            "SELECT bu.phone FROM bot_users bu "
            "JOIN managed_bots mb ON mb.bot_id = bu.bot_id "
            "WHERE mb.added_by = $1 AND bu.user_id = $2 "
            "AND COALESCE(bu.phone, '') <> '' "
            "ORDER BY bu.last_seen DESC LIMIT 1",
            int(owner_id), int(tg_user_id))
        if row and row["phone"]:
            return str(row["phone"])
    except Exception:
        log.debug("lead_desk: телефон из bot_users", exc_info=True)
    try:
        raw = await pool.fetchval(
            "SELECT phones FROM unified_contacts "
            "WHERE owner_id = $1 AND telegram_user_id = $2 "
            "ORDER BY updated_at DESC NULLS LAST LIMIT 1",
            int(owner_id), int(tg_user_id))
        phones = json.loads(raw) if isinstance(raw, str) else (raw or [])
        for p in phones if isinstance(phones, list) else []:
            if p:
                return str(p)
    except Exception:
        log.debug("lead_desk: телефон из unified_contacts", exc_info=True)
    return None


def normalize_phone(raw) -> str | None:
    """Номер из профиля Telegram приходит цифрами без «+»."""
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return ("+" + digits) if len(digits) >= 7 else None


async def live_phone(pool, owner_id: int, lead_id: int | None, ident: dict, *,
                     chat_id: int = 0) -> tuple[str | None, str | None]:
    """Номер, который отдаёт САМ Telegram: профиль человека глазами аккаунта.

    Видно, только если человек открыл номер в настройках приватности (или
    аккаунт у него в контактах). Возвращает (номер, состояние):
    found / hidden / unresolved; (None, None) — проверка не делалась
    (лимит, нет аккаунтов, сбой). Никогда не бросает.
    """
    try:
        return await _live_phone(pool, owner_id, lead_id, ident, chat_id=chat_id)
    except Exception:
        log.debug("lead_desk: живая проверка номера", exc_info=True)
        return None, None


async def _live_phone(pool, owner_id, lead_id, ident, *, chat_id=0):
    import asyncio

    uid = int(ident["id"])
    if lead_id:
        row = await pool.fetchrow(
            "SELECT tg_phone, phone_state, phone_checked_at > now() - make_interval("
            "days => $3) AS fresh FROM user_leads WHERE id = $1 AND owner_id = $2",
            int(lead_id), int(owner_id), LIVE_CACHE_DAYS)
        if row and row["fresh"]:
            return row["tg_phone"], row["phone_state"]
    recent = await pool.fetchval(
        "SELECT count(*) FROM user_leads WHERE owner_id = $1 "
        "AND phone_checked_at > now() - interval '1 hour'", int(owner_id))
    if int(recent or 0) >= LIVE_PER_HOUR:
        return None, None
    order: list[int] = []
    mgr = await get_manager(pool, owner_id)
    if mgr:
        order.append(int(mgr["account_id"]))
    for a in await manager_candidates(pool, owner_id, limit=LIVE_ACCOUNTS + 1):
        if int(a["id"]) not in order:
            order.append(int(a["id"]))
    if not order:
        return None, None
    from database import db
    from services import account_console

    deep = {"chats": [str(int(chat_id))] if chat_id else [],
            "name": full_name(ident)[:64], "scan_groups": False}
    phone, state = None, None
    for acc_id in order[:LIVE_ACCOUNTS]:
        live = _listener_client(acc_id)
        try:
            if live is not None:
                # Менеджер держит живое соединение (слушает ответы): второй
                # коннект той же сессии убил бы ключ — спрашиваем его клиентом.
                r = await asyncio.wait_for(account_console.profile_via_client(
                    live, uid, None, deep, ident.get("username") or None),
                    timeout=LIVE_TIMEOUT_S)
            else:
                acc = await db.get_account_for_telethon(pool, acc_id, int(owner_id))
                if not acc or not acc.get("session_str"):
                    continue
                r = await asyncio.wait_for(account_console.get_user_profile(
                    acc["session_str"], dict(acc), uid, pool=pool, deep=deep,
                    username=ident.get("username") or None), timeout=LIVE_TIMEOUT_S)
        except Exception:
            continue
        if r.get("ok"):
            phone = normalize_phone((r.get("profile") or {}).get("phone"))
            state = "found" if phone else "hidden"
            break
        if r.get("code") == "unresolved":
            state = "unresolved"
    if lead_id and state:
        await pool.execute(
            "UPDATE user_leads SET tg_phone = $3, phone_state = $4, "
            "phone_checked_at = now() WHERE id = $1 AND owner_id = $2",
            int(lead_id), int(owner_id), phone, state)
    return phone, state


async def record_lead(pool, owner_id: int, ident: dict, *, kind: str,
                      bot_id: int = 0, chat_id: int = 0, title: str = "") -> int | None:
    """Завести/обновить лид. Возвращает id или None (fail-soft)."""
    if not ident or not ident.get("id") or not owner_id:
        return None
    kind = kind if kind in KINDS else "start"
    try:
        return await pool.fetchval(
            "INSERT INTO user_leads (owner_id, tg_user_id, username, first_name, "
            " last_name, language_code, is_premium, source_kind, source_bot_id, "
            " source_chat_id, source_title) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) "
            "ON CONFLICT (owner_id, tg_user_id) DO UPDATE SET "
            " username = COALESCE(NULLIF(EXCLUDED.username, ''), user_leads.username), "
            " first_name = COALESCE(NULLIF(EXCLUDED.first_name, ''), user_leads.first_name), "
            " last_name = COALESCE(NULLIF(EXCLUDED.last_name, ''), user_leads.last_name), "
            " language_code = COALESCE(NULLIF(EXCLUDED.language_code, ''), user_leads.language_code), "
            " is_premium = EXCLUDED.is_premium, "
            " source_kind = EXCLUDED.source_kind, "
            " source_bot_id = EXCLUDED.source_bot_id, "
            " source_chat_id = EXCLUDED.source_chat_id, "
            " source_title = EXCLUDED.source_title, "
            " events = user_leads.events + 1, last_event_at = now() "
            "RETURNING id",
            int(owner_id), int(ident["id"]), ident.get("username") or "",
            ident.get("first_name") or "", ident.get("last_name") or "",
            ident.get("language_code") or "", bool(ident.get("is_premium")),
            kind, int(bot_id or 0), int(chat_id or 0), (title or "")[:128])
    except Exception:
        log.warning("lead_desk: лид не записан owner=%s", owner_id, exc_info=True)
        return None


async def get_lead(pool, owner_id: int, lead_id: int) -> dict | None:
    """Лид владельца. Чужой id — None (скоуп держит запрос)."""
    row = await pool.fetchrow(
        "SELECT * FROM user_leads WHERE id = $1 AND owner_id = $2",
        int(lead_id), int(owner_id))
    return dict(row) if row else None


async def log_action(pool, owner_id: int, lead_id: int, action: str, *, via: str = "",
                     ok: bool = True, detail: str = "", op_id: int | None = None,
                     status: str | None = None) -> None:
    try:
        await pool.execute(
            "INSERT INTO lead_actions (owner_id, lead_id, action, via, ok, detail, op_id) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7)",
            int(owner_id), int(lead_id), action, via, bool(ok), (detail or "")[:300], op_id)
        if ok:
            await pool.execute(
                "UPDATE user_leads SET last_action = $3, last_action_at = now(), "
                "status = COALESCE($4, status) WHERE id = $1 AND owner_id = $2",
                int(lead_id), int(owner_id), action, status)
    except Exception:
        log.warning("lead_desk: действие не записано lead=%s", lead_id, exc_info=True)


async def recent_actions(pool, owner_id: int, lead_id: int, limit: int = 5) -> list[dict]:
    rows = await pool.fetch(
        "SELECT action, via, ok, detail, created_at FROM lead_actions "
        "WHERE owner_id = $1 AND lead_id = $2 ORDER BY created_at DESC LIMIT $3",
        int(owner_id), int(lead_id), int(limit))
    return [dict(r) for r in rows or ()]


# ── CRM ────────────────────────────────────────────────────────────────────

async def to_crm(pool, owner_id: int, lead: dict) -> dict:
    """Завести контакт и сделку стадии «Лид». Повтор — без второй строки.

    Возвращает {"contact_id", "created": bool, "stage", "stage_label"}.
    """
    from services.contacts_hub import crm_engine
    from services.contacts_hub.repository import ensure_contact_by_telegram_id

    cid = await ensure_contact_by_telegram_id(
        pool, int(owner_id), int(lead["tg_user_id"]),
        username=lead.get("username") or None,
        first_name=lead.get("first_name") or None,
        last_name=lead.get("last_name") or None)
    if not cid:
        raise RuntimeError("контакт не создан")
    cid = str(cid)
    existing = await crm_engine.get_crm_data(pool, int(owner_id), cid)
    created = existing is None
    if created:
        source = KINDS.get(lead.get("source_kind") or "", "пришёл")
        where = lead.get("source_title") or ""
        await crm_engine.upsert_crm(pool, int(owner_id), cid, {
            "stage": "lead",
            "custom_fields": {"source": "notify", "source_kind": lead.get("source_kind"),
                              "source_bot_id": lead.get("source_bot_id"),
                              "source_chat_id": lead.get("source_chat_id")},
        })
        try:
            await crm_engine.log_crm_activity(
                pool, int(owner_id), cid, "note",
                f"Из уведомления: {source}{(' — ' + where) if where else ''}")
        except Exception:
            log.debug("lead_desk: касание CRM", exc_info=True)
        stage = "lead"
    else:
        stage = existing.get("stage") or "lead"
    try:
        await pool.execute(
            "UPDATE user_leads SET contact_id = $3::uuid WHERE id = $1 AND owner_id = $2",
            int(lead["id"]), int(owner_id), cid)
    except Exception:
        log.debug("lead_desk: привязка контакта", exc_info=True)
    return {"contact_id": cid, "created": created, "stage": stage,
            "stage_label": crm_engine.STAGE_LABELS.get(stage, stage)}


async def crm_touch(pool, owner_id: int, lead: dict, text: str) -> None:
    """Отметить касание в CRM, если человек уже там (не заводит контакт)."""
    cid = lead.get("contact_id")
    if not cid:
        return
    try:
        from services.contacts_hub import crm_engine
        await crm_engine.log_crm_activity(pool, int(owner_id), str(cid), "message", text[:300])
    except Exception:
        log.debug("lead_desk: касание после сообщения", exc_info=True)


async def set_stage(pool, owner_id: int, lead: dict, stage: str) -> dict:
    """Перевести лида по воронке CRM (заведёт в CRM, если ещё нет)."""
    from services.contacts_hub import crm_engine

    if stage not in crm_engine.STAGE_LABELS:
        raise crm_engine.BadStage("Неизвестная стадия сделки")
    res = await to_crm(pool, owner_id, lead)
    if res["stage"] != stage:
        await crm_engine.upsert_crm(pool, int(owner_id), res["contact_id"], {"stage": stage})
    res["stage"] = stage
    res["stage_label"] = crm_engine.STAGE_LABELS[stage]
    return res


async def add_note(pool, owner_id: int, lead: dict, text: str) -> dict:
    """Заметка о человеке — касание «Заметка» в его CRM."""
    from services.contacts_hub import crm_engine

    res = await to_crm(pool, owner_id, lead)
    await crm_engine.log_crm_activity(pool, int(owner_id), res["contact_id"], "note",
                                      (text or "")[:1000])
    return res


# Варианты «напомнить через»: ключ кнопки → (часы, подпись).
REMIND_OPTIONS = {"1h": (1, "через час"), "3h": (3, "через 3 часа"),
                  "1d": (24, "завтра"), "3d": (72, "через 3 дня"),
                  "7d": (168, "через неделю")}


def _crm_reminder_markup(base_url: str, contact_id: str, markup=None):
    """Add an exact CRM destination; the link is not an authorization token."""
    from urllib.parse import unquote_plus, urlsplit, urlunsplit
    from uuid import UUID

    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
    from bot.handlers.botmother_menu import _valid_mini_app_url

    try:
        cid = str(UUID(contact_id))
        source = urlsplit(base_url.strip())
        if (cid != contact_id.lower() or source.scheme != "https" or not source.hostname
                or source.username is not None or source.password is not None):
            return markup
        normalized = _valid_mini_app_url(urlunsplit(source._replace(query="", fragment="")))
        if not normalized:
            return markup
        parts = urlsplit(normalized)
        query = [pair for pair in source.query.split("&")
                 if pair and unquote_plus(pair.partition("=")[0]) != "crm_contact"]
        query.append(f"crm_contact={cid}")
        url = urlunsplit(parts._replace(query="&".join(query), fragment=f"crm_contact:{cid}"))
        button = InlineKeyboardButton(text="💼 Открыть CRM-карточку", web_app=WebAppInfo(url=url))
        rows = markup.inline_keyboard if markup is not None else []
        return InlineKeyboardMarkup(inline_keyboard=[[button], *rows])
    except (AttributeError, TypeError, ValueError):
        return markup


async def schedule_reminder(pool, owner_id: int, lead: dict, key: str,
                            reply_markup=None) -> dict:
    """Напоминание связаться: срок в CRM + сообщение владельцу в срок.

    Срок пишется в `contact_crm.next_reminder_at` (видно в CRM как «просрочено»),
    а само напоминание ложится в очередь уведомлений со сроком в будущем —
    тот же фоновый цикл доставки (`notify_outbox`), без нового цикла.
    """
    from datetime import datetime, timedelta, timezone

    from config import MINI_APP_URL
    from services import notify_outbox
    from services.contacts_hub import crm_engine

    hours, label = REMIND_OPTIONS[key]
    res = await to_crm(pool, owner_id, lead)
    due = datetime.now(timezone.utc) + timedelta(hours=hours)
    who = recipient_label(lead)
    await crm_engine.upsert_crm(pool, int(owner_id), res["contact_id"], {
        "next_reminder_at": due, "next_reminder_text": f"Связаться: {who}"[:200]})
    # Сообщение в срок кладётся ниже своей отложенной доставкой; помечаем его
    # отправленным заранее, иначе цикл crm_reminders прислал бы второе.
    try:
        await pool.execute(
            "UPDATE contact_crm SET reminder_sent_at = $3 "
            "WHERE owner_id = $1 AND contact_id = $2::uuid",
            int(owner_id), res["contact_id"], due)
    except Exception:
        # Пометка — защита от дубля, а не условие напоминания: без неё придёт
        # второе сообщение, но первое не пропадёт.
        log.debug("lead_desk: пометка напоминания не записана", exc_info=True)
    queued = await notify_outbox.enqueue(
        pool, int(owner_id), "lead_reminder",
        f"⏰ <b>Напоминание</b>: связаться с {who} "
        f"(<code>{int(lead['tg_user_id'])}</code>)",
        _crm_reminder_markup(MINI_APP_URL, res["contact_id"], reply_markup), delay_s=hours * 3600)
    return {"due": due, "label": label, "queued": queued}


async def toggle_favorite(pool, owner_id: int, lead: dict) -> bool:
    """⭐ Избранное в контактах. Возвращает новое состояние."""
    res = await to_crm(pool, owner_id, lead)
    return bool(await pool.fetchval(
        "UPDATE unified_contacts SET is_favorite = NOT COALESCE(is_favorite, FALSE), "
        "updated_at = now() WHERE id = $1::uuid AND owner_id = $2 RETURNING is_favorite",
        res["contact_id"], int(owner_id)))


async def opt_out(pool, owner_id: int, lead: dict) -> list[str]:
    """«Не писать»: id и ник — в реестр отказов (его читают рассылки ЛС и инвайт)."""
    from services import contact_opt_out

    out = []
    for raw in (str(int(lead["tg_user_id"])), lead.get("username") or ""):
        if raw:
            t = await contact_opt_out.add(pool, int(owner_id), raw,
                                          reason="Отметка из уведомления", source="notify")
            if t:
                out.append(t)
    return out


async def kick(pool, http, main_bot, owner_id: int, lead: dict) -> dict:
    """Исключить вступившего из чата (бан + снятие бана: вернуться он сможет).

    Действует тот бот, через которого пришло событие: подключённый — своим
    токеном, главный — сам. Нужно право бота «Блокировка участников».
    """
    chat_id = int(lead.get("source_chat_id") or 0)
    uid = int(lead["tg_user_id"])
    if not chat_id:
        return {"ok": False, "error": "Человек пришёл не из чата — исключать неоткуда"}
    bot_id = int(lead.get("source_bot_id") or 0)
    if bot_id:
        row = await pool.fetchrow(
            "SELECT token FROM managed_bots WHERE bot_id = $1 AND added_by = $2",
            bot_id, int(owner_id))
        if not row:
            return {"ok": False, "error": "Бот не найден среди ваших"}
        from services import bot_api
        from services.token_vault import decrypt_token

        token = decrypt_token(row["token"] or "")
        data = await bot_api._call(http, token, "banChatMember", chat_id=chat_id, user_id=uid)
        if data.get("ok"):
            await bot_api._call(http, token, "unbanChatMember", chat_id=chat_id,
                                user_id=uid, only_if_banned=True)
            return {"ok": True}
        return {"ok": False, "error": kick_error_ru(str(data.get("description") or ""))}
    try:
        await main_bot.ban_chat_member(chat_id, uid)
        await main_bot.unban_chat_member(chat_id, uid, only_if_banned=True)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": kick_error_ru(str(e))}


def kick_error_ru(desc: str) -> str:
    d = (desc or "").lower()
    if "not enough rights" in d or "admin" in d or "rights" in d:
        return "У бота нет права «Блокировка участников» в этом чате"
    if "user not found" in d or "participant" in d:
        return "Человека уже нет в чате"
    return "Telegram не принял действие"


# ── Виртуальный менеджер ───────────────────────────────────────────────────

async def get_manager(pool, owner_id: int) -> dict | None:
    """Назначенный аккаунт-менеджер, если он жив (активен и с сессией)."""
    row = await pool.fetchrow(
        "SELECT vm.account_id, a.phone, a.username, a.first_name "
        "FROM virtual_managers vm JOIN tg_accounts a "
        "  ON a.id = vm.account_id AND a.owner_id = vm.owner_id "
        "WHERE vm.owner_id = $1 AND vm.enabled AND a.is_active "
        "AND a.session_str IS NOT NULL",
        int(owner_id))
    return dict(row) if row else None


def _listener_client(acc_id: int):
    """Клиент аккаунта, если его слушает этот процесс (см. audience_listener)."""
    try:
        from services import audience_listener
        return audience_listener.client_for(int(acc_id))
    except Exception:
        return None


async def manager_candidates(pool, owner_id: int, limit: int = 8) -> list[dict]:
    rows = await pool.fetch(
        "SELECT id, phone, username, first_name FROM tg_accounts "
        "WHERE owner_id = $1 AND is_active AND session_str IS NOT NULL "
        "ORDER BY id LIMIT $2", int(owner_id), int(limit))
    return [dict(r) for r in rows or ()]


async def set_manager(pool, owner_id: int, account_id: int) -> bool:
    """Назначить менеджером СВОЙ живой аккаунт. Чужой/мёртвый — False."""
    ok = await pool.fetchval(
        "SELECT 1 FROM tg_accounts WHERE id = $1 AND owner_id = $2 AND is_active "
        "AND session_str IS NOT NULL", int(account_id), int(owner_id))
    if not ok:
        return False
    prev = await pool.fetchval(
        "SELECT account_id FROM virtual_managers WHERE owner_id = $1", int(owner_id))
    await pool.execute(
        "INSERT INTO virtual_managers (owner_id, account_id) VALUES ($1, $2) "
        "ON CONFLICT (owner_id) DO UPDATE SET account_id = EXCLUDED.account_id, "
        "enabled = TRUE, updated_at = now()", int(owner_id), int(account_id))
    # Менеджер принимает ответы: аккаунт держит постоянное соединение
    # (audience_listener подключит его в течение минуты). Прежний менеджер
    # слушать перестаёт и возвращается в обычные операции.
    await pool.execute(
        "UPDATE tg_accounts SET listener_enabled = TRUE WHERE id = $1 AND owner_id = $2",
        int(account_id), int(owner_id))
    if prev and int(prev) != int(account_id):
        # Прежний аккаунт может вести менеджер продаж (services/account_sales):
        # ему приём сообщений нужен по-прежнему.
        await pool.execute(
            "UPDATE tg_accounts SET listener_enabled = FALSE WHERE id = $1 AND owner_id = $2 "
            "AND NOT EXISTS (SELECT 1 FROM bot_sales_personas p WHERE p.account_id = $1 "
            "AND p.owner_id = $2) "
            "AND NOT EXISTS (SELECT 1 FROM sales_persona_extra e WHERE e.kind = 'account' "
            "AND e.target_id = $1 AND e.owner_id = $2)",
            int(prev), int(owner_id))
    return True


def account_label(acc: dict) -> str:
    uname = (acc.get("username") or "").strip()
    if uname:
        return "@" + uname
    name = (acc.get("first_name") or "").strip()
    phone = str(acc.get("phone") or "")
    tail = ("…" + phone[-4:]) if len(phone) >= 4 else phone
    return (name + " " + tail).strip() or f"аккаунт {acc.get('id') or acc.get('account_id')}"


# Потолок ручных сообщений менеджера в час: живой аккаунт, пишущий
# незнакомым, быстрее всего ловит спам-блок (PeerFlood).
MANAGER_PER_HOUR = 30
DIRECT_TIMEOUT_S = 40.0


def _telethon_error_ru(exc: BaseException) -> str:
    name = type(exc).__name__
    text = str(exc)
    if name == "PeerUnresolvedError":
        return ("Менеджер не нашёл человека: у него нет @username, а общих "
                "чатов и переписки нет")
    if "PeerFlood" in name or "PEER_FLOOD" in text:
        return "Telegram временно запретил менеджеру писать незнакомым. Попробуйте завтра"
    if "FloodWait" in name or "FLOOD_WAIT" in text:
        return "Telegram просит подождать с отправкой, попробуйте через несколько минут"
    if "Privacy" in name or "PRIVACY" in text:
        return "Человек запретил писать ему тем, кого нет в контактах"
    if "Blocked" in name or "BLOCKED" in text:
        return "Человек заблокировал аккаунт менеджера"
    if isinstance(exc, TimeoutError) or name == "TimeoutError":
        return "Telegram не ответил вовремя, попробуйте ещё раз"
    return "Telegram не принял сообщение менеджера"


async def _send_direct(client, lead: dict, text: str) -> None:
    """ЛС живым клиентом менеджера. Ошибки Telethon — наружу."""
    import asyncio

    from services.account_manager import resolve_user_peer

    uid = int(lead["tg_user_id"])
    peer = None
    uname = (lead.get("username") or "").strip().lstrip("@")
    if uname:
        try:
            ent = await asyncio.wait_for(client.get_input_entity(uname), timeout=15)
            if getattr(ent, "user_id", None) == uid:
                peer = ent
        except (ValueError, TypeError):
            peer = None
    if peer is None:
        peer = await resolve_user_peer(client, uid, None, manager_peer_deep(lead))
    await asyncio.wait_for(client.send_message(peer, text), timeout=15)


async def send_from_manager(pool, owner_id: int, lead: dict, text: str) -> dict:
    """ЛС от виртуального менеджера.

    Менеджер слушает ответы, то есть держит живое соединение, и операция его
    не получит (аккаунт арендован слушателем). Поэтому, когда этот процесс
    его слушает, сообщение уходит сразу его же клиентом. Иначе (ещё не
    подключился, другой процесс) — операцией ЛС, как раньше.

    {"ok", "sent"|"op_id", "manager"} или {"ok": False, "error"}.
    """
    mgr = await get_manager(pool, owner_id)
    if not mgr:
        return {"ok": False, "error": "Виртуальный менеджер не назначен"}
    ref = dm_ref(lead)
    if not ref:
        return {"ok": False, "error": "Некому писать: нет ни @username, ни ID"}
    from services import contact_opt_out
    for raw in (str(int(lead["tg_user_id"])), lead.get("username") or ""):
        if raw and await contact_opt_out.is_opted_out(pool, int(owner_id), raw):
            return {"ok": False, "error": "Человек отмечен «Не писать». Снять отметку "
                                          "можно в карточке контакта"}
    sent_hour = await pool.fetchval(
        "SELECT count(*) FROM lead_actions WHERE owner_id = $1 AND via = 'mgr' "
        "AND ok AND created_at > now() - interval '1 hour'", int(owner_id))
    if int(sent_hour or 0) >= MANAGER_PER_HOUR:
        return {"ok": False, "error": f"Менеджер уже отправил {MANAGER_PER_HOUR} сообщений "
                                      "за час. Так Telegram не заблокирует его за спам: "
                                      "продолжите через час"}
    label = account_label(mgr)
    client = _listener_client(int(mgr["account_id"]))
    if client is not None:
        import asyncio
        try:
            await asyncio.wait_for(_send_direct(client, lead, text), timeout=DIRECT_TIMEOUT_S)
        except Exception as exc:
            log.info("lead_desk: ЛС менеджера lead=%s: %s", lead.get("id"), exc)
            return {"ok": False, "error": _telethon_error_ru(exc), "manager": label}
        return {"ok": True, "sent": True, "manager": label}
    params: dict[str, Any] = {"account_ids": [int(mgr["account_id"])],
                              "usernames": [ref], "text": text, "delay": 5}
    if ref.isdigit():
        params["peer_deep"] = {ref: manager_peer_deep(lead)}
    from services import operation_bus
    op_id = await operation_bus.submit(
        pool, int(owner_id), "bulk_dm_adhoc", params, total_items=1,
        label=f"Менеджер → {('@' + ref) if not ref.isdigit() else 'ID ' + ref}")
    return {"ok": True, "op_id": op_id, "manager": label}


# ── Ответы человека менеджеру и переписка ──────────────────────────────────

REPLY_PREVIEW = 700
_MANAGER_INBOUND_SCOPE = (
    "SELECT 1 FROM virtual_managers vm JOIN tg_accounts a"
    " ON a.id = vm.account_id AND a.owner_id = vm.owner_id"
    " WHERE vm.owner_id = $1 AND vm.account_id = $2 AND vm.enabled"
    " AND a.is_active IS TRUE AND a.session_str IS NOT NULL"
    " AND btrim(a.session_str, CHR(9)||CHR(10)||CHR(13)||' ') <> ''"
)


async def on_manager_inbound(pool, bot, owner_id: int, acc_id: int, peer: dict,
                             text: str) -> bool:
    """Личное сообщение, пришедшее аккаунту. Если это менеджер владельца и
    пишет его лид: записать ответ, продвинуть по CRM, показать владельцу
    текст с кнопками. True — это был ответ лида.
    """
    uid = peer.get("peer_user_id")
    if not uid or not text:
        return False
    # The listener retains an owner snapshot. Resolve its current binding in
    # the same committed statement that admits the inbound lead event.
    row = await pool.fetchrow(
        "UPDATE user_leads SET replies = replies + 1, last_inbound_at = now(), "
        " status = 'replied', "
        " username = COALESCE(NULLIF($4, ''), username) "
        "WHERE owner_id = $1 AND tg_user_id = $3 AND EXISTS ("
        + _MANAGER_INBOUND_SCOPE + " FOR SHARE OF vm, a) RETURNING *",
        int(owner_id), int(acc_id), int(uid), (peer.get("peer_username") or "")[:64])
    if not row:
        return False
    lead = dict(row)
    await log_action(pool, owner_id, lead["id"], "reply", via="lead", detail=text,
                     status="replied")
    stage_line = ""
    try:
        res = await to_crm(pool, owner_id, lead)
        lead["contact_id"] = res["contact_id"]
        from services.contacts_hub import crm_engine
        await crm_engine.log_crm_activity(pool, int(owner_id), res["contact_id"],
                                          "message", ("Ответ: " + text)[:300])
        if res["stage"] == "lead":
            # Ответил — уже не холодный лид: «Контакт» установлен.
            res = await set_stage(pool, owner_id, lead, "contact")
            stage_line = f"\n🎯 CRM: «{html.escape(res['stage_label'])}» — человек ответил"
    except Exception:
        log.debug("lead_desk: CRM по ответу", exc_info=True)
    body = text if len(text) <= REPLY_PREVIEW else text[:REPLY_PREVIEW] + "…"
    msg = (f"💬 <b>{recipient_label(lead)} ответил менеджеру</b> "
           f"(<code>{int(lead['tg_user_id'])}</code>)\n\n"
           f"<blockquote>{html.escape(body)}</blockquote>{stage_line}")
    from database import db
    from services import bot_event_notify as ben
    # CRM work above can await several reads/writes. A binding lost in that
    # interval must not be handed to the notification pipeline. An already
    # admitted/in-flight delivery is outside this local recheck.
    if not await pool.fetchval(_MANAGER_INBOUND_SCOPE, int(owner_id), int(acc_id)):
        return True
    await db.notify_if_enabled(pool, bot, int(owner_id), "lead_reply", msg,
                               reply_markup=ben.reply_buttons(lead),
                               dedup_key=f"lead_reply:{lead['id']}:{lead['replies']}",
                               project={"account_id": int(acc_id)})
    return True


async def dialog(pool, owner_id: int, lead_id: int, limit: int = 8) -> list[dict]:
    """Переписка с человеком: наши сообщения и его ответы, старые сверху."""
    rows = await pool.fetch(
        "SELECT action, via, detail, created_at FROM lead_actions "
        "WHERE owner_id = $1 AND lead_id = $2 AND ok "
        "AND action IN ('message', 'invite', 'reply') AND detail <> '' "
        "ORDER BY created_at DESC LIMIT $3", int(owner_id), int(lead_id), int(limit))
    return [dict(r) for r in reversed(rows or ())]


def dialog_text(items: list[dict]) -> str:
    if not items:
        return ""
    lines = ["<b>Переписка</b>"]
    for it in items:
        who = "← Человек" if it["action"] == "reply" else (
            "→ Бот" if it.get("via") == "bot" else "→ Менеджер")
        body = (it.get("detail") or "")[:200]
        lines.append(f"{it['created_at']:%d.%m %H:%M} {who}: {html.escape(body)}")
    return "\n".join(lines)


# ── Шаблоны сообщений ──────────────────────────────────────────────────────

BUILTIN_TEMPLATES = [
    ("👋 Приветствие", "Здравствуйте! Спасибо, что заглянули. Подскажите, что вас "
                      "интересует — с радостью помогу."),
    ("🎁 Предложение", "Здравствуйте! У нас для новых участников есть специальное "
                      "предложение. Рассказать подробнее?"),
]
TEMPLATES_MAX = 20
TEMPLATE_TITLE_MAX = 32


async def list_templates(pool, owner_id: int) -> list[dict]:
    """Шаблоны владельца: сначала свои (ключ t<id>), затем встроенные (d<i>)."""
    out: list[dict] = []
    try:
        rows = await pool.fetch(
            "SELECT id, title, body FROM lead_templates WHERE owner_id = $1 "
            "ORDER BY id LIMIT $2", int(owner_id), TEMPLATES_MAX)
        out = [{"key": f"t{int(r['id'])}", "title": r["title"], "body": r["body"],
                "custom": True} for r in rows or ()]
    except Exception:
        log.debug("lead_desk: свои шаблоны", exc_info=True)
    out += [{"key": f"d{i}", "title": t, "body": b, "custom": False}
            for i, (t, b) in enumerate(BUILTIN_TEMPLATES)]
    return out


async def get_template(pool, owner_id: int, key: str) -> dict | None:
    key = str(key or "")
    if key.startswith("d") and key[1:].isdigit():
        i = int(key[1:])
        if i < len(BUILTIN_TEMPLATES):
            t, b = BUILTIN_TEMPLATES[i]
            return {"key": key, "title": t, "body": b, "custom": False}
        return None
    if key.startswith("t") and key[1:].isdigit() and len(key) <= 20:
        r = await pool.fetchrow(
            "SELECT id, title, body FROM lead_templates WHERE id = $1 AND owner_id = $2",
            int(key[1:]), int(owner_id))
        if r:
            return {"key": key, "title": r["title"], "body": r["body"], "custom": True}
    return None


def template_title(body: str, title: str = "") -> str:
    """Подпись кнопки: своя или начало текста."""
    t = (title or "").strip() or " ".join((body or "").split())
    return t if len(t) <= TEMPLATE_TITLE_MAX else t[:TEMPLATE_TITLE_MAX - 1].rstrip() + "…"


async def add_template(pool, owner_id: int, body: str, title: str = "") -> dict:
    body = (body or "").strip()
    if not body:
        return {"ok": False, "error": "Пустой текст шаблона"}
    if len(body) > 4000:
        return {"ok": False, "error": "Текст длиннее 4000 символов"}
    n = await pool.fetchval("SELECT count(*) FROM lead_templates WHERE owner_id = $1",
                            int(owner_id))
    if int(n or 0) >= TEMPLATES_MAX:
        return {"ok": False, "error": f"Уже {TEMPLATES_MAX} шаблонов. Удалите ненужный"}
    tid = await pool.fetchval(
        "INSERT INTO lead_templates (owner_id, title, body) VALUES ($1, $2, $3) RETURNING id",
        int(owner_id), template_title(body, title), body)
    return {"ok": True, "id": int(tid)}


async def update_template(pool, owner_id: int, template_id: int, body: str,
                          title: str = "") -> dict:
    """Поправить свой шаблон. Проверки те же, что при добавлении.

    Шаблон ответа жил «только создать и удалить»: опечатку в тексте на четыре
    тысячи знаков владелец правил, стирая шаблон и набирая его заново. Встроенные
    шаблоны (ключ d…) здесь не трогаются вовсе: у них нет своего номера, и
    менять общие образцы владелец не просил.
    """
    body = (body or "").strip()
    if not body:
        return {"ok": False, "error": "Пустой текст шаблона"}
    if len(body) > 4000:
        return {"ok": False, "error": "Текст длиннее 4000 символов"}
    was = await pool.fetchrow(
        "SELECT title, body FROM lead_templates WHERE id = $1 AND owner_id = $2",
        int(template_id), int(owner_id))
    if was is None:
        return {"ok": False, "status": 404,
                "error": "Шаблон не найден — возможно, он удалён"}
    # Подпись кнопки бывает своя, а бывает взята из начала текста. Если она
    # была взята — после правки текста берём её заново, иначе на кнопке
    # осталась бы первая строка СТАРОГО текста. Свою подпись не трогаем.
    derived = was["title"] == template_title(was["body"])
    name = template_title(body) if derived else template_title(body, title or was["title"])
    row = await pool.fetchrow(
        "UPDATE lead_templates SET title = $3, body = $4 "
        "WHERE id = $1 AND owner_id = $2 RETURNING id, title, body",
        int(template_id), int(owner_id), name, body)
    if row is None:
        return {"ok": False, "status": 404,
                "error": "Шаблон не найден — возможно, он удалён"}
    return {"ok": True, "id": int(row["id"]), "title": row["title"],
            "body": row["body"]}


async def delete_template(pool, owner_id: int, template_id: int) -> bool:
    r = await pool.execute("DELETE FROM lead_templates WHERE id = $1 AND owner_id = $2",
                           int(template_id), int(owner_id))
    return r == "DELETE 1"


# ── Сводка «пришли несколько человек» ──────────────────────────────────────

BATCH_BUTTONS = 8


async def save_batch(pool, owner_id: int, lead_ids: list[int]) -> int | None:
    ids = [int(x) for x in lead_ids if x][:BATCH_BUTTONS]
    if len(ids) < 2:
        return None
    try:
        return await pool.fetchval(
            "INSERT INTO lead_batches (owner_id, lead_ids) VALUES ($1, $2) RETURNING id",
            int(owner_id), ids)
    except Exception:
        log.debug("lead_desk: состав сводки", exc_info=True)
        return None


async def batch_leads(pool, owner_id: int, batch_id: int) -> list[dict]:
    """Люди сводки (только свои лиды), в исходном порядке."""
    ids = await pool.fetchval(
        "SELECT lead_ids FROM lead_batches WHERE id = $1 AND owner_id = $2",
        int(batch_id), int(owner_id))
    if not ids:
        return []
    rows = await pool.fetch(
        "SELECT * FROM user_leads WHERE owner_id = $1 AND id = ANY($2::bigint[])",
        int(owner_id), list(ids))
    by_id = {int(r["id"]): dict(r) for r in rows or ()}
    return [by_id[int(i)] for i in ids if int(i) in by_id]


# ── Сообщение от бота ──────────────────────────────────────────────────────

SEND_ERRORS_RU = {
    "blocked": "Человек заблокировал бота",
    "deactivated": "Аккаунт человека удалён",
    "not_started": "Бот не может написать первым: человек не запускал этого бота",
    "unauthorized": "Токен бота больше не действует",
    "flood": "Telegram временно ограничил отправку, попробуйте через минуту",
    "unavailable": "Telegram недоступен, попробуйте позже",
    "bad_request": "Telegram не принял текст сообщения",
}


async def send_from_bot(pool, http, owner_id: int, lead: dict, text: str,
                        reply_markup: dict | None = None) -> dict:
    """Написать человеку от имени бота владельца, через которого он пришёл."""
    if not bot_can_write(lead):
        return {"ok": False, "error": "Этот бот не может написать человеку первым"}
    row = await pool.fetchrow(
        "SELECT token, username FROM managed_bots WHERE bot_id = $1 AND added_by = $2",
        int(lead["source_bot_id"]), int(owner_id))
    if not row:
        return {"ok": False, "error": "Бот не найден среди ваших"}
    from services import bot_api
    from services.token_vault import decrypt_token

    ok, _retry, cat = await bot_api.send_message_classified(
        http, decrypt_token(row["token"] or ""), int(lead["tg_user_id"]), text,
        reply_markup=reply_markup)
    if ok:
        return {"ok": True, "bot": row["username"] or ""}
    return {"ok": False, "error": SEND_ERRORS_RU.get(cat, "Telegram не принял сообщение")}


# ── Приглашение ────────────────────────────────────────────────────────────

async def invite_resources(pool, owner_id: int, *, exclude_bot_id: int = 0,
                           limit: int = 12) -> list[dict]:
    """Куда можно пригласить: публичные каналы/чаты и боты владельца.

    Только то, у чего есть публичная ссылка: приглашение — это ссылка в
    сообщении, и приватный канал без ссылки так не открыть.
    """
    out: list[dict] = []
    try:
        rows = await pool.fetch(
            "SELECT DISTINCT ON (lower(username)) id, title, username FROM managed_channels "
            "WHERE owner_id = $1 AND COALESCE(username, '') <> '' "
            "ORDER BY lower(username), id DESC LIMIT $2", int(owner_id), int(limit))
        for r in rows or ():
            out.append({"key": f"c{int(r['id'])}",
                        "title": (r["title"] or "@" + r["username"])[:40],
                        "url": f"https://t.me/{r['username'].lstrip('@')}"})
    except Exception:
        log.debug("lead_desk: каналы для приглашения", exc_info=True)
    try:
        rows = await pool.fetch(
            "SELECT bot_id, username, first_name FROM managed_bots "
            "WHERE added_by = $1 AND is_active AND COALESCE(username, '') <> '' "
            "AND bot_id <> $2 ORDER BY added_at DESC LIMIT $3",
            int(owner_id), int(exclude_bot_id or 0), int(limit))
        for r in rows or ():
            uname = r["username"].lstrip("@")
            out.append({"key": f"b{int(r['bot_id'])}",
                        "title": "🤖 " + (r["first_name"] or "@" + uname)[:36],
                        "url": f"https://t.me/{uname}",
                        # Bot API 10.5: владелец приглашает людей в личку бота
                        # (до 10 за раз), после чего бот пишет им первым.
                        "botinvite": botinvite_url(uname)})
    except Exception:
        log.debug("lead_desk: боты для приглашения", exc_info=True)
    return out[:limit]


async def resolve_resource(pool, owner_id: int, key: str) -> dict | None:
    """Ключ ресурса из кнопки → ресурс ВЛАДЕЛЬЦА (чужой ключ — None)."""
    key = str(key or "")
    try:
        num = int(key[1:])
    except ValueError:
        return None
    if key.startswith("c"):
        r = await pool.fetchrow(
            "SELECT title, username FROM managed_channels WHERE id = $1 AND owner_id = $2 "
            "AND COALESCE(username, '') <> ''", num, int(owner_id))
        if r:
            return {"title": r["title"] or "@" + r["username"],
                    "url": f"https://t.me/{r['username'].lstrip('@')}"}
    elif key.startswith("b"):
        r = await pool.fetchrow(
            "SELECT username, first_name FROM managed_bots WHERE bot_id = $1 "
            "AND added_by = $2 AND COALESCE(username, '') <> ''", num, int(owner_id))
        if r:
            return {"title": r["first_name"] or "@" + r["username"],
                    "url": f"https://t.me/{r['username'].lstrip('@')}"}
    return None


def botinvite_url(bot_username: str) -> str:
    """Ссылка приглашения в бота (Bot API 10.5): t.me/botinvite/<бот>.

    Открывает в Telegram выбор людей; работает у владельца бота.
    """
    return f"https://t.me/botinvite/{(bot_username or '').strip().lstrip('@')}"


def invite_text(resource: dict) -> str:
    return (f"Здравствуйте! Приглашаем вас в «{resource['title']}» — "
            f"{resource['url']}")


# ── Аналитика ──────────────────────────────────────────────────────────────

async def stats(pool, owner_id: int, days: int = 7) -> dict:
    """Сводка по лидам и действиям за период — аналитика менеджера."""
    leads = await pool.fetchrow(
        "SELECT count(*) AS total, "
        " count(*) FILTER (WHERE source_kind = 'start') AS starts, "
        " count(*) FILTER (WHERE source_kind = 'join') AS joins, "
        " count(*) FILTER (WHERE source_kind = 'join_request') AS requests, "
        " count(*) FILTER (WHERE contact_id IS NOT NULL) AS in_crm "
        "FROM user_leads WHERE owner_id = $1 "
        "AND first_seen_at > now() - make_interval(days => $2)",
        int(owner_id), int(days))
    acts = await pool.fetch(
        "SELECT action, via, count(*) FILTER (WHERE ok) AS ok, "
        " count(*) FILTER (WHERE NOT ok) AS failed "
        "FROM lead_actions WHERE owner_id = $1 "
        "AND created_at > now() - make_interval(days => $2) "
        "GROUP BY action, via ORDER BY action, via",
        int(owner_id), int(days))
    return {"leads": dict(leads) if leads else {}, "actions": [dict(r) for r in acts or ()]}


def stats_text(data: dict, days: int = 7) -> str:
    lead = data.get("leads") or {}
    lines = [f"📊 <b>Новые пользователи за {int(days)} дн.</b>",
             f"Всего: {int(lead.get('total') or 0)} "
             f"(запустили бота: {int(lead.get('starts') or 0)}, "
             f"вступили: {int(lead.get('joins') or 0)}, "
             f"заявок: {int(lead.get('requests') or 0)})",
             f"В CRM: {int(lead.get('in_crm') or 0)}"]
    acts = data.get("actions") or []
    if acts:
        lines.append("")
        lines.append("<b>Действия</b>")
        for a in acts:
            label = ACTION_LABELS.get(a.get("action"), a.get("action"))
            via = VIA_LABELS.get(a.get("via") or "", "")
            fail = f", не удалось: {int(a['failed'])}" if a.get("failed") else ""
            lines.append(f"{label} {via}".strip() + f": {int(a.get('ok') or 0)}{fail}")
    else:
        lines.append("Действий из уведомлений ещё не было.")
    return "\n".join(lines)
