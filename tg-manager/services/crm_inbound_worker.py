"""Default-off owner notification worker. No production transport or registration.

Construct once per event loop with a trusted transport that only sends to
the exact owner ID. It must not reroute via chat preferences, send fallback
messages, or retry. Only a definitive refusal (request certainly not
delivered) may return REFUSED. Timeouts, exceptions, and unrecognized
receipts are UNKNOWN. The only navigation target is our inbox fragment.
"""
import asyncio
from enum import Enum
from typing import Awaitable, Callable

from services import crm_inbound_outbox as outbox

_RUNTIME_S = 12.0
_DB_S = 2.0
_TRANSPORT_S = 6.0


class TransportReceipt(Enum):
    DELIVERED = "delivered"
    REFUSED = "not_sent"
    UNKNOWN = "unknown"


class TickResult(str, Enum):
    DISABLED = "disabled"
    BUSY = "busy"
    IDLE = "idle"
    SUPPRESSED = "suppressed"
    DELIVERED = "delivered"
    REFUSED = "refused"
    UNKNOWN = "unknown"
    UNAVAILABLE = "unavailable"


Transport = Callable[[int, str, str], Awaitable[TransportReceipt]]


class CrmInboundWorker:
    def __init__(self, *, pool=None, transport: Transport | None = None, enabled: bool = False):
        self._pool = pool
        self._transport = transport
        self._enabled = enabled is True
        self._busy = False
        self._pending: set[asyncio.Task] = set()

    def _settled(self, task):
        self._pending.discard(task)
        if not task.cancelled():
            task.exception()  # Consume late results without logging private data.

    async def _call(self, fn, limit, deadline, /, *args, **kwargs):
        delay = min(limit, deadline - asyncio.get_running_loop().time())
        if delay <= 0:
            raise TimeoutError

        async def invoke():
            return await fn(*args, **kwargs)

        task = asyncio.create_task(invoke())
        self._pending.add(task)
        task.add_done_callback(self._settled)
        try:
            done, _ = await asyncio.wait({task}, timeout=delay)
            if not done:
                task.cancel()
                raise TimeoutError
            if task.cancelled():
                raise TimeoutError
            return task.result()
        except asyncio.CancelledError:
            task.cancel()
            raise

    async def tick(self) -> TickResult:
        if not self._enabled:
            return TickResult.DISABLED
        if self._pool is None or self._transport is None:
            return TickResult.UNAVAILABLE
        if self._busy or self._pending:
            return TickResult.BUSY
        self._busy = True
        try:
            deadline = asyncio.get_running_loop().time() + _RUNTIME_S
            try:
                claim = await self._call(outbox.claim_due, _DB_S, deadline, self._pool)
                if claim is None:
                    return TickResult.IDLE
                if not (type(claim.owner_id) is int and 0 < claim.owner_id < 2**63
                        and type(claim.count) is int and 0 < claim.count <= outbox.CAP):
                    return TickResult.UNAVAILABLE
                authorized = await self._call(
                    outbox.authorize_claim, _DB_S, deadline, self._pool, claim,
                )
            except Exception:
                # In particular, a timed-out permission commit must not
                # start a transport, even if it committed later.
                return TickResult.UNAVAILABLE

            if authorized is not True and authorized is not False:
                return TickResult.UNAVAILABLE
            if authorized is False:
                receipt = TransportReceipt.REFUSED
                result = TickResult.SUPPRESSED
            else:
                count = str(claim.count) if claim.count < outbox.CAP else f"{outbox.CAP}+"
                try:
                    receipt = await self._call(
                        self._transport, _TRANSPORT_S, deadline,
                        claim.owner_id, f"Новые входящие в CRM: {count}", "#inbox",
                    )
                except Exception:
                    receipt = TransportReceipt.UNKNOWN
                if receipt is TransportReceipt.DELIVERED:
                    result = TickResult.DELIVERED
                elif receipt is TransportReceipt.REFUSED:
                    result = TickResult.REFUSED
                else:
                    receipt = TransportReceipt.UNKNOWN
                    result = TickResult.UNKNOWN
            try:
                settled = await self._call(
                    outbox.finish, _DB_S, deadline, self._pool, claim,
                    outcome=receipt.value,
                )
            except Exception:
                # An unknown finish never retries the transport.
                return TickResult.UNKNOWN
            if settled is not True and result is not TickResult.SUPPRESSED:
                return TickResult.UNKNOWN
            return result
        finally:
            self._busy = False


def owner_transport(bot, pool=None) -> Transport:
    """Only the configured main bot to the exact owner private chat.

    With `pool`, the owner's private-chat topics (services/notify_topics) are
    honoured: the count lands in «Торговля и лиды». A topics group is never
    used for it — the counter stays in the owner's private chat."""
    from aiogram.exceptions import TelegramRetryAfter
    from aiogram.types import InlineKeyboardMarkup
    from bot.handlers.inline_workspace import app_button

    async def send(owner_id: int, text: str, fragment: str) -> TransportReceipt:
        if fragment != "#inbox":
            return TransportReceipt.UNKNOWN
        button = app_button("Открыть входящие", "inbox")
        markup = InlineKeyboardMarkup(inline_keyboard=[[button]]) if button is not None else None
        try:
            if pool is None:
                message = await bot.send_message(owner_id, text, reply_markup=markup)
            else:
                from services import notify_topics
                message = await notify_topics.send(pool, bot, owner_id, "crm_inbox", text,
                                                   parse_mode=None, reply_markup=markup,
                                                   private_only=True, batchable=False)
        except TelegramRetryAfter as exc:
            # Retry later only if the worker's own five-minute gap is sufficient.
            return TransportReceipt.REFUSED if 0 < exc.retry_after < 300 else TransportReceipt.UNKNOWN
        except Exception:
            return TransportReceipt.UNKNOWN
        if type(getattr(message, "message_id", None)) is int and message.message_id > 0:
            return TransportReceipt.DELIVERED
        return TransportReceipt.UNKNOWN

    return send


async def run_owner_alerts(pool, bot) -> None:
    """One attempt every two seconds globally; each owner must opt in."""
    worker = CrmInboundWorker(pool=pool, transport=owner_transport(bot, pool), enabled=True)
    while True:
        result = await worker.tick()
        await asyncio.sleep(10.0 if result in {TickResult.UNAVAILABLE, TickResult.BUSY} else 2.0)
