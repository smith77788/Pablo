"""Договорённости: сделка из одной фразы в чате, подтверждённая обеими сторонами.

ЗАЧЕМ. Последняя дорогая часть торговли — время людей на то, чтобы
договориться и потом помнить, о чём договорились. «Возьму 3 штуки по 50 в
пятницу» живёт в переписке, и через неделю обе стороны помнят её по-разному.
Здесь такая фраза становится общим объектом сделки: что, сколько, почём и к
какому сроку, с цитатой, откуда это взято.

КАК.
1. Разбор переписки самого бизнеса (бот-продавец, релей, Хранилище) находит
   фразы-договорённости: слово согласия («беру», «договорились», «давайте»)
   и конкретные условия — количество, цена, сумма или срок. Условия могут
   стоять в предыдущих сообщениях («3 шт по 50 к пятнице?» → «давайте»).
   Без ИИ: правило «нет цитаты — нет вывода» (как services/crm_evidence).
2. Владелец видит договорённость в карточке клиента и фиксирует её одним
   нажатием. Зафиксированная договорённость становится обещаниями
   (services/crm_promises): наше — выполнить к сроку, клиента — оплатить.
   Напоминания, утренний план и «нарушено» дальше работают сами.
3. Отправить клиенту на подтверждение — кнопки «Верно» / «Не так» от бота
   владельца, которому клиент уже писал сам. Это сообщение реальному
   человеку, поэтому оно за рубильником DEAL_PACT_SEND_ENABLED (по
   умолчанию выключен) и только по нажатию владельца.

4. Представитель предлагает сам (offer_from_persona): бот-продавец владельца
   видит, что клиент согласился на конкретные условия, проверяет их по
   правилам владельца (цена не ниже прайса минус максимальная скидка) и
   сразу присылает клиенту «Верно / Не так». Правила владельца здесь и есть
   его подтверждение заранее, поэтому обещания появляются, когда клиент
   нажал «Верно». Нужны оба рубильника: DEAL_PACT_SEND_ENABLED и
   «Договорённости сам» на персоне (pact_autopropose_enabled).

ДАННЫЕ. Договорённость принадлежит этому бизнесу и этому клиенту: она не
сводится с другими бизнесами и не используется для профиля клиента. Текст
клиента — данные, из него берутся только числа, даты и цитата.
"""
from __future__ import annotations

import hashlib
import html
import logging
import re
import secrets
from datetime import date, datetime, timedelta
from typing import Optional

log = logging.getLogger(__name__)

_OWN_SOURCES = ("bot", "relay", "vault")
CALLBACK_PREFIX = "dp:"
_LOOKBACK = 3          # сколько предыдущих сообщений смотреть за условиями
_QUOTE_MAX = 200

_AGREE = re.compile(
    r"(?<![\w-])(возьму|возьм[её]м|беру|бер[её]м|заказываю|закажу|оформляй\w*|оформите|"
    r"договорились|давайте|давай|подтверждаю|согласен|согласна|идёт|идет|по\s+рукам|"
    r"годится|устраивает)(?![\w-])", re.I)
_NEGATE = re.compile(r"(не\s+(?:возьму|беру|буду|надо|нужно|подходит|устраивает|согласен)|"
                     r"передумал|отмен|не\s+получится)", re.I)
# Не сделка, даже со словом согласия: в окне разговора звучит отказ, сожаление
# или условное «если бы». 21.12.2026: «Даже если бы и хотел за 70, не
# получилось бы» → «Жаль, но ок» → «Согласен» стало «Похоже, договорились: 70».
_NOT_A_DEAL = re.compile(r"(?<![\w-])(?:жаль|увы|к\s+сожалению|никак|если\s+бы|"
                         r"не\s+получ\w*|не\s+выйдет|не\s+вышло|не\s+сможем|не\s+могу)(?![\w-])",
                         re.I)
_QTY = re.compile(r"(?<![\d.,])(\d{1,5})\s*(шт\w*|штук\w*|ед\.?|кг|л\b|пач\w*|упак\w*|короб\w*|"
                  r"пар\w*|комплект\w*|порц\w*|бутыл\w*|мешк\w*|ящик\w*)", re.I)
_QTY_X = re.compile(r"(?:x|х|×)\s*(\d{1,4})\b|\b(\d{1,4})\s*(?:x|х|×)(?=\s|$)", re.I)
_NUM = r"\d{1,3}(?:[ \u00a0]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
_CUR = r"(₽|\$|€|₴|руб\w*|р\.|rub|usd\w*|долл\w*|eur|евро|грн|гривен\w*|uah|usdt)"
_UNIT = re.compile(rf"(?<!\w)по\s+({_NUM})\s*(тыс\w*|к\b)?\s*{_CUR}?", re.I)
_TOTAL = re.compile(rf"(?:\bза\b|итого|всего|на\s+сумму|сумма)\s*:?\s*({_NUM})\s*(тыс\w*|к\b)?\s*{_CUR}?",
                    re.I)
_WEEKDAYS = {"понедельник": 0, "вторник": 1, "сред": 2, "четверг": 3, "пятниц": 4,
             "суббот": 5, "воскресень": 6}
_WD = re.compile(r"(?:в|во|к|ко|до|на)\s+(понедельник\w*|вторник\w*|сред[ауые]|четверг\w*|пятниц[ауые]|"
                 r"суббот[ауые]|воскресень[ея])", re.I)
_DMY = re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?(?!\d)")
_IN_DAYS = re.compile(r"через\s+(\d{1,2})\s*(?:дн|день|дня)", re.I)
_CUR_MAP = {"₽": "RUB", "руб": "RUB", "р.": "RUB", "rub": "RUB", "$": "USD", "usd": "USD",
            "долл": "USD", "€": "EUR", "eur": "EUR", "евро": "EUR", "₴": "UAH", "грн": "UAH",
            "гривен": "UAH", "uah": "UAH", "usdt": "USDT"}


# ── Разбор: ЧИСТЫЕ функции ───────────────────────────────────────────────────

def _cents(raw: str, mult: Optional[str]) -> Optional[int]:
    try:
        v = float(re.sub(r"[ \u00a0]", "", raw).replace(",", "."))
    except (TypeError, ValueError):
        return None
    if mult:
        v *= 1000
    c = int(round(v * 100))
    return c if 0 < c < 10 ** 13 else None


def _cur(token: Optional[str]) -> Optional[str]:
    t = (token or "").lower()
    return next((v for k, v in _CUR_MAP.items() if t.startswith(k)), None)


def due_from(text: str, today: date) -> Optional[date]:
    """Срок из фразы: сегодня/завтра/послезавтра, «в пятницу», «20.12», «через 3 дня»."""
    t = (text or "").lower()
    if "послезавтра" in t:
        return today + timedelta(days=2)
    if re.search(r"(?<![\w-])завтра", t):
        return today + timedelta(days=1)
    if re.search(r"(?<![\w-])сегодня", t):
        return today
    m = _IN_DAYS.search(t)
    if m:
        return today + timedelta(days=int(m.group(1)))
    m = _WD.search(t)
    if m:
        wd = next(v for k, v in _WEEKDAYS.items() if m.group(1).lower().startswith(k))
        ahead = (wd - today.weekday()) % 7
        return today + timedelta(days=ahead or 7)
    m = _DMY.search(t)
    if m:
        d, mo = int(m.group(1)), int(m.group(2))
        y = int(m.group(3)) if m.group(3) else today.year
        y = y + 2000 if y < 100 else y
        try:
            got = date(y, mo, d)
        except ValueError:
            return None
        if not m.group(3) and got < today - timedelta(days=30):
            got = date(y + 1, mo, d)
        return got
    return None


def terms(text: str, today: date) -> dict:
    """Условия из одного сообщения: qty, unit_cents, total_cents, currency, due."""
    t = text or ""
    out: dict = {}
    m = _QTY.search(t)
    if m:
        out["qty"] = int(m.group(1))
    else:
        mx = _QTY_X.search(t)
        if mx:
            out["qty"] = int(mx.group(1) or mx.group(2))
    m = _UNIT.search(t)
    if m:
        c = _cents(m.group(1), m.group(2))
        if c:
            out["unit_cents"] = c
            out["currency"] = _cur(m.group(3))
    m = _TOTAL.search(t)
    if m:
        c = _cents(m.group(1), m.group(2))
        # «за 3 штуки» — количество, а не сумма.
        tail = t[m.end(1):m.end(1) + 8].lower()
        if c and not re.match(r"\s*(шт|штук|ед|кг|пач|упак|дн|день|дня|час)", tail):
            out["total_cents"] = c
            out["currency"] = out.get("currency") or _cur(m.group(3))
    d = due_from(t, today)
    if d:
        out["due"] = d
    if out.get("qty") and out.get("unit_cents") and not out.get("total_cents"):
        out["total_cents"] = out["qty"] * out["unit_cents"]
    return {k: v for k, v in out.items() if v is not None}


def _quote(text: str) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    return t if len(t) <= _QUOTE_MAX else t[:_QUOTE_MAX - 1].rstrip() + "…"


def fingerprint(quote: str, at) -> str:
    raw = f"{re.sub(r'[^0-9a-zа-яё]+', ' ', (quote or '').lower()).strip()}|{at or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def detect(msgs: list[dict], today: date) -> list[dict]:
    """Договорённости в переписке, старые сверху.

    Сообщение — договорённость, если в нём слово согласия (без отрицания) и
    вместе с предыдущими до _LOOKBACK сообщениями есть конкретика: цена или
    сумма, либо количество со сроком. Условия ближе к согласию важнее."""
    own = [m for m in msgs or [] if m.get("source") in _OWN_SOURCES
           and m.get("direction") in ("in", "out") and (m.get("text") or "").strip()]
    found = []
    for i, m in enumerate(own):
        text = m["text"]
        if not _AGREE.search(text) or _NEGATE.search(text):
            continue
        merged: dict = {}
        context = own[max(0, i - _LOOKBACK):i + 1]
        if any(_NOT_A_DEAL.search(p["text"]) for p in context):
            continue
        for prev in context:                    # позднее перекрывает раннее
            merged.update(terms(prev["text"], today))
        if merged.get("qty") and merged.get("unit_cents"):
            merged["total_cents"] = merged["qty"] * merged["unit_cents"]
        concrete = merged.get("total_cents") or merged.get("unit_cents") or (
            merged.get("qty") and merged.get("due"))
        if not concrete:
            continue
        offer = next((p for p in reversed(context[:-1]) if terms(p["text"], today)), None)
        q = _quote(text) if offer is None else _quote(offer["text"]) + " → " + _quote(text)
        found.append({**merged, "quote": q[:_QUOTE_MAX * 2 + 3], "at": m.get("at"),
                      "who": "client" if m.get("direction") == "in" else "us",
                      "fingerprint": fingerprint(text, m.get("at")),
                      "fp_text": fingerprint(text, None)})
    return found


def _money(cents: Optional[int], cur: Optional[str]) -> str:
    if not cents:
        return ""
    v = cents / 100
    s = f"{v:,.0f}".replace(",", " ") if v == int(v) else f"{v:,.2f}".replace(",", " ")
    return s + (" " + cur if cur else "")


def summary(p: dict) -> str:
    """«3 шт × 50 USD = 150 USD, к 20.12». ЧИСТАЯ."""
    parts = []
    if p.get("qty") and p.get("unit_cents"):
        parts.append(f"{p['qty']} шт × {_money(p['unit_cents'], p.get('currency'))}")
    elif p.get("qty"):
        parts.append(f"{p['qty']} шт")
    elif p.get("unit_cents"):
        parts.append("по " + _money(p["unit_cents"], p.get("currency")))
    if p.get("total_cents"):
        parts.append(("= " if parts else "") + _money(p["total_cents"], p.get("currency")))
    due = p.get("due") or p.get("due_date")
    if due:
        d = due if isinstance(due, date) else date.fromisoformat(str(due)[:10])
        parts.append(f"к {d.strftime('%d.%m')}")
    return " ".join(parts).strip()


def within_rules(p: dict, product: Optional[dict], max_pct) -> tuple[bool, str]:
    """Можно ли представителю самому предложить эти условия. ЧИСТАЯ.

    Правило владельца: цена за единицу не ниже прайса минус максимальная
    скидка персоны. Без названной цены — по прайсу, проверять нечего."""
    unit = p.get("unit_cents")
    if not unit and p.get("total_cents") and p.get("qty"):
        unit = int(p["total_cents"]) // int(p["qty"])
    if not unit:
        if p.get("total_cents"):
            return False, "сумма без количества — проверить по прайсу нельзя"
        return True, "без цены: по прайсу"
    if not product or int(product.get("price_cents") or 0) <= 0:
        return False, "товар не найден в прайсе"
    cur = (product.get("currency") or "").upper()
    if p.get("currency") and cur and p["currency"] != cur:
        return False, "другая валюта"
    from services.blind_price import floor_cents
    floor = floor_cents(product["price_cents"], max_pct) or int(product["price_cents"])
    if int(unit) < floor:
        return False, "ниже минимума владельца"
    return True, "в рамках правил"


def history_msgs(history) -> list[dict]:
    """История диалога продавца → сообщения для detect. ЧИСТАЯ."""
    import json
    if isinstance(history, str):
        try:
            history = json.loads(history)
        except ValueError:
            history = []
    return [{"source": "bot", "direction": "in" if t.get("role") == "user" else "out",
             "text": t.get("content") or "", "at": None}
            for t in (history or []) if t.get("role") in ("user", "assistant")]


def client_text(p: dict, word: Optional[str] = None) -> str:
    """Сообщение клиенту на подтверждение (HTML). ЧИСТАЯ.

    word — строка репутации продавца (services/pact_reputation.client_line)."""
    return ("Фиксирую нашу договорённость, чтобы ничего не потерялось:\n"
            f"<b>{html.escape(summary(p))}</b>\n"
            f"<i>«{html.escape((p.get('quote') or '')[:200])}»</i>\n\n"
            + (f"{html.escape(word)}\n\n" if word else "")
            + "Всё верно?")


async def _word(pool, owner_id: int) -> Optional[str]:
    from services import pact_reputation
    return pact_reputation.client_line(await pact_reputation.safe_for_owner(pool, int(owner_id)))


def client_markup(token: str) -> dict:
    return {"inline_keyboard": [[
        {"text": "✅ Верно", "callback_data": f"{CALLBACK_PREFIX}{token}:y"},
        {"text": "✏️ Не так", "callback_data": f"{CALLBACK_PREFIX}{token}:n"}]]}


def send_enabled() -> bool:
    """Рубильник отправки клиенту: по умолчанию выключен; включает админ в мини-аппе."""
    from services import platform_switches
    return platform_switches.on("DEAL_PACT_SEND_ENABLED")


# ── База ─────────────────────────────────────────────────────────────────────

_FIELDS = ("id, quote, quote_at, who, qty, unit_cents, total_cents, currency, due_date, "
           "status, owner_confirmed_at, client_confirmed_at, sent_at")


def view(r: dict) -> dict:
    d = dict(r)
    for k in ("quote_at", "owner_confirmed_at", "client_confirmed_at", "sent_at"):
        if d.get(k) is not None and hasattr(d[k], "isoformat"):
            d[k] = d[k].isoformat()
    if d.get("due_date") is not None:
        d["due_date"] = str(d["due_date"])[:10]
    d["summary"] = summary(d)
    return d


async def sync_contact(pool, owner_id: int, contact_id: str, *, today: Optional[date] = None) -> None:
    """Найти новые договорённости в переписке клиента и записать предложенными."""
    tg = await pool.fetchval(
        "SELECT telegram_user_id FROM unified_contacts WHERE id = $1::uuid AND owner_id = $2",
        str(contact_id), int(owner_id))
    if not tg:
        return
    from services import unified_inbox
    from services.crm_promises import owner_tz
    tz = await owner_tz(pool, int(owner_id))
    today = today or datetime.now(tz).date()
    thread = await unified_inbox.get_thread(pool, int(owner_id), int(tg), limit=80)
    msgs = thread.get("messages") or []
    for p in detect(msgs, today)[-5:]:
        at = p.get("at")
        try:
            at_v = datetime.fromisoformat(str(at).replace("Z", "+00:00")) if at else None
        except ValueError:
            at_v = None
        src = next((m.get("source") for m in msgs if m.get("at") == at), None) or "vault"
        await pool.execute(
            "INSERT INTO deal_pacts (owner_id, contact_id, peer_user_id, source, quote, quote_at, who, "
            "qty, unit_cents, total_cents, currency, due_date, token, fingerprint) "
            "SELECT $1, $2::uuid, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14 "
            # Уже предложена представителем из диалога (fingerprint без времени).
            "WHERE NOT EXISTS (SELECT 1 FROM deal_pacts WHERE owner_id = $1 AND contact_id = $2::uuid "
            "AND fingerprint = $15) "
            "ON CONFLICT (owner_id, contact_id, fingerprint) DO NOTHING",
            int(owner_id), str(contact_id), int(tg), src if src in _OWN_SOURCES else "vault",
            p["quote"], at_v, p["who"], p.get("qty"), p.get("unit_cents"), p.get("total_cents"),
            p.get("currency"), p.get("due"), secrets.token_urlsafe(9), p["fingerprint"],
            p.get("fp_text") or "")


async def for_contact(pool, owner_id: int, contact_id: str) -> list[dict]:
    """Договорённости клиента для карточки: открытые и за 30 дней."""
    try:
        await sync_contact(pool, owner_id, contact_id)
    except Exception:
        log.warning("deal_pacts: разбор переписки не удался owner=%s", owner_id, exc_info=True)
    rows = await pool.fetch(
        f"SELECT {_FIELDS} FROM deal_pacts WHERE owner_id = $1 AND contact_id = $2::uuid "
        "AND status <> 'dismissed' AND (status IN ('proposed','confirmed','sent') "
        "OR updated_at > NOW() - INTERVAL '30 days') ORDER BY quote_at DESC NULLS LAST, id DESC LIMIT 10",
        int(owner_id), str(contact_id))
    return [view(dict(r)) for r in rows]


async def _pact(pool, owner_id: int, contact_id: str, pact_id: int) -> Optional[dict]:
    r = await pool.fetchrow(
        "SELECT * FROM deal_pacts WHERE id = $1 AND owner_id = $2 AND contact_id = $3::uuid",
        int(pact_id), int(owner_id), str(contact_id))
    return dict(r) if r else None


async def _make_promises(pool, p: dict) -> None:
    """Договорённость → обещания: наше выполнить к сроку, клиента оплатить."""
    from services import crm_promises
    owner_id, contact_id = int(p["owner_id"]), str(p["contact_id"])
    tz = await crm_promises.owner_tz(pool, owner_id)
    due_at = None
    if p.get("due_date"):
        due_at, _ = crm_promises.parse_due(str(p["due_date"])[:10], tz)
    us_id = await crm_promises.add(pool, owner_id, contact_id, "us",
                                   f"Выполнить договорённость: {summary(p)}", due_at,
                                   quote=p.get("quote"))
    if us_id and p.get("id"):
        # По этому обещанию считается «слово держит» (services/pact_reputation).
        await pool.execute("UPDATE deal_pacts SET us_promise_id = $2 WHERE id = $1",
                           int(p["id"]), int(us_id))
    if p.get("total_cents"):
        await crm_promises.add(pool, owner_id, contact_id, "client",
                               f"Оплатить {_money(p['total_cents'], p.get('currency'))}",
                               due_at, quote=p.get("quote"))


async def confirm(pool, owner_id: int, contact_id: str, pact_id: int) -> Optional[dict]:
    """Владелец фиксирует договорённость → обещания с напоминаниями."""
    p = await _pact(pool, owner_id, contact_id, pact_id)
    if not p:
        return None
    done = await pool.fetchval(
        "UPDATE deal_pacts SET status = 'confirmed', owner_confirmed_at = NOW(), updated_at = NOW() "
        "WHERE id = $1 AND owner_id = $2 AND status = 'proposed' RETURNING id", int(pact_id), int(owner_id))
    if done:
        await _make_promises(pool, p)
    r = await _pact(pool, owner_id, contact_id, pact_id)
    return view(r) if r else None


async def dismiss(pool, owner_id: int, contact_id: str, pact_id: int) -> bool:
    return bool(await pool.fetchval(
        "UPDATE deal_pacts SET status = 'dismissed', updated_at = NOW() "
        "WHERE id = $1 AND owner_id = $2 AND contact_id = $3::uuid AND status = 'proposed' RETURNING id",
        int(pact_id), int(owner_id), str(contact_id)))


_BOT_SQL = """
SELECT x.bot_id FROM (
    SELECT d.bot_id, d.last_at AS at FROM bot_sales_dialogs d
      JOIN managed_bots b ON b.bot_id = d.bot_id AND b.added_by = $1
     WHERE d.customer_chat_id = $2
    UNION ALL
    SELECT s.bot_id, s.last_activity AS at FROM relay_sessions s
      JOIN managed_bots b ON b.bot_id = s.bot_id AND b.added_by = $1
     WHERE s.user_id = $2) x
 ORDER BY x.at DESC NULLS LAST LIMIT 1
"""


async def send_to_client(pool, http, owner_id: int, contact_id: str, pact_id: int) -> dict:
    """Кнопки «Верно / Не так» клиенту от бота, которому он писал сам.

    Только по нажатию владельца и только при включённом рубильнике."""
    from database import db
    from services import bot_api

    if not send_enabled():
        raise PermissionError("Отправка клиенту пока выключена")
    p = await _pact(pool, owner_id, contact_id, pact_id)
    if not p or p["status"] != "confirmed":
        raise ValueError("Сначала зафиксируйте договорённость")
    bot_id = await pool.fetchval(_BOT_SQL, int(owner_id), int(p["peer_user_id"] or 0))
    if not bot_id:
        raise ValueError("Клиент не писал вашим ботам: написать ему нечем")
    b = await db.get_bot(pool, int(bot_id), int(owner_id))
    token = (b or {}).get("token")
    if not token:
        raise ValueError("Бот недоступен")
    # Отметка до отправки: второе нажатие не пошлёт второе сообщение.
    claimed = await pool.fetchval(
        "UPDATE deal_pacts SET status = 'sent', sent_at = NOW(), sent_bot_id = $3, updated_at = NOW() "
        "WHERE id = $1 AND owner_id = $2 AND status = 'confirmed' RETURNING id",
        int(pact_id), int(owner_id), int(bot_id))
    if not claimed:
        raise ValueError("Уже отправлено")
    ok, _ = await bot_api.send_message(http, token, int(p["peer_user_id"]),
                                       client_text(p, await _word(pool, owner_id)),
                                       reply_markup=client_markup(p["token"]))
    if not ok:
        await pool.execute("UPDATE deal_pacts SET status = 'confirmed', sent_at = NULL, "
                           "updated_at = NOW() WHERE id = $1", int(pact_id))
        raise ValueError("Telegram не принял сообщение")
    return view(await _pact(pool, owner_id, contact_id, pact_id))


async def on_client_button(pool, http, token: str, bot_id: int, chat_id: int, data: str) -> None:
    """Клиент нажал «Верно» / «Не так» под сообщением бота владельца."""
    from services import bot_api, sales_desk

    m = re.match(rf"^{re.escape(CALLBACK_PREFIX)}([\w-]{{6,20}}):([yn])$", data or "")
    if not m:
        return
    ok = m.group(2) == "y"
    # Нажать может только тот клиент, кому ушло, и только под этим ботом.
    row = await pool.fetchrow(
        "UPDATE deal_pacts SET status = $4, client_confirmed_at = NOW(), updated_at = NOW() "
        "WHERE token = $1 AND sent_bot_id = $2 AND peer_user_id = $3 AND status = 'sent' "
        "RETURNING *", m.group(1), int(bot_id), int(chat_id), "agreed" if ok else "declined")
    if not row:
        return
    p = dict(row)
    if ok and p.get("owner_confirmed_at") is None:
        # Предложил представитель по правилам владельца: обещания — сейчас.
        try:
            await _make_promises(pool, p)
        except Exception:
            log.warning("deal_pacts: обещания не созданы pact=%s", p.get("id"), exc_info=True)
    reply = ("✅ Отлично, договорённость зафиксирована с обеих сторон." if ok
             else "Понял, передаю менеджеру — он уточнит детали.")
    await bot_api.send_message(http, token, int(chat_id), reply)
    if ok:
        # Один раз: «Сохранить мои данные» (services/client_profile), если владелец включил.
        try:
            from services import client_profile
            await client_profile.offer_after_deal(pool, http, token, int(bot_id), int(chat_id))
        except Exception:
            log.warning("deal_pacts: предложение профиля не ушло bot=%s", bot_id, exc_info=True)
    await sales_desk.notify_staff(
        pool, http, owner_id=int(p["owner_id"]), bot_id=int(bot_id), chat_id=int(chat_id),
        kind="pact" if ok else "message",
        summary=("Клиент подтвердил: " if ok else "Клиент пишет, что не так: ") + summary(p))


async def offer_from_persona(pool, http, token: str, bot_id: int, owner_id: int,
                             chat_id: int, persona: Optional[dict]) -> Optional[dict]:
    """Представитель сам присылает клиенту условия на подтверждение.

    Только когда клиент последним сообщением согласился на конкретные
    условия, они в рамках правил владельца, и включены оба рубильника.
    Одна договорённость — одно сообщение (уникальный fingerprint)."""
    from services import bot_api
    from services.blind_price import pick_product
    from services.bot_sales_persona import list_products
    from services.crm_promises import owner_tz

    if not persona or not persona.get("pact_autopropose_enabled") or not send_enabled():
        return None
    hist = await pool.fetchval(
        "SELECT history FROM bot_sales_dialogs WHERE bot_id = $1 AND customer_chat_id = $2",
        int(bot_id), int(chat_id))
    msgs = history_msgs(hist)
    last_in = next((m for m in reversed(msgs) if m["direction"] == "in"), None)
    if not last_in:
        return None
    today = datetime.now(await owner_tz(pool, int(owner_id))).date()
    found = [p for p in detect(msgs, today)
             if p["who"] == "client" and p["fp_text"] == fingerprint(last_in["text"], None)]
    if not found:
        return None
    p = found[-1]
    texts = [m["text"] for m in msgs[-(_LOOKBACK + 1) * 2:]]
    product = pick_product(texts, await list_products(pool, int(persona["id"]), active_only=True))
    ok, why = within_rules(p, product, persona.get("discount_max_percent"))
    if not ok:
        log.info("deal_pacts: представитель не предлагает owner=%s: %s", owner_id, why)
        return None
    contact_id = await pool.fetchval(
        "SELECT id FROM unified_contacts WHERE owner_id = $1 AND telegram_user_id = $2 "
        "ORDER BY id LIMIT 1", int(owner_id), int(chat_id))
    if not contact_id:
        return None
    row = await pool.fetchrow(
        "INSERT INTO deal_pacts (owner_id, contact_id, peer_user_id, source, quote, who, qty, "
        "unit_cents, total_cents, currency, due_date, token, fingerprint, status, sent_at, sent_bot_id) "
        "VALUES ($1, $2::uuid, $3, 'bot', $4, 'client', $5, $6, $7, $8, $9, $10, $11, 'sent', NOW(), $12) "
        "ON CONFLICT (owner_id, contact_id, fingerprint) DO NOTHING RETURNING *",
        int(owner_id), str(contact_id), int(chat_id), p["quote"], p.get("qty"), p.get("unit_cents"),
        p.get("total_cents"), p.get("currency") or ((product or {}).get("currency") or None),
        p.get("due"), secrets.token_urlsafe(9), p["fp_text"], int(bot_id))
    if not row:
        return None
    pact = dict(row)
    sent, _ = await bot_api.send_message(http, token, int(chat_id),
                                         client_text(pact, await _word(pool, owner_id)),
                                         reply_markup=client_markup(pact["token"]))
    if not sent:
        # Не ушло — владелец увидит её в карточке как обычную и решит сам.
        await pool.execute("UPDATE deal_pacts SET status = 'proposed', sent_at = NULL, "
                           "sent_bot_id = NULL, updated_at = NOW() WHERE id = $1", int(pact["id"]))
        return None
    return view(pact)
