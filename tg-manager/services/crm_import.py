"""Изобретение №29 «Переезд с любой CRM за 5 минут».

Переезд из amoCRM или Bitrix24 — это обычно неделя: выгрузка, ручное
сопоставление полей, разбор дублей. Здесь владелец присылает боту саму
выгрузку (CSV или XLSX), а разбор сам понимает, какой столбец чем является,
сливает дубли и показывает это **до записи**: сделки переносятся только
нажатием владельца.

Что здесь честно:

* столбец, который разбор не понял, он так и называет непонятым и **не
  записывает в поле наугад**. Чтобы ничего не потерять, непонятые столбцы
  уходят в примечание сделки «Поле: значение», и экран прямо это говорит;
* стадия сопоставляется по словарю amoCRM и Bitrix24; непонятую стадию
  разбор кладёт в «Лид» и считает такие сделки отдельно — «стадию не понял
  у N сделок»;
* суммы **складываются по валютам** и ни разу не смешиваются: сумма без
  валюты считается в валюте CRM владельца и помечается;
* дубли сливаются по телефону, а при его отсутствии — по имени клиента и
  названию сделки; слитое показано числом, а не тихо;
* перенос **идемпотентен**: сделка, которая уже есть у владельца (то же
  название и тот же клиент), второй раз не создаётся. Повторная присылка
  того же файла ничего не удваивает;
* ничего не удаляется и не перезаписывается: перенос только добавляет;
* ИИ здесь не нужен — всё решают правила, поэтому разбор одинаков от запуска
  к запуску и его видно глазами.
"""
from __future__ import annotations

import csv
import io
import logging
import re
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

MAX_BYTES = 20 * 1024 * 1024
MAX_ROWS = 5000
SHOW = 5
CB = "ci:"
SETTING = "crm_import:%s"
STAGES = ("lead", "contact", "proposal", "negotiation", "won", "lost")

# Заголовки выгрузок amoCRM, Bitrix24 и обычной таблицы.
_HEADERS: dict[str, tuple[str, ...]] = {
    "title": ("название сделки", "название", "сделка", "deal", "title", "name",
              "наименование", "тема"),
    "contact": ("контакт", "клиент", "основной контакт", "фио", "покупатель",
                "contact", "client", "customer", "компания", "company"),
    "phone": ("телефон", "рабочий телефон", "мобильный", "phone", "tel"),
    "stage": ("этап сделки", "стадия сделки", "этап", "стадия", "статус",
              "stage", "status"),
    "value": ("бюджет", "сумма", "сумма сделки", "стоимость", "amount", "value",
              "budget", "price", "opportunity"),
    "currency": ("валюта", "currency"),
    "notes": ("примечание", "комментарий", "описание", "заметка", "note",
              "comment", "description"),
}

# Стадии: что в выгрузках значит выигранную и проигранную сделку.
_STAGE_WORDS: dict[str, tuple[str, ...]] = {
    "won": ("успешно реализовано", "успешная", "успешно", "оплачено", "сделка успешна",
            "won", "closed won", "выигран"),
    "lost": ("закрыто и не реализовано", "не реализовано", "отказ", "проигран",
             "lost", "closed lost", "отменено", "неуспешн"),
    "negotiation": ("переговоры", "согласование", "negotiation", "торг"),
    "proposal": ("предложение", "кп отправлено", "счет отправлен", "счёт отправлен",
                 "proposal", "quote"),
    "contact": ("первичный контакт", "контакт установлен", "взят в работу",
                "в работе", "contact"),
    "lead": ("новая заявка", "неразобранное", "новый лид", "лид", "lead", "new"),
}

_SIGNS = {"₴": "UAH", "грн": "UAH", "₽": "RUB", "руб": "RUB", "р.": "RUB",
          "$": "USD", "usd": "USD", "€": "EUR", "eur": "EUR", "₸": "KZT",
          "zł": "PLN", "£": "GBP", "uah": "UAH", "rub": "RUB"}
_MONEY = re.compile(r"^[^\d\-]{0,3}\s*-?\d[\d\s\u00a0.,]*\s*[^\d]{0,6}$")
_DIGITS = re.compile(r"\d")


class BadExport(Exception):
    """Файл не похож на выгрузку CRM. reason — что сказать владельцу."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _norm(text: Any) -> str:
    return " ".join(str(text or "").strip().lower().replace("ё", "е").split())


def sniff(data: bytes) -> list[list[str]]:
    """Байты CSV → строки. Разделитель и кодировка определяются по файлу."""
    text = ""
    for encoding in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if not text.strip():
        raise BadExport("Файл пустой или в неизвестной кодировке. "
                        "Подойдёт CSV в UTF-8 или Windows-1251, либо XLSX.")
    head = text.splitlines()[0] if text.splitlines() else ""
    delimiter = max((";", ",", "\t"), key=head.count)
    if head.count(delimiter) == 0:
        delimiter = ","
    rows = [[str(c) for c in row] for row in
            csv.reader(io.StringIO(text), delimiter=delimiter)]
    return [r for r in rows if any(str(c).strip() for c in r)]


def read_xlsx(data: bytes) -> list[list[str]]:
    """Байты XLSX → строки первого листа."""
    try:
        import openpyxl
    except ImportError as exc:                       # pragma: no cover — есть в проде
        raise BadExport("XLSX здесь прочитать нечем, пришлите CSV.") from exc
    try:
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise BadExport("Файл не читается как XLSX. Пришлите CSV или другой файл.") from exc
    sheet = book[book.sheetnames[0]]
    rows: list[list[str]] = []
    for row in sheet.iter_rows(values_only=True):
        cells = ["" if c is None else str(c) for c in row]
        if any(c.strip() for c in cells):
            rows.append(cells)
        if len(rows) > MAX_ROWS + 1:
            break
    return rows


def looks_money(values: list[str]) -> bool:
    """Похож ли столбец на деньги. ЧИСТАЯ: решают сами значения."""
    seen = [v for v in values if str(v).strip()]
    if not seen:
        return False
    money = [v for v in seen if _MONEY.match(str(v).strip()) and _DIGITS.search(str(v))]
    return len(money) >= max(1, int(len(seen) * 0.6))


def guess_fields(headers: list[str], rows: list[list[str]]) -> dict:
    """Столбцы → поля сделки. Непонятый столбец остаётся непонятым.

    ЧИСТАЯ. Возвращает {map: {индекс: поле}, unknown: [заголовки]}.
    """
    taken: set[str] = set()
    mapping: dict[int, str] = {}
    unknown: list[str] = []
    for i, raw in enumerate(headers):
        name = _norm(raw)
        field = ""
        for key, words in _HEADERS.items():
            if key in taken:
                continue
            if name in words or any(name.startswith(w) for w in words):
                field = key
                break
        if not field and "value" not in taken:
            column = [str(r[i]) if i < len(r) else "" for r in rows]
            if looks_money(column) and name:
                field = "value"
        if field:
            mapping[i] = field
            taken.add(field)
        else:
            unknown.append(" ".join(str(raw or "").split()) or f"столбец {i + 1}")
    return {"map": mapping, "unknown": unknown}


def stage_of(said: str) -> str:
    """Стадия выгрузки → наша стадия. Непонятая стадия → '' (это «Лид»)."""
    low = _norm(said)
    if not low:
        return ""
    if low in STAGES:
        return low
    for stage, words in _STAGE_WORDS.items():
        if any(w in low for w in words):
            return stage
    return ""


def money(said: str) -> tuple[Optional[float], str]:
    """'12 500,00 ₽' → (12500.0, 'RUB'). Валюта не угадывается без признака."""
    raw = str(said or "").strip()
    if not raw:
        return None, ""
    low = raw.lower().replace("\u00a0", " ")
    currency = ""
    for sign, code in _SIGNS.items():
        if sign in low:
            currency = code
            break
    digits = re.sub(r"[^\d,.\-]", "", low)
    if not _DIGITS.search(digits):
        return None, currency
    # «12 500,00» и «12,500.00»: последний разделитель — дробный, если за ним 1–2 цифры.
    if "," in digits and "." in digits:
        digits = (digits.replace(",", "") if digits.rfind(".") > digits.rfind(",")
                  else digits.replace(".", "").replace(",", "."))
    elif "," in digits:
        tail = digits.split(",")[-1]
        digits = digits.replace(",", "." if len(tail) in (1, 2) else "")
    try:
        return round(float(digits), 2), currency
    except ValueError:
        return None, currency


def _phone_key(said: str) -> str:
    digits = re.sub(r"\D", "", str(said or ""))
    return digits[-10:] if len(digits) >= 10 else ""


def dedup_key(deal: dict) -> str:
    """Ключ дубля: телефон, а без него — клиент и название."""
    phone = _phone_key(deal.get("phone") or "")
    if phone:
        return "p:" + phone
    return "t:" + _norm(deal.get("contact")) + "|" + _norm(deal.get("title"))


def parse(rows: list[list[str]], default_currency: str = "") -> dict:
    """Строки выгрузки → сделки, дубли и то, что осталось непонятым."""
    if len(rows) < 2:
        raise BadExport("В файле нет ни одной строки с данными. Нужна выгрузка "
                        "сделок: первая строка — заголовки столбцов.")
    headers = [str(c) for c in rows[0]]
    body = rows[1:MAX_ROWS + 1]
    guess = guess_fields(headers, body)
    mapping = guess["map"]
    if "title" not in mapping.values() and "contact" not in mapping.values():
        raise BadExport("Не нашёл ни столбца с названием сделки, ни столбца с "
                        "клиентом. Пришлите выгрузку сделок из amoCRM, Bitrix24 "
                        "или таблицу, где такие столбцы есть.")
    deals: list[dict] = []
    stage_unknown = 0
    for row in body:
        deal: dict[str, Any] = {"title": "", "contact": "", "phone": "", "stage": "",
                                "value": None, "currency": "", "notes": "", "extra": {}}
        for i, cell in enumerate(row):
            value = str(cell or "").strip()
            field = mapping.get(i)
            if not field:
                header = " ".join(str(headers[i] if i < len(headers) else "").split())
                if value and header:
                    deal["extra"][header] = value
                continue
            if field == "value":
                amount, currency = money(value)
                deal["value"] = amount
                deal["currency"] = deal["currency"] or currency
            elif field == "currency":
                deal["currency"] = _SIGNS.get(_norm(value), value.strip().upper()[:8])
            elif field == "stage":
                deal["stage"] = stage_of(value)
                if value and not deal["stage"]:
                    stage_unknown += 1
            else:
                deal[field] = value
        if not deal["title"] and not deal["contact"]:
            continue
        if not deal["title"]:
            deal["title"] = deal["contact"]
        if not deal["currency"]:
            deal["currency"] = default_currency
            deal["currency_guessed"] = bool(default_currency)
        deals.append(deal)
    merged, seen = [], {}
    for deal in deals:
        key = dedup_key(deal)
        if key in seen:
            kept = merged[seen[key]]
            kept["merged"] = kept.get("merged", 1) + 1
            # Сливая дубли, ничего не теряем: пустое поле заполняется из второго.
            for field in ("phone", "stage", "notes", "contact"):
                if not kept.get(field) and deal.get(field):
                    kept[field] = deal[field]
            if kept.get("value") is None and deal.get("value") is not None:
                kept["value"], kept["currency"] = deal["value"], deal["currency"]
            kept["extra"].update(deal.get("extra") or {})
            continue
        seen[key] = len(merged)
        merged.append(deal)
    return {"deals": merged, "rows": len(deals),
            "duplicates": len(deals) - len(merged),
            "unknown": guess["unknown"], "stage_unknown": stage_unknown,
            "fields": sorted(set(mapping.values()))}


def sums(deals: list[dict]) -> dict:
    """Суммы ПО ВАЛЮТАМ: разные валюты не складываются никогда."""
    out: dict[str, float] = {}
    for deal in deals:
        if deal.get("value") is None:
            continue
        code = (deal.get("currency") or "?").upper()
        out[code] = round(out.get(code, 0.0) + float(deal["value"]), 2)
    return out


def notes_of(deal: dict) -> str:
    """Примечание сделки: своё примечание плюс непонятые столбцы, чтобы
    из файла не пропало ничего."""
    parts = [str(deal.get("notes") or "").strip()]
    for key, value in (deal.get("extra") or {}).items():
        parts.append(f"{key}: {value}")
    return "\n".join(p for p in parts if p)[:4000]


def plan_text(plan: dict) -> str:
    """Экран переезда. Ничего ещё не записано."""
    deals = plan.get("deals") or []
    L = ["<b>📦 Переезд: ещё ничего не перенесено</b>", "",
         f"Сделок в файле: {plan.get('rows', 0)}."]
    if plan.get("duplicates"):
        L.append(f"Дублей слил: {plan['duplicates']} "
                 "(по телефону, а без него — по клиенту и названию).")
    money_rows = sums(deals)
    if money_rows:
        L.append("Суммы по валютам: "
                 + "; ".join(f"{code} {amount:,.2f}".replace(",", " ")
                             for code, amount in sorted(money_rows.items())) + ".")
    if any(d.get("currency_guessed") for d in deals):
        L.append("У части сделок валюты в файле не было — посчитал их в валюте "
                 "вашей CRM и пометил.")
    if plan.get("stage_unknown"):
        L.append(f"Стадию не понял у {plan['stage_unknown']} сделок — положил их "
                 "в «Лид», ничего не выдумывая.")
    if plan.get("unknown"):
        L.append("Столбцы, которые я не понял: "
                 + ", ".join(escape(u) for u in plan["unknown"][:8])
                 + ". Их значения уйдут в примечание сделки, чтобы ничего не "
                   "потерялось.")
    L.append("")
    L.append("<b>Первые сделки так, как я их понял</b>")
    for deal in deals[:SHOW]:
        amount = ("" if deal.get("value") is None
                  else f" · {deal['value']:,.2f}".replace(",", " ")
                  + (f" {deal.get('currency')}" if deal.get("currency") else ""))
        L.append("• " + escape(str(deal.get("title") or "")[:60])
                 + (f" — {escape(str(deal.get('contact'))[:40])}"
                    if deal.get("contact") else "")
                 + amount + f" · {deal.get('stage') or 'lead'}")
    L.append("")
    L.append("Нажмите «Перенести» — сделки появятся в CRM. Ничего не удаляется и "
             "не перезаписывается, повторный перенос того же файла не удваивает.")
    return "\n".join(L)


def buttons(token: int) -> list[list[dict]]:
    return [[{"text": "📦 Перенести в CRM", "callback_data": f"{CB}go:{int(token)}"}],
            [{"text": "✖️ Отменить", "callback_data": f"{CB}no:{int(token)}"}]]


def parse_cb(data: str) -> tuple[str, int]:
    """'ci:go:3' → ('go', 3). ЧИСТАЯ."""
    raw = str(data or "")
    if not raw.startswith(CB):
        return "", 0
    parts = raw[len(CB):].split(":")
    if len(parts) != 2 or parts[0] not in ("go", "no"):
        return "", 0
    try:
        return parts[0], int(parts[1])
    except ValueError:
        return "", 0


async def owner_currency(pool, owner_id: int) -> str:
    """Валюта CRM владельца — для сумм, у которых валюты в файле нет."""
    try:
        row = await pool.fetchrow(
            "SELECT currency FROM bot_sales_personas WHERE owner_id=$1 "
            "AND currency <> '' ORDER BY is_active DESC, id LIMIT 1", int(owner_id))
    except Exception:
        log.debug("crm_import: валюта владельца не прочитана", exc_info=True)
        return ""
    return (dict(row).get("currency") or "") if row else ""


async def exists(pool, owner_id: int, deal: dict) -> bool:
    """Такая сделка у владельца уже есть? Переезд не создаёт её второй раз."""
    row = await pool.fetchrow(
        "SELECT 1 FROM crm_deals WHERE owner_id=$1 AND lower(title)=lower($2) "
        "AND lower(COALESCE(contact,''))=lower($3) LIMIT 1",
        int(owner_id), str(deal.get("title") or "")[:300],
        str(deal.get("contact") or "")[:300])
    return bool(row)


async def apply(pool, owner_id: int, deals: list[dict]) -> dict:
    """Перенос в CRM: только добавление, только свои строки, идемпотентно."""
    added, skipped = 0, 0
    for deal in deals[:MAX_ROWS]:
        title = " ".join(str(deal.get("title") or "").split())[:300]
        if not title:
            skipped += 1
            continue
        if await exists(pool, int(owner_id), {"title": title,
                                              "contact": deal.get("contact")}):
            skipped += 1
            continue
        stage = deal.get("stage") if deal.get("stage") in STAGES else "lead"
        await pool.execute(
            "INSERT INTO crm_deals(owner_id, title, contact, stage, value, currency,"
            " notes) VALUES($1,$2,$3,$4,$5,$6,$7)",
            int(owner_id), title,
            " ".join(str(deal.get("contact") or "").split())[:300] or None,
            stage, deal.get("value"), (deal.get("currency") or "")[:8] or None,
            notes_of(deal) or None)
        added += 1
    return {"added": added, "skipped": skipped}


def done_text(result: dict) -> str:
    L = [f"✅ Перенёс сделок: {result.get('added', 0)}."]
    if result.get("skipped"):
        L.append(f"Пропустил: {result['skipped']} — такие сделки у вас уже были, "
                 "второй раз я их не создаю.")
    L.append("Сделки в CRM, ничего из прежнего не изменилось.")
    return "\n".join(L)
