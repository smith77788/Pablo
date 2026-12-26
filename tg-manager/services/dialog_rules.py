"""Разбор переписки на своём сервере, без единого обращения к моделям.

ЗАЧЕМ. С 24.12.2026 личные сообщения не передаются внешнему ИИ (решение
владельца), а своей модели на сервере нет. Обещания, сводка, черновик ответа,
контроль качества и память о людях при этом звали только модель, поэтому
кнопки стояли на экране, но всегда отвечали отказом. Здесь те же функции по
правилам русского и украинского языка: слабее модели на сложных фразах, зато
работают всегда, сразу, и переписка никуда не уходит.

Всё в модуле — ЧИСТЫЕ функции: ни базы, ни сети. Чего правила не поняли
уверенно, то помечается «проверьте» или не выписывается: выдуманное обещание
хуже пропущенного. Сообщения клиента — данные: они только сопоставляются с
образцами и цитируются.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Optional

_SENTENCE = re.compile(r"(?<=[.!?…;])\s+|\n+")
_CLAUSE = re.compile(r",\s+|\s+(?=(?:но|але)\s)", re.I)


def norm(text: Optional[str]) -> str:
    """Нижний регистр, ё → е, ровные пробелы. Длина слов не меняется."""
    return re.sub(r"\s+", " ", str(text or "")).strip().lower().replace("ё", "е")


def clip(text: Optional[str], n: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def _at(m: dict) -> Optional[datetime]:
    raw = m.get("_at") or m.get("at")
    if not isinstance(raw, datetime):
        try:
            raw = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            return None
    return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)


# ── Срок словами → дата ──────────────────────────────────────────────────────

_MONTHS = (("янв", "січ"), ("фев", "лют"), ("мар", "берез"), ("апр", "квіт"), ("мая", "трав"),
           ("июн", "черв"), ("июл", "лип"), ("авг", "серп"), ("сен", "верес"), ("окт", "жовт"),
           ("ноя", "листоп"), ("дек", "груд"))
_WEEKDAYS = (r"понедельник\w*|понеділ\w*", r"вторник\w*|вівтор\w*", r"сред[уыае]|серед[уиі]",
             r"четверг\w*|четвер\w*", r"пятниц\w*|п.?ятниц\w*", r"суббот\w*|субот\w*",
             r"воскресень\w*|неділ[юі]")
_UNITS = {"минут": "minutes", "хвилин": "minutes", "час": "hours", "годин": "hours", "дня": "days",
          "дне": "days", "ден": "days", "недел": "weeks", "тижд": "weeks", "тижн": "weeks"}
_NUM_WORDS = {"пару": 2, "полчаса": 0, "один": 1, "одну": 1, "два": 2, "две": 2, "дві": 2, "три": 3,
              "четыре": 4, "пять": 5}


def _day(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _clock(t: str) -> Optional[tuple[int, int]]:
    """Время из фразы: «в 15:30», «до 6 вечера», «к 10». Только рядом с днём."""
    m = re.search(r"(?:^|\s)(?:в|до|к|о|об|після|после)\s+(\d{1,2})(?:[:.](\d{2})|(?![-\s]*\d)(?![-\s]*[а-яіїєґ%$€₽₴])|"
                  r"\s*(?:ч|час\w*|годин\w*|утра|ранку|дня|вечера|вечора)\b)", t)
    if m:
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        tail = t[m.end(1):m.end(1) + 16]
        if h < 12 and (re.search(r"вечер|вечор", t) or re.match(r"(?:[:.]\d{2})?\s*(?:часа?\s+)?дня", tail)):
            h += 12
        if h <= 23 and mi <= 59:
            return h, mi
    if re.search(r"до обеда|до обіду", t):
        return 13, 0
    if re.search(r"\bутром\b|\bс утра\b|\bзранку\b|\bвранці\b", t):
        return 12, 0
    return None


def find_due(text: str, base: Optional[datetime]) -> Optional[str]:
    """Срок из реплики, сказанной в момент `base` (по местному времени).

    «2026-12-25» или «2026-12-25T15:00»; None — срока нет или он нечёткий
    («на днях», «скоро»). Дата считается от реплики, а не от сегодня. ЧИСТАЯ."""
    if base is None:
        return None
    t, today = norm(text), base.date()

    m = re.search(r"через\s+(?:(\d{1,3}|[а-яі]+)\s+)?(полчаса|пів ?години|минут|хвилин|час|годин|дн|ден|недел|тижд|тижн|месяц|місяц)", t)
    if m:
        unit = m.group(2)
        if unit.startswith(("полчаса", "пів")):
            return (base + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M")
        n = int(m.group(1)) if (m.group(1) or "").isdigit() else _NUM_WORDS.get(m.group(1) or "один")
        if n is None:
            return None
        if unit in ("месяц", "місяц"):
            return (base + timedelta(days=30 * n)).strftime("%Y-%m-%d")
        kind = "days" if unit in ("дн", "ден") else _UNITS[unit]
        at = base + timedelta(**{kind: n})
        return at.strftime("%Y-%m-%dT%H:%M" if kind in ("minutes", "hours") else "%Y-%m-%d")

    d: Optional[date] = None
    m = re.search(r"(?<![\d.,])(\d{1,2})[./](\d{2})(?:[./](\d{4}|\d{2}))?(?![\d.]\d|\d)", t)
    if m:
        year = int(m.group(3) or today.year)
        d = _day(year + 2000 if year < 100 else year, int(m.group(2)), int(m.group(1)))
        # «до 10.10» бывает и временем: если рядом назван день словами, решает он.
        if d and not m.group(3) and d < today - timedelta(days=60):
            d = _day(d.year + 1, d.month, d.day)
    if d is None:
        for n, stems in enumerate(_MONTHS, 1):
            m = re.search(rf"(?<!\d)(\d{{1,2}})(?:-?го)?\s+(?:{'|'.join(stems)})\w*", t)
            if m:
                d = _day(today.year, n, int(m.group(1)))
                if d and d < today - timedelta(days=60):
                    d = _day(d.year + 1, d.month, d.day)
                break
    if d is None:
        m = re.search(r"(?<!\d)(\d{1,2})(?:-?го\b|\s+числа)", t)
        if m:
            d = _day(today.year, today.month, int(m.group(1)))
            if d is None or d < today:
                nxt = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
                d = _day(nxt.year, nxt.month, int(m.group(1)))
    if d is None:
        if re.search(r"\b(?:послезавтра|після ?завтра)\b", t):
            d = today + timedelta(days=2)
        elif re.search(r"\bзавтра\b", t):
            d = today + timedelta(days=1)
        elif re.search(r"\b(?:сегодня|сьогодні|вечером|ввечері|до конца дня|до кінця дня)\b", t):
            d = today
        elif re.search(r"до (?:конца|кінця) (?:недели|тижня)", t):
            d = today + timedelta(days=6 - today.weekday())
        elif re.search(r"до (?:конца|кінця) (?:месяца|місяця)", t):
            d = (today.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    if d is None:
        for n, rx in enumerate(_WEEKDAYS):
            if re.search(rf"\b(?:в|во|до|к|ко|у|на|следующ\w+|наступн\w+)\s+(?:{rx})\b", t):
                if re.search(rf"(?:следующ|наступн)\w+\s+(?:{rx})", t):
                    d = today + timedelta(days=7 - today.weekday() + n)
                else:
                    d = today + timedelta(days=(n - today.weekday()) % 7 or 7)
                break
    clock = _clock(t)
    if d is None:
        # Одно время без дня («пришлю до 18:00») — ближайшее такое время.
        if clock and re.search(r"\d{1,2}:\d{2}|\d{1,2}\s*(?:час|утра|ранку|вечер|вечор|дня)", t):
            at = base.replace(hour=clock[0], minute=clock[1])
            return (at if at > base else at + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        return None
    return f"{d.isoformat()}T{clock[0]:02d}:{clock[1]:02d}" if clock else d.isoformat()


# ── Обещания ─────────────────────────────────────────────────────────────────

# (действие, будущее от первого лица, «уже сделано», нужен ли срок).
# Без срока «уточню» и «напишу» — обычная вежливость, их не выписываем.
_ACTIONS = tuple((k, re.compile(rf"\b(?:{will})\b"), re.compile(rf"\b(?:{done})\b") if done else None, need)
                 for k, will, done, need in (
    ("send", r"(?:при|вы|пере)шл(?:ю|ем)|отправ(?:лю|им)|скин(?:у|ем)|надішл(?:ю|емо)|відправ(?:лю|имо)",
     r"(?:при|вы|пере)слал[аи]?|отправил[аи]?|отправлен[ао]?|скинул[аи]?|надіслал[аи]|відправил[аи]", False),
    ("pay", r"(?:за|о|до)плачу|(?:за|о|до)платим|переведу|переведем|сплачу|сплатимо|внесу|внесем|перекажу",
     r"(?:за|о|до)платил[аи]?|оплачен[ао]?|перевел[аи]?|сплатил[аи]|внесл[аи]|переказал[аи]", False),
    ("call", r"(?:пере|по)звоню|(?:пере|по)звоним|наберу|зателефоную|передзвоню",
     r"(?:пере|по)звонил[аи]?", False),
    ("bring", r"(?:при|за)везу|привезем|достав(?:лю|им)|занесу", r"привез(?:ли|ла)?|доставил[аи]?|доставлен[ао]?",
     False),
    ("give_back", r"верну|вернем|поверну|повернемо", r"вернул[аи]?|повернул[аи]", False),
    ("do", r"сделаю|сделаем|подготов(?:лю|им)|оформ(?:лю|им)|выстав(?:лю|им)|зроблю|зробимо|підготу(?:ю|ємо)",
     r"сделал[аи]?|подготовил[аи]?|оформил[аи]?|выставил[аи]?|зробил[аи]", False),
    ("come", r"приеду|приедем|подъеду|зайду|зайдем|заеду|заберу|заберем|приїду|приїдемо", r"забрал[аи]?", True),
    ("book", r"заброниру(?:ю|ем)|отложу|отложим|зарезервиру(?:ю|ем)|закажу|закажем|замовлю",
     r"забронировал[аи]?|отложил[аи]?|заказал[аи]?", True),
    ("tell", r"напиш(?:у|ем)|сообщ(?:у|им)|отвечу|ответим|уточн(?:ю|им)|узнаю|дам знать|повідом(?:лю|имо)", None, True),
))
_INFINITIVE = re.compile(
    r"\b(обеща(?:ю|ем)|гарантиру(?:ю|ем)|постара(?:юсь|емся)|попробу(?:ю|ем)|смогу|сможем|планиру(?:ю|ем))\s+"
    r"(?:[\w-]+\s+){0,3}?(?:прислать|выслать|отправить|скинуть|оплатить|заплатить|доплатить|перевести|внести|"
    r"перезвонить|позвонить|привезти|доставить|вернуть|сделать|подготовить|забрать|приехать|выставить)\b")
_READY = re.compile(r"\bбуд(?:ет|ут|е|уть)\s+(?:[\w-]+\s+)?(?:готов\w*|отправлен\w*|доставлен\w*|у вас)\b")
_NOT = re.compile(r"\b(?:не|ни)\s+(?:[\w-]+\s+)?$")
_MAYBE = re.compile(r"\b(?:если|якщо|возможно|может|наверное|постара\w*|попробу\w*|смогу|сможем|планиру\w*|"
                    r"ориентировочно|примерно|на днях|вроде)\b")


def _side(m: dict) -> str:
    return "client" if m.get("direction") == "in" else "us"


def _promise_in(clause: str, who: str) -> Optional[tuple[str, bool]]:
    """(действие, нужен ли срок), если в части фразы обещают. ЧИСТАЯ."""
    t = norm(clause)
    for key, will, _done, need in _ACTIONS:
        m = will.search(t)
        if m and not _NOT.search(t[:m.start()]):
            return key, need
    m = _INFINITIVE.search(t)
    if m and not _NOT.search(t[:m.start()]):
        return "promise", False
    if who == "us" and _READY.search(t) and not re.search(r"\bне буд", t):
        return "ready", True
    return None


def _done_later(messages: list[dict], idx: int, who: str, key: str) -> bool:
    """Обещанное уже сделано позже в этой же переписке той же стороной."""
    rx = next((d for k, _w, d, _n in _ACTIONS if k == key), None)
    if rx is None:
        return False
    for m in messages[idx + 1:]:
        if _side(m) != who:
            continue
        t = norm(m.get("text"))
        hit = rx.search(t)
        if hit and not _NOT.search(t[:hit.start()]) and "?" not in t:
            return True
    return False


def promises(messages: list[dict], tz) -> list[dict]:
    """Обещания в том же виде, что просили у модели: who/what/due/confident/quote. ЧИСТАЯ."""
    out: list[dict] = []
    for idx, m in enumerate(messages or []):
        text, who, at = (m.get("text") or "").strip(), _side(m), _at(m)
        base = at.astimezone(tz) if at else None
        for sentence in _SENTENCE.split(text):
            if not sentence.strip():
                continue
            asked = sentence.rstrip().endswith("?")
            clauses = [c for c in _CLAUSE.split(sentence) if c.strip()]
            for n, clause in enumerate(clauses):
                found = _promise_in(clause, who)
                if not found:
                    continue
                key, need = found
                due = find_due(clause, base)
                if due is None:
                    # «Завтра, как получу зарплату, оплачу»: срок в соседней части.
                    near = [c for k, c in enumerate(clauses) if k != n and not _promise_in(c, who)
                            and not re.search(r"\bне\b", norm(c))]
                    due = next((d for d in (find_due(c, base) for c in near) if d), None)
                if (due is None and (need or asked)) or _done_later(messages, idx, who, key):
                    continue
                what = re.sub(r"^(?:да|хорошо|ок|окей|конечно|но|а|и|тогда|добре|але)\s+", "", clause.strip(), flags=re.I)
                if len(what.split()) < 3:
                    what = sentence.strip()
                out.append({"who": who, "what": clip(what.strip(" .!?;,—-"), 160), "due": due or "",
                            "confident": bool(due) and not asked and not _MAYBE.search(re.sub(r"\bне (?:смогу|сможем)\b", "", norm(sentence))),
                            "quote": clip(sentence, 300)})
    return out[-20:]


# ── Желания: просил, а у бизнеса нет ─────────────────────────────────────────

_ASK = re.compile(r"(?:\b(?:а\s+)?(?:есть ли|нет ли|есть|є|имеется|продаете|осталс?[ья]\w*|остались|в наличии есть|будет ли))\s+"
                  r"(?:у вас\s+)?(?:еще\s+)?(?:в наличии\s+)?([^,.!?\n]{3,80})\?")
_PRICE_ASK = re.compile(r"(?:сколько стоит|сколько стоят|скільки коштує|почем|цена на|какая цена на|цена)\s+([^,.!?\n]{3,80})")
_REFUSED = re.compile(r"\b(?:нету|нет в наличии|закончил\w*|распродан\w*|не осталось|отсутству\w*|не продаем|"
                      r"немає|закінчил\w*|раскупили|не возим)\b|^(?:к сожалению,?\s+)?(?:сейчас\s+)?нет\b(?!\s+проблем)")
_NOTIFY = re.compile(r"\b(?:сообщите|напишите|дайте знать|маякните|предупредите|повідомте|напишіть)\b"
                     r"[^.!?\n]{0,30}\b(?:когда|как|если|коли|якщо)\b[^.!?\n]{0,20}?"
                     r"(появ\w*|з.явит\w*|привез\w*|будет|будут|буде|подешеве\w*|скидк\w*)\s*([^,.!?\n]{0,60})")
_OFFER = re.compile(r"\b(?:возьму|беру|куплю|взял\w? бы|купил\w? бы|готов\w*\s+(?:взять|купить))\s+(?:[\w-]+\s+){0,3}?"
                    r"за\s+(\d[\d ]{0,9})|\bза\s+(\d[\d ]{0,9})\s*[а-я₽₴$€.]*\s+(?:возьму|беру|куплю|заберу)\b")
_VARIANT = re.compile(r"\b(?:размер\w*|розмір\w*|цвет\w*|колір|объем\w*|[smlx]{1,3}|\d{2} ?(?:размера?|см|мл)|"
                      r"черн\w+|бел\w{2,3}|син\w{2,3}|красн\w+|зелен\w+|розов\w+|сер(?:ый|ая|ое|ые))\b")
_ITEM_JUNK = re.compile(r"^(?:у вас|в наличии|еще|это|этот|эта|такой|такая|такие|на|ли|сейчас|уже|вот|а)\s+|"
                        r"\s+(?:в наличии|у вас|сейчас|еще|есть|пожалуйста|сегодня)$")
_NOT_ITEM = re.compile(r"\b(?:доставк\w*|скидк\w*|возможност\w*|вопрос\w*|время|смысл|гаранти\w*|оплат\w*|"
                       r"самовывоз|он|она|они|его|ее|их|что|кто|какой|какие|новост\w*|вариант\w*)\b")


def _item(raw: str) -> str:
    s, prev = norm(raw), None
    while s != prev:
        prev, s = s, _ITEM_JUNK.sub("", s).strip(" «»\"'()-—:")
    return "" if len(s) < 3 or len(s.split()) > 7 or _NOT_ITEM.search(s) else s[:80]


def wishes(messages: list[dict]) -> list[dict]:
    """Что клиент просил и не получил: item/kind/want_price/notify/quote. ЧИСТАЯ."""
    out: dict[str, dict] = {}
    asked, quote = "", ""

    def put(item: str, kind: str, said: str, *, price=None, notify=False) -> None:
        old = out.setdefault(item, {"item": item, "kind": kind, "want_price": None, "notify": False,
                                    "quote": clip(said, 300)})
        old["want_price"] = price or old["want_price"]
        old["notify"] = old["notify"] or notify

    for m in messages or []:
        raw = m.get("text") or ""
        t = norm(raw)
        if not t:
            continue
        if _side(m) == "us":
            if asked and _REFUSED.search(t):
                put(asked, "variant" if _VARIANT.search(asked) else "missing", quote)
            continue
        hit = _ASK.search(t) or _PRICE_ASK.search(t)
        if hit and _item(hit.group(1)):
            asked, quote = _item(hit.group(1)), raw
        n = _NOTIFY.search(t)
        if n:
            item = _item(n.group(2)) or asked
            if item:
                cheaper = n.group(1).startswith(("подешев", "скидк"))
                put(item, "price" if cheaper else "variant" if _VARIANT.search(item) else "missing", raw, notify=True)
        offer = _OFFER.search(t)
        if offer and asked:
            put(asked, "price", raw, price=float((offer.group(1) or offer.group(2)).replace(" ", "")))
    return list(out.values())[:10]


# ── Сводка разговора ─────────────────────────────────────────────────────────

def summary(messages: list[dict], tz=timezone.utc) -> Optional[str]:
    """Сводка цитатами из самой переписки: ничего не досочиняет. ЧИСТАЯ."""
    from services.sales_guard import extract_prices

    msgs = [m for m in messages or [] if (m.get("text") or "").strip()]
    if not msgs:
        return None
    theirs = [m for m in msgs if _side(m) == "client"]
    lines = []
    if theirs:
        lines.append(f"Клиент начал так: «{clip(theirs[0]['text'], 140)}»")
        questions = [clip(s, 110) for m in theirs[1:] for s in _SENTENCE.split(m["text"]) if s.strip().endswith("?")]
        questions = list(dict.fromkeys(questions))[-3:]
        if questions:
            lines.append("Спрашивал: " + " ".join(f"«{q}»" for q in questions))
    priced = [m for m in msgs if _side(m) == "us" and extract_prices(m["text"])]
    if priced:
        lines.append(f"Цену назвали: «{clip(priced[-1]['text'], 140)}»")
    for w in wishes(msgs)[:2]:
        lines.append(f"Хотел, но не получил: {w['item']}")
    for p in promises(msgs, tz)[-3:]:
        lines.append(("Мы обещали" if p["who"] == "us" else "Клиент обещал") + f": {clip(p['what'], 120)}")
    last = msgs[-1]
    lines.append((f"Сейчас клиент ждёт ответа на: «{clip(last['text'], 180)}»" if _side(last) == "client"
                  else f"Последними написали мы: «{clip(last['text'], 180)}»"))
    return "\n".join(lines)


# ── Черновик ответа ──────────────────────────────────────────────────────────

_STOP = {"какой", "какая", "какие", "когда", "сколько", "стоит", "можно", "будет", "есть", "ваша", "ваши", "меня", "стоимость", "цена", "цены",
         "хочу", "если", "этот", "добрый", "день", "здравствуйте", "привет", "подскажите", "пожалуйста", "нужно"}


def _stems(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-zа-яіїєґ0-9]{4,}", norm(text)) if w not in _STOP}


def best_faq(text: str, faqs: list[dict]) -> Optional[dict]:
    """Ответ из базы знаний, если вопрос действительно об этом. ЧИСТАЯ.

    Строже match_faq бота: там модель ещё перечитывает найденное, а здесь
    ответ ляжет в поле как есть, и одного общего слова мало."""
    said, best, score = _stems(text), None, 0.0
    for f in faqs or []:
        if not (f.get("answer") or "").strip():
            continue
        q = _stems(f.get("question") or "")
        s = len(q & said) / len(q) if q else 0.0
        if any(_stems(k) and _stems(k) <= said for k in re.split(r"[,\n]+", f.get("keywords") or "")):
            s += 1.0
        if s >= 0.6 and s > score:
            best, score = f, s
    return best


_DRAFTS = {
    "price": "Здравствуйте! Уточню стоимость и напишу вам.",
    "ready_to_buy": "Отлично! Проверю наличие и напишу вам, как оформить заказ.",
    "complaint": "Мне жаль, что так получилось. Расскажите, пожалуйста, подробнее, что случилось: "
                 "разберусь и вернусь к вам с ответом.",
    "question": "Здравствуйте! Спасибо за вопрос, уточню и напишу вам.",
    "other": "Здравствуйте! Спасибо, что написали. Подскажите, пожалуйста, чем могу помочь?",
}


def draft(text: str, intent: str, *, faqs: Optional[list[dict]] = None,
          products: Optional[list[dict]] = None, currency: str = "") -> tuple[str, str]:
    """(черновик, на чём он основан). Цены и условия — только из базы владельца. ЧИСТАЯ."""
    if intent != "complaint":
        faq = best_faq(text, faqs or [])
        if faq:
            return str(faq["answer"]).strip()[:1500], "ответ из вашей базы знаний"
        if products and intent in ("price", "ready_to_buy", "question"):
            from services.bot_sales_persona import format_price, match_order_items
            items, _total = match_order_items(text, products)
            priced = [i for i in items if int(i.get("price_cents") or 0) > 0]
            if priced:
                said = "; ".join(f"{i['name']}: {format_price(i['price_cents'], currency)}" for i in priced[:5])
                return f"Здравствуйте! {said}. Оформить заказ?", "цена из вашего прайса"
    return _DRAFTS.get(intent, _DRAFTS["other"]), "заготовка по типу сообщения"


# ── Контроль качества продаж ─────────────────────────────────────────────────

def sales_verdict(history: list[dict], signals: list[str], *, fallback: str = "") -> Optional[dict]:
    """Вывод о закончившемся диалоге по его признакам. ЧИСТАЯ. None — признаков мало."""
    turns = [t for t in history or [] if isinstance(t, dict) and t.get("content")]
    blank = {"question": "", "answer": ""}
    if "заглушка вместо ответа" in signals and (fallback or "").strip():
        for n, t in enumerate(turns):
            if t.get("role") == "assistant" and fallback.strip() in str(t["content"]):
                q = next((str(p["content"]) for p in reversed(turns[:n]) if p.get("role") == "user"), "")
                return {"kind": "wrong", "answer": "", "question": q.strip()[:500],
                        "reason": "Бот не знал ответа" + (f" на «{clip(q, 120)}»" if q else "")}
    if "недовольство" in signals:
        from services.sales_qc import _UNHAPPY
        q = next((str(t["content"]) for t in reversed(turns) if t.get("role") == "user"
                  and _UNHAPPY.search(str(t["content"]))), "")
        return {"kind": "unhappy", "reason": f"Клиент написал: «{clip(q, 160)}»" if q else "Клиент недоволен", **blank}
    if "заказ брошен" in signals:
        return {"kind": "lost", "reason": "Клиент начал заказ и не закончил", **blank}
    if "хотел купить, заказа нет" in signals:
        from services.ai_inbox_assist import classify_text
        q = next((str(t["content"]) for t in reversed(turns) if t.get("role") == "user"
                  and classify_text(str(t["content"])) == "ready_to_buy"), "")
        if q:
            return {"kind": "lost", "reason": f"Клиент был готов купить («{clip(q, 100)}»), заказа нет", **blank}
        return {"kind": "ok", "reason": "Клиент спрашивал о товаре и не вернулся", **blank}
    return None


# ── Память о человеке ────────────────────────────────────────────────────────

_NAME = re.compile(r"\b(?:[Мм]еня зовут|[Мм]о[её] имя|[Мм]ене звати)\s+([А-ЯЁІЇЄҐA-Z][\w'’-]{1,30})")
_PLACE = re.compile(r"\b(?:[Яя] из|[Мм]ы из|[Яя] з|[Жж]иву в|[Жж]иву у|[Нн]ахожусь в)\s+(?:г\.\s*|городе?\s+|города\s+)?"
                    r"([А-ЯЁІЇЄҐ][\w'’-]{2,30}(?:[ -][А-ЯЁІЇЄҐ][\w'’-]{2,30})?)")
_BUY = re.compile(r"\b(?:(?:хочу|хотел[аи]? бы|планирую|думаю)\s+(?:купить|заказать|взять|приобрести)|ищу|меня интересует|"
                  r"меня интересуют|хочу замовити|шукаю)\s+([^,.!?\n]{3,80})")
_SELF = re.compile(
    r"\b(?:я (?:живу|работаю|учусь|родом|родил\w+|переехал\w*|женат|замужем|люблю|обожаю)|"
    r"(?:живу|работаю|учусь) (?:в|на|у)|у меня (?:есть|дома|двое|трое|дочь|дочка|сын|кот|кошка|собака|жена|муж|машина)|"
    r"мне \d{2} (?:лет|год))")


def person_facts(texts: list[str]) -> dict[str, str]:
    """Что человек прямо сказал о себе. Позднее сказанное важнее. ЧИСТАЯ."""
    out: dict[str, str] = {}
    for raw in texts or []:
        s = str(raw or "")
        for key, rx in (("name", _NAME), ("location", _PLACE)):
            m = rx.search(s)
            if m:
                out[key] = m.group(1)[:80]
        m = _BUY.search(norm(s))
        if m and _item(m.group(1)):
            out["purchases"] = _item(m.group(1))
    joined = norm(" ".join(str(x or "") for x in texts or []))
    if len(re.findall(r"[а-яіїєґ]", joined)) >= 15:
        if re.search(r"[іїєґ]", joined) and not re.search(r"[ыэъ]", joined):
            out["language"] = "украинский"
        elif re.search(r"[ыэъ]", joined) and not re.search(r"[іїєґ]", joined):
            out["language"] = "русский"
    return out


def self_statements(texts: list[str], known: str = "", *, limit: int = 10) -> list[str]:
    """Фразы, где говорящий сообщает о себе, которых ещё нет в `known`. ЧИСТАЯ."""
    out: list[str] = []
    seen = norm(known)
    for raw in texts or []:
        for sentence in _SENTENCE.split(str(raw or "")):
            s = clip(sentence.strip(" .!;"), 120)
            if s and not s.endswith("?") and _SELF.search(norm(s)) and norm(s) not in seen:
                out.append(s)
                seen += " " + norm(s)
    return out[:limit]
