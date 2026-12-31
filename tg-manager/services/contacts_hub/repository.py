from __future__ import annotations
import json
import logging
import re
import uuid
from datetime import date as _date, datetime, timezone
from typing import Optional

import asyncpg

log = logging.getLogger(__name__)

# jsonb-колонки asyncpg отдаёт СТРОКОЙ (кодек jsonb не зарегистрирован), а фронт
# ждёт массив/объект: c.phones.join(...) на строке падает «join is not a
# function». Разбираем на границе чтения — единый контракт для всех читателей.
_JSON_LIST_FIELDS = ('phones', 'emails', 'websites', 'addresses')
_JSON_OBJ_FIELDS = ('custom_fields', 'digital_footprint')


def _parse_json_fields(d: dict) -> dict:
    for f in _JSON_LIST_FIELDS:
        v = d.get(f)
        if isinstance(v, str):
            try:
                d[f] = json.loads(v)
            except (ValueError, TypeError):
                d[f] = []
        elif v is None:
            d[f] = []
    for f in _JSON_OBJ_FIELDS:
        v = d.get(f)
        if isinstance(v, str):
            try:
                d[f] = json.loads(v)
            except (ValueError, TypeError):
                d[f] = {}
    return d


# Условие «есть адрес, по которому до человека достать» — ОДНО на два места:
# на плитку-счётчик (get_contact_stats) и на срез списка (_segment_where).
# Пока они были написаны по отдельности, плитка «📱 Телефон» показывала число,
# которое ни во что не открывалось, а разойтись им ничто не мешало: счётчик
# считал бы одно, а срез показывал другое, и это заметил бы только владелец.
HAS_PHONE_SQL = "phones IS NOT NULL AND phones <> '[]'::jsonb"
HAS_USERNAME_SQL = "username IS NOT NULL AND username <> ''"


CRM_OPEN_SLICE = '__open__'


# Клиент CRM. У бота ник всегда кончается на «bot», у группы и канала id
# отрицательный — такие строки клиентами не считаются, даже если попали в
# справочник из адресной книги аккаунта. Остальные — если есть след разговора
# с бизнесом или строка воронки. Подзапросы IN — хэш на владельца, а не
# перебор на каждую строку справочника. $1 — владелец.
CRM_PEOPLE_SQL = (
    "(telegram_user_id IS NULL OR telegram_user_id > 0) "
    "AND COALESCE(username, '') NOT ILIKE '%bot' "
    "AND (id IN (SELECT cc.contact_id FROM contact_crm cc WHERE cc.owner_id = $1) "
    "OR custom_fields ? 'crm_client' OR custom_fields ? 'legacy_crm_id' "
    "OR telegram_user_id IN (SELECT v.chat_id FROM vault_messages v "
    "WHERE v.owner_id = $1 AND v.direction = 'in') "
    "OR telegram_user_id IN (SELECT d.customer_chat_id FROM bot_sales_dialogs d "
    "WHERE d.owner_id = $1) "
    "OR telegram_user_id IN (SELECT s.user_id FROM relay_sessions s "
    "JOIN managed_bots b ON b.bot_id = s.bot_id WHERE b.added_by = $1))")


def _segment_where(owner_id, f: dict, *, crm_open_only=False):
    """Единый конструктор WHERE для среза контактов — общий для списка
    (get_contacts) и резолвера сегмента (resolve_segment/count_segment), чтобы
    фильтр «что вижу в списке» и «на что применяю действие» ГАРАНТИРОВАННО
    совпадали. Возвращает (where_sql, params, next_idx). Колонки неквалифицированы
    (одна таблица unified_contacts); коррелированные подзапросы — по .id.
    """
    conds = ['owner_id = $1']
    params = [owner_id]
    idx = 2
    # Личные/исключённые контакты не попадают в РАБОЧИЙ срез (рассылки/инвайты по
    # сегменту). По умолчанию исключаем; просмотр списка передаёт include_excluded,
    # а управление личными — excluded_only.
    if f.get('excluded_only'):
        conds.append('excluded = TRUE')
    elif not f.get('include_excluded'):
        conds.append('excluded = FALSE')
    # Активность в Telegram. Жалоба владельца: «модули, которые используют
    # контакты для работы, берут в работу тех, кто был в сети „давно“, хотя это
    # значит, что аккаунт неактивен». Статус пишет парсер (account_manager.
    # _classify_last_seen): online/recently/last_week/last_month — активные,
    # берём. 'offline' с ТОЧНЫМ временем старше 30 дней — заходил давно, в
    # РАБОЧИЙ срез (рассылки/инвайты) его не берём. Нет данных (NULL/unknown/
    # offline без времени) — не отсекаем (fail-open: не выбрасываем контакт,
    # про которого ничего не знаем). Просмотр списка передаёт include_inactive.
    if not f.get('include_inactive'):
        conds.append(
            "NOT (last_seen_type = 'offline' AND last_seen_at IS NOT NULL "
            "AND last_seen_at < now() - interval '30 days')")
    if f.get('search'):
        # Поиск по словам, а не по фразе целиком, и С ТЕГАМИ.
        #
        # ЧТО БЫЛО: одно условие `ILIKE '%вся фраза%'` по семи колонкам. Два
        # следствия, оба выглядели как «контакта нет»:
        #  * «петров иван» не находило Ивана Петрова — такой подстроки нет ни в
        #    одной колонке (спасало только display_name, если порядок совпал);
        #  * тег не искался вообще. Владелец помечает контакты тегом `vip`,
        #    набирает «vip» в поиске и не находит никого, хотя поиск в БОТЕ по
        #    тегам ищет (search_engine). Та же база, тот же тег, разный ответ.
        #
        # Теперь: каждое слово обязано где-то совпасть (И между словами), а
        # совпадением считается и точный тег. Условие собирается ЗДЕСЬ, то есть
        # остаётся общим для списка и для рабочего среза: «что вижу» и «на что
        # применяю действие» по-прежнему считаются одним запросом.
        #
        # ОПЕРАТОРЫ. `@ник`, `#тег`, `company:`, `phone:` понимал только поиск
        # БОТА (search_engine.search_contacts); список мини-аппа — нет, и
        # подсказки о них не было ни в одном поле. Владелец, набравший `#vip` в
        # единственном поле поиска хаба, не находил никого: тот же тег, та же
        # база, разный ответ — ровно та жалоба, что и про теги выше, только на
        # уровень глубже. Разбор и условия берутся из search_engine, чтобы у
        # двух поисков было одно поведение, а не две копии правил.
        from services.contacts_hub.search_engine import (
            build_operator_conditions, parse_operators)
        parsed, rest = parse_operators(str(f['search']))
        op_conds, op_params, idx = build_operator_conditions(parsed, idx)
        conds.extend(op_conds)
        params.extend(op_params)
        words = [w for w in re.split(r'\s+', rest.strip().lower()) if w]
        for w in words:
            conds.append(
                f'(first_name ILIKE ${idx} OR last_name ILIKE ${idx} OR '
                f'username ILIKE ${idx} OR display_name ILIKE ${idx} OR '
                f'CAST(telegram_user_id AS TEXT) ILIKE ${idx} OR '
                f'notes ILIKE ${idx} OR company ILIKE ${idx} OR '
                # Телефон: вкладка «Клиенты» CRM искала по нему, а теперь
                # она читает эти же «Контакты» (одна база людей, 09.11.2026).
                f'phones::text ILIKE ${idx} OR '
                f'${idx + 1} = ANY(tags))')
            params.append(f'%{w}%')
            params.append(w)
            idx += 2
    if f.get('favorite_only'):
        conds.append('is_favorite = TRUE')
    if f.get('premium_only'):
        conds.append('is_premium = TRUE')
    if f.get('mutual_only'):
        conds.append('is_mutual = TRUE')
    if f.get('multi_only'):
        conds.append('(SELECT COUNT(*) FROM contact_sources WHERE contact_id = unified_contacts.id) > 1')
    # «С телефоном» / «С ником» — то же условие, что и у одноимённых плиток.
    if f.get('with_phone_only'):
        conds.append('(' + HAS_PHONE_SQL + ')')
    if f.get('with_username_only'):
        conds.append('(' + HAS_USERNAME_SQL + ')')
    if f.get('account_id'):
        conds.append(f'EXISTS (SELECT 1 FROM contact_sources WHERE contact_id = unified_contacts.id AND account_id = ${idx})')
        params.append(f['account_id']); idx += 1
    if f.get('tag'):
        conds.append(f'${idx} = ANY(tags)')
        params.append(f['tag']); idx += 1
    if f.get('group_id'):
        conds.append(f'EXISTS (SELECT 1 FROM contact_group_members WHERE contact_id = unified_contacts.id AND group_id = ${idx})')
        params.append(f['group_id']); idx += 1
    # Пол: 'm'/'f' — точное совпадение; 'unknown' — не определён (NULL).
    g = f.get('gender')
    if g in ('m', 'f'):
        conds.append(f'gender = ${idx}'); params.append(g); idx += 1
    elif g == 'unknown':
        conds.append('gender IS NULL')
    # «Только в воронке» — у человека есть строка CRM (любая стадия). Список
    # «Клиенты» без этого среза был всем справочником подряд: клиенты тонули
    # среди тысяч людей, у которых сделки нет и не было.
    if f.get('in_crm'):
        conds.append('EXISTS (SELECT 1 FROM contact_crm cc WHERE cc.contact_id = unified_contacts.id)')
    # «Просрочено»: напоминание уже наступило — то же условие, что у
    # crm_engine.count_crm_overdue (число на чипе = строки в срезе).
    if f.get('crm_cold'):
        from services.contacts_hub.crm_engine import COLD_SQL
        conds.append('EXISTS (SELECT 1 FROM contact_crm cc WHERE cc.contact_id = unified_contacts.id '
                     'AND ' + COLD_SQL + ')')
    # «Нарушены обещания»: открытое обещание с прошедшим сроком — то же
    # условие, что у crm_promises.count_broken.
    if f.get('crm_promises'):
        from services.crm_promises import BROKEN_SQL
        conds.append('EXISTS (SELECT 1 FROM crm_promises p WHERE p.contact_id = unified_contacts.id '
                     'AND p.owner_id = unified_contacts.owner_id AND ' + BROKEN_SQL + ')')
    # «Ждут товар»: клиент просил то, чего нет, и сам попросил сообщить.
    if f.get('crm_wishes'):
        from services.crm_promises import WISH_SQL
        conds.append('EXISTS (SELECT 1 FROM crm_wishes w WHERE w.contact_id = unified_contacts.id '
                     'AND w.owner_id = unified_contacts.owner_id AND ' + WISH_SQL + ')')
    # «Клиенты» CRM — люди, которые пришли к бизнесу, а не весь справочник:
    # в воронке, заведены во вкладке «Клиенты» или сами писали (бизнес-чат,
    # бот-продавец, ретранслятор). Боты и чаты клиентами не бывают.
    if f.get('crm_people'):
        conds.append(CRM_PEOPLE_SQL)
    if f.get('crm_due'):
        conds.append('EXISTS (SELECT 1 FROM contact_crm cc WHERE cc.contact_id = unified_contacts.id '
                     'AND cc.next_reminder_at < NOW())')
    # CRM-стадия — из отдельной таблицы contact_crm.
    if crm_open_only:
        conds.append("EXISTS (SELECT 1 FROM contact_crm cc WHERE cc.owner_id = $1 "
                     "AND cc.contact_id = unified_contacts.id "
                     "AND COALESCE(cc.stage, 'lead') NOT IN ('won', 'lost'))")
    if f.get('crm_stage'):
        conds.append(f'EXISTS (SELECT 1 FROM contact_crm cc WHERE cc.contact_id = unified_contacts.id AND cc.stage = ${idx})')
        params.append(f['crm_stage']); idx += 1
    return ' AND '.join(conds), params, idx


async def get_contacts(pool, owner_id, search=None, tag=None, group_id=None,
                       favorite_only=False, premium_only=False, multi_only=False,
                       mutual_only=False, gender=None, crm_stage=None,
                       account_id=None, excluded_only=False,
                       with_phone_only=False, with_username_only=False,
                       in_crm=False, crm_due=False, crm_cold=False, crm_promises=False, crm_wishes=False, sort_by='first_name', limit=100, offset=0,
                       with_crm=False, *, crm_open_only=False, crm_people=False) -> dict:
    # Просмотр списка показывает ВСЕ контакты (в т.ч. личные — их надо видеть и
    # уметь снять пометку); excluded_only — режим управления только личными.
    filters = {'search': search, 'tag': tag, 'group_id': group_id,
               'favorite_only': favorite_only, 'premium_only': premium_only,
               'multi_only': multi_only, 'mutual_only': mutual_only,
               'gender': gender, 'crm_stage': crm_stage, 'account_id': account_id,
               'excluded_only': excluded_only,
               'with_phone_only': with_phone_only,
               'with_username_only': with_username_only,
               'in_crm': in_crm, 'crm_due': crm_due, 'crm_cold': crm_cold,
               'crm_promises': crm_promises, 'crm_wishes': crm_wishes,
               'crm_people': crm_people,
               'include_excluded': not excluded_only,
               # Просмотр списка показывает ВСЕ контакты, в т.ч. давно
               # неактивных — их надо видеть. Фильтр активности нужен только
               # рабочему срезу (рассылки/инвайты через resolve_segment).
               'include_inactive': True}
    where, params, idx = _segment_where(owner_id, filters, crm_open_only=crm_open_only)
    sort_map = {
        'name': 'first_name, last_name',
        'username': 'username',
        'accounts': '(SELECT COUNT(*) FROM contact_sources WHERE contact_id = unified_contacts.id) DESC',
        'discovered': 'discovered_at DESC',
        'synced': 'last_synced_at DESC',
        'changed': 'last_changed_at DESC',
        # Сортировка читает сделку только того же владельца: уникальна
        # пара (owner_id, contact_id), а не сам contact_id.
        'reminder': ('(SELECT cc.next_reminder_at FROM contact_crm cc '
                     'WHERE cc.owner_id = unified_contacts.owner_id '
                     'AND cc.contact_id = unified_contacts.id) ASC NULLS LAST'),
        'touched': ('(SELECT cc.last_interaction_at FROM contact_crm cc '
                    'WHERE cc.owner_id = unified_contacts.owner_id '
                    'AND cc.contact_id = unified_contacts.id) DESC NULLS LAST'),
    }
    # Добивочный уникальный ключ обязателен: список листается по offset
    # («Показать ещё»), а все сортировки выше НЕУНИКАЛЬНЫ — тёзки, пустые
    # имена, одинаковые даты. Порядок внутри равных значений Postgres не
    # обещает, и строка, изменившаяся между запросами страниц (а их пишет и
    # синхронизация, и сам владелец), переезжает. Без добивки проход по
    # списку показывал одного человека дважды, а другого — ни разу: проверено
    # живьём в tests/test_paging_does_not_skip_or_repeat_people.py.
    order = sort_map.get(sort_by, 'first_name') + ', id'
    params.extend([limit, offset])
    rows = await pool.fetch(f'SELECT * FROM unified_contacts WHERE {where} ORDER BY {order} LIMIT ${idx} OFFSET ${idx+1}', *params)
    total = await pool.fetchval(f'SELECT COUNT(*) FROM unified_contacts WHERE {where}', *params[:-2])
    contacts = [_parse_json_fields(dict(r)) for r in rows]
    if with_crm and contacts:
        # Стадия, сумма и ближайшее напоминание — в строке списка. Раньше в
        # списке были только имя и теги, а чтобы узнать, на каком этапе
        # клиент, его приходилось открывать по одному.
        from services.contacts_hub.crm_engine import crm_summaries
        crm = await crm_summaries(pool, owner_id, [c['id'] for c in contacts])
        for c in contacts:
            c['crm'] = crm.get(str(c['id']))
    return {'contacts': contacts, 'total': total}


async def count_segment(pool, owner_id, filters: dict) -> int:
    """Сколько контактов в срезе по фильтру (для превью до действия)."""
    where, params, _ = _segment_where(owner_id, filters)
    return int(await pool.fetchval(
        f'SELECT COUNT(*) FROM unified_contacts WHERE {where}', *params) or 0)


_SEG_FILTER_KEYS = ("search", "tag", "group_id", "favorite_only", "premium_only",
                    "multi_only", "mutual_only", "gender", "crm_stage", "account_id",
                    "with_phone_only", "with_username_only")


def _clean_filters(filters: dict) -> dict:
    """Оставить только валидные ключи фильтра (то, что понимает _segment_where)."""
    return {k: filters[k] for k in _SEG_FILTER_KEYS if filters.get(k) not in (None, "", False)}


async def save_segment(pool, owner_id, name: str, filters: dict) -> int:
    name = (name or "").strip()[:80] or "Сегмент"
    import json as _json
    return int(await pool.fetchval(
        "INSERT INTO saved_segments(owner_id, name, filters) VALUES($1,$2,$3::jsonb) RETURNING id",
        owner_id, name, _json.dumps(_clean_filters(filters or {}))))


async def list_segments(pool, owner_id) -> list[dict]:
    """Сохранённые сегменты владельца + актуальный размер каждого (live count)."""
    import json as _json
    rows = await pool.fetch(
        "SELECT id, name, filters, created_at FROM saved_segments WHERE owner_id=$1 "
        "ORDER BY created_at DESC", owner_id)
    out = []
    for r in rows:
        f = r["filters"]
        if isinstance(f, str):
            try: f = _json.loads(f)
            except Exception: f = {}
        out.append({"id": int(r["id"]), "name": r["name"], "filters": f, "count": None})
    counts = await count_segments(pool, owner_id, [s["filters"] or {} for s in out])
    for s, n in zip(out, counts):
        s["count"] = n
    return out


_PARAM_RE = re.compile(r"\$(\d+)\b")
_SEGMENTS_PER_PASS = 40


async def count_segments(pool, owner_id, filters_list: list[dict]) -> list[int | None]:
    """Размеры нескольких срезов ОДНИМ проходом по контактам владельца.

    Список сохранённых сегментов считал `count_segment` на каждый сегмент:
    столько проходов по `unified_contacts` владельца, сколько у него
    сегментов (на 30 000 контактов ~7 мс на проход, и экран рос линейно).
    Здесь условие каждого сегмента — тот же `_segment_where`, только его
    параметры перенумерованы, и все счётчики идут в одном SELECT через
    `COUNT(*) FILTER`. Сбой общего запроса (например, один сегмент с
    испорченным фильтром) — поштучный счёт, как раньше: кривой сегмент
    получает None, остальные — свои числа.
    """
    out: list[int | None] = [None] * len(filters_list)
    for start in range(0, len(filters_list), _SEGMENTS_PER_PASS):
        chunk = filters_list[start:start + _SEGMENTS_PER_PASS]
        params: list = [owner_id]
        cols = []
        try:
            for i, f in enumerate(chunk):
                where, p, _ = _segment_where(owner_id, f or {})
                base = len(params)
                where = _PARAM_RE.sub(lambda m, b=base: f"${int(m.group(1)) + b}", where)
                params.extend(p)
                cols.append(f"COUNT(*) FILTER (WHERE {where}) AS c{i}")
            row = await pool.fetchrow(
                f"SELECT {', '.join(cols)} FROM unified_contacts WHERE owner_id = $1",
                *params)
            if row is None:
                raise LookupError("пустой ответ общего счёта")
            for i in range(len(chunk)):
                out[start + i] = int(row[f"c{i}"] or 0)
        except Exception:
            log.debug("count_segments: общий счёт не прошёл, считаю поштучно", exc_info=True)
            for i, f in enumerate(chunk):
                try:
                    out[start + i] = await count_segment(pool, owner_id, f or {})
                except Exception:
                    out[start + i] = None
    return out


async def get_segment_filters(pool, owner_id, segment_id: int) -> dict | None:
    import json as _json
    row = await pool.fetchrow(
        "SELECT filters FROM saved_segments WHERE id=$1 AND owner_id=$2", segment_id, owner_id)
    if not row:
        return None
    f = row["filters"]
    if isinstance(f, str):
        try: f = _json.loads(f)
        except Exception: f = {}
    return f or {}


async def update_segment(pool, owner_id, segment_id: int, *, name=None,
                         filters=None) -> dict | None:
    """Переименовать сегмент и/или обновить его отбор.

    У сохранённого сегмента было только два конца жизни: создать и удалить.
    Опечатку в названии и отбор, который перестал подходить, владелец мог
    исправить лишь «удалить и сохранить заново» — и терял сегмент везде, где
    на него уже ссылались. Ответ возвращает то, что ЛЕЖИТ в базе после
    записи, а не то, что прислал экран. Пропавший сегмент — None.
    """
    import json as _json
    sets, params = [], [segment_id, owner_id]
    if name is not None:
        clean = (name or "").strip()[:80]
        if not clean:
            raise ValueError("Укажите название сегмента")
        params.append(clean)
        sets.append(f"name=${len(params)}")
    if filters is not None:
        params.append(_json.dumps(_clean_filters(filters or {})))
        sets.append(f"filters=${len(params)}::jsonb")
    if not sets:
        raise ValueError("Нечего менять: ни названия, ни отбора")
    await pool.execute(
        f"UPDATE saved_segments SET {', '.join(sets)} WHERE id=$1 AND owner_id=$2",
        *params)
    row = await pool.fetchrow(
        "SELECT id, name, filters FROM saved_segments WHERE id=$1 AND owner_id=$2",
        segment_id, owner_id)
    if not row:
        return None
    f = row["filters"]
    if isinstance(f, str):
        try:
            f = _json.loads(f)
        except Exception:
            f = {}
    return {"id": int(row["id"]), "name": row["name"], "filters": f or {}}


async def delete_segment(pool, owner_id, segment_id: int) -> bool:
    res = await pool.execute(
        "DELETE FROM saved_segments WHERE id=$1 AND owner_id=$2", segment_id, owner_id)
    return not str(res).endswith(" 0")


async def resolve_segment(pool, owner_id, filters: dict, limit: int = 5000) -> list:
    """Срез контактов для массового действия: только поля, нужные для адресации
    (username / telegram_user_id / phones). Тот же WHERE, что и у списка."""
    where, params, idx = _segment_where(owner_id, filters)
    params.append(limit)
    rows = await pool.fetch(
        'SELECT id, username, telegram_user_id, first_name, last_name, phones '
        f'FROM unified_contacts WHERE {where} ORDER BY id LIMIT ${idx}', *params)
    return [_parse_json_fields(dict(r)) for r in rows]


async def get_crm_contact_card(pool, contact_id: uuid.UUID, owner_id: int) -> dict | None:
    """CRM editor fields only, without a contact's sources, history or groups."""
    row = await pool.fetchrow(
        "SELECT id, first_name, last_name, username, company, position, phones, emails, tags, notes, updated_at "
        "FROM unified_contacts WHERE id=$1 AND owner_id=$2",
        contact_id, owner_id,
    )
    if not row:
        return None
    data = _parse_json_fields(dict(row))
    return {key: data[key] for key in row.keys()}


async def get_contact(pool, contact_id, owner_id):
    row = await pool.fetchrow('SELECT * FROM unified_contacts WHERE id=$1 AND owner_id=$2', contact_id, owner_id)
    if not row:
        return None
    sources = await pool.fetch('SELECT * FROM contact_sources WHERE contact_id=$1', contact_id)
    history = await pool.fetch('SELECT * FROM contact_history WHERE contact_id=$1 ORDER BY created_at DESC LIMIT 50', contact_id)
    groups = await pool.fetch('SELECT g.* FROM contact_groups g JOIN contact_group_members gm ON g.id = gm.group_id WHERE gm.contact_id = $1', contact_id)
    return {
        'contact': _parse_json_fields(dict(row)),
        'sources': [dict(s) for s in sources],
        'history': [dict(h) for h in history],
        'groups': [dict(g) for g in groups],
    }


async def upsert_contact(pool, owner_id, data: dict) -> str:
    """Создать контакт или обновить существующий по telegram_user_id.

    Здесь НЕТ `ON CONFLICT (owner_id, telegram_user_id)`, хотя напрашивается:
    такого ограничения в схеме нет, есть только обычный индекс. Postgres
    отвергает такой запрос на ИСПОЛНЕНИИ («no unique or exclusion constraint
    matching the ON CONFLICT specification»), а не при разборе — поэтому он
    молча падал каждый раз, сколько бы раз его ни звали. Единственный
    вызывающий — сенсор намерений: он не мог завести ни одного контакта, а
    значит и состояние воронки этому человеку писать было некуда.

    Ограничение не заводится задним числом: в боевой базе уже могут лежать
    пары-дубли, и создание уникального индекса на ней просто не пройдёт.
    Порядок тот же, что в синхронизации контактов: найти, потом обновить или
    вставить.
    """
    contact_id = data.get('id')
    tg_id = data.get('telegram_user_id')
    phones = json.dumps(data.get('phones', []))

    if not contact_id and tg_id:
        existing = await pool.fetchrow(
            'SELECT id FROM unified_contacts '
            'WHERE owner_id=$1 AND telegram_user_id=$2',
            owner_id, tg_id)
        if existing:
            contact_id = existing['id']

    if contact_id:
        row = await pool.fetchrow(
            'UPDATE unified_contacts SET '
            'username = COALESCE($3, username), '
            'first_name = COALESCE($4, first_name), '
            'last_name = COALESCE($5, last_name), '
            'display_name = COALESCE($6, display_name), '
            'phones = $7::jsonb, '
            'is_premium = $8, '
            'last_synced_at = $9, '
            'updated_at = NOW() '
            'WHERE id=$1 AND owner_id=$2 '
            'RETURNING id',
            contact_id, owner_id, data.get('username'), data.get('first_name'),
            data.get('last_name'), data.get('display_name'), phones,
            data.get('is_premium', False), data.get('last_synced_at'))
        if row:
            return row['id']
        # Строки с таким id у этого владельца нет — заводим новую ниже.

    contact_id = contact_id or str(uuid.uuid4())
    row = await pool.fetchrow(
        'INSERT INTO unified_contacts (id, owner_id, telegram_user_id, username, '
        'first_name, last_name, display_name, phones, is_premium, '
        'discovered_at, last_synced_at) '
        'VALUES ($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9,$10,$11) '
        'RETURNING id',
        contact_id, owner_id, tg_id, data.get('username'),
        data.get('first_name'), data.get('last_name'), data.get('display_name'),
        phones, data.get('is_premium', False),
        data.get('discovered_at'), data.get('last_synced_at'))
    return row['id'] if row else contact_id


async def ensure_contact_by_telegram_id(
        pool, owner_id: int, tg_user_id, *, username=None, first_name=None,
        last_name=None, display_name=None) -> str | None:
    """Найти контакт владельца по Telegram-id или создать. Одна дверь на всех.

    Контакт по tg-id искали и заводили в каждом источнике по-своему, а
    виртуальный слой ключует состояния по `unified_contacts.id`: не нашёл
    контакт — сигнал пропадал молча. Поэтому поиск и создание живут здесь, у
    самих контактов, и зовутся из источников (сенсор намерений, автоответчик).

    Возвращает id контакта или None, если создать не удалось (вызывающий
    обязан быть fail-open: сигнал важен, но обработку сообщения не ломает).
    """
    if not pool or not owner_id or not tg_user_id:
        return None
    try:
        tg_id = int(tg_user_id)
    except (TypeError, ValueError):
        return None
    try:
        row = await pool.fetchrow(
            'SELECT id FROM unified_contacts '
            'WHERE owner_id=$1 AND telegram_user_id=$2',
            int(owner_id), tg_id)
        if row:
            return row['id']
        name = display_name or ' '.join(
            part for part in (first_name, last_name) if part).strip() or None
        return await upsert_contact(pool, int(owner_id), {
            'telegram_user_id': tg_id,
            'username': username or None,
            'first_name': first_name or None,
            'last_name': last_name or None,
            'display_name': name,
            'discovered_at': datetime.now(timezone.utc),
        })
    except Exception:
        log.debug('ensure_contact_by_telegram_id failed owner=%s tg=%s',
                  owner_id, tg_user_id, exc_info=True)
        return None


# Поля карточки контакта, которые владелец правит и которые откат к версии
# обязан вернуть. Список лежал в ТРЁХ местах — здесь, в rollback_to_version и
# в сборке снимка версии, — значит поле, добавленное в одно из них, молча
# терялось в остальных: правка проходила, а откат возвращал не всё. Список
# один, и живёт он тут, в самом нижнем слое.
EDITABLE_FIELDS = (
    'first_name', 'last_name', 'username', 'display_name', 'phones', 'emails',
    'company', 'position', 'websites', 'addresses', 'birthday', 'notes', 'tags',
    'color_label', 'is_favorite', 'is_premium', 'importance_level', 'user_rating',
    'custom_fields',
)

# Поля, которые уходят в jsonb-колонки и требуют json.dumps.
_JSONB_FIELDS = ('phones', 'emails', 'websites', 'addresses', 'custom_fields')


class BadDate(ValueError):
    """Дата из ввода не разобралась: ошибка владельца, а не сбой сервера."""


def coerce_date(value):
    """None/`date` → как есть; ISO-строка → `date`; пустая строка → None.

    `birthday` — это колонка DATE, и asyncpg биндит её БЕЗ каста: строка
    роняет запрос (DataError), то есть вся правка контакта. А с экрана
    приходит ровно строка: `<input type="date">.value` — «1990-05-01».
    Поэтому день рождения в карточке не сохранялся никогда: владелец
    заполнял поле, жал «Сохранить» и получал ошибку на всей правке.
    Тот же дефект уже находили у `next_reminder_at` (см. uch_crm_reminder).
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, _date):
        return value
    s = str(value).strip()
    if not s:
        return None
    try:
        return _date.fromisoformat(s[:10])
    except (TypeError, ValueError):
        raise BadDate("Некорректная дата рождения")


def _contact_update_query(contact_id, owner_id, updates: dict):
    set_clauses = []
    params = []
    idx = 1
    for field in EDITABLE_FIELDS:
        if field in updates:
            val = updates[field]
            if field == 'birthday':
                val = coerce_date(val)
            if field in _JSONB_FIELDS:
                set_clauses.append(f'{field} = ${idx}::jsonb')
                params.append(json.dumps(val))
            elif field == 'tags':
                set_clauses.append(f'{field} = ${idx}::text[]')
                params.append(val)
            else:
                set_clauses.append(f'{field} = ${idx}')
                params.append(val)
            idx += 1
    # Strictly advance the token even if the database clock has not ticked.
    set_clauses.append("updated_at = GREATEST(clock_timestamp(), updated_at + interval '1 microsecond')")
    params.extend([contact_id, owner_id])
    query = f'UPDATE unified_contacts SET {", ".join(set_clauses)} WHERE id=${idx} AND owner_id=${idx+1}'
    return query, params


async def update_contact(pool, contact_id, owner_id, updates: dict) -> bool:
    query, params = _contact_update_query(contact_id, owner_id, updates)
    return await pool.execute(query, *params) != 'UPDATE 0'


async def update_contact_if_current(pool, contact_id, owner_id, updates: dict,
                                    expected_updated_at: datetime | None) -> datetime | None:
    query, params = _contact_update_query(contact_id, owner_id, updates)
    version = len(params) + 1
    return await pool.fetchval(
        query + f' AND updated_at IS NOT DISTINCT FROM ${version}::timestamptz RETURNING updated_at',
        *params, expected_updated_at,
    )


async def delete_contact(pool, contact_id, owner_id) -> bool:
    result = await pool.execute('DELETE FROM unified_contacts WHERE id=$1 AND owner_id=$2', contact_id, owner_id)
    return result != 'DELETE 0'


async def get_contact_groups(pool, owner_id) -> list:
    rows = await pool.fetch('SELECT g.*, COUNT(gm.contact_id) as member_count FROM contact_groups g LEFT JOIN contact_group_members gm ON g.id = gm.group_id WHERE g.owner_id = $1 GROUP BY g.id ORDER BY g.name', owner_id)
    return [dict(r) for r in rows]


# Состав группы у ОДНОГО контакта отдельной функции больше не имеет: это была
# вторая реализация той же операции, и владельца в её запросах не было вообще
# (ручки .../contacts/{id}/groups/{gid} пускали к чужой группе по перебору
# целого id). Единственный путь — bulk_ops_engine.bulk_add_to_group /
# bulk_remove_from_group: владельца проверяет сам запрос, и карточка контакта
# зовёт их же списком из одного контакта.


async def get_contact_stats(pool, owner_id) -> dict:
    # ОДИН проход по контактам владельца вместо девяти отдельных COUNT подряд.
    # Сводка хаба грузилась 3,5–5,7 секунды (логи прода, 16.12.2026): каждый
    # счётчик читал всю базу владельца заново. Условия «с телефоном»/«с ником»
    # те же HAS_*_SQL, что у среза: плитка открывает ровно то, что посчитала.
    # Личные («вне работы») считаются ЗДЕСЬ ЖЕ: пометить контакт личным экран
    # умел, а СРЕЗ личных существовал только в репозитории (excluded_only) —
    # найти помеченных среди тысяч контактов и снять пометку было нечем. Тот же
    # класс, что «📱 Телефон» и «С ником»: число есть, открыть некуда.
    row = await pool.fetchrow(
        'SELECT COUNT(*) AS total, '
        'COUNT(*) FILTER (WHERE is_premium=TRUE) AS premium, '
        f'COUNT(*) FILTER (WHERE {HAS_USERNAME_SQL}) AS with_username, '
        f'COUNT(*) FILTER (WHERE {HAS_PHONE_SQL}) AS with_phone, '
        'COUNT(*) FILTER (WHERE is_favorite=TRUE) AS favorites, '
        'COUNT(*) FILTER (WHERE is_mutual=TRUE) AS mutual, '
        'COUNT(*) FILTER (WHERE excluded=TRUE) AS excluded, '
        "COUNT(*) FILTER (WHERE notes != '' AND notes IS NOT NULL) AS notes, "
        'MAX(last_synced_at) AS last_sync '
        'FROM unified_contacts WHERE owner_id=$1', owner_id)
    r = dict(row) if row else {}
    with_phone = r.get('with_phone') or 0
    mutual = r.get('mutual') or 0
    tag_count = await pool.fetchval("SELECT COUNT(DISTINCT tag) FROM unified_contacts, unnest(tags) AS tag WHERE owner_id=$1", owner_id)
    group_count = await pool.fetchval('SELECT COUNT(*) FROM contact_groups WHERE owner_id=$1', owner_id)
    accounts = await pool.fetch('SELECT cs.account_id, COUNT(*) as cnt FROM contact_sources cs JOIN unified_contacts uc ON cs.contact_id = uc.id WHERE uc.owner_id = $1 GROUP BY cs.account_id', owner_id)
    return {
        'total': r.get('total') or 0, 'premium': r.get('premium') or 0,
        'with_username': r.get('with_username') or 0,
        'with_phone': with_phone, 'favorites': r.get('favorites') or 0,
        'mutual': mutual, 'excluded': r.get('excluded') or 0,
        'notes': r.get('notes') or 0,
        'tags': tag_count, 'groups': group_count, 'last_sync': r.get('last_sync'),
        'by_account': [{'account_id': a['account_id'], 'count': a['cnt']} for a in accounts],
    }


async def log_contact_history(pool, contact_id, owner_id, action, field_name=None, old_value=None, new_value=None, source='user'):
    await pool.execute('INSERT INTO contact_history (contact_id, owner_id, action, field_name, old_value, new_value, source) VALUES ($1,$2,$3,$4,$5,$6,$7)',
        contact_id, owner_id, action, field_name, old_value, new_value, source)


async def log_sync(pool, owner_id, account_id, sync_type, synced, created, updated, merged, duration_ms, error=None):
    await pool.execute('INSERT INTO contact_sync_log (owner_id, account_id, sync_type, contacts_synced, contacts_created, contacts_updated, contacts_merged, duration_ms, error_message, finished_at) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,NOW())',
        owner_id, account_id, sync_type, synced, created, updated, merged, duration_ms, error)
