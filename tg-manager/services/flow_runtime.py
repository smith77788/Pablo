"""Исполнитель цепочек «🧩 Конструктора» (services/flow_engine.py).

Цикл каждые несколько секунд:
  1. читает новые события общей шины (свой курсор «flow_runtime») и заводит
     прогоны цепочек, у которых узел «Событие» совпал с событием;
  2. раз в полминуты смотрит узлы «По расписанию»;
  3. берёт прогоны, у которых пришёл срок (после паузы или новые), и ведёт
     их по схеме: узел исполнился — дальше по связям его выхода.

Прогон держит очередь узлов к исполнению (queue), данные (ctx) и журнал
узлов (node_log). Узел снимается с очереди и записывается ДО исполнения:
упавший посреди действия процесс не повторит отправку сообщения второй раз
(правило проекта — необратимое отмечается до него).

Защита от петель: не больше MAX_STEPS_PER_RUN узлов за прогон и не больше
_RUNS_PER_WINDOW прогонов одной цепочки за _WINDOW_MIN минут — действие
цепочки («Поставить тег») пишет событие, и цепочка на это событие иначе
запускала бы сама себя бесконечно.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from services import automation_events as bus
from services import flow_engine as fe

log = logging.getLogger(__name__)

CONSUMER = "flow_runtime"
_TICK_SECONDS = 5
_SCHEDULE_EVERY = 30
_BATCH = 50
_CLAIM_SECONDS = 120
_RUNS_PER_WINDOW = 60
_WINDOW_MIN = 10
_LOG_MAX = 300
_NODE_OUT_MAX = 4000
_HTTP_MAX_BODY = 64 * 1024


def _as_dict(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            v = json.loads(raw)
            return v if isinstance(v, dict) else {}
        except ValueError:
            return {}
    return {}


def _as_list(raw) -> list:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        try:
            v = json.loads(raw)
            return v if isinstance(v, list) else []
        except ValueError:
            return []
    return []


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _small(v) -> Any:
    """Выход узла в данных прогона — не больше нескольких КБ. ЧИСТАЯ."""
    try:
        s = json.dumps(v, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(v)[:_NODE_OUT_MAX]
    if len(s) <= _NODE_OUT_MAX:
        return json.loads(s)
    return s[:_NODE_OUT_MAX]


def initial_ctx(event_type: str, event: dict | None, bot_id=None, chat_id=None) -> dict:
    """Данные прогона на старте. ЧИСТАЯ."""
    ev = event if isinstance(event, dict) else {}
    return {"event_type": event_type or "", "event": ev,
            "bot_id": bot_id, "chat_id": chat_id,
            "deal_id": ev.get("deal_id"), "vars": {}, "nodes": {}}


def event_trigger_matches(node: dict, ev: dict) -> bool:
    """Узел «Событие» и событие шины. ЧИСТАЯ."""
    if node.get("type") != "trigger.event":
        return False
    p = node.get("params") or {}
    if p.get("event") != ev.get("event_type"):
        return False
    want_bot = p.get("bot_id")
    return not want_bot or int(want_bot) == int(ev.get("bot_id") or 0)


# ── Запуск прогона ──────────────────────────────────────────────────────────

async def _too_many(conn, flow_id: int) -> bool:
    n = await conn.fetchval(
        """SELECT count(*) FROM flow_runs
            WHERE flow_id=$1 AND NOT is_test
              AND created_at > now() - make_interval(mins => $2)""",
        flow_id, _WINDOW_MIN)
    return int(n or 0) >= _RUNS_PER_WINDOW


async def start_run(conn, flow: dict, trigger_node: str, ctx: dict, *,
                    kind: str, trigger_event_id: int | None = None,
                    is_test: bool = False) -> int | None:
    """Завести прогон цепочки от узла запуска. id или None (повтор события
    или предел запусков)."""
    graph = _as_dict(flow.get("graph"))
    if not is_test and await _too_many(conn, flow["id"]):
        log.warning("flow_runtime: цепочка %s упёрлась в предел запусков", flow["id"])
        await record_skipped(conn, flow, trigger_node, kind,
                             f"Цепочка запускалась слишком часто: больше {_RUNS_PER_WINDOW} "
                             f"раз за {_WINDOW_MIN} минут. Лишние запуски пропущены — "
                             "проверьте, не зациклилась ли она")
        return None
    queue = [{"node": nid, "at": None} for nid in fe.successors(graph, trigger_node, "main")]
    node = fe.node_by_id(graph, trigger_node) or {}
    first = [{"node": trigger_node, "status": "ok", "out": "main",
              "note": fe.node_title(node), "at": _now().isoformat()}]
    return await conn.fetchval(
        """INSERT INTO flow_runs
               (flow_id, owner_id, status, trigger_node, trigger_kind, trigger_event_id,
                is_test, graph_snapshot, queue, ctx, node_log, next_run_at, steps)
           VALUES ($1, $2, 'running', $3, $4, $5, $6, $7::jsonb, $8::jsonb, $9::jsonb,
                   $10::jsonb, now(), 1)
           ON CONFLICT (flow_id, trigger_node, trigger_event_id)
              WHERE trigger_event_id IS NOT NULL DO NOTHING
           RETURNING id""",
        flow["id"], flow["owner_id"], trigger_node, kind, trigger_event_id, is_test,
        json.dumps(graph), json.dumps(queue), json.dumps(ctx, default=str),
        json.dumps(first, ensure_ascii=False))


async def record_skipped(conn, flow: dict, trigger_node: str, kind: str, reason: str) -> None:
    """Пропущенный запуск — в историю цепочки, а не только в журнал сервера:
    владелец видит его в списке цепочек и в запусках. Одна запись на причину
    за окно, чтобы поток событий не засыпал историю. Сбой записи не мешает
    исполнителю."""
    try:
        seen = await conn.fetchval(
            """SELECT 1 FROM flow_runs
                WHERE flow_id=$1 AND status='failed' AND steps=0 AND error=$2
                  AND created_at > now() - make_interval(mins => $3)""",
            flow["id"], reason, _WINDOW_MIN)
        if seen:
            return
        node = fe.node_by_id(_as_dict(flow.get("graph")), trigger_node) or {}
        entry = [{"node": trigger_node, "status": "error", "out": "error",
                  "note": reason[:200], "at": _now().isoformat()}]
        await conn.execute(
            """INSERT INTO flow_runs
                   (flow_id, owner_id, status, trigger_node, trigger_kind, is_test,
                    graph_snapshot, queue, ctx, node_log, steps, error, finished_at)
               VALUES ($1, $2, 'failed', $3, $4, FALSE, $5::jsonb, '[]'::jsonb, '{}'::jsonb,
                       $6::jsonb, 0, $7, now())""",
            flow["id"], flow["owner_id"], trigger_node, kind,
            json.dumps(_as_dict(flow.get("graph"))),
            json.dumps(entry, ensure_ascii=False), reason)
        log.info("flow_runtime: цепочка %s, «%s»: запуск пропущен — %s",
                 flow["id"], fe.node_title(node), reason)
    except Exception:
        log.exception("flow_runtime: пропуск запуска цепочки %s не записан", flow.get("id"))


def _trigger_nodes(graph: dict, ntype: str) -> list[dict]:
    return [n for n in graph.get("nodes") or [] if n.get("type") == ntype]


async def dispatch_events(pool) -> int:
    """Новые события шины → прогоны цепочек с подходящим узлом «Событие»."""
    last = await bus.get_cursor(pool, CONSUMER)
    events = await bus.read_since(pool, last)
    if not events:
        return 0
    owners = list({e["owner_id"] for e in events})
    rows = await pool.fetch(
        """SELECT id, owner_id, graph FROM flow_definitions
            WHERE owner_id = ANY($1::bigint[]) AND is_active
              AND graph->'nodes' @> '[{"type": "trigger.event"}]'::jsonb""",
        owners)
    by_owner: dict[int, list[dict]] = {}
    for r in rows:
        d = dict(r)
        d["graph"] = _as_dict(d["graph"])
        by_owner.setdefault(d["owner_id"], []).append(d)
    started = 0
    for ev in events:
        data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        for flow in by_owner.get(ev["owner_id"], []):
            for node in _trigger_nodes(flow["graph"], "trigger.event"):
                if not event_trigger_matches(node, ev):
                    continue
                try:
                    rid = await start_run(
                        pool, flow, node["id"],
                        initial_ctx(ev["event_type"], data, ev.get("bot_id"), ev.get("chat_id")),
                        kind="event", trigger_event_id=ev["id"])
                except Exception:
                    log.exception("flow_runtime: запуск цепочки %s по событию %s",
                                  flow["id"], ev["id"])
                    await record_skipped(pool, flow, node["id"], "event",
                                         "Не удалось запустить цепочку по событию: "
                                         "внутренняя ошибка, событие пропущено")
                    continue
                if rid:
                    started += 1
        await bus.advance_cursor(pool, CONSUMER, ev["id"])
    return started


async def _owner_tz(pool, owner_id: int) -> str | None:
    try:
        return await pool.fetchval(
            "SELECT tz FROM notification_settings WHERE user_id=$1", owner_id)
    except Exception:
        return None


async def _claim_slot(pool, key: str, slot: int) -> bool:
    """Занять окно расписания: два исполнителя не запустят его дважды."""
    got = await pool.fetchval(
        """INSERT INTO automation_cursors (consumer, last_id, updated_at)
           VALUES ($1, $2, now())
           ON CONFLICT (consumer) DO UPDATE
              SET last_id = EXCLUDED.last_id, updated_at = now()
            WHERE automation_cursors.last_id < EXCLUDED.last_id
           RETURNING last_id""",
        key, int(slot))
    return bool(got)


async def scan_schedules(pool, now: datetime | None = None) -> int:
    from services.workflow_runtime import schedule_due
    now = now or _now()
    rows = await pool.fetch(
        """SELECT id, owner_id, graph FROM flow_definitions
            WHERE is_active AND graph->'nodes' @> '[{"type": "trigger.schedule"}]'::jsonb""")
    started = 0
    for r in rows:
        flow = dict(r)
        flow["graph"] = _as_dict(flow["graph"])
        for node in _trigger_nodes(flow["graph"], "trigger.schedule"):
            p = node.get("params") or {}
            if p.get("mode") == "every":
                slot = fe.every_slot(now.timestamp(), int(p.get("minutes") or 60))
            else:
                slot = schedule_due(now, str(p.get("at") or ""),
                                    await _owner_tz(pool, flow["owner_id"]))
                if slot is None:
                    continue
            if not await _claim_slot(pool, f"flow_schedule:{flow['id']}:{node['id']}", slot):
                continue
            try:
                if await start_run(pool, flow, node["id"],
                                   initial_ctx("schedule", {"at": now.isoformat()}),
                                   kind="schedule"):
                    started += 1
            except Exception:
                log.exception("flow_runtime: запуск цепочки %s по расписанию", flow["id"])
                await record_skipped(pool, flow, node["id"], "schedule",
                                     "Не удалось запустить цепочку по расписанию: "
                                     "внутренняя ошибка, этот запуск пропущен")
    return started


# ── Завершение операций ────────────────────────────────────────────────────
#
# Операции (парсер, инвайт, публикация…) не пишут в шину событий: их итог
# лежит в operation_queue. Исполнитель сам смотрит туда раз в _SCHEDULE_EVERY
# секунд по курсору времени завершения — горячий путь воркера не тронут.
# Курсор — миллисекунды по часам базы в automation_cursors; первый проход
# только ставит его на «сейчас», чтобы прошлые операции не запустили цепочки
# задним числом. Повтор одной операции отсекает уникальный индекс прогонов.

_OPS_CURSOR = "flow_runtime:ops"
_OPS_BATCH = 200


def operation_ctx(op: dict) -> dict:
    """Данные прогона от завершённой операции."""
    try:
        from services.operation_bus import OP_REGISTRY
    except Exception:  # реестр недоступен — подпись из названия операции
        OP_REGISTRY = {}
    meta = OP_REGISTRY.get(op.get("op_type") or "") or {}
    status = str(op.get("status") or "")
    data = {
        "op_id": op.get("id"),
        "op_type": op.get("op_type") or "",
        "op_name": (str(op.get("label") or "").strip()[:80]
                    or meta.get("description") or "операция"),
        "status": status,
        "status_ru": fe.OP_STATUS_RU.get(status, status),
        "done": int(op.get("done_items") or 0),
        "total": int(op.get("total_items") or 0),
        "error": str(op.get("error_msg") or "")[:500],
    }
    return initial_ctx("operation.finished", data)


async def _ops_cursor(pool) -> int | None:
    return await pool.fetchval(
        "SELECT last_id FROM automation_cursors WHERE consumer=$1", _OPS_CURSOR)


async def _set_ops_cursor(pool, ms: int) -> None:
    await pool.execute(
        """INSERT INTO automation_cursors (consumer, last_id, updated_at)
           VALUES ($1, $2, now())
           ON CONFLICT (consumer) DO UPDATE
              SET last_id = GREATEST(automation_cursors.last_id, EXCLUDED.last_id),
                  updated_at = now()""",
        _OPS_CURSOR, int(ms))


# finished_at ставится временем начала транзакции, а видна строка после
# коммита: смотрим только то, что завершилось не позже минуты назад.
_OPS_LAG_MS = 60_000


async def scan_operations(pool, now_ms: int | None = None) -> int:
    """Завершённые операции → прогоны цепочек с узлом «Операция завершилась»."""
    if now_ms is None:
        db_ms = await pool.fetchval("SELECT (extract(epoch FROM now()) * 1000)::bigint")
        now_ms = int(db_ms) - _OPS_LAG_MS
    cursor = await _ops_cursor(pool)
    rows = await pool.fetch(
        """SELECT id, owner_id, graph FROM flow_definitions
            WHERE is_active AND graph->'nodes' @> '[{"type": "trigger.operation"}]'::jsonb""")
    if cursor is None or not rows:
        # Нечего запускать или первый проход: только сдвинуть курсор.
        await _set_ops_cursor(pool, now_ms)
        return 0
    by_owner: dict[int, list[dict]] = {}
    for r in rows:
        d = dict(r)
        d["graph"] = _as_dict(d["graph"])
        by_owner.setdefault(d["owner_id"], []).append(d)
    from services import op_status
    ops = await pool.fetch(
        f"""SELECT id, owner_id, op_type, status, label, done_items, total_items, {op_status.sql_error_reason()} AS error_msg,
                  (extract(epoch FROM finished_at) * 1000)::bigint AS fin_ms
             FROM operation_queue
            WHERE owner_id = ANY($1::bigint[])
              AND status = ANY($2::text[])
              AND finished_at > to_timestamp($3::double precision / 1000)
              AND finished_at <= to_timestamp($4::double precision / 1000)
            ORDER BY finished_at, id
            LIMIT $5""",
        list(by_owner), ["done", "partial", "failed", "cancelled"],
        int(cursor), now_ms, _OPS_BATCH)
    started = 0
    for op in ops:
        op = dict(op)
        for flow in by_owner.get(op["owner_id"], []):
            for node in _trigger_nodes(flow["graph"], "trigger.operation"):
                if not fe.operation_trigger_matches(node, op["op_type"], op["status"]):
                    continue
                try:
                    rid = await start_run(pool, flow, node["id"], operation_ctx(op),
                                          kind="operation", trigger_event_id=op["id"])
                except Exception:
                    log.exception("flow_runtime: запуск цепочки %s по операции %s",
                                  flow["id"], op["id"])
                    await record_skipped(pool, flow, node["id"], "operation",
                                         "Не удалось запустить цепочку по завершению "
                                         "операции: внутренняя ошибка")
                    continue
                if rid:
                    started += 1
    # Неполная пачка — всё до «сейчас» просмотрено; полная — до последней.
    if len(ops) < _OPS_BATCH:
        await _set_ops_cursor(pool, now_ms)
    elif ops:
        await _set_ops_cursor(pool, int(ops[-1]["fin_ms"]))
    return started


async def start_from_webhook(pool, token: str, body) -> tuple[int, dict]:
    """POST /webhook/flow/{token}: (код ответа, тело)."""
    token = str(token or "")
    if not (16 <= len(token) <= 64) or not token.replace("-", "").replace("_", "").isalnum():
        return 404, {"ok": False, "error": "not found"}
    row = await pool.fetchrow(
        "SELECT id, owner_id, graph, is_active FROM flow_definitions WHERE inbound_token=$1",
        token)
    if not row:
        return 404, {"ok": False, "error": "not found"}
    flow = dict(row)
    flow["graph"] = _as_dict(flow["graph"])
    if not flow["is_active"]:
        return 409, {"ok": False, "error": "flow is off"}
    nodes = _trigger_nodes(flow["graph"], "trigger.webhook")
    if not nodes:
        return 409, {"ok": False, "error": "no webhook trigger"}
    data = bus._clip(body if isinstance(body, dict) else {"body": body})
    rid = await start_run(pool, flow, nodes[0]["id"],
                          initial_ctx("webhook.received", data), kind="webhook")
    if not rid:
        return 429, {"ok": False, "error": "too many runs"}
    return 200, {"ok": True, "run_id": rid}


def new_inbound_token() -> str:
    return secrets.token_urlsafe(24)


# ── Исполнение узлов ────────────────────────────────────────────────────────

class NodeError(Exception):
    """Узел не выполнен: причина по-русски уходит в журнал и в {{error}}."""


async def _owned_bot_token(pool, owner_id: int, bot_id) -> str:
    if not bot_id:
        raise NodeError("не выбран бот: у события нет бота, укажите его в узле")
    row = await pool.fetchrow(
        "SELECT token FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND is_active=TRUE",
        int(bot_id), owner_id)
    if not row or not row["token"]:
        raise NodeError("бот не найден среди ваших или выключен")
    return row["token"]


def _person(ctx: dict) -> tuple[int, int]:
    try:
        bot_id, chat_id = int(ctx.get("bot_id") or 0), int(ctx.get("chat_id") or 0)
    except (TypeError, ValueError):
        bot_id = chat_id = 0
    if not bot_id or not chat_id:
        raise NodeError("в данных нет человека из бота: узлу нужен запуск событием от бота")
    return bot_id, chat_id


async def run_node(pool, http, main_bot, run: dict, node: dict, ctx: dict
                   ) -> tuple[str, dict, datetime | None]:
    """Исполнить узел: (выход, его данные, «не раньше» для следующих)."""
    t = node["type"]
    p = node.get("params") or {}
    owner = int(run["owner_id"])

    def r(key: str) -> str:
        return fe.render(p.get(key) or "", ctx)

    if t == "logic.if":
        ok = fe.check_condition(r("value"), p.get("op") or "eq", r("compare"))
        return ("yes" if ok else "no"), {"result": ok}, None
    if t == "logic.delay":
        mins = int(p.get("minutes") or 1)
        return "main", {"minutes": mins}, _now() + timedelta(minutes=mins)
    if t == "logic.set":
        name = str(p.get("name") or "").strip()
        if not fe._VAR_RE.match(name):
            raise NodeError("имя переменной — латиница, цифры и _")
        val = r("value")
        ctx.setdefault("vars", {})[name] = val
        return "main", {"name": name, "value": val}, None
    if t == "act.notify":
        text = r("text").strip()
        if not text:
            raise NodeError("пустой текст уведомления")
        if main_bot is None:
            raise NodeError("бот Infragram сейчас недоступен")
        from database import db
        prefs = await db.get_notification_settings(pool, owner)
        if not prefs.get("leads", True):
            raise NodeError("уведомления о заявках выключены в настройках уведомлений — "
                            "включите их, иначе этот узел ничего не пришлёт")
        name = html.escape(str(run.get("flow_name") or "цепочка"))
        card = f"🧩 <b>{name}</b>\n{html.escape(text)}"
        if not await db.notify_if_enabled(pool, main_bot, owner, "leads", card,
                                          dedup_key=f"flow:{run['id']}:{node['id']}"):
            raise NodeError("уведомление не доставлено, Telegram не ответил")
        return "main", {"text": text}, None
    if t == "act.message":
        from services import bot_api
        from services.workflow_runtime import SEND_ERRORS_RU
        token = await _owned_bot_token(pool, owner, p.get("bot_id") or ctx.get("bot_id"))
        chat = r("chat").strip()
        text = r("text").strip()
        if not text:
            raise NodeError("пустой текст сообщения")
        if chat.lstrip("-").isdigit():
            target: Any = int(chat)
        elif chat.startswith("@") and 5 <= len(chat) <= 33:
            target = chat
        else:
            raise NodeError("кому писать — id чата ({{chat_id}}), @канал или -100…")
        if http is None:
            raise NodeError("нет связи с Telegram")
        ok, _retry, cat = await bot_api.send_message_classified(
            http, token, target, html.escape(text))
        if not ok:
            raise NodeError(SEND_ERRORS_RU.get(cat or "other", SEND_ERRORS_RU["other"]))
        return "main", {"chat": chat, "text": text}, None
    if t == "act.tag":
        from database import db
        bot_id, chat_id = _person(ctx)
        await _owned_bot_token(pool, owner, bot_id)
        tag = r("tag").strip()[:64]
        if not tag:
            raise NodeError("не указан тег")
        if p.get("mode") == "remove":
            await db.remove_user_tag(pool, bot_id, chat_id, tag)
        else:
            await db.add_user_tag(pool, bot_id, chat_id, tag)
        return "main", {"tag": tag, "mode": p.get("mode") or "add"}, None
    if t == "act.deal":
        title = r("title").strip()[:200] or "Сделка из цепочки"
        stage = p.get("stage") if p.get("stage") in fe.DEAL_STAGES else "lead"
        num = fe._to_float(r("amount")) if str(p.get("amount") or "").strip() else None
        amount = Decimal(str(round(num, 2))) if num is not None else None
        ev = ctx.get("event") or {}
        contact = ev.get("username") and "@" + str(ev["username"]) or ev.get("name") \
            or ev.get("first_name") or (str(ctx.get("chat_id")) if ctx.get("chat_id") else None)
        deal_id = await pool.fetchval(
            """INSERT INTO crm_deals (owner_id, title, contact, stage, value, notes, created_at)
               VALUES ($1, $2, $3, $4, COALESCE($5::numeric, 0), $6, now()) RETURNING id""",
            owner, title, (str(contact)[:200] if contact else None), stage, amount,
            f"Создана цепочкой «{run.get('flow_name') or ''}»"[:500])
        ctx["deal_id"] = deal_id
        await bus.emit(pool, owner, "deal.created",
                       {"deal_id": deal_id, "title": title, "source": "flow",
                        "flow_id": run.get("flow_id")},
                       bot_id=ctx.get("bot_id"), chat_id=ctx.get("chat_id"))
        return "main", {"deal_id": deal_id, "title": title}, None
    if t == "act.deal_stage":
        from database import db
        try:
            deal_id = int(float(r("deal").strip()))
        except ValueError:
            raise NodeError("номер сделки — число, например {{deal_id}}") from None
        stage = p.get("stage") if p.get("stage") in fe.DEAL_STAGES else "won"
        if not await db.move_crm_deal_stage(pool, deal_id, owner, stage, source="flow"):
            raise NodeError(f"сделка №{deal_id} не найдена среди ваших")
        return "main", {"deal_id": deal_id, "stage": stage}, None
    if t == "act.scenario":
        from services import workflow_runtime as wr
        bot_id, chat_id = _person(ctx)
        wf = await pool.fetchrow(
            """SELECT id, owner_id, bot_id, steps, steps_version, allow_reentry
                 FROM workflow_definitions
                WHERE id=$1 AND owner_id=$2 AND is_active AND legacy_kind IS NULL""",
            int(p.get("workflow_id") or 0), owner)
        if not wf:
            raise NodeError("сценарий не найден или выключен")
        rid = await wr.start_run(pool, dict(wf), bot_id, chat_id,
                                 input_data={"event_type": "flow.handoff",
                                             "event": {"flow_id": run.get("flow_id")}})
        return "main", {"workflow_run_id": rid, "started": bool(rid)}, None
    if t == "act.broadcast":
        await _mass_guard(pool, run, node)
        from services import broadcaster
        text = r("text").strip()
        if not text:
            raise NodeError("пустой текст рассылки")
        try:
            bot_id = int(p.get("bot_id") or 0)
        except (TypeError, ValueError):
            bot_id = 0
        if not bot_id:
            raise NodeError("не выбран бот для рассылки")
        res = await broadcaster.mass_broadcast_with_scheduling(
            pool, owner, bot_id, text, {"segment": p.get("segment") or "all"})
        if not res.get("ok"):
            raise NodeError(str(res.get("error") or "рассылка не поставлена в очередь"))
        return "main", {"op_id": res.get("op_id"), "broadcast_id": res.get("broadcast_id")}, None
    if t == "act.repeat_op":
        await _mass_guard(pool, run, node)
        new_id = await repeat_operation(pool, owner, int(p.get("op_id") or 0))
        return "main", {"op_id": new_id}, None
    if t == "act.http":
        return "main", await _http(http, p, ctx), None
    raise NodeError("этот модуль конструктор пока не умеет исполнять")


async def _mass_guard(pool, run: dict, node: dict) -> None:
    """Массовый узел — не чаще раза в MASS_MIN_INTERVAL_MIN: расписание
    «каждые 5 минут» или петля событий иначе гоняли бы инвайт и рассылку
    по кругу, а это риск бана аккаунтов и спам подписчикам."""
    if run.get("is_test"):
        return
    seen = await pool.fetchval(
        """SELECT 1 FROM flow_runs
            WHERE flow_id=$1 AND id <> $2 AND NOT is_test
              AND created_at > now() - make_interval(mins => $3)
              AND node_log @> $4::jsonb
            LIMIT 1""",
        run["flow_id"], run["id"], fe.MASS_MIN_INTERVAL_MIN,
        json.dumps([{"node": node["id"], "status": "ok"}]))
    if seen:
        raise NodeError(f"массовый узел уже запускался меньше {fe.MASS_MIN_INTERVAL_MIN} минут "
                        "назад — пропущен, чтобы не рассылать и не приглашать по кругу")


async def repeat_operation(pool, owner: int, op_id: int) -> int:
    """Копия прошлой операции владельца общей дверью шины — те же проверки,
    что у кнопки «Повторить с правками» (mini_app_operations.clone_operation)."""
    from services import op_params_view as opv
    from services import op_status
    from services import operation_bus as obus
    if op_id <= 0:
        raise NodeError("не выбрана операция")
    row = await pool.fetchrow(
        f"SELECT op_type, params, label, status, total_items, "
        f"{op_status.sql_error_reason()} AS error_msg, "
        "(result IS NOT NULL AND result <> 'null'::jsonb) AS stop_confirmed, "
        "(dead_letter_receipt_due_at IS NOT NULL AND result IS NULL) AS receipt_pending, "
        "(result->>'project_publish_scope_refused' IS NOT NULL "
        " OR result->>'recurring_stop_reason' IS NOT NULL) AS review_required "
        "FROM operation_queue WHERE id=$1 AND owner_id=$2", op_id, owner)
    if not row:
        raise NodeError(f"операция №{op_id} не найдена среди ваших")
    stop = obus.retry_stop_blocker(row)
    if stop:
        raise NodeError(stop)
    params = _as_dict(row["params"])
    if dict(row).get("review_required") or (
            row["op_type"] == "deploy_network" and "topology_digest" in params):
        raise NodeError("эту операцию нужно перезапускать с экрана: сначала сверьте цели")
    if not op_status.is_terminal(row["status"]):
        raise NodeError(f"операция №{op_id} ещё идёт — копию запустить нельзя")
    family = await obus.retry_family_ids(pool, op_id)
    live = await pool.fetchval(
        "SELECT id FROM operation_queue "
        " WHERE owner_id = $1 AND id <> $2 AND status = ANY($3::text[]) "
        "   AND (id = ANY($4::bigint[]) OR params->>'cloned_from_op' = $5) "
        " ORDER BY id DESC LIMIT 1",
        owner, op_id, sorted(op_status.IN_FLIGHT), family, str(op_id))
    if live:
        raise NodeError(f"копия операции №{op_id} уже идёт (№{int(live)})")
    try:
        new_params = opv.clone_params(row["op_type"], params, None)
    except ValueError as exc:
        raise NodeError(str(exc)) from None
    new_params["cloned_from_op"] = op_id
    label = (row["label"] or "").strip()
    label = (label[:80] + " · " if label else "") + f"копия #{op_id} из конструктора"
    try:
        return await obus.submit(pool, owner, row["op_type"], new_params,
                                 total_items=int(row["total_items"] or 0), label=label)
    except PermissionError as exc:
        raise NodeError(str(exc) or "нужна подписка или сработал предохранитель") from None
    except (obus.DeadLetterReceiptPending, obus.DeadLetterSourceBusy):
        raise NodeError("источник операции ещё не подтверждён — повторите позже") from None
    except ValueError:
        raise NodeError(f"тип операции «{row['op_type']}» больше не поддерживается") from None


async def _http(http, p: dict, ctx: dict) -> dict:
    import aiohttp

    from services.security import guarded_session, resolve_url_is_public
    url = fe.render(p.get("url") or "", ctx).strip()
    if not url.startswith(("https://", "http://")):
        raise NodeError("адрес запроса должен начинаться с https://")
    if not await resolve_url_is_public(url):
        raise NodeError("адрес внутренний или не найден: запросы во внутренние сети запрещены")
    if http is None:
        raise NodeError("нет сетевого соединения")
    method = "GET" if p.get("method") == "GET" else "POST"
    kw: dict[str, Any] = {"timeout": aiohttp.ClientTimeout(total=10), "allow_redirects": False}
    if method == "POST":
        body = fe.render(p.get("body") or "", ctx)
        try:
            kw["json"] = json.loads(body) if body.strip() else {}
        except ValueError:
            kw["data"] = body.encode("utf-8")
            kw["headers"] = {"Content-Type": "text/plain; charset=utf-8"}
    try:
        async with guarded_session(http) as safe, safe.request(method, url, **kw) as resp:
            raw = await resp.content.read(_HTTP_MAX_BODY)
            status = resp.status
    except Exception:
        raise NodeError("сервис не ответил (сеть или тайм-аут 10 с)") from None
    text = raw.decode("utf-8", "replace")
    try:
        parsed: Any = json.loads(text) if text.strip() else None
    except ValueError:
        parsed = text[:2000]
    if not 200 <= status < 300:
        raise NodeError(f"сервис ответил кодом {status}")
    return {"status": status, "body": _small(parsed)}


# ── Ведение прогона ─────────────────────────────────────────────────────────

def _ready_index(queue: list, now: datetime) -> int | None:
    for i, item in enumerate(queue):
        at = item.get("at")
        if not at:
            return i
        try:
            if datetime.fromisoformat(at) <= now:
                return i
        except ValueError:
            return i
    return None


def _next_at(queue: list) -> datetime | None:
    times = []
    for item in queue:
        try:
            times.append(datetime.fromisoformat(item["at"]))
        except (KeyError, TypeError, ValueError):
            return _now()
    return min(times) if times else None


async def advance(pool, http, main_bot, run: dict, *, budget: int = 60) -> None:
    """Вести прогон, пока есть готовые узлы (не больше budget за заход)."""
    graph = _as_dict(run.get("graph_snapshot"))
    queue = _as_list(run.get("queue"))
    ctx = _as_dict(run.get("ctx"))
    nlog = _as_list(run.get("node_log"))
    steps = int(run.get("steps") or 0)
    if run.get("flow_name") is None:
        run["flow_name"] = await pool.fetchval(
            "SELECT name FROM flow_definitions WHERE id=$1", run["flow_id"]) or ""
    status, error = "running", None
    for _ in range(budget):
        i = _ready_index(queue, _now())
        if i is None:
            break
        item = queue.pop(i)
        steps += 1
        if steps > fe.MAX_STEPS_PER_RUN:
            status, error = "failed", (f"Цепочка зациклилась: больше {fe.MAX_STEPS_PER_RUN} "
                                       "шагов за один прогон")
            break
        node = fe.node_by_id(graph, str(item.get("node") or ""))
        if not node:
            continue
        # Узел снят с очереди ДО исполнения: сбой процесса не повторит действие.
        await pool.execute(
            "UPDATE flow_runs SET queue=$2::jsonb, steps=$3 WHERE id=$1",
            run["id"], json.dumps(queue), steps)
        entry = {"node": node["id"], "at": _now().isoformat()}
        try:
            out, data, not_before = await run_node(pool, http, main_bot, run, node, ctx)
            ctx.setdefault("nodes", {})[node["id"]] = _small(data)
            entry.update(status="ok", out=out)
            if node["type"] == "logic.delay":
                entry["note"] = f"пауза {data.get('minutes')} мин"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            reason = str(exc) if isinstance(exc, NodeError) else "внутренняя ошибка узла"
            if not isinstance(exc, NodeError):
                log.exception("flow_runtime: узел %s прогона %s", node["id"], run["id"])
            entry.update(status="error", out="error", note=reason)
            ctx["error"] = reason
            out, not_before = "error", None
            if not fe.successors(graph, node["id"], "error"):
                nlog.append(entry)
                status, error = "failed", f"«{fe.node_title(node)}»: {reason}"
                break
        nlog.append(entry)
        at = not_before.isoformat() if not_before else None
        queue.extend({"node": nid, "at": at} for nid in fe.successors(graph, node["id"], out))
    if status == "running":
        if not queue:
            status = "done"
        elif _ready_index(queue, _now()) is None:
            status = "waiting"
    nxt = None if status in ("done", "failed") else (_next_at(queue) or _now())
    await pool.execute(
        """UPDATE flow_runs
              SET status=$2, queue=$3::jsonb, ctx=$4::jsonb, node_log=$5::jsonb,
                  steps=$6, error=$7, next_run_at=$8, claimed_until=NULL,
                  finished_at = CASE WHEN $2 IN ('done', 'failed') THEN now() END
            WHERE id=$1""",
        run["id"], status, json.dumps(queue), json.dumps(ctx, default=str),
        json.dumps(nlog[-_LOG_MAX:], ensure_ascii=False, default=str),
        steps, error, nxt)
    run.update(status=status, error=error, node_log=nlog[-_LOG_MAX:], ctx=ctx, queue=queue)
    if status == "failed" and not run.get("is_test"):
        await _alert_failure(pool, main_bot, run, error or "ошибка")


# Сбой цепочки, запущенной без владельца (событие, расписание, операция),
# иначе виден только тому, кто откроет её историю. Пишем ему сами — не чаще
# раза в час на цепочку, чтобы поток падающих запусков не засыпал личку.
_ALERT_EVERY_MIN = 60


async def _alert_failure(pool, main_bot, run: dict, error: str) -> None:
    try:
        earlier = await pool.fetchval(
            """SELECT 1 FROM flow_runs
                WHERE flow_id=$1 AND id<>$2 AND status='failed' AND NOT is_test AND steps>0
                  AND finished_at > now() - make_interval(mins => $3)""",
            run["flow_id"], run["id"], _ALERT_EVERY_MIN)
        if earlier:
            return
        from database import db
        name = html.escape(str(run.get("flow_name") or "цепочка"))
        card = (f"⚠️ Цепочка <b>{name}</b> остановилась с ошибкой\n"
                f"{html.escape(str(error)[:400])}\n"
                "Подробности — в «🧩 Конструкторе», в истории её запусков.")
        await db.notify_if_enabled(pool, main_bot, int(run["owner_id"]), "op_complete", card,
                                   dedup_key=f"flow_fail:{run['flow_id']}")
    except Exception:
        log.exception("flow_runtime: владелец не предупреждён о сбое прогона %s", run.get("id"))


async def _claim_due(pool) -> list[dict]:
    rows = await pool.fetch(
        """UPDATE flow_runs r
              SET claimed_until = now() + make_interval(secs => $2), status='running'
            WHERE r.id IN (
                  SELECT id FROM flow_runs
                   WHERE status IN ('running', 'waiting')
                     AND next_run_at <= now()
                     AND (claimed_until IS NULL OR claimed_until < now())
                   ORDER BY next_run_at
                   LIMIT $1
                   FOR UPDATE SKIP LOCKED)
        RETURNING r.*""",
        _BATCH, _CLAIM_SECONDS)
    return [dict(r) for r in rows]


async def tick(pool, http, main_bot, state: dict) -> None:
    try:
        await dispatch_events(pool)
    except Exception:
        log.exception("flow_runtime: разбор событий")
    if time.monotonic() - state.get("sched", 0.0) >= _SCHEDULE_EVERY:
        state["sched"] = time.monotonic()
        try:
            await scan_schedules(pool)
        except Exception:
            log.exception("flow_runtime: расписание")
        try:
            await scan_operations(pool)
        except Exception:
            log.exception("flow_runtime: завершение операций")
    for run in await _claim_due(pool):
        try:
            await advance(pool, http, main_bot, run)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("flow_runtime: прогон %s", run.get("id"))
            try:
                await pool.execute(
                    """UPDATE flow_runs SET status='failed', finished_at=now(), claimed_until=NULL,
                              error='Внутренняя ошибка исполнителя'
                        WHERE id=$1 AND status IN ('running', 'waiting')""", run["id"])
            except Exception:
                log.exception("flow_runtime: сбой прогона %s не записан", run.get("id"))


async def run(pool, http, main_bot=None) -> None:
    """Фоновый цикл исполнителя цепочек."""
    log.info("flow_runtime: исполнитель цепочек конструктора запущен")
    state: dict[str, float] = {}
    while True:
        try:
            await tick(pool, http, main_bot, state)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("flow_runtime: цикл")
        await asyncio.sleep(_TICK_SECONDS)
