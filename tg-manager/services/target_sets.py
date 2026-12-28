"""Общий выбор целей для массовых действий (ТЗ, разделы 05 и 19: слой Targets).

Исходное ТЗ требует, чтобы любое массовое действие работало не только на
отмеченных строках, но и на всей экосистеме, на срезе по тегу, стране,
статусу и поиску. До этого модуля каждый экран собирал цели сам: список
аккаунтов умел «весь срез» только для своих действий, а остальные запуски
брали id из того, что экран успел загрузить. Тысячи ресурсов как один
организм (замысел, пункт 1) так не работают.

Выбор целей — словарь, который мини-апп шлёт вместо списка id:

    {"kind": "account", "ids": [..]}                         отмеченные
    {"kind": "account", "slice": {"filter": "active", "tag": "ru", ...}}
    {"kind": "account", "ecosystem": 12}                     вся экосистема
    {"kind": "channel", "ecosystem": 12, "slice": {"type": "group"}}

Экосистема и срез складываются через И. Все запросы ограничены владельцем:
чужой id, чужая экосистема или неизвестный фильтр — ошибка, а не пустой
список, чтобы действие не ушло «ни по чему» молча.

Срез аккаунтов берётся из ``mini_app_accounts._accounts_where`` — того же
условия, по которому список аккаунтов показывает строки и считает чипы.
Поэтому «весь срез» в любом запуске значит ровно то, что видел владелец.
"""
from __future__ import annotations

KINDS = ("account", "channel")
CAP = 20000
_ECO_OBJECT = (("account", ("account",)), ("channel", ("channel", "group")))


class TargetSelectError(ValueError):
    """Выбор целей нельзя исполнить: текст — для человека, по-русски."""


def _int_ids(raw) -> list[int]:
    if not isinstance(raw, list):
        raise TargetSelectError("Список целей должен быть списком")
    out = []
    for x in raw:
        if isinstance(x, bool):
            raise TargetSelectError("Неверный идентификатор цели")
        try:
            v = int(x)
        except (TypeError, ValueError):
            raise TargetSelectError("Неверный идентификатор цели") from None
        if v == 0 or not -(2**63) <= v < 2**63:
            raise TargetSelectError("Неверный идентификатор цели")
        out.append(v)
    return list(dict.fromkeys(out))


def _account_slice(owner_id: int, sl: dict) -> tuple[str, list]:
    from services import mini_app_accounts as acc
    from services.mini_app_api import ACCOUNT_FILTERS, ACCOUNT_STAGES, _geo_code

    if any(sl.get(k) is not None and not isinstance(sl.get(k), str)
           for k in ("filter", "stage", "q", "pool", "geo", "tag")):
        raise TargetSelectError("Неверный формат среза аккаунтов")
    unknown = set(sl) - {"filter", "stage", "q", "pool", "geo", "tag"}
    if unknown:
        raise TargetSelectError("Неизвестное условие среза: " + ", ".join(sorted(unknown)))
    flt = (sl.get("filter") or "all").strip()
    if flt not in ACCOUNT_FILTERS:
        raise TargetSelectError("Неизвестный фильтр аккаунтов")
    stage = (sl.get("stage") or "").strip().lower()
    if stage and stage not in ACCOUNT_STAGES:
        raise TargetSelectError("Неизвестный статус в срезе")
    geo_raw = (sl.get("geo") or "").strip()
    geo = _geo_code(geo_raw)
    if geo_raw and not geo:
        raise TargetSelectError("Неизвестная страна в срезе")
    return acc._accounts_where(owner_id, flt, stage, (sl.get("q") or "").strip()[:64],
                              acc_pool=(sl.get("pool") or "").strip()[:64], geo=geo,
                              tag=acc._norm_tag(sl.get("tag")))


def _channel_slice(sl: dict, args: list) -> list[str]:
    unknown = set(sl) - {"type", "q"}
    if unknown:
        raise TargetSelectError("Неизвестное условие среза: " + ", ".join(sorted(unknown)))
    clauses = []
    typ = sl.get("type")
    if typ is not None:
        if typ not in ("channel", "group"):
            raise TargetSelectError("Срез каналов: тип только channel или group")
        args.append(typ)
        clauses.append(f"COALESCE(type,'channel')=${len(args)}")
    q = sl.get("q")
    if q is not None:
        if not isinstance(q, str):
            raise TargetSelectError("Неверный формат поиска")
        q = q.strip()[:64]
        if q:
            args.append(f"%{q}%")
            clauses.append(f"(COALESCE(title,'') ILIKE ${len(args)} OR COALESCE(username,'') ILIKE ${len(args)})")
    return clauses


def normalize(sel) -> dict:
    """Проверить форму выбора без базы. Возвращает чистый словарь."""
    if not isinstance(sel, dict):
        raise TargetSelectError("Выбор целей должен быть объектом")
    kind = sel.get("kind")
    if kind not in KINDS:
        raise TargetSelectError("Неизвестный вид целей")
    extra = set(sel) - {"kind", "ids", "slice", "ecosystem"}
    if extra:
        raise TargetSelectError("Лишние поля в выборе целей: " + ", ".join(sorted(extra)))
    out: dict = {"kind": kind}
    if "ids" in sel:
        if "slice" in sel or "ecosystem" in sel:
            raise TargetSelectError("Отмеченные цели не смешиваются со срезом и экосистемой")
        ids = _int_ids(sel["ids"])
        if not ids:
            raise TargetSelectError("Не выбрано ни одной цели")
        if len(ids) > CAP:
            raise TargetSelectError(f"Не больше {CAP} целей за раз")
        out["ids"] = ids
        return out
    if "slice" not in sel and "ecosystem" not in sel:
        raise TargetSelectError("Укажите отмеченные цели, срез или экосистему")
    if "slice" in sel:
        if not isinstance(sel["slice"], dict):
            raise TargetSelectError("Срез должен быть объектом")
        out["slice"] = dict(sel["slice"])
    if "ecosystem" in sel:
        eco = sel["ecosystem"]
        if isinstance(eco, bool) or not isinstance(eco, int) or eco <= 0:
            raise TargetSelectError("Неверная экосистема")
        out["ecosystem"] = eco
    return out


async def resolve(pool, owner_id: int, sel) -> list[int]:
    """Цели владельца по выбору: id аккаунтов или Telegram-id каналов, по порядку."""
    sel = normalize(sel)
    kind = sel["kind"]
    if kind == "account":
        table, id_col = "tg_accounts", "id"
    else:
        table, id_col = "managed_channels", "channel_id"
    if "ids" in sel:
        rows = await pool.fetch(
            f"SELECT {id_col} AS id FROM {table} WHERE owner_id=$1 AND {id_col} = ANY($2::bigint[])",
            owner_id, sel["ids"])
        have = {r["id"] for r in rows}
        missing = [i for i in sel["ids"] if i not in have]
        if missing:
            raise TargetSelectError(f"Не найдено у вас: {len(missing)} из {len(sel['ids'])}")
        return sel["ids"]
    if kind == "account" and "slice" in sel:
        where, args = _account_slice(owner_id, sel["slice"])
    else:
        where, args = "owner_id=$1", [owner_id]
        if "slice" in sel:
            extra = _channel_slice(sel["slice"], args)
            if extra:
                where += " AND " + " AND ".join(extra)
    if "ecosystem" in sel:
        owns = await pool.fetchval("SELECT 1 FROM ecosystems WHERE id=$1 AND owner_id=$2",
                                   sel["ecosystem"], owner_id)
        if not owns:
            raise TargetSelectError("Экосистема не найдена")
        args.append(sel["ecosystem"])
        args.append(list(dict(_ECO_OBJECT)[kind]))
        where += (f" AND {table}.{id_col} IN (SELECT object_id FROM ecosystem_members "
                  f"WHERE ecosystem_id=${len(args) - 1} AND object_type = ANY(${len(args)}::text[]))")
    args.append(CAP + 1)
    rows = await pool.fetch(
        f"SELECT {table}.{id_col} AS id FROM {table} WHERE {where} ORDER BY {table}.{id_col} LIMIT ${len(args)}",
        *args)
    if len(rows) > CAP:
        raise TargetSelectError(f"В выборе больше {CAP} целей. Сузьте срез.")
    return [r["id"] for r in rows]


async def ids_from_body(pool, owner_id: int, body: dict, kind: str, field: str | None = None):
    """Цели запуска: ``<kind>_select`` (общий выбор) или старое ``<kind>_ids``.

    Возвращает список id или None, если запуск целей этого вида не передал.
    Старые клиенты шлют списки id и продолжают работать как раньше.
    """
    field = field or f"{kind}_ids"
    sel = body.get(f"{kind}_select")
    if sel is not None:
        if isinstance(sel, dict) and sel.get("kind", kind) != kind:
            raise TargetSelectError("Вид целей не подходит этому действию")
        return await resolve(pool, owner_id, {**sel, "kind": kind} if isinstance(sel, dict) else sel)
    return body.get(field)
