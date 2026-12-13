"""Мини-апп: нагрузочный тест своего бота через Bot API.

Маршрут /api/miniapp/bot/{bot_id}/loadtest запускает тест прямо из
интерфейса: берёт токен бота из базы, определяет вебхук и поднимает
нагрузку ступенями. Результат отдаётся в потоковом (SSE) или
одноразовом JSON-режиме.

Токен никогда не уходит клиенту — подробности в mini_app_bots.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from collections import Counter
from dataclasses import dataclass, field

import aiohttp
from aiohttp import web

API_BASE = "https://api.telegram.org"
RAMP_STEPS = [1, 2, 5, 10, 20, 50]
FAKE_CHAT_ID = 1_000_000_001
MAX_ERROR_PCT = 5.0
MAX_P95_MS = 2000.0
MIN_ACHIEVED_SHARE = 0.8

import logging
log = logging.getLogger("mini_app.loadtest")


@dataclass
class _Stats:
    rps: float = 0.0
    latencies: list[float] = field(default_factory=list)
    outcomes: Counter = field(default_factory=Counter)
    rate_limited: int = 0
    retry_after_total: float = 0.0
    sent: int = 0
    elapsed: float = 0.0

    @property
    def done(self) -> int:
        return sum(self.outcomes.values())

    @property
    def error_pct(self) -> float:
        return 100 * (self.done - self.outcomes["ok"]) / self.done if self.done else 0.0

    def pct(self, p: float) -> float | None:
        v = sorted(self.latencies)
        if not v:
            return None
        k = (len(v) - 1) * p / 100
        lo, hi = int(k), min(int(k) + 1, len(v) - 1)
        return v[lo] + (v[hi] - v[lo]) * (k - lo)

    @property
    def achieved_rps(self) -> float:
        return self.done / self.elapsed if self.elapsed else 0.0

    def problems(self) -> list[str]:
        out: list[str] = []
        if self.rate_limited:
            out.append(f"429 × {self.rate_limited}")
        if self.error_pct > MAX_ERROR_PCT:
            out.append(f"ошибок {self.error_pct:.1f}%")
        p95 = self.pct(95)
        if p95 is not None and p95 > MAX_P95_MS:
            out.append(f"p95 {p95:.0f} мс")
        if self.achieved_rps < self.rps * MIN_ACHIEVED_SHARE:
            out.append(f"мало: {self.achieved_rps:.1f}/с из {self.rps:g}")
        return out

    def to_dict(self) -> dict:
        f = lambda x: round(x, 1) if x is not None else None  # noqa: E731
        return {
            "target_rps": self.rps, "achieved_rps": round(self.achieved_rps, 2),
            "sent": self.sent, "completed": self.done, "ok": self.outcomes["ok"],
            "error_pct": round(self.error_pct, 2),
            "rate_limited_429": self.rate_limited,
            "p50_ms": f(self.pct(50)), "p95_ms": f(self.pct(95)), "p99_ms": f(self.pct(99)),
            "problems": self.problems(),
        }


def _build_update(update_id: int, chat_id: int) -> dict:
    u = {"id": chat_id, "is_bot": False, "first_name": "LoadTest", "language_code": "ru"}
    return {"update_id": update_id, "message": {
        "message_id": update_id, "from": u, "date": int(time.time()), "text": "/start",
        "chat": {"id": chat_id, "type": "private", "first_name": "LoadTest"},
        "entities": [{"offset": 0, "length": 6, "type": "bot_command"}]}}


async def _api_call(session: aiohttp.ClientSession, token: str, method: str) -> dict:
    async with session.post(f"{API_BASE}/bot{token}/{method}") as r:
        return await r.json(content_type=None)


async def _one_request(session, url, payload, headers, stats, pause) -> None:
    delay = pause[0] - time.monotonic()
    if delay > 0:
        await asyncio.sleep(delay)
    t0 = time.perf_counter()
    try:
        async with session.post(url, json=payload, headers=headers) as r:
            body = await r.read()
            ms = (time.perf_counter() - t0) * 1000
            status = r.status
    except (asyncio.TimeoutError, aiohttp.ClientError):
        stats.outcomes["error"] += 1
        return
    if status == 429:
        ra = 1.0
        try:
            ra = float((json.loads(body).get("parameters") or {}).get("retry_after", 1))
        except Exception:
            pass
        stats.rate_limited += 1
        stats.retry_after_total += ra
        stats.outcomes["429"] += 1
        pause[0] = max(pause[0], time.monotonic() + ra)
        return
    ok = 200 <= status < 300
    if ok:
        stats.latencies.append(ms)
        stats.outcomes["ok"] += 1
    else:
        stats.outcomes[f"http_{status}"] += 1


async def _run_stage(session, url, headers, kind, chat_id, rps, duration) -> _Stats:
    stats = _Stats(rps=rps)
    pause = [0.0]
    interval = 1.0 / rps
    total = max(1, int(rps * duration))
    base_id = random.randint(10**8, 9 * 10**8)
    tasks: list[asyncio.Task] = []
    start = next_at = time.monotonic()
    for i in range(total):
        if pause[0] > time.monotonic():
            await asyncio.sleep(pause[0] - time.monotonic())
            next_at = time.monotonic()
        delay = next_at - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        next_at += interval
        payload = _build_update(base_id + i, chat_id) if kind == "webhook" else {}
        tasks.append(asyncio.create_task(_one_request(session, url, payload, headers, stats, pause)))
        stats.sent += 1
    await asyncio.gather(*tasks)
    stats.elapsed = time.monotonic() - start
    return stats


async def run_loadtest(token: str, *, max_rps: float = 50,
                       step_duration: float = 15, chat_id: int | None = None,
                       webhook_secret: str | None = None,
                       on_event=None):
    """Запускает нагрузочный тест и yield'ит словари-события.

    on_event — необязательный callback(event_dict), вызывается перед yield.
    """
    timeout = aiohttp.ClientTimeout(total=10)
    async with aiohttp.ClientSession(timeout=timeout, connector=aiohttp.TCPConnector(limit=200)) as session:
        me = await _api_call(session, token, "getMe")
        if not me.get("ok"):
            yield {"event": "error", "message": f"Telegram не принял токен: {me.get('description')}"}
            return
        bot_name = "@" + (me["result"].get("username") or str(me["result"]["id"]))

        info = (await _api_call(session, token, "getWebhookInfo")).get("result") or {}
        webhook_url = info.get("url") or ""
        cid = chat_id or FAKE_CHAT_ID

        if webhook_url:
            kind = "webhook"
            url = webhook_url
            headers = {}
            if webhook_secret:
                headers["X-Telegram-Bot-Api-Secret-Token"] = webhook_secret
            yield {"event": "info", "bot": bot_name, "mode": "webhook",
                   "webhook_url": webhook_url}
        else:
            kind = "api"
            url = f"{API_BASE}/bot{token}/getMe"
            headers = {}
            yield {"event": "info", "bot": bot_name, "mode": "api (getMe)",
                   "webhook_url": None}

        steps = [r for r in RAMP_STEPS if r <= max_rps]
        good_rps = None
        good_p95 = None
        failed_rps = None
        failed_reasons: list[str] = []

        for rps in steps:
            yield {"event": "step_start", "rps": rps}
            s = await _run_stage(session, url, headers, kind, cid, rps, step_duration)
            result = s.to_dict()
            problems = s.problems()
            result["passed"] = not problems
            yield {"event": "step_done", **result}

            if problems:
                failed_rps = rps
                failed_reasons = problems
                break
            good_rps = rps
            good_p95 = s.pct(95)
            await asyncio.sleep(2)

        # Итог
        if good_rps is None and failed_rps is not None:
            verdict = f"Бот не справился даже с {failed_rps:g}/с: " + "; ".join(failed_reasons)
            yield {"event": "done", "max_rps": 0, "verdict": verdict}
        elif good_rps and failed_rps:
            verdict = (f"Бот уверенно держит ~{good_rps:g}/с "
                       f"(≈{good_rps * 60:g}/мин), p95 {good_p95:.0f} мс. "
                       f"На {failed_rps:g}/с: " + "; ".join(failed_reasons))
            yield {"event": "done", "max_rps": good_rps, "verdict": verdict}
        elif good_rps:
            verdict = (f"Бот выдержал все ступени до {good_rps:g}/с "
                       f"(p95 {good_p95:.0f} мс). Предел выше.")
            yield {"event": "done", "max_rps": good_rps, "verdict": verdict}
        else:
            yield {"event": "done", "max_rps": 0, "verdict": "Тест не выполнен"}


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _safe_fetchrow
    from services.security import validate_integer
    from services.token_vault import decrypt_token

    async def bot_loadtest(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор бота", 400)
        # Нагрузочный тест поднимает трафик токеном бота — это МУТАЦИЯ.
        # Видимость (_user_can_use_bot: своё + экосистема + пространство)
        # сюда не годится: viewer рабочего пространства бота видит, но
        # гонять нагрузку его токеном не должен. Как create_deeplink и
        # прочие мутации — строго по added_by.
        row = await _safe_fetchrow(pool,
            "SELECT token FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL",
            bot_id, uid)
        if not row:
            return _err("Бот не найден", 404)
        if not row["token"]:
            return _err("У бота нет сохранённого токена", 400)
        token = decrypt_token(row["token"])

        body = {}
        if request.content_type == "application/json":
            try:
                body = await request.json()
            except Exception:
                pass

        def _num(key, default):
            raw = body.get(key, default)
            try:
                return float(raw)
            except (TypeError, ValueError):
                raise web.HTTPBadRequest(text=f"Поле {key} должно быть числом")

        max_rps = min(_num("max_rps", 50), 50)
        step_dur = min(_num("step_duration", 15), 30)
        chat_id = body.get("chat_id")
        if chat_id is not None:
            chat_id = int(chat_id)
        secret = body.get("webhook_secret")

        # SSE-поток: клиент читает построчно
        resp = web.StreamResponse(
            status=200,
            reason="OK",
            headers={"Content-Type": "text/event-stream",
                     "Cache-Control": "no-cache",
                     "X-Accel-Buffering": "no"})
        await resp.prepare(request)

        try:
            async for event in run_loadtest(token, max_rps=max_rps,
                                            step_duration=step_dur,
                                            chat_id=chat_id,
                                            webhook_secret=secret):
                data = json.dumps(event, ensure_ascii=False)
                await resp.write(f"data: {data}\n\n".encode())
        except Exception as e:
            log.exception("loadtest error for bot %s", bot_id)
            err = json.dumps({"event": "error", "message": str(e)}, ensure_ascii=False)
            await resp.write(f"data: {err}\n\n".encode())
        await resp.write_eof()
        return resp

    app.router.add_post("/api/miniapp/bot/{bot_id}/loadtest", bot_loadtest)
