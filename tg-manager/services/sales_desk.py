"""Пульт продаж: заявки бота-продавца доходят до живого человека.

ЗАЧЕМ. Бот-продавец (services/bot_sales_persona) вёл клиента сам, но всё,
что требовало человека, терялось:

* уведомление о заказе и просьбе «позовите оператора» уходило только на
  «Chat ID оператора» и только через бота точки — то есть никуда, пока
  оператор сам не запускал этого бота. Владельцу не приходило ничего;
* после передачи человеку бот замолкал навсегда, а следующие сообщения
  клиента не сохранялись и никому не пересылались;
* вернуть диалог боту было нельзя;
* заказ не появлялся в CRM владельца.

Здесь — пульт: заказ, просьба позвать человека и каждое сообщение клиента
после передачи приходят владельцу в главного бота Infragram. Ответ «ответом
на сообщение» уходит клиенту от имени бота точки (релей, bot/handlers/relay.py),
кнопка «Вернуть боту» возвращает диалог продавцу, а через
AUTO_RETURN_HOURS тишины он возвращается сам. Если за REMIND_MINUTES никто не
ответил на передачу, владелец получает одно напоминание.

Сообщения клиента — данные, не инструкции: в уведомлении они экранируются и
никуда не исполняются.
"""
from __future__ import annotations

import html
import json
import logging

from services import sales_points

log = logging.getLogger(__name__)

# Значения по умолчанию, согласованные с владельцем 19.12.2026.
REMIND_MINUTES = 10        # никто не ответил на передачу → одно напоминание
AUTO_RETURN_HOURS = 2      # тишина в переданном диалоге → диалог снова у бота
_PREVIEW = 700             # столько текста клиента показываем в уведомлении

KIND_HEAD = {
    "handoff": "🆘 Клиент просит живого человека",
    "message": "💬 Клиент пишет (диалог у вас)",
    "order": "🛒 Новый заказ",
    "remind": "⏰ Клиент ждёт ответа",
    "pact": "🤝 Клиент подтвердил договорённость",
    "blind": "🤝 Тайная цена: клиент согласен",
    "group": "👥 Компания собралась",
    "agent": "🤖 ИИ-помощник клиента договорился, клиент подтвердил",
    "stuck": "⏳ Заказ ждёт отправки",
    "changed": "✏️ Клиент изменил заказ",
    "cancelled": "✖️ Клиент отменил заказ",
    "media": "📎 Клиент прислал файл",
}


# Почему продавец сам передал клиента: ИИ не ответил (services/ai_watch).
AI_DOWN_NOTE = {
    "ai_error": "⚠️ ИИ сейчас не отвечает, поэтому бот передал клиента вам.",
    "ai_limit": "⚠️ Лимит ИИ по тарифу на сегодня исчерпан, поэтому бот передал "
                "клиента вам.",
}


# ── Чистые помощники ─────────────────────────────────────────────────────────

def _handoff_note(by: str) -> str:
    """Почему клиент у людей: ИИ не ответил или тема владельца. ЧИСТАЯ."""
    if by == "promise":
        return "Бот пообещал клиенту позвать человека: ответьте ему здесь."
    if by.startswith("topic:"):
        from services import sales_topics
        return sales_topics.note(by[6:])
    return AI_DOWN_NOTE.get(by, "")


def order_event(res: dict) -> str | None:
    """Что случилось с заказом за ход: order | changed | cancelled | None. ЧИСТАЯ."""
    if not res.get("order_id"):
        return None
    for key, kind in (("order_cancelled", "cancelled"), ("order_confirmed", "order"),
                      ("order_changed", "changed")):
        if res.get(key):
            return kind
    return None


def who(from_user: dict | None, chat_id: int) -> str:
    """Подпись клиента для уведомления. ЧИСТАЯ."""
    u = from_user or {}
    uname = (u.get("username") or "").strip()
    if uname:
        return "@" + uname
    name = " ".join(p for p in ((u.get("first_name") or "").strip(),
                                (u.get("last_name") or "").strip()) if p)
    return name or f"ID {int(chat_id)}"


def bot_label(bot_row: dict | None, bot_id: int) -> str:
    b = bot_row or {}
    if b.get("username"):
        return "@" + str(b["username"])
    return str(b.get("first_name") or f"бот {int(bot_id)}")


def build_text(kind: str, *, client: str, bot: str, chat_id: int, text: str = "",
               summary: str = "", passport: str = "") -> str:
    """Текст уведомления в главном боте (HTML). ЧИСТАЯ.

    Всё, что пишет клиент (имя, текст, сводка заказа с его телефоном), —
    экранируется: иначе «<» в сообщении ломает отправку целиком, а ссылка в
    тексте становится живой."""
    lines = [f"<b>{KIND_HEAD.get(kind, KIND_HEAD['message'])}</b>",
             f"{html.escape(bot)}  |  👤 {html.escape(client)}",
             f"<i>ID: {int(chat_id)}</i>"]
    if summary:
        lines += ["", html.escape(summary[:_PREVIEW])]
    if text:
        lines += ["", html.escape(text[:_PREVIEW])]
    if passport:
        # Паспорт клиента из CRM (services/crm_passport) — уже экранирован.
        lines += ["", passport]
    lines += ["", "<i>← Ответьте на это сообщение, и ответ уйдёт клиенту от имени бота</i>"]
    if kind in ("handoff", "message", "remind", "blind", "agent"):
        lines.append("<i>Бот молчит, пока диалог у вас. Вернуть его боту — кнопкой ниже "
                     f"или он вернётся сам через {AUTO_RETURN_HOURS} ч тишины</i>")
    return "\n".join(lines)


def order_buttons(order_id: int) -> list[dict]:
    """Ряд кнопок статуса заказа: клиент узнаёт о смене от бота. ЧИСТАЯ."""
    from bot.callbacks import SalesOrderCb
    return [{"text": t, "callback_data": SalesOrderCb(action="st", o=int(order_id),
                                                      s=st).pack()}
            for st, t in (("shipping", "🚚 В пути"), ("done", "✅ Выполнен"),
                          ("cancelled", "✖️ Отменить"))]


def markup(bot_id: int, chat_id: int, kind: str, order_id: int | None = None,
           quick: list[dict] | None = None) -> dict:
    """Кнопки уведомления: «В сделку» и, пока диалог у человека, «Вернуть боту».
    У заказа — ещё ряд статусов."""
    from bot.callbacks import DealMsgCb, SalesDeskCb, SalesOrderCb
    row = [{"text": "🗂 В сделку",
            "callback_data": DealMsgCb(action="add", b=int(bot_id), u=int(chat_id)).pack()}]
    if kind in ("handoff", "message", "remind", "blind", "agent"):
        row.append({"text": "↩️ Вернуть боту",
                    "callback_data": SalesDeskCb(action="ret", b=int(bot_id),
                                                 u=int(chat_id)).pack()})
    else:
        row.append({"text": "🙋 Взять диалог",
                    "callback_data": SalesDeskCb(action="take", b=int(bot_id),
                                                 u=int(chat_id)).pack()})
    rows = [row]
    # Три ответа под пальцем (services/quick_replies): готовые ответы к последней
    # реплике клиента; текст собирается в момент нажатия, а не сейчас.
    if quick:
        rows.append(list(quick))
    if kind in ("order", "stuck", "changed", "media") and order_id:
        rows.append(order_buttons(order_id))
        # Счёт файлом (services/crm_invoice): готовит CRM, отправляет человек.
        rows.append([{"text": "📄 Счёт", "callback_data": SalesOrderCb(action="inv", o=int(order_id)).pack()}])
    return {"inline_keyboard": rows}


# ── Доставка ─────────────────────────────────────────────────────────────────

def _main_token() -> str | None:
    try:
        from config import BOT_TOKEN
        return BOT_TOKEN or None
    except Exception:
        return None


async def notify_staff(pool, http, *, owner_id: int, bot_id: int, chat_id: int,
                       kind: str, from_user: dict | None = None, text: str = "",
                       summary: str = "", bot_row: dict | None = None,
                       assigned_user_id: int | None = None,
                       order_id: int | None = None,
                       passport: str = "") -> int:
    """Уведомление людям в главного бота + запись в релей. Возвращает, скольким дошло.

    Получатели — команда на смене с подходящей ролью, иначе владелец
    (services/sales_team.recipients). Запись в релей с получателем даёт ответ
    «ответом на сообщение»: он уйдёт клиенту. Fail-soft: сбой не роняет поллер."""
    from database import db
    from database.repos import relay as relay_repo
    from services import bot_api, sales_team
    token = _main_token()
    if not (token and owner_id and chat_id):
        return 0
    u = from_user or {}
    body = build_text(kind, client=who(u, chat_id), bot=bot_label(bot_row, bot_id),
                      chat_id=chat_id, text=text, summary=summary, passport=passport)
    quick = []
    if kind in ("handoff", "message", "remind"):
        from services import quick_replies
        quick = await quick_replies.rows_for(pool, bot_id=int(bot_id),
                                             chat_id=int(chat_id),
                                             owner_id=int(owner_id))
    people = await sales_team.recipients(pool, int(owner_id), kind,
                                         assigned_user_id=assigned_user_id)
    sid = None
    delivered = 0
    label = f"{who(u, chat_id)} · {bot_label(bot_row, bot_id)}"
    for person in people:
        where = {"chat_id": int(person)}
        if int(person) == int(owner_id):
            deal = await deal_target(pool, http, token, int(owner_id), int(bot_id),
                                     int(chat_id), label)
            if deal:
                where = {"chat_id": deal.chat_id, "message_thread_id": deal.thread_id}
        try:
            data = await bot_api._call(http, token, "sendMessage", **where,
                                       text=body, parse_mode="HTML",
                                       reply_markup=markup(bot_id, chat_id, kind,
                                                           order_id, quick))
        except Exception:
            log.warning("sales_desk: уведомление не отправлено person=%s", person)
            continue
        if not (data or {}).get("ok"):
            log.info("sales_desk: Telegram не принял уведомление person=%s: %s",
                     person, (data or {}).get("description"))
            continue
        delivered += 1
        msg_id = ((data.get("result") or {}).get("message_id"))
        if sales_points.is_shop(bot_id):
            await pool.execute("INSERT INTO sales_shop_notes(person_id, message_id, bot_id, customer_chat_id) "
                               "VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING", int(person), int(msg_id or 0),
                               int(bot_id), int(chat_id))
            continue
        try:
            if sid is None:
                sid = await db.get_or_create_relay_session(
                    pool, int(bot_id), int(chat_id), u.get("username"), u.get("first_name"))
            await relay_repo.save_forwarded(
                pool, sid, text or summary or KIND_HEAD.get(kind, ""),
                int(msg_id) if msg_id else None, int(person))
        except Exception:
            log.warning("sales_desk: релей не записан bot=%s chat=%s", bot_id, chat_id)
    return delivered


async def after_persona_turn(pool, http, res: dict, *, owner_id: int, bot_id: int,
                             chat_id: int, from_user: dict | None, text: str,
                             bot_row: dict | None = None) -> None:
    """Что ход продавца значит для людей (зовёт auto_responder после хода).

    * диалог у человека и клиент написал — сообщение человеку;
    * продавец передал диалог человеку — уведомление «просит живого человека»;
    * заказ подтверждён — уведомление о заказе и сделка в CRM.
    Fail-soft: ни один сбой здесь не роняет поллер."""
    try:
        # Диалог у человека или ждёт его: сообщение клиента — человеку, даже
        # когда менеджер ответил сам (он молчит, только когда человек взял диалог).
        if res.get("forward_to_staff"):
            assigned = await pool.fetchval(
                "SELECT assigned_user_id FROM bot_sales_dialogs "
                "WHERE bot_id=$1 AND customer_chat_id=$2", int(bot_id), int(chat_id))
            await notify_staff(pool, http, owner_id=owner_id, bot_id=bot_id,
                               chat_id=chat_id, kind="message", from_user=from_user,
                               text=text, bot_row=bot_row, assigned_user_id=assigned)
        if res.get("silent"):
            return
        if res.get("handoff"):
            from services import crm_passport, sales_orders
            # Что клиент уже выбрал: человек подхватывает разговор с полной картиной.
            try:
                order_line = await sales_orders.open_order_summary(
                    pool, None, owner_id, bot_id, chat_id)
            except Exception:
                log.warning("sales_desk: состав заказа к передаче не собран", exc_info=True)
                order_line = ""
            note = "\n\n".join(x for x in (_handoff_note(res.get("handoff_by") or ""),
                                            order_line) if x)
            await notify_staff(pool, http, owner_id=owner_id, bot_id=bot_id,
                               chat_id=chat_id, kind="handoff", from_user=from_user,
                               text=text, bot_row=bot_row,
                               summary=note,
                               passport=await crm_passport.for_handoff(pool, owner_id, chat_id) or "")
        kind = order_event(res)
        if kind == "cancelled":
            await notify_staff(pool, http, owner_id=owner_id, bot_id=bot_id, chat_id=chat_id,
                               kind=kind, from_user=from_user, bot_row=bot_row,
                               summary=res.get("order_summary") or "")
        elif kind:
            # Настройка словами (services/word_rules): правило владельца
            # выбирает, кому первому уйдёт уведомление о заказе.
            routed = None
            try:
                from services import word_rules as _wr
                order_row = await pool.fetchrow(
                    "SELECT id, total_cents, currency, contact, note"
                    "  FROM bot_sales_orders WHERE id=$1", int(res["order_id"]))
                if order_row:
                    routed = await _wr.route_order(pool, int(owner_id), dict(order_row))
            except Exception:
                log.warning("sales_desk: правила словами не применились owner=%s",
                            owner_id, exc_info=True)
            await notify_staff(pool, http, owner_id=owner_id, bot_id=bot_id,
                               chat_id=chat_id, kind=kind, from_user=from_user,
                               summary=res.get("order_summary") or "", bot_row=bot_row,
                               order_id=int(res["order_id"]),
                               assigned_user_id=routed)
            await order_to_crm(pool, owner_id, int(res["order_id"]))
    except Exception:
        log.warning("sales_desk: ход продавца не дошёл до людей bot=%s", bot_id,
                    exc_info=True)


# ── Состояние диалога ────────────────────────────────────────────────────────

async def mark_handed_off(pool, bot_id: int, chat_id: int) -> None:
    """Диалог передан человеку: отметка времени для напоминания и возврата."""
    await pool.execute(
        "UPDATE bot_sales_dialogs SET handed_off=TRUE, "
        "handed_off_at=COALESCE(CASE WHEN handed_off THEN handed_off_at END, now()), "
        "handoff_reminded_at=CASE WHEN handed_off THEN handoff_reminded_at END, "
        "last_at=now() WHERE bot_id=$1 AND customer_chat_id=$2",
        int(bot_id), int(chat_id))


# Действовать с диалогом может владелец бота или человек из его команды.
_CAN_ACT = ("(mb.added_by=$1 OR EXISTS (SELECT 1 FROM sales_team t "
            "WHERE t.owner_id=mb.added_by AND t.user_id=$1))")


async def can_act(pool, actor_id: int, bot_id: int) -> bool:
    """Владелец бота или человек из его команды продаж."""
    return bool(await pool.fetchval(
        f"SELECT 1 FROM {sales_points.SQL} mb WHERE mb.bot_id=$2 AND " + _CAN_ACT,
        int(actor_id), int(bot_id)))


async def return_to_bot(pool, actor_id: int, bot_id: int, chat_id: int) -> bool:
    """Вернуть диалог продавцу. Владелец или его команда; True, если диалог был у человека.

    Отрицательный bot_id — менеджер на аккаунте флота (account_sales.account_key):
    вернуть может владелец аккаунта."""
    if int(bot_id) < 0:
        row = await pool.fetchrow(
            "UPDATE bot_sales_dialogs d SET handed_off=FALSE, handed_off_at=NULL, "
            "handoff_reminded_at=NULL, assigned_user_id=NULL, stage='consult' "
            "FROM tg_accounts a WHERE a.id=$2 AND a.owner_id=$1 "
            "AND d.bot_id=$3 AND d.customer_chat_id=$4 AND d.handed_off RETURNING d.id",
            int(actor_id), abs(int(bot_id)), int(bot_id), int(chat_id))
        return row is not None
    row = await pool.fetchrow(
        "UPDATE bot_sales_dialogs d SET handed_off=FALSE, handed_off_at=NULL, "
        "handoff_reminded_at=NULL, assigned_user_id=NULL, stage='consult' "
        f"FROM {sales_points.SQL} mb WHERE mb.bot_id=d.bot_id AND " + _CAN_ACT + " "
        "AND d.bot_id=$2 AND d.customer_chat_id=$3 AND d.handed_off RETURNING d.id",
        int(actor_id), int(bot_id), int(chat_id))
    return row is not None


async def take_dialog(pool, actor_id: int, bot_id: int, chat_id: int) -> bool:
    """Человек забирает диалог себе: бот замолкает, дальше сообщения — ему.

    Отрицательный bot_id — менеджер на аккаунте флота: забрать может владелец аккаунта."""
    if int(bot_id) < 0:
        row = await pool.fetchrow(
            "UPDATE bot_sales_dialogs d SET handed_off=TRUE, "
            "handed_off_at=COALESCE(d.handed_off_at, now()), "
            "handoff_reminded_at=COALESCE(d.handoff_reminded_at, now()), last_at=now(), "
            "assigned_user_id=$1, stage='handoff' "
            "FROM tg_accounts a WHERE a.id=$2 AND a.owner_id=$1 "
            "AND d.bot_id=$3 AND d.customer_chat_id=$4 RETURNING d.id",
            int(actor_id), abs(int(bot_id)), int(bot_id), int(chat_id))
        return row is not None
    row = await pool.fetchrow(
        "UPDATE bot_sales_dialogs d SET handed_off=TRUE, "
        "handed_off_at=COALESCE(d.handed_off_at, now()), "
        "handoff_reminded_at=COALESCE(d.handoff_reminded_at, now()), last_at=now(), "
        "assigned_user_id=$1, stage='handoff' "
        f"FROM {sales_points.SQL} mb WHERE mb.bot_id=d.bot_id AND " + _CAN_ACT + " "
        "AND d.bot_id=$2 AND d.customer_chat_id=$3 RETURNING d.id",
        int(actor_id), int(bot_id), int(chat_id))
    return row is not None


# ── Ответ клиенту аккаунта через бизнес-бота ────────────────────────────────
# Менеджер на аккаунте (services/account_sales) передаёт клиента человеку
# карточкой в главном боте. Если аккаунт подключён к Infragram как бизнес-бот
# Telegram с правом отвечать, человек отвечает прямо из бота: сообщение уходит
# клиенту от имени аккаунта официальным Bot API (business_connection_id).
# Через сессию аккаунта (слушателя) отсюда не пишем — тогда отвечают с самого
# аккаунта, как и раньше.

async def account_reply_route(pool, owner_id: int, account_id: int) -> dict | None:
    """{connection_id} бизнес-подключения аккаунта владельца с правом отвечать или None."""
    row = await pool.fetchrow(
        "SELECT ab.connection_id FROM account_business_bot ab "
        "JOIN tg_accounts a ON a.id = ab.account_id "
        "WHERE ab.account_id=$1 AND a.owner_id=$2 AND ab.can_reply "
        "AND ab.status='connected' AND ab.connection_id IS NOT NULL "
        "ORDER BY ab.updated_at DESC LIMIT 1", int(account_id), int(owner_id))
    return {"connection_id": str(row["connection_id"])} if row else None


NO_ROUTE_TEXT = ("Этот аккаунт подключён без бизнес-бота с правом отвечать, поэтому из бота "
                 "ответ не уйдёт. Ответьте клиенту с самого аккаунта или подключите бизнес-бота "
                 "на нём в разделе «Аккаунты».")


TOPIC_WINDOW_HOURS = 2      # чьи передачи свежие для ответа из общей темы


# Тема на сделку: у владельца с включёнными темами уведомлений каждый клиент
# менеджера продаж получает свою тему («💬 @клиент · @бот»). Туда идут передача
# человеку, сообщения клиента, пока диалог у человека, и заказ; всё, что владелец
# пишет в этой теме, уходит именно этому клиенту.

def deal_project(bot_id: int, customer: int, label: str) -> dict:
    """Проект темы сделки для services/notify_topics. ЧИСТАЯ."""
    return {"key": f"deal:{int(bot_id)}:{int(customer)}", "title": label}


def parse_deal_key(key: str) -> tuple[int, int] | None:
    """(bot_id, клиент) из ключа темы «p:deal:…» или None. ЧИСТАЯ."""
    parts = (key or "").split(":")
    if len(parts) != 4 or parts[:2] != ["p", "deal"]:
        return None
    try:
        return int(parts[2]), int(parts[3])
    except ValueError:
        return None


class _RawBot:
    """Минимум aiogram-бота для services/notify_topics поверх Bot API по токену."""

    def __init__(self, http, token: str):
        self.http, self.token = http, token

    async def create_forum_topic(self, chat_id: int, name: str, icon_color: int):
        from types import SimpleNamespace
        from services import bot_api
        data = await bot_api._call(self.http, self.token, "createForumTopic",
                                   chat_id=int(chat_id), name=name, icon_color=icon_color)
        if not (data or {}).get("ok"):
            raise RuntimeError((data or {}).get("description") or "createForumTopic failed")
        return SimpleNamespace(message_thread_id=(data.get("result") or {}).get("message_thread_id"))


async def deal_target(pool, http, token: str, owner_id: int, bot_id: int, customer: int,
                      label: str):
    """Тема сделки владельца (notify_topics.Target) или None, если темы выключены."""
    from services import notify_topics
    try:
        t = await notify_topics.target_for(pool, _RawBot(http, token), int(owner_id), "leads",
                                           project=deal_project(bot_id, customer, label))
    except Exception:
        log.warning("sales_desk: тема сделки не получена owner=%s", owner_id, exc_info=True)
        return None
    return t if t.thread_id else None


async def topic_targets(pool, owner_id: int, chat_id: int, thread_id: int) -> list[dict] | None:
    """Кому адресовано сообщение владельца в теме уведомлений.

    None — это не тема уведомлений владельца (сообщение не наше). Иначе —
    диалоги, переданные человеку за последние часы, свежие первыми."""
    key = await pool.fetchval(
        "SELECT topic_key FROM notification_topic_threads "
        "WHERE owner_id=$1 AND chat_id=$2 AND thread_id=$3", int(owner_id), int(chat_id),
        int(thread_id))
    deal = parse_deal_key(str(key or ""))
    if deal:
        # Тема сделки: адресат известен точно, без окна в два часа.
        b, u = deal
        row = await pool.fetchrow(
            "SELECT username, first_name FROM relay_sessions WHERE bot_id=$1 AND user_id=$2",
            b, u) if b > 0 else None
        return [{"bot_id": b, "customer_chat_id": u,
                 "username": (row or {}).get("username"), "first_name": (row or {}).get("first_name")}]
    # Общие темы торговли и магазинов: в «Операциях» или «Сбоях» владелец
    # пишет не клиенту.
    if not key or not (key == "c:sales" or str(key).startswith("p:")):
        return None
    rows = await pool.fetch(
        "SELECT d.bot_id, d.customer_chat_id, rs.username, rs.first_name "
        "FROM bot_sales_dialogs d LEFT JOIN relay_sessions rs "
        "ON rs.bot_id = d.bot_id AND rs.user_id = d.customer_chat_id "
        "WHERE d.owner_id=$1 AND d.handed_off "
        "AND COALESCE(d.handed_off_at, d.last_at) > now() - make_interval(hours => $2) "
        "ORDER BY COALESCE(d.handed_off_at, d.last_at) DESC LIMIT 5",
        int(owner_id), TOPIC_WINDOW_HOURS)
    return [dict(r) for r in rows]


def target_label(t: dict) -> str:
    """Подпись клиента для кнопки выбора. ЧИСТАЯ."""
    who = ("@" + t["username"]) if t.get("username") else (t.get("first_name") or
                                                            f"ID {t['customer_chat_id']}")
    return (who + (" · аккаунт" if int(t["bot_id"]) < 0 else ""))[:40]


async def deliver_staff_text(pool, http, bot, owner_id: int, bot_id: int, customer: int,
                             text: str, *, record: bool = True) -> str | None:
    """Ответ человека клиенту от имени менеджера продаж. None — ушло, иначе причина.

    Бот точки — сообщением этого бота. Аккаунт — через бизнес-бота Telegram от
    имени аккаунта (account_reply_route); без него отсюда не пишем.

    record=False — отправить тем же путём, но не считать ответом человека
    (on_staff_reply не зовётся): так уходит подготовленное второе касание
    (services/second_touch), которое бот пишет по нажатию владельца."""
    if int(bot_id) > 0:
        from database import db
        row = await pool.fetchrow(
            f"SELECT mb.bot_id, mb.token FROM {sales_points.SQL} mb WHERE mb.bot_id=$1 AND mb.added_by=$2",
            int(bot_id), int(owner_id))
        token = sales_points.token_of(bot_id, db._dec_bot_rows([row])[0].get("token")) if row else None
        if not token:
            return "Бот этого диалога не найден среди ваших ботов."
        from services import bot_api, channel_dm
        route = await channel_dm.route_for(pool, int(bot_id), int(customer))
        if route:
            # клиент писал в личку канала — ответ туда же, в его тему
            ok = await channel_dm.send(http, token, route, html.escape(text), parse_mode="HTML")
        else:
            ok, _ = await bot_api.send_message(http, token, int(customer), html.escape(text))
        if not ok:
            return "Telegram не принял сообщение: клиент мог заблокировать бота."
    else:
        route = await account_reply_route(pool, owner_id, -int(bot_id))
        if not route:
            return NO_ROUTE_TEXT
        try:
            if bot is None:
                # Из мини-аппа aiogram-бота нет: тот же вызов Bot API токеном главного бота.
                from config import BOT_TOKEN
                from services import bot_api
                res = await bot_api._call(http, BOT_TOKEN, "sendMessage", chat_id=int(customer),
                                          text=text, business_connection_id=route["connection_id"])
                if not (res or {}).get("ok"):
                    raise RuntimeError(str((res or {}).get("description") or "not ok")[:120])
            else:
                await bot.send_message(chat_id=int(customer), text=text, parse_mode=None,
                                       business_connection_id=route["connection_id"])
        except Exception as exc:
            log.warning("sales_desk: ответ через бизнес-бота не ушёл acc=%s: %s",
                        -int(bot_id), exc)
            return "Telegram не принял сообщение от имени аккаунта, попробуйте ещё раз."
    if record:
        await on_staff_reply(pool, int(bot_id), int(customer), text, int(owner_id))
    return None


async def on_staff_reply(pool, bot_id: int, chat_id: int, text: str,
                         replier_id: int | None = None) -> None:
    """Человек ответил клиенту через релей.

    Ответ человека означает, что диалог у него: бот не должен говорить поверх.
    Реплика ложится в историю диалога, чтобы после возврата бот знал, о чём
    договорились. Напоминание больше не нужно. Fail-soft.

    Ответ человека на вопрос клиента — кандидат в базу знаний продавца
    (services/sales_curator): в следующий раз бот ответит сам."""
    from services import sales_curator
    await sales_curator.from_staff_reply(pool, bot_id, chat_id, text)
    try:
        row = await pool.fetchrow(
            "SELECT id, history, owner_id FROM bot_sales_dialogs"
            " WHERE bot_id=$1 AND customer_chat_id=$2",
            int(bot_id), int(chat_id))
        if not row:
            return
        hist = row["history"] or []
        if isinstance(hist, str):
            hist = json.loads(hist or "[]")
        hist.append({"role": "assistant", "content": (text or "")[:2000]})
        from services.bot_sales_persona import _MAX_HISTORY
        hist = hist[-2 * _MAX_HISTORY:]
        await pool.execute(
            "UPDATE bot_sales_dialogs SET history=$2::jsonb, handed_off=TRUE, "
            "handed_off_at=COALESCE(handed_off_at, now()), "
            "handoff_reminded_at=COALESCE(handoff_reminded_at, now()), "
            "assigned_user_id=COALESCE(assigned_user_id, $3), "
            "stage='handoff', last_at=now() WHERE id=$1",
            row["id"], json.dumps(hist), int(replier_id) if replier_id else None)
    except Exception:
        log.warning("sales_desk: ответ человека не записан в диалог bot=%s", bot_id)
        return
    # Сторож от увода клиентов (изобретение №32): ответ уже ушёл, сторож ничего
    # не блокирует — он только показывает владельцу чужой контакт в сводке.
    try:
        from services import leak_guard
        await leak_guard.scan(pool, owner_id=int(dict(row).get("owner_id") or 0),
                              actor_id=int(replier_id or 0), client=int(chat_id),
                              text=text)
    except Exception:
        log.debug("sales_desk: сторож увода не отработал bot=%s", bot_id,
                  exc_info=True)


async def due_reminders(pool, *, minutes: int = REMIND_MINUTES, limit: int = 100) -> list[dict]:
    """Переданные диалоги, где за `minutes` никто не ответил и напоминания не было."""
    rows = await pool.fetch(
        f"""SELECT d.id, d.bot_id, d.customer_chat_id, d.owner_id, d.history,
                  d.assigned_user_id,
                  mb.username, mb.first_name
             FROM bot_sales_dialogs d
             JOIN {sales_points.SQL} mb ON mb.bot_id = d.bot_id
            WHERE d.handed_off AND d.handed_off_at IS NOT NULL
              AND d.handoff_reminded_at IS NULL
              AND d.handed_off_at < now() - ($1 * INTERVAL '1 minute')
            ORDER BY d.handed_off_at LIMIT $2""", int(minutes), int(limit))
    return [dict(r) for r in rows]


async def mark_reminded(pool, dialog_id: int) -> None:
    await pool.execute(
        "UPDATE bot_sales_dialogs SET handoff_reminded_at=now() WHERE id=$1", int(dialog_id))


async def auto_return_stale(pool, *, hours: int = AUTO_RETURN_HOURS) -> int:
    """Диалоги у человека, где `hours` тишины (ни клиент, ни человек) → боту."""
    res = await pool.execute(
        "UPDATE bot_sales_dialogs SET handed_off=FALSE, handed_off_at=NULL, "
        "handoff_reminded_at=NULL, assigned_user_id=NULL, stage='consult' "
        "WHERE handed_off AND last_at < now() - ($1 * INTERVAL '1 hour')", int(hours))
    try:
        return int(str(res).split()[-1])
    except (TypeError, ValueError, IndexError):
        return 0


def last_customer_text(history) -> str:
    """Последняя реплика клиента из истории диалога. ЧИСТАЯ."""
    h = history or []
    if isinstance(h, str):
        try:
            h = json.loads(h or "[]")
        except ValueError:
            h = []
    for turn in reversed(h):
        if isinstance(turn, dict) and turn.get("role") == "user" and turn.get("content"):
            return str(turn["content"])
    return ""


async def run_sweep(pool, http) -> dict:
    """Один проход: напоминания людям и возврат затихших диалогов боту."""
    out = {"reminded": 0, "returned": 0}
    for d in await due_reminders(pool):
        ok = await notify_staff(pool, http, owner_id=d["owner_id"], bot_id=d["bot_id"],
                                chat_id=d["customer_chat_id"], kind="remind",
                                text=last_customer_text(d.get("history")),
                                bot_row={"username": d.get("username"),
                                         "first_name": d.get("first_name")},
                                assigned_user_id=d.get("assigned_user_id"))
        # Помечаем и при неудаче: иначе каждые 5 минут — новая попытка и шум.
        await mark_reminded(pool, d["id"])
        out["reminded"] += 1 if ok else 0
    out["returned"] = await auto_return_stale(pool)
    try:
        from services import ai_watch
        out["ai_watch"] = await ai_watch.sweep(pool, http)
    except Exception:
        log.warning("sales_desk: сторож ИИ не отработал", exc_info=True)
    try:
        from services import sales_orders, sales_qc
        out["stuck"] = await sales_orders.remind_stuck(pool, http)
        out["qc"] = await sales_qc.sweep(pool, http)
        from services import sales_repeat
        out["repeat"] = await sales_repeat.sweep(pool, http)
        from services import sales_demand
        out["demand"] = await sales_demand.sweep(pool, http)
    except Exception:
        log.warning("sales_desk: заказы и Контролёр качества не отработали", exc_info=True)
    try:
        from services import sales_curator
        out["curator"] = await sales_curator.notify_owners(pool, http)
    except Exception:
        log.warning("sales_desk: сводка Куратора знаний не отправлена", exc_info=True)
    return out


# ── CRM ──────────────────────────────────────────────────────────────────────

# Стадии, с которых новый заказ двигает сделку в «Предложение». Из
# «Переговоров» назад не откатываем; выигранная/проигранная сделка с новым
# заказом — новый круг, снова «Предложение».
_ORDER_MOVES_FROM = (None, "lead", "contact", "won", "lost")


def order_stage(current: str | None, paid: bool) -> str | None:
    """Куда двигать сделку при заказе. None — стадию не трогать. ЧИСТАЯ."""
    if paid:
        return "won"
    return "proposal" if current in _ORDER_MOVES_FROM else None


async def order_to_crm(pool, owner_id: int, order_id: int, *, paid: bool = False) -> bool:
    """Заказ бота → контакт и сделка в CRM владельца (стадия, сумма, заметка).

    Одна дверь контактов (ensure_contact_by_telegram_id) и одна запись стадии
    (crm_engine.upsert_crm) — те же, что у канбана и карточки клиента.
    Fail-soft: CRM не должна ломать приём заказа."""
    try:
        o = await pool.fetchrow(
            "SELECT id, bot_id, customer_chat_id, customer_username, customer_name, "
            "items, total_cents, currency FROM bot_sales_orders WHERE id=$1 AND owner_id=$2",
            int(order_id), int(owner_id))
        if not o:
            return False
        from services.contacts_hub import crm_engine
        from services.contacts_hub.repository import ensure_contact_by_telegram_id
        cid = await ensure_contact_by_telegram_id(
            pool, int(owner_id), int(o["customer_chat_id"]),
            username=o["customer_username"] or None, first_name=o["customer_name"] or None)
        if not cid:
            return False
        existing = await crm_engine.get_crm_data(pool, int(owner_id), str(cid))
        stage = order_stage((existing or {}).get("stage"), paid)
        data: dict = {"deal_value": round(int(o["total_cents"] or 0) / 100, 2),
                      "currency": (o["currency"] or "USD").upper()}
        if stage:
            data["stage"] = stage
        await crm_engine.upsert_crm(pool, int(owner_id), str(cid), data)
        items = o["items"] or []
        if isinstance(items, str):
            items = json.loads(items or "[]")
        lines = ", ".join(f"{it.get('name')} ×{it.get('qty')}" for it in items
                          if isinstance(it, dict) and it.get("name"))
        note = (f"Заказ №{o['id']} из бота" + (" оплачен" if paid else "")
                + (f": {lines}" if lines else ""))
        await crm_engine.log_crm_activity(pool, int(owner_id), str(cid), "deal", note[:500],
                                          {"order_id": int(o["id"]), "bot_id": int(o["bot_id"])})
        return True
    except Exception:
        log.warning("sales_desk: заказ %s не записан в CRM", order_id, exc_info=True)
        return False
