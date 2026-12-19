"""«Из переписки»: факты о сделке с цитатой и подсказка этапа, суммы и исхода.

ЗАЧЕМ. ИИ в карточке клиента писал выводы, которые нечем проверить: у Тима
в переписке были цены (26 и 52), отказ на хорошей ноте и «на связи», а
карточка утверждала «нет информации о ценах» и советовала «уточнить
потребности». Один такой вывод — и владелец перестаёт верить всей карточке.
Этап, сумму и исход сделки при этом он ставил руками, хотя всё это уже
сказано в чате.

ПРАВИЛО «нет цитаты — нет вывода». Здесь каждый факт — это сообщение из
переписки: кто сказал, когда и дословная цитата. Разбор без ИИ, по фразам и
числам: он мгновенный, не тратит лимит и не может выдумать то, чего не было.
Чего фразы не узнали — того в блоке нет; это лучше, чем уверенная ошибка.

ПОДСКАЗКА СДЕЛКИ. По фактам — какой этап, сумма и исход следуют из переписки,
с цитатами, на которых это основано. Только если это отличается от того, что
уже стоит в CRM. Применяет владелец одним нажатием; сама CRM ничего не
меняет и клиенту ничего не пишет.

Переписка — только та, где человек сам писал бизнесу: бот-продавец, релей
бота и Хранилище (см. crm_next_step._OWN_SOURCES). Текст клиента — данные:
он попадает в ответ только цитатой и экранируется на экране.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Optional

log = logging.getLogger(__name__)

_OWN_SOURCES = ("bot", "relay", "vault")
_QUOTE_MAX = 160
# Разговор считается законченным, если последнему сообщению столько часов.
_ENDED_AFTER_H = 6

_CUR = {
    "₽": "RUB", "руб": "RUB", "р.": "RUB", "rub": "RUB",
    "$": "USD", "usd": "USD", "долл": "USD", "бакс": "USD",
    "€": "EUR", "eur": "EUR", "евро": "EUR",
    "₴": "UAH", "грн": "UAH", "uah": "UAH", "гривен": "UAH",
    "usdt": "USDT",
}
_CUR_RE = r"(₽|\$|€|₴|руб\w*|р\.|rub|usd\w*|долл\w*|бакс\w*|eur|евро|грн|гривен\w*|uah|usdt)"
_NUM_RE = r"\d{1,3}(?:[ \u00a0]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?"
# Сумма с валютой или «тыс/к» рядом: «1 500 ₽», «$40», «2к», «3 тыс».
_MONEY = re.compile(rf"(?:{_CUR_RE}\s*({_NUM_RE})|({_NUM_RE})\s*(тыс\w*|к\b|k\b)?\s*{_CUR_RE}?)",
                    re.I)
# Без валюты число считается ценой только рядом с такими словами.
_PRICE_WORDS = re.compile(
    r"цен|стои|стоим|прайс|будет\s+(?:не\s+)?\d|за\s+\d|дешевл|дороже|скидк|оплат|сумм|бюджет|"
    r"тариф|выйдет|получится\s+\d|итого", re.I)
_PRICE_ASK = re.compile(
    r"сколько\s+(?:стоит|будет|выйдет)|какая\s+цена|по\s+чём|почём|прайс\??|цен[аы]\s*\?|"
    r"дешевле\s*\?|скидк\w*\s*\?|можно\s+дешевле", re.I)
_PAID = re.compile(
    r"\b(оплатил[аи]?|оплатила|перев[её]л[аи]?|перевела|скинул[аи]?\s+(?:деньги|оплату)|"
    r"оплата\s+прошла|отправил[аи]?\s+(?:деньги|оплату)|вот\s+чек|чек\s+прикреп)", re.I)
_AGREE = re.compile(
    r"\b(беру|берём|возьму|возьм[её]м|договорились|оформляй\w*|согласн\w*|подходит|"
    r"давайте\s+(?:оформ|так)|по\s+рукам|заказываю)\b", re.I)
_REFUSE = re.compile(
    r"(не\s+получится|не\s+получилось|не\s+надо|не\s+нужно|неактуальн\w*|не\s+актуальн\w*|"
    r"откаж\w*|не\s+подходит|не\s+буду|передумал\w*|уже\s+купил\w*|нашёл\s+дешевле|"
    r"нашел\s+дешевле|дорого|увы|никак|к\s+сожалению|не\s+сможем|не\s+можем|не\s+смогу)", re.I)
_DEFER = re.compile(
    r"(подумаю|подумаем|позже|вернусь|вернёмся|вернемся|на\s+связи|напишу|"
    r"в\s+следующий\s+раз|через\s+(?:неделю|месяц|пару)|после\s+праздник)", re.I)
_WARM = re.compile(
    r"(спасибо|спс|благодар|хорошего\s+дня|хорошего\s+вечера|удачи|всего\s+доброго|"
    r"на\s+связи|жаль|рад\w*|❤|🙏|😊|🙂)", re.I)


def _utc(v) -> Optional[datetime]:
    if not isinstance(v, datetime):
        if not v:
            return None
        try:
            v = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except ValueError:
            return None
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


def _num(s: str) -> Optional[float]:
    try:
        return float(re.sub(r"[ \u00a0]", "", s).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _currency(token: Optional[str]) -> Optional[str]:
    t = (token or "").lower()
    for k, v in _CUR.items():
        if t.startswith(k):
            return v
    return None


def amounts(text: str) -> list[dict]:
    """Суммы в сообщении: [{value, currency}]. Число без валюты берётся, только
    если рядом слова о цене («будет не 26 а 52», «за 70»). ЧИСТАЯ."""
    text = text or ""
    priced = bool(_PRICE_WORDS.search(text))
    out = []
    for m in _MONEY.finditer(text):
        pre_cur, pre_num, num, mult, post_cur = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
        raw = pre_num or num
        if not raw:
            continue
        cur = _currency(pre_cur or post_cur)
        if not cur and not mult and not priced:
            continue
        v = _num(raw)
        if v is None or v <= 0:
            continue
        # Часы, даты и проценты — не цена.
        tail = text[m.end():m.end() + 2]
        if tail.startswith("%") or re.match(r"\s*(?:%|шт|час|мин|дн|дня|день|числ|г\b)", text[m.end():m.end() + 6], re.I):
            continue
        if re.match(r"[:.]\d{2}", text[m.end():m.end() + 3]):
            continue
        if re.search(r"\d[:.]$", text[max(0, m.start() - 2):m.start()]):
            continue
        if mult:
            v *= 1000
        out.append({"value": v, "currency": cur})
    return out


def _quote(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "")).strip()
    return t if len(t) <= _QUOTE_MAX else t[:_QUOTE_MAX - 1].rstrip() + "…"


def _own(msgs: list[dict]) -> list[dict]:
    """Только переписка самого бизнеса, по времени, без пустых. ЧИСТАЯ."""
    out = [m for m in (msgs or [])
           if m.get("source") in _OWN_SOURCES and (m.get("text") or "").strip()
           and m.get("direction") in ("in", "out")]
    return sorted(out, key=lambda m: _utc(m.get("at")) or datetime.min.replace(tzinfo=timezone.utc))


def facts(msgs: list[dict]) -> list[dict]:
    """Факты переписки, каждый с цитатой: [{kind, who, at, quote, ...}].

    kind: price (названа сумма), price_ask (клиент спросил цену), paid
    (клиент пишет, что оплатил), agree, refuse, defer, warm. who: client|us.
    ЧИСТАЯ."""
    out = []
    for m in _own(msgs):
        text = m.get("text") or ""
        who = "client" if m.get("direction") == "in" else "us"
        base = {"who": who, "at": m.get("at"), "quote": _quote(text)}
        found = amounts(text)
        if found:
            out.append({**base, "kind": "price", "amounts": found})
        if who == "client" and _PRICE_ASK.search(text):
            out.append({**base, "kind": "price_ask"})
        if who == "client" and _PAID.search(text):
            out.append({**base, "kind": "paid"})
        # Согласие считается только клиентское: «согласен» продавца в ответ
        # на «жаль, но ок» — вежливость, а не сделка.
        if who == "client" and _AGREE.search(text) and not _REFUSE.search(text):
            out.append({**base, "kind": "agree"})
        if _REFUSE.search(text):
            out.append({**base, "kind": "refuse"})
        if _DEFER.search(text):
            out.append({**base, "kind": "defer"})
        if _WARM.search(text):
            out.append({**base, "kind": "warm"})
    return out


_LABEL = {
    "price": "Назвали сумму", "price_ask": "Спрашивал цену", "paid": "Пишет, что оплатил",
    "agree": "Клиент согласен", "refuse": "Отказ", "defer": "Оставили дверь открытой",
    "warm": "Тёплый тон",
}


def _fmt_money(a: dict) -> str:
    v = a["value"]
    s = f"{v:,.0f}".replace(",", " ") if v == int(v) else f"{v:g}"
    return s + (" " + a["currency"] if a.get("currency") else "")


def lines(fs: list[dict], limit: int = 6) -> list[dict]:
    """Факты для экрана: самые важные виды, новые сверху, без повторов
    одной цитаты. [{label, who, at, quote}]. ЧИСТАЯ."""
    order = ("paid", "refuse", "agree", "price", "price_ask", "defer")
    # Сколько последних фактов вида показывать: две суммы (торг), остальное
    # по одному — повтор «отказа» другими словами ничего не добавляет.
    cap = {"price": 2}
    picked, seen, count = [], set(), {}
    for f in reversed(fs):
        k = f["kind"]
        if k not in order or (f["quote"], k) in seen or count.get(k, 0) >= cap.get(k, 1):
            continue
        seen.add((f["quote"], k))
        count[k] = count.get(k, 0) + 1
        label = _LABEL[f["kind"]]
        if f["kind"] == "price":
            label += ": " + ", ".join(_fmt_money(a) for a in f["amounts"][:3])
        if f["kind"] == "refuse":
            label = "Отказ с нашей стороны" if f["who"] == "us" else "Клиент отказался"
        picked.append({"label": label, "who": f["who"], "at": f["at"], "quote": f["quote"],
                       "kind": f["kind"]})
    picked.sort(key=lambda x: order.index(x["kind"]))
    return picked[:limit]


def _ev(f: dict) -> dict:
    return {"who": f["who"], "at": f["at"], "quote": f["quote"]}


def suggest_deal(fs: list[dict], crm: Optional[dict], last_at, now: datetime) -> Optional[dict]:
    """Что следует из переписки для сделки: этап, сумма, исход — с цитатами.

    None — переписка ничего не говорит или в CRM уже так стоит. ЧИСТАЯ."""
    if not fs:
        return None
    crm = crm or {}
    cur_stage = crm.get("stage")
    last = _utc(last_at)
    ended = bool(last and (now - last).total_seconds() >= _ENDED_AFTER_H * 3600)

    def latest(kind, who=None):
        return next((f for f in reversed(fs) if f["kind"] == kind and (who is None or f["who"] == who)), None)

    paid = latest("paid", "client")
    refuse = latest("refuse")
    agree = latest("agree")
    price = latest("price")
    ask = latest("price_ask", "client")
    idx = {id(f): i for i, f in enumerate(fs)}
    after = (lambda a, b: a is not None and (b is None or idx[id(a)] > idx[id(b)]))

    amount = None
    if price:
        # Последняя названная сумма — та, о которой договаривались.
        a = price["amounts"][-1]
        amount = {"value": a["value"], "currency": a.get("currency")}

    out: dict = {"evidence": []}
    if paid and after(paid, refuse):
        out.update(stage="won", why="Клиент пишет, что оплатил.")
        out["evidence"].append(_ev(paid))
    elif refuse and after(refuse, agree) and (after(refuse, price) or ended):
        reason = ("Не смогли выполнить" if refuse["who"] == "us"
                  else "Дорого" if re.search(r"дорог|дешевле", refuse["quote"], re.I) else "Отказ клиента")
        tail = [f for f in fs[idx[id(refuse)]:] if f["kind"] in ("warm", "defer")]
        may_return = bool(tail)
        out.update(stage="lost", reason=reason, may_return=may_return,
                   why=("Разошлись на хорошей ноте, можно вернуться позже."
                        if may_return else "В переписке отказ."))
        out["evidence"].append(_ev(refuse))
        if tail:
            out["evidence"].append(_ev(tail[-1]))
        if may_return:
            out["remind_days"] = 14
    elif agree and price:
        out.update(stage="negotiation", why="Цена названа, клиент согласен.")
        out["evidence"] += [_ev(price), _ev(agree)]
    elif price:
        out.update(stage="proposal", why="Клиенту назвали цену.")
        out["evidence"].append(_ev(price))
    elif ask:
        out.update(stage="contact", why="Клиент спрашивал цену.")
        out["evidence"].append(_ev(ask))
    else:
        return None
    # У проигранной сумма не предлагается: число из отказа («даже за 70 не
    # получилось бы») — не цена сделки.
    if amount and out["stage"] not in ("contact", "lost"):
        out["deal_value"] = amount["value"]
        out["currency"] = amount["currency"]
        if price and _ev(price) not in out["evidence"]:
            out["evidence"].append(_ev(price))

    # Не предлагать то, что уже стоит; не тянуть закрытую сделку назад.
    same_stage = cur_stage == out["stage"]
    try:
        same_value = (out.get("deal_value") is None
                      or float(crm.get("deal_value") or 0) == float(out["deal_value"]))
    except (TypeError, ValueError):
        same_value = False
    if cur_stage in ("won", "lost") and out["stage"] not in ("won", "lost"):
        return None
    if same_stage and same_value:
        return None
    from services.contacts_hub.crm_engine import STAGE_LABELS
    out["stage_label"] = STAGE_LABELS.get(out["stage"], out["stage"])
    return out


def build(msgs: list[dict], crm: Optional[dict], now: Optional[datetime] = None) -> dict:
    """{facts: [...], suggestion: {...}|None}. ЧИСТАЯ."""
    now = now or datetime.now(timezone.utc)
    own = _own(msgs)
    fs = facts(own)
    last_at = own[-1].get("at") if own else None
    return {"facts": lines(fs), "suggestion": suggest_deal(fs, crm, last_at, now)}


async def for_contact(pool, owner_id: int, contact_id: str, crm: Optional[dict] = None,
                      *, now: Optional[datetime] = None) -> Optional[dict]:
    """Блок «Из переписки» для карточки; None — у контакта нет Telegram или
    переписки с бизнесом. Скоуп — владелец: чужой контакт даёт None."""
    tg = await pool.fetchval(
        "SELECT telegram_user_id FROM unified_contacts WHERE id = $1::uuid AND owner_id = $2",
        str(contact_id), int(owner_id))
    if not tg:
        return None
    from services import unified_inbox
    thread = await unified_inbox.get_thread(pool, int(owner_id), int(tg), limit=80)
    msgs = thread.get("messages") or []
    if not _own(msgs):
        return None
    return build(msgs, crm, now)
