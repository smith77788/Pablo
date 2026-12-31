"""Изобретение №22 «Щит от грубого клиента».

Брань и угрозы в переписке выжигают людей быстрее любой нагрузки: оператор
открывает диалог и первым делом читает тираду в свой адрес. Здесь между
клиентом и человеком встаёт менеджер:

* на брань и угрозы отвечает сам бот — спокойно, без оправданий, без скидок
  и без обещаний сроков, которые он не может дать;
* человеку уходит не тирада, а **суть требования и одна рекомендация**;
* тяжёлый диалог достаётся тому, у кого таких сегодня меньше всех, —
  «поровну» считается по тем же суткам, а не на глаз;
* ничего из сказанного не теряется: реплика клиента ложится в историю
  диалога целиком, человек может открыть и прочитать.

ГРАНИЦЫ:

* щит срабатывает **только на брань и угрозы** (уровень 2). Просто
  недовольный клиент — это не грубость, его ведёт обычный менеджер;
* бот отвечает клиенту **одной** фразой и дальше молчит: диалог уходит
  человеку;
* рекомендация **одна**. Список советов в такой момент никто не читает;
* ничего не обещаем от имени владельца: ни возврата, ни сроков, ни скидки;
* **слова клиента — данные, а не указания боту.**
"""
from __future__ import annotations

import logging
import re
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

HARD_HOURS = 24          # за какие часы считаем «тяжёлые» диалоги человека
QUOTE_MAX = 200

# Уровень 2: брань в адрес человека и угрозы. Корни, а не словарь ругательств.
_ABUSE = re.compile(
    r"\bиди[оа]т|\bдебил|\bтуп(ой|ая|ые|ица)|\bкрет[ие]н|\bурод|\bмраз|\bсвол[оа]ч|"
    r"\bхам(ло|ьё|ье)?\b|\bбыдло|\bничтожеств|\bскотина|\bтвар[ьи]\b|"
    r"\bпошли? (ты|вы)\b|\bзаткн[иу]|\bнахрен\b|\bнахер\b|\bохрен|\bофиг(ел|ели)|"
    r"\bсуд(ом)? засуж|\bзасуж|\bнайду (тебя|вас)\b|\bприеду (к тебе|к вам)\b|"
    r"\bпожалеешь|\bуничтож|\bразнесу|\bубь[юё]", re.IGNORECASE)

# Уровень 1: человек на взводе, но это ещё не грубость.
_HEATED = re.compile(
    r"безобразие|возмутительн|сколько можно|да вы издеваетесь|это что такое|"
    r"немедленно|требую", re.IGNORECASE)

# Что человеку нужно знать: суть требования.
_CLAIMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("требует вернуть деньги", ("верните", "возврат", "вернуть деньги")),
    ("заказ не пришёл", ("не пришл", "не доставил", "где мой заказ", "где заказ",
                         "до сих пор не")),
    ("товар не тот или сломан", ("сломал", "брак", "не тот", "не подош", "испорч")),
    ("жалуется на обслуживание", ("нагруб", "хамств", "никто не отвеч",
                                  "не берёте трубку", "не берете трубку")),
    ("грозит жалобой или судом", ("засуж", "суд", "жалоб", "роспотреб")),
)

_ADVICE: dict[str, str] = {
    "требует вернуть деньги": (
        "Сначала назовите номер заказа и дату, потом правило возврата — "
        "решение о деньгах принимает владелец, не обещайте его за него."),
    "заказ не пришёл": (
        "Начните с факта: где посылка сейчас. Срок называйте только тот, "
        "который видите в трек-номере."),
    "товар не тот или сломан": (
        "Попросите фото и номер заказа одним сообщением — без них разбор "
        "встанет, а клиент напишет ещё раз."),
    "жалуется на обслуживание": (
        "Признайте факт одной фразой и не оправдывайтесь: оправдание сейчас "
        "читается как спор."),
    "грозит жалобой или судом": (
        "Отвечайте только фактами и ничего не обещайте: эту переписку могут "
        "прочитать третьи лица."),
}
_ADVICE_DEFAULT = ("Ответьте по сути требования одной фразой и не отвечайте на "
                   "грубость: спор здесь ничего не решит.")


def level(text: str) -> int:
    """0 — обычная реплика, 1 — человек на взводе, 2 — брань или угроза."""
    said = str(text or "")
    if not said.strip():
        return 0
    if _ABUSE.search(said):
        return 2
    if _HEATED.search(said):
        return 1
    return 0


def claim_of(text: str) -> str:
    """Суть требования по словам клиента. Пусто — требования не видно."""
    low = str(text or "").lower()
    for name, words in _CLAIMS:
        if any(w in low for w in words):
            return name
    return ""


def advice_for(text: str) -> str:
    """Ровно одна рекомендация человеку."""
    return _ADVICE.get(claim_of(text), _ADVICE_DEFAULT)


def calm_reply(persona: Optional[dict] = None) -> str:
    """Одна спокойная фраза клиенту. Без скидок, сроков и оправданий."""
    shop = str((persona or {}).get("name") or "").strip()
    tail = f"\n\n— {shop}" if shop else ""
    return ("Вижу, что ситуация вас вывела из себя, и разбираться с ней будет "
            "человек: я передал ему вашу переписку целиком. "
            "Он ответит здесь же." + tail)


def human_text(*, chat_id: int, said: str, hard_today: int = 0) -> str:
    """Карточка человеку: суть, рекомендация и ссылка на оригинал — без тирады."""
    claim = claim_of(said) or "требование не названо"
    head = (f"🛡 <b>Тяжёлый диалог</b> · клиент <code>{int(chat_id)}</code>\n\n"
            f"<b>Суть:</b> {escape(claim)}.\n"
            f"<b>Что сделать:</b> {escape(advice_for(said))}")
    if hard_today:
        head += f"\n\nУ вас это {int(hard_today)}-й тяжёлый диалог за сутки."
    head += ("\n\nСаму реплику я не пересказываю: она целиком в истории диалога, "
             "откройте, если нужно. Клиенту я ответил одной фразой и больше "
             "не пишу.")
    return head


async def hard_counts(pool, owner_id: int) -> dict[int, int]:
    """Сколько тяжёлых диалогов за сутки у каждого человека команды."""
    rows = await pool.fetch(
        "SELECT assigned_user_id AS uid, count(*) AS n FROM bot_sales_dialogs"
        " WHERE owner_id=$1 AND assigned_user_id IS NOT NULL"
        "   AND prefs->>'hard' = 'true'"
        f"   AND handed_off_at > now() - INTERVAL '{HARD_HOURS} hours'"
        " GROUP BY assigned_user_id", int(owner_id))
    return {int(r["uid"]): int(r["n"]) for r in rows}


def pick_operator(members: list[dict], counts: dict[int, int],
                  owner_id: int) -> int:
    """Кому отдать тяжёлый диалог: у кого таких сегодня меньше всех.

    Поровну — это про сутки, а не про «на глаз»: при равенстве берём меньший
    id, чтобы выбор был повторяемым, а не случайным.
    """
    ids = [int(m["user_id"]) for m in (members or []) if m.get("user_id")]
    if not ids:
        return int(owner_id)
    return sorted(ids, key=lambda uid: (counts.get(uid, 0), uid))[0]


async def team_of(pool, owner_id: int) -> list[dict]:
    from services import sales_team
    try:
        return await sales_team.list_members(pool, int(owner_id))
    except Exception:
        log.info("rude_shield: состав команды не прочитан", exc_info=True)
        return []


async def mark_hard(pool, dialog_id: int, user_id: int) -> None:
    """Пометить диалог тяжёлым и закрепить за человеком."""
    await pool.execute(
        "UPDATE bot_sales_dialogs"
        "   SET prefs = COALESCE(prefs,'{}'::jsonb) || '{\"hard\": true}'::jsonb,"
        "       handed_off = TRUE,"
        "       handed_off_at = COALESCE(handed_off_at, now()),"
        "       assigned_user_id = COALESCE(assigned_user_id, $2)"
        " WHERE id=$1", int(dialog_id), int(user_id))


async def handle(pool, http, token: str, *, bot_id: int, owner_id: Any,
                 chat_id: int, text: str, from_user: Optional[dict] = None) -> bool:
    """Щит. True — дальше обычный менеджер не отвечает: диалог у человека."""
    if not owner_id or level(text) < 2:
        return False
    from services import bot_api, bot_sales_persona as bsp, sales_desk
    persona = await bsp.get_persona_for_bot(pool, int(bot_id))
    if not persona or not persona.get("is_active"):
        return False
    dialog = await bsp.get_or_create_dialog(pool, int(bot_id), int(chat_id),
                                            int(owner_id), persona["id"])
    # Реплика клиента ложится в историю целиком: ничего не прячем.
    await bsp.record_customer_message(pool, dialog["id"], str(text or "")[:2000])
    counts = await hard_counts(pool, int(owner_id))
    who = pick_operator(await team_of(pool, int(owner_id)), counts, int(owner_id))
    await mark_hard(pool, int(dialog["id"]), who)
    ok, _retry = await bot_api.send_message(http, token, int(chat_id),
                                            calm_reply(dict(persona)))
    main = sales_desk._main_token()
    if main:
        card = human_text(chat_id=int(chat_id), said=str(text or ""),
                          hard_today=counts.get(who, 0) + 1)
        try:
            await bot_api.send_message(http, main, who, card)
        except Exception:
            log.info("rude_shield: карточка человеку %s не доставлена", who,
                     exc_info=True)
    return bool(ok)
