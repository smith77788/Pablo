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
    forecast = await _forecast(pool, owner_id, op_type, int(total_items or 0), accounts)
    if forecast:
        lines.extend(forecast.pop("lines"))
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
        "lines": lines,
    }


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
