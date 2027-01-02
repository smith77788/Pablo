"""
Webhook Server — HTTP endpoint для входящих webhook-уведомлений.

Запускается как asyncio-задача рядом с polling-ботом.
Порт: WEBHOOK_PORT (default 8080, Railway проксирует автоматически)

Поддерживает:
- Railway deploy webhook: POST /webhook/deploy — уведомления о деплоях.
  Закрыт секретом `DEPLOY_WEBHOOK_SECRET` (D31): Railway тело не подписывает,
  поэтому секрет ставится в адрес хука в настройках Railway
  (`/webhook/deploy?secret=…`) или в заголовок `X-Deploy-Secret`. Без
  переменной хук закрыт: раньше любой мог прислать админу «деплой» с
  подставленной веткой, коммитом и статусом.

Входа CryptoPay (/webhook/cryptopay) больше нет: счетов CryptoPay продукт не
выставляет (createInvoice нигде не вызывался), а проверка в нём ждала токен
в заголовке, хотя CryptoPay подписывает тело HMAC — настоящее уведомление он не
принял бы никогда. Мёртвая денежная дверь — только поверхность атаки. История
старых оплат CryptoPay/Stars по-прежнему читается services/payment_recovery.

Универсального денежного хука (/webhook/payment) тоже больше нет. Его не звал
ни один провайдер, а при заданном WEBHOOK_SECRET тело без поля `plan` выдавало
месяц подписки за любую сумму от 90 % цены, и срок из тела не сверялся со
списком сроков. Живой путь оплаты один — services/payment_checker.py,
проверка транзакции в блокчейне. Понадобится провайдер — хук пишется под его
формат подписи и его счета, а не «универсальный».
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os

import asyncpg
from aiohttp import web
from aiogram import Bot

from services.logger import log_exc_swallow
from services.security import (
    check_rate_limit,
    rate_limit_response,
    escape_html,
)

log = logging.getLogger(__name__)

# Railway sets PORT env var for web services; WEBHOOK_PORT is our fallback
_WEBHOOK_PORT = int(os.getenv("PORT", os.getenv("WEBHOOK_PORT", "8080")))

def deploy_secret_ok(request) -> bool | None:
    """Подлинность вызова деплой-хука.

    None — секрет не задан (хук закрыт), False — секрет не совпал, True — ок.
    Сравнение за постоянное время.
    """
    secret = os.getenv("DEPLOY_WEBHOOK_SECRET", "").strip()
    if not secret:
        return None
    got = (request.headers.get("X-Deploy-Secret")
           or request.query.get("secret") or "")
    return hmac.compare_digest(got.encode(), secret.encode())


# Сколько ждать ответа базы в проверке готовности. Больше — проверка сама
# зависает вместе с базой и мониторинг узнаёт о сбое по своему таймауту.
READY_DB_TIMEOUT_SEC = 2.0
# С какой задержки цикла событий экземпляр считается неготовым: ответ любому
# клиенту опаздывает на столько же.
READY_MAX_LOOP_LAG_SEC = 5.0


# Мониторы могут обратиться одновременно. Короткое переиспользование результата
# не превращает их запросы в конкурирующие за пул подключения. Готовность
# перепроверяется при первом запросе после истечения этого интервала.
READY_HTTP_REUSE_SEC = 0.5


class ReadinessProbe:
    """Одна HTTP-проверка за раз на экземпляр приложения."""

    def __init__(self, pool, role: str = "all"):
        self._pool = pool
        self._role = role
        self._pending: asyncio.Task | None = None
        self._last: dict | None = None
        self._expires = 0.0

    async def _measure(self) -> dict:
        result = await readiness(self._pool, role=self._role)
        self._last = result
        # Отсчёт с момента результата, а не с начала медленного SELECT.
        self._expires = asyncio.get_running_loop().time() + READY_HTTP_REUSE_SEC
        return result

    async def get(self) -> dict:
        loop = asyncio.get_running_loop()
        if self._last is not None and loop.time() < self._expires:
            return self._last
        if self._pending is None or self._pending.done():
            self._pending = loop.create_task(self._measure())
        # Таймаут отдельного монитора не отменяет проверку для других клиентов.
        return await asyncio.shield(self._pending)

    async def close(self, _app) -> None:
        if self._pending is not None:
            self._pending.cancel()
            await asyncio.gather(self._pending, return_exceptions=True)
            self._pending = None


async def readiness_response(pool, *, probe: ReadinessProbe | None = None) -> web.Response:
    """Ответ проверки готовности: база + цикл событий."""
    body = await (probe.get() if probe is not None else readiness(pool))
    return web.json_response(body, status=200 if body["ok"] else 503,
                             headers={"Cache-Control": "no-store"})


async def readiness(pool, role: str = "all") -> dict:
    """Признаки готовности экземпляра: база отвечает и цикл событий не стоит.

    Одна проверка на двоих: её отдаёт `/health/ready` внешнему монитору и по ней
    же решает пульс `uptime_heartbeat`, слать ли «жив» или «сбой».

    В роли `worker` к ним добавляется цикл исполнителя этого процесса
    (`poller_pulse`): исполнитель, который не разбирает очередь, не готов,
    даже если база и цикл событий в порядке.
    """
    import time

    from services import loop_lag

    t0 = time.monotonic()
    db_ok = False
    try:
        await asyncio.wait_for(pool.fetchval("SELECT 1"), READY_DB_TIMEOUT_SEC)
        db_ok = True
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # Тип сбоя — в лог (там его читает инженер), не в ответ.
        log.warning("health/ready: база не ответила: %s", type(exc).__name__)
    db_ms = round((time.monotonic() - t0) * 1000, 1)

    loop = loop_lag.snapshot()
    # A probe may run after a stall but before the delayed beat records it.
    # Allow the normal beat interval plus the existing permitted lag.
    since_beat = loop["since_beat_sec"]
    loop_ok = (not loop["running"]) or (
        loop["max_lag_sec_1m"] < READY_MAX_LOOP_LAG_SEC
        and since_beat is not None
        and 0 <= since_beat < loop_lag.PULSE_INTERVAL_SEC + READY_MAX_LOOP_LAG_SEC
    )
    ok = db_ok and loop_ok
    body = {
        "ok": ok,
        "db": {"ok": db_ok, "ms": db_ms},
        "loop": {"ok": loop_ok, "lag_sec": loop["lag_sec"],
                 "max_lag_sec_1m": loop["max_lag_sec_1m"]},
    }
    if role == "worker":
        from services import poller_pulse

        poller = poller_pulse.snapshot()
        body["poller"] = poller
        body["ok"] = ok and poller["ok"]
    return body


def make_app(pool: asyncpg.Pool, bot: Bot, role: str = "all") -> web.Application:
    """HTTP-приложение процесса.

    В роли `worker` (INFRAGRAM_ROLE=worker, ROADMAP R2) процесс исполняет
    операции и не обслуживает людей: наружу только `/health` и
    `/health/ready`, по которым платформа решает, жив ли сервис. Иначе
    исполнитель поднимал бы весь API мини-аппа, вебхуки платежей и дочерних
    ботов ещё раз: лишняя дверь к тем же данным и вторая точка приёма
    вебхуков, о которой никто не знает.
    """
    app = web.Application()
    readiness_probe = ReadinessProbe(pool, role)
    app.on_cleanup.append(readiness_probe.close)
    # Apply security middleware (rate limiting + security headers)
    from services.security import security_middleware
    app.middlewares.append(security_middleware())

    async def health(request: web.Request) -> web.Response:
        return web.Response(text="OK")

    async def health_ready(request: web.Request) -> web.Response:
        """Готовность, а не просто «процесс жив» (`/health` — живость).

        `/health` отвечает «OK», даже когда база недоступна: процесс жив, а
        продукт не работает ни на одном экране. Здесь — то, без чего запрос
        не обслужить: база отвечает за отведённое время и цикл событий не
        стоит. 503 — сигнал балансировщику и мониторингу, что этот экземпляр
        сейчас не обслуживает. Подробностей сбоя наружу не отдаём: только
        признаки и задержки.
        """
        return await readiness_response(pool, probe=readiness_probe)


    async def root_redirect(request: web.Request) -> web.Response:
        """Redirect root URL to Mini App so MINI_APP_URL can be set without /miniapp/ suffix."""
        return web.HTTPFound("/miniapp/")

    async def deploy_webhook(request: web.Request) -> web.Response:
        """Railway deployment webhook — уведомление админов о деплое."""
        # Rate limit deploy webhook requests
        if not await check_rate_limit(request, max_requests=20, window=60):
            return rate_limit_response(request)

        ok = deploy_secret_ok(request)
        if ok is None:
            log.warning("deploy_webhook: DEPLOY_WEBHOOK_SECRET не задан — хук закрыт")
            return web.Response(status=404, text="Not Found")
        if not ok:
            return web.Response(status=403, text="Forbidden")

        body = await request.read()
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            return web.Response(status=400, text="Invalid JSON")

        # Railway sends deployment events with type field
        event_type = data.get("type", "")
        if event_type != "deployment":
            return web.Response(status=200, text="OK")

        deployment = data.get("deployment", {})
        if not deployment:
            return web.Response(status=200, text="OK")

        status = deployment.get("status", "")
        # Notify only on successful deployments (also notify on failed if needed)
        if status not in ("SUCCESS", "FAILED", "CRASHED"):
            return web.Response(status=200, text="OK")

        commit = deployment.get("commit", {})
        service = deployment.get("service", {})
        environment = deployment.get("environment", {})
        project = deployment.get("project", {})
        creator = deployment.get("creator", {})

        status_emoji = {"SUCCESS": "✅", "FAILED": "❌", "CRASHED": "💥"}.get(
            status, "🔄"
        )
        branch = escape_html(commit.get("branch", "unknown"))
        sha = escape_html(
            commit.get("message", "")
        )  # Railway puts commit message in 'message' field
        deployment.get("id", "")[:7]  # Short deployment ID as reference

        # Try to get actual commit sha from deployment
        commit_full = commit.get("sha", "")
        if commit_full:
            commit_full[:7]

        created_at = deployment.get("createdAt", "")

        # Build notification text (HTML-escaped to prevent XSS via deployment data)
        lines = [
            f"<b>{status_emoji} Деплой {status}</b>",
            "",
            f"🏷️ <b>Проект:</b> {escape_html(project.get('name', 'Infragram'))}",
            f"🔧 <b>Сервис:</b> {escape_html(service.get('name', 'tg-manager'))}",
            f"🌍 <b>Окружение:</b> {escape_html(environment.get('name', 'production'))}",
            f"🌿 <b>Ветка:</b> <code>{branch}</code>",
        ]

        if commit_full:
            lines.append(f"🔖 <b>Коммит:</b> <code>{escape_html(commit_full[:12])}</code>")
        if sha:
            lines.append(f"📝 <b>Изменения:</b>\n<code>{sha[:500]}</code>")
        if creator:
            lines.append(f"👤 <b>Автор деплоя:</b> {escape_html(creator.get('name', '—'))}")
        if created_at:
            lines.append(f"🕐 <b>Время:</b> {escape_html(str(created_at))}")

        text = "\n".join(lines)

        admin_ids_raw = os.getenv("ADMIN_IDS", "")
        admin_ids = {
            int(x.strip()) for x in admin_ids_raw.split(",") if x.strip().isdigit()
        }

        for admin_id in admin_ids:
            try:
                from services import notify_topics
                await notify_topics.send(pool, bot, admin_id, "deploy", text)
            except Exception:
                log_exc_swallow(
                    log, "Сбой отправки deploy-уведомления админу", admin_id=admin_id
                )

        log.info(
            "deploy_webhook: notified %d admins about deployment %s status=%s",
            len(admin_ids),
            deployment.get("id", "")[:8],
            status,
        )
        return web.Response(status=200, text="OK")

    async def deploy_health(request: web.Request) -> web.Response:
        """Health check for deploy webhook (used when configuring in Railway)."""
        return web.Response(status=200, text="deploy-ok")

    app.router.add_get("/health", health)
    app.router.add_get("/health/ready", health_ready)
    if role == "worker":
        return app
    app.router.add_get("/", root_redirect)        # root → /miniapp/ redirect
    # Публичные цены для тех, кто пришёл по ссылке и ещё не открыл бота.
    from services import pricing_page
    pricing_page.add_routes(app)
    # Картинки постов Instagram агента Infragram (Instagram скачивает их по ссылке).
    from services import platform_instagram
    platform_instagram.add_routes(app, pool)
    # Инструкции по нишам для поиска, карта сайта и robots.txt (services/guide_pages).
    from services import guide_pages
    guide_pages.add_routes(app)
    app.router.add_get("/webhook/deploy", deploy_health)
    app.router.add_post("/webhook/deploy", deploy_webhook)

    from services import email_oauth, rest_api, mini_app_api, managed_bot_webhooks

    email_oauth.add_routes(app, pool, bot)
    rest_api.add_routes(app, pool, bot)

    # Telegram Mini App API + SSE real-time dashboard
    mini_app_api.setup_routes(app, pool)

    # Подключённые боты на вебхуке: POST /tgbot/hook/{bot_id} — обновление
    # разбирает тот же auto_responder, что и опрос (managed_bot_webhooks).
    managed_bot_webhooks.add_routes(app, pool, main_bot=bot)

    return app


def register_telegram_webhook(app: web.Application, dp, bot: Bot, path: str,
                              **data) -> None:
    """Повесить обработчик апдейтов главного бота на общий сервер.

    Апдейт без верного X-Telegram-Bot-Api-Secret-Token отбивается 401: иначе
    любой присылает «сообщение от админа» с чужим from.id
    (services.security.main_webhook_secret).
    """
    from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
    from services.security import main_webhook_secret
    SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=main_webhook_secret(bot.token),
        **data,
    ).register(app, path=path)
    setup_application(app, dp, bot=bot, **data)


async def run(
    pool: asyncpg.Pool,
    bot: Bot,
    dp=None,
    webhook_path: str = "/webhook",
    http=None,
    role: str = "all",
) -> None:
    """Запустить HTTP-сервер (webhook + payment + mini_app_api).

    Если передан dp — регистрирует Telegram webhook на том же порту,
    чтобы не занимать PORT дважды. В роли `worker` сервер отдаёт только
    здоровье, и апдейты бота он не принимает (их принимает web).
    """
    app = make_app(pool, bot, role)

    if dp is not None and role != "worker":
        try:
            register_telegram_webhook(app, dp, bot, webhook_path, pool=pool, http=http)
            log.info("Telegram webhook registered at %s on the shared server", webhook_path)
        except Exception:
            log.exception("Failed to register aiogram webhook handler — falling back to polling")

    # D19: строка запроса в access-логе — без значений токенов и пропусков.
    from services.secret_masking import RedactingAccessLogger
    runner = web.AppRunner(app, access_log_class=RedactingAccessLogger)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", _WEBHOOK_PORT)
    try:
        await site.start()
        log.info("HTTP server started on port %d (webhook=%s)", _WEBHOOK_PORT, webhook_path if dp else "polling")
        while True:
            await asyncio.sleep(3600)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("HTTP server error: %s", e)
    finally:
        await runner.cleanup()
