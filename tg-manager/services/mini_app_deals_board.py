"""Доска сделок: воронка контактов и простые сделки по стадиям, колонка на стадию.

Стадии сделок живут в ``contact_crm.stage`` (список один на проект —
``crm_engine.STAGE_LABELS``). До канбана воронку можно было только
отфильтровать чипом в хабе контактов: шесть чипов, каждый открывает свой
срез, и увидеть разом «где сейчас мои сделки и на какую сумму» было нельзя.
У лидеров (amoCRM, Bitrix24, Pipedrive) это первый экран продавца.

Ручка одна и отдаёт доску целиком: колонки во ВСЕХ стадиях, включая пустые
(пустая середина воронки читается как «там никого и не было»), по странице
карточек в каждой, плюс честный счёт и суммы по валютам — тем же
``crm_engine.pipeline``, что считает чипы хаба, чтобы числа на доске и в хабе
не расходились. «Показать ещё» в колонке — та же ручка с ``stage`` и
``offset``: тогда в ответе одна колонка.

Смену стадии канбан делает существующей ручкой
``POST /api/miniapp/uch/contacts/{id}/crm``: там проверка стадии, сигнал
виртуальному слою и журнал. Второй путь записи стадии означал бы второй набор
правил.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone

from aiohttp import web

log = logging.getLogger(__name__)

# Карточек на колонку за раз. Доска — обзор, а не выгрузка: тридцать карточек
# на стадию закрывают экран телефона с запасом, дальше — «Показать ещё».
BOARD_PAGE_DEFAULT = 30
BOARD_PAGE_MAX = 100

# Порядок карточек в колонке один на доску и на «Показать ещё»: сначала то,
# что требует действия (напоминание, у которого подошёл срок), потом свежие
# касания. Добор по cc.id обязателен: без него карточки с одинаковым временем
# прыгали бы между страницами. Порядок написан в самих запросах, а не
# подставлен строкой: так его видит проверка листания
# (tests/test_paging_does_not_skip_or_repeat_people.py).

_CARD_COLUMNS = (
    "cc.id AS crm_id, cc.contact_id, COALESCE(cc.stage, 'lead') AS stage, "
    "cc.deal_value, cc.currency, cc.next_reminder_at, cc.next_reminder_text, "
    "cc.last_interaction_at, cc.last_message_preview, cc.updated_at, "
    "uc.display_name, uc.first_name, uc.last_name, uc.username, uc.company, "
    "uc.telegram_user_id"
)


def card_name(row) -> str:
    """Имя на карточке: как человек записан, иначе имя и фамилия, иначе ник."""
    disp = (row.get("display_name") or "").strip()
    if disp:
        return disp
    full = " ".join(p for p in ((row.get("first_name") or "").strip(),
                                (row.get("last_name") or "").strip()) if p)
    if full:
        return full
    uname = (row.get("username") or "").strip()
    return "@" + uname if uname else "Без имени"


# Ник в Telegram: пять-тридцать два знака, буквы, цифры и подчёркивание.
# Правило одно на продукт (services/mini_app_promises.nick_of): по нему
# собирается ссылка t.me, и «ник», по которому чат не открывается, — это
# кнопка в никуда.
_NICK_RE = re.compile(r"[A-Za-z0-9_]{5,32}")


def nick_of(raw) -> str:
    """Ник из текста: сам ник, «@ник» или строка «@ник, Москва». ЧИСТАЯ.

    У простой сделки клиент записан свободной строкой: туда пишут и ник, и
    имя, и телефон. Разбирать её на экране нельзя — правило ссылки одно, и
    жить оно должно там же, где остальные правила карточки.

    Собака обязательна. Латинская фамилия («Sokolov») по виду не отличается
    от ника, и кнопка «Написать» вела бы в чужой или несуществующий чат —
    это хуже, чем отсутствие кнопки.
    """
    for part in re.split(r"[\s,;/]+", str(raw or "")):
        part = part.strip()
        if part.startswith("@") and _NICK_RE.fullmatch(part[1:]):
            return part[1:]
    return ""


def _iso(v):
    return v.isoformat() if v is not None else None


def card_payload(row) -> dict:
    r = dict(row)
    return {
        "contact_id": str(r["contact_id"]),
        "stage": r["stage"],
        "name": card_name(r),
        "username": r.get("username") or "",
        "company": r.get("company") or "",
        "deal_value": float(r["deal_value"] or 0),
        "currency": (r.get("currency") or "USD").upper(),
        "next_reminder_at": _iso(r.get("next_reminder_at")),
        "next_reminder_text": (r.get("next_reminder_text") or "")[:120],
        "last_interaction_at": _iso(r.get("last_interaction_at")),
        "last_message_preview": (r.get("last_message_preview") or "")[:120],
        "updated_at": _iso(r.get("updated_at")),
        # Номер в Telegram на экран не уходит: он нужен только серверу, чтобы
        # узнать пояс человека (night_of_cards). Класть его в ответ значило бы
        # раздать мини-аппу то, чего он не просил.
    }


# ── Простые сделки (crm_deals) на той же доске ─────────────────────────────
#
# Сделок было две системы, и обе были видны владельцу: «CRM — Сделки» (список
# crm_deals, сумма с «$», нарисованным вручную) и «Канбан сделок» (воронка
# контактов, contact_crm). Числа на этапах расходились, валюта тоже, и куда
# смотреть, было непонятно. Простые сделки создают не только экран — их пишут
# сценарии, автоответчик и коннекторы amoCRM/Bitrix24, — поэтому таблица
# остаётся, а показывается ОДНОЙ доской: в той же колонке этапа, с той же
# суммой по валютам. Стадии у обеих таблиц одни (schema_v272).

_DEAL_COLUMNS = ("d.id, d.title, d.contact, d.stage, d.value, d.currency, d.notes, "
                 "d.updated_at, d.next_reminder_at, d.next_reminder_text")


STALE_DAYS = 14   # столько сделка стоит без движения, чтобы считаться мёртвой


def stale_days(updated_at, now=None) -> int | None:
    """Сколько полных дней сделка стоит без движения, если их уже слишком много.

    ЧИСТАЯ. None — движение было недавно или времени правки нет вовсе: доска
    не имеет права называть «забытой» сделку, про которую ничего не знает.
    Порог один на весь продукт (`STALE_DAYS`): карточка на доске и карточка
    «Сделки без движения» в «Итогах» обязаны считать одно и то же, иначе
    владелец идёт по подсказке и не находит на доске ни одной сделки.
    """
    if updated_at is None:
        return None
    at = updated_at
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    days = int(((now or datetime.now(timezone.utc)) - at).total_seconds() // 86400)
    return days if days >= STALE_DAYS else None


def deal_payload(row, main_currency: str) -> dict:
    """Карточка простой сделки. Валюта NULL — основная валюта владельца."""
    r = dict(row)
    return {
        "deal_id": int(r["id"]),
        "stage": r["stage"] or "lead",
        "title": (r.get("title") or "").strip() or "Сделка без названия",
        "contact": (r.get("contact") or "")[:120],
        "value": float(r.get("value") or 0),
        "currency": (r.get("currency") or main_currency or "RUB").upper(),
        "notes": (r.get("notes") or "")[:200],
        # Ник клиента, если он есть в строке: с доски можно написать, не
        # открывая карточку. Разбирает сервер — правило ссылки одно.
        "nick": nick_of(r.get("contact")),
        # Напоминание по сделке: срок и текст те же, что у карточки клиента,
        # и присылает их тот же цикл (services/crm_reminders.py).
        "next_reminder_at": _iso(r.get("next_reminder_at")),
        "next_reminder_text": (r.get("next_reminder_text") or "")[:120],
        # Доска режет текст; правка по обрезанному стёрла бы хвост.
        "cut": len(r.get("contact") or "") > 120 or len(r.get("notes") or "") > 200,
        "updated_at": _iso(r.get("updated_at")),
        # Сколько дней сделка стоит без движения — на самой карточке: в
        # «Итогах» про них уже сказано, а на доске они выглядели как живые.
        # Выигранную и проигранную не трогают заслуженно: «забыта» про них —
        # ложная тревога, и в «Итогах» их тоже нет.
        "stale": None if (r.get("stage") or "lead") in ("won", "lost")
                 else stale_days(r.get("updated_at")),
    }


async def owner_main_currency(pool, owner_id: int) -> str:
    """Основная валюта владельца; сбой чтения — умолчание, а не отказ доски."""
    from services import owner_currency
    try:
        st = await owner_currency.get_settings(pool, owner_id)
        return (st.get("currency") or owner_currency.DEFAULT_MAIN).upper()
    except Exception:
        log.warning("доска сделок: основная валюта не прочитана uid=%s", owner_id, exc_info=True)
        return owner_currency.DEFAULT_MAIN


QUERY_MAX = 64   # длиннее никто не ищет: это уже вставка текста, а не поиск


def needle_of(raw: str | None) -> str:
    """Запрос поиска: без пробелов по краям, без собаки, обрезанный. ЧИСТАЯ.

    В запрос он уходит ПАРАМЕТРОМ: это слова человека, то есть данные.
    """
    return str(raw or "").strip().lstrip("@")[:QUERY_MAX]


# Поиск по карточке воронки: как человек записан, имя, фамилия, ник, компания.
# Один кусок на запрос карточек и на счёт по этапу.
_FIND_CARDS = (" AND (uc.display_name ILIKE $3 OR uc.first_name ILIKE $3 "
               "      OR uc.last_name ILIKE $3 OR uc.username ILIKE $3 "
               "      OR uc.company ILIKE $3)")


# Отбор «⏰ Пора» как кусок WHERE: у сделки и у карточки контакта он один по
# смыслу — срок напоминания наступил. Экран отбирал загруженные карточки у
# себя, то есть «пора троим» означало «троим среди первой страницы колонки».
DUE_DEALS_WHERE = "d.next_reminder_at IS NOT NULL AND d.next_reminder_at <= NOW()"
DUE_CARDS_WHERE = "cc.next_reminder_at IS NOT NULL AND cc.next_reminder_at <= NOW()"


# Отбор «без движения» как кусок WHERE: один на счёт и на карточки, иначе
# счёт говорил бы про одни сделки, а колонка показывала другие.
STALE_WHERE = (f"d.stage NOT IN ('won', 'lost') "
               f"AND d.updated_at < now() - INTERVAL '{STALE_DAYS} days'")


async def load_deals(pool, owner_id: int, per_stage: int, main_currency: str,
                     stale_only: bool = False, needle: str = "",
                     due_only: bool = False) -> dict:
    """Простые сделки по этапам: счёт, суммы по валютам и первая страница.

    ``stale_only`` — отбор «без движения», и он ЧИТАЮЩИЙ. Экран отбирал
    загруженные карточки у себя, а колонка грузится свежими сверху: забытые
    сделки как раз те, что не влезли в первую страницу. Владелец видел
    «забытых 7» на колонке и пустой экран под отбором — число и список
    говорили разное. Теперь отбирает база, и забытые идут самыми старыми
    вперёд: спасать надо то, что стоит дольше всех.
    """
    # Поиск — тоже отбор, и он идёт по ВСЕЙ базе: по названию сделки, по имени
    # в ней и по заметке. Иначе «не найдено» значило бы «нет среди тридцати
    # загруженных карточек колонки».
    find = ""
    extra: list = []
    if needle:
        extra.append(f"%{needle}%")
        # В обоих запросах значение третье: (владелец, валюта|страница,
        # запрос). Один и тот же кусок — чтобы счёт и карточки отбирали
        # одинаково.
        find = (" AND (d.title ILIKE $3 OR d.contact ILIKE $3 "
                "      OR d.notes ILIKE $3)")
    sums = await pool.fetch(
        f"""SELECT d.stage, UPPER(COALESCE(d.currency, $2)) AS cur, COUNT(*) AS cnt,
                  COALESCE(SUM(d.value), 0) AS total,
                  -- Забытые считает БАЗА и по ВСЕМ сделкам этапа: доска
                  -- показывает первую страницу колонки, и счёт по ней
                  -- означал бы «забытых трое среди загруженных», а не трое.
                  COUNT(*) FILTER (
                      WHERE d.stage NOT IN ('won', 'lost')
                        AND d.updated_at < now() - INTERVAL '{STALE_DAYS} days'
                  ) AS stale_cnt,
                  -- «Пора» считает БАЗА и по всем сделкам этапа, по той же
                  -- причине: счёт на чипе обязан совпасть со списком под ним.
                  COUNT(*) FILTER (WHERE {DUE_DEALS_WHERE}) AS due_cnt
           FROM crm_deals d WHERE d.owner_id = $1{find}
           GROUP BY d.stage, UPPER(COALESCE(d.currency, $2))""",
        owner_id, main_currency, *extra,
    )
    rows = await pool.fetch(
        f"""SELECT * FROM (
                SELECT {_DEAL_COLUMNS},
                       ROW_NUMBER() OVER (PARTITION BY d.stage
                                          ORDER BY {'d.next_reminder_at ASC' if due_only else
                                                    ('d.updated_at ASC' if stale_only else 'd.updated_at DESC')}, d.id DESC) AS rn
                FROM crm_deals d
                WHERE d.owner_id = $1{' AND ' + STALE_WHERE if stale_only else ''}{' AND ' + DUE_DEALS_WHERE if due_only else ''}{find}
            ) t WHERE rn <= $2""",
        owner_id, per_stage, *extra,
    )
    out: dict[str, dict] = {}
    for r in sums:
        item = out.setdefault(r["stage"] or "lead",
                              {"count": 0, "stale_count": 0, "due_count": 0, "by_currency": {}, "cards": []})
        item["count"] += int(r["cnt"] or 0)
        item["stale_count"] = item.get("stale_count", 0) + int(r["stale_cnt"] or 0)
        item["due_count"] = item.get("due_count", 0) + int(dict(r).get("due_cnt") or 0)
        val = float(r["total"] or 0)
        if val:
            item["by_currency"][r["cur"]] = item["by_currency"].get(r["cur"], 0.0) + val
    for r in sorted(rows, key=lambda x: int(x["rn"])):
        item = out.setdefault(r["stage"] or "lead",
                              {"count": 0, "stale_count": 0, "due_count": 0, "by_currency": {}, "cards": []})
        item["cards"].append(deal_payload(r, main_currency))
    return out


async def night_of_cards(pool, owner_id: int, rows, cards) -> None:
    """Проставить карточкам «у клиента сейчас ночь». Меняет cards на месте.

    Кнопка «Написать» стоит прямо на карточке, и нажатие в три ночи по часам
    клиента будит его уведомлением. Пояс знаем по часам его собственных
    входящих (services/peer_night); про того, чьё время не набрали, ключа нет
    вовсе — выдуманное «у него день» хуже молчания.
    """
    ids = [int(dict(r).get("telegram_user_id") or 0) for r in (rows or ())]
    ids = [i for i in ids if i > 0]
    if not ids or not cards:
        return
    try:
        from services import peer_night
        night = await peer_night.night_for(pool, owner_id, ids)
    except Exception:
        log.warning("deals_board: ночь клиентов не посчитана", exc_info=True)
        return
    if not night:
        return
    for row, card in zip(rows, cards):
        tg = int(dict(row).get("telegram_user_id") or 0)
        if tg in night:
            card["night"] = bool(night[tg])


async def quiet_of_cards(pool, owner_id: int, rows, cards) -> None:
    """Проставить карточкам «просил не писать». Меняет cards на месте.

    Реестр отказов (services/contact_opt_out) обходят рассылки и приглашения,
    но кнопка «Написать» стоит прямо на карточке и ни о чём не знала: оператор
    писал руками тому, кто просил этого не делать. Запрета здесь нет — бывает,
    что человек сам вернулся, — но экран обязан сказать.

    Сбой чтения реестра доску не роняет: ключа просто нет.
    """
    ids = [int(dict(r).get("telegram_user_id") or 0) for r in (rows or ())]
    ids = [i for i in ids if i > 0]
    if not ids or not cards:
        return
    try:
        from services import contact_opt_out
        quiet = await contact_opt_out.load_opted_out(pool, owner_id, strict=True)
    except Exception:
        log.warning("deals_board: реестр «не писать» не прочитан", exc_info=True)
        return
    if not quiet:
        return
    keys = {contact_opt_out.compare_key(x) for x in quiet}
    for row, card in zip(rows, cards):
        tg = int(dict(row).get("telegram_user_id") or 0)
        if tg and contact_opt_out.compare_key(str(tg)) in keys:
            card["quiet"] = True


async def load_board(pool, owner_id: int, per_stage: int, main_currency: str = "RUB",
                     stale_only: bool = False, needle: str = "",
                     due_only: bool = False) -> dict:
    """Доска целиком: все стадии и первая страница карточек в каждой.

    В колонке два вида карточек: контакт в воронке и простая сделка. Счёт и
    листание у них свои (``count``/``has_more`` и ``deal_count``/
    ``deals_has_more``), а сумма колонки — общая, по валютам.
    """
    from services.contacts_hub.crm_engine import pipeline

    # Три независимых чтения идут разом: по очереди доска открывалась 3+ с.
    summary, deals, rows = await asyncio.gather(
        pipeline(pool, owner_id),
        load_deals(pool, owner_id, per_stage, main_currency, stale_only, needle,
                   due_only),
        pool.fetch(
        f"""SELECT * FROM (
                SELECT {_CARD_COLUMNS},
                       ROW_NUMBER() OVER (PARTITION BY COALESCE(cc.stage, 'lead')
                                          ORDER BY {'cc.next_reminder_at ASC,' if due_only else ''} (cc.next_reminder_at IS NOT NULL AND cc.next_reminder_at <= NOW()) DESC,
                     COALESCE(cc.last_interaction_at, cc.updated_at) DESC NULLS LAST, cc.id DESC) AS rn
                       , COUNT(*) OVER (PARTITION BY COALESCE(cc.stage, 'lead')) AS stage_total
                FROM contact_crm cc
                JOIN unified_contacts uc
                  ON uc.id = cc.contact_id AND uc.owner_id = cc.owner_id
                WHERE cc.owner_id = $1{' AND ' + DUE_CARDS_WHERE if due_only else ''}{_FIND_CARDS if needle else ''}
            ) t WHERE rn <= $2""",
        owner_id, per_stage, *([f"%{needle}%"] if needle else []),
    ))
    by_stage: dict[str, list] = {}
    # Сколько контактов этапа подходит под поиск — считает БАЗА тем же
    # запросом (окно по этапу), а не экран по загруженной странице.
    found: dict[str, int] = {}
    if needle or due_only:
        for r in rows:
            found[r["stage"]] = int(dict(r).get("stage_total") or 0)
    # Деньги колонки под поиском — тоже по найденным: сумма воронки целиком
    # над тремя найденными карточками была бы красивой и неверной. Валюты не
    # складываются, суммы идут ПО ВАЛЮТАМ.
    found_money: dict[str, dict[str, float]] = {}
    if needle or due_only:
        for r in await pool.fetch(
            f"""SELECT COALESCE(cc.stage, 'lead') AS stage,
                       UPPER(COALESCE(cc.currency, $2)) AS cur,
                       COALESCE(SUM(cc.deal_value), 0) AS total
                  FROM contact_crm cc
                  JOIN unified_contacts uc
                    ON uc.id = cc.contact_id AND uc.owner_id = cc.owner_id
                 WHERE cc.owner_id = $1{' AND ' + DUE_CARDS_WHERE if due_only else ''}{_FIND_CARDS if needle else ''}
                 GROUP BY 1, 2""",
                owner_id, main_currency, *([f"%{needle}%"] if needle else [])):
            val = float(r["total"] or 0)
            if val:
                cur = found_money.setdefault(r["stage"], {})
                cur[r["cur"]] = cur.get(r["cur"], 0.0) + val
    # Счёт «пора» по карточкам воронки — отдельным лёгким запросом, и всегда:
    # число нужно самому чипу, когда отбор ещё не включён.
    due_cards = await pool.fetchval(
        f"""SELECT COUNT(*) FROM contact_crm cc
             JOIN unified_contacts uc
               ON uc.id = cc.contact_id AND uc.owner_id = cc.owner_id
            WHERE cc.owner_id = $1 AND {DUE_CARDS_WHERE}""", owner_id) or 0
    # Под отбором «без движения» карточек воронки нет вовсе: срок без движения
    # считается только у сделок, и показывать рядом контакты значило бы выдать
    # их за отобранные. Экран говорит об этом словами, а не прячет молча.
    page_rows = [] if stale_only else list(rows)
    page_cards = [card_payload(r) for r in page_rows]
    # Ночь у клиента — только по карточкам СТРАНИЦЫ: контактов у владельца
    # десятки тысяч, на доску уходит по странице на колонку.
    await night_of_cards(pool, owner_id, page_rows, page_cards)
    await quiet_of_cards(pool, owner_id, page_rows, page_cards)
    for r, card in zip(page_rows, page_cards):
        by_stage.setdefault(r["stage"], []).append(card)
    stages = list(summary.get("stages", []))
    known = {s["stage"] for s in stages}
    # Простая сделка на этапе, которого нет в списке (старая строка), не
    # прячется: иначе в итоге она есть, а ни в одной колонке её нет.
    for st in deals:
        if st not in known:
            stages.append({"stage": st, "label": st, "count": 0, "by_currency": {}})
    columns = []
    for s in stages:
        cards = by_stage.get(s["stage"], [])
        d = deals.get(s["stage"]) or {"count": 0, "stale_count": 0, "due_count": 0, "by_currency": {}, "cards": []}
        money = dict(found_money.get(s["stage"], {}) if needle
                     else (s.get("by_currency") or {}))
        for cur, val in d["by_currency"].items():
            money[cur] = money.get(cur, 0.0) + val
        columns.append({
            "stage": s["stage"],
            "label": s["label"],
            "count": 0 if stale_only else (int(found.get(s["stage"], 0))
                                           if (needle or due_only) else int(s["count"])),
            "by_currency": money,
            "cards": cards,
            "has_more": (not stale_only) and (int(found.get(s["stage"], 0))
                                              if (needle or due_only) else int(s["count"])) > len(cards),
            "deals": d["cards"],
            "deal_count": (int(d.get("stale_count") or 0) if stale_only
                           else (int(d.get("due_count") or 0) if due_only else int(d["count"]))),
            "deals_has_more": (int(d.get("stale_count") or 0) if stale_only
                               else (int(d.get("due_count") or 0) if due_only
                                     else int(d["count"]))) > len(d["cards"]),
            # Сколько сделок этапа стоят без движения — точно, по всей базе.
            "stale_count": int(d.get("stale_count") or 0),
        })
    return {
        "columns": columns,
        "total": 0 if stale_only else (sum(found.values()) if (needle or due_only)
                                       else int(summary.get("total") or 0)),
        "stale_only": bool(stale_only),
        # Экран должен знать, что искал СЕРВЕР: иначе он снова начал бы
        # отбирать загруженные карточки и звать это поиском.
        "query": needle,
        # Под отбором в шапке стоит число отобранных, а не всех: иначе
        # «сделок 120» над семью карточками выдавало бы отбор за всю доску.
        "deals_total": sum(int(d.get("stale_count") or 0) if stale_only
                           else (int(d.get("due_count") or 0) if due_only else int(d["count"]))
                           for d in deals.values()),
        "stale_total": sum(int(d.get("stale_count") or 0) for d in deals.values()),
        # Сколько карточек ждут действия ПРЯМО СЕЙЧАС — точно, по всей базе:
        # контакты воронки и простые сделки вместе. Чип с числом по странице
        # звал бы в отбор, в котором лежит другое.
        "due_only": bool(due_only),
        "due_total": int(due_cards) + sum(int(d.get("due_count") or 0) for d in deals.values()),
        "reminders_7d": int(summary.get("reminders_7d") or 0),
        "per_stage": per_stage,
        "currency": main_currency,
    }


# Карточек на колонку в файле. Доска — обзор, файл — весь срез: тысяча
# карточек на этап покрывает воронку живого продавца, а обрезка не молчит.
BOARD_EXPORT = 1000

# Вид карточки в файле. Два вида в одной колонке живут и на экране, и файл
# обязан их различать: иначе «Сделка без названия» и контакт в воронке
# читаются как одна строка.
KIND_CARD = "Контакт в воронке"
KIND_DEAL = "Сделка"


def _day(v) -> str:
    """Дата из значения выгрузки (ISO-строка): только день, без времени."""
    return str(v or "")[:10]


def board_csv(columns: list[dict], stale_only: bool = False, needle: str = "") -> bytes:
    """Доска сделок одним файлом: колонка за колонкой, строка на карточку. ЧИСТАЯ.

    Доска хороша, пока смотришь в неё. Разложить воронку по этапам, отдать её
    управляющему, сверить суммы в таблице или просто распечатать на планёрку
    было нельзя вовсе: единственным носителем был экран телефона.

    Файл собирается из ТОГО ЖЕ ответа ручки доски, то есть под тем же отбором
    и тем же поиском. Иначе владелец ищет «Иванов», забирает файл и получает
    всю базу — экран и файл начали бы говорить разное.

    Подписи этапов берутся из колонок ответа, а не из второго словаря: второй
    словарь разошёлся бы с первым.
    """
    import io

    from services.security import safe_csv_writer

    buf = io.StringIO()
    w = safe_csv_writer(buf, delimiter=";")
    # Шапка файла говорит, что в нём лежит: файл уходит из мини-аппа и
    # читается без него, поэтому отбор обязан быть написан внутри.
    if stale_only:
        w.writerow([f"Отбор: только сделки без движения ({STALE_DAYS} дней и больше)"])
    if needle:
        w.writerow([f"Поиск: {needle}"])
    w.writerow(["Этап", "Вид", "Название", "Ник", "Компания или контакт",
                "Сумма", "Валюта", "Без движения, дней", "Напоминание",
                "Последнее касание", "Заметка"])
    for col in columns:
        label = str(col.get("label") or col.get("stage") or "")
        for c in col.get("cards") or []:
            w.writerow([
                label, KIND_CARD,
                str(c.get("name") or ""),
                ("@" + str(c["username"]).lstrip("@")) if c.get("username") else "",
                str(c.get("company") or ""),
                float(c.get("deal_value") or 0), str(c.get("currency") or ""),
                "",
                str(c.get("next_reminder_text") or ""),
                _day(c.get("last_interaction_at")),
                str(c.get("last_message_preview") or ""),
            ])
        for d in col.get("deals") or []:
            stale = d.get("stale")
            w.writerow([
                label, KIND_DEAL,
                str(d.get("title") or ""),
                "",
                str(d.get("contact") or ""),
                float(d.get("value") or 0), str(d.get("currency") or ""),
                "" if stale is None else int(stale),
                "",
                _day(d.get("updated_at")),
                str(d.get("notes") or ""),
            ])
        # Обрезка по колонке называется в самой колонке: иначе владелец
        # примет первую тысячу карточек этапа за весь этап.
        shown = len(col.get("cards") or []) + len(col.get("deals") or [])
        whole = int(col.get("count") or 0) + int(col.get("deal_count") or 0)
        if whole > shown:
            w.writerow([label, f"… и ещё {whole - shown}: в файле первые {shown}"])
    return buf.getvalue().encode("utf-8-sig")


async def load_column(pool, owner_id: int, stage: str, limit: int, offset: int,
                      needle: str = "") -> dict:
    """Следующая страница одной колонки. Под поиском — страница НАЙДЕННЫХ.

    Без этого «Показать ещё» выводило бы из-под поиска: доска отобрана, а
    добор приходит какой попало, и владелец читает это как «поиск сбился».
    """
    find = ("" if not needle else
            " AND (uc.display_name ILIKE $5 OR uc.first_name ILIKE $5 "
            "      OR uc.last_name ILIKE $5 OR uc.username ILIKE $5 "
            "      OR uc.company ILIKE $5)")
    extra = [f"%{needle}%"] if needle else []
    rows = await pool.fetch(
        f"""SELECT {_CARD_COLUMNS}
            FROM contact_crm cc
            JOIN unified_contacts uc
              ON uc.id = cc.contact_id AND uc.owner_id = cc.owner_id
            WHERE cc.owner_id = $1 AND COALESCE(cc.stage, 'lead') = $2{find}
            ORDER BY (cc.next_reminder_at IS NOT NULL AND cc.next_reminder_at <= NOW()) DESC,
                     COALESCE(cc.last_interaction_at, cc.updated_at) DESC NULLS LAST, cc.id DESC
            LIMIT $3 OFFSET $4""",
        owner_id, stage, limit, offset, *extra,
    )
    total = await pool.fetchval(
        "SELECT COUNT(*) FROM contact_crm cc "
        "JOIN unified_contacts uc ON uc.id = cc.contact_id AND uc.owner_id = cc.owner_id "
        f"WHERE cc.owner_id = $1 AND COALESCE(cc.stage, 'lead') = $2{find.replace('$5', '$3')}",
        owner_id, stage, *extra,
    )
    cards = [card_payload(r) for r in rows]
    await night_of_cards(pool, owner_id, rows, cards)
    await quiet_of_cards(pool, owner_id, rows, cards)
    return {
        "stage": stage,
        "cards": cards,
        "total": int(total or 0),
        "has_more": offset + len(cards) < int(total or 0),
    }


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать ручку канбана сделок на приложении мини-аппа."""
    from services.contacts_hub.crm_engine import STAGE_LABELS
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err,
        _get_uid,
        _json_resp,
        _list_limit,
        _list_offset,
    )

    async def crm_board(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, BOARD_PAGE_DEFAULT, BOARD_PAGE_MAX)
        stage = (request.query.get("stage") or "").strip()
        try:
            if stage:
                # Чужая стадия — ошибка запроса, а не пустая колонка: пустая
                # выглядела бы правдой («там никого»).
                if stage not in STAGE_LABELS:
                    return _err("Неизвестная стадия сделки", 400)
                col = await load_column(pool, uid, stage, limit, _list_offset(request),
                                        needle_of(request.query.get("q")))
                # Итог и признак продолжения называются здесь, в ответе ручки:
                # колонка с потолком, которая молчит о нём, выглядела бы всей.
                return _json_resp({"stage": col["stage"], "cards": col["cards"],
                                   "total": col["total"], "has_more": col["has_more"]})
            # «⏳ Без движения» — отбор ЧИТАЮЩИЙ: иначе экран отбирал бы
            # загруженные карточки, а забытые как раз не влезают в первую
            # страницу колонки. Значение приходит всегда и на одном месте.
            stale_only = (request.query.get("stale") or "").strip() in ("1", "true", "yes")
            # «⏰ Пора» — тоже ЧИТАЮЩИЙ отбор: экран отбирал загруженные
            # карточки, то есть «пора троим» значило «троим среди первой
            # страницы колонки».
            due_only = (request.query.get("due") or "").strip() in ("1", "true", "yes")
            b = await load_board(pool, uid, limit, await owner_main_currency(pool, uid),
                                 stale_only, needle_of(request.query.get("q")),
                                 due_only)
            # У каждой колонки свой count и has_more (load_board), а у доски —
            # общий итог: контакты в воронке и простые сделки отдельно.
            return _json_resp({"columns": b["columns"], "total": b["total"],
                               "deals_total": b["deals_total"],
                               "reminders_7d": b["reminders_7d"],
                               "per_stage": b["per_stage"],
                               "stale_only": b["stale_only"],
                               "query": b["query"],
                               "stale_total": b["stale_total"],
                               "due_only": b["due_only"],
                               "due_total": b["due_total"],
                               "currency": b["currency"]})
        except Exception as exc:
            log.exception("crm_board uid=%s stage=%s", uid, stage or "-")
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать доску сделок.")

    async def crm_board_csv(request: web.Request) -> web.Response:
        """Доска сделок файлом: сверить суммы в таблице, отдать, распечатать.

        Отбор и поиск берутся ТЕ ЖЕ, что на экране, и считает их та же
        ``load_board``: вторая сборка среза разошлась бы с первой.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        stale_only = (request.query.get("stale") or "").strip() in ("1", "true", "yes")
        needle = needle_of(request.query.get("q"))
        try:
            # Потолок у файла свой и называется здесь: доска отдаёт страницу
            # колонки, а файл — весь этап, насколько хватает потолка.
            b = await load_board(pool, uid, BOARD_EXPORT,
                                 await owner_main_currency(pool, uid),
                                 stale_only, needle)
        except Exception:
            # Молчаливая пятисотка — поломка, о которой не узнает никто.
            log.exception("crm_board_csv uid=%s", uid)
            return _err("Не удалось собрать файл доски сделок.", 500)
        rows = sum(len(c.get("cards") or []) + len(c.get("deals") or [])
                   for c in b["columns"])
        if not rows:
            return _err("По этому отбору карточек нет: собирать нечего", 404)
        return web.Response(
            body=board_csv(b["columns"], stale_only, needle),
            content_type="text/csv", headers={
                "Content-Disposition": 'attachment; filename="infragram-board.csv"',
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    async def crm_funnel_analytics(request: web.Request) -> web.Response:
        """Аналитика воронки: конверсия, время в стадии, застрявшие, прогноз
        (services/crm_funnel_analytics). Окно — 30/90/180/365 дней."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        raw = (request.query.get("days") or "").strip()
        try:
            from services import crm_funnel_analytics as fa
            days = int(raw) if raw.isdigit() else fa.DEFAULT_WINDOW
            if days not in fa.WINDOWS:
                return _err("Окно отчёта — 30, 90, 180 или 365 дней", 400)
            return _json_resp(await fa.report(pool, uid, days))
        except Exception as exc:
            log.exception("crm_funnel_analytics uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось посчитать аналитику воронки.")

    app.router.add_get("/api/miniapp/crm/board", crm_board)
    app.router.add_get("/api/miniapp/crm/board.csv", crm_board_csv)
    app.router.add_get("/api/miniapp/crm/funnel_analytics", crm_funnel_analytics)
