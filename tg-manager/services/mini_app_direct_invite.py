"""Маршруты экрана «Прямые приглашения» (services/direct_invite).

Экран ничего не додумывает: статус, причина, доступные кнопки и подписи журнала
приходят отсюда готовыми.
"""
from __future__ import annotations

import functools
import time

from aiohttp import web

from services.direct_invite import explain, store
from services.direct_invite.contract import MAX_PEOPLE, NOTE_MAX
from services.direct_invite.ledger import LedgerLost, broken_at

_BIG = 2**63


class BadRequest(ValueError):
    pass


def _number(value, what: str) -> int:
    if isinstance(value, bool) or not str(value).isascii() or not str(value).isdigit() or not 0 < int(value) < _BIG:
        raise BadRequest(f"Неверное значение: {what}")
    return int(value)


def _note(value) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if len(text) > NOTE_MAX:
        raise BadRequest(f"Пояснение длиннее {NOTE_MAX} знаков")
    return text


def _drafts(body: dict) -> list[dict]:
    people = body.get("people")
    if not isinstance(people, list) or not people or not all(isinstance(p, dict) for p in people):
        raise BadRequest("Укажите, кого пригласить")
    if len(people) > MAX_PEOPLE:
        raise BadRequest(f"За один раз не больше {MAX_PEOPLE} человек")
    return [{"person": str(p.get("person") or "")[:64], "consent_note": _note(p.get("consent_note")),
             "renewed": p.get("renewed") is True} for p in people]


async def _running(pool, owner_id: int, ledgers: list) -> set[int]:
    """Какие приглашения сейчас ведёт живая операция — по очереди, а не по догадке."""
    last = {x.id: next((e.body["op_id"] for e in reversed(x.events) if e.kind == "queued"), None) for x in ledgers}
    wanted = sorted({v for v in last.values() if v})
    if not wanted:
        return set()
    from services import op_status
    rows = await pool.fetch(
        "SELECT id FROM operation_queue WHERE owner_id=$1 AND id=ANY($2::bigint[]) "
        f"AND status NOT IN {op_status.sql_terminal_list()}", owner_id, wanted)
    live = {int(r["id"]) for r in rows}
    return {cid for cid, op in last.items() if op in live}


def _view(ledger, running: bool, *, full: bool = False) -> dict:
    c, info = ledger.contract, explain.explain(ledger.events, int(time.time()))
    if running:
        # Пока операция идёт, доступен только отзыв: он остановит отправку, если она не началась.
        info["actions"] = [a for a in info["actions"] if a == "withdraw"]
    out = {"id": ledger.id, "person": c["person"], "channel": c["channel"], "account": c["account"]["name"],
           "created_at": c["compiled_at"], "running": running, **info}
    if full:
        out |= {"consent": c["consent"], "renewed": c["renewed"], "digest": ledger.digest[:12],
                "chain_ok": broken_at(ledger.digest, ledger.events) is None,
                "history": [{"seq": e.seq, "at": e.at, "kind": e.kind, "text": explain.line(e),
                             "decisive": e.seq in info["pivots"]} for e in ledger.events]}
    return out


def setup_routes(app: web.Application, pool) -> None:
    from services import operation_bus, owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    def guard(handler):
        @functools.wraps(handler)
        async def _guarded(request: web.Request) -> web.Response:
            uid = _get_uid(request)
            if not uid:
                return _err("Unauthorized", 401)
            try:
                body: dict = {}
                if request.method == "POST":
                    try:
                        body = await request.json()
                    except ValueError:
                        raise BadRequest("Не удалось разобрать запрос") from None
                    if not isinstance(body, dict):
                        raise BadRequest("Не удалось разобрать запрос")
                result = await handler(request, uid, body)
                return result if isinstance(result, web.Response) else _json_resp(result)
            except store.NotFound as exc:
                return _err(str(exc), 404)
            except store.Conflict as exc:
                return _err(str(exc), 409)
            except LedgerLost:
                log.warning("direct_invite %s uid=%d: запись в журнал не подтверждена", handler.__name__, uid)
                return _err("Не удалось записать в журнал. Обновите экран и повторите", 503)
            except BadRequest as exc:
                return _err(str(exc), 400)
            except Exception as exc:
                log.exception("direct_invite %s uid=%d", handler.__name__, uid)
                return owner_reason.response(exc)
        return _guarded

    async def one_view(uid: int, cid: int) -> dict:
        ledger = await store.one(pool, uid, cid)
        return {"ok": True, "invite": _view(ledger, cid in await _running(pool, uid, [ledger]), full=True)}

    @guard
    async def direct_invite_list(request, uid, body):
        before = request.query.get("before")
        limit = 30
        ledgers = await store.page(pool, uid, limit + 1, _number(before, "страница") if before else None)
        shown = ledgers[:limit]
        running = await _running(pool, uid, shown)
        return {"items": [_view(x, x.id in running) for x in shown],
                "next": shown[-1].id if len(ledgers) > limit else None}

    @guard
    async def direct_invite_channels(request, uid, body):
        return {"channels": await store.channels(pool, uid), "max_people": MAX_PEOPLE}

    @guard
    async def direct_invite_waiting(request, uid, body):
        at, _, person = request.query.get("after", "").partition(":")
        after = (_number(at, "страница"), person[:64]) if at else None
        return await store.waiting(pool, uid, _number(request.query.get("channel_id"), "чат"),
                                   (request.query.get("q") or "").strip()[:64], after, 30)

    @guard
    async def direct_invite_compile(request, uid, body):
        items = await store.compile_and_save(
            pool, uid, _number(body.get("channel_id"), "чат"), _drafts(body), save=body.get("save") is True)
        return {"ok": True, "items": items}

    @guard
    async def direct_invite_one(request, uid, body):
        return await one_view(uid, _number(request.match_info["invite_id"], "приглашение"))

    @guard
    async def direct_invite_run(request, uid, body):
        ids = body.get("ids")
        if not isinstance(ids, list) or not 0 < len(ids) <= MAX_PEOPLE:
            raise BadRequest(f"Выберите от 1 до {MAX_PEOPLE} приглашений")
        wanted = {_number(x, "приглашение") for x in ids}
        mode = "check" if body.get("mode") == "check" else "send"
        ledgers = await store.load(pool, uid, sorted(wanted))
        if len(ledgers) != len(wanted):
            raise store.NotFound("Приглашение не найдено")
        if await _running(pool, uid, ledgers):
            raise store.Conflict("По этому приглашению уже идёт операция")
        now = int(time.time())
        if any(mode not in explain.explain(x.events, now)["actions"] for x in ledgers):
            raise store.Conflict("Состояние приглашения изменилось. Обновите экран")
        await store.ensure_shared_tables(pool)
        # Номер последней записи делает повторный запуск новой операцией, а
        # двойное нажатие — той же самой.
        try:
            op_id = await operation_bus.submit(
                pool, uid, "direct_invite",
                {"contract_ids": sorted(wanted), "mode": mode, "after": {str(x.id): len(x.events) for x in ledgers}},
                total_items=len(ledgers),
                label=("Проверка приглашений: " if mode == "check" else "Прямые приглашения: ") + str(len(ledgers)))
        except PermissionError as exc:
            return _err(str(exc) or "Требуется подписка", 403)
        for x in ledgers:
            if not any(e.kind == "queued" and e.body["op_id"] == op_id for e in x.events):
                await x.append("queued", now, {"op_id": op_id, "mode": mode})
        return {"ok": True, "op_id": op_id}

    @guard
    async def direct_invite_withdraw(request, uid, body):
        ledger = await store.one(pool, uid, _number(request.match_info["invite_id"], "приглашение"))
        if "withdraw" not in explain.explain(ledger.events, int(time.time()))["actions"]:
            raise store.Conflict("Отзывать уже нечего: итог известен")
        await ledger.append("withdraw", int(time.time()), {})
        return await one_view(uid, ledger.id)

    @guard
    async def direct_invite_repeat(request, uid, body):
        ledger = await store.one(pool, uid, _number(request.match_info["invite_id"], "приглашение"))
        note = _note(body.get("note"))
        if not note:
            raise BadRequest("Напишите, почему человека можно пригласить ещё раз")
        if await _running(pool, uid, [ledger]):
            raise store.Conflict("По этому приглашению уже идёт операция")
        if "repeat" not in explain.explain(ledger.events, int(time.time()))["actions"]:
            raise store.Conflict("Состояние приглашения изменилось. Обновите экран")
        await ledger.append("owner_repeat", int(time.time()), {"note": note})
        return await one_view(uid, ledger.id)

    app.router.add_get("/api/miniapp/direct_invites", direct_invite_list)
    app.router.add_get("/api/miniapp/direct_invites/channels", direct_invite_channels)
    app.router.add_get("/api/miniapp/direct_invites/waiting", direct_invite_waiting)
    app.router.add_post("/api/miniapp/direct_invites/compile", direct_invite_compile)
    app.router.add_post("/api/miniapp/direct_invites/run", direct_invite_run)
    app.router.add_get("/api/miniapp/direct_invites/{invite_id}", direct_invite_one)
    app.router.add_post("/api/miniapp/direct_invites/{invite_id}/withdraw", direct_invite_withdraw)
    app.router.add_post("/api/miniapp/direct_invites/{invite_id}/repeat", direct_invite_repeat)
