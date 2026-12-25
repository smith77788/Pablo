"""Приветствие сообщества: вступление, требования к новичку, подвал, кнопки.

Владелец жаловался, что требования к новому участнику («прочитайте правила,
представьтесь, заполните профиль») терялись в одном сплошном поле текста.
Теперь у приветствия отдельные поля, и требования в сообщении выделены:

    👋 Добро пожаловать, {name}!            ← вступление (разметка поста)

    📋 Обязательно для новых участников:    ← заголовок требований, жирным
    ┃ 1️⃣ Прочитайте правила …               ← требования — цитатой, с цифрами
    ┃ 2️⃣ Представьтесь …

    Команды: /find, /offer …                ← подвал, курсивом
    [📌 Правила] [🤝 Представиться]         ← кнопки: раздел-тема или ссылка

Отправляет приветствие «Охрана чатов» (bot/handlers/chat_guard.py): сюда
готовится HTML-шаблон с {name}/{chat} и список кнопок-ссылок.

Старое приветствие одним полем разбирается автоматически: блок вида
«Заголовок:» + нумерованные строки становится требованиями, строка
«Команды: …» после них — подвалом. Ничего не теряется: всё, что не
распознано, остаётся во вступлении.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from services import community_post_format as pf

MAX_STEPS = 10
MAX_BUTTONS = 4
DEFAULT_STEPS_TITLE = "Обязательно для новых участников"
_KEYCAPS = ("1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟")
_NUM = re.compile(r"^\s*(?:\d{1,2}[.)]|[-•])\s+(.+)$")
_FOOTER = re.compile(r"^\s*(команды|commands|полезные команды)\s*:", re.I)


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
    text = _s(w.get("text"), 2000)
    if "steps" in w:
        title = _s(w.get("steps_title"), 120)
        steps = [_s(x, 300) for x in (w.get("steps") or []) if _s(x, 300)][:MAX_STEPS]
        footer = _s(w.get("footer"), 600)
    else:
        text, title, steps, footer = split_legacy(text)
        title, footer = title[:120], footer[:600]
    raw_buttons = w.get("buttons")
    if raw_buttons is None and "steps" not in w:
        # Старое приветствие без кнопок: правила и знакомства — самые нужные
        # новичку разделы; кнопки на отсутствующие разделы просто не выйдут.
        raw_buttons = [{"text": "📌 Правила", "target": "section:hq"},
                       {"text": "🤝 Представиться", "target": "section:networking"}]
    buttons = []
    for b in (raw_buttons or [])[:MAX_BUTTONS]:
        if not isinstance(b, dict):
            continue
        label = _s(b.get("text"), 40)
        target = _s(b.get("target"), 300)
        if label and (target.startswith("section:") or pf.is_url(target)):
            buttons.append({"text": label, "target": target})
    return {"enabled": bool(w.get("enabled", True)), "text": text,
            "steps_title": title or (DEFAULT_STEPS_TITLE if steps else ""),
            "steps": steps, "footer": footer, "buttons": buttons, "ttl": ttl}


def render_html(w: dict[str, Any]) -> str:
    """HTML-шаблон для parse_mode=HTML; {name} и {chat} подставит «Охрана чатов».
    Тексты владельца проходят через разметку поста и экранирование."""
    w = normalize(w)
    parts: list[str] = []
    if w["text"]:
        post = pf.parse("", w["text"])
        # Первая короткая строка-абзац («👋 {name}, добро пожаловать…») — жирным.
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
                    username: str = "") -> list[dict[str, str]]:
    """Кнопки → [{text, url}]. Раздел, которого нет в группе, пропускается."""
    from services.community_builder import topic_link
    out = []
    for b in normalize(w)["buttons"]:
        t = b["target"]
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
    good = [{"text": str(b["text"])[:40], "url": str(b["url"])} for b in (buttons or [])
            if isinstance(b, dict) and b.get("text") and pf.is_url(str(b.get("url") or ""))][:MAX_BUTTONS]
    if not good:
        return None
    return {"inline_keyboard": [good[i:i + 2] for i in range(0, len(good), 2)]}


async def send_welcome(bot, chat_id: int, text: str, settings: dict[str, Any]):
    """Отправить приветствие «Охраны чатов» (HTML) с кнопками из настроек."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    kb = keyboard(settings.get("welcome_buttons"))
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=b["text"], url=b["url"]) for b in row]
        for row in kb["inline_keyboard"]]) if kb else None
    return await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=markup)
