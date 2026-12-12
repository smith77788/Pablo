#!/usr/bin/env python3
"""Нагрузочный тест СВОЕГО Telegram-бота через официальный Bot API.

Инструмент работает только с токеном бота (от @BotFather) — без пользовательских
аккаунтов. Он шлёт запросы с ровным, заданным темпом, меряет время ответа
(p50/p95/p99), ошибки, таймауты и ответы 429 (retry_after) и печатает отчёт.
При 429 вся отправка ставится на паузу на retry_after: цель — честно измерить
пропускную способность, а не заваливать запросами.

Режимы (--mode):
  api      Запросы к Bot API от имени бота. По умолчанию метод getMe (без побочных
           эффектов). С --chat-id и --method sendMessage — сообщения в ВАШ чат.
  webhook  Синтетические апдейты "/start" на вебхук ВАШЕГО бота. Проверяет сам
           обработчик бота (его сервер, БД, логику). URL вебхука сверяется с
           getWebhookInfo этого токена, так что нагрузить чужой сервер нельзя.

Токен берётся из --token или переменной окружения BOT_TOKEN. Ничего не хранится.

Примеры:
  BOT_TOKEN=123:ABC python loadtest.py --rps 5 --duration 30
  BOT_TOKEN=123:ABC python loadtest.py --method sendMessage --chat-id 11111 --rps 1 --duration 20
  BOT_TOKEN=123:ABC WEBHOOK_SECRET=s python loadtest.py --mode webhook --chat-id 11111 --rps 10 --duration 60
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

# Ориентиры из FAQ Telegram Bot API: ~30 сообщений/с всего, ~1/с в один чат,
# ~20/мин в группу. Выше — Telegram ответит 429.
SEND_PER_CHAT_SOFT_LIMIT = 1.0
GLOBAL_SOFT_LIMIT = 30.0


@dataclass
class Stats:
    latencies: list[float] = field(default_factory=list)  # только успешные, мс
    outcomes: Counter = field(default_factory=Counter)
    rate_limited: int = 0
    retry_after_total: float = 0.0
    sent: int = 0
    skipped_backoff: int = 0
    started: float = 0.0
    finished: float = 0.0


def percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return float("nan")
    k = (len(sorted_vals) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


class Backoff:
    """Общая пауза для всех запросов после ответа 429."""

    def __init__(self) -> None:
        self.until = 0.0

    def hit(self, retry_after: float) -> None:
        self.until = max(self.until, time.monotonic() + retry_after)

    async def wait(self) -> bool:
        delay = self.until - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
            return True
        return False


def build_update(update_id: int, chat_id: int, text: str) -> dict:
    now = int(time.time())
    user = {"id": chat_id, "is_bot": False, "first_name": "LoadTest", "language_code": "ru"}
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "from": user,
            "chat": {"id": chat_id, "type": "private", "first_name": "LoadTest"},
            "date": now,
            "text": text,
            "entities": [{"offset": 0, "length": len(text.split()[0]), "type": "bot_command"}]
            if text.startswith("/") else [],
        },
    }


async def api_call(session: aiohttp.ClientSession, token: str, method: str, payload: dict | None = None) -> dict:
    async with session.post(f"{API_BASE}/bot{token}/{method}", json=payload or {}) as r:
        return await r.json(content_type=None)


async def preflight(session: aiohttp.ClientSession, args) -> str | None:
    """Проверяет токен и (для webhook) что URL принадлежит этому боту. Возвращает URL вебхука."""
    me = await api_call(session, args.token, "getMe")
    if not me.get("ok"):
        sys.exit(f"Токен не принят Telegram: {me.get('description')}")
    bot = me["result"]
    print(f"Бот: @{bot.get('username')} (id {bot.get('id')})")

    if args.mode != "webhook":
        return None
    info = await api_call(session, args.token, "getWebhookInfo")
    url = (info.get("result") or {}).get("url") or ""
    if not url:
        sys.exit("У бота не установлен вебхук (он работает через polling). "
                 "Режим webhook недоступен — используйте --mode api.")
    if args.webhook_url and args.webhook_url.rstrip("/") != url.rstrip("/"):
        sys.exit("--webhook-url не совпадает с вебхуком этого бота из getWebhookInfo. Отказ.")
    pending = (info.get("result") or {}).get("pending_update_count")
    print(f"Вебхук: {url} (в очереди Telegram: {pending})")
    return url


async def one_request(session, args, target_url: str, payload: dict, stats: Stats, backoff: Backoff,
                      sem: asyncio.Semaphore) -> None:
    async with sem:
        await backoff.wait()  # запрос, стоявший в очереди во время 429-паузы, тоже ждёт
        headers = {}
        if args.mode == "webhook" and args.webhook_secret:
            headers["X-Telegram-Bot-Api-Secret-Token"] = args.webhook_secret
        t0 = time.perf_counter()
        try:
            async with session.post(target_url, json=payload, headers=headers) as r:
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
                data = json.loads(body)
                retry_after = float((data.get("parameters") or {}).get("retry_after", retry_after))
            except (ValueError, AttributeError):
                ra = r.headers.get("Retry-After")
                if ra and ra.isdigit():
                    retry_after = float(ra)
            stats.rate_limited += 1
            stats.retry_after_total += retry_after
            stats.outcomes["429"] += 1
            backoff.hit(retry_after)
            return

        ok = 200 <= status < 300
        if ok and args.mode == "api":
            try:
                ok = bool(json.loads(body).get("ok"))
            except ValueError:
                ok = False
        if ok:
            stats.latencies.append(ms)
            stats.outcomes["ok"] += 1
        else:
            stats.outcomes[f"http_{status}"] += 1


async def run(args) -> Stats:
    timeout = aiohttp.ClientTimeout(total=args.timeout)
    connector = aiohttp.TCPConnector(limit=args.concurrency)
    stats, backoff = Stats(), Backoff()
    sem = asyncio.Semaphore(args.concurrency)

    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        webhook_url = await preflight(session, args)
        if args.mode == "webhook":
            target = webhook_url
        else:
            target = f"{API_BASE}/bot{args.token}/{args.method}"

        total = int(args.rps * args.duration)
        interval = 1.0 / args.rps
        base_update_id = random.randint(10**8, 9 * 10**8)
        print(f"Старт: {total} запросов, {args.rps:g} в секунду, {args.duration:g} с, "
              f"параллельно до {args.concurrency}, таймаут {args.timeout:g} с\n")

        tasks: list[asyncio.Task] = []
        stats.started = time.monotonic()
        next_at = stats.started
        last_report = stats.started
        for i in range(total):
            # Пока действует 429-пауза, новых запросов не запускаем вовсе.
            if backoff.until > time.monotonic():
                stats.skipped_backoff += 1
                await backoff.wait()
                next_at = time.monotonic()
            delay = next_at - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            next_at += interval

            if args.mode == "webhook":
                payload = build_update(base_update_id + i, args.chat_id, args.text)
            elif args.method == "sendMessage":
                payload = {"chat_id": args.chat_id, "text": f"{args.text} #{i + 1}",
                           "disable_notification": True}
            else:
                payload = {}
            tasks.append(asyncio.create_task(one_request(session, args, target, payload, stats, backoff, sem)))
            stats.sent += 1

            now = time.monotonic()
            if now - last_report >= 5:
                last_report = now
                done = sum(stats.outcomes.values())
                print(f"  {now - stats.started:5.0f} с: отправлено {stats.sent}, завершено {done}, "
                      f"ok {stats.outcomes['ok']}, 429 {stats.rate_limited}, "
                      f"таймауты {stats.outcomes['timeout']}")
        await asyncio.gather(*tasks)
        stats.finished = time.monotonic()
    return stats


def report(args, stats: Stats) -> dict:
    lat = sorted(stats.latencies)
    elapsed = max(stats.finished - stats.started, 1e-9)
    done = sum(stats.outcomes.values())
    errors = done - stats.outcomes["ok"]
    summary = {
        "mode": args.mode,
        "method": args.method if args.mode == "api" else "webhook:/start",
        "target_rps": args.rps,
        "duration_s": round(elapsed, 2),
        "requests_sent": stats.sent,
        "requests_completed": done,
        "achieved_rps": round(done / elapsed, 2),
        "ok": stats.outcomes["ok"],
        "error_rate_pct": round(100 * errors / done, 2) if done else 0.0,
        "timeouts": stats.outcomes["timeout"],
        "rate_limited_429": stats.rate_limited,
        "retry_after_total_s": round(stats.retry_after_total, 1),
        "backoff_pauses": stats.skipped_backoff,
        "latency_ms": {
            "min": round(lat[0], 1) if lat else None,
            "p50": round(percentile(lat, 50), 1) if lat else None,
            "p95": round(percentile(lat, 95), 1) if lat else None,
            "p99": round(percentile(lat, 99), 1) if lat else None,
            "max": round(lat[-1], 1) if lat else None,
            "mean": round(sum(lat) / len(lat), 1) if lat else None,
        },
        "outcomes": dict(stats.outcomes),
    }
    L = summary["latency_ms"]
    print("\n===== Отчёт =====")
    print(f"Режим:              {summary['mode']} ({summary['method']})")
    print(f"Длительность:       {summary['duration_s']} с")
    print(f"Запросов:           отправлено {stats.sent}, завершено {done}")
    print(f"Темп:               цель {args.rps:g}/с, фактически {summary['achieved_rps']}/с")
    print(f"Успешно:            {summary['ok']}")
    print(f"Доля ошибок:        {summary['error_rate_pct']}%")
    print(f"Таймауты:           {summary['timeouts']}")
    print(f"429 (лимит):        {stats.rate_limited}, суммарно retry_after {summary['retry_after_total_s']} с")
    print(f"Время ответа, мс:   p50 {L['p50']}  p95 {L['p95']}  p99 {L['p99']}  "
          f"(min {L['min']}, max {L['max']}, среднее {L['mean']})")
    print(f"Исходы:             {dict(stats.outcomes)}")
    return summary


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Нагрузочный тест своего Telegram-бота через Bot API")
    p.add_argument("--token", default=os.environ.get("BOT_TOKEN"), help="токен бота (или env BOT_TOKEN)")
    p.add_argument("--mode", choices=["api", "webhook"], default="api")
    p.add_argument("--method", choices=["getMe", "getWebhookInfo", "sendMessage"], default="getMe",
                   help="метод Bot API в режиме api (по умолчанию getMe)")
    p.add_argument("--chat-id", type=int, default=int(os.environ["CHAT_ID"]) if os.environ.get("CHAT_ID") else None,
                   help="ВАШ chat_id: куда слать sendMessage / от чьего имени синтетический /start")
    p.add_argument("--text", default="/start", help="текст сообщения или команды")
    p.add_argument("--webhook-url", default=os.environ.get("WEBHOOK_URL"),
                   help="(необязательно) URL вебхука; обязан совпасть с getWebhookInfo")
    p.add_argument("--webhook-secret", default=os.environ.get("WEBHOOK_SECRET"),
                   help="secret_token вебхука, если задан в setWebhook (или env WEBHOOK_SECRET)")
    rate = p.add_mutually_exclusive_group()
    rate.add_argument("--rps", type=float, help="запросов в секунду")
    rate.add_argument("--rpm", type=float, help="запросов в минуту")
    p.add_argument("--duration", type=float, default=30, help="длительность, с (по умолчанию 30)")
    p.add_argument("--concurrency", type=int, default=50, help="макс. одновременных запросов")
    p.add_argument("--timeout", type=float, default=10, help="таймаут запроса, с")
    p.add_argument("--max-rps", type=float, default=100, help="предохранитель: верхняя граница темпа")
    p.add_argument("--json", metavar="FILE", help="сохранить отчёт в JSON")
    args = p.parse_args(argv)

    if not args.token:
        p.error("нужен токен: --token или переменная окружения BOT_TOKEN")
    args.rps = args.rps if args.rps else (args.rpm / 60 if args.rpm else 1.0)
    if args.rps <= 0 or args.duration <= 0:
        p.error("--rps/--rpm и --duration должны быть больше нуля")
    if args.rps > args.max_rps:
        p.error(f"темп {args.rps:g}/с выше предохранителя --max-rps {args.max_rps:g}")
    needs_chat = args.mode == "webhook" or args.method == "sendMessage"
    if needs_chat and args.chat_id is None:
        p.error("для sendMessage и режима webhook нужен --chat-id (ваш собственный чат с ботом)")
    if args.mode == "api" and args.method == "sendMessage":
        if args.rps > SEND_PER_CHAT_SOFT_LIMIT:
            print(f"Внимание: Telegram допускает около {SEND_PER_CHAT_SOFT_LIMIT:g} сообщения в секунду "
                  "в один чат; выше будут 429, и тест это покажет.", file=sys.stderr)
    elif args.mode == "api" and args.rps > GLOBAL_SOFT_LIMIT:
        print(f"Внимание: выше ~{GLOBAL_SOFT_LIMIT:g} запросов/с Telegram может отвечать 429.", file=sys.stderr)
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        stats = asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nОстановлено.")
        return 130
    summary = report(args, stats)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        print(f"JSON: {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
