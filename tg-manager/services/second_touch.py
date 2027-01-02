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
  перезапуск и вторая реплика второй раз не пишут;
* **проверка бота — не клиент.** 1 января 2027 касание предложили «клиенту»,
  приславшему ``hostname && whoami``, и процитировали команду в напоминании.
  Диалог, где собеседник слал команды или пытался переписать правила ИИ
  (``services/client_probe``), касаний не получает, а в цитату идёт только
  живой вопрос: без команд, ссылок и пустых «ок»;
* карточка владельцу говорит, **кто это и где шёл разговор**: имя и @username,
  бот, магазин или аккаунт, стадия, последнее от клиента и от бота.
"""
from __future__ import annotations

import json
import logging
import re
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

MAX_TOUCHES = 2              # второе и третье сообщение — и всё
SILENCE_H = (24, 72)         # через сколько часов молчания готовить касание №1 и №2
SWEEP_EVERY_S = 900
PER_SWEEP = 20               # сколько карточек готовим за обход
QUOTE_MAX = 160
CARD_QUOTE_MAX = 200         # реплики в карточке владельцу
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


def _history(history: Any) -> list:
    hist = history
    if isinstance(hist, str):
        try:
            hist = json.loads(hist or "[]")
        except ValueError:
            return []
    return hist if isinstance(hist, list) else []


def _turns(history: Any, role: str) -> list[str]:
    return [str((t or {}).get("content") or "").strip() for t in _history(history)
            if isinstance(t, dict) and str(t.get("role") or "").lower() == role]


_LINK_RE = re.compile(r"https?://|www\.|t\.me/|@[A-Za-z][A-Za-z0-9_]{3,}", re.I)
_LETTER_RE = re.compile(r"[^\W\d_]", re.U)
# Реплики, которые не вопрос: их в напоминании не цитируем.
_SMALL_TALK = frozenset({
    "ок", "окей", "ok", "okay", "да", "нет", "ага", "угу", "спасибо", "спс",
    "благодарю", "привет", "здравствуйте", "добрый день", "понял", "поняла",
    "хорошо", "ясно", "+", "👍", "thanks", "thank you", "hi", "hello", "yes", "no"})


def quotable(text: str) -> bool:
    """Можно ли процитировать реплику клиента в напоминании. ЧИСТАЯ.

    Нельзя: проба бота (команда, вопрос о сервере, смена правил), ссылка или
    @упоминание (бот вернул бы клиенту чужую ссылку от имени магазина), текст
    без букв и короткие «ок / спасибо / привет»."""
    from services import client_probe
    t = str(text or "").strip()
    if not t or client_probe.probe(t) or _LINK_RE.search(t):
        return False
    if len(_LETTER_RE.findall(t)) < 3:
        return False
    return t.lower().strip(" .!?)") not in _SMALL_TALK


def _cut(text: str, limit: int = QUOTE_MAX) -> str:
    t = " ".join(str(text or "").split())
    if len(t) <= limit:
        return t
    head = t[:limit].rsplit(" ", 1)[0] or t[:limit]
    return head.rstrip(",;:—- ") + "…"


def client_question(history: Any) -> str:
    """Последний живой вопрос клиента — его и цитируем, ничего не придумывая.

    Команды, ссылки и «ок» пропускаем: берём более раннюю реплику, а если
    цитировать нечего — касание обходится без цитаты."""
    for said in reversed(_turns(history, "user")):
        if quotable(said):
            return _cut(said)
    return ""


def last_said(history: Any, role: str) -> str:
    """Последняя реплика стороны как есть (для карточки владельцу). ЧИСТАЯ."""
    turns = [t for t in _turns(history, role) if t]
    return _cut(turns[-1], CARD_QUOTE_MAX) if turns else ""


def probe_reason(history: Any) -> Optional[str]:
    """Почему диалог — проверка бота, а не покупатель. None — обычный диалог.

    Команда оболочки в любой реплике клиента — проба наверняка; вопрос о
    сервере или попытка сменить правила — если это последнее, что он написал.
    """
    from services import client_probe
    said = _turns(history, "user")
    for t in said:
        hit = client_probe.probe(t)
        if hit and hit[0] == client_probe.SHELL:
            return f"команда в сообщении клиента: {hit[1]}"
    if said:
        hit = client_probe.probe(said[-1])
        if hit:
            return f"проверка бота в сообщении клиента: {hit[1]}"
    return None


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


STAGE_RU = {"greeting": "знакомство", "consult": "консультация",
            "offer": "предложение", "order": "оформление заказа",
            "handoff": "у человека", "closed": "закрыт"}


def who_line(chat_id: int, who: Optional[dict]) -> str:
    """«Иван @ivan · ID 123» — кто клиент, HTML. ЧИСТАЯ."""
    who = who or {}
    name = str(who.get("name") or "").strip()
    uname = str(who.get("username") or "").strip().lstrip("@")
    parts = []
    if name:
        parts.append(f"<b>{escape(name[:64])}</b>")
    if uname:
        parts.append("@" + escape(uname[:64]))
    head = " ".join(parts) if parts else "имя неизвестно"
    return f"{head} · ID <code>{int(chat_id)}</code>"


def card_text(n: int, *, chat_id: int, hours: float, body: str,
              who: Optional[dict] = None, point: str = "", persona: str = "",
              stage: str = "", msgs: int = 0, with_human: bool = False,
              last_client: str = "", last_bot: str = "", summary: str = "") -> str:
    """Карточка владельцу: кто клиент, где и о чём шёл разговор, что уйдёт.

    Всё, что написал клиент (имя, реплики, выжимка из них), экранируется:
    это чужой текст, а карточка идёт с разметкой HTML."""
    title = "второе" if n <= 1 else "третье"
    lines = ["📨 <b>Подготовленное " + title + " касание</b>", "",
             "👤 Клиент: " + who_line(chat_id, who)]
    where = escape(point) if point else ""
    if persona:
        where += (" · " if where else "") + f"менеджер «{escape(persona[:64])}»"
    if where:
        lines.append("💬 Где: " + where)
    state = STAGE_RU.get(str(stage or ""), "")
    facts = [f"стадия: {state}"] if state else []
    if msgs:
        facts.append(f"сообщений от клиента: {int(msgs)}")
    if facts:
        lines.append("📍 " + ", ".join(facts).capitalize())
    lines.append(f"⏱ Молчит {int(hours)} ч")
    if with_human:
        lines.append("🙋 Диалог сейчас ведёт человек, бот молчит.")
    talk = []
    if last_client:
        talk.append(f"Клиент писал: «{escape(last_client)}»")
    if last_bot:
        talk.append(f"Бот ответил: «{escape(last_bot)}»")
    if summary:
        talk.append(f"Кратко: {escape(_cut(summary, CARD_QUOTE_MAX))}")
    if talk:
        lines += [""] + talk
    lines += ["", "Уйдёт клиенту только после вашего нажатия:", "",
              f"<i>{escape(body)}</i>"]
    return "\n".join(lines)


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


def send_blocked(dialog: dict) -> Optional[str]:
    """Почему по нажатию «Отправить» ничего не уходит, или None. ЧИСТАЯ.

    Карточка могла пролежать в чате сутки: за это время владелец нажал «не
    нужно» или выяснилось, что собеседник проверял бота. Кнопка сверяется с
    диалогом сейчас, а не с тем, что было при подготовке карточки."""
    if probe_reason((dialog or {}).get("history")):
        return ("🛡 Не отправляю: собеседник проверял бота (команды или попытка "
                "сменить правила), это не покупатель. Касаний по этому диалогу "
                "больше не будет.")
    if touches_off(dialog):
        return "🙅 Касания по этому диалогу выключены."
    return None


async def due(pool, limit: int = PER_SWEEP, *, owner_id: Optional[int] = None) -> list[dict]:
    """Диалоги, которым пора готовить касание: клиент молчит, заказа нет.

    Диалог, где собеседник проверял бота (``probe_reason``), закрывается для
    касаний навсегда здесь же: иначе он стоял бы в голове очереди вечно.
    ``owner_id`` — только диалоги этого владельца (команда /touch)."""
    args: list = [int(limit) * 5]
    mine = ""
    if owner_id is not None:
        args.append(int(owner_id))
        mine = " AND d.owner_id = $2"
    rows = await pool.fetch(
        """SELECT d.id AS dialog_id, d.bot_id, d.customer_chat_id, d.owner_id,
                  d.prefs, d.history, d.stage, d.assigned_user_id,
                  d.persona_id, d.handed_off, d.msg_count, d.summary,
                  EXTRACT(EPOCH FROM (now() - d.last_at)) / 3600.0 AS hours
             FROM bot_sales_dialogs d
             JOIN bot_sales_personas p ON p.id = d.persona_id AND p.is_active
            WHERE d.stage <> 'closed'
              AND NOT d.reminders_off
              AND d.msg_count > 0
              AND d.last_at < now() - INTERVAL '1 hour'
              AND NOT (COALESCE(d.prefs,'{}'::jsonb) @> '{"touches_off": true}'::jsonb)""" + mine + """
              AND NOT EXISTS (SELECT 1 FROM bot_sales_orders o
                               WHERE o.bot_id = d.bot_id
                                 AND o.customer_chat_id = d.customer_chat_id
                                 AND o.status IN ('confirmed','shipping','done'))
            ORDER BY d.last_at
            LIMIT $1""", *args)
    out: list[dict] = []
    for r in rows:
        row = dict(r)
        hours = float(row.pop("hours") or 0.0)
        n = next_touch(row, hours)
        if not n:
            continue
        why = probe_reason(row.get("history"))
        if why:
            log.info("second_touch: диалог %s закрыт для касаний — %s",
                     row.get("dialog_id"), why)
            await _patch_prefs(pool, int(row["dialog_id"]),
                               {"touches_off": True, "touches_off_reason": "probe"})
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


async def point_label(pool, bot_id: int) -> str:
    """«бот @shop_bot», «магазин «Пекарня»» или «аккаунт @anna» — где шёл диалог."""
    from services import sales_points
    try:
        if int(bot_id) < 0:
            from services.lead_desk import account_label
            acc = await pool.fetchrow(
                "SELECT id, username, first_name, phone FROM tg_accounts WHERE id=$1",
                -int(bot_id))
            return "аккаунт " + account_label(dict(acc or {"id": -int(bot_id)}))
        row = await pool.fetchrow(
            f"SELECT username, first_name FROM {sales_points.SQL} mb WHERE mb.bot_id=$1",
            int(bot_id))
    except Exception:
        log.debug("second_touch: подпись точки %s не прочитана", bot_id, exc_info=True)
        return ""
    row = dict(row or {})
    if sales_points.is_shop(bot_id):
        title = str(row.get("first_name") or "").strip()
        return f"магазин «{title}»" if title else "магазин"
    uname = str(row.get("username") or "").strip()
    if uname:
        return "бот @" + uname
    title = str(row.get("first_name") or "").strip()
    return f"бот «{title}»" if title else "бот"


async def who_is(pool, row: dict) -> dict:
    """{name, username} клиента: из отметки диалога, иначе из заказа или релея."""
    from services import bot_sales_persona as bsp
    who = bsp.who_of(row.get("prefs"))
    if who:
        return who
    bot_id, chat = int(row["bot_id"]), int(row["customer_chat_id"])
    queries = (
        ("SELECT customer_name AS name, customer_username AS username FROM bot_sales_orders"
         " WHERE bot_id=$1 AND customer_chat_id=$2 ORDER BY id DESC LIMIT 1"),
        ("SELECT first_name AS name, username FROM relay_sessions"
         " WHERE bot_id=$1 AND user_id=$2"),
        ("SELECT first_name AS name, username FROM bot_users"
         " WHERE bot_id=$1 AND user_id=$2"),
    )
    for sql in queries:
        try:
            found = await pool.fetchrow(sql, bot_id, chat)
        except Exception:
            log.debug("second_touch: имя клиента не прочитано", exc_info=True)
            continue
        found = {k: str(v) for k, v in dict(found or {}).items() if v}
        if found:
            return found
    return {}


async def prepare(pool, row: dict) -> dict:
    """Собрать касание: цитата клиента, товар из прайса, текст, карточка и кнопки."""
    persona = await persona_of(pool, row.get("persona_id"))
    question = client_question(row.get("history"))
    product = product_of(await products_of(pool, row.get("persona_id")), question)
    body = draft(int(row["touch"]), question=question, product=product, persona=persona)
    text = card_text(
        int(row["touch"]), chat_id=int(row["customer_chat_id"]),
        hours=float(row.get("hours") or 0.0), body=body,
        who=await who_is(pool, row),
        point=await point_label(pool, int(row["bot_id"])),
        persona=str(persona.get("name") or ""),
        stage=str(row.get("stage") or ""), msgs=int(row.get("msg_count") or 0),
        with_human=bool(row.get("handed_off") and row.get("assigned_user_id")),
        last_client=last_said(row.get("history"), "user"),
        last_bot=last_said(row.get("history"), "assistant"),
        summary=str(row.get("summary") or ""))
    return {"dialog_id": int(row["dialog_id"]),
            "owner_id": int(row["owner_id"]),
            "bot_id": int(row["bot_id"]),
            "chat_id": int(row["customer_chat_id"]),
            "touch": int(row["touch"]),
            "hours": float(row.get("hours") or 0.0),
            "body": body,
            "text": text,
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
    """Токен бота точки (managed_bots). Касание им больше не пользуется, но его
    берут voice_to_work и quick_replies."""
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


async def send_touch(pool, http, *, dialog: dict, n: int, body: str,
                     bot=None) -> Optional[str]:
    """Отправить подготовленное касание клиенту. Только по нажатию человека.

    None — ушло, иначе причина по-русски. Путь тот же, что у ответа человека
    из пульта продаж (``sales_desk.deliver_staff_text``): бот точки, магазин,
    личка канала или аккаунт через бизнес-бота; текст уходит экранированным,
    поэтому «&&» или «<» в цитате не ломают отправку. Диалог при этом не
    считается взятым человеком: касание — реплика бота."""
    from services import bot_sales_persona as bsp
    from services import sales_desk
    err = await sales_desk.deliver_staff_text(
        pool, http, bot, int(dialog["owner_id"]), int(dialog["bot_id"]),
        int(dialog["customer_chat_id"]), body, record=False)
    if err:
        return err
    await mark_sent(pool, int(dialog["id"]), n)
    try:
        await bsp.append_assistant(pool, int(dialog["id"]), body)
    except Exception:
        log.info("second_touch: касание не попало в историю диалога %s",
                 dialog.get("id"), exc_info=True)
    return None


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
