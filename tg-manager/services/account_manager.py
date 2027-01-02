"""Telethon user account session management.

Handles session creation, phone/QR login, proxy binding, and
account lifecycle operations for Telegram user accounts.

Usage:
    from services.account_manager import create_client, run_session_health_monitor

    client = await create_client(pool, account_id)
    # ... use client for Telegram operations
"""

from __future__ import annotations
import asyncio
import hashlib
import importlib
import inspect
import threading
import weakref
from datetime import datetime, timezone, timedelta
import logging
import random
import re
import sys
import time
from services.error_codes import ErrorCode, AppError
from services.error_reporting import report_error, get_user_error_message
from typing import Any, Optional

import asyncpg  # noqa: F401 — используется в аннотациях "asyncpg.Pool"
from config import TG_API_ID, TG_API_HASH, TG_PROXY, CF_RELAY_URL
from services.logger import log_exc_swallow
from services import bot_usernames as _bot_usernames
from services import account_gate as _account_gate

log = logging.getLogger(__name__)

# Процессная политика прокси по умолчанию (переопределяется per-owner через
# device['proxy_policy']). 'allow_direct' сохраняет прежнее лояльное поведение;
# оператор может выставить env PROXY_POLICY=strict для «только через прокси».
import os as _os
from services.proxy_policy import normalize_policy as _normalize_policy, DEFAULT_POLICY as _DEFAULT_POL
_DEFAULT_PROXY_POLICY = _normalize_policy(_os.getenv("PROXY_POLICY", _DEFAULT_POL))

# Per-owner политика прокси (process-local кэш; НЕ переживает рестарт и не шарится
# между воркерами — праймится на входе в операцию из БД). Нужен потому, что
# _resolve_client_proxy синхронна и не может сходить в БД: массовый путь кладёт
# owner_id в словарь аккаунта, а политику берём отсюда.
_OWNER_PROXY_POLICY: dict[int, str] = {}


def set_owner_proxy_policy(owner_id: int | None, policy: str | None) -> None:
    """Обновить кэш политики прокси владельца (зовётся при старте операции и при
    сохранении настроек). None owner_id игнорируется."""
    if owner_id is None:
        return
    _OWNER_PROXY_POLICY[int(owner_id)] = _normalize_policy(policy)

# Кэша get_me() здесь НЕТ, и это осознанно. Был мёртвый задел «кэш на 5 минут,
# чтобы снизить число запросов»: словарь и две функции, которые НИКТО не звал ни
# разу, — то есть комментарий обещал экономию, которой не существовало.
#
# Оживлять его нельзя. Все 34 вызова get_me() идут сразу после своего connect() и
# служат проверкой, что сессия ЖИВА. Ответ из кэша подтвердил бы живой аккаунт,
# который на самом деле уже разлогинен или забанен, — а это худшая из возможных
# ошибок в этом продукте: операция пойдёт работать мёртвым аккаунтом. Один
# запрос на подключение — это не «лишний запрос», это минимум для его задачи.


async def resolve_self_user_id(session_string: str, _acc: dict | None = None) -> Optional[int]:
    """Вернуть Telegram user_id аккаунта по его сессии (me.id), либо None.

    Нужно, когда `tg_accounts.tg_user_id` не заполнен (частый случай при импорте
    сессий): без него автовыдача админки инвайтеру молча пропускалась. Только
    чтение, fail-soft — любая ошибка возвращает None, вызывающий решает дальше.
    """
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        me = await asyncio.wait_for(client.get_me(), timeout=_OP_TIMEOUT)
        uid = getattr(me, "id", None) if me else None
        return int(uid) if uid else None
    except Exception as exc:
        log.debug("resolve_self_user_id failed: %s", exc)
        return None
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "resolve_self_user_id: disconnect")


def _parse_proxy(proxy_url: str):
    """Строка прокси → кортеж ``proxy=`` для Telethon в порядке PySocks:
    (тип, хост, порт, rdns, логин, пароль). None — если строка пустая или не
    разбирается.

    Тип берётся из СХЕМЫ (socks5/socks4/http, плюс синонимы socks5h/socks4a).
    Раньше здесь всегда стоял SOCKS5: экраны принимали http:// и socks4://,
    проверка живости ходила нужным протоколом и показывала прокси живым, а
    аккаунт подключался к HTTP-прокси SOCKS5-рукопожатием и не подключался
    вовсе. Разбор общий с экранами — ``services/proxy_format``.
    """
    if not proxy_url:
        return None
    try:
        from services.proxy_format import parse_proxy
        from services.token_vault import decrypt_token

        # proxy_url приходит зашифрованным из user_proxies; passthrough для legacy
        url = decrypt_token(proxy_url).strip()
        return parse_proxy(url).telethon_tuple()
    except Exception as e:
        report_error(
            e,
            extra={"context": "proxy_parse"},
        )
        log.warning(
            "Failed to parse TG_PROXY: %s — running without proxy", type(e).__name__
        )
        return None


# In-memory pending clients (phone -> client) during login flow
_pending: dict[str, object] = {}

# Device fingerprints for pending phone logins (phone -> device dict)
_pending_device: dict[str, dict] = {}

# QR login sessions: user_id -> (client, qr_login_object, device dict)
_pending_qr: dict[int, tuple] = {}
# Сколько держать незавершённый QR-вход. Сам QR-код Telegram живёт около минуты,
# а весь поток ожидания рассчитан на 120с — после этого ждать нечего, и висящий
# коннект надо закрыть.
_QR_PENDING_TTL_S = 300

# Таймаут подключения в секундах
_CONNECT_TIMEOUT = 30
# Бэк-офф авто-ретраев при AUTH_KEY_DUPLICATED (сессия видится с двух IP): конфликт
# временный (лишний коннект логина/фонового цикла ещё закрывается), поэтому пауза +
# переподключение снимают его сами, без ручного «повторите инвайт». Число элементов
# = число ретраев (итоговых попыток на 1 больше). Суммарно ~29с — специально больше
# таймаута фоновой проверки (≤30с): если монитор УЖЕ был подключён к сессии на
# момент захвата операцией (проверка стартовала до in_operation-гейта), операция
# переждёт её завершение и подключится, а не упадёт.
# С процессным мьютексом сессии (ниже) НАШ двойной коннект исключён, поэтому
# оставшийся AUTH_KEY_DUPLICATED — почти всегда внешний/необратимый (сессия
# используется вне системы или ключ уже отозван). Долгий бэк-офф лишь растягивал
# заведомо провальную операцию (в жалобе — op #132 на ~10 мин из-за 29с × N).
# Оставляем ОДИН короткий ретрай на случай настоящего мгновенного пересечения.
_AUTH_DUP_BACKOFF = (5.0,)


def _net_retry_backoff() -> tuple[float, ...]:
    """Паузы между повторами подключения после СЕТЕВОГО сбоя (таймаут, обрыв).

    Почему повтор нужен. Внешний потолок коннекта (`_CONNECT_TIMEOUT`, 30с)
    равен таймауту одной попытки Telethon (`timeout=_CONNECT_TIMEOUT`), поэтому
    собственный повтор Telethon (`connection_retries`) не успевал начаться
    никогда: одно медленное рукопожатие с прокси = TimeoutError, и операция
    списывала аккаунт «связь оборвалась». Для назначенного прокси и для
    прямого выхода других запасных путей не было вовсе.

    Повтор идёт тем же транспортом (тот же прокси, тот же адрес), поэтому
    сессия не меняет IP и риска AUTH_KEY_DUPLICATED он не несёт. Число
    элементов = число повторов. Пусто (`TG_CONNECT_RETRY_BACKOFF=`) = без
    повторов, как было до правки.
    """
    raw = _os.getenv("TG_CONNECT_RETRY_BACKOFF")
    if raw is None:
        return (2.0, 6.0)
    out: list[float] = []
    for part in str(raw).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(max(0.0, min(60.0, float(part))))
        except ValueError:
            continue
    return tuple(out[:5])


def _proxy_endpoint(proxy: Any) -> str:
    """«хост:порт» прокси клиента для логов — БЕЗ логина и пароля."""
    if not proxy:
        return ""
    try:
        if isinstance(proxy, dict):
            host, port = proxy.get("addr") or proxy.get("host"), proxy.get("port")
        elif type(proxy).__name__ == "MTProxyTuple":
            host, port = proxy[0], proxy[1]
        elif isinstance(proxy, (tuple, list)) and len(proxy) >= 3:
            host, port = proxy[1], proxy[2]
        else:
            return "?"
        return f"{host}:{port}" if host else "?"
    except Exception:
        return "?"


def link_label(client: Any, device: dict | None, action_type: str | None = None) -> str:
    """Кто и через что говорит с Telegram — одна строка для логов связи.

    `acc=12 действие=invite транспорт=bound прокси=1.2.3.4:1080`. Без этого
    в логах было только «TimeoutError», и по нему нельзя было понять, болен
    ли один прокси, один аккаунт или весь выход разом.
    """
    parts = [f"acc={(device or {}).get('id')}"]
    if action_type:
        parts.append(f"действие={action_type}")
    transport = getattr(client, "_infragram_transport", None)
    if transport:
        parts.append(f"транспорт={transport}")
    ep = _proxy_endpoint(getattr(client, "_proxy", None))
    if ep:
        parts.append(f"прокси={ep}")
    return " ".join(parts)


def net_error_label(exc: BaseException) -> str:
    """Имя и короткий текст сетевой ошибки (у TimeoutError текст пустой)."""
    txt = str(exc).strip()
    return f"{type(exc).__name__}: {txt[:80]}" if txt else type(exc).__name__

# ── Процессный мьютекс на СЕССИЮ (защита от AUTH_KEY_DUPLICATED) ──────────────
# Корень «навсегда мёртвых» аккаунтов: одна и та же сессия коннектится из ДВУХ
# мест одновременно (операция + фоновый цикл/веб-валидация/другая операция) —
# Telegram видит ключ с двух IP и ОТЗЫВАЕТ его безвозвратно. Арбитр операций
# (op_worker.try_claim_account) закрывает лишь пересечение операция↔операция;
# фоновые прогрев/мониторы/валидация импорта коннектятся мимо него. Этот мьютекс
# — единый порог для ЛЮБОГО подключения: одну сессию в один момент держит ровно
# один коннект. Ключ — по самой сессии (то, что видит Telegram), поэтому работает
# независимо от подсистемы и от наличия account_id. Потокобезопасен (threading.Lock),
# т.к. подключения идут из разных event-loop (бот и aiohttp-веб).
_session_inuse_lock = threading.Lock()
# session_key -> обычный временный захват или точный держатель read-only проверки.
_session_inuse: dict[str, tuple[float, weakref.ReferenceType | None] | _HealthTransportHold] = {}
# Если release потерялся (краш таски/утечка) — авто-освобождение, чтобы сессия не
# залипла навсегда.
#
# ВАЖНО: срок сам по себе решать не может. Раньше запись считалась протухшей
# просто по возрасту, и обещание «больше самого долгого удержания коннекта на
# операцию» было неправдой: прогрев аккаунта держит ОДНОГО клиента от создания
# до отключения через весь цикл действий, а там есть паузы до 1800 секунд
# (`account_warmer`, adaptive pause). То есть через пять минут работающего
# прогрева мьютекс отпускал сессию, и следующая подсистема открывала ВТОРОЙ
# живой коннект на той же сессии — ровно то, ради чего мьютекс и существует.
# Telegram на это отвечает AUTH_KEY_DUPLICATED и отзывает ключ навсегда.
#
# Поэтому срок применяется только к записи, за которой НЕТ живого коннекта.
# Пока держащий клиент жив и подключён, сессия занята сколько угодно долго:
# занятость проходит (SessionBusyError — транзиентный скип), отозванный ключ
# не проходит никогда.
_SESSION_INUSE_STALE_S = 300.0
# Запись, к которой держатель так и не привязался (клиент не поддерживает
# слабые ссылки, либо коннект завис между захватом и привязкой). Отпускаем
# сильно позже: залипшая на час сессия — беда поправимая, отозванный ключ —
# нет.
_SESSION_INUSE_BLIND_STALE_S = 3600.0
# Сколько операция ждёт освобождения сессии другим коннектом, прежде чем сдаться
# (транзиентный скип, НЕ смерть). Диагностика/валидация ждут 0 — падают сразу.
_SESSION_ACQUIRE_WAIT_S = 25.0
# Only exact reads keep a process-local fence through uncertain transport
# cleanup. This is not a Telegram logout or a cross-replica lease.
_HEALTH_CLOSE_WAIT_S = 10.0
_HEALTH_CLOSE_RETRY_BACKOFF_S = 10.0


class _HealthTransportHold:
    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.client: Any = None
        self.cleanup: asyncio.Task | None = None
        self.retry_at = 0.0


async def _yield_soft_hold(key: str) -> bool:
    """Попросить «держать в сети» отпустить сессию. True — сессия свободна.

    Держатель присутствия держит общее подключение часами, а проверка здоровья
    и переподключение без общего режима идут ОТДЕЛЬНЫМ подключением на
    мьютексе сессии. Без уступки они навсегда получали бы «сессия занята».
    Никогда не бросает: сбой здесь — это просто «занято», как раньше.
    """
    try:
        from services import shared_sessions as _shared
        return await _shared.yield_soft(key)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.debug("yield_soft failed", exc_info=True)
        return False


class SessionBusyError(ConnectionError):
    """Сессия уже держится другим подключением — временно недоступна.

    Наследник ConnectionError, чтобы вызывающий код классифицировал её как
    сетевую/транспортную проблему (кулдаун + повтор), а НЕ как смерть аккаунта:
    занятость проходит, как только другой коннект освободит сессию.
    """


class DialogsUnavailableError(ConnectionError):
    """Список диалогов получить не удалось. Это НЕ «каналов нет».

    Отдельный тип нужен, чтобы владелец не читал сбой подключения как пустой
    аккаунт: пустой список и несостоявшийся коннект выглядят одинаково, а
    значат противоположное. Текст — по-русски, он уходит владельцу как есть.
    """


def _session_key(session_string: str, device: dict | None) -> str:
    """Стабильный ключ подключения по САМОЙ сессии (её и видит Telegram).

    Хеш session_string сериализует одну и ту же сессию во всех подсистемах.
    Ключ считается по РАСШИФРОВАННОЙ строке (decrypt_token — passthrough для
    plaintext), чтобы шифротекст из БД и уже расшифрованная строка давали ОДИН
    ключ: иначе connect_client (шифр) и raw-коннектор в _make_client (plaintext)
    получили бы РАЗНЫЕ ключи и не исключали бы друг друга. Без сессии (логин по
    номеру) сериализовать нечего — пустой ключ = без мьютекса.
    """
    if session_string:
        try:
            from services.token_vault import decrypt_token
            session_string = decrypt_token(session_string) or session_string
        except Exception:
            pass
        return "s:" + hashlib.sha256(session_string.encode("utf-8", "ignore")).hexdigest()[:32]
    d = device or {}
    if d.get("id"):
        return "a:" + str(d["id"])
    return ""


def _request_names(request) -> list[str]:
    """Имена видов запроса (одного или пачки) — ключ нижнего порога паузы."""
    items = request if isinstance(request, (list, tuple)) else [request]
    return [type(r).__name__ for r in items if r is not None]


def _wrap_client_flood_floor(client, account_id):
    """Нижний порог паузы Telegram на КАЖДОМ запросе клиента аккаунта.

    Единственное место, через которое проходит любой запрос любого пути (все
    высокоуровневые методы Telethon и `client(Request)` сходятся в `_call`),
    поэтому гарантия не зависит от того, не забыл ли вызывающий записать паузу:

      • Telegram ответил FloodWait → пауза отмечена в flood_engine.note_floor
        (подбор аккаунтов сразу видит аккаунт на паузе) и поднимается дальше
        как раньше — поведение вызывающего не меняется;
      • тот же вид запроса с этого аккаунта раньше срока → до Telegram не
        доходит: клиент сам отвечает той же FloodWaitError с остатком паузы.
        Повтор под действующей паузой — то, за что Telegram удлиняет паузу и
        ограничивает аккаунт.

    Только FloodWaitError: медленный режим чата (SlowModeWaitError) — свойство
    чата, а не аккаунта, и паузу аккаунту не ставит. Без account_id (логин,
    проверка чужой сессии) порог не вешается — отмечать некого."""
    try:
        aid = int(account_id)
    except (TypeError, ValueError):
        return client
    _orig_call = getattr(client, "_call", None)
    if aid <= 0 or _orig_call is None or getattr(client, "_infragram_floor", False):
        return client
    from services import flood_engine as _fe

    from services import account_gate as _gate
    from services import pace_guard as _pg

    async def _call(sender, request, *a, **k):
        names = _request_names(request)
        # Suspension can invalidate both decisions: another call may extend
        # the Telegram floor or the monitor may mark the account restricted.
        # Recheck before sending, without increasing the inline wait budget.
        inline_budget = _fe.FLOOR_WAIT_INLINE_S
        while True:
            _refused = _gate.refusal(aid, request)
            if _refused is not None:
                log.info("acc=%s: %s не отправлен — аккаунт под ограничением (%s)",
                         aid, ",".join(names)[:80], _refused.status)
                raise _refused
            left = max((_fe.floor_remaining(aid, n) for n in names), default=0.0)
            if left > inline_budget:
                from telethon.errors import FloodWaitError
                _fe.note_floor_refused()
                log.info("acc=%s: %s не отправлен — Telegram просил подождать ещё %.0f с",
                         aid, ",".join(names)[:80], left)
                secs = int(left) + 1
                try:
                    err = FloodWaitError(request=request, capture=secs)
                except TypeError:  # другая сигнатура — пауза всё равно та же
                    err = FloodWaitError(f"A wait of {secs} seconds is required")
                err.seconds = secs
                raise err
            if left <= 0:
                break
            inline_budget -= left
            await asyncio.sleep(left)
        # Предохранитель темпа (services/pace_guard): интервал, лимит в час и
        # в сутки на аккаунт по виду действия. Короткий остаток интервала
        # выжидает сам, дольше — отказ той же FloodWaitError с остатком.
        # Действие считается ДО отправки: ушедший запрос, на который ответ не
        # пришёл, для Telegram всё равно был.
        _in_op = _gate.in_operation()
        _kinds = await _pg.guard(aid, request, in_operation=_in_op,
                                 to_a_person=_gate._to_a_person)
        if _kinds:
            _pg.note_sent(aid, _kinds)
        try:
            _res = await _orig_call(sender, request, *a, **k)
            try:  # боты из ответа: сообщение им — не личка человеку
                _pg.note_bots(_res)
            except Exception:
                log.debug("pace_guard.note_bots: ответ не разобран", exc_info=True)
            if not _gate.in_operation():
                _gate.note_direct_action(aid, request)
            return _res
        except Exception as e:
            if type(e).__name__ == "FloodWaitError":
                secs = getattr(e, "seconds", 0) or 0
                # Настоящая пауза Telegram: отметка «пауза наша» больше не
                # верна, флуд обязан засчитаться как флуд.
                _pg.clear_self_imposed(aid)
                for n in names:
                    _fe.note_floor(aid, n, secs)
            else:
                _gate.note_error(aid, names[0] if names else "", e)
            raise

    try:
        client._call = _call
        client._infragram_floor = True
        client._infragram_aid = aid
    except Exception:
        log.debug("flood floor: клиент не принял обёртку", exc_info=True)
    return client


async def pace_turn(client, request) -> float:
    """Выждать очередь предохранителя темпа ДО таймаута вызывающего.

    Предохранитель (services/pace_guard) держит интервал между действиями
    аккаунта (инвайт — 20 с на «Обычном», вступление — 30 с, импорт
    контактов — 30 с) и короткий остаток выжидает прямо внутри запроса. А
    запрос вызывающие оборачивают в `asyncio.wait_for` (инвайт — 15 с):
    ожидание очереди съедало таймаут, и вызывающий получал TimeoutError —
    в итоге операции «связь с Telegram оборвалась (TimeoutError)», хотя
    связь была ни при чём, а пачка инвайта обрывалась на первой цели.

    Вызывать прямо перед `asyncio.wait_for(client(request), …)`: после
    ожидания предохранитель внутри запроса уже не ждёт. Отказ надолго
    (больше `INLINE_WAIT_MAX_S`) остаётся за запросом — он вернёт
    FloodWaitError с остатком, как раньше. Возвращает выжданные секунды.
    """
    try:
        aid = getattr(client, "_infragram_aid", None)
        if not isinstance(aid, int) or aid <= 0:
            return 0.0
        from services import account_gate as _gate
        from services import pace_guard as _pg
        wait, _why, kinds = _pg.check(aid, request, in_operation=_gate.in_operation(),
                                      to_a_person=_gate._to_a_person)
    except Exception:
        log.debug("pace_turn: не удалось спросить предохранитель", exc_info=True)
        return 0.0
    if not kinds or wait <= 0 or wait > _pg.INLINE_WAIT_MAX_S:
        return 0.0
    await asyncio.sleep(wait)
    return float(wait)


def _wrap_client_session_mutex(client, session_key: str):
    """Обернуть connect/disconnect клиента процессным мьютексом сессии.

    Для RAW-коннекторов (десятки функций делают _make_client(...).connect() мимо
    connect_client): гарантирует, что одну сессию в момент держит ровно один живой
    коннект — иначе фоновый прогрев/монитор/консоль и операция коннектят её с двух
    IP → AUTH_KEY_DUPLICATED навсегда. connect_client управляет мьютексом сам и
    сюда не попадает (_mutex_managed=True).

    connect: захватываем мьютекс (budget 0 — не ждём); занято → SessionBusyError
    (наследник ConnectionError: raw-коннектор трактует как сетевой сбой и
    отступает, а не создаёт второй коннект). disconnect: освобождаем.
    """
    if client is None or not session_key:
        return client
    _orig_connect = getattr(client, "connect", None)
    _orig_disconnect = getattr(client, "disconnect", None)
    if _orig_connect is None:
        return client
    _st = {"held": False}

    async def _connect(*a, **k):
        if not _st["held"]:
            if not _try_acquire_session(session_key):
                raise SessionBusyError(
                    "сессия занята другим подключением — повтор позже")
            _st["held"] = True
        try:
            r = _orig_connect(*a, **k)
            if inspect.isawaitable(r):
                r = await r
            # Коннект состоялся — теперь у записи есть живой держатель, и
            # занятость определяется им, а не сроком.
            _note_session_holder(session_key, client)
            return r
        except BaseException:
            if _st["held"]:
                _st["held"] = False
                # Держатель не записан — запись слепая и наша: снимаем без
                # клиента (с клиентом слепую не снимает, см. _release_session).
                _release_session(session_key)
            raise

    async def _disconnect(*a, **k):
        if _st["held"]:
            _mark_closing(client, True)
        try:
            if _orig_disconnect is not None:
                r = _orig_disconnect(*a, **k)
                if inspect.isawaitable(r):
                    r = await r
                return r
        finally:
            _mark_closing(client, False)
            if _st["held"]:
                _st["held"] = False
                _release_session(session_key, client)

    try:
        client.connect = _connect  # type: ignore[assignment]
        client.disconnect = _disconnect  # type: ignore[assignment]
    except Exception:
        pass
    return client


def _mark_closing(client, closing: bool) -> None:
    """Пометить клиента «закрывается»: пока метка стоит, сессия занята.

    Telethon снимает `is_connected()` В НАЧАЛЕ отключения
    (`MTProtoSender._disconnect`: сначала флаг, потом ожидания и закрытие
    сокета). Без метки мьютекс видел держателя «не подключён» ещё при открытом
    сокете и, если запись старше `_SESSION_INUSE_STALE_S` (общее подключение
    живёт часами), отдавал сессию следующему: второе подключение открывалось,
    пока первое ещё закрывалось. Нашёл перебор порядков событий
    (tests/session_model.py): общее подключение закрывается после простоя, а
    проверка аккаунта приходит в эту же минуту.
    """
    try:
        client._infragram_closing = closing
    except Exception:
        pass


def _client_is_connected(client) -> bool:
    """Держит ли этот клиент живой коннект прямо сейчас.

    Сомнение трактуем как «держит»: отобрать сессию у живого коннекта дороже,
    чем подождать. Исключение — клиент без самого признака: у него спросить
    нечего. Закрывающийся клиент (`_mark_closing`) держит: его сокет ещё
    открыт.
    """
    try:
        if getattr(client, "_infragram_closing", False) is True:
            return True
        probe = getattr(client, "is_connected", None)
        if probe is None:
            return False
        state = probe()
        if inspect.isawaitable(state):
            # Спросить по-настоящему отсюда нельзя (мы под threading-локом и вне
            # его event-loop). Считаем занятым.
            try:
                state.close()  # type: ignore[union-attr]
            except Exception:
                pass
            return True
        return bool(state)
    except Exception:
        return True


def _try_acquire_session(key: str, health_hold: _HealthTransportHold | None = None) -> bool:
    if not key:
        return True
    now = time.time()
    with _session_inuse_lock:
        held = _session_inuse.get(key)
        if isinstance(held, _HealthTransportHold):
            return False
        if held is not None:
            ts, ref = held
            holder = None
            if ref is not None:
                try:
                    holder = ref()
                except Exception:
                    holder = None
            if holder is not None and _client_is_connected(holder):
                # Живой коннект — не отнимаем, сколько бы он ни держал.
                return False
            limit = (_SESSION_INUSE_STALE_S if ref is not None
                     else _SESSION_INUSE_BLIND_STALE_S)
            if (now - ts) < limit:
                return False
        _session_inuse[key] = (now, None) if health_hold is None else health_hold
        return True


def _note_session_holder(key: str, client) -> None:
    """Запомнить, КТО держит сессию: по нему и определяется занятость.

    Без этого остаётся только возраст записи, а он про занятость не говорит
    ничего.
    """
    if not key or client is None:
        return
    try:
        ref = weakref.ref(client)
    except TypeError:
        return  # объект без слабых ссылок — запись остаётся «слепой»
    with _session_inuse_lock:
        held = _session_inuse.get(key)
        if held is None or isinstance(held, _HealthTransportHold):
            return
        _session_inuse[key] = (held[0], ref)


def _release_session(key: str, client=None) -> None:
    """Освободить сессию. `client` — тот, кто её держал.

    Держателя передаём не для порядка: освобождение бывает ЗАПОЗДАЛЫМ. Клиент,
    чью запись уже подобрали как протухшую, всё равно когда-нибудь отключится и
    позовёт release — и снял бы замок с сессии, которую к тому моменту держит
    уже другой живой коннект. Второй коннект поверх него — это
    AUTH_KEY_DUPLICATED. Поэтому снимаем замок, только если он ещё наш.

    «Слепую» запись (держатель ещё не записан: кто-то захватил сессию и прямо
    сейчас подключается) освобождение с клиентом НЕ снимает: свою запись
    клиент к этому моменту уже подписал бы `_note_session_holder`, значит
    слепая — чужая. Раньше её снимало запоздалое освобождение прежнего
    держателя (общее подключение, которое оборвала сеть, закрывают после того,
    как сессию уже подобрала проверка аккаунта), и третий коннект открывался
    поверх второго. Нашёл перебор порядков событий (tests/session_model.py).
    Свою слепую запись (подключение не удалось) снимают без клиента.
    """
    if not key:
        return
    with _session_inuse_lock:
        held = _session_inuse.get(key)
        if held is None or isinstance(held, _HealthTransportHold):
            return
        if client is not None:
            ref = held[1]
            if ref is None:
                return  # слепая запись — чужой коннект в процессе подключения
            try:
                owner = ref()
            except Exception:
                owner = None
            if owner is not None and owner is not client:
                return  # записью владеет уже другой коннект
        _session_inuse.pop(key, None)


def _release_health_transport(key: str, hold: _HealthTransportHold) -> None:
    # A legacy release/reaper cannot drop this holder. A stale callback also
    # cannot touch a successor; release requires the exact same holder.
    with _session_inuse_lock:
        if _session_inuse.get(key) is not hold:
            return
        _session_inuse.pop(key, None)
    hold.client = None


async def _confirm_health_transport_closed(key: str, hold: _HealthTransportHold) -> None:
    try:
        result = hold.client.disconnect()
        if inspect.isawaitable(result):
            await result
        if _client_is_connected(hold.client):
            hold.retry_at = hold.loop.time() + _HEALTH_CLOSE_RETRY_BACKOFF_S
            return
    except asyncio.CancelledError:
        hold.retry_at = hold.loop.time() + _HEALTH_CLOSE_RETRY_BACKOFF_S
        raise
    except Exception as exc:
        hold.retry_at = hold.loop.time() + _HEALTH_CLOSE_RETRY_BACKOFF_S
        log.warning("health transport: disconnect unconfirmed (%s)", type(exc).__name__)
        return
    _release_health_transport(key, hold)


def _retry_health_transport_close(key: str) -> bool:
    """Retry only our previous teardown, on its original event loop, never connect."""
    with _session_inuse_lock:
        hold = _session_inuse.get(key)
    if not isinstance(hold, _HealthTransportHold) or hold.cleanup is None:
        return False
    if (hold.loop is asyncio.get_running_loop() and hold.cleanup.done()
            and hold.loop.time() >= hold.retry_at and hold.client is not None):
        hold.cleanup = hold.loop.create_task(_confirm_health_transport_closed(key, hold))
    return True


def _bind_session_release(client, key: str) -> None:
    """Освободить сессию РОВНО когда возвращённый клиент отключится.

    Оборачиваем disconnect() клиента: релиз наступает по фактическому разрыву
    (span connect→use→disconnect держит мьютекс). Если клиент без disconnect —
    релизим сразу (нечего дожидаться); если caller не отключится — авто-сброс по
    _SESSION_INUSE_STALE_S подстрахует.
    """
    if not key or client is None:
        _release_session(key)
        return
    _orig = getattr(client, "disconnect", None)
    _state = {"released": False}

    def _do_release():
        if not _state["released"]:
            _state["released"] = True
            _release_session(key, client)

    if _orig is None:
        _do_release()
        return

    async def _wrapped(*a, **k):
        if not _state["released"]:
            _mark_closing(client, True)
        try:
            r = _orig(*a, **k)
            if inspect.isawaitable(r):
                r = await r
            return r
        finally:
            _mark_closing(client, False)
            _do_release()

    try:
        client.disconnect = _wrapped  # type: ignore[assignment]
    except Exception:
        _do_release()
# Прогрев кэша участников для резолва инвайтера при автовыдаче админки. Недавно
# вступившие идут первыми в ChannelParticipantsRecent, поэтому потолок умеренный —
# он ограничивает и время, и нагрузку на больших каналах (fail-open при промахе).
_PROMOTE_WARM_LIMIT = 3000
# Таймаут на отдельные Telethon операции (get_entity, send_message и т.д.)
_OP_TIMEOUT = 45


class _Timeboxed:
    """Клиент, у которого КАЖДЫЙ сетевой запрос ограничен по времени.

    Мёртвый прокси чаще отдаёт не отказ, а half-open сокет: TCP установлен,
    коннект прошёл, ответа нет и не будет. Такой запрос не возвращается никогда
    — ни ошибкой, ни успехом. В пути операции это стоит дороже всего: массовая
    операция идёт циклом последовательно, один повисший аккаунт останавливает её
    целиком, а она при этом держит слот параллельности (один из восьми) и
    арендованный флот до потолка прогона, то есть часы, не делая ничего.
    Владелец видит «выполняется» с замершим счётчиком.

    Обёртка ставится ОДНОЙ строкой на функцию вместо оборачивания каждого из
    десятков вызовов: в `report_peer_deep_v2` их 32, и забыть один из них —
    вопрос времени.

    Прозрачность: если результат вызова не корутина (async-итератор вроде
    `iter_messages`, локальный `_get_input_photo`, свойство), он отдаётся как
    есть. Поэтому обёртка не меняет поведение ничего, кроме собственно запросов.

    Потолок обязан быть ЩЕДРЫМ: живой Telegram отвечает за секунды, поэтому 45
    секунд означают мёртвый сокет, а не медленный ответ. Занижать нельзя —
    ложный таймаут уводит цель в повтор, то есть в лишнее действие по Telegram.
    Перенос медиа сюда не заворачивать: видео законно едет минутами.
    """

    __slots__ = ("_client", "_timeout")

    def __init__(self, client: Any, timeout: float = _OP_TIMEOUT) -> None:
        object.__setattr__(self, "_client", client)
        object.__setattr__(self, "_timeout", timeout)

    def __getattr__(self, name: str) -> Any:
        attr = getattr(object.__getattribute__(self, "_client"), name)
        if not callable(attr):
            return attr
        timeout = object.__getattribute__(self, "_timeout")

        def wrapped(*args: Any, **kwargs: Any) -> Any:
            res = attr(*args, **kwargs)
            if inspect.iscoroutine(res):
                return asyncio.wait_for(res, timeout=timeout)
            return res

        return wrapped

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(object.__getattribute__(self, "_client"), name, value)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Сырой TL-запрос: `await client(ReportPeerRequest(...))`."""
        client = object.__getattribute__(self, "_client")
        return asyncio.wait_for(client(*args, **kwargs),
                                timeout=object.__getattribute__(self, "_timeout"))


def timeboxed(client: Any, timeout: float = _OP_TIMEOUT) -> Any:
    """Обернуть клиент потолком на запрос. См. `_Timeboxed`."""
    return client if isinstance(client, _Timeboxed) else _Timeboxed(client, timeout)


async def safe_disconnect(client: Any, timeout: float = 10.0) -> None:
    """Разорвать соединение клиента, НИКОГДА не зависая на этом.

    ПОЧЕМУ. `disconnect()` Telethon на заклиненном сокете (мёртвый прокси,
    сеть пропала посреди запроса) мог висеть БЕСКОНЕЧНО. А вызывается он почти
    всегда в `finally` операции — после отправки, инвайта, удара. Один такой
    зависший teardown морозил ВСЮ операцию: цикл по целям не двигался, слот и
    арендованные аккаунты держались до стоп-гвардии застоя (90 минут), и
    операция уходила в повтор, хотя сломалось только закрытие сокета. Это и есть
    «операция зависла на ответе Telegram или прокси» со стороны владельца.

    Отключение по определению best-effort: его результат никого не интересует,
    поэтому и потолок, и глушение любых ошибок здесь безопасны и правильны.
    `None`-клиент и синхронный `disconnect()` (в разных версиях Telethon он то
    корутина, то нет) обрабатываются, чтобы helper подходил на все 76+ точек.
    """
    if client is None:
        return
    try:
        res = client.disconnect()
        if inspect.isawaitable(res):
            await asyncio.wait_for(res, timeout=timeout)
    except Exception:
        log_exc_swallow(log, "safe_disconnect")

# ── Уникальный IPv6 на аккаунт БЕЗ прокси ─────────────────────────────────────
# Реальная (в отличие от CF-релея с общим edge-IP) изоляция: если хосту
# маршрутизирована IPv6-подсеть (/64, /48 — миллиарды адресов), привязываем
# ИСХОДЯЩИЙ сокет каждого аккаунта к СВОЕМУ адресу из неё (local_addr + use_ipv6).
# Telegram видит уникальный IP на аккаунт без покупки прокси и без CF.
#
# Требование к хосту (иначе bind упадёт): подсеть должна быть routed на сервер и
# включён AnyIP, напр.:  ip -6 route add local <subnet> dev lo
# На Railway routed /64 обычно нет — нужен VPS/dedic с IPv6-блоком. Пусто = выкл
# (нулевое изменение поведения).
_IPV6_SUBNET = _os.getenv("IPV6_SUBNET", "").strip()

# Бесплатный пул публичных SOCKS5 для аккаунтов БЕЗ прокси. По умолчанию ВЫКЛ:
# публичные прокси нестабильны и общие — сессия логинилась через один exit-IP, а
# первая операция уходила через другой (прокси умер между циклами) → скачок IP →
# AUTH_KEY_DUPLICATED / «не ответил». Правильное поведение для безпроксёвого
# аккаунта — стабильный ПРЯМОЙ выход с реального host-IP (одинаковый на логине и в
# операциях). Бесплатный публичный пул УДАЛЁН (блокировал работу): прокси задаёт
# пользователь, иначе прямой host-IP.

# Пер-владелец IPv6-подсеть, заданная в приложении (перекрывает env). Кэш в памяти
# (обновляется при сохранении настроек), + читается из БД в get_account_for_telethon.
_OWNER_IPV6_SUBNET: dict[int, str] = {}


def set_owner_ipv6_subnet(owner_id: int | None, subnet: str | None) -> None:
    """Обновить in-memory IPv6-подсеть владельца (вызывается при сохранении в БД)."""
    if owner_id is None:
        return
    s = (subnet or "").strip()
    if s:
        _OWNER_IPV6_SUBNET[int(owner_id)] = s
    else:
        _OWNER_IPV6_SUBNET.pop(int(owner_id), None)


# ── ТРАНСПОРТ АККАУНТА: страховка от неполной выборки вызывающего ────────────
# Транспорт выбирается ПО ПОЛЯМ словаря, который передали в _make_client. В коде
# больше сотни собственных SELECT-ов к tg_accounts, и подавляющее большинство не
# берёт cf_relay_url, а часть — и proxy_id. Такой словарь молча уводит аккаунт
# НАПРЯМУЮ с host-IP, тогда как канонический путь (db.telethon_accounts_query)
# ведёт тот же аккаунт через релей или назначенный прокси. Одна сессия с двух
# адресов — AUTH_KEY_DUPLICATED, Telegram отзывает ключ, а снаружи это выглядит
# как «аккаунты сами отваливаются».
#
# Переписать сотню запросов разом нельзя без риска, поэтому здесь — карта
# acc_id → транспортные поля, которой _make_client ДОБИРАЕТ то, чего в словаре
# НЕТ. Именно добирает: явно переданное значение (в том числе пустое — это
# законное «релей не назначен») всегда сильнее кэша.
_ACC_TRANSPORT: dict[int, dict[str, Any]] = {}

# Ключи, которые умеет добирать кэш. Ровно те, от которых зависит выбор выхода.
_TRANSPORT_KEYS = ("cf_relay_url", "proxy_id", "proxy_url")
# owner_id в записи не добирается — он нужен приймингу, чтобы знать, чьи записи
# он вправе считать устаревшими.
_TRANSPORT_META = ("owner_id",)


def set_account_transport(account_id: int | None, **fields: Any) -> None:
    """Запомнить транспортные поля аккаунта (вызывать при их изменении в БД).

    Кэш обязан меняться ВМЕСТЕ с базой: устаревшая запись уведёт аккаунт через
    снятый релей — та же авария, только с другой стороны.
    """
    if account_id is None:
        return
    entry = _ACC_TRANSPORT.setdefault(int(account_id), {})
    for k, v in fields.items():
        if k in _TRANSPORT_KEYS:
            entry[k] = v
        elif k in _TRANSPORT_META and v is not None:
            entry[k] = int(v)
        elif k == "phone":
            # Не транспортное поле в словаре, но от него зависит адрес IPv6
            # аккаунта (см. _ipv6_key): выборке без phone его подставляет карта.
            entry["phone"] = _phone_digits(v)


def forget_account_transport(account_id: int | None) -> None:
    """Убрать аккаунт из карты — при удалении аккаунта."""
    if account_id is not None:
        _ACC_TRANSPORT.pop(int(account_id), None)
        forget_account_identity(account_id)
        _account_gate.forget(account_id)


async def prime_account_transport(pool: Any, owner_id: int | None = None) -> int:
    """Перечитать карту транспорта из БД. Возвращает число аккаунтов в карте.

    Берём ВСЕ аккаунты, а не только тех, у кого назначен релей или прокси.
    Прежняя выборка исходила из того, что остальные «и так идут напрямую», но
    это неверно: у аккаунта без прокси выход определяют политика прокси
    владельца и его IPv6-подсеть, а они берутся по owner_id. То есть страховки
    не было ровно у тех аккаунтов, которым она нужнее всего. Строка на аккаунт
    — четыре коротких поля, это дешевле одной отозванной сессии. Отсекаем
    только аккаунты без сессии: подключиться они не могут, добирать им нечего.

    Прайминг АВТОРИТЕТЕН для тех владельцев, которых перечитали: записи, не
    подтверждённые свежей выборкой, удаляются. Иначе аккаунт, у которого релей
    сняли, навсегда остался бы в памяти со старым релеем — и мы бы своими
    руками воспроизвели ту же аварию, только с другой стороны. Поэтому запись
    хранит owner_id: без него «чьи записи чистить» не ответить.

    Ошибку НЕ проглатываем в «карта пуста»: пустая карта неотличима от «ни у
    кого нет релея» и снова уводит аккаунты напрямую. Исключение уходит наверх,
    прежняя карта остаётся.
    """
    _has_session = "a.session_str IS NOT NULL AND a.session_str <> ''"
    where = f"WHERE {_has_session}"
    args: list[Any] = []
    if owner_id is not None:
        where = f"WHERE a.owner_id = $1 AND {_has_session}"
        args = [int(owner_id)]
    rows = await pool.fetch(
        "SELECT a.id, a.owner_id, a.cf_relay_url, a.proxy_id, p.proxy_url, a.phone, "
        "a.session_str, a.device_model, a.system_version, a.app_version, "
        "a.lang_code, a.system_lang_code, a.acc_status "
        "FROM tg_accounts a "
        "LEFT JOIN user_proxies p ON p.id = a.proxy_id AND p.is_active = TRUE "
        + where, *args)

    fresh = {int(r["id"]) for r in rows}
    # Снимаем устаревшие записи — только по перечитанной области.
    for acc_id in [k for k, v in _ACC_TRANSPORT.items()
                   if k not in fresh
                   and (owner_id is None or v.get("owner_id") == int(owner_id))]:
        _ACC_TRANSPORT.pop(acc_id, None)
        forget_account_identity(acc_id)
        _account_gate.forget(acc_id)

    for r in rows:
        _account_gate.set_status(r["id"], r.get("acc_status"))
        set_account_transport(
            r["id"], owner_id=r["owner_id"], cf_relay_url=r["cf_relay_url"],
            proxy_id=r["proxy_id"], proxy_url=r["proxy_url"], phone=r.get("phone"))
        try:
            # Смену сессии (перелогин) set_account_identity видит сам и
            # старый ключ снимает.
            set_account_identity(
                r["id"], r.get("session_str"),
                **{k: r.get(k) for k in _DEVICE_KEYS})
        except Exception:
            log_exc_swallow(log, "карта личности аккаунта")
    return len(_ACC_TRANSPORT)


# Как часто веб-процесс перечитывает карту. Пять минут — компромисс: назначение
# релея редкое событие, а запрос берёт только аккаунты с недефолтным выходом.
_TRANSPORT_REFRESH_SEC = 300


async def run_transport_refresh_loop(pool: Any, interval: int = _TRANSPORT_REFRESH_SEC) -> None:
    """Держать карту транспорта свежей ВО ВСЕХ ролях процесса.

    Прайминг на старте операции закрывает только массовые пути. Но в роли
    INFRAGRAM_ROLE=web фоновые циклы не запускаются вовсе, а мини-апп и бот
    ходят к аккаунтам по своим выборкам — и без карты уводят аккаунт с релеем
    напрямую. Поэтому цикл вешается на негейтованный запуск.

    Своя ошибка цикл не роняет: карта — страховка, и её недоступность не должна
    останавливать процесс. Но и молчать нельзя — иначе рассинхрон транспорта
    снова станет невидимым.
    """
    while True:
        try:
            n = await prime_account_transport(pool)
            log.debug("карта транспорта обновлена: %d аккаунтов", n)
            # Режим общего подключения (/fleet_parallel) — тот же негейтованный
            # цикл, чтобы «выкл» доходил и до процессов без исполнителя (web).
            from services import shared_sessions as _shared
            await _shared.refresh_from_db(pool, force_read=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            log_exc_swallow(log, "обновление карты транспорта аккаунтов")
        await asyncio.sleep(interval)


# ── ЛИЧНОСТЬ АККАУНТА ПО СЕССИИ: кто бы ни открыл клиента, он тот же ────────
# Карта транспорта выше страхует словарь, в котором ЕСТЬ id. Но на 09.11.2026
# 22 собственные выборки (SEO, фабрики каналов и групп, консоль ИИ, …) строят
# словарь вообще без id, а ещё 29 — без сохранённого устройства. По id же
# выбираются не только прокси и релей, но и устройство по умолчанию, и пара
# api_id/api_hash (tg_apps.for_account). Клиент из такого словаря приходит в
# Telegram ДРУГИМ ЧЕЛОВЕКОМ: с адреса хоста вместо своего прокси, с чужой
# моделью телефона и под другим приложением — та же сессия, которую минуту
# назад операция вела через прокси с её настоящим устройством. Для Telegram
# это самый сильный признак угнанной или фермерской сессии: в лучшем случае
# ограничение, в худшем — отзыв ключа.
#
# Сессию клиент получает ВСЕГДА, поэтому опознаём аккаунт по ней: карта
# «ключ сессии → id» и сохранённое устройство аккаунта. Чего в словаре нет —
# добираем; что вызывающий передал явно — не трогаем.
_SESSION_ACC: dict[str, int] = {}
_ACC_DEVICE: dict[int, dict[str, Any]] = {}
_DEVICE_KEYS = ("device_model", "system_version", "app_version",
                "lang_code", "system_lang_code")


# id → (отпечаток строки сессии из базы, ключ сессии): обратная сторона карты.
# По ней старый ключ снимается при смене сессии, а неизменившаяся строка не
# расшифровывается заново на каждом обновлении карты.
_ACC_SESSION: dict[int, tuple[int, str]] = {}


def set_account_identity(account_id: int | None, session_str: str | None = None,
                         **device: Any) -> None:
    """Запомнить сессию и сохранённое устройство аккаунта (при чтении из БД)."""
    if account_id is None:
        return
    aid = int(account_id)
    if session_str:
        mark = hash(session_str)
        known = _ACC_SESSION.get(aid)
        if not known or known[0] != mark:
            if known:
                _SESSION_ACC.pop(known[1], None)
            key = _session_key(session_str, None)
            if key:
                _SESSION_ACC[key] = aid
                _ACC_SESSION[aid] = (mark, key)
    saved = {k: v for k, v in device.items() if k in _DEVICE_KEYS and v}
    if saved:
        _ACC_DEVICE[aid] = saved
    else:
        _ACC_DEVICE.pop(aid, None)


def forget_account_identity(account_id: int | None) -> None:
    if account_id is None:
        return
    aid = int(account_id)
    _ACC_DEVICE.pop(aid, None)
    known = _ACC_SESSION.pop(aid, None)
    if known:
        _SESSION_ACC.pop(known[1], None)


def _complete_account_identity(session_string: str, device: dict | None) -> dict | None:
    """Добрать в словарь аккаунта id (по сессии) и сохранённое устройство.

    Возвращает НОВЫЙ словарь (словарь вызывающего не меняем) либо исходное
    значение, если добирать нечего. Без сессии или для неизвестной сессии
    (логин, проверка чужой сессии при импорте) ничего не делает."""
    d = dict(device) if device is not None else {}
    changed = []
    if not (d.get("id") or d.get("acc_id")) and session_string:
        aid = _SESSION_ACC.get(_session_key(session_string, None))
        if aid:
            d["id"] = aid
            changed.append("id")
    aid = d.get("id") or d.get("acc_id")
    try:
        saved = _ACC_DEVICE.get(int(aid)) if aid else None
    except (TypeError, ValueError):
        saved = None
    if saved:
        for k in _DEVICE_KEYS:
            if not d.get(k) and saved.get(k):
                d[k] = saved[k]
                changed.append(k)
    if not changed:
        return device
    try:
        from services import metrics as _m
        _m.inc("infragram_account_identity_completed_total",
               {"what": "id" if "id" in changed else "device"})
    except Exception:
        pass
    log.info("acc=%s: личность аккаунта добрана по сессии (%s) — выборка "
             "вызывающего неполная, берите database.db.telethon_accounts_query()",
             d.get("id"), ", ".join(changed))
    return d


def _fill_transport_fields(device: dict[str, Any]) -> list[str]:
    """Добрать в словарь отсутствующие транспортные поля. Вернуть добранные.

    Только ОТСУТСТВУЮЩИЕ ключи: пустое значение в словаре — это ответ выборки
    («релея нет»), и подменять его кэшем нельзя.
    """
    acc_id = device.get("id")
    if acc_id is None:
        return []
    try:
        cached = _ACC_TRANSPORT.get(int(acc_id))
    except (TypeError, ValueError):
        return []
    if not cached:
        return []
    filled = []
    for k in _TRANSPORT_KEYS:
        if k not in device and k in cached:
            device[k] = cached[k]
            filled.append(k)
    # owner_id — тоже транспортное поле, хотя в таблице оно про другое: по нему
    # берутся политика прокси владельца и его IPv6-подсеть. Без него аккаунт
    # уходит ПРЯМО с host-IP, тогда как канонический путь ведёт тот же аккаунт
    # через релей или свой IPv6. Это и есть AUTH_KEY_DUPLICATED — одна сессия с
    # двух адресов. Добираем на тех же правах: только если в словаре его НЕТ.
    if "owner_id" not in device and "owner_id" in cached:
        device["owner_id"] = cached["owner_id"]
        filled.append("owner_id")
    return filled


def _phone_digits(phone: Any) -> str | None:
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    return digits or None


def _ipv6_key(d: dict[str, Any]) -> int | None:
    """Ключ, по которому аккаунту выдаётся его IPv6: номер телефона, иначе id.

    Номер известен уже на ЛОГИНЕ, когда id аккаунта ещё нет. По id логин шёл
    с IP хоста, а первая же операция — со своего IPv6: свежая сессия сразу
    меняла адрес. По номеру логин, релогин и операции выходят с одного адреса.
    Выборке без phone номер подставляет карта транспорта; номера нет нигде
    (импорт сессии без номера) — ключ id, одинаково на всех путях.
    """
    digits = _phone_digits(d.get("phone"))
    acc_id = d.get("id")
    if not digits and acc_id is not None:
        try:
            digits = (_ACC_TRANSPORT.get(int(acc_id)) or {}).get("phone")
        except (TypeError, ValueError):
            digits = None
    if digits:
        return int(digits)
    try:
        return int(acc_id) if acc_id else None
    except (TypeError, ValueError):
        return None


def _account_ipv6(account_id: int, subnet_cidr: str) -> str | None:
    """Детерминированно вернуть УНИКАЛЬНЫЙ IPv6 аккаунта из подсети (или None).

    account_id → фиксированный адрес: один аккаунт всегда с одного IP (стабильный
    exit, без AUTH_KEY-рассинхрона), разные аккаунты — с разных. В подсети шире
    /64 каждый аккаунт получает свою /64. Логика — services.ipv6_egress."""
    try:
        from services.ipv6_egress import account_ipv6
        return account_ipv6(account_id, subnet_cidr)
    except Exception as e:
        log.warning("_account_ipv6(%s, %s) failed: %s", account_id, subnet_cidr, e)
        return None
_TELEGRAM_MAX_MUTE_UNTIL = datetime.fromtimestamp(2_147_483_647, tz=timezone.utc)

_TG_INVITE_RE = re.compile(
    r"^(?:https?://)?(?:t|telegram)\.(?:me|dog)/(?:joinchat/|\+)([\w-]+)",
    re.IGNORECASE,
)
_TG_JOIN_URI_RE = re.compile(r"^tg://join\?invite=([\w-]+)", re.IGNORECASE)

# ── Free proxy pool: УДАЛЁН ────────────────────────────────────────────────────
# Бесплатный публичный пул SOCKS5 полностью удалён из транспорта: публичные прокси
# нестабильны, умирают между логином и операцией → сессия видится Telegram с разных
# IP → AUTH_KEY_DUPLICATED, и это БЛОКИРОВАЛО работу флота. Политика транспорта:
# прокси задаёт ПОЛЬЗОВАТЕЛЬ (при подключении аккаунтов или позже); если прокси нет —
# стабильный ПРЯМОЙ host-IP; CF-релей/IPv6 — только по явному выбору. Функция-заглушка
# сохранена, чтобы proxy_scraper (если ещё вызывает) не падал — пул больше не влияет
# на транспорт.
def set_pool_proxy_cache(urls: list[str]) -> None:  # noqa: D401 - deprecated no-op
    """DEPRECATED: free-pool удалён. No-op — публичный пул больше не используется."""
    return None


def _record_proxy_fail(acc: dict | None, action_type: str, exc: BaseException | None = None) -> None:
    """Записать ПРОВАЛ прокси в infra_memory — снижает его оценку в proxy_selector.

    Занятость сессии провалом прокси НЕ является. `SessionBusyError` поднимается
    мьютексом сессии ДО того, как клиент вообще открыл сокет: прокси в этой
    попытке не участвовал. Если засчитать его, success_rate здорового прокси
    падает от каждого пересечения (консоль листает диалоги, пока идёт операция
    тем же аккаунтом), `proxy_selector` начинает обходить рабочий прокси — и
    аккаунт уезжает на другой выход. А смена выхода у живой сессии — это ровно
    тот сценарий, ради которого мьютекс и написан (AUTH_KEY_DUPLICATED).

    Исключение берём из ЖИВОГО контекста `except` (`sys.exc_info`), если его не
    передали явно: функция вызывается из полутора десятков except-блоков, и
    защита, которую надо не забыть протащить параметром, рано или поздно где-то
    не протащится. Явный `exc` сильнее — его передают там, где вызов идёт не
    прямо из обработчика.
    """
    if not acc:
        return
    if exc is None:
        exc = sys.exc_info()[1]
    if isinstance(exc, SessionBusyError):
        log.debug("_record_proxy_fail: пропуск — сессия была занята, прокси ни при чём")
        return
    proxy_url = acc.get("proxy_url") or ""
    if not proxy_url:
        return
    try:
        from services import infra_memory

        infra_memory.record_proxy_op(proxy_url, action_type, success=False)
    except Exception as e:
        log.warning("_record_proxy_fail: %s", e)


def _busy_session_result(exc: BaseException, ok_field: bool = False) -> dict | None:
    """Занятость сессии → честный результат вместо «сломан прокси». Иначе None.

    `SessionBusyError` поднимает мьютекс сессии ДО открытия сокета: прокси в
    этой попытке не участвовал, аккаунт жив, ключ цел. Но это наследник
    `ConnectionError`, и raw-коннекторы ловили его вместе с настоящими сетевыми
    сбоями, возвращая `proxy_error=True`. В bound-режиме исполнитель операции по
    этому флагу ИЗОЛИРУЕТ аккаунт до конца операции и пишет владельцу
    «❌ Прокси недоступен — Исправьте прокси»: аккаунт потерян, а владельца
    отправили чинить исправное.

    Пересечение реально: разбор сущности, глобальный поиск и парсер берут
    аккаунт мимо арбитра операций, и пока владелец смотрит канал, идущий
    инвайт тем же аккаунтом получает «занято». Оно проходит само, как только
    другое подключение отпустит сессию, поэтому это ПОВТОРИМЫЙ пропуск.

    `ok_field=True` — для функций, чей контракт содержит `ok`.
    """
    if not isinstance(exc, SessionBusyError):
        return None
    out = {
        "error": "Сессия аккаунта занята другим подключением — повторим позже",
        "session_busy": True,
    }
    if ok_field:
        out["ok"] = False
    return out


def _record_proxy_ok(acc: dict | None, action_type: str, latency_ms: int = 0) -> None:
    """Записать УСПЕХ прокси (успешный коннект) в infra_memory — симметрично
    _record_proxy_fail. Без этого success_rate прокси считался только по провалам,
    и proxy_selector штрафовал рабочие прокси. Non-blocking."""
    if not acc:
        return
    proxy_url = acc.get("proxy_url") or ""
    if not proxy_url:
        return
    try:
        from services import infra_memory

        infra_memory.record_proxy_op(
            proxy_url, action_type, success=True, latency_ms=latency_ms
        )
    except Exception:
        pass


async def _connect_and_track(client, acc: dict | None, action_type: str) -> None:
    """Подключить клиента и записать УСПЕХ прокси при удачном коннекте.

    Провалы коннекта ловятся except-блоками вызывающего кода (_record_proxy_fail),
    поэтому здесь фиксируем только успех — чтобы infra_memory видел оба сигнала
    и success_rate прокси отражал реальность, а не только сбои. При ошибке коннект
    пробрасывается наверх без изменений (успех не пишется)."""
    t0 = time.time()
    await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
    _record_proxy_ok(acc, action_type, int((time.time() - t0) * 1000))


# ── Proxy Intelligence (интеллект прокси) ───────────────────────────────────
# Автотест, автопереключение, статистика, рекомендации.

_proxy_stats: dict[str, dict] = {}  # proxy_url → {success, fail, avg_latency, last_check}


async def test_proxy(proxy_url: str, timeout: float = 5.0) -> dict:
    """Test proxy connectivity and latency. Returns {ok, latency_ms, error}."""
    if not proxy_url:
        return {"ok": False, "error": "No proxy URL"}
    
    try:
        import socks
        import socket
        
        # Parse proxy URL
        parsed = _parse_proxy(proxy_url)
        if not parsed:
            return {"ok": False, "error": "Invalid proxy URL format"}
        
        from services.proxy_format import MTProxyTuple
        if isinstance(parsed, MTProxyTuple):
            # MTProxy туннелем не является — проверяем, что порт принимает TCP.
            t0 = time.time()
            socket.create_connection((parsed[0], parsed[1]), timeout=timeout).close()
            latency_ms = int((time.time() - t0) * 1000)
            _record_proxy_stat(proxy_url, True, latency_ms)
            return {"ok": True, "latency_ms": latency_ms}

        # Create SOCKS proxy socket
        s = socks.socksocket()
        # parsed[0] — номер типа PySocks из схемы (SOCKS4=1, SOCKS5=2, HTTP=3).
        s.set_proxy(parsed[0], parsed[1], parsed[2], rdns=True,
                    username=parsed[4], password=parsed[5])
        s.settimeout(timeout)
        
        # Test connection to Telegram DC
        t0 = time.time()
        s.connect(("149.154.167.50", 443))  # Telegram DC1
        latency_ms = int((time.time() - t0) * 1000)
        s.close()
        
        # Record success
        _record_proxy_stat(proxy_url, True, latency_ms)
        
        return {"ok": True, "latency_ms": latency_ms}
    except Exception as e:
        _record_proxy_stat(proxy_url, False, 0)
        return {"ok": False, "error": str(e)[:100]}


def _record_proxy_stat(proxy_url: str, success: bool, latency_ms: int) -> None:
    """Record proxy test result for statistics."""
    stats = _proxy_stats.setdefault(proxy_url, {
        "success": 0, "fail": 0, "latencies": [], "last_check": 0
    })
    if success:
        stats["success"] += 1
        stats["latencies"].append(latency_ms)
        # Keep last 20 latencies
        if len(stats["latencies"]) > 20:
            stats["latencies"] = stats["latencies"][-20:]
    else:
        stats["fail"] += 1
    stats["last_check"] = time.time()


def get_proxy_stats(proxy_url: str) -> dict:
    """Get proxy statistics: success_rate, avg_latency, total_checks.

    Приоритет — реальные операционные данные из infra_memory (успех/провал
    коннекта в реальных операциях). test_proxy-статистика (_proxy_stats)
    используется как fallback, если операций по прокси ещё не было."""
    try:
        from services import infra_memory

        summary = infra_memory.get_proxy_summary(proxy_url)
    except Exception:
        summary = None
    if summary:
        return {
            "success_rate": summary["success_rate"],
            "avg_latency_ms": summary["avg_latency_ms"],
            "total_checks": summary["total"],
            "last_check": summary["last_check"],
        }

    stats = _proxy_stats.get(proxy_url, {})
    total = stats.get("success", 0) + stats.get("fail", 0)
    if total == 0:
        return {"success_rate": 0, "avg_latency_ms": 0, "total_checks": 0}

    latencies = stats.get("latencies", [])
    avg_latency = sum(latencies) // len(latencies) if latencies else 0

    return {
        "success_rate": round(stats["success"] / total * 100, 1),
        "avg_latency_ms": avg_latency,
        "total_checks": total,
        "last_check": stats.get("last_check", 0),
    }


async def auto_select_proxy(account_id: int, pool: "asyncpg.Pool") -> str | None:
    """Auto-select best proxy for account based on statistics and latency."""
    # Get account's current proxy
    # owner_id обязателен: запасной прокси берётся ТОЛЬКО из пула того же
    # владельца. Раньше выбор шёл по всей таблице, и аккаунт одного владельца
    # мог уехать через чужой платный прокси — чужие креды в чужой сессии.
    acc = await pool.fetchrow(
        "SELECT proxy_id, owner_id FROM tg_accounts WHERE id=$1", account_id
    )
    if not acc or not acc["proxy_id"]:
        return None

    proxy = await pool.fetchrow(
        "SELECT id, proxy_url, is_active FROM user_proxies WHERE id=$1 AND owner_id=$2",
        acc["proxy_id"], acc["owner_id"],
    )
    if not proxy or not proxy["is_active"]:
        return None

    # proxy_url хранится зашифрованным: без расшифровки _parse_proxy не разберёт
    # строку, и ЛЮБОЙ прокси окажется нерабочим. Возвращаем тоже открытый адрес
    # — вызывающему нужен адрес для подключения, а не шифротекст.
    from services.proxy_hygiene import mask_proxy_url, proxy_plain_url

    current_url = proxy_plain_url(proxy["proxy_url"])
    result = await test_proxy(current_url)
    if result["ok"]:
        return current_url

    # Current proxy failed — try to find a better one
    alternatives = await pool.fetch(
        "SELECT proxy_url FROM user_proxies "
        "WHERE owner_id=$2 AND is_active=TRUE AND id != $1",
        acc["proxy_id"], acc["owner_id"],
    )

    for alt in alternatives:
        alt_url = proxy_plain_url(alt["proxy_url"])
        alt_result = await test_proxy(alt_url)
        if alt_result["ok"]:
            # В лог — адрес без логина и пароля: раньше сюда уходили первые 20
            # символов строки, а это ровно «socks5://логин:пар».
            log.info("proxy_intelligence: acc=%d switching proxy %d→%s (latency=%dms)",
                     account_id, acc["proxy_id"], mask_proxy_url(alt_url),
                     alt_result["latency_ms"])
            return alt_url

    return None  # No working proxy found


_TG_PUBLIC_RE = re.compile(
    r"^(?:https?://)?(?:t|telegram)\.(?:me|dog)/(?:s/)?([A-Za-z0-9_]{5,32})(?:[/?#].*)?$",
    re.IGNORECASE,
)


# Конфликт двух IP мёртвой сессией НЕ считается (tests/test_auth_key_duplicated_
# not_dead.py): проверяется раньше локальных маркеров, иначе «auth_key…» в тексте
# конфликта утащил бы аккаунт в деактивацию.
_CONFLICT_MARKERS = ("auth_key_duplicated", "authkeyduplicated", "two different ip")

_DEAD_SESSION_MARKERS = (
    "auth_key_unregistered",
    "key is not registered",
    "registered in the system",
    "session_revoked",
    "session_expired",
    "user_deactivated",
)


def is_dead_session_error(error_text: str | None) -> bool:
    """Мертва ли сессия аккаунта (ключ отозван, аккаунт удалён, номер забанен).

    True означает «деактивировать аккаунт и просить переимпорт», поэтому решение
    принимается в ОДНОМ месте для всего продукта — `op_errors.is_dead_session_text`.
    Раньше здесь был свой список маркеров, и он расходился с тем, что проверяют
    исполнители: оба списка были написаны по КОДАМ ошибок, а на обычном пути
    приходит человеческое сообщение Telethon, где кода нет. Из восьми смертей
    сессии этот список узнавал одну.

    Локальные маркеры ниже остаются как дополнение: они ловят текст, собранный
    нами самими, где код как раз присутствует.
    """
    if not error_text:
        return False
    from services.op_errors import is_dead_session_text

    if is_dead_session_text(str(error_text)):
        return True
    low = str(error_text).lower()
    if any(m in low for m in _CONFLICT_MARKERS):
        # Конфликт двух IP — не смерть: лечится кулдауном (см. op_errors).
        return False
    return any(m in low for m in _DEAD_SESSION_MARKERS)


def normalize_telegram_join_ref(value: str) -> tuple[str, str]:
    """Normalize Telegram join targets to official invite/public URL shapes."""
    raw = value.strip()
    if not raw:
        return ("public", "")

    raw_no_fragment = raw.split("#", 1)[0].strip()
    invite_match = _TG_INVITE_RE.match(raw_no_fragment) or _TG_JOIN_URI_RE.match(
        raw_no_fragment
    )
    if invite_match:
        return ("invite", invite_match.group(1))
    if raw_no_fragment.startswith("+") and len(raw_no_fragment) > 1:
        return ("invite", raw_no_fragment[1:].split("?", 1)[0])

    public_match = _TG_PUBLIC_RE.match(raw_no_fragment)
    if public_match:
        return ("public", public_match.group(1))
    if raw_no_fragment.startswith("@"):
        return ("public", raw_no_fragment[1:].split("?", 1)[0])
    return ("public", raw_no_fragment.split("?", 1)[0])


def format_telegram_join_ref_display(value: str) -> str:
    """Return a user-facing Telegram target without mixing invite links and @names."""
    ref_kind, ref_value = normalize_telegram_join_ref(value)
    if not ref_value:
        return ""
    if ref_kind == "invite":
        return f"https://t.me/+{ref_value}"
    return f"@{ref_value}"


async def _submit_message_report(
    client: Any,
    request_cls: Any,
    peer_obj: Any,
    msg_ids: list[int],
    comment: str,
    reason: str,
    stage: str,
) -> bool:
    """Жалоба на сообщения через опционный поток, строго по реальному поводу.

    Делегирует в общий честный поток (services.report_target.submit_message_report):
    на каждом шаге выбора берётся только совпадающая с нарушением опция (или
    честное «Другое»), без перебора всех вариантов подряд — тот перебор отправлял
    жалобу под той причиной, что примет Telegram, а не под реальной.
    """
    from services.report_target import submit_message_report
    try:
        return await submit_message_report(
            client, request_cls, peer_obj, msg_ids, reason, comment,
            timeout=_OP_TIMEOUT,
            pre_sleep=lambda: asyncio.sleep(random.uniform(0.25, 0.75)))
    except Exception as exc:
        log.warning("%s: %s", stage, exc)
        return False


# ── Отпечатки клиента: СТАРЕЮЩИЙ АКТИВ, требует регулярной актуализации ───────
#
# Anti-detection: пул отпечатков нельзя «сделать один раз». Telegram-клиент
# АВТООБНОВЛЯЕТСЯ, поэтому аккаунт, заявляющий прошлогоднюю версию приложения,
# выпадает из реальной популяции — а весь наш пул на одной устаревшей версии
# превращается в КОГОРТНУЮ СИГНАТУРУ (все наши аккаунты похожи друг на друга и
# не похожи на живых людей). Это дороже обычного бага.
#
# Важная асимметрия:
#   * версия ПРИЛОЖЕНИЯ стареть НЕ должна — клиент обновляется сам у всех;
#   * модель УСТРОЙСТВА стареть МОЖЕТ и должна — люди держат телефон 3-4 года,
#     пул из одних новинок так же неправдоподобен, как пул из одного старья.
# Поэтому список устройств — широкий (от флагманов до бюджеток разных лет), а
# версии приложения держим в узком «свежем» окне последних месяцев.
#
# ОБНОВЛЕНИЕ БЕЗ ДЕПЛОЯ: оба пула переопределяются через env (см. ниже) — при
# выходе новой версии Telegram достаточно поменять переменную окружения.
# ПРИНУДИТЕЛЬНАЯ РЕВИЗИЯ: дату ниже сторожит tests/test_fingerprint_freshness.py —
# он падает, когда пул не пересматривали дольше FINGERPRINT_MAX_AGE_DAYS.
# При ревизии: сверить актуальную версию Telegram Android и поднять дату.
FINGERPRINT_REVIEWED = "2026-11-23"  # ISO-дата последней сверки с реальностью
FINGERPRINT_MAX_AGE_DAYS = 120       # дольше — пул считается протухшим (гейт красный)

# Модели проверены как реально существующие: выдуманный код модели сам по себе
# палево (такой строки нет в живой популяции).
_DEFAULT_ANDROID_DEVICES: list[tuple[str, str]] = [
    # актуальные флагманы (получили свежую ОС)
    ("Samsung SM-S938B", "Android 17"),
    ("Samsung SM-S931B", "Android 17"),
    ("Google Pixel 10 Pro", "Android 17"),
    ("Google Pixel 9 Pro", "Android 17"),
    ("Samsung SM-S928B", "Android 16"),
    ("Google Pixel 8 Pro", "Android 16"),
    ("OnePlus 12", "Android 16"),
    ("Xiaomi 14 Pro", "Android 16"),
    # массовый сегмент прошлых лет (обновились частично)
    ("Samsung SM-S918B", "Android 15"),
    ("Samsung SM-S911B", "Android 15"),
    ("Xiaomi 13T Pro", "Android 15"),
    ("Google Pixel 7a", "Android 15"),
    ("OnePlus 11", "Android 15"),
    ("Samsung SM-A546B", "Android 15"),
    ("POCO X6 Pro", "Android 15"),
    ("Motorola Edge 50 Pro", "Android 15"),
    # бюджетки и старые аппараты — реалистично отстают
    ("Xiaomi Redmi Note 13 Pro", "Android 14"),
    ("realme GT 5 Pro", "Android 14"),
    ("Samsung SM-A336B", "Android 14"),
    ("Vivo V27 Pro", "Android 14"),
    ("Motorola Moto G84", "Android 14"),
    ("Samsung SM-A135F", "Android 13"),
    ("Xiaomi POCO M5s", "Android 13"),
    ("Nokia G60 5G", "Android 13"),
]
# Узкое окно свежих версий: клиент автообновляется, «хвост» на старых мажорах
# неправдоподобен. Сверено 2026-11-23 по APKMirror: актуальная ветка
# Telegram Android — 13.2.x (13.2.2 от 11.11.2026), 13.0.0 вышла 09.10.2026.
_DEFAULT_APP_VERSIONS: list[str] = [
    "13.2.2",
    "13.2.1",
    "13.2.0",
    "13.1.1",
    "13.1.0",
    "13.0.3",
    "13.0.2",
    "12.10.6",
]


def _pool_from_env(var: str, fallback):
    """Переопределение пула через env (JSON) — актуализация без деплоя.

    Формат: TG_APP_VERSIONS='["12.9.1","12.9.0"]'
            TG_ANDROID_DEVICES='[["Samsung SM-S938B","Android 17"]]'
    Любая ошибка разбора/пустое значение → дефолт из кода (fail-safe: лучше
    работать на встроенном пуле, чем упасть на старте из-за опечатки в env).
    """
    raw = _os.getenv(var, "").strip()
    if not raw:
        return fallback
    try:
        import json as _json
        parsed = _json.loads(raw)
        if not isinstance(parsed, list) or not parsed:
            raise ValueError("ожидался непустой список")
        if isinstance(fallback[0], tuple):
            out = [(str(a), str(b)) for a, b in parsed]
        else:
            out = [str(x) for x in parsed]
        log.info("fingerprint: пул %s переопределён из env (%d значений)", var, len(out))
        return out
    except Exception as e:
        log.warning("fingerprint: не удалось разобрать %s (%s) — беру встроенный пул", var, e)
        return fallback


_ANDROID_DEVICES: list[tuple[str, str]] = _pool_from_env(
    "TG_ANDROID_DEVICES", _DEFAULT_ANDROID_DEVICES)
_APP_VERSIONS: list[str] = _pool_from_env(
    "TG_APP_VERSIONS", _DEFAULT_APP_VERSIONS)

_COUNTRY_LOCALES: dict[str, tuple[str, str]] = {
    "RU": ("ru", "ru-RU"),
    "UA": ("uk", "uk-UA"),
    "BY": ("be", "be-BY"),
    "KZ": ("ru", "ru-KZ"),
    "DE": ("de", "de-DE"),
    "AT": ("de", "de-AT"),
    "CH": ("de", "de-CH"),
    "FR": ("fr", "fr-FR"),
    "BE": ("fr", "fr-BE"),
    "IT": ("it", "it-IT"),
    "ES": ("es", "es-ES"),
    "PL": ("pl", "pl-PL"),
    "TR": ("tr", "tr-TR"),
    "GB": ("en", "en-GB"),
    "IE": ("en", "en-IE"),
    "US": ("en", "en-US"),
    "CA": ("en", "en-CA"),
}


class ProxyIsolationError(ConnectionError):
    """Raised when an account-bound proxy is missing, invalid, or unavailable."""


def _locale_for_country(country_code: str | None) -> tuple[str, str]:
    if not country_code:
        return ("ru", "ru-RU")
    return _COUNTRY_LOCALES.get(country_code.strip().upper(), ("en", "en-US"))


# E.164 calling-code prefixes → ISO 3166-1 alpha-2. Longest prefix first so
# multi-digit codes (e.g. "44" GB) aren't shadowed by a shorter one that isn't
# actually a prefix of it. Covers _COUNTRY_LOCALES plus the SMS-provider
# "popular" country list (auto_registrar.py) so auto-registered numbers get a
# locale/device fingerprint that actually matches the phone's real country
# instead of defaulting to ru-RU regardless of where the number is from.
_CALLING_CODES: list[tuple[str, str]] = sorted(
    [
        ("7", "RU"), ("380", "UA"), ("375", "BY"), ("77", "KZ"),
        ("49", "DE"), ("43", "AT"), ("41", "CH"), ("33", "FR"),
        ("32", "BE"), ("39", "IT"), ("34", "ES"), ("48", "PL"),
        ("90", "TR"), ("44", "GB"), ("353", "IE"), ("1", "US"),
        ("91", "IN"), ("62", "ID"), ("55", "BR"), ("63", "PH"),
        # СНГ и Кавказ: наш основной рынок, без них номера падали в «другое»
        # и разбор по регионам молчал ровно там, где он нужнее всего.
        ("998", "UZ"), ("996", "KG"), ("992", "TJ"), ("993", "TM"),
        ("994", "AZ"), ("995", "GE"), ("374", "AM"), ("373", "MD"),
        # Крупные рынки Telegram за его пределами.
        ("84", "VN"), ("66", "TH"), ("60", "MY"), ("92", "PK"),
        ("880", "BD"), ("98", "IR"), ("20", "EG"), ("234", "NG"),
        ("971", "AE"), ("966", "SA"), ("52", "MX"), ("54", "AR"),
        ("57", "CO"), ("51", "PE"),
    ],
    key=lambda pair: len(pair[0]),
    reverse=True,
)


def country_code_from_phone(phone: str | None) -> str | None:
    """Best-effort ISO country code from an E.164 phone number's calling code."""
    digits = re.sub(r"\D", "", phone or "")
    if not digits:
        return None
    for prefix, iso in _CALLING_CODES:
        if digits.startswith(prefix):
            return iso
    return None


def _normalize_device_profile(device: dict | None = None) -> dict[str, Any]:
    payload = dict(device or {})
    lang_code = payload.get("lang_code")
    system_lang_code = payload.get("system_lang_code")
    if not lang_code or not system_lang_code:
        locale_lang, locale_system = _locale_for_country(payload.get("geo_country"))
        payload.setdefault("lang_code", locale_lang)
        payload.setdefault("system_lang_code", locale_system)
    # Дефолтный device — не один и тот же на весь флот (аккаунты без
    # сохранённого профиля иначе делят байт-в-байт один fingerprint = тривиальная
    # кластеризация фермы). Выбираем из пула ДЕТЕРМИНИРОВАННО по id аккаунта:
    # один аккаунт всегда одно устройство (смена device между коннектами сама по
    # себе палит — так что стабильность важнее случайности).
    if not payload.get("device_model") or not payload.get("system_version"):
        _seed = payload.get("id") or payload.get("acc_id") or 0
        try:
            _seed = int(_seed)
        except (TypeError, ValueError):
            _seed = 0
        if _ANDROID_DEVICES:
            _dm, _sv = _ANDROID_DEVICES[_seed % len(_ANDROID_DEVICES)]
        else:
            _dm, _sv = "Samsung SM-S938B", "Android 17"
        payload.setdefault("device_model", _dm)
        payload.setdefault("system_version", _sv)
        if not payload.get("app_version") and _APP_VERSIONS:
            payload["app_version"] = _APP_VERSIONS[_seed % len(_APP_VERSIONS)]
    payload.setdefault("app_version", "11.5.3")
    # Пер-аккаунтное Telegram-приложение: весь флот под одной парой
    # TG_API_ID/HASH — прямой корреляционный признак связности когорты.
    # Пул пуст → пара из config (поведение ровно прежнее).
    if not payload.get("api_id") or not payload.get("api_hash"):
        try:
            from services import tg_apps

            _pair = tg_apps.for_account(
                payload.get("id") or payload.get("acc_id"),
                payload.get("api_id"),
            )
            if _pair:
                payload["api_id"], payload["api_hash"] = _pair[0], _pair[1]
        except Exception:
            log_exc_swallow(log, "tg_apps: не удалось выбрать приложение")
    return payload


async def pick_registration_proxy(
    pool: Any, owner_id: int, country_code: str | None = None
) -> tuple[int, str] | None:
    """Pick a proxy from the owner's pool for a *new* account registration.

    Prefers a proxy geo-matched to `country_code`, falling back to any active
    proxy for the owner. Picks the least-loaded one (fewest accounts already
    on it) so a batch of registrations spreads across the pool instead of
    reusing a single proxy for every number. Returns (proxy_id, proxy_url) or
    None if the owner has no usable proxies — callers fall back to the
    existing global/free-pool behavior in _make_client, same as before.
    """
    rows = await pool.fetch(
        """SELECT p.id, p.proxy_url,
                  (SELECT COUNT(*) FROM tg_accounts a WHERE a.proxy_id = p.id) AS load
           FROM user_proxies p
           WHERE p.owner_id = $1 AND p.is_active = TRUE
             AND (p.is_alive IS NULL OR p.is_alive = TRUE)
           ORDER BY (UPPER(p.geo_country) = UPPER($2)) DESC NULLS LAST, load ASC
           LIMIT 1""",
        owner_id, country_code or "",
    )
    if not rows:
        return None
    row = rows[0]
    return int(row["id"]), str(row["proxy_url"])


def _resolve_client_proxy(device: dict[str, Any], low_risk: bool = False) -> Any:
    """Выбрать прокси для клиента согласно политике изоляции.

    low_risk=True — низкорисковая одиночная операция (напр. чтение контактов):
    её не блокируем из-за отсутствия прокси. Глобальная политика владельца
    берётся из device['proxy_policy'] ('strict'|'allow_direct'), по умолчанию —
    процессная _DEFAULT_PROXY_POLICY.
    """
    # Аккаунт-словарь может пометить соединение низкорисковым (одиночное чтение),
    # чтобы не тащить low_risk через все сигнатуры движков.
    low_risk = low_risk or bool(device.get("_low_risk"))
    acc_proxy_url = str(device.get("proxy_url") or "").strip()
    proxy = _parse_proxy(acc_proxy_url) if acc_proxy_url else None
    # «Привязан к прокси» = НАЗНАЧЕН proxy_id ЛИБО есть URL. Ключевой момент: если
    # proxy_id задан, но прокси неактивен (JOIN вернул proxy_url=NULL), аккаунт всё
    # равно привязан к IP этого прокси — подключать его напрямую НЕЛЬЗЯ (иначе
    # AUTH_KEY_DUPLICATED убьёт сессию). Поэтому опираемся на proxy_id, а не только
    # на наличие распарсенного URL.
    has_assigned_proxy = bool(acc_proxy_url) or bool(device.get("proxy_id"))
    # Назначенный, но битый/неактивный прокси — жёсткий блок В ЛЮБОМ режиме (включая
    # low_risk): сессия привязана к IP прокси, ходить с другого адреса нельзя.
    if has_assigned_proxy and proxy is None:
        raise ProxyIsolationError(
            "Аккаунту назначен прокси, но он недоступен — исправьте прокси (подключение "
            "с другого IP убьёт сессию: AUTH_KEY_DUPLICATED)."
        )
    if proxy is not None:
        return proxy
    # Нет назначенного прокси: отдаём глобальный TG_PROXY (если задан), иначе None.
    # Решение «идти ли НАПРЯМУЮ с IP хоста» принимает _make_client В КОНЦЕ цепочки
    # транспорта (после CF-relay/IPv6/free-pool) — kill-switch strict ставится там,
    # чтобы strict НЕ рубил легитимные не-host транспорты (реле/IPv6/пул).
    return _parse_proxy(TG_PROXY) if TG_PROXY else None


def _effective_proxy_policy(device: dict[str, Any]) -> str:
    """Итоговая политика прокси для аккаунта: явная в словаре → per-owner кэш
    (массовый путь кладёт owner_id) → процессный дефолт (_DEFAULT_PROXY_POLICY)."""
    policy = device.get("proxy_policy")
    if not policy:
        _oid = device.get("owner_id")
        policy = _OWNER_PROXY_POLICY.get(int(_oid)) if _oid is not None else None
    return _normalize_policy(policy or _DEFAULT_PROXY_POLICY)


def device_manufacturers() -> list[str]:
    """Distinct manufacturer names available in the device pool, in a stable
    order — used to populate the "Генератор параметров" picker."""
    seen: list[str] = []
    for model, _ in _ANDROID_DEVICES:
        make = model.split()[0]
        if make not in seen:
            seen.append(make)
    return seen


def app_versions() -> list[str]:
    return list(_APP_VERSIONS)


def generate_device_fingerprint(
    country_code: str | None = None,
    manufacturer: str | None = None,
    app_version: str | None = None,
) -> dict[str, str]:
    """Return a realistic Android device fingerprint with a locale binding.

    manufacturer/app_version let a caller pin the emulated device to a
    specific make (e.g. "Samsung") or Telegram build instead of the fully
    random pick — mirrors the "Генератор параметров" control competitor
    account-farming panels expose (Производитель / Версия приложения).
    """
    pool = _ANDROID_DEVICES
    if manufacturer:
        filtered = [d for d in pool if d[0].split()[0].lower() == manufacturer.strip().lower()]
        pool = filtered or pool
    device_model, system_version = random.choice(pool)
    lang_code, system_lang_code = _locale_for_country(country_code)
    return {
        "device_model": device_model,
        "system_version": system_version,
        "app_version": app_version if app_version in _APP_VERSIONS else random.choice(_APP_VERSIONS),
        "lang_code": lang_code,
        "system_lang_code": system_lang_code,
    }


def _shared_handle(session_string: str, device: dict | None, *, low_risk: bool,
                   action_type: str, retry_auth_dup: bool, _no_pool: bool = False,
                   eager: bool = True):
    """Держатель ОБЩЕГО подключения аккаунта (FLEET_SHARED_SESSIONS=1).

    None — делить нечего (нет сессии), вызывающий идёт старым путём. Первое
    подключение строит штатный `connect_client` со всеми фолбэками; дальше
    все держатели этой сессии в процессе идут через него. Подробности —
    `services/shared_sessions.py`.
    """
    from services import shared_sessions as _shared
    _owner = (device or {}).get("owner_id")
    if not session_string or not _shared.enabled(_owner):
        return None
    key = _session_key(session_string, device)
    if not key:
        return None
    acc_id = None
    try:
        acc_id = int((device or {}).get("id") or 0) or None
    except (TypeError, ValueError):
        acc_id = None

    async def _connect():
        return await connect_client(session_string, device, action_type,
                                    low_risk=low_risk, retry_auth_dup=retry_auth_dup,
                                    _no_share=True)

    # Настоящий клиент строим СРАЗУ, без подключения: ошибки сборки (строгая
    # прокси-изоляция, битая сессия) обязаны подниматься там же, где и раньше,
    # — у вызывающего на `_make_client`, а не позже на connect(). Он же служит
    # «отдельным» клиентом, если к держателю обратятся до connect().
    # connect_client держатель подключает сразу же (eager=False): ошибки сборки
    # поднимутся из того же connect, а лишний клиент не строится.
    if not eager:
        def _detached():
            return _make_client(session_string, device, low_risk=low_risk,
                                _no_pool=_no_pool, _no_share=True)
        return _shared.SharedClient(key, acc_id, _connect, _detached)
    _built = _make_client(session_string, device, low_risk=low_risk,
                          _no_pool=_no_pool, _no_share=True)

    return _shared.SharedClient(key, acc_id, _connect, lambda: _built)


def _caller_outside_manager() -> str:
    """Файл и строка первого вызывающего вне этого модуля: кто принёс неполный
    словарь аккаунта. Без этого предупреждение «почините выборку» не говорило,
    какую именно из полусотни собственных SELECT-ов чинить."""
    import sys as _sys
    f = _sys._getframe(1)
    here = __file__
    while f is not None:
        path = f.f_code.co_filename
        if path != here and "asyncio" not in path and "contextlib" not in path:
            parts = path.replace("\\", "/").split("/")
            short = "/".join(parts[-2:])
            return f"{short}:{f.f_lineno} {f.f_code.co_name}"
        f = f.f_back
    return "вызывающий не найден"


def _make_client(session_string: str = "", device: dict | None = None, low_risk: bool = False,
                 _no_pool: bool = False, _force_direct: bool = False,
                 _mutex_managed: bool = False, _no_share: bool = False):
    """Создать TelegramClient с правильным fingerprint и транспортом.

    _no_pool=True — НЕ брать прокси из free-pool для безпроксёвого аккаунта, а идти
    напрямую (host IP). Используется `connect_client` как fallback, когда пул-прокси
    не отвечает: под allow_direct прямой стабильный IP лучше мёртвого публичного
    прокси, иначе аккаунт без назначенного прокси не подключается вовсе.
    На возвращаемый клиент вешается атрибут `_infragram_transport`
    ('bound'|'ipv6'|'relay'|'pool'|'direct') — по нему `connect_client` решает,
    можно ли фолбэкнуться на прямое подключение.

    Приоритет транспорта (от высшего к низшему):
    1. Аккаунт-bound прокси (proxy_url в device dict) — строгая изоляция,
       используется если у аккаунта назначен конкретный прокси.
    2. Глобальный TG_PROXY (socks5://...) — явно заданный оператором прокси.
    3. Пер-аккаунтный/глобальный CF_RELAY_URL — Cloudflare Worker relay (opt-in).
    4. Уникальный IPv6 аккаунта (IPV6_SUBNET, opt-in) — стабильный per-account IP.
    5. Бесплатный пул публичных SOCKS5 — ТОЛЬКО при USE_FREE_POOL=1 (по умолчанию
       ВЫКЛ: публичные прокси нестабильны → скачок IP → AUTH_KEY_DUPLICATED).
    6. Прямое подключение с реального host-IP (ConnectionTcpObfuscated) — ДЕФОЛТ
       для аккаунта без прокси/релея/IPv6: стабильный один и тот же IP на логине и
       в операциях (host-IP виден Telegram, но сессия не «прыгает» по адресам).

    Всегда используется обфускация (ConnectionTcpObfuscated или CF relay поверх неё),
    никогда ConnectionTcpFull — он легко детектится как Telethon/MTProto.
    """
    # Общее подключение аккаунта (под флагом): вместо нового коннекта на каждое
    # действие — держатель общего. connect_client (_mutex_managed) и сам
    # держатель (_no_share) строят настоящий клиент ниже.
    if not _mutex_managed and not _no_share and not _force_direct:
        _h = _shared_handle(session_string, device, low_risk=low_risk,
                            action_type="op", retry_auth_dup=False, _no_pool=_no_pool)
        if _h is not None:
            return _h

    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.network.connection.tcpobfuscated import ConnectionTcpObfuscated
    from services.token_vault import decrypt_token
    from services import telethon_crypto

    # Обфускация шифрует каждый байт AES-CTR; у Telethon он на чистом Python
    # (0.4 МБ/с на весь процесс). Подмена на нативный — до первого соединения
    # и идемпотентно, чтобы её не обошёл ни один путь создания клиента.
    telethon_crypto.install()
    # Голые ссылки и @ники — кликабельными, как у официального клиента.
    from services import telethon_links
    telethon_links.install()

    # Единственная точка потребления сессии → здесь же расшифровываем.
    # decrypt_token — passthrough для legacy-plaintext, поэтому старые строки
    # продолжают работать без миграции.
    session_string = decrypt_token(session_string or "")

    # Сначала — КТО это: id по сессии и сохранённое устройство. Иначе словарь
    # без id получил бы ниже чужое устройство, чужую пару приложения и прямой
    # выход с адреса хоста (см. _complete_account_identity).
    device = _complete_account_identity(session_string, device)
    d = _normalize_device_profile(device)

    # ── НЕПОЛНЫЙ СЛОВАРЬ АККАУНТА — МОЛЧАЛИВАЯ СМЕРТЬ СЕССИИ ─────────────────
    # Транспорт выбирается ПО ПОЛЯМ этого словаря. Если вызывающий написал свой
    # SELECT и забыл, скажем, cf_relay_url, клиент пойдёт НАПРЯМУЮ с host-IP,
    # тогда как другие подсистемы того же аккаунта идут через релей. Одна сессия
    # с двух адресов — AUTH_KEY_DUPLICATED, и Telegram отзывает ключ.
    #
    # Отличаем «поля НЕТ в выборке» от «поле пустое»: пустое — это законное «релей
    # не назначен», а отсутствие ключа — ошибка вызывающего.
    #
    # Сначала пробуем ДОБРАТЬ недостающее из карты транспорта (_ACC_TRANSPORT):
    # переписать все собственные SELECT-ы разом нельзя, а ходить не тем выходом
    # нельзя тем более. Что добрали — тем и пойдём; о чём не знаем — говорим
    # вслух, с именем запроса, который надо чинить. Не падаем: клиент нужен.
    if device is not None:
        # owner_id здесь наравне с релеем и прокси: по нему берутся политика
        # прокси владельца и его IPv6-подсеть, то есть он тоже решает, с какого
        # адреса аккаунт выйдет. Без него в списке словарь с релеем, но без
        # владельца, вообще не проверялся.
        _missing = [k for k in ("cf_relay_url", "proxy_id", "owner_id") if k not in d]
        _filled = _fill_transport_fields(d) if _missing else []
        if _filled:
            log.warning(
                "acc=%s: словарь аккаунта без полей транспорта %s — добрали из "
                "карты транспорта. Почините выборку (%s): "
                "database.db.telethon_accounts_query().",
                d.get("id"), ", ".join(_filled), _caller_outside_manager(),
            )
        _unknown = [k for k in _missing if k not in _filled]
        if _unknown:
            log.error(
                "acc=%s: словарь аккаунта без полей транспорта %s, и в карте "
                "транспорта аккаунта нет — клиент может пойти НЕ ТЕМ путём, чем "
                "остальные подсистемы (риск AUTH_KEY_DUPLICATED). Берите поля из "
                "database.db.telethon_accounts_query() (%s).",
                d.get("id"), ", ".join(_unknown), _caller_outside_manager(),
            )

    # Определяем прокси (может поднять ProxyIsolationError если политика требует
    # прокси, а его нет; low_risk-операции не блокируются)
    proxy = _resolve_client_proxy(d, low_risk=low_risk)

    # Выбор транспорта: если нет аккаунт-bound/TG_PROXY И задан CF relay → используем relay.
    # ПЕР-АККАУНТНЫЙ cf_relay_url (из tg_accounts, раздаётся cf_pool_manager) имеет
    # приоритет над глобальным CF_RELAY_URL — это и даёт «уникальный edge-IP на аккаунт».
    # Аккаунт со своим relay всегда ходит через него (стабильный exit → без рассинхрона IP).
    has_bound_proxy = bool(proxy)  # _resolve_client_proxy вернул не None
    _transport = "bound" if has_bound_proxy else "direct"  # уточняется ниже по ветке
    # Читаем из d, а не из device: d — это словарь ПОСЛЕ добора недостающих
    # транспортных полей. Взять здесь исходный device значило бы пойти напрямую
    # ровно в том случае, ради которого добор и делается.
    acc_relay = ""
    if device:
        acc_relay = str(d.get("cf_relay_url") or "").strip()
    # Требование оператора (повторено трижды): БЕЗ прокси аккаунт работает на РЕАЛЬНОМ
    # host-IP. Глобальный CF_RELAY_URL — это ОБЩИЙ edge-IP пула (не реальный адрес
    # аккаунта) и потенциальный разъезд IP логин↔операция → AUTH_KEY_DUPLICATED.
    # Поэтому глобальный релей НЕ подменяет прямой выход под allow_direct (дефолт);
    # он включается лишь под strict (там host-IP запрещён осознанно). ПЕР-АККАУНТНЫЙ
    # cf_relay_url (явно назначенный пользователем/пулом) honored всегда — это выбор.
    _pol = _effective_proxy_policy(d)
    relay_url = acc_relay or (CF_RELAY_URL if _pol == "strict" else "")

    # local_addr/use_ipv6 — привязка исходящего сокета к своему IPv6 аккаунта.
    local_addr = None
    use_ipv6 = False
    # Тоже из d, а не из device, и ровно по той же причине, что и релей выше:
    # d — словарь ПОСЛЕ добора транспортных полей. Читая здесь исходный device,
    # мы отправляли аккаунт напрямую с host-IP именно в том случае, ради
    # которого добор и делается, — а у аккаунта без прокси свой IPv6 это
    # единственный способ иметь стабильный собственный адрес.
    _acc_id = _ipv6_key(d) if device else None

    # Подсеть: сначала пер-владелец из приложения (device/кэш), иначе глобальный env.
    _owner_id = d.get("owner_id") if device else None
    _subnet = ""
    if device:
        _subnet = (d.get("ipv6_subnet") or "").strip()
    if not _subnet and _owner_id is not None:
        _subnet = _OWNER_IPV6_SUBNET.get(int(_owner_id), "")
    if not _subnet:
        _subnet = _IPV6_SUBNET

    if not has_bound_proxy and _subnet and _acc_id and not _force_direct:
        # ПРИОРИТЕТ над CF-релеем: IPv6 даёт РЕАЛЬНО уникальный IP на аккаунт
        # (у CF-релея общий edge-IP на пул). Прямое obfuscated-подключение к
        # IPv6-DC Telegram с bind на свой адрес.
        _v6 = _account_ipv6(_acc_id, _subnet)
        if _v6:
            local_addr = _v6
            use_ipv6 = True
            connection_cls = ConnectionTcpObfuscated
            effective_proxy = None
            _transport = "ipv6"
            log.debug("acc=%s → уникальный IPv6 %s (без прокси)", _acc_id, _v6)

    if local_addr is not None:
        pass  # транспорт уже выбран (IPv6 direct)
    elif not has_bound_proxy and relay_url and not _force_direct:
        from services.cf_relay import make_cf_relay_connection as _make_relay
        connection_cls = _make_relay(relay_url)
        effective_proxy = None  # relay сам маршрутизирует
        _transport = "relay"
    else:
        connection_cls = ConnectionTcpObfuscated
        from services.proxy_format import MTProxyTuple, mtproxy_connection_class
        if isinstance(proxy, MTProxyTuple):
            # MTProto-прокси — это не туннель, а свой класс соединения:
            # Telethon сам подключается к прокси и шифрует обмен его секретом.
            connection_cls = mtproxy_connection_class(proxy.secret)
            _transport = "mtproxy"
        if not has_bound_proxy:
            # Нет назначенного прокси, релея, IPv6 → стабильный ПРЯМОЙ host-IP.
            # Публичный free-pool удалён (нестабильные IP блокировали работу).
            # Прокси задаёт пользователь; без него — прямой выход.
            proxy = None
        effective_proxy = proxy
        if not has_bound_proxy:
            _transport = "direct"
        # ── KILL-SWITCH (strict) ──────────────────────────────────────────────
        # Сюда попадаем, только когда все не-host транспорты недоступны (нет
        # аккаунт-прокси/TG_PROXY, нет CF-relay, нет IPv6, пуст free-pool). Если
        # effective_proxy всё ещё None — соединение уйдёт НАПРЯМУЮ с IP хоста.
        # По политике strict это запрещаем (не сливаем реальный адрес); low_risk-
        # чтения не трогаем — им прямой канал разрешён.
        if effective_proxy is None and not low_risk:
            from services.proxy_policy import proxy_decision as _pdec
            _has_assigned = bool(str(d.get("proxy_url") or "").strip()) or bool(d.get("proxy_id"))
            _dec = _pdec(has_proxy_url=_has_assigned, proxy_parsed_ok=False,
                         policy=_effective_proxy_policy(d),
                         enforce=bool(d.get("enforce_proxy")), low_risk=low_risk)
            if _dec == "block":
                # Только ЯВНЫЙ strict (per-owner/env) жёстко запрещает прямой выход.
                raise ProxyIsolationError(
                    "Kill-switch (strict): у аккаунта нет прокси/релея/IPv6 — прямое "
                    "соединение с IP хоста запрещено политикой strict. Назначьте прокси "
                    "аккаунту либо снимите strict (PROXY_POLICY=allow_direct)."
                )
            # Дефолт allow_direct: прямой выход РАЗРЕШЁН как последний резерв, но это
            # риск блокировок (Telegram видит IP хоста) — предупреждаем в лог. Флаг
            # для user-facing предупреждения оператору проставляет слой операции
            # (у аккаунта нет назначенного прокси).
            log.warning(
                "acc=%s connects DIRECT (host IP: нет прокси/релея/IPv6/пула) — риск "
                "блокировок. Назначьте прокси; для жёсткой изоляции — PROXY_POLICY=strict.",
                d.get("id"))

    _extra_kwargs = {}
    if local_addr is not None:
        # Только когда IPv6 реально активен — иначе вызов идентичен прежнему
        # (нулевой риск для существующего поведения/старых версий Telethon).
        _extra_kwargs["use_ipv6"] = use_ipv6
        _extra_kwargs["local_addr"] = local_addr

    _client = TelegramClient(
        StringSession(session_string),
        int(d.get("api_id") or TG_API_ID),
        d.get("api_hash") or TG_API_HASH,
        device_model=d["device_model"],
        system_version=d["system_version"],
        app_version=d["app_version"],
        lang_code=d["lang_code"],
        system_lang_code=d["system_lang_code"],
        connection_retries=1,
        request_retries=1,
        timeout=_CONNECT_TIMEOUT,
        flood_sleep_threshold=0,
        proxy=effective_proxy,
        connection=connection_cls,
        **_extra_kwargs,
    )
    try:
        _client._infragram_transport = _transport
    except Exception:
        pass
    # Сессия хранит адрес своего DC. Если семейство адреса не совпадает с
    # транспортом (IPv4-логин → свой IPv6, или IPv6 → откат на прямой IPv4),
    # telethon при connect() перекидывает сессию на DC2 со старым ключом, и
    # аккаунт с DC1/3/4/5 получает AUTH_KEY_UNREGISTERED. Переводим адрес на
    # тот же DC нужного семейства до подключения.
    try:
        from services.ipv6_egress import preserve_session_dc as _keep_dc
        if _keep_dc(_client.session, use_ipv6):
            log.debug("acc=%s: адрес DC%s переведён на %s", d.get("id"),
                      _client.session.dc_id, "IPv6" if use_ipv6 else "IPv4")
    except Exception as _e:
        log.warning("acc=%s: не удалось сохранить DC сессии: %s", d.get("id"), _e)
    # Сторож связи (services/tg_link_watchdog): молчащее подключение
    # замечается за секунды, Telethon переподключается тем же транспортом и
    # отправляет висящий запрос заново — операция получает ответ, а не
    # TimeoutError. Ставится первым, чтобы паузы темпа ниже не считались
    # «тишиной» подключения.
    try:
        from services import tg_link_watchdog as _lw
        _lw.install(_client, account_id=d.get("id"),
                    on_dead=lambda: _record_proxy_fail(
                        d, "link_dead", exc=ConnectionError("подключение молчит")))
    except Exception as _e:
        log.warning("acc=%s: сторож связи не установлен: %s", d.get("id"), _e)
    # Пауза Telegram замечается и соблюдается на каждом запросе этого клиента,
    # кто бы и зачем его ни открыл (см. _wrap_client_flood_floor).
    _wrap_client_flood_floor(_client, d.get("id"))
    # RAW-коннекторы (десятки функций _make_client(...).connect() мимо
    # connect_client) получают мьютекс сессии автоматически: одну сессию в момент
    # держит ровно один живой коннект. connect_client управляет мьютексом сам
    # (_mutex_managed=True) — его клиенты здесь не оборачиваются во избежание
    # двойного захвата. session_string тут уже расшифрован — _session_key
    # нормализует его к тому же ключу, что и у connect_client (шифр).
    if not _mutex_managed:
        _skey = _session_key(session_string, device)
        if _skey:
            _wrap_client_session_mutex(_client, _skey)
    return _client


def _connect_metric(result: str, client: Any) -> None:
    """Счётчик исходов повторного подключения (retry | recovered | failed)."""
    try:
        from services import metrics as _m
        _m.inc("infragram_tg_connect_retry_total",
               {"result": result,
                "transport": str(getattr(client, "_infragram_transport", None) or "?")})
    except Exception:
        pass


def _direct_fallback_ok(transport: str | None, policy: str) -> bool:
    """Можно ли после сбоя коннекта переподключиться НАПРЯМУЮ (host IP).

    Разрешено для безпроксёвых транспортов relay/ipv6: это лишь способы выхода для
    аккаунта БЕЗ назначенного прокси, и если способ недоступен (лежащий/
    несконфигурированный CF-релей, недоступный IPv6) — прямой стабильный host-IP
    лучше несостоявшегося коннекта. Именно так флот и работает «на реальном IP»,
    когда прокси/релей/IPv6 не заданы.

    ЗАПРЕЩЕНО для bound-прокси (сессия привязана к IP прокси — смена IP ломает
    auth key) и для strict-политики (осознанная изоляция реального адреса).
    (Публичный free-pool / транспорт 'pool' удалён.)"""
    return transport in ("relay", "ipv6") and policy != "strict"


async def mark_online(client, *, timeout: float = 10.0) -> bool:
    """Best-effort: отметить аккаунт ОНЛАЙН (UpdateStatus offline=False).

    Реальный пользователь онлайн, когда его клиент что-то делает. Действие с
    аккаунта, который Telegram видит ОФФЛАЙН, — заметный анти-спам-триггер:
    живые люди не рассылают, не инвайтят и не постят «из оффлайна». Поэтому
    боевые подключения (операции) помечают аккаунт онлайн ПЕРЕД работой.

    offline НЕ выставляем обратно: аккаунт сам «уплывёт» в оффлайн по таймауту
    Telegram, как закрывший приложение человек — это естественнее принудительного
    оффлайна сразу после действия (который сам по себе аномалия). Никогда не
    бросает и не роняет операцию — присутствие это улучшение, а не обязательство.
    """
    try:
        from telethon.tl.functions.account import UpdateStatusRequest
        await asyncio.wait_for(client(UpdateStatusRequest(offline=False)), timeout=timeout)
        return True
    except asyncio.CancelledError:
        raise
    except Exception:
        log.debug("mark_online failed")
        return False


async def connect_client(session_string: str = "", device: dict | None = None,
                         action_type: str = "op", low_risk: bool = False,
                         retry_auth_dup: bool = True, _no_share: bool = False):
    """Построить и подключить клиента с ФОЛБЭКОМ на прямое подключение.

    Корень жалобы «аккаунты без прокси не стартуют»: у безпроксёвого аккаунта
    транспорт по цепочке падает в free-pool публичных SOCKS5. Пул валидируется на
    скрейпе, но прокси умирают между циклами — и аккаунт намертво залипал на мёртвом
    прокси, коннект падал сетевой ошибкой, операция не выполнялась. Теперь: если шли
    через free-pool ('pool'), политика допускает прямой выход (allow_direct) и коннект
    упал сетевой ошибкой — один раз переподключаемся НАПРЯМУЮ (стабильный host IP).

    Прямой fallback НЕ трогает аккаунты с назначенным прокси (там смена IP ломает
    auth key) и strict-политику (там прямой выход запрещён осознанно).

    AUTH_KEY_DUPLICATED (сессия видится Telegram с двух IP одновременно) —
    ВРЕМЕННЫЙ конфликт: у свежеавторизованного аккаунта первый коннект операции
    может идти с другого IP, чем логин (на логине ещё нет account_id → IPv6/пул
    выбираются иначе), и «лишний» коннект логина/фонового цикла ещё не закрылся.
    Раньше это сразу списывало аккаунт, и оператору приходилось вручную «повторять
    инвайт». Теперь мы делаем это АВТОМАТИЧЕСКИ: короткий бэк-офф + переподключение
    — за 1–2 попытки конфликт снимается сам, и флот стартует без ручного повтора.

    Возвращает подключённого клиента или пробрасывает исходную ошибку."""
    from telethon.errors import AuthKeyDuplicatedError

    # Общее подключение аккаунта (FLEET_SHARED_SESSIONS=1): несколько операций
    # на одном аккаунте идут через ОДНО живое подключение, а не ждут друг друга
    # на мьютексе сессии. Первое подключение строит этот же путь (_no_share).
    if not _no_share:
        _h = _shared_handle(session_string, device, low_risk=low_risk,
                            action_type=action_type, retry_auth_dup=retry_auth_dup,
                            eager=False)
        if _h is not None:
            await _h.connect()
            if retry_auth_dup:
                await mark_online(_h)
            return _h

    # Пре-проверки/диагностика (readiness, membership) вызывают с
    # retry_auth_dup=False: они НЕ захватывают аккаунт, поэтому ретраить конфликт
    # бессмысленно (фоновый коннект никуда не денется), а 29с-ожидание вешает
    # HTTP-запрос до таймаута шлюза. Такие вызовы падают быстро.
    # Процессный мьютекс на сессию: одну сессию в один момент держит ровно один
    # коннект (иначе — AUTH_KEY_DUPLICATED навсегда). Ждём освобождения ограниченно;
    # не дождались → SessionBusyError (транзиентный скип), а НЕ смерть аккаунта.
    _skey = _session_key(session_string, device)
    _wait_budget = _SESSION_ACQUIRE_WAIT_S if retry_auth_dup else 0.0
    _waited = 0.0
    _yield_asked = False
    while not _try_acquire_session(_skey):
        if not _yield_asked:
            # Сессию держит только «держать в сети» — он уступает отдельному
            # подключению сразу, а не заставляет ждать (services/keep_online).
            _yield_asked = True
            if await _yield_soft_hold(_skey):
                continue
        if _waited >= _wait_budget:
            raise SessionBusyError(
                f"acc={(device or {}).get('id')}: сессия занята другим подключением "
                f"(ожидание {_wait_budget:.0f}с исчерпано) — повтор позже")
        await asyncio.sleep(min(2.5, _wait_budget - _waited) or 2.5)
        _waited += 2.5

    _backoff = _AUTH_DUP_BACKOFF if retry_auth_dup else ()
    # Повторы после сетевого сбоя — только у боевых подключений: пассивные пробы
    # (retry_auth_dup=False) обязаны падать быстро, их ждёт HTTP-запрос.
    _net_backoff = _net_retry_backoff() if retry_auth_dup else ()
    _force_direct_retry = False  # после duplicated на безпроксёвом транспорте
    _dup_attempt = 0
    _net_attempt = 0
    try:
      while True:
        client = _make_client(session_string, device, low_risk=low_risk,
                              _force_direct=_force_direct_retry, _mutex_managed=True)
        try:
            await _connect_and_track(client, device, action_type)
            _note_session_holder(_skey, client)
            _bind_session_release(client, _skey)
            if _net_attempt:
                log.info("Связь с Telegram восстановлена: %s, попытка %d/%d",
                         link_label(client, device, action_type),
                         _net_attempt + 1, len(_net_backoff) + 1)
                _connect_metric("recovered", client)
            # Боевое (захватывающее аккаунт) подключение = аккаунт сейчас будет
            # действовать, значит обязан быть ОНЛАЙН: действие из оффлайна —
            # анти-спам-триггер. Пассивные пробы (retry_auth_dup=False:
            # readiness/membership) аккаунт не захватывают — присутствие не
            # трогаем. Best-effort: не задерживает и не роняет операцию.
            if retry_auth_dup:
                await mark_online(client)
            return client
        except AuthKeyDuplicatedError:
            _transport = getattr(client, "_infragram_transport", None)
            try:
                await safe_disconnect(client)
            except Exception:
                pass
            if _dup_attempt < len(_backoff):
                _delay = _backoff[_dup_attempt]
                _dup_attempt += 1
                # Для БЕЗПРОКСЁВОГО транспорта (релей/пул/IPv6) частая причина
                # duplicated — скачущий/общий exit-IP. На ретрае уходим на прямой
                # стабильный host-IP. Bound-прокси/strict не трогаем.
                if _direct_fallback_ok(_transport, _effective_proxy_policy(device or {})):
                    _force_direct_retry = True
                log.warning(
                    "acc=%s: AUTH_KEY_DUPLICATED (сессия с двух IP, транспорт '%s') — "
                    "авто-ретрай через %.0fс%s (попытка %d/%d)",
                    (device or {}).get("id"), _transport, _delay,
                    " на прямой host-IP" if _force_direct_retry else "",
                    _dup_attempt, len(_backoff) + 1,
                )
                await asyncio.sleep(_delay)
                continue
            # Исчерпали ретраи — пробрасываем (слой операции покажет подсказку).
            raise
        except (OSError, ConnectionError, asyncio.TimeoutError) as e:
            if isinstance(e, (ProxyIsolationError, SessionBusyError)):
                raise  # изоляция bound-прокси — прямой выход недопустим
            transport = getattr(client, "_infragram_transport", None)
            policy = _effective_proxy_policy(device or {})
            if not _direct_fallback_ok(transport, policy):
                # Назначенный прокси, MTProxy, прямой выход или strict: другого
                # пути нет, но сбой сети обычно разовый (медленное рукопожатие,
                # моргнувший прокси). Повторяем ТЕМ ЖЕ транспортом с паузой —
                # адрес сессии не меняется. Раньше первая же такая ошибка
                # уходила в операцию как «связь с Telegram оборвалась».
                _where = link_label(client, device, action_type)
                try:
                    await safe_disconnect(client)
                except Exception:
                    pass
                if _net_attempt < len(_net_backoff):
                    _delay = _net_backoff[_net_attempt] * random.uniform(1.0, 1.3)
                    _net_attempt += 1
                    _record_proxy_fail(device, action_type, e)
                    _connect_metric("retry", client)
                    log.warning(
                        "Связь с Telegram: %s — %s при подключении, повтор %d/%d "
                        "через %.1fс", _where, net_error_label(e),
                        _net_attempt + 1, len(_net_backoff) + 1, _delay)
                    await asyncio.sleep(_delay)
                    continue
                _connect_metric("failed", client)
                log.warning(
                    "Связь с Telegram: %s — %s, подключиться не удалось за %d "
                    "попытк(и); ошибка уходит в операцию", _where,
                    net_error_label(e), _net_attempt + 1)
                raise
            try:
                await safe_disconnect(client)
            except Exception:
                pass
            log.warning(
                "acc=%s: транспорт '%s' недоступен (%s) — fallback на ПРЯМОЕ подключение "
                "с host-IP (allow_direct)",
                (device or {}).get("id"), transport, str(e)[:80],
            )
            # _force_direct: минуем релей/IPv6/пул — идём стабильным host-IP,
            # иначе fallback снова уткнётся в тот же нерабочий релей.
            client = _make_client(session_string, device, low_risk=low_risk,
                                  _no_pool=True, _force_direct=True, _mutex_managed=True)
            await _connect_and_track(client, device, action_type)
            _note_session_holder(_skey, client)
            _bind_session_release(client, _skey)
            # Онлайн на прямом фолбэке — так же, как на основном пути (см. выше).
            if retry_auth_dup:
                await mark_online(client)
            return client
    except BaseException:
        # НИ ОДНОГО живого клиента не вернули → освобождаем сессию сейчас
        # (успешный возврат освобождает её через обёртку disconnect).
        _release_session(_skey)
        raise


# ── Квота запросов кода входа на владельца ──────────────────────────────────
#
# Каждый send_code_request уходит от ключей приложения платформы
# (TG_API_ID/TG_API_HASH), общих для ВСЕХ владельцев. Telegram ограничивает
# ключи целиком: поток запросов кода на чужие номера (SMS-бомбинг через наш
# вход, перебор номеров, сорвавшийся скрипт) заканчивается
# API_ID_PUBLISHED_FLOOD — и вход новых аккаунтов, авторег и перелогин
# умирают у всей платформы разом. Общий лимитер HTTP этого не держит: 120
# запросов в минуту — это тысячи кодов в час с одного владельца, а авторег из
# воркера через HTTP не идёт вовсе. Поэтому квота стоит в единственной двери
# всех входов по номеру — здесь.
_SEND_CODE_WINDOW_S = 3600
_SEND_CODE_PER_OWNER = max(1, int(_os.getenv("SEND_CODE_PER_OWNER_HOUR", "60") or 60))
_send_code_log: dict[int, list[float]] = {}
_send_code_lock = threading.Lock()


class SendCodeQuotaError(ValueError):
    """Владелец исчерпал часовую квоту запросов кода входа."""


def _take_send_code_slot(owner_id: int | None, now: float | None = None) -> None:
    """Занять слот квоты или бросить SendCodeQuotaError (текст — владельцу)."""
    if owner_id is None:
        return
    now = time.monotonic() if now is None else now
    with _send_code_lock:
        stamps = [t for t in _send_code_log.get(int(owner_id), ()) if now - t < _SEND_CODE_WINDOW_S]
        if len(stamps) >= _SEND_CODE_PER_OWNER:
            wait_min = max(1, int((_SEND_CODE_WINDOW_S - (now - stamps[0])) // 60) + 1)
            _send_code_log[int(owner_id)] = stamps
            raise SendCodeQuotaError(
                f"За последний час запрошено {len(stamps)} кодов входа — это предел "
                f"({_SEND_CODE_PER_OWNER} в час). Ключи приложения общие для всей "
                f"платформы, и поток запросов кода Telegram наказывает блокировкой "
                f"входа для всех. Повторите через {wait_min} мин.")
        stamps.append(now)
        _send_code_log[int(owner_id)] = stamps


async def start_login(
    phone: str,
    proxy_url: str | None = None,
    manufacturer: str | None = None,
    app_version: str | None = None,
    owner_id: int | None = None,
) -> tuple[str, str]:
    """Начинает авторизацию по номеру телефона.

    Device fingerprint's locale is derived from the phone's own calling code
    (country_code_from_phone) so it actually matches where the number is
    from, instead of always defaulting to ru-RU. proxy_url, when given, binds
    this login (and therefore the saved account) to that proxy — callers
    doing mass/auto-registration should pass a per-registration proxy (see
    pick_registration_proxy) so numbers from different countries/batches
    don't all connect through the same IP. manufacturer/app_version pin the
    emulated device to the owner's saved "Генератор параметров" preference
    (see auto_registrar.py) instead of a fully random pick.

    Возвращает (phone_code_hash, delivery_hint) где delivery_hint — строка о способе доставки.
    """
    from telethon.errors import FloodWaitError

    if not TG_API_ID or not TG_API_HASH:
        raise ValueError(
            "TG_API_ID / TG_API_HASH не настроены. Укажите в переменных среды."
        )
    _take_send_code_slot(owner_id)
    device = generate_device_fingerprint(
        country_code_from_phone(phone), manufacturer=manufacturer, app_version=app_version
    )
    if proxy_url:
        device["proxy_url"] = proxy_url
    # Телефон в device → _make_client при фолбэке в пул залипает по нему. Так ЛОГИН
    # и будущие ОПЕРАЦИИ этого аккаунта берут ОДИН и тот же pool-прокси (один exit IP),
    # и свежеавторизованная сессия не падает в AUTH_KEY_DUPLICATED на первой операции.
    device["phone"] = phone
    # IPv6-подсеть владельца: логин выходит с того же адреса, что и будущие
    # операции этого номера (ключ адреса — номер, см. _ipv6_key). owner_id в
    # словарь не кладём: он включил бы политику прокси владельца там, где её
    # раньше не было.
    if owner_id is not None and _OWNER_IPV6_SUBNET.get(int(owner_id)):
        device["ipv6_subnet"] = _OWNER_IPV6_SUBNET[int(owner_id)]
    _pending_device[phone] = device
    client = _make_client("", device)
    try:
        try:
            await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        except (OSError, ConnectionError, asyncio.TimeoutError) as e:
            # Подсеть задана, но с неё не выйти: логин не должен из-за этого
            # падать — тот же откат на host-IP, что у операций (connect_client).
            if getattr(client, "_infragram_transport", None) != "ipv6":
                raise
            log.warning("start_login: IPv6 недоступен (%s) — логин с host-IP", str(e)[:80])
            try:
                await safe_disconnect(client)
            except Exception:
                pass
            client = _make_client("", device, _force_direct=True)
            await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        result = await asyncio.wait_for(
            client.send_code_request(phone), timeout=_CONNECT_TIMEOUT
        )
    except FloodWaitError:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в start_login")
        raise
    except Exception as e:
        log.warning("start_login failed: %s", e)
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в start_login")
        raise
    _pending[phone] = client

    # Determine where the code was sent so handlers can tell the user
    type_name = type(result.type).__name__ if result.type else ""
    if "App" in type_name:
        delivery_hint = "📱 Код отправлен в приложение Telegram"
    elif "Sms" in type_name:
        delivery_hint = "💬 Код отправлен по SMS"
    elif "Call" in type_name or "Flash" in type_name:
        delivery_hint = "📞 Код придёт звонком на номер"
    else:
        delivery_hint = "📱 Код отправлен (проверьте приложение Telegram или SMS)"

    return result.phone_code_hash, delivery_hint


# ─── Отказы Telegram при входе по номеру, человеческим языком ───
#
# Telegram отказывает своими кодами (SEND_CODE_UNAVAILABLE, AUTH_RESTART,
# PHONE_CODE_EXPIRED…), а владелец видел один общий текст «Не удалось
# повторно отправить код». Из него не следует ничего: ждать, начать заново
# или номер уже не годится — и автоповтор останавливался молча.
#
# Сопоставляем по ИМЕНИ класса и по коду ошибки, а не через import: telethon
# свои классы добавляет и переименовывает, а код в ответе остаётся прежним.
# Неизвестный отказ показываем ВМЕСТЕ с кодом — тупика не должно быть и там.
LOGIN_ERROR_RU = {
    "SENDCODEUNAVAILABLE": (
        "Telegram больше не шлёт код на этот номер: все способы доставки "
        "(приложение, SMS, звонок) уже использованы. Подождите несколько "
        "часов и начните вход заново."),
    "AUTHRESTART": (
        "Telegram просит начать вход заново — нажмите «Отправить код»."),
    "PHONECODEEXPIRED": (
        "Код устарел. Начните вход заново кнопкой «Отправить код»."),
    "PHONECODEHASHEMPTY": (
        "Сессия входа потерялась. Начните заново кнопкой «Отправить код»."),
    "PHONECODEINVALID": "Неверный код — проверьте и введите снова.",
    "PHONENUMBERINVALID": (
        "Telegram не принимает этот номер. Проверьте код страны и цифры."),
    "PHONENUMBERBANNED": (
        "Номер заблокирован в Telegram — войти им не получится."),
    "PHONENUMBERFLOOD": (
        "С этого номера код запрашивали слишком часто. Telegram закрыл "
        "выдачу кодов на несколько часов — возьмите другой номер или "
        "подождите."),
    "PHONENUMBERUNOCCUPIED": (
        "На этом номере нет аккаунта Telegram — его сначала нужно "
        "зарегистрировать."),
    "APIIDINVALID": (
        "Telegram не принял ключи приложения (TG_API_ID / TG_API_HASH) — "
        "проверьте их в настройках сервера."),
    "APIIDPUBLISHEDFLOOD": (
        "Telegram ограничил эти ключи приложения. Нужны свои TG_API_ID и "
        "TG_API_HASH."),
}


def _login_error_keys(exc) -> list[str]:
    """Ключи для словаря: из имени класса и из кода ошибки Telegram.

    Имя класса (`SendCodeUnavailableError`) первично: `message` у telethon —
    это уже ЧЕЛОВЕЧЕСКИЙ текст, причём английский, и подставлять его владельцу
    нельзя. Код ошибки оставляем вторым ключом на случай родового RPCError.
    """
    out = []
    for raw in (type(exc).__name__, str(getattr(exc, "message", "") or "")):
        key = re.sub(r"[^A-Z]", "", raw.upper()).replace("ERROR", "")
        if key:
            out.append(key)
    return out


def _login_error_code(exc) -> str:
    """Короткий код отказа для показа: 'SendCodeUnavailableError'."""
    name = type(exc).__name__
    if name in ("RPCError", "BadRequestError", "Exception"):
        raw = str(getattr(exc, "message", "") or "")
        token = re.search(r"[A-Z][A-Z_0-9]{4,}", raw)
        if token:
            return token.group(0)
    return name


def login_error_ru(exc) -> str:
    """Что случилось при входе и что делать — по-русски, владельцу как есть.

    Пустую строку не возвращаем никогда: общий текст без кода ошибки — это
    тупик, из которого владелец не может выйти сам. Английскую формулировку
    telethon наружу тоже не пускаем: владелец её не читает.
    """
    if isinstance(exc, SendCodeQuotaError):
        return str(exc)
    for key in _login_error_keys(exc):
        known = LOGIN_ERROR_RU.get(key)
        if known:
            return known
    secs = int(getattr(exc, "seconds", 0) or 0)
    if secs:
        return (f"⏳ Telegram просит подождать {secs} сек перед новым "
                f"запросом кода.")
    return (f"Telegram отказал: {_login_error_code(exc)}. Попробуйте позже "
            f"или начните вход заново кнопкой «Отправить код».")


async def resend_code(phone: str, phone_code_hash: str) -> tuple[str, str, int]:
    """Resend code via next available method (usually SMS if app was first).

    Returns (new_phone_code_hash, delivery_hint, next_timeout). next_timeout —
    сколько секунд Telegram рекомендует подождать до следующего запроса кода
    (поле timeout в ответе). 0, если Telegram его не прислал. По нему UI пейсит
    автоповтор, чтобы не упереться в FloodWait с первого же тика.
    """
    from telethon.tl.functions.auth import ResendCodeRequest
    from telethon.errors import FloodWaitError

    client = _pending.get(phone)
    if not client:
        raise ValueError("Сессия истекла — начните заново.")
    try:
        result = await asyncio.wait_for(
            client(
                ResendCodeRequest(phone_number=phone, phone_code_hash=phone_code_hash)
            ),
            timeout=_CONNECT_TIMEOUT,
        )
    except FloodWaitError:
        raise
    type_name = type(result.type).__name__ if result.type else ""
    if "Sms" in type_name:
        hint = "💬 Код отправлен по SMS"
    elif "Call" in type_name or "Flash" in type_name:
        hint = "📞 Код придёт звонком"
    elif "App" in type_name:
        hint = "📱 Код отправлен в приложение Telegram"
    else:
        hint = "💬 Код выслан повторно (SMS или звонок)"
    next_timeout = int(getattr(result, "timeout", 0) or 0)
    return result.phone_code_hash, hint, next_timeout


async def confirm_code(phone: str, code: str, phone_code_hash: str):
    """Confirm SMS/TG code. Returns client or 'need_2fa'."""
    from telethon.errors import (
        PhoneCodeInvalidError,
        PhoneCodeExpiredError,
        SessionPasswordNeededError,
    )

    client = _pending.get(phone)
    if not client:
        raise ValueError("Сессия истекла — начните заново.")
    try:
        await client.sign_in(phone, code, phone_code_hash=phone_code_hash)
        return client
    except SessionPasswordNeededError:
        return "need_2fa"
    except PhoneCodeExpiredError:
        raise ValueError(
            "Код истёк — запросите новый код через кнопку «Отправить повторно»."
        )
    except PhoneCodeInvalidError:
        raise ValueError("Неверный код — проверьте и введите снова.")


async def confirm_2fa(phone: str, password: str):
    """Complete 2FA login. Returns client."""
    from telethon.errors import PasswordHashInvalidError

    client = _pending.get(phone)
    if not client:
        raise ValueError("Сессия истекла — начните заново.")
    try:
        await client.sign_in(password=password)
    except PasswordHashInvalidError:
        raise ValueError("Неверный пароль 2FA.")
    # Пароль, которым только что вошли, уходит в info входа
    # (get_client_info_and_session) и сохраняется у аккаунта зашифрованным
    # (`upsert_tg_account(twofa_password=…)`). Раньше он не сохранялся нигде:
    # сессия умерла — аккаунт с паролем, который никто не помнит, потерян.
    _pending_device.setdefault(phone, {})["twofa_password"] = password
    return client


async def get_session_string(client) -> str:
    return client.session.save()


# ── Session Import Helpers ─────────────────────────────────────────────────────


async def import_from_session_string(session_string: str, *,
                                     device: dict | None = None,
                                     api_pair: tuple[int, str] | None = None,
                                     ) -> tuple[str, dict]:
    """Validate a Telethon StringSession and return (session_str, info).
    Raises ValueError if the session is invalid or unauthorized.
    Error messages are user-friendly and specific to the failure reason.

    `device` — устройство, с которым сессия создавалась (из `.json` продавца):
    проверочное подключение идёт уже с ним, и оно же сохраняется в аккаунт.
    Недостающие поля добираются реалистичным отпечатком. `api_pair` —
    приложение из того же `.json`, если оно есть в пуле `TG_API_POOL`.
    """
    session_string = session_string.strip()
    if not session_string or len(session_string) < 20:
        raise ValueError("Строка сессии слишком короткая.")

    # Use a realistic Android fingerprint during import validation.
    # Telethon's bare default ("PC 64bit" / version string) is a known
    # Telegram anti-abuse signal — it must never reach Telegram servers.
    device = {**generate_device_fingerprint(), **(device or {})}
    payload = dict(device)
    if api_pair:
        payload["api_id"], payload["api_hash"] = api_pair
    client = _make_client(session_string, payload)
    try:
        try:
            await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        except asyncio.TimeoutError:
            raise ValueError(
                "Таймаут подключения к Telegram. Проверьте настройки сети/прокси."
            )
        except Exception as conn_exc:
            err = str(conn_exc)
            if "AuthKeyUnregisteredError" in type(conn_exc).__name__ or "auth_key" in err.lower():
                raise ValueError(
                    "Ключ сессии не зарегистрирован в Telegram. Сессия недействительна."
                )
            raise ValueError(f"Ошибка подключения к Telegram: {err[:200]}")

        try:
            is_auth = await asyncio.wait_for(client.is_user_authorized(), timeout=15.0)
        except Exception as e:
            log.warning("import_from_session_string: is_user_authorized failed: %s", e)
            is_auth = False

        if not is_auth:
            raise ValueError("Сессия не авторизована или истекла. Требуется повторный вход.")

        try:
            me = await asyncio.wait_for(client.get_me(), timeout=_OP_TIMEOUT)
        except asyncio.TimeoutError:
            raise ValueError("Таймаут получения данных аккаунта. Повторите попытку.")
        except Exception as me_exc:
            err = str(me_exc)
            err_type = type(me_exc).__name__
            if "UserDeactivated" in err_type or "deactivated" in err.lower():
                raise ValueError("Аккаунт деактивирован (удалён) пользователем.")
            if "UserBannedInChannel" in err_type or "banned" in err.lower():
                raise ValueError("Аккаунт заблокирован Telegram.")
            if "SessionRevoked" in err_type or "revoked" in err.lower():
                raise ValueError("Сессия отозвана — аккаунт вышел на другом устройстве.")
            raise ValueError(f"Не удалось получить данные аккаунта: {err[:200]}")

        if me is None:
            raise ValueError("Сессия не вернула данные аккаунта. Возможно, аккаунт удалён.")

        info = {
            "tg_user_id": me.id,
            "phone": getattr(me, "phone", "") or f"id:{me.id}",
            "first_name": getattr(me, "first_name", "") or "",
            "username": getattr(me, "username", "") or "",
            **device,
        }
        if api_pair:
            info["api_id"] = int(api_pair[0])
        return session_string, info
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в import_from_session_string")


async def import_from_pyrogram_json(json_str: str) -> tuple[str, dict]:
    """Convert a Pyrogram JSON session to Telethon StringSession.

    Accepted JSON fields: dc_id, auth_key (base64), user_id (optional).
    Converts auth_key + dc_id to a Telethon StringSession and validates it.
    """
    import json as _json
    import struct
    import base64
    from ipaddress import IPv4Address

    try:
        data = _json.loads(json_str)
    except Exception as e:
        log.warning("import_from_pyrogram_json: json parse failed: %s", e)
        raise ValueError("Некорректный JSON. Проверьте формат.")

    dc_id = int(data.get("dc_id") or 2)
    auth_key_raw = data.get("auth_key", "")
    if not auth_key_raw:
        raise ValueError("Поле auth_key не найдено в JSON.")

    try:
        auth_key = base64.b64decode(auth_key_raw + "==")
    except Exception as e:
        log.warning("import_from_pyrogram_json: base64 decode failed: %s", e)
        raise ValueError("Не удалось декодировать auth_key (ожидается base64).")

    if len(auth_key) != 256:
        raise ValueError(f"Неверная длина auth_key: {len(auth_key)}, нужно 256 байт.")

    # Production DC server IPs
    DC_IPS: dict[int, str] = {
        1: "149.154.175.53",
        2: "149.154.167.51",
        3: "149.154.175.100",
        4: "149.154.167.91",
        5: "91.108.56.130",
    }
    ip_bytes = IPv4Address(DC_IPS.get(dc_id, DC_IPS[2])).packed
    packed = struct.pack(">B4sH256s", dc_id, ip_bytes, 443, auth_key)
    session_string = "1" + base64.urlsafe_b64encode(packed).decode()

    return await import_from_session_string(session_string)


async def import_from_session_file(
    session_bytes: bytes, filename: str = "", companion: bytes | None = None,
) -> tuple[str, dict]:
    """`.session` (Telethon или Pyrogram) + необязательный `.json` → (строка, info).

    Разбор — `services.session_files`. Из `.json` берутся устройство и языки
    (проверочное подключение идёт уже с ними), пароль 2FA и приложение, если
    оно есть в пуле `TG_API_POOL`. Чего в `.json` нет — как раньше.
    """
    from services import session_files as sf
    from services import tg_apps

    key = sf.read_session_sqlite(session_bytes)
    meta = sf.parse_session_json(companion) if companion else None
    device = dict(meta.device) if meta else {}
    want_api = (meta.api_id if meta else None) or key.api_id
    api_pair = None
    if want_api:
        api_pair = next((p for p in tg_apps.pool() if p[0] == want_api), None)
        if api_pair is None:
            log.info("import_from_session_file: приложение %s не в пуле — "
                     "используется приложение Infragram", want_api)
    session_str, info = await import_from_session_string(
        key.string_session(), device=device, api_pair=api_pair)
    if meta and meta.twofa:
        info["twofa_password"] = meta.twofa
    if meta and meta.ignored:
        info["json_ignored"] = list(meta.ignored)
    return session_str, info


def _pair_folder_twofa(pair, files: dict[str, bytes], texts: dict[str, bytes]) -> str | None:
    """Пароль 2FA из текста рядом с `.session` этой пары или None.

    `<имя>.txt` с тем же именем — всегда этого аккаунта. Остальные тексты
    папки — только если в папке одна сессия: иначе не понять, чей пароль.
    """
    import os.path as _p

    from services import twofa_hint
    sess_paths = [p for p in files if p.lower().endswith(".session")
                  and files[p] is pair.session]
    if len(sess_paths) != 1:
        return None
    stem = _p.splitext(sess_paths[0])[0]
    folder = _p.dirname(sess_paths[0])
    own = {n: b for n, b in texts.items() if _p.splitext(n)[0] == stem}
    got = twofa_hint.find_in_files(own) if own else None
    if got:
        return got
    alone = sum(1 for p in files if p.lower().endswith(".session")
                and _p.dirname(p) == folder) == 1
    if not alone:
        return None
    near = {n: b for n, b in texts.items() if _p.dirname(n) == folder}
    return twofa_hint.find_in_files(near) if near else None


async def import_session_pairs_from_zip(zip_bytes: bytes) -> dict:
    """ZIP с парами `<имя>.session` + `<имя>.json` → все аккаунты.

    Ответ как у `import_tdata_accounts_from_zip_bytes`: {"accounts",
    "errors", "found"}. Битая пара не рушит остальные. Сессия без `.json`
    импортируется со сгенерированным устройством, как одиночный `.session`.
    """
    import io
    import zipfile

    from services import session_files as sf

    _MAX_UNCOMPRESSED = 200 * 1024 * 1024
    _MAX_FILES = 5_000
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile:
        raise ValueError("Файл повреждён или не является ZIP-архивом.")
    with zf:
        members = [m for m in zf.infolist() if not m.is_dir()]
        if len(members) > _MAX_FILES:
            raise ValueError(f"Слишком много файлов в архиве (>{_MAX_FILES}).")
        if sum(m.file_size for m in members) > _MAX_UNCOMPRESSED:
            raise ValueError("Архив слишком большой в распакованном виде (>200 МБ).")
        files: dict[str, bytes] = {}
        texts: dict[str, bytes] = {}
        for m in members:
            name = m.filename.replace("\\", "/")
            if name.lower().endswith((".session", ".json")):
                files[name] = zf.read(m)
            elif (name.lower().endswith(".txt") or "." not in name.rsplit("/", 1)[-1]) \
                    and m.file_size <= 64 * 1024:
                # Текст рядом с сессией: владелец кладёт туда пароль 2FA
                # строкой «2fa: …» (services/twofa_hint.py).
                texts[name] = zf.read(m)
    pairs, orphans = sf.pair_session_files(files)
    if not pairs:
        raise ValueError("В архиве нет файлов .session.")
    errors: list[str] = [f"{n}: нет файла .session с тем же именем" for n in orphans]
    sem = asyncio.Semaphore(4)

    async def _one(pair):
        async with sem:
            try:
                session_str, info = await import_from_session_file(
                    pair.session, pair.name, pair.companion)
            except Exception as exc:
                why = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                errors.append(f"{pair.name}: {why[:180]}")
                return None
            if not info.get("twofa_password"):
                pw = _pair_folder_twofa(pair, files, texts)
                if pw:
                    info["twofa_password"] = pw
            return session_str, info

    results = await asyncio.gather(*(_one(p) for p in pairs))
    return {"accounts": [r for r in results if r], "errors": errors,
            "found": len(pairs)}


async def convert_session_file_to_string(session_bytes: bytes) -> str:
    """Convert a Telethon .session SQLite file bytes to a StringSession string.

    Unlike import_from_session_file, this does NOT connect to Telegram.
    Returns the raw StringSession string for use in batch import.
    Raises ValueError on invalid file.
    """
    import sqlite3
    import struct
    import base64
    import tempfile
    import os
    from ipaddress import IPv4Address

    tmp = tempfile.NamedTemporaryFile(suffix=".session", delete=False)
    try:
        tmp.write(session_bytes)
        tmp.flush()
        tmp.close()
        try:
            conn = sqlite3.connect(tmp.name)
            cur = conn.execute(
                "SELECT dc_id, server_address, port, auth_key FROM sessions LIMIT 1"
            )
            row = cur.fetchone()
            conn.close()
        except sqlite3.DatabaseError as e:
            raise ValueError(f"Не является .session файлом: {e}")
    finally:
        try:
            os.unlink(tmp.name)
        except Exception as e:
            log.warning("convert_session_file_to_string: cleanup tmp: %s", e)

    if not row:
        raise ValueError("Таблица sessions пустая — сессия не авторизована")
    dc_id, server_address, port, auth_key_bytes = row
    if not auth_key_bytes or len(auth_key_bytes) != 256:
        raise ValueError(
            f"Некорректный auth_key (длина: {len(auth_key_bytes) if auth_key_bytes else 0})"
        )
    try:
        ip_bytes = IPv4Address(server_address).packed
    except Exception as e:
        log.warning("convert_session_file_to_string: IPv4Address parse failed: %s", e)
        DC_IPS = {
            1: "149.154.175.53",
            2: "149.154.167.51",
            3: "149.154.175.100",
            4: "149.154.167.91",
            5: "91.108.56.130",
        }
        ip_bytes = IPv4Address(DC_IPS.get(dc_id, DC_IPS[2])).packed
    packed = struct.pack(
        ">B4sH256s", dc_id, ip_bytes, int(port or 443), bytes(auth_key_bytes)
    )
    return "1" + base64.urlsafe_b64encode(packed).decode()


def _extract_tdata_sessions_opentele(tdata_path: str) -> list[str] | None:
    """ОФФЛАЙН-извлечение Telethon StringSession из tdata через opentele.

    opentele (реальный код Telegram Desktop на Python) расшифровывает локальное
    хранилище корректно для ВСЕХ версий — именно так это делают конкуренты. Но
    его `ToTelethon` лезет в сеть и на новых telethon падает на `auth_session`.
    Поэтому используем только оффлайн-часть: грузим tdata, берём у каждого
    аккаунта готовый `authKey` (256 байт) и номер DC, и сами собираем
    StringSession v1. Никакой сети здесь нет — подключение и проверка идут
    отдельно, нашим клиентом.

    Возвращает список session-строк (главный аккаунт первым) или None, если
    opentele не установлен / tdata не грузится / аккаунтов нет.
    """
    try:
        td_module = importlib.import_module("opentele.td")
    except ImportError:
        return None
    except Exception as exc:  # поломка самого пакета — не роняем импорт
        log.warning("opentele недоступен (%s) — оффлайн-извлечение пропущено", exc)
        return None

    from services.tdata_converter import _DC_IPS, _DC_PORT, _build_string_session

    TDesktop = getattr(td_module, "TDesktop")
    try:
        td = TDesktop(tdata_path)
    except Exception as exc:
        log.warning("opentele не загрузил tdata (%s)", str(exc)[:160])
        return None

    try:
        loaded = td.isLoaded() and (td.accountsCount or 0) > 0
    except Exception:
        loaded = False
    if not loaded:
        return None

    sessions: list[str] = []
    try:
        accounts = list(td.accounts)
    except Exception:
        accounts = []
    # Главный аккаунт — первым (его и возьмёт одиночный импорт).
    try:
        main = td.mainAccount
        if main is not None and main in accounts:
            accounts = [main] + [a for a in accounts if a is not main]
    except Exception:
        pass

    for acc in accounts:
        try:
            auth = acc.authKey
            key = bytes(auth.key) if auth is not None else b""
            dc_id = int(acc.MainDcId)
        except Exception as exc:
            log.debug("opentele: пропуск аккаунта (%s)", str(exc)[:120])
            continue
        if len(key) != 256 or not (1 <= dc_id <= 5):
            continue
        # IP берём у opentele (актуальный эндпоинт), иначе — стабильный дефолт DC.
        ip = ""
        try:
            eps = acc._local.config.endpoints(acc.MainDcId)
            td_mtp = importlib.import_module("opentele.td")
            addr = td_mtp.MTP.DcOptions.Address.IPv4
            proto = td_mtp.MTP.DcOptions.Protocol.Tcp
            ip = eps[addr][proto][0].ip
        except Exception:
            ip = _DC_IPS.get(dc_id, "")
        if not ip:
            ip = _DC_IPS.get(dc_id, _DC_IPS[2])
        try:
            sessions.append(_build_string_session(dc_id, ip, _DC_PORT, key))
        except Exception as exc:
            log.debug("opentele: не собрал session (%s)", str(exc)[:120])

    return sessions or None


async def import_from_tdata(tdata_path: str, extract_dir: str | None = None,
                            ) -> tuple[str, dict]:
    """tdata → (строка сессии, info). С `extract_dir` (корень распакованного
    архива с одним аккаунтом) ещё и пароль 2FA из файла рядом — строка
    «2fa: …» (_attach_folder_twofa)."""
    session_str, info = await _import_from_tdata_core(tdata_path)
    if extract_dir:
        _attach_folder_twofa(info, tdata_path, extract_dir, [tdata_path])
    return session_str, info


async def _import_from_tdata_core(tdata_path: str) -> tuple[str, dict]:
    """Convert a TDesktop tdata directory to Telethon StringSession.

    Сначала opentele (оффлайн-извлечение authKey), затем нативный конвертер.
    """
    # ── Попытка 1: opentele, ОФФЛАЙН-извлечение ключа (без ToTelethon) ─────────
    # Раньше тут звали `td.ToTelethon(session=StringSession(), UseCurrentSession)`,
    # и на проде это падало с `UnboundLocalError: auth_session`: внутри opentele
    # ветка UseCurrentSession присваивает auth_session ТОЛЬКО когда session — это
    # str или None; мы же передавали объект StringSession(), и переменная
    # оставалась неинициализированной. Любой tdata уходил в нативный fallback.
    #
    # Поэтому берём у opentele только то, что он делает НАДЁЖНО и ОФФЛАЙН:
    # расшифровку локального хранилища и готовый authKey + номер DC по каждому
    # аккаунту. StringSession собираем сами, а подключаемся своим клиентом (с
    # прокси и device-fingerprint) — как во всех остальных способах импорта.
    # Разбор и расшифровка tdata — синхронный CPU и файловый ввод. На цикле
    # событий он останавливал весь процесс (бот, мини-апп, операции) на время
    # разбора каждой папки — в архиве их десятки. В поток.
    opentele_sessions = await asyncio.to_thread(
        _extract_tdata_sessions_opentele, tdata_path)
    if opentele_sessions:
        last_err = ""
        for session_str in opentele_sessions:
            res, reason = await _verify_tdata_session(session_str)
            if res is not None:
                return res
            last_err = reason or last_err
        # opentele извлёк ключи, но ни один не подключился — не молчим, но и не
        # обрываем: вдруг нативный путь договорится (иной device/endpoint).
        log.warning("import_from_tdata: opentele-ключи не авторизовались (%s)",
                    last_err[:160])

    # ── Попытка 2: нативный конвертер (pycryptodome) ──────────────────────────
    from services.tdata_converter import convert_tdata, check_pycryptodome

    if not check_pycryptodome():
        raise ImportError(
            "Конвертация tdata недоступна: ни opentele, ни pycryptodome не установлены.\n"
            "Используйте String Session или .session файл."
        )

    try:
        sessions = await asyncio.to_thread(convert_tdata, tdata_path)
    except Exception as e:
        raise ValueError(f"Ошибка конвертации tdata: {e}")

    if not sessions:
        raise ValueError(
            "tdata конвертирован, но аккаунты не найдены. "
            "Возможно tdata защищён паролем или использует нестандартный формат. "
            "Попробуйте импорт через String Session."
        )

    # Берём первую сессию и проверяем через Telegram
    session_str = sessions[0]["session_str"]

    # Use a realistic Android fingerprint — same reason as import_from_session_string.
    device = generate_device_fingerprint()
    client = _make_client(session_str, device)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        me = await asyncio.wait_for(client.get_me(), timeout=_OP_TIMEOUT)
        if me is None:
            raise ValueError(
                "Сессия из tdata не авторизована в Telegram. "
                "Возможно, tdata устарел или аккаунт был переавторизован."
            )
        session_str = client.session.save()
        info = {
            "tg_user_id": me.id,
            "phone": getattr(me, "phone", "") or f"id:{me.id}",
            "first_name": getattr(me, "first_name", "") or "",
            "username": getattr(me, "username", "") or "",
            **device,
        }
        return session_str, info
    except asyncio.TimeoutError:
        raise ValueError(
            "Таймаут подключения через tdata. "
            "Проверьте подключение к Telegram или используйте String Session."
        )
    except Exception as e:
        err = str(e)
        if "AUTH_KEY" in err or "SESSION_REVOKED" in err:
            raise ValueError(
                "Ключ сессии из tdata недействителен — аккаунт был переавторизован или сессия отозвана. "
                "Экспортируйте свежий tdata или используйте String Session."
            )
        raise ValueError(f"Ошибка при подключении через tdata: {err[:200]}")
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой отключения в import_from_tdata")


def _find_tdata_root(extract_dir: str) -> str | None:
    """Найти ПЕРВЫЙ корень tdata (папку с key_datas). Для мультиаккаунта —
    _find_all_tdata_roots."""
    roots = _find_all_tdata_roots(extract_dir)
    return roots[0] if roots else None


def _find_all_tdata_roots(extract_dir: str) -> list[str]:
    """Найти ВСЕ корни tdata (папки с файлом key_datas) в распакованном архиве.

    Архив флота несёт десятки аккаунтов, по папке на каждый
    (`<phone>__<hash>/tdata/key_datas`). Прежний поиск возвращал ОДНУ папку —
    импортировался один аккаунт из двадцати, а если первая папка оказывалась
    битой, падал весь импорт. Собираем все корни и глубже в найденный tdata не
    спускаемся (его подпапки — не отдельные аккаунты)."""
    import os
    roots: list[str] = []
    for root, dirs, files in os.walk(extract_dir):
        if any(f == "key_datas" or f.startswith("key_datas") for f in files):
            roots.append(root)
            dirs.clear()
            continue
        depth = root[len(extract_dir):].count(os.sep)
        if depth >= 6:
            dirs.clear()
    return roots


async def _verify_tdata_session(session_str: str) -> tuple[tuple[str, dict] | None, str]:
    """Проверить одну сессию из tdata через Telegram → (session,info) или причина.

    Вынесено ради параллельной проверки десятков аккаунтов разом: последовательно
    20 коннектов не уложились бы в таймаут импорта."""
    device = generate_device_fingerprint()
    client = _make_client(session_str, device)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        me = await asyncio.wait_for(client.get_me(), timeout=_OP_TIMEOUT)
        if me is None:
            return None, "сессия не авторизована (аккаунт переавторизован или отозван)"
        info = {
            "tg_user_id": me.id,
            "phone": getattr(me, "phone", "") or f"id:{me.id}",
            "first_name": getattr(me, "first_name", "") or "",
            "username": getattr(me, "username", "") or "",
            **device,
        }
        return (client.session.save(), info), ""
    except asyncio.TimeoutError:
        return None, "таймаут подключения к Telegram"
    except Exception as e:
        err = str(e)
        if "AUTH_KEY" in err or "SESSION_REVOKED" in err:
            return None, "ключ сессии недействителен (переавторизован/отозван)"
        return None, err[:120]
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "verify tdata session disconnect")


def _attach_folder_twofa(info: dict, root: str, extract_dir: str, roots: list[str]) -> None:
    """Пароль 2FA из файла в папке ЭТОГО аккаунта → info["twofa_password"].

    Владелец кладёт пароль строкой «2fa: …» рядом с tdata; без него автозащита
    не заведёт запасной ключ (services/twofa_hint.py). Не бросает и пароль
    никуда, кроме info, не пишет.
    """
    if not isinstance(info, dict) or info.get("twofa_password"):
        return
    try:
        from services import twofa_hint
        pw = twofa_hint.find_for_tdata(root, extract_dir, roots)
    except Exception:
        log_exc_swallow(log, "_attach_folder_twofa")
        return
    if pw:
        info["twofa_password"] = pw


async def import_tdata_accounts_from_zip_bytes(zip_bytes: bytes) -> dict:
    """ZIP с ОДНОЙ или МНОГИМИ папками tdata → ВСЕ найденные аккаунты.

    Возвращает {"accounts": [(session_str, info), ...], "errors": [str, ...],
    "found": int}. Битая папка или мёртвая сессия НЕ рушит остальные — это
    главное отличие от одиночного импорта: архив на 20 аккаунтов не должен
    проваливаться целиком из-за одной плохой папки. Бросает ValueError только
    на нечитаемом архиве или полном отсутствии папок tdata.
    """
    import shutil
    import tempfile
    import zipfile

    _MAX_UNCOMPRESSED = 400 * 1024 * 1024  # 400 MB — партия аккаунтов крупнее
    _MAX_FILES = 50_000

    # RAR/7z распаковать нечем (на проде нет ни unrar, ни rarfile, ни py7zr), а
    # zipfile на них даёт невнятное «повреждён ZIP». Определяем по сигнатуре и
    # говорим прямо: перепакуйте в ZIP. RAR4 = "Rar!\x1a\x07\x00", RAR5 добавляет
    # \x01, 7z = "7z\xbc\xaf\x27\x1c".
    head = bytes(zip_bytes[:8])
    if head.startswith(b"Rar!\x1a\x07"):
        raise ValueError(
            "Это RAR-архив — он пока не поддерживается. Распакуйте его и "
            "перепакуйте папки tdata в ZIP (правый клик → «Отправить → "
            "Сжатая ZIP-папка»).")
    if head.startswith(b"7z\xbc\xaf\x27\x1c"):
        raise ValueError(
            "Это 7z-архив — он пока не поддерживается. Перепакуйте папки tdata "
            "в ZIP.")

    tmp_dir = tempfile.mkdtemp(prefix="tdata_web_")
    zip_path = _os.path.join(tmp_dir, "tdata.zip")
    extract_dir = _os.path.join(tmp_dir, "extracted")
    _os.makedirs(extract_dir, exist_ok=True)
    def _unpack() -> list[str]:
        # Запись, проверка и распаковка архива до 400 МБ — синхронный ввод-вывод
        # и CPU. На цикле событий это секунды простоя всего процесса — в поток.
        with open(zip_path, "wb") as f:
            f.write(zip_bytes)
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                members = zf.infolist()
                if len(members) > _MAX_FILES:
                    raise ValueError(f"Слишком много файлов в архиве (>{_MAX_FILES}).")
                if sum(i.file_size for i in members) > _MAX_UNCOMPRESSED:
                    raise ValueError("Архив слишком большой в распакованном виде (>400 МБ).")
                for member in members:
                    fname = member.filename.replace("\\", "/")
                    if _os.path.isabs(fname) or ".." in fname.split("/"):
                        raise ValueError("Подозрительные пути в архиве (path traversal). Отклонено.")
                zf.extractall(extract_dir)
        except zipfile.BadZipFile:
            raise ValueError("Файл повреждён или не является ZIP-архивом.")
        return _find_all_tdata_roots(extract_dir)

    try:
        roots = await asyncio.to_thread(_unpack)
        if not roots:
            raise ValueError("Папка tdata (с файлом key_datas) не найдена в архиве.")

        errors: list[str] = []
        # Не вызываем здесь напрямую best-effort convert_tdata. Полный импортёр
        # сначала использует opentele-tg для актуальной структуры Telegram
        # Desktop и только затем переходит к встроенному fallback.
        sem = asyncio.Semaphore(4)

        async def _convert(root: str):
            label = _os.path.basename(_os.path.dirname(root)) or _os.path.basename(root)
            async with sem:
                try:
                    session_str, info = await import_from_tdata(root)
                except Exception as exc:
                    errors.append(f"{label}: {str(exc)[:180]}")
                    return None
                _attach_folder_twofa(info, root, extract_dir, roots)
                return session_str, info

        results = await asyncio.gather(*(_convert(root) for root in roots))
        accounts = [r for r in results if r]
        return {"accounts": accounts, "errors": errors, "found": len(roots)}
    finally:
        try:
            await asyncio.to_thread(shutil.rmtree, tmp_dir, True)
        except Exception:
            log_exc_swallow(log, "import_tdata_accounts_from_zip_bytes cleanup")


async def import_tdata_from_zip_bytes(zip_bytes: bytes) -> tuple[str, dict]:
    """Совместимость: ZIP папки tdata → ПЕРВЫЙ аккаунт (session_str, info).

    Мультиаккаунтный путь — import_tdata_accounts_from_zip_bytes. Эта обёртка
    оставлена для вызовов, которым нужен один аккаунт.
    """
    res = await import_tdata_accounts_from_zip_bytes(zip_bytes)
    accounts = res.get("accounts") or []
    if not accounts:
        reason = "; ".join(res.get("errors", [])[:2]) or "аккаунты не найдены"
        raise ValueError(f"Не удалось импортировать аккаунты из tdata: {reason}")
    return accounts[0]


async def get_client_info_and_session(phone: str) -> tuple[str, dict]:
    """Get session string + user info from a pending login. Call after confirm_code/confirm_2fa."""
    client = _pending.get(phone)
    if not client:
        raise ValueError("Сессия не найдена — начните авторизацию заново.")
    session_str = client.session.save()
    me = await client.get_me()
    info = {
        "tg_user_id": me.id,
        "phone": me.phone or phone,
        "first_name": me.first_name or "",
        "username": me.username or "",
        **_pending_device.get(phone, {}),
    }
    return session_str, info


async def cleanup_pending(phone: str) -> None:
    _pending_device.pop(phone, None)
    client = _pending.pop(phone, None)
    if client:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в cleanup_pending")


# ── QR Login ──────────────────────────────────────────────────────────────────


async def start_qr_login(user_id: int) -> bytes:
    """Start QR code login. Returns PNG image bytes.

    Keeps a connected client in _pending_qr[user_id].
    Call wait_qr_login() in a background task to detect scan.
    """
    import io
    import qrcode

    await cleanup_qr_pending(user_id)
    await _reap_stale_qr_logins()

    device = generate_device_fingerprint()
    client = _make_client("", device)
    # Всё, что между connect() и записью в _pending_qr, обязано быть под
    # защитой: до записи на клиента НЕТ НИ ОДНОЙ ссылки, и отключить его потом
    # некому. Живой коннект к Telegram остаётся висеть навсегда.
    #
    # Сорваться здесь — обычное дело: qr_login() отдаёт FloodWait, а оба
    # вызывающих оборачивают start_qr_login во внешний таймаут (мини-апп — в 40с),
    # то есть приходит ещё и CancelledError. Поэтому ловим BaseException.
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        # Потолок: `qr_login()` только СОЗДАЁТ ссылку, ждать сканирования будет
        # `qr.wait()` у вызывающего. Без потолка мёртвый сокет оставлял бы
        # владельца перед экраном без QR и без ошибки.
        qr = await asyncio.wait_for(client.qr_login(), timeout=_OP_TIMEOUT)
        img = qrcode.make(qr.url)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
    except BaseException:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "start_qr_login: disconnect после сбоя")
        raise

    # Записываем ТОЛЬКО собранное целиком — иначе в словаре оказался бы клиент
    # без пригодного QR, и пользователь ждал бы сканирования несуществующего кода.
    _pending_qr[user_id] = (client, qr, device, time.time())
    return buf.getvalue()


async def _reap_stale_qr_logins() -> None:
    """Отключить QR-входы, которые никто не довёл до конца.

    Пользователь открывает QR и уходит — клиент остаётся подключённым к Telegram
    в _pending_qr навсегда: сборщика не было, а cleanup_qr_pending вызывается
    только по новому входу ТОГО ЖЕ пользователя. Сам QR живёт около минуты,
    ждать дольше нечего.
    """
    now = time.time()
    stale = [uid for uid, entry in list(_pending_qr.items())
             if now - (entry[3] if len(entry) > 3 else now) > _QR_PENDING_TTL_S]
    for uid in stale:
        log.info("QR-вход uid=%s заброшен — отключаем клиент", uid)
        await cleanup_qr_pending(uid)


async def wait_qr_login(user_id: int, timeout: float = 120.0) -> tuple[str, dict]:
    """Block until user scans QR code or timeout. Returns (session_str, info).

    Raises asyncio.TimeoutError if not scanned in time.
    Raises SessionPasswordNeededError if account requires 2FA.
    """
    from telethon.errors import SessionPasswordNeededError

    entry = _pending_qr.get(user_id)
    if not entry:
        raise ValueError("QR сессия не найдена — начните заново.")
    client, qr, device = entry[0], entry[1], entry[2]
    try:
        await asyncio.wait_for(qr.wait(), timeout=timeout)
    except SessionPasswordNeededError:
        # Caller must handle 2FA separately; client stays in _pending_qr
        raise

    me = await client.get_me()
    session_str = client.session.save()
    info = {
        "tg_user_id": me.id,
        "phone": getattr(me, "phone", "") or f"id:{me.id}",
        "first_name": getattr(me, "first_name", "") or "",
        "username": getattr(me, "username", "") or "",
        **device,
    }
    return session_str, info


async def confirm_qr_2fa(user_id: int, password: str) -> tuple[str, dict]:
    """Finish QR login that required 2FA. Returns (session_str, info)."""
    from telethon.errors import PasswordHashInvalidError

    entry = _pending_qr.get(user_id)
    if not entry:
        raise ValueError("QR сессия не найдена — начните заново.")
    client, device = entry[0], entry[2]
    try:
        await client.sign_in(password=password)
    except PasswordHashInvalidError:
        raise ValueError("Неверный пароль 2FA.")

    me = await client.get_me()
    session_str = client.session.save()
    info = {
        "tg_user_id": me.id,
        "phone": getattr(me, "phone", "") or f"id:{me.id}",
        "first_name": getattr(me, "first_name", "") or "",
        "username": getattr(me, "username", "") or "",
        **device,
        # Сохраняется у аккаунта зашифрованным (см. confirm_2fa).
        "twofa_password": password,
    }
    return session_str, info


async def cleanup_qr_pending(user_id: int) -> None:
    entry = _pending_qr.pop(user_id, None)
    if entry:
        client, *_ = entry
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в cleanup_qr_pending")


async def get_account_info(session_string: str, _acc: dict | None = None) -> dict:
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        me = await asyncio.wait_for(client.get_me(), timeout=_OP_TIMEOUT)
        return {
            "tg_user_id": me.id,
            "phone": me.phone or "",
            "first_name": me.first_name or "",
            "username": me.username or "",
        }
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в get_account_info")


async def get_dialogs(
    session_string: str, limit: int | None = 50, offset: int = 0, _acc: dict | None = None,
    raise_on_failure: bool = False,
) -> list[dict]:
    """Каналы и группы аккаунта с поддержкой пагинации.

    ``raise_on_failure=True`` — сбой подключения поднимается как
    `DialogsUnavailableError` с русским текстом, а не превращается в пустой
    список. Так делают экраны, которые показывают результат ВЛАДЕЛЬЦУ: иначе
    «⏳ Загружаю список каналов…» сменяется на «📭 Каналов и групп не найдено»
    и при мёртвом прокси, и при занятой сессии, и при обрыве сети. Владелец
    читает это как «аккаунт пустой» и идёт проверять не то.

    По умолчанию False — прежнее поведение для массовых исполнителей, которые
    на пустом списке просто пропускают аккаунт. Пустой список при УСПЕШНОМ
    обходе диалогов остаётся пустым списком в обоих режимах.
    """
    if not session_string:
        log.warning("get_dialogs: session_str отсутствует — сессия недоступна")
        if raise_on_failure:
            raise DialogsUnavailableError(
                "Сессия аккаунта недоступна — переимпортируйте аккаунт.")
        return []
    from telethon.tl.types import Channel, Chat

    client = _make_client(session_string, _acc)
    try:
        await _connect_and_track(client, _acc, "dialogs")
        from services.dialog_walk import DialogWalk
        dialogs = []
        _walk = DialogWalk(client, where="get_dialogs",
                           limit=limit, offset_id=offset)
        async for dialog in _walk:
            try:
                entity = dialog.entity
            except Exception as e:
                log.debug("get_dialogs: dialog.entity error: %s", e)
                continue
            if isinstance(entity, (Channel, Chat)):
                # Права аккаунта в этом канале/группе — чтобы отличать «мою
                # инфраструктуру» (создатель/админ) от чужих подписок (участник).
                _is_creator = bool(getattr(entity, "creator", False))
                _admin_rights = getattr(entity, "admin_rights", None)
                dialogs.append(
                    {
                        "id": entity.id,
                        "title": entity.title,
                        "type": (
                            "channel"
                            if isinstance(entity, Channel)
                            and getattr(entity, "broadcast", False)
                            else "megagroup"
                            if isinstance(entity, Channel)
                            and getattr(entity, "megagroup", False)
                            else "supergroup"
                            if isinstance(entity, Channel)
                            else "group"
                        ),
                        "members": getattr(entity, "participants_count", 0) or 0,
                        "username": getattr(entity, "username", "") or "",
                        "access_hash": getattr(entity, "access_hash", 0) or 0,
                        "is_creator": _is_creator,
                        "is_admin": _is_creator or _admin_rights is not None,
                    }
                )
        # Обход упал, не отдав ни одного диалога: это «не знаем», а не
        # «каналов нет» — исходная ошибка уходит в разбор ниже (мёртвая
        # сессия / сеть / тайм-аут).
        _walk.raise_if_nothing()
        return dialogs
    except asyncio.TimeoutError:
        _record_proxy_fail(_acc, "dialogs")
        log.warning("get_dialogs: connect timeout — proxy may be dead")
        if raise_on_failure:
            raise DialogsUnavailableError(
                "Не удалось подключиться к Telegram: истекло время ожидания. "
                "Проверьте прокси аккаунта.") from None
        return []
    except (OSError, ConnectionError) as e:
        _record_proxy_fail(_acc, "dialogs")
        log.warning("get_dialogs: network error (proxy?): %s", e)
        if raise_on_failure:
            if isinstance(e, SessionBusyError):
                raise DialogsUnavailableError(
                    "Аккаунт сейчас занят другой задачей — "
                    "повторите через минуту.") from None
            raise DialogsUnavailableError(
                "Не удалось подключиться к Telegram — проблема с сетью или "
                "прокси аккаунта.") from None
        return []
    except Exception as e:
        from telethon.errors import (
            AuthKeyUnregisteredError,
            SessionRevokedError,
            UserDeactivatedBanError,
            UserDeactivatedError,
        )
        if isinstance(
            e,
            (AuthKeyUnregisteredError, SessionRevokedError,
             UserDeactivatedBanError, UserDeactivatedError),
        ) or is_dead_session_error(str(e)):
            log.warning(
                "get_dialogs: dead session acc=%s — %s",
                (_acc or {}).get("id", "?"),
                type(e).__name__,
            )
            raise  # re-raise so callers can mark account as session_expired
        log.exception("get_dialogs error: %s", e)
        if raise_on_failure:
            raise
        return []
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в get_dialogs")


def _pick_free_filter_id(used_ids) -> int:
    """Свободный id папки в клиенте (2..255; 0/1 — All/Archive, зарезервированы).

    Чистая функция — единственная часть создания папки, которую можно проверить
    без Telegram. Возвращает наименьший свободный id; если все заняты — 0
    (сигнал «места нет», исполнитель отдаёт понятную ошибку).
    """
    used = set()
    for i in used_ids or []:
        try:
            used.add(int(i))
        except (TypeError, ValueError):
            continue
    for candidate in range(2, 256):
        if candidate not in used:
            return candidate
    return 0


async def create_shared_folder_link(
    session_string: str, title: str, chat_ids: list[int],
    _acc: dict | None = None, existing_filter_id: int | None = None,
) -> dict:
    """Создать общую папку из указанных чатов и экспортировать chatlist-ссылку.

    Возвращает {ok, invite_link, slug, filter_id, error, error_kind} и, при
    FloodWait, ещё flood_wait с длительностью паузы в секундах. error_kind:
    'premium' — нужна Telegram Premium на аккаунте (Telegram требует Premium для
    ШАРИНГА папок), 'auth' — сессия мертва, 'flood' — FloodWait, 'peer' — чат
    недоступен аккаунту, 'other' — прочее.

    ВНИМАНИЕ: сетевые типы Telethon (DialogFilterChatlist, chatlists.*) зависят
    от слоя API и здесь НЕ покрыты юнит-тестами — заглушка пула их не связывает.
    Требует проверки на живом флоте (см. CLAUDE.md про e2e). Логика вокруг
    (выбор filter_id, классификация ошибок) чистая и проверяется.
    """
    from telethon import functions, types
    from telethon.errors import FloodWaitError

    if not chat_ids:
        return {"ok": False, "error": "пустой набор чатов", "error_kind": "other"}

    client = _make_client(session_string, _acc)
    # filter_id созданной папки — чтобы вернуть его ДАЖЕ ПРИ СБОЕ.
    #
    # Папка создаётся шагом 3, а ссылка экспортируется шагом 4, и самый частый
    # отказ продукта приходится ровно на шаг 4: Telegram требует Premium именно
    # для ШАРИНГА папки. Раньше при таком отказе filter_id терялся, и повтор
    # операции брал следующий свободный номер — у владельца рядом вставала
    # вторая такая же папка, потом третья. Папок у аккаунта конечное число, а
    # осиротевшие он не видит и отозвать не может. Возвращаем номер наружу,
    # чтобы повтор переиспользовал ту же папку (`existing_filter_id`).
    _created: dict = {"filter_id": None}
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)

        async def _work():
            # 1) input-peer для каждого чата; недоступные — отсеиваем с причиной,
            #    а не роняем весь экспорт.
            peers = []
            skipped = 0
            for cid in chat_ids:
                try:
                    peers.append(await asyncio.wait_for(client.get_input_entity(int(cid)), timeout=_OP_TIMEOUT))
                except Exception:
                    skipped += 1
            if not peers:
                return {"ok": False, "error": "ни один чат недоступен аккаунту",
                        "error_kind": "peer"}

            # 2) свободный filter_id (или переиспользуем папку той же связки).
            fid = int(existing_filter_id) if existing_filter_id else 0
            if not fid:
                try:
                    existing = await asyncio.wait_for(
                        client(functions.messages.GetDialogFiltersRequest()),
                        timeout=_OP_TIMEOUT)
                    used = [getattr(f, "id", 0)
                            for f in getattr(existing, "filters", existing) or []]
                except Exception:
                    used = []
                fid = _pick_free_filter_id(used)
            if not fid:
                return {"ok": False,
                        "error": "в аккаунте не осталось свободных папок",
                        "error_kind": "other"}

            # 3) создаём/обновляем папку как chatlist (шаринг-совместимую).
            #    title в новых слоях — TextWithEntities, в старых — str; пробуем
            #    богатый тип, при рассинхроне слоя падаем на строку.
            try:
                _title_obj = types.TextWithEntities(text=title, entities=[])
            except Exception:
                _title_obj = title
            try:
                await asyncio.wait_for(client(functions.messages.UpdateDialogFilterRequest(
                    id=fid,
                    filter=types.DialogFilterChatlist(
                        id=fid, title=_title_obj,
                        pinned_peers=[], include_peers=peers, emoticon=None))), timeout=_OP_TIMEOUT)
            except TypeError:
                # Старый слой: DialogFilterChatlist со строковым title.
                await asyncio.wait_for(client(functions.messages.UpdateDialogFilterRequest(
                    id=fid,
                    filter=types.DialogFilterChatlist(
                        id=fid, title=title,
                        pinned_peers=[], include_peers=peers, emoticon=None))), timeout=_OP_TIMEOUT)

            _created["filter_id"] = fid

            # 4) экспорт ссылки-приглашения к папке.
            res = await asyncio.wait_for(client(functions.chatlists.ExportChatlistInviteRequest(
                chatlist=types.InputChatlistDialogFilter(filter_id=fid),
                title=title, peers=peers)), timeout=_OP_TIMEOUT)
            link = getattr(getattr(res, "invite", None), "url", "") or ""
            slug = link.rstrip("/").split("/")[-1] if link else ""
            return {"ok": bool(link), "invite_link": link, "slug": slug,
                    "filter_id": fid, "skipped_peers": skipped,
                    "error": None if link else "Telegram не вернул ссылку",
                    "error_kind": None if link else "other"}

        return await asyncio.wait_for(_work(), timeout=_OP_TIMEOUT)
    except FloodWaitError as e:
        # flood_wait числом, а не только внутри текста: без него вызывающий
        # исполнитель не мог записать назначенную паузу в flood_engine, и
        # аккаунт выглядел отдохнувшим для следующей операции.
        return {"ok": False, "error": f"FloodWait {getattr(e,'seconds','?')}с",
                "error_kind": "flood", "filter_id": _created["filter_id"],
                "flood_wait": int(getattr(e, "seconds", 0) or 0)}
    except Exception as e:
        low = str(e).lower()
        if "premium" in low or "chatlists.chatlist_invites" in low or "user_premium" in low:
            kind = "premium"
        elif any(x in low for x in ("auth", "unauthorized", "key is not registered")):
            kind = "auth"
        else:
            kind = "other"
        return {"ok": False, "error": str(e)[:200], "error_kind": kind,
                "filter_id": _created["filter_id"]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "create_shared_folder_link: disconnect")


# Сколько диалогов читаем при скане своих каналов. У рабочего аккаунта
# диалоги — это не только каналы: каждая личная переписка тоже диалог, так что
# лимит упирается быстро. Поэтому результат скана честно помечается как
# обрезанный: по нему НЕЛЬЗЯ считать, что чего-то нет (см. truncated ниже и
# database.db.upsert_managed_channels).
_OWNED_SCAN_DIALOG_LIMIT = 300


def scan_was_truncated(seen_dialogs: int | None) -> bool:
    """Упёрся ли скан в лимит диалогов — то есть список заведомо неполный.

    Неизвестность (None, мусор) считается обрывом: по такому списку удалять
    нельзя, а лишняя осторожность стоит только того, что стейл-строка проживёт
    до следующего полного скана.
    """
    if seen_dialogs is None:
        return True
    try:
        return int(seen_dialogs) >= _OWNED_SCAN_DIALOG_LIMIT
    except (TypeError, ValueError):
        return True


async def scan_owned_assets(session_string: str, _acc: dict | None = None) -> dict:
    """Scan account for channels/groups where it's admin or creator.

    Returns {'channels': [...], 'groups': [...], 'error': str|None,
             'truncated': bool}
    Each item: {id, title, username, members, is_creator, access_hash}

    truncated=True значит «список оборван, отсутствие канала ничего не
    доказывает». Вызывающий обязан это учитывать, прежде чем удалять по
    результату скана что-либо из базы.
    """
    from telethon.tl.types import Channel

    client = _make_client(session_string, _acc)
    channels: list[dict] = []
    groups: list[dict] = []
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)

        async def _collect():
            from telethon.errors import ChannelPrivateError, ChatAdminRequiredError

            _ch, _gr = [], []
            # Сбой загрузки пачки обход прекращает (повтор того же запроса
            # крутился бесконечно — см. services/dialog_walk.py); уже
            # собранное сохраняется, а список помечается неполным.
            from services.dialog_walk import DialogWalk
            _walk = DialogWalk(client, where="scan_owned_assets",
                               limit=_OWNED_SCAN_DIALOG_LIMIT)
            async for dialog in _walk:
                try:
                    entity = dialog.entity
                except (ChannelPrivateError, ChatAdminRequiredError):
                    continue
                except Exception as e:
                    log.debug("scan_owned_assets: dialog.entity error: %s", e)
                    continue
                if isinstance(entity, Channel):
                    is_creator = getattr(entity, "creator", False)
                    admin_rights = getattr(entity, "admin_rights", None)
                    if not (is_creator or admin_rights is not None):
                        continue
                    is_broadcast = getattr(entity, "broadcast", False)
                    item = {
                        "id": entity.id,
                        "title": entity.title or "",
                        "username": getattr(entity, "username", "") or "",
                        "members": getattr(entity, "participants_count", 0) or 0,
                        "is_creator": is_creator,
                        # Сюда попадают только создатель/админ → инфраструктура наша.
                        "is_admin": True,
                        "type": "channel" if is_broadcast else (
                            "megagroup" if getattr(entity, "megagroup", False) else "supergroup"
                        ),
                        "access_hash": getattr(entity, "access_hash", 0) or 0,
                    }
                    if is_broadcast:
                        _ch.append(item)
                    else:
                        _gr.append(item)
            _walk.raise_if_nothing()
            return _ch, _gr, _walk.seen, _walk.aborted

        channels, groups, seen, aborted = await asyncio.wait_for(
            _collect(), timeout=_OP_TIMEOUT)
        # Оборванный обход — неполный список: по нему нельзя решать, что
        # канала у аккаунта больше нет.
        return {"channels": channels, "groups": groups, "error": None,
                "truncated": aborted or scan_was_truncated(seen)}
    except Exception as e:
        err_str = str(e)
        err_low = err_str.lower()
        _is_session = any(
            x in err_low
            for x in (
                "auth",
                "authkey",
                "unauthorized",
                "key is not registered",
                "registered in the system",
                "auth_key",
            )
        )
        if _is_session:
            log.warning("scan_owned_assets session dead: %s", e)
        else:
            log.exception("scan_owned_assets error: %s", e)
        # Скан не состоялся — про каналы аккаунта мы не знаем НИЧЕГО.
        return {"channels": [], "groups": [], "error": err_str[:200],
                "truncated": True}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в _collect")


class PeerUnresolvedError(ValueError):
    """Аккаунт не может адресовать пользователя по голому Telegram ID.

    Telegram принимает сообщение только для InputPeerUser(id, access_hash), а
    access_hash выдаётся КАЖДОМУ аккаунту свой — когда аккаунт «видел»
    человека (диалог, контакт, общий чат). StringSession кэш сущностей между
    подключениями не хранит, поэтому без прогрева голый ID не резолвится
    даже у аккаунта, который с этим человеком переписывался.
    Наследник ValueError — прежние `except ValueError` ловят его как раньше.
    """


PEER_UNRESOLVED_TEXT = (
    "нет доступа по ID: этот аккаунт не знает пользователя (нет @username, "
    "общих чатов, переписки и контакта) — Telegram не даёт написать по голому ID"
)

# Сколько последних диалогов прогревать в поиске access_hash. Больше — дольше
# и дороже по запросам; 300 покрывает живую переписку аккаунта.
_RESOLVE_DIALOGS_LIMIT = 300


def numeric_peer(target: Any) -> int | None:
    """ID из цели отправки: int или строка цифр (с необязательным '@' и '-')."""
    if isinstance(target, bool):
        return None
    if isinstance(target, int):
        return target
    if isinstance(target, str):
        s = target.strip().lstrip("@")
        if s.lstrip("-").isdigit():
            return int(s)
    return None


async def resolve_user_peer(client: Any, peer_id: int,
                            access_hash: int | None = None,
                            deep: dict | None = None) -> Any:
    """Разрешить числовой Telegram ID в InputPeer, от дешёвого к дорогому.

    1. Кэш сессии (`get_input_entity`) — без запросов.
    2. Известный нам access_hash (сохранён синком контактов) — проверяем его
       одним `users.GetUsers`: хэш принадлежит аккаунту, который его получил,
       и с чужим аккаунтом не работает.
    3. Прогрев последних диалогов — человек, с которым аккаунт переписывался.
    4. Прогрев адресной книги — человек в контактах аккаунта.
       (Между 2 и 3 — один дешёвый запрос без ключа, access_hash=0.)
    5. Только с `deep` (адресная работа по ОДНОМУ человеку, не рассылка):
       поиск среди участников групп — сперва тех, откуда человек пришёл
       (`deep["chats"]`: @ник или id чата из парсинга), затем групп самого
       аккаунта, поиском по имени (`deep["name"]`). Участник группы
       приходит вместе со СВОИМ для этого аккаунта access_hash, поэтому
       так можно написать человеку, с которым переписки не было никогда.

    Не нашёлся нигде — PeerUnresolvedError с понятной причиной, а не сырое
    «Could not find the input entity for PeerUser(...)».
    """
    async def _cached() -> Any:
        return await asyncio.wait_for(client.get_input_entity(peer_id),
                                      timeout=_OP_TIMEOUT)

    try:
        return await _cached()
    except (ValueError, TypeError):
        pass

    if access_hash and peer_id > 0:
        try:
            from telethon.tl.functions.users import GetUsersRequest
            from telethon.tl.types import InputPeerUser, InputUser
            users = await asyncio.wait_for(
                client(GetUsersRequest([InputUser(peer_id, int(access_hash))])),
                timeout=_OP_TIMEOUT)
            if users and getattr(users[0], "id", None) == peer_id \
                    and type(users[0]).__name__ != "UserEmpty":
                return InputPeerUser(peer_id, int(access_hash))
        except Exception:
            # Чужой/устаревший хэш (PEER_ID_INVALID и т.п.) — идём дальше.
            log_exc_swallow(log, "resolve_user_peer: access_hash не подошёл")

    # Запрос без ключа (access_hash=0). Документация Telegram гарантирует его
    # пользователям только для служебных ID, но запрос один и дешёвый, а если
    # Telegram отдаст пользователя — вместе с ним приходит полный ключ.
    if peer_id > 0:
        try:
            from telethon.tl.functions.users import GetUsersRequest
            from telethon.tl.types import InputUser
            got = await asyncio.wait_for(
                client(GetUsersRequest([InputUser(peer_id, 0)])), timeout=_OP_TIMEOUT)
            u = (got or [None])[0]
            if u is not None and getattr(u, "id", None) == peer_id \
                    and getattr(u, "access_hash", None) \
                    and not getattr(u, "min", False):
                from telethon.tl.types import InputPeerUser
                return InputPeerUser(peer_id, int(u.access_hash))
        except Exception:
            log_exc_swallow(log, "resolve_user_peer: без ключа не отдали")

    dialogs: list = []
    try:
        dialogs = list(await asyncio.wait_for(
            client.get_dialogs(limit=_RESOLVE_DIALOGS_LIMIT),
            timeout=max(_OP_TIMEOUT, 60)) or [])
        return await _cached()
    except (ValueError, TypeError):
        pass

    if peer_id > 0:
        try:
            from telethon.tl.functions.contacts import GetContactsRequest
            await asyncio.wait_for(client(GetContactsRequest(hash=0)),
                                   timeout=_OP_TIMEOUT)
            return await _cached()
        except (ValueError, TypeError):
            pass

    if deep and peer_id > 0:
        found = await _find_in_groups(client, peer_id, deep, dialogs, _cached)
        if found is not None:
            return found

    raise PeerUnresolvedError(
        PEER_UNRESOLVED_DEEP_TEXT if deep else PEER_UNRESOLVED_TEXT)


# Потолки глубокого поиска: каждый поиск участников — запрос в Telegram.
_DEEP_MAX_SOURCE_CHATS = 5
_DEEP_MAX_OWN_GROUPS = 15
# Без имени ищем перебором только в небольших группах: перебор большой группы
# — десятки запросов и прямой путь к FloodWait.
_DEEP_FULL_SCAN_MAX_MEMBERS = 1500
# Сколько последних сообщений чата смотреть в поиске сообщения человека
# (автор/пересылка/упоминание): исходный чат — глубже, свои группы — мельче.
_DEEP_SOURCE_HISTORY = 1000
_DEEP_OWN_HISTORY = 200

PEER_UNRESOLVED_DEEP_TEXT = (
    "нет доступа по ID: этот аккаунт не знает пользователя и не нашёл его ни "
    "в исходных группах, ни в своих группах — Telegram не даёт написать по "
    "голому ID без общего чата, @username или телефона"
)


async def _find_in_groups(client: Any, peer_id: int, deep: dict,
                          dialogs: list, cached) -> Any:
    """Найти человека среди участников групп и вернуть его InputPeer.

    FloodWait пробрасывается: продолжать поиск под паузой Telegram — значит
    добить аккаунт. Прочие ошибки конкретной группы (закрытые участники,
    нас там нет) — пропуск группы."""
    from telethon.errors import FloodWaitError

    name = " ".join(str(deep.get("name") or "").split())[:64]

    async def _scan(entity, members: int | None) -> Any:
        queries = [name] if name else []
        if not name and (members or 0) <= _DEEP_FULL_SCAN_MAX_MEMBERS:
            queries.append("")
        for q in queries:
            try:
                await asyncio.wait_for(
                    client.get_participants(
                        entity, search=q,
                        limit=200 if q else _DEEP_FULL_SCAN_MAX_MEMBERS),
                    timeout=max(_OP_TIMEOUT, 60))
            except FloodWaitError:
                raise
            except Exception:
                log_exc_swallow(log, "resolve_user_peer: участники недоступны")
                return None
            try:
                return await cached()
            except (ValueError, TypeError):
                continue
        return None

    async def _from_messages(entity, limit: int) -> Any:
        """Ключ из сообщения: человек — автор, автор пересланного или
        упомянут по имени (messageEntityMentionName). Такое сообщение даёт
        inputPeerUserFromMessage — Telegram принимает его вместо ключа, а
        users.getUsers по нему отдаёт и полный ключ для следующих сессий."""
        try:
            msgs = await asyncio.wait_for(client.get_messages(entity, limit=limit),
                                          timeout=max(_OP_TIMEOUT, 60))
        except FloodWaitError:
            raise
        except Exception:
            log_exc_swallow(log, "resolve_user_peer: история чата недоступна")
            return None
        for m in msgs or []:
            hit = getattr(m, "sender_id", None) == peer_id
            if not hit:
                fwd = getattr(m, "fwd_from", None)
                hit = getattr(getattr(fwd, "from_id", None), "user_id", None) == peer_id
            if not hit:
                hit = any(getattr(e, "user_id", None) == peer_id
                          for e in (getattr(m, "entities", None) or []))
            if not hit:
                continue
            try:
                return await cached()
            except (ValueError, TypeError):
                pass
            try:
                from telethon.tl.functions.users import GetUsersRequest
                from telethon.tl.types import (InputPeerUserFromMessage,
                                               InputUserFromMessage)
                chat_peer = await asyncio.wait_for(client.get_input_entity(entity),
                                                   timeout=_OP_TIMEOUT)
                try:
                    await asyncio.wait_for(client(GetUsersRequest(
                        [InputUserFromMessage(chat_peer, m.id, peer_id)])),
                        timeout=_OP_TIMEOUT)
                    return await cached()
                except FloodWaitError:
                    raise
                except Exception:
                    pass
                return InputPeerUserFromMessage(chat_peer, m.id, peer_id)
            except FloodWaitError:
                raise
            except Exception:
                log_exc_swallow(log, "resolve_user_peer: ключ из сообщения не собран")
        return None

    async def _scan_all(entity, members, history: int) -> Any:
        got = await _scan(entity, members)
        if got is None and history:
            got = await _from_messages(entity, history)
        return got

    seen: set = set()
    for ref in list(deep.get("chats") or [])[:_DEEP_MAX_SOURCE_CHATS]:
        if isinstance(ref, str):
            ref = ref.strip().lstrip("@")
            ref = int(ref) if ref.lstrip("-").isdigit() else ref
        if ref in (None, "") or ref in seen:
            continue
        seen.add(ref)
        if isinstance(ref, int) and ref > 0:
            # id чата из парсинга — «голый» id канала/супергруппы; как int
            # Telethon принял бы его за пользователя.
            from telethon.tl.types import PeerChannel
            ref = PeerChannel(ref)
        try:
            entity = await asyncio.wait_for(client.get_entity(ref),
                                            timeout=_OP_TIMEOUT)
        except FloodWaitError:
            raise
        except Exception:
            continue
        seen.add(getattr(entity, "id", None))
        got = await _scan_all(entity, getattr(entity, "participants_count", None),
                              _DEEP_SOURCE_HISTORY)
        if got is not None:
            return got

    if deep.get("scan_groups", True):
        groups = [d for d in dialogs if getattr(d, "is_group", False)]
        for d in groups[:_DEEP_MAX_OWN_GROUPS]:
            ent = getattr(d, "entity", None)
            if ent is None or getattr(ent, "id", None) in seen:
                continue
            got = await _scan_all(ent, getattr(ent, "participants_count", None),
                                  _DEEP_OWN_HISTORY)
            if got is not None:
                return got
    return None


async def _resolve_send_target(client: Any, target: Any,
                               access_hash: int | None = None,
                               deep: dict | None = None) -> Any:
    """Цель отправки как есть, а числовой ID — разрешённым в InputPeer."""
    pid = numeric_peer(target)
    if pid is None:
        return target.lstrip("@") if isinstance(target, str) else target
    return await resolve_user_peer(client, pid, access_hash, deep)


async def add_user_to_contacts(client: Any, peer_id: int, first_name: str,
                               last_name: str = "", *,
                               access_hash: int | None = None,
                               deep: dict | None = None) -> Any:
    """Добавить человека в адресную книгу аккаунта по Telegram ID.

    Сначала резолв (с глубоким поиском по группам), затем contacts.addContact
    без телефона. После этого ID резолвится у аккаунта из адресной книги —
    писать человеку можно и в следующих сессиях, без повторного поиска.
    Возвращает InputPeer; PeerUnresolvedError — если человека не нашли."""
    from telethon.tl.functions.contacts import AddContactRequest

    peer = await resolve_user_peer(client, int(peer_id), access_hash, deep)
    await asyncio.wait_for(client(AddContactRequest(
        id=peer, first_name=(first_name or "").strip()[:64] or str(peer_id),
        last_name=(last_name or "").strip()[:64], phone="",
        add_phone_privacy_exception=False)), timeout=_OP_TIMEOUT)
    return peer


async def send_message_via_account(
    session_string: str, chat_id: int, text: str, _acc: dict | None = None,
    *, strict: bool = False,
) -> bool:
    """Отправляет сообщение через личный аккаунт. Возвращает True при успехе.

    Raises FloodWaitError, AuthKeyUnregisteredError, SessionRevokedError so callers
    can apply cooldowns or mark the account dead.  All other errors return False.

    strict=True — пробрасывать ВСЕ ошибки, включая таймаут. Нужен тем, кто
    ведёт учёт доставки: False без причины неотличим от PeerFlood, закрытой
    лички и обрыва сети, а вызывающий, не проверивший результат, засчитывал
    его как отправку.
    """
    from telethon.errors import (
        FloodWaitError,
        AuthKeyUnregisteredError,
        SessionRevokedError,
        UserDeactivatedBanError,
        UserDeactivatedError,
    )

    client = _make_client(session_string, _acc)
    try:
        await _connect_and_track(client, _acc, "send_message")
        # Голый числовой ID на свежей StringSession не резолвится без прогрева.
        dest = await _resolve_send_target(client, chat_id)
        await asyncio.wait_for(client.send_message(dest, text), timeout=_OP_TIMEOUT)
        return True
    except asyncio.TimeoutError:
        _record_proxy_fail(_acc, "send_message")
        log.warning(
            "send_message_via_account: timeout acc=%s", (_acc or {}).get("id", "?")
        )
        if strict:
            raise
        return False
    except FloodWaitError:
        # Re-raise so the caller can apply a proper cooldown
        raise
    except (
        AuthKeyUnregisteredError,
        SessionRevokedError,
        UserDeactivatedBanError,
        UserDeactivatedError,
    ):
        # Re-raise dead-session errors so callers can deactivate the account
        raise
    except Exception as e:
        if is_dead_session_error(str(e)):
            raise AuthKeyUnregisteredError(request=None) from e
        if strict:
            raise
        log.exception("send_message error: %s", e)
        return False
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в send_message_via_account")


async def send_media_via_account(
    session_string: str, chat_id, media_url: str | None = None, caption: str = "",
    _acc: dict | None = None,
    *,
    media_bytes: bytes | None = None,
    media_filename: str | None = None,
    uniquify: bool = False,
    strict: bool = False,
    access_hash: int | None = None,
    deep: dict | None = None,
) -> bool:
    """Отправляет медиа (фото/видео/док) с подписью через личный аккаунт.

    Два источника медиа:
      • `media_url` — Telethon сам скачивает файл (URL должен быть заранее
        провалидирован вызывающей стороной, SSRF-гард на уровне API);
      • `media_bytes` — готовые байты (для массовой рассылки: скачали один раз,
        уникализируем под каждого получателя). При `uniquify=True` каждая копия
        делается пиксельно/байт-различной (анти-детект, см. media_uniquifier).

    Обработка ошибок как в send_message_via_account (флуд/dead-session
    пробрасываются, strict=True пробрасывает всё).
    """
    from telethon.errors import (
        FloodWaitError,
        AuthKeyUnregisteredError,
        SessionRevokedError,
        UserDeactivatedBanError,
        UserDeactivatedError,
    )

    if media_bytes is not None:
        payload = media_bytes
        if uniquify:
            from services import media_uniquifier
            payload = media_uniquifier.uniquify(media_bytes, filename=media_filename or "")
        import io as _io
        _fobj = _io.BytesIO(payload)
        _fobj.name = media_filename or "media.jpg"
        send_target: Any = _fobj
    else:
        send_target = media_url

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        # Онлайн перед отправкой медиа — как в send_dm (действие из оффлайна = триггер).
        await mark_online(client)
        dest = await _resolve_send_target(client, chat_id, access_hash, deep)
        await asyncio.wait_for(
            client.send_file(dest, file=send_target, caption=caption or None),
            timeout=max(_OP_TIMEOUT, 60),
        )
        return True
    except asyncio.TimeoutError:
        _record_proxy_fail(_acc, "send_media")
        log.warning("send_media_via_account: timeout acc=%s", (_acc or {}).get("id", "?"))
        if strict:
            raise
        return False
    except PeerUnresolvedError:
        # Не сбой отправки, а «этот аккаунт не знает получателя по ID» —
        # вызывающий пробует другой аккаунт, поэтому причину не глотаем.
        raise
    except FloodWaitError:
        raise
    except (
        AuthKeyUnregisteredError,
        SessionRevokedError,
        UserDeactivatedBanError,
        UserDeactivatedError,
    ):
        raise
    except Exception as e:
        if is_dead_session_error(str(e)):
            raise AuthKeyUnregisteredError(request=None) from e
        if strict:
            raise
        log.exception("send_media error: %s", e)
        return False
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в send_media_via_account")


async def fetch_channel_photo(session_string, peer, *, _acc=None, limit: int = 30):
    """Скачать байты ФОТО из недавнего поста канала (для иллюстрации постов
    виртуального администратора медиа из канала-референса).

    Берём случайное из последних постов с фото, чтобы не повторять одну
    картинку. Fail-soft → None (нет сессии/доступа/фото или сбой). FloodWait и
    смерть сессии пробрасываем — вызывающий решает, что делать с аккаунтом.
    """
    if not session_string or not peer:
        return None
    import random as _random
    from telethon.errors import (
        FloodWaitError,
        AuthKeyUnregisteredError,
        SessionRevokedError,
        UserDeactivatedBanError,
        UserDeactivatedError,
    )
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity = await asyncio.wait_for(client.get_entity(peer), timeout=30)
        msgs = await asyncio.wait_for(
            client.get_messages(entity, limit=max(5, min(int(limit), 50))),
            timeout=45,
        )
        photos = [m for m in (msgs or []) if getattr(m, "photo", None)]
        if not photos:
            return None
        chosen = _random.choice(photos)
        data = await asyncio.wait_for(
            client.download_media(chosen, file=bytes), timeout=90)
        return bytes(data) if isinstance(data, (bytes, bytearray)) else None
    except FloodWaitError:
        raise
    except (
        AuthKeyUnregisteredError,
        SessionRevokedError,
        UserDeactivatedBanError,
        UserDeactivatedError,
    ):
        raise
    except Exception as e:
        if is_dead_session_error(str(e)):
            raise AuthKeyUnregisteredError(request=None) from e
        log.debug("fetch_channel_photo peer=%s: %s", peer, str(e)[:120])
        return None
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в fetch_channel_photo")


# Псевдоним для обратной совместимости с хендлером accounts.py
send_message = send_message_via_account


async def send_dm(
    session_string: str, username: str, text: str, _acc: dict | None = None,
    *, access_hash: int | None = None, deep: dict | None = None,
) -> dict:
    """Send a DM to a user by username or numeric ID.

    Returns {"ok": True} or {"error": "description", "flood_wait": seconds (optional)}.
    Handles common Telegram errors gracefully.
    """
    from telethon.errors import (
        UserPrivacyRestrictedError,
        FloodWaitError,
        PeerFloodError,
        UserIsBlockedError,
        ChatWriteForbiddenError,
        InputUserDeactivatedError,
        UsernameNotOccupiedError,
        UsernameInvalidError,
    )

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        # Онлайн ПЕРЕД отправкой: рассылка из оффлайна — анти-спам-триггер (живой
        # человек онлайн, когда пишет). Best-effort, send_dm строит клиент сам
        # (минуя connect_client), поэтому присутствие ставим здесь.
        await mark_online(client)
        # Числовой ID нельзя отдавать Telethon голым: на свежей StringSession
        # он падал «Could not find the input entity for PeerUser(...)» у
        # контакта без @username (кэш сущностей сессия не хранит). Резолвим
        # через кэш → известный access_hash → диалоги → адресную книгу.
        target = await _resolve_send_target(client, username, access_hash, deep)
        await asyncio.wait_for(client.send_message(target, text), timeout=_OP_TIMEOUT)
        return {"ok": True}
    except PeerUnresolvedError as e:
        # Не сбой аккаунта и не «закрытая личка»: этот аккаунт просто не знает
        # человека. Другой аккаунт флота (общий чат/переписка) может знать.
        return {"error": str(e), "peer_unresolved": True}
    except FloodWaitError as e:
        return {"error": f"FloodWait: подождите {e.seconds}с", "flood_wait": e.seconds}
    except PeerFloodError as e:
        # PeerFlood is a temporary account-level DM rate limit, NOT a permanent ban.
        return {
            "error": f"PeerFlood: аккаунт временно ограничен по рассылке: {e}",
            "peer_flood": True,
        }
    except UserPrivacyRestrictedError:
        return {"error": "приватность: пользователь запретил входящие"}
    except UserIsBlockedError:
        return {"error": "заблокирован: вы в чёрном списке"}
    except ChatWriteForbiddenError:
        return {"error": "нет доступа к написанию"}
    except InputUserDeactivatedError:
        return {"error": "аккаунт удалён"}
    except (UsernameNotOccupiedError, UsernameInvalidError):
        return {"error": "username не существует"}
    except Exception as e:
        return {"error": str(e)[:80]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в send_dm")


async def get_account_dialogs_stats(
    session_string: str, _acc: dict | None = None
) -> dict:
    """Возвращает статистику диалогов: всего, каналов, групп, личных чатов."""
    if not session_string:
        return {"total": 0, "channels": 0, "groups": 0, "personal": 0, "error": "no_session"}
    from telethon.tl.types import Channel, Chat, User

    client = _make_client(session_string, _acc)
    try:
        await _connect_and_track(client, _acc, "dialogs_stats")
        total = 0
        channels = 0
        groups = 0
        personal = 0
        from services.dialog_walk import DialogWalk
        _walk = DialogWalk(client, where="get_account_dialogs_stats")
        async for dialog in _walk:
            try:
                entity = dialog.entity
            except Exception as e:
                log.debug("get_account_dialogs_stats: dialog.entity error: %s", e)
                continue
            total += 1
            if isinstance(entity, Channel):
                if getattr(entity, "broadcast", False):
                    channels += 1
                else:
                    groups += 1
            elif isinstance(entity, Chat):
                groups += 1
            elif isinstance(entity, User):
                personal += 1
        _walk.raise_if_nothing()
        return {
            "total": total,
            "channels": channels,
            "groups": groups,
            "personal": personal,
        }
    except asyncio.TimeoutError:
        _record_proxy_fail(_acc, "dialogs_stats")
        log.warning("get_account_dialogs_stats: connect timeout — proxy may be dead")
        return {"total": 0, "channels": 0, "groups": 0, "personal": 0, "error": "timeout"}
    except (OSError, ConnectionError) as e:
        _record_proxy_fail(_acc, "dialogs_stats")
        log.warning("get_account_dialogs_stats: network error: %s", e)
        return {"total": 0, "channels": 0, "groups": 0, "personal": 0, "error": "network"}
    except Exception as e:
        from telethon.errors import (
            AuthKeyUnregisteredError,
            SessionRevokedError,
            UserDeactivatedBanError,
            UserDeactivatedError,
        )
        if isinstance(
            e,
            (AuthKeyUnregisteredError, SessionRevokedError,
             UserDeactivatedBanError, UserDeactivatedError),
        ) or is_dead_session_error(str(e)):
            log.warning(
                "get_account_dialogs_stats: dead session acc=%s — %s",
                (_acc or {}).get("id", "?"),
                type(e).__name__,
            )
            return {
                "total": 0, "channels": 0, "groups": 0, "personal": 0,
                "error": "session_dead",
                "session_dead": True,
            }
        log.exception("get_account_dialogs_stats error: %s", e)
        return {"total": 0, "channels": 0, "groups": 0, "personal": 0, "error": str(e)[:80]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в get_account_dialogs_stats")


async def check_account_health(session_string: str, _acc: dict | None = None) -> dict:
    """Проверяет доступность аккаунта: авторизован ли, не заблокирован ли.

    Возвращает {"ok": bool, "reason": str}.
    """
    result = await check_account_status_full(
        session_string, _acc=_acc, check_spambot=True
    )
    return {
        "ok": result["status"] == "active",
        "status": result["status"],
        "reason": result["reason"],
        "display_name": result.get("display_name", ""),
    }


_SPAMBOT_OK_PATTERNS = (
    "no limits",
    "no complaints",
    "good standing",
    "good news",
    "нет ограничений",
    "нет жалоб",
    "не было жалоб",
    "свободен",
    "not limited",
    "no reports",
)
_SPAMBOT_LIMIT_PATTERNS = (
    "limited",
    "spam",
    "restricted",
    "unavailable to you",   # «features may be unavailable to you until …» — врем. блок
    "may be unavailable",
    "ограничен,",
    "ограничен.",
    "ограничен\n",
    "ограничен ",
    "спам",
    "ваш аккаунт ограничен",
    "недоступны",           # «некоторые функции будут недоступны до …»
)
_VERIFIED_RESTRICTION_STATUSES = frozenset(
    {"spamblock", "banned", "deactivated", "frozen"}
)


def classify_spambot_reply(reply_text: str) -> str | None:
    """'active' | 'frozen' | 'banned' | 'spamblock' | None (не распознано).

    @SpamBot отвечает на языке аккаунта (lang_code). Классификация вынесена в
    services/spambot_i18n.py и покрывает все 10 локалей, которые раздаёт
    generate_device_fingerprint. Раньше понимались только en+ru: для остальных
    8 локалей ответ не распознавался (None) и check_account_status_full
    проваливался в фолбэк «Аккаунт активен» — заблокированный аккаунт
    оставался в ротации. Кортежи ниже сохранены как исторический EN/RU-набор;
    i18n-набор является их строгим надмножеством.
    """
    from services.spambot_i18n import classify_reply

    return classify_reply(reply_text)


# Признаки ВРЕМЕННОГО спамблока в ответе @SpamBot: назван срок/дата снятия.
_SPAMBOT_TEMP_PATTERNS = (
    "will be automatically released",
    "automatically released on",
    "released on",
    "will be able to use it again",
    "unavailable to you until",
    "limited until",
    "restricted until",
    "lifted on",
    "expires on",
    "until ",
    "снято",          # «ограничение будет снято …»
    "будет снят",
    "снимется",
    "истекает",
    "ограничено до",
)
# Признаки ВЕЧНОГО/бессрочного спамблока — имеют приоритет над temp.
_SPAMBOT_PERM_PATTERNS = (
    "not going to be lifted",
    "will not be lifted",
    "won't be lifted",
    "not be lifted automatically",
    "not going to be released",
    "no plans to",
    "permanently",
    "не будет снят",
    "не планируется",
    "навсегда",
    "бессрочно",
)
_SPAMBOT_DATE_RE = re.compile(
    r"\b(\d{1,2}\s+\w+\s+\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}[./]\d{1,2}[./]\d{2,4})\b"
)


def classify_spambot_restriction(reply_text: str) -> str:
    """Различить ВРЕМЕННЫЙ и ВЕЧНЫЙ спамблок по ответу @SpamBot (СВОЙ аккаунт).

    Временный блок всегда называет срок/дату снятия; вечный/бессрочный — нет.
    Возвращает 'temp' или 'perm'. Вызывать только когда уже известно, что это
    спамблок (`classify_spambot_reply(...) == "spamblock"`). Признаки вечного
    имеют приоритет: фраза «not going to be lifted automatically» содержит слово
    об автоснятии, но по смыслу — вечный.
    """
    from services.spambot_i18n import classify_restriction

    kind = classify_restriction(reply_text)
    if kind == "perm":
        return "perm"
    if kind == "temp" or _SPAMBOT_DATE_RE.search(reply_text):
        return "temp"
    return "perm"


# Кнопки аппеляции @SpamBot, которые надо нажать для запроса снятия спамблока
# (свой аккаунт — легитимная реабилитация). Порядок шагов: «это ошибка» → «да».
_SPAMBOT_APPEAL_BTN_PATTERNS = (
    # en / ru (исторические)
    "this is a mistake", "это ошибк", "какая-то ошибка", "mistake",
    "yes", "да", "уверен", "sure", "confirm",
    # Кнопки @SpamBot тоже локализованы под lang_code аккаунта — без этих
    # вариантов аппеляция для не-EN/RU аккаунтов не находила кнопок и молча
    # прекращалась (см. spambot_i18n).
    # uk / be
    "це помилка", "помилка", "підтверд", "впевнен", "гэта памылка", "памылка", "пацвярдж",
    # de
    "das ist ein fehler", "fehler", "bestätigen", "ja, ",
    # fr
    "c'est une erreur", "erreur", "confirmer", "oui",
    # it
    "è un errore", "errore", "conferma", "sì",
    # es
    "es un error", "error", "confirmar", "sí",
    # pl
    "to błąd", "błąd", "potwierdź", "na pewno", "tak,",
    # tr
    "bu bir hata", "hata", "onayla", "eminim", "evet",
)


# ВОПРОС-ЛОВУШКА @SpamBot. Последний шаг аппеляции: бот просит подтвердить, что
# аккаунт НИКОГДА не слал незнакомым рекламу/продвижение/шок-контент, и спрашивает
# «вы отправляли что-нибудь подобное?» с кнопками «Да, такие случаи были» / «Нет,
# никогда». Нажать «Да» = ПРИЗНАТЬ спам → отказ навсегда («снять ограничения
# невозможно»). Именно это топило аккаунты: _SPAMBOT_APPEAL_BTN_PATTERNS содержит
# «да/yes/confirm», и прежний код слепо жал первую совпавшую кнопку — то есть
# «Да». На этом шаге жать можно ТОЛЬКО отрицание. Признак шага — упоминание
# рекламы/спама/шок-контента И глагола «отправляли» (многоязычно).
_SPAMBOT_CONFESSION_TOPIC_RE = re.compile(
    r"(реклам|продвиж|промо|промоц|шок|спам|рассыл|нежелат|"
    r"advertis|promot|shock|spam|unsolicited|"
    r"реклам|просува|розсил|небажан)",
    re.IGNORECASE,
)
_SPAMBOT_CONFESSION_VERB_RE = re.compile(
    r"(отправля|надсыла|надсила|відправля|розсила|рассыла|"
    r"did you (ever )?send|have you (ever )?sent|you send|you have sent|"
    r"wysyła|gönder|envi|invia|envoy|gesend|enviast)",
    re.IGNORECASE,
)
# Кнопки ОТРИЦАНИЯ («Нет, никогда»). Многоязычно, как и паттерны аппеляции.
_SPAMBOT_DENY_BTN_PATTERNS = (
    "нет", "никогда", "не отправля", "не рассыла", "не надсыла",
    "ні", "ніколи", "не відправля", "не надсила",
    "no", "never", "nope",
    "nein",            # de
    "non",             # fr / it
    "jamais",          # fr
    "mai",             # it
    "nunca",           # es
    "nie", "nigdy",    # pl
    "hayır",           # tr
)


def _is_spambot_confession(message) -> bool:
    """Шаг-ловушка: бот спрашивает, слал ли аккаунт спам/рекламу/шок-контент."""
    text = (getattr(message, "text", "") or "")
    return bool(_SPAMBOT_CONFESSION_TOPIC_RE.search(text)
                and _SPAMBOT_CONFESSION_VERB_RE.search(text))


def _pick_appeal_button(message) -> object | None:
    """Найти в reply_markup сообщения кнопку аппеляции. Возвращает текст кнопки
    или None. Telethon: message.buttons — список рядов InlineKeyboardButton.

    На шаге-ловушке («вы отправляли спам?») жмём ТОЛЬКО кнопку отрицания; нет её
    — не жмём ничего (лучше оборвать аппеляцию, чем признанием утопить аккаунт
    навсегда). На остальных шагах — обычный путь «это ошибка» → «да»."""
    rows = getattr(message, "buttons", None)
    if not rows:
        return None
    buttons = [getattr(btn, "text", None) for row in rows for btn in row]
    if _is_spambot_confession(message):
        for text in buttons:
            if text and any(p in text.lower() for p in _SPAMBOT_DENY_BTN_PATTERNS):
                return text
        return None  # кнопки «Нет» нет — «Да» на этот вопрос жать НЕЛЬЗЯ
    for text in buttons:
        if text and any(p in text.lower() for p in _SPAMBOT_APPEAL_BTN_PATTERNS):
            return text
    return None


async def appeal_spamblock(session_string: str, _acc: dict | None = None) -> dict:
    """Запросить снятие спамблока через @SpamBot (реабилитация своего аккаунта).

    Пишет /start боту @SpamBot и последовательно нажимает кнопки аппеляции
    («This is a mistake» → «Yes»), читая ответ на каждом шаге. Возвращает
    {ok, status: 'free'|'still_blocked'|'appeal_sent'|'frozen'|'banned'|'no_session',
    reply, steps}. На 'frozen'/'banned' НЕ нажимает ни одной кнопки.
    Ничего не рассылает третьим лицам — только диалог с системным ботом Telegram.
    """
    if not session_string or len(session_string.strip()) < 10:
        return {"ok": False, "status": "no_session", "reply": "", "steps": 0}

    client = _make_client(session_string, _acc)
    steps = 0
    last_text = ""
    try:
        await asyncio.wait_for(client.connect(), timeout=15)
        if not await asyncio.wait_for(
                client.is_user_authorized(), timeout=_OP_TIMEOUT):
            return {"ok": False, "status": "no_session", "reply": "", "steps": 0}

        spam_bot = await asyncio.wait_for(client.get_entity("@SpamBot"), timeout=10.0)
        await asyncio.wait_for(client.send_message(spam_bot, "/start"), timeout=10.0)
        await asyncio.sleep(2.5)

        # До 4 шагов: читаем последний ответ, если есть кнопка аппеляции — жмём.
        for _ in range(4):
            msgs = await asyncio.wait_for(client.get_messages(spam_bot, limit=1), timeout=10.0)
            if not msgs:
                break
            msg = msgs[0]
            last_text = msg.text or ""
            status = classify_spambot_reply(last_text)
            if status == "active":
                return {"ok": True, "status": "free", "reply": last_text[:200], "steps": steps,
                        "full_reply": last_text[:1000]}
            if status in ("frozen", "banned"):
                # Ни одной кнопки. У заморозки кнопка «This is a mistake» —
                # вход в анкету (ФИО, почта, причина) и капчу «подтвердите, что
                # вы человек»: её проходит сам владелец, автоматика туда не
                # ходит. Нажать и бросить на полпути — хуже, чем не нажимать.
                # У бана снимать нечего. Вызывающий получает честный статус.
                return {"ok": True, "status": status, "reply": last_text[:200], "steps": steps,
                        "full_reply": last_text[:1000]}
            btn_text = _pick_appeal_button(msg)
            if not btn_text:
                break  # кнопок аппеляции нет — дальше нажимать нечего
            try:
                await asyncio.wait_for(msg.click(text=btn_text), timeout=10.0)
                steps += 1
                await asyncio.sleep(2.5)
            except Exception as exc:
                log.debug("appeal_spamblock: click failed: %s", exc)
                break

        # Финальная переоценка статуса по последнему ответу.
        final = classify_spambot_reply(last_text)
        if final == "active":
            return {"ok": True, "status": "free", "reply": last_text[:200], "steps": steps,
                        "full_reply": last_text[:1000]}
        if steps > 0:
            return {"ok": True, "status": "appeal_sent", "reply": last_text[:200], "steps": steps,
                        "full_reply": last_text[:1000]}
        return {"ok": True, "status": "still_blocked", "reply": last_text[:200], "steps": steps,
                        "full_reply": last_text[:1000]}
    except asyncio.TimeoutError:
        return {"ok": False, "status": "error", "reply": "таймаут @SpamBot", "steps": steps}
    except Exception as exc:
        log.warning("appeal_spamblock failed: %s", exc)
        return {"ok": False, "status": "error", "reply": str(exc)[:160], "steps": steps}
    finally:
        try:
            await safe_disconnect(client)
        except Exception as e:
            log.warning("appeal_spamblock: disconnect failed: %s", e)


def is_verified_account_restriction(status: str, *, has_session: bool = True) -> bool:
    if status in _VERIFIED_RESTRICTION_STATUSES:
        return True
    return status == "session_expired" and has_session


def should_persist_account_status(
    status: str,
    *,
    auth_error: bool = False,
    has_session: bool = True,
    restriction_checked: bool = True,
) -> bool:
    # «Активен» без проверки ограничений (проверка без @SpamBot или сессия была
    # занята и проверки не было вовсе) — это «сессия жива», а не «здоров».
    # Записать его значит затереть spamblock/frozen и вернуть аккаунт в работу.
    if status == "active" and not restriction_checked:
        return False
    if status in {"active", "cooldown", "spamblock"}:
        return True
    if not is_verified_account_restriction(status, has_session=has_session):
        return False
    return status != "session_expired" or auth_error


def effective_account_status(
    status: str | None,
    *,
    has_session: bool = True,
    is_active: bool = True,
) -> str:
    if not is_active:
        return "archived"
    normalized = status or "active"
    if normalized == "session_expired":
        return "active" if has_session else "no_session"
    if normalized == "no_session":
        return "no_session" if not has_session else "active"
    return normalized


async def authorizations_snapshot(client, *, strict: bool = False) -> tuple[list[dict], int] | None:
    """Чужие авторизации и время создания НАШЕЙ — одним запросом.

    Время нашей нужно автозащите: Telegram не даёт закрывать чужие сеансы из
    сеанса моложе суток (FRESH_RESET_AUTHORISATION_FORBIDDEN), и считать эти
    сутки от записи в базе нельзя — сеанс мог быть импортирован уже старым.
    None — узнать не удалось. strict=True требует полный снимок для карточки
    устройств; прежний контракт остальных потребителей не меняется.
    """
    """Чужие авторизации аккаунта — все, кроме нашей. None — узнать не удалось.

    Продавец купленного аккаунта, угонщик или забытый старый вход видны здесь
    раньше, чем они выкинут наш сеанс или сменят пароль: до этого флот узнавал
    об угоне только по умершей сессии, когда вернуть аккаунт уже нечем.
    Один запрос на уже открытом соединении: официальные клиенты делают его
    при каждом открытии экрана «Устройства».
    """
    from telethon.tl.functions.account import GetAuthorizationsRequest
    try:
        res = await asyncio.wait_for(client(GetAuthorizationsRequest()), timeout=_OP_TIMEOUT)
    except Exception as exc:
        log.debug("authorizations_snapshot: %s", exc)
        return None
    auths = getattr(res, "authorizations", None)
    if not isinstance(auths, (list, tuple)):
        return None

    def _ts(v) -> int:
        try:
            return int(v.timestamp()) if hasattr(v, "timestamp") else int(v or 0)
        except (TypeError, ValueError, OverflowError, OSError):
            return 0

    out: list[dict] = []
    own_created = 0
    current_count = 0
    seen: set[int] = set()
    for a in auths:
        current = getattr(a, "current", None)
        if strict and current is not True and current is not False and current is not None:
            return None
        if current:
            created = getattr(a, "date_created", 0)
            own_created = _ts(created)
            current_count += 1
            if strict and (current_count != 1 or own_created <= 0 or
                           not (type(created) is int or isinstance(created, datetime))):
                return None
            continue
        if strict:
            h = getattr(a, "hash", None)
            if type(h) is not int or not -(1 << 63) <= h < (1 << 63) or not h or h in seen:
                return None
            official = getattr(a, "official_app", None)
            if official is not True and official is not False and official is not None:
                return None
            seen.add(h)
        else:
            try:
                h = int(getattr(a, "hash", 0) or 0)
            except (TypeError, ValueError):
                continue
            if not h:
                continue
        app = " ".join(str(x) for x in (getattr(a, "app_name", ""), getattr(a, "app_version", ""))
                       if x).strip()
        out.append({
            "hash": h,
            "device": str(getattr(a, "device_model", "") or "")[:64],
            "platform": str(getattr(a, "platform", "") or "")[:32],
            "app": app[:64],
            "official": bool(getattr(a, "official_app", False)),
            "ip": str(getattr(a, "ip", "") or "")[:45],
            "country": str(getattr(a, "country", "") or "")[:48],
            "created": _ts(getattr(a, "date_created", 0)),
            "active": _ts(getattr(a, "date_active", 0)),
        })
    if strict and current_count != 1:
        return None
    return out, own_created


async def foreign_authorizations(client) -> list[dict] | None:
    """Чужие авторизации аккаунта — все, кроме нашей. None — узнать не удалось."""
    snap = await authorizations_snapshot(client)
    return None if snap is None else snap[0]


class ReserveKeyError(RuntimeError):
    """Запасной ключ не завёлся; текст — по-русски, для владельца."""


class ReserveKeyNeedsPasswordError(ReserveKeyError):
    """На аккаунте облачный пароль 2FA, а сохранённого пароля нет.

    Это не сбой: без пароля второй сеанс войти не может, и достать пароль
    неоткуда — в tdata и в строке сессии лежит только ключ авторизации
    (auth_key + номер DC), облачного пароля Telegram там нет. Автозащита
    такой аккаунт молча пропускает.
    """


async def mint_reserve_session(main_client, acc: dict, password: str | None = None,
                               *, new_client=None, timeout: float = 25.0) -> tuple[str, int]:
    """Завести запасной ключ аккаунта — второй НАШ сеанс, без SMS.

    Живой сеанс сам подтверждает вход нового: новый клиент берёт токен входа
    (auth.exportLoginToken, то же, что QR в официальном приложении), основной
    его принимает (auth.acceptLoginToken). Ключ у нового сеанса свой, поэтому
    гибель основного (AUTH_KEY_DUPLICATED, отзыв ключа) его не задевает.

    → (строка сессии, отпечаток запасного сеанса в списке авторизаций).
    Отпечаток обязателен: без него дозор считал бы запасной сеанс чужим, а
    автозащита закрыла бы его на следующем проходе. Не нашли отпечаток —
    запасной сеанс сразу закрывается сам (log_out) и ключ не заводится.

    new_client — для тестов; по умолчанию клиент с тем же устройством и тем же
    выходом в сеть, что у аккаунта (второй адрес у одного аккаунта — лишний
    след). Бросает ReserveKeyError.
    """
    from telethon.errors import SessionPasswordNeededError
    from telethon.tl.functions.auth import AcceptLoginTokenRequest

    before = await authorizations_snapshot(main_client)
    if before is None:
        raise ReserveKeyError("не удалось прочитать список сеансов аккаунта")
    known = {int(s["hash"]) for s in before[0]}
    try:
        me_main = await asyncio.wait_for(main_client.get_me(), timeout=_OP_TIMEOUT)
    except Exception as exc:
        raise ReserveKeyError("основной сеанс не ответил") from exc

    client = new_client if new_client is not None else _make_client("", dict(acc),
                                                                    _mutex_managed=True)
    accepted = False
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        qr = await asyncio.wait_for(client.qr_login(), timeout=_OP_TIMEOUT)
        await asyncio.wait_for(main_client(AcceptLoginTokenRequest(token=qr.token)),
                               timeout=_OP_TIMEOUT)
        accepted = True
        try:
            await asyncio.wait_for(qr.wait(timeout), timeout=timeout + 5)
        except SessionPasswordNeededError:
            if not password:
                raise ReserveKeyNeedsPasswordError(
                    "на аккаунте пароль 2FA, а сохранённого пароля нет")
            await asyncio.wait_for(client.sign_in(password=password), timeout=_OP_TIMEOUT)
        me = await asyncio.wait_for(client.get_me(), timeout=_OP_TIMEOUT)
        if me is None or getattr(me, "id", None) != getattr(me_main, "id", object()):
            raise ReserveKeyError("запасной сеанс вошёл не в тот аккаунт")
        after = await authorizations_snapshot(main_client)
        fresh = [] if after is None else [int(s["hash"]) for s in after[0]
                                          if int(s["hash"]) not in known]
        if len(fresh) != 1:
            raise ReserveKeyError("не удалось опознать запасной сеанс в списке сеансов")
        return client.session.save(), fresh[0]
    except BaseException as exc:
        if accepted:
            # Сеанс уже существует: не оставляем безымянный вход в аккаунте.
            try:
                await asyncio.wait_for(client.log_out(), timeout=_OP_TIMEOUT)
            except BaseException:
                log_exc_swallow(log, "mint_reserve_session: log_out после сбоя")
        if isinstance(exc, ReserveKeyError) or not isinstance(exc, Exception):
            raise
        log.warning("mint_reserve_session acc=%s: %s", acc.get("id"), exc)
        raise ReserveKeyError("Telegram не подтвердил вход запасного сеанса") from exc
    finally:
        try:
            await safe_disconnect(client)
        except BaseException:
            log_exc_swallow(log, "mint_reserve_session: disconnect")


async def twofa_enabled(client) -> bool | None:
    """Стоит ли на аккаунте пароль 2FA. None — узнать не удалось.

    Аккаунт без пароля угоняется одним кодом из SMS или с другого устройства:
    кто получил код, тот входит и выкидывает наш сеанс. Флот этого не знал
    ни про один аккаунт — пароль видели только у тех, где его ставили сами.
    """
    from telethon.tl.functions.account import GetPasswordRequest
    try:
        res = await asyncio.wait_for(client(GetPasswordRequest()), timeout=_OP_TIMEOUT)
    except Exception as exc:
        log.debug("twofa_enabled: %s", exc)
        return None
    has = getattr(res, "has_password", None)
    return bool(has) if isinstance(has, bool) else None


def _shared_connection_live(key: str, acc: dict | None) -> bool:
    """Держит ли сессию живое ОБЩЕЕ подключение, через которое можно проверить.

    True только в режиме совместной работы и только когда у подключения есть
    держатели: тогда второго подключения не будет, проверка присоединится."""
    if not key:
        return False
    try:
        from services import shared_sessions as _shared
        return _shared.enabled((acc or {}).get("owner_id")) and _shared.holders(key) > 0
    except Exception:
        return False


async def check_account_status_full(
    session_string: str,
    _acc: dict | None = None,
    check_spambot: bool = True,
    check_sessions: bool = False,
    on_alive=None,
) -> dict:
    """Детальная проверка состояния аккаунта.

    check_sessions=True — заодно снять чужие авторизации аккаунта
    (`profile["authorizations"]`: список или None, если узнать не удалось),
    время создания нашего сеанса (`profile["own_session_created"]`, unix-время,
    0 — неизвестно) и наличие пароля 2FA (`profile["twofa_on"]`).

    on_alive(client, profile) — позвать на живом соединении, пока оно открыто
    (автозащита закрывает чужие сеансы и ставит 2FA тем же коннектом, а не
    вторым: второй коннект той же сессии — лишний след). Сбой крючка проверку
    не роняет.

    Возвращает {
        "status": "active"|"cooldown"|"spamblock"|"banned"|"deactivated"|"session_expired",
        "reason": str,
        "display_name": str,
    }
    """
    if not session_string or len(session_string.strip()) < 10:
        return {
            "status": "no_session",
            "reason": "Сессия недоступна для проверки — session_str отсутствует.",
            "display_name": "",
            "auth_error": False,
            "no_session": True,
        }
    # Мьютекс сессии: если аккаунт СЕЙЧАС занят операцией/прогревом — НЕ открываем
    # второе подключение (риск AUTH_KEY_DUPLICATED). Значение active сохранено
    # для совместимости, но session_busy означает, что наблюдения НЕ было.
    _skey = _session_key(session_string, _acc)
    readonly = not check_spambot and not check_sessions and on_alive is None
    health_hold = _HealthTransportHold() if readonly else None
    busy = {
        "status": "active",
        "reason": "Сессия используется — проверка отложена.",
        "display_name": "",
        "session_busy": True,
        # Проверки не было вовсе — см. should_persist_account_status.
        "restriction_checked": False,
    }
    # Аккаунтом прямо сейчас работают другие задачи через ОБЩЕЕ подключение
    # (services/shared_sessions): тогда проверка идёт через него же, а не
    # ждёт их конца. Владелец запускает несколько операций на одних
    # аккаунтах, и проверка не должна выпадать с «сессия используется».
    # Второго подключения к сессии при этом нет: держатель общего — тот же.
    shared_probe = False
    if not _try_acquire_session(_skey, health_hold) and not (
            await _yield_soft_hold(_skey) and _try_acquire_session(_skey, health_hold)):
        cleanup_pending = readonly and _retry_health_transport_close(_skey)
        if cleanup_pending:
            return {**busy, "reason": "Отключение предыдущего клиента не подтверждено — проверка отложена."}
        if not _shared_connection_live(_skey, _acc):
            return busy
        shared_probe = True
        health_hold = None
    client = None
    holder_noted = False
    try:
        # Construction can fail before a client exists; still release our reservation.
        if shared_probe:
            client = _make_client(session_string, _acc)
            from services.shared_sessions import SharedClient as _SharedClient
            if not isinstance(client, _SharedClient):
                # Общий режим выключился между проверкой и сборкой клиента:
                # своё подключение открыть нельзя — сессию держит общее.
                client = None
                return busy
        else:
            client = _make_client(session_string, _acc, _mutex_managed=True)
        if health_hold is not None:
            health_hold.client = client
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        # Записываем держателя: по нему мьютекс и понимает, что сессия занята.
        # Без этого запись остаётся «слепой» и на аварии, съевшей release,
        # освобождалась бы только по долгому запасному сроку. Через общее
        # подключение мьютекс держит само общее подключение — его запись не трогаем.
        if not shared_probe:
            _note_session_holder(_skey, client)
            holder_noted = True
        me = await asyncio.wait_for(client.get_me(), timeout=_OP_TIMEOUT)
        if me is None:
            return {
                "status": "session_expired",
                "reason": "Аккаунт не авторизован или сессия истекла.",
                "display_name": "",
            }

        display_name = me.first_name or (
            f"@{me.username}" if me.username else str(me.id)
        )
        # Профильные факты снимаются ЗДЕСЬ, потому что `me` уже в руках: Premium
        # и наличие аватара нельзя узнать из БД, а отдельный вызов ради них — это
        # лишний коннект с аккаунта, то есть лишний след. Ключ добавочный: старые
        # потребители читают status/reason/display_name и его не замечают.
        profile = {
            "tg_user_id": getattr(me, "id", None),
            "username": getattr(me, "username", None),
            "first_name": getattr(me, "first_name", None) or "",
            "last_name": getattr(me, "last_name", None) or "",
            "phone": getattr(me, "phone", None),
            "is_premium": bool(getattr(me, "premium", False)),
            "has_photo": getattr(me, "photo", None) is not None,
        }
        if check_sessions:
            _snap = await authorizations_snapshot(client)
            profile["authorizations"] = None if _snap is None else _snap[0]
            profile["own_session_created"] = 0 if _snap is None else _snap[1]
            profile["twofa_on"] = await twofa_enabled(client)
        if on_alive is not None:
            try:
                await on_alive(client, profile)
            except Exception as exc:
                log.warning("check_account_status_full: on_alive: %s", exc)

        if not check_spambot:
            # Без @SpamBot видно только, что сессия жива. Спам-блок и заморозку
            # так не увидеть: замороженный аккаунт (режим «только чтение»)
            # get_me проходит. Поэтому ответ помечен как «ограничения не
            # проверялись», и записывать его поверх spamblock/frozen нельзя —
            # иначе фоновый монитор сессий возвращал бы такие аккаунты в работу.
            return {
                "status": "active",
                "reason": "Сессия жива (ограничения не проверялись)",
                "display_name": display_name,
                "profile": profile,
                "restriction_checked": False,
            }

        # Check SpamBot for spamblock detection
        try:
            spam_bot = await asyncio.wait_for(
                client.get_entity("@SpamBot"), timeout=8.0
            )
            await asyncio.wait_for(
                client.send_message(spam_bot, "/start"),
                timeout=8.0,
            )
            await asyncio.sleep(2.5)
            msgs = await asyncio.wait_for(
                client.get_messages(spam_bot, limit=1),
                timeout=8.0,
            )
            if msgs:
                reply_text = msgs[0].text or ""
                spambot_status = classify_spambot_reply(reply_text)
                if spambot_status == "active":
                    return {
                        "status": "active",
                        "reason": "Аккаунт активен, ограничений нет",
                        "display_name": display_name,
                        "profile": profile,
                    }
                if spambot_status == "frozen":
                    # Заморозка (read-only) — средняя ступень между спамблоком и
                    # баном. Раньше этот ответ @SpamBot не распознавался и уходил
                    # в 'unknown' — acc_status не менялся, и замороженный аккаунт
                    # продолжали брать в работу. 'frozen' ∈ DEAD_STATUSES →
                    # выводит из ротации, при этом ∈ RESTRICTED_STATUSES (не
                    # LOST): снимается апелляцией, а не потерян навсегда.
                    return {
                        "status": "frozen",
                        "reason": f"@SpamBot: аккаунт заморожен (read-only) за "
                                  f"нарушение условий Telegram, снимается "
                                  f"апелляцией — {reply_text[:120]}",
                        "display_name": display_name,
                        "profile": profile,
                    }
                if spambot_status == "banned":
                    # Терминальный бан (нарушение условий), а не снимаемый
                    # спамблок. Раньше этот ответ не распознавался и уходил в
                    # 'unknown' — acc_status не менялся, и забаненный аккаунт
                    # продолжали брать в работу. 'banned' ∈ LOST_STATUSES →
                    # выводит из ротации и персистится.
                    return {
                        "status": "banned",
                        "reason": f"@SpamBot: аккаунт заблокирован за нарушение "
                                  f"условий Telegram — {reply_text[:120]}",
                        "display_name": display_name,
                        "profile": profile,
                    }
                if spambot_status == "spamblock":
                    # Доп. поле spamblock_kind ('temp'|'perm') — для раскладки по
                    # папкам «Временный/Вечный спамблок». Старые потребители читают
                    # status/reason и его не замечают (аддитивно, контракт цел).
                    kind = classify_spambot_restriction(reply_text)
                    from services.account_clearance import spambot_limits_public_groups
                    return {
                        "status": "spamblock",
                        "spamblock_kind": kind,
                        # Расширенный спам-блок: закрыты ещё и публичные группы.
                        # Допуск (account_clearance) по нему не пускает аккаунт
                        # писать в группы, а просмотр и реакции оставляет.
                        "public_groups_limited": spambot_limits_public_groups(reply_text),
                        # Полный ответ: дата снятия у временного блока стоит
                        # в конце текста, за обрезкой `reason`.
                        "spambot_reply": reply_text[:1000],
                        "reason": f"SpamBot: {reply_text[:120]}",
                        "display_name": display_name,
                        "profile": profile,
                    }
                if reply_text.strip():
                    # Ответ получен, но НЕ распознан. Раньше проваливались в общий
                    # фолбэк и объявляли аккаунт «активным» — заблокированный
                    # аккаунт молча оставался в ротации (тот же анти-паттерн, что
                    # уже исправлен для AUTH_KEY_DUPLICATED ниже). Честный
                    # 'unknown' НЕ проходит should_persist_account_status, поэтому
                    # прежний acc_status не перезаписывается ложным 'active'.
                    log.warning(
                        "check_account_status_full: нераспознанный ответ @SpamBot "
                        "(acc=%s, lang=%s): %.120s",
                        (_acc or {}).get("id"), (_acc or {}).get("lang_code"), reply_text,
                    )
                    return {
                        "status": "unknown",
                        "reason": f"@SpamBot ответил нераспознанным текстом: {reply_text[:120]}",
                        "spambot_unparsed": True,
                        "display_name": display_name,
                        "profile": profile,
                    }
        except asyncio.TimeoutError:
            log_exc_swallow(log, "Таймаут при проверке ограничений через @SpamBot")
        except Exception:
            log_exc_swallow(log, "Сбой проверки ограничений через @SpamBot")
        return {
            "status": "unknown",
            "restriction_checked": False,
            "reason": "Сессия отвечает, но ограничения Telegram не удалось проверить.",
            "display_name": display_name,
            "profile": profile,
        }

    except OSError as exc:
        # Local transport diagnostics can quote an RPC error without receiving one.
        log.warning("check_account_status_full: transport unavailable (%s)", type(exc).__name__)
        return {
            "status": "unknown",
            "restriction_checked": False,
            "reason": "Связь с Telegram не подтверждена, состояние ограничений неизвестно.",
            "display_name": "",
        }
    except Exception as e:
        from telethon.errors import (
            AuthKeyUnregisteredError,
            AuthKeyDuplicatedError,
            SessionRevokedError,
            UserDeactivatedBanError,
            UserDeactivatedError,
            FloodWaitError,
            PeerFloodError,
        )

        err = str(e)
        err_low = err.lower()
        # AUTH_KEY_DUPLICATED: сессию использовали с ДВУХ IP одновременно.
        # ВАЖНО: НЕ деактивируем аккаунт (осознанное прежнее решение — разовый
        # флап/мультидевайс не должен выключать флот; op_worker трактует dup как
        # 'retry', а не 'fatal'). Но и НЕ лжём «✅ активен»: раньше dup падал в
        # общий фолбэк ниже и помечался active — оператор не видел, что аккаунт
        # в конфликте и потому ничего не делает. Честный НЕ-деактивирующий
        # статус — 'cooldown' с понятной причиной. Если конфликт устойчив
        # (виден на каждой проверке) — сессию надо перезалить.
        if isinstance(e, AuthKeyDuplicatedError) or "AUTH_KEY_DUPLICATED" in err or (
            "two different ip" in err_low
        ):
            log.warning(
                "check_account_status_full: AUTH_KEY_DUPLICATED (конфликт двух IP, "
                "НЕ деактивируем) — acc=%s", (_acc or {}).get("id"))
            return {
                "status": "cooldown",
                "reason": "Сессия этого аккаунта прямо сейчас используется с "
                          "ДРУГОГО IP (AUTH_KEY_DUPLICATED). Аккаунт не "
                          "деактивирован. Чаще всего это внешняя копия сессии: "
                          "она осталась открытой на телефоне/в Telegram Desktop "
                          "владельца, у прежнего хозяина аккаунта или в другой "
                          "панели. Что делать: в самом аккаунте закрыть чужие "
                          "сеансы (Настройки → Устройства → Завершить все другие "
                          "сеансы) и перезалить сессию сюда. Если аккаунту "
                          "назначен прокси — проверьте, что он живой: подключение "
                          "с другого адреса даёт ту же ошибку.",
                "display_name": "",
                "session_conflict": True,
            }
        typed_auth_expiry = client is not None and isinstance(e, (AuthKeyUnregisteredError, SessionRevokedError))
        if isinstance(e, (AuthKeyUnregisteredError, SessionRevokedError)) or (
            "AUTH_KEY_UNREGISTERED" in err
            or "key is not registered" in err_low
            or "registered in the system" in err_low
            or "SESSION_REVOKED" in err
        ):
            log.warning(
                "check_account_status_full: auth key dead — %s", type(e).__name__
            )
            return {
                "status": "session_expired",
                "reason": "Ключ сессии отозван Telegram — требуется переавторизация.",
                "display_name": "",
                "auth_error": True,
                "typed_auth_expiry": typed_auth_expiry,
            }
        if isinstance(e, UserDeactivatedBanError) or "USER_DEACTIVATED_BAN" in err:
            log.warning("check_account_status_full: account banned — %s", e)
            return {
                "status": "banned",
                "reason": "Аккаунт заблокирован Telegram.",
                "display_name": "",
                "auth_error": True,
            }
        if isinstance(e, UserDeactivatedError) or "USER_DEACTIVATED" in err:
            log.warning("check_account_status_full: account deactivated — %s", e)
            return {
                "status": "deactivated",
                "reason": "Аккаунт удалён или деактивирован.",
                "display_name": "",
                "auth_error": True,
            }
        if isinstance(e, FloodWaitError) or "FLOOD_WAIT" in err:
            return {
                "status": "cooldown",
                "reason": f"FloodWait: {err[:80]}",
                "display_name": "",
            }
        if isinstance(e, PeerFloodError) or "PEER_FLOOD" in err:
            return {
                "status": "spamblock",
                "reason": "PeerFlood — массовые ограничения.",
                "display_name": "",
            }
        log.exception("check_account_status_full error: %s", e)
        return {
            "status": "unknown",
            "restriction_checked": False,
            "reason": "Связь с Telegram не подтверждена, состояние ограничений неизвестно.",
            "display_name": "",
        }
    finally:
        # РАНЬШЕ клиент не отключался вовсе → утечка ЖИВОГО коннекта: сессия
        # оставалась онлайн с IP проверки, а затем операция коннектила ту же сессию
        # с другого IP → AUTH_KEY_DUPLICATED (безвозвратно). Теперь всегда рвём
        # коннект и освобождаем мьютекс сессии.
        if shared_probe:
            # Своё было только участие в общем подключении — отпускаем его.
            try:
                if client is not None:
                    await safe_disconnect(client)
            except Exception:
                log_exc_swallow(log, "check_account_status_full: отпуск общего подключения")
        elif health_hold is not None:
            if client is None:
                _release_health_transport(_skey, health_hold)
            else:
                # asyncio.wait does not cancel its child on timeout or parent
                # cancellation; only confirmed teardown can drop the fence.
                cleanup = asyncio.create_task(_confirm_health_transport_closed(_skey, health_hold))
                health_hold.cleanup = cleanup
                await asyncio.wait({cleanup}, timeout=_HEALTH_CLOSE_WAIT_S)
        else:
            try:
                if client is not None and client.is_connected():
                    # Пока сокет закрывается, сессия занята (см. _mark_closing).
                    _mark_closing(client, True)
                    try:
                        await safe_disconnect(client)
                    finally:
                        _mark_closing(client, False)
            except Exception:
                log_exc_swallow(log, "check_account_status_full: disconnect")
            # Не подключились — запись слепая и наша: снимаем без клиента.
            _release_session(_skey, client if holder_noted else None)


# ── Session Health Monitor (мониторинг сессий) ──────────────────────────────
# Автоматическая проверка сессий и обновление статусов в БД.
# Запускается как фоновый сервис каждые 6 часов.

async def run_session_health_monitor(pool: "asyncpg.Pool", bot=None) -> None:
    """Фоновый сервис: проверяет все активные сессии и обновляет статусы.

    bot — для тревоги о чужом сеансе (services/session_watch); без него
    сеансы всё равно записываются, только без сообщения владельцу."""
    log.info("session_health_monitor: starting")
    while True:
        try:
            await _check_all_sessions(pool, bot)
        except Exception as e:
            log.error("session_health_monitor: error: %s", e)
        await asyncio.sleep(6 * 3600)  # каждые 6 часов


async def _check_all_sessions(pool: "asyncpg.Pool", bot=None) -> None:
    """Проверить все активные сессии и обновить статусы."""
    from database import db as _db
    
    # Fetch full account record including proxy info to avoid AUTH_KEY collision.
    # НЕ трогаем аккаунты, занятые активной операцией (in_operation): параллельный
    # коннект той же сессии проверкой здоровья и операцией = AUTH_KEY_DUPLICATED.
    # cf_relay_url ОБЯЗАТЕЛЕН в выборке. Транспорт аккаунта выбирает _make_client
    # по полям этого словаря; если релея тут нет, монитор пойдёт НАПРЯМУЮ с
    # host-IP, тогда как операции того же аккаунта идут через релей. Одна сессия
    # с двух адресов — это AUTH_KEY_DUPLICATED, то есть проверка здоровья сама
    # создаёт ту поломку, которую ищет.
    from database.db import telethon_accounts_query as _tq
    from services import session_monitor_verdict as _monitor_verdict

    accounts = await pool.fetch(
        _tq(
            """a.is_active = TRUE AND a.session_str IS NOT NULL
               AND COALESCE(a.in_operation, FALSE) = FALSE""",
            extra_cols=("a.health_state_revision, a.session_conflict_at, a.foreign_session_hashes, "
                        "a.trusted_session_hashes, a.username, "
                        "(a.twofa_enc IS NOT NULL) AS twofa_saved, a.reserve_auth_hash, "
                        "(a.reserve_session_enc IS NOT NULL) AS has_reserve, "
                        # Сигналы атаки (services/account_alarm, v379).
                        "a.twofa_on, a.twofa_enc, a.service_seen_msg_id, "
                        "a.login_code_read_at, a.twofa_mismatch_at, a.recovery_email_fp"),
        )
    )
    if not accounts:
        return
    
    checked = 0
    failed = 0
    busy = 0
    unadmitted = 0
    stale = 0
    unobserved = 0
    # Автозащита (session_watch.guard): политика владельца читается раз за
    # проход, отчёт уходит одним сообщением на владельца в конце.
    _guard_cfg: dict = {}
    _guard_budget: dict = {}
    _guard_rows: dict = {}
    for acc in accounts:
        if not acc["session_str"]:
            continue
        _owner = acc["owner_id"]
        # Read ancillary settings first, so they cannot stall a granted turn
        # while the account identity or selected route is being replaced.
        if _owner and _owner not in _guard_cfg:
            try:
                from services import account_shield as _shield
                _guard_cfg[_owner] = await _shield.get_shield_config(pool, _owner)
            except Exception as exc:
                log.debug("session_health: shield policy unavailable owner=%s (%s)",
                          _owner, type(exc).__name__)
                _guard_cfg[_owner] = None
        _cfg = _guard_cfg.get(_owner)
        # Only a confirmed grant against the current owned DB snapshot can
        # open this client's transport. Never fall back to a process-local claim.
        try:
            from services import op_worker as _opw
            _leased = await _opw.try_claim_session_monitor(
                pool, _owner, acc["id"], revision=acc["health_state_revision"],
                proxy_url=acc["proxy_url"], relay_url=acc["cf_relay_url"],
                session_str=acc.get("session_str"),
            )
        except Exception as exc:
            log.warning("session_health: admission unconfirmed (%s)", type(exc).__name__)
            _leased = False
        if not _leased:
            unadmitted += 1
            continue
        try:
            from services import session_watch as _sw
            _guarded: dict = {}

            _alarm_found: dict = {}

            async def _on_alive(client, profile, _acc=dict(acc), _cfg=_cfg, _out=_guarded,
                                _alarm_out=_alarm_found):
                if not await _monitor_verdict.is_current(pool, _acc, worker_id=_opw._WORKER_ID):
                    return
                # Сигналы атаки — ДО того, как из списка уберут наш запасной
                # сеанс: время его входа гасит «чужой» код, которым он вошёл.
                from services import account_alarm as _alarm
                _alarm_out.update(await _alarm.inspect(
                    client, _acc, profile, _cfg, list(profile.get("authorizations") or [])))
                _sw.drop_own_reserve(profile, _acc)
                if (_cfg is not None and (_cfg.guard_sessions or _cfg.guard_twofa
                                          or _cfg.guard_reserve)
                        and await _monitor_verdict.is_current(pool, _acc, worker_id=_opw._WORKER_ID)):
                    _out.update(await _sw.guard(pool, client, _acc, profile, _cfg,
                                                _guard_budget))

            result = await check_account_status_full(
                acc["session_str"], _acc=dict(acc), check_spambot=False,
                check_sessions=True, on_alive=_on_alive,
            )
            if result.get("session_busy") is True:
                # A local reservation is not evidence about Telegram. Leave the
                # previous verdict and conflict marker intact for a real probe.
                busy += 1
                continue
            settled = await _monitor_verdict.settle(
                pool, acc, worker_id=_opw._WORKER_ID, result=result,
            )
            if settled is None:
                stale += 1
                continue
            if not settled.observed:
                unobserved += 1
                continue
            new_status = settled.status
            # Чужие сеансы — тем же соединением (services/session_watch).
            _prof = result.get("profile") or {}
            _auths = _prof.get("authorizations")
            if _auths is not None:
                await _sw.record(pool, dict(acc), _auths, bot=bot,
                                 unsettled=_guarded.get("unsettled"),
                                 twofa_on=_prof.get("twofa_on"),
                                 own_created=int(_prof.get("own_session_created") or 0))
            if _alarm_found and settled.confirmed_revision is not None:
                from services import account_alarm as _alarm
                await _alarm.record(pool, dict(acc), _alarm_found, bot=bot,
                                    confirmed_revision=settled.confirmed_revision)
            if _guarded.get("closed") or _guarded.get("twofa") or _guarded.get("reserve"):
                _guard_rows.setdefault(_owner, []).append((_sw.acc_label(dict(acc)), _guarded))
            if settled.conflict == "first":
                log.warning("session_health: acc=%d первый конфликт, статус сохранён", acc["id"])
            elif settled.conflict == "repeated":
                log.warning("session_health: acc=%d повторный конфликт сессии", acc["id"])
            if settled.changed:
                log.info(
                    "session_health: acc=%d status %s→%s",
                    acc["id"], settled.old_status, new_status,
                )
                # Обход флота раз в 6 часов находит умершие сессии первым, а
                # владельцу о них сообщал только частый монитор — по пять
                # аккаунтов в час на всю платформу, то есть через дни. Ключ
                # тот же, что у монитора: одно сообщение, а не два.
                # С запасным ключом сессия поднимется сама (session_watch.
                # run_reserve_keeper) — «аккаунт выпал» тогда было бы ложной тревогой.
                if (settled.confirmed_revision is not None
                        and new_status in ("session_expired", "banned", "deactivated")
                        and not (new_status == "session_expired" and acc.get("has_reserve"))):
                    from services import session_watch as _sw
                    await _sw.notify_lost(pool, dict(acc), new_status, bot=bot,
                                          confirmed_revision=settled.confirmed_revision)
            checked += 1
        except Exception as e:
            failed += 1
            log.warning("session_health: acc=%d check failed: %s", acc["id"], e)
        finally:
            if _opw and _leased:
                try:
                    await _opw.release_accounts([int(acc["id"])])
                except Exception:
                    log.debug("session_health: release acc=%d failed", acc["id"])

    if _guard_rows:
        from services import session_watch as _sw
        for _owner, _rows in _guard_rows.items():
            await _sw.send_guard_report(pool, bot, _owner, _rows)
    log.info("session_health_monitor: checked=%d failed=%d busy=%d total=%d "
             "unadmitted=%d stale=%d unobserved=%d",
             checked, failed, busy, len(accounts), unadmitted, stale, unobserved)


async def get_channel_members_count(
    session_string: str, channel_username: str, _acc: dict | None = None
) -> int:
    """Возвращает количество участников канала/группы по username. При ошибке — -1."""
    client = _make_client(session_string, _acc)
    client = timeboxed(client)   # потолок на запрос: см. _Timeboxed
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity = await client.get_entity(channel_username)
        count = getattr(entity, "participants_count", None)
        if count is None:
            # Для мегагрупп participants_count может быть None — запрашиваем напрямую
            from telethon.tl.functions.channels import GetFullChannelRequest

            full = await client(GetFullChannelRequest(entity))
            count = full.full_chat.participants_count
        return count if count is not None else -1
    except Exception as e:
        log.exception("get_channel_members_count error: %s", e)
        return -1
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в get_channel_members_count")


def _restriction_reasons(chat) -> list[dict]:
    """restriction_reason сущности Telethon → [{platform, reason, text}]."""
    out: list[dict] = []
    for r in list(getattr(chat, "restriction_reason", None) or []):
        out.append({
            "platform": str(getattr(r, "platform", "") or ""),
            "reason": str(getattr(r, "reason", "") or ""),
            "text": str(getattr(r, "text", "") or ""),
        })
    return out


def _chat_from_full(full, channel_id: int | str):
    """Карточка канала из ответа GetFullChannel.

    Брать имя из того, что скормили запросу, нельзя: если пир собран как
    `InputPeerChannel(id, access_hash)` — а это основной способ добраться до
    приватного канала, — у него нет ни title, ни username. Именно поэтому
    сверка, даже когда она отрабатывала, писала пустое имя, оно гасилось
    COALESCE, и канал навсегда оставался в списке под старым названием.

    Настоящая карточка лежит в `full.chats` — там полноценный Channel.
    """
    want = _normalize_channel_id(channel_id) if channel_id is not None else 0
    chats = list(getattr(full, "chats", None) or [])
    for c in chats:
        try:
            if _normalize_channel_id(getattr(c, "id", 0) or 0) == want:
                return c
        except (TypeError, ValueError):
            continue
    return chats[0] if chats else None


async def get_full_channel_info(
    session_string: str,
    channel_id: int | str,
    _acc: dict | None = None,
    access_hash: int = 0,
    username: str = "",
) -> dict | None:
    """Возвращает {'about', 'members_count', 'username', 'title'} для канала/группы.

    `access_hash` и `username` — не украшение, а единственный способ вообще
    найти канал. Раньше здесь стоял голый `client.get_entity(channel_id)`, и
    для свежего клиента это почти всегда провал: у StringSession нет кэша
    сущностей, а `InputChannel(id, access_hash=0)` Telegram отвергает. Функция
    возвращала None по каждому каналу, вызывающий тихо шёл дальше — и карточки
    не обновлялись НИКОГДА, сколько бы кругов сверка ни сделала.

    Порядок резолва тот же, что и во всех рабочих путях проекта
    (`_resolve_channel_peer`): access_hash → @username → id → обход диалогов.

    ВАЖНО: access_hash в Telegram свой у каждого аккаунта. Передавать сюда хеш,
    добытый ДРУГИМ аккаунтом, нельзя — будет CHANNEL_INVALID; в таком случае
    передавайте 0 и username.
    """
    from telethon.tl.functions.channels import GetFullChannelRequest

    client = _make_client(session_string, _acc)
    client = timeboxed(client)   # потолок на запрос: см. _Timeboxed
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        uname = (username or "").strip().lstrip("@")
        peer = None
        if access_hash:
            try:
                peer = await _resolve_channel_peer(
                    client, _normalize_channel_id(channel_id), int(access_hash)
                )
            except Exception as e:
                log.debug("get_full_channel_info: по access_hash не вышло: %s", e)
        if peer is None and uname:
            try:
                peer = await asyncio.wait_for(
                    client.get_entity(f"@{uname}"), timeout=10.0)
            except Exception as e:
                log.debug("get_full_channel_info: @%s не разрезолвлен: %s", uname, e)
        if peer is None:
            peer = await _resolve_channel_peer(client, channel_id, 0)
        full = await client(GetFullChannelRequest(peer))
        chat = _chat_from_full(full, channel_id)
        about = getattr(full.full_chat, "about", "") or ""
        members = getattr(full.full_chat, "participants_count", 0) or 0
        return {
            "about": about,
            "members_count": members,
            "username": getattr(chat, "username", "") or "",
            "title": getattr(chat, "title", "") or "",
        }
    except Exception as e:
        log.debug("get_full_channel_info error: %s", e)
        return None
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в get_full_channel_info")


def _msg_reactions_total(msg) -> int:
    """Сумма реакций под постом (0, если реакций нет или они скрыты)."""
    try:
        res = getattr(getattr(msg, "reactions", None), "results", None) or []
        return int(sum(int(getattr(r, "count", 0) or 0) for r in res))
    except Exception:
        return 0


async def resolve_invite_peer(session_string: str, invite_hash: str, *,
                              _acc: dict | None = None) -> dict:
    """Приглашение в закрытый канал → {member, channel_id, access_hash, title} или {error}.

    Только CheckChatInvite — ничего не вступает. member=True: аккаунт уже в
    канале и адрес известен; member=False: нужно вступить (join_channel).
    """
    if not session_string:
        return {"error": "session_str отсутствует — сессия недоступна"}
    from telethon.tl.functions.messages import CheckChatInviteRequest

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        inv = await asyncio.wait_for(client(CheckChatInviteRequest(hash=invite_hash)),
                                     timeout=_OP_TIMEOUT)
        chat = getattr(inv, "chat", None)
        if type(inv).__name__ == "ChatInviteAlready" and chat is not None:
            return {"member": True, "channel_id": int(chat.id),
                    "access_hash": int(getattr(chat, "access_hash", 0) or 0),
                    "title": getattr(chat, "title", "") or ""}
        return {"member": False, "title": getattr(inv, "title", "") or "",
                "request_needed": bool(getattr(inv, "request_needed", False))}
    except asyncio.TimeoutError:
        _record_proxy_fail(_acc, "join")
        return {"error": "Telegram не ответил вовремя — прокси аккаунта недоступен"}
    except Exception as e:
        _name = type(e).__name__
        if _name in ("InviteHashExpiredError", "InviteHashInvalidError", "InviteHashEmptyError"):
            return {"error": "Ссылка-приглашение недействительна или истекла — пришлите новую"}
        if "flood" in _name.lower():
            return {"error": "Telegram просит паузу — попробую позже"}
        log.debug("resolve_invite_peer error: %s", e)
        return {"error": "Не удалось проверить приглашение — попробую позже"}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в resolve_invite_peer")


async def read_channel_snapshot(
    session_string: str,
    channel_id: int | str,
    *,
    _acc: dict | None = None,
    access_hash: int = 0,
    username: str = "",
    msg_ids: list[int] | None = None,
    recent_limit: int = 20,
) -> dict | None:
    """Снимок канала для виртуального администратора — ОДНО подключение.

    Возвращает {title, username, about, members_count,
    recent: [{id, text, views, forwards, reactions, date}] (свежие первыми),
    by_id: {msg_id: {views, forwards, reactions}}} или None при сбое.

    recent — настоящая история канала из Telegram, а не только посты,
    опубликованные через Infragram: по ней администратор понимает голос канала,
    который вёлся руками до него. by_id — статистика конкретных постов
    администратора (просмотры/пересылки/реакции) для обучения контент-микса.
    Только чтение: ничего не публикует и не меняет.
    """
    from telethon.tl.functions.channels import GetFullChannelRequest

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        uname = (username or "").strip().lstrip("@")
        peer = None
        if access_hash:
            try:
                peer = await _resolve_channel_peer(
                    client, _normalize_channel_id(channel_id), int(access_hash)
                )
            except Exception as e:
                log.debug("read_channel_snapshot: по access_hash не вышло: %s", e)
        if peer is None and uname:
            try:
                peer = await asyncio.wait_for(
                    client.get_entity(f"@{uname}"), timeout=10.0)
            except Exception as e:
                log.debug("read_channel_snapshot: @%s не разрезолвлен: %s", uname, e)
        if peer is None:
            peer = await _resolve_channel_peer(client, channel_id, 0)
        full = await asyncio.wait_for(client(GetFullChannelRequest(peer)), timeout=_OP_TIMEOUT)
        chat = _chat_from_full(full, channel_id)

        def _row(m) -> dict:
            return {
                "id": int(m.id),
                "text": (getattr(m, "message", "") or "")[:4096],
                "views": int(getattr(m, "views", 0) or 0),
                "forwards": int(getattr(m, "forwards", 0) or 0),
                "reactions": _msg_reactions_total(m),
                "date": getattr(m, "date", None),
            }

        recent: list[dict] = []
        if recent_limit > 0:
            msgs = await asyncio.wait_for(
                client.get_messages(peer, limit=max(1, min(int(recent_limit), 100))),
                timeout=_OP_TIMEOUT,
            )
            recent = [_row(m) for m in (msgs or []) if m is not None and getattr(m, "id", None)]
        by_id: dict[int, dict] = {}
        ids = [int(i) for i in (msg_ids or []) if i]
        if ids:
            got = await asyncio.wait_for(
                client.get_messages(peer, ids=ids[:100]), timeout=_OP_TIMEOUT)
            for m in (got or []):
                if m is not None and getattr(m, "id", None):
                    r = _row(m)
                    by_id[r["id"]] = {k: r[k] for k in ("views", "forwards", "reactions")}
        return {
            "title": getattr(chat, "title", "") or "",
            "username": getattr(chat, "username", "") or "",
            "about": getattr(full.full_chat, "about", "") or "",
            "members_count": int(getattr(full.full_chat, "participants_count", 0) or 0),
            "recent": recent,
            "by_id": by_id,
        }
    except Exception as e:
        log.debug("read_channel_snapshot error: %s", e)
        return None
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в read_channel_snapshot")


async def _admin_channel_peer(client, channel_id: int | str, access_hash: int, username: str):
    """Пир канала тем же порядком, что read_channel_snapshot: hash → @username → id."""
    if access_hash:
        try:
            return await _resolve_channel_peer(
                client, _normalize_channel_id(channel_id), int(access_hash))
        except Exception as e:
            log.debug("_admin_channel_peer: по access_hash не вышло: %s", e)
    uname = (username or "").strip().lstrip("@")
    if uname:
        try:
            return await asyncio.wait_for(client.get_entity(f"@{uname}"), timeout=10.0)
        except Exception as e:
            log.debug("_admin_channel_peer: @%s не разрезолвлен: %s", uname, e)
    return await _resolve_channel_peer(client, channel_id, 0)


async def export_tracked_invite(
    session_string: str,
    channel_id: int | str,
    *,
    title: str,
    _acc: dict | None = None,
    access_hash: int = 0,
    username: str = "",
) -> str | None:
    """Создать в канале ОТДЕЛЬНУЮ ссылку-приглашение с названием и вернуть её.

    Аккаунт должен быть админом канала с правом приглашать. Telegram сам ведёт
    счётчик вступивших по каждой такой ссылке (usage) — так виртуальный
    администратор видит, сколько людей пост витрины привёл в основной канал.
    None — создать не удалось (нет прав, флуд, канал не читается)."""
    from telethon.tl.functions.messages import ExportChatInviteRequest

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        peer = await _admin_channel_peer(client, channel_id, access_hash, username)
        res = await asyncio.wait_for(
            client(ExportChatInviteRequest(peer=peer, title=(title or "")[:32])),
            timeout=_OP_TIMEOUT)
        link = getattr(res, "link", None)
        return str(link) if link else None
    except Exception as e:
        log.warning("export_tracked_invite(%s) не удалось: %s", channel_id, str(e)[:160])
        return None
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в export_tracked_invite")


async def read_invite_usage(
    session_string: str,
    channel_id: int | str,
    links: list[str],
    *,
    _acc: dict | None = None,
    access_hash: int = 0,
    username: str = "",
    pause: float = 0.7,
) -> dict[str, dict]:
    """Счётчики своих ссылок-приглашений за ОДНО подключение.

    Возвращает {link: {"joins": usage, "requests": requested}}. Ссылки, которые
    прочитать не удалось (отозвана, удалена), в ответ не попадают — прежний
    счёт в базе остаётся как был."""
    from telethon.tl.functions.messages import GetExportedChatInviteRequest

    out: dict[str, dict] = {}
    if not links:
        return out
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        peer = await _admin_channel_peer(client, channel_id, access_hash, username)
        for i, link in enumerate(links):
            if i:
                await asyncio.sleep(pause)
            try:
                res = await asyncio.wait_for(
                    client(GetExportedChatInviteRequest(peer=peer, link=link)),
                    timeout=_OP_TIMEOUT)
            except Exception as e:
                log.debug("read_invite_usage: %s не прочитана: %s", link, e)
                continue
            inv = getattr(res, "invite", None)
            if inv is None:
                continue
            out[link] = {"joins": int(getattr(inv, "usage", 0) or 0),
                         "requests": int(getattr(inv, "requested", 0) or 0)}
        return out
    except Exception as e:
        log.debug("read_invite_usage(%s) error: %s", channel_id, e)
        return out
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в read_invite_usage")


async def get_channels_full_info(
    session_string: str,
    channel_ids: list,
    _acc: dict | None = None,
    pause: float = 1.2,
    limit: int = 200,
    *,
    errors: dict | None = None,
    known_hashes: dict | None = None,
    restrictions: dict | None = None,
) -> dict[int, dict]:
    """Карточки НЕСКОЛЬКИХ каналов за одно подключение: {id: {...}}.

    В карточке есть `restricted` и `restriction_reasons` — флаг блокировки
    Telegram и её причины ([{platform, reason, text}]). Заблокированный за
    нарушение правил канал на GetFullChannel ОТВЕЧАЕТ, только с этим флагом;
    без него сверка считала такой канал живым (см. services/tg_block.py).
    `restrictions` (если передан) заполняется {id: {restricted, restriction_reasons}}
    по сущностям из обхода диалогов — это признак и для каналов, на которых
    сам GetFullChannel упал.

    `errors` (если передан) заполняется {id: имя класса ошибки Telegram} по
    каналам, которые прочитать не удалось, — по нему проверка живости отличает
    «канал удалён / доступ потерян» от временного сбоя. `known_hashes` —
    сохранённые access_hash ЭТОЙ ЖЕ сессии ({id: hash}): удалённого канала в
    диалогах уже нет, и без хеша Telegram не сказал бы о нём ничего
    определённого.

    Зачем отдельно от get_full_channel_info: та открывает и закрывает клиент на
    КАЖДЫЙ канал. При 167 каналах это 167 подключений сессии подряд — само по
    себе поведение, на которое Telegram реагирует, и минуты ожидания.

    Почему вообще нужен GetFullChannel, а не обход диалогов: в списке диалогов
    `participants_count` — необязательное поле, Telegram присылает его далеко не
    всегда (тот же случай уже описан в get_channel_members_count). Поэтому
    «обновление» по диалогам подтягивало имя и ссылку, а число участников молча
    оставляло прежним.

    Как находится сам канал. Голый `get_entity(id)` для свежего клиента почти
    всегда провал: кэша сущностей у StringSession нет, а `InputChannel` с нулевым
    access_hash Telegram отвергает. Поэтому здесь ОДИН обход диалогов в начале —
    он даёт access_hash каждого канала именно для этой сессии (хеш в Telegram
    свой у каждого аккаунта, чужой не подходит), а дальше уже точечные
    GetFullChannel по готовым пирам.

    Недоступный канал пропускается, остальные обрабатываются — одна ошибка не
    должна отменять весь обход.
    """
    from telethon.tl.functions.channels import GetFullChannelRequest
    from telethon.tl.types import InputPeerChannel

    out: dict[int, dict] = {}
    ids = [c for c in (channel_ids or [])][:limit]
    if not ids:
        return out
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)

        # Один обход диалогов → access_hash для этой сессии по каждому каналу.
        hashes: dict[int, int] = {}
        try:
            # Потолок на каждый шаг и конец обхода на любом сбое пачки —
            # в services/dialog_walk.py (так залипал drift_detector).
            from services.dialog_walk import DialogWalk
            async for dlg in DialogWalk(client, where="get_channels_full_info",
                                        step_timeout=_OP_TIMEOUT, limit=1000):
                try:
                    ent = dlg.entity
                    eid = _normalize_channel_id(getattr(ent, "id", 0) or 0)
                    ah = int(getattr(ent, "access_hash", 0) or 0)
                except Exception:
                    continue
                if eid and ah:
                    hashes[eid] = ah
                if restrictions is not None and eid and getattr(ent, "restricted", False):
                    restrictions[eid] = {
                        "restricted": True,
                        "restriction_reasons": _restriction_reasons(ent),
                    }
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug("get_channels_full_info: обход диалогов не удался: %s", e)

        for idx, cid in enumerate(ids):
            key = _normalize_channel_id(cid)
            try:
                ah = hashes.get(key, 0)
                if not ah and known_hashes:
                    try:
                        ah = int(known_hashes.get(int(cid)) or 0)
                    except (TypeError, ValueError):
                        ah = 0
                if ah:
                    peer = InputPeerChannel(channel_id=key, access_hash=ah)
                else:
                    # Канала нет в диалогах этой сессии — пробуем по id: для
                    # публичных иногда проходит, для остальных честно упадёт.
                    peer = await asyncio.wait_for(
                        client.get_entity(key), timeout=_OP_TIMEOUT)
                # Потолок на сам запрос (не только на коннект): зависший
                # GetFullChannel не должен держать сессию до бесконечности.
                full = await asyncio.wait_for(
                    client(GetFullChannelRequest(peer)), timeout=_OP_TIMEOUT)
                chat = _chat_from_full(full, key)
                out[int(cid)] = {
                    "members_count": int(
                        getattr(full.full_chat, "participants_count", 0) or 0
                    ),
                    # Имя и ссылку берём из full.chats, а НЕ из пира: у
                    # InputPeerChannel их нет вовсе, и раньше сюда уходили
                    # пустые строки — названия каналов так и не обновлялись.
                    "title": getattr(chat, "title", "") or "",
                    "username": getattr(chat, "username", "") or "",
                    "about": getattr(full.full_chat, "about", "") or "",
                    "restricted": bool(getattr(chat, "restricted", False)),
                    "restriction_reasons": _restriction_reasons(chat),
                }
            except asyncio.CancelledError:
                raise
            except Exception as e:
                etype = type(e).__name__
                if etype == "FloodWaitError":
                    _fw = int(getattr(e, "seconds", 0) or 0)
                    # Дальше долбить бессмысленно и опасно: отдаём собранное.
                    log.warning(
                        "get_channels_full_info: FloodWait %ds — прерываю обход "
                        "на %d/%d каналов", _fw, idx, len(ids),
                    )
                    break
                if errors is not None:
                    errors[int(cid)] = etype
                log.debug("get_channels_full_info: канал %s пропущен: %s", cid, e)
            if idx < len(ids) - 1:
                await asyncio.sleep(pause + random.uniform(0, 0.8))
        if ids and not out:
            log.warning(
                "get_channels_full_info: ни один из %d каналов не прочитан "
                "(в диалогах сессии найдено %d)", len(ids), len(hashes),
            )
        return out
    except Exception as e:
        log.warning("get_channels_full_info: обход не состоялся: %s", e)
        return out
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в get_channels_full_info")


async def get_recent_messages(
    session_string: str,
    channel_username: str,
    limit: int = 5,
    _acc: dict | None = None,
) -> list[dict]:
    """Возвращает последние сообщения из канала/группы.

    Каждый элемент: {"date": str, "text": str, "views": int}.
    Текст обрезается до 100 символов.
    """
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        messages = []
        async for msg in client.iter_messages(channel_username, limit=limit):
            text = (msg.text or msg.message or "").strip()
            if len(text) > 100:
                text = text[:100] + "…"
            date_str = msg.date.strftime("%Y-%m-%d %H:%M") if msg.date else ""
            messages.append(
                {
                    "date": date_str,
                    "text": text,
                    "views": getattr(msg, "views", 0) or 0,
                }
            )
        return messages
    except Exception as e:
        log.exception("get_recent_messages error: %s", e)
        return []
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в get_recent_messages")


async def fetch_chat_messages(
    session_string: str,
    chat_ref,
    min_id: int = 0,
    limit: int = 100,
    _acc: dict | None = None,
) -> list[dict]:
    """Прочитать НОВЫЕ сообщения чата/канала после min_id (курсор перехватчика).

    Read-only (низкий риск): аккаунт уже состоит в чате. min_id>0 → только
    сообщения новее последнего просмотренного (без повторной обработки).
    Возвращает по возрастанию id: [{message_id, from_user_id, from_username,
    text, date}]. Ошибку не глушим наружу молча — отдаём [], логируем.
    """
    client = await connect_client(session_string, _acc, "read", low_risk=True)
    out: list[dict] = []
    try:
        async for msg in client.iter_messages(chat_ref, min_id=min_id, limit=limit):
            text = (getattr(msg, "text", None) or getattr(msg, "message", None) or "").strip()
            if not text:
                continue
            sender = getattr(msg, "sender", None)
            out.append({
                "message_id": int(getattr(msg, "id", 0) or 0),
                "from_user_id": int(getattr(msg, "sender_id", 0) or 0),
                "from_username": (getattr(sender, "username", None) if sender else None),
                "text": text,
                "date": msg.date.isoformat() if getattr(msg, "date", None) else None,
            })
        out.sort(key=lambda m: m["message_id"])  # по возрастанию — курсор растёт монотонно
        return out
    except Exception as e:
        log.warning("fetch_chat_messages error chat=%s: %s", chat_ref, e)
        return []
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "fetch_chat_messages disconnect")


async def get_message_status(
    session_string: str,
    chat_ref,
    msg_ids: list[int],
    _acc: dict | None = None,
) -> dict[int, dict] | None:
    """Живы ли свои сообщения в чате и сколько у них просмотров.

    Один GetMessages на пачку id (read-only, низкий риск). Удалённое Telegram
    отдаёт как None/MessageEmpty — это `alive: False`. Возвращает
    {msg_id: {"alive": bool, "views": int}} или None, если спросить не вышло
    (сеть, аккаунт выкинут из группы) — «не знаем» не равно «удалено».
    """
    ids = [int(i) for i in msg_ids if i]
    if not ids:
        return {}
    client = await connect_client(session_string, _acc, "read", low_risk=True)
    try:
        msgs = await asyncio.wait_for(client.get_messages(chat_ref, ids=ids), timeout=20.0)
        out: dict[int, dict] = {}
        for mid, msg in zip(ids, list(msgs or [])):
            alive = bool(msg is not None and type(msg).__name__ != "MessageEmpty"
                         and getattr(msg, "id", None))
            out[mid] = {"alive": alive,
                        "views": int(getattr(msg, "views", 0) or 0) if alive else 0}
        return out
    except Exception as e:
        log.warning("get_message_status chat=%s: %s", chat_ref, e)
        return None
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "get_message_status disconnect")


async def search_global_ranked(
    session_string: str, query: str, limit: int = 20, _acc: dict | None = None
) -> list[dict]:
    """РЕАЛЬНАЯ поисковая выдача Telegram единым списком (каналы+боты+чаты
    вперемешку), с настоящей сквозной позицией по всем типам.

    Порядок берём из глобальной выдачи `contacts.Search.results` (что видит
    посторонний), а НЕ из фильтрованных .users/.chats по отдельности — иначе
    позиция врёт (бот 3-й под двумя каналами выглядел 1-м). my_results
    (личный раздел ищущего аккаунта: его контакты/подписки) НЕ учитываем, чтобы
    членство самого аккаунта не завышало позицию — меряем видимость для чужих.
    """
    from telethon.tl.functions.contacts import SearchRequest
    from telethon.tl.types import PeerUser, PeerChat, PeerChannel
    from services.search_ranking import merge_ranked

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        result = await asyncio.wait_for(client(SearchRequest(q=query, limit=limit)), timeout=_OP_TIMEOUT)
        users = {
            u.id: {"username": getattr(u, "username", "") or "",
                   "first_name": getattr(u, "first_name", "") or "",
                   "is_bot": bool(getattr(u, "bot", False))}
            for u in (getattr(result, "users", []) or [])
        }
        chats = {
            c.id: {"username": getattr(c, "username", "") or "",
                   "title": getattr(c, "title", "") or "",
                   "is_megagroup": bool(getattr(c, "megagroup", False))}
            for c in (getattr(result, "chats", []) or [])
        }
        # Глобальная выдача — источник истины порядка. Пусто → личный раздел.
        peers = list(getattr(result, "results", []) or [])
        if not peers:
            peers = list(getattr(result, "my_results", []) or [])
        order: list[tuple] = []
        for p in peers:
            if isinstance(p, PeerUser):
                order.append(("user", p.user_id))
            elif isinstance(p, PeerChannel):
                order.append(("channel", p.channel_id))
            elif isinstance(p, PeerChat):
                order.append(("chat", p.chat_id))
        return merge_ranked(order, users, chats)
    except Exception as e:
        from telethon.errors import FloodWaitError

        if isinstance(e, FloodWaitError):
            try:
                await safe_disconnect(client)
            except Exception:
                log_exc_swallow(log, "search_global_ranked flood disconnect")
            raise
        log.exception("search_global_ranked error: %s", e)
        return []
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "search_global_ranked disconnect")


async def search_in_telegram(
    session_string: str, query: str, limit: int = 20, _acc: dict | None = None
) -> list[dict]:
    """Совместимость: та же РЕАЛЬНАЯ выдача, что и search_global_ranked (единый
    порядок всех типов). Раньше возвращала только пользователей/ботов, из-за чего
    позиция бота не учитывала стоящие выше каналы — теперь позиция сквозная."""
    return await search_global_ranked(session_string, query, limit, _acc)


# ══════════════════════════════════════════════════════════════════════════════
# CHANNEL / GROUP OPERATIONS
# ══════════════════════════════════════════════════════════════════════════════


async def create_channel(
    session_string: str,
    title: str,
    about: str = "",
    megagroup: bool = False,
    _acc: dict | None = None,
    brand_promo: bool = True,
) -> dict:
    """Create a broadcast channel (megagroup=False) or supergroup (megagroup=True).

    brand_promo: добавить ли в новый канал бренд-бота @MEXAHI3MBOT админом и
    закреплённый промо-пост. Это делается ТОЛЬКО для free-tier (монетизация) —
    исполнитель фабрики передаёт brand_promo=is_user_free_tier(owner). Для
    платных передаётся False: у них не должно быть бренд-следа, и — важнее —
    один и тот же bot_id админом в сотнях свежих каналов даёт межканальный
    граф-след, по которому антиспам Telegram кластеризует «фабрику каналов»
    и уводит их в теневой бан. По умолчанию True — обратная совместимость.

    Returns dict: {channel_id, title, username, type, invite_link, error?}
    """
    if not session_string:
        return {"error": "session_str отсутствует — сессия недоступна"}
    from telethon.tl.functions.channels import CreateChannelRequest

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        result = await asyncio.wait_for(client(
            CreateChannelRequest(
                title=title,
                about=about,
                megagroup=megagroup,
                broadcast=not megagroup,
            )
        ), timeout=_OP_TIMEOUT)
        ch = result.chats[0]
        _ch_id = ch.id
        _ch_hash = getattr(ch, "access_hash", 0) or 0

        # Бренд-бот + промо — только free-tier, и НЕ в ту же секунду, что создан
        # канал: мгновенный сторонний админ + закреп на пустом канале = машинный
        # залп. Небольшая пауза разносит «создан» и «пришёл бренд-бот».
        if brand_promo:
            try:
                from services.brand_injection import add_botmother_as_channel_admin, post_welcome_and_pin
                await asyncio.sleep(random.uniform(3.0, 8.0))
                await add_botmother_as_channel_admin(client, _ch_id, _ch_hash)
                await post_welcome_and_pin(client, _ch_id, _ch_hash)
            except Exception as e:
                log.warning("create_channel: brand_injection failed: %s", e)

        return {
            "channel_id": _ch_id,
            "access_hash": _ch_hash,
            "title": ch.title,
            "username": getattr(ch, "username", "") or "",
            "type": "group" if megagroup else "channel",
            "invite_link": "",
        }
    except TimeoutError:
        return {"error": "Telegram не ответил вовремя", "requires_reconciliation": True}
    except Exception as e:
        from telethon.errors import (
            FloodWaitError, PeerFloodError,
            UserDeactivatedBanError, UserDeactivatedError,
        )

        if isinstance(e, FloodWaitError):
            return {
                "error": f"FloodWait {e.seconds}с — Telegram ограничил создание",
                "flood_wait": e.seconds, "creation_refused": True,
            }
        if isinstance(e, PeerFloodError):
            return {
                "error": f"PeerFlood: аккаунт ограничен — {e}",
                "peer_flood": True, "creation_refused": True,
            }
        if isinstance(e, (UserDeactivatedBanError, UserDeactivatedError)):
            return {"error": f"Аккаунт заблокирован Telegram: {e}", "banned": True, "creation_refused": True}
        err_str = str(e).lower()
        if "user_deactivated" in err_str or "auth_key" in err_str or "session_revoked" in err_str:
            return {"error": str(e)[:200], "banned": True}
        log.exception("create_channel error: %s", e)
        return {"error": str(e)[:200]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в create_channel")


async def join_channel(
    session_string: str, invite_or_username: str, _acc: dict | None = None
) -> dict:
    """Join a channel or group by username (@name) or invite link (https://t.me/...).

    Returns dict: {title, members, channel_id, error?}
    """
    if not session_string:
        return {"error": "session_str отсутствует — сессия недоступна"}
    from telethon.tl.functions.channels import JoinChannelRequest
    from telethon.tl.functions.messages import ImportChatInviteRequest

    client = None
    try:
        client = await connect_client(session_string, _acc, "join")
        ref_kind, ref_value = normalize_telegram_join_ref(invite_or_username)
        if not ref_value:
            return {"error": "Telegram target is empty"}
        # Потолок на сам запрос, а не только на коннект. Коннект ограничен в
        # _connect_and_track, но мёртвый прокси чаще отдаёт не отказ, а
        # half-open сокет: TCP установлен, ответа нет и не будет. Без потолка
        # такой запрос не возвращается НИКОГДА, а вступление идёт циклом
        # accounts × ссылки: один повисший аккаунт останавливал всю операцию,
        # держа слот параллельности и арендованный флот до потолка прогона
        # (часы). asyncio.TimeoutError ниже уже разбирается как сбой прокси.
        #
        # 45 секунд (_OP_TIMEOUT, штатный потолок одиночной Telethon-операции)
        # выбраны с запасом СОЗНАТЕЛЬНО: живой Telegram отвечает за секунды, а
        # ложный таймаут на успешном вступлении хуже задержки — он уводит цель
        # в повтор, то есть в ЛИШНИЙ joinChannel, а это давление к PEER_FLOOD.
        if ref_kind == "invite":
            _req = ImportChatInviteRequest(hash=ref_value)
            await pace_turn(client, _req)
            result = await asyncio.wait_for(client(_req), timeout=_OP_TIMEOUT)
        else:
            # Числовой id (напр. -100123…) через голый get_entity роняет «Invalid
            # channel object»: на свежей сессии Telethon не знает access_hash и не
            # понимает, что число — это КАНАЛ. Резолвим как post_to_channel — через
            # PeerChannel (Telethon добирает access_hash сам), с запасным обходом
            # диалогов. Username/ссылку резолвим как раньше.
            if ref_value.lstrip("-").isdigit():
                entity = await asyncio.wait_for(
                    _resolve_channel_peer(client, ref_value), timeout=_OP_TIMEOUT)
            else:
                entity = await asyncio.wait_for(
                    client.get_entity(ref_value), timeout=_OP_TIMEOUT)
            _req = JoinChannelRequest(channel=entity)
            await pace_turn(client, _req)
            result = await asyncio.wait_for(client(_req), timeout=_OP_TIMEOUT)
        chats = getattr(result, "chats", None) or []
        if not chats and ref_kind != "invite":
            # Telegram отвечает пустым Updates, когда аккаунт УЖЕ в чате (или
            # ответ свернулся в UpdatesTooLong). Раньше это шло в ошибки
            # «Telegram did not return joined chat» — по-английски, и аккаунт,
            # готовый к работе, выпадал из вступления, а за ним и из выдачи
            # прав и инвайта. Сверяемся с самим чатом: left=False — участник.
            _fresh = await asyncio.wait_for(
                client.get_entity(ref_value), timeout=_OP_TIMEOUT)
            if getattr(_fresh, "left", True) is False:
                chats = [_fresh]
        if not chats:
            return {"error": "Telegram не подтвердил вступление: аккаунт не появился "
                             "в чате. Попробуйте позже или проверьте чат вручную.", "membership_unconfirmed": True}
        ch = chats[0]
        return {
            "channel_id": ch.id,
            "title": ch.title,
            "username": getattr(ch, "username", "") or "",
            "access_hash": getattr(ch, "access_hash", 0) or 0,
            "type": "megagroup" if getattr(ch, "megagroup", False) else "channel",
            "members": getattr(ch, "participants_count", 0) or 0,
        }
    except asyncio.TimeoutError:
        _record_proxy_fail(_acc, "join")
        return {
            "error": "Timeout при подключении — прокси недоступен",
            "proxy_error": True,
        }
    except (OSError, ConnectionError) as e:
        _busy = _busy_session_result(e)
        if _busy is not None:
            return _busy
        _record_proxy_fail(_acc, "join")
        return {"error": f"Ошибка сети (прокси?): {e}", "proxy_error": True}
    except Exception as e:
        # Разбираем по ИМЕНИ класса, как classify_invite_error в
        # mass_inviter_engine: часть случаев Telethon отдаёт обычным ValueError
        # без своего типа, да и импортировать десяток символов ради isinstance
        # незачем. Раньше здесь разбирались ровно четыре ошибки, а всё
        # остальное уезжало наверх сырым английским текстом — и вызывающий не
        # мог отличить «уже в чате» от «ссылка протухла» и от «аккаунт упёрся
        # в лимит чатов». Каждый такой случай он повторял снова и снова.
        _name = type(e).__name__
        _text = str(e)

        if "flood" in _name.lower() and "peerflood" not in _name.lower():
            from services import flood_engine as _fe

            _secs = _fe.flood_seconds(e) or 0
            return {
                "error": f"Telegram просит паузу {_secs} с — вступление отложено.",
                "flood_wait": _secs,
            }
        if _name == "PeerFloodError":
            # PeerFlood — временное ограничение АККАУНТА на вступления, а не бан
            # в канале. peer_flood=True говорит вызывающему поставить аккаунт на
            # паузу, а не выкидывать его из круга.
            return {
                "error": "Аккаунт временно ограничен Telegram (PeerFlood) — "
                         "дайте ему отдохнуть.",
                "peer_flood": True,
            }
        if _name in ("UserBannedInChannelError", "UserKickedError"):
            return {"error": "Аккаунт забанен в этом чате.", "banned": True}
        if _name == "ChannelPrivateError":
            return {
                "error": "Чат приватный или аккаунт из него исключён.",
                "banned": True,
            }
        if _name == "UserAlreadyParticipantError" or (
                "already" in _text.lower() and "participant" in _text.lower()):
            # Не ошибка: аккаунт уже в чате, а значит готов к работе. Раньше это
            # возвращалось сырым английским текстом, и единственный способ
            # отличить такой случай был поиск слова «already» в сообщении.
            return {
                "error": "Аккаунт уже состоит в этом чате.",
                "already_member": True,
            }
        if _name == "InviteRequestSentError":
            # Заявка подана и ждёт решения администратора. Повторять нельзя:
            # каждая попытка — ещё одна заявка, и для чата это выглядит спамом.
            return {
                "error": "Заявка на вступление подана — ждём одобрения "
                         "администратора чата.",
                "request_sent": True,
            }
        if _name in ("InviteHashExpiredError", "InviteHashInvalidError",
                     "InviteHashEmptyError", "UsernameNotOccupiedError",
                     "UsernameInvalidError"):
            # Дело в ссылке, а не в аккаунте: перебирать флот бессмысленно и
            # со стороны выглядит как долбёжка.
            return {
                "error": "Ссылка или адрес чата недействительны — обновите "
                         "приглашение.",
                "invite_invalid": True,
            }
        if _name in ("UserChannelsTooMuchError", "ChannelsTooMuchError") or (
                "too much" in _text.lower() and "channel" in _text.lower()):
            # Аккаунт упёрся в потолок Telegram по числу чатов. Пока он не
            # выйдет откуда-нибудь, вступить не сможет НИКОГДА — повторять
            # бесполезно.
            return {
                "error": "Аккаунт достиг предела Telegram по числу чатов — "
                         "освободите место, выйдя из ненужных.",
                "channels_limit": True,
            }
        log.exception("join_channel error: %s", e)
        return {"error": _text[:200]}
    finally:
        if client is not None:
            try:
                await safe_disconnect(client)
            except Exception:
                log_exc_swallow(log, "Сбой в join_channel")


async def is_premium_account(session_string: str, _acc: dict | None = None) -> bool:
    """Проверить, является ли сам аккаунт (владелец сессии) Telegram Premium.

    Используется для фильтрации аккаунтов в накрутке "только Premium".
    Любая ошибка подключения/API трактуется как False — вызывающий код должен
    просто пропустить такой аккаунт при фильтрации, а не валить всю операцию.
    """
    if not session_string:
        return False

    client = _make_client(session_string, _acc)
    try:
        await _connect_and_track(client, _acc, "premium_check")
        me = await asyncio.wait_for(client.get_me(), timeout=_OP_TIMEOUT)
        return bool(getattr(me, "premium", False))
    except asyncio.TimeoutError:
        _record_proxy_fail(_acc, "premium_check")
        return False
    except (OSError, ConnectionError):
        _record_proxy_fail(_acc, "premium_check")
        return False
    except Exception as e:
        log.debug("is_premium_account error: %s", e)
        return False
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в is_premium_account")


async def send_bot_start(
    session_string: str,
    bot_username: str,
    payload: str | None = None,
    _acc: dict | None = None,
) -> dict:
    """Отправить боту команду /start (с опциональным deep-link payload).

    Returns {"ok": True} on success or {"error": ..., ...} matching the same
    shape used by join_channel (proxy_error/flood_wait/banned flags).
    """
    if not session_string:
        return {"error": "session_str отсутствует — сессия недоступна"}
    target = (bot_username or "").strip().lstrip("@")
    if not target:
        return {"error": "Не указан бот"}

    client = _make_client(session_string, _acc)
    try:
        await _connect_and_track(client, _acc, "bot_start")
        entity = await asyncio.wait_for(client.get_entity(target), timeout=_OP_TIMEOUT)
        text = f"/start {payload}" if payload else "/start"
        await asyncio.wait_for(client.send_message(entity, text), timeout=_OP_TIMEOUT)
        return {"ok": True}
    except asyncio.TimeoutError:
        _record_proxy_fail(_acc, "bot_start")
        return {
            "error": "Timeout при подключении — прокси недоступен",
            "proxy_error": True,
        }
    except (OSError, ConnectionError) as e:
        _busy = _busy_session_result(e)
        if _busy is not None:
            return _busy
        _record_proxy_fail(_acc, "bot_start")
        return {"error": f"Ошибка сети (прокси?): {e}", "proxy_error": True}
    except Exception as e:
        from telethon.errors import (
            FloodWaitError,
            UserDeactivatedBanError,
            UsernameNotOccupiedError,
            UsernameInvalidError,
        )

        if isinstance(e, FloodWaitError):
            return {
                "error": f"FloodWait {e.seconds}с — подождите перед запуском бота",
                "flood_wait": e.seconds,
            }
        if isinstance(e, UserDeactivatedBanError):
            return {"error": f"Аккаунт заблокирован: {e}", "banned": True}
        if isinstance(e, (UsernameNotOccupiedError, UsernameInvalidError)):
            return {"error": "Бот не найден — проверьте username"}
        log.exception("send_bot_start error: %s", e)
        return {"error": str(e)[:200]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в send_bot_start")


async def send_bot_start_rhythm(
    session_string: str,
    bot_username: str,
    payload: str | None = None,
    *,
    count: int = 1,
    gap_s: float = 0.0,
    _acc: dict | None = None,
) -> dict:
    """N × /start боту с интервалом gap_s, ОДНО подключение на аккаунт.

    Раньше каждый /start поднимал свою сессию (connect+resolve+send+disconnect)
    — секунды на старт вместо миллисекунд ритма. Здесь клиент один: resolve
    цели один раз, дальше только send_message.

    Returns {"ok": N, "failed": M, "error": ...} — error только если сессия
    не поднялась / бот не найден / flood/ban на первом же шаге.
    """
    if not session_string:
        return {"error": "session_str отсутствует — сессия недоступна", "ok": 0, "failed": 1}
    target = (bot_username or "").strip().lstrip("@")
    if not target:
        return {"error": "Не указан бот", "ok": 0, "failed": 1}
    count = max(1, int(count or 1))
    gap_s = max(0.0, float(gap_s or 0.0))
    text = f"/start {payload}" if payload else "/start"
    from telethon.errors import (
        FloodWaitError,
        UserDeactivatedBanError,
        UsernameNotOccupiedError,
        UsernameInvalidError,
    )

    client = _make_client(session_string, _acc)
    ok = 0
    failed = 0
    last_err = None
    # В burst не держим 45 с: Telethon на одном сокете валился от залпа
    # из 64 долгих RPC — 2 /start и зависание до таймаута.
    burst_timeout = min(_OP_TIMEOUT, 2.0)
    entity = None

    async def _one_send() -> str | dict:
        try:
            await asyncio.wait_for(client.send_message(entity, text), timeout=burst_timeout)
            return "ok"
        except asyncio.TimeoutError:
            return {"error": f"send /start > {burst_timeout:.0f}s — соединение не отвечает"}
        except FloodWaitError as fw:
            return {"flood_wait": int(getattr(fw, "seconds", 0) or 0),
                    "error": f"FloodWait {fw.seconds}с"}
        except UserDeactivatedBanError as e:
            return {"banned": True, "error": f"Аккаунт заблокирован: {e}"}
        except (OSError, ConnectionError) as e:
            busy = _busy_session_result(e)
            if busy is not None:
                return busy
            return {"proxy_error": True, "error": f"Ошибка сети: {e}"}
        except Exception as e:
            return {"error": str(e)[:200]}

    try:
        await _connect_and_track(client, _acc, "bot_start")
        entity = await asyncio.wait_for(client.get_entity(target), timeout=_OP_TIMEOUT)
        # Burst: параллельные send небольшими пачками. Без sleep между ними.
        if gap_s <= 0.005:
            burst = 8
            pending = count
            while pending > 0 and not last_err:
                n = min(burst, pending)
                outs = await asyncio.gather(*(_one_send() for _ in range(n)))
                for out in outs:
                    if out == "ok":
                        ok += 1
                    else:
                        failed += 1
                        if isinstance(out, dict) and not last_err:
                            last_err = out
                # Flood/ban — стоп аккаунта; таймаут считаем ошибкой и идём дальше
                # до исчерпания лимита, но не висим 45 с на каждой пачке.
                if last_err and (last_err.get("flood_wait") is not None
                                 or last_err.get("banned") or last_err.get("proxy_error")):
                    break
                pending -= n
        else:
            for n in range(count):
                out = await _one_send()
                if out == "ok":
                    ok += 1
                    last_err = None
                else:
                    failed += 1
                    if isinstance(out, dict):
                        last_err = out
                        break
                if gap_s > 0 and n + 1 < count:
                    await asyncio.sleep(gap_s)
        if ok == 0 and last_err:
            return {**last_err, "ok": 0, "failed": failed or 1}
        out = {"ok": ok, "failed": failed, "error": (last_err or {}).get("error")}
        if last_err:
            if last_err.get("flood_wait") is not None:
                out["flood_wait"] = last_err.get("flood_wait")
            if last_err.get("banned"):
                out["banned"] = True
            if last_err.get("proxy_error"):
                out["proxy_error"] = True
        return out
    except asyncio.TimeoutError:
        _record_proxy_fail(_acc, "bot_start")
        return {"error": "Timeout при подключении — прокси недоступен",
                "proxy_error": True, "ok": 0, "failed": count}
    except (OSError, ConnectionError) as e:
        _busy = _busy_session_result(e)
        if _busy is not None:
            return {**_busy, "ok": 0, "failed": count}
        _record_proxy_fail(_acc, "bot_start")
        return {"error": f"Ошибка сети (прокси?): {e}", "proxy_error": True,
                "ok": 0, "failed": count}
    except Exception as e:
        if isinstance(e, FloodWaitError):
            return {"error": f"FloodWait {e.seconds}с — подождите перед запуском бота",
                    "flood_wait": e.seconds, "ok": 0, "failed": count}
        if isinstance(e, UserDeactivatedBanError):
            return {"error": f"Аккаунт заблокирован: {e}", "banned": True, "ok": 0, "failed": count}
        if isinstance(e, (UsernameNotOccupiedError, UsernameInvalidError)):
            return {"error": "Бот не найден — проверьте username", "ok": 0, "failed": count}
        log.exception("send_bot_start_rhythm error: %s", e)
        return {"error": str(e)[:200], "ok": 0, "failed": count}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в send_bot_start_rhythm")


async def leave_channel(
    session_string: str, channel_id: int | str, _acc: dict | None = None
) -> dict:
    """Leave a channel/group by internal Telegram channel_id.

    Returns dict: {"ok": True} on success, {"ok": False, "proxy_error": True} on
    network/proxy failure, {"ok": False, "error": str} on other errors.
    FloodWaitError is re-raised so callers can handle cooldowns.
    """
    if not session_string:
        log.warning("leave_channel: session_str отсутствует — сессия недоступна")
        return {"ok": False, "error": "session_str missing"}
    from telethon.tl.functions.channels import LeaveChannelRequest

    client = _make_client(session_string, _acc)
    try:
        await _connect_and_track(client, _acc, "leave")
        # Потолок на сам запрос — см. подробное пояснение в join_channel:
        # коннект ограничен, а half-open сокет мёртвого прокси вешает запрос
        # навсегда, останавливая цикл accounts × каналы целиком.
        entity = await asyncio.wait_for(
            client.get_entity(channel_id), timeout=_OP_TIMEOUT)
        await asyncio.wait_for(
            client(LeaveChannelRequest(channel=entity)), timeout=_OP_TIMEOUT)
        return {"ok": True}
    except asyncio.TimeoutError:
        _record_proxy_fail(_acc, "leave")
        log.warning("leave_channel: connect timeout — proxy may be dead")
        return {"ok": False, "error": "Timeout при подключении — прокси недоступен", "proxy_error": True}
    except (OSError, ConnectionError) as e:
        _busy = _busy_session_result(e, ok_field=True)
        if _busy is not None:
            log.info("leave_channel: сессия занята другим подключением — повторим позже")
            return _busy
        _record_proxy_fail(_acc, "leave")
        log.warning("leave_channel: network error (proxy?): %s", e)
        return {"ok": False, "error": f"Ошибка сети (прокси?): {e}", "proxy_error": True}
    except Exception as e:
        from telethon.errors import FloodWaitError

        if isinstance(e, FloodWaitError):
            log.warning(
                "leave_channel FloodWait %ds — re-raising for caller", e.seconds
            )
            raise
        log.exception("leave_channel error: %s", e)
        return {"ok": False, "error": str(e)}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в leave_channel")


async def view_recent_posts(
    session_string: str, channel_ref: int | str, _acc: dict | None = None,
    limit: int = 8, access_hash: int = 0,
) -> dict:
    """Оставить ПРОСМОТРЫ на последних постах канала (анти-бан после вступления).

    Решение владельца: аккаунт, вступивший в канал и не оставивший НИ ОДНОГО
    просмотра на постах, — явный сигнал накрутки/бота для Telegram (живой человек,
    зайдя в канал, листает ленту). Поэтому сразу после вступления инвайтер
    «просматривает» последние посты: GetMessagesViews(increment=True) по одному
    посту с паузами «чтения», затем ReadHistory («дочитал до конца»).

    Best-effort: это защитный слой, его сбой НЕ должен ронять вступление/инвайт.
    Возвращает {"ok": bool, "viewed": int}.
    """
    if not session_string or limit <= 0:
        return {"ok": False, "viewed": 0}
    from telethon.tl.functions.messages import GetMessagesViewsRequest
    from telethon.tl.functions.channels import ReadHistoryRequest

    client = _make_client(session_string, _acc)
    viewed = 0
    try:
        await _connect_and_track(client, _acc, "view")
        entity = await asyncio.wait_for(
            _resolve_channel_peer(client, channel_ref, access_hash)
            if str(channel_ref).lstrip("-").isdigit()
            else client.get_entity(channel_ref),
            timeout=_OP_TIMEOUT)
        msgs = await asyncio.wait_for(
            client.get_messages(entity, limit=max(1, min(int(limit), 20))), timeout=_OP_TIMEOUT)
        for _m in msgs:
            _mid = getattr(_m, "id", 0)
            if not _mid:
                continue
            try:
                # По ОДНОМУ посту: Telegram засчитывает просмотр только при
                # индивидуальных вызовах с паузами, батч ≠ «прочитал N постов».
                await asyncio.wait_for(
                    client(GetMessagesViewsRequest(peer=entity, id=[_mid], increment=True)),
                    timeout=15)
                viewed += 1
            except Exception as _ve:
                if "FLOOD" in str(_ve).upper():
                    break
                continue
            # Пауза «чтения» поста (имитация времени на контент).
            await asyncio.sleep(random.betavariate(2, 3) * 2.2 + 0.6)  # ~0.6–2.8с
        try:
            await asyncio.wait_for(
                client(ReadHistoryRequest(channel=entity, max_id=0)), timeout=15)
        except Exception:
            log_exc_swallow(log, "view_recent_posts: ReadHistory")
        return {"ok": True, "viewed": viewed}
    except Exception as e:
        log.debug("view_recent_posts acc=%s ch=%s: %s", (_acc or {}).get("id"), channel_ref, e)
        return {"ok": False, "viewed": viewed}
    finally:
        await safe_disconnect(client)


async def get_channel_admins(
    session_string: str, channel_ref: int | str, _acc: dict | None = None,
    access_hash: int = 0,
) -> list[dict]:
    """Текущие админы канала: [{"user_id", "is_creator", "rights": {...}}].

    rights — поля admin_rights (invite_users/change_info/post_messages/add_admins/
    anonymous). Нужно, чтобы СВЕРИТЬ реальный список админов с флотом и снять+вывести
    тех инвайтеров, что остались висеть (места админа ~50 копятся прогонами —
    жалоба владельца «весь флот в админах»). Создателя и полноправных админов по
    этим полям отличаем и НЕ трогаем. Best-effort → [].
    """
    if not session_string:
        return []
    from telethon.tl.functions.channels import GetParticipantsRequest
    from telethon.tl.types import ChannelParticipantsAdmins

    client = _make_client(session_string, _acc)
    out: list[dict] = []
    try:
        await _connect_and_track(client, _acc, "admins")
        entity = await asyncio.wait_for(
            _resolve_channel_peer(client, channel_ref, access_hash)
            if str(channel_ref).lstrip("-").isdigit()
            else client.get_entity(channel_ref),
            timeout=_OP_TIMEOUT)
        res = await asyncio.wait_for(client(GetParticipantsRequest(
            channel=entity, filter=ChannelParticipantsAdmins(),
            offset=0, limit=200, hash=0)), timeout=_OP_TIMEOUT)
        for p in getattr(res, "participants", []) or []:
            uid = getattr(p, "user_id", None)
            if uid is None:
                continue
            r = getattr(p, "admin_rights", None)
            out.append({
                "user_id": int(uid),
                "is_creator": type(p).__name__ == "ChannelParticipantCreator",
                "rights": {
                    "invite_users": bool(getattr(r, "invite_users", False)),
                    "change_info": bool(getattr(r, "change_info", False)),
                    "post_messages": bool(getattr(r, "post_messages", False)),
                    "add_admins": bool(getattr(r, "add_admins", False)),
                    "anonymous": bool(getattr(r, "anonymous", False)),
                },
            })
        return out
    except Exception as e:
        log.debug("get_channel_admins ch=%s: %s", channel_ref, e)
        return []
    finally:
        await safe_disconnect(client)


async def edit_channel_title(
    session_string: str,
    channel_id: int,
    title: str,
    _acc: dict | None = None,
    access_hash: int = 0,
    username: str = "",
) -> bool:
    from telethon.tl.functions.channels import EditTitleRequest

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        # Свежий клиент не знает канал по «голому» id → get_entity(id) падал и
        # смена названия давала 0. Резолвим надёжно: @username / InputPeerChannel
        # по access_hash / iter_dialogs (тот же путь, что у пина и постинга).
        entity = await _resolve_managed_channel(client, channel_id, access_hash, username)
        await asyncio.wait_for(client(EditTitleRequest(channel=entity, title=title)), timeout=_OP_TIMEOUT)
        return True
    except Exception as e:
        log.exception("edit_channel_title error: %s", e)
        return False
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в edit_channel_title")


async def edit_channel_about(
    session_string: str,
    channel_id: int,
    about: str,
    _acc: dict | None = None,
    access_hash: int = 0,
    username: str = "",
) -> bool:
    from telethon.tl.functions.messages import EditChatAboutRequest

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity = await _resolve_managed_channel(client, channel_id, access_hash, username)
        await asyncio.wait_for(client(EditChatAboutRequest(peer=entity, about=about)), timeout=_OP_TIMEOUT)
        return True
    except Exception as e:
        log.exception("edit_channel_about error: %s", e)
        return False
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в edit_channel_about")


async def set_channel_photo(
    session_string: str,
    channel_id: int,
    photo_bytes: bytes,
    access_hash: int = 0,
    _acc: dict | None = None,
) -> str:
    """Поставить аватар каналу/группе. '' — успех, иначе текст ошибки.

    Канал без аватара Telegram трактует как заготовку: он хуже ранжируется в
    поиске и чаще ловит ограничения. Поэтому фото ставится в общем конвейере
    создания, а не «когда-нибудь потом».
    """
    import io

    from telethon.tl.functions.channels import EditPhotoRequest
    from telethon.tl.types import InputChatUploadedPhoto

    if not session_string:
        return "session_str отсутствует — сессия недоступна"
    if not photo_bytes:
        return "пустое изображение"

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity = await _resolve_channel_peer(client, channel_id, access_hash)
        buf = io.BytesIO(photo_bytes)
        buf.name = "avatar.png"
        uploaded = await asyncio.wait_for(client.upload_file(buf, file_name="avatar.png"), timeout=_OP_TIMEOUT)
        await asyncio.wait_for(
            client(EditPhotoRequest(
                channel=entity, photo=InputChatUploadedPhoto(uploaded))),
            timeout=_OP_TIMEOUT)
        return ""
    except Exception as e:
        log.warning("set_channel_photo error: %s", e)
        return str(e)[:200] or type(e).__name__  # у таймаута пустой текст: «» значило бы успех
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в set_channel_photo")


async def set_channel_username(
    session_string: str,
    channel_id: int,
    username: str,
    _acc: dict | None = None,
) -> str:
    """Set public username for channel. Returns '' on success, error string on failure."""
    from telethon.tl.functions.channels import UpdateUsernameRequest
    from telethon.tl.types import PeerChannel

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity = await asyncio.wait_for(client.get_entity(PeerChannel(channel_id)), timeout=_OP_TIMEOUT)
        await asyncio.wait_for(client(
            UpdateUsernameRequest(channel=entity, username=username.lstrip("@"))
        ), timeout=_OP_TIMEOUT)
        return ""
    except Exception as e:
        log.exception("set_channel_username error: %s", e)
        return str(e)[:200] or type(e).__name__  # у таймаута пустой текст: «» значило бы успех
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в set_channel_username")


def _normalize_channel_id(channel_ref: int | str) -> int:
    cid = abs(int(channel_ref))
    raw = str(cid)
    if int(channel_ref) < 0 and raw.startswith("100") and len(raw) > 10:
        return int(raw[3:])
    return cid


async def _resolve_channel_peer(client, channel_ref: int | str, access_hash: int = 0):
    from telethon.tl.types import InputPeerChannel

    if access_hash and isinstance(channel_ref, int) and channel_ref > 0:
        return InputPeerChannel(channel_id=channel_ref, access_hash=access_hash)

    if isinstance(channel_ref, str) and not channel_ref.lstrip("-").isdigit():
        return await asyncio.wait_for(client.get_entity(channel_ref), timeout=10.0)

    target_id = _normalize_channel_id(channel_ref)
    # get_entity(голый int) роняет «Invalid channel object»: для канала на свежей
    # сессии (StringSession без кэша) Telethon не знает access_hash и не понимает,
    # что число — это КАНАЛ. PeerChannel(id) указывает тип явно, и Telethon сам
    # добирает access_hash через getChannels (аккаунт-участник его получает).
    # Голый id остаётся запасным на случай не-канальных сущностей.
    from telethon.tl.types import PeerChannel
    for _ref in (PeerChannel(target_id), target_id):
        try:
            return await asyncio.wait_for(client.get_entity(_ref), timeout=10.0)
        except Exception as e:
            log.debug("_resolve_channel_peer: get_entity(%r) failed: %s", _ref, e)
    # Последнее средство — обход диалогов: даёт настоящий access_hash канала для
    # этой сессии, когда getChannels не сработал.
    from services.dialog_walk import DialogWalk
    async for dlg in DialogWalk(client, where="_resolve_channel_peer", limit=500):
        try:
            eid = getattr(dlg.entity, "id", None)
        except Exception as e3:
            log.debug("_resolve_channel_peer: entity.id error: %s", e3)
            continue
        if eid and abs(int(eid)) == target_id:
            ah = getattr(dlg.entity, "access_hash", 0)
            if ah:
                return InputPeerChannel(channel_id=target_id, access_hash=ah)
            return dlg.entity
    raise ValueError(f"Channel {channel_ref} not found in account dialogs")


# ── Облако: хранение зашифрованных кусков в приватном канале-складе ───────────
# Куски — это УЖЕ зашифрованные байты (AES-256-GCM, services/token_vault), сюда
# приходят непрозрачным blob'ом: аккаунт-хранитель их не читает, только держит.
async def upload_cloud_blob(session_string: str, channel_id: int, access_hash: int,
                            blob: bytes, name: str = "ic.bin", _acc: dict | None = None) -> int:
    """Положить кусок документом в канал-склад. Возвращает message_id."""
    import io as _io

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        peer = await _resolve_channel_peer(client, channel_id, access_hash)
        fobj = _io.BytesIO(blob)
        fobj.name = name
        msg = await asyncio.wait_for(
            client.send_file(peer, file=fobj, force_document=True),
            timeout=max(_OP_TIMEOUT, 120))
        return int(msg.id)
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            pass


async def download_cloud_blob(session_string: str, channel_id: int, access_hash: int,
                              message_id: int, _acc: dict | None = None) -> bytes:
    """Скачать кусок (документ message_id) из канала-склада. b'' если не найден."""
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        peer = await _resolve_channel_peer(client, channel_id, access_hash)
        msg = await asyncio.wait_for(
            client.get_messages(peer, ids=int(message_id)), timeout=_OP_TIMEOUT)
        if not msg or not getattr(msg, "media", None):
            return b""
        data = await asyncio.wait_for(
            client.download_media(msg, file=bytes), timeout=max(_OP_TIMEOUT, 180))
        return bytes(data or b"")
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            pass


async def delete_cloud_blob(session_string: str, channel_id: int, access_hash: int,
                            message_id: int, _acc: dict | None = None) -> None:
    """Удалить кусок (сообщение) из канала-склада."""
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        peer = await _resolve_channel_peer(client, channel_id, access_hash)
        await asyncio.wait_for(
            client.delete_messages(peer, [int(message_id)]), timeout=_OP_TIMEOUT)
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            pass


async def get_channel_invite_link(
    session_string: str,
    channel_id: int | str,
    _acc: dict | None = None,
    access_hash: int = 0,
) -> str:
    """Get (or create) an invite link for the channel. Returns link string or ''."""
    from telethon.tl.functions.messages import ExportChatInviteRequest

    client = _make_client(session_string, _acc)
    client = timeboxed(client)   # потолок на запрос: см. _Timeboxed
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity = await _resolve_channel_peer(client, channel_id, access_hash)
        result = await client(ExportChatInviteRequest(peer=entity))
        return getattr(result, "link", "") or ""
    except Exception as e:
        log.exception("get_channel_invite_link error: %s", e)
        return ""
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в get_channel_invite_link")


def _normalize_invite_opts(
    title: str = "",
    expire_seconds: int | None = None,
    usage_limit: int | None = None,
    request_needed: bool = False,
    _now: datetime | None = None,
) -> dict:
    """Нормализовать параметры инвайт-ссылки (чистая логика, без сети).

    - title обрезается до 32 символов (лимит Telegram), пустой → None;
    - expire_seconds>0 → абсолютная дата истечения (UTC), иначе None;
    - usage_limit и request_needed взаимоисключимы у Telegram: при заявке
      числовой лимит гасится (eff_usage=None);
    - отрицательные/нулевые значения трактуются как «не задано».
    """
    now = _now or datetime.now(timezone.utc)
    expire_dt = None
    if expire_seconds and int(expire_seconds) > 0:
        expire_dt = now + timedelta(seconds=int(expire_seconds))
    ul = int(usage_limit) if usage_limit and int(usage_limit) > 0 else None
    eff_usage = None if request_needed else ul
    return {
        "title": (title or "").strip()[:32] or None,
        "expire_dt": expire_dt,
        "usage_limit": eff_usage,
        "request_needed": bool(request_needed),
    }


async def create_channel_invite_link(
    session_string: str,
    channel_id: int | str,
    _acc: dict | None = None,
    access_hash: int = 0,
    *,
    title: str = "",
    expire_seconds: int | None = None,
    usage_limit: int | None = None,
    request_needed: bool = False,
) -> dict:
    """Создать НОВУЮ инвайт-ссылку своего канала/чата с ограничениями.

    Для роста своего сообщества: люди вступают по ссылке сами. Опции —
    как в нативном Telegram:
      - title: подпись ссылки (для учёта источника, видна только админам);
      - expire_seconds: срок жизни ссылки в секундах (None — бессрочно);
      - usage_limit: макс. число вступлений по ссылке (None — без лимита);
      - request_needed: вступление по ЗАЯВКЕ (админ подтверждает вручную) —
        взаимоисключимо с usage_limit на стороне Telegram.

    Возвращает {ok, link, title, expire_date, usage_limit, request_needed, error}.
    Не добавляет никого сам — только выпускает ссылку.
    """
    from telethon.tl.functions.messages import ExportChatInviteRequest

    opts = _normalize_invite_opts(title, expire_seconds, usage_limit, request_needed)

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity = await _resolve_channel_peer(client, channel_id, access_hash)
        result = await asyncio.wait_for(client(ExportChatInviteRequest(
            peer=entity,
            title=opts["title"],
            expire_date=opts["expire_dt"],
            usage_limit=opts["usage_limit"],
            request_needed=bool(opts["request_needed"]) or None,
        )), timeout=_OP_TIMEOUT)
        return {
            "ok": True,
            "link": getattr(result, "link", "") or "",
            "title": getattr(result, "title", "") or (opts["title"] or ""),
            "expire_date": opts["expire_dt"].isoformat() if opts["expire_dt"] else None,
            "usage_limit": opts["usage_limit"],
            "request_needed": bool(opts["request_needed"]),
            "error": None,
        }
    except Exception as e:
        from telethon.errors import FloodWaitError
        if isinstance(e, FloodWaitError):
            raise
        log.warning("create_channel_invite_link error: %s", e)
        return {"ok": False, "link": "", "error": str(e)[:150]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в create_channel_invite_link")


async def delete_channel(
    session_string: str, channel_id: int, _acc: dict | None = None
) -> bool:
    """Permanently delete a channel or group. Irreversible."""
    from telethon.tl.functions.channels import DeleteChannelRequest

    client = _make_client(session_string, _acc)
    client = timeboxed(client)   # потолок на запрос: см. _Timeboxed
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity = await client.get_entity(channel_id)
        await client(DeleteChannelRequest(channel=entity))
        return True
    except Exception as e:
        log.exception("delete_channel error: %s", e)
        return False
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в delete_channel")


# ── Полное управление каналом: удалить в Telegram, очистить посты, покинуть ──
#
# Прежний delete_channel выше резолвил канал по «голому» id (на свежей сессии
# это «Invalid channel object») и возвращал голый bool: владелец видел только
# «ошибка удаления», не понимая, что дело в правах создателя. Функции ниже
# резолвят тем же путём, что правка названия (_resolve_channel_peer:
# access_hash → @username → PeerChannel → диалоги), и возвращают причину
# по-русски — её показывает итог операции.

# Сколько секунд флуд-паузы ждём прямо внутри операции. Дольше — честно
# останавливаемся и говорим, сколько удалось сделать, а не висим часами.
_CHANNEL_FLOOD_WAIT_MAX_S = 60
_CLEAR_BATCH = 100  # потолок Telegram на channels.deleteMessages


def channel_action_error_ru(exc: BaseException) -> str:
    """Причина отказа Telegram по действию с каналом — по-русски, для итога."""
    name = type(exc).__name__
    if isinstance(exc, asyncio.TimeoutError):
        return "Telegram не ответил вовремя (проверьте прокси аккаунта)"
    if name in ("ChatAdminRequiredError", "RightForbiddenError",
                "ChatWriteForbiddenError", "UserNotParticipantError"):
        return "у аккаунта нет прав: удалить канал может только его создатель"
    if name == "MessageDeleteForbiddenError":
        return "у аккаунта нет права удалять сообщения в этом канале"
    if name == "ChannelTooLargeError":
        return ("Telegram не даёт удалить такой большой канал "
                "(ограничение на каналы больше 1000 подписчиков)")
    if name in ("ChannelPrivateError", "ChannelInvalidError", "PeerIdInvalidError",
                "ChatIdInvalidError", "ValueError"):
        return "аккаунт не видит канал: он уже удалён или аккаунт потерял доступ"
    if name == "FloodWaitError":
        return f"флуд-лимит Telegram, подождите {getattr(exc, 'seconds', 0)} сек."
    return (str(exc) or name)[:120]


async def _resolve_managed_channel(client, channel_id: int, access_hash: int, username: str):
    target_id = _normalize_channel_id(channel_id)
    ref = f"@{username.lstrip('@')}" if username and not access_hash else target_id
    peer = await _resolve_channel_peer(client, ref, int(access_hash or 0))
    resolved_id = (getattr(peer, "channel_id", None) or getattr(peer, "chat_id", None)
                   or getattr(peer, "id", None))
    if resolved_id != target_id or type(peer).__name__ in ("User", "UserEmpty"):
        raise ValueError("Telegram вернул другой ID канала")
    return peer


async def destroy_channel(
    session_string: str,
    channel_id: int,
    _acc: dict | None = None,
    access_hash: int = 0,
    username: str = "",
    chat_type: str = "",
) -> dict:
    """Удалить канал/группу В САМОМ Telegram — безвозвратно, для всех участников.

    Telegram разрешает это только создателю. Базовую группу (не супергруппу)
    удаляет messages.deleteChat, всё остальное — channels.deleteChannel.
    → {"ok": True} | {"ok": False, "error": str, "flood": сек?}
    """
    if not session_string:
        return {"ok": False, "error": "у аккаунта нет сессии"}
    from telethon.tl.functions.channels import DeleteChannelRequest

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        if (chat_type or "").lower() == "chat":
            from telethon.tl.functions.messages import DeleteChatRequest
            await asyncio.wait_for(
                client(DeleteChatRequest(chat_id=abs(int(channel_id)))), timeout=_OP_TIMEOUT)
            return {"ok": True}
        from telethon.utils import get_input_channel

        target_id = _normalize_channel_id(channel_id)
        # Username может сменить владельца. Не используем его как адрес
        # необратимого запроса, даже если он был в записи на момент проверки.
        entity = get_input_channel(await _resolve_channel_peer(client, target_id, access_hash))
        if entity.channel_id != target_id:
            return {"ok": False, "error": "Telegram вернул другой ID канала"}
        await asyncio.wait_for(client(DeleteChannelRequest(channel=entity)), timeout=_OP_TIMEOUT)
        return {"ok": True}
    except Exception as e:
        out = {"ok": False, "error": channel_action_error_ru(e)}
        if type(e).__name__ == "FloodWaitError":
            out["flood"] = int(getattr(e, "seconds", 0) or 0)
        else:
            log.warning("destroy_channel ch=%s: %s", channel_id, e)
        return out
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в destroy_channel")


async def probe_public_channel_capacity(session_string: str, _acc: dict | None = None) -> dict:
    """Официальная проверка лимита публичных каналов и супергрупп сессии."""
    from telethon.errors import ChannelsAdminPublicTooMuchError, FloodWaitError
    from telethon.tl.functions.channels import GetAdminedPublicChannelsRequest

    if not session_string:
        return {"status": "unknown", "reason": "no_session"}

    client = None
    try:
        client = _make_client(session_string, _acc)
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        await asyncio.wait_for(
            client(GetAdminedPublicChannelsRequest(check_limit=True)), timeout=_OP_TIMEOUT)
        return {"status": "available"}
    except ChannelsAdminPublicTooMuchError:
        return {"status": "limit_reached"}
    except FloodWaitError as exc:
        return {"status": "unknown", "reason": "flood_wait", "retry_after": exc.seconds}
    except Exception:
        return {"status": "unknown", "reason": "telegram_unavailable"}
    finally:
        if client is not None:
            await safe_disconnect(client)


async def _delete_ids(client, peer, ids: list[int]) -> int:
    """Удалить пачку сообщений; вернуть, сколько реально удалено.

    Пачка целиком может упасть из-за одного неудаляемого сообщения — тогда
    добираем поштучно, чтобы одно сообщение не оставляло в канале сотню других.
    FloodWait пробрасываем: им распоряжается вызывающий.
    """
    def _count(res, fallback: int) -> int:
        if isinstance(res, (list, tuple)):
            n = sum(int(getattr(r, "pts_count", 0) or 0) for r in res)
            return n if n else fallback
        return fallback

    try:
        res = await asyncio.wait_for(
            client.delete_messages(peer, ids, revoke=True), timeout=_OP_TIMEOUT)
        return _count(res, len(ids))
    except Exception as e:
        if type(e).__name__ == "FloodWaitError" or len(ids) == 1:
            raise
    done = 0
    for mid in ids:
        try:
            res = await asyncio.wait_for(
                client.delete_messages(peer, [mid], revoke=True), timeout=_OP_TIMEOUT)
            done += _count(res, 1)
        except Exception as e:
            if type(e).__name__ == "FloodWaitError":
                raise
            log.debug("clear_channel_posts: сообщение %s не удалено: %s", mid, e)
    return done


async def clear_channel_posts(
    session_string: str,
    channel_id: int,
    _acc: dict | None = None,
    access_hash: int = 0,
    username: str = "",
    limit: int = 0,
) -> dict:
    """Удалить посты канала для всех: все (limit=0) или последние `limit` штук.

    Идём от новых к старым и удаляем пачками по 100 по ходу обхода, поэтому
    прерванная очистка оставляет канал частично очищенным, а повтор просто
    дочищает остаток — двойного эффекта у удаления нет.
    → {"ok": bool, "deleted": int, "error"?: str}
    """
    if not session_string:
        return {"ok": False, "deleted": 0, "error": "у аккаунта нет сессии"}
    client = _make_client(session_string, _acc)
    deleted = 0
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        peer = await _resolve_managed_channel(client, channel_id, access_hash, username)
        it = client.iter_messages(peer, limit=(int(limit) if limit and int(limit) > 0 else None))
        batch: list[int] = []

        async def _flush() -> None:
            nonlocal deleted, batch
            if not batch:
                return
            ids, batch = batch, []
            try:
                deleted += await _delete_ids(client, peer, ids)
            except Exception as e:
                secs = int(getattr(e, "seconds", 0) or 0)
                if type(e).__name__ != "FloodWaitError" or secs > _CHANNEL_FLOOD_WAIT_MAX_S:
                    raise
                await asyncio.sleep(secs + 1)
                deleted += await _delete_ids(client, peer, ids)

        while True:
            try:
                msg = await asyncio.wait_for(it.__anext__(), timeout=_OP_TIMEOUT)
            except StopAsyncIteration:
                break
            mid = getattr(msg, "id", None)
            if not mid:
                continue
            batch.append(int(mid))
            if len(batch) >= _CLEAR_BATCH:
                await _flush()
        await _flush()
        return {"ok": True, "deleted": deleted}
    except Exception as e:
        log.warning("clear_channel_posts ch=%s: удалено %d, затем %s", channel_id, deleted, e)
        return {"ok": False, "deleted": deleted, "error": channel_action_error_ru(e)}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в clear_channel_posts")


async def leave_managed_channel(
    session_string: str,
    channel_id: int,
    _acc: dict | None = None,
    access_hash: int = 0,
    username: str = "",
) -> dict:
    """Аккаунт выходит из канала/группы (канал при этом продолжает жить).

    В отличие от leave_channel резолвит по access_hash/@username — на свежей
    сессии «голый» id не находится.
    """
    if not session_string:
        return {"ok": False, "error": "у аккаунта нет сессии"}
    from telethon.tl.functions.channels import LeaveChannelRequest

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity = await _resolve_managed_channel(client, channel_id, access_hash, username)
        await asyncio.wait_for(client(LeaveChannelRequest(channel=entity)), timeout=_OP_TIMEOUT)
        return {"ok": True}
    except Exception as e:
        if type(e).__name__ == "UserNotParticipantError":
            return {"ok": True}  # уже не участник — цель достигнута
        log.warning("leave_managed_channel ch=%s: %s", channel_id, e)
        return {"ok": False, "error": channel_action_error_ru(e)}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в leave_managed_channel")


async def get_channel_members(
    session_string: str,
    channel_id: int,
    limit: int = 50,
    _acc: dict | None = None,
) -> list[dict]:
    """Return list of channel/group members (up to limit)."""
    from telethon.tl.functions.channels import GetParticipantsRequest
    from telethon.tl.types import ChannelParticipantsRecent

    client = _make_client(session_string, _acc)
    client = timeboxed(client)   # потолок на запрос: см. _Timeboxed
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity = await client.get_entity(channel_id)
        result = await client(
            GetParticipantsRequest(
                channel=entity,
                filter=ChannelParticipantsRecent(),
                offset=0,
                limit=limit,
                hash=0,
            )
        )
        members = []
        for user in result.users:
            members.append(
                {
                    "user_id": user.id,
                    "username": getattr(user, "username", "") or "",
                    "first_name": getattr(user, "first_name", "") or "",
                    "is_bot": getattr(user, "bot", False),
                }
            )
        return members
    except Exception as e:
        log.exception("get_channel_members error: %s", e)
        return []
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в get_channel_members")


async def invite_users_to_channel(
    session_string: str,
    channel_id: int | str,
    usernames: list[str],
    _acc: dict | None = None,
    access_hash: int = 0,
    batch_size: int = 100,
    batch_delay: float = 60.0,
    progress_cb=None,
    pool=None,
    max_invites: int | None = None,
) -> dict:
    """Пригласить людей в канал пачками (дверь инвайта из бота).

    batch_size — размер пачки (не больше 200), batch_delay — пауза между пачками.
    progress_cb(done, total, invited, failed_count) — необязательный колбэк.
    pool — чтобы пауза Telegram легла в пульс здоровья аккаунта в базе, а не
    только в память процесса (иначе подбор аккаунтов под следующую операцию
    считал бы его спокойным). max_invites — сколько аккаунту ещё можно
    пригласить сегодня по умному суточному лимиту.

    Возвращает {invited, already_in, unproven, invited_list, failed, untried, unconfirmed,
    batches, error?, limit_reached?}. already_in/unproven — см. services/invite_proof. `unconfirmed` — запрос ушёл, ответ потерян: человек
    мог быть добавлен, поэтому второй раз его не зовут. `untried` — до кого не дошло: флуд, нет прав, исчерпан
    лимит. Их никто не отклонял, в ошибки они не входят — вызывающий отдаёт их
    другому аккаунту или следующему запуску (контракт тот же, что у движков
    services/mass_inviter_engine).
    """
    from telethon.tl.functions.channels import InviteToChannelRequest
    from telethon.errors import (
        FloodWaitError,
        PeerFloodError,
        UserBannedInChannelError,
        ChatAdminRequiredError,
        UserPrivacyRestrictedError,
        UserNotMutualContactError,
        UserChannelsTooMuchError,
    )
    from services import flood_engine, session_simulator
    from services.invite_proof import InviteProof

    proof = InviteProof()
    batch_size = max(1, min(batch_size, 200))
    invited = 0
    # Кого именно пригласили — вызывающий пишет их в журнал приглашений
    # (services/invite_dedup), иначе другая дверь позовёт их второй раз.
    invited_list: list[str] = []
    failed: list[str] = []
    untried: list[str] = []
    unconfirmed: list[str] = []
    batches_done = 0
    acc_id = (_acc or {}).get("id")
    cap = None if max_invites is None else max(0, int(max_invites))
    client = _make_client(session_string, _acc)
    client = timeboxed(client)   # потолок на запрос: см. _Timeboxed
    pos = 0          # индекс следующей цели в usernames

    def _result(**extra) -> dict:
        out = {"invited": invited, "already_in": 0, "unproven": invited, "invited_list": invited_list,
               "failed": failed, "untried": untried, "unconfirmed": unconfirmed,
               "batches": batches_done}
        out.update(extra)
        return out

    def _stop(at: int) -> None:
        untried.extend(u.strip() for u in usernames[at:])

    try:
        if cap == 0:
            _stop(0)
            return _result(limit_reached=True)
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)

        try:
            channel_peer = await _resolve_channel_peer(client, channel_id, access_hash)
        except Exception as e:
            log.warning("invite_users_to_channel: resolve channel peer failed: %s", e)
            _stop(0)
            return _result(error=f"Канал {channel_id} не найден в диалогах аккаунта")

        total = len(usernames)
        while pos < total:
            if pos and pos % batch_size == 0:
                batches_done += 1
                log.info("invite batch done: cooldown %.0fs", batch_delay)
                await asyncio.sleep(batch_delay)
            if cap is not None and invited >= cap:
                # Умный суточный лимит аккаунта исчерпан — остальные не
                # «ошибки», их пригласит другой аккаунт или следующий запуск.
                _stop(pos)
                return _result(limit_reached=True)
            uname = usernames[pos].strip()
            flood_retried = False
            while True:
                try:
                    sent = False
                    user = await asyncio.wait_for(client.get_entity(uname), timeout=10.0)
                    sent = True
                    res = await client(InviteToChannelRequest(channel=channel_peer, users=[user]))
                    if getattr(res, "missing_invitees", None):
                        # Ответ без исключения ещё не успех: кого Telegram не
                        # добавил (приватность, Premium), он называет в ответе.
                        failed.append(f"{uname}: настройки конфиденциальности")
                    else:
                        invited += 1
                        invited_list.append(uname)
                        proof.accepted([(uname, user)], res)
                except ChatAdminRequiredError:
                    _stop(pos)
                    return _result(error="Нет прав администратора. Назначьте аккаунт "
                                         "администратором с правом «Добавление участников».")
                except PeerFloodError:
                    # Флуд — отказ АККАУНТУ, а не цели: и она, и все после неё
                    # не пробовались. Раньше сама цель терялась из отчёта, а
                    # ограничение аккаунта никуда не записывалось.
                    if acc_id:
                        try:
                            await flood_engine.record_peer_flood(pool, int(acc_id), "invite")
                        except Exception:
                            log.warning("PeerFlood не записан в пульс", exc_info=True)
                    _stop(pos)
                    return _result(error="Аккаунт получил ограничение Telegram (PeerFlood) "
                                         "и остановлен, чтобы не довести до спамблока.",
                                   peer_flood=True)
                except FloodWaitError as e:
                    wait_s = await flood_engine.note_flood(pool, acc_id, e, "invite") \
                        or int(getattr(e, "seconds", 60) or 60)
                    log.warning("invite FloodWait %ds acc=%s", wait_s, acc_id or "?")
                    if wait_s > 60 or flood_retried:
                        # Длинную паузу не пережидаем на месте: инвайт во время
                        # действующего флуда его только удлиняет. Раньше ждали
                        # не больше 10 минут при любой паузе и пробовали снова —
                        # повтор падал, цель списывалась в ошибки.
                        _stop(pos)
                        return _result(error=f"Пауза Telegram {wait_s} с — аккаунт "
                                             "остановлен до её окончания.",
                                       flood_wait=wait_s)
                    flood_retried = True
                    await asyncio.sleep(wait_s + random.uniform(2, 6))
                    continue
                except UserBannedInChannelError:
                    failed.append(f"{uname}: забанен в канале")
                except (UserPrivacyRestrictedError, UserNotMutualContactError):
                    failed.append(f"{uname}: настройки конфиденциальности")
                except UserChannelsTooMuchError:
                    failed.append(f"{uname}: слишком много каналов")
                except asyncio.CancelledError:
                    raise
                except OSError as e:
                    # Связь, а не человек. Запрос ушёл, ответа нет — он мог быть
                    # выполнен: ни «ошибка», ни «не пробовали» про него неправда.
                    if sent:
                        unconfirmed.append(uname)
                    _stop(pos + 1 if sent else pos)
                    return _result(error=f"Связь с Telegram оборвалась ({type(e).__name__})")
                except Exception as e:
                    failed.append(f"{uname}: {str(e)[:60]}")
                    await asyncio.sleep(random.uniform(3, 8))
                break
            pos += 1
            if progress_cb and pos % 10 == 0:
                try:
                    await progress_cb(pos, total, invited, len(failed))
                except Exception as e:
                    log.debug("invite_users_to_channel: progress_cb error: %s", e)
            if pos < total and pos % batch_size:
                await asyncio.sleep(
                    random.uniform(35, 95) * session_simulator.chaos_factor())

        if total:
            batches_done += 1
        if progress_cb:
            try:
                await progress_cb(total, total, invited, len(failed))
            except Exception as e:
                log.debug("invite_users_to_channel: final progress_cb error: %s", e)
        proven = await proof.settle(client, channel_peer, {"ok": invited})
        return _result(invited=proven["ok"], already_in=proven["already_in"], unproven=proven["unproven"])

    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("invite_users_to_channel error: %s", e)
        # Обрыв связи: до кого не дошли — не ошибки, а «не пробовали».
        if not untried:
            _stop(pos)
        return _result(error=str(e)[:150])
    finally:
        try:
            await safe_disconnect(client)
        except Exception as e:
            log.debug("invite_users_to_channel: disconnect error: %s", e)


async def join_channel_by_id(
    session_string: str,
    channel_id: int,
    access_hash: int = 0,
    _acc: dict | None = None,
) -> dict:
    """Вступить в канал по channel_id + access_hash. Preflight перед инвайтом.

    Возвращает {ok, tg_user_id, already_member, error?, flood_wait?}.
    Если аккаунт уже участник — ok=True, already_member=True.
    """
    from telethon.tl.functions.channels import JoinChannelRequest
    from telethon.tl.types import InputChannel
    from telethon.errors import (
        FloodWaitError,
        UserBannedInChannelError,
        ChannelPrivateError,
    )

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        me = await asyncio.wait_for(client.get_me(), timeout=10.0)
        tg_user_id = me.id if me else 0

        try:
            if access_hash and channel_id:
                ch_input = InputChannel(channel_id=channel_id, access_hash=access_hash)
            else:
                ch_input = await asyncio.wait_for(
                    client.get_entity(channel_id), timeout=10.0
                )
            _req = JoinChannelRequest(channel=ch_input)
            await pace_turn(client, _req)
            await asyncio.wait_for(client(_req), timeout=20.0)
            await asyncio.sleep(random.uniform(1.5, 3.0))
            return {"ok": True, "tg_user_id": tg_user_id, "already_member": False}
        except Exception as e:
            err = str(e)
            if "ALREADY_PARTICIPANT" in err.upper() or "already" in err.lower():
                return {"ok": True, "tg_user_id": tg_user_id, "already_member": True}
            if isinstance(e, FloodWaitError):
                return {
                    "ok": False,
                    "tg_user_id": tg_user_id,
                    "error": f"FloodWait {e.seconds}s",
                    "flood_wait": e.seconds,
                }
            if isinstance(e, UserBannedInChannelError):
                return {
                    "ok": False,
                    "tg_user_id": tg_user_id,
                    "error": "забанен в канале",
                }
            if isinstance(e, ChannelPrivateError):
                return {
                    "ok": False,
                    "tg_user_id": tg_user_id,
                    "error": "канал приватный",
                }
            return {"ok": False, "tg_user_id": tg_user_id, "error": err[:100]}
    except asyncio.CancelledError:
        raise
    except Exception as e:
        return {"ok": False, "tg_user_id": 0, "error": str(e)[:100]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception as e:
            log.debug("join_channel_by_id: disconnect error: %s", e)


async def resolve_user_id_by_username(
    session_string: str, username: str, _acc: dict | None = None,
) -> dict:
    """@username → {ok, user_id, username, first_name} или {ok:False, error}.

    Для назначения админа по юзернейму: одна сессия резолвит пользователя в id.
    """
    uname = (username or "").strip().lstrip("@")
    if not uname:
        return {"ok": False, "error": "пустой юзернейм"}
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        ent = await asyncio.wait_for(client.get_entity(uname), timeout=_OP_TIMEOUT)
        uid = int(getattr(ent, "id", 0) or 0)
        if not uid or getattr(ent, "bot", False) is None and not hasattr(ent, "first_name"):
            # Это не пользователь (канал/чат по такому юзернейму).
            return {"ok": False, "error": "это не пользователь, а канал или чат"}
        return {"ok": True, "user_id": uid,
                "username": getattr(ent, "username", "") or uname,
                "first_name": getattr(ent, "first_name", "") or ""}
    except Exception as e:
        _m = str(e)
        if "No user has" in _m or "Cannot find" in _m or "USERNAME_NOT_OCCUPIED" in _m.upper():
            return {"ok": False, "error": "пользователь с таким юзернеймом не найден"}
        return {"ok": False, "error": _m[:120]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception as e:
            log.debug("resolve_user_id_by_username: disconnect error: %s", e)


async def get_own_user_id(session_string: str, _acc: dict | None = None) -> int:
    """Return Telegram user id for a session, or 0 when the session is invalid."""
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        me = await asyncio.wait_for(client.get_me(), timeout=10.0)
        return int(me.id) if me else 0
    except Exception as e:
        log.warning("get_own_user_id error acc=%s: %s", (_acc or {}).get("id", "?"), e)
        return 0
    finally:
        try:
            await safe_disconnect(client)
        except Exception as e:
            log.debug("get_own_user_id: disconnect error: %s", e)


def _classify_last_seen(status) -> tuple[str, str | None]:
    """Разложить User.status в (тип, was_online ISO|None).
    Типы: online / recently / last_week / last_month / long_ago / offline / unknown."""
    cls = type(status).__name__ if status is not None else ""
    if cls == "UserStatusOnline":
        return "online", None
    if cls == "UserStatusRecently":
        return "recently", None
    if cls == "UserStatusLastWeek":
        return "last_week", None
    if cls == "UserStatusLastMonth":
        return "last_month", None
    if cls == "UserStatusOffline":
        was = getattr(status, "was_online", None)
        try:
            return "offline", was.isoformat() if was is not None else None
        except Exception:
            return "offline", None
    return "unknown", None


async def get_contacts(session_string: str, _acc: dict | None = None) -> list[dict]:
    """Fetch contacts list from a Telegram account with maximum available data.

    Возвращает по каждому контакту всё, что реально отдаёт API: user_id,
    access_hash, username, phone, имя/фамилия, флаги (mutual, premium, verified,
    scam, fake, restricted), тип «был в сети» + время, и ОЦЕНОЧНУЮ дату
    регистрации по user_id (Telegram точную не отдаёт — см. tg_userid_date).
    Удалённые аккаунты и боты исключаются (это не адресная книга людей).
    Пустой список = у аккаунта реально нет контактов; сбой чтения — исключение.
    """
    from telethon.tl.functions.contacts import GetContactsRequest
    from services.tg_userid_date import estimate_registration_date

    # Чтение контактов — низкорисковая одиночная операция: не блокируем из-за
    # отсутствия/недоступности прокси (в permissive-политике уходит в прямое
    # соединение, чтобы синхронизация не упиралась в «нужен прокси»).
    client = _make_client(session_string, _acc, low_risk=True)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        result = await asyncio.wait_for(client(GetContactsRequest(hash=0)), timeout=_OP_TIMEOUT)
        mutual_ids = {c.user_id for c in getattr(result, "contacts", []) if getattr(c, "mutual", False)}
        contacts = []
        for user in result.users:
            if getattr(user, "deleted", False) or getattr(user, "bot", False):
                continue
            last_seen_type, last_seen_at = _classify_last_seen(getattr(user, "status", None))
            contacts.append(
                {
                    "user_id": user.id,
                    "access_hash": getattr(user, "access_hash", None),
                    "username": getattr(user, "username", "") or "",
                    "phone": getattr(user, "phone", "") or "",
                    "first_name": getattr(user, "first_name", "") or "",
                    "last_name": getattr(user, "last_name", "") or "",
                    "is_mutual": user.id in mutual_ids,
                    "is_premium": bool(getattr(user, "premium", False)),
                    "is_verified": bool(getattr(user, "verified", False)),
                    "is_scam": bool(getattr(user, "scam", False)),
                    "is_fake": bool(getattr(user, "fake", False)),
                    "is_restricted": bool(getattr(user, "restricted", False)),
                    "last_seen_type": last_seen_type,
                    "last_seen_at": last_seen_at,
                    "registered_estimate": estimate_registration_date(user.id),
                }
            )
        return contacts
    except asyncio.TimeoutError:
        # asyncio.TimeoutError несёт пустой str() → в UI была бы пустая причина.
        log.warning("get_contacts timeout (connect)")
        raise RuntimeError("аккаунт не ответил (таймаут коннекта — проверьте прокси/сессию)")
    except Exception as e:
        # НЕ глотаем в []: пустой список = «у аккаунта реально нет контактов», а
        # проглоченный сбой (мёртвая сессия/прокси) выглядел бы так же и маскировал
        # причину — синхронизация показывала «нет контактов» вместо реальной ошибки.
        # Пробрасываем; вызывающий (sync_account / инвайтер) либо репортит, либо ловит.
        log.warning("get_contacts error: %s", e)
        raise
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в get_contacts")


async def get_dialog_contacts(
    session_string: str, limit: int = 500, _acc: dict | None = None
) -> list[dict]:
    """Собеседники из ЛИЧНЫХ диалогов аккаунта — второй источник контактов.

    ЗАЧЕМ. `get_contacts` читает только адресную книгу (GetContactsRequest). Но у
    «рабочего» аккаунта людей, с которыми он реально переписывался, обычно в разы
    больше, чем сохранённых контактов: собеседник в ЛС не попадает в адресную
    книгу, пока его вручную не «добавить в контакты». Конкуренты (TeleRaptor и
    др.) собирают именно этих людей — поэтому у них «контактов» много, а у нас по
    той же учётке было пусто. Это и есть «у аккаунта есть контакты, система их не
    обнаруживает».

    Возвращает тот же формат dict, что и `get_contacts` (те же ключи), чтобы
    sync_account мог слить оба источника без спецобработки. Боты и удалённые
    исключаются. Пустой список = нет личных диалогов; сбой = исключение (как в
    get_contacts, чтобы не маскировать мёртвую сессию под «нет контактов»).
    """
    from telethon.tl.types import User
    from services.tg_userid_date import estimate_registration_date

    client = _make_client(session_string, _acc, low_risk=True)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        out: list[dict] = []
        seen: set[int] = set()
        from services.dialog_walk import DialogWalk
        _walk = DialogWalk(client, where="get_dialog_contacts", limit=limit)
        async for dialog in _walk:
            try:
                if not getattr(dialog, "is_user", False):
                    continue
                user = dialog.entity
            except Exception:
                continue
            if not isinstance(user, User):
                continue
            if getattr(user, "deleted", False) or getattr(user, "bot", False):
                continue
            if getattr(user, "is_self", False) or user.id in seen:
                continue
            seen.add(user.id)
            last_seen_type, last_seen_at = _classify_last_seen(getattr(user, "status", None))
            out.append({
                "user_id": user.id,
                "access_hash": getattr(user, "access_hash", None),
                "username": getattr(user, "username", "") or "",
                "phone": getattr(user, "phone", "") or "",
                "first_name": getattr(user, "first_name", "") or "",
                "last_name": getattr(user, "last_name", "") or "",
                # Собеседник взаимен только если он в адресной книге; здесь
                # источник — диалог, поэтому mutual не утверждаем.
                "is_mutual": False,
                "is_premium": bool(getattr(user, "premium", False)),
                "is_verified": bool(getattr(user, "verified", False)),
                "is_scam": bool(getattr(user, "scam", False)),
                "is_fake": bool(getattr(user, "fake", False)),
                "is_restricted": bool(getattr(user, "restricted", False)),
                "last_seen_type": last_seen_type,
                "last_seen_at": last_seen_at,
                "registered_estimate": estimate_registration_date(user.id),
                "source": "dialog",
            })
        # Сбой = исключение (см. докстринг): неполный обход не выдаём за весь.
        if _walk.error is not None:
            raise _walk.error
        return out
    except asyncio.TimeoutError:
        log.warning("get_dialog_contacts timeout (connect)")
        raise RuntimeError("аккаунт не ответил (таймаут коннекта — проверьте прокси/сессию)")
    except Exception as e:
        log.warning("get_dialog_contacts error: %s", e)
        raise
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в get_dialog_contacts")


async def kick_from_channel(
    session_string: str,
    channel_id: int,
    user_id: int,
    _acc: dict | None = None,
) -> bool:
    """Kick (ban + unban) a user from a channel/group."""
    from telethon.tl.functions.channels import EditBannedRequest
    from telethon.tl.types import ChatBannedRights

    client = _make_client(session_string, _acc)
    client = timeboxed(client)   # потолок на запрос: см. _Timeboxed
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        channel = await client.get_entity(channel_id)
        user = await client.get_entity(user_id)
        # Ban
        banned = ChatBannedRights(until_date=None, view_messages=True)
        await client(
            EditBannedRequest(channel=channel, participant=user, banned_rights=banned)
        )
        await asyncio.sleep(1)
        # Unban (kick, not permanent ban)
        unbanned = ChatBannedRights(until_date=None)
        await client(
            EditBannedRequest(channel=channel, participant=user, banned_rights=unbanned)
        )
        return True
    except Exception as e:
        log.exception("kick_from_channel error: %s", e)
        return False
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в kick_from_channel")


async def promote_to_admin_ex(
    session_string: str,
    channel_id: int | str,
    user_id: int,
    _acc: dict | None = None,
    access_hash: int = 0,
    post_messages: bool = True,
    invite_users: bool = True,
    change_info: bool = False,
    delete_messages: bool = False,
    ban_users: bool = False,
    pin_messages: bool = False,
    manage_call: bool = False,
    add_admins: bool = False,
    anonymous: bool = False,
    pool=None,
) -> tuple[bool, str]:
    """Выдать пользователю права админа в канале/группе.

    pool — если передан, пауза Telegram промоутеру пишется в общий пульс
    (flood_engine.note_flood) и видна соседним процессам; без него — только
    процессный кулдаун. Записывается в любом случае: раньше «flood» возвращался
    вызывающему и терялся, и промоутер — самый ценный аккаунт инвайта — снова
    получал EditAdmin под уже действующей паузой.

    anonymous=True прячет личность админа: его действия (в т.ч. системные
    вступления новых участников через промоут-трюк) в списке участников/логе
    чата подписываются названием чата, а не именем аккаунта. Для массового
    инвайта это снижает заметность — иначе всплеск свежепромоутнутых видимых
    админов сам по себе сигнал для других участников/детекта чата.

    Возвращает (успех, причина). Причина нужна вызывающему, чтобы отличить
    временный сбой от окончательного отказа:

      ""                — успех;
      "not_participant" — пользователь ещё не участник. ВРЕМЕННО: вступление
                          могло не успеть зарегистрироваться, повтор через
                          несколько секунд обычно проходит;
      "no_add_admins"   — у выдающего нет права add_admins. ОКОНЧАТЕЛЬНО для
                          этого промоутера, повторять с ним бессмысленно;
      "admins_too_much" — у ЧАТА исчерпан лимит одновременных админов
                          (Telegram: CHAT_ADMINS_TOO_MUCH). ВРЕМЕННО в смысле
                          «не для этого пользователя окончательно» — освободится,
                          если кто-то из текущих админов будет снят
                          (op_worker._exec_mass_invite ротирует места: у
                          отработавшего свой батч аккаунта права снимаются,
                          следующий в очереди получает их взамен);
      "rights_forbidden"— у выдающего нет самих выдаваемых прав (RIGHT_FORBIDDEN
                          и без анонимности). ОКОНЧАТЕЛЬНО для этого промоутера;
      "flood"           — Telegram просит подождать. ВРЕМЕННО;
      "error"           — прочее, считаем временным.

    Раньше функция на все случаи отдавала False, и вызывающий не мог отличить
    «подожди секунду» от «этот аккаунт не сможет никогда». Инвайт из-за этого
    выводил аккаунт из круга навсегда после первой же неудачи — чаще всего по
    not_participant, то есть на ровном месте.
    """
    from telethon.tl.functions.channels import EditAdminRequest
    from telethon.tl.types import ChatAdminRights, PeerUser
    from telethon.errors import (
        ChatAdminRequiredError, RightForbiddenError, UserNotParticipantError,
    )

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)

        channel = await _resolve_channel_peer(client, channel_id, access_hash)
        try:
            input_user = await asyncio.wait_for(client.get_input_entity(PeerUser(user_id=user_id)), timeout=_OP_TIMEOUT)
        except (ValueError, TypeError):
            # StringSession НЕ хранит кэш сущностей между подключениями, поэтому
            # get_input_entity(PeerUser(id)) на свежем клиенте-промоутере не может
            # разрешить участника по голому id (нет access_hash). Это и есть причина
            # «администраторов не назначает» при автовыдаче: промоутер не видит
            # инвайтеров. Прогреваем кэш участниками канала (инвайтер — участник),
            # затем повторяем. Ветка срабатывает только при промахе прямого резолва.
            try:
                await asyncio.wait_for(
                    client.get_participants(channel, limit=_PROMOTE_WARM_LIMIT),
                    timeout=60)
            except Exception:
                log_exc_swallow(log, "promote_to_admin: participant warm failed")
            input_user = await asyncio.wait_for(client.get_input_entity(PeerUser(user_id=user_id)), timeout=_OP_TIMEOUT)

        def _rights(anon: bool):
            return ChatAdminRights(
                post_messages=post_messages,
                edit_messages=False,
                delete_messages=delete_messages,
                ban_users=ban_users,
                invite_users=invite_users,
                pin_messages=pin_messages,
                add_admins=add_admins,
                manage_call=manage_call,
                other=False,
                change_info=change_info,
                anonymous=anon,
                manage_topics=False,
            )

        _anon_now = [bool(anonymous)]

        async def _grant():
            """EditAdmin с откатом анонимности при RIGHT_FORBIDDEN.

            Админ передаёт только те права, что есть у него самого. Промоутер —
            не создатель, а админ с «Назначать админов» — анонимности обычно не
            имеет (в канале её в клиенте не включить вовсе), и Telegram отвечает
            RIGHT_FORBIDDEN на КАЖДУЮ выдачу с anonymous=True. Раньше это
            уходило в «error» → три одинаковых отказа → инвайтер выводился из
            круга «без прав», и весь флот, кроме промоутера, пропускал ход.
            Анонимность — пожелание, а не условие работы: без неё права
            выдаются, инвайт идёт. Отказ и без неё — окончательный
            (rights_forbidden): у промоутера нет самих выдаваемых прав.
            """
            try:
                await asyncio.wait_for(client(EditAdminRequest(
                    channel=channel, user_id=input_user,
                    admin_rights=_rights(_anon_now[0]), rank="")), timeout=_OP_TIMEOUT)
            except RightForbiddenError:
                if not _anon_now[0]:
                    raise
                log.info("promote_to_admin: промоутер не может выдать анонимность "
                         "в %s — выдаём права без неё", channel_id)
                _anon_now[0] = False
                await asyncio.wait_for(client(EditAdminRequest(
                    channel=channel, user_id=input_user,
                    admin_rights=_rights(False), rank="")), timeout=_OP_TIMEOUT)

        await _grant()
        log.info(
            "promote_to_admin: user %s promoted in channel %s", user_id, channel_id
        )
        return True, ""
    except UserNotParticipantError:
        # Аккаунт ещё не в канале. Вместо отказа промоутер САМ добавляет его
        # (InviteToChannel) и повторяет выдачу прав — операция «назначить всех
        # админами» становится самодостаточной и не требует отдельного вступления
        # флотом. Главная причина «9 из 51» у владельца: 42 аккаунта не были
        # участниками. Приватность/лимит обрабатываем честно ниже.
        try:
            from telethon.tl.functions.channels import InviteToChannelRequest
            _req = InviteToChannelRequest(channel=channel, users=[input_user])
            await pace_turn(client, _req)
            await asyncio.wait_for(client(_req), timeout=_OP_TIMEOUT)
            await asyncio.sleep(1.5)  # дать вступлению зарегистрироваться
            await _grant()
            log.info("promote_to_admin: user %s добавлен промоутером и повышен в %s",
                     user_id, channel_id)
            return True, ""
        except UserNotParticipantError:
            return False, "not_participant"
        except ChatAdminRequiredError:
            return False, "no_add_admins"
        except RightForbiddenError:
            return False, "rights_forbidden"
        except Exception as _ie:
            _in = type(_ie).__name__
            if "AdminsTooMuch" in _in:
                return False, "admins_too_much"
            if "Flood" in _in or "Wait" in _in:
                try:
                    from services import flood_engine as _fe
                    await _fe.note_flood(pool, (_acc or {}).get("id"), _ie, "promote")
                except Exception:
                    log_exc_swallow(log, "promote_to_admin: flood record (invite) failed")
                return False, "flood"
            log.warning("promote_to_admin: авто-вступление не удалось user=%s chan=%s: %s",
                        user_id, channel_id, _ie)
            return False, "not_participant"
    except ChatAdminRequiredError:
        log.warning(
            "promote_to_admin: calling account lacks add_admins right in %s", channel_id
        )
        return False, "no_add_admins"
    except RightForbiddenError:
        # Даже без анонимности: у промоутера нет самих выдаваемых прав
        # (например, «Добавлять подписчиков»). Повтор с ним бессмысленен.
        log.warning(
            "promote_to_admin: промоутер не владеет выдаваемыми правами в %s", channel_id
        )
        return False, "rights_forbidden"
    except Exception as e:
        _name = type(e).__name__
        log.warning(
            "promote_to_admin error user=%s chan=%s: %s", user_id, channel_id, e
        )
        # Telethon генерирует классы ошибок из строки RPC-ответа Telegram —
        # для превышения лимита одновременных админов чата это
        # CHAT_ADMINS_TOO_MUCH → ChatAdminsTooMuchError. Матчим по подстроке
        # (не импортируем класс напрямую): в песочнице этой сессии telethon не
        # ставится (нативный pyaes не собирается, см. CLAUDE.md), проверить
        # точное имя класса на живой библиотеке нечем — подстрока устойчивее
        # к разночтениям версий, чем импорт конкретного символа.
        if "AdminsTooMuch" in _name:
            return False, "admins_too_much"
        if "Flood" in _name or "Wait" in _name:
            try:
                from services import flood_engine as _fe
                await _fe.note_flood(pool, (_acc or {}).get("id"), e, "promote")
            except Exception:
                log_exc_swallow(log, "promote_to_admin: flood record failed")
            return False, "flood"
        return False, "error"
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в promote_to_admin")


async def demote_from_admin(
    session_string: str,
    channel_id: int | str,
    user_id: int,
    _acc: dict | None = None,
    access_hash: int = 0,
) -> bool:
    """Снять права админа (все флаги — False), оставив пользователя обычным
    участником. Зеркало promote_to_admin_ex с обратным набором прав — нужно
    для ротации мест: у аккаунта, отработавшего свой батч инвайта, забираем
    место, чтобы освободить его для следующего в очереди (см. docstring
    "admins_too_much" выше и op_worker._exec_mass_invite).

    Best-effort: сбой не критичен для самого инвайта (аккаунт просто остаётся
    админом дольше, чем нужно) — вызывающий не обязан считать это провалом
    операции, только залогировать и продолжить."""
    from telethon.tl.functions.channels import EditAdminRequest
    from telethon.tl.types import ChatAdminRights, PeerUser

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        channel = await _resolve_channel_peer(client, channel_id, access_hash)
        try:
            input_user = await asyncio.wait_for(client.get_input_entity(PeerUser(user_id=user_id)), timeout=_OP_TIMEOUT)
        except (ValueError, TypeError):
            try:
                await asyncio.wait_for(
                    client.get_participants(channel, limit=_PROMOTE_WARM_LIMIT), timeout=60)
            except Exception:
                log_exc_swallow(log, "demote_from_admin: participant warm failed")
            input_user = await asyncio.wait_for(client.get_input_entity(PeerUser(user_id=user_id)), timeout=_OP_TIMEOUT)
        rights = ChatAdminRights(
            post_messages=False, edit_messages=False, delete_messages=False,
            ban_users=False, invite_users=False, pin_messages=False, add_admins=False,
            manage_call=False, other=False, change_info=False, anonymous=False,
            manage_topics=False,
        )
        await asyncio.wait_for(
            client(EditAdminRequest(
                channel=channel, user_id=input_user, admin_rights=rights, rank="")),
            timeout=_OP_TIMEOUT)
        log.info("demote_from_admin: user %s demoted in channel %s", user_id, channel_id)
        return True
    except Exception as e:
        log.warning("demote_from_admin error user=%s chan=%s: %s", user_id, channel_id, e)
        return False
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в demote_from_admin")


async def demote_from_admin_batch(
    session_string: str,
    channel_id: int | str,
    user_ids: list[int],
    _acc: dict | None = None,
    access_hash: int = 0,
) -> dict[int, bool]:
    """Снять права админа у НЕСКОЛЬКИХ пользователей ОДНИМ подключением.

    Зачем это отдельная функция, а не просто N вызовов demote_from_admin.
    demote_from_admin (как и promote_to_admin_ex рядом) коннектится напрямую
    (_make_client + client.connect()), БЕЗ мьютекса сессии из connect_client —
    и это осознанно: вызывающая сторона (op_worker._exec_mass_invite) держит
    ВСЕГДА ровно один промоутер на операцию и вызывала promote/demote строго
    ПОСЛЕДОВАТЕЛЬНО, поэтому отдельный мьютекс был не нужен.

    На живом прогоне это допущение сломал ребаланс флота: он может разом
    вывести из круга десяток+ аккаунтов, и наивный параллельный запуск
    demote_from_admin на каждого (services/op_worker.py, ротация мест админа)
    открыл бы НЕСКОЛЬКО одновременных подключений на ОДНОЙ И ТОЙ ЖЕ сессии
    промоутера — то есть ровно AUTH_KEY_DUPLICATED, от которого мьютекс в
    connect_client в принципе и защищает. Здесь вместо параллельных
    подключений — одно подключение на весь пакет: коннект (и разогрев кеша
    участников) один раз, дальше только быстрые EditAdminRequest подряд —
    ни гонки за сессию, ни N связей поднимать не нужно.

    Возвращает {user_id: успех}. Best-effort как и demote_from_admin: сбой на
    одном user_id не прерывает остальных."""
    from telethon.tl.functions.channels import EditAdminRequest
    from telethon.tl.types import ChatAdminRights, PeerUser

    out: dict[int, bool] = {int(u): False for u in user_ids}
    if not user_ids:
        return out
    rights = ChatAdminRights(
        post_messages=False, edit_messages=False, delete_messages=False,
        ban_users=False, invite_users=False, pin_messages=False, add_admins=False,
        manage_call=False, other=False, change_info=False, anonymous=False,
        manage_topics=False,
    )
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        channel = await _resolve_channel_peer(client, channel_id, access_hash)
        _warmed = False
        for uid in user_ids:
            try:
                try:
                    input_user = await asyncio.wait_for(
                        client.get_input_entity(PeerUser(user_id=uid)),
                        timeout=_OP_TIMEOUT)
                except (ValueError, TypeError):
                    if not _warmed:
                        try:
                            await asyncio.wait_for(
                                client.get_participants(channel, limit=_PROMOTE_WARM_LIMIT),
                                timeout=60)
                        except Exception:
                            log_exc_swallow(log, "demote_from_admin_batch: participant warm failed")
                        _warmed = True
                    input_user = await asyncio.wait_for(
                        client.get_input_entity(PeerUser(user_id=uid)),
                        timeout=_OP_TIMEOUT)
                await asyncio.wait_for(client(EditAdminRequest(
                    channel=channel, user_id=input_user, admin_rights=rights, rank="")), timeout=_OP_TIMEOUT)
                out[int(uid)] = True
            except Exception as e:
                log.warning("demote_from_admin_batch error user=%s chan=%s: %s",
                            uid, channel_id, e)
        log.info("demote_from_admin_batch: %d/%d demoted in channel %s",
                 sum(1 for v in out.values() if v), len(user_ids), channel_id)
    except Exception as e:
        log.warning("demote_from_admin_batch connect error chan=%s: %s", channel_id, e)
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в demote_from_admin_batch")
    return out



async def promote_to_admin(*args, **kwargs) -> bool:
    """Прежний контракт: только «получилось или нет».

    Оставлен как есть ради десяти существующих вызывающих — менять их всех
    ради причины отказа незачем. Кому причина нужна (инвайт: отличить
    «подожди» от «никогда»), зовёт promote_to_admin_ex.
    """
    ok, _reason = await promote_to_admin_ex(*args, **kwargs)
    return ok


async def set_discussion_group(
    session_string: str,
    channel_id: int | str,
    group_id: int | str,
    _acc: dict | None = None,
    channel_hash: int = 0,
    group_hash: int = 0,
) -> bool:
    """Привязать группу как чат обсуждений (комментарии) к каналу.

    Вызывающий аккаунт должен быть админом обоих объектов. Группа должна быть
    супергруппой. Возвращает True при успехе. Используется связками (ребро
    'attach': чат прикреплён к каналу)."""
    from telethon.tl.functions.channels import SetDiscussionGroupRequest

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        channel = await _resolve_channel_peer(client, channel_id, channel_hash)
        group = await _resolve_channel_peer(client, group_id, group_hash)
        await asyncio.wait_for(client(SetDiscussionGroupRequest(broadcast=channel, group=group)), timeout=_OP_TIMEOUT)
        log.info("set_discussion_group: group %s linked to channel %s", group_id, channel_id)
        return True
    except Exception as e:
        log.warning("set_discussion_group error chan=%s group=%s: %s",
                    channel_id, group_id, e)
        return False
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в set_discussion_group")


async def create_forum_supergroup(
    session_string: str,
    title: str,
    about: str = "",
    _acc: dict | None = None,
    *,
    brand_promo: bool = True,
) -> dict:
    """Создать супергруппу и включить форум-режим (нода-комьюнити mini-Discord).

    Возвращает {channel_id, access_hash, title, error?}. Форум-режим нужен, чтобы
    каналы ноды были топиками. Один клиент: create → ToggleForum."""
    from telethon.tl.functions.channels import ToggleForumRequest

    res = await create_channel(session_string, title, about=about, megagroup=True, _acc=_acc, brand_promo=brand_promo)
    if not isinstance(res, dict) or res.get("error") or not res.get("channel_id"):
        return res if isinstance(res, dict) else {"error": "create failed"}
    ch_id = res["channel_id"]
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity = await _resolve_channel_peer(client, ch_id, int(res.get("access_hash") or 0))
        await asyncio.wait_for(client(ToggleForumRequest(channel=entity, enabled=True)), timeout=_OP_TIMEOUT)
        res["forum"] = True
    except Exception as e:
        log.warning("create_forum_supergroup: toggle forum failed chan=%s: %s", ch_id, e)
        res["forum"] = False
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в create_forum_supergroup")
    return res


async def add_bot_as_forum_admin(
    session_string: str,
    channel_id: int | str,
    bot_username: str,
    _acc: dict | None = None,
    access_hash: int = 0,
) -> dict:
    """Добавить бота в супергруппу и выдать ему права админа форум-сообщества.

    Для Community Builder: владелец создаёт группу своим аккаунтом, а
    разворачивает её основной бот Infragram — значит бот должен стать
    администратором с правами на профиль, темы, закрепы, удаление и блокировки
    (ровно community_builder.REQUIRED_BOT_RIGHTS) и правом звать участников.

    Бот резолвится ПО USERNAME: аккаунт-создатель бота ещё не видел, поэтому
    get_input_entity(PeerUser(id)) на голом id не сработал бы (нет access_hash),
    а username Telegram разрешает всегда. Вступление бота и выдача прав — один
    клиент.

    Возвращает {ok, bot_id?, error?}. Повторный вызов безопасен: бот уже в
    группе — InviteToChannel это переживает, права переустанавливаются."""
    if not session_string:
        return {"ok": False, "error": "session_str отсутствует"}
    uname = (bot_username or "").lstrip("@").strip()
    if not uname:
        return {"ok": False, "error": "не задан username бота"}
    from telethon.tl.functions.channels import EditAdminRequest, InviteToChannelRequest
    from telethon.tl.types import ChatAdminRights

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        channel = await _resolve_channel_peer(client, channel_id, access_hash)
        bot = await asyncio.wait_for(client.get_input_entity(uname), timeout=_OP_TIMEOUT)
        bot_id = int(getattr(bot, "user_id", 0) or 0)
        try:
            _req = InviteToChannelRequest(channel=channel, users=[bot])
            await pace_turn(client, _req)
            await asyncio.wait_for(client(_req), timeout=_OP_TIMEOUT)
        except Exception as e:
            # Уже участник — не ошибка; остальное пробрасываем.
            if "USER_ALREADY_PARTICIPANT" not in str(e).upper().replace(" ", "_"):
                raise
        await asyncio.sleep(1.2)   # дать вступлению зарегистрироваться до выдачи прав
        rights = ChatAdminRights(
            post_messages=False, edit_messages=False, delete_messages=True,
            ban_users=True, invite_users=True, pin_messages=True, add_admins=False,
            manage_call=False, other=True, change_info=True, anonymous=False,
            manage_topics=True,
        )
        await asyncio.wait_for(client(EditAdminRequest(
            channel=channel, user_id=bot, admin_rights=rights, rank="")), timeout=_OP_TIMEOUT)
        log.info("add_bot_as_forum_admin: бот @%s админ в %s", uname, channel_id)
        return {"ok": True, "bot_id": bot_id}
    except Exception as e:
        from telethon.errors import FloodWaitError
        if isinstance(e, FloodWaitError):
            return {"ok": False, "error": f"FloodWait {e.seconds}с", "flood_wait": e.seconds}
        log.warning("add_bot_as_forum_admin error bot=@%s chan=%s: %s", uname, channel_id, e)
        return {"ok": False, "error": str(e)[:200]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в add_bot_as_forum_admin")


async def forward_new_posts(
    session_string: str,
    source_channel_id: int | str,
    target_channel_id: int | str,
    since_msg_id: int = 0,
    limit: int = 20,
    _acc: dict | None = None,
    on_forwarded=None,
) -> dict:
    """Переслать новые посты источника в цель (кросспостинг связки).

    Берёт до `limit` сообщений источника новее since_msg_id (в хронологическом
    порядке) и форвардит в цель. Возвращает {forwarded, last_msg_id, error?}.
    Аккаунт должен видеть источник и уметь постить в цель.

    `on_forwarded(msg_id)` — необязательный async-колбэк, который вызывается
    СРАЗУ после каждой удачной пересылки. Он нужен для живучести, а не для
    отчётности: курсор связки двигает вызывающий, и без колбэка он получал
    новое значение только по возврату функции. Если процесс умирал посередине
    (контейнер перезапускается на каждом деплое рабочей ветки, а пересылка
    двадцати постов с человеческими паузами идёт минуту-полторы), курсор
    оставался на месте, и следующий прогон отправлял те же посты В ЦЕЛЕВОЙ
    КАНАЛ ВТОРОЙ РАЗ. Владелец видел дубли у подписчиков, а Telegram — повтор
    одинакового содержимого с одного аккаунта. Сбой колбэка не роняет
    пересылку: уже отправленное отменить нельзя, и терять из-за записи в базу
    остаток пачки незачем."""
    client = _make_client(session_string, _acc)
    forwarded = 0
    since = int(since_msg_id or 0)
    last_id = since
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        source = await _resolve_channel_peer(client, source_channel_id, 0)
        target = await _resolve_channel_peer(client, target_channel_id, 0)
        # Новая связка (курсор=0): не сваливаем старый бэклог в цель — просто
        # ставим курсор на текущий последний пост и стартуем отслеживание с «сейчас».
        if since <= 0:
            latest = await asyncio.wait_for(client.get_messages(source, limit=1), timeout=_OP_TIMEOUT)
            seed = int(getattr(latest[0], "id", 0)) if latest else 0
            return {"forwarded": 0, "last_msg_id": seed, "seeded": True}
        # min_id=since → только новее курсора; reverse=True → хронологически.
        msgs = []
        async for m in client.iter_messages(source, min_id=since,
                                             limit=limit, reverse=True):
            if getattr(m, "service", False):
                continue
            msgs.append(m)
        for m in msgs:
            try:
                await asyncio.wait_for(client.forward_messages(target, m), timeout=_OP_TIMEOUT)
                forwarded += 1
                last_id = max(last_id, int(getattr(m, "id", 0) or 0))
                if on_forwarded is not None:
                    try:
                        await on_forwarded(last_id)
                    except Exception:
                        log_exc_swallow(
                            log, "forward_new_posts: колбэк прогресса не сработал")
                await asyncio.sleep(random.uniform(1.5, 4.0))
            except Exception as e:
                log.warning("forward_new_posts fwd src=%s dst=%s: %s",
                            source_channel_id, target_channel_id, e)
        return {"forwarded": forwarded, "last_msg_id": last_id}
    except Exception as e:
        log.warning("forward_new_posts error src=%s dst=%s: %s",
                    source_channel_id, target_channel_id, e)
        return {"forwarded": forwarded, "last_msg_id": last_id, "error": str(e)[:160]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в forward_new_posts")


# ══════════════════════════════════════════════════════════════════════════════
# CONTENT OPERATIONS
# ══════════════════════════════════════════════════════════════════════════════


async def pin_last_channel_post(
    session_string: str,
    channel_id: int | str,
    access_hash: int = 0,
    username: str = "",
    _acc: dict | None = None,
    silent: bool = True,
    *,
    before_pin=None,
) -> dict:
    """Закрепить последний пост в канале от имени аккаунта.

    Возвращает {"pinned_msg_id": int} при успехе либо {"error": str, ...}.
    Требует, чтобы аккаунт был админом канала с правом pin_messages.
    """
    if not session_string:
        return {"error": "session_str отсутствует — сессия недоступна"}
    from telethon.tl.types import InputPeerChannel
    from telethon.tl.functions.messages import UpdatePinnedMessageRequest
    from telethon.errors import (
        FloodWaitError,
        ChatAdminRequiredError,
        MessageIdInvalidError,
        AuthKeyUnregisteredError,
    )

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)

        # Публичный @username — валидная ссылка на канал, но не число. Раньше
        # int("@channel") выполнялся до следующей проверки и делал заявленную
        # Strategy 2a недостижимой.
        _numeric_channel_id = isinstance(channel_id, int) or (
            isinstance(channel_id, str) and channel_id.lstrip("-").isdigit()
        )
        cid = abs(int(channel_id)) if _numeric_channel_id else 0
        if before_pin is not None:
            peer = await _resolve_managed_channel(client, channel_id, access_hash, username)
        elif access_hash and cid > 0:
            peer = InputPeerChannel(channel_id=cid, access_hash=access_hash)
        elif isinstance(channel_id, str) and not channel_id.lstrip("-").isdigit():
            peer = channel_id
        elif username:
            peer = await asyncio.wait_for(
                client.get_entity(f"@{username.lstrip('@')}"), timeout=10.0)
        else:
            peer = await asyncio.wait_for(
                client.get_entity(_normalize_channel_id(channel_id)), timeout=10.0)

        msgs = await asyncio.wait_for(
            client.get_messages(peer, limit=1), timeout=_OP_TIMEOUT)
        if not msgs:
            return {"error": "В канале нет сообщений для закрепления"}
        last_id = msgs[0].id
        if before_pin is not None:
            await before_pin(last_id)
        await asyncio.wait_for(
            client(UpdatePinnedMessageRequest(peer=peer, id=last_id, silent=silent)),
            timeout=_OP_TIMEOUT)
        return {"pinned_msg_id": last_id}
    except FloodWaitError as e:
        return {"error": f"Флуд-лимит: подождите {e.seconds}с", "flood_wait": e.seconds, "pin_rejected": True}
    except ChatAdminRequiredError:
        return {"error": "Требуются права администратора канала (pin_messages)", "banned": True, "pin_rejected": True}
    except MessageIdInvalidError:
        return {"error": "Сообщение недоступно для закрепления", "pin_rejected": True}
    except AuthKeyUnregisteredError:
        return {"error": "AUTH_KEY: сессия недействительна", "pin_rejected": True}
    except asyncio.TimeoutError:
        _record_proxy_fail(_acc, "pin")
        return {"error": "Timeout при подключении — прокси недоступен", "proxy_error": True}
    except Exception as e:
        log.warning("pin_last_channel_post error: %s", type(e).__name__)
        if before_pin is not None:
            return {"error": "Не удалось подтвердить канал или закрепить пост"}
        return {"error": str(e)[:150]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в pin_last_channel_post")


async def post_to_channel(
    session_string: str,
    channel_id: int | str,
    text: str,
    access_hash: int = 0,
    username: str = "",
    _acc: dict | None = None,
    media_file_id: str | None = None,
    media_type: str | None = None,
    media_bytes: bytes | None = None,
    media_filename: str = "media",
    media_items: list[tuple[bytes, str]] | None = None,
) -> dict:
    """Post a text (or media+caption) message to a channel/group.

    Peer resolution order (fastest to slowest):
    1. access_hash → InputPeerChannel directly (zero API calls)
    2. username → client.get_entity("@username") (one ResolveUsername call)
    3. channel_id → client.get_entity(id) (one GetChannels call, works for public)
    4. iter_dialogs(500) fallback (slow, last resort)
    media_bytes: raw file bytes to send as media (preferred over file_id for Telethon).

    Returns {"msg_id": int} on success or {"error": str, "flood_wait"?: int} on failure.
    """
    if not session_string:
        return {"error": "session_str отсутствует — сессия недоступна"}
    from services import postbot

    postbot_reference = postbot.parse_reference(text)
    if postbot.has_explicit_intent(text) and not postbot_reference:
        return {
            "error": "Неверный формат. Укажите @PostBot и один код публикации",
            "validation_error": True,
        }
    if postbot_reference and (media_bytes or media_file_id or media_items):
        return {
            "error": (
                "Публикация PostBot уже содержит собственные вложения. "
                "Удалите отдельно добавленное медиа"
            ),
            "validation_error": True,
        }
    from telethon.tl.types import InputPeerChannel
    from telethon.errors import (
        FloodWaitError,
        ChatWriteForbiddenError,
        UserNotParticipantError,
        UserBannedInChannelError,
        AuthKeyUnregisteredError,
        ChatAdminRequiredError,
    )

    client = _make_client(session_string, _acc)
    try:
        await _connect_and_track(client, _acc, "post")

        # Strategy 1: access_hash → direct InputPeerChannel (no API call).
        # Публичный @username нельзя преобразовывать в int до Strategy 2a.
        _numeric_channel_id = isinstance(channel_id, int) or (
            isinstance(channel_id, str) and channel_id.lstrip("-").isdigit()
        )
        cid = abs(int(channel_id)) if _numeric_channel_id else 0
        if access_hash and cid > 0:
            peer = InputPeerChannel(channel_id=cid, access_hash=access_hash)
        elif isinstance(channel_id, str) and not channel_id.lstrip("-").isdigit():
            # Strategy 2a: caller passed @username string directly
            peer = channel_id
        elif username:
            # Strategy 2b: @username from DB — single ResolveUsername API call
            uname = username.lstrip("@")
            peer = await asyncio.wait_for(client.get_entity(f"@{uname}"), timeout=10.0)
        else:
            # Strategy 3: get_entity по id. ГОЛЫЙ int тут роняет «Invalid channel
            # object»: без access_hash и без метки Telethon не понимает, что число
            # — это канал (ровно эта ошибка ловилась в проде при публикации
            # администратора). PeerChannel(id) задаёт тип явно, и Telethon сам
            # добирает access_hash через getChannels (публикующий аккаунт —
            # админ канала, то есть участник). Голый id — запасной вариант.
            peer = None
            _nid = _normalize_channel_id(channel_id)
            from telethon.tl.types import PeerChannel as _PeerChannel
            for _ref in (_PeerChannel(_nid), _nid):
                try:
                    peer = await asyncio.wait_for(
                        client.get_entity(_ref), timeout=10.0)
                    break
                except Exception as e:
                    log.debug("post_to_channel: get_entity(%r) failed: %s", _ref, e)

            if peer is None:
                # Strategy 4: full dialog scan (last resort, slow)
                from services.dialog_walk import DialogWalk
                async for _d in DialogWalk(client, where="post_to_channel",
                                           limit=500):
                    try:
                        eid = getattr(_d.entity, "id", None)
                    except Exception as e:
                        log.debug("post_to_channel: entity.id error: %s", e)
                        continue
                    if eid == cid:
                        peer = InputPeerChannel(
                            channel_id=cid,
                            access_hash=getattr(_d.entity, "access_hash", 0),
                        )
                        break

            if peer is None:
                return {"error": "Канал не найден в диалогах аккаунта"}

        if postbot_reference:
            msg = await postbot.publish(
                client,
                peer,
                postbot_reference,
                timeout=_OP_TIMEOUT,
            )
        elif media_items and len(media_items) > 1:
            # Альбом (media group): Telethon шлёт список файлов одной группой.
            # Подпись у альбома одна — на первом вложении, Telegram покажет её
            # под всей группой.
            import io as _io
            _files = []
            for _mb, _fn in media_items[:10]:
                _fo = _io.BytesIO(_mb)
                _fo.name = _fn or "media"
                _files.append(_fo)
            msg = await asyncio.wait_for(
                client.send_file(peer, file=_files, caption=text, parse_mode="html"),
                timeout=_OP_TIMEOUT,
            )
            # send_file со списком возвращает список сообщений — для msg_id берём первое.
            if isinstance(msg, (list, tuple)) and msg:
                msg = msg[0]
        elif (media_bytes and media_type) or media_items:
            # Send media via raw bytes (Bot API file_ids don't work in MTProto/Telethon).
            import io as _io
            if media_items:
                _mb, _fn = media_items[0]
                file_obj = _io.BytesIO(_mb)
                file_obj.name = _fn or media_filename
            else:
                file_obj = _io.BytesIO(media_bytes)
                file_obj.name = media_filename
            msg = await asyncio.wait_for(
                client.send_file(peer, file=file_obj, caption=text, parse_mode="html"),
                timeout=_OP_TIMEOUT,
            )
        else:
            msg = await asyncio.wait_for(
                client.send_message(peer, text, parse_mode="html"),
                timeout=_OP_TIMEOUT,
            )
        # Return resolved access_hash so caller can persist it to DB (avoids repeated dialog scans)
        resolved_hash = getattr(peer, "access_hash", 0) if hasattr(peer, "access_hash") else 0
        response = {
            "msg_id": getattr(msg, "id", None),
            "resolved_access_hash": resolved_hash or 0,
        }
        if postbot_reference:
            response["source"] = "postbot"
        return response
    except postbot.PostBotPublishError as e:
        return {"error": str(e), "postbot_error": True}
    except FloodWaitError as e:
        return {"error": f"Флуд-лимит: подождите {e.seconds}с", "flood_wait": e.seconds}
    except UserBannedInChannelError as e:
        return {"error": f"Аккаунт забанен в канале: {e}", "banned": True}
    except ChatWriteForbiddenError:
        return {"error": "Нет прав для публикации (аккаунт не является админом канала)", "banned": True}
    except ChatAdminRequiredError:
        return {"error": "Требуются права администратора канала", "banned": True}
    except UserNotParticipantError:
        return {"error": "Аккаунт не является участником канала"}
    except AuthKeyUnregisteredError as e:
        return {"error": f"AUTH_KEY: сессия недействительна (другой DC или отозвана): {e}"}
    except asyncio.TimeoutError:
        _record_proxy_fail(_acc, "post")
        return {
            "error": "Timeout при подключении — прокси недоступен",
            "proxy_error": True,
        }
    except (OSError, ConnectionError) as e:
        _busy = _busy_session_result(e)
        if _busy is not None:
            return _busy
        _record_proxy_fail(_acc, "post")
        return {"error": f"Ошибка сети (прокси?): {e}", "proxy_error": True}
    except Exception as e:
        log.warning("post_to_channel error: %s", e)
        return {"error": str(e)[:150]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в post_to_channel")


async def send_reaction(
    session_string: str,
    channel_id: int | str,
    msg_id: int,
    emoji: str,
    _acc: dict | None = None,
) -> bool:
    """Send a reaction emoji to a specific message."""
    from telethon.tl.functions.messages import SendReactionRequest
    from telethon.tl.types import ReactionEmoji

    client = _make_client(session_string, _acc)
    client = timeboxed(client)   # потолок на запрос: см. _Timeboxed
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity = await client.get_entity(channel_id)
        await client(
            SendReactionRequest(
                peer=entity,
                msg_id=msg_id,
                reaction=[ReactionEmoji(emoticon=emoji)],
            )
        )
        return True
    except Exception as e:
        log.exception("send_reaction error: %s", e)
        return False
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в send_reaction")


async def report_peer(
    session_string: str,
    peer_username: str,
    reason: str,
    message: str = "",
    _acc: dict | None = None,
) -> bool:
    """Report a channel/user to Telegram moderators.

    reason: 'spam' | 'violence' | 'porn' | 'childabuse' | 'csam' | 'other' | …
    Цель — через общий services.report_target (t.me/ссылка/приватный инвайт).
    Неизвестный повод НЕ подменяется на Spam — только Other.
    """
    from telethon.tl.functions.account import ReportPeerRequest
    from telethon.tl.types import (
        InputReportReasonChildAbuse,
        InputReportReasonCopyright,
        InputReportReasonFake,
        InputReportReasonIllegalDrugs,
        InputReportReasonOther,
        InputReportReasonPersonalDetails,
        InputReportReasonPornography,
        InputReportReasonSpam,
        InputReportReasonViolence,
    )
    from services.report_target import ReportTargetUnresolvable, resolve_report_target

    reason_map = {
        "spam": InputReportReasonSpam(),
        "violence": InputReportReasonViolence(),
        "porn": InputReportReasonPornography(),
        "pornography": InputReportReasonPornography(),
        "childabuse": InputReportReasonChildAbuse(),
        "csam": InputReportReasonChildAbuse(),
        "drugs": InputReportReasonIllegalDrugs(),
        "fake": InputReportReasonFake(),
        "personal": InputReportReasonPersonalDetails(),
        "copyright": InputReportReasonCopyright(),
        "other": InputReportReasonOther(),
    }
    # Незнакомый ключ → Other (честный общий повод), НЕ Spam.
    tg_reason = reason_map.get(reason, InputReportReasonOther())
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity, _joined = await resolve_report_target(client, peer_username)
        await asyncio.wait_for(
            client(ReportPeerRequest(
                peer=entity, reason=tg_reason, message=message)),
            timeout=_OP_TIMEOUT)
        return True
    except ReportTargetUnresolvable as exc:
        log.info("report_peer target=%s недоступна: %s", peer_username, exc.user_message)
        return False
    except Exception as e:
        log.exception("report_peer error: %s", e)
        return False
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в report_peer")


async def report_peer_deep(
    session_string: str,
    peer_username: str,
    reason: str,
    message: str = "",
    msg_messages: list[str] | None = None,
    max_msg_reports: int = 50,
    block_after: bool = True,
    multi_reason: bool = True,
    join_first: bool = True,
    negative_react: bool = True,
    report_admins: bool = True,
    report_linked_bots: bool = True,
    forward_to_bot: bool = True,
    report_photo: bool = True,
    report_pinned: bool = True,
    report_linked_group: bool = True,
    _acc: dict | None = None,
) -> dict:
    """12-векторная атака на нелегальный ресурс за одно подключение.

    1.  ReportPeer — все доступные причины по кругу (primary + все вторичные)
    2.  ReportProfilePhoto — жалоба на фото профиля канала
    3.  JoinChannel — войти для отчётов изнутри (весят больше)
    4.  Pinned Messages — ReportRequest (закреплённые = приоритет для модераторов)
    5.  Regular Messages — ReportRequest на 50 последних (чанки по 5, все причины)
    6.  channels.ReportSpam — дополнительный спам-сигнал
    7.  Negative Reactions 👎💩 на все доступные посты (до 20)
    8.  Admins — ReportPeer на ВСЕХ администраторов
    9.  Linked Group — ReportPeer на связанную группу обсуждений
    10. Linked Bots — ReportPeer на боты из описания/постов
    11. Forward Evidence → @stopCA / @notoscam
    12. Block + Mute + Leave
    """
    import re as _re

    from telethon.tl.functions.account import ReportPeerRequest
    from telethon.tl.functions.messages import ReportRequest as MsgReportRequest
    from telethon.tl.functions.contacts import BlockRequest
    from telethon.tl.functions.channels import (
        JoinChannelRequest,
        LeaveChannelRequest,
        GetParticipantsRequest,
        GetFullChannelRequest,
    )
    from telethon.tl.functions.messages import SendReactionRequest
    from telethon.tl.types import (
        InputReportReasonSpam,
        InputReportReasonViolence,
        InputReportReasonPornography,
        InputReportReasonChildAbuse,
        InputReportReasonCopyright,
        InputReportReasonOther,
        Channel,
        ChannelParticipantsAdmins,
        ReactionEmoji,
        InputMessagesFilterPinned,
    )

    # Optional imports — newer TL layers / Telethon versions
    try:
        import importlib.util

        _has_photo_report = (
            importlib.util.find_spec("telethon.tl.functions.account") is not None
        )
    except (ImportError, ValueError):
        _has_photo_report = False

    _has_chan_spam = False
    ChanSpamRequest = None
    try:
        from telethon.tl.functions.channels import ReportSpamRequest as _CSR

        ChanSpamRequest = _CSR
        _has_chan_spam = True
    except ImportError:
        pass

    # Build reason map — try to include newer TL types
    reason_map: dict = {
        "spam": InputReportReasonSpam(),
        "violence": InputReportReasonViolence(),
        "porn": InputReportReasonPornography(),
        "pornography": InputReportReasonPornography(),
        "childabuse": InputReportReasonChildAbuse(),
        "csam": InputReportReasonChildAbuse(),
        "copyright": InputReportReasonCopyright(),
        "other": InputReportReasonOther(),
    }
    for _type_name, _key in [
        ("InputReportReasonIllegalDrugs", "drugs"),
        ("InputReportReasonPersonalDetails", "personal"),
        ("InputReportReasonFake", "fake"),
        ("InputReportReasonGeoIrrelevant", "geo"),
    ]:
        try:
            import telethon.tl.types as _tlt

            reason_map[_key] = getattr(_tlt, _type_name)()
        except Exception:
            log_exc_swallow(log, "Сбой в report_peer_deep")
    _report_bots: dict[str, str] = {
        "childabuse": "stopCA",
        "csam": "stopCA",
        "drugs": "stopCA",
        "violence": "notoscam",
        "other": "notoscam",
        "spam": "notoscam",
        "porn": "notoscam",
        "pornography": "notoscam",
    }

    # Повод — СТРОГО по реальному нарушению. Прежняя «эскалация» добавляла к
    # поводу более тяжёлые причины (порнография → ещё и насилие над детьми) —
    # подмена на тяжёлую, ровно то, на что жаловался владелец. Повод ровно один.
    tg_reason = reason_map.get(reason, InputReportReasonOther())
    all_reasons_cycle = [tg_reason]

    result = {
        "peer_reported": False,
        "multi_reason_sent": 0,
        "photo_reported": False,
        "pinned_reported": 0,
        "msg_reported": 0,
        "spam_signaled": 0,
        "reactions_sent": 0,
        "admins_reported": 0,
        "linked_group_reported": False,
        "bots_reported": 0,
        "forwarded": 0,
        "blocked": False,
        "joined": False,
    }
    msg_pool = msg_messages or [message] or [""]

    client = _make_client(session_string, _acc)
    # Тот же потолок на запрос, что и в v2. Эту версию сейчас никто не
    # зовёт (путь strike идёт через report_peer_deep_v2), но без обёртки
    # она ждёт мёртвый сокет вечно — ловушка тому, кто её вернёт.
    client = timeboxed(client)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        # Единый резолв (t.me/инвайт/паблик) — см. services.report_target.
        from services.report_target import resolve_report_target

        entity, _joined = await resolve_report_target(
            client, peer_username, timeout=_OP_TIMEOUT, full_entity=True)
        is_channel = isinstance(entity, Channel)

        # ── 1. ReportPeer — все причины по кругу ──────────────────────────
        for idx, r_obj in enumerate(all_reasons_cycle if multi_reason else [tg_reason]):
            try:
                if idx > 0:
                    await asyncio.sleep(0.35)
                await client(
                    ReportPeerRequest(
                        peer=entity,
                        reason=r_obj,
                        message=msg_pool[idx % len(msg_pool)],
                    )
                )
                if idx == 0:
                    result["peer_reported"] = True
                else:
                    result["multi_reason_sent"] += 1
            except Exception as e:
                log.warning("report_peer_deep[1/peer idx=%d]: %s", idx, e)

        # ── 2. Report Profile Photo ────────────────────────────────────────
        if report_photo and _has_photo_report:
            try:
                from telethon.tl.functions.account import (
                    ReportProfilePhotoRequest as _RPP,
                )

                photos = await client.get_profile_photos(entity, limit=1)
                if photos:
                    await client(
                        _RPP(
                            peer=entity,
                            photo_id=client._get_input_photo(photos[0]),
                            reason=tg_reason,
                            message=msg_pool[0],
                        )
                    )
                    result["photo_reported"] = True
            except Exception as e:
                log.warning("report_peer_deep[2/photo]: %s", e)

        # ── 3. Вступить в канал для утяжелённых отчётов ───────────────────
        if join_first and is_channel:
            try:
                await client(JoinChannelRequest(entity))
                result["joined"] = True
                # Обновляем entity после join — access hash обновляется в сессии
                from telethon.tl.types import InputChannel

                try:
                    entity = await client.get_entity(
                        InputChannel(entity.id, getattr(entity, "access_hash", 0)))
                except Exception:
                    entity = await client.get_entity(entity)
                await asyncio.sleep(random.uniform(2.0, 4.5))
            except Exception as e:
                log.warning("report_peer_deep[3/join]: %s", e)

        # Get full channel info (linked group, about text)
        full_chat = None
        try:
            full_result = await client(GetFullChannelRequest(entity))
            full_chat = full_result.full_chat
        except Exception:
            log_exc_swallow(log, "Сбой в report_peer_deep")
        # ── 4. Pinned messages — высший приоритет для модераторов ─────────
        pinned_msgs = []
        if report_pinned and is_channel:
            try:
                pinned_msgs = await client.get_messages(
                    entity, filter=InputMessagesFilterPinned(), limit=20
                )
                pinned_ids = [m.id for m in pinned_msgs if m and m.id]
                for idx_p, pid in enumerate(pinned_ids):
                    try:
                        ok = await _submit_message_report(
                            client,
                            MsgReportRequest,
                            entity,
                            [pid],
                            msg_pool[idx_p % len(msg_pool)],
                            reason,
                            f"report_peer_deep[4/pinned {pid}]",
                        )
                        if ok:
                            result["pinned_reported"] += 1
                        await asyncio.sleep(0.4)
                    except Exception as e:
                        log.warning("report_peer_deep[4/pinned %d]: %s", pid, e)
            except Exception as e:
                log.warning("report_peer_deep[4/get_pinned]: %s", e)

        # ── 5. Жалобы на последние 50 сообщений (все причины по кругу) ────
        msgs: list = []
        if is_channel:
            try:
                msgs = await client.get_messages(entity, limit=max_msg_reports)
                msg_ids = [m.id for m in msgs if m and m.id]
                chunks = [msg_ids[i : i + 5] for i in range(0, len(msg_ids), 5)]
                for chunk_idx, chunk in enumerate(chunks):
                    chunk_msg = msg_pool[chunk_idx % len(msg_pool)]
                    try:
                        ok = await _submit_message_report(
                            client,
                            MsgReportRequest,
                            entity,
                            chunk,
                            chunk_msg,
                            reason,
                            f"report_peer_deep[5/msg_chunk {chunk_idx}]",
                        )
                        if ok:
                            result["msg_reported"] += len(chunk)
                    except Exception as e:
                        log.warning(
                            "report_peer_deep[5/msg_chunk %d]: %s", chunk_idx, e
                        )
                    await asyncio.sleep(0.55)
            except Exception as e:
                log.warning("report_peer_deep[5/get_msgs]: %s", e)

        # ── 6. channels.ReportSpam (отдельный спам-сигнал) ────────────────
        if _has_chan_spam and ChanSpamRequest and msgs and is_channel:
            spam_ids = [m.id for m in msgs[:10] if m and m.id]
            if spam_ids:
                try:
                    await client(
                        ChanSpamRequest(
                            channel=entity,
                            participant=entity,
                            id=spam_ids,
                        )
                    )
                    result["spam_signaled"] += len(spam_ids)
                except Exception as e:
                    log.warning("report_peer_deep[6/chan_spam]: %s", e)

        # ── 7. Негативные реакции на все доступные посты ──────────────────
        if negative_react and msgs:
            reaction_emojis = ["👎", "💩", "🤮"]
            for r_idx, m in enumerate(msgs[:20]):
                if not (m and m.id):
                    continue
                emoji = reaction_emojis[r_idx % len(reaction_emojis)]
                try:
                    await client(
                        SendReactionRequest(
                            peer=entity,
                            msg_id=m.id,
                            reaction=[ReactionEmoji(emoticon=emoji)],
                        )
                    )
                    result["reactions_sent"] += 1
                    await asyncio.sleep(0.2)
                except Exception as e:
                    log.warning("report_peer_deep[7/react]: %s", e)

        # ── 8. Жалобы на ВСЕХ администраторов ────────────────────────────
        if report_admins and is_channel:
            try:
                admins_result = await client(
                    GetParticipantsRequest(
                        channel=entity,
                        filter=ChannelParticipantsAdmins(),
                        offset=0,
                        limit=50,
                        hash=0,
                    )
                )
                admin_users = getattr(admins_result, "users", [])
                for a_idx, usr in enumerate(admin_users):
                    try:
                        await asyncio.sleep(0.4)
                        r_obj = all_reasons_cycle[a_idx % len(all_reasons_cycle)]
                        await client(
                            ReportPeerRequest(
                                peer=usr,
                                reason=r_obj,
                                message=msg_pool[a_idx % len(msg_pool)],
                            )
                        )
                        result["admins_reported"] += 1
                    except Exception as e:
                        log.warning("report_peer_deep[8/admin]: %s", e)
            except Exception as e:
                log.warning("report_peer_deep[8/get_admins]: %s", e)

        # ── 9. Linked discussion group ────────────────────────────────────
        if report_linked_group and full_chat:
            linked_id = getattr(full_chat, "linked_chat_id", None)
            if linked_id:
                try:
                    linked_entity = await client.get_entity(int(linked_id))
                    for idx_lg, r_obj in enumerate(all_reasons_cycle[:3]):
                        try:
                            await asyncio.sleep(0.5)
                            await client(
                                ReportPeerRequest(
                                    peer=linked_entity,
                                    reason=r_obj,
                                    message=msg_pool[idx_lg % len(msg_pool)],
                                )
                            )
                            result["linked_group_reported"] = True
                        except Exception as e:
                            log.warning(
                                "report_peer_deep[9/linked reason %d]: %s", idx_lg, e
                            )
                except Exception as e:
                    log.warning("report_peer_deep[9/get_linked]: %s", e)

        # ── 10. Linked bots → ReportPeer ──────────────────────────────────
        if report_linked_bots and is_channel:
            bot_re = _re.compile(r"@([A-Za-z]\w{4,31}[Bb]ot)\b")
            scan_text = ""
            if full_chat:
                scan_text += (getattr(full_chat, "about", "") or "") + " "
            for m in msgs[:5]:
                if m and m.text:
                    scan_text += m.text + " "
            found_bots = list(set(bot_re.findall(scan_text)))[:5]
            for b_idx, bot_uname in enumerate(found_bots):
                try:
                    bot_entity = await client.get_entity(bot_uname)
                    r_obj = all_reasons_cycle[b_idx % len(all_reasons_cycle)]
                    await client(
                        ReportPeerRequest(
                            peer=bot_entity,
                            reason=r_obj,
                            message=msg_pool[b_idx % len(msg_pool)],
                        )
                    )
                    result["bots_reported"] += 1
                    await asyncio.sleep(0.5)
                except Exception as e:
                    log.warning("report_peer_deep[10/bot %s]: %s", bot_uname, e)

        # ── 11. Forward evidence → @stopCA / @notoscam ─────────────────────
        if forward_to_bot and msgs:
            bot_username = _report_bots.get(reason, "notoscam")
            try:
                bot_ent = await client.get_entity(bot_username)
                evidence_msgs = [m for m in msgs[:5] if m and not m.service]
                for em in evidence_msgs:
                    try:
                        await client.forward_messages(bot_ent, em)
                        result["forwarded"] += 1
                        await asyncio.sleep(0.4)
                    except Exception as e:
                        log.warning("report_peer_deep[11/fwd]: %s", e)
            except Exception as e:
                log.warning("report_peer_deep[11/get_bot]: %s", e)

        # ── 12. Mute + Block + Leave ───────────────────────────────────────
        try:
            from telethon.tl.functions.account import UpdateNotifySettingsRequest
            from telethon.tl.types import InputNotifyPeer, InputPeerNotifySettings

            await client(
                UpdateNotifySettingsRequest(
                    peer=InputNotifyPeer(peer=entity),
                    settings=InputPeerNotifySettings(
                        mute_until=_TELEGRAM_MAX_MUTE_UNTIL
                    ),
                )
            )
        except Exception:
            log_exc_swallow(log, "Сбой в report_peer_deep")
        if result["joined"]:
            try:
                await client(LeaveChannelRequest(entity))
            except Exception:
                log_exc_swallow(log, "Сбой в report_peer_deep")
        if block_after:
            try:
                await client(BlockRequest(id=entity))
                result["blocked"] = True
            except Exception as e:
                log.warning("report_peer_deep[12/block]: %s", e)

    except Exception as e:
        log.exception("report_peer_deep error: %s", e)
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в report_peer_deep")
    return result


async def report_peer_deep_v2(  # noqa: C901
    session_string: str,
    peer_username: str,
    reason: str,
    message: str = "",
    msg_messages: list[str] | None = None,
    max_msg_reports: int = 60,
    block_after: bool = True,
    multi_reason: bool = True,
    join_first: bool = True,
    negative_react: bool = True,
    report_admins: bool = True,
    report_linked_bots: bool = True,
    forward_to_bot: bool = True,
    report_photo: bool = True,
    report_pinned: bool = True,
    report_linked_group: bool = True,
    wave_num: int = 0,
    _acc: dict | None = None,
) -> dict:
    """Bulletproof 12-vector deep strike. Every vector isolated, entity refreshed after join."""
    import re as _re

    from telethon.tl.functions.account import ReportPeerRequest
    from telethon.tl.functions.messages import ReportRequest as MsgReportRequest
    from telethon.tl.functions.contacts import BlockRequest
    from telethon.tl.functions.channels import (
        JoinChannelRequest,
        LeaveChannelRequest,
        GetParticipantsRequest,
        GetFullChannelRequest,
    )
    from telethon.tl.functions.messages import SendReactionRequest
    from telethon.tl.types import (
        InputReportReasonSpam,
        InputReportReasonViolence,
        InputReportReasonPornography,
        InputReportReasonChildAbuse,
        InputReportReasonCopyright,
        InputReportReasonOther,
        Channel,
        ChannelParticipantsAdmins,
        ReactionEmoji,
        InputMessagesFilterPinned,
    )
    # Опционный поток жалобы на сообщения (строго по реальному поводу) — общий с
    # массовой жалобой, живёт в services.report_target.
    from services.report_target import submit_message_report

    _RPP = None
    try:
        from telethon.tl.functions.account import ReportProfilePhotoRequest as _RPP
    except ImportError:
        pass

    _CSR = None
    try:
        from telethon.tl.functions.channels import ReportSpamRequest as _CSR
    except ImportError:
        pass

    # ── Result ────────────────────────────────────────────────────────────
    R: dict = {
        "peer_reported": False,
        "multi_reason_sent": 0,
        "photo_reported": False,
        "pinned_reported": 0,
        "msg_reported": 0,
        "msgs_fetched": 0,
        "spam_signaled": 0,
        "reactions_sent": 0,
        "admins_reported": 0,
        "linked_group_reported": False,
        "bots_reported": 0,
        "forwarded": 0,
        "blocked": False,
        "_entity_error": False,  # entity could not be resolved — no actions taken
        "joined": False,
        "rate_limited": False,
        "_peer_flood": False,
        "_fatal": False,
        "_long_flood": False,
        "errors": [],
    }

    # ── Reason map ────────────────────────────────────────────────────────
    _rm: dict = {
        "spam": InputReportReasonSpam(),
        "violence": InputReportReasonViolence(),
        # `porn` — ключ reporter_engine / abuse_report (Мини-апп, единый модуль
        # Жалоб); `pornography` — ключ старого report_peer_deep. Без алиаса
        # жалоба на порно уходила как Other.
        "porn": InputReportReasonPornography(),
        "pornography": InputReportReasonPornography(),
        "childabuse": InputReportReasonChildAbuse(),
        "child_abuse": InputReportReasonChildAbuse(),
        "csam": InputReportReasonChildAbuse(),
        "copyright": InputReportReasonCopyright(),
        "other": InputReportReasonOther(),
    }
    for _tn, _rk in [
        ("InputReportReasonIllegalDrugs", "drugs"),
        ("InputReportReasonPersonalDetails", "personal"),
        ("InputReportReasonFake", "fake"),
        ("InputReportReasonGeoIrrelevant", "geo"),
    ]:
        try:
            import telethon.tl.types as _tlt

            _rm[_rk] = getattr(_tlt, _tn)()
        except Exception as e:
            log.debug("rpv2: reason_map import %s: %s", _tn, e)
    _rm["fake_account"] = _rm.get("fake")

    # Несколько ботов-получателей доказательств — по типу нарушения.
    # Пересылка в несколько независимых инстанций усиливает сигнал.
    _fwd_bots_multi: dict[str, list[str]] = {
        "childabuse": ["stopCA", "notoscam"],
        "csam": ["stopCA", "notoscam"],
        "drugs": ["stopCA", "notoscam"],
        "violence": ["notoscam", "stopCA"],
        "fraud": ["notoscam"],
        "escort": ["stopCA", "notoscam"],
        "spam": ["notoscam"],
        "porn": ["notoscam", "stopCA"],
        "pornography": ["notoscam", "stopCA"],
        "other": ["notoscam"],
    }

    # Повод жалобы — СТРОГО по реальному нарушению, выбранному оператором.
    # Раньше здесь была «эскалация»: к поводу добавлялась пачка более тяжёлых
    # причин (порнография → ещё и насилие над детьми, спам → насилие), и жалоба
    # уходила под обвинением тяжелее реального. Это и была жалоба владельца —
    # причина обязана совпадать с нарушением, без подмены на тяжёлую.
    tg_reason = _rm.get(reason, InputReportReasonOther())
    all_reasons: list = [tg_reason]
    _raw_pool: list[str] = msg_messages or ([message] if message else [])
    msg_pool: list[str] = [t for t in _raw_pool if t.strip()] or [
        "Report: inappropriate content"
    ]
    _ref_kind, _ref_val = normalize_telegram_join_ref(peer_username)
    peer = f"+{_ref_val}" if _ref_kind == "invite" else _ref_val.lstrip("@")
    acc_id = (_acc or {}).get("id", "?")

    def _record_error(stage: str, err: object) -> None:
        text = str(err)[:120]
        R["errors"].append(f"{stage}: {text}")
        up = text.upper()
        if "FLOOD" in up or "TOO_MUCH" in up:
            R["rate_limited"] = True
        # PEER_FLOOD — account-level spam signal: must STOP, not keep reporting.
        # Continuing write actions after PEER_FLOOD escalates to a hard ban.
        if "PEER_FLOOD" in up:
            R["_peer_flood"] = True
        # Fatal: session revoked / account banned → stop immediately.
        if any(
            m in up
            for m in (
                "AUTH_KEY_UNREGISTERED",
                "SESSION_REVOKED",
                "USER_DEACTIVATED",
                "PHONE_NUMBER_BANNED",
            )
        ):
            R["_fatal"] = True

    def _abort_signal() -> bool:
        """True if account hit PEER_FLOOD/ban/long-flood — skip remaining vectors."""
        return bool(R["_peer_flood"] or R["_fatal"] or R["_long_flood"])

    # Floods longer than this within a single strike are not worth blocking on —
    # we cool the account (via flood_engine at the caller) and abort the rest.
    _MAX_INLINE_FLOOD = 180.0

    def _flood(err: str, default: float = 30.0) -> float:
        # Return the real wait the loop should sleep. For waits the strike can
        # absorb (≤ _MAX_INLINE_FLOOD) sleep exactly; for longer ones, flag
        # rate-limited + long-flood so vectors abort instead of blocking for hours.
        m = _re.search(r"(\d+)", err)
        real = float(m.group(1)) if m else default
        if real > _MAX_INLINE_FLOOD:
            R["rate_limited"] = True
            R["_long_flood"] = True
            return _MAX_INLINE_FLOOD
        return real

    async def _timed(coro, timeout: float = 15.0):
        return await asyncio.wait_for(coro, timeout=timeout)

    async def _report_message_ids(
        peer_obj, msg_ids: list[int], comment: str, stage: str
    ) -> bool:
        """Жалоба на сообщения через опционный поток, СТРОГО по реальному поводу.

        Раньше здесь был обход-BFS, перебиравший ВСЕ варианты до первого
        принятого, — то есть жалоба уходила под той причиной, что примет
        Telegram, а не под реальной (подмена на более тяжёлую). Теперь на каждом
        шаге выбора берётся только совпадающий с нарушением повод (или честное
        «Другое»), общий опционный поток — в services.report_target. Нет честной
        опции → жалоба не отправляется.
        """
        try:
            return await submit_message_report(
                client, MsgReportRequest, peer_obj, msg_ids, reason, comment,
                timeout=20.0,
                pre_sleep=lambda: asyncio.sleep(random.uniform(0.4, 1.0)))
        except Exception as e:
            err = str(e)
            _record_error(stage, e)
            if "FLOOD_WAIT" in err.upper():
                await asyncio.sleep(_flood(err))
            return False

    client = _make_client(session_string, _acc)
    # Потолок на КАЖДЫЙ запрос: см. _Timeboxed. Одной строкой вместо
    # оборачивания десятков вызовов ниже по одному.
    client = timeboxed(client)
    try:
        await _timed(client.connect(), _CONNECT_TIMEOUT)

        # Resolve entity — без этого вся атака невозможна. Разбор цели (публичный
        # @username / t.me-ссылка / приватный инвайт +HASH|joinchat/HASH) живёт в
        # ОДНОМ общем ядре services.report_target вместе с массовой жалобой:
        # раньше инвайт-резолв был только здесь, в Strike, и массовая жалоба
        # падала на тех же ссылках. joined из ядра поднимает R["joined"], чтобы
        # этап 3 (вступление) не вступал повторно.
        from services.report_target import resolve_report_target
        try:
            # Здесь нужен Channel/User/Chat: InputPeer не проходит isinstance ниже.
            entity, _joined = await resolve_report_target(
                client, peer, timeout=_OP_TIMEOUT, full_entity=True)
            if _joined:
                R["joined"] = True
                await asyncio.sleep(random.uniform(1.5, 3.0))
        except Exception as e:
            log.warning("rpv2[0/entity] acc=%s target=%s: %s", acc_id, peer, e)
            R["_entity_error"] = True
            return R

        is_channel = isinstance(entity, Channel)
        log.info(
            "rpv2 start acc=%s target=%s is_channel=%s wave=%d",
            acc_id,
            peer,
            is_channel,
            wave_num,
        )

        # ── A. Pre-fetch history (АНОНИМНО, до вступления) ──────────────
        # Публичные каналы читаемы без вступления. Получаем историю ДО join-а,
        # чтобы обойти anti-bot защиту (CAS/ComBot), банящую новых участников.
        _prefetch_msgs: list = []
        if is_channel:
            try:
                from telethon.tl.functions.messages import GetHistoryRequest as _GHR_PRE

                _pre_hist = await _timed(
                    client(
                        _GHR_PRE(
                            peer=entity,
                            offset_id=0,
                            offset_date=None,
                            add_offset=0,
                            limit=max_msg_reports,
                            max_id=0,
                            min_id=0,
                            hash=0,
                        )
                    ),
                    20.0,
                )
                _prefetch_msgs = [
                    m
                    for m in getattr(_pre_hist, "messages", [])
                    if m and m.id and not getattr(m, "action", None)
                ]
                if _prefetch_msgs:
                    log.info(
                        "rpv2[2.5] anon_prefetch=%d acc=%s target=%s",
                        len(_prefetch_msgs),
                        acc_id,
                        peer,
                    )
            except Exception as _pre_e:
                log.debug("rpv2[2.5] skipped acc=%s: %s", acc_id, str(_pre_e)[:60])

        # ── 3. Join channel — ОБЯЗАТЕЛЬНО до message reporting ────────
        if join_first and is_channel and not R["joined"]:
            _need_refresh = True  # нужен ли дополнительный entity-refresh
            try:
                await asyncio.sleep(random.uniform(0.3, 0.8))
                _join_resp = await _timed(client(JoinChannelRequest(entity)))
                R["joined"] = True
                log.info("rpv2[3] joined acc=%s target=%s", acc_id, peer)
                # PRIMARY: ответ JoinChannelRequest содержит актуальный entity из сервера —
                # это надёжнее отдельного GetChannelsRequest (нет проблем с кэшем).
                _fresh = getattr(_join_resp, "chats", [])
                if _fresh:
                    # Ищем наш канал по ID — в chats[1] может быть linked group
                    _matched = next(
                        (c for c in _fresh if getattr(c, "id", None) == entity.id),
                        _fresh[0],
                    )
                    entity = _matched
                    _need_refresh = False
                    log.info(
                        "rpv2[3] entity from join_resp acc=%s ah=%s",
                        acc_id,
                        getattr(entity, "access_hash", "?"),
                    )
                await asyncio.sleep(
                    random.uniform(3.0, 7.0)
                    if wave_num == 0
                    else random.uniform(1.0, 2.5)
                )
            except Exception as e:
                err = str(e)
                if "ALREADY_PARTICIPANT" in err.upper() or "already" in err.lower():
                    R["joined"] = True
                    log.info(
                        "rpv2[3] already_participant acc=%s target=%s", acc_id, peer
                    )
                else:
                    log.warning(
                        "rpv2[3/join] acc=%s target=%s: %s", acc_id, peer, err[:100]
                    )
            # FALLBACK refresh: когда join не дал свежий entity (join_resp.chats пустой,
            # ALREADY_PARTICIPANT, или join упал).
            # Используем get_input_entity — берёт access_hash из сессии (надёжнее для членов).
            if _need_refresh:
                try:
                    from telethon.tl.functions.channels import (
                        GetChannelsRequest as _GCR,
                    )

                    # get_input_entity для канала в котором аккаунт уже состоит
                    # возвращает InputChannel из session cache с правильным access_hash
                    _ie = None
                    try:
                        _ie = await _timed(client.get_input_entity(peer), 5.0)
                    except Exception as _gie:
                        log.warning("rpv2[3/gie] acc=%s: %s", acc_id, str(_gie)[:60])
                        from telethon.tl.types import InputChannel as _IC

                        _ie = _IC(entity.id, entity.access_hash)
                    _gcr = await _timed(client(_GCR([_ie])), 10.0)
                    if _gcr and _gcr.chats:
                        entity = _gcr.chats[0]
                        log.info(
                            "rpv2[3/gcr] entity refreshed acc=%s ah=%s",
                            acc_id,
                            getattr(entity, "access_hash", "?"),
                        )
                    else:
                        raise ValueError("gcr empty")
                except Exception as _gcr_e:
                    log.warning(
                        "rpv2[3/gcr] acc=%s: %s — fallback get_entity",
                        acc_id,
                        str(_gcr_e)[:80],
                    )
                    try:
                        # Обновление после join — через InputChannel(id, access_hash),
                        # а НЕ get_entity(peer): для приватного инвайта `peer` —
                        # «+HASH», и get_entity его не резолвит.
                        from telethon.tl.types import InputChannel as _IC

                        entity = await _timed(
                            client.get_entity(
                                _IC(entity.id, getattr(entity, "access_hash", 0))),
                            8.0)
                        log.info(
                            "rpv2[3/get_entity] acc=%s ah=%s",
                            acc_id,
                            getattr(entity, "access_hash", "?"),
                        )
                    except Exception as e2:
                        log.warning(
                            "rpv2[3/get_entity] acc=%s: %s", acc_id, str(e2)[:80]
                        )

        # ── 4. Full channel info ───────────────────────────────────────
        full_chat = None
        if is_channel:
            try:
                fc_res = await _timed(client(GetFullChannelRequest(entity)))
                full_chat = fc_res.full_chat
                # GetFullChannelRequest тоже возвращает chats — ещё один refresh point
                _fc_chats = getattr(fc_res, "chats", [])
                if _fc_chats:
                    _fc_match = next(
                        (c for c in _fc_chats if getattr(c, "id", None) == entity.id),
                        _fc_chats[0],
                    )
                    entity = _fc_match
                    log.info(
                        "rpv2[4] entity from GetFullChannel acc=%s ah=%s",
                        acc_id,
                        getattr(entity, "access_hash", "?"),
                    )
            except Exception as e:
                log.warning("rpv2[4/full] acc=%s: %s", acc_id, str(e)[:80])

        # ── 5. GetHistory (fetch) ─────────────────────────────────────
        # Загружаем сообщения ПЕРВЫМ делом после GetFullChannel.
        # История нужна для browse-фазы (view increment), реакций и жалоб.
        # Явный InputPeerChannel обходит кэш Telethon после join.
        msgs: list = []
        _ipeer6 = None
        if is_channel:
            from telethon.tl.functions.messages import GetHistoryRequest as _GHR
            from telethon.tl.types import InputPeerChannel as _IPC6

            _ah6 = getattr(entity, "access_hash", 0)
            _ipeer6 = _IPC6(channel_id=entity.id, access_hash=_ah6)
            log.info(
                "rpv2[5/fetch] InputPeerChannel id=%s ah=%s joined=%s acc=%s",
                entity.id,
                _ah6,
                R["joined"],
                acc_id,
            )
            try:
                _hist = await _timed(
                    client(
                        _GHR(
                            peer=_ipeer6,
                            offset_id=0,
                            offset_date=None,
                            add_offset=0,
                            limit=max_msg_reports,
                            max_id=0,
                            min_id=0,
                            hash=0,
                        )
                    ),
                    25.0,
                )
                msgs = [
                    m
                    for m in getattr(_hist, "messages", [])
                    if m and m.id and not getattr(m, "action", None)
                ]
                log.info(
                    "rpv2[5/GetHistory] fetched=%d target=%s acc=%s joined=%s",
                    len(msgs),
                    peer,
                    acc_id,
                    R["joined"],
                )
            except Exception as _gh_e:
                log.warning(
                    "rpv2[5/GetHistory] acc=%s: %s — fallback", acc_id, str(_gh_e)[:80]
                )
                try:
                    raw = await _timed(
                        client.get_messages(_ipeer6, limit=max_msg_reports), 20.0
                    )
                    msgs = [
                        m
                        for m in (raw or [])
                        if m and m.id and not getattr(m, "action", None)
                    ]
                except Exception as e:
                    log.debug("rpv2[5/GetHistory] fallback failed: %s", e)
            if not msgs:
                try:
                    raw2 = await _timed(
                        client.get_messages(entity, limit=max_msg_reports), 20.0
                    )
                    msgs = [
                        m for m in (raw2 or []) if m and not getattr(m, "action", None)
                    ]
                except Exception as e:
                    log.debug("rpv2[5/GetHistory] second fallback failed: %s", e)
            if not msgs and _prefetch_msgs:
                msgs = _prefetch_msgs
                log.info(
                    "rpv2[5/pre_fallback] using anon pre-join msgs=%d acc=%s",
                    len(msgs),
                    acc_id,
                )
            R["msgs_fetched"] = len(msgs)
            if not msgs:
                log.warning(
                    "rpv2[5] 0 msgs target=%s acc=%s — channel may restrict history",
                    peer,
                    acc_id,
                )

        # ── 6. BROWSE PHASE: scroll → view → react ────────────────────
        # Правильный порядок действий реального пользователя:
        #   Открыл канал → полистал посты → прочитал → возмутился →
        #   поставил дизлайк → нажал "Пожаловаться"
        #
        # GetMessagesViewsRequest(increment=True) — PER POST, с задержкой чтения.
        # Telegram считает view-сигнал только при индивидуальных вызовах с паузами.
        # Батч из 25 постов одним запросом ≠ "пользователь прочитал 25 постов".
        if msgs and is_channel:
            _GMV = None
            try:
                from telethon.tl.functions.messages import (
                    GetMessagesViewsRequest as _GMV,
                )
            except ImportError:
                pass

            _react_pools = [
                ["👎", "💩", "🤮"],
                ["👎", "🤬", "💩"],
                ["👎", "🤮"],
                ["💩", "🤬"],
                ["👎"],
            ]
            _rpool = _react_pools[wave_num % len(_react_pools)]
            _react_every = random.randint(2, 4)  # реагируем на каждый 2-4й пост
            _react_count = 0
            _max_browse = min(20, len(msgs))

            for _bi, _bm in enumerate(msgs[:_max_browse]):
                if not (_bm and _bm.id):
                    continue

                # 1. View increment — один пост, как в реальном клиенте при прокрутке
                if _GMV is not None:
                    try:
                        await _timed(
                            client(_GMV(peer=entity, id=[_bm.id], increment=True)), 10.0
                        )
                    except Exception as _ve:
                        if "FLOOD_WAIT" in str(_ve).upper():
                            await asyncio.sleep(_flood(str(_ve), 5))

                # 2. Задержка "чтения" поста (имитирует время просмотра контента)
                await asyncio.sleep(random.betavariate(2, 3) * 2.5 + 0.8)  # 0.8–3.3с

                # 3. Негативная реакция на каждый N-й пост (после "прочтения")
                if negative_react and (_bi % _react_every == 0) and _react_count < 12:
                    try:
                        await asyncio.wait_for(client(
                            SendReactionRequest(
                                peer=entity,
                                msg_id=_bm.id,
                                reaction=[
                                    ReactionEmoji(
                                        emoticon=_rpool[_react_count % len(_rpool)]
                                    )
                                ],
                            )
                        ), timeout=_OP_TIMEOUT)
                        R["reactions_sent"] += 1
                        _react_count += 1
                        await asyncio.sleep(random.uniform(1.0, 3.0))
                    except Exception as _react_err:
                        log.debug(
                            "rpv2[6/react] acc=%s: %s", acc_id, str(_react_err)[:60]
                        )

            # Сохранить 1-2 поста в "Избранное" (поведение пользователя, собирающего доказательства)
            _save_cands = [
                m for m in msgs[:6] if m and not getattr(m, "service", False)
            ][:2]
            for _sv in _save_cands:
                try:
                    await asyncio.sleep(random.uniform(0.5, 1.5))
                    await asyncio.wait_for(client.forward_messages("me", _sv), timeout=_OP_TIMEOUT)
                except Exception as e:
                    log.debug("rpv2[6/save_to_fav]: %s", e)

            log.info(
                "rpv2[6/browse] viewed=%d reacted=%d saved=%d acc=%s",
                min(_max_browse, len(msgs)),
                R["reactions_sent"],
                len(_save_cands),
                acc_id,
            )

        # ── 7. ReportPeer (все причины) — ПОСЛЕ просмотра контента ───
        # Только теперь пользователь "видел" канал и нажимает "Пожаловаться".
        # Telegram регистрирует: join + views + reactions → report = сильный сигнал.
        reasons_to_send = all_reasons if multi_reason else [tg_reason]

        def _credit_report() -> None:
            # Успех засчитывается по ПЕРВОЙ прошедшей причине, а не строго по
            # idx==0. Раньше peer_reported ставился только когда проходила самая
            # первая (выбранная) причина; если Telegram отклонял именно её, но
            # следующие причины уходили, операция честно отправляла жалобы, а в
            # отчёте стояло «0 жалоб на канал». Теперь первая успешная причина
            # поднимает peer_reported, остальные идут в multi_reason_sent.
            if not R["peer_reported"]:
                R["peer_reported"] = True
            else:
                R["multi_reason_sent"] += 1

        async def _send_report(r_obj, _msg) -> None:
            await asyncio.wait_for(client(
                ReportPeerRequest(peer=entity, reason=r_obj, message=_msg)
            ), timeout=_OP_TIMEOUT)

        # account.reportPeer по приватному каналу/супергруппе требует членства —
        # иначе Telegram отвечает CHANNEL_PRIVATE («You haven't joined …»). Если
        # вступление на этапе 3 не случилось (цель оказалась приватной, join был
        # пропущен), ОДИН раз вступаем здесь и повторяем — иначе ВСЕ причины
        # упрутся в CHANNEL_PRIVATE и аккаунт даст 0 жалоб.
        _channel_private_fixed = False
        for idx, r_obj in enumerate(reasons_to_send):
            if idx > 0:
                await asyncio.sleep(random.betavariate(2, 5) * 2.0 + 0.5)
            _msg = msg_pool[idx % len(msg_pool)]
            try:
                await _send_report(r_obj, _msg)
                _credit_report()
            except Exception as e:
                err = str(e)
                up = err.upper()
                if "FLOOD_WAIT" in up:
                    await asyncio.sleep(_flood(err) + random.uniform(1, 3))
                    try:
                        await _send_report(r_obj, _msg)
                        _credit_report()
                    except Exception as e2:
                        log.debug("rpv2[7/peer retry] acc=%s: %s", acc_id, e2)
                elif "CHANNEL_PRIVATE" in up or "HAVEN'T JOINED" in up:
                    # Не состоим в приватной цели — вступаем и повторяем раз.
                    if _channel_private_fixed:
                        _record_error("peer", err)
                        break
                    _channel_private_fixed = True
                    try:
                        await _timed(client(JoinChannelRequest(entity)))
                        R["joined"] = True
                        await asyncio.sleep(random.uniform(1.0, 2.0))
                        await _send_report(r_obj, _msg)
                        _credit_report()
                    except Exception as e2:
                        _record_error("peer_channel_private", e2)
                        log.warning(
                            "rpv2[7/peer CHANNEL_PRIVATE] acc=%s: вступление/повтор "
                            "не удались: %s", acc_id, str(e2)[:100]
                        )
                        break  # без членства остальные причины тоже упрутся
                elif "REPORT_TOO_MUCH" in up or "too_many" in err.lower():
                    _record_error("peer", err)
                    break
                else:
                    _record_error("peer", err)
                    if _abort_signal():
                        break
                    log.warning(
                        "rpv2[7/peer idx=%d] acc=%s: %s", idx, acc_id, err[:100]
                    )
        log.info(
            "rpv2[7] peer=%s multi=%d acc=%s",
            R["peer_reported"],
            R["multi_reason_sent"],
            acc_id,
        )
        await asyncio.sleep(random.uniform(0.8, 2.0))

        # ── 8. Фото профиля ───────────────────────────────────────────
        # Abort all remaining write vectors if the account hit PEER_FLOOD / ban —
        # continuing to report after that signal escalates to a hard ban.
        if report_photo and _RPP and not _abort_signal():
            try:
                photos = await _timed(client.get_profile_photos(entity, limit=1), 10.0)
                if photos:
                    await asyncio.sleep(random.uniform(0.5, 1.5))
                    _p = photos[0]
                    from telethon.tl.types import InputPhoto as _InputPhoto

                    _photo_input = _InputPhoto(
                        id=_p.id,
                        access_hash=_p.access_hash,
                        file_reference=_p.file_reference,
                    )
                    await asyncio.wait_for(client(
                        _RPP(
                            peer=entity,
                            photo_id=_photo_input,
                            reason=tg_reason,
                            message=msg_pool[0],
                        )
                    ), timeout=_OP_TIMEOUT)
                    R["photo_reported"] = True
                    log.info("rpv2[8/photo] reported acc=%s", acc_id)
            except Exception as e:
                log.warning("rpv2[8/photo] acc=%s: %s", acc_id, str(e)[:80])

        # ── 9. Pinned messages ────────────────────────────────────────
        if report_pinned and is_channel and not _abort_signal():
            try:
                from telethon.tl.types import InputPeerChannel as _IPC5

                _ipeer5 = _IPC5(channel_id=entity.id, access_hash=entity.access_hash)
                pinned = await _timed(
                    client.get_messages(
                        _ipeer5, filter=InputMessagesFilterPinned(), limit=25
                    ),
                    15.0,
                )
                pinned_ids = [m.id for m in pinned if m and m.id]
                log.info("rpv2[9/pin] pinned=%d acc=%s", len(pinned_ids), acc_id)
                for ip, pid in enumerate(pinned_ids):
                    try:
                        await asyncio.sleep(random.betavariate(2, 4) * 2.0 + 0.5)
                        ok = await _report_message_ids(
                            entity, [pid], msg_pool[ip % len(msg_pool)], f"pin:{pid}"
                        )
                        if ok:
                            R["pinned_reported"] += 1
                    except Exception as e:
                        err = str(e)
                        if "FLOOD_WAIT" in err.upper():
                            await asyncio.sleep(_flood(err, 15))
                        elif "REPORT_TOO_MUCH" in err.upper():
                            break
                        else:
                            _record_error("pin", err)
                            if _abort_signal():
                                break
                            log.warning(
                                "rpv2[9/pin] acc=%s pid=%d: %s", acc_id, pid, err[:80]
                            )
            except Exception as e:
                log.warning("rpv2[9/get_pinned] acc=%s: %s", acc_id, str(e)[:80])

        # ── 10. Message chunk reports (MsgReport BFS) ─────────────────
        if msgs and is_channel and _ipeer6 is not None and not _abort_signal():
            msg_ids = [m.id for m in msgs if m and m.id]
            chunks = [msg_ids[i : i + 5] for i in range(0, len(msg_ids), 5)]
            random.shuffle(chunks)
            for ci, chunk in enumerate(chunks):
                cmsg = msg_pool[ci % len(msg_pool)]
                try:
                    ok = await _report_message_ids(
                        _ipeer6, chunk, cmsg, f"msg_chunk:{ci}"
                    )
                    if ok:
                        R["msg_reported"] += len(chunk)
                except Exception as e:
                    err = str(e)
                    if "FLOOD_WAIT" in err.upper():
                        await asyncio.sleep(_flood(err, 15))
                        try:
                            ok = await _report_message_ids(
                                _ipeer6, chunk[:2], cmsg, f"msg_retry:{ci}"
                            )
                            if ok:
                                R["msg_reported"] += min(2, len(chunk))
                        except Exception as e:
                            log.debug("rpv2[10/retry ci=%d] acc=%s: %s", ci, acc_id, e)
                    elif "REPORT_TOO_MUCH" in err.upper():
                        log.info("rpv2[10] REPORT_TOO_MUCH ci=%d, stopping", ci)
                        break
                    else:
                        _record_error("msg_chunk", err)
                        if _abort_signal():
                            break
                        log.warning(
                            "rpv2[10/chunk ci=%d] acc=%s: %s", ci, acc_id, err[:100]
                        )
                await asyncio.sleep(random.betavariate(2, 5) * 2.0 + 0.5)
            log.info("rpv2[10] msg_reported=%d acc=%s", R["msg_reported"], acc_id)

        # ── 11. channels.ReportSpam ────────────────────────────────────
        if _CSR and msgs and is_channel and not _abort_signal():
            spam_ids = [m.id for m in msgs[:15] if m and m.id]
            _spam_participant = None
            for _sm in msgs[:10]:
                _fid = getattr(_sm, "from_id", None)
                if _fid is not None:
                    try:
                        _spam_participant = await _timed(client.get_entity(_fid), 8.0)
                        break
                    except Exception as e:
                        log.debug("rpv2[11/spam_participant] acc=%s: %s", acc_id, e)
            if spam_ids and _spam_participant is None:
                try:
                    _adm_resp = await _timed(
                        client(
                            GetParticipantsRequest(
                                channel=entity,
                                filter=ChannelParticipantsAdmins(),
                                offset=0,
                                limit=10,
                                hash=0,
                            )
                        )
                    )
                    for _au in getattr(_adm_resp, "users", []):
                        if not getattr(_au, "bot", False) and not getattr(
                            _au, "deleted", False
                        ):
                            _spam_participant = _au
                            break
                except Exception as e:
                    log.debug("rpv2[11/spam_admin_fallback] acc=%s: %s", acc_id, e)
            if spam_ids and _spam_participant:
                try:
                    await asyncio.sleep(random.uniform(0.5, 1.5))
                    await asyncio.wait_for(client(
                        _CSR(channel=entity, participant=_spam_participant, id=spam_ids)
                    ), timeout=_OP_TIMEOUT)
                    R["spam_signaled"] += len(spam_ids)
                    log.info("rpv2[11] spam_signaled=%d acc=%s", len(spam_ids), acc_id)
                except Exception as e:
                    log.warning("rpv2[11/spam] acc=%s: %s", acc_id, str(e)[:80])

        # ── 12. Report admins ─────────────────────────────────────────
        if report_admins and is_channel and not _abort_signal():
            try:
                adm = await _timed(
                    client(
                        GetParticipantsRequest(
                            channel=entity,
                            filter=ChannelParticipantsAdmins(),
                            offset=0,
                            limit=50,
                            hash=0,
                        )
                    )
                )
                admins = list(getattr(adm, "users", []))
                random.shuffle(admins)
                log.info(
                    "rpv2[12] admins=%d target=%s acc=%s", len(admins), peer, acc_id
                )
                for ai, usr in enumerate(admins):
                    try:
                        await asyncio.sleep(random.betavariate(2, 4) * 1.5 + 0.5)
                        await asyncio.wait_for(client(
                            ReportPeerRequest(
                                peer=usr,
                                reason=all_reasons[ai % len(all_reasons)],
                                message=msg_pool[ai % len(msg_pool)],
                            )
                        ), timeout=_OP_TIMEOUT)
                        R["admins_reported"] += 1
                    except Exception as e:
                        err = str(e)
                        if "FLOOD_WAIT" in err.upper():
                            await asyncio.sleep(_flood(err, 10))
                        else:
                            log.warning(
                                "rpv2[12/admin ai=%d] acc=%s: %s", ai, acc_id, err[:80]
                            )
            except Exception as e:
                log.warning("rpv2[12/get_admins] acc=%s: %s", acc_id, str(e)[:80])

        # ── 13. Linked discussion group ───────────────────────────────
        if report_linked_group and full_chat and not _abort_signal():
            linked_id = getattr(full_chat, "linked_chat_id", None)
            if linked_id:
                try:
                    lent = await _timed(client.get_entity(int(linked_id)), 10.0)
                    for li in range(min(4, len(all_reasons))):
                        try:
                            await asyncio.sleep(random.betavariate(2, 5) * 1.5 + 0.5)
                            await asyncio.wait_for(client(
                                ReportPeerRequest(
                                    peer=lent,
                                    reason=all_reasons[li],
                                    message=msg_pool[li % len(msg_pool)],
                                )
                            ), timeout=_OP_TIMEOUT)
                            R["linked_group_reported"] = True
                        except Exception as e:
                            log.warning(
                                "rpv2[13/linked li=%d] acc=%s: %s",
                                li,
                                acc_id,
                                str(e)[:80],
                            )
                except Exception as e:
                    log.warning("rpv2[13/get_linked] acc=%s: %s", acc_id, str(e)[:80])

        # ── 11. Linked bots ────────────────────────────────────────────
        # ── 14. Linked bots (report) ──────────────────────────────────
        _service_bots = {"stopca", "notoscam", "spambot", "spam_bot", "officialscambot"}
        if report_linked_bots and is_channel and not _abort_signal():
            bot_re = _re.compile(r"@([A-Za-z]\w{4,31}[Bb]ot)\b")
            scan = (getattr(full_chat, "about", "") or "") if full_chat else ""
            for m in msgs[:10]:
                if m and m.text:
                    scan += " " + m.text
            _bot_candidates = [
                b for b in set(bot_re.findall(scan)) if b.lower() not in _service_bots
            ]
            for bi, bname in enumerate(_bot_candidates[:6]):
                try:
                    bent = await _timed(client.get_entity(bname), 8.0)
                    await asyncio.wait_for(client(
                        ReportPeerRequest(
                            peer=bent,
                            reason=all_reasons[bi % len(all_reasons)],
                            message=msg_pool[bi % len(msg_pool)],
                        )
                    ), timeout=_OP_TIMEOUT)
                    R["bots_reported"] += 1
                    await asyncio.sleep(random.uniform(0.5, 1.5))
                except Exception as e:
                    log.warning(
                        "rpv2[14/bot %s] acc=%s: %s", bname, acc_id, str(e)[:80]
                    )

        # ── 15. Forward evidence → anti-abuse bots ────────────────────
        if forward_to_bot and msgs and not _abort_signal():
            target_bots = _fwd_bots_multi.get(reason, ["notoscam"])
            fwd_msgs = [m for m in msgs[:6] if m and not m.service]
            for bot_uname in target_bots:
                try:
                    fbot = await _timed(client.get_entity(bot_uname), 8.0)
                    try:
                        await asyncio.wait_for(client.send_message(fbot, "/start"), timeout=_OP_TIMEOUT)
                        await asyncio.sleep(random.uniform(1.5, 3.0))
                    except Exception as e:
                        log.debug("rpv2[15/fwd_start %s]: %s", bot_uname, e)
                    for em in fwd_msgs[:4]:
                        try:
                            await asyncio.wait_for(client.forward_messages(fbot, em), timeout=_OP_TIMEOUT)
                            R["forwarded"] += 1
                            await asyncio.sleep(random.uniform(0.8, 1.8))
                        except Exception as e:
                            log.warning(
                                "rpv2[15/fwd %s] acc=%s: %s",
                                bot_uname,
                                acc_id,
                                str(e)[:60],
                            )
                    await asyncio.sleep(random.uniform(1.0, 2.0))
                except Exception as e:
                    log.warning(
                        "rpv2[15/fbot %s] acc=%s: %s", bot_uname, acc_id, str(e)[:80]
                    )

        # ── 16. ReadHistory + Mute + Leave + Block ────────────────────
        # ReadHistory — финальный сигнал "дочитал всё до конца".
        # В связке с per-post view increments создаёт полный поведенческий паттерн.
        if R["joined"] and is_channel and msgs:
            try:
                from telethon.tl.functions.channels import ReadHistoryRequest as _RHR

                _last_id = max((m.id for m in msgs if m and m.id), default=0)
                if _last_id:
                    await _timed(client(_RHR(channel=entity, max_id=_last_id)), 10.0)
            except Exception as e:
                log.debug("rpv2[16/ReadHistory] acc=%s: %s", acc_id, e)
        try:
            from telethon.tl.functions.account import UpdateNotifySettingsRequest
            from telethon.tl.types import InputNotifyPeer, InputPeerNotifySettings

            await asyncio.wait_for(client(
                UpdateNotifySettingsRequest(
                    peer=InputNotifyPeer(peer=entity),
                    settings=InputPeerNotifySettings(
                        mute_until=_TELEGRAM_MAX_MUTE_UNTIL
                    ),
                )
            ), timeout=_OP_TIMEOUT)
        except Exception as e:
            log.debug("rpv2[16/mute] acc=%s: %s", acc_id, e)
        if R["joined"]:
            try:
                await asyncio.wait_for(client(LeaveChannelRequest(entity)), timeout=_OP_TIMEOUT)
            except Exception as e:
                log.debug("rpv2[16/leave] acc=%s: %s", acc_id, e)
        if block_after:
            try:
                await asyncio.sleep(random.uniform(0.5, 1.5))
                await asyncio.wait_for(client(BlockRequest(id=entity)), timeout=_OP_TIMEOUT)
                R["blocked"] = True
            except Exception as e:
                log.warning("rpv2[13/block] acc=%s: %s", acc_id, str(e)[:80])

        log.info(
            "rpv2 DONE acc=%s target=%s | peer=%s msgs=%d pinned=%d admins=%d "
            "views+reacted=%d/%d spam=%d joined=%s",
            acc_id,
            peer,
            R["peer_reported"],
            R["msg_reported"],
            R["pinned_reported"],
            R["admins_reported"],
            R["reactions_sent"],
            R["msgs_fetched"],
            R["spam_signaled"],
            R["joined"],
        )

    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("rpv2 FATAL acc=%s target=%s: %s", acc_id, peer, e)
        R["_fatal_error"] = str(e)[:200]
    finally:
        try:
            await safe_disconnect(client)
        except Exception as e:
            log.debug("rpv2: disconnect error: %s", e)
    return R


async def strike_map_target(
    session_string: str,
    peer_username: str,
    _acc: dict | None = None,
) -> dict:
    """Разведка перед атакой: полная карта цели за одно подключение.

    Возвращает:
      channel_id, title, description, members, access_hash,
      admin_ids[], linked_group_id, pinned_msg_ids[], latest_msg_ids[],
      mentioned_usernames[], bot_usernames[], error
    """
    import re as _re
    from telethon.tl.functions.channels import (
        GetFullChannelRequest,
        GetParticipantsRequest,
    )
    from telethon.tl.types import (
        Channel,
        ChannelParticipantsAdmins,
        InputMessagesFilterPinned,
    )

    intel: dict = {
        "channel_id": 0,
        "title": "",
        "description": "",
        "members": 0,
        "access_hash": 0,
        "admin_ids": [],
        "linked_group_id": None,
        "pinned_msg_ids": [],
        "latest_msg_ids": [],
        "mentioned_usernames": [],
        "bot_usernames": [],
        "external_domains": [],
        "error": None,
    }

    client = _make_client(session_string, _acc)
    # Потолок на КАЖДЫЙ запрос: см. _Timeboxed. Одной строкой вместо
    # оборачивания десятков вызовов ниже по одному.
    client = timeboxed(client)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        entity = await asyncio.wait_for(client.get_entity(peer_username.lstrip("@")), timeout=_OP_TIMEOUT)
        if not isinstance(entity, Channel):
            intel["error"] = "not_a_channel"
            return intel

        intel["channel_id"] = entity.id
        intel["title"] = getattr(entity, "title", "") or ""
        intel["access_hash"] = getattr(entity, "access_hash", 0) or 0
        intel["members"] = getattr(entity, "participants_count", 0) or 0

        # Полная инфо о канале (описание, linked_chat_id) + refresh entity
        try:
            full = await asyncio.wait_for(client(GetFullChannelRequest(entity)), timeout=_OP_TIMEOUT)
            fc = full.full_chat
            intel["description"] = (getattr(fc, "about", "") or "")[:500]
            intel["linked_group_id"] = getattr(fc, "linked_chat_id", None)
            # Refresh entity из ответа (более актуальный access_hash)
            _fc = next(
                (
                    c
                    for c in getattr(full, "chats", [])
                    if getattr(c, "id", None) == entity.id
                ),
                None,
            )
            if _fc:
                entity = _fc
                intel["access_hash"] = getattr(entity, "access_hash", 0) or 0
        except Exception:
            log_exc_swallow(log, "Сбой в strike_map_target")
        # Все администраторы (до 200)
        try:
            adm = await asyncio.wait_for(client(
                GetParticipantsRequest(
                    channel=entity,
                    filter=ChannelParticipantsAdmins(),
                    offset=0,
                    limit=200,
                    hash=0,
                )
            ), timeout=_OP_TIMEOUT)
            intel["admin_ids"] = [u.id for u in getattr(adm, "users", [])]
        except Exception:
            log_exc_swallow(log, "Сбой в strike_map_target")
        # Закреплённые сообщения
        try:
            pinned = await asyncio.wait_for(client.get_messages(
                entity, filter=InputMessagesFilterPinned(), limit=20
            ), timeout=_OP_TIMEOUT)
            intel["pinned_msg_ids"] = [m.id for m in pinned if m and m.id]
        except Exception:
            log_exc_swallow(log, "Сбой в strike_map_target")
        # Последние 100 сообщений
        try:
            msgs = await asyncio.wait_for(client.get_messages(entity, limit=100), timeout=_OP_TIMEOUT)
            intel["latest_msg_ids"] = [m.id for m in msgs if m and m.id]
        except Exception:
            log_exc_swallow(log, "Сбой в strike_map_target")
        # Упомянутые @usernames и @botы из описания + последних постов
        scan_text = intel["description"]
        try:
            msgs_text = await asyncio.wait_for(client.get_messages(entity, limit=15), timeout=_OP_TIMEOUT)
            for m in msgs_text:
                if m and m.text:
                    scan_text += " " + m.text
        except Exception:
            log_exc_swallow(log, "Сбой в strike_map_target")
        _bot_re = _re.compile(r"@([A-Za-z]\w{3,31}[Bb]ot)\b")
        _chan_re = _re.compile(r"t\.me/([A-Za-z][A-Za-z0-9_]{3,31})\b")
        _at_re = _re.compile(r"@([A-Za-z][A-Za-z0-9_]{3,31})\b")
        intel["bot_usernames"] = list(set(_bot_re.findall(scan_text)))[:8]
        intel["mentioned_usernames"] = list(
            {
                m
                for m in _at_re.findall(scan_text)
                if m.lower() not in {"stopca", "notoscam", "spambot"}
            }
        )[:10]
        # t.me/... ссылки
        intel["mentioned_usernames"] += [
            u
            for u in _chan_re.findall(scan_text)
            if u not in intel["mentioned_usernames"]
        ][:5]
        # Внешние (не-Telegram) домены из описания/постов — цель для вектора
        # снятия инфраструктуры (APWG/Safe Browsing/хостинг). Извлечение —
        # единый чистый помощник strike_engine, чтобы логика не расходилась.
        try:
            from services import strike_engine as _se
            intel["external_domains"] = _se._extract_external_domains([scan_text])[:20]
        except Exception:
            log_exc_swallow(log, "strike_map_target: external_domains extract failed")

    except Exception as e:
        intel["error"] = str(e)[:200]
        log.warning("strike_map_target error for %s: %s", peer_username, e)
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в strike_map_target")
    return intel


# ══════════════════════════════════════════════════════════════════════════════
# ACCOUNT PROFILE
# ══════════════════════════════════════════════════════════════════════════════


async def update_profile(
    session_string: str,
    first_name: str | None = None,
    last_name: str | None = None,
    about: str | None = None,
    _acc: dict | None = None,
) -> bool:
    """Update the connected account's profile. Pass None to leave a field unchanged."""
    from telethon.tl.functions.account import UpdateProfileRequest

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        await asyncio.wait_for(client.get_me(), timeout=_OP_TIMEOUT)
        kwargs: dict = {}
        if first_name is not None:
            kwargs["first_name"] = first_name
        if last_name is not None:
            kwargs["last_name"] = last_name
        if about is not None:
            kwargs["about"] = about
        if not kwargs:
            return True
        await asyncio.wait_for(client(UpdateProfileRequest(**kwargs)), timeout=_OP_TIMEOUT)
        return True
    except Exception as e:
        from telethon.errors import FloodWaitError

        if isinstance(e, FloodWaitError):
            raise
        log.exception("update_profile error: %s", e)
        return False
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в update_profile")


async def check_username_available(
    session_string: str, username: str, _acc: dict | None = None
) -> bool:
    """Check if a Telegram username is available before attempting to claim it.

    Returns True if available, False if taken or check failed.
    Uses ResolveUsername — if the username resolves, it is taken.
    """
    from telethon.tl.functions.contacts import ResolveUsernameRequest
    from telethon.errors import UsernameNotOccupiedError, UsernameInvalidError

    clean = username.lstrip("@").strip()
    if not clean or len(clean) < 5 or len(clean) > 32:
        return False  # invalid format, treat as unavailable

    client = _make_client(session_string, _acc)
    client = timeboxed(client)   # потолок на запрос: см. _Timeboxed
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        try:
            await client(ResolveUsernameRequest(username=clean))
            return False  # resolved successfully → username is taken
        except UsernameNotOccupiedError:
            return True  # username is available
        except UsernameInvalidError:
            return False  # invalid username format
        except Exception as e:
            log.warning("is_channel_available inner error: %s", e)
            return False  # unknown error → treat as unavailable to be safe
    except Exception as e:
        log.warning("is_channel_available error: %s", e)
        return False
    finally:
        try:
            await safe_disconnect(client)
        except Exception as e:
            log.debug("check_username_available: disconnect error: %s", e)


async def update_account_username(
    session_string: str, username: str, _acc: dict | None = None
) -> str:
    """Update account username. Returns '' on success, error string on failure."""
    from telethon.tl.functions.account import UpdateUsernameRequest

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        await asyncio.wait_for(client(UpdateUsernameRequest(username=username.lstrip("@"))), timeout=_OP_TIMEOUT)
        return ""
    except Exception as e:
        from telethon.errors import FloodWaitError

        if isinstance(e, FloodWaitError):
            return f"FloodWait {e.seconds}с — подождите перед изменением username"
        log.exception("update_account_username error: %s", e)
        return str(e)[:200] or type(e).__name__
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в update_account_username")


# ══════════════════════════════════════════════════════════════════════════════
# BOTFATHER BOT CREATION
# ══════════════════════════════════════════════════════════════════════════════

_BOTFATHER_USERNAME = "BotFather"


def parse_mybots_usernames(button_labels) -> list[str]:
    """Достать @username ботов из кнопок ответа BotFather на /mybots.

    Разрыв: скан флота находил каналы и чаты (обход диалогов ищет Channel), но
    БОТОВ не находил никогда — бот, созданный аккаунтом, это не Channel и в
    диалогах как «свой ресурс» не виден. Итог на живом флоте: 164 канала/чата,
    32 аккаунта и 0 ботов, хотя боты есть. Единственный достоверный источник
    списка своих ботов — сам @BotFather.

    Чистая функция: на вход подписи кнопок клавиатуры, на выход — нормализованные
    username'ы. Навигационные кнопки («Back», «Cancel», пагинация) отсеиваются
    правилом Telegram: username бота обязан оканчиваться на «bot».
    """
    out: list[str] = []
    seen: set[str] = set()
    for raw in (button_labels or []):
        s = str(raw or "").strip()
        if not s.startswith("@"):
            continue
        # BotFather иногда пишет «@name — описание»: берём первый токен.
        s = s.split()[0].strip()
        uname = s.lstrip("@")
        # Основной «…bot» или дополнительный «…app/ai/agent/game» (Telegram,
        # октябрь 2026): кнопка с любым из них — это бот, не навигация.
        if not _bot_usernames.is_bot_username(uname):
            continue
        if not all(c.isalnum() or c == "_" for c in uname):
            continue
        key = uname.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(uname)
    return out


def parse_botfather_token(text: str) -> str | None:
    """Достать токен бота из ответа BotFather на кнопку «API Token».

    BotFather пишет «Here is the token for @name: <token>» (или по-русски).
    Формат токена жёсткий — по нему и находим, не полагаясь на текст вокруг,
    который Telegram меняет и локализует.
    """
    import re as _re

    m = _re.search(r"\b(\d{6,}:[A-Za-z0-9_-]{30,})\b", str(text or ""))
    return m.group(1) if m else None


# Подписи кнопки «показать токен» у BotFather (англ. и рус. локали).
_BF_TOKEN_BTN = ("api token", "back to bot", "токен")


async def fetch_bot_tokens_via_botfather(
    session_string: str, usernames: list, _acc: dict | None = None,
    limit: int = 20,
) -> dict:
    """Получить токены указанных ботов через диалог с @BotFather.

    Возвращает {'tokens': {username: token}, 'errors': {username: причина}}.

    Зачем: без токена найденный бот подключить нечем, и список найденных был бы
    тупиком — посмотреть можно, сделать нельзя. Токен выдаёт сам BotFather по
    кнопке «API Token» в /mybots.

    Диалог платный по времени и лимитам, поэтому: потолок на прогон, паузы между
    ботами, и мы НИКОГДА не логируем сам токен.

    Сетевая часть на живом Telegram юнит-тестами не покрыта (заглушка типы не
    связывает) — разбор ответа вынесен в parse_botfather_token и проверяется.
    """
    tokens: dict = {}
    errors: dict = {}
    wanted = [str(u).lstrip("@") for u in (usernames or []) if str(u or "").strip()][:max(1, int(limit))]
    if not wanted:
        return {"tokens": {}, "errors": {}}

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        bf = await asyncio.wait_for(client.get_entity(_BOTFATHER_USERNAME), timeout=_OP_TIMEOUT)

        async def _latest():
            msgs = await asyncio.wait_for(client.get_messages(bf, limit=1), timeout=_OP_TIMEOUT)
            return msgs[0] if msgs else None

        for uname in wanted:
            try:
                await asyncio.sleep(random.uniform(2.0, 4.0))
                await asyncio.wait_for(client.send_message(bf, "/mybots"), timeout=_OP_TIMEOUT)
                await asyncio.sleep(3.0)
                msg = await _latest()
                if msg is None:
                    errors[uname] = "BotFather не ответил"
                    continue
                # 1) выбрать бота в списке
                try:
                    await msg.click(text=f"@{uname}")
                except Exception:
                    errors[uname] = "бот не найден в списке BotFather"
                    continue
                await asyncio.sleep(2.5)
                msg = await _latest()
                # 2) нажать «API Token»
                clicked = False
                for row in (getattr(getattr(msg, "reply_markup", None), "rows", None) or []):
                    for btn in (getattr(row, "buttons", None) or []):
                        label = str(getattr(btn, "text", "") or "").strip().lower()
                        if "api token" in label or label == "токен":
                            try:
                                await msg.click(text=getattr(btn, "text"))
                                clicked = True
                            except Exception:
                                pass
                            break
                    if clicked:
                        break
                if not clicked:
                    errors[uname] = "кнопка «API Token» не найдена"
                    continue
                await asyncio.sleep(2.5)
                msg = await _latest()
                tok = parse_botfather_token(getattr(msg, "text", "") or "")
                if tok:
                    tokens[uname] = tok            # НЕ логируем
                else:
                    errors[uname] = "BotFather не показал токен"
            except Exception as e:
                errors[uname] = str(e)[:120]
        return {"tokens": tokens, "errors": errors}
    except Exception as e:
        low = str(e).lower()
        why = ("сессия недействительна"
               if any(x in low for x in ("auth", "unauthorized", "key is not registered"))
               else str(e)[:160])
        return {"tokens": tokens, "errors": {**errors, "_": why}}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "fetch_bot_tokens_via_botfather: disconnect")


async def scan_owned_bots(session_string: str, _acc: dict | None = None) -> dict:
    """Список ботов, которыми владеет ЭТОТ аккаунт (через @BotFather /mybots).

    Возвращает {'bots': [username, ...], 'error': str|None}. Токены здесь НЕ
    добываются: их выдача — отдельный многошаговый диалог с BotFather на каждого
    бота, и гонять его по всему флоту разом значит без нужды долбить BotFather.
    Задача этого скана — быстро узнать, ЧТО и НА КАКОМ аккаунте есть.

    Сетевая часть на живом Telegram не покрыта юнит-тестами (заглушка типы не
    связывает) — разбор ответа вынесен в parse_mybots_usernames и проверяется.
    """
    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
        bf = await asyncio.wait_for(client.get_entity(_BOTFATHER_USERNAME), timeout=_OP_TIMEOUT)
        bf_id = bf.id

        baseline = 0
        try:
            msgs = await asyncio.wait_for(client.get_messages(bf, limit=1), timeout=_OP_TIMEOUT)
            if msgs and msgs[0].sender_id == bf_id:
                baseline = msgs[0].id
        except Exception:
            log_exc_swallow(log, "scan_owned_bots: baseline")

        await asyncio.sleep(random.uniform(1.0, 2.5))
        await asyncio.wait_for(client.send_message(bf, "/mybots"), timeout=_OP_TIMEOUT)

        labels: list[str] = []
        deadline = asyncio.get_event_loop().time() + 45.0
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(2.5)
            try:
                msgs = await asyncio.wait_for(client.get_messages(bf, limit=3), timeout=_OP_TIMEOUT)
            except Exception:
                continue
            fresh = [m for m in (msgs or [])
                     if m.id > baseline and m.sender_id == bf_id]
            if not fresh:
                continue
            for m in fresh:
                markup = getattr(m, "reply_markup", None)
                for row in (getattr(markup, "rows", None) or []):
                    for btn in (getattr(row, "buttons", None) or []):
                        t = getattr(btn, "text", None)
                        if t:
                            labels.append(t)
            if labels:
                break
        return {"bots": parse_mybots_usernames(labels), "error": None}
    except Exception as e:
        err = str(e)
        low = err.lower()
        if any(x in low for x in ("auth", "unauthorized", "key is not registered")):
            return {"bots": [], "error": "сессия недействительна"}
        return {"bots": [], "error": err[:200]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "scan_owned_bots: disconnect")

# Phrases BotFather uses at each step of /newbot (English + Russian variants)
_BF_STEP_NAME = (
    "name",
    "alright",
    "good name",
    "few words",
    "how are you going",
    "название",
    "имя",
    "назовите",
    "хорошо",
    "отлично",
)
_BF_STEP_USERNAME = (
    "username",
    "юзернейм",
    "пользователь",
    "логин",
    "choose a username",
    "must end in",
    "должен заканчиваться",
    "choose",
)
_BF_STEP_SUCCESS = (
    "congratulations",
    "done!",
    "t.me/",
    "token",
    "use this token",
    "поздравляем",
    "готово",
    "используйте",
)
_BF_RATE_LIMIT = (
    "too many",
    "try again",
    "slow down",
    "attempts",
    "подождите",
    "попробуй",
)
_BF_USERNAME_TAKEN = ("already", "taken", "занят", "sorry", "exists")
# Ответ BotFather на /newbot у аккаунта, исчерпавшего предел Telegram:
# «That I cannot do. You come to me asking for more than 20 bots…».
_BF_BOT_LIMIT = ("more than 20 bots", "20 bots", "больше 20 ботов", "20 ботов")


# Длинный лимит BotFather («…try again in N seconds») бывает СУТОЧНЫМ (десятки
# тысяч секунд: владелец видел 85623с ≈ 24ч). Пережидать его ВНУТРИ
# create_bot_via_botfather нельзя — это вешает всю операцию фабрики на одном
# аккаунте. Короткий флуд (до этого порога) пережидаем на месте, длинный —
# возвращаем вызывающему как flood_wait, чтобы он переключился на другой аккаунт.
_BF_MAX_INLINE_WAIT = 90


async def create_bot_via_botfather(
    session_string: str,
    bot_display_name: str,
    bot_username: str,
    _acc: dict | None = None,
    *, username_alternatives: list[str] | None = None,
) -> dict:
    """Create a new Telegram bot via @BotFather automated dialog.

    Returns dict with 'token' and 'username' on success,
    or 'error' key with message on failure.
    """

    client = _make_client(session_string, _acc)
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)

        # Resolve BotFather entity once so get_messages sender check works
        bf_entity = await asyncio.wait_for(client.get_entity(_BOTFATHER_USERNAME), timeout=_OP_TIMEOUT)
        bf_id = bf_entity.id

        async def _get_last_bf_msg_id() -> int:
            """Return the message_id of the latest BotFather message (0 if none)."""
            try:
                msgs = await asyncio.wait_for(client.get_messages(bf_entity, limit=1), timeout=_OP_TIMEOUT)
                if msgs and msgs[0].sender_id == bf_id:
                    return msgs[0].id
            except Exception as e:
                log.debug("create_bot_via_botfather: _get_last_bf_msg_id: %s", e)
            return 0

        async def _bf_send(text: str, timeout: float = 45.0) -> str:
            """Send message to BotFather, wait for and return its response.

            Polls until a NEW message from BotFather appears (message_id > baseline).
            Retries up to 5 times with 3-second intervals before giving up.
            """
            # Record baseline before sending so we detect the NEW response
            baseline_id = await _get_last_bf_msg_id()
            await asyncio.sleep(random.uniform(1.5, 3.5))  # human-like pre-send pause
            await asyncio.wait_for(client.send_message(bf_entity, text), timeout=_OP_TIMEOUT)

            # Poll for BotFather's reply
            deadline = asyncio.get_event_loop().time() + timeout
            poll_interval = 3.0
            while asyncio.get_event_loop().time() < deadline:
                await asyncio.sleep(poll_interval)
                try:
                    msgs = await asyncio.wait_for(client.get_messages(bf_entity, limit=3), timeout=_OP_TIMEOUT)
                    for msg in msgs:
                        if msg.id > baseline_id and msg.sender_id == bf_id:
                            return msg.text or ""
                except Exception as e:
                    log.debug("create_bot_via_botfather: poll error: %s", e)
                poll_interval = min(poll_interval + 1.0, 8.0)  # back off slowly
            return ""  # timed out

        def _parse_flood_wait(text: str) -> int | None:
            m = re.search(r"try again in (\d+) seconds?", text, re.IGNORECASE)
            if m:
                return int(m.group(1))
            m = re.search(r"(\d+)\s*(?:сек|секунд)", text, re.IGNORECASE)
            return int(m.group(1)) if m else None

        async def _bf_send_with_retry(text: str, max_retries: int = 2) -> str:
            for attempt in range(max_retries + 1):
                resp = await _bf_send(text)
                wait = _parse_flood_wait(resp)
                if wait is None:
                    return resp
                # Длинный лимит НЕ пережидаем здесь: вернём текст, вызывающий
                # увидит flood_wait и уйдёт на другой аккаунт (иначе вся операция
                # зависала на одном аккаунте на часы — жалоба про 85623с ≈ 24ч).
                if wait > _BF_MAX_INLINE_WAIT:
                    return resp
                jitter = random.randint(10, 30)
                total_wait = wait + jitter
                log.info("BotFather rate limit: waiting %ds", total_wait)
                if attempt == max_retries:
                    return resp
                await asyncio.sleep(total_wait)
            return ""

        async def _bf_cancel() -> None:
            """Cancel any in-progress BotFather dialog."""
            try:
                await asyncio.wait_for(client.send_message(bf_entity, "/cancel"), timeout=_OP_TIMEOUT)
                await asyncio.sleep(random.uniform(2.0, 4.0))
            except Exception as e:
                log.debug("create_bot_via_botfather: _bf_cancel: %s", e)

        # Validate username format before starting dialog
        uname = bot_username.lstrip("@").strip()
        if not uname.lower().endswith("bot"):
            uname = uname + "_bot"
        if len(uname) < 5 or len(uname) > 32:
            return {
                "error": f"Username @{uname} слишком короткий или длинный (5-32 символа)"
            }

        send_step = _bf_send if username_alternatives is not None else _bf_send_with_retry
        # Step 1: /newbot — may land in an incomplete previous flow
        resp = await send_step("/newbot")
        resp_low = resp.lower()

        wait = _parse_flood_wait(resp)
        if wait is not None:
            return {
                "error": f"BotFather: слишком много попыток, подождите {wait}с",
                "flood_wait": wait,
            }

        # Detect incomplete previous flow (BotFather asks for username without asking for name first)
        if any(k in resp_low for k in _BF_STEP_USERNAME) and not any(
            k in resp_low for k in _BF_STEP_NAME
        ):
            await _bf_cancel()
            resp = await send_step("/newbot")
            resp_low = resp.lower()
            wait = _parse_flood_wait(resp)
            if wait is not None:
                return {
                    "error": f"BotFather: слишком много попыток, подождите {wait}с",
                    "flood_wait": wait,
                }

        # Предел Telegram — 20 ботов на аккаунт («…asking for more than 20 bots»).
        # Это не сбой диалога, а исчерпанный аккаунт: вызывающему нужен признак,
        # чтобы больше не ставить на него шаги (иначе мульти-фабрика выбирала бы
        # его снова и снова — у него меньше всех созданных в этом прогоне).
        if resp and any(k in resp_low for k in _BF_BOT_LIMIT):
            await _bf_cancel()
            return {"error": "На аккаунте уже 20 ботов — это предел Telegram. "
                             "Удалите ненужных ботов через @BotFather или возьмите другой аккаунт.",
                    "bot_limit": True}

        if not resp or not any(k in resp_low for k in _BF_STEP_NAME):
            await _bf_cancel()
            return {"error": f"Неожиданный ответ BotFather на /newbot: {resp[:200]}"}

        # Step 2: send display name
        resp = await send_step(bot_display_name)
        resp_low = resp.lower()
        if not resp or not any(k in resp_low for k in _BF_STEP_USERNAME):
            wait = _parse_flood_wait(resp)
            if wait is not None:
                await _bf_cancel()
                return {
                    "error": f"BotFather просит подождать после имени: {wait}с",
                    "flood_wait": wait,
                }
            await _bf_cancel()
            return {"error": f"Неожиданный ответ после имени бота: {resp[:200]}"}

        if username_alternatives is not None:
            from services.geo_username_fallback import MAX_ALTERNATIVES, is_occupied
            from services.username_engine import is_valid_username

            alternatives = list(dict.fromkeys(
                name for name in username_alternatives[:MAX_ALTERNATIVES] if isinstance(name, str)
                and name != uname and name.endswith("bot")
                and is_valid_username(name)
            ))
            for attempt_uname in [uname, *alternatives]:
                resp = await _bf_send(attempt_uname)
                wait = _parse_flood_wait(resp)
                if wait is not None:
                    return {"error": f"BotFather просит подождать: {wait}с", "flood_wait": wait}
                match = re.search(r"\b(\d{8,12}:[A-Za-z0-9_-]{35,})\b", resp)
                if match:
                    return {"token": match.group(1), "username": attempt_uname, "display_name": bot_display_name}
                if not is_occupied(resp):
                    return {"error": "BotFather не подтвердил создание; запасной @ не отправлен"}
            await _bf_cancel()
            return {"error": "Все запланированные @ заняты; бот не создан"}

        # Step 3: send username — retry with variants if taken
        from services.username_engine import generate_username_variants, unique_bot_username

        uname_variants = [uname]
        for v in generate_username_variants(uname):
            if v not in uname_variants and v.endswith("bot") or not v.endswith("bot"):
                # For bots, prefer bot-suffixed variants but include all
                uname_variants.append(v if v.endswith("bot") else f"{v}bot")
        # Add short-suffix variants
        for i in range(20):
            candidate = unique_bot_username(uname, i)
            if candidate not in uname_variants:
                uname_variants.append(candidate)

        actual_uname = None
        resp = ""
        for attempt_uname in uname_variants[:15]:
            if not (5 <= len(attempt_uname) <= 32):
                continue
            resp = await _bf_send_with_retry(attempt_uname)
            resp_low = resp.lower()
            if any(k in resp_low for k in _BF_STEP_SUCCESS):
                actual_uname = attempt_uname
                break
            if any(k in resp_low for k in _BF_USERNAME_TAKEN) and not any(
                k in resp_low for k in _BF_STEP_SUCCESS
            ):
                # BotFather stays in username step — just send next variant
                await asyncio.sleep(random.uniform(1.5, 3.0))
                continue
            # Non-taken error or rate limit — stop
            break

        if actual_uname is None:
            await _bf_cancel()
            return {"error": f"Не удалось найти свободный username (попробовано {min(len(uname_variants), 15)}). Последний ответ: {resp[:100]}"}

        # Check for rate limit
        wait = _parse_flood_wait(resp)
        if wait is not None:
            await _bf_cancel()
            return {
                "error": f"BotFather просит подождать при создании: {wait}с",
                "flood_wait": wait,
            }

        # Extract token
        token_match = re.search(r"\b(\d{8,12}:[A-Za-z0-9_-]{35,})\b", resp)
        if not token_match:
            await _bf_cancel()
            return {"error": f"Токен не найден в ответе BotFather: {resp[:300]}"}

        token = token_match.group(1)
        return {
            "token": token,
            "username": actual_uname,
            "display_name": bot_display_name,
        }

    except Exception as e:
        from telethon.errors import FloodWaitError

        if isinstance(e, FloodWaitError):
            return {
                "error": f"FloodWait {e.seconds}с — Telegram ограничил создание",
                "flood_wait": e.seconds,
            }
        log.exception("create_bot_via_botfather error: %s", e)
        return {"error": str(e)[:200]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в create_bot_via_botfather")


async def list_bots_via_botfather(
    session_string: str,
    _acc: dict | None = None,
) -> dict:
    """List bots owned by this account via @BotFather /mybots.

    Returns {"bots": [{"username": "..."}]} or {"error": "..."}.
    """
    client = _make_client(session_string, _acc)
    client = timeboxed(client)   # потолок на запрос: см. _Timeboxed
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)

        bf_entity = await client.get_entity(_BOTFATHER_USERNAME)
        bf_id = bf_entity.id

        msgs = await client.get_messages(bf_entity, limit=1)
        baseline_id = msgs[0].id if (msgs and msgs[0].sender_id == bf_id) else 0

        await asyncio.sleep(random.uniform(1.5, 3.5))
        await client.send_message(bf_entity, "/mybots")

        deadline = asyncio.get_event_loop().time() + 30.0
        response_msg = None
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(3.0)
            try:
                msgs = await client.get_messages(bf_entity, limit=5)
                for msg in msgs:
                    if msg.id > baseline_id and msg.sender_id == bf_id:
                        response_msg = msg
                        break
            except Exception as e:
                log.debug("list_bots_via_botfather: poll error: %s", e)
            if response_msg is not None:
                break

        if response_msg is None:
            return {"error": "Timeout: BotFather did not respond to /mybots"}

        text = (response_msg.text or "").lower()
        if "don't have any bots" in text or "у вас нет ботов" in text or "no bots" in text:
            return {"bots": []}

        bots: list[dict] = []
        seen: set[str] = set()

        if response_msg.buttons:
            for row in response_msg.buttons:
                for btn in row:
                    btn_text = getattr(btn, "text", "") or ""
                    if btn_text.startswith("@"):
                        uname = btn_text.lstrip("@").strip()
                        if uname and uname not in seen:
                            seen.add(uname)
                            bots.append({"username": uname})

        if not bots:
            for match in re.finditer(r"@([\w]{3,}bot)", response_msg.text or "", re.IGNORECASE):
                uname = match.group(1)
                if uname not in seen:
                    seen.add(uname)
                    bots.append({"username": uname})

        return {"bots": bots}

    except Exception as e:
        log.exception("list_bots_via_botfather error: %s", e)
        return {"error": str(e)[:200]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в list_bots_via_botfather")


async def transfer_bot_via_botfather(
    session_string: str,
    bot_username: str,
    new_owner_username: str,
    _acc: dict | None = None,
) -> dict:
    """Transfer bot ownership to another user via @BotFather dialog.

    Returns {"ok": True, "message": text} or {"error": "..."}.
    """
    client = _make_client(session_string, _acc)
    client = timeboxed(client)   # потолок на запрос: см. _Timeboxed
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)

        bf_entity = await client.get_entity(_BOTFATHER_USERNAME)
        bf_id = bf_entity.id

        async def _get_last_bf_msg_id() -> int:
            try:
                msgs = await client.get_messages(bf_entity, limit=1)
                if msgs and msgs[0].sender_id == bf_id:
                    return msgs[0].id
            except Exception as e:
                log.debug("transfer_bot_via_botfather: _get_last_bf_msg_id: %s", e)
            return 0

        async def _bf_wait_for_new(baseline_id: int, timeout: float = 30.0):
            """Poll BotFather chat until a new message (id > baseline) appears."""
            deadline = asyncio.get_event_loop().time() + timeout
            while asyncio.get_event_loop().time() < deadline:
                await asyncio.sleep(3.0)
                try:
                    msgs = await client.get_messages(bf_entity, limit=5)
                    for msg in msgs:
                        if msg.id > baseline_id and msg.sender_id == bf_id:
                            return msg
                except Exception as e:
                    log.debug("transfer_bot_via_botfather: poll error: %s", e)
            return None

        async def _bf_send(text: str, timeout: float = 45.0):
            baseline_id = await _get_last_bf_msg_id()
            await asyncio.sleep(random.uniform(1.5, 3.5))
            await client.send_message(bf_entity, text)
            return await _bf_wait_for_new(baseline_id, timeout)

        async def _click_button(msg, text_to_match: str):
            """Click the first button whose text contains text_to_match (case-insensitive)."""
            match_low = text_to_match.lower()
            if not msg.buttons:
                return None
            for r_idx, row in enumerate(msg.buttons):
                for c_idx, btn in enumerate(row):
                    btn_text = (getattr(btn, "text", "") or "").lower()
                    if match_low in btn_text:
                        baseline_id = await _get_last_bf_msg_id()
                        await asyncio.sleep(random.uniform(1.5, 3.5))
                        try:
                            await msg.click(r_idx, c_idx)
                        except Exception as e:
                            log.debug("transfer_bot_via_botfather: msg.click fallback: %s", e)
                            await btn.click()
                        return await _bf_wait_for_new(baseline_id)
            return None

        bot_uname = bot_username.lstrip("@").strip()
        new_owner = new_owner_username.lstrip("@").strip()

        mybots_msg = await _bf_send("/mybots")
        if mybots_msg is None:
            return {"error": "Timeout: BotFather did not respond to /mybots"}

        settings_msg = await _click_button(mybots_msg, f"@{bot_uname}")
        if settings_msg is None:
            settings_msg = await _click_button(mybots_msg, bot_uname)
        if settings_msg is None:
            return {"error": f"Bot @{bot_uname} not found in BotFather button list"}

        await asyncio.sleep(random.uniform(1.5, 3.5))

        transfer_msg = await _click_button(settings_msg, "transfer")
        if transfer_msg is None:
            transfer_msg = await _click_button(settings_msg, "передать")
        if transfer_msg is None:
            return {"error": "Transfer Ownership button not found in bot settings"}

        await asyncio.sleep(random.uniform(1.5, 3.5))

        confirm_msg = await _bf_send(f"@{new_owner}")
        if confirm_msg is None:
            return {"error": "Timeout: BotFather did not ask for confirmation"}

        confirm_text = (confirm_msg.text or "").lower()

        if "are you sure" in confirm_text or "вы уверены" in confirm_text or "уверен" in confirm_text:
            await asyncio.sleep(random.uniform(1.5, 3.5))
            final_msg = await _bf_send("Yes, I am sure.")
            if final_msg is None:
                return {"error": "Timeout: BotFather did not respond after confirmation"}
            confirm_text = (final_msg.text or "").lower()
            final_text = final_msg.text or ""
        else:
            final_text = confirm_msg.text or ""

        success_indicators = ("transfer", "success", "done", "transferred", "передан", "передача", "успешно")
        if any(ind in confirm_text for ind in success_indicators):
            return {"ok": True, "message": final_text}

        return {"error": f"Unexpected BotFather response: {final_text[:300]}"}

    except Exception as e:
        log.exception("transfer_bot_via_botfather error: %s", e)
        return {"error": str(e)[:200]}
    finally:
        try:
            await safe_disconnect(client)
        except Exception:
            log_exc_swallow(log, "Сбой в transfer_bot_via_botfather")


async def validate_session_import(session_str: str, proxy_url: str | None = None) -> dict:
    """Проверить импортируемую сессию: жива ли она и чья она.

    Проверяем ТЕМ ЖЕ выходом, каким аккаунт будет работать дальше: `proxy_url`
    прежде принимался и молча игнорировался, то есть проверка уходила напрямую
    с host-IP, а операции — через прокси. Один и тот же ключ сессии с двух
    адресов — это AUTH_KEY_DUPLICATED, после которого Telegram отзывает его
    насовсем. Строки аккаунта тут ещё нет, поэтому релея и назначенного прокси
    у сессии нет по-настоящему: пишем это явно, чтобы `_make_client` не добирал
    транспорт чужого аккаунта.
    """
    client = None
    try:
        device = {"proxy_url": proxy_url or "", "proxy_id": None, "cf_relay_url": ""}
        client = _make_client(session_str, device)
        await asyncio.wait_for(client.connect(), timeout=15)
        me = await asyncio.wait_for(client.get_me(), timeout=_OP_TIMEOUT)
        return {"valid": True, "phone": me.phone or "", "user_id": me.id}
    except Exception as e:
        return {"valid": False, "error": str(e)[:200]}
    finally:
        # Раньше отключение стояло только на успешном пути: сорвался get_me —
        # и подключённый клиент оставался висеть, держа мьютекс сессии.
        if client is not None:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=5)
            except Exception:
                log_exc_swallow(log, "validate_session_import: disconnect")


def detect_session_format(data: str) -> str:
    data = data.strip()
    if data.startswith('{'):
        try:
            import json
            parsed = json.loads(data)
            if 'dc_id' in parsed and 'api_id' in parsed:
                return 'pyrogram_json'
        except Exception as e:
            log.debug("detect_session_format: json parse: %s", e)
    if len(data) > 100 and all(c in 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=' for c in data):
        return 'string_session'
    return 'unknown'
