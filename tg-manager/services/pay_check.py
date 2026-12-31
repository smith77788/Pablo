"""«Проверь перед оплатой» и «Помоги выбрать»: польза покупателю без единого нашего продавца.

ЗАЧЕМ. Почти каждый покупал в Telegram у незнакомого человека и переводил деньги
наугад. Бот принимает любое чужое объявление, пост или @имя и за секунды отвечает,
что в нём настораживает, что говорит в пользу продавца и что спросить до перевода.
Несколько объявлений подряд он сравнивает между собой.

ОТКУДА ФАКТЫ. Текст объявления, открытые страницы t.me (возраст канала, молчание,
просмотры на фоне подписчиков, пометка Telegram о жалобах) и примерный возраст
аккаунта по его номеру. Без ИИ и без подключённых аккаунтов.

ПРАВИЛА.
* Бот называет признаки, а не выносит приговор: слова «мошенник» в ответе нет.
* Чистая проверка не гарантия, и это сказано в каждом ответе.
* Чего не удалось проверить, то так и названо: пустота не выдаётся за «всё хорошо».
* Проверенное нигде не хранится: сравнение живёт в текущем разговоре.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import statistics
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import quote, urlsplit

log = logging.getLogger(__name__)

CALLBACK_PREFIX = "pc:"
START = "check"
MAX_OFFERS = 6
COPY_LIMIT = 256          # столько символов вмещает кнопка «Скопировать»
_NAME = r"[A-Za-z][A-Za-z0-9_]{3,31}"

# (важность, что ищем, что сказать). red — остановиться, yellow — уточнить.
_FLAGS = (
    ("red", r"\bcv[vc]2?\b|код\w*\s+(?:из\s+)?(?:смс|sms)|код\s+подтвержден|данные\s+(?:вашей\s+)?карты|фото\s+(?:паспорта|карты)",
     "Просят код из СМС, данные карты или паспорт. Продавцу они не нужны никогда"),
    ("red", r"гарантирован\w+\s+(?:доход|прибыл|заработ)|удво(?:им|ю|ить|ение)|\d+\s*%\s*(?:в|за)\s+(?:день|сутки|неделю)",
     "Обещают гарантированный доход. Так зовут в пирамиды"),
    ("yellow", r"100\s*%?\s*предоплат|полн\w+\s+предоплат|предоплат|оплата\s+вперед|деньги\s+вперед",
     "Просят деньги вперёд: если товар не придёт, вернуть их почти невозможно"),
    ("yellow", r"перев(?:од|ести|одом)\w*\s+на\s+карту|на\s+карту\s+(?:сбер|тинь|т-банк|физ)",
     "Оплата переводом на карту: банк такой перевод обычно не возвращает"),
    ("yellow", r"\busdt\b|\btrc-?20\b|биткоин|\bbtc\b|криптовалют|оплата\s+криптой",
     "Оплата криптовалютой: такой перевод нельзя отменить"),
    ("yellow", r"только\s+(?:сегодня|до\s+конца)|успей|торопи|последн\w+\s+(?:шт|экз|мест|штук)|осталось\s+\d+\s+(?:мест|шт)|срочно",
     "Торопят с решением. Спешка мешает проверить продавца"),
    ("yellow", r"встреч\w*\s+(?:не|нет|невозмож)|без\s+встреч|не\s+встреча|(?:видео|созвон)\w*\s+(?:не\s|нет)",
     "Отказываются от встречи или созвона"),
    ("yellow", r"(?:(?:наш|сво|мо[йег])\w*|через)\s+гарант(?:а|ом|у)?\b",
     "Предлагают своего гаранта. Подставной гарант встречается часто, выбирайте его сами"),
)
_GOOD = (
    ("later", r"оплат\w*\s+(?:при|после)\s+получени|налож\w+\s+плат|безопасн\w+\s+сделк|(?:авито|avito)\s*доставк|после\s+примерки",
     "Можно заплатить при получении или через безопасную сделку"),
    ("return", r"возврат\w*\s+(?:в\s+течение|\d+|денег|товара)|обмен\s+и\s+возврат|вернем\s+деньги",
     "Обещают возврат"),
    ("meet", r"самовывоз|можно\s+(?:посмотреть|приехать|забрать)|адрес\s*(?:магазина|:)|шоу-?рум",
     "Можно приехать и посмотреть"),
)
_DELIVERY = re.compile(r"достав|отправ(?:ка|им|лю|ляем)|сдэк|cdek|почт(?:а|ой)", re.I)
_SHORT = {"bit.ly", "clck.ru", "tinyurl.com", "goo.su", "is.gd", "cutt.ly", "vk.cc", "t.co", "u.to"}
# Чужой адрес с именем известной площадки — обычный вид поддельной страницы оплаты.
_BRANDS = {
    "avito": ("avito.ru",), "cdek": ("cdek.ru", "cdek.kz", "cdek.by"), "sdek": (), "ozon": ("ozon.ru", "ozon.kz", "ozon.by"),
    "wildberries": ("wildberries.ru", "wildberries.by", "wildberries.kz"), "youla": ("youla.ru",), "sberbank": ("sberbank.ru", "sberbank.com"),
    "telegram": ("telegram.org", "telegram.me", "telegram.dog"), "pochta": ("pochta.ru",), "olx": ("olx.ua", "olx.kz", "olx.pl", "olx.uz"),
}
_SCAM_LABEL = re.compile(r"reported this \w+ as (?:a )?(?:scam|fake)|(?:аккаунт|канал|групп\w+|бот)\w*[^.<]{0,60}(?:мошенническ|поддельн)", re.I)


def _norm(text: str) -> str:
    return (text or "").replace("ё", "е").replace("Ё", "Е")


def names_in(text: str) -> list[str]:
    """@имена и ссылки t.me в тексте, без повторов. ЧИСТАЯ."""
    found = re.findall(rf"(?<![\w.@/])@({_NAME})\b|(?:t|telegram)\.me/(?:s/)?({_NAME})(?![\w+])", text or "")
    out: dict[str, str] = {}
    for a, b in found:
        name = a or b
        if name.lower() not in ("joinchat", "share", "addstickers", "proxy", "socks", "iv"):
            out.setdefault(name.lower(), name)
    return list(out.values())


def _card(text: str) -> bool:
    """Номер банковской карты (по контрольной сумме). ЧИСТАЯ."""
    for m in re.finditer(r"(?<!\d)[245]\d{3}(?:[ -]?\d{4}){3}(?!\d)", text or ""):
        digits = [int(c) for c in m.group(0) if c.isdigit()][::-1]
        if sum(d if i % 2 == 0 else sum(divmod(d * 2, 10)) for i, d in enumerate(digits)) % 10 == 0:
            return True
    return False


def bad_links(text: str) -> list[tuple[str, str]]:
    """Подозрительные ссылки: (важность, фраза). ЧИСТАЯ."""
    out = []
    for raw in dict.fromkeys(re.findall(r"https?://[^\s<>«»\"')]+", text or "", re.I)):
        try:
            host = (urlsplit(raw).hostname or "").lower().removeprefix("www.")
        except ValueError:
            continue
        if host in _SHORT:
            out.append(("yellow", f"Короткая ссылка {host} прячет настоящий адрес. Не вводите на ней данные карты"))
            continue
        for brand, real in _BRANDS.items():
            if re.search(rf"(?:^|[.-]){brand}", host) and not any(host == r or host.endswith("." + r) for r in real):
                out.append(("red", f"Адрес {host} похож на известный сервис, но ему не принадлежит. Не платите и не входите по этой ссылке"))
                break
    return out


def read_text(text: str) -> dict:
    """Объявление → {flags, good, delivery, name, cents, currency}. ЧИСТАЯ."""
    from services import sales_catalog
    t = _norm(text)
    flags = [(sev, say) for sev, rx, say in _FLAGS if re.search(rx, t, re.I)] + bad_links(text)
    if _card(text):
        flags.append(("yellow", "В тексте номер личной карты. У магазина обычно есть счёт или касса"))
    good = {key: say for key, rx, say in _GOOD if re.search(rx, t, re.I)}
    if "later" in good:      # «предоплата или оплата при получении» — выбор за покупателем
        flags = [f for f in flags if not f[1].startswith("Просят деньги вперёд")]
    lines = [x for x in (" ".join(ln.split()) for ln in (text or "").splitlines()) if x]
    goods = sales_catalog.from_post({"id": 0, "ref": "", "lines": lines})
    g = goods[0] if goods else {}
    return {"flags": flags, "good": good, "delivery": bool(_DELIVERY.search(t)), "name": g.get("name", ""),
            "cents": int(g.get("price_cents") or 0), "currency": g.get("currency", "")}


def looks_like_offer(text: str) -> bool:
    """Пересланное без просьбы: стоит ли предлагать проверку. ЧИСТАЯ."""
    r = read_text(text)
    return bool(r["cents"] or any(sev == "red" for sev, _s in r["flags"]))


# ── Открытые страницы Telegram ───────────────────────────────────────────────

def _num(raw: str) -> int:
    m = re.fullmatch(r"([\d.,\s]+)\s*([KMКМ]?)", (raw or "").strip(), re.I)
    if not m:
        return 0
    k = {"k": 1000, "к": 1000, "m": 10**6, "м": 10**6}.get(m.group(2).lower(), 1)
    s = m.group(1).replace(" ", "").replace("\xa0", "")
    try:
        return int(float(s.replace(",", ".")) * k) if k > 1 else int(re.sub(r"\D", "", s) or 0)
    except ValueError:
        return 0


def read_page(body: str) -> dict:
    """Страница t.me/s → {posts, dates, views, subs, marked, about, title}. ЧИСТАЯ."""
    from services import sales_catalog
    subs = re.search(r'counter_value">([^<]+)</span>\s*<span class="counter_type">(?:subscriber|подписч)', body or "", re.I)
    dates = []
    for raw in re.findall(r'<time[^>]*\bdatetime="([^"]+)"', body or ""):
        try:
            at = datetime.fromisoformat(raw)
        except ValueError:
            continue
        dates.append(at if at.tzinfo else at.replace(tzinfo=timezone.utc))
    return {**sales_catalog.about(body), "ids": [p["id"] for p in sales_catalog.posts(body)], "dates": dates,
            "views": [_num(v) for v in re.findall(r'message_views">([^<]+)<', body or "")],
            "subs": _num(subs.group(1)) if subs else 0, "marked": bool(_SCAM_LABEL.search(body or ""))}


async def look(name: str) -> dict:
    """Что видно о @имени без входа в Telegram: {kind, …} или {kind: ''}, если ничего."""
    from services import sales_source

    async def page(url: str) -> tuple[str, str]:
        try:
            return await sales_source.get(url)
        except sales_source.SourceError:
            return "", ""
    (body, final), (first, _f) = await asyncio.gather(page(f"https://t.me/s/{name}"), page(f"https://t.me/s/{name}/1"))
    if not body:
        return {"kind": ""}
    now = read_page(body)
    if "/s/" not in final or not now["ids"]:
        return {"kind": "page", "marked": now["marked"], "about": now["about"], "title": now["title"]}
    old = read_page(first)
    return {"kind": "channel", "title": now["title"], "about": now["about"], "marked": now["marked"], "subs": now["subs"],
            "views": now["views"], "last": max(now["dates"], default=None),
            "since": min(old["dates"] + now["dates"], default=None), "first_id": min(old["ids"] + now["ids"])}


def _span(at: datetime, now: datetime) -> str:
    """«8 месяцев», «3 года». ЧИСТАЯ."""
    from bot.utils.fmt import plural
    days = max(1, (now - at).days)
    n, words = ((days, ("день", "дня", "дней")) if days < 60 else (days // 30, ("месяц", "месяца", "месяцев")) if days < 365
                else (days // 365, ("год", "года", "лет")))
    return f"{n} {plural(n, *words)}"


def seller_facts(seller: dict, page: dict, text_names: list[str], now: datetime) -> tuple[list, list]:
    """Факты о продавце: (настораживает [(важность, фраза)], в пользу [фраза]). ЧИСТАЯ."""
    bad, good = [], []
    if page.get("marked"):
        bad.append(("red", "Telegram пометил этот адрес: на него много жалоб"))
    if seller.get("hidden"):
        bad.append(("yellow", "Автор скрыл ссылку на профиль. Попросите его @имя: иначе жаловаться будет не на кого"))
    born = seller.get("born")
    if born:
        if (now - born).days < 120:
            bad.append(("yellow", "Аккаунт, судя по номеру, создан совсем недавно"))
        elif (now - born).days > 730:
            good.append(f"Аккаунту, судя по номеру, {_span(born, now)}")
    if page.get("kind") == "channel":
        since, last, views = page["since"], page["last"], page["views"]
        if since and (now - since).days < 60:
            bad.append(("yellow", f"Первому посту всего {_span(since, now)}" + (
                ", а нумерация начинается не с начала. Похоже, прошлое удалили" if page["first_id"] > 50 else "")))
        elif since and (now - since).days >= 365:
            good.append(f"Канал пишет уже {_span(since, now)}")
        if last and (now - last).days > 60:
            bad.append(("yellow", f"Последний пост был {_span(last, now)} назад"))
        if page["subs"] >= 3000 and len(views) >= 5 and statistics.median(views) < page["subs"] * 0.015:
            bad.append(("yellow", "Просмотров очень мало для такого числа подписчиков: похоже на накрутку"))
    own = (seller.get("name") or "").lower()
    known = {n.lower() for n in names_in(page.get("about") or "")} | {own}
    other = [n for n in text_names if n.lower() not in known]
    if own and other and page.get("kind") == "channel":
        bad.append(("yellow", f"Писать просят @{other[0]}, а в описании канала этого контакта нет. "
                              "Спросите в самом канале, их ли это человек"))
    if seller.get("history"):
        h = seller["history"]
        good.append(f"Продавец сам открыл историю в Infragram: за полгода выполнено заказов: {h['done']}, "
                    f"разных покупателей: {h['buyers']}")
    if seller.get("shop_orders") is not None:
        good.append("Магазин подтверждён в Infragram: ссылка на него стоит в самом канале" + (
            f", заказов: {seller['shop_orders']}" if seller["shop_orders"] else ""))
    return bad, good


# ── Ответ ────────────────────────────────────────────────────────────────────

def question(offer: dict) -> str:
    """Одно сообщение продавцу: то, чего не хватает для решения. ЧИСТАЯ."""
    asks = ["пришлите фото товара рядом с листком с сегодняшней датой"]
    if "later" not in offer["good"]:
        asks.append("можно ли оплатить при получении или через безопасную сделку")
    if "return" not in offer["good"]:
        asks.append("что будет с деньгами, если товар не подойдёт")
    if not offer["delivery"]:
        asks.append("как и когда отправите")
    text = "Здравствуйте! Хочу купить. Перед оплатой, пожалуйста: "
    for n in range(len(asks), 0, -1):
        got = text + "; ".join(asks[:n]) + "."
        if len(got) <= COPY_LIMIT:
            return got
    return text


def level(offer: dict) -> str:
    """red | yellow | green | none (проверять было нечего). ЧИСТАЯ."""
    sevs = {s for s, _t in offer["bad"]}
    if "red" in sevs:
        return "red"
    if "yellow" in sevs:
        return "yellow"
    return "green" if offer["seen"] else "none"


_HEAD = {
    "red": "🔴 <b>Не платите, пока не разберётесь</b>",
    "yellow": "🟡 <b>Сначала уточните</b>",
    "green": "🟢 <b>Тревожных признаков не вижу</b>",
    "none": "⚪ <b>Данных мало, чтобы судить</b>",
}


def report(offer: dict, total: int) -> tuple[str, list[list[dict]]]:
    """Ответ покупателю: (текст, кнопки). ЧИСТАЯ."""
    from services.bot_sales_persona import format_price
    who = f"@{offer['seller']}" if offer["seller"] else offer["who"]
    what = " · ".join(x for x in (offer["name"], format_price(offer["cents"], offer["currency"]) if offer["cents"] else "", who) if x)
    out = [_HEAD[level(offer)]] + ([html.escape(what)] if what else [])
    if offer["bad"]:
        order = sorted(offer["bad"], key=lambda b: b[0] != "red")
        out.append("\n<b>Настораживает</b>\n" + "\n".join(("❗️ " if s == "red" else "• ") + html.escape(t) for s, t in order[:7]))
    if offer["ok"]:
        out.append("\n<b>В пользу продавца</b>\n" + "\n".join("• " + html.escape(t) for t in offer["ok"][:5]))
    if offer["unseen"]:
        out.append("\n" + html.escape(offer["unseen"]))
    ask = question(offer)
    out.append(f"\n<b>Спросите до оплаты</b>\n<i>{html.escape(ask)}</i>")
    out.append("\nПроверка видит только открытые данные и ничего не гарантирует. Не переводите деньги, пока не получите ответы.")
    rows = []
    if offer["seller"] and offer["person"]:
        rows.append([{"text": "💬 Спросить продавца", "url": f"https://t.me/{offer['seller']}?text={quote(ask, safe='')}"}])
    else:
        rows.append([{"text": "📋 Скопировать вопрос", "copy": ask}])
    if total >= 2:
        rows.append([{"text": f"⚖️ Сравнить все: {total}", "callback": f"{CALLBACK_PREFIX}c"}])
    rows.append([{"text": "➕ Проверить ещё одно", "callback": f"{CALLBACK_PREFIX}o"}])
    return "\n".join(out), rows


def compare(offers: list[dict]) -> str:
    """Несколько объявлений → таблица словами и выбор с причиной. ЧИСТАЯ."""
    from services.bot_sales_persona import format_price
    icon = {"red": "🔴", "yellow": "🟡", "green": "🟢", "none": "⚪"}
    rows = []
    for i, o in enumerate(offers, 1):
        reds, yellows = (sum(s == sev for s, _t in o["bad"]) for sev in ("red", "yellow"))
        rows.append({"n": i, "o": o, "reds": reds, "warn": yellows,
                     "title": o["name"] or (f"@{o['seller']}" if o["seller"] else o["who"]) or f"Объявление {i}"})
    out = ["⚖️ <b>Сравнение</b>"]
    for r in rows:
        o = r["o"]
        bits = [format_price(o["cents"], o["currency"]) if o["cents"] else "цена не указана"]
        bits += [w for key, w in (("later", "оплата при получении"), ("return", "есть возврат"), ("meet", "можно посмотреть")) if key in o["good"]]
        bits.append("есть доставка" if o["delivery"] else "о доставке ни слова")
        bits.append(f"предупреждений: {r['reds'] + r['warn']}" if o["bad"] else "предупреждений нет")
        out.append(f"\n{r['n']}. {icon[level(o)]} <b>{html.escape(r['title'])}</b>\n" + html.escape(", ".join(bits)))
    priced = [r for r in rows if r["o"]["cents"]]
    same = len(priced) >= 2 and len({r["o"]["currency"] for r in priced}) == 1
    if same:
        cheap, mid = min(priced, key=lambda r: r["o"]["cents"]), statistics.median(r["o"]["cents"] for r in priced)
        if len(priced) >= 3 and cheap["o"]["cents"] < mid * 0.6:
            cheap["warn"] += 1
            out.append(f"\n⚠️ Номер {cheap['n']} заметно дешевле остальных. Слишком низкой ценой часто и заманивают.")
    safe = [r for r in rows if not r["reds"]]
    if not safe:
        out.append("\n<b>Мой выбор:</b> ни одно. В каждом есть то, с чем платить нельзя.")
        return "\n".join(out)
    best = min(safe, key=lambda r: (r["warn"], -len(r["o"]["good"]), r["o"]["cents"] if same and r["o"]["cents"] else 10**15))
    why = ["меньше всего вопросов" if any(r["warn"] + r["reds"] > best["warn"] for r in rows) else ""]
    if best["o"]["good"]:
        why.append("условия понятнее" if any(len(r["o"]["good"]) < len(best["o"]["good"]) for r in rows) else "")
    if same and best["o"]["cents"] == min(r["o"]["cents"] for r in priced):
        why.append("цена ниже")
    why = [w for w in why if w]
    if not why:
        out.append("\n<b>Мой выбор:</b> явного нет, объявления почти равны. Напишите обоим и смотрите, кто ответит по делу."
                   if len(rows) == 2 else "\n<b>Мой выбор:</b> явного нет, объявления почти равны. Смотрите, кто ответит по делу.")
    else:
        out.append(f"\n<b>Мой выбор: номер {best['n']}.</b> Почему: {', '.join(why)}.")
    out.append("Это сравнение по тому, что написано. До оплаты задайте продавцу вопросы из проверки.")
    return "\n".join(out)


# ── Сборка ───────────────────────────────────────────────────────────────────

async def _shop_of(pool, channel: str) -> Optional[int]:
    """Подтверждённый магазин этого канала: сколько заказов приняли. None — магазина нет."""
    if pool is None or not channel:
        return None
    return await pool.fetchval(
        "SELECT (SELECT COUNT(*) FROM bot_sales_orders o WHERE o.persona_id=s.persona_id AND o.status NOT IN ('new','cancelled')) "
        "FROM sales_shops s WHERE lower(s.channel)=lower($1) AND s.channel_ok LIMIT 1", channel)


async def _history_of(pool, user_id: Optional[int]) -> Optional[dict]:
    """История продаж, которую продавец сам открыл покупателям (services/seller_check)."""
    if pool is None or not user_id:
        return None
    from services import seller_check
    try:
        return await seller_check.profile(pool, int(user_id))
    except Exception:
        log.warning("pay_check: история продавца не прочиталась", exc_info=True)
        return None


async def check(pool, text: str, seller: dict) -> dict:
    """Проверить одно объявление.

    seller — кого переслали: {name, who, person, hidden, user_id, bot}; пусто, если прислали текст."""
    from services import registration_checker as rc
    now, names = datetime.now(timezone.utc), names_in(text)
    seller = dict(seller)
    if not seller.get("name") and not seller.get("user_id") and not seller.get("hidden") and names:
        seller["name"] = names[0]
    if seller.get("user_id"):
        seller["born"] = rc.estimate_by_id(int(seller["user_id"]), "bot" if seller.get("bot") else "user").get("date")
    name, page = seller.get("name") or "", {}
    if name:
        page = await look(name)
        seller["shop_orders"] = await _shop_of(pool, name)
    seller["history"] = await _history_of(pool, seller.get("user_id"))
    bad, good = seller_facts(seller, page, names, now)
    got = read_text(text)
    channel = page.get("kind") == "channel"
    unseen = ""
    if name and not channel:
        unseen = ("Это не открытый канал, поэтому возраст и историю постов проверить нельзя." if page.get("kind")
                  else "Страница продавца не открылась, поэтому проверил только текст.")
    elif not name and not seller.get("user_id"):
        unseen = "Кто продавец, из сообщения не видно, поэтому проверил только текст. Пришлите его @имя, проверю и его."
    return {"name": got["name"], "cents": got["cents"], "currency": got["currency"], "good": got["good"], "delivery": got["delivery"],
            "bad": got["flags"] + bad, "ok": good + list(got["good"].values()), "unseen": unseen,
            "seller": name, "who": (seller.get("who") or "")[:60], "person": bool(name) and not channel and not seller.get("bot"),
            "seen": channel or bool(seller.get("born"))}
