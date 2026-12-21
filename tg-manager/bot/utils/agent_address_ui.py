"""Экраны адреса представителя (/agent): тексты и кнопки.

Вынесены из bot/handlers/agent_address.py, чтобы хендлер держал только
обработку нажатий и ввода. Данные — services/agent_address.py.
"""
from __future__ import annotations

import html
from urllib.parse import quote

from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import AgentAddrCb
from services import agent_address as aa

OPTIONAL = list(aa.OPTIONAL_PURPOSES)
_OPTIONAL = OPTIONAL


# ── Экраны ───────────────────────────────────────────────────────────────────

def consent_screen(chosen: set[str]):
    text = (
        "🔗 <b>Адрес представителя</b>\n\n"
        "Через минуту у вас будет ссылка, по которой вам пишут клиенты, а отвечает "
        "ваш ИИ-представитель. Свой бот и настройки не нужны.\n\n"
        "• Он честно говорит, что он ИИ, и не пишет первым.\n"
        "• Отвечает о том, чем вы занимаетесь, называет цены из вашего списка и "
        "собирает заявки.\n"
        "• Покупку, скидку, срок, оплату и «позовите человека» приносит вам на «Да / Нет».\n\n"
        f"<b>Обязательное согласие:</b> {aa.PURPOSES['serve']}.\n\n"
        "<b>По желанию</b> (можно изменить в любой момент):"
    )
    kb = InlineKeyboardBuilder()
    for i, p in enumerate(_OPTIONAL):
        mark = "☑️" if p in chosen else "⬜️"
        kb.button(text=f"{mark} {aa.PURPOSES[p]}", callback_data=AgentAddrCb(action="tog", item=i))
    kb.button(text="✅ Согласен, дальше", callback_data=AgentAddrCb(action="agree"))
    kb.button(text="Отмена", callback_data=AgentAddrCb(action="cancel"))
    kb.adjust(1)
    return text, kb.as_markup()


def preset_screen(name: str, about: str, slug: str, kind: str):
    who = "бизнес" if kind == "business" else "лично вы"
    text = (
        f"<b>{html.escape(name)}</b>{(' — ' + html.escape(about)) if about else ''}\n"
        f"Адрес: <code>a-{html.escape(slug)}</code> · {who}\n\n"
        "Что представителю можно делать без вас?"
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="Только отвечать и собирать заявки", callback_data=AgentAddrCb(action="preset", item=0))
    kb.button(text="Называть цены из моего списка", callback_data=AgentAddrCb(action="preset", item=1))
    kb.button(text="Цены и скидка до 5%", callback_data=AgentAddrCb(action="preset", item=5))
    kb.button(text="Цены и скидка до 10%", callback_data=AgentAddrCb(action="preset", item=10))
    kb.button(text="✏️ Другое имя адреса", callback_data=AgentAddrCb(action="slug"))
    kb.button(text="🙋 Это я лично" if kind == "business" else "🏢 Это бизнес",
              callback_data=AgentAddrCb(action="kind"))
    kb.adjust(1)
    return text, kb.as_markup()


async def manage_screen(pool, owner_id: int, addr: dict):
    link = await aa.link_of(pool, addr)
    purposes = await aa.active_purposes(pool, addr["id"])
    status = {"active": "работает", "paused": "на паузе",
              "suspended": "приостановлен из-за жалоб, ждёт проверки"}.get(addr["status"], addr["status"])
    test = "" if aa.enabled() else (
        "\n\n🧪 Пока адреса в тестовом режиме: представитель отвечает только вам.")
    text = (
        f"🔗 <b>{html.escape(addr['display_name'])}</b> · {status}\n"
        f"{html.escape(link) if link else 'Ссылка появится, когда будет готов бот-хозяин.'}\n\n"
        f"{aa.rules_summary(aa._rules_of(addr))}{test}"
    )
    kb = InlineKeyboardBuilder()
    if link:
        share = f"https://t.me/share/url?url={quote(link)}&text={quote('Мой представитель в Telegram')}"
        kb.button(text="↗️ Поделиться", url=share)
        kb.button(text="🧪 Проверить", url=link)
    if addr["status"] == "active":
        kb.button(text="⏸ Пауза", callback_data=AgentAddrCb(action="pause", item=addr["id"]))
    elif addr["status"] == "paused":
        kb.button(text="▶️ Возобновить", callback_data=AgentAddrCb(action="resume", item=addr["id"]))
    kb.button(text="💰 Цены", callback_data=AgentAddrCb(action="prices", item=addr["id"]))
    if addr.get("own_bot_id"):
        kb.button(text="↩️ Вернуть общий адрес", callback_data=AgentAddrCb(action="unown", item=addr["id"]))
    else:
        kb.button(text="🏷 Своё имя адреса", callback_data=AgentAddrCb(action="own", item=addr["id"]))
    for i, p in enumerate(_OPTIONAL):
        mark = "☑️" if p in purposes else "⬜️"
        kb.button(text=f"{mark} {aa.PURPOSES[p]}",
                  callback_data=AgentAddrCb(action=f"c{i}", item=addr["id"]))
    kb.button(text="📦 Экспорт", callback_data=AgentAddrCb(action="export", item=addr["id"]))
    kb.button(text="🗑 Удалить", callback_data=AgentAddrCb(action="del", item=addr["id"]))
    kb.button(text="◀️ Мои адреса", callback_data=AgentAddrCb(action="list"))
    kb.adjust(2, 2, 1, 1, 1, 1, 1, 2, 1)
    return text, kb.as_markup()


async def list_screen(pool, owner_id: int):
    addrs = await aa.my_addresses(pool, owner_id)
    pending = await aa.pending_requests(pool, owner_id)
    lines = ["🔗 <b>Ваши адреса представителя</b>"]
    if not addrs:
        lines.append("\nПока ни одного.")
    kb = InlineKeyboardBuilder()
    for a in addrs:
        mark = {"active": "🟢", "paused": "⏸", "suspended": "⚠️"}.get(a["status"], "")
        kb.button(text=f"{mark} {a['display_name']}".strip(),
                  callback_data=AgentAddrCb(action="open", item=a["id"]))
    if pending:
        kb.button(text=f"📥 Ждут вашего решения: {len(pending)}", callback_data=AgentAddrCb(action="reqs"))
    if len(addrs) < aa.max_per_owner():
        kb.button(text="➕ Новый адрес", callback_data=AgentAddrCb(action="new"))
    kb.adjust(1)
    return "\n".join(lines), kb.as_markup()


PRICES_HINT = ("Пришлите цены, по строке на позицию:\n"
                "<i>Маникюр — 600 грн\nПокрытие гель-лак — 450</i>\n\n"
                "Представитель будет называть только эти цены.")


def skip_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="Пропустить", callback_data=AgentAddrCb(action="noprices"))
    return kb.as_markup()


def own_name_screen(addr: dict, username: str, link: str):
    text = (
        f"🏷 <b>Своё имя для «{html.escape(addr['display_name'])}»</b>\n\n"
        f"Адрес станет <code>t.me/{html.escape(username)}</code>.\n\n"
        "Нажмите кнопку: Telegram откроет форму создания бота, имя можно поправить. "
        "Бот будет ваш, а отвечать в нём станет ваш представитель по тем же правилам. "
        "Старая ссылка продолжит работать."
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="🪄 Создать бота в Telegram", url=link)
    kb.button(text="◀️ Назад", callback_data=AgentAddrCb(action="open", item=addr["id"]))
    kb.adjust(1)
    return text, kb.as_markup()
