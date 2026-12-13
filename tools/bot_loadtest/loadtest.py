#!/usr/bin/env python3
"""Нагрузочный тест СВОЕГО Telegram-бота. Нужен только токен.

Простейший запуск:
    BOT_TOKEN=123:ABC python loadtest.py

Скрипт сам:
  1. проверит токен (getMe) и узнает, есть ли у бота вебхук;
  2. если вебхук есть — шлёт на него тестовые "/start" (нагружается обработчик),
     если нет — нагружает Bot API запросом getMe;
  3. поднимает нагрузку ступенями (1 → 2 → 5 → 10 → 20 → 50 в секунду),
     пока бот не начнёт тормозить или ошибаться;
  4. печатает: "Бот уверенно держит ~N запросов в секунду".

На ответ 429 вся отправка ставится на паузу. Нагрузка идёт только на адрес,
который Telegram выдал для этого токена, — чужой сервер нагрузить нельзя.

Дополнительные ключи (всё необязательно):
  --chat-id ID          ответы бота будут приходить вам
  WEBHOOK_SECRET=...    если задан secret_token вебхука
  --rps 10 --duration 30   один прогон вместо автоподбора
  --max-rps 50          потолок (по умолчанию 50)
  --json report.json    сохранить отчёт
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
import time
from collections import Counter
from dataclasses import dataclass, field

import aiohttp

API_BASE = os.environ.get("BOT_API_BASE", "https://api.telegram.org")
RAMP_STEPS = [1, 2, 5, 10, 20, 50, 100, 200]
FAKE_CHAT_ID = 1_000_000_001  # синтетический пользователь, если --chat-id не задан

# Когда ступень считается «не выдержанной».
MAX_ERROR_PCT = 5.0
MAX_P95_MS = 2000.0
MIN_ACHIEVED_SHARE = 0.8


@dataclass
class Stats:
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
            out.append(f"Telegram ограничил частоту (429 × {self.rate_limited})")
        if self.error_pct > MAX_ERROR_PCT:
            out.append(f"ошибок {self.error_pct:.1f}%")
        p95 = self.pct(95)
        if p95 is not None and p95 > MAX_P95_MS:
            out.append(f"p95 {p95:.0f} мс")
        if self.achieved_rps < self.rps * MIN_ACHIEVED_SHARE:
            out.append(f"успевает только {self.achieved_rps:.1f}/с из {self.rps:g}")
        return out

    def summary(self) -> dict:
        f = lambda x: round(x, 1) if x is not None else None  # noqa: E731
        return {
            "target_rps": self.rps, "achieved_rps": round(self.achieved_rps, 2),
            "sent": self.sent, "completed": self.done, "ok": self.outcomes["ok"],
            "error_pct": round(self.error_pct, 2), "timeouts": self.outcomes["timeout"],
            "rate_limited_429": self.rate_limited,
            "retry_after_total_s": round(self.retry_after_total, 1),
            "p50_ms": f(self.pct(50)), "p95_ms": f(self.pct(95)), "p99_ms": f(self.pct(99)),
            "outcomes": dict(self.outcomes),
        }


class Target:
    """Куда и что слать: вебхук бота или Bot API."""

    def __init__(self, url: str, kind: str, chat_id: int, secret: str | None):
        self.url = url
        self.kind = kind
        self.chat_id = chat_id
        self.secret = secret
        self.headers: dict[str, str] = {}
        if kind == "webhook" and secret:
            self.headers["X-Telegram-Bot-Api-Secret-Token"] = secret
        self._update_id = random.randint(10**8, 9 * 10**8)

    def payload(self) -> dict:
        if self.kind != "webhook":
            return {}
        self._update_id += 1
        u = {"id": self.chat_id, "is_bot": False, "first_name": "LoadTest",
             "language_code": "ru"}
        return {
            "update_id": self._update_id,
            "message": {
                "message_id": self._update_id, "from": u, "date": int(time.time()),
                "text": "/start",
                "chat": {"id": self.chat_id, "type": "private", "first_name": "LoadTest"},
                "entities": [{"offset": 0, "length": 6, "type": "bot_command"}],
            },
        }


async def api_call(session: aiohttp.ClientSession, token: str, method: str) -> dict:
    async with session.post(f"{API_BASE}/bot{token}/{method}") as r:
        return await r.json(content_type=None)


async def discover(session: aiohttp.ClientSession, args) -> Target:
    """Проверяет токен и автоматически выбирает режим (webhook или api)."""
    me = await api_call(session, args.token, "getMe")
    if not me.get("ok"):
        sys.exit(f"Telegram не принял токен: {me.get('description')}")
    print(f"Бот: @{me['result'].get('username')}")

    info = (await api_call(session, args.token, "getWebhookInfo")).get("result") or {}
    url = info.get("url") or ""
    chat_id = args.chat_id or FAKE_CHAT_ID

    if url:
        pending = info.get("pending_update_count")
        print(f"Вебхук: {url} (в очереди Telegram: {pending})")
        label = "от вашего имени" if args.chat_id else "от тестового пользователя"
        print(f"Режим: шлю /start на вебхук {label}.")
        return Target(url, "webhook", chat_id, args.webhook_secret)

    print("Вебхука нет (бот на polling). Режим: запросы getMe к Bot API.")
    return Target(f"{API_BASE}/bot{args.token}/getMe", "api", 0, None)


async def one_request(session: aiohttp.ClientSession, target: Target,
                      stats: Stats, pause: list[float]) -> None:
    delay = pause[0] - time.monotonic()
    if delay > 0:
        await asyncio.sleep(delay)
    t0 = time.perf_counter()
    try:
        async with session.post(target.url, json=target.payload(),
                                headers=target.headers) as r:
            body = await r.read()
            ms = (time.perf_counter() - t0) * 1000
            status = r.status
    except asyncio.TimeoutError:
        stats.outcomes["timeout"] += 1
        return
    except aiohttp.ClientError as e:
        stats.outcomes[f"conn_error:{type(e).__name__}"] += 1
        return

    if status == 429:
        retry_after = 1.0
        try:
            retry_after = float(
                (json.loads(body).get("parameters") or {}).get("retry_after", 1))
        except (ValueError, AttributeError):
            pass
        stats.rate_limited += 1
        stats.retry_after_total += retry_after
        stats.outcomes["429"] += 1
        pause[0] = max(pause[0], time.monotonic() + retry_after)
        return

    ok = 200 <= status < 300
    if ok and target.kind == "api":
        try:
            ok = bool(json.loads(body).get("ok"))
        except ValueError:
            ok = False
    if ok:
        stats.latencies.append(ms)
        stats.outcomes["ok"] += 1
    else:
        stats.outcomes[f"http_{status}"] += 1


async def run_stage(session: aiohttp.ClientSession, target: Target,
                    rps: float, duration: float) -> Stats:
    """Ровно rps запросов в секунду в течение duration секунд."""
    stats = Stats(rps=rps)
    pause = [0.0]
    interval = 1.0 / rps
    total = max(1, int(rps * duration))
    tasks: list[asyncio.Task] = []
    start = next_at = time.monotonic()

    for _ in range(total):
        if pause[0] > time.monotonic():
            await asyncio.sleep(pause[0] - time.monotonic())
            next_at = time.monotonic()
        delay = next_at - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        next_at += interval
        tasks.append(asyncio.create_task(
            one_request(session, target, stats, pause)))
        stats.sent += 1

    await asyncio.gather(*tasks)
    stats.elapsed = time.monotonic() - start
    return stats


def line(s: Stats) -> str:
    p50, p95 = s.pct(50), s.pct(95)
    lat = (f"p50 {p50:.0f} мс, p95 {p95:.0f} мс"
           if p50 is not None else "нет успешных ответов")
    return (f"  {s.rps:>5g}/с  ok {s.outcomes['ok']}/{s.done}  "
            f"{lat}  ошибок {s.error_pct:.0f}%  429: {s.rate_limited}")


def hint_on_errors(s: Stats, target: Target) -> None:
    if target.kind == "webhook" and (
            s.outcomes.get("http_401") or s.outcomes.get("http_403")):
        print("  → Бот отклоняет запросы (401/403). "
              "Вероятно, у вебхука задан secret_token — "
              "запустите с WEBHOOK_SECRET=...")


async def amain(args) -> dict:
    timeout = aiohttp.ClientTimeout(total=args.timeout)
    conn = aiohttp.TCPConnector(limit=200)
    async with aiohttp.ClientSession(timeout=timeout, connector=conn) as session:
        target = await discover(session, args)

        # Один прогон с фиксированным темпом
        if args.rps:
            print(f"\nПрогон: {args.rps:g}/с, {args.duration:g} с...")
            s = await run_stage(session, target, args.rps, args.duration)
            print(line(s))
            hint_on_errors(s, target)
            problems = s.problems()
            verdict = ("бот справился." if not problems
                       else "есть проблемы: " + "; ".join(problems))
            print(f"\nИтог: {verdict}")
            return {"target": target.kind, "runs": [s.summary()]}

        # Автоподбор ступенями
        steps = [r for r in RAMP_STEPS if r <= args.max_rps]
        print(f"\nИщу предел бота: ступени {', '.join(map(str, steps))} "
              f"запросов в секунду, по {args.step_duration:g} с.\n")

        runs: list[dict] = []
        good: Stats | None = None
        failed: tuple[float, list[str]] | None = None

        for rps in steps:
            s = await run_stage(session, target, rps, args.step_duration)
            runs.append(s.summary())
            problems = s.problems()
            suffix = ""
            if problems:
                suffix = "  ← " + "; ".join(problems)
            print(line(s) + suffix)
            if problems:
                hint_on_errors(s, target)
                failed = (rps, problems)
                break
            good = s
            await asyncio.sleep(2)

        print()
        print("=" * 40)
        if good is None and failed:
            print(f"Бот не справился даже с {failed[0]:g}/с: "
                  + "; ".join(failed[1]))
        elif good and failed:
            print(f"Бот уверенно держит ~{good.rps:g} запросов в секунду "
                  f"(≈{good.rps * 60:g} в минуту), p95 {good.pct(95):.0f} мс.")
            print(f"На {failed[0]:g}/с начались проблемы: "
                  + "; ".join(failed[1]) + ".")
        elif good:
            print(f"Бот выдержал все ступени до {good.rps:g}/с "
                  f"(p95 {good.pct(95):.0f} мс). "
                  "Предел выше — можно поднять --max-rps.")
        return {"target": target.kind, "runs": runs}


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Нагрузочный тест своего Telegram-бота (нужен только токен)")
    p.add_argument("--token", default=os.environ.get("BOT_TOKEN"),
                   help="токен бота (или env BOT_TOKEN)")
    p.add_argument("--chat-id", type=int,
                   default=(int(os.environ["CHAT_ID"])
                            if os.environ.get("CHAT_ID") else None),
                   help="необязательно: ваш chat_id")
    p.add_argument("--webhook-secret",
                   default=os.environ.get("WEBHOOK_SECRET"),
                   help="secret_token вебхука, если задан (или env WEBHOOK_SECRET)")
    p.add_argument("--rps", type=float,
                   help="фиксированный темп вместо автоподбора")
    p.add_argument("--rpm", type=float,
                   help="то же в запросах в минуту")
    p.add_argument("--duration", type=float, default=30,
                   help="длительность фиксированного прогона, с")
    p.add_argument("--step-duration", type=float, default=15,
                   help="длительность ступени автоподбора, с")
    p.add_argument("--max-rps", type=float, default=50,
                   help="потолок нагрузки (по умолчанию 50)")
    p.add_argument("--timeout", type=float, default=10,
                   help="таймаут запроса, с")
    p.add_argument("--json", metavar="FILE",
                   help="сохранить отчёт в JSON")
    args = p.parse_args(argv)

    if not args.token:
        p.error("нужен токен: BOT_TOKEN=... или --token")
    if args.rpm:
        args.rps = args.rpm / 60
    if args.rps is not None and args.rps <= 0:
        p.error("темп должен быть больше нуля")
    if args.rps is not None and args.rps > args.max_rps:
        p.error(f"темп {args.rps:g}/с выше потолка --max-rps {args.max_rps:g}")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        result = asyncio.run(amain(args))
    except KeyboardInterrupt:
        print("\nОстановлено.")
        return 130
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"Отчёт сохранён: {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
