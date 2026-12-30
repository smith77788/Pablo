"""Изобретение №20 «Подготовленное второе касание».

42% продавцов не делают второй попытки: написать повторно некогда и неловко,
а главное — непонятно, что писать. Здесь к нужному часу лежит готовое второе
и третье сообщение, собранное из того, что сказал САМ клиент, и человек
отправляет его одним нажатием или поручает менеджеру.

Чем это не «дожим» из настроек точки (``bot_sales_persona.due_followups``):
тот шлёт один раз, одной и той же фразой из настройки, и только пока диалог у
бота. Здесь касаний два, текст свой у каждого диалога, и диалог, взятый
человеком, тоже не теряется — именно там сегодня и пропадают деньги.

ГРАНИЦЫ, которые здесь стерегутся:

* **само ничего не уходит.** Обход готовит карточку владельцу; сообщение
  клиенту уходит только после его нажатия;
* пишем **только тому, кто написал первым** и чей разговор не закрыт заказом;
* ничего не выдумываем: в тексте — вопрос клиента его же словами и цена
  строго из прайса. **Скидок касание не обещает**: цена — решение владельца;
* касаний ровно два, и третьего не будет: ``MAX_TOUCHES``;
* «не нужно» владельца закрывает диалог для касаний навсегда;
* что уже отправлено, помнит сам диалог (``prefs.touches``), поэтому
  перезапуск и вторая реплика второй раз не пишут.
"""
from __future__ import annotations

import json
import logging
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

MAX_TOUCHES = 2              # второе и третье сообщение — и всё
SILENCE_H = (24, 72)         # через сколько часов молчания готовить касание №1 и №2
SWEEP_EVERY_S = 900
PER_SWEEP = 20               # сколько карточек готовим за обход
QUOTE_MAX = 160
CB = "st:"                   # префикс кнопок карточки


def _prefs(dialog: Any) -> dict:
    raw = (dialog or {}).get("prefs") if isinstance(dialog, dict) else None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except ValueError:
            raw = {}
    return raw if isinstance(raw, dict) else {}


def touches_done(dialog: dict) -> list[int]:
    """Номера уже отправленных касаний этого диалога."""
    saved = _prefs(dialog).get("touches")
    if not isinstance(saved, dict):
        return []
    out = []
    for key, val in saved.items():
        try:
            n = int(key)
        except (TypeError, ValueError):
            continue
        if val:
            out.append(n)
    return sorted(out)


def touches_off(dialog: dict) -> bool:
    """Владелец сказал «не нужно» — касаний больше не готовим."""
    return bool(_prefs(dialog).get("touches_off"))


def next_touch(dialog: dict, hours_silent: float) -> Optional[int]:
    """Какое касание пора готовить. None — ещё рано или уже всё."""
    if touches_off(dialog):
        return None
    done = touches_done(dialog)
    n = len(done) + 1
    if n > MAX_TOUCHES:
        return None
    need = SILENCE_H[n - 1]
    return n if hours_silent >= need else None


def client_question(history: Any) -> str:
    """Последние слова клиента — их и цитируем, ничего не придумывая."""
    hist = history
    if isinstance(hist, str):
        try:
            hist = json.loads(hist or "[]")
        except ValueError:
            return ""
    if not isinstance(hist, list):
        return ""
    for turn in reversed(hist):
        if str((turn or {}).get("role") or "").lower() == "user":
            return str((turn or {}).get("content") or "").strip()[:QUOTE_MAX]
    return ""


def product_of(products: list[dict], said: str) -> Optional[dict]:
    """Товар, о котором шла речь: ровно одно совпадение по прайсу."""
    from services import sales_guard
    hits = sales_guard._mentioned(products or [], said or "")
    return hits[0] if len(hits) == 1 else None


def draft(n: int, *, question: str, product: Optional[dict], persona: dict) -> str:
    """Текст касания. Цена — из прайса, скидок здесь нет.

    Касание №1 возвращает разговор к вопросу клиента; касание №2 честно
    спрашивает, закрывать ли вопрос, и не давит.
    """
    from services import bot_sales_persona as bsp
    shop = str((persona or {}).get("name") or "").strip()
    q = (question or "").strip()
    lines: list[str] = []
    if n <= 1:
        lines.append("Здравствуйте! Возвращаюсь к вашему вопросу"
                     + (f" — «{q}»." if q else "."))
        if product:
            cur = bsp.catalog_currency(persona)
            price = bsp.format_price(int(product.get("price_cents") or 0), cur)
            lines.append(f"{product.get('name')} — {price}.")
        lines.append("Если ещё актуально, скажите — оформлю.")
    else:
        lines.append("Здравствуйте! Не хочу навязываться"
                     + (f", но ваш вопрос «{q}» так и остался без решения."
                        if q else "."))
        lines.append("Закрывать его или всё-таки нужно? Ответьте одним словом, "
                     "и я больше не побеспокою.")
    if shop:
        lines.append(f"— {shop}")
    return "\n".join(lines)


def card_text(n: int, *, chat_id: int, hours: float, body: str) -> str:
    """Карточка владельцу: видно, кому, сколько молчит и что уйдёт."""
    title = "второе" if n <= 1 else "третье"
    return ("📨 <b>Подготовленное " + title + " касание</b>\n\n"
            f"Клиент <code>{int(chat_id)}</code> молчит {int(hours)} ч.\n"
            "Уйдёт от вашего бота только после вашего нажатия:\n\n"
            f"<i>{escape(body)}</i>")


def card_buttons(dialog_id: int, n: int) -> list[list[dict]]:
    return [[{"text": "📨 Отправить", "callback_data": f"{CB}send:{dialog_id}:{n}"}],
            [{"text": "✏️ Я напишу сам", "callback_data": f"{CB}mine:{dialog_id}:{n}"},
             {"text": "🙅 Не нужно", "callback_data": f"{CB}off:{dialog_id}:{n}"}]]


def parse_cb(data: str) -> Optional[tuple[str, int, int]]:
    """`st:send:12:1` → ('send', 12, 1). Чужая кнопка — None."""
    if not str(data or "").startswith(CB):
        return None
    parts = str(data)[len(CB):].split(":")
    if len(parts) != 3:
        return None
    action = parts[0]
    if action not in ("send", "mine", "off"):
        return None
    try:
        return action, int(parts[1]), int(parts[2])
    except (TypeError, ValueError):
        return None


async def due(pool, limit: int = PER_SWEEP) -> list[dict]:
    """Диалоги, которым пора готовить касание: клиент молчит, заказа нет."""
    rows = await pool.fetch(
        """SELECT d.id AS dialog_id, d.bot_id, d.customer_chat_id, d.owner_id,
                  d.prefs, d.history, d.stage, d.assigned_user_id,
                  d.persona_id,
                  EXTRACT(EPOCH FROM (now() - d.last_at)) / 3600.0 AS hours
             FROM bot_sales_dialogs d
             JOIN bot_sales_personas p ON p.id = d.persona_id AND p.is_active
            WHERE d.stage <> 'closed'
              AND NOT d.reminders_off
              AND d.msg_count > 0
              AND d.last_at < now() - INTERVAL '1 hour'
              AND NOT EXISTS (SELECT 1 FROM bot_sales_orders o
                               WHERE o.bot_id = d.bot_id
                                 AND o.customer_chat_id = d.customer_chat_id
                                 AND o.status IN ('confirmed','shipping','done'))
            ORDER BY d.last_at
            LIMIT $1""", int(limit) * 5)
    out: list[dict] = []
    for r in rows:
        row = dict(r)
        hours = float(row.pop("hours") or 0.0)
        n = next_touch(row, hours)
        if not n:
            continue
        row["hours"] = hours
        row["touch"] = n
        out.append(row)
        if len(out) >= int(limit):
            break
    return out


async def due_for(pool, owner_id: int, limit: int = PER_SWEEP) -> list[dict]:
    """То же, что `due`, но ОДНОГО владельца — для его собственного экрана.

    Обход раскладывает карточки всем владельцам сразу, и это его работа. Но
    мини-апп (docs/INTENT.md, замысел 3) показывает владельцу ЕГО касания, и
    фильтровать общий список на экране нельзя: в него попадают чужие
    диалоги. Поэтому выборка сужена владельцем в самом SQL.
    """
    rows = await pool.fetch(
        """SELECT d.id AS dialog_id, d.bot_id, d.customer_chat_id, d.owner_id,
                  d.prefs, d.history, d.stage, d.assigned_user_id,
                  d.persona_id,
                  EXTRACT(EPOCH FROM (now() - d.last_at)) / 3600.0 AS hours
             FROM bot_sales_dialogs d
             JOIN bot_sales_personas p ON p.id = d.persona_id AND p.is_active
            WHERE d.owner_id = $1
              AND d.stage <> 'closed'
              AND NOT d.reminders_off
              AND d.msg_count > 0
              AND d.last_at < now() - INTERVAL '1 hour'
              AND NOT EXISTS (SELECT 1 FROM bot_sales_orders o
                               WHERE o.bot_id = d.bot_id
                                 AND o.customer_chat_id = d.customer_chat_id
                                 AND o.status IN ('confirmed','shipping','done'))
            ORDER BY d.last_at
            LIMIT $2""", int(owner_id), int(limit) * 5)
    out: list[dict] = []
    for r in rows:
        row = dict(r)
        hours = float(row.pop("hours") or 0.0)
        n = next_touch(row, hours)
        if not n:
            continue
        row["hours"] = hours
        row["touch"] = n
        out.append(row)
        if len(out) >= int(limit):
            break
    return out


async def products_of(pool, persona_id: Optional[int]) -> list[dict]:
    if not persona_id:
        return []
    rows = await pool.fetch(
        "SELECT id, name, price_cents FROM bot_sales_products"
        " WHERE persona_id=$1 AND is_active AND in_stock", int(persona_id))
    return [dict(r) for r in rows]


async def persona_of(pool, persona_id: Optional[int]) -> dict:
    if not persona_id:
        return {}
    row = await pool.fetchrow(
        "SELECT id, name, currency FROM bot_sales_personas WHERE id=$1", int(persona_id))
    return dict(row) if row else {}


async def prepare(pool, row: dict) -> dict:
    """Собрать касание: цитата клиента, товар из прайса, текст и кнопки."""
    persona = await persona_of(pool, row.get("persona_id"))
    question = client_question(row.get("history"))
    product = product_of(await products_of(pool, row.get("persona_id")), question)
    body = draft(int(row["touch"]), question=question, product=product, persona=persona)
    return {"dialog_id": int(row["dialog_id"]),
            "owner_id": int(row["owner_id"]),
            "bot_id": int(row["bot_id"]),
            "chat_id": int(row["customer_chat_id"]),
            "touch": int(row["touch"]),
            "hours": float(row.get("hours") or 0.0),
            "body": body,
            "text": card_text(int(row["touch"]), chat_id=int(row["customer_chat_id"]),
                              hours=float(row.get("hours") or 0.0), body=body),
            "buttons": card_buttons(int(row["dialog_id"]), int(row["touch"]))}


async def _patch_prefs(pool, dialog_id: int, patch: dict) -> None:
    await pool.execute(
        "UPDATE bot_sales_dialogs SET prefs = COALESCE(prefs,'{}'::jsonb) || $2::jsonb"
        " WHERE id=$1", int(dialog_id), json.dumps(patch))


async def mark_offered(pool, dialog_id: int, n: int) -> bool:
    """Занять касание: True — карточку готовим мы, False — её уже готовили."""
    row = await pool.fetchrow(
        "SELECT prefs FROM bot_sales_dialogs WHERE id=$1", int(dialog_id))
    if not row:
        return False
    offered = _prefs(dict(row)).get("touch_offered")
    if isinstance(offered, dict) and offered.get(str(int(n))):
        return False
    await _patch_prefs(pool, dialog_id,
                       {"touch_offered": {str(int(n)): True}})
    return True


async def mark_sent(pool, dialog_id: int, n: int) -> None:
    await _patch_prefs(pool, dialog_id, {"touches": {str(int(n)): True}})


async def turn_off(pool, dialog_id: int) -> None:
    await _patch_prefs(pool, dialog_id, {"touches_off": True})


async def dialog_of(pool, dialog_id: int, owner_id: int) -> Optional[dict]:
    """Диалог владельца. Чужой диалог не отдаём даже по точному id."""
    row = await pool.fetchrow(
        "SELECT id, bot_id, customer_chat_id, owner_id, prefs, history, persona_id"
        "  FROM bot_sales_dialogs WHERE id=$1 AND owner_id=$2",
        int(dialog_id), int(owner_id))
    return dict(row) if row else None


async def token_of(pool, bot_id: int) -> str:
    from services import token_vault
    raw = await pool.fetchval(
        "SELECT token FROM managed_bots WHERE bot_id=$1 AND is_active", int(bot_id))
    if not raw:
        return ""
    try:
        return token_vault.decrypt_token(str(raw)) or ""
    except Exception:
        log.warning("second_touch: токен точки %s не расшифрован", bot_id, exc_info=True)
        return ""


async def send_touch(pool, http, *, dialog: dict, n: int, body: str) -> bool:
    """Отправить подготовленное касание клиенту. Только по нажатию человека."""
    from services import bot_api, bot_sales_persona as bsp
    token = await token_of(pool, int(dialog["bot_id"]))
    if not token:
        return False
    ok, _retry = await bot_api.send_message(
        http, token, int(dialog["customer_chat_id"]), body)
    if not ok:
        return False
    await mark_sent(pool, int(dialog["id"]), n)
    try:
        await bsp.append_assistant(pool, int(dialog["id"]), body)
    except Exception:
        log.info("second_touch: касание не попало в историю диалога %s",
                 dialog.get("id"), exc_info=True)
    return True


async def sweep(pool, bot=None) -> int:
    """Разложить карточки владельцам. Клиентам отсюда не уходит ничего."""
    made = 0
    for row in await due(pool):
        if not await mark_offered(pool, int(row["dialog_id"]), int(row["touch"])):
            continue
        try:
            card = await prepare(pool, row)
        except Exception:
            log.warning("second_touch: касание для диалога %s не собрано",
                        row.get("dialog_id"), exc_info=True)
            continue
        if bot is None:
            made += 1
            continue
        try:
            from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=b["text"], callback_data=b["callback_data"])
                 for b in line] for line in card["buttons"]])
            await bot.send_message(card["owner_id"], card["text"],
                                   parse_mode="HTML", reply_markup=kb)
            made += 1
        except Exception:
            log.info("second_touch: карточка владельцу %s не доставлена",
                     card.get("owner_id"), exc_info=True)
    return made


async def run(pool, bot=None) -> None:
    import asyncio
    while True:
        try:
            await sweep(pool, bot)
        except Exception:
            log.warning("second_touch: обход упал", exc_info=True)
        await asyncio.sleep(SWEEP_EVERY_S)
