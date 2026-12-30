"""Напоминание можно закрыть прямо из сообщения, не открывая мини-апп.

ЧТО БЫЛО. Напоминание приходит в Telegram («⏰ Напоминание по сделке: Поставка
труб»), а сделать с ним из сообщения нельзя ничего: единственная кнопка
открывает доску. Владелец читает напоминание в дороге, между делом, и чтобы
перенести его на завтра, должен открыть мини-апп, найти ту же карточку среди
сотни и выставить дату заново. На практике сообщение просто пролистывают — и
напоминание не напоминает больше никогда, потому что срок наступил один раз.

КАК ТЕПЕРЬ. Под самим напоминанием три кнопки: «Завтра», «Через неделю»,
«Снять». Перенос ставит новый срок — и этого довольно, чтобы напоминание
взвелось заново: обход забирает строки по условию
`reminder_sent_at < next_reminder_at`. «Снять» обнуляет срок и текст.

Правила, которые здесь важнее удобства:

* владелец проверяется запросом (`owner_id = $2`), а не кнопкой: кнопку видно
  в пересланном сообщении, и чужой id в ней ничего не даёт;
* перенос считается от ТЕКУЩЕГО момента, а не от прошедшего срока: иначе
  «завтра», нажатое по трёхдневной просрочке, оказалось бы снова в прошлом;
* обе системы — карточка воронки (`contact_crm`) и простая сделка
  (`crm_deals`) — ходят одними функциями: разные правила сроков в двух местах
  рано или поздно разойдутся.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# Пресеты переноса: подпись → дни. Больше трёх кнопок в строке не влезает на
# узком экране, а точную дату владелец всё равно ставит в мини-аппе.
PRESETS: dict[str, int] = {"Завтра": 1, "Через неделю": 7}
MAX_DEFER_DAYS = 90

_KIND_SQL = {
    # вид → (таблица, как проверяется владелец)
    "d": ("crm_deals", "owner_id = $2"),
    "c": ("contact_crm", "owner_id = $2"),
}


def button_rows(kind: str, row_id: int) -> list[list[tuple[str, str]]]:
    """Ряды кнопок как (подпись, callback_data) — чистая функция, без aiogram.

    Экран кнопок строится и в сообщении напоминания, и в тестах; держать
    разметку отдельно от доставки дешевле, чем поднимать бота ради проверки.
    """
    if kind not in _KIND_SQL or int(row_id) <= 0:
        return []
    rid = int(row_id)
    defer = [(f"⏰ {label}", f"crmrem:{kind}:s:{rid}:{days}")
             for label, days in PRESETS.items()]
    return [defer, [("✅ Снять", f"crmrem:{kind}:x:{rid}")]]


def parse(data: str) -> tuple[str, str, int, int] | None:
    """`crmrem:<вид>:<действие>:<id>[:<дни>]` → (вид, действие, id, дни).

    Данные кнопки приходят снаружи: всё, что не разбирается точно, — отказ.
    """
    parts = (data or "").split(":")
    if len(parts) < 4 or parts[0] != "crmrem":
        return None
    kind, action, rid = parts[1], parts[2], parts[3]
    if kind not in _KIND_SQL or action not in ("s", "x") or not rid.isdigit():
        return None
    days = 0
    if action == "s":
        if len(parts) != 5 or not parts[4].isdigit():
            return None
        days = int(parts[4])
        if not 1 <= days <= MAX_DEFER_DAYS:
            return None
    elif len(parts) != 4:
        return None
    return kind, action, int(rid), days


DEALS_CAP = 100

# Срок и текст одной сделки: то же, что экран показывает по контакту. Ходим
# отсюда по той же причине, по которой здесь живут snooze/clear: правила
# сроков в двух местах рано или поздно разойдутся.
_DEALS_DUE_SQL = """
SELECT d.id, d.title, d.stage, d.next_reminder_at, d.next_reminder_text,
       d.value, d.currency,
       (d.next_reminder_at <= NOW()) AS overdue
  FROM crm_deals d
 WHERE d.owner_id = $1
   AND d.next_reminder_at IS NOT NULL
 ORDER BY d.next_reminder_at
 LIMIT $2
"""


async def deals_due(pool, owner_id: int, limit: int = DEALS_CAP) -> list[dict]:
    """Напоминания по простым сделкам: просроченные и ближайшие, старые сверху.

    Экран «Напоминания» в мини-аппе собирал ТОЛЬКО напоминания по контактам
    (`contacts_hub.crm_engine`), а напоминание по сделке приходило в Telegram
    с кнопками и в мини-аппе не показывалось вовсе. Владелец, который ведёт
    сделки, видел там пустой экран и считал, что напоминаний нет.
    """
    cap = max(1, min(int(limit or DEALS_CAP), DEALS_CAP))
    rows = await pool.fetch(_DEALS_DUE_SQL, int(owner_id), cap)
    return [dict(r) for r in rows]


async def snooze(pool, owner_id: int, kind: str, row_id: int, days: int):
    """Перенести срок на `days` дней ОТ СЕЙЧАС. Вернёт новый срок или None."""
    if kind not in _KIND_SQL or not 1 <= int(days) <= MAX_DEFER_DAYS:
        return None
    table, owner_where = _KIND_SQL[kind]
    return await pool.fetchval(
        f"UPDATE {table} SET next_reminder_at = NOW() + ($3 || ' days')::interval "
        f" WHERE id = $1 AND {owner_where} AND next_reminder_at IS NOT NULL "
        f"RETURNING next_reminder_at",
        int(row_id), int(owner_id), str(int(days)))


async def clear(pool, owner_id: int, kind: str, row_id: int) -> bool:
    """Снять напоминание совсем. Текст уходит вместе со сроком: без срока он
    никому не покажется, а следующий раз пишется заново."""
    if kind not in _KIND_SQL:
        return False
    table, owner_where = _KIND_SQL[kind]
    got = await pool.fetchval(
        f"UPDATE {table} SET next_reminder_at = NULL, next_reminder_text = NULL "
        f" WHERE id = $1 AND {owner_where} AND next_reminder_at IS NOT NULL "
        f"RETURNING id",
        int(row_id), int(owner_id))
    return got is not None
