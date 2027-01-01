"""Предпросмотр массовой операции: что именно встанет в очередь — без постановки.

Замысел, пункт 8: у функции, которая что-то делает с флотом, перед запуском
есть предпросмотр и подтверждение. Раньше предпросмотр писали отдельно для
каждого экрана — и он расходился с запуском: подтверждение обещало один набор
целей, а уходил другой (так и сказано у mass_targets в mini_app_api).

Здесь иначе. Мини-апп шлёт ТОТ ЖЕ запрос запуска с `?preview=1`. Обработчик
проходит весь свой путь — проверки, выбор целей, сборку параметров — и доходит
до `operation_bus.submit`. В режиме предпросмотра submit не ставит операцию, а
бросает `OperationPreview` с описанием: какое действие, сколько целей, сколько
аккаунтов флота, когда старт, не стоит ли тип на паузе. Middleware превращает
это в ответ `{"preview": true, ...}`. Числа в подтверждении берутся из того же
кода, который потом поставит операцию, — разойтись им негде.

Почему BaseException. Обработчики оборачивают submit в `except Exception` и
превращают любое исключение в ответ «не удалось». Предпросмотр — не ошибка, он
должен пройти мимо этих ловушек до middleware. Транзакция вокруг submit от него
откатывается, как от любого исключения, — если обработчик что-то записал в той
же транзакции, запись не останется.

Какие маршруты умеют предпросмотр — решает список PREVIEW_ROUTES, а не запрос.
Маршрут вне списка на `?preview=1` отвечает отказом, НЕ запуская обработчик:
иначе обработчик, который что-то делает до постановки (пишет, шлёт, создаёт),
сделал бы это и в «предпросмотре». Маршрут попадает в список, только когда до
submit он лишь читает; это сторожит tests/test_a_mass_launch_shows_what_it_will_do.py.
"""
from __future__ import annotations

import contextvars
import datetime as _dt
import logging
from typing import Any

from aiohttp import web

log = logging.getLogger(__name__)

# web.middleware лишь помечает функцию новым стилем; в тестовом окружении без
# aiohttp его нет — помечать там нечем и незачем.
_middleware = getattr(web, "middleware", lambda fn: fn)

_ACTIVE: contextvars.ContextVar[bool] = contextvars.ContextVar("op_preview_active", default=False)

# Маршруты запуска, которые до operation_bus.submit только читают. Каждый
# проверен руками 28.12.2026; новый добавлять так же — прочитав обработчик.
PREVIEW_ROUTES: frozenset[str] = frozenset({
    "/api/miniapp/phone_check",
    "/api/miniapp/uch/push",
    "/api/miniapp/crosspost/run",
    "/api/miniapp/presence_pack/{pack_id}/seed",
    "/api/miniapp/presence_pack/{pack_id}/promote",
    "/api/miniapp/community/node/{node_id}/channels",
    "/api/miniapp/community/node/{node_id}/liven",
    "/api/miniapp/niche/campaign/{cid}/presence",
    "/api/miniapp/channel/{ch_id}/pin",
    "/api/miniapp/channel/add",
    "/api/miniapp/cb/create_group",
    "/api/miniapp/cb/community/{cid}/deploy",
    "/api/miniapp/cb/community/{cid}/club/{club}/invite",
    "/api/miniapp/direct_invites/run",
    "/api/miniapp/op_template/{tpl_id}/launch",
})

_ACCOUNT_LISTS = ("account_ids", "acc_ids", "accounts")
_ACCOUNT_ONE = ("account_id", "acc_id")


class OperationPreview(BaseException):
    """Не ошибка: submit в режиме предпросмотра отдаёт описание вместо постановки."""

    def __init__(self, summary: dict[str, Any]):
        super().__init__(summary.get("op_type", "preview"))
        self.summary = summary


def active() -> bool:
    return _ACTIVE.get()


def _accounts(params: dict) -> int:
    for key in _ACCOUNT_LISTS:
        value = params.get(key)
        if isinstance(value, (list, tuple, set)):
            return len(value)
    for key in _ACCOUNT_ONE:
        if params.get(key):
            return 1
    count = params.get("acc_count") if "acc_count" in params else params.get("count")
    if isinstance(count, int) and not isinstance(count, bool) and count > 0 \
            and ("acc_count" in params or "node_id" in params):
        return count
    return 0


def _iso(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, _dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=_dt.timezone.utc)
        return value.isoformat()
    text = str(value).strip()
    return text or None


async def summarize(pool, owner_id: int, op_type: str, params: dict, *,
                    total_items: int = 0, label: str | None = None,
                    scheduled_for: object = None) -> dict[str, Any]:
    """Что встанет в очередь — словами для человека и числами для экрана."""
    from services.operation_bus import OP_REGISTRY

    title = str((OP_REGISTRY.get(op_type) or {}).get("description") or op_type)
    what = (label or "").strip() or title
    accounts = _accounts(params or {})
    lines = [f"Действие: {what}"]
    if total_items and total_items > 0:
        lines.append(f"Целей: {int(total_items)}")
    if accounts:
        lines.append(f"Аккаунтов флота: {accounts}")
    blocked = None
    try:
        # Тот же предохранитель, что в submit. Тариф здесь не спрашиваем:
        # его проверка может выдать пробный период — это запись, а
        # предпросмотр ничего не пишет. Отказ по тарифу придёт на запуске.
        from services import immunity_engine
        policy = await immunity_engine.check_policy(pool, owner_id, op_type)
        if policy and policy.get("action") == "block":
            blocked = str(policy.get("reason") or "Этот тип операций сейчас на паузе ради безопасности флота")
    except Exception:
        log.debug("op_preview: immunity check unavailable for %s", op_type, exc_info=True)
    undo = _undo(op_type)
    lines.append(undo["line"])
    readiness = await _readiness(pool, owner_id, params or {})
    if readiness:
        lines.extend(readiness.pop("lines"))
    forecast = await _forecast(pool, owner_id, op_type, int(total_items or 0), accounts)
    if forecast:
        lines.extend(forecast.pop("lines"))
    conflicts = await _conflicts(pool, owner_id, params or {})
    if conflicts:
        lines.extend(conflicts.pop("lines"))
    pressure = await _pressure(pool, owner_id)
    if pressure:
        lines.append(pressure["line"])
    advice = _advice(readiness, forecast, int(total_items or 0), pressure)
    other = await _other_pool(pool, owner_id, _account_ids(params or {}), pressure, readiness)
    if other:
        advice.append(other)
    lines.extend(advice)
    return {
        "preview": True,
        "op_type": op_type,
        "title": title,
        "label": label or None,
        "total_items": int(total_items or 0),
        "accounts": accounts,
        "scheduled_for": _iso(scheduled_for),
        "blocked": blocked,
        "forecast": forecast,
        "not_ready": readiness,
        "conflicts": conflicts,
        "advice": advice,
        "pressure": pressure,
        "undo": undo["kind"],
        "lines": lines,
    }


def _undo(op_type: str) -> dict[str, str]:
    """Можно ли отменить — до запуска (ТЗ 27.05, раздел 14: «whether it can be undone»).

    Признак берётся из реестра операций, а не пишется заново: типы с окном
    IRREVERSIBLE_DEDUP_WINDOW_SEC шина и так помечает как те, чей результат
    отменить нельзя (сообщение ушло людям, пост опубликован, инвайт отправлен).
    Про остальные обещания «откатится» не даём: остановить можно, а что
    успело выполниться, остаётся.
    """
    from services.operation_bus import IRREVERSIBLE_DEDUP_WINDOW_SEC, OP_REGISTRY

    meta = OP_REGISTRY.get(op_type) or {}
    if meta.get("dedup_window_sec") == IRREVERSIBLE_DEDUP_WINDOW_SEC:
        return {"kind": "irreversible",
                "line": "Отменить нельзя: что уйдёт в Telegram, увидят люди. "
                        "Остановить на ходу можно в «Очереди операций»."}
    return {"kind": "stoppable",
            "line": "Остановить на ходу можно в «Очереди операций»; что успеет выполниться, само не откатится."}


def _account_ids(params: dict) -> list[int]:
    for key in _ACCOUNT_LISTS:
        value = params.get(key)
        if isinstance(value, (list, tuple, set)):
            return _ints(value)
    for key in _ACCOUNT_ONE:
        if params.get(key):
            return _ints([params.get(key)])
    return []


def _ints(values) -> list[int]:
    out: list[int] = []
    for v in values:
        if isinstance(v, bool):
            continue
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            continue
    return list(dict.fromkeys(out))


def _reasons_ru(counts: dict[str, int]) -> str:
    return ", ".join(f"{k} — {v}" for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


# Почему аккаунт сейчас не годится в работу: то же условие, что у «Активных»
# (mini_app_api.ACTIVE_ACC_SQL), только разложенное по причинам. Порядок CASE —
# от самой тяжёлой причины к лёгкой: забаненный на остывании считается забаненным.
_ACC_REASON_SQL = (
    "CASE WHEN COALESCE(acc_status,'ok') IN ({dead}) THEN COALESCE(acc_status,'ok') "
    "WHEN NOT COALESCE(is_active, FALSE) THEN 'off' "
    "WHEN session_str IS NULL THEN 'no_session' "
    "WHEN cooldown_until IS NOT NULL AND cooldown_until > now() THEN 'cooldown' "
    "ELSE NULL END")

_EXTRA_RU = {"off": "выключен", "no_session": "нет сессии", "cooldown": "на остывании",
             "missing": "не найден у вас"}


async def _readiness(pool, owner_id: int, params: dict) -> dict | None:
    """Какие из выбранных целей сейчас не готовы и почему (ТЗ, раздел 05).

    Подтверждение называло «Аккаунтов флота: 40», а потом в отчёте половина
    оказывалась забаненной или на остывании — владелец узнавал это после запуска.
    Здесь — до: сколько из выбранных аккаунтов сейчас не годятся в работу и по
    какой причине, и у скольких выбранных каналов аккаунт-админ не готов или сам
    канал пропал из Telegram. Только чтение; если запрос не прошёл — строк нет.
    """
    acc_ids = _account_ids(params)
    ch_ids = _ints(params.get("channel_ids") or []) if isinstance(
        params.get("channel_ids"), (list, tuple, set)) else []
    if not acc_ids and not ch_ids:
        return None
    try:
        from services import account_status as st
        out: dict[str, Any] = {"lines": []}
        if acc_ids:
            rows = await pool.fetch(
                f"SELECT id, {_ACC_REASON_SQL.format(dead=st.sql_dead_list())} AS why "
                "FROM tg_accounts WHERE owner_id=$1 AND id = ANY($2::bigint[])",
                owner_id, acc_ids)
            found = {r["id"] for r in rows}
            counts: dict[str, int] = {}
            for r in rows:
                if r["why"]:
                    label = _EXTRA_RU.get(r["why"]) or st.ru_label(r["why"])
                    counts[label] = counts.get(label, 0) + 1
            missing = len([i for i in acc_ids if i not in found])
            if missing:
                counts[_EXTRA_RU["missing"]] = missing
            n = sum(counts.values())
            out["accounts"] = {"total": len(acc_ids), "not_ready": n, "reasons": counts}
            if n:
                out["lines"].append(
                    f"Не готовы сейчас: {n} из {len(acc_ids)} аккаунтов ({_reasons_ru(counts)})")
        if ch_ids:
            rows = await pool.fetch(
                "SELECT mc.channel_id, COALESCE(mc.gone_streak,0) > 0 AS gone, "
                f"a.id IS NULL AS no_admin, {_ACC_REASON_SQL.format(dead=st.sql_dead_list())} AS why "
                "FROM managed_channels mc LEFT JOIN tg_accounts a "
                "ON a.id = mc.acc_id AND a.owner_id = mc.owner_id "
                "WHERE mc.owner_id=$1 AND mc.channel_id = ANY($2::bigint[])",
                owner_id, ch_ids)
            counts = {}
            for r in rows:
                if r["gone"]:
                    label = "канал не виден в Telegram"
                elif r["no_admin"]:
                    label = "нет аккаунта-админа"
                elif r["why"]:
                    label = "аккаунт-админ не готов"
                else:
                    continue
                counts[label] = counts.get(label, 0) + 1
            # Каналы, которых нет в managed_channels, не считаем «не найденными»:
            # часть запусков передаёт в channel_ids не Telegram-id, а свои
            # номера, и честного вывода о них отсюда не сделать.
            n = sum(counts.values())
            out["channels"] = {"total": len(ch_ids), "not_ready": n, "reasons": counts}
            if n:
                out["lines"].append(
                    f"Не готовы сейчас: {n} из {len(ch_ids)} каналов ({_reasons_ru(counts)})")
        return out
    except Exception:
        log.debug("op_preview: readiness unavailable", exc_info=True)
        return None


# Ключи списков целей в params, по которым ищем пересечения с идущими
# операциями: те же, что берёт _readiness, плюс каналы.
async def _conflicts(pool, owner_id: int, params: dict) -> dict | None:
    """Конфликты целей до запуска (ТЗ 27.05, раздел 05: «conflicts»,
    «Operation simulation: possible conflicts»).

    Владелец запускал прогрев на 40 аккаунтов, не видя, что 12 из них уже
    заняты идущей рассылкой: два исполнителя тянули один аккаунт, Telegram
    давал паузу обоим, и обе операции шли медленнее. Здесь — до запуска:
    какие идущие или ждущие операции этого же владельца уже держат те же
    аккаунты или каналы, сколько общих целей и что посоветовать.
    Только чтение; если запрос не прошёл — строк нет.
    """
    from services.op_status import IN_FLIGHT

    acc_ids = _account_ids(params)
    ch_ids = _ints(params.get("channel_ids") or []) if isinstance(
        params.get("channel_ids"), (list, tuple, set)) else []
    if not acc_ids and not ch_ids:
        return None
    try:
        rows = await pool.fetch(
            "SELECT q.id, q.op_type, COALESCE(q.label, '') AS label, "
            "(SELECT COUNT(DISTINCT v) FROM jsonb_array_elements_text("
            # Списки аккаунтов — те же ключи, что в _ACCOUNT_LISTS; текстом, а не
            # подстановкой, чтобы проверка SQL по схеме видела запрос целиком.
            "(CASE WHEN jsonb_typeof(q.params->'account_ids') = 'array' THEN q.params->'account_ids' ELSE '[]'::jsonb END) || "
            "(CASE WHEN jsonb_typeof(q.params->'acc_ids') = 'array' THEN q.params->'acc_ids' ELSE '[]'::jsonb END) || "
            "(CASE WHEN jsonb_typeof(q.params->'accounts') = 'array' THEN q.params->'accounts' ELSE '[]'::jsonb END)"
            ") v WHERE (CASE WHEN v ~ '^[0-9]{1,18}$' THEN v::bigint END) = ANY($3::bigint[])) AS acc_n, "
            "(SELECT COUNT(DISTINCT v) FROM jsonb_array_elements_text("
            "CASE WHEN jsonb_typeof(q.params->'channel_ids') = 'array' THEN q.params->'channel_ids' "
            "ELSE '[]'::jsonb END) v WHERE (CASE WHEN v ~ '^-?[0-9]{1,18}$' THEN v::bigint END) = ANY($4::bigint[])) AS ch_n "
            "FROM operation_queue q WHERE q.owner_id=$1 AND q.status = ANY($2::text[]) "
            "ORDER BY q.id DESC LIMIT 200",
            owner_id, sorted(IN_FLIGHT), acc_ids, ch_ids)
    except Exception:
        log.debug("op_preview: conflicts unavailable", exc_info=True)
        return None
    hits = [dict(r) for r in rows if (r["acc_n"] or 0) or (r["ch_n"] or 0)]
    if not hits:
        return None
    from services.operation_bus import OP_REGISTRY

    hits.sort(key=lambda r: -((r["acc_n"] or 0) + (r["ch_n"] or 0)))
    lines = []
    for r in hits[:3]:
        name = r["label"].strip() or str((OP_REGISTRY.get(r["op_type"]) or {}).get("description") or r["op_type"])
        parts = []
        if r["acc_n"]:
            parts.append(f"{r['acc_n']} из {len(acc_ids)} аккаунтов")
        if r["ch_n"]:
            parts.append(f"{r['ch_n']} из {len(ch_ids)} каналов")
        lines.append(f"Пересекается с идущей операцией №{r['id']} «{name[:60]}»: "
                     + " и ".join(parts))
    if len(hits) > 3:
        lines.append(f"И ещё операций с теми же целями: {len(hits) - 3}")
    busy_acc = max((r["acc_n"] or 0) for r in hits)
    if busy_acc:
        from services import shared_sessions
        if shared_sessions.enabled(owner_id):
            lines.append("Совет: общие аккаунты будут работать на обе операции через одно подключение "
                         "и общий темп, поэтому каждая пойдёт медленнее. Быстрее — убрать их из выбора "
                         "или запустить после.")
        else:
            lines.append("Совет: аккаунт держит одна операция, и эта будет ждать, пока общие аккаунты "
                         "освободятся. Быстрее — убрать их из выбора или запустить после.")
    else:
        lines.append("Совет: подписчики увидят два действия в одних каналах сразу; "
                     "проверьте, что это задумано.")
    return {"lines": lines,
            "ops": [{"id": r["id"], "accounts": r["acc_n"] or 0, "channels": r["ch_n"] or 0}
                    for r in hits[:10]]}


def _advice(readiness: dict | None, forecast: dict | None, items: int,
            pressure: dict | None = None) -> list[str]:
    """Советы перед запуском по фактам самого предпросмотра (ТЗ 27.05,
    раздел 05, «Operation simulation: recommendations»).

    Только из того, что предпросмотр уже посчитал: неготовые аккаунты и
    каналы (_readiness) и прогноз неудач (_forecast). Совет про пересечение
    с идущими операциями даёт _conflicts. Ничего не придумывает и ничего не
    пишет; нет фактов — нет советов.
    """
    out: list[str] = []
    acc = (readiness or {}).get("accounts") or {}
    ch = (readiness or {}).get("channels") or {}
    if acc.get("total") and acc.get("not_ready", 0) >= acc["total"]:
        out.append("Совет: ни один из выбранных аккаунтов сейчас не готов. Почините их "
                   "(вход, прокси, остывание) или выберите другие, иначе запуск ничего не сделает.")
    elif acc.get("not_ready"):
        out.append("Совет: неготовые аккаунты лучше убрать из выбора или починить до запуска, "
                   "тогда ошибок в отчёте будет меньше.")
    if ch.get("not_ready"):
        out.append("Совет: каналам без готового аккаунта-админа нужен админ с правами; "
                   "иначе уберите их из выбора.")
    fail = int((forecast or {}).get("expected_failed") or 0)
    if items >= 20 and fail * 5 >= items:
        out.append("Совет: прогноз ждёт много неудач. Запустите сначала на части целей "
                   "и посмотрите итог, а потом на остальных.")
    if int((pressure or {}).get("score") or 0) >= _PRESSURE_ADVICE_FROM:
        out.append("Совет: флот сейчас под высокой нагрузкой, и операция пойдёт медленнее "
                   "и с большим числом пауз от Telegram. Запустите позже или меньшей частью.")
    return out


# Давление на флот (ТЗ 27.05, раздел 11 «Operation forecasting: pressure level»).
# Строку показываем с «Умеренной» (31+), совет — с «Высокой» (61+): уровни те же,
# что на экране «Инфраструктура» (infra_pressure.pressure_level).
_PRESSURE_LINE_FROM = 31
_PRESSURE_ADVICE_FROM = 61
_PRESSURE_WHY = {
    "cooldown": "много аккаунтов на остывании",
    "restriction": "часть аккаунтов ограничена",
    "flood": "Telegram часто просит паузу",
    "queue": "много операций уже в работе",
    "proxy": "прокси часто не отвечают",
    "trust": "много аккаунтов с низким доверием",
}


async def _other_pool(pool, owner_id: int, acc_ids: list[int], pressure: dict | None,
                      readiness: dict | None) -> str | None:
    """Совет «взять другой пул аккаунтов» (ТЗ 27.05, раздел 11, Recommendations:
    «use another account pool»).

    Только когда есть повод: флот под высоким давлением или половина выбранных
    аккаунтов не готова. Тогда ищем пул, в который выбранные аккаунты не входят,
    с низким давлением (ниже «Умеренной») и с готовыми аккаунтами — тем же
    расчётом по пулам, что в отчётах (infra_pressure.compute_pool_pressure).
    Только чтение; нет повода, нет такого пула или сбой — совета нет.
    """
    if not acc_ids:
        return None
    acc = (readiness or {}).get("accounts") or {}
    weak = acc.get("total") and acc.get("not_ready", 0) * 2 >= acc["total"]
    hot = int((pressure or {}).get("score") or 0) >= _PRESSURE_ADVICE_FROM
    if not (weak or hot):
        return None
    try:
        import asyncio

        from services import infra_pressure
        pools = await asyncio.wait_for(infra_pressure.compute_pool_pressure(pool, owner_id), 2.0)
        rows = await pool.fetch(
            "SELECT DISTINCT COALESCE(pool_name, 'default') AS p FROM tg_accounts "
            "WHERE owner_id=$1 AND id = ANY($2::bigint[])", owner_id, acc_ids)
        mine = {r["p"] for r in rows}
    except Exception:
        log.debug("op_preview: pool advice unavailable", exc_info=True)
        return None
    need = min(len(acc_ids), 3)
    best = None
    for name, d in (pools or {}).items():
        if name in mine or not isinstance(d, dict):
            continue
        free = int(d.get("accounts") or 0) - int(d.get("cooling") or 0) - int(d.get("restricted") or 0)
        score = int(d.get("score") or 0)
        if score >= _PRESSURE_LINE_FROM or free < need:
            continue
        key = (score, -free)
        if best is None or key < best[0]:
            best = (key, name, score, free)
    if not best:
        return None
    _, name, score, free = best
    where = "у аккаунтов без пула" if name == "default" else f"в пуле «{str(name)[:40]}»"
    return (f"Совет: {where} давление низкое ({score} из 100) и готовы {free} "
            "аккаунтов — можно взять их вместо выбранных.")


async def _pressure(pool, owner_id: int) -> dict | None:
    """Давление на флот сейчас — тем же расчётом, что экран «Инфраструктура»,
    но только чтением (cache=False). Ниже «Умеренной» строки нет, сбой или
    медленный ответ — тоже нет: подтверждение работает как раньше."""
    try:
        import asyncio

        from services import infra_pressure
        data = await asyncio.wait_for(infra_pressure.compute_pressure(pool, owner_id, cache=False), 2.0)
    except Exception:
        log.debug("op_preview: pressure unavailable", exc_info=True)
        return None
    if not isinstance(data, dict) or data.get("error"):
        return None
    score = int(data.get("score") or 0)
    if score < _PRESSURE_LINE_FROM:
        return None
    comps = ((data.get("breakdown") or {}).get("components") or {})
    top = max(comps, key=lambda k: comps.get(k) or 0) if comps else None
    why = _PRESSURE_WHY.get(top or "")
    line = f"Давление на флот: {str(data.get('level_label') or '').lower()} ({score} из 100)"
    if why:
        line += f", главное: {why}"
    return {"score": score, "level": data.get("level_label"), "main": top, "line": line}


def _minutes_ru(m: int) -> str:
    if m < 1:
        return "меньше минуты"
    if m < 60:
        return f"{m} мин"
    h, rest = divmod(m, 60)
    return f"{h} ч" + (f" {rest} мин" if rest else "")


async def _forecast(pool, owner_id: int, op_type: str, items: int, accounts: int) -> dict | None:
    """Сколько займёт и сколько, вероятно, не выйдет (ТЗ, разделы 05 и 11).

    Прогноз давно считал intelligence_engine.predict_operation (история ваших
    запусков этого типа и темп аккаунтов), но в подтверждение запуска он не
    доходил. Только чтение; если прогноз не успел или упал — строк нет, а
    подтверждение работает как раньше.
    """
    if items <= 0:
        return None
    try:
        import asyncio

        from services import intelligence_engine
        p = await asyncio.wait_for(
            intelligence_engine.predict_operation(pool, owner_id, op_type, items, accounts or None), 2.5)
    except Exception:
        log.debug("op_preview: forecast unavailable for %s", op_type, exc_info=True)
        return None
    lo, hi = int(p.estimated_minutes_min or 0), int(p.estimated_minutes_max or 0)
    est = int(p.estimated_minutes or 0)
    when = _minutes_ru(est) if lo == hi or not hi else f"{_minutes_ru(lo)} – {_minutes_ru(hi)}"
    basis = "по вашим прошлым запускам" if p.confidence in ("medium", "high") else "грубо, истории запусков мало"
    lines = [f"Займёт: около {when} ({basis})"]
    fail = int(p.expected_failed_items or 0)
    if fail > 0:
        lines.append(f"Может не выйти: около {fail} из {items}. Их можно будет повторить из карточки операции")
    return {"minutes": est, "minutes_min": lo, "minutes_max": hi,
            "success_probability": round(float(p.success_probability or 0), 3),
            "expected_failed": fail, "confidence": p.confidence, "lines": lines}


def _route_of(request: web.Request) -> str | None:
    try:
        return request.match_info.route.resource.canonical
    except Exception:
        return None


def make_middleware(json_response, error_response):
    """Middleware предпросмотра. json_response/error_response — ответы мини-аппа
    (с чисткой секретов и русским текстом), чтобы формат был общим."""

    @_middleware
    async def op_preview_middleware(request: web.Request, handler):
        if request.query.get("preview") != "1":
            return await handler(request)
        if request.method != "POST" or _route_of(request) not in PREVIEW_ROUTES:
            # Не запускаем обработчик вовсе: для этого маршрута не проверено,
            # что он до постановки ничего не делает.
            return error_response("Для этого действия предпросмотр ещё не готов", 400)
        token = _ACTIVE.set(True)
        try:
            return await handler(request)
        except OperationPreview as preview:
            return json_response(preview.summary)
        finally:
            _ACTIVE.reset(token)

    return op_preview_middleware
