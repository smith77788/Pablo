"""Приветствие сообщества: вступление, требования к новичку, подвал, кнопки.

Владелец жаловался, что требования к новому участнику («прочитайте правила,
представьтесь, заполните профиль») терялись в одном сплошном поле текста.
Теперь у приветствия отдельные поля, и требования в сообщении выделены:

    👋 {username}, добро пожаловать!        ← вступление (разметка поста)

    📋 Обязательно для новых участников:    ← заголовок требований, жирным
    ┃ 1️⃣ Прочитайте правила …               ← требования — цитатой, с цифрами
    ┃ 2️⃣ Представьтесь …

    Команды: /find, /offer …                ← подвал, курсивом
    [📌 Правила] [🤝 Представиться]         ← кнопки: раздел-тема, ссылка
    [👤 Мой профиль] [🔎 Найти специалиста]   или действие (do:…) — всплывашка
                                              только нажавшему, без шума в чате

Отправляет приветствие «Охрана чатов» (bot/handlers/chat_guard.py): сюда
готовится HTML-шаблон с плейсхолдерами и список кнопок-ссылок; подставляет
их fill(): {username} — @username (по нему участника легко найти в истории
чата; без username — упоминание-ссылка с именем), {name} — имя, {chat} — чат.

Старое приветствие одним полем разбирается автоматически: блок вида
«Заголовок:» + нумерованные строки становится требованиями, строка
«Команды: …» после них — подвалом. Ничего не теряется: всё, что не
распознано, остаётся во вступлении.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
from typing import Any, Optional

from services import community_post_format as pf

log = logging.getLogger(__name__)

MAX_STEPS = 10
MAX_BUTTONS = 8

# Кнопки-действия (target «do:<ключ>»): нажатие показывает всплывающую подсказку
# только нажавшему — что сделать и какой командой, с его собственным профилем.
# Чат при этом не засоряется. Обрабатывает bot/handlers/community_welcome_actions.py.
ACTIONS: dict[str, str] = {
    "profile": "👤 Мой профиль",
    "find": "🔎 Найти специалиста",
    "offer": "📣 Разместить предложение",
    "kb": "🧠 Поиск по базе знаний",
    "help": "❓ Все команды",
}
ACTION_PREFIX = "cbw:"

# Старый набор по умолчанию — две кнопки. Владелец (27.12.2026): «кнопок для
# нового пользователя мало». Приветствие с этим нетронутым набором получает
# новый: недостающие разделы и выключенные команды отсекаются при отправке.
LEGACY_BUTTONS = [{"text": "📌 Правила", "target": "section:hq"},
                  {"text": "🤝 Представиться", "target": "section:networking"}]
DEFAULT_BUTTONS = LEGACY_BUTTONS + [
    {"text": "👤 Мой профиль", "target": "do:profile"},
    {"text": "🔎 Найти специалиста", "target": "do:find"},
    {"text": "🛒 Маркетплейс", "target": "section:marketplace"},
    {"text": "💼 Вакансии", "target": "section:jobs"},
    {"text": "🧠 База знаний", "target": "section:kb"},
    {"text": "❓ Все команды", "target": "do:help"},
]
DEFAULT_STEPS_TITLE = "Обязательно для новых участников"
_KEYCAPS = ("1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟")
_NUM = re.compile(r"^\s*(?:\d{1,2}[.)]|[-•])\s+(.+)$")
_FOOTER = re.compile(r"^\s*(команды|commands|полезные команды)\s*:", re.I)
# Приветствие из шаблонов начиналось с «👋 {name}, …»; владелец попросил
# обращаться по @username — так новичка видно поиском по истории чата.
_GREETING_NAME = re.compile(r"^(\s*👋\s*)\{name\}")


def _s(v: Any, limit: int) -> str:
    return str(v if v is not None else "").strip()[:limit]


def split_legacy(text: str) -> tuple[str, str, list[str], str]:
    """Одно поле → (вступление, заголовок требований, требования, подвал)."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    start = None
    for i in range(len(lines) - 1):
        if lines[i].strip().endswith(":") and _NUM.match(lines[i + 1] or "") \
                and not _FOOTER.match(lines[i]):
            start = i
            break
    if start is None:
        return (text or "").strip(), "", [], ""
    j = start + 1
    steps: list[str] = []
    while j < len(lines) and _NUM.match(lines[j]):
        steps.append(_NUM.match(lines[j]).group(1).strip())
        j += 1
    rest = lines[j:]
    footer_lines: list[str] = []
    k = next((n for n, x in enumerate(rest) if x.strip()), None)
    if k is not None and _FOOTER.match(rest[k]):
        footer_lines = [x for x in rest[k:] if x.strip()]
        rest = rest[:k]
    intro = "\n".join(lines[:start] + rest).strip()
    title = lines[start].strip().rstrip(":").strip()
    return intro, title, steps, "\n".join(footer_lines).strip()


def normalize(raw: Any) -> dict[str, Any]:
    """Каноническая форма приветствия (validate_config). Без поля steps —
    старое приветствие одним текстом: разбираем его на поля."""
    w = raw if isinstance(raw, dict) else {}
    try:
        ttl = max(0, min(int(w.get("ttl") or 0), 86400))
    except (TypeError, ValueError):
        ttl = 0
    text = _GREETING_NAME.sub(r"\1{username}", _s(w.get("text"), 2000))
    if "steps" in w:
        title = _s(w.get("steps_title"), 120)
        steps = [_s(x, 300) for x in (w.get("steps") or []) if _s(x, 300)][:MAX_STEPS]
        footer = _s(w.get("footer"), 600)
    else:
        text, title, steps, footer = split_legacy(text)
        title, footer = title[:120], footer[:600]
    raw_buttons = w.get("buttons")
    if (raw_buttons is None and "steps" not in w) or _is_legacy(raw_buttons):
        # Старое приветствие без кнопок или с нетронутым старым набором — новый
        # набор; кнопки на отсутствующие разделы просто не выйдут.
        raw_buttons = DEFAULT_BUTTONS
    buttons = []
    for b in (raw_buttons or []):
        if len(buttons) >= MAX_BUTTONS:
            break
        if not isinstance(b, dict):
            continue
        label = _s(b.get("text"), 40)
        target = _s(b.get("target"), 300)
        if label and (target.startswith("section:") or pf.is_url(target) or _is_action(target)):
            buttons.append({"text": label, "target": target})
    return {"enabled": bool(w.get("enabled", True)), "text": text,
            "steps_title": title or (DEFAULT_STEPS_TITLE if steps else ""),
            "steps": steps, "footer": footer, "buttons": buttons, "ttl": ttl}


def _is_action(target: str) -> bool:
    return target.startswith("do:") and target[3:] in ACTIONS


def _is_legacy(raw: Any) -> bool:
    if not isinstance(raw, list) or len(raw) != len(LEGACY_BUTTONS):
        return False
    return all(isinstance(b, dict) and _s(b.get("text"), 40) == d["text"]
               and _s(b.get("target"), 300) == d["target"] for b, d in zip(raw, LEGACY_BUTTONS))


def render_html(w: dict[str, Any]) -> str:
    """HTML-шаблон для parse_mode=HTML; плейсхолдеры подставит fill().
    Тексты владельца проходят через разметку поста и экранирование."""
    w = normalize(w)
    parts: list[str] = []
    if w["text"]:
        post = pf.parse("", w["text"])
        # Первая короткая строка-абзац («👋 {username}, добро пожаловать…») — жирным.
        if post.blocks and post.blocks[0].kind == "p" and len(post.blocks[0].lines) == 1 \
                and len(post.blocks[0].lines[0]) <= 120:
            post.blocks[0].kind = "h"
        parts.append(pf._classic(post, True))
    if w["steps"]:
        head = f"<b>📋 {pf.inline_html(w['steps_title'])}:</b>"
        lines = [f"{_KEYCAPS[i]} {pf.inline_html(s)}" for i, s in enumerate(w["steps"])]
        parts.append(head + "\n<blockquote>" + "\n".join(lines) + "</blockquote>")
    if w["footer"]:
        parts.append("<i>" + "\n".join(pf.inline_html(x) for x in w["footer"].split("\n")) + "</i>")
    return "\n\n".join(p for p in parts if p.strip())[:4000]


def resolve_buttons(w: dict[str, Any], *, chat_id: int, threads: dict[str, Optional[int]],
                    username: str = "", commands: bool = True) -> list[dict[str, str]]:
    """Кнопки → [{text, url}] или [{text, action}]. Раздел, которого нет в
    группе, пропускается; кнопки-действия — тоже, если команды бота в
    сообществе выключены (подсказывать про них было бы неправдой)."""
    from services.community_builder import topic_link
    out = []
    for b in normalize(w)["buttons"]:
        t = b["target"]
        if _is_action(t):
            if commands:
                out.append({"text": b["text"], "action": t[3:]})
            continue
        if t.startswith("section:"):
            key = t.split(":", 1)[1]
            if key not in threads:
                continue
            url = topic_link(chat_id, threads[key], username)
        else:
            url = t
        out.append({"text": b["text"], "url": url})
    return out


def keyboard(buttons: Any) -> Optional[dict[str, Any]]:
    """Кнопки из настроек «Охраны чатов» → reply_markup (по две в ряд)."""
    good: list[dict[str, str]] = []
    for b in (buttons or []):
        if not isinstance(b, dict) or not b.get("text"):
            continue
        if pf.is_url(str(b.get("url") or "")):
            good.append({"text": str(b["text"])[:40], "url": str(b["url"])})
        elif str(b.get("action") or "") in ACTIONS:
            good.append({"text": str(b["text"])[:40], "callback_data": ACTION_PREFIX + str(b["action"])})
    good = good[:MAX_BUTTONS]
    if not good:
        return None
    return {"inline_keyboard": [good[i:i + 2] for i in range(0, len(good), 2)]}


async def send_welcome(bot, chat_id: int, text: str, settings: dict[str, Any]):
    """Отправить приветствие «Охраны чатов» (HTML) с кнопками из настроек."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    kb = keyboard(settings.get("welcome_buttons"))
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(**b) for b in row]
        for row in kb["inline_keyboard"]]) if kb else None
    return await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=markup)


def action_text(key: str, *, profile: Optional[dict[str, Any]] = None, specialists: int = 0) -> str:
    """Текст всплывающей подсказки кнопки-действия (до 200 знаков — предел Telegram).

    Видит только нажавший; команды пишутся в этот же чат."""
    if key == "profile":
        p = profile or {}
        what = ", ".join(str(x) for x in (p.get("specialization"), p.get("company")) if x)
        if what or p.get("about"):
            text = (f"👤 Ваш профиль: {what or 'заполнен'}.\n"
                    "Обновить: напишите в чат /me Специализация; Компания; О себе; Ищу")
        else:
            text = ("👤 Профиль пока пуст. Напишите в чат:\n"
                    "/me Специализация; Компания; О себе; Ищу\n"
                    "Тогда вас найдут через /find.")
    elif key == "find":
        base = f"В каталоге {specialists} чел. " if specialists else ""
        text = (f"🔎 {base}Напишите в чат /find и что ищете, например: /find трафик "
                "или /find разработчик ботов")
    elif key == "offer":
        text = ("📣 Напишите в чат /offer и текст: первая строка — заголовок. "
                "После проверки модератором опубликую в разделе. "
                "Ещё: /request, /job, /cv, /partner")
    elif key == "kb":
        text = "🧠 Напишите в чат /kb и вопрос, например: /kb прогрев аккаунтов"
    else:
        text = ("❓ /me — профиль, /find — специалисты, /offer — предложение, /request — запрос, "
                "/job и /cv — работа, /kb — база знаний, /top — рейтинг, /rep — спасибо")
    return text[:200]


def member_tag(user: Any) -> str:
    """@username участника; без username — упоминание по id с его именем
    (кликабельно, уведомление придёт). HTML для parse_mode=HTML."""
    username = (getattr(user, "username", None) or "").strip()
    if username:
        return "@" + html.escape(username)
    name = html.escape(getattr(user, "full_name", None) or getattr(user, "first_name", None) or "участник")
    uid = getattr(user, "id", None)
    return f'<a href="tg://user?id={int(uid)}">{name}</a>' if uid else name


def fill(tpl: str, user: Any, chat_title: str) -> str:
    """Подставить {username}, {name} и {chat} в HTML-шаблон приветствия."""
    username = getattr(user, "username", None) or ""
    name = html.escape(getattr(user, "full_name", None) or (f"@{username}" if username else "друг"))
    return (str(tpl or "").replace("{username}", member_tag(user)).replace("{name}", name)
            .replace("{chat}", html.escape(chat_title or "чат")))


async def live(pool: Any, chat_id: int, settings: dict[str, Any]) -> tuple[str, list[dict[str, str]], int]:
    """Шаблон, кнопки и срок жизни приветствия на момент вступления.

    Для группы из конструктора — из настроек сообщества прямо сейчас, а не из
    копии в «Охране чатов»: копия обновлялась только развёртыванием, и после
    выкладки нового вида новички ещё получали старый простой текст, а
    приветствие удалялось по старому сроку, хотя владелец поставил 0.
    Для остальных чатов — из настроек «Охраны чатов», как раньше.
    Срок 0 значит «не удалять»: где бы владелец ни поставил 0, приветствие остаётся."""
    guard_ttl = _ttl(settings.get("welcome_ttl"))
    fallback = (str(settings.get("welcome_text") or ""), list(settings.get("welcome_buttons") or []), guard_ttl)
    if pool is None:
        return fallback
    from services import community_builder as cb
    try:
        com = await cb.community_by_chat(pool, int(chat_id))
        if not com:
            return fallback
        w = normalize((com.get("config") or {}).get("welcome") or {})
        if not w["enabled"]:
            return "", [], 0
        threads = await cb.section_threads(pool, com["id"])
        username = (com.get("chat_info") or {}).get("username") or ""
        ttl = min(guard_ttl, w["ttl"]) if guard_ttl and w["ttl"] else 0
        commands = bool((com.get("config") or {}).get("commands", True))
        return (render_html(w), resolve_buttons(w, chat_id=int(chat_id), threads=threads,
                                                username=username, commands=commands), ttl)
    except Exception:  # noqa: BLE001 — без свежих настроек приветствуем по копии
        log.warning("community_welcome: настройки сообщества не прочитаны, chat=%s", chat_id, exc_info=True)
        return fallback


def _ttl(v: Any) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


async def _delete_later(bot, chat_id: int, message_id: int, ttl: int) -> None:
    try:
        await asyncio.sleep(max(1, int(ttl)))
        await bot.delete_message(chat_id, message_id)
    except Exception:  # noqa: BLE001 — уже удалено или нет прав: не страшно
        log.info("community_welcome: приветствие не удалено, chat=%s", chat_id, exc_info=True)


async def greet(bot, chat_id: int, user: Any, chat_title: str, settings: dict[str, Any], pool: Any = None):
    """Приветствовать одного новичка; удалить через срок, если он не 0.
    None — приветствие выключено."""
    from services.bg_tasks import spawn
    tpl, buttons, ttl = await live(pool, chat_id, settings)
    if not tpl:
        return None
    sent = await send_welcome(bot, chat_id, fill(tpl, user, chat_title), {**settings, "welcome_buttons": buttons})
    if ttl > 0 and getattr(sent, "message_id", None):
        spawn(_delete_later(bot, chat_id, sent.message_id, ttl))
    return sent
