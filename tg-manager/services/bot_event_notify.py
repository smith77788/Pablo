"""Уведомления владельцу о событиях его ботов: /start и заявки на вступление.

ПОЧЕМУ ОТДЕЛЬНЫЙ МОДУЛЬ. Владелец жаловался: «не всегда приходят уведомления,
когда кто-то запустил подключённого бота или подал заявку в канал». Причин
нашлось несколько, и все они жили в одном месте `auto_responder`:

1. Троттлинг «не чаще раза в минуту на бота» копил подписчиков, пришедших
   внутри окна, но отдавал накопленное ТОЛЬКО со следующим подписчиком после
   окна. Двое запустили бота за минуту, дальше тишина — про второго владелец
   не узнавал никогда (или узнавал через сутки, вместе с чужим).
2. Поверх этого троттлинга `notify_if_enabled` держал СВОЙ минутный кулдаун на
   тот же ключ (`{bot_id}:new`). Два окна по 60 с, отсчитанные от чуть разных
   моментов: уведомление, разрешённое первым, второе молча глотало (возвращая
   «доставлено»), и счётчик накопленных пропадал вместе с ним.
3. Уведомлялся только ПЕРВЫЙ в истории контакт человека с ботом. Тот, кто
   писал боту когда-то раньше и сегодня снова нажал /start, не порождал ничего.
4. Заявок на вступление продукт не слушал вовсе: `chat_join_request` не было
   ни в `allowed_updates` главного бота, ни у подключённых ботов, и
   обработчика не было ни одного.

Здесь — накопитель, который НИЧЕГО не теряет: первое событие после паузы
уходит сразу, следующие внутри окна копятся и уходят одним сообщением РОВНО по
окончании окна (таймер), а не «когда придёт кто-то ещё». Защита от накрутки
(не больше одного сообщения в минуту на источник) при этом сохраняется.

Куда уходит: в каналы-приёмники — карточка с меню действий или, если у
маршрута выключены подробности, обезличенная сводка (schema_v428); и в личку,
если её не выключили.
"""
from __future__ import annotations

import asyncio
import html
import itertools
import logging
import time
from typing import Any, Awaitable, Callable
from uuid import UUID

from services import bot_notify_routes as _routes
from services import lead_desk as _leads

log = logging.getLogger(__name__)

# Не чаще одного уведомления в окно на источник (бот или чат) — анти-накрутка:
# поток фейков не должен класть главного бота в FloodWait.
WINDOW_S = 60.0
# Сколько имён перечислять в сводке, дальше — «и ещё N».
NAMES_MAX = 5
# С какого числа новых подписчиков за окно предупреждать о возможной накрутке.
FLOOD_HINT_AT = 10
# Повторный /start от знакомого человека считаем «вернулся», если он молчал
# хотя бы столько. Иначе каждый /start активного пользователя был бы событием.
RETURN_AFTER_S = 24 * 3600

# Уникальный хвост ключа анти-повтора для notify_if_enabled: окно держим МЫ,
# второй кулдаун на том же ключе съедал уведомления (причина 2 выше).
_seq = itertools.count(1)

Sender = Callable[[str, Any], Awaitable[Any]]


class _Bucket:
    __slots__ = ("last", "events", "task")

    def __init__(self) -> None:
        self.last = float("-inf")  # первое событие источника — сразу
        self.events: list[dict] = []
        self.task: asyncio.Task | None = None


_buckets: dict[str, _Bucket] = {}
# Сильные ссылки на таймеры сводок до их завершения.
_timers: set[asyncio.Task] = set()


def take(key: str, event: dict, now: float | None = None) -> list[dict] | None:
    """Положить событие. Вернуть пачку, если её надо отправить СЕЙЧАС.

    None — событие придержано: оно уйдёт сводкой по таймеру (`due_in`).
    ЧИСТАЯ по эффекту (только память процесса).
    """
    now = time.monotonic() if now is None else now
    b = _buckets.setdefault(key, _Bucket())
    b.events.append(event)
    if now - b.last >= WINDOW_S and not (b.task and not b.task.done()):
        batch, b.events = b.events, []
        b.last = now
        return batch
    return None


def due_in(key: str, now: float | None = None) -> float:
    """Через сколько секунд кончится окно источника (0 — уже)."""
    now = time.monotonic() if now is None else now
    b = _buckets.get(key)
    if b is None or b.last == float("-inf"):
        return 0.0
    return max(0.0, b.last + WINDOW_S - now)


def flush(key: str, now: float | None = None) -> list[dict]:
    """Забрать накопленное (для таймера). Отметить момент отправки."""
    now = time.monotonic() if now is None else now
    b = _buckets.get(key)
    if b is None or not b.events:
        return []
    batch, b.events = b.events, []
    b.last = now
    return batch


def pending(key: str) -> int:
    b = _buckets.get(key)
    return len(b.events) if b else 0


def submit(key: str, event: dict, send: Callable[[list[dict]], Awaitable[Any]]) -> None:
    """Принять событие и гарантировать его доставку: сразу или сводкой.

    `send(batch)` зовётся либо немедленно (фоновой задачей), либо таймером по
    окончании окна. Таймер на источник один: повторные события его не плодят.
    """
    batch = take(key, event)
    if batch is not None:
        _spawn(send(batch), f"notify:{key}")
        return
    b = _buckets[key]
    if b.task is not None and not b.task.done():
        return

    async def _later() -> None:
        try:
            await asyncio.sleep(due_in(key))
            rest = flush(key)
            if rest:
                await send(rest)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("bot_event_notify: сводка не отправлена key=%s", key)

    b.task = _spawn(_later(), f"notify-later:{key}")


def _spawn(coro, name: str) -> asyncio.Task | None:
    try:
        task = asyncio.create_task(coro, name=name)
    except RuntimeError:
        coro.close()
        return None
    _timers.add(task)
    task.add_done_callback(_timers.discard)
    return task


def dedup_key(prefix: str) -> str:
    """Ключ для notify_if_enabled, у которого НЕТ общего слота с соседями."""
    return f"{prefix}:{next(_seq)}"


# ── Тексты ─────────────────────────────────────────────────────────────────

def _who(user: dict | None, fallback_id: Any = None) -> str:
    """«@ник» или имя, экранированное под HTML. Имя — данные из Telegram."""
    user = user or {}
    uname = (user.get("username") or "").strip()
    if uname:
        return "@" + html.escape(uname)
    name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x).strip()
    if name:
        return html.escape(name[:64])
    uid = user.get("id") or fallback_id
    return f"id{uid}" if uid else "без имени"


def _native_human_id(user: dict | None) -> int | None:
    if not isinstance(user, dict) or user.get("is_bot") is not False:
        return None
    uid = user.get("id")
    return uid if type(uid) is int and 0 < uid < 2**63 else None


def start_event(user: dict | None, chat_id: int, *, new: bool,
                invited: bool = False) -> dict:
    """Событие /start. `ident` — идентификация для карточки и кнопок.

    В личке бота chat_id совпадает с id человека, поэтому он служит запасным
    id, если в апдейте нет `from` (так бывает у пересланных служебных).
    """
    ident = _leads.ident_from_user(user) or _leads.ident_from_user({"id": chat_id})
    kind = "invited" if invited else ("new" if new else "back")
    peer = _native_human_id(user)
    return {"kind": kind, "who": _who(user, chat_id), "ident": ident,
            "crm_native_peer": peer if type(chat_id) is int and peer == chat_id else None}


def _card(e: dict) -> str:
    """Блок «кто это» для уведомления об ОДНОМ человеке (пустой без id)."""
    block = _leads.identity_block(e.get("ident"), e.get("phone"), e.get("phone_state"))
    return ("\n" + block) if block else ""


def _names(batch: list[dict]) -> str:
    return ", ".join(_leads.short_ident(e.get("ident"), e["who"]) for e in batch[:NAMES_MAX])


def start_note(bot_name: str, batch: list[dict]) -> str:
    """Текст уведомления о запусках бота. ЧИСТАЯ."""
    bot = "@" + html.escape(bot_name.lstrip("@")) if bot_name else "вашего бота"
    if len(batch) == 1:
        e = batch[0]
        if e.get("kind") == "back":
            return f"🔁 <b>Снова запустил бота</b> {e['who']} → {bot}" + _card(e)
        if e.get("kind") == "invited":
            return (f"🤝 <b>Приглашён в бота</b> {e['who']} → {bot}\n"
                    f"<i>Бот теперь может писать ему первым.</i>" + _card(e))
        return f"👤 <b>Новый пользователь</b> {e['who']} запустил {bot}" + _card(e)
    new = sum(1 for e in batch if e.get("kind") in ("new", "invited"))
    back = len(batch) - new
    parts = []
    if new:
        parts.append(f"{new} {_plural(new, 'новый', 'новых', 'новых')}")
    if back:
        parts.append(f"{back} {_plural(back, 'вернулся', 'вернулись', 'вернулись')}")
    names = _names(batch)
    more = f" и ещё {len(batch) - NAMES_MAX}" if len(batch) > NAMES_MAX else ""
    text = (f"👤 <b>{bot} запустили {len(batch)} "
            f"{_plural(len(batch), 'раз', 'раза', 'раз')}</b> за минуту "
            f"({', '.join(parts)}).\n{names}{more}")
    if new >= FLOOD_HINT_AT:
        text += ("\n⚠️ Если вы не запускали продвижение — возможно, идёт "
                 "накрутка ботами.")
    return text


def join_event(cjr: dict) -> dict:
    """Событие заявки из апдейта Bot API `chat_join_request`."""
    user = cjr.get("from") or {}
    link = (cjr.get("invite_link") or {})
    return {
        "user_id": int(user.get("id") or 0),
        "who": _who(user),
        "ident": _leads.ident_from_user(user),
        "crm_native_peer": _native_human_id(user),
        "bio": html.escape((cjr.get("bio") or "").strip()[:120]),
        "link": html.escape((link.get("name") or "").strip()[:40]),
    }


def member_join_event(update: dict) -> dict | None:
    """A real non-member→member transition; invitations/promotions are not joins."""
    def member(value):
        if not isinstance(value, dict):
            return False
        status = value.get("status")
        return status in {"member", "administrator", "creator"} or (
            status == "restricted" and value.get("is_member") is True)

    if not isinstance(update, dict):
        return None
    before, after = update.get("old_chat_member"), update.get("new_chat_member")
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None
    if before.get("status") not in {"member", "administrator", "creator", "restricted", "left", "kicked"}:
        return None
    if member(before) or not member(after):
        return None
    user = after.get("user") or {}
    try:
        user_id = int(user.get("id") or 0)
        chat_id = int((update.get("chat") or {}).get("id") or 0)
        date = int(update.get("date") or 0)
    except (TypeError, ValueError):
        return None
    if user_id <= 0 or not chat_id or date <= 0 or user.get("is_bot"):
        return None
    return {"user_id": user_id, "who": _who(user), "date": date,
            "ident": _leads.ident_from_user(user), "crm_native_peer": _native_human_id(user)}


def member_join_note(chat: dict, events: list[dict], via_bot: str = "") -> str:
    names = _names(events)
    more = f" и ещё {len(events) - NAMES_MAX}" if len(events) > NAMES_MAX else ""
    if len(events) == 1:
        text = (f"👤 <b>Новый участник</b> {events[0]['who']} вступил в "
                f"{chat_label(chat)}" + _card(events[0]))
    else:
        text = (f"👥 <b>Новых участников: {len(events)}</b> в {chat_label(chat)}"
                f"\n{names}{more}")
    if via_bot:
        text += f"\n<i>через бота @{html.escape(via_bot.lstrip('@'))}</i>"
    return text


def chat_label(chat: dict | None) -> str:
    chat = chat or {}
    title = (chat.get("title") or "").strip()
    if title:
        return "«" + html.escape(title[:64]) + "»"
    if chat.get("username"):
        return "@" + html.escape(chat["username"])
    return "чат " + str(chat.get("id") or "")


def join_note(chat: dict | None, batch: list[dict], via_bot: str = "") -> str:
    """Текст уведомления о заявках на вступление. ЧИСТАЯ."""
    where = chat_label(chat)
    tail = f"\n<i>через бота @{html.escape(via_bot.lstrip('@'))}</i>" if via_bot else ""
    if len(batch) == 1:
        e = batch[0]
        text = f"📨 <b>Заявка на вступление</b> в {where}\nОт: {e['who']}" + _card(e)
        if e.get("bio"):
            text += f"\nО себе: {e['bio']}"
        if e.get("link"):
            text += f"\nПо ссылке: {e['link']}"
        return text + tail
    names = _names(batch)
    more = f" и ещё {len(batch) - NAMES_MAX}" if len(batch) > NAMES_MAX else ""
    return (f"📨 <b>{len(batch)} {_plural(len(batch), 'заявка', 'заявки', 'заявок')}"
            f" на вступление</b> в {where} за минуту\n{names}{more}\n"
            f"Одобрить можно в Telegram: «Управление» → «Заявки на вступление».{tail}")


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n)) % 100
    if 11 <= n <= 14:
        return many
    n %= 10
    if n == 1:
        return one
    if 2 <= n <= 4:
        return few
    return many


# ── Владелец чата главного бота ────────────────────────────────────────────

def channel_id_variants(chat_id: int) -> list[int]:
    """id чата в обоих видах: Bot API (-100…) и MTProto (голый положительный).

    `managed_channels.channel_id` пишут аккаунты (Telethon) — там голый id,
    а апдейт бота приносит -100…. Ищем по обоим.
    """
    out = [int(chat_id)]
    raw = str(abs(int(chat_id)))
    if int(chat_id) < 0 and raw.startswith("100") and len(raw) > 10:
        out.append(int(raw[3:]))
    elif int(chat_id) > 0:
        out.append(int("-100" + raw))
    return out


async def owners_of_chat(pool, chat_id: int) -> list[int]:
    """Кому из владельцев сообщать о событии в чате, где админ ГЛАВНЫЙ бот.

    Сначала «Модератор чатов» (`guard_chats.owner_id` — кто добавил бота), затем
    каталог каналов (`managed_channels` — чьи аккаунты ведут этот канал).
    """
    ids = channel_id_variants(chat_id)
    owners: list[int] = []
    try:
        row = await pool.fetchrow(
            "SELECT owner_id FROM guard_chats WHERE chat_id = ANY($1::bigint[])", ids)
        if row and int(row["owner_id"] or 0) > 0:
            owners.append(int(row["owner_id"]))
    except Exception:
        log.debug("owners_of_chat: guard_chats", exc_info=True)
    try:
        rows = await pool.fetch(
            "SELECT DISTINCT owner_id FROM managed_channels "
            "WHERE channel_id = ANY($1::bigint[])", ids)
        for r in rows or ():
            o = int(r["owner_id"] or 0)
            if o > 0 and o not in owners:
                owners.append(o)
    except Exception:
        log.debug("owners_of_chat: managed_channels", exc_info=True)
    return owners


# ── Кнопки «Одобрить / Отклонить» ──────────────────────────────────────────

def join_buttons(bot_id: int, chat_id: int, user_id: int):
    """Клавиатура под уведомлением об ОДНОЙ заявке (bot_id=0 — главный бот)."""
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    from bot.callbacks import JoinReqCb

    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Одобрить", callback_data=JoinReqCb(
        action="a", bot_id=int(bot_id), chat_id=int(chat_id), user_id=int(user_id)))
    kb.button(text="✖️ Отклонить", callback_data=JoinReqCb(
        action="d", bot_id=int(bot_id), chat_id=int(chat_id), user_id=int(user_id)))
    kb.adjust(2)
    return kb.as_markup()


def lead_buttons(lead_id: int, *, bot_write: bool, join: tuple | None = None,
                 username: str = "", in_chat: bool = False):
    """Меню быстрых действий под уведомлением об ОДНОМ человеке.

    `join` = (bot_id, chat_id, user_id) — заявка: сверху «Одобрить/Отклонить».
    `in_chat` — человек вступил в чат: можно исключить. Кнопки несут только id
    лида; владелец проверяется в обработчике запросом.
    """
    from aiogram.types import InlineKeyboardButton
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    from bot.callbacks import JoinReqCb, LeadCb

    lid = int(lead_id)

    def b(text: str, action: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text, callback_data=LeadCb(
            action=action, lead=lid).pack())

    kb = InlineKeyboardBuilder()
    if join:
        b_id, c_id, u_id = (int(x) for x in join)
        kb.row(InlineKeyboardButton(text="✅ Одобрить", callback_data=JoinReqCb(
                   action="a", bot_id=b_id, chat_id=c_id, user_id=u_id).pack()),
               InlineKeyboardButton(text="✖️ Отклонить", callback_data=JoinReqCb(
                   action="d", bot_id=b_id, chat_id=c_id, user_id=u_id).pack()))
    kb.row(b("📇 В CRM", "crm"), b("🎯 Стадия", "stg"))
    if bot_write:
        kb.row(b("🤖 Написать от бота", "wb"), b("👩‍💼 От менеджера", "wm"))
    else:
        kb.row(b("👩‍💼 Написать от менеджера", "wm"))
    kb.row(b("🔗 В канал / чат", "inv"), b("🤝 В другого бота", "ib"))
    kb.row(b("📝 Заметка", "note"), b("⏰ Напомнить", "rem"))
    kb.row(b("⭐ Избранное", "fav"), b("🚫 Не писать", "opt"))
    if in_chat:
        kb.row(b("🚷 Исключить из чата", "kick"))
    uname = (username or "").strip().lstrip("@")
    if uname:
        kb.row(InlineKeyboardButton(text="👤 Профиль", url=f"https://t.me/{uname}"),
               b("📋 Карточка", "card"))
    else:
        kb.row(b("📋 Карточка и история", "card"))
    kb.row(b("📊 Аналитика новых", "stats"))
    return kb.as_markup()


def menu_for(lead: dict):
    """То же меню, собранное по строке лида (возврат из подменю)."""
    kind = lead.get("source_kind")
    join = None
    if kind == "join_request" and lead.get("source_chat_id"):
        join = (int(lead.get("source_bot_id") or 0), int(lead["source_chat_id"]),
                int(lead["tg_user_id"]))
    return lead_buttons(int(lead["id"]), bot_write=_leads.bot_can_write(lead), join=join,
                        username=lead.get("username") or "",
                        in_chat=(kind == "join" and bool(lead.get("source_chat_id"))))


async def _enrich(pool, owner_id: int, batch: list[dict], *, kind: str, bot_id: int,
                  chat_id: int = 0, title: str = "") -> int | None:
    """Завести лиды пачки; для ОДНОГО человека — найти телефон.

    Возвращает id лида, если в пачке один человек (под него — кнопки).
    Fail-soft: без базы уведомление уходит как раньше, просто без кнопок.
    """
    lead_id = None
    for e in batch:
        ident = e.get("ident")
        if not ident:
            continue
        lid = await _leads.record_lead(pool, owner_id, ident, kind=kind, bot_id=bot_id,
                                       chat_id=chat_id, title=title)
        if len(batch) == 1:
            lead_id = lid
            e["phone"] = await _leads.lookup_phone(pool, owner_id, ident["id"])
            if not e["phone"]:
                # Нет у нас — спросим сам Telegram: аккаунт флота видит номер
                # в профиле, если человек открыл его в приватности. Только для
                # одиночного события (сводка — это волна, на неё не ходим).
                e["phone"], e["phone_state"] = await _leads.live_phone(
                    pool, owner_id, lid, ident, chat_id=chat_id)
    return lead_id


def _safe_lead_buttons(lead_id: int | None, batch: list[dict] | None = None, **kw):
    if not lead_id:
        return None
    if batch and len(batch) == 1:
        kw.setdefault("username", (batch[0].get("ident") or {}).get("username") or "")
    try:
        return lead_buttons(lead_id, **kw)
    except Exception:
        log.debug("lead buttons", exc_info=True)
        return None


_CRM_LINK_TIMEOUT_SEC = 0.5
_EXACT_CRM_CONTACT = """
SELECT c.id
FROM user_leads l JOIN unified_contacts c
  ON c.id=l.contact_id AND c.owner_id=l.owner_id AND c.telegram_user_id=l.tg_user_id
WHERE l.owner_id=$1 AND l.id=$2 AND l.tg_user_id=$3 AND l.source_kind=$4
  AND l.source_bot_id=$5 AND l.source_chat_id=$6
  AND ($5=0 OR EXISTS (
       SELECT 1 FROM managed_bots b
       WHERE b.bot_id=$5 AND b.added_by=l.owner_id AND b.is_active IS TRUE
  ))
  AND (
    ($4='start' AND $5>0 AND $6=0)
    OR ($4 IN ('join','join_request') AND $6<0 AND (
       EXISTS (SELECT 1 FROM guard_chats g
               WHERE g.owner_id=l.owner_id AND g.chat_id=$6 AND g.is_active IS TRUE)
       OR EXISTS (
           SELECT 1 FROM managed_channels m JOIN tg_accounts a
             ON a.id=m.acc_id AND a.owner_id=m.owner_id AND a.is_active IS TRUE
           WHERE m.owner_id=l.owner_id AND m.tg_blocked_at IS NULL
             AND (m.is_admin IS TRUE OR m.is_creator IS TRUE)
             AND (m.channel_id=$6 OR (m.channel_id=$7
                      AND m.type IN ('channel','supergroup','megagroup')))
       )
    ))
)
"""


async def _private_crm_contact_link(
    pool, owner_id: int, lead_id: int | None, batch: list[dict],
    *, kind: str, bot_id: int, chat_id: int = 0, chat_type: str = "",
) -> dict | None:
    """Existing exact CRM contact only; never creates or matches a contact by name."""
    if type(lead_id) is not int or not 0 < lead_id < 2**63 or len(batch) != 1:
        return None
    peer = batch[0].get("crm_native_peer")
    if type(peer) is not int or not 0 < peer < 2**63:
        return None
    if kind != "start" and (chat_type not in {"group", "supergroup", "channel"} or chat_id >= 0):
        return None
    # A bare MTProto ID can match only the Telegram channel/supergroup namespace.
    bare_id = None
    if chat_type in {"supergroup", "channel"}:
        variants = channel_id_variants(chat_id)
        if len(variants) == 2:
            bare_id = variants[1]
    try:
        value = await asyncio.wait_for(
            pool.fetchval(
                _EXACT_CRM_CONTACT, owner_id, lead_id, peer, kind, bot_id, chat_id, bare_id,
            ),
            _CRM_LINK_TIMEOUT_SEC,
        )
        if value is not None:
            return {"fn": "openContactDetail", "arg": str(UUID(str(value)))}
    except Exception:
        log.debug("bot_event_notify: exact CRM contact unavailable")
    return None


def _private_crm_markup(markup, link: dict | None):
    """Append a private-only navigation button without mutating routed markup."""
    if link is None:
        return markup
    try:
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

        from bot.handlers.botmother_menu import _valid_mini_app_url
        from config import MINI_APP_URL

        url = _valid_mini_app_url(MINI_APP_URL.split("#", 1)[0])
        if url:
            rows = list(getattr(markup, "inline_keyboard", ()) or ())
            return InlineKeyboardMarkup(inline_keyboard=[*rows, [
                InlineKeyboardButton(
                    text="📇 Открыть карточку клиента",
                    web_app=WebAppInfo(url=f"{url}#obj:contacts.{link['arg']}"),
                ),
            ]])
    except Exception:
        log.debug("bot_event_notify: private CRM navigation unavailable")
    return markup


def join_error_ru(desc: str) -> str:
    """Отказ Telegram на одобрение/отклонение — по-русски."""
    d = (desc or "").upper()
    if "HIDE_REQUESTER_MISSING" in d or "REQUEST" in d and "NOT FOUND" in d:
        return "Заявки уже нет: её обработали или человек её отозвал."
    if "USER_ALREADY_PARTICIPANT" in d:
        return "Человек уже состоит в чате."
    if "NOT ENOUGH RIGHTS" in d or "CHAT_ADMIN_REQUIRED" in d or "RIGHT" in d:
        return "У бота нет права «Добавление участников» в этом чате."
    if "CHANNELS_TOO_MUCH" in d:
        return "Человек состоит в слишком большом числе каналов."
    return "Telegram не принял действие. Попробуйте в самом Telegram."


async def notify_join_request(pool, main_bot, owner_id: int, *, bot_id: int,
                              cjr: dict, via_bot: str = "") -> None:
    """Принять заявку на вступление и гарантированно сообщить владельцу.

    Источник окна — пара (владелец, чат): волна заявок после рекламы уходит
    одной сводкой в минуту, а одиночная заявка — сразу и с кнопками.
    """
    from database import db

    chat = cjr.get("chat") or {}
    chat_id = int(chat.get("id") or 0)
    if not owner_id or not chat_id or main_bot is None:
        return
    key = f"jr:{owner_id}:{chat_id}"

    async def _send(batch: list[dict]) -> None:
        lead_id = await _enrich(pool, owner_id, batch, kind="join_request", bot_id=bot_id,
                                chat_id=chat_id, title=chat.get("title") or "")
        markup = None
        if len(batch) == 1 and batch[0].get("user_id"):
            markup = _safe_lead_buttons(
                lead_id, batch, bot_write=bool(bot_id),
                join=(bot_id, chat_id, batch[0]["user_id"]))
            if markup is None:
                try:
                    markup = join_buttons(bot_id, chat_id, batch[0]["user_id"])
                except Exception:
                    log.debug("join buttons", exc_info=True)
        text = join_note(chat, batch, via_bot)
        # Канал с details получает ту же карточку с меню, канал без него —
        # обезличенную сводку (bot_notify_routes.deliver, schema_v428).
        if await _routes.deliver(pool, main_bot, owner_id, bot_id=bot_id,
                                 event="join_request", count=len(batch),
                                 card=text, reply_markup=markup):
            return
        link = await _private_crm_contact_link(
            pool, owner_id, lead_id, batch, kind="join_request", bot_id=bot_id,
            chat_id=chat_id, chat_type=chat.get("type") or "",
        )
        await db.notify_if_enabled(
            pool, main_bot, owner_id, "new_user", text,
            reply_markup=_private_crm_markup(markup, link), dedup_key=dedup_key(key), link=link)

    submit(key, join_event(cjr), _send)


async def notify_start(pool, main_bot, owner_id: int, *, bot_id: int,
                       bot_name: str, event: dict) -> None:
    """Сообщить владельцу о запуске его бота: сразу или сводкой за минуту."""
    from database import db

    if not owner_id or main_bot is None:
        return
    key = f"start:{bot_id}"

    async def _send(batch: list[dict]) -> None:
        lead_id = await _enrich(pool, owner_id, batch, kind="start", bot_id=bot_id,
                                title="@" + str(bot_name).lstrip("@") if bot_name else "")
        new = sum(1 for event in batch if event.get("kind") in ("new", "invited"))
        markup = _safe_lead_buttons(lead_id, batch, bot_write=bool(bot_id))
        text = start_note(bot_name, batch)
        if await _routes.deliver(pool, main_bot, owner_id, bot_id=bot_id, event="start",
                                 count=len(batch), new=new, card=text, reply_markup=markup):
            return
        link = await _private_crm_contact_link(
            pool, owner_id, lead_id, batch, kind="start", bot_id=bot_id,
        )
        await db.notify_if_enabled(
            pool, main_bot, owner_id, "new_user", text, reply_markup=_private_crm_markup(markup, link),
            dedup_key=dedup_key(key), link=link)

    submit(key, event, _send)


async def notify_member_join(pool, main_bot, owner_id: int, *, bot_id: int,
                             update: dict, via_bot: str = "") -> None:
    """Route actual joins separately from pending requests, retaining DM fallback."""
    from database import db

    event = member_join_event(update)
    if not event or not owner_id or main_bot is None:
        return
    chat = update.get("chat") or {}
    key = f"member_join:{int(owner_id)}:{int(bot_id)}:{int(chat['id'])}"

    async def _send(batch: list[dict]) -> None:
        unique = []
        claimed = []
        for item in batch:
            fingerprint = f"{key}:{item['user_id']}:{item['date']}"
            if await db.notify_dedup_ok(pool, owner_id, fingerprint, 86400):
                unique.append(item)
                claimed.append(fingerprint)
        if not unique:
            return
        try:
            lead_id = await _enrich(pool, owner_id, unique, kind="join", bot_id=bot_id,
                                    chat_id=int(chat.get("id") or 0),
                                    title=chat.get("title") or "")
            markup = _safe_lead_buttons(lead_id, unique, bot_write=False,
                                        in_chat=bool(chat.get("id")))
            text = member_join_note(chat, unique, via_bot)
            if await _routes.deliver(pool, main_bot, owner_id, bot_id=bot_id, event="join",
                                     count=len(unique), card=text, reply_markup=markup):
                return
            link = await _private_crm_contact_link(
                pool, owner_id, lead_id, unique, kind="join", bot_id=bot_id,
                chat_id=int(chat["id"]), chat_type=chat.get("type") or "",
            )
            await db.notify_if_enabled(
                pool, main_bot, owner_id, "new_user", text,
                reply_markup=_private_crm_markup(markup, link), dedup_key=dedup_key(key), link=link)
        except Exception:
            for fingerprint in claimed:
                await db.notify_dedup_forget(pool, owner_id, fingerprint)
            raise

    submit(key, event, _send)
