"""Операция `direct_invite`: провести выбранные контракты через runner.

Аккаунт у контракта один и не подменяется: если Telegram ограничил его, его
остальные приглашения остаются неотправленными, а не уходят через соседа.
"""
from __future__ import annotations

import logging
import time

from services import outcome_codes as oc
from services.direct_invite import explain, runner, store
from services.direct_invite.belief import SETTLE_S, STATUSES, fold
from services.direct_invite.ledger import LedgerLost
from services.direct_invite.telegram import Port

log = logging.getLogger(__name__)

_CODE = {"confirmed": oc.OK, "already": oc.ALREADY_MEMBER, "present": oc.OK, "refused": oc.PRIVACY_RESTRICTED,
         "unknown": oc.OUTCOME_UNKNOWN, "conflict": oc.OUTCOME_UNKNOWN, "left": oc.ERROR,
         "blocked": oc.DEFERRED, "planned": oc.DEFERRED, "withdrawn": oc.DISABLED, "not_applied": oc.ERROR}
_FLOOD = {"peer_flood": oc.PEER_FLOOD, "flood_wait": oc.FLOOD_WAIT, "pace": oc.FLOOD_WAIT}
_GOOD = ("confirmed", "already", "present")
_IDLE = ("blocked", "planned", "withdrawn")


def _clock() -> int:
    return int(time.time())


def _log_is_mute(events) -> bool:
    return any((e.kind == "log" and not e.body.get("calibrated"))
               or (e.kind == "fault" and e.body.get("during") == "log") for e in events)


async def _accounts(pool, owner_id: int, ids: set[int]) -> dict[int, dict]:
    from services import resource_selector
    rows = await resource_selector.select_all_active(
        pool, owner_id, include_ids=sorted(ids), respect_cooldown=False, action_type="invite")
    return {int(r["id"]): dict(r) for r in rows}


async def execute(pool, bot, op_id: int, owner_id: int, params: dict) -> dict:
    from services import op_worker as w

    ids = [int(x) for x in params.get("contract_ids") or []]
    check_only = params.get("mode") == "check"
    ledgers = sorted(await store.load(pool, owner_id, ids, op_id), key=lambda x: x.id)
    accounts = await _accounts(pool, owner_id, {x.contract["account"]["id"] for x in ledgers})
    halted: dict[int, str] = {}

    async def cancelled() -> bool:
        return await w._is_cancelled(pool, op_id)

    async def work(batch, *, check: bool) -> None:
        by_account: dict[int, list] = {}
        for x in batch:
            by_account.setdefault(x.contract["account"]["id"], []).append(x)
        for acc_id, mine in by_account.items():
            if acc_id in halted or await cancelled():
                continue
            await _with_account(pool, op_id, accounts.get(acc_id), mine, halted, cancelled, check=check)

    await work(ledgers, check=check_only)
    # Молчание журнала чата что-то значит только спустя SETTLE_S: одна общая
    # пауза на всю операцию и последняя сверка неизвестных. Если журнал чата не
    # читается или пуст, ждать нечего.
    waiting = [x for x in ledgers if fold(x.events).status == "unknown" and not _log_is_mute(x.events)]
    if waiting and not check_only and not await cancelled():
        await w.cancellable_pause(pool, op_id, SETTLE_S + 5, "direct_invite")
        await work(waiting, check=True)

    counts: dict[str, int] = {}
    for step, x in enumerate(ledgers, 1):
        await x.release_other_doors()
        info = explain.explain(x.events, _clock())
        counts[info["status"]] = counts.get(info["status"], 0) + 1
        status = "ok" if info["status"] in _GOOD else "skipped" if info["status"] in _IDLE else "error"
        code = _FLOOD.get(fold(x.events).code if info["status"] == "not_applied" else "", _CODE[info["status"]])
        await w._journal_write(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
            "VALUES($1,$2,$3,$4,$5,$6,$7)",
            op_id, step, x.contract["person"], status, f"{info['label']}. {info['why']}"[:500],
            x.contract["account"]["id"], code, log_ctx=f"[direct_invite op={op_id}]", where="direct_invite")
    return _result(counts, len(ledgers), halted)


def _result(counts: dict[str, int], total: int, halted: dict[int, str]) -> dict:
    good = sum(counts.get(s, 0) for s in _GOOD)
    parts = [f"{STATUSES[s].lower()}: {n}" for s, n in counts.items()]
    if halted:
        parts.append("аккаунт остановлен: " + "; ".join(
            sorted({explain.CODES[c][1].lower() for c in halted.values() if c in explain.CODES})))
    return {"status": "done" if good == total else "partial" if good else "failed",
            "ok": good, "failed": total - good, "total": total, "outcomes": counts,
            "summary": "Прямые приглашения. " + ", ".join(parts or ["нечего делать"])}


async def _with_account(pool, op_id: int, acc: dict | None, ledgers: list, halted: dict, cancelled,
                        *, check: bool) -> None:
    from services import account_manager, flood_engine, op_worker as w

    acc_id = ledgers[0].contract["account"]["id"]

    async def fault(error: str) -> None:
        for x in ledgers:
            await x.append("fault", _clock(), {"error": error, "during": "probe" if check else "preprobe"})

    if acc is None:
        # Выбор не отдал аккаунт. Называем настоящую причину: ограничение — не выход из сессии.
        for x in ledgers:
            codes = await store.door(pool, x)
            if codes and not check and fold(x.events).may_send:
                await x.append("guard", _clock(), {"codes": codes})
            else:
                await x.append("fault", _clock(), {"error": "rest" if "account_rest" in codes else "session",
                                                   "during": "probe" if check else "preprobe"})
        return
    if not await w.claim_account_for_op(op_id, acc_id):
        return await fault("busy")
    client = None
    try:
        try:
            client = await account_manager.connect_client(acc["session_str"], acc, "invite")
        except Exception as exc:
            log.warning("direct_invite op=%s acc=%s: подключение не удалось (%s)", op_id, acc_id, type(exc).__name__)
            return await fault("session" if "AuthKey" in type(exc).__name__ else "network")
        for x in ledgers:
            port = Port(client, acc_id, x.contract["channel"], x.contract["person"])
            try:
                if check:
                    await runner.reconcile(x, port, _clock)
                    continue
                out = await runner.run(x, port, _clock, door=lambda x=x: store.door(pool, x), cancelled=cancelled)
            except LedgerLost as exc:
                # Без журнала дальше нельзя: этот контракт останется честно неизвестным.
                log.error("direct_invite op=%s contract=%s: %s", op_id, x.id, exc)
                continue
            if out.halt:
                halted[acc_id] = out.halt
                if out.halt == "peer_flood":
                    await flood_engine.record_peer_flood(pool, acc_id, "invite", op_id)
                return
    finally:
        if client is not None:
            await account_manager.safe_disconnect(client)
