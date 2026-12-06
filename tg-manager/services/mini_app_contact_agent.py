"""Read-only contact search over AG-UI 1.0; no provider calls or publications.

See third_party/contact-agent-NOTICE.md for the pinned protocol and licenses.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections import Counter

from aiohttp import web

MAX_QUERY = 2000
RUN_TIMEOUT = 25.0
MAX_STREAMS_PER_OWNER = 2
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,96}$")


def parse_run(body: object) -> tuple[str, str, str]:
    """Accept a deliberately limited RunAgentInput, never executable client state."""
    if not isinstance(body, dict):
        raise TypeError("Нужен объект запроса")
    thread, run = body.get("threadId"), body.get("runId")
    if not all(isinstance(v, str) and _IDENTIFIER.fullmatch(v) for v in (thread, run)):
        raise ValueError("Неверный номер запроса")
    messages = body.get("messages")
    if not isinstance(messages, list) or len(messages) != 1:
        raise ValueError("Отправьте один поисковый запрос")
    message = messages[0]
    if not isinstance(message, dict) or message.get("role") != "user":
        raise ValueError("Нужен поисковый запрос пользователя")
    if not isinstance(message.get("id"), str) or not _IDENTIFIER.fullmatch(message["id"]):
        raise ValueError("Неверный номер сообщения")
    query = message.get("content")
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= MAX_QUERY:
        raise ValueError("Введите запрос длиной до 2000 символов")
    # Required RunAgentInput containers, intentionally no tools, resume or injected state.
    if (body.get("tools") != [] or body.get("context") != [] or body.get("state") != {}
            or body.get("forwardedProps") != {} or body.get("resume")):
        raise ValueError("Этот поиск принимает только текстовый запрос")
    return thread, run, query.strip()


def make_run_handler(pool, get_uid, *, search=None, timeout=RUN_TIMEOUT,
                     poll_interval=0.1):
    """Counts belong to this app. A dropped transport cancels and awaits its SQL task."""
    active: Counter = Counter()

    async def run_contacts(request: web.Request) -> web.StreamResponse:
        uid = get_uid(request)
        if not uid:
            return web.json_response({"error": "Нужен вход в приложение"}, status=401)
        try:
            if request.content_length is not None and request.content_length > 16384:
                raise ValueError("Слишком большой запрос")
            payload = bytearray()
            async for chunk in request.content.iter_chunked(4096):
                payload.extend(chunk)
                if len(payload) > 16384:
                    raise ValueError("Слишком большой запрос")
            thread, run, query = parse_run(json.loads(payload))
        except (ValueError, TypeError, RecursionError, web.HTTPRequestEntityTooLarge):
            return web.json_response({"error": "Неверный поисковый запрос"}, status=400)
        if active[uid] >= MAX_STREAMS_PER_OWNER:
            return web.json_response({"error": "Дождитесь завершения текущего поиска"}, status=429)
        active[uid] += 1  # no await between check and reservation
        task = None
        response = web.StreamResponse(headers={
            "Content-Type": "text/event-stream", "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
        })

        async def emit(kind, **values):
            if kind in {"STATE_SNAPSHOT", "TEXT_MESSAGE_CONTENT"} and get_uid(request) != uid:
                raise PermissionError
            payload = json.dumps({"type": kind, **values}, ensure_ascii=False, default=str)
            await response.write(f"data: {payload}\n\n".encode())

        async def execute():
            if search is not None:
                return await search(pool, uid, query)
            from services.contacts_hub.ai_assistant import process_ai_query
            return await process_ai_query(pool, uid, query)

        try:
            await response.prepare(request)
            await emit("RUN_STARTED", threadId=thread, runId=run, protocolVersion="1.0")
            await emit("STEP_STARTED", stepName="Поиск контактов")
            task = asyncio.create_task(execute())
            deadline = asyncio.get_running_loop().time() + min(timeout, RUN_TIMEOUT)
            while not task.done():
                transport = request.transport
                if transport is None or transport.is_closing():
                    return response
                if get_uid(request) != uid:
                    await emit("RUN_ERROR", message="Сессия истекла. Войдите снова.", code="AUTH_EXPIRED")
                    return response
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    await emit("RUN_ERROR", message="Поиск занял слишком много времени. Повторите запрос.", code="TIMEOUT")
                    return response
                await asyncio.wait({task}, timeout=min(poll_interval, remaining))
            if get_uid(request) != uid:
                await emit("RUN_ERROR", message="Сессия истекла. Войдите снова.", code="AUTH_EXPIRED")
                return response
            result = task.result()
            if not isinstance(result, dict) or result.get("type") == "error":
                await emit("RUN_ERROR", message="Поиск не выполнен. Повторите запрос.", code="SEARCH_FAILED")
                return response
            await emit("STEP_FINISHED", stepName="Поиск контактов")
            await emit("STATE_SNAPSHOT", snapshot={"contacts": result.get("contacts") or [],
                                                  "resultType": result.get("type") or "help"})
            message_id = run + "-answer"
            await emit("TEXT_MESSAGE_START", messageId=message_id, role="assistant")
            # This backend returns one complete answer, not a token stream.
            await emit("TEXT_MESSAGE_CONTENT", messageId=message_id,
                       delta=result.get("answer") or "Нет результатов")
            await emit("TEXT_MESSAGE_END", messageId=message_id)
            await emit("RUN_FINISHED", threadId=thread, runId=run)
            return response
        except ConnectionError:
            # The peer has gone; there is no channel to acknowledge cancellation.
            return response
        except asyncio.CancelledError:
            raise
        except PermissionError:
            with contextlib.suppress(ConnectionError, RuntimeError):
                await emit("RUN_ERROR", message="Сессия истекла. Войдите снова.", code="AUTH_EXPIRED")
            return response
        except Exception:  # noqa: BLE001 — sanitize all backend failures at the HTTP boundary
            with contextlib.suppress(ConnectionError, RuntimeError):
                await emit("RUN_ERROR", message="Поиск не выполнен. Повторите запрос.", code="SEARCH_FAILED")
            return response
        finally:
            if task is not None:
                if not task.done():
                    task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            active[uid] -= 1
            if not active[uid]:
                del active[uid]

    return run_contacts


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _get_uid
    # Именем, а не вызовом в аргументе: сторож осиротевших ручек
    # (tests/test_uch_bulk_routes_registered.py) сверяет имена хендлеров с
    # регистрациями и фабрику в аргументе не видит.
    run_contacts = make_run_handler(pool, _get_uid)
    app.router.add_post("/api/miniapp/uch/ai/run", run_contacts)
